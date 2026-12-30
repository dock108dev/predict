"""Main-first paper pricing. Resolve the intended size independently of available depth."""

from fractions import Fraction as F
import json

from app.storage.store import stamp
from . import execution_contract, net_win, paper_rules
from .cashflows import exact_wire as wire
from .experiment_depth_execution import _execution_values, _native_fee_curve, _size_value
from .main_first import POLICY
from .source_clock import exchange_expiry
from .pregame_valuation import american, under_budget

VERSION = 'native-main-risk-1'
RISK = paper_rules.RISK
ODDS_REASON = 'effective_odds_out_of_range'
LIQUIDITY_REASON = 'below_minimum_quantity'


def _ratio(american_odds):
    return F(american_odds, 100) if american_odds > 0 else F(100, -american_odds)


def in_range(win, risk, rules=None):
    """Apply American odds limits to exact signed outcomes, before rendering."""
    policy = paper_rules.DEFAULTS if rules is None else rules
    return risk > 0 and _ratio(policy['min_odds']) * risk <= win <= _ratio(policy['max_odds']) * risk


def qualifies(win, risk, ev, rules=None):
    return (risk <= paper_rules.risk(rules) and in_range(win, risk, rules)
            and net_win.rounded_ev(ev) >= paper_rules.minimum_ev(rules))


def frozen_rules(values):
    """Flattened CSV and retained execution evidence must use the original policy."""
    rules = values.get('paper_rules')
    if rules is None or rules == '':
        return None
    return paper_rules.validate(json.loads(rules) if isinstance(rules, str) else rules)


def valid_terms(values, prefix=''):
    """Validate a frozen main-first order, also from a flattened report row."""
    def field(name):
        return values[prefix + name]

    def amount(name):
        return F(field('modeled_' + name))

    try:
        rules = frozen_rules(values)
        cost, win = amount('stake_usd'), amount('win_profit_usd')
        quantity, fee = amount('native_quantity'), amount('fee_usd')
        average, purchase = amount('average_price'), amount('purchase_usd')
        ev = amount('net_ev')
        return (field('version') == VERSION and field('size_status') == 'full_size'
                and (not rules or F(field('best_level_quantity')) >= rules['minimum_quantity'])
                and qualifies(win, cost, ev, rules) and 0 < average < 1 and fee >= 0
                and quantity == win + cost and purchase == quantity * average
                and purchase + fee == cost and amount('expected_profit_usd') == cost * ev)
    except (ArithmeticError, KeyError, ValueError, TypeError):
        return False


def _single_level(path, maximum):
    """Use the posted fee curve to suggest a tick, never to approve it."""
    ask = path.levels[0][0]
    if path.kalshi_rate is not None:
        fee, _ = path.direct_curve(ask)
    else:
        fee, _ = _native_fee_curve(path.venue, path.receipt, ask, path.step)
    ticks = RISK // (ask * path.step + fee)
    if not path.minimum_ticks <= ticks <= maximum:
        return None
    fill, gross = path.order(ticks)
    # The authoritative order includes all venue rounding. The legal tick
    # immediately above the winner must fail, or exceed the no-fee maximum.
    if fill[0] <= RISK:
        if ticks == maximum or path.order(ticks + 1)[0][0] > RISK:
            return ticks, fill, gross
    elif ticks > path.minimum_ticks:
        fill, gross = path.order(ticks - 1)
        if fill[0] <= RISK:
            return ticks - 1, fill, gross
    return None


def _intended(path, budget):
    # In detection only the posted level is eligible. A subsequent check
    # may have cheaper levels ahead of the limit. Keep those actual levels,
    # then extend the last eligible ask *only* to measure the requested
    # quantity. Never change the book, reported depth or executable quantity.
    maximum = budget // (path.step * path.levels[0][0])
    if maximum < path.minimum_ticks:
        return None
    last, count = path.levels[-1]
    path.levels[-1] = last, max(count, maximum)
    if budget == RISK and len(path.levels) == 1 and (answer := _single_level(path, maximum)) is not None:
        return answer

    def commitment(ticks):
        fill, gross = path.order(ticks)
        return fill[0], fill, gross

    # Cumulative debits are monotonic under both reviewed fee bounds, even
    # where profit is not. The next legal tick must exceed the all-in cap.
    solved = under_budget(commitment, budget, path.minimum_ticks, maximum)
    if solved is not None:
        ticks, (_, fill, gross) = solved
        return ticks, fill, gross
    return None


def evaluate(receipt, *, at, probability, expected, price_limit=None, fees_enabled=True, rules=None):
    budget = paper_rules.risk(rules)
    at = stamp(at)
    posted = price_limit is None
    result = dict(version=VERSION, paper_policy=POLICY, sizing_mode='fixed_risk',
                  intended_stake_usd=wire(budget), as_of=at.isoformat(),
                  cashflow_scope='completed_full_game', actual_fills=None,
                  price_limit_policy='posted_ask' if posted else 'original_or_better',
                  price_model=posted, status='unknown', size_status='unknown', reason=None,
                  target_status='unknown', full_size_supported=False, modeled_net_ev=None,
                  eligible=False, supported_eligible=False, qualifies=False)
    try:
        # An empty or above-limit book is a definitive rejection too. Never
        # let an expired peer clear the way for another selection.
        if receipt and not receipt.get('reason') and receipt.get('valid_until'):
            if exchange_expiry(receipt, stamp(receipt['valid_until'])) <= at:
                return dict(result, reason='stale')
        path = net_win.price_path(result, receipt, at, expected, price_limit, fees_enabled, budget)
        if path is None:
            return result
        order = _intended(path, budget)
        if order is None:
            return dict(result, reason='minimum_order_exceeds_risk')
        ticks, fill, gross = order
        result.update(intended_native_quantity=wire(ticks * path.step),
                      quantity_minimum=wire(path.minimum_ticks * path.step))
        full = ticks <= path.total_ticks
        if not full:
            if result['availability_is_lower_bound']:
                return dict(result, reason='truncated')
            result.update(status='partial_size', size_status='partial_size',
                          target_status='shortage', reason='insufficient_displayed_size')
            if not posted:
                return result
        else:
            result.update(size_status='full_size', target_status='supported', full_size_supported=True)
        _size_value(result, ticks, gross, fill, path)
        cost = fill[0]
        win = gross - cost
        result.update(modeled_win_receipt_usd=wire(gross), effective_odds=american(gross / cost),
                      effective_odds_in_range=in_range(win, cost, rules), modeled_settlement_fee_usd='0')
        if rules is not None:
            result['minimum_quantity_met'] = F(result['best_level_quantity']) >= rules['minimum_quantity']
        partition, settlement = execution_contract.settled_partition(receipt['contract'], probability)
        cash, ev, score = _execution_values(partition, settlement, fill, gross)
        passed = full and result.get('minimum_quantity_met', True) and qualifies(win, cost, ev, rules)
        result.update(status='price_model' if posted else 'full_size', modeled_cashflows=cash,
                      modeled_probabilities={name: wire(p) for name, p in partition.items()},
                      modeled_expected_profit_usd=wire(cost * ev), modeled_net_ev=wire(ev),
                      modeled_score=wire(score), eligible=passed, supported_eligible=passed, qualifies=passed)
        if full and not passed:
            result['reason'] = (LIQUIDITY_REASON if not result.get('minimum_quantity_met', True)
                                else ODDS_REASON if not result['effective_odds_in_range'] else 'edge_below_threshold')
    except (ArithmeticError, AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        result['reason'] = str(exc) if isinstance(exc, ValueError) and str(exc).isidentifier() else 'depth_inputs_invalid'
    return result
