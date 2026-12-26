"""Read-only main-first exposure and grouping over frozen purchases."""

from collections import defaultdict
from datetime import timedelta
from fractions import Fraction as F
from zoneinfo import ZoneInfo

from app.storage.store import stamp
from .verified_portfolio import SETTLED, DECISIVE

ZONE = ZoneInfo("America/New_York")


def timing(row):
    start = stamp(row["kickoff"])
    if row.get("sportsbook_start"):
        start = min(start, stamp(row["sportsbook_start"]))
    lead = start - stamp(row["paper_finished_at"])
    if not timedelta(minutes=5) < lead <= timedelta(minutes=60):
        return "Outside window"
    return (
        "5–15 min"
        if lead <= timedelta(minutes=15)
        else ("15–30 min" if lead <= timedelta(minutes=30) else "30–60 min")
    )


def price_band(row):
    ratio = F(row["execution_modeled_win_profit_usd"]) / F(
        row["execution_modeled_stake_usd"]
    )
    names = [
        "−300 to below −200",
        "−200 to below even",
        "+100 to below +200",
        "+200 to +300",
    ]
    return names[sum(ratio >= limit for limit in (F(1, 2), 1, 2))]


def exposure(fills):
    """Reconstruct exposure from the latest retained score clocks, including corrections."""
    active = F(0)
    changes = defaultdict(F)
    missing = False
    for row in fills:
        if row.get("missing_terms"):
            return dict(active_usd=None, peak_usd=None, peak_at=None)
        start = stamp(row["paper_finished_at"])
        risk = F(row["execution_modeled_stake_usd"])
        changes[start] += risk
        if row["grade_state"] in SETTLED:
            end = row.get("grade_observed_at")
            if not end or stamp(end) <= start:
                missing = True
            else:
                changes[stamp(end)] -= risk
        else:
            active += risk
    peak = balance = F(0)
    at = None
    for timestamp, delta in sorted(changes.items()):
        balance += delta
        if balance > peak:
            peak = balance
            at = timestamp.isoformat()
    return dict(
        active_usd=str(active),
        peak_usd=None if missing else str(peak),
        peak_at=None if missing else at,
    )


def grouped(fills):
    """Use fill date, verified role and exact cashflows for purchase groups."""
    dimensions = ("day", "venue", "role", "timing", "odds")
    groups = {key: defaultdict(list) for key in dimensions}
    for row in fills:
        day = stamp(row["paper_finished_at"]).astimezone(ZONE).date().isoformat()
        for key, label in (
            ("day", day),
            ("venue", row["venue"]),
            ("role", row["sportsbook_line_role"]),
            ("timing", timing(row)),
            ("odds", "Unavailable" if row["missing_terms"] else price_band(row)),
        ):
            groups[key][label].append(row)
    result = {}
    for key, segments in groups.items():
        result[key] = {}
        for name, rows in segments.items():
            decisive = [row for row in rows if row["grade_state"] in DECISIVE]

            def amount(field):
                return str(sum(F(r[field]) for r in decisive)) if decisive else None

            result[key][name] = dict(
                fills=len(rows),
                compared=len(decisive),
                stake=amount("grade_staked_usd"),
                expected=amount("grade_expected_usd"),
                actual=amount("grade_pnl_usd"),
            )
    return result
