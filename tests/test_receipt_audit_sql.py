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
from app.collection.native_trading_identity import expected, native_event, record
from app.collection.sportsgameodds_collector import GuardedPageCollector, InvalidProviderPage
from app.collection.sportsgameodds_ledger import ObjectLedger
from app.collection.sportsgameodds_transport import PageResponse
from app.collection.sportsgameodds_worker import SportsGameOddsWorker
from app.comparison import fee_mode
from app.storage.current_rows import contract_id
from app.storage.native_trading import PUBLICATION_LOCK
from app.storage.native_trading_sgo_publication import drain_references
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

    async def test_native_publication_retries_the_accepted_receipt_without_another_request(self):
        transport = SimpleNamespace(fetch=AsyncMock())
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            async with self.collection(folder, transport) as (worker, _ledger):
                data = page()
                event = data["data"][0]
                event["status"]["startsAt"] = (self.at + timedelta(hours=1)).isoformat()
                for odd in event["odds"].values():
                    for quote in odd["byBookmaker"].values():
                        quote["lastUpdatedAt"] = self.at.isoformat()
                transport.fetch.return_value = PageResponse(200, json.dumps(data).encode(), self.at.isoformat(), None)
                await worker._fetch(worker.params(league="NBA", starts_after=self.at.isoformat()))
                with self.connect() as db:
                    _, base = native_book(db, self.at)
                bindings = self.kalshi_bindings(dict(base, source_at=None), tickers=("publication-retry-market",))
                offer, = bindings
                dispatches, writes = [], []

                def respond(request):
                    dispatches.append(request.url)
                    payload = dict(orderbooks=[dict(ticker="publication-retry-market", orderbook_fp={
                        "yes_dollars": [["0.4", "300"]], "no_dollars": [["0.68", "250"]],
                    })])
                    return httpx.Response(200, headers={"Date": format_datetime(self.at)}, json=payload)

                owner = SimpleNamespace(service=self.service, _near_checkpoint=lambda: False)
                trader = NativeTrading(owner, connector=self.connect, now=lambda: self.at)
                lane = trader.progress["quote_lanes"]["kalshi_rest"]
                original_write = trader.write

                def write(values, **kwargs):
                    writes.append(values[offer]["receipts"][0]["receipt_id"])
                    if len(writes) == 1:
                        return dict(state="deferred", reason="native_publication_lock_timeout")
                    self.assertEqual(lane["state"], "recovering")
                    self.assertEqual(lane["stage"], "publication")
                    return original_write(values, **kwargs)

                async with NativeExperimentDepth(client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
                                                 now=lambda: self.at) as native:
                    with patch.object(trader, "write", side_effect=write):
                        await trader.publish_exchange_books(native, None, bindings, {}, self.at + timedelta(seconds=6))
                    await trader.flush_receipts("kalshi")
                self.assertEqual(len(writes), 2)
                self.assertEqual(writes[0], writes[1])
                self.assertEqual(len(dispatches), 1)
                self.assertEqual(lane["state"], "receiving")
                self.assertLess(stamp(lane["last_committed_confirmation_at"]), stamp(lane["last_committed_receipt_at"]))
                self.assertGreater(stamp(lane["last_committed_confirmation_at"]), stamp(lane["interrupted_through"]))
                with self.connect() as db:
                    newer = db.execute("SELECT snapshot_id,book FROM native_trading_offer WHERE id=%s",
                                       (offer,)).fetchone()
                self.assertEqual(newer["book"]["levels"][0]["price"], "8/25")
                self.assertEqual(newer["snapshot_id"], lane["latest_revision"])
                receipt_id = newer["book"]["receipts"][0]["receipt_id"]
                self.assertEqual(receipt_id, lane["response_receipt_id"])
                reverse = self.read_audit(folder, revision=newer["snapshot_id"])["reverse"]["rows"]
                self.assertIn(receipt_id, {row["receipt_id"] for row in reverse})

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
                        SELECT snapshot_id,book,game_link->>'sgo_event_id' AS source_event_id
                        FROM native_trading_offer WHERE native_market_id='matched-market'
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
                    pending = db.execute("""
                        SELECT receipt_id,received_at,completed FROM native_trading_reference_pending
                        WHERE event_id=%s
                    """, (older["source_event_id"],)).fetchone()
                    self.assertEqual(pending, dict(receipt_id="sgo:" + later.attempt_id,
                                                   received_at=stamp(later.received_at), completed=False))
                    previous_head = db.execute("""
                        SELECT snapshot_id FROM native_trading_offer WHERE native_market_id='matched-market'
                    """).fetchone()
                    self.assertEqual(older["snapshot_id"], previous_head["snapshot_id"])
                    # This fixture owns no maintenance loop. Run its normal
                    # bounded reference transaction after paid admission.
                    with db.transaction():
                        db.execute("SELECT pg_advisory_xact_lock(%s)", (PUBLICATION_LOCK,))
                        drain_references(db, at=self.at)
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

    async def test_late_success_shows_rejected_reader_sides_without_claiming_a_parsed_price(self):
        from tests.test_dashboard_pmus_stream import binding

        # Keep this receipt outside the shared fixture’s five-minute live query.
        self.at = datetime.now(timezone.utc) - timedelta(minutes=15)
        trader = NativeTrading(None, connector=self.connect, now=lambda: self.at)
        with patch("tests.test_dashboard_pmus_stream.AT", self.at):
            trader.bindings = {side: binding("line", side=side) for side in ("Long", "Short")}
        plan, _ = trader._book_plan("polymarket_us")

        def respond(request):
            self.at += timedelta(seconds=4)
            return httpx.Response(200, stream=httpx.ByteStream(b'{}'))

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            async with NativeExperimentDepth(client=client, now=lambda: self.at) as native:
                await trader._read_ordinary_rest(native, plan, self.at+timedelta(seconds=3))
                receipt_id, = trader.receipt_evidence["polymarket_us"]
                await trader.flush_receipts("polymarket_us")
        with TemporaryDirectory() as directory:
            sections = self.read_audit(Path(directory), receipt=receipt_id)
        receipt, = sections["receipt"]["rows"]
        self.assertEqual(receipt["parse_disposition"], "not_parsed")
        self.assertEqual(receipt["last_stage"], "validation")
        self.assertEqual(receipt["accounted_count"], 1)
        item, = sections["items"]["rows"]
        self.assertEqual(item["reason"], "poll_reader_cutoff")
        self.assertEqual({(d["side"], d["disposition"]) for d in item["destinations"]},
                         {("Long", "rejected"), ("Short", "rejected")})

    async def test_throttled_http_fallback_keeps_scope_without_fabricating_an_item(self):
        from psycopg.types.json import Jsonb

        self.at = datetime.now(timezone.utc)
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            kickoff = self.at + timedelta(hours=1)
            event = native_event("polymarket_us", "pmus-fixture-event", "NBA", kickoff,
                                 {"home": "NBA:CLE", "away": "NBA:MIA"},
                                 {"home": "Cleveland Cavaliers", "away": "Miami Heat"},
                                 proof={"fixture": "official market"})
            market = "fixture-book-market"
            settlement = dict(available=True, rule_id="fixture-full-game",
                              overtime="included", equality="not_feasible")
            match = record("polymarket_us", event, market, "long-outcome", "Long", "moneyline",
                           "away", None, settlement=settlement, main=True)
            binding = dict(
                _record=match, venue="polymarket_us", event_id=event["id"], market_id=market,
                route="fixture-book-slug", outcome_id="long-outcome", native_side="Long",
                opposite_outcome_id="short-outcome", scheduled_start=kickoff.isoformat(),
                reason=None, liquidity=None, payout_usd="1", currency="USD",
                quantity_increment=".01", quantity_minimum=".01", price_bands=[[".01", ".99", ".01"]],
                fee=dict(model="polymarket_us_standard_taker_bound", coefficient=".11"),
                contract=dict(expected(match), phase="pregame", settlement=settlement),
                identity_receipts=[], terms_valid_until=(self.at+timedelta(minutes=2)).isoformat())
            self.service.globally_stopped = False
            self.service.paused_sources = set()
            self.state.write(self.service)
            owner = SimpleNamespace(service=self.service, _near_checkpoint=lambda: False)
            trader = NativeTrading(owner, connector=self.connect, now=lambda: self.at)
            requests = []
            body = b'{"error":"throttled"}'

            def respond(request):
                requests.append(request.url.path)
                return httpx.Response(429, headers={"Retry-After": "5"}, stream=httpx.ByteStream(body))

            async with NativeExperimentDepth(client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
                                             now=lambda: self.at) as native:
                trader.bindings[contract_id(match)] = binding
                plan, _ = trader._book_plan("polymarket_us")
                await trader.publish_exchange_books(native, None, plan, {}, self.at+timedelta(seconds=3))
                await trader.flush_receipts("polymarket_us")
            self.assertEqual(requests, ["/v1/markets/fixture-book-slug/book"])
            rows = self.read_audit(folder, source="polymarket_us")["incoming"]["rows"]
            receipt, = rows
            self.assertEqual(receipt["transport_disposition"], "received")
            self.assertEqual(receipt["parse_disposition"], "not_parsed")
            self.assertEqual(receipt["parse_reason"], "throttled")
            self.assertEqual(receipt["http_status"], 429)
            self.assertEqual(receipt["scope"]["market"], binding["market_id"])
            self.assertIsNone(receipt["item_count"])
            self.assertEqual(receipt["accounted_count"], 0)
            receipt_id = receipt["receipt_id"]
            # Verify the reader also corrects evidence retained by the
            # first schema-146 release, without mutating the old row.
            with self.connect() as db:
                facts = db.execute("SELECT facts FROM receipt_audit_native WHERE receipt_id=%s",
                                   (receipt_id,)).fetchone()["facts"]
                self.assertEqual(facts["selection_reason"], "ordinary")
                self.assertEqual(facts["dispatch_consumer"], "dashboard")
                self.assertEqual(facts["response_bytes"], len(body))
                self.assertEqual(facts["transfer_bytes"], len(body))
                self.assertEqual(facts["scope"]["family"], "moneyline")
                self.assertEqual(facts["scope"]["line_class"], "main")
                self.assertIsNone(db.execute("SELECT 1 FROM receipt_audit_item WHERE receipt_id=%s",
                                             (receipt_id,)).fetchone())
                db.execute("""UPDATE receipt_audit_native SET facts=facts||%s WHERE receipt_id=%s""",
                           (Jsonb({"item_count": 1}), receipt_id))
                db.execute("""INSERT INTO receipt_audit_item
                              (receipt_id,locator,disposition,last_stage,destinations)
                              VALUES(%s,%s,'rejected','validation','[]')""", (receipt_id, binding["market_id"]))
            sections = self.read_audit(folder, receipt=receipt_id)
            self.assertIsNone(sections["receipt"]["rows"][0]["item_count"])
            self.assertEqual(sections["receipt"]["rows"][0]["accounted_count"], 0)
            self.assertEqual(sections["items"]["rows"], [])


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class ReceiptRotationSQL(LatestBoardFixture):
    async def test_split_stream_frame_keeps_both_side_decisions_without_recounting(self):
        from app.storage import receipt_audit as audit

        key = 'polymarket_us:split'

        def save(db, side, disposition, reason=None):
            outcome = dict(receipt_id=key, locator='line', source='polymarket_us', game_id='event',
                           disposition=disposition, reason=reason,
                           last_stage='admission' if reason else 'publication',
                           destinations=[dict(kind='offer', offer_id=side.lower(), side=side,
                                              disposition=disposition, reason=reason)])
            audit.record_publication(db, [], [outcome])

        with self.connect() as db, db.transaction(force_rollback=True):
            save(db, 'Long', 'accepted')
            save(db, 'Short', 'excluded', 'native_book_not_adopted')
            save(db, 'Long', 'excluded', 'native_revision_already_published')
            row, = db.execute("SELECT * FROM receipt_audit_item WHERE receipt_id=%s", (key,)).fetchall()
            self.assertEqual(row['disposition'], 'mixed')
            self.assertEqual(row['last_stage'], 'publication')
            self.assertEqual([(d['side'], d['disposition']) for d in row['destinations']],
                             [('Long', 'accepted'), ('Short', 'excluded')])

    async def test_replaced_frame_closes_pending_validation_but_never_overwrites_publication(self):
        from app.storage import receipt_audit as audit

        item = dict(locator='line', game_id='event', disposition='pending',
                    reason='awaiting_book_use', last_stage='validation', destinations=[])
        first = dict(receipt_id='polymarket_us:test', source='polymarket_us', lane='stream',
                     received_at=datetime.now(timezone.utc).isoformat(), items=[item])
        retired = dict(first, items=[dict(item, disposition='superseded', reason='stream_image_superseded')])
        saved = dict(item, receipt_id=first['receipt_id'], source=first['source'], disposition='accepted',
                     last_stage='publication', reason=None)
        with self.connect() as db, db.transaction(force_rollback=True):
            def outcome():
                return db.execute("SELECT disposition FROM receipt_audit_item WHERE receipt_id=%s",
                                  (first['receipt_id'],)).fetchone()['disposition']

            audit.record_native(db, [first])
            self.assertEqual(outcome(), 'pending')
            audit.record_native(db, [retired])
            self.assertEqual(outcome(), 'superseded')
            audit.record_publication(db, [], [saved])
            audit.record_native(db, [retired])
            self.assertEqual(outcome(), 'accepted')

    async def test_pressure_reclaims_only_empty_unlocked_tables_and_resumes_distinct_receipts(self):
        from app.storage import receipt_audit as audit

        now = datetime.now(timezone.utc)
        with self.connect() as db, self.connect() as reader, patch.object(audit, 'CAP', 1024 * 1024):
            db.execute('ALTER TABLE receipt_audit_item SET (vacuum_truncate=false)')
            db.execute("""INSERT INTO receipt_audit_item
                (receipt_id,locator,disposition,last_stage,destinations,recorded_at)
                SELECT 'sgo:test',i::text,'admitted','admission',jsonb_build_array(repeat('x',1000)),
                    now()-interval '8 hours' FROM generate_series(1,2000) i""")
            db.execute("""INSERT INTO receipt_audit_use VALUES ('live',now(),ARRAY['sgo:test'])""")
            audit.prune(db, now)
            self.assertGreater(audit._physical_bytes(db), audit.CAP)
            def write(key):
                audit.record_native(db, [dict(receipt_id=key, source='polymarket_us', lane='stream',
                                              received_at=now.isoformat(), price='0.18')])
            write('deferred')
            with reader.transaction():
                reader.execute('SELECT 1 FROM receipt_audit_item')
                self.assertNotIn('receipt_audit_item', audit.reclaim_empty(self.connect))
            self.assertIn('receipt_audit_item', audit.reclaim_empty(self.connect))
            self.assertLess(audit._physical_bytes(db), audit.CAP)
            self.assertEqual(db.execute("SELECT revision FROM receipt_audit_use").fetchall(), [dict(revision='live')])
            for key in ('new-a', 'new-b'):
                write(key)
                audit.record_publication(db, [dict(source='polymarket_us', revision=key+'-revision',
                                                   published_at=now.isoformat(), receipts=[key])], [])
            self.assertEqual(db.execute("""SELECT revision FROM receipt_audit_use u
                JOIN receipt_audit_native n ON n.receipt_id=ANY(u.receipts) ORDER BY revision""").fetchall(),
                [dict(revision='new-a-revision'), dict(revision='new-b-revision')])
            self.assertEqual(db.execute("""SELECT occurrences FROM receipt_audit_gap
                WHERE reason='storage_capacity'""").fetchone()['occurrences'], 1)
            audit.prune(db, now+timedelta(minutes=16))
            write('next-cycle')
            self.assertEqual(db.execute("SELECT receipt_id FROM receipt_audit_native").fetchall(),
                             [dict(receipt_id='next-cycle')])

    async def test_live_book_windows_rotate_only_new_diagnostics_before_the_shared_limit(self):
        from app.storage import receipt_audit as audit

        now = datetime.now(timezone.utc)
        with self.connect() as db, db.transaction(force_rollback=True):
            # The prior release wrote no book expiry. Keep the full original
            # window even for an old batch on a busy lane.
            db.execute("""INSERT INTO receipt_audit_native
                (receipt_id,source,lane,received_at,facts)
                VALUES ('prior','kalshi','http_book_batch',%s,'{}')""", (now,))
            audit.gap(db, 'kalshi', 'receipt', 'storage_capacity', 7)
            audit.record_native(db, [
                dict(receipt_id=key, source=venue, lane=lane, received_at=now.isoformat(),
                     items=[dict(locator=key, disposition='accepted', last_stage='publication')])
                for key, venue, lane in (
                    ('batch', 'kalshi', 'http_book_batch'),
                    ('poll', 'polymarket_us', 'http_fallback'),
                    ('stream', 'polymarket_us', 'stream'),
                    ('other', 'novig', 'http_fallback'),
                )])
            audit.record_publication(db, [dict(source='kalshi', revision='first',
                                               published_at=now.isoformat(), receipts=['batch'])], [])

            def remaining(minutes, expected):
                audit.prune(db, now + timedelta(minutes=minutes))
                native = db.execute('SELECT receipt_id FROM receipt_audit_native').fetchall()
                items = db.execute('SELECT receipt_id FROM receipt_audit_item').fetchall()
                assert {row['receipt_id'] for row in native} == expected
                assert {row['receipt_id'] for row in items} == expected - {'prior'}

            remaining(10, {'batch', 'poll', 'stream', 'other', 'prior'})
            remaining(20, {'batch', 'poll', 'other', 'prior'})
            assert not db.execute('SELECT revision FROM receipt_audit_use').fetchall()
            remaining(21, {'poll', 'other', 'prior'})
            remaining(90, {'poll', 'other', 'prior'})
            remaining(91, {'other', 'prior'})
            remaining(361, set())
            assert db.execute("SELECT occurrences FROM receipt_audit_gap WHERE reason='storage_capacity'").fetchone()['occurrences'] == 7
