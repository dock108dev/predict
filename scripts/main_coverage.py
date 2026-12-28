"""Read current main-first eligibility from one read-only snapshot per check."""

import argparse
from collections import Counter, defaultdict
import json
import time

from app.comparison import main_first
from app.storage import main_sampler
from app.storage.store import connect


def snapshot(db):
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db.execute("SET LOCAL statement_timeout='5s'")
        db.execute("SET LOCAL lock_timeout='150ms'")
        games = {}
        for row in main_sampler.game_slate(db):
            game, at = row["game"], row["at"]
            left = row["kickoff"] - at
            if main_first.window(left, "main"):
                continue
            samples, _ = main_sampler.price_game(db, game, at)
            games[game] = [
                s
                for s in samples
                if not main_first.window(left, s["role"]) or s["role"] == "unknown"
            ]
        return games


def summarize(checks):
    groups = defaultdict(list)
    games, missing = set(), Counter()
    for check in checks:
        for game, sides in check.items():
            games.add(game)
            if not sides:
                missing[game] += 1
            for side in sides:
                groups[game, side["venue"], side["role"]].append(side)
    rows, totals = [], defaultdict(Counter)
    for (game, venue, role), readings in sorted(groups.items()):
        ids = {s["id"] for s in readings}
        known = role in ("main", "alternate")
        fresh = [s for s in readings if s.get("fresh")]
        assessed = [s for s in readings if s["covered"]]
        reasons = Counter(s["reason"] for s in readings if s["reason"])
        rows.append(
            dict(
                game=game,
                venue=venue,
                role=role,
                unique=len(ids),
                readings=len(readings),
                repeated=len(readings) - len(ids),
                reasons=reasons,
                fresh=len(fresh) if known else None,
                assessable=len(assessed) if known else None,
                ever_fresh=len({s["id"] for s in fresh}) if known else None,
                ever_assessable=len({s["id"] for s in assessed}) if known else None,
            )
        )
        if known:
            totals[game].update(
                eligible=len(readings), fresh=len(fresh), assessable=len(assessed)
            )
    return dict(
        checks=len(checks),
        games=len(games),
        empty_checks_by_game=missing,
        without_classified_sides=sorted(games - totals.keys()),
        by_game=dict(totals),
        lowest_fresh_share_game=min(
            sorted(totals),
            key=lambda g: totals[g]["fresh"] / totals[g]["eligible"],
            default=None,
        ),
        by_game_venue_role=rows,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checks", type=int, choices=range(1, 61), default=1)
    args = parser.parse_args()
    checks, times = [], []
    with connect() as db:
        for i in range(args.checks):
            if i:
                time.sleep(10)
            times.append(
                db.execute("SELECT statement_timestamp() AS at")
                .fetchone()["at"]
                .isoformat()
            )
            checks.append(snapshot(db))
    print(json.dumps(dict(summarize(checks), started_at=times), indent=2))
