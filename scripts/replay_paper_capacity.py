"""One-minute authored slate. Real local SGO ledger, simulated timings, no transport.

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
from scripts.replay_market_capacity import START, _timings


def slate(path, *, policy, early_games=12, lines=1, strong=4, service=125, fault=None):
    """Four actionable games, followed by review-only work. Never make it eligible."""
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
            by_game[event] = dict(members=count, pre_admission_ms=eta, reason=reason)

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
        ledger.reserve(
            window,
            request,
            objects=1,
            now=sent,
            protected_objects=objects,
            protected_requests=requests,
            usage=dict(used=len(paid), at=sent),
            request=dict(eventIDs=event, limit=1, oddID="points-all-game-ou-over"),
            lane="availability",
        )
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
        ]


if __name__ == "__main__":
    print(json.dumps(replay(), indent=2))
