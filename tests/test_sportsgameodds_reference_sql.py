"""Disposable database tests; no provider requests or installed-state writes."""
import json
from pathlib import Path
import unittest
from copy import deepcopy
from decimal import Decimal
from unittest.mock import Mock, patch
from uuid import uuid4

from psycopg import sql
from psycopg.types.json import Jsonb

from app.collection.sportsgameodds_adapter import parse_page
from app.collection.sportsgameodds_current_rows import current_rows
from app.storage.current_rows import CurrentRowStore
from app.storage.sportsgameodds_reference import prepare_page, read_event, upsert_rows
from app.storage.store import Store, connect
from tests.latest_board_fixture import SOCKET
from tests.test_sportsgameodds_adapter import AT, response


# The fixture starts November 10 at 21:00 UTC. Its initial receipt is
# earlier than kickoff, so the 24-hour game-day window controls expiry.
BEFORE_GAME_DAY_EXPIRY = '2026-11-11T20:59:59Z'
AFTER_GAME_DAY_EXPIRY = '2026-11-11T21:00:01Z'


def test_batch_archives_only_replaced_returned_revisions():
    raw = response()
    raw['data'][0]['eventID'] = 'batch'
    books = raw['data'][0]['odds']['points-home-game-sp-home']['byBookmaker']
    for name in ('changed', 'expiry_only', 'unchanged', 'new'):
        books[name] = deepcopy(books['book'])
    del books['book']
    rows = prepare_page(parse_page(json.dumps(raw).encode(), AT))
    by_book = {row['bookmaker_id']: row for row in rows}
    previous = [dict(row, check_order=Decimal(row['received_order']), price_source_order=row['source_order']) for row in (
        dict(by_book['changed'], revision='old'), by_book['expiry_only'], by_book['unchanged'],
    )]
    accepted = [by_book[name] for name in ('changed', 'expiry_only', 'new')]
    lock, candidates, count, clear, write = [Mock() for _ in range(5)]
    prior_by_id = {row['id']: row for row in previous}
    candidates.fetchall.return_value = [dict(prior_by_id.get(row['id'], {'id': None}),
        incoming_id=row['id'], eligible=row in accepted) for row in rows]
    count.fetchone.return_value = {'n': len(previous)}
    db = Mock()
    db.execute.side_effect = [lock, candidates, count, clear, write]

    with patch('app.storage.sportsgameodds_reference.archive_revisions') as archive:
        assert upsert_rows(db, rows, dashboard_changes=[]) == len(accepted)
        archive.assert_called_once_with(db, 'reference', [next(
            candidate for candidate in candidates.fetchall.return_value if candidate['id'] == previous[0]['id'])],
            stored_quotes=True, page_usage=None)
    statement, params = db.execute.call_args.args
    assert 'jsonb_to_recordset' in statement and params[1].obj == [row for row in rows if row in accepted]


@unittest.skipUnless(SOCKET, 'Explicit disposable PostgreSQL lane required')
class SportsGameOddsReferenceSQL(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.storage.store import ROOT
        root = Path(ROOT).resolve()
        assert root.parent == Path('/tmp').resolve() and root.name.startswith('predict-pg-'), 'Disposable cluster only'
        assert (root / '.local' / 'pgsocket').resolve() == Path(SOCKET).resolve(), 'Disposable socket only'
        cls.name = 'prediction_arb_sgo_' + uuid4().hex[:10]
        with connect() as db:
            db.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(cls.name)))
        cls.db = connect(cls.name)
        Store(cls.db).migrate()

    @classmethod
    def tearDownClass(cls):
        cls.db.close()
        with connect() as db:
            db.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(cls.name)))

    def setUp(self):
        self.db.execute('DELETE FROM current_sgo_event_frame')
        self.db.execute('DELETE FROM current_sgo_reference')
        self.db.execute('DELETE FROM current_offer')
        self.db.execute('DELETE FROM current_contract')
        self.db.execute('DELETE FROM current_event')
        self.db.execute('DELETE FROM data_runtime')
        self.db.execute('''INSERT INTO data_runtime
            (runtime_id,owner_pid,started_at,heartbeat_at,state,config,source_status,dispatch,status,fingerprint,paused_sources,global_stopped)
            VALUES ('protected',1,now(),now(),'stopped',%s,%s,false,%s,'keep',%s,true)''',
            (Jsonb({}), Jsonb({}), Jsonb({}), Jsonb(['kalshi'])))

    def page(self, *, source='2026-11-10T19:59:00Z', received=AT, available=True, odds='-110', fair=None, event_id='event'):
        data = response()
        event = data['data'][0]
        event['eventID'] = event_id
        odd = event['odds']['points-home-game-sp-home']
        if fair is not None:
            odd['fairOdds'] = fair
        book = odd['byBookmaker'].pop('book')
        book.update(lastUpdatedAt=source, available=available, odds=odds)
        odd['byBookmaker']['novig'] = book
        odd['byBookmaker']['fanduel'] = deepcopy(book)
        return parse_page(json.dumps(data).encode(), received)

    def test_statement_queue_preserves_confirmation_silence_and_multi_game_changes(self):
        db = self.db
        rows = [row for event in ('q1', 'q2') for row in prepare_page(self.page(event_id=event))]

        def queued():
            return [row['native_event_id'] for row in db.execute(
                "SELECT native_event_id FROM current_pregame_work WHERE provider='sportsgameodds' "
                "AND native_event_id IN ('q1','q2') ORDER BY 1")]

        with db.transaction(force_rollback=True):
            upsert_rows(db, rows, dashboard_changes=[])
            self.assertEqual(queued(), ['q1', 'q2'])
            db.execute('DELETE FROM current_pregame_work')
            db.execute("UPDATE sgo_quote_revision SET checked_order=received_order+1 WHERE is_current")
            self.assertEqual(queued(), [])
            db.execute("UPDATE sgo_quote_revision SET is_current=false WHERE event_id='q1'")
            self.assertEqual(queued(), ['q1'])
            db.execute("UPDATE sgo_quote_revision SET facts=jsonb_set(facts,'{available}','false') "
                       "WHERE event_id='q2'")
            self.assertEqual(queued(), ['q1', 'q2'])
            db.execute('DELETE FROM current_pregame_work')
            db.execute("DELETE FROM sgo_quote_revision WHERE event_id IN ('q1','q2')")
            self.assertEqual(queued(), ['q1', 'q2'])

    def test_dashboard_strikes_preserve_both_signs_and_conflicting_novig_links(self):
        with self.db.transaction():
            upsert_rows(self.db, prepare_page(self.page()))
            all_rows = read_event(self.db, 'event', dashboard=True)
            self.assertEqual(len(all_rows), 2)
            # The native away +1.5 needs the negative home leg. Other
            # strikes still need Novig rows for cross-linked outcome checks.
            for family, line in [('spread', '1.50'), ('spread', '2.5'), ('total', '1.5'), ('moneyline', None)]:
                strikes = {family: {Decimal(line)} if line else set()}
                found = read_event(self.db, 'event', dashboard=True, strikes=strikes)
                self.assertEqual(found, [row for row in all_rows
                    if row['facts']['venue'] == 'novig' or (family, line) == ('spread', '1.50')])

    def test_dashboard_outcome_scope_keeps_conflicts_in_both_directions(self):
        with self.db.transaction():
            upsert_rows(self.db, prepare_page(self.page()))
            oid = str(uuid4())
            link = dict(host='novig.com', path=f'/events/{oid}/sportsgameodds')
            self.db.execute("""UPDATE sgo_quote_revision
                SET facts=jsonb_set(facts,'{bookmaker_market_link}',%s)
                WHERE bookmaker_id='novig'""", (Jsonb(link),))
            strike = dict(spread={Decimal('1.5')})
            other = dict(moneyline=set())
            def read(scope, *outcomes):
                return read_event(self.db, 'event', dashboard=True, strikes=scope, novig_outcomes=outcomes)
            full = read_event(self.db, 'event', dashboard=True)
            self.assertEqual(read(strike, str(uuid4())), full)
            self.assertEqual(read(other, str(uuid4())), [])
            self.assertEqual(read(other, str(uuid4()), oid), [r for r in full if r['facts']['venue']=='novig'])
            self.assertEqual(len(read(other, oid)), 1)

    def test_ancillary_fair_change_confirms_exact_dashboard_side_only(self):
        from dataclasses import replace

        def acquire(pull, **changes):
            return prepare_page(replace(self.page(**changes), pull_id=pull, attempt_id=pull+'-attempt'))

        def exact(*, dashboard=False):
            return read_event(self.db, 'event', bookmakers=('fanduel',), dashboard=dashboard)[0]

        first = acquire('original')
        confirmation = acquire('confirm', received='2026-11-10T20:16:00Z', fair='+102')
        racing = acquire('racing', source='2026-11-10T20:01:00Z', received='2026-11-10T20:15:00Z', odds='+145')
        changed = acquire('changed', source='2026-11-10T20:16:50Z', received='2026-11-10T20:17:00Z', odds='+125')
        closed = acquire('withdrawn', source='2026-11-10T20:16:50Z', received='2026-11-10T20:18:00Z', available=False)
        with self.db.transaction():
            self.assertEqual(upsert_rows(self.db, first), 2)
            original = exact()
            self.assertEqual(upsert_rows(self.db, confirmation), 2)
            checked = exact(dashboard=True)
            self.assertEqual(checked['facts']['checked_at'], '2026-11-10T20:16:00+00:00')
            self.assertEqual(checked['facts']['checked_receipt_sha256'], confirmation[0]['facts']['receipt_sha256'])
            self.assertEqual(checked['revision'], original['revision'])
            self.assertEqual(exact(), original)
            self.assertEqual(upsert_rows(self.db, confirmation), 0)
            self.assertEqual(upsert_rows(self.db, racing), 0)
            self.assertEqual(exact(dashboard=True), checked)

            self.assertEqual(upsert_rows(self.db, changed), 2)
            self.assertEqual(exact()['facts']['price_american'], '+125')
            self.assertEqual(upsert_rows(self.db, closed), 2)
            reopening = acquire('old-price-replayed-after-closure', source='2026-11-10T20:16:50Z',
                                received='2026-11-10T20:19:00Z', odds='+125', fair='+102')
            self.assertEqual(upsert_rows(self.db, reopening), 0)
            self.assertFalse(exact(dashboard=True)['facts']['available'])

    def test_atomic_capture_ordering_and_partial_traversal(self):
        page = self.page()
        reference_rows = prepare_page(page)
        product_rows, _ = current_rows(page, page.receipt_sha256)
        self.assertEqual(len(reference_rows), 2)
        self.assertEqual(len(product_rows), 1)
        with self.assertRaisesRegex(RuntimeError, 'rollback'):
            with self.db.transaction():
                upsert_rows(self.db, reference_rows)
                CurrentRowStore(self.db).upsert_records(product_rows, now=AT)
                raise RuntimeError('rollback')
        self.assertEqual(self.db.execute('SELECT count(*) AS n FROM current_sgo_reference').fetchone()['n'], 0)
        self.assertEqual(self.db.execute('SELECT count(*) AS n FROM current_offer').fetchone()['n'], 0)
        with self.db.transaction():
            self.assertEqual(upsert_rows(self.db, reference_rows), 2)
            CurrentRowStore(self.db).upsert_records(product_rows, now=AT)
        records = read_event(self.db, 'event')
        self.assertEqual({row['facts']['venue'] for row in records}, {'novig', 'fanduel'})
        self.assertTrue(all(row['facts']['opposing_odd_id'] == 'points-away-game-sp-away' for row in records))
        # A partial page lacking a book never withdraws the prior book.
        partial = [r for r in reference_rows if r['bookmaker_id'] == 'novig']
        with self.db.transaction():
            self.assertEqual(upsert_rows(self.db, partial), 0)
        self.assertEqual(len(read_event(self.db, 'event')), 2)
        older = prepare_page(self.page(source='2026-11-10T19:58:00Z', received='2026-11-10T20:01:00Z', odds='+150'))
        with self.db.transaction():
            self.assertEqual(upsert_rows(self.db, older), 0)
        self.assertEqual({r['facts']['price_american'] for r in read_event(self.db, 'event')}, {'-110'})
        conflict = prepare_page(self.page(received='2026-11-10T20:01:00Z', odds='+150'))
        with self.db.transaction():
            self.assertEqual(upsert_rows(self.db, conflict), 0)
        self.assertEqual({r['facts']['price_american'] for r in read_event(self.db, 'event')}, {'-110'})
        unavailable = prepare_page(self.page(received='2026-11-10T20:01:00Z', available=False))
        with self.db.transaction():
            self.assertEqual(upsert_rows(self.db, unavailable), 2)
        self.assertTrue(all(not r['facts']['available'] for r in read_event(self.db, 'event')))
        same_clock_reopen = prepare_page(self.page(received='2026-11-10T20:02:00Z'))
        with self.db.transaction():
            self.assertEqual(upsert_rows(self.db, same_clock_reopen), 0)
        self.assertTrue(all(not r['facts']['available'] for r in read_event(self.db, 'event')))
        with self.assertRaisesRegex(ValueError, 'capacity'):
            read_event(self.db, 'event', limit=1)
        protected = self.db.execute('SELECT runtime_id,paused_sources,global_stopped FROM data_runtime').fetchone()
        self.assertEqual(protected, {'runtime_id': 'protected', 'paused_sources': ['kalshi'], 'global_stopped': True})

    def test_dashboard_check_advances_without_changing_original_provider_witness(self):
        from app.comparison.native_evidence import sportsbook_side
        from app.storage.store import stamp

        initial = prepare_page(self.page())
        repeated = prepare_page(self.page(received='2026-11-10T20:16:00Z'))
        future = prepare_page(self.page(source='2026-11-10T20:18:00Z',
                                        received='2026-11-10T20:17:00Z', odds='+100'))
        renewal = prepare_page(self.page(source='2026-11-10T19:59:30Z',
                                          received='2026-11-10T20:17:00Z', odds='+100'))
        racing = prepare_page(self.page(source='2026-11-10T20:03:00Z',
                                        received='2026-11-10T20:12:00Z', available=False))

        def exact():
            return read_event(self.db, 'event', bookmakers=('fanduel',), dashboard=True)[0]

        with self.db.transaction():
            self.assertEqual(upsert_rows(self.db, initial), 2)
            first = exact()
            window = sportsbook_side(first['facts'], at='2026-11-10T20:15:00.600Z', kickoff=first['facts']['starts_at'])
            self.assertTrue(window['known'] and not window['expired'])
            partial = [row for row in repeated if row['bookmaker_id'] == 'fanduel']
            self.assertEqual(upsert_rows(self.db, partial), 1)
            self.assertEqual(upsert_rows(self.db, partial), 0)
            self.assertEqual(upsert_rows(self.db, racing), 1)
            checked = exact()
            self.assertEqual(checked['revision'], first['revision'])
            self.assertEqual(checked['facts']['state_revision'], first['facts']['state_revision'])
            self.assertEqual(checked['facts']['source_at_original'], '2026-11-10T19:59:00Z')
            self.assertEqual(stamp(checked['facts']['received_at']), stamp(AT))
            self.assertEqual(checked['facts']['checked_at'], '2026-11-10T20:16:00+00:00')
            self.assertEqual(checked['facts']['checked_receipt_sha256'], partial[0]['facts']['receipt_sha256'])
            self.assertEqual(upsert_rows(self.db, future), 0)
            self.assertEqual(upsert_rows(self.db, [row for row in renewal if row['bookmaker_id'] == 'fanduel']), 1)
            self.assertEqual(upsert_rows(self.db, partial), 0)
            changed = exact()
            self.assertNotEqual(changed['facts']['state_revision'], first['facts']['state_revision'])
        current = [row['facts'] for row in read_event(self.db, 'event', bookmakers=('fanduel',))]
        self.assertEqual({row['price_american'] for row in current}, {'+100'})
        self.assertEqual({row['source_at_original'] for row in current}, {'2026-11-10T19:59:30Z'})
        self.assertEqual({row['received_at'] for row in current}, {'2026-11-10T20:17:00Z'})

    def test_retention_capacity_and_unavailable_current_facts(self):
        from unittest.mock import patch
        from app.storage.sportsgameodds_reference import prune

        page = self.page(available=False)
        rows = prepare_page(page)
        with self.db.transaction():
            upsert_rows(self.db, rows)
            self.assertEqual(prune(self.db, at=BEFORE_GAME_DAY_EXPIRY), 0)
        self.assertEqual(len(read_event(self.db, 'event')), 2)
        # Capacity fails closed; it never discards a current row to make room.
        other = response()
        other['data'][0]['eventID'] = 'event-2'
        other_page = parse_page(json.dumps(other).encode(), AT)
        with patch('app.storage.sportsgameodds_reference.MAX_CURRENT_ROWS', 2):
            updated = self.page(source='2026-11-10T19:59:30Z',
                                received='2026-11-10T20:00:01Z', available=False, odds='+100')
            with self.db.transaction():
                self.assertEqual(upsert_rows(self.db, prepare_page(updated)), 2)
            self.assertEqual({r['facts']['price_american'] for r in read_event(self.db, 'event')}, {'+100'})
            with self.assertRaisesRegex(ValueError, 'storage capacity'):
                with self.db.transaction():
                    upsert_rows(self.db, prepare_page(other_page))
        self.assertEqual(len(read_event(self.db, 'event')), 2)
        with self.db.transaction():
            self.assertEqual(prune(self.db, at=AFTER_GAME_DAY_EXPIRY, limit=1), 1)
            self.assertEqual(prune(self.db, at=AFTER_GAME_DAY_EXPIRY), 1)
        protected = self.db.execute('SELECT runtime_id,paused_sources,global_stopped FROM data_runtime').fetchone()
        self.assertEqual(protected, {'runtime_id': 'protected', 'paused_sources': ['kalshi'], 'global_stopped': True})

    def test_recent_unchanged_observation_extends_retention_without_refreshing_source(self):
        page = self.page(available=False)
        with self.db.transaction():
            upsert_rows(self.db, prepare_page(page))
        later = self.page(available=False, received='2026-11-11T20:30:00Z')
        with self.db.transaction():
            self.assertEqual(upsert_rows(self.db, prepare_page(later)), 2)
        facts = [r['facts'] for r in read_event(self.db, 'event')]
        self.assertTrue(all(f['received_at'] == AT and f['source_at'] == '2026-11-10T19:59:00Z' for f in facts))
        from app.storage.sportsgameodds_reference import prune
        with self.db.transaction():
            self.assertEqual(prune(self.db, at=AFTER_GAME_DAY_EXPIRY), 0)
            self.assertEqual(prune(self.db, at='2026-11-12T02:29:59Z'), 0)
            self.assertEqual(prune(self.db, at='2026-11-12T02:30:01Z'), 2)

    def test_event_frame_binds_unchanged_and_changed_sides_without_refreshing_clock(self):
        from app.storage.sportsgameodds_reference import prepare_frames, read_event_frame, read_history, upsert_frames
        event_id = 'mixed-reference-batch'
        first = self.page(event_id=event_id)
        first_rows = prepare_page(first)
        first_frames = prepare_frames(first, first_rows)
        with self.assertRaisesRegex(RuntimeError, 'rollback'):
            with self.db.transaction():
                upsert_rows(self.db, first_rows)
                upsert_frames(self.db, first_frames)
                raise RuntimeError('rollback')
        self.assertIsNone(read_event_frame(self.db, event_id))
        with self.db.transaction():
            upsert_rows(self.db, first_rows)
            upsert_frames(self.db, first_frames)
        old = {r['facts']['venue']: r for r in read_event(self.db, event_id)}
        data = response()
        event = data['data'][0]
        event['eventID'] = event_id
        odd = event['odds']['points-home-game-sp-home']
        base = odd['byBookmaker'].pop('book')
        odd['byBookmaker']['novig'] = deepcopy(base)
        source_at = '2026-11-10T20:00:30.123456Z'
        odd['byBookmaker']['fanduel'] = dict(base, odds='+150', lastUpdatedAt=source_at)
        odd['byBookmaker']['pinnacle'] = deepcopy(base)
        second = parse_page(json.dumps(data).encode(), '2026-11-10T20:01:00Z')
        second_rows = prepare_page(second)
        second_frames = prepare_frames(second, second_rows)
        with self.assertRaisesRegex(RuntimeError, 'rollback'):
            with self.db.transaction():
                self.assertEqual(upsert_rows(self.db, second_rows), 3)
                self.assertEqual(upsert_frames(self.db, second_frames), 1)
                self.assertEqual(len(read_history(self.db, event_id)), 2)
                raise RuntimeError('rollback current facts, frame and archived witnesses')
        self.assertEqual({r['facts']['venue']: r for r in read_event(self.db, event_id)}, old)
        self.assertEqual(read_event_frame(self.db, event_id)['facts']['receipt_sha256'], first.receipt_sha256)
        self.assertEqual(read_history(self.db, event_id), [])
        with self.db.transaction():
            self.assertEqual(upsert_rows(self.db, second_rows), 3)
            self.assertEqual(upsert_frames(self.db, second_frames), 1)
        current = {r['facts']['venue']: r for r in read_event(self.db, event_id)}
        frame = read_event_frame(self.db, event_id)['facts']
        self.assertEqual(frame['receipt_sha256'], second.receipt_sha256)
        self.assertEqual(frame['received_at'], '2026-11-10T20:01:00Z')
        self.assertEqual({tuple(pair) for pair in frame['members']}, {(r['id'], r['revision']) for r in current.values()})
        self.assertEqual(current['novig']['facts']['received_at'], old['novig']['facts']['received_at'])
        self.assertEqual(current['novig']['facts']['source_at'], old['novig']['facts']['source_at'])
        self.assertEqual(current['fanduel']['facts']['source_at'], source_at)
        self.assertEqual(current['fanduel']['facts']['price_american'], '+150')
        self.assertEqual(current['pinnacle']['facts']['received_at'], frame['received_at'])
        archived = {r['kind']: r['facts'] for r in read_history(self.db, event_id)}
        self.assertEqual(archived, {'frame': first_frames[0]['facts'], 'reference': old['fanduel']['facts']})
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            prepare_frames(second, second_rows[:1])

    def test_frame_retention_and_capacity_preserve_controls(self):
        from unittest.mock import patch
        from app.storage.sportsgameodds_reference import prepare_frames, prune_frames, read_event_frame, upsert_frames
        page = self.page(available=False)
        frames = prepare_frames(page, prepare_page(page))
        with patch('app.storage.sportsgameodds_reference.MAX_FRAME_TOTAL_BYTES', 1):
            with self.assertRaisesRegex(ValueError, 'storage capacity'):
                with self.db.transaction():
                    upsert_frames(self.db, frames)
        with self.db.transaction():
            upsert_frames(self.db, frames)
            self.assertEqual(prune_frames(self.db, at=BEFORE_GAME_DAY_EXPIRY), 0)
        self.assertIsNotNone(read_event_frame(self.db, 'event'))
        other = response()
        other['data'][0]['eventID'] = 'event-2'
        other_page = parse_page(json.dumps(other).encode(), AT)
        with patch('app.storage.sportsgameodds_reference.MAX_FRAMES', 1):
            with self.assertRaisesRegex(ValueError, 'storage capacity'):
                with self.db.transaction():
                    upsert_frames(self.db, prepare_frames(other_page, prepare_page(other_page)))
        with self.db.transaction():
            self.assertEqual(prune_frames(self.db, at=AFTER_GAME_DAY_EXPIRY), 1)
        self.assertIsNone(read_event_frame(self.db, 'event'))
        protected = self.db.execute('SELECT runtime_id,paused_sources,global_stopped FROM data_runtime').fetchone()
        self.assertEqual(protected, {'runtime_id': 'protected', 'paused_sources': ['kalshi'], 'global_stopped': True})
