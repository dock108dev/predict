"""Dated historical campaign scheduling for explicitly offline research."""

from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
from fractions import Fraction as F

from app.collection.odds_http import BudgetStop
from app.research import mens_d1, paper, paper_campaigns, paper_depth, records, workspace
from app.research.paper_campaigns import (
    ALL_SPORTS, ALL_SPORTS_VERSION, EASTERN, REPLAY_FAILED, VERSION,
    _reporting_window, _target_day, discovery, insert_registration, modes, registration, replay_failure,
)
from app.storage.store import hashed, stamp
from . import reports, result_queue as queue, workspace_runs


def create(db, body, *, discoverable=True):
    with db.transaction():
        records._writer_lock(db)
        identity, config, exists = registration(db, body, discoverable=discoverable)
        if exists:
            return dict(id=identity, **config)
        now = db.execute('SELECT clock_timestamp() now').fetchone()['now']
        if config.get('prospective_start_at') and stamp(config['prospective_start_at']) <= now:
            raise workspace.SelectionError('The first eligible T−10 decision cutoff must be in the future.')
        if retained := config.get('retained_replay_start_at'):
            official = config.get('depth_policy') == paper_depth.NATIVE_CAMPAIGN_POLICY
            if stamp(retained) >= now or not _retained_anchor(db, retained, config['leagues'], official=official):
                reason = ('Choose a past T−10 cutoff with a timely committed checkpoint and usable official depth beyond Novig.'
                          if official else 'Choose a past T−10 cutoff with a timely frozen checkpoint and retained native book.')
                raise workspace.SelectionError(reason)
        insert_registration(db, identity, config)
        day, end = date.fromisoformat(config['start_date']), date.fromisoformat(config['end_date'])
        now = queue.utc()
        while day <= end:
            db.execute('''INSERT INTO public.paper_campaign_day(campaign_id,game_date,next_check_at)
                VALUES (%s,%s,%s) ON CONFLICT DO NOTHING''', (identity, day, _initial_check(day, now)))
            day += timedelta(days=1)
    return dict(id=identity, **config)




def _initial_check(day, now):
    return max(now, datetime.combine(day, time.min, EASTERN))

def _retained_anchor(db, target_at, leagues, *, official=False):
    checkpoint = '''FROM public.ev_experiment_depth d
        JOIN public.ev_experiment_game g ON g.id=d.game_id AND g.schedule_id=d.schedule_id
        JOIN public.ev_experiment_task t ON t.game_id=g.id AND t.schedule_id=g.schedule_id
          AND t.target_at=d.target_at AND t.checkpoint='late'
        JOIN public.ev_experiment_record r ON r.id=t.result_id AND r.id=g.late_id
        WHERE d.target_at=%s AND d.kind='decision' AND d.known_at<=t.target_at
          AND g.event->>'league'=ANY(%s) AND g.early_id IS NOT NULL AND g.state<>'cancelled'
          AND t.state='captured' AND r.kind='checkpoint' AND r.checkpoint='late'
          AND r.recorded_at BETWEEN t.target_at AND t.deadline_at'''
    target = stamp(target_at)
    if not official:
        return db.execute('SELECT 1 ' + checkpoint + '''
            AND EXISTS (SELECT 1 FROM jsonb_each(d.payload->'observations') ob
                WHERE ob.value->'complete'='true'::jsonb AND ob.value->>'reason' IS NULL)
            LIMIT 1''', (target, leagues)).fetchone() is not None

    from app.storage import experiment_depth

    rows = db.execute('''WITH frozen AS (
        SELECT d.id original_id,g.id game_id,g.schedule_id,t.target_at,t.deadline_at,
            r.id checkpoint_id,r.recorded_at checkpoint_recorded_at
        ''' + checkpoint + ''')
        SELECT s.id,s.known_at FROM frozen f
        JOIN public.ev_experiment_depth_shadow s USING (original_id,game_id,schedule_id,target_at,checkpoint_id)
        JOIN public.ev_experiment_checkpoint_commit w
          USING (checkpoint_id,game_id,schedule_id,target_at,deadline_at,checkpoint_recorded_at)
        WHERE s.reason IS NULL AND s.known_at<=f.target_at AND w.commit_observed_at<=f.deadline_at
        ORDER BY s.id''', (target, leagues))
    for row in rows:
        identity, known = row['id'], row['known_at']
        shadow = experiment_depth.read_shadow_ids(db, [identity])[identity]
        for candidate in shadow['official_shadow']['candidates'].values():
            book = candidate['book']
            levels = book.get('levels')
            if (book['venue'] not in ('kalshi', 'polymarket_us', 'prophetx')
                    or candidate.get('reason') is not None or book.get('reason') is not None
                    or candidate['game_link'].get('status') != 'matched'
                    or not isinstance(candidate.get('reference'), dict)
                    or not levels or levels[0].get('price') is None
                    or not book.get('received_at') or stamp(book['received_at']) > known
                    or not book.get('valid_until') or stamp(book['valid_until']) <= target):
                continue
            if (book.get('receipt_refs')
                    or any(shadow['identity_receipts'].get(ref, {}).get('source') == 'synchronized_native_book'
                           for ref in book.get('identity_receipt_refs', ()))
                    or candidate.get('book_committed_at') and stamp(candidate['book_committed_at']) <= known):
                return True
    return False

def _definition(parent, job, population, recovery, fingerprint, mode, *, depth_receipts=None, native_depth_refs=None):
    config = job['config']
    values = {key: config[key] for key in workspace.ASSUMPTIONS if key in config}
    proposed = workspace_runs._changed_definition(parent, values)
    if config['scope'] == ALL_SPORTS:
        policy = dict(proposed['policy'], **recovery, league=ALL_SPORTS, leagues=config['leagues'],
                      scope=ALL_SPORTS, scope_version=ALL_SPORTS_VERSION, defer_results=True)
        definition = dict(proposed, policy=policy, designation='scheduled_paper_campaign',
                          registration='Replays the retained provider-tracked schedule across the selected leagues.')
        definition.pop('recorded_at', None)
        subject = 'all-sport'
    else:
        definition = mens_d1.definition(proposed, population, 'scheduled_paper_campaign', recovery=recovery)
        subject = 'men’s D1'
    definition.update(id=job['campaign_id'], title=config['name'], campaign_id=job['campaign_id'],
                      supersedes=parent['version'], template_version=parent['version'])
    threshold = F(config['minimum_ev']) * 100
    if mode == 'kelly':
        sizing = f"using {F(config['kelly_multiplier'])*100}% of full Kelly"
    else:
        sizing = f"targeting {paper.money(F(config['target_profit_usd']))} USD net win profit"
    definition['question'] = f'Which {subject} T−10 paper opportunities qualify at {threshold}% minimum EV {sizing}?'
    policy = definition['policy']
    policy.update({key: config[key] for key in ('prospective_start_at', 'retained_replay_start_at') if key in config})
    if job.get('decision_from_at'):
        policy['decision_from_at'] = job['decision_from_at']
    if job.get('decision_before'):
        policy['decision_before'] = job['decision_before']
    if config['version'] == VERSION:
        fields = [definition['version'], job['campaign_id']]
        if job.get('decision_before'):
            fields.append(policy['decision_before'])
        definition['version'] = hashed(fields)
        return definition
    policy.update(sizing_mode=mode, portfolios=config['portfolios'])
    policy.update({key: config[key] for key in ('minimum_stake_usd', 'portfolio_rule', 'market_scope',
                                               'alternate_odds_below') if key in config})
    if config.get('portfolio_rule') == paper.MAIN_FIRST_ONE_PER_GAME:
        policy['duplicates'] = 'One trade per game; retain the best qualifying venue for the ranked bet.'
    if config.get('depth_policy'):
        definition['official_shadow_attachment'] = True
        policy.update(depth_policy=config['depth_policy'], depth_receipts=depth_receipts or {},
                      execution='paper_only; full target within the frozen limit using public displayed capacity')
        if config['depth_policy'] == paper_depth.NATIVE_CAMPAIGN_POLICY:
            policy.update(native_depth_refs=native_depth_refs or {},
                          duplicates='At most one moneyline or spread and one total per game, selected main first and then by net EV.')
        if config['depth_policy'] == paper_depth.ALL_SPORTS_VERSION:
            policy['depth_execution_version'] = paper_depth.FIXED_PROFIT_VERSION
    if mode == 'fixed_profit':
        for key in ('reference_bankroll_usd', 'kelly_multiplier', 'sizing_scale_usd'):
            policy.pop(key, None)
        policy.update(target_profit_usd=config['target_profit_usd'], sizing_rule=config['sizing_rule'],
                      baseline=None)
    else:
        policy['sizing_rule'] = config['kelly_rule']
    definition.update(sizing_mode=mode, campaign_snapshot=fingerprint,
                      kelly_comparison=config.get('kelly_comparison', False))
    definition['version'] = hashed([definition['version'], job['campaign_id'], fingerprint, policy])
    return definition

def _daily_tasks(db, day, now, leagues, *, begin=None, end=None):
    return list(db.execute('''SELECT g.id,g.schedule_id,g.late_id,t.state,t.last_reason,t.target_at,
        (t.state IN ('pending','claimed') AND t.deadline_at<%s) AS window_closed
        FROM public.ev_experiment_game g JOIN public.ev_experiment_task t ON t.game_id=g.id
        WHERE t.checkpoint='late' AND g.event->>'league'=ANY(%s)
        AND (%s::timestamptz IS NULL OR t.target_at>=%s)
        AND (%s::timestamptz IS NULL OR t.target_at<%s)
        AND ((g.event->>'starts_at')::timestamptz AT TIME ZONE 'America/New_York')::date=%s''',
        (now, leagues, begin, begin, end, end, day)))

def tick(db):
    """Publish one due dated snapshot; no network and no rewritten historical runs."""
    now = queue.utc()
    if queue._late_capture_due(db, now):
        return
    today = now.astimezone(EASTERN).date()
    lease_until = now + timedelta(minutes=15)
    with db.transaction():
        active_ids = [campaign['id'] for campaign in discovery(db)['campaigns']]
        if not active_ids:
            return
        job = db.execute('''SELECT d.*,c.payload config,retirement.cutoff_at FROM public.paper_campaign_day d
            JOIN public.paper_campaign c ON c.id=d.campaign_id
            LEFT JOIN public.paper_campaign_retirement retirement ON retirement.campaign_id=c.id
            WHERE next_check_at<=%s AND (lease_until IS NULL OR lease_until<=%s) AND game_date<=%s
              AND d.campaign_id=ANY(%s)
              AND (d.campaign_id<>%s OR d.game_date>=%s::date)
              AND (retirement.cutoff_at IS NULL OR
                  d.game_date <= (((retirement.cutoff_at + interval '10 minutes' - interval '1 microsecond')
                    AT TIME ZONE 'America/New_York')::date))
              AND (c.payload->>'prospective_start_at' IS NULL OR
                  d.game_date >= ((((COALESCE(c.payload->>'retained_replay_start_at',
                    c.payload->>'prospective_start_at'))::timestamptz + interval '10 minutes')
                    AT TIME ZONE 'America/New_York')::date))
            ORDER BY (game_date >= %s) DESC,next_check_at,game_date
            FOR UPDATE OF d SKIP LOCKED LIMIT 1''',
            (now, now, today, active_ids, paper_campaigns.WIN_25_OFFICIAL_CAMPAIGN,
             paper_campaigns.WIN_25_REPORTING_START, today-timedelta(days=2))).fetchone()
        if job is None:
            return
        key = job['campaign_id'], job['game_date']
        db.execute('UPDATE public.paper_campaign_day SET lease_until=%s WHERE campaign_id=%s AND game_date=%s',
                   (lease_until, *key))
    window = _reporting_window(key[0])
    if str(key[1]) == window.get('reporting_start_date'):
        job['decision_from_at'] = window['active_retained_replay_start_at']
    state, error, run_id, fingerprint = 'waiting_for_evidence', None, job['run_id'], job['fingerprint']
    replays = []
    shadow_refs, attached_runs = None, []
    try:
        with db.transaction():
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            day = str(job['game_date'])
            prospective = job['config'].get('prospective_start_at')
            retained = job['config'].get('retained_replay_start_at')
            begin = job.get('decision_from_at') or retained or prospective
            cutoff = job['cutoff_at']
            end = cutoff if cutoff and job['game_date'] == _target_day(cutoff - timedelta(microseconds=1)) else None
            job['decision_before'] = end.astimezone(timezone.utc).isoformat() if end else None
            all_sports = job['config']['scope'] == ALL_SPORTS
            depth_policy = job['config'].get('depth_policy')
            native_depth = depth_policy == paper_depth.NATIVE_CAMPAIGN_POLICY
            if all_sports:
                tasks = _daily_tasks(db, day, now, job['config']['leagues'], begin=begin, end=end)
                d1_population = mens_d1.daily_population(db, day) if tasks and not native_depth else None
                population = None
            else:
                population = d1_population = mens_d1.daily_population(db, day)
                tasks = _daily_tasks(db, day, now, ['NCAAB'], begin=begin, end=end) if population is not None else []
            if tasks or population is not None or (all_sports and run_id):
                recovery = mens_d1.daily_recovery(db, day, d1_population) if d1_population is not None else {}
                if (begin or end) and recovery.get('recovered_checkpoints'):
                    eligible_ids = {task['id'] for task in tasks
                                    if not retained or task['target_at'] >= stamp(prospective)}
                    recovery = dict(recovery, recovered_checkpoints={
                        identity: evidence for identity, evidence in recovery['recovered_checkpoints'].items()
                        if identity in eligible_ids})
                inputs = [population['revision'] if population is not None else None,
                    sorted(({k: v for k, v in task.items() if k != 'target_at'} for task in tasks),
                           key=lambda task: task['id']), recovery,
                    # A pending task can expire without a write.
                    today > job['game_date']]
                if begin or end:
                    inputs.append(dict(prospective_start_at=prospective, decision_before=job['decision_before']))
                if retained:
                    inputs.append(retained)
                if job.get('decision_from_at'):
                    inputs.append(job['decision_from_at'])
                depth_receipts, native_depth_refs = None, None
                if depth_policy:
                    from app.storage import experiment_depth

                    depth_receipts = experiment_depth.input_ids(db, (
                        (task['id'], task['schedule_id'], task['target_at']) for task in tasks if task['late_id']))
                    inputs.append(depth_receipts)
                    if native_depth:
                        native_depth_refs = paper_depth.shadow_inputs(db, tasks, depth_receipts)
                        inputs.append(native_depth_refs)
                    else:
                        try:
                            with db.transaction():
                                shadow_refs = paper_depth.shadow_inputs(db, tasks, depth_receipts)
                        except Exception as exc:
                            from app.diagnostics import failure
                            failure(__name__, 'paper_campaign_shadow_lookup_failed', exc)
                        if shadow_refs:
                            inputs.append(shadow_refs)
                    if depth_policy == paper_depth.ALL_SPORTS_VERSION:
                        inputs.append(paper_depth.FIXED_PROFIT_VERSION)
                fingerprint = hashed(inputs)
                if fingerprint != job['fingerprint'] or not run_id:
                    parent = workspace._definition(db, workspace.PILOT_VERSION)
                    definitions = [_definition(parent, job, population, recovery, fingerprint, mode,
                                               depth_receipts=depth_receipts, native_depth_refs=native_depth_refs)
                                   for mode in modes(job['config'])]
                    calculated = reports.scoped_reports(db, day, [definition['policy'] for definition in definitions],
                                                  population=deepcopy(population), as_of=now.isoformat(), evidence=True)
                    replays = list(zip(definitions, calculated, strict=True))
                state = 'published'
        with db.transaction():
            if replays:
                records._writer_lock(db)
            owned = db.execute('''SELECT 1 FROM public.paper_campaign_day WHERE campaign_id=%s
                AND game_date=%s AND lease_until=%s AND lease_until>%s FOR UPDATE''',
                (*key, lease_until, queue.utc())).fetchone()
            if not owned:
                return None
            current_cutoff = db.execute('''SELECT cutoff_at FROM public.paper_campaign_retirement
                WHERE campaign_id=%s''', (key[0],)).fetchone()
            if replays and (current_cutoff or {}).get('cutoff_at') != job['cutoff_at']:
                state, fingerprint = 'deferred_for_campaign_cutoff', job['fingerprint']
            elif replays and queue._late_capture_due(db, queue.utc()):
                state, fingerprint = 'deferred_for_capture', job['fingerprint']
            elif replays:
                run_ids = [workspace_runs._publish(db, day, parent, definition, report, details=False)
                           for definition, report in replays]
                run_id = run_ids[0]
                attached_runs = run_ids
            elif state == 'published' and run_id:
                attached_runs = [run_id]
            _finish(db, job, lease_until, state, run_id, fingerprint, error)
    except Exception as exc:
        from app.diagnostics import failure
        failure(__name__, 'paper_campaign_day_failed', exc)
        reason = REPLAY_FAILED
        if isinstance(exc, workspace.ReplayAdmissionError):
            reason = replay_failure(exc.code)
        elif isinstance(exc, BudgetStop) and str(exc) == 'current_observation_disk_free_floor':
            reason = 'replay_disk_free_floor'
        _finish(db, job, lease_until, 'failed', job['run_id'], job['fingerprint'], reason)
        return None
    # An optional attachment has its own transaction and capacity admission.
    # The campaign's original report and day pointer are already committed.
    if shadow_refs:
        for identity in attached_runs:
            try:
                with db.transaction():
                    if queue._late_capture_due(db, queue.utc()) or not db.execute(
                        'SELECT pg_try_advisory_xact_lock(%s) acquired', (records.LOCK,)
                    ).fetchone()['acquired']:
                        break
                    paper_depth.save_shadows(db, identity, shadow_refs)
            except Exception as exc:
                from app.diagnostics import failure
                failure(__name__, 'paper_campaign_shadow_attachment_failed', exc)
    return run_id

def _finish(db, job, lease_until, state, run_id, fingerprint, error):
    now = queue.utc()
    # Continue checking older days for newly retained original evidence, at a lower cadence.
    recent = job['game_date'] >= now.astimezone(EASTERN).date() - timedelta(days=2)
    interval = timedelta(minutes=15) if recent or state in ('failed', 'deferred_for_capture') else timedelta(days=1)
    if state == 'deferred_for_campaign_cutoff':
        interval = timedelta(0)
    db.execute('''UPDATE public.paper_campaign_day SET lease_until=NULL,next_check_at=%s,
        state=%s,last_error=%s,run_id=%s,fingerprint=%s,updated_at=%s
        WHERE campaign_id=%s AND game_date=%s AND lease_until=%s''',
        (now+interval, state, error, run_id, fingerprint, now, job['campaign_id'], job['game_date'], lease_until))
