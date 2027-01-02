"""Current owner intent and operational observations, independent of history filters."""

from fractions import Fraction
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.collection import runtime_status
from app.collection.runtime_work import QUOTE_LANE_PROVIDERS
from app.comparison import fee_mode, main_first, main_risk
from app.research.workspace import SelectionError
from . import availability, market_delivery, native_trading, paper_configuration, paper_health, verified_paper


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
    automatic = installed and run is None and not schedules
    if automatic:
        blockers.append('Automatic start pending. Check active collection, fee settings and storage.')
    if active and worker != 'fresh':
        blockers.append(f'Worker {worker}. New checks and fills are unconfirmed.')
    if pressure:
        blockers.append('Storage pressure blocks new checks.')
    pipeline = paper_health.read(db, run, at) if installed else None
    if enabled and pipeline and (pipeline['blocked'] or pipeline['admission_refused']):
        blockers.append('Evidence storage is blocking checks. Inspect Paper capacity in Support.')
    halt = None
    delayed = False
    if active and run['policy'] in ('markets-1', 'markets-2'):
        halt = db.execute('SELECT observed_at,reason FROM public.market_delivery_gap WHERE run_id=%s',
                          (run['id'],)).fetchone()
        if not halt:
            # Queue age is independent of admission and historical gaps.
            delayed = bool(db.execute("""SELECT 1 FROM public.market_delivery
                WHERE run_id=%s AND accepted_at <= %s - interval '30 seconds'
                UNION ALL SELECT 1 FROM public.market_delivery_timer
                WHERE run_id=%s AND due_at <= %s - interval '30 seconds' LIMIT 1""",
                (run['id'], at, run['id'], at)).fetchone())
        else:
            blockers.append('Offer delivery halted. New checks are blocked.')
            if halt['reason'] == 'delivery_capacity' and not market_delivery.recovery_room(db):
                blockers.append('Delivery needs more room. Check Paper capacity in Support.')
            elif _candidate(db, run):
                blockers.append('Automatic recovery pending. Only new offers will be checked.')
            elif market_delivery.retryable(db, run['id']):
                blockers.append('Automatic recovery is waiting for storage and ordered delivery. Check Paper capacity.')
            else:
                blockers.append('Inspect this period in Support. Verify the saved evidence before restarting.')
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
    delayed = delayed or bool(enabled and pipeline and pipeline['age_seconds'] >= 30)
    can_proceed = enabled and not delayed and not blockers and 'sportsgameodds' in ready and bool(ready.intersection(availability.VENUES))
    for provider, name in [('sportsgameodds', 'SportsGameOdds'), ('kalshi', 'Kalshi'),
                           ('polymarket_us', 'Polymarket US')]:
        states = {lanes[lane] for lane, source in QUOTE_LANE_PROVIDERS.items() if source == provider}
        if provider not in ready and (collection == 'active' or states & {'paused', 'held'}):
            blockers.append(f'{name} source {", ".join(sorted(states))}.')
    return dict(enabled=enabled, pipeline=pipeline, automatic=automatic, legacy=legacy, schedules=schedules,
                expected_run=run['id'] if run else None, worker=worker, collection=collection,
                delivery_delayed=delayed, halted_at=halt['observed_at'].isoformat() if halt else None,
                worker_at=worker_at.isoformat() if worker_at else None, pressure=pressure,
                health=lanes, as_of=at.isoformat(), blockers=blockers,
                held_objects=objects.get('held'), collection_at=runtime['heartbeat_at'],
                can_enable=installed and not active and not schedules,
                can_proceed=can_proceed, history=versions,
                defaults=versions[0]['rules'] if versions else None,
                rules=versions[-1]['rules'] if versions else None,
                rule_id=versions[-1]['id'] if versions else None)


def _new_period(db, *, expected_rule=None, continued_from=None, opt_out=False):
    from .main_sampler import SURPLUS_RETRY
    from .native_trading_dashboard import ALTERNATE_ODDS_LIMIT

    version, rules = paper_configuration.latest(db)
    if expected_rule is not None and expected_rule != version:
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
    if continued_from:
        settings['continued_from'] = continued_from
    if opt_out:
        # Record the first owner decision without ever opening capture.
        settings['disabled_before_start'] = True
        db.execute("""INSERT INTO public.availability_run(id,settings,current_rule_id,started_at,stopped_at)
            VALUES (%s,%s,%s,statement_timestamp(),statement_timestamp())""",
            (run, Jsonb(settings), None if version == '0' else version))
        return run
    created = db.execute("""INSERT INTO public.availability_run(id,settings,current_rule_id)
        VALUES (%s,%s,%s) RETURNING started_at""",
        (run, Jsonb(settings), None if version == '0' else version)).fetchone()
    market_delivery.start(db, run, created['started_at'], fresh_only=bool(continued_from))
    return run


def _quiet_boundary(db, rid):
    # Keep period reports and full exports manageable without splitting a
    # comparison, discarding a timer or ending an open coverage incident.
    # Under the publication fence ensure_running repeats this whole check.
    quiet = db.execute("""SELECT 1 FROM public.availability_run r
        WHERE r.id=%s AND r.started_at<=statement_timestamp()-interval '24 hours'
        AND EXISTS (SELECT FROM public.market_opportunity_revision WHERE run_id=r.id)
        AND NOT EXISTS (SELECT FROM public.market_delivery_gap WHERE run_id=r.id)
        AND NOT EXISTS (SELECT FROM public.availability_gap WHERE run_id=r.id AND ended_at IS NULL)
        AND NOT EXISTS (SELECT FROM public.market_opportunity_revision WHERE run_id=r.id AND closed_at IS NULL)
        AND NOT EXISTS (SELECT FROM public.verified_paper_attempt WHERE run_id=r.id AND status IN ('waiting','checking'))
        AND NOT EXISTS (SELECT FROM public.availability_observation o WHERE o.run_id=r.id
            AND (o.disposition IN ('pending','checking') OR (NOT o.cohort_complete AND NOT EXISTS (
                SELECT FROM public.availability_observation m JOIN public.verified_paper_attempt p ON p.observation_id=m.id
                WHERE m.run_id=o.run_id AND m.episode=o.episode AND NOT m.cohort_complete))))""", (rid,)).fetchone()
    return bool(quiet and market_delivery.drained(db, rid) and market_delivery.recovery_room(db))


def _candidate(db, run):
    if not run:
        return True
    if run['stopped_at'] or run['policy'] != 'markets-2' or run['pressure']:
        return False
    # A rolled-back consumer can seal the prefix without sending any
    # requests. Keep its original halt and require matching endpoints.
    gap = db.execute("""SELECT g.reason FROM public.market_delivery_gap g
        JOIN public.availability_run r ON r.id=g.run_id
        JOIN public.availability_gap a ON a.run_id=r.id AND a.venue='all' AND a.ended_at IS NULL
        WHERE g.run_id=%s AND (
            (g.reason='delivery_AttributeError' AND a.reason='delivery_halted'
             AND NOT (r.settings ? 'continued_from'))
            OR (g.reason IN ('delivery_capacity','decision_capacity','delivery_transient')
                AND a.reason IN (g.reason,'delivery_halted')
                AND g.context @> '{"rolled_back":true}'
                AND (g.context->>'stage'='budget' OR g.reason='delivery_transient')
                AND ((g.context->>'operation'='consumer' AND a.reason='delivery_halted')
                  OR (g.context->>'operation'='capture' AND a.reason=g.reason AND (NOT EXISTS (
                    SELECT 1 FROM public.availability_gap h WHERE h.run_id=r.id AND h.reason='delivery_halted'
                        AND h.ended_at IS NULL) OR EXISTS (
                    SELECT 1 FROM public.availability_gap h WHERE h.run_id=r.id AND h.reason='delivery_retry_budget'
                        AND h.ended_at IS NULL))))))
          AND NOT EXISTS (SELECT 1 FROM public.availability_gap h WHERE h.run_id=r.id
              AND h.reason='delivery_recovery_failed' AND h.ended_at IS NULL)
          AND NOT EXISTS (SELECT 1 FROM public.availability_observation o
              WHERE o.run_id=r.id AND o.disposition IN ('pending','checking'))
          AND NOT EXISTS (SELECT 1 FROM public.verified_paper_attempt p
              WHERE p.run_id=r.id AND p.status IN ('waiting','checking'))""", (run['id'],)).fetchone()
    if not gap:
        return paper_health.installed(db) and _quiet_boundary(db, run['id'])
    if gap['reason'] != 'delivery_AttributeError':
        return market_delivery.drained(db, run['id']) and market_delivery.recovery_room(db)
    return True


def ensure_running(db):
    """Default on at first installation. A stopped owner is a durable opt-out."""
    if not paper_configuration.installed(db) or not _candidate(db, paper_configuration.current(db)):
        return
    with db.transaction():
        if not db.execute('SELECT pg_try_advisory_xact_lock(%s) AS ok',
                          (native_trading.PUBLICATION_LOCK,)).fetchone()['ok']:
            return
        prior = paper_configuration.current(db, lock=True)
        if not _candidate(db, prior) or _schedules(db):
            return
        db.execute('SELECT pg_advisory_xact_lock_shared(%s)', (runtime_status.AUTHORITY_LOCK,))
        if _collection(runtime_status.read_runtime(db)) != 'active' or not fee_mode.read(db)['enabled']:
            return
        # End and replace atomically. Preserve all old cursors, gaps, checks
        # and purchases. Failure to reserve space rolls back the entire change.
        previous = prior['id'] if prior else None
        if previous:
            db.execute('UPDATE public.availability_run SET stopped_at=clock_timestamp() WHERE id=%s', (previous,))
        run = _new_period(db, continued_from=previous)
        db.execute("SELECT pg_notify('predict_availability','control')")
        return run


def command(db, action, expected_run, rule_id=None):
    """Serialize against publications and rules. An old tab cannot stop a newer owner."""
    with db.transaction():
        db.execute('SELECT pg_advisory_xact_lock(%s)', (native_trading.PUBLICATION_LOCK,))
        prior = paper_configuration.current(db, lock=True)
        if (prior and prior['id']) != expected_run:
            raise SelectionError('Paper Trading changed. Refresh before trying again.')
        active = prior and prior['stopped_at'] is None
        if action == 'enable' and not active and rule_id is not None:
            run = _new_period(db, expected_rule=rule_id)
        elif action == 'stop' and prior is None and rule_id is None:
            run = _new_period(db, opt_out=True)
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
