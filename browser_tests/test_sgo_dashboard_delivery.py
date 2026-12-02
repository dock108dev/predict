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
                "commit_ms": committed.timestamp() * 1000,
            }

        def exact(row):
            return json.dumps(
                [row[key] for key in ("market_id", "pull_id", "id", "revision")],
                separators=(",", ":"),
            )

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
            external, responses = [], []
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
            await tab.goto(
                origin + "?board_sport=NBA&board_family=spread&board_venue=novig"
            )
            row = tab.locator("#dashboard-rows tr").first
            evidence = row.locator("button[data-exact-quote]").first
            fair = row.locator('td[data-label="Fair odds"]')
            ev = row.locator('td[data-label="EV"]')
            await expect(evidence).to_have_attribute("data-exact-quote", exact(initial))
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

            unchanged, _ = await commit_reference(deepcopy(schedule))
            await expect(evidence).to_have_attribute(
                "data-exact-quote", exact(unchanged)
            )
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
                receipt, admission, committed = (
                    clocks[key] for key in ("receipt_ms", "admission_ms", "commit_ms")
                )
                measurements[kind] = dict(
                    receipt_to_admission_ms=round(admission - receipt, 1),
                    admission_to_commit_ms=round(committed - admission, 1),
                    commit_to_frame_ms={
                        surface: round(frame - committed, 1)
                        for surface, frame in first_frames.items()
                    },
                    receipt_to_frame_ms={
                        surface: round(frame - receipt, 1)
                        for surface, frame in first_frames.items()
                    },
                )
            print(json.dumps(dict(sgo_frames=measurements)))
            await browser.close()
