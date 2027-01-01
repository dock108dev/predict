"""Replay an ordinary two-event Monitor response through the collection worker."""

import asyncio
from collections import deque
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from math import ceil
import os
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import sleep
from unittest import skipUnless
from unittest.mock import AsyncMock, patch

from app.collection import activity_mode, original_receipts
from app.collection.activity_collector import ActivityCollector, ModeStore
from app.collection.current_database import DatabaseIngressSink, DatabasePipeline
from app.collection.current_policy import DEFAULT
from app.collection.current_service import CurrentService
from app.collection.native_trading import (
    NativeTrading, SGO_MONITOR_ADMISSION_PENDING,
)
from app.collection.runtime_status import RuntimeState
from app.collection.sportsgameodds_transport import PageResponse
from app.collection.sportsgameodds_worker import SportsGameOddsWorker
from app.dashboard.current_state import CurrentStore
from app.storage import native_trading as native_storage, pregame_cohorts
from app.storage.current_rows import contract_id
from app.storage.native_trading_sgo_publication import REFERENCE_BATCH, drain_references, queue_page
from app.storage.sportsgameodds_reference import prepare_page
from app.storage.store import stamp
from tests.latest_board_fixture import LatestBoardFixture, SOCKET
from tests import test_sgo_delivery_sql


LEAGUE = 'NCAAB'
HOME_SPREAD = 'points-home-game-sp-home'
SLOW_WITNESS = 'bd68ede960944e0d4480eb7502a01b2eacac3f9f17a74c2eb61c1709c1bbb378'
BOOKS = ('kalshi', 'polymarket', 'novig', 'prophetexchange', 'fanduel', 'draftkings',
         'betmgm', 'caesars', 'betonline', 'williamhill')
HTTP_SECONDS = .25
NATIVE_CADENCE_SECONDS = 2
PAGE_TURNS = ('confirmation', 'price_change', 'withdrawal', 'recovery') * 3


def clock():
    return datetime.now(timezone.utc)


def elapsed(start, end):
    return (stamp(end) - stamp(start)).total_seconds()


def authored_events(at):
    """Replay two event frames with the former alias still present in the raw response."""
    events = []
    for index, teams in enumerate((('Georgia State Panthers', 'Norfolk State'),
                                   ('High Point Panthers', 'Saint Louis Billikens'))):
        event = dict(eventID=f'monitor-admission-{index}', leagueID=LEAGUE,
                     status=dict(startsAt=(at + timedelta(hours=2, minutes=index*15)).isoformat(),
                                 started=False, live=False), odds={})
        event['teams'] = {side: dict(teamID=f'{index}-{side}', names=dict(long=name))
                          for side, name in zip(('home', 'away'), teams, strict=True)}
        for family, sides in (('ml', ('home', 'away')), ('sp', ('home', 'away')), ('ou', ('over', 'under'))):
            def odd_id(side):
                entity = 'all' if family == 'ou' else side
                return f'points-{entity}-game-{family}-{side}'

            for side, opposite in zip(sides, reversed(sides), strict=True):
                quote = dict(available=True, odds='-110', lastUpdatedAt=(at-timedelta(seconds=2)).isoformat())
                if family == 'sp':
                    quote['spread'] = '-1.5' if side == 'home' else '1.5'
                if family == 'ou':
                    quote['overUnder'] = '145.5'
                books = BOOKS[:-1] if family == 'ml' else BOOKS
                event['odds'][odd_id(side)] = dict(oddID=odd_id(side), opposingOddID=odd_id(opposite),
                    periodID='game', statID='points', statEntityID='all' if family == 'ou' else side,
                    betTypeID=family, sideID=side, byBookmaker={book: quote.copy() for book in books})
        events.append(event)
    return events


def full_slate_pages(at):
    """Exactly 4,404 source inputs covering three main families over 63 games."""
    from app.collection.native_reference_refresh import MANUAL_EVENT_BATCH

    events = []
    source = authored_events(at)
    for index in range(63):
        event = deepcopy(source[index % len(source)])
        event['eventID'] = f'full-{index:02}'
        event['status']['startsAt'] = (at+timedelta(hours=5, minutes=index)).isoformat()
        for odd in event['odds'].values():
            books = odd['byBookmaker']
            del books['polymarket']
            for name in ('betrivers', 'hardrockbet', 'bovada'):
                books[name] = books['fanduel'].copy()
            if index == 62:
                del books['bovada']
        events.append(event)
    pages = [events[i:i+MANUAL_EVENT_BATCH] for i in range(0, len(events), MANUAL_EVENT_BATCH)]
    return pages


class PageTransport:
    def __init__(self):
        self.bodies = deque()
        self.receipts = []
        self.started = asyncio.Event()

    async def fetch(self, params, key):
        assert key == 'monitor-fixture' and (params.get('leagueID') == LEAGUE or params.get('eventIDs'))
        body = self.bodies.popleft()
        started = clock()
        self.started.set()
        await asyncio.sleep(HTTP_SECONDS)
        received = clock()
        self.receipts.append(dict(params=dict(params), receipt_sha256=sha256(body).hexdigest(),
                                  transport_started_at=started.isoformat(), received_at=received.isoformat(),
                                  charged_objects=max(1, len(json.loads(body)['data']))))
        return PageResponse(200, body, received.isoformat(), None, http_seconds=elapsed(started, received))

    async def close(self):
        pass


@skipUnless(SOCKET, 'Explicit disposable PostgreSQL lane required')
class SgoMonitorAdmissionSQL(LatestBoardFixture):
    async def asyncSetUp(self):
        root = TemporaryDirectory(prefix='predict-monitor-replay-')
        self.addCleanup(root.cleanup)
        self.directory = Path(root.name)
        config = dict(DEFAULT, aggregate_provider='sportsgameodds', aggregate_enabled=True,
                      sports=[LEAGUE], families=['moneyline', 'spread', 'total'], live_enabled=False)
        self.service = CurrentService(config, directory=self.directory, database_mode=True)
        self.service.dispatch = True
        store = CurrentStore(self.service)
        self.service.store = store
        self.service.sink = DatabaseIngressSink(store, self.service.config)
        self.addCleanup(self.service.sink.close)
        self.addAsyncCleanup(store.close)
        for module in ('app.collection.current_database', 'app.collection.activity_mode', 'app.storage.store'):
            self.enterContext(patch(f'{module}.connect', side_effect=self.connect_with_runtime_limits))
        from app.collection.background_work import BackgroundWork

        self.enterContext(patch('app.collection.background_work.BACKGROUND',
                                BackgroundWork(sampler=lambda:64*1024*1024)))
        with self.connect() as db:
            # These tests share a disposable class database and repeat the
            # same authored source IDs with fresh receipt and kickoff clocks.
            db.execute('TRUNCATE current_event CASCADE')
            db.execute('TRUNCATE native_trading_offer,native_trading_book_summary,'
                       'native_trading_snapshot,native_trading_sgo_game,native_trading_reference_pending')
            db.execute("DELETE FROM sgo_event_evidence WHERE kind='frame'")
            db.execute('DELETE FROM sgo_quote_revision')
            db.execute('TRUNCATE sgo_line_presence')
        self.state = RuntimeState(self.connect)
        self.state.write(self.service)
        self.service.database = DatabasePipeline(self.service)
        await self.service.database.start()
        self.addAsyncCleanup(self.service.database.close)

    def connect_with_runtime_limits(self):
        db = self.connect()
        db.execute("SET statement_timeout='30s'; SET lock_timeout='5s'")
        return db

    def fill_archive(self, root):
        with original_receipts.writable(root) as db:
            db.executemany('INSERT INTO receipt VALUES (?,?,?,?)',
                           ((f'fixture-{i}', f'{i:064x}', clock().isoformat(), '{}')
                            for i in range(original_receipts.MAX_RECEIPTS)))

    async def monitor_fixture(self, *, full_archive=False):
        transport = PageTransport()
        at = clock()
        # Start a real Monitor slot at the fixture clock. The held-lock tests
        # must exercise recovery in the same slot regardless of runner time.
        interval = activity_mode.DEFAULT_SETTINGS['monitor_interval_seconds']
        activity_mode.patch(settings={'monitor_phase_seconds': int(at.timestamp()) % interval},
                            at=at, connector=self.connect_with_runtime_limits)
        reset_at = at + timedelta(days=1)

        async def usage(_):
            return dict(at=clock(), tier='fixture', limit=100_000,
                        used=100 + sum(receipt['charged_objects'] for receipt in transport.receipts),
                        requests_per_minute=60, reset_at=reset_at)

        worker = SportsGameOddsWorker(self.service, key_loader=lambda: 'monitor-fixture', usage_reader=usage,
            transport=transport, ledger_path=self.directory/'objects.sqlite3', study_path=self.directory/'study.sqlite3')
        self.addAsyncCleanup(worker.close)
        if full_archive:
            self.fill_archive(worker.original_response_root)
        await worker.initialize()
        monitor = ActivityCollector(worker, store=ModeStore(self.connect_with_runtime_limits))
        monitor.initialized = True
        return worker, transport, monitor

    def monitor_facts(self):
        with self.connect() as db:
            return tuple(list(db.execute(query)) for query in (
                'SELECT event_id,facts FROM current_sgo_event_frame ORDER BY event_id',
                'SELECT id,facts FROM current_sgo_reference ORDER BY id',
                'SELECT id,snapshot_id,net_ev FROM native_trading_offer ORDER BY id',
                'SELECT * FROM native_trading_reference_pending ORDER BY event_id',
            ))

    async def test_restart_releases_healthy_source_without_refreshing_quote_clocks(self):
        from app.storage.native_trading_dashboard import _reference_health, dashboard

        worker, transport, monitor = await self.monitor_fixture()
        status = await monitor.status()
        job = await monitor.new_job('monitor', status)
        params = worker.params(league=LEAGUE, starts_after=job['run']['scope_start_at'])
        transport.bodies.append(json.dumps(dict(success=True, data=authored_events(clock()))).encode())
        await monitor.dispatch(job, dict(params, startsBefore=job['run']['scope_end_at']), status)
        before = self.monitor_facts()
        self.assertTrue(before[1])

        def interrupted():
            with self.connect() as db:
                at = clock()
                interrupted = _reference_health(db, at)['interrupted']
                for view in ('ranked', 'upcoming'):
                    empty = dashboard(db, at=at, until=at+timedelta(hours=1), view=view,
                                      worktable=view == 'upcoming', include_schedule=False)
                    self.assertFalse(empty['rows'])
                    self.assertEqual(empty['availability']['reference_interrupted'], interrupted)
                return interrupted

        async def startup(**changes):
            await worker.state('connecting', 'sgo_connecting', 'Initializing')
            self.assertTrue(interrupted())
            worker.metrics['retained_schedule_events'] = 2
            plan = dict(reason=None, available=2, working_objects_per_day=2400)
            plan.update(changes)
            await worker.publish_ordinary_plan_status(plan)

        await startup()
        self.assertFalse(interrupted())
        self.assertEqual(worker.metrics['reason_code'], 'sgo_schedule_resumed')
        await startup()
        self.assertFalse(interrupted())
        await startup(available=0, reason='sgo_account_reservation_pending')
        self.assertTrue(interrupted())
        available = dict(reason=None, available=2, working_objects_per_day=2400)
        await worker.publish_ordinary_plan_status(available)
        self.assertFalse(interrupted())
        await startup(available=0, reason='sgo_provider_rate_limited')
        await worker.publish_ordinary_plan_status(available)
        self.assertTrue(interrupted())
        for state, code in [('unavailable', 'sgo_scan_interrupted'), ('stopped', 'aggregate_paused'),
                            ('budget_delayed', 'sgo_provider_rate_limited')]:
            await worker.state(state, code, 'Interrupted before restart')
            await startup()
            self.assertTrue(interrupted())
        self.assertEqual(len(transport.receipts), 1)
        self.assertEqual(self.monitor_facts(), before)

    async def test_malformed_alternates_isolated_then_recover_with_deep_ladder(self):
        from app.collection.native_reference_refresh import NativeReferenceRefresh
        from app.collection.sportsgameodds_worker import retained_schedule
        from app.storage.availability import rejected
        from app.storage.native_trading_dashboard import _reference_health

        worker, transport, monitor = await self.monitor_fixture()
        status = await monitor.status()
        healthy, target = authored_events(clock())
        target_id = target['eventID']
        job = await monitor.new_job('monitor', status)
        params = worker.params(league=LEAGUE, starts_after=job['run']['scope_start_at'])
        transport.bodies.append(json.dumps(dict(success=True, data=[healthy, target])).encode())
        await monitor.dispatch(job, dict(params, startsBefore=job['run']['scope_end_at']), status)

        # A replacement worker polls from committed frames, without a new discovery page.
        worker.events, _ = retained_schedule([LEAGUE], clock(), worker.max_events)
        prior = worker.events[target_id]['received_at']

        def check_scope(blocked):
            with self.connect() as db:
                health = _reference_health(db, clock())
            self.assertFalse(health['interrupted'])
            for event in (healthy, target):
                key = event['eventID']
                original = dict(game_link=dict(sgo_event_id=key),
                                row=dict(reference_checked_at=worker.events[key]['received_at']))
                self.assertEqual(bool(rejected(health, original)), blocked and key == target_id)

        bad = deepcopy(target)
        for odd in bad['odds'].values():
            if odd['betTypeID'] == 'ou':
                book = odd['byBookmaker']['fanduel']
                odd['byBookmaker']['hardrockbet'] = dict(book, altLines=[None])
        for odd in target['odds'].values():
            if odd['betTypeID'] == 'ou':
                book = odd['byBookmaker']['fanduel']
                odd['byBookmaker']['hardrockbet'] = dict(book, altLines=[
                    dict(book, overUnder=str(i + .5)) for i in range(101)])
        transport.bodies.extend(json.dumps(dict(success=True, data=[row])).encode()
                                for row in (bad, healthy, target))
        before = self.monitor_facts()
        self.assertTrue(before[1])
        lane = NativeReferenceRefresh(worker)
        lane.due_at = clock()
        self.assertTrue(await lane._refresh_turn([target_id], True, None, clock()))
        self.assertEqual(before, self.monitor_facts())
        check_scope(True)
        self.assertEqual(worker.quote_lane['rejected_events'][target_id]['reason'], 'alternate_shape')
        self.assertEqual(len(transport.receipts), 2)
        self.assertEqual(worker.ledger.status(worker.window_id)['interrupted'], 1)
        self.assertEqual(lane.plan(clock(), None), ([], False))
        # The empty plan cleared due_at. The next direct fixture turn supplies its own clock.
        lane.due_at = clock()
        # A later success for another game cannot clear the rejection.
        self.assertTrue(await lane._refresh_turn([healthy['eventID']], True, None, clock()))
        self.assertEqual(worker.events[target_id]['received_at'], prior)
        check_scope(True)
        self.assertTrue(await lane._refresh_turn([target_id], True, None, clock()))
        self.assertGreater(stamp(worker.events[target_id]['received_at']), stamp(prior))
        check_scope(False)
        self.assertNotIn(target_id, worker.quote_lane.get('rejected_events', {}))
        self.assertEqual({row['event_id'] for row in self.monitor_facts()[0]}, {target_id, healthy['eventID']})
        accounting = worker.ledger.status(worker.window_id)
        self.assertEqual((len(transport.receipts), accounting['charged'], accounting['interrupted']), (4,4,1))

    async def test_manual_exact_refresh_retains_one_paid_receipt_and_reference_commit(self):
        from app.collection.native_reference_refresh import NativeReferenceRefresh

        worker, transport, monitor = await self.monitor_fixture()
        status = await monitor.status()
        event = authored_events(clock())[0]
        event_id = event['eventID']
        worker.events[event_id] = dict(event_id=event_id, league=LEAGUE, phase='pregame',
                                       starts_at=event['status']['startsAt'], received_at=clock().isoformat())
        worker.metrics['dashboard_reference_refresh'] = dict(due_at=(clock()-timedelta(minutes=26)).isoformat())
        lane = NativeReferenceRefresh(worker)
        lane.next_scan = clock()+timedelta(minutes=2)
        body = json.dumps(dict(data=[event], success=True)).encode()
        transport.bodies.append(body)

        requested = worker.queue_manual_reference_refresh()
        self.assertEqual(len(transport.receipts), 0)
        prove = worker._manual_reference_commit_proof
        with patch('app.storage.receipt_audit._has_room', return_value=False), \
                patch.object(worker, '_manual_reference_commit_proof', wraps=prove) as checked:
            self.assertTrue(await lane(status))
        self.assertEqual([r['params']['eventIDs'] for r in transport.receipts], [event_id])
        result = worker.metrics['manual_reference_refresh']
        trace = worker.metrics['recent_page_clocks'][-1]
        self.assertEqual((result['id'],result['state'],result['committed_events']), (requested['id'],'complete',1))
        self.assertEqual(result['planned_events'], 1)
        self.assertEqual(result['pages'][0]['confirmed_families'][event_id], ['moneyline','spread','total'])
        batch, timings, received = checked.call_args.args
        self.assertEqual(len(batch['proof_ids']), trace['reference_rows'])
        self.assertNotIn('proof_ids', result['pages'][0])
        recovery = dict(batch)
        del recovery['proof_ids']
        self.assertEqual(prove(recovery, timings, received), result['pages'][0]['confirmed_families'])
        self.assertEqual(prove(dict(batch, proof_ids=[]), timings, received), {})
        self.assertEqual(prove(batch, dict(timings, receipt_sha256='0' * 64), received), {})
        self.assertEqual(trace['manual_request_id'], requested['id'])
        self.assertEqual(worker.quote_lane['manual_request_id'], requested['id'])
        self.assertIsNone(worker.quote_lane['scheduled_due_at'])
        self.assertEqual(result['sql_committed_at'], trace['sql_committed_at'])
        for key in ('attempt_id', 'request_started_at', 'http_seconds', 'reference_rows'):
            self.assertEqual(result[key], trace[key])
        self.assertEqual(result['receipt_sha256'], sha256(body).hexdigest())
        self.assertLessEqual(stamp(result['received_at']), stamp(result['sql_committed_at']))
        with self.connect() as db:
            evidence = db.execute("""SELECT details->'reference_evidence' AS evidence FROM market_pull
                WHERE pull_id=%s""", (result['pull_id'],)).fetchone()['evidence']
            self.assertEqual(evidence['attempt_id'], result['attempt_id'])
            self.assertEqual(sorted(evidence['events'][event_id]['families']), ['moneyline','spread','total'])
            self.assertFalse(db.execute('SELECT 1 FROM receipt_audit_item WHERE receipt_id=%s',
                                        ('sgo:'+result['attempt_id'],)).fetchone())
            accepted, = db.execute('SELECT receipt_sha256,membership FROM market_pull_receipt WHERE pull_id=%s',
                                   (result['pull_id'],)).fetchall()
            source = db.execute('''SELECT event_id,checked_receipt_sha256,
                    checked_order=EXTRACT(EPOCH FROM %s::timestamptz) AS exact_receipt_clock
                FROM public.sgo_quote_revision WHERE (id,revision)=(%s,%s) AND is_current''',
                (result['received_at'], worker.quote_lane['latest_quote_id'], worker.quote_lane['latest_revision'])).fetchone()
        self.assertEqual(accepted['receipt_sha256'], result['receipt_sha256'])
        self.assertEqual(accepted['membership']['event_ids'], [event_id])
        self.assertEqual(source['event_id'], event_id)
        self.assertEqual(source['checked_receipt_sha256'], result['receipt_sha256'])
        self.assertTrue(source['exact_receipt_clock'])
        accounting = worker.ledger.status(worker.window_id)
        self.assertEqual((accounting['charged'], accounting['held']), (1,0))

    async def test_manual_returned_game_without_available_quotes_retains_its_disposition(self):
        from app.collection.native_reference_refresh import NativeReferenceRefresh

        worker, transport, monitor = await self.monitor_fixture()
        status = await monitor.status()
        events = authored_events(clock())
        available, closed = [event['eventID'] for event in events]
        for event in events:
            key = event['eventID']
            worker.events[key] = dict(event_id=key, league=LEAGUE, phase='pregame',
                                      starts_at=event['status']['startsAt'], received_at=clock().isoformat())
        for odd in events[1]['odds'].values():
            for quote in odd['byBookmaker'].values():
                quote['available'] = False
        transport.bodies.append(json.dumps(dict(success=True, data=events)).encode())
        lane = NativeReferenceRefresh(worker)
        worker.queue_manual_reference_refresh()
        self.assertTrue(await lane(status))
        sweep = worker.metrics['manual_reference_refresh']
        self.assertEqual((sweep['state'], sweep['returned_events'], sweep['committed_events'],
                          sweep['missing_events']), ('partial', 2, 1, 0))
        page, = sweep['pages']
        self.assertEqual(page['returned_event_ids'], [available, closed])
        self.assertEqual(page['confirmed_families'], {available: ['moneyline', 'spread', 'total']})
        self.assertEqual((len(transport.receipts), sweep['charged_objects']), (1, 2))
        with self.connect() as db:
            saved, = db.execute("""SELECT p.details->'reference_evidence' AS evidence, r.membership
                FROM market_pull p JOIN market_pull_receipt r USING(pull_id)
                WHERE p.pull_id=%s AND r.attempt_id=%s""", (page['pull_id'], page['attempt_id'])).fetchall()
        self.assertEqual(saved['membership']['event_ids'], [available, closed])
        self.assertEqual(saved['evidence']['attempt_id'], page['attempt_id'])
        unavailable = saved['evidence']['events'][closed]
        self.assertEqual(unavailable['families'], [])
        requested_books = set(transport.receipts[0]['params']['bookmakerID'].split(','))
        self.assertEqual(unavailable['counts'], {'withdrawn': sum(
            len(requested_books.intersection(odd['byBookmaker'])) for odd in events[1]['odds'].values())})

    async def test_monitor_rejects_paid_window_violations_before_admission(self):
        worker, transport, monitor = await self.monitor_fixture()
        charged = 0
        for mixed in (False, True):
            with self.subTest(mixed=mixed):
                status = await monitor.status()
                job = monitor.monitor = await monitor.new_job('monitor', status)
                monitor.retry_at = None
                run = job['run']
                boundary = authored_events(clock())
                for index, key in enumerate(('scope_start_at', 'scope_end_at')):
                    boundary[index]['eventID'] = f'boundary-{mixed}-{index}'
                    boundary[index]['status']['startsAt'] = run[key]
                transport.bodies.append(json.dumps(dict(data=boundary, success=True, nextCursor='valid-cursor')).encode())
                await monitor.tick()
                charged += 2
                first = worker.metrics['recent_page_clocks'][-1]
                expected_members = {event['eventID'] for event in boundary}
                self.assertEqual(job['seen'], expected_members)
                self.assertEqual(job['traversal'].next_cursor, 'valid-cursor')
                self.assertEqual(first['state'], 'complete')
                self.assertEqual(first['admission_state'], 'committed')

                before = self.monitor_facts()
                # The lower boundary is a valid run member. Its already-started
                # quotes follow the normal pregame cutoff. The upper boundary
                # publishes both the event and its reference rows.
                self.assertIn(boundary[1]['eventID'], {row['event_id'] for row in before[0]})
                self.assertIn(boundary[1]['eventID'], {row['facts']['event_id'] for row in before[1]})
                schedule = worker.events.copy()
                outside = authored_events(clock())
                outside[0]['eventID'] = f'outside-{mixed}'
                outside[0]['status']['startsAt'] = (stamp(run['scope_end_at']) + timedelta(seconds=1)).isoformat()
                rejected = outside if mixed else outside[:1]
                body = json.dumps(dict(data=rejected, success=True, nextCursor='reject-cursor')).encode()
                digest = sha256(body).hexdigest()
                transport.bodies.append(body)
                with patch('app.storage.native_trading_sgo_publication.queue_page', wraps=queue_page) as publish_work:
                    await monitor.tick()
                    publish_work.assert_not_called()
                charged += len(rejected)

                self.assertIsNone(monitor.monitor)
                self.assertEqual(job['seen'], expected_members)
                self.assertEqual(job['traversal'].next_cursor, 'valid-cursor')
                self.assertEqual(worker.events, schedule)
                self.assertEqual(self.monitor_facts(), before)
                trace = worker.metrics['recent_page_clocks'][-1]
                self.assertEqual(trace['state'], 'scope_rejected')
                self.assertEqual(trace['receipt_sha256'], digest)
                self.assertEqual(trace['pull_id'], first['pull_id'])
                ledger = worker.ledger.status(worker.window_id)
                self.assertEqual((ledger['charged'], ledger['held']), (charged, 0))
                self.assertEqual(original_receipts.read_by_digest(digest, root=worker.original_response_root), body)
                with self.connect() as db:
                    pull = db.execute('SELECT state,details FROM market_pull WHERE pull_id=%s', (trace['pull_id'],)).fetchone()
                    accepted = list(db.execute('SELECT attempt_id,receipt_sha256,membership FROM market_pull_receipt WHERE pull_id=%s',
                                               (trace['pull_id'],)))
                    activity = db.execute('SELECT state,reason,event_count,progress FROM activity_collection_run WHERE id=%s',
                                          (run['id'],)).fetchone()
                self.assertEqual(pull['state'], 'partial')
                self.assertEqual(pull['details']['next_cursor_hash'], sha256(b'valid-cursor').hexdigest())
                self.assertEqual(pull['details']['rejected_response']['attempt_id'], trace['attempt_id'])
                self.assertEqual(pull['details']['rejected_response']['receipt_sha256'], digest)
                self.assertEqual(accepted, [dict(attempt_id=first['attempt_id'], receipt_sha256=first['receipt_sha256'],
                                                 membership=dict(event_ids=sorted(expected_members), next_cursor_present=True))])
                self.assertEqual((activity['state'], activity['reason'], activity['event_count'], activity['progress']['cursor']),
                                 ('partial', 'returned_event_outside_collection_window', 2, 'valid-cursor'))

    async def test_receipt_survives_interruption_and_worker_restart(self):
        from psycopg.errors import QueryCanceled
        from app.storage.current_rows import _refresh_linked_offers

        worker, transport, monitor = await self.monitor_fixture()
        status = await monitor.status()
        job = monitor.monitor = await monitor.new_job('monitor', status)
        events = authored_events(clock())
        transport.bodies.append(json.dumps(dict(data=events[:1], success=True, nextCursor='second-page')).encode())
        with (patch('app.collection.sportsgameodds_worker.clock_sample', side_effect=RuntimeError('fixture sampler')),
              patch.object(monitor, 'save', AsyncMock(wraps=monitor.save)) as save):
            await monitor.monitor_turn(status)
            save.assert_awaited_once()
        trace = worker.metrics['recent_page_clocks'][-1]
        self.assertEqual(trace['admission_state'], 'committed')
        self.assertEqual(trace['state'], 'complete')
        self.assertEqual(trace['clock_sample'], dict(state='unavailable', reason='RuntimeError'))
        self.assertEqual(job['traversal'].next_cursor, 'second-page')
        self.assertEqual(set(worker.events), {events[0]['eventID']})
        self.assertEqual(len(transport.receipts), 1)
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT attempt_id,receipt_sha256 FROM market_pull_receipt WHERE pull_id=%s',
                                       (trace['pull_id'],)).fetchone(),
                             dict(attempt_id=trace['attempt_id'], receipt_sha256=trace['receipt_sha256']))
        self.assertIsNotNone(original_receipts.read_by_digest(trace['receipt_sha256'], root=worker.original_response_root))

        event = events[0]
        quote = event['odds'][HOME_SPREAD]['byBookmaker']['fanduel']
        quote.update(odds='+123', lastUpdatedAt=clock().isoformat())
        event['odds'][HOME_SPREAD]['byBookmaker']['novig'].update(
            odds='+105', lastUpdatedAt=clock().isoformat())
        event['odds']['points-away-game-sp-away']['byBookmaker']['novig'].update(
            available=False, lastUpdatedAt=clock().isoformat())
        body = json.dumps(dict(data=[event], success=True)).encode()
        transport.bodies.append(body)
        attempts = []
        changed = []
        self.service.sink.native_reference_wake = changed.append

        def retry_once(execute, updates):
            _refresh_linked_offers(execute, updates)
            attempts.append(len(updates))
            if len(attempts) == 1:
                raise QueryCanceled('fixture rollback after refreshing linked offers')

        with (patch('app.storage.current_rows._refresh_linked_offers', side_effect=retry_once),
              patch.object(worker, '_sample_admitted_page', side_effect=asyncio.CancelledError),
              self.assertRaises(asyncio.CancelledError)):
            await worker._fetch(worker.params(event_ids=[event['eventID']]))
        self.assertGreater(attempts[0], 0)
        self.assertEqual(attempts, [attempts[0]]*2)
        self.assertEqual(changed, [(event['eventID'],)])
        interrupted = worker.metrics['recent_page_clocks'][-1]
        self.assertEqual(interrupted['admission_state'], 'committed')
        self.assertEqual(len(transport.receipts), 2)
        self.assertEqual(interrupted['receipt_sha256'], sha256(body).hexdigest())

        await worker.close()
        replacement = SportsGameOddsWorker(self.service, key_loader=worker.key_loader,
            usage_reader=worker.usage_reader, transport=transport, ledger_path=worker.ledger_path,
            study_path=worker.study_path)
        self.addAsyncCleanup(replacement.close)
        await replacement.initialize()
        self.assertEqual(len(transport.receipts), 2)
        balance = replacement.ledger.status(replacement.window_id)
        self.assertEqual((balance['charged'], balance['held']), (2, 0))
        with self.connect() as db:
            indexed = db.execute("""SELECT p.state, r.attempt_id, r.receipt_sha256, r.received_at, r.membership
                FROM market_pull p JOIN market_pull_receipt r USING (pull_id) WHERE p.pull_id=%s""",
                (interrupted['pull_id'],)).fetchone()
            self.assertEqual(indexed, dict(state='partial', attempt_id=interrupted['attempt_id'],
                receipt_sha256=interrupted['receipt_sha256'], received_at=stamp(interrupted['received_at']),
                membership=dict(event_ids=[event['eventID']], next_cursor_present=False)))
            self.assertEqual(db.execute("""SELECT facts#>>'{acquisition,attempt_id}' AS attempt_id
                FROM sgo_quote_revision WHERE is_current AND event_id=%s AND bookmaker_id='fanduel'
                AND facts->>'odd_id'=%s AND facts->>'price_american'='+123'""",
                (event['eventID'], HOME_SPREAD)).fetchone()['attempt_id'], indexed['attempt_id'])
            offers = db.execute("""SELECT r.facts->>'side' side, q.price_value, q.facts->>'state' state,
                    r.checked_receipt_sha256, c.facts#>>'{comparison_source_metadata,acquisition,attempt_id}' attempt
                FROM current_offer_storage o JOIN current_offer q USING(contract_id)
                JOIN current_contract c ON c.id=o.contract_id
                JOIN sgo_quote_revision r ON (r.id,r.revision)=(o.sgo_quote_id,o.sgo_quote_revision)
                WHERE r.event_id=%s AND r.bookmaker_id='novig' AND r.is_current
                  AND r.facts->>'market'='spread'""", (event['eventID'],)).fetchall()
            self.assertEqual({r['side']:(r['price_value'],r['state']) for r in offers},
                             {'home':('+105','available'), 'away':('-110','unavailable')})
            self.assertEqual({(r['checked_receipt_sha256'],r['attempt']) for r in offers},
                             {(indexed['receipt_sha256'],indexed['attempt_id'])})
            summary = db.execute("""SELECT details->'reference_evidence'->'events'->%s AS item
                FROM market_pull WHERE pull_id=%s""", (event['eventID'], interrupted['pull_id'])).fetchone()['item']
            self.assertEqual(summary['counts']['withdrawn'], 1)
            self.assertGreater(summary['counts']['unchanged'], 0)

    async def test_settled_page_recovers_through_writer_after_restart_without_provider_retry(self):
        from psycopg import OperationalError
        from psycopg.errors import QueryCanceled

        worker, transport, monitor = await self.monitor_fixture()
        event = authored_events(clock())[0]
        body = json.dumps(dict(data=[event], success=True, nextCursor='interrupted-monitor-cursor')).encode()
        transport.bodies.append(body)
        monitor.monitor = await monitor.new_job('monitor', await monitor.status())
        with patch.object(self.service.sink, 'prepare', side_effect=QueryCanceled('fixture writer statement timeout')) as writer:
            await monitor.tick()
            self.assertEqual(writer.call_count, 2)
        trace = worker.metrics['recent_page_clocks'][-1]
        pending = worker.ledger.working_publication()
        self.assertEqual(trace['reason'], 'sgo_publication_retry_pending')
        self.assertEqual(worker.quote_lane['state'], 'backoff')
        self.assertEqual(pending['receipt_sha256'], sha256(body).hexdigest())
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) n FROM market_pull_receipt WHERE attempt_id=%s',
                                       (pending['attempt_id'],)).fetchone()['n'], 0)
        self.assertEqual(len(transport.receipts), 1)
        self.assertEqual(worker.ledger.status(worker.window_id)['charged'], 1)

        await worker.close()
        time = max(clock(), stamp(pending['retry_at']))
        replacement = SportsGameOddsWorker(self.service, key_loader=worker.key_loader,
            usage_reader=worker.usage_reader, transport=transport, ledger_path=worker.ledger_path,
            study_path=worker.study_path, now=lambda: time)
        self.addAsyncCleanup(replacement.close)
        await replacement.initialize()
        replacement.experiment_late_windows = ((time, time+timedelta(seconds=30)),)
        with patch.object(self.service.sink, 'prepare', wraps=self.service.sink.prepare) as writer:
            self.service.paused_sources.add('sportsgameodds')
            self.assertTrue(await replacement.recover_publication())
            writer.assert_not_called()
            self.service.paused_sources.discard('sportsgameodds')
            replacement.storage_interval_requested = True
            with patch.object(replacement, '_read_publication', wraps=replacement._read_publication) as lookup:
                self.assertTrue(await replacement.recover_publication())
                lookup.assert_not_called()
            replacement.storage_interval_requested = False
            with patch.object(replacement, '_read_publication', side_effect=OperationalError('fixture read failure')):
                self.assertTrue(await replacement.recover_publication())
            after_read_failure = replacement.ledger.working_publication()
            self.assertEqual(after_read_failure['attempts'], 0)
            self.assertEqual(after_read_failure['inspection_failures'], 1)
            time = stamp(after_read_failure['retry_at'])
            prepare_page = replacement._prepare_page

            def prepare_during_capture(*args):
                prepared = prepare_page(*args)
                replacement.experiment_late_waiting = True
                return prepared

            with patch.object(replacement, '_prepare_page', side_effect=prepare_during_capture):
                self.assertTrue(await replacement.recover_publication())
            writer.assert_called_once()
        self.assertFalse(await replacement.recover_publication())
        self.assertEqual(len(transport.receipts), 1)
        self.assertEqual(replacement.ledger.status(replacement.window_id)['charged'], 1)
        self.assertFalse(replacement.ledger.status(replacement.window_id)['held'])
        self.assertEqual(replacement.quote_lane['last_committed_confirmation_at'], pending['received_at'])
        self.assertTrue(replacement.quote_lane['latest_revision'])
        with self.connect() as db:
            rows = db.execute('SELECT attempt_id,receipt_sha256 FROM market_pull_receipt WHERE pull_id=%s',
                              (pending['pull_id'],)).fetchall()
            self.assertEqual(rows, [dict(attempt_id=pending['attempt_id'], receipt_sha256=pending['receipt_sha256'])])
            pull = db.execute('SELECT state,details FROM market_pull WHERE pull_id=%s', (pending['pull_id'],)).fetchone()
            self.assertEqual(pull['state'], 'partial')
            self.assertEqual(pull['details']['reason'], 'sgo_publication_recovered')
            self.assertEqual(pull['details']['next_cursor_hash'], sha256(b'interrupted-monitor-cursor').hexdigest())
            current = db.execute("""SELECT facts#>>'{acquisition,attempt_id}' AS attempt_id
                FROM sgo_quote_revision WHERE is_current AND event_id=%s AND bookmaker_id='fanduel'
                AND facts->>'odd_id'=%s""", (event['eventID'], HOME_SPREAD)).fetchone()
            self.assertEqual(current['attempt_id'], pending['attempt_id'])
            lane = replacement.quote_lane
            self.assertEqual(lane['latest_event_id'], event['eventID'])
            self.assertEqual(db.execute('SELECT checked_receipt_sha256 FROM sgo_quote_revision WHERE id=%s AND revision=%s',
                                       (lane['latest_quote_id'], lane['latest_revision'])).fetchone()['checked_receipt_sha256'],
                             pending['receipt_sha256'])
        replacement.note_quote_commit(dict(pending, pull_id='later-empty-pull', attempt_id='later-empty-attempt'), {})
        self.assertEqual(lane['committed_receipt']['attempt_id'], 'later-empty-attempt')
        self.assertEqual(lane['committed_quote_receipt']['attempt_id'], pending['attempt_id'])

    async def test_repeated_writer_refusals_stop_recovery_at_configured_limit(self):
        from psycopg.errors import QueryCanceled

        worker, transport, monitor = await self.monitor_fixture()
        transport.bodies.append(json.dumps(dict(data=authored_events(clock())[:1], success=True)).encode())
        monitor.monitor = await monitor.new_job('monitor', await monitor.status())
        with (patch.dict(self.service.config, reconnect_failures=2),
              patch.object(self.service.sink, 'prepare', side_effect=QueryCanceled('fixture writer refusal')) as writer):
            await monitor.tick()
            pending = worker.pending_publication
            for _ in range(3):
                at = stamp(worker.pending_publication['retry_at'])
                worker.now = lambda: at
                self.assertTrue(await worker.recover_publication())
            self.assertIsNone(worker.pending_publication)
            self.assertEqual(writer.call_count, 6)
            self.assertFalse(await worker.recover_publication())

        self.assertEqual(worker.quote_lane['state'], 'failed')
        self.assertEqual(worker.quote_lane['reason'], 'sgo_publication_retries_exhausted')
        self.assertEqual(len(transport.receipts), 1)
        self.assertEqual(worker.ledger.status(worker.window_id)['charged'], 1)
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT state FROM market_pull WHERE pull_id=%s',
                                        (pending['pull_id'],)).fetchone()['state'], 'failed')
            self.assertIsNone(db.execute('SELECT 1 FROM market_pull_receipt WHERE attempt_id=%s',
                                         (pending['attempt_id'],)).fetchone())

    async def test_receipt_only_audit_gap_preserves_cursor_and_repairs_original_membership(self):
        from psycopg.errors import QueryCanceled
        from app.storage import sgo_receipt_audit
        from app.storage.acquisition_snapshot import receipt_index

        worker, transport, monitor = await self.monitor_fixture()
        status = await monitor.status()
        job = monitor.monitor = await monitor.new_job('monitor', status)
        empty = json.dumps(dict(data=[], success=True, nextCursor='after-empty')).encode()
        transport.bodies.append(empty)
        # Fail the optional item operation after the receipt already committed.
        def after_acceptance(db, receipt, **_):
            with self.connect() as observer:
                self.assertIsNotNone(observer.execute("""SELECT 1 FROM market_pull_receipt
                    WHERE pull_id=%s AND attempt_id=%s""", (receipt['pull_id'], receipt['attempt_id'])).fetchone())
            raise QueryCanceled('fixture audit statement timed out')

        with patch.object(sgo_receipt_audit, 'record', side_effect=after_acceptance):
            await monitor.monitor_turn(status)
        first = worker.metrics['recent_page_clocks'][-1]
        self.assertEqual((first['state'], first['admission_state'], first['receipt_audit']),
                         ('complete', 'no_fact_rows', 'gap'))
        self.assertGreaterEqual(stamp(first['sql_committed_at']), stamp(first['received_at']))
        self.assertEqual(job['traversal'].next_cursor, 'after-empty')
        self.assertEqual(first['receipt_sha256'], sha256(empty).hexdigest())

        event, unexpected = authored_events(clock())
        second = json.dumps(dict(data=[event], success=True)).encode()
        transport.bodies.append(second)
        await worker.close()
        replacement = SportsGameOddsWorker(self.service, key_loader=worker.key_loader,
            usage_reader=worker.usage_reader, transport=transport, ledger_path=worker.ledger_path,
            study_path=worker.study_path)
        self.addAsyncCleanup(replacement.close)
        await replacement.initialize()
        self.assertEqual(len(transport.receipts), 1)
        monitor.worker = replacement
        await monitor.monitor_turn(status)
        continuation = replacement.metrics['recent_page_clocks'][-1]
        self.assertEqual(continuation['pull_id'], first['pull_id'])
        self.assertEqual(continuation['admission_state'], 'committed')
        self.assertEqual(transport.receipts[1]['params']['cursor'], 'after-empty')

        filtered = json.dumps(dict(data=[unexpected], success=True)).encode()
        transport.bodies.append(filtered)
        params = replacement.params(event_ids=[event['eventID']])
        with patch.object(sgo_receipt_audit, 'record', side_effect=after_acceptance):
            admitted = await replacement._fetch(params)
        third = replacement.metrics['recent_page_clocks'][-1]
        self.assertEqual((third['state'], third['admission_state'], third['receipt_audit']),
                         ('complete', 'no_fact_rows', 'gap'))
        self.assertEqual((len(transport.receipts), replacement.ledger.status(replacement.window_id)['charged']), (3, 3))
        self.assertEqual(replacement.ledger.status(replacement.window_id)['held'], 0)
        self.assertEqual(list(replacement.events), [event['eventID']])
        self.assertEqual(original_receipts.read_by_digest(third['receipt_sha256'],
                                                         root=replacement.original_response_root), filtered)
        with self.connect() as db:
            receipts = db.execute("""SELECT p.state,r.attempt_id,r.receipt_sha256,r.received_at,r.membership
                FROM market_pull p JOIN market_pull_receipt r USING(pull_id)
                WHERE r.attempt_id=ANY(%s) ORDER BY r.received_at""",
                ([first['attempt_id'], continuation['attempt_id'], third['attempt_id']],)).fetchall()
            self.assertEqual(len(receipts), 3)
            for saved, observed in zip(receipts, (first, continuation, third), strict=True):
                self.assertEqual((saved['attempt_id'], saved['receipt_sha256'], saved['received_at']),
                                 (observed['attempt_id'], observed['receipt_sha256'], stamp(observed['received_at'])))
            self.assertEqual(receipts[0]['membership'],
                             dict(event_ids=[], next_cursor_present=True))
            self.assertEqual(receipts[2]['membership'], dict(event_ids=[unexpected['eventID']],
                next_cursor_present=False, receipt_only=True))
            self.assertEqual(receipts[2]['state'], 'partial')
            self.assertIsNone(db.execute('SELECT 1 FROM receipt_audit_item WHERE receipt_id=%s',
                                         (f"sgo:{third['attempt_id']}",)).fetchone())
            self.assertIsNotNone(db.execute("""SELECT 1 FROM receipt_audit_gap
                WHERE source='sgo' AND boundary='sgo_items' AND reason='write_unavailable'""").fetchone())
            sgo_receipt_audit.repair_receipt_only(db, clock())
            sgo_receipt_audit.repair_receipt_only(db, clock())
            self.assertEqual(db.execute("""SELECT locator,disposition,reason FROM receipt_audit_item
                WHERE receipt_id=%s""", (f"sgo:{third['attempt_id']}",)).fetchall(),
                [dict(locator=unexpected['eventID'], disposition='excluded', reason='unexpected_returned_event')])

        # The same immutable receipt can be indexed idempotently without a fresh lease.
        identity = receipt_index(admitted)
        identity['membership']['receipt_only'] = True
        replay = await self.service.ingress.run(replacement.admit_receipt,
            identity, dict(unexpected_event_ids=[unexpected['eventID']]), False)
        self.assertEqual(replay['receipt_audit'], 'recorded')
        self.assertEqual(len(transport.receipts), 3)

    async def test_receipt_only_stop_and_pause_reject_in_flight_writes(self):
        from threading import Event
        from app.storage import acquisition_snapshot

        worker, transport, _ = await self.monitor_fixture()
        original = acquisition_snapshot.accept_working_receipt
        loop = asyncio.get_running_loop()
        params = worker.params(league=LEAGUE, starts_after=clock().isoformat())
        captured = []
        for control in ('stop', 'pause'):
            with self.subTest(control=control):
                entered, release = asyncio.Event(), Event()

                def hold_after_stage(db, receipt, **options):
                    original(db, receipt, **options)
                    captured.append(receipt)
                    loop.call_soon_threadsafe(entered.set)
                    if not release.wait(5):
                        raise TimeoutError('receipt fault fixture did not release admission')

                body = json.dumps(dict(success=True, data=[], fixture_control=control)).encode()
                transport.bodies.append(body)
                with patch.object(acquisition_snapshot, 'accept_working_receipt', side_effect=hold_after_stage):
                    pending = asyncio.create_task(worker._fetch(params))
                    try:
                        await asyncio.wait_for(entered.wait(), 5)
                        if control == 'stop':
                            self.service.globally_stopped = True
                            self.service.ingress.revoke()
                        else:
                            self.service.paused_sources = {'sportsgameodds'}
                            self.service.ingress.revoke('sportsgameodds')
                    finally:
                        release.set()
                    with self.assertRaises(asyncio.CancelledError):
                        await pending
                trace = worker.metrics['recent_page_clocks'][-1]
                self.assertEqual(trace['state'], 'interrupted')
                self.assertEqual(original_receipts.read_by_digest(trace['receipt_sha256'],
                                                               root=worker.original_response_root), body)
                with self.connect() as db:
                    self.assertIsNone(db.execute('SELECT 1 FROM market_pull_receipt WHERE attempt_id=%s',
                                               (trace['attempt_id'],)).fetchone())
                    self.assertEqual(db.execute('SELECT state FROM market_pull WHERE pull_id=%s',
                                               (trace['pull_id'],)).fetchone()['state'], 'cancelled')
                self.service.globally_stopped = False
                self.service.paused_sources = set()
                with self.assertRaisesRegex(ValueError, 'ordinary_page_storage_reservation_expired'):
                    await self.service.ingress.run(worker.admit_receipt, captured[-1], None, False)
        self.assertEqual((len(transport.receipts), worker.ledger.status(worker.window_id)['charged']), (2, 2))

    async def test_receipt_only_revocation_after_commit_preserves_the_accepted_cursor(self):
        from threading import Event
        from app.storage import sgo_receipt_audit

        worker, transport, _ = await self.monitor_fixture()
        entered, release = asyncio.Event(), Event()
        loop = asyncio.get_running_loop()
        params = worker.params(league=LEAGUE, starts_after=clock().isoformat())
        body = json.dumps(dict(success=True, data=[], nextCursor='after-control')).encode()
        transport.bodies.append(body)

        def hold_after_commit(*_args, **_kwargs):
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(5):
                raise TimeoutError('receipt fault fixture did not release audit')
            return True

        with patch.object(sgo_receipt_audit, 'record', side_effect=hold_after_commit):
            pending = asyncio.create_task(worker._fetch(params))
            try:
                await asyncio.wait_for(entered.wait(), 5)
                self.service.paused_sources = {'sportsgameodds'}
                self.service.ingress.revoke('sportsgameodds')
                pending.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
            finally:
                release.set()
        trace = worker.metrics['recent_page_clocks'][-1]
        self.assertEqual((trace['state'], trace['admission_state'], trace['post_commit_interruption']),
                         ('complete', 'no_fact_rows', 'CancelledError'))
        with self.connect() as db:
            saved = db.execute("""SELECT state, details->>'next_cursor_hash' AS cursor FROM market_pull
                WHERE pull_id=%s""", (trace['pull_id'],)).fetchone()
            self.assertEqual(saved, dict(state='in_progress', cursor=sha256(b'after-control').hexdigest()))
        self.assertEqual((len(transport.receipts), worker.ledger.status(worker.window_id)['charged']), (1, 1))

    async def test_scheduler_continues_the_committed_receipt_after_postcommit_error(self):
        worker, transport, monitor = await self.monitor_fixture()
        status = await monitor.status()
        job = monitor.monitor = await monitor.new_job('monitor', status)
        transport.bodies.append(json.dumps(dict(success=True, data=[], nextCursor='durable-cursor')).encode())
        publish = worker._publish

        async def fail_after_admission(*args, **kwargs):
            await publish(*args, **kwargs)
            raise RuntimeError('fixture postcommit interruption')

        with patch.object(worker, '_publish', side_effect=fail_after_admission):
            await monitor.monitor_turn(status)
        trace = worker.metrics['recent_page_clocks'][-1]
        self.assertEqual((trace['state'], trace['admission_state'], trace['post_commit_interruption']),
                         ('complete', 'no_fact_rows', 'RuntimeError'))
        self.assertEqual(job['traversal'].next_cursor, 'durable-cursor')
        self.assertEqual((len(transport.receipts), worker.ledger.status(worker.window_id)['charged']), (1, 1))

    async def test_storage_interruption_after_reservation_keeps_accepted_cursor(self):
        from app.collection.activity_collector import ActivityBudgetDelayed
        from app.storage.current_rows import LOCK

        worker, transport, monitor = await self.monitor_fixture()
        status = await monitor.status()
        job = monitor.monitor = await monitor.new_job('monitor', status)
        first, second = authored_events(clock())
        transport.bodies.extend((
            json.dumps(dict(data=[first], success=True, nextCursor='second-page')).encode(),
            json.dumps(dict(data=[second], success=True)).encode(),
        ))
        await monitor.monitor_turn(status)
        pull_id = job['last_pull_id']
        renew = worker._renew_pull

        def blocked_renew(pull):
            with self.connect() as holder, holder.transaction():
                holder.execute('SELECT pg_advisory_xact_lock(%s)', (LOCK,))
                return renew(pull)

        with (patch.object(worker, '_renew_pull', side_effect=blocked_renew),
              self.assertRaisesRegex(ActivityBudgetDelayed, 'ordinary_storage_busy')):
            await monitor.monitor_turn(status)
        self.assertEqual(job['traversal'].next_cursor, 'second-page')
        self.assertEqual(len(transport.receipts), 1)
        self.assertEqual(worker.ledger.status(worker.window_id)['held'], 0)
        await monitor.monitor_turn(status)
        self.assertEqual(len(transport.receipts), 2)
        self.assertEqual(worker.ledger.status(worker.window_id)['charged'], 2)
        with self.connect() as db:
            retained = db.execute('''SELECT p.state,r.membership FROM public.market_pull p
                JOIN public.market_pull_receipt r USING(pull_id)
                WHERE p.pull_id=%s ORDER BY r.received_at''', (pull_id,)).fetchall()
        self.assertEqual([r['membership']['event_ids'] for r in retained], [[first['eventID']], [second['eventID']]])
        self.assertEqual({r['state'] for r in retained}, {'complete'})

    async def test_exact_refresh_returns_with_recoverable_latest_calculation(self):
        from app.collection.sportsgameodds_adapter import parse_page
        from app.storage.current_pregame import process

        worker, transport, _ = await self.monitor_fixture()
        event = authored_events(clock())[0]
        event_id = event['eventID']
        body = json.dumps(dict(data=[event], success=True)).encode()
        worker.events[event_id] = parse_page(body, clock().isoformat()).events[0]
        params = worker.params(event_ids=[event_id])
        wake = asyncio.Event()
        self.service.sink.sgo_calculation_wake = wake.set

        receipts = {}
        with patch('app.storage.current_pregame.process', wraps=process) as inline:
            for price in ('+120', '+135'):
                wake.clear()
                event['odds'][HOME_SPREAD]['byBookmaker']['fanduel'].update(
                    odds=price, lastUpdatedAt=clock().isoformat())
                transport.bodies.append(json.dumps(dict(data=[event], success=True)).encode())
                receipt = await worker._fetch(params)
                receipts[receipt.attempt_id] = receipt.receipt_sha256
                self.assertTrue(wake.is_set())
            # Repeated physical delivery may carry identical body bytes. The
            # clock and attempt must still distinguish each received page.
            transport.bodies.append(json.dumps(dict(data=[event], success=True)).encode())
            duplicate = await worker._fetch(params)
            receipts[duplicate.attempt_id] = duplicate.receipt_sha256
            self.assertEqual(duplicate.receipt_sha256, receipt.receipt_sha256)
            self.assertGreater(stamp(duplicate.received_at), stamp(receipt.received_at))
            captures = original_receipts.lookup(duplicate.receipt_sha256, root=worker.original_response_root)
            self.assertEqual([item['received_at'] for item in captures['captures']],
                             [receipt.received_at, duplicate.received_at])
            inline.assert_not_called()

        # A fresh connection has everything it needs after the collector
        # exits. The queued work resolves the latest admitted page.
        with self.connect() as db:
            queued = db.execute('SELECT revision FROM current_pregame_work WHERE native_event_id=%s',
                                (event_id,)).fetchone()
            self.assertGreaterEqual(queued['revision'], 2)
            self.assertEqual([row['key'] for row in process(db, keys=['sportsgameodds:'+event_id])],
                             ['sportsgameodds:'+event_id])
            self.assertIsNone(db.execute('SELECT revision FROM current_pregame_work WHERE native_event_id=%s',
                                         (event_id,)).fetchone())
            self.assertEqual(db.execute("""SELECT facts->>'price_american' AS odds
                FROM current_sgo_reference WHERE event_id=%s AND bookmaker_id='fanduel'
                  AND facts->>'odd_id'=%s AND facts->>'receipt_sha256'=%s""",
                (event_id, HOME_SPREAD, receipt.receipt_sha256)).fetchone()['odds'], '+135')
            stored = db.execute('SELECT attempt_id,receipt_sha256 FROM market_pull_receipt WHERE attempt_id=ANY(%s)',
                                (list(receipts),))
            self.assertEqual({row['attempt_id']: row['receipt_sha256'] for row in stored}, receipts)
        ledger = worker.ledger.status(worker.window_id)
        self.assertEqual((ledger['charged'], ledger['held']), (3, 0))

    async def test_empty_exact_response_indexes_membership_without_working_facts(self):
        from app.collection.sportsgameodds_adapter import parse_page

        worker, transport, _ = await self.monitor_fixture()
        event = authored_events(clock())[0]
        identity = event['eventID']
        seed = json.dumps(dict(data=[event], success=True)).encode()
        worker.events[identity] = parse_page(seed, clock().isoformat()).events[0]
        body = json.dumps(dict(data=[], success=True)).encode()
        transport.bodies.append(body)
        facts = self.monitor_facts()

        page = await worker._fetch(worker.params(event_ids=[identity]))

        self.assertEqual(self.monitor_facts(), facts)
        self.assertEqual(worker.metrics['recent_page_clocks'][-1]['admission_state'], 'no_fact_rows')
        with self.connect() as db:
            saved = db.execute("""SELECT p.state,p.details->'event_retrieval' AS retrieval,
                r.attempt_id,r.receipt_sha256,r.membership FROM market_pull p
                JOIN market_pull_receipt r USING (pull_id) WHERE p.pull_id=%s""",
                (page.pull_id,)).fetchone()
        self.assertEqual(saved['state'], 'partial')
        self.assertEqual(saved['retrieval']['omitted_requested_event_ids'], [identity])
        self.assertEqual(saved['attempt_id'], page.attempt_id)
        self.assertEqual(saved['receipt_sha256'], sha256(body).hexdigest())
        self.assertEqual(saved['membership'], dict(event_ids=[], next_cursor_present=False))

    async def test_precommit_failure_and_stop_preserve_paid_accounting_without_publication(self):
        from threading import Event

        from app.collection.data_runtime import DataRuntime

        worker, transport, monitor = await self.monitor_fixture()
        before = self.monitor_facts()
        status = await monitor.status()
        events = authored_events(clock())
        for stopping in (False, True):
            with self.subTest(stopping=stopping):
                job = monitor.monitor = await monitor.new_job('monitor', status)
                body = json.dumps(dict(data=events[:1], success=True, fixture_stop=stopping)).encode()
                transport.bodies.append(body)
                if not stopping:
                    with (patch('app.storage.sportsgameodds_reference.upsert_frames', side_effect=ValueError('fixture rollback')),
                          self.assertRaisesRegex(RuntimeError, 'provider page admission interrupted')):
                        await monitor.monitor_turn(status)
                else:
                    runtime = DataRuntime(service=self.service, connector=self.connect_with_runtime_limits)
                    entered, release = asyncio.Event(), Event()
                    loop = asyncio.get_running_loop()

                    def hold_before_commit(*_):
                        loop.call_soon_threadsafe(entered.set)
                        if not release.wait(5):
                            raise TimeoutError('fixture did not release paused admission')

                    with patch.object(self.service.sink, 'stage_cohort', hold_before_commit):
                        dispatch = asyncio.create_task(monitor.monitor_turn(status))
                        try:
                            await asyncio.wait_for(entered.wait(), 5)
                            stop = asyncio.create_task(runtime.control('stop', {}))
                            await asyncio.sleep(0)
                            self.assertTrue(self.service.globally_stopped)
                        finally:
                            release.set()
                        with self.assertRaises(asyncio.CancelledError):
                            await dispatch
                        await stop
                    self.assertEqual(self.state.retained_controls(), (set(), True))

                trace = worker.metrics['recent_page_clocks'][-1]
                self.assertEqual(trace['state'], 'interrupted')
                self.assertNotIn('admission_state', trace)
                self.assertFalse(job['seen'] or worker.events or job['traversal'].next_cursor)
                self.assertEqual(self.monitor_facts(), before)
                self.assertEqual(original_receipts.read_by_digest(trace['receipt_sha256'], root=worker.original_response_root), body)
                self.assertEqual(len(transport.receipts), 2 if stopping else 1)
                ledger = worker.ledger.status(worker.window_id)
                self.assertEqual((ledger['charged'], ledger['held']), (len(transport.receipts), 0))
                with self.connect() as db:
                    self.assertEqual(db.execute('SELECT state FROM market_pull WHERE pull_id=%s',
                                               (trace['pull_id'],)).fetchone()['state'], 'cancelled' if stopping else 'failed')
                    self.assertIsNone(db.execute('SELECT 1 FROM market_pull_receipt WHERE attempt_id=%s',
                                                 (trace['attempt_id'],)).fetchone())

    async def test_failed_final_page_cannot_inherit_a_previous_receipt_or_sql_clock(self):
        from app.collection.native_reference_refresh import NativeReferenceRefresh

        worker, transport, monitor = await self.monitor_fixture()
        status = await monitor.status()
        status['ordinary_poll_plan'] = dict(available=100, working_objects_per_day=2222, reason=None)
        pages = full_slate_pages(clock())
        for group in pages:
            for event in group:
                key = event['eventID']
                worker.events[key] = dict(event_id=key, league=LEAGUE, phase='pregame',
                                          starts_at=event['status']['startsAt'], received_at=clock().isoformat())
        pages[-1][-1] = pages[-1][0]
        for group in pages:
            transport.bodies.append(json.dumps(dict(success=True, data=group)).encode())
        lane = NativeReferenceRefresh(worker)
        worker.queue_manual_reference_refresh()
        for _ in pages:
            await lane(status)
        sweep = worker.metrics['manual_reference_refresh']
        first, second, failed = sweep['pages']
        self.assertEqual([len(p['requested_event_ids']) for p in sweep['pages']], [25, 25, 13])
        self.assertEqual((sweep['state'], sweep['committed_events']), ('partial', 50))
        balance = worker.ledger.status(worker.window_id)
        self.assertEqual((balance['charged'], balance['interrupted'], balance['held']), (50, 13, 0))
        self.assertTrue(first['sql_committed_at'] and second['sql_committed_at'])
        self.assertNotIn('sql_committed_at', failed)
        self.assertNotEqual(failed['attempt_id'], second['attempt_id'])
        for field in ('attempt_id', 'sql_committed_at', 'sql_commit_observed_at', 'pull_id',
                      'receipt_sha256', 'received_at', 'reference_rows', 'http_seconds'):
            self.assertEqual(sweep.get(field), failed.get(field), field)

    async def test_manual_full_slate_with_existing_quotes_and_native_heads(self):
        from psycopg.errors import LockNotAvailable

        from app.collection.native_reference_refresh import NativeReferenceRefresh
        from app.collection.sportsgameodds_adapter import parse_page
        from app.collection.sportsgameodds_current_rows import current_rows
        from app.storage.sportsgameodds_reference import prepare_frames

        worker, transport, monitor = await self.monitor_fixture()
        at = clock()
        pages = full_slate_pages(at)
        worker.events = {}
        for group in pages:
            raw = json.dumps(dict(success=True, data=group), separators=(',', ':')).encode()
            parsed = parse_page(raw, at.isoformat())
            worker.events.update({event['event_id']: event for event in parsed.events})
            refs = prepare_page(parsed)
            self.service.sink.prepare(dict(type='current_aggregate_records', source='sportsgameodds',
                sport=LEAGUE, records=current_rows(parsed, parsed.receipt_sha256)[0], sgo_reference_rows=refs,
                sgo_event_frames=prepare_frames(parsed, refs), receipt_sha256=parsed.receipt_sha256,
                event_scopes={event['eventID']: LEAGUE for event in group}, complete_venues=[],
                received_at=at.isoformat()), self.service.states)
            for event in group:
                event['odds'][HOME_SPREAD]['byBookmaker']['fanduel'].update(
                    odds='+120', lastUpdatedAt=clock().isoformat())
            transport.bodies.append(json.dumps(dict(success=True, data=group), separators=(',', ':')).encode())

        busy = os.environ.get('PREDICT_SGO_BUSY_SWEEP') == '1'
        per_event = 96 if busy else 5
        with self.connect() as db:
            anchors = db.execute("SELECT facts FROM current_event WHERE provider='sportsgameodds'").fetchall()
            self.assertEqual(len(anchors), 63)
            for anchor in anchors:
                for start in range(0, per_event, native_storage.PUBLICATION_BATCH):
                    books = [test_sgo_delivery_sql.SgoDeliverySQL.exact_book(self, anchor['facts'], n, at=clock())
                             for n in range(start, min(start+native_storage.PUBLICATION_BATCH, per_event))]
                    heads = {contract_id(book['_record']): book for book in books}
                    self.assertEqual(native_storage.publish(db, heads, at=clock())['published'], len(books))
            self.assertEqual(db.execute("SELECT count(*) n FROM native_trading_offer WHERE active "
                                        "AND game_link->>'status'='matched'").fetchone()['n'], 63*per_event)
        status = await monitor.status()
        status['ordinary_poll_plan'] = dict(available=100, working_objects_per_day=2222, reason=None)
        lane = NativeReferenceRefresh(worker)
        lane.next_scan = at + timedelta(minutes=10)
        request = worker.queue_manual_reference_refresh()
        for i in range(len(pages)-1):
            self.assertTrue(await lane(status))
            self.assertEqual(len(transport.receipts), i+1)
        with patch.object(worker, '_renew_pull', side_effect=LockNotAvailable('fixture storage busy')) as renew:
            self.assertFalse(await lane(status))
            self.assertFalse(await lane(status))
            renew.assert_called_once()
        pending = worker.metrics['manual_reference_refresh']
        self.assertEqual((pending['id'],pending['state'],pending['reason']),
                         (request['id'],'running','ordinary_storage_busy'))
        self.assertEqual((pending['requested_events'],pending['unrequested_events']), (50,13))
        self.assertEqual(len(transport.receipts), 2)
        with worker.ledger._connect() as db:
            refused, = db.execute('''SELECT r.charged,t.dispatch_at FROM sgo_request_trace t
                JOIN sgo_object_reservation r ON r.id=t.reservation_id
                WHERE t.transport_outcome='not_dispatched' AND t.transport_reason='eligibility_interrupted' ''').fetchall()
        self.assertEqual(refused, (0,None))
        balance = worker.ledger.status(worker.window_id)
        self.assertEqual((balance['charged'],balance['held']), (50,0))
        retry_at = stamp(pending['retry_at'])
        if busy:
            # Include the actual retry delay in the opt-in wall-clock sweep.
            await asyncio.sleep(max(0, (retry_at - clock()).total_seconds()))
            self.assertTrue(await lane(status))
        else:
            with patch.object(worker, 'now', return_value=retry_at):
                self.assertTrue(await lane(status))
        self.assertEqual([r['params']['eventIDs'].split(',') for r in transport.receipts],
                         [[event['eventID'] for event in group] for group in pages])
        result = worker.metrics['manual_reference_refresh']
        self.assertEqual(result['id'], request['id'])
        self.assertEqual(result['state'], 'complete')
        self.assertEqual(result['storage_retries'], 1)
        self.assertNotIn('retry_at', result)
        self.assertEqual([len(page['confirmed_event_ids']) for page in result['pages']], [25,25,13])
        self.assertEqual([result[k] for k in ('planned_events','requested_events','returned_events','committed_events')],
                         [63]*4)
        self.assertTrue(all(set(families) == {'moneyline','spread','total'}
                            for page in result['pages'] for families in page['confirmed_families'].values()))
        paid = worker.ledger.status(worker.window_id)
        self.assertEqual((paid['charged'],paid['held']), (63,0))
        samples = self.service.sink.metrics['recent_sgo_preparations'][-3:]
        self.assertEqual([s['receipt_sha256'] for s in samples], [r['receipt_sha256'] for r in transport.receipts])
        sql_seconds = elapsed(request['requested_at'], samples[-1]['sql_committed_at'])
        started = clock()
        turns = await asyncio.to_thread(self.drain_monitor_reference_work)
        seconds = elapsed(started, clock())
        self.assertEqual(sum(turns), 63*per_event)
        if report := os.environ.get('PREDICT_CI_REPORT_ROOT'):
            Path(report, 'sgo-full-slate.json').write_text(json.dumps(dict(
                fixture='PostgreSQL, synthetic pregame slate and simulated transport',
                sweep=result, queue_to_last_source_commit=sql_seconds, pages=samples,
                fixture_advanced_retry_clock=not busy,
                native_heads=sum(turns), drain_sql_seconds=seconds, turns=turns,
                sql_heads_per_second=sum(turns)/seconds), indent=2, default=str)+'\n')

    def seed_native(self, at):
        observations = {}
        with self.connect() as db:
            events = db.execute("""SELECT facts FROM current_event
                WHERE provider='sportsgameodds' ORDER BY native_event_id""").fetchall()
        self.assertEqual(len(events), 2)
        for item in events:
            for number in range(11):
                book = test_sgo_delivery_sql.SgoDeliverySQL.exact_book(self, item['facts'], number, at=at)
                observations[contract_id(book['_record'])] = book
        self.assertEqual(len(observations), 22)
        return observations

    async def test_busy_current_rows_yield_publication_and_preserve_protected_storage_priority(self):
        from app.collection import current_database
        from app.research.records import LOCK as STORAGE_LOCK
        from app.storage import odds_archive
        from app.storage.current_rows import LOCK as CURRENT_LOCK

        worker, transport, monitor = await self.monitor_fixture()
        status = await monitor.status()
        job = await monitor.new_job('monitor', status)
        params = worker.params(league=LEAGUE, starts_after=job['run']['scope_start_at'])
        params['startsBefore'] = job['run']['scope_end_at']
        events = authored_events(clock())
        transport.bodies.append(json.dumps(dict(success=True, data=events)).encode())
        await monitor.dispatch(job, params, status)

        trader = NativeTrading(self, connector=self.connect_with_runtime_limits, now=clock)
        native = dict(list(self.seed_native(clock()).items())[:1])
        changed = deepcopy(events)
        quote = changed[0]['odds'][HOME_SPREAD]['byBookmaker']['fanduel']
        quote.update(odds='+120', lastUpdatedAt=clock().isoformat())
        body = json.dumps(dict(success=True, data=changed)).encode()
        transport.bodies.append(body)
        digest = sha256(body).hexdigest()
        loop = asyncio.get_running_loop()
        waiting = asyncio.Event()
        next_owner = asyncio.Event()
        wait_for_current_rows = current_database.wait_for_current_rows

        def observe_wait():
            loop.call_soon_threadsafe(waiting.set)
            wait_for_current_rows()
            # Another writer wins the gap between releasing the first queue
            # position and retrying publication, as keys can do under load.
            next_current.execute('SELECT pg_advisory_lock(%s)', (CURRENT_LOCK,))
            loop.call_soon_threadsafe(next_owner.set)

        sink = self.service.sink
        async with asyncio.timeout(10):
            with (self.connect() as current, self.connect() as next_current,
                  patch.dict(os.environ, PREDICT_ODDS_ARCHIVE_CAPTURE='1'),
                  patch.object(odds_archive, 'prepare_sgo', wraps=odds_archive.prepare_sgo) as prepare_archive,
                  patch.object(current_database, 'prepare_sgo_current',
                               wraps=current_database.prepare_sgo_current) as prepare_records,
                  patch.object(current_database, 'wait_for_current_rows', observe_wait)):
                prepare = sink.prepare
                held = False

                def hold_at_ingress(row, *args, **kwargs):
                    nonlocal held
                    if row.get('receipt_sha256') == digest and not held:
                        current.execute('SELECT pg_advisory_lock(%s)', (CURRENT_LOCK,))
                        held = True
                    prepared = prepare(row, *args, **kwargs)
                    if row.get('receipt_sha256') == digest:
                        # The page owns SQL facts. It leaves the native
                        # projection intact even when admission retries.
                        self.assertIs(prepared[0], sink.reducer)
                    return prepared

                with patch.object(sink, 'prepare', hold_at_ingress):
                    pending = asyncio.create_task(monitor.dispatch(job, params, status))
                    self.addCleanup(pending.cancel)
                    observed = asyncio.create_task(waiting.wait())
                    self.addCleanup(observed.cancel)
                    await asyncio.wait((observed, pending), return_when=asyncio.FIRST_COMPLETED)
                    if pending.done():
                        self.fail(f'SGO dispatch returned before yielding: {pending.result()}')
                    self.assertTrue(sink.sgo_monitor_admission_idle.is_set())
                    with self.connect() as protected, protected.transaction():
                        protected.execute('SELECT pg_advisory_xact_lock(%s)', (STORAGE_LOCK,))
                        self.assertTrue(await trader.save(native))
                        current.execute('SELECT pg_advisory_unlock(%s)', (CURRENT_LOCK,))
                        await next_owner.wait()
                        while not protected.execute('''SELECT EXISTS (
                            SELECT 1 FROM pg_locks waiting JOIN pg_locks publication USING(pid)
                            WHERE waiting.locktype='advisory' AND waiting.objid=%s AND NOT waiting.granted
                              AND publication.locktype='advisory' AND publication.objid=%s
                              AND publication.granted) AS queued''',
                            (CURRENT_LOCK, native_storage.PUBLICATION_LOCK)).fetchone()['queued']:
                            await asyncio.sleep(.01)
                        next_current.execute('SELECT pg_advisory_unlock(%s)', (CURRENT_LOCK,))
                        while sink.metrics.get('retry_reason') != 'LockNotAvailable':
                            await asyncio.sleep(.01)
                        self.assertFalse(pending.done())
                        self.assertIsNone(protected.execute('''SELECT 1 FROM current_sgo_event_frame
                            WHERE facts->>'receipt_sha256'=%s''', (digest,)).fetchone())
                    result = await pending
        self.assertEqual(result.receipt_sha256, digest)
        sample = sink.metrics['recent_sgo_preparations'][-1]
        self.assertEqual(sample['receipt_sha256'], digest)
        prepare_records.assert_called_once()
        prepare_archive.assert_called_once()
        self.assertTrue(prepare_archive.call_args.args[0])
        self.assertIn('sgo_archive_preparation', sample['retry_attempts'][0]['timings'])
        self.assertIn('sgo_preparation_reused', sample['timings'])
        self.assertNotIn('sgo_archive_preparation', sample['timings'])
        self.assertGreaterEqual(sample['transaction_retries'], 2)
        self.assertEqual([attempt['reason'] for attempt in sample['retry_attempts']].count('SgoCurrentRowsBusy'), 1)
        self.assertEqual(worker.ledger.status(worker.window_id)['held'], 0)

    async def native_turns(self, trader, observations, visits, done):
        loop = asyncio.get_running_loop()
        origin = loop.time()
        while not done.is_set():
            now = clock()
            sequence = 11 + len(visits)
            updated = {key: dict(book, sequence=sequence,
                source_at=(now-timedelta(seconds=1)).isoformat(), received_at=now.isoformat(),
                valid_until=(now+timedelta(seconds=20)).isoformat()) for key, book in observations.items()}
            timing = dict(writer_started_at=now.isoformat())
            result = await asyncio.to_thread(trader.write, updated, timing=timing)
            visits.append(dict(sequence=sequence, **timing, writer_finished_at=clock().isoformat(),
                               state=result.get('state'), reason=result.get('reason'), published=result.get('published', 0)))
            delay = max(0, origin + len(visits)*NATIVE_CADENCE_SECONDS - loop.time())
            try:
                await asyncio.wait_for(done.wait(), timeout=delay)
            except TimeoutError:
                pass

    def drain_monitor_reference_work(self):
        turns = []
        with self.connect_with_runtime_limits() as db:
            while True:
                with db.transaction():
                    db.execute('SELECT pg_advisory_xact_lock(%s)', (native_storage.PUBLICATION_LOCK,))
                    result = drain_references(db, at=clock())
                if result is None:
                    return turns
                self.assertEqual(result.get('state', 'ready'), 'ready', result)
                self.assertLessEqual(result['published'], REFERENCE_BATCH)
                turns.append(result['published'])

    async def verify_gate_and_publication(self, trader, observations, worker, dispatch, digest):
        sink = self.service.sink
        idle = sink.sgo_monitor_admission_idle
        prepare = sink.prepare
        project_committed = sink.project_committed
        stages = []
        at = clock()
        fresh = {key: dict(book, sequence=100, received_at=at.isoformat(),
            source_at=(at-timedelta(seconds=1)).isoformat(), valid_until=(at+timedelta(seconds=20)).isoformat())
                 for key, book in observations.items()}

        from app.storage import odds_archive
        prepare_archive = odds_archive.prepare_sgo
        outside_gate = []

        def encode(*args, **kwargs):
            # A settled response needs authority for SQL, not for encoding.
            outside_gate.append(idle.is_set())
            return prepare_archive(*args, **kwargs)

        def before_sql(row, *args, **kwargs):
            if row.get('receipt_sha256') == digest:
                self.assertEqual(outside_gate, [True])
                self.assertFalse(idle.is_set())
                result = trader.write(fresh)
                self.assertEqual(result['reason'], SGO_MONITOR_ADMISSION_PENDING)
                stages.append('native_yielded')
            return prepare(row, *args, **kwargs)

        def after_sql(db, row, *args, **kwargs):
            if row.get('receipt_sha256') == digest:
                self.assertTrue(idle.is_set())
                with self.connect() as observer:
                    accepted = observer.execute('SELECT count(*) n FROM market_pull_receipt WHERE receipt_sha256=%s',
                                                (digest,)).fetchone()['n']
                    queued = observer.execute('''SELECT count(*) n FROM native_trading_reference_pending
                        WHERE receipt_sha256=%s AND NOT completed''', (digest,)).fetchone()['n']
                    visible = observer.execute("""SELECT count(*) AS n FROM public.native_trading_snapshot
                        WHERE payload#>>'{sgo_delivery,receipt_sha256}'=%s""", (digest,)).fetchone()['n']
                self.assertEqual(accepted, 1)
                self.assertEqual(queued, 2)
                self.assertEqual(visible, 0)
                stages.append('paid_receipt_and_reference_work_visible_before_native_projection')
            return project_committed(db, row, *args, **kwargs)

        with (patch.object(sink, 'prepare', before_sql), patch.object(sink, 'project_committed', after_sql),
              patch.object(odds_archive, 'prepare_sgo', encode)):
            page = await dispatch()
        self.assertEqual(page.receipt_sha256, digest)
        self.assertEqual(stages, ['native_yielded', 'paid_receipt_and_reference_work_visible_before_native_projection'])
        self.assertEqual(worker.ledger.status(worker.window_id)['held'], 0)
        turns = await asyncio.to_thread(self.drain_monitor_reference_work)
        self.assertEqual(sum(turns), len(observations))
        with self.connect() as db:
            published = db.execute('''SELECT s.offer_id,s.id AS snapshot_id,s.created_at,o.snapshot_id AS visible
                FROM public.native_trading_snapshot s JOIN public.native_trading_offer o ON o.id=s.offer_id
                WHERE s.payload#>>'{sgo_delivery,receipt_sha256}'=%s ORDER BY s.offer_id''', (digest,)).fetchall()
        self.assertEqual({row['offer_id'] for row in published}, set(observations))
        self.assertTrue(all(row['snapshot_id']==row['visible'] for row in published))
        stages.append('bounded_native_projection_committed')
        result = await asyncio.to_thread(trader.write, fresh)
        self.assertEqual(result['published'], len(observations))
        return dict(receipt_sha256=digest, stages=stages, offers=published, maintenance_turns=turns)

    async def replay_retained(self, filename, transport, monitor, params, status):
        original = Path(filename).read_bytes()
        original_receipt_at = stamp(os.environ['PREDICT_SGO_REPLAY_RETAINED_RECEIVED_AT'])
        offset = clock() - original_receipt_at

        def rebase(value):
            if isinstance(value, dict):
                return {key: rebase(field) for key, field in value.items()}
            if isinstance(value, list):
                return [rebase(field) for field in value]
            if isinstance(value, str) and len(value) >= 20 and value[10] == 'T':
                try:
                    at = datetime.fromisoformat(value)
                except ValueError:
                    return value
                if at.utcoffset() is not None:
                    return (at+offset).isoformat()
            return value

        job = await monitor.new_job('monitor', status)
        scope = dict(params, startsAfter=job['run']['scope_start_at'], startsBefore=job['run']['scope_end_at'])
        transport.bodies.append(json.dumps(rebase(json.loads(original)), separators=(',', ':')).encode())
        page = await monitor.dispatch(job, scope, status)
        sample = next(row for row in reversed(self.service.sink.metrics['recent_sgo_preparations'])
                      if row['receipt_sha256'] == page.receipt_sha256)
        self.assertEqual(len(page.events), 2)
        self.assertEqual(len(prepare_page(page)), 104)
        self.assertEqual(sample['records'], 34)
        return dict(original_sha256=sha256(original).hexdigest(), original_bytes=len(original),
            timestamp_offset_seconds=offset.total_seconds(), rebased_receipt_sha256=page.receipt_sha256,
            rebased_bytes=page.payload_bytes, preparation=sample,
            receipt_to_commit_seconds=elapsed(transport.receipts[-1]['received_at'], sample['sql_committed_at']))

    async def test_consecutive_ordinary_monitor_receipts(self):
        worker, transport, monitor = await self.monitor_fixture(full_archive=True)
        at = clock()
        status = await monitor.status()
        job = await monitor.new_job('monitor', status)
        params = worker.params(league=LEAGUE, starts_after=job['run']['scope_start_at'])
        params['startsBefore'] = job['run']['scope_end_at']
        self.assertNotIn('polymarket', params['bookmakerID'].split(','))
        events = authored_events(at)
        stretch_seconds = float(os.environ.get('PREDICT_SGO_REPLAY_PROJECTION_STALL_SECONDS', '0'))
        stalled_receipt = None
        stalls = []
        if stretch_seconds:
            attempt_projection = pregame_cohorts.attempt_projection

            def stretch_projection(db, key, **kwargs):
                work = db.execute('SELECT receipt_sha256 FROM public.pregame_cohort_work WHERE id=%s', (key,)).fetchone()
                if work and work['receipt_sha256'] == stalled_receipt and not stalls:
                    stall = dict(receipt_sha256=stalled_receipt, started_at=clock().isoformat())
                    stalls.append(stall)
                    # Stretch measured post-commit work without holding any SQL lock.
                    sleep(stretch_seconds)
                    stall['released_at'] = clock().isoformat()
                    try:
                        return attempt_projection(db, key, **kwargs)
                    finally:
                        stall['finished_at'] = clock().isoformat()
                return attempt_projection(db, key, **kwargs)

            self.enterContext(patch.object(pregame_cohorts, 'attempt_projection', stretch_projection))

        def queue_body(index):
            transport.bodies.append(json.dumps(dict(success=True, data=events, fixture_response=index),
                                                separators=(',', ':')).encode())

        queue_body(0)
        with patch.object(worker, 'provider_status', wraps=worker.provider_status) as status_write:
            warmup = await monitor.dispatch(job, params, status)
        self.assertEqual(len(warmup.events), 2)
        status_write.assert_not_called()
        with self.connect() as db:
            state = db.execute("""SELECT state FROM current_row_state
                WHERE kind='source' AND identity='sportsgameodds'""").fetchone()['state']
            self.assertEqual((state['state'], state['reason_code']), ('available', 'sgo_page_received'))
        refs = prepare_page(warmup)
        self.assertEqual(len(refs), 104)
        self.assertNotIn('polymarket', {row['bookmaker_id'] for row in refs})
        trader = NativeTrading(self, connector=self.connect_with_runtime_limits, now=clock)
        observations = self.seed_native(clock())
        seeded = await asyncio.to_thread(trader.write, observations)
        self.assertEqual(seeded['published'], len(observations))

        native_hold = float(os.environ.get('PREDICT_SGO_REPLAY_NATIVE_LOCK_HOLD_SECONDS', '0'))
        native_stretch_active = True
        lock_holders = []
        if native_hold:
            publish = native_storage.publish

            def stretch_native_write(db, accepted, **kwargs):
                if native_stretch_active and accepted and not kwargs.get('reference_only') and len(lock_holders) < 2:
                    pid = db.execute('SELECT pg_backend_pid() AS pid').fetchone()['pid']
                    holder = dict(pid=pid, started_at=clock().isoformat(), affected_offers=len(accepted))
                    lock_holders.append(holder)
                    # Hold the real native publication lock during the fixture write.
                    db.execute('SELECT pg_sleep(%s)', (native_hold,))
                    holder['released_stretch_at'] = clock().isoformat()
                return publish(db, accepted, **kwargs)

            self.enterContext(patch.object(native_storage, 'publish', stretch_native_write))

        # A concurrent native refresh can consume the committed generation
        # before maintenance. Record the actual paired inputs it saw without
        # adding a maintenance receipt to an independently published book.
        paired, compare = {}, native_storage.audit

        def observe_inputs(record, book, rows):
            inputs = native_storage.delivery_inputs(record, rows)
            paired[contract_id(record), book['received_at']] = inputs
            return compare(record, book, rows)

        self.enterContext(patch.object(native_storage, 'audit', observe_inputs))
        visits, rows = [], []
        done = asyncio.Event()
        transport.started.clear()

        async def concurrent_native_writes():
            await transport.started.wait()
            await self.native_turns(trader, observations, visits, done)

        native = asyncio.create_task(concurrent_native_writes())
        try:
            for index, case in enumerate(PAGE_TURNS, 1):
                if case != 'confirmation':
                    for event in events:
                        book = event['odds'][HOME_SPREAD]['byBookmaker']['fanduel']
                        book.update(odds='+120' if case != 'recovery' else '-110',
                                    available=case != 'withdrawal', lastUpdatedAt=clock().isoformat())
                queue_body(index)
                if index == 3 and stretch_seconds:
                    stalled_receipt = sha256(transport.bodies[-1]).hexdigest()
                started = clock()
                page = await monitor.dispatch(job, params, status)
                finished = clock()
                digest = page.receipt_sha256
                preparation = next(row for row in reversed(self.service.sink.metrics['recent_sgo_preparations'])
                                   if row['receipt_sha256'] == digest)
                page_clock = next(row for row in reversed(worker.metrics['recent_page_clocks'])
                                  if row['receipt_sha256'] == digest)
                ref = next(row for row in prepare_page(page) if row['event_id'] == events[0]['eventID']
                           and row['facts']['odd_id'] == HOME_SPREAD and row['bookmaker_id'] == 'fanduel')
                with self.connect() as db:
                    stored = db.execute('SELECT revision,facts,checked_receipt_sha256 FROM sgo_quote_revision WHERE id=%s AND is_current',
                                        (ref['id'],)).fetchone()
                    accepted = db.execute('SELECT count(*) AS n FROM public.market_pull_receipt WHERE receipt_sha256=%s',
                                          (digest,)).fetchone()['n']
                    queued = db.execute('''SELECT event_id,receipt_id FROM native_trading_reference_pending
                        WHERE receipt_sha256=%s AND NOT completed''', (digest,)).fetchall()
                    inline = db.execute('''SELECT 1 FROM native_trading_snapshot
                        WHERE payload#>>'{sgo_delivery,receipt_sha256}'=%s LIMIT 1''', (digest,)).fetchone()
                self.assertEqual(accepted, 1)
                self.assertIsNone(inline)
                self.assertEqual({row['event_id'] for row in queued}, {event['eventID'] for event in events})
                self.assertEqual({row['receipt_id'] for row in queued}, {f"sgo:{page_clock['attempt_id']}"})
                self.assertEqual(stored['revision'], ref['revision'])
                self.assertEqual(stored['facts']['available'], case != 'withdrawal')
                self.assertEqual(stored['facts']['price_american'], '+120' if case in ('price_change', 'withdrawal') else '-110')
                self.assertEqual(stored['checked_receipt_sha256'], digest)
                self.assertEqual(preparation['dashboard_published_offers'], 0)
                turns = await asyncio.to_thread(self.drain_monitor_reference_work)
                with self.connect() as db:
                    # Count each offer once at its first publication of this
                    # generation. Later books keep the same reference stamp.
                    delivered = db.execute('''SELECT DISTINCT ON (s.offer_id) s.offer_id, s.created_at,
                            p.event_id, s.payload#>>'{book,received_at}' AS book_received,
                            s.payload#>>'{sgo_delivery,receipt_sha256}' AS maintenance_receipt,
                            s.payload#>'{sgo_delivery,inputs}'->%s AS input
                        FROM native_trading_reference_pending p JOIN native_trading_snapshot s
                          ON s.payload->>'reference_delivery_revision'=p.revision
                         AND s.payload#>>'{game_link,sgo_event_id}'=p.event_id
                        WHERE p.receipt_sha256=%s AND p.completed
                        ORDER BY s.offer_id,s.created_at,s.id''', (ref['id'], digest)).fetchall()
                self.assertEqual({item['offer_id'] for item in delivered}, set(observations))
                direct = [item for item in delivered if item['maintenance_receipt'] is None]
                self.assertEqual(sum(turns) + len(direct), len(observations))
                exact = [item for item in delivered if item['event_id'] == ref['event_id']]
                self.assertEqual(len(exact), 11)
                for item in exact:
                    self.assertGreater(item['created_at'], stamp(preparation['sql_committed_at']))
                    if item['maintenance_receipt'] is None:
                        item['input'] = paired[item['offer_id'], item['book_received']][ref['id']]
                    else:
                        self.assertEqual(item['maintenance_receipt'], digest)
                    self.assertEqual(item['input']['kind'], 'committed_reference')
                    self.assertEqual(item['input']['revision'], stored['revision'])
                    self.assertEqual(item['input']['available'], stored['facts']['available'])
                    self.assertEqual(item['input']['receipt_sha256'], digest)
                    self.assertEqual(stamp(item['input']['checked_at']), stamp(page.received_at))
                self.assertEqual(worker.metrics['original_receipt']['reason'], 'receipt_count_cap')
                self.assertEqual(preparation['records'], 36)
                self.assertEqual(preparation['event_frames'], 2)
                self.assertEqual(preparation['reference_rows'], 104)
                rows.append(dict(case=case, page_bytes=page.payload_bytes, started_at=started.isoformat(),
                    finished_at=finished.isoformat(), preparation=deepcopy(preparation),
                    page_clock=deepcopy(page_clock), transport=transport.receipts[-1],
                    quote_revision=stored['revision'], quote_available=stored['facts']['available'],
                    exact_work_kind='committed_reference', exact_work_offers=len(exact), direct_offers=len(direct), maintenance_turns=turns))
        finally:
            done.set()
            transport.started.set()
            await native
            native_stretch_active = False
        self.assertEqual(len({row['page_clock']['receipt_sha256'] for row in rows}), len(PAGE_TURNS))
        self.assertTrue(any(visit['published'] == 22 for visit in visits), visits)
        self.assertTrue(any(row['preparation']['dashboard_offers'] > 0 for row in rows if row['case'] == 'price_change'))
        self.assertEqual(worker.ledger.status(worker.window_id)['charged'], 2*(1+len(rows)))
        self.assertEqual(worker.ledger.status(worker.window_id)['held'], 0)
        report = dict(evidence='Authored shape-matched ordinary Monitor responses on disposable PostgreSQL',
            historical_shape_receipt=SLOW_WITNESS, transport_seconds=HTTP_SECONDS,
            native_cadence_seconds=NATIVE_CADENCE_SECONDS, archive_receipt_cap=original_receipts.MAX_RECEIPTS,
            independent_receipts=len(rows), receipts=rows, native_writes=visits,
            injected_post_commit_stall_seconds=stretch_seconds, projection_stalls=stalls,
            injected_native_lock_hold_seconds=native_hold, native_lock_holders=lock_holders)
        times = []
        for index, row in enumerate(rows):
            committed_at = row['preparation'].get('sql_committed_at')
            if committed_at:
                row['receipt_to_commit_seconds'] = elapsed(row['transport']['received_at'], committed_at)
                row['commit_to_worker_return_seconds'] = elapsed(committed_at, row['finished_at'])
                if index+1 < len(rows):
                    row['commit_to_next_http_seconds'] = elapsed(committed_at, rows[index+1]['transport']['transport_started_at'])
                times.append(row['receipt_to_commit_seconds'])
        if times:
            report['receipt_to_commit'] = dict(n=len(times), median=median(times),
                p95=sorted(times)[ceil(.95*len(times))-1], maximum=max(times))
        if native_hold:
            first = rows[0]['preparation']
            self.assertGreater(first['timings']['sgo_publication_lock_wait'], 0)
            self.assertEqual(len(lock_holders), 1)
            self.assertTrue(any(visit['reason'] == SGO_MONITOR_ADMISSION_PENDING for visit in visits))
        for event in events:
            event['odds'][HOME_SPREAD]['byBookmaker']['fanduel'].update(
                odds='+130', lastUpdatedAt=clock().isoformat(),
            )
        queue_body(len(PAGE_TURNS)+1)
        digest = sha256(transport.bodies[-1]).hexdigest()
        report['guard_and_publication'] = await self.verify_gate_and_publication(trader, observations, worker,
            lambda: monitor.dispatch(job, params, status), digest)
        if retained := os.environ.get('PREDICT_SGO_REPLAY_RETAINED_PAGE'):
            report['retained_page'] = await self.replay_retained(retained, transport, monitor, params, status)
        output = os.environ.get('PREDICT_CI_REPORT_ROOT')
        if output:
            Path(output, 'sgo-monitor-admission-replay.json').write_text(json.dumps(report, indent=2, default=str)+'\n')

    def _near_checkpoint(self):
        return False
