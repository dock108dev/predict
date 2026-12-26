"""Eligibility of committed native heads, independent of SQL and presentation."""

from fractions import Fraction as F

from app.comparison.net_win import VENUES as NET_WIN_VENUES

from .native_trading_quote import assess_quote
from .store import stamp


BOOK_GAP = "native_book_gap"
BOOK_CONFIRMATION_EXPIRED = "native_book_confirmation_expired"


def rejected_reference(health, event_id, checked):
    """A rejected page is a lower bound on every required receipt for this game."""
    barrier = (health.get('rejected_events') or {}).get(event_id)
    return bool(barrier and (not checked or stamp(checked) <= stamp(barrier['received_at'])))


def current_reference_reason(row):
    if not row["reference_current"]:
        return "reference_withdrawn"
    if reason := row.get("reference_publication_reason"):
        return reason
    if row["reference_changed"]:
        return "reference_revision_changed"
    if reason := row.get("comparison_reference_gap"):
        return reason
    if row.get("reference_expired"):
        return "reference_stale"
    return None


def in_odds_range(price, longest, shortest):
    return price is not None and longest <= price <= shortest


def supports_stake(capacity, stake):
    return bool(capacity) and F(capacity) >= stake


def classify_head(found, *, observed, paper, at, mode, reference_interrupted, filter_odds, longest, shortest):
    """Attach current authority to a head before selecting pins and open games."""
    fresh = bool(
        found["active"]
        and not found["game_closed"]
        and not found["outside_window"]
        and found["book_eligible"]
    )
    item = dict(found, reference_expired=((not observed or found["venue"] in NET_WIN_VENUES)
                                           and found["reference_valid_until"] is not None
                                           and found["reference_valid_until"] <= at))
    gap = current_reference_reason(item) or (
        "fee_mode_changed" if found["fee_mode"] != mode else None
    )
    if found["venue"] in NET_WIN_VENUES and reference_interrupted:
        item["reference_interrupted"] = True
        gap = gap or "reference_source_interrupted"
    expiry = found['execution_valid_until']
    execution_expired = not observed and expiry is not None and expiry <= at
    net_ev = (
        F(found["net_ev_ratio"])
        if not paper and fresh and not gap and not execution_expired and found["net_ev_ratio"] is not None
        else None
    )
    item.update(fresh=fresh, valuation_gap=gap, net_ev=net_ev, execution_expired=execution_expired, observed=observed)
    if found["venue"] == "novig":
        item["reference_interrupted"] = reference_interrupted
        item["quote_authority"] = assess_quote(item, at=at, mode=mode,
                                               reference_interrupted=reference_interrupted)
    if filter_odds:
        probability = item['posted_probability']
        item['outside_odds_filter'] = not probability or not in_odds_range(F(probability), longest, shortest)
    return item


def apply_market_deadlines(current, tracked, *, at):
    """Assess comparison inputs independently of the execution verdict.

    In particular a short book deadline must neither demote an observation
    nor mask an expired reference. The action verdict stays on quote_authority.
    """
    for row in {row['id']: row for row in (*current, *tracked.values())}.values():
        authority = row.get('quote_authority') or {}
        if authority.get('environment') != 'production' or not row['fresh']:
            continue
        deadline = authority['book_valid_until']
        row['execution_recheck'] = bool(deadline and deadline <= at)
        reference = authority['reference_valid_until']
        if not row['reference_valid_until'] or current_reference_reason(row):
            continue
        if row.get('reference_interrupted'):
            reason = 'reference_source_interrupted'
        elif not reference:
            reason = 'reference_confirmation_unavailable'
        elif reference <= at:
            reason = 'reference_stale'
        else:
            continue
        row.update(comparison_reference_gap=reason, valuation_gap=reason,
                   dashboard_evidence_expired=reason, net_ev=None)


def _price_rejection(row, *, stake, shortest, longest, coverage=None):
    """Walk the same ordered gates for ranking and explaining rejected pins.

    Count only the stages reached during ranking. Repricing a legacy image
    still requires an observed purchase amount at its own posted price.
    """
    if not row["fresh"]:
        return row["book_reason"] or "book_unobserved"
    if not (price := row["posted_probability"]):
        return "confirmed_empty" if row["book_observed"] else "book_unobserved"
    if coverage is not None:
        coverage["priced"] += 1
    if row.get("execution_expired"):
        if coverage is not None:
            coverage["execution_recheck"] = coverage.get("execution_recheck", 0) + 1
        return BOOK_CONFIRMATION_EXPIRED
    if not in_odds_range(F(price), longest, shortest):
        return "odds_outside_range"
    if coverage is not None:
        coverage["in_odds_range"] += 1
    if row["best_level_purchase_usd"] is None:
        return "displayed_size_unknown"
    if not supports_stake(row["best_level_purchase_usd"], stake):
        return "below_minimum_size"
    if coverage is not None:
        coverage["at_price_minimum"] += 1
    return None


def dashboard_exclusion(row, *, stake, shortest, longest):
    if row["game_closed"] or row["outside_window"]:
        return "native_game_started"
    if not row["active"]:
        return "native_market_withdrawn"
    return (_price_rejection(row, stake=stake, shortest=shortest, longest=longest)
            or row["valuation_gap"] or ("insufficient_model_depth" if row.get("comparison_shortage") else None)
            or row.get("valuation_reason") or "valuation_unavailable")


def depth_candidates(rows, *, stake, shortest, longest):
    candidates = []
    coverage = dict(
        priced=0, in_odds_range=0, at_price_minimum=0, current_reference=0, modeled=0
    )
    for row in rows:
        price = row["posted_probability"]
        old_deadline = row.get("execution_valid_until")
        legacy = (row.get("observed") and not row["committed_depth"] and old_deadline
                  and old_deadline <= row["published_at"])
        if row.get('execution_recheck') and price:
            coverage["execution_recheck"] = coverage.get("execution_recheck", 0) + 1
        reason = _price_rejection(row, stake=stake, shortest=shortest, longest=longest, coverage=coverage)
        if reason:
            continue
        if not row["reference_valid_until"] or current_reference_reason(row):
            continue
        coverage["current_reference"] += 1
        if not row["valuation_gap"]:
            candidates.append((row, legacy))
    return candidates, coverage
