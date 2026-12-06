"""Summaries and status for persisted paper report payloads."""

from collections import Counter
from fractions import Fraction

from . import paper


VARIANTS = ("best_venue", "all_venues")

RESOLVED = frozenset(("win", "loss", "push", "void"))

CAPTURED = frozenset(("captured", "reconstructed"))

def _money(row, **fields):
    for key, value in fields.items():
        key = key.removesuffix("_")
        row[key + "_usd"] = paper.money(value) if value is not None else None
        row[key + "_exact_usd"] = str(value) if value is not None else None
    return row

def _summary(tickets):
    states = Counter(t["grade"]["state"] for t in tickets)
    resolved = [t for t in tickets if t["grade"]["state"] in RESOLVED]
    stake = sum((Fraction(t["stake_exact_usd"]) for t in tickets), Fraction())
    resolved_stake = sum((Fraction(t["stake_exact_usd"]) for t in resolved), Fraction())
    expected = sum((Fraction(t["expected_profit_exact_usd"]) for t in tickets), Fraction())
    expected_resolved = sum((Fraction(t["expected_profit_exact_usd"]) for t in resolved), Fraction())
    returned = sum((Fraction(t["return_exact_usd"]) for t in resolved), Fraction()) if resolved or not tickets else None
    pnl = returned - resolved_stake if returned is not None else None
    roi = str(pnl/resolved_stake) if resolved_stake else None
    bases = dict(tickets=len(tickets), games=len({t["game_id"] for t in tickets}), resolved=len(resolved),
                 unresolved=len(tickets)-len(resolved), wins=states["win"], losses=states["loss"],
                 pushes=states["push"], voids=states["void"], roi=roi,
                 roi_percent=paper.money(Fraction(roi) * 100) if roi is not None else None, grade_counts=dict(states),
                 roi_denominator="resolved_ticket_stake" if len(resolved) != len(tickets) else "total_stake")
    return _money(bases, stake=stake, expected_profit=expected, resolved_expected_profit=expected_resolved,
                  unresolved_stake=stake-resolved_stake, roi_stake=resolved_stake, return_=returned, pnl=pnl)

def _breakdown(tickets, key, categories=()):
    groups = {category: [] for category in categories}
    for ticket in tickets:
        groups.setdefault(ticket[key], []).append(ticket)
    return {category: _summary(values) for category, values in groups.items()}

def portfolio_status(report, variant):
    summary = report["portfolios"][variant]["summary"]
    if summary["tickets"]:
        if not summary["unresolved"]:
            return "graded"
        if summary["resolved"]:
            return "partially_graded"
        return "awaiting_results" if summary["grade_counts"].get("pending") else "unresolved"
    games = report["games"]
    if any(game["capture_status"] in ("pending", "claimed") for game in games):
        return "collecting"
    if any(_usable_capture(game) for game in games):
        return "no_selected_tickets"
    return "no_usable_capture"

def _usable_capture(game):
    return game["capture_status"] in CAPTURED and game.get("official_depth_usable") is not False
