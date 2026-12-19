"""Read committed paper decisions, grades and their retained evidence links."""

from datetime import datetime, timedelta

from app.storage.store import stamp

from . import experiment, paper_depth, workspace

DECISION_GRACE = timedelta(seconds=30)
SCREENED_EXCLUSIONS = frozenset(('ev_below_minimum', 'insufficient_size', 'odds_outside_range'))


def decision_evaluation(row):
    """Interpret a recorded disposition using the evidence retained at commitment."""
    state, reason = row['state'], row['reason']
    payload = row.get('payload') or {}
    if state == 'trade':
        return 'trade' if payload.get('tickets') else 'unevaluated'
    if state != 'pass':
        return 'unevaluated'
    if reason == 'post_only_intent_recorded':
        return 'resting_intent'
    if reason in ('pregame_game_invalidated', 'game_already_has_recorded_bet'):
        return 'excluded'
    if reason == 'no_nonconflicting_dashboard_trade':
        return 'verified_pass' if (payload.get('board') or {}).get('usable', 0) > 0 else 'unevaluated'
    if reason != 'pregame_window_closed_without_trade':
        return 'unevaluated'
    evidence = payload.get('window_evidence') or {}
    assessment = evidence.get('assessment') or {}
    reasons = evidence.get('reasons') or {}
    assessed = evidence.get('checked_at')
    failure = (evidence.get('latest_read_failure') or {}).get('checked_at')
    try:
        observed_at = stamp(assessed)
        valid_clock = not failure or stamp(failure) < observed_at
    except (TypeError, ValueError, AttributeError, OverflowError):
        valid_clock = False
    if (valid_clock and assessment.get('state') == 'observed' and assessment.get('matched', 0) > 0
            and assessment.get('with_reference', 0) > 0 and assessment.get('main', 0) > 0
            and assessment.get('qualified') == 0 and SCREENED_EXCLUSIONS.intersection(reasons)):
        return 'verified_pass'
    return 'unevaluated'


def reference_math(reference):
    if not reference or not reference.get('prices'):
        return None
    return dict(book=reference.get('book'), selection_policy=reference.get('selection_policy'),
                prices=[dict(side=price.get('side'), price_american=price.get('price_american'))
                        for price in reference['prices']])


def _retained_trade_references(db, rows):
    tickets = [ticket for row in rows for ticket in row['tickets'] or []
               if not ticket.get('reference_math') and ticket.get('frozen_quote_id')
               and ticket.get('contract_id') and ticket.get('market_id')]
    if not tickets:
        return
    snapshots = db.execute('''SELECT id,offer_id,payload#>>'{row,market_id}' market_id,
        payload->'reference' reference FROM public.native_trading_snapshot WHERE id=ANY(%s)''',
        (list({ticket['frozen_quote_id'] for ticket in tickets}),)).fetchall()
    by_identity = {(value['id'], value['offer_id'], value['market_id']): value['reference'] for value in snapshots}
    for ticket in tickets:
        reference = by_identity.get((ticket['frozen_quote_id'], ticket['contract_id'], ticket['market_id']))
        if reference and reference.get('probability') == ticket.get('probability'):
            if witness := reference_math(reference):
                ticket['reference_math'] = witness


def read_first_decisions(db, identity, *, day=None):
    if day is not None:
        day = workspace.game_day(day)
    campaign = db.execute('SELECT payload FROM public.paper_campaign WHERE id=%s', (identity,)).fetchone()
    if campaign is None:
        raise workspace.UnknownSelection('Unknown scheduled experiment.')
    rows = db.execute('''SELECT d.*,d.payload->>'title' AS title,d.payload->>'league' AS league
        FROM public.paper_first_decision d
        WHERE d.campaign_id=%s AND d.target_at>=(COALESCE(%s::date,
            (statement_timestamp() AT TIME ZONE 'America/New_York')::date-1)::timestamp
            AT TIME ZONE 'America/New_York')-interval '10 minutes'
          AND (%s::date IS NULL OR d.target_at<(((%s::date+1)::timestamp
            AT TIME ZONE 'America/New_York')-interval '10 minutes'))
        ORDER BY d.target_at DESC,d.game_id LIMIT 513''', (identity, day, day, day)).fetchall()
    decisions = [
        dict({key: value.isoformat() if isinstance(value, datetime) else value for key, value in row.items()},
             evaluation=decision_evaluation(row),
             decision_deadline_at=(row['deadline_at'] if row['payload'].get('decision_policy') == paper_depth.LIVE_NET_POLICY
                                   else row['deadline_at'] + DECISION_GRACE).isoformat())
        for row in rows[:512]
    ]
    from .novig_paper_automation import results
    paper_executions = results(db, identity, [ticket['id'] for row in decisions
                                            for ticket in row['payload'].get('tickets', ())])
    from . import result_scope

    signed = result_scope.signed_decisions(db, identity) if decisions else set()
    for row in decisions:
        if row['state'] == 'trade' or (row['game_id'], row['schedule_id'], row['target_at']) in signed:
            row['result_collection'] = result_scope.describe(db, row)
        linked = {ticket['id']: paper_executions[ticket['id']] for ticket in row['payload'].get('tickets', ())
                  if ticket['id'] in paper_executions}
        if linked:
            row['paper_executions'] = linked
    return dict(campaign_id=identity, date=day, decisions=decisions, truncated=len(rows) > 512)


def read_paper_trades(db, identity=None, *, page=1, filters=None, oldest=False):
    """A ledger of committed T−10 paper trades, independent of replay results."""
    from . import paper_campaigns

    now = experiment.utc()
    configs = paper_campaigns.index(db)
    replaced = {item.get('supersedes') for item in configs}
    discovered = [item for item in configs if item.get('discoverable')
                  and item.get('depth_policy') in (paper_depth.NATIVE_CAMPAIGN_POLICY, paper_depth.LIVE_NET_POLICY)
                  and item.get('prospective_start_at')]
    today = now.astimezone(paper_campaigns.EASTERN).date().isoformat()
    choices = [dict(id=item['id'], name=item['name'], start_date=item['start_date'], end_date=item['end_date'],
                    fees_included=item.get('depth_policy') == paper_depth.LIVE_NET_POLICY,
                    active=item['id'] not in replaced and not paper_campaigns._retired(item, now)
                    and item['end_date'] >= today) for item in discovered]
    current = next((item for item in configs if item['id'] == identity and (item in discovered
                    or item.get('experiment_policy') == paper_campaigns.NOVIG_WEEK)), None) if identity else None
    if identity and current is None:
        raise workspace.UnknownSelection('Unknown scheduled experiment.')
    if current and current.get('parent_experiment_id'):
        campaign = dict(next(item for item in choices if item['id'] == current['parent_experiment_id']),
                        id=current['id'], name=current['name'], parent_experiment_id=current['parent_experiment_id'])
    else:
        campaign = (next(item for item in choices if item['id'] == identity) if current else
                    next((item for item in choices if item['active']), next(iter(choices), None)))
    if campaign is None:
        return dict(campaign=None, campaigns=choices, rows=[], has_next=False)
    config = current or next(item for item in discovered if item['id'] == campaign['id'])
    campaign = dict(campaign, configuration={key: config[key] for key in (
        'prospective_start_at', 'minimum_ev', 'target_profit_usd', 'portfolio_rule', 'scope', 'leagues',
        'sizing_mode', 'depth_policy', 'portfolios', 'start_date', 'end_date',
        'variant', 'activation_at', 'expires_at', 'venue_policy', 'parent_experiment_id',
    ) if key in config})
    filters = filters or {}
    search = filters.get('search', '')
    league = filters.get('league', '')
    venue = filters.get('venue', '')
    family = filters.get('family', '')
    trade = filters.get('trade', '')
    order = 'ASC' if oldest else 'DESC'
    size = 25
    rows = db.execute(f'''SELECT d.game_id,d.schedule_id,d.target_at,d.checkpoint_id,d.decided_at,d.board_read_at,
            d.payload->>'title' title,d.payload->>'league' league,d.payload->'tickets' tickets,
            d.payload->'fees_included' fees_included,
            w.pull_id,w.received_at,grade.payload AS result,outcome.recorded_at AS result_recorded_at
        FROM public.paper_first_decision d
        JOIN public.ev_experiment_game g ON g.id=d.game_id
        LEFT JOIN public.paper_first_decision_grade grade ON
          (grade.campaign_id,grade.game_id,grade.schedule_id,grade.target_at,COALESCE(grade.payload->>'result_head_id',grade.outcome_id))
          =(d.campaign_id,d.game_id,d.schedule_id,d.target_at,g.outcome_id)
        LEFT JOIN public.ev_experiment_record outcome ON outcome.id=grade.outcome_id
        LEFT JOIN public.ev_experiment_checkpoint_commit w ON w.checkpoint_id=d.checkpoint_id
          AND (w.game_id,w.schedule_id,w.target_at,w.commit_observed_at)
            =(d.game_id,d.schedule_id,d.target_at,d.source_commit_at)
        WHERE d.campaign_id=%s AND d.state='trade'
          AND (%s = '' OR strpos(lower(d.payload->>'title'),lower(%s))>0)
          AND (%s = '' OR lower(d.payload->>'league')=lower(%s))
          AND (%s OR EXISTS (SELECT 1 FROM jsonb_array_elements(d.payload->'tickets') ticket
               WHERE (%s = '' OR lower(ticket->>'venue')=lower(%s))
                 AND (%s = '' OR lower(ticket->>'family')=lower(%s))
                 AND (%s = '' OR ticket->>'id'=%s)))
        ORDER BY d.target_at {order},d.game_id,d.schedule_id LIMIT %s OFFSET %s''',
        (campaign['id'], search, search, league, league, not (venue or family or trade),
         venue, venue, family, family, trade, trade, size + 1, (page - 1) * size)).fetchall()
    if venue or family or trade:
        for row in rows:
            row['tickets'] = [ticket for ticket in row['tickets']
                              if (not venue or str(ticket.get('venue')).lower() == venue.lower())
                              and (not family or str(ticket.get('family')).lower() == family.lower())
                              and (not trade or ticket.get('id') == trade)]
    summary = db.execute('''SELECT count(*) AS trades,
          count(*) FILTER (WHERE result->>'state'='win') AS wins,
          count(*) FILTER (WHERE result->>'state'='loss') AS losses,
          count(result->>'pnl_usd') AS priced_grades,
          sum((result->>'pnl_usd')::numeric)::text AS pnl_usd,
          sum((result->>'expected_usd')::numeric)::text AS expected_usd
        FROM public.paper_first_decision d JOIN public.ev_experiment_game g ON g.id=d.game_id
        LEFT JOIN public.paper_first_decision_grade grade ON
          (grade.campaign_id,grade.game_id,grade.schedule_id,grade.target_at,COALESCE(grade.payload->>'result_head_id',grade.outcome_id))
          =(d.campaign_id,d.game_id,d.schedule_id,d.target_at,g.outcome_id)
        CROSS JOIN LATERAL jsonb_array_elements(d.payload->'tickets') AS ticket(value)
        CROSS JOIN LATERAL (SELECT grade.payload->'tickets'->(ticket.value->>'id') AS result) AS graded
        WHERE d.campaign_id=%s AND d.state='trade' ''', (campaign['id'],)).fetchone()
    _retained_trade_references(db, rows[:size])
    from .novig_paper_automation import results
    paper_executions = results(db, campaign['id'], [ticket['id'] for row in rows[:size] for ticket in row['tickets']])
    for row in rows[:size]:
        from . import result_scope

        row['result_collection'] = result_scope.describe(db, row)
        linked = {ticket['id']: paper_executions[ticket['id']] for ticket in row['tickets']
                  if ticket['id'] in paper_executions}
        if linked:
            row['paper_executions'] = linked
    return dict(campaign=campaign, campaigns=choices, summary=summary, has_next=len(rows) > size,
                rows=[{key: value.isoformat() if isinstance(value, datetime) else value
                       for key, value in row.items()} for row in rows[:size]])
