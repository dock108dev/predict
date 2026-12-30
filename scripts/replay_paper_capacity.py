"""Authored slates. Real local SGO ledger, simulated timings, no transport.

Run with python -m scripts.replay_paper_capacity. See docs/paper-capacity.md.
"""

from collections import Counter
from datetime import timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from app.collection import availability_sgo as sgo
from app.collection.market_capacity import group_blocker
from app.collection.sportsgameodds_ledger import ObjectLedger
from app.collection.sportsgameodds_schedule import response_object_charge
from app.collection.sportsgameodds_worker import SportsGameOddsWorker
from scripts.replay_market_capacity import START, TICK, _timings


def _owner(path):
    ledger = ObjectLedger(path)
    window = "synthetic:slate"
    ledger.create_window(
        window, limit=100000, initial_used=0, reserve=5000, requests_per_minute=50
    )
    owner = SportsGameOddsWorker(
        SimpleNamespace(config={}, activity_mode_enabled=True),
        transport=SimpleNamespace(),
    )
    owner.ledger, owner.window_id, owner.expected_reset_day = ledger, window, None
    return owner


def _reserve(owner, request, event, sent, used, objects, requests):
    owner.ledger.reserve(
        owner.window_id,
        request,
        objects=1,
        now=sent,
        protected_objects=objects,
        protected_requests=requests,
        usage=dict(used=used, at=sent),
        request=dict(eventIDs=event, limit=1, oddID="points-all-game-ou-over"),
        lane="availability",
    )


def slate(path, *, policy, early_games=12, lines=1, strong=4, service=125, fault=None):
    """Four actionable games, followed by review-only work. Never make it eligible."""
    owner = _owner(path)
    ledger, window = owner.ledger, owner.window_id
    total = early_games * lines + strong
    offered = {
        "ordinary": 0,
        "markets": strong,
        "review": total,
        "surplus": total,
        "paced": total,
    }[policy]
    at = START
    book_reads = paired = conclusive = qualified_pairs = 0
    waits, dispatches, by_game, paid = [], [], {}, {}
    reasons = Counter()
    for game in range(strong + early_games):
        purchase = game < strong
        count = 1 if purchase else lines
        eta = int((at - START).total_seconds() * 1000)
        event = f"game-{game}"

        def skip(reason):
            reasons[reason] += count
            by_game[event] = dict(members=count, pre_admission_ms=eta, reason=reason,
                                  band="range" if purchase else "early")

        if policy == "ordinary" or not purchase and policy not in ("surplus", "paced"):
            skip("local_only" if policy == "review" else "outside_population")
            continue
        if eta >= 60000:
            skip("revision_expired")
            continue
        venue = "kalshi"
        blocker = group_blocker(
            [dict(book=dict(venue=venue))] * count,
            min(5, 60 - eta / 1000),
            {
                venue: dict(
                    service=service / 1000,
                    blocked="local_cooldown" if fault == "cooldown" else None,
                )
            },
        )
        if blocker:
            skip(blocker)
            continue
        if fault == "meter":
            skip("meter_unavailable")
            continue
        while True:
            try:
                objects, requests = sgo._admit(
                    owner, at, markets=True, weak_only=not purchase
                )
                break
            except sgo.Blocked as block:
                if policy != "paced" or str(block) != "sgo_purchase_headroom":
                    skip(str(block))
                    break
                # Forecast only, before either reader commits a request.
                # No retries on a sent attempt or an uncertain reservation.
                eta += 250
                at = START + timedelta(milliseconds=eta)
                if eta + 2 * count * service >= 60000:
                    skip("revision_expired")
                    break
        if event in by_game:
            continue
        # A fresh meter is assumed, followed by settlement of the bounded
        # single-event reservation. All lines share this same dispatch.
        sent = at + timedelta(milliseconds=service)
        request = f"page-{game}"
        _reserve(owner, request, event, sent, len(paid), objects, requests)
        if fault == "uncertain":
            owner.ledger = ledger = ObjectLedger(path)
            paid[request] = None
            skip("unknown_after_interrupt")
            continue
        charge = response_object_charge(0 if fault == "empty" else 1)
        ledger.resolve(
            request,
            charged=charge,
            now=sent + timedelta(milliseconds=service),
            evidence="settled",
        )
        paid[request] = charge
        book_reads += 2 * count
        waits.extend([eta] * count)
        dispatches.extend(max(service, 2 * i * service) for i in range(count))
        paired += count
        if purchase:
            qualified_pairs += count
        if fault == "empty":
            reasons["missing_event"] += count
        else:
            conclusive += count
        by_game[event] = dict(
            members=count,
            pre_admission_ms=eta,
            request=request,
            band="range" if purchase else "early",
            service_ms=2 * count * service,
        )
        at += timedelta(milliseconds=2 * count * service)
    assert sum(reasons.values()) + conclusive == total
    settled = sum(v for v in paid.values() if v is not None)
    return dict(
        policy=policy,
        fault=fault,
        venue="kalshi",
        population=total,
        captured=offered,
        paired=paired,
        purchase_paired=[qualified_pairs, strong],
        conclusive=conclusive,
        paid_requests=len(paid),
        objects=settled,
        returned_events=None if None in paid.values() else 0 if fault == "empty" else len(paid),
        held=ledger.status(window)["held"],
        checks_per_object=paired / settled if settled else None,
        exchange_gets=book_reads,
        exchange_bytes=book_reads * 16384,
        reasons=reasons,
        pre_admission_ms=_timings(waits),
        dispatch_ms=_timings(dispatches),
        oldest_unserved_ms=60000 if paired < total else None,
        by_game=by_game,
    )


# Authored exchange transcripts. B is a fresh book, L its required listing.
# The third adjacent pair is too late to share. Alternating families never pair.
TRANSCRIPTS = {
    "tt": "BBL",
    "tttttt": "BBLBBLBLBL",
    "ststst": "BLBLBLBLBLBL",
    "k": "BL",
}


def _page(owner, event, weak, at, used, empty):
    """Mirror admission on both sides of a simulated 125 ms usage check."""
    sgo._admit(owner, at, markets=True, weak_only=weak)
    sent = at + timedelta(milliseconds=125)
    hint = {}
    protection = sgo._admit(owner, sent, markets=True, weak_only=weak, on_dispatch=hint)
    _reserve(owner, event, event, sent, used, *protection)
    if hint:
        owner.availability_rate_hint = hint["rate_hint"]
    owner.ledger.resolve(
        event,
        charged=response_object_charge(0 if empty else 1),
        now=sent + timedelta(milliseconds=125),
        evidence="settled",
    )


def matched(path, scenario):
    """In-window comparisons only. One venue, five seconds of unchanged terms."""
    owner = _owner(path)
    ledger, window = owner.ledger, owner.window_id
    service = SimpleNamespace(workers={"sportsgameodds": owner})
    owner.now = lambda: at
    # Each game has one rate class. Games are listed in revision ID order.
    if scenario == "normal":
        queue = [(0, 6, "tt"), (0, 6, "tt")]
    elif scenario == "busy":
        queue = [(0, 6, "ststst"), (0, 6, "tttttt")]
    elif scenario in ("burst", "empty"):
        for _ in range(10):
            ledger.reserve_request("synthetic", requests_per_minute=50, now=START)
        queue = [(0, 6, "k"), (0, 1, "k"), (0, 1, "k"), (600, 6, "k")]
    else:
        raise ValueError(scenario)
    venue = "kalshi" if queue[0][2] == "k" else "polymarket_us"
    spacing = 125 if venue == "kalshi" else 500
    games = {
        str(i): dict(arrival_ms=arrival, ev_pct=ev, members=len(shape), shape=shape,
                     paired=0, conclusive=0, exchange_gets=0, reason="queue_expired")
        for i, (arrival, ev, shape) in enumerate(queue)
    }
    waits, dispatches, paid = [], [], set()
    free = next_start = 0
    for tick in range(0, 5000, TICK):
        if tick < free:
            continue
        at = START + timedelta(milliseconds=tick)
        # At most one admission per venue. Previously admitted games never retry.
        for event, game in sorted(games.items(), key=lambda item: item[1]["ev_pct"] < 3):
            if game["arrival_ms"] > tick or "wait_ms" in game:
                continue
            weak = game["ev_pct"] < 3
            books = [
                dict(book=dict(venue=venue, route=str(i), event_id=event,
                               contract=dict(league="NBA", starts_at="later",
                                             family="spread" if kind == "s" else "total")))
                for i, kind in enumerate(game["shape"])
            ]
            delay = max(1, next_start - tick)
            capacity = {venue: dict(delay=delay / 1000, service=.125)}
            reason = ("sgo_purchase_headroom" if weak and sgo.defer_weak(service)
                      else group_blocker(books, (5000 - tick) / 1000, capacity))
            if reason:
                game.setdefault("deferred_ms", {}).setdefault(reason, tick)
                game["reason"] = reason
                continue
            game["wait_ms"] = tick - game["arrival_ms"]
            waits.extend([game["wait_ms"]] * game["members"])
            # Independent exchange work can start before an SGO refusal.
            calls = TRANSCRIPTS[game["shape"]]
            starts = [tick + delay + i * spacing for i in range(len(calls))]
            starts = [ms for ms in starts if ms + 125 < 5000]
            # Every sent book in these fixtures has a timely listing.
            assert starts and calls[len(starts) - 1] == "L"
            game["exchange_gets"] = len(starts)
            next_start, free = starts[-1] + spacing, starts[-1] + 125
            empty = scenario == "empty" and game["arrival_ms"] == 600
            try:
                _page(owner, event, weak, at, len(paid), empty)
            except sgo.Blocked as exc:
                game["reason"] = str(exc)
                break
            paid.add(event)
            books_sent = [ms for ms, kind in zip(starts, calls) if kind == "B"]
            dispatches.extend(max(ms - tick, 125) for ms in books_sent)
            game.update(page=event, returned_events=int(not empty),
                        paired=len(books_sent), conclusive=0 if empty else len(books_sent),
                        reason="missing_event" if empty else "deadline" if len(starts) < len(calls) else None)
            break
    gets = sum(g["exchange_gets"] for g in games.values())
    unserved = [5000 - g["arrival_ms"] for g in games.values() if g["paired"] < g["members"]]
    strong = [g for g in games.values() if g["ev_pct"] >= 3]
    settled = ledger.status(window)["charged"]
    return dict(
        policy="review", scenario=scenario, venue=venue, by_game=games,
        population=sum(g["members"] for g in games.values()),
        paired=len(dispatches), conclusive=sum(g["conclusive"] for g in games.values()),
        complete_games=sum(g["conclusive"] == g["members"] for g in games.values()),
        purchase_paired=[sum(g["paired"] for g in strong), sum(g["members"] for g in strong)],
        paid_requests=len(paid), objects=settled,
        returned_events=sum(g.get("returned_events", 0) for g in games.values()),
        checks_per_object=len(dispatches) / settled if settled else None,
        exchange_gets=gets, exchange_bytes=gets * 16384,
        pre_admission_ms=_timings(waits), dispatch_ms=_timings(dispatches),
        oldest_unserved_ms=max(unserved, default=None),
    )


def replay():
    with TemporaryDirectory() as folder:
        configurations = [
            dict(policy=policy, early_games=events, lines=lines)
            for events, lines in ((1, 12), (12, 1), (50, 1))
            for policy in ("ordinary", "markets", "review", "surplus", "paced")
        ] + [
            dict(policy="surplus", fault=fault)
            for fault in ("uncertain", "cooldown", "empty", "meter")
        ]
        return [
            slate(Path(folder) / str(i), **config)
            for i, config in enumerate(configurations)
        ] + [
            matched(Path(folder) / scenario, scenario)
            for scenario in ("normal", "busy", "burst", "empty")
        ]


if __name__ == "__main__":
    print(json.dumps(replay(), indent=2))
