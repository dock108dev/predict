"""Offline budget replay. Use a closed-study CSV or synthetic demand, never the live DB."""

from argparse import ArgumentParser
from collections import Counter
import csv
from datetime import datetime, timezone
from heapq import heappop, heappush
import json
from pathlib import Path

from app.collection.availability_worker import _ordinary_reserve
from app.collection.current_policy import DEFAULT
from app.collection.native_experiment_depth import SOURCE_WINDOW_SECONDS

HOUR = SOURCE_WINDOW_SECONDS
READ = 512 * 1024  # Both dedicated Kalshi endpoints.
BUDGET = dict(
    request_limit=DEFAULT["requests_per_source"], byte_limit=DEFAULT["source_bytes"]
)


def study(path, hour):
    # First is computed across the entire run, never restarted at the hour boundary.
    with path.open(newline="") as stream:
        for row in csv.DictReader(stream):
            if row["venue"] != "kalshi":
                continue
            delta = (datetime.fromisoformat(row["committed_at"]) - hour).total_seconds()
            if 0 <= delta < HOUR:
                yield delta, "first" if row["first"] == "True" else "other"


def simulate(demand, *, paper, ordinary, size, confirmations=True, markets=False):
    """Two serial GETs per dedicated check. Charge actual fixture bytes on completion."""
    if not 0 <= size <= READ or not 0 <= ordinary <= BUDGET["request_limit"]:
        raise ValueError("invalid fixture demand")
    usage = dict(until=HOUR, requests=0, bytes=0, reserved=0, study_requests=0, study_bytes=0)
    counts = Counter()
    events = []
    finishes = []
    free = 0
    last = None
    gaps = []

    def submit(start, kind, origin, stage):
        # Finish an already claimed job before claiming another. Verification
        # has priority over execution, then FIFO within each queue.
        priority = 0 if stage == 2 else 2 if kind == "execution" else 1
        heappush(events, (start, priority, origin, kind, stage))

    for i in range(ordinary):
        submit(i * HOUR / ordinary, "ordinary", 0, 1)
    for when, kind in demand:
        if kind == "first" or not paper:
            submit(when, kind, when, 1)
    while events:
        start, _, origin, kind, stage = heappop(events)
        if kind != "ordinary" and start < free:
            # Serialize dedicated reads, keeping ordinary demand independent.
            submit(free, kind, origin, stage)
            continue
        if kind != "ordinary" and start >= origin + 5:
            counts[kind + "_deadline"] += 1
            continue
        if start >= HOUR:
            counts["censored"] += 1
            continue
        while finishes and finishes[0][0] <= start:
            _, used, study_request = heappop(finishes)
            if study_request:
                usage["study_bytes"] += used
            usage["reserved"] -= READ
            usage["bytes"] += used
        if kind == "ordinary":
            if (
                usage["requests"] >= BUDGET["request_limit"]
                or usage["bytes"] + usage["reserved"] + READ > BUDGET["byte_limit"]
            ):
                counts["ordinary_blocked"] += 1
                continue
            if last is not None:
                gaps.append(start - last)
            last = start
        elif not _ordinary_reserve(usage, BUDGET, 3, start, READ, markets=markets,
                                   protect_listing=markets and stage == 1):
            counts[kind + "_blocked"] += 1
            continue
        counts[kind + "_sent"] += 1
        usage["reserved"] += READ
        usage["requests"] += 1
        delay = 0.2
        heappush(finishes, (start + delay, size if kind == "ordinary" else 8192, kind != "ordinary"))
        if kind != "ordinary":
            usage["study_requests"] += 1
            free = start + delay
            # A timely start consumes a request even if completion is late.
            if free >= HOUR:
                counts["censored"] += 1
            elif free >= origin + 5:
                counts[kind + "_deadline"] += 1
            elif stage == 1:
                submit(free, kind, origin, 2)
            else:
                counts[kind + "_complete"] += 1
                if kind == "first" and confirmations:
                    submit(free + 0.2, "execution", free + 0.2, 1)
    used = usage["bytes"] + sum(amount for _, amount, _ in finishes)
    assert usage["requests"] <= BUDGET["request_limit"] and used <= BUDGET["byte_limit"]
    return dict(
        counts,
        requests=usage["requests"],
        bytes=used,
        max_gap=round(max(gaps, default=0), 3),
        tail=round(HOUR - last, 3) if last is not None else HOUR,
    )


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path)
    parser.add_argument("--hour", type=datetime.fromisoformat)
    args = parser.parse_args()
    if args.csv:
        if not args.hour or args.hour.tzinfo is None:
            parser.error("Use a timezone-aware --hour with --csv")
        jobs = list(study(args.csv, args.hour.astimezone(timezone.utc)))
    else:
        jobs = [(i * 14, "first" if i % 21 == 0 else "other") for i in range(241)]
    for ordinary, size in [(4644, 24576), (9800, 16384), (6400, 42000)]:
        for paper in (False, True):
            print(
                json.dumps(
                    dict(
                        ordinary=ordinary,
                        size=size,
                        paper=paper,
                        **simulate(jobs, paper=paper, ordinary=ordinary, size=size),
                    )
                )
            )
