"""Real PostgreSQL audit-capacity rollback; no provider traffic or owner data."""

from tests import legacy_campaign_fixture
from datetime import timedelta
from unittest import skipUnless
from unittest.mock import patch

import psycopg

from app.research import experiment, paper_board, paper_campaigns, paper_price_audit
from app.research import paper_audit_storage
from app.storage.store import encoded
from psycopg.types.json import Jsonb
from tests.latest_board_fixture import SOCKET
from tests.test_paper_first_decision_wave_sql import WaveFixture, seed_dashboard_wave


@skipUnless(SOCKET, 'disposable PostgreSQL cluster required')
class PaperAuditCapacitySQL(WaveFixture):
    async def test_oversized_xavier_audit_rolls_back_candidate_sibling_and_next_wave_survive(self):
        now = experiment.utc()
        target = now - timedelta(seconds=1)
        with self.connect() as db:
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            seed_dashboard_wave(self, db, now, target,
                variant=('xavier-shaped', 'Xavier Musketeers', 'Marquette Golden Eagles'),
                quotes=[('main', '.30', '10000')], main_spread='main', selected_bid='.28', production=True)
            seed_dashboard_wave(self, db, now, target,
                variant=('healthy-sibling', 'Denver Nuggets', 'Chicago Bulls'),
                quotes=[('main', '.30', '10000')], main_spread='main', selected_bid='.28', production=True)
            week = legacy_campaign_fixture.activate_novig_week(db)

            freeze = paper_price_audit.freeze_decision
            failed = []

            def legacy_insert(connection, row, ticket_id, decided_at, decision):
                # Exercise the original native constraint even after the
                # durable evidence writer is installed.
                connection.execute('''INSERT INTO public.paper_price_audit_decision
                    (campaign_id,ticket_id,game_id,schedule_id,target_at,decided_at,payload)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)''',
                    (row['campaign_id'],ticket_id,row['game_id'],row['schedule_id'],row['target_at'],
                     decided_at,Jsonb(decision)))

            def oversized(connection, row, ticket, offer, **kwargs):
                if row['source_event_id'] == 'xavier-shaped' and row['config']['variant'] == 'win_25':
                    # The original incident's byte size is unavailable. This
                    # deterministic reconstruction crosses the same native
                    # JSONB check without changing the approved economics.
                    offer['book']['sequence'] = 17796
                    book = dict(offer['book'],
                                incident_fixture=dict(selection='Xavier', ask_american='+264',
                                    modeled_after_fee_ev='+3.37%', retained_detail='x'*20000))
                    offer = dict(offer, book=book)
                try:
                    if row['source_event_id'] == 'xavier-shaped' and row['config']['variant'] == 'win_25':
                        with patch.object(paper_audit_storage, 'store', side_effect=legacy_insert):
                            return freeze(connection, row, ticket, offer, **kwargs)
                    return freeze(connection, row, ticket, offer, **kwargs)
                except psycopg.errors.CheckViolation as error:
                    failed.append((error.sqlstate, error.diag.constraint_name, ticket['id'], offer['snapshot_id']))
                    raise

            with patch.object(paper_price_audit, 'freeze_decision', side_effect=oversized):
                self.assertEqual(paper_board.publish(db), 5)
            self.assertEqual(len(failed), 1)
            state, constraint, rejected_ticket, revision = failed[0]
            self.assertEqual((state, constraint), ('23514', 'paper_price_audit_decision_payload_check'))
            disposition, = db.execute('SELECT * FROM public.paper_audit_disposition').fetchall()
            self.assertEqual(disposition['offer_revision'], revision)
            self.assertEqual(disposition['reason'], 'decision_audit_capacity_exceeded')
            self.assertEqual(disposition['payload']['sequence'], 17796)
            self.assertEqual(disposition['payload']['source_event_id'], 'xavier-shaped')
            self.assertEqual(db.execute('SELECT count(*) n FROM public.paper_price_audit_decision WHERE ticket_id=%s',
                                       (rejected_ticket,)).fetchone()['n'], 0)
            self.assertEqual(db.execute('SELECT count(*) n FROM public.paper_first_decision WHERE campaign_id=%s AND game_id=%s',
                                       (disposition['campaign_id'],disposition['game_id'])).fetchone()['n'], 0)
            self.assertEqual(db.execute('SELECT count(*) n FROM public.novig_paper_work WHERE ticket_id=%s',
                                       (rejected_ticket,)).fetchone()['n'], 0)
            self.assertEqual(db.execute("SELECT count(*) n FROM public.paper_first_decision d JOIN public.ev_experiment_game g ON g.id=d.game_id WHERE g.source_event_id='healthy-sibling'").fetchone()['n'], 3)
            # Restore normal evidence and show this dispatcher can process the
            # next turn; a previously missed or closed window is never reopened.
            later = experiment.utc()
            seed_dashboard_wave(self, db, later, later-timedelta(seconds=1),
                variant=('following-wave', 'New York Knicks', 'Brooklyn Nets'),
                quotes=[('main', '.30', '10000')], main_spread='main', selected_bid='.28', production=True)
            self.assertGreaterEqual(paper_board.publish(db), 3)
            self.assertEqual(db.execute("SELECT count(*) n FROM public.paper_first_decision d JOIN public.ev_experiment_game g ON g.id=d.game_id WHERE g.source_event_id='following-wave'").fetchone()['n'], 3)
            self.assertEqual(len(week['variants']), 3)

    async def test_large_audit_replays_exactly_after_native_pruning_and_parts_are_immutable(self):
        now = experiment.utc()
        target = now-timedelta(seconds=1)
        expected = {}
        with self.connect() as db:
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            seed_dashboard_wave(self, db, now, target,
                quotes=[('main', '.30', '10000')], main_spread='main', selected_bid='.28', production=True)
            week = legacy_campaign_fixture.activate_novig_week(db)
            freeze = paper_price_audit.freeze_decision

            def large(connection, row, ticket, offer, **kwargs):
                # Ordered maker quantities survive byte-boundary and multibyte
                # splits; no native snapshot is needed for reconstruction.
                book = dict(offer['book'], native_orders=[dict(order_id=str(index),quantity=str(index+1))
                                                         for index in range(1500)])
                result = freeze(connection, row, ticket, dict(offer, book=book), **kwargs)
                expected[row['campaign_id'],ticket['id']] = result
                return result

            with patch.object(paper_price_audit, 'freeze_decision', side_effect=large):
                self.assertEqual(paper_board.publish(db), 3)
            audits = db.execute('SELECT * FROM public.paper_price_audit_decision').fetchall()
            win25 = next(audit for audit in audits if audit['payload']['variant']=='win_25')
            self.assertIn('audit_storage', win25['payload'])
            for audit in audits:
                self.assertLessEqual(db.execute('SELECT octet_length(%s::jsonb::text) n',
                                               (Jsonb(audit['payload']),)).fetchone()['n'], 16384)
                restored = paper_audit_storage.hydrate(db, audit)['payload']
                self.assertEqual(encoded(restored), encoded(expected[audit['campaign_id'],audit['ticket_id']]))
            for operation in ('''UPDATE public.paper_price_audit_evidence
                    SET body=set_byte(body,0,(get_byte(body,0)+1)%256)''',
                              'DELETE FROM public.paper_price_audit_evidence'):
                with self.assertRaisesRegex(psycopg.errors.RaiseException, 'research_record_is_immutable'), db.transaction():
                    db.execute(operation)
            db.execute('TRUNCATE public.native_trading_offer,public.native_trading_snapshot CASCADE')
            for (campaign,ticket), original in expected.items():
                self.assertEqual(paper_price_audit.read_audit(db,campaign,ticket)['decision_quote'], original)
            self.assertEqual(len(week['variants']), 3)

    async def test_unrelated_schema_and_permission_faults_propagate(self):
        # Run faults inside a real savepoint. Only the named audit capacity
        # violation may be converted into an occurrence disposition.
        with self.connect() as db:
            before = db.execute('SELECT count(*) n FROM public.paper_audit_disposition').fetchone()['n']
            for statement, error in (
                ('SELECT * FROM public.missing_dispatcher_fixture_table', psycopg.errors.UndefinedTable),
                ("DO $$ BEGIN RAISE insufficient_privilege USING MESSAGE='fixture permission denied'; END $$", psycopg.errors.InsufficientPrivilege),
                ("DO $$ BEGIN RAISE check_violation USING CONSTRAINT='unrelated_check'; END $$", psycopg.errors.CheckViolation),
            ):
                with self.subTest(fault=error.__name__):
                    with patch.object(paper_board, '_save_required', side_effect=lambda *args, **kwargs: db.execute(statement)):
                        with self.assertRaises(error):
                            paper_board._save(db, {}, 'trade', 'fixture', experiment.utc(), winning_offer={'snapshot_id':'fixture'})
            self.assertEqual(db.execute('SELECT count(*) n FROM public.paper_audit_disposition').fetchone()['n'], before)
