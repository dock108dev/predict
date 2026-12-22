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
