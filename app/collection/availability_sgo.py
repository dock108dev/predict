"""One fresh, guarded SportsGameOdds event read for committed observations.

The caller owns cohort membership and per-observation timing. This module
never joins an earlier request, retries, or publishes into ordinary prices.
"""
import asyncio
from collections import deque
from datetime import timedelta
from math import ceil
import re
from uuid import uuid4

from app.comparison.sgo_reference import BEST_BOOKS
from app.diagnostics import failure
from app.storage.availability import WINDOW
from app.storage.store import stamp

from .activity_collector import ActivityBudgetDelayed, budget_admit, daily_shares
from .current_policy import aggregate_provider, aggregate_scope
from .experiment_acquisition import late_protection_until
from .market_capacity import weak_turn_available
from .native_reference_refresh import (
    DISTANT_EVENT_BATCH, NativeReferenceRefresh, working_due_at,
)
from .shutdown import cancel_and_join
from .sportsgameodds_adapter import matches_single_event
from .sportsgameodds_collector import AccountAdmissionDelayed, GuardedPageCollector, InvalidProviderPage
from .sportsgameodds_schedule import operating_day_start, response_object_charge
from .sportsgameodds_transport import TransportFailure

LANE = 'availability'
# Spread the study's share across the slate. Repeated changes in a single
# game must not exhaust the day's allowance during one burst.
STUDY_CYCLE_OBJECTS = 8


class Blocked(Exception):
    """A bounded, locally assigned reason that is safe to persist."""


class Interrupted(asyncio.CancelledError):
    """Pass the dispatch evidence back to the observation owner on Stop."""

    def __init__(self, evidence):
        super().__init__()
        self.evidence = dict(evidence, reason='collector_interrupted')


def _protected(worker):
    objects, requests = worker.checkpoint_capacity()
    return objects + max(worker.page_limit, DISTANT_EVENT_BATCH), requests + 1


def _scheduled_objects(worker, at):
    """Forecast the next operating cycle from the same event clocks as Markets."""
    until = at + timedelta(minutes=15)
    count = turns = 0
    minute = at + timedelta(minutes=1)
    for event in worker.events.values():
        start = stamp(event['starts_at'])
        if start <= at or not worker.event_in_scope(event, at):
            continue
        last = stamp(event.get('working_poll_at') or event['received_at'])
        if event.get('last_polled_at'):
            last = max(last, stamp(event['last_polled_at']))
        due = max(at, working_due_at(last, start))
        while due < min(until, start):
            count += 1
            turns += int(due < minute)
            due = working_due_at(due, start)
    # Conservatively plan one turn per event. Accrued credits can allow
    # back-to-back turns, even when the normal working pace is slower.
    return count, turns


def _markets_room(worker, at, objects, evidence):
    """Only use accrued working credits after due work, exposure and reserves."""
    plan = worker.ordinary_planning_snapshot(at)
    if plan.get('reason'):
        raise Blocked(plan['reason'])
    discovery = worker.ledger.rolling_objects(worker.window_id, since=operating_day_start(at),
                                               include_since=True, category='discovery')
    _, working = daily_shares(plan['daily_allowance'])
    plan.update(working_objects_per_day=working, observed_at=at.isoformat(), discovery_day_exposure=discovery)
    accrued = NativeReferenceRefresh._accrued(plan, at)
    scheduled, turns = _scheduled_objects(worker, at)
    walk = worker.metrics.get('ordinary_poll_plan') or {}
    due = worker.metrics.get('next_refresh_at')
    next_walk = walk.get('discovery_walk_objects', 0) if due and stamp(due) <= at + timedelta(minutes=15) else 0
    if due and stamp(due) <= at + timedelta(minutes=1):
        turns += ceil(next_walk / worker.page_limit)
    # Protected includes one ordinary page. Do not count that same page twice.
    reserve = objects + max(0, scheduled + next_walk - max(worker.page_limit, DISTANT_EVENT_BATCH))
    if evidence is not None:
        evidence['capacity'] = dict(accrued=accrued, available=plan['available'], scheduled=scheduled,
                                    discovery=next_walk, reserve=reserve, scheduled_requests=turns)
    if accrued <= scheduled or plan['available'] <= reserve:
        raise Blocked('sgo_ordinary_headroom')
    return max(0, turns - 1)


def defer_weak(service):
    """Reuse the latest local rate observation for at most one result window.

    This is only an admission hint. It never authorizes a read, survives
    restart, or delays a purchase-range comparison. An account rebind,
    clock reversal or rate rollover immediately invalidates the snapshot.
    """
    worker = getattr(service, 'workers', {}).get('sportsgameodds')
    sample = getattr(worker, 'availability_rate_hint', None)
    if not sample:
        return False
    window, checked, rate, requests = sample
    now = worker.now()
    return (worker.window_id == window and checked <= now < min(checked + WINDOW, rate['next_at'])
            and not weak_turn_available(rate, requests, now, WINDOW.total_seconds()))


def _admit(worker, at, *, recovered=False, markets=False, weak_only=False, evidence=None, on_dispatch=None):
    """Apply study-only ceilings inside the shared slot, before reservation."""
    ledger, window = worker.ledger, worker.window_id
    objects, requests = _protected(worker)
    budget_admit(ledger, window, 1 + objects, at)
    rate = ledger.request_capacity(window, now=at)
    if rate['available'] < 1 + requests:
        raise Blocked('sgo_request_headroom')
    if markets:
        requests += _markets_room(worker, at, objects, evidence)
        if rate['available'] < 1 + requests:
            raise Blocked('sgo_request_headroom')
        worker.availability_rate_hint = None
        if weak_only and not weak_turn_available(rate, requests, at, WINDOW.total_seconds()):
            worker.availability_rate_hint = (window, at, rate.copy(), requests)
            raise Blocked('sgo_purchase_headroom')
        if on_dispatch is not None and rate['used']:
            # Predict just our own rate slot, valid only up to the oldest
            # rollover. Publish the final preflight sample only on dispatch.
            after = dict(rate, used=rate['used'] + 1, available=rate['available'] - 1)
            on_dispatch['rate_hint'] = (window, at, after, requests)
        return objects, requests
    cycle = ledger.rolling_objects(window, since=at - timedelta(minutes=15), lane=LANE)
    # An extra turn recovered from contention leaves the last study credit
    # for an ordinary first attempt. Uncertain reservations count as used.
    reserve = 1 if recovered else 0
    if cycle + reserve >= STUDY_CYCLE_OBJECTS:
        raise Blocked('sgo_verification_cycle_budget')
    day = ledger.rolling_objects(window, since=operating_day_start(at), include_since=True, lane=LANE)
    plan = worker.ordinary_planning_snapshot(at)
    if day + reserve >= plan['daily_allowance'] // 10:
        raise Blocked('sgo_verification_daily_budget')


def _check_worker(worker, league, start, deadline, *, entering=False, evidence=None):
    """Take one synchronous decision. Never count our own GET as a competing lock."""
    now = worker.now()
    control = worker.controls()
    service = worker.service
    manual = (worker.metrics.get('manual_reference_refresh') or {}).get('state')
    flags = []
    for active, name in (
        (worker.collection_run, 'collection'),
        (worker.storage_interval_requested, 'storage_interval'),
        (worker.pending_publication, 'pending_publication'),
        (manual == 'queued', 'manual_queued'),
        (manual == 'running', 'manual_running'),
    ):
        if active:
            flags.append(name)
    scheduled, schedule_state = {}, {}
    # A due turn always wins. For future starts, use the slowest recent
    # paid verification (including metering and retention), plus the same
    # handoff margin used below. Cold starts keep the conservative gate.
    recent = getattr(worker, 'verification_turn_seconds', ())
    required = max(recent) + HANDOFF_SECONDS if recent else None
    for name, due in (('discovery', worker.metrics.get('next_refresh_at')),
                      ('working', worker.quote_lane.get('next_working_check_at'))):
        if due:
            due = stamp(due)
            scheduled[name] = due.isoformat()
            schedule_state[name] = 'due' if due <= now else 'future'
            if due <= deadline:
                if required is None or (min(due, start) - now).total_seconds() <= required:
                    flags.append(name + '_due')
                elif evidence is not None:
                    evidence['before_scheduled_turn'] = dict(
                        checked_at=now.isoformat(), scheduled=scheduled, required_seconds=required,
                        deadline=deadline.isoformat(), stage='entry' if entering else 'recheck')
    ordinary = bool(flags)
    checkpoint = worker.experiment_late_waiting or late_protection_until(worker, at=now)
    if checkpoint:
        flags.append('checkpoint')
    if entering and worker.request_lock.locked():
        flags.append('request_lock')
    if entering and worker.page_in_progress:
        flags.append('page_in_progress')

    if control['source_paused']:
        reason = 'source_paused'
    elif control['stopped']:
        reason = 'stopped'
    elif (service.workers.get('sportsgameodds') is not worker or not service.config['enabled']
          or aggregate_provider(service.config) != 'sportsgameodds'
          or league not in aggregate_scope(service.config)):
        reason = 'sgo_out_of_scope'
    elif now >= deadline:
        reason = 'deadline_expired'
    elif now >= start:
        reason = 'sgo_game_started'
    elif (worker.account_rebind or worker.collector is None or worker.ledger is None
          or worker.window_id is None or worker.metrics.get('worker_state', 'running') != 'running'):
        reason = 'sgo_not_ready'
    elif ordinary:
        reason = 'sgo_ordinary_busy'
    elif checkpoint:
        reason = 'sgo_checkpoint_due'
    elif flags:
        reason = 'sgo_request_in_flight'
    else:
        return now
    if evidence is not None:
        evidence['reader_gate'] = dict(
            checked_at=now.isoformat(), deadline=deadline.isoformat(),
            remaining_ms=round((deadline - now).total_seconds() * 1000, 3),
            stage='entry' if entering else 'recheck', flags=flags, scheduled=scheduled,
            schedule_state=schedule_state, required_seconds=required, reason=reason)
    raise Blocked(reason)


BUSY = {'sgo_ordinary_busy', 'sgo_request_in_flight', 'sgo_checkpoint_due'}
TRACE_LIMIT = 16
SAMPLE_SECONDS = .05
# Six observed working-page handoffs cleared in 51–140 ms. Allow the
# next sample after that range, without waiting behind a scheduled turn.
HANDOFF_SECONDS = .2


async def _enter(worker, league, start, deadline, evidence):
    """Probe only a finishing ordinary page. Never queue on its lock."""
    loop = asyncio.get_running_loop()
    until = loop.time() + HANDOFF_SECONDS
    while True:
        try:
            _check_worker(worker, league, start, deadline, entering=True, evidence=evidence)
        except Blocked as exc:
            gate = evidence['reader_gate']
            if (str(exc) != 'sgo_ordinary_busy'
                    or set(gate['flags']) != {'working_due', 'request_lock', 'page_in_progress'}
                    or stamp(gate['scheduled']['working']) > stamp(gate['checked_at'])
                    or gate['remaining_ms'] <= HANDOFF_SECONDS * 1000
                    or loop.time() >= until):
                raise
            evidence.setdefault('initial_reader_gate', gate)
            await asyncio.sleep(min(SAMPLE_SECONDS, max(0, until-loop.time())))
        else:
            evidence.pop('reader_gate', None)
            return


class ReaderWatch:
    """Observe scheduling only. No locks, ledger queries, reservations, retries or verdict edits."""

    def __init__(self):
        self.tasks = set()

    def observe(self, worker, league, start, deadline, gate):
        if len(self.tasks) >= TRACE_LIMIT:
            gate['observation'] = 'capacity'
            return
        gate['trace_id'] = uuid4().hex
        task = asyncio.create_task(self._observe(worker, league, start, deadline, dict(gate)))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _observe(self, worker, league, start, deadline, gate):
        checked = stamp(gate['checked_at'])
        last = checked
        trace = dict(trace_id=gate['trace_id'], checked_at=gate['checked_at'], first_clear_at=None,
                     samples=0, max_gap_ms=0, state='deadline_expired')
        try:
            # The monotonic bound also handles a paused or regressing wall clock.
            async with asyncio.timeout(max(0, min(5, (deadline - checked).total_seconds()))):
                while True:
                    await asyncio.sleep(SAMPLE_SECONDS)
                    now = worker.now()
                    trace['max_gap_ms'] = max(trace['max_gap_ms'], round((now-last).total_seconds()*1000, 3))
                    trace['samples'] += 1
                    last = now
                    try:
                        at = _check_worker(worker, league, start, deadline, entering=True)
                    except Blocked as exc:
                        if str(exc) in BUSY:
                            continue
                        trace['state'] = str(exc)
                    else:
                        trace.update(first_clear_at=at.isoformat(), state='reader_clear',
                                     remaining_ms=round((deadline-at).total_seconds()*1000, 3))
                    break
        except TimeoutError:
            pass
        except asyncio.CancelledError:
            trace['state'] = 'interrupted'
            raise
        except Exception as exc:
            trace['state'] = 'unavailable'
            failure(__name__, 'watch_sportsbook_reader', exc)
        finally:
            recent = worker.metrics.setdefault('availability_reader_traces', [])
            recent.append(trace)
            del recent[:-TRACE_LIMIT]

    async def close(self):
        await cancel_and_join(*self.tasks)


def _check_event(page, event_id, league, start):
    # The API ignores phase and start-time filters on explicit event IDs.
    if not page.events:
        raise Blocked('sgo_event_missing')
    if not matches_single_event(page, event_id):
        raise Blocked('sgo_event_mismatch')
    event, = page.events
    if event['league'] != league or stamp(event['starts_at']) != start:
        raise Blocked('sgo_event_mismatch')
    if (event['phase'] != 'pregame' or stamp(page.received_at) >= start
            or any(event['status'].get(flag) for flag in (
                'cancelled', 'canceled', 'completed', 'ended', 'finalized', 'postponed', 'suspended', 'delayed'))):
        raise Blocked('sgo_event_unavailable')


async def _read(worker, event_id, league, start, deadline, allowed, evidence, freeze, markets, weak_only, pull_id=None):
    params = worker.params(event_ids=[event_id], include_alternates=True)
    params['bookmakerID'] = ','.join(BEST_BOOKS)
    protected = _protected(worker)
    on_dispatch = {}

    def remaining():
        return (deadline - worker.now()).total_seconds()

    async def eligible(_):
        nonlocal protected
        on_dispatch.clear()
        _check_worker(worker, league, start, deadline, evidence=evidence)
        allowance = _admit(worker, worker.now(), markets=markets, weak_only=weak_only, evidence=evidence,
                           on_dispatch=on_dispatch,
                           recovered=('initial_reader_gate' in evidence or 'before_scheduled_turn' in evidence))
        if allowance:
            # Apply projected turn demand to stricter provider intervals
            # when the real reservation is taken after the account read.
            protected = allowance
        return True

    async def authority(check):
        async with asyncio.timeout(remaining()):
            if reason := await check():
                raise Blocked(reason)
        _check_worker(worker, league, start, deadline, evidence=evidence)

    async def usage():
        await authority(allowed)
        async with asyncio.timeout(remaining()):
            observed = await worker.collector.account_usage()
        # A verified account reset can rebind the owning worker during usage.
        collector.window_id = worker.window_id
        return observed

    async def reserved(_):
        await authority(freeze or allowed)
        # The ledger already includes this request. Do not count it twice.
        objects, requests = _protected(worker)
        if objects > protected[0] or requests > protected[1]:
            raise Blocked('sgo_checkpoint_due')
        budget_admit(worker.ledger, worker.window_id, objects, worker.now())
        return True

    def progress(stage, attempt, at, status=None):
        if stage == 'attempt':
            if markets:
                worker.availability_rate_hint = on_dispatch.get('rate_hint')
            # Once dispatched, the charge is unknown until ledger settlement.
            evidence.update(request_id=attempt, requested_at=at, credits=None)
        else:
            evidence.update(received_at=at, http_status=status)

    async def retain(request, response):
        receipt = await worker.retain_original(request, response)
        evidence['receipt_sha256'] = receipt.get('receipt_sha256')
        return receipt

    collector = GuardedPageCollector(
        worker.ledger, worker.window_id, worker.transport, controls=worker.controls,
        account_usage=usage, eligible=eligible, eligible_after_reservation=reserved,
        protect_capacity=lambda: protected, plan_ordinary=True, expected_reset_day=worker.expected_reset_day,
        request_deadline=lambda: deadline, receipt_retainer=retain)
    collector.observe_progress = progress
    if pull_id:
        collector.pull_id = pull_id
    try:
        page = await collector.fetch(params, worker.key, lane=LANE)
    except ValueError:
        # A provider returning extra events can overrun the reservation. The
        # ledger pauses collection and keeps the observed charge on hold.
        if evidence['request_id']:
            for hold in worker.ledger.holds(worker.window_id):
                if hold['id'] == evidence['request_id'] and hold['status'] == 'overrun':
                    evidence['credits'] = hold['charged']
                    raise Blocked('sgo_credit_overrun') from None
        raise
    evidence.update(receipt_sha256=page.receipt_sha256, credits=response_object_charge(len(page.events)))
    _check_event(page, event_id, league, start)
    return page


async def fetch(service, *, event_id, league, starts_at, deadline, allowed, watch=None, freeze=None,
                markets=False, weak_only=False, pull_id=None):
    """Return JSON-safe transport evidence and a parsed Page or None."""
    evidence = dict(status='unverified', reason=None, event_id=event_id, request_id=None,
                    requested_at=None, received_at=None, receipt_sha256=None, credits=0)
    try:
        if 'sportsgameodds' in service.paused_sources:
            raise Blocked('source_paused')
        worker = service.workers.get('sportsgameodds')
        if not worker:
            raise Blocked('sgo_not_ready')
        if not isinstance(event_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', event_id):
            raise Blocked('sgo_event_id_invalid')
        start, deadline = stamp(starts_at), stamp(deadline)
        await _enter(worker, league, start, deadline, evidence)
        async with worker.request_lock:
            worker.availability_in_progress = worker.page_in_progress = True
            loop = asyncio.get_running_loop()
            entered = loop.time()
            try:
                page = await _read(worker, event_id, league, start, deadline, allowed, evidence, freeze, markets, weak_only, pull_id)
                if not hasattr(worker, 'verification_turn_seconds'):
                    worker.verification_turn_seconds = deque(maxlen=TRACE_LIMIT)
            finally:
                worker.availability_in_progress = worker.page_in_progress = False
                if evidence.get('request_id') and hasattr(worker, 'verification_turn_seconds'):
                    duration = loop.time() - entered
                    worker.verification_turn_seconds.append(duration)
                    evidence['turn_seconds'] = duration
        return dict(evidence, status='received'), page
    except asyncio.CancelledError as exc:
        raise Interrupted(evidence) from exc
    except (Blocked, ActivityBudgetDelayed) as exc:
        evidence['reason'] = str(exc)
        if (watch and str(exc) in BUSY and 'reader_gate' in evidence
                and evidence['request_id'] is None):
            watch.observe(worker, league, start, deadline, evidence['reader_gate'])
    except AccountAdmissionDelayed as exc:
        evidence['reason'] = ('deadline_expired' if exc.reason_code == 'sgo_ordinary_turn_expired'
                              else exc.reason_code)
        if exc.retry_at:
            evidence['retry_at'] = exc.retry_at.isoformat()
    except TimeoutError:
        evidence['reason'] = 'deadline_expired'
    except InvalidProviderPage:
        evidence['reason'] = 'sgo_invalid_response'
    except TransportFailure as exc:
        evidence['reason'] = 'sgo_timeout' if exc.reason == 'turn_deadline' else 'sgo_transport_failed'
    except Exception as exc:
        failure(__name__, 'availability_sgo', exc)
        refused = evidence.get('http_status', 200) != 200
        evidence['reason'] = 'sgo_http_error' if refused else 'sgo_unavailable'
    return evidence, None
