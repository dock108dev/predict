"""Current offer economics, including regressions for the two legacy cash bases."""

from fractions import Fraction as F

import pytest

from app.comparison.experiment_depth_execution import evaluate_at_stake
from tests.test_liquidity_execution import AT, admitted


def book(venue, *levels, step='.01', **changes):
    model, coefficient = (
        ('kalshi_direct_taker_order', '.07') if venue == 'kalshi'
        else ('polymarket_us_standard_taker_bound', '.11')
    )
    result = dict(admitted(*levels), venue=venue, payout_usd='1', quantity_increment=step,
                  price_bands=[['.01', '.99', '.01']],
                  fee=dict(model=model, coefficient=coefficient, schedule_revision='reviewed-fixture'))
    return dict(result, **changes)


@pytest.mark.parametrize('venue, probability, stored, dashboard, same_price', [
    ('kalshi', '.536', '37031/1666645', '8935/249953', '37/1035'),
    ('polymarket_us', '.546', '21874/999965', '.035216', '37/1055'),
])
def test_legacy_bases_straddle_three_percent(venue, probability, stored, dashboard, same_price):
    receipt = book(venue, ('.50', 60), ('.51', 240))

    def value(amount, limit=None):
        return evaluate_at_stake(receipt, at=AT, stake=amount, price_limit=limit,
                                 probability=probability, minimum='0', fees_enabled=True)

    discovery, posted = value(100), value(25, '.50')
    assert F(discovery['modeled_net_ev']) == F(stored) < F('.03')
    assert F(posted['modeled_net_ev']) == F(dashboard) > F('.03')
    assert len(discovery['modeled_fills']) == 2
    assert len(posted['modeled_fills']) == 1
    assert F(posted['modeled_win_profit_usd']) < 25
    # Holding the ask constant isolates the smaller change from fee rounding.
    assert F(value(100, '.50')['modeled_net_ev']) == F(same_price) != F(dashboard)


def priced(receipt, probability='.55', **inputs):
    from app.comparison.net_win import evaluate

    return evaluate(receipt, at=AT, probability=probability, expected=None, **inputs)


@pytest.mark.parametrize('venue, fair, size, entry, committed, profit, ev, ladder_qty, ladder_ev', [
    ('kalshi', '.536', '51.82', '.9069', '26.8169', '25.0031', '47931/1340845', '52.49', '32307/1374425'),
    ('polymarket_us', '.546', '52.9', '1.45', '27.9', '25', '1639/46500', '53.62', '16508/715405'),
])
def test_model_and_original_or_better_check(venue, fair, size, entry, committed, profit, ev, ladder_qty, ladder_ev):
    receipt = book(venue, ('.50', 20), ('.51', 160))
    result = priced(receipt, fair)
    assert result['status'] == 'price_model' and result['qualifies']
    assert result['size_status'] == 'partial_size' and not result['full_size_supported']
    assert F(result['best_level_quantity']) == 20 and F(result['best_level_purchase_usd']) == 10
    assert F(result['modeled_native_quantity']) == F(size)
    assert F(result['modeled_entry_fee_usd']) == F(entry)
    assert F(result['modeled_purchase_usd']) == F(size) / 2
    assert F(result['modeled_stake_usd']) == F(committed)
    assert F(result['modeled_win_profit_usd']) == F(profit)
    assert F(result['modeled_expected_profit_usd']) == F(fair) * F(size) - F(committed)
    assert F(result['modeled_net_ev']) == F(ev) == F(fair) * F(size) / F(committed) - 1
    assert result['fee_is_upper_bound']
    assert receipt['levels'][0]['quantity'] == '20'
    assert priced(receipt, fair, price_limit='.49')['size_status'] == 'above_limit'
    partial = priced(receipt, fair, price_limit='.50')
    assert partial['size_status'] == 'partial_size' and partial['modeled_net_ev'] is None
    complete = priced(receipt, fair, price_limit='.51')
    assert complete['full_size_supported'] and len(complete['modeled_fills']) == 2
    assert F(complete['modeled_native_quantity']) == F(ladder_qty)
    assert F(complete['modeled_net_ev']) == F(ladder_ev) < F('.03')
    missing = priced(receipt, None, price_limit='.51')
    assert missing['full_size_supported'] and missing['modeled_net_ev'] is None
    assert missing['reason'] == 'depth_reference_unavailable'


def test_kalshi_possible_fragmentation_must_not_confirm_a_short_order():
    # One L2 level can conceal five 0.04 fills and a 155.93 fill.
    # At .83 they pay $1.5422 combined, leaving only $24.9999.
    receipt = book('kalshi', ('.83', '156.13'))
    value = priced(receipt, '.9')
    assert F(value['modeled_native_quantity']) == F('156.16')
    assert F(value['modeled_entry_fee_usd']) == F('1.546')
    assert not value['full_size_supported']
    assert priced(receipt, '.9', price_limit='.83')['size_status'] == 'partial_size'
    offered = book('kalshi', ('.83', '156.16'))
    checked = priced(offered, '.9', price_limit='.83')
    assert checked['full_size_supported']
    assert checked['modeled_net_ev'] == value['modeled_net_ev']
    assert F(checked['modeled_win_profit_usd']) == F('25.0012')


@pytest.mark.parametrize('venue', ['kalshi', 'polymarket_us'])
@pytest.mark.parametrize('price, step', [('.17', '.01'), ('.50', '.01'), ('.83', '.01'), ('.57', '1')])
def test_first_legal_size_by_independent_integer_fee_calculation(venue, price, step):
    # Sweep every smaller grid quantity, including nonmonotone penny jumps.
    p = int(F(price) * 100)
    increment = int(F(step) * 100)

    def reaches_target(i):
        size = i * increment  # hundredths of a contract
        if venue == 'kalshi':
            micros_per_fragment = (7 * p * (100 - p) * increment + 99) // 100
            charge = (micros_per_fragment * i + 99) // 100  # $0.0001 balance grid
        else:
            pennies, remainder = divmod(11 * p * (100 - p) * size, 1_000_000)
            charge = (pennies + int(remainder > 500_000 or remainder == 500_000 and pennies % 2)) * 100
        return size * (100 - p) - charge >= 250_000

    row = priced(book(venue, (price, 500), step=step))
    ticks = next(i for i in range(1, 50_000) if reaches_target(i))
    assert F(row['modeled_native_quantity']) == ticks * F(step)


@pytest.mark.parametrize('venue', ['kalshi', 'polymarket_us'])
def test_zero_fee_exact_threshold_and_shortage(venue):
    image = book(venue, ('.50', '49.98'))
    image['fee']['coefficient'] = '0'
    # 49.98 contracts would win $24.99. The posted model needs 50.
    value = priced(image, '.515')
    assert value['qualifies'] and F(value['modeled_net_ev']) == F(3, 100)
    assert F(value['modeled_entry_fee_usd']) == 0 and F(value['modeled_win_profit_usd']) == 25
    assert F(value['modeled_native_quantity']) == 50 and not value['full_size_supported']
    tie = priced(image, '.514975')
    assert tie['qualifies'] and F(tie['modeled_net_ev']) == F('.02995')
    below = priced(image, '.5149745')
    assert not below['qualifies'] and F(below['modeled_net_ev']) == F('.029949')
    image['levels'][0]['quantity'] = '50'
    assert priced(image, '.515', price_limit='.50')['full_size_supported']


def test_odds_and_ev_inclusive_exact_endpoints():
    from app.comparison.net_win import qualifies

    for price in [F(1, 6), F('.17'), F(1, 2), F('.83'), F(5, 6)]:
        assert qualifies(price, '3/100')
        assert qualifies(price, '.02995')
        assert not qualifies(price, '.029949')
    for price in [F('.16'), F(100, 601), F(501, 601), F('.84')]:
        assert not qualifies(price, '1/10')


@pytest.mark.parametrize('venue', ['kalshi', 'polymarket_us'])
def test_missing_unknown_expired_and_truncated(venue):
    receipt = book(venue, ('.50', 30))
    assert priced(receipt, fees_enabled=False)['reason'] == 'fee_mode_disabled'
    assert priced(dict(receipt, fee={}))['reason'] == 'fee_schedule_unverified'
    assert priced(dict(receipt, fee=dict(receipt['fee'], effective_to=AT)))['reason'] == 'fee_schedule_unverified'
    assert priced(dict(receipt, valid_until=AT))['reason'] == 'stale'
    assert priced(dict(receipt, levels=[]))['size_status'] == 'confirmed_empty'
    incomplete = priced(dict(receipt, complete=False), price_limit='.51')
    assert incomplete['size_status'] == 'unknown' and incomplete['reason'] == 'truncated'
    receipt['contract']['settlement']['available'] = False
    unknown = priced(receipt)
    assert unknown['reason'] == 'depth_settlement_unverified' and not unknown['qualifies']


@pytest.mark.parametrize('venue', ['kalshi', 'polymarket_us'])
@pytest.mark.parametrize('family, side, line', [
    ('moneyline', 'home', None), ('moneyline', 'away', None), ('spread', 'home', '-1.5'),
    ('spread', 'away', '1.5'), ('total', 'over', '25.5'), ('total', 'under', '25.5'),
])
def test_exact_selection_only(venue, family, side, line):
    from app.comparison.net_win import evaluate

    image = book(venue, ('.50', 100))
    contract = image['contract']
    contract.update(family=family, selected_side=side, signed_line=line)
    assert evaluate(image, at=AT, probability='.6', expected=contract)['qualifies']
    for change in [dict(selected_side='another'), dict(period='first_half'), dict(signed_line='12')]:
        other = evaluate(image, at=AT, probability='.6', expected=dict(contract, **change))
        assert other['reason'] == 'depth_native_identity_mismatch' and not other['qualifies']


def test_push_partition_cannot_be_assumed_or_omitted():
    image = book('kalshi', ('.50', 100))
    image['contract']['signed_line'] = '10'
    image['contract']['settlement'].update(equality='push_refund', equality_cashflow='full_outlay')
    assert priced(image, '.6')['reason'] == 'depth_equality_probability_unverified'
    result = priced(image, '.6', probabilities=dict(win='.54', loss='.36', refund='.10'),
                    cashflow_rules=dict(reference_equivalent=True, refund='full_outlay'))
    assert F(result['modeled_cashflows']['refund']['net_profit_usd']) == 0
    assert F(result['modeled_expected_profit_usd']) == F('.54') * F('25.0031') - F('.36') * F('26.8169')
