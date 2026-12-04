"""Exact committed SGO reference revisions on the phone Dashboard and Follow."""

import asyncio
from contextlib import suppress
from datetime import datetime, timedelta, timezone
import re
from threading import Event
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import urlparse

from tests.latest_board_fixture import LatestBoardFixture, SOCKET
from tests.pregame_fixture import PregameFixture


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class SGODashboardDelivery(PregameFixture):
    async def asyncSetUp(self):
        await LatestBoardFixture.asyncSetUp(self)
        await super().asyncSetUp()

    async def test_accepted_sgo_price_and_withdrawal_paint_in_dashboard_and_follow(
        self,
    ):
        import json
        from copy import deepcopy

        from aiohttp.test_utils import TestServer
        from playwright.async_api import async_playwright, expect

        from app.collection.current_database import DatabaseIngressSink
        from app.collection.native_trading import NativeTrading
        from app.collection.sportsgameodds_current_rows import current_rows
        from app.comparison import fee_mode
        from app.dashboard.workspace_app import create_app
        from app.storage import native_trading
        from app.storage.sportsgameodds_reference import prepare_frames, prepare_page
        from tests.current_fixture import InjectedTestProvider
        from tests.pregame_fixture import page as sgo_page, parse
        from tests.test_current_state import owner
        from tests.test_native_trading_sql import native_book

        at = datetime.now(timezone.utc)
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
        trader = NativeTrading(
            SimpleNamespace(service=self.service, _near_checkpoint=lambda: False),
            connector=self.connect,
            now=lambda: datetime.now(timezone.utc),
        )
        schedule = json.loads(
            json.dumps(sgo_page())
            .replace("2026-11-17T19:59:00Z", (at - timedelta(minutes=1)).isoformat())
            .replace("2026-11-17T21:00:00Z", (at + timedelta(hours=1)).isoformat())
        )

        def admit_page(data, received):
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

        admit_page(deepcopy(schedule), at)
        with self.connect() as db:
            fee_mode.set_enabled(db, False)
            _, book = native_book(db, at)
            book["valid_until"] = (at + timedelta(minutes=2)).isoformat()
            book["levels"] = [dict(price=".30", quantity="200000")]
            native_trading.publish(db, {"book": book}, at=at)
            initial = db.execute(
                "SELECT payload->'row' AS row FROM native_trading_snapshot"
            ).fetchone()["row"]
            # Preserve the retained 513-head failure shape with complete,
            # distinct groups across sports and enough rows for several pages.
            filler = deepcopy(book)
            filler["market_id"] = "large-slate-filler"
            filler["_record"]["quote"]["source"]["native_market_id"] = filler[
                "market_id"
            ]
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
                        'pull_id','native:'||test_snapshot,'revision',test_snapshot))
                FROM copies RETURNING id
            )
            INSERT INTO native_trading_offer (id,venue,native_event_id,native_market_id,native_outcome_id,
                canonical_game_id,league,family,line_role,starts_at,discovered_at,published_at,
                snapshot_id,book,record,game_link,book_valid_until,reference_valid_until,net_ev,active)
            SELECT test_offer,venue,native_event_id,test_offer,native_outcome_id,canonical_game_id,
                test_sport,family,line_role,starts_at,discovered_at,published_at,
                saved.id,book,record,game_link || '{"status":"fixture_capacity"}'::jsonb,
                book_valid_until,reference_valid_until,net_ev,active
            FROM copies JOIN saved ON saved.id=copies.test_snapshot""",
                (filler["market_id"],),
            )

        fee_cursor, _ = trader.reference_changes(None)
        listener = asyncio.create_task(trader.listen_sgo_references())

        async def close_listener():
            listener.cancel()
            with suppress(asyncio.CancelledError):
                await listener

        self.addAsyncCleanup(close_listener)
        await asyncio.wait_for(trader.reference_wake.wait(), timeout=5)

        async def commit_reference(data):
            received = datetime.now(timezone.utc)
            trader.reference_wake.clear()
            admit_page(data, received)
            await asyncio.wait_for(trader.reference_wake.wait(), timeout=5)
            await trader.revalue_references(fee_cursor)
            attempt = trader.progress["reference_publication"]["last_attempt"]
            with self.connect() as db:
                commit = db.execute(
                    """SELECT s.payload->'row' AS row,w.admitted_at FROM native_trading_offer o
                       JOIN native_trading_snapshot s ON s.id=o.snapshot_id
                       JOIN native_trading_sgo_work w ON w.offer_id=o.id AND w.snapshot_id=s.id
                       WHERE o.id=%s AND w.received_at=%s AND w.completed_at IS NOT NULL""",
                    (initial["id"], received),
                ).fetchone()
            committed = datetime.fromisoformat(attempt["commit_observed_by"])
            return commit["row"], {
                "receipt_ms": received.timestamp() * 1000,
                "admission_ms": commit["admitted_at"].timestamp() * 1000,
                "selection_ms": datetime.fromisoformat(
                    attempt["selected_at"]
                ).timestamp()
                * 1000,
                "commit_ms": committed.timestamp() * 1000,
                "publication_lock_ms": attempt["publication_lock_ms"],
                "storage_lock_ms": attempt["storage_lock_ms"],
            }

        def exact(row):
            return json.dumps(
                [row[key] for key in ("market_id", "pull_id", "id", "revision")],
                separators=(",", ":"),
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
        with patch("app.dashboard.research_api.connect", self.connect):
            app = create_app(provider, owner())
        async with TestServer(app) as server, async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            tab = await browser.new_page(
                viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
            )
            await tab.add_init_script("""(() => {
              window.sgoPaints = [];
              const seen = new Set();
              let followResult;
              const read = window.fetch;
              window.fetch = async function(input, ...args) {
                const response = await read.call(this, input, ...args);
                if (!response.ok || !String(input).includes('/api/research/dashboard-liquidity')) return response;
                const json = response.json;
                response.json = async function(...args) {
                  const packet = await json.apply(this, args);
                  followResult = packet.result;
                  return packet;
                };
                return response;
              };
              function frame() {
                const nodes = [
                  ['dashboard', document.querySelector('#dashboard-rows tr')],
                  ['follow', document.querySelector('#dashboard-followed-current')],
                ];
                for (const [surface, node] of nodes) {
                  const metric = surface === 'dashboard' ? node?.querySelector('[data-label="EV"]') : node;
                  const bounds = metric?.getBoundingClientRect();
                  if (document.hidden || !bounds?.height || bounds.bottom <= 0 || bounds.top >= innerHeight) continue;
                  const message = metric.innerText;
                  let exact = node.dataset.currentExact || node.querySelector('button[data-exact-quote]')?.dataset.exactQuote;
                  const preview = followResult?.preview_offer;
                  if (surface === 'follow' && !exact && preview && !/% EV/.test(message) &&
                      followResult.liquidity.modeled_net_ev === null) {
                    exact = JSON.stringify([preview.market_id, preview.pull_id, preview.id, preview.revision]);
                  }
                  const key = JSON.stringify([surface, exact, message]);
                  if (seen.has(key)) continue;
                  seen.add(key);
                  sgoPaints.push({surface, exact, message, at: performance.timeOrigin + performance.now()});
                }
                requestAnimationFrame(frame);
              }
              requestAnimationFrame(frame);
            })()""")
            origin = str(server.make_url("/"))
            external, responses, full_reads = [], [], []
            live_statuses = []
            tab.on(
                "request",
                lambda value: (
                    external.append(value.url)
                    if not value.url.startswith(origin)
                    else None
                ),
            )
            tab.on(
                "response",
                lambda value: (
                    responses.append(value)
                    if value.ok
                    and urlparse(value.url).path
                    in (
                        "/api/research/dashboard",
                        "/api/research/dashboard-live",
                        "/api/research/dashboard-liquidity",
                    )
                    else None
                ),
            )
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
            row = tab.locator("#dashboard-rows tr").first
            evidence = row.locator("button[data-exact-quote]").first
            fair = row.locator('td[data-label="Fair odds"]')
            ev = row.locator('td[data-label="EV"]')
            await expect(evidence).to_have_attribute("data-exact-quote", exact(initial))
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
            await row.evaluate("element => window.originalRow = element")
            await row.get_by_role("button", name=re.compile(r"^Follow")).click()
            follow = tab.locator("#dashboard-followed-current")
            original = tab.locator("#dashboard-followed-original")
            await expect(follow).to_have_attribute("data-current-exact", exact(initial))
            await row.evaluate("element => element.scrollIntoView({block: 'center'})")
            await expect(ev).to_be_in_viewport()
            await expect(follow).to_be_in_viewport()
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
                async with tab.expect_response(scoped_busy):
                    unchanged, _ = await commit_reference(deepcopy(schedule))
                async with tab.expect_response(scoped_busy):
                    await expect(follow).to_have_attribute(
                        "data-current-exact", exact(unchanged)
                    )
                    await expect(evidence).to_have_attribute(
                        "data-exact-quote", exact(initial)
                    )
                await expect(tab.locator("#dashboard-status")).to_contain_text(
                    "Showing the last successful read"
                )
                self.assertEqual(len(full_reads), before_busy)
            finally:
                release_focused.set()
                held_response = await held
            self.assertTrue(held_response and held_response.ok)
            await expect(evidence).to_have_attribute(
                "data-exact-quote", exact(unchanged)
            )
            self.assertEqual(len(full_reads), before_busy)
            await expect(follow).to_have_attribute(
                "data-current-exact", exact(unchanged)
            )
            await expect(fair).to_contain_text("Last checked")
            self.assertNotEqual(
                unchanged["reference_checked_at"], initial["reference_checked_at"]
            )
            self.assertEqual(unchanged["reference_as_of"], initial["reference_as_of"])
            self.assertEqual(unchanged["display"], initial["display"])
            self.assertTrue(
                await row.evaluate("element => element === window.originalRow")
            )

            changed_page = deepcopy(schedule)
            books = changed_page["data"][0]["odds"]["points-home-game-sp-home"][
                "byBookmaker"
            ]
            books["fanduel"].update(
                odds="+120", lastUpdatedAt=datetime.now(timezone.utc).isoformat()
            )
            changed, changed_commit = await commit_reference(changed_page)
            self.assertNotEqual(
                changed["display"]["net_ev"], initial["display"]["net_ev"]
            )
            await expect(evidence).to_have_attribute("data-exact-quote", exact(changed))
            await expect(follow).to_have_attribute("data-current-exact", exact(changed))
            await tab.wait_for_function(
                "exact => new Set(sgoPaints.filter(frame => frame.exact === exact).map(frame => frame.surface)).size === 2",
                arg=exact(changed),
            )

            withdrawn_page = deepcopy(changed_page)
            books = withdrawn_page["data"][0]["odds"]["points-home-game-sp-home"][
                "byBookmaker"
            ]
            for name in ("fanduel", "draftkings"):
                books[name]["available"] = False
            withdrawn, withdrawn_commit = await commit_reference(withdrawn_page)
            self.assertIsNone(withdrawn["display"]["net_ev"])
            await expect(evidence).to_have_attribute(
                "data-exact-quote", exact(withdrawn)
            )
            await expect(ev).to_contain_text("Last calculated EV")
            await expect(ev).to_contain_text("Live EV unavailable")
            await expect(fair).to_contain_text("Saved fair odds")
            await expect(follow).not_to_have_attribute(
                "data-current-exact", exact(changed)
            )
            await expect(follow).not_to_contain_text("% EV")
            await expect(original).to_have_text(opened)
            self.assertTrue(
                await row.evaluate("element => element === window.originalRow")
            )
            self.assertTrue(
                await tab.evaluate(
                    "innerWidth === 390 && document.documentElement.scrollWidth === innerWidth"
                )
            )

            packets = [await response.json() for response in responses]
            self.assertFalse(external)
            self.assertTrue(packets)
            self.assertTrue(any(packet.get("total", 0) > 512 for packet in packets))
            self.assertTrue(
                any(
                    packet.get("update_scope") == {"sport": "NBA"} for packet in packets
                )
            )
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
            self.assertIsNone(matching[-1]["result"]["liquidity"]["modeled_net_ev"])
            await tab.wait_for_function(
                "exact => new Set(sgoPaints.filter(frame => frame.exact === exact).map(frame => frame.surface)).size === 2",
                arg=exact(withdrawn),
            )
            frames = await tab.evaluate("sgoPaints")
            measurements = {}
            for kind, row, clocks in (
                ("price_change", changed, changed_commit),
                ("withdrawal", withdrawn, withdrawn_commit),
            ):
                first_frames = {}
                for frame in frames:
                    if frame.get("exact") == exact(row):
                        first_frames.setdefault(frame["surface"], frame["at"])
                self.assertEqual(set(first_frames), {"dashboard", "follow"})
                receipt, admission, selected, committed = (
                    clocks[key]
                    for key in (
                        "receipt_ms",
                        "admission_ms",
                        "selection_ms",
                        "commit_ms",
                    )
                )
                measurements[kind] = dict(
                    receipt_to_admission_ms=round(admission - receipt, 1),
                    admission_to_selection_ms=round(selected - admission, 1),
                    selection_to_commit_ms=round(committed - selected, 1),
                    publication_lock_ms=clocks["publication_lock_ms"],
                    storage_lock_ms=clocks["storage_lock_ms"],
                    commit_to_frame_ms={
                        surface: round(frame - committed, 1)
                        for surface, frame in first_frames.items()
                    },
                    receipt_to_frame_ms={
                        surface: round(frame - receipt, 1)
                        for surface, frame in first_frames.items()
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
            await expect(follow).to_have_attribute(
                "data-current-exact", exact(restored)
            )
            await expect(
                tab.locator("#dashboard-new-list button").first
            ).to_contain_text("Novig")
            print(json.dumps(dict(sgo_frames=measurements)))
            await browser.close()
