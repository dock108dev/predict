"""One exact posted-price model and its constrained, price-time book check."""

from fractions import Fraction as F
from math import ceil

from app.fees.engine import kalshi_fill_rounding, quadratic_fee
from app.storage.store import stamp

from . import execution_contract, scanner_kalshi
from .cashflows import exact_wire as wire
from .experiment_depth_execution import (
    _availability, _book, _execution_values, _native_fee_curve, _result_fields, _size_value, _StakePath,
)
from .pregame_valuation import _rounded, american

VERSION = 'native-net-win-1'
VENUES = frozenset(('kalshi', 'polymarket_us'))
TARGET = F(25)
MINIMUM_EV = F(3, 100)


def rounded_ev(ev):
    """One basis point is 0.01 percentage points. Round half up on the exact ratio."""
    return F(_rounded(F(ev), 4), 10000)


def qualifies(price, ev):
    """Round only the availability EV decision. Keep the posted price exact."""
    return (price is not None and ev is not None and F(1, 6) <= F(price) <= F(5, 6)
            and rounded_ev(ev) >= MINIMUM_EV)


def _fee_terms(receipt, at):
    fee = receipt.get('fee') or {}
    if fee.get('reason'):
        raise ValueError(fee['reason'])
    model = fee.get('model')
    revision = fee.get('book_terms_revision') or fee.get('schedule_revision')
    if not revision:
        raise ValueError('fee_schedule_unverified')
    if receipt['venue'] == 'kalshi':
        if model != scanner_kalshi.DIRECT_ORDER_MODEL:
            raise ValueError('fee_schedule_unverified')
        basis = 'direct_member_fragmented_fill_bound'
    else:
        if model != 'polymarket_us_standard_taker_bound':
            raise ValueError('fee_schedule_unverified')
        basis = 'standard_retail_taker_cumulative_cap_no_rebates'
    if fee.get('coefficient') is None or not 0 <= F(fee['coefficient']) <= 1:
        raise ValueError('fee_schedule_unverified')
    if any(stamp(fee[key]) > at for key in ('observed_at', 'effective_from') if fee.get(key)):
        raise ValueError('fee_schedule_unverified')
    if fee.get('effective_to') and at >= stamp(fee['effective_to']):
        raise ValueError('fee_schedule_unverified')
    return dict(fee_model=model, fee_revision=revision, fee_basis=basis,
                fee_coefficient=wire(F(fee['coefficient'])))


class _PricePath(_StakePath):
    """Kalshi L2 has no fill partition. Bound fees for one direct-member order."""

    def direct_curve(self, price):
        if price not in self.curves:
            grid = scanner_kalshi.DIRECT_PRECISION
            debit = price * self.step
            raw = quadratic_fee(self.kalshi_rate, self.step, price)
            trade, rounding, _, _ = kalshi_fill_rounding(-debit, raw, grid, F(0))
            # A microdollar ceiling per minimum fragment bounds trade fees.
            # Aligned debits or trade fees >= one grid unit allow every
            # earned rebate. Otherwise the per-fill rebate cap can bind, so
            # bound each fragment independently and discard any carry.
            shared = debit % grid == 0 or trade >= grid
            self.curves[price] = (trade if shared else trade + rounding, shared)
        return self.curves[price]

    def direct_fee(self, ask, take, carry):
        tick_fee, shared = self.direct_curve(ask)
        if not shared:
            return tick_fee * take, F(0)
        trade, rounding, rebate, carry = kalshi_fill_rounding(
            -ask * self.step * take, tick_fee * take, scanner_kalshi.DIRECT_PRECISION, carry)
        return trade + rounding - rebate, carry


def _first_order(path, *, posted, target):
    """First legal prefix at or above the target, including nonmonotone rounding.

    On each level, unrounded net profit is affine in quantity. Kalshi's
    aggregate fee never falls below raw trade fees. Polymarket's cumulative
    cap rounds at most half a cent down. Skip only *provably* too-small
    prefixes, then test in ascending quantity order through the first hit.
    """
    prefix, baseline = 0, F(0)
    for price, count in path.levels:
        if path.kalshi_rate is not None:
            fee, _ = path.direct_curve(price)
            error = F(0)
        else:
            fee, error = _native_fee_curve(path.venue, path.receipt, price, path.step)
        slope = path.step * (1 - price) - fee
        if slope <= 0:
            raise ValueError('fee_sizing_range_unverified')
        first = max(1, path.minimum_ticks - prefix, ceil((target - baseline - error) / slope))
        if posted:
            # The model prices a requested quantity at the posted ask. Its
            # sizing domain is independent of observed quantity. Neither the
            # receipt nor the reported available levels are changed.
            margin = scanner_kalshi.DIRECT_PRECISION if path.kalshi_rate is not None else error
            count = max(first, ceil((target + margin) / slope))
            path.levels = [(price, count)]
        for ticks in range(prefix + first, prefix + count + 1):
            fill, gross = path.order(ticks)
            if gross - fill[0] >= target:
                return ticks, fill, gross
        prefix += count
        baseline += count * slope
    return None


def price_path(result, receipt, at, expected, price_limit, fees_enabled, target):
    """Authenticate one native book and fee schedule before either sizing rule."""
    if not receipt:
        result.update(reason='no_book_receipt')
        return None
    _result_fields(result, receipt)
    if receipt.get('reason'):
        result.update(reason=receipt['reason'])
        return None
    if receipt['venue'] not in VENUES or target <= 0:
        raise ValueError('depth_contract_outside_scope')
    contract = execution_contract.validate_receipt(receipt, at, expected)
    if receipt.get('lifecycle_valid_until') and stamp(receipt['lifecycle_valid_until']) <= at:
        raise ValueError('native_market_halted')
    if not receipt['levels']:
        if receipt['complete'] is True:
            result.update(status='confirmed_empty', size_status='confirmed_empty',
                          available_native_quantity='0', available_purchase_usd='0', reason='confirmed_empty')
        else:
            result.update(reason='truncated')
        return None
    ask = F(receipt['levels'][0]['price'])
    limit = ask if price_limit is None else F(price_limit)
    if not 0 < limit < 1:
        raise ValueError('depth_price_limit_invalid')
    _, ladder, levels, _ = _book(receipt, limit, bands=receipt['price_bands'])
    step = F(receipt['quantity_increment'])
    if (step not in (F('.01'), 1) or F(receipt['payout_usd']) != 1
            or any(size % step for _, size, _ in levels)):
        raise ValueError('depth_quantity_grid_unverified')
    complete = receipt['complete'] is True or ladder[-1][0] > limit
    _availability(result, levels, payout=F(1), complete=complete)
    quantity = ladder[0][1]
    result.update(limit_price=wire(limit), best_price=wire(ask), quantity_increment=wire(step),
                  best_level_quantity=wire(quantity), best_level_purchase_usd=wire(ask * quantity),
                  quantity_unit='native_contracts', posted_odds=american(1 / ask))
    if not levels:
        result.update(status='above_limit', size_status='above_limit', reason='above_limit')
        return None
    if fees_enabled is not True:
        raise ValueError('fee_mode_disabled')
    result.update(_fee_terms(receipt, at))
    execution_contract.completed_game_equality(contract)
    path = _PricePath(receipt, levels)
    path.bound = True
    return path


def evaluate(receipt, *, at, probability, expected, price_limit=None, fees_enabled=True,
             target=TARGET, probabilities=None, cashflow_rules=None):
    """Without a limit, price a target at the ask even if thin.

    With a limit, size only over actual eligible levels. Missing reference
    evidence need not erase an independently established depth result.
    """
    at, target = stamp(at), F(target)
    posted = price_limit is None
    result = dict(version=VERSION, sizing_mode='fixed_profit', target_profit_usd=wire(target),
                  as_of=at.isoformat(), cashflow_scope='completed_full_game', actual_fills=None,
                  price_limit_policy='posted_ask' if posted else 'original_or_better',
                  price_model=posted, status='unknown', size_status='unknown', reason=None,
                  target_status='unknown', full_size_supported=False, modeled_net_ev=None,
                  eligible=False, supported_eligible=False, qualifies=False)
    try:
        path = price_path(result, receipt, at, expected, price_limit, fees_enabled, target)
        if path is None:
            return result
        complete = not result['availability_is_lower_bound']
        ask, quantity = path.levels[0][0], F(result['best_level_quantity'])
        step, contract = path.step, receipt['contract']
        order = _first_order(path, posted=posted, target=target)
        if order is None:
            if not complete or posted:
                return dict(result, reason='truncated' if not posted else 'fee_sizing_range_unverified')
            return dict(result, status='partial_size', size_status='partial_size',
                        target_status='shortage', reason='insufficient_displayed_size')
        ticks, fill, gross = order
        _size_value(result, ticks, gross, fill, path)
        full = not posted or ticks * step <= quantity
        size = 'full_size' if full else 'partial_size' if complete else 'unknown'
        result.update(size_status=size, target_status='supported' if full else 'shortage' if complete else 'unknown',
                      full_size_supported=full, modeled_win_receipt_usd=wire(gross),
                      effective_odds=american(gross / fill[0]), modeled_settlement_fee_usd='0')
        if posted:
            result['at_price_liquidity'] = dict(status='observed' if complete else 'lower_bound',
                total_purchase_usd=wire(ask * quantity),
                remaining_purchase_usd=wire(ask * (quantity - ticks * step)) if full else None)
        partition, rules = execution_contract.settled_partition(contract, probability, probabilities, cashflow_rules)
        cash, ev, score = _execution_values(partition, rules, fill, gross)
        result.update(status='price_model' if posted else 'full_size', modeled_cashflows=cash,
                      modeled_probabilities={name: wire(p) for name, p in partition.items()},
                      modeled_expected_profit_usd=wire(fill[0] * ev), modeled_net_ev=wire(ev),
                      modeled_score=wire(score), eligible=full and ev >= 0, supported_eligible=full and ev >= 0,
                      qualifies=posted and target == TARGET and qualifies(ask, ev))
    except (ArithmeticError, AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        result['reason'] = str(exc) if isinstance(exc, ValueError) and str(exc).isidentifier() else 'depth_inputs_invalid'
    return result
