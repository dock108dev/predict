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

from app.storage import paper_control
from app.collection.availability_worker import AvailabilityWorker, DirectReads, Refused, verify
from app.collection.native_experiment_depth import NativeExperimentDepth
from app.research.workspace import SelectionError
from app.storage import availability, availability_jobs as jobs
from tests.availability_fixture import legacy_control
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
            self.run_id = legacy_control(db, 'start', None)['run_id']

    async def test_heartbeat_advances_while_grading_is_blocked(self):
        from threading import Event

        started, release = Event(), Event()

        def slow_grade(db):
            started.set()
            release.wait(10)

        with self.connect() as db, patch('app.research.verified_grades.grade_batch', slow_grade):
            worker = AvailabilityWorker(None, connector=self.connect)
            worker.start()
            try:
                assert await asyncio.to_thread(started.wait, 4)
                cutoff = now()
                async with asyncio.timeout(4):
                    while not db.execute('SELECT 1 FROM availability_run WHERE worker_at>%s', (cutoff,)).fetchone():
                        await asyncio.sleep(.05)
            finally:
                release.set()
                await worker.close()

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

    async def test_polymarket_distinct_lines_share_only_the_post_book_listing(self):
        from app.collection.native_trading_identity import native_event, record
        from tests.test_availability_poly import sample, level

        venue = 'polymarket_us'
        at = now()
        kickoff = at + timedelta(hours=2)
        lines, books, markets = [], {}, []
        for index, line in enumerate(('191.5', '192.5', '193.5')):
            initial, book, event = sample(family='total')
            market = event['markets'][0]
            slug = initial['route'] = book['marketSlug'] = market['slug'] = f'total-{index}'
            mid = initial['market_id'] = market['id'] = str(101 + index)
            for side in market['marketSides']:
                side['marketId'] = mid
                side['id'] += str(index)
            initial.update(outcome_id=f'a{index}', opposite_outcome_id=f'b{index}',
                           source_at=at.isoformat(), received_at=at.isoformat())
            initial['fee']['schedule_revision'] = 'fixture'
            contract = initial['contract']
            contract['signed_line'] = market['line'] = line
            contract['starts_at'] = event['startTime'] = market['gameStartTime'] = kickoff.isoformat()
            contract['settlement'].update(available=True, rule_id='fixture', overtime='included',
                                           equality='not_possible')
            game = native_event(venue, event['id'], 'NBA', kickoff, dict(home='b', away='a'),
                                dict(home='Home', away='Away'), proof={})
            rec = record(venue, game, mid, initial['outcome_id'], 'Long', 'total', 'over', line,
                         settlement=contract['settlement'])
            book['offers'][0] = level('0.5250', '140.0000')
            books[slug] = book
            markets.append(market)
            lines.append(dict(book=initial, record=rec, verification='combined', game_link={},
                              reference=dict(probability='.62'),
                              row=dict(posted=dict(native_price_probability='.525' if not index else '.52'))))
        event['markets'] = markets
        calls = []

        def handler(request):
            path = request.url.path
            calls.append(path)
            if path.endswith('/book'):
                book = books[path.split('/')[-2]]
                book['transactTime'] = now().isoformat()
                payload = dict(marketData=book)
            else:
                payload = dict(events=[event])
            return httpx.Response(200, json=payload,
                headers={'Date': format_datetime(now(), usegmt=True), 'CF-Cache-Status': 'MISS'})

        with self.connect() as db:
            paper_control.command(db, 'stop', self.run_id)
            run = legacy_control(db, 'start_paper', self.run_id)['run_id']
            def enqueue(i):
                return db.execute("""INSERT INTO availability_observation
                    (run_id, selection_id, episode, venue, revision, original, change_reason, deadline)
                    VALUES (%s,%s,%s,%s,%s,%s,'price',%s) RETURNING id""",
                    (run, str(i), uuid4(), venue, uuid4().hex, Jsonb(lines[i]), kickoff)).fetchone()['id']
            a, b, c = [enqueue(i) for i in range(3)]
            async with transport(handler) as native:
                await verify(db, native, jobs.claim(db, venue))
                assert calls == ['/v1/markets/total-0/book', '/v1/markets/total-1/book', '/v1/events']
                r1, r2 = [lookup(db, i)['result']['exchange'] for i in (a,b)]
                assert [r1['reason'], r2['reason']] == ['confirmed', 'price_moved']
                assert lookup(db, c)['disposition'] == 'pending'
                assert r1['requests'][0]['receipt_id'] != r2['requests'][0]['receipt_id']
                assert r1['requests'][1] == r2['requests'][1]
                assert r1['requests'][0]['received_at'] < r2['requests'][0]['requested_at']
                assert r2['requests'][0]['received_at'] < r1['requests'][1]['requested_at']
                usage = native.ordinary_budget['usage'][venue]
                assert usage['requests'] == 3 and not usage['reserved']
                assert usage['bytes'] == sum(r['bytes'] for r in r1['requests'] + r2['requests'][:1])
                assert native.pmus.counts['availability_book_sent'] == 2
                assert native.pmus.counts['availability_events_sent'] == 1
                # Do not skip a different event to find a compatible later line.
                lines[0]['book']['event_id'] = '5'
                d, e = enqueue(0), enqueue(1)
                assert jobs.claim_peers(db, jobs.claim(db, venue)) == []
                assert all(lookup(db, i)['disposition'] == 'pending' for i in (d,e))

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
                assert study.budget_stop['limits'] == ['protected_requests']
                assert study.budget_stop['requests_left'] == study.budget_stop['protected_requests'] == 4
                assert study.budget_stop['reset_at'] > study.budget_stop['checked_at']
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
                paper_control.command(db, 'stop', self.run_id)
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
            new = legacy_control(db, 'start', self.run_id)['run_id']
            with self.assertRaises(SelectionError):
                paper_control.command(db, 'stop', self.run_id)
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
            for failure in ('exchange_rate_limited', 'timeout', 'source_paused', 'provider_budget'):
                def handler(request):
                    if failure == 'timeout':
                        raise httpx.ReadTimeout('fixture')
                    assert failure == 'exchange_rate_limited'
                    return httpx.Response(429, headers={'Retry-After':'9'})

                identity = insert(db, self.run_id)
                async with transport(handler) as native:
                    if failure == 'source_paused':
                        native.allowed = lambda venue: False
                    if failure == 'provider_budget':
                        native.ordinary_budget['byte_limit'] = 0
                    await verify(db, native, jobs.claim(db, 'kalshi'))
                    if failure == 'exchange_rate_limited':
                        assert native.blocked_until['kalshi'] > now()+timedelta(seconds=7)
                row = lookup(db, identity)
                assert row['disposition'] == 'inconclusive'
                assert row['result']['reason'] == failure
                if failure == 'provider_budget':
                    assert row['result']['budget_stop']['limits'] == ['byte_limit']
                    assert row['result']['budget_stop']['bytes_left'] == 0
                assert row['result']['price_available'] is None
                assert bool(row['sent_at']) == (failure in ('exchange_rate_limited', 'timeout'))

    async def test_kalshi_refusal_blocks_multiple_checks_but_not_polymarket(self):
        from app.research import availability_report

        def handler(request):
            if request.url.host == 'external-api.kalshi.com':
                return httpx.Response(429, headers={'Retry-After': '10'})
            return httpx.Response(200, json={})

        with self.connect() as db:
            identities = [insert(db, self.run_id) for _ in range(3)]
            async with transport(handler) as native:
                for _ in identities:
                    await verify(db, native, jobs.claim(db, 'kalshi'))
                _, proof, _ = await native._read('polymarket_us', 'https://gateway.polymarket.us/v1/events',
                                                 now()+timedelta(seconds=2))
                assert proof['status'] == 200
                assert native.requests == dict(kalshi=1, polymarket_us=1)
                assert native.kalshi_counts['availability_book_429'] == 1
            with db.transaction():
                last, middle, first = availability_report._records(db, self.run_id, None)
            request, = first['verification_requests']
            assert 'url' not in request and request['status'] == 429
            assert first['verification_cause'] == 'http_429'
            for row in (middle, last):
                assert row['verification_requests'] == [] and row['verification_cause'] == 'cooldown'
                assert row['cooldown_receipt_id'] == request['receipt_id']
                assert row['cooldown_retry_after'] == '10'
                assert row['sent_at'] is None and row['response_at'] is None

    async def test_kalshi_success_then_ordinary_pause_preserves_both_causes(self):
        def handler(request):
            when = now()
            native._note_throttle('kalshi', '10', when, sent=when, endpoint='milestones',
                                  consumer='dashboard', receipt_id='listing')
            native._note_throttle('kalshi', '3', when, sent=when, endpoint='book',
                                  consumer='dashboard', receipt_id='shorter')
            return response(request)

        with self.connect() as db:
            identity = insert(db, self.run_id)
            async with transport(handler) as native:
                await verify(db, native, jobs.claim(db, 'kalshi'))
                result = lookup(db, identity)['result']
                assert result['stage'] == 'markets' and result['reason'] == 'local_cooldown'
                assert result['cooldown']['receipt_id'] == 'listing'
                request, = result['requests']
                assert request['status'] == 200 and request['endpoint'] == 'book'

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
                failure = native.last_read_failures['polymarket_us_dashboard_events']
                assert failure['reason'] == 'http_429' and failure['receipt_id'] == proof['receipt_id']
                assert 'url' not in failure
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
                paper_control.command(db, 'stop', self.run_id)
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


def combined_row(db, run, at, venue='kalshi'):
    from tests.test_availability_sportsbook import detection

    frozen = dict(detection(at), verification='combined')
    return db.execute("""INSERT INTO availability_observation
        (run_id,selection_id,episode,venue,revision,original,change_reason,deadline)
        VALUES (%s,'a',%s,%s,'receipt',%s,'initial',%s) RETURNING id""",
        (run, uuid4(), venue, Jsonb(frozen), at+timedelta(hours=2))).fetchone()['id']


def live_book(original, sent):
    receipt = dict(requested_at=sent.isoformat(), received_at=now().isoformat(), status=200)
    return dict(original, receipts=[receipt], received_at=receipt['received_at'],
                valid_until=(sent+timedelta(seconds=10)).isoformat(), levels=[dict(price='.50', quantity=50)])


class CombinedChecksTest(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            db.execute('TRUNCATE availability_run CASCADE')
            self.run_id = legacy_control(db, 'start', None)['run_id']

    async def test_exchange_lock_splits_claim_but_not_guarded_event_read(self):
        from tempfile import TemporaryDirectory
        from app.collection import availability_worker as worker
        from app.storage import availability_checks as checks
        from tests.test_availability_sgo import setup

        with self.connect() as db, self.connect() as exchange, TemporaryDirectory() as directory:
            source, args, _ = await setup(Path(directory))
            at = args['starts_at'] - timedelta(hours=2)
            with db.transaction():
                first = combined_row(db, self.run_id, at)
                peer = combined_row(db, self.run_id, at, 'polymarket_us')
                db.execute("""UPDATE availability_observation SET original=jsonb_set(
                    original,'{record,selection,signed_line}','"17/2"') WHERE id=%s""", (peer,))
            with exchange.transaction():
                job = jobs.claim(exchange, 'kalshi')
                assert job['id'] == first
                group = checks.claim_event(db)
                assert [o['id'] for o in group] == [peer]

            # Another event has unrelated work. A new same-event line
            # during transport must also require an independent request.
            other = combined_row(db, self.run_id, at)
            db.execute("""UPDATE availability_observation SET original=jsonb_set(
                original,'{game_link,sgo_event_id}','"another"') WHERE id=%s""", (other,))
            respond = source.transport.fetch.side_effect
            arrivals = []

            async def send(*args):
                arrivals.append(combined_row(db, self.run_id, at))
                return await respond(*args)

            source.transport.fetch.side_effect = send
            async with transport(response) as native:
                await worker.verify_event(db, native, source.service, group)
            source.transport.fetch.assert_awaited_once()
            assert source.ledger.status(source.window_id)['charged'] == 1
            a, b = [lookup(db, key)['result']['sportsbook'] for key in (first, peer)]
            assert a['request_id'] == b['request_id'] and a['status'] == b['status'] == 'confirmed'
            assert {q['line'] for q in a['reference']['required_input_prices']} == {'7.5'}
            assert {q['line'] for q in b['reference']['required_input_prices']} == {'8.5'}
            assert [row['id'] for row in checks.claim_event(db)] == [other]
            assert [row['id'] for row in checks.claim_event(db)] == arrivals
            assert not checks.claim_event(db)

    async def test_dispatch_freeze_excludes_revoked_member_and_preserves_other_venue(self):
        from tempfile import TemporaryDirectory
        from app.collection import availability_worker as worker
        from app.storage import availability_checks as checks
        from tests.test_availability_sgo import setup

        with self.connect() as db, TemporaryDirectory() as directory:
            source, args, _ = await setup(Path(directory))
            at = args['starts_at'] - timedelta(hours=2)
            first = combined_row(db, self.run_id, at)
            group = checks.claim_event(db)
            peer = combined_row(db, self.run_id, at, 'polymarket_us')
            async with transport(response) as native:
                with patch.object(native, 'allowed', side_effect=lambda venue: venue != 'polymarket_us'):
                    await worker.verify_event(db, native, source.service, group)
            assert lookup(db, first)['result']['sportsbook']['status'] == 'confirmed'
            blocked = lookup(db, peer)['result']['sportsbook']
            assert blocked['reason'] == 'source_paused' and not blocked.get('request_id')
            assert not checks.claim_event(db)

    async def test_stop_while_reading_shared_page_keeps_both_claims_terminal(self):
        from tempfile import TemporaryDirectory
        from app.collection import availability_worker as worker
        from app.storage import availability_checks as checks
        from tests.test_availability_sgo import setup

        with self.connect() as db, TemporaryDirectory() as directory:
            source, args, _ = await setup(Path(directory))
            at = args['starts_at'] - timedelta(hours=2)
            first = combined_row(db, self.run_id, at)
            group = checks.claim_event(db)
            peer = combined_row(db, self.run_id, at)
            respond = source.transport.fetch.side_effect

            async def stop(*args):
                paper_control.command(db, 'stop', self.run_id)
                return await respond(*args)

            source.transport.fetch.side_effect = stop
            async with transport(response) as native:
                await worker.verify_event(db, native, source.service, group)
            source.transport.fetch.assert_awaited_once()
            assert source.ledger.status(source.window_id)['charged'] == 1
            for key in (first, peer):
                row = lookup(db, key)
                assert row['disposition'] == 'stopped' and row['result']['reason'] == 'owner_stop'
                assert row['result']['sportsbook']['request_id']
            assert not checks.claim_event(db)

    async def test_cancel_during_transport_does_not_charge_excluded_or_expired_peers(self):
        from tempfile import TemporaryDirectory
        from app.collection import availability_worker as worker
        from app.storage import availability_checks as checks
        from tests.test_availability_sgo import setup

        with self.connect() as db, TemporaryDirectory() as directory:
            source, args, _ = await setup(Path(directory))
            at = args['starts_at'] - timedelta(hours=2)
            first = combined_row(db, self.run_id, at)
            expired = combined_row(db, self.run_id, at)
            db.execute("UPDATE availability_observation SET committed_at=now()-interval '6 seconds' WHERE id=%s",
                       (expired,))
            group = checks.claim_event(db)
            peer = combined_row(db, self.run_id, at, 'polymarket_us')
            source.transport.fetch.side_effect = asyncio.CancelledError()
            async with transport(response) as native:
                with patch.object(native, 'allowed', side_effect=lambda venue: venue != 'polymarket_us'), \
                        self.assertRaises(asyncio.CancelledError):
                    await worker.verify_event(db, native, source.service, group)
            sent = lookup(db, first)['result']['sportsbook']
            assert sent['request_id'] and sent['credits'] is None
            assert source.ledger.status(source.window_id)['interrupted'] == 1
            for key, reason in ((peer, 'source_paused'), (expired, 'dispatch_late')):
                blocked = lookup(db, key)['result']['sportsbook']
                assert blocked['reason'] == reason and blocked['credits'] == 0 and not blocked.get('request_id')
            assert not checks.claim_event(db)

    async def test_cancel_during_final_claim_records_every_member_and_releases_unsent_credit(self):
        from tempfile import TemporaryDirectory
        from app.collection import availability_worker as worker
        from app.storage import availability_checks as checks
        from tests.test_availability_sgo import setup

        with self.connect() as db, TemporaryDirectory() as directory:
            source, args, _ = await setup(Path(directory))
            at = args['starts_at'] - timedelta(hours=2)
            first = combined_row(db, self.run_id, at)
            group = checks.claim_event(db)
            peer = combined_row(db, self.run_id, at)
            claim = checks.claim_event

            def cancel_after_claim(db, *, extend):
                claim(db, extend=extend)
                raise asyncio.CancelledError()

            async with transport(response) as native:
                with patch.object(checks, 'claim_event', cancel_after_claim), self.assertRaises(asyncio.CancelledError):
                    await worker.verify_event(db, native, source.service, group)
            source.transport.fetch.assert_not_awaited()
            status = source.ledger.status(source.window_id)
            assert status['charged'] == status['held'] == 0
            for key in (first, peer):
                saved = lookup(db, key)['result']['sportsbook']
                assert saved['reason'] == 'collector_interrupted' and saved['credits'] == 0
            assert not checks.claim_event(db)

    async def test_parallel_listeners_persist_independent_results_before_combining(self):
        from dataclasses import replace
        from app.collection import availability_worker as worker
        from tests.test_availability_sportsbook import fresh_page

        started = asyncio.Event()
        release = asyncio.Event()
        sent = []

        async def fetch(service, *, allowed, starts_at, **kwargs):
            assert not await allowed()
            sent.append(now().isoformat())
            started.set()
            await release.wait()
            prices = {'fanduel': ('-128', '-113'), 'draftkings': ('-155', '+155')}
            page = fresh_page(now(), kickoff=datetime.fromisoformat(starts_at), prices=prices)
            return dict(request_id='one', credits=1), replace(page, request_started_at=sent[0])

        async def exchange(original, *, trigger_at, get):
            await started.wait()
            return live_book(original, now())

        with self.connect() as db, patch.object(worker.availability_sgo, 'fetch', fetch), \
                patch.dict(worker.READERS, kalshi=exchange), patch.object(availability, 'current_reference',
                side_effect=AssertionError('stored reference reused')):
            identity = combined_row(db, self.run_id, now())
            async with transport(response) as native, asyncio.timeout(8):
                owner = AvailabilityWorker(native, connector=self.connect, service=object())
                owner.start()
                try:
                    while 'exchange' not in (lookup(db, identity)['result'] or {}):
                        await asyncio.sleep(.01)
                    partial = lookup(db, identity)
                    assert partial['disposition'] == 'checking' and partial['persisted_at'] is None
                    assert partial['result']['exchange']['disposition'] == 'confirmed', partial
                    release.set()
                    while not (row := lookup(db, identity))['persisted_at']:
                        await asyncio.sleep(.01)
                finally:
                    release.set()
                    await owner.close()
            assert row['disposition'] == 'edge_below_threshold', row
            assert row['original'] == partial['original'] and len(sent) == 1
            result = row['result']
            assert result['exchange'] == partial['result']['exchange']
            assert result['sportsbook']['status'] == 'confirmed'
            assert result['sportsbook']['price_change'] == 'changed'
            assert result['timely'] and not result['edge_survives']

    async def test_one_get_per_committed_event_and_no_second_chance(self):
        from dataclasses import replace
        from app.collection import availability_worker as worker
        from app.storage import availability_checks as checks
        from tests.test_availability_sportsbook import fresh_page

        at = now()
        calls = []

        async def fetch(service, *, allowed, **kwargs):
            assert not await allowed()
            sent = now()
            if not calls:
                calls.append(combined_row(db, self.run_id, at))
                page = fresh_page(now(), kickoff=at+timedelta(hours=2))
                return dict(request_id='one', credits=1), replace(page, request_started_at=sent.isoformat())
            calls.append(None)
            return dict(credits=0, reason='sgo_verification_daily_budget'), None

        with self.connect() as db, patch.object(worker.availability_sgo, 'fetch', fetch):
            first = combined_row(db, self.run_id, at)
            peer = combined_row(db, self.run_id, at, 'polymarket_us')
            async with transport(response) as native:
                await worker.verify_event(db, native, None, checks.claim_event(db))
                for key in (first, peer):
                    row = lookup(db, key)
                    assert row['disposition'] == 'pending'
                    assert row['result']['sportsbook']['request_id'] == 'one'
                    assert row['result']['sportsbook']['price_change'] == 'unchanged'
                assert lookup(db, calls[0])['result'] is None
                await worker.verify_event(db, native, None, checks.claim_event(db))
                assert not checks.claim_event(db) and len(calls) == 2
            for key, outcome in ((first, 'confirmed'), (calls[0], 'inconclusive')):
                job = jobs.claim(db, 'kalshi')
                book = live_book(job['original']['book'], now())
                jobs.finish(db, job, jobs.compare(db, job, book), book['receipts'])
                row = lookup(db, key)
                assert row['disposition'] == outcome, row
                assert row['result']['exchange']['disposition'] == 'confirmed'
                assert row['sent_at'] < row['persisted_at']
                checks.save(db, job, 'sportsbook', dict(status='confirmed'))
                assert lookup(db, key) == row
            assert row['result']['reason'] == 'sgo_verification_daily_budget'

    async def test_expiration_restart_and_stop_keep_independent_evidence(self):
        from app.collection import availability_worker as worker
        from app.storage import availability_checks as checks

        with self.connect() as db, patch.object(worker.availability_sgo, 'fetch') as fetch:
            first = combined_row(db, self.run_id, now())
            db.execute("UPDATE availability_observation SET committed_at=now()-interval '6 seconds'")
            async with transport(response) as native:
                await worker.verify_event(db, native, None, checks.claim_event(db))
            fetch.assert_not_awaited()
            jobs.maintain(db)
            row = lookup(db, first)
            assert row['disposition'] == 'late' and not row['result']['sportsbook']['timely']
            second = combined_row(db, self.run_id, now())
            checks.claim_event(db)
            job = jobs.claim(db, 'kalshi')
            jobs.finish(db, job, worker.unknown('timeout'), [])
            db.execute("UPDATE availability_observation SET claimed_at=now()-interval '1 minute'")
            jobs.maintain(db)
            assert not checks.claim_event(db)
            row = lookup(db, second)
            assert row['disposition'] == 'interrupted' and row['result']['exchange']['reason'] == 'timeout'
            third = combined_row(db, self.run_id, now())
            job, = checks.claim_event(db)
            checks.save(db, job, 'sportsbook', dict(status='unverified', reason='sgo_timeout'))
            claimed = jobs.claim(db, 'kalshi')
            paper_control.command(db, 'stop', self.run_id)
            jobs.finish(db, claimed, worker.unknown('stopped'), [])
            row = lookup(db, third)
            assert row['disposition'] == 'stopped' and row['result']['reason'] == 'owner_stop'
            assert row['result']['sportsbook']['reason'] == 'sgo_timeout'
            assert row['result']['exchange']['reason'] == 'stopped'

    async def test_real_guarded_provider_and_saved_export_agree(self):
        from tempfile import TemporaryDirectory
        from app.collection import availability_worker as worker
        from app.storage import availability_checks as checks
        from app.research import availability_report
        from tests.test_availability_sgo import setup

        with self.connect() as db, TemporaryDirectory() as directory:
            source, args, _ = await setup(Path(directory))
            identity = combined_row(db, self.run_id, args['starts_at']-timedelta(hours=2))
            job = jobs.claim(db, 'kalshi')
            book = live_book(job['original']['book'], now())
            jobs.finish(db, job, jobs.compare(db, job, book), book['receipts'])
            async with transport(response) as native:
                await worker.verify_event(db, native, source.service, checks.claim_event(db))
            row = lookup(db, identity)
            assert row['disposition'] == 'confirmed', row
            with db.transaction():
                exported, = availability_report._records(db, self.run_id, None, export=True)
            assert exported['sportsbook_request_id'] == row['result']['sportsbook']['request_id']
            assert exported['sportsbook_credits'] == 1 and exported['sportsbook_price_change'] == 'unchanged'
            assert exported['checked_input_prices'] == row['result']['sportsbook']['reference']['required_input_prices']
            assert exported['checked_modeled_net_ev'] == row['result']['liquidity']['modeled_net_ev']
            assert exported['checked_modeled_net_ev_pct'] == '6.78'

    async def test_crossing_cutoff_during_pricing_cannot_save_a_combined_pass(self):
        import time
        from app.storage import availability_checks as checks

        with self.connect() as db:
            identity = combined_row(db, self.run_id, now())
            job = jobs.claim(db, 'kalshi')
            checks.save(db, job, 'sportsbook', dict(status='confirmed', reference=dict(probability='.54')))
            book = live_book(job['original']['book'], now())
            decision = jobs.compare(db, job, book)
            original = checks._verdict

            def delay(*args):
                result = original(*args)
                assert result['disposition'] == 'confirmed'
                time.sleep(.3)
                return result

            with patch.object(checks, '_verdict', delay):
                job['committed_at'] = now()-timedelta(seconds=4.8)
                jobs.finish(db, job, decision, book['receipts'])
            row = lookup(db, identity)
            result = row['result']
            assert row['disposition'] == result['disposition'] == 'late'
            assert not result['timely'] and result['edge_survives'] is None
            assert result['reason'] == 'exchange_late' and result['exchange']['disposition'] == 'confirmed'

    async def test_shutdown_keeps_unsettled_attempt_and_does_not_resend(self):
        from app.collection import availability_worker as worker
        from app.storage import availability_checks as checks

        evidence = dict(request_id='interrupted', credits=None, status='unverified', requested_at=now().isoformat())
        with self.connect() as db, patch.object(worker.availability_sgo, 'fetch',
                side_effect=worker.availability_sgo.Interrupted(evidence)):
            identity = combined_row(db, self.run_id, now())
            async with transport(response) as native:
                with self.assertRaises(asyncio.CancelledError):
                    await worker.verify_event(db, native, None, checks.claim_event(db))
            assert not checks.claim_event(db)
            saved = lookup(db, identity)['result']['sportsbook']
            assert saved['request_id'] == 'interrupted' and saved['credits'] is None
            assert saved['reason'] == 'collector_interrupted'

    async def test_cancel_pricing_retains_one_paid_request_without_rewriting_first_result(self):
        from app.collection import availability_worker as worker
        from app.storage import availability_checks as checks

        proof = dict(request_id='settled', credits=1, status='received', requested_at=now().isoformat())
        priced = dict(proof, status='unverified', reason='reference_line_missing')
        with self.connect() as db, patch.object(worker.availability_sgo, 'fetch', return_value=(proof, object())), \
                patch.object(worker.availability_sportsbook, 'verify', side_effect=[priced, asyncio.CancelledError()]):
            at = now()
            first, second = [combined_row(db, self.run_id, at) for _ in range(2)]
            async with transport(response) as native:
                with self.assertRaises(asyncio.CancelledError):
                    await worker.verify_event(db, native, None, checks.claim_event(db))
            assert not checks.claim_event(db)
            before, after = [lookup(db, i)['result']['sportsbook'] for i in (first, second)]
            assert before['reason'] == 'reference_line_missing'
            assert after['reason'] == 'collector_interrupted' and after['status'] == 'unverified'
            assert before['request_id'] == after['request_id'] == 'settled'
            assert before['credits'] == after['credits'] == 1
