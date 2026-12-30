"""Offline consistency checks against the posted model, independent of the paper size."""
from fractions import Fraction as F
import re

from app.comparison.current_pregame import MIN_TRUSTED_BOOKS, REFERENCE_POLICY, reference_key
from app.comparison.native_evidence import sportsbook_reference
from app.comparison.pregame_reference import target
from app.comparison.pregame_valuation import american
from app.comparison.sgo_reference import BEST_BOOKS, OPPOSITE, american_probability
from .sportsgameodds_reference import quote_identity
from .store import hashed, stamp

# prepare_page hashes the source facts before receipt, dashboard and selector fields are added.
_OUTSIDE_REVISION = frozenset(('received_at', 'receipt_sha256', 'checked_at', 'checked_receipt_sha256',
                               'price_source_at', 'state_revision', 'input_id', 'input_revision'))


def _matches_quote(q, link, league, family, line, at):
    return (
        q['provider'] == 'sportsgameodds' and q['event_id'] == link['sgo_event_id']
        and q['league'] == league and stamp(q['starts_at']) == stamp(link['sgo_start'])
        and q['market'] == family and q['period'] == 'game' and q['phase'] == 'pregame'
        and q.get('partition') != 'three_way' and target(family, q['side'], q['line']) == line
        and q['available'] is True and q['provider_available'] is True
        and stamp(q['received_at']) <= stamp(q.get('checked_at', q['received_at'])) <= at
        and re.fullmatch('[0-9a-f]{64}', q['receipt_sha256'])
        and q['odd_id'] and q['input_id'] == quote_identity(q['event_id'], q['venue'], q['odd_id'], q['line'])
        and q['input_revision'] == hashed({k: v for k, v in q.items() if k not in _OUTSIDE_REVISION}))


def _fair_probability(original, at):
    """Rebuild every competing pair from the saved inputs, without trusting the selected prices."""
    record, row, contract = original['record'], original['row'], original['book']['contract']
    link, ref = original['game_link'], original['reference']
    family, side, line = reference_key(record)
    market = ref['market']
    if not (
            link['status'] == 'matched' and ref['event_id'] == link['sgo_event_id']
            and row['canonical_game_id'] == link['canonical_game_id']
            and row['league'] == contract['league'] == record['event']['competition']
            and stamp(row['kickoff']) == stamp(record['event']['scheduled_start']) == stamp(link['native_start'])
            and stamp(contract['starts_at']) == stamp(row['kickoff'])
            and record['market_identity'].get('period', 'full_game') == 'full_game'
            and row['period'] == contract['period'] == market['period'] == 'full_game'
            and row['family'] == contract['family'] == market['family'] == family
            and row['side'] == contract['selected_side'] == ref['selected_outcome'] == side
            and target(family, side, row['line']) == target(family, side, contract['signed_line']) == line
            and (None if market['line'] is None else F(market['line'])) == line
            and ref['selection_policy'] == REFERENCE_POLICY and ref['required_trusted_books'] == MIN_TRUSTED_BOOKS):
        return None

    inputs = ref['required_input_prices']
    count = ref['trusted_book_count']
    if type(count) is not int or not MIN_TRUSTED_BOOKS <= count <= len(BEST_BOOKS) or len(inputs) != 2 * count:
        return None
    kickoff = min(stamp(row['kickoff']), stamp(link['sgo_start']))
    window = sportsbook_reference(inputs, at=at, kickoff=kickoff)
    if not window or window['expired']:
        return None
    pairs = {}
    for q in inputs:
        venue, outcome = q['venue'], q['side']
        if venue not in BEST_BOOKS or outcome not in (side, OPPOSITE[side]):
            return None
        pair = pairs.setdefault(venue, {})
        if outcome in pair or not _matches_quote(q, link, row['league'], family, line, at):
            return None
        pair[outcome] = q
    if len(pairs) != count:
        return None

    probabilities = {}
    for venue, pair in pairs.items():
        a, b = pair[side], pair[OPPOSITE[side]]
        if (a['odd_id'] == b['odd_id'] or a['odd_id'] != b['opposing_odd_id']
                or b['odd_id'] != a['opposing_odd_id']):
            return None
        selected, opposite = (american_probability(q['price_american']) for q in (a, b))
        probabilities[venue] = selected / (selected + opposite)
    winner = min(probabilities, key=lambda name: (probabilities[name], BEST_BOOKS.index(name)))
    probability = probabilities[winner]
    if (ref['book'] == winner and ref['prices'] == [pairs[winner][side], pairs[winner][OPPOSITE[side]]]
            and {k: F(v) for k, v in ref['candidate_probabilities'].items()} == probabilities
            and F(ref['probability']) == probability and F(ref['fair_decimal_odds']) == 1 / probability
            and ref['fair_odds'] == american(1 / probability)):
        return probability
    return None


def local_check(original, at):
    """Projection supplies identity, fee schedule and legal ticks. Reconcile the exact cash flow."""
    try:
        row, book = original['row'], original['book']
        market = original['markets']
        ask = book['levels'][0]
        price, size = F(ask['price']), F(ask['quantity'])
        quantity, cost, fee = F(market['quantity']), F(market['cost']), F(market['fee'])
        probability = _fair_probability(original, at)
        consistent = (
            probability is not None
            and stamp(book['received_at']) <= at < stamp(row['kickoff'])
            and size > 0 and price == F(row['posted']['native_price_probability'])
            and quantity > 0 and fee >= 0 and quantity * price + fee == cost
            and probability * quantity / cost - 1 == F(market['ev']) > 0)
        return 'consistent' if consistent else 'contradiction'
    except (ArithmeticError, AttributeError, TypeError, ValueError, KeyError, IndexError):
        return 'unknown'
