"""Immutable live paper outcomes over the exact protected late checkpoint."""

from datetime import datetime, timedelta
from fractions import Fraction
import json

from psycopg.types.json import Jsonb

from app.diagnostics import failure
from app.storage import experiment_depth
from app.storage.store import stamp

from . import experiment, paper_depth, records, workspace


VISIBLE_BUDGET = timedelta(seconds=30)
MAX_PAYLOAD = 4096
_TICKET_FIELDS = ('id', 'frozen_quote_id', 'venue', 'family', 'label', 'side', 'line',
                  'period', 'posted_odds', 'probability', 'ev', 'stake_usd', 'cash_commitment_usd')


def pending_first_decisions(db, *, limit=64):
    """A durable shadow row is work until its campaign occurrence has an outcome."""
    return db.execute('''WITH pending AS (
        SELECT d.campaign_id,c.payload AS config,t.game_id,t.schedule_id,t.target_at,t.deadline_at,
            t.state AS task_state,t.last_reason,t.result_id AS checkpoint_id,g.late_id,g.state AS game_state,
            left(g.event->>'title',160) AS title,g.event->>'starts_at' AS starts_at,g.event->>'league' AS league,
            r.recorded_at AS checkpoint_recorded_at,
            r.kind='checkpoint' AND r.checkpoint='late' AND r.game_id=t.game_id AS checkpoint_matches,
            w.checkpoint_id IS NOT NULL AS commit_present,w.commit_observed_at AS source_commit_at,
            w.received_at AS source_received_at,
            COALESCE((w.game_id,w.schedule_id,w.target_at,w.deadline_at,w.checkpoint_recorded_at)=
                (t.game_id,t.schedule_id,t.target_at,t.deadline_at,r.recorded_at)
                AND w.received_at BETWEEN t.target_at AND r.recorded_at
                AND r.recorded_at<=w.commit_observed_at,false) AS commit_matches,
            b.id AS base_id,s.id AS shadow_id,s.reason AS shadow_reason,
            (s.game_id,s.schedule_id,s.target_at,s.checkpoint_id) IS NOT DISTINCT FROM
                (t.game_id,t.schedule_id,t.target_at,t.result_id) AS shadow_matches,
            s.recorded_at AS official_recorded_at
        FROM public.ev_experiment_task t
        JOIN public.ev_experiment_game g ON (g.id,g.schedule_id)=(t.game_id,t.schedule_id)
        JOIN public.paper_campaign_day d ON
            d.game_date=((g.event->>'starts_at')::timestamptz AT TIME ZONE 'America/New_York')::date
        JOIN public.paper_campaign c ON c.id=d.campaign_id
        CROSS JOIN public.paper_first_decision_epoch e
        LEFT JOIN public.paper_campaign_retirement retirement ON retirement.campaign_id=c.id
        LEFT JOIN public.ev_experiment_record r ON r.id=t.result_id
        LEFT JOIN public.ev_experiment_checkpoint_commit w ON w.checkpoint_id=t.result_id
        LEFT JOIN public.ev_experiment_depth b ON (b.game_id,b.schedule_id,b.target_at,b.kind)=
            (t.game_id,t.schedule_id,t.target_at,'decision')
        LEFT JOIN public.ev_experiment_depth_shadow s ON s.original_id=b.id
        LEFT JOIN public.paper_first_decision decision ON
            (decision.campaign_id,decision.game_id,decision.schedule_id,decision.target_at)=
            (d.campaign_id,t.game_id,t.schedule_id,t.target_at)
        WHERE e.singleton AND t.checkpoint='late' AND t.target_at<=statement_timestamp()
          AND t.target_at>=e.active_at AND t.target_at>=(c.payload->>'prospective_start_at')::timestamptz
          AND c.created_at<=t.target_at
          AND (retirement.cutoff_at IS NULL OR t.target_at<retirement.cutoff_at)
          AND NOT EXISTS (SELECT 1 FROM public.paper_campaign revision WHERE revision.payload->>'supersedes'=c.id)
          AND c.payload->>'depth_policy'=%s AND c.payload->'leagues' ? (g.event->>'league')
          AND decision.campaign_id IS NULL
    ), qualified AS (
        SELECT *,COALESCE(task_state='captured' AND game_state<>'cancelled' AND checkpoint_id=late_id
            AND checkpoint_matches AND checkpoint_recorded_at BETWEEN target_at AND deadline_at
            AND commit_matches AND source_commit_at<=deadline_at,false) AS source_ready
        FROM pending
    )
    SELECT *,deadline_at+%s<statement_timestamp() AS decision_window_closed
    FROM qualified WHERE (source_ready AND shadow_id IS NOT NULL)
        OR (NOT source_ready AND deadline_at<statement_timestamp())
        OR deadline_at+%s<statement_timestamp()
    ORDER BY deadline_at,game_id,campaign_id LIMIT %s''',
        (paper_depth.NATIVE_CAMPAIGN_POLICY, VISIBLE_BUDGET, VISIBLE_BUDGET, limit)).fetchall()


def _source_failure(row):
    from .paper_capture_health import _reason

    if row['game_state'] == 'cancelled' or row['task_state'] == 'cancelled':
        return 'sportsbook_capture_cancelled'
    if row['task_state'] != 'captured':
        return _reason(row['last_reason'], 'sportsbook_not_captured')
    if not row['checkpoint_recorded_at']:
        return 'sportsbook_checkpoint_missing'
    if row['checkpoint_id'] != row['late_id'] or not row['checkpoint_matches']:
        return 'sportsbook_checkpoint_invalid'
    if not row['target_at'] <= row['checkpoint_recorded_at'] <= row['deadline_at']:
        return 'sportsbook_checkpoint_outside_window'
    if not row['commit_present']:
        return 'sportsbook_commit_missing'
    return 'sportsbook_commit_late' if row['commit_matches'] else 'sportsbook_commit_invalid'


def _price(db, row):
    from .paper_campaigns import select

    if not row['shadow_matches']:
        return None, 'official_depth_receipt_checkpoint_mismatch'
    if row['shadow_reason']:
        return None, row['shadow_reason']
    game = db.execute('''SELECT schedule_id,late_id,source_event_id,baseline_correction_id
        FROM public.ev_experiment_game WHERE id=%s''', (row['game_id'],)).fetchone()
    if (game['schedule_id'], game['late_id']) != (row['schedule_id'], row['checkpoint_id']):
        return None, 'checkpoint_schedule_mismatch'
    roots = [row['schedule_id']]
    if game['baseline_correction_id']:
        roots.append(game['baseline_correction_id'])
    evidence = experiment._closure(db, roots)
    schedule_row = evidence[row['schedule_id']]
    schedule = experiment._value(schedule_row, evidence)
    checkpoint_record = experiment._get(db, row['checkpoint_id'])
    summary = checkpoint_record['payload']['summary']
    # Protected admission verified the original response membership and used
    # these exact summary clocks. Price the official shadow without inflating
    # the original sportsbook snapshot or touching any recovered evidence.
    if (schedule_row['kind'] != 'schedule' or schedule_row['game_id'] != row['game_id']
            or schedule['cancelled'] or schedule['event']['source_event_id'] != game['source_event_id']
            or stamp(schedule['starts_at']) != stamp(row['starts_at'])
            or (stamp(schedule['target_at']), stamp(schedule['deadline_at'])) != (row['target_at'], row['deadline_at'])
            or (stamp(summary['target_at']), stamp(summary['deadline_at']), stamp(summary['received_at']))
                != (row['target_at'], row['deadline_at'], row['source_received_at'])):
        return None, 'checkpoint_schedule_mismatch'
    checkpoint = dict(id=row['checkpoint_id'], status='captured', checkpoint='late', target_at=summary['target_at'],
                      deadline_at=summary['deadline_at'], persisted_at=experiment.clock(row['checkpoint_recorded_at']),
                      snapshot=dict(event=dict(scheduled_start=schedule['starts_at']),
                                    source_event=dict(event_id=game['source_event_id'])))
    checkpoint = experiment._corrected_view(checkpoint, 'late', game, evidence)
    if checkpoint['status'] != 'captured':
        return None, checkpoint['status']
    entry = dict(game_id=row['game_id'], schedule_id=row['schedule_id'], checkpoint_id=row['checkpoint_id'],
                 title=row['title'], starts_at=row['starts_at'], **{key: checkpoint[key] for key in
                    ('status', 'target_at', 'deadline_at', 'persisted_at')})
    base = experiment_depth.read_ids(db, [row['base_id']])[row['base_id']]
    ref = dict(depth_receipt_id=row['base_id'], shadow_id=row['shadow_id'], checkpoint_id=row['checkpoint_id'],
               witness_id=row['checkpoint_id'])
    shadow, reason = paper_depth.native_inputs(db, entry, base, ref)
    if reason:
        return None, reason
    policy = {key: row['config'][key] for key in ('target_profit_usd', 'minimum_ev', 'portfolio_rule')}
    tickets, exclusions, control = paper_depth.live_candidates(shadow, entry, checkpoint, policy)
    eligible = select(tickets, Fraction(policy['minimum_ev']), 'all_venues')
    if tickets and not eligible:
        ticket = tickets[0]
        control = dict(contract_id=ticket['witness']['native_contract_id'], reason='ev_below_floor',
                       exclusion='screen_ev_below_minimum', quote_expires_at=ticket['quote_expires_at'].isoformat())
    gaps = shadow['official_shadow']['source_gaps']
    return (eligible, exclusions, control, gaps, policy['portfolio_rule']), None


def _priced_outcome(priced, now):
    from . import paper

    tickets, exclusions, control, gaps, rule = priced
    payload = dict(exclusions=dict(sorted(exclusions.items())[:12]), source_gaps=dict(sorted(gaps.items())[:12]))
    live = [ticket for ticket in tickets if now < ticket['quote_expires_at']]
    selected = paper.best_tickets(live, rule)
    if selected:
        summaries = [dict({key: ticket[key] for key in _TICKET_FIELDS},
                          contract_id=ticket['witness']['native_contract_id'],
                          execution_rule=ticket['depth']['version'],
                          returns={name: cashflow['net_receipt_usd'] for name, cashflow in
                                   ticket['witness']['sized_calculation']['fee']['cashflows'].items()
                                   if name in ('win', 'loss')},
                          quote_expires_at=ticket['quote_expires_at'].isoformat()) for ticket in selected]
        return 'trade', 'qualified_paper_trade', min(ticket['quote_expires_at'] for ticket in selected), dict(tickets=summaries)
    if tickets:
        ticket = max(tickets, key=lambda ticket: ticket['quote_expires_at'])
        expires = ticket['quote_expires_at']
        payload['control'] = dict(contract_id=ticket['witness']['native_contract_id'], quote_expires_at=expires.isoformat())
        return 'pass', 'quote_expired', expires, payload
    if control:
        return 'pass', control['reason'], stamp(control['quote_expires_at']), dict(payload, control=control)
    non_proof = {'native_odds_outside_band', 'confirmed_empty', *(code for code, _ in paper_depth.LIVE_PASS_REASONS)}
    failures = [code for code in exclusions if code not in non_proof]
    reason = max(failures, key=lambda code: (exclusions[code], code), default=None)
    if not reason:
        reason = next(iter(sorted(gaps.values())), 'no_usable_official_offer')
    return 'evidence_failure', reason, None, payload


def _finish(db, row, state, reason, quote_expires_at=None, payload=None):
    from .paper_capture_health import _reason

    payload = dict(payload or {}, title=row['title'], league=row['league'])
    if not row['source_ready'] and row['source_commit_at']:
        payload['observed_source_commit_at'] = row['source_commit_at'].isoformat()
    # JSONB's text form includes spaces between keys and values.
    if len(json.dumps(payload, ensure_ascii=False).encode()) > MAX_PAYLOAD:
        # Keep the first outcome and immutable receipt links when diagnostics are large.
        fields = {'id', 'frozen_quote_id', 'contract_id', 'execution_rule', 'quote_expires_at'}
        tickets = [{key: ticket[key] for key in fields} for ticket in payload.get('tickets', ())]
        payload = dict(diagnostics_capped=True, tickets=tickets,
                       control=payload.get('control'), title=row['title'], league=row['league'])
    values = dict(row, state=state, reason=_reason(reason, 'official_evidence_invalid'),
                  source_commit_at=row['source_commit_at'] if row['source_ready'] else None,
                  shadow_id=row['shadow_id'] if row['shadow_matches'] else None,
                  official_recorded_at=row['official_recorded_at'] if row['shadow_matches'] else None,
                  quote_expires_at=quote_expires_at, budget=VISIBLE_BUDGET, payload=Jsonb(payload))
    with db.transaction():
        # Admission shares the existing retention accounting. A blocked turn
        # yields immediately so capture and staged work keep their priority.
        if not db.execute('SELECT pg_try_advisory_xact_lock(%s) AS held', (records.LOCK,)).fetchone()['held']:
            return None
        experiment._admit(db, MAX_PAYLOAD)
        return db.execute('''WITH clock AS MATERIALIZED (SELECT clock_timestamp() AS decided_at)
        INSERT INTO public.paper_first_decision(campaign_id,game_id,schedule_id,target_at,deadline_at,
            checkpoint_id,base_id,shadow_id,source_commit_at,official_recorded_at,decided_at,
            state,reason,quote_expires_at,payload)
        SELECT %(campaign_id)s,t.game_id,t.schedule_id,t.target_at,t.deadline_at,t.result_id,
            %(base_id)s,%(shadow_id)s,%(source_commit_at)s,%(official_recorded_at)s,
            clock.decided_at,%(state)s,%(reason)s,%(quote_expires_at)s,%(payload)s
        FROM public.ev_experiment_task t CROSS JOIN clock
        JOIN public.ev_experiment_game g ON (g.id,g.schedule_id)=(t.game_id,t.schedule_id)
        WHERE (t.game_id,t.checkpoint,t.schedule_id,t.target_at,t.deadline_at)=
            (%(game_id)s,'late',%(schedule_id)s,%(target_at)s,%(deadline_at)s)
          AND t.result_id IS NOT DISTINCT FROM %(checkpoint_id)s AND t.state=%(task_state)s AND g.state=%(game_state)s
          AND NOT EXISTS (SELECT 1 FROM public.paper_campaign_retirement ret
                          WHERE ret.campaign_id=%(campaign_id)s AND ret.cutoff_at<=t.target_at)
          AND NOT EXISTS (SELECT 1 FROM public.paper_campaign revision
                          WHERE revision.payload->>'supersedes'=%(campaign_id)s)
          AND (%(reason)s<>'sportsbook_commit_missing' OR NOT EXISTS (
              SELECT 1 FROM public.ev_experiment_checkpoint_commit witness WHERE witness.checkpoint_id=t.result_id))
          AND (%(state)s IN ('source_failure','deadline_miss') OR clock.decided_at<=t.deadline_at+%(budget)s)
          AND (%(state)s<>'deadline_miss' OR clock.decided_at>t.deadline_at+%(budget)s)
          AND (%(state)s<>'trade' OR clock.decided_at<%(quote_expires_at)s)
        ON CONFLICT DO NOTHING RETURNING *''', values).fetchone()


def record_first_decision(db, row):
    """Price once while there is time. An expired slot has a permanent disposition."""
    now = db.execute('SELECT clock_timestamp() AS now').fetchone()['now']
    close = row['deadline_at'] + VISIBLE_BUDGET
    if not row['source_ready']:
        return _finish(db, row, 'source_failure', _source_failure(row)) if now > row['deadline_at'] else None
    if now > close:
        reason = 'official_evidence_not_available_by_deadline' if not row['official_recorded_at'] or (
            row['official_recorded_at'] > close) else 'first_decision_not_committed_by_deadline'
        return _finish(db, row, 'deadline_miss', reason)
    if not row['shadow_id']:
        return None
    try:
        priced, reason = _price(db, row)
    except (ArithmeticError, KeyError, TypeError, ValueError) as error:
        failure(__name__, 'first_decision_evidence_invalid', error)
        priced, reason = None, 'official_evidence_invalid'
    if reason:
        return _finish(db, row, 'evidence_failure', reason)
    now = db.execute('SELECT clock_timestamp() AS now').fetchone()['now']
    return _finish(db, row, *_priced_outcome(priced, now))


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
             decision_deadline_at=(row['deadline_at'] + VISIBLE_BUDGET).isoformat())
        for row in rows[:512]
    ]
    return dict(campaign_id=identity, date=day, decisions=decisions, truncated=len(rows) > 512)


def read_paper_trades(db, identity=None, *, page=1):
    """A ledger of committed T−10 paper trades, independent of replay results."""
    from . import paper_campaigns

    now = paper_campaigns.queue.utc()
    configs = paper_campaigns.index(db)
    replaced = {item.get('supersedes') for item in configs}
    discovered = [item for item in configs if item.get('discoverable')
                  and item.get('depth_policy') == paper_depth.NATIVE_CAMPAIGN_POLICY
                  and item.get('prospective_start_at')]
    today = now.astimezone(paper_campaigns.EASTERN).date().isoformat()
    choices = [dict(id=item['id'], name=item['name'], start_date=item['start_date'], end_date=item['end_date'],
                    active=item['id'] not in replaced and not paper_campaigns._retired(item, now)
                    and item['end_date'] >= today) for item in discovered]
    current = next((item for item in discovered if item['id'] == identity), None) if identity else None
    if identity and current is None:
        raise workspace.UnknownSelection('Unknown scheduled experiment.')
    campaign = (next(item for item in choices if item['id'] == identity) if current else
                next((item for item in choices if item['active']), next(iter(choices), None)))
    if campaign is None:
        return dict(campaign=None, campaigns=choices, rows=[], has_next=False)
    size = 25
    rows = db.execute('''SELECT d.game_id,d.schedule_id,d.target_at,d.checkpoint_id,d.decided_at,d.board_read_at,
            d.payload->>'title' title,d.payload->>'league' league,d.payload->'tickets' tickets,
            w.pull_id,w.received_at,grade.payload AS result
        FROM public.paper_first_decision d
        JOIN public.ev_experiment_game g ON g.id=d.game_id
        LEFT JOIN public.paper_first_decision_grade grade ON
          (grade.campaign_id,grade.game_id,grade.schedule_id,grade.target_at,grade.outcome_id)
          =(d.campaign_id,d.game_id,d.schedule_id,d.target_at,g.outcome_id)
        LEFT JOIN public.ev_experiment_checkpoint_commit w ON w.checkpoint_id=d.checkpoint_id
          AND (w.game_id,w.schedule_id,w.target_at,w.commit_observed_at)
            =(d.game_id,d.schedule_id,d.target_at,d.source_commit_at)
        WHERE d.campaign_id=%s AND d.state='trade'
        ORDER BY d.target_at DESC,d.game_id,d.schedule_id LIMIT %s OFFSET %s''',
        (campaign['id'], size + 1, (page - 1) * size)).fetchall()
    summary = db.execute('''SELECT count(*) AS trades,
          count(*) FILTER (WHERE result->>'state'='win') AS wins,
          count(*) FILTER (WHERE result->>'state'='loss') AS losses,
          count(result->>'pnl_usd') AS priced_grades,
          sum((result->>'pnl_usd')::numeric)::text AS pnl_usd,
          sum((result->>'expected_usd')::numeric)::text AS expected_usd
        FROM public.paper_first_decision d JOIN public.ev_experiment_game g ON g.id=d.game_id
        LEFT JOIN public.paper_first_decision_grade grade ON
          (grade.campaign_id,grade.game_id,grade.schedule_id,grade.target_at,grade.outcome_id)
          =(d.campaign_id,d.game_id,d.schedule_id,d.target_at,g.outcome_id)
        CROSS JOIN LATERAL jsonb_array_elements(d.payload->'tickets') AS ticket(value)
        CROSS JOIN LATERAL (SELECT grade.payload->'tickets'->(ticket.value->>'id') AS result) AS graded
        WHERE d.campaign_id=%s AND d.state='trade' ''', (campaign['id'],)).fetchone()
    return dict(campaign=campaign, campaigns=choices, summary=summary, has_next=len(rows) > size,
                rows=[{key: value.isoformat() if isinstance(value, datetime) else value
                       for key, value in row.items()} for row in rows[:size]])
