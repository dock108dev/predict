import asyncio
from copy import deepcopy
from datetime import timedelta
from fractions import Fraction as F
import json
from types import SimpleNamespace

import httpx
import pytest

from app.collection import dashboard_pmus
from app.collection.native_trading_identity import (
    college_reviews,
    link,
    native_event,
    record,
    expected,
)
from app.collection.native_trading_novig import bindings as novig_bindings
from app.storage import native_trading
from app.storage.store import stamp
from tests.test_dashboard_pmus import (
    AT,
    KICKOFF,
    KINDS,
    event,
    market,
    response,
    fee_metadata,
)
from tests.test_novig_experiment_depth import (
    CUTOFF,
    binding,
    market as novig_market,
    receipt as novig_receipt,
    uid,
)


@pytest.mark.parametrize("capture", [False, True])
@pytest.mark.parametrize("error", [None, RuntimeError("synthetic child failure")])
def test_pregame_owner_supervises_dashboard_independently_of_capture(monkeypatch, tmp_path, capture, error):
    from unittest.mock import AsyncMock, Mock

    from app.collection import experiment_depth
    from app.collection.data_runtime import DataRuntime
    from app.collection.experiment_acquisition import ExperimentAcquisition
    from app.collection.native_trading import NativeTrading
    from app.collection.pregame_owner import PregameOwner

    async def exercise():
        restarted = asyncio.Event()
        clients = []
        ticks = []

        async def worker(self, novig, native):
            clients.append((novig, native))
            if len(clients) == 1:
                if error:
                    raise error
                return
            restarted.set()
            await asyncio.Future()

        async def tick(self, pair):
            ticks.append(pair)

        monkeypatch.setattr(NativeTrading, "run", worker)
        monkeypatch.setattr(experiment_depth.ExperimentDepth, "tick", tick)
        monkeypatch.setattr(ExperimentAcquisition, "run", AsyncMock())
        service = SimpleNamespace(
            config=dict(requests_per_source=0, source_bytes=0, backoff_seconds=[0],
                        experiment_capture_enabled=capture),
            directory=tmp_path, dispatch=True, globally_stopped=False, paused_sources=set(),
            pause=AsyncMock(), cleanup_errors=[], ingress=Mock(),
            workers={"sportsgameodds": SimpleNamespace(now=lambda: AT,
                experiment_late_windows=[(AT, AT + timedelta(seconds=60))])}, sink=SimpleNamespace())
        owner = PregameOwner(service)
        runtime = DataRuntime(service=service)
        runtime.board = owner
        runtime.persist_control = AsyncMock()
        monkeypatch.setattr(owner, "seed", lambda: None)
        monkeypatch.setattr(owner, "turn", lambda: None)
        monkeypatch.setattr(owner.research, "start", AsyncMock())
        await owner.start()
        try:
            await asyncio.wait_for(restarted.wait(), timeout=2)
            assert not owner.acquisition_due()
            assert len(clients) == 2 and clients[0] == clients[1]
            assert ticks == ([clients[0]] if capture else [])
            supervised = owner.dashboard.progress["workers"]["native_dashboard"]
            assert supervised["state"] == "running"
            assert supervised["reason"] == ("RuntimeError" if error else "worker_exited")
            if capture:
                assert owner.experiment is not None
                await owner.experiment_depth.close()
                assert owner.experiment_depth.task.done()
            else:
                assert owner.experiment is owner.experiment_depth is None
            assert not owner.dashboard.task.done()
            assert owner.dashboard.novig_attempts is None
            assert not clients[0][1].closed
            runtime.prepare_status()
            assert service.worker_health["quote_lanes"]["polymarket_us_rest"]["state"] == "quiet"
            await runtime.control("pause", {"source": "polymarket_us"})
            service.pause.assert_awaited_once_with("polymarket_us")
            assert not clients[0][1].allowed("polymarket_us")
            assert clients[0][1].allowed("kalshi")
        finally:
            await owner.close()
        assert owner.dashboard.task.done() and clients[0][1].closed and clients[0][0].client.is_closed
        runtime.prepare_status()
        assert service.worker_health["quote_lanes"]["polymarket_us_rest"]["reason"] == "dashboard_owner_exited"

    asyncio.run(exercise())


def test_source_worker_recovers_after_cooldown_without_interrupting_other_feeds(monkeypatch):
    from app.collection.native_trading import NativeTrading
    from app.collection.runtime_status import read_runtime
    from app.collection.runtime_work import dashboard_feeds
    from tests.test_data_runtime_unit import runtime_row
    from unittest.mock import Mock

    async def exercise():
        service = SimpleNamespace(config=dict(backoff_seconds=[0], reconnect_failures=2))
        worker = NativeTrading(SimpleNamespace(service=service), now=lambda: AT)
        launches = []
        cooling = asyncio.Event()
        resume = asyncio.Event()
        recovered = asyncio.Event()

        async def exits():
            launches.append('Kalshi')
            if len(launches) == 3:
                recovered.set()
                await asyncio.Future()

        async def controlled_sleep(delay):
            if delay:
                cooling.set()
                await resume.wait()

        monkeypatch.setattr(asyncio, 'sleep', controlled_sleep)
        task = asyncio.create_task(worker.supervise('native_books_kalshi', exits))
        await asyncio.wait_for(cooling.wait(), timeout=1)
        worker.progress['feed_activity'].update(
            polymarket_us=dict(state='receiving', bindings=True, checked_at=AT.isoformat(),
                               last_attempt_at=AT.isoformat(), last_accepted_at=AT.isoformat()),
            novig=dict(state='quiet', reason='no_pregame_markets', checked_at=AT.isoformat()),
        )
        feeds = dashboard_feeds(worker.progress, AT)
        db = Mock()
        db.execute.return_value.fetchone.return_value = runtime_row(
            heartbeat_at=AT, status=dict(worker_health=dict(feeds=feeds)))
        runtime = read_runtime(db, AT)
        assert runtime['healthy']
        published = {row['provider']: row for row in runtime['status']['worker_health']['feeds']}
        assert launches == ['Kalshi', 'Kalshi']
        assert published['kalshi']['state'] == 'retrying'
        assert published['kalshi']['reason'] == 'worker_exited'
        assert published['kalshi']['retry_at'] == (AT+timedelta(seconds=120)).isoformat()
        assert published['polymarket_us']['state'] == 'receiving'
        assert published['novig']['state'] == 'quiet'
        later = {row['provider']: row for row in dashboard_feeds(worker.progress, AT+timedelta(minutes=2))}
        assert later['polymarket_us']['state'] == 'stalled'
        resume.set()
        try:
            await asyncio.wait_for(recovered.wait(), timeout=1)
            assert worker.progress['workers']['native_books_kalshi']['state'] == 'running'
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())


def test_novig_transport_and_publication_progress_do_not_fence_current_books():
    from app.collection.runtime_work import dashboard_feeds, novig_interruption

    progress = dict(feed_activity=dict(novig=dict(state='receiving', bindings=True,
        checked_at=AT.isoformat(), last_attempt_at=AT.isoformat(), last_accepted_at=AT.isoformat())))
    feed = progress['feed_activity']['novig']
    later = AT + timedelta(seconds=70)

    def read():
        feeds = dashboard_feeds(progress, later)
        novig = next(row for row in feeds if row['provider'] == 'novig')
        return novig['state'], novig['reason'], novig_interruption(dict(feeds=feeds))

    feed['last_accepted_at'] = feed['last_response_at'] = (AT + timedelta(seconds=20)).isoformat()
    assert read() == ('receiving', None, None)
    feed['last_accepted_at'] = AT.isoformat()
    assert read() == ('deferred', 'venue_price_admission_overdue', None)
    feed['last_response_at'] = AT.isoformat()
    assert read() == ('stalled', 'venue_turn_overdue', AT.isoformat())
    feed['last_publication_at'] = later.isoformat()
    assert read() == ('deferred', 'venue_price_admission_overdue', None)
    feed['last_publication_at'] = AT.isoformat()
    feed['checked_at'] = later.isoformat()
    assert read() == ('stalled', 'venue_receipt_overdue', AT.isoformat())


def test_running_calculation_finishes_and_only_latest_waiting_offer_publishes(monkeypatch):
    from threading import Event

    from app.collection.native_trading import NativeTrading

    async def scenario():
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set())
        worker = NativeTrading(SimpleNamespace(service=service), now=lambda: AT)
        started, finish = Event(), Event()
        calls = []

        def book(market, sequence):
            at = AT + timedelta(seconds=sequence)
            return dict(venue='novig', event_id='event', market_id=market, outcome_id='a',
                        opposite_outcome_id='b', sequence=sequence, source_at=at.isoformat(),
                        received_at=at.isoformat(), valid_until=at.isoformat(), levels=[dict(price='.5', quantity='10')])

        def write(batch, **_):
            calls.append({key: entry['sequence'] for key, entry in batch.items()})
            if len(calls) == 1:
                started.set()
                assert finish.wait(2)
            return dict(state='ready', published=len(batch))

        monkeypatch.setattr(worker, 'write', write)
        first = asyncio.create_task(worker.save({'offer': book('same', 1)}))
        assert await asyncio.to_thread(started.wait, 2)
        try:
            middle = asyncio.create_task(worker.save({'offer': book('same', 2), 'other': book('other', 2)}))
            await asyncio.sleep(0)
            latest = asyncio.create_task(worker.save({'offer': book('same', 3)}))
            await asyncio.sleep(0)
            assert calls == [{'offer': 1}]
            assert not first.done()
        finally:
            finish.set()
        assert all(await asyncio.gather(first, middle, latest))
        assert calls == [{'offer': 1}, {'other': 2}, {'offer': 3}]
        assert not worker.pending_publications
        assert worker.progress['pending_publications_replaced'] == 1

    asyncio.run(scenario())


def test_native_dashboard_advances_publication_time_only_for_committed_rows(monkeypatch):
    from app.collection.native_trading import NativeTrading

    async def exercise():
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set())
        owner = SimpleNamespace(service=service, _near_checkpoint=lambda: False)
        now = [AT]
        worker = NativeTrading(owner, now=lambda: now[0])
        result = dict(state="ready", published=0)
        monkeypatch.setattr(worker, "write", lambda _: dict(result))
        assert await worker.save({})
        assert "last_publication" not in worker.progress

        result.update(state="deferred", reason="native_snapshot_capacity", published=1)
        assert not await worker.save({"one": {"venue": "kalshi"}, "two": {"venue": "novig"}})
        assert worker.progress["last_publication"] == AT.isoformat()
        assert worker.progress["reason"] == "native_snapshot_capacity"

        now[0] += timedelta(seconds=1)
        result.update(state="ready", published=0)
        assert await worker.save({"one": {"venue": "kalshi"}})
        assert worker.progress["last_publication"] == AT.isoformat()

        result.update(published=1)
        assert await worker.save({"one": {"venue": "kalshi"}})
        assert worker.progress["last_publication"] == now[0].isoformat()

    asyncio.run(exercise())


@pytest.mark.parametrize('protected', [False, True])
def test_native_dashboard_retries_same_observation_after_monitor_admission(monkeypatch, protected):
    from threading import Event

    from app.collection.native_trading import NativeTrading, SGO_MONITOR_ADMISSION_PENDING

    async def exercise():
        idle = Event()
        idle.set()
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set(),
                                  sink=SimpleNamespace(sgo_monitor_admission_idle=idle))
        checkpoint = False
        worker = NativeTrading(SimpleNamespace(service=service, _near_checkpoint=lambda: checkpoint))
        first_attempt = asyncio.Event()
        loop = asyncio.get_running_loop()
        writes = []

        def write(batch):
            writes.append(batch)
            if len(writes) == 1:
                idle.clear()
                loop.call_soon_threadsafe(first_attempt.set)
                return dict(state='deferred', reason=SGO_MONITOR_ADMISSION_PENDING)
            return dict(state='ready', published=1)

        monkeypatch.setattr(worker, 'write', write)
        observation = {'vendor-offer': {'venue': 'kalshi'}}
        saved = asyncio.create_task(worker.save(observation))
        try:
            await asyncio.wait_for(first_attempt.wait(), timeout=1)
            assert not saved.done()
            checkpoint = protected
        finally:
            idle.set()
        assert await asyncio.wait_for(saved, timeout=1)
        assert writes == [observation] * 2

    asyncio.run(exercise())


def test_due_main_novig_write_passes_queued_catalog_without_interrupting_active_writer(monkeypatch):
    from threading import Event

    from app.collection.native_trading import NativeTrading

    async def exercise():
        loop = asyncio.get_running_loop()
        started, release = asyncio.Event(), Event()
        worker = NativeTrading(None, now=lambda: AT)
        worker.enabled = lambda _venue=None: True
        writes = []

        def write(batch, *, timing=None):
            name, = batch
            writes.append(name)
            if name == 'active':
                loop.call_soon_threadsafe(started.set)
                assert release.wait(1)
            return dict(state='ready', published=1)

        monkeypatch.setattr(worker, 'write', write)
        active = asyncio.create_task(worker.save({'active':{'venue':'kalshi'}}))
        await asyncio.wait_for(started.wait(), 1)
        waiting = asyncio.create_task(worker.save({'catalog':{'venue':'prophetx'}}))
        await asyncio.sleep(0)
        timing = dict(pregame_main=True, book_valid_until=(AT+timedelta(seconds=4)).isoformat())
        due = asyncio.create_task(worker.save({'exact':{'venue':'novig'}}, timing=timing))
        await asyncio.sleep(0)
        release.set()
        assert all(await asyncio.gather(active, waiting, due))
        assert writes == ['active', 'exact', 'catalog']
        assert timing['local_publication_queue_ms'] >= 0

    asyncio.run(exercise())


@pytest.mark.parametrize('with_due', [False, True])
def test_publication_turn_serves_waiting_maintenance_between_catalog_batches(with_due):
    from app.collection.native_trading import NativeTrading

    async def exercise():
        worker = NativeTrading(None, now=lambda: AT)
        first_started = asyncio.Event()
        release_first = asyncio.Event()
        order = []

        async def catalog():
            for batch in range(3):
                async with worker._publication_slot(due=False):
                    order.append(f'catalog {batch}')
                    if batch == 0:
                        first_started.set()
                        await release_first.wait()
                    await asyncio.sleep(0)

        async def visit(label, *, due=False, independent=False):
            async with worker._publication_slot(due=due, independent=independent):
                order.append(label)

        active = asyncio.create_task(catalog())
        await first_started.wait()
        cancelled = asyncio.create_task(visit('cancelled'))
        maintenance = asyncio.create_task(visit('maintenance'))
        due = asyncio.create_task(visit('due', due=True)) if with_due else None
        await visit('independent', independent=True)
        await asyncio.sleep(0)
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        release_first.set()
        await asyncio.gather(active, maintenance, *([due] if due else []))
        expected = ['catalog 0', 'independent']
        if with_due:
            expected.append('due')
        assert order == [*expected, 'maintenance', 'catalog 1', 'catalog 2']

    asyncio.run(asyncio.wait_for(exercise(), 2))


def test_publication_maintenance_drains_its_work_and_rechecks_when_quiet(monkeypatch):
    from app.collection import native_trading as collector

    async def exercise():
        loop = asyncio.get_running_loop()
        periodic = asyncio.Event()
        worker = collector.NativeTrading(None, now=lambda: AT)
        worker._maintenance_window_open = lambda: True
        outcomes = iter((dict(published=0), dict(published=1), None, None))
        turns = []

        def write():
            turn = next(outcomes, None)
            turns.append(turn)
            if len(turns) == 4:
                loop.call_soon_threadsafe(periodic.set)
            return turn

        monkeypatch.setattr(collector, 'TURN_PAUSE_SECONDS', 0)
        monkeypatch.setattr(collector, 'PUBLICATION_MAINTENANCE_INTERVAL', timedelta(milliseconds=20))
        monkeypatch.setattr(worker, '_write_maintenance', write)
        task = asyncio.create_task(worker.maintain_publication())
        try:
            await asyncio.wait_for(periodic.wait(), 2)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert turns == [dict(published=0), dict(published=1), None, None]

    asyncio.run(exercise())


@pytest.mark.parametrize("stream_committed", [True, False])
def test_ready_stream_publishes_while_unrelated_rest_book_is_pending(monkeypatch, stream_committed):
    from app.collection.native_trading import NativeTrading

    async def exercise():
        trader = NativeTrading(None, now=lambda: AT)
        streamed = dict(venue="polymarket_us", event_id="game", market_id="stream", reason=None,
                        scheduled_start=(AT + timedelta(minutes=20)).isoformat(),
                        valid_until=(AT + timedelta(seconds=30)).isoformat())
        rest = dict(venue="polymarket_us", event_id="game", market_id="rest", reason=None)
        rest_started, stream_published = asyncio.Event(), asyncio.Event()
        writes, acknowledged = [], []
        cutoff = AT + timedelta(seconds=6)

        async def read_stream(bindings, deadline, *, new_only, acknowledge):
            assert bindings == {"stream": streamed}
            assert deadline == cutoff and new_only and not acknowledge
            return {"stream": streamed}

        async def read_rest(bindings, deadline, *, batch, pace_polymarket, dashboard):
            assert bindings == {"rest": rest}
            assert deadline == cutoff and batch and pace_polymarket and dashboard
            rest_started.set()
            await stream_published.wait()
            return {"rest": rest}

        async def save(observations, *, committed):
            writes.append(set(observations))
            if "stream" in observations:
                await rest_started.wait()
                stream_published.set()
                if stream_committed:
                    committed.update(observations)
                return stream_committed
            return True

        def acknowledge(observations):
            if "stream" in observations:
                acknowledged.append(observations["stream"])

        monkeypatch.setattr(trader, "synchronized", lambda *args, **kwargs: {})
        monkeypatch.setattr(trader, "save", save)
        stream = SimpleNamespace(read=read_stream, acknowledge=acknowledge, ready=lambda *a, **kw: {})
        await asyncio.wait_for(trader.publish_exchange_books(
            SimpleNamespace(read_native=read_rest), stream, {"stream": streamed, "rest": rest},
            {"stream": streamed}, cutoff,
        ), timeout=2)
        assert writes == [{"stream"}, {"rest"}]
        assert acknowledged == ([streamed] if stream_committed else [])

    asyncio.run(exercise())


@pytest.mark.parametrize("stream_state", ["settled", "missing_image", "changed_scope"])
def test_pmus_fallback_slots_serve_due_books_outside_covered_stream(monkeypatch, stream_state):
    from app.collection.native_trading import BOOKS_PER_TURN, NativeTrading
    from app.collection.native_trading_pmus_stream import MAX_SLUGS, DashboardMarketStream
    from tests.test_dashboard_pmus_stream import AT as stream_at
    from tests.test_dashboard_pmus_stream import binding as pmus_binding

    async def exercise():
        cutoff = stream_at + timedelta(seconds=6)
        trader = NativeTrading(None, now=lambda: stream_at)
        stream = DashboardMarketStream(now=lambda: stream_at, allowed=lambda: True)
        capacity = BOOKS_PER_TURN["polymarket_us"]
        streamed = [f"covered-{i:02d}" for i in range(MAX_SLUGS)]
        alternates = [f"rest-{i:02d}" for i in range(capacity + 1)]
        for route in streamed + alternates:
            for side in ("Long", "Short"):
                trader.bindings[route, side] = pmus_binding(route, hours=1.5, main=route in streamed, side=side)
                trader.references[route, side] = cutoff
        for route in streamed:
            exact_market = ("27", route, "Long", "Short")
            stream.wanted_markets[route] = exact_market
            stream.images[route] = {"market_identity": exact_market}
        stream.wanted = frozenset(stream.wanted_markets)
        witness = streamed[0]
        if stream_state == "missing_image":
            stream.images.pop(witness)
        elif stream_state == "changed_scope":
            for side in ("Long", "Short"):
                trader.references.pop((witness, side))

        async def quiet_stream(scope, deadline, **_):
            assert deadline == cutoff
            assert len({row["route"] for row in scope.values()}) == MAX_SLUGS
            return {}

        requested = set()

        async def read_rest(bindings, deadline, *, batch, pace_polymarket, dashboard):
            assert deadline == cutoff and batch and pace_polymarket and dashboard
            requested.update(bindings)
            return {}

        monkeypatch.setattr(trader, "synchronized", lambda *args, **kwargs: {})
        monkeypatch.setattr(stream, "read", quiet_stream)
        plan, desired = trader._book_plan("polymarket_us", stream)
        planned_routes = {route for route, _ in plan}
        assert len(planned_routes) == capacity
        await trader.read_exchanges(SimpleNamespace(read_native=read_rest), stream, plan, desired, cutoff)
        if stream_state == "changed_scope":
            assert not any((witness, side) in desired for side in ("Long", "Short"))
            assert {(witness, "Long"), (witness, "Short")} <= requested
        else:
            expected = alternates[:capacity]
            if stream_state == "missing_image":
                expected = [witness, *expected[:-1]]
            assert requested == {(route, side) for route in expected for side in ("Long", "Short")}

    asyncio.run(exercise())


def test_pmus_stream_keeps_delivering_across_rest_rotation_with_six_fallback_slots(monkeypatch):
    from email.utils import format_datetime

    from app.collection.current_policy import DEFAULT
    from app.collection.native_experiment_depth import NativeExperimentDepth
    from app.collection.native_trading import BOOKS_PER_TURN, NativeTrading
    from app.collection.native_trading_pmus_stream import DashboardMarketStream, subscriptions
    from app.comparison.native_observation import PMUS_STREAM
    from tests.test_dashboard_pmus_stream import AT as stream_at, MarketSocket, binding

    async def exercise():
        at = stream_at
        turns = []
        pools = []
        calls = []
        venues = BOOKS_PER_TURN['polymarket_us']
        service = SimpleNamespace(config=DEFAULT, dispatch=True, globally_stopped=False, paused_sources=[])
        owner = SimpleNamespace(service=service, _near_checkpoint=lambda: False)
        trader = NativeTrading(owner, now=lambda: at)
        trader.bindings = {key: binding(key, hours=1.5, main=key in ('live', 'missing'),
                                        terms=at+timedelta(minutes=3))
                           for key in ('live', 'missing', 'departing', *(f'alt-{x}' for x in range(venues+1)))}
        trader.references['departing'] = at+timedelta(minutes=2)

        def market(slug):
            return dict(marketSlug=slug, state='MARKET_STATE_OPEN', transactTime=at.isoformat(),
                bids=[dict(px=dict(value='.50', currency='USD'), qty='100')],
                offers=[dict(px=dict(value='.51', currency='USD'), qty='100')])

        class Fixtures(MarketSocket):
            async def send(self, data):
                message = json.loads(data)
                if 'unsubscribe' in message:
                    await self.images.put(json.dumps(dict(requestId=message['unsubscribe']['requestId'],
                                                         unsubscribed=True)))
                else:
                    self.command = message['subscribe']
                    await self.update()

            async def update(self):
                for slug in set(self.command['marketSlugs']) - {'missing'}:
                    await self.images.put(json.dumps(dict(requestId=self.command['requestId'],
                        subscriptionType=self.command['subscriptionType'], marketData=market(slug))))

        socket = Fixtures()

        async def connect(_):
            return socket

        stream = DashboardMarketStream(now=lambda: at, allowed=lambda: True, transport=connect,
                                       credentials=lambda: SimpleNamespace(check=lambda _: None))
        trader.stream = stream
        monkeypatch.setattr(trader, 'synchronized', lambda *_a, **_kw: {})

        async def save(observations, *, committed):
            committed.update(observations)
            turns.append(observations)
            return True

        monkeypatch.setattr(trader, 'save', save)

        def factory(venue):
            generation = pools.count(venue)
            pools.append(venue)

            def respond(request):
                slug = request.url.path.split('/')[-2]
                calls.append((generation, slug))
                if generation == 0:
                    raise httpx.PoolTimeout('REST pool stalled', request=request)
                return httpx.Response(200, headers={'Date': format_datetime(at, usegmt=True)},
                                      json={'marketData': market(slug)})

            return httpx.AsyncClient(transport=httpx.MockTransport(respond))

        try:
            await stream.read(subscriptions(trader.bindings, at=at, references=trader.references),
                              at+timedelta(seconds=6))
            async with NativeExperimentDepth(client_factory=factory, now=lambda: at) as native:
                for number in range(3):
                    if number == 2:
                        trader.references.pop('departing')
                    await socket.update()
                    previous = len(calls)
                    plan, desired = trader._book_plan('polymarket_us', stream)
                    await trader.publish_exchange_books(native, stream, plan, desired, at+timedelta(seconds=6))
                    requested = {slug for _, slug in calls[previous:]}
                    assert len(requested) == len(calls[previous:]) <= venues
                    if number < 2:
                        assert len(requested) == venues
                    assert 'missing' in requested and 'live' not in requested
                    assert (('departing' in requested) == (number == 2))
                    assert turns[-2]['live']['receipts'][0]['source'] == PMUS_STREAM
                    if number == 1:
                        assert trader.progress['quote_lanes']['polymarket_us_rest']['state'] == 'recovering'
                    if number == 2:
                        assert {slug for slug, book in turns[-1].items() if not book['reason']} == requested
                    at += timedelta(seconds=32)
            assert pools.count('polymarket_us') == 2 and pools.count('kalshi') == 1
            assert all(generation == 1 for generation, _ in calls[previous:])
            lane = trader.progress['quote_lanes']['polymarket_us_rest']
            interruption = lane['interrupted_through']
            trader.bindings.clear()
            assert trader._book_plan('polymarket_us', stream) == ({}, {})
            assert (lane['state'], lane['next_due_at'], lane['interrupted_through']) == ('quiet', None, interruption)
        finally:
            await stream.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("advance_hour", [False, True])
def test_restart_rechecks_retained_windows_before_scanning_empty_distant_blocks(monkeypatch, advance_hour):
    from app.collection import native_trading as collector

    async def exercise():
        at = AT.replace(minute=2)
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources={"novig"},
                                  config=dict(sports=["NFL", "NCAAF"], families=["spread"]))
        now = at
        trader = collector.NativeTrading(SimpleNamespace(service=service), now=lambda: now)
        calls = []
        # Re-anchoring moves NFL into the purchase window. Its live scan
        # comes first. Hints never supply a binding or a price.
        def hints(*_):
            nonlocal now
            if advance_hour:
                now += timedelta(hours=1)
            return {("NFL", at + timedelta(hours=n)): set() for n in (2, 18)} | {("NCAAF", at + timedelta(hours=12)): set()}

        monkeypatch.setattr(trader, "_restart_hints", hints)
        monkeypatch.setattr(trader, "products", lambda: {})

        async def catalog(native, league, *args, discover_window, **kw):
            assert not trader.bindings and not trader.attempted
            calls.append((league, discover_window[0].hour))
            return {}

        async def empty(*args, **kwargs):
            return {}

        async def advance(_):
            if len(calls) == 6:
                raise asyncio.CancelledError

        monkeypatch.setattr(trader.catalog, "read", catalog)
        monkeypatch.setattr(collector, "pmus", empty)
        monkeypatch.setattr(asyncio, "sleep", advance)
        with pytest.raises(asyncio.CancelledError):
            await trader.discovery(None, SimpleNamespace(requests={}))
        # Resume the distant turn immediately after the priority scan.
        assert calls == ([("NCAAF", 23), ("NFL", 0), ("NCAAF", 10), ("NCAAF", 0), ("NFL", 16), ("NCAAF", 2)]
                         if advance_hour else
                         [("NCAAF", 23), ("NFL", 1), ("NFL", 23), ("NCAAF", 11), ("NFL", 17), ("NCAAF", 1)])
        assert trader.progress["feed_activity"]["kalshi"]["first_discovery_attempt_at"] == at.isoformat()

    asyncio.run(exercise())


def test_unavailable_schedule_cannot_block_normal_restart():
    from psycopg import OperationalError
    from app.collection.native_trading import NativeTrading

    def unavailable():
        raise OperationalError("disposable database unavailable")

    trader = NativeTrading(None, connector=unavailable)
    assert trader._restart_hints(AT, ["kalshi"], ["NFL"], {"spread"}) == {}


@pytest.mark.parametrize("slow_stage", ["read", "write", "failed_write"])
def test_novig_discovery_publishes_during_a_slower_venue_catalog(monkeypatch, slow_stage):
    from app.collection import native_trading as collector

    async def exercise():
        now = [AT]
        committed, kalshi_committed = asyncio.Event(), asyncio.Event()
        kalshi_writing = asyncio.Event()
        kickoff = (AT + timedelta(hours=1)).isoformat()
        expiry = AT + timedelta(seconds=5)
        event = dict(scheduled_start=kickoff)
        offer = dict(venue="novig", event_id="first", market_id="main", _record=dict(event=event),
                     contract=dict(family="moneyline"), valid_until=expiry.isoformat())
        novig_offers = {f"game-{number}": dict(offer, event_id=f"game-{number}") for number in range(19)}
        slower = dict(offer, venue="kalshi")
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set(),
                                  config=dict(sports=["NBA"], families=["moneyline"]))
        trader = collector.NativeTrading(SimpleNamespace(service=service, _near_checkpoint=lambda: False),
                                         now=lambda: now[0])

        async def novig_discover(*args, **kwargs):
            if slow_stage in ("write", "failed_write"):
                await kalshi_writing.wait()
            return novig_offers, []

        async def kalshi_discover(*args, **kwargs):
            if slow_stage == "read":
                await committed.wait()
                now[0] = expiry + timedelta(seconds=1)
            return {"kalshi": slower}

        async def empty_discovery(*args, **kwargs):
            return {}

        async def save(observations):
            if observations == novig_offers:
                assert now[0] < expiry
                committed.set()
            else:
                assert observations == {"kalshi": slower}
                if slow_stage == "write":
                    kalshi_writing.set()
                    await committed.wait()
                    now[0] = expiry + timedelta(seconds=1)
                if slow_stage == "failed_write":
                    kalshi_writing.set()
                    raise RuntimeError("catalog publication failure")
                kalshi_committed.set()
            return True

        monkeypatch.setattr(collector, "novig_discover", novig_discover)
        monkeypatch.setattr(collector, "pmus", empty_discovery)
        monkeypatch.setattr(trader, "_restart_hints", lambda *_: {})
        monkeypatch.setattr(trader.catalog, "read", kalshi_discover)
        monkeypatch.setattr(trader, "products", lambda: {})
        monkeypatch.setattr(trader, "save", save)
        task = asyncio.create_task(trader.discovery(None, SimpleNamespace(requests={})))
        try:
            if slow_stage == "failed_write":
                await asyncio.wait_for(committed.wait(), timeout=2)
                assert trader.progress["feed_activity"]["kalshi"]["discovery_error_stage"] == "publication"
                assert not task.done()
            else:
                await asyncio.wait_for(kalshi_committed.wait(), timeout=2)
            assert trader.bindings == {**novig_offers, "kalshi": slower}
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())


def test_novig_catalog_first_write_covers_games_before_remaining_alternates():
    from app.collection.native_trading import NativeTrading, WRITE_BATCH

    trader = NativeTrading(None, now=lambda: AT)
    expiry = (AT + timedelta(seconds=5)).isoformat()
    books = {}

    def market(event, name, *, alternate=True, fresh=True):
        for side in ("home", "away"):
            books[f"{name}:{side}"] = dict(
                event_id=event, market_id=name, levels=[dict(price="1/2", quantity="20")],
                valid_until=expiry if fresh else AT.isoformat(),
                _record=dict(comparison_source_metadata=dict(alternate=alternate)),
            )

    for index in range(WRITE_BATCH // 2 + 1):
        market("earlier-game", f"alternate-{index}")
    market("earlier-game", "earlier-main", alternate=False)
    market("later-game", "later-expired-main", alternate=False, fresh=False)
    market("later-game", "later-main", alternate=False)
    # The exact reference still takes precedence after confirmation expiry.
    market("later-game", "later-exact", fresh=False)
    trader.references["later-exact:away"] = AT + timedelta(minutes=1)

    original_first_write = list(books)[:WRITE_BATCH]
    assert not any(cid.startswith("later-") for cid in original_first_write)
    ordered = trader._novig_discovery_order(books)
    assert list(ordered)[:4] == ["earlier-main:home", "earlier-main:away",
                                 "later-exact:home", "later-exact:away"]
    assert ordered == books
    for side in ("home", "away"):
        books[f"later-exact:{side}"]["lifecycle_valid_until"] = AT.isoformat()
    assert list(trader._novig_discovery_order(books))[2:4] == [
        "later-expired-main:home", "later-expired-main:away"
    ]


def test_sportsbook_invalidation_reaches_filtered_native_venues():
    from app.dashboard.dashboard_updates import DashboardUpdates

    listeners = DashboardUpdates(None)
    scheduled = []
    loop = SimpleNamespace(call_soon_threadsafe=scheduled.append)
    kalshi, novig, other_sport = (asyncio.Queue(maxsize=1) for _ in range(3))
    listeners.clients = {
        kalshi: (None, dict(sport="NBA", family="spread", venue="kalshi")),
        novig: (None, dict(sport="NBA", family="moneyline", venue="novig")),
        other_sport: (None, dict(sport="NFL")),
    }
    assert listeners.revision() is None
    listeners.connected()
    for queue in listeners.clients:
        queue.get_nowait()
    starting = listeners.revision()
    notice = dict(sport="NBA", family=None, venue=None, revision="1" * 64)
    for payload in (json.dumps(notice), "invalid JSON", json.dumps(dict(notice, revision="2" * 64))):
        listeners.enqueue(loop, payload)
    other = dict(notice, sport="NHL", family="spread", venue="kalshi")
    listeners.enqueue(loop, json.dumps(other))
    assert listeners.revision() == (starting[0], starting[1] + 3)
    assert len(scheduled) == 1
    scheduled.pop()()
    assert not other_sport.qsize()
    for queue in (kalshi, novig):
        event = json.loads(queue.get_nowait().removeprefix(b"data: "))
        assert event["revision"] == "2" * 64
        assert event["commit_observed_at"]
    # A later burst wakes immediately again, replacing only the matching
    # subscriber's unread invalidation.
    listeners.enqueue(loop, json.dumps(notice))
    assert len(scheduled) == 1
    scheduled.pop()()
    listeners.enqueue(loop, json.dumps(dict(notice, family="spread", venue="kalshi", revision="3" * 64)))
    scheduled.pop()()
    assert json.loads(kalshi.get_nowait().removeprefix(b"data: "))["revision"] == "3" * 64
    assert json.loads(novig.get_nowait().removeprefix(b"data: "))["revision"] == "1" * 64
    before_reconnect = listeners.revision()
    listeners.connected()
    listeners.enqueue(loop, json.dumps(notice))
    scheduled.pop()()
    marker = json.loads(kalshi.get_nowait().removeprefix(b"data: "))
    assert marker['ready'] and marker['resumed'] and marker['sport'] == 'NBA'
    assert listeners.revision() == (before_reconnect[0] + 1, before_reconnect[1] + 1)


def test_focused_read_shares_matching_commits_without_serving_a_later_commit_stale_data():
    from aiohttp import web
    from app.dashboard.dashboard_updates import DashboardUpdates
    from app.dashboard.research_api import _FocusedReads

    async def run():
        reads = _FocusedReads()
        notices = DashboardUpdates(None)
        notices.connected()
        entered = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def prepare():
            calls.append(len(calls) + 1)
            entered.set()
            await release.wait()
            return calls[-1]

        scope = (('update_sport', 'NBA'),)
        first_commit = (notices.revision(), scope)
        first = asyncio.create_task(reads.read(first_commit, prepare))
        await entered.wait()
        second = asyncio.create_task(reads.read(first_commit, prepare))
        # The NBA packet may carry pinned NHL rows. A new NHL commit makes
        # the in-flight packet ineligible for requests made after the notice.
        notices.enqueue(asyncio.get_running_loop(), json.dumps(dict(
            sport='NHL', family='spread', venue='kalshi', revision='1' * 64)))
        later_commit = (notices.revision(), scope)
        with pytest.raises(web.HTTPServiceUnavailable, match='busy'):
            await reads.read(later_commit, prepare)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        release.set()
        assert await second == 1
        assert await reads.read(later_commit, prepare) == 2
        await reads.close()

    asyncio.run(run())


def test_split_read_waits_once_without_reusing_a_different_scope_or_revision():
    from aiohttp import web
    from app.dashboard.research_api import _FocusedReads

    async def run():
        reads = _FocusedReads()
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def first():
            calls.append("first")
            entered.set()
            await release.wait()
            return "earlier"

        async def next_split():
            calls.append("next")
            return "current"

        previous = asyncio.create_task(reads.read((1, "a"), first))
        await entered.wait()
        waiting = asyncio.create_task(reads.read((2, "b"), next_split, split=True))
        await asyncio.sleep(0)
        with pytest.raises(web.HTTPServiceUnavailable, match="busy"):
            await reads.read((2, "c"), next_split, split=True)
        assert calls == ["first"]
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        waiting = asyncio.create_task(reads.read((2, "b"), next_split, split=True))
        await asyncio.sleep(0)
        assert not waiting.done() and not previous.done()
        release.set()
        assert await previous == "earlier"
        assert await waiting == "current"
        assert calls == ["first", "next"]
        await reads.close()

    asyncio.run(run())


def test_split_timeout_and_shutdown_do_not_cancel_the_owner_or_start_more_work():
    from aiohttp import web
    from app.dashboard.research_api import _FocusedReads

    async def run():
        reads = _FocusedReads()
        release = asyncio.Event()
        owner = asyncio.create_task(reads.read((1, "a"), release.wait))
        await asyncio.sleep(0)
        with pytest.raises(web.HTTPServiceUnavailable, match="busy") as busy:
            await reads.read((2, "b"), lambda: pytest.fail("second query"), split=True)
        assert busy.value.headers["Retry-After"] == "1"
        waiting = asyncio.create_task(
            reads.read((2, "b"), lambda: pytest.fail("late query"), split=True)
        )
        await asyncio.sleep(0)
        closing = asyncio.create_task(reads.close())
        await asyncio.sleep(0)
        assert not closing.done() and not owner.done()
        release.set()
        assert await owner
        await closing
        with pytest.raises(web.HTTPServiceUnavailable, match="closed"):
            await waiting

    asyncio.run(run())


def test_native_alternate_without_any_sgo_trading_quote_has_its_own_price_and_size():
    calls = []

    def serve(req):
        calls.append(req.url.path)
        if req.url.path == "/v1/events":
            family = next(
                k for k, v in KINDS.items() if v == req.url.params["sportsMarketTypes"]
            )
            return response(
                {
                    "events": [
                        event(
                            market(
                                family,
                                line={"spread": 31.5, "total": 221.5}.get(family),
                            )
                        )
                    ]
                }
            )
        return response(
            dict(
                marketData=dict(
                    marketSlug="observed-native-2",
                    state="OPEN",
                    transactTime="2026-11-27T23:49:59Z",
                    bids=[dict(px=dict(currency="USD", value=".7"), qty="1000")],
                    offers=[dict(px=dict(currency="USD", value=".71"), qty="1000")],
                )
            )
        )

    async def run():
        from app.collection.native_experiment_depth import NativeExperimentDepth

        async with NativeExperimentDepth(
            client=httpx.AsyncClient(transport=httpx.MockTransport(serve)),
            now=lambda: AT,
        ) as client:
            catalog = await dashboard_pmus.read(
                client,
                "NBA",
                {},
                at=AT,
                cutoff=AT + timedelta(seconds=2),
                products=fee_metadata(),
                discover_window=(AT, AT + timedelta(hours=24)),
            )
            selected = {cid: b for cid, b in catalog.items() if b["market_id"] == "2"}
            assert len(selected) == 2
            books = await client.read_native(selected, AT + timedelta(seconds=2))
            return catalog, books

    catalog, books = asyncio.run(run())
    assert len(catalog) == 6
    assert calls.count("/v1/markets/observed-native-2/book") == 1
    book = next(b for b in books.values() if b["native_side"] == "Short")
    row = book["_record"]
    assert expected(row)["signed_line"] == "-63/2"
    assert book["levels"] == [dict(price="3/10", quantity="1000")]
    game = link(row["event"], [])
    noev = native_trading.projection(
        row,
        book,
        game,
        None,
        None,
        "reference_exact_pair_unavailable",
        at=AT,
        stake="25",
    )
    assert noev["row"]["posted"]["value"] == "0.3"
    assert noev["row"]["liquidity"]["available_native_quantity"] == "1000"
    assert noev["row"]["liquidity"]["size_status"] == "full_size"
    assert noev["row"]["calculation"]["status"] == "unavailable"
    assert noev["row"]["liquidity"]["modeled_net_ev"] is None
    valued = native_trading.projection(
        row,
        book,
        game,
        dict(probability=".4", fair_odds="+150"),
        AT + timedelta(seconds=20),
        None,
        at=AT,
        stake="25",
    )
    assert valued["row"]["posted"] == noev["row"]["posted"]
    assert F(valued["row"]["liquidity"]["modeled_net_ev"]) > 0
    assert valued["row"]["liquidity"]["modeled_fee_usd"] != "0"


def native():
    return native_event(
        "novig",
        "venue-game",
        "NBA",
        KICKOFF,
        dict(home="NBA:NYK", away="NBA:MIA"),
        dict(home="New York Knicks", away="Miami Heat"),
        proof={"source": "fixture"},
    )


def anchor(event):
    source = deepcopy(event)
    source.update(id="sgo-game", shared_provider_ids={"novig_event": "venue-game"})
    return dict(event=source, canonical_game_id="saved-canonical-game")


def test_five_minute_difference_needs_both_roles_and_exact_event_link_and_keeps_paper_clock():
    event = native()
    saved = anchor(event)
    saved["event"]["scheduled_start"] = "2026-11-27T23:55:00Z"
    matched = link(event, [saved])
    assert matched["canonical_game_id"] == "saved-canonical-game"
    assert matched["native_start"] == event["scheduled_start"]
    assert matched["sgo_start"] == "2026-11-27T23:55:00Z"
    assert matched["schedule_skew_seconds"] == "300.0"
    assert saved["event"]["scheduled_start"] == "2026-11-27T23:55:00Z"
    saved["event"]["shared_provider_ids"] = {}
    assert link(event, [saved])["status"] == "unresolved"
    saved = anchor(event)
    saved["event"].update(home="NBA:MIA", away="NBA:NYK")
    rejected = link(event, [saved])
    assert rejected["reason"] == "occurrence_identity_conflict"
    assert rejected["evidence"]["candidate_rejections"] == {"sgo-game": "team_role_conflict"}


def test_separate_meetings_and_doubleheaders_cannot_merge_by_team_labels():
    event = native()
    first, second = anchor(event), anchor(event)
    second["event"]["id"] = "other-sgo-event"
    assert link(event, [first, second])["reason"] == "ambiguous_occurrence"
    event["competition"] = "MLB"
    first["event"]["competition"] = "MLB"
    first["event"]["shared_provider_ids"] = {}
    assert link(event, [first])["status"] == "unresolved"


def test_timing_only_link_accepts_fifteen_minutes_and_rejects_ambiguity():
    event = native()
    saved = anchor(event)
    saved["event"].update(scheduled_start=(stamp(KICKOFF) + timedelta(minutes=15)).isoformat(),
                          shared_provider_ids={})
    assert link(event, [saved])["status"] == "unresolved"
    assert link(event, [saved], for_timing=True)["method"] == "unique_nearby_schedule_and_both_roles"
    other = dict(saved, event=dict(saved["event"], id="different-occurrence", scheduled_start=KICKOFF))
    assert link(event, [saved, other], for_timing=True)["reason"] == "ambiguous_occurrence"
    assert link(dict(event, game_number=2), [saved], for_timing=True)["status"] == "unresolved"
    assert link(event, [dict(saved, event=dict(saved["event"],
        scheduled_start=(stamp(KICKOFF) + timedelta(minutes=16)).isoformat()))],
        for_timing=True)["status"] == "unresolved"


def test_exact_clock_does_not_override_a_contradictory_typed_venue_link():
    event = native()
    saved = anchor(event)
    saved["event"]["shared_provider_ids"]["novig_event"] = "other-venue-game"
    rejected = link(event, [saved])
    assert rejected["evidence"]["candidate_rejections"] == {"sgo-game": "typed_event_id_conflict"}


def test_typed_link_preserves_canonical_id_through_reschedule_and_beats_clock_only_match():
    event = native()
    saved, weak = anchor(event), anchor(event)
    saved["event"].update(
        scheduled_start="2026-11-28T00:30:00Z", original_start=event["scheduled_start"]
    )
    weak["event"].update(id="other-sgo-event", shared_provider_ids={})
    match = link(event, [weak, saved])
    assert match["canonical_game_id"] == "saved-canonical-game"
    assert match["sgo_event_id"] == "sgo-game"
    assert match["sgo_start"] == "2026-11-28T00:30:00Z"
    assert match["sgo_prior_start"] == match["native_start"] == event["scheduled_start"]


def test_retained_source_event_preserves_matching_through_reschedule_without_typed_link():
    event = native()
    saved = anchor(event)
    saved["event"]["shared_provider_ids"] = {}
    original = link(event, [saved])
    assert original["status"] == "matched"
    no_anchor = link(event, [], prior=original)
    assert no_anchor["sgo_event_id"] == original["sgo_event_id"]
    assert no_anchor["sgo_start"] == original["sgo_start"]
    assert no_anchor["reason"] == "sgo_occurrence_unavailable"
    assert no_anchor["status"] == "unresolved"
    saved["event"]["scheduled_start"] = "2026-11-28T00:15:00Z"
    after = link(event, [saved], prior=original)
    assert after["status"] == "matched"
    assert after["method"] == "retained_source_event_and_both_roles"
    assert after["canonical_game_id"] == original["canonical_game_id"]
    saved["event"]["id"] = "one-different-sgo-occurrence"
    assert link(event, [saved], prior=original)["status"] == "unresolved"


def test_explicit_doubleheader_number_conflict_vetoes_shared_id():
    event = native()
    event.update(competition="MLB", game_number=2)
    saved = anchor(event)
    saved["event"]["game_number"] = 1
    assert link(event, [saved])["status"] == "unresolved"


def test_kalshi_related_family_ticks_share_occurrence_and_keep_exact_native_identity():
    event = native_event(
        "kalshi",
        "KXNBASPREAD-GAME",
        "NBA",
        KICKOFF,
        dict(home="NBA:NYK", away="NBA:MIA"),
        dict(home="NYK", away="MIA"),
        proof={"source": "milestone"},
        occurrence_id="KXNBAGAME-GAME",
        occurrence_links=("KXNBAGAME-GAME", "KXNBASPREAD-GAME", "KXNBATOTAL-GAME"),
    )
    saved = anchor(event)
    saved["event"]["shared_provider_ids"] = {"kalshi_event": "KXNBAGAME-GAME"}
    assert link(event, [saved])["canonical_game_id"] == "saved-canonical-game"
    assert link(event, [])["canonical_game_id"] == "source:kalshi:KXNBAGAME-GAME"
    offer = record(
        "kalshi",
        event,
        "spread-market",
        "yes",
        "yes",
        "spread",
        "home",
        "-2.5",
        settlement={},
    )
    assert offer["quote"]["source"]["native_event_id"] == "KXNBASPREAD-GAME"


def test_current_d1_aliases_match_both_sgo_roles_and_reject_unreviewed_or_reversed_roles():
    native_roles = dict(home="NCAAB:M:D1:NCAA340", away="NCAAB:M:D1:NCAA83")
    source_roles = {
        role: f"sportsgameodds:NCAAB:sgo-game:{role}" for role in native_roles
    }
    event = native_event(
        "polymarket_us",
        "263982",
        "NCAAB",
        KICKOFF,
        native_roles,
        dict(home="La Salle", away="Bucknell"),
        proof={"fixture": "native-participant-ids"},
    )
    source = dict(
        id="sgo-game",
        competition="NCAAB",
        scheduled_start=event["scheduled_start"],
        **source_roles,
        participants={
            "La Salle": source_roles["home"],
            "Bucknell Bison": source_roles["away"],
        },
    )
    saved = dict(event=source, canonical_game_id="pre-existing-game")
    result = link(event, [saved])
    assert result["canonical_game_id"] == "pre-existing-game"
    assert result["roles"] == native_roles
    aliases = result["evidence"]["college_review"]["sportsgameodds"]
    assert aliases["home"]["method"] == "exact_institutional_alias"
    assert aliases["away"]["method"] == "reviewed_season_alias"
    source["participants"] = {
        "La Salle": source_roles["away"],
        "Bucknell Bison": source_roles["home"],
    }
    assert link(event, [saved])["status"] == "unresolved"
    source["participants"] = {
        "La Salle": source_roles["home"],
        "Bucknell Bisons": source_roles["away"],
    }
    assert link(event, [saved])["status"] == "unresolved"


@pytest.mark.parametrize(
    "label,away,home_label,home,kickoff",
    [
        ("Houston Cougars", "NCAAB:M:D1:NCAA288", "Alabama", "NCAAB:M:D1:ALA", "2026-12-08T23:30:00Z"),
        ("Fairfield Stags", "NCAAB:M:D1:NCAA220", "Providence", "NCAAB:M:D1:NCAA556", "2026-12-09T00:00:00Z"),
    ],
)
def test_december_8_school_aliases_link_only_the_exact_roles(label, away, home_label, home, kickoff):
    event = native_event("polymarket_us", "native", "NCAAB", kickoff, dict(home=home, away=away),
                         dict(home=home_label, away=label), proof={})
    raw_away = "sportsgameodds:NCAAB:source:away"
    source = dict(id="source", competition="NCAAB", scheduled_start=kickoff, home=home, away=raw_away,
                  participants={home_label: home, label: raw_away})
    anchor = dict(event=source, canonical_game_id="source:sportsgameodds:source")
    matched = link(event, [anchor])
    assert matched["sgo_event_id"] == "source"
    assert matched["evidence"]["college_review"]["sportsgameodds"]["away"]["method"] == "reviewed_school_alias"
    assert link(dict(event, home=away, away=home), [anchor])["reason"] == "occurrence_identity_conflict"


@pytest.mark.parametrize("sgo_id", sorted(college_reviews()["events"]))
def test_reviewed_college_aliases_map_each_role_without_rewriting_event_ids(sgo_id):
    review = college_reviews()["events"][sgo_id]
    league = review["league"]
    teams = review["teams"]
    subjects = {role: evidence["novig_subject"] for role, evidence in teams.items()}
    nicknames = {
        role: evidence["novig_outcome"].split()[0] for role, evidence in teams.items()
    }
    event = native_event(
        "novig",
        review["novig_event"],
        league,
        review["official_start"],
        {role: "novig:team:" + value for role, value in subjects.items()},
        nicknames,
        proof={"subjects": subjects},
    )
    original_keys = {role: f"sportsgameodds:{league}:{sgo_id}:{role}" for role in teams}
    source = dict(
        id=sgo_id,
        competition=league,
        scheduled_start=review["official_start"],
        **original_keys,
        participants={p["sgo_name"]: original_keys[role] for role, p in teams.items()},
        shared_provider_ids={"novig_event": review["novig_event"]},
    )
    saved = dict(event=source, canonical_game_id="pre-existing-game")
    result = link(event, [saved])
    assert result["canonical_game_id"] == "pre-existing-game"
    assert result["roles"] == {
        role: evidence["canonical"] for role, evidence in teams.items()
    }
    assert (
        result["evidence"]["college_review"]["novig"]["home"]["novig_market"]
        == review["novig_market"]
    )
    assert {role: source[role] for role in teams} == original_keys
    event["native_role_evidence"]["subjects"] = {
        "home": subjects["away"],
        "away": subjects["home"],
    }
    assert link(event, [saved])["status"] == "unresolved"


@pytest.mark.parametrize(
    "venue,eid",
    [
        ("kalshi", "KXNCAAMBGAME-26NOV29MENIAG"),
        ("polymarket_us", "271974"),
    ],
)
def test_reviewed_maine_alias_links_retained_noon_occurrence_with_original_odds(
    venue, eid
):
    at = native_trading.stamp("2026-11-29T06:02:12Z")
    kickoff = "2026-11-29T17:00:00Z"
    event_id = "roLCyIRDgV2FEV53z73G"
    home, away = (
        f"sportsgameodds:NCAAB:{event_id}:{role}" for role in ("home", "away")
    )
    sgo = dict(
        id=event_id,
        competition="NCAAB",
        scheduled_start=kickoff,
        home=home,
        away=away,
        participants={"Niagara": home, "Maine Black Bears": away},
    )
    native = native_event(
        venue,
        eid,
        "NCAAB",
        kickoff,
        {"home": "NCAAB:M:D1:NCAA482", "away": "NCAAB:M:D1:NCAA380"},
        {"home": "Niagara", "away": "Maine"},
        proof={},
    )
    anchor = dict(event=sgo, canonical_game_id=f"source:sportsgameodds:{event_id}")
    matched = link(native, [anchor])
    assert matched["sgo_event_id"] == event_id
    assert matched["method"] == "unique_exact_schedule_and_both_roles"
    assert matched["sgo_start"] == kickoff and sgo["away"] == away
    proof = matched["evidence"]["college_review"]["sportsgameodds"]["away"]
    assert proof["method"] == "reviewed_school_alias"
    assert any(url.startswith("https://goblackbears.com/") for url in proof["sources"])
    assert (
        link(
            native,
            [
                anchor,
                dict(
                    anchor,
                    event=dict(
                        sgo, id=event_id + "2", home=native["home"], away=native["away"]
                    ),
                ),
            ],
        )["reason"]
        == "ambiguous_occurrence"
    )
    later = dict(sgo, scheduled_start="2026-11-29T17:01:00Z")
    assert link(native, [dict(anchor, event=later)])["reason"] == "occurrence_unmatched"

    observations = []
    for book in ("fanduel", "betmgm"):
        for side, opposite in (("away", "home"), ("home", "away")):
            observations.append(
                dict(
                    id=f"{book}-{side}",
                    revision="original",
                    facts=dict(
                        venue=book,
                        starts_at=kickoff,
                        market="moneyline",
                        period="game",
                        phase="pregame",
                        side=side,
                        line=None,
                        source_at="2026-11-29T03:53:00Z",
                        received_at="2026-11-29T03:53:52Z",
                        odd_id=side,
                        opposing_odd_id=opposite,
                        available=True,
                        price_american="-110",
                    ),
                )
            )
    quoted = record(
        venue,
        native,
        "market",
        "outcome",
        "buy",
        "moneyline",
        "home",
        None,
        settlement={},
        main=True,
    )
    at_receipt = native_trading.stamp("2026-11-29T03:54:00Z")
    assert (
        native_trading.reference(quoted, matched, observations, at=at_receipt)[0][
            "probability"
        ]
        == "0.5"
    )
    retained, until, reason = native_trading.reference(quoted, matched, observations, at=at)
    assert retained["probability"] == "0.5"
    assert until == native_trading.stamp(kickoff) and reason is None
    assert native_trading.reference(quoted, matched, observations, at=at, paper=True) == (
        None,
        None,
        "reference_exact_pair_unavailable",
    )


def test_novig_native_discovery_binds_both_roles_and_enumerates_unrepresented_lines():
    chosen = dict(binding(line="-10.5"), selected_side="away", league="NCAAB")
    raw = novig_market(chosen, dict(price="0.75", qty=2000))
    proof = novig_receipt()
    proof["status"] = 200
    raw["receipt"] = proof
    native = dict(
        eventId=uid(1), league="NCAAB", status="OPEN_PREGAME", startsTs=raw["startsTs"]
    )
    output = novig_bindings(native, {raw["marketId"]: raw}, proof, at=CUTOFF)
    assert len(output) == 2
    selected = next(
        b for b in output.values() if b["contract"]["selected_side"] == "away"
    )
    assert selected["contract"]["signed_line"] == "-21/2"
    assert selected["levels"] == [dict(price="1/4", quantity="2000")]
    assert selected["_record"]["quote"]["source"]["provider"] == "novig"
    assert selected["_record"]["event"]["home"] != selected["_record"]["event"]["away"]
    wrong = deepcopy(raw)
    wrong["outcomes"][0]["subjectId"] = wrong["outcomes"][1]["subjectId"]
    with pytest.raises(ValueError, match="novig_subject_role_conflict"):
        novig_bindings(native, {raw["marketId"]: wrong}, proof, at=CUTOFF)


@pytest.mark.parametrize("description,away,home,title", [
    ("Grand Canyon @ Memphis", "NCAAB:M:D1:NCAA1104", "NCAAB:M:D1:NCAA404", "Grand Canyon at Memphis"),
    ("Miami Ohio @ High Point", "NCAAB:M:D1:MIAOH", "NCAAB:M:D1:NCAA19651", "Miami (OH) at High Point"),
])
def test_novig_schedule_uses_exact_catalog_names_without_rebinding_the_market(description, away, home, title):
    chosen = dict(binding(line="-10.5"), selected_side="away", league="NCAAB")
    raw = novig_market(chosen, dict(price="0.75", qty=2000))
    proof = dict(novig_receipt(), status=200)
    raw["receipt"] = proof
    raw["outcomes"][0]["name"] = "GC -10.5"
    raw["outcomes"][1]["name"] = "MEM +10.5"
    native = dict(eventId=uid(1), league="NCAAB", status="OPEN_PREGAME", startsTs=raw["startsTs"],
                  description=description)
    markets = {raw["marketId"]: raw}
    original = novig_bindings(dict(native, description=None), markets, proof, at=CUTOFF, dashboard=True)
    enriched = novig_bindings(native, markets, proof, at=CUTOFF, dashboard=True)
    assert original.keys() == enriched.keys()
    for cid, book in enriched.items():
        event = book["_record"]["event"]
        assert event["title"] == original[cid]["_record"]["event"]["title"] == "GC at MEM"
        assert book["contract"] == original[cid]["contract"]
        assert event["native_role_evidence"]["schedule_matchup"] == dict(home=home, away=away, title=title)

    # Keep the outcome authority if the two descriptions disagree.
    raw["outcomes"][0]["name"] = "Lamar -10.5"
    disputed = novig_bindings(native, markets, proof, at=CUTOFF, dashboard=True)
    assert all("schedule_matchup" not in book["_record"]["event"]["native_role_evidence"]
               for book in disputed.values())


@pytest.mark.parametrize("catalog_seconds,disposition", [
    (4, "fallback"), (10, "fallback"), (10, "protected"), (10, "withdrawn"),
])
def test_novig_detail_publishes_before_later_reads_and_catalog_backlog(
    monkeypatch, catalog_seconds, disposition
):
    from app.collection.native_trading import WRITE_BATCH, NativeTrading
    from app.collection.novig_experiment_depth import MARKETS_PATH, PublicBookDepth, PublicEventDepth
    from app.comparison.native_evidence import native_book

    async def exercise():
        loop = asyncio.get_running_loop()
        first_written = asyncio.Event()
        now = [CUTOFF]
        protected = [False]
        writes, calls = [], []
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set())
        owner = SimpleNamespace(service=service, _near_checkpoint=lambda: protected[0])
        worker = NativeTrading(owner, now=lambda: now[0])
        monkeypatch.setattr(worker, '_record_novig_attempts', lambda _rows: None)
        catalog_proof = dict(novig_receipt(limit=catalog_seconds), status=200, sha256="1" * 64)
        event_proof = dict(novig_receipt(limit=15), status=200, sha256="2" * 64)
        fixtures = [binding(number, f"-{number}.5") for number in range(10, 26)]
        first, second = fixtures[-2:]
        markets = {
            spec["market_id"]: dict(novig_market(spec, dict(price="0.75", qty=2000)), receipt=catalog_proof)
            for spec in fixtures
        }
        event = dict(eventId=first["event_id"], league="NCAAB", status="OPEN_PREGAME",
                     startsTs=markets[first["market_id"]]["startsTs"])
        worker.bindings = novig_bindings(event, markets, event_proof, at=CUTOFF, dashboard=True)
        plan = {cid: row for cid, row in worker.bindings.items()
                if row["market_id"] in (first["market_id"], second["market_id"])}
        # Expired phase evidence forces the catalog refresh branch in this replay.
        for bound in plan.values():
            bound['phase_valid_until'] = CUTOFF.isoformat()

        async def read_event_metadata(eid, cutoff, *, lifecycle):
            calls.append(("event", eid))
            assert lifecycle and cutoff == CUTOFF + timedelta(seconds=6)
            return event, event_proof, None

        async def read_event(eid, cutoff, *, moneyline):
            calls.append(("catalog", eid))
            assert moneyline and cutoff == CUTOFF + timedelta(seconds=6)
            available = dict(markets)
            if disposition == "withdrawn":
                del available[second["market_id"]]
            return PublicEventDepth(available, (catalog_proof,))

        async def read_market_metadata(eid, mid, cutoff):
            assert disposition == "withdrawn" and eid == first["event_id"]
            calls.append(("market", mid))
            await first_written.wait()
            now[0] = CUTOFF + timedelta(seconds=5, milliseconds=100)
            withdrawal = dict(novig_receipt(now[0]), status=404, sha256="4" * 64,
                              path=f"{MARKETS_PATH}/{mid}")
            return None, withdrawal, "native_market_withdrawn"

        async def read_book(mid, cutoff, *, on_dispatch):
            calls.append(("detail", mid))
            assert cutoff == CUTOFF + timedelta(seconds=6)
            if mid == second["market_id"]:
                # The slower sibling uses the full turn but leaves its
                # catalog fallback intact. The first book has expired then.
                await first_written.wait()
                now[0] = CUTOFF + timedelta(seconds=5, milliseconds=100)
                return PublicBookDepth(None, None, "after_cutoff")
            on_dispatch(now[0])
            now[0] = CUTOFF + timedelta(milliseconds=500)
            protected[0] = disposition == "protected"
            depth_proof = dict(novig_receipt(now[0], limit=5), status=200, sha256="3" * 64,
                               path=f"{MARKETS_PATH}/{mid}/book", sequence=5)
            return PublicBookDepth(dict(marketId=mid, seq=5, orders={
                first["opposite_outcome_id"]: [dict(price="0.75", qty=12000, orderId=uid(999))]
            }), depth_proof)

        def write(rows, *, timing=None, exact_quote=False):
            writes.append((now[0], rows))
            if exact_quote:
                loop.call_soon_threadsafe(first_written.set)
            return dict(state="ready", published=len(rows))

        monkeypatch.setattr(worker, "write", write)
        novig = SimpleNamespace(read_event_metadata=read_event_metadata, read_event=read_event,
                                read_book=read_book, read_market_metadata=read_market_metadata)
        assert await asyncio.wait_for(worker.read_novig(novig, plan, CUTOFF + timedelta(seconds=6)), 2)
        timing = worker.progress["novig_detail_publications"][-1]
        assert calls == [("event", first["event_id"]), ("catalog", first["event_id"]),
                         ("detail", first["market_id"]),
                         ("market" if disposition == "withdrawn" else "detail", second["market_id"])]
        assert len(writes) == (4 if disposition == "withdrawn" else 3)
        assert all(len(rows) <= WRITE_BATCH for _, rows in writes)
        at, priority = writes[0]
        assert len(priority) == 2 and {row["market_id"] for row in priority.values()} == {first["market_id"]}
        exact_book = next(iter(priority.values()))
        proof = native_book(exact_book, at=at, known_at=at)
        assert proof["eligible"] and proof["current_until"] == exact_book["contract"]["starts_at"]
        assert proof["limiting_dependency"] == "kickoff"
        assert native_book(next(iter(priority.values())), at=now[0], known_at=now[0])["eligible"]
        remaining = {cid: book for _, rows in writes[1:] for cid, book in rows.items()}
        assert len(remaining) == len(worker.bindings) - len(priority)
        assert not priority.keys() & remaining.keys()
        second_sides = [row for row in remaining.values() if row["market_id"] == second["market_id"]]
        assert len(second_sides) == 2
        if disposition == "withdrawn":
            assert list(writes[1][1].values()) == second_sides
            assert {row["reason"] for row in second_sides} == {"native_market_withdrawn"}
        else:
            assert {row["reason"] for row in second_sides} == {None}
        assert all(len(row["receipts"]) == 1 for row in remaining.values())
        assert timing["offer_ids"] == sorted(priority)
        assert ('novig', first['event_id'], first['market_id']) in worker.attempted
        assert ('novig', second['event_id'], second['market_id']) not in worker.attempted
        counts = worker.progress['novig_book_turn']
        expected = 'market_withdrawn' if disposition == 'withdrawn' else 'after_cutoff'
        assert counts == dict(planned=2, dispatched=1, not_dispatched=1, ended_before_dispatch={expected: 1})

    asyncio.run(exercise())


@pytest.mark.parametrize('settled', [False, True])
def test_due_novig_reads_independently_of_paid_monitor_turn(monkeypatch, settled):
    from threading import Event

    from app.collection.native_trading import NativeTrading, SGO_MONITOR_ADMISSION_PENDING
    from app.collection.novig_experiment_depth import PublicBookDepth

    async def exercise():
        idle = Event()
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set(),
                                  sink=SimpleNamespace(sgo_monitor_admission_idle=idle))
        worker = NativeTrading(SimpleNamespace(service=service), now=lambda: CUTOFF)
        spec = binding(105)
        proof = dict(novig_receipt(), status=200, sha256='1' * 64)
        market = dict(novig_market(spec), receipt=proof)
        eid, mid = spec['event_id'], spec['market_id']
        event = dict(eventId=eid, league='NCAAB', status='OPEN_PREGAME', startsTs=market['startsTs'])
        worker.bindings = novig_bindings(event, {mid: market}, proof, at=CUTOFF, dashboard=True)
        worker.reference_main_lines = dict.fromkeys(worker.bindings, True)
        plan, _ = worker._book_plan('novig')
        attempts, starts = [], []
        monkeypatch.setattr(worker, '_record_novig_attempts', attempts.extend)

        async def read_book(market_id, _cutoff, *, on_dispatch):
            assert on_dispatch(CUTOFF) is not False
            starts.append(market_id)
            return PublicBookDepth(None, None, 'unavailable')

        if settled:
            asyncio.get_running_loop().call_later(.01, idle.set)
        novig = SimpleNamespace(read_book=read_book)
        batches = [b async for b in worker._novig_batches(novig, plan, CUTOFF+timedelta(milliseconds=50))]
        assert batches == []
        assert starts == [mid]
        assert attempts[-1]['started_at'] == CUTOFF
        assert attempts[-1]['reason'] == 'unavailable'

    asyncio.run(exercise())


def test_novig_three_market_cutoff_retains_unsent_books_for_the_next_turn(monkeypatch):
    from app.collection.native_trading import BOOKS_PER_TURN, NativeTrading, TURN_PAUSE_SECONDS
    from app.collection.novig_experiment_depth import PublicBookDepth, PublicEventDepth

    async def exercise():
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        now = CUTOFF
        worker = NativeTrading(None, now=lambda: now)
        worker.enabled = lambda _venue=None: True
        markets = [binding(number, f'-{number}.5') for number in range(10, 13)]
        proof = dict(novig_receipt(), status=200, sha256='1' * 64)
        raw = {spec['market_id']: dict(novig_market(spec), receipt=proof) for spec in markets}
        eid = markets[0]['event_id']
        event = dict(eventId=eid, league='NCAAB', status='OPEN_PREGAME',
                     startsTs=next(iter(raw.values()))['startsTs'])
        worker.bindings = novig_bindings(event, raw, proof, at=now, dashboard=True)
        first_market, *unsent = raw
        requests, trail = [], []

        def record_attempts(rows):
            trail.append(rows)
            if any(row['started_at'] is not None for row in rows):
                loop.call_soon_threadsafe(started.set)

        async def read_event_metadata(*_, **kwargs):
            assert kwargs['lifecycle']
            return event, proof, None

        async def read_event(*_, **kwargs):
            assert kwargs['moneyline']
            return PublicEventDepth(raw, (proof,))

        async def read_book(mid, cutoff, *, on_dispatch):
            nonlocal now
            assert on_dispatch(now) is not False
            requests.append(mid)
            if mid == first_market:
                # The start must reach the recorder while the request is open.
                await asyncio.wait_for(started.wait(), 1)
                now = cutoff
            return PublicBookDepth(None, None, 'after_cutoff')

        monkeypatch.setattr(worker, '_record_novig_attempts', record_attempts)
        novig = SimpleNamespace(read_event_metadata=read_event_metadata, read_event=read_event,
                                read_book=read_book)
        plan, _ = worker._book_plan('novig')
        assert len({row['market_id'] for row in plan.values()}) == BOOKS_PER_TURN['novig']
        _ = [batch async for batch in worker._novig_batches(novig, plan, CUTOFF + timedelta(seconds=1))]
        assert requests == [first_market]
        assert any(row['market_id'] == first_market and row['started_at'] == CUTOFF
                   for rows in trail[:-1] for row in rows)
        assert {row['market_id']: (row['started_at'], row['reason']) for row in trail[-1]} == {
            first_market: (CUTOFF, 'after_cutoff'), **{mid: (None, 'turn_cutoff') for mid in unsent},
        }

        now = CUTOFF + timedelta(seconds=TURN_PAUSE_SECONDS)
        plan, _ = worker._book_plan('novig')
        assert {row['market_id'] for row in plan.values()} == set(unsent)
        _ = [batch async for batch in worker._novig_batches(novig, plan, now + timedelta(seconds=1))]
        assert requests == [first_market, *unsent]

    asyncio.run(exercise())


@pytest.mark.parametrize("minutes", [5, 10, 15])
def test_novig_rotates_by_due_time_across_study_windows(minutes):
    from app.collection.native_trading import NativeTrading

    worker = NativeTrading(None, now=lambda: AT)
    for i, cid in enumerate("ABCD"):
        start = AT + timedelta(minutes=minutes if cid == "D" else 30)
        worker.bindings[cid] = dict(venue="novig", event_id=cid, market_id=cid,
            _record=dict(event=dict(scheduled_start=start.isoformat()),
                         comparison_source_metadata=dict(alternate=False)))
        worker.references[cid] = AT + timedelta(minutes=3)
        worker.attempted["novig", cid, cid] = AT - timedelta(seconds=15 - i)
    plan, _ = worker._book_plan("novig")
    assert list(plan) == ["A", "B", "C"]


@pytest.mark.parametrize("seconds", [-10, 0, 1, 3, 30])
def test_novig_confirmation_deadline_never_displaces_due_cohorts(seconds):
    from app.collection.native_trading import NativeTrading

    worker = NativeTrading(None, now=lambda: AT)
    for cid, age in (("renew", 2), ("referenced", 45), ("near", 31), ("distant", 35)):
        start = AT + timedelta(hours=4 if cid == "distant" else 1)
        worker.bindings[cid] = dict(venue="novig", event_id=cid, market_id=cid,
            _record=dict(event=dict(scheduled_start=start.isoformat())))
        worker.attempted["novig", cid, cid] = AT - timedelta(seconds=age)
    worker.references = {cid: AT + timedelta(minutes=3) for cid in ("renew", "referenced")}
    worker.priced_expiries["renew"] = AT + timedelta(seconds=seconds)
    plan, _ = worker._book_plan("novig")
    assert list(plan) == ["referenced", "near", "distant"]


def test_cached_novig_dispatch_order_ignores_study_timing_and_full_observer():
    from app.collection.native_trading import NativeTrading
    from app.collection.novig_experiment_depth import PublicBookDepth

    async def exercise():
        worker = NativeTrading(None, now=lambda: AT)
        worker.enabled = lambda _venue: True
        worker.novig_attempts = asyncio.Queue(maxsize=1)
        plan, requests = {}, []
        for cid, minutes in (("A", 30), ("B", 10), ("C", 5)):
            plan[cid] = dict(venue="novig", event_id=cid, market_id=cid,
                _binding=binding(1), receipts=[novig_receipt(AT)], reason=None,
                _record=dict(event=dict(scheduled_start=(AT + timedelta(minutes=minutes)).isoformat()),
                             comparison_source_metadata=dict(alternate=False)),
                identity_valid_until=AT + timedelta(seconds=30), phase_valid_until=AT + timedelta(seconds=30))

        async def read_book(mid, cutoff, *, on_dispatch):
            assert on_dispatch(AT) is not False
            requests.append(mid)
            return PublicBookDepth(None, None, "unavailable")

        client = SimpleNamespace(read_book=read_book)
        _ = [batch async for batch in worker._novig_batches(client, plan, AT + timedelta(seconds=6))]
        assert requests == ["A", "B", "C"]
        assert worker.progress["novig_attempt_batches_dropped"] == 4
        assert all(row["started_at"] is None for row in worker.novig_attempts.get_nowait())

    asyncio.run(exercise())


def test_study_observer_filters_novig_attempts_and_resumes_after_trail_failure(monkeypatch):
    from app.collection.experiment_depth import ExperimentDepth

    async def exercise():
        study = ExperimentDepth(SimpleNamespace())
        batches = asyncio.Queue()
        recorded = []

        def write(rows):
            recorded.append(rows)
            if len(recorded) == 1:
                raise RuntimeError("trail write failed")

        monkeypatch.setattr(study, "_record_novig_attempts", write)
        observer = asyncio.create_task(study._observe_attempts(batches))
        try:
            batch = [dict(starts_at=AT + timedelta(seconds=seconds), selected_at=AT)
                     for seconds in (606, 605, 600, 1, 0)]
            async with asyncio.timeout(2):
                batches.put_nowait(batch)
                while not study.progress.get("novig_t10_trail_error"):
                    await asyncio.sleep(0)
                assert study.progress["novig_t10_trail_error"] == "RuntimeError"
                batches.put_nowait(batch)
                while study.progress.get("novig_t10_trail_error"):
                    await asyncio.sleep(0)
            assert recorded == [batch[1:4], batch[1:4]]
        finally:
            observer.cancel()
            await asyncio.gather(observer, return_exceptions=True)

    asyncio.run(exercise())


@pytest.mark.parametrize("elapsed_seconds", [2, 420])
def test_novig_renews_main_books_during_the_full_pregame_window(monkeypatch, elapsed_seconds):
    from app.collection.native_trading import NativeTrading
    from app.collection.novig_experiment_depth import PublicBookDepth

    async def exercise():
        now = CUTOFF + timedelta(seconds=elapsed_seconds)
        worker = NativeTrading(None, now=lambda: now)
        worker.enabled = lambda _venue=None: True
        spec = binding(99)
        catalog = dict(novig_receipt(now), status=200, sha256='1' * 64)
        raw = dict(novig_market(spec, dict(price='0.75', qty=2000)), receipt=catalog)
        eid, mid = spec['event_id'], spec['market_id']
        event = dict(eventId=eid, league='NCAAB', status='OPEN_PREGAME', startsTs=raw['startsTs'])
        worker.bindings = novig_bindings(event, {mid: raw}, catalog, at=now, dashboard=True)
        expiry = now + timedelta(seconds=3)
        for cid in worker.bindings:
            worker.references[cid] = CUTOFF + timedelta(minutes=10)
            worker.reference_main_lines[cid] = elapsed_seconds > 10
            worker.priced_expiries[cid] = expiry
        worker.attempted['novig', eid, mid] = now - timedelta(seconds=3)
        plan, _ = worker._book_plan('novig')
        assert plan == worker.bindings

        recorded = []
        monkeypatch.setattr(worker, '_record_novig_attempts', recorded.extend)

        async def read_book(market, _cutoff, *, on_dispatch):
            assert market == mid and now < expiry
            on_dispatch(now)
            depth = dict(marketId=mid, seq=2, orders={spec['opposite_outcome_id']: [
                dict(price='0.75', qty=12000, orderId=uid(999))]})
            return PublicBookDepth(depth, dict(novig_receipt(now, limit=5), status=200, sha256='2' * 64))

        novig = SimpleNamespace(read_book=read_book)
        result = [batch async for batch in worker._novig_batches(novig, plan, now + timedelta(seconds=6))]
        assert len(result) == 1 and result[0][0]
        assert recorded[-1]['http_status'] == 200
        assert recorded[-1]['started_at'] == now
        assert recorded[-1]['response_at'] == now.isoformat()
        assert recorded[-1]['valid_until'] == now + timedelta(seconds=5)
        if elapsed_seconds > 10:
            assert result[0][2]['pregame_main'] is True
        assert not worker._book_plan('novig')[0]
        now = CUTOFF + timedelta(minutes=10)
        assert not worker._book_plan('novig')[0]

    asyncio.run(exercise())


@pytest.mark.parametrize("interruption", [None, "stop", "protected"])
def test_novig_ready_pair_commits_while_unrelated_catalog_is_still_writing(
    monkeypatch, interruption
):
    from threading import Event

    from app.collection.native_trading import WRITE_BATCH, NativeTrading

    async def exercise():
        loop = asyncio.get_running_loop()
        catalog_started = asyncio.Event()
        quote_written = asyncio.Event()
        allow_catalog_commit = Event()
        protected = [False]
        writes = []
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set())
        owner = SimpleNamespace(service=service, _near_checkpoint=lambda: protected[0])
        worker = NativeTrading(owner, now=lambda: CUTOFF)
        catalog = {f"catalog-{i}": {"venue": "novig"} for i in range(2 * WRITE_BATCH + 7)}
        exact = {side: {"venue": "novig"} for side in ("left", "right")}

        def write(rows, *, timing=None, exact_quote=False):
            first_catalog = not writes
            writes.append(list(rows))
            if first_catalog:
                loop.call_soon_threadsafe(catalog_started.set)
                assert allow_catalog_commit.wait(2)
            if exact_quote:
                assert not allow_catalog_commit.is_set()
                loop.call_soon_threadsafe(quote_written.set)
            return dict(state="ready", published=len(rows))

        async def prepared(*_):
            yield False, catalog, None
            await catalog_started.wait()
            service.globally_stopped = interruption == "stop"
            protected[0] = interruption == "protected"
            try:
                yield True, exact, {"offer_ids": sorted(exact), "pregame_main": False}
                if interruption != "stop":
                    await asyncio.wait_for(quote_written.wait(), 1)
            finally:
                allow_catalog_commit.set()

        monkeypatch.setattr(worker, "write", write)
        monkeypatch.setattr(worker, "_novig_batches", prepared)
        assert await asyncio.wait_for(worker.read_novig(None, exact, CUTOFF), 3)
        assert writes[0] == list(catalog)[:WRITE_BATCH]
        if interruption == "stop":
            assert len(writes) == 1
            assert worker.progress["novig_detail_publications"][-1]["accepted"] is False
        else:
            assert writes[1] == list(exact)
            assert [cid for chunk in writes[2:] for cid in chunk] == list(catalog)[WRITE_BATCH:]
            assert [len(chunk) for chunk in writes] == [WRITE_BATCH, 2, WRITE_BATCH, 7]

    asyncio.run(exercise())


def test_exact_dashboard_reference_pair_survives_source_age_until_kickoff():
    event = native()
    row = record(
        "novig", event, "m", "o", "buy", "spread", "home", "-3.5", settlement={}
    )
    game = dict(status="matched", sgo_event_id="sgo-game")
    observations = []
    for book in ("fanduel", "draftkings"):
        for side, line in (("home", "-3.5"), ("away", "3.5")):
            observations.append(
                dict(
                    id=book + side,
                    revision="one",
                    facts=dict(
                        venue=book,
                        phase="pregame",
                        market="spread",
                        period="game",
                        side=side,
                        line=line,
                        available=True,
                        source_at=AT.isoformat(),
                        received_at=AT.isoformat(),
                        price_american="-110",
                        odd_id=side,
                        opposing_odd_id="away" if side == "home" else "home",
                    ),
                )
            )
    ref, expires, reason = native_trading.reference(row, game, observations, at=AT)
    assert reason is None and F(ref["probability"]) == F(1, 2)
    assert expires == native_trading.stamp(KICKOFF)
    later = AT + timedelta(hours=1)
    row["event"]["scheduled_start"] = later.isoformat()
    _, expires, reason = native_trading.reference(row, game, observations, at=AT)
    assert reason is None
    assert expires == later
    assert native_trading.reference(row, game, observations, at=expires)[0] is None
    # A different line is not an exact reference, even when price is identical.
    row["selection"]["signed_line"] = "-4.5"
    assert native_trading.reference(row, game, observations, at=AT)[0] is None
    row["selection"]["signed_line"] = "-3.5"
    checked_late = AT + timedelta(minutes=16)
    assert native_trading.reference(row, game, observations, at=checked_late)[0] == ref
    assert native_trading.reference(row, game, observations, at=checked_late, paper=True)[0] is None


def test_book_proof_keeps_original_clocks_through_quiet_time_and_ends_at_kickoff():
    from email.utils import format_datetime

    from app.comparison.native_evidence import native_book

    received = AT + timedelta(seconds=3)
    limit = AT + timedelta(seconds=8)
    admitted = AT + timedelta(seconds=4)
    receipt = dict(
        venue="kalshi", event_id="game", market_id="market", outcome_id="yes",
        contract=dict(family="moneyline", phase="pregame", period="full_game",
                      selected_side="home", signed_line=None, starts_at=KICKOFF),
        levels=[dict(price=".48", quantity="100")],
        valid_until=limit.isoformat(), identity_valid_until=limit.isoformat(),
        received_at=received.isoformat(), receipts=[dict(
            status=200, received_at=received.isoformat(),
            headers={"date": format_datetime(AT, usegmt=True), "age": "1"},
        )],
    )
    pending = native_book(receipt, at=received, known_at=admitted)
    assert pending["reason"] == "evidence_not_yet_known"
    live = native_book(receipt, at=admitted, known_at=admitted)
    assert live["eligible"]
    assert live["provider_source_at"] is None
    assert live["confirmed_at"] == AT.isoformat()
    assert live["confirmation_basis"] == "http_origin"
    assert live["received_at"] == received.isoformat()
    assert live["admitted_at"] == admitted.isoformat()
    assert live["scope"]["outcome_id"] == "yes"
    assert live["http_origin_at"] == AT.isoformat()
    assert live["limiting_dependency"] == "kickoff"
    assert native_trading.stamp(live["current_until"]) == native_trading.stamp(KICKOFF)
    assert native_book(receipt, at=limit, known_at=admitted) == live
    expired = native_book(receipt, at=KICKOFF, known_at=admitted)
    assert not expired["eligible"] and expired["reason"] == "native_market_halted"
    assert expired["state_revision"] == live["state_revision"]
    assert expired["witness_sha256"] == live["witness_sha256"]


def test_earlier_price_age_wins_over_future_kickoff():
    from app.comparison.source_clock import assess

    expires = AT + timedelta(seconds=8)
    quote = dict(times=dict(source_at=AT.isoformat(), received_at=AT.isoformat()))
    live = assess(quote, expires - timedelta(microseconds=1), maximum_age=8,
                  pregame_until=KICKOFF)
    assert live["reasons"] == []
    assert live["current_until"] == expires.isoformat()
    assert live["limiting_dependency"] == "price_age"
    assert assess(quote, expires, maximum_age=8, pregame_until=KICKOFF)["reasons"] == ["source_expired"]


def test_native_price_disagreement_retains_both_prices_and_observation_skew():
    event = native()
    row = record(
        "novig", event, "m", "o", "buy", "spread", "home", "-3.5", settlement={}
    )
    book = dict(
        venue="novig",
        source_at="2026-11-27T23:49:59Z",
        received_at=AT.isoformat(),
        levels=[dict(price=".3", quantity="100")],
    )
    observation = dict(
        id="sgo-quote",
        revision="one",
        facts=dict(
            venue="novig",
            market="spread",
            period="game",
            side="home",
            line="-3.5",
            price_american="+150",
            source_at="2026-11-27T23:48:00Z",
            received_at=AT.isoformat(),
        ),
    )
    (compared,) = native_trading.audit(row, book, [observation])
    assert F(compared["price_difference"]) == F("-0.1")
    assert F(compared["time_skew_seconds"]) == 119
    assert compared["comparison"] == "time_skew"
    assert book["levels"][0]["price"] == ".3"
    observation["facts"]["source_at"] = "2026-11-27T23:49:59Z"
    assert (
        native_trading.audit(row, book, [observation])[0]["comparison"]
        == "comparable_window"
    )
    observation["facts"]["line"] = "-4.5"
    assert native_trading.audit(row, book, [observation]) == []
    # A typed same-instrument link contradicting the selected line is an
    # identity issue even when the observation clocks agree exactly.
    outcome = "4767e8ef-998f-4f9c-9a78-5103f13998be"
    book["outcome_id"] = outcome
    observation["facts"]["bookmaker_market_link"] = {
        "host": "novig.com", "path": f"/events/{outcome}/sportsgameodds",
    }
    (conflict,) = native_trading.audit(row, book, [observation])
    assert conflict["comparison"] == "identity_conflict"
    assert conflict["price_difference"] is None
    assert conflict["sgo_source_at"] == conflict["native_source_at"]


def test_overlapping_book_consumers_share_one_receipt_without_redating_it():
    from app.collection.native_experiment_depth import NativeExperimentDepth
    from tests.test_native_experiment_depth import binding

    calls = []

    async def run():
        entered = asyncio.Event()
        release = asyncio.Event()

        async def serve(req):
            calls.append(req.url.path)
            entered.set()
            await release.wait()
            return response(
                {
                    "orderbook_fp": {
                        "yes_dollars": [[".4", "200"]],
                        "no_dollars": [[".7", "100"]],
                    }
                }
            )

        async with NativeExperimentDepth(
            client=httpx.AsyncClient(transport=httpx.MockTransport(serve)),
            now=lambda: AT,
        ) as client:
            first = asyncio.create_task(
                client.read_native(
                    {"yes": binding("kalshi", "same", "yes", "no")},
                    AT + timedelta(seconds=1),
                )
            )
            await entered.wait()
            second = asyncio.create_task(
                client.read_native(
                    {"no": binding("kalshi", "same", "no", "yes")},
                    AT + timedelta(seconds=1),
                )
            )
            await asyncio.sleep(0)
            release.set()
            return await asyncio.gather(first, second)

    first, second = asyncio.run(run())
    assert len(calls) == 1
    assert first["yes"]["receipts"] == second["no"]["receipts"]


def test_fee_setting_changes_valuation_without_mutating_native_terms_or_book_expiry():
    from tests.test_liquidity_execution import admitted

    event = native()
    row = record(
        "novig", event, "m", "o", "buy", "spread", "home", "-3.5", settlement={}
    )
    book = admitted((".25", 50000), league="NBA", line="-3.5", coefficient=".03")
    book["contract"] = dict(book["contract"], **expected(row))
    source = deepcopy(book)
    game = link(event, [])
    included = native_trading.projection(
        row,
        book,
        game,
        dict(probability=".4"),
        AT + timedelta(seconds=3),
        None,
        at=AT,
        fee_mode={"enabled": True},
    )
    excluded = native_trading.projection(
        row,
        book,
        game,
        dict(probability=".4"),
        AT + timedelta(seconds=3),
        None,
        at=AT,
        fee_mode={"enabled": False},
    )
    assert F(included["row"]["liquidity"]["modeled_fee_usd"]) > 0
    assert excluded["row"]["liquidity"]["modeled_fee_usd"] == "0"
    assert book == source


@pytest.mark.parametrize(('participants', 'fee_gap'), [
    (None, 'kalshi_fee_review_unavailable'),
    (('NBA:NYK', 'NBA:MIA'), 'kalshi_fee_catalog_unavailable'),
    (('sportsgameodds:NBA:id:home', 'NBA:MIA'), 'kalshi_fee_catalog_unavailable'),
    (('NBA:BKN', 'NBA:MIA'), None),
])
def test_kalshi_enumerates_exact_native_outcomes_without_sgo_offer_candidates(participants, fee_gap):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app.collection.dashboard_kalshi import Catalog, TYPES
    from app.storage.store import stamp

    ticker = "KXNBAGAME-26NOV27MIANYK"
    markets = [
        dict(
            ticker=ticker + "-" + side,
            event_ticker=ticker,
            status="active",
            market_type="binary",
            notional_value_dollars="1.0000",
            price_ranges=[dict(start="0", end="1", step="0.01")],
            strike_type="structured",
            custom_strike={"basketball_team": side},
            yes_sub_title=label,
            rules_primary="If "
            + label
            + " wins the game, then the market resolves to Yes.",
        )
        for side, label in (("home-id", "New York Knicks"), ("away-id", "Miami Heat"))
    ]
    milestone = dict(
        id="official-milestone",
        category="Sports",
        type=TYPES["NBA"],
        start_date=KICKOFF,
        related_event_tickers=[ticker],
        details=dict(
            home_team_id="home-id",
            away_team_id="away-id",
            main_game_event_ticker=ticker,
            league="NBA",
            status="scheduled",
        ),
    )
    proof = dict(received_at=AT.isoformat(), sha256="native-catalog-proof")
    catalog = Catalog()

    async def get(_, path, params, cutoff, *, valid_through=None):
        assert valid_through == (AT + timedelta(seconds=8) if participants else None)
        if path == "/milestones":
            assert params["minimum_start_date"] == stamp(KICKOFF).isoformat()
            return dict(cursor="", milestones=[milestone]), proof, None
        if path == "/events":
            events = [dict(event_ticker=ticker, series_ticker="KXNBAGAME", markets=markets)]
            return dict(cursor="", events=events), proof, None
        return None, None, "fee_history_unavailable"

    catalog.get = AsyncMock(side_effect=get)
    kickoff = stamp(KICKOFF)
    gaps = {}
    cutoff_options = dict(valid_through=AT + timedelta(seconds=8), participants=participants) if participants else {}
    output = asyncio.run(
        catalog.read(
            SimpleNamespace(now=lambda: AT),
            "NBA",
            {"sgo-event": []},
            cutoff=AT + timedelta(seconds=2),
            discover_window=(kickoff, kickoff),
            products={},
            discovery_gaps=gaps,
            **cutoff_options,
        )
    )
    if fee_gap is None:
        assert not output
        assert gaps == {'kalshi': 'kalshi_catalog_occurrence_unobserved'}
        assert [call.args[1] for call in catalog.get.await_args_list] == ['/milestones', '/events']
        return
    assert not gaps
    # Unrestricted discovery exposes the other direction on both tickers.
    # Prior paper-cutoff discovery remains a YES-only selection.
    assert len(output) == (2 if participants else 4)
    if not participants:
        assert {(b["market_id"], b["native_side"], b["contract"]["selected_side"])
                for b in output.values()} == {
            (ticker + "-home-id", "yes", "home"), (ticker + "-home-id", "no", "away"),
            (ticker + "-away-id", "yes", "away"), (ticker + "-away-id", "no", "home"),
        }
    records = [binding["_record"] for binding in output.values()]
    assert {r["selection"]["participant"] for r in records} == {"NBA:NYK", "NBA:MIA"}
    assert {r["quote"]["source"]["provider"] for r in records} == {"kalshi"}
    assert len({r["quote"]["source"]["native_market_id"] for r in records}) == 2
    assert all(
        binding["reason"] is None and binding["fee"]["reason"] == fee_gap
        for binding in output.values()
    )


def test_kalshi_refreshes_cached_metadata_that_expires_before_decision():
    from unittest.mock import AsyncMock
    from app.collection.dashboard_kalshi import Catalog

    catalog = Catalog()
    prior = ({'milestones': []}, {'received_at': (AT - timedelta(seconds=55)).isoformat()}, None)
    fresh = ({'milestones': []}, {'received_at': AT.isoformat()}, None)
    client = SimpleNamespace(now=lambda: AT, _read=AsyncMock(return_value=fresh))
    catalog.cache[('/milestones', ())] = prior
    prep = AT + timedelta(seconds=2)
    target = AT + timedelta(seconds=8)

    async def read():
        assert await catalog.get(client, '/milestones', {}, prep) == prior
        assert await catalog.get(client, '/milestones', {}, prep, valid_through=target) == fresh
        assert await catalog.get(client, '/milestones', {}, prep, valid_through=target) == fresh

    asyncio.run(read())
    client._read.assert_awaited_once()


@pytest.mark.parametrize(('payload', 'failure', 'reason'), [
    ({'milestones': [], 'cursor': ''}, None, 'kalshi_catalog_occurrence_unobserved'),
    ({'unexpected': []}, None, 'kalshi_catalog_invalid'),
    (None, 'throttled', 'kalshi_catalog_throttled'),
    (None, 'cutoff_passed', 'kalshi_catalog_cutoff_passed'),
])
def test_kalshi_official_discovery_distinguishes_empty_catalog_from_fetch_failure(payload, failure, reason):
    from unittest.mock import AsyncMock
    from app.collection.dashboard_kalshi import Catalog
    from app.storage.store import stamp

    catalog = Catalog()
    catalog.get = AsyncMock(return_value=(payload, None, failure))
    kickoff = stamp(KICKOFF)
    gaps = {}
    assert not asyncio.run(catalog.read(SimpleNamespace(now=lambda: AT), 'NBA', {},
        cutoff=AT + timedelta(seconds=2), products={}, discover_window=(kickoff, kickoff), discovery_gaps=gaps))
    assert gaps == {'kalshi': reason}


def test_novig_catalog_cutoff_rotates_new_inventory_and_keeps_withdrawals(monkeypatch):
    from app.collection.native_trading import NativeTrading, WRITE_BATCH

    async def exercise():
        now = CUTOFF
        worker = NativeTrading(SimpleNamespace(), now=lambda: now)
        written = []
        rows = {i: dict(event_id="game", version=1) for i in range(WRITE_BATCH * 3)}

        async def prepared(*_):
            yield False, rows, None
            await asyncio.sleep(0)
            yield True, {"withdrawal": {}}, None
            yield True, {"book": {}}, {"pregame_main": False}

        async def save(chunk, **kwargs):
            nonlocal now
            written.append(dict(chunk))
            now = CUTOFF + timedelta(seconds=1)
            return True

        monkeypatch.setattr(worker, "save", save)
        monkeypatch.setattr(worker, "_novig_batches", prepared)
        for version in (1, 2):
            now = CUTOFF - timedelta(seconds=1)
            rows = {k: dict(v, version=version) for k, v in rows.items()}
            written.clear()
            assert await worker.read_novig(None, rows, CUTOFF)
            start = (version - 1) * WRITE_BATCH
            assert written[0] == {k: rows[k] for k in range(start, start + WRITE_BATCH)}
            assert sorted(list(chunk) for chunk in written[1:]) == [["book"], ["withdrawal"]]
            deferred = worker.progress['novig_catalog_deferred']
            assert (deferred['reason'], deferred['sides']) == ('turn_cutoff', WRITE_BATCH * 2)

    asyncio.run(exercise())


def test_renewal_does_not_join_busy_catalog_queue(monkeypatch):
    from app.collection.native_trading import NativeTrading

    async def exercise():
        worker = NativeTrading(SimpleNamespace(), now=lambda: CUTOFF)

        async def prepared(*_):
            yield False, {"optional": {"event_id": "game"}}, None

        monkeypatch.setattr(worker, "_novig_batches", prepared)
        async with worker._publication_slot(due=False):
            assert await asyncio.wait_for(worker.read_novig(
                None, {"game": {}}, CUTOFF + timedelta(seconds=5)), 1)
            assert worker.progress['novig_catalog_deferred']['reason'] == 'publication_slot_busy'
            assert not worker.pending_publications

    asyncio.run(exercise())


@pytest.mark.parametrize("venue", ["kalshi", "polymarket_us"])
@pytest.mark.parametrize("label,team_id,canonical,role,other", [
    ("Idaho Vandals", "IDAHO_NCAAB", "NCAAB:M:D1:NCAA295", "away", "NCAAB:M:D1:NCAA28"),
    ("Dayton Flyers", "DAYTON_NCAAB", "NCAAB:M:D1:NCAA175", "home", "NCAAB:M:D1:NCAA655"),
])
def test_sgo_college_recovery_requires_reviewed_team_role_id_and_game(venue, label, team_id, canonical, role, other):
    kickoff = "2026-12-24T01:00:00Z"
    opposite = "home" if role == "away" else "away"
    ordered = {role: canonical, opposite: other}
    native = native_event(venue, "native", "NCAAB", kickoff, ordered, {role: label, opposite: "Other"}, proof={})
    raw = f"sportsgameodds:NCAAB:source:{role}"
    evidence = dict(label=label, typed_id=team_id)
    source = dict(id="source", competition="NCAAB", scheduled_start=kickoff,
                  participants={label: raw, "Other": other}, participant_evidence={role: evidence},
                  **{role: raw, opposite: other})
    anchor = dict(event=source, canonical_game_id="source:sportsgameodds:source")
    match = link(native, [anchor])
    assert match["sgo_event_id"] == "source" and match["roles"] == ordered
    assert source[role] == raw
    assert link(dict(native, home=native["away"], away=native["home"]), [anchor])["reason"] == "occurrence_identity_conflict"
    assert link(dict(native, scheduled_start="2026-12-24T02:00:00Z"), [anchor])["status"] == "unresolved"
    from app.collection.native_trading_identity import team_evidence

    for wrong in (None, "NOT_THIS_TEAM", "MONTANA_NCAAB", "COLORADO_STATE_NCAAB"):
        result = team_evidence(label, wrong, "NCAAB", "sportsgameodds", kickoff)
        assert result["canonical"] is None and result["status"] == "conflicting"
        evidence["typed_id"] = wrong
        assert link(native, [anchor])["status"] == "unresolved"
    assert team_evidence("Montana", team_id, "NCAAB", "sportsgameodds", kickoff)["status"] == "conflicting"


@pytest.mark.parametrize("venue", ["kalshi", "polymarket_us"])
def test_exchange_main_total_requires_two_complete_exact_pairs_with_a_fresh_conservative_choice(venue):
    event = dict(native(), provider=venue)
    quoted = record(venue, event, "m", "o", "buy", "total", "over", "227.5", settlement={}, main=True)
    game = dict(status="matched", sgo_event_id="game")
    rows = []

    def add(book, side, line, odds):
        rows.append(dict(id=f"{book}-{side}-{line}", revision="one", facts=dict(
            venue=book, phase="pregame", market="total", period="game", side=side, line=line,
            available=True, source_at=AT.isoformat(), received_at=AT.isoformat(), alternate=True,
            price_american=odds, odd_id=side, opposing_odd_id="under" if side == "over" else "over")))

    add("fanduel", "over", "227.5", "-110")
    add("fanduel", "under", "227.5", "-110")
    add("caesars", "over", "227.5", "+120")
    add("caesars", "under", "228.5", "-110")
    assert native_trading.reference(quoted, game, rows, at=AT)[2] == "reference_two_trusted_books_required"
    add("caesars", "under", "227.5", "-110")
    ref, _, reason = native_trading.reference(quoted, game, rows, at=AT)
    assert reason is None and ref["book"] == "caesars" and ref["trusted_book_count"] == 2
    assert all(price["line"] == "227.5" for price in ref["required_input_prices"])
    assert F(ref["probability"]) == F(5, 11) / (F(5, 11) + F(11, 21))
    rows[2]["facts"]["price_american"] = "-130"
    assert native_trading.reference(quoted, game, rows, at=AT)[0]["book"] == "fanduel"


def test_busy_exchange_rechecks_same_receipt_exclusively_and_respects_stop():
    from app.collection.native_trading import NativeTrading
    from app.storage.native_trading import SERIAL_REQUIRED

    async def replay(stop):
        worker = NativeTrading(None, now=lambda: AT)
        calls = []
        worker.enabled = lambda *_: not stop or not calls

        def write(batch, *, exchange=None, timing=None):
            calls.append((exchange, batch['side']['received_at']))
            return dict(state='deferred', reason=SERIAL_REQUIRED) if exchange else dict(state='ready', published=1)

        worker.write = write
        book = dict(venue='kalshi', scheduled_start=(AT+timedelta(minutes=25)).isoformat(),
                    received_at=AT.isoformat(), valid_until=(AT+timedelta(seconds=30)).isoformat())
        assert await worker.save({'side': book}) == (not stop)
        assert calls == [('kalshi', AT.isoformat())] + ([] if stop else [(None, AT.isoformat())])
        assert not worker.publication_active and not worker.active_exchanges

    asyncio.run(replay(False))
    asyncio.run(replay(True))


@pytest.mark.parametrize("lanes", [1, 2])
def test_exchange_reads_overlap_only_one_previous_write_and_keep_venue_order(monkeypatch, lanes):
    from app.collection.native_trading import NativeTrading

    async def exercise():
        monkeypatch.setenv("PREDICT_EXCHANGE_WRITERS", str(lanes))
        monkeypatch.setattr("app.collection.native_trading.TURN_PAUSE_SECONDS", 0)
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set())
        trader = NativeTrading(SimpleNamespace(service=service), now=lambda: AT)
        attempts, writes = [], []
        first, second, release, finished = (asyncio.Event() for _ in range(4))
        trader._book_plan = lambda *args: ({"side": {}}, {})

        async def read(*args, **kwargs):
            if len(attempts) == 2:
                await asyncio.Future()
            attempts.append(len(attempts) + 1)
            if len(attempts) == 2:
                second.set()
            return {"side": dict(venue="kalshi", sequence=attempts[-1])}

        async def publish(books):
            writes.append(books["side"]["sequence"])
            if len(writes) == 1:
                first.set()
                await release.wait()
            else:
                finished.set()
            return True

        trader.read_exchanges, trader.save = read, publish
        task = asyncio.create_task(trader.books(None, None, "kalshi"))
        try:
            await asyncio.wait_for(first.wait(), 2)
            if lanes == 2:
                await asyncio.wait_for(second.wait(), 2)
                queue = trader.progress["feed_activity"]["kalshi"]["publication_queue"]
                assert queue["waiting_sides"] == 1 and queue["waiting_bytes"] > 0
                assert queue["active_sides"] == 1 and queue["waiting_since"] == AT.isoformat()
            else:
                assert attempts == [1]
            assert writes == [1]
            release.set()
            await asyncio.wait_for(finished.wait(), 2)
            assert writes == [1, 2]
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled()

    asyncio.run(exercise())


def test_partial_stream_save_only_acknowledges_the_committed_side():
    from app.collection.native_trading import NativeTrading

    async def exercise():
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set())
        trader = NativeTrading(SimpleNamespace(service=service), now=lambda: AT)
        selected = {key: dict(venue="polymarket_us", market_id=key) for key in ("saved", "missing")}
        acknowledged = {}

        async def read(*args, **kwargs):
            return selected

        trader.read_exchanges = read
        trader.write = lambda batch, **kw: dict(state="deferred", reason="native_snapshot_capacity", published=1,
            side_outcomes={"saved": dict(disposition="accepted", reason=None, revision="snapshot"),
                           "missing": dict(disposition="deferred", reason="native_snapshot_capacity")})
        stream = SimpleNamespace(acknowledge=acknowledged.update)
        await trader.publish_exchange_books(None, stream, {}, {}, AT + timedelta(seconds=6))
        assert acknowledged == {"saved": selected["saved"]}
        assert trader.progress["feed_activity"]["polymarket_us"]["publication_outcomes"] == {"accepted": 1, "deferred": 1}

    asyncio.run(exercise())


def test_price_withdrawal_and_renewal_do_not_modify_other_views_of_the_same_snapshot():
    from app.storage.native_trading_projection import dashboard_row, projection_view

    saved = dict(id="offer", market_id="line", venue="kalshi", revision="new", pull_id="pull",
                 times=dict(received_at=AT.isoformat()), display=dict(posted_odds="+100", net_ev="5%"),
                 posted=dict(value="50", native_price_probability="1/2"),
                 calculation=dict(net_ev_ratio="1/20"), liquidity=dict(modeled_fills=[dict(price="1/2")]))
    head = dict(show_witnesses=True, has_http_book=True, snapshot_book_reason=None, legacy_reference=None,
                dashboard_last_known=dict(saved_reference=dict(revision="previous", valid_until="original")),
                available_dashboard_witnesses=["previous"], reference_current=True, reference_changed=False,
                ranked_until=AT + timedelta(minutes=5), lifecycle_until=None, valuation_gap=None,
                reference_valid_until=AT + timedelta(minutes=4))
    before = deepcopy((saved, head))
    removed = dashboard_row(projection_view(saved), dict(head, fresh=False, active=False,
                                                         book_reason="native_market_withdrawn"))
    renewed = dashboard_row(projection_view(saved), dict(head, fresh=True, active=True, book_reason=None))
    assert removed["posted"]["value"] is None and removed["display"]["net_ev"] is None
    assert renewed["posted"]["value"] == "50" and renewed["display"]["net_ev"] == "5%"
    assert renewed["saved_reference"]["evidence_available"] and renewed["saved_reference"]["valid_until"] is None
    assert (saved, head) == before
