from dataclasses import replace
from datetime import datetime, timedelta, timezone
from fractions import Fraction

import pytest

from app.research import experiment_analytics as analytics
from app.research import experiment_models as models
from app.research.paper import money


T0 = datetime(2026, 12, 8, 23, 50, tzinfo=timezone.utc)


def ticket(index, *, state='win', p='1/2', cash='10', win='20', loss='0', game=None,
           time_index=None, expected=None, returns=None):
    game = str(index) if game is None else game
    time_index = index if time_index is None else time_index
    at = T0 + timedelta(hours=time_index)
    explicit_returns = returns if returns is not None else dict(win=win, loss=loss)
    modeled = (Fraction(win)*Fraction(p) + Fraction(loss)*(1-Fraction(p)) - Fraction(cash))
    grades = ({'ticket-' + str(index): dict(state=state, pnl_usd=money(Fraction(explicit_returns[state])-Fraction(cash)),
                                            expected_usd=expected or money(modeled))}
              if state in explicit_returns else {})
    row = dict(game_id=game, target_at=at, decided_at=at+timedelta(seconds=2), league='NHL',
               settled_at=at+timedelta(hours=2) if grades else None, result=dict(tickets=grades))
    return analytics._trade(row, dict(id='ticket-' + str(index), cash_commitment_usd=cash,
                            probability=p, returns=explicit_returns, venue='novig', family='moneyline', period='full_game',
                            side='home', posted_odds='+120', reference_math=dict(book='fanduel'),
                            evidence=dict(posted_purchase_depth_usd='34/3')))


def test_ledger_population_and_settlement_series_are_reconciled_to_grade_cents():
    win = ticket(0, p='2/5', cash='21/10', win='71/10')
    loss = ticket(1, state='loss', p='2/3', cash='15/2', win='12')
    pending = ticket(2, state='pending', p='9/10', cash='500', win='2500')
    push = ticket(3, state='push', p='1/2', cash='8', win='16', returns=dict(win='16', loss='0', push='8'))
    void = ticket(4, state='void', cash='4', win='8', returns=dict(win='8', loss='0', void='4'))
    summary = analytics.summarize([pending, win, loss, push, void])
    assert summary['recorded_trades'] == 5
    assert summary['settled_trades'] == summary['comparable_trades'] == 4
    assert summary['pending_trades'] == summary['wins'] == summary['losses'] == summary['pushes'] == summary['voids'] == 1
    assert summary['committed_usd'] == '521.60'
    assert summary['comparable_stake_usd'] == '21.60'
    assert summary['actual_pnl_usd'] == '-2.50'
    assert summary['expected_pnl_usd'] == '1.24'
    assert summary['actual_roi'] == pytest.approx(-2.50/21.60)
    assert summary['expected_roi'] == pytest.approx(1.24/21.60)
    assert summary['max_drawdown_usd'] == '7.50'
    assert summary['actual_win_rate'] == 0.5
    assert summary['expected_win_rate'] == pytest.approx((2/5+2/3)/2)
    for view in analytics._series([pending, win, loss, push, void]).values():
        assert view[-1]['trades'] == 4
        assert view[-1]['actual_pnl_usd'] == summary['actual_pnl_usd']
        assert view[-1]['expected_pnl_usd'] == summary['expected_pnl_usd']
    analyses = models.analyze([pending, win, loss, push, void], 'with-push-and-void')
    assert analyses['predictive']['state'] == 'unavailable'
    assert analyses['calibration']['n'] == 2


def test_predictive_enumerates_unequal_odds_stakes_and_discrete_ties():
    one = ticket(0, p='1/4', cash='10', win='40')
    two = ticket(1, p='2/3', cash='20', win='30', state='loss')
    result = models.analyze([one,two], 'enumerated')['predictive']
    # Known support: -30 (1/4), 0 (1/2), +10 (1/12), +40 (1/6).
    assert result['method'] == 'exact_enumeration'
    assert (result['lower_usd'], result['median_usd'], result['upper_usd']) == ('-30.00', '0.00', '40.00')
    assert result['profit_probability'] == pytest.approx(1/4)
    assert result['actual_percentile_lower'] == pytest.approx(3/4)
    assert result['actual_percentile_upper'] == pytest.approx(5/6)
    assert result['modeled_mean_usd'] == pytest.approx(0)
    assert result['standard_deviation_usd'] == pytest.approx((12.5*40)**0.5)
    assert sum(bin['probability'] for bin in result['histogram']) == pytest.approx(1)


def test_exact_quantile_preserves_mass_at_the_threshold():
    values = [ticket(0, p='3/4', cash='10', win='20'), ticket(1, p='9/10', cash='12', win='37')]
    result = models.analyze(values, 'exact-percentile-boundary')['predictive']
    assert result['method'] == 'exact_enumeration'
    assert result['lower_usd'] == '-22.00'


def test_drawdown_does_not_invent_a_price_path_within_one_settlement_instant():
    loss = ticket(0, state='loss', game='a', time_index=0)
    win = ticket(1, game='b', time_index=0)
    assert analytics.summarize([loss, win])['max_drawdown_usd'] == '0.00'
    assert [p['actual_pnl_usd'] for p in analytics._series([loss, win])['trade']] == ['0.00']


def test_dependency_and_inconsistent_contracts_do_not_generate_inference():
    one, two = ticket(0), ticket(1, game='0', time_index=0)
    dependent = models.analyze([one, two], 'same-game')
    assert all(dependent[method]['state'] == 'unavailable' for method in ('predictive','bayesian','frequentist','maturity'))
    assert dependent['calibration']['n'] == 1
    inconsistent = models.analyze([ticket(0, expected='999.00')], 'mismatch')
    assert inconsistent['predictive']['state'] == 'unavailable'
    assert 'do not reproduce' in inconsistent['predictive']['reason']


def test_sequential_read_waits_for_the_earlier_unpaired_decision():
    first = ticket(0, state='pending')
    second = ticket(1)
    result = models.analyze([first, second], 'gap')
    assert result['predictive']['state'] == 'available'
    assert result['frequentist']['state'] == 'unavailable'
    assert 'gap' in result['frequentist']['reason']
    result = models.analyze([ticket(0), second], 'without-gap')
    assert result['frequentist']['state'] == 'available'
    assert result['frequentist']['roi_lower'] <= 0 <= result['frequentist']['roi_upper']


def test_sequential_read_uses_commit_order_when_pregame_targets_overlap():
    settled = ticket(0)
    pending = ticket(1, state='pending')
    settled = replace(settled, decision_at=pending.decision_at + timedelta(seconds=25))
    assert settled.target_at < pending.target_at
    result = models.analyze([settled, pending], 'reversed-target-order')
    assert result['frequentist']['state'] == 'unavailable'
    assert 'gap' in result['frequentist']['reason']


def test_calibration_scores_and_maturity_identify_weighted_sample():
    values = [ticket(0, p='1/4', cash='10', win='40'), ticket(1, state='loss', p='3/4', cash='30', win='40')]
    result = models.analyze(values, 'weights')
    assert result['calibration']['brier_score'] == pytest.approx(0.75**2)
    assert result['calibration']['log_loss'] == pytest.approx(1.38629436112)
    assert result['maturity']['effective_game_count'] == pytest.approx(1.6)
    assert [scenario['effect_roi'] for scenario in result['maturity']['planning']] == [0.01,0.03,0.05]
    assert result['maturity']['planning'][0]['required_games'] > result['maturity']['planning'][-1]['required_games']


def test_descriptive_sample_labels_exclude_pending_from_realized_returns():
    values = [ticket(0, cash='15', win='20'),ticket(1, state='pending',cash='100')]
    result = analytics._descriptive(values)
    assert result['weighting'] == 'trade_weighted'
    assert result['distributions']['posted_decimal_odds']['mean'] == 2.2
    assert result['distributions']['stake']['median'] == 57.5
    assert result['distributions']['recorded_ev']['missing'] == 2
    assert result['distributions']['realized_return']['n'] == 1
    assert result['game_weighted_realized_roi']['mean'] == pytest.approx(1/3)


def test_settled_returns_use_exact_cash_flows_reconciled_to_the_grade():
    full_loss = ticket(0, state='loss', cash='20.236')
    partial_loss = ticket(1, state='loss', cash='20.236', loss='1')
    missing_terms = replace(ticket(2), returns={})
    conflicts_with_grade = replace(ticket(3), pnl=Fraction(11))

    result = analytics._descriptive([full_loss, partial_loss, missing_terms, conflicts_with_grade])
    returns = result['distributions']['realized_return']
    assert full_loss.pnl == Fraction('-20.24')
    assert returns['min'] == -1
    assert returns['max'] == pytest.approx(1/20.236 - 1)
    assert (returns['n'], returns['missing']) == (2, 2)
    assert result['game_weighted_realized_roi'] == returns
    assert analytics.summarize([full_loss])['actual_pnl_usd'] == '-20.24'


def test_posterior_direction_changes_and_prior_changes_interval():
    neutral = [ticket(index, state='win' if index % 2 else 'loss') for index in range(16)]
    all_wins = [ticket(index) for index in range(16)]
    all_losses = [ticket(index, state='loss') for index in range(16)]
    base, positive, negative = [models.analyze(values, seed)['bayesian']['priors'] for values, seed in
                               ((neutral, 'balanced'), (all_wins, 'positive'), (all_losses, 'negative'))]
    assert all(prior['mean_roi'] == pytest.approx(0, abs=1e-12) for prior in base)
    assert all(prior['probability_positive_roi'] == pytest.approx(0.5, abs=1e-10) for prior in base)
    assert all(0.8 < prior['probability_positive_roi'] <= 1 for prior in positive)
    assert all(0 <= prior['probability_positive_roi'] < 0.2 for prior in negative)
    assert positive[-1]['mean_roi'] < positive[-2]['mean_roi']
    assert positive[-1]['roi_upper'] - positive[-1]['roi_lower'] < positive[-2]['roi_upper'] - positive[-2]['roi_lower']


def test_seeded_model_reproduces_and_matches_known_profit_probability():
    values = [ticket(index, p='1/2') for index in range(13)]
    validated, reason = models._verified_binary(values)
    assert reason is None
    result = models._predictive(validated, 'repeatable')
    assert result == models._predictive(validated, 'repeatable')
    assert result['method'] == 'seeded_monte_carlo' and result['draws'] == models.DRAWS
    assert result['profit_probability'] == pytest.approx(0.5, abs=result['probability_error_95'])
    assert result['actual_percentile_upper'] == pytest.approx(1)


def test_games_are_not_counted_as_passes_when_evidence_fails():
    at = T0.isoformat()
    assessment = dict(state='observed', matched=6, with_reference=2, main=1, qualified=0)
    evidence = dict(checked_at=at, assessment=assessment, reasons={'ev_below_minimum':{'count':1}})
    def closed(game, window):
        return dict(game_id=game, state='pass', reason='pregame_window_closed_without_trade',
                    payload={'window_evidence':window})
    rows = [closed('one', evidence), dict(game_id='one',state='trade',reason='qualified_dashboard_trade',
                                        payload={'tickets':[{'id':'ticket-0'}]}),
            dict(game_id='two',state='source_failure',reason='no_source'), closed('three', {'state':'unobserved'}),
            closed('four', evidence),
            closed('five', dict(evidence, latest_read_failure={'checked_at':(T0+timedelta(seconds=1)).isoformat()})),
            dict(game_id='six',state='pass',reason='pregame_game_invalidated'),
            closed('seven', dict(evidence, assessment=dict(assessment, qualified=1)))]
    result = analytics._participation(rows, [ticket(0, game='one')])
    assert (result['recorded_decisions'], result['evaluated_games'], result['verified_passes'],
            result['unevaluated_games'], result['traded_games'], result['settled_games']) == (8, 2, 1, 4, 1, 1)
    assert result['screened_qualifying_games'] == 2 and result['excluded_games'] == 1
    assert result['scheduled_games'] is result['eligible_games'] is result['awaiting_decisions'] is result['qualifying_games'] is None


def test_price_movement_is_exact_coverage_limited_and_starts_strictly_before_kickoff(monkeypatch):
    ten_minutes = timedelta(minutes=10)
    played = ticket(0)
    played.terms['evidence']['posted_probability'] = '1/4'
    last = played.target_at + ten_minutes - timedelta(seconds=30)
    snapshot = dict(ticket_id=played.id, kickoff=played.target_at + ten_minutes, decided_at=played.decision_at,
                    created_at=last + timedelta(seconds=2), source_at=last.isoformat(),
                    received_at=(last + timedelta(seconds=1)).isoformat(), probability='3/10',
                    reference={'probability':'1/2','candidate_probabilities':{'book1':'49/100','book2':'1/2'}})
    too_late = dict(snapshot, created_at=played.target_at + ten_minutes, probability='9/10')
    monkeypatch.setattr(analytics, '_market_witnesses', lambda *args: (1,1,[snapshot,too_late]))
    evidence = analytics._market_behavior(None,[played],last + ten_minutes)
    assert evidence['closing_line_value']['n'] == 1
    assert evidence['closing_line_value']['median_before_fee_clv'] == pytest.approx(0.20)
    assert evidence['reference_agreement']['median_probability_span'] == pytest.approx(0.01)
    assert evidence['price_persistence']['state'] == 'unavailable'
    ambiguous = dict(snapshot, probability='2/5')
    monkeypatch.setattr(analytics, '_market_witnesses', lambda *args: (1,1,[snapshot,ambiguous]))
    evidence = analytics._market_behavior(None,[played],last + ten_minutes)
    assert evidence['closing_line_value']['state'] == 'unavailable'


def test_matched_comparison_excludes_a_rescheduled_occurrence_from_the_paired_sample(monkeypatch):
    left = [ticket(0),ticket(1)]
    right = [ticket(0,state='loss'),ticket(1,time_index=2)]
    monkeypatch.setattr(analytics, '_load', lambda db, identity: ({'id':identity},[],left if identity=='left' else right))
    result = analytics.compare(None,'left','right')
    assert result['left']['summary']['comparable_trades'] == result['right']['summary']['comparable_trades'] == 2
    assert result['left']['matched']['comparable_trades'] == result['right']['matched']['comparable_trades'] == 1
    assert result['overlap']['shared_selections'] == 1
    assert result['overlap']['comparable_games'] == 1
    assert result['matched_roi_delta'] == 2
    assert result['inference']['state'] == 'unavailable'
