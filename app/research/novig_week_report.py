"""Week-to-date and final readback of the retained Novig paper experiment."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from fractions import Fraction

from app.comparison.cashflows import exact_wire
from app.storage.pregame_known_withdrawals import phase_closed
from app.storage.store import hashed, stamp

from . import experiment_analytics, paper_campaigns, paper_ledger, paper_price_audit, result_scope, workspace

VERSION = 'novig-week-report-2'
# Reuse the experiment analytics read limits. Refuse an oversized population
# instead of computing apparently complete rates over a partial sample.
MAX_ROWS = experiment_analytics.MAX_DECISIONS
SCREENED = ('qualified', 'screened_zero')
ZERO_OPPORTUNITY_REASONS = paper_ledger.SCREENED_EXCLUSIONS | {'post_only_no_qualifying_inside_price'}
COVERAGE_ORDER = (*SCREENED, 'authority_unverified', 'stale', 'read_failed',
                  'source_incomplete', 'excluded', 'absent')
CONTRACT_KEYS = ('venue', 'event_id', 'market_id', 'outcome_id', 'side', 'period', 'family', 'line')


def _rows(db, query, values, *, limit=MAX_ROWS):
    rows = db.execute(query + ' LIMIT %(limit)s', dict(values, limit=limit + 1)).fetchall()
    if len(rows) > limit:
        raise workspace.SelectionError('The retained Novig report exceeds the experiment read limit.')
    return rows


def _schedule(db, values):
    # The tracked schedule owns the slate. Use an earlier retained record as
    # of the cutoff if the tracker now points past it.
    rows = _rows(db, '''WITH retained AS (
        SELECT g.id AS game_id,g.source_event_id,g.event->>'title' AS title,
               g.event->>'league' AS league,root.id AS schedule_id,
               COALESCE(blob.payload->'value',root.payload->'value') AS schedule
        FROM public.ev_experiment_game g
        JOIN LATERAL (
            SELECT r.id,r.payload FROM public.ev_experiment_record r
            WHERE (r.game_id,r.kind)=(g.id,'schedule') AND r.recorded_at<=%(through)s
            ORDER BY (r.id=g.schedule_id) DESC,r.recorded_at DESC,r.id DESC LIMIT 1
        ) root ON true
        LEFT JOIN public.ev_experiment_record blob ON blob.id=root.payload#>>'{value,$ev_checkpoint_ref}'
        WHERE g.provider='sportsgameodds' AND g.event->>'league'=ANY(%(leagues)s)
          AND g.discovered_at<=%(through)s
    ), windows AS (
        SELECT game_id,source_event_id,schedule_id,title,league,
               COALESCE(schedule->>'pregame_starts_at',schedule->>'starts_at')::timestamptz AS kickoff_at
        FROM retained WHERE NOT COALESCE((schedule->>'cancelled')::boolean,false)
    )
    SELECT * FROM windows WHERE kickoff_at>%(opened)s AND kickoff_at<%(expires)s+%(lead)s
      AND kickoff_at>=%(first_target_at)s+%(lead)s
    ORDER BY kickoff_at,game_id''', values)
    return [dict(row, target_at=row['kickoff_at'] - values['lead'], schedule_source='retained') for row in rows]


def _upcoming(db, values):
    if values['through'] >= values['expires']:
        return []
    # Announced, still-open games can be visible before a durable schedule
    # exists. This working slate never supplies historical coverage or prices.
    rows = _rows(db, '''WITH slate AS (
        SELECT e.native_event_id AS source_event_id,e.facts->>'title' AS title,e.competition AS league,
               COALESCE(c.starts_at,e.scheduled_start::timestamptz) AS kickoff_at
        FROM public.current_event e LEFT JOIN public.pregame_clock c
          ON (c.source_event_id,c.source_starts_at)=(e.native_event_id,e.scheduled_start::timestamptz)
        WHERE e.provider='sportsgameodds' AND e.competition=ANY(%(leagues)s)
          AND e.facts->>'home' IS NOT NULL AND e.facts->>'away' IS NOT NULL
          AND e.scheduled_start IS NOT NULL AND NOT COALESCE(''' + phase_closed('e') + ''',false)
    )
    SELECT * FROM slate WHERE kickoff_at>%(through)s AND kickoff_at<%(expires)s+%(lead)s
      AND kickoff_at>=%(first_target_at)s+%(lead)s
    ORDER BY kickoff_at,source_event_id''', values)
    return [dict(row, target_at=row['kickoff_at'] - values['lead'], schedule_source='current_slate') for row in rows]


def _decisions(db, values):
    return _rows(db, '''SELECT d.campaign_id,d.game_id,d.schedule_id,d.target_at,d.deadline_at,
               d.decided_at,d.board_read_at,d.state,d.reason,d.payload,g.source_event_id,
               d.payload->>'league' AS league,grade.outcome_id,grade.payload AS result,
               outcome.recorded_at AS settled_at
        FROM public.paper_first_decision d JOIN public.ev_experiment_game g ON g.id=d.game_id
        ''' + result_scope.CURRENT_GRADE_JOIN + '''
        LEFT JOIN public.ev_experiment_record outcome ON outcome.id=grade.outcome_id
        WHERE d.campaign_id=ANY(%(ids)s) AND d.target_at>=%(first_target_at)s
          AND d.target_at<%(through)s AND d.decided_at>=%(opened)s AND d.decided_at<%(through)s
        ORDER BY d.target_at,d.campaign_id,d.game_id,d.schedule_id''', values)


def _trails(db, values):
    # Schedule witnesses can be rebound without moving the pregame window.
    # Reduce before exporting, retaining the actual schedule ID for each stage.
    return _rows(db, '''WITH scoped AS MATERIALIZED (
        SELECT campaign_id,game_id,schedule_id,target_at,window_evidence,missing_stage,skip_reason,
               confirmation_state,decision_read_at,
               count(*) OVER (PARTITION BY campaign_id,game_id,target_at) AS retained_trail_rows,
               GREATEST(decision_committed_at,offer_committed_at,sportsbook_written_at,
                        (window_evidence->>'checked_at')::timestamptz,
                        (window_evidence#>>'{latest_read_failure,checked_at}')::timestamptz,
                        (window_evidence#>>'{latest_disposition,checked_at}')::timestamptz) AS row_at
        FROM public.paper_t10_trail
        WHERE campaign_id=ANY(%(ids)s) AND target_at>=%(first_target_at)s AND target_at<%(through)s
    ), witnesses AS MATERIALIZED (
        SELECT w.*, (w.evidence->>'checked_at')::timestamptz AS checked_at
        FROM (
            SELECT campaign_id,game_id,schedule_id,target_at,stage,evidence
            FROM scoped CROSS JOIN LATERAL (VALUES
                (0, window_evidence - 'first_assessment' - 'latest_read_failure' - 'latest_disposition'),
                (1, window_evidence->'first_assessment'),
                (2, window_evidence->'latest_read_failure'),
                (3, window_evidence->'latest_disposition')
            ) evidence_rows(stage,evidence)
        ) w
        WHERE (w.evidence->>'checked_at')::timestamptz>=GREATEST(w.target_at,%(opened)s)
          AND (w.evidence->>'checked_at')::timestamptz<
                CASE WHEN stage=3 THEN %(through)s ELSE LEAST(w.target_at+%(lead)s,%(through)s) END
    ), representative AS (
        SELECT DISTINCT ON (campaign_id,game_id,target_at) * FROM scoped
        ORDER BY campaign_id,game_id,target_at,
                 CASE WHEN row_at<%(through)s THEN row_at END DESC NULLS LAST,schedule_id
    ), assessment AS (
        SELECT DISTINCT ON (campaign_id,game_id,target_at) * FROM witnesses WHERE stage<2
        ORDER BY campaign_id,game_id,target_at,checked_at DESC,stage,schedule_id
    ), read_failure AS (
        SELECT DISTINCT ON (campaign_id,game_id,target_at) * FROM witnesses WHERE stage=2
        ORDER BY campaign_id,game_id,target_at,checked_at DESC,schedule_id
    ), disposition AS (
        SELECT DISTINCT ON (campaign_id,game_id,target_at) * FROM witnesses WHERE stage=3
        ORDER BY campaign_id,game_id,target_at,checked_at DESC,schedule_id
    ), qualification AS (
        SELECT DISTINCT ON (campaign_id,game_id,target_at) * FROM witnesses
        WHERE stage<2 AND evidence#>>'{assessment,state}'='observed'
          AND (evidence#>>'{assessment,qualified}')::int>0
          AND evidence#>>'{assessment,selected,authority}'='current'
          AND evidence#>>'{assessment,selected,revision}'<>''
        ORDER BY campaign_id,game_id,target_at,checked_at,stage,schedule_id
    )
    SELECT t.campaign_id,t.game_id,t.schedule_id,t.target_at,t.missing_stage,t.skip_reason,t.retained_trail_rows,
           CASE WHEN t.row_at<%(through)s THEN t.confirmation_state END AS confirmation_state,
           CASE WHEN current_schedule.id IS NOT NULL AND (g.state='cancelled' OR
                COALESCE(trail_blob.payload#>>'{value,starts_at}',
                         trail_schedule.payload#>>'{value,starts_at}')::timestamptz
                <>(g.event->>'starts_at')::timestamptz) THEN g.state END AS schedule_disposition,
           g.source_event_id,g.event->>'title' AS title,g.event->>'league' AS league,
           COALESCE(a.checked_at,t.decision_read_at) AS observed_at,
           jsonb_build_object('latest_assessment_schedule_id',a.schedule_id,
               'latest_read_failure', f.evidence || jsonb_build_object('schedule_id',f.schedule_id),
               'latest_disposition', v.evidence || jsonb_build_object('schedule_id',v.schedule_id),
               'first_qualified', q.evidence || jsonb_build_object('schedule_id',q.schedule_id))
               || COALESCE(a.evidence,'{}'::jsonb) AS window_evidence
    FROM representative t JOIN public.ev_experiment_game g ON g.id=t.game_id
    LEFT JOIN assessment a USING (campaign_id,game_id,target_at)
    LEFT JOIN read_failure f USING (campaign_id,game_id,target_at)
    LEFT JOIN disposition v USING (campaign_id,game_id,target_at)
    LEFT JOIN qualification q USING (campaign_id,game_id,target_at)
    LEFT JOIN public.ev_experiment_record current_schedule ON current_schedule.id=g.schedule_id
        AND g.state IN ('cancelled','rescheduled')
        AND current_schedule.recorded_at < LEAST(%(through)s,t.target_at+%(lead)s)
    LEFT JOIN public.ev_experiment_record trail_schedule ON trail_schedule.id=t.schedule_id
        AND current_schedule.id IS NOT NULL
    LEFT JOIN public.ev_experiment_record trail_blob ON trail_blob.id=trail_schedule.payload#>>'{value,$ev_checkpoint_ref}'
    ORDER BY t.target_at,t.campaign_id,t.game_id''', values)


def _audits(db, values):
    from .paper_audit_storage import hydrate

    rows = _rows(db, '''SELECT d.campaign_id,d.ticket_id,d.game_id,d.schedule_id,d.target_at,
               d.decided_at,d.payload,s.payload AS dispatch,r.payload AS reference,
               (r.screenshot IS NOT NULL) AS screenshot_available
        FROM public.paper_price_audit_decision d
        LEFT JOIN public.paper_price_audit_dispatch s USING (campaign_id,ticket_id)
        LEFT JOIN public.paper_price_audit_sportsbook r USING (campaign_id,ticket_id)
        WHERE d.campaign_id=ANY(%(ids)s) AND d.decided_at>=%(opened)s AND d.decided_at<%(through)s
        ORDER BY d.decided_at,d.campaign_id,d.ticket_id''', values, limit=experiment_analytics.MAX_TICKETS)
    return [hydrate(db, row) for row in rows]


def _signed_paper(db, campaign_id, *, ended):
    counts = db.execute('''SELECT count(*) handoffs,
        count(*) FILTER (WHERE w.skip_reason IS NULL AND i.dispatched_at IS NULL
            AND (i.state IS NULL OR i.state='queued')) waiting,
        count(*) FILTER (WHERE w.skip_reason IS NOT NULL OR (i.state='rejected' AND i.dispatched_at IS NULL)
            OR response.evidence->>'unsent'='true') skipped,
        count(*) FILTER (WHERE i.venue_order_id IS NOT NULL OR
            (response.intent_id IS NOT NULL AND response.evidence->>'unsent' IS DISTINCT FROM 'true')) sent,
        count(*) FILTER (WHERE i.state='filled') filled,
        count(*) FILTER (WHERE i.dispatched_at IS NOT NULL AND i.state IN
            ('queued','needs_reconciliation','open','partially_filled')) reconciliation_pending
        FROM public.novig_paper_work w
        LEFT JOIN public.execution_order_intent i ON i.id=w.intent_id
        LEFT JOIN public.execution_order_event response
            ON response.intent_id=i.id AND response.event_key='venue_submission_response'
        WHERE w.campaign_id=%s''', (campaign_id,)).fetchone()
    # Only undispatched work can leave the waiting population this way.
    # A missing venue response alone says nothing about submission.
    if ended:
        counts['skipped'] += counts['waiting']
        counts['waiting'] = 0
    return counts


def _occurrence(row):
    return row.get('game_id') or row['source_event_id'], row.get('schedule_id'), row['target_at']


def _decision_window(row):
    return row['source_event_id'], row['target_at']


def _selected(row):
    return row and (row['state'] == 'trade' or row['payload'].get('post_only'))


def _coverage(row, evidence, decision):
    if _selected(decision):
        return 'qualified'
    if row.get('schedule_disposition') or (decision and decision['reason'] == 'pregame_game_invalidated'):
        return 'excluded'
    checked = evidence.get('checked_at')
    disposition = evidence.get('latest_disposition') or {}
    if (disposition.get('assessment', {}).get('state') == 'invalidated'
            and (not checked or stamp(disposition['checked_at']) >= stamp(checked))):
        return 'excluded'
    if evidence.get('first_qualified'):
        return 'qualified'
    failed = (evidence.get('latest_read_failure') or {}).get('checked_at')
    if failed and (not checked or stamp(failed) >= stamp(checked)):
        return 'read_failed'
    assessment = evidence.get('assessment') or {}
    reasons = evidence.get('reasons') or {}
    if assessment.get('qualified'):
        return 'qualified' if (assessment.get('selected') or {}).get('authority') == 'current' else 'authority_unverified'
    if any('stale' in reason or 'expired' in reason for reason in reasons):
        return 'stale'
    if not checked:
        return 'stale' if row.get('confirmation_state') == 'expired' else 'absent'
    if (assessment.get('matched') and assessment.get('matched') == assessment.get('main')
            and ZERO_OPPORTUNITY_REASONS.intersection(reasons) and not set(reasons) - ZERO_OPPORTUNITY_REASONS):
        return 'screened_zero'
    return 'source_incomplete'


def _confirmed_miss(evidence):
    if witness := evidence.get('first_qualified'):
        selected = witness['assessment']['selected']
        return dict(checked_at=witness['checked_at'], revision=selected['revision'],
                    authority=selected['authority'], schedule_id=witness['schedule_id'])


def _financial(items):
    return experiment_analytics.summarize([experiment_analytics._trade(item['decision'], item['terms'])
                                           for item in items])


def _capture_key(direct):
    if not direct.get('captured_at') or not direct.get('prices') or not direct.get('screenshot_available'):
        return None
    return hashed({key: direct.get(key) for key in ('book', 'event_id', 'family', 'period', 'captured_at',
                                                     'kickoff_at', 'prices', 'screenshot_sha256')})


def _market_key(audit):
    quote = audit['decision_quote']
    return tuple(quote['market'].get(key) for key in CONTRACT_KEYS) + (quote['reference']['book'],)


def _price_evidence(rows, items):
    audits, captures, baselines = {}, {}, {}
    for row in rows:
        audit = paper_price_audit.project_audit(row)
        identity = row['campaign_id'], row['ticket_id']
        direct = audit['direct_sportsbook']
        key = _capture_key(direct)
        audits[identity] = audit
        if key:
            captures[key] = dict(direct, campaign_id=identity[0], ticket_id=identity[1])
        if key and audit['decision_quote']['variant'] == 'win_25' and direct['status'] == 'paired':
            baselines[(_occurrence(row), _market_key(audit))] = key

    for item in items:
        row, ticket = item['decision'], item['terms']
        if not (audit := audits.get((row['campaign_id'], ticket['id']))):
            continue
        direct = audit['direct_sportsbook']
        own_key = _capture_key(direct)
        capture_id = own_key
        if item['variant'] == 'win_5' and direct['status'] == 'not_sampled':
            shared = baselines.get((_occurrence(row), _market_key(audit)))
            if shared:
                source = captures[shared]
                direct = paper_price_audit.compare_sportsbook(audit['decision_quote'],
                    dict(source, status='observed'), tolerance_seconds=source['tolerance_seconds'])
                capture_id = shared
        item.update(price_audit=audit, direct_comparison=direct, capture_id=capture_id, reused_capture=bool(
            capture_id and capture_id != own_key))
    return captures


def _drift(items, captures):
    execution, reference, original, betmgm = Counter(), Counter(), Counter(), set()
    comparisons = []
    for item in items:
        audit = item.get('price_audit')
        if not audit:
            execution['audit_missing'] += 1
            reference['audit_missing'] += 1
            continue
        dispatch, quote = audit['simulated_submission'], audit['decision_quote']
        direct = item['direct_comparison']
        original[(audit.get('original_direct_sportsbook') or audit['direct_sportsbook'])['status']] += 1
        if not dispatch.get('book') or dispatch['book'].get('ask_price') is None:
            execution['pending' if dispatch['status'] == 'pending' else 'unavailable'] += 1
        else:
            movement = dispatch.get('attribution') or []
            execution['repriced' if 'price_movement' in movement else 'ask_held'] += 1
            execution['lost_size'] += 'depth_loss' in movement
            execution['below_minimum'] += (
                dispatch.get('modeled_net_ev') is not None
                and Fraction(dispatch['modeled_net_ev']) <= Fraction(quote['minimum_ev']))
        if direct.get('pairing_status') == 'late':
            reference['late_observations'] += 1
        if quote['reference']['book'] == 'betmgm':
            if direct['status'] == 'paired':
                reference['betmgm_paired_records'] += 1
            else:
                betmgm.add(_occurrence(item['decision']))
                reference['betmgm_selected_records_affected'] += 1
        reference[direct['status']] += 1
        if direct['status'] == 'paired' and direct.get('modeled_net_ev') is not None:
            reference['exact_variant_comparisons'] += 1
            reference['direct_below_minimum'] += Fraction(direct['modeled_net_ev']) <= Fraction(quote['minimum_ev'])
            reference['reference_prices_changed' if 'reference_price_difference' in direct['attribution']
                      else 'reference_prices_held'] += 1
        if direct['status'] != 'not_sampled':
            comparisons.append(dict(variant=item['variant'], title=item['decision']['payload'].get('title'),
                selection=item['terms']['label'], family=quote['market']['family'], line=quote['market']['line'],
                side=quote['market']['side'], ticket_id=audit['ticket_id'], campaign_id=audit['campaign_id'],
                status=direct['status'], reason=direct.get('reason'),
                original_reason=(audit.get('original_direct_sportsbook') or audit['direct_sportsbook']).get('reason'),
                original_ev=quote['modeled_net_ev'], direct_ev=direct.get('modeled_net_ev'),
                book=quote['reference']['book'], observed_at=quote['observed_at'],
                direct_at=direct.get('captured_at'), prices=direct.get('prices'), capture_id=item.get('capture_id'),
                capture_campaign_id=captures[item['capture_id']]['campaign_id'] if item.get('capture_id') else None,
                capture_ticket_id=captures[item['capture_id']]['ticket_id'] if item.get('capture_id') else None,
                reused_capture=item.get('reused_capture', False)))
    reference.update({'unique_direct_captures': len(captures), 'betmgm_occurrences_affected': len(betmgm)})
    return dict(execution=dict(execution), reference=dict(reference), original_reference_statuses=dict(original),
                comparisons=comparisons)


def _wire(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, list):
        return [_wire(item) for item in value]
    if isinstance(value, dict):
        return {key: _wire(item) for key, item in value.items()}
    return value


def read(db, *, export=False, at=None, campaign_id=None):
    configs = paper_campaigns._novig_week_configs(db, campaign_id)
    if not configs:
        return dict(version=VERSION, state='archived' if paper_campaigns.novig_week_archived(db) else 'unconfigured')
    baseline = configs['win_25']
    config = baseline['payload']
    at = at or db.execute('SELECT transaction_timestamp() AS at').fetchone()['at']
    opened, expires = stamp(config['activation_at']), stamp(config['expires_at'])
    cutoff = min(expires, baseline['cutoff_at'] or expires)
    end_reason = paper_campaigns.novig_end_reason(expires, baseline['cutoff_at'], at)
    through = max(opened, min(at, cutoff))
    lead = timedelta(seconds=config['pregame_window_seconds'])
    variants = {row['id']: key for key, row in configs.items()}
    values = dict(ids=list(variants), leagues=config['leagues'], opened=opened, expires=expires,
                  through=through, lead=lead,
                  first_target_at=opened if config.get('previous_experiment_id') else opened-lead)
    schedules = _schedule(db, values)
    upcoming = _upcoming(db, dict(values, expires=cutoff))
    decisions = _decisions(db, values)
    trails = _trails(db, values)
    audits = _audits(db, values)
    items, per_variant, eligible = [], defaultdict(dict), {}
    by_key = {}
    for row in decisions:
        key = row['campaign_id'], _decision_window(row)
        previous = by_key.get(key)
        if not previous or _selected(row) or (not _selected(previous) and row['decided_at'] > previous['decided_at']):
            by_key[key] = row
    for schedule in schedules:
        eligible[schedule['source_event_id'], schedule['target_at']] = schedule
    for schedule in upcoming:
        if schedule['target_at'] < through:
            eligible.setdefault((schedule['source_event_id'], schedule['target_at']), schedule)
    for row in trails + decisions:
        key = row['source_event_id'], row['target_at']
        eligible.setdefault(key, dict(source_event_id=row['source_event_id'], target_at=row['target_at'],
            kickoff_at=row['target_at'] + lead, schedule_id=row['schedule_id'], game_id=row['game_id'],
            schedule_source='decision_or_trail'))
    for row in trails:
        per_variant[row['campaign_id']][_decision_window(row)] = row
    for row in decisions:
        payload = row['payload']
        terms = payload.get('tickets') if row['state'] == 'trade' else []
        if payload.get('post_only'):
            terms = [payload['post_only']]
        for ticket in terms or []:
            items.append(dict(decision=row, terms=ticket, variant=variants[row['campaign_id']]))
    if len(items) > experiment_analytics.MAX_TICKETS:
        raise workspace.SelectionError('The retained Novig tickets exceed the experiment read limit.')

    # A decision occupies a variant's game slot, including after a reschedule.
    occupied = {(item['decision']['campaign_id'], item['decision']['source_event_id']) for item in items}
    by_variant_game = defaultdict(lambda: defaultdict(set))
    screened, misses, observed = defaultdict(set), defaultdict(dict), set()
    assessment_counts, reasons = defaultdict(Counter), defaultdict(Counter)
    for campaign_id, variant in variants.items():
        pairs = {key: row for key, row in eligible.items() if row['target_at'] < through}
        pairs.update({occurrence: row for (identity, occurrence), row in by_key.items() if identity == campaign_id})
        pairs.update(per_variant[campaign_id])
        for occurrence, row in pairs.items():
            decision = by_key.get((campaign_id, occurrence))
            game = row['source_event_id']
            kickoff = row['target_at'] + lead
            evidence = (per_variant[campaign_id].get(occurrence) or {}).get('window_evidence') or {}
            state = _coverage(row, evidence, decision)
            by_variant_game[variant][game].add(state)
            if state in SCREENED:
                screened[variant].add(occurrence)
            if state != 'absent':
                observed.add(game)
            assessment = evidence.get('assessment') or {}
            assessment_counts[variant]['matched_offers_at_latest_assessment'] += assessment.get('matched', 0)
            assessment_counts[variant]['qualified_offers_at_latest_assessment'] += assessment.get('qualified', 0)
            for reason, fact in (evidence.get('reasons') or {}).items():
                count = fact.get('count', 0) if isinstance(fact, dict) else fact
                reasons[variant][reason] += count
                if reason == 'insufficient_size' and assessment.get('matched') == assessment.get('main'):
                    assessment_counts[variant]['confirmed_target_size_shortages'] += count
            if state != 'excluded' and (campaign_id, game) not in occupied and min(kickoff, cutoff) <= through:
                witness = _confirmed_miss(evidence)
                if witness:
                    misses[variant].setdefault(game, dict(witness, game_id=row['game_id'],
                                                          target_at=row['target_at']))

    captures = _price_evidence(audits, items)
    common_screen = set.intersection(*(screened[key] for key in variants.values()))
    def taker_key(item):
        return _occurrence(item['decision']), item['terms']['contract_id'], item['terms']['market_id']

    takers = {key: {taker_key(item): experiment_analytics._trade(item['decision'], item['terms'])
                    for item in items if item['variant'] == key} for key in ('win_25', 'win_5')}
    common_takers = takers['win_25'].keys() & takers['win_5'].keys()
    graded_takers = [pair for pair in sorted(common_takers)
                     if all(takers[key][pair].comparable for key in takers)]
    elapsed = (through - opened) / timedelta(days=1)
    decision_complete = set.intersection(*({row['source_event_id'] for row in decisions
                                           if row['campaign_id'] == identity} for identity in variants))
    summary = {}
    for campaign_id, key in variants.items():
        selected = [item for item in items if item['variant'] == key]
        trades = [item for item in selected if not item['decision']['payload'].get('post_only')]
        intents = [item for item in selected if item['decision']['payload'].get('post_only')]
        variant_decisions = [row for row in decisions if row['campaign_id'] == campaign_id]
        coverage = Counter(next(state for state in COVERAGE_ORDER if state in states)
                           for states in by_variant_game[key].values())
        report = dict(campaign_id=campaign_id, target_profit_usd=configs[key]['payload']['target_profit_usd'],
            decisions=len(variant_decisions), coverage=dict(coverage),
            coverage_denominator=len(by_variant_game[key]),
            pass_reasons=dict(Counter(row['reason'] for row in variant_decisions
                                      if row['state']=='pass' and not row['payload'].get('post_only'))),
            assessment=dict(assessment_counts[key]), assessment_reasons=dict(reasons[key]),
            missed_games=list(misses[key].values()), financial=_financial(trades),
            trades_per_24_hours=round(len(trades) / elapsed, 4) if elapsed else None,
            trades_by_eastern_date=dict(Counter(row['decided_at'].astimezone(paper_campaigns.EASTERN).date().isoformat()
                                              for row in (item['decision'] for item in trades))),
            common_screened=dict(trades=sum(_decision_window(item['decision']) in common_screen for item in trades),
                                 intents=sum(_decision_window(item['decision']) in common_screen for item in intents)),
            exact_taker_comparison=experiment_analytics.summarize([takers[key][pair] for pair in graded_takers])
            if key in takers else None)
        if key == 'post_only':
            report['post_only'] = dict(intents=len(intents),
                intended_cash_usd=exact_wire(sum((Fraction(item['terms']['intended_cash_usd']) for item in intents),
                                               Fraction())) if intents else None,
                fill_states=dict(Counter(item['terms'].get('fill_state') or 'unknown' for item in intents)),
                queue_states=dict(Counter(item['terms'].get('queue_state') or 'unknown' for item in intents)))
        summary[key] = report

    result = dict(version=VERSION, campaign_id=baseline['id'], as_of=at,
        state='stopped' if end_reason == 'paper_campaign_retired' else 'final' if end_reason else 'week_to_date',
        window=dict(activation_at=opened, expires_at=expires, decision_cutoff_at=cutoff, observed_through=through,
            elapsed_24_hour_periods=elapsed, scheduled_hours=(expires-opened)/timedelta(hours=1),
            scheduled_games=len({game for game, _ in eligible} | {row['source_event_id'] for row in upcoming}),
            observed_games=len(observed), complete_window_games=len({game for (game, _), row in eligible.items()
                if row['target_at'] < through and min(row['kickoff_at'], cutoff) <= through}),
            decision_complete_games=len(decision_complete),
            open_window_games=len({row['source_event_id'] for row in upcoming + list(eligible.values())
                if row['target_at'] <= through < row['kickoff_at']}) if through < cutoff else 0,
            upcoming_window_games=len({row['source_event_id'] for row in upcoming + list(eligible.values())
                if through < row['target_at'] < cutoff})),
        assumptions=dict(leagues=config['leagues'], venue_policy=config['venue_policy'],
            minimum_ev=config['minimum_ev'], minimum_ev_comparison=config['minimum_ev_comparison'],
            pregame_window_seconds=config['pregame_window_seconds'], book_environment=config['book_environment'],
            reference_policies=sorted({audit['payload']['reference']['selection_policy'] for audit in audits
                                       if audit['payload']['reference'].get('selection_policy')})),
        comparable_occurrences=len(common_screen), exact_taker_occurrences=len(common_takers),
        exact_taker_graded_occurrences=len(graded_takers),
        variants=summary, signed_paper=_signed_paper(db, baseline['id'], ended=bool(end_reason)),
        drift=_drift(items, captures))
    if export:
        result['evidence'] = dict(schedule=schedules, upcoming_slate=upcoming, decisions=decisions, trails=trails,
                                  selected=items, direct_captures=captures)
    return _wire(result)
