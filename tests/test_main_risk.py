"""Main-first sizing checked without the production fee or sizing functions."""
from fractions import Fraction as F
import json

import pytest

from app.comparison import availability_result, main_risk, net_win
from app.research import closing_receipts, sportsbook_close, verified_grades
from app.storage.store import hashed
from scripts import weekly_paper
from tests.test_availability_result import evidence, original
from tests.test_availability_sportsbook import AT as CHECK, detection, fresh_page, recheck
from tests.test_net_win import AT, book
from tests.test_weekly_paper import context, trade

VENUES = ('kalshi', 'polymarket_us')


def price(image, p='.55', limit=None):
    return main_risk.evaluate(image, at=AT, probability=p, expected=None, price_limit=limit)


def independent(venue, cents, step, count):
    # Cents per contract and hundredths of a contract. Calculate in $0.0001.
    size = step * count
    raw = cents * (100 - cents)
    if venue == 'kalshi':
        micros = (7 * raw * step + 99) // 100
        fee = (micros * count + 99) // 100
    else:
        fee = round(F(11 * raw * size, 1_000_000)) * 100
    return size * cents + fee, fee


@pytest.mark.parametrize('venue', VENUES)
@pytest.mark.parametrize('cents', (25, 31, 50, 58, 74))
@pytest.mark.parametrize('step', (1, 100))
def test_last_legal_tick_independent_cashflows(venue, cents, step):
    limit = str(F(cents, 100))
    image = book(venue, (limit, 80), step=str(F(step, 100)))
    result = price(image)
    first_over = next(i for i in range(1, 5000) if independent(venue, cents, step, i)[0] > 100000)
    cost, fee = independent(venue, cents, step, first_over - 1)
    quantity = F((first_over - 1) * step, 100)
    committed = F(cost, 10000)
    assert F(result['modeled_native_quantity']) == quantity
    assert F(result['modeled_fee_usd']) == F(fee, 10000)
    assert F(result['modeled_stake_usd']) == committed <= 10
    assert F(result['modeled_loss_usd']) == -committed
    expected = quantity * F('.55') - committed
    assert F(result['modeled_expected_profit_usd']) == expected
    assert F(result['modeled_net_ev']) == expected / committed
    assert result['qualifies'] == (expected / committed >= F('.02995') and quantity / committed >= F(4, 3))


@pytest.mark.parametrize('venue,qty,cost,fee', [
    ('kalshi', '21.26', '9.9951', '.3651'), ('polymarket_us', '20.88', '10', '.56')])
def test_multilevel_fill_and_exact_shortage(venue, qty, cost, fee):
    image = book(venue, ('.40', 10), ('.50', str(F(qty) - 10)), ('.51', 200))
    value = price(image, limit='.5')
    assert value['qualifies'] and len(value['modeled_fills']) == 2
    assert F(value['modeled_native_quantity']) == F(qty)
    assert F(value['modeled_stake_usd']) == F(cost)
    assert F(value['modeled_fee_usd']) == F(fee)
    image['levels'][1]['quantity'] = str(F(qty) - F('10.01'))
    short = price(image, limit='.5')
    assert not short['qualifies'] and short['size_status'] == 'partial_size'
    assert short['intended_native_quantity'] == qty and 'modeled_fills' not in short


@pytest.mark.parametrize('venue', VENUES)
@pytest.mark.parametrize('ask,display,passes', [
    ('.25', '+300', True), ('.2499', '+300', False), ('.75', '-300', True), ('.7501', '-300', False)])
def test_exact_odds_before_display(venue, ask, display, passes):
    image = book(venue, (ask, 80), step='1', price_bands=[['0', '1', '.0001']])
    image['fee']['coefficient'] = '0'
    value = price(image, p='.9')
    assert value['effective_odds'] == display and value['qualifies'] is passes


@pytest.mark.parametrize('venue', VENUES)
def test_raw_offer_outside_legacy_depth_and_independent_failures(venue):
    image = book(venue, ('.50', 20))
    assert price(image)['qualifies']
    assert not net_win.evaluate(image, at=AT, probability='.55', expected=None)['full_size_supported']
    inside = price(book(venue, ('.74', 60)), p='.9')
    assert inside['posted_odds'] == '-285' and inside['reason'] == main_risk.ODDS_REASON
    image['fee']['coefficient'] = '0'
    assert price(image, '.514975')['qualifies'] and not price(image, '.5149745')['qualifies']
    image['levels'][0]['quantity'] = '9'
    assert not price(image)['qualifies'] and price(image)['intended_native_quantity'] == '20'
    assert price(dict(image, complete=False), limit='.50')['reason'] == 'truncated'
    assert price(dict(image, valid_until=AT))['reason'] == 'stale'


def test_better_price_can_fail_new_effective_limit():
    frozen = dict(original(), paper_policy=main_risk.POLICY)
    image = evidence(frozen, [('.24', 200)])
    result = availability_result.assess(frozen, image, frozen['reference'], at=CHECK, trigger_at=CHECK)
    assert result['price_available'] and result['sufficient_depth']
    assert result['reason'] == main_risk.ODDS_REASON and result['disposition'] != 'confirmed'
    assert result['liquidity']['effective_odds'] == '+317'


def test_entry_to_close_freezes_actual_cost_and_rejects_tampering():
    frozen = dict(detection(), paper_policy=main_risk.POLICY,
                  classification=dict(role='alternate', anchor='17/2', strike='15/2'))
    execution = recheck(fresh_page(), size=20, frozen=frozen)
    assert execution['disposition'] == 'confirmed'
    proof = closing_receipts.freeze(dict(id=1, link=frozen['game_link'], record=frozen['record'],
        execution=execution, event=None, same_schedule=False, finished_at=CHECK))
    assert proof['calculation'] == main_risk.VERSION
    cash = verified_grades._cashflows(execution)
    assert cash == dict(cost=10, win=10, loss=-10, expected=20*F(63, 118)-10)
    assert F(sportsbook_close.reprice(cash, F('.48'))['expected_exact']) == F('-.4')
    execution['liquidity']['modeled_fee_usd'] = '1'
    with pytest.raises(ValueError):
        verified_grades._cashflows(execution)


def contender(i, role, fair):
    row = trade(i)
    row.update(offer_id=f'o{i}', episode='episode', revision=f'r{i}', disposition='confirmed',
               main_classification=json.dumps(dict(role=role, anchor='1', distance=str(i-1))))
    image = book('kalshi', ('.50', 20))
    image['fee']['coefficient'] = '0'
    terms = price(image, fair)
    for stage in ('original', 'checked', 'execution'):
        row.update({stage + '_' + k: v for k, v in terms.items()})
        row[stage + '_fair_probability'] = fair
    row.update(grade_staked_usd='10', grade_pnl_usd='10', grade_expected_usd=terms['modeled_expected_profit_usd'])
    candidate = dict(id=row['offer_id'], observation_id=str(i), revision=row['revision'], role=role, anchor='1',
                     line=row['line'], risk=terms['modeled_stake_usd'], effective_odds=terms['effective_odds'],
                     expected=terms['modeled_expected_profit_usd'],
                     distance=str(i-1), venue='kalshi', family='spread', side='away', probability=fair,
                     ev=terms['modeled_net_ev'], reason=None)
    return row, candidate


def test_weekly_cohort_replay_and_grade_correction():
    main, a = contender(1, 'main', '.52')
    alt, b = contender(2, 'alternate', '.5325')
    decision = dict(winner='o1', candidates=[b, a], cutoff=main['detected_at'], reason='highest_main_ev')
    main.update(paper_pick=hashed(['A', 'episode']), main_decision=json.dumps(decision))
    alt.update(paper_status='skipped', paper_pick='')
    meta = context(main, alt)
    meta['run']['settings']['paper_policy'] = main_risk.POLICY
    report = weekly_paper.evaluate([alt, main], meta)
    assert report['total']['expected'] == F('.4') and report['total']['actual'] == 10
    assert report['coverage']['Decision cohorts'] == 1 and report['coverage']['Contenders'] == 2
    corrected = dict(main, grade_state='loss', grade_pnl_usd='-10', grade_result_head_id='next')
    replay = weekly_paper.evaluate([corrected, alt], meta, [main, alt])
    assert replay['total']['actual'] == -10 and replay['total']['expected'] == F('.4')
    corrupt = dict(main, main_decision=json.dumps(dict(decision, winner='o2')))
    with pytest.raises(ValueError, match='ranking'):
        weekly_paper.evaluate([corrupt, alt], meta)


def test_weekly_rejects_second_fill_for_same_game_across_retries():
    rows = []
    for i, episode in enumerate(('first', 'retry'), 1):
        row, candidate = contender(i, 'main', '.52')
        row.update(episode=episode, paper_pick=hashed(['A', episode]), main_decision=json.dumps(dict(
            winner=candidate['id'], candidates=[candidate], cutoff=row['detected_at'], reason='highest_main_ev')))
        rows.append(row)
    for order in (rows, rows[::-1]):
        with pytest.raises(ValueError, match='duplicate or inconsistent main-first purchase'):
            weekly_paper.main_coverage(order)
    rows[0].update(paper_status='unfilled', paper_reason='price_moved')
    totals, attempts, _ = weekly_paper.main_coverage(rows)
    assert totals['Decision cohorts'] == 2
    assert sum(row['paper_status'] == 'filled' for row in attempts) == 1


def test_memphis_under_matched_size_and_distinct_dashboard_target():
    image = book('polymarket_us', ('.43', 500))
    probability = F(588, 1171)
    risk = price(image, probability)
    size = F('21.88')
    cost = size * F('.43') + F('.59')
    assert cost == F('9.9984') and independent('polymarket_us', 43, 1, 2189)[0] > 100000
    expected = size * probability - cost
    assert F(risk['modeled_expected_profit_usd']) == expected
    matched = net_win.evaluate(image, at=AT, probability=probability, expected=None, target=size-cost)
    for result in (risk, matched):
        assert F(result['modeled_native_quantity']) == size
        assert F(result['modeled_fee_usd']) == F('.59')
        assert F(result['modeled_stake_usd']) == cost
        assert F(result['modeled_net_ev']) == expected/cost
    dashboard = net_win.evaluate(image, at=AT, probability=probability, expected=None)
    assert F(dashboard['modeled_native_quantity']) == F('46.04')
    assert F(dashboard['modeled_fee_usd']) == F('1.24')
    assert round(100*F(dashboard['modeled_net_ev']), 4) == F('9.8924')


def test_only_full_posted_orders_can_ignore_surplus_for_retry():
    from app.storage.main_sampler import retry_key, SURPLUS_RETRY

    def order(quantity, complete=True):
        image = book('kalshi', ('.24', quantity))
        image['complete'] = complete
        depth = price(image)
        row = dict(venue='kalshi', canonical_game_id='game', period='full_game', family='total',
                   side='under', line='209.5', posted=dict(native_price_probability='.24'), liquidity=depth)
        return dict(row=row, book=image, classification=dict(role='alternate', anchor='220.5'),
                    reference=dict(probability='.55'), fee_mode=dict(revision='frozen'))

    a, b = order('1700'), order('1850')
    with pytest.raises(ValueError, match='retry_selection_unverified'):
        retry_key(dict(a, row=dict(a['row'], canonical_game_id=None)), SURPLUS_RETRY)
    assert retry_key(a) != retry_key(b)
    assert retry_key(a, SURPLUS_RETRY) == retry_key(b, SURPLUS_RETRY)
    assert a['book']['levels'][0]['quantity'] == '1700'
    assert retry_key(a, SURPLUS_RETRY) != retry_key(dict(a, fee_mode=dict(revision='new')), SURPLUS_RETRY)
    lower = order('1700', complete=False)
    assert retry_key(lower, SURPLUS_RETRY) != retry_key(order('1850', complete=False), SURPLUS_RETRY)
    assert retry_key(lower, SURPLUS_RETRY) != retry_key(a, SURPLUS_RETRY)
    assert retry_key(lower) == retry_key(a)
    with pytest.raises(ValueError):
        retry_key(order('35'), SURPLUS_RETRY)
    with pytest.raises(ValueError):
        retry_key(order('35', complete=False), SURPLUS_RETRY)
    for changes in (dict(availability_is_lower_bound=True), dict(reason='withdrawn'),
                    dict(full_size_supported=False)):
        invalid = dict(a, row=dict(a['row'], liquidity=dict(a['row']['liquidity'], **changes)))
        with pytest.raises(ValueError):
            retry_key(invalid, SURPLUS_RETRY)


@pytest.mark.parametrize('venue', VENUES)
@pytest.mark.parametrize('step', (1, 100))
def test_single_level_sizing_matches_complete_search_across_price_grid(venue, step, monkeypatch):
    # Compare the full result including order trace, exact fees, shortage,
    # effective odds, eligibility and modeled cash flows at every cent.
    estimate = main_risk._single_level
    for cents in range(1, 100):
        image = book(venue, (str(F(cents, 100)), 1000), step=str(F(step, 100)))
        monkeypatch.setattr(main_risk, '_single_level', lambda path, maximum: None)
        reference = price(image)
        monkeypatch.setattr(main_risk, '_single_level', estimate)
        actual = price(image)
        assert actual == reference, (venue, step, cents)
        count = int(F(actual['modeled_native_quantity']) * 100 / step)
        cost, fee = independent(venue, cents, step, count)
        assert F(actual['modeled_fee_usd']) == F(fee, 10000)
        assert F(actual['modeled_stake_usd']) == F(cost, 10000)
        assert cost <= 100000 < independent(venue, cents, step, count + 1)[0]


@pytest.mark.parametrize('venue', VENUES)
def test_single_level_sizing_respects_minimum_and_checks_short_actual_book(venue):
    image = book(venue, ('.50', 80), step='1')
    maximum = int(F(price(image)['modeled_native_quantity']))
    image['quantity_minimum'] = str(maximum)
    assert price(image)['full_size_supported']
    image['quantity_minimum'] = str(maximum + 1)
    assert price(image)['reason'] == 'minimum_order_exceeds_risk'
    image['quantity_minimum'] = '1'
    image['levels'][0]['quantity'] = str(maximum - 1)
    shortage = price(image, limit='.50')
    assert not shortage['full_size_supported']
    assert shortage['intended_native_quantity'] == str(maximum)
    assert 'modeled_fills' not in shortage


@pytest.mark.parametrize('field', ['terms_valid_until', 'fee_valid_until', 'identity_valid_until',
                                   'phase_valid_until', 'depth_valid_until'])
@pytest.mark.parametrize('limit', [None, '.43'])
def test_price_clock_cannot_extend_an_expired_dependency(field, limit):
    receipt = book('polymarket_us', ('.43', 500))
    receipt[field] = '2026-11-27T23:50:00.000001Z'
    assert price(receipt, limit=limit)['qualifies']
    receipt[field] = AT
    expired = price(receipt, limit=limit)
    assert not expired['qualifies'] and expired['reason'] == 'stale'


@pytest.mark.parametrize('levels', [[], [('.53', 55)]])
def test_expired_peer_is_not_an_economic_rejection(levels):
    frozen = dict(original(), paper_policy=main_risk.POLICY)
    image = evidence(frozen, levels, fee_valid_until=CHECK.isoformat())
    result = availability_result.assess(frozen, image, frozen['reference'], at=CHECK, trigger_at=CHECK)
    assert result['disposition'] == 'inconclusive' and result['reason'] == 'stale'


def test_reviewer_defaults_limits_and_configured_economics():
    from app.comparison import paper_rules

    defaults = paper_rules.validate(paper_rules.DEFAULTS)
    image = book('kalshi', ('.50', 20))
    image['fee']['coefficient'] = '0'
    rules = dict(defaults, risk_cents=500, minimum_quantity=20, minimum_ev_bps=100, min_odds=100, max_odds=100)
    for change in (dict(risk_cents=True), dict(min_odds=-100), dict(risk_cents=1001),
                   dict(stop_minutes=4), dict(main_minutes=29), dict(minimum_ev_bps=0),
                   dict(sports=['basketball'], leagues=['NHL']), dict(roles=[]), dict(venues=['novig']),
                   dict(markets=['moneyline'], roles=['alternate']), dict(real_orders=True)):
        with pytest.raises(ValueError):
            paper_rules.validate(dict(defaults, **change))

    def evaluate(policy, probability='.504975'):
        return main_risk.evaluate(image, at=AT, probability=probability, expected=None, rules=policy)

    baseline = evaluate(defaults)
    assert {k: baseline[k] for k in price(image, '.504975')} == price(image, '.504975')
    assert not baseline['qualifies'] and not evaluate(rules, '.5049749')['qualifies']
    configured = evaluate(rules)
    assert configured['qualifies'] and F(configured['modeled_stake_usd']) == 5
    assert evaluate(dict(rules, minimum_quantity=21))['reason'] == main_risk.LIQUIDITY_REASON
    assert evaluate(dict(rules, max_odds=200, min_odds=101))['reason'] == main_risk.ODDS_REASON


def test_reviewer_priority_and_unresolved_contender():
    from app.comparison import paper_rules
    from app.storage.main_decisions import comparison

    main, a = contender(1, 'main', '.52')
    alt, b = contender(2, 'alternate', '.5325')

    def member(row, candidate):
        original = dict(row=dict(row, id=row['offer_id']), classification=json.loads(row['main_classification']),
                        cutoff=row['detected_at'], markets=dict(rule_id='1', rules=paper_rules.DEFAULTS))
        return dict(id=row['id'], original=original, disposition='confirmed',
                    result=dict(reference=dict(probability=candidate['probability']),
                                liquidity=dict(modeled_net_ev=candidate['ev'])))

    first, other = member(main, a), member(alt, b)
    assert comparison([other, first])['winner'] == 'o1'
    for item in first, other:
        item['original']['markets']['rules'] = dict(paper_rules.DEFAULTS, priority='highest_ev')
    assert comparison([first, other])['winner'] == 'o2'
    other['disposition'] = 'inconclusive'
    assert comparison([first, other])['reason'] == 'comparison_incomplete'
    other['original']['markets']['rule_id'] = '2'
    assert comparison([first, other])['reason'] == 'rule_changed'
