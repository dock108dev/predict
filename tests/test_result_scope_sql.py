"""Disposable proof of ticket-only paid outcomes and mixed-receipt admission."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from app.collection import experiment_acquisition as acquisition, original_receipts, sgo_game_results
from app.collection.sportsgameodds_adapter import parse_page
from app.collection.sportsgameodds_transport import PageResponse
from app.research import execution_framework, experiment, paper_live_results, result_scope
from app.storage import database_roles
from app.storage.payload_codec import payload_row
from app.storage.sportsgameodds_reference import prepare_page_and_frames, upsert_frames, upsert_rows
from app.storage.store import encoded, stamp
from tests.latest_board_fixture import SOCKET
from tests.pregame_fixture import PregameFixture
from tests.result_scope_fixture import durable_trade
from tests import test_experiment_acquisition_sql as acquisition_fixture

source_data = acquisition_fixture.source_data


@skipUnless(SOCKET, 'Disposable PostgreSQL required')
class TicketResultScopeSQL(PregameFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        temporary = TemporaryDirectory(prefix='predict-ticket-results-')
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        from app.collection.background_work import BackgroundWork

        memory = patch('app.collection.background_work.BACKGROUND', BackgroundWork(sampler=lambda: 64*1024*1024))
        memory.start()
        self.addCleanup(memory.stop)
        with self.connect() as db:
            db.execute('TRUNCATE public.ev_experiment_record CASCADE')
            db.execute('TRUNCATE public.ev_experiment_accounting')
            db.execute('INSERT INTO public.ev_experiment_accounting(singleton) VALUES(true)')
            db.execute('TRUNCATE public.market_pull CASCADE')

    def declare(self, db, parsed):
        events = [acquisition.event_metadata(event, parsed.receipt_sha256) for event in parsed.events]
        for event in events:
            experiment.discover(db, [event], at=stamp(event['starts_at'])-timedelta(minutes=20))
        return {row['source_event_id']:row['id'] for row in db.execute('SELECT id,source_event_id FROM ev_experiment_game')}

    async def test_mixed_receipt_duplicate_tickets_paid_result_and_later_correction(self):
        now = datetime.now(timezone.utc)
        data = source_data(now-timedelta(hours=4), final=True)
        mixed = deepcopy(data)
        unbet = deepcopy(mixed['data'][0])
        unbet['eventID'] = 'unbet-same-participants-and-start'
        mixed['data'].append(unbet)
        raw = encoded(mixed)
        parsed = parse_page(raw, now.isoformat())
        bet_id = parsed.events[0]['event_id']
        with self.connect() as db:
            games = self.declare(db, parsed)
            first = durable_trade(db, games[bet_id], campaign='first-ticket-campaign')
            second = durable_trade(db, games[bet_id], campaign='duplicate-ticket-campaign')
            # A skipped separate signed Paper send does not erase the modeled bet.
            decision = db.execute('SELECT * FROM paper_first_decision WHERE campaign_id=%s', (first['campaign_id'],)).fetchone()
            db.execute('''INSERT INTO paper_price_audit_decision(campaign_id,ticket_id,game_id,schedule_id,
                target_at,decided_at,payload) VALUES(%s,%s,%s,%s,%s,%s,'{}')''',
                (first['campaign_id'], first['ticket']['id'], first['game_id'], first['schedule_id'],
                 decision['target_at'], decision['decided_at']))
            db.execute('INSERT INTO novig_paper_activation(campaign_id,activated_at) VALUES(%s,%s)',
                       (first['campaign_id'], decision['target_at']))
            db.execute('''INSERT INTO novig_paper_work(campaign_id,ticket_id,game_id,match_key,source_evidence,skip_reason)
                VALUES(%s,%s,%s,'fixture-skipped-paper','{}','paper_quote_expired')''',
                (first['campaign_id'], first['ticket']['id'], first['game_id']))
            frozen = db.execute('SELECT campaign_id,payload FROM paper_first_decision ORDER BY campaign_id').fetchall()
            jobs = db.execute("SELECT game_id FROM ev_experiment_task WHERE checkpoint='outcome'").fetchall()
            self.assertEqual(jobs, [dict(game_id=games[bet_id])])
            rows, frames = prepare_page_and_frames(parsed)
            upsert_rows(db, rows)
            upsert_frames(db, frames)
            normalized = {row['event_id']: row['facts'] for row in db.execute('SELECT event_id,facts FROM current_sgo_event_frame')}
            self.assertEqual(normalized[unbet['eventID']]['event_context']['scores'], {})
            self.assertTrue(normalized[bet_id]['event_context']['scores'])
        # The whole mixed original remains available, including the unbet game.
        scope = acquisition.request_scope(dict(checkpoint='outcome', event=dict(source_event_id=bet_id)))
        scope.pop('eventIDs')
        scope.update(leagueID='NBA', limit=100)
        receipt = original_receipts.capture(scope, PageResponse(200, raw, now.isoformat(), None),
                                            root=self.directory/'mixed-original')
        self.assertEqual(original_receipts.read_by_digest(receipt['receipt_sha256'], root=self.directory/'mixed-original'), raw)
        service, worker, requests = acquisition_fixture.ExperimentAcquisitionSQL.worker(self, data)
        runner = acquisition.ExperimentAcquisition(service, connector=self.connect)
        with patch.object(acquisition, 'connect', self.connect):
            await runner.tick()
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]['eventIDs'], bet_id)
        self.assertEqual(worker.ledger.status(worker.window_id)['charged'], 1)
        with self.connect() as db:
            self.assertEqual(paper_live_results.publish(db), 2)
            before = db.execute('SELECT * FROM paper_first_decision_grade WHERE campaign_id=%s', (first['campaign_id'],)).fetchone()
            self.assertEqual(before['payload']['tickets'][first['ticket']['id']]['state'], 'win')
            [previous, _] = sgo_game_results.observations(parsed, known_at=now.isoformat())
            dispute_at = datetime.now(timezone.utc)
            dispute = dict(previous, final=False, reason='sporting_result_score_conflict',
                           received_at=dispute_at.isoformat(), knowledge_at=dispute_at.isoformat())
            self.assertEqual(experiment.observe_outcomes(db, [dispute], at=dispute_at)['matched'], 1)
            self.assertEqual(paper_live_results.publish(db), 2)
            conflict = db.execute('SELECT payload FROM paper_first_decision_grade WHERE campaign_id=%s', (first['campaign_id'],)).fetchone()['payload']['tickets'][first['ticket']['id']]
            self.assertEqual(conflict['state'], 'conflicting')
            self.assertNotIn('pnl_usd', conflict)
            self.assertNotIn('expected_usd', conflict)
            corrected = deepcopy(mixed)
            corrected['data'][0]['teams']['home']['score'] = '80'
            correction = parse_page(encoded(corrected), datetime.now(timezone.utc).isoformat())
            observation = sgo_game_results.observations(correction, known_at=datetime.now(timezone.utc).isoformat())
            result = experiment.observe_outcomes(db, observation, at=datetime.now(timezone.utc))
            self.assertEqual((result['matched'], result['unmatched']), (1, 1))
            self.assertEqual(paper_live_results.publish(db), 2)
            after = db.execute('SELECT * FROM paper_first_decision_grade WHERE campaign_id=%s', (first['campaign_id'],)).fetchone()
            self.assertNotEqual(before['outcome_id'], after['outcome_id'])
            self.assertEqual(after['payload']['tickets'][first['ticket']['id']]['state'], 'loss')
            self.assertEqual(frozen, db.execute('SELECT campaign_id,payload FROM paper_first_decision ORDER BY campaign_id').fetchall())
            self.assertIsNone(db.execute('SELECT outcome_id FROM ev_experiment_game WHERE id=%s', (games[unbet['eventID']],)).fetchone()['outcome_id'])
            self.assertEqual(db.execute("SELECT count(*) n FROM ev_experiment_record WHERE kind='outcome' AND game_id=%s", (games[unbet['eventID']],)).fetchone()['n'], 0)
            self.assertEqual(db.execute('SELECT count(*) n FROM paper_first_decision_grade WHERE campaign_id=ANY(%s)', ([first['campaign_id'],second['campaign_id']],)).fetchone()['n'], 2)

    async def test_reschedule_missing_coverage_cancellation_and_exact_original_result(self):
        now = datetime.now(timezone.utc)
        data = source_data(now-timedelta(hours=30), final=True)
        parsed = parse_page(encoded(data), now.isoformat())
        with self.connect() as db:
            games = self.declare(db, parsed)
            game_id = next(iter(games.values()))
            ticket = durable_trade(db, game_id)
            original = db.execute('SELECT payload FROM paper_first_decision').fetchone()['payload']
            old = db.execute('SELECT event FROM ev_experiment_game WHERE id=%s', (game_id,)).fetchone()['event']
            moved = dict(old, starts_at=(stamp(old['starts_at'])+timedelta(days=1)).isoformat())
            experiment.discover(db, [moved], at=now)
            self.assertEqual([task for task in experiment.due(db, at=now) if task['checkpoint'] == 'outcome'], [])
            queue = db.execute("SELECT state,last_reason FROM ev_experiment_task WHERE checkpoint='outcome'").fetchone()
            self.assertEqual(queue, dict(state='excluded', last_reason=result_scope.CHANGED))
            self.assertEqual(result_scope.describe(db, ticket)['reason'], result_scope.CHANGED)
            self.assertIsNone(result_scope.describe(db, ticket)['evidence_url'])
            # Frozen day comes from the ticket even after provider metadata moves.
            day = stamp(old['starts_at']).astimezone(result_scope.ZoneInfo('America/New_York')).date()
            self.assertEqual(len(result_scope.events(db, day=day)), 1)
            self.assertEqual(result_scope.events(db, day=day+timedelta(days=1)), [])
            [source] = sgo_game_results.observations(parsed, known_at=now.isoformat())
            replacement = dict(source, starts_at=moved['starts_at'])
            self.assertEqual(experiment.observe_outcomes(db, [replacement], at=now)['unmatched'], 1)
            self.assertEqual(experiment.observe_outcomes(db, [source], at=now)['matched'], 1)
            self.assertEqual(paper_live_results.publish(db), 1)
            self.assertEqual(db.execute('SELECT payload FROM paper_first_decision_grade').fetchone()['payload']['tickets'][ticket['ticket']['id']]['state'], 'win')
            old_outcome = result_scope.describe(db, ticket)['result_id']
            newer_ticket = durable_trade(db, game_id, campaign='replacement-occurrence-fixture')
            replacement_at = now+timedelta(seconds=3)
            replacement = dict(source, starts_at=moved['starts_at'],
                               received_at=replacement_at.isoformat(), knowledge_at=replacement_at.isoformat())
            self.assertEqual(experiment.observe_outcomes(db, [replacement], at=replacement_at)['matched'], 1)
            self.assertEqual(paper_live_results.publish(db), 2)
            old_grade = db.execute('SELECT outcome_id,payload FROM paper_first_decision_grade WHERE campaign_id=%s', (ticket['campaign_id'],)).fetchone()
            self.assertEqual(old_grade['outcome_id'], old_outcome)
            self.assertEqual(old_grade['payload']['tickets'][ticket['ticket']['id']]['state'], 'win')
            self.assertEqual(result_scope.describe(db, ticket)['result_id'], old_outcome)
            self.assertNotEqual(result_scope.describe(db, newer_ticket)['result_id'], old_outcome)
            self.assertEqual(paper_live_results.publish(db), 0)
            # The delayed original-occurrence correction can be older than the
            # replacement's receipt while still superseding the original result.
            later = now+timedelta(seconds=1)
            cancelled = dict(source, final=False, reason='sporting_result_cancelled',
                             received_at=later.isoformat(), knowledge_at=later.isoformat())
            self.assertEqual(experiment.observe_outcomes(db, [cancelled], at=replacement_at)['matched'], 1)
            self.assertEqual(paper_live_results.publish(db), 2)
            self.assertEqual(result_scope.describe(db, ticket)['reason'], 'sporting_result_cancelled')
            self.assertEqual(db.execute('SELECT payload FROM paper_first_decision WHERE campaign_id=%s', (ticket['campaign_id'],)).fetchone()['payload'], original)

    async def test_old_unbet_jobs_excluded_and_old_final_bet_recovers_only_remaining_slots(self):
        now = datetime.now(timezone.utc)
        parsed = parse_page(encoded(source_data(now-timedelta(hours=4), final=True)), now.isoformat())
        with self.connect() as db:
            games = self.declare(db, parsed)
            game_id = next(iter(games.values()))
            game = db.execute('SELECT * FROM ev_experiment_game WHERE id=%s', (game_id,)).fetchone()
            db.execute("""INSERT INTO ev_experiment_task(game_id,checkpoint,schedule_id,target_at,deadline_at)
                VALUES(%s,'outcome',%s,%s,%s)""", (game_id, game['schedule_id'], now, now+timedelta(minutes=15)))
            result_scope.reconcile(db, at=now)
            self.assertEqual(db.execute("SELECT last_reason FROM ev_experiment_task WHERE checkpoint='outcome'").fetchone()['last_reason'], result_scope.EXCLUDED)
            durable_trade(db, game_id)
            db.execute("UPDATE ev_experiment_task SET state='final',attempts=1,slot_index=0 WHERE checkpoint='outcome'")
            result_scope.reconcile(db, at=now)
            task = db.execute("SELECT state,attempts,slot_index FROM ev_experiment_task WHERE checkpoint='outcome'").fetchone()
            self.assertEqual(task, dict(state='pending', attempts=1, slot_index=1))

    async def test_reschedule_revokes_claim_and_restoring_original_does_not_reuse_slot(self):
        now = datetime.now(timezone.utc)
        start = now-timedelta(hours=3, minutes=1)
        parsed = parse_page(encoded(source_data(start, final=True)), now.isoformat())
        with self.connect() as db:
            [game_id] = self.declare(db, parsed).values()
            durable_trade(db, game_id)
            [claimed] = experiment.due(db, at=now)
            self.assertEqual(claimed['checkpoint'], 'outcome')
            self.assertTrue(experiment.task_authorized(db, claimed['token'], at=now))

            old = claimed['event']
            moved = dict(old, starts_at=(start+timedelta(days=1)).isoformat())
            experiment.discover(db, [moved], at=now)
            self.assertFalse(experiment.task_authorized(db, claimed['token'], at=now))
            task = db.execute("""SELECT state,last_reason,attempts,slot_index,token,schedule_id
                FROM ev_experiment_task WHERE checkpoint='outcome'""").fetchone()
            self.assertEqual(task, dict(state='excluded', last_reason=result_scope.CHANGED, attempts=1,
                                        slot_index=1, token=None, schedule_id=claimed['schedule_id']))

            experiment.discover(db, [old], at=now)
            self.assertEqual([t for t in experiment.due(db, at=now, limit=8) if t['checkpoint'] == 'outcome'], [])
            [next_claim] = [t for t in experiment.due(db, at=start+timedelta(hours=4), limit=8)
                            if t['checkpoint'] == 'outcome']
            self.assertEqual((next_claim['attempt'], next_claim['outcome_slot_index']), (2, 1))

    async def test_signed_execution_ticket_is_a_target_without_a_modeled_trade(self):
        now = datetime.now(timezone.utc)
        parsed = parse_page(encoded(source_data(now-timedelta(hours=4), final=True)), now.isoformat())
        with self.connect() as db:
            games = self.declare(db, parsed)
            game_id = next(iter(games.values()))
            game = db.execute('SELECT * FROM ev_experiment_game WHERE id=%s', (game_id,)).fetchone()
            start = stamp(game['event']['starts_at'])
            target = start-timedelta(minutes=10)
            campaign = 'signed-execution-only-fixture'
            db.execute("INSERT INTO paper_campaign(id,payload,payload_bytes) VALUES(%s,'{}',2)", (campaign,))
            db.execute('''INSERT INTO paper_first_decision(campaign_id,game_id,schedule_id,target_at,
                deadline_at,board_read_at,decided_at,state,reason,payload)
                VALUES(%s,%s,%s,%s,%s,%s,%s,'pass','post_only_intent_recorded','{"tickets":[]}')''',
                (campaign, game_id, game['schedule_id'], target, start, target, target+timedelta(seconds=1)))
            db.execute('''INSERT INTO paper_price_audit_decision(campaign_id,ticket_id,game_id,schedule_id,
                target_at,decided_at,payload) VALUES(%s,'signed-ticket',%s,%s,%s,%s,'{}')''',
                (campaign, game_id, game['schedule_id'], target, target+timedelta(seconds=1)))
            self.assertEqual(result_scope.events(db), [])
            db.execute("INSERT INTO execution_configuration(id,campaign_id,version,strategy,risk) VALUES('signed-config',%s,1,'{}','{}')", (campaign,))
            db.execute("INSERT INTO execution_control(configuration_id,environment) VALUES('signed-config','novig_paper')")
            intent = uuid4()
            db.execute('''INSERT INTO execution_order_intent(id,configuration_id,environment,market_id,
                outcome_id,connection_id,limit_price,native_quantity,expires_at,estimated_fee,maximum_cash,
                evidence_reference,created_at) VALUES(%s,'signed-config','novig_paper',%s,%s,%s,.5,100,%s,0,1,%s,%s)''',
                (intent, uuid4(), uuid4(), uuid4(), start, Jsonb(dict(reference='signed-ticket')), target))
            self.assertFalse(result_scope.schedule(db, game_id))
            self.assertEqual(result_scope.events(db), [])
            database_roles.enable(db)
            def actor(role):
                return psycopg.connect(host=db.info.host, port=db.info.port, user=role, dbname=db.info.dbname,
                                       autocommit=True, row_factory=payload_row, connect_timeout=5)
            with actor(database_roles.WEB) as web:
                self.assertFalse(web.execute("SELECT has_table_privilege('public.ev_experiment_task','INSERT') allowed").fetchone()['allowed'])
                with web.transaction():
                    web.execute('UPDATE execution_order_intent SET dispatched_at=%s WHERE id=%s', (target, intent))
                    execution_framework._record(web, intent, 'dispatch_started', 'dispatch_started', dict(at=target.isoformat()))
                    self.assertFalse(result_scope.schedule_execution(web, intent))
                self.assertEqual(web.execute("SELECT count(*) n FROM ev_experiment_task WHERE checkpoint='outcome'").fetchone()['n'], 0)
            with actor(database_roles.COLLECTOR) as collector:
                result_scope.reconcile(collector, at=now)
            self.assertEqual(len(result_scope.events(db)), 1)
            self.assertEqual(db.execute("SELECT count(*) n FROM ev_experiment_task WHERE checkpoint='outcome'").fetchone()['n'], 1)
            db.execute("""INSERT INTO execution_order_event(intent_id,event_key,kind,evidence)
                VALUES(%s,'venue_submission_response','rejected','{"unsent":true}')""", (intent,))
            self.assertEqual(result_scope.events(db), [])
            result_scope.reconcile(db, at=now)
            self.assertEqual(db.execute("SELECT state FROM ev_experiment_task WHERE checkpoint='outcome'").fetchone()['state'], 'excluded')

    async def test_grading_head_change_during_publication_cannot_commit_stale_grade(self):
        now = datetime.now(timezone.utc)
        parsed = parse_page(encoded(source_data(now-timedelta(hours=4), final=True)), now.isoformat())
        with self.connect() as db:
            games = self.declare(db, parsed)
            ticket = durable_trade(db, next(iter(games.values())))
            [source] = sgo_game_results.observations(parsed, known_at=now.isoformat())
            experiment.observe_outcomes(db, [source], at=now)
            original = result_scope.retained_outcome
            def head_changed(conn, event, head):
                selected = original(conn, event, head)
                later = datetime.now(timezone.utc)
                corrected = dict(source, home_score='80', received_at=later.isoformat(), knowledge_at=later.isoformat())
                self.assertEqual(experiment.observe_outcomes(conn, [corrected], at=later)['matched'], 1)
                return selected
            with patch.object(result_scope, 'retained_outcome', side_effect=head_changed):
                self.assertEqual(paper_live_results.publish(db), 0)
            self.assertIsNone(db.execute('SELECT * FROM paper_first_decision_grade').fetchone())
            self.assertEqual(paper_live_results.publish(db), 1)
            grade = db.execute('SELECT payload FROM paper_first_decision_grade').fetchone()['payload']
            self.assertEqual(grade['tickets'][ticket['ticket']['id']]['state'], 'loss')
