"""Independent exact Novig commits and deferred reference invalidation on PG16."""

import asyncio
from copy import deepcopy
from datetime import timedelta
from email.utils import format_datetime
from threading import Event
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from app.collection.native_trading import NativeTrading
from app.collection.novig_experiment_depth import MARKETS_PATH
from app.storage import native_trading, native_trading_dashboard
from app.storage.native_trading_sgo_publication import drain_references, queue_page
from app.storage.store import stamp
from tests.latest_board_fixture import SOCKET
from tests.novig_paper_fixture import production_receipt, running_sources
from tests.pregame_fixture import AT, PregameFixture, page
from tests.test_native_trading_sql import native_book


@skipUnless(SOCKET, 'Disposable PostgreSQL required')
class NovigIndependentPublicationSQL(PregameFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.at = stamp(AT)
        self.receipt_id = 'novig:independent-' + uuid4().hex
        with self.connect() as db:
            db.execute('TRUNCATE native_trading_offer,native_trading_book_summary,native_trading_snapshot,native_trading_sgo_game')
            db.execute('DELETE FROM data_runtime')
            db.execute('TRUNCATE native_trading_reference_pending')
            self.ingest(db, page())
            self.source, self.book = native_book(db, self.at)
            self.book = production_receipt(self.book)
            self.book['sequence'] = 1652
            self.book['valid_until'] = (self.at + timedelta(seconds=5)).isoformat()
            self.book['receipts'][0].update(sequence=1652, receipt_id=self.receipt_id,
                requested_at=(self.at-timedelta(milliseconds=346)).isoformat())
            running_sources(db, self.at)
        idle = Event()  # Paid admission is still active.
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set(), runtime_id='fixture',
                                  sink=SimpleNamespace(sgo_monitor_admission_idle=idle))
        self.worker = NativeTrading(SimpleNamespace(service=service, _near_checkpoint=lambda: False),
                                    connector=self.connect, now=lambda: self.at)

    def timing(self):
        return dict(pregame_main=True, independent_quote=True, book_valid_until=self.book['valid_until'])

    async def test_novig_only_revalues_committed_sportsbook_change_after_source_resumes(self):
        from dataclasses import replace
        import json

        from app.collection.sportsgameodds_adapter import parse_page
        from app.storage.sportsgameodds_reference import group_dashboard_changes, prepare_page, upsert_rows

        self.worker.monitor_admission_idle().set()
        self.worker.last_pruned = self.worker.last_identity_policy_check = self.at
        statement = 'SELECT snapshot_id,net_ev,book FROM native_trading_offer'
        with patch('app.collection.current_policy.novig_only', return_value=True, create=True):
            self.assertTrue(await self.worker.save({'exact': self.book}, timing=self.timing()))
            with self.connect() as db:
                original = db.execute(statement).fetchone()
                self.assertIsNotNone(original['net_ev'])
                self.at += timedelta(seconds=10)
                data = page()
                price = data['data'][0]['odds']['points-home-game-sp-home']['byBookmaker']['fanduel']
                price.update(odds='+120', lastUpdatedAt=self.at.isoformat())
                parsed = parse_page(json.dumps(data).encode(), self.at.isoformat())
                acquired = replace(parsed, pull_id='new', attempt_id='new-attempt', request_scope={})
                changes = []
                upsert_rows(db, prepare_page(acquired), dashboard_changes=changes)
                for (received, digest), rows in group_dashboard_changes(changes).items():
                    queue_page(db, rows, received_at=received, receipt_sha256=digest)
            self.worker.owner.service.paused_sources.add('sportsgameodds')
            self.assertIsNone(self.worker._write_maintenance())
            with self.connect() as db:
                self.assertEqual(db.execute(statement).fetchone(), original)
            self.worker.owner.service.paused_sources.clear()
            self.assertEqual(self.worker._write_maintenance()['published'], 1)
            with self.connect() as db:
                changed = db.execute(statement).fetchone()
            self.assertNotEqual(changed['snapshot_id'], original['snapshot_id'])
            self.assertIsNotNone(changed['net_ev'])
            self.assertNotEqual(changed['net_ev'], original['net_ev'])
            self.assertEqual(changed['book'], original['book'])

    async def test_ordinary_rotation_restores_exact_margin_without_quote_eviction(self):
        with self.connect() as db:
            remaining = 8 * 1024 * 1024
            db.execute("""INSERT INTO native_trading_snapshot VALUES
                ('aged','other',%s,%s,'{}'),('recent','protected',%s,1024,'{}')""",
                (self.at-timedelta(minutes=3), native_trading.SNAPSHOT_BUDGET-remaining, self.at))
            quote = {'exact': self.book}
            refused = native_trading.publish(db, quote, at=self.at, exact_quote=True)
            self.assertEqual(refused['reason'], 'native_snapshot_capacity')
            self.assertEqual(db.execute('SELECT count(*) n FROM native_trading_snapshot').fetchone()['n'], 2)
            native_trading.publish(db, {'fixture': {}}, at=self.at)
            self.assertEqual(db.execute('SELECT id FROM native_trading_snapshot').fetchall(), [{'id': 'recent'}])
            result = native_trading.publish(db, quote, at=self.at, exact_quote=True)
            self.assertEqual(result['published'], 1)

    async def test_catalog_filters_unrelated_strikes_without_changing_snapshot(self):
        with self.connect() as db:
            db.execute("""INSERT INTO sgo_quote_revision
                (id,event_id,bookmaker_id,source_order,received_order,expires_at,revision,facts,is_current)
                SELECT md5(id)||md5(revision),event_id,bookmaker_id,source_order,received_order,
                    expires_at,revision,facts||'{"line":"38.5","alternate":true}'::jsonb,true
                FROM sgo_quote_revision WHERE is_current AND bookmaker_id='fanduel'""")
            read = native_trading.read_event
            counts = []

            def observed(*args, **kwargs):
                rows = read(*args, **kwargs)
                counts.append(len(rows))
                return rows

            def publish():
                with db.transaction(force_rollback=True), patch.object(native_trading, 'read_event', observed):
                    result = native_trading.publish(db, {'catalog': deepcopy(self.book)}, at=self.at)
                    self.assertEqual(result['published'], 1)
                    return db.execute('SELECT id,payload FROM native_trading_snapshot').fetchone()

            with patch.object(native_trading, '_publication_strikes', return_value=None):
                full = publish()
            self.assertEqual(publish(), full)
            self.assertLess(counts[1], counts[0])

    async def test_quote_commits_with_paid_admission_and_unrelated_publication_fence_held(self):
        with self.connect() as ordinary, ordinary.transaction():
            ordinary.execute('SELECT pg_advisory_xact_lock(%s)', (native_trading.PUBLICATION_LOCK,))
            queue_page(ordinary, [dict(event_id=self.source['id'], material=True, kind='confirmed')],
                       received_at=self.at, receipt_sha256='2'*64)
            timing = self.timing()
            self.assertTrue(await self.worker.save({'exact': self.book}, timing=timing))
            with self.connect() as observer:
                head = observer.execute('SELECT snapshot_id,book FROM native_trading_offer').fetchone()
                self.assertEqual(head['book']['sequence'], 1652)
                self.assertEqual(observer.execute('SELECT count(*) n FROM native_trading_snapshot WHERE id=%s',
                                                 (head['snapshot_id'],)).fetchone()['n'], 1)
                self.assertEqual(observer.execute('SELECT count(*) n FROM native_trading_reference_pending').fetchone()['n'], 0)
            self.assertEqual(timing['monitor_wait_ms'], 0)
            self.assertLess(timing['local_publication_queue_ms'], 500)

    async def test_first_exact_insert_committing_after_an_empty_drain_is_reconciled(self):
        with self.connect() as exact, self.connect() as ordinary:
            with exact.transaction():
                exact.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                result = native_trading.publish(exact, {'new': self.book}, at=self.at, exact_quote=True)
                self.assertEqual(result['published'], 1)
                with ordinary.transaction():
                    ordinary.execute('SELECT pg_advisory_xact_lock(%s)', (native_trading.PUBLICATION_LOCK,))
                    queue_page(ordinary, [dict(event_id=self.source['id'], material=True, kind='confirmed')],
                               received_at=self.at, receipt_sha256='b' * 64)
                with ordinary.transaction():
                    empty = drain_references(ordinary, at=self.at)
                    self.assertTrue(empty['completed'])
                    self.assertEqual(empty['published'], 0)
            # The exact writer has now committed its older snapshot. Recovery
            # must work after a restart, without another incoming SGO page.
            with ordinary.transaction():
                self.assertIsNone(drain_references(ordinary, at=self.at, paused=['novig']))
            with ordinary.transaction():
                recovered = drain_references(ordinary, at=self.at)
                self.assertEqual(recovered['published'], 1)
                self.assertTrue(recovered['completed'])
            self.assertIsNone(drain_references(ordinary, at=self.at))
            head = ordinary.execute("""SELECT o.book,p.revision,o.game_link->>'reference_delivery_revision' AS actual
                FROM native_trading_offer o JOIN native_trading_reference_pending p
                ON p.event_id=o.game_link->>'sgo_event_id'""").fetchone()
            self.assertEqual(head['revision'], head['actual'])
            self.assertEqual(head['book']['sequence'], 1652)

    async def test_ordinary_dashboard_quote_commits_against_last_paid_reference(self):
        timing = dict(pregame_main=False, book_valid_until=self.book['valid_until'])

        async def detail(_client, _plan, _cutoff):
            yield True, {'exact': self.book}, timing

        with self.connect() as ordinary, ordinary.transaction():
            ordinary.execute('SELECT pg_advisory_xact_lock(%s)', (native_trading.PUBLICATION_LOCK,))
            # This event revision is invisible until the paid owner commits.
            queue_page(ordinary, [dict(event_id=self.source['id'], material=True, kind='changed')],
                       received_at=self.at, receipt_sha256='4'*64)
            with patch.object(self.worker, '_novig_batches', detail):
                self.assertTrue(await asyncio.wait_for(
                    self.worker.read_novig(None, {'planned': self.book}, self.at + timedelta(seconds=6)), 2))

            with self.connect() as observer:
                head = observer.execute('''SELECT o.snapshot_id,s.payload FROM native_trading_offer o
                    JOIN native_trading_snapshot s ON s.id=o.snapshot_id''').fetchone()
                self.assertEqual(head['payload']['book']['sequence'], 1652)
                self.assertEqual(head['payload']['book']['valid_until'], self.book['valid_until'])
                self.assertEqual(head['payload']['book']['levels'], self.book['levels'])
                self.assertEqual(head['payload']['row']['reference_checked_at'], self.at.isoformat())
                inputs = head['payload']['reference']['required_input_prices']
                self.assertEqual(len(inputs), 4)
                self.assertTrue(all(row['input_revision'] for row in inputs))
                self.assertNotIn('reference_delivery_revision', head['payload'])
                self.assertEqual(observer.execute('SELECT count(*) n FROM native_trading_reference_pending').fetchone()['n'], 0)

        self.assertTrue(timing['independent_quote'])
        self.assertEqual(timing['monitor_wait_ms'], 0)
        self.assertEqual(timing['published_rows'], 1)
        outcome, = timing['exact_outcomes'].values()
        self.assertEqual(outcome['revision'], head['snapshot_id'])
        self.assertEqual(outcome['reference_inputs'], [(row['input_id'], row['input_revision']) for row in inputs])
        self.assertEqual(outcome['sequence'], 1652)
        self.assertEqual(outcome['ask'], self.book['levels'][0]['price'])
        self.assertEqual(outcome['contracts'], self.book['levels'][0]['quantity'])
        self.assertGreaterEqual(timing['market_fence_ms'], 0)
        catalog = deepcopy(self.book)
        old_at = self.at - timedelta(seconds=1)
        catalog.update(catalog_only=True, sequence=None, source_at=None)
        catalog['levels'][0]['price'] = '.40'
        catalog['receipts'] = [dict(source='novig_public_v3', status=200, path=MARKETS_PATH,
            date=format_datetime(old_at, usegmt=True), received_at=old_at.isoformat(), sha256='5'*64)]
        with self.connect() as db:
            result = native_trading.publish(db, {'late catalog': catalog}, at=self.at)
            self.assertEqual(result['published'], 0)
            self.assertEqual(db.execute('SELECT snapshot_id FROM native_trading_offer').fetchone()['snapshot_id'],
                             head['snapshot_id'])

    async def test_pending_generation_same_price_depth_reprice_and_regressive_sequence(self):
        with self.connect() as db:
            queue_page(db, [dict(event_id=self.source['id'], material=True, kind='confirmed')],
                       received_at=self.at, receipt_sha256='7'*64)
            revision = db.execute('SELECT revision FROM native_trading_reference_pending').fetchone()['revision']
        checked_at = self.at.isoformat()
        snapshots = []
        for sequence, price, quantity in [(1652, '.25', '20000'), (1652, '.25', '20000'),
                                          (1653, '.25', '20500'), (1654, '.36', '10000'),
                                          (1653, '.28', '30000')]:
            self.at += timedelta(seconds=1)
            image = production_receipt(dict(self.book, source_at=None, sequence=sequence,
                received_at=self.at.isoformat(), valid_until=(self.at+timedelta(seconds=5)).isoformat(),
                levels=[dict(price=price, quantity=quantity)]))
            image['receipts'][0]['receipt_id'] = 'novig:' + uuid4().hex
            timing = dict(self.timing(), book_valid_until=image['valid_until'])
            self.assertTrue(await self.worker.save({'exact': image}, timing=timing))
            outcome, = timing['exact_outcomes'].values()
            if len(snapshots) == 4:
                self.assertEqual(outcome['reason'], 'native_book_not_adopted')
                self.assertEqual(timing['published_rows'], 0)
                continue
            self.assertEqual(outcome['reference_generation'], revision)
            self.assertEqual(outcome['reference_checked_at'], checked_at)
            self.assertEqual((outcome['ask'], outcome['contracts']), (price, quantity))
            self.assertEqual(len(outcome['reference_inputs']), 4)
            snapshots.append(outcome['revision'])
        self.assertEqual(len(set(snapshots)), 4)
        with self.connect() as db:
            head = db.execute('SELECT snapshot_id,book FROM native_trading_offer').fetchone()
            self.assertEqual(head['snapshot_id'], snapshots[-1])
            self.assertEqual(head['book']['sequence'], 1654)
            self.assertFalse(db.execute('SELECT completed FROM native_trading_reference_pending').fetchone()['completed'])

    async def test_blocked_pairs_yield_to_a_free_market_then_retry_their_original_receipts(self):
        markets = ('first', 'second', 'free')
        samples = {key: self.timing() for key in markets}
        receipts = {key: 'novig:' + uuid4().hex for key in markets}
        writes = []
        write = self.worker.write

        async def batches(*args):
            for key in markets:
                image = deepcopy(self.book)
                image['market_id'] = key
                image['_record']['quote']['source']['native_market_id'] = key
                image['receipts'][0]['receipt_id'] = receipts[key]
                yield True, {key: image}, samples[key]

        with self.connect() as holder:
            locks = [(native_trading.EXACT_MARKET_LOCK, self.book['event_id'] + '|' + key) for key in markets[:2]]
            for lock in locks:
                holder.execute('SELECT pg_advisory_lock(%s,hashtext(%s))', lock)

            def release_after_peer_commit(batch, **kwargs):
                key, = batch
                result = write(batch, **kwargs)
                writes.append((key, batch[key]['receipts'][0]['receipt_id'], result.get('published', 0)))
                if key == 'free' and result.get('published'):
                    self.assertEqual(holder.execute('SELECT native_market_id FROM native_trading_offer').fetchall(),
                                     [{'native_market_id': 'free'}])
                    for lock in locks:
                        holder.execute('SELECT pg_advisory_unlock(%s,hashtext(%s))', lock)
                return result

            with patch.object(self.worker, '_novig_batches', batches), patch.object(
                    self.worker, 'write', release_after_peer_commit):
                await self.worker.read_novig(None, markets, self.at + timedelta(seconds=6))
        self.assertEqual([key for key, _, n in writes if n][0], 'free')
        self.assertTrue(all(receipt == receipts[key] for key, receipt, _ in writes))
        self.assertCountEqual([key for key, _, n in writes if n], markets)
        for key in markets:
            self.assertEqual(samples[key]['disposition'], 'committed')
            self.assertEqual(bool(samples[key].get('market_retries')), key != 'free')
        self.assertFalse(self.worker.pending_publications)

    async def test_busy_market_retry_observes_newer_committed_sequence_and_withdrawal(self):
        write = self.worker.write
        blocked = Event()

        def observe_write(*args, **kwargs):
            result = write(*args, **kwargs)
            if result.get('reason') == 'native_publication_lock_timeout':
                blocked.set()
            return result

        for sequence in (1653, 1654):
            blocked.clear()
            timing = self.timing()
            self.at += timedelta(seconds=1)
            newer = production_receipt(dict(self.book, source_at=self.at.isoformat(),
                received_at=self.at.isoformat(), sequence=sequence))
            newer['receipts'][0]['receipt_id'] = 'novig:' + uuid4().hex
            if sequence == 1654:
                newer.update(reason='native_market_withdrawn', levels=[])
            with self.connect() as holder, patch.object(self.worker, 'write', observe_write):
                with holder.transaction():
                    result = native_trading.publish(holder, {'newer': newer}, at=self.at)
                    self.assertEqual(result['published'], 1)
                    pending = asyncio.create_task(self.worker.save({'older': self.book}, timing=timing))
                    self.assertTrue(await asyncio.to_thread(blocked.wait, 2))
                self.assertTrue(await pending)
                outcome, = timing['exact_outcomes'].values()
                self.assertGreater(timing['market_retries'], 0)
                self.assertEqual(outcome['reason'], 'native_book_not_adopted')
                self.assertEqual(timing['published_rows'], 0)
                head = holder.execute('SELECT book FROM native_trading_offer').fetchone()['book']
                self.assertEqual(head['sequence'], sequence)
                self.assertEqual(head.get('reason'), newer.get('reason'))
                self.assertEqual(head['levels'], newer['levels'])

    async def test_different_markets_can_share_first_occurrence_registration(self):
        self.worker.monitor_admission_idle().set()
        ordinary = deepcopy(self.book)
        market = 'ordinary-market'
        ordinary['market_id'] = market
        ordinary['_record']['quote']['source']['native_market_id'] = market
        ordinary['receipts'][0]['receipt_id'] = 'novig:ordinary-' + uuid4().hex
        first_read = Event()
        other_committed = Event()
        anchors = native_trading.anchors

        def read_anchors(*args, **kwargs):
            found = anchors(*args, **kwargs)
            if not first_read.is_set():
                first_read.set()
                assert other_committed.wait(5)
            return found

        timing = self.timing()
        with patch.object(native_trading, 'anchors', read_anchors):
            exact = asyncio.create_task(self.worker.save({'exact': self.book}, timing=timing))
            try:
                self.assertTrue(await asyncio.to_thread(first_read.wait, 5))
                self.assertTrue(await self.worker.save({'ordinary': ordinary}))
            finally:
                other_committed.set()
                self.assertTrue(await exact)

        self.assertEqual(timing['serialization_retries'], 1)
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) n FROM native_trading_sgo_game').fetchone()['n'], 1)
            heads = db.execute('SELECT native_market_id,canonical_game_id,book FROM native_trading_offer').fetchall()
            self.assertEqual({row['native_market_id'] for row in heads}, {self.book['market_id'], market})
            self.assertEqual(len({row['canonical_game_id'] for row in heads}), 1)
            self.assertTrue(all(row['book']['valid_until'] == self.book['valid_until'] for row in heads))

    async def test_delayed_exact_quote_commits_original_clocks_without_freeze_or_send(self):
        # The worker is backlogged until after the real confirmation window.
        timing = self.timing()
        self.at = stamp(self.book['valid_until']) + timedelta(seconds=1)
        with self.connect() as db:
            before = [db.execute('SELECT count(*) n FROM ' + table).fetchone()['n']
                      for table in ('paper_first_decision', 'execution_order_intent')]
        self.assertTrue(await self.worker.save({'delayed': self.book}, timing=timing))
        self.assertEqual(timing['published_rows'], 1)
        with self.connect() as db:
            after = [db.execute('SELECT count(*) n FROM ' + table).fetchone()['n']
                     for table in ('paper_first_decision', 'execution_order_intent')]
            self.assertEqual(after, before)
            audit = db.execute('SELECT disposition,destinations FROM receipt_audit_item WHERE receipt_id=%s',
                               (self.receipt_id,)).fetchone()
            self.assertEqual(audit['disposition'], 'accepted')
            head, = db.execute('SELECT book,snapshot_id FROM native_trading_offer').fetchall()
            self.assertEqual(audit['destinations'][0]['revision'], head['snapshot_id'])
            self.assertEqual(head['book']['sequence'], 1652)
            for key in ('valid_until', 'received_at', 'levels'):
                self.assertEqual(head['book'][key], self.book[key])
        # Recreate the worker with no local queue, then replay the very same receipt.
        restarted = NativeTrading(self.worker.owner, connector=self.connect, now=lambda: self.at)
        retry = self.timing()
        self.assertTrue(await restarted.save({'duplicate': self.book}, timing=retry))
        self.assertEqual(retry['published_rows'], 0)
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) n FROM native_trading_snapshot').fetchone()['n'], 1)
            offer, = native_trading_dashboard.current_offers(db, at=self.at, observed=True)
            self.assertEqual(offer['snapshot_id'], head['snapshot_id'])
            self.assertFalse(offer['executable'])
            self.assertEqual(offer['quote_authority']['reason'], 'native_book_confirmation_expired')
            self.assertEqual(offer['quote_authority']['book_valid_until'], stamp(self.book['valid_until']))

    async def test_completed_reference_delivery_keeps_paused_old_heads_invalidated(self):
        self.assertTrue(await self.worker.save({'exact': self.book}, timing=self.timing()))
        with self.connect() as db:
            queue_page(db, [dict(event_id=self.source['id'], material=True, kind='confirmed')],
                       received_at=self.at+timedelta(milliseconds=1), receipt_sha256='3'*64)
            with db.transaction():
                result = drain_references(db, at=self.at, paused=['novig'])
            self.assertTrue(result['completed'])
            state = db.execute('SELECT revision,completed FROM native_trading_reference_pending').fetchone()
            self.assertTrue(state['completed'])
            coverage = native_trading.coverage(db, at=self.at)
            self.assertIn('native_reference_publication_pending', str(coverage))
            newer = deepcopy(self.book)
            newer.update(sequence=1653, received_at=(self.at+timedelta(milliseconds=2)).isoformat())
            newer['receipts'][0].update(received_at=newer['received_at'], sequence=1653)
            native_trading.publish(db, {'newer': newer}, at=self.at+timedelta(milliseconds=2), exact_quote=True)
            payload = db.execute('''SELECT s.payload FROM native_trading_offer o
                JOIN native_trading_snapshot s ON s.id=o.snapshot_id''').fetchone()['payload']
            self.assertEqual(payload['reference_delivery_revision'], state['revision'])
