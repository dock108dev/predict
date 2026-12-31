"""A verified-only fill authorizes one guarded job and consumes exact retained scores."""
from datetime import datetime, timedelta, timezone
from unittest import skipUnless
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.storage import paper_control
from app.collection import experiment_acquisition, sgo_game_results
from app.collection.sportsgameodds_adapter import parse_page
from app.research import availability_report, experiment, result_scope, verified_grades
from app.storage import database_roles
from app.storage.store import encoded
from tests.availability_fixture import legacy_control
from tests.latest_board_fixture import LatestBoardFixture, SOCKET
from tests.test_experiment_acquisition_sql import source_data
from tests.test_verified_grades import execution


@skipUnless(SOCKET, 'Disposable PostgreSQL required')
class VerifiedSettlement(LatestBoardFixture):
    async def test_grade_without_legacy_ticket_stop_dispute_and_correction(self):
        now = datetime.now(timezone.utc)
        page = parse_page(encoded(source_data(now-timedelta(hours=3, minutes=1), final=True)), now.isoformat())
        event = experiment_acquisition.event_metadata(page.events[0], page.receipt_sha256)
        link = dict(status='matched', sgo_event_id=event['source_event_id'], sgo_start=event['starts_at'],
                    roles={role: event[role] for role in ('home','away')})
        frozen = execution()
        frozen['liquidity'].update(best_price='.25', size_status='full_size', modeled_win_profit_usd='25')
        original = dict(game_link=link, row=dict(league=event['league'], game='Away at Home',
                        canonical_game_id='same-game', kickoff=event['starts_at'], liquidity=frozen['liquidity'],
                        period='full_game', family='spread', side='home', line='-19/2'))
        with self.connect() as db:
            db.execute('TRUNCATE availability_run,ev_experiment_record,ev_experiment_accounting CASCADE')
            db.execute('INSERT INTO ev_experiment_accounting(singleton) VALUES(true)')
            run = legacy_control(db, 'start_paper', None)['run_id']
            for status in ('unfilled', 'invalid', 'filled', 'filled'):
                identity = db.execute("""INSERT INTO availability_observation
                    (run_id,selection_id,episode,venue,revision,original,change_reason,deadline,disposition,persisted_at)
                    VALUES (%s,'first',%s,'kalshi','snapshot',%s,'initial',%s,'confirmed',%s) RETURNING id""",
                    (run, uuid4(), Jsonb(original), now, now)).fetchone()['id']
                db.execute("""INSERT INTO verified_paper_attempt
                    (observation_id,run_id,pick,status,claimed_at,finished_at,execution)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                    (identity, run, str(identity), 'filled' if status == 'invalid' else status,
                     now, now, Jsonb({} if status == 'invalid' else frozen)))
                if status == 'unfilled':
                    self.assertEqual(verified_grades.grade_batch(db), 0)
                    self.assertFalse(db.execute('SELECT id FROM ev_experiment_game').fetchall())
            database_roles.enable(db)
            db.execute('SET ROLE predict_collector')
            # A malformed first row cannot starve later fills, even with a one-row batch.
            self.assertEqual(verified_grades.grade_batch(db, limit=1), 1)
            bad = db.execute("""SELECT * FROM verified_paper_attempt WHERE grade IS NOT NULL""").fetchone()
            self.assertEqual(bad['grade']['state'], 'unresolved')
            self.assertIsNone(bad['game_id'])
            self.assertEqual(verified_grades.grade_batch(db), 2)
            self.assertEqual(verified_grades.grade_batch(db), 0)

            def portfolio():
                with db.transaction():
                    db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                    db.execute('SET LOCAL ROLE predict_web')
                    return availability_report.read(db, run_id=run)['paper']['portfolio']

            active = portfolio()['active']
            self.assertEqual((active['pending'], active['unresolved'], active['missing_terms']), (2, 1, 1))
            self.assertEqual(len(db.execute("SELECT * FROM ev_experiment_task WHERE checkpoint='outcome'").fetchall()), 1)
            game = db.execute('SELECT * FROM ev_experiment_game').fetchone()
            self.assertIsNone(result_scope.reason(db, game))
            [job] = experiment.due(db, at=now)
            self.assertTrue(experiment.task_authorized(db, job['token'], at=now))
            self.assertFalse(result_scope.events(db))  # No unrelated Men's D1 scope expansion.
            db.execute('RESET ROLE')
            paper_control.command(db, 'stop', run)
            db.execute('SET ROLE predict_collector')
            self.assertFalse(experiment.task_authorized(db, job['token'], at=now))
            self.assertEqual(result_scope.reason(db, game), result_scope.EXCLUDED)
            result_scope.reconcile(db, at=now)
            task = db.execute("SELECT state FROM ev_experiment_task WHERE checkpoint='outcome'").fetchone()
            self.assertEqual(task['state'], 'excluded')
            from app.research.availability_report import detail
            grade = detail(db, identity)['paper']['grade']
            self.assertEqual(grade['state'], 'unresolved')
            self.assertEqual(grade['reason'], result_scope.EXCLUDED)
            # Earlier nonfinal evidence cannot leave a closed task pending.
            db.execute("UPDATE verified_paper_attempt SET grade=%s WHERE observation_id=%s",
                       (Jsonb(dict(state='pending', reason='sporting_result_not_final')), identity))
            self.assertEqual(detail(db, identity)['paper']['grade'], grade)
            with db.transaction(force_rollback=True):
                db.execute("UPDATE verified_paper_attempt SET grade=NULL, game_id=NULL, schedule_id=NULL WHERE observation_id=%s",
                           (identity,))
                self.assertEqual(detail(db, identity)['paper']['grade']['reason'], 'stopped_before_score_collection')
            source, = sgo_game_results.observations(page, known_at=now.isoformat())
            self.assertFalse(result_scope.admits(db, dict(source, starts_at=now.isoformat())))
            for state, changes in (('win', {}), ('unresolved', dict(final=False, reason='sporting_result_score_conflict')),
                                   ('loss', dict(home_score='97'))):
                at = datetime.now(timezone.utc)
                current = dict(source, received_at=at.isoformat(), knowledge_at=at.isoformat(), **changes)
                self.assertEqual(experiment.observe_outcomes(db, [current], at=at)['matched'], 1)
                # No stale win remains in the comparison after a new result arrives.
                updating = portfolio()
                self.assertEqual(updating['performance']['count'], 0)
                self.assertEqual(updating['active']['pending'], 2)
                self.assertEqual(verified_grades.grade_batch(db), 2)
                self.assertEqual(verified_grades.grade_batch(db), 0)
                records = db.execute("SELECT grade,execution FROM verified_paper_attempt WHERE game_id IS NOT NULL").fetchall()
                self.assertEqual([r['grade']['state'] for r in records], [state, state])
                self.assertTrue(all(r['execution'] == frozen for r in records))
                self.assertEqual('pnl_usd' in records[0]['grade'], state != 'unresolved')

                view = portfolio()
                perf = view['performance']
                self.assertEqual(perf['count'], 0 if state == 'unresolved' else 2)
                if state == 'unresolved':
                    self.assertEqual(view['active']['unresolved'], 3)
                    self.assertIsNone(perf['pnl_usd'])
                else:
                    self.assertEqual(float(perf['expected_usd']), 1)
                    self.assertEqual(float(perf['pnl_usd']), 50 if state == 'win' else -20)
                    self.assertEqual(len(perf['series']), 2)
            current = detail(db, identity)['paper']
            self.assertEqual(current['grade']['state'], 'loss')
            self.assertEqual(current['previous_final']['home_score'], source['home_score'])
            self.assertNotEqual(current['previous_final']['outcome_id'], current['grade']['outcome_id'])
            # The right result head cannot validate a grade from unrelated evidence.
            db.execute("""UPDATE verified_paper_attempt SET grade=grade || '{"outcome_id":"other"}'::jsonb
                WHERE observation_id=%s""", (identity,))
            self.assertEqual(portfolio()['performance']['count'], 1)
            self.assertEqual(detail(db, identity)['paper']['grade']['state'], 'unresolved')
