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
        preparation = self.ingress.metrics["recent_sgo_preparations"][-1]
        committed_at = preparation["sql_committed_at"]
        return dict(received_at=received.isoformat(), admitted_at=admitted_at.isoformat(),
                    committed_at=committed_at, receipt_to_commit_s=seconds(received, committed_at),
                    receipt_to_admission_s=seconds(received, admitted_at), receipt_sha256=parsed.receipt_sha256,
                    scheduled_offers=preparation["dashboard_offers"],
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

    def read(self, at=None):
        at = at or clock()
        with self.connect() as db:
            board = native_trading.dashboard(
                db, at=at, until=at + native_trading.HORIZON, live_projection=True, focused=True,
                view="upcoming", pins=[self.target],
            )
            quote, = board["tracked_offers"]
            query = {key: quote[key] for key in ("market_id", "pull_id", "revision")}
            follow = native_trading.detail(db, dict(query, offer_id=self.target, amount="25"),
                                           at=at, stake="25", follow=True)
        return quote, follow

    def test_confirmation_preserves_original_price_clock_then_change_and_withdrawal_commit(self):
        initial = self.snapshot()
        first, first_follow = self.read()
        self.assertEqual(first["calculation"], initial["snapshot"]["dashboard_calculation"])
        self.assertEqual(first["calculation"], first_follow["preview_offer"]["calculation"])
        edited = deepcopy(self.events[TARGET])
        for odd in edited["odds"].values():
            for price in odd["byBookmaker"].values():
                price["lastUpdatedAt"] = clock().isoformat()
        confirmed = self.ingest_page([edited])
        quote, result = self.read()
        self.assertEqual(confirmed["scheduled_offers"], 0)
        self.assertEqual(quote["revision"], initial["snapshot_id"])
        self.assertEqual(quote["reference_as_of"], first["reference_as_of"])
        self.assertEqual(quote["reference_checked_at"], confirmed["received_at"])
        self.assertEqual(quote["reference_checked_at"], result["preview_offer"]["reference_checked_at"])
        self.assertEqual(result["preview_offer"]["calculation"], first_follow["preview_offer"]["calculation"])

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
            shown, followed = self.read()
            self.assertEqual(shown["revision"], after["snapshot_id"])
            self.assertEqual(followed["preview_offer"]["revision"], shown["revision"])
            self.assertEqual(shown["display"]["posted_odds"], first["display"]["posted_odds"])
            if withdrawal:
                self.assertIsNone(after["net_ev"])
                self.assertIsNone(after["snapshot"]["reference"])
                self.assertEqual(shown["calculation"]["reason"], "reference_two_trusted_books_required")
                self.assertEqual(followed["preview_offer"]["calculation"]["reason"], shown["calculation"]["reason"])
            else:
                self.assertNotEqual(after["net_ev"], initial["net_ev"])
                self.assertEqual(shown["calculation"]["net_ev_percent"],
                                 followed["preview_offer"]["calculation"]["net_ev_percent"])
            self.report["cases"]["withdrawal" if withdrawal else "material_price"] = dict(
                receipt, publication=after["published_at"], revision=after["snapshot_id"],
                calculation=shown["calculation"], source_at=shown["reference_as_of"],
                confirmation=shown["reference_checked_at"],
            )
        if report := os.environ.get("PREDICT_CI_REPORT_ROOT"):
            Path(report, "sgo-inline-exact.json").write_text(json.dumps(self.report, indent=2, default=str) + chr(10))

    def test_expired_native_book_keeps_price_and_never_reuses_replaced_reference(self):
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
                         dict(affected=1, published=0, expired=1))
        self.assertEqual(self.snapshot(), previous)
        quote, followed = self.read(at)
        self.assertEqual(quote["display"]["posted_odds"], previous["snapshot"]["row"]["display"]["posted_odds"])
        self.assertIsNone(quote["display"]["fair_odds"])
        self.assertIsNone(quote["calculation"]["net_ev_percent"])
        self.assertEqual(quote["calculation"]["reason"], "native_book_confirmation_expired")
        self.assertEqual(followed["preview_offer"]["calculation"]["reason"], "native_book_confirmation_expired")
        self.assertIsNone(followed["preview_offer"]["reference"])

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
        quote, followed = self.read(refreshed_at)
        self.assertEqual(quote["calculation"]["net_ev_percent"],
                         followed["preview_offer"]["calculation"]["net_ev_percent"])

    async def test_failed_publication_leaves_neither_price_nor_ev_half_committed(self):
        old = self.snapshot()
        edited = deepcopy(self.events[TARGET])
        edited["odds"][HOME]["byBookmaker"]["fanduel"].update(
            odds="+120", lastUpdatedAt=clock().isoformat(),
        )
        from app.storage.native_trading_sgo_publication import publish_page

        def refuse_after_projection(db, changes, **kwargs):
            outcome = publish_page(db, changes, **kwargs)
            self.assertEqual(outcome["published"], 1)
            self.assertEqual(self.snapshot(), old)
            raise ValueError("fixture_storage_pressure")

        with patch("app.storage.native_trading_sgo_publication.publish_page", side_effect=refuse_after_projection):
            with self.assertRaisesRegex(ValueError, "fixture_storage_pressure"):
                self.ingest_page([edited])
        self.assertEqual(self.snapshot(), old)
        with self.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) n FROM native_trading_sgo_work").fetchone()["n"], 0)
        # A distinct eligible response can replace the old pair without any replay.
        edited["odds"][HOME]["byBookmaker"]["fanduel"].update(
            odds="+125", lastUpdatedAt=clock().isoformat(),
        )
        fresh = self.ingest_page([edited])
        current = self.snapshot()
        self.assertEqual(current["snapshot"]["sgo_delivery"]["receipt_sha256"], fresh["receipt_sha256"])
        self.assertIn("+125", {quote["price_american"] for quote in current["snapshot"]["reference"]["prices"]})
        with self.connect() as db:
            retained = db.execute("SELECT payload FROM native_trading_snapshot WHERE id=%s",
                                  (old["snapshot_id"],)).fetchone()
        self.assertEqual(retained["payload"], old["snapshot"])

    async def test_exact_spread_routes_both_sides_and_excludes_alternate(self):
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
        self.assertEqual(self.snapshot(alt_id), prior)

    async def test_representative_fanout_commits_once_with_concurrent_prepared_read_and_native_write(self):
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

        def interleave(db, observations, **kwargs):
            if kwargs.get("reference_only"):
                contacted.set()
                if not release.wait(4):
                    raise TimeoutError("concurrent reader did not release publication fixture")
            return publish(db, observations, **kwargs)

        publish = native_trading.publish
        new_native = {key: dict(book, sequence=11, source_at=clock().isoformat(), received_at=clock().isoformat())
                      for key, book in self.books[NATIVE].items()}
        start = monotonic()
        with patch.object(native_trading, "publish", interleave):
            writer = asyncio.create_task(asyncio.to_thread(self.ingest_page, [edited]))
            try:
                self.assertTrue(await asyncio.to_thread(contacted.wait, 4))
                native = asyncio.create_task(asyncio.to_thread(self.trader.write, new_native))
                visible, _ = await asyncio.to_thread(self.read)
                self.assertEqual(visible["revision"], exact_before["snapshot_id"])
            finally:
                release.set()
            receipt = await asyncio.wait_for(writer, timeout=8)
            competing = await asyncio.wait_for(native, timeout=8)
        duration = monotonic() - start
        self.assertLess(duration, 5)
        self.assertEqual(receipt["scheduled_offers"], 396)
        self.assertEqual(competing["published"], 1)
        with self.connect() as db:
            n = db.execute("""SELECT count(*) n,min(o.published_at) first,max(o.published_at) last
                FROM native_trading_offer o JOIN native_trading_snapshot s ON s.id=o.snapshot_id
                WHERE s.payload#>>'{sgo_delivery,receipt_sha256}'=%s""", (receipt["receipt_sha256"],)).fetchone()
        self.assertEqual(n["n"], 396)
        self.assertEqual(n["first"], n["last"])
        if report := os.environ.get("PREDICT_CI_REPORT_ROOT"):
            Path(report, "sgo-inline-fanout.json").write_text(
                json.dumps(dict(duration_s=duration, offers=n["n"], receipt=receipt), indent=2) + chr(10))
