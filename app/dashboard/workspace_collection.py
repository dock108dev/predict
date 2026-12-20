"""Compact committed collection status and the existing owner controls."""

from contextlib import closing
from datetime import datetime, timezone
import re
import sqlite3

from aiohttp import web
from .current_state import SelectionError

from app.collection.activity_mode import read_status
from app.collection.current_policy import PAUSABLE_SOURCES, RETIRED_ODDS_REASON, RETIRED_ODDS_SOURCE
from app.collection import runtime_status
from app.comparison.sgo_reference import BEST_BOOKS
from app.owned_work import joined_thread
from app.storage.native_trading import REFERENCE_AGE
from app.storage.store import connect, exact_time, stamp

from .local_security import PublicRequestError, read_json


def _iso(value):
    try:
        return stamp(value).isoformat() if value else None
    except (AttributeError, TypeError, ValueError):
        return None


def _latest_provider_response():
    from app.collection.original_receipts import directory
    from .receipt_audit import _sqlite

    path = directory().parent / 'sportsgameodds-ledger.sqlite3'
    try:
        with closing(_sqlite(path)) as ledger:
            response = ledger.execute('''SELECT response_at,http_status FROM sgo_request_trace
                WHERE http_status IS NOT NULL AND response_at IS NOT NULL
                ORDER BY response_at DESC LIMIT 1''').fetchone()
        if response:
            return dict(last_provider_response_at=datetime.fromtimestamp(response['response_at'], timezone.utc).isoformat(),
                        last_provider_response_status=response['http_status'])
    except (sqlite3.Error, OSError, ValueError, OverflowError):
        pass
    return {}


def _sportsbook_reference(current, runtime, sources, active, paused):
    source = next((row for row in sources if row.get('provider') == 'sportsgameodds'), None)
    if source is None and current.get('config', {}).get('aggregate_provider') != 'sportsgameodds':
        return None
    source = source or {}
    metrics = source.get('metrics') or {}
    admission = metrics.get('account_admission') or {}
    usage = metrics.get('provider_usage') or {}
    plan = metrics.get('ordinary_poll_plan') or {}
    source_status = list((source.get('status') or {}).values())
    delayed = next((row['reason_code'] for row in [metrics, *source_status] if row.get('state') == 'budget_delayed'
                    and (row.get('reason_code') or '').startswith('sgo_')), None)
    reason = retry_at = observed_at = interval = metric = None
    if runtime.get('global_stopped'):
        state, reason = 'stopped', 'collection_stopped'
    elif 'sportsgameodds' in paused:
        state, reason = 'paused', 'source_paused'
    elif runtime.get('healthy') is False or current.get('service_state') == 'unavailable':
        state, reason = 'unavailable', 'collector_unavailable'
    elif not active:
        state, reason = 'unavailable', 'collection_dispatch_disabled'
    elif admission.get('state') == 'blocked':
        state, reason = 'blocked', admission.get('reason_code')
        retry_at, observed_at = _iso(admission.get('retry_at')), _iso(admission.get('at'))
        interval, metric = admission.get('interval'), admission.get('metric')
    elif source.get('worker_behavior') in ('terminal_failure', 'unavailable'):
        state, reason = 'unavailable', 'source_unavailable'
    elif plan.get('reason'):
        state, reason = 'blocked', plan['reason']
        observed_at = _iso(plan.get('observed_at'))
    elif admission.get('state') == 'ready':
        state, observed_at = 'ready', _iso(admission.get('at'))
    elif delayed:
        state, reason = 'blocked', delayed
    elif metrics.get('state') == 'available' or any(row.get('state') == 'available' for row in source_status):
        state = 'ready'
    else:
        state = 'checking'
    interval_usage = (usage.get('intervals') or {}).get(interval) or {}
    quantity = {'objects': 'objects', 'object': 'objects', 'requests': 'requests', 'request': 'requests'}.get(metric)
    result = dict(source='sportsgameodds', scope='sportsbook_reference', state=state, reason_code=reason,
                observed_at=observed_at, retry_at=retry_at, interval=interval, metric=quantity,
                interval_used=interval_usage.get('used_' + quantity) if quantity else None,
                interval_limit=interval_usage.get('max_' + quantity) if quantity else None,
                provider_reset_at=_iso(usage.get('reset_at')),
                last_valid_receipt_at=_iso(source.get('last_valid_receipt_at')))
    if state == 'blocked' and admission.get('state') == 'blocked' and admission.get('fact'):
        result['admission_fact'] = admission['fact']
        result['usage_observed_at'] = _iso(admission.get('usage_observed_at'))
    result.update(_latest_provider_response())
    if plan:
        result.update(expected_reset_at=_iso(plan.get('expected_reset_at')), account_target=plan.get('account_target'),
                      planning_headroom=plan.get('planning_headroom'), hard_headroom=plan.get('hard_headroom'),
                      daily_plan_allowance=plan.get('daily_allowance'), operating_day_plan_spend=plan.get('operating_day_objects'))
    return result


def _pregame_reference_clocks(db, at):
    # Feed liveness needs one supported quote. Only the normal per-contract
    # selector can verify exact settlement, lines and opposing sportsbook pairs.
    return db.execute("""SELECT
        to_timestamp(max(COALESCE(checked_order,received_order))) committed_at,
        COALESCE(bool_or(expires_at>%s AND COALESCE(checked_order,received_order)>%s
            AND (facts->>'starts_at')::timestamptz>%s),false) fresh
        FROM public.sgo_quote_revision quote
        WHERE is_current
          AND source_order<=received_order AND COALESCE(checked_order,received_order)<=%s
          AND NOT EXISTS(SELECT 1 FROM public.sgo_line_presence p WHERE p.quote_id=quote.id AND p.expired)
          AND bookmaker_id=ANY(%s) AND facts->>'phase'='pregame'
          AND facts->>'period'='game' AND facts->>'partition' IS DISTINCT FROM 'three_way'
          AND facts->'available'='true'::jsonb AND facts->>'price_american' IS NOT NULL
        """, (at, exact_time((at-REFERENCE_AGE).isoformat()), at, exact_time(at.isoformat()),
              list(BEST_BOOKS))).fetchone()


def status(provider):
    current = provider.status()
    runtime = current.get('data_runtime', {})
    sources = current.get('sources', [])
    aggregate = current.get('config', {}).get('aggregate_provider', 'sportsgameodds')
    retired = aggregate == RETIRED_ODDS_SOURCE
    source = next((row for row in sources if row.get('provider') == aggregate), {})
    last_pull_at = None if retired else source.get('last_valid_receipt_at')
    active = bool(current.get('dispatch_enabled'))
    paused = runtime.get('paused_sources') or []
    reference = (dict(source=RETIRED_ODDS_SOURCE, scope='sportsbook_reference',
                      state='retired', reason_code='provider_retired') if retired
                 else _sportsbook_reference(current, runtime, sources, active, paused))
    state = 'Collecting'
    problem = None
    if runtime.get('healthy') is False or current.get('service_state') == 'unavailable':
        state = 'Collection unavailable'
        problem = 'Collector heartbeat unavailable'
    elif runtime.get('global_stopped'):
        state = 'Collection stopped'
    elif retired:
        state = 'Collecting native venues' if active else 'Collection idle'
        problem = RETIRED_ODDS_REASON
    elif aggregate in paused:
        state = 'Source paused'
    elif not active:
        state = 'Collection idle'
        if current.get('config', {}).get('enabled'):
            problem = 'Collection dispatch is blocked'
    else:
        behavior = source.get('worker_behavior')
        problem = {
            'terminal_failure': 'Odds worker stopped',
            'unavailable': 'Odds source unavailable',
            'accounting_hold': 'Waiting on a credit hold',
            'retrying': 'Odds source retry pending',
            'waiting_for_cycle': None,
        }.get(behavior)
        if not problem and any(row.get('state') == 'budget_delayed' for row in source.get('status', {}).values()):
            problem = 'Odds pull delayed by the collection budget'

    next_pull_at = None
    reference_blocked = aggregate == 'sportsgameodds' and reference and reference['state'] == 'blocked'
    scheduling = active and not retired and not reference_blocked and aggregate not in paused and problem not in (
        'Odds worker stopped', 'Odds source unavailable', 'Waiting on a credit hold')
    if scheduling or (reference and not retired and getattr(provider, 'database_mode', False)):
        at = datetime.now(timezone.utc)
        with connect() as db, db.transaction():
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            db.execute("SET LOCAL statement_timeout='3s'")
            if scheduling:
                schedule = read_status(db, at=at)
                next_discovery = stamp(schedule['next_monitor_at'])
                checkpoint = db.execute("""SELECT min(target_at) AS at
                    FROM ev_experiment_task
                    WHERE state='pending' AND checkpoint IN ('early','late')
                    AND deadline_at>=%s""", (at,)).fetchone()['at']
                next_pull_at = min(next_discovery, max(at, checkpoint)) if checkpoint else next_discovery
            if aggregate == 'sportsgameodds' and reference:
                clocks = _pregame_reference_clocks(db, at)
                reference.update(last_committed_quote_at=_iso(clocks.get('committed_at')),
                                 committed_quotes_fresh=clocks['fresh'])
            if (reference and reference['state'] in ('ready', 'checking')
                    and reference.get('committed_quotes_fresh') is False):
                reference.update(state='stale', reason_code='sgo_pregame_reference_quotes_stale')
                monitor = schedule.get('runs', {}).get('monitor', {}) if scheduling else {}
                completed = _iso(monitor.get('completed_at'))
                committed = reference['last_committed_quote_at']
                if (monitor.get('state') == 'partial'
                        and monitor.get('reason') in ('research_retention_capacity', 'research_sql_runway',
                                                     'current_observation_disk_free_floor')
                        and completed and (not committed or stamp(completed) >= stamp(committed))):
                    reference.update(reason_code=monitor['reason'], observed_at=completed)
        if next_pull_at is not None:
            retry_at = source.get('metrics', {}).get('next_refresh_at')
            if problem and retry_at:
                next_pull_at = max(next_pull_at, stamp(retry_at))
            next_pull_at = next_pull_at.isoformat()
    return dict(state=state, last_pull_at=last_pull_at, next_pull_at=next_pull_at,
                problem=problem, sportsbook_reference=reference, provider_requests=0)


def mount(app, provider):
    async def compact(request):
        if request.query:
            raise PublicRequestError('Collection status takes no filters.')
        value = await joined_thread(__name__, 'collection_status_after_cancellation',
                                    lambda: status(provider))
        return web.json_response(value)

    async def quote_lanes(request):
        if request.query:
            raise PublicRequestError('Quote feed status takes no filters.')

        def read():
            if not getattr(provider, 'database_mode', False):
                return provider.status().get('worker_health', {}).get('quote_lanes', {})
            with connect() as db, db.transaction():
                db.execute("SET LOCAL statement_timeout='1s'")
                return runtime_status.read_quote_lanes(db)

        value = await joined_thread(__name__, 'quote_feed_status_after_cancellation', read)
        return web.json_response(dict(quote_lanes=value, provider_requests=0))

    async def storage(request):
        if request.query:
            raise PublicRequestError('Storage status takes no filters.')
        from app.research.storage_status import report

        def read():
            with connect() as db, db.transaction():
                db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                db.execute("SET LOCAL statement_timeout='3s'")
                db.execute("SET LOCAL jit='off'")
                return report(db, datetime.now(timezone.utc))

        value = await joined_thread(__name__, 'storage_status_after_cancellation', read)
        return web.json_response(value)

    async def controls(request):
        if request.method in ('GET', 'HEAD'):
            value = await joined_thread(__name__, 'owner_status_after_cancellation', provider.status)
            return web.json_response(value)
        body = await read_json(request)
        if not isinstance(body, dict):
            raise PublicRequestError('Exact collection control required.')
        if (body.get('action') in ('refresh', 'recover_accounting')
                or body == {'action': 'pause', 'source': RETIRED_ODDS_SOURCE}):
            raise SelectionError(409, 'provider_retired', RETIRED_ODDS_REASON)
        if body == {'action': 'stop'}:
            await provider.stop()
        elif (set(body) == {'action', 'source'} and body['action'] == 'pause'
                and body['source'] in PAUSABLE_SOURCES):
            await provider.pause(body['source'])
        elif set(body) == {'action', 'runtime_id', 'candidate_digest'} and body['action'] == 'recover':
            await provider.recover(body['runtime_id'], body['candidate_digest'])
        else:
            raise PublicRequestError('Unsupported collection control.')
        value = await joined_thread(__name__, 'owner_status_after_control', provider.status)
        return web.json_response(value)

    async def sgo_refresh(request):
        if request.query:
            raise PublicRequestError('The SportsGameOdds refresh takes no query filters.')
        if request.method == 'GET':
            read = getattr(provider, 'sgo_refresh_status', None)
            value = await joined_thread(__name__, 'owner_sgo_refresh_status', read) if read else {'enabled': False, 'refresh': None}
            return web.json_response(value, headers={'Cache-Control': 'no-store'})
        body = await read_json(request)
        if (not isinstance(body, dict) or set(body) - {'event_id'}
                or ('event_id' in body and (not isinstance(body['event_id'], str)
                                            or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', body['event_id'])))):
            raise PublicRequestError('Choose one exact SportsGameOdds event ID or leave it blank.')
        submit = getattr(provider, 'refresh_sgo', None)
        if submit is None:
            raise SelectionError(409, 'sgo_refresh_unavailable', 'The owning collector is required for a refresh.')
        result = await submit(body.get('event_id'))
        return web.json_response({'refresh': result['refresh'], 'runtime_id': result['runtime_id']}, status=202,
                                 headers={'Cache-Control': 'no-store'})

    app.router.add_get('/api/workspace/collection', compact)
    app.router.add_get('/api/workspace/quote-lanes', quote_lanes)
    app.router.add_get('/api/admin/storage', storage)
    app.router.add_get('/api/admin/status', controls)
    app.router.add_get('/api/admin/current', controls)
    app.router.add_post('/api/admin/current', controls)
    app.router.add_get('/api/admin/sgo-refresh', sgo_refresh, allow_head=False)
    app.router.add_post('/api/admin/sgo-refresh', sgo_refresh)
