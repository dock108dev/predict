import asyncio
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from fractions import Fraction
import json
import time
from types import SimpleNamespace
from unittest import skipUnless

import httpx
import pytest

from offline.paper import reports
from app.collection.native_experiment_depth import (
    NativeExperimentDepth, PMUS_CHECKPOINT_REQUEST_INTERVAL, PMUS_CURRENT_HASH, PMUS_TERMS,
    _pmus_fee, native_bindings, synchronized_native, ordinary_book_turn,
)
from app.collection.native_trading import BOOKS_PER_TURN, READ_SECONDS, NativeTrading
from app.collection.native_trading_pmus_stream import DashboardMarketStream
from app.storage.current_rows import event_id as current_event_id
from app.storage.store import stamp
from tests.latest_board_fixture import SOCKET
from tests.test_paper_experiments_sql import ResearchWorkspaceFixture
from tests.test_paper_experiments import frozen_priced


AT = stamp('2026-11-27T15:26:00Z')


def binding(venue, market, selected, opposite):
    return dict(venue=venue, event_id='event', market_id=market, outcome_id=selected,
                opposite_outcome_id=opposite, native_side=selected, route=market, reason=None,
                levels=[], complete=False, receipts=[])


def test_kalshi_deduplicates_side_reads_and_complements_opposite_bids():
    calls = []

    def serve(request):
        calls.append(request.url.path)
        return httpx.Response(200, headers={'Date': format_datetime(AT)}, json={'orderbook_fp': {
            'yes_dollars': [['0.41', '1.23'], ['0.55', '100']],
            'no_dollars': [['0.24', '16'], ['0.40', '3.12']],
        }})

    async def read():
        async with NativeExperimentDepth(client=httpx.AsyncClient(transport=httpx.MockTransport(serve)), now=lambda: AT) as venue:
            return await venue.read_native({'one': binding('kalshi', 'market', 'yes', 'no'),
                                            'two': binding('kalshi', 'market', 'no', 'yes')}, AT + timedelta(seconds=1))

    books = asyncio.run(read())
    assert len(calls) == 1
    assert books['one']['complete'] and books['two']['complete']
    assert books['one']['levels'][0] == dict(price='3/5', quantity='3.12')
    assert books['two']['levels'][0] == dict(price='9/20', quantity='100')
    assert books['one']['receipts'] == books['two']['receipts']


def test_kalshi_empty_book_first_confirms_exact_open_market():
    routes = []

    def serve(request):
        routes.append(request.url.path)
        value = {'orderbook_fp': {'yes_dollars': [], 'no_dollars': []}} if request.url.path.endswith('/orderbook') else {
            'market': {'ticker': 'other', 'event_ticker': 'event', 'status': 'active'}}
        return httpx.Response(200, headers={'Date': format_datetime(AT)}, json=value)

    async def read():
        async with NativeExperimentDepth(client=httpx.AsyncClient(transport=httpx.MockTransport(serve)), now=lambda: AT) as venue:
            return await venue.read_native({'one': binding('kalshi', 'market', 'yes', 'no')}, AT + timedelta(seconds=1))

    books = asyncio.run(read())
    assert len(routes) == 2 and books['one']['reason'] == 'native_market_open_unverified'


def test_public_kalshi_batch_does_not_treat_a_missing_ticker_as_empty():
    calls = []

    def serve(request):
        calls.append(request.url.params.get_list('tickers'))
        body = {'orderbooks': [{'ticker': 'one', 'orderbook_fp': {
            'yes_dollars': [['0.47', '250']], 'no_dollars': [['0.50', '300']],
        }}]}
        return httpx.Response(200, headers={'Date': format_datetime(AT)}, json=body)

    async def read():
        async with NativeExperimentDepth(client=httpx.AsyncClient(transport=httpx.MockTransport(serve)), now=lambda: AT) as venue:
            return await venue.read_native({'one': binding('kalshi', 'one', 'yes', 'no'),
                                            'two': binding('kalshi', 'two', 'yes', 'no')},
                                           AT + timedelta(seconds=1), batch=True)

    books = asyncio.run(read())
    assert calls == [['one', 'two']]
    assert books['one']['levels'] == [dict(price='1/2', quantity='300')]
    assert books['two']['reason'] == 'native_book_unobserved'


@pytest.mark.parametrize('batch_first', [True, False])
def test_overlapping_kalshi_requests_share_the_intersecting_ticker(batch_first):
    async def run():
        started = asyncio.Event()
        second_started = asyncio.Event()
        release = asyncio.Event()
        requests = []
        depth = {'yes_dollars': [['0.47', '250']], 'no_dollars': [['0.50', '300']]}

        async def serve(request):
            tickers = request.url.params.get_list('tickers')
            if tickers:
                body = {'orderbooks': [dict(ticker=ticker, orderbook_fp=depth) for ticker in tickers]}
            else:
                tickers = [request.url.path.split('/')[-2]]
                body = {'orderbook_fp': depth}
            requests.append(tickers)
            if 'shared' in tickers:
                started.set()
                await release.wait()
            else:
                second_started.set()
            return httpx.Response(200, headers={'Date': format_datetime(AT)}, json=body)

        async with NativeExperimentDepth(client=httpx.AsyncClient(transport=httpx.MockTransport(serve)), now=lambda: AT) as venue:
            first = {'yes': binding('kalshi', 'shared', 'yes', 'no')}
            if batch_first:
                first['other'] = binding('kalshi', 'first-only', 'yes', 'no')
            dashboard = asyncio.create_task(venue.read_native(first, AT+timedelta(seconds=3), batch=batch_first))
            await started.wait()
            protected = asyncio.create_task(venue.read_native({
                'no': binding('kalshi', 'shared', 'no', 'yes'),
                'other': binding('kalshi', 'second-only', 'yes', 'no'),
            }, AT+timedelta(seconds=2), batch=True))
            await second_started.wait()
            release.set()
            older, newer = await asyncio.gather(dashboard, protected)
            assert requests == [['shared', 'first-only'] if batch_first else ['shared'], ['second-only']]
            assert older['yes']['receipts'] == newer['no']['receipts']
            assert newer['other']['receipts'] != newer['no']['receipts']
            assert older['yes']['levels'] == [dict(price='1/2', quantity='300')]
            assert newer['no']['levels'] == [dict(price='53/100', quantity='250')]

    asyncio.run(run())


def test_timed_out_turn_releases_transport_and_skips_its_queued_pull():
    async def run():
        started = asyncio.Event()
        released = asyncio.Event()
        requests = []

        async def serve(request):
            name = request.url.path.rsplit('/', 1)[-1]
            requests.append(name)
            if name == 'slow':
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    released.set()
            return httpx.Response(200, json={})

        async with NativeExperimentDepth(client=httpx.AsyncClient(transport=httpx.MockTransport(serve)),
                                         concurrency=1, timeout=0.25) as client:
            cutoff = datetime.now(timezone.utc) + timedelta(milliseconds=80)
            slow = asyncio.create_task(client._read('kalshi', 'https://fixture/slow', cutoff))
            await started.wait()
            queued = asyncio.create_task(client._read('kalshi', 'https://fixture/queued', cutoff))
            assert [result[2] for result in await asyncio.gather(slow, queued)] == ['cutoff_passed'] * 2
            await asyncio.wait_for(released.wait(), timeout=1)
            fresh = await client._read('kalshi', 'https://fixture/fresh', client.now() + timedelta(seconds=1))
            assert fresh[2] is None
            assert requests == ['slow', 'fresh']

    asyncio.run(run())


def test_caller_cutoff_leaves_native_http_pool_cleanup_intact():
    async def run():
        cleanup_started = asyncio.Event()
        finish_cleanup = asyncio.Event()
        first_socket_closed = asyncio.Event()
        requests = []

        async def serve(reader, writer):
            try:
                request = await reader.readuntil(b'\r\n\r\n')
                route = request.split(b' ', 2)[1]
                requests.append(route)
                if route == b'/slow':
                    writer.write(b'HTTP/1.1 200 OK\r\nContent-Length: 64\r\n\r\n{')
                    await writer.drain()
                    writer.write_eof()
                    await reader.read()
                    first_socket_closed.set()
                else:
                    writer.write(b'HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 2\r\n\r\n{}')
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        class TracedTransport(httpx.AsyncHTTPTransport):
            poisoned = False

            async def handle_async_request(self, request):
                async def trace(name, _):
                    if name == 'http11.response_closed.started':
                        # Hold httpcore at the point where it still owns the connection.
                        cleanup_started.set()
                        await finish_cleanup.wait()

                if request.url.path == '/slow':
                    request.extensions['trace'] = trace
                elif self.poisoned:
                    raise httpx.PoolTimeout('fixture quarantined pool')
                return await super().handle_async_request(request)

        async with await asyncio.start_server(serve, '127.0.0.1', 0) as server:
            origin = f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}'
            transport = TracedTransport(limits=httpx.Limits(max_connections=1))
            async with NativeExperimentDepth(client=httpx.AsyncClient(transport=transport), timeout=0.6) as client:
                try:
                    result = await client._read('kalshi', origin + '/slow', client.now() + timedelta(seconds=0.25))
                finally:
                    finish_cleanup.set()
                assert result == (None, None, 'cutoff_passed')
                assert cleanup_started.is_set()
                body, receipt, reason = await client._read(
                    'kalshi', origin + '/fresh', client.now() + timedelta(seconds=1))
                assert (body, reason) == ({}, None)
                assert receipt['status'] == 200
                await asyncio.wait_for(first_socket_closed.wait(), timeout=1)
                assert requests == [b'/slow', b'/fresh']

            pools = []

            def factory(venue):
                transport = TracedTransport(limits=httpx.Limits(max_connections=1))
                transport.poisoned = venue == 'kalshi' and not pools
                pool = httpx.AsyncClient(transport=transport)
                pools.append(pool)
                return pool

            service = SimpleNamespace(config={}, dispatch=True, globally_stopped=False, paused_sources=set())
            owner = SimpleNamespace(service=service, _near_checkpoint=lambda: False)
            async with NativeExperimentDepth(client_factory=factory) as client:
                trader = NativeTrading(owner, now=client.now)
                lane = trader.progress['quote_lanes']['kalshi_rest']
                pmus = client.clients['polymarket_us']
                for turn in range(2):
                    attempts = {}
                    with ordinary_book_turn(attempts):
                        result = await client._read('kalshi', origin + '/fresh', client.now() + timedelta(seconds=1))
                    assert result[2] == 'native_book_unavailable'
                    trader._rest_turn_finished(client, 'kalshi', attempts)
                    assert len(pools) == 2 + turn
                assert lane['state'] == 'recovering' and lane['recovery_count'] == 1
                assert lane['interrupted_through'] == lane['recovery_started_at']
                assert client.clients['polymarket_us'] is pmus
                assert client.requests['kalshi'] == 2
                body, receipt, reason = await client._read(
                    'kalshi', origin + '/fresh', client.now() + timedelta(seconds=1))
                assert (body, receipt['status'], reason) == ({}, 200, None)
                assert len(pools) == 3 and client.requests['kalshi'] == 3

    asyncio.run(run())


def test_shorter_turn_leaves_a_shared_request_for_its_other_reader():
    async def run():
        started, release = asyncio.Event(), asyncio.Event()
        requests = []

        async def serve(request):
            requests.append(request.url.path)
            started.set()
            await release.wait()
            return httpx.Response(200, json={})

        async with NativeExperimentDepth(client=httpx.AsyncClient(transport=httpx.MockTransport(serve))) as client:
            url = 'https://fixture/shared'
            short = asyncio.create_task(client._read('kalshi', url, client.now() + timedelta(milliseconds=80)))
            await started.wait()
            long = asyncio.create_task(client._read('kalshi', url, client.now() + timedelta(seconds=1)))
            assert (await short)[2] == 'cutoff_passed'
            release.set()
            assert (await long)[2] is None
            assert requests == ['/shared']

    asyncio.run(run())


def test_replacing_polymarket_pool_keeps_the_later_cutoff_on_the_exact_owned_read():
    async def run():
        started, release = asyncio.Event(), asyncio.Event()
        calls, clients = [], []

        def factory(venue):
            generation = sum(source == venue for source, _ in clients)

            async def serve(request):
                calls.append((generation, request.url.path))
                if request.url.path == '/shared':
                    started.set()
                    await release.wait()
                return httpx.Response(200, json={})

            client = httpx.AsyncClient(transport=httpx.MockTransport(serve))
            clients.append((venue, client))
            return client

        venue = 'polymarket_us'
        async with NativeExperimentDepth(client_factory=factory, concurrency=1) as native:
            shared = 'https://fixture/shared'
            short = asyncio.create_task(native._read(venue, shared, native.now() + timedelta(milliseconds=50)))
            await started.wait()
            assert (await short)[2] == 'cutoff_passed'
            assert native.replace_transport(venue)
            assert not native.replace_transport(venue)
            later = asyncio.create_task(native._read(venue, shared, native.now() + timedelta(seconds=1)))
            alternate = await native._read(venue, 'https://fixture/alternate', native.now() + timedelta(seconds=1))
            assert alternate[1]['status'] == 200
            assert not clients[1][1].is_closed
            release.set()
            earlier = await later
            assert stamp(earlier[1]['requested_at']) < stamp(alternate[1]['requested_at'])
            assert earlier[1]['status'] == 200
            await native.retired[venue]
            assert clients[1][1].is_closed and not clients[0][1].is_closed
            assert calls == [(0, '/shared'), (1, '/alternate')]

    asyncio.run(run())


@pytest.mark.parametrize('checkpoint_reader', ['live', 'expired', 'cancelled', 'absent'])
@pytest.mark.parametrize('funded', [True, False])
def test_queued_ordinary_read_uses_its_own_budget_and_shares_exact_receipts(checkpoint_reader, funded):
    async def run():
        now = AT
        busy, release = asyncio.Event(), asyncio.Event()
        requests = []

        async def serve(request):
            requests.append(request.url.path)
            if request.url.path == '/busy':
                busy.set()
                await release.wait()
            return httpx.Response(200, json={})

        async with NativeExperimentDepth(client=httpx.AsyncClient(transport=httpx.MockTransport(serve)),
                                         now=lambda: now, concurrency=1) as native:
            occupied = asyncio.create_task(native._read('kalshi', 'https://fixture/busy', now + timedelta(seconds=5)))
            await busy.wait()
            url = 'https://fixture/shared'
            attempts = {}

            async def ordinary_read():
                with ordinary_book_turn(attempts):
                    return await native.dashboard_call(native._read('kalshi', url, now + timedelta(seconds=5)),
                        {'requests_per_source': int(funded), 'source_bytes': 1024 * 1024})

            ordinary = asyncio.create_task(ordinary_read())
            await asyncio.sleep(0)
            assert attempts
            checkpoint = None
            if checkpoint_reader != 'absent':
                deadline = now + timedelta(seconds=1 if checkpoint_reader == 'expired' else 6)
                checkpoint = asyncio.create_task(native._read('kalshi', url, deadline))
                await asyncio.sleep(0)
            if checkpoint_reader == 'expired':
                # Keep the coroutine alive past its exact cutoff, before its
                # event-loop timeout triggers, to exercise physical admission.
                now += timedelta(seconds=2)
            elif checkpoint_reader == 'cancelled':
                checkpoint.cancel()
            release.set()
            assert (await occupied)[1]['status'] == 200
            ordinary_result = await ordinary
            attempt, = attempts.values()
            if funded:
                assert ordinary_result[1]['status'] == 200
                assert attempt['ordinary_dispatch'] is True
            else:
                assert ordinary_result == (None, None, 'native_dashboard_source_budget')
                assert 'sequence' not in attempt
            if checkpoint_reader == 'live':
                result = await checkpoint
                assert result[1]['status'] == 200
                if funded:
                    assert ordinary_result == result
            elif checkpoint is not None:
                await asyncio.gather(checkpoint, return_exceptions=True)
            sent = funded or checkpoint_reader == 'live'
            assert requests == (['/busy', '/shared'] if sent else ['/busy'])

    asyncio.run(run())


def test_polymarket_short_sizes_come_from_long_bids_and_clock_is_source_bound():
    def serve(request):
        data = dict(marketSlug='slug', state='MARKET_STATE_OPEN', transactTime=AT.isoformat(),
            bids=[dict(px=dict(value='0.77', currency='USD'), qty='12.01')],
            offers=[dict(px=dict(value='0.79', currency='USD'), qty='119.02')])
        return httpx.Response(200, headers={'Date': format_datetime(AT), 'Age': '1'}, json={'marketData': data})

    selected = binding('polymarket_us', 'slug', 'Short', 'Long')
    cutoff = AT + timedelta(seconds=2)
    async def read():
        async with NativeExperimentDepth(client=httpx.AsyncClient(transport=httpx.MockTransport(serve)), now=lambda: AT) as venue:
            result = (await venue.read_native({'one': selected}, cutoff))['one']
            stale = (await venue.read_native({'one': selected}, cutoff + timedelta(seconds=30)))['one']
            return result, stale

    result, stale = asyncio.run(read())
    assert not result['complete'] and result['reason'] is None
    assert Fraction(result['levels'][0]['price']) == Fraction('.23')
    assert Fraction(result['levels'][0]['quantity']) == Fraction('12.01')
    assert result['source_at'] == AT.isoformat()
    assert stale['reason'] == 'stale'


def test_polymarket_checkpoint_rest_limit_counts_markets_and_honors_dispatch_cutoff():
    calls = []

    def serve(request):
        slug = request.url.path.split('/')[-2]
        calls.append(slug)
        return httpx.Response(200, headers={'Date': format_datetime(AT)}, json={'marketData': dict(
            marketSlug=slug, state='MARKET_STATE_OPEN', transactTime=AT.isoformat(),
            bids=[dict(px=dict(value='0.50', currency='USD'), qty='100')],
            offers=[dict(px=dict(value='0.51', currency='USD'), qty='100')])})

    async def read():
        async with NativeExperimentDepth(client=httpx.AsyncClient(transport=httpx.MockTransport(serve)),
                                         now=lambda: AT) as venue:
            return await venue.read_native({
                'main-long': binding('polymarket_us', 'main', 'Long', 'Short'),
                'other-long': binding('polymarket_us', 'other', 'Long', 'Short'),
                'deferred': binding('polymarket_us', 'alternate', 'Long', 'Short'),
                'main-short': binding('polymarket_us', 'main', 'Short', 'Long'),
            }, AT+timedelta(milliseconds=100), market_limits={'polymarket_us': 2}, pace_polymarket=True)

    books = asyncio.run(read())
    assert calls == ['main']
    assert books['main-long']['levels'] == [dict(price='51/100', quantity='100')]
    assert books['main-short']['levels'] == [dict(price='1/2', quantity='100')]
    assert books['main-long']['receipts'] == books['main-short']['receipts']
    assert books['other-long']['reason'] == 'cutoff_passed'
    assert books['deferred']['reason'] == 'native_book_capacity'


@pytest.mark.parametrize('boundary', ['ordinary', 'delayed', 'retry_after', 'source_paused'])
def test_polymarket_ordinary_fallback_spaces_physical_requests(boundary):
    async def run():
        calls, scheduled = [], []

        class ColdTransport(httpx.MockTransport):
            async def handle_async_request(self, request):
                if boundary == 'delayed' and not calls:
                    # Synchronous startup cost on the way into the mock network.
                    time.sleep(.025)
                return await super().handle_async_request(request)

        async def prepare(request):
            if boundary == 'delayed' and not calls:
                # Client preparation can also yield while other readers queue.
                await asyncio.sleep(.025)

        active = peak_active = 0
        paused = False
        venue = 'polymarket_us'
        loop = asyncio.get_running_loop()

        async def serve(request):
            nonlocal active, peak_active, paused
            slug = request.url.path.split('/')[-2]
            dispatched = loop.time()
            too_soon = bool(calls) and dispatched - calls[-1][1] < PMUS_CHECKPOINT_REQUEST_INTERVAL * .9
            calls.append((slug, dispatched))
            now = datetime.now(timezone.utc)
            headers = {'Date': format_datetime(now, usegmt=True)}
            if too_soon or boundary == 'retry_after':
                return httpx.Response(429, headers=headers | {'Retry-After': '9'})
            if boundary in ('ordinary', 'delayed'):
                active += 1
                peak_active = max(peak_active, active)
                await asyncio.sleep(PMUS_CHECKPOINT_REQUEST_INTERVAL * 1.25)
                active -= 1
            elif not paused:
                # The owner pauses the source during the first physical request.
                await asyncio.sleep(PMUS_CHECKPOINT_REQUEST_INTERVAL / 5)
                paused = True
            return httpx.Response(200, headers=headers, json={'marketData': dict(
                marketSlug=slug, state='MARKET_STATE_OPEN', transactTime=now.isoformat(),
                bids=[dict(px=dict(value='0.50', currency='USD'), qty='100')],
                offers=[dict(px=dict(value='0.51', currency='USD'), qty='100')])})

        http = httpx.AsyncClient(transport=ColdTransport(serve), event_hooks={'request': [prepare]})
        async with NativeExperimentDepth(client=http, allowed=lambda _venue: not paused) as native:
            record = native.pmus.sent

            def capture(*args):
                record(*args)
                scheduled.append(native.pmus.last)

            native.pmus.sent = capture
            trader = NativeTrading(None, now=native.now)
            markets = {f'slug-{i}': binding(venue, f'slug-{i}', 'Long', 'Short')
                       for i in range(BOOKS_PER_TURN[venue])}
            start = native.now()
            cutoff = start + timedelta(seconds=READ_SECONDS)
            books = await trader._read_ordinary_rest(native, markets, cutoff)
            lane = trader.progress['quote_lanes']['polymarket_us_rest']
            if boundary in ('ordinary', 'delayed'):
                assert len(calls) == len(scheduled) == len(markets) == 6
                assert PMUS_CHECKPOINT_REQUEST_INTERVAL == .5
                assert min(b-a for a, b in zip(scheduled, scheduled[1:])) >= .495
                gaps = [later[1] - first[1] for first, later in zip(calls, calls[1:])]
                assert min(gaps) >= PMUS_CHECKPOINT_REQUEST_INTERVAL * .99
                assert 1 < peak_active <= native.concurrency
                assert all(book['reason'] is None and stamp(book['received_at']) < cutoff
                           for book in books.values())
            elif boundary == 'retry_after':
                assert len(calls) == 1
                assert all(book['reason'] == 'throttled' for book in books.values())
                assert lane['reason'] == 'provider_retry_after'
                assert stamp(lane['next_due_at']) >= start + timedelta(seconds=9)
                assert lane['missed_turns'] == 0
            else:
                assert len(calls) == 1
                assert sorted(book['reason'] or 'published' for book in books.values()) == (
                    ['published'] + ['source_paused'] * 5)
                # After resume, both readers use the same paced transport.
                paused = False
                checkpoint = binding(venue, 'checkpoint', 'Long', 'Short')
                exact = await native.read_native({'checkpoint': checkpoint}, cutoff, pace_polymarket=True)
                assert len(calls) == 2 and calls[-1][0] == 'checkpoint'
                assert exact['checkpoint']['reason'] is None

    asyncio.run(run())


@pytest.mark.parametrize('boundary', ['pause', 'deadline', 'cancel'])
def test_polymarket_preparation_cannot_spend_an_expired_turn(monkeypatch, boundary):
    from app.collection import availability_worker

    async def run():
        venue = 'polymarket_us'
        calls = []
        paused = False
        at = AT

        async def controls(*args, **kwargs):
            return None

        async def prepare(request):
            nonlocal paused, at
            if request.url.path == '/first':
                if boundary == 'pause':
                    paused = True
                elif boundary == 'deadline':
                    at += timedelta(seconds=5)
                else:
                    raise asyncio.CancelledError

        def serve(request):
            calls.append(request.url.path)
            return httpx.Response(200, json={})

        monkeypatch.setattr(availability_worker, 'owned_thread', controls)
        http = httpx.AsyncClient(transport=httpx.MockTransport(serve), event_hooks={'request': [prepare]})
        async with NativeExperimentDepth(client=http, now=lambda: at, allowed=lambda _: not paused) as native:
            native.ordinary_budget = dict(request_limit=100, byte_limit=128*1024**2, usage={})
            job = dict(venue=venue, committed_at=at, deadline=at+timedelta(seconds=5))
            reader = availability_worker.DirectReads(native, None, job)
            if boundary == 'cancel':
                with pytest.raises(asyncio.CancelledError):
                    await reader.get('https://fixture/first')
            else:
                reason = 'source_paused' if boundary == 'pause' else 'cutoff_passed'
                with pytest.raises(availability_worker.Refused, match=reason):
                    await reader.get('https://fixture/first')
            assert not reader.requests and not calls and not native.ordinary_budget['usage']
            assert not native.pmus.starts and native.requests[venue] == 0
            paused = False
            async with asyncio.timeout(1):
                _, proof, reason = await native._read(venue, 'https://fixture/events', at+timedelta(seconds=2))
            assert proof['status'] == 200 and not reason and calls == ['/events']
            assert len(native.pmus.starts) == 1

    asyncio.run(run())


def test_polymarket_failed_preparation_has_no_dispatch_receipt():
    async def run():
        async def prepare(request):
            if request.url.path == '/cold':
                raise httpx.ReadTimeout('fixture setup failed')

        http = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={})),
                                 event_hooks={'request': [prepare]})
        async with NativeExperimentDepth(client=http) as native:
            venue = 'polymarket_us'
            cutoff = native.now() + timedelta(seconds=2)
            assert await native._read(venue, 'https://fixture/cold', cutoff) == (
                None, None, 'native_book_unavailable')
            assert not native.pmus.starts and native.requests[venue] == 0
            _, receipt, reason = await native._read(venue, 'https://fixture/events', cutoff)
            assert receipt['status'] == 200 and not reason
            assert len(native.pmus.starts) == native.requests[venue] == 1

    asyncio.run(run())


def test_polymarket_catalog_fallback_and_verification_share_the_dispatch_clock(monkeypatch):
    """A synthetic burst cap exercises competition, not a claim about account limits."""
    from app.collection import availability_worker, dashboard_pmus

    async def run():
        venue = 'polymarket_us'
        calls = []
        first = asyncio.Event()
        gaps = {}
        loop = asyncio.get_running_loop()

        async def serve(request):
            at = loop.time()
            calls.append((at, request.url))
            first.set()
            if len(calls) >= 4 and at - calls[-4][0] < 1:
                return httpx.Response(429, headers={'Retry-After': '10'})
            await asyncio.sleep(.05)
            headers = {'Date': format_datetime(native.now(), usegmt=True)}
            if request.url.path.endswith('/events'):
                return httpx.Response(200, headers=headers, json={'events': []})
            return httpx.Response(200, headers=headers, json={'marketData': dict(
                marketSlug=request.url.path.split('/')[-2], state='MARKET_STATE_OPEN',
                transactTime=native.now().isoformat(), bids=[], offers=[])})

        async def check_controls(fn, db, job, *, dispatch):
            assert fn is availability_worker.jobs.allowed and dispatch
            await asyncio.sleep(.05)

        monkeypatch.setattr(availability_worker, 'owned_thread', check_controls)
        http = httpx.AsyncClient(transport=httpx.MockTransport(serve))
        async with NativeExperimentDepth(client=http) as native:
            start = native.now()
            end = start + timedelta(seconds=READ_SECONDS)
            trader = NativeTrading(None, now=native.now)
            markets = {k: binding(venue, k, 'Long', 'Short') for k in ('one', 'two')}

            async def ordinary():
                _, books = await asyncio.gather(
                    dashboard_pmus.read(native, 'NBA', {}, at=start, cutoff=end, products={},
                                        discover_window=(start, end), discovery_gaps=gaps),
                    trader._read_ordinary_rest(native, markets, end))
                return books

            async def study():
                await first.wait()
                job = dict(venue=venue, committed_at=native.now(), deadline=end)
                reader = availability_worker.DirectReads(native, None, job)
                for path in ('markets/one/book', 'events'):
                    await reader.get('https://gateway.polymarket.us/v1/' + path + '?observation=after')
                assert native.now() <= job['committed_at'] + timedelta(seconds=5)
                assert len(reader.requests) == 2

            config = dict(requests_per_source=100, source_bytes=128*1024**2)
            books, _ = await asyncio.gather(native.dashboard_call(ordinary(), config), study())
            assert not gaps and not native.blocked_until
            assert all(not book['reason'] for book in books.values())
            assert len(calls) == native.requests[venue] == 7
            assert len({url.params['sportsMarketTypes'] for _, url in calls
                        if 'sportsMarketTypes' in url.params}) == 3
            assert native.ordinary_budget['usage'][venue]['requests'] == 7
            assert native.ordinary_budget['usage'][venue]['reserved'] == 0

    asyncio.run(run())


def test_polymarket_queued_catalog_rechecks_source_and_cutoff_before_dispatch():
    async def run():
        calls = []
        paused = False
        expired = asyncio.Event()

        async def serve(request):
            nonlocal paused
            calls.append(request.url.path)
            await expired.wait()
            paused = True
            return httpx.Response(200, json={'events': []})

        http = httpx.AsyncClient(transport=httpx.MockTransport(serve))
        async with NativeExperimentDepth(client=http, allowed=lambda _venue: not paused) as native:
            venue = 'polymarket_us'
            end = native.now() + timedelta(seconds=2)
            url = 'https://gateway.polymarket.us/v1/events'

            async def expiring():
                try:
                    return await native._read(venue, url, native.now()+timedelta(milliseconds=30),
                                              params={'offset': 40})
                finally:
                    expired.set()

            results = await asyncio.gather(
                native._read(venue, url, end, params={'offset': 0}),
                native._read(venue, url, end, params={'offset': 20}), expiring())
            assert calls == ['/v1/events']
            assert results[0][2] is None
            assert results[1][2] == 'source_paused'
            assert results[2][2] == 'cutoff_passed'

    asyncio.run(run())


def test_polymarket_recovery_avoids_another_book_pause_and_keeps_listings_open():
    """A synthetic rolling cap. A sixth start would block every listing for ten seconds."""
    async def run():
        venue = 'polymarket_us'
        root = 'https://gateway.polymarket.us/v1/'
        calls = []

        def serve(request):
            if request.url.path.endswith('/book'):
                calls.append(asyncio.get_running_loop().time())
                if len(calls) >= 6 and calls[-1] - calls[-6] < 10:
                    return httpx.Response(429, headers={'Retry-After': '10'})
            return httpx.Response(200, json={})

        http = httpx.AsyncClient(transport=httpx.MockTransport(serve))
        async with NativeExperimentDepth(client=http) as native:
            # The mandatory wait has just ended. Ordinary and unpaced checkpoint
            # readers must both contribute to the same physical book count.
            at = native.now()
            previous = at - timedelta(seconds=10)
            native._note_throttle(venue, '10', previous, sent=previous, endpoint='book',
                                  consumer='dashboard', receipt_id='previous')
            cutoff = at + timedelta(seconds=READ_SECONDS)
            results = await asyncio.gather(*(
                native._read(venue, root + f'markets/{i}/book', cutoff, paced=i < 5)
                for i in range(6)))
            assert len(calls) == 5
            assert [reason for _, _, reason in results] == [None] * 5 + ['capacity_unavailable']
            assert native.pmus.counts['checkpoint_book_sent'] == 5
            assert native.pmus.cooldown['receipt_id'] == 'previous'
            assert (await native._read(venue, root + 'events', cutoff))[2] is None

    asyncio.run(run())


def test_polymarket_restart_preserves_the_longer_of_overlapping_refusals(tmp_path):
    async def run():
        venue = 'polymarket_us'
        path = tmp_path / 'cooldown.json'
        url = 'https://gateway.polymarket.us/v1/events'
        calls = []
        second = asyncio.Event()
        at = AT
        until = AT + timedelta(seconds=10)

        async def serve(request):
            calls.append(request.url.params['offset'])
            if len(calls) == 1:
                # A slow refusal without a wait instruction arrives last.
                await second.wait()
                return httpx.Response(429)
            if len(calls) == 2:
                second.set()
                return httpx.Response(429, headers={'Retry-After': format_datetime(until, usegmt=True)})
            return httpx.Response(200, json={'events': []})

        def reader():
            http = httpx.AsyncClient(transport=httpx.MockTransport(serve))
            return NativeExperimentDepth(client=http, now=lambda: at, cooldown_path=path)

        async def fetch(native, offset):
            return await native._read(venue, url, at+timedelta(seconds=3),
                                      params={'offset': offset, 'private': 'never-persist'})

        async with reader() as first:
            a, b = await asyncio.gather(fetch(first, 0), fetch(first, 20))
            assert a[2] == b[2] == 'throttled'
            cause = first.pmus.cooldown
            assert cause['receipt_id'] == b[1]['receipt_id']
            assert cause['level'] == 1
            assert stamp(cause['until']) == until
            assert 'never-persist' not in path.read_text()
        at = until - timedelta(seconds=1)
        async with reader() as restarted:
            assert restarted.pmus.cooldown == cause
            assert await fetch(restarted, 40) == (None, None, 'throttled')
            assert calls == ['0', '20']
            at = until
            assert (await fetch(restarted, 40))[2] is None
            assert restarted.pmus.counts['min_gap_ms'] == 510
            assert calls == ['0', '20', '40']

    asyncio.run(run())


@pytest.mark.parametrize('endpoint', ['book', 'events'])
def test_polymarket_success_does_not_restart_a_burst_after_recurring_refusals(tmp_path, endpoint):
    from app.collection.pmus_dispatch import Dispatch

    path = tmp_path / 'cooldown.json'
    queue = Dispatch(path)

    def refuse(sent, wait):
        return queue.refused(wait, sent, sent=sent, endpoint=endpoint,
                             consumer='dashboard', receipt_id='test')

    first = refuse(AT, '10')
    queue.accepted(first)
    second = refuse(first + timedelta(seconds=4), '10')
    assert queue.cooldown['backoff_seconds'] == 1
    assert queue.cooldown['level'] == 2
    third = refuse(second, 'invalid')
    assert third == second + timedelta(seconds=2)
    queue = Dispatch(path)
    queue.last = 100
    if endpoint == 'events':
        assert queue.next_start(third) == 101.01
        assert queue.next_start(third + timedelta(minutes=10)) == 100.51
    else:
        assert queue.next_start(third) == 100.12
        assert queue.book_limit(third) == 4
        assert queue.book_limit(third + timedelta(minutes=10)) == 5
        assert queue.book_limit(third + timedelta(minutes=20)) == 0
    assert queue.next_start(third + timedelta(minutes=20)) == 100.12
    queue.accepted(third + timedelta(minutes=20))
    refuse(third + timedelta(minutes=21), '1')
    assert queue.cooldown['level'] == 1


@pytest.mark.parametrize('longest', ['book', 'events'])
def test_listing_pressure_survives_overlapping_book_refusal_and_restart(tmp_path, longest):
    from app.collection.pmus_dispatch import Dispatch

    path = tmp_path / 'cooldown.json'
    queue = Dispatch(path)
    other = 'events' if longest == 'book' else 'book'

    def refuse(endpoint, sent, wait):
        return queue.refused(wait, sent + timedelta(milliseconds=50), sent=sent,
                             endpoint=endpoint, consumer='dashboard', receipt_id=endpoint)

    until = refuse(longest, AT, '10')
    assert refuse(other, AT + timedelta(milliseconds=5), '1') == until
    queue = Dispatch(path)
    assert queue.cooldown['receipt_id'] == longest
    assert stamp(queue.cooldown['until']) == until
    queue.last = 100
    assert queue.next_start(until) == 100.51
    assert queue.book_limit(until) == 0
    second = refuse('book', until, '10')
    assert queue.next_start(second) == 101.01
    assert queue.book_limit(second) == 0
    third = refuse('book', second, '10')
    queue = Dispatch(path)
    queue.last = 100
    assert queue.next_start(third) == 101.01
    assert queue.book_limit(third) == 5
    assert queue.book_limit(third + timedelta(minutes=10)) == 0
    assert queue.next_start(third + timedelta(minutes=20)) == 100.12
    later = refuse('book', third + timedelta(minutes=21), '10')
    assert queue.next_start(later) == 100.12
    assert queue.book_limit(later) == 5


def test_missing_cooldown_receipt_time_blocks_new_reads_after_restart(tmp_path):
    path = tmp_path / 'cooldown.json'
    path.write_text(json.dumps(dict(endpoint='book', level=1, backoff_seconds=1, until=AT.isoformat())))
    native = NativeExperimentDepth(cooldown_path=path)
    assert native.pmus.cooldown is None
    assert native.pmus.counts['recovery_failed'] == 1


def test_legacy_book_pause_keeps_its_deadline_and_recovers_in_steps(tmp_path):
    from app.collection.pmus_dispatch import Dispatch

    path = tmp_path / 'cooldown.json'
    path.write_text(json.dumps(dict(endpoint='book', level=2, backoff_seconds=1,
                                    until=AT.isoformat(), received_at=(AT-timedelta(seconds=10)).isoformat())))
    queue = Dispatch(path)
    assert stamp(queue.cooldown['until']) == AT
    queue.books.extend((10, 11, 12, 13, 14))
    assert queue.next_book(AT) == pytest.approx(21.1)
    assert queue.next_book(AT + timedelta(minutes=10)) == pytest.approx(21.1)
    assert queue.next_book(AT + timedelta(minutes=11)) == pytest.approx(20.1)
    assert queue.next_book(AT + timedelta(minutes=20)) == float('-inf')


@pytest.mark.parametrize('stage', ['transport', 'fast_control', 'slow_control'])
def test_short_refusal_during_admission_invalidates_the_old_book_turn(monkeypatch, stage):
    from app.collection import availability_worker

    async def run():
        venue = 'polymarket_us'
        at = AT
        calls = []
        loop = asyncio.get_running_loop()

        def expire_pause():
            nonlocal at
            # An earlier in-flight request was refused. By the time this
            # waiter wakes, the mandatory pause has ended but pacing changed.
            native._note_throttle(venue, '0', at, sent=at, consumer='dashboard',
                                  endpoint='book', receipt_id='racing')
            at += timedelta(seconds=2)

        async def controls(*args, **kwargs):
            if stage != 'transport':
                expire_pause()
                if stage == 'slow_control':
                    await asyncio.sleep(.16)

        def handler(request):
            calls.append(request.url.path)
            return httpx.Response(200, json={})

        monkeypatch.setattr(availability_worker, 'owned_thread', controls)
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        async with NativeExperimentDepth(client=http, concurrency=1, now=lambda: at) as native:
            native.ordinary_budget = dict(request_limit=100, byte_limit=128*1024**2, usage={})
            native.pmus.books.extend(loop.time() - i * .5 for i in reversed(range(1, 6)))
            reader = availability_worker.DirectReads(native, None, dict(
                venue=venue, committed_at=at, deadline=at+timedelta(seconds=5)))
            if stage == 'transport':
                async with native.semaphores[venue]:
                    task = asyncio.create_task(reader.get('https://example.invalid/book'))
                    await asyncio.sleep(0)
                    assert native.pmus.start.locked()
                    expire_pause()
            else:
                task = asyncio.create_task(reader.get('https://example.invalid/book'))
            with pytest.raises(availability_worker.Refused, match='capacity_unavailable'):
                await task
            assert not calls and not native.ordinary_budget['usage']
            assert not native.semaphores[venue].locked()

    asyncio.run(run())


def test_synchronized_polymarket_uses_only_exact_outcomes_and_original_clocks():
    at, cutoff = AT, AT+timedelta(seconds=2)
    start = (AT+timedelta(minutes=10)).isoformat()
    bounds = dict(contract={'phase': 'pregame'}, scheduled_start=start, identity_receipts=[],
                  terms_valid_until=(AT+timedelta(minutes=1)).isoformat())
    markets = ['exact', 'empty', 'halted', 'different-opposite', 'expired', 'future']
    selections = {'official:'+name: dict(binding('polymarket_us', name, 'Long', 'Short'), **bounds)
                  for name in markets}
    row = dict(venue='polymarket_us', event_id=current_event_id('polymarket_us', 'event'),
               side='Long', scheduled_start=start, state='active', revision='original-revision', sequence='None',
               outcomes=[{'outcome_id': side} for side in ('Long', 'Short')],
               source_at=(AT-timedelta(seconds=3)).isoformat(), received_at=AT.isoformat(),
               levels=[['0.51', 'usd_per_contract', '100', 'contracts']])
    variants = [row, dict(row, levels=None), dict(row, levels=None, state='suspended'),
                dict(row, outcomes=[{'outcome_id': side} for side in ('Long', 'Unrelated')]),
                dict(row, source_at=(cutoff-timedelta(seconds=30)).isoformat()),
                dict(row, received_at=(at+timedelta(seconds=1)).isoformat())]

    class DB:
        def execute(self, _query, _parameters):
            return [dict(item, id=market+'-book', native_market_id=market)
                    for market, item in zip(markets, variants, strict=True)]

    books = synchronized_native(DB(), selections, at=at, cutoff=cutoff)
    assert set(books) == {'official:exact', 'official:empty', 'official:halted'}
    dashboard = synchronized_native(DB(), selections, at=at, cutoff=cutoff, dashboard_confirmation=True)
    assert set(dashboard) == set(books)
    exact = books['official:exact']
    assert exact['levels'] == [dict(price='0.51', quantity='100')]
    assert exact['source_at'] == row['source_at'] and exact['received_at'] == row['received_at']
    assert exact['sequence'] is None
    assert exact['receipts'][0]['book_id'] == 'exact-book'
    assert books['official:empty']['complete'] and books['official:empty']['levels'] == []
    assert books['official:halted']['reason'] == 'native_market_halted'


def test_throttle_and_cutoff_prevent_a_second_native_request():
    calls = []

    def serve(request):
        calls.append(request.url.path)
        return httpx.Response(429, headers={'Date': format_datetime(AT), 'Retry-After': '60'})

    selected = binding('kalshi', 'market', 'yes', 'no')
    async def read():
        async with NativeExperimentDepth(client=httpx.AsyncClient(transport=httpx.MockTransport(serve)), now=lambda: AT) as venue:
            for _ in range(2):
                result = (await venue.read_native({'one': selected}, AT + timedelta(seconds=1)))['one']
                assert result['reason'] == 'throttled'
            result = (await venue.read_native({'one': selected}, AT))['one']
            assert result['reason'] == 'cutoff_passed'

    asyncio.run(read())
    assert len(calls) == 1


def test_overlapping_read_keeps_one_physical_response_for_the_later_cutoff():
    from datetime import datetime, timezone

    calls = []

    async def run():
        started, release = asyncio.Event(), asyncio.Event()

        async def serve(request):
            calls.append(request.url.path)
            started.set()
            await release.wait()
            return httpx.Response(200, json={'orderbook_fp': {}})

        async with NativeExperimentDepth(client=httpx.AsyncClient(transport=httpx.MockTransport(serve))) as client:
            url = 'https://example.test/markets/fixture/orderbook'
            now = datetime.now(timezone.utc)
            short = asyncio.create_task(client._read('kalshi', url, now+timedelta(milliseconds=50)))
            await started.wait()
            wide = asyncio.create_task(client._read('kalshi', url, now+timedelta(seconds=1)))
            assert await short == (None, None, 'cutoff_passed')
            release.set()
            body, receipt, reason = await wide
            assert body == {'orderbook_fp': {}} and reason is None
            assert stamp(receipt['requested_at']) <= now + timedelta(milliseconds=50) < stamp(receipt['received_at'])

    asyncio.run(run())
    assert calls == ['/markets/fixture/orderbook']


def test_dashboard_hourly_allowance_defers_optional_read_without_blocking_checkpoint():
    calls = []

    def serve(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={'active': True})

    async def run():
        cutoff = AT + timedelta(seconds=2)
        async with NativeExperimentDepth(
            client=httpx.AsyncClient(transport=httpx.MockTransport(serve)), now=lambda: AT,
        ) as client:
            async def read(suffix):
                return await client._read('kalshi', 'https://example.test/' + suffix, cutoff, body_limit=100)

            async def optional():
                assert (await read('first'))[2] is None
                assert (await read('deferred'))[2] == 'native_dashboard_source_budget'

            await client.dashboard_call(optional(), {'requests_per_source': 10, 'source_bytes': 105})
            assert (await read('checkpoint'))[2] is None

    asyncio.run(run())
    assert calls == ['/first', '/checkpoint']


def test_polymarket_dashboard_stream_shares_exact_snapshot_and_rejects_stale_updates():
    calls = []
    clock = [AT]

    class Socket:
        def __init__(self):
            self.frames = asyncio.Queue()

        async def send(self, raw):
            command = json.loads(raw)['subscribe']
            calls.append(command['marketSlugs'])
            for when, state in ((AT, 'MARKET_STATE_OPEN'),
                                (AT-timedelta(seconds=1), 'MARKET_STATE_HALTED')):
                data = dict(requestId=command['requestId'], subscriptionType='SUBSCRIPTION_TYPE_MARKET_DATA',
                    marketData=dict(marketSlug='slug', state=state, transactTime=when.isoformat(),
                        bids=[dict(px=dict(value='0.77', currency='USD'), qty='12.01')],
                        offers=[dict(px=dict(value='0.79', currency='USD'), qty='119.02')]))
                self.frames.put_nowait(json.dumps(data))

        async def recv(self):
            return await self.frames.get()

        async def close(self):
            calls.append('closed')

    class Credential:
        def check(self, _raw):
            pass

    async def run():
        async def connect(_credential):
            return Socket()

        stream = DashboardMarketStream(now=lambda: clock[0], allowed=lambda: True,
                                       credentials=Credential, transport=connect)
        ends = dict(scheduled_start=(AT+timedelta(minutes=10)).isoformat(),
                    terms_valid_until=(AT+timedelta(minutes=1)).isoformat())
        selections = {side: dict(binding('polymarket_us', 'slug', side, other), **ends)
                      for side, other in (('Long', 'Short'), ('Short', 'Long'))}
        initial = await stream.read(selections, AT+timedelta(seconds=1))
        assert initial['Long']['receipts'] == initial['Short']['receipts']
        assert initial['Short']['levels'] == [dict(price='23/100', quantity='1201/100')]
        assert initial['Short']['reason'] is None
        clock[0] += timedelta(seconds=31)
        assert await stream.read(selections, clock[0]+timedelta(seconds=1)) == initial
        assert stream.checkpoint_books(selections, clock[0]+timedelta(seconds=1)) == {}
        await stream.close()

    asyncio.run(run())
    assert calls == [['slug'], 'closed']


def test_sgo_polymarket_label_alone_does_not_map_to_polymarket_us():
    sgo = frozen_priced('+300', venue='polymarket_us')
    future = (AT + timedelta(minutes=10)).isoformat()
    task = dict(event=dict(starts_at=future, league='NBA', home='home', away='away'))
    result, = native_bindings(None, task, AT, [sgo]).values()
    assert result['reason'] == 'provider_venue_fee_applicability_unestablished'


def test_pmus_cutover_requires_new_public_document_receipt_before_the_decision():
    with pytest.raises(ValueError, match='polymarket_us_current_terms_unreviewed'):
        _pmus_fee({}, AT)
    evidence = dict(normalized_sha256=PMUS_CURRENT_HASH, document=dict(url=PMUS_TERMS, http_status=200,
        retrieved_at=(AT - timedelta(minutes=1)).isoformat()))
    terms = _pmus_fee({'polymarket_us:standard_sports': dict(last_attempt=dict(retrieval=evidence))}, AT)
    assert terms['coefficient'] == '0.11' and terms['api_coefficient'] == '0.0695'
    evidence['document']['retrieved_at'] = (AT + timedelta(seconds=1)).isoformat()
    with pytest.raises(ValueError, match='polymarket_us_current_terms_unreviewed'):
        _pmus_fee({'polymarket_us:standard_sports': dict(last_attempt=dict(retrieval=evidence))}, AT)


@skipUnless(SOCKET, 'Disposable PostgreSQL required')
class NativeReplacementSQL(ResearchWorkspaceFixture):
    async def test_quiet_direct_kalshi_book_uses_qualified_proof_until_continuity_loss(self):
        from app.collection.current_confirmation import Confirmations
        from app.research.experiment import utc
        from app.storage.current_rows import CurrentRowStore
        from tests.broad_pipeline_fixtures import captured_core_matrix

        self.at = at = utc().replace(microsecond=0)
        records, books = await captured_core_matrix(at)
        raw_book = next(book for book in books if book['raw']['ref']['venue'] == 'kalshi')
        native = raw_book['raw']['ref']
        record = next(r for r in records if r['quote']['source']['native_market_id'] == native['market_id'])
        source_at = (at - timedelta(minutes=1)).isoformat()
        raw_book['raw']['exchange_at'] = source_at
        confirmed_at = at - timedelta(milliseconds=500)
        message = dict(type='orderbook_snapshot', sending_ts_ms=int(confirmed_at.timestamp() * 1000),
                       sid=1, seq=1, msg=dict(market_ticker=native['market_id']))
        confirmations = Confirmations('kalshi')
        confirmations.begin(1)
        proof = confirmations.observe(raw_book, message, json.dumps(message).encode(),
            generation=1, request_id='quiet-book', requested_at=(at - timedelta(seconds=1)).isoformat(), sid=1, sequence=1)
        raw_book['book_confirmation'] = proof
        source = record['quote']['source']
        opposite = 'no' if source['native_outcome_id'] == 'yes' else 'yes'
        terms_deadline = at + timedelta(seconds=4)
        selected = dict(binding('kalshi', native['market_id'], source['native_outcome_id'], opposite),
                        event_id=native['event_id'], contract={'phase': 'pregame'},
                        scheduled_start=record['event']['scheduled_start'], identity_receipts=[],
                        terms_valid_until=terms_deadline.isoformat())
        with self.connect() as db:
            current = CurrentRowStore(db)
            current.upsert_records(records, now=at.isoformat())
            current.replace_native_books([raw_book])
            bindings = {'exact': selected, 'different-side': dict(selected, outcome_id='different')}
            assert synchronized_native(db, bindings, at=at, cutoff=at) == {}
            ((key, result),) = synchronized_native(db, bindings, at=at, cutoff=at,
                                                   dashboard_confirmation=True).items()
            assert key == 'exact' and result['book_confirmation'] == proof
            assert result['source_at'] == source_at and result['received_at'] == raw_book['raw']['received_at']
            assert stamp(result['valid_until']) == terms_deadline
            quiet = at + timedelta(minutes=1)
            assert synchronized_native(db, bindings, at=quiet, cutoff=quiet,
                                       dashboard_confirmation=True) == {'exact': result}

            # A healthy image elsewhere does not revalidate an earlier book.
            loss = at + timedelta(seconds=1)
            checked = at + timedelta(seconds=2)
            current.upsert_records([], now=loss.isoformat(), source_status={'kalshi': {'state': 'resyncing'}})
            current.upsert_records([], now=checked.isoformat(), source_status={'kalshi': {'state': 'available'}})
            assert synchronized_native(db, bindings, at=checked, cutoff=checked,
                                       dashboard_confirmation=True) == {}

    async def test_retained_native_book_replaces_partial_quoted_winner_in_replay(self):
        from app.comparison import scanner_kalshi
        from app.research import experiment, paper, paper_depth
        from app.storage import experiment_depth
        from tests.test_experiment_depth_execution import receipt
        from tests.test_paper_experiments import fixed_policy
        from tests.test_scanner_kalshi import inputs

        day = '2026-11-23'
        self.at = stamp(day + 'T17:00:00Z')
        game = self.game('cross-venue-depth', day + 'T18:00:00Z')
        # Same exact side and reference probability. Novig's frozen price has
        # higher EV, while only the observed Kalshi ask can support Win $25.
        novig = frozen_priced('+120', venue='novig', ev='.232', line='-10.5')
        candidate = frozen_priced('+100', venue='kalshi', ev='.12', line='-10.5')
        for offer in (novig, candidate):
            row = offer['record']
            row['event'].update(scheduled_start=game['starts_at'], competition='NCAAB')
            row['market_identity']['rules'] = 'sportsgameodds-unverified-1'
            row['result_policy'] = 'sportsgameodds-unverified-1:spread'
            row['quote']['source'].update(native_event_id=game['source_event_id'],
                                          native_outcome_id='points-home-game-sp-home', native_line='-10.5')
        assert novig['calculation_payload']['reference']['probability'] == candidate['calculation_payload']['reference']['probability']
        snapshot = dict(event=dict(home='home', away='away', competition='NCAAB', scheduled_start=game['starts_at']),
                        source_event=dict(event_id=game['source_event_id']), offers=[novig, candidate],
                        coverage=dict(incomplete=False))
        with self.connect() as db:
            experiment.discover(db, [game], at=self.at)
            for kind, target in (('early', self.at), ('late', stamp(day + 'T17:50:00Z'))):
                self.advance(db, target)
                task, = experiment.due(db, at=self.at)
                saved = experiment.capture(db, task['game_id'], kind, snapshot, token=task['token'],
                    requested_at=target, received_at=target, known_at=target)
                assert saved['state'] == 'captured'

            q, evidence = inputs()
            evidence['fee_review']['reviewed_at'] = '2026-11-23T15:00:00Z'
            resolved = scanner_kalshi.resolve(q, evidence, at=self.at)
            kalshi_receipt = dict(receipt(('.48', 100)), venue='kalshi', payout_usd='1', quantity_increment='1',
                price_bands=resolved['grid']['price_ranges'],
                fee=dict(model='kalshi_direct_taker_bound', terms=resolved['fee']))
            saved = experiment_depth.save(db, task, known_at=target, observations={
                experiment_depth.offer_key(novig['record']): receipt(('.45', 1000)),
                experiment_depth.offer_key(candidate['record']): kalshi_receipt,
            })
            policy = dict(fixed_policy(target='25'), league='NCAAB', defer_results=True,
                portfolio_rule=paper.MAIN_FIRST_ONE_PER_GAME, market_scope=paper.MAIN_SPREADS_TOTALS,
                depth_policy=paper_depth.VERSION, depth_receipts={task['game_id']: saved['id']})
            report = reports.report(db, day, policy=policy, as_of=self.at, evidence=True)

        selection, = report['portfolios']['best_venue']['tickets']
        comparison, = [row['depth_comparison'] for row in report['games']]
        assert selection['venue'] == 'kalshi'
        assert selection['depth']['modeled_native_quantity'] == '50'
        assert selection['depth']['modeled_fee_usd'] == '0.875'
        assert comparison['picks']['quoted']['venue'] == 'novig'
        assert comparison['picks']['quoted']['depth']['status'] == 'partial_size'
        assert report['depth_analysis']['scenarios']['depth']['replacements'] == 1


def test_repeated_book_refusal_spreads_the_first_five_start_windows():
    from app.collection.pmus_dispatch import Dispatch, QUIET, BOOK_RAMP

    queue = Dispatch()
    queue.cooldown = dict(endpoint='book', level=2, until=AT.isoformat())
    queue.books.extend((100.,101.1,102.2,103.3))
    transition = AT + QUIET
    assert queue.next_book(transition) == pytest.approx(110.1)
    assert queue.next_book(transition + BOOK_RAMP/2) == pytest.approx(109.09)
    assert queue.next_book(transition + BOOK_RAMP) == pytest.approx(108.08)
    # Even where the ramp allows an earlier send the rolling cap wins.
    queue.books.append(104.4)
    assert queue.next_book(transition + BOOK_RAMP) == pytest.approx(110.1)
    assert queue.next_start(transition) == float('-inf')
    # No book-only slowdown on first or shared recovery.
    queue.books.clear()
    queue.books.append(100.)
    queue.cooldown.update(level=1)
    assert queue.next_book(AT) == pytest.approx(101.01)
    queue.cooldown.update(level=2, shared=True)
    assert queue.next_book(transition) == float('-inf')


def test_dashboard_can_read_a_full_kalshi_batch_without_truncating_evidence():
    calls = []

    def serve(request):
        tickers = request.url.params.get_list('tickers')
        calls.append(tickers)
        return httpx.Response(200, headers={'Date': format_datetime(AT)}, json={'orderbooks': [
            {'ticker': t, 'orderbook_fp': {'yes_dollars': [['0.47', '250']], 'no_dollars': [['0.50', '300']]}}
            for t in tickers
        ]})

    async def read():
        async with NativeExperimentDepth(client=httpx.AsyncClient(transport=httpx.MockTransport(serve)), now=lambda: AT) as venue:
            return await venue.read_native({str(i): binding('kalshi', str(i), 'yes', 'no') for i in range(100)},
                                           AT + timedelta(seconds=6), batch=True, dashboard=True)

    books = asyncio.run(read())
    assert calls == [[str(i) for i in range(100)]]
    assert all(not b.get('reason') and b['levels'] for b in books.values())
    from app.collection.native_receipt_audit import observation_receipts
    receipt, = observation_receipts(books)
    assert set(receipt['scope']['requested_markets']) == set(books)
    assert stamp(receipt['requested_at']) == AT


@pytest.mark.parametrize('cancel', [True, False])
def test_kalshi_empty_status_keeps_the_completed_batch_when_interrupted_or_halted(cancel):
    async def exercise():
        trader = NativeTrading(SimpleNamespace(), now=lambda: AT)
        trader.synchronized = lambda *args, **kwargs: {}
        awaiting_market = asyncio.Event()
        release = asyncio.Event()
        written = []

        async def serve(request):
            if request.url.params.get_list('tickers'):
                value = dict(orderbooks=[dict(ticker="market", orderbook_fp=dict(yes_dollars=[], no_dollars=[]))])
            else:
                awaiting_market.set()
                await release.wait()
                value = dict(market=dict(ticker="market", event_ticker="event", status="closed"))
            return httpx.Response(200, headers={"Date": format_datetime(AT)}, json=value)

        async def save(observations):
            from app.collection.native_receipt_audit import PollResults, observation_receipts

            polls = PollResults()
            for row in observation_receipts(observations):
                polls.collect(row)
            for key, book in observations.items():
                written.append(book)
                proof, = book["receipts"]
                polls.committed[proof["receipt_id"], key] = dict(
                    last_stage="publication", disposition="withdrawn", reason=book["reason"])
            for row in polls.finish("interrupted"):
                trader.note_receipt(row)
            return True

        trader.save = save
        plan = {"yes": binding("kalshi", "market", "yes", "no"),
                "no": binding("kalshi", "market", "no", "yes")}
        async with NativeExperimentDepth(client=httpx.AsyncClient(transport=httpx.MockTransport(serve)),
                                         now=lambda: AT) as venue:
            task = asyncio.create_task(trader.publish_exchange_books(venue, None, plan, {}, AT + timedelta(seconds=6)))
            await asyncio.wait_for(awaiting_market.wait(), 3)
            if cancel:
                task.cancel()
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            assert task.cancelled() == cancel
            if not cancel:
                task.result()
        rows = trader.receipt_evidence["kalshi"]
        assert len(rows) == (1 if cancel else 2)
        batch, = [row for row in rows.values() if row["lane"] == "http_book_batch"]
        assert len(batch["items"][0]["destinations"]) == 2
        assert batch["items"][0]["disposition"] == ("interrupted" if cancel else "superseded")
        if not cancel:
            assert len(written) == 2
            status = rows[written[0]["receipts"][0]["receipt_id"]]
            assert status["items"][0]["disposition"] == "withdrawn"
            assert status["items"][0]["reason"] == "native_market_halted"

    asyncio.run(exercise())
