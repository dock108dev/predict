"""Runtime owner for bounded SGO discovery and current-row ingestion.

Paid dispatch requires fresh provider account limits and durable admission. This
worker does not infer absent events from pagination and never withdraws rows
from an incomplete, moving, or successful-but-not-snapshot traversal.
"""
import asyncio
from collections import Counter
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import sqlite3
from time import monotonic
from uuid import uuid4

from .current_ingress import call, operation
from .current_policy import DEFAULT, ROOT, PregameWindowClosed, aggregate_scope, live_enabled, source_paused
from .sportsgameodds_adapter import SGO_PAGE_ADMITTED, Traversal, clock_sample, exact_event_retrieval
from .sportsgameodds_collector import (
    AccountAdmissionDelayed, DailyObjectPacing, DiscoveryScopeMismatch, GuardedPageCollector,
    InvalidProviderPage, RejectedCursor, usage_admission_delay,
)
from .sportsgameodds_current_rows import current_rows
from .sportsgameodds_ledger import ObjectLedger, UsageMismatch
from . import sportsgameodds_schedule as scheduling
from .sportsgameodds_schedule import (
    PLANNED_FRACTION, REFRESH_TARGET, EventDue, budgeted_policy, daily_allowance,
    discovery_interval, due_events, poll_slot, response_object_charge,
)
from .sportsgameodds_transport import ODD_IDS, SportsgameoddsTransport
from .sportsgameodds_transport import TransportFailure
from .sportsgameodds_usage import read_usage
from app.comparison.reference_scope import REQUEST_BOOKS
from app.diagnostics import failure

ALTERNATE_REFRESH_BOOKS = REQUEST_BOOKS
ALTERNATE_REFRESH_WINDOW = timedelta(hours=2)
SCAN_INTERVAL = timedelta(minutes=1)
PUBLICATION_WAIT = timedelta(seconds=60)


def credential():
    key_format = r'[A-Za-z0-9_-]{1,1024}'
    from .service_secrets import read_file
    value = read_file('sportsgameodds')
    if value is not None or (value := os.environ.get('SPORTSGAMEODDS_API_KEY')):
        value = value.strip()
        if not re.fullmatch(key_format, value):
            raise ValueError('SportsGameOdds credential unavailable')
        return value
    from .credential_handoff import git_executable
    import stat
    import subprocess
    path = ROOT / '.env'
    try:
        git = git_executable()
        ignored = subprocess.run([git, 'check-ignore', '--quiet', '--no-index', '.env'], cwd=ROOT,
                                 stderr=subprocess.DEVNULL)
        tracked = subprocess.run([git, 'ls-files', '--error-unmatch', '.env'], cwd=ROOT,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if ignored.returncode or tracked.returncode != 1:
            raise ValueError('SportsGameOdds credential unavailable')
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as secret:
            info = os.fstat(secret.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_size > 65536):
                raise ValueError('SportsGameOdds credential unavailable')
            raw = secret.read(65537)
        if len(raw) > 65536:
            raise ValueError('SportsGameOdds credential unavailable')
        lines = raw.decode('utf-8').splitlines()
    except (OSError, UnicodeError):
        raise ValueError('SportsGameOdds credential unavailable') from None
    entries = [line.split('=', 1)[1].strip().strip("\"'") for line in lines
               if re.match(r'^\s*(?:export\s+)?SPORTSGAMEODDS_API_KEY\s*=', line)]
    if len(entries) != 1 or not re.fullmatch(key_format, entries[0]):
        raise ValueError('SportsGameOdds credential unavailable')
    return entries[0]


def clock():
    return datetime.now(timezone.utc)


def _can_resume_source():
    from app.storage.store import connect

    with connect() as db:
        row = db.execute("""SELECT state FROM public.current_source_status
            WHERE venue='sportsgameodds'""").fetchone()
    return bool(row and row['state'].get('reason_code') == 'sgo_connecting'
                and row['state'].get('can_resume') is True)


def retained_schedule(scope, now, limit, *, include_live=False):
    """Seed polling from retained receipts; never restore quote authority.

    Keep the frame identity needed to isolate a rejected exact refresh
    after restart. Its receipt orders polling and never advances freshness.
    """
    from app.storage.store import connect
    with connect() as db:
        rows = db.execute('''WITH schedule AS (
                SELECT f.event_id,
                    COALESCE(f.facts#>>'{event_context,league}',e.competition) AS league,
                    COALESCE(f.facts->>'starts_at',e.scheduled_start) AS starts_at,
                    f.facts->>'received_at' AS received_at,
                    f.facts#>'{event_context,teams}' AS teams,
                    f.facts#>'{event_context,game_number}' AS game_number,
                    f.facts#>>'{event_context,phase}' AS phase,
                    f.facts#>'{event_context,status}' AS status
                FROM current_sgo_event_frame f
                LEFT JOIN current_event e ON e.native_event_id=f.event_id AND e.provider='sportsgameodds'
            )
            SELECT * FROM schedule WHERE league=ANY(%s)
              AND starts_at::timestamptz >= %s
              AND (%s OR (phase='pregame' AND starts_at::timestamptz > %s))
              AND status->'ended' IS DISTINCT FROM 'true'::jsonb
              AND status->'completed' IS DISTINCT FROM 'true'::jsonb
              AND status->'cancelled' IS DISTINCT FROM 'true'::jsonb
            ORDER BY starts_at::timestamptz,event_id LIMIT %s''',
            (list(scope), now-timedelta(hours=12) if include_live else now, include_live, now, limit+1)).fetchall()
    result = {row['event_id']: dict(row, phase=row['phase'] or 'unknown', status=row['status'] or {})
              for row in rows[:limit]}
    return result, len(rows) > limit


class SportsGameOddsWorker:
    ingress_source = 'sportsgameodds'
    # Owner's observed billing day is an estimate, separate from meter authority.
    expected_reset_day = 12
    # Free capture was >10 MB for five events; paid breadth is unmeasured.
    page_limit = 2
    max_pages = 10
    max_events = 2000
    # One discovery walk can cover the 2,000-event schedule in two-event pages.
    max_discovery_pages = 1000

    def __init__(self, service, *, key_loader=credential, usage_reader=read_usage,
                 transport=None, ledger_path=None, study_path=None, now=clock, activity_reader=None):
        self.service = service
        self.key_loader = key_loader
        self.usage_reader = usage_reader
        self.transport = transport or SportsgameoddsTransport()
        self.owns_transport = transport is None
        self.ledger_path = Path(ledger_path or ROOT / '.local/predict-odds/sportsgameodds-ledger.sqlite3')
        # Evidence follows the injected ledger namespace. Disposable workers
        # cannot accidentally retain synthetic responses in the owner's store.
        self.original_response_root = self.ledger_path.parent / 'original-responses'
        self.now = now
        self.closed = False
        self.metrics = {'state':'connecting', 'requests':0, 'pages':0, 'events':0,
                        'records':0, 'excluded':0, 'next_refresh_at':None,
                        'quote_lane': dict(provider='sportsgameodds', state='starting'),
                        'alternate_refresh': dict(resolved_requests=0, returned_events=0,
                            received_alternate_rows=0, admitted_alternate_rows=0, admitted_available_alternate_rows=0,
                            duplicate_alternate_rows=0, conflicting_alternate_lines=0, ignored_bookmaker_groups=0,
                            largest_page_bytes=0, bookmaker_filter=list(ALTERNATE_REFRESH_BOOKS),
                            vendor_consensus_contributors='unspecified_for_filtered_response')}
        self.phase = 'initializing'
        self.page_in_progress = False
        self.pending_publication = None
        self.storage_interval_requested = False
        self.ledger = None
        self.window_id = None
        self.account_reset_at = None
        self.account_limit = None
        self.account_rebind = False
        self._first_zero_usage = None
        self.study_path = Path(study_path or ROOT / '.local/predict-odds/diagnostics/sgo-refresh-study.sqlite3')
        self.collector = None
        self.events = {}
        self.discovery_at = {}
        self.discovery_progress = {}
        self.discovery_next_league = None
        self.key = None
        self.account_id = None
        self.request_limit = 1
        self.collection_run = None
        self.manual_reference_dispatch = None
        self.manual_reference_slate = None
        self.manual_reference_batch = None
        self.ordinary_dispatch_deadline = None
        self.ordinary_page_lease = None
        self.activity_status = None
        self.activity_reader = activity_reader
        # Ordinary collection and the scheduled experiment share one paid
        # request slot. The study reserves projected capacity among its own
        # jobs. Ordinary work checks actual ledger exposure.
        self.request_lock = asyncio.Lock()
        self.experiment_late_waiting = False
        self.experiment_late_windows = ()
        self.experiment_reserved_objects = 0
        self.experiment_reserved_requests = 0

    def controls(self):
        return {'stopped': self.closed or not self.service.dispatch or self.service.globally_stopped
                or (self.storage_interval_requested and not self.page_in_progress),
                'source_paused': 'sportsgameodds' in self.service.paused_sources}

    def queue_manual_reference_refresh(self):
        """Accept one operator request without dispatching provider traffic."""
        from app.dashboard.current_state import SelectionError
        control = self.controls()
        if (control['stopped'] or control['source_paused']
                or not getattr(self.service, 'activity_mode_enabled', False)):
            raise SelectionError(409, 'sgo_refresh_unavailable',
                                 'SportsGameOdds working refresh is stopped, paused, or disabled.')
        pending = self.metrics.get('manual_reference_refresh') or {}
        if pending.get('state') in ('queued', 'running'):
            return dict(pending)
        request = dict(id=str(uuid4()), state='queued', requested_at=self.now().isoformat())
        self.manual_reference_slate = None
        self.manual_reference_batch = None
        # Protect the queue-to-SQL budget, including the gaps between pages.
        # A stalled or repeated request must leave time for recovery work.
        now = monotonic()
        if now >= getattr(self.service, 'sgo_refresh_priority_next', 0):
            self.service.sgo_refresh_priority_until = now + 25
            self.service.sgo_refresh_priority_next = now + 60
        self.metrics['manual_reference_refresh'] = request
        return dict(request)

    def start_manual_reference_refresh(self, event_ids, at):
        self.manual_reference_slate = list(event_ids)
        self.metrics['manual_reference_refresh'].update(state='running', started_at=at.isoformat(), reason=None,
            planned_events=len(event_ids), eligible_event_ids=event_ids[:128], requested_events=0,
            returned_events=0, committed_events=0, unrequested_events=len(event_ids), missing_events=0,
            page_count=0, pages=[], charged_objects=0)

    def finish_manual_reference_refresh(self, reason=None):
        result = self.metrics['manual_reference_refresh']
        result.pop('retry_at', None)
        planned = result.get('planned_events', 0)
        if not reason and result['returned_events'] < planned:
            reason = 'sgo_exact_event_retrieval_incomplete'
        if not reason and result['committed_events'] < planned:
            reason = 'sgo_reference_commit_unconfirmed'
        state = ('complete' if not reason else 'partial' if result.get('returned_events') else 'failed')
        result.update(state=state, reason=reason, completed_at=self.now().isoformat())
        self.service.sgo_refresh_priority_until = 0
        self.manual_reference_slate = None
        self.manual_reference_batch = None

    def _manual_reference_commit_proof(self, batch, timings, received_at):
        """Prove event coverage from the exact admitted receipt and its current quotes."""
        from app.storage.store import connect

        with connect() as db, db.transaction():
            db.execute('SET TRANSACTION READ ONLY')
            db.execute("SET LOCAL statement_timeout='2s'")
            receipt = db.execute('''SELECT membership FROM public.market_pull_receipt
                WHERE (pull_id,attempt_id,receipt_sha256)=(%s,%s,%s) AND received_at=%s''',
                (timings['pull_id'],timings['attempt_id'],timings['receipt_sha256'],received_at)).fetchone()
            if not receipt:
                return {}
            # On the ordinary path, probe only the validated page (mains and
            # alternates). A restart may recover a commit without its input
            # rows. Keep the event scan for that case. Both paths still have
            # to prove current authority against the persisted receipt.
            source, args = 'public.sgo_quote_revision', ()
            if 'proof_ids' in batch and batch['attempt_id'] == timings['attempt_id']:
                source = '''unnest(%s::text[]) input(quote_id)
                    CROSS JOIN LATERAL (SELECT event_id,facts,is_current,checked_receipt_sha256,checked_order
                        FROM public.sgo_quote_revision q
                        WHERE q.id=input.quote_id AND q.is_current LIMIT 1) head'''
                args = (batch['proof_ids'],)
            return {row['event_id']:row['families'] for row in db.execute(f'''
                SELECT event_id,array_agg(DISTINCT facts->>'market' ORDER BY facts->>'market') families
                FROM {source} WHERE event_id=ANY(%s) AND is_current
                AND checked_receipt_sha256=%s AND checked_order=EXTRACT(EPOCH FROM %s::timestamptz)
                AND facts->'available'='true'::jsonb AND facts->>'period'='game'
                AND facts->>'market' IN ('moneyline','spread','total') GROUP BY event_id''',
                (*args, sorted(set(batch['requested_event_ids']) & set(receipt['membership']['event_ids'])),
                 timings['receipt_sha256'],received_at))}

    async def record_manual_reference_page(self, batch, timings, *, received_at=None, returned=(), reason=None):
        from psycopg import Error as DatabaseError
        from .bulk_checkpoint import owned_thread

        current = self.metrics.get('manual_reference_refresh') or batch.get('operation')
        if current is None or current['id'] != batch['id']:
            return
        self.metrics['manual_reference_refresh'] = current
        expected = set(batch['requested_event_ids'])
        returned = set(returned) & expected
        confirmation = timings.get('reference_confirmation') or {}
        confirmed = confirmation.get('event_id')
        proof = {}
        if received_at and (timings.get('sql_committed_at') or timings.get('sql_commit_observed_at')):
            try:
                proof = await owned_thread(self._manual_reference_commit_proof, batch, timings, received_at)
            except DatabaseError as error:
                failure(__name__, 'sgo_manual_reference_commit_proof', error)
            if confirmed in returned and confirmed not in proof:
                # The paid transaction itself retained this exact quote witness.
                proof[confirmed] = []
        result = dict(requested_event_ids=batch['requested_event_ids'], returned_event_ids=sorted(returned),
                      confirmed_event_ids=sorted(proof), confirmed_families=proof,
                      received_at=received_at, reason=reason)
        attempt_fields = ('pull_id', 'attempt_id', 'receipt_sha256', 'request_started_at', 'http_seconds',
                          'reference_rows', 'sql_committed_at', 'sql_commit_observed_at')
        for key in attempt_fields:
            if (value := timings.get(key, batch.get(key))) is not None:
                result[key] = value
        if received_at and expected != returned and not reason:
            result['reason'] = 'sgo_exact_event_retrieval_incomplete'
        elif received_at and any(event not in proof for event in returned) and not reason:
            result['reason'] = 'sgo_reference_commit_unconfirmed'
        requested = len(expected) if received_at or result.get('request_started_at') else 0
        current['requested_events'] += requested
        current['returned_events'] += len(returned)
        current['committed_events'] += len(proof)
        current['unrequested_events'] = current['planned_events'] - current['requested_events']
        current['missing_events'] = current['requested_events'] - current['returned_events']
        current['charged_objects'] += timings.get('charged_objects', 0)
        if requested:
            current['page_count'] += 1
            current['pages'] = [*current['pages'][-15:], result]
            # A failed request may have no receipt or commit. Prior successful
            # attempts remain in pages, never in the latest attempt's clocks.
            for key in (*attempt_fields, 'received_at'):
                if key in result:
                    current[key] = result[key]
                else:
                    current.pop(key, None)
        self.manual_reference_batch = None
        if self.manual_reference_slate is None:
            self.finish_manual_reference_refresh(reason or ('sgo_manual_worker_interrupted' if current['unrequested_events'] else None))
            return
        self.manual_reference_slate = [event_id for event_id in self.manual_reference_slate if event_id not in expected]
        if reason or not self.manual_reference_slate:
            self.finish_manual_reference_refresh(reason)
        else:
            current['reason'] = None

    def event_in_scope(self, event, at):
        if getattr(self.service, 'activity_mode_enabled', False):
            return event['phase'] == 'pregame' and at < datetime.fromisoformat(event['starts_at'])
        return live_enabled(self.service.config) or (
            event['phase'] == 'pregame' and at < datetime.fromisoformat(event['starts_at']))

    def request_in_scope(self, params):
        if getattr(self.service, 'activity_mode_enabled', False):
            from .activity_mode import eligible, read_control
            try:
                status = (self.activity_reader or read_control)(at=self.now())
            except Exception:
                raise RuntimeError('activity control unavailable') from None
            if 'leagueID' in params:
                return params.get('started') is False and params.get('live') is False and 'startsAfter' in params
            if self.collection_run and self.collection_run['kind'] == 'live':
                events = [self.events[eid] for eid in params['eventIDs'].split(',') if eid in self.events]
                return len(events) == len(params['eventIDs'].split(',')) and len(eligible(events,status,at=self.now())) == len(events)
            return all(eid in self.events and self.event_in_scope(self.events[eid], self.now()) for eid in params['eventIDs'].split(','))
        if live_enabled(self.service.config):
            return True
        if 'leagueID' in params:
            return params.get('started') is False and params.get('live') is False and 'startsAfter' in params
        # The provider ignores phase and start filters on exact event-ID requests.
        at = self.now()
        return all(event_id in self.events and self.event_in_scope(self.events[event_id], at)
                   for event_id in params['eventIDs'].split(','))

    async def request_in_scope_async(self, params):
        if getattr(self.service, 'activity_mode_enabled', False):
            from .bulk_checkpoint import owned_thread
            return await owned_thread(self.request_in_scope, params)
        return self.request_in_scope(params)

    async def dispatch_in_scope(self, params):
        from psycopg.errors import LockNotAvailable, QueryCanceled

        from .activity_collector import ActivityBudgetDelayed, OrdinaryStorageBusy, budget_admit
        from .bulk_checkpoint import owned_thread

        if not await self.request_in_scope_async(params):
            return False
        # The current request's hold is already part of rolling exposure.
        budget_admit(self.ledger, self.window_id, 0, self.now())
        try:
            renewed = await owned_thread(self._renew_pull, self.collector.pull_id)
        except (LockNotAvailable, QueryCanceled) as exc:
            raise OrdinaryStorageBusy(self.now()+timedelta(seconds=5)) from exc
        if not renewed:
            raise ValueError('ordinary_page_storage_reservation_expired')
        if self.ordinary_dispatch_deadline is not None and self.now() >= self.ordinary_dispatch_deadline:
            raise ActivityBudgetDelayed('sgo_ordinary_turn_expired', self.now())
        return True

    def _renew_pull(self, pull_id):
        from app.storage.acquisition_snapshot import renew_ordinary_page
        from app.storage.store import connect

        with connect() as db:
            return renew_ordinary_page(db, pull_id, lease_id=self.ordinary_page_lease)

    def request_storage_interval(self):
        """Let the owned page settle and publish, then prevent another dispatch."""
        self.storage_interval_requested = True
        return not self.page_in_progress

    async def usage(self):
        if self.controls()['stopped'] or self.controls()['source_paused']:
            raise RuntimeError('collection stopped or source paused')
        # /account/usage is exempt from provider rate limits. Paid event
        # requests still reserve their own durable rate slot in the ledger.
        return await self.usage_reader(self.key)

    async def retain_original(self, params, response):
        from .bulk_checkpoint import owned_thread
        from .original_receipts import capture
        self.metrics['original_receipt'] = await owned_thread(
            capture, params, response, root=self.original_response_root)
        return self.metrics['original_receipt']

    async def initialize(self):
        key = self.key_loader()
        if self.key != key:
            self._first_zero_usage = None
        self.key = key
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.ledger = ObjectLedger(self.ledger_path)
        self.pending_publication = self.ledger.working_publication()
        if entry := self.pending_publication:
            self.quote_lane.update(state='backoff', phase='publication', reason='sgo_publication_retry_pending',
                                   interrupted_through=entry['interrupted_through'], retry_at=entry['retry_at'],
                                   last_accepted_at=entry['received_at'])
        self.account_id = self.ledger.account_identity()
        self.ledger.recover_interrupted(self.account_id, now=self.now(),
                                       minimum_age=getattr(self.transport, 'timeout_seconds', 30))
        observed, self.window_id = await self.observe_account()
        self.account_reset_at = observed['reset_at']
        self.account_limit = observed['limit']
        self.account_rebind = False
        self.collector = GuardedPageCollector(self.ledger, self.window_id, self.transport,
                                              controls=self.controls, account_usage=self.dispatch_usage,
                                              eligible=self.request_in_scope_async,
                                              eligible_after_reservation=self.dispatch_in_scope,
                                              receipt_retainer=self.retain_original,
                                              plan_ordinary=getattr(self.service, 'activity_mode_enabled', False),
                                              expected_reset_day=self.expected_reset_day,
                                              request_deadline=lambda: self.ordinary_dispatch_deadline,
                                              account_health=self.record_account_admission)
        self.collector.observe_progress = self.note_quote_progress
        self.collector.working_publication = self._working_publication
        self.collector.adopt_working_publication = self._adopt_working_publication
        self.metrics.update(state='waiting', account_tier=observed.get('tier'),
                            reset_basis='provider_reported' if observed['reset_at'] else 'unreported')
        self._account_status()
        await self.update_study()

    async def observe_account(self):
        try:
            observed = await self.usage()
            self._usage_status(observed)
            window = self.reconcile_account(observed, initialize=True)
            self.ledger.apply_managed_account_buffer(window,
                expected_limit=scheduling.OWNER_ACCOUNT_LIMIT, buffer=scheduling.OWNER_ACCOUNT_BUFFER,
                observed=observed, now=self.now())
        except (RuntimeError, ValueError) as exc:
            delayed = usage_admission_delay(exc)
            self.record_account_admission(delayed)
            raise delayed from exc
        self.request_limit = observed['requests_per_minute']
        if self.metrics.get('account_admission', {}).get('reason_code') == 'sgo_account_usage_unreconciled':
            self.record_account_admission(None)
        return observed, window

    async def dispatch_usage(self):
        observed = await self.usage()
        self._usage_status(observed)
        if observed['reset_at'] != self.account_reset_at or observed['limit'] != self.account_limit:
            self.account_rebind = True
            fact = ('usage_reset_does_not_match_active_window' if observed['reset_at'] != self.account_reset_at
                    else 'usage_limit_does_not_match_active_window')
            raise AccountAdmissionDelayed('sgo_account_usage_unreconciled', fact=fact, observed_at=observed['at'])
        self.request_limit = observed['requests_per_minute']
        if observed['used'] == 0 and observed['reset_at'] is None:
            window = self.reconcile_account(observed)
            if window != self.window_id:
                self.window_id = window
                self.collector.window_id = window
        else:
            self._first_zero_usage = None
        return observed

    def reconcile_account(self, observed, *, initialize=False):
        at = self.now()
        try:
            window = self.ledger.select_account_window(observed, initialize=initialize, now=at)
        except RuntimeError:
            boundary = scheduling.current_expected_reset_boundary(at, self.expected_reset_day)
            bucket = observed.get('intervals', {}).get('per-month', {})
            if (boundary is None or observed['reset_at'] is not None or observed['used'] != 0
                    or bucket.get('used_objects') != 0 or bucket.get('used_requests') not in (None, 0)):
                self._first_zero_usage = None
                raise
            first = self._first_zero_usage
            span = (observed['at']-first['at']).total_seconds() if first else None
            if span is None or span < 0 or span > 180:
                self._first_zero_usage = observed
                raise
            if span < 60:
                raise
            try:
                window = self.ledger.reconcile_expected_zero_reset(first, observed, expected_boundary=boundary, now=at)
            except RuntimeError:
                self._first_zero_usage = observed
                raise
            self.metrics['verified_zero_reset'] = dict(observed_at=observed['at'].isoformat(),
                first_zero_at=first['at'].isoformat(), expected_boundary=boundary.isoformat())
        self._first_zero_usage = None
        return window

    async def refresh_account_if_due(self):
        if self.ledger is None or self.window_id is None:
            return
        reset = self.account_reset_at
        if self.account_rebind or (reset is not None and self.now() >= reset):
            async with self.request_lock:
                await self.initialize()

    async def observe_planning_account(self, at):
        """Refresh the exempt meter while ordinary turns cannot dispatch."""
        observed = self.metrics.get('provider_usage', {}).get('at')
        if self.request_lock.locked() or (observed and at - datetime.fromisoformat(observed) < timedelta(minutes=1)):
            return
        async with self.request_lock:
            try:
                observed = await self.dispatch_usage()
                window = self.ledger.select_account_window(observed, now=self.now())
                if window != self.window_id:
                    raise UsageMismatch('reconciled_window_differs_from_request_window', observed_at=observed['at'])
            except (RuntimeError, ValueError) as exc:
                self.record_account_admission(usage_admission_delay(exc))
                failure(__name__, 'sgo_planning_account_observation', exc)
            else:
                self.record_account_admission(None)
                self._account_status()
                return True
        return False

    def ordinary_planning_snapshot(self, at):
        from .activity_mode import OBJECTS_PER_15_MINUTES, OBJECTS_PER_DAY

        account = self.ledger.status(self.window_id)
        day = self.ledger.rolling_objects(self.window_id, since=at-timedelta(days=1))
        cycle = self.ledger.rolling_objects(self.window_id, since=at-timedelta(minutes=15))
        spend = self.ledger.rolling_objects(self.window_id, since=scheduling.operating_day_start(at), include_since=True)
        plan = scheduling.ordinary_object_plan(account, day_objects=spend, at=at,
                                              expected_reset_day=self.expected_reset_day)
        operational = max(0, min(OBJECTS_PER_DAY - day, OBJECTS_PER_15_MINUTES - cycle))
        if plan['available'] and not operational:
            plan['reason'] = 'operational_object_budget'
        plan['available'] = min(plan['available'], operational)
        plan['daily_allowance'] = min(plan['daily_allowance'], OBJECTS_PER_DAY)
        plan['rolling_24h_objects'] = day
        if account['held']:
            plan.update(available=0, reason='sgo_account_reservation_pending')
        elif account['paused'] or account['retry_after'] and at < account['retry_after']:
            plan.update(available=0, reason='sgo_provider_rate_limited')
        return plan

    async def publish_ordinary_plan_status(self, plan):
        reasons = {
            'sgo_ordinary_account_planning_limit': 'The SportsGameOdds working object plan is exhausted for this account period.',
            'sgo_ordinary_daily_planning_limit': 'The SportsGameOdds daily working object plan is exhausted.',
        }
        reason = plan['reason']
        previous = self.metrics.get('reason_code')
        # A temporary reservation defers the first plan until it settles.
        # A pause, outage or blocked plan still needs an accepted page.
        if (previous == 'sgo_connecting' and self.metrics.get('retained_schedule_events')
                and not self.metrics.get('resume_checked') and reason != 'sgo_account_reservation_pending'):
            self.metrics['resume_checked'] = True
            if (not reason and plan['available'] and plan['working_objects_per_day']
                    and not self.pending_publication and self.metrics.get('account_admission', {}).get('state') != 'blocked'
                    and not any(self.controls().values()) and await asyncio.to_thread(_can_resume_source)
                    and not any(self.controls().values())):
                await self.publish_reference_state('available', 'sgo_schedule_resumed',
                    'Sportsbook checks resumed. Existing comparisons retain their original receipt times.')
        if reason in reasons:
            await self.publish_reference_state('budget_delayed', reason, reasons[reason])
        elif previous in reasons:
            await self.publish_reference_state('waiting', 'sgo_awaiting_fresh_receipt',
                'The SportsGameOdds working plan reopened. Waiting for an accepted receipt.')

    async def publish_reference_state(self, state, code, reason):
        if self.metrics.get('reason_code') == code:
            return
        if self.service.database_mode:
            try:
                await call(self.service, self.provider_status, state, code, reason)
            except Exception as exc:
                failure(__name__, 'sgo_reference_state', exc)
                return
        self.metrics.update(state=state, reason_code=code)

    @staticmethod
    def reject_reference(event, reason):
        from app.storage.current_row_state import reject_reference
        from app.storage.store import connect

        with connect() as db, db.transaction():
            return reject_reference(db, event, reason)

    async def record_reference_interruption(self, exc):
        code = getattr(exc, 'reason_code', None)
        if code in {'sgo_account_usage_unreconciled', 'sgo_provider_interval_limit',
                    'sgo_provider_interval_usage_unreported', 'sgo_provider_interval_usage_stale',
                    'sgo_provider_rate_limited', 'sgo_account_object_allowance'}:
            await self.publish_reference_state('budget_delayed', code,
                'SportsGameOdds account or provider limits temporarily prevent reference updates.')
        elif isinstance(exc, TransportFailure) or str(exc) in ('provider response unsuccessful',
                                                               'provider page admission interrupted'):
            await self.publish_reference_state('unavailable', 'sgo_scan_interrupted',
                'No sportsbook update was accepted from the latest SportsGameOdds request.')

    def checkpoint_capacity(self):
        return self.experiment_reserved_objects, self.experiment_reserved_requests

    def record_account_admission(self, error):
        if getattr(error, 'reason_code', None) == 'sgo_protected_checkpoint_headroom':
            # An optional request yielding capacity is normal priority behavior.
            return
        metrics = dict(state='blocked' if error else 'ready', at=self.now().isoformat())
        if error:
            metrics.update(error.diagnostic())
            self.quote_lane.update(state='waiting', reason=error.reason_code,
                                   retry_at=metrics.get('retry_at'))
        self.metrics['account_admission'] = metrics

    @property
    def quote_lane(self):
        return self.metrics['quote_lane']

    def note_quote_progress(self, stage, attempt_id, at, status=None):
        lane = self.quote_lane
        if stage == 'attempt':
            manual_id = self.manual_reference_dispatch
            if manual_id and self.manual_reference_batch:
                self.manual_reference_batch.update(request_started_at=at, attempt_id=attempt_id)
            due = None if manual_id else ((self.collection_run or {}).get('monitor_slot_at')
                or self.metrics.get('dashboard_reference_refresh', {}).get('due_at')
                or self.metrics.get('next_refresh_at'))
            lane.update(state='running', phase='awaiting_response', reason=None,
                        last_attempt_at=at, scheduled_due_at=due, attempt_id=attempt_id,
                        retry_at=None, manual_request_id=manual_id)
        else:
            lane.update(phase='validating_response', last_response_at=at, response_status=status)

    def note_quote_commit(self, entry, timings):
        lane = self.quote_lane
        manual_id = entry.get('manual_request_id') or (entry.get('manual_reference_refresh') or {}).get('id')
        lane.update(state='receiving', phase='committed', reason=None, retry_at=None,
                    last_accepted_at=entry['received_at'], publication_due_at=None,
                    manual_request_id=manual_id,
                    committed_receipt=dict(pull_id=entry['pull_id'], attempt_id=entry['attempt_id'],
                                           receipt_sha256=entry['receipt_sha256']))
        if manual_id:
            lane['scheduled_due_at'] = None
        if confirmation := timings.get('reference_confirmation'):
            if at := timings.get('sql_committed_at'):
                lane['last_publication_at'] = at
            if at := timings.get('sql_commit_observed_at'):
                lane['last_commit_observed_at'] = at
            lane.update(committed_quote_receipt=lane['committed_receipt'],
                        last_committed_confirmation_at=entry['received_at'],
                        latest_revision=confirmation['revision'], latest_quote_id=confirmation['quote_id'],
                        latest_event_id=confirmation['event_id'])

    async def update_study(self, page=None, admitted_at=None):
        from .bulk_checkpoint import owned_thread
        from .sportsgameodds_study import observe, report

        try:
            self.metrics['late_pregame_study'] = (
                await owned_thread(observe,self.study_path,page,admitted_at) if page is not None
                else await owned_thread(report,self.study_path))
        except Exception as exc:
            failure(__name__, 'sgo_refresh_study', exc)
            self.metrics['late_pregame_study'] = dict(state='measurement_unavailable')

    def _usage_status(self, observed):
        # Only publish normalized, nonsecret, point-in-time account facts.
        self.metrics['provider_usage'] = {
            key: value.isoformat() if isinstance(value, datetime) else value
            for key, value in observed.items() if key in ('tier', 'limit', 'used', 'requests_per_minute', 'reset_at', 'at')
        }
        if 'intervals' in observed:
            self.metrics['provider_usage']['intervals'] = {
                name: {k: v.isoformat() if isinstance(v, datetime) else v for k, v in interval.items()}
                for name, interval in observed['intervals'].items()
            }

    def _account_status(self):
        if self.ledger is None or self.window_id is None:
            return
        value = self.ledger.status(self.window_id)
        self.metrics['objects'] = {k: v.isoformat() if isinstance(v, datetime) else v for k,v in value.items()}
        self.metrics['object_holds'] = self.ledger.holds(self.window_id)
        self.metrics['object_interruptions'] = self.ledger.interruptions(self.window_id)

    @operation
    def admit(self, sport, records, reference_rows, event_frames, received_at, receipt_sha256, event_scopes,
              include_alternates=False, collection_run=None, receipt_index=None, retrieval=None,
              checkpoint=False, recovery_entry=None):
        if recovery_entry is not None:
            self._begin_publication_recovery(recovery_entry)
        if self.controls()['stopped'] or self.controls()['source_paused']:
            raise asyncio.CancelledError()
        states = deepcopy(self.service.states)
        return (yield (dict(type='current_aggregate_records', source='sportsgameodds', sport=sport,
                    records=records, sgo_reference_rows=reference_rows, sgo_event_frames=event_frames,
                    receipt_sha256=receipt_sha256, event_scopes=event_scopes, sgo_include_alt_lines=include_alternates,
                    collection_mode=(collection_run or {}).get('kind','monitor'), collection_run=collection_run,
                    complete_venues=[], received_at=received_at, receipt_index=receipt_index,
                    receipt_retrieval=retrieval, checkpoint_receipt=checkpoint), states))

    @operation
    def admit_receipt(self, receipt, retrieval, checkpoint, *, recovery_entry=None):
        if recovery_entry is not None:
            self._begin_publication_recovery(recovery_entry)
        control = self.controls()
        if control['stopped'] or control['source_paused']:
            raise asyncio.CancelledError()
        if receipt['membership']['event_ids']:
            receipt = dict(receipt, membership=dict(receipt['membership'], receipt_only=True))
        return (yield (dict(type='sgo_receipt_only', source='sportsgameodds',
                           receipt_sha256=receipt['receipt_sha256'], receipt_index=receipt,
                           receipt_retrieval=retrieval, checkpoint_receipt=checkpoint),
                       deepcopy(self.service.states)))

    @staticmethod
    def _prepare_page(page, ingress_bytes, collection_run=None):
        from app.dashboard.current_contract import packed_size
        from app.storage.sportsgameodds_reference import prepare_page_and_frames
        records, exclusions = current_rows(page, page.receipt_sha256)
        reference_rows, event_frames = prepare_page_and_frames(page)
        event_scopes = {event['event_id']: event['league'] for event in page.events}
        if not event_scopes:
            return None, len(exclusions)
        sport = page.events[0]['league']
        received_at = page.events[0]['received_at']
        envelope = dict(type='current_aggregate_records',source='sportsgameodds',sport=sport,
                        records=records,sgo_reference_rows=reference_rows,sgo_event_frames=event_frames,
                        receipt_sha256=page.receipt_sha256,event_scopes=event_scopes,complete_venues=[],received_at=received_at,
                        collection_mode=(collection_run or {}).get('kind','monitor'), collection_run=collection_run)
        if packed_size(envelope, record_depth=2) > ingress_bytes:
            raise ValueError('SGO current page exceeds ingress bound')
        prepared = dict(sport=sport, records=records, reference_rows=reference_rows, event_frames=event_frames,
                        received_at=received_at, receipt_sha256=page.receipt_sha256, event_scopes=event_scopes, collection_run=collection_run)
        return prepared, len(exclusions)

    def checkpoint_working_generation(self):
        ingress = getattr(self.service, 'ingress', None)
        revocations = ingress.revocations if ingress is not None else {}
        return tuple(revocations.get(source, 0) for source in (None, 'sportsgameodds', 'novig'))

    async def _publish(self, page, *, include_alternates=False, receipt_index=None, retrieval=None,
                       checkpoint=False, recovery_entry=None, checkpoint_generation=None):
        from .bulk_checkpoint import owned_thread

        tick = monotonic()
        # Large alternate pages used to prepare and serialize on the same
        # event loop that receives both dedicated book streams.
        collection_run = None if checkpoint else self.collection_run
        prepared, excluded = await owned_thread(self._prepare_page, page, self.service.config['ingress_bytes'],
                                                 *([collection_run] if collection_run is not None else []))
        if checkpoint_generation is not None and (checkpoint_generation != self.checkpoint_working_generation()
                or source_paused('novig', self.service.paused_sources)):
            raise asyncio.CancelledError()
        timings = dict(page_prepare_seconds=monotonic()-tick)
        recovery = dict(recovery_entry=recovery_entry) if recovery_entry is not None else {}
        self.metrics['excluded'] += excluded
        if prepared is None:
            if receipt_index is not None:
                result = await call(self.service, self.admit_receipt, receipt_index, retrieval, checkpoint, **recovery)
                timings.update(sql_committed_at=result['sql_committed_at'], receipt_audit=result['receipt_audit'])
                self.metrics.update(last_commit_error=None, receipt_audit=result['receipt_audit'])
            return timings
        timings['normalized_rows'] = len(prepared['records'])
        timings['reference_rows'] = len(prepared['reference_rows'])
        # The entire page is one source-revocable transaction: prices and
        # reference evidence cannot become visible at different revisions.
        tick = monotonic()
        result = await call(self.service, self.admit, **prepared, include_alternates=include_alternates,
                            receipt_index=receipt_index, retrieval=retrieval, checkpoint=checkpoint, **recovery)
        if isinstance(result, dict):
            if audit := result.get('receipt_audit'):
                timings['receipt_audit'] = self.metrics['receipt_audit'] = audit
            if committed_at := result.get('sql_committed_at'):
                timings['sql_committed_at'] = committed_at
                batch = self.manual_reference_batch
                if (batch and not checkpoint and receipt_index and batch.get('attempt_id')
                        and batch['attempt_id'] == receipt_index['attempt_id']):
                    batch['proof_ids'] = [row['id'] for row in prepared['reference_rows']]
            if confirmation := result.get('reference_confirmation'):
                timings['reference_confirmation'] = confirmation
        timings['ingress_call_seconds'] = monotonic()-tick
        timings['ingress_returned_at'] = clock().isoformat()
        self.metrics.update(last_publication_at=timings['ingress_returned_at'], last_commit_error=None)
        self.metrics['records'] += len(prepared['records'])
        self.metrics['reference_rows'] = self.metrics.get('reference_rows', 0) + len(prepared['reference_rows'])
        return timings

    async def _sample_admitted_page(self, page, admitted_at, *, include_alternates):
        from .bulk_checkpoint import owned_thread

        try:
            clock_tallies = await owned_thread(clock_sample, page, admitted_at=admitted_at)
        except Exception as exc:
            failure(__name__, 'sgo_admitted_quote_clock_sample', exc)
            return dict(state='unavailable', reason=type(exc).__name__)
        cohorts = self.metrics.setdefault('admitted_quote_clock_samples', {})
        self.metrics['last_clock_sample_admitted_at'] = admitted_at.isoformat()
        for (league, phase, family, venue), tally in clock_tallies.items():
            key = ':'.join((league, phase, family, venue))
            totals = cohorts.setdefault(key, dict.fromkeys(tally, 0))
            for field, count in tally.items():
                totals[field] += count

        # A study failure cannot revoke prices already committed above.
        if include_alternates and any(timedelta(0) < datetime.fromisoformat(e['starts_at'])-admitted_at <= timedelta(minutes=30)
               for e in page.events):
            await self.update_study(page,admitted_at)
        return dict(state='sampled')

    async def _fetch(self, params, *, parent_attempt_id=None, manual_request_id=None):
        from .activity_collector import ActivityBudgetDelayed
        lineage = dict(parent_attempt_id=parent_attempt_id) if parent_attempt_id else {}

        if getattr(self.service, 'activity_mode_enabled', False):
            from .native_reference_refresh import SgoTurnDeferred

            if self.request_lock.locked():
                raise SgoTurnDeferred('sgo_request_in_flight', self.now()+timedelta(seconds=1))
            async with self.request_lock:
                deadline = self.now() + timedelta(seconds=15)
                if self.collection_run and self.collection_run.get('turn_expires_at'):
                    deadline = min(deadline, datetime.fromisoformat(self.collection_run['turn_expires_at']))
                self.ordinary_dispatch_deadline = deadline
                self.manual_reference_dispatch = manual_request_id
                try:
                    return await self._fetch_owned(params, **lineage)
                finally:
                    self.manual_reference_dispatch = None
                    self.ordinary_dispatch_deadline = None
        if self.request_lock.locked():
            raise ActivityBudgetDelayed('sgo_request_in_flight', self.now()+timedelta(seconds=1))
        async with self.request_lock:
            return await self._fetch_owned(params, **lineage)

    def _begin_pull(self, params):
        from app.storage.acquisition_snapshot import begin
        from app.storage.store import connect
        with connect() as db:
            return begin(db, params, at=self.now(), lease_id=self.ordinary_page_lease)

    def _reject_pull(self, page, *, reason, followed_cursor):
        from app.storage.acquisition_snapshot import reject_ordinary_page
        from app.storage.store import connect

        with connect() as db:
            reject_ordinary_page(db, page, reason=reason, followed_cursor=followed_cursor,
                                 lease_id=self.ordinary_page_lease)

    def _finish_discovery(self, pull_id, traversal, reason):
        from app.storage.acquisition_snapshot import finish
        from app.storage.store import connect

        if pull_id:
            with connect() as db:
                finish(db, pull_id, 'complete' if traversal.complete else 'partial',
                       details=dict(reason=reason, unique_events=len(traversal._seen_events),
                                    duplicate_events=traversal.duplicate_events, authoritative_absence=False))

    def _fail_pull(self, pull_id, state, reason, keep_cursor=False, attempt_id=None):
        from app.storage.acquisition_snapshot import _intake_lock, finish, owns_ordinary_page
        from app.storage.store import connect
        with connect() as db, db.transaction():
            _intake_lock(db)
            if attempt_id is not None:
                accepted = db.execute('''SELECT membership FROM public.market_pull_receipt
                    WHERE pull_id=%s AND attempt_id=%s''', (pull_id, attempt_id)).fetchone()
                if accepted:
                    membership = accepted['membership']
                    return 'no_fact_rows' if membership.get('receipt_only') or not membership['event_ids'] else 'committed'
            if not owns_ordinary_page(db, pull_id, self.ordinary_page_lease):
                return
            if keep_cursor:
                db.execute("""UPDATE public.market_pull
                    SET details=(details-'ordinary_page_lease_until'-'ordinary_page_lease_id')||
                    jsonb_build_object('last_failed_cursor_attempt',%s::text)
                    WHERE pull_id=%s AND state='in_progress'""", (reason, pull_id))
            else:
                finish(db, pull_id, state, details=dict(reason=reason))

    def _working_publication(self, pull_id, attempt, params, page, response, evidence, dispatched_at):
        if not self.ordinary_page_lease or evidence.get('retention_state') != 'retained':
            return
        entry = dict(pull_id=pull_id, attempt_id=attempt, received_at=response.received_at,
                     receipt_sha256=page.receipt_sha256, original_id=evidence['original_id'], params=dict(params),
                     run=self.collection_run, lease_id=self.ordinary_page_lease, attempts=0,
                     interrupted_through=dispatched_at.isoformat(), retry_at=self.now().isoformat())
        batch = self.manual_reference_batch
        if (batch and batch['id'] == self.manual_reference_dispatch
                and params.get('eventIDs') == ','.join(batch['requested_event_ids'])):
            entry.update(manual_reference_refresh=dict(batch, operation=deepcopy(self.metrics['manual_reference_refresh'])),
                         request_started_at=dispatched_at.isoformat(), http_seconds=getattr(response, 'http_seconds', None),
                         charged_objects=response_object_charge(len(page.events)))
        return entry

    def _adopt_working_publication(self, entry):
        self.pending_publication = entry

    def _clear_publication(self, entry):
        self.ledger.clear_working_publication(entry['attempt_id'])

    def _retained_page(self, entry):
        from .original_receipts import PARSER_VERSION, read, safe_scope
        from .sportsgameodds_adapter import parse_page

        metadata, body = read(entry['original_id'], root=self.original_response_root)
        params = entry['params']
        received_at = entry['received_at']
        if (metadata['receipt_sha256'] != entry['receipt_sha256'] or metadata['received_at'] != received_at
                or metadata['request_scope'] != safe_scope(params) or metadata['parser_version'] != PARSER_VERSION):
            raise ValueError('sgo_retained_receipt_identity_mismatch')
        venues = set(params['bookmakerID'].split(',')) if 'bookmakerID' in params else None
        return replace(parse_page(body, received_at, venues=venues), pull_id=entry['pull_id'],
                       attempt_id=entry['attempt_id'], request_scope=params, received_at=received_at)

    def _read_publication(self, entry):
        """An interrupted acknowledgment is resolved by the exact committed receipt."""
        from app.storage.store import connect

        with connect() as db:
            row = db.execute('''SELECT membership, receipt_sha256, received_at, statement_timestamp() AS observed_at
                FROM market_pull_receipt WHERE pull_id=%s AND attempt_id=%s''',
                (entry['pull_id'], entry['attempt_id'])).fetchone()
            if row is None:
                lease = db.execute('''SELECT 1 FROM market_pull WHERE pull_id=%s AND state='in_progress'
                    AND details->>'ordinary_page_lease_id'=%s
                    AND (details->>'ordinary_page_lease_until')::timestamptz > clock_timestamp()''',
                    (entry['pull_id'], entry['lease_id'])).fetchone()
                if not lease:
                    raise ValueError('ordinary_page_storage_reservation_expired')
                return None
            if row['receipt_sha256'] != entry['receipt_sha256'] or row['received_at'] != datetime.fromisoformat(entry['received_at']):
                raise ValueError('sgo_retained_receipt_identity_mismatch')
            reference = db.execute('''SELECT id AS quote_id,event_id,revision FROM sgo_quote_revision
                WHERE event_id=ANY(%s) AND is_current AND checked_receipt_sha256=%s
                  AND checked_order=extract(epoch FROM %s::timestamptz)
                  AND facts->'available'='true'::jsonb ORDER BY id LIMIT 1''',
                (row['membership']['event_ids'], entry['receipt_sha256'], row['received_at'])).fetchone()
        return dict(sql_commit_observed_at=row['observed_at'].isoformat(),
                    reference_confirmation=reference, returned_event_ids=row['membership']['event_ids'])

    def _finish_recovered_discovery(self, entry):
        from app.storage.acquisition_snapshot import finish
        from app.storage.store import connect

        if entry['run'] and entry['run']['kind'] == 'monitor':
            # A recovered page is working evidence. The interrupted discovery
            # traversal no longer has proof that its full scope was covered.
            with connect() as db:
                finish(db, entry['pull_id'], 'partial', details=dict(reason='sgo_publication_recovered'))

    def _publication_backoff(self, entry, reason):
        delays = self.service.config.get('backoff_seconds', DEFAULT['backoff_seconds'])
        attempt = max(entry['attempts'], entry.get('inspection_failures', 0))
        limit = self.service.config.get('reconnect_failures', DEFAULT['reconnect_failures'])
        exhausted = attempt >= limit
        delay = delays[-1] if exhausted else delays[min(attempt, len(delays)-1)]
        retry_at = self.now() + timedelta(seconds=delay)
        updated = dict(entry, retry_at=retry_at.isoformat())
        self.ledger.stage_working_publication(updated)
        self.pending_publication = updated
        self.quote_lane.update(state='failed' if exhausted else 'backoff', reason=reason, phase='publication',
                               retry_at=updated['retry_at'], interrupted_through=entry['interrupted_through'])
        return retry_at

    def _defer_publication_recovery(self):
        if self.storage_interval_requested:
            self.quote_lane.update(state='deferred', phase='publication', reason='storage_maintenance_pending')
            return True
        control = self.controls()
        if control['stopped'] or control['source_paused']:
            return True
        return False

    def _begin_publication_recovery(self, entry):
        from .activity_collector import ActivityBudgetDelayed

        if self._defer_publication_recovery():
            raise ActivityBudgetDelayed('sgo_publication_retry_deferred', self.now())
        # Recheck controls at ingress lock ownership after preparation and queuing.
        updated = dict(entry, attempts=entry['attempts']+1, inspection_failures=0)
        if not self.ledger.stage_working_publication(updated):
            raise ValueError('sgo_retained_receipt_identity_mismatch')
        self.pending_publication = updated
        self.quote_lane.update(state='recovering', phase='publication', reason='sgo_publication_retry',
                               recovery_started_at=self.now().isoformat(), retry_at=None)

    async def recover_publication(self):
        """Recover one settled SQL write, leaving the paid scheduler and ledger alone."""
        from psycopg import DatabaseError, OperationalError
        from psycopg.errors import InsufficientPrivilege, QueryCanceled
        from .activity_collector import ActivityBudgetDelayed, check_monitor_window
        from .bulk_checkpoint import owned_thread
        from .odds_http import BudgetStop

        entry = self.pending_publication
        if entry is None:
            return False
        if self._defer_publication_recovery() or self.request_lock.locked():
            return True
        if self.now() < datetime.fromisoformat(entry['retry_at']):
            return True
        async with self.request_lock:
            # The original storage lease fences overlap. Never mint a new pull,
            # extend an expired lease, or allocate another provider reservation.
            self.ordinary_page_lease = entry['lease_id']
            self.collection_run = entry['run']
            self.page_in_progress = True
            reason = 'sgo_publication_retries_exhausted'
            try:
                retry_enabled = entry['attempts'] < self.service.config.get('reconnect_failures', DEFAULT['reconnect_failures'])
                timings = await owned_thread(self._read_publication, entry)
                if timings is None and retry_enabled:
                    if self._defer_publication_recovery():
                        return True
                    page = await owned_thread(self._retained_page, entry)
                    if entry['run'] and entry['run']['kind'] == 'monitor':
                        check_monitor_window(entry['run'], page)
                    admitted, _, next_events, retrieval = self._page_admission(page, entry['params'])
                    timings = await self._publish_ordinary_page(page, admitted, entry['params'], retrieval,
                                                               recovery_entry=entry)
                    if entry.get('manual_reference_refresh'):
                        timings['returned_event_ids'] = [event['event_id'] for event in page.events]
                    self.events = next_events
                if timings is not None:
                    if self._defer_publication_recovery():
                        return True
                    await owned_thread(self._finish_recovered_discovery, entry)
                    self.note_quote_commit(entry, timings)
                    self.metrics.update(last_accepted_at=entry['received_at'], last_commit_error=None)
                    await owned_thread(self._clear_publication, entry)
                    self.pending_publication = None
                    if manual := entry.get('manual_reference_refresh'):
                        await self.record_manual_reference_page(manual, dict(entry, **timings),
                            received_at=entry['received_at'], returned=timings['returned_event_ids'])
                    return True
            except ActivityBudgetDelayed:
                return True
            except (OperationalError, QueryCanceled, BudgetStop) as exc:
                latest = self.pending_publication
                if latest['attempts'] == entry['attempts']:
                    count = entry.get('inspection_failures', 0)+1
                    latest = dict(latest, inspection_failures=count)
                self._publication_backoff(latest, 'sgo_publication_retry_pending')
                failure(__name__, 'sgo_retained_publication', exc)
                return True
            except (ValueError, KeyError, OSError, EOFError, sqlite3.Error, InsufficientPrivilege) as exc:
                reason = ('ordinary_page_storage_reservation_expired' if str(exc) == 'ordinary_page_storage_reservation_expired'
                          else 'sgo_retained_publication_unavailable')
                failure(__name__, 'sgo_retained_publication', exc)
            finally:
                self.collection_run = None
                self.ordinary_page_lease = None
                self.page_in_progress = False
            try:
                self.ordinary_page_lease = entry['lease_id']
                await owned_thread(self._fail_pull, entry['pull_id'], 'failed', reason, False, entry['attempt_id'])
            except DatabaseError:
                self._publication_backoff(entry, reason)
                return True
            finally:
                self.ordinary_page_lease = None
            await owned_thread(self._clear_publication, entry)
            self.pending_publication = None
            self.quote_lane.update(state='failed', reason=reason, phase='publication', retry_at=None)
            if manual := entry.get('manual_reference_refresh'):
                await self.record_manual_reference_page(manual, entry, received_at=entry['received_at'],
                                                        returned=(), reason=reason)
        return True

    async def _publish_ordinary_page(self, page, admitted, params, retrieval, *, recovery_entry=None):
        options = dict(include_alternates=True) if params.get('includeAltLines') is True else {}
        if recovery_entry is not None:
            options['recovery_entry'] = recovery_entry
        if page.pull_id:
            from app.storage.acquisition_snapshot import receipt_index
            identity = dict(receipt_index(page), ordinary_page_lease_id=self.ordinary_page_lease)
            options.update(receipt_index=identity, retrieval=retrieval)
        return await self._publish(admitted, **options)

    def _page_admission(self, page, params):
        requested = set(params.get('eventIDs', '').split(',')) - {''}
        retrieval = exact_event_retrieval(requested, page.events, page.next_cursor) if requested else None
        event_membership = retrieval or {}
        resolved_aliases = event_membership.get('resolved_aliases', {})
        omitted = event_membership.get('omitted_requested_event_ids', ())
        unexpected = set(event_membership.get('unexpected_event_ids', ()))
        events = tuple(event for event in page.events if event['event_id'] not in unexpected)
        # A paid response is not a successfully admitted observation until
        # the source-revocable ingress transaction succeeds. Stage schedule
        # changes so a failed admission cannot postpone retry or discard an
        # older event/alias from the in-memory schedule.
        observed_at = self.now()
        next_events = {event_id: event for event_id, event in self.events.items()
                       if self.event_in_scope(event, observed_at)}
        for event in events:
            if event['league'] not in aggregate_scope(self.service.config):
                raise ValueError('provider returned outside configured scope')
            if (not self.event_in_scope(event, observed_at) or event['status'].get('ended')
                    or event['status'].get('completed') or event['status'].get('cancelled')):
                next_events.pop(event['event_id'], None)
            else:
                scheduled = event
                previous = next_events.get(event['event_id'])
                if getattr(self.service, 'activity_mode_enabled', False):
                    if (params.get('leagueID') and previous and
                            all(previous.get(k) == event.get(k) for k in
                                ('league', 'teams', 'game_number', 'starts_at'))):
                        # A discovery page updates main prices. It did not
                        # check the ladder. Carry only the scheduling clock,
                        # never the prior receipt or any prior market data.
                        scheduled = dict(event, working_poll_at=previous.get(
                            'working_poll_at', previous['received_at']))
                        for field in ('last_polled_at', 'working_main_only'):
                            if field in previous:
                                scheduled[field] = previous[field]
                    elif requested and not params.get('includeAltLines'):
                        scheduled = dict(event, working_main_only=True)
                next_events[event['event_id']] = scheduled
        # SGO can return a replacement event for a requested old ID. Its
        # explicit alias updates scheduling only; it is not cross-provider
        # identity or authority to withdraw the old source observation.
        for alias in resolved_aliases:
            next_events.pop(alias, None)
        if len(next_events) > self.max_events:
            raise ValueError('event scheduling capacity exceeded')
        # An empty or partial ID response is not evidence of closure.
        # Remember the local attempt solely to avoid repeatedly spending on
        # an omitted ID; never change its provider or receipt clocks.
        for event_id in omitted:
            if event_id in next_events:
                next_events[event_id] = dict(next_events[event_id], last_polled_at=observed_at.isoformat())
        admitted_page = page
        if unexpected:
            admitted_page = replace(page, events=events,
                                    quotes=tuple(quote for quote in page.quotes if quote['event_id'] not in unexpected))
        if getattr(self.service, 'activity_mode_enabled', False) or not live_enabled(self.service.config):
            pregame = {event['event_id'] for event in admitted_page.events
                       if self.event_in_scope(event, datetime.fromisoformat(event['received_at']))}
            # A provider may report an explicit closure with started=true.
            # Admit its lifecycle evidence without admitting post-start odds.
            if len(pregame) != len(admitted_page.events):
                visible = tuple(event for event in admitted_page.events if event['event_id'] in pregame or
                           any(event['status'].get(key) is True for key in
                               ('started', 'live', 'cancelled', 'completed', 'ended', 'delayed', 'suspended')))
                admitted_page = replace(admitted_page, events=visible,
                                        quotes=tuple(quote for quote in admitted_page.quotes
                                                     if quote['event_id'] in pregame))
        return admitted_page, events, next_events, retrieval

    async def _fetch_owned(self, params, *, parent_attempt_id=None):
        from psycopg import OperationalError
        from psycopg.errors import LockNotAvailable, QueryCanceled

        from .activity_collector import ActivityBudgetDelayed, OrdinaryStorageBusy, bounded_failure_reason, budget_admit, check_monitor_window
        from .odds_http import BudgetStop

        if self.pending_publication:
            raise ActivityBudgetDelayed('sgo_publication_retry_pending', self.now()+timedelta(seconds=1))
        page_pickup_at = clock().isoformat()
        pickup = monotonic()
        if not await self.request_in_scope_async(params):
            raise PregameWindowClosed()
        self.page_in_progress = True
        self.phase = 'collecting'
        from .bulk_checkpoint import owned_thread
        pull_id = None
        trace = None
        self.ordinary_page_lease = str(uuid4())
        try:
            budget_admit(self.ledger, self.window_id, params['limit'], self.now())
            begin_started = monotonic()
            try:
                pull_id = await owned_thread(self._begin_pull, params)
            except (LockNotAvailable, QueryCanceled) as exc:
                raise OrdinaryStorageBusy(self.now()+timedelta(seconds=5)) from exc
            self.collector.pull_id = pull_id
            self.collector.parent_attempt_id = parent_attempt_id
            self.collector.lane = (self.collection_run or {}).get('kind')
            scheduled = self.metrics.get('dashboard_reference_refresh') or {}
            if (not self.collection_run and not self.manual_reference_dispatch
                    and scheduled.get('state') == 'in_flight' and scheduled.get('due_at')):
                self.collector.working_window = scheduled.get('working_window')
                self.collector.working_due_at = datetime.fromisoformat(scheduled['due_at'])
            self.metrics['last_attempt_at'] = self.now().isoformat()
            fetch_started = monotonic()
            page = await self.collector.fetch(params, self.key)
            tick = monotonic()
            run = self.collection_run or {}
            trace = dict(pull_id=page.pull_id, attempt_id=page.attempt_id,
                         receipt_sha256=page.receipt_sha256, received_at=page.received_at,
                         http_seconds=page.http_seconds, request_started_at=page.request_started_at,
                         monitor_slot_at=run.get('monitor_slot_at'), run_started_at=run.get('started_at'),
                         collection_mode=run.get('kind', 'monitor'), page_pickup_at=page_pickup_at,
                         scope_and_budget_seconds=begin_started-pickup,
                         pull_reservation_seconds=fetch_started-begin_started,
                         payload_bytes=page.payload_bytes, events=len(page.events), quotes=len(page.quotes),
                         archive_state=self.metrics.get('original_receipt', {}).get('state'),
                         archive_reason=self.metrics.get('original_receipt', {}).get('reason'),
                         **(page.receipt_timings or {}))
            if self.manual_reference_dispatch:
                trace['manual_request_id'] = self.manual_reference_dispatch
            self.metrics['last_valid_received_at'] = page.received_at
            self.metrics['requests'] += 1
            self.metrics['pages'] += 1
            self.metrics['events'] += len(page.events)
            self.metrics['payload_bytes'] = self.metrics.get('payload_bytes', 0) + page.payload_bytes
            self.metrics['largest_page_bytes'] = max(self.metrics.get('largest_page_bytes', 0), page.payload_bytes)
            if run.get('kind') == 'monitor':
                try:
                    check_monitor_window(run, page)
                except ValueError as exc:
                    trace.update(state='scope_rejected', reason=str(exc))
                    await owned_thread(self._reject_pull, page, reason=str(exc), followed_cursor=bool(params.get('cursor')))
                    raise
            alternate = None
            if params.get('includeAltLines') is True:
                alternate = self.metrics['alternate_refresh']
                alternate['resolved_requests'] += 1
                alternate['returned_events'] += len(page.events)
                for target, field in (('received_alternate_rows', 'alternate_rows'),
                        ('duplicate_alternate_rows', 'duplicate_alternate_rows'),
                        ('conflicting_alternate_lines', 'conflicting_alternate_lines'),
                        ('ignored_bookmaker_groups', 'ignored_bookmaker_groups')):
                    alternate[target] += getattr(page, field)
                alternate['largest_page_bytes'] = max(alternate['largest_page_bytes'], page.payload_bytes)
            admitted_page, events, next_events, retrieval = self._page_admission(page, params)
            if pull_id and page.pull_id != pull_id:
                raise ValueError('ordinary_pull_identity_mismatch')
            # Two statements each get the existing 30-second SQL timeout.
            # The scheduler has already accepted this page for working scope.
            self.quote_lane.update(state='running', phase='publication', reason=None,
                last_accepted_at=page.received_at, publication_due_at=(self.now()+PUBLICATION_WAIT).isoformat())
            try:
                trace['scope_preparation_seconds'] = monotonic()-tick
                publish_timings = await self._publish_ordinary_page(page, admitted_page, params, retrieval)
                if isinstance(publish_timings, dict):
                    trace.update(publish_timings)
            except (ValueError, BudgetStop, OperationalError, QueryCanceled) as exc:
                failure(__name__, 'sgo_page_admission_interrupted', exc)
                reason = bounded_failure_reason(exc)
                if self.pending_publication and (isinstance(exc, (OperationalError, QueryCanceled)) or
                        reason in ('research_sql_runway', 'current_observation_disk_free_floor')):
                    self.metrics['last_commit_error'] = reason
                    trace.update(reason=reason, recovery='retained_receipt_pending')
                    retry_at = self._publication_backoff(self.pending_publication, 'sgo_publication_retry_pending')
                    raise ActivityBudgetDelayed('sgo_publication_retry_pending', retry_at) from exc
                if reason in ('research_sql_runway', 'current_observation_disk_free_floor'):
                    self.metrics['last_commit_error'] = reason
                    self.quote_lane.update(state='deferred', reason=reason, phase='publication',
                                           interrupted_through=page.request_started_at)
                    trace.update(reason=reason)
                    raise
                self.metrics['last_commit_error'] = 'source_commit_failed'
                self.quote_lane.update(state='failed', reason='sgo_publication_unrecoverable', phase='publication',
                                       interrupted_through=page.request_started_at)
                raise RuntimeError('provider page admission interrupted') from exc
            admitted_at = self.now()
            trace['admission_state'] = 'committed' if trace.get('ingress_returned_at') else 'no_fact_rows'
            self.events = next_events
            rejected = self.quote_lane.get('rejected_events', {})
            for event_id in list(rejected):
                if event_id not in next_events or any(e['event_id'] == event_id for e in admitted_page.events):
                    del rejected[event_id]
            self.metrics['last_accepted_at'] = page.received_at
            if trace.get('sql_committed_at'):
                self.note_quote_commit(trace, trace)
            if self.pending_publication:
                await owned_thread(self._clear_publication, self.pending_publication)
                self.pending_publication = None
            trace['state'] = 'complete'
            if trace['admission_state'] == 'committed':
                tick = monotonic()
                trace['clock_sample'] = await self._sample_admitted_page(
                    admitted_page, admitted_at, include_alternates=params.get('includeAltLines') is True)
                trace['post_ingress_metrics_seconds'] = monotonic()-tick
            tick = monotonic()
            # A sporting result or cancellation is a separate research observation. It
            # cannot grant authority to post-start odds or venue settlement.
            if any(event.get('game_results') or event.get('scores') or
                   any(event['status'].get(key) is True for key in ('completed', 'finalized', 'cancelled'))
                   for event in events):
                from .bulk_checkpoint import owned_thread
                from .sgo_game_results import ingest
                try:
                    self.metrics['sporting_results'] = await owned_thread(
                        ingest, replace(page, events=events), known_at=self.now().isoformat())
                except Exception as exc:
                    failure(__name__, 'sgo_sporting_result_ingestion', exc)
                    self.metrics['sporting_results'] = dict(state='unavailable', reason='sporting_result_ingestion_failed')
            if alternate is not None:
                admitted = [quote for quote in admitted_page.quotes if quote.get('alternate')]
                alternate['admitted_alternate_rows'] += len(admitted)
                alternate['admitted_available_alternate_rows'] += sum(quote.get('available') is True for quote in admitted)
            if events:
                try:
                    # Full SQL admission stores this status under the same
                    # authority lock as the page. A receipt alone does not.
                    committed = trace['admission_state'] == 'committed' and bool(trace.get('sql_committed_at'))
                    await self.state('available', 'sgo_page_received', SGO_PAGE_ADMITTED,
                                     provider_committed=committed)
                except Exception as exc:
                    failure(__name__, 'sgo_post_admission_status', exc)
                    trace['availability_status_error'] = type(exc).__name__
            trace['post_ingress_status_seconds'] = monotonic()-tick
            return page
        except BaseException as exc:
            lane = self.quote_lane
            if isinstance(exc, TransportFailure) and lane.get('phase') == 'awaiting_response':
                lane.update(state='stalled', reason='sgo_provider_response_overdue',
                            interrupted_through=lane['last_attempt_at'])
            owner_revoked = self.service.globally_stopped or 'sportsgameodds' in self.service.paused_sources
            if self.pending_publication is not None and (isinstance(exc, asyncio.CancelledError) and not owner_revoked or
                    isinstance(exc, ActivityBudgetDelayed) and str(exc) == 'sgo_publication_retry_pending'):
                if trace is not None:
                    trace.update(state='interrupted', reason='sgo_publication_retry_pending')
                raise
            if self.pending_publication is not None:
                await owned_thread(self._clear_publication, self.pending_publication)
                self.pending_publication = None
            if trace is None or ('admission_state' not in trace and trace.get('state') != 'scope_rejected'):
                if trace is not None:
                    trace.update(state='interrupted', error=type(exc).__name__)
                if pull_id:
                    # Storage admission raises this only before transport, and
                    # the collector releases any provisional financial hold.
                    storage_retry = isinstance(exc, OrdinaryStorageBusy)
                    keep_cursor = bool(params.get('cursor')) and not isinstance(exc, RejectedCursor) and (
                        storage_retry or not getattr(self.service, 'activity_mode_enabled', False))
                    try:
                        accepted = await owned_thread(self._fail_pull, pull_id,
                            'cancelled' if isinstance(exc, asyncio.CancelledError) else 'failed',
                            bounded_failure_reason(exc), keep_cursor, (trace or {}).get('attempt_id'))
                    except Exception as disposition_error:
                        if isinstance(exc, InvalidProviderPage):
                            exc.rejected_event = None
                        failure(__name__, 'sgo_pull_disposition_unconfirmed', disposition_error)
                        if trace is not None:
                            trace['pull_disposition'] = 'unconfirmed'
                    else:
                        if accepted and trace is not None:
                            trace.update(state='complete', admission_state=accepted,
                                         post_commit_interruption=type(exc).__name__)
                            trace.pop('error', None)
                            self.metrics.update(last_accepted_at=trace['received_at'], last_commit_error=None)
                            if isinstance(exc, Exception) or (
                                    isinstance(exc, asyncio.CancelledError) and not asyncio.current_task().cancelling()):
                                # Ingress can discover a commit after local
                                # adoption failed. Advance the scheduler with
                                # that exact page unless its task was cancelled.
                                self.events = next_events
                                return page
            raise
        finally:
            self.collector.pull_id = None
            self.collector.parent_attempt_id = None
            self.collector.working_window = None
            self.collector.working_due_at = None
            self.collector.lane = None
            self.ordinary_page_lease = None
            self.page_in_progress = False
            tick = monotonic()
            self._account_status()
            if trace is not None:
                trace.update(final_account_status_seconds=monotonic()-tick, page_finished_at=clock().isoformat())
                clocks = self.metrics.get('recent_page_clocks', [])
                self.metrics['recent_page_clocks'] = (clocks + [trace])[-24:]

    def params(self, *, league=None, event_ids=None, starts_after=None, cursor=None, include_alternates=False):
        result = {'oddID': ','.join(sorted(ODD_IDS)), 'limit': self.page_limit,
                  'includeOpposingOdds': True, 'bookmakerID': ','.join(REQUEST_BOOKS)}
        if league is not None:
            if starts_after is None:
                raise ValueError('league discovery requires a fixed start cutoff')
            result.update(leagueID=league, startsAfter=starts_after)
            if not live_enabled(self.service.config):
                result.update(started=False, live=False)
        else:
            result['eventIDs'] = ','.join(event_ids)
            result['limit'] = len(event_ids)
        if include_alternates:
            if league is not None or cursor is not None or len(event_ids) != 1:
                raise ValueError('alternate refresh requires one explicit event')
            result.update(includeAltLines=True, bookmakerID=','.join(ALTERNATE_REFRESH_BOOKS))
        if cursor is not None:
            result['cursor'] = cursor
        return result

    def checkpoint_discovery(self, league, traversal):
        if self.ledger is None:
            return
        self.ledger.save_discovery_progress(league, {
            'params': self.params(league=league, starts_after=traversal.starts_after),
            'next_cursor': traversal.next_cursor,
            'pages': len(traversal.pages),
            'charged_objects': traversal.charged_objects,
            'duplicate_events': traversal.duplicate_events,
            'seen_cursors': sorted(traversal._seen_cursors),
            'seen_events': sorted(traversal._seen_events),
        }, now=self.now())

    def restore_discovery(self):
        if self.ledger is None:
            return
        from .sportsgameodds_transport import validate_params
        for league, value in self.ledger.load_discovery_progress(now=self.now()).items():
            try:
                if league not in aggregate_scope(self.service.config) or not isinstance(value, dict):
                    continue
                params = value['params']
                expected = self.params(league=league, starts_after=params['startsAfter'])
                if params != expected:
                    continue
                if not isinstance(value['next_cursor'], str) or not value['next_cursor']:
                    continue
                validate_params(dict(params, cursor=value['next_cursor']))
                pages, cursors, events = value['pages'], value['seen_cursors'], value['seen_events']
                if (type(pages) is not int or not 1 <= pages < self.max_discovery_pages
                        or not isinstance(cursors, list) or len(cursors) != pages - 1
                        or not isinstance(events, list) or len(events) > pages * self.page_limit
                        or any(not isinstance(x, str) or not x or len(x) > 2048 for x in cursors + events)
                        or len(set(cursors)) != len(cursors) or len(set(events)) != len(events)
                        or value['next_cursor'] in cursors):
                    continue
                objects = value.get('charged_objects', max(pages, len(events)))
                if type(objects) is not int or not max(pages, len(events)) <= objects <= pages * self.page_limit:
                    continue
                duplicates = value.get('duplicate_events', 0)
                if type(duplicates) is not int or not 0 <= duplicates <= objects - len(events):
                    continue
                traversal = Traversal(max_pages=self.max_discovery_pages)
                traversal.charged_objects = objects
                traversal.duplicate_events = duplicates
                traversal.starts_after = params['startsAfter']
                traversal.next_cursor = value['next_cursor']
                traversal.pages = [None] * pages
                traversal._seen_cursors = set(cursors)
                traversal._seen_events = set(events)
                self.discovery_progress[league] = traversal
            except (KeyError, TypeError, ValueError):
                continue
        self.metrics['discovery_restored'] = len(self.discovery_progress)

    def scheduled_events(self, *, at):
        return [EventDue(e['event_id'], datetime.fromisoformat(e['starts_at']),
                         datetime.fromisoformat(e.get('last_polled_at', e['received_at'])),
                         live=e['phase']=='live', started=e['phase']=='started') for e in self.events.values()
                if self.event_in_scope(e, at)]

    def _note_refresh_parse_failure(self, error, *, scope):
        failures = self.metrics.setdefault('refresh_parse_failures', {})
        by_stage = failures.setdefault(scope, {})
        by_stage[error.stage] = by_stage.get(error.stage, 0) + 1
        self.metrics['last_refresh_parse_failure'] = dict(scope=scope, stage=error.stage,
                                                          observed_at=self.now().isoformat())

    async def refresh(self, due, policy, *, between_discovery_pages=False):
        def needs_alternates(event, at):
            return event.active or event.starts_at - at <= ALTERNATE_REFRESH_WINDOW

        start = 0
        while start < len(due) and not self.storage_interval_requested:
            attempted_at = self.now()
            include_alternates = needs_alternates(due[start], attempted_at)
            batch = [due[start]]
            if not include_alternates:
                for event in due[start+1:start+self.page_limit]:
                    if needs_alternates(event, attempted_at):
                        break
                    batch.append(event)
            slots = [poll_slot(event, attempted_at, policy) for event in batch]
            event_ids = [event.event_id for event in batch]
            start += len(batch)
            try:
                try:
                    await self._fetch(self.params(event_ids=event_ids, include_alternates=include_alternates))
                except InvalidProviderPage as exc:
                    if not include_alternates:
                        raise
                    self._note_refresh_parse_failure(exc, scope='alternates')
                    failure(__name__, 'sgo_alternate_refresh_parse', exc.__cause__ or exc)
                    self.metrics['alternate_parse_fallbacks'] = self.metrics.get('alternate_parse_fallbacks', 0) + 1
                    lineage = dict(parent_attempt_id=exc.attempt_id) if exc.attempt_id else {}
                    await self._fetch(self.params(event_ids=event_ids), **lineage)
            except PregameWindowClosed:
                continue
            except InvalidProviderPage as exc:
                self._note_refresh_parse_failure(exc, scope='main')
                failure(__name__, 'sgo_refresh_parse', exc.__cause__ or exc)
                # Leave the previous prices and source clocks as recorded. Only
                # defer the next attempt so this event cannot starve the slate.
                attempted_at = self.now().isoformat()
                for event_id in event_ids:
                    if event_id in self.events:
                        self.events[event_id]['last_polled_at'] = attempted_at
                self.metrics['unreadable_refresh_events'] = self.metrics.get('unreadable_refresh_events', 0) + len(event_ids)
                continue
            metrics = self.metrics.setdefault('completed_refresh_polls', {})
            for rank, deadline in slots:
                tier = ('active', 'kickoff', 'started')[rank] if rank <= 2 else 'scheduled'
                tally = metrics.setdefault(tier, dict(events=0, between_discovery_pages=0,
                                                       max_schedule_delay_seconds=0))
                tally['events'] += 1
                tally['between_discovery_pages'] += int(between_discovery_pages)
                delay = round(max(0, (attempted_at-deadline).total_seconds()), 3)
                tally['max_schedule_delay_seconds'] = max(tally['max_schedule_delay_seconds'], delay)

    async def cycle(self):
        from .activity_mode import OBJECTS_PER_DAY
        from .bulk_checkpoint import owned_thread

        now = self.now()
        # Receipt time schedules polling and carries no source-price authority.
        candidates = self.scheduled_events(at=now)
        policy = scheduling.PREGAME_TARGET
        discovery_cadence = timedelta(hours=12)
        leagues = list(aggregate_scope(self.service.config))
        if self.ledger is not None and self.window_id is not None:
            # The worker serializes requests. A prior process's transport may
            # still finish before its timeout, so wait out that interval.
            if self.account_id is not None and self.ledger.recover_interrupted(
                self.account_id, now=now, minimum_age=getattr(self.transport, 'timeout_seconds', 30)
            ):
                self._account_status()
            account = self.ledger.status(self.window_id)
            rolling = self.ledger.rolling_objects(self.window_id, since=now-timedelta(days=1))
            reset = account['reset_at']
            allowance = account['available'] + rolling
            if reset is not None:
                allowance = daily_allowance(available=allowance, now=now, reset_at=reset)
            allowance = min(allowance, OBJECTS_PER_DAY)
            by_league = Counter(event['league'] for event in self.events.values())
            prior_cost = self.ledger.discovery_cost(now=now)
            walk_objects = sum(max(1, by_league[league], prior_cost.get(league, 0)) for league in leagues)
            policy, projected = budgeted_policy(candidates, now, allowance, discovery_walk_objects=walk_objects,
                                                include_kickoff=live_enabled(self.service.config))
            discovery_cadence = discovery_interval(retained_events=walk_objects, daily_budget=allowance,
                                                   projected_refresh_objects=projected)
            discovery_per_day = walk_objects * timedelta(days=1) / discovery_cadence
            combined = projected + discovery_per_day
            target = scheduling.PREGAME_TARGET
            self.metrics['schedule_budget'] = dict(daily_allowance=allowance,
                allowance_basis='provider_period_projection' if reset else 'operating_cap_and_reported_balance',
                projected_refresh_objects=projected, refresh_fraction=REFRESH_TARGET,
                discovery_hours=discovery_cadence.total_seconds()/3600,
                discovery_walk_objects=walk_objects, last_completed_walk_objects=prior_cost,
                projected_discovery_objects=discovery_per_day, projected_total_objects=combined,
                planned_fraction=PLANNED_FRACTION, projected_headroom_objects=round(allowance-combined, 3),
                projection='next_24_hours_through_kickoff', replan_seconds=SCAN_INTERVAL.total_seconds(),
                advertised_feed_seconds=600 if self.metrics.get('account_tier') == 'amateur' else 180,
                requested_late_refresh_seconds=int(target.approaching.total_seconds()),
                requested_early_refresh_seconds=int(target.imminent.total_seconds()),
                trial='one_minute_final_30_minutes',
                budget_stretched=policy.approaching!=target.approaching or policy.imminent!=target.imminent,
                live_minutes=policy.live.total_seconds()/60, approaching_minutes=policy.approaching.total_seconds()/60,
                approaching_hours=policy.approaching_window.total_seconds()/3600,
                hourly_window_hours=policy.imminent_window.total_seconds()/3600,
                imminent_minutes=policy.imminent.total_seconds()/60,
                near_minutes=policy.near.total_seconds()/60, distant_minutes=policy.distant.total_seconds()/60)
            self.metrics['resolved_objects_last_hour'] = self.ledger.charge_breakdown(self.window_id, since=now-timedelta(hours=1))
            self.metrics['resolved_objects_hour_ended_at'] = now.isoformat()
        def discovery_due(league):
            if league in self.discovery_progress or league not in self.discovery_at:
                return True
            interval = (timedelta(minutes=15) if league in self.metrics.get('discovery_unstable', {})
                        else discovery_cadence)
            return now - self.discovery_at[league] >= interval

        def due_now():
            at = self.now()
            due = due_events(self.scheduled_events(at=at), at, policy=policy, **self.controls_to_schedule())
            urgent, scheduled = [], []
            for event in due:
                (urgent if event.active or event.starts_at-at <= policy.imminent_window else scheduled).append(event)
            return urgent, scheduled

        def in_traversal():
            return any(walk.next_cursor is not None for walk in self.discovery_progress.values())

        urgent, scheduled = due_now()
        await self.refresh(urgent, policy, between_discovery_pages=in_traversal())
        walking = any(map(discovery_due, leagues))
        await self.refresh(scheduled[:self.page_limit] if walking else scheduled, policy)
        if self.discovery_next_league in leagues:
            offset = leagues.index(self.discovery_next_league)
            leagues = leagues[offset:] + leagues[:offset]
        for index, league in enumerate(leagues):
            if self.controls()['stopped'] or self.controls()['source_paused']:
                return
            if not discovery_due(league):
                continue
            # Advance before dispatch: a local rate or budget interruption must
            # not repeatedly favor the first leagues on the next cycle. Cursors
            # remain attached to their own league and retain their query filter.
            self.discovery_next_league = leagues[(index + 1) % len(leagues)]
            traversal = self.discovery_progress.setdefault(league, Traversal(max_pages=self.max_discovery_pages))
            # Keep the filter stable across cursor pages.
            if not hasattr(traversal, 'starts_after'):
                traversal.starts_after = (now-timedelta(hours=12) if live_enabled(self.service.config) else now).isoformat()
            for _ in range(self.max_pages):
                # A live update or kickoff can become due during a multi-page
                # walk. Give it the next guarded request before spending on
                # another discovery page, keeping the cursor and filter intact.
                urgent, _ = due_now()
                await self.refresh(urgent, policy, between_discovery_pages=in_traversal())
                if self.controls()['stopped'] or self.controls()['source_paused']:
                    return
                cursor = traversal.next_cursor
                params = self.params(league=league, starts_after=traversal.starts_after, cursor=cursor)
                try:
                    page = await self._fetch(params)
                except DiscoveryScopeMismatch:
                    self.metrics.setdefault('discovery_complete', {})[league] = False
                    raise
                except RejectedCursor:
                    # Abandon only this incomplete walk. Keep its reserved cost.
                    self.discovery_progress.pop(league, None)
                    if self.ledger is not None and not getattr(self.service, 'activity_mode_enabled', False):
                        self.ledger.clear_discovery_progress(league)
                    self.discovery_at.pop(league, None)
                    self.metrics.setdefault('discovery_complete', {})[league] = False
                    self.metrics.setdefault('discovery_unstable', {})[league] = self.now().isoformat()
                    raise
                try:
                    traversal.add(cursor, page)
                except ValueError:
                    # Moving pages cannot prove absence. Keep observations
                    # already admitted and retry discovery on its normal cadence.
                    await owned_thread(self._finish_discovery, page.pull_id, traversal, 'discovery_cursor_walk_unstable')
                    self.discovery_progress.pop(league, None)
                    if self.ledger is not None:
                        self.ledger.clear_discovery_progress(league)
                    self.discovery_at[league] = now
                    self.metrics.setdefault('discovery_complete', {})[league] = False
                    self.metrics.setdefault('discovery_unstable', {})[league] = self.now().isoformat()
                    break
                # Keep bounded cursor and event identities, not entire payloads.
                traversal.charged_objects += response_object_charge(len(page.events))
                traversal.pages[-1] = None
                if traversal.complete:
                    await owned_thread(self._finish_discovery, page.pull_id, traversal, 'discovery_cursor_closed; moving_scope_omissions_uncertain')
                    self.discovery_progress.pop(league, None)
                    completed_at = self.now()
                    self.discovery_at[league] = completed_at
                    if self.ledger is not None:
                        self.ledger.record_discovery(league, completed_at=completed_at, objects=traversal.charged_objects)
                    self.metrics.get('discovery_unstable', {}).pop(league, None)
                    break
                if len(traversal.pages) >= traversal.max_pages:
                    await owned_thread(self._finish_discovery, page.pull_id, traversal, 'discovery_page_limit_reached')
                    self.discovery_progress.pop(league, None)
                    if self.ledger is not None:
                        self.ledger.clear_discovery_progress(league)
                    self.discovery_at[league] = now
                    self.metrics.setdefault('discovery_unstable', {})[league] = self.now().isoformat()
                    break
                self.checkpoint_discovery(league, traversal)
                # Give overdue pregame work a bounded share of the turn.
                # A large refresh backlog cannot take every discovery slot.
                urgent, scheduled = due_now()
                await self.refresh(urgent, policy, between_discovery_pages=True)
                await self.refresh(scheduled[:self.page_limit], policy)
            self.metrics.setdefault('discovery_complete', {})[league] = traversal.complete
        self.phase = 'waiting_for_cycle'
        return policy

    def approaching_events(self, at, policy):
        return [event for event in self.scheduled_events(at=at)
                if not event.active and at < event.starts_at <= at + policy.approaching_window]

    def next_pregame_refresh(self, at, policy, next_scan):
        # Wake at every selected event deadline or a faster-band boundary. This
        # also covers games outside the final two hours without new discovery.
        if policy is None:
            return next_scan
        deadlines = [next_scan]
        for event in self.scheduled_events(at=at):
            deadlines.append(max(at, poll_slot(event, at, policy)[1]))
            for window in (policy.approaching_window, policy.imminent_window, policy.near_window):
                boundary = event.starts_at-window
                if at < boundary:
                    deadlines.append(boundary)
        return min(deadlines)

    def controls_to_schedule(self):
        c = self.controls()
        return dict(stopped=c['stopped'], paused=c['source_paused'])

    @operation
    def provider_status(self, state, code, reason):
        yield (dict(type='sgo_status', source='sportsgameodds', state=state, reason_code=code, reason=reason), deepcopy(self.service.states))

    async def state(self, state, code, reason, *, provider_committed=False):
        if code == 'sgo_connecting':
            self.metrics.pop('resume_checked', None)
        self.metrics.update(state=state, reason_code=code)
        if self.service.database_mode and not provider_committed:
            await call(self.service, self.provider_status, state, code, reason)
        await call(self.service, self.service.source_state, 'novig', state, reason)
        await call(self.service, self.service.source_state, 'prophetx', state, reason)

    async def run(self):
        from psycopg import OperationalError
        from psycopg.errors import QueryCanceled

        if not self.service.database_mode:
            await self.state('unavailable', 'sgo_database_required', 'SportsGameOdds requires current-row storage.')
            return
        try:
            await self.state('connecting', 'sgo_connecting', 'Connecting to SportsGameOdds account usage.')
            while not self.controls()['stopped'] and not self.controls()['source_paused']:
                try:
                    await self.initialize()
                    retained, truncated = await asyncio.to_thread(
                        retained_schedule, aggregate_scope(self.service.config), self.now(), self.max_events,
                        include_live=live_enabled(self.service.config))
                    self.events.update(retained)
                    self.metrics.update(retained_schedule_events=len(retained), retained_schedule_truncated=truncated)
                    if self.ledger is not None:
                        self.discovery_at.update(self.ledger.discovery_schedule(now=self.now()))
                        self.restore_discovery()
                    break
                except RuntimeError as exc:
                    if not await self.wait_for_dispatch(exc, retry_at=self.now()+timedelta(minutes=1)):
                        raise
                    await asyncio.sleep(60)
            from .activity_collector import ActivityBudgetDelayed, ActivityCollector
            if getattr(self.service, 'activity_mode_enabled', False):
                from .native_reference_refresh import NativeReferenceRefresh
                await ActivityCollector(self, refresh_references=NativeReferenceRefresh(self)).run()
                return
            next_scan = self.now()
            policy = None
            while not self.controls()['stopped'] and not self.controls()['source_paused']:
                now = self.now()
                if await self.recover_publication():
                    await asyncio.sleep(1)
                    continue
                scanning = policy is None or now >= next_scan
                if scanning:
                    next_scan = now + SCAN_INTERVAL
                try:
                    await self.refresh_account_if_due()
                    if scanning:
                        policy = await self.cycle()
                    else:
                        due = due_events(self.scheduled_events(at=now), now, policy=policy,
                                         **self.controls_to_schedule())
                        await self.refresh(due, policy)
                except ActivityBudgetDelayed as exc:
                    if str(exc) == 'sgo_request_in_flight':
                        await asyncio.sleep(max(0, (exc.retry_at-self.now()).total_seconds()))
                        continue
                    self.phase = 'waiting_for_storage'
                    self.metrics['next_refresh_at'] = exc.retry_at.isoformat()
                    await self.state('budget_delayed', 'ordinary_storage_busy',
                                     'SportsGameOdds is waiting for storage admission.')
                    await asyncio.sleep(max(0, (exc.retry_at-self.now()).total_seconds()))
                    continue
                except RuntimeError as exc:
                    policy = None
                    if str(exc) == 'daily object pacing limit':
                        self.phase = 'waiting_for_budget'
                        delay, code = 60*60, 'sgo_daily_pacing'
                        if isinstance(exc, DailyObjectPacing):
                            delay = min(delay, max(1, (exc.retry_at-self.now()).total_seconds()))
                            self.metrics['daily_pacing'] = dict(eligible_retry_at=exc.retry_at.isoformat(),
                                requested=exc.requested, rolling=exc.rolling, allowance=exc.allowance)
                        reason = 'SportsGameOdds is waiting for its daily object budget; prices retain their original source times.'
                        next_scan = max(next_scan, self.now()+timedelta(seconds=delay))
                        await self.state('budget_delayed', code, reason)
                    elif not await self.wait_for_dispatch(exc, retry_at=next_scan):
                        raise
                else:
                    self.metrics.pop('daily_pacing', None)
                    if self.metrics['state'] != 'available':
                        await self.state('available', 'sgo_cycle_complete',
                                         'SportsGameOdds scans are scheduled. Individual source clocks and availability apply.')
                at = self.now()
                wake_at = min(next_scan, self.next_pregame_refresh(at, policy, next_scan))
                self.metrics['next_refresh_at'] = wake_at.isoformat()
                await asyncio.sleep(max(0, (wake_at-at).total_seconds()))
        except asyncio.CancelledError:
            raise
        except (OperationalError, QueryCanceled):
            raise
        except Exception as exc:
            failure(__name__, 'sgo_worker_failed', exc)
            reasons = {'account reset evidence unavailable':'The provider did not report an account reset time.',
                       'account reset evidence expired':'The account reset evidence has expired.',
                       'current account usage evidence unavailable or changed':'Current account usage could not be safely reconciled.',
                       'unresolved provider object reservation':'An earlier provider request has an unresolved object charge.',
                       'provider rate limited':'The provider rate limit was reached.',
                       'provider rejected cursor':'The provider rejected a discovery cursor and the incomplete walk was discarded.',
                       'daily object pacing limit':'The daily object pacing limit has been reached.'}
            reason = reasons.get(str(exc), 'SportsGameOdds collection is unavailable; check account and source status.')
            self.metrics['state']='unavailable'
            self.metrics['reason_code']='sgo_account_or_collection_unavailable'
            self.metrics['limitation']=reason
            if not self.closed and self.service.dispatch:
                await self.state('unavailable', 'sgo_account_or_collection_unavailable',
                    reason)
        finally:
            await self.close()

    def reopen_after_sql_failure(self):
        """Retry with the same worker and durable ledger after closing owned HTTP."""
        if not self.owns_transport:
            return False
        self.transport = SportsgameoddsTransport()
        self.closed = False
        return True

    async def wait_for_dispatch(self, exc, *, retry_at):
        # Retry read-only balance checks. Paid dispatch still requires a fresh
        # agreeing balance, with every unresolved reservation left in place.
        if isinstance(exc, AccountAdmissionDelayed):
            self.phase, code = 'waiting_for_usage', exc.reason_code
            retry_at = exc.retry_at or retry_at
            reason = 'SportsGameOdds account limits or usage evidence are delaying requests.'
        elif str(exc) == 'request rate limit':
            self.phase, code = 'waiting_for_rate', 'sgo_request_rate'
            reason = 'SportsGameOdds is waiting for its request limit to reset.'
        elif isinstance(exc, DiscoveryScopeMismatch):
            self.phase, code = 'waiting_for_retry', 'sgo_discovery_league_mismatch'
            reason = 'SportsGameOdds returned events outside the requested league. Discovery did not advance.'
        elif isinstance(exc, (TransportFailure, RejectedCursor)) or str(exc) in (
                'provider rate limited', 'provider response unsuccessful', 'provider page admission interrupted'):
            self.phase, code = 'waiting_for_retry', 'sgo_scan_interrupted'
            reason = 'SportsGameOdds will retry on the next scan. Any uncertain cost remains reserved.'
        elif str(exc) in ('unresolved provider object reservation',
                'unresolved object reservation', 'collection paused or rate limited'):
            self.phase, code = 'waiting_for_reconciliation', 'sgo_charge_unresolved'
            reason = 'SportsGameOdds is waiting for accounting or provider controls to allow dispatch.'
        elif str(exc) in ('account usage unavailable', 'account usage request failed',
                          'current account usage evidence unavailable or changed'):
            self.phase, code = 'waiting_for_usage', 'sgo_usage_unreconciled'
            reason = 'SportsGameOdds is waiting for a fresh provider balance that agrees with the ledger.'
        else:
            return False
        self.metrics['next_refresh_at'] = retry_at.isoformat()
        await self.state('budget_delayed', code, reason)
        return True

    async def close(self):
        self.closed = True
        manual = self.metrics.get('manual_reference_refresh') or {}
        if (manual.get('state') in ('queued','running')
                and not (self.pending_publication or {}).get('manual_reference_refresh')):
            if self.manual_reference_batch and self.manual_reference_batch.get('request_started_at'):
                await self.record_manual_reference_page(self.manual_reference_batch, {}, reason='sgo_manual_worker_stopped')
            else:
                self.finish_manual_reference_refresh('sgo_manual_worker_stopped')
        try:
            await self.transport.close()
        finally:
            self.key = None
