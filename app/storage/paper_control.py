"""Current owner intent and operational observations, independent of history filters."""

from fractions import Fraction
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.collection import runtime_status
from app.collection.runtime_work import QUOTE_LANE_PROVIDERS
from app.comparison import fee_mode, main_first, main_risk
from app.research.workspace import SelectionError
from . import availability, market_delivery, native_trading, paper_configuration, verified_paper


def _lanes(lanes, runtime):
    states = {}
    for lane, venue in QUOTE_LANE_PROVIDERS.items():
        if not runtime:
            state = 'unknown'
        elif runtime['global_stopped']:
            state = 'stopped'
        elif venue in runtime['paused_sources']:
            state = 'paused'
        elif runtime.get('states', {}).get(venue, {}).get('state') == 'accounting_hold':
            state = 'held'
        else:
            state = lanes.get(lane, {}).get('state') or 'unknown'
        states[lane] = state
    return states


def health(db):
    runtime = db.execute("""SELECT global_stopped,paused_sources
        FROM public.data_runtime WHERE singleton""").fetchone()
    return _lanes(runtime_status.read_quote_lanes(db), runtime)


def _schedules(db):
    """Only policies still capable of collecting or deciding. Stop targets the whole family."""
    rows = db.execute("""SELECT c.id, c.payload->>'name' AS name, c.payload->>'start_date' AS starts,
            c.payload->>'end_date' AS ends, r.cutoff_at
        FROM public.visible_paper_campaign c
        LEFT JOIN public.paper_campaign_retirement r ON r.campaign_id=c.id
        WHERE NOT (c.payload ? 'parent_experiment_id')
          AND NOT EXISTS (SELECT 1 FROM public.paper_campaign n WHERE n.payload->>'supersedes'=c.id)
          AND (r.cutoff_at IS NULL OR r.cutoff_at > statement_timestamp())
          AND coalesce((c.payload->>'expires_at')::timestamptz,
              ((c.payload->>'end_date')::date + 1)::timestamp AT TIME ZONE 'America/New_York')
              > statement_timestamp()
        ORDER BY c.created_at,c.id""")
    return [dict(row, cutoff_at=row['cutoff_at'].isoformat() if row['cutoff_at'] else None)
            for row in rows]


def _legacy(run):
    if run['policy'] == 'markets-1':
        return 'Markets'
    if run['paper_policy'] == main_first.POLICY:
        return 'Main-first'
    if run['paper_policy'] == verified_paper.POLICY:
        return '$25 net win'
    return 'Availability checks'


def _collection(runtime):
    if not runtime['runtime_id']:
        return 'unavailable'
    if runtime['global_stopped']:
        return 'stopped'
    if not runtime['healthy']:
        return 'stale'
    return 'active' if runtime['dispatch'] else 'idle'


def read(db):
    """Use the caller's read-only snapshot. Nothing here grants dispatch authority."""
    run = paper_configuration.current(db)
    active = bool(run and not run['stopped_at'])
    enabled = active and run['policy'] == 'markets-2'
    legacy = _legacy(run) if active and not enabled else None
    schedules = _schedules(db)
    installed = paper_configuration.installed(db)
    versions = paper_configuration.history(db) if installed else []
    runtime = runtime_status.read_runtime(db)
    status = runtime.get('status', {})
    lanes = _lanes(status.get('worker_health', {}).get('quote_lanes', {}),
                   runtime if runtime['runtime_id'] else None)
    source = next((p for p in status.get('sources', []) if p.get('provider') == 'sportsgameodds'), {})
    metrics = source.get('metrics', {})
    objects = metrics.get('objects', {})
    at = db.execute('SELECT clock_timestamp() AS at').fetchone()['at']
    collection = _collection(runtime)
    worker_at = run['worker_at'] if active else None
    worker = 'off'
    if active:
        worker = 'unavailable'
        if worker_at:
            age = (at - worker_at).total_seconds()
            worker = 'fresh' if 0 <= age <= runtime_status.HEARTBEAT_SECONDS else 'stale'
    pressure = bool(active and run['pressure'])
    blockers = []
    if legacy:
        blockers.append(f'Stop legacy {legacy} before enabling Paper Trading.')
    if schedules:
        blockers.append('Earlier paper schedules must end before enabling Paper Trading.')
        if any(row['cutoff_at'] for row in schedules):
            blockers.append('A recorded cutoff cannot change. Check collection and order controls in Admin.')
    if not installed:
        blockers.append('Paper Trading needs a database upgrade before it can be enabled.')
    if active and worker != 'fresh':
        blockers.append(f'Worker {worker}. New checks and fills are unconfirmed.')
    if pressure:
        blockers.append('Storage pressure blocks new checks.')
    halt = None
    if active and run['policy'] in ('markets-1', 'markets-2'):
        halt = db.execute('SELECT observed_at FROM public.market_delivery_gap WHERE run_id=%s',
                          (run['id'],)).fetchone()
        if halt:
            blockers.append('Offer delivery halted. New checks are blocked.')
    if not fee_mode.read(db)['enabled']:
        blockers.append('Paper Trading requires fee-inclusive calculations.')
    if collection != 'active' and active:
        blockers.append(f'Collection {collection}. New prices are unconfirmed.')
    if objects.get('paused') or source.get('worker_behavior') == 'accounting_hold':
        blockers.append('SportsGameOdds credit hold. Check reservations in Support.')
    elif objects.get('held'):
        blockers.append(f"SportsGameOdds last reported {objects['held']} reserved objects. Check usage in Support.")
    if metrics.get('account_admission', {}).get('state') == 'blocked' or objects.get('available') == 0:
        blockers.append('SportsGameOdds credit admission blocked.')
    # A durable reference interruption can precede its next heartbeat. A
    # pause on one exchange still allows checks on another healthy venue.
    ready = {source for lane, source in QUOTE_LANE_PROVIDERS.items()
             if lanes[lane] in ('running', 'receiving', 'quiet', 'healthy')}
    if collection == 'active' and 'sportsgameodds' in ready and availability.health(db, at)[2]['interrupted']:
        blockers.append('SportsGameOdds reference interrupted. New comparisons are blocked.')
    can_proceed = enabled and not blockers and 'sportsgameodds' in ready and bool(ready.intersection(availability.VENUES))
    for provider, name in [('sportsgameodds', 'SportsGameOdds'), ('kalshi', 'Kalshi'),
                           ('polymarket_us', 'Polymarket US')]:
        states = {lanes[lane] for lane, source in QUOTE_LANE_PROVIDERS.items() if source == provider}
        if provider not in ready and (collection == 'active' or states & {'paused', 'held'}):
            blockers.append(f'{name} source {", ".join(sorted(states))}.')
    return dict(enabled=enabled, legacy=legacy, schedules=schedules,
                expected_run=run['id'] if run else None, worker=worker, collection=collection,
                halted_at=halt['observed_at'].isoformat() if halt else None,
                worker_at=worker_at.isoformat() if worker_at else None, pressure=pressure,
                health=lanes, as_of=at.isoformat(), blockers=blockers,
                held_objects=objects.get('held'), collection_at=runtime['heartbeat_at'],
                can_enable=installed and not active and not schedules,
                can_proceed=can_proceed, history=versions,
                defaults=versions[0]['rules'] if versions else None,
                rules=versions[-1]['rules'] if versions else None,
                rule_id=versions[-1]['id'] if versions else None)


def _enable(db, rule_id):
    from .main_sampler import SURPLUS_RETRY
    from .native_trading_dashboard import ALTERNATE_ODDS_LIMIT

    version, rules = paper_configuration.latest(db)
    if rule_id != version:
        raise SelectionError('Paper rules changed. Refresh before enabling.')
    if _schedules(db):
        raise SelectionError('Stop earlier paper schedules before enabling Paper Trading.')
    run = str(uuid4())
    settings = dict(version='markets-2', paper_policy=main_first.POLICY, retry_policy=SURPLUS_RETRY,
                    calculation=main_risk.VERSION, observation_hours=24, cooldown_seconds=0,
                    execution_window_ms=5000, dispatch_target_ms=1000, result_window_ms=5000,
                    reference='sportsgameodds', venues=list(availability.VENUES),
                    discovery='positive_after_fees', net_win_usd='25',
                    alternate_odds_limit=ALTERNATE_ODDS_LIMIT, admission='markets_first',
                    rule_id=version, rules=rules, risk_usd=str(Fraction(rules['risk_cents'], 100)),
                    minimum_ev=str(Fraction(rules['minimum_ev_bps'], 10000)),
                    odds=[rules['min_odds'], rules['max_odds']], main_minutes=rules['main_minutes'],
                    alternate_minutes=rules['alternate_minutes'], stop_minutes=rules['stop_minutes'])
    created = db.execute("""INSERT INTO public.availability_run(id,settings,current_rule_id)
        VALUES (%s,%s,%s) RETURNING started_at""",
        (run, Jsonb(settings), None if version == '0' else version)).fetchone()
    market_delivery.start(db, run, created['started_at'])
    return run


def command(db, action, expected_run, rule_id=None):
    """Serialize against publications and rules. An old tab cannot stop a newer owner."""
    with db.transaction():
        db.execute('SELECT pg_advisory_xact_lock(%s)', (native_trading.PUBLICATION_LOCK,))
        prior = paper_configuration.current(db, lock=True)
        if (prior and prior['id']) != expected_run:
            raise SelectionError('Paper Trading changed. Refresh before trying again.')
        active = prior and prior['stopped_at'] is None
        if action == 'enable' and not active:
            run = _enable(db, rule_id)
        elif action == 'stop' and active and rule_id is None:
            run = prior['id']
            db.execute('UPDATE public.availability_run SET stopped_at=clock_timestamp() WHERE id=%s', (run,))
            db.execute("""UPDATE public.availability_observation SET disposition='stopped',
                persisted_at=clock_timestamp(),result=COALESCE(result,'{}') || jsonb_build_object('reason','owner_stop')
                WHERE run_id=%s AND disposition IN ('pending','checking')""", (run,))
            verified_paper.stop(db, run)
        else:
            raise SelectionError('Choose an available Paper Trading action.')
        db.execute("SELECT pg_notify('predict_availability','control')")
        return dict(run_id=run, running=action == 'enable')
