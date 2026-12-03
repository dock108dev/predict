"""Replay exact SGO delivery with ordinary ingress and competing publication."""

import asyncio
import json
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch

from app.collection.current_database import DatabaseIngressSink
from app.collection.native_trading import NativeTrading, SGO_MATERIAL_PUBLICATION_PENDING, SGO_REFERENCE_BATCH, WRITE_BATCH
from app.collection.native_trading_identity import expected, native_event, record
from app.collection.runtime_status import AUTHORITY_LOCK
from app.collection.sportsgameodds_adapter import parse_page
from app.collection.sportsgameodds_current_rows import current_rows
from app.research.records import LOCK as STORAGE_ADMISSION_LOCK
from app.storage import native_trading, native_trading_sgo_work
from app.storage.current_rows import contract_id
from app.storage.sportsgameodds_reference import prepare_frames, prepare_page
from app.storage.store import stamp
from tests.latest_board_fixture import LatestBoardFixture, SOCKET
from tests.pregame_fixture import PregameFixture, page
from tests.test_liquidity_execution import admitted

TARGET = "delivery-target"
CHURN = ("delivery-early", "delivery-late")
NATIVE = "delivery-native"
HOME = "points-home-game-sp-home"


def clock():
    return datetime.now(timezone.utc)


def seconds(start, end):
    return round((stamp(end) - stamp(start)).total_seconds(), 6)


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class SgoDeliverySQL(PregameFixture):
    async def asyncSetUp(self):
        await LatestBoardFixture.asyncSetUp(self)
        await super().asyncSetUp()
        self.at = clock()
        self.service.globally_stopped = False
        self.service.paused_sources = []
        self.service.config.update(aggregate_provider="sportsgameodds", sports=["NBA"], families=["spread"])
        self.state.write(self.service)
        with self.connect() as db:
            db.execute("TRUNCATE native_trading_offer,native_trading_book_summary,native_trading_snapshot,native_trading_sgo_game")
            db.execute("DELETE FROM public.delivery_clock WHERE provider='sportsgameodds'")
            if db.execute("SELECT to_regclass('public.native_trading_sgo_work') AS work").fetchone()["work"]:
                db.execute("TRUNCATE public.native_trading_sgo_work")
        self.ingress = DatabaseIngressSink(SimpleNamespace(provider=self.service), self.service.config)
        self.service.sink = self.ingress
        self.enterContext(patch("app.collection.current_database.connect", side_effect=self.connect))
        self.enterContext(patch("app.collection.current_database.utc", side_effect=lambda: clock().isoformat()))
        self.owner = SimpleNamespace(service=self.service, _near_checkpoint=lambda: False)
        self.trader = NativeTrading(self.owner, connector=self.connect, now=clock)
        self.timing = []
        self.record_writer(self.trader)

        self.events = {}
        for position, event_id in enumerate((TARGET, *CHURN, NATIVE)):
            event = page()["data"][0]
            event["eventID"] = event_id
            event["status"]["startsAt"] = (self.at + timedelta(hours=1, minutes=position * 15)).isoformat()
            for odd in event["odds"].values():
                for book in odd["byBookmaker"].values():
                    book["lastUpdatedAt"] = (self.at - timedelta(seconds=30)).isoformat()
            self.events[event_id] = event
        self.ingest_page(self.events.values())

        self.books = {}
        with self.connect() as db:
            for event_id in self.events:
                source = db.execute(
                    "SELECT facts FROM current_event WHERE provider='sportsgameodds' AND native_event_id=%s",
                    (event_id,),
                ).fetchone()["facts"]
                for number in range(WRITE_BATCH if event_id in CHURN else 1):
                    book = self.exact_book(source, number, at=clock())
                    self.books.setdefault(event_id, {})[contract_id(book["_record"])] = book
                result = native_trading.publish(db, self.books[event_id], at=clock())
                self.assertEqual(result["published"], len(self.books[event_id]))
                self.assertEqual(set(result["references"]), set(self.books[event_id]))
        self.target, = self.books[TARGET]
        first = self.snapshot()
        self.assertEqual(first["snapshot"]["game_link"]["sgo_event_id"], TARGET)
        self.assertIsNotNone(first["net_ev"], (first["snapshot"]["reference_reason"], first["snapshot"]["row"]["liquidity"]))
        self.assertIn("-110", {row["price_american"] for row in first["snapshot"]["reference"]["prices"]})
        self.report = dict(initial_revision=first["snapshot_id"], offer_id=self.target, cases={})

    def record_writer(self, trader):
        write = trader.write

        def timed(books, **kwargs):
            timing = kwargs.pop("timing", None)
            if timing is None:
                timing = {}
            timing.setdefault("selected_at", clock().isoformat())
            result = write(books, timing=timing, **kwargs)
            self.timing.append(dict(
                offer_ids=list(kwargs.get("reference_ids") or books), result=result["state"],
                reason=result.get("reason"), **timing,
            ))
            return result

        trader.write = timed

    def exact_book(self, source, number, *, at):
        event = native_event(
            "novig", "native-" + source["id"], source["competition"], source["scheduled_start"],
            {side: source[side] for side in ("home", "away")},
            {side: next(name for name, cid in source["participants"].items() if cid == source[side])
             for side in ("home", "away")},
            proof={"fixture": "both-source-roles"},
        )
        market_id = event["id"] + "-spread-" + str(number)
        row = record("novig", event, market_id, "home", "buy", "spread", "home", "-1.5",
                     settlement={}, main=False)
        book = admitted((".25", 200000), league=source["competition"], line="-1.5")
        book.update(event_id=event["id"], market_id=market_id, outcome_id="home",
                    native_side="buy", opposite_outcome_id="away", sequence=10,
                    source_at=(at - timedelta(seconds=1)).isoformat(), received_at=at.isoformat(),
                    valid_until=(at + timedelta(seconds=20)).isoformat(), _record=row)
        book["contract"] = dict(book["contract"], **expected(row))
        return book

    def ingest_page(self, events, *, received=None):
        received = received or clock()
        raw = json.dumps(dict(success=True, data=list(events))).encode()
        parsed = parse_page(raw, received.isoformat())
        pull = "replay-" + received.isoformat()
        parsed = replace(parsed, pull_id=pull, attempt_id=pull + "-attempt", request_scope={})
        refs = prepare_page(parsed)
        self.ingress.prepare(dict(type="current_aggregate_records", source="sportsgameodds", sport="NBA",
            records=current_rows(parsed, parsed.receipt_sha256)[0], sgo_reference_rows=refs,
            sgo_event_frames=prepare_frames(parsed, refs), receipt_sha256=parsed.receipt_sha256,
            event_scopes={event["eventID"]: "NBA" for event in events}, complete_venues=[],
            received_at=received.isoformat()), self.service.states, Event())
        with self.connect() as db:
            admitted_at = db.execute(
                "SELECT admitted_at FROM current_sgo_delivery_clock WHERE league='NBA' AND received_at=%s",
                (received,),
            ).fetchone()["admitted_at"]
        return dict(received_at=received.isoformat(), admitted_at=admitted_at.isoformat(),
                    receipt_to_admission_s=seconds(received, admitted_at), receipt_sha256=parsed.receipt_sha256,
                    scheduled_offers=self.ingress.metrics["recent_sgo_preparations"][-1].get("dashboard_offers"),
                    inputs=[dict(id=row["id"], revision=row["revision"], available=row["facts"]["available"],
                                 book=row["bookmaker_id"]) for row in refs])

    def snapshot(self, offer_id=None):
        with self.connect() as db:
            return db.execute("""
                SELECT o.snapshot_id,o.published_at,o.net_ev,s.payload AS snapshot
                FROM public.native_trading_offer o
                JOIN public.native_trading_snapshot s ON s.id=o.snapshot_id WHERE o.id=%s
                """, (offer_id or self.target,)).fetchone()

    def exact_reference(self, input_id):
        with self.connect() as db:
            return db.execute(
                "SELECT revision,facts FROM sgo_quote_revision WHERE id=%s AND is_current", (input_id,),
            ).fetchone()

    def queued(self):
        with self.connect() as db:
            return db.execute(
                "SELECT * FROM public.native_trading_sgo_work WHERE offer_id=%s", (self.target,),
            ).fetchone()

    def native_write(self, turn):
        key, = self.books[NATIVE]
        now = clock()
        newer = dict(self.books[NATIVE][key], sequence=11 + turn,
                     source_at=(now - timedelta(seconds=1)).isoformat(), received_at=now.isoformat(),
                     valid_until=(now + timedelta(seconds=20)).isoformat())
        timing = {}
        result = self.trader.write({key: newer}, timing=timing)
        self.assertEqual(result["published"], 1)

    async def refresh(self, cursor):
        return await self.trader.revalue_references(cursor)

    def pending(self):
        return self.trader.progress.get("reference_publication", {}).copy()

    async def replay(self, name, event, cursor):
        previous = self.snapshot()
        admitted = self.ingest_page([event])
        exact = next(row for row in admitted["inputs"] if row["book"] == "fanduel"
                     and row["available"] == (name == "price_change"))
        self.assertEqual(self.exact_reference(exact["id"])["revision"], exact["revision"])
        step = dict(**admitted, input_id=exact["id"], reference_revision=exact["revision"],
                    turns=[])
        self.report["cases"][name] = step
        routine = self.trader.write(self.books[NATIVE])
        self.assertEqual(routine.get("reason"), SGO_MATERIAL_PUBLICATION_PENDING)
        start = len(self.timing)
        with self.connect() as holder:
            holder.execute("SELECT pg_advisory_lock(%s)", (STORAGE_ADMISSION_LOCK,))
            attempt = asyncio.create_task(self.refresh(cursor))
            async with asyncio.timeout(5):
                while not holder.execute("""SELECT EXISTS (SELECT 1 FROM pg_locks
                    WHERE locktype='advisory' AND objid=%s AND NOT granted) waiting""",
                    (STORAGE_ADMISSION_LOCK,)).fetchone()["waiting"]:
                    await asyncio.sleep(0.01)
            self.assertEqual(self.snapshot()["snapshot_id"], previous["snapshot_id"])
            self.assertIsNone(self.queued()["completed_at"])
            self.assertTrue(holder.execute("SELECT pg_try_advisory_lock(%s) acquired",
                                          (AUTHORITY_LOCK,)).fetchone()["acquired"])
        step["guard_released_at"] = clock().isoformat()
        cursor = await attempt
        self.assertIn(self.target, self.timing[start]["offer_ids"])
        self.assertIsNotNone(self.queued()["completed_at"])
        for turn in range(4):
            await asyncio.sleep(float(os.environ.get("PREDICT_SGO_REPLAY_TURN_SECONDS", "0")))
            self.native_write(turn + start)
            churn = self.events[CHURN[turn % len(CHURN)]]
            batch = self.ingest_page([churn])
            before = len(self.timing)
            cursor = await self.refresh(cursor)
            snapshot = self.snapshot()
            step["turns"].append(dict(
                later_page=batch["receipt_sha256"], later_page_scheduled_offers=batch["scheduled_offers"],
                selected=sum(len(x["offer_ids"]) for x in self.timing[before:]),
                exact_selected=any(self.target in x["offer_ids"] for x in self.timing[before:]),
                pending=self.pending(),
                age_s=seconds(admitted["admitted_at"], clock()) if snapshot["snapshot_id"] == previous["snapshot_id"] else None,
            ))
        for _ in range(8):
            snapshot = self.snapshot()
            if snapshot["snapshot_id"] != previous["snapshot_id"]:
                break
            await asyncio.sleep(float(os.environ.get("PREDICT_SGO_REPLAY_TURN_SECONDS", "0")))
            cursor = await self.refresh(cursor)
        else:
            self.fail("The exact offer remained on the previous committed revision after draining the replay")
        committed = next(item for item in self.timing[start:] if self.target in item["offer_ids"]
                         and item.get("published_rows"))
        step.update(step_writer=committed, admission_to_publication_s=seconds(
            admitted["admitted_at"], committed["commit_observed_by"]),
            admission_to_writer_selection_s=seconds(admitted["admitted_at"], committed["selected_at"]),
            guard_release_to_publication_s=seconds(step["guard_released_at"], committed["commit_observed_by"]),
            new_snapshot=snapshot["snapshot_id"], reference=snapshot["snapshot"]["reference"],
            previous_ev=str(previous["net_ev"]), ev=None if snapshot["net_ev"] is None else str(snapshot["net_ev"]))
        if name == "price_change":
            self.assertNotEqual(snapshot["net_ev"], previous["net_ev"])
            self.assertIn("+120", {r["price_american"] for r in snapshot["snapshot"]["reference"]["prices"]})
        else:
            self.assertIsNone(snapshot["net_ev"])
            self.assertIsNone(snapshot["snapshot"]["reference"])
            self.assertEqual(snapshot["snapshot"]["dashboard_last_known"]["last_calculation"]["revision"], previous["snapshot_id"])
        return cursor

    async def test_waiting_exact_update_survives_later_confirmation_pages(self):
        cursor, _ = self.trader.reference_changes(None)
        changed = deepcopy(self.events[TARGET])
        target_book = changed["odds"][HOME]["byBookmaker"]["fanduel"]
        target_book.update(odds="+120", lastUpdatedAt=clock().isoformat())
        cursor = await self.replay("price_change", changed, cursor)
        target_book["available"] = False
        await self.replay("withdrawal", changed, cursor)
        if output := os.environ.get("PREDICT_SGO_REPLAY_REPORT"):
            Path(output).write_text(json.dumps(self.report, indent=2, default=str) + "\n")

    async def test_exact_pending_revision_recovers_after_checkpoint_and_restart(self):
        original = self.snapshot()
        cursor, _ = self.trader.reference_changes(None)
        now = clock()
        due = now + timedelta(seconds=30)
        with self.connect() as db, db.transaction():
            db.execute("""INSERT INTO public.ev_experiment_record(id,kind,refs,payload,payload_bytes)
                VALUES('delivery-policy','policy','{}','{}',2),
                      ('delivery-schedule','schedule','{}','{}',2)""")
            db.execute("""INSERT INTO public.ev_experiment_game
                (id,policy_id,provider,source_event_id,event,discovered_at,first_observed_at,schedule_id)
                VALUES('delivery-protected','delivery-policy','sportsgameodds',%s,'{}',%s,%s,'delivery-schedule')""",
                (TARGET, now, now))
            db.execute("""INSERT INTO public.ev_experiment_task(game_id,checkpoint,schedule_id,target_at,deadline_at)
                VALUES('delivery-protected','late','delivery-schedule',%s,%s)""",
                (due, due + timedelta(minutes=1)))

        changed = deepcopy(self.events[TARGET])
        book = changed["odds"][HOME]["byBookmaker"]["fanduel"]
        book.update(odds="+115", lastUpdatedAt=now.isoformat())
        self.ingest_page([changed])
        first = self.queued()
        self.assertIsNone(first["completed_at"])
        await self.refresh(cursor)
        self.assertEqual(self.trader.progress["reason"], "protected_checkpoint")
        self.assertEqual(self.snapshot()["snapshot_id"], original["snapshot_id"])

        # The older HTTP response finished before the newer one but reached SQL
        # after it. Preserve the newest accepted price and the first wait clock.
        older = deepcopy(changed)
        earlier_receipt = clock()
        book.update(odds="+125", lastUpdatedAt=clock().isoformat())
        exact = self.ingest_page([changed])
        latest = self.queued()
        self.assertEqual(latest["first_enqueued_at"], first["first_enqueued_at"])
        self.assertGreater(latest["superseded"], first["superseded"])
        self.assertEqual(latest["receipt_sha256"], exact["receipt_sha256"])
        self.ingest_page([older], received=earlier_receipt)
        self.assertEqual(self.queued(), latest)
        current_input = next(row for row in exact["inputs"] if row["book"] == "fanduel"
                             and self.exact_reference(row["id"])["facts"]["price_american"] == "+125")
        self.assertEqual(self.exact_reference(current_input["id"])["revision"], current_input["revision"])

        self.trader = NativeTrading(self.owner, connector=self.connect, now=clock)
        self.record_writer(self.trader)
        self.assertEqual(self.queued(), latest)
        with self.connect() as db:
            db.execute("UPDATE public.ev_experiment_task SET state='missed' WHERE game_id='delivery-protected'")
        await self.refresh(None)
        recovered = self.queued()
        after = self.snapshot()
        self.assertIsNotNone(recovered["completed_at"])
        self.assertEqual(recovered["snapshot_id"], after["snapshot_id"])
        self.assertIn("+125", {row["price_american"] for row in after["snapshot"]["reference"]["prices"]})
        self.assertNotEqual(after["net_ev"], original["net_ev"])
        with self.connect() as db:
            retained = db.execute(
                "SELECT payload FROM public.native_trading_snapshot WHERE id=%s", (original["snapshot_id"],),
            ).fetchone()
        self.assertEqual(retained["payload"], original["snapshot"])

    async def test_enqueue_exact_spread_sides_and_event_lifecycle(self):
        at = clock()
        spread = dict(event_id=TARGET, family="spread", line="-3/2",
                      input_id="spread", revision="spread-revision", material=True, kind="changed")
        lifecycle = dict(event_id=TARGET, family=None, line=None,
                         input_id="event", revision="event-revision", material=True, kind="event_closed")
        with self.connect() as db, db.transaction():
            db.execute("""INSERT INTO public.native_trading_offer
                (id,venue,native_event_id,native_market_id,native_outcome_id,canonical_game_id,
                 league,family,line_role,starts_at,discovered_at,published_at,snapshot_id,book,record,game_link)
                SELECT v.key,o.venue,o.native_event_id,v.key,o.native_outcome_id,o.canonical_game_id,
                    o.league,o.family,o.line_role,o.starts_at,o.discovered_at,o.published_at,o.snapshot_id,
                    jsonb_set(jsonb_set(o.book,'{contract,selected_side}',to_jsonb(v.side)),
                              '{contract,signed_line}',to_jsonb(v.line)),o.record,o.game_link
                FROM public.native_trading_offer o
                CROSS JOIN (VALUES ('away','away','3/2'),('alternate','home','-5/2')) v(key,side,line)
                WHERE o.id=%s""", (self.target,))
            count = native_trading_sgo_work.enqueue(db, [spread], received_at=at, receipt_sha256="spread-page")
            self.assertEqual(count, 2)
            queued = {row["offer_id"]: row for row in db.execute("SELECT * FROM public.native_trading_sgo_work")}
            self.assertEqual(set(queued), {self.target, "away"})
            later = at + timedelta(seconds=1)
            count = native_trading_sgo_work.enqueue(db, [lifecycle], received_at=later, receipt_sha256="event-page")
            self.assertEqual(count, 3)
            all_event_offers = {row["offer_id"]: row for row in db.execute("SELECT * FROM public.native_trading_sgo_work")}
        self.assertEqual(set(all_event_offers), {self.target, "away", "alternate"})
        for offer_id, original in queued.items():
            merged = all_event_offers[offer_id]
            self.assertEqual(merged["first_enqueued_at"], original["first_enqueued_at"])
            self.assertEqual(merged["material_revisions"]["spread"]["receipt_sha256"], "spread-page")
        self.assertEqual(set(all_event_offers["alternate"]["material_revisions"]), {"event"})

    async def test_busy_material_queue_gives_new_visible_offer_a_turn_and_drains_older_work(self):
        # The Kings receipt affected 396 heads, with 1,099 older material
        # heads sampled before admission. Match those selection inputs while
        # retaining a real accepted reprice for the focused offer.
        changed = deepcopy(self.events[TARGET])
        changed["odds"][HOME]["byBookmaker"]["fanduel"].update(
            odds="+120", lastUpdatedAt=clock().isoformat(),
        )
        at = clock()
        with self.connect() as db:
            db.execute("""WITH copies AS (
                INSERT INTO public.native_trading_offer
                    (id,venue,native_event_id,native_market_id,native_outcome_id,canonical_game_id,
                     league,family,line_role,starts_at,discovered_at,published_at,snapshot_id,book,record,game_link)
                SELECT key,o.venue,o.native_event_id,key,o.native_outcome_id,o.canonical_game_id,
                    o.league,o.family,'alternate',o.starts_at,o.discovered_at,o.published_at,o.snapshot_id,
                    o.book,o.record,CASE WHEN n<=1099 THEN o.game_link || '{"status":"fixture_backlog"}'::jsonb
                                        ELSE o.game_link END
                FROM public.native_trading_offer o CROSS JOIN generate_series(1,1494) n
                CROSS JOIN LATERAL (SELECT (CASE WHEN n<=1099 THEN 'waiting-' ELSE 'z-new-' END)||n AS key) copy
                WHERE o.id=%s
                RETURNING id
            )
            INSERT INTO public.native_trading_sgo_work
                (offer_id,first_enqueued_at,admitted_at,received_at,receipt_sha256,input_revisions,material_revisions,material)
            SELECT id,%s,%s,%s,'prior-receipt','{}','{}',true FROM copies WHERE id LIKE 'waiting-%%'""",
                (self.target, at, at, at))
            db.execute("UPDATE native_trading_offer SET net_ev=.02 WHERE id=%s", (self.target,))
        receipt = self.ingest_page([changed])
        self.assertEqual(receipt["scheduled_offers"], 396)
        waiting = self.queued()
        with self.connect() as db:
            baseline = db.execute("""SELECT row_number() OVER (ORDER BY first_enqueued_at,offer_id) position,offer_id
                FROM native_trading_sgo_work WHERE completed_at IS NULL AND material
                ORDER BY position""").fetchall()
            start = monotonic()
            selected, pending = self.trader.sgo_reference_work()
            candidate_ms = (monotonic() - start) * 1000
            restarted, _ = NativeTrading(self.owner, connector=self.connect, now=clock).sgo_reference_work()
            self.assertEqual(pending["n"], 1495)
            baseline_position = next(row["position"] for row in baseline if row["offer_id"] == self.target)
            self.assertEqual(baseline_position, 1100)
            self.assertEqual(len(selected), SGO_REFERENCE_BATCH)
            self.assertEqual(selected[SGO_REFERENCE_BATCH // 2],
                             dict(offer_id=self.target, material=True, lane="time_sensitive"))
            self.assertEqual(selected[:SGO_REFERENCE_BATCH // 2], [
                dict(offer_id=row["offer_id"], material=True, lane="waiting")
                for row in baseline[:SGO_REFERENCE_BATCH // 2]
            ])
            self.assertEqual(selected, restarted)
            # Replay the installed selector over the same durable rows with
            # batched acknowledgments in a rollback-only transaction. This
            # measures queue traversal without synthetic writer delays.
            with db.transaction(force_rollback=True):
                started = monotonic()
                baseline_turns = 0
                while True:
                    old_batch = db.execute("""SELECT w.offer_id,w.material FROM public.native_trading_sgo_work w
                        JOIN public.native_trading_offer o ON o.id=w.offer_id
                        WHERE w.completed_at IS NULL AND o.active AND o.starts_at>%s
                        ORDER BY w.material DESC,w.first_enqueued_at,w.offer_id LIMIT %s""",
                        (at, SGO_REFERENCE_BATCH)).fetchall()
                    self.assertTrue(old_batch)
                    baseline_turns += 1
                    identifiers = [row["offer_id"] for row in old_batch]
                    if self.target in identifiers:
                        break
                    native_trading_sgo_work.acknowledge(db, identifiers, selected_at=at)
                baseline_ms = (monotonic() - started) * 1000
            self.assertEqual(baseline_turns, 23)
            if output := os.environ.get("PREDICT_SGO_BUSY_QUEUE_REPORT"):
                Path(output).write_text(json.dumps(dict(
                    older_material=1099, newly_affected=396, baseline_turns=baseline_turns,
                    baseline_queue_ms=round(baseline_ms, 3), candidate_turns=1,
                    candidate_queue_ms=round(candidate_ms, 3),
                    candidate_position=SGO_REFERENCE_BATCH // 2 + 1,
                    receipt_to_sql_admission_s=receipt["receipt_to_admission_s"],
                    scope="disposable PostgreSQL, matching queue fan-out only",
                ), indent=2) + "\n")
        self.assertEqual(self.queued(), waiting)
