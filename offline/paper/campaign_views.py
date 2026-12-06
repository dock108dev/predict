"""Interpret retained dated campaign snapshots in offline research views."""

from collections import Counter
from datetime import datetime, time, timedelta
from fractions import Fraction as F

from app.research import mens_d1, paper_depth, paper_report_stats, paper_venue_coverage, workspace
from app.research.paper_campaigns import (
    DEFAULT_ODDS_EDGES, EASTERN, MODES, VARIANTS, VERSION, _reporting_window, _retirement_fields,
    _selection_rows, _selection_summary, _snapshot_reports, _target_day, _window_analysis, analysis_tickets, modes, replay_failure,
    select, sizing_comparison,
)
from app.storage.store import hashed, stamp
from . import result_queue


def _history(db, identity, game_date=None):
    history = {}
    for run in db.execute('''SELECT r.id,r.game_date,r.recorded_at,d.payload->>'campaign_snapshot' snapshot,
        COALESCE(d.payload->>'sizing_mode','kelly') mode FROM public.research_workspace_run r
        JOIN public.research_workspace_definition d ON r.definition_version=d.version
        WHERE d.payload->>'campaign_id'=%s AND (%s::date IS NULL OR r.game_date=%s)
        ORDER BY r.recorded_at DESC,r.id''', (identity, game_date, game_date)):
        history.setdefault(run['game_date'], []).append(run)
    return history

def _mode_runs(rows, primary_run, primary_mode):
    if not primary_run:
        return {}
    primary = next((row for row in rows if row['id'] == primary_run), None)
    if not primary or not primary['snapshot']:
        return {primary_mode: primary_run}
    return {row['mode']: row['id'] for row in rows if row['snapshot'] == primary['snapshot']}

def view(db, identity, variant=None, mode=None, *, game_date=None, include_comparison=True, history=False):
    if variant is not None and variant not in VARIANTS:
        raise workspace.SelectionError('Select Best venue or All qualifying venues.')
    if mode is not None and mode not in MODES:
        raise workspace.SelectionError('Select fixed profit or Kelly sizing.')
    row = db.execute('''SELECT c.*,r.cutoff_at,r.recorded_at retirement_recorded_at FROM public.paper_campaign c
        LEFT JOIN public.paper_campaign_retirement r ON r.campaign_id=c.id WHERE c.id=%s''', (identity,)).fetchone()
    if not row:
        raise workspace.UnknownSelection('Unknown scheduled experiment.')
    reporting = _reporting_window(identity)
    active_start = reporting.get('reporting_start_date') if game_date is None and not history else None
    config = dict(row['payload'], **_retirement_fields(row), **reporting)
    legacy_depth = config.get('depth_policy') in (paper_depth.VERSION, paper_depth.ALL_SPORTS_VERSION)
    native_depth = config.get('depth_policy') == paper_depth.NATIVE_CAMPAIGN_POLICY
    days, all_tickets, versions = [], [], []
    available_modes = modes(config)
    mode = mode if mode in available_modes else available_modes[0]
    variant = variant if variant in config['portfolios'] else config['portfolios'][0]
    now = result_queue.utc()
    today = now.astimezone(EASTERN).date()
    snapshots_by_day = _history(db, identity, game_date)
    day_rows = list(db.execute('''SELECT * FROM public.paper_campaign_day WHERE campaign_id=%s
        AND (%s::date IS NULL OR game_date=%s) AND (%s::date IS NULL OR game_date>=%s)
        ORDER BY game_date''', (identity, game_date, game_date, active_start, active_start)))
    run_ids = {day['game_date']: _mode_runs(snapshots_by_day.get(day['game_date'], []), day['run_id'], available_modes[0])
               for day in day_rows}
    compare = include_comparison and config.get('kelly_comparison')
    report_ids = {run for runs in run_ids.values() for key, run in runs.items() if key == mode or compare}
    latest_reports = _snapshot_reports(db, report_ids) if config['version'] != VERSION else {}
    followups = {}
    if legacy_depth:
        from app.storage import experiment_depth

        followups = experiment_depth.followups(db, paper_depth.receipt_ids(
            game for report in latest_reports.values() for game in report['games']))
    edges = config['bucket_edges']
    odds_edges = config.get('odds_bucket_edges', DEFAULT_ODDS_EDGES)
    portfolio_rule = config.get('portfolio_rule')
    comparison = Counter()
    selected_tickets, selected_days = [], 0
    depth_games = []
    begin = config.get('retained_replay_start_at') or config.get('prospective_start_at')
    first_day = _target_day(begin) if begin else None
    last_day = _target_day(row['cutoff_at'] - timedelta(microseconds=1)) if row['cutoff_at'] else None
    for day in day_rows:
        current_day = day['game_date']
        in_window = current_day <= today or game_date is not None
        runs = run_ids[current_day]
        run_id = runs.get(mode)
        if not include_comparison:
            runs = {mode: run_id} if run_id else {}
        snapshots = [dict(id=r['id'], recorded_at=r['recorded_at'].isoformat())
                     for r in snapshots_by_day.get(current_day, []) if r['mode'] == mode]
        replay_state = day['state']
        if first_day and current_day < first_day and not run_id:
            replay_state = 'before_first_decision'
        elif last_day and current_day > last_day and not run_id:
            replay_state = 'retired'
        elif day['lease_until'] and day['lease_until'] > now:
            replay_state = 'replaying'
        elif replay_state == 'scheduled' and current_day <= today:
            replay_state = 'replay_queued'
        entry = dict(date=str(current_day), run_id=run_id, run_ids=runs, state=day['state'],
                     replay_state=replay_state, error=replay_failure(day['last_error']),
                     next_check_at=max(day['next_check_at'], datetime.combine(current_day, time.min, EASTERN)).isoformat(),
                     checked_at=day['updated_at'].isoformat(), snapshots=snapshots,
                     retrospective=current_day <= row['created_at'].astimezone(EASTERN).date(),
                     capture_state='scheduled' if day['state'] == 'scheduled' else 'awaiting_evidence')
        if compare:
            entry['comparison'] = sizing_comparison({m: latest_reports[r] for m, r in runs.items()},
                                                    F(edges[0]), variant, portfolio_rule=portfolio_rule)
            if entry['comparison'] is not None:
                comparison.update(entry['comparison'])
        if run_id:
            state = result_queue.read(db, run_id, include_history=False)
            report = (state or {}).get('report')
            entry.update(result_state=(state or {}).get('state','collecting'),
                         result_pending=(state or {}).get('pending',True), result_error=bool((state or {}).get('error')))
            document = (dict(report=latest_reports[run_id]) if run_id in latest_reports else
                        workspace._run(db,run_id)['payload'])
            source = document['report']
            if legacy_depth:
                entry['depth_analysis'] = paper_depth.summarize(source['games'], version=config['depth_policy'])
                entry['depth_followup_analysis'] = paper_depth.followup_summary(
                    [followups[receipt] for receipt in paper_depth.receipt_ids(source['games']) if receipt in followups])
                if in_window:
                    depth_games.extend(source['games'])
            entry['captures'] = dict(Counter(g['status'] for g in source['games']))
            usable_games = [game for game in source['games'] if game['status'] in paper_report_stats.CAPTURED and
                            (not native_depth or paper_depth.usable_official_depth(game))]
            usable = len(usable_games)
            pending = sum(entry['captures'].get(s, 0) for s in ('pending', 'claimed'))
            if native_depth:
                entry['official_coverage'] = dict(tracked_games=len(source['games']), usable_games=usable,
                                                  zero_trade_games=sum(not game.get('tickets') for game in usable_games))
            if usable:
                complete = usable == len(source['games']) and all(
                    (game.get('coverage') or {}).get('incomplete') is False for game in source['games'])
                entry['capture_state'] = 'retained' if complete else 'partial'
                selections = select(source['portfolios']['all_venues']['tickets'], F(edges[0]), variant, portfolio_rule)
                selected = list(_selection_rows(selections, report, variant))
                entry['selection'] = _selection_summary(selected, odds_edges)
                if in_window:
                    selected_tickets.extend(selected)
                    selected_days += 1
            else:
                entry['capture_state'] = 'pending' if pending else 'missing'
            if not usable and not pending:
                entry['result_state'] = 'no_usable_capture'
            if report:
                entry['result_id'] = state['version']['id']
                if usable and (not pending or report['portfolios']['all_venues']['tickets']):
                    tickets = analysis_tickets(document, report)
                    if in_window:
                        all_tickets.extend(tickets)
                        versions.append(entry['result_id'])
                    entry['analysis'] = _window_analysis(tickets, edges, variant, inputs=entry['result_id'],
                                                         portfolio_rule=portfolio_rule)
                    if config['version'] != VERSION and not state['pending'] and not state['error']:
                        entry['result_state'] = paper_report_stats.portfolio_status(report, variant)
        days.append(entry)
    value = dict(id=identity,config=config,variant=variant,mode=mode,available_modes=available_modes,days=days,
                as_of=now.isoformat(),
                selection=_selection_summary(selected_tickets, odds_edges) if selected_days else None,
                weekly=_window_analysis(all_tickets, edges, variant, inputs=versions,
                                        portfolio_rule=portfolio_rule) if versions else None,
                comparison=dict(comparison) if comparison else None,
                reported_days=len(versions),provider_requests=0,orders_submitted=0)
    if legacy_depth:
        value['depth_analysis'] = paper_depth.summarize(depth_games, version=config['depth_policy'])
        value['depth_followup_analysis'] = paper_depth.followup_summary(list(followups.values()))
    return value

def daily(db, identity, game_date, variant=None):
    game_date = workspace.game_day(game_date)
    primary = view(db, identity, variant, game_date=game_date)
    if not primary['days']:
        raise workspace.UnknownSelection('This game date is outside the saved experiment.')
    days = {primary['mode']: primary['days'][0]}
    for mode in primary['available_modes'][1:]:
        comparison = view(db, identity, primary['variant'], mode, game_date=game_date)
        days[mode] = comparison['days'][0]
    return dict(id=identity, config=primary['config'], variant=primary['variant'], date=game_date,
                modes=days, provider_requests=0, orders_submitted=0)

def _ledger_capture(game, *, native_depth, legacy_depth, selected, now):
    status = game['status']
    if status in ('cancelled', 'canceled'):
        return 'cancelled', game['reason'] or status
    if status == 'superseded_by_reschedule':
        return 'excluded', game['reason'] or status
    if status in ('pending', 'claimed') or (status == 'no_task' and game['starts_at']
                                           and stamp(game['starts_at']) > now):
        return 'pending', game['reason'] or status
    if status == 'refused':
        return 'refused', game['reason'] or status
    if status not in paper_report_stats.CAPTURED:
        return 'missing', game['reason'] or status
    if native_depth and game['native_depth_status'] != 'official_depth_replayed':
        return 'missing', game['native_depth_status'] or 'official_depth_receipt_unavailable'
    if native_depth and not selected and not paper_depth.usable_official_depth(game):
        return 'partial', 'official_executable_depth_unavailable'
    if legacy_depth and not game['depth_receipt_id']:
        return 'missing', 'public_book_receipt_unavailable'
    if game['incomplete'] is True:
        return 'partial', game['coverage_reason'] or 'partial_capture'
    return ('traded' if selected else 'zero'), None

def _ledger_grade(ticket, publication):
    if publication is None:
        stake = F(ticket.get('cash_commitment_usd', ticket['stake_usd']))
        profit = ticket.get('expected_profit_exact_usd')
        publication = paper_report_stats._money(dict(grade=dict(state='pending')),
            stake=stake, expected_profit=F(profit) if profit is not None else stake * F(ticket['ev']),
            return_=None, pnl=None)
    return dict(publication, game_id=ticket['game_id'])

def trades(db, identity, variant=None, mode=None, *, export=False, history=False):
    """Read selected trades and their published grades across current dated runs."""
    campaign = db.execute('''SELECT c.payload,r.cutoff_at,r.recorded_at retirement_recorded_at FROM public.paper_campaign c
        LEFT JOIN public.paper_campaign_retirement r ON r.campaign_id=c.id WHERE c.id=%s''', (identity,)).fetchone()
    if not campaign:
        raise workspace.UnknownSelection('Unknown scheduled experiment.')
    config = campaign['payload']
    depth_policy = config.get('depth_policy')
    legacy_depth = depth_policy in (paper_depth.VERSION, paper_depth.ALL_SPORTS_VERSION)
    native_depth = depth_policy == paper_depth.NATIVE_CAMPAIGN_POLICY
    available_modes = modes(config)
    if mode is not None and mode not in available_modes:
        raise workspace.SelectionError('Choose a sizing mode saved for this experiment.')
    if variant is not None and variant not in config['portfolios']:
        raise workspace.SelectionError('Choose a portfolio saved for this experiment.')
    primary = available_modes[0]
    mode, variant = mode or primary, variant or config['portfolios'][0]
    active_start = _reporting_window(identity).get('reporting_start_date') if not export and not history else None
    days = db.execute('''SELECT game_date,run_id FROM public.paper_campaign_day
        WHERE campaign_id=%s AND run_id IS NOT NULL AND (%s::date IS NULL OR game_date>=%s)''',
        (identity, active_start, active_start)).fetchall()
    if mode == primary:
        run_ids = [day['run_id'] for day in days]
    else:
        history = _history(db, identity)
        run_ids = [run for day in days if (run := _mode_runs(history.get(day['game_date'], []),
                                                          day['run_id'], primary).get(mode))]

    rows, depth_games, candidates, decisions, native_games, captures = [], [], [], [], [], []
    now = result_queue.utc()
    official_shadow, shadow_exports = None, {}
    selected = db.execute('''SELECT r.id,r.game_date,published.id result_id,
        r.payload#>ARRAY['report','portfolios',%s,'tickets'] frozen,
        published.payload#>ARRAY['portfolios',%s,'tickets'] graded,
        CASE WHEN %s THEN r.payload#>'{report,official_shadow_replay}' END official_shadow,
        d.payload->>'official_shadow_attachment'='true' AS shadow_attachment,
        CASE WHEN %s THEN d.payload#>'{policy,native_depth_refs}' END native_depth_refs,
        CASE WHEN %s THEN (SELECT jsonb_agg(jsonb_build_object('game_id',ticket->'game_id','venue',ticket->'venue'))
            FROM jsonb_array_elements(r.payload#>'{report,portfolios,all_venues,tickets}') ticket) END native_admitted,
        (SELECT jsonb_object_agg(game->>'game_id',jsonb_build_object(
            'title',game->'title','league',game->'league','status',game->'status','depth_comparison',game->'depth_comparison',
            'depth_receipt_id',game->'depth_receipt_id','depth_candidates',game->'depth_candidates',
            'depth_metrics',game->'depth_metrics','decision_mode',game->'decision_mode','reason',game->'reason',
            'native_depth_status',game->'native_depth_status','native_source_gaps',game->'native_source_gaps',
            'official_depth_usable',game->'official_depth_usable','tickets',game->'tickets',
            'native_retention_audit',game->'native_retention_audit','starts_at',game->'starts_at',
            'target_at',game->'target_at','incomplete',game#>'{coverage,incomplete}',
            'coverage_reason',game#>'{coverage,reason}'))
         FROM jsonb_array_elements(r.payload#>'{report,games}') game) games
        FROM public.research_workspace_run r
        JOIN public.research_workspace_definition d ON d.version=r.definition_version
        LEFT JOIN public.paper_result_job j ON j.run_id=r.id
        LEFT JOIN public.paper_result_report published ON published.run_id=r.id AND published.id=j.current_result_id
        WHERE r.id=ANY(%s) ORDER BY r.game_date DESC,r.id''', (variant, variant, export, export, native_depth, run_ids))
    fallback_league = 'NCAAB' if config.get('scope', mens_d1.SCOPE) == mens_d1.SCOPE else None
    for day in selected:
        graded = {ticket['id']:ticket for ticket in day['graded'] or ()}
        games = day['games'] or {}
        if not export:
            selected_games = {ticket['game_id'] for ticket in day['frozen'] or ()}
            cutoff = config.get('prospective_start_at')
            for game_id, game in games.items():
                cohort = game['decision_mode']
                if not cohort and cutoff and game['target_at']:
                    cohort = 'retained_replay' if stamp(game['target_at']) < stamp(cutoff) else 'prospective'
                state, reason = _ledger_capture(game, native_depth=native_depth, legacy_depth=legacy_depth,
                                                selected=game_id in selected_games, now=now)
                capture = dict(game_id=game_id, title=game['title'], state=state, reason=reason,
                               cohort=cohort or 'unspecified', game_date=str(day['game_date']), run_id=day['id'])
                if native_depth and state == 'partial' and game_id not in selected_games and paper_depth.usable_official_depth(game):
                    capture['zero_trade_evidence'] = True
                captures.append(capture)
        if native_depth:
            native_games.extend(paper_venue_coverage.game_rows(
                (dict(game, game_id=game_id) for game_id, game in games.items()),
                day['native_admitted'] or (), day['frozen'] or ()))
        if export and day['shadow_attachment']:
            if depth_policy == paper_depth.NATIVE_CAMPAIGN_POLICY:
                available = {game_id: workspace.official_shadow_url(day['id'], game_id)
                             for game_id, ref in (day['native_depth_refs'] or {}).items() if ref['shadow_id']}
                if available:
                    shadow_exports[day['id']] = available
            else:
                shadow_exports[day['id']] = workspace.official_shadow_url(day['id'], '{game_id}')
        if shadow := day['official_shadow']:
            if official_shadow is None:
                official_shadow = dict(shadow, decisions=[])
            official_shadow['decisions'].extend(dict(decision, run_id=day['id']) for decision in shadow['decisions'])
        if legacy_depth:
            for game_id, game in sorted(games.items(), key=lambda pair: pair[1]['title'] or pair[0]):
                depth_games.append(game)
                context = dict(game_id=game_id, game_title=game['title'], game_date=str(day['game_date']),
                               run_id=day['id'], depth_receipt_id=game.get('depth_receipt_id'))
                if game.get('decision_mode'):
                    context['decision_mode'] = game['decision_mode']
                if game.get('depth_comparison'):
                    decisions.append(dict(context, **game['depth_comparison']))
                candidates.extend(dict(candidate, **context) for candidate in (game.get('depth_candidates') or []))
        for ticket in day['frozen'] or ():
            grade = graded.get(ticket['id'])
            result_id = day['result_id'] if grade else None
            publication = _ledger_grade(ticket, grade)
            game = games.get(ticket['game_id'], {})
            entry = {key:ticket.get(key) for key in ('id', 'game_id', 'family', 'period', 'side', 'label', 'line',
                'venue', 'posted_odds', 'ev', 'probability', 'screen_ev')}
            if 'depth' in ticket:
                entry['depth'] = ticket['depth']
            entry.update({key:publication.get(key) for key in ('stake_usd', 'stake_exact_usd',
                'expected_profit_usd', 'expected_profit_exact_usd', 'return_usd', 'return_exact_usd',
                'pnl_usd', 'pnl_exact_usd')})
            if game.get('decision_mode'):
                entry['decision_mode'] = game['decision_mode']
            rows.append(dict(entry, grade=dict(state=publication['grade']['state']),
                game_title=game.get('title') or ticket.get('title'), league=game.get('league') or fallback_league,
                game_date=str(day['game_date']), run_id=day['id'], result_id=result_id))
    value = dict(id=identity, mode=mode, variant=variant, trades=rows, summary=paper_report_stats._summary(rows),
                provider_requests=0, orders_submitted=0, **_retirement_fields(campaign))
    if not export:
        capture_cohorts = {(game['run_id'], game['game_id']): game['cohort'] for game in captures}
        by_cohort = {}
        for trade in rows:
            trade['capture_cohort'] = capture_cohorts.get((trade['run_id'], trade['game_id']), 'unspecified')
            by_cohort.setdefault(trade['capture_cohort'], []).append(trade)
        counts = Counter((game['cohort'], game['state']) for game in captures)
        value['cohorts'] = {cohort: dict(summary=paper_report_stats._summary(by_cohort.get(cohort, [])),
            capture_counts={state: total for (key, state), total in counts.items() if key == cohort})
            for cohort in sorted({game['cohort'] for game in captures} | by_cohort.keys())}
        value['capture_counts'] = dict(Counter(game['state'] for game in captures))
        value['capture_details'] = sorted((game for game in captures if game['state'] != 'traded'),
            key=lambda game: (game['game_date'], game['title'] or game['game_id']), reverse=True)
    if native_depth:
        value['venue_coverage'] = paper_venue_coverage.summarize(native_games)
    if legacy_depth:
        from app.storage import experiment_depth

        depth_ids = paper_depth.receipt_ids(depth_games)
        followups = experiment_depth.followups(db, depth_ids)
        value.update(depth_analysis=paper_depth.summarize(depth_games, version=config['depth_policy']), depth_candidates=candidates,
                     depth_decisions=decisions)
        value['depth_followup_analysis'] = paper_depth.followup_summary(list(followups.values()))
        if export:
            value['depth_receipts'] = experiment_depth.read_ids(db, depth_ids)
            value['depth_followups'] = followups
    if depth_policy:
        value.update({key: config[key] for key in ('prospective_start_at', 'retained_replay_start_at') if key in config})
        if export:
            if official_shadow:
                value['official_shadow_replay'] = official_shadow
            if shadow_exports:
                value['official_shadow_exports'] = shadow_exports
            value['evidence_sha256'] = hashed(value)
    return value
