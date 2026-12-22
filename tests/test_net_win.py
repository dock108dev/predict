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
