"""Read-only research projections over frozen paper tickets and matching grades."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from fractions import Fraction
from itertools import groupby
from statistics import median

from app.storage.store import hashed, stamp

from . import experiment, paper, paper_campaigns, paper_ledger, workspace
from .experiment_models import analyze, unavailable
from .paper_report_stats import RESOLVED

VERSION = 'paper-experiment-analytics-2'
MAX_DECISIONS = 10_000
MAX_TICKETS = 4_000
MAX_SERIES_POINTS = 300
MAX_MARKET_TRADES = 512
LATE_QUOTE_WINDOW = timedelta(minutes=2)
MARKET_REVISION_LIMIT = 32
EASTERN = paper_campaigns.EASTERN
SETTLEMENT_REASONS = {
    'tie_or_push_outside_decisive_conditioning': 'Tie or push without a modeled grade',
    'retained_cancelled': 'Cancelled without a modeled void grade',
    'retained_postponed': 'Postponed',
    'retained_removed': 'Removed from schedule',
    'retained_result_evidence_disagrees': 'Result evidence disagreed',
    'retained_final_score_or_participant_binding_unavailable': 'Final score binding unavailable',
    'retained_result_participants_disagree': 'Result participants disagreed',
    'saved_scoring_terms_unavailable': 'Saved scoring terms unavailable',
    'saved_cashflow_unavailable': 'Saved cashflow unavailable',
    'saved_result_does_not_match_live_game': 'Saved result occurrence differed',
    'saved_result_evidence_invalid': 'Saved result evidence could not be verified',
    'shootout_score_basis_unverified': 'Shootout scoring basis unverified',
    'outcome_period_unsupported': 'Settlement period unsupported',
    'outcome_line_settlement_unsupported': 'Settlement line unsupported',
    'outcome_market_unsupported': 'Settlement market unsupported',
}


def number(value):
    try:
        if value is None or isinstance(value, (float, bool)) or len(str(value)) > 100:
            return None
        return Fraction(value)
    except (ValueError, TypeError, ZeroDivisionError):
        return None


def ratio(numerator, denominator):
    return float(numerator / denominator) if denominator else None


def money(value):
    return paper.money(value) if value is not None else None


def effective_odds(ticket):
    if not ticket.cash or (receipt := ticket.returns.get('win')) is None or receipt <= ticket.cash:
        return None
    profit = receipt - ticket.cash
    return 100 * profit / ticket.cash if profit >= ticket.cash else -100 * ticket.cash / profit


@dataclass(frozen=True)
class Trade:
    id: str
    game: str
    target_at: datetime
    decision_at: datetime
    settled_at: datetime | None
    league: str
    terms: dict
    state: str
    settlement_reason: str | None
    cash: Fraction | None
    pnl: Fraction | None
    expected: Fraction | None
    probability: Fraction | None
    returns: dict

    @property
    def comparable(self):
        return self.state in RESOLVED and self.cash is not None and self.pnl is not None and self.expected is not None

    @property
    def binary(self):
        return self.state in ('win', 'loss') and self.probability is not None

    @property
    def occurrence(self):
        return self.game, self.target_at


def _positive(value):
    exact = number(value)
    return exact if exact is not None and exact > 0 else None


def _trade(row, terms):
    grade = ((row['result'] or {}).get('tickets') or {}).get(terms['id']) or {}
    probability = _positive(terms.get('probability'))
    if probability is not None and probability >= 1:
        probability = None
    return Trade(id=terms['id'], game=row['game_id'], target_at=row['target_at'], decision_at=row['decided_at'],
                 settled_at=row['settled_at'], league=row['league'] or 'Unknown', terms=terms,
                 state=grade.get('state') or 'pending', settlement_reason=grade.get('reason'),
                 cash=_positive(terms.get('cash_commitment_usd')),
                 pnl=number(grade.get('pnl_usd')), expected=number(grade.get('expected_usd')),
                 probability=probability,
                 returns={state: exact for state, value in (terms.get('returns') or {}).items()
                          if (exact := number(value)) is not None})


def _load(db, identity):
    campaign = next((item for item in paper_campaigns.index(db)
                     if item['id'] == identity and item.get('discoverable')), None)
    if campaign is None:
        raise workspace.UnknownSelection('Unknown scheduled experiment.')
    rows = db.execute('''SELECT d.game_id,d.schedule_id,d.target_at,d.decided_at,d.state,d.reason,
            d.payload->>'league' AS league,d.payload->'tickets' AS tickets,d.payload,
            grade.payload AS result,outcome.recorded_at AS settled_at
        FROM public.paper_first_decision d
        JOIN public.ev_experiment_game g ON g.id=d.game_id
        LEFT JOIN public.paper_first_decision_grade grade ON
          (grade.campaign_id,grade.game_id,grade.schedule_id,grade.target_at,COALESCE(grade.payload->>'result_head_id',grade.outcome_id))
          =(d.campaign_id,d.game_id,d.schedule_id,d.target_at,g.outcome_id)
        LEFT JOIN public.ev_experiment_record outcome ON outcome.id=grade.outcome_id
        WHERE d.campaign_id=%s
        ORDER BY d.target_at,d.game_id,d.schedule_id LIMIT %s''', (identity, MAX_DECISIONS + 1)).fetchall()
    if len(rows) > MAX_DECISIONS or sum(len(row['tickets'] or []) for row in rows) > MAX_TICKETS:
        return campaign, None, None
    trading = [row for row in rows if row['state'] == 'trade']
    paper_ledger._retained_trade_references(db, trading)
    return campaign, rows, [_trade(row, terms) for row in trading for terms in row['tickets'] or []]


def _ordered(tickets):
    return sorted(tickets, key=lambda item: (item.settled_at or item.target_at, item.game, item.target_at, item.id))


def _settlement_groups(tickets):
    return groupby(_ordered(tickets), key=lambda item: item.settled_at or item.target_at)


def _drawdown(tickets):
    peak = running = deepest = Fraction()
    for _, group in _settlement_groups(tickets):
        running += sum(item.pnl for item in group)
        peak = max(peak, running)
        deepest = max(deepest, peak - running)
    return deepest


def summarize(tickets):
    states = Counter(item.state for item in tickets)
    settled = [item for item in tickets if item.state in RESOLVED]
    comparable = [item for item in settled if item.comparable]
    binary = [item for item in comparable if item.binary]
    count = len(comparable)
    known_cash = [item.cash for item in tickets if item.cash is not None]
    cash = sum((item.cash for item in comparable), Fraction())
    actual = sum((item.pnl for item in comparable), Fraction())
    expected = sum((item.expected for item in comparable), Fraction())
    delta = actual - expected
    reasons = Counter(SETTLEMENT_REASONS.get(item.settlement_reason, 'Other recorded settlement issue')
                      for item in tickets if item.settlement_reason and not item.comparable and item.state != 'pending')
    return dict(recorded_trades=len(tickets), settled_trades=len(settled), comparable_trades=count,
                cash_missing_trades=len(tickets) - len(known_cash), pending_trades=states['pending'],
                unresolved_trades=len(tickets) - len(settled) - states['pending'],
                wins=states['win'], losses=states['loss'], pushes=states['push'], voids=states['void'],
                settlement_reasons=dict(sorted(reasons.items())),
                traded_games=len({item.game for item in tickets}), settled_games=len({item.game for item in settled}),
                committed_usd=money(sum(known_cash, Fraction())) if known_cash else None,
                comparable_stake_usd=money(cash) if count else None,
                actual_pnl_usd=money(actual) if count else None, expected_pnl_usd=money(expected) if count else None,
                pnl_delta_usd=money(delta) if count else None, actual_roi=ratio(actual, cash),
                expected_roi=ratio(expected, cash), roi_delta=ratio(delta, cash),
                actual_win_rate=ratio(sum(item.state == 'win' for item in binary), len(binary)),
                expected_win_rate=ratio(sum((item.probability for item in binary), Fraction()), len(binary)),
                win_rate_trades=len(binary), max_drawdown_usd=money(_drawdown(comparable)) if count else None,
                average_actual_profit_usd=money(actual / count) if count else None,
                average_expected_profit_usd=money(expected / count) if count else None)


def _participation(rows, tickets):
    by_game = defaultdict(set)
    qualifying = set()
    for row in rows:
        game_id = row['game_id']
        evaluation = paper_ledger.decision_evaluation(row)
        by_game[game_id].add(evaluation)
        window = ((row.get('payload') or {}).get('window_evidence') or {}).get('assessment') or {}
        if evaluation == 'trade' or window.get('state') == 'observed' and window.get('qualified', 0) > 0:
            qualifying.add(game_id)
    priority = ('trade', 'verified_pass', 'unevaluated', 'excluded')
    states = Counter(next(state for state in priority if state in values) for values in by_game.values())
    return dict(coverage='retained_campaign_decisions', recorded_decisions=len(rows),
                decision_games=len(by_game), scheduled_games=None, eligible_games=None,
                evaluated_games=states['trade'] + states['verified_pass'], qualifying_games=None,
                screened_qualifying_games=len(qualifying), excluded_games=states['excluded'],
                traded_games=states['trade'], verified_passes=states['verified_pass'], unevaluated_games=states['unevaluated'],
                awaiting_decisions=None, settled_games=len({item.game for item in tickets if item.state in RESOLVED}))


def _bounded_series(points):
    if len(points) <= MAX_SERIES_POINTS:
        return points
    last = len(points) - 1
    return [points[index * last // (MAX_SERIES_POINTS - 1)] for index in range(MAX_SERIES_POINTS)]


def _series(tickets):
    trade, game, date = [], {}, {}
    actual = expected = peak = Fraction()
    count = 0
    for at, tied in _settlement_groups(item for item in tickets if item.comparable):
        group = list(tied)
        count += len(group)
        actual += sum(item.pnl for item in group)
        expected += sum(item.expected for item in group)
        peak = max(peak, actual)
        point = dict(label=str(count), at=at.isoformat(), trades=count, actual_pnl_usd=money(actual),
                     expected_pnl_usd=money(expected), drawdown_usd=money(peak - actual))
        trade.append(point)
        local_date = at.astimezone(EASTERN).date().isoformat()
        for game_id in sorted({item.game for item in group}):
            game[game_id, at] = dict(point, label=str(len(game) + 1))
        date[local_date] = dict(point, label=local_date)
    return dict(trade=_bounded_series(trade), game=_bounded_series(list(game.values())),
                date=_bounded_series(list(date.values())))


def _bucket(value, thresholds, labels):
    if value is None:
        return 'Unknown'
    return next((label for threshold, label in zip(thresholds, labels) if value < threshold), labels[-1])


def _american(value):
    return _bucket(value, (-200, 0, 200), ('Below −200', '−200 to −100', '+100 to +199', '+200 or longer'))


def _depth(item):
    return number((item.terms.get('evidence') or {}).get('posted_purchase_depth_usd'))


def _decimal_odds(value):
    odds = number(value)
    if odds is None or -100 < odds < 100:
        return None
    return 1 + (odds / 100 if odds > 0 else -100 / odds)


def _lead_time(item):
    return (item.target_at + timedelta(minutes=10) - item.decision_at).total_seconds()


def _distribution(values, count, unit):
    present = [value for value in values if value is not None]
    return dict(n=len(present), missing=count-len(present), unit=unit,
                min=float(min(present)) if present else None, max=float(max(present)) if present else None,
                median=float(median(present)) if present else None,
                mean=float(sum(present)/len(present)) if present else None)


def _exact_settled_pnl(ticket):
    receipt = ticket.returns.get(ticket.state)
    if receipt is not None and receipt >= 0:
        pnl = receipt - ticket.cash
        if money(pnl) == money(ticket.pnl):
            return pnl
    return None


def _descriptive(tickets):
    count = len(tickets)
    comparable = [item for item in tickets if item.comparable]
    settlements = [(item, _exact_settled_pnl(item)) for item in comparable]
    populations = (
        ('posted_decimal_odds', (_decimal_odds(item.terms.get('posted_odds')) for item in tickets), count, 'decimal_multiplier'),
        ('fair_probability', (item.probability for item in tickets), count, 'ratio'),
        ('recorded_ev', (number(item.terms.get('ev')) for item in tickets), count, 'ratio'),
        ('stake', (item.cash for item in tickets), count, 'usd'),
        ('net_win_receipt', (item.returns.get('win') for item in tickets), count, 'usd'),
        ('realized_return', (pnl/item.cash for item, pnl in settlements if pnl is not None),
         len(comparable), 'ratio'),
        ('observed_liquidity', (_depth(item) for item in tickets), count, 'usd'),
        ('lead_time', (_lead_time(item) for item in tickets), count, 'seconds'),
    )
    per_game = defaultdict(list)
    for item, pnl in settlements:
        per_game[item.occurrence].append((pnl, item.cash))
    game_roi = [sum(pnl for pnl, _ in group) / sum(cash for _, cash in group)
                for group in per_game.values() if all(pnl is not None for pnl, _ in group)]
    return dict(weighting='trade_weighted', distributions={key:_distribution(values, size, unit)
                for key, values, size, unit in populations},
                game_weighted_realized_roi=_distribution(game_roi, len(per_game), 'ratio'))


def _dimensions(item):
    terms = item.terms
    reference = terms.get('reference_math') or {}
    return dict(league=item.league, venue=terms.get('venue') or 'Unknown', market_type=terms.get('family') or 'Unknown',
                reference=reference.get('book') or 'Unknown',
                ev=_bucket(number(terms.get('ev')), (0, Fraction(3, 100), Fraction(5, 100)),
                           ('Below 0%', '0 to <3%', '3 to <5%', '5% and above')),
                posted_odds=_american(number(terms.get('posted_odds'))), effective_odds=_american(effective_odds(item)),
                probability=_bucket(item.probability, (Fraction(1, 4), Fraction(1, 2), Fraction(3, 4)),
                                    ('Below 25%', '25 to <50%', '50 to <75%', '75% and above')),
                liquidity=_bucket(_depth(item), (25, 100, 500), ('Below $25', '$25 to <$100', '$100 to <$500', '$500 and above')),
                lead_time=_bucket(_lead_time(item),
                                  (0, 60, 300, 600), ('After start', 'Under 1 min', '1 to <5 min', '5 to <10 min', '10 min or more')),
                date=(item.target_at + timedelta(minutes=10)).astimezone(EASTERN).date().isoformat())


def _segments(tickets):
    dimensions = defaultdict(lambda: defaultdict(list))
    for item in tickets:
        for dimension, key in _dimensions(item).items():
            dimensions[dimension][key].append(item)
    return {dimension: [dict(key=key, **summarize(items)) for key, items in sorted(values.items())]
            for dimension, values in dimensions.items()}


def _market_witnesses(db, tickets, now):
    bound = [item for item in sorted(tickets, key=lambda item: (item.target_at, item.id), reverse=True)
             if all(item.terms.get(key) for key in ('contract_id', 'market_id', 'frozen_quote_id'))
             and item.target_at + timedelta(minutes=10) <= now]
    selected = bound[:MAX_MARKET_TRADES]
    if not selected:
        return 0, 0, ()
    keys = ([item.id for item in selected], [item.terms['contract_id'] for item in selected],
            [item.terms['market_id'] for item in selected], [item.terms['frozen_quote_id'] for item in selected],
            [item.target_at + timedelta(minutes=10) for item in selected], [item.decision_at for item in selected])
    rows = db.execute('''SELECT t.ticket_id,t.kickoff,t.decided_at,
            entry.payload->'reference' AS reference,
            late.created_at,late.probability,late.source_at,late.received_at
        FROM unnest(%s::text[],%s::text[],%s::text[],%s::text[],%s::timestamptz[],%s::timestamptz[])
             AS t(ticket_id,offer_id,market_id,revision,kickoff,decided_at)
        LEFT JOIN public.native_trading_snapshot entry ON entry.id=t.revision AND entry.offer_id=t.offer_id
          AND entry.payload#>>'{row,market_id}'=t.market_id
        LEFT JOIN LATERAL (
          SELECT s.created_at,s.payload#>>'{row,posted,native_price_probability}' AS probability,
                 s.payload#>>'{row,times,source_at}' AS source_at,
                 s.payload#>>'{row,times,received_at}' AS received_at
          FROM public.native_trading_snapshot s
          WHERE s.offer_id=t.offer_id AND s.created_at>=t.kickoff-%s::interval AND s.created_at<t.kickoff
            AND s.created_at>t.decided_at AND s.payload#>>'{row,market_id}'=t.market_id
            AND (s.payload#>>'{row,kickoff}')::timestamptz=t.kickoff
            AND s.payload#>>'{book,reason}' IS NULL AND s.payload#>>'{row,posted,native_price_probability}' IS NOT NULL
          ORDER BY s.created_at DESC,s.id LIMIT %s
        ) late ON true''', (*keys, LATE_QUOTE_WINDOW, MARKET_REVISION_LIMIT)).fetchall()
    return len(selected), len(bound), rows


def _retained_observation(row):
    probability = number(row['probability'])
    if probability is None or not 0 < probability < 1:
        return None
    try:
        received = stamp(row['received_at'])
        observed = stamp(row['source_at']) if row['source_at'] else received
    except (TypeError, ValueError, AttributeError, OverflowError):
        return None
    if (max(row['decided_at'], row['kickoff'] - LATE_QUOTE_WINDOW) < observed
            <= received <= row['created_at'] < row['kickoff']):
        return observed, row['created_at'], probability
    return None


def _market_behavior(db, tickets, now):
    depths = [depth for item in tickets if (depth := _depth(item)) is not None and depth >= 0]
    checked, bound, rows = _market_witnesses(db, tickets, now)
    ticket_by_id = {item.id: item for item in tickets}
    latest, spreads = {}, {}
    for row in rows:
        identity = row['ticket_id']
        ticket = ticket_by_id[identity]
        reference = row['reference'] or {}
        if identity not in spreads and ticket.probability is not None and number(reference.get('probability')) == ticket.probability:
            inputs = [value for text in (reference.get('candidate_probabilities') or {}).values()
                      if (value := number(text)) is not None and 0 < value < 1]
            if len(inputs) >= 2:
                spreads[identity] = max(inputs) - min(inputs)
        if (observation := _retained_observation(row)) is not None:
            clock, seen_at, probability = observation
            previous = latest.get(identity)
            if previous is None or (clock, seen_at) > previous[:2]:
                latest[identity] = (clock, seen_at, {probability})
            elif (clock, seen_at) == previous[:2]:
                previous[2].add(probability)
    movement = []
    for identity, (_, _, prices) in latest.items():
        entry = number((ticket_by_id[identity].terms.get('evidence') or {}).get('posted_probability'))
        if len(prices) == 1 and entry is not None and 0 < entry < 1:
            closing_price, = prices
            movement.append(closing_price / entry - 1)
    closing = (dict(state='available', n=len(movement), checked=checked, bound=bound,
                    median_before_fee_clv=float(median(movement)), share_positive=ratio(sum(value > 0 for value in movement), len(movement)),
                    window_seconds=int(LATE_QUOTE_WINDOW.total_seconds()),
                    assumption='Latest qualifying retained same-venue ask during the last two minutes, before fees.')
               if movement else unavailable('No qualifying same-venue pre-start price was retained for the checked trades.',
                                            n=0, checked=checked, bound=bound))
    agreement = (dict(state='available', n=len(spreads), median_probability_span=float(median(spreads.values())))
                 if spreads else unavailable('No per-book comparison was retained for the checked entries.', n=0))
    available = bool(depths or movement or spreads)
    return dict(state='available' if available else 'unavailable',
                reason=None if available else 'The selected trades do not carry the required market behavior evidence.',
                entry_liquidity_n=len(depths), entry_liquidity_median_usd=money(median(depths)) if depths else None,
                closing_line_value=closing, reference_agreement=agreement,
                price_persistence=unavailable('The ledger cannot establish continuous observation of the quoted price.'))


def _selection(item):
    return (item.occurrence, *(item.terms.get(key) for key in ('family', 'period', 'side', 'line')))


def _assessment(summary, result):
    if summary['comparable_trades'] == 0:
        return dict(state='insufficient_evidence', text='No settled trade has both a saved paper result and expectation.')
    if result['state'] == 'available':
        within = Fraction(result['lower_usd']) <= Fraction(summary['actual_pnl_usd']) <= Fraction(result['upper_usd'])
        interval = 'inside' if within else 'outside'
        return dict(state='model_comparison', text=f'Actual P&L is {interval} the 95% model prediction interval.')
    return dict(state='descriptive', text='A prediction interval is unavailable for these trades.')


def _campaign(campaign, now):
    since = campaign.get('prospective_start_at')
    end_day = workspace.game_day(campaign['end_date'])
    end = datetime.combine(datetime.fromisoformat(end_day).date() + timedelta(days=1), time.min, EASTERN)
    if (retirement := campaign.get('retirement')) is not None:
        end = min(end, stamp(retirement['cutoff_at']))
    return {**campaign, 'duration_days': max(0.0, (min(now, end) - stamp(since)).total_seconds() / 86400) if since else None}


def _population_id(identity, rows, tickets):
    return hashed([identity, [[row['game_id'], row['schedule_id'], row['target_at'].isoformat(),
                   row['decided_at'].isoformat(), row['state'], row['reason'],
                   row['result'], row['settled_at'].isoformat() if row['settled_at'] else None] for row in rows],
                   [[item.id, item.terms] for item in tickets]])


def read(db, identity):
    campaign, rows, tickets = _load(db, identity)
    now = experiment.utc()
    result = dict(version=VERSION, calculated_at=now.isoformat(), campaign=_campaign(campaign, now))
    if rows is None:
        return dict(result, **unavailable('The retained campaign exceeds the interactive analysis limit.'))
    population = _population_id(identity, rows, tickets)
    summary = summarize(tickets)
    models = analyze(tickets, population)
    return dict(result, state='available', population_id=population, summary=summary,
                participation=_participation(rows, tickets), series=_series(tickets),
                assessment=_assessment(summary, models['predictive']),
                analysis=dict(models, descriptive=_descriptive(tickets), segments=_segments(tickets),
                              market_behavior=_market_behavior(db, tickets, now)))


def compare(db, left, right):
    left_campaign, left_rows, left_tickets = _load(db, left)
    right_campaign, right_rows, right_tickets = _load(db, right)
    response = dict(version=VERSION, calculated_at=experiment.utc().isoformat(),
                    left=dict(campaign=left_campaign), right=dict(campaign=right_campaign))
    if left_tickets is None or right_tickets is None:
        return dict(response, **unavailable('At least one campaign exceeds the interactive analysis limit.'))
    left_games = {item.occurrence for item in left_tickets}
    right_games = {item.occurrence for item in right_tickets}
    left_settled = {item.occurrence for item in left_tickets if item.comparable}
    right_settled = {item.occurrence for item in right_tickets if item.comparable}
    matched = left_settled & right_settled
    shared_games = len({game for game, _ in left_games & right_games})
    shared_selections = len({_selection(item) for item in left_tickets} & {_selection(item) for item in right_tickets})
    left_matched = summarize([item for item in left_tickets if item.comparable and item.occurrence in matched])
    right_matched = summarize([item for item in right_tickets if item.comparable and item.occurrence in matched])
    response['left'].update(summary=summarize(left_tickets), matched=left_matched)
    response['right'].update(summary=summarize(right_tickets), matched=right_matched)
    for side, rows, tickets in (('left', left_rows, left_tickets), ('right', right_rows, right_tickets)):
        campaign = response[side]['campaign']
        population = _population_id(campaign['id'], rows, tickets)
        models = analyze(tickets, population)
        response[side].update(participation=_participation(rows, tickets), population_id=population,
                              evidence={key: models[key] for key in ('model_version', 'calibration', 'frequentist', 'bayesian')})
    return dict(response, state='available', overlap=dict(traded_games=shared_games, shared_games=shared_games,
                shared_selections=shared_selections, comparable_games=len({game for game, _ in matched}),
                comparable_occurrences=len(matched), reason='Shared games and selections can produce dependent results.'),
                comparison_kind='descriptive_same_game_portfolios',
                matched_roi_delta=left_matched['actual_roi'] - right_matched['actual_roi'] if matched else None,
                inference=unavailable('Campaigns may share outcomes. Comparing these portfolios does not establish independent evidence.'))
