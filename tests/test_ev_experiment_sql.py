"""Disposable SQL: checkpoint freezing, scheduling, shared budget and exports."""
from copy import deepcopy
from datetime import timedelta
from unittest import skipUnless
from unittest.mock import patch

import psycopg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from app.research import experiment as owner, records
from app.storage.store import encoded, hashed
from tests.latest_board_fixture import SOCKET, LatestBoardFixture
from tests.test_ev_movement import offer
from tests.result_scope_fixture import durable_trade


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class ExperimentSQL(LatestBoardFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        with self.connect() as db:
            db.execute("TRUNCATE public.ev_experiment_record CASCADE")
            db.execute("INSERT INTO public.ev_experiment_accounting(singleton) VALUES(true)")
            db.execute("TRUNCATE public.research_record CASCADE")
            db.execute("CREATE TABLE IF NOT EXISTS public.experiment_fixture_clock(at timestamptz NOT NULL)")
            db.execute("DELETE FROM public.experiment_fixture_clock")
            self.now=db.execute("SELECT clock_timestamp() now").fetchone()["now"]
            db.execute("INSERT INTO public.experiment_fixture_clock VALUES(%s)",(self.now,))
            db.execute("CREATE OR REPLACE FUNCTION public.experiment_fixture_now() RETURNS timestamptz LANGUAGE SQL AS 'SELECT at FROM public.experiment_fixture_clock'")
            # This disposable database supplies a controllable persistence clock;
            # production keeps clock_timestamp() from the unchanged migration.
            db.execute("ALTER TABLE public.ev_experiment_record ALTER COLUMN recorded_at SET DEFAULT public.experiment_fixture_now()")
        source_clock=patch.object(owner,"utc",side_effect=lambda:self.now)
        database_clock=patch.object(owner,"_dbclock",side_effect=lambda db:db.execute("SELECT public.experiment_fixture_now() now").fetchone()["now"])
        source_clock.start();database_clock.start()
        self.addCleanup(source_clock.stop);self.addCleanup(database_clock.stop)

    def advance(self, at):
        self.now=at
        with self.connect() as db:
            db.execute("UPDATE public.experiment_fixture_clock SET at=%s",(at,))

    def event(self, *, starts=None, key="source-game"):
        now = owner.utc()
        return dict(provider="sportsgameodds",source_event_id=key,event_id=hashed([key,"canonical"]),
            title="Away at Home",league="NBA",home="home",away="away",
            starts_at=owner.clock(starts or now+timedelta(hours=1)),status={},
            source_received_at=owner.clock(now-timedelta(minutes=5)))

    def snapshot(self, event, *, positive=True):
        now = owner.utc()
        row = offer("220" if positive else "180")
        row["record"]["event"]["scheduled_start"] = event["starts_at"]
        row["record"]["quote"]["source"]["native_event_id"] = event["source_event_id"]
        return dict(event=dict(home=event["home"],away=event["away"],competition=event["league"],
                    scheduled_start=event["starts_at"]),source_event=dict(event_id=event["source_event_id"]),
            offers=[row],references=[],coverage=dict(incomplete=True,scope="authored_SQL_fixture"),
            times=dict(received_at=owner.clock(now),known_at=owner.clock(now)),
            request_scope=dict(includeAltLines=True,bookmakerID="kalshi,fanduel,draftkings"))

    def setup_game(self, db, *, positive=True):
        event = self.event()
        self.assertEqual(owner.discover(db,[event])["discovered"],1)
        tasks = {task["checkpoint"]:task for task in owner.due(db,limit=2)}
        self.assertEqual(list(tasks),["early"])
        for label in ("early","late"):
            if label=="late":
                self.advance(owner.stamp(event["starts_at"])-timedelta(seconds=600))
                tasks["late"]=owner.due(db)[0]
            value = self.snapshot(event,positive=positive)
            task = tasks[label]
            saved = owner.capture(db,task["game_id"],label,value,token=task["token"],
                requested_at=task["requested_at"],received_at=value["times"]["received_at"],known_at=value["times"]["known_at"])
            self.assertEqual(saved["state"],"captured")
        return tasks["early"]["game_id"],event

    async def test_activation_freezes_transition_preserving_old_research(self):
        with self.connect() as db:
            now=owner.utc()
            old=records.declare(db,name="old-primary",cases=[dict(case_key="old",event_id="old-event",starts_at=owner.clock(now+timedelta(hours=3)),family="moneyline",period="full_game",line=None)],at=now)
            before=db.execute("SELECT * FROM research_record WHERE id=%s",(old["id"],)).fetchone()
            first=owner.activate(db); second=owner.activate(db)
            self.assertEqual(first["id"],second["id"])
            self.assertEqual(first["late"]["window_end_offset_seconds"],60)
            self.assertEqual(first["scheduling_transition"]["from_default_horizon_seconds"],3600)
            self.assertEqual(before,db.execute("SELECT * FROM research_record WHERE id=%s",(old["id"],)).fetchone())

    async def test_reference_scope_transition_preserves_old_policy_and_declared_checkpoint_requests(self):
        from app.collection.experiment_acquisition import LEGACY_BOOKS, request_scope
        from app.comparison.reference_scope import REQUEST_BOOKS
        old_books = ('kalshi', 'polymarket', *LEGACY_BOOKS[1:])
        with self.connect() as db:
            with patch.object(owner, 'REQUEST_BOOKS', old_books), \
                    patch.object(owner, 'REFERENCE_SCOPE_VERSION', 'legacy-nine-book-request-scope'):
                old_game, _ = self.setup_game(db)
                old_policy = owner.activate(db)
                pending_event = self.event(key='old-pending')
                owner.discover(db, [pending_event])
            original = {row['id']:row['payload'] for row in db.execute('SELECT id,payload FROM ev_experiment_record')}
            old_revision = owner._revision(db, db.execute('SELECT * FROM ev_experiment_game WHERE id=%s', (old_game,)).fetchone())
            current = owner.activate(db)
            self.assertNotEqual(current['id'], old_policy['id'])
            self.assertEqual(current['activated_at'], old_policy['activated_at'])
            self.assertEqual(current['scheduling_transition'], old_policy['scheduling_transition'])
            self.assertEqual(current['requested_scope']['bookmakers'], list(REQUEST_BOOKS))
            self.assertEqual(owner.activate(db)['id'], current['id'])
            for identity,payload in original.items():
                self.assertEqual(payload, db.execute('SELECT payload FROM ev_experiment_record WHERE id=%s', (identity,)).fetchone()['payload'])
            historical = owner.detail(db, old_game, revision=old_revision)
            self.assertEqual(historical['policy']['requested_scope']['bookmakers'], list(old_books))
            exported = owner.export_game(db, old_game, revision=old_revision)
            self.assertEqual(owner.reproduce_export(exported)['provider_requests'], 0)
            owner.discover(db, [self.event(key='new-pending')])
            tasks = owner.due(db, limit=2)
            requests = {task['event']['source_event_id']:request_scope(task)['bookmakerID'].split(',') for task in tasks}
            self.assertEqual(requests['old-pending'], list(LEGACY_BOOKS))
            self.assertEqual(requests['new-pending'], list(REQUEST_BOOKS))

    async def test_allocated_experiment_metadata_restores_ordinary_lease_at_historical_cap(
        self,
    ):
        from app.research.experiment_evidence import (
            ACCOUNTING_METADATA_BYTES,
            GAME_METADATA_BYTES,
        )
        from app.storage import acquisition_snapshot

        with self.connect() as db:
            event = self.event()
            owner.discover(db, [event])
            early = owner.due(db)[0]
            owner.capture(
                db,
                early["game_id"],
                "early",
                self.snapshot(event),
                token=early["token"],
            )
            held = db.execute(
                "SELECT late_reserved_bytes FROM ev_experiment_game WHERE id=%s",
                (early["game_id"],),
            ).fetchone()["late_reserved_bytes"]
            self.assertGreater(held, 0)
            db.execute(
                """INSERT INTO ev_experiment_game
                (id,policy_id,provider,source_event_id,event,discovered_at,first_observed_at,schedule_id,state)
                SELECT 'history-'||n,g.policy_id,g.provider,'history-'||n,g.event,g.discovered_at,
                    g.first_observed_at,g.schedule_id,'cancelled'
                FROM ev_experiment_game g CROSS JOIN generate_series(1,350) n WHERE g.id=%s""",
                (early["game_id"],),
            )
            frozen = db.execute(
                "SELECT id,payload FROM ev_experiment_record ORDER BY id"
            ).fetchall()
            usage = records.retention_usage(db)
            future_metadata = GAME_METADATA_BYTES + ACCOUNTING_METADATA_BYTES
            self.assertEqual(
                usage["experiment_metadata_reserved_bytes"], future_metadata
            )
            self.assertEqual(usage["experiment_reserved_bytes"], held + future_metadata)
            old_metadata = 351 * GAME_METADATA_BYTES + ACCOUNTING_METADATA_BYTES
            old_full = (
                usage["total"]
                + usage["reserved"]
                + old_metadata
                - usage["experiment_metadata_bytes"]
                - usage["experiment_metadata_reserved_bytes"]
            )
            with patch.object(records, "TOTAL_BYTE_CAP", old_full):
                pull = acquisition_snapshot.begin(
                    db, dict(leagueID="NBA", limit=2), at=owner.utc()
                )
                admitted = records.retention_usage(db)
                self.assertLessEqual(admitted["total"] + admitted["reserved"], old_full)
                self.assertEqual(
                    admitted["market_page_reserved_bytes"],
                    acquisition_snapshot.ORDINARY_PAGE_BYTES,
                )
                self.assertEqual(
                    admitted["experiment_reserved_bytes"], held + future_metadata
                )
                acquisition_snapshot.finish(db, pull, "cancelled")
            self.assertEqual(
                frozen,
                db.execute(
                    "SELECT id,payload FROM ev_experiment_record ORDER BY id"
                ).fetchall(),
            )

    async def test_terminal_reschedule_reacquires_metadata_allowance_before_mutation(
        self,
    ):
        from app.research.experiment_evidence import (
            ACCOUNTING_METADATA_BYTES,
            GAME_METADATA_BYTES,
        )

        with self.connect() as db:
            game_id, event = self.setup_game(db)
            db.execute(
                "UPDATE ev_experiment_task SET state='exhausted' WHERE game_id=%s AND checkpoint='outcome'",
                (game_id,),
            )
            before = db.execute(
                "SELECT schedule_id,early_id,late_id FROM ev_experiment_game WHERE id=%s",
                (game_id,),
            ).fetchone()
            usage = records.retention_usage(db)
            self.assertEqual(
                usage["experiment_metadata_reserved_bytes"], ACCOUNTING_METADATA_BYTES
            )
            later = dict(event, starts_at=owner.clock(owner.utc() + timedelta(hours=2)))
            with patch.object(
                records,
                "TOTAL_BYTE_CAP",
                usage["total"] + usage["reserved"] + GAME_METADATA_BYTES - 1,
            ):
                self.assertEqual(owner.discover(db, [later])["refused"], 1)
            self.assertEqual(
                before,
                db.execute(
                    "SELECT schedule_id,early_id,late_id FROM ev_experiment_game WHERE id=%s",
                    (game_id,),
                ).fetchone(),
            )
            self.assertEqual(owner.discover(db, [later])["rescheduled"], 1)
            self.assertEqual(
                records.retention_usage(db)["experiment_metadata_reserved_bytes"],
                GAME_METADATA_BYTES + ACCOUNTING_METADATA_BYTES,
            )
            changed = db.execute(
                "SELECT schedule_id,early_id,late_id FROM ev_experiment_game WHERE id=%s",
                (game_id,),
            ).fetchone()
            self.assertNotEqual(changed["schedule_id"], before["schedule_id"])
            self.assertEqual(changed["early_id"], before["early_id"])
            self.assertEqual(changed["late_id"], before["late_id"])

    async def test_fee_mode_transition_appends_policy_without_rewriting_old_evidence(
        self,
    ):
        from app.comparison.fee_mode import state
        with self.connect() as db:
            with patch.object(owner, 'read_fee_mode', return_value=state(True, 1)):
                old_game, _ = self.setup_game(db)
                previous = owner.activate(db)
            original = {row['id']:row['payload'] for row in db.execute('SELECT id,payload FROM ev_experiment_record')}
            old_revision = owner._revision(db, db.execute('SELECT * FROM ev_experiment_game WHERE id=%s', (old_game,)).fetchone())
            with patch.object(owner, 'read_fee_mode', return_value=state(False, 2)):
                current = owner.activate(db)
                self.assertEqual(owner.activate(db)['id'], current['id'])
            self.assertNotEqual(current['id'], previous['id'])
            self.assertFalse(current['fee_mode']['enabled'])
            self.assertEqual(current['activated_at'], previous['activated_at'])
            for identity,payload in original.items():
                self.assertEqual(payload, db.execute('SELECT payload FROM ev_experiment_record WHERE id=%s', (identity,)).fetchone()['payload'])
            detail = owner.detail(db, old_game, revision=old_revision)
            self.assertTrue(detail['policy']['fee_mode']['enabled'])
            bundle = owner.export_game(db, old_game, revision=old_revision)
            with patch.object(owner, 'read_fee_mode', side_effect=AssertionError('offline settings read')):
                self.assertEqual(owner.reproduce_export(bundle)['provider_requests'], 0)

    async def test_both_checkpoints_share_dependencies_and_export_reproduces_offline(self):
        with self.connect() as db:
            game_id,event=self.setup_game(db)
            catalog=owner.catalog(db)
            self.assertEqual(len(catalog["cases"]),1)
            revision=catalog["games"][0]["revision"]
            detail=owner.detail(db,game_id,revision=revision)
            self.assertEqual(detail["cases"][0]["transition"],"positive_to_positive")
            with patch.object(owner,"_closure",side_effect=AssertionError("status_must_not_decode_snapshots")):
                completed=owner.status(db)
            self.assertEqual(completed["complete_checkpoint_games"],1)
            self.assertEqual(completed["storage"]["mean_complete_game_payload_bytes"],detail["game"]["unique_payload_bytes"])
            self.assertEqual(detail["early"]["discovery_kind"],"policy_activation_existing_game")
            self.assertEqual(detail["early"]["snapshot"]["event"]["scheduled_start"],event["starts_at"])
            early_ids=set(owner._closure(db,[detail["early"]["id"]]))
            late_ids=set(owner._closure(db,[detail["late"]["id"]]))
            self.assertTrue(early_ids & late_ids)
            before=list(db.execute("SELECT id,payload FROM ev_experiment_record ORDER BY id"))
            bundle=owner.export_game(db,game_id,revision=revision)
            self.assertEqual(before,list(db.execute("SELECT id,payload FROM ev_experiment_record ORDER BY id")))
            self.assertEqual(db.execute("SELECT late_reserved_bytes FROM ev_experiment_game WHERE id=%s",(game_id,)).fetchone()["late_reserved_bytes"],0)
            with self.assertRaises(psycopg.Error),db.transaction():
                db.execute("DELETE FROM ev_experiment_record WHERE id=%s",(detail["early"]["id"],))
        proof=owner.reproduce_export(deepcopy(bundle))
        self.assertEqual(proof["counts"]["retained_cases"],1)
        self.assertEqual(proof["provider_requests"],0)
        changed=deepcopy(bundle);changed["records"][0]["payload"]["kind"]="changed"
        with self.assertRaisesRegex(ValueError,"export_integrity"):
            owner.reproduce_export(changed)

    async def test_negative_context_does_not_create_case_or_default_attention(self):
        with self.connect() as db:
            game_id,_=self.setup_game(db,positive=False)
            self.assertEqual(owner.catalog(db)["games"],[])
            context=owner.catalog(db,include_context=True)
            self.assertEqual(context["total_games"],1)
            self.assertEqual(context["cases"],[])
            self.assertEqual(len(owner.detail(db,game_id)["context"]),1)

    async def test_early_baseline_does_not_move_and_stale_export_is_explicit(self):
        with self.connect() as db:
            event=self.event();owner.discover(db,[event]);tasks=owner.due(db,limit=2)
            early=next(task for task in tasks if task["checkpoint"]=="early")
            first=owner.capture(db,early["game_id"],"early",self.snapshot(event),token=early["token"])
            revision=owner.catalog(db)["games"][0]["revision"]
            with self.assertRaisesRegex(ValueError,"not_claimed_or_superseded"):
                owner.capture(db,early["game_id"],"early",self.snapshot(event,positive=False),token=early["token"])
            self.advance(owner.stamp(event["starts_at"])-timedelta(seconds=600))
            late=owner.due(db)[0]
            owner.capture(db,late["game_id"],"late",self.snapshot(event,positive=False),token=late["token"])
            self.assertEqual(owner.detail(db,early["game_id"])["early"]["id"],first["id"])
            with self.assertRaisesRegex(ValueError,"revision_changed"):
                owner.export_game(db,early["game_id"],revision=revision)

    async def test_retention_failure_counts_refusal_without_refetch_or_partial_evidence(self):
        with self.connect() as db:
            event=self.event();owner.discover(db,[event]);tasks=owner.due(db,limit=2)
            early=next(task for task in tasks if task["checkpoint"]=="early")
            before=list(db.execute("SELECT id FROM ev_experiment_record ORDER BY id"))
            usage=records.retention_usage(db)
            with patch.object(records,"TOTAL_BYTE_CAP",usage["total"]+usage["reserved"]):
                result=owner.capture(db,early["game_id"],"early",self.snapshot(event),token=early["token"])
            self.assertEqual(result["state"],"refused")
            self.assertEqual(before,list(db.execute("SELECT id FROM ev_experiment_record ORDER BY id")))
            task=db.execute("SELECT * FROM ev_experiment_task WHERE game_id=%s AND checkpoint='early'",(early["game_id"],)).fetchone()
            self.assertEqual(task["refusals"],1)
            self.assertIsNone(db.execute("SELECT early_id FROM ev_experiment_game WHERE id=%s",(early["game_id"],)).fetchone()["early_id"])
            self.assertFalse(any(row["checkpoint"]=="early" for row in owner.due(db)))

    async def test_new_games_use_active_slots_without_rewriting_checkpoint_history(self):
        from app.research.readiness import report

        with self.connect() as db, patch.object(owner, 'MAX_ACTIVE_GAMES', 2):
            first_id, first = self.setup_game(db)
            durable_trade(db, first_id)
            kickoff = owner.stamp(first['starts_at'])
            other = self.event(key='still-active', starts=kickoff + timedelta(hours=12))
            self.assertEqual(owner.discover(db, [other])['discovered'], 1)
            other_id = owner._game_identity(other)
            durable_trade(db, other_id)
            saved = owner.export_game(db, first_id)

            # The initial result window is over. A later bounded window still
            # needs a slot even before the task worker advances the row.
            self.advance(kickoff + timedelta(hours=3, minutes=16))
            next_game = self.event(key='waiting-for-slot')
            self.assertEqual(owner.discover(db, [next_game])['refused'], 1)
            blocked = owner.status(db)
            self.assertEqual((blocked['games'], blocked['active_games']), (2, 2))
            self.assertEqual(blocked['last_refusal'], 'experiment_game_capacity')
            self.assertIn('experiment_game_capacity', {issue['code'] for issue in report(db, blocked)['blockers']})

            final_deadline = kickoff + timedelta(seconds=owner.OUTCOME_OFFSETS[-1] + owner.OUTCOME_WINDOW_SECONDS)
            self.advance(final_deadline)
            self.assertEqual(owner.status(db)['active_games'], 2)
            self.advance(final_deadline + timedelta(microseconds=1))
            self.assertEqual(owner.status(db)['active_games'], 1)
            next_game = self.event(key='waiting-for-slot')

            # Freeing a game slot does not bypass the separate byte guard.
            usage = records.retention_usage(db)
            with patch.object(records, 'TOTAL_BYTE_CAP', usage['total'] + usage['reserved']):
                self.assertEqual(owner.discover(db, [next_game])['refused'], 1)
                self.assertEqual(owner.status(db)['last_refusal'], 'research_retention_capacity')
            self.assertEqual(owner.discover(db, [next_game])['discovered'], 1)
            jobs = db.execute("SELECT game_id FROM ev_experiment_task WHERE checkpoint='outcome'").fetchall()
            self.assertEqual({job['game_id'] for job in jobs}, {first_id, other_id})

            status = owner.status(db)
            self.assertEqual((status['games'], status['active_games'], status['complete_checkpoint_games']), (3, 2, 1))
            self.assertEqual(status['discovery_refusals'], 2)
            after = owner.export_game(db, first_id, revision=saved['revision'])
            self.assertEqual(after['records'], saved['records'])
            self.assertEqual(after['tasks'], saved['tasks'])
            self.assertEqual(owner.reproduce_export(after), owner.reproduce_export(saved))

    async def test_late_first_discovery_keeps_one_positive_incomplete_early(self):
        with self.connect() as db:
            event=self.event(starts=self.now+timedelta(minutes=5))
            owner.discover(db,[event])
            tasks=owner.due(db,limit=2)
            self.assertEqual([task["checkpoint"] for task in tasks],["early"])
            task=tasks[0]
            owner.capture(db,task["game_id"],"early",self.snapshot(event),token=task["token"])
            detail=owner.detail(db,task["game_id"])
            self.assertEqual(detail["cases"][0]["transition"],"timing_incomplete")
            self.assertTrue(detail["cases"][0]["retain_case"])
            self.assertTrue(detail["cases"][0]["incomplete"])
            self.assertEqual(detail["late"]["reason"],"late_discovery_no_pre_target_baseline")
            self.assertEqual(detail["game"]["late_reserved_bytes"],0)
            self.assertEqual(owner.due(db),[])

    async def test_delayed_early_response_after_target_does_not_buy_second_checkpoint(self):
        with self.connect() as db:
            event=self.event(starts=self.now+timedelta(seconds=601))
            owner.discover(db,[event]);task=owner.due(db)[0]
            self.advance(self.now+timedelta(seconds=2))
            self.assertEqual(owner.due(db,limit=8),[])
            owner.capture(db,task["game_id"],"early",self.snapshot(event),token=task["token"])
            detail=owner.detail(db,task["game_id"])
            self.assertEqual(detail["late"]["reason"],"early_baseline_after_target")
            self.assertEqual(detail["cases"][0]["transition"],"timing_incomplete")
            self.assertTrue(detail["cases"][0]["retain_case"])
            self.assertEqual(owner.due(db),[])

    async def test_predeclared_early_backlog_is_not_bypassed_by_late_priority(self):
        with self.connect() as db:
            event=self.event();owner.discover(db,[event])
            self.advance(owner.stamp(event["starts_at"])-timedelta(seconds=590))
            tasks=owner.due(db,limit=8)
            self.assertEqual([task["checkpoint"] for task in tasks],["early"])
            task=tasks[0]
            owner.capture(db,task["game_id"],"early",self.snapshot(event),token=task["token"])
            detail=owner.detail(db,task["game_id"])
            self.assertEqual(detail["late"]["status"],"missed")
            self.assertEqual(detail["late"]["reason"],"early_baseline_after_target")
            self.assertEqual(owner.due(db),[])

    async def test_terminal_missing_early_still_allows_positive_incomplete_late(self):
        with self.connect() as db:
            event=self.event();owner.discover(db,[event]);early=owner.due(db)[0]
            owner.fail_checkpoint(db,early["game_id"],"early","source_guard_refused",token=early["token"])
            self.advance(owner.stamp(event["starts_at"])-timedelta(seconds=600))
            late=owner.due(db)[0]
            self.assertEqual(late["checkpoint"],"late")
            owner.capture(db,late["game_id"],"late",self.snapshot(event),token=late["token"])
            row=owner.detail(db,late["game_id"])["cases"][0]
            self.assertIsNone(row["early"])
            self.assertTrue(row["retain_case"])
            self.assertTrue(row["incomplete"])

    async def test_late_first_bootstrap_correction_aliases_original_page_without_backdating(self):
        with self.connect() as db:
            event=self.event();owner.discover(db,[event])
            game=db.execute("SELECT * FROM ev_experiment_game").fetchone()
            target=owner.stamp(event["starts_at"])-timedelta(seconds=600)
            history=[]
            # Recreate the deployed old ordering as immutable v1 records. This
            # bypass is only authored fixture evidence, never scheduler behavior.
            for label,at in (("late",target+timedelta(seconds=51)),("early",target+timedelta(seconds=72))):
                self.advance(at)
                task=db.execute("SELECT * FROM ev_experiment_task WHERE game_id=%s AND checkpoint=%s",(game["id"],label)).fetchone()
                value=dict(status="captured",checkpoint=label,schedule_id=game["schedule_id"],
                    target_at=owner.clock(task["target_at"]),deadline_at=owner.clock(task["deadline_at"]),
                    requested_at=owner.clock(target),received_at=owner.clock(at),known_at=owner.clock(at),
                    observed_at=owner.clock(game["first_observed_at"]),snapshot=self.snapshot(event))
                with db.transaction():
                    owner._lock(db)
                    with patch.object(owner,"pack_checkpoint",owner.pack):
                        identity,size=owner._write(db,"checkpoint",value,game_id=game["id"],checkpoint=label,
                            summary=dict(received_at=value["received_at"],known_at=value["known_at"],
                                         target_at=value["target_at"],deadline_at=value["deadline_at"]))
                    db.execute("UPDATE ev_experiment_game SET "+label+"_id=%s,unique_payload_bytes=unique_payload_bytes+%s WHERE id=%s",(identity,size,game["id"]))
                    db.execute("UPDATE ev_experiment_task SET state='captured',result_id=%s WHERE game_id=%s AND checkpoint=%s",(identity,game["id"],label))
                history.append(identity)
            first_id,advanced_id=history
            self.assertEqual(owner.status(db)["complete_checkpoint_games"],0)
            before=list(db.execute("SELECT * FROM ev_experiment_record WHERE kind='checkpoint' ORDER BY id"))
            self.advance(owner.stamp(event["starts_at"])+timedelta(minutes=1))
            corrected=owner.correct_first_observation(db,game["id"],reason="old_late_priority_bypassed_pending_early",
                evidence_reference="authored fixture original receipt/knowledge/persistence clocks")
            self.assertEqual(corrected["state"],"corrected")
            self.assertEqual(corrected["first_observation_id"],first_id)
            self.assertEqual(before,list(db.execute("SELECT * FROM ev_experiment_record WHERE kind='checkpoint' ORDER BY id")))
            detail=owner.detail(db,game["id"])
            self.assertEqual(detail["early"]["id"],first_id)
            self.assertEqual(detail["early"]["original_checkpoint"],"late")
            self.assertEqual(detail["early"]["received_at"],owner.clock(target+timedelta(seconds=51)))
            self.assertGreater(owner.stamp(detail["early"]["corrected_at"]),owner.stamp(event["starts_at"]))
            self.assertEqual(detail["late"]["status"],"not_comparable_baseline_correction")
            self.assertEqual(detail["later_observation_context"]["id"],advanced_id)
            self.assertTrue(detail["cases"][0]["incomplete"])
            completed=owner.status(db)
            self.assertEqual(completed["complete_checkpoint_games"],0)
            self.assertIsNone(completed["storage"]["mean_complete_game_payload_bytes"])
            self.assertIsNone(completed["storage"]["estimated_remaining_games"])
            bundle=owner.export_game(db,game["id"])
            proof=owner.reproduce_export(bundle)
            self.assertEqual(proof["checkpoint_history_reproduced"],2)
            self.assertEqual(set(proof["checkpoints"]),{"early"})
            self.assertEqual(owner.correct_first_observation(db,game["id"],reason="idempotent retry",evidence_reference="same original facts")["state"],"unchanged")

    async def test_status_excludes_missed_and_rescheduled_pairs_with_both_records_present(self):
        with self.connect() as db:
            game_id,event=self.setup_game(db)
            self.assertEqual(owner.status(db)["complete_checkpoint_games"],1)
            db.execute("UPDATE ev_experiment_task SET state='missed' WHERE game_id=%s AND checkpoint='late'",(game_id,))
            self.assertEqual(owner.status(db)["complete_checkpoint_games"],0)
            self.assertIsNone(owner.status(db)["storage"]["mean_complete_game_payload_bytes"])
            db.execute("UPDATE ev_experiment_task SET state='captured' WHERE game_id=%s AND checkpoint='late'",(game_id,))
            self.assertEqual(owner.status(db)["complete_checkpoint_games"],1)
            event["starts_at"]=owner.clock(owner.stamp(event["starts_at"])+timedelta(hours=1))
            owner.discover(db,[event])
            state=owner.status(db)
            game=db.execute("SELECT early_id,late_id FROM ev_experiment_game WHERE id=%s",(game_id,)).fetchone()
            self.assertTrue(game["early_id"] and game["late_id"])
            self.assertEqual(state["complete_checkpoint_games"],0)
            self.assertIsNone(state["storage"]["mean_complete_game_payload_bytes"])

    async def test_reschedules_cannot_reopen_exhausted_game_outcome_budget(self):
        with self.connect() as db:
            now=self.now;event=self.event(starts=now-timedelta(hours=4))
            owner.discover(db,[event],at=now-timedelta(hours=8))
            game_id=db.execute("SELECT id FROM ev_experiment_game").fetchone()["id"]
            durable_trade(db, game_id)
            db.execute("UPDATE ev_experiment_task SET attempts=5 WHERE game_id=%s AND checkpoint='outcome'",(game_id,))
            self.assertEqual(owner.due(db),[])
            state=db.execute("SELECT state,last_reason FROM ev_experiment_task WHERE game_id=%s AND checkpoint='outcome'",(game_id,)).fetchone()
            self.assertEqual(state["state"],"exhausted")
            self.assertEqual(state["last_reason"],"outcome_request_budget_exhausted")

    async def test_actual_persistence_after_deadline_rolls_back_and_records_miss(self):
        with self.connect() as db:
            event=self.event();owner.discover(db,[event])
            early=owner.due(db)[0]
            owner.capture(db,early["game_id"],"early",self.snapshot(event),token=early["token"])
            self.advance(owner.stamp(event["starts_at"])-timedelta(seconds=600))
            late=next(task for task in owner.due(db,limit=2) if task["checkpoint"]=="late")
            now=owner.utc();value=self.snapshot(event)
            with patch.object(owner,"_dbclock",side_effect=[now+timedelta(seconds=1),now+timedelta(seconds=1),now+timedelta(minutes=2)]):
                result=owner.capture(db,late["game_id"],"late",value,token=late["token"])
            self.assertEqual(result["state"],"missed")
            self.assertIn("persistence_after_deadline",result["reason"])
            self.assertIsNone(db.execute("SELECT late_id FROM ev_experiment_game WHERE id=%s",(late["game_id"],)).fetchone()["late_id"])

    async def test_reserved_late_space_survives_zero_unreserved_headroom(self):
        with self.connect() as db:
            event=self.event();owner.discover(db,[event]);early=owner.due(db)[0]
            owner.capture(db,early["game_id"],"early",self.snapshot(event),token=early["token"])
            game=db.execute("SELECT * FROM ev_experiment_game WHERE id=%s",(early["game_id"],)).fetchone()
            self.assertGreaterEqual(game["late_reserved_bytes"],owner.MIN_CHECKPOINT_RUNWAY)
            usage=records.retention_usage(db)
            self.advance(owner.stamp(event["starts_at"])-timedelta(seconds=600))
            with patch.object(records,"TOTAL_BYTE_CAP",usage["total"]+usage["reserved"]):
                late=owner.due(db)[0]
                self.assertEqual(late["checkpoint"],"late")
                result=owner.capture(db,late["game_id"],"late",self.snapshot(event),token=late["token"])
                self.assertEqual(result["state"],"captured")
                current=records.retention_usage(db)
                self.assertLessEqual(current["total"]+current["reserved"],records.TOTAL_BYTE_CAP)

    async def test_optional_saves_leave_overlapping_and_separate_late_windows_funded(self):
        target = self.now + timedelta(minutes=5)
        first = self.event(starts=target + timedelta(minutes=10), key="first")
        overlap = self.event(starts=target + timedelta(minutes=10, seconds=30), key="overlap")
        later = self.event(starts=target + timedelta(minutes=13), key="later")
        floor = owner.late_checkpoint_bytes("NBA")
        with self.connect() as db:
            self.assertEqual(owner.discover(db, [first, overlap, later])["discovered"], 3)
            db.execute("UPDATE ev_experiment_task SET state='missed' WHERE checkpoint='early'")
            db.execute("UPDATE ev_experiment_game SET late_reserved_bytes=1024 WHERE source_event_id='first'")
            usage = records.retention_usage(db)
            top_up = 2 * floor - 1024
            self.assertEqual(owner.late_storage_commitments(db, at=self.now),
                             dict(next_group_bytes=top_up, scheduled_bytes=top_up + floor,
                                  protected_bytes=top_up + floor + owner.LATE_STORAGE_METADATA_RUNWAY))
            protected = top_up + floor + owner.LATE_STORAGE_METADATA_RUNWAY
            cap = usage["total"] + usage["reserved"] + protected
            with patch.object(records, "TOTAL_BYTE_CAP", cap):
                with self.connect() as other, other.transaction():
                    records._writer_lock(other)
                    with self.assertRaisesRegex(ValueError, "research_retention_capacity"):
                        records._record(other, "observation", {"reason": "optional"})
                    from app.storage import acquisition_snapshot
                    pull = acquisition_snapshot.begin(other, dict(leagueID="NBA", limit=1), at=self.now)
                    acquisition_snapshot.finish(other, pull, "complete")
                self.advance(target)
                claimed, = owner.due(db, late_only=True)
                self.assertEqual(claimed["storage_reservation_bytes"], floor)
                self.assertEqual(owner.late_storage_commitments(db, at=self.now),
                                 dict(next_group_bytes=floor, scheduled_bytes=2 * floor,
                                      protected_bytes=2 * floor + owner.LATE_STORAGE_METADATA_RUNWAY))
                with self.connect() as restarted:
                    self.assertEqual(owner.due(restarted, late_only=True), [])
                    charged = records.retention_usage(restarted, protect_late=True, at=self.now)
                    self.assertEqual(charged['reserved'], usage['reserved'] + protected)
                    self.assertEqual(owner.capture(restarted, claimed["game_id"], "late",
                        self.snapshot(first), token=claimed["token"])["state"], "captured")
                    overlap["status"]["cancelled"] = True
                    self.assertEqual(owner.discover(restarted, [overlap])["cancelled"], 1)
                    self.assertEqual(owner.late_storage_commitments(restarted, at=self.now),
                                     dict(next_group_bytes=floor, scheduled_bytes=floor,
                                          protected_bytes=floor + owner.LATE_STORAGE_METADATA_RUNWAY))
                    self.advance(target + timedelta(minutes=5))
                    self.assertEqual(owner.due(restarted, late_only=True), [])
                    self.assertEqual(owner.late_storage_commitments(restarted, at=self.now),
                                     dict(next_group_bytes=0, scheduled_bytes=0, protected_bytes=0))
                    states = {row["source_event_id"]: (row["state"], row["attempts"], row["late_reserved_bytes"])
                        for row in restarted.execute("""SELECT g.source_event_id,t.state,t.attempts,g.late_reserved_bytes
                            FROM ev_experiment_task t JOIN ev_experiment_game g ON g.id=t.game_id
                            WHERE t.checkpoint='late'""")}
                    self.assertEqual(states, {"first": ("captured", 1, 0),
                        "overlap": ("cancelled", 0, 0), "later": ("missed", 0, 0)})

    async def test_late_pull_manifest_spends_its_own_reserved_bytes(self):
        from types import SimpleNamespace
        from app.collection.experiment_acquisition import request_scope
        from app.storage.acquisition_snapshot import prepare_publication, publish, read_snapshot, start

        with self.connect() as db:
            event = self.event()
            owner.discover(db, [event])
            early = owner.due(db)[0]
            witness_bytes = 160 * 1024
            first = owner.capture(db, early['game_id'], 'early', self.snapshot(event),
                                  token=early['token'], market_publication_bytes=witness_bytes)
            reserved = records.retention_usage(db)
            game = db.execute('SELECT late_reserved_bytes FROM public.ev_experiment_game').fetchone()
            combined = first['new_unique_payload_bytes'] + witness_bytes
            self.assertEqual(game['late_reserved_bytes'], max(owner.late_checkpoint_bytes(event['league']),
                combined + max(owner.MIN_CHECKPOINT_RUNWAY, combined // 4)))
            self.advance(owner.stamp(event['starts_at']) - timedelta(seconds=600))
            cap = reserved['total'] + reserved['reserved']
            with patch.object(records, 'TOTAL_BYTE_CAP', cap):
                late = owner.due(db)[0]
                params = request_scope(late)
                with self.assertRaisesRegex(ValueError, 'research_retention_capacity'):
                    start(db, params, at=self.now, event=late['event'])
                pull_id = start(db, params, at=self.now, event=late['event'], late_task=late)
                manifest = db.execute('SELECT state FROM public.market_pull WHERE pull_id=%s', (pull_id,)).fetchone()
                self.assertEqual(manifest['state'], 'in_progress')
                current = records.retention_usage(db)
                self.assertLessEqual(current['total'] + current['reserved'], cap)
                self.assertGreater(current['total'], reserved['total'])
                self.assertLess(current['reserved'], reserved['reserved'])
                snapshot = dict(self.snapshot(event), offers=[], raw_quotes=[])
                page = SimpleNamespace(pull_id=pull_id, attempt_id='attempt', receipt_sha256='a' * 64,
                    received_at=self.now, request_scope=params, events=[snapshot['source_event']],
                    next_cursor=None, conflicting_alternate_lines=[], ignored_bookmaker_groups=[])
                prepared = prepare_publication(page, snapshot)
                with db.transaction():
                    result = owner.capture(db, late['game_id'], 'late', snapshot, token=late['token'])
                    self.assertEqual(result['state'], 'captured')
                    self.assertEqual(publish(db, page, snapshot, prepared=prepared), 'complete')
                self.assertEqual(read_snapshot(db, pull_id), snapshot)
                charged = records.retention_usage(db)
                self.assertLessEqual(charged['total'] + charged['reserved'], cap)

    async def test_storage_warns_before_first_cleanup_and_accounts_for_retired_bytes(self):
        from app.research import storage_status

        with self.connect() as db, patch.object(storage_status, "BOARD_SNAPSHOT_BYTE_CAP", 384 * 1024**2):
            db.execute("""INSERT INTO native_trading_snapshot VALUES
                ('recent','fixture',%s,20000000,'{}'), ('aged','fixture',%s,360000000,'{}')""",
                (self.now, self.now - timedelta(seconds=180)))
            board = storage_status.board_status(db, self.now)
            self.assertTrue(board['pressure'])
            self.assertLess(board['seconds_without_cleanup'], board['ordinary_cleanup_seconds'])
            self.assertEqual(board['protected_bytes'], 380000000)
            self.assertIsNone(board['retired_bytes_per_second'])
            later = self.now + timedelta(seconds=180)
            self.assertEqual(storage_status.board_status(db, later)['reclaimable_bytes'], 360000000)
            db.execute("DELETE FROM native_trading_snapshot WHERE id='aged'")
            sample = storage_status.board_status(db, later + timedelta(seconds=60), (later, 380000000))
            self.assertEqual(sample['retired_bytes_per_second'], 6000000)
            self.assertFalse(sample['pressure'])

    async def test_storage_outlook_reserves_one_batch_and_exact_pair_even_when_idle(self):
        import json
        from app.research import storage_status
        from app.storage.native_trading import MAX_SNAPSHOT_BYTES, PUBLICATION_BATCH

        admission = (PUBLICATION_BATCH + 2) * MAX_SNAPSHOT_BYTES
        with self.connect() as db, db.transaction(force_rollback=True):
            db.execute("TRUNCATE native_trading_snapshot CASCADE")
            for logical, physical, pressure in (
                (admission, 2 * admission, False),
                (admission - 1, 2 * admission, True),
                (admission, 2 * admission - 1, True),
                (1024**2, 1024**2, True),
            ):
                with self.subTest(logical=logical, physical=physical), \
                        patch.object(storage_status, 'BOARD_SNAPSHOT_BYTE_CAP', logical), \
                        patch.object(storage_status, 'board_sql_usage',
                                     return_value=storage_status.BOARD_SQL_BYTE_CAP - physical):
                    board = storage_status.board_status(db, self.now)
                    self.assertEqual(board['pressure'], pressure)
                    self.assertIsNone(board['seconds_without_cleanup'])
                    json.dumps(board, allow_nan=False)

    async def test_storage_rising_cost_warns_despite_an_already_eligible_snapshot(self):
        import json
        from app.research import storage_status
        from app.storage.native_trading import MAX_SNAPSHOT_BYTES, PUBLICATION_BATCH

        admission = (PUBLICATION_BATCH + 2) * MAX_SNAPSHOT_BYTES
        with self.connect() as db, db.transaction(force_rollback=True):
            db.execute("TRUNCATE native_trading_snapshot CASCADE")
            db.execute("""INSERT INTO native_trading_snapshot VALUES
                       ('eligible','fixture',%s,12000,'{}'),('pulse','fixture',%s,30005,'{}')""",
                       (self.now - timedelta(hours=1), self.now))
            with patch.object(storage_status, 'BOARD_SNAPSHOT_BYTE_CAP', admission + 142005):
                prior = self.now - timedelta(seconds=10)
                sample = storage_status.board_status(db, self.now, (prior, 22000))
                self.assertTrue(sample['pressure'])
                self.assertEqual(sample['ordinary_cleanup_seconds'], 0)
                self.assertEqual(sample['reclaimable_bytes'], 12000)
                self.assertEqual(sample['incoming_bytes_per_second'], 3000)
                self.assertEqual(sample['retired_bytes_per_second'], 1000)
                self.assertEqual(sample['seconds_to_admission_at_net_growth'], 50)
                json.dumps(sample, allow_nan=False)
                steady = storage_status.board_status(db, self.now, (prior, 42005))
                self.assertFalse(steady['pressure'])
                self.assertIsNone(steady['seconds_to_admission_at_net_growth'])
                stale = storage_status.board_status(db, self.now, (prior-timedelta(minutes=5), 1))
                self.assertIsNone(stale['retired_bytes_per_second'])

    async def test_storage_status_distinguishes_ordinary_capacity_from_study_forecast(self):
        from app.research import storage_status

        with self.connect() as db:
            event = self.event()
            owner.discover(db, [event])
            early, = owner.due(db)
            owner.fail_checkpoint(db, early["game_id"], "early", "source_guard_refused", token=early["token"])
            self.advance(owner.stamp(event["starts_at"]) - owner.LATE_LEAD)
            page = owner.sql_runway_bytes(owner.ordinary_page_runway())
            with patch.object(storage_status, "sql_usage", return_value=storage_status.SQL_BYTE_CAP - page):
                status = storage_status.report(db, self.now)
                self.assertGreater(status["due_capture_bytes"], 0)
                self.assertIsNone(status["ordinary_blocker"])
                self.assertEqual(status["due_capture_blocker"], "research_sql_runway")
            with patch.object(storage_status, "sql_usage", return_value=storage_status.SQL_BYTE_CAP - page + 1):
                self.assertEqual(storage_status.report(db, self.now)["ordinary_blocker"], "research_sql_runway")

    async def test_physical_capacity_defers_late_before_paid_claim_and_keeps_its_window(self):
        from app.collection import current_storage_policy as storage
        from app.research.readiness import report

        with self.connect() as db:
            event=self.event();owner.discover(db,[event])
            early=owner.due(db)[0]
            owner.fail_checkpoint(db,early["game_id"],"early","source_guard_refused",token=early["token"])
            self.advance(owner.stamp(event["starts_at"])-timedelta(seconds=600))
            usage=records.retention_usage(db)
            with patch.object(records, "TOTAL_BYTE_CAP", usage["total"]+usage["reserved"]):
                with patch.object(storage, "FREE_DISK_BYTE_FLOOR", 1 << 62):
                    self.assertEqual(owner.due(db,limit=2),[])
                task=db.execute("SELECT * FROM ev_experiment_task WHERE checkpoint='late'").fetchone()
                self.assertEqual(task["state"],"pending")
                self.assertEqual(task["attempts"],0)
                self.assertEqual(task["last_reason"],"current_observation_disk_free_floor")
                self.assertIn('research_retention_capacity', {issue['code'] for issue in report(db, owner.status(db))['blockers']})
                claimed, = owner.due(db, late_only=True)
                self.assertEqual(claimed["attempt"], 1)

    async def test_inflight_reschedule_and_cancellation_preserve_first_early(self):
        with self.connect() as db:
            event=self.event();owner.discover(db,[event]);tasks=owner.due(db,limit=2)
            early=next(task for task in tasks if task["checkpoint"]=="early")
            event["starts_at"]=owner.clock(owner.utc()+timedelta(hours=2))
            self.assertEqual(owner.discover(db,[event])["rescheduled"],1)
            self.assertTrue(owner.task_authorized(db,early["token"]))
            owner.capture(db,early["game_id"],"early",self.snapshot(event),token=early["token"])
            first=owner.detail(db,early["game_id"])["early"]["id"]
            event["status"]["cancelled"]=True
            self.assertEqual(owner.discover(db,[event])["cancelled"],1)
            detail=owner.detail(db,early["game_id"])
            self.assertEqual(detail["early"]["id"],first)
            self.assertEqual(detail["late"]["status"],"cancelled")
            self.assertEqual(owner.reserved_late_objects(db),0)

    async def test_outcome_followup_skips_old_windows_and_semantically_deduplicates_final(self):
        with self.connect() as db:
            now=owner.utc();event=self.event(starts=now-timedelta(hours=4))
            owner.discover(db,[event],at=now-timedelta(hours=8))
            durable_trade(db, db.execute('SELECT id FROM ev_experiment_game').fetchone()['id'])
            task=next(task for task in owner.due(db,at=now) if task["checkpoint"]=="outcome")
            self.assertEqual(task["outcome_slot_index"],1)
            result=dict(source="sportsgameodds",event_id=event["source_event_id"],league="NBA",home="home",away="away",
                starts_at=event["starts_at"],received_at=owner.clock(now),knowledge_at=owner.clock(now),
                final=False,home_score=None,away_score=None,reason="sporting_result_not_final")
            self.assertEqual(owner.capture_outcome(db,task["game_id"],result,token=task["token"])["state"],"not_final")
            self.assertEqual(owner.due(db,at=now),[])
            result.update(final=True,home_score="100",away_score="90",reason=None)
            self.assertEqual(owner.observe_outcomes(db,[result],at=owner.utc())["matched"],1)
            self.advance(now+timedelta(seconds=2))
            result["received_at"]=owner.clock(self.now);result["knowledge_at"]=result["received_at"]
            self.assertEqual(owner.observe_outcomes(db,[result],at=self.now)["unchanged"],1)
            state=db.execute("SELECT state FROM ev_experiment_task WHERE game_id=%s AND checkpoint='outcome'",(task["game_id"],)).fetchone()["state"]
            self.assertEqual(state,"pending")

    async def test_outcome_recovery_preserves_refusal_and_does_not_reopen_a_paid_attempt(self):
        with self.connect() as db:
            now = self.now
            game = self.event(starts=now-timedelta(hours=4))
            owner.discover(db, [game], at=now-timedelta(hours=8))
            durable_trade(db, db.execute('SELECT id FROM ev_experiment_game').fetchone()['id'])
            retained = records.retention_usage(db)
            with patch.object(records, 'TOTAL_BYTE_CAP', retained['total']+retained['reserved']):
                self.assertEqual(owner.due(db, at=now), [])
                self.assertIsNone(owner.recover_refused_outcome(db, at=now, leagues=['NBA']))
            refused = db.execute("SELECT * FROM ev_experiment_task WHERE checkpoint='outcome'").fetchone()
            self.assertEqual((refused['state'], refused['attempts'], refused['refusals']), ('refused', 0, 1))
            self.assertIsNone(owner.recover_refused_outcome(db, at=now, leagues=['NHL']))

            self.advance(now+timedelta(days=1))
            self.assertEqual(owner.recover_refused_outcome(db, at=self.now, leagues=['NBA']), self.now)
            task, = owner.due(db, at=self.now)
            self.assertEqual(task['outcome_slot_index'], len(owner.OUTCOME_OFFSETS)-1)
            owner.fail_checkpoint(db, task['game_id'], 'outcome', 'test_paid_result_unavailable',
                                  token=task['token'], dispatched=True)
            self.assertIsNone(owner.recover_refused_outcome(db, at=self.now, leagues=['NBA']))
            after = db.execute("SELECT * FROM ev_experiment_task WHERE checkpoint='outcome'").fetchone()
            self.assertEqual((after['state'], after['attempts'], after['refusals']), ('exhausted', 1, 1))
            self.assertEqual(after['first_refused_at'], refused['first_refused_at'])

    async def test_paid_correction_windows_keep_newer_authoritative_final(self):
        with self.connect() as db:
            first_at = self.now
            start = first_at-timedelta(hours=3)
            game = self.event(starts=start)
            owner.discover(db, [game], at=start-timedelta(hours=1))
            game_id = owner._game_identity(game)
            durable_trade(db, game_id)
            [claim] = owner.due(db, at=first_at)
            stale = dict(source='sportsgameodds', event_id=game['source_event_id'], league='NBA',
                         home='home', away='away', starts_at=game['starts_at'], final=True,
                         home_score='85', away_score='100', received_at=owner.clock(first_at),
                         knowledge_at=owner.clock(first_at))
            self.advance(first_at+timedelta(minutes=1))
            authoritative = dict(stale, home_score='105', received_at=owner.clock(self.now),
                                 knowledge_at=owner.clock(self.now))
            self.assertEqual(owner.observe_outcomes(db, [authoritative], at=self.now)['matched'], 1)
            before = db.execute('SELECT outcome_id FROM ev_experiment_game').fetchone()['outcome_id']
            self.assertEqual(owner.capture_outcome(db, game_id, stale, token=claim['token'])['state'], 'unchanged')

            self.advance(start+timedelta(hours=4))
            [claim] = owner.due(db, at=self.now)
            no_result = dict(stale, final=False, home_score=None, away_score=None,
                             reason='sporting_result_score_missing', received_at=owner.clock(self.now),
                             knowledge_at=owner.clock(self.now))
            self.assertEqual(owner.capture_outcome(db, game_id, no_result, token=claim['token'])['state'], 'unchanged')
            self.assertEqual(db.execute('SELECT outcome_id FROM ev_experiment_game').fetchone()['outcome_id'], before)
            after = db.execute("""SELECT result_id,attempts,slot_index FROM ev_experiment_task
                WHERE checkpoint='outcome'""").fetchone()
            self.assertEqual(after, dict(result_id=before, attempts=2, slot_index=2))

    async def test_same_score_nhl_outcomes_retain_new_period_proof_without_losing_it_on_repeats(self):
        from app.collection.sgo_game_results import observations
        from app.collection.sportsgameodds_adapter import parse_page
        from tests.test_sgo_nhl_scoring import event as raw_nhl_event

        with self.connect() as db:
            start = self.now - timedelta(hours=4)
            raw = raw_nhl_event('F (SO)', overtime=(0, 0), shootout=(2, 1))
            raw['status']['startsAt'] = owner.clock(start)
            raw['teams']['home']['names'] = {'long': 'New York Islanders'}
            raw['teams']['away']['names'] = {'long': 'St. Louis Blues'}

            def projection():
                page = parse_page(encoded({'success': True, 'data': [raw]}), owner.clock(self.now))
                [observation] = observations(page, known_at=owner.clock(self.now))
                return observation

            proof = projection()
            tracked = dict(self.event(starts=start, key=raw['eventID']), league='NHL',
                           home=proof['home'], away=proof['away'])
            owner.discover(db, [tracked], at=start - timedelta(hours=1))
            durable_trade(db, db.execute('SELECT id FROM ev_experiment_game').fetchone()['id'])

            def record(source, disposition):
                assert owner.observe_outcomes(db, [source], at=self.now)[disposition] == 1
                return db.execute('SELECT outcome_id FROM public.ev_experiment_game').fetchone()['outcome_id']

            def next_arrival():
                self.advance(self.now + timedelta(minutes=1))
                return projection()

            no_proof = {key: value for key, value in proof.items() if key != 'nhl_scoring'}
            initial = record(no_proof, 'matched')
            upgraded = record(next_arrival(), 'matched')
            assert upgraded != initial
            assert record(next_arrival(), 'unchanged') == upgraded
            weaker = next_arrival()
            del weaker['nhl_scoring']
            assert record(weaker, 'unchanged') == upgraded

            raw['results']['so'] = {'home': {'points': 1}, 'away': {'points': 0}}
            corrected = record(next_arrival(), 'matched')
            index = owner._closure(db, [corrected])
            current = owner._value(index[corrected], index)
            assert current['supersedes_id'] == upgraded
            assert current['data']['source_result']['nhl_scoring']['shootout_attempt_scores'] == {'home': 1, 'away': 0}
            assert record(proof, 'unchanged') == corrected
            inputs = db.execute('''SELECT count(*) AS n FROM public.paper_result_input
                WHERE provider_key=%s''', ('provider:sportsgameodds:' + raw['eventID'],)).fetchone()
            assert inputs['n'] == 3

    async def test_ordinary_terminal_dispute_supersedes_a_final_until_corrected(self):
        from app.research import paper_scoring

        with self.connect() as db:
            now = owner.utc()
            event = self.event(starts=now-timedelta(hours=3))
            owner.discover(db, [event], at=now-timedelta(hours=4))
            durable_trade(db, db.execute('SELECT id FROM ev_experiment_game').fetchone()['id'])
            grade = dict(source="sportsgameodds", event_id=event["source_event_id"], league="NBA",
                         home="home", away="away", starts_at=event["starts_at"], final=True,
                         home_score="100", away_score="90", receipt_sha256="a" * 64,
                         received_at=owner.clock(now), knowledge_at=owner.clock(now))
            self.assertEqual(owner.observe_outcomes(db, [grade], at=now)["matched"], 1)
            self.advance(now+timedelta(minutes=1))
            dispute = dict(grade, final=False, reason="sporting_result_score_conflict",
                           receipt_sha256="b" * 64, received_at=owner.clock(self.now),
                           knowledge_at=owner.clock(self.now))
            self.assertEqual(owner.observe_outcomes(db, [dispute], at=self.now)["matched"], 1)
            self.assertEqual(owner.observe_outcomes(db, [dispute], at=self.now)["unchanged"], 1)
            self.assertEqual(owner.observe_outcomes(db, [grade], at=self.now)["unchanged"], 1)
            game = db.execute("SELECT id, schedule_id, outcome_id FROM public.ev_experiment_game").fetchone()
            index = owner._closure(db, [game["outcome_id"]])
            current = owner._value(index[game["outcome_id"]], index)
            prior = current["supersedes_id"]
            prior_index = owner._closure(db, [prior])
            self.assertTrue(owner._value(prior_index[prior], prior_index)["data"]["final"])
            evidence = paper_scoring.sgo_evidence(game, event, dict(home="home", away="away"),
                game["outcome_id"], current["data"], owner.clock(self.now))
            self.assertEqual(evidence["state"], "conflicting")
            self.advance(self.now+timedelta(minutes=1))
            clarified = dict(grade, receipt_sha256="c" * 64, received_at=owner.clock(self.now),
                             knowledge_at=owner.clock(self.now))
            self.assertEqual(owner.observe_outcomes(db, [clarified], at=self.now)["matched"], 1)
            head = db.execute("SELECT outcome_id FROM public.ev_experiment_game").fetchone()["outcome_id"]
            index = owner._closure(db, [head])
            corrected = owner._value(index[head], index)
            self.assertEqual(corrected["supersedes_id"], game["outcome_id"])
            self.assertTrue(corrected["data"]["final"])

    async def test_real_http_catalog_detail_export_are_passive_and_revision_bound(self):
        from app.dashboard import research_api
        with self.connect() as db:
            game_id,_=self.setup_game(db)
            before=list(db.execute("SELECT id,payload FROM ev_experiment_record ORDER BY id"))
        app=web.Application()
        with patch.object(research_api,"connect",self.connect):
            research_api.mount(app)
            async with TestClient(TestServer(app)) as client:
                response=await client.get('/api/research/experiment?include_context=1')
                self.assertEqual(response.status,200);catalog=await response.json()
                revision=catalog['games'][0]['revision']
                response=await client.get('/api/research/experiment',params=dict(id=game_id,revision=revision))
                self.assertEqual(response.status,200)
                detail=await response.json();self.assertEqual(detail['revision'],revision)
                response=await client.get('/api/research/experiment',params=dict(id=game_id,revision=revision,export='1'))
                self.assertEqual(response.status,200);bundle=await response.json()
                self.assertEqual(owner.reproduce_export(bundle)['provider_requests'],0)
        with self.connect() as db:
            self.assertEqual(before,list(db.execute("SELECT id,payload FROM ev_experiment_record ORDER BY id")))
