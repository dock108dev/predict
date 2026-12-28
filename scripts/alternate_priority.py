"""Offline NBA ladder replay. No service, execution or publication authority.

Input is a JSON list of decision frames. Each frame has one game, decision
time, split and its complete list of sides with point-in-time references.
Never backfill one frame from another. See docs/alternate-priority.md.
"""

import argparse
from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction as F
from hashlib import sha256
import json
from pathlib import Path
from time import process_time_ns

from app.comparison import main_first, main_risk
from app.storage.native_trading_values import dashboard_price
from app.storage.store import stamp


@dataclass(frozen=True)
class Policy:
    trigger: F = F("-0.10")
    spread: int = 10
    total: int = 15
    improvement: F = F("0.02")
    near_positive: F = F("-0.02")

    def __post_init__(self):
        if self.trigger > 0 or min(self.spread, self.total, self.improvement) <= 0:
            raise ValueError("Invalid priority policy")


def in_scope(side, odds=500):
    levels = side["book"].get("levels")
    if (
        side["family"] not in ("spread", "total")
        or side["role"] != "alternate"
        or not levels
    ):
        return True
    return dashboard_price(odds) <= F(levels[0]["price"]) <= dashboard_price(-odds)


def value(side, at):
    book = side["book"]
    if (
        not side.get("probability")
        or not side.get("active")
        or not book.get("levels")
        or side.get("role") not in ("alternate", "main")
        or book.get("reason")
        or not side.get("reference_until")
        or not side.get("reference_at")
        or not side.get("reference_book")
        or (
            side["role"] == "alternate"
            and (side.get("anchor") is None or side.get("line") is None)
        )
        or not book.get("valid_until")
        or stamp(book["valid_until"]) <= at
        or stamp(side["reference_until"]) <= at
        or stamp(book["received_at"]) > at
        or stamp(side["reference_at"]) > at
    ):
        return None, False
    priced = main_risk.evaluate(
        book,
        at=at,
        probability=side["probability"],
        expected=side.get("expected"),
        fees_enabled=True,
    )
    ev = priced.get("modeled_net_ev")
    if ev is None or not priced["full_size_supported"]:
        return None, False
    remaining = stamp(book["contract"]["starts_at"]) - at
    eligible = bool(
        priced["qualifies"] and not main_first.window(remaining, side["role"])
    )
    return F(ev), eligible


def first_pass(sides, score, policy):
    """Return deferred IDs after observing only the main and selected probes."""
    if sides[0]["league"] != "NBA" or sides[0]["family"] not in ("total", "spread"):
        return set()
    mains = [s for s in sides if s["role"] == "main"]
    if len(mains) != 1 or not all(
        s.get("line") is not None
        and s.get("anchor") is not None
        and s.get("active")
        and s.get("probability")
        and s.get("role") in ("alternate", "main")
        for s in sides
    ):
        return set()
    main = mains[0]
    anchor = F(main["line"])
    lines = {F(s["line"]) for s in sides}
    lowest = min(lines)
    if (
        len(lines) != len(sides)
        or any(F(s["anchor"]) != anchor for s in sides)
        or lines != {lowest + i for i in range(len(lines))}
    ):
        return set()
    base = score(main)[0]
    if base is None or base > policy.trigger:
        return set()
    distance = policy.total if main["family"] == "total" else policy.spread
    postponed = set()
    for sign in (-1, 1):
        wing = sorted(
            (s for s in sides if sign * (F(s["line"]) - anchor) > 0),
            key=lambda s: abs(F(s["line"]) - anchor),
        )
        if not wing:
            return set()
        previous = base
        outside = False
        for side in wing:
            far = abs(F(side["line"]) - anchor) > distance
            if far and outside and side is not wing[-1]:
                postponed.add(side["id"])
                continue
            outside |= far
            ev = score(side)[0]
            if (
                ev is None
                or ev >= policy.near_positive
                or ev - min(previous, base) >= policy.improvement
            ):
                return set()
            previous = ev
    return postponed


def quote_key(side):
    return tuple(
        side.get(k)
        for k in ("league", "venue", "period", "family", "selection", "reference_book")
    )


def run(frame, sides, policy):
    at = stamp(frame["at"])
    start = process_time_ns()
    priced = {}
    first_hit = None

    def score(side):
        nonlocal first_hit
        if side["id"] not in priced:
            result = value(side, at)
            priced[side["id"]] = result
            if first_hit is None and result[1]:
                first_hit = process_time_ns() - start
        return priced[side["id"]]

    deferred = set()
    if policy:
        groups = defaultdict(list)
        for side in sides:
            groups[quote_key(side)].append(side)
        for group in groups.values():
            if all(
                s.get("reference_book")
                and s.get("reference_until")
                and stamp(s["reference_until"]) > at
                and s.get("reference_at")
                and stamp(s["reference_at"]) <= at
                and s["book"].get("valid_until")
                and stamp(s["book"]["valid_until"]) > at
                and stamp(s["book"]["received_at"]) <= at
                and s["book"].get("levels")
                and not s["book"].get("reason")
                for s in group
            ):
                deferred.update(first_pass(group, score, policy))
            # Finish an uncertain or improving ladder before moving to
            # another selection. No unobserved EV informs this decision.
            for side in group:
                if side["id"] not in deferred:
                    score(side)
    else:
        for side in sides:
            score(side)
    hard_end = process_time_ns()
    for side in sides:
        if side["id"] in deferred:
            score(side)
    return (
        priced,
        deferred,
        dict(
            first_hit_ns=first_hit,
            hard_ns=hard_end - start,
            full_ns=process_time_ns() - start,
        ),
    )


def choice(sides, priced, omitted):
    candidates = []
    for side in sides:
        key = side["id"]
        ev, eligible = priced[key]
        if key not in omitted and eligible:
            candidates.append(
                dict(
                    id=key,
                    role=side["role"],
                    family=side["family"],
                    ev=ev,
                    probability=side["probability"],
                    distance=abs(F(side["line"]) - F(side["anchor"]))
                    if side["role"] == "alternate"
                    else 0,
                )
            )
    selected, _ = main_first.choose(candidates)
    return selected["id"] if selected else None


def compare(frame, policy, *, odds=500):
    sides = sorted(
        (s for s in frame["sides"] if in_scope(s, odds)), key=lambda s: s["id"]
    )
    if len({s["id"] for s in sides}) != len(sides):
        raise ValueError("Duplicate side in decision")
    full, _, baseline = run(frame, sides, None)
    shadow, skipped, timings = run(frame, sides, policy)
    if full != shadow:
        raise ValueError("Prioritization changed complete evaluation")
    positive = {k for k, (ev, _) in full.items() if ev is not None and ev > 0}
    eligible = {k for k, (_, ok) in full.items() if ok}
    return dict(
        game=frame["game"],
        sides=len(sides),
        missing=sum(ev is None for ev, _ in full.values()),
        positive=len(positive),
        eligible=len(eligible),
        deferred=len(skipped),
        missed_positive=len(skipped & positive),
        missed_eligible=len(skipped & eligible),
        selection_changed=int(
            choice(sides, full, set()) != choice(sides, full, skipped)
        ),
        baseline_ns=baseline["hard_ns"],
        priority_ns=timings["full_ns"],
        exclusion_ns=timings["hard_ns"],
        first_full_ns=baseline["first_hit_ns"],
        first_priority_ns=timings["first_hit_ns"],
    )


def summarize(rows):
    totals = {k: sum(r[k] or 0 for r in rows) for k in rows[0] if k != "game"}
    games = defaultdict(int)
    for row in rows:
        games[row["game"]] += row["missed_eligible"]
    return dict(
        games=len(games),
        frames=len(rows),
        hit_frames=sum(r["first_full_ns"] is not None for r in rows),
        worst_game_missed_eligible=max(games.values()),
        **totals,
    )


def replay(frames, policies, *, odds=500):
    groups = defaultdict(list)
    games = {}
    for frame in frames:
        group = frame["split"]
        if (
            group not in ("development", "held_out")
            or games.setdefault(frame["game"], group) != group
        ):
            raise ValueError("Invalid game split")
        groups[group].append(frame)
    if set(groups) != {"development", "held_out"}:
        raise ValueError("Both game splits required")
    return [
        dict(
            trigger=str(p.trigger),
            spread=p.spread,
            total=p.total,
            **{
                name: summarize([compare(frame, p, odds=odds) for frame in work])
                for name, work in groups.items()
            },
        )
        for p in policies
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frames", type=Path)
    parser.add_argument(
        "--triggers", type=F, nargs="+", default=[F("-.05"), F("-.075"), F("-.10")]
    )
    parser.add_argument("--bands", nargs="+", default=["5,6", "10,15", "15,20"])
    parser.add_argument("--odds", type=int, default=500)
    args = parser.parse_args()
    source = args.frames.read_bytes()
    policies = [
        Policy(t, *map(int, b.split(","))) for t in args.triggers for b in args.bands
    ]
    print(
        json.dumps(
            dict(
                sha256=sha256(source).hexdigest(),
                bytes=len(source),
                odds=args.odds,
                scenarios=replay(json.loads(source), policies, odds=args.odds),
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
