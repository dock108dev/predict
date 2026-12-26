"""Model sporting outcomes from frozen paper fills. Never dispatch a request."""
from collections import Counter
from fractions import Fraction as F

from psycopg.types.json import Jsonb

from app.comparison import main_risk, net_win
from app.comparison.pregame_valuation import decimal_display
from app.comparison.event_links import provider_key
from app.storage.store import encoded, hashed, stamp
from . import experiment, paper_scoring, records, result_scope


def _occurrence(original):
    link, row = original['game_link'], original['row']
    roles = link['roles']
    if (link['status'] != 'matched' or not link['sgo_event_id'] or not roles['home']
            or not roles['away'] or roles['home'] == roles['away'] or row['league'] not in paper_scoring.SPORT_SCORING):
        raise ValueError('unverified_game')
    return dict(provider='sportsgameodds', source_event_id=link['sgo_event_id'],
                starts_at=stamp(link['sgo_start']).isoformat(), league=row['league'],
                home=roles['home'], away=roles['away'])


def _bind(db, row, event):
    # A result may arrive without any previous Data or legacy paper ticket.
    # Share a matching schedule, or retain this occurrence without changing
    # another game's live schedule when a provider reschedules its event.
    game = db.execute("""SELECT id,event,schedule_id FROM public.ev_experiment_game
        WHERE provider='sportsgameodds' AND source_event_id=%s""", (event['source_event_id'],)).fetchone()
    if game:
        if game['id'] != experiment._game_identity(event):
            raise ValueError('provider_roles_changed')
        if result_scope.occurrence(event) == result_scope.occurrence(game['event']):
            return game['id'], game['schedule_id']
    identity = provider_key(event['provider'], dict(event, id=event['source_event_id'], competition=event['league']))
    frozen = dict(event, event_id=hashed(identity), title=row['original']['row']['game'])
    tracked = game and dict(game_id=game['id'], tracked_schedule_id=game['schedule_id'], tracked_state=None)
    return experiment.record_board_schedule(db, frozen, tracked, at=row['finished_at'])


def _cashflows(execution):
    """Check the exact stored net returns. Never reconstruct a fee or reprice a bet."""
    depth = execution['liquidity']
    cost = F(depth['modeled_stake_usd'])
    probability = F(execution['reference']['probability'])
    flows = depth['modeled_cashflows']
    win, loss = (F(flows[k]['net_profit_usd']) for k in ('win', 'loss'))
    expected = probability * win + (1-probability) * loss
    if depth.get('version') == main_risk.VERSION:
        valid = (depth.get('paper_policy') == main_risk.POLICY and main_risk.valid_terms(depth)
                 and win == F(depth['modeled_win_profit_usd']) and loss == F(depth['modeled_loss_usd']))
    else:
        valid = win >= net_win.TARGET
    if (depth['cashflow_scope'] != 'completed_full_game' or set(flows) != {'win', 'loss'}
            or not 0 < probability < 1 or cost <= 0 or loss != -cost or not valid
            or expected != F(depth['modeled_expected_profit_usd']) or expected != cost * F(depth['modeled_net_ev'])):
        raise ValueError('inconsistent_frozen_cashflows')
    return dict(win=win, loss=loss, expected=expected, cost=cost)


def _score(row, event, outcome, data):
    roles, names = paper_scoring.native_game(event, None)
    evidence = paper_scoring.sgo_evidence({}, event, roles, outcome['id'], data, outcome['recorded_at'].isoformat())
    if not evidence or outcome['kind'] != 'outcome' or outcome['game_id'] != row['game_id']:
        return dict(state='unresolved', reason='saved_result_does_not_match_live_game')
    if event['league'] == 'NHL' and evidence['state'] == 'final':
        # New outcome records carry the official shootout basis directly.
        # Do not read archival files under the publication lock.
        evidence['nhl_scoring'] = paper_scoring.nhl_result_scoring(event, evidence, data, lambda _: ())
    result = paper_scoring.game_result(roles, names, [evidence])
    proof = dict(outcome_id=outcome['id'], observed_at=result['observed_at'],
                 home_score=result['home_score'], away_score=result['away_score'])
    if result['state'] != 'final':
        state = {'cancelled': 'void', 'pending': 'pending'}.get(result['state'], 'unresolved')
        if evidence['state'] == 'unresolved' and data['source_result'].get('reason') == 'sporting_result_not_final':
            return dict(proof, state='pending', reason='sporting_result_not_final')
        return dict(proof, state=state, reason=result['reason'])
    ticket = row['original']['row']
    family, side = ticket['family'], ticket['side']
    if side not in (('over', 'under') if family == 'total' else ('home', 'away')):
        return dict(proof, state='unresolved', reason='saved_scoring_terms_unavailable')
    identity = dict(family=family, outcome=side, period=ticket['period'], line=ticket['line'])
    winner, reason, basis = paper_scoring.score_selection(identity, event['league'], result)
    if reason:
        state = 'push' if reason == 'tie_or_push_outside_decisive_conditioning' else 'unresolved'
        return dict(proof, state=state, reason=reason)
    state = 'win' if winner == side else 'loss'
    cash = _cashflows(row['execution'])
    return dict(proof, state=state, reason='retained_final_score', basis=basis,
                staked_usd=str(cash['cost']), expected_usd=str(cash['expected']), pnl_usd=str(cash[state]))


def _grade(db, row, event):
    outcome_id, value = result_scope.retained_outcome_value(db, event, row['head'])
    if not outcome_id:
        return dict(state='unresolved', reason=result_scope.CHANGED)
    outcome = experiment._closure(db, [outcome_id])[outcome_id]
    return _score(row, event, outcome, value['data'])


def _publish(db, row):
    try:
        event = _occurrence(row['original'])
        if not row['game_id']:
            _cashflows(row['execution'])
            game_id, schedule_id = _bind(db, row, event)
            db.execute("""UPDATE public.verified_paper_attempt SET game_id=%s,schedule_id=%s
                WHERE observation_id=%s""", (game_id, schedule_id, row['observation_id']))
            # Shared task admission also checks the exact schedule and Stop
            # adjacent to dispatch. Reconciliation recovers a lost wake.
            result_scope.schedule(db, game_id)
            return 1
        grade = _grade(db, row, event)
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError) as error:
        if records._retention_failure(error):
            raise
        grade = dict(state='unresolved', reason='saved_result_evidence_invalid')
    grade['result_head_id'] = row['head']
    experiment._storage_runway(db, len(encoded(grade)))
    return db.execute("""UPDATE public.verified_paper_attempt SET grade=%s
        WHERE observation_id=%s""", (Jsonb(grade), row['observation_id'])).rowcount


def grade_batch(db, *, limit=8):
    """Bind new fills and revise grades only on a new result head, even after Stop."""
    candidates = db.execute("""SELECT a.observation_id FROM public.verified_paper_attempt a
        LEFT JOIN public.ev_experiment_game g ON g.id=a.game_id
        WHERE a.status='filled' AND ((a.game_id IS NULL AND a.grade IS NULL)
            OR g.outcome_id IS DISTINCT FROM (a.grade->>'result_head_id'))
        ORDER BY a.observation_id LIMIT %s""", (limit,)).fetchall()
    changed = 0
    for candidate in candidates:
        with db.transaction():
            if not all(db.execute('SELECT pg_try_advisory_xact_lock(%s) AS held', (lock,)).fetchone()['held']
                       for lock in (records.CURRENT_LOCK, records.LOCK, experiment.LOCK)):
                break
            row = db.execute("""SELECT a.observation_id,a.finished_at,a.game_id,a.execution,o.original,
                    g.outcome_id AS head FROM public.verified_paper_attempt a
                JOIN public.availability_observation o ON o.id=a.observation_id AND o.run_id=a.run_id
                LEFT JOIN public.ev_experiment_game g ON g.id=a.game_id
                WHERE a.observation_id=%s AND a.status='filled'
                  AND ((a.game_id IS NULL AND a.grade IS NULL)
                    OR g.outcome_id IS DISTINCT FROM (a.grade->>'result_head_id'))
                FOR UPDATE OF a SKIP LOCKED""", (candidate['observation_id'],)).fetchone()
            if row:
                changed += _publish(db, row)
    return changed


class Totals:
    """Single-pass coverage and return comparison over the same decisive grades."""
    def __init__(self):
        self.venues = {name: Counter() for name in ('kalshi', 'polymarket_us')}

    def add(self, row):
        counts = self.venues[row['venue']]
        counts['attempts'] += 1
        if row['status'] != 'filled':
            return
        counts['filled'] += 1
        grade = row['grade'] or {}
        state = grade.get('state', 'pending')
        key = {'win': 'wins', 'loss': 'losses', 'push': 'pushes', 'void': 'voids', 'pending': 'pending'}
        if state in ('win', 'loss'):
            try:
                stake, expected, pnl = (F(grade[k]) for k in ('staked_usd', 'expected_usd', 'pnl_usd'))
                if stake <= 0 or not grade.get('outcome_id'):
                    raise ValueError('grade_without_matching_evidence')
            except (KeyError, ValueError, TypeError, ArithmeticError):
                state = 'unresolved'
            else:
                counts['graded'] += 1
                counts['stake'] += stake
                counts['expected'] += expected
                counts['pnl'] += pnl
        counts[key.get(state, 'unresolved')] += 1

    @staticmethod
    def _report(counts):
        values = {key: counts[key] for key in ('attempts', 'filled', 'wins', 'losses', 'pushes',
                                               'voids', 'pending', 'unresolved', 'graded')}
        cost = counts['stake']
        return dict(values, staked_usd=decimal_display(cost, 4) if cost else None,
                    expected_usd=decimal_display(counts['expected'], 4) if cost else None,
                    pnl_usd=decimal_display(counts['pnl'], 4) if cost else None,
                    difference_usd=decimal_display(counts['pnl'] - counts['expected'], 4) if cost else None,
                    expected_roi=decimal_display(counts['expected']/cost, 6) if cost else None,
                    actual_roi=decimal_display(counts['pnl']/cost, 6) if cost else None)

    def summary(self):
        # Counter addition discards negative balances. update preserves losses.
        total = Counter()
        for counts in self.venues.values():
            total.update(counts)
        return {key: self._report(counts) for key, counts in dict(self.venues, overall=total).items()}


def summary(rows):
    totals = Totals()
    for row in rows:
        totals.add(row)
    return totals.summary()
