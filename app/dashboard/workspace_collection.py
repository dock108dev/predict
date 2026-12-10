"""Compact committed collection status and the existing owner controls."""

from datetime import datetime, timezone

from aiohttp import web
from .current_state import SelectionError

from app.collection.activity_mode import read_status
from app.collection.current_policy import PAUSABLE_SOURCES, RETIRED_ODDS_REASON, RETIRED_ODDS_SOURCE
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
    if plan:
        result.update(expected_reset_at=_iso(plan.get('expected_reset_at')), account_target=plan.get('account_target'),
                      planning_headroom=plan.get('planning_headroom'), hard_headroom=plan.get('hard_headroom'),
                      daily_plan_allowance=plan.get('daily_allowance'), operating_day_plan_spend=plan.get('operating_day_objects'))
    return result


def _fresh_pregame_reference(db, at):
    # Feed liveness needs one supported quote. Only the normal per-contract
    # selector can verify exact settlement, lines and opposing sportsbook pairs.
    return db.execute("""SELECT EXISTS (
        SELECT 1 FROM public.sgo_quote_revision quote
        WHERE is_current AND expires_at>%s AND COALESCE(checked_order,received_order)>%s
          AND source_order<=received_order AND COALESCE(checked_order,received_order)<=%s
          AND NOT EXISTS(SELECT 1 FROM public.sgo_line_presence p WHERE p.quote_id=quote.id AND p.expired)
          AND bookmaker_id=ANY(%s) AND facts->>'phase'='pregame'
          AND facts->>'period'='game' AND facts->>'partition' IS DISTINCT FROM 'three_way'
          AND facts->'available'='true'::jsonb AND facts->>'price_american' IS NOT NULL
          AND (facts->>'starts_at')::timestamptz>%s
        ) fresh""", (at, exact_time((at-REFERENCE_AGE).isoformat()), exact_time(at.isoformat()),
                     list(BEST_BOOKS), at)).fetchone()['fresh']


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
    if active and not retired and not reference_blocked and aggregate not in paused and problem not in (
            'Odds worker stopped', 'Odds source unavailable', 'Waiting on a credit hold'):
        at = datetime.now(timezone.utc)
        with connect() as db, db.transaction():
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            db.execute("SET LOCAL statement_timeout='3s'")
            schedule = read_status(db, at=at)
            next_discovery = stamp(schedule['next_monitor_at'])
            checkpoint = db.execute("""SELECT min(target_at) AS at
                FROM ev_experiment_task
                WHERE state='pending' AND checkpoint IN ('early','late')
                AND deadline_at>=%s""", (at,)).fetchone()['at']
            next_pull_at = min(next_discovery, max(at, checkpoint)) if checkpoint else next_discovery
            if (aggregate == 'sportsgameodds' and reference and reference['state'] in ('ready', 'checking')
                    and not _fresh_pregame_reference(db, at)):
                reference.update(state='stale', reason_code='sgo_pregame_reference_quotes_stale')
                monitor = schedule.get('runs', {}).get('monitor', {})
                completed = _iso(monitor.get('completed_at'))
                receipt = reference['last_valid_receipt_at']
                if (monitor.get('state') == 'partial'
                        and monitor.get('reason') in ('research_retention_capacity', 'research_sql_runway')
                        and completed and (not receipt or stamp(completed) >= stamp(receipt))):
                    reference.update(reason_code=monitor['reason'], observed_at=completed)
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

    app.router.add_get('/api/workspace/collection', compact)
    app.router.add_get('/api/admin/status', controls)
    app.router.add_get('/api/admin/current', controls)
    app.router.add_post('/api/admin/current', controls)
