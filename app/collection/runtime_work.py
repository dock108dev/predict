"""Worker progress is operational evidence, independent of price authority."""

from copy import deepcopy
from datetime import timedelta

from psycopg.errors import InsufficientPrivilege, QueryCanceled

from app.comparison.native_observation import PMUS_STREAM_LANE, REST_LANES
from app.diagnostics import failure
from app.research.paper_board import READ_WINDOW
from app.storage.store import stamp

from .current_policy import DEFAULT, PAUSABLE_SOURCES, aggregate_provider, source_paused
from .runtime_status import clock

NATIVE_QUOTE_WORKERS = {
    **{lane: (venue, 'native_books_' + venue) for venue, lane in REST_LANES.items()},
    PMUS_STREAM_LANE: ('polymarket_us', 'native_stream_continuity'),
}
QUOTE_LANE_PROVIDERS = {**{lane: provider for lane, (provider, _) in NATIVE_QUOTE_WORKERS.items()},
                        'sportsgameodds': 'sportsgameodds'}


def dashboard_feeds(progress, at):
    """Project the actual Dashboard workers even when direct adapters are off."""
    from .native_trading import BOOKS_PER_TURN, COLD_BOOK_INTERVAL, DISCOVERY_SECONDS, READ_SECONDS, TURN_PAUSE_SECONDS

    feeds = []
    activity = progress.get('feed_activity', {})
    supervision = progress.get('workers', {})
    owner = supervision.get('native_dashboard', {})
    discovery = supervision.get('native_discovery', {})
    deadline = max(COLD_BOOK_INTERVAL, timedelta(seconds=DISCOVERY_SECONDS)) + timedelta(
        seconds=READ_SECONDS + TURN_PAUSE_SECONDS)
    for venue in BOOKS_PER_TURN:
        detail = dict(activity.get(venue, {}))
        worker = supervision.get('native_books_' + venue, {})
        state, reason = detail.get('state', 'starting'), detail.get('reason')
        access = progress.get('access_gaps', {}).get(venue)
        checked = detail.get('checked_at')
        response = detail.get('last_response_at')
        publication = detail.get('last_publication_at')
        delivery_progress = max((stamp(value) for value in (response, publication) if value), default=None)
        if progress.get('state') == 'failed':
            state, reason = 'failed', progress.get('reason')
        elif owner.get('state') in ('retrying', 'failed'):
            state, reason = owner['state'], owner.get('reason')
        elif worker.get('state') in ('retrying', 'failed'):
            state, reason = worker['state'], worker.get('reason')
        elif access:
            state, reason = 'unavailable', access
        elif state in ('starting', 'quiet') and not detail.get('bindings') and discovery.get('state') in ('retrying', 'failed'):
            state, reason = discovery['state'], discovery.get('reason')
        elif not detail.get('bindings') and detail.get('discovery_error'):
            state, reason = 'unavailable', ('venue_catalog_publication_failed'
                if detail.get('discovery_error_stage') == 'publication' else 'venue_discovery_failed')
        elif not detail.get('bindings') and (gap := detail.get('discovery_gaps', {}).get(venue)) and (
                gap != 'kalshi_catalog_occurrence_unobserved'):
            state, reason = 'unavailable', gap
        elif (checked and stamp(checked) + deadline < at
              and (delivery_progress is None or delivery_progress + deadline < at)):
            state, reason = 'stalled', 'venue_turn_overdue'
        elif state in ('running', 'receiving') and (tried := detail.get('last_attempt_at')):
            accepted = detail.get('last_accepted_at', detail.get('first_attempt_at', tried))
            if stamp(accepted) + deadline < at:
                if delivery_progress is not None and delivery_progress + deadline >= at:
                    state, reason = 'deferred', 'venue_price_admission_overdue'
                else:
                    state, reason = 'stalled', 'venue_receipt_overdue'
        attempts = [detail.get(key) for key in ('last_attempt_at', 'last_discovery_attempt_at')]
        detail.update(provider=venue, owner='dashboard_collector', state=state, reason=reason,
                      last_attempt_at=max(filter(None, attempts), default=None),
                      retry_at=worker.get('retry_at'))
        feeds.append(with_controls(detail))
    return feeds


def source_feed(name, worker, service, at):
    metrics = getattr(worker, 'metrics', {})
    state, reason = metrics.get('worker_state', 'starting'), metrics.get('worker_reason')
    next_due = metrics.get('next_refresh_at')
    if name == 'sportsgameodds':
        owner = 'sportsbook_reference'
        admission = metrics.get('account_admission', {})
        plan = metrics.get('ordinary_poll_plan', {})
        cadence = metrics.get('activity_mode', {}).get('settings', {}).get('monitor_interval_seconds')
        if state == 'running':
            if admission.get('state') == 'blocked' or plan.get('reason') or metrics.get('state') == 'budget_delayed':
                state, reason = 'waiting', admission.get('reason_code') or plan.get('reason') or metrics.get('reason_code')
                next_due = admission.get('retry_at') or next_due
            elif metrics.get('last_commit_error'):
                state, reason = 'deferred', metrics['last_commit_error']
            elif cadence and next_due and stamp(next_due) + timedelta(seconds=cadence) < at:
                state, reason = 'stalled', 'scheduled_sgo_turn_overdue'
            elif (getattr(worker, 'phase', None) == 'waiting_for_cycle' and next_due
                  and stamp(next_due) > at):
                state, reason = 'quiet', 'waiting_for_scheduled_sgo_turn'
            elif metrics.get('state') in ('error', 'unavailable'):
                state, reason = 'unavailable', metrics.get('reason_code')
    elif name == 'novig_public':
        owner = 'fee_catalog'
        if state == 'running':
            catalog = metrics.get('sgo_catalog_state', '')
            state, reason = ('unavailable', catalog) if catalog.startswith(('novig_public_http_', 'novig_public_catalog_unavailable')) else (
                'receiving', None) if catalog == 'observed' else ('quiet', 'waiting_for_linked_markets')
    elif name == 'public_sportsbook':
        owner = 'public_sportsbook'
        leagues = metrics.get('leagues', {}).values()
        latest = max(leagues, key=lambda row: row.get('attempted_at', ''), default={})
        metrics = dict(metrics, last_attempt_at=latest.get('attempted_at'),
                       last_accepted_at=max((row['received_at'] for row in leagues if row.get('received_at')), default=None))
        if state == 'running':
            state, reason = ('unavailable', latest.get('reason')) if latest.get('state') == 'deferred' else (
                'receiving', None) if latest.get('received_at') else ('quiet', 'waiting_for_public_board')
    else:
        owner = 'direct_adapter'
        if state == 'running':
            health = getattr(service, 'states', {}).get(name, {})
            state, reason = {
                'available': ('receiving', None),
                'budget_delayed': ('waiting', health.get('reason_code')),
                'unavailable': ('unavailable', metrics.get('gap') or health.get('reason_code')),
            }.get(metrics.get('state') or health.get('state'), ('running', None))
    provider = {'novig_public': 'novig', 'novig_native': 'novig'}.get(name, name)
    return with_controls(dict(provider=provider, owner=owner, state=state, reason=reason,
                             next_due_at=next_due, last_attempt_at=metrics.get('last_attempt_at'),
                             last_accepted_at=metrics.get('last_accepted_at'),
                             last_publication_at=metrics.get('last_publication_at')))


def with_controls(row):
    return dict(row, can_pause=row['provider'] in PAUSABLE_SOURCES)


def sgo_quote_lane(metrics, feed, at):
    lane = deepcopy(metrics.get('quote_lane') or dict(provider='sportsgameodds', state=feed['state']))
    due_times = (lane.get('next_due_at') or feed.get('next_due_at'), lane.get('next_working_check_at'))
    scheduled = min((stamp(due) for due in due_times if due), default=None)
    lane['next_due_at'] = scheduled.isoformat() if scheduled else None
    if feed['state'] in ('failed', 'retrying') and lane['state'] != 'failed':
        lane.update(state=feed['state'], reason=feed['reason'])
    elif lane['state'] == 'running' and lane.get('phase') == 'publication':
        due = lane.get('publication_due_at')
        if due and at > stamp(due):
            lane.update(state='stalled', reason='sgo_publication_overdue',
                        interrupted_through=lane.get('last_attempt_at'))
    elif lane['state'] in ('starting', 'waiting', 'receiving', 'quiet') and feed['state'] in ('quiet', 'waiting'):
        lane.update(state=feed['state'], reason=feed['reason'])
    return lane


def novig_interruption(work, *, observed_at=None):
    for row in work.get('feeds', ()):
        if (row['provider'] == 'novig' and row['owner'] == 'dashboard_collector'
                and row['state'] in ('stalled', 'failed', 'retrying', 'unavailable')):
            # A crash can precede the first HTTP attempt or leave the
            # progress report behind the most recent SQL commit.
            if row['state'] == 'failed' and observed_at:
                return observed_at.isoformat()
            # Fence older books at the observed failure, never at a later read.
            return (row.get('last_accepted_at') or row.get('first_attempt_at') or row.get('last_attempt_at')
                    or (observed_at.isoformat() if observed_at else None))
    return None


def paper_progress(workers, audit, at):
    paper = deepcopy(workers)
    for name, row in paper.items():
        row.update(audit.get(name, {}))
        checked = row.get('last_attempt_at') or row.get('started_at')
        if row['state'] in ('running', 'waiting', 'starting') and checked and stamp(checked) + READ_WINDOW < at:
            row.update(state='stalled', reason='paper_worker_poll_overdue')
        if row['state'] != 'running' or not row.get('audit_checked_at') or row.get('audit_error'):
            continue
        state, reason = 'running', None
        if name == 'decisions':
            if row.get('duplicates'):
                state, reason = 'degraded', 'duplicate_decisions'
            elif row.get('missing') or row.get('missed'):
                state, reason = 'degraded', 'dashboard_read_window_missed'
            elif row.get('waiting'):
                state, reason = 'waiting', 'decision_window_open'
            elif row.get('awaiting_commit'):
                state, reason = 'waiting', 'awaiting_decision_commit'
            elif row.get('committed', 0) > row.get('selected', 0):
                state, reason = 'degraded', 'dashboard_offer_evidence_unavailable'
            elif not row.get('due'):
                state, reason = 'quiet', 'no_due_occurrences'
        elif row.get('pending_finals'):
            state, reason = 'waiting', 'retained_final_awaiting_grade'
        else:
            state, reason = 'quiet', 'no_ungraded_final'
        row.update(state=state, reason=reason)
    return paper


def read_paper_audit(connector):
    """Isolate bounded read failures from both write workers and their peers."""
    from app.research import paper_board, paper_live_results

    at = clock()
    readers = {'decisions': lambda db: paper_board.dispatch_progress(db, at),
               'grading': paper_live_results.grading_progress}
    results = {}
    try:
        with connector() as db, db.transaction():
            db.execute('SET TRANSACTION READ ONLY')
            db.execute("SET LOCAL statement_timeout='500ms'")
            for name, read in readers.items():
                try:
                    with db.transaction():
                        results[name] = dict(read(db), audit_error=None, audit_checked_at=at.isoformat())
                except (QueryCanceled, InsufficientPrivilege) as error:
                    results[name] = dict(audit_error='paper_audit_timeout' if isinstance(error, QueryCanceled)
                                         else 'database_permission_denied')
                except Exception as error:
                    failure(__name__, 'paper_audit_read', error)
                    results[name] = dict(audit_error='paper_audit_read_failed')
    except Exception as error:
        failure(__name__, 'paper_audit_connection', error)
        return {name: dict(audit_error='paper_audit_read_unavailable') for name in readers}
    return results


def prepare(service, dashboard, workers, audit, *, at=None):
    at = at or clock()
    config = getattr(service, 'config', DEFAULT)
    sources = getattr(service, 'workers', {})
    feeds = [source_feed(name, worker, service, at) for name, worker in sources.items()]
    if aggregate_provider(config) == 'sportsgameodds' and 'sportsgameodds' not in sources:
        feeds.append(source_feed('sportsgameodds', None, service, at))
    diagnostics, quote_lanes = {}, {}
    sgo = getattr(sources.get('sportsgameodds'), 'metrics', {})
    if sgo_feed := next((row for row in feeds if row['provider'] == 'sportsgameodds'), None):
        quote_lanes['sportsgameodds'] = sgo_quote_lane(sgo, sgo_feed, at)
    for key in ('early_checkpoint_working_admission', 'refresh_parse_failures', 'last_refresh_parse_failure',
                'manual_reference_refresh'):
        if key in sgo:
            diagnostics[key] = deepcopy(sgo[key])
    if dashboard is not None:
        progress = getattr(dashboard, 'progress', {})
        if (task := getattr(dashboard, 'task', None)) is not None and task.done():
            progress = dict(progress, state='failed', reason='dashboard_owner_exited')
        feeds += dashboard_feeds(progress, at)
        native = progress.get('quote_lanes', {})
        supervision = progress.get('workers', {})
        dashboard_owner = supervision.get('native_dashboard', {})
        for name, (provider, worker_name) in NATIVE_QUOTE_WORKERS.items():
            lane = deepcopy(native.get(name) or dict(state='starting'))
            lane['provider'] = provider
            owner = supervision.get(worker_name, {})
            if progress.get('state') == 'failed':
                lane.update(state='failed', reason=progress.get('reason'))
            elif dashboard_owner.get('state') in ('retrying', 'failed'):
                lane.update(state=dashboard_owner['state'], reason=dashboard_owner.get('reason'),
                            retry_at=dashboard_owner.get('retry_at'))
            elif owner.get('state') in ('retrying', 'failed') and lane.get('state') != 'failed':
                lane.update(state=owner['state'], reason=owner.get('reason'), retry_at=owner.get('retry_at'))
            quote_lanes[name] = lane
        if turn := progress.get('novig_book_turn'):
            diagnostics['novig_book_turn'] = deepcopy(turn)
    # Persist the actual control state even before the Admin reader decorates it.
    for row in [*feeds, *quote_lanes.values()]:
        if row.get('state') != 'failed' and source_paused(row.get('provider'), getattr(service, 'paused_sources', ())):
            row.update(state='paused', reason='source_paused')
    return dict(feeds=feeds, quote_lanes=quote_lanes, paper=paper_progress(workers, audit, at),
                diagnostics=diagnostics)


def apply_lane_controls(lanes, runtime):
    for row in lanes.values():
        if runtime['global_stopped']:
            row.update(state='stopped', reason='collection_stopped')
        elif source_paused(row.get('provider'), runtime['paused_sources']):
            row.update(state='paused', reason='source_paused')
        elif not runtime['healthy']:
            row.update(state='unavailable', reason='collector_unavailable')
        elif not runtime['active']:
            row.update(state='unavailable', reason='collection_dispatch_disabled')


def apply_controls(work, runtime):
    apply_lane_controls(work.get('quote_lanes', {}), runtime)
    for row in work.get('feeds', ()):
        provider = row.get('provider')
        if source_paused(provider, runtime['paused_sources']):
            row.update(state='paused', reason='source_paused')
        elif runtime['global_stopped']:
            row.update(state='stopped', reason='collection_stopped')
        elif not runtime['healthy']:
            row.update(state='unavailable', reason='collector_unavailable')
        elif not runtime['active']:
            row.update(state='unavailable', reason='collection_dispatch_disabled')
    if not runtime['healthy']:
        for name in ('decisions', 'grading'):
            if row := work.get('paper', {}).get(name):
                row.update(state='unavailable', reason='collector_unavailable')
