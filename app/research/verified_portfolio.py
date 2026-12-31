"""Read-only paper purchases and returns on the same decisive fills."""

from collections import Counter, defaultdict
from datetime import timedelta
from fractions import Fraction as F

from app.comparison import main_risk, net_win, paper_rules
from app.comparison.pregame_valuation import decimal_display
from app.storage.store import stamp

SORTS = ("newest", "kickoff", "ev", "stake")
DECISIVE = ("win", "loss")
SETTLED = (*DECISIVE, "push", "void")


DIMENSIONS = ("venue", "league", "family", "ev_band", "lead")


def timing(row):
    if not row.get("kickoff") or not row.get("paper_finished_at"):
        return "Unknown"
    start = stamp(row["kickoff"])
    if row.get("sportsbook_start"):
        start = min(start, stamp(row["sportsbook_start"]))
    lead = start - stamp(row["paper_finished_at"])
    try:
        rules = main_risk.frozen_rules(row)
    except ValueError:
        return "Unknown"
    role = row.get("line_role", "main") if rules else "main"
    if paper_rules.window(lead, role, rules):
        return "Outside window"
    if lead > timedelta(minutes=60):
        return "Over 60 min"
    return (
        "5–15 min"
        if lead <= timedelta(minutes=15)
        else ("15–30 min" if lead <= timedelta(minutes=30) else "30–60 min")
    )


def entry_ev_band(ev):
    if ev is None:
        return "Unknown"
    return ("<3%", "3–<5%", "5–<10%", "10%+")[
        sum(F(ev) * 100 >= edge for edge in (3, 5, 10))
    ]


def cohort(row, key):
    """Classify a decisive fill using exact terms before display rounding."""
    if key == "ev_band":
        return entry_ev_band(row.get("execution_modeled_net_ev"))
    if key == "lead":
        if row.get("execution_version") == main_risk.VERSION:
            return timing(row)
        if not row.get("kickoff") or not row.get("paper_finished_at"):
            return "Unknown"
        lead = stamp(row["kickoff"]) - stamp(row["paper_finished_at"])
        return ("<1h", "1–<6h", "6–<24h", "24h+")[
            sum(lead >= timedelta(hours=h) for h in (1, 6, 24))
        ]
    return row.get(key) or "unknown"


def section(row):
    if row.get("paper_status") == "filled":
        return "settled" if row["grade_state"] in SETTLED else "active"
    return None


def _amount(value):
    # Aggregate exact fractions before the single conversion for presentation.
    return decimal_display(value, 12) if value is not None else None


def _terms(row):
    stake = F(row["execution_modeled_stake_usd"])
    expected = F(row["execution_modeled_expected_profit_usd"])
    ev = F(row["execution_modeled_net_ev"])
    win = F(row["execution_modeled_win_profit_usd"])
    valid = win >= net_win.TARGET
    if row.get("execution_version") == main_risk.VERSION:
        p = F(row["execution_fair_probability"])
        valid = (
            main_risk.valid_terms(row, "execution_")
            and 0 < p < 1
            and p * win - (1 - p) * stake == expected
        )
    if (
        row["execution_size_status"] != "full_size"
        or stake <= 0
        or not valid
        or expected != stake * ev
    ):
        raise ValueError("inconsistent_execution_terms")
    return stake, expected, win


def project(row):
    """Use the same evidence guards for the ledger, portfolio and CSV."""
    if row["paper_status"] != "filled":
        return
    state = row["grade_state"]
    # Inspect compares the retained grade with this snapshot. A deliberate
    # abstention below must not look like a newly published correction.
    row.update(source_grade_state=state, missing_terms=False, grade_difference_usd=None)
    try:
        stake, expected, win = _terms(row)
    except (ArithmeticError, KeyError, TypeError, ValueError):
        row["missing_terms"] = True
        reason = "execution_terms_unavailable"
    else:
        if state in ("pending", "unresolved"):
            return
        proof = row["grade_outcome_id"] and row["grade_result_head_id"]
        score = (
            row["grade_home_score"] is not None and row["grade_away_score"] is not None
        )
        if proof and (state == "void" or state == "push" and score):
            return
        if proof and score and state in DECISIVE:
            actual = win if state == "win" else -stake
            try:
                if (
                    F(row["grade_staked_usd"]) == stake
                    and F(row["grade_expected_usd"]) == expected
                    and F(row["grade_pnl_usd"]) == actual
                ):
                    row["grade_difference_usd"] = _amount(actual - expected)
                    return
            except (ArithmeticError, TypeError, ValueError):
                pass
        reason = "inconsistent_grade_evidence"
    # Keep the original record inspectable, but don't present inconsistent
    # cashflows as realized or include them on either side of the comparison.
    row.update(
        grade_state="unresolved",
        grade_reason=reason,
        grade_staked_usd=None,
        grade_expected_usd=None,
        grade_pnl_usd=None,
    )


def _summary(rows):
    games = Counter(
        row["canonical_game_id"] for row in rows if row["canonical_game_id"]
    )
    states = Counter(row["grade_state"] for row in rows)
    missing = sum(row["missing_terms"] for row in rows)
    stake = expected = None
    if rows and not missing:
        stake = sum(F(row["execution_modeled_stake_usd"]) for row in rows)
        expected = sum(F(row["execution_modeled_expected_profit_usd"]) for row in rows)
    result = dict(
        count=len(rows),
        games=len(games),
        max_per_game=max(games.values(), default=0),
        pending=states["pending"],
        unresolved=states["unresolved"],
        missing_terms=missing,
        pushes=states["push"],
        voids=states["void"],
        wins=states["win"],
        losses=states["loss"],
        staked_usd=_amount(stake),
        expected_usd=_amount(expected),
        expected_roi=_amount(expected / stake if stake else None),
    )
    return result, games


def _performance(rows):
    stats, _ = _summary(rows)
    stake = sum(F(row["grade_staked_usd"]) for row in rows)
    expected = sum(F(row["grade_expected_usd"]) for row in rows)
    actual = sum(F(row["grade_pnl_usd"]) for row in rows)
    return dict(
        stats,
        pnl_usd=_amount(actual if rows else None),
        difference_usd=_amount(actual - expected if rows else None),
        actual_roi=_amount(actual / stake if stake else None),
        win_rate=_amount(F(stats["wins"], len(rows)) if rows else None),
    )


def _fill_time(row):
    return stamp(row["paper_finished_at"]), int(row["id"])


def _series(rows):
    expected = actual = F(0)
    points = []
    for row in sorted(rows, key=_fill_time):
        expected += F(row["grade_expected_usd"])
        actual += F(row["grade_pnl_usd"])
        point = {
            key: row[key]
            for key in (
                "id",
                "paper_finished_at",
                "game",
                "selection_label",
                "side",
                "line",
                "family",
                "venue",
            )
        }
        points.append(
            dict(point, expected_usd=_amount(expected), pnl_usd=_amount(actual))
        )
    return points


def _order(row, sort):
    if sort == "kickoff":
        kickoff = stamp(row["kickoff"]) if row["kickoff"] else None
        return kickoff is None, kickoff, _fill_time(row)
    if sort in ("ev", "stake"):
        key = (
            "execution_modeled_net_ev"
            if sort == "ev"
            else "execution_modeled_stake_usd"
        )
        value = None if row["missing_terms"] else F(row[key])
        return value is not None, value, _fill_time(row)
    return _fill_time(row)


def sort_fills(rows, sort):
    rows.sort(key=lambda row: _order(row, sort), reverse=sort != "kickoff")


def _page(rows, start, size, sort):
    summary, games = _summary(rows)
    sort_fills(rows, sort)
    visible = [
        dict(row, game_trades=games.get(row["canonical_game_id"]))
        for row in rows[start : start + size]
    ]
    return dict(summary, rows=visible, has_next=start + size < len(rows))


def summarize(fills, *, start, size, sort):
    """Sort and page purchases independently of the observation history."""
    active, settled, graded = [], [], []
    dimensions = {key: defaultdict(list) for key in DIMENSIONS}
    for row in fills:
        if section(row) == "active":
            active.append(row)
            continue
        settled.append(row)
        if row["grade_state"] in DECISIVE:
            graded.append(row)
            for key, groups in dimensions.items():
                groups[cohort(row, key)].append(row)
    breakdowns = {
        key: {name: _performance(group) for name, group in groups.items()}
        for key, groups in dimensions.items()
    }
    return dict(
        active=_page(active, start, size, sort),
        settled=_page(settled, start, size, sort),
        performance=dict(
            _performance(graded), series=_series(graded), breakdowns=breakdowns
        ),
    )
