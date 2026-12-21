from copy import deepcopy
from fractions import Fraction as F

import pytest

from app.comparison import execution_contract
from app.collection.native_trading_identity import native_event, record
from app.comparison.experiment_depth_execution import (
    FIXED_PROFIT_VERSION, evaluate, evaluate_at_payout, evaluate_at_posted_profit, evaluate_at_stake, evaluate_official,
)
from tests.test_experiment_depth_execution import receipt
from tests.test_paper_experiments import frozen_priced


AT = '2026-11-27T23:50:00Z'
START = '2026-11-28T00:00:00Z'


def admitted(*levels, league='NCAAB', family='spread', side='home', line='-10.5',
             complete=True, coefficient='0', equality='not_possible'):
    return dict(receipt(*levels, complete=complete, coefficient=coefficient),
                 received_at='2026-11-27T23:49:57Z', source_at='2026-11-27T23:49:56Z',
                 valid_until='2026-11-27T23:50:06Z', currency='USD',
                 contract=dict(league=league, family=family, period='full_game', starts_at=START,
                     selected_side=side, signed_line=line, phase='pregame',
                     settlement=dict(available=True, rule_id='reviewed-example', overtime='included',
                         equality=equality)))


def preview(book, *, stake='8', probability='.3', minimum='.04', **kwargs):
    return evaluate_at_stake(book, at=AT, stake=stake, probability=probability, minimum=minimum, **kwargs)


def test_posted_profit_reaches_target_on_legal_grid_and_ignores_worse_asks():
    book = admitted(('.25', 10000), ('.30', 50000))
    inputs = dict(at=AT, probability='.275', expected=None, fees_enabled=False)
    result = evaluate_at_posted_profit(book, target='25', **inputs)
    assert result['target_status'] == 'supported'
    assert F(result['modeled_native_quantity']) == 3334
    assert F(result['modeled_stake_usd']) == F('8.335')
    assert F(result['modeled_win_profit_usd']) == F('25.005')
    assert F(result['modeled_net_ev']) == F('.1')
    assert result['at_price_liquidity'] == dict(status='observed', profit_status='observed',
        total_purchase_usd='25', remaining_purchase_usd='16.665',
        total_net_win_profit_usd='75', remaining_net_win_profit_usd='49.995')

    shortage = evaluate_at_posted_profit(book, target='100', **inputs)
    assert shortage['target_status'] == 'shortage' and shortage['modeled_net_ev'] is None
    assert shortage['at_price_liquidity']['total_net_win_profit_usd'] == '75'
    assert shortage['at_price_liquidity']['remaining_purchase_usd'] is None

    truncated = evaluate_at_posted_profit(admitted(('.25', 10000), complete=False), target='100', **inputs)
    assert truncated['target_status'] == 'unknown' and truncated['reason'] == 'truncated'
    assert truncated['at_price_liquidity']['status'] == truncated['at_price_liquidity']['profit_status'] == 'lower_bound'
    assert truncated['at_price_liquidity']['total_purchase_usd'] == '25'


def test_kalshi_direct_order_prices_subcent_quantity_and_sizes_to_net_profit():
    from app.comparison.scanner_kalshi import DIRECT_ORDER_MODEL

    book = dict(admitted(('.555', '100'), ('.56', '100')), venue='kalshi', payout_usd='1',
                quantity_increment='.01', price_bands=[['0', '1', '.005']],
                fee=dict(model=DIRECT_ORDER_MODEL, coefficient='.07'))
    sized = evaluate_at_posted_profit(book, at=AT, target='25', probability='.6',
                                    expected=None, fees_enabled=True)
    assert sized['target_status'] == 'supported'
    assert F(sized['modeled_native_quantity']) == F('58.46')
    assert F(sized['modeled_entry_fee_usd']) == F('1.0107')
    assert F(sized['modeled_stake_usd']) == F('33.456')
    assert F(sized['modeled_win_profit_usd']) == F('25.004')
    assert F(sized['modeled_net_ev']) == F('.6') * F('58.46') / F('33.456') - 1
    assert not sized['fee_is_upper_bound']

    budget = preview(book, stake='57.23', price_limit='.555', probability='.6')
    assert F(budget['modeled_native_quantity']) == 100
    assert F(budget['modeled_entry_fee_usd']) == F('1.7289')
    assert F(budget['modeled_stake_usd']) == F('57.2289')

    inputs = dict(at=AT, expected=None, fees_enabled=True, settlement_rules={})
    standard = dict(book, levels=[{'price': '.5', 'quantity': '100'}])
    assert F(evaluate_at_payout(standard, payout_target=F(100), price_limit=F('.5'),
                               **inputs)['modeled_entry_fee_usd']) == F('1.75')

    two_fills = dict(book, levels=[{'price': '.555', 'quantity': '.01'}, {'price': '.56', 'quantity': '.01'}])
    filled = evaluate_at_payout(two_fills, payout_target=F('.02'), price_limit=F('.56'), **inputs)
    assert [F(fill['fee_usd']) for fill in filled['modeled_fills']] == [F('.00025'), F('.00010')]
    assert F(filled['modeled_entry_fee_usd']) == F('.00035')


def test_polymarket_retail_fee_changes_ev_as_well_as_posted_win_target():
    book = dict(admitted(('0.50', '100')), venue='polymarket_us', payout_usd='1',
                quantity_increment='.01', price_bands=[['.01', '.99', '.01']],
                fee=dict(model='polymarket_us_standard_taker_bound', coefficient='0.11'))
    inputs = dict(at=AT, target='25', probability='.60', expected=None)
    charged = evaluate_at_posted_profit(book, fees_enabled=True, **inputs)
    before_fees = evaluate_at_posted_profit(book, fees_enabled=False, **inputs)
    assert F(charged['modeled_native_quantity']) == F('52.90')
    assert F(charged['modeled_entry_fee_usd']) == F('1.45')
    assert F(charged['modeled_stake_usd']) == F('27.90')
    assert F(charged['modeled_win_profit_usd']) == 25
    assert F(charged['modeled_net_ev']) == F('3.84') / F('27.90')
    assert F(before_fees['modeled_net_ev']) == F('.20')

    budget = preview(book, stake='52.75', probability='.60')
    assert F(budget['modeled_native_quantity']) == 100
    assert F(budget['modeled_entry_fee_usd']) == F('2.75')
    assert F(budget['modeled_net_ev']) == F('7.25') / F('52.75')


def test_polymarket_worse_book_tail_does_not_invalidate_supported_prices():
    # A retained NFL book offered 49.5 cents and extended to 99.5 cents,
    # above the reviewed 99-cent execution grid for that market.
    book = dict(admitted(('.495', '2208.23'), ('.995', '640000'),
                         league='NFL', complete=False),
                venue='polymarket_us', payout_usd='1', quantity_increment='.01',
                price_bands=[['.01', '.99', '.005']],
                fee=dict(model='polymarket_us_standard_taker_bound', coefficient='.11'))
    probability = '903/1846'
    sized = preview(book, stake='100', probability=probability)
    trimmed = dict(book, levels=book['levels'][:1], complete=True)
    expected = preview(trimmed, stake='100', probability=probability)
    for key in ('modeled_net_ev', 'modeled_native_quantity', 'modeled_entry_fee_usd',
                'available_native_quantity', 'availability_is_lower_bound'):
        assert sized[key] == expected[key]
    assert sized['full_size_supported']
    assert F(sized['best_price']) == F('.495')
    assert sized['modeled_net_ev'] is not None
    assert len(book['levels']) == 2

    inputs = dict(at=AT, target='25', probability=probability, expected=None, fees_enabled=True)
    posted = evaluate_at_posted_profit(book, **inputs)
    expected_posted = evaluate_at_posted_profit(trimmed, **inputs)
    assert posted['target_status'] == 'supported'
    assert posted['modeled_net_ev'] == expected_posted['modeled_net_ev']
    assert posted['at_price_liquidity']['status'] == 'lower_bound'
    for key in ('total_purchase_usd', 'remaining_purchase_usd',
                'total_net_win_profit_usd', 'remaining_net_win_profit_usd'):
        assert posted['at_price_liquidity'][key] == expected_posted['at_price_liquidity'][key]
    for unverified_price in ('.005', '.493', '1'):
        levels_with_invalid_price = sorted(
            [*book['levels'], dict(price=unverified_price, quantity='1')],
            key=lambda level: F(level['price']),
        )
        assert preview(dict(book, levels=levels_with_invalid_price))['reason'] == 'depth_book_invalid'
    assert preview(dict(book, levels=book['levels'][1:]))['reason'] == 'depth_book_invalid'


def test_posted_profit_withholds_ev_when_maker_fee_allocation_is_unknown():
    book = admitted(('.25', 15000), coefficient='.03')
    inputs = dict(at=AT, target='25', probability='.275', expected=None)
    charged = evaluate_at_posted_profit(book, fees_enabled=True, **inputs)
    waived = evaluate_at_posted_profit(book, fees_enabled=False, **inputs)
    assert charged['target_status'] == waived['target_status'] == 'supported'
    assert F(charged['modeled_stake_usd']) > F(waived['modeled_stake_usd'])
    assert F(charged['modeled_win_profit_usd']) >= F(25)
    assert charged['fee_is_upper_bound'] and charged['modeled_net_ev'] is None
    assert charged['at_price_liquidity']['profit_status'] == 'lower_bound'
    assert waived['modeled_net_ev'] == '0.1'
    assert charged['at_price_liquidity']['total_purchase_usd'] == waived['at_price_liquidity']['total_purchase_usd']


def test_partial_has_own_ev_payout_and_cash_commitment():
    book = admitted(('.25', 2000))
    result = preview(book)
    assert result['status'] == 'partial_size' and result['size_status'] == 'partial_size'
    assert result['available_native_quantity'] == '2000'
    assert result['available_purchase_usd'] == result['modeled_stake_usd'] == '5'
    assert result['modeled_win_profit_usd'] == '15'
    assert result['modeled_loss_usd'] == '-5'
    assert result['modeled_net_ev'] == '0.2'
    assert result['modeled_cashflows']['loss']['net_profit_usd'] == '-5'
    assert result['supported_eligible'] and not result['eligible']
    assert result['book_received_at'] == book['received_at']
    assert result['book_source_at'] == book['source_at']
    assert result['as_of'] == '2026-11-27T23:50:00+00:00'


def test_native_price_can_be_eligible_despite_a_negative_proxy_screen():
    book = admitted(('.30', 12000))
    assert F('.4') / F('.5') - 1 < 0
    result = preview(book, stake='25', probability='.4')
    assert result['price_limit_policy'] == 'native_discovery'
    assert result['status'] == 'full_size' and result['eligible']
    assert result['modeled_average_price'] == '0.3'
    assert F(result['modeled_net_ev']) == F(1, 3)


def test_requested_size_uses_both_price_levels_and_ceil_fees():
    book = admitted(('.20', 1000, 1000), ('.25', 2000, 2000), coefficient='.03')
    result = preview(book, stake='7.16')
    assert result['status'] == 'full_size' and result['eligible']
    assert result['best_level_quantity'] == '1000'
    assert result['best_level_purchase_usd'] == '2'
    assert result['available_purchase_usd'] == '7'
    assert result['modeled_native_quantity'] == '2999'
    assert result['modeled_purchase_usd'] == '6.9975'
    assert result['modeled_fee_usd'] == '0.16045'
    assert result['modeled_stake_usd'] == '7.15795'
    assert result['modeled_win_profit_usd'] == '22.83205'
    assert not result['fee_is_upper_bound']


@pytest.mark.parametrize('version', [None, 'novig_v3_phase_vwap_2026', 'novig_retail_phase_vwap_half_up_2026'])
def test_novig_budget_materializes_only_the_winning_prefix(monkeypatch, version):
    from math import ceil, floor
    from app.comparison.experiment_depth_execution import NovigFill

    book = admitted(('.20', 40, 10, 30), ('.25', 60, 20, 40), coefficient='.03')
    if version:
        book['fee']['version'] = version
    rendered = []
    detail = NovigFill.detail

    def record(fill, quantity):
        rendered.append(quantity)
        return detail(fill, quantity)

    monkeypatch.setattr(NovigFill, 'detail', record)
    # Exact raw maker prices, fee units and grid. Enumerate every legal
    # prefix independently and check each cent of the requested budget.
    def amounts(quantity):
        remaining, purchase, fee = quantity, F(0), F(0)
        for price, size in [(F('.20'), 10), (F('.20'), 30), (F('.25'), 20), (F('.25'), 40)]:
            taken = min(size, remaining)
            remaining -= taken
            cost = taken * price / 100
            purchase += cost
            fee += ceil(3000 * cost * (1 - price)) * F('.00001')
        if version:
            units = 3000 * purchase * (1 - purchase * 100 / quantity)
            fee = (floor(units + F(1, 2)) if 'retail' in version else ceil(units)) * F('.00001')
        return purchase + fee, purchase, fee

    prefixes = {q: amounts(q) for q in range(1, 101)}
    for cents in range(1, 26):
        rendered.clear()
        stake = F(cents, 100)
        result = preview(book, stake=str(stake))
        expected = max(q for q, (total, _, _) in prefixes.items() if total <= stake)
        assert rendered == [expected]
        assert F(result['modeled_native_quantity']) == expected
        assert tuple(F(result[k]) for k in ('modeled_stake_usd', 'modeled_purchase_usd',
                                            'modeled_fee_usd')) == prefixes[expected]


@pytest.mark.parametrize('levels,complete,status', [
    ([], True, 'confirmed_empty'), ([('.30', 100)], True, 'above_limit'),
    ([('.235', 1000)], False, 'unknown'),
])
def test_empty_above_limit_and_truncation_remain_distinct(levels, complete, status):
    result = preview(admitted(*levels, complete=complete), price_limit='.25')
    assert result['status'] == status and not result['eligible']
    if status == 'unknown':
        assert result['reason'] == 'truncated'
        assert result['availability_is_lower_bound']
        assert result['available_purchase_usd'] == '2.35'
        assert result['modeled_net_ev'] is not None


def test_invalid_currency_or_source_clock_never_qualifies_depth():
    book = admitted(('.25', 5000))
    assert preview(dict(book, currency='CAD'))['reason'] == 'depth_currency_unverified'
    assert preview(dict(book, valid_until='2026-11-27T23:49:58Z'))['reason'] == 'stale'
    assert preview(dict(book, source_at='2026-11-27T23:49:57.000000001Z'))['reason'] == 'depth_source_clock_invalid'
    assert preview(dict(book, received_at='2026-11-27T23:50:00.000000001Z'))['reason'] == 'depth_receipt_outside_decision'
    assert preview(None)['reason'] == 'no_book_receipt'


def test_whole_line_keeps_size_and_requires_a_qualified_refund_partition():
    book = admitted(('.25', 2000), line='-3', equality='push_refund')
    book['contract']['settlement']['equality_cashflow'] = 'full_outlay'
    no_probability = preview(book, stake='5', probability='.27')
    assert no_probability['status'] == 'unknown' and no_probability['full_size_supported']
    assert no_probability['reason'] == 'depth_equality_probability_unverified'
    modeled = preview(book, stake='5', probability='.27',
        probabilities={'win': '.243', 'loss': '.657', 'refund': '.1'},
        cashflow_rules={'reference_equivalent': True, 'refund': 'full_outlay'})
    assert modeled['eligible'] and modeled['modeled_net_ev'] == '0.072'
    assert modeled['modeled_cashflows']['refund']['net_profit_usd'] == '0'


def test_ice_hockey_scoring_and_nfl_tie_have_explicit_economics():
    nhl = admitted(('.25', 2000), league='NHL')
    nhl['contract']['settlement'].update(shootout='official_final_score', shootout_count='different')
    assert preview(nhl, stake='5')['reason'] == 'depth_settlement_scoring_mismatch'
    nhl['contract']['settlement']['shootout_count'] = 'one_goal_to_winning_team'
    assert preview(nhl, stake='5')['eligible']
    nfl = admitted(('.625', 1000), league='NFL', family='moneyline', line=None, equality='half_face')
    values = preview(nfl, stake='6.25', probability='.7', probabilities={'win': '.63', 'loss': '.27', 'tie': '.1'},
        cashflow_rules={'reference_equivalent': True, 'tie': {'face_fraction': '.5'}})
    assert values['eligible']
    assert values['modeled_cashflows']['tie']['net_profit_usd'] == '-1.25'
    assert values['modeled_net_ev'] == '0.088'


def test_prophetx_stake_value_and_late_commission_are_distinct():
    book = admitted(('33/58', '1387.08'))
    book.update(venue='prophetx', quantity_unit='usd_stake', quantity_increment='.01', quantity_minimum='1',
                legal_prices=['33/58'], fee=dict(model='prophetx_market_commission', rate='.02',
                    rounding='nearest_cent_profit_then_commission', schedule_revision='account-qualified-fixture'))
    result = preview(book, stake='100', probability='.6')
    assert result['eligible'] and result['quantity_unit'] == 'usd_stake'
    assert result['available_purchase_usd'] == '1387.08'
    assert result['best_level_purchase_usd'] == '1387.08'
    assert result['modeled_native_quantity'] == result['modeled_stake_usd'] == '100'
    assert result['modeled_win_profit_usd'] == '74.24'
    assert result['modeled_fee_usd'] == '1.52' and result['modeled_entry_fee_usd'] == '0'
    assert result['modeled_net_ev'] == '0.04544'
    unknown = preview(dict(book, fee={'reason': 'prophetx_account_fee_schedule_unverified'}), stake='100')
    assert unknown['status'] == 'unknown' and unknown['available_purchase_usd'] == '1387.08'


def test_fixed_profit_v2_enforces_exact_signed_line_and_separates_full_size_below_ev():
    offer = frozen_priced('+300', venue='novig', ev='.05', line='-10.5')
    offer['record']['event'].update(competition='NCAAB', scheduled_start=START)
    book = admitted(('.25', 5000, 5000), coefficient='.03')
    result, grade = evaluate(offer, book, at=AT, game_key='g', target=25, minimum='.04', version=FIXED_PROFIT_VERSION)
    assert result['status'] == 'below_ev_floor' and result['full_size_supported']
    assert result['size_status'] == 'full_size' and not result['eligible'] and grade is None
    assert F(result['modeled_net_ev']) < F('.04')
    wrong = deepcopy(book)
    wrong['contract']['signed_line'] = '-16.5'
    invalid, _ = evaluate(offer, wrong, at=AT, game_key='g', target=25, minimum='.04', version=FIXED_PROFIT_VERSION)
    assert invalid['reason'] == 'depth_native_identity_mismatch'
    assert preview(wrong, expected=execution_contract.expected(offer['record']))['reason'] == 'depth_native_identity_mismatch'
    # Earlier frozen runs still interpret the original contract by the pilot.
    old, _ = evaluate(offer, book, at=AT, game_key='g', target=25, minimum='.04')
    assert old['status'] == 'full_size' and old['reason'] == 'net_ev_below_minimum'


def test_fixed_profit_v2_prophetx_sizes_net_of_settlement_commission():
    offer = frozen_priced('+150', venue='prophetx', ev='.15', line='-10.5')
    offer['record']['event'].update(competition='NCAAB', scheduled_start=START)
    book = admitted(('.4', '100'))
    book.update(venue='prophetx', quantity_unit='usd_stake', quantity_increment='.01', quantity_minimum='1',
                legal_prices=['.4'], fee=dict(model='prophetx_market_commission', rate='.02',
                    rounding='nearest_cent_profit_then_commission', schedule_revision='account-qualified-fixture'))
    result, grade = evaluate(offer, book, at=AT, game_key='g', target=25, minimum='.04', version=FIXED_PROFIT_VERSION)
    assert result['status'] == 'full_size' and result['eligible']
    assert result['modeled_stake_usd'] == '17.01'
    assert result['modeled_fee_usd'] == '0.51'
    assert result['modeled_win_profit_usd'] == '25'
    assert F(grade['fee']['cashflows']['win']['net_receipt_usd']) == F('42.01')
    old, _ = evaluate(offer, book, at=AT, game_key='g', target=25, minimum='.04')
    assert old['status'] == 'unknown'


@pytest.mark.parametrize('venue,ask,capacity,expected_quantity,expected_profit', [
    ('novig', '.25', '5000', '3359', '25.00355'),
    ('kalshi', '.48', '100', '50', '25.125'),
    ('polymarket_us', '.25', '100', '34.15', '25.0025'),
    ('prophetx', '.40', '100', '17.01', '25'),
])
def test_official_shadow_sizes_25_net_of_venue_fees(venue, ask, capacity, expected_quantity, expected_profit):
    from app.comparison.scanner_kalshi import resolve
    from tests.test_scanner_kalshi import AT as kalshi_at, inputs

    contract_policies = {
        'kalshi': dict(payout_usd='1', price_bands=[['.01', '.99', '.01']],
            fee=dict(model='kalshi_direct_taker_bound', terms=resolve(*inputs(), at=kalshi_at)['fee'])),
        'polymarket_us': dict(payout_usd='1', quantity_increment='.01', price_bands=[['.01', '.99', '.01']],
            fee=dict(model='polymarket_us_standard_taker_bound', coefficient='.095')),
        'prophetx': dict(payout_usd='1', quantity_unit='usd_stake', quantity_increment='.01', quantity_minimum='1',
            legal_prices=[ask], fee=dict(model='prophetx_market_commission', rate='.02',
                rounding='nearest_cent_profit_then_commission', schedule_revision='fixture')),
    }
    book = admitted((ask, capacity, capacity) if venue == 'novig' else (ask, capacity), coefficient='.03')
    book.update(venue=venue, **contract_policies.get(venue, {}))
    event = native_event(venue, book['event_id'], 'NCAAB', START,
        dict(home='home', away='away'), dict(home='Home', away='Away'), proof={'source': 'fixture'})
    exact = record(venue, event, book['market_id'], book['outcome_id'], 'buy',
        'spread', 'home', '-10.5', settlement=book['contract']['settlement'])
    decision = dict(book=book, record=exact)
    result = evaluate_official(decision, at=AT, reference={'probability': '.65'}, target='25', minimum='1/25')
    assert result['status'] == 'full_size' and result['eligible']
    assert result['modeled_native_quantity'] == expected_quantity
    assert result['modeled_win_profit_usd'] == expected_profit
    assert F(result['modeled_fee_usd']) > 0
    posted = evaluate_at_posted_profit(book, at=AT, target='25', probability='.65', expected=execution_contract.expected(exact),
                                     fees_enabled=True)
    assert posted['target_status'] == 'supported'
    assert F(posted['modeled_native_quantity']) == F(expected_quantity)
    assert F(posted['modeled_win_profit_usd']) == F(expected_profit)
    lower = evaluate_official(decision, at=AT, reference={'probability': ask}, target='25', minimum='1/25')
    assert lower['status'] == 'below_ev_floor' and not lower['eligible']
