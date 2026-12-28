"""Ordinary Polymarket market coverage during a constrained fallback turn."""

import asyncio
from collections import Counter
from datetime import timedelta
from email.utils import format_datetime
import gzip
import json
from types import SimpleNamespace

import httpx
import pytest

from app.collection import native_trading_pmus_stream as pmus
from app.collection.native_experiment_depth import NativeExperimentDepth
from app.collection.native_receipt_audit import observation_receipts
from app.collection.native_trading import NativeTrading
from app.comparison.native_observation import PMUS_STREAM, adopt
from app.storage.store import stamp
from tests.test_dashboard_pmus_stream import AT, binding


def test_empty_pmus_turn_clears_old_plan_and_renewals_but_keeps_repayment():
    trader = NativeTrading(None, now=lambda: AT)
    debt = ('polymarket_us', 'event', 'former')
    trader.pmus_displaced = debt
    trader.pmus_swap = (debt, debt)
    trader.pmus_overdue = ['former']
    trader.pmus_renewals = {'former'}
    trader.attempted = {debt: AT, ('kalshi', 'event', 'market'): AT}
    scopes = []
    stream = SimpleNamespace(matches_scope=lambda books: scopes.append(books))

    assert trader._book_plan('polymarket_us', stream) == ({}, {})
    assert scopes == [{}]
    assert trader.pmus_renewals == set() and trader.pmus_swap is None
    assert trader.pmus_overdue == [] and trader.pmus_displaced == debt
    assert trader.attempted == {('kalshi', 'event', 'market'): AT}
    assert trader.progress['quote_lanes']['polymarket_us_rest']['reason'] == 'no_eligible_rest_markets'


def test_pmus_rotation_serves_both_sides_including_the_last_selected_market():
    async def run():
        now = AT
        trader = NativeTrading(None, now=lambda: now)
        selected = {
            (i, side): binding(f'line-{i}', side=side)
            for i in range(6) for side in ('Long', 'Short')
        }
        served = Counter()
        blocked = False

        async def read(books, cutoff, **kwargs):
            ids = list(dict.fromkeys(i for i, _ in books))
            assert len(ids) == 6 and set(books) == set(selected)
            if blocked:
                return {key: dict(book, receipts=[], reason='throttled') for key, book in books.items()}
            for cid in ids[:5]:
                served[cid] += 1
            return {
                key: dict(book, receipts=[dict(requested_at=now.isoformat())] if key[0] in ids[:5] else [],
                          reason=None if key[0] in ids[:5] else 'capacity_unavailable')
                for key, book in books.items()
            }

        for turn in range(12):
            blocked = turn % 2 == 0
            result = await trader._read_ordinary_rest(SimpleNamespace(read_native=read), selected,
                                                      now + timedelta(seconds=6))
            assert all(result[i, 'Long']['receipts'] == result[i, 'Short']['receipts'] for i in range(6))
            now += timedelta(seconds=8)
        assert served == {i: 5 for i in range(6)}

    asyncio.run(run())


def test_pmus_local_deferrals_remain_due_and_synchronized_markets_yield_their_turn():
    async def run():
        now = AT
        trader = NativeTrading(None, now=lambda: now)
        for route in ('renew', 'hot-1', 'hot-2', 'hot-3', 'near', 'distant'):
            for side in ('Long', 'Short'):
                key = route, side
                trader.bindings[key] = binding(route, hours=5 if route == 'distant' else 1, side=side)
                if route == 'renew' or route.startswith('hot'):
                    trader.references[key] = now + timedelta(minutes=2)
        trader.priced_expiries['renew', 'Long'] = now + timedelta(seconds=5)
        trader.pmus_rotation = 1
        trader.synchronized = lambda books, *_a, **_kw: {
            k: dict(b, valid_until=b['terms_valid_until'])
            for k, b in books.items() if k[0] == 'hot-1' or k == ('distant', 'Long')
        }

        async def read(books, cutoff, **kwargs):
            assert {k[0] for k in books} == {'renew', 'hot-2', 'hot-3', 'near', 'distant'}
            assert list(books)[:2] == [('renew', 'Long'), ('renew', 'Short')]
            assert ('distant', 'Long') not in books and ('distant', 'Short') in books
            return {
                key: dict(book, receipts=[] if key[0] == 'distant' else [dict(requested_at=now.isoformat())],
                          reason='cutoff_passed' if key[0] == 'distant' else None)
                for key, book in books.items()
            }

        plan, _ = trader._book_plan('polymarket_us')
        assert set(plan) == set(trader.bindings) and next(iter(plan))[0] == 'renew'
        await trader.read_exchanges(SimpleNamespace(read_native=read), None, plan, {}, now + timedelta(seconds=6))
        now += timedelta(seconds=1)
        again, _ = trader._book_plan('polymarket_us')
        assert set(again) == {('distant', 'Long'), ('distant', 'Short')}

    asyncio.run(run())


@pytest.mark.parametrize('case', ['older_rest', 'newer_rest', 'failed_save', 'paused', 'cancelled'])
def test_pmus_new_stream_image_during_fallback_uses_existing_publisher(monkeypatch, case):
    async def run():
        now = AT
        active = True
        sampled = asyncio.Event()

        def allowed():
            if stream.images:
                sampled.set()
            return active

        trader = NativeTrading(None, now=lambda: now)
        trader.synchronized = lambda *_a, **_kw: {}
        stream = pmus.DashboardMarketStream(now=lambda: now, allowed=allowed)
        stream.task = asyncio.create_task(asyncio.Event().wait())
        watched = {'side': binding('line')}
        started, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        writes, head = [], None

        async def read(books, cutoff, **kwargs):
            assert books == watched
            started.set()
            try:
                await release.wait()
            finally:
                finished.set()
            source = AT + timedelta(seconds=2) if case == 'newer_rest' else AT
            return {'side': dict(books['side'], source_at=source.isoformat(), received_at=now.isoformat(),
                                valid_until=cutoff.isoformat(), levels=[dict(price='52/100', quantity='10')],
                                receipts=[dict(status=200, requested_at=AT.isoformat())])}

        async def save(books, *, committed):
            nonlocal head
            book = books['side']
            is_stream = book['receipts'][0].get('source') == PMUS_STREAM
            writes.append('stream' if is_stream else 'rest')
            if is_stream:
                assert not release.is_set() and not stream.offered
                if case == 'failed_save':
                    return False
            # Use the same authority and clock ordering as native_trading.publish.
            head = adopt(head, book, confirm_http=True, confirm_direct=True, dashboard=True)
            if head is book:
                committed.update(books)
            return True

        trader.save = save
        monkeypatch.setattr(pmus, 'INITIAL_IMAGE_WAIT', 0)
        monkeypatch.setattr('app.collection.native_trading.STREAM_BATCH_SECONDS', .01)
        task = asyncio.create_task(trader.publish_exchange_books(
            SimpleNamespace(read_native=read), stream, watched, watched, now + timedelta(seconds=6)))
        try:
            await asyncio.wait_for(started.wait(), 1)
            if case == 'cancelled':
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert finished.is_set() and not writes and not stream.offered
                return
            now += timedelta(seconds=1)
            active = case != 'paused'
            stream._image(dict(marketSlug='line', state='MARKET_STATE_OPEN', transactTime=now.isoformat(),
                               bids=[], offers=[dict(px=dict(value='.51', currency='USD'), qty='10')]),
                          b'new-frame', AT.isoformat(), subscription_id='current')
            await asyncio.wait_for(sampled.wait(), 1)
            assert bool(stream.offered) == (active and case != 'failed_save')
            now += timedelta(seconds=1)
            release.set()
            await task
            assert writes == (['stream', 'rest'] if active else ['rest'])
            assert (head['receipts'][0].get('source') == PMUS_STREAM) == (case == 'older_rest')
            if case == 'failed_save':
                assert set(stream.ready(watched, now + timedelta(seconds=6), new_only=True)) == {'side'}
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            await stream.close()

    asyncio.run(run())


@pytest.mark.parametrize("status", [200, 429])
def test_pmus_poll_records_encoded_and_decoded_cost_once_per_physical_market(status):
    data = dict(marketSlug="line", state="MARKET_STATE_OPEN", transactTime=AT.isoformat(),
                bids=[dict(px=dict(value=".48", currency="USD"), qty="10")],
                offers=[dict(px=dict(value=".51", currency="USD"), qty="20")])
    body = json.dumps(dict(marketData=data) if status == 200 else dict(message="slow down")).encode()
    wire = gzip.compress(body)
    assert len(wire) != len(body)

    def serve(request):
        return httpx.Response(status, headers={"Date": format_datetime(AT), "Content-Encoding": "gzip"},
                              stream=httpx.ByteStream(wire))

    async def exercise():
        trader = NativeTrading(None, now=lambda: AT)
        for side in ("Long", "Short"):
            trader.bindings[side] = dict(binding("line", side=side), contract=dict(family="total"))
        trader.priced_expiries["Long"] = AT + timedelta(seconds=1)
        plan, _ = trader._book_plan("polymarket_us")
        http = httpx.AsyncClient(transport=httpx.MockTransport(serve))
        async with NativeExperimentDepth(client=http, now=lambda: AT) as native:
            books = await native.dashboard_call(
                trader._read_ordinary_rest(native, plan, AT + timedelta(seconds=6)),
                dict(requests_per_source=100, source_bytes=128*1024**2))
            budget = native.ordinary_budget["usage"]["polymarket_us"]
            assert budget["requests"] == 1 and budget["bytes"] == len(body)
            row, = observation_receipts(books)
            assert row["http_status"] == status and row["scope"]["market"] == "line"
            assert row["response_bytes"] == len(body)
            assert row["transfer_bytes"] == len(wire)
            assert row["dispatch_consumer"] == "dashboard"
            assert row["selection_reason"] == "renewal"
            assert row["scope"]["family"] == "total"
            assert row["scope"]["scheduled_start"] == trader.bindings["Long"]["scheduled_start"]
            assert row["scope"]["line_class"] == "main"
            assert native.pmus.counts["dashboard_book_transfer_bytes"] == len(wire)
            assert native.pmus.counts["dashboard_book_response_bytes"] == len(body)
            assert native.pmus.counts["dashboard_book_renewal_transfer_bytes"] == len(wire)
            assert native.pmus.counts["dashboard_book_renewal_response_bytes"] == len(body)
            if status == 429:
                blocked = await trader._read_ordinary_rest(native, plan, AT + timedelta(seconds=6))
                assert not list(observation_receipts(blocked))
                assert native.pmus.counts["dashboard_book_sent"] == 1
                assert native.pmus.counts["dashboard_book_transfer_bytes"] == len(wire)

    asyncio.run(exercise())


def test_late_pmus_refusal_retains_schedule_cost_but_cannot_supply_a_price():
    async def exercise():
        now = AT
        cutoff = AT + timedelta(seconds=6)
        body = b'{"error":"slow down"}'
        trader = NativeTrading(None, now=lambda: now)
        trader.bindings["one"] = binding("line")
        plan, _ = trader._book_plan("polymarket_us")

        def serve(request):
            nonlocal now
            now = cutoff + timedelta(milliseconds=50)
            return httpx.Response(429, stream=httpx.ByteStream(body))

        http = httpx.AsyncClient(transport=httpx.MockTransport(serve))
        async with NativeExperimentDepth(client=http, now=lambda: now) as native:
            books = await trader._read_ordinary_rest(native, plan, cutoff)
            assert books["one"]["reason"] == "cutoff_passed" and not books["one"]["receipts"]
            assert native.pmus.counts["dashboard_book_ordinary_sent"] == 1
            assert native.pmus.counts["dashboard_book_ordinary_429"] == 1
            assert native.pmus.counts["dashboard_book_ordinary_response_bytes"] == len(body)
            assert native.pmus.counts["dashboard_book_ordinary_transfer_bytes"] == len(body)

    asyncio.run(exercise())


def test_pmus_shared_checkpoint_get_does_not_charge_a_second_dashboard_request():
    async def exercise():
        started, release = asyncio.Event(), asyncio.Event()
        body = b'{"marketData":{}}'

        async def serve(request):
            started.set()
            await release.wait()
            return httpx.Response(200, stream=httpx.ByteStream(body))

        trader = NativeTrading(None, now=lambda: AT)
        trader.bindings["one"] = binding("line")
        plan, _ = trader._book_plan("polymarket_us")
        cutoff = AT + timedelta(seconds=6)
        http = httpx.AsyncClient(transport=httpx.MockTransport(serve))
        async with NativeExperimentDepth(client=http, now=lambda: AT) as native:
            first = asyncio.create_task(native.read_native(trader.bindings, cutoff))
            await asyncio.wait_for(started.wait(), 1)
            queued = asyncio.create_task(trader._read_ordinary_rest(native, plan, cutoff))
            await asyncio.sleep(0)
            release.set()
            checkpoint, books = await asyncio.gather(first, queued)
            row, = observation_receipts(books)
            proof, = checkpoint["one"]["receipts"]
            assert "_audit_book_cost" not in proof
            assert row["receipt_id"] == proof["receipt_id"]
            assert row["dispatch_consumer"] == "checkpoint" and row["selection_reason"] == "ordinary"
            assert row["transfer_bytes"] == native.pmus.counts["checkpoint_book_transfer_bytes"] == len(body)
            assert native.pmus.counts["dashboard_book_sent"] == 0
            assert native.requests["polymarket_us"] == 1

    asyncio.run(exercise())


def test_ranked_refresh_pays_back_displaced_book_only_after_dispatch():
    async def exercise():
        now = AT
        trader = NativeTrading(None, now=lambda: now)
        for i in range(10):
            for side in ('Long', 'Short'):
                trader.bindings[f'{2*i + (side == "Short"):064x}'] = binding(str(i), side=side, main=False)
        trader.note_visible('pmus-ranked:' + ','.join(f'{i:064x}' for i in (19, 18, 16)))
        assert not trader.visible_offers() and not trader.view_requested
        attempts = []
        dispatches = []
        async def read(books, cutoff, **kwargs):
            markets = list(dict.fromkeys(b['market_id'] for b in books.values()))
            assert len(books) == 12 and len(markets) == 6
            attempts.append(markets[0])
            proof = dict(requested_at=now.isoformat(), received_at=now.isoformat(), status=200,
                         receipt_id=f"polymarket_us:{len(attempts)}", sha256="a"*64)
            return {k: dict(b, receipts=[proof]
                            if sent and b['market_id'] == markets[0] else []) for k, b in books.items()}

        for sent in (False, True, False, True, True):
            plan, _ = trader._book_plan('polymarket_us')
            books = await trader._read_ordinary_rest(SimpleNamespace(read_native=read), plan,
                                                     now+timedelta(seconds=6))
            dispatches.extend(observation_receipts(books))
            now += timedelta(seconds=10)
        assert attempts == ['9', '9', '0', '0', '8']
        assert [r["selection_reason"] for r in dispatches] == ["ranked", "repayment", "ranked"]
        assert dispatches[0]["displaced_market"] == "0"
        assert all(len(r["items"][0]["destinations"]) == 2 for r in dispatches)
        assert all(r.get("transfer_bytes") is None for r in dispatches)
        assert trader.progress['feed_activity']['polymarket_us']['ranked_book_requests'] == 2
        trader.pmus_priority_until = 0
        trader._book_plan('polymarket_us')
        assert trader.pmus_overdue == []

    asyncio.run(exercise())


def test_ranked_hints_cannot_displace_other_cohorts_main_lines_or_renewals():
    trader = NativeTrading(None, now=lambda: AT)
    for i in range(12):
        cid = f'{i:064x}'
        trader.bindings[cid] = binding(str(i).zfill(2), main=i < 6, hours=1 if i > 7 else 4)
        if i > 7:
            trader.references[cid] = AT + timedelta(seconds=60)
    trader.priced_expiries[f'{7:064x}'] = AT + timedelta(seconds=5)
    baseline, _ = trader._book_plan('polymarket_us')
    trader.note_visible('pmus-ranked:' + f'{6:064x}')
    plan, _ = trader._book_plan('polymarket_us')
    assert len(plan) == 6 and plan == baseline
    assert next(iter(plan)) == f'{7:064x}' and f'{6:064x}' not in plan


def test_dashboard_pmus_checks_recent_response_time_at_transport_and_leaves_book_due():
    async def exercise():
        now = AT
        trader = NativeTrading(None, now=lambda: now)
        trader.bindings["one"] = binding("line")
        cutoff = now + timedelta(seconds=6)
        requests = []

        async def setup(request):
            nonlocal now
            if len(requests) == 1:
                # Contention left 60ms before the reader disappears.
                now = cutoff - timedelta(milliseconds=60)

        def serve(request):
            nonlocal now
            requests.append(request.url.path)
            now += timedelta(milliseconds=150)
            return httpx.Response(200, json={})

        http = httpx.AsyncClient(transport=httpx.MockTransport(serve), event_hooks={"request": [setup]})
        async with NativeExperimentDepth(client=http, now=lambda: now) as native:
            async def turns():
                await native._read("polymarket_us", "https://fixture/other/book", cutoff)
                plan, _ = trader._book_plan("polymarket_us")
                result = await trader._read_ordinary_rest(native, plan, cutoff)
                assert len(requests) == 1 and not result["one"]["receipts"]
                assert native.pmus.counts["dashboard_book_failed_poll_response_window"] == 1
                failure = native.last_read_failures["polymarket_us_dashboard_book"]
                assert failure["response_window"] == dict(remaining_ms=60, estimate_ms=150)
                usage = native.ordinary_budget["usage"]["polymarket_us"]
                assert usage["requests"] == 1 and usage["reserved"] == 0
                assert not trader.attempted and not trader.receipt_evidence
                assert trader._book_plan("polymarket_us")[0] == plan

            await native.dashboard_call(turns(), dict(requests_per_source=100, source_bytes=128*1024**2))

    asyncio.run(exercise())


@pytest.mark.parametrize("shared", ["checkpoint", "later_dashboard", "cancelled", "expired"])
def test_dashboard_response_margin_only_defers_without_a_live_second_reader(shared):
    async def exercise():
        now = AT
        preparing, release = asyncio.Event(), asyncio.Event()
        url = "https://fixture/shared/book"
        requests = []

        async def setup(request):
            preparing.set()
            await release.wait()

        def serve(request):
            requests.append(request.url.path)
            return httpx.Response(200, json={})

        http = httpx.AsyncClient(transport=httpx.MockTransport(serve), event_hooks={"request": [setup]})
        async with NativeExperimentDepth(client=http, now=lambda: now) as native:
            native.pmus_book_times.extend([.15] * 5 + [1.99])
            budget = dict(requests_per_source=100, source_bytes=128*1024**2)
            cutoff = AT + timedelta(seconds=6)
            first = asyncio.create_task(native.dashboard_call(native._read("polymarket_us", url, cutoff), budget))
            await asyncio.wait_for(preparing.wait(), 1)
            end = cutoff - timedelta(seconds=1) if shared == "expired" else cutoff
            if shared == "later_dashboard":
                other = native.dashboard_call(native._read("polymarket_us", url, cutoff+timedelta(seconds=1)), budget)
            else:
                other = native._read("polymarket_us", url, end)
            second = asyncio.create_task(other)
            await asyncio.sleep(0)
            assert len(next(iter(native.inflight.values()))[1]) == 2
            if shared == "cancelled":
                second.cancel()
            now = cutoff - timedelta(milliseconds=60)
            release.set()
            a, b = await asyncio.gather(first, second, return_exceptions=True)
            if shared in ("cancelled", "expired"):
                assert not requests and a[2] == "poll_response_window"
                assert isinstance(b, asyncio.CancelledError) if shared == "cancelled" else b[2] == "cutoff_passed"
            else:
                assert requests == ["/shared/book"]
                assert a[1]["receipt_id"] == b[1]["receipt_id"]
                assert a[1]["requested_at"] == now.isoformat()

    asyncio.run(exercise())


def test_quiet_stream_yields_a_refresh_only_with_expiring_purchase_evidence():
    trader = NativeTrading(None, now=lambda: AT)
    stream = pmus.DashboardMarketStream(now=lambda: AT, allowed=lambda: True)
    cutoff = AT + timedelta(seconds=6)
    for key, age, seconds in [('quiet', 25, 5), ('unset', 36, None), ('current', 2, 28), ('renewed', 45, 24), ('halt', 40, -10)]:
        for side in ('Long', 'Short'):
            trader.bindings[key, side] = binding(key, hours=.5, side=side)
            if seconds is not None:
                trader.priced_expiries[key, side] = AT + timedelta(seconds=seconds)
        identity = '27', key, 'Long', 'Short'
        stream.wanted_markets[key] = identity
        stream.images[key] = dict(market_identity=identity, source_at=(AT-timedelta(seconds=age)).isoformat(),
                                  reason='native_market_halted' if key == 'halt' else None)
    plan, desired = trader._book_plan('polymarket_us', stream)
    assert set(plan) == {(key, side) for key in ('quiet','unset') for side in ('Long','Short')}

    async def no_update(*args, **kwargs):
        return {}

    async def read(books, *args, **kwargs):
        assert books == plan
        return books

    stream.read = no_update
    trader.synchronized = lambda *args, **kwargs: {}
    assert asyncio.run(trader.read_exchanges(SimpleNamespace(read_native=read), stream, plan, desired, cutoff)) == plan


def test_synchronized_kalshi_expiry_cannot_block_ordinary_refresh_or_override_halt():
    trader = NativeTrading(None, now=lambda: AT)
    cutoff = AT + timedelta(seconds=6)
    plan = {key: dict(binding(key, hours=hours), venue='kalshi')
            for key, hours in [('due', .5), ('halt', .5), ('later', 3), ('fresh', .5)]}
    images = {key: dict(b, valid_until=(cutoff+timedelta(seconds=int(key == 'fresh'))).isoformat(),
                        reason='native_market_halted' if key == 'halt' else None) for key, b in plan.items()}
    trader.synchronized = lambda *args, **kwargs: dict(images)

    async def read(books, *args, **kwargs):
        assert set(books) == {'due'}
        return {'due': dict(books['due'], refreshed=True)}

    result = asyncio.run(trader.read_exchanges(SimpleNamespace(read_native=read), None, plan, {}, cutoff))
    assert result.pop('due')['refreshed']
    assert result == {key: images[key] for key in ('halt', 'later', 'fresh')}


@pytest.mark.parametrize("remaining,expiry,price_age,expected", [
    (3601, None, 60, True), (3600, None, 60, False), (301, None, 60, False), (300, None, 60, True),
    (600, 6.001, 60, True), (600, 6, 60, False), (600, 5.999, 60, False),
    (600, None, 24, False), (600, None, 23.999, True),
])
def test_stream_renewal_uses_exclusive_book_deadline_and_purchase_edges(remaining, expiry, price_age, expected):
    from app.collection.native_trading import _covered

    stream = pmus.DashboardMarketStream(now=lambda: AT, allowed=lambda: True)
    side = binding('line', hours=remaining / 3600)
    identity = '27', 'line', 'Long', 'Short'
    stream.wanted_markets['line'] = identity
    stream.images['line'] = dict(market_identity=identity, source_at=(AT-timedelta(seconds=price_age)).isoformat())
    committed = None if expiry is None else AT + timedelta(seconds=expiry)
    assert _covered(stream, side, AT, committed) is expected


@pytest.mark.parametrize('dependency', ['fee_valid_until', 'identity_valid_until', 'phase_valid_until',
                                        'terms_valid_until', 'lifecycle_valid_until'])
def test_renewing_a_price_does_not_extend_other_evidence(dependency):
    from app.collection.native_trading import _covered

    stream = pmus.DashboardMarketStream(now=lambda: AT, allowed=lambda: True)
    side = binding('line', hours=.25)
    due = AT + timedelta(seconds=6)
    side[dependency] = due.isoformat()
    identity = '27', 'line', 'Long', 'Short'
    stream.wanted_markets['line'] = identity
    image = dict(market_identity=identity, source_at=AT.isoformat(), received_at=AT.isoformat(),
                 levels=dict(Long=[], Short=[]), reason=None, native_book={}, receipt={})
    stream.images['line'] = image
    assert not _covered(stream, side, AT, AT + timedelta(seconds=30))
    assert stamp(stream._book(side, image)['valid_until']) == due
    proof = dict(received_at=AT.isoformat(), headers=dict(date=format_datetime(AT, usegmt=True)))
    assert stamp(NativeExperimentDepth._book_window(side, proof)['valid_until']) == due
