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
from app.collection.native_trading import NativeTrading, WRITE_BATCH
from app.collection.native_trading_identity import expected, native_event, record
from app.collection.sportsgameodds_adapter import parse_page
from app.collection.sportsgameodds_current_rows import current_rows
from app.storage import native_trading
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
            # Keep the disposable generation fence aligned with each test's
            # clock. Some cases deliberately advance beyond the book deadline.
            db.execute("""TRUNCATE native_trading_offer,native_trading_book_summary,native_trading_snapshot,
                        native_trading_sgo_game,native_trading_reference_pending""")
            db.execute("DELETE FROM public.delivery_clock WHERE provider='sportsgameodds'")
        self.ingress = DatabaseIngressSink(SimpleNamespace(provider=self.service), self.service.config)
        self.service.sink = self.ingress
        self.enterContext(patch("app.collection.current_database.connect", side_effect=self.connect))
        self.enterContext(patch("app.collection.current_database.utc", side_effect=lambda: clock().isoformat()))
        self.owner = SimpleNamespace(service=self.service, _near_checkpoint=lambda: False)
        self.trader = NativeTrading(self.owner, connector=self.connect, now=clock)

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
        self.drain_references()
        self.target, = self.books[TARGET]
        first = self.snapshot()
        self.assertEqual(first["snapshot"]["game_link"]["sgo_event_id"], TARGET)
        self.assertIsNotNone(first["net_ev"], (first["snapshot"]["reference_reason"], first["snapshot"]["row"]["liquidity"]))
        self.assertIn("-110", {row["price_american"] for row in first["snapshot"]["reference"]["prices"]})
        visible = first["snapshot"]["row"]
        self.report = dict(initial_revision=first["snapshot_id"], offer_id=self.target,
                           game=visible["game"], selection=visible["selection_label"], line=visible["line"],
                           posted_odds=visible["display"]["posted_odds"], cases={})

    def exact_book(self, source, number, *, at, side="home", line="-1.5"):
        event = native_event(
            "novig", "native-" + source["id"], source["competition"], source["scheduled_start"],
            {side: source[side] for side in ("home", "away")},
            {side: next(name for name, cid in source["participants"].items() if cid == source[side])
             for side in ("home", "away")},
            proof={"fixture": "both-source-roles"},
        )
        market_id = event["id"] + "-spread-" + str(number)
        row = record("novig", event, market_id, side, "buy", "spread", side, line,
                     settlement={}, main=False)
        book = admitted((".25", 200000), league=source["competition"], line=line)
        book.update(event_id=event["id"], market_id=market_id, outcome_id=side,
                    native_side="buy", opposite_outcome_id="away" if side == "home" else "home", sequence=10,
                    source_at=(at - timedelta(seconds=1)).isoformat(), received_at=at.isoformat(),
                    valid_until=(at + timedelta(seconds=20)).isoformat(), _record=row)
        book["contract"] = dict(book["contract"], **expected(row))
        return book

    def ingest_page(self, events, *, received=None, revalue=True):
        fixture_clock = received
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
        preparation = self.ingress.metrics["recent_sgo_preparations"][-1]
        committed_at = preparation["sql_committed_at"]
        # Paid admission has committed. Optional native work now owns separate,
        # bounded transactions; existing economic assertions inspect that result.
        if revalue:
            self.drain_references(at=fixture_clock)
        return dict(received_at=received.isoformat(), admitted_at=admitted_at.isoformat(),
                    committed_at=committed_at, receipt_to_commit_s=seconds(received, committed_at),
                    receipt_to_admission_s=seconds(received, admitted_at), receipt_sha256=parsed.receipt_sha256,
                    scheduled_offers=preparation["dashboard_offers"],
                    inputs=[dict(id=row["id"], revision=row["revision"], available=row["facts"]["available"],
                                 book=row["bookmaker_id"]) for row in refs])

    def drain_references(self, *, at=None):
        from app.storage.native_trading_sgo_publication import drain_references

        turns = []
        with self.connect() as db:
            while db.execute("SELECT EXISTS(SELECT 1 FROM native_trading_reference_pending WHERE NOT completed) yes").fetchone()["yes"]:
                with db.transaction():
                    db.execute("SELECT pg_advisory_xact_lock(%s)", (native_trading.PUBLICATION_LOCK,))
                    result = drain_references(db, at=at or clock())
                turns.append(result)
                if result and result.get("state") == "deferred":
                    break
        self.last_revaluation = turns[-1] if turns else {}
        self.last_revaluation_published = sum(turn.get("published", 0) for turn in turns if turn)
        return turns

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

    def read(self, at=None):
        at = at or clock()
        with self.connect() as db:
            board = native_trading.dashboard(
                db, at=at, until=at + native_trading.HORIZON, live_projection=True, focused=True,
                view="upcoming", pins=[self.target],
            )
            quote, = board["tracked_offers"]
            query = {key: quote[key] for key in ("market_id", "pull_id", "revision")}
            preview = native_trading.detail(db, dict(query, offer_id=self.target, amount="25"),
                                           at=at, stake="25")
        return quote, preview

    def test_rejection_blocks_only_older_witnesses_until_exact_confirmation(self):
        from app.storage.current_row_state import reject_reference, source_status
        from app.storage.native_trading_dashboard import _reference_health

        def reject(key):
            with self.connect() as db:
                event = dict(event_id=key, league='NBA', received_at=clock().isoformat(),
                             starts_at=self.events[TARGET]['status']['startsAt'])
                self.assertTrue(reject_reference(db, event, 'alternate_bounds'))

        first, _ = self.read()
        self.assertEqual(first['reference_status'], 'current')
        reject('unrelated')
        self.assertEqual(self.read()[0]['reference_status'], 'current')
        reject(TARGET)
        with self.connect() as db:
            for state in ('connecting', 'available'):
                source_status(db.execute, 'sportsgameodds', dict(state=state), clock())
            health = _reference_health(db, clock())
            self.assertIn(TARGET, health['rejected_events'])
            self.assertFalse(health['interrupted'])
        quote, preview = self.read()
        self.assertNotEqual(quote['reference_status'], 'current')
        self.assertIsNone(preview['liquidity'].get('net_ev_ratio'))
        self.ingest_page([self.events[TARGET]])
        recovered, _ = self.read()
        self.assertEqual(recovered['reference_status'], 'current')
        self.assertEqual(first['reference_as_of'], recovered['reference_as_of'])

    def test_unchanged_t10_reference_commits_with_original_finite_book_deadline(self):
        event = deepcopy(self.events[TARGET])
        event_id = "delivery-t10-confirmation"
        event["eventID"] = event_id
        at = clock()
        event["status"]["startsAt"] = (at + timedelta(minutes=9)).isoformat()
        self.ingest_page([event])
        with self.connect() as db:
            source = db.execute("""SELECT facts FROM current_event
                WHERE provider='sportsgameodds' AND native_event_id=%s""", (event_id,)).fetchone()["facts"]
            book = self.exact_book(source, 0, at=at)
            book["_record"]["comparison_source_metadata"]["alternate"] = False
            offer_id = contract_id(book["_record"])
            self.assertEqual(native_trading.publish(db, {offer_id: book}, at=clock())["published"], 1)
        original = self.snapshot(offer_id)
        self.assertEqual(original["snapshot"]["row"]["main_line"], {"role": "main", "source": "novig"})
        self.assertIsNotNone(original["snapshot"]["reference"])

        for odd in event["odds"].values():
            for price in odd["byBookmaker"].values():
                price["lastUpdatedAt"] = clock().isoformat()
        confirmation = self.ingest_page([event])
        confirmed = self.snapshot(offer_id)
        self.assertEqual(confirmation["scheduled_offers"], 1)
        self.assertNotEqual(confirmed["snapshot_id"], original["snapshot_id"])
        self.assertEqual(confirmed["snapshot"]["book"], original["snapshot"]["book"])
        self.assertEqual(confirmed["snapshot"]["row"]["reference_as_of"],
                         original["snapshot"]["row"]["reference_as_of"])
        self.assertEqual(confirmed["snapshot"]["row"]["reference_checked_at"], confirmation["received_at"])

    def test_confirmation_preserves_original_price_clock_then_change_and_withdrawal_commit(self):
        from app.dashboard.data_upcoming import read as read_upcoming

        def assert_same_current_marks(quote, details):
            preview = details["preview_offer"]
            data, = read_upcoming(self.connect, {"event": TARGET})["rows"]
            market = data["markets"]["spread"]
            line, = [line for line in (*market["main"], *market["alternates"]) if line["offer_id"] == self.target]
            self.assertEqual((preview["revision"], line["revision"]), (quote["revision"],) * 2)
            self.assertEqual((line["book"], line["side"], line["line"], line["period"]),
                             tuple(quote[field] for field in ("venue", "side", "line", "period")))
            self.assertEqual(preview["display"], quote["display"])
            self.assertEqual(line["american"], int(quote["display"]["posted_odds"]))
            self.assertEqual(line["fair_odds"], quote["display"]["fair_odds"])
            self.assertEqual(line["ev"], quote["calculation"]["net_ev_ratio"])
            self.assertEqual(line["basis"]["basis_usd"], quote["calculation"]["basis_usd"])

        initial = self.snapshot()
        first, first_preview = self.read()
        self.assertEqual(first["calculation"], initial["snapshot"]["dashboard_calculation"])
        self.assertEqual(first["calculation"], first_preview["preview_offer"]["calculation"])
        assert_same_current_marks(first, first_preview)
        edited = deepcopy(self.events[TARGET])
        for odd in edited["odds"].values():
            for price in odd["byBookmaker"].values():
                price["lastUpdatedAt"] = clock().isoformat()
        confirmed = self.ingest_page([edited])
        quote, result = self.read()
        self.assertEqual(confirmed["scheduled_offers"], 1)
        self.assertNotEqual(quote["revision"], initial["snapshot_id"])
        self.assertEqual(quote["reference_as_of"], first["reference_as_of"])
        self.assertEqual(quote["reference_checked_at"], confirmed["received_at"])
        self.assertEqual(quote["reference_checked_at"], result["preview_offer"]["reference_checked_at"])
        calculation = result["preview_offer"]["calculation"]
        original_calculation = first_preview["preview_offer"]["calculation"]
        self.assertEqual(calculation, quote["calculation"])
        self.assertGreaterEqual(stamp(calculation["as_of"]), stamp(original_calculation["as_of"]))
        self.assertEqual({**calculation, "as_of": original_calculation["as_of"]}, original_calculation)

        from app.storage.current_row_state import source_status
        for state, code, expected_status in (
            ("budget_delayed", "discovery_planning_pace", "current"),
            ("budget_delayed", "sgo_ordinary_account_planning_limit", "last_known"),
            ("budget_delayed", "sgo_ordinary_daily_planning_limit", "last_known"),
            ("unavailable", "sgo_scan_interrupted", "last_known"),
        ):
            with self.connect() as db:
                source_status(db.execute, "sportsgameodds", dict(state=state, reason_code=code), clock())
            quote, result = self.read()
            self.assertEqual(quote["reference_status"], expected_status)
            self.assertEqual(result["preview_offer"]["reference_status"], expected_status)
            self.assertEqual(quote["calculation"]["net_ev_percent"], first["calculation"]["net_ev_percent"])

        for withdrawal in (False, True):
            edited["odds"][HOME]["byBookmaker"]["fanduel"].update(
                odds="+120", available=not withdrawal, lastUpdatedAt=clock().isoformat(),
            )
            receipt = self.ingest_page([edited])
            exact = next(row for row in receipt["inputs"] if row["book"] == "fanduel"
                         and row["available"] == (not withdrawal))
            after = self.snapshot()
            self.assertEqual(after["snapshot"]["sgo_delivery"]["receipt_sha256"], receipt["receipt_sha256"])
            self.assertEqual(after["snapshot"]["sgo_delivery"]["inputs"][exact["id"]]["revision"], exact["revision"])
            self.assertEqual(self.exact_reference(exact["id"])["revision"], exact["revision"])
            shown, details = self.read()
            self.assertEqual(shown["revision"], after["snapshot_id"])
            self.assertEqual(details["preview_offer"]["revision"], shown["revision"])
            self.assertEqual(shown["display"]["posted_odds"], first["display"]["posted_odds"])
            if withdrawal:
                self.assertIsNone(after["net_ev"])
                self.assertIsNone(after["snapshot"]["reference"])
                self.assertEqual(shown["calculation"]["reason"], "reference_two_trusted_books_required")
                self.assertEqual(details["preview_offer"]["calculation"]["reason"], shown["calculation"]["reason"])
            else:
                self.assertNotEqual(after["net_ev"], initial["net_ev"])
                self.assertEqual(shown["calculation"]["net_ev_percent"],
                                 details["preview_offer"]["calculation"]["net_ev_percent"])
                assert_same_current_marks(shown, details)
            self.report["cases"]["withdrawal" if withdrawal else "material_price"] = dict(
                receipt, publication=after["published_at"], revision=after["snapshot_id"],
                calculation=shown["calculation"], source_at=shown["reference_as_of"],
                confirmation=shown["reference_checked_at"],
            )
        if report := os.environ.get("PREDICT_CI_REPORT_ROOT"):
            Path(report, "sgo-deferred-exact.json").write_text(json.dumps(self.report, indent=2, default=str) + chr(10))

    def test_sportsbook_reference_recalculates_the_latest_recorded_native_book(self):
        previous = self.snapshot()
        original = previous["snapshot"]["book"]
        at = stamp(original["valid_until"]) + timedelta(seconds=1)
        edited = deepcopy(self.events[TARGET])
        edited["odds"][HOME]["byBookmaker"]["fanduel"].update(
            odds="+120", lastUpdatedAt=(at - timedelta(seconds=1)).isoformat(),
        )
        with patch("app.collection.current_database.utc", return_value=at.isoformat()):
            self.ingest_page([edited], received=at)
        self.assertEqual(self.ingress.metrics["sgo_dashboard_publication"],
                         dict(affected=1, queued=1, published=0, expired=0))
        revalued = self.snapshot()
        self.assertNotEqual(revalued["snapshot_id"], previous["snapshot_id"])
        self.assertEqual(revalued["snapshot"]["book"], original)
        self.assertIn("+120", {price["price_american"] for price in revalued["snapshot"]["reference"]["prices"]})
        quote, details = self.read(at)
        self.assertEqual(quote["display"]["posted_odds"], previous["snapshot"]["row"]["display"]["posted_odds"])
        self.assertIsNotNone(quote["display"]["fair_odds"])
        self.assertIsNotNone(quote["calculation"]["net_ev_percent"])
        self.assertEqual(details["preview_offer"]["revision"], quote["revision"])
        self.assertEqual(details["preview_offer"]["display"], quote["display"])

        refreshed_at = at + timedelta(seconds=1)
        incoming = dict(
            original, _record=previous["snapshot"]["record"], sequence=original["sequence"] + 1,
            source_at=(refreshed_at - timedelta(seconds=1)).isoformat(), received_at=refreshed_at.isoformat(),
            valid_until=(refreshed_at + timedelta(seconds=20)).isoformat(),
        )
        with self.connect() as db:
            result = native_trading.publish(db, {self.target: incoming}, at=refreshed_at)
        self.assertEqual(result["published"], 1)
        current = self.snapshot()
        self.assertIn("+120", {price["price_american"] for price in current["snapshot"]["reference"]["prices"]})
        quote, details = self.read(refreshed_at)
        self.assertEqual(quote["calculation"]["net_ev_percent"],
                         details["preview_offer"]["calculation"]["net_ev_percent"])

    def test_native_storage_refusal_commits_new_trusted_reference_and_clears_current_ev(self):
        from app.collection import current_storage_policy

        old = self.snapshot()
        original, record = old["snapshot"]["book"], old["snapshot"]["record"]
        edited = deepcopy(self.events[TARGET])
        for odd_id, odd in edited["odds"].items():
            odd["byBookmaker"]["betmgm"] = dict(
                odd["byBookmaker"]["fanduel"],
                odds="+145" if odd_id == HOME else "-110", lastUpdatedAt=clock().isoformat(),
            )
        # Exhaust only the board pool. Its local write refusal must still
        # leave SGO evidence and clock advancement in the outer transaction.
        with self.connect() as db:
            board_cap = current_storage_policy.board_sql_usage(db)
        with patch.object(current_storage_policy, "BOARD_SQL_BYTE_CAP", board_cap):
            accepted = self.ingest_page([edited])
        self.assertEqual(self.ingress.metrics["sgo_dashboard_publication"], dict(
            affected=1, queued=1, published=0, expired=0,
        ))
        self.assertEqual(self.last_revaluation["reason"], "native_storage_capacity")
        # BetMGM did not participate in the prior valuation. Checking only
        # revisions already present in that old snapshot would miss the change.
        betmgm = [entry for entry in accepted["inputs"] if entry["book"] == "betmgm"]
        self.assertEqual(len(betmgm), 2)
        self.assertNotIn("betmgm", old["snapshot"]["reference"]["candidate_probabilities"])
        for entry in betmgm:
            self.assertEqual(self.exact_reference(entry["id"])["revision"], entry["revision"])
        blocked = self.snapshot()
        self.assertEqual(blocked["snapshot_id"], old["snapshot_id"])
        self.assertEqual(blocked["snapshot"], old["snapshot"])
        self.assertEqual(blocked["net_ev"], old["net_ev"])
        shown, details = self.read()
        for quote in (shown, details["preview_offer"]):
            self.assertEqual(quote["display"]["posted_odds"], old["snapshot"]["row"]["display"]["posted_odds"])
            self.assertIsNone(quote["display"]["fair_odds"])
            self.assertIsNone(quote["display"]["net_ev"])
            self.assertEqual(quote["calculation"]["reason"], "native_reference_publication_pending")
        self.assertIsNone(details["preview_offer"]["reference"])

        now = clock()
        native = dict(
            original, _record=record, sequence=original["sequence"] + 1,
            source_at=(now - timedelta(seconds=1)).isoformat(), received_at=now.isoformat(),
            valid_until=(now + timedelta(seconds=20)).isoformat(),
        )
        with self.connect() as db:
            self.assertEqual(native_trading.publish(db, {self.target: native}, at=now)["published"], 1)
            reason = db.execute("""SELECT game_link->>'reference_publication_reason' AS reason
                FROM native_trading_offer WHERE id=%s""", (self.target,)).fetchone()["reason"]
            self.assertIsNone(reason)
        recovered = self.snapshot()
        self.assertEqual(recovered["snapshot"]["reference"]["book"], "betmgm")
        self.assertNotEqual(recovered["net_ev"], old["net_ev"])
        quote, details = self.read(now)
        self.assertEqual(details["preview_offer"]["calculation"], quote["calculation"])

        # A known withdrawal still wins over the compact capacity reason.
        edited["odds"][HOME]["byBookmaker"]["betmgm"].update(
            available=False, lastUpdatedAt=clock().isoformat(),
        )
        with patch.object(current_storage_policy, "BOARD_SQL_BYTE_CAP", board_cap):
            self.ingest_page([edited])
        quote, details = self.read()
        self.assertEqual(quote["calculation"]["reason"], "reference_withdrawn")
        self.assertEqual(details["preview_offer"]["calculation"]["reason"], "reference_withdrawn")
        self.assertIsNone(details["preview_offer"]["reference"])

    def test_concurrent_audit_gap_cannot_rollback_a_changed_reference(self):
        from app.storage import receipt_audit
        from app.storage.native_trading_sgo_publication import drain_references

        old = self.snapshot()
        edited = deepcopy(self.events[TARGET])
        edited["odds"][HOME]["byBookmaker"]["fanduel"].update(odds="+120", lastUpdatedAt=clock().isoformat())
        receipt = self.ingest_page([edited], revalue=False)
        with self.connect() as db, db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            db.execute("SELECT pg_advisory_xact_lock(%s)", (native_trading.PUBLICATION_LOCK,))
            # Reproduce the installed conflict. The diagnostic counter changed
            # after the publication transaction took its repeatable snapshot.
            with self.connect() as other:
                receipt_audit.gap(other, "novig", "publication", "storage_capacity", 1)
            with patch.object(receipt_audit, "_has_room", return_value=False):
                result = drain_references(db, at=clock())
            self.assertEqual(result["published"], 1, result)
        head = self.snapshot()
        self.assertNotEqual(head["snapshot_id"], old["snapshot_id"])
        self.assertEqual(head["snapshot"]["book"], old["snapshot"]["book"])
        self.assertEqual(head["snapshot"]["sgo_delivery"]["receipt_sha256"], receipt["receipt_sha256"])
        with self.connect() as db:
            gap = db.execute("""SELECT occurrences FROM receipt_audit_gap
                WHERE source='all' AND boundary='publication' AND reason='concurrent_write'""").fetchone()
            self.assertGreaterEqual(gap["occurrences"], 1)

    def test_supersession_prices_latest_inputs_without_resetting_unserved_heads(self):
        from app.storage.native_trading_sgo_publication import REFERENCE_BATCH, drain_references

        hot = CHURN[0]
        expected = set(self.books[hot])
        self.assertGreater(len(expected), REFERENCE_BATCH)
        changed = deepcopy(self.events[hot])

        def edit(odds):
            changed["odds"][HOME]["byBookmaker"]["fanduel"].update(odds=odds, lastUpdatedAt=clock().isoformat())
            return self.ingest_page([changed], revalue=False)

        def turn(*, rollback=False):
            with self.connect() as db, db.transaction(force_rollback=rollback):
                db.execute("SELECT pg_advisory_xact_lock(%s)", (native_trading.PUBLICATION_LOCK,))
                # Simulate process restart. No in-memory hint or cursor survives.
                return drain_references(db, at=clock())["reference_turn"]

        first = edit("+120")
        lost = turn(rollback=True)
        committed = turn()
        self.assertEqual(lost["heads"], committed["heads"])
        self.assertEqual(len(committed["heads"]), REFERENCE_BATCH)
        unserved = expected - set(committed["heads"])
        newest = edit("+135")
        second = turn()
        self.assertTrue(unserved.issubset(second["heads"]))
        self.assertEqual(stamp(second["oldest_due_at"]), stamp(first["received_at"]))
        self.assertEqual(stamp(second["received_at"]), stamp(newest["received_at"]))
        self.assertGreater(second["queue_age_ms"], second["generation_age_ms"])
        witness = self.snapshot(min(unserved))["snapshot"]
        self.assertEqual(witness["sgo_delivery"]["receipt_sha256"], newest["receipt_sha256"])
        self.assertIn("+135", {p["price_american"] for p in witness["reference"]["prices"]})
        final = turn()
        self.assertTrue(final["completed"])
        self.assertEqual(stamp(final["oldest_due_at"]), stamp(newest["received_at"]))
        self.assertCountEqual(second["heads"] + final["heads"], expected)

    def test_resume_drains_pending_reference_but_requires_new_venue_evidence(self):
        changed = deepcopy(self.events[TARGET])
        changed["odds"][HOME]["byBookmaker"]["fanduel"].update(odds="+120", lastUpdatedAt=clock().isoformat())
        latest = self.ingest_page([changed], revalue=False)
        before = self.snapshot()
        self.trader.last_pruned = self.trader.last_identity_policy_check = clock()
        self.state.write(self.service, paused_sources={"novig"})
        paused = self.trader._write_maintenance()["reference_turn"]
        self.assertFalse(paused["heads"])
        self.assertEqual(paused["paused_venues"], ["novig"])
        # Other maintenance (e.g. identity) can proceed, but the paused
        # generation must not spin in the reference scheduler.
        self.assertNotIn("reference_turn", self.trader._write_maintenance() or {})
        self.assertEqual(before, self.snapshot())
        self.state.write(self.service, paused_sources=set())
        worker = NativeTrading(self.owner, connector=self.connect, now=clock)
        worker.last_pruned = worker.last_identity_policy_check = clock()
        resumed = worker._write_maintenance()["reference_turn"]
        self.assertEqual(resumed["heads"], [self.target])
        self.assertTrue(resumed["completed"])
        self.assertFalse(resumed["paused_venues"])
        # The queued sportsbook update completes without a second SGO read.
        # Resuming the worker cannot confirm a price from before the pause.
        pending = self.snapshot()["snapshot"]
        self.assertEqual(pending["sgo_delivery"]["receipt_sha256"], latest["receipt_sha256"])
        self.assertIn("+120", {q["price_american"] for q in pending["reference"]["prices"]})
        self.assertEqual(pending["book"], before["snapshot"]["book"])
        resumed_at = clock()
        self.assertGreater(stamp(pending["book"]["valid_until"]), resumed_at)
        quote, preview = self.read(resumed_at)
        self.assertEqual(preview["liquidity"]["reason"], "native_book_gap")
        self.assertEqual(quote["revision"], preview["preview_offer"]["revision"])
        for row in (quote, preview["preview_offer"]):
            self.assertEqual(row["book_status"], "needs_recheck")
            self.assertIsNone(row["calculation"]["net_ev_ratio"])

        # Reconfirm only the venue and use the exact pair already committed.
        now = clock()
        refreshed = dict(self.books[TARGET][self.target], sequence=11, source_at=now.isoformat(),
                         received_at=now.isoformat(), valid_until=(now + timedelta(seconds=5)).isoformat())
        self.assertEqual(worker.write({self.target: refreshed}, exact_quote=True)["published"], 1)
        restored = self.snapshot()["snapshot"]
        self.assertEqual(restored["reference"]["prices"], pending["reference"]["prices"])
        quote, preview = self.read()
        self.assertEqual(quote["revision"], restored["row"]["revision"])
        self.assertIsNotNone(quote["calculation"]["net_ev_ratio"])
        self.assertEqual(quote["revision"], preview["preview_offer"]["revision"])
        self.assertEqual(quote["calculation"]["net_ev_ratio"], preview["preview_offer"]["calculation"]["net_ev_ratio"])

    def test_direct_novig_generation_does_not_get_a_second_revision_during_drain(self):
        edited = deepcopy(self.events[TARGET])
        edited["odds"][HOME]["byBookmaker"]["fanduel"].update(odds="+120", lastUpdatedAt=clock().isoformat())
        receipt = self.ingest_page([edited, self.events[CHURN[0]]], revalue=False)
        original = self.books[TARGET][self.target]
        now = clock()
        refreshed = dict(original, sequence=11, source_at=now.isoformat(), received_at=now.isoformat(),
                         valid_until=(now + timedelta(seconds=5)).isoformat())
        result = self.trader.write({self.target: refreshed}, exact_quote=True)
        self.assertEqual(result["published"], 1)
        head = self.snapshot()
        self.assertIn("+120", {q["price_american"] for q in head["snapshot"]["reference"]["prices"]})
        self.assertEqual(head["snapshot"]["book"]["valid_until"], refreshed["valid_until"])
        with self.connect() as db:
            pending = db.execute("""SELECT event_id,revision,after_offer_id FROM native_trading_reference_pending
                WHERE NOT completed AND receipt_sha256=%s""", (receipt["receipt_sha256"],)).fetchall()
            self.assertEqual({p["event_id"] for p in pending}, {TARGET, CHURN[0]})
            self.assertFalse(any(p["after_offer_id"] for p in pending))
            witness = db.execute("""SELECT game_link->>'reference_delivery_revision' revision
                FROM native_trading_offer WHERE id=%s""", (self.target,)).fetchone()
            self.assertEqual(witness["revision"], head["snapshot"]["reference_delivery_revision"])
            self.assertEqual(witness["revision"], next(p["revision"] for p in pending if p["event_id"] == TARGET))
        turns = self.drain_references()
        self.assertEqual(self.snapshot(), head)
        self.assertEqual(sum(t["published"] for t in turns), len(self.books[CHURN[0]]))
        self.assertFalse(any(self.target in t["reference_turn"]["heads"] for t in turns))

    def test_fresh_material_turn_yields_back_to_older_work_across_receipts(self):
        from app.storage.native_trading_sgo_publication import drain_references

        early, late = CHURN
        self.ingest_page([self.events[early], self.events[late]], revalue=False)
        changed = deepcopy(self.events[TARGET])
        changed["odds"][HOME]["byBookmaker"]["fanduel"].update(odds="+120", lastUpdatedAt=clock().isoformat())
        self.ingest_page([changed], revalue=False)
        rotation = dict(changed_events=(TARGET,))

        def turn():
            with self.connect() as db, db.transaction():
                db.execute("SELECT pg_advisory_xact_lock(%s)", (native_trading.PUBLICATION_LOCK,))
                return drain_references(db, at=clock(), rotation=rotation)["reference_turn"]

        first = turn()
        self.assertEqual(first["event_id"], TARGET)
        self.assertTrue(first["material_priority"])
        self.assertEqual(first["heads"], [self.target])
        self.assertGreaterEqual(first["queue_age_ms"], 0)
        self.assertGreaterEqual(first["selection_ms"], 0)
        rotation["changed_events"] = (late,)
        ordinary = turn()
        self.assertFalse(ordinary["material_priority"])
        self.assertEqual(ordinary["event_id"], early)
        self.assertEqual(turn()["event_id"], late)
        self.drain_references()

    def test_multiple_material_events_share_turns_and_use_latest_sql_generation(self):
        from app.collection.native_trading import _merge_changed_events
        from app.storage.native_trading_sgo_publication import drain_references

        early, late = CHURN
        self.ingest_page([self.events[early]], revalue=False)
        changed = [deepcopy(self.events[event]) for event in (TARGET, NATIVE, late)]
        for game in changed:
            game["odds"][HOME]["byBookmaker"]["fanduel"].update(odds="+120", lastUpdatedAt=clock().isoformat())
        self.ingest_page(changed, revalue=False)
        rotation = dict(changed_events=(TARGET, NATIVE, late))
        self.assertCountEqual(self.ingress.metrics["recent_sgo_preparations"][-1]["dashboard_changed_events"],
                              rotation["changed_events"])
        turns = []

        def turn():
            with self.connect() as db, db.transaction():
                db.execute("SELECT pg_advisory_xact_lock(%s)", (native_trading.PUBLICATION_LOCK,))
                result = drain_references(db, at=clock(), rotation=rotation)
            turns.append(result["reference_turn"])

        turn()
        self.assertEqual(rotation.get("changed_events"), (NATIVE, late))
        # Another receipt supersedes a waiting event while the next ordinary
        # turn is owed. Its generation comes from SQL, never the wake hint.
        changed[1]["odds"][HOME]["byBookmaker"]["fanduel"].update(odds="+125", lastUpdatedAt=clock().isoformat())
        newest = self.ingest_page([changed[1]], revalue=False)
        rotation["changed_events"] = _merge_changed_events(
            rotation["changed_events"], self.ingress.metrics["recent_sgo_preparations"][-1]["dashboard_changed_events"])
        self.assertEqual(rotation["changed_events"], (NATIVE, late))
        turn()
        self.assertEqual(rotation["changed_events"], (NATIVE, late))
        turn()
        self.assertEqual(rotation["changed_events"], (late,))
        turn()
        self.assertEqual([(t["event_id"], t["material_priority"]) for t in turns],
                         [(TARGET, True), (early, False), (NATIVE, True), (late, False)])
        self.assertNotEqual(turns[0]["generation"], turns[2]["generation"])
        native_id, = self.books[NATIVE]
        self.assertEqual(self.snapshot(native_id)["snapshot"]["sgo_delivery"]["receipt_sha256"],
                         newest["receipt_sha256"])
        self.assertFalse(rotation.get("changed_events"))
        self.drain_references()
        if report := os.environ.get("PREDICT_CI_REPORT_ROOT"):
            Path(report, "sgo-material-rotation.json").write_text(json.dumps(turns, indent=2) + "\n")

    async def test_foreground_exact_heads_jump_queued_games_then_yield_to_ordinary_and_material_work(self):
        from contextlib import contextmanager
        from app.dashboard.visible_offers import VisibleOffers

        early, late = CHURN
        changed = [deepcopy(self.events[event]) for event in (TARGET, late)]
        for game in changed:
            game["odds"][HOME]["byBookmaker"]["fanduel"].update(odds="+120", lastUpdatedAt=clock().isoformat())
        receipt = self.ingest_page([*changed, self.events[early]], revalue=False)
        trader = self.trader
        trader.last_pruned = trader.last_identity_policy_check = clock()
        trader.changed_reference_events = (TARGET, late)
        trader.maintenance_work.clear()
        locked, *_, current, visible = sorted(self.books[late])
        before = self.snapshot(visible)
        now = clock()
        book = dict(self.books[late][current], sequence=11, source_at=now.isoformat(), received_at=now.isoformat(),
                    valid_until=(now + timedelta(seconds=5)).isoformat())
        self.assertEqual(trader.write({current: book}, exact_quote=True)["published"], 1)
        direct = self.snapshot(current)
        tasks = [asyncio.create_task(trader.listen_views())]
        try:
            await asyncio.wait_for(trader.view_ready.wait(), 3)
            attempts = []

            @contextmanager
            def connector():
                with self.connect() as db, db.transaction():
                    attempts.append(len(attempts))
                    yield db
                    if len(attempts) == 1:
                        # The real pg_notify has executed, but PostgreSQL
                        # must discard it on rollback before the retry.
                        raise TimeoutError("injected transaction failure")

            demand = VisibleOffers(connector)
            ids = [current, visible, "0" * 64]
            with patch("app.dashboard.visible_offers.monotonic", return_value=0) as tick:
                self.assertFalse(await demand.note(ids))
                self.assertFalse(trader.maintenance_work.is_set())
                tick.return_value = 3
                self.assertTrue(await demand.note(ids))
                self.assertTrue(await demand.note(ids))
                self.assertEqual(len(attempts), 2)
            await asyncio.wait_for(trader.maintenance_work.wait(), 3)
            self.assertEqual(trader.visible_offers(), tuple(ids))
            with self.connect() as holder, holder.transaction():
                # A lock on an unrelated market in the same game must not
                # hold up the foreground selection beyond the first batch.
                other = self.books[late][locked]
                holder.execute("SELECT pg_advisory_xact_lock(%s,hashtext(%s))",
                    (native_trading.EXACT_MARKET_LOCK, other["event_id"] + "|" + other["market_id"]))
                tasks.append(asyncio.create_task(trader.maintain_publication()))
                async with asyncio.timeout(8):
                    while True:
                        await asyncio.sleep(.01)
                        turns = trader.progress["workers"]["native_publication_maintenance"].get("reference_turns", [])
                        if len(turns) >= 3:
                            break
                first, ordinary, material = turns[:3]
                self.assertEqual([t["event_id"] for t in turns[:3]], [late, early, TARGET])
                self.assertTrue(first["visible_priority"])
                self.assertEqual(first["heads"], [visible])
                self.assertEqual(first["published"], 1)
                self.assertFalse(ordinary["visible_priority"] or ordinary["material_priority"])
                self.assertTrue(material["material_priority"])
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.assertFalse(trader.view_ready.is_set())
        after = self.snapshot(visible)
        self.assertNotEqual(after["snapshot_id"], before["snapshot_id"])
        self.assertEqual(after["snapshot"]["book"], before["snapshot"]["book"])
        self.assertEqual(after["snapshot"]["sgo_delivery"]["receipt_sha256"], receipt["receipt_sha256"])
        self.drain_references()
        self.assertEqual(self.snapshot(current), direct)
        self.assertEqual(self.snapshot(visible), after)
        if report := os.environ.get("PREDICT_CI_REPORT_ROOT"):
            Path(report, "sgo-foreground-turns.json").write_text(json.dumps(turns, indent=2) + "\n")

    def test_advance_visible_before_stacked_obligations_then_repay_in_order(self):
        from app.storage.native_trading_sgo_publication import queue_identity

        early, late = CHURN
        self.ingest_page(self.events.values(), revalue=False)
        trader = self.trader
        trader.last_identity_policy_check = clock()
        trader.reference_turns_since_identity = 8
        with self.connect() as db:
            queue_identity(db, TARGET, kind="schedule_identity", observed_at=clock(), revision="b"*64)
        rotation = trader.reference_rotation
        rotation.update(resume=NATIVE, visible_offers=(self.target,), foreground_requested=True,
                        changed_events=(late, TARGET))
        self.ingress.sgo_monitor_admission_idle.clear()
        self.assertIs(trader._write_maintenance(), False)
        self.ingress.sgo_monitor_admission_idle.set()
        first = trader._write_maintenance()["reference_turn"]
        self.assertEqual(first["heads"], [self.target])
        self.assertTrue(first["foreground_advance"] and first["completed"])
        self.assertEqual(rotation["resume"], NATIVE)
        self.assertEqual(rotation["changed_events"], (late,))
        # Even continuous new views cannot take a second turn before
        # prune, identity, the earlier rotation and a material event.
        rotation["visible_offers"] = tuple(self.books[NATIVE])
        for kind in ("prune", "identity"):
            trader._write_maintenance()
            self.assertEqual(trader.maintenance_operation, kind)
        ordinary = trader._write_maintenance()["reference_turn"]
        self.assertEqual(ordinary["event_id"], early)
        self.assertFalse(ordinary["visible_priority"] or ordinary["material_priority"])
        material = trader._write_maintenance()["reference_turn"]
        self.assertTrue(material["material_priority"])
        self.assertEqual(material["event_id"], late)
        self.assertFalse(material["completed"])
        self.drain_references()

    def test_deferred_foreground_yields_and_retry_can_only_publish_the_latest_generation(self):
        from app.storage.native_trading_sgo_publication import drain_references

        early, late = CHURN
        edited = deepcopy(self.events[late])
        edited["odds"][HOME]["byBookmaker"]["fanduel"].update(odds="+120", lastUpdatedAt=clock().isoformat())
        self.ingest_page([edited, self.events[early], self.events[TARGET]], revalue=False)
        head = max(self.books[late])
        rotation = dict(visible_offers=(head,), changed_events=(TARGET, late))

        def turn():
            with self.connect() as db, db.transaction():
                db.execute("SELECT pg_advisory_xact_lock(%s)", (native_trading.PUBLICATION_LOCK,))
                return drain_references(db, at=clock(), rotation=rotation)["reference_turn"]

        with self.connect() as holder, holder.transaction():
            book = self.books[late][head]
            holder.execute("SELECT pg_advisory_xact_lock(%s,hashtext(%s))",
                (native_trading.EXACT_MARKET_LOCK, book["event_id"] + "|" + book["market_id"]))
            failed = turn()
            self.assertEqual(failed["disposition"], "native_market_busy")
            self.assertEqual(failed["heads"], [head])
            self.assertEqual(failed["cursor_before"], failed["cursor_after"])
            self.assertEqual(turn()["event_id"], early)
            self.assertEqual(turn()["event_id"], TARGET)
            edited["odds"][HOME]["byBookmaker"]["fanduel"].update(odds="+135", lastUpdatedAt=clock().isoformat())
            newer = self.ingest_page([edited], revalue=False)
        # The ordinary turn can itself reach the game. No stale generation
        # or blocked-head hint can be used to value the fresh selection.
        turn()
        retried = turn()
        self.assertEqual(retried["heads"], [head])
        self.assertNotEqual(retried["generation"], failed["generation"])
        self.assertEqual(self.snapshot(head)["snapshot"]["sgo_delivery"]["receipt_sha256"], newer["receipt_sha256"])
        self.drain_references()

    def test_two_locked_foreground_games_cannot_starve_a_third_view(self):
        from app.storage.native_trading_sgo_publication import drain_references

        self.ingest_page(self.events.values(), revalue=False)
        early, late = CHURN
        first, = self.books[NATIVE]
        tail = max(self.books[late])
        rotation = dict(visible_offers=(first, self.target, tail))

        def turn():
            with self.connect() as db, db.transaction():
                db.execute("SELECT pg_advisory_xact_lock(%s)", (native_trading.PUBLICATION_LOCK,))
                return drain_references(db, at=clock(), rotation=rotation)["reference_turn"]

        with self.connect() as holder, holder.transaction():
            for book in (self.books[NATIVE][first], self.books[TARGET][self.target]):
                holder.execute("SELECT pg_advisory_xact_lock(%s,hashtext(%s))",
                    (native_trading.EXACT_MARKET_LOCK, book["event_id"] + "|" + book["market_id"]))
            turns = [turn() for _ in range(5)]
            self.assertEqual([t["event_id"] for t in turns], [NATIVE, early, TARGET, late, late])
            self.assertEqual([t["disposition"] for t in turns[::2]],
                             ["native_market_busy", "native_market_busy", "published"])
            self.assertEqual(turns[-1]["heads"], [tail])
            self.assertTrue(turns[-1]["visible_priority"])
        self.drain_references()

    def test_stale_foreground_snapshot_cannot_replace_independent_novig_commit(self):
        from app.storage.native_trading_sgo_publication import drain_references

        changed = deepcopy(self.events[TARGET])
        changed["odds"][HOME]["byBookmaker"]["fanduel"].update(odds="+120", lastUpdatedAt=clock().isoformat())
        self.ingest_page([changed, self.events[CHURN[0]]], revalue=False)
        rotation = dict(visible_offers=(self.target,))
        with self.connect() as db, db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            db.execute("SELECT pg_advisory_xact_lock(%s)", (native_trading.PUBLICATION_LOCK,))
            # The exact book can publish after the maintenance snapshot
            # but before maintenance acquires the per-market lock.
            now = clock()
            fresh = dict(self.books[TARGET][self.target], sequence=11, source_at=now.isoformat(),
                         received_at=now.isoformat(), valid_until=(now + timedelta(seconds=5)).isoformat())
            self.assertEqual(self.trader.write({self.target: fresh}, exact_quote=True)["published"], 1)
            direct = self.snapshot()
            stale = drain_references(db, at=clock(), rotation=rotation)["reference_turn"]
            self.assertEqual(stale["disposition"], "native_reference_publication_busy")
            self.assertEqual(stale["sqlstate"], "40001")
            self.assertEqual(stale["cursor_after"], "")
        with self.connect() as db, db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(%s)", (native_trading.PUBLICATION_LOCK,))
            next_turn = drain_references(db, at=clock(), rotation=rotation)["reference_turn"]
            self.assertEqual(next_turn["event_id"], CHURN[0])
            self.assertEqual(next_turn["disposition"], "published")
        self.drain_references()
        self.assertEqual(self.snapshot(), direct)
        if report := os.environ.get("PREDICT_CI_REPORT_ROOT"):
            Path(report, "sgo-foreground-serialization.json").write_text(
                json.dumps([stale, next_turn], indent=2) + "\n")

    def test_locked_market_yields_to_other_event_and_head_across_generation_change(self):
        from app.storage.native_trading_sgo_publication import drain_references

        event = CHURN[0]
        edited = deepcopy(self.events[event])
        edited["odds"][HOME]["byBookmaker"]["fanduel"].update(
            odds="+120", lastUpdatedAt=clock().isoformat())
        self.ingest_page([edited, self.events[TARGET]], revalue=False)
        rotation, turns = {}, []

        def turn():
            with self.connect() as db, db.transaction():
                db.execute("SELECT pg_advisory_xact_lock(%s)", (native_trading.PUBLICATION_LOCK,))
                result = drain_references(db, at=clock(), rotation=rotation)
            turns.append(result["reference_turn"])
            return turns[-1]

        blocked_id = min(self.books[event])
        book = self.books[event][blocked_id]
        with self.connect() as holder, holder.transaction():
            locked = holder.execute("SELECT pg_backend_pid() pid,pg_advisory_xact_lock(%s,hashtext(%s))",
                (native_trading.EXACT_MARKET_LOCK, book["event_id"] + "|" + book["market_id"])).fetchone()
            failed = turn()
            self.assertEqual(failed["disposition"], "native_market_busy")
            self.assertEqual(failed["holder"]["pid"], locked["pid"])
            self.assertEqual(failed["blocked_head"], blocked_id)
            self.assertEqual(failed["cursor_before"], failed["cursor_after"])
            other = turn()
            self.assertEqual(other["event_id"], TARGET)
            self.assertEqual(other["disposition"], "published")
            sibling = turn()
            self.assertEqual(sibling["event_id"], event)
            self.assertNotIn(blocked_id, sibling["heads"])
            self.assertEqual(sibling["disposition"], "published")
        # Restart loses the retry hint, never the missing head below the cursor.
        self.drain_references()
        self.assertEqual(self.snapshot(blocked_id)["snapshot"]["reference_delivery_revision"], failed["generation"])
        edited["odds"][HOME]["byBookmaker"]["fanduel"].update(
            odds="+135", lastUpdatedAt=clock().isoformat())
        self.ingest_page([edited], revalue=False)
        newer = turn()
        self.assertNotEqual(newer["generation"], failed["generation"])
        self.assertEqual(newer["cursor_before"], "")
        self.drain_references()
        self.assertEqual(self.snapshot(blocked_id)["snapshot"]["reference_delivery_revision"], newer["generation"])
        if report := os.environ.get("PREDICT_CI_REPORT_ROOT"):
            Path(report, "sgo-reference-contention.json").write_text(json.dumps(turns, indent=2) + "\n")

    def test_completed_generation_with_a_late_insert_recovers_during_continuous_other_work(self):
        from app.storage.native_trading_sgo_publication import RECONCILE_INTERVAL, drain_references, queue_page

        # Recreate the durable state left by the independent first-insert
        # race. A separate two-session test exercises the commit ordering.
        rotation = {}
        with self.connect() as db:
            db.execute("UPDATE native_trading_offer SET game_link=game_link-'reference_delivery_revision' "
                       "WHERE id=%s", (self.target,))
            for index in range(RECONCILE_INTERVAL + 1):
                with db.transaction():
                    db.execute("SELECT pg_advisory_xact_lock(%s)", (native_trading.PUBLICATION_LOCK,))
                    queue_page(db, [dict(event_id=CHURN[0], material=True)], received_at=clock(),
                               receipt_sha256=f"{index:064x}")
                    turn = drain_references(db, at=clock(), rotation=rotation)["reference_turn"]
                if self.target in turn["heads"]:
                    break
            else:
                self.fail("Recovery depended on an idle queue")
            self.assertTrue(turn["completed"])
            self.assertEqual(turn["event_id"], TARGET)

    def test_market_lock_during_continuous_receipts_does_not_repeat_one_sibling(self):
        from app.storage.native_trading_sgo_publication import drain_references

        event = CHURN[0]
        blocked_id = min(self.books[event])
        book = self.books[event][blocked_id]
        changed = deepcopy(self.events[event])
        rotation, served = {}, set()
        with self.connect() as holder, holder.transaction(), self.connect() as db:
            holder.execute("SELECT pg_advisory_xact_lock(%s,hashtext(%s))",
                           (native_trading.EXACT_MARKET_LOCK, book["event_id"] + "|" + book["market_id"]))
            for i in range(6):
                changed["odds"][HOME]["byBookmaker"]["fanduel"].update(
                    odds=f"+{120+i}", lastUpdatedAt=clock().isoformat())
                receipt = self.ingest_page([changed], revalue=False)
                with db.transaction():
                    db.execute("SELECT pg_advisory_xact_lock(%s)", (native_trading.PUBLICATION_LOCK,))
                    turn = drain_references(db, at=clock(), rotation=rotation)["reference_turn"]
                if turn["disposition"] == "native_market_busy":
                    self.assertEqual(turn["blocked_head"], blocked_id)
                else:
                    self.assertEqual(turn["disposition"], "published")
                    self.assertNotIn(blocked_id, turn["heads"])
                    served.update(turn["heads"])
                    snapshot = self.snapshot(turn["heads"][0])["snapshot"]
                    self.assertEqual(snapshot["sgo_delivery"]["receipt_sha256"], receipt["receipt_sha256"])
        self.assertGreaterEqual(len(served), 3)
        self.drain_references()
        self.assertEqual(self.snapshot(blocked_id)["snapshot"]["sgo_delivery"]["receipt_sha256"],
                         receipt["receipt_sha256"])

    def test_reference_order_ignores_execution_deadlines_and_yields_if_locked(self):
        from app.storage.native_trading_sgo_publication import REFERENCE_BATCH, drain_references

        at = clock()
        with self.connect() as db:
            source = db.execute("""SELECT facts FROM current_event
                WHERE provider='sportsgameodds' AND native_event_id=%s""", (TARGET,)).fetchone()["facts"]
            books = {}
            for index in range(REFERENCE_BATCH + 1):
                book = self.exact_book(source, f"main-{index}", at=at)
                book["_record"]["comparison_source_metadata"]["alternate"] = False
                book["valid_until"] = (at + timedelta(seconds=1)).isoformat()
                books[contract_id(book["_record"])] = book
            # All have the same lifecycle. Only the last ID is executable.
            # It must not displace an older observation from the first batch.
            first, live = min(books), max(books)
            books[live]["valid_until"] = (at + timedelta(seconds=5)).isoformat()
            self.assertEqual(native_trading.publish(db, books, at=at)["published"], len(books))
        self.ingest_page([self.events[TARGET]], received=at, revalue=False)
        rotation = {}

        def turn():
            with self.connect() as db, db.transaction():
                db.execute("SELECT pg_advisory_xact_lock(%s)", (native_trading.PUBLICATION_LOCK,))
                return drain_references(db, at=at+timedelta(seconds=2), rotation=rotation)["reference_turn"]

        with self.connect() as holder, holder.transaction():
            holder.execute("SELECT pg_advisory_xact_lock(%s,hashtext(%s))",
                (native_trading.EXACT_MARKET_LOCK, books[first]["event_id"] + "|" + books[first]["market_id"]))
            blocked = turn()
            self.assertEqual(blocked["heads"], sorted(books)[:REFERENCE_BATCH])
            self.assertEqual(blocked["disposition"], "native_market_busy")
            sibling = turn()
            self.assertEqual(sibling["disposition"], "published")
            self.assertNotIn(first, sibling["heads"])
        self.assertEqual(turn()["heads"][0], first)
        self.drain_references(at=at+timedelta(seconds=2))

    def test_partial_native_write_rolls_back_to_savepoint_and_keeps_sgo_receipt(self):
        old = self.snapshot()
        edited = deepcopy(self.events[TARGET])
        edited["odds"][HOME]["byBookmaker"]["fanduel"].update(
            odds="+120", lastUpdatedAt=clock().isoformat(),
        )
        publish = native_trading.publish

        def defer_after_write(db, observations, **kwargs):
            outcome = publish(db, observations, **kwargs)
            self.assertLessEqual(outcome["published"], 2)
            self.assertEqual(self.snapshot(), old)
            return dict(state="deferred", reason="native_snapshot_capacity", published=1)

        with patch.object(native_trading, "publish", defer_after_write):
            receipt = self.ingest_page([edited])
        self.assertEqual(self.ingress.metrics["sgo_dashboard_publication"]["published"], 0)
        with self.connect() as db:
            inserted = db.execute("""SELECT count(*) n FROM native_trading_snapshot
                WHERE payload#>>'{sgo_delivery,receipt_sha256}'=%s""", (receipt["receipt_sha256"],)).fetchone()["n"]
            self.assertEqual(inserted, 0)
            current_frame = db.execute("""SELECT facts->>'receipt_sha256' receipt
                FROM current_sgo_event_frame WHERE event_id=%s""", (TARGET,)).fetchone()["receipt"]
            self.assertEqual(current_frame, receipt["receipt_sha256"])
        self.assertEqual(self.snapshot()["snapshot"], old["snapshot"])
        self.assertEqual(self.snapshot()["net_ev"], old["net_ev"])
        shown, details = self.read()
        self.assertEqual(shown["calculation"]["reason"], "native_reference_publication_pending")
        self.assertEqual(details["preview_offer"]["calculation"]["reason"], "native_reference_publication_pending")
        exact = next(item for item in receipt["inputs"] if item["book"] == "fanduel"
                     and self.exact_reference(item["id"])["facts"]["price_american"] == "+120")
        self.assertEqual(self.exact_reference(exact["id"])["revision"], exact["revision"])

    def test_optional_snapshot_disk_error_keeps_paid_reference_and_other_offers(self):
        from app.storage.native_trading_dashboard import current_offers

        old = self.snapshot()
        unrelated_id, = self.books[NATIVE]
        unrelated = self.snapshot(unrelated_id)
        edited = deepcopy(self.events[TARGET])
        edited["odds"][HOME]["byBookmaker"]["fanduel"].update(
            odds="+120", lastUpdatedAt=clock().isoformat(),
        )
        publish = native_trading.publish

        def exhaust_snapshot_storage(db, observations, **kwargs):
            result = publish(db, observations, **kwargs)
            self.assertEqual(result["published"], 1)
            # Abort the savepoint as PostgreSQL would on a failed snapshot write.
            db.execute("DO $$ BEGIN RAISE EXCEPTION 'fixture disk full' USING ERRCODE = '53100'; END $$")

        with patch.object(native_trading, "publish", exhaust_snapshot_storage):
            receipt = self.ingest_page([edited])
        exact = next(item for item in receipt["inputs"] if item["book"] == "fanduel"
                     and self.exact_reference(item["id"])["facts"]["price_american"] == "+120")
        self.assertEqual(self.exact_reference(exact["id"])["revision"], exact["revision"])
        self.assertEqual(self.snapshot()["snapshot"], old["snapshot"])
        with self.connect() as db:
            self.assertEqual(db.execute("""SELECT facts->>'receipt_sha256' receipt
                FROM current_sgo_event_frame WHERE event_id=%s""", (TARGET,)).fetchone()["receipt"],
                receipt["receipt_sha256"])
            self.assertIsNone(db.execute("""SELECT id FROM native_trading_snapshot
                WHERE payload#>>'{sgo_delivery,receipt_sha256}'=%s""", (receipt["receipt_sha256"],)).fetchone())
            marks = {row["quote"]["id"]: row
                     for row in current_offers(db, at=clock(), ids=[self.target, unrelated_id])}
        self.assertIsNone(marks[self.target]["reference"])
        self.assertEqual(marks[self.target]["quote"]["calculation"]["reason"], "native_reference_publication_pending")
        self.assertEqual(marks[unrelated_id]["quote"]["calculation"], unrelated["snapshot"]["dashboard_calculation"])

    def test_distant_sportsbook_alternate_reaches_both_exchanges_once_after_complete_pairs(self):
        target = deepcopy(self.events[TARGET])
        target["eventID"] = "distant-target"
        target["status"]["startsAt"] = (clock() + timedelta(hours=8)).isoformat()
        self.ingest_page([target])
        offers = {}
        with self.connect() as db:
            source = db.execute("""SELECT facts FROM current_event
                WHERE native_event_id='distant-target' AND provider='sportsgameodds'""").fetchone()["facts"]
            for venue, model, rate in (("kalshi", "kalshi_direct_taker_order", ".07"),
                                       ("polymarket_us", "polymarket_us_standard_taker_bound", ".11")):
                book = self.exact_book(source, venue, at=clock(), line="-2.5")
                row = book["_record"]
                row["event"].update(provider=venue, id=f"{venue}-event")
                row["quote"]["venue"] = venue
                row["quote"]["source"].update(provider=venue, native_event_id=row["event"]["id"])
                row["comparison_source_metadata"]["alternate"] = venue != "polymarket_us"
                book.update(venue=venue, event_id=row["event"]["id"], payout_usd="1", quantity_increment=".01",
                            price_bands=[[".01", ".99", ".01"]],
                            fee=dict(model=model, coefficient=rate, schedule_revision="reviewed-fixture"))
                book["contract"].update(expected(row))
                book["contract"]["settlement"].update(shortened_game="void", forfeit="void", void="refund")
                offers[contract_id(row)] = book
            self.assertEqual(native_trading.publish(db, offers, at=clock())["published"], 2)

        def ranked_groups():
            with self.connect() as db:
                at = clock()
                board = native_trading.dashboard(db, at=at, until=at + native_trading.HORIZON, view="ranked")
                return [row for row in board["rows"] if row["id"] in offers]

        def coverage(reason, *, no_frame=False):
            from app.dashboard.dashboard_snapshot import DashboardSnapshot, DEFAULT_VIEW

            with self.connect() as db, db.transaction(force_rollback=True):
                if no_frame:
                    db.execute("DELETE FROM sgo_event_evidence WHERE kind='frame' AND event_id='distant-target'")
                at = clock()
                board = native_trading.dashboard(db, at=at, until=at + native_trading.HORIZON,
                                                  view="upcoming", worktable=True, snapshot_cache={})
                board["rows"] = [row for row in board["rows"] if row["id"] in offers]
                selected = DashboardSnapshot(dict(board, read_at=at.isoformat())).select(None, None, None, **DEFAULT_VIEW)
                counts = selected["valuation_coverage"]
                self.assertEqual(selected["stored_offers"], 2)
                self.assertEqual(counts["rank_exclusions"], {reason: 2} if reason else {})
                self.assertEqual(counts["priced_with_ev"], 0 if reason else 2)

        self.assertEqual(ranked_groups(), [])
        coverage("waiting", no_frame=True)
        coverage("line")
        for name in ("fanduel", "draftkings"):
            target["odds"][HOME]["byBookmaker"][name]["altLines"] = [
                dict(odds="-110", spread="-2.5", available=True, lastUpdatedAt=clock().isoformat())]
        self.ingest_page([target])
        coverage("opposite")
        for market in target["odds"].values():
            home = market["sideID"] == "home"
            for name in ("fanduel", "draftkings"):
                if not home and name == "draftkings":
                    continue
                market["byBookmaker"][name]["altLines"] = [dict(
                    odds="-110", spread="-2.5" if home else "2.5", available=True, lastUpdatedAt=clock().isoformat())]
        self.ingest_page([target])
        self.assertEqual(ranked_groups(), [])
        coverage("trusted_books")
        for oid in offers:
            self.assertEqual(self.snapshot(oid)["snapshot"]["reference_reason"], "reference_two_trusted_books_required")
        target["odds"]["points-away-game-sp-away"]["byBookmaker"]["draftkings"]["altLines"] = [
            dict(odds="-110", spread="2.5", available=True, lastUpdatedAt=clock().isoformat())]
        self.ingest_page([target], revalue=False)
        coverage("processing")
        self.drain_references()
        coverage(None)
        group, = ranked_groups()
        members = [group, *group["other_quotes"]]
        self.assertCountEqual([row["id"] for row in members], offers)
        for row in members:
            saved = self.snapshot(row["id"])["snapshot"]
            self.assertEqual(row["calculation"]["net_ev_ratio"], saved["row"]["calculation"]["net_ev_ratio"])
            self.assertEqual(saved["reference"]["trusted_book_count"], 2)
            self.assertEqual(saved["reference"]["probability"], "0.5")
            self.assertEqual(saved["row"]["line_role"], "main" if row["venue"] == "polymarket_us" else "alternate")

    async def test_reference_delivery_preserves_exact_spread_sides_and_alternate_book(self):
        at = clock()
        with self.connect() as db:
            source = db.execute(
                "SELECT facts FROM current_event WHERE native_event_id=%s AND provider='sportsgameodds'",
                (TARGET,),
            ).fetchone()["facts"]
            away = self.exact_book(source, "away", at=at, side="away", line="1.5")
            alternate = self.exact_book(source, "alternate", at=at, line="-2.5")
            offered = {contract_id(book["_record"]): book for book in (away, alternate)}
            native_trading.publish(db, offered, at=at)
        away_id, alt_id = offered
        prior = self.snapshot(alt_id)
        edited = deepcopy(self.events[TARGET])
        edited["odds"][HOME]["byBookmaker"]["fanduel"].update(odds="+120", lastUpdatedAt=clock().isoformat())
        receipt = self.ingest_page([edited])
        self.assertEqual(receipt["scheduled_offers"], 2)
        self.assertEqual(self.snapshot(away_id)["snapshot"]["sgo_delivery"]["receipt_sha256"], receipt["receipt_sha256"])
        self.assertEqual(self.snapshot(alt_id)["snapshot"], prior["snapshot"])

    async def test_new_line_cannot_erase_an_outstanding_pair_or_claim_its_receipt(self):
        from app.storage.native_trading_sgo_publication import queue_page

        edited = deepcopy(self.events[TARGET])
        edited["odds"][HOME]["byBookmaker"]["fanduel"].update(odds="+120", lastUpdatedAt=clock().isoformat())
        first = self.ingest_page([edited], revalue=False)
        # Independent later lines in the same event move the event fence.
        # The outstanding -1.5 calculation still belongs to the earlier page.
        with self.connect() as db:
            for line in ("-5/2", "-7/2"):
                queue_page(db, [dict(event_id=TARGET, material=True, family="spread", line=line)],
                           received_at=clock(), receipt_sha256="a" * 64, receipt_id="sgo:unrelated")
        turns = self.drain_references()
        self.assertEqual(self.last_revaluation_published, 1)
        self.assertEqual(stamp(turns[-1]["reference_turn"]["oldest_due_at"]), stamp(first["received_at"]))
        current = self.snapshot()["snapshot"]
        trigger = current["sgo_delivery"]
        self.assertEqual(trigger["receipt_sha256"], first["receipt_sha256"])
        self.assertEqual(stamp(trigger["received_at"]), stamp(first["received_at"]))
        self.assertTrue(trigger["inputs"])
        self.assertEqual(current["reference"]["probability"], "105/226")
        self.assertEqual(current["dashboard_calculation"]["net_ev_ratio"], "97/113")

    async def test_representative_fanout_commits_in_bounded_turns_with_concurrent_prepared_read_and_native_write(self):
        from app.dashboard.research_api import CatalogReads, _dashboard_packet

        at = clock()
        with self.connect() as db:
            source = db.execute(
                "SELECT facts FROM current_event WHERE native_event_id=%s AND provider='sportsgameodds'",
                (TARGET,),
            ).fetchone()["facts"]
            for start in range(0, 395, WRITE_BATCH):
                books = [self.exact_book(source, f"fanout-{number}", at=at)
                         for number in range(start, min(395, start + WRITE_BATCH))]
                result = native_trading.publish(db, {contract_id(book["_record"]): book for book in books}, at=at)
                self.assertEqual(result["published"], len(books))
        edited = deepcopy(self.events[TARGET])
        edited["odds"][HOME]["byBookmaker"]["fanduel"].update(odds="+120", lastUpdatedAt=clock().isoformat())
        exact_before = self.snapshot()
        contacted, release = Event(), Event()
        reader_timing = {}

        def interleave(db, observations, **kwargs):
            if kwargs.get("reference_only"):
                contacted.set()
                if not release.wait(4):
                    raise TimeoutError(f"concurrent reader did not release publication fixture: {reader_timing}")
            return publish(db, observations, **kwargs)

        def read_prepared():
            started = monotonic()
            board = _dashboard_packet(
                self.connect, dict(sport=None, family=None, venue=None),
                dict(view="upcoming", live_projection=True, pins=[self.target]),
                timings={}, focused=True,
            )
            quote, = board["tracked_offers"]
            reader_timing["dashboard_s"] = monotonic() - started
            query = {key: quote[key] for key in ("market_id", "pull_id", "revision")}
            started = monotonic()
            preview = CatalogReads(self.connect).market(dict(query, offer_id=self.target, amount="25"))
            reader_timing["preview_s"] = monotonic() - started
            return quote, preview["preview_offer"]

        publish = native_trading.publish
        new_native = {key: dict(book, sequence=11, source_at=clock().isoformat(), received_at=clock().isoformat())
                      for key, book in self.books[NATIVE].items()}
        start = monotonic()
        with patch.object(native_trading, "publish", interleave):
            writer = asyncio.create_task(asyncio.to_thread(self.ingest_page, [edited]))
            try:
                self.assertTrue(await asyncio.to_thread(contacted.wait, 4))
                native = asyncio.create_task(asyncio.to_thread(self.trader.write, new_native))
                visible, details = await asyncio.to_thread(read_prepared)
                self.assertEqual(visible["revision"], exact_before["snapshot_id"])
                self.assertEqual(details["revision"], exact_before["snapshot_id"])
            finally:
                release.set()
            receipt = await asyncio.wait_for(writer, timeout=60)
            competing = await asyncio.wait_for(native, timeout=60)
        duration = monotonic() - start
        self.assertLess(receipt["receipt_to_commit_s"], 5)
        self.assertEqual(receipt["scheduled_offers"], 396)
        self.assertEqual(competing["published"], 1)
        with self.connect() as db:
            n = db.execute("""SELECT count(*) n,min(o.published_at) first,max(o.published_at) last
                FROM native_trading_offer o JOIN native_trading_snapshot s ON s.id=o.snapshot_id
                WHERE s.payload#>>'{sgo_delivery,receipt_sha256}'=%s""", (receipt["receipt_sha256"],)).fetchone()
        self.assertEqual(n["n"], 396)
        self.assertLess(n["first"], n["last"])
        if report := os.environ.get("PREDICT_CI_REPORT_ROOT"):
            Path(report, "sgo-deferred-fanout.json").write_text(
                json.dumps(dict(duration_s=duration, reader_timing=reader_timing,
                                offers=n["n"], receipt=receipt), indent=2) + chr(10))
