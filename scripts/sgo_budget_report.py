"""Summarize an existing SGO account ledger without credentials or provider calls."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from math import ceil
from pathlib import Path
import sqlite3

from app.collection.activity_mode import OBJECTS_PER_15_MINUTES, OBJECTS_PER_DAY
from app.collection.availability_sgo import STUDY_CYCLE_OBJECTS
from app.collection.sportsgameodds_ledger import ObjectLedger
from app.collection.sportsgameodds_schedule import (
    operating_day_start,
    ordinary_object_plan,
)
from app.collection.sportsgameodds_worker import SportsGameOddsWorker


def utc(seconds):
    return (
        datetime.fromtimestamp(seconds, timezone.utc) if seconds is not None else None
    )


def category(row):
    if row["parent_attempt_id"]:
        return "retry"
    if row["lane"] == "availability":
        return "independent"
    if row["category"] == "discovery":
        return "discovery"
    if row["lane"] in ("event_refresh", None) and row["category"] == "event_refresh":
        return "ordinary"
    return "other"


def distribution(samples):
    ordered = sorted(samples)
    return dict(
        count=len(samples),
        p50=ordered[ceil(len(samples) * 0.5) - 1],
        p95=ordered[ceil(len(samples) * 0.95) - 1],
        maximum=ordered[-1],
        over_180s=sum(s > 180 for s in samples),
    )


def summarize(rows):
    lanes, periods = defaultdict(Counter), defaultdict(Counter)
    games = set()
    total = Counter()
    delays = []
    starts, responses = defaultdict(list), defaultdict(list)
    for row in rows:
        lane = category(row)
        day = operating_day_start(utc(row["created_at"])).date().isoformat()
        amount = row["charged"] if row["status"] == "resolved" else 0
        uncertain = (
            0
            if row["status"] == "resolved"
            else max(row["reserved"], row["charged"] or 0)
        )
        counters = Counter(
            reservations=1, charged_objects=amount, unresolved_objects=uncertain
        )
        if row["transport_outcome"] == "not_dispatched":
            counters["unsent"] += 1
        elif row["dispatch_at"] is None and row["http_status"] is None:
            counters["dispatch_unknown"] += 1
        else:
            counters["requests"] += 1
            if row["http_status"] == 429:
                counters["http_429"] += 1
            query = json.loads(row["query"] or "{}")
            if query.get("eventIDs"):
                games.update(query["eventIDs"].split(","))
            if row["working_due_at"] is not None and row["dispatch_at"] is not None:
                delay = row["dispatch_at"] - row["working_due_at"]
                delays.append(delay)
                window = row["working_window"] or "unknown"
                starts[window].append(delay)
                counters["scheduled_starts"] += 1
                counters["started_by_due"] += int(delay <= 0)
            else:
                window = lane
            if row["response_at"] is not None and row["dispatch_at"] is not None:
                responses[window].append(row["response_at"] - row["dispatch_at"])
        total.update(counters)
        lanes[lane].update(counters)
        periods[day].update(counters)
    return dict(
        totals=total,
        by_lane=dict(lanes),
        by_operating_day=dict(periods),
        distinct_requested_event_ids=len(games),
        worst_start_delay_seconds=max(delays, default=None),
        due_to_dispatch_seconds={k: distribution(v) for k, v in starts.items()},
        dispatch_to_response_seconds={k: distribution(v) for k, v in responses.items()},
    )


def forecast(summary, start, at, reset, headroom, busy_games):
    days = (at - start).total_seconds() / 86400
    remaining_days = (reset - at).total_seconds() / 86400
    billed = summary["totals"]["charged_objects"]
    ordinary = summary["by_lane"].get("ordinary", {}).get("charged_objects", 0)
    typical = billed / days
    # A complete 24-hour game costs 22 hourly and 20 final-hour objects
    # after discovery. Keep other lanes at their observed pace.
    busy = busy_games * 42 + (billed - ordinary) / days

    def scenario(rate):
        projected = ceil(max(0, remaining_days) * rate)
        return dict(
            objects_per_day=round(rate, 2),
            projected_objects=projected,
            shortfall=max(0, projected - headroom),
            binds_at=(at + timedelta(days=headroom / rate)).isoformat()
            if projected > headroom and rate > 0
            else None,
        )

    return dict(
        sample_days=round(days, 5),
        reset_at=reset.isoformat(),
        typical=scenario(typical),
        busy_games_per_day=busy_games,
        busy=scenario(busy),
        limitations="Constant observed pace, including downtime. Demand excludes unknown charges. "
        "Busy assumes full 24-hour games. No inference about missed profit.",
    )


def report(path, *, since, at, busy_games):
    if since.utcoffset() is None or at.utcoffset() is None:
        raise ValueError("Use an explicit timezone")
    if since >= at or busy_games < 0:
        raise ValueError("Invalid interval or game count")
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        active = ObjectLedger._active_window(db)
        if not active:
            raise ValueError("No verified account window")
        window = active["id"]
        account = window.split(":", 1)[0]
        prefix = account + ":"
        scope = (account, len(prefix), prefix)
        held, billed = ObjectLedger._usage_counts(db, window)
        held += db.execute(
            """SELECT COALESCE(sum(max(reserved,COALESCE(charged,0))),0)
            FROM sgo_object_reservation WHERE window_id<>? AND (window_id=? OR substr(window_id,1,?)=?)
            AND status IN ('held','overrun')""",
            (window, *scope),
        ).fetchone()[0]
        interrupted = ObjectLedger._interrupted_objects(db, window)
        used = active["initial_used"] + billed
        headroom = max(
            0,
            active["limit_objects"]
            - active["reserve_objects"]
            - held
            - interrupted
            - used,
        )
        after = (at - timedelta(minutes=15)).timestamp()
        midnight = operating_day_start(at).timestamp()
        rolling = db.execute(
            """WITH costs AS (
            SELECT r.created_at, t.lane, c.category,
                CASE WHEN r.status='resolved' THEN r.charged ELSE max(r.reserved,COALESCE(r.charged,0)) END n
            FROM sgo_object_reservation r LEFT JOIN sgo_request_trace t ON r.id=t.reservation_id
            LEFT JOIN sgo_reservation_context c ON r.id=c.reservation_id
            WHERE (r.window_id=? OR substr(r.window_id,1,?)=?) AND r.created_at>?)
            SELECT COALESCE(sum(n),0) day, COALESCE(sum(n) FILTER (WHERE created_at>?),0) cycle,
                COALESCE(sum(n) FILTER (WHERE created_at>=?),0) today,
                COALESCE(sum(n) FILTER (WHERE created_at>=? AND category='discovery'),0) discovery,
                COALESCE(sum(n) FILTER (WHERE created_at>? AND lane='availability'),0) verification
            FROM costs""",
            (
                *scope,
                (at - timedelta(days=1)).timestamp(),
                after,
                midnight,
                midnight,
                after,
            ),
        ).fetchone()
        capacity = dict(
            limit=active["limit_objects"],
            reserve=active["reserve_objects"],
            initial_used=active["initial_used"],
            charged=billed,
            held=held,
            interrupted=interrupted,
            available=headroom,
            reset_at=utc(active["reset_at"]),
        )
        plan = ordinary_object_plan(
            capacity,
            at=at,
            day_objects=rolling["today"],
            expected_reset_day=SportsGameOddsWorker.expected_reset_day,
        )
        reset = capacity["reset_at"] or datetime.fromisoformat(
            plan["expected_reset_at"]
        )
        rate_slots = db.execute(
            "SELECT count(*) FROM sgo_http_request WHERE account=? AND requested_at>?",
            (account, at.timestamp() - 60),
        ).fetchone()[0]
        period = (*scope, since.timestamp(), at.timestamp())
        columns = {row[1] for row in db.execute("PRAGMA table_info(sgo_request_trace)")}
        cadence = "t.working_window" if "working_window" in columns else "NULL"
        due = "t.working_due_at" if "working_due_at" in columns else "NULL"
        summary = summarize(
            db.execute(
                f"""SELECT r.created_at,r.status,r.charged,r.reserved,c.category,
                   t.query,t.lane,t.parent_attempt_id,t.transport_outcome,t.http_status,t.dispatch_at,
                   {due} working_due_at, {cadence} working_window, t.response_at
            FROM sgo_object_reservation r LEFT JOIN sgo_request_trace t ON r.id=t.reservation_id
            LEFT JOIN sgo_reservation_context c ON r.id=c.reservation_id
            WHERE (r.window_id=? OR substr(r.window_id,1,?)=?) AND r.created_at>=? AND r.created_at<?""",
                period,
            )
        )
        leagues = dict(
            db.execute(
                """SELECT b.league,sum(b.objects)
            FROM sgo_charge_breakdown b JOIN sgo_object_reservation r ON b.reservation_id=r.id
            WHERE (r.window_id=? OR substr(r.window_id,1,?)=?) AND r.created_at>=? AND r.created_at<?
                AND r.status='resolved' GROUP BY b.league""",
                period,
            )
        )
        unassigned = summary["totals"]["charged_objects"] - sum(leagues.values())
        if unassigned:
            leagues["unassigned"] = unassigned
    plan["daily_allowance"] = min(plan["daily_allowance"], OBJECTS_PER_DAY)
    rate = active["requests_per_minute"]
    remaining = min(
        plan["available"],
        OBJECTS_PER_DAY - rolling["day"],
        OBJECTS_PER_15_MINUTES - rolling["cycle"],
    )
    blocked = (
        held
        or active["paused"]
        or rate_slots >= rate
        or (active["retry_after"] or 0) > at.timestamp()
    )
    return dict(
        since=since.isoformat(),
        as_of=at.isoformat(),
        account=dict(
            capacity,
            reset_at=capacity["reset_at"].isoformat() if capacity["reset_at"] else None,
            meter_at=utc(active["observed_at"]).isoformat(),
            meter_used=active["observed_used"],
            accounted_minus_meter=used - active["observed_used"],
            paused=bool(active["paused"]),
            retry_after=utc(active["retry_after"]).isoformat()
            if active["retry_after"]
            else None,
        ),
        planning=plan,
        rolling_exposure=dict(rolling),
        by_league_charged_objects=leagues,
        limits=dict(
            objects_per_15m=OBJECTS_PER_15_MINUTES,
            objects_per_day=OBJECTS_PER_DAY,
            verification_per_15m=STUDY_CYCLE_OBJECTS,
            verification_per_day=plan["daily_allowance"] // 10,
            requests_per_minute=rate,
            rate_slots_used=rate_slots,
            ordinary_upper_bound_before_checkpoint_protection=0
            if blocked
            else max(0, remaining),
        ),
        forecast=forecast(
            summary, since, at, reset, plan["planning_headroom"], busy_games
        ),
        **summary,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", type=Path)
    parser.add_argument("--since", type=datetime.fromisoformat, required=True)
    parser.add_argument("--busy-games", type=int, required=True)
    args = parser.parse_args()
    print(
        json.dumps(
            report(
                args.ledger,
                since=args.since,
                at=datetime.now(timezone.utc),
                busy_games=args.busy_games,
            ),
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
