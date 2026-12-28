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
                _record=dict(event=dict(scheduled_start=kickoff, competition="NFL"),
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

        monkeypatch.setattr(worker, "_restart_hints", lambda *_: dict.fromkeys(hints, set()))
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
        assert stream.keys() == worker.bindings.keys()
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


def test_failed_first_scan_retries_missing_game_independently_of_catalog_writes(monkeypatch):
    async def exercise():
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources={"novig"},
                                  config=dict(sports=["NFL"], families=["moneyline"]))
        now = AT
        kickoff = AT + timedelta(minutes=40)
        worker = collector.NativeTrading(SimpleNamespace(service=service), now=lambda: now)
        scope = "NFL", kickoff
        worker.discovered["NFL", 0] = AT
        worker.restart_events["kalshi"][scope] = {"missing", "present"}
        worker.bindings["present"] = offer("kalshi", "present", "main", kickoff)
        worker.bindings["present"]["terms_valid_until"] = kickoff.isoformat()
        # Ordinary discovery gets its read before the recovery turn.
        assert worker._identity_scope("kalshi", {}) is None
        now += collector.IDENTITY_RETRY_WAIT
        assert worker._identity_scope("kalshi", {}) == scope
        assert worker._identity_scope("polymarket_us", {}) is None
        assert worker._identity_scope("kalshi", {scope: now}) is None
        assert set(worker.bindings) == {"present"}
        returned = asyncio.Event()

        async def exact_read(self, native, league, events, *, discover_window, **kwargs):
            assert league == "NFL" and discover_window == (kickoff, kickoff + timedelta(milliseconds=1))
            returned.set()
            return {
                key: dict(offer("kalshi", event, key, kickoff), terms_valid_until=kickoff.isoformat())
                for key, event in (("recovered", "missing"), ("other", "unrelated"))
            }

        monkeypatch.setattr(collector.Catalog, "read", exact_read)
        monkeypatch.setattr(worker, "products", lambda: {})
        task = asyncio.create_task(worker.refresh_identity(None, None, "kalshi"))
        try:
            await asyncio.wait_for(returned.wait(), 2)
            assert set(worker.bindings) == {"present", "recovered"}
            assert "recovered" in worker._book_plan("kalshi")[0]
            assert not worker.priced_expiries
            now += collector.IDENTITY_RETRY_WAIT
            assert worker._identity_scope("kalshi", {}) is None
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())


@pytest.mark.parametrize("case", ["stop", "pause", "expired", "closed", "wrong_start"])
def test_recovery_cannot_admit_unusable_or_stopped_catalog(monkeypatch, case):
    async def exercise():
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set(),
                                  config=dict(sports=["NFL"], families=["moneyline"]))
        now = AT
        kickoff = AT + timedelta(minutes=6)
        worker = collector.NativeTrading(SimpleNamespace(service=service), now=lambda: now)
        worker.discovered["NFL", 0] = now - collector.IDENTITY_RETRY_WAIT
        worker.restart_events["polymarket_us"]["NFL", kickoff] = {"missing"}
        returned = asyncio.Event()

        async def read(*args, **kwargs):
            nonlocal now
            service.globally_stopped = case == "stop"
            if case == "pause":
                service.paused_sources.add("polymarket_us")
            if case == "closed":
                now += timedelta(minutes=1)
            start = kickoff if case != "wrong_start" else kickoff + timedelta(minutes=1)
            book = offer("polymarket_us", "missing", "main", start)
            book["terms_valid_until"] = (AT if case == "expired" else kickoff).isoformat()
            returned.set()
            return {"main": book}

        monkeypatch.setattr(worker, "products", lambda: {})
        monkeypatch.setattr(collector, "pmus", read)
        task = asyncio.create_task(worker.refresh_identity(None, None, "polymarket_us"))
        try:
            await asyncio.wait_for(returned.wait(), 2)
            assert not task.done()
            assert not worker.bindings
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())


@pytest.mark.parametrize("venue", ["kalshi", "polymarket_us"])
def test_missing_native_role_retries_current_reference_main_inside_existing_turn(venue):
    worker = collector.NativeTrading(None, now=lambda: AT)
    for i in range(MAX_SLUGS + 4):
        key = f"alternate-{i:02}"
        worker.bindings[key] = offer(venue, "first", key, AT + timedelta(minutes=35), main=False)
        worker.references[key] = AT + timedelta(seconds=25)
    for key in ("z-current", "z-expired", "z-explicit-alternate"):
        binding = offer(venue, "first", key, AT + timedelta(minutes=35), main=False)
        if key != "z-explicit-alternate":
            binding["_record"]["comparison_source_metadata"]["alternate"] = None
        worker.bindings[key] = binding
        worker.reference_main_lines[key] = True
        worker.references[key] = AT if key == "z-expired" else AT + timedelta(seconds=25)
    # Ordinary rotation alone will not reach this late strike on the first turn.
    plan, stream = worker._book_plan(venue)
    assert len(plan) == collector.BOOKS_PER_TURN[venue]
    assert "z-current" in plan and "z-explicit-alternate" not in plan
    if venue == "polymarket_us":
        assert "z-current" in list(stream)[:MAX_SLUGS]
        assert "z-expired" in list(stream)[MAX_SLUGS:]
        assert "z-explicit-alternate" not in list(stream)[:MAX_SLUGS]


def test_kalshi_uses_measured_writer_time_to_avoid_queueing_expired_books():
    now = AT
    worker = collector.NativeTrading(None, now=lambda: now)
    for game in range(6):
        for strike in range(30):
            key = f"{game}-{strike:02}"
            worker.bindings[key] = offer("kalshi", str(game), key, AT + timedelta(minutes=25),
                                         main=strike == 0)
            worker.references[key] = AT + timedelta(minutes=10)
    activity = worker.progress["feed_activity"].setdefault("kalshi", {})
    activity["recent_publications"] = [dict(save_batch_ms=9500, published_rows=24)]
    first, _ = worker._book_plan("kalshi")
    # At 9.5 s per transaction, attempting 9 transactions under a single
    # 30 s clock guarantees some are stale before they can be used.
    assert len(first) == collector.WRITE_BATCH // 2
    assert {b["event_id"] for b in first.values()} == set("012345")
    assert all(f"{g}-00" in first for g in range(6))
    now += timedelta(seconds=10)
    second, _ = worker._book_plan("kalshi")
    assert set(second) - set(first)
    assert all(f"{g}-00" in second for g in range(6))
    activity["recent_publications"] = [dict(save_batch_ms=500, published_rows=24)]
    now += timedelta(seconds=10)
    assert len(worker._book_plan("kalshi")[0]) == collector.KALSHI_BATCH_MARKETS


def test_two_kalshi_batches_beat_pending_discovery_without_losing_first_valid_books():
    from email.utils import format_datetime

    async def exercise():
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set())
        worker = collector.NativeTrading(SimpleNamespace(service=service), now=lambda: AT)
        catalog, batches, forwarded = {}, [], {}
        # First GET mixes eight already-known hockey markets with 92
        # new NBA markets. The remainder fit in the second GET.
        for start, end in ((0, 100), (100, 200)):
            members = [f'ticker-{i}' for i in range(start, end)]
            proof = dict(receipt_id=f'kalshi:batch-{start}', status=200, sha256='1'*64,
                         received_at=AT.isoformat(), requested_at=AT.isoformat(),
                         headers=dict(date=format_datetime(AT, usegmt=True)),
                         _audit_members=members, _audit_member_count=len(members))
            books = {}
            for i in range(start, end):
                for side, peer in [('yes', 'no'), ('no', 'yes')]:
                    key = f'{i}-{side}'
                    base = dict(offer('kalshi', 'NHL' if i < 8 else 'NBA', f'ticker-{i}', AT+timedelta(minutes=20)),
                                native_side=side, outcome_id=side, opposite_outcome_id=peer,
                                receipts=[], complete=False, levels=[])
                    if i >= 8:
                        catalog[key] = base
                    books[key] = dict(base, levels=[dict(price='1/2', quantity='20')], receipts=[proof],
                                      received_at=AT.isoformat(), valid_until=(AT+timedelta(seconds=30)).isoformat())
            batches.append(books)

        def write(batch, **kwargs):
            for key, book in batch.items():
                if book.get('levels'):
                    assert key not in forwarded
                    forwarded[key] = book
            return dict(state='ready', published=len(batch))

        worker.write = write
        async with worker._publication_slot(due=False):
            pending = asyncio.create_task(worker.save(catalog))
            await asyncio.sleep(0)
            assert len(worker.pending_publications) == 384
            assert all(b['reason'] == 'book_unobserved' for b in worker.pending_publications.values())
            polls = [asyncio.create_task(worker.save(rows)) for rows in batches]
            await asyncio.sleep(0)
        assert all(await asyncio.gather(pending, *polls))
        assert forwarded == batches[0] | batches[1]
        assert all(b['reason'] is None for b in catalog.values())
        assert not worker.pending_publications

    asyncio.run(asyncio.wait_for(exercise(), 5))


def test_discovery_never_displaces_confirmed_empty_halted_or_failed_book():
    from app.comparison.native_observation import adopt, discovery_only

    catalog = dict(offer('kalshi', 'game', 'spread', AT+timedelta(minutes=20)),
                   receipts=[], complete=False, levels=[])
    first = dict(catalog, source_at=AT.isoformat(), received_at=AT.isoformat(),
                 valid_until=(AT+timedelta(seconds=30)).isoformat(),
                 levels=[dict(price='1/2', quantity='20')])
    assert discovery_only(catalog)
    assert adopt(catalog, first, dashboard=True) is first
    assert adopt(first, catalog, dashboard=True) is first
    for other in [dict(first, complete=True, levels=[]), dict(first, reason='native_market_halted', levels=[]),
                  dict(first, reason='native_market_withdrawn', levels=[]), dict(catalog, reason='timeout')]:
        assert not discovery_only(other)
        assert adopt(other, catalog, dashboard=True) is other
    assert adopt(catalog, dict(first, market_id='crossed'), dashboard=True) is catalog


@pytest.mark.parametrize("venue,slots", [("polymarket_us", 6), ("kalshi", 12)])
def test_open_games_survive_main_reservation_on_a_wide_slate(venue, slots):
    worker = collector.NativeTrading(None, now=lambda: AT)
    worker.progress["feed_activity"][venue] = dict(recent_publications=[
        dict(save_batch_ms=9500, published_rows=24)])
    for game in range(slots):
        for strike in range(8):
            market = f"{game:02}-{strike}"
            worker.bindings[market] = offer(venue, str(game), market, AT + timedelta(minutes=15),
                                            main=game == 0 and strike in (1, 2, 3))
            worker.references[market] = AT + timedelta(seconds=20)
    plan, _ = worker._book_plan(venue)
    assert len(plan) == slots
    # One oldest strike and one verified main from game zero are protected.
    # Additional mains from that game must not crowd out an entire game.
    assert "00-0" in plan and "00-1" in plan
    assert len({b['event_id'] for b in plan.values()}) >= slots - 1


def test_main_reservation_survives_when_a_single_game_has_three_late_mains():
    worker = collector.NativeTrading(None, now=lambda: AT)
    for strike in range(12):
        market = f"{strike:02}"
        worker.bindings[market] = offer("polymarket_us", "game", market, AT + timedelta(minutes=15),
                                        main=strike >= 9)
        worker.references[market] = AT + timedelta(seconds=20)
    plan, _ = worker._book_plan("polymarket_us")
    assert len(plan) == 6 and {"00", "09", "10", "11"} <= plan.keys()
