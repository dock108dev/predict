"""Guarded single-page SGO acquisition primitive; no autonomous dispatch.

The owning runtime must bind a fresh account observation, controls and a durable
consumer. It must not start this component merely because a key exists.
"""
import asyncio
from dataclasses import replace
import inspect
from datetime import datetime, timedelta, timezone
from time import monotonic
from uuid import uuid4
from collections import Counter

from .sportsgameodds_adapter import AlternateLineError, LEAGUES, parse_page
from .current_policy import PregameWindowClosed
from .sportsgameodds_ledger import UsageMismatch
from .sportsgameodds_schedule import daily_allowance, daily_retry_at, operating_day_start, ordinary_object_plan, response_object_charge
from .sportsgameodds_transport import TransportFailure, validate_params
from .sportsgameodds_usage import INTERVALS, UNLIMITED, UsageReportInvalid, UsageRequestFailed


class RejectedCursor(RuntimeError):
    """The cursor was rejected and its request could not be counted."""


class InvalidProviderPage(TransportFailure):
    """A successful HTTP response could not be parsed as an odds page."""

    def __init__(self, message, *, stage='unknown', attempt_id=None):
        super().__init__(message)
        self.rejected_event = None
        self.exposure_reserved = False
        self.stage = stage
        self.attempt_id = attempt_id


PARSE_FAILURE_STAGES = {
    'page size': 'page_bounds', 'event limit': 'page_bounds',
    'invalid page JSON': 'json', 'duplicate JSON key': 'json', 'invalid JSON number': 'json',
    'provider response incomplete': 'response_envelope',
    'event shape': 'event', 'duplicate event': 'event', 'event outside requested scope': 'event',
    'event shape or odds limit': 'event', 'team identity': 'event', 'event phase unknown': 'event',
    'event aliases': 'event',
    'odd shape': 'market', 'odd identity mismatch': 'market',
    'book shape or limit': 'bookmaker', 'book availability': 'bookmaker',
    'alternate-line type': 'alternate_type',
    'alternate availability': 'alternate_shape',
    'invalid identity': 'field_identity', 'invalid number': 'field_number',
    'invalid source time': 'field_timestamp', 'timezone required': 'field_timestamp',
}


class DiscoveryScopeMismatch(InvalidProviderPage):
    """A billable page contained events outside the discovery query."""


class AccountAdmissionDelayed(RuntimeError):
    """An account fact or protected balance currently blocks a paid request."""

    def __init__(self, reason_code, *, retry_at=None, interval=None, metric=None, message=None,
                 fact=None, observed_at=None):
        super().__init__(message or reason_code)
        self.reason_code = reason_code
        self.retry_at = retry_at
        self.interval = interval
        self.metric = metric
        self.fact = fact
        self.observed_at = observed_at

    def diagnostic(self):
        result = dict(reason_code=self.reason_code)
        for name in ('interval', 'metric', 'fact'):
            if (value := getattr(self, name)) is not None:
                result[name] = value
        if self.retry_at is not None:
            result['retry_at'] = self.retry_at.isoformat()
        if self.observed_at is not None:
            result['usage_observed_at'] = self.observed_at.isoformat()
        return result


class DailyObjectPacing(AccountAdmissionDelayed):
    def __init__(self, *, retry_at, requested, rolling, allowance):
        super().__init__('sgo_daily_pacing', retry_at=retry_at, interval='local-rolling-day',
                         metric='objects', message='daily object pacing limit')
        self.requested = requested
        self.rolling = rolling
        self.allowance = allowance


USAGE_UNRECONCILED = 'current account usage evidence unavailable or changed'
ACCOUNT_ERRORS = {
    USAGE_UNRECONCILED: 'sgo_account_usage_unreconciled',
    'account usage unavailable': 'sgo_account_usage_unreconciled',
    'account usage request failed': 'sgo_account_usage_unreconciled',
    'usage response invalid or insufficient': 'sgo_account_usage_unreconciled',
    'account window expired; obtain fresh account evidence': 'sgo_account_usage_unreconciled',
    'insufficient object allowance': 'sgo_account_object_allowance',
    'request rate limit': 'sgo_account_request_limit',
    'unresolved object reservation': 'sgo_account_reservation_pending',
    'unresolved provider object reservation': 'sgo_account_reservation_pending',
    'experiment_checkpoint_object_headroom': 'sgo_protected_checkpoint_headroom',
    'experiment_checkpoint_rate_headroom': 'sgo_protected_checkpoint_headroom',
}


def usage_admission_delay(exc, *, message=None):
    if isinstance(exc, AccountAdmissionDelayed):
        return exc
    if isinstance(exc, (UsageMismatch, UsageReportInvalid, UsageRequestFailed)):
        return AccountAdmissionDelayed('sgo_account_usage_unreconciled', message=message,
            fact=exc.fact, observed_at=exc.observed_at, interval=getattr(exc, 'interval', None))
    return AccountAdmissionDelayed('sgo_account_usage_unreconciled', message=message)


def _usage_current(observed, state, at):
    moment = observed.get('at') if isinstance(observed, dict) else None
    if not isinstance(moment, datetime) or moment.tzinfo is None or moment.utcoffset() is None:
        raise UsageMismatch('usage_observation_time_invalid')
    if not timedelta(0) <= at - moment <= timedelta(seconds=60):
        raise UsageMismatch('usage_observation_age_invalid', observed_at=moment)
    if type(observed.get('used')) is not int:
        raise UsageMismatch('provider_month_object_usage_unreported', observed_at=moment)
    if observed.get('limit') != state['limit']:
        raise UsageMismatch('usage_limit_does_not_match_active_window', observed_at=moment)
    if observed.get('reset_at') != state['reset_at']:
        raise UsageMismatch('usage_reset_does_not_match_active_window', observed_at=moment)
    if state['reset_at'] is not None and state['reset_at'] <= at:
        raise UsageMismatch('provider_account_reset_expired', observed_at=moment)
    if (type(observed.get('requests_per_minute')) is not int
            or observed['requests_per_minute'] < state['requests_per_minute']):
        raise UsageMismatch('usage_rate_does_not_match_active_window', observed_at=moment)


def _provider_admission(observed, *, at, objects, protected_objects, protected_requests):
    # A legacy, injected account-usage reader can still supply the flat fields.
    # The production parser always projects the actual limits it received.
    if 'intervals' not in observed:
        return
    intervals = observed['intervals']
    blocked, protected = [], []
    for name in INTERVALS:
        interval = intervals.get(name)
        if interval is None:
            continue
        reset = interval['reset_at']
        for metric, requested, reserve in (('requests', 1, protected_requests),
                                           ('objects', objects, protected_objects)):
            maximum, used = interval['max_'+metric], interval['used_'+metric]
            if maximum is None or maximum == UNLIMITED:
                continue
            if used is None:
                raise AccountAdmissionDelayed('sgo_provider_interval_usage_unreported', interval=name, metric=metric)
            if reset is not None and reset <= at:
                raise AccountAdmissionDelayed('sgo_provider_interval_usage_stale', interval=name, metric=metric)
            if used + requested > maximum:
                blocked.append((name, metric, reset))
            elif used + requested + reserve > maximum:
                protected.append((name, metric))
    if blocked:
        name, metric, _ = blocked[0]
        retry = max(item[2] for item in blocked) if all(item[2] is not None for item in blocked) else None
        raise AccountAdmissionDelayed('sgo_provider_interval_limit', retry_at=retry, interval=name, metric=metric)
    if protected:
        name, metric = protected[0]
        raise AccountAdmissionDelayed('sgo_protected_checkpoint_headroom', interval=name, metric=metric)


class GuardedPageCollector:
    def __init__(self, ledger, window_id, transport, *, controls, account_usage, eligible=None,
                 receipt_retainer=None, eligible_after_reservation=None, protect_capacity=None,
                 pace_known_window=True, account_health=None, plan_ordinary=False, expected_reset_day=None,
                 request_deadline=None):
        self.ledger = ledger
        self.window_id = window_id
        self.transport = transport
        self.controls = controls
        self.account_usage = account_usage
        self.eligible = eligible
        self.receipt_retainer = receipt_retainer
        self.eligible_after_reservation = eligible_after_reservation
        self.protect_capacity = protect_capacity
        self.pace_known_window = pace_known_window
        self.account_health = account_health
        self.plan_ordinary = plan_ordinary
        self.expected_reset_day = expected_reset_day
        self.request_deadline = request_deadline

    async def _eligible(self, params, *, reserved=False):
        check = self.eligible_after_reservation if reserved and self.eligible_after_reservation else self.eligible
        value = check(params)
        return await value if inspect.isawaitable(value) else value

    async def fetch(self, params, api_key, *, now=None, pull_id=None, member_pull_ids=(), lane=None):
        try:
            page = await self._fetch(params, api_key, now=now, pull_id=pull_id,
                                     member_pull_ids=member_pull_ids, lane=lane)
        except AccountAdmissionDelayed as exc:
            if self.account_health is not None:
                self.account_health(exc)
            raise
        except (UsageMismatch, UsageReportInvalid, UsageRequestFailed) as exc:
            error = usage_admission_delay(exc, message=str(exc))
            if self.account_health is not None:
                self.account_health(error)
            raise error from exc
        except (RuntimeError, ValueError) as exc:
            if reason := ACCOUNT_ERRORS.get(str(exc)):
                error = AccountAdmissionDelayed(reason, message=str(exc))
                if self.account_health is not None:
                    self.account_health(error)
                raise error from exc
            raise
        if self.account_health is not None:
            self.account_health(None)
        return page

    async def _fetch(self, params, api_key, *, now, pull_id, member_pull_ids, lane):
        entered = monotonic()
        params = validate_params(params)
        pull_id = pull_id or getattr(self, 'pull_id', None) or str(uuid4())
        lane = lane or getattr(self, 'lane', None) or ('discovery' if 'leagueID' in params else 'event_refresh')
        if self.eligible and not await self._eligible(params):
            raise PregameWindowClosed()
        control = self.controls()
        if control['stopped'] or control['source_paused']:
            raise RuntimeError('collection stopped or source paused')
        clock = (lambda: now) if now is not None else (lambda: datetime.now(timezone.utc))
        state = self.ledger.status(self.window_id)
        # Serialize in-flight requests and preserve provider or account pauses.
        if state['held']:
            raise RuntimeError('unresolved provider object reservation')
        if state['retry_after'] and clock() < state['retry_after']:
            raise AccountAdmissionDelayed('sgo_provider_rate_limited', retry_at=state['retry_after'],
                                          message='collection paused or rate limited')
        if state['paused']:
            raise RuntimeError('collection paused or rate limited')
        usage_started = monotonic()
        observed = await self.account_usage()
        usage_ended = monotonic()
        at = clock()
        if state.get('managed'):
            if self.ledger.select_account_window(observed, now=at) != self.window_id:
                raise UsageMismatch('reconciled_window_differs_from_request_window', observed_at=observed['at'])
        else:
            _usage_current(observed, state, at)
            # Greater provider usage is external exposure. An unexplained drop
            # can never release a recorded charge or interrupted reservation.
            self.ledger.reconcile_increase(self.window_id, used=observed['used'], now=at)
        state = self.ledger.status(self.window_id)
        if self.eligible and not await self._eligible(params):
            raise PregameWindowClosed()
        protected_objects, protected_requests = self.protect_capacity() if self.protect_capacity else (0, 0)
        at = clock()
        _usage_current(observed, state, at)
        _provider_admission(observed, at=at, objects=params['limit'], protected_objects=protected_objects,
                            protected_requests=protected_requests)
        if self.plan_ordinary:
            day_objects = self.ledger.rolling_objects(self.window_id, since=operating_day_start(at), include_since=True)
            plan = ordinary_object_plan(state, day_objects=day_objects, at=at, protected=protected_objects,
                                        expected_reset_day=self.expected_reset_day)
            if params['limit'] > plan['available']:
                reason = ('sgo_ordinary_account_planning_limit'
                          if params['limit'] + protected_objects > plan['planning_headroom'] else
                          'sgo_ordinary_daily_planning_limit')
                raise AccountAdmissionDelayed(reason, metric='objects')
        if self.pace_known_window and not self.plan_ordinary and state['reset_at'] is not None:
            rolling = self.ledger.rolling_objects(self.window_id, since=at-timedelta(days=1))
            per_day = daily_allowance(available=state['available'] + rolling, now=at, reset_at=state['reset_at'])
            requested = params['limit'] + protected_objects
            if rolling + requested > per_day:
                retry = daily_retry_at(available=state['available'], requested=requested, now=at,
                    reset_at=state['reset_at'], expirations=self.ledger.rolling_expirations(self.window_id, now=at))
                raise DailyObjectPacing(retry_at=retry, requested=requested, rolling=rolling, allowance=per_day)
        control = self.controls()
        attempt = str(uuid4())
        protected = dict(protected_objects=protected_objects, protected_requests=protected_requests) if (
            protected_objects or protected_requests) else {}
        self.ledger.reserve(self.window_id, attempt, objects=params['limit'], now=at,
                            stopped=control['stopped'], source_paused=control['source_paused'],
                            category='discovery' if 'leagueID' in params else 'event_refresh',
                            league=params.get('leagueID'), request=params, usage=observed, **protected,
                            pull_id=pull_id, parent_attempt_id=getattr(self, 'parent_attempt_id', None),
                            member_pull_ids=member_pull_ids, lane=lane,
                            working_window=getattr(self, 'working_window', None),
                            working_due_at=getattr(self, 'working_due_at', None))
        reserved_at = monotonic()
        # Eligibility can now await durable owner authority. Nothing has been
        # dispatched here: error/cancellation is provably free, and Stop/pause
        # must be read again after that await rather than using an old snapshot.
        try:
            eligible = not self.eligible or await self._eligible(params, reserved=True)
            control = self.controls()
            if eligible and not (control['stopped'] or control['source_paused']):
                dispatch_at = clock()
                _usage_current(observed, state, dispatch_at)
                _provider_admission(observed, at=dispatch_at, objects=params['limit'],
                                    protected_objects=protected_objects, protected_requests=protected_requests)
        except BaseException:
            self.ledger.resolve(attempt, charged=0, evidence='eligibility interrupted before transport dispatch',
                                now=clock(), trace=dict(transport_outcome='not_dispatched',
                                                       transport_reason='eligibility_interrupted'))
            raise
        if control['stopped'] or control['source_paused']:
            self.ledger.resolve(attempt, charged=0, evidence='control revoked before dispatch', now=clock(),
                                trace=dict(transport_outcome='not_dispatched', transport_reason='source_control_revoked'))
            raise RuntimeError('collection stopped or source paused')
        if not eligible:
            self.ledger.resolve(attempt, charged=0, evidence='pregame window closed before dispatch', now=clock(),
                                trace=dict(transport_outcome='not_dispatched', transport_reason='pregame_window_closed'))
            raise PregameWindowClosed()
        deadline = self.request_deadline() if self.request_deadline is not None else None
        remaining = (deadline-clock()).total_seconds() if deadline is not None else None
        if remaining is not None and remaining <= 0:
            self.ledger.resolve(attempt, charged=0, evidence='ordinary turn expired before dispatch', now=clock(),
                                trace=dict(transport_outcome='not_dispatched', transport_reason='ordinary_turn_expired'))
            raise AccountAdmissionDelayed('sgo_ordinary_turn_expired', retry_at=clock())
        dispatched_at = datetime.now(timezone.utc)
        timings = dict(initial_eligibility_seconds=usage_started-entered,
                       account_read_seconds=usage_ended-usage_started,
                       reconcile_and_reserve_seconds=reserved_at-usage_ended,
                       reserved_eligibility_seconds=monotonic()-reserved_at)
        observe = getattr(self, 'observe_progress', None)
        response = None
        evidence = {}
        try:
            if observe is not None:
                observe('attempt', attempt, dispatched_at.isoformat())
            try:
                # Bound the outstanding HTTP request. Once it returns, finish
                # recording its charge, receipt and page outside that deadline.
                async with asyncio.timeout(remaining):
                    response = await self.transport.fetch(params, api_key)
            except TimeoutError:
                raise TransportFailure('ordinary request exceeded its turn deadline', reason='turn_deadline') from None
            tick = monotonic()
            self.ledger.record_response(attempt, response, dispatched_at=dispatched_at)
            if observe is not None:
                observe('response', attempt, response.received_at, response.status)
            timings['ledger_response_seconds'] = monotonic()-tick
            tick = monotonic()
            if self.receipt_retainer is not None:
                retained = self.receipt_retainer(params, response)
                if inspect.isawaitable(retained):
                    retained = await retained
                if isinstance(retained, dict):
                    evidence.update(retention_state=retained.get('state'), retention_reason=retained.get('reason'),
                                    retained_at=datetime.now(timezone.utc).timestamp(), original_id=retained.get('id'),
                                    retention_lane=retained.get('retention_lane', 'ordinary'))
            timings['archive_retention_seconds'] = monotonic()-tick
            page = self._accept(attempt, params, response, at, timings, evidence, pull_id, dispatched_at)
            return replace(page, pull_id=pull_id, attempt_id=attempt,
                           request_scope=dict(params), received_at=response.received_at,
                           http_seconds=response.http_seconds, request_started_at=dispatched_at.isoformat(),
                           receipt_timings=timings)
        except asyncio.CancelledError:
            if response is None:
                evidence.update(dispatch_at=dispatched_at.timestamp(), transport_outcome='outcome_unknown',
                                transport_reason='request_cancelled')
            self.ledger.interrupt(attempt, evidence='request cancelled before accounting completed', trace=evidence)
            raise
        except DiscoveryScopeMismatch:
            # The response and its known charge have already been recorded.
            raise
        except (RuntimeError, ValueError) as exc:
            if response is None:
                incomplete = getattr(exc, 'response', None)
                if incomplete is not None:
                    self.ledger.record_response(attempt, incomplete, dispatched_at=dispatched_at)
                    if observe is not None:
                        observe('response', attempt, incomplete.received_at, incomplete.status)
                evidence.update(dispatch_at=dispatched_at.timestamp(),
                                transport_outcome='incomplete' if incomplete is not None else 'outcome_unknown',
                                transport_reason=getattr(exc, 'reason', None) or 'transport_unverified')
            reserved = self.ledger.interrupt(attempt, evidence='scan ended without a verifiable object charge', trace=evidence)
            if isinstance(exc, InvalidProviderPage):
                exc.exposure_reserved = reserved is True
            raise

    def _accept(self, attempt, params, response, now, timings, evidence, pull_id, dispatched_at):
        if response.status == 429:
            evidence['transport_reason'] = 'provider_rate_limited'
            received = datetime.fromisoformat(response.received_at.replace('Z','+00:00'))
            retry = received + timedelta(seconds=response.retry_after_seconds or 60)
            self.ledger.note_rate_limit(self.window_id, retry_after=retry, now=received)
            raise AccountAdmissionDelayed('sgo_provider_rate_limited', retry_at=retry, message='provider rate limited')
        if response.status == 400 and response.invalid_cursor and 'cursor' in params:
            evidence['transport_reason'] = 'provider_cursor_rejected'
            raise RejectedCursor('provider rejected cursor')
        if response.status != 200:
            evidence['transport_reason'] = 'provider_http_error'
            raise RuntimeError('provider response unsuccessful')
        venues = set(params['bookmakerID'].split(',')) if 'bookmakerID' in params else None
        tick = monotonic()
        try:
            page = parse_page(response.body, response.received_at, venues=venues, validation=evidence)
        except ValueError as exc:
            stage = PARSE_FAILURE_STAGES.get(str(exc), 'unknown')
            evidence.update(parse_state='rejected', parse_reason=stage,
                            parsed_at=datetime.now(timezone.utc).timestamp())
            error = InvalidProviderPage('provider page could not be parsed', stage=stage, attempt_id=attempt)
            if (isinstance(exc, AlternateLineError) and response.body_complete
                    and evidence.get('item_count') == 1 and evidence.get('retention_state') == 'retained'
                    and evidence.get('original_id') and params.get('includeAltLines') is True
                    and params.get('limit') == 1 and params.get('eventIDs') == exc.event['event_id']
                    and 'leagueID' not in params and 'cursor' not in params):
                error.rejected_event = exc.event
            raise error from exc
        timings['parse_seconds'] = monotonic()-tick
        tick = monotonic()
        charged = response_object_charge(len(page.events))
        # One object per returned event; the minimum charge on an empty page
        # has no observed event phase. Never infer phase from a request.
        phases = {'pregame', 'live', 'started'}
        breakdown = Counter((event.get('league') if event.get('league') in LEAGUES else 'unknown',
                             event.get('phase') if event.get('phase') in phases else 'unknown')
                            for event in page.events)
        if not page.events:
            breakdown[(params.get('leagueID', 'unknown'), 'unknown')] = 1
        leagues = set(params.get('leagueID', '').split(',')) if 'leagueID' in params else None
        wrong_index = next((index for index, event in enumerate(page.events)
                            if leagues is not None and event['league'] not in leagues), None)
        wrong_league = wrong_index is not None
        evidence.update(parse_state='rejected' if wrong_league else 'accepted' if page.events else 'valid_empty',
                        parse_reason='discovery_league_mismatch' if wrong_league else None,
                        parsed_at=datetime.now(timezone.utc).timestamp())
        if wrong_league:
            evidence['item_locator'] = f'/data/{wrong_index}'
        publication = getattr(self, 'working_publication', None)
        pending = publication(pull_id, attempt, params, page, response, evidence, dispatched_at) if publication and not wrong_league else None
        staged = self.ledger.resolve(attempt, charged=charged, now=now, breakdown=dict(breakdown),
                                     evidence='provider discovery league mismatch' if wrong_league else 'parsed provider response',
                                     trace=evidence, **({'working_publication': pending} if pending else {}))
        if staged:
            self.adopt_working_publication(pending)
        elif pending:
            from app.diagnostics import failure
            failure(__name__, 'sgo_working_publication', RuntimeError('sgo_working_publication_already_pending'))
        timings['ledger_settlement_seconds'] = monotonic()-tick
        if wrong_league:
            raise DiscoveryScopeMismatch('provider discovery page returned outside requested league',
                                         attempt_id=attempt)
        return page
