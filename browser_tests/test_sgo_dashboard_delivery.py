"""Exact committed SGO reference revisions on Markets, quote details, and Data."""

import asyncio
from datetime import datetime, timedelta, timezone
from fractions import Fraction
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlencode, urlparse

from tests.latest_board_fixture import LatestBoardFixture, SOCKET
from tests.pregame_fixture import PregameFixture


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class SGODashboardDelivery(PregameFixture):
    async def asyncSetUp(self):
        await LatestBoardFixture.asyncSetUp(self)
        await super().asyncSetUp()
        with self.connect() as db:
            # These cases use different fixture clocks. Production receipt
            # summaries otherwise survive into the historical overlap window.
            db.execute("""TRUNCATE native_trading_offer,native_trading_book_summary,
                native_trading_snapshot,native_trading_sgo_game,native_trading_reference_pending""")

    async def test_live_and_visible_heads_publish_before_an_expired_tail(self):
        from copy import deepcopy

        from app.collection.native_trading_identity import expected
        from app.dashboard.dashboard_snapshot import DashboardSnapshot
        from app.storage import native_trading, native_trading_dashboard
        from app.storage.store import stamp
        from tests.novig_paper_fixture import production_receipt
        from tests.pregame_fixture import AT, page
        from tests.test_native_trading_sql import native_book

        at = stamp(AT)
        now = at + timedelta(seconds=12)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            _, prototype = native_book(db, at)

            def publish(name, when, *, empty=False):
                book = deepcopy(prototype)
                book["_record"]["quote"]["source"]["native_market_id"] = name
                book["contract"].update(expected(book["_record"]))
                book.update(
                    market_id=name,
                    source_at=when.isoformat(),
                    received_at=when.isoformat(),
                    valid_until=(when + timedelta(seconds=5)).isoformat(),
                )
                if empty:
                    book.update(levels=[], complete=True)
                identity = native_trading.contract_id(book["_record"])
                native_trading.publish(
                    db, {identity: production_receipt(book)}, at=when
                )
                return identity

            older = {publish(f"old-{i}", at) for i in range(6)}
            visible = max(older)
            current = publish("current", now - timedelta(seconds=1))
            empty = publish("empty", now - timedelta(seconds=1), empty=True)

            def read(previous=None):
                packet = native_trading.dashboard(
                    db,
                    at=now,
                    until=now + native_trading.HORIZON,
                    venue="novig",
                    view="upcoming",
                    worktable=True,
                    recent_novig=True,
                    include_schedule=False,
                    view_ids=(visible,),
                    previous_novig=(
                        previous.packet["fee_mode"],
                        previous.expired_novig_generations(),
                        previous.novig_generations,
                    )
                    if previous
                    else None,
                )
                return DashboardSnapshot(dict(packet, read_at=now.isoformat()))

            complete = read().novig_reads.keys()
            self.assertTrue(older | {current, empty} <= complete)
            with patch.object(native_trading_dashboard, "NOVIG_BACKGROUND_HEADS", 1):
                first = read()
                self.assertEqual(first.packet["novig_deferred_heads"], 4)
                self.assertTrue({current, empty, visible} <= first.novig_reads.keys())
                self.assertEqual(
                    first.novig_reads.keys(), first.novig_generations.keys()
                )
                now += timedelta(milliseconds=250)
                # Even without a new wake, do not monopolize the reader
                # with all the unseen history after a protected interval.
                partial = read(first)
                self.assertEqual(partial.packet["novig_deferred_heads"], 2)
                partial.retain_novig(first, keep_removals_since=at)
                self.assertEqual(len(partial.novig_reads), len(complete) - 2)
                now += timedelta(milliseconds=250)
                drained = read(partial)
                drained.retain_novig(partial, keep_removals_since=at)
                self.assertFalse(drained.packet.get("novig_sampled"))
                self.assertEqual(drained.novig_reads.keys(), complete)
                # A new urgent receipt must not postpone a withdrawal on an
                # already inspected, now off-screen observation.
                withdrawn = min(older)
                db.execute(
                    "UPDATE native_trading_offer SET active=false,published_at=%s WHERE id=%s",
                    (now, withdrawn),
                )
                latest = publish("next", now)
                changed = read(drained)
                self.assertTrue(
                    {withdrawn, latest, current, empty, visible}
                    <= changed.novig_reads.keys()
                )

            # A foreground empty side is a change, even if other current
            # priced books fill the recent-head sample. A delayed wake must
            # still recheck the saved side after the overlap window.
            visible = empty
            with patch.object(native_trading_dashboard, "DASHBOARD_LIVE_MAX_HEADS", 2):
                crowded = read()
                self.assertIn(visible, crowded.novig_reads)
                self.assertTrue(crowded.packet["novig_sampled"])
            now += native_trading_dashboard.NOVIG_BOARD_RECENT + timedelta(seconds=1)
            late = read()
            self.assertEqual(set(late.novig_reads), {visible})

    async def test_novig_overflow_progresses_past_changing_foreground(self):
        from copy import deepcopy

        from app.collection.native_trading_identity import expected
        from app.storage import native_trading, native_trading_dashboard
        from app.storage.store import stamp
        from tests.novig_paper_fixture import production_receipt
        from tests.pregame_fixture import AT, page
        from tests.test_native_trading_sql import native_book

        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            _, prototype = native_book(db, at)
            books = {}
            for i in range(513):
                book = deepcopy(prototype)
                name = f"live-{i}"
                book["_record"]["quote"]["source"]["native_market_id"] = name
                book["contract"].update(expected(book["_record"]))
                book.update(
                    market_id=name, valid_until=(at + timedelta(seconds=5)).isoformat()
                )
                books[native_trading.contract_id(book["_record"])] = production_receipt(
                    book
                )
            keys = sorted(books)
            for start in range(0, len(keys), native_trading.PUBLICATION_BATCH):
                batch = keys[start : start + native_trading.PUBLICATION_BATCH]
                native_trading.publish(db, {key: books[key] for key in batch}, at=at)

            def read(cursor=None):
                return native_trading_dashboard._novig_board_heads(
                    db,
                    at=at,
                    until=at + native_trading.HORIZON,
                    previous={},
                    seen={},
                    view_ids=[keys[0]],
                    interrupted=None,
                    continuation=cursor,
                )

            heads, _, sampled, _, cursor = read()
            self.assertTrue(sampled and cursor)
            self.assertEqual(len(heads), 512)
            self.assertIn(keys[0], heads)
            db.execute(
                "UPDATE native_trading_offer SET active=false WHERE id=%s", (keys[0],)
            )
            tail, _, sampled, _, cursor = read(cursor)
            self.assertIn(keys[0], tail)
            self.assertFalse(sampled or cursor)
            self.assertEqual(set(heads + tail), set(keys))

            # The same slate after expiry needs bounded repayment. Force a
            # new foreground generation every turn while all other IDs wait.
            at += timedelta(seconds=10)
            remaining = set(keys[1:])
            while remaining:
                db.execute(
                    "UPDATE native_trading_offer SET published_at=%s WHERE id=%s",
                    (at, keys[0]),
                )
                selected, _, _, _, cursor = read(cursor)
                self.assertIn(keys[0], selected)
                self.assertTrue(remaining.intersection(selected))
                remaining.difference_update(selected)
                self.assertEqual(bool(cursor), bool(remaining))
                at += timedelta(milliseconds=1)

    async def test_accepted_sgo_price_and_withdrawal_paint_in_dashboard_and_inspector(
        self,
    ):
        import json
        from copy import deepcopy

        from aiohttp.test_utils import TestServer
        from playwright.async_api import async_playwright, expect

        from app.collection.current_database import DatabaseIngressSink
        from app.collection.current_ingress import Ingress
        from app.collection.native_trading_identity import expected as contract, record
        from app.collection.original_receipts import read as read_original
        from app.collection.sportsgameodds_collector import GuardedPageCollector
        from app.collection.sportsgameodds_current_rows import current_rows
        from app.collection.sportsgameodds_ledger import ObjectLedger
        from app.collection.sportsgameodds_transport import PageResponse
        from app.collection.sportsgameodds_worker import SportsGameOddsWorker
        from app.comparison import fee_mode
        from app.dashboard.workspace_app import create_app
        from app.storage import native_trading
        from app.storage.acquisition_snapshot import accept_working_receipt
        from app.storage.native_trading_sgo_publication import (
            REFERENCE_BATCH,
            drain_references,
        )
        from app.storage.sportsgameodds_reference import prepare_frames, prepare_page
        from tests.current_fixture import InjectedTestProvider
        from tests.novig_paper_fixture import production_receipt
        from tests.pregame_fixture import page as sgo_page, parse
        from tests.system_replay.scenario import (
            exact,
            instrument,
            open_details,
            wait_frame,
        )
        from tests.test_current_state import owner
        from tests.test_native_trading_sql import native_book

        at = datetime.now(timezone.utc)
        self.at = at
        self.service.globally_stopped = False
        self.service.paused_sources = []
        self.service.config.update(
            aggregate_provider="sportsgameodds", sports=["NBA"], families=["spread"]
        )
        self.state.write(self.service)
        ingress = DatabaseIngressSink(
            SimpleNamespace(provider=self.service), self.service.config
        )
        self.enterContext(
            patch("app.collection.current_database.connect", self.connect)
        )
        self.enterContext(
            patch(
                "app.collection.current_database.utc",
                side_effect=lambda: datetime.now(timezone.utc).isoformat(),
            )
        )
        schedule = json.loads(
            json.dumps(sgo_page())
            .replace("2026-11-17T19:59:00Z", (at - timedelta(minutes=1)).isoformat())
            .replace("2026-11-17T21:00:00Z", (at + timedelta(hours=1)).isoformat())
        )

        def admit_page(data, received):
            self.at = received
            self.state.write(self.service)
            with patch("tests.pregame_fixture.AT", received.isoformat()):
                parsed = parse(data)
            refs = prepare_page(parsed)
            ingress.prepare(
                dict(
                    type="current_aggregate_records",
                    source="sportsgameodds",
                    sport="NBA",
                    records=current_rows(parsed, parsed.receipt_sha256)[0],
                    sgo_reference_rows=refs,
                    sgo_event_frames=prepare_frames(parsed, refs),
                    receipt_sha256=parsed.receipt_sha256,
                    event_scopes={event["eventID"]: "NBA" for event in data["data"]},
                    complete_venues=[],
                    received_at=received.isoformat(),
                ),
                self.service.states,
                Event(),
            )
            return ingress.metrics["recent_sgo_preparations"][-1]

        admit_page(deepcopy(schedule), at)
        with self.connect() as db:
            fee_mode.set_enabled(db, False)
            _, book = native_book(db, at)
            book["valid_until"] = (at + timedelta(minutes=2)).isoformat()
            book["levels"] = [dict(price=".30", quantity="200000")]
            book["_record"]["comparison_source_metadata"]["alternate"] = False
            native_trading.publish(
                db, {"book": production_receipt(deepcopy(book))}, at=at
            )
            initial = db.execute(
                "SELECT payload->'row' AS row FROM native_trading_snapshot"
            ).fetchone()["row"]
            # Preserve the retained 513-head failure shape with complete,
            # distinct groups across sports and enough rows for several pages.
            filler = deepcopy(book)
            filler["market_id"] = "large-slate-filler"
            # Publish the other side so it cannot replace the test offer as
            # best venue when that offer expires. Both heads must republish.
            filler["_record"] = record(
                "novig",
                book["_record"]["event"],
                filler["market_id"],
                filler["outcome_id"],
                "buy",
                "spread",
                "away",
                "1.5",
                settlement={},
                main=True,
            )
            filler["contract"].update(contract(filler["_record"]))
            filler["levels"] = [dict(price=".70", quantity="200000")]
            native_trading.publish(db, {"filler": filler}, at=at)
            db.execute(
                """WITH copies AS MATERIALIZED (
                SELECT o.*,source.payload_bytes,source.payload,source.created_at,
                    CASE WHEN n<=256 THEN 'NBA' ELSE 'NHL' END test_sport,
                    encode(sha256(convert_to('offer-'||n,'UTF8')),'hex') test_offer,
                    encode(sha256(convert_to('snapshot-'||n,'UTF8')),'hex') test_snapshot
                FROM native_trading_offer o JOIN native_trading_snapshot source ON source.id=o.snapshot_id
                CROSS JOIN generate_series(1,512) n WHERE o.native_market_id=%s
            ), saved AS (
                INSERT INTO native_trading_snapshot (id,offer_id,created_at,payload_bytes,payload)
                SELECT test_snapshot,test_offer,created_at,payload_bytes,
                    payload || jsonb_build_object('row',payload->'row' || jsonb_build_object(
                        'id',test_offer,'bet_id',test_offer,'league',test_sport,
                        'pull_id','native:'||test_snapshot,'revision',test_snapshot),
                        'game_link',game_link-'sgo_event_id')
                FROM copies RETURNING id
            )
            INSERT INTO native_trading_offer (id,venue,native_event_id,native_market_id,native_outcome_id,
                canonical_game_id,league,family,line_role,starts_at,discovered_at,published_at,
                snapshot_id,book,record,game_link,book_valid_until,reference_valid_until,net_ev,active)
            SELECT test_offer,venue,native_event_id,test_offer,native_outcome_id,canonical_game_id,
                test_sport,family,line_role,starts_at,discovered_at,published_at,
                saved.id,book,record,(game_link-'sgo_event_id') || '{"status":"fixture_capacity"}'::jsonb,
                book_valid_until,reference_valid_until,net_ev,active
            FROM copies JOIN saved ON saved.id=copies.test_snapshot""",
                (filler["market_id"],),
            )

        # Use the ordinary worker and durable ledger from dispatch through admission.
        # Substitute only the external response and usage meter.
        folder = Path(self.enterContext(TemporaryDirectory(prefix="predict-delivery-")))
        ledger_path = folder / "sportsgameodds-ledger.sqlite3"
        ledger = ObjectLedger(ledger_path)
        reset = at + timedelta(days=1)
        ledger.create_window(
            "fixture",
            limit=100,
            initial_used=4,
            reserve=10,
            reset_at=reset,
            requests_per_minute=10,
        )
        self.service.database_mode = True
        self.service.sink = ingress
        self.service.ingress = Ingress(self.service)
        self.enterContext(patch.object(ingress, "finish", return_value={}))
        transport = SimpleNamespace(fetch=AsyncMock())
        worker = SportsGameOddsWorker(
            self.service, transport=transport, ledger_path=ledger_path
        )
        worker.key = "disposable-test"
        worker.state = AsyncMock()
        worker.ledger = ledger
        worker.window_id = "fixture"

        async def usage():
            charged = ledger.status("fixture")["charged"]
            return dict(
                used=4 + charged,
                limit=100,
                reset_at=reset,
                requests_per_minute=10,
                at=datetime.now(timezone.utc),
            )

        worker.collector = GuardedPageCollector(
            ledger,
            "fixture",
            transport,
            controls=worker.controls,
            account_usage=usage,
            receipt_retainer=worker.retain_original,
            eligible=worker.request_in_scope_async,
            eligible_after_reservation=worker.dispatch_in_scope,
        )
        fixture_event = schedule["data"][0]["eventID"]
        # Seed the worker's known schedule from the fixture admitted above.
        worker.events[fixture_event] = dict(
            phase="pregame", starts_at=(at + timedelta(hours=1)).isoformat()
        )
        self.enterContext(patch("app.storage.store.connect", self.connect))

        def read_head(db):
            return db.execute(
                """SELECT s.payload FROM native_trading_offer o
                   JOIN native_trading_snapshot s ON s.id=o.snapshot_id WHERE o.id=%s""",
                (initial["id"],),
            ).fetchone()["payload"]

        def drain_fixture_references():
            with self.connect() as db:
                with db.transaction():
                    db.execute(
                        "SELECT pg_advisory_xact_lock(%s)",
                        (native_trading.PUBLICATION_LOCK,),
                    )
                    projected = drain_references(db, at=datetime.now(timezone.utc))
                    self.assertEqual(projected["state"], "ready", projected)
                    self.assertLessEqual(projected["published"], REFERENCE_BATCH)
                    self.assertEqual(projected["published"], 2)
                    self.assertTrue(projected["completed"])
                commit_observed = datetime.now(timezone.utc)
                with db.transaction():
                    db.execute(
                        "SELECT pg_advisory_xact_lock(%s)",
                        (native_trading.PUBLICATION_LOCK,),
                    )
                    completion = db.execute(
                        "SELECT revision,completed FROM native_trading_reference_pending WHERE event_id=%s",
                        (fixture_event,),
                    ).fetchone()
                    self.assertTrue(completion["completed"])
                    self.assertEqual(
                        completion["revision"],
                        projected["reference_turn"]["generation"],
                    )
                    self.assertIsNone(drain_references(db, at=commit_observed))
                return read_head(db), commit_observed

        async def commit_reference(data, *, retry=False):
            with self.connect() as db:
                before = read_head(db)
            received = datetime.now(timezone.utc)
            self.at = received
            self.state.write(self.service)
            raw = json.dumps(data).encode()
            transport.fetch.return_value = PageResponse(
                200, raw, received.isoformat(), None
            )
            attempts_before = transport.fetch.await_count
            retried_receipts = []

            def inject_timeout_after_index(db, receipt, **options):
                accept_working_receipt(db, receipt, **options)
                retried_receipts.append(receipt["attempt_id"])
                if retry and len(retried_receipts) == 1:
                    db.execute("SET LOCAL statement_timeout='1ms'")
                    db.execute("SELECT pg_sleep(0.02)")

            params = worker.params(event_ids=[fixture_event])
            with patch(
                "app.storage.acquisition_snapshot.accept_working_receipt",
                side_effect=inject_timeout_after_index,
            ):
                page = await worker._fetch(params)
            self.assertEqual(transport.fetch.await_count, attempts_before + 1)
            self.assertEqual(retried_receipts, [page.attempt_id] * (2 if retry else 1))
            retained, body = read_original(
                worker.metrics["original_receipt"]["id"],
                root=worker.original_response_root,
            )
            self.assertEqual(body, raw)
            self.assertEqual(retained["request_scope"], params)
            self.assertNotIn("polymarket", params["bookmakerID"].split(","))
            attempt = ingress.metrics["recent_sgo_preparations"][-1]
            self.assertEqual(attempt["transaction_retries"], int(retry))
            self.assertEqual(attempt["dashboard_offers"], 2)
            self.assertEqual(attempt["dashboard_published_offers"], 0)
            with ledger._connect() as ledger_db:
                (trace,) = ledger_db.execute(
                    """SELECT t.query,t.response_sha256,r.charged
                    FROM sgo_request_trace t JOIN sgo_object_reservation r ON r.id=t.reservation_id
                    WHERE t.reservation_id=?""",
                    (page.attempt_id,),
                )
            self.assertEqual(json.loads(trace[0]), params)
            self.assertEqual(trace[1:], (page.receipt_sha256, 1))
            with self.connect() as db:
                self.assertEqual(read_head(db), before)
                (pending,) = db.execute(
                    """SELECT revision,completed,receipt_id FROM native_trading_reference_pending
                    WHERE event_id=%s AND receipt_sha256=%s""",
                    (fixture_event, page.receipt_sha256),
                )
                (indexed,) = db.execute(
                    """SELECT p.request_scope,r.receipt_sha256
                    FROM market_pull_receipt r JOIN market_pull p USING(pull_id)
                    WHERE r.attempt_id=%s""",
                    (page.attempt_id,),
                )
                (saved_item,) = db.execute(
                    """SELECT destinations FROM receipt_audit_item
                    WHERE receipt_id=%s AND locator=%s""",
                    ("sgo:" + page.attempt_id, fixture_event),
                )
                admission = db.execute(
                    """SELECT admitted_at FROM delivery_clock
                    WHERE provider='sportsgameodds' AND league='NBA' AND received_at=%s""",
                    (received,),
                ).fetchone()["admitted_at"]
            self.assertEqual(
                indexed, dict(request_scope=params, receipt_sha256=page.receipt_sha256)
            )
            self.assertFalse(pending["completed"])
            self.assertEqual(pending["receipt_id"], "sgo:" + page.attempt_id)
            commit, committed = await asyncio.to_thread(drain_fixture_references)
            paid_committed = datetime.fromisoformat(attempt["sql_committed_at"])
            self.assertLess(paid_committed, committed)
            self.assertEqual(commit["book"], before["book"])
            self.assertEqual(commit["reference_delivery_revision"], pending["revision"])
            witness = commit["sgo_delivery"]
            self.assertEqual(datetime.fromisoformat(witness["received_at"]), received)
            self.assertEqual(witness["receipt_sha256"], attempt["receipt_sha256"])
            self.assertEqual(witness["receipt_id"], pending["receipt_id"])
            inputs = witness["inputs"]
            self.assertTrue(inputs)
            with self.connect() as db:
                confirmed = db.execute(
                    """SELECT id,revision,facts->'available' available,
                        to_timestamp(checked_order) checked_at FROM sgo_quote_revision
                    WHERE id=ANY(%s) AND is_current AND checked_receipt_sha256=%s""",
                    (list(inputs), page.receipt_sha256),
                ).fetchall()
            self.assertEqual({item["checked_at"] for item in confirmed}, {received})
            self.assertEqual(
                {
                    item["id"]: (item["revision"], item["available"])
                    for item in confirmed
                },
                {
                    identity: (item["revision"], item["available"])
                    for identity, item in inputs.items()
                },
            )
            self.assertEqual(
                {item["kind"] for item in inputs.values()}, {"committed_reference"}
            )
            destinations = saved_item["destinations"]
            indexed_inputs = {
                link["id"]: link["revision"]
                for link in destinations["links"]
                if link["kind"] == "reference"
            }
            self.assertTrue(
                set(inputs).issubset({item["id"] for item in prepare_page(page)}),
                (set(inputs), set(indexed_inputs)),
            )
            self.assertTrue(set(inputs).issubset(indexed_inputs))
            for identity in inputs.keys() & indexed_inputs.keys():
                self.assertEqual(inputs[identity]["revision"], indexed_inputs[identity])
            return commit["row"], {
                "receipt_ms": received.timestamp() * 1000,
                "checked_at": received.isoformat(),
                "commit_ms": committed.timestamp() * 1000,
                "paid_commit_ms": paid_committed.timestamp() * 1000,
                "sql_lock_ms": attempt["sql_lock_wait_seconds"] * 1000,
                "receipt_id": "sgo:" + page.attempt_id,
                "pull_id": page.pull_id,
                "digest": page.receipt_sha256,
                "original_id": worker.metrics["original_receipt"]["id"],
                "books": params["bookmakerID"].split(","),
                "sql_retry_history": attempt["retry_attempts"],
                "sql_admitted_at": admission.isoformat(),
            }

        def history_url(row):
            return "data?" + urlencode(
                dict(
                    market=row["market_id"],
                    pull=row["pull_id"],
                    offer=row["id"],
                    revision=row["revision"],
                    sport=row["league"],
                    family=row["family"],
                )
            )

        held_scope = dict(sport="NCAAF", prefix="abcdef")
        focused_admitted, release_focused = Event(), Event()
        read_dashboard = native_trading.dashboard

        def hold_scoped_read(db, **kwargs):
            if kwargs.get("update_scope") == held_scope:
                focused_admitted.set()
                if not release_focused.wait(8):
                    raise RuntimeError("Scoped read fixture waited for its release")
            return read_dashboard(db, **kwargs)

        self.enterContext(patch.object(native_trading, "dashboard", hold_scoped_read))
        provider = InjectedTestProvider()
        provider.status = lambda: {}
        provider_http = self.enterContext(
            patch(
                "aiohttp.ClientSession._request",
                side_effect=AssertionError("Web read dispatched HTTP"),
            )
        )

        with patch("app.dashboard.research_api.connect", self.connect):
            app = create_app(provider, owner())
        async with TestServer(app) as server, async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            context = await browser.new_context(
                viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
            )
            tab = await context.new_page()
            details = await context.new_page()
            await instrument(tab, initial["id"], "dashboard")
            origin = str(server.make_url("/"))
            external, responses, full_reads = [], [], []
            response_clocks = {}
            live_statuses = []

            def board_offers(packet):
                for key in (
                    "rows",
                    "tracked_offers",
                    "positive_offers",
                    "ranked_offers",
                ):
                    for offer in packet.get(key, ()):
                        yield offer
                        yield from offer.get("other_quotes", ())

            def record_response(response):
                endpoint = urlparse(response.url).path
                # Attribute board observations only to Markets and quote checks
                # only to the page with its inspector open.
                if (endpoint == "/api/research/dashboard-liquidity") != (
                    response.frame.page == details
                ):
                    return
                if response.ok and endpoint in (
                    "/api/research/dashboard",
                    "/api/research/dashboard-live",
                    "/api/research/dashboard-liquidity",
                ):
                    responses.append(response)
                    response_clocks[response] = (
                        datetime.now(timezone.utc).timestamp() * 1000
                    )

            tab.context.on(
                "request",
                lambda value: (
                    external.append(value.url)
                    if not value.url.startswith(origin)
                    else None
                ),
            )
            tab.context.on("response", record_response)
            tab.on(
                "response",
                lambda value: (
                    live_statuses.append(value.status)
                    if urlparse(value.url).path == "/api/research/dashboard-live"
                    else None
                ),
            )
            tab.on(
                "request",
                lambda value: (
                    full_reads.append(value)
                    if urlparse(value.url).path == "/api/research/dashboard"
                    else None
                ),
            )
            unscoped = await tab.request.get(
                origin + "api/research/dashboard-live?view=upcoming"
            )
            self.assertEqual(unscoped.status, 503)
            self.assertIn("capacity reached", (await unscoped.json())["error"])
            await tab.goto(origin)
            quote = f'td[data-label="Bet"] button[data-exact-quote*="{initial["id"]}"]'
            row = tab.locator(f"#dashboard-rows tr:has({quote})")
            evidence = row.locator(quote)
            fair = row.locator('td[data-label="Fair odds"]')
            ev = row.locator('td[data-label="Recorded EV"]')
            await expect(evidence).to_have_attribute("data-exact-quote", exact(initial))
            await expect(fair.locator(".dashboard-fair-value")).to_have_text(
                initial["display"]["fair_odds"]
            )
            await expect(fair.get_by_text("FanDuel", exact=True)).to_be_visible()
            first_page, second_page = [
                await (
                    await tab.request.get(
                        origin
                        + f"api/research/dashboard?view=upcoming&live=1&offset={offset}&limit=50"
                    )
                ).json()
                for offset in (0, 50)
            ]
            self.assertEqual(first_page["total"], second_page["total"])
            self.assertEqual(first_page["rows"][0]["id"], initial["id"])
            self.assertFalse(
                {item["ranked_bet_id"] for item in first_page["rows"]}.intersection(
                    item["ranked_bet_id"] for item in second_page["rows"]
                )
            )
            # Keep keyboard focus on the exact Markets offer throughout repricing.
            await evidence.focus()
            await row.evaluate("element => window.originalRow = element")
            await open_details(details, origin, initial)
            inspector = details.locator("#dashboard-inspector-content")
            original = details.locator("#dashboard-inspector-evidence details").filter(
                has_text="Originally opened quote"
            )
            await expect(inspector).to_have_attribute(
                "data-current-exact", exact(initial)
            )
            await row.evaluate("element => element.scrollIntoView({block: 'center'})")
            await expect(ev).to_be_in_viewport()
            await expect(inspector).to_be_in_viewport()
            opened = await original.text_content()
            self.assertIn("Original", opened)

            def scoped_busy(response):
                return (
                    urlparse(response.url).path == "/api/research/dashboard-live"
                    and response.status == 503
                    and response.headers.get("retry-after") == "1"
                )

            async def occupy_focused_admission():
                while not release_focused.is_set():
                    response = await tab.request.get(
                        origin
                        + "api/research/dashboard-live?update_sport=NCAAF&update_prefix=abcdef"
                    )
                    if not scoped_busy(response):
                        return response
                    await asyncio.sleep(0.025)

            held = asyncio.create_task(occupy_focused_admission())
            try:
                self.assertTrue(await asyncio.to_thread(focused_admitted.wait, 5))
                before_busy = len(full_reads)
                # The inspector also runs a Markets reader. Make both readers
                # observe both refusals and start recovery together. Otherwise
                # one can occupy the slot with a split read while the other's
                # retry is backing off. Leave liquidity requests independent.
                async with (
                    tab.expect_response(scoped_busy),
                    details.expect_response(scoped_busy),
                ):
                    unchanged, reconfirmed = await commit_reference(deepcopy(schedule))
                async with (
                    tab.expect_response(scoped_busy),
                    details.expect_response(scoped_busy),
                ):
                    await details.wait_for_function(
                        "at => window.replayInspector?.preview_offer?.reference_checked_at === at",
                        arg=reconfirmed["checked_at"],
                    )
                    await expect(evidence).to_have_attribute(
                        "data-exact-quote", exact(initial)
                    )
                delayed = re.compile(r"Live updates delayed for .*\bNBA\b")
                for surface in (tab, details):
                    await expect(surface.locator("#dashboard-status")).to_contain_text(
                        delayed
                    )
                self.assertEqual(len(full_reads), before_busy)
                recovery = asyncio.Barrier(2)

                async def recover_together(route):
                    await asyncio.wait_for(recovery.wait(), timeout=3)
                    await route.continue_()

                await context.route(
                    "**/api/research/dashboard-live?*update_sport=NBA*",
                    recover_together,
                    times=2,
                )
            finally:
                release_focused.set()
                held_response = await held
            self.assertTrue(held_response and held_response.ok)
            await expect(evidence).to_have_attribute(
                "data-exact-quote", exact(unchanged)
            )
            self.assertEqual(len(full_reads), before_busy)
            await expect(inspector).to_have_attribute(
                "data-current-exact", exact(unchanged)
            )
            await expect(inspector).to_contain_text("Sportsbook checked")
            await expect(inspector).to_contain_text("Sportsbook price")
            await details.wait_for_function(
                "at => window.replayInspector?.preview_offer?.reference_as_of === at",
                arg=initial["reference_as_of"],
            )
            self.assertNotEqual(unchanged["revision"], initial["revision"])
            self.assertEqual(unchanged["display"], initial["display"])
            self.assertTrue(
                await row.evaluate("element => element === window.originalRow")
            )

            event_id = schedule["data"][0]["eventID"]
            data_tab = await browser.new_page(
                viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
            )
            data_reads = []
            data_tab.on(
                "response",
                lambda response: (
                    data_reads.append(response)
                    if response.ok
                    and urlparse(response.url).path == "/api/research/data-upcoming"
                    else None
                ),
            )
            await data_tab.goto(origin + "data")
            game = data_tab.locator(f'[data-upcoming-id="{event_id}"]')

            async def same_current_values(expected, *, list_view=False):
                revision = expected["revision"]
                await expect(
                    data_tab.locator(f'[data-offer-revision="{revision}"]')
                ).to_be_visible()
                data_offer = None
                for response in reversed(data_reads):
                    query = parse_qs(urlparse(response.url).query)
                    if bool(query.get("event")) == list_view:
                        continue
                    packet = await response.json()
                    self.assertEqual(packet["provider_requests"], 0)
                    self.assertEqual(packet["scheduled_calculations"], 0)
                    data_offer = next(
                        (
                            offer
                            for game in packet["rows"]
                            if game["id"] == event_id
                            for offer in game["markets"]["spread"]["main"]
                            if (offer["offer_id"], offer["revision"])
                            == (expected["id"], revision)
                        ),
                        None,
                    )
                    if data_offer:
                        break
                self.assertIsNotNone(data_offer, revision)
                dashboard_offer = None
                for response in reversed(responses):
                    if (
                        urlparse(response.url).path
                        == "/api/research/dashboard-liquidity"
                    ):
                        continue
                    packet = await response.json()
                    dashboard_offer = next(
                        (
                            offer
                            for offer in board_offers(packet)
                            if offer["id"] == expected["id"]
                            and offer["revision"] == revision
                        ),
                        None,
                    )
                    if dashboard_offer:
                        break
                self.assertIsNotNone(dashboard_offer, revision)
                preview = await details.evaluate("window.replayInspector.preview_offer")
                self.assertEqual(preview["revision"], revision)
                for mark in (dashboard_offer, preview):
                    self.assertEqual(
                        int(mark["display"]["posted_odds"]), data_offer["american"]
                    )
                    self.assertEqual(
                        mark["display"]["fair_odds"], data_offer["fair_odds"]
                    )
                    self.assertEqual(
                        Fraction(mark["calculation"]["net_ev_ratio"]),
                        Fraction(data_offer["ev"]),
                    )
                    self.assertEqual(
                        mark["calculation"]["basis_usd"],
                        data_offer["basis"]["basis_usd"],
                    )

            await same_current_values(unchanged, list_view=True)
            await game.get_by_role("link").click()
            await same_current_values(unchanged)

            # A pinned row updates on the first successful split. Both tabs must
            # finish all splits to clear the two forced refusals and their backoff
            # before testing an independent price change and source interruption.
            for surface in (tab, details):
                await expect(surface.locator("#dashboard-status")).not_to_contain_text(
                    delayed, timeout=15000
                )
            changed_page = deepcopy(schedule)
            books = changed_page["data"][0]["odds"]["points-home-game-sp-home"][
                "byBookmaker"
            ]
            books["fanduel"].update(
                odds="+120", lastUpdatedAt=datetime.now(timezone.utc).isoformat()
            )
            changed, changed_commit = await commit_reference(changed_page, retry=True)
            self.assertNotEqual(
                changed["display"]["net_ev"], initial["display"]["net_ev"]
            )
            await expect(evidence).to_have_attribute("data-exact-quote", exact(changed))
            await expect(inspector).to_have_attribute(
                "data-current-exact", exact(changed)
            )
            await same_current_values(changed)
            await data_tab.get_by_role("button", name="Back to games").click()
            await same_current_values(changed, list_view=True)
            await tab.bring_to_front()
            for page in (tab, details):
                await wait_frame(page, exact(changed), withdrawn=False)

            await asyncio.to_thread(
                ingress.prepare,
                dict(
                    type="sgo_status",
                    source="sportsgameodds",
                    state="unavailable",
                    reason_code="fixture_feed_interrupted",
                    reason="Fixture feed interrupted.",
                ),
                self.service.states,
            )
            # The exact price survives the source interruption, while
            # previously calculated EV is dated evidence only.
            last_known = "Sportsbook feed interrupted"
            await expect(ev).to_contain_text("Saved EV")
            await expect(fair).to_contain_text(last_known)
            await expect(inspector).to_contain_text("EV unavailable.")
            await expect(
                inspector.locator(".dashboard-amount-summary")
            ).not_to_contain_text("%")
            await expect(evidence).to_have_attribute("data-exact-quote", exact(changed))
            await expect(inspector).to_have_attribute(
                "data-current-exact", exact(changed)
            )

            withdrawn_page = deepcopy(changed_page)
            books = withdrawn_page["data"][0]["odds"]["points-home-game-sp-home"][
                "byBookmaker"
            ]
            for name in ("fanduel", "draftkings"):
                books[name]["available"] = False
            scroll_before_withdrawal = await tab.evaluate("scrollY")
            scope_reads = asyncio.Queue()
            tab.on("response", scope_reads.put_nowait)
            withdrawn, withdrawn_commit = await commit_reference(withdrawn_page)
            self.assertIsNone(withdrawn["display"]["net_ev"])
            await expect(evidence).to_have_attribute(
                "data-exact-quote", exact(withdrawn)
            )
            await expect(ev).to_contain_text("Saved EV")
            await expect(ev).not_to_contain_text(last_known)
            await expect(fair).to_contain_text("Saved fair odds")
            await expect(fair).to_contain_text(
                re.compile(r"sportsbook reference", re.I)
            )
            await expect(inspector).to_have_attribute(
                "data-current-exact", exact(withdrawn)
            )
            await expect(inspector).to_contain_text("EV unavailable.")
            await expect(
                inspector.locator(".dashboard-amount-summary")
            ).not_to_contain_text("%")
            await expect(original).to_have_text(opened)
            self.assertEqual(await tab.evaluate("scrollY"), scroll_before_withdrawal)
            self.assertTrue(
                await row.evaluate("element => element === window.originalRow")
            )
            self.assertTrue(
                await tab.evaluate(
                    "innerWidth === 390 && document.documentElement.scrollWidth === innerWidth"
                )
            )
            await details.wait_for_function(
                "revision => window.replayInspector?.preview_offer?.revision === revision",
                arg=withdrawn["revision"],
            )

            # Every split can refresh a pin. Only the covering split owns
            # removal from and re-entry into the positive list.
            async def positive_ids(current):
                async with asyncio.timeout(10):
                    while True:
                        response = await scope_reads.get()
                        if (
                            not response.ok
                            or urlparse(response.url).path
                            != "/api/research/dashboard-live"
                        ):
                            continue
                        packet = await response.json()
                        scope = packet.get("update_scope", {})
                        if (
                            scope.get("sport") == "NBA"
                            and scope.get("family", "spread") == "spread"
                            and scope.get("venue", "novig") == "novig"
                            and current["id"].startswith(scope.get("prefix", ""))
                            and any(
                                exact(offer) == exact(current)
                                for offer in packet["tracked_offers"]
                            )
                        ):
                            return {offer["id"] for offer in packet["positive_offers"]}

            self.assertNotIn(withdrawn["id"], await positive_ids(withdrawn))
            packets = [await response.json() for response in responses]
            self.assertFalse(external)
            self.assertTrue(packets)
            self.assertTrue(any(packet.get("total", 0) > 512 for packet in packets))
            self.assertGreaterEqual(live_statuses.count(503), 2)
            self.assertTrue(
                all(
                    packet["provider_requests"] == packet["scheduled_calculations"] == 0
                    for packet in packets
                )
            )
            matching = [
                packet
                for packet in packets
                if (
                    (packet.get("result", {}).get("preview_offer") or {}).get(
                        "revision"
                    )
                    == withdrawn["revision"]
                )
            ]
            self.assertTrue(matching)
            depth = matching[-1]["result"]["liquidity"]
            self.assertIsNone(depth["modeled_net_ev"])
            self.assertEqual(depth["price_limit_policy"], "posted_ask")
            self.assertEqual(
                depth["limit_price"], withdrawn["posted"]["native_price_probability"]
            )
            self.assertEqual(depth["target_profit_usd"], "25")
            self.assertEqual(
                Fraction(depth["at_price_liquidity"]["total_purchase_usd"]), 600
            )
            await expect(inspector).to_contain_text("$600.00 total displayed")
            await expect(
                row.locator(".market-size .dashboard-book-cue")
            ).to_contain_text("$600.00")
            for page in (tab, details):
                await wait_frame(page, exact(withdrawn), withdrawn=True)
            frames = await tab.evaluate("replayFrames") + await details.evaluate(
                "replayFrames"
            )
            marks = await tab.evaluate("replayDelivery") + await details.evaluate(
                "replayDelivery"
            )
            measurements = {}
            for kind, committed_row, clocks in (
                ("price_change", changed, changed_commit),
                ("withdrawal", withdrawn, withdrawn_commit),
            ):
                first_frames, first_visible = {}, {}
                for frame in frames:
                    if frame.get("exact") == exact(committed_row):
                        first_frames.setdefault(frame["surface"], frame)
                        if frame["visible"]:
                            first_visible.setdefault(frame["surface"], frame)
                self.assertEqual(set(first_frames), {"dashboard", "inspector"})
                receipt, committed = clocks["receipt_ms"], clocks["commit_ms"]
                browser_responses = {}
                for response, packet in zip(responses, packets):
                    route = urlparse(response.url).path
                    if route == "/api/research/dashboard-liquidity":
                        quotes = (
                            (packet.get("result") or {}).get("preview_offer") or {},
                        )
                        surface = "inspector"
                    else:
                        quotes = board_offers(packet)
                        surface = "dashboard"
                    if any(
                        quote.get("revision") == committed_row["revision"]
                        for quote in quotes
                    ):
                        browser_responses.setdefault(surface, []).append(
                            dict(
                                route=route,
                                at_ms=response_clocks[response],
                                operation_id=packet.get("operation_id"),
                            )
                        )
                self.assertEqual(set(browser_responses), set(first_frames))
                exact_visible_marks = {
                    surface: [
                        mark["detail"]
                        for mark in marks
                        if mark["name"] == f"predict-{surface}-visible"
                        and committed_row["revision"] in mark["detail"]["revisions"]
                        and any(
                            reply["operation_id"] == mark["detail"]["operation_id"]
                            for reply in browser_responses[surface]
                        )
                    ]
                    for surface in first_frames
                }
                if kind == "price_change":
                    self.assertIn("dashboard", first_visible)
                    self.assertLess(first_visible["dashboard"]["at"] - receipt, 5000)
                    self.assertTrue(
                        any(
                            reply["route"] == "/api/research/dashboard-live"
                            for reply in browser_responses["dashboard"]
                        )
                    )
                    self.assertTrue(exact_visible_marks["dashboard"], marks[-8:])
                    self.assertTrue(exact_visible_marks["inspector"], marks[-8:])
                measurements[kind] = dict(
                    receipt={
                        key: value
                        for key, value in clocks.items()
                        if not key.endswith("_ms")
                    },
                    revision=committed_row["revision"],
                    browser_responses=browser_responses,
                    viewport_marks=exact_visible_marks,
                    receipt_to_commit_ms=round(committed - receipt, 1),
                    receipt_to_paid_commit_ms=round(
                        clocks["paid_commit_ms"] - receipt, 1
                    ),
                    paid_commit_to_native_commit_ms=round(
                        committed - clocks["paid_commit_ms"], 1
                    ),
                    sql_lock_ms=round(clocks["sql_lock_ms"], 1),
                    in_viewport={
                        surface: frame["visible"]
                        for surface, frame in first_frames.items()
                    },
                    commit_to_frame_ms={
                        surface: round(frame["at"] - committed, 1)
                        for surface, frame in first_frames.items()
                    },
                    receipt_to_frame_ms={
                        surface: round(frame["at"] - receipt, 1)
                        for surface, frame in first_frames.items()
                    },
                    receipt_to_visible_frame_ms={
                        surface: round(first_visible[surface]["at"] - receipt, 1)
                        if surface in first_visible
                        else None
                        for surface in first_frames
                    },
                )
            for name in ("fanduel", "draftkings"):
                books[name].update(
                    available=True, lastUpdatedAt=datetime.now(timezone.utc).isoformat()
                )
            restored, _ = await commit_reference(withdrawn_page)
            await expect(evidence).to_have_attribute(
                "data-exact-quote", exact(restored)
            )
            await expect(inspector).to_have_attribute(
                "data-current-exact", exact(restored)
            )
            self.assertIn(restored["id"], await positive_ids(restored))
            tab.remove_listener("response", scope_reads.put_nowait)
            await expect(
                tab.locator("#dashboard-new-list button").first
            ).to_contain_text("Novig")
            # Data reopens the withdrawn revision while Markets and quote details
            # have already advanced to a successful later one.
            for width in (1113, 390):
                history = await browser.new_page(
                    viewport={"width": width, "height": 844}
                )
                await history.goto(origin + history_url(withdrawn))
                await history.get_by_text("Source records", exact=True).click()
                await expect(
                    history.get_by_text("Published in Predict", exact=True)
                ).to_be_visible()
                await expect(
                    history.get_by_text("Saved EV", exact=True)
                ).to_be_visible()
                await expect(
                    history.get_by_text("EV unavailable", exact=True)
                ).to_be_visible()
                self.assertTrue(
                    await history.evaluate(
                        "document.documentElement.scrollWidth === innerWidth"
                    )
                )
                await history.close()

            # A new native ask has a new EV at the same exact instrument.
            renewed_at = datetime.now(timezone.utc)
            self.at = renewed_at
            self.state.write(self.service)
            with self.connect() as db:
                _, short_book = native_book(db, renewed_at)
                short_book["_record"]["comparison_source_metadata"]["alternate"] = False
                short_book.update(
                    valid_until=(renewed_at + timedelta(seconds=5)).isoformat(),
                    levels=[dict(price=".31", quantity="100000")],
                    sequence=book["sequence"] + 1,
                )
                self.assertEqual(
                    native_trading.publish(
                        db, {"short": production_receipt(short_book)}, at=renewed_at
                    )["published"],
                    1,
                )
                native_committed = datetime.now(timezone.utc)
                native = db.execute(
                    """SELECT s.payload FROM native_trading_offer o
                       JOIN native_trading_snapshot s ON s.id=o.snapshot_id WHERE o.id=%s""",
                    (initial["id"],),
                ).fetchone()["payload"]
            short = native["row"]
            self.assertEqual(short["times"]["received_at"], renewed_at.isoformat())
            self.assertEqual(
                Fraction(short["posted"]["native_price_probability"]), Fraction(".31")
            )
            self.assertNotEqual(
                short["calculation"]["net_ev_percent"],
                restored["calculation"]["net_ev_percent"],
            )
            published_ev = (
                format(
                    float(Fraction(native["dashboard_calculation"]["net_ev_percent"])),
                    "+.2f",
                )
                + "%"
            )
            posted = row.locator('td[data-label="Posted odds"]')
            await expect(evidence).to_have_attribute("data-exact-quote", exact(short))
            await expect(inspector).to_have_attribute(
                "data-current-exact", exact(short)
            )
            current_odds = f"3.23x ({short['display']['posted_odds']})"
            await expect(posted).to_contain_text(current_odds)
            await expect(ev).to_contain_text(published_ev)
            await expect(details.locator("#dashboard-odds-comparison")).to_contain_text(
                current_odds
            )
            await expect(
                inspector.locator(".dashboard-amount-summary")
            ).to_contain_text(published_ev)
            await expect(inspector).to_contain_text("$310.00 total displayed")
            await expect(
                row.locator(".market-size .dashboard-book-cue")
            ).to_contain_text("$310.00")
            for page in (tab, details):
                await wait_frame(page, exact(short), withdrawn=False)
            frames = await tab.evaluate("replayFrames") + await details.evaluate(
                "replayFrames"
            )
            first_native_frames = {}
            for frame in frames:
                if frame.get("exact") == exact(short):
                    first_native_frames.setdefault(frame["surface"], frame["at"])
            measurements["native_price"] = dict(
                game=short["game"],
                venue=short["venue"],
                bet=short["selection_label"],
                line=short["line"],
                revision=short["revision"],
                previous_ask="30%",
                ask="31%",
                ev=published_ev,
                source_at=short["times"]["source_at"],
                received_at=short["times"]["received_at"],
                committed_observed_at=native_committed.isoformat(),
                commit_to_frame_ms={
                    surface: round(frame - native_committed.timestamp() * 1000, 1)
                    for surface, frame in first_native_frames.items()
                },
            )
            await tab.wait_for_function(
                "deadline => Date.now() > Date.parse(deadline)",
                arg=short_book["valid_until"],
            )
            await expect(
                row.locator(".market-size .dashboard-book-cue")
            ).to_contain_text("Recheck before execution")
            await expect(ev).to_contain_text(published_ev)
            await expect(details.locator("#dashboard-odds-comparison")).to_contain_text(
                "Venue ask"
            )
            await expect(details.locator("#dashboard-odds-comparison")).to_contain_text(
                published_ev
            )
            await expect(inspector).not_to_have_attribute(
                "data-current-exact", re.compile(".+")
            )
            await expect(inspector).not_to_contain_text("total displayed")
            await tab.get_by_role("button", name="Refresh Dashboard").click()
            await expect(evidence).to_have_attribute("data-exact-quote", exact(short))
            await expect(
                row.locator(".market-size .dashboard-book-cue")
            ).to_contain_text("Recheck before execution")
            await expect(ev).to_contain_text(published_ev)
            history = await browser.new_page(viewport={"width": 1113, "height": 844})
            await history.goto(origin + history_url(short))
            await history.get_by_text("Source records", exact=True).click()
            await expect(
                history.get_by_text("Published Dashboard EV", exact=True)
            ).to_be_visible()
            await expect(
                history.locator(".market-inspector-summary").get_by_text(
                    published_ev, exact=True
                )
            ).to_be_visible()
            await history.close()
            async with tab.expect_response(
                lambda response: (
                    response.ok
                    and urlparse(response.url).path == "/api/research/dashboard"
                    and parse_qs(urlparse(response.url).query).get("sport") == ["NBA"]
                )
            ) as filter_read:
                await tab.get_by_role(
                    "combobox", name="Sport", exact=True
                ).select_option("NBA")
            filtered = await (await filter_read.value).json()
            await expect(tab.locator("#dashboard-applied")).to_contain_text("NBA")
            self.assertTrue(all(item["league"] == "NBA" for item in filtered["rows"]))
            self.assertEqual(filtered["provider_requests"], 0)
            self.assertEqual(filtered["scheduled_calculations"], 0)
            provider_http.assert_not_awaited()
            print(json.dumps(dict(sgo_frames=measurements)))
            await browser.close()

    async def test_ordinary_novig_book_reaches_open_markets_and_verifies_current_depth(
        self,
    ):
        from email.utils import format_datetime
        import json
        from os import environ

        import httpx
        from aiohttp.test_utils import TestServer
        from playwright.async_api import async_playwright, expect

        from app.collection.native_trading import NativeTrading
        from app.collection.native_trading_novig import bindings
        from app.collection.novig_experiment_depth import (
            EVENTS_PATH,
            MARKETS_PATH,
            NovigExperimentDepth,
        )
        from app.dashboard.prepared_views import PreparedViews
        from app.dashboard.workspace_app import create_app
        from app.storage.native_trading import PUBLICATION_LOCK
        from app.storage.store import stamp
        from tests.current_fixture import InjectedTestProvider
        from tests.pregame_fixture import page as sgo_page
        from tests.test_current_state import owner
        from tests.test_execution_framework import PHASE_TERMS
        from tests.test_novig_experiment_depth import receipt, uid

        def now():
            return datetime.now(timezone.utc)

        self.at = now()
        starts = (self.at + timedelta(hours=1)).replace(microsecond=0)
        reference_at = self.at - timedelta(minutes=2)
        schedule = json.loads(
            json.dumps(sgo_page())
            .replace(
                "2026-11-17T19:59:00Z",
                (reference_at - timedelta(minutes=1)).isoformat(),
            )
            .replace("2026-11-17T21:00:00Z", starts.isoformat())
        )
        self.service.globally_stopped = False
        self.service.paused_sources = set()
        self.service.sink = SimpleNamespace(sgo_monitor_admission_idle=Event())
        self.state.write(self.service)
        with self.connect() as db:
            db.execute(
                "TRUNCATE native_trading_offer,native_trading_book_summary,native_trading_snapshot"
            )
            with patch("tests.pregame_fixture.AT", reference_at.isoformat()):
                self.ingest(db, schedule)

        event_id, market_id, home, away = (uid(index) for index in range(1, 5))
        event = dict(
            eventId=event_id,
            league="NBA",
            startsTs=int(starts.timestamp() * 1000),
            status="OPEN_PREGAME",
            description="Milwaukee Bucks @ Orlando Magic",
        )
        market = dict(
            eventId=event_id,
            marketId=market_id,
            marketType="SPREAD",
            status="OPEN",
            period="full_game",
            startsTs=event["startsTs"],
            strike="-1.5",
            voids="FMV",
            fee=PHASE_TERMS,
            outcomes=[
                dict(
                    outcomeId=home,
                    subjectId=uid(5),
                    name="Orlando Magic -1.5",
                    side="HOME",
                    status="TBD",
                ),
                dict(
                    outcomeId=away,
                    subjectId=uid(6),
                    name="Milwaukee Bucks +1.5",
                    side="AWAY",
                    status="TBD",
                ),
            ],
        )
        sequence, opposite_bid, quantity = 10, "0.70", 20000
        requests = []

        def public_response(request):
            assert request.method == "GET"
            requests.append(request.url.path)
            body = {
                f"{EVENTS_PATH}/{event_id}": event,
                f"{MARKETS_PATH}/{market_id}": market,
                f"{MARKETS_PATH}/{market_id}/book": dict(
                    marketId=market_id,
                    seq=sequence,
                    orders={
                        away: [dict(price=opposite_bid, qty=quantity, orderId=uid(7))]
                        if quantity
                        else [],
                        home: [dict(price="0.20", qty=10000, orderId=uid(8))],
                    },
                ),
            }[request.url.path]
            return httpx.Response(
                200,
                json=body,
                headers={
                    "date": format_datetime(now(), usegmt=True),
                    "cache-control": "public, max-age=5",
                },
            )

        def production():
            return NovigExperimentDepth(transport=httpx.MockTransport(public_response))

        worker = NativeTrading(
            SimpleNamespace(service=self.service, _near_checkpoint=lambda: False),
            connector=self.connect,
            now=now,
        )

        async def collect():
            # Each fixture poll starts with its own current catalog observation.
            # Time spent inspecting the previous sequence must not age this one.
            proof = dict(
                receipt(now(), limit=60),
                status=200,
                source="novig_public_v3",
                path=MARKETS_PATH,
                sha256="1" * 64,
            )
            plan = bindings(
                event,
                {market_id: dict(market, receipt=proof)},
                proof,
                at=now(),
                dashboard=True,
            )
            self.assertEqual(len(plan), 2)
            # A paid receipt and unrelated catalog transaction are both in flight.
            with self.connect() as catalog, catalog.transaction():
                catalog.execute("SELECT pg_advisory_xact_lock(%s)", (PUBLICATION_LOCK,))
                async with production() as client:
                    await asyncio.wait_for(
                        worker.read_novig(client, plan, now() + timedelta(seconds=4)), 4
                    )
                with self.connect() as db:
                    head = db.execute(
                        """
                        SELECT o.id,o.snapshot_id,o.book,s.payload->'row' AS row
                        FROM native_trading_offer o JOIN native_trading_snapshot s ON s.id=o.snapshot_id
                        WHERE o.native_market_id=%s AND o.native_outcome_id=%s
                        """,
                        (market_id, home),
                    ).fetchone()
                    self.assertIsNotNone(head)
                    self.assertEqual(head["book"]["sequence"], sequence)
                    self.assertEqual(
                        stamp(head["row"]["reference_checked_at"]), reference_at
                    )
                    self.assertGreater(stamp(head["book"]["valid_until"]), now())
                    return head, worker.progress["novig_detail_publications"][-1]

        provider = InjectedTestProvider()
        provider.database_mode = True
        provider.status = lambda: {}
        initial, _ = await collect()
        reported = {"dashboard": set(), "games": set()}

        def watch_view(surface, response):
            if (
                urlparse(response.url).path == "/api/research/dashboard-visible"
                and response.ok
            ):
                reported[surface].update(response.request.post_data_json)

        with (
            patch("app.dashboard.research_api.connect", self.connect),
            patch("app.dashboard.workspace_collection.connect", self.connect),
            patch("app.dashboard.novig_verify.connect", self.connect),
            patch("app.dashboard.novig_verify.NovigExperimentDepth", production),
        ):
            prepared = PreparedViews(
                self.enterContext(TemporaryDirectory(prefix="predict-novig-board-"))
            )
            app = create_app(provider, owner(), prepared=prepared)
            async with TestServer(app) as server, async_playwright() as playwright:
                browser = await playwright.chromium.launch()
                tab = await browser.new_page(viewport=dict(width=1280, height=850))
                tab.on("response", lambda response: watch_view("dashboard", response))
                # The browser register rotates after 16 marks. Preserve the first
                # paint even if a repaint rotates it out before the assertion.
                observe_paints = """window.novigPaints = [];
                  new PerformanceObserver(list => {
                    for (const entry of list.getEntries()) {
                      if (entry.name === 'predict-dashboard-visible' || entry.name === 'predict-games-visible')
                        window.novigPaints.push(entry);
                    }
                  }).observe({type:'mark'});"""
                await tab.add_init_script(observe_paints)
                await tab.add_init_script("""window.EventSource = class extends EventSource {
                  constructor(...args) {
                    super(...args);
                    this.addEventListener('message', event => {
                      if (JSON.parse(event.data).ready) window.novigWatchReady = true;
                    });
                  }
                };""")
                await tab.goto(str(server.make_url("/")))
                row = tab.locator("#dashboard-rows tr").filter(
                    has=tab.locator(f'[data-exact-quote*="{initial["id"]}"]')
                )
                await expect(row).to_be_visible()
                await expect(row).to_contain_text("(+233)")
                await expect(row).to_contain_text("$60.00")
                await row.scroll_into_view_if_needed()
                await tab.wait_for_function("window.novigWatchReady === true")
                sequence, opposite_bid, quantity = 11, "0.65", 16000
                updated, timing = await collect()
                await expect(row.locator("[data-exact-quote]").first).to_have_attribute(
                    "data-exact-quote", re.compile(updated["snapshot_id"]), timeout=3500
                )
                await expect(row).to_contain_text("(+186)")
                await expect(row).to_contain_text("$56.00")
                await expect(row).to_contain_text("16,000 contracts at 35¢")
                await expect(row).not_to_contain_text("Last known price")
                await expect(row.locator(".dashboard-book-cue")).to_be_in_viewport()
                delivery = await tab.wait_for_function(
                    """revision => window.novigPaints.find(mark => mark.name === 'predict-dashboard-visible'
                    && mark.detail.revisions.includes(revision))?.detail""",
                    arg=updated["snapshot_id"],
                    timeout=3000,
                )
                delivery = await delivery.json_value()
                witness = next(
                    item
                    for item in delivery["novig"]
                    if item["revision"] == updated["snapshot_id"]
                )
                self.assertEqual(witness["book_sequence"], sequence)
                self.assertEqual(Fraction(witness["price"]), Fraction("0.35"))
                self.assertEqual(Fraction(witness["depth"]), 16000)
                self.assertTrue(witness["depth_visible"])
                self.assertTrue(witness["ready_at"])
                painted_at = now()
                self.assertLess(painted_at, stamp(updated["book"]["valid_until"]))
                self.assertLess(
                    painted_at - stamp(timing["receipt_at"]), timedelta(seconds=3)
                )
                await row.get_by_role("button", name=re.compile("View details")).click()
                dialog = tab.get_by_role("dialog")
                inspector = dialog.locator("#dashboard-inspector-content")
                await expect(inspector).to_have_attribute(
                    "data-current-exact", re.compile(updated["snapshot_id"])
                )
                sequence, opposite_bid, quantity = 12, "0.64", 26000
                await dialog.get_by_role(
                    "button", name="Verify quote", exact=True
                ).click()
                await expect(dialog.locator("#dashboard-verification")).to_contain_text(
                    "16,000"
                )
                self.assertEqual(requests.count(f"{MARKETS_PATH}/{market_id}/book"), 2)
                async with tab.expect_response(
                    lambda response: (
                        urlparse(response.url).path == "/api/markets/novig-verify"
                    )
                ) as checked:
                    await dialog.get_by_role(
                        "button", name="Check current Novig Production"
                    ).click()
                response = await checked.value
                self.assertTrue(response.ok, await response.text())
                result = await response.json()
                self.assertEqual(result["revision"], updated["snapshot_id"])
                self.assertEqual(result["dashboard"]["book"]["sequence"], 11)
                production_book = result["production"]
                book = production_book["book"]
                self.assertEqual(book["sequence"], 12)
                self.assertEqual(Fraction(book["ask_price"]), Fraction("0.36"))
                self.assertEqual(Fraction(book["available_best_ask_quantity"]), 26000)
                self.assertEqual(
                    Fraction(production_book["ask_change"]), Fraction("0.01")
                )
                self.assertEqual(
                    Fraction(production_book["available_purchase_usd"]),
                    Fraction("93.60"),
                )
                self.assertTrue(production_book["stake_supported"])
                self.assertEqual(
                    Fraction(production_book["displayed_price_purchase_usd"]), 0
                )
                self.assertEqual(
                    Fraction(production_book["displayed_price_contracts_change"]),
                    -16000,
                )
                self.assertEqual(Fraction(production_book["contracts_change"]), 10000)
                self.assertFalse(production_book["displayed_price_stake_supported"])
                self.assertGreater(stamp(book["valid_until"]), now())
                self.assertEqual(requests.count(f"{MARKETS_PATH}/{market_id}/book"), 3)

                # A new commit updates the next Verify target. The check already
                # opened, and the downloadable original, remain on sequence 11.
                refreshed, _ = await collect()
                await expect(inspector).to_have_attribute(
                    "data-current-exact", re.compile(refreshed["snapshot_id"])
                )
                odds = dialog.locator("#dashboard-odds-comparison")
                await expect(odds).to_contain_text("2.78x (+178)")
                await expect(odds).to_contain_text("+173")
                await expect(inspector).to_contain_text("$93.60 total displayed")
                displayed = await odds.locator("dd").all_text_contents()
                checked_revision = dialog.locator("#dashboard-verification code")
                await expect(checked_revision).to_have_attribute(
                    "title", updated["snapshot_id"]
                )
                async with tab.expect_response(
                    lambda response: (
                        urlparse(response.url).path == "/api/markets/novig-recorded"
                    )
                ) as recorded:
                    await dialog.get_by_role(
                        "button", name="Verify quote", exact=True
                    ).click()
                saved = await (await recorded.value).json()
                self.assertEqual(saved["revision"], refreshed["snapshot_id"])
                self.assertEqual(saved["dashboard"]["book"]["sequence"], 12)
                await expect(checked_revision).to_have_attribute(
                    "title", refreshed["snapshot_id"]
                )

                # A failed or expired refresh must not combine this ask with
                # the fees, EV or sportsbook reference from the original quote.
                amount_route = "**/api/research/dashboard-liquidity"
                await tab.route(
                    amount_route,
                    lambda route: route.fulfill(
                        status=503, json={"error": "preview unavailable"}
                    ),
                )
                await tab.evaluate("window.dispatchEvent(new Event('online'))")
                await expect(inspector).to_contain_text("Liquidity check failed.")
                await expect(odds).to_contain_text("Saved ask")
                await expect(odds.locator("dd")).to_have_text(displayed)
                await tab.wait_for_function(
                    "deadline => Date.now() > Date.parse(deadline)",
                    arg=refreshed["book"]["valid_until"],
                )
                await expect(odds.locator("dd")).to_have_text(displayed)
                await expect(inspector).not_to_contain_text("total displayed")
                await expect(checked_revision).to_have_attribute(
                    "title", refreshed["snapshot_id"]
                )
                await dialog.get_by_text("Advanced details", exact=True).click()
                async with tab.expect_download() as download:
                    await dialog.get_by_role(
                        "link", name="Export original quote"
                    ).click()
                frozen = json.loads((await (await download.value).path()).read_bytes())
                self.assertEqual(
                    frozen["native_offer"]["row"]["revision"], updated["snapshot_id"]
                )
                await tab.unroute(amount_route)
                await dialog.get_by_role("button", name="Close", exact=True).click()
                games = await browser.new_page()
                await games.add_init_script(observe_paints)
                games.on("response", lambda response: watch_view("games", response))
                await games.goto(str(server.make_url("/games")))
                await games.locator("[data-upcoming-id]").get_by_role("link").click()
                spread = games.locator('[data-upcoming-anchor="spread"]')
                await expect(spread).to_be_visible()
                changes = []
                for width in (1280, 390):
                    for screen in (games, tab):
                        await screen.set_viewport_size(dict(width=width, height=850))
                    await spread.scroll_into_view_if_needed()
                    await row.scroll_into_view_if_needed()
                    # Check each intermediate frame, including decreases at
                    # the same price. Eventual convergence alone cannot pass.
                    for cents, amount in (
                        (36, 26000),
                        (36, 31000),
                        (36, 18500),
                        (35, 18500),
                        (35, 30000),
                        (36, 21000),
                    ):
                        sequence += 1
                        quantity = amount
                        opposite_bid = f"0.{100 - cents}"
                        head, clocks = await collect()
                        exact = head["snapshot_id"]
                        await expect(
                            row.locator("[data-exact-quote]").first
                        ).to_have_attribute(
                            "data-exact-quote", re.compile(exact), timeout=3000
                        )
                        depth = f"{amount:,} contracts at {cents}¢"
                        await expect(row).to_contain_text(depth)
                        game_row = spread.locator(f'[data-offer-revision="{exact}"]')
                        await expect(game_row).to_contain_text(depth, timeout=3000)
                        self.assertLess(now(), stamp(head["book"]["valid_until"]))
                        marks = {}
                        for screen, surface in ((games, "games"), (tab, "dashboard")):
                            mark = await screen.wait_for_function(
                                """([surface,revision]) => window.novigPaints.find(entry =>
                                entry.name === 'predict-'+surface+'-visible' && entry.detail.novig.some(q =>
                                  q.revision === revision && q.depth_visible))?.detail""",
                                arg=[surface, exact],
                                timeout=3000,
                            )
                            marks[surface] = await mark.json_value()
                            quote = next(
                                item
                                for item in marks[surface]["novig"]
                                if item["revision"] == exact
                            )
                            self.assertFalse(quote["unchanged_repaint"])
                            self.assertEqual(quote["book_sequence"], sequence)
                            self.assertEqual(
                                Fraction(quote["price"]), Fraction(cents, 100)
                            )
                            self.assertEqual(Fraction(quote["depth"]), amount)
                            self.assertLess(
                                stamp(marks[surface]["observed_at"])
                                - stamp(clocks["receipt_at"]),
                                timedelta(seconds=3),
                            )
                            self.assertLess(
                                stamp(marks[surface]["observed_at"]),
                                stamp(quote["book_valid_until"]),
                            )
                        changes.append(
                            dict(
                                width=width,
                                sequence=sequence,
                                receipt_at=clocks["receipt_at"],
                                commit_at=clocks["commit_observed_by"],
                                marks=marks,
                            )
                        )

                    # An accepted empty side must remove the prior executable size.
                    sequence += 1
                    quantity = 0
                    empty, empty_clocks = await collect()
                    self.assertFalse(empty["book"]["levels"])
                    await expect(
                        row.locator("[data-exact-quote]").first
                    ).to_have_attribute(
                        "data-exact-quote",
                        re.compile(empty["snapshot_id"]),
                        timeout=3000,
                    )
                    await expect(game_row).to_have_count(0, timeout=3000)
                    self.assertEqual(
                        await row.locator(".dashboard-book-cue").inner_text(),
                        "No current ask",
                    )
                    self.assertLess(now(), stamp(empty["book"]["valid_until"]))
                    self.assertLess(
                        now() - stamp(empty_clocks["receipt_at"]), timedelta(seconds=3)
                    )
                    await expect(row.locator("[data-depth-revision]")).to_have_count(0)
                    changes.append(
                        dict(
                            width=width,
                            sequence=sequence,
                            receipt_at=empty_clocks["receipt_at"],
                            commit_at=empty_clocks["commit_observed_by"],
                            empty_revision=empty["snapshot_id"],
                            observed_by=now().isoformat(),
                            book_valid_until=empty["book"]["valid_until"],
                        )
                    )
                for surface, identities in reported.items():
                    self.assertIn(initial["id"], identities, surface)
                    self.assertNotIn(updated["snapshot_id"], identities, surface)
                if report := environ.get("PREDICT_CI_REPORT_ROOT"):
                    Path(report, "novig-markets-source-to-screen.json").write_text(
                        json.dumps(
                            {
                                "visible_offer_ids": {
                                    key: sorted(ids) for key, ids in reported.items()
                                },
                                "revision": updated["snapshot_id"],
                                "sequence": updated["book"]["sequence"],
                                "reference_checked_at": reference_at.isoformat(),
                                "receipt_at": timing["receipt_at"],
                                "commit_at": timing["commit_observed_by"],
                                "paint_observed_by": painted_at.isoformat(),
                                "delivery": delivery,
                                "open_screen_changes": changes,
                                "book_valid_until": updated["book"]["valid_until"],
                                "monitor_wait_ms": timing["monitor_wait_ms"],
                                "verified_book": book,
                                "available_at_displayed_price_usd": production_book[
                                    "displayed_price_purchase_usd"
                                ],
                            },
                            indent=2,
                        )
                        + "\n"
                    )
                await browser.close()
