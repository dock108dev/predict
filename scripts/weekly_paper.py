"""Weekly report from saved, unfiltered verified-paper availability exports. Offline only."""

import argparse
import csv
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta, timezone
from fractions import Fraction as F
from hashlib import sha256
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from app.comparison import main_first, main_risk
from app.comparison.net_win import qualifies
from app.research import main_report, sportsbook_close, verified_portfolio as portfolio
from app.research.verified_report import american_price
from app.storage.store import hashed, stamp
from app.storage.verified_paper import POLICY, selection_key

ZONE = ZoneInfo("America/New_York")
DAY = timedelta(days=1)


def read_rows(path):
    csv.field_size_limit(2**24)
    with path.open(encoding="utf-8-sig", newline="") as src:
        return list(csv.DictReader(src))


def group(rows, by):
    groups = defaultdict(list)
    for row in rows:
        groups[row[by] or "unknown"].append(row)
    return groups


def validate(rows, meta):
    run = meta["run"]
    if run["settings"]["paper_policy"] not in (POLICY, main_first.POLICY) or not run["id"]:
        raise ValueError("requires a verified paper run")
    if len(rows) != meta["total"] or len(rows) != meta.get("selected", len(rows)):
        raise ValueError("need the full unfiltered export and matching report")
    ids = [int(r["id"]) for r in rows]
    if len(set(ids)) != len(ids) or max(ids, default=0) != int(meta["through"] or 0):
        raise ValueError("duplicate observation or mismatched cutoff")
    start, end = stamp(run["started_at"]), stamp(run["stopped_at"] or meta["as_of"])
    if end < start or end > stamp(meta["as_of"]):
        raise ValueError("invalid reporting interval")
    for row in rows:
        if row["run_id"] != run["id"] or not start <= stamp(row["detected_at"]) <= end:
            raise ValueError("wrong run or observation outside reporting interval")
        as_of = stamp(meta["as_of"])
        if row.get("grade_observed_at") and stamp(row["grade_observed_at"]) > as_of:
            raise ValueError("correction after report snapshot")
        if row["paper_status"] == "filled" and stamp(row["paper_finished_at"]) > end:
            raise ValueError("fill after cutoff")
    return start, end


def coverage(rows):
    """Replay first-pick membership, independent of the success of any requests."""
    seen = set()
    counts = Counter()
    attempts = []
    for row in sorted(rows, key=lambda r: int(r["id"])):
        identity = selection_key(row)
        if row["original_size_status"] != "full_size":
            label = (
                "Partial"
                if row["original_size_status"] == "partial_size"
                else "Size unknown"
            )
        elif not identity or not qualifies(
            row["original_best_price"], row["original_modeled_net_ev"]
        ):
            label = "Eligibility unknown"
        elif identity in seen:
            label = "Repeat"
        else:
            seen.add(identity)
            label = "First attempt" if row["paper_pick"] else "Missing first attempt"
        if (row["paper_status"] not in ("missing", "skipped")) != bool(
            row["paper_pick"]
        ):
            raise ValueError(f"inconsistent attempt identity at #{row['id']}")
        if bool(row["paper_pick"]) != (label == "First attempt") or (
            row["paper_pick"] and identity != row["paper_pick"]
        ):
            raise ValueError(f"inconsistent first attempt at #{row['id']}")
        counts[label] += 1
        if label == "First attempt":
            attempts.append(row)
    return counts, attempts


def _priced(row, prefix):
    if not main_risk.valid_terms(row, prefix):
        return False
    p = F(row[prefix + "fair_probability"])
    stake = F(row[prefix + "modeled_stake_usd"])
    quantity = F(row[prefix + "modeled_native_quantity"])
    return 0 < p < 1 and p * quantity - stake == F(row[prefix + "modeled_expected_profit_usd"])


def _replay_choice(candidates, *, priority='main_first'):
    """Rebuild priorities independently from the CSV, after checking economic terms."""
    passed = (c for c in candidates if not c.get("reason"))
    ordered = sorted(passed, key=lambda c: (-F(c["ev"]), c["id"]))
    if priority == "highest_ev" and ordered:
        return ordered[0], "highest_ev"
    nearest = {}
    for c in ordered:
        if c["role"] == "main":
            return c, "highest_main_ev"
        if c["role"] != "alternate" or c["anchor"] is None or F(c["distance"]) < 0:
            raise ValueError("missing alternate classification")
        peer = nearest.get(c["family"])
        if peer is None or F(c["distance"]) < F(peer["distance"]):
            nearest[c["family"]] = c
    if not nearest:
        return None, "no_verified_choice"
    winner = min(nearest.values(), key=lambda c: (
        abs(2 * F(c["probability"]) - 1), -F(c["ev"]), c["id"]))
    return winner, "nearest_then_even"


def _decision(attempt, cohort, *, markets=False):
    """Match the frozen comparison to the actual CSV verification receipts."""
    decision = json.loads(attempt["main_decision"])
    if decision["reason"] == "decision_capacity" and attempt["paper_status"] == "abstained":
        return decision
    rules = main_risk.frozen_rules(attempt)
    if any(r.get("rule_id") != attempt.get("rule_id") or main_risk.frozen_rules(r) != rules for r in cohort):
        raise ValueError("mixed paper rules")
    priority = rules["priority"] if rules else "main_first"
    candidates = decision["candidates"]
    saved = {str(c["observation_id"]): c for c in candidates}
    if len(saved) != len(candidates) or set(saved) != {r["id"] for r in cohort}:
        raise ValueError("incomplete main-first decision membership")
    for row in cohort:
        c = saved[row["id"]]
        if any((c[k] or None) != (row[k] or None) for k in ("revision", "venue", "family", "side")):
            raise ValueError("inconsistent main-first contender")
        role = json.loads(row["main_classification"])
        if (any(c[k] != role[k] for k in ("role", "anchor", "distance"))
                or stamp(decision["cutoff"]) != stamp(row["detected_at"])
                or bool(c.get("reason")) != (row["disposition"] != "confirmed")):
            raise ValueError("inconsistent main-first evidence")
        if (not row.get("offer_id") or c["id"] != row["offer_id"]
                or "line" not in c or (c["line"] or None) != (row["line"] or None)):
            raise ValueError("inconsistent main-first offer")
        if c.get("reason"):
            continue
        if (row["disposition"] != "confirmed" or not _priced(row, "checked_")
                or F(c["ev"]) != F(row["checked_modeled_net_ev"])
                or F(c["probability"]) != F(row["checked_fair_probability"])
                or c.get("risk") != row["checked_modeled_stake_usd"]
                or c.get("expected") != row["checked_modeled_expected_profit_usd"]
                or c.get("effective_odds") != row["checked_effective_odds"]
                or c.get("effective_odds") != american_price(
                    F(row["checked_modeled_stake_usd"]) / F(row["checked_modeled_native_quantity"]))):
            raise ValueError("inconsistent main-first verification")
    def known_alternate(row):
        member = saved[row["id"]]
        if member["role"] != "alternate":
            return False
        # A later receipt may appear after interruption. Require both the
        # frozen role proof and a timely sportsbook check on this member.
        return not markets or (member.get("alternate_confirmed") is True
                               and row.get("sportsbook_status") == "confirmed"
                               and row.get("sportsbook_timely") == "True")

    winner, reason = _replay_choice(candidates, priority=priority)
    if any(
        row["disposition"] not in ("confirmed", "price_moved", "insufficient_depth", "edge_below_threshold")
        and not (priority == "main_first" and winner and winner["role"] == "main" and known_alternate(row))
        for row in cohort
    ):
        winner, reason = None, "comparison_incomplete"
    if markets and winner and decision["reason"] == "comparison_expired":
        if (str(winner["observation_id"]) != attempt["id"] or attempt["paper_status"] != "abstained"
                or attempt.get("paper_reason") != "comparison_expired"
                or not attempt.get("paper_finished_at") or not decision.get("valid_until")
                or stamp(attempt["paper_finished_at"]) < stamp(decision["valid_until"])):
            raise ValueError("inconsistent main-first comparison expiry")
        winner, reason = None, "comparison_expired"
    if decision["reason"] != reason:
        raise ValueError("inconsistent main-first decision")
    if decision["winner"] is not None:
        if (not winner or decision["winner"] != winner["id"]
                or str(winner["observation_id"]) != attempt["id"]):
            raise ValueError("inconsistent main-first ranking")
    elif winner or attempt["paper_status"] == "filled":
        raise ValueError("purchase without a verified winner")
    return decision


def _market_origin(row):
    # The positive Markets test and provisional purchase test have
    # different sizes. Only verification and execution need qualified terms.
    try:
        return bool(row["opportunity_id"] and int(row["market_revision_id"]) > 0
                    and F(row["markets_ev"]) > 0
                    and row["purchase_range"] == str(_priced(row, "original_")))
    except (KeyError, TypeError, ArithmeticError, ValueError):
        return False


def main_coverage(rows, *, markets=False):
    """One comparison per episode, at most one purchase per game across retries."""
    groups = group(rows, "episode")
    counts = Counter({"Decision cohorts": len(groups), "Contenders": len(rows)})
    attempts, decisions, filled = [], [], set()
    for episode, cohort in groups.items():
        game = cohort[0]["canonical_game_id"]
        if (not game or episode == "unknown"
                or any(r["canonical_game_id"] != game or not (
                    _market_origin(r) if markets else _priced(r, "original_")) for r in cohort)):
            raise ValueError("invalid main-first cohort")
        picked = [r for r in cohort if r["paper_pick"]]
        if len(picked) > 1 or any(r["paper_status"] == "filled" and not r["paper_pick"] for r in cohort):
            raise ValueError("invalid main-first attempts")
        if not picked:
            counts["No decision recorded"] += 1
            continue
        row = picked[0]
        if row["paper_pick"] != hashed([game, episode]):
            raise ValueError("invalid main-first attempt identity")
        decision = _decision(row, cohort, markets=markets)
        decisions.append(dict(decision, game=row.get("game"), game_id=game, status=row["paper_status"], outcome=row.get("paper_reason")))
        if row["paper_status"] == "filled":
            if (game in filled or not _priced(row, "execution_")
                    or F(row["execution_fair_probability"]) != F(row["checked_fair_probability"])):
                raise ValueError("duplicate or inconsistent main-first purchase")
            filled.add(game)
        counts["Decision attempts"] += 1
        attempts.append(row)
    return counts, attempts, decisions


def project(row):
    """CSV maps NULL to empty string. Restore the app's evidence checks."""
    row = {k: v or None for k, v in row.items()}
    portfolio.project(row)
    if row["missing_terms"]:
        return row
    p = F(row["execution_fair_probability"])
    win = F(row["execution_modeled_win_profit_usd"])
    stake = F(row["execution_modeled_stake_usd"])
    expected = F(row["execution_modeled_expected_profit_usd"])
    quantity = F(row["execution_modeled_native_quantity"])
    purchase = F(row["execution_modeled_purchase_usd"])
    fee = F(row["execution_modeled_fee_usd"])
    price = F(row["execution_modeled_average_price"])
    if not (
        0 < p < 1
        and expected == p * win - (1 - p) * stake
        and price * quantity == purchase
        and purchase + fee == stake
        and quantity == win + stake
    ):
        raise ValueError(f"inconsistent modeled fill #{row['id']}")
    return row


def band(value, cutoffs, labels):
    return labels[sum(value >= c for c in cutoffs)]


def decorate(row):
    at = stamp(row["paper_finished_at"])
    row["day"] = at.astimezone(ZONE).date().isoformat()
    lead = stamp(row["kickoff"]) - at
    row["hours"] = F(lead // timedelta(microseconds=1), 3_600_000_000)
    row["lead"] = band(row["hours"], [1, 6, 24], ["<1h", "1–<6h", "6–<24h", "24h+"])
    if row["missing_terms"]:
        row.update(price_band=None, ev_band=None, calibration=None)
        return row
    row.update(
        price=F(row["execution_modeled_average_price"]),
        stake=F(row["execution_modeled_stake_usd"]),
        expected=F(row["execution_modeled_expected_profit_usd"]),
        probability=F(row["execution_fair_probability"]),
        ev=F(row["execution_modeled_net_ev"]),
    )
    row["price_band"] = band(
        row["price"] * 100, [20, 30, 50], ["<20¢", "20–<30¢", "30–<50¢", "50¢+"]
    )
    if row.get("execution_version") == main_risk.VERSION:
        row["price_band"] = main_report.price_band(row)
        row["lead"] = main_report.timing(row)
    row["ev_band"] = portfolio.entry_ev_band(row["ev"])
    left = int(row["probability"] * 10) * 10
    row["calibration"] = f"{left}–<{left + 10}%"
    if row["grade_state"] in portfolio.DECISIVE:
        row["actual"] = F(row["grade_pnl_usd"])
    return row


def performance(fills):
    matched = [r for r in fills if r["grade_state"] in portfolio.DECISIVE]
    n = len(matched)
    stake = sum((r["stake"] for r in matched), F(0))
    expected = sum((r["expected"] for r in matched), F(0))
    actual = sum((r["actual"] for r in matched), F(0))
    wins = sum(r["grade_state"] == "win" for r in matched)
    squared_errors = sum(
        (r["probability"] - int(r["grade_state"] == "win")) ** 2 for r in matched
    )
    forecast = sum((r["probability"] for r in matched), F(0))
    return dict(
        fills=len(fills),
        matched=n,
        games=len(group(matched, "canonical_game_id")),
        stake=stake if n else None,
        expected=expected if n else None,
        actual=actual if n else None,
        expected_roi=expected / stake if n else None,
        actual_roi=actual / stake if n else None,
        wins=wins if n else None,
        expected_wins=forecast if n else None,
        mean_probability=forecast / n if n else None,
        brier=squared_errors / n if n else None,
        win_rate=F(wins, n) if n else None,
    )


def cluster_sensitivity(matched, column):
    groups = group(matched, column)
    if len(groups) < 2:
        return []
    result = []
    for key, group_rows in groups.items():
        name = group_rows[0]["game"] if column == "canonical_game_id" else key
        remaining = performance([r for r in matched if r[column] != key])
        result.append(
            dict(
                omit=name,
                count=len(group_rows),
                contribution=performance(group_rows)["actual"],
                remaining=remaining,
            )
        )
    return sorted(result, key=lambda row: abs(row["contribution"]), reverse=True)


def overlap_seconds(intervals, start, end):
    """Union of intervals, e.g. an offline worker and both feeds."""
    cursor = start
    total = timedelta()
    for lo, hi in sorted(intervals):
        lo, hi = max(cursor, lo), min(end, hi)
        if hi > lo:
            total += hi - lo
            cursor = hi
    return F(total // timedelta(microseconds=1), 10**6)


def calendar(start, end, gaps, rows, fills):
    intervals = [
        (stamp(g["started_at"]), stamp(g["ended_at"]) if g["ended_at"] else end)
        for g in gaps
    ]
    days = group(fills, "day")
    observations = Counter(
        stamp(r["detected_at"]).astimezone(ZONE).date() for r in rows
    )
    day = start.astimezone(ZONE).date()
    while day <= end.astimezone(ZONE).date():
        lo, hi = (
            datetime.combine(d, time.min, ZONE).astimezone(timezone.utc)
            for d in (day, day + DAY)
        )
        begin, finish = max(lo, start), min(hi, end)
        if begin < finish or start == end:
            day_fills = days[day.isoformat()]
            yield dict(
                day=day.isoformat(),
                partial=begin > lo or finish < hi,
                observations=observations[day],
                gap_seconds=overlap_seconds(intervals, begin, finish),
                **performance(day_fills),
            )
        day += DAY


def compare(previous, current):
    old = {r["id"]: r for r in previous if r["paper_status"] == "filled"}
    if old.keys() - {r["id"] for r in current}:
        raise ValueError("prior fill missing from current export")
    changes = []
    for row in current:
        prior = old.get(row["id"])
        if not prior:
            changes.append(
                dict(
                    id=row["id"],
                    before="New",
                    after=row["grade_state"],
                    current={"grade_pnl_usd": row["grade_pnl_usd"]},
                )
            )
            continue
        for key in (
            "run_id",
            "execution_modeled_native_quantity",
            "execution_modeled_average_price",
            "execution_modeled_fee_usd",
            "paper_pick",
            "paper_finished_at",
            "execution_receipt",
            "execution_fair_probability",
            "execution_modeled_stake_usd",
            "execution_modeled_expected_profit_usd",
            "execution_modeled_net_ev",
        ):
            if (prior[key] or None) != row[key]:
                raise ValueError(f"prior execution changed at #{row['id']}")
        fields = (
            "grade_state",
            "grade_reason",
            "grade_result_head_id",
            "grade_outcome_id",
            "grade_home_score",
            "grade_away_score",
            "grade_pnl_usd",
        )
        if any((prior[k] or None) != row[k] for k in fields):
            changes.append(
                dict(
                    id=row["id"],
                    before=prior["grade_state"],
                    after=row["grade_state"],
                    prior={k: prior[k] for k in fields},
                    current={k: row[k] for k in fields},
                )
            )
    return changes


def grade_drawdown(matched):
    """Group identical grade timestamps and avoid imposing an order within a result."""
    if not matched or any(not r.get("grade_observed_at") for r in matched):
        return None
    amounts = Counter()
    for row in matched:
        amounts[stamp(row["grade_observed_at"])] += row["actual"]
    balance = peak = decline = F(0)
    for _, amount in sorted(amounts.items()):
        balance += amount
        peak = max(peak, balance)
        decline = max(decline, peak - balance)
    return decline


def evaluate(rows, meta, prior=None):
    start, end = validate(rows, meta)
    policy = meta["run"]["settings"]["paper_policy"]
    if policy == main_first.POLICY:
        version = meta["run"]["settings"].get("version")
        markets = version in ("markets-1", "markets-2")
        if version == "markets-2" and any(not row.get("rule_id") or not main_risk.frozen_rules(row) for row in rows):
            raise ValueError("missing reviewer policy")
        counts, attempts, decisions = main_coverage(rows, markets=markets)
        if markets:
            ledger = meta["market_opportunities"]
            if ledger["counts"]["attempts"] != len(rows) or ledger["counts"]["groups"] != counts["Decision cohorts"]:
                raise ValueError("inconsistent Markets membership")
            counts["Positive opportunities"] = ledger["counts"]["opportunities"]
        saved = (meta.get("paper") or {}).get("decisions")
        if saved is not None:
            csv_decisions = {r["episode"]: json.loads(r["main_decision"]) for r in attempts}
            comparison = {d["episode"]: d["comparison"] for d in saved if d.get("comparison")}
            if comparison != csv_decisions:
                raise ValueError("export differs from the supplied decisions")
    else:
        counts, attempts = coverage(rows)
        decisions = []
    projected = [project(r) for r in attempts if r["paper_status"] == "filled"]
    projected.sort(key=lambda r: (stamp(r["paper_finished_at"]), int(r["id"])))
    app = portfolio.summarize(projected, start=0, size=0, sort="newest")
    if meta.get("paper"):
        for panel, keys in (
            ("active", ("count", "pending", "unresolved")),
            ("settled", ("count", "wins", "losses", "pushes", "voids")),
            (
                "performance",
                ("count", "staked_usd", "expected_usd", "pnl_usd", "series"),
            ),
        ):
            if any(meta["paper"]["portfolio"][panel][k] != app[panel][k] for k in keys):
                raise ValueError(
                    "export differs from the supplied Performance snapshot"
                )
    main_data = {}
    if policy == main_first.POLICY:
        main_data.update(exposure=main_report.exposure(projected),
                         purchase_groups=main_report.grouped(projected))
        for key, value in main_data.items():
            if key in meta and meta[key] != value:
                raise ValueError("export differs from the supplied " + key)
        main_data["measurements"] = meta.get("measurements")
    closing = meta.get("closing")
    if closing is not None:
        # Replay saved physical prices and original cashflows. A modified
        # percentage or wrong snapshot cannot silently enter the weekly report.
        proofs = {key: t["proof"] for key, t in closing["trades"].items()}
        replay = sportsbook_close.summarize(projected, proofs, meta["as_of"])
        if replay != closing:
            raise ValueError("export differs from the supplied sportsbook close")
    fills = [decorate(row) for row in projected]
    matched = [r for r in fills if "actual" in r]
    total = performance(fills)
    expected = actual = peak = drawdown = F(0)
    for r in matched:
        expected += r["expected"]
        actual += r["actual"]
        peak = max(peak, actual)
        drawdown = max(drawdown, peak - actual)
        r.update(
            cumulative_expected=expected,
            cumulative_actual=actual,
            drawdown=peak - actual,
        )
    days = list(calendar(start, end, meta["gaps"], rows, fills))
    dimensions = (
        "venue",
        "sport",
        "league",
        "family",
        "sportsbook_line_role",
        "line_role",
        "price_band",
        "lead",
        "ev_band",
        "calibration",
    )
    breakdowns = {
        k: {name: performance(part) for name, part in sorted(group(fills, k).items())}
        for k in dimensions
    }
    games = [
        dict(game=part[0]["game"], **performance(part))
        for part in group(fills, "canonical_game_id").values()
    ]
    checks = rows if policy == main_first.POLICY else attempts
    dispatch = Counter(
        ("Both" if r["sportsbook_requested_at"] else "Exchange only")
        if r["exchange_sent_at"]
        else ("Sportsbook only" if r["sportsbook_requested_at"] else "Neither")
        for r in checks
    )
    columns = (
        "id",
        "day",
        "game",
        "league",
        "selection_label",
        "family",
        "line",
        "venue",
        "paper_finished_at",
        "hours",
        "execution_best_price",
        "execution_modeled_native_quantity",
        "execution_modeled_fee_usd",
        "price",
        "stake",
        "probability",
        "original_modeled_net_ev",
        "checked_modeled_net_ev",
        "ev",
        "expected",
        "grade_state",
        "grade_reason",
        "grade_observed_at",
        "grade_outcome_id",
        "grade_result_head_id",
        "grade_away_score",
        "grade_home_score",
        "actual",
        "cumulative_expected",
        "cumulative_actual",
        "drawdown",
    )
    return dict(
        as_of=meta["as_of"],
        through=meta["through"],
        start=start.isoformat(),
        end=end.isoformat(),
        run=meta["run"]["id"],
        observations=len(rows),
        policy=policy,
        decisions=decisions,
        **main_data,
        closing=closing,
        coverage=counts,
        dispatch=dispatch,
        dispositions=Counter(r["paper_reason"] or r["paper_status"] for r in attempts),
        neither=[
            r["id"]
            for r in checks
            if not (r["exchange_sent_at"] or r["sportsbook_requested_at"])
        ],
        gaps=meta["gaps"],
        trades=[{k: r.get(k) for k in columns} for r in fills],
        states=Counter(r["grade_state"] for r in fills),
        active={
            k: v for k, v in app["active"].items() if k not in ("rows", "has_next")
        },
        settled={
            k: v for k, v in app["settled"].items() if k not in ("rows", "has_next")
        },
        app_performance={
            k: v
            for k, v in app["performance"].items()
            if k not in ("series", "breakdowns")
        },
        total=total,
        drawdown=drawdown if matched else None,
        grade_drawdown=grade_drawdown(matched),
        days=days,
        games=games,
        last_week=performance([r for r in fills if r["day"] >= days[-7:][0]["day"]]),
        by_game=cluster_sensitivity(matched, "canonical_game_id"),
        by_day=cluster_sensitivity(matched, "day"),
        breakdowns=breakdowns,
        changes=compare(prior, fills) if prior is not None else None,
    )


def main():
    from scripts.weekly_paper_view import render

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path, help="Full Opportunities CSV")
    parser.add_argument(
        "context", type=Path, help="Unfiltered report JSON at the same cutoff"
    )
    parser.add_argument("out", type=Path, help="New private snapshot directory")
    parser.add_argument("--prior", type=Path, help="Previous full Opportunities CSV")
    args = parser.parse_args()
    rows = read_rows(args.csv)
    meta = json.loads(args.context.read_text())
    previous = read_rows(args.prior) if args.prior else None
    if previous is not None and (
        len({r["id"] for r in previous}) != len(previous)
        or {r["run_id"] for r in previous} - {meta["run"]["id"]}
        or {r["id"] for r in previous} - {r["id"] for r in rows}
    ):
        parser.error("prior export must be from the same run at an earlier cutoff")
    report = evaluate(rows, meta, previous)
    report["input_sha256"] = {
        k: sha256(p.read_bytes()).hexdigest()
        for k, p in vars(args).items()
        if p and k != "out"
    }
    html = render(report)
    args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
    (args.out / "report.json").write_text(
        json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8"
    )
    (args.out / "index.html").write_text(html, encoding="utf-8")


if __name__ == "__main__":
    main()
