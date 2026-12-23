"""One fresh, guarded SportsGameOdds event read for committed observations.

The caller owns cohort membership and per-observation timing. This module
never joins an earlier request, retries, or publishes into ordinary prices.
"""
import asyncio
from datetime import timedelta
import re

from app.comparison.sgo_reference import BEST_BOOKS
from app.diagnostics import failure
from app.storage.store import stamp

from .activity_collector import ActivityBudgetDelayed, budget_admit
from .current_policy import aggregate_provider, aggregate_scope
from .experiment_acquisition import late_protection_until
from .native_reference_refresh import DISTANT_EVENT_BATCH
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


def _admit(worker, at):
    """Apply study-only ceilings inside the shared slot, before reservation."""
    ledger, window = worker.ledger, worker.window_id
    objects, requests = _protected(worker)
    budget_admit(ledger, window, 1 + objects, at)
    if ledger.request_capacity(window, now=at)['available'] < 1 + requests:
        raise Blocked('sgo_request_headroom')
    cycle = ledger.rolling_objects(window, since=at - timedelta(minutes=15), lane=LANE)
    if cycle >= STUDY_CYCLE_OBJECTS:
        raise Blocked('sgo_verification_cycle_budget')
    day = ledger.rolling_objects(window, since=operating_day_start(at), include_since=True, lane=LANE)
    plan = worker.ordinary_planning_snapshot(at)
    if day >= plan['daily_allowance'] // 10:
        raise Blocked('sgo_verification_daily_budget')


def _check_worker(worker, league, start, deadline):
    control = worker.controls()
    if control['source_paused']:
        raise Blocked('source_paused')
    if control['stopped']:
        raise Blocked('stopped')
    service = worker.service
    if (service.workers.get('sportsgameodds') is not worker or not service.config['enabled']
            or aggregate_provider(service.config) != 'sportsgameodds'
            or league not in aggregate_scope(service.config)):
        raise Blocked('sgo_out_of_scope')
    now = worker.now()
    if now >= deadline:
        raise Blocked('deadline_expired')
    if now >= start:
        raise Blocked('sgo_game_started')
    if (worker.account_rebind or worker.collector is None or worker.ledger is None
            or worker.window_id is None or worker.metrics.get('worker_state', 'running') != 'running'):
        raise Blocked('sgo_not_ready')
    manual = worker.metrics.get('manual_reference_refresh') or {}
    ordinary_due = worker.metrics.get('next_refresh_at'), worker.quote_lane.get('next_working_check_at')
    if (worker.collection_run or worker.storage_interval_requested or worker.pending_publication
            or manual.get('state') in ('queued', 'running')
            or any(due and stamp(due) <= deadline for due in ordinary_due)):
        raise Blocked('sgo_ordinary_busy')
    if worker.experiment_late_waiting or late_protection_until(worker, at=now):
        raise Blocked('sgo_checkpoint_due')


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


async def _read(worker, event_id, league, start, deadline, allowed, evidence):
    params = worker.params(event_ids=[event_id], include_alternates=True)
    params['bookmakerID'] = ','.join(BEST_BOOKS)
    protected = _protected(worker)

    def remaining():
        return (deadline - worker.now()).total_seconds()

    async def eligible(_):
        _check_worker(worker, league, start, deadline)
        _admit(worker, worker.now())
        return True

    async def authority():
        async with asyncio.timeout(remaining()):
            if reason := await allowed():
                raise Blocked(reason)
        _check_worker(worker, league, start, deadline)

    async def usage():
        await authority()
        async with asyncio.timeout(remaining()):
            observed = await worker.collector.account_usage()
        # A verified account reset can rebind the owning worker during usage.
        collector.window_id = worker.window_id
        return observed

    async def reserved(_):
        await authority()
        # The ledger already includes this request. Do not count it twice.
        objects, requests = _protected(worker)
        if objects > protected[0] or requests > protected[1]:
            raise Blocked('sgo_checkpoint_due')
        budget_admit(worker.ledger, worker.window_id, objects, worker.now())
        return True

    def progress(stage, attempt, at, status=None):
        if stage == 'attempt':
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


async def fetch(service, *, event_id, league, starts_at, deadline, allowed):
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
        _check_worker(worker, league, start, deadline)
        if worker.request_lock.locked() or worker.page_in_progress:
            raise Blocked('sgo_request_in_flight')
        async with worker.request_lock:
            worker.availability_in_progress = worker.page_in_progress = True
            try:
                page = await _read(worker, event_id, league, start, deadline, allowed, evidence)
            finally:
                worker.availability_in_progress = worker.page_in_progress = False
        return dict(evidence, status='received'), page
    except asyncio.CancelledError as exc:
        raise Interrupted(evidence) from exc
    except (Blocked, ActivityBudgetDelayed) as exc:
        evidence['reason'] = str(exc)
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
