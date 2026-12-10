"""Independent receipt accounting and exact trace checks through disposable owners."""

from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import AsyncMock, patch

import httpx

from app.collection.current_database import DatabaseIngressSink
from app.collection.current_ingress import Ingress
from app.collection.native_experiment_depth import NativeExperimentDepth
from app.collection.native_trading import NativeTrading
from app.collection.native_trading_identity import expected, record
from app.collection.sportsgameodds_collector import GuardedPageCollector, InvalidProviderPage
from app.collection.sportsgameodds_ledger import ObjectLedger
from app.collection.sportsgameodds_transport import PageResponse
from app.collection.sportsgameodds_worker import SportsGameOddsWorker
from app.comparison import fee_mode
from app.storage.current_rows import contract_id
from app.storage.store import stamp
from tests.latest_board_fixture import LatestBoardFixture, SOCKET
from tests.pregame_fixture import page
from tests.test_native_trading_sql import native_book


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class ReceiptAuditSQL(LatestBoardFixture):
    @asynccontextmanager
    async def collection(self, folder, transport):
        now = lambda: self.at
        self.at = datetime.now(timezone.utc)
        service = self.service
        service.config.update(aggregate_provider="sportsgameodds", sports=["NBA"], families=["spread"])
        service.database_mode = True
        service.globally_stopped = False
        service.paused_sources = set()
        service.sink = DatabaseIngressSink(SimpleNamespace(provider=service), service.config)
        service.sink.finish = lambda prepared, states: dict(current_rows_changed=prepared[2])
        service.ingress = Ingress(service)
        self.state.write(service)
        ledger = ObjectLedger(folder / "sportsgameodds-ledger.sqlite3")
        reset = self.at + timedelta(days=2)
        ledger.create_window("fixture", limit=100, initial_used=4, reserve=10,
                             reset_at=reset, requests_per_minute=10)

        async def usage():
            return dict(used=4 + ledger.status("fixture")["charged"], limit=100, reset_at=reset,
                        requests_per_minute=10, at=datetime.now(timezone.utc))

        worker = SportsGameOddsWorker(service, transport=transport, now=now, ledger_path=ledger.path)
        worker.state = AsyncMock()
        worker.ledger, worker.window_id = ledger, "fixture"
        worker.collector = GuardedPageCollector(
            ledger, "fixture", transport, controls=worker.controls, account_usage=usage,
            receipt_retainer=worker.retain_original
        )
        with (
            patch("app.storage.store.connect", side_effect=self.connect),
            patch("app.collection.current_database.connect", side_effect=self.connect),
            patch("app.collection.current_database.utc", side_effect=lambda: self.at.isoformat()),
        ):
            yield worker, ledger

    def read_audit(self, folder, **filters):
        from app.dashboard.receipt_audit import ReceiptScope, report

        scope = ReceiptScope(self.at - timedelta(minutes=5), self.at + timedelta(minutes=5), **filters)
        value = report(scope, connector=self.connect, state_root=folder / "original-responses")
        self.assertEqual(value["contract"], "predict-receipt-audit-1")
        self.assertEqual(value["provider_requests"], 0)
        self.assertEqual(value["scheduled_calculations"], 0)
        return value["sections"]

    def current_revisions(self):
        with self.connect() as db:
            return db.execute("""
                SELECT (SELECT count(*) FROM current_offer_storage) AS working,
                       (SELECT count(*) FROM sgo_quote_revision) AS quotes,
                       (SELECT count(*) FROM native_trading_snapshot) AS offers,
                       (SELECT count(*) FROM paper_first_decision) AS frozen,
                       (SELECT count(*) FROM data_runtime_command) AS commands
            """).fetchone()

    async def test_two_identical_empty_responses_and_malformed_body_keep_separate_receipts(self):
        malformed = b'broken provider response'
        empty = b'{"success":true,"data":[]}'
        transport = SimpleNamespace(fetch=AsyncMock())
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            async with self.collection(folder, transport) as (worker, ledger):
                params = worker.params(league="NBA", starts_after=self.at.isoformat())
                before = self.current_revisions()
                transport.fetch.return_value = PageResponse(200, malformed, self.at.isoformat(), None)
                with self.assertRaises(InvalidProviderPage) as failure:
                    await worker._fetch(params)
                self.assertEqual(failure.exception.stage, "json")
                rejected, = ledger.interruptions("fixture")
                self.assertEqual(rejected["response_sha256"], sha256(malformed).hexdigest())
                received = []
                for _ in range(2):
                    self.at += timedelta(seconds=1)
                    transport.fetch.return_value = PageResponse(200, empty, self.at.isoformat(), None)
                    received.append(await worker._fetch(params))
                self.assertEqual(transport.fetch.await_count, 3)
                self.assertNotEqual(received[0].attempt_id, received[1].attempt_id)
                self.assertEqual({item.receipt_sha256 for item in received}, {sha256(empty).hexdigest()})
                with self.connect() as db:
                    accepted = db.execute("""SELECT attempt_id,membership
                        FROM market_pull_receipt WHERE attempt_id=ANY(%s) ORDER BY received_at""",
                        ([rejected["id"], *(page.attempt_id for page in received)],)).fetchall()
                self.assertEqual([row["attempt_id"] for row in accepted], [p.attempt_id for p in received])
                self.assertEqual([row["membership"]["event_ids"] for row in accepted], [[], []])
                ledger_before = Path(ledger.path).read_bytes()
                audit_rows = self.read_audit(folder, source="sportsgameodds")["incoming"]["rows"]
                self.assertEqual(len(audit_rows), 3)
                invalid_id = next(row["receipt_id"] for row in audit_rows if row["parse_disposition"] == "rejected")
                details = self.read_audit(folder, receipt=invalid_id)
                item, = details["receipt"]["rows"]
                self.assertEqual(item["parse_reason"], "json")
                self.assertIsNone(item["item_count"])
                self.assertEqual(item["http_status"], 200)
                self.assertEqual(item["accounting"]["state"], "interrupted")
                self.assertFalse(details["items"]["rows"])
                self.assertIsNotNone(item["retention"])
                self.assertEqual(len({row["receipt_id"] for row in audit_rows}), 3)
                for row in (r for r in audit_rows if r["receipt_id"] != invalid_id):
                    self.assertIn(row["parse_disposition"], {"valid_empty", "empty"})
                    self.assertEqual((row["item_count"], row["unaccounted_count"]), (0, 0))
                    self.assertEqual(row["accounting"]["charged"], 1)
                self.assertEqual(self.current_revisions(), before)
                self.assertEqual(Path(ledger.path).read_bytes(), ledger_before)
                self.assertEqual(transport.fetch.await_count, 3)

    def kalshi_bindings(self, book, *, tickers=("matched-market", "absent-market")):
        bindings = {}
        for ticker in tickers:
            event = dict(book["_record"]["event"], id="kalshi-fixture-event", provider="kalshi")
            match = record("kalshi", event, ticker, "yes", "yes", "spread", "home", "-1.5",
                           settlement={}, main=True)
            cid = contract_id(match)
            bindings[cid] = dict(book, _record=match, contract=book["contract"] | expected(match), venue="kalshi",
                                 event_id=event["id"], market_id=ticker, outcome_id="yes",
                                 opposite_outcome_id="no", native_side="yes", route=ticker,
                                 levels=[], reason=None, sequence=None)
        return bindings

    async def test_partial_native_batch_and_reprice_use_exact_receipt_clocks(self):
        transport = SimpleNamespace(fetch=AsyncMock())
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            async with self.collection(folder, transport) as (worker, _ledger):
                original_at = self.at
                data = page()
                event = data["data"][0]
                event["status"]["startsAt"] = (self.at + timedelta(hours=1)).isoformat()
                for odd in event["odds"].values():
                    for quote in odd["byBookmaker"].values():
                        quote["lastUpdatedAt"] = self.at.isoformat()
                params = worker.params(league="NBA", starts_after=self.at.isoformat())
                transport.fetch.return_value = PageResponse(
                    200, json.dumps(data).encode(), self.at.isoformat(), None
                )
                original_sgo = await worker._fetch(params)
                with self.connect() as db:
                    fee_mode.set_enabled(db, False)
                    _, original_book = native_book(db, self.at)
                bindings = self.kalshi_bindings(original_book)
                requests = []

                def respond(request):
                    requests.append(request.url.params.get_list("tickers"))
                    ladders = {"yes_dollars": [["0.40", "300"]], "no_dollars": [["0.55", "250"]]}
                    tickers = ["matched-market", "unrequested-market"]
                    if "new-market" in requests[-1]:
                        tickers.append("new-market")
                    return httpx.Response(200, headers={"Date": format_datetime(self.at)}, json={
                        "orderbooks": [{"ticker": ticker, "orderbook_fp": ladders} for ticker in tickers],
                    })

                owner = SimpleNamespace(service=self.service, _near_checkpoint=lambda: False)
                trader = NativeTrading(owner, connector=self.connect, now=lambda: self.at)
                async with NativeExperimentDepth(client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
                                                 now=lambda: self.at) as native:
                    await trader.publish_exchange_books(native, None, bindings, {}, self.at+timedelta(seconds=3))
                    await trader.flush_receipts("kalshi")
                self.assertEqual(len(requests), 1)
                self.assertEqual(set(requests[0]), {"matched-market", "absent-market"})
                with self.connect() as db:
                    older = db.execute("""
                        SELECT snapshot_id,book FROM native_trading_offer WHERE native_market_id='matched-market'
                    """).fetchone()
                    self.assertIsNone(db.execute("""
                        SELECT 1 FROM native_trading_offer WHERE native_market_id='absent-market' AND net_ev IS NOT NULL
                    """).fetchone())
                native_id = older["book"]["receipts"][0]["receipt_id"]
                sections = self.read_audit(folder, receipt=native_id)
                receipt, = sections["receipt"]["rows"]
                self.assertEqual(receipt["item_count"], 2)
                self.assertEqual(receipt["unaccounted_count"], 0)
                self.assertIn("absent-market", receipt["scope"]["missing_markets"])
                self.assertEqual({entry["locator"] for entry in sections["items"]["rows"]},
                                 {"matched-market", "unrequested-market"})
                latest_data = deepcopy(data)
                self.at += timedelta(seconds=4)
                latest_data["data"][0]["odds"]["points-home-game-sp-home"]["byBookmaker"]["fanduel"].update(
                    odds="+120", lastUpdatedAt=self.at.isoformat())
                transport.fetch.return_value = PageResponse(
                    200, json.dumps(latest_data).encode(), self.at.isoformat(), None
                )
                later = await worker._fetch(params)
                with self.connect() as db:
                    newer = db.execute("""
                        SELECT snapshot_id FROM native_trading_offer WHERE native_market_id='matched-market'
                    """).fetchone()
                self.assertNotEqual(older["snapshot_id"], newer["snapshot_id"])
                for version, sgo in ((older, original_sgo), (newer, later)):
                    reverse = self.read_audit(folder, revision=version["snapshot_id"])["reverse"]["rows"]
                    self.assertIn(native_id, {entry["receipt_id"] for entry in reverse})
                    self.assertIn("sgo:" + sgo.attempt_id, {entry["receipt_id"] for entry in reverse})
                    venue = next(entry for entry in reverse if entry["receipt_id"] == native_id)
                    self.assertEqual(stamp(venue["received_at"]), original_at)

                self.at += timedelta(seconds=1)
                mixed = self.kalshi_bindings(original_book, tickers=("matched-market", "new-market"))
                async with NativeExperimentDepth(client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
                                                 now=lambda: self.at) as native:
                    await trader.publish_exchange_books(native, None, mixed, {}, self.at+timedelta(seconds=3))
                    await trader.flush_receipts("kalshi")
                self.assertEqual(len(requests), 2)
                self.assertEqual(set(requests[-1]), {"matched-market", "new-market"})
                incoming = self.read_audit(folder, source="kalshi")["incoming"]["rows"]
                mixed_receipt = next(receipt for receipt in incoming if receipt["item_count"] == 3)
                self.assertEqual(mixed_receipt["parse_disposition"], "mixed")
                self.assertEqual((mixed_receipt["accounted_count"], mixed_receipt["unaccounted_count"]), (3, 0))
                items = self.read_audit(folder, receipt=mixed_receipt["receipt_id"])["items"]["rows"]
                by_key = {item["locator"]: item for item in items}
                self.assertEqual({key: item["disposition"] for key, item in by_key.items()},
                                 {"matched-market": "unchanged", "new-market": "accepted",
                                  "unrequested-market": "unmatched"})
                self.assertEqual(by_key["unrequested-market"]["reason"], "market_not_selected")
                for market in ("matched-market", "new-market"):
                    with self.connect() as db:
                        head = db.execute("SELECT snapshot_id FROM native_trading_offer WHERE native_market_id=%s",
                                          (market,)).fetchone()["snapshot_id"]
                    self.assertIn(head, {dest.get("revision") for dest in by_key[market]["destinations"]})
