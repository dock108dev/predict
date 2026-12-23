"""Offline demand replay for Polymarket US. No provider or clock sleeps."""

from collections import Counter
from datetime import datetime, timedelta, timezone
import json
from statistics import quantiles

from app.collection.pmus_dispatch import (
    BOOK_WINDOW,
    Dispatch,
    TURN_SECONDS,
    SUSTAINED_INTERVAL,
)

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def replay(*, smooth, refusal):
    """Two quiet steps, a stream gap and a quiet spell. All times in seconds."""
    queue = Dispatch()
    queue.cooldown = dict(endpoint="book", level=2, until=START.isoformat())
    counts = Counter()
    last = {}
    ages = []
    waits = []
    paused = 0
    outstanding = []
    # Each probe is a new first attempt. Require room for the paired listing.
    checks = iter([57, 214, 389, 599, 603, 614, 630, 655, 705, 877, 1012, 1144])
    check = next(checks)
    listing = 0
    for tick in range(12000):
        now = tick / 10
        at = START + timedelta(seconds=now)
        # Six uncovered markets. Four more need fallback during a reconnect.
        markets = range(10 if 608 <= now < 652 else 6)
        if tick % 10 == 0:
            for market in markets:
                if market not in last:
                    counts["unseen_market_seconds"] += 1
                else:
                    ages.append(now - last[market])
        if now >= check + 4.5:
            counts["missed_checks"] += 1
            check = next(checks, float("inf"))
        if now < paused or 770 <= now < 790 or queue.next_start(at) > now:
            continue
        if smooth:
            due = queue.next_book(at)
        else:
            limit = queue.book_limit(at)
            due = queue.books[-1] + TURN_SECONDS if queue.books and limit else 0
            if limit and len(queue.books) >= limit:
                due = max(due, queue.books[-limit] + BOOK_WINDOW)
        if now >= check and now >= due and not outstanding:
            waits.append(now - check)
            outstanding.append((now + 0.5, check + 5))
            check = next(checks, float("inf"))
            kind = "verification_book"
        elif outstanding and now >= outstanding[0][0]:
            _, cutoff = outstanding.pop(0)
            kind = "verification_events"
        elif now >= listing:
            kind = "dashboard_events"
            listing = now + 0.9
        elif now >= due:
            kind = "dashboard_book"
        else:
            continue
        # Model occasional slow HTTP setup, with pacing anchored to actual sends.
        sent = now + (0.2 if tick % 41 == 0 else 0)
        if kind == "verification_book":
            outstanding[-1] = (sent + 0.5, outstanding[-1][1])
        elif kind == "verification_events":
            counts["missed_checks" if sent >= cutoff else "completed_checks"] += 1
        queue.last = sent
        queue.starts.append(sent)
        queue.next_average = max(queue.next_average, sent) + SUSTAINED_INTERVAL
        counts[kind] += 1
        if kind.endswith("_book"):
            queue.books.append(sent)
            # Sensitivity only. No assumption about the real exchange's bucket.
            if (
                len(queue.books) == 5
                and sent - queue.books[0] < 8
                and 600 <= sent < 645
            ):
                counts["clustered_windows"] += 1
            if refusal and len(queue.books) == 5 and sent - queue.books[0] < 8:
                counts["refusals"] += 1
                paused = sent + 10
                queue.cooldown = dict(
                    endpoint="book",
                    level=2,
                    until=(START + timedelta(seconds=paused)).isoformat(),
                )
                if kind == "verification_book":
                    outstanding.pop()
                    counts["missed_checks"] += 1
            elif kind == "dashboard_book":
                market = min(markets, key=lambda m: last.get(m, -1))
                # Fixture markets move every five seconds.
                if int(last.get(market, -5) // 5) != int(sent // 5):
                    counts["changed"] += 1
                last[market] = sent
    assert counts["completed_checks"] + counts["missed_checks"] == 12
    assert (
        sum(
            counts[k]
            for k in (
                "verification_book",
                "verification_events",
                "dashboard_book",
                "dashboard_events",
            )
        )
        <= 10000
    )
    return dict(
        counts,
        p95_age=round(quantiles(ages, n=20)[18], 2),
        max_check_wait=round(max(waits), 2),
    )


if __name__ == "__main__":
    for refusal in (False, True):
        for smooth in (False, True):
            print(
                json.dumps(
                    dict(
                        smooth=smooth,
                        refusal=refusal,
                        **replay(smooth=smooth, refusal=refusal),
                    )
                )
            )
