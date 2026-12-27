"""Open games keep their refresh turns while discovery publishes other leagues."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.collection import native_trading as collector
from app.collection.native_trading_pmus_stream import MAX_SLUGS, subscriptions
from app.storage.store import stamp


AT = stamp("2026-12-27T19:45:00Z")


def offer(venue, event, market, start, main=True):
    kickoff = start.isoformat()
    return dict(venue=venue, event_id=event, market_id=market, route=market, reason=None,
                scheduled_start=kickoff, contract=dict(family="moneyline"),
                _record=dict(event=dict(scheduled_start=kickoff),
                             comparison_source_metadata=dict(alternate=not main)))


@pytest.mark.parametrize("retained", [True, False])
def test_restart_discovers_another_near_league_while_publication_waits(monkeypatch, retained):
    async def exercise():
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources={"novig"},
                                  config=dict(sports=["NBA", "NHL"], families=["moneyline"]))
        worker = collector.NativeTrading(SimpleNamespace(service=service), now=lambda: AT)
        kickoff = AT + timedelta(minutes=15)
        distant = AT + timedelta(hours=6)
        hints = [("NBA", distant)] + ([("NHL", kickoff)] if retained else [])
        calls, finished = [], []
        saving, found, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        sleep = asyncio.sleep

        async def catalog(native, league, *args, discover_window, **kw):
            near = discover_window[0] == AT
            calls.append((league, near))
            if near and league == "NHL":
                found.set()
                return {"flyers": offer("kalshi", "hockey", "winner", kickoff)}
            if near:
                return {}
            return {str(i): offer("kalshi", "distant", str(i), distant) for i in range(512)}

        async def save(rows):
            if len(rows) == 512:
                saving.set()
                await release.wait()
            finished.append(len(rows))
            return True

        async def empty(*args, **kwargs):
            return {}

        monkeypatch.setattr(worker, "_restart_hints", lambda *_: hints)
        monkeypatch.setattr(worker, "products", lambda: {})
        monkeypatch.setattr(worker.catalog, "read", catalog)
        monkeypatch.setattr(worker, "save", save)
        monkeypatch.setattr(collector, "pmus", empty)
        monkeypatch.setattr(asyncio, "sleep", lambda _: sleep(0))
        task = asyncio.create_task(worker.discovery(None, SimpleNamespace(requests={})))
        try:
            await asyncio.wait_for(saving.wait(), 1)
            if retained:
                assert calls[:2] == [("NBA", True), ("NHL", True)]
            await asyncio.wait_for(found.wait(), 1)
            assert "flyers" in worker.bindings
            assert "flyers" in worker._book_plan("kalshi")[0]
            release.set()
            for _ in range(20):
                if 512 in finished and 1 in finished:
                    break
                await sleep(0)
            assert {1, 512} <= set(finished)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())


@pytest.mark.parametrize("venue", ["kalshi", "polymarket_us"])
def test_wide_game_cannot_take_every_open_game_slot(venue):
    worker = collector.NativeTrading(None, now=lambda: AT)
    for game, minutes in (("first", 15), ("second", 45)):
        for i in range(MAX_SLUGS + 4):
            key = f"{game}-{i:02}"
            worker.bindings[key] = offer(venue, game, key, AT + timedelta(minutes=minutes), main=False)
            if venue == "kalshi":
                worker.bindings[key]["event_id"] = f"{game}-family-{i % 3 if game == 'first' else 0}"
                worker.bindings[key]["_record"]["event"]["occurrence_id"] = game
            worker.references[key] = AT + timedelta(seconds=25)
    plan, stream = worker._book_plan(venue)
    assert len(plan) == collector.BOOKS_PER_TURN[venue]
    assert sum(key.startswith("second-") for key in plan) == len(plan) // 2
    if venue == "polymarket_us":
        assert stream == subscriptions(worker.bindings, at=AT, references=worker.references)
        assert len(stream) == MAX_SLUGS
        assert {book["event_id"] for book in stream.values()} == {"first", "second"}


def test_open_book_passes_catalog_once_and_preserves_due_and_repayment():
    async def exercise():
        worker = collector.NativeTrading(None, now=lambda: AT)
        order = []

        async def write(name, **options):
            async with worker._publication_slot(**options):
                order.append(name)
                if name == "book":
                    writers.append(asyncio.create_task(write("next", due=False, window_book=True)))
                    await asyncio.sleep(0)

        async with worker._publication_slot(due=False):
            writers = [asyncio.create_task(write("catalog", due=False)),
                       asyncio.create_task(write("book", due=False, window_book=True)),
                       asyncio.create_task(write("due", due=True))]
            await asyncio.sleep(0)
        await asyncio.gather(*writers)
        await writers[-1]
        assert order == ["due", "book", "catalog", "next"]
        assert not worker.ordinary_publications and worker.promoted_book is None

    asyncio.run(asyncio.wait_for(exercise(), 2))


def test_cancelled_book_does_not_reserve_the_next_promotion():
    async def exercise():
        worker = collector.NativeTrading(None, now=lambda: AT)
        order = []

        async def visit(label, **options):
            async with worker._publication_slot(due=False, **options):
                order.append(label)

        async with worker._publication_slot(due=False):
            catalog = asyncio.create_task(visit("catalog"))
            cancelled = asyncio.create_task(visit("cancelled", window_book=True))
            await asyncio.sleep(0)
            assert worker.promoted_book is not None
            cancelled.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancelled
            assert worker.promoted_book is None
            replacement = asyncio.create_task(visit("replacement", window_book=True))
            worker.reference_backlog = True
            maintenance = asyncio.create_task(visit("maintenance", maintenance=True))
            await asyncio.sleep(0)
        await asyncio.gather(catalog, replacement, maintenance)
        assert order == ["maintenance", "replacement", "catalog"]

    asyncio.run(asyncio.wait_for(exercise(), 2))
