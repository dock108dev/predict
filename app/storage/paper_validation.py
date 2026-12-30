"""Offline consistency checks against the posted model, independent of the paper size."""
from fractions import Fraction as F

from app.comparison.current_pregame import reference_key
from .store import stamp


def _implied(odds):
    value = F(odds)
    return F(100, 100 + value) if value > 0 else -value / (100 - value)


def local_check(original, at):
    """Projection supplies identity, fee schedule and legal ticks. Reconcile the exact cash flow."""
    try:
        row, book = original['row'], original['book']
        market, ref = original['markets'], original['reference']
        ask = book['levels'][0]
        price, size = F(ask['price']), F(ask['quantity'])
        quantity, cost, fee = F(market['quantity']), F(market['cost']), F(market['fee'])
        family, side, line = reference_key(original['record'])
        a, b = ref['prices']
        selected, opposite = _implied(a['price_american']), _implied(b['price_american'])
        probability = selected / (selected + opposite)
        consistent = (
            (family, side) == (ref['market']['family'], ref['selected_outcome'])
            and (line is None and ref['market']['line'] is None or line == F(ref['market']['line']))
            and row['canonical_game_id'] == original['game_link']['canonical_game_id']
            and a['venue'] == b['venue'] == ref['book'] and a['side'] != b['side']
            and a['odd_id'] == b['opposing_odd_id'] and b['odd_id'] == a['opposing_odd_id']
            and ref['trusted_book_count'] >= 2 and probability == F(ref['probability'])
            and all(stamp(q['source_at']) <= stamp(q['received_at']) <= at for q in ref['required_input_prices'])
            and stamp(book['received_at']) <= at < stamp(row['kickoff'])
            and size > 0 and price == F(row['posted']['native_price_probability'])
            and quantity > 0 and fee >= 0 and quantity * price + fee == cost
            and probability * quantity / cost - 1 == F(market['ev']) > 0)
        return 'consistent' if consistent else 'contradiction'
    except (ArithmeticError, TypeError, ValueError, KeyError, IndexError):
        return 'unknown'
