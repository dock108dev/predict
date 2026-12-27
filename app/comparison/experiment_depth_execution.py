"""Exact fixed-profit paper fills over one cutoff-admitted public book."""

from bisect import bisect_left
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_HALF_UP
from fractions import Fraction as F
from math import ceil, floor

from app.fees.engine import kalshi_fill_rounding, quadratic_fee, rounded
from app.storage.store import stamp

from . import current_pregame, execution_contract, fixed_profit, scanner_kalshi, scanner_polymarket
from .cashflows import exact_wire as wire
from .pregame_valuation import _cash_state, american, score, under_budget

VERSION = "public-depth-fixed-profit-1"
FIXED_PROFIT_VERSION = "public-depth-fixed-profit-2"
NATIVE_FIXED_PROFIT_VERSION = "official-native-depth-fixed-profit-1"
STAKE_VERSION = "public-depth-requested-stake-1"
POSTED_PROFIT_VERSION = "public-depth-posted-profit-1"
NOVIG_PHASE_FEE_VERSION = "novig_v3_phase_vwap_2026"
NOVIG_RETAIL_FEE_VERSION = "novig_retail_phase_vwap_half_up_2026"
NOVIG_FILL_ROUNDING = {
    NOVIG_PHASE_FEE_VERSION: ROUND_CEILING,
    NOVIG_RETAIL_FEE_VERSION: ROUND_HALF_UP,
}
NOVIG_PRICE_BANDS = (("0.001", "0.050", "0.001"), ("0.055", "0.945", "0.005"),
                     ("0.950", "0.999", "0.001"))
_BOOK_ERRORS = (ArithmeticError, KeyError, TypeError, ValueError)


def native_limit(quote_price, bands):
    """Highest legal buy price at or below the exact frozen quote."""
    eligible = []
    for start, end, step in (tuple(map(F, band)) for band in bands):
        if not 0 <= start <= end <= 1 or step <= 0:
            raise ValueError("depth_price_grid_unverified")
        if quote_price >= start:
            ticks = (min(quote_price, end) - start) // step
            point = start + ticks * step
            eligible.append(point - step if point == 1 else point)
    return max(eligible, default=F(0))


@dataclass(frozen=True)
class Order:
    price: F
    quantity: int
    per_contract_fee: F
    individually_identified: bool

    def fee(self, quantity, precision, *, fragmented):
        # Every price level in the individual book is complete and the market
        # preserves maker priority. For catalog-only data bound the unknown
        # split between one fill and one maker fill per native contract.
        if fragmented and not self.individually_identified:
            return ceil(self.per_contract_fee / precision) * precision * quantity
        return ceil(self.per_contract_fee * quantity / precision) * precision


class NovigFill:
    def __init__(self, orders, *, payout, precision, fragmented, coefficient=None, fee_version=None):
        self.orders = orders
        self.payout = payout
        self.precision = precision
        self.fragmented = fragmented
        self.aggregate_rounding = NOVIG_FILL_ROUNDING.get(fee_version)
        self.aggregate_coefficient = coefficient if self.aggregate_rounding else None
        self.quantity = [0]
        self.purchase = [F(0)]
        self.fees = [F(0)]
        for order in orders:
            self.quantity.append(self.quantity[-1] + order.quantity)
            self.purchase.append(self.purchase[-1] + order.price * payout * order.quantity)
            if self.aggregate_coefficient is None:
                self.fees.append(self.fees[-1] + order.fee(order.quantity, precision, fragmented=fragmented))

    def aggregate_fee(self, purchase, quantity):
        average = purchase / (self.payout * quantity)
        raw = self.aggregate_coefficient * purchase * (1 - average)
        return rounded(raw, self.precision, self.aggregate_rounding)

    def amounts(self, quantity):
        previous = bisect_left(self.quantity, quantity) - 1
        order = self.orders[previous]
        take = quantity - self.quantity[previous]
        purchase = self.purchase[previous] + order.price * self.payout * take
        if self.aggregate_coefficient is not None:
            return purchase, self.aggregate_fee(purchase, quantity)
        fee = self.fees[previous] + order.fee(take, self.precision, fragmented=self.fragmented)
        return purchase, fee

    def profit(self, quantity):
        return quantity * self.payout - sum(self.amounts(quantity))

    def nearest(self, target, next_profit_tick):
        # Gross increments and fee rounding align to the same millicent grid.
        # A fee increment can leave net profit flat, but cannot push it down.
        available = self.quantity[-1]
        first_at_target = bisect_left(range(1, available + 1), target, key=self.profit) + 1
        quantities = []
        if first_at_target <= available:
            quantities.append(first_at_target)
        if first_at_target > 1:
            lower_profit = self.profit(first_at_target - 1)
            # Use the first occurrence of a plateau for the commitment tie.
            quantities.append(bisect_left(range(1, first_at_target), lower_profit, key=self.profit) + 1)
        chosen = min((quantity for quantity in quantities if self.profit(quantity) > 0), default=None,
            key=lambda quantity: fixed_profit.preference(self.profit(quantity), sum(self.amounts(quantity)),
                                                         quantity, target))
        if chosen is None:
            return None, False
        next_profit = self.profit(available) + next_profit_tick
        full = first_at_target <= available or (next_profit >= target
            and abs(target - self.profit(chosen)) <= abs(target - next_profit))
        return chosen, full

    def detail(self, quantity):
        remaining = quantity
        legs, trace = [], []
        for order in self.orders:
            take = min(remaining, order.quantity)
            legs.append((order.price, take * self.payout))
            if self.aggregate_coefficient is None:
                trace.append(dict(price=wire(order.price), native_quantity=str(take),
                    fee_usd=wire(order.fee(take, self.precision, fragmented=self.fragmented)),
                    order_split="individual" if order.individually_identified else
                                "max_fragmentation_bound" if self.fragmented else "single_fill_bound"))
            remaining -= take
            if not remaining:
                break
        purchase, fee = self.amounts(quantity)
        if self.aggregate_coefficient is not None:
            trace.append(dict(price=wire(purchase / (quantity * self.payout)), native_quantity=str(quantity),
                              fee_usd=wire(fee), order_split="volume_weighted_fill"))
        return purchase + fee, legs, purchase, fee, F(0), {}, trace


def _book(receipt, quote_price, *, bands):
    if receipt['venue'] == 'prophetx':
        prices = frozenset(map(F, receipt['legal_prices']))
        if not prices or not all(0 < price < 1 for price in prices):
            raise ValueError('depth_price_grid_unverified')
        best_limit = max((price for price in prices if price <= quote_price), default=F(0))
    else:
        prices = None
        best_limit = native_limit(quote_price, bands)
    polymarket_max = native_limit(F(1), bands) if receipt['venue'] == 'polymarket_us' else None
    # native_limit validated every band above. For a uniform ladder test
    # membership directly rather than rounding each exact price down again.
    uniform = prices is None and isinstance(bands, (list, tuple)) and len(bands) == 1
    if uniform:
        start, end, tick = map(F, bands[0])
    levels = []
    previous = F(0)
    for level in receipt["levels"]:
        price, quantity = F(level["price"]), F(level["quantity"])
        orders = tuple(map(F, level["orders"])) if "orders" in level else None
        if (not 0 < price < 1 or quantity <= 0 or price <= previous
                or (orders is not None and (sum(orders) != quantity or any(size <= 0 for size in orders)))):
            raise ValueError("depth_book_invalid")
        previous = price
        # Polymarket US can append worse asks above its reviewed execution grid.
        # They prove the retained ladder crossed the limit but cannot be filled
        # in this model. A book without an admitted best price still fails closed.
        if polymarket_max is not None and levels and price > polymarket_max:
            continue
        if uniform:
            on_grid = start <= price <= end and (price - start) % tick == 0
        else:
            on_grid = price in prices if prices is not None else price == native_limit(price, bands)
        if not on_grid:
            raise ValueError("depth_book_invalid")
        levels.append((price, quantity, orders))
    # Every order at a retained price is included. A discarded worse level
    # or a last retained price at the limit proves no better level is hidden.
    complete = receipt["complete"] is True or bool(levels and previous >= best_limit)
    return best_limit, levels, [(p, q, orders) for p, q, orders in levels if p <= best_limit], complete


def _availability(result, eligible, *, payout, complete, stake_units=False):
    def purchase(price, quantity):
        return quantity if stake_units else price * quantity * payout

    result.update(available_native_quantity=wire(sum((q for _, q, _ in eligible), F(0))),
        available_purchase_usd=wire(sum((purchase(p, q) for p, q, _ in eligible), F(0))),
        available_gross_win_profit_usd=wire(sum(((1 / p - 1) * purchase(p, q) for p, q, _ in eligible), F(0))),
        availability_is_lower_bound=not complete)


def _unknown(result, reason):
    result.update(status="unknown", eligible=False, reason=reason)
    return result, None


def _modeled(result, quantity, payout, fill, probability):
    commitment, _, purchase, fee, _, _, trace = fill
    win = quantity * payout - commitment
    ev = probability * quantity * payout / commitment - 1 if probability is not None else None
    result.update(modeled_native_quantity=wire(F(quantity)),
        modeled_average_price=wire(purchase / (quantity * payout)),
        modeled_fee_usd=wire(fee), modeled_stake_usd=wire(commitment), modeled_purchase_usd=wire(purchase),
        modeled_win_profit_usd=wire(win), modeled_net_ev=wire(ev), modeled_fills=trace)
    return ev


def _novig_orders(receipt, eligible):
    payout = F(receipt["payout_usd"])
    if payout != F("0.01") or F(receipt["quantity_increment"]) != 1:
        raise ValueError("depth_quantity_grid_unverified")
    terms = receipt["fee"]
    if terms.get("model") != "novig_v3" or terms.get("coefficient") is None:
        raise ValueError(terms.get("reason") or "fee_schedule_unverified")
    coefficient, precision = F(terms["coefficient"]), F(terms["round_usd"])
    if not 0 <= coefficient <= 1 or precision != F("0.00001"):
        raise ValueError("fee_schedule_unverified")

    orders = []
    for price, quantity, sizes in eligible:
        for size in (sizes if sizes is not None else (quantity,)):
            if size.denominator != 1:
                raise ValueError("depth_quantity_grid_unverified")
            orders.append(Order(price, int(size), coefficient * price * (1 - price) * payout, sizes is not None))
    return payout, coefficient, precision, orders


def _novig_depth(result, receipt, quote_price, *, target, minimum, probability):
    payout = F(receipt["payout_usd"])
    if payout != F("0.01") or F(receipt["quantity_increment"]) != 1:
        raise ValueError("depth_quantity_grid_unverified")
    limit, levels, eligible, complete = _book(receipt, quote_price, bands=NOVIG_PRICE_BANDS)
    _availability(result, eligible, payout=payout, complete=complete)
    result.update(limit_price=wire(limit), best_price=wire(levels[0][0]) if levels else None)
    if not eligible:
        if not complete:
            return _unknown(result, "truncated")
        result.update(status="above_limit" if levels else "confirmed_empty", eligible=False, reason=None)
        return result, None

    try:
        payout, coefficient, precision, orders = _novig_orders(receipt, eligible)
    except ValueError as exc:
        if str(exc) != "depth_quantity_grid_unverified":
            return _unknown(result, str(exc))
        raise

    # At or below the limit a single additional legal contract has at least
    # this much net win. A missing next tick only matters if it can improve
    # the existing fixed-profit nearest-size result.
    next_fee = coefficient * limit * (1 - limit) * payout
    next_tick = payout * (1 - limit) - ceil(next_fee / precision) * precision
    conservative = NovigFill(orders, payout=payout, precision=precision, fragmented=True,
                             coefficient=coefficient, fee_version=receipt['fee'].get('version'))
    aggregate = conservative.aggregate_coefficient
    if aggregate is not None:
        # Bound the marginal VWAP fee by starting at the cheapest possible
        # running average and ending at the highest legal eligible price.
        best = orders[0].price
        max_slope = max(best * (1 - best), limit * (1 - 2 * best) + best**2)
        if ceil(aggregate * payout * max_slope / precision) * precision > payout * (1 - limit):
            return _unknown(result, 'fee_sizing_range_unverified')
        available = conservative.quantity[-1]
        purchase, entry = conservative.amounts(available)
        next_fee = conservative.aggregate_fee(purchase + payout * limit, available + 1)
        next_tick = payout * (1 - limit) - (next_fee - entry)
    quantity, full = conservative.nearest(target, next_tick)
    if quantity is None:
        if aggregate is None and coefficient and any(not order.individually_identified for order in orders):
            return _unknown(result, "fee_rounding_ambiguous")
        return _unknown(result, "truncated") if not complete else (dict(result,
            status="partial_size", eligible=False, reason="positive_net_win_unavailable"), None)
    modeled = conservative.detail(quantity)
    commitment, _, purchase, *_ = modeled
    ev = _modeled(result, quantity, payout, modeled, probability)
    passes_ev = minimum is None or ev >= minimum

    if aggregate is None and coefficient and any(not order.individually_identified for order in orders):
        optimistic = NovigFill(orders, payout=payout, precision=precision, fragmented=False)
        lower_quantity, lower_full = optimistic.nearest(target, next_tick)
        lower_commitment = sum(optimistic.amounts(quantity))
        lower_ev = probability * payout * quantity / lower_commitment - 1 if probability is not None else None
        lower_passes_ev = minimum is None or lower_ev >= minimum
        result["fee_lower_bound_usd"] = wire(lower_commitment - purchase)
        result["fee_is_upper_bound"] = lower_commitment != commitment
        result["fee_detail_needed"] = (lower_quantity != quantity or lower_commitment != commitment
                                       or lower_full != full)
        if full != lower_full or (full and passes_ev != lower_passes_ev):
            return _unknown(result, "fee_rounding_ambiguous")

    if not full and not complete:
        return _unknown(result, "truncated")
    result.update(status="full_size" if full else "partial_size", eligible=full and passes_ev,
        reason="net_ev_below_minimum" if full and not passes_ev else None)
    return result, modeled if full else None


def _native_fee_curve(venue, receipt, price, step):
    terms = receipt["fee"]
    if venue == "polymarket_us" and terms.get("model") == "polymarket_us_standard_taker_bound":
        if terms.get('coefficient') is None or not 0 <= F(terms['coefficient']) <= 1:
            raise ValueError(terms.get('reason') or 'fee_schedule_unverified')
        return F(terms['coefficient']) * price * (1 - price) * step, F('0.005')
    if venue == "kalshi" and terms.get("model") == "kalshi_direct_taker_bound":
        model = dict(fee=terms["terms"], grid=dict(price_ranges=receipt["price_bands"]))
        # A 100-tick block aligns the scanner's published fee bound to the
        # balance grid, even if each legal order tick is 0.01 contracts.
        charge = scanner_kalshi.entry_fee(model, [(step * 100, price)]) / 100
        return charge, scanner_kalshi.DIRECT_PRECISION
    raise ValueError("fee_schedule_unverified")


def _bands(receipt):
    if receipt['venue'] == 'novig':
        return NOVIG_PRICE_BANDS
    if receipt['venue'] == 'prophetx':
        return ()
    return receipt['price_bands']


def _round_cents(value):
    """Upper bound for positive nearest-cent rounding at a midpoint."""
    return F(floor(value * 100 + F(1, 2)), 100)


class _StakePath:
    """Price-time prefixes, expressed in the venue's own order increments."""

    def __init__(self, receipt, levels, *, fragmented=True, fees_enabled=True):
        self.receipt = receipt
        self.fees_enabled = fees_enabled
        self.venue = receipt['venue']
        self.stake_units = self.venue == 'prophetx'
        self.payout = F(1) if self.stake_units else F(receipt['payout_usd'])
        self.step = F(receipt['quantity_increment'])
        minimum = F(receipt.get('quantity_minimum', self.step))
        if not 0 < self.step <= minimum or minimum % self.step:
            raise ValueError('depth_quantity_grid_unverified')
        self.minimum_ticks = int(minimum / self.step)
        self.levels = [(ask, size // self.step) for ask, size, _ in levels if size >= self.step]
        self.total_ticks = sum(number for _, number in self.levels)
        self.curves = {}
        self.bound = False
        self.novig = None
        self.kalshi_rate = None
        if self.venue == 'novig':
            if not fees_enabled:
                receipt = dict(receipt,fee=dict(model='novig_v3',coefficient='0',round_usd='0.00001'))
            payout, coefficient, precision, orders = _novig_orders(receipt, levels)
            self.novig = NovigFill(orders, payout=payout, precision=precision, fragmented=fragmented,
                                   coefficient=coefficient, fee_version=receipt['fee'].get('version'))
            self.bound = bool(self.novig.aggregate_coefficient is None and coefficient
                              and any(not order.individually_identified for order in orders))
        elif self.stake_units:
            if receipt.get('quantity_unit') != 'usd_stake' or self.step != F('0.01') or minimum < 1:
                raise ValueError('depth_quantity_grid_unverified')
            fee = receipt['fee']
            if fees_enabled and (fee.get('model') != 'prophetx_market_commission' or not fee.get('schedule_revision')
                    or fee.get('rounding') != 'nearest_cent_profit_then_commission'
                    or not 0 <= F(fee['rate']) <= 1):
                raise ValueError(fee.get('reason') or 'prophetx_account_fee_schedule_unverified')
            self.bound = fees_enabled
        elif self.payout != 1:
            raise ValueError('depth_quantity_grid_unverified')
        elif self.venue == 'kalshi' and fees_enabled and receipt['fee'].get('model') == scanner_kalshi.DIRECT_ORDER_MODEL:
            self.kalshi_rate = F(receipt['fee']['coefficient'])
            if self.kalshi_rate < 0:
                raise ValueError('fee_schedule_unverified')
        else:
            self.bound = True

    def direct_fee(self, ask, take, carry):
        size = take * self.step
        raw = quadratic_fee(self.kalshi_rate, size, ask)
        trade, rounding, rebate, carry = kalshi_fill_rounding(
            -ask * size, raw, scanner_kalshi.DIRECT_PRECISION, carry)
        return trade + rounding - rebate, carry

    def order(self, ticks):
        if self.novig:
            fill = self.novig.detail(ticks)
            return fill, ticks * self.payout
        remaining = ticks
        legs, trace = [], []
        purchase, gross, entry, commission = F(0), F(0), F(0), F(0)
        rounding_carry = F(0)
        for ask, available in self.levels:
            take = min(remaining, available)
            size = take * self.step
            cost = size if self.stake_units else ask * size
            face = size / ask if self.stake_units else size
            purchase += cost
            gross += face
            leg_fee = F(0)
            if self.kalshi_rate is not None:
                leg_fee, rounding_carry = self.direct_fee(ask, take, rounding_carry)
            elif self.fees_enabled and self.venue == 'kalshi':
                if ask not in self.curves:
                    self.curves[ask] = _native_fee_curve(self.venue, self.receipt, ask, self.step)
                rate, precision = self.curves[ask]
                leg_fee = ceil(rate * take / precision) * precision
            elif self.fees_enabled and self.venue == 'polymarket_us':
                terms = self.receipt['fee']
                _native_fee_curve(self.venue, self.receipt, ask, self.step)
                fills = [(quantity, price) for price, quantity in legs] + [(size, ask)]
                leg_fee = scanner_polymarket.entry_fee(dict(fee=terms), fills) - entry
            entry += leg_fee
            trace.append(dict(price=wire(ask), native_quantity=wire(size), fee_usd=wire(leg_fee)))
            legs.append((ask, face))
            remaining -= take
            if not remaining:
                break
        if self.stake_units:
            # The public rule does not name midpoint direction. Use the
            # lower possible winning credit and upper possible commission.
            raw_profit = gross - purchase
            profit = F(ceil(raw_profit * 100 - F(1, 2)), 100)
            gross = purchase + profit
            commission = (_round_cents(F(self.receipt['fee']['rate']) * _round_cents(raw_profit))
                          if self.fees_enabled else F(0))
        cash = dict(settlement_fee_usd={'win': wire(commission)}) if commission else {}
        return (purchase + entry, legs, purchase, entry, F(0), cash, trace), gross

    def budget(self, amount):
        if self.total_ticks < self.minimum_ticks:
            return None

        def commitment(ticks):
            # NovigFill.detail uses the same prefix sums and rounding. Only
            # the winning size needs a per-leg trace and wire formatting.
            if self.novig:
                purchase, fee = self.novig.amounts(ticks)
                return purchase + fee, ticks
            return self.order(ticks)[0][0], ticks

        solved = under_budget(commitment, amount, self.minimum_ticks, self.total_ticks)
        if solved is None:
            return None
        ticks, _ = solved
        fill, gross = self.order(ticks)
        # If a displayed increment still fits, the binary search used it. For
        # an unseen next level assume only its cheapest possible acquisition.
        next_purchase = self.step if self.stake_units else self.levels[-1][0] * self.step * self.payout
        full = ticks < self.total_ticks or fill[0] + next_purchase > amount
        return ticks, fill, gross, full


def _result_fields(result, receipt):
    result.update({key: receipt[key] for key in ('venue', 'event_id', 'market_id', 'outcome_id',
        'opposite_outcome_id', 'receipt_id', 'receipt_ids', 'receipt_refs', 'contract_id', 'binding_revision',
        'binding_method', 'market_revision', 'identity_revision', 'source_health', 'sequence') if key in receipt})
    result.update(book_received_at=receipt.get('received_at'), book_source_at=receipt.get('source_at'),
                  book_valid_until=receipt.get('valid_until'), book_complete=receipt.get('complete'))


def _size_value(result, ticks, gross, fill, path):
    committed, _, purchase, entry, reserve, cash, trace = fill
    win = _cash_state('win', ordinary_win=gross, stake=purchase, committed=committed,
                      entry=entry, reserve=reserve, fee_terms=cash, settlement={})[1]
    loss = _cash_state('loss', ordinary_win=gross, stake=purchase, committed=committed,
                       entry=entry, reserve=reserve, fee_terms=cash, settlement={})[1]
    result.update(modeled_native_quantity=wire(ticks * path.step), modeled_average_price=wire(purchase / gross),
                  modeled_win_profit_usd=win['net_profit_usd'], modeled_loss_usd=loss['net_profit_usd'],
                  modeled_stake_usd=wire(committed),
                  modeled_purchase_usd=wire(purchase), modeled_fee_usd=win['total_fee_usd'],
                  modeled_entry_fee_usd=wire(entry), fee_is_upper_bound=path.bound, modeled_fills=trace)
    if path.kalshi_rate is not None:
        result['fee_model'] = scanner_kalshi.DIRECT_ORDER_MODEL


def _execution_values(partition, settlement_rules, fill, gross):
    committed, _, purchase, entry, reserve, fees, _ = fill
    settlement = dict(venue_rules=dict(cashflow_states=settlement_rules))
    cash = {state: _cash_state(state, ordinary_win=gross, stake=purchase, committed=committed,
            entry=entry, reserve=reserve, fee_terms=fees, settlement=settlement)[1] for state in partition}
    returns = {state: F(detail['net_return']) for state, detail in cash.items()}
    ev = sum(probability * returns[state] for state, probability in partition.items())
    return cash, ev, score(partition, returns, ev)


def evaluate_at_payout(receipt, *, at, payout_target, price_limit, expected, fees_enabled,
                       settlement_rules):
    """Size a matched leg to at least a target face payout at its saved limit."""
    result = dict(status='unavailable', reason=None, price_limit=wire(price_limit))
    try:
        if receipt.get('reason'):
            return dict(result, reason=receipt['reason'])
        execution_contract.validate_receipt(receipt, at, expected)
        stake_units = receipt['venue'] == 'prophetx'
        unit_payout = F(1) if stake_units else F(receipt['payout_usd'])
        if not 0 < price_limit < 1 or payout_target <= 0 or unit_payout <= 0:
            raise ValueError('depth_price_limit_invalid')
        _, _, levels, complete = _book(receipt, price_limit, bands=_bands(receipt))
        _availability(result, levels, payout=unit_payout, complete=complete, stake_units=stake_units)
        result['quantity_unit'] = 'usd_stake' if stake_units else 'native_contracts'
        if not levels:
            return dict(result, reason='no_displayed_size_at_saved_price' if complete else 'truncated')
        path = _StakePath(receipt, levels, fees_enabled=fees_enabled)
        if path.total_ticks < path.minimum_ticks:
            return dict(result, reason='depth_below_minimum_order' if complete else 'truncated')

        def gross_at(ticks):
            return path.order(ticks)[1] if stake_units else ticks * path.step * unit_payout

        maximum = gross_at(path.total_ticks)
        result['supported_payout_usd'] = wire(maximum)
        if maximum < payout_target:
            return dict(result, reason='insufficient_displayed_size' if complete else 'truncated')
        grid = range(path.minimum_ticks, path.total_ticks + 1)
        ticks = grid[bisect_left(grid, payout_target, key=gross_at)]
        fill, gross = path.order(ticks)
        _size_value(result, ticks, gross, fill, path)
        committed, _, purchase, entry, reserve, fees, _ = fill
        settlement = dict(venue_rules=dict(cashflow_states=settlement_rules))
        result['cashflows'] = {state: _cash_state(state, ordinary_win=gross, stake=purchase,
            committed=committed, entry=entry, reserve=reserve, fee_terms=fees, settlement=settlement)[1]
            for state in ('win', 'loss', *settlement_rules)}
        result['gross_win_payout_usd'] = wire(gross)
        if receipt['venue'] == 'novig' and path.bound:
            lower = _StakePath(receipt, levels, fragmented=False).order(ticks)[0][3]
            result.update(fee_lower_bound_usd=wire(lower), fee_is_upper_bound=entry != lower)
        return dict(result, status='supported')
    except _BOOK_ERRORS as exc:
        return dict(result, reason=str(exc) if isinstance(exc, ValueError) else 'depth_inputs_invalid')


def evaluate_at_stake(receipt, *, at, stake, probability, minimum, price_limit=None,
                      probabilities=None, cashflow_rules=None, expected=None, fees_enabled=True):
    """Size a requested cash outlay on exact current depth and price its own EV."""
    at, stake, minimum = stamp(at), F(stake), F(minimum)
    if stake <= 0 or (stake * 100).denominator != 1:
        raise ValueError('depth_requested_stake_invalid')
    result = dict(version=STAKE_VERSION, as_of=at.isoformat(), intended_stake_usd=wire(stake),
        size_status='unknown', full_size_supported=False, eligible=False, supported_eligible=False,
        price_limit_policy='native_discovery' if price_limit is None else 'explicit_limit',
        cashflow_scope='completed_full_game', actual_fills=None)
    if not receipt:
        return _unknown(result, 'no_book_receipt')[0]
    _result_fields(result, receipt)
    try:
        if receipt.get('reason') and not receipt.get('catalog_lower_bound'):
            return _unknown(result, receipt['reason'])[0]
        contract = execution_contract.validate_receipt(receipt, at, expected)
        stake_units = receipt['venue'] == 'prophetx'
        payout = F(1) if stake_units else F(receipt['payout_usd'])
        requested_limit = F(1) if price_limit is None else F(price_limit)
        if not 0 < requested_limit <= 1:
            raise ValueError('depth_price_limit_invalid')
        limit, levels, eligible, complete = _book(receipt, requested_limit, bands=_bands(receipt))
        _availability(result, eligible, payout=payout, complete=complete and not receipt.get('reason'),
                      stake_units=stake_units)
        result.update(quantity_unit='usd_stake' if stake_units else 'native_contracts', limit_price=wire(limit),
                      best_price=wire(levels[0][0]) if levels else None)
        if eligible:
            ask, quantity, _ = eligible[0]
            result.update(best_level_quantity=wire(quantity),
                          best_level_purchase_usd=wire(quantity if stake_units else ask * quantity * payout))
        if receipt.get('reason'):
            return _unknown(result, receipt['reason'])[0]
        if not eligible:
            if not complete:
                return _unknown(result, 'truncated')[0]
            size = 'above_limit' if levels else 'confirmed_empty'
            return dict(result, size_status=size, status=size, reason=None)
        path = _StakePath(receipt, eligible, fees_enabled=fees_enabled)
        proposal = path.budget(stake)
        if not proposal:
            if not complete and path.total_ticks < path.minimum_ticks:
                return _unknown(result, 'truncated')[0]
            return dict(result, status='partial_size', size_status='partial_size', reason='depth_below_minimum_order')
        ticks, fill, gross, full = proposal
        _size_value(result, ticks, gross, fill, path)
        status = 'full_size' if full else 'partial_size' if complete else 'unknown'
        result.update(size_status=status, full_size_supported=full)
        try:
            partition, rules = execution_contract.settled_partition(contract, probability, probabilities, cashflow_rules)
        except _BOOK_ERRORS as exc:
            return _unknown(result, str(exc) if isinstance(exc, ValueError) else 'depth_settlement_unverified')[0]
        cash, ev, opportunity = _execution_values(partition, rules, fill, gross)
        result.update(modeled_net_ev=wire(ev), modeled_score=wire(opportunity), modeled_cashflows=cash,
                      modeled_expected_profit_usd=wire(fill[0] * ev),
                      modeled_probabilities={key: wire(value) for key, value in partition.items()})
        if receipt['venue'] == 'novig' and path.bound:
            lower_path = _StakePath(receipt, eligible, fragmented=False)
            lower_fill, same_gross = lower_path.order(ticks)
            _, better_ev, _ = _execution_values(partition, rules, lower_fill, same_gross)
            lower_result = lower_path.budget(stake)
            result['fee_lower_bound_usd'] = wire(lower_fill[3])
            result['fee_is_upper_bound'] = fill[3] != lower_fill[3]
            if lower_result[-1] != full or (ev >= minimum) != (better_ev >= minimum):
                return _unknown(result, 'fee_rounding_ambiguous')[0]
        if status == 'unknown':
            return _unknown(result, 'truncated')[0]
        passed = ev >= minimum
        return dict(result, status=status if passed else 'below_ev_floor', eligible=full and passed,
                    supported_eligible=passed, reason=None if passed else 'net_ev_below_minimum')
    except _BOOK_ERRORS as exc:
        return _unknown(result, str(exc) if isinstance(exc, ValueError) else 'depth_inputs_invalid')[0]


def _nearest_segment(quote_at, *, lower, upper, target, baseline, slope, error):
    """Apply the original nearest-win rule within one price segment's fee envelope."""
    if slope <= 0 or upper < lower:
        return None
    center = (target - baseline) / slope
    seeds = {min(upper, max(lower, ticks)) for ticks in (floor(center), ceil(center))}

    def candidate(ticks):
        commitment, _, profit = quote_at(ticks)
        if profit <= 0:
            return None
        if abs(profit - (baseline + slope * ticks)) > error:
            raise ValueError("depth_fee_rounding_unverified")
        return fixed_profit.preference(profit, commitment, ticks, target), ticks

    seeded = min((choice for ticks in seeds if (choice := candidate(ticks)) is not None), default=None)
    # A positive nearest result can sit just after the first rounded fee. Use
    # the furthest end as a seed if the target-center samples are both zero.
    if seeded is None:
        seeded = candidate(upper)
    if seeded is None:
        return None
    distance = seeded[0][0]
    ahead = max(lower, ceil((target - baseline - distance - error) / slope))
    behind = min(upper, floor((target - baseline + distance + error) / slope))
    return min((choice for ticks in range(ahead, behind + 1) if (choice := candidate(ticks)) is not None),
               default=seeded)[1]


def posted_profit_unknown(target, reason):
    return dict(version=POSTED_PROFIT_VERSION, sizing_mode='fixed_profit', target_profit_usd=wire(F(target)),
                target_status='unknown', status='unknown', size_status='unknown', reason=reason,
                full_size_supported=False, eligible=False, supported_eligible=False, modeled_net_ev=None,
                at_price_liquidity=dict(status='unknown', profit_status='unknown', total_purchase_usd=None,
                    remaining_purchase_usd=None, total_net_win_profit_usd=None, remaining_net_win_profit_usd=None))


def _posted_profit_candidates(quote_at, first, last, target, unrounded_win_per_tick):
    if unrounded_win_per_tick is None or last - first <= 32:
        return range(first, last + 1)

    def profit_and_commitment(ticks):
        commitment, profit = quote_at(ticks)
        return profit, commitment

    return fixed_profit._plateau_neighbors(profit_and_commitment, target, first, last,
                                           unrounded_win_per_tick)


def _posted_profit_orders(path, price, target=None):
    """Return the smallest legal win meeting the target and the maximum displayed win."""
    last, first = path.total_ticks, path.minimum_ticks
    if last < first:
        return None, F(0)

    def quote_at(ticks):
        fill, gross = path.order(ticks)
        fee = F(fill[5].get('settlement_fee_usd', {}).get('win', '0'))
        return fill[0], gross - fill[0] - fee

    if path.novig:
        def profit_at(ticks):
            return quote_at(ticks)[1]

        maximum = max(F(0), profit_at(last))
        if target is None or maximum < target:
            return None, maximum
        grid = range(first, last + 1)
        return grid[bisect_left(grid, target, key=profit_at)], maximum

    gross_step = path.step * (1 / price - 1 if path.stake_units else 1 - price)
    if path.stake_units:
        rate = F(path.receipt['fee']['rate']) if path.fees_enabled else F(0)
        fee_step = rate * gross_step
        error = F('0.005') * (2 + rate if path.fees_enabled else 1)
    elif path.kalshi_rate is not None:
        fee_step = quadratic_fee(path.kalshi_rate, path.step, price)
        error = scanner_kalshi.DIRECT_PRECISION
    elif path.fees_enabled:
        fee_step, error = _native_fee_curve(path.venue, path.receipt, price, path.step)
    else:
        fee_step, error = F(0), F(0)
    slope = gross_step - fee_step
    if slope <= 0:
        return None, F(0)
    tail = quote_at(last)[1]
    if abs(tail - slope * last) > error:
        raise ValueError('depth_fee_rounding_unverified')
    # The upper fee envelope excludes earlier sizes that cannot match the
    # observed end profit. A rounded fee jump can make a nearby size better.
    first_possible_max = max(first, ceil((tail - error) / slope))
    monotone_charge = (None if path.stake_units else path.step if path.kalshi_rate is not None else gross_step)
    candidates = _posted_profit_candidates(quote_at, first_possible_max, last,
                                           gross_step * last + error + 1, monotone_charge)
    maximum, max_ticks = tail, last
    for ticks in candidates:
        profit = quote_at(ticks)[1]
        if abs(profit - slope * ticks) > error:
            raise ValueError('depth_fee_rounding_unverified')
        maximum, max_ticks = max((maximum, max_ticks), (profit, ticks))
    maximum = max(F(0), maximum)
    if target is None or maximum < target:
        return None, maximum
    seed = min(max_ticks, max(first, ceil((target + error) / slope)))
    commitment, seed_profit = quote_at(seed)
    if seed_profit < target:
        raise ValueError('depth_fee_rounding_unverified')
    first_possible = max(first, ceil((target - error) / slope))
    last_possible = min(last, floor((seed_profit + error) / slope))
    candidates = _posted_profit_candidates(quote_at, first_possible, last_possible, target, monotone_charge)
    best = seed_profit, commitment, seed
    for ticks in candidates:
        commitment, profit = quote_at(ticks)
        if abs(profit - slope * ticks) > error:
            raise ValueError('depth_fee_rounding_unverified')
        if profit >= target:
            best = min(best, (profit, commitment, ticks))
    return best[2], maximum


def _remaining_posted_level(level, consumed):
    price, quantity, orders = level
    remaining = quantity - consumed
    if orders is None:
        return price, remaining, None
    residual = []
    for order in orders:
        take = min(order, consumed)
        if order > take:
            residual.append(order - take)
        consumed -= take
    return price, remaining, tuple(residual)


def evaluate_at_posted_profit(receipt, *, at, target, probability, expected, fees_enabled):
    """Size a net-win target from only the best ask of the exact admitted book."""
    at, target = stamp(at), F(target)
    if target <= 0:
        raise ValueError('fixed_profit_target_invalid')
    result = posted_profit_unknown(target, 'no_book_receipt')
    if not receipt:
        return result
    _result_fields(result, receipt)
    depth = result['at_price_liquidity']
    try:
        reason = receipt.get('reason')
        if reason and not receipt.get('catalog_lower_bound'):
            return dict(result, reason=reason)
        contract = execution_contract.validate_receipt(receipt, at, expected)
        if not receipt['levels']:
            return dict(result, reason='confirmed_empty' if receipt['complete'] else 'truncated')
        price = F(receipt['levels'][0]['price'])
        limit, ladder, levels, _ = _book(receipt, price, bands=_bands(receipt))
        if not levels or limit != price:
            return dict(result, reason='depth_price_grid_unverified')
        level, = levels
        ask, quantity, _ = level
        stake_units = receipt['venue'] == 'prophetx'
        purchase_per_unit = F(1) if stake_units else ask * F(receipt['payout_usd'])
        total_purchase = quantity * purchase_per_unit
        complete = not reason and not receipt.get('catalog_only') and (receipt['complete'] or len(ladder) > 1)
        depth.update(status='observed' if complete else 'lower_bound', total_purchase_usd=wire(total_purchase))
        result.update(as_of=at.isoformat(), limit_price=wire(ask), price_limit_policy='posted_ask',
                      best_level_purchase_usd=wire(total_purchase), available_purchase_usd=wire(total_purchase),
                      best_level_quantity=wire(quantity), available_native_quantity=wire(quantity),
                      quantity_unit='usd_stake' if stake_units else 'native_contracts',
                      availability_is_lower_bound=not complete)
        if reason:
            return dict(result, reason=reason)
        execution_contract.completed_game_equality(contract)
        path = _StakePath(receipt, levels, fees_enabled=fees_enabled)
        ticks, maximum = _posted_profit_orders(path, ask, target)
        fee_bound = fees_enabled and path.bound
        optimistic_maximum = maximum
        maker_ambiguity = False
        if fee_bound and path.novig:
            alternate = _StakePath(receipt, levels, fees_enabled=fees_enabled, fragmented=False)
            alternate_ticks, optimistic_maximum = _posted_profit_orders(alternate, ask, target)
            maker_ambiguity = (ticks != alternate_ticks or bool(
                ticks and path.order(ticks)[0][0] != alternate.order(ticks)[0][0]))
            fee_bound = optimistic_maximum != maximum or maker_ambiguity
        elif fee_bound:
            optimistic_maximum = F(path.total_ticks) * path.step * (1 / ask - 1 if stake_units else 1 - ask)
            if stake_units:
                optimistic_maximum += F('0.005')
        depth.update(profit_status='lower_bound' if fee_bound or not complete else 'observed',
                     total_net_win_profit_usd=wire(maximum))
        if maximum < target or ticks is None:
            if not complete:
                return dict(result, reason='truncated')
            if optimistic_maximum >= target:
                return dict(result, reason='fee_rounding_ambiguous')
            return dict(result, target_status='shortage', status='partial_size', size_status='partial_size',
                        reason='insufficient_displayed_size')
        residual = _remaining_posted_level(level, ticks * path.step)
        residual_path = _StakePath(receipt, [residual], fees_enabled=fees_enabled)
        _, remaining_profit = _posted_profit_orders(residual_path, ask)
        depth.update(remaining_purchase_usd=wire(residual[1] * purchase_per_unit),
                     remaining_net_win_profit_usd=wire(remaining_profit))
        fill, gross = path.order(ticks)
        _size_value(result, ticks, gross, fill, path)
        result.update(target_status='supported', status='full_size', size_status='full_size', reason=None,
                      full_size_supported=True, fee_is_upper_bound=fee_bound,
                      modeled_win_receipt_usd=wire(fill[0] + F(result['modeled_win_profit_usd'])))
        if maker_ambiguity:
            return dict(result, reason='fee_rounding_ambiguous')
        try:
            partition, rules = execution_contract.settled_partition(contract, probability)
        except _BOOK_ERRORS as exc:
            return dict(result, reason=str(exc) if isinstance(exc, ValueError) else 'depth_settlement_unverified')
        _, ev, _ = _execution_values(partition, rules, fill, gross)
        return dict(result, modeled_net_ev=wire(ev), eligible=ev >= 0, supported_eligible=ev >= 0)
    except _BOOK_ERRORS as exc:
        return dict(result, reason=str(exc) if isinstance(exc, ValueError) else 'depth_inputs_invalid')


def evaluate_current_net_win(book, *, at, target, probability, expected, book_valid_until, fees_enabled=True):
    """Size a net-win target under the exact book's verified execution deadline."""
    if not book or not book_valid_until:
        return posted_profit_unknown(target, 'execution_book_unverified')
    return evaluate_at_posted_profit(
        dict(book, valid_until=stamp(book_valid_until).isoformat()), at=at, target=target,
        probability=probability, expected=expected, fees_enabled=fees_enabled,
    )


def _native_depth(result, receipt, quote_price, *, target, minimum, probability):
    venue = receipt["venue"]
    payout, step = F(receipt["payout_usd"]), F(receipt["quantity_increment"])
    min_quantity = F(receipt.get("quantity_minimum", step))
    if payout != 1 or not 0 < step <= min_quantity or min_quantity % step:
        raise ValueError("depth_quantity_grid_unverified")
    limit, levels, eligible, complete = _book(receipt, quote_price, bands=receipt["price_bands"])
    _availability(result, eligible, payout=payout, complete=complete)
    result.update(limit_price=wire(limit), best_price=wire(levels[0][0]) if levels else None)
    if not eligible:
        if not complete:
            return _unknown(result, "truncated")
        result.update(status="above_limit" if levels else "confirmed_empty", eligible=False, reason=None)
        return result, None

    quantity, purchase, fees, fee_basis = F(0), F(0), F(0), F(0)
    best, legs, trace = None, [], []
    max_profit = F(0)
    for ask, available, _ in eligible:
        ticks = available // step
        if not ticks:
            continue
        fee_slope, error = _native_fee_curve(venue, receipt, ask, step)
        basis = fee_basis if venue == "polymarket_us" else fees

        def quote_at(use):
            cost = purchase + use * step * ask
            if venue == "polymarket_us":
                fills = [(size, p) for p, size in legs] + [(use * step, ask)]
                fee = scanner_polymarket.entry_fee(dict(fee=receipt["fee"]), fills)
            else:
                fee = fees + ceil(fee_slope * use / error) * error
            return cost + fee, fee, quantity + use * step - cost - fee

        chosen = _nearest_segment(quote_at, lower=max(1, ceil((min_quantity - quantity) / step)),
            upper=ticks, target=target, baseline=quantity - purchase - basis,
            slope=step * (1 - ask) - fee_slope, error=error)
        if chosen is not None:
            commitment, entry, profit = quote_at(chosen)
            size = quantity + chosen * step
            rank = fixed_profit.preference(profit, commitment, size, target)
            max_profit = max(max_profit, profit)
            if best is None or rank < best[0]:
                detail = dict(price=wire(ask), native_quantity=wire(chosen * step), fee_usd=wire(entry - fees))
                best = rank, size, (commitment, [*legs, (ask, chosen * step)], commitment - entry,
                                    entry, F(0), {}, [*trace, detail])
        commitment, entry, end_profit = quote_at(ticks)
        max_profit = max(max_profit, end_profit)
        trace.append(dict(price=wire(ask), native_quantity=wire(ticks * step), fee_usd=wire(entry - fees)))
        legs.append((ask, ticks * step))
        quantity += ticks * step
        fees, purchase = entry, commitment - entry
        fee_basis += fee_slope * ticks
    if best is None:
        if not complete:
            return _unknown(result, "truncated")
        result.update(status="partial_size", eligible=False, reason="positive_net_win_unavailable")
        return result, None
    rank, quantity, fill = best
    ev = _modeled(result, quantity, payout, fill, probability)
    result["fee_is_upper_bound"] = True
    # Fee rounding need not be monotone on native 0.01-contract grids. Only a
    # proven crossing marks a full size below the target, unless the smallest
    # possible next legal increment is already farther away than this fill.
    next_fee, error = _native_fee_curve(venue, receipt, limit, step)
    min_next = end_profit + step * (1 - limit) - next_fee - 2 * error
    full = max_profit >= target or min_next - target >= rank[0]
    if not full and not complete:
        return _unknown(result, "truncated")
    passes_ev = ev >= minimum
    result.update(status="full_size" if full else "partial_size", eligible=full and passes_ev,
        reason="net_ev_below_minimum" if full and not passes_ev else None)
    return result, fill if full else None


def needs_book(receipt, *, quote_price, target=25, minimum=None, probability=None):
    """Ask for detail only when its tail or its maker split can change paper evidence."""
    if receipt.get("reason"):
        return False
    try:
        result, _ = _novig_depth({}, receipt, F(quote_price), target=F(target),
            minimum=F(minimum) if minimum is not None else None,
            probability=F(probability) if probability is not None else None)
    except _BOOK_ERRORS:
        return False
    return result.get("reason") in ("truncated", "fee_rounding_ambiguous") or bool(
        result.get("status") == "full_size" and result.get("fee_detail_needed"))


def _priced_calculation(offer, receipt, result, fill, *, at, game_key, target, version, ordinary_win=None):
    record, original = offer['record'], offer['calculation_payload']
    depth_fee = dict(classification='public_depth_fee_model', available=True, evidence=receipt['fee'])
    at = stamp(at)
    row, cost, terms = current_pregame.posted_contract(record, depth_fee, at=at, amount=fill[0])
    if cost != 1 / F(original['raw']['posted_decimal']):
        raise ValueError('depth_frozen_odds_mismatch')
    is_stake = receipt['venue'] == 'prophetx'
    step = F(receipt['quantity_increment'])
    terms.update(kind='exchange', increment=wire(step if is_stake else F(receipt['payout_usd']) * step))
    calculation = current_pregame.posted_calculation(record, original['reference'], depth_fee, at=at,
        game_key=game_key, amount=fill[0], contract=(row, cost, terms), fill=fill, evidence=receipt['fee'],
        ordinary_win=ordinary_win)
    calculation['sizing'] = dict(mode='fixed_profit', rule=fixed_profit.RULE, execution_rule=version,
        target_profit_usd=wire(target), modeled_win_profit_usd=result['modeled_win_profit_usd'],
        profit_difference_usd=wire(F(result['modeled_win_profit_usd']) - target),
        ideal_purchase_usd=result['intended_stake_usd'], quantity=result['modeled_native_quantity'],
        quantity_increment=receipt['quantity_increment'], quantity_unit='usd_stake' if is_stake else 'native_contracts',
        price_increment=None, grid_basis='public_native_order_grid')
    return calculation


def _evaluate_pilot(offer, receipt, *, at, game_key, target, minimum):
    """Frozen pilot interpretation retained for idempotent replays."""
    record, original = offer["record"], offer["calculation_payload"]
    payout = F(original["raw"]["posted_decimal"])
    quote_price, target, minimum = 1 / payout, F(target), F(minimum)
    if not 0 < quote_price < 1 or target <= 0:
        raise ValueError("depth_frozen_price_or_target_invalid")
    result = dict(version=VERSION, target_profit_usd=wire(target), quoted_price=wire(quote_price),
        intended_stake_usd=wire(target / (payout - 1)))
    if not receipt:
        return _unknown(result, "no_decision_receipt")
    result.update({key: receipt[key] for key in ("venue", "event_id", "market_id", "outcome_id",
        "opposite_outcome_id", "receipt_id", "receipt_ids", "receipt_refs") if key in receipt})
    if receipt.get("reason"):
        if receipt.get("venue") == record["quote"]["venue"] == "novig" and receipt.get("catalog_lower_bound") is True:
            # A second-tier failure does not erase the already-qualified first
            # image. Preserve its capacity for analysis; its execution remains unknown.
            try:
                limit, levels, eligible, _ = _book(receipt, quote_price, bands=NOVIG_PRICE_BANDS)
                if F(receipt["payout_usd"]) == F("0.01"):
                    _availability(result, eligible, payout=F("0.01"), complete=False)
                    result.update(limit_price=wire(limit), best_price=wire(levels[0][0]) if levels else None,
                                  capacity_evidence="qualified_catalog_lower_bound")
            except _BOOK_ERRORS:
                pass
        return _unknown(result, receipt["reason"])
    if receipt.get("venue") != record["quote"]["venue"]:
        return _unknown(result, "receipt_venue_mismatch")
    if receipt["venue"] not in ("novig", "kalshi", "polymarket_us"):
        return _unknown(result, "unsupported_venue")

    try:
        reference = original["reference"]
        value = _novig_depth if receipt["venue"] == "novig" else _native_depth
        result, fill = value(result, receipt, quote_price, target=target,
            minimum=minimum, probability=F(reference["probability"]))
        if fill is None or not result["eligible"]:
            return result, None
        calculation = _priced_calculation(offer, receipt, result, fill, at=at, game_key=game_key,
                                           target=target, version=VERSION)
    except _BOOK_ERRORS as exc:
        return _unknown(result, str(exc) if isinstance(exc, ValueError) else "depth_inputs_invalid")
    return result, calculation


def _prophetx_depth(result, receipt, quote_price, *, target, minimum, probability):
    limit, levels, eligible, complete = _book(receipt, quote_price, bands=())
    _availability(result, eligible, payout=F(1), complete=complete, stake_units=True)
    result.update(quantity_unit='usd_stake', limit_price=wire(limit),
                  best_price=wire(levels[0][0]) if levels else None)
    if not eligible:
        if not complete:
            return _unknown(result, 'truncated')
        return dict(result, status='above_limit' if levels else 'confirmed_empty', eligible=False, reason=None), None
    path = _StakePath(receipt, eligible)
    rate = F(receipt['fee']['rate'])
    prefix, baseline, best = 0, F(0), None
    rounding = F('0.01')

    def order_profit(ticks):
        fill, gross = path.order(ticks)
        fee = F(fill[5].get('settlement_fee_usd', {}).get('win', '0'))
        return fill, gross, fee, gross - fill[0] - fee

    for price, count in path.levels:
        slope = path.step * (1 / price - 1) * (1 - rate)

        def quote_at(ticks):
            fill, _, fee, profit = order_profit(prefix + ticks)
            return fill[0], fee, profit

        chosen = _nearest_segment(quote_at, lower=max(1, path.minimum_ticks - prefix), upper=count,
            target=target, baseline=baseline, slope=slope, error=rounding)
        if chosen is not None:
            ticks = prefix + chosen
            fill, gross, _, profit = order_profit(ticks)
            rank = fixed_profit.preference(profit, fill[0], ticks, target)
            if best is None or rank < best[0]:
                best = rank, ticks, fill, gross
        prefix += count
        baseline += count * slope
    if best is None:
        if not complete:
            return _unknown(result, 'truncated')
        return dict(result, status='partial_size', eligible=False, reason='positive_net_win_unavailable'), None
    rank, ticks, fill, gross = best
    _, _, _, highest_win = order_profit(path.total_ticks)
    next_win = highest_win + path.step * (1 / limit - 1) * (1 - rate) - 2 * rounding
    full = highest_win >= target or next_win - target >= rank[0]
    _size_value(result, ticks, gross, fill, path)
    p = probability
    _, ev, _ = _execution_values(dict(win=p, loss=1-p), {}, fill, gross)
    result['modeled_net_ev'] = wire(ev)
    if not full and not complete:
        return _unknown(result, 'truncated')
    result.update(status='full_size' if full else 'partial_size', eligible=full and ev >= minimum,
                  reason='net_ev_below_minimum' if full and ev < minimum else None)
    return result, (fill, gross) if result['eligible'] else None


def _prophetx_fixed(offer, receipt, result, *, at, game_key, target, minimum):
    probability = F(offer['calculation_payload']['reference']['probability'])
    result, priced = _prophetx_depth(result, receipt, F(result['quoted_price']),
                                    target=target, minimum=minimum, probability=probability)
    if priced is None:
        return result, None
    fill, gross = priced
    calculation = _priced_calculation(offer, receipt, result, fill, at=at, game_key=game_key,
        target=target, version=FIXED_PROFIT_VERSION, ordinary_win=gross)
    return result, calculation


def _official_fill(receipt, *, at, reference, target, minimum):
    book = receipt['book']
    target, minimum = F(target), F(minimum)
    result = dict(target_profit_usd=wire(target), actual_fills=None)
    _result_fields(result, book)
    levels = book.get('levels') or []
    result['best_price'] = levels[0]['price'] if levels else None
    result['displayed_native_quantity'] = wire(sum((F(level['quantity']) for level in levels), F(0)))
    result['quantity_unit'] = book.get('quantity_unit', 'native_contracts')
    if receipt.get('reason') or book.get('reason'):
        return _unknown(result, receipt.get('reason') or book['reason'])
    try:
        contract = execution_contract.validate_receipt(book, at, execution_contract.expected(receipt['record']))
        if not levels:
            if book['complete']:
                return dict(result, status='confirmed_empty', eligible=False, reason=None), None
            return _unknown(result, 'truncated')
        quote_price = F(levels[0]['price'])
        limit, _, eligible, complete = _book(book, quote_price, bands=_bands(book))
        payout = F(book['payout_usd'])
        _availability(result, eligible, payout=payout, complete=complete, stake_units=book['venue']=='prophetx')
        result.update(limit_price=wire(limit), quoted_price=wire(quote_price), settlement=contract['settlement'])
        if not reference:
            return _unknown(result, receipt.get('reference_reason') or 'reference_exact_pair_unavailable')
        if book['fee'].get('reason'):
            return _unknown(result, book['fee']['reason'])
        probability = F(reference['probability'])
        partition, _ = execution_contract.settled_partition(contract, probability)
        if partition.keys() != {'win', 'loss'}:
            raise ValueError('depth_grading_partition_unverified')
        execution = {'novig': _novig_depth, 'prophetx': _prophetx_depth}.get(book['venue'], _native_depth)
        result, fill = execution(result, book, quote_price, target=target, minimum=minimum, probability=probability)
    except _BOOK_ERRORS as exc:
        return _unknown(result, str(exc) if isinstance(exc, ValueError) else 'depth_inputs_invalid')
    if result.get('reason') == 'net_ev_below_minimum':
        result['status'] = 'below_ev_floor'
    return result, fill


def evaluate_official(receipt, *, at, reference, target, minimum):
    """Replay a fixed-profit shadow candidate at its original native ask."""
    result, _ = _official_fill(receipt, at=at, reference=reference, target=target, minimum=minimum)
    return result


def official_offer(candidate):
    """Normalize the retained native ask to exact decimal odds for paper evidence."""
    book, record, reference = (candidate[key] for key in ('book', 'record', 'reference'))
    price = F(book['levels'][0]['price'])
    if not 0 < price < 1:
        raise ValueError('posted_price_invalid')
    posted_decimal = 1 / price
    times = dict(source_at=book.get('source_at'), received_at=book['received_at'])
    original = dict(value=wire(posted_decimal), units='decimal_odds', native_price_probability=wire(price),
                    payout_usd=book['payout_usd'])
    record = dict(record, quote=dict(record['quote'], original=original, times=times))
    calculation = dict(reference=reference, display=dict(posted_odds=american(posted_decimal)),
                       raw=dict(posted_decimal=wire(posted_decimal),
                                net_ev=wire(F(reference['probability']) * posted_decimal - 1)))
    return dict(record=record, calculation_payload=calculation)


def size_official(candidate, offer, *, at, game_key, target, minimum):
    """Price the admitted native fill into gradeable win and loss cashflows."""
    reference, book = candidate['reference'], candidate['book']
    result, fill = _official_fill(candidate, at=at, reference=reference, target=target, minimum=minimum)
    result.update(version=NATIVE_FIXED_PROFIT_VERSION, as_of=stamp(at).isoformat(),
                  full_size_supported=result['status'] in ('full_size', 'below_ev_floor'),
                  cashflow_scope='completed_full_game')
    if not result['eligible']:
        return result, None
    gross = None
    if book['venue'] == 'prophetx':
        fill, gross = fill
    result['intended_stake_usd'] = wire(F(target) / (F(offer['calculation_payload']['raw']['posted_decimal']) - 1))
    calculation = _priced_calculation(offer, book, result, fill, at=at, game_key=game_key,
        target=F(target), version=NATIVE_FIXED_PROFIT_VERSION, ordinary_win=gross)
    if F(calculation['raw']['net_ev']) != F(result['modeled_net_ev']):
        raise ValueError('official_depth_cashflow_mismatch')
    return result, calculation


def _fixed_execution(offer, receipt, *, at, game_key, target, minimum):
    record = offer['record']
    target, minimum = F(target), F(minimum)
    decimal = F(offer['calculation_payload']['raw']['posted_decimal'])
    base = dict(version=FIXED_PROFIT_VERSION, as_of=stamp(at).isoformat(), quoted_price=wire(1 / decimal),
                intended_stake_usd=wire(target / (decimal - 1)), target_profit_usd=wire(target),
                size_status='unknown', full_size_supported=False,
                cashflow_scope='completed_full_game', actual_fills=None)
    if not receipt or receipt.get('reason') and not receipt.get('catalog_lower_bound'):
        if receipt:
            _result_fields(base, receipt)
        return _unknown(base, (receipt or {}).get('reason') or 'no_decision_receipt')
    _result_fields(base, receipt)
    try:
        contract = execution_contract.validate_receipt(receipt, at, execution_contract.expected(record))
    except _BOOK_ERRORS as exc:
        return _unknown(base, str(exc) if isinstance(exc, ValueError) else 'depth_contract_unverified')
    if contract['family'] not in ('spread', 'total'):
        return _unknown(base, 'depth_contract_outside_scope')
    base['settlement'] = contract.get('settlement')
    try:
        if receipt['venue'] == 'prophetx':
            if record['quote']['venue'] != 'prophetx':
                return _unknown(base, 'receipt_venue_mismatch')
            result, calculation = _prophetx_fixed(offer, receipt, dict(base), at=at,
                game_key=game_key, target=target, minimum=minimum)
        else:
            result, calculation = _evaluate_pilot(offer, receipt, at=at, game_key=game_key, target=target, minimum=minimum)
    except _BOOK_ERRORS as exc:
        return _unknown(base, str(exc) if isinstance(exc, ValueError) else 'depth_inputs_invalid')
    size = result['status']
    result.update(base, size_status=size, full_size_supported=size == 'full_size')
    if result['status'] in ('full_size', 'partial_size'):
        reference = offer['calculation_payload']['reference']
        try:
            partition, _ = execution_contract.settled_partition(contract, reference['probability'])
            if partition.keys() != {'win', 'loss'}:
                raise ValueError('depth_grading_partition_unverified')
        except _BOOK_ERRORS as exc:
            result.pop('modeled_net_ev', None)
            return _unknown(result, str(exc) if isinstance(exc, ValueError) else 'depth_settlement_unverified')
    if result.get('reason') == 'net_ev_below_minimum':
        result['status'] = 'below_ev_floor'
    if calculation:
        calculation['sizing']['execution_rule'] = FIXED_PROFIT_VERSION
    return result, calculation


def evaluate(offer, receipt, *, at, game_key, target, minimum, version=VERSION):
    """Return a disposition and, for eligible fixed-profit fills, gradeable cashflows."""
    if version == VERSION:
        return _evaluate_pilot(offer, receipt, at=at, game_key=game_key, target=target, minimum=minimum)
    if version == FIXED_PROFIT_VERSION:
        return _fixed_execution(offer, receipt, at=at, game_key=game_key, target=target, minimum=minimum)
    raise ValueError('depth_execution_version_unsupported')
