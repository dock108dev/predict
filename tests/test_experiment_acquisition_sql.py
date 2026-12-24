"""Real scheduler/store handoff in disposable SQL, with an accounted fake source."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch

from app.collection import experiment_acquisition as acquisition
from app.collection.background_work import BackgroundWork
from app.collection.sportsgameodds_adapter import parse_page
from app.collection.sportsgameodds_ledger import ObjectLedger
from app.collection.sportsgameodds_transport import PageResponse
from app.research import experiment
from app.storage.sportsgameodds_reference import prepare_page, prepare_frames, upsert_rows, upsert_frames
from tests.latest_board_fixture import SOCKET
from tests.pregame_fixture import PregameFixture, page
from tests.result_scope_fixture import durable_trade


def source_data(start, *, final=False, scores=False):
    data = deepcopy(page())
    event = data['data'][0]
    event['status'].update(startsAt=start.isoformat(), started=final, live=False,
                           completed=final, finalized=final, ended=final)
    for odd in event['odds'].values():
        base = next(iter(odd['byBookmaker'].values()))
        odd['byBookmaker'] = {book:dict(base, lastUpdatedAt=datetime.now(timezone.utc).isoformat())
                              for book in acquisition.BOOKS}
    if final or scores:
        event['teams']['home']['score'] = '100' if final else '0'
        event['teams']['away']['score'] = '90' if final else '0'
    return data


@skipUnless(SOCKET, 'Disposable PostgreSQL required')
class ExperimentAcquisitionSQL(PregameFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        with self.connect() as db:
            db.execute('TRUNCATE ev_experiment_record,ev_experiment_game,ev_experiment_task,ev_experiment_accounting CASCADE')
            db.execute('TRUNCATE market_pull,native_trading_reference_pending CASCADE')
            db.execute('INSERT INTO ev_experiment_accounting(singleton) VALUES(true)')
            db.execute('TRUNCATE research_record CASCADE')
        temporary = TemporaryDirectory(prefix='predict-experiment-')
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        memory = patch('app.collection.background_work.BACKGROUND', BackgroundWork(sampler=lambda:64*1024*1024))
        memory.start()
        self.addCleanup(memory.stop)

    def worker(self, data):
        import asyncio
        at = datetime.now(timezone.utc)
        ledger = ObjectLedger(self.directory/'ledger.sqlite3')
        reset = at+timedelta(days=10)
        ledger.create_window('account:window',limit=100000,initial_used=0,reserve=10000,
                             reset_at=reset,requests_per_minute=50)
        requested = []
        async def fetch(params, key):
            requested.append(params)
            return PageResponse(200,json.dumps(data).encode(),datetime.now(timezone.utc).isoformat(),None)
        async def usage():
            return dict(used=ledger.status('account:window')['charged'],limit=100000,reset_at=reset,
                        requests_per_minute=50,at=datetime.now(timezone.utc))
        async def publish_working(parsed, *, include_alternates):
            assert include_alternates
            rows = prepare_page(parsed)
            with self.connect() as db, db.transaction():
                upsert_rows(db, rows)
                upsert_frames(db, prepare_frames(parsed, rows))
            return dict(ingress_returned_at=datetime.now(timezone.utc).isoformat())
        service = SimpleNamespace(config=dict(enabled=True,aggregate_enabled=True,
            aggregate_provider='sportsgameodds',sports=['NBA']))
        worker=SimpleNamespace(service=service,controls=lambda:dict(stopped=False,source_paused=False),
            now=lambda:datetime.now(timezone.utc),ledger=ledger,window_id='account:window',
            collector=SimpleNamespace(account_usage=usage),transport=SimpleNamespace(fetch=fetch),
            request_lock=asyncio.Lock(),key='fixture-secret',metrics={},
            _publish=publish_working,
            original_response_root=self.directory/'originals',experiment_late_waiting=False,
            experiment_reserved_objects=0,experiment_reserved_requests=0,page_in_progress=False)
        service.workers={'sportsgameodds':worker}
        return service,worker,requested

    def frame(self, data):
        parsed=parse_page(json.dumps(data).encode(),datetime.now(timezone.utc).isoformat())
        rows=prepare_page(parsed)
        with self.connect() as db,db.transaction():
            upsert_rows(db,rows)
            upsert_frames(db,prepare_frames(parsed,rows))
        return parsed

    async def test_automatic_early_capture_is_new_guarded_receipt_and_never_moves(self):
        data=source_data(datetime.now(timezone.utc)+timedelta(hours=1))
        original=self.frame(data)
        service,worker,requests=self.worker(data)
        scheduler=acquisition.ExperimentAcquisition(service,connector=self.connect)
        with patch.object(acquisition,'connect',self.connect):
            await scheduler.tick()
            self.assertEqual(scheduler.progress['state'],'ready')
            with self.connect() as db:
                game=db.execute('SELECT * FROM ev_experiment_game').fetchone()
                self.assertIsNotNone(game['early_id'])
                frozen=game['early_id']
                detail=experiment.detail(db,game['id'])
                capture = db.execute("""SELECT details FROM public.market_pull
                    WHERE state='complete' AND request_scope->>'eventIDs'=%s""",
                    (game['source_event_id'],)).fetchone()['details']
                self.assertEqual(capture['checkpoint'], 'early')
                self.assertEqual(capture['checkpoint_identity'], dict(id=frozen, schedule_id=game['schedule_id']))
            self.assertEqual(detail['early']['status'],'captured')
            self.assertEqual(detail['early']['snapshot']['coverage']['requested']['bookmakers'],sorted(acquisition.BOOKS))
            self.assertTrue(detail['early']['snapshot']['coverage']['incomplete'])
            self.assertGreater(detail['early']['received_at'],original.events[0]['received_at'])
            self.assertLessEqual(detail['early']['requested_at'],detail['early']['received_at'])
            self.assertLessEqual(detail['early']['known_at'],detail['early']['persisted_at'])
            self.assertEqual(game['event']['discovery_kind'],'policy_activation_existing_game')
            await scheduler.tick()
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT early_id FROM ev_experiment_game').fetchone()['early_id'],frozen)
        self.assertEqual(len(requests),1)
        self.assertEqual(worker.ledger.status(worker.window_id)['charged'],1)

    async def test_paid_early_receipt_reaches_both_working_readers_when_research_is_full(self):
        from app.collection import current_database
        from app.collection.current_policy import DEFAULT
        from app.collection.current_service import CurrentService
        from app.collection.local_ownership import LocalOwnership
        from app.collection.runtime_status import RuntimeState
        from app.collection.sportsgameodds_worker import SportsGameOddsWorker
        from app.dashboard.current_state import CurrentStore
        from app.research import records
        from app.storage.native_trading_dashboard import current_offers
        from app.storage import native_trading
        from app.storage.native_trading_sgo_publication import drain_references
        from app.storage.store import stamp
        from tests.test_native_trading_sql import native_book
        from tests.test_paper_first_decision_wave_sql import fixture_campaign

        data = source_data(datetime.now(timezone.utc) + timedelta(hours=1))
        source_event, = data['data']
        event_id = source_event['eventID']
        start = stamp(source_event['status']['startsAt'])
        account_service, account, requests = self.worker(data)
        service = CurrentService(dict(DEFAULT, **account_service.config), directory=self.directory / 'current',
            ownership=LocalOwnership(self.directory / 'owner'), database_mode=True)
        service.dispatch = True
        service.store = CurrentStore(service)
        service.sink = current_database.DatabaseIngressSink(service.store, service.config)
        self.addAsyncCleanup(service.store.close)
        RuntimeState(self.connect).write(service)
        worker = SportsGameOddsWorker(service, transport=account.transport,
                                     ledger_path=self.directory / 'ledger.sqlite3')
        worker.ledger, worker.window_id = account.ledger, account.window_id
        worker.collector, worker.key = account.collector, account.key
        worker.expected_reset_day = None
        service.workers['sportsgameodds'] = worker

        # Start with an exact native offer and just one trusted sportsbook.
        # Only the paid page can furnish the remaining sportsbook evidence.
        initial = deepcopy(data)
        for odd in initial['data'][0]['odds'].values():
            odd['byBookmaker'] = {'fanduel': odd['byBookmaker']['fanduel']}
        original = parse_page(json.dumps(initial).encode(), worker.now().isoformat())
        self.enterContext(patch.object(acquisition, 'connect', self.connect))
        self.enterContext(patch.object(current_database, 'connect', self.connect))
        with self.connect() as db:
            db.execute('TRUNCATE native_trading_offer,native_trading_book_summary,native_trading_snapshot')
        await worker._publish(original, include_alternates=True)
        with self.connect() as db:
            _, book = native_book(db, worker.now())
            book['_record']['comparison_source_metadata']['alternate'] = False
            book['receipts'] = [dict(source='novig_public_v3', status=200)]
            self.assertEqual(native_trading.publish(db, {'native': book}, at=worker.now())['published'], 1)
            baseline = db.execute('SELECT id,snapshot_id,net_ev FROM public.native_trading_offer').fetchone()
        self.assertIsNone(baseline['net_ev'])

        scheduler = acquisition.ExperimentAcquisition(service, connector=self.connect)
        scheduler._prepare(worker.now())
        scheduler.last_discovery = worker.now()
        with self.connect() as db:
            target = start - timedelta(minutes=10)
            campaign = fixture_campaign(db, target)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            usage = records.retention_usage(db)
        # The manifest fits. The real research admission refuses the checkpoint
        # when its independently reserved late packet cannot fit. The original
        # archive is also full, so Data must rely on the accepted receipt row.
        cap = usage['total'] + usage['reserved'] + experiment.MIN_CHECKPOINT_RUNWAY
        from app.collection import original_receipts
        capture_original = original_receipts.capture
        with (patch.object(records, 'TOTAL_BYTE_CAP', cap),
              patch.object(original_receipts, 'capture',
                           side_effect=lambda *a, **kw: capture_original(*a, **kw, max_receipts=0)),
              patch.object(worker, '_publish', wraps=worker._publish) as working):
            self.assertTrue(await scheduler.tick())

        working.assert_awaited_once()
        paid_page, = working.await_args.args
        self.assertEqual(len(requests), 1)
        status = worker.ledger.status(worker.window_id)
        self.assertEqual((status['charged'], status['held']), (1, 0))
        self.assertEqual(scheduler.progress['last_failure']['reason'], 'research_retention_capacity')
        self.assertEqual(worker.metrics['early_checkpoint_working_admission']['state'], 'committed')
        self.assertEqual(worker.metrics['experiment_original_receipt']['reason'], 'receipt_count_cap')
        import sqlite3

        with sqlite3.connect(worker.ledger.path) as ledger_db:
            self.assertEqual(ledger_db.execute('''SELECT t.lane,t.parse_state,t.item_count,t.retention_state,
                t.retention_reason,t.retention_lane,r.status,r.charged
                FROM sgo_request_trace t JOIN sgo_object_reservation r ON r.id=t.reservation_id
                WHERE t.reservation_id=?''', (paid_page.attempt_id,)).fetchone(),
                ('checkpoint_early','accepted',1,'not_retained','receipt_count_cap','ordinary','resolved',1))
        self.assertEqual(original_receipts.lookup(paid_page.receipt_sha256,
            root=worker.original_response_root)['reason'], 'original_response_not_recorded')
        self.assertGreater(paid_page.received_at, original.events[0]['received_at'])
        preparation = service.sink.metrics['recent_sgo_preparations'][-1]
        self.assertEqual((preparation['dashboard_queued_events'], preparation['dashboard_published_offers']), (1, 0))
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT snapshot_id FROM public.native_trading_offer').fetchone()['snapshot_id'],
                             baseline['snapshot_id'])
            self.assertEqual(drain_references(db, at=worker.now())['published'], 1)
        with self.connect() as db:
            task = db.execute("""SELECT t.state,t.last_reason,g.early_id FROM public.ev_experiment_task t
                JOIN public.ev_experiment_game g ON g.id=t.game_id
                WHERE t.checkpoint='early' AND g.source_event_id=%s""",
                (event_id,)).fetchone()
            self.assertEqual(task, dict(state='refused', last_reason='research_retention_capacity', early_id=None))
            receipt = db.execute("""SELECT p.state,p.details->>'reason' AS reason,
                r.attempt_id,r.receipt_sha256,r.received_at,r.membership
                FROM market_pull p JOIN market_pull_receipt r USING (pull_id) WHERE p.pull_id=%s""",
                (paid_page.pull_id,)).fetchone()
            self.assertEqual(receipt, dict(state='failed', reason='research_retention_capacity',
                attempt_id=paid_page.attempt_id, receipt_sha256=paid_page.receipt_sha256,
                received_at=stamp(paid_page.received_at),
                membership=dict(event_ids=[event_id], next_cursor_present=bool(paid_page.next_cursor))))
            head = db.execute('''SELECT o.snapshot_id,s.payload FROM public.native_trading_offer o
                JOIN public.native_trading_snapshot s ON s.id=o.snapshot_id''').fetchone()
            self.assertNotEqual(head['snapshot_id'], baseline['snapshot_id'])
            self.assertEqual(head['payload']['sgo_delivery']['receipt_sha256'], paid_page.receipt_sha256)
            receipt_id = f'sgo:{paid_page.attempt_id}'
            self.assertEqual(head['payload']['sgo_delivery']['receipt_id'], receipt_id)
            item = db.execute('''SELECT disposition,destinations FROM public.receipt_audit_item
                WHERE receipt_id=%s AND locator=%s''', (receipt_id, event_id)).fetchone()
            self.assertEqual(item['disposition'], 'admitted')
            reference_destinations = {(link['id'],link['revision']) for link in item['destinations']['links']
                                      if link['kind']=='reference' and link['revision']}
            prices = head['payload']['reference']['required_input_prices']
            paid_inputs = {(price['input_id'],price['input_revision']) for price in prices
                           if price.get('acquisition', {}).get('attempt_id') == paid_page.attempt_id}
            self.assertTrue(paid_inputs)
            self.assertTrue(paid_inputs <= reference_destinations)
            self.assertEqual(db.execute('SELECT receipts FROM public.receipt_audit_use WHERE revision=%s',
                                        (head['snapshot_id'],)).fetchone()['receipts'], [receipt_id])
            now = worker.now()
            dashboard = native_trading.dashboard(db, at=now, until=start + timedelta(minutes=1),
                live_projection=True, focused=True, view='upcoming', pins=[baseline['id']])
            visible, = dashboard['tracked_offers']
            seen, = current_offers(db, at=now, games={(event_id, start)}, paper=True)
            self.assertEqual((visible['revision'], seen['snapshot_id']), (head['snapshot_id'],) * 2)
            self.assertIsNotNone(seen['reference'])
            self.assertTrue(seen['executable'], seen.get('quote_authority'))
            trail = db.execute('SELECT * FROM public.paper_t10_trail WHERE campaign_id=%s', (campaign,)).fetchone()
            self.assertEqual(trail['sportsbook_received_at'], stamp(paid_page.received_at))
            self.assertEqual(trail['working_disposition'], 'working_admitted')
            self.assertEqual(trail['offer_revision'], head['snapshot_id'])
            self.assertIsNotNone(trail['offer_committed_at'])

        withdrawn_at = worker.now()
        for odd in source_event['odds'].values():
            for price in odd['byBookmaker'].values():
                price.update(available=False, lastUpdatedAt=withdrawn_at.isoformat())
        withdrawal = parse_page(json.dumps(data).encode(), withdrawn_at.isoformat())
        await worker._publish(withdrawal, include_alternates=True)
        with self.connect() as db:
            self.assertEqual(drain_references(db, at=worker.now())['published'], 1)
            withdrawn = db.execute('SELECT snapshot_id,net_ev FROM public.native_trading_offer').fetchone()
            self.assertNotEqual(withdrawn['snapshot_id'], head['snapshot_id'])
            self.assertIsNone(withdrawn['net_ev'])
        await worker._publish(paid_page, include_alternates=True)
        self.assertEqual(service.sink.metrics['recent_sgo_preparations'][-1]['dashboard_published_offers'], 0)
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT snapshot_id,net_ev FROM public.native_trading_offer').fetchone(),
                             withdrawn)
        self.assertEqual(len(requests), 1)
        self.assertEqual(worker.ledger.status(worker.window_id)['charged'], 1)

    async def test_protected_late_receipt_reaches_novig_screen_after_original_commit(self):
        from fractions import Fraction

        from app.collection import current_database
        from app.collection.current_policy import DEFAULT
        from app.collection.current_service import CurrentService
        from app.collection.local_ownership import LocalOwnership
        from app.collection.runtime_status import RuntimeState
        from app.collection.sportsgameodds_worker import SportsGameOddsWorker
        from app.dashboard.current_state import CurrentStore
        from app.storage import native_trading
        from app.storage.native_trading_paper import paper_offers
        from app.storage.native_trading_sgo_publication import drain_references
        from app.storage.store import stamp
        from tests.test_native_trading_sql import native_book

        now = datetime.now(timezone.utc)
        start = now + timedelta(minutes=9, seconds=57)
        data = source_data(start)
        event_id = data['data'][0]['eventID']
        initial = deepcopy(data)
        for odd in initial['data'][0]['odds'].values():
            odd['byBookmaker'] = {'fanduel': odd['byBookmaker']['fanduel']}
        original = self.frame(initial)
        account_service, account, requests = self.worker(data)
        service = CurrentService(dict(DEFAULT, **account_service.config), directory=self.directory / 'current',
            ownership=LocalOwnership(self.directory / 'owner'), database_mode=True)
        service.dispatch = True
        service.store = CurrentStore(service)
        service.sink = current_database.DatabaseIngressSink(service.store, service.config)
        self.addAsyncCleanup(service.store.close)
        RuntimeState(self.connect).write(service)
        worker = SportsGameOddsWorker(service, transport=account.transport,
                                     ledger_path=self.directory / 'ledger.sqlite3')
        worker.ledger, worker.window_id = account.ledger, account.window_id
        worker.collector, worker.key = account.collector, account.key
        worker.expected_reset_day = None
        service.workers['sportsgameodds'] = worker
        self.enterContext(patch.object(acquisition, 'connect', self.connect))
        self.enterContext(patch.object(current_database, 'connect', self.connect))

        await worker._publish(original, include_alternates=True)
        at = worker.now()
        with self.connect() as db:
            db.execute('TRUNCATE native_trading_offer,native_trading_book_summary,native_trading_snapshot')
            _, book = native_book(db, at, source_event_id=event_id)
            book['_record']['comparison_source_metadata']['alternate'] = False
            book['receipts'] = [dict(source='novig_public_v3', status=200)]
            self.assertEqual(native_trading.publish(db, {'native': book}, at=at)['published'], 1)
            baseline_revision = db.execute('SELECT snapshot_id FROM public.native_trading_offer').fetchone()['snapshot_id']
            early = now - timedelta(minutes=10)
            experiment.discover(db, [acquisition.event_metadata(original.events[0], original.receipt_sha256)], at=early)
            claim, = experiment.due(db, at=early, limit=1)
            experiment.fail_checkpoint(db, claim['game_id'], 'early', 'fixture_early_unavailable',
                                       token=claim['token'], at=early)

        def screen(db):
            return paper_offers(db, game=(event_id, start), at=worker.now(), minimum_ev=Fraction(3, 100),
                                observed=True, venue='novig', require_execution_authority=True)

        scheduler = acquisition.ExperimentAcquisition(service, connector=self.connect)
        self.assertTrue(await scheduler.tick())
        self.assertTrue(acquisition.late_protection_active(worker))
        queued, = scheduler.late_working_pages
        _, _, paid_page = queued
        with self.connect() as db:
            pull = db.execute('SELECT state,details FROM public.market_pull WHERE pull_id=%s', (paid_page.pull_id,)).fetchone()
            self.assertEqual(pull['state'], 'complete')
            self.assertIsNotNone(pull['details']['checkpoint_identity']['id'])
            self.assertNotIn('working_receipt_attempt', pull['details'])
            before = screen(db)
            self.assertEqual(before.rejections, {'reference_two_trusted_books_required': 1})

        # Allow the already-fetched page to enter working ingress after the
        # protected reservation closes, with the game still in T−10.
        worker.experiment_late_windows = ()
        self.assertTrue(await scheduler.tick())
        self.assertEqual(worker.metrics['late_checkpoint_working_admission']['state'], 'committed')
        self.assertEqual(len(requests), 1)
        settled = worker.ledger.status(worker.window_id)
        self.assertEqual((settled['charged'], settled['held']), (1, 0))
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT snapshot_id FROM public.native_trading_offer').fetchone()['snapshot_id'],
                             baseline_revision)
            pending = db.execute('''SELECT receipt_sha256,received_at,completed
                FROM public.native_trading_reference_pending WHERE event_id=%s''', (event_id,)).fetchone()
            self.assertEqual(pending, dict(receipt_sha256=paid_page.receipt_sha256,
                                          received_at=stamp(paid_page.received_at), completed=False))
            self.assertFalse(screen(db).candidates)
            details = db.execute('SELECT details FROM public.market_pull WHERE pull_id=%s', (paid_page.pull_id,)).fetchone()['details']
            self.assertEqual(details['checkpoint_identity'], pull['details']['checkpoint_identity'])
            self.assertEqual(details['timings'], pull['details']['timings'])
            self.assertEqual(details['working_receipt_attempt'], paid_page.attempt_id)
        with self.connect() as db, db.transaction():
            self.assertEqual(drain_references(db, at=worker.now())['published'], 1)
        with self.connect() as db:
            candidate, = screen(db).candidates
            self.assertNotEqual(candidate['snapshot_id'], baseline_revision)
            self.assertEqual(candidate['book']['valid_until'], book['valid_until'])
            self.assertEqual(candidate['quote_authority']['reference_checked_at'], stamp(paid_page.received_at))

        # An older queued generation is discarded even if the runtime has
        # already reopened before the acquisition owner next checks Stop.
        scheduler.late_working_pages.append(queued)
        service.ingress.revoke()
        with patch.object(worker, '_publish', wraps=worker._publish) as working:
            self.assertTrue(await scheduler.tick())
        working.assert_not_awaited()
        self.assertEqual(worker.metrics['late_checkpoint_working_admission']['reason'], 'working_ingress_revoked')

    def late_pair(self):
        return self.late_window(2)

    def late_window(self, count):
        at = datetime.now(timezone.utc)
        start = at + timedelta(minutes=10) - timedelta(seconds=2)
        base = source_data(start)
        bodies = {}
        for index in range(count):
            body = deepcopy(base)
            body['data'][0]['eventID'] += f'-{index}'
            bodies[body['data'][0]['eventID']] = body
        events = []
        for body in bodies.values():
            parsed = self.frame(body)
            events.append(acquisition.event_metadata(parsed.events[0], parsed.receipt_sha256))

        known_early = at - timedelta(minutes=10)
        with self.connect() as db:
            experiment.discover(db, events, at=known_early)
            while claims := experiment.due(db, at=known_early, limit=count):
                for claim in claims:
                    experiment.fail_checkpoint(db, claim['game_id'], 'early', 'fixture_early_unavailable',
                                               token=claim['token'], at=known_early)
        return at, bodies

    async def test_unreported_zero_blocks_protected_pull_and_persists_first_account_fact(self):
        from app.collection.sportsgameodds_worker import SportsGameOddsWorker

        _, bodies = self.late_window(1)
        source_event_id, = bodies
        service, fixture, requested = self.worker(bodies[source_event_id])
        service.dispatch, service.globally_stopped, service.paused_sources = True, False, set()
        used = 40

        async def usage(_):
            return dict(used=used, limit=100000, reset_at=None, requests_per_minute=50, at=fixture.now(),
                        intervals={'per-month': dict(max_objects=100000, used_objects=used, used_requests=0)})

        worker = SportsGameOddsWorker(service, key_loader=lambda: 'fixture-secret', usage_reader=usage,
            transport=fixture.transport, ledger_path=self.directory/'managed.sqlite',
            study_path=self.directory/'study.sqlite', now=fixture.now)
        service.workers['sportsgameodds'] = worker
        await worker.initialize()
        worker.ledger.reserve(worker.window_id, 'prior-unknown', objects=3, now=worker.now())
        worker.ledger.interrupt('prior-unknown', evidence='fixture undecided')
        before = worker.ledger.interruptions(worker.window_id)
        used = 0
        scheduler = acquisition.ExperimentAcquisition(service, connector=self.connect)
        with (patch.object(acquisition, 'connect', self.connect),
              patch('app.collection.sportsgameodds_schedule.current_expected_reset_boundary', return_value=None)):
            self.assertTrue(await scheduler.tick())

        self.assertEqual(requested, [])
        self.assertEqual(worker.ledger.interruptions(worker.window_id), before)
        self.assertEqual(worker.ledger.status(worker.window_id)['charged'], 0)
        self.assertEqual(worker.metrics['account_admission']['fact'], 'provider_usage_below_ledger_floor')
        with self.connect() as db:
            task = db.execute("""SELECT t.* FROM ev_experiment_task t
                JOIN ev_experiment_game g ON g.id=t.game_id
                WHERE t.checkpoint='late' AND g.source_event_id=%s""", (source_event_id,)).fetchone()
            attempt = db.execute("""SELECT id FROM ev_experiment_record WHERE game_id=%s
                AND checkpoint='late' AND kind='attempt'""", (task['game_id'],)).fetchone()['id']
            index = experiment._closure(db, [attempt])
            saved = experiment._value(index[attempt], index)
            pull, = db.execute("""SELECT p.state,p.details,r.attempt_id FROM market_pull p
                LEFT JOIN market_pull_receipt r USING(pull_id)
                WHERE p.pull_id=%s AND p.request_scope->>'eventIDs'=%s
                  AND p.requested_at BETWEEN %s AND %s""",
                (saved['details']['pull_id'], source_event_id, task['target_at'], task['deadline_at'])).fetchall()
        self.assertEqual((task['state'], task['last_reason'], task['attempts']),
                         ('missed', 'sgo_account_usage_unreconciled', 1))
        self.assertEqual(saved['schedule_id'], task['schedule_id'])
        self.assertFalse(saved['dispatched'])
        self.assertEqual(pull['state'], 'refused')
        self.assertIsNone(pull['attempt_id'])
        self.assertIsNone(pull['details']['dispatch_at'])
        self.assertNotIn('usage_ready_at', pull['details']['timings'])
        self.assertEqual(saved['details']['account_admission'], pull['details']['account_admission'])
        self.assertEqual(saved['details']['account_admission']['fact'], 'provider_usage_below_ledger_floor')

    async def test_simultaneous_late_tasks_exclude_ordinary_discovery_and_keep_stage_clocks(self):
        import asyncio

        from app.collection.activity_collector import ActivityBudgetDelayed
        from app.collection.experiment_depth import ExperimentDepth
        from app.collection.original_receipts import MAX_RECEIPTS, read, status, writable
        from app.collection.sportsgameodds_worker import SportsGameOddsWorker
        from app.research import records
        from app.research.capture_forecast import late_capture_forecast
        from app.storage import acquisition_snapshot

        members = 16
        at, bodies = self.late_window(members)
        required = members * experiment.late_checkpoint_bytes('NBA')
        with self.connect() as db:
            ordinary_request = dict(leagueID='NBA', oddID=','.join(sorted(acquisition.ODD_IDS)), limit=2)
            ordinary_pull = acquisition_snapshot.begin(db, ordinary_request, at=at)
            usage = records.retention_usage(db)
            headroom = required + experiment.LATE_STORAGE_METADATA_RUNWAY
            cap = usage['total'] + usage['reserved'] + headroom
            before = late_capture_forecast(db, at=at - timedelta(seconds=5), headroom_bytes=headroom)
            self.assertEqual(len(before['windows']), 1)
            self.assertEqual(before['windows'][0]['planned_event_requests'], 1)
            self.assertEqual(before['windows'][0]['planned_batch_sizes'], [members])
            self.assertEqual(before['scheduled_eligible_storage_top_up_bytes'], required)
            self.assertEqual(before['windows'][0]['headroom_after_eligible_top_ups_bytes'], 0)
            with (patch.object(records, 'TOTAL_BYTE_CAP', cap), db.transaction()):
                records._writer_lock(db)
                with self.assertRaisesRegex(ValueError, 'research_retention_capacity'):
                    records._record(db, 'observation', {'reason': 'optional save before claim'})

        service, worker, _ = self.worker(next(iter(bodies.values())))
        with writable(worker.original_response_root) as manifest:
            manifest.executemany('INSERT INTO receipt VALUES (?,?,?,?)',
                                 ((str(i), '', at.isoformat(), '{}') for i in range(MAX_RECEIPTS)))
        service.activity_mode_enabled = True
        calls = []
        fetching = asyncio.Event()

        async def fetch(params, _credential):
            members = params['eventIDs'].split(',')
            calls.append(members)
            self.assertEqual(params['limit'], len(members))
            fetching.set()
            await asyncio.sleep(0.03)
            result = dict(success=True, data=[bodies[eid]['data'][0] for eid in members])
            return PageResponse(200, json.dumps(result).encode(), worker.now().isoformat(), None)

        worker.transport.fetch = fetch
        scheduler = acquisition.ExperimentAcquisition(service, connector=self.connect)
        optional = ExperimentDepth(service)

        async def missing_public_book(*_args):
            await fetching.wait()
            raise TimeoutError('fixture public venue timeout')

        async def other_venues(*_args):
            return {}

        with (patch.object(acquisition, 'connect', self.connect),
              patch.object(records, 'TOTAL_BYTE_CAP', cap),
              patch.object(optional, '_market_reads', missing_public_book),
              patch('app.collection.experiment_depth.failure')):
            running = asyncio.create_task(scheduler.tick())
            venue = asyncio.create_task(optional._observe(None, SimpleNamespace(read_native=other_venues),
                {}, {}, worker.now() + timedelta(seconds=1)))
            await asyncio.wait_for(fetching.wait(), timeout=5)
            with self.connect() as db:
                from app.research import evidence_publication

                usage = records.retention_usage(db)
                self.assertEqual(usage['market_page_reserved_bytes'], acquisition_snapshot.ORDINARY_PAGE_BYTES)
                self.assertLess(cap - usage['total'] - usage['reserved'], experiment.late_checkpoint_bytes('NBA'))
                with self.assertRaisesRegex(evidence_publication.PublicationDeferred, 'protected_tminus10_capture_due'):
                    with db.transaction():
                        evidence_publication.admit(db, 1024)
                self.assertTrue(acquisition_snapshot.renew_ordinary_page(db, ordinary_pull))
            with self.assertRaisesRegex(ActivityBudgetDelayed, 'sgo_request_in_flight'):
                await SportsGameOddsWorker._fetch(worker, {'leagueID': 'NCAAB'})
            self.assertEqual(await venue, ({}, {'novig': 'unavailable'}))
            self.assertTrue(await running)
            # Exercise a pressure refresh even on a fast runner. All claims
            # settled, but the declared window still protects related work.
            scheduler.last_discovery -= timedelta(seconds=acquisition.DISCOVERY_SECONDS)
            self.assertFalse(await scheduler.tick())
            self.assertEqual(worker.experiment_reserved_objects, 0)
            self.assertEqual(worker.experiment_reserved_requests, 0)
            self.assertTrue(acquisition.late_protection_active(worker))

        self.assertEqual(len(calls), 1)
        self.assertCountEqual(calls[0], bodies)
        settled = worker.ledger.status(worker.window_id)
        self.assertEqual(settled['charged'], members)
        self.assertEqual(settled['held'], 0)
        with self.connect() as db:
            pulls = list(db.execute("""SELECT p.request_scope,p.details,r.attempt_id,r.receipt_sha256,r.membership
                FROM market_pull p JOIN market_pull_receipt r USING (pull_id)
                WHERE p.state='complete' AND p.details ? 'timings'"""))
            states = list(db.execute("""SELECT t.state,t.attempts,g.late_reserved_bytes FROM ev_experiment_task t
                JOIN ev_experiment_game g ON g.id=t.game_id WHERE checkpoint='late'"""))
            acquisition_snapshot.finish(db, ordinary_pull, 'cancelled')
            self.assertEqual(records.retention_usage(db)['market_page_reserved_bytes'], 0)
        self.assertEqual(states, [dict(state='captured', attempts=1, late_reserved_bytes=0)] * members)
        self.assertEqual(len(pulls), members)
        self.assertEqual(len({row['attempt_id'] for row in pulls}), 1)
        self.assertEqual(len({row['receipt_sha256'] for row in pulls}), 1)
        self.assertEqual(len({row['details']['original_response']['id'] for row in pulls}), 1)
        original, raw = read(pulls[0]['details']['original_response']['id'], root=worker.original_response_root)
        self.assertEqual(original['receipt_sha256'], pulls[0]['receipt_sha256'])
        self.assertEqual(original['retention_lane'], 'protected_tminus10')
        original_usage = status(root=worker.original_response_root)
        self.assertEqual(original_usage['captured_receipts'], MAX_RECEIPTS)
        self.assertEqual(original_usage['protected_tminus10']['captured_receipts'], 1)
        self.assertCountEqual([event['eventID'] for event in json.loads(raw)['data']], bodies)
        for row in pulls:
            self.assertEqual(row['membership']['event_ids'], [row['request_scope']['eventIDs']])
            self.assertCountEqual(row['membership']['physical_event_ids'], bodies)
            clocks = row['details']['timings']
            ordered = [datetime.fromisoformat(clocks[key]) for key in (
                'claimed_at', 'lane_entered_at', 'manifest_ready_at', 'usage_requested_at',
                'response_received_at', 'original_retention_finished_at', 'parse_finished_at',
                'calculation_finished_at', 'projection_ready_at', 'checkpoint_recorded_at')]
            self.assertEqual(ordered, sorted(ordered))
            self.assertLessEqual(at - timedelta(seconds=2), ordered[0])
            checked = datetime.fromisoformat(clocks['persistence_checked_at'])
            observed = datetime.fromisoformat(clocks['commit_observed_at'])
            self.assertLessEqual(ordered[-1], checked)
            self.assertLessEqual(checked, observed)
            self.assertLessEqual(observed, at + timedelta(seconds=58))

        with self.connect() as db:
            before = list(db.execute('SELECT late_id,comparison_id FROM ev_experiment_game ORDER BY id'))
        self.assertTrue(all(row['late_id'] and row['comparison_id'] is None for row in before))
        restarted = acquisition.ExperimentAcquisition(service, connector=self.connect)
        worker.experiment_late_windows = ()
        self.assertFalse(await restarted.tick())
        self.assertTrue(acquisition.late_protection_active(worker))
        self.assertIsNone(restarted._compare_pending(worker))
        # Model the end of the protected period without changing either saved
        # checkpoint clock. A new scheduler drains the durable derived work.
        after_deadline = (
            max(deadline for _, deadline in worker.experiment_late_windows) + datetime.resolution
        )
        with patch.object(worker, 'now', return_value=after_deadline):
            for _ in range(members):
                self.assertIsNotNone(restarted._compare_pending(worker))
            self.assertIsNone(restarted._compare_pending(worker))
        self.assertEqual(len(calls), 1)
        with self.connect() as db:
            after = list(db.execute('SELECT late_id,comparison_id FROM ev_experiment_game ORDER BY id'))
        self.assertEqual([row['late_id'] for row in before], [row['late_id'] for row in after])
        self.assertTrue(all(row['comparison_id'] for row in after))

    async def test_partial_batch_saves_exact_member_without_paid_retry_after_restart(self):
        _, bodies = self.late_pair()
        returned, missing = bodies
        partial = dict(bodies[returned], nextCursor='fixture-opaque-cursor')
        service, worker, requests = self.worker(partial)
        scheduler = acquisition.ExperimentAcquisition(service, connector=self.connect)
        with patch.object(acquisition, 'connect', self.connect):
            self.assertTrue(await scheduler.tick())
            resumed = acquisition.ExperimentAcquisition(service, connector=self.connect)
            self.assertFalse(await resumed.tick())
        self.assertEqual(len(requests), 1)
        self.assertCountEqual(requests[0]['eventIDs'].split(','), bodies)
        self.assertEqual(worker.ledger.status(worker.window_id)['charged'], 1)
        with self.connect() as db:
            rows = {row['source_event_id']:row for row in db.execute("""
                SELECT g.source_event_id,t.state,t.last_reason,t.attempts
                FROM ev_experiment_task t JOIN ev_experiment_game g ON g.id=t.game_id
                WHERE t.checkpoint='late'""")}
        self.assertEqual(rows[returned]['state'], 'captured')
        self.assertEqual(rows[missing]['state'], 'missed')
        self.assertEqual(rows[missing]['last_reason'], 'experiment_event_not_returned')
        self.assertEqual([row['attempts'] for row in rows.values()], [1, 1])

    async def test_batch_retains_uncertain_objects_and_does_not_redispatch_after_restart(self):
        from app.collection.sportsgameodds_transport import TransportFailure

        _, bodies = self.late_pair()
        service, worker, _ = self.worker(next(iter(bodies.values())))
        calls = []

        async def fail_after_dispatch(params, _key):
            calls.append(params['eventIDs'].split(','))
            raise TransportFailure('provider request outcome uncertain')

        worker.transport.fetch = fail_after_dispatch
        scheduler = acquisition.ExperimentAcquisition(service, connector=self.connect)
        with patch.object(acquisition, 'connect', self.connect):
            self.assertTrue(await scheduler.tick())
            resumed = acquisition.ExperimentAcquisition(service, connector=self.connect)
            self.assertFalse(await resumed.tick())
        self.assertEqual(len(calls), 1)
        self.assertCountEqual(calls[0], bodies)
        status = worker.ledger.status(worker.window_id)
        self.assertEqual((status['charged'], status['interrupted']), (0, 2))
        with self.connect() as db:
            states = list(db.execute("SELECT state,attempts,last_reason FROM ev_experiment_task WHERE checkpoint='late'"))
        self.assertEqual(states, [dict(state='missed', attempts=1, last_reason='provider request outcome uncertain')] * 2)

    async def test_paid_batch_storage_refusal_preserves_the_original_attempt(self):
        from app.collection import current_storage_policy
        from app.collection.original_receipts import read

        at, bodies = self.late_pair()
        response = dict(success=True, data=[body['data'][0] for body in bodies.values()])
        service, worker, requests = self.worker(response)
        scheduler = acquisition.ExperimentAcquisition(service, connector=self.connect)
        original_fetch = worker.transport.fetch

        async def fetch_with_later_storage_pressure(params, key):
            page = await original_fetch(params, key)
            with self.connect() as db:
                current_storage_policy.SQL_BYTE_CAP = current_storage_policy.sql_usage(db)
            return page

        worker.transport.fetch = fetch_with_later_storage_pressure
        with (patch.object(acquisition, 'connect', self.connect),
              patch.object(current_storage_policy, 'SQL_BYTE_CAP', current_storage_policy.SQL_BYTE_CAP)):
            self.assertTrue(await scheduler.tick())
            resumed = acquisition.ExperimentAcquisition(service, connector=self.connect)
            self.assertFalse(await resumed.tick())
        request, = requests
        self.assertCountEqual(request['eventIDs'].split(','), bodies)
        ledger = worker.ledger.status(worker.window_id)
        self.assertEqual((ledger['charged'], ledger['held'], ledger['interrupted']), (2, 0, 0))
        with self.connect() as db:
            pulls = list(db.execute("""SELECT details FROM market_pull WHERE state='failed'
                AND requested_at >= %s AND request_scope->>'eventIDs'=ANY(%s)""", (at, list(bodies))))
            tasks = list(db.execute('''SELECT t.state,t.attempts,t.last_reason,g.late_reserved_bytes
                FROM ev_experiment_task t JOIN ev_experiment_game g ON t.game_id=g.id
                WHERE t.checkpoint='late' '''))
        self.assertEqual(tasks, [dict(state='refused', attempts=1, last_reason='research_sql_runway',
                                      late_reserved_bytes=0)] * 2)
        self.assertEqual(len(pulls), 2)
        detail = pulls[0]['details']
        self.assertEqual({row['details']['attempt_id'] for row in pulls}, {detail['attempt_id']})
        self.assertEqual({row['details']['dispatch_at'] for row in pulls}, {detail['dispatch_at']})
        self.assertEqual(detail['batch']['charged_objects'], 2)
        self.assertEqual(detail['batch']['paid_event_requests'], 1)
        with worker.ledger._connect() as db:
            charge = db.execute('''SELECT status,charged,response_sha256 FROM sgo_object_reservation
                JOIN sgo_request_trace ON id=reservation_id WHERE id=?''', (detail['attempt_id'],)).fetchone()
        self.assertEqual(charge, ('resolved', 2, detail['receipt_sha256']))
        witness, raw = read(detail['original_response']['id'], root=worker.original_response_root)
        self.assertEqual(witness['receipt_sha256'], detail['receipt_sha256'])
        self.assertLessEqual(datetime.fromisoformat(detail['dispatch_at']), datetime.fromisoformat(witness['received_at']))
        self.assertEqual(json.loads(raw), response)

    async def test_paid_late_batch_with_damaged_original_settles_before_refusing_evidence(self):
        from app.collection.original_receipts import PROTECTED_DIRECTORY, capture, lookup

        at, bodies = self.late_pair()
        data = dict(success=True, data=[body['data'][0] for body in bodies.values()])
        service, worker, requests = self.worker(data)
        original_fetch = worker.transport.fetch

        async def fetch(params, key):
            page = await original_fetch(params, key)
            capture(params, page, root=worker.original_response_root, protected=True)
            payload, = (worker.original_response_root / PROTECTED_DIRECTORY).glob('*.json.gz')
            damaged = bytearray(payload.read_bytes())
            damaged[10] |= 0b110
            payload.write_bytes(damaged)
            return page

        worker.transport.fetch = fetch
        scheduler = acquisition.ExperimentAcquisition(service, connector=self.connect)
        with patch.object(acquisition, 'connect', self.connect):
            self.assertTrue(await scheduler.tick())
            self.assertFalse(await scheduler.tick())
        request, = requests
        self.assertCountEqual(request['eventIDs'].split(','), bodies)
        accounting = worker.ledger.status(worker.window_id)
        self.assertEqual((accounting['charged'], accounting['held'], accounting['interrupted']), (2, 0, 0))
        with self.connect() as db:
            tasks = list(db.execute("SELECT state,attempts,last_reason FROM ev_experiment_task WHERE checkpoint='late'"))
            pulls = list(db.execute("SELECT details FROM market_pull WHERE state='failed' AND requested_at>=%s", (at,)))
            self.assertEqual(list(db.execute("SELECT kind FROM ev_experiment_record WHERE checkpoint='late'")),
                             [dict(kind='attempt')] * 2)
        self.assertEqual(tasks, [dict(state='missed', attempts=1, last_reason='protected_original_payload_integrity')] * 2)
        self.assertEqual(len(pulls), 2)
        evidence, = {pull['details']['receipt_sha256'] for pull in pulls}
        for pull in pulls:
            self.assertEqual(pull['details']['original_response']['reason'], 'protected_original_payload_integrity')
            self.assertEqual(pull['details']['batch']['charged_objects'], 2)
        self.assertEqual(lookup(evidence, root=worker.original_response_root)['state'], 'unavailable')

    async def test_original_response_preflight_refuses_batch_without_charge(self):
        from app.collection import original_receipts

        at, bodies = self.late_pair()
        data = dict(success=True, data=[body['data'][0] for body in bodies.values()])
        service, worker, requests = self.worker(data)
        scheduler = acquisition.ExperimentAcquisition(service, connector=self.connect)
        with (patch.object(acquisition, 'connect', self.connect),
              patch.object(original_receipts, 'PROTECTED_MAX_COMPRESSED_BYTES', 1)):
            self.assertTrue(await scheduler.tick())
            self.assertFalse(await scheduler.tick())
        self.assertEqual(requests, [])
        accounting = worker.ledger.status(worker.window_id)
        self.assertEqual((accounting['charged'], accounting['held'], accounting['interrupted']), (0, 0, 0))
        with self.connect() as db:
            tasks = list(db.execute("SELECT state,attempts,last_reason FROM ev_experiment_task WHERE checkpoint='late'"))
            pulls = list(db.execute("SELECT details FROM market_pull WHERE state='refused' AND requested_at>=%s", (at,)))
        self.assertEqual(tasks, [dict(state='refused', attempts=1, last_reason='protected_original_byte_capacity')] * 2)
        self.assertEqual(len(pulls), 2)
        for pull in pulls:
            self.assertEqual(pull['details']['original_response_capacity']['available_compressed_bytes'], 1)

    async def test_rescheduled_member_cannot_publish_against_the_previous_deadline(self):
        _, bodies = self.late_pair()
        stable, revised = bodies
        moved = deepcopy(bodies[revised]['data'][0])
        old_start = datetime.fromisoformat(moved['status']['startsAt'])
        new_start = old_start + timedelta(minutes=15)
        moved['status']['startsAt'] = new_start.isoformat()
        data = dict(success=True, data=[bodies[stable]['data'][0], moved])
        service, worker, requests = self.worker(data)
        scheduler = acquisition.ExperimentAcquisition(service, connector=self.connect)
        with patch.object(acquisition, 'connect', self.connect):
            self.assertTrue(await scheduler.tick())
            self.assertFalse(await scheduler.tick())
        self.assertEqual(len(requests), 1)
        self.assertCountEqual(requests[0]['eventIDs'].split(','), bodies)
        with self.connect() as db:
            rows = {row['source_event_id']:row for row in db.execute("""
                SELECT g.source_event_id,g.late_id,t.state,t.target_at
                FROM ev_experiment_task t JOIN ev_experiment_game g ON g.id=t.game_id
                WHERE t.checkpoint='late'""")}
        self.assertEqual(rows[stable]['state'], 'captured')
        self.assertEqual(rows[revised]['state'], 'pending')
        self.assertIsNone(rows[revised]['late_id'])
        self.assertEqual(rows[revised]['target_at'], new_start - timedelta(minutes=10))

    async def test_late_batch_rechecks_durable_claim_after_original_capacity_check(self):
        from app.collection import original_receipts

        _, bodies = self.late_pair()
        service, worker, requests = self.worker(next(iter(bodies.values())))
        scheduler = acquisition.ExperimentAcquisition(service, connector=self.connect)
        actual_capacity = original_receipts.protected_capacity
        checks = []

        def capacity_then_revoke(**kwargs):
            result = actual_capacity(**kwargs)
            checks.append(result)
            if len(checks) == 2:
                with self.connect() as db:
                    db.execute("UPDATE ev_experiment_task SET state='cancelled',token=NULL WHERE checkpoint='late'")
            return result

        with (patch.object(acquisition, 'connect', self.connect),
              patch.object(original_receipts, 'protected_capacity', side_effect=capacity_then_revoke)):
            self.assertTrue(await scheduler.tick())
        self.assertEqual(len(checks), 2)
        self.assertEqual(requests, [])
        status = worker.ledger.status(worker.window_id)
        self.assertEqual((status['charged'], status['held'], status['interrupted']), (0, 0, 0))

    async def test_batch_rechecks_stop_after_account_read_and_spends_nothing(self):
        _, bodies = self.late_pair()
        service, worker, requests = self.worker(next(iter(bodies.values())))
        paused = True
        stopped = False
        original_usage = worker.collector.account_usage

        async def stop_after_usage():
            nonlocal stopped
            usage = await original_usage()
            stopped = True
            return usage

        worker.controls = lambda:dict(stopped=stopped, source_paused=paused)
        worker.collector.account_usage = stop_after_usage
        scheduler = acquisition.ExperimentAcquisition(service, connector=self.connect)
        with patch.object(acquisition, 'connect', self.connect):
            self.assertFalse(await scheduler.tick())
            self.assertEqual(scheduler.progress['state'], 'source_stopped_or_paused')
            self.assertFalse(stopped)
            paused = False
            self.assertTrue(await scheduler.tick())
            self.assertTrue(stopped)
            await scheduler.tick()
        self.assertEqual(requests, [])
        status = worker.ledger.status(worker.window_id)
        self.assertEqual((status['charged'], status['held'], status['interrupted']), (0, 0, 0))
        self.assertEqual(scheduler.progress['state'], 'source_stopped_or_paused')

    async def test_post_commit_audit_failure_leaves_paid_checkpoint_committed(self):
        from app.storage import acquisition_snapshot

        _, bodies = self.late_pair()
        service, worker, requests = self.worker(next(iter(bodies.values())))
        scheduler = acquisition.ExperimentAcquisition(service, connector=self.connect)

        def unavailable(_db, pull_id, **identity):
            with self.connect() as observer:
                row = observer.execute("""SELECT t.state,p.details FROM market_pull p
                    JOIN ev_experiment_game g ON g.source_event_id=p.request_scope->>'eventIDs'
                    JOIN ev_experiment_task t ON t.game_id=g.id AND t.checkpoint='late'
                    WHERE p.pull_id=%s""", (pull_id,)).fetchone()
            self.assertEqual(row['state'], 'captured')
            self.assertNotIn('commit_observed_at', row['details']['timings'])
            self.assertEqual(row['details']['checkpoint_identity']['id'], identity['checkpoint_id'])
            raise OSError('fixture observation failed')

        with (patch.object(acquisition, 'connect', self.connect),
              patch.object(acquisition_snapshot, 'observe_checkpoint_commit', side_effect=unavailable),
              patch.object(acquisition, 'report_failure') as reported):
            self.assertTrue(await scheduler.tick())
            self.assertFalse(await scheduler.tick())
        self.assertEqual(scheduler.progress['state'], 'ready')
        self.assertEqual([scope['limit'] for scope in requests], [2])
        self.assertEqual(worker.ledger.status(worker.window_id)['charged'], 1)
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) n FROM ev_experiment_checkpoint_commit').fetchone()['n'], 0)
        reported.assert_called_once()
        self.assertEqual(reported.call_args.args[1], 'checkpoint_commit_observation')
        self.assertIsInstance(reported.call_args.args[2], OSError)

    async def test_late_batch_top_ups_survive_research_pressure_and_physical_refusal(self):
        from app.collection import current_storage_policy as storage
        from app.research import records
        from app.storage import acquisition_snapshot as snapshots

        _, bodies = self.late_pair()
        reserved, unreserved = bodies
        with self.connect() as db:
            db.execute('UPDATE ev_experiment_game SET late_reserved_bytes=%s WHERE source_event_id=%s',
                       (experiment.late_checkpoint_bytes('NBA'), reserved))
            usage = records.retention_usage(db)
            cap = usage['total'] + usage['reserved'] - 1
            ordinary = snapshots.begin(db, dict(leagueID='NBA', limit=1), at=datetime.now(timezone.utc))
            with patch.object(storage, 'SQL_BYTE_CAP', storage.sql_usage(db)):
                self.assertEqual(experiment.due(db, late_only=True), [])
            self.assertEqual(db.execute("""SELECT t.state,t.last_reason,t.attempts,g.late_reserved_bytes
                FROM ev_experiment_task t JOIN ev_experiment_game g ON g.id=t.game_id
                WHERE checkpoint='late' AND g.source_event_id=%s""", (reserved,)).fetchone(),
                dict(state='pending', last_reason='research_sql_runway', attempts=0,
                     late_reserved_bytes=experiment.late_checkpoint_bytes('NBA')))

        service, worker, requests = self.worker({'success': True, 'data': [bodies[key]['data'][0] for key in bodies]})
        scheduler = acquisition.ExperimentAcquisition(service, connector=self.connect)
        with patch.object(acquisition, 'connect', self.connect), patch.object(records, 'TOTAL_BYTE_CAP', cap):
            with self.connect() as db, db.transaction():
                records._writer_lock(db)
                with self.assertRaisesRegex(ValueError, 'research_retention_capacity'):
                    records._record(db, 'observation', {'reason':'optional save during capture'})
            self.assertTrue(await scheduler.tick())
            self.assertFalse(await scheduler.tick())
        self.assertEqual(len(requests), 1)
        self.assertCountEqual(requests[0]['eventIDs'].split(','), [reserved, unreserved])
        settled = worker.ledger.status(worker.window_id)
        self.assertEqual((settled['charged'], settled['held']), (2, 0))
        with self.connect() as db:
            states = {row['source_event_id']:row['state'] for row in db.execute("""
                SELECT g.source_event_id,t.state FROM ev_experiment_task t
                JOIN ev_experiment_game g ON t.game_id=g.id WHERE t.checkpoint='late'""")}
            snapshots.finish(db, ordinary, 'cancelled')
        self.assertEqual(states, {reserved:'captured', unreserved:'captured'})

    async def test_ordinary_paid_membership_reservation_expires_and_transfers_at_capacity(self):
        from dataclasses import replace
        from app.research import records
        from app.storage import acquisition_snapshot as snapshots

        now = datetime.now(timezone.utc)
        data = source_data(now + timedelta(hours=1))
        supplied = parse_page(json.dumps(data).encode(), now.isoformat())
        params = dict(leagueID='NBA', oddID=','.join(sorted(acquisition.ODD_IDS)), limit=1)
        with self.connect() as db:
            base = records.retention_usage(db)
            cap = base['total'] + base['reserved']
            ordinary_charged = snapshots.ORDINARY_INTAKE_RESERVE_BYTES - base['ordinary_intake_headroom_bytes']
            intake = ordinary_charged + snapshots.ORDINARY_PAGE_BYTES + 4096
            with (patch.object(records, 'TOTAL_BYTE_CAP', cap),
                  patch.object(snapshots, 'ORDINARY_INTAKE_RESERVE_BYTES', intake)):
                with self.assertRaisesRegex(ValueError, 'research_retention_capacity'):
                    snapshots.start(db, params, at=now)
                pull_id = snapshots.begin(db, params, at=now)
                with self.assertRaisesRegex(ValueError, 'ordinary_page_storage_already_reserved'):
                    snapshots.begin(db, params, at=now)
                db.execute('''UPDATE market_pull SET details=details||jsonb_build_object(
                    'ordinary_page_lease_until',clock_timestamp()-interval '1 second') WHERE pull_id=%s''', (pull_id,))
                self.assertFalse(snapshots.renew_ordinary_page(db, pull_id))
                self.assertEqual(records.retention_usage(db)['market_page_reserved_bytes'], 0)
                pull_id = snapshots.begin(db, params, at=now)
                self.assertTrue(snapshots.renew_ordinary_page(db, pull_id))
                received = replace(supplied, pull_id=pull_id, attempt_id='paid-page', received_at=now.isoformat(),
                                   request_scope=params, next_cursor='fixture-cursor')
                snapshots.accept_ordinary_page(db, received, None)
                self.assertEqual(records.retention_usage(db)['market_page_reserved_bytes'], 0)
                with patch.object(snapshots, 'ORDINARY_INTAKE_RESERVE_BYTES', 0):
                    snapshots.accept_ordinary_page(db, received, None)
                self.assertEqual(snapshots.begin(db, dict(params, cursor='fixture-cursor'), at=now), pull_id)
                allocated = records.retention_usage(db)
                self.assertEqual(allocated['market_page_reserved_bytes'], snapshots.ORDINARY_PAGE_BYTES)
                self.assertEqual(allocated['total'] + allocated['reserved'], cap)
                self.assertEqual(db.execute('SELECT count(*) AS n FROM market_pull_receipt WHERE pull_id=%s',
                                            (pull_id,)).fetchone()['n'], 1)

    async def test_ordinary_exact_receipt_uses_its_own_reserve_above_research_cap(self):
        from dataclasses import replace
        from app.collection.sportsgameodds_adapter import exact_event_retrieval
        from app.research import records
        from app.storage import acquisition_snapshot as snapshots

        now = datetime.now(timezone.utc)
        supplied = parse_page(json.dumps(source_data(now + timedelta(hours=1))).encode(), now.isoformat())
        event_id = supplied.events[0]['event_id']
        params = dict(leagueID='NBA', eventIDs=event_id, oddID=','.join(sorted(acquisition.ODD_IDS)), limit=1)
        retrieval = exact_event_retrieval({event_id}, supplied.events, supplied.next_cursor)
        with self.connect() as db:
            base = records.retention_usage(db)
            cap = base['total'] + base['reserved'] - 14200
            with patch.object(records, 'TOTAL_BYTE_CAP', cap):
                with self.assertRaisesRegex(ValueError, 'research_retention_capacity'):
                    snapshots.start(db, params, at=now)
                pull_id = snapshots.begin(db, params, at=now)
                self.assertEqual(records.retention_usage(db)['market_page_reserved_bytes'], snapshots.ORDINARY_PAGE_BYTES)
                self.assertTrue(snapshots.renew_ordinary_page(db, pull_id))
                received = replace(supplied, pull_id=pull_id, attempt_id='ordinary-exact-over-cap',
                                   received_at=now.isoformat(), request_scope=params)
                snapshots.accept_ordinary_page(db, received, retrieval)
                snapshots.accept_ordinary_page(db, received, retrieval)

            after = records.retention_usage(db)
            self.assertEqual(after['market_page_reserved_bytes'], 0)
            self.assertLess(after['ordinary_intake_headroom_bytes'], base['ordinary_intake_headroom_bytes'])
            self.assertEqual(after['experiment_reserved_bytes'], base['experiment_reserved_bytes'])
            pull = db.execute('SELECT state,details FROM market_pull WHERE pull_id=%s', (pull_id,)).fetchone()
            self.assertEqual(pull['state'], 'partial')
            self.assertEqual(pull['details']['reason'], 'working_surface_only')
            self.assertEqual(pull['details']['event_retrieval'], retrieval)
            self.assertNotIn('ordinary_page_lease_until', pull['details'])
            receipts = db.execute('SELECT receipt_sha256,membership FROM market_pull_receipt WHERE pull_id=%s',
                                  (pull_id,)).fetchall()
            self.assertEqual([(r['receipt_sha256'], r['membership']['event_ids']) for r in receipts],
                             [(received.receipt_sha256, [event_id])])
            self.assertEqual(db.execute('SELECT count(*) n FROM market_pull_scope WHERE pull_id=%s AND snapshot IS NOT NULL',
                                        (pull_id,)).fetchone()['n'], 0)

    async def test_ordinary_intake_does_not_read_or_lock_the_study_schedule(self):
        from app.storage import acquisition_snapshot as snapshots

        now = datetime.now(timezone.utc)
        with self.connect() as db, self.connect() as study, study.transaction(force_rollback=True):
            db.execute("SET lock_timeout='100ms'")
            study.execute('LOCK TABLE ev_experiment_task IN ACCESS EXCLUSIVE MODE')
            study.execute('SELECT pg_advisory_xact_lock(%s)', (experiment.LOCK,))
            pull = snapshots.begin(db, dict(leagueID='NBA', limit=1), at=now)
            self.assertTrue(snapshots.renew_ordinary_page(db, pull))
            receipt = dict(pull_id=pull, attempt_id='ordinary', receipt_sha256='a' * 64,
                           received_at=now.isoformat(), next_cursor_hash=None,
                           membership=dict(event_ids=['B'], next_cursor_present=False))
            snapshots.accept_working_receipt(db, receipt)
            self.assertEqual(db.execute('SELECT membership FROM market_pull_receipt WHERE pull_id=%s',
                                        (pull,)).fetchone()['membership'], receipt['membership'])
            snapshots.finish(db, pull, 'complete')

    async def test_ordinarily_funded_receipt_keeps_reserve_and_sql_and_disk_limits(self):
        from app.collection import current_storage_policy as storage
        from app.research import records
        from app.storage import acquisition_snapshot as snapshots

        now = datetime.now(timezone.utc)
        params = dict(leagueID='NBA', oddID=','.join(sorted(acquisition.ODD_IDS)), limit=1)
        with self.connect() as db:
            before = db.execute('SELECT count(*) n FROM market_pull').fetchone()['n']
            base = records.retention_usage(db)
            ordinary_charged = snapshots.ORDINARY_INTAKE_RESERVE_BYTES - base['ordinary_intake_headroom_bytes']
            cap = base['total'] + base['reserved'] - 14200
            with patch.object(records, 'TOTAL_BYTE_CAP', cap):
                with patch.object(snapshots, 'ORDINARY_INTAKE_RESERVE_BYTES', ordinary_charged + 64 * 1024):
                    self.assertEqual(records.retention_usage(db)['ordinary_intake_headroom_bytes'], 64 * 1024)
                    pull = snapshots.begin(db, params, at=now)
                    self.assertTrue(snapshots.renew_ordinary_page(db, pull))
                    snapshots.finish(db, pull, 'complete')
                sql_cap = storage.sql_usage(db) + 10 * storage.MIB
                with (patch.object(storage, 'SQL_BYTE_CAP', sql_cap),
                      self.assertRaisesRegex(ValueError, 'research_sql_runway')):
                    snapshots.begin(db, params, at=now)
                with (patch.object(storage, 'FREE_DISK_BYTE_FLOOR', 1 << 60),
                      self.assertRaisesRegex(storage.BudgetStop, 'current_observation_disk_free_floor')):
                    snapshots.begin(db, params, at=now)

            self.assertEqual(db.execute('SELECT count(*) n FROM market_pull').fetchone()['n'], before + 1)
            self.assertEqual(records.retention_usage(db)['market_page_reserved_bytes'], 0)

    async def test_ordinary_ingress_first_preserves_checkpoint_and_native_ordering(self):
        import asyncio
        from threading import Event
        from unittest.mock import AsyncMock

        from app.collection import current_database, current_storage_policy
        from app.collection.current_ingress import Ingress
        from app.collection.current_policy import DEFAULT
        from app.collection.native_trading import NativeTrading, SGO_MONITOR_ADMISSION_PENDING
        from app.collection.runtime_status import RuntimeState
        from app.collection.sportsgameodds_collector import GuardedPageCollector
        from app.collection.sportsgameodds_worker import SportsGameOddsWorker
        from app.research import records
        from app.storage import acquisition_snapshot, native_trading, sportsgameodds_reference
        from tests.test_native_trading_sql import native_book

        now = experiment.utc
        at = now()
        self.at = at
        target = at + timedelta(seconds=3)
        ordinary = source_data(at + timedelta(hours=2))
        ordinary_id = ordinary['data'][0]['eventID'] = 'ordinary-headroom-page'
        late = source_data(target + timedelta(seconds=experiment.LATE_SECONDS))
        late_id = late['data'][0]['eventID'] = 'protected-headroom-checkpoint'
        late_topup = deepcopy(late)
        topup_id = late_topup['data'][0]['eventID'] = 'protected-headroom-topup'
        checkpoints = {late_id: late, topup_id: late_topup}
        context = page()
        context['data'][0]['eventID'] = 'native-headroom-anchor'
        context['data'][0]['status']['startsAt'] = (at + timedelta(hours=1)).isoformat()
        with self.connect() as db:
            self.ingest(db, context)
        sources = [self.frame(body) for body in checkpoints.values()]
        games = [acquisition.event_metadata(source.events[0], source.receipt_sha256) for source in sources]
        game = games[0]
        with self.connect() as db:
            db.execute('TRUNCATE native_trading_offer,native_trading_book_summary,native_trading_snapshot,native_trading_sgo_game')
            _, book = native_book(db, at)
            observed = target - timedelta(minutes=2)
            experiment.discover(db, games, at=observed)
            claims = {row['event']['source_event_id']: row for row in experiment.due(db, at=observed, limit=2)}
            early = claims[late_id]
            missed_early = claims[topup_id]
            experiment.fail_checkpoint(db, missed_early['game_id'], 'early', 'fixture_early_unavailable',
                                       token=missed_early['token'], at=observed)
            snapshot = dict(event=dict(home=game['home'], away=game['away'], competition='NBA',
                scheduled_start=game['starts_at']), times=dict(received_at=observed.isoformat(),
                known_at=observed.isoformat()), offers=[], coverage={})
            # Exercise the real adaptive early-to-late reservation, including a
            # paired market publication estimate near native's static floor.
            paired = 4 * (19 * current_storage_policy.MIB) // 5
            saved = experiment.capture(db, early['game_id'], 'early', snapshot,
                token=early['token'], requested_at=observed, received_at=observed, known_at=observed,
                market_publication_bytes=paired)
            self.assertEqual(saved['state'], 'captured')
            reserved = {row['source_event_id']: row['late_reserved_bytes'] for row in db.execute(
                'SELECT source_event_id,late_reserved_bytes FROM ev_experiment_game')}
            protected = reserved[late_id]
            self.assertEqual(reserved[topup_id], 0)
            deadline, = {row['deadline_at'] for row in db.execute(
                "SELECT deadline_at FROM ev_experiment_task WHERE checkpoint='late'")}

        fetch_started = asyncio.Event()
        finish_fetch = asyncio.Event()
        late_storage = {}
        requests = []

        async def fetch(params, _key):
            requests.append(params)
            if 'leagueID' in params:
                fetch_started.set()
                await finish_fetch.wait()
                body = ordinary
            else:
                members = params['eventIDs'].split(',')
                with self.connect() as db:
                    for event_id in members:
                        self.assertIn(event_id, checkpoints)
                        late_storage[event_id] = db.execute('''SELECT t.state,g.late_reserved_bytes
                            FROM ev_experiment_task t JOIN ev_experiment_game g ON t.game_id=g.id
                            WHERE t.checkpoint='late' AND g.source_event_id=%s''', (event_id,)).fetchone()
                body = dict(success=True, data=[checkpoints[event_id]['data'][0] for event_id in members])
            received = now()
            return PageResponse(200, json.dumps(body).encode(), received.isoformat(), None)

        service = SimpleNamespace(database_mode=True, runtime_id='fixture-headroom', dispatch=True,
            globally_stopped=False, paused_sources=set(), states={}, status=lambda: {},
            config=dict(DEFAULT, enabled=True, aggregate_enabled=True,
                        aggregate_provider='sportsgameodds', sports=['NBA']))
        RuntimeState(self.connect).write(service)
        service.sink = current_database.DatabaseIngressSink(SimpleNamespace(provider=service), service.config)
        service.sink.finish = lambda prepared, _states: dict(current_rows_changed=prepared[2])
        service.ingress = Ingress(service)
        worker = SportsGameOddsWorker(service, transport=SimpleNamespace(fetch=fetch),
            now=now, ledger_path=self.directory / 'headroom.sqlite3')
        worker.key = 'fixture-key'
        worker.window_id = 'fixture-window'
        worker.ledger = ObjectLedger(worker.ledger_path)
        reset = at.replace(microsecond=0) + timedelta(days=1)
        worker.ledger.create_window(worker.window_id, limit=1000, initial_used=0, reserve=100,
            reset_at=reset, requests_per_minute=50)
        worker.state = AsyncMock()
        async def usage():
            return dict(used=worker.ledger.status(worker.window_id)['charged'], limit=1000,
                reset_at=reset, requests_per_minute=50, at=now())
        worker.collector = GuardedPageCollector(worker.ledger, worker.window_id, worker.transport,
            controls=worker.controls, account_usage=usage, eligible=worker.request_in_scope_async,
            eligible_after_reservation=worker.dispatch_in_scope, receipt_retainer=worker.retain_original)
        service.workers = {'sportsgameodds': worker}
        job = acquisition.ExperimentAcquisition(service, connector=self.connect)
        owner = SimpleNamespace(service=service, _near_checkpoint=lambda: True)
        trader = NativeTrading(owner, connector=self.connect, now=now)
        ingress_entered, release = Event(), Event()
        original_upsert = sportsgameodds_reference.upsert_validated_rows

        def block_ingress(db, rows, body, **kwargs):
            ingress_entered.set()
            self.assertTrue(release.wait(6), 'ordinary fixture release')
            return original_upsert(db, rows, body, **kwargs)

        params = worker.params(league='NBA', starts_after=at.isoformat())
        with (patch('app.storage.store.connect', side_effect=self.connect),
              patch.object(acquisition, 'connect', side_effect=self.connect),
              patch.object(current_database, 'connect', side_effect=self.connect),
              patch.object(sportsgameodds_reference, 'upsert_validated_rows', side_effect=block_ingress)):
            in_flight = asyncio.create_task(worker._fetch(params))
            self.addCleanup(in_flight.cancel)
            await asyncio.wait_for(fetch_started.wait(), 5)
            with self.connect() as db:
                physical_before = current_storage_policy.sql_usage(db)
                ordinary_reserved = records.retention_usage(db)['market_page_reserved_bytes']
            self.assertEqual(ordinary_reserved, acquisition_snapshot.ORDINARY_PAGE_BYTES)
            topup = experiment.late_checkpoint_bytes('NBA')
            # The physical ceiling funds the overlapping capture commitments
            # and the in-flight ordinary page. Native trading uses its own pool.
            full_group = experiment.sql_runway_bytes(
                protected + topup + experiment.LATE_STORAGE_METADATA_RUNWAY + experiment.ordinary_page_runway())
            cap = physical_before + full_group + 2 * current_storage_policy.MIB
            with (patch.object(current_storage_policy, 'SQL_BYTE_CAP', cap),
                  patch.object(current_database, 'SQL_BYTE_CAP', cap)):
                try:
                    finish_fetch.set()
                    self.assertTrue(await asyncio.to_thread(ingress_entered.wait, 5))
                    with self.connect() as db:
                        lock_free = db.execute('SELECT pg_try_advisory_xact_lock(%s) AS acquired',
                                               (records.LOCK,)).fetchone()['acquired']
                    self.assertFalse(lock_free)
                    native = await asyncio.to_thread(trader.write, {'fixture': book})
                finally:
                    release.set()
                await asyncio.wait_for(in_flight, 6)
                await asyncio.sleep(max(0, (target - now()).total_seconds()))
                captured = await asyncio.wait_for(job.tick(), 12)

        with self.connect() as db:
            commit_function = db.execute("SELECT current_setting('track_commit_timestamp') enabled").fetchone()['enabled']
            clock = 'pg_xact_commit_timestamp(r.xmin)' if commit_function == 'on' else 'clock_timestamp()'
            results = {row['source_event_id']: row for row in db.execute(f'''
                SELECT g.source_event_id,t.schedule_id,t.target_at,t.state,t.result_id,t.last_reason,t.attempts,r.recorded_at,
                (p.details#>>'{{timings,commit_observed_at}}')::timestamptz AS commit_observed_at,
                {clock} AS commit_at,g.late_reserved_bytes FROM ev_experiment_task t
                JOIN ev_experiment_game g ON t.game_id=g.id
                LEFT JOIN ev_experiment_record r ON t.result_id=r.id
                LEFT JOIN market_pull p ON p.request_scope->>'eventIDs'=g.source_event_id
                  AND (p.details#>>'{{timings,checkpoint_recorded_at}}')::timestamptz=r.recorded_at
                WHERE t.checkpoint='late' ''')}
            frame_clock = 'pg_xact_commit_timestamp(xmin)' if commit_function == 'on' else 'NULL'
            frame = db.execute(f'''SELECT {frame_clock} AS commit_at,facts->>'receipt_sha256' AS receipt
                FROM sgo_event_evidence WHERE kind='frame' AND event_id=%s''', (ordinary_id,)).fetchone()
            accepted = db.execute('''SELECT receipt_sha256 FROM market_pull_receipt
                WHERE membership->'event_ids'=%s::jsonb AND received_at >= %s''',
                (json.dumps([ordinary_id]), at)).fetchall()
            current_usage = records.retention_usage(db)
            physical_after = current_storage_policy.sql_usage(db)
        ledger = worker.ledger.status(worker.window_id)
        print(json.dumps(dict(order='ordinary-first',
            cap=cap, physical_before=physical_before, physical_after=physical_after,
            protected_before=protected, pending_topup=topup, full_group_minimum=full_group,
            ordinary_reserved=ordinary_reserved,
            ordinary_reserved_after=current_usage['market_page_reserved_bytes'],
            target=target, deadline=deadline, native=native, late_storage=late_storage, ordinary_frame=frame,
            results=results, time_to_tminus9={key: (deadline-row['commit_at']).total_seconds()
                if row['commit_at'] else None for key, row in results.items()},
            commit_clock='pg_xact_commit_timestamp' if commit_function == 'on' else 'first_visible_sql_read',
            requests=len(requests), charged=ledger['charged'], held=ledger['held'],
            ingress_transaction_retries=service.sink.metrics.get('transaction_retries', 0)),
            default=str), flush=True)
        self.assertTrue(captured)
        self.assertEqual(native.get('reason'), SGO_MONITOR_ADMISSION_PENDING)
        self.assertEqual(set(results), set(checkpoints))
        self.assertEqual(set(late_storage), set(checkpoints))
        for event_id, result in results.items():
            self.assertEqual(result['state'], 'captured', result)
            self.assertEqual(result['target_at'], target)
            self.assertLessEqual(result['recorded_at'], result['commit_observed_at'])
            self.assertLessEqual(result['commit_observed_at'], deadline)
            self.assertLessEqual(result['commit_at'], deadline)
            self.assertEqual((result['late_reserved_bytes'], result['attempts']), (0, 1))
            self.assertGreater(late_storage[event_id]['late_reserved_bytes'], 0)
            self.assertLessEqual(late_storage[event_id]['late_reserved_bytes'], protected if event_id == late_id else topup)
            self.assertEqual(late_storage[event_id]['state'], 'claimed')
        self.assertLess(physical_after, cap)
        self.assertEqual(current_usage['market_page_reserved_bytes'], 0)
        self.assertIsNotNone(frame)
        self.assertEqual(accepted, [dict(receipt_sha256=frame['receipt'])])
        late_request, = [request for request in requests if 'eventIDs' in request]
        self.assertCountEqual(late_request['eventIDs'].split(','), checkpoints)
        self.assertEqual((len(requests),ledger['charged'],ledger['held'],ledger['interrupted']), (2,3,0,0))

    def verified_scores(self, *, hours):
        now = datetime.now(timezone.utc)
        data = source_data(now - timedelta(hours=hours, minutes=1), final=True)
        parsed = parse_page(json.dumps(data).encode(), now.isoformat())
        event = acquisition.event_metadata(parsed.events[0], parsed.receipt_sha256)
        service, worker, requests = self.worker(data)
        service.config.update(experiment_capture_enabled=False, requests_per_source=10000)
        return service, worker, requests, event

    def start_verified_paper(self, db, event):
        from uuid import uuid4
        from psycopg.types.json import Jsonb
        from app.storage import availability
        from app.research import verified_grades
        from tests.test_verified_grades import execution

        now = datetime.now(timezone.utc)
        run = availability.control(db, 'start_paper', None)['run_id']
        link = dict(status='matched', sgo_event_id=event['source_event_id'], sgo_start=event['starts_at'],
                    roles={role: event[role] for role in ('home', 'away')})
        ticket = dict(game_link=link, row=dict(game='Away at Home', league='NBA', period='full_game',
                                                family='spread', side='home', line='-19/2'))
        for pick in ('first', 'second'):
            identity = db.execute("""INSERT INTO availability_observation
                (run_id,selection_id,episode,venue,revision,original,change_reason,deadline,disposition,persisted_at)
                VALUES (%s,%s,%s,'kalshi','snapshot',%s,'initial',%s,'confirmed',%s) RETURNING id""",
                (run, pick, uuid4(), Jsonb(ticket), now, now)).fetchone()['id']
            db.execute("""INSERT INTO verified_paper_attempt
                (observation_id,run_id,pick,status,claimed_at,finished_at,execution)
                VALUES (%s,%s,%s,'filled',%s,%s,%s)""", (identity, run, pick, now, now, Jsonb(execution())))
        self.assertEqual(verified_grades.grade_batch(db), 2)
        return run

    async def test_verified_scores_without_checkpoint_capture(self):
        from unittest.mock import AsyncMock
        from app.collection.pregame_owner import PregameOwner
        from app.research import verified_grades
        from tests.test_verified_grades import execution

        # Three windows elapsed with no worker. Only the 12h slot is open.
        now = datetime.now(timezone.utc)
        service, worker, requests, event = self.verified_scores(hours=12)
        service.directory, service.sink = self.directory, SimpleNamespace()
        owner = PregameOwner(service)
        self.addAsyncCleanup(owner.close)
        with patch.object(owner, 'seed'), patch.object(owner, 'run', AsyncMock()), \
                patch.object(owner.research, 'start'), patch('app.collection.native_trading.NativeTrading.start'), \
                patch('app.collection.availability_worker.AvailabilityWorker.start'), \
                patch.object(acquisition.ExperimentAcquisition, 'run', AsyncMock()):
            await owner.start()
        self.assertIsNone(owner.experiment)
        self.assertIsNone(owner.experiment_depth)
        scheduler = getattr(owner, 'verified_scores', None)
        self.assertIsNotNone(scheduler, 'verified paper has no score worker when legacy capture is off')
        scheduler.connector = self.connect
        with self.connect() as db, patch.object(acquisition, 'connect', self.connect):
            db.execute('TRUNCATE availability_run CASCADE')
            await scheduler.tick()
            self.assertFalse(requests)
            self.start_verified_paper(db, event)
            worker.experiment_late_windows = [(now, now + timedelta(seconds=60))]
            await scheduler.tick()
            self.assertFalse(requests)
            worker.experiment_late_windows = ()
            await scheduler.tick()
            self.assertEqual(scheduler.progress.get('last_saved', {}).get('state'), 'final', scheduler.progress)
            await scheduler.tick()
            self.assertEqual(verified_grades.grade_batch(db), 2)
            for row in db.execute('SELECT grade,execution FROM verified_paper_attempt'):
                self.assertEqual((row['grade']['state'], row['grade']['pnl_usd'], row['execution']),
                                 ('win', '25', execution()))
            self.assertEqual(db.execute("""SELECT checkpoint,attempts,slot_index,skipped_windows
                FROM ev_experiment_task""").fetchall(),
                [dict(checkpoint='outcome', attempts=1, slot_index=4, skipped_windows=3)])
            self.assertEqual(len(requests), 1)
            self.assertEqual(requests[0]['eventIDs'], event['source_event_id'])
            self.assertNotIn('includeAltLines', requests[0])
            self.assertEqual(worker.ledger.status(worker.window_id)['charged'], 1)

    async def test_verified_scores_skip_stale_windows_without_replaying_or_claiming_legacy(self):
        from app.storage import availability

        service, worker, requests, event = self.verified_scores(hours=7)
        scheduler = acquisition.ExperimentAcquisition(service, connector=self.connect, verified_only=True)
        with self.connect() as db, patch.object(acquisition, 'connect', self.connect):
            db.execute('TRUNCATE availability_run CASCADE')
            run = self.start_verified_paper(db, event)
            # An unrelated legacy early and late task must not change with capture disabled.
            at = worker.now()
            experiment.discover(db, [dict(event, source_event_id='other', event_id='other',
                status={}, starts_at=(at+timedelta(hours=1)).isoformat())], at=at)
            legacy = "SELECT * FROM ev_experiment_task WHERE checkpoint<>'outcome' ORDER BY checkpoint"
            prior = db.execute(legacy).fetchall()
            self.assertTrue(prior)
            await scheduler.tick()
            task = db.execute("SELECT * FROM ev_experiment_task WHERE checkpoint='outcome'").fetchone()
            self.assertEqual((task['state'], task['attempts'], task['slot_index'], task['skipped_windows']),
                             ('pending', 0, 3, 3))
            self.assertEqual(task['target_at'], datetime.fromisoformat(event['starts_at'])+timedelta(hours=12))
            availability.control(db, 'stop', run)
            await scheduler.tick()
            self.assertEqual(db.execute("SELECT state FROM ev_experiment_task WHERE checkpoint='outcome'").fetchone(),
                             dict(state='excluded'))
            self.assertEqual(db.execute(legacy).fetchall(), prior)
            self.assertFalse(requests)

    async def test_verified_score_stop_before_dispatch_even_with_shared_legacy_ticket(self):
        from app.storage import availability

        service, worker, requests, event = self.verified_scores(hours=3)
        scheduler = acquisition.ExperimentAcquisition(service, connector=self.connect, verified_only=True)
        with self.connect() as db, patch.object(acquisition, 'connect', self.connect):
            db.execute('TRUNCATE availability_run CASCADE')
            run = self.start_verified_paper(db, event)
            durable_trade(db, db.execute('SELECT id FROM ev_experiment_game').fetchone()['id'])
            usage = worker.collector.account_usage

            async def stop_during_usage():
                availability.control(db, 'stop', run)
                return await usage()

            worker.collector.account_usage = stop_during_usage
            await scheduler.tick()
            self.assertTrue(db.execute('SELECT stopped_at FROM availability_run').fetchone()['stopped_at'])
            await scheduler.tick()
            self.assertEqual(requests, [])
            ledger = worker.ledger.status(worker.window_id)
            self.assertEqual((ledger['charged'], ledger['held']), (0, 0))

    async def test_verified_score_stop_after_dispatch_keeps_exact_receipt(self):
        from app.storage import availability
        from app.research import verified_grades

        service, worker, requests, event = self.verified_scores(hours=3)
        scheduler = acquisition.ExperimentAcquisition(service, connector=self.connect, verified_only=True)
        with self.connect() as db, patch.object(acquisition, 'connect', self.connect):
            db.execute('TRUNCATE availability_run CASCADE')
            run = self.start_verified_paper(db, event)
            fetch = worker.transport.fetch

            async def stop_after_dispatch(params, key):
                availability.control(db, 'stop', run)
                return await fetch(params, key)

            worker.transport.fetch = stop_after_dispatch
            await scheduler.tick()
            await scheduler.tick()
            self.assertEqual(len(requests), 1)
            self.assertEqual(worker.ledger.status(worker.window_id)['charged'], 1)
            self.assertEqual(verified_grades.grade_batch(db), 2)
            self.assertEqual(db.execute("SELECT state,attempts FROM ev_experiment_task").fetchone(),
                             dict(state='excluded', attempts=1))
            self.assertEqual(db.execute("SELECT DISTINCT grade->>'state' AS grade FROM verified_paper_attempt").fetchall(),
                             [dict(grade='win')])

    async def test_verified_scores_respect_pause_and_ordinary_account_plan(self):
        service, worker, requests, event = self.verified_scores(hours=3)
        scheduler = acquisition.ExperimentAcquisition(service, connector=self.connect, verified_only=True)
        with self.connect() as db, patch.object(acquisition, 'connect', self.connect):
            db.execute('TRUNCATE availability_run CASCADE')
            self.start_verified_paper(db, event)
            with patch.object(worker, 'controls', return_value=dict(stopped=False, source_paused=True)):
                await scheduler.tick()
            self.assertEqual(db.execute('SELECT attempts FROM ev_experiment_task').fetchone(), dict(attempts=0))
            reset = worker.now() + timedelta(days=10)
            worker.window_id = 'fixture:smaller'
            worker.ledger.create_window(worker.window_id, limit=50000, initial_used=0, reserve=5000,
                                        reset_at=reset, requests_per_minute=50)

            async def at_planning_limit():
                # The ordinary account plan is full although the hard reserve
                # still leaves 5,000 objects in this synthetic account.
                return dict(used=40000, limit=50000, reset_at=reset, requests_per_minute=50, at=worker.now())

            worker.collector.account_usage = at_planning_limit
            await scheduler.tick()
            self.assertFalse(requests)
            ledger = worker.ledger.status(worker.window_id)
            self.assertEqual((ledger['initial_used'], ledger['charged'], ledger['held']), (40000, 0, 0))
            self.assertEqual(scheduler.progress['last_failure']['reason'], 'sgo_ordinary_account_planning_limit')

    async def test_ticket_followup_runs_without_browser_and_final_keeps_bounded_corrections(self):
        now=datetime.now(timezone.utc)
        start=now-timedelta(hours=4)+timedelta(seconds=1)
        data=source_data(start,final=True)
        parsed=self.frame(data)
        event=acquisition.event_metadata(parsed.events[0],parsed.receipt_sha256)
        with self.connect() as db:
            experiment.discover(db,[event],at=start-timedelta(minutes=20))
            durable_trade(db, db.execute('SELECT id FROM ev_experiment_game').fetchone()['id'])
        # The fixture's fourth-hour window starts one second from now. Moving
        # just the declared target back is unnecessary: wait for its real clock.
        import asyncio
        await asyncio.sleep(1.05)
        service,worker,requests=self.worker(data)
        scheduler=acquisition.ExperimentAcquisition(service,connector=self.connect)
        with patch.object(acquisition,'connect',self.connect):
            await scheduler.tick()
            self.assertEqual(scheduler.progress['last_saved']['state'],'final')
            await scheduler.tick()
        with self.connect() as db:
            task=db.execute("SELECT state,attempts FROM ev_experiment_task WHERE checkpoint='outcome'").fetchone()
            self.assertEqual(task['state'],'pending')
            self.assertEqual(task['attempts'],1)
        self.assertEqual(len(requests),1)
        self.assertNotIn('includeAltLines',requests[0])
        self.assertEqual(worker.ledger.status(worker.window_id)['charged'],1)

    async def test_activation_stops_old_nonfinal_cohort_poll_writes(self):
        data=source_data(datetime.now(timezone.utc)+timedelta(hours=1),scores=True)
        parsed=self.frame(data)
        with self.connect() as db:
            experiment.activate(db)
            before=db.execute('SELECT count(*) n FROM research_record').fetchone()['n']
        from app.collection.sgo_game_results import ingest
        with patch('app.storage.store.connect',self.connect), patch('app.research.records.import_sporting',side_effect=AssertionError('legacy polling resumed')):
            result=ingest(parsed,known_at=datetime.now(timezone.utc).isoformat())
        self.assertEqual(result['nonfinal'],1)
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) n FROM research_record').fetchone()['n'],before)

    async def test_retained_recovery_requires_original_bytes_and_unique_ledger_attempt(self):
        from dataclasses import replace
        from app.research.ev_movement import build_snapshot, reproduce_checkpoint
        from app.storage.market_snapshot_recovery import recover
        from app.storage.acquisition_snapshot import read_snapshot
        from app.comparison import fee_mode
        data=source_data(datetime.now(timezone.utc)+timedelta(hours=1))
        self.frame(data)
        service,worker,requests=self.worker(data)
        scheduler=acquisition.ExperimentAcquisition(service,connector=self.connect)
        scheduler._prepare(worker.now())
        task=scheduler._claim(worker.now())
        with patch.object(acquisition,'connect',self.connect):
            acquired=await acquisition.acquire(worker,task)
        legacy_page=replace(acquired['page'],pull_id=None,attempt_id=None,request_scope=None,received_at=None)
        with self.connect() as db:
            fee_mode.set_enabled(db,False)
            legacy=build_snapshot(db,legacy_page,request_scope=acquired['request_scope'],
                dispatch_at=acquired['dispatch_at'].isoformat(),known_at=acquired['known_at'].isoformat())
            legacy['acquisition']={key:value for key,value in acquired['acquisition'].items()
                                   if key not in ('pull_id','attempt_id')}
            saved=experiment.capture(db,task['game_id'],task['checkpoint'],legacy,token=task['token'],
                requested_at=acquired['dispatch_at'],received_at=acquired['received_at'],
                known_at=worker.now(),scope=acquired['request_scope'])
            self.assertEqual(saved['state'],'captured')
            original=db.execute('SELECT payload FROM ev_experiment_record WHERE id=%s',(saved['id'],)).fetchone()['payload']
            db.execute('TRUNCATE public.market_pull CASCADE')
            result=recover(db,ledger_path=self.directory/'ledger.sqlite3',receipt_root=self.directory/'originals')
            self.assertEqual(result['linked'],1,result)
            pull=db.execute('SELECT * FROM public.market_pull').fetchone()
            self.assertLess(pull['started_order'],0)
            self.assertEqual(pull['state'],'complete')
            frozen=read_snapshot(db,pull['pull_id'])
            self.assertEqual([o.get('calculation_payload',{}).get('raw') if o.get('calculation_payload') else None for o in legacy['offers']],
                             [o.get('calculation_payload',{}).get('raw') if o.get('calculation_payload') else None for o in frozen['offers']])
            self.assertGreater(reproduce_checkpoint(frozen)['numeric_screen_results'],0)
            self.assertEqual(db.execute('SELECT payload FROM ev_experiment_record WHERE id=%s',(saved['id'],)).fetchone()['payload'],original)
            again=recover(db,ledger_path=self.directory/'ledger.sqlite3',receipt_root=self.directory/'originals')
            self.assertEqual(again['linked'],0)
        self.assertEqual(len(requests),1)

    async def test_retained_shared_attempt_recovers_each_missing_member_independently(self):
        from app.collection.original_receipts import checkpoint_page, read
        from app.storage import acquisition_snapshot
        from app.storage.market_snapshot_recovery import recover

        at = datetime.now(timezone.utc)
        begins = at + timedelta(minutes=10, seconds=-2)
        full = source_data(begins)
        first = full['data'][0]
        for suffix in ('-2', '-3'):
            other = deepcopy(first)
            other['eventID'] += suffix
            full['data'].append(other)
        parsed = self.frame(full)
        known_early = at - timedelta(minutes=12)
        with self.connect() as db:
            db.execute('TRUNCATE public.market_pull CASCADE')
            experiment.discover(db, [acquisition.event_metadata(event, parsed.receipt_sha256)
                                     for event in parsed.events], at=known_early)
            for claim in experiment.due(db, at=known_early, limit=3):
                experiment.fail_checkpoint(db, claim['game_id'], 'early', 'fixture_early_unavailable',
                                           token=claim['token'], at=known_early)

        service, worker, requests = self.worker(full)
        scheduler = acquisition.ExperimentAcquisition(service, connector=self.connect)
        with patch.object(acquisition, 'connect', self.connect):
            self.assertTrue(await scheduler.tick())
        self.assertEqual(len(requests), 1)

        with self.connect() as db:
            immutable = db.execute("""SELECT id,payload FROM public.ev_experiment_record
                WHERE kind='checkpoint' AND checkpoint='late' ORDER BY id""").fetchall()
            self.assertEqual(len(immutable), 3)
            captures = [experiment._value(record, experiment._closure(db, [record['id']]))['snapshot']
                        for record in immutable]
            db.execute('TRUNCATE public.market_pull CASCADE')
            for position, capture in enumerate(captures[:2]):
                provenance = capture['acquisition']
                params = capture['request_scope']
                manifest_order = 500 + position
                acquisition_snapshot.start(db, params, at=at, pull_id=provenance['pull_id'],
                                           started_order=manifest_order)
                if position == 0:
                    raw, body = read(provenance['original_response']['id'], root=self.directory/'originals')
                    page = checkpoint_page(body, raw, params, provenance['batch'], params['eventIDs'],
                        pull_id=provenance['pull_id'], attempt_id=provenance['attempt_id'],
                        venues=set(params['bookmakerID'].split(',')))
                    acquisition_snapshot.publish(db, page, capture)

            result = recover(db, ledger_path=self.directory/'ledger.sqlite3', receipt_root=self.directory/'originals')
            self.assertEqual(result, dict(linked=2, skipped=dict(already_linked=1), provider_requests=0))
            for position, capture in enumerate(captures):
                provenance = capture['acquisition']
                event = capture['source_event']['event_id']
                pull = db.execute("""SELECT p.started_order,r.attempt_id,r.membership,r.receipt_sha256
                    FROM public.market_pull p JOIN public.market_pull_receipt r USING(pull_id)
                    WHERE p.pull_id=%s""", (provenance['pull_id'],)).fetchone()
                if position < 2:
                    self.assertEqual(pull['started_order'], 500 + position)
                else:
                    self.assertLess(pull['started_order'], 0)
                self.assertEqual(pull['attempt_id'], provenance['attempt_id'])
                self.assertEqual(pull['receipt_sha256'], provenance['receipt_sha256'])
                self.assertEqual(pull['membership']['event_ids'], [event])
                self.assertCountEqual(pull['membership']['physical_event_ids'],
                                      [source['eventID'] for source in full['data']])
                retained = acquisition_snapshot.read_snapshot(db, provenance['pull_id'])
                self.assertEqual(retained['source_event']['event_id'], event)
            self.assertEqual(db.execute("""SELECT id,payload FROM public.ev_experiment_record
                WHERE kind='checkpoint' AND checkpoint='late' ORDER BY id""").fetchall(), immutable)
            again = recover(db, ledger_path=self.directory/'ledger.sqlite3', receipt_root=self.directory/'originals')
            self.assertEqual(again, dict(linked=0, skipped=dict(already_linked=3), provider_requests=0))
            self.assertEqual(len(requests), 1)

    async def test_restart_keeps_durable_last_receipt_separate_from_runtime_availability(self):
        from psycopg.types.json import Jsonb
        from app.collection.runtime_status import RuntimeState, read_runtime, HEARTBEAT_SECONDS
        from app.storage.acquisition_snapshot import start

        now=datetime.now(timezone.utc)
        received=now-timedelta(seconds=30)
        panel=dict(provider='sportsgameodds',metrics={},last_valid_receipt_at=None,
                   worker_behavior='waiting_for_cycle',status=dict(novig=dict(state='available')))
        state=RuntimeState(self.connect)
        snapshot=dict(runtime_id='before-restart',state='running',config=dict(enabled=True,
            aggregate_provider='sportsgameodds'),states=dict(sportsgameodds=dict(state='available')),
            dispatch=True,status=dict(sources=[panel]),fingerprint='before-restart',
            paused_sources=[],global_stopped=False)
        with self.connect() as db,patch('app.collection.runtime_status.clock',return_value=now):
            db.execute('TRUNCATE public.market_pull CASCADE')
            pull=start(db,dict(eventIDs='receipt-fixture',oddID=','.join(acquisition.ODD_IDS),
                bookmakerID=','.join(acquisition.BOOKS),includeAltLines=True),at=received)
            db.execute('''INSERT INTO public.market_pull_receipt
                (pull_id,attempt_id,receipt_sha256,received_at,membership) VALUES(%s,%s,%s,%s,%s)''',
                (pull,'accepted-before-restart','a'*64,received,
                 Jsonb(dict(event_ids=['receipt-fixture'],next_cursor_present=False))))
            state.write_snapshot(snapshot)
            # A new process publishes an empty diagnostic cache. Its healthy
            # heartbeat says nothing about whether a valid receipt existed.
            state.write_snapshot(dict(snapshot,runtime_id='after-restart',fingerprint='after-restart'))
            owner=read_runtime(db,at=now)
            self.assertTrue(owner['healthy'])
            self.assertEqual(owner['states']['sportsgameodds']['state'],'available')
            source=owner['status']['sources'][0]
            self.assertEqual(datetime.fromisoformat(source['last_valid_receipt_at']),received)
            self.assertEqual(source['last_valid_receipt_basis'],'accepted_acquisition_receipt')
            self.assertEqual(source['metrics'],{})
            expired=read_runtime(db,at=now+timedelta(seconds=HEARTBEAT_SECONDS+1))
            self.assertFalse(expired['healthy'])
            self.assertEqual(expired['states']['sportsgameodds']['state'],'unavailable')
            self.assertEqual(datetime.fromisoformat(expired['status']['sources'][0]['last_valid_receipt_at']),received)
            # This fallback is a passive read; it does not fabricate worker
            # metrics, renew a heartbeat or rewrite the committed source panel.
            stored=db.execute('SELECT status,heartbeat_at FROM data_runtime WHERE singleton').fetchone()
            self.assertEqual(stored['status']['sources'][0],panel)
            self.assertEqual(stored['heartbeat_at'],now)
            # A workspace read needs the durable receipt, but submission must
            # succeed while receipt reads are blocked in a different session.
            def control_connection():
                reader = self.connect()
                reader.execute("SET statement_timeout='500ms'")
                return reader

            with db.transaction():
                db.execute('LOCK public.market_pull_receipt IN ACCESS EXCLUSIVE MODE')
                control = RuntimeState(control_connection).submit('after-restart', 'stop', {})
            self.assertEqual(state.result(control)['state'], 'pending')
