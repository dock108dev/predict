"""Grade tickets already committed by the live dispatcher. Never select prices."""

from fractions import Fraction

from psycopg.types.json import Jsonb

from app.comparison.experiment_depth_execution import NATIVE_FIXED_PROFIT_VERSION
from app.diagnostics import failure
from app.storage.store import encoded

from . import experiment, paper, paper_board, paper_scoring, records, result_scope


def grading_progress(db):
    """Find the newest retained final awaiting grading, including board-only games."""
    row = db.execute('''SELECT count(*) FILTER (WHERE
            COALESCE(grade.payload->>'result_head_id',grade.outcome_id) IS DISTINCT FROM g.outcome_id)
            AS pending_finals,max(outcome.recorded_at) AS final_at
        FROM public.paper_first_decision d
        JOIN public.ev_experiment_game g ON g.id=d.game_id
        JOIN public.ev_experiment_record outcome ON outcome.id=g.outcome_id
        LEFT JOIN public.ev_experiment_record root ON root.id=outcome.payload#>>'{value,$ev_checkpoint_ref}'
        LEFT JOIN public.ev_experiment_record data ON data.id=COALESCE(
            root.payload#>>'{value,data,$ev_checkpoint_ref}',outcome.payload#>>'{value,data,$ev_checkpoint_ref}')
        LEFT JOIN public.paper_first_decision_grade grade ON
            (grade.campaign_id,grade.game_id,grade.schedule_id,grade.target_at)
            =(d.campaign_id,d.game_id,d.schedule_id,d.target_at)
        WHERE d.state='trade'
          AND COALESCE(data.payload#>'{value,final}',root.payload#>'{value,data,final}',
                      outcome.payload#>'{value,data,final}')='true'::jsonb''').fetchone()
    return dict(pending_finals=row['pending_finals'],
                last_final_available_at=row['final_at'].isoformat() if row['final_at'] else None)


def _grade(ticket, known, result):
    if result['state'] != 'final':
        return dict(state=result['state'], reason=result['reason'])
    if (ticket.get('execution_rule') not in (NATIVE_FIXED_PROFIT_VERSION, paper_board.EXECUTION_RULE,
                                            paper_board.NET_EXECUTION_RULE) or not ticket.get('side')):
        return dict(state='unresolved', reason='saved_scoring_terms_unavailable')
    identity = dict(family=ticket['family'], outcome=ticket['side'], line=ticket['line'],
                    period=ticket.get('period', 'full_game'))
    winner, reason, _ = paper_scoring.score_selection(identity, known['league'], result)
    if reason:
        return dict(state='unresolved', reason=reason)
    state = 'win' if ticket['side'] == winner else 'loss'
    if state not in ticket.get('returns', {}):
        return dict(state=state, reason='saved_cashflow_unavailable')
    cost = Fraction(ticket['cash_commitment_usd'])
    return dict(state=state, pnl_usd=paper.money(Fraction(ticket['returns'][state]) - cost),
                expected_usd=paper.money(cost * Fraction(ticket['ev'])))


def _result(row, saved):
    schedule, outcome = saved[row['schedule_id']], saved[row['outcome_id']]
    known = experiment._value(schedule, saved)['event']
    value = experiment._value(outcome, saved)
    data = dict(value['data'], schedule_id=value['schedule_id'])
    roles, names = paper_scoring.native_game(known, None)
    # Data can register its own schedule record after a board-only decision.
    # For board tickets the result must still match the frozen source ID,
    # league, kickoff and roles. Historical capture tickets use their schedule ID.
    occurrence = {} if row['board_read_at'] is not None else row
    evidence = paper_scoring.sgo_evidence(occurrence, known, roles, outcome['id'], data,
                                          outcome['recorded_at'].isoformat())
    if (not evidence or (schedule['kind'], outcome['kind']) != ('schedule', 'outcome')
            or (schedule['game_id'], outcome['game_id']) != (row['game_id'], row['game_id'])):
        result = dict(state='unresolved', reason='saved_result_does_not_match_live_game')
    else:
        if known['league'] == 'NHL' and evidence['state'] == 'final':
            scoring = paper_scoring.nhl_result_scoring(known, evidence, data, paper_scoring.original_events)
            if scoring:
                evidence['nhl_scoring'] = scoring
        result = paper_scoring.game_result(roles, names, [evidence])
    return dict(tickets={ticket['id']: _grade(ticket, known, result) for ticket in row['tickets']},
                score={role: result.get(role + '_score') for role in ('away', 'home')})


def publish(db, *, limit=8):
    rows = db.execute('''SELECT d.campaign_id,d.game_id,d.schedule_id,d.target_at,d.board_read_at,
            d.payload->'tickets' AS tickets,g.outcome_id
        FROM public.paper_first_decision d JOIN public.ev_experiment_game g ON g.id=d.game_id
        LEFT JOIN public.paper_first_decision_grade grade ON
          (grade.campaign_id,grade.game_id,grade.schedule_id,grade.target_at)
          =(d.campaign_id,d.game_id,d.schedule_id,d.target_at)
        WHERE d.state='trade' AND g.outcome_id IS NOT NULL
          AND COALESCE(grade.payload->>'result_head_id',grade.outcome_id) IS DISTINCT FROM g.outcome_id
        ORDER BY d.target_at DESC,d.game_id,d.campaign_id LIMIT %s''', (limit,)).fetchall()
    if not rows:
        return 0
    changed = 0
    for row in rows:
        head_id = row['outcome_id']
        try:
            frozen = experiment._closure(db, [row['schedule_id']])
            event = experiment._value(frozen[row['schedule_id']], frozen)['event']
            row['outcome_id'] = result_scope.retained_outcome(db, event, head_id) or head_id
            evidence = experiment._closure(db, [row['schedule_id'], row['outcome_id']])
            payload = _result(row, evidence)
        except (ArithmeticError, KeyError, TypeError, ValueError) as error:
            failure(__name__, 'live_paper_result_evidence', error)
            payload = dict(tickets={ticket['id']: dict(state='unresolved', reason='saved_result_evidence_invalid')
                                    for ticket in row['tickets']})
        payload['result_head_id'] = head_id
        with db.transaction():
            if not db.execute('SELECT pg_try_advisory_xact_lock(%s) AS held', (records.LOCK,)).fetchone()['held']:
                break
            admission = experiment._storage_runway if row['board_read_at'] else experiment._admit
            admission(db, len(encoded(payload)))
            changed += db.execute('''INSERT INTO public.paper_first_decision_grade AS grade
                (campaign_id,game_id,schedule_id,target_at,outcome_id,payload)
                SELECT %(campaign_id)s,id,%(schedule_id)s,%(target_at)s,%(outcome_id)s,%(payload)s
                FROM public.ev_experiment_game WHERE id=%(game_id)s AND outcome_id=%(head_id)s
                ON CONFLICT (campaign_id,game_id,schedule_id,target_at) DO UPDATE
                    SET outcome_id=excluded.outcome_id,payload=excluded.payload
                WHERE COALESCE(grade.payload->>'result_head_id',grade.outcome_id)
                    IS DISTINCT FROM excluded.payload->>'result_head_id' ''',
                dict(row, head_id=head_id, payload=Jsonb(payload))).rowcount
    return changed
