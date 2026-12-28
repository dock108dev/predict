"""Exact Polymarket US stream admission uses native activity without inventing EV."""

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

from app.collection.native_trading import BOOKS_PER_TURN, NativeTrading
from app.collection.native_trading_pmus_stream import MAX_SLUGS, DashboardMarketStream
from app.storage.store import stamp


AT = stamp("2026-11-29T06:03:37.529168Z")


def test_stream_close_preserves_task_group_cancellation_during_transport_shutdown():
    async def exercise():
        stream = DashboardMarketStream(now=lambda: AT, allowed=lambda: False)
        finishing = asyncio.Event()
        resumed = asyncio.Event()

        async def transport():
            try:
                await asyncio.Future()
            finally:
                finishing.set()
                await asyncio.Future()

        async def disabled_book_loop():
            await stream.close()
            resumed.set()
            await asyncio.Future()

        stream.task = asyncio.create_task(transport())
        await asyncio.sleep(0)
        book_loop = asyncio.create_task(disabled_book_loop())
        try:
            await asyncio.wait_for(finishing.wait(), timeout=1)
            book_loop.cancel()
            done, _ = await asyncio.wait({book_loop}, timeout=1)
            assert done == {book_loop}
            assert book_loop.cancelled()
            assert not resumed.is_set()
        finally:
            book_loop.cancel()
            await asyncio.gather(book_loop, return_exceptions=True)

    asyncio.run(exercise())


def binding(route, *, event="27", hours=14, main=True, side="Long", terms=None):
    kickoff = (AT + timedelta(hours=hours)).isoformat()
    return dict(
        venue="polymarket_us",
        event_id=event,
        market_id=route,
        route=route,
        outcome_id=side,
        opposite_outcome_id='Short' if side == 'Long' else 'Long',
        native_side=side,
        scheduled_start=kickoff,
        reason=None,
        terms_valid_until=(terms or AT + timedelta(seconds=12)).isoformat(),
        _record=dict(
            event=dict(competition="NBA", scheduled_start=kickoff),
            selection=dict(participant=side),
            comparison_source_metadata=dict(
                alternate=not main if main is not None else None
            ),
        ),
    )


def test_priority_stream_and_one_off_hours_matched_main_event_fit_existing_limits():
    collector = NativeTrading(SimpleNamespace(), now=lambda: AT)
    collector.stream = SimpleNamespace(wanted=frozenset())
    collector.bindings = {
        "exact-left": binding("exact"),
        "exact-right": binding("exact", side="Short"),
        "exact-total": binding("same-event-total"),
        "same-event-alternate": binding("alternate", main=False),
        "uncertified-main": binding("unknown", main=None),
        "later-event": binding("later", event="29", hours=15),
    }
    scheduled, streamed = collector._book_plan("polymarket_us")
    assert set(streamed) == {"exact-left", "exact-right", "exact-total"}
    assert (
        len({book["route"] for book in scheduled.values()})
        <= BOOKS_PER_TURN["polymarket_us"]
    )
    collector.stream.wanted = frozenset(book["route"] for book in streamed.values())
    scope = ("NBA", AT + timedelta(hours=14))
    assert collector._identity_scope("polymarket_us", {}) == scope
    assert (
        collector._identity_scope("polymarket_us", {scope: AT - timedelta(seconds=20)})
        is None
    )
    assert (
        collector._identity_scope("polymarket_us", {scope: AT - timedelta(seconds=30)})
        == scope
    )

    collector.bindings.update(
        {
            "near-main": binding("near-main", hours=1),
            "near-alternate": binding("near-alternate", hours=1, main=False),
            "inactive": binding("inactive", hours=1, terms=AT),
        }
    )
    collector.references["near-alternate"] = AT + timedelta(seconds=20)
    _, streamed = collector._book_plan("polymarket_us")
    assert set(streamed) == {"inactive", "near-main", "near-alternate"}
    collector.stream.wanted = frozenset(book["route"] for book in streamed.values())
    assert collector._identity_scope("polymarket_us", {}) == (
        "NBA",
        AT + timedelta(hours=1),
    )

    for i in range(MAX_SLUGS + 4):
        collector.bindings[str(i)] = binding(f"other-priority-{i}", hours=1)
    _, streamed = collector._book_plan("polymarket_us")
    assert len({book["route"] for book in streamed.values()}) == MAX_SLUGS + 7
    assert "near-alternate" in streamed


class MarketSocket:
    def __init__(self):
        self.images = asyncio.Queue()
        self.command = None
        self.closed = False

    async def send(self, data):
        command = json.loads(data)["subscribe"]
        self.command = command
        for slug in command["marketSlugs"]:
            await self.images.put(
                json.dumps(
                    dict(
                        requestId=command["requestId"],
                        subscriptionType=command["subscriptionType"],
                        marketData=dict(
                            marketSlug=slug,
                            state="MARKET_STATE_OPEN",
                            transactTime="2026-11-29T06:03:36.908035633Z",
                            bids=[
                                dict(px=dict(currency="USD", value=".50"), qty="46.25")
                            ],
                            offers=[
                                dict(px=dict(currency="USD", value=".51"), qty="50")
                            ],
                        ),
                    )
                )
            )

    async def recv(self):
        return await self.images.get()

    async def close(self):
        self.closed = True


async def market_stream(now, *, allowed=lambda: True):
    socket = MarketSocket()

    async def transport(_):
        return socket

    stream = DashboardMarketStream(
        now=now,
        allowed=allowed,
        transport=transport,
        credentials=lambda: SimpleNamespace(check=lambda _: None),
    )
    return stream, socket


def test_stream_preserves_venue_clock_on_a_quiet_synchronized_book():
    async def run():
        now = AT
        stream, socket = await market_stream(lambda: now)
        route = "aec-nba-mia-cle-2026-11-29"
        terms = AT + timedelta(minutes=1)
        subscribed = {
            side: binding(route, terms=terms, side=side) for side in ("Long", "Short")
        }
        try:
            result = await stream.read(
                subscribed, AT + timedelta(seconds=6), new_only=True
            )
            assert set(result) == {"Long", "Short"}
            assert socket.command["marketSlugs"] == [route]
            assert result["Long"]["source_at"] == "2026-11-29T06:03:36.908035633Z"
            assert stamp(result["Long"]["valid_until"]) == stamp(
                "2026-11-29T06:04:06.908035Z"
            )
            assert result["Long"]["levels"] == [dict(price="51/100", quantity="50")]
            assert result["Short"]["levels"] == [dict(price="1/2", quantity="185/4")]
            assert not await stream.read(
                subscribed, AT + timedelta(seconds=6), new_only=True
            )
            now += timedelta(seconds=30)
            assert await stream.read(subscribed, now + timedelta(seconds=6)) == result
            assert not stream.checkpoint_books(subscribed, now + timedelta(seconds=6))
        finally:
            await stream.close()
        assert socket.closed

    asyncio.run(run())


def test_missing_initial_stream_images_reconnect_through_the_subscription_owner():
    async def run():
        now = AT

        class SilentSocket(MarketSocket):
            async def send(self, data):
                self.command = json.loads(data)["subscribe"]

        silent, replacement = SilentSocket(), MarketSocket()
        sockets = iter((silent, replacement))
        connections = []

        async def connect(_):
            socket = next(sockets)
            connections.append(socket)
            return socket

        stream = DashboardMarketStream(now=lambda: now, allowed=lambda: True,
            transport=connect,
            credentials=lambda: SimpleNamespace(check=lambda _: None))
        selected = {"exact": binding("exact", terms=AT + timedelta(minutes=2))}
        try:
            assert not await stream.read(selected, AT + timedelta(seconds=6))
            now += timedelta(seconds=18)
            async with asyncio.timeout(3):
                while not replacement.command:
                    await asyncio.sleep(.01)
            assert connections == [silent, replacement] and silent.closed
            assert stream.progress["interrupted_through"] == now.isoformat()
            rows = await stream.read(selected, now + timedelta(seconds=6), new_only=True)
            assert rows["exact"]["receipts"][0]["subscription_id"] == replacement.command["requestId"]
            assert replacement.command["requestId"] != silent.command["requestId"]
            now += timedelta(seconds=20)
            await asyncio.sleep(.3)
            assert connections == [silent, replacement] and not replacement.closed
        finally:
            await stream.close()

    asyncio.run(run())


def test_checkpoint_reads_exact_existing_stream_without_retargeting_or_renewing_clocks():
    async def run():
        now, enabled = AT, True
        stream, socket = await market_stream(lambda: now, allowed=lambda: enabled)
        route = 'exact-game-winner'
        terms = AT + timedelta(minutes=1)
        original = binding(route, terms=terms)
        try:
            watched = await stream.read({'dashboard': original}, AT+timedelta(seconds=6), new_only=True)
            cursor = dict(stream.offered)
            command = socket.command
            now += timedelta(seconds=2)
            cutoff = now+timedelta(seconds=4)
            checkpoint = stream.checkpoint_books({
                'official:long': original,
                'official:short': binding(route, terms=terms, side='Short'),
                'official:wrong-event': binding(route, event='different', terms=terms),
                'official:wrong-outcome': dict(original, opposite_outcome_id='different'),
                'official:wrong-route': dict(original, route='other'),
            }, cutoff)
            assert set(checkpoint) == {'official:long', 'official:short'}
            assert checkpoint['official:long'] == watched['dashboard']
            assert checkpoint['official:short']['levels'] == [dict(price='1/2', quantity='185/4')]
            assert not stream.checkpoint_books({'too-late': original}, AT+timedelta(seconds=30))
            assert not stream.checkpoint_books({'terms-expire': dict(original, terms_valid_until=cutoff.isoformat())}, cutoff)
            assert stream.offered == cursor and socket.command is command and not socket.closed

            stream.incoming.clear()
            await socket.images.put(json.dumps(dict(requestId=command['requestId'],
                subscriptionType=command['subscriptionType'], marketData=dict(
                    marketSlug=route, state='MARKET_STATE_HALTED', transactTime=now.isoformat()))))
            await asyncio.wait_for(stream.incoming.wait(), timeout=1)
            halted = stream.checkpoint_books({'official:long': original}, cutoff)['official:long']
            assert halted['reason'] == 'native_market_halted' and halted['levels'] == []
            assert halted['source_at'] == now.isoformat()
            enabled = False
            assert stream.checkpoint_books({'official:long': original}, cutoff) == {}
        finally:
            await stream.close()
        assert socket.closed

    asyncio.run(run())


def test_catalog_queue_cannot_discard_a_polled_book(monkeypatch):
    """Catalog discovery can own many tickets while one depth response arrives."""
    async def exercise():
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set())
        trader = NativeTrading(SimpleNamespace(service=service), now=lambda: AT)
        catalog = {side: dict(binding('paired', side=side), levels=[], receipts=[], complete=False)
                   for side in ('Long', 'Short')}
        proof = dict(receipt_id='polymarket_us:poll', status=200, sha256='fixture', received_at=AT.isoformat())
        books = {side: dict(base, received_at=AT.isoformat(), valid_until=(AT+timedelta(seconds=30)).isoformat(),
                            source_at=AT.isoformat(), receipts=[proof], levels=[dict(price='.51', quantity='10')])
                 for side, base in catalog.items()}
        written = []

        def write(batch, **kwargs):
            written.extend((key, row['levels']) for key, row in batch.items())
            return dict(state='ready', published=len(batch))

        monkeypatch.setattr(trader, 'write', write)
        async with trader._publication_slot(due=False):
            discovery = asyncio.create_task(trader.save(catalog))
            await asyncio.sleep(0)
            assert set(trader.pending_publications) == set(catalog)
            polled = asyncio.create_task(trader.save(books))
            await asyncio.sleep(0)
        assert all(await asyncio.gather(discovery, polled))
        assert written == [(key, book['levels']) for key, book in books.items()]
        assert not trader.pending_publications
        assert not any(row['reason'] for row in catalog.values())

    asyncio.run(exercise())


def test_interrupted_poll_records_completed_market_while_sibling_is_waiting(monkeypatch):
    from email.utils import format_datetime
    from app.collection.native_experiment_depth import NativeExperimentDepth

    async def exercise():
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set())
        trader = NativeTrading(SimpleNamespace(service=service), now=lambda: AT)
        monkeypatch.setattr(trader, 'synchronized', lambda *args, **kwargs: {})
        venue = NativeExperimentDepth(now=lambda: AT)
        read = asyncio.Event()

        async def get(_, url, cutoff, **opts):
            if 'waiting' in url:
                await asyncio.Future()
            proof = dict(receipt_id='polymarket_us:completed', requested_at=AT.isoformat(),
                         received_at=AT.isoformat(), status=200, sha256='fixture',
                         headers={'date': format_datetime(AT, usegmt=True)})
            data = dict(marketSlug='done', state='MARKET_STATE_OPEN', transactTime=AT.isoformat(),
                        offers=[dict(px=dict(currency='USD', value='.51'), qty='90')],
                        bids=[dict(px=dict(currency='USD', value='.49'), qty='100')])
            read.set()
            return {'marketData': data}, proof, None

        monkeypatch.setattr(venue, '_read', get)
        plan = {mid+side: binding(mid, side=side) for mid in ('done', 'waiting') for side in ('Long', 'Short')}
        task = asyncio.create_task(trader.publish_exchange_books(venue, None, plan, {}, AT+timedelta(seconds=6)))
        await asyncio.wait_for(read.wait(), 1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled()
        row, = trader.receipt_evidence['polymarket_us'].values()
        item, = row['items']
        assert row['requested_at'] == AT.isoformat()
        assert item['reason'] == 'turn_interrupted_before_selection'
        assert item['last_stage'] == 'validation'
        assert {t['side']: t['disposition'] for t in item['destinations']} == {
            'Long': 'interrupted', 'Short': 'interrupted'}
        assert not trader.pending_publications

    asyncio.run(exercise())


def test_expired_poll_keeps_transport_cost_without_refreshing_either_side():
    import httpx
    from app.collection.native_experiment_depth import NativeExperimentDepth

    async def exercise(status, cancel):
        now = AT
        cutoff = AT + timedelta(seconds=6)
        started, release = asyncio.Event(), asyncio.Event()
        trader = NativeTrading(None, now=lambda: now)
        trader.bindings = {side: binding("line", side=side) for side in ("Long", "Short")}
        plan, _ = trader._book_plan("polymarket_us")

        async def serve(request):
            nonlocal now
            started.set()
            await release.wait()
            now = cutoff + timedelta(milliseconds=1)
            return httpx.Response(status, stream=httpx.ByteStream(b'{}'))

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            async with NativeExperimentDepth(client=client, now=lambda: now) as native:
                reader = asyncio.create_task(trader._read_ordinary_rest(native, plan, cutoff))
                await asyncio.wait_for(started.wait(), timeout=1)
                [(transport, _)] = native.inflight.values()
                if cancel:
                    reader.cancel()
                    await asyncio.gather(reader, return_exceptions=True)
                    assert reader.cancelled() and not transport.done()
                release.set()
                if not cancel:
                    books = await reader
                    assert all(b["reason"] == "cutoff_passed" and not b.get("receipts") for b in books.values())
                _, proof, _ = await transport
                await asyncio.sleep(0)
                [row] = trader.receipt_evidence["polymarket_us"].values()
                assert row["receipt_id"] == proof["receipt_id"] and row["http_status"] == status
                assert row["response_bytes"] == row["transfer_bytes"] == 2
                assert row["parse_reason"] == ("poll_reader_cancelled" if cancel else "poll_reader_cutoff")
                assert row["parse_disposition"] == "not_parsed" and row["admission_disposition"] == "rejected"
                assert row["selection_reason"] == "ordinary" and not row["pending_owner"]
                if status == 200:
                    sides = row["items"][0]["destinations"]
                    assert {s["side"] for s in sides} == {"Long", "Short"}
                    assert all(s["disposition"] == "rejected" and not s["ask"] for s in sides)
                assert "parse_reason" not in proof and native.pmus.counts["dashboard_book_sent"] == 1

    for status in (200, 429):
        for cancel in (False, True):
            asyncio.run(exercise(status, cancel))


def test_every_referenced_open_strike_gets_its_own_subscription_witness():
    async def run():
        stream, socket = await market_stream(lambda: AT)
        offers = {i: binding(f"line-{i}", event=str(i % 3), hours=.25, main=False)
                  for i in range(207)}
        trader = NativeTrading(None, now=lambda: AT)
        trader.bindings = offers
        trader.references = dict.fromkeys(offers, AT + timedelta(minutes=1))
        _, desired = trader._book_plan("polymarket_us")
        assert desired == offers
        try:
            books = await stream.read(desired, AT + timedelta(seconds=6))
            assert books.keys() == offers.keys()
            groups = {}
            for key, book in books.items():
                proof = book["receipts"][0]
                assert proof["market_slug"] == offers[key]["route"]
                groups.setdefault(proof["subscription_id"], set()).add(key)
            assert sorted(map(len, groups.values())) == [7, 100, 100]
            assert len({b["receipts"][0]["connection_id"] for b in books.values()}) == 1
        finally:
            await stream.close()
        assert not stream.images and set(groups) == stream.pending_gaps
    asyncio.run(run())


def test_later_writer_batch_uses_new_image_without_moving_source_or_terms_clocks():
    from app.collection.native_trading import WRITE_BATCH

    async def run(renew):
        now = AT
        stream, socket = await market_stream(lambda: now)
        trader = NativeTrading(None, now=lambda: now)
        watched = {i: binding(f"line-{i}", hours=.25) for i in range(WRITE_BATCH + 1)}
        writes = []

        async def save(books, *, committed):
            nonlocal now
            committed.update(books)
            writes.append(books)
            if len(writes) == 1:
                now += timedelta(seconds=8)
                slug = watched[WRITE_BATCH]["route"]
                if renew:
                    trader.bindings[WRITE_BATCH] = binding(slug, hours=.25, terms=now + timedelta(seconds=50))
                image = stream.images[slug]
                frame = dict(marketSlug=slug, state="MARKET_STATE_OPEN", transactTime=now.isoformat(),
                             bids=[], offers=[dict(px=dict(currency="USD", value=".49"), qty="43")])
                stream._image(frame, json.dumps(frame).encode(), AT.isoformat(),
                              subscription_id=socket.command["requestId"],
                              market_identity=image["market_identity"])
            return True

        trader.save = save
        try:
            await trader.publish_exchange_books(None, stream, {}, watched, AT + timedelta(seconds=6))
            assert list(map(len, writes)) == [WRITE_BATCH, 1]
            latest = writes[-1][WRITE_BATCH]
            assert latest["source_at"] == latest["received_at"] == now.isoformat()
            if renew:
                assert stamp(latest["valid_until"]) == now + timedelta(seconds=30)
            else:
                assert latest["valid_until"] == watched[WRITE_BATCH]["terms_valid_until"]
            assert not stream.ready(watched, now, new_only=True)
        finally:
            await stream.close()
    asyncio.run(run(False))
    asyncio.run(run(True))


def test_upcoming_reference_change_keeps_active_subscription_but_new_open_lines_join():
    collector = NativeTrading(None, now=lambda: AT)
    collector.bindings = {"open": binding("open", hours=.25)}
    for i in range(MAX_SLUGS):
        route = f"later-{i:03}"
        collector.bindings[route] = binding(route, event="later", hours=1.5, main=False)
        collector.references[route] = AT + timedelta(seconds=15)
    _, scope = collector._book_plan("polymarket_us")
    stream = DashboardMarketStream(now=lambda: AT, allowed=lambda: True)
    stream.wanted = frozenset(scope)
    collector.references.pop("later-000")
    _, still = collector._book_plan("polymarket_us", stream)
    assert set(still) == set(scope)
    collector.bindings["new"] = binding("new", hours=.3, main=False)
    _, expanded = collector._book_plan("polymarket_us", stream)
    assert {"open", "new"} <= expanded.keys()
    collector.bindings["later-000"]["reason"] = "native_market_halted"
    _, changed = collector._book_plan("polymarket_us", stream)
    assert "later-000" not in changed and {"open", "new"} <= changed.keys()


def test_busy_writer_renews_expiring_live_prices_between_background_batches():
    from app.collection.native_trading import WRITE_BATCH

    async def run():
        now = AT
        stream, socket = await market_stream(lambda: now)
        trader = NativeTrading(None, now=lambda: now)
        watched = {i: binding(f"line-{i}", hours=.25 if i == 0 else 1.5,
                              terms=AT + timedelta(seconds=60)) for i in range(WRITE_BATCH * 2 + 1)}
        trader.bindings.update(watched)
        writes = []

        async def save(books, *, committed):
            nonlocal now
            committed.update(books)
            writes.append(books)
            if len(writes) == 1:
                now += timedelta(seconds=23)
                for slug in ("line-0", "line-1"):
                    frame = dict(marketSlug=slug, state="MARKET_STATE_OPEN", transactTime=now.isoformat(),
                                 bids=[], offers=[dict(px=dict(currency="USD", value=".49"), qty="43")])
                    stream._image(frame, json.dumps(frame).encode(), AT.isoformat(),
                                  subscription_id=socket.command["requestId"],
                                  market_identity=stream.images[slug]["market_identity"])
            return True

        trader.save = save
        try:
            await trader.publish_exchange_books(None, stream, {}, watched, AT + timedelta(seconds=6))
            assert list(map(len, writes)) == [WRITE_BATCH, 1, WRITE_BATCH, 1]
            assert writes[1][0]["source_at"] == now.isoformat()
            assert set().union(*writes) == watched.keys()
            assert set(stream.ready(watched, now, new_only=True)) == {1}
        finally:
            await stream.close()
    asyncio.run(run())


def test_due_http_reply_enters_writer_before_entire_stream_finishes():
    from app.collection.native_trading import WRITE_BATCH

    async def run():
        stream, _ = await market_stream(lambda: AT)
        trader = NativeTrading(None, now=lambda: AT)
        watched = {i: binding(f"line-{i}", hours=.25) for i in range(WRITE_BATCH + 1)}
        trader.synchronized = lambda *a, **kw: {}
        fallback = {"quiet": binding("quiet", hours=.25)}
        entered = asyncio.Event()
        writes = []

        async def poll(*args, **kwargs):
            return fallback

        async def save(books, *, committed):
            committed.update(books)
            writes.append(set(books))
            if "quiet" in books:
                entered.set()
            elif 0 in books:
                await asyncio.wait_for(entered.wait(), timeout=2)
            return True

        trader.save = save
        trader._read_ordinary_rest = poll
        try:
            await trader.publish_exchange_books(None, stream, fallback, watched, AT + timedelta(seconds=6))
            assert writes == [set(range(WRITE_BATCH)), {"quiet"}, {WRITE_BATCH}]
        finally:
            await stream.close()
    asyncio.run(run())


def test_stream_receipt_burst_during_slow_transaction_retains_all_witnesses():
    trader = NativeTrading(None, now=lambda: AT)
    for i in range(1327):
        trader.note_receipt(dict(source="polymarket_us", receipt_id=str(i)))
    assert len(trader.receipt_evidence["polymarket_us"]) == 1327
    assert not trader.receipt_gaps


def test_waiting_stream_ticket_uses_the_new_frame_at_the_actual_writer_turn():
    async def run():
        now = AT
        stream, socket = await market_stream(lambda: now)
        trader = NativeTrading(None, now=lambda: now)
        trader.stream = stream
        trader.enabled = lambda *args: True
        route = "aec-nba-mia-cle-2026-11-29"
        trader.bindings = {"side": binding(route, hours=.25, terms=AT + timedelta(minutes=1))}
        written = []

        def write(batch, **kwargs):
            written.append(batch["side"])
            return dict(state="ready", published=1)

        trader.write = write
        try:
            books = await stream.read(trader.bindings, AT + timedelta(seconds=6),
                                      new_only=True, acknowledge=False)
            first = books["side"]
            async with trader._publication_slot(due=False):
                pending = asyncio.create_task(trader.save(books))
                await asyncio.sleep(0)
                assert not written and trader.pending_publications
                now += timedelta(seconds=8)
                image = stream.images[route]
                frame = dict(marketSlug=route, state="MARKET_STATE_OPEN", transactTime=now.isoformat(),
                             bids=[], offers=[dict(px=dict(currency="USD", value=".49"), qty="43")])
                stream._image(frame, json.dumps(frame).encode(), AT.isoformat(),
                              subscription_id=socket.command["requestId"], market_identity=image["market_identity"])
            assert await pending
            assert written == [books["side"]]
            assert written[0]["received_at"] == now.isoformat() != first["received_at"]
            assert written[0]["source_at"] == now.isoformat()
            assert written[0]["valid_until"] == (now + timedelta(seconds=30)).isoformat()
            stream.acknowledge(books)
            assert not stream.ready(trader.bindings, None, new_only=True)
        finally:
            await stream.close()

    asyncio.run(asyncio.wait_for(run(), 4))


def test_replacing_future_group_keeps_live_frames_during_unsubscribe_and_fences_old_ids():
    class ChangingSocket(MarketSocket):
        def __init__(self):
            super().__init__()
            self.requests = {}
            self.retired = []

        async def send(self, wire):
            command = json.loads(wire)
            if 'subscribe' in command:
                await super().send(wire)
                for slug in self.command['marketSlugs']:
                    self.requests[slug] = self.command['requestId']
                return
            retired = command['unsubscribe']['requestId']
            self.retired.append(retired)
            # A sibling update arrives before the removal acknowledgement.
            for request, price in [(self.requests['live'], '0.47'), (retired, '0.03')]:
                await self.images.put(json.dumps(dict(requestId=request,
                    subscriptionType='SUBSCRIPTION_TYPE_MARKET_DATA', marketData=dict(
                        marketSlug='live', state='MARKET_STATE_OPEN', transactTime=AT.isoformat(), bids=[],
                        offers=[dict(px=dict(currency='USD', value=price), qty='50')]))))
            await self.images.put(json.dumps(dict(requestId=retired, unsubscribed=True)))

    async def exercise():
        socket = ChangingSocket()

        async def transport(_):
            return socket

        stream = DashboardMarketStream(now=lambda: AT, allowed=lambda: True, transport=transport,
            credentials=lambda: SimpleNamespace(check=lambda _: None))
        scope = {'a': binding('live', hours=.25), 'b': binding('upcoming', hours=1.5)}
        try:
            cutoff = AT + timedelta(seconds=6)
            original = await stream.read(scope, cutoff, new_only=True)
            first, future = (original[k]['receipts'][0]['subscription_id'] for k in ('a', 'b'))
            assert first != future
            added = dict(scope, c=binding('added', hours=.25))
            assert set(await stream.read(added, cutoff, new_only=True)) == {'c'}
            assert not stream.pending_gaps and not socket.retired
            added['b'] = binding('replacement', hours=1.5)
            update = await stream.read(added, cutoff, new_only=True)
            assert set(update) == {'a', 'b'}
            assert update['a']['receipts'][0]['subscription_id'] == first
            assert update['a']['levels'] == [dict(price='47/100', quantity='50')]
            assert socket.retired == [future] and stream.pending_gaps == {future}
            assert not stream.accepts(original['b']) and stream.accepts(update['a'])
            assert stream.full_gap_at is None
        finally:
            await stream.close()
        assert first in stream.pending_gaps and stream.full_gap_at == AT
        assert not stream.images and not stream.withdrawals

    asyncio.run(exercise())


def test_stream_keeps_removal_before_reentry_and_accounts_for_superseded_images():
    now = AT
    audit = {}
    stream = DashboardMarketStream(now=lambda: now, allowed=lambda: True,
        receipt_observer=lambda row: audit.update({row['receipt_id']: row}))
    identity = '27', 'line', 'Long', 'Short'
    stream.wanted_markets['line'] = identity
    scope = {'a': binding('line', hours=.25)}

    def post(price):
        nonlocal now
        now += timedelta(seconds=1)
        offers = [] if price is None else [dict(px=dict(currency='USD', value=price), qty='10')]
        frame = dict(marketSlug='line', state='MARKET_STATE_OPEN', transactTime=now.isoformat(),
                     bids=[], offers=offers)
        stream._image(frame, json.dumps(frame).encode(), AT.isoformat(),
                      subscription_id='request', market_identity=identity)
        return stream.images['line']['receipt']['receipt_id']

    original = post('0.50')
    post('0.51')
    assert audit[original]['items'][0]['disposition'] == 'superseded'
    assert {row['side'] for row in audit[original]['items'][0]['destinations']} == {'Long', 'Short'}
    post(None)
    latest = post('0.49')
    removal = stream.ready(scope, None, new_only=True)
    assert removal['a']['complete'] and not removal['a']['levels']
    stream.acknowledge(removal)
    current = stream.ready(scope, None, new_only=True)
    assert current['a']['levels'] == [dict(price='49/100', quantity='10')]
    stream._lose_images()
    assert audit[latest]['items'][0]['disposition'] == 'interrupted'
    assert not stream.accepts(current['a'])


def test_new_empty_after_acknowledged_empty_still_precedes_reentry():
    # REST can independently restore the Short price between two empty
    # socket images. The second empty remains a removal at the next write.
    now = AT
    stream = DashboardMarketStream(now=lambda: now, allowed=lambda: True)
    identity = '27', 'line', 'Long', 'Short'
    stream.wanted_markets['line'] = identity
    scope = {'a': binding('line', side='Short', hours=.25)}

    def post(bids):
        nonlocal now
        now += timedelta(seconds=1)
        frame = dict(marketSlug='line', state='MARKET_STATE_OPEN', transactTime=now.isoformat(),
                     bids=bids, offers=[])
        stream._image(frame, json.dumps(frame).encode(), AT.isoformat(),
                      subscription_id='request', market_identity=identity)

    post([])
    stream.acknowledge(stream.ready(scope, None, new_only=True))
    post([])
    empty = stream.ready(scope, None, new_only=True)
    post([dict(px=dict(currency='USD', value='0.51'), qty='10')])
    assert stream.ready(scope, None, new_only=True) == empty
    stream.acknowledge(empty)
    assert stream.ready(scope, None, new_only=True)['a']['levels'] == [dict(price='49/100', quantity='10')]


def _completed_market(slug):
    proof = dict(receipt_id="polymarket_us:" + slug, requested_at=AT.isoformat(),
                 received_at=AT.isoformat(), status=200, sha256="f" * 64)
    return dict(binding(slug), receipts=[proof], received_at=AT.isoformat(), source_at=AT.isoformat(),
                valid_until=(AT + timedelta(seconds=6)).isoformat(), levels=[dict(price=".5", quantity="90")])


def test_wide_fallback_keeps_completed_poll_until_writer_handoff(monkeypatch):
    async def exercise():
        trader = NativeTrading(SimpleNamespace(), now=lambda: AT)
        arrived = asyncio.Event()
        monkeypatch.setattr(trader, 'synchronized', lambda *args, **kwargs: {})
        completed = {"http": _completed_market("done")}

        async def stream_read(*args, **kwargs):
            return {i: binding(str(i)) for i in range(25)}

        async def rest(*args, completed_polls, **kwargs):
            completed_polls.update(completed)
            return completed

        async def drain(books):
            if "http" in books:
                arrived.set()
            await asyncio.Future()

        trader._read_ordinary_rest = rest
        task = asyncio.create_task(trader.publish_exchange_books(
            None, SimpleNamespace(read=stream_read), {"http": binding("done")}, {"stream": binding("live")},
            AT + timedelta(seconds=6), writer=SimpleNamespace(drain=drain)))
        await asyncio.wait_for(arrived.wait(), 2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled()
        row, = trader.receipt_evidence["polymarket_us"].values()
        assert row["receipt_id"] == "polymarket_us:done"
        assert row["items"][0]["disposition"] == "interrupted"
        assert row["items"][0]["reason"] == "turn_interrupted_before_selection"

    asyncio.run(exercise())


def test_pending_poll_is_accounted_if_writer_cancelled_before_first_step():
    from app.collection.native_trading import VenueWriter

    async def exercise():
        trader = NativeTrading(SimpleNamespace(), now=lambda: AT)

        async def read(*args, **kwargs):
            return {"side": _completed_market("cancel-before-start")}

        trader.read_exchanges = read
        async with asyncio.TaskGroup() as group:
            writer = VenueWriter(group, {}, trader.now)
            await trader.publish_exchange_books(None, None, {}, {}, AT + timedelta(seconds=6), writer=writer)
            writer.active.cancel()
        row, = trader.receipt_evidence["polymarket_us"].values()
        assert row["items"][0]["disposition"] == "interrupted"

    asyncio.run(exercise())


def test_deferred_http_prefix_accounts_for_every_later_market_once():
    async def exercise():
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set())
        trader = NativeTrading(SimpleNamespace(service=service), now=lambda: AT)
        received = []

        async def read(*args, **kwargs):
            return {f"offer-{i}": _completed_market(f"market-{i}") for i in range(25)}

        def refuse(batch, **kwargs):
            assert len(batch) == 24
            return dict(state="deferred", reason="native_storage_capacity", published=0)

        trader.note_receipt, trader.read_exchanges, trader.write = received.append, read, refuse
        await trader.publish_exchange_books(None, SimpleNamespace(), {}, {}, AT + timedelta(seconds=6))
        assert len(received) == len({r["receipt_id"] for r in received}) == 25
        for row in received:
            assert row["items"][0]["disposition"] == "deferred"
            assert row["items"][0]["reason"] == "native_storage_capacity"

    asyncio.run(exercise())
