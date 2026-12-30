"""Compare a fresh level-two image with its frozen detection. No orders."""
from fractions import Fraction

from app.storage.store import stamp
from . import execution_contract, main_risk, net_win, paper_rules


def unknown(reason):
    return dict(reason=reason, flags=[reason], price_available=None, sufficient_depth=None,
                edge_survives=None, disposition='market_unavailable' if reason == 'market_unavailable'
                else 'inconclusive')


def assess(original, book, reference, *, at, trigger_at, reference_reason=None, round_ev=False):
    if book.get('reason'):
        return dict(unknown(book['reason']), book=book)
    previous = original['book']
    keys = ('venue', 'event_id', 'market_id', 'outcome_id', 'opposite_outcome_id', 'native_side',
            'route', 'contract', 'price_bands', 'quantity_increment', 'quantity_minimum', 'fee')
    if any(previous.get(k) != book.get(k) for k in keys):
        return unknown('mismatched_receipt')
    proof = (book.get('receipts') or [{}])[0]
    if (not proof.get('requested_at') or not proof.get('received_at') or proof.get('status') != 200
            or not trigger_at <= stamp(proof['requested_at']) <= stamp(proof['received_at']) <= at
            or stamp(proof['received_at']) != stamp(book['received_at'])
            or stamp(book['valid_until']) <= at):
        return unknown('stale')
    limit = Fraction(original['row']['posted']['native_price_probability'])
    expected = execution_contract.expected(original['record'])
    before = Fraction(original['reference']['probability'])
    latest = Fraction(reference['probability']) if reference else None
    terms = dict(at=at, expected=expected, price_limit=limit)
    main = original.get('paper_policy') == main_risk.POLICY
    rules = original.get('markets', {}).get('rules') if main else None
    if rules is not None:
        terms['rules'] = rules
    price_book = main_risk.evaluate if main else net_win.evaluate
    execution = price_book(book, probability=latest, **terms)
    unchanged = execution if latest == before else price_book(book, probability=before, **terms)
    ev = execution.get('modeled_net_ev')
    status = execution['size_status']
    price = size = None
    if status in ('above_limit', 'confirmed_empty'):
        price = size = False
    elif execution.get('best_price') is not None:
        price = Fraction(execution['best_price']) <= limit
        if status in ('full_size', 'partial_size'):
            size = status == 'full_size'
    decision = net_win.rounded_ev if round_ev or main else Fraction
    survives = None if ev is None else decision(ev) >= paper_rules.minimum_ev(rules)
    odds_failed = main and ev is not None and not execution['effective_odds_in_range']
    flags = []
    if price is False:
        flags.append('price_moved')
    elif size is False:
        flags.append('insufficient_depth')
    if survives is False:
        flags.append('edge_below_threshold')
    if odds_failed:
        flags.append(main_risk.ODDS_REASON)
        survives = False
    if latest is not None and latest != before:
        flags.append('sportsbook_moved')
    if book['levels'] and Fraction(book['levels'][0]['price']) < limit:
        flags.append('price_improved')
    if not reference:
        flags.append(reference_reason or 'reference_missing')
    if execution.get('reason') and execution['reason'] not in flags:
        flags.append(execution['reason'])
    if price and size and execution.get('minimum_quantity_met') is False:
        # Keep the independently observed ability to fill separate from an
        # owner's additional best-price liquidity requirement.
        disposition = 'insufficient_depth'
    elif price and size and survives:
        disposition = 'confirmed'
    elif price and size and odds_failed:
        disposition = 'edge_below_threshold'
    elif False in (price, size, survives):
        disposition = flags[0]
    else:
        disposition = 'inconclusive'
    reason = disposition
    if disposition == 'inconclusive':
        reason = reference_reason or execution.get('reason') or 'missing_terms'
    elif disposition == 'insufficient_depth' and size:
        reason = main_risk.LIQUIDITY_REASON
    elif odds_failed:
        reason = main_risk.ODDS_REASON
    return dict(price_available=price, sufficient_depth=size, edge_survives=survives,
                disposition=disposition, flags=flags, book=book, reference=reference,
                original_fair_ev=unchanged.get('modeled_net_ev'), liquidity=execution,
                reason=reason)
