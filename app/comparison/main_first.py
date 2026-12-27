"""Main-first paper policy. No portfolio, Dashboard or transport authority."""
from datetime import timedelta
from fractions import Fraction as F

from .current_pregame import reference_candidates, reference_key
from .net_win import MINIMUM_EV, rounded_ev

POLICY = 'main-first-v1'
CLOSE = timedelta(minutes=5)
COOLDOWN = timedelta(seconds=10)  # One complete verification plus execution window.
OPEN = {'main': timedelta(minutes=60), 'alternate': timedelta(minutes=30)}


def window(remaining, role):
    if remaining <= CLOSE:
        return 'purchase_closed'
    if role not in OPEN:
        return 'classification_missing'
    if remaining > OPEN[role]:
        return role + '_not_open'
    return None


def classify(record, ref, inputs, at):
    """Use the selected book for both role and anchor, with home-normalized lines."""
    family, side, strike = reference_key(record)
    book = ref['book']
    flags = [q.get('alternate') for q in ref['prices']]
    if len(flags) != 2 or any(type(f) is not bool for f in flags):
        raise ValueError('classification_missing')
    if flags[0] != flags[1] or (family == 'moneyline' and flags[0]):
        raise ValueError('classification_conflict')
    # Multiple bets can share a book and market. Only the book's main
    # strikes need full reciprocal-price validation when finding the anchor.
    mains = {}
    for (venue, market, line), events in inputs.groups.items():
        if (venue, market) != (book, family):
            continue
        sides = events.get(ref['event_id'], {})
        if not sides.get(side) or sides[side].get('alternate') is not False:
            continue
        pairs = reference_candidates(inputs, family=family, side=side, line=line,
                                     start=record['event']['scheduled_start'], at=at, books=(book,))
        if not pairs or pairs[0]['event_id'] != ref['event_id']:
            continue
        prices = pairs[0]['prices']
        if all(q.get('alternate') is False for q in prices):
            mains[line] = prices
    if not mains:
        raise ValueError('main_anchor_missing')
    if len(mains) != 1 or (strike in mains) == flags[0]:
        raise ValueError('main_anchor_conflict')
    anchor, prices = next(iter(mains.items()))
    return dict(role='alternate' if flags[0] else 'main', book=book,
                strike=None if strike is None else str(strike),
                anchor=None if anchor is None else str(anchor),
                distance=str(abs(strike-anchor)) if anchor is not None else '0',
                prices=[{k: q.get(k) for k in ('input_id','input_revision','side','line','price_american',
                        'alternate','receipt_sha256','source_at','received_at')} for q in prices])


def choose(candidates):
    """Rank qualified, independently verified terms. Never order by response or SQL id."""
    eligible = [c for c in candidates if not c.get('reason') and rounded_ev(c['ev']) >= MINIMUM_EV]

    def best(c):
        return -F(c['ev']), c['id']

    mains = [c for c in eligible if c['role'] == 'main']
    if mains:
        return min(mains, key=best), 'highest_main_ev'
    markets = {}
    for c in eligible:
        if c['role'] == 'alternate' and c.get('distance') is not None:
            markets.setdefault(c['family'], []).append(c)
    if not markets:
        return None, 'no_verified_choice'
    nearest = [min(group, key=lambda c: (F(c['distance']), *best(c))) for group in markets.values()]
    return min(nearest, key=lambda c: (abs(F(c['probability'])-F(1, 2)), *best(c))), 'nearest_then_even'
