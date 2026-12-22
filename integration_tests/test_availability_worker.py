"""Real disposable queue and worker, synthetic public responses, no account."""
import asyncio
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import gzip
import json
import os
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
from psycopg.types.json import Jsonb

from app.collection.availability_worker import AvailabilityWorker, DirectReads, Refused, verify
from app.collection.native_experiment_depth import NativeExperimentDepth
from app.research.workspace import SelectionError
from app.storage import availability, availability_jobs as jobs
from tests.latest_board_fixture import LatestBoardFixture
from tests.test_availability_kalshi import BOOK, fixture
from tests.test_availability_result import original


def now():
    return datetime.now(timezone.utc)


def insert(db, run, *, age=0):
    value = original(now(), limit='.56', p='.62')
    value["book"].update(quantity_increment="0.01", quantity_minimum="0.01")
    row = db.execute("""INSERT INTO availability_observation
        (run_id,selection_id,episode,venue,revision,original,change_reason,deadline)
        VALUES (%s,'a',%s,'kalshi','receipt',%s,'initial',%s) RETURNING id""",
        (run, uuid4(), Jsonb(value), now()+timedelta(hours=2))).fetchone()
    if age:
        db.execute("UPDATE availability_observation SET committed_at=clock_timestamp()-%s WHERE id=%s",
                   (timedelta(seconds=age), row['id']))
    return row['id']


def enqueue_pmus(db, run, *, age=0):
    from tests.test_availability_poly import sample

    identity = insert(db, run, age=age)
    initial, _, _ = sample()
    initial['contract']['starts_at'] = (now()+timedelta(hours=2)).isoformat()
    initial['source_at'] = now().isoformat()
    db.execute("UPDATE availability_observation SET venue='polymarket_us',original=%s WHERE id=%s",
               (Jsonb(dict(book=initial)), identity))
    return identity


def response(request, ticker='KXNBATOTAL-TEST-HOME'):
    assert request.method == 'GET' and request.url.host == 'external-api.kalshi.com'
    if request.url.path.endswith('/orderbooks'):
        data = dict(orderbooks=[dict(ticker=ticker, orderbook_fp=BOOK)])
    else:
        assert request.url.path.endswith('/' + ticker)
        _, market = fixture()
        market.update(open_time=(now()-timedelta(hours=1)).isoformat(),
                      close_time=(now()+timedelta(hours=2)).isoformat())
        data = dict(market=market)
    return httpx.Response(200, content=gzip.compress(json.dumps(data).encode()),
                          headers={'Content-Encoding':'gzip', 'Date':format_datetime(now(), usegmt=True)})


def transport(handler):
    native = NativeExperimentDepth(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    native.ordinary_budget = dict(request_limit=100, byte_limit=128*1024**2, usage={})
    return native


def lookup(db, identity):
    return db.execute('SELECT * FROM availability_observation WHERE id=%s', (identity,)).fetchone()


class AvailabilityWorkerTest(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            db.execute('TRUNCATE availability_run CASCADE')
            self.run_id = availability.control(db, 'start', None)['run_id']

    async def test_pmus_burst_shares_only_post_commit_reads_and_keeps_each_limit(self):
        from app.collection.native_trading_identity import native_event, record
        from tests.test_availability_poly import level, sample

        initial, book, event = sample()
        venue, episode, selection = initial['venue'], uuid4(), uuid4().hex
        kickoff = now() + timedelta(hours=2)
        contract = initial['contract']
        contract['starts_at'] = event['startTime'] = event['markets'][0]['gameStartTime'] = kickoff.isoformat()
        contract['settlement'].update(available=True, rule_id='fixture', overtime='included', equality='not_possible')
        initial['fee']['schedule_revision'] = 'fixture'
        initial['source_at'] = now().isoformat()
        game = native_event(venue, event['id'], 'NBA', kickoff, dict(home='b', away='a'),
                            dict(home='Home', away='Away'), proof={})
        rec = record(venue, game, initial['market_id'], 'a', 'Long', 'moneyline', 'away', None,
                     settlement=contract['settlement'])
        book['offers'][0] = level('0.5250', '140.0000')
        calls, during = [], []

        def enqueue(db, limit):
            frozen = dict(book=dict(initial, levels=[dict(price=limit, quantity='1')]), record=rec,
                          reference=dict(probability='.62'), game_link={},
                          row=dict(posted=dict(native_price_probability=limit)))
            return db.execute("""INSERT INTO availability_observation
                (run_id, selection_id, episode, venue, revision, original, change_reason, deadline)
                VALUES (%s,%s,%s,%s,%s,%s,'price',%s) RETURNING id""",
                (self.run_id, selection, episode, venue, uuid4().hex, Jsonb(frozen), kickoff)).fetchone()['id']

        def handler(request):
            assert request.method == 'GET' and request.url.host == 'gateway.polymarket.us'
            calls.append(str(request.url))
            if len(calls) == 1:
                # Its commit falls inside the first transport, before the listing GET.
                with self.connect() as writer:
                    during.append(enqueue(writer, '.525'))
            book['transactTime'] = now().isoformat()
            payload = dict(marketData=book) if request.url.path.endswith('/book') else dict(events=[event])
            return httpx.Response(200, json=payload,
                headers={'Date': format_datetime(now(), usegmt=True), 'CF-Cache-Status': 'MISS'})

        def fair(db, orig, at):
            return dict(probability='.62'), kickoff, None

        with self.connect() as db, patch.object(availability, 'current_reference', fair):
            with db.transaction():
                ids = [enqueue(db, p) for p in ('.525', '.520', '.530')]
            async with transport(handler) as native:
                await verify(db, native, jobs.claim(db, venue))
                rows = [lookup(db, i) for i in ids]
                assert [r['disposition'] for r in rows] == ['confirmed', 'price_moved', 'confirmed'], rows
                assert 'price_improved' in rows[2]['result']['flags']
                assert len(calls) == 2
                pending = lookup(db, during[0])
                assert pending['disposition'] == 'pending' and pending['claimed_at'] is None
                await verify(db, native, jobs.claim(db, venue))
                subsequent = lookup(db, during[0])
                assert subsequent['disposition'] == 'confirmed' and jobs.claim(db, venue) is None
            assert len(calls) == len(set(calls)) == 4
            assert len({r['revision'] for r in [*rows, subsequent]}) == 4
            first, second, third = [r['result']['requests'] for r in rows]
            assert first == second == third
            assert rows[0]['sent_at'] <= subsequent['committed_at'] <= rows[0]['response_at']
            for row in [*rows, subsequent]:
                result = row['result']
                assert row['committed_at'] <= row['claimed_at'] <= row['sent_at'] <= row['response_at']
                book_get, listing_get = result['requests']
                assert '/book?' in book_get['url'] and '/events?' in listing_get['url']
                assert datetime.fromisoformat(book_get['requested_at']) == row['sent_at']
                assert datetime.fromisoformat(book_get['received_at']) <= datetime.fromisoformat(listing_get['requested_at'])
                assert datetime.fromisoformat(listing_get['received_at']) == row['response_at']
                assert [r['url'] for r in result['requests']] == (calls[2:] if row is subsequent else calls[:2])
                for request, proof in zip(result['requests'], result['book']['receipts'], strict=True):
                    assert request['status'] == proof['status'] == 200
                    assert all(request[key] == proof[key] for key in ('url', 'sha256', 'requested_at', 'received_at'))

    async def test_real_listener_missed_wake_and_aggregated_times(self):
        calls = []

        def handler(request):
            calls.append(request.method)
            return response(request)

        def fair(db, orig, at):
            return dict(probability='.62'), at+timedelta(hours=1), None

        with self.connect() as db, patch.object(availability, 'current_reference', fair):
            # First wake was sent before the worker existed.
            first = insert(db, self.run_id)
            async with transport(handler) as native:
                worker = AvailabilityWorker(native, connector=self.connect)
                worker.start()
                try:
                    for idx in range(2):
                        ids = ([first] if not idx else [insert(db, self.run_id) for _ in range(3)])
                        db.execute("SELECT pg_notify('predict_availability','kalshi')")
                        async with asyncio.timeout(10):
                            while lookup(db, ids[-1])['persisted_at'] is None:
                                await asyncio.sleep(.01)
                finally:
                    await worker.close()
            rows = db.execute('SELECT * FROM availability_observation ORDER BY id').fetchall()
            assert len(rows) == 4 and calls == ['GET'] * 8
            for row in rows:
                assert row['disposition'] == 'confirmed', row['result']
                assert row['detected_at'] <= row['committed_at'] <= row['claimed_at'] <= row['sent_at']
                assert row['sent_at'] <= row['response_at'] <= row['persisted_at']
                assert row['result']['timely'] and len(row['result']['requests']) == 2
            times = [
                tuple(round((row[k]-row['committed_at']).total_seconds()*1000, 2)
                      for k in ('sent_at','persisted_at')) for row in rows]
            if root := os.environ.get('PREDICT_CI_REPORT_ROOT'):
                (Path(root) / 'controlled-dispatch-result-ms.json').write_text(json.dumps(times))

    async def test_ordinary_traffic_cannot_starve_study_or_block_pool_rotation(self):
        venue = 'polymarket_us'
        loop = asyncio.get_running_loop()

        async def handler(request):
            self.assertTrue(native.replace_transport(venue))
            await asyncio.sleep(0)
            return httpx.Response(200, json={})

        def factory(_venue):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))

        with self.connect() as db:
            insert(db, self.run_id)
            job = jobs.claim(db, 'kalshi')
            job.update(venue=venue, deadline=now()+timedelta(seconds=.4))
            async with NativeExperimentDepth(client_factory=factory) as native:
                native.ordinary_budget = dict(request_limit=100, byte_limit=128*1024**2, usage={})
                old = native.clients[venue]
                # A *different* ordinary request just started. Its checkpoint
                # cooldown would span the remaining time for this job.
                native.last_pmus_dispatch = loop.time()
                reads = DirectReads(native, db, job)
                await reads.get('https://example.invalid/book')
                self.assertGreaterEqual(native.last_study_dispatch, 0)
                done, _ = await asyncio.wait([native.retired[venue]], timeout=1)
                self.assertTrue(done and old.is_closed)
                self.assertTrue(native.replace_transport(venue))
                self.assertEqual(native.ordinary_budget['usage'][venue]['requests'], 1)
                self.assertEqual(native.ordinary_budget['usage'][venue]['reserved'], 0)

    async def test_busy_study_leaves_capacity_for_ordinary_reads(self):
        with self.connect() as db:
            insert(db, self.run_id)
            job = jobs.claim(db, 'kalshi')
            async with transport(response) as native:
                budget = native.ordinary_budget
                budget['request_limit'] = 6
                study = DirectReads(native, db, job)
                url = 'https://external-api.kalshi.com/markets/orderbooks'
                await study.get(url)
                await study.get(url)
                with self.assertRaisesRegex(Refused, 'provider_budget'):
                    await study.get(url)
                # All four remaining reservations are available to the
                # two ordinary slots, even when the verifier is backlogged.
                for _ in range(4):
                    _, refused = native._reserve_dashboard_read('kalshi', 512*1024, budget)
                    self.assertFalse(refused)
                self.assertEqual(len(study.requests), 2)
                self.assertEqual(budget['usage']['kalshi']['requests'], 6)

    async def test_stop_between_requests_and_stale_tab(self):
        with self.connect() as db:
            sent = []

            def stop(request):
                sent.append(request.method)
                availability.control(db, 'stop', self.run_id)
                return response(request)

            identity = insert(db, self.run_id)
            pending = insert(db, self.run_id)
            async with transport(stop) as native:
                await verify(db, native, jobs.claim(db, 'kalshi'))
            assert sent == ['GET']
            assert all(lookup(db, i)['disposition'] == 'stopped' for i in (identity,pending))
            proof, = lookup(db, identity)['result']['requests']
            self.assertIn('external-api.kalshi.com', proof['url'])
            self.assertEqual(len(proof['sha256']), 64)
            assert jobs.claim(db,'kalshi') is None
            new = availability.control(db, 'start', self.run_id)['run_id']
            with self.assertRaises(SelectionError):
                availability.control(db, 'stop', self.run_id)
            assert str(availability.active_run(db)['id']) == new

    async def test_interrupted_claim_is_never_replayed_and_late_keeps_conditions(self):
        with self.connect() as db:
            held = insert(db, self.run_id)
            jobs.claim(db, 'kalshi')
            db.execute("UPDATE availability_observation SET claimed_at=now()-interval '1 minute'")
            pending = insert(db, self.run_id, age=10)
            jobs.maintain(db)
            assert lookup(db, held)['disposition'] == 'interrupted'
            assert lookup(db, pending)['disposition'] == 'late'
            assert jobs.claim(db,'kalshi') is None
            identity = insert(db, self.run_id, age=6)
            job = jobs.claim(db,'kalshi')
            jobs.finish(db, job, dict(disposition='confirmed', price_available=True), [])
            row = lookup(db, identity)
            assert row['disposition'] == 'late'
            assert row['result']['price_available'] and not row['result']['timely']

    async def test_throttling_timeout_pause_and_capacity_do_not_look_like_price_changes(self):
        with self.connect() as db:
            for failure in ('rate_limited', 'timeout', 'source_paused', 'provider_budget'):
                def handler(request):
                    if failure == 'timeout':
                        raise httpx.ReadTimeout('fixture')
                    assert failure == 'rate_limited'
                    return httpx.Response(429, headers={'Retry-After':'9'})

                identity = insert(db, self.run_id)
                async with transport(handler) as native:
                    if failure == 'source_paused':
                        native.allowed = lambda venue: False
                    if failure == 'provider_budget':
                        native.ordinary_budget['byte_limit'] = 0
                    await verify(db, native, jobs.claim(db, 'kalshi'))
                    if failure == 'rate_limited':
                        assert native.blocked_until['kalshi'] > now()+timedelta(seconds=7)
                row = lookup(db, identity)
                assert row['disposition'] == 'inconclusive'
                assert row['result']['reason'] == failure
                assert row['result']['price_available'] is None
                assert bool(row['sent_at']) == (failure in ('rate_limited', 'timeout'))

    async def test_ordinary_429_explains_local_block_without_a_study_request(self):
        calls = []

        def handler(request):
            calls.append(request.url.path)
            return httpx.Response(429, headers={'Retry-After': '10'})

        venue = 'polymarket_us'
        with self.connect() as db:
            identity = enqueue_pmus(db, self.run_id)
            async with transport(handler) as native:
                _, proof, reason = await native.dashboard_call(
                    native._read(venue, 'https://gateway.polymarket.us/v1/events', now()+timedelta(seconds=2)),
                    dict(requests_per_source=100, source_bytes=128*1024**2))
                assert reason == 'throttled'
                await verify(db, native, jobs.claim(db, venue))
                row = lookup(db, identity)
                result = row['result']
                assert calls == ['/v1/events'] and result['requests'] == []
                assert row['disposition'] == 'inconclusive' and result['price_available'] is None
                assert result['reason'] == 'local_cooldown'
                assert result['stage'] == 'book'
                cause = result['cooldown']
                assert cause['consumer'] == 'dashboard' and cause['endpoint'] == 'events'
                assert cause['receipt_id'] == proof['receipt_id']
                assert cause['status'] == 429 and cause['retry_after'] == '10'
                assert datetime.fromisoformat(cause['until']) == native.blocked_until[venue]

    async def test_refusal_block_and_later_read_keep_separate_receipts(self):
        venue = 'polymarket_us'
        calls = []

        def handler(request):
            calls.append(request.url)
            if len(calls) == 1:
                return httpx.Response(429, headers={'Retry-After': '1'})
            return httpx.Response(200, json={}, headers={
                'Date': format_datetime(now(), usegmt=True), 'CF-Cache-Status': 'MISS'})

        with self.connect() as db:
            first, peer = [enqueue_pmus(db, self.run_id) for _ in range(2)]
            async with transport(handler) as native:
                await verify(db, native, jobs.claim(db, venue))
                refusal, blocked = [lookup(db, i) for i in (first, peer)]
                cause = refusal['result']['cooldown']
                request, = refusal['result']['requests']
                assert request['status'] == 429 and cause['receipt_id'] == request['receipt_id']
                assert cause['consumer'] == 'availability' and cause['endpoint'] == 'book'
                assert refusal['result']['reason'] == 'exchange_rate_limited'
                assert blocked['result']['reason'] == 'local_cooldown'
                assert blocked['result']['cooldown'] == cause
                assert not blocked['sent_at'] and len(calls) == 1
                # Let the real one-second provider wait expire. The later
                # HTTP success cannot supply either earlier observation.
                await asyncio.sleep(max(0, (native.blocked_until[venue]-now()).total_seconds()))
                later = enqueue_pmus(db, self.run_id)
                await verify(db, native, jobs.claim(db, venue))
                assert len(set(calls)) == 2
                assert lookup(db, later)['result']['requests'][0]['status'] == 200
                assert [lookup(db, i) for i in (first, peer)] == [refusal, blocked]

    async def test_no_book_dispatch_when_mandatory_listing_cannot_start_in_time(self):
        venue = 'polymarket_us'
        with self.connect() as db:
            identity = enqueue_pmus(db, self.run_id, age=4.65)
            async with transport(response) as native:
                await verify(db, native, jobs.claim(db, venue))
                row = lookup(db, identity)
                assert row['result']['reason'] == 'cutoff_passed'
                assert row['result']['stage'] == 'book' and row['result']['requests'] == []
                assert row['sent_at'] is None and not native.ordinary_budget['usage']
                assert row['disposition'] in ('inconclusive', 'late')

    async def test_short_preexisting_pause_can_expire_before_first_study_read(self):
        venue = 'polymarket_us'
        calls = []

        def handler(request):
            calls.append(now())
            return httpx.Response(200, json={})

        with self.connect() as db:
            async with transport(handler) as native:
                at = now() - timedelta(milliseconds=500)
                native._note_throttle(venue, '1', at, sent=at, consumer='dashboard',
                                      endpoint='book', receipt_id='before-commit')
                resume = native.blocked_until[venue]
                identity = enqueue_pmus(db, self.run_id)
                await verify(db, native, jobs.claim(db, venue))
                row = lookup(db, identity)
                assert len(calls) == native.pmus.counts['availability_pause_waits'] == 1
                assert row['committed_at'] < resume <= row['sent_at'] <= calls[0]
                assert len(row['result']['requests']) == 1
                assert row['disposition'] == 'inconclusive'  # Empty response remains insufficient.
                assert native.ordinary_budget['usage'][venue]['requests'] == 1

    async def test_book_window_wait_leaves_listings_free_and_rechecks_stop(self):
        venue = 'polymarket_us'
        calls = []

        def handler(request):
            calls.append(request.url.path)
            return httpx.Response(200, json={})

        with self.connect() as db:
            async with transport(handler) as native:
                at = now() - timedelta(seconds=11)
                native._note_throttle(venue, '10', at, sent=at, consumer='dashboard',
                                      endpoint='book', receipt_id='prior')
                native.pmus.sent('dashboard', 'book')
                identity = enqueue_pmus(db, self.run_id)
                task = asyncio.create_task(verify(db, native, jobs.claim(db, venue)))
                async with asyncio.timeout(3):
                    while not native.pmus.book.locked():
                        await asyncio.sleep(.005)
                assert not native.pmus.start.locked() and not native.ordinary_budget['usage']
                _, _, reason = await native._read(venue, 'https://example.invalid/events',
                                                 now()+timedelta(milliseconds=700))
                assert not reason and not task.done()
                availability.control(db, 'stop', self.run_id)
                await task
                row = lookup(db, identity)
                assert calls == ['/events'] and row['sent_at'] is None
                assert row['disposition'] == 'stopped'
                assert not native.ordinary_budget['usage']

    async def test_full_book_window_rejects_study_before_charging_budget(self):
        venue = 'polymarket_us'
        with self.connect() as db:
            async with transport(response) as native:
                at = now() - timedelta(seconds=11)
                native._note_throttle(venue, '10', at, sent=at, consumer='dashboard',
                                      endpoint='book', receipt_id='prior')
                loop = asyncio.get_running_loop()
                native.pmus.books.extend(loop.time() - i * 1.02 for i in reversed(range(5)))
                identity = enqueue_pmus(db, self.run_id)
                await verify(db, native, jobs.claim(db, venue))
                row = lookup(db, identity)
                assert row['result']['reason'] == 'capacity_unavailable'
                assert row['result']['stage'] == 'book' and row['result']['requests'] == []
                assert row['sent_at'] is None and row['disposition'] == 'inconclusive'
                assert not native.ordinary_budget['usage']
                assert native.pmus.counts['book_window_deferred'] == 1

    async def test_pmus_listing_blocked_after_book_while_rechecking_controls(self):
        from tests.test_availability_poly import sample

        venue = 'polymarket_us'
        _, book, _ = sample()
        calls = []

        async def respond(request):
            calls.append(request.url.path)
            book['transactTime'] = now().isoformat()
            return httpx.Response(200, json=dict(marketData=book),
                headers={'Date': format_datetime(now(), usegmt=True), 'CF-Cache-Status': 'MISS'})

        with self.connect() as db:
            identity = enqueue_pmus(db, self.run_id)
            async with transport(respond) as native:
                allowed = jobs.allowed

                def check(db, job, **kwargs):
                    if calls and kwargs.get('dispatch'):
                        at = now()
                        native._note_throttle(venue, '10', at, sent=at, endpoint='events',
                                              consumer='dashboard', receipt_id='catalog-123')
                    return allowed(db, job, **kwargs)

                with patch.object(jobs, 'allowed', check):
                    await verify(db, native, jobs.claim(db, venue))
                row = lookup(db, identity)
                result = row['result']
                assert len(calls) == 1 and result['requests'][0]['status'] == 200
                assert result['stage'] == 'events' and result['reason'] == 'local_cooldown'
                assert result['cooldown']['receipt_id'] == 'catalog-123'
                assert result['price_available'] is result['sufficient_depth'] is None
                assert native.ordinary_budget['usage'][venue]['reserved'] == 0

    async def test_pmus_cancelled_transport_retains_incomplete_attempt(self):
        entered = asyncio.Event()

        async def handler(request):
            entered.set()
            await asyncio.Future()

        venue = 'polymarket_us'
        with self.connect() as db:
            identity = enqueue_pmus(db, self.run_id)
            async with transport(handler) as native:
                task = asyncio.create_task(verify(db, native, jobs.claim(db, venue)))
                async with asyncio.timeout(5):
                    await entered.wait()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                row = lookup(db, identity)
                assert row['disposition'] == 'interrupted' and row['result'].get('timely') is None
                assert row['sent_at'] and row['response_at'] is None
                assert row['result']['requests'][0]['endpoint'] == 'book'
                assert native.ordinary_budget['usage'][venue]['reserved'] == 0
                jobs.maintain(db)
                assert jobs.claim(db, venue) is None
                assert lookup(db, identity) == row

    async def test_slow_control_read_cannot_hold_ordinary_dispatch_until_sql_returns(self):
        from threading import Event

        venue = 'polymarket_us'
        checking, release = Event(), Event()
        calls = []

        def slow_check(*args, **kwargs):
            checking.set()
            assert release.wait(timeout=3)

        def serve(request):
            calls.append(request.url.path)
            return httpx.Response(200, json={})

        async with transport(serve) as native:
            with patch.object(jobs, 'allowed', slow_check):
                job = dict(venue=venue, committed_at=now(), deadline=now()+timedelta(milliseconds=90))
                reader = DirectReads(native, None, job)
                study = asyncio.create_task(reader.get('https://example.invalid/book'))
                try:
                    assert await asyncio.to_thread(checking.wait, 1)
                    _, proof, reason = await native._read(venue, 'https://example.invalid/events',
                                                          now()+timedelta(seconds=1))
                    assert not reason and proof['status'] == 200 and not study.done()
                    assert calls == ['/events']
                finally:
                    release.set()
                    with self.assertRaisesRegex(Refused, 'capacity_unavailable|cutoff_passed'):
                        await study
        assert calls == ['/events']
