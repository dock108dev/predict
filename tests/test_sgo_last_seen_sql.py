"""Rolling saved odds survive working input expiry and optional write failures."""
import json
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import AsyncMock, patch

from tests.latest_board_fixture import SOCKET
from tests.pregame_fixture import AT, PregameFixture, page


@skipUnless(SOCKET, 'Disposable PostgreSQL required')
class SgoLastSeenSQL(PregameFixture):
    async def test_main_index_keeps_unavailable_mains_and_skips_retained_alternates(self):
        with self.connect() as db, db.transaction():
            db.execute("""INSERT INTO public.sgo_quote_revision
                (id,event_id,bookmaker_id,source_order,received_order,expires_at,revision,facts,is_current)
                SELECT i::text,'slate','book',1,1,now(),'original',
                       jsonb_build_object('alternate',i>3,'available',i<>2),i<>3
                FROM generate_series(1,1500) i""")
            db.execute('ANALYZE public.sgo_quote_revision')
            # Check index eligibility without relying on costs in a tiny test database.
            db.execute('SET LOCAL enable_seqscan=off')
            mains = """SELECT id FROM public.sgo_quote_revision
                WHERE event_id='slate' AND is_current AND facts->'alternate'='false'::jsonb"""
            plan = db.execute('EXPLAIN (FORMAT JSON) ' + mains).fetchone()['QUERY PLAN']
            self.assertIn('sgo_current_main_event', json.dumps(plan))
            self.assertEqual({row['id'] for row in db.execute(mains)}, {'1', '2'})

    async def test_admitted_main_price_changes_replace_one_saved_record(self):
        from app.collection.current_database import DatabaseIngressSink
        from app.collection.current_policy import DEFAULT
        from app.collection.current_service import CurrentService
        from app.collection.local_ownership import LocalOwnership
        from app.collection.sportsgameodds_adapter import parse_page
        from app.collection.sportsgameodds_worker import SportsGameOddsWorker
        from app.dashboard.current_state import CurrentStore
        from app.storage import sgo_last_seen
        from app.storage.store import stamp

        at = stamp(AT)
        current = at

        def payload(receipt_minute, price, *, source_minute=None, spread=None, empty=False, withdraw=False):
            raw = page()
            if source_minute is None:
                source_minute = receipt_minute
            source_at = (at + timedelta(minutes=source_minute)).isoformat()
            odds = raw['data'][0]['odds']
            for odd in odds.values():
                side = odd['sideID']
                # The selected books are distinct from the trusted EV-model books.
                odd['byBookmaker']['hardrockbet'] = dict(odd['byBookmaker']['fanduel'],
                    odds=price if side == 'home' else '-110', lastUpdatedAt=source_at)
                if spread is not None:
                    odd['byBookmaker']['hardrockbet']['spread'] = f'-{spread}' if side == 'home' else spread
                if withdraw:
                    odd['byBookmaker']['hardrockbet']['available'] = False
            if empty:
                raw['data'][0]['odds'] = {}
            received_at = (at + timedelta(minutes=receipt_minute)).isoformat()
            return parse_page(json.dumps(raw).encode(), received_at)

        def read_saved():
            with self.connect() as db:
                return db.execute('SELECT * FROM public.sgo_last_seen').fetchall()

        def hard_rock_home(snapshot):
            return next(member for member in snapshot['members']
                        if member['bookmaker_id'] == 'hardrockbet' and member['side'] == 'home')

        def stall_write(db, *_args):
            db.execute('SELECT pg_sleep(1)')

        with TemporaryDirectory() as directory:
            root = Path(directory)
            service = CurrentService(dict(DEFAULT, aggregate_provider='sportsgameodds', sports=['NBA'],
                                          families=['spread'], direct_novig_enabled=False),
                                     directory=root / 'state', ownership=LocalOwnership(root / 'owner'),
                                     database_mode=True)
            service.dispatch = True
            service.store = CurrentStore(service)
            service.sink = DatabaseIngressSink(service.store, service.config)
            requester = AsyncMock()
            worker = SportsGameOddsWorker(service, transport=SimpleNamespace(request=requester),
                                          ledger_path=root / 'ledger', study_path=root / 'study', now=lambda: current)
            self.enterContext(patch('app.collection.current_database.connect', side_effect=self.connect))
            self.enterContext(patch('app.collection.current_database.utc', side_effect=lambda: current.isoformat()))
            self.enterContext(patch('app.storage.current_rows.utc', side_effect=lambda: current.isoformat()))
            self.enterContext(patch('app.storage.odds_archive.enabled', return_value=False))

            initial = payload(0, '+110')
            await worker._publish(initial)
            first_timing = service.sink.metrics['recent_sgo_preparations'][-1]
            first, = read_saved()
            self.assertEqual(first['receipt_sha256'], initial.receipt_sha256)
            self.assertEqual(first['title'], 'Milwaukee Bucks at Orlando Magic')
            self.assertEqual(hard_rock_home(first)['price_american'], '+110')
            self.assertEqual({member['bookmaker_id'] for member in first['members']},
                             {'fanduel', 'draftkings', 'hardrockbet'})

            current = at + timedelta(minutes=1)
            await worker._publish(payload(1, '+110'))
            unchanged_timing = service.sink.metrics['recent_sgo_preparations'][-1]
            self.assertEqual(read_saved(), [first])

            current = at + timedelta(minutes=2)
            changed = payload(2, '+140')
            await worker._publish(changed)
            changed_timing = service.sink.metrics['recent_sgo_preparations'][-1]
            second, = read_saved()
            member = hard_rock_home(second)
            self.assertEqual(second['event_id'], first['event_id'])
            self.assertEqual(second['received_at'], current)
            self.assertEqual(second['receipt_sha256'], changed.receipt_sha256)
            self.assertEqual(member['price_american'], '+140')
            self.assertEqual(stamp(member['source_at_original']), current)
            self.assertEqual(member['price_receipt_sha256'], changed.receipt_sha256)
            carried = next(member for member in second['members']
                           if member['bookmaker_id'] == 'fanduel' and member['side'] == 'home')
            self.assertEqual(carried['price_receipt_sha256'], initial.receipt_sha256)

            # A newer transport receipt cannot revive an older rejected quote.
            current = at + timedelta(minutes=3)
            await worker._publish(payload(3, '+200', source_minute=0))
            # An older, newly seen line can be admitted as evidence without
            # replacing the newer main-line prices in Last seen.
            current = at + timedelta(minutes=3, seconds=30)
            await worker._publish(payload(3.5, '+200', source_minute=0, spread='2.5'))
            self.assertEqual(read_saved(), [second])
            current = at + timedelta(minutes=4)
            await worker._publish(payload(4, '+200', empty=True))
            self.assertEqual(read_saved(), [second])

            current = at + timedelta(minutes=5)
            with self.connect() as blocker, blocker.transaction(force_rollback=True):
                blocker.execute('LOCK TABLE public.paper_t10_trail IN ACCESS EXCLUSIVE MODE')
                with patch('app.collection.mens_d1_jobs._late_capture_due', side_effect=AssertionError):
                    await worker._publish(payload(5, '+150'))
                self.assertEqual(service.sink.metrics['sgo_last_seen']['state'], 'saved')
                latest, = read_saved()
                member = hard_rock_home(latest)
                self.assertEqual(member['price_american'], '+150')
                with self.connect() as db:
                    quote = db.execute("""SELECT facts->>'price_american' price FROM public.sgo_quote_revision
                        WHERE id=%s AND is_current""", (member['quote_id'],)).fetchone()
                    self.assertEqual(quote['price'], '+150')
                    self.assertTrue(db.execute("""SELECT 1 FROM public.receipt_audit_gap
                        WHERE boundary='paper_t10_sportsbook' AND reason='write_unavailable'""").fetchone())

            current = at + timedelta(minutes=6)
            with patch.object(sgo_last_seen, 'MAX_TOTAL_BYTES', 0):
                await worker._publish(payload(6, '+152'))
            self.assertEqual(service.sink.metrics['sgo_last_seen']['state'], 'capacity')
            self.assertEqual(read_saved(), [latest])

            # Optional storage pressure cannot undo the live quote or advance the saved clock.
            current = at + timedelta(minutes=7)
            with patch.object(sgo_last_seen, '_write', side_effect=stall_write):
                await worker._publish(payload(7, '+155'))
            self.assertEqual(service.sink.metrics['rejected_observations'], 0)
            self.assertEqual(service.sink.metrics['sgo_last_seen']['state'], 'projection_failed')
            with self.connect() as db:
                quote = db.execute("""SELECT facts->>'price_american' price FROM public.sgo_quote_revision
                    WHERE id=%s AND is_current""", (member['quote_id'],)).fetchone()
                self.assertEqual(quote['price'], '+155')

            current = at + timedelta(minutes=8)
            await worker._publish(payload(8, '+155', withdraw=True))
            with self.connect() as db:
                working = db.execute("""SELECT facts->'available' available FROM public.sgo_quote_revision
                    WHERE id=%s AND is_current""", (member['quote_id'],)).fetchone()
                self.assertIs(working['available'], False)
                db.execute('DELETE FROM public.sgo_event_evidence WHERE kind=%s', ('frame',))
            self.assertEqual(read_saved(), [latest])
            requester.assert_not_awaited()
            for name, sample in (('first', first_timing), ('unchanged', unchanged_timing), ('changed', changed_timing)):
                stage = 1000 * sample['timings'].get('sgo_last_seen_projection', 0)
                total = 1000 * sample['sql_execution_seconds']
                print(f'SGO fixture {name} receipt: {stage:.1f}ms Last seen SQL / {total:.1f}ms source transaction SQL')
