"""Dashboard board, immutable evidence, and freshness states through the normal UI."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlparse

import pytest

from browser_tests.test_pregame_current import offer
from tests.latest_board_fixture import LatestBoardFixture, SOCKET
from tests.pregame_fixture import PregameFixture

ASSETS = (
    Path(__file__).resolve().parents[1] / "app/dashboard/opportunity_static/current"
)
INSPECTOR_DETAILS = "#dashboard-inspector-details > summary"


def market_coverage_url(url):
    parsed = urlparse(url)
    filters = parse_qs(parsed.query)
    filters.pop("board_offset", None)
    return parsed._replace(
        path="/admin",
        query=urlencode(dict(filters, section=["market-coverage"]), doseq=True),
        fragment="",
    ).geturl()


def open_advanced_sizing(dialog):
    dialog.locator(INSPECTOR_DETAILS).click()
    dialog.get_by_text("Advanced sizing", exact=True).click()


def reply_to_initial_win_target(route, *, read_at=None):
    request = route.request.post_data_json
    if "target_profit_usd" not in request:
        return False
    assert request["target_profit_usd"] == "25"
    assert {"amount", "price_scope"}.isdisjoint(request)
    packet = dict(
        result=dict(
            liquidity=dict(
                sizing_mode="fixed_profit",
                target_status="unavailable",
                target_profit_usd="25",
                at_price_liquidity=dict(status="unknown"),
            ),
        ),
        provider_requests=0,
    )
    if read_at is not None:
        packet["read_at"] = read_at
    route.fulfill(json=packet)
    return True


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class DashboardUpcoming(PregameFixture):
    async def test_default_keeps_negative_unranked_and_schedule_only_games(self):
        from copy import deepcopy
        import json

        from aiohttp.test_utils import TestServer
        from playwright.async_api import async_playwright, expect

        from app.collection.native_trading_identity import expected
        from app.comparison import fee_mode
        from app.dashboard.workspace_app import create_app
        from app.storage import native_trading
        from tests.current_fixture import InjectedTestProvider
        from tests.pregame_fixture import page as sgo_page
        from tests.test_current_state import owner
        from tests.test_native_trading_sql import native_book

        at = datetime.now(timezone.utc)
        schedule = json.loads(
            json.dumps(sgo_page())
            .replace("2026-11-17T19:59:00Z", (at - timedelta(minutes=1)).isoformat())
            .replace("2026-11-17T21:00:00Z", (at + timedelta(hours=1)).isoformat())
        )
        for name, hours, cancelled in (
            ("Schedule Only", 2, False),
            ("Outside Horizon", 25, False),
            ("Cancelled Game", 3, True),
        ):
            event = deepcopy(schedule["data"][0])
            event.update(eventID=name.replace(" ", "-"), odds={})
            event["teams"]["away"]["names"]["long"] = name
            event["status"].update(
                startsAt=(at + timedelta(hours=hours)).isoformat(), cancelled=cancelled
            )
            schedule["data"].append(event)

        with self.connect() as db:
            with patch("tests.pregame_fixture.AT", at.isoformat()):
                self.ingest(db, schedule)
            fee_mode.set_enabled(db, False)
            _, original = native_book(db, at)
            for key, line, observed, reference, ref_lifetime in (
                (
                    "negative",
                    "-1.5",
                    at,
                    dict(probability=".20", fair_odds="+400", book="pinnacle"),
                    90,
                ),
                ("ref-gap", "-2.5", at, None, 0),
                ("quiet", "-3.5", at - timedelta(minutes=2), None, 0),
                (
                    "thin",
                    "-4.5",
                    at,
                    dict(probability=".25", fair_odds="+300", book="pinnacle"),
                    12,
                ),
            ):
                book = deepcopy(original)
                row = book["_record"]
                row["selection"]["signed_line"] = line
                row["quote"]["source"].update(native_market_id=key, native_line=line)
                book.update(
                    market_id=key,
                    received_at=observed.isoformat(),
                    source_at=(observed - timedelta(seconds=2)).isoformat(),
                    valid_until=(
                        observed + timedelta(seconds=10 if key == "negative" else 60)
                    ).isoformat(),
                )
                if key == "thin":
                    book["levels"] = [{"price": ".25", "quantity": "4000"}]
                if key == "ref-gap":
                    book["levels"] = [{"price": ".50", "quantity": "200000"}]
                book["contract"].update(expected(row))
                with patch(
                    "app.storage.native_trading.reference",
                    return_value=(
                        reference,
                        observed + timedelta(seconds=ref_lifetime)
                        if reference
                        else None,
                        None,
                    ),
                ):
                    self.assertEqual(
                        native_trading.publish(db, {key: book}, at=observed)[
                            "published"
                        ],
                        1,
                    )

        provider = InjectedTestProvider()
        provider.status = lambda: {}
        with patch("app.dashboard.research_api.connect", self.connect):
            app = create_app(provider, owner())
        async with TestServer(app) as server, async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            tab = await browser.new_page()
            await tab.clock.install()
            await tab.goto(str(server.make_url("/")))
            table = tab.get_by_role("table", name="Upcoming markets")
            offers = table.locator("tbody tr")
            await expect(offers).to_have_count(4)
            observed = offers.filter(has_text="Orlando Magic -1.5")
            await expect(observed).to_contain_text("-20.00%")
            await expect(
                observed.locator('td[data-label="Observed size"]')
            ).to_have_text(re.compile(r"^\$[\d,.]+$"))
            observed_price = await observed.locator(
                'td[data-label="Posted odds"]'
            ).inner_text()
            observed_size = await observed.locator(
                'td[data-label="Observed size"]'
            ).inner_text()
            gap = offers.filter(has_text="Orlando Magic -2.5")
            await expect(gap).to_contain_text("No exact sportsbook reference")
            await expect(gap).to_contain_text("EV unavailable")
            quiet = offers.filter(has_text="Orlando Magic -3.5")
            await expect(quiet.locator('td[data-label="Posted odds"]')).to_contain_text(
                "+300"
            )
            await expect(quiet).to_contain_text("EV unavailable")
            thin = offers.filter(has_text="Orlando Magic -4.5")
            await expect(thin.locator(".dashboard-fair-value")).to_have_text("+300")
            await expect(thin.locator('td[data-label="Fair odds"]')).to_contain_text(
                "Pinnacle"
            )
            await expect(thin.locator('td[data-label="Recorded EV"]')).to_contain_text(
                "0.00%"
            )
            await expect(
                thin.locator('td[data-label="Observed size"]')
            ).to_have_text(re.compile(r"^\$[\d,.]+$"))
            bounded = await tab.request.get(
                str(
                    server.make_url(
                        "/api/research/dashboard?view=upcoming&odds_max=250"
                    )
                )
            )
            self.assertTrue(bounded.ok)
            outside = next(
                row
                for row in (await bounded.json())["rows"]
                if row["native_source"]["native_market_id"] == "negative"
            )
            self.assertTrue(outside["upcoming_unranked"])
            self.assertEqual(outside["display"]["fair_odds"], "+400")
            self.assertEqual(outside["reference_book"], "pinnacle")
            self.assertEqual(outside["calculation"]["net_ev_percent"], "-20")
            self.assertNotIn("dashboard_depth", outside)
            filtered = await tab.request.get(
                str(
                    server.make_url(
                        "/api/research/dashboard?view=upcoming&horizon_hours=1&filter_odds=1&odds_max=250"
                    )
                )
            )
            self.assertTrue(filtered.ok)
            narrowed = await filtered.json()
            self.assertEqual(narrowed["total"], 1)
            self.assertEqual(
                narrowed["rows"][0]["native_source"]["native_market_id"], "ref-gap"
            )
            self.assertEqual(
                narrowed["confirmed_venue_books"]["scope"]["horizon_seconds"], 3600
            )
            self.assertFalse(narrowed["schedule_only"])
            await quiet.get_by_role("button", name=re.compile("View details")).click()
            dialog = tab.get_by_role("dialog")
            await dialog.locator(INSPECTOR_DETAILS).click()
            await expect(
                dialog.get_by_role("link", name="T−10 trail")
            ).to_have_attribute(
                "href",
                "/admin?"
                + urlencode(
                    dict(section="t-10", event_id=schedule["data"][0]["eventID"])
                ),
            )
            await expect(
                dialog.locator("#dashboard-odds-comparison").get_by_text("Saved ask")
            ).to_have_count(0)
            await dialog.get_by_role("button", name="Close").click()
            games = tab.get_by_role(
                "region", name="Scheduled games without venue offers"
            )
            await expect(games.get_by_role("listitem")).to_have_count(1)
            await expect(games).to_contain_text("Schedule Only at Orlando Magic")
            await expect(
                games.get_by_role("link", name="Schedule Only at Orlando Magic")
            ).to_have_attribute("href", "/games?upcoming_game=Schedule-Only&sport=NBA")
            await tab.clock.fast_forward(15_000)
            await expect(observed.locator('td[data-label="Posted odds"]')).to_have_text(
                observed_price
            )
            await expect(
                observed.locator('td[data-label="Observed size"]')
            ).to_have_text(observed_size)
            await expect(observed).to_contain_text("-20.00%")
            await expect(thin.locator('td[data-label="Fair odds"]')).to_contain_text(
                "+300"
            )
            await expect(
                thin.locator('td[data-label="Observed size"]')
            ).to_have_text(re.compile(r"^\$[\d,.]+$"))
            await tab.locator(".dashboard-more-filters > summary").click()
            await tab.get_by_label("Show", exact=True).select_option("ranked")
            await expect(
                tab.get_by_role("table", name="Ranked EV").locator("tbody tr")
            ).to_have_count(1)
            await expect(games).to_be_hidden()
            await tab.get_by_label("Show", exact=True).select_option("")
            await expect(offers).to_have_count(4)
            await expect(
                offers.locator('.dashboard-quoted-ev[data-sign="positive"]')
            ).to_have_count(0)
            await expect(
                offers.locator('td[data-label="Recorded EV"]').filter(
                    has_text="EV unavailable"
                )
            ).to_have_count(2)
            await browser.close()


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class DashboardFollowBooks(PregameFixture):
    async def test_short_cache_publication_paints_while_full_reads_are_busy(self):
        import asyncio
        import json
        from copy import deepcopy
        from threading import Event, Lock
        from time import monotonic, time

        from aiohttp.test_utils import TestServer
        from playwright.async_api import async_playwright, expect

        from app.comparison import fee_mode
        from app.dashboard.research_api import CATALOG_READ_CAPACITY
        from app.dashboard.workspace_app import create_app
        from app.storage import native_trading
        from tests.current_fixture import InjectedTestProvider
        from tests.pregame_fixture import page as sgo_page
        from tests.test_current_state import owner
        from tests.test_native_trading_sql import native_book

        at = datetime.now(timezone.utc)
        schedule = json.loads(
            json.dumps(sgo_page())
            .replace("2026-11-17T19:59:00Z", (at - timedelta(minutes=1)).isoformat())
            .replace("2026-11-17T21:00:00Z", (at + timedelta(hours=1)).isoformat())
        )
        with self.connect() as db:
            db.execute(
                "TRUNCATE native_trading_offer,native_trading_book_summary,native_trading_snapshot"
            )
            with patch("tests.pregame_fixture.AT", at.isoformat()):
                self.ingest(db, schedule)
            fee_mode.set_enabled(db, False)
            _, original = native_book(db, at)

        def publish(price, ttl, sequence):
            received = datetime.now(timezone.utc)
            book = deepcopy(original)
            book.update(
                source_at=received.isoformat(),
                received_at=received.isoformat(),
                valid_until=(received + timedelta(seconds=ttl)).isoformat(),
                levels=[dict(price=price, quantity="200000")] if price else [],
                sequence=sequence,
            )
            with self.connect() as db, db.transaction():
                self.assertEqual(
                    native_trading.publish(db, {"book": book}, at=received)[
                        "published"
                    ],
                    1,
                )
                row = db.execute(
                    "SELECT payload->'row' AS row FROM native_trading_snapshot "
                    "ORDER BY created_at DESC LIMIT 1"
                ).fetchone()["row"]
            return row, received.timestamp() * 1000, time() * 1000, monotonic()

        initial, *_ = publish(".55", 30, 10)
        hold, release = Event(), Event()
        blocked = []
        lock = Lock()
        real_dashboard = native_trading.dashboard

        def hold_full_reads(db, **kwargs):
            packet = real_dashboard(db, **kwargs)
            if hold.is_set() and not kwargs.get("focused"):
                with lock:
                    blocked.append(kwargs["at"])
                if not release.wait(8):
                    raise RuntimeError(
                        "Disposable contention fixture failed to release"
                    )
            return packet

        provider = InjectedTestProvider()
        provider.status = lambda: {}
        with patch("app.dashboard.research_api.connect", self.connect):
            app = create_app(provider, owner())
        with patch.object(native_trading, "dashboard", hold_full_reads):
            async with TestServer(app) as server, async_playwright() as playwright:
                browser = await playwright.chromium.launch()
                fast = await browser.new_page(viewport={"width": 1360, "height": 900})
                legacy = await browser.new_page(viewport={"width": 1360, "height": 900})
                await legacy.route(
                    "**/api/research/dashboard?*", self._disable_focused_updates
                )
                paint_observer = """(() => {
                  window.dashboardPaints = [];
                  window.dashboardNotices = [];
                  window.EventSource = class extends EventSource {
                    constructor(...args) {
                      super(...args);
                      this.addEventListener('message', event => {
                        dashboardNotices.push({...JSON.parse(event.data), browser_at: performance.timeOrigin + performance.now()});
                      });
                    }
                  };
                  const seen = new Set();
                  new MutationObserver(() => {
                    for (const [surface, selector, attribute] of [
                      ['arrival', '#dashboard-new-list button[data-exact-quote]', 'exactQuote'],
                      ['follow', '#dashboard-followed-current[data-current-exact]', 'currentExact'],
                    ]) for (const item of document.querySelectorAll(selector)) {
                      const exact = item.dataset[attribute], key = JSON.stringify([surface, exact]);
                      if (!exact || seen.has(key)) continue;
                      seen.add(key);
                      requestAnimationFrame(() => requestAnimationFrame(() => {
                        if (item.isConnected && item.dataset[attribute] === exact) {
                          dashboardPaints.push({surface, exact, at: performance.timeOrigin + performance.now()});
                        } else seen.delete(key);
                      }));
                    }
                  }).observe(document, {subtree: true, childList: true, attributes: true});
                })()"""
                await fast.add_init_script(paint_observer)
                await legacy.add_init_script(paint_observer)
                path = server.make_url("/?board_view=ranked&board_venue=novig")
                live_path = "/api/research/dashboard-live"
                full_path = "/api/research/dashboard"
                pending = []
                fast_packets = []

                def saw_response(response):
                    if response.ok and urlparse(response.url).path in (
                        live_path,
                        "/api/research/dashboard-liquidity",
                    ):
                        fast_packets.append(response)

                fast.on("response", saw_response)
                try:
                    await asyncio.gather(fast.goto(str(path)), legacy.goto(str(path)))
                    row = fast.locator("#dashboard-rows tr").first
                    initial_ev = row.locator(
                        '.dashboard-quoted-ev[data-sign="negative"]'
                    )
                    await expect(initial_ev).to_be_visible()
                    await expect(
                        legacy.locator(
                            '#dashboard-rows .dashboard-quoted-ev[data-sign="negative"]'
                        )
                    ).to_be_visible()
                    await row.get_by_role("button", name=re.compile(r"^Follow")).click()
                    follow = fast.locator("#dashboard-followed-current")
                    await expect(follow).to_contain_text("% EV")
                    initial_exact = json.dumps(
                        [
                            initial[key]
                            for key in ("market_id", "pull_id", "id", "revision")
                        ],
                        separators=(",", ":"),
                    )
                    await expect(follow).to_have_attribute(
                        "data-current-exact", initial_exact
                    )
                    await fast.wait_for_function(
                        "() => dashboardNotices.filter(notice => notice.ready).length >= 2"
                    )
                    await legacy.wait_for_function(
                        "() => dashboardNotices.some(notice => notice.ready)"
                    )
                    await row.evaluate(
                        "element => window.initialDashboardRow = element"
                    )

                    hold.set()
                    await asyncio.gather(
                        fast.get_by_role("button", name="Refresh Dashboard").click(),
                        legacy.get_by_role("button", name="Refresh Dashboard").click(),
                    )
                    pending = [
                        asyncio.create_task(
                            fast.request.get(
                                str(server.make_url(full_path + "?view=ranked"))
                            )
                        )
                        for _ in range(CATALOG_READ_CAPACITY - 2)
                    ]
                    async with asyncio.timeout(5):
                        while len(blocked) < CATALOG_READ_CAPACITY:
                            await asyncio.sleep(0.01)

                    positive, received_ms, committed_ms, commit_monotonic = publish(
                        ".25", 5, 11
                    )
                    exact = json.dumps(
                        [
                            positive[key]
                            for key in ("market_id", "pull_id", "id", "revision")
                        ],
                        separators=(",", ":"),
                    )
                    deadline_ms = (
                        datetime.fromisoformat(positive["eligible_until"]).timestamp()
                        * 1000
                    )
                    assert (
                        deadline_ms
                        == datetime.fromisoformat(positive["kickoff"]).timestamp()
                        * 1000
                    )
                    await fast.wait_for_function(
                        "exact => dashboardPaints.filter(frame => frame.exact === exact).length === 2",
                        arg=exact,
                    )
                    frames = await fast.evaluate(
                        "exact => dashboardPaints.filter(frame => frame.exact === exact)",
                        exact,
                    )
                    assert all(
                        0 < frame["at"] - committed_ms < deadline_ms - committed_ms
                        for frame in frames
                    )
                    arrival = fast.locator("#dashboard-new-list button")
                    await expect(arrival).to_have_attribute("data-exact-quote", exact)
                    await expect(follow).to_have_attribute("data-current-exact", exact)
                    assert await row.evaluate(
                        "element => element === window.initialDashboardRow"
                    )
                    assert not release.is_set()
                    assert (
                        await legacy.locator("#dashboard-new-list button").count() == 0
                    )

                    # The full-only comparison observes the same exact commit once
                    # the deliberately occupied ordinary lane becomes available.
                    await asyncio.sleep(max(0, 2 - (monotonic() - commit_monotonic)))
                    hold.clear()
                    release.set()
                    board_only = legacy.locator("#dashboard-new-list button")
                    await expect(board_only).to_have_attribute(
                        "data-exact-quote", exact
                    )
                    await legacy.wait_for_function(
                        "exact => dashboardPaints.some(frame => frame.exact === exact)",
                        arg=exact,
                    )
                    baseline = await legacy.evaluate(
                        "exact => dashboardPaints.find(frame => frame.exact === exact)",
                        exact,
                    )
                    fast_arrival = next(
                        frame for frame in frames if frame["surface"] == "arrival"
                    )
                    assert baseline["at"] - fast_arrival["at"] > 500
                    assert await row.evaluate(
                        "element => element === window.initialDashboardRow"
                    )
                    await expect(arrival).to_have_attribute("data-exact-quote", exact)
                    await expect(follow).to_have_attribute("data-current-exact", exact)
                    publish(None, 5, 12)
                    await expect(arrival).to_have_count(0)
                    await expect(follow).to_contain_text("No displayed size")
                    await expect(row).to_contain_text("EV unavailable")
                    focused_data = [await response.json() for response in fast_packets]
                    assert focused_data and all(
                        packet["provider_requests"] == 0 for packet in focused_data
                    )
                    matching = next(
                        packet
                        for packet in focused_data
                        if any(
                            row["revision"] == positive["revision"]
                            for row in packet.get("positive_offers", ())
                        )
                    )
                    notice = await fast.evaluate(
                        "rev => dashboardNotices.find(notice => notice.revision === rev)",
                        positive["revision"],
                    )
                    print(
                        json.dumps(
                            dict(
                                controlled_live_delivery=dict(
                                    revision=positive["revision"],
                                    received_ms=received_ms,
                                    committed_ms=committed_ms,
                                    deadline_ms=deadline_ms,
                                    notification=notice,
                                    focused_read_at=matching["read_at"],
                                    fast_frames=frames,
                                    full_only_frame=baseline,
                                    full_workers=len(blocked),
                                ),
                            )
                        )
                    )
                finally:
                    hold.clear()
                    release.set()
                    await asyncio.gather(*pending, return_exceptions=True)
                    await browser.close()

    @staticmethod
    async def _disable_focused_updates(route):
        response = await route.fetch()
        packet = await response.json()
        packet.pop("focused_updates", None)
        await route.fulfill(response=response, json=packet)

    async def test_ranked_quote_follows_committed_depth_on_desktop(self):
        await self.verify_following(width=1360, view="ranked")

    async def test_fresh_quote_follows_and_returns_from_history_on_phone(self):
        await self.verify_following(width=390, view="fresh")

    async def verify_following(self, *, width, view):
        import asyncio
        import json
        from copy import deepcopy
        from email.utils import format_datetime
        from fractions import Fraction

        from aiohttp import web
        from aiohttp.test_utils import TestServer
        from playwright.async_api import async_playwright, expect

        from app.collection.native_trading_identity import expected
        from app.comparison import fee_mode
        from app.dashboard.workspace_app import create_app
        from app.storage import native_trading
        from tests.current_fixture import InjectedTestProvider
        from tests.pregame_fixture import page as sgo_page
        from tests.test_current_state import owner
        from tests.test_native_trading_sql import native_book

        at = datetime.now(timezone.utc)
        event_data = json.loads(
            json.dumps(sgo_page())
            .replace("2026-11-17T19:59:00Z", (at - timedelta(minutes=1)).isoformat())
            .replace("2026-11-17T21:00:00Z", (at + timedelta(hours=1)).isoformat())
        )
        with self.connect() as db:
            db.execute(
                "TRUNCATE native_trading_offer,native_trading_book_summary,native_trading_snapshot"
            )
            with patch("tests.pregame_fixture.AT", at.isoformat()):
                self.ingest(db, event_data)
            fee_mode.set_enabled(db, False)
            _, original = native_book(db, at)

        sequence = 10

        def publish(
            levels, *, ttl=60, different_line=False, reason=None, source_time=False
        ):
            nonlocal sequence
            sequence += 1
            received = datetime.now(timezone.utc)
            book = dict(
                deepcopy(original),
                levels=[
                    dict(price=price, quantity=quantity) for price, quantity in levels
                ],
                source_at=received.isoformat() if reason or source_time else None,
                received_at=received.isoformat(),
                valid_until=(received + timedelta(seconds=ttl)).isoformat(),
                sequence=sequence,
                receipts=[
                    dict(
                        status=200,
                        path=f"/v3/public/catalog/markets/{original['market_id']}/book",
                        sequence=sequence,
                        received_at=received.isoformat(),
                        headers={"date": format_datetime(received, usegmt=True)},
                    )
                ],
            )
            if different_line:
                record = book["_record"]
                record["selection"]["signed_line"] = "-2.5"
                record["quote"]["source"]["native_line"] = "-2.5"
                book["contract"].update(expected(record))
            if reason:
                book["reason"] = reason
            with self.connect() as db:
                outcome = native_trading.publish(db, {"target": book}, at=received)
                assert outcome["published"] == 1, outcome
                return db.execute(
                    "SELECT payload->'row' AS row FROM native_trading_snapshot "
                    "ORDER BY created_at DESC LIMIT 1"
                ).fetchone()["row"]

        initial = publish([(".25", "10000"), (".30", "300000")])
        amount_path = "/api/research/dashboard-liquidity"
        identity = dict(
            market_id=initial["market_id"],
            pull_id=initial["pull_id"],
            offer_id=initial["id"],
            revision=initial["revision"],
        )
        held, release = asyncio.Event(), asyncio.Event()
        delay_next = False
        previews = []
        amount_requests = []

        @web.middleware
        async def observe_amount(request, handler):
            nonlocal delay_next
            if request.path != amount_path:
                return await handler(request)
            response = await handler(request)
            if response.status == 200:
                packet = json.loads(response.body)
                if packet["result"]["liquidity"].get("sizing_mode") == "fixed_profit":
                    return response
                previews.append(packet)
                if delay_next:
                    delay_next = False
                    held.set()
                    await release.wait()
            return response

        provider = InjectedTestProvider()
        provider.status = lambda: {}
        with patch("app.dashboard.research_api.connect", self.connect):
            app = create_app(provider, owner())
        app.middlewares.append(observe_amount)
        async with TestServer(app) as server, async_playwright() as playwright:
            phone = width < 760
            browser = await playwright.chromium.launch()
            tab = await browser.new_page(
                viewport={"width": width, "height": 844},
                has_touch=phone,
                is_mobile=phone,
            )
            await tab.add_init_script("""(() => {
                window.notices = [];
                window.EventSource = class extends EventSource {
                  constructor(...args) {
                    super(...args);
                    this.addEventListener('message', event => notices.push(JSON.parse(event.data)));
                  }
                };
                window.setDashboardHidden = hidden => {
                  Object.defineProperty(document, 'hidden', {configurable: true, value: hidden});
                  document.dispatchEvent(new Event('visibilitychange'));
                };
            })()""")
            origin = str(server.make_url("/"))
            external = []

            def record_request(request):
                if not request.url.startswith(origin):
                    external.append(request.url)
                if urlparse(request.url).path == amount_path:
                    body = request.post_data_json
                    if "amount" in body:
                        amount_requests.append(body)

            tab.on("request", record_request)
            dialog = tab.get_by_role("dialog")
            advanced = dialog.locator(".dashboard-advanced-sizing")
            result = advanced.locator(".amount-result")
            budget = advanced.get_by_role("spinbutton", name="Cash budget")
            button = tab.locator(
                f'#dashboard-rows button[data-quote$=":{initial["id"]}"]'
            ).first
            path = f"/?board_sport=NBA&board_family=spread&board_venue=novig&board_view={view}"

            async def selected_budget(amount, supported):
                async with tab.expect_response(
                    lambda answer: (
                        urlparse(answer.url).path == amount_path
                        and answer.request.post_data_json.get("amount") == str(amount)
                    )
                ) as response:
                    await advanced.get_by_role(
                        "button", name=f"${amount}", exact=True
                    ).click()
                reply = await response.value
                data = await reply.json()
                assert reply.ok, data
                modeled = data["result"]["liquidity"]
                assert Fraction(modeled["modeled_stake_usd"]) == supported
                assert Fraction(modeled["modeled_average_price"]) == Fraction(".25")
                assert (
                    data["result"]["preview_offer"]["revision"] == initial["revision"]
                )
                await expect(result).to_contain_text(f"${supported}.00")
                await expect(budget).to_have_value(str(amount))
                return modeled

            try:
                await tab.goto(str(server.make_url(path)))
                await tab.wait_for_function(
                    "() => notices.some(notice => notice.ready)"
                )
                await expect(button).to_be_visible()
                row_top = (await button.bounding_box())["y"]
                await button.click()
                await expect(dialog).to_be_visible()
                await dialog.locator(INSPECTOR_DETAILS).click()
                await dialog.get_by_text("Advanced sizing", exact=True).click()
                await expect(budget).to_be_visible()
                export_url = (
                    origin + "api/research/market-export?" + urlencode(identity)
                )
                opening_export = await tab.request.get(export_url)
                opening_native = (await opening_export.json())["native_offer"]
                await expect(
                    dialog.get_by_role("link", name="Export saved evidence")
                ).to_have_count(0)
                assert opening_native["row"]["revision"] == initial["revision"]

                await selected_budget(25, 25)
                reference = opening_native["reference"]
                sportsbook = next(
                    price
                    for price in reference["prices"]
                    if price["side"] == reference["selected_outcome"]
                )
                comparison = dialog.locator("#dashboard-odds-comparison dd")
                await expect(comparison.nth(0)).to_have_text("4.00x (+300)")
                await expect(comparison.nth(2)).to_have_text(reference["fair_odds"])
                references = dialog.locator("#dashboard-reference-comparison")
                await references.locator("summary").click()
                await expect(
                    references.get_by_role("row").filter(has_text="Selected")
                ).to_contain_text(sportsbook["price_american"])
                await references.locator("summary").click()
                await selected_budget(500, 25)
                hundred = await selected_budget(100, 25)
                assert hundred["size_status"] == "partial_size"
                await expect(result).to_contain_text("$75.00")
                assert Fraction(hundred["limit_price"]) == Fraction(".25")
                await expect(
                    result.get_by_text("Book source time", exact=True)
                ).to_have_count(0)
                await expect(result).to_contain_text("Book ageConfirmed")

                await budget.focus()
                await dialog.evaluate("(element) => { element.scrollTop += 25; }")
                before_scroll = await dialog.evaluate("(element) => element.scrollTop")
                # Under the Ranked depth floor. The drawer has to resolve the
                # replacement from stored instrument identity rather than the list.
                thin = publish([(".4", "2000")], ttl=8)
                await expect(result).to_contain_text("$8.00", timeout=5500)
                await expect(budget).to_have_value("100")
                await expect(budget).to_be_focused()
                assert (
                    abs(
                        await dialog.evaluate("(element) => element.scrollTop")
                        - before_scroll
                    )
                    <= 5
                )
                if view == "ranked":
                    row = button.locator("xpath=ancestor::tr")
                    await expect(row).to_contain_text("Below minimum size")
                    await expect(button).to_have_attribute(
                        "data-exact-quote", re.compile(thin["revision"])
                    )
                assert any(
                    packet["result"].get("preview_offer", {}).get("revision")
                    == thin["revision"]
                    for packet in previews
                )
                await expect(result).to_contain_text("$8.00")
                publish([])
                await expect(result).to_contain_text("No displayed size")
                await expect(result).not_to_contain_text("$8.00")
                incompatible = publish([(".35", "80000")], different_line=True)
                await tab.wait_for_function(
                    "(revision) => notices.some(notice => notice.revision === revision)",
                    arg=incompatible["revision"],
                )
                await expect(result).to_contain_text("Current size unavailable")

                # A new current book can publish while the tab's EventSource
                # is detached. A reconnect must recheck even without its notice.
                await tab.evaluate("setDashboardHidden(true)")
                repaired = publish([(".5", "26000")])
                await tab.evaluate("setDashboardHidden(false)")
                await expect(
                    dialog.locator("#dashboard-odds-comparison")
                ).to_contain_text("2.00x (+100)", timeout=7500)
                await expect(result).to_contain_text("$100.00", timeout=7500)
                await expect(budget).to_have_value("100")
                assert any(
                    packet["result"].get("preview_offer", {}).get("revision")
                    == repaired["revision"]
                    for packet in previews
                )

                delay_next = True
                await advanced.get_by_role("button", name="$500", exact=True).click()
                await asyncio.wait_for(held.wait(), 5)
                latest = publish([(".48", "40000")])
                await advanced.get_by_role("button", name="$25", exact=True).click()
                await expect(budget).to_have_value("25")
                await expect(result).to_contain_text("2.08x (+108)")
                release.set()
                await expect(result).not_to_contain_text("$500.00")
                await expect(result).to_contain_text("2.08x (+108)")
                assert any(
                    packet["result"].get("preview_offer", {}).get("revision")
                    == latest["revision"]
                    and packet["result"]["liquidity"]["intended_stake_usd"] == "25"
                    for packet in previews
                )
                assert all(packet["provider_requests"] == 0 for packet in previews)
                assert all(
                    {key: request[key] for key in identity} == identity
                    for request in amount_requests
                )
                final_export = await tab.request.get(export_url)
                assert (await final_export.json())["native_offer"] == opening_native

                current_history = dialog.get_by_role(
                    "link", name="Current quote evidence"
                )
                original_history = dialog.get_by_role(
                    "link", name="Original quote evidence"
                )
                original_href = await original_history.get_attribute("href")
                assert parse_qs(urlparse(original_href).query)["revision"] == [
                    initial["revision"]
                ]
                await expect(current_history).to_have_attribute(
                    "href", re.compile(rf"[?&]revision={latest['revision']}(?:&|$)")
                )
                history_href = await current_history.get_attribute("href")
                exact_history = parse_qs(urlparse(history_href).query)
                assert exact_history["revision"] == [latest["revision"]]
                await current_history.click()
                await expect(tab.locator("#game-detail")).to_contain_text(
                    initial["game"]
                )
                await tab.get_by_text("Source records", exact=True).click()
                await expect(
                    tab.get_by_role("heading", name="Captured sportsbook comparison")
                ).to_be_visible()
                history_export = await tab.get_by_role(
                    "link", name="Export this exact observation"
                ).get_attribute("href")
                assert parse_qs(urlparse(history_export).query)["revision"] == [
                    latest["revision"]
                ]
                await tab.get_by_role("link", name="Back to Dashboard").click()
                await expect(button).to_be_in_viewport()
                if phone:
                    await expect(button).to_be_focused()
                    assert abs((await button.bounding_box())["y"] - row_top) <= 24
                    await expect(
                        tab.get_by_role("searchbox", name="Game")
                    ).to_have_value("")
                    await expect(tab.locator("#dashboard-view")).to_have_value(view)
                else:
                    await tab.get_by_role(
                        "button", name=re.compile(r"^Follow .*Novig$")
                    ).click()
                    followed = tab.get_by_role("complementary", name="Followed offer")
                    await expect(followed).to_contain_text("Original 2.08x (+108)")
                    await expect(followed).to_contain_text("Current 2.08x (+108)")
                    original_link = followed.get_by_role(
                        "link", name="Export original quote"
                    )
                    await expect(original_link).to_have_attribute(
                        "href", re.compile(r"^blob:")
                    )
                    async with tab.expect_download() as original_download:
                        await original_link.click()
                    original_bytes = (
                        await (await original_download.value).path()
                    ).read_bytes()
                    assert (
                        json.loads(original_bytes)["native_offer"]["row"]["revision"]
                        == latest["revision"]
                    )
                    await tab.locator(".dashboard-more-filters > summary").click()
                    await tab.get_by_role("combobox", name="Sport").select_option("NFL")
                    await expect(followed).to_contain_text("Current 2.08x (+108)")
                    publish([], reason="native_market_withdrawn")
                    await expect(followed).to_contain_text("Quote withdrawn")
                    with self.connect() as db:
                        db.execute(
                            "DELETE FROM native_trading_snapshot WHERE id=%s",
                            (latest["revision"],),
                        )
                    async with tab.expect_download() as retained_download:
                        await original_link.click()
                    assert (
                        await (await retained_download.value).path()
                    ).read_bytes() == original_bytes
                    publish([(".55", "45000")], source_time=True)
                    await expect(followed).to_contain_text("Current 1.82x (-122)")
                    await expect(followed).to_contain_text("-9.09% EV")
                    await expect(followed).to_contain_text("Original 2.08x (+108)")
                assert not external
            finally:
                release.set()
                await browser.close()


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class DashboardCommittedBooks(LatestBoardFixture):
    async def test_all_venues_keep_committed_books_past_receipt_age(
        self,
    ):
        with self.connect() as db:
            db.execute(
                "TRUNCATE native_trading_offer,native_trading_book_summary,native_trading_snapshot"
            )
        await self.verify_commits()

    async def test_each_venue_filter_preserves_committed_books(self):
        for venue in ("novig", "kalshi", "polymarket_us", "prophetx"):
            with self.subTest(venue=venue):
                with self.connect() as db:
                    db.execute(
                        "TRUNCATE native_trading_offer,native_trading_book_summary,native_trading_snapshot"
                    )
                await self.verify_commits(venue)

    async def verify_commits(self, selected_venue=""):
        from aiohttp.test_utils import TestServer
        from playwright.async_api import async_playwright, expect

        from app.collection.native_trading_identity import (
            native_event,
            record,
            expected,
        )
        from app.comparison.source_clock import NATIVE_BOOK_MAX_AGE_SECONDS
        from app.dashboard.workspace_app import create_app
        from app.storage import native_trading
        from tests.current_fixture import InjectedTestProvider
        from tests.test_current_state import owner
        from tests.test_liquidity_execution import admitted

        url = "/?board_sport=NBA&board_family=spread&board_view=all"
        labels = {
            "novig": "Novig",
            "kalshi": "Kalshi",
            "polymarket_us": "Polymarket US",
            "prophetx": "ProphetX",
        }
        venues = [selected_venue] if selected_venue else list(labels)
        if selected_venue:
            url += f"&board_venue={selected_venue}"
        provider = InjectedTestProvider()
        provider.status = lambda: {}
        with patch("app.dashboard.research_api.connect", self.connect):
            app = create_app(provider, owner())
        async with TestServer(app) as server, async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            page = await browser.new_page()
            at = datetime.now(timezone.utc)
            expiry = at + timedelta(seconds=NATIVE_BOOK_MAX_AGE_SECONDS)
            starts = (at + timedelta(hours=1)).isoformat()
            await page.clock.install(time=at)
            await page.add_init_script("""(() => {
              window.dashboardNotices = [];
              window.EventSource = class extends EventSource {
                constructor(...args) {
                  super(...args);
                  this.addEventListener('message', event => dashboardNotices.push(JSON.parse(event.data)));
                }
              };
            })()""")
            external, reads = [], []
            origin = str(server.make_url("/"))

            def record_read(request):
                if not request.url.startswith(origin):
                    external.append(urlparse(request.url).netloc)
                if urlparse(request.url).path == "/api/research/dashboard":
                    reads.append(parse_qs(urlparse(request.url).query))

            page.on("request", record_read)
            try:
                await page.goto(str(server.make_url(url)))
                await page.wait_for_function(
                    "() => dashboardNotices.some(notice => notice.ready)"
                )
                await expect(page.locator("#dashboard-rows > tr")).to_have_count(0)
                venue_books = page.locator("#dashboard-venue-books")
                await expect(venue_books.locator("li")).to_have_count(4)
                admin = await browser.new_page()
                await admin.goto(market_coverage_url(page.url))
                coverage = admin.locator("#dashboard-liquidity-coverage")
                control = coverage.get_by_text("Liquidity coverage", exact=True)
                await control.click()
                await expect(
                    coverage.get_by_text("No stored offers", exact=True)
                ).to_have_count(len(venues))
                await control.click()
                await admin.close()
                table = page.get_by_role("table", name="Latest saved snapshot")
                for venue in venues:
                    event = native_event(
                        venue,
                        f"{venue}-fixture-event",
                        "NBA",
                        starts,
                        {"home": "NBA:ORL", "away": "NBA:MIL"},
                        {"home": "Orlando Magic", "away": "Milwaukee Bucks"},
                        proof={"fixture": "exact team roles"},
                    )
                    selection = record(
                        venue,
                        event,
                        f"{venue}-market",
                        "home-side",
                        "buy",
                        "spread",
                        "home",
                        "-1.5",
                        settlement={},
                    )
                    book = admitted((".25", 200000), league="NBA", line="-1.5")
                    book["contract"].update(expected(selection))
                    book.update(
                        venue=venue,
                        event_id=event["id"],
                        market_id=f"{venue}-market",
                        outcome_id="home-side",
                        opposite_outcome_id="away-side",
                        native_side="buy",
                        source_at=at.isoformat(),
                        received_at=at.isoformat(),
                        valid_until=(expiry + timedelta(seconds=30)).isoformat(),
                        fee_valid_until=expiry.isoformat(),
                        legal_prices=[".25"],
                        sequence=0,
                        _record=selection,
                    )
                    with self.connect() as db:
                        result = native_trading.publish(db, {venue: book}, at=at)
                    assert result["published"] == 1
                    await page.wait_for_function(
                        """([venue, published]) => dashboardNotices.some(notice =>
                            notice.venue === venue && Date.parse(notice.commit_observed_at) >= Date.parse(published))""",
                        arg=[venue, at.isoformat()],
                    )
                    row = table.get_by_role("row").filter(has_text=labels[venue])
                    await expect(
                        venue_books.locator(
                            f'[data-venue="{venue}"] .dashboard-venue-price-count'
                        )
                    ).to_have_text("1 market with a stored price")
                    await expect(
                        row.locator(
                            '[data-label="Book status"] [data-book-state="fresh"]'
                        )
                    ).to_be_visible()
                    await expect(
                        row.get_by_text("EV unavailable", exact=True)
                    ).to_be_visible()
                    await expect(
                        row.locator('[data-label="Saved odds"]')
                    ).not_to_have_text("Unavailable")
                # Different durable revisions may arrive in one listener batch or
                # several browser messages. Only the last displayed price matters.
                before_burst = len(reads)
                with self.connect() as db:
                    for sequence in range(1, 7):
                        observed_at = datetime.now(timezone.utc)
                        price = ".30" if sequence == 6 else ".25"
                        update = dict(
                            book,
                            sequence=sequence,
                            source_at=observed_at.isoformat(),
                            received_at=observed_at.isoformat(),
                            legal_prices=[price],
                            levels=[dict(price=price, quantity="200000")],
                        )
                        result = native_trading.publish(
                            db, {venue: update}, at=observed_at
                        )
                        assert result["published"] == 1
                await expect(row.locator('[data-label="Saved odds"]')).to_contain_text(
                    "+233"
                )
                assert 1 <= len(reads) - before_burst <= 2
                assert page.url == str(server.make_url(url))
                await expect(page.locator("#dashboard-rows > tr")).to_have_count(
                    len(venues)
                )
                await page.evaluate("""() => {
                  for (const hidden of [true, false]) {
                    Object.defineProperty(document, 'hidden', {configurable: true, value: hidden});
                    document.dispatchEvent(new Event('visibilitychange'));
                  }
                }""")
                await page.wait_for_function(
                    "() => dashboardNotices.filter(notice => notice.ready).length === 2"
                )
                assert page.url == str(server.make_url(url))
                await page.locator(".dashboard-more-filters > summary").click()
                await expect(page.get_by_role("combobox", name="Sport")).to_have_value(
                    "NBA"
                )
                await expect(
                    page.get_by_role("combobox", name="Bet type")
                ).to_have_value("spread")
                await expect(page.get_by_role("combobox", name="Venue")).to_have_value(
                    selected_venue
                )
                assert all(
                    scope.get("venue", [""]) == [selected_venue] for scope in reads
                )
                # The browser passes the old receipt and fee clocks with no
                # new committed observation. Prices and counts stay together.
                await page.clock.pause_at(expiry - timedelta(milliseconds=500))
                await page.clock.run_for(1000)
                await expect(table.locator('[data-book-state="fresh"]')).to_have_count(
                    len(venues)
                )
                await expect(
                    venue_books.locator('[data-confirmed-count="1"]')
                ).to_have_count(len(venues))
                await expect(
                    venue_books.locator('[data-confirmed-count="0"]')
                ).to_have_count(4 - len(venues))
                await expect(
                    table.locator('[data-label="Saved odds"]').get_by_text(
                        "Unavailable", exact=True
                    )
                ).to_have_count(0)
                await expect(
                    table.locator('[data-label="Book status"]').get_by_text(
                        "supported", exact=False
                    )
                ).to_have_count(0)
                if not selected_venue:
                    saved = row.get_by_role("button", name=re.compile(r"View details$"))
                    async with page.expect_response(
                        lambda response: (
                            urlparse(response.url).path == "/api/research/market"
                        )
                    ) as frozen_read:
                        await saved.click()
                    frozen = await frozen_read.value
                    assert frozen.ok
                    saved_row = (await frozen.json())["native_offer"]["row"]
                    assert saved_row["posted"]["native_price_probability"] == "0.3"
                    assert parse_qs(urlparse(frozen.url).query)["revision"] == [
                        saved_row["revision"]
                    ]
                    dialog = page.get_by_role("dialog")
                    await expect(dialog).to_contain_text("Saved venue price")
                    await dialog.locator(INSPECTOR_DETAILS).click()
                    await dialog.get_by_text("Advanced sizing", exact=True).click()
                    await expect(
                        dialog.get_by_role("button", name="Evaluate amount")
                    ).to_be_visible()
                    await dialog.get_by_role("button", name="Close", exact=True).click()
                response = await page.request.get(
                    str(server.make_url("/api/research/dashboard-coverage"))
                )
                assert (await response.json())["provider_requests"] == 0
                assert not external
            finally:
                await browser.close()


def test_focused_venue_cards_adopt_current_counts_on_phone():
    from playwright.sync_api import expect, sync_playwright

    at = datetime.now(timezone.utc).replace(microsecond=0)

    def clock(seconds):
        return (at + timedelta(seconds=seconds)).isoformat()

    def summary(sport, seconds, count, expires=None):
        return dict(
            scope=dict(sport=sport, family=None, horizon_seconds=86400),
            read_at=clock(seconds),
            venues=[
                dict(
                    venue="novig",
                    confirmed_priced_markets=count,
                    next_expiry_at=clock(expires) if expires is not None else None,
                )
            ],
        )

    def focused(sport, seconds, count, expires=None, positives=()):
        return dict(
            read_at=clock(seconds),
            tracked_offers=[],
            positive_offers=list(positives),
            provider_requests=0,
            confirmed_venue_books=summary(sport, seconds, count, expires),
        )

    def full(sport, seconds, count, expires=None):
        return dict(
            focused(sport, seconds, count, expires),
            rows=[],
            total=0,
            offset=0,
            focused_updates=True,
            venue_books=[
                dict(
                    venue="novig",
                    known_markets=4,
                    access=dict(
                        collection="source_paused",
                        activity=dict(last_response_at=clock(-30)),
                    ),
                    last_priced_book_received_at=clock(-1800),
                    expiries=[dict(at=clock(5), count=1)],
                )
            ],
        )

    renewed = dict(
        offer(),
        id="a" * 64,
        venue="novig",
        native_source={"provider": "novig"},
        market_id="canonical:market",
        pull_id="native:renewed",
        family="spread",
        ranked_until=clock(30),
        eligible_until=clock(30),
        revision="renewed",
        posted={"native_price_probability": ".45"},
        calculation=dict(status="positive", net_ev_percent="8"),
    )
    initial = dict(
        renewed,
        ranked_until=clock(5),
        eligible_until=clock(5),
        revision="initial",
        pull_id="native:initial",
    )
    reads = []
    nfl_reads = []
    follow_seconds = 0
    hold_full = False
    send_wrong_scope = False

    def hold(kind, route):
        reads.append((kind, route))
        page.evaluate(
            "seen => document.documentElement.dataset.heldReads = seen", len(reads)
        )

    def held(index, kind):
        expect(page.locator("html")).to_have_attribute(
            "data-held-reads", str(index + 1)
        )
        assert reads[index][0] == kind
        return reads[index][1]

    def serve(route):
        url = urlparse(route.request.url)
        if url.path in ("/", "/admin"):
            route.fulfill(path=ASSETS / "dashboard.html", content_type="text/html")
        elif url.path == "/api/research/dashboard-live":
            if send_wrong_scope:
                route.fulfill(json=focused("NBA", 11, 1, 30, [renewed]))
            else:
                hold("focused", route)
        elif url.path == "/api/research/dashboard":
            sport = parse_qs(url.query)["sport"][0]
            if sport == "NFL":
                nfl_reads.append(route)
                route.fulfill(json=full("NFL", 9 + len(nfl_reads), 2, 60))
            elif hold_full:
                hold("full", route)
            else:
                route.fulfill(json=dict(full("NBA", 0, 1, 60), rows=[initial], total=1))
        elif url.path == "/api/research/market-export":
            route.fulfill(json={"original": initial["revision"]})
        elif url.path == "/api/research/dashboard-liquidity":
            proof = initial if not follow_seconds else renewed
            depth = dict(
                valid_until=proof["eligible_until"],
                reference_valid_until=clock(45),
                full_size_supported=True,
                available_purchase_usd="75",
                modeled_net_ev=".08",
            )
            route.fulfill(
                json=dict(
                    read_at=clock(follow_seconds),
                    result=dict(preview_offer=proof, liquidity=depth),
                )
            )
        elif (asset := ASSETS / Path(url.path).name).is_file():
            route.fulfill(path=asset)
        else:
            route.fulfill(status=404)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True)
        page.clock.install(time=at - timedelta(seconds=1))
        page.clock.pause_at(at)
        page.add_init_script("""window.EventSource = class {
          constructor() { window.updateStream = this; }
          close() {}
        };""")
        page.route("**/*", serve)
        page.goto("http://predict.fixture/?board_sport=NBA")
        card = page.locator('[data-venue="novig"]')
        count = card.locator(".dashboard-venue-price-count")
        arrivals = page.locator("#dashboard-new-list button")
        expect(count).to_have_text("1 market with a stored price")
        page.get_by_role("button", name=re.compile(r"^Follow ")).click()
        followed = page.locator("#dashboard-followed-current")
        expect(followed).to_contain_text("+8.00% EV")

        page.clock.run_for(5_000)
        expect(count).to_have_text("1 market with a stored price")
        assert count.get_attribute("data-confirmed-count") == "1"
        page.evaluate("updateStream.onmessage({data:'{}'})")
        with page.expect_request("**/api/research/dashboard-live?*"):
            page.clock.run_for(100)
        held(0, "focused").fulfill(json=focused("NBA", 5, 1, 30, [renewed]))
        expect(arrivals).to_have_count(1)
        expect(count).to_have_text("1 market with a stored price")
        expect(card).to_contain_text("4 markets tracked")
        expect(card).to_contain_text("Paused")
        expect(card.get_by_text("Last feed response", exact=False)).to_have_attribute(
            "data-as-of", clock(-30)
        )
        expect(
            card.get_by_text("Last saved priced book received", exact=False)
        ).to_have_attribute("data-as-of", clock(-1800))

        hold_full = True
        with page.expect_request("**/api/research/dashboard?*"):
            page.get_by_role("button", name="Refresh Dashboard").click()
        delayed = held(1, "full")
        follow_seconds = 7
        page.evaluate("updateStream.onmessage({data:'{}'})")
        with page.expect_request("**/api/research/dashboard-live?*"):
            page.clock.run_for(2_000)
        held(2, "focused").fulfill(json=focused("NBA", 7, 1, 30, [renewed]))
        expect(arrivals).to_have_count(1)

        with page.expect_request("**/api/research/dashboard-live?*"):
            delayed.fulfill(json=full("NBA", 6, 0))
        expect(count).to_have_text("1 market with a stored price")
        expect(arrivals).to_have_count(1)
        held(3, "focused").fulfill(json=focused("NBA", 8, 0))
        expect(count).to_have_text("0 markets with a stored price")
        expect(arrivals).to_have_count(0)
        expect(followed).not_to_contain_text("+8.00% EV")

        follow_seconds = 9
        page.evaluate("updateStream.onmessage({data:'{}'})")
        page.clock.run_for(100)
        expect(count).to_have_text("Checking stored price count")
        expect(followed).to_contain_text("+8.00% EV")
        held(4, "focused").fulfill(json=focused("NBA", 9, 1, 30, [renewed]))
        expect(count).to_have_text("1 market with a stored price")

        page.locator(".dashboard-more-filters > summary").click()
        page.get_by_role("combobox", name="Sport").select_option("NFL")
        expect(count).to_have_text("2 markets with a stored price")
        send_wrong_scope = True
        page.evaluate("updateStream.onerror()")
        page.clock.run_for(2_000)
        page.evaluate("updateStream.onmessage({data:'{\"ready\":true}'})")
        with page.expect_response("**/api/research/dashboard?*"):
            page.clock.run_for(100)
        expect(count).to_have_text("2 markets with a stored price")
        expect(arrivals).to_have_count(0)
        expect(followed).to_contain_text("+8.00% EV")
        assert len(nfl_reads) == 2
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        browser.close()


def test_focused_board_ranks_new_offers_outside_prepared_rows():
    from playwright.sync_api import expect, sync_playwright

    at = datetime.now(timezone.utc).replace(microsecond=0)

    def clock(seconds):
        return (at + timedelta(seconds=seconds)).isoformat()

    def quote(index, ev=None):
        label = f"Offer {index}"
        return dict(
            offer(),
            id=f"{index:064x}",
            bet_id=label,
            selection_label=label,
            market_id=f"canonical:{index}",
            pull_id=f"native:{index}",
            revision=str(index),
            native_source={"provider": "kalshi"},
            league="NBA",
            venue="kalshi",
            kickoff=clock(3600),
            book_status="fresh",
            upcoming=True,
            upcoming_unranked=ev is None,
            execution_valid_until=clock(120),
            liquidity=dict(status="full_size", modeled_stake_usd="125"),
            calculation=dict(
                status="unavailable"
                if ev is None
                else "positive"
                if ev > 0
                else "negative",
                net_ev_percent=None if ev is None else str(ev),
            ),
        )

    saved = [quote(i) for i in range(24)]
    newest = [quote(25, -4), quote(26, 8), quote(27, 2)]
    full = dict(
        schema="predict-dashboard-prepared-2",
        snapshot_state="ready",
        snapshot_built_at=clock(0),
        snapshot_valid_until=clock(90),
        served_at=clock(0),
        read_at=clock(0),
        rows=saved,
        total=len(saved),
        offset=0,
        focused_updates=True,
        focused_scopes=True,
    )
    focused = dict(
        read_at=clock(1),
        update_scope={"sport": "NBA"},
        tracked_offers=[],
        positive_offers=[],
        ranked_offers=newest,
    )

    def serve(route):
        url = urlparse(route.request.url)
        if url.path in ("/", "/admin"):
            route.fulfill(path=ASSETS / "dashboard.html", content_type="text/html")
        elif url.path == "/api/research/dashboard":
            route.fulfill(json=full)
        elif url.path == "/api/research/dashboard-live":
            route.fulfill(json=focused)
        elif (asset := ASSETS / Path(url.path).name).is_file():
            route.fulfill(path=asset)
        else:
            route.fulfill(status=404)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1400, "height": 780})
        page.clock.install(time=at - timedelta(seconds=1))
        page.clock.pause_at(at)
        page.add_init_script(
            "window.EventSource = class {constructor(){window.updateStream=this;} close(){} };"
        )
        page.route("**/*", serve)
        page.goto("http://predict.fixture/?board_sport=NBA")
        rows = page.locator("#dashboard-rows tr[data-bet]")
        expect(rows).to_have_count(24)
        page.evaluate("window.scrollTo(0, 420)")
        page.evaluate("updateStream.onmessage({data:JSON.stringify({sports:['NBA']})})")
        page.clock.run_for(100)
        expected = ["+8.00%", "+2.00%", "-4.00%"]
        ranked = page.locator("#dashboard-rows .dashboard-quoted-ev").filter(
            has_text=re.compile(r"^[+-]")
        )
        expect(ranked).to_have_text(expected)
        expect(rows).to_have_count(27)
        assert page.evaluate("window.scrollY") == 420

        # The ordinary refresh can return the same prepared snapshot even
        # though the committed live ranking has already moved on.
        with page.expect_response("**/api/research/dashboard?*"):
            page.clock.run_for(30_000)
        expect(ranked).to_have_text(expected)
        assert page.evaluate("window.scrollY") == 420
        browser.close()


@pytest.mark.parametrize("width", [1113, 390])
def test_published_worktable_replaces_the_whole_page_without_sport_reads(width):
    from playwright.sync_api import expect, sync_playwright

    at = datetime.now(timezone.utc)
    revision = 0
    served_after = 0
    state = "ready"
    failed = False
    requests = []
    feed_state = "failed"
    has_novig_prices = False

    def quote(identity, league, ev):
        return dict(
            offer(),
            id=identity * 64,
            revision=identity * 64,
            bet_id=identity,
            league=league,
            kickoff=(at + timedelta(hours=1)).isoformat(),
            book_status="fresh",
            calculation=dict(status="positive", net_ev_percent=ev),
            dashboard_depth=dict(status="full_size", available_purchase_usd="99"),
        )

    first, second = quote("a", "NCAAB", "2"), quote("b", "NHL", "8")
    first["other_quotes"] = [dict(quote("d", "NCAAB", "1"), bet_id="a", venue="novig")]
    replacement = quote("c", "NBA", "6")

    def serve(route):
        url = urlparse(route.request.url)
        path = url.path
        if path == "/":
            # Keep one primary quote in the viewport and the other below it.
            style = """<style>
                [data-bet="a"] > td > button[data-exact-quote] {position: fixed; top: 50px; left: 20px}
                [data-bet="b"] > td > button[data-exact-quote] {position: fixed; top: 1800px; left: 20px}
            </style>"""
            html = (
                (ASSETS / "dashboard.html")
                .read_text()
                .replace("</head>", style + "</head>")
            )
            route.fulfill(body=html, content_type="text/html")
        elif path == "/api/research/dashboard":
            requests.append((path, route.request.headers.get("if-none-match")))
            if failed:
                route.fulfill(status=503)
                return
            if state == "expired":
                route.fulfill(
                    json=dict(
                        worktable=True,
                        snapshot_state=state,
                        served_at=(at + timedelta(seconds=served_after)).isoformat(),
                    )
                )
                return
            if (
                route.request.headers.get("if-none-match") == f'"{revision}"'
                and state == "ready"
                and not has_novig_prices
                and feed_state == "failed"
            ):
                route.fulfill(status=304)
                return
            built = at + timedelta(seconds=revision)
            rows = [first, second] if revision == 0 else [replacement]
            if sport := parse_qs(url.query).get("sport"):
                rows = [row for row in rows if row["league"] == sport[0]]
            route.fulfill(
                json=dict(
                    worktable=True,
                    schema="predict-dashboard-1",
                    operation_id=f"{len(requests):032x}",
                    snapshot_version=str(revision),
                    snapshot_state=state,
                    read_at=built.isoformat(),
                    publication_revision=built.isoformat(),
                    availability_revision=f"{feed_state}:{has_novig_prices}",
                    served_at=(at + timedelta(seconds=served_after)).isoformat(),
                    snapshot_built_at=built.isoformat(),
                    snapshot_valid_until=(built + timedelta(seconds=30)).isoformat(),
                    snapshot_expires_at=(built + timedelta(seconds=150)).isoformat(),
                    focused_updates=True,
                    focused_scopes=True,
                    ranked_offers=[second],
                    venue_books=[
                        dict(
                            venue="novig",
                            known_markets=2,
                            expiries=[
                                dict(count=1, at=(at + timedelta(hours=1)).isoformat())
                            ]
                            if has_novig_prices
                            else [],
                            access=dict(activity=dict(state=feed_state)),
                        )
                    ],
                    rows=rows,
                    total=len(rows),
                    offset=0,
                )
            )
        elif path == "/api/research/dashboard-live":
            requests.append((path, None))
            route.fulfill(status=503)
        elif (asset := ASSETS / Path(path).name).is_file():
            route.fulfill(path=asset)
        else:
            route.fulfill(status=404)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        witness = browser.new_page(viewport={"width": width, "height": 844})
        witness.add_init_script("window.EventSource = class {close(){}};")
        witness.route("**/*", serve)
        witness.goto("http://predict.fixture/")
        alternate = witness.locator('#dashboard-rows [data-bet="a"] details')
        expect(alternate.locator("button[data-exact-quote]")).to_have_count(1)
        expect(alternate).not_to_have_attribute("open", "")
        observed = witness.wait_for_function(
            """() => performance.getEntriesByName('predict-dashboard-visible')[0]
            ?.detail.revisions""",
            timeout=5000,
        ).json_value()
        assert observed == ["a" * 64]
        witness.close()
        requests.clear()
        page = browser.new_page(viewport={"width": width, "height": 844})
        page.clock.install()
        page.add_init_script(
            "window.EventSource = class {constructor(){window.stream=this;} close(){}};"
        )
        page.route("**/*", serve)
        page.goto("http://predict.fixture/")
        page.evaluate("window.boardInstance = true")
        rows = page.locator("#dashboard-rows tr[data-bet]")
        expect(rows).to_have_count(2)
        feed_warning = page.get_by_text(
            "Predict collection delayed for Novig.", exact=True
        )
        expect(feed_warning).to_be_visible()
        expect(rows.locator(".dashboard-quoted-ev")).to_have_text(["+2.00%", "+8.00%"])
        expect(rows.locator(".dashboard-book-cue").first).to_contain_text("$99")
        assert rows.evaluate_all("(rows) => rows.map(row => row.dataset.bet)") == [
            "a",
            "b",
        ]
        page.get_by_label("Sport", exact=True).select_option("NHL")
        expect(rows).to_have_count(1)
        expect(rows.first).to_have_attribute("data-bet", "b")
        page.get_by_label("Sport", exact=True).select_option("")
        expect(rows).to_have_count(2)
        refresh = page.get_by_role("button", name="Refresh Dashboard")
        has_novig_prices = True
        refresh.click()
        expect(feed_warning).to_be_hidden()
        has_novig_prices = False
        feed_state = "retrying"
        refresh.click()
        expect(feed_warning).to_be_hidden()
        feed_state = "failed"
        served_after = 31
        state = "refreshing"
        refresh.click()
        updating = page.get_by_text(
            "Predict collection delayed for Novig. Updating board. Showing last published offers.",
            exact=True,
        )
        expect(updating).to_be_visible()
        expect(page.get_by_text("Last published board", exact=True)).to_be_visible()
        expect(rows).to_have_count(2)
        expect(rows.locator(".dashboard-quoted-ev")).to_have_text(["+2.00%", "+8.00%"])
        expect(rows.locator(".dashboard-book-cue").first).to_contain_text("$99")
        state = "deferred"
        refresh.click()
        paused = page.get_by_text(
            "Predict collection delayed for Novig. Board updates paused for scheduled capture. Showing last published offers.",
            exact=True,
        )
        expect(paused).to_be_visible()
        expect(rows).to_have_count(2)
        state = "delayed"
        refresh.click()
        delayed = page.get_by_text(
            "Predict collection delayed for Novig. Board refresh delayed. Showing last published offers.",
            exact=True,
        )
        expect(delayed).to_be_visible()
        expect(rows).to_have_count(2)
        page.evaluate(
            "stream.onmessage({data:JSON.stringify({sports:['NCAAB','NHL','MLB']})})"
        )
        state = "ready"
        served_after = revision = 32
        feed_state = "receiving"
        page.clock.run_for(5_100)
        expect(rows).to_have_count(1)
        expect(rows.first).to_have_attribute("data-bet", "c")
        expect(delayed).to_be_hidden()
        expect(feed_warning).to_be_hidden()
        failed = True
        page.clock.run_for(5_100)
        expect(
            page.get_by_text(
                "Couldn’t refresh the board. Showing the last successful read."
            )
        ).to_be_visible()
        expect(rows.first).to_have_attribute("data-bet", "c")
        failed = False
        with page.expect_response("**/api/research/dashboard?*"):
            page.evaluate("dispatchEvent(new Event('online'))")
        assert requests[-1][1] is None
        expect(
            page.get_by_text(
                "Couldn’t refresh the board. Showing the last successful read."
            )
        ).to_be_hidden()
        revision = 0
        with page.expect_response("**/api/research/dashboard?*"):
            refresh.click()
        expect(refresh).to_be_enabled()
        expect(rows.first).to_have_attribute("data-bet", "c")
        failed = True
        page.clock.fast_forward(152_000)
        expired = page.get_by_text(
            "Board refresh delayed. Waiting for an updated board.", exact=True
        )
        expect(expired).to_be_visible()
        expect(rows).to_have_count(0)
        failed = False
        state = "expired"
        served_after = 182
        refresh.click()
        expect(expired).to_be_visible()
        expect(rows).to_have_count(0)
        cold = browser.new_page(viewport={"width": width, "height": 844})
        cold.route("**/*", serve)
        cold.goto("http://predict.fixture/")
        expect(cold.get_by_text(expired.inner_text(), exact=True)).to_be_visible()
        expect(cold.locator("#dashboard-rows tr")).to_have_count(0)
        cold.close()
        revision = served_after = 183
        state = "ready"
        refresh.click()
        expect(rows.first).to_have_attribute("data-bet", "c")
        expect(expired).to_be_hidden()
        assert page.evaluate("window.boardInstance")
        assert {path for path, _ in requests} == {"/api/research/dashboard"}
        browser.close()


@pytest.mark.parametrize("width", [1113, 390])
@pytest.mark.parametrize("full_failure", [False, True])
def test_focused_failure_keeps_other_sports_current_until_failed_sport_recovers(
    width, full_failure
):
    from playwright.sync_api import expect, sync_playwright

    at = datetime.now(timezone.utc).replace(microsecond=0)

    def clock(seconds):
        return (at + timedelta(seconds=seconds)).isoformat()

    def quote(sport, key, value):
        return dict(
            offer(),
            id=key * 64,
            bet_id=sport,
            market_id=f"canonical:{sport}",
            pull_id=f"native:{sport}:{value}",
            revision=f"{sport}:{value}",
            league=sport,
            upcoming=True,
            native_source={"provider": "kalshi"},
            book_status="fresh",
            venue="kalshi",
            kickoff=clock(3600),
            calculated_at=clock(0),
            execution_valid_until=clock(20),
            liquidity=dict(status="full_size", modeled_stake_usd="125"),
            calculation=dict(status="positive", net_ev_percent=value),
        )

    nba, nhl = quote("NBA", "a", "8"), quote("NHL", "b", "10")
    attempts, full_reads = [], []
    phase = "busy"
    hockey_updates = 0

    def serve(route):
        nonlocal hockey_updates
        url = urlparse(route.request.url)
        if url.path in ("/", "/admin"):
            route.fulfill(path=ASSETS / "dashboard.html", content_type="text/html")
        elif url.path == "/api/research/dashboard":
            full_reads.append(route.request.url)
            if full_failure and len(full_reads) > 1:
                route.fulfill(status=503)
                return
            prepared = (
                {}
                if full_failure
                else dict(
                    schema="predict-dashboard-prepared-2",
                    snapshot_state="ready",
                    snapshot_built_at=clock(0),
                    snapshot_valid_until=clock(90),
                )
            )
            route.fulfill(
                json=dict(
                    **prepared,
                    served_at=clock(0),
                    read_at=clock(0),
                    rows=[nba, nhl],
                    total=2,
                    offset=0,
                    focused_updates=True,
                    focused_scopes=True,
                )
            )
        elif url.path == "/api/research/dashboard-live":
            scope = {
                key.removeprefix("update_"): values[0]
                for key, values in parse_qs(url.query).items()
                if key.startswith("update_")
            }
            attempts.append((scope["sport"], scope.get("family")))
            if scope["sport"] == "NBA":
                if (
                    phase == "busy"
                    or phase == "partial"
                    and scope.get("family") == "spread"
                ):
                    route.fulfill(status=503, headers={"Retry-After": "1"})
                    return
                if phase == "partial" and "family" not in scope:
                    route.fulfill(status=409)
                    return
            else:
                hockey_updates += 1
            route.fulfill(
                json=dict(
                    update_scope=scope,
                    read_at=clock(len(attempts) / 100),
                    tracked_offers=[
                        quote("NBA", "a", "9"),
                        quote("NHL", "b", str(10 + hockey_updates)),
                    ]
                    if scope["sport"] == "NBA"
                    else [quote("NHL", "b", str(10 + hockey_updates))],
                    positive_offers=[],
                )
            )
        elif (asset := ASSETS / Path(url.path).name).is_file():
            route.fulfill(path=asset)
        else:
            route.fulfill(status=404)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(
            viewport={"width": width, "height": 844}, has_touch=width == 390
        )
        page.clock.install(time=at - timedelta(seconds=1))
        page.clock.pause_at(at)
        page.add_init_script("""window.EventSource = class {
          constructor() { window.updateStream = this; }
          close() {}
        };""")
        page.route("**/*", serve)
        page.goto("http://predict.fixture/")
        basketball = page.locator('tr[data-bet="NBA"]')
        hockey = page.locator('tr[data-bet="NHL"]')
        ranked = page.locator("#dashboard-ranked-count")
        status = page.locator("#dashboard-status")
        expect(ranked).to_have_text("2 ranked")
        if full_failure:
            page.evaluate("""for (const option of [...document.querySelector('#dashboard-sport').options]) {
              if (option.value && !['NBA', 'NHL'].includes(option.value)) option.remove();
            }""")

        def notice(*sports):
            page.evaluate(
                "sports => updateStream.onmessage({data:JSON.stringify({sports})})",
                sports,
            )
            page.clock.run_for(100)

        if full_failure:
            page.get_by_role("button", name="Refresh Dashboard").click()
        else:
            notice("NBA", "NHL")
        expect(status).to_have_text("Live updates delayed for NBA.")
        expect(page.locator("#dashboard-saved-as-of")).to_contain_text(
            "Board read" if full_failure else "Board updated"
        )
        expect(basketball.get_by_text("+8.00%", exact=True)).to_be_visible()
        expect(basketball.get_by_text("$125.00 supported", exact=True)).to_be_visible()
        expect(hockey.get_by_text("+11.00%", exact=True)).to_be_visible()
        expect(hockey.get_by_text("$125.00 supported", exact=True)).to_be_visible()
        expect(ranked).to_have_text("2 ranked")

        notice("NHL")
        expect(hockey.get_by_text("+12.00%", exact=True)).to_be_visible()
        assert attempts == [("NBA", None), ("NHL", None), ("NHL", None)]

        phase = "partial"
        with page.expect_response(
            lambda response: (
                response.status == 503 and "update_family=spread" in response.url
            )
        ):
            page.clock.run_for(1_100)
        assert attempts[-3:] == [("NBA", None), ("NBA", "moneyline"), ("NBA", "spread")]
        expect(basketball.get_by_text("+9.00%", exact=True)).to_be_visible()
        expect(hockey.get_by_text("+12.00%", exact=True)).to_be_visible()
        expect(ranked).to_have_text("2 ranked")

        phase = "recovered"
        page.clock.run_for(2_400)
        expect(basketball.get_by_text("+9.00%", exact=True)).to_be_visible()
        expect(status).to_have_text("")
        expect(ranked).to_have_text("2 ranked")
        assert attempts[-3:] == [
            ("NBA", "moneyline"),
            ("NBA", "spread"),
            ("NBA", "total"),
        ]
        assert len(full_reads) == (2 if full_failure else 1)
        browser.close()


def test_upcoming_keeps_quiet_books_and_negative_ev_through_other_kickoff():
    from playwright.sync_api import expect, sync_playwright

    at = datetime.now(timezone.utc).replace(microsecond=0)

    def clock(seconds):
        return (at + timedelta(seconds=seconds)).isoformat()

    def upcoming(name, kickoff, size_until, reference_until):
        return dict(
            offer(),
            id=name,
            bet_id=name,
            game=name,
            venue="novig",
            upcoming=True,
            market_id=f"market:{name}",
            pull_id=f"native:{name}",
            revision="original",
            kickoff=clock(kickoff),
            native_source={"provider": "novig"},
            book_status="fresh",
            eligible_until=clock(size_until),
            ranked_until=clock(size_until),
            posted={"native_price_probability": ".5"},
            display=dict(posted_odds="+100", fair_odds="+150", net_ev="-20.00%"),
            calculation=dict(status="negative", net_ev_percent="-20", as_of=clock(-2)),
            liquidity=dict(
                reference_valid_until=clock(reference_until),
                valid_until=clock(size_until),
            ),
            dashboard_depth=dict(
                status="full_size",
                available_purchase_usd="100",
                valid_until=clock(size_until),
            ),
            saved_price=dict(
                posted={"native_price_probability": ".5"}, odds="+100", as_of=clock(-3)
            ),
            saved_reference=dict(
                odds="+150", as_of=clock(-30), valid_until=clock(reference_until)
            ),
        )

    departing = upcoming("Early matchup", 5, 5, 30)
    future = upcoming("Later matchup", 3600, 10, 15)
    scheduled = [
        dict(title=row["game"], league=row["league"], kickoff=row["kickoff"])
        for row in (departing, future)
    ]

    def packet(row, seconds, total):
        return dict(
            rows=[row],
            total=total,
            live_total=1,
            read_at=clock(seconds),
            offset=0,
            focused_updates=True,
            scheduled_games=scheduled,
            schedule_only=[],
            provider_requests=0,
        )

    pending = []

    def serve(route):
        path = urlparse(route.request.url).path
        if path == "/":
            route.fulfill(path=ASSETS / "dashboard.html", content_type="text/html")
        elif (
            path == "/api/research/dashboard"
            and page.evaluate("Date.now()") >= (at.timestamp() + 5) * 1000
        ):
            pending.append(route)
            page.evaluate("document.documentElement.dataset.refilling = 'true'")
        elif path == "/api/research/dashboard":
            route.fulfill(json=packet(departing, 0, 2))
        elif (asset := ASSETS / Path(path).name).is_file():
            route.fulfill(path=asset)
        else:
            route.fulfill(status=404)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.add_init_script("window.EventSource = undefined")
        page.clock.install(time=at - timedelta(seconds=1))
        page.clock.pause_at(at)
        page.route("**/*", serve)
        page.goto("http://predict.fixture/")
        table = page.get_by_role("table", name="Upcoming markets")
        expect(table).to_contain_text("Early matchup")
        expect(table).to_contain_text("-20.00%")
        expect(table).to_contain_text("$100.00")

        page.clock.run_for(5_000)
        expect(page.locator("html")).to_have_attribute("data-refilling", "true")
        slate = page.get_by_role("region", name="Next 24 hours")
        expect(slate).to_contain_text("Later matchup")
        expect(slate).not_to_contain_text("Early matchup")
        expect(table).to_have_count(0)
        pending[0].fulfill(json=packet(future, 5, 1))
        expect(table).to_contain_text("Later matchup")
        expect(table).to_contain_text("$100.00")

        page.clock.run_for(11_000)
        expect(table).to_contain_text("Later matchup")
        expect(table).to_contain_text("$100.00")
        expect(table.locator('[data-label="Fair odds"]')).to_contain_text("+150")
        expect(table.locator('[data-label="Posted odds"]')).to_contain_text("+100")
        expect(table.locator('[data-label="Recorded EV"]')).to_contain_text("-20.00%")
        assert len(pending) == 1
        browser.close()


def test_dashboard_keeps_a_delayed_first_quote_and_batches_update_notices():
    import asyncio

    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from playwright.async_api import async_playwright, expect

    async def journey():
        now = datetime.now(timezone.utc)
        local = now - timedelta(hours=4)
        opened, release, finish, reread = [asyncio.Event() for _ in range(4)]
        reads = []

        async def board(_request):
            at = now + timedelta(seconds=1 if reads else 0)
            row = dict(
                offer(),
                venue="novig",
                native_source={"provider": "novig"},
                book_status="fresh",
                eligible_until=(
                    at + timedelta(milliseconds=500 if not reads else 5000)
                ).isoformat(),
                posted={"native_price_probability": ".25"},
                display={"posted_odds": "+300"},
                calculation={"status": "unavailable", "net_ev_ratio": None},
                liquidity={"status": "full_size", "modeled_stake_usd": "100"},
            )
            reads.append(at)
            if len(reads) == 1:
                opened.set()
                await release.wait()
            else:
                reread.set()
            return web.json_response(
                dict(rows=[row], total=1, offset=0, read_at=at.isoformat())
            )

        async def stream(request):
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            await response.write(b": connected\n\n")
            await finish.wait()
            return response

        async def page_response(_request):
            return web.FileResponse(ASSETS / "dashboard.html")

        app = web.Application()
        app.router.add_get("/", page_response)
        app.router.add_get("/api/research/dashboard", board)
        app.router.add_get("/api/research/dashboard-updates", stream)
        app.router.add_static("/view/current", ASSETS)
        async with TestServer(app) as server, async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            page = await browser.new_page()
            await page.clock.install(time=local)
            await page.add_init_script("""window.EventSource = class extends EventSource {
              constructor(...args) { super(...args); window.dashboardStream = this; }
            };""")
            try:
                await page.goto(str(server.make_url("/?board_view=all")))
                await asyncio.wait_for(opened.wait(), 5)
                await page.wait_for_function(
                    "() => dashboardStream.readyState === EventSource.OPEN"
                )
                await page.clock.pause_at(local + timedelta(seconds=1))
                release.set()
                table = page.get_by_role("table", name="Latest saved snapshot")
                await expect(table.locator('[data-book-state="fresh"]')).to_be_visible()
                price = table.locator('[data-label="Saved odds"]')
                await expect(price).to_have_text("4.00x (+300)")
                await expect(
                    table.locator('[data-label="Book status"]').get_by_text(
                        "supported", exact=False
                    )
                ).to_have_count(0)

                for _ in range(6):
                    await page.evaluate(
                        "dashboardStream.dispatchEvent(new MessageEvent('message'))"
                    )
                    await page.clock.run_for(25)
                assert len(reads) == 1
                await page.clock.run_for(100)
                await asyncio.wait_for(reread.wait(), 2)
                await expect(price).to_have_text("4.00x (+300)")
                await expect(
                    table.locator(
                        '[data-label="Book status"] [data-book-state="fresh"]'
                    )
                ).to_be_visible()
                assert len(reads) == 2
            finally:
                release.set()
                finish.set()
                await browser.close()

    asyncio.run(journey())


def test_dashboard_uses_measured_admission_at_kickoff():
    from playwright.sync_api import expect, sync_playwright

    now = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)
    local = now - timedelta(hours=4)
    row = dict(
        offer(),
        book_status="fresh",
        eligible_until=(now + timedelta(seconds=1)).isoformat(),
        kickoff=(now + timedelta(seconds=1)).isoformat(),
        times=dict(calculated_at=now.isoformat()),
        native_source=dict(provider="novig"),
        venue="novig",
        market_id="native-market",
        pull_id="native:calculated-revision",
        revision="calculated-revision",
        calculation=dict(status="positive", net_ev_percent="8.80"),
    )
    held = []

    def serve(route):
        path = urlparse(route.request.url).path
        if path == "/":
            route.fulfill(path=ASSETS / "dashboard.html", content_type="text/html")
        elif path == "/api/research/dashboard":
            held.append(route)
        elif (asset := ASSETS / Path(path).name).is_file():
            route.fulfill(path=asset)
        else:
            route.fulfill(status=404)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.clock.install(time=local)
        page.clock.pause_at(local + timedelta(seconds=1))
        page.route("**/*", serve)
        with page.expect_request("**/api/research/dashboard?*"):
            page.goto("http://predict.fixture/")
        page.clock.run_for(4000)
        held[0].fulfill(
            json=dict(
                rows=[row], total=1, offset=0, read_at=now.isoformat(), pre_read_ms=3250
            )
        )
        live = page.locator('.dashboard-quoted-ev[data-sign="positive"]')
        expect(live).to_have_text("+8.80%")
        page.clock.run_for(250)
        expect(live).to_have_count(0)
        expect(page.locator("#dashboard-rows tr")).to_have_count(0)
        expect(
            page.locator("#dashboard-new-offers").get_by_role("button")
        ).to_have_count(0)
        browser.close()


@pytest.mark.parametrize("interruption", ["listener", "transport"])
def test_prepared_dashboard_reconciles_missed_withdrawal_on_reconnect(interruption):
    from playwright.sync_api import expect, sync_playwright

    at = datetime.now(timezone.utc).replace(microsecond=0)
    kickoff = (at + timedelta(hours=1)).isoformat()
    row = dict(
        offer(),
        id="a" * 64,
        bet_id="NHL",
        league="NHL",
        venue="kalshi",
        game="Seattle Kraken at Anaheim Ducks",
        selection_label="Anaheim Ducks",
        book_status="fresh",
        kickoff=kickoff,
        upcoming=True,
        native_source={"provider": "kalshi"},
        calculation=dict(status="positive", net_ev_percent="8"),
    )
    withdrawn = dict(
        row,
        book_status="withdrawn",
        eligibility_reason="native_market_withdrawn",
        calculation=dict(status="unavailable"),
        display=dict(row["display"], posted_odds=None),
    )
    full_reads, updates = [], []

    def serve(route):
        url = urlparse(route.request.url)
        if url.path in ("/", "/admin"):
            route.fulfill(path=ASSETS / "dashboard.html", content_type="text/html")
        elif url.path == "/api/research/dashboard":
            full_reads.append(route.request.url)
            route.fulfill(
                json=dict(
                    schema="predict-dashboard-prepared-2",
                    snapshot_state="ready",
                    snapshot_built_at=at.isoformat(),
                    snapshot_valid_until=kickoff,
                    served_at=at.isoformat(),
                    read_at=at.isoformat(),
                    rows=[row],
                    total=1,
                    offset=0,
                    focused_updates=True,
                    focused_scopes=True,
                )
            )
        elif url.path == "/api/research/dashboard-live":
            params = parse_qs(url.query)
            sport = params["update_sport"][0]
            updates.append(sport)
            assert params["pins"] == [row["id"]]
            route.fulfill(
                json=dict(
                    update_scope=dict(sport=sport),
                    read_at=(at + timedelta(milliseconds=len(updates))).isoformat(),
                    tracked_offers=[withdrawn],
                    positive_offers=[],
                )
            )
        elif (asset := ASSETS / Path(url.path).name).is_file():
            route.fulfill(path=asset)
        else:
            route.fulfill(status=404)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.clock.install(time=at - timedelta(seconds=1))
        page.clock.pause_at(at)
        page.add_init_script("""window.updateStreams = [];
          window.EventSource = class {
            constructor() { updateStreams.push(this); }
            close() {}
          };""")
        page.route("**/*", serve)
        page.goto("http://predict.fixture/")
        hockey = page.locator('tr[data-bet="NHL"]')
        expect(hockey.get_by_text("+8.00%", exact=True)).to_be_visible()
        page.evaluate("updateStreams[0].onmessage({data:'{\"ready\":true}'})")
        page.clock.run_for(100)
        assert not updates and len(full_reads) == 1

        if interruption == "transport":
            page.evaluate("updateStreams[0].onerror()")
            page.clock.run_for(2_000)
            assert page.evaluate("updateStreams.length") == 2
            notice = dict(ready=True)
        else:
            # The server can coalesce readiness with an unrelated committed notice.
            notice = dict(ready=True, resumed=True, sport="NBA", sports=["NBA"])
        with page.expect_response(lambda response: "update_sport=NHL" in response.url):
            page.evaluate(
                "notice => updateStreams.at(-1).onmessage({data:JSON.stringify(notice)})",
                notice,
            )
            page.clock.run_for(100)
        expect(hockey.get_by_text("Quote withdrawn", exact=True)).to_be_visible()
        expect(hockey.get_by_text("EV unavailable", exact=True)).to_be_visible()
        assert set(updates) == {"NFL", "NCAAF", "NBA", "NCAAB", "MLB", "NHL"}
        assert len(updates) == 6 and len(full_reads) == 1
        browser.close()


@pytest.mark.parametrize("venue", ["novig", "kalshi", "polymarket_us", "prophetx", ""])
def test_dashboard_reconnects_and_coalesces_fallback_while_catching_up(venue):
    import asyncio

    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from playwright.async_api import async_playwright, expect

    async def journey():
        now = datetime.now(timezone.utc)
        opening = asyncio.Event()
        held = asyncio.Event()
        release = asyncio.Event()
        finish = asyncio.Event()
        stream_scopes = []
        board_scopes = []
        failed_reads = []
        row = dict(
            offer(),
            venue=venue or "novig",
            pull_id="committed-pull",
            id="committed-offer",
            line="-1.5",
            eligible_until=(now + timedelta(seconds=60)).isoformat(),
            calculation={"status": "positive"},
        )

        async def page_response(_request):
            return web.FileResponse(ASSETS / "dashboard.html")

        async def board(request):
            board_scopes.append(dict(request.query))
            if len(board_scopes) == 2:
                held.set()
                await release.wait()
            rows = (
                [row]
                if opening.is_set() and request.query.get("sport") == "NCAAB"
                else []
            )
            return web.json_response(
                dict(rows=rows, total=len(rows), offset=0, read_at=now.isoformat())
            )

        async def stream(request):
            stream_scopes.append(dict(request.query))
            if len(stream_scopes) == 1:
                raise web.HTTPServiceUnavailable(headers={"Retry-After": "2"})
            await opening.wait()
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            # A book committed while the stream was down, so no revision notice follows.
            await response.write(b'data: {"ready":true}\n\n')
            await finish.wait()
            return response

        app = web.Application()
        app.router.add_get("/", page_response)
        app.router.add_get("/api/research/dashboard", board)
        app.router.add_get("/api/research/dashboard-updates", stream)
        app.router.add_static("/view/current", ASSETS)
        async with TestServer(app) as server, async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            page = await browser.new_page()
            await page.clock.install(time=now - timedelta(hours=4))
            await page.add_init_script("""(() => {
              window.streams = [];
              window.EventSource = class extends EventSource {
                constructor(...args) { super(...args); streams.push(this); }
              };
              window.setDashboardHidden = hidden => {
                Object.defineProperty(document, 'hidden', {configurable: true, value: hidden});
                document.dispatchEvent(new Event('visibilitychange'));
              };
            })()""")
            page.on(
                "requestfailed",
                lambda request: (
                    failed_reads.append(request.failure)
                    if urlparse(request.url).path == "/api/research/dashboard"
                    else None
                ),
            )
            try:
                url = server.make_url(
                    f"/?board_view=fresh&board_venue={venue}&board_sport=NCAAB&board_family=total"
                )
                expected_scope = dict(sport="NCAAB", family="total")
                await page.goto(str(url))
                await page.wait_for_function(
                    "() => streams[0]?.readyState === EventSource.CLOSED"
                )
                await expect(
                    page.get_by_role("button", name="Refresh Dashboard")
                ).to_be_enabled()
                await expect(page.locator("#dashboard-rows > tr")).to_have_count(0)
                assert len(stream_scopes) == len(board_scopes) == 1
                # Let the retry reach the server near the scheduled poll without
                # advancing the in-flight read past its own request timeout.
                await page.clock.fast_forward(25000)
                opening.set()
                await asyncio.wait_for(held.wait(), 5)
                await page.clock.fast_forward(7000)
                assert len(board_scopes) == 2
                release.set()
                quote = page.get_by_role("button", name=re.compile(r"View details$"))
                await expect(quote).to_be_visible()
                await expect(
                    page.get_by_role("button", name="Refresh Dashboard")
                ).to_be_enabled()
                assert len(board_scopes) == 3 and not failed_reads
                assert stream_scopes == [expected_scope] * 2
                assert all(
                    scope["sport"] == "NCAAB" and scope.get("venue", "") == venue
                    for scope in board_scopes
                )

                await page.evaluate("setDashboardHidden(true)")
                assert await page.evaluate(
                    "streams[1].readyState === EventSource.CLOSED"
                )
                await page.clock.fast_forward(30000)
                assert len(stream_scopes) == 2
                await page.evaluate("setDashboardHidden(false)")
                await page.wait_for_function(
                    "() => streams[2]?.readyState === EventSource.OPEN"
                )
                # The reconnect delivers the same accepted frame after the old
                # receipt deadline. A quote remains until committed state changes.
                await expect(
                    page.get_by_role("button", name="Refresh Dashboard")
                ).to_be_enabled()
                await expect(quote).to_be_visible()
                await page.locator(".dashboard-more-filters > summary").click()
                await page.get_by_role("combobox", name="Sport").select_option("NBA")
                await page.wait_for_function(
                    "() => streams[3]?.readyState === EventSource.OPEN"
                )
                assert await page.evaluate(
                    "streams[2].readyState === EventSource.CLOSED"
                )
                assert stream_scopes[-1] == dict(expected_scope, sport="NBA")
                other_venue = "" if venue else "novig"
                await page.get_by_role("combobox", name="Venue").select_option(
                    other_venue
                )
                await page.wait_for_function(
                    "() => streams[4]?.readyState === EventSource.OPEN"
                )
                assert await page.evaluate(
                    "streams[3].readyState === EventSource.CLOSED"
                )
                expected_scope = dict(sport="NBA", family="total")
                assert stream_scopes[-1] == expected_scope
            finally:
                release.set()
                finish.set()
                await browser.close()

    asyncio.run(journey())


@pytest.mark.parametrize(
    "width,activation", [(1360, "pointer"), (390, "touch"), (1360, "keyboard")]
)
def test_live_dashboard_reranks_while_preserving_the_open_quote_and_exact_activation(
    width, activation
):
    import asyncio
    from fractions import Fraction
    from hashlib import sha256

    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from playwright.async_api import async_playwright, expect

    async def journey():
        now = datetime.now(timezone.utc)
        expiry = (now + timedelta(minutes=2)).isoformat()
        announce, close = asyncio.Event(), asyncio.Event()

        def quote(bet, venue, ev, price, revision):
            ev_ratio = str(Fraction(ev.removesuffix("%")) / 100)
            posted_odds = {".25": "+300", ".30": "+233", ".50": "+100", ".55": "-122"}[
                price
            ]
            return dict(
                offer(),
                id=sha256(f"{bet}-{venue}".encode()).hexdigest(),
                bet_id=bet,
                selection_label=bet.title(),
                line="-1.5",
                venue=venue,
                native_source={"provider": venue},
                pull_id=f"native:{bet}-{venue}-{revision}",
                revision=f"{bet}-{venue}-{revision}",
                book_status="fresh",
                eligible_until=expiry,
                posted={"native_price_probability": price},
                display={"posted_odds": posted_odds, "fair_odds": "+100", "net_ev": ev},
                calculation={
                    "status": "negative" if ev.startswith("-") else "positive",
                    "net_ev_ratio": ev_ratio,
                },
                liquidity={
                    "status": "full_size",
                    "modeled_stake_usd": "100",
                    "modeled_net_ev": ev_ratio,
                    "valid_until": expiry,
                },
            )

        initial_alpha = quote("alpha", "novig", "+12.00%", ".25", "first")
        initial_alpha["other_quotes"] = [
            quote("alpha", "kalshi", "+6.00%", ".30", "first")
        ]
        updated_alpha = quote("alpha", "novig", "+5.00%", ".50", "second")
        updated_alpha["other_quotes"] = [
            quote("alpha", "kalshi", "+4.00%", ".55", "second")
        ]
        original = [initial_alpha, quote("beta", "novig", "+7.00%", ".25", "first")]
        ranked = [quote("beta", "novig", "+20.00%", ".25", "second"), updated_alpha]
        newcomer = quote("gamma", "kalshi", "+40.00%", ".30", "arrival")
        off_page = quote("alpha", "novig", "-5.00%", ".55", "off-page")
        latest, deactivate = asyncio.Event(), asyncio.Event()
        export_queries = []
        full_reads, focused_reads = [], []

        def values(request):
            pins = request.query.get("pins", "").split(",")
            if deactivate.is_set():
                page_rows = [ranked[0], off_page]
            elif latest.is_set():
                page_rows = [newcomer, ranked[0]]
            else:
                page_rows = ranked if announce.is_set() else original
            track = [off_page] if latest.is_set() and off_page["id"] in pins else []
            positives = [
                row
                for row in (*page_rows, *page_rows[0].get("other_quotes", []))
                if row["calculation"]["status"] == "positive"
            ]
            return dict(
                rows=page_rows,
                total=3 if latest.is_set() else 2,
                offset=0,
                read_at=datetime.now(timezone.utc).isoformat(),
                tracked_offers=track,
                positive_offers=positives,
                focused_updates=True,
                source_authority="official_venue_apis",
            )

        async def board(request):
            full_reads.append(dict(request.query))
            return web.json_response(values(request))

        async def focused(request):
            focused_reads.append(dict(request.query))
            packet = values(request)
            pins = request.query["pins"].split(",")
            # Like the committed read, all pin states apply independently of the
            # current page and the positive set follows the active filter.
            known = [*packet["tracked_offers"], *packet["rows"]]
            by_id = {
                row["id"]: row
                for row in [updated_alpha["other_quotes"][0], *known]
                if row["id"] in pins
            }
            return web.json_response(
                dict(
                    read_at=packet["read_at"],
                    positive_offers=packet["positive_offers"],
                    tracked_offers=list(by_id.values()),
                    provider_requests=0,
                )
            )

        async def stream(request):
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            await announce.wait()
            if not close.is_set():
                await response.write(b'data: {"revision":"second"}\n\n')
            await latest.wait()
            if not close.is_set():
                await response.write(b'data: {"revision":"off-page"}\n\n')
            await deactivate.wait()
            if not close.is_set():
                await response.write(b'data: {"revision":"deactivate"}\n\n')
            await close.wait()
            return response

        async def page_response(_request):
            return web.FileResponse(ASSETS / "dashboard.html")

        async def exact_export(request):
            export_queries.append(dict(request.query))
            return web.json_response({"observed": request.query["revision"]})

        app = web.Application()
        app.router.add_get("/", page_response)
        app.router.add_get("/api/research/dashboard", board)
        app.router.add_get("/api/research/dashboard-live", focused)
        app.router.add_get("/api/research/dashboard-updates", stream)
        app.router.add_get("/api/research/market-export", exact_export)
        app.router.add_static("/view/current", ASSETS)
        async with TestServer(app) as server, async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            page = await browser.new_page(
                viewport={"width": width, "height": 850}, has_touch=width < 760
            )
            await page.clock.install(time=now)
            await page.clock.pause_at(now + timedelta(seconds=1))
            await page.add_init_script("""window.EventSource = class extends EventSource {
              constructor(...args) {
                super(...args);
                this.addEventListener('message', event => {
                  document.documentElement.dataset.receivedRevision = JSON.parse(event.data).revision;
                });
              }
            };""")
            try:
                await page.goto(str(server.make_url("/")))
                rows = page.locator("#dashboard-rows > tr")
                alpha = page.locator('tr[data-bet="alpha"]')
                beta = page.locator('tr[data-bet="beta"]')
                alpha_ev = alpha.locator(
                    'td[data-label="Recorded EV"], td[data-label="EV"]'
                )
                beta_ev = beta.locator(
                    'td[data-label="Recorded EV"], td[data-label="EV"]'
                )
                heading = page.get_by_role(
                    "columnheader", name="Recorded EV", exact=True
                )
                await expect(alpha_ev).to_have_text("+12.00%")
                await expect(rows.first).to_have_attribute("data-bet", "alpha")
                await expect(heading).to_have_attribute("aria-sort", "descending")
                await alpha.scroll_into_view_if_needed()
                await alpha.get_by_text("1 other quote", exact=True).click()
                alternate = alpha.get_by_role(
                    "button", name=re.compile(r"Kalshi · View details$")
                )
                await alternate.focus()

                announce.set()
                await expect(page.locator("html")).to_have_attribute(
                    "data-received-revision", "second"
                )
                await page.clock.run_for(500)
                await expect(alpha_ev).to_have_text("+5.00%")
                await expect(beta_ev).to_have_text("+20.00%")
                await expect(
                    alpha.locator('td[data-label="Posted odds"]')
                ).to_have_text("2.00x (+100)")
                await expect(rows.first).to_have_attribute("data-bet", "beta")
                await expect(heading).to_have_attribute("aria-sort", "descending")
                await expect(alternate).to_be_visible()
                await expect(alternate).to_be_focused()

                await page.clock.run_for(5_000)
                await expect(rows.first).to_have_attribute("data-bet", "beta")
                await page.evaluate("document.activeElement.blur()")
                await page.clock.run_for(100)
                await expect(rows.first).to_have_attribute("data-bet", "beta")
                await page.clock.run_for(5_000)
                await expect(rows.first).to_have_attribute("data-bet", "beta")
                await expect(rows.last).to_have_attribute("data-bet", "alpha")
                await expect(heading).to_have_attribute("aria-sort", "descending")
                await expect(alternate).to_be_visible()

                target = alpha.get_by_role(
                    "button", name=re.compile(r"Novig · View details$")
                )
                if activation == "pointer":
                    target = alpha_ev
                # Finish on the same physical target after the visible odds
                # and exact revision have changed due to a committed notice.
                await target.scroll_into_view_if_needed()
                bounds = await target.bounding_box()
                x, y = (
                    bounds["x"] + bounds["width"] / 2,
                    bounds["y"] + bounds["height"] / 2,
                )
                if activation == "touch":
                    cdp = await page.context.new_cdp_session(page)
                    await cdp.send(
                        "Input.dispatchTouchEvent",
                        {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]},
                    )
                elif activation == "keyboard":
                    await target.focus()
                    await page.keyboard.down("Space")
                else:
                    await page.mouse.move(x, y)
                    await page.mouse.down()
                latest.set()
                await expect(page.locator("html")).to_have_attribute(
                    "data-received-revision", "off-page"
                )
                await page.clock.run_for(500)
                await expect(alpha_ev).to_have_text("-5.00%")
                await expect(rows.nth(1)).to_have_attribute("data-bet", "alpha")
                arrival = page.get_by_role("region", name="New +EV").get_by_role(
                    "button", name=re.compile("Gamma")
                )
                await expect(arrival).to_contain_text("+40.00%")
                if activation == "touch":
                    await cdp.send(
                        "Input.dispatchTouchEvent",
                        {"type": "touchEnd", "touchPoints": []},
                    )
                elif activation == "keyboard":
                    await page.keyboard.up("Space")
                else:
                    await page.mouse.up()
                dialog = page.get_by_role("dialog")
                await expect(dialog).to_be_visible()
                await expect(
                    dialog.get_by_role("heading", name=re.compile("Novig"))
                ).to_be_visible()
                assert export_queries[-1]["revision"] == updated_alpha["revision"]
                await dialog.get_by_role("button", name="Close").click()
                await arrival.click()
                await expect(
                    dialog.get_by_role("heading", name=re.compile("Gamma.*Kalshi"))
                ).to_be_visible()
                await dialog.get_by_role("button", name="Close").click()
                deactivate.set()
                await expect(page.locator("html")).to_have_attribute(
                    "data-received-revision", "deactivate"
                )
                await page.clock.run_for(500)
                await expect(arrival).to_have_count(0)
                assert len(full_reads) == 1
                assert len(focused_reads) == 3
                assert set(focused_reads[0]["pins"].split(",")) == {
                    row["id"] for row in [*original, *initial_alpha["other_quotes"]]
                }
            finally:
                close.set()
                announce.set()
                latest.set()
                deactivate.set()
                await browser.close()

    asyncio.run(journey())


@pytest.mark.parametrize("width", [1360, 390])
def test_dashboard_keeps_board_and_reads_the_exact_offer(width):
    from playwright.sync_api import expect, sync_playwright

    full = offer()
    full["raw"].update(posted_decimal="11/5", after_fee_decimal="272/125")
    full["fee_mode"] = {"enabled": False}
    key = dict(
        market_id="canonical:fixture|spread|full_game",
        pull_id="covering-pull",
        offer_id="exact-offer",
        revision="offer-revision",
    )
    detail = dict(
        id=key["offer_id"],
        revision=key["revision"],
        calculation_payload=full,
        calculation={"status": "positive", "net_ev_percent": "44/5"},
    )
    row = dict(
        full,
        **{k: v for k, v in key.items() if k != "offer_id"},
        eligible_until=(datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
        calculation=detail["calculation"],
        line="-1.5",
    )
    row["id"] = key["offer_id"]
    row["liquidity"] = dict(
        status="full_size",
        eligible=True,
        intended_stake_usd="100",
        modeled_stake_usd="100",
        modeled_net_ev="0.105",
        available_purchase_usd="132",
        modeled_average_price="0.4",
        modeled_fee_usd="1.85",
        book_received_at=row["times"]["received_at"],
        valid_until=row["eligible_until"],
    )
    public_book = dict(
        market_id="exact-native-market",
        outcome_id="exact-native-outcome",
        levels=[dict(price="0.4", quantity="330")],
    )
    listing = {"rows": [row], "total": 1, "offset": 0}
    cbb = "South Carolina Gamecocks at Arizona State Sun Devils"
    cbb_rows = []
    for family, label, line in [
        ("moneyline", "Arizona State Sun Devils", None),
        ("spread", "Arizona State Sun Devils", "-3.5"),
        ("total", "Over", "152.5"),
    ]:
        exact = dict(
            row,
            game=cbb,
            league="NCAAB",
            family=family,
            line_role="alternate" if family == "spread" else "main",
            selection_label=label,
            line=line,
            market_id=f"canonical:cbb|{family}|full_game",
            pull_id="cbb-pull",
            venue="novig",
            id=f"novig-{family}",
            revision=f"novig-{family}-revision",
        )
        other = dict(
            exact,
            venue="kalshi",
            id=f"kalshi-{family}",
            revision=f"kalshi-{family}-revision",
        )
        cbb_rows.append(dict(exact, bet_id=f"exact-{family}", other_quotes=[other]))
    alternative = cbb_rows[1]["other_quotes"][0]
    mode = {"state": "ready"}
    requests = []
    errors = []

    def serve(route):
        url = urlparse(route.request.url)
        if (
            url.hostname == "predict.fixture"
            and url.path == "/api/research/dashboard-liquidity"
            and route.request.method == "POST"
        ):
            requests.append(url.path)
            assert route.request.post_data_json == dict(key, amount="25")
            route.fulfill(
                json={
                    "provider_requests": 0,
                    "result": {
                        "liquidity": dict(
                            row["liquidity"],
                            intended_stake_usd="25",
                            modeled_stake_usd="25",
                            modeled_net_ev="0.12",
                            modeled_fee_usd="0.46",
                        ),
                        "liquidity_evidence": public_book,
                    },
                }
            )
            return
        if url.hostname != "predict.fixture" or route.request.method != "GET":
            errors.append("Unexpected external or mutating request")
            route.abort()
            return
        requests.append(url.path)
        if url.path in ("/", "/admin"):
            route.fulfill(path=ASSETS / "dashboard.html", content_type="text/html")
        elif url.path == "/api/research/dashboard":
            if mode["state"] == "failed":
                route.fulfill(status=503, json={})
                return
            if mode["state"] == "ready":
                route.fulfill(json=listing)
                return
            if mode["state"] in ("grouped", "partial"):
                route.fulfill(
                    json={
                        "rows": cbb_rows,
                        "total": 3,
                        "offset": 0,
                        "availability": {
                            "price_available": True,
                            "pull_incomplete": mode["state"] == "partial",
                        },
                    }
                )
                return
            states = {
                "empty": {"price_available": True},
                "missing": {"price_available": True, "inputs_unavailable": True},
                "withdrawn": {"price_available": False},
            }
            route.fulfill(
                json={
                    "rows": [],
                    "total": 0,
                    "offset": 0,
                    "availability": states[mode["state"]],
                }
            )
        elif url.path == "/api/research/dashboard-coverage":
            assert parse_qs(url.query) == {}
            route.fulfill(
                json={
                    "provider_requests": 0,
                    "coverage": [
                        dict(
                            venue="prophetx",
                            league="NBA",
                            family="spread",
                            main=True,
                            opportunities=4,
                            assessable=2,
                            full_size=1,
                            ev_assessable=2,
                            intended_stake_usd="400",
                            observed_supported_stake_usd="120",
                            reasons={"book_unobserved": 2},
                        )
                    ],
                }
            )
        elif url.path in ("/api/research/market", "/api/research/market-export"):
            expected = (
                key
                if mode["state"] == "ready"
                else {
                    field: alternative[field]
                    for field in ("market_id", "pull_id", "revision")
                }
                | {"offer_id": alternative["id"]}
            )
            params = (
                dict(expected, liquidity="1")
                if url.path == "/api/research/market"
                else expected
            )
            assert parse_qs(url.query) == {k: [v] for k, v in params.items()}
            route.fulfill(
                json={
                    "selected_offer": dict(
                        detail, id=expected["offer_id"], revision=expected["revision"]
                    ),
                    "liquidity": row["liquidity"],
                    "liquidity_evidence": public_book,
                },
                headers={
                    "Content-Disposition": 'attachment; filename="predict-market-evidence.json"'
                }
                if url.path.endswith("-export")
                else {},
            )
        elif url.path.startswith("/api/"):
            # The shared status check is read-only and independent of the board.
            route.fulfill(status=503, json={})
        elif (asset := ASSETS / Path(url.path).name).suffix in {
            ".css",
            ".js",
            ".woff2",
            ".ttf",
        } and asset.is_file():
            route.fulfill(path=asset)
        else:
            route.fulfill(status=404)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": 850})
        page.route("**/*", serve)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto("http://predict.fixture/")
        table = page.get_by_role("table", name="Upcoming markets")
        expect(table).to_be_visible()
        expect(
            table.get_by_role("columnheader", name="Recorded EV", exact=True)
        ).to_have_attribute("aria-sort", "descending")
        expect(table.locator(".dashboard-fair-value")).to_have_text("+100")
        expect(table.locator(".dashboard-posted-price")).to_have_text("+120")
        expect(
            table.locator('td[data-label="Recorded EV"], td[data-label="EV"]')
        ).to_have_text(re.compile(r"^\+\d+(?:\.\d+)?%$"))
        expect(
            table.locator(
                'td[data-label="Observed size"], td[data-label="Executable size"]'
            )
        ).to_have_text("$100.00 supported")
        expect(table.get_by_text("+10.50% at $100.00", exact=False)).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        trigger = table.get_by_role(
            "button",
            name="Orlando Magic -1.5 · Milwaukee Bucks at Orlando Magic · ProphetX · View details",
        )
        trigger.focus()
        trigger.press("Enter")
        inspector = page.get_by_role("dialog")
        expect(
            inspector.locator("#dashboard-odds-comparison").get_by_text(
                "FanDuel", exact=False
            )
        ).to_be_visible()
        expect(
            inspector.get_by_role("heading", name="Liquidity at $100.00")
        ).to_be_visible()
        expect(
            inspector.get_by_text("Full size · +10.50% at $100.00", exact=False)
        ).to_be_visible()
        expect(inspector.get_by_text("Public book evidence", exact=True)).to_have_count(
            0
        )
        expect(inspector.get_by_text("exact-native-market", exact=True)).to_have_count(
            0
        )
        inspector.get_by_role("button", name="$25", exact=True).click()
        expect(
            inspector.get_by_role("heading", name="Liquidity at $25.00")
        ).to_be_visible()
        expect(
            inspector.get_by_text("Full size · +12.00% at $25.00", exact=False)
        ).to_be_visible()
        expect(inspector.get_by_text("Calculation evidence", exact=True)).to_have_count(
            0
        )
        inspector.locator(INSPECTOR_DETAILS).click()
        expect(
            inspector.get_by_role("link", name="View market history")
        ).to_have_attribute(
            "href", re.compile(r"pull=covering-pull.*revision=offer-revision")
        )
        expect(
            inspector.get_by_role("link", name="Export this calculation")
        ).to_have_count(0)
        assert urlparse(page.url).path == "/"
        inspector.get_by_role("button", name="Close", exact=True).click()
        expect(trigger).to_be_focused()
        expect(table).to_be_visible()
        coverage = page.locator("#dashboard-liquidity-coverage")
        expect(coverage).to_be_hidden()
        page.goto(market_coverage_url(page.url))
        coverage.get_by_text("Liquidity coverage", exact=True).click()
        expect(coverage.get_by_role("cell", name="30.0%", exact=True)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        coverage.get_by_text("Liquidity coverage", exact=True).click()
        page.go_back()

        expect(page.get_by_label("Rows per page")).to_have_value("50")
        page.locator(".dashboard-more-filters > summary").click()
        page.get_by_label("Sport", exact=True).select_option("NBA")
        page.get_by_label("Bet type", exact=True).select_option("spread")
        page.get_by_label("Venue", exact=True).select_option("prophetx")
        with page.expect_response(
            lambda response: (
                urlparse(response.url).path == "/api/research/dashboard"
                and parse_qs(urlparse(response.url).query).get("limit") == ["100"]
            )
        ) as result:
            page.get_by_label("Rows per page").select_option("100")
        assert parse_qs(urlparse(result.value.url).query) == {
            "sport": ["NBA"],
            "family": ["spread"],
            "venue": ["prophetx"],
            "view": ["upcoming"],
            "live": ["1"],
            "limit": ["100"],
            "offset": ["0"],
        }
        assert parse_qs(urlparse(page.url).query) == {
            "board_sport": ["NBA"],
            "board_family": ["spread"],
            "board_venue": ["prophetx"],
            "board_rows": ["100"],
        }
        page.reload()
        expect(page.get_by_label("Sport", exact=True)).to_have_value("NBA")
        expect(page.get_by_label("Bet type", exact=True)).to_have_value("spread")
        expect(page.get_by_label("Venue", exact=True)).to_have_value("prophetx")
        expect(table).to_be_visible()
        page.get_by_role("button", name="Clear filters").click()
        expect(page.get_by_label("Sport", exact=True)).to_have_value("")
        expect(page.get_by_label("Rows per page")).to_have_value("100")
        expect(table).to_be_visible()

        status = page.locator("#dashboard-status")
        mode["state"] = "grouped"
        page.locator(".dashboard-more-filters > summary").click()
        page.get_by_label("Sport", exact=True).select_option("NCAAB")
        game_rows = page.locator("#dashboard-rows > tr")
        expect(game_rows).to_have_count(3)
        expect(status).to_be_empty()
        expect(page.locator("#dashboard-page")).to_have_text("1–3 of 3 bets")
        expect(game_rows.nth(1)).to_contain_text(cbb)
        expect(game_rows.nth(1)).to_contain_text("Novig")
        expect(game_rows.nth(1)).to_contain_text("Alternate")
        other_quotes = game_rows.nth(1).get_by_text("1 other quote", exact=True)
        other_quotes.click()
        other_trigger = game_rows.nth(1).get_by_role(
            "button", name=re.compile("Kalshi · View details$")
        )
        expect(other_trigger).to_be_visible()
        other_trigger.click()
        expect(
            inspector.get_by_role(
                "heading", name="Arizona State Sun Devils -3.5 · Kalshi"
            )
        ).to_be_visible()
        expect(
            inspector.locator("#dashboard-odds-comparison").get_by_text(
                "FanDuel", exact=False
            )
        ).to_be_visible()
        inspector.get_by_role("button", name="Close", exact=True).click()
        expect(other_trigger).to_be_focused()
        expect(game_rows).to_have_count(3)
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        mode["state"] = "partial"
        page.get_by_role("button", name="Refresh Dashboard").click()
        expect(status).to_have_text("Some odds pulls are incomplete.")
        expect(other_trigger).to_be_visible()
        expect(page.locator("#dashboard-support")).to_be_hidden()
        page.get_by_role("button", name="Clear filters").click()
        expect(table).to_be_visible()

        for state, text in [
            ("withdrawn", "No current quotes are available"),
            ("missing", "Some calculations are unavailable."),
            ("empty", "No ranked live offers"),
            ("failed", "Live offers could not be read."),
        ]:
            mode["state"] = state
            page.get_by_role("button", name="Refresh Dashboard").click()
            expect(status).to_contain_text(text)
            expect(
                game_rows.locator('.dashboard-quoted-ev[data-sign="positive"]')
            ).to_have_count(0)
        assert requests.count("/api/research/market") == 2
        assert requests.count("/api/research/dashboard-liquidity") == 1
        assert not errors


@pytest.mark.parametrize("width", [1360, 390])
def test_native_alternate_retains_price_and_depth_without_reference(width):
    from playwright.sync_api import expect, sync_playwright

    from app.comparison.experiment_depth_execution import evaluate_at_stake
    from tests.test_liquidity_execution import admitted

    now = datetime.now(timezone.utc)
    listing_expiry = (now + timedelta(minutes=5)).isoformat()
    key = {
        "market_id": "canonical:fixture|spread|full_game",
        "pull_id": "native:fixture-revision",
        "offer_id": "novig-alternate",
        "revision": "fixture-revision",
    }
    book = admitted(
        (".25", 2000, 2000), (".4", 12500, 12500), coefficient=".03", line="-3.5"
    )
    book.update(
        event_id="official-event",
        market_id="official-market",
        outcome_id="official-home",
        native_side="buy",
        received_at=(now - timedelta(seconds=3)).isoformat(),
        source_at=(now - timedelta(seconds=4)).isoformat(),
        valid_until=listing_expiry,
    )
    book["contract"]["starts_at"] = (now + timedelta(hours=1)).isoformat()

    def valuation(stake, observed=book):
        return dict(
            evaluate_at_stake(
                observed, at=now, stake=stake, probability=None, minimum="0"
            ),
            valid_until=listing_expiry,
            fee_mode={"enabled": True},
        )

    row = dict(
        **{k: v for k, v in key.items() if k != "offer_id"},
        id=key["offer_id"],
        native_source={"provider": "novig"},
        book_status="fresh",
        venue="novig",
        league="NCAAB",
        game="Away University at Home University",
        kickoff=(now + timedelta(hours=1)).isoformat(),
        line="-3.5",
        line_role="alternate",
        period="full_game",
        family="spread",
        selection_label="Home University",
        eligible_until=listing_expiry,
        posted={"value": "0.0025", "native_price_probability": "0.25"},
        display={"posted_odds": "+300", "fair_odds": None, "net_ev": None},
        calculation={"status": "unavailable", "net_ev_percent": None},
        times={"source_at": now.isoformat()},
        liquidity=valuation("100"),
    )
    payload = {
        "native_offer": {
            "row": row,
            "book": book,
            "game_link": {
                "canonical_game_id": "canonical:fixture",
                "sgo_event_id": "sgo-event",
                "method": "both_roles_exact_schedule",
            },
            "reference": None,
            "reference_reason": "exact_sportsbook_line_unavailable",
            "sgo_comparison": [],
        },
        "liquidity": row["liquidity"],
        "liquidity_evidence": book,
    }
    interrupted = dict(
        row,
        id="interrupted-offer",
        line="-4.5",
        eligible_until=now.isoformat(),
        book_status="needs_recheck",
        liquidity=dict(status="unknown", reason="native_book_gap"),
    )
    unobserved = dict(
        interrupted,
        id="unobserved-offer",
        line="-5.5",
        posted={"native_price_probability": None},
        display={"posted_odds": None, "fair_odds": None, "net_ev": None},
        book_status="unobserved",
        liquidity=dict(status="unknown", reason="book_unobserved"),
    )
    refreshed = dict(
        book,
        levels=[dict(price=".30", quantity="2000", orders=["2000"]), book["levels"][1]],
    )
    preview_offer = dict(
        row,
        revision="newer-revision",
        posted={"value": "0.003", "native_price_probability": "0.3"},
        display={"posted_odds": "+233", "fair_odds": None, "net_ev": None},
    )
    previews = []
    errors = []

    def serve(route):
        url = urlparse(route.request.url)
        if url.path in ("/", "/admin"):
            route.fulfill(path=ASSETS / "dashboard.html", content_type="text/html")
        elif url.path == "/api/research/dashboard":
            assert parse_qs(url.query)["view"] == ["all"]
            route.fulfill(
                json={
                    "rows": [row, interrupted, unobserved],
                    "total": 3,
                    "offset": 0,
                    "source_authority": "official_venue_apis",
                }
            )
        elif url.path == "/api/research/dashboard-coverage":
            assert not url.query
            route.fulfill(
                json={
                    "coverage": [
                        dict(
                            venue="novig",
                            league="NCAAB",
                            family="spread",
                            line_role="alternate",
                            opportunities=2,
                            priority_offers=1,
                            exact_matches=2,
                            priority_exact_matches=1,
                            fresh_books=1,
                            priority_fresh_books=1,
                            usable_references=0,
                            priority_usable_references=0,
                            full_size=0,
                            priority_full_size=0,
                            ev_assessable=0,
                            priority_ev_assessable=0,
                            reasons={"native_book_gap": 1, "reference_unavailable": 1},
                            priority_reasons={"reference_unavailable": 1},
                        )
                    ]
                }
            )
        elif url.path == "/api/research/market":
            assert parse_qs(url.query) == {
                k: [v] for k, v in dict(key, liquidity="1").items()
            }
            route.fulfill(json=payload)
        elif url.path == "/api/research/dashboard-liquidity":
            assert route.request.method == "POST"
            amount = route.request.post_data_json["amount"]
            assert amount in ("25", "100", "500")
            assert route.request.post_data_json == dict(key, amount=amount)
            previews.append(route.request.post_data_json)
            route.fulfill(
                json={
                    "result": {
                        "liquidity": valuation(amount, refreshed),
                        "liquidity_evidence": refreshed,
                        "preview_offer": preview_offer,
                    },
                    "provider_requests": 0,
                }
            )
        elif url.path == "/api/research/market-export":
            assert parse_qs(url.query) == {k: [v] for k, v in key.items()}
            route.fulfill(
                json=payload,
                headers={
                    "Content-Disposition": 'attachment; filename="predict-market-evidence.json"'
                },
            )
        elif (asset := ASSETS / Path(url.path).name).is_file():
            route.fulfill(path=asset)
        else:
            route.fulfill(status=404)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": 850})
        page.route("**/*", serve)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto("http://predict.fixture/?board_view=all")
        table = page.get_by_role("table", name="Latest saved snapshot")
        expect(table.get_by_text("4.00x (+300)", exact=True)).to_have_count(2)
        expect(table.get_by_text("EV unavailable", exact=True)).to_have_count(3)
        expect(table.get_by_text("$5.00 at posted price", exact=True)).to_have_count(0)
        expect(
            table.get_by_text("$55.00 across displayed levels", exact=True)
        ).to_have_count(0)
        expect(page.locator("#dashboard-rows > tr")).to_have_count(3)
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        fresh_row = table.get_by_role("row").filter(has_text="Home University -3.5")
        interrupted_row = table.get_by_role("row").filter(
            has_text="Home University -4.5"
        )
        unobserved_row = table.get_by_role("row").filter(
            has_text="Home University -5.5"
        )
        expect(
            fresh_row.locator('td[data-label="Book status"] [data-book-state="fresh"]')
        ).to_have_text("Current book")
        expect(
            interrupted_row.get_by_text("Size unavailable", exact=True)
        ).to_be_visible()
        expect(interrupted_row.get_by_text("supported", exact=False)).to_have_count(0)
        expect(unobserved_row.locator('td[data-label="Book status"]')).to_have_text(
            "Availability unknown"
        )
        table.get_by_role(
            "button", name=re.compile(r"Home University -3\.5.*View details")
        ).click()
        dialog = page.get_by_role("dialog")
        expect(dialog.get_by_text("Advanced details", exact=True)).to_be_visible()
        expect(dialog.get_by_role("link", name="View market history")).to_be_hidden()
        open_advanced_sizing(dialog)
        dialog.get_by_text("Fill details", exact=True).click()
        expect(dialog.get_by_text("canonical:fixture", exact=True)).to_have_count(0)
        expect(dialog.locator("pre")).to_have_count(0)
        expect(
            dialog.get_by_role("heading", name="Liquidity at $100.00")
        ).to_have_count(1)
        expect(dialog.get_by_text("$5.00 at posted price", exact=True)).to_be_visible()
        expect(
            dialog.get_by_text("$55.00 across displayed levels", exact=True)
        ).to_be_visible()
        for amount, modeled_cash, average_price in [
            (25, "$25.00", "2.70x (+170)"),
            (100, "$57.03", "2.59x (+159)"),
            (500, "$57.03", "2.59x (+159)"),
        ]:
            dialog.get_by_role("button", name=f"${amount}", exact=True).click()
            details = dialog.locator(".liquidity-details")
            expect(
                details.get_by_role("heading", name=f"Liquidity at ${amount}.00")
            ).to_be_visible()
            expect(
                details.get_by_text(modeled_cash + " · $", exact=False)
            ).to_be_visible()
            expect(details.get_by_text(average_price, exact=True)).to_be_visible()
            expect(
                details.get_by_text(
                    "Full size" if amount == 25 else "Partial size", exact=False
                )
            ).to_be_visible()
        expect(dialog.get_by_text("Modeled fee", exact=True)).to_be_visible()
        expect(dialog.get_by_text("Modeled EV", exact=False)).to_have_count(0)
        dialog.get_by_text("Originally opened quote", exact=True).click()
        expect(
            dialog.locator("#dashboard-inspector-evidence").get_by_text(
                "4.00x (+300)", exact=True
            )
        ).to_be_visible()
        expect(dialog.locator("#dashboard-odds-comparison dd").first).to_have_text(
            re.compile(r"3.33x.*\+233")
        )
        expect(
            dialog.get_by_role("link", name="View market history")
        ).to_have_attribute("href", re.compile(r"offer=.*revision="))
        expect(dialog.get_by_role("link", name="Export saved evidence")).to_have_count(
            0
        )
        dialog.get_by_role("button", name="Close", exact=True).click()
        coverage = page.locator("#dashboard-liquidity-coverage")
        page.goto(market_coverage_url(page.url))
        coverage.get_by_text("Liquidity coverage", exact=True).click()
        expect(coverage.get_by_text("24-hour slate and next 2 hours")).to_be_visible()
        expect(
            coverage.get_by_role("cell", name=re.compile("native book gap 1"))
        ).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        assert [request["amount"] for request in previews] == ["25", "100", "500"]
        assert not errors


@pytest.mark.parametrize("native", [False, True])
def test_open_dashboard_amount_retains_through_cache_window_then_rechecks_same_selection(
    native,
):
    from playwright.sync_api import expect, sync_playwright

    now = datetime(2026, 11, 27, 20, 0, tzinfo=timezone.utc)
    original_expiry = (now + timedelta(seconds=20)).isoformat()
    quote = offer()
    quote["raw"].update(posted_decimal="11/5", after_fee_decimal="272/125")
    quote["fee_mode"] = {"enabled": False}
    key = dict(
        market_id="canonical:fixture|spread|full_game",
        pull_id="fixture-pull",
        offer_id="opened-offer",
        revision="opened-revision",
    )
    fresh = dict(
        status="full_size",
        size_status="full_size",
        intended_stake_usd="100",
        modeled_stake_usd="100",
        modeled_net_ev=".105",
        modeled_average_price=".4",
        available_purchase_usd="132",
        fee_mode={"enabled": True},
        modeled_fee_usd="1.85",
        modeled_entry_fee_usd="1.85",
        modeled_win_profit_usd="148.15",
        valid_until=(now + timedelta(hours=1)).isoformat(),
        book_received_at=now.isoformat(),
    )
    book = dict(
        event_id="saved-event",
        market_id="saved-market",
        outcome_id="saved-outcome",
        levels=[dict(price=".4", quantity="330")],
        valid_until=original_expiry,
        received_at=now.isoformat(),
    )
    calculation = dict(status="positive", net_ev_percent="44/5")
    row = dict(
        quote,
        id=key["offer_id"],
        revision=key["revision"],
        market_id=key["market_id"],
        pull_id=key["pull_id"],
        eligible_until=(now + timedelta(minutes=5)).isoformat(),
        kickoff=(now + timedelta(hours=1)).isoformat(),
        line="-1.5",
        liquidity=fresh,
        calculation=calculation,
    )
    detail = dict(
        liquidity=fresh,
        liquidity_evidence=book,
        selected_offer=dict(
            id=row["id"],
            revision=row["revision"],
            calculation_payload=quote,
            calculation=calculation,
        ),
    )
    if native:
        row["native_source"] = dict(provider=row["venue"])
        detail["native_offer"] = dict(
            row=row,
            book=book,
            game_link=dict(canonical_game_id="canonical:fixture"),
            reference=quote["reference"],
            sgo_comparison=[],
        )
    previews = []

    def serve(route):
        path = urlparse(route.request.url).path
        if path == "/":
            route.fulfill(path=ASSETS / "dashboard.html", content_type="text/html")
        elif path == "/api/research/dashboard":
            route.fulfill(
                json=dict(rows=[row], total=1, offset=0, read_at=now.isoformat())
            )
        elif path == "/api/research/market":
            route.fulfill(json=dict(detail, read_at=now.isoformat()))
        elif path == "/api/research/dashboard-liquidity":
            if reply_to_initial_win_target(route, read_at=now.isoformat()):
                return
            request = route.request.post_data_json
            previews.append(request)
            if request["amount"] in ("500", "100"):
                reason = (
                    "native_book_gap"
                    if len(previews) == 1
                    else "native_observation_superseded"
                )
                result = dict(
                    liquidity=dict(
                        status="unknown",
                        size_status="unknown",
                        reason=reason,
                        intended_stake_usd=request["amount"],
                    ),
                    liquidity_evidence=None,
                )
            else:
                result = dict(
                    liquidity=dict(
                        fresh,
                        intended_stake_usd="25",
                        modeled_stake_usd="24.80",
                        modeled_net_ev=".12",
                        available_purchase_usd="61.50",
                        valid_until=(now + timedelta(seconds=85)).isoformat(),
                        reference_valid_until=(now + timedelta(seconds=40)).isoformat(),
                    ),
                    liquidity_evidence=dict(
                        book,
                        levels=[dict(price=".4", quantity="150")],
                        valid_until=(now + timedelta(seconds=85)).isoformat(),
                    ),
                )
                if native:
                    result["preview_offer"] = dict(
                        revision="checked-revision",
                        venue=row["venue"],
                        native_source=row["native_source"],
                        posted={"native_price_probability": ".4"},
                        display={"posted_odds": "+150"},
                        reference=dict(
                            quote["reference"], book="caesars", fair_odds="+105"
                        ),
                    )
            route.fulfill(
                json=dict(
                    result=result,
                    provider_requests=0,
                    orders_submitted=0,
                    read_at=(
                        now + timedelta(seconds=41 if len(previews) > 3 else 21)
                    ).isoformat(),
                )
            )
        elif (asset := ASSETS / Path(path).name).is_file():
            route.fulfill(path=asset)
        else:
            route.fulfill(status=404)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.clock.install(time=now - timedelta(hours=4))
        page.route("**/*", serve)
        page.goto("http://predict.fixture/?board_view=all")
        page.get_by_role("button", name=re.compile("View details")).click()
        dialog = page.get_by_role("dialog")
        if native:
            open_advanced_sizing(dialog)
        amount = dialog.locator(".amount-research:has(.amount-result)")
        output = amount.locator(".amount-result")
        status = amount.get_by_role("status")
        latest = amount.locator(".amount-last-evaluation")
        budget = amount.get_by_role("spinbutton", name="Cash budget")
        if native:
            dialog.get_by_text("Fill details", exact=True).click()
        budget.fill("500")
        expect(output.get_by_text("Full size", exact=False)).to_be_visible()
        expect(output.get_by_text("Supported cash budget", exact=True)).to_be_visible()
        expect(latest).to_be_hidden()
        expect(output.get_by_text("Book source time", exact=True)).to_have_count(0)
        expect(output.get_by_text("Public book evidence", exact=True)).to_have_count(0)

        page.clock.fast_forward(21_000)
        expect(output.get_by_text("Full size", exact=False)).to_be_visible()
        expect(output.get_by_text("Supported cash budget", exact=True)).to_be_visible()
        expect(budget).to_have_value("500")
        expect(latest).to_be_hidden()

        amount.get_by_role("button", name="Evaluate amount").click()
        expect(
            output.get_by_role("heading", name="Liquidity at $500.00")
        ).to_be_visible()
        expect(output.get_by_text("Supported cash budget", exact=True)).to_have_count(0)
        expect(latest).to_contain_text("Last evaluation · $500.00")
        expect(latest).to_contain_text("3:00:21 PM ET")
        expect(latest).to_contain_text(
            "Current size unavailable during a venue feed interruption."
        )
        expect(status).to_have_text(
            "Current size unavailable during a venue feed interruption."
        )
        output.get_by_text("Earlier size estimate", exact=True).click()
        expect(output.get_by_text("Modeled cash", exact=True)).to_be_visible()
        amount.get_by_role("button", name="$100", exact=True).click()
        expect(status).to_have_text(
            "The saved book changed. Current liquidity is unknown."
        )
        expect(latest).to_contain_text("Last evaluation · $100.00")
        expect(latest).to_contain_text("The saved book was replaced.")
        expect(budget).to_have_value("100")
        amount.get_by_role("button", name="$25", exact=True).click()
        expect(status).to_contain_text(
            "The current book models $24.80 of $25.00 requested."
        )
        expect(output.get_by_text("Full size · +12.00%", exact=False)).to_be_visible()
        expect(latest).to_contain_text(
            "Modeled $24.80 using a matching book at the time of this check."
        )
        expect(output.get_by_text("40.00¢ (+150)", exact=True)).to_be_visible()
        if native:
            summary = dialog.locator(".native-quote-summary")
            comparison = dialog.locator("#dashboard-odds-comparison")
            expect(comparison).to_contain_text("Caesars")
            expect(comparison.locator("dd").nth(2)).to_have_text("+105")
            expect(summary).not_to_contain_text("FanDuel")
            expect(summary).to_contain_text("$24.80 of $25.00 modeled")
        expect(output.get_by_text("Earlier size estimate", exact=False)).to_have_count(
            0
        )
        assert previews == [dict(key, amount=amount) for amount in ("500", "100", "25")]

        set_hidden = """hidden => {
            Object.defineProperty(document, 'hidden', {configurable: true, value: hidden});
            document.dispatchEvent(new Event('visibilitychange'));
        }"""
        page.evaluate(set_hidden, True)
        page.clock.fast_forward(20_000)
        page.evaluate(set_hidden, False)
        expect(output.get_by_text("Full size", exact=False)).to_be_visible()
        expect(output.get_by_text("Modeled EV after fees", exact=True)).to_be_visible()
        expect(status).to_contain_text(
            "The current book models $24.80 of $25.00 requested."
        )
        expect(latest).to_contain_text(
            "Modeled $24.80 using a matching book at the time of this check."
        )
        if native:
            expect(comparison.locator("dd").nth(2)).to_have_text("+105")
            amount.get_by_role("button", name="$100", exact=True).click()
            output.get_by_text("Earlier size estimate (superseded)", exact=True).click()
            expect(output.get_by_text("Modeled cash", exact=True)).to_be_visible()
            expect(latest).to_contain_text("The saved book was replaced.")
        dialog.get_by_role("button", name="Close", exact=True).click()
        expect(dialog).to_be_hidden()
        page.clock.fast_forward(60_000)
        assert [preview["amount"] for preview in previews] == ["500", "100", "25"] + (
            ["100"] if native else []
        )


@pytest.mark.parametrize(
    "game,side,line,family,venue,replaced",
    [
        ("Clippers at Golden State", "Clippers", "+2.5", "spread", "kalshi", True),
        ("SAC at HAW", "Under", "39.5", "total", "novig", False),
    ],
)
def test_dashboard_keeps_exact_saved_quote_in_its_ranked_row(
    game, side, line, family, venue, replaced
):
    from playwright.sync_api import expect, sync_playwright

    now = datetime(2026, 11, 28, 23, 0, tzinfo=timezone.utc)
    expiry = (now + timedelta(seconds=20)).isoformat()
    stopped = now + timedelta(seconds=20 if replaced else 5)
    cutoff = stopped + timedelta(minutes=5)
    last_status = "Quote replaced" if replaced else "Quote withdrawn"
    posted = "48¢ (+108)" if venue == "kalshi" else "2.08x (+108)"
    key = dict(
        market_id=f"canonical:fixture|{family}|full_game",
        pull_id="native:original-revision",
        offer_id="original-offer",
        revision="original-revision",
    )
    valuation = dict(
        status="full_size",
        intended_stake_usd="100",
        modeled_stake_usd="99.63",
        modeled_net_ev=".0028",
        valid_until=expiry,
    )
    row = dict(
        offer(),
        id=key["offer_id"],
        market_id=key["market_id"],
        pull_id=key["pull_id"],
        revision=key["revision"],
        venue=venue,
        native_source=dict(provider=venue),
        book_status="fresh",
        eligible_until=expiry,
        liquidity=valuation,
        game=game,
        selection_label=side,
        line=line,
        family=family,
        posted=dict(native_price_probability=".48"),
        display=dict(posted_odds="+108", fair_odds="+100", net_ev="+0.28%"),
        calculation=dict(status="positive", net_ev_percent=".28"),
        times=dict(
            source_at=now.isoformat(),
            received_at=now.isoformat(),
            calculated_at=now.isoformat(),
        ),
    )
    book = dict(
        event_id="saved-event",
        market_id="saved-market",
        outcome_id="saved-outcome",
        received_at=now.isoformat(),
        valid_until=expiry,
        levels=[dict(price=".48", quantity="207.56")],
    )
    retained = dict(
        row,
        book_status="last_seen",
        liquidity=None,
        last_seen=dict(
            stopped_at=stopped.isoformat(),
            expires_at=cutoff.isoformat(),
            reason="replaced" if replaced else "withdrawn",
        ),
    )
    state = dict(rows=[row], read_at=now, failed=False, delay=False)
    evidence, delayed = [], []

    def serve(route):
        path = urlparse(route.request.url).path
        if path == "/":
            route.fulfill(path=ASSETS / "dashboard.html", content_type="text/html")
        elif path == "/api/research/dashboard":
            if state["failed"]:
                route.fulfill(status=503)
                return
            packet = dict(
                rows=state["rows"],
                total=len(state["rows"]),
                offset=0,
                read_at=state["read_at"].isoformat(),
                source_authority="official_venue_apis",
            )
            if state["delay"]:
                delayed.append((route, packet))
                return
            route.fulfill(json=packet)
        elif path in ("/api/research/market-export", "/api/research/market"):
            evidence.append((path, parse_qs(urlparse(route.request.url).query)))
            route.fulfill(
                json=dict(
                    native_offer=dict(
                        row=row, book=book, game_link={}, reference=row["reference"]
                    ),
                    liquidity=valuation,
                    liquidity_evidence=book,
                )
            )
        elif path == "/api/research/dashboard-liquidity":
            if reply_to_initial_win_target(route, read_at=state["read_at"].isoformat()):
                return
            route.fulfill(
                json=dict(
                    result={"liquidity": {"reason": "native_observation_superseded"}},
                    read_at=state["read_at"].isoformat(),
                    provider_requests=0,
                )
            )
        elif (asset := ASSETS / Path(path).name).is_file():
            route.fulfill(path=asset)
        else:
            route.fulfill(status=404)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.clock.install(time=now)
        page.clock.pause_at(now + timedelta(seconds=1))
        page.route("**/*", serve)
        page.goto("http://predict.fixture/")
        table = page.get_by_role("table", name="Upcoming markets")
        live = table.get_by_role("button", name=re.compile("View details"))
        expect(live).to_be_visible()
        expect(table).to_contain_text(posted)
        expect(table).to_contain_text("$99.63 supported")
        reload = page.locator("#dashboard-reload")
        dialog = page.get_by_role("dialog")
        advanced_result = dialog.locator(".dashboard-advanced-sizing .amount-result")

        def reconnect():
            with page.expect_response("**/api/research/dashboard?*"):
                page.evaluate("""() => {
                  for (const hidden of [true, false]) {
                    Object.defineProperty(document, 'hidden', {configurable: true, value: hidden});
                    document.dispatchEvent(new Event('visibilitychange'));
                  }
                }""")
            expect(reload).to_be_enabled()

        if replaced:
            state["failed"] = True
            reload.click()
            expect(page.locator("#dashboard-status")).to_contain_text(
                "Showing the last successful read."
            )
            expect(table.get_by_text("+0.28%", exact=True)).to_be_visible()
            expect(table).to_contain_text("$99.63 supported")
            page.clock.run_for(19_000)
            state.update(failed=False, delay=True)
            with page.expect_request("**/api/research/dashboard?*"):
                reload.click()
            live.focus()
            expect(reload).to_be_disabled()
            page.clock.run_for(1_000)
            expect(table).to_contain_text("$99.63 supported")
            expect(reload).to_be_disabled()
            state["delay"] = False
            ((pending, old_packet),) = delayed
            pending.fulfill(json=old_packet)
            expect(reload).to_be_enabled()
            state.update(rows=[retained], read_at=stopped)
            reconnect()
        else:
            live.click()
            open_advanced_sizing(dialog)
            evaluate = dialog.get_by_role("button", name="Evaluate amount")
            expect(evaluate).to_be_visible()
            page.clock.run_for(5_000)
            state.update(rows=[retained], read_at=stopped)
            reconnect()
            expect(dialog.locator("#dashboard-inspector-status")).to_contain_text(
                "Originally opened quote · Quote withdrawn."
            )
            dialog.get_by_text("Originally opened quote", exact=True).click()
            expect(
                dialog.locator("#dashboard-inspector-evidence").get_by_text(
                    posted, exact=True
                )
            ).to_be_visible()
            expect(evaluate).to_be_visible()
            expect(advanced_result).to_contain_text("Current size unavailable")
            assert evidence == [
                (
                    "/api/research/market-export",
                    {k: [v] for k, v in key.items()},
                )
            ]
            dialog.get_by_role("button", name="Close", exact=True).click()
            evidence.clear()
        expect(table).to_contain_text("Last seen")
        expect(table).to_contain_text(last_status)
        expect(table).to_contain_text(posted)
        expect(table).to_contain_text("EV unavailable")
        expect(
            table.locator('.dashboard-quoted-ev[data-sign="positive"]')
        ).to_have_count(0)
        expect(table).not_to_contain_text("$99.63 supported")
        expect(live).to_be_in_viewport()

        if replaced:
            expect(live).to_be_focused()
        expect(live).to_contain_text(f"{side} {line}")
        live.click()
        expect(dialog.locator("#dashboard-inspector-status")).to_contain_text(
            f"Originally opened quote · {last_status}."
        )
        open_advanced_sizing(dialog)
        dialog.get_by_text("Originally opened quote", exact=True).click()
        expect(dialog.get_by_text("Saved venue price", exact=True)).to_be_visible()
        expect(
            dialog.locator("#dashboard-inspector-evidence").get_by_text(
                posted, exact=True
            )
        ).to_be_visible()
        expect(dialog.get_by_role("button", name="Evaluate amount")).to_be_visible()
        expect(advanced_result).to_contain_text("Current size unavailable")
        dialog.get_by_text(re.compile("^Earlier size estimate")).click()
        expect(
            dialog.locator(".amount-saved-calculation")
            .get_by_role("definition")
            .filter(has_text="$99.63")
        ).to_be_visible()
        assert evidence == [
            ("/api/research/market-export", {k: [v] for k, v in key.items()})
        ]
        dialog.get_by_role("button", name="Close", exact=True).click()
        expect(live).to_be_focused()

        # A saved quote stays visible as the browser crosses its old display
        # cutoff. A later board response still controls the table membership.
        state.update(
            rows=[retained], read_at=cutoff - timedelta(seconds=1), failed=False
        )
        page.clock.fast_forward(297_000)
        page.reload()
        expect(table).to_contain_text("Last seen")
        expect(table).to_contain_text(posted)
        reconnect()
        expect(table).to_contain_text("Last seen")
        expect(
            table.locator('[data-label="Quote age"] .relative-age')
        ).to_have_attribute("data-age-at", now.isoformat())
        state.update(rows=[], read_at=cutoff)
        page.clock.run_for(1_000)
        expect(table).to_contain_text(posted)
        page.locator(".dashboard-more-filters > summary").click()
        page.get_by_label("Rows per page").select_option("25")
        expect(live).to_have_count(0)
        expect(page.locator("#dashboard-table")).to_be_hidden()
        expect(page.locator("#dashboard-status")).to_be_in_viewport()

        # A cold read can carry a saved calculation from a different revision
        # of this exact offer, alongside the newer unranked offer evidence.
        state.update(
            read_at=cutoff + timedelta(seconds=1),
            rows=[
                dict(
                    row,
                    upcoming=True,
                    upcoming_unranked=True,
                    book_status="fresh",
                    eligible_until=(cutoff + timedelta(seconds=30)).isoformat(),
                    pull_id="native:unranked-revision",
                    revision="unranked-revision",
                    posted=dict(native_price_probability=".25"),
                    display=dict(posted_odds="+300", fair_odds=None, net_ev=None),
                    calculation=dict(status="unavailable"),
                    last_calculation=dict(
                        id=row["id"],
                        venue=venue,
                        market_id=row["market_id"],
                        pull_id=row["pull_id"],
                        revision=row["revision"],
                        net_ev_percent="-.18",
                        calculated_at=now.isoformat(),
                        posted_odds="+108",
                    ),
                )
            ],
        )
        reconnect()
        expect(table.locator('[data-label="Posted odds"]')).to_contain_text("+300")
        expect(live).to_have_attribute(
            "data-exact-quote", re.compile("unranked-revision")
        )
        live.click()
        dialog.locator(INSPECTOR_DETAILS).click()
        previous = dialog.locator(".dashboard-last-calculated")
        expect(previous).to_contain_text("-0.18%")
        expect(previous).to_contain_text(
            "at 2.08x (+108)" if venue == "novig" else "at +108"
        )
        expect(previous.get_by_role("link")).to_have_attribute(
            "href", re.compile("revision=original-revision")
        )


def test_norfolk_polymarket_quiet_book_and_live_replacement_rank():
    from playwright.sync_api import expect, sync_playwright

    deadline = datetime(2026, 11, 29, 14, 5, 38, tzinfo=timezone.utc)
    at = deadline - timedelta(seconds=10)
    later = deadline + timedelta(minutes=2)
    game = "Norfolk State Spartans at Washington Huskies"
    pmus_times = dict(
        source_at="2026-11-29T14:05:23.710186814+00:00",
        received_at="2026-11-29T14:05:24.134293+00:00",
    )

    def quote(slot, side, line, venue, ev, price, depth, until):
        posted = {".52": "-108", ".50": "+100", ".55": "-122", ".45": "+122"}[price]
        return dict(
            offer(),
            id=f"{slot}-{venue}",
            bet_id=slot,
            market_id=f"canonical:272057|spread|full_game|{line}",
            pull_id=f"native:{slot}-{venue}-initial",
            revision=f"{slot}-{venue}-initial",
            game=game,
            league="NCAAB",
            kickoff="2026-11-30T00:30:00+00:00",
            family="spread",
            selection_label=side,
            line=line,
            venue=venue,
            native_source={"provider": venue, "native_event_id": "272057"},
            book_status="fresh",
            eligible_until=until.isoformat(),
            ranked_until=until.isoformat(),
            posted=dict(native_price_probability=price),
            times=dict(source_at=at.isoformat(), received_at=at.isoformat()),
            display=dict(posted_odds=posted, fair_odds="+100", net_ev=f"{ev:+.2f}%"),
            calculation=dict(
                status="positive" if ev > 0 else "negative", net_ev_percent=str(ev)
            ),
            dashboard_depth=dict(
                status="full_size",
                available_purchase_usd=depth,
                valid_until=until.isoformat(),
            ),
        )

    # The retained 9:05:38 Polymarket spread had these prices, EV and depth.
    # Its total lacked numeric EV and the moneyline was outside the odds range.
    washington = quote(
        "washington",
        "Washington Huskies",
        "-23.5",
        "polymarket_us",
        -0.43,
        ".50",
        "252.50",
        deadline,
    )
    norfolk = quote(
        "norfolk",
        "Norfolk State Spartans",
        "+23.5",
        "polymarket_us",
        -3.85,
        ".52",
        "505.6948",
        deadline,
    )
    washington["times"] = norfolk["times"] = pmus_times
    replacement = quote(
        "washington", "Washington Huskies", "-23.5", "kalshi", -6, ".55", "40", later
    )
    competitor = quote(
        "alternate", "Washington Huskies", "-24.5", "novig", -2, ".45", "45", later
    )
    other = quote(
        "other",
        "Norfolk State Spartans",
        "+24.5",
        "prophetx",
        -5,
        ".52",
        "55",
        deadline,
    )
    frames = [dict(washington, other_quotes=[replacement]), competitor, norfolk, other]
    received = at
    evidence = []
    failures = []

    def serve(route):
        url = urlparse(route.request.url)
        if url.hostname != "predict.fixture" or (
            route.request.method != "GET"
            and url.path != "/api/research/dashboard-liquidity"
        ):
            failures.append((url.path, route.request.method))
            route.abort()
        elif url.path in ("/", "/admin"):
            route.fulfill(path=ASSETS / "dashboard.html", content_type="text/html")
        elif url.path == "/api/research/dashboard":
            route.fulfill(
                json=dict(
                    rows=frames,
                    total=len(frames),
                    live_total=len(frames),
                    offset=0,
                    read_at=received.isoformat(),
                    provider_requests=0,
                    source_authority="official_venue_apis",
                    venue_books=[
                        dict(
                            venue=venue,
                            access={},
                            expiries=[dict(at=ends.isoformat(), count=count)],
                        )
                        for venue, ends, count in (
                            ("polymarket_us", deadline, 6),
                            ("prophetx", deadline, 1),
                            ("kalshi", later, 1),
                            ("novig", later, 1),
                        )
                    ],
                )
            )
        elif url.path == "/api/research/market-export":
            evidence.append(parse_qs(url.query))
            route.fulfill(
                json=dict(
                    native_offer=dict(
                        row=washington,
                        book=dict(
                            event_id="272057",
                            market_id="3042967",
                            outcome_id="washington",
                            received_at=at.isoformat(),
                            valid_until=deadline.isoformat(),
                        ),
                        game_link={},
                        reference=washington["reference"],
                    )
                )
            )
        elif url.path == "/api/research/dashboard-liquidity":
            route.fulfill(
                json=dict(
                    result={"liquidity": {"reason": "book_unobserved"}},
                    read_at=received.isoformat(),
                    provider_requests=0,
                )
            )
        elif (asset := ASSETS / Path(url.path).name).is_file():
            route.fulfill(path=asset)
        else:
            route.fulfill(status=404)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1360, "height": 850})
        page.clock.install(time=at - timedelta(seconds=1))
        page.clock.pause_at(at)
        page.route("**/*", serve)
        page.goto("http://predict.fixture/")
        table = page.get_by_role("table", name="Upcoming markets")
        rows = table.locator("tbody > tr")
        winner = rows.filter(
            has=page.get_by_role("button", name=re.compile("Washington Huskies -23.5"))
        )
        winner_button = winner.get_by_role(
            "button", name=re.compile(r"Polymarket US · View details$")
        )
        expect(rows.first).to_have_attribute("data-bet", "washington")
        expect(winner).to_contain_text("$252.50")
        expect(
            page.locator('[data-venue="polymarket_us"] .dashboard-venue-price-count')
        ).to_have_text("6 markets with a stored price")
        top = table.evaluate("el => el.getBoundingClientRect().top + scrollY")
        winner_button.click()
        dialog = page.get_by_role("dialog")
        expect(
            dialog.get_by_role("heading", name=re.compile("Polymarket US"))
        ).to_be_visible()
        dialog.locator(INSPECTOR_DETAILS).click()
        expect(dialog.get_by_text("3042967", exact=True)).to_have_count(0)
        expect(
            dialog.get_by_role("link", name="View market history")
        ).to_have_attribute("href", re.compile("revision="))
        page.clock.run_for(10_000)
        expect(
            page.locator('[data-venue="polymarket_us"] .dashboard-venue-price-count')
        ).to_have_text("6 markets with a stored price")
        hidden_rows = page.locator("#dashboard-rows > tr")
        hidden_winner = page.locator('#dashboard-rows > tr[data-bet="washington"]')
        expect(
            hidden_winner.locator('[data-label="Recorded EV"], [data-label="EV"]')
        ).to_contain_text("-0.43%")
        expect(hidden_winner).to_contain_text("$252.50")
        expect(hidden_rows.first).to_have_attribute("data-bet", "washington")
        expect(
            dialog.get_by_role("heading", name=re.compile("Polymarket US"))
        ).to_be_visible()
        assert evidence[0]["revision"] == [washington["revision"]]
        assert len(evidence) == 1
        dialog.get_by_role("button", name="Close", exact=True).click()
        assert table.evaluate("el => el.getBoundingClientRect().top + scrollY") == top
        page.get_by_role("button", name="Refresh Dashboard").focus()
        page.clock.run_for(5_000)
        expect(rows.first).to_have_attribute("data-bet", "washington")

        received = deadline + timedelta(seconds=15)
        revived = dict(
            washington,
            revision="new-washington",
            pull_id="native:new-washington",
            eligible_until=later.isoformat(),
            ranked_until=later.isoformat(),
            times=dict(
                source_at=received.isoformat(), received_at=received.isoformat()
            ),
            dashboard_depth=dict(
                washington["dashboard_depth"], valid_until=later.isoformat()
            ),
        )
        frames[0] = dict(revived, other_quotes=[replacement])
        page.get_by_role("button", name="Refresh Dashboard").click()
        expect(winner_button).to_be_visible()
        expect(rows).to_have_count(4)
        assert not failures
        browser.close()


def test_dashboard_resumes_filtered_game_time_and_narrows_failed_read():
    from playwright.sync_api import expect, sync_playwright

    now = datetime.now(timezone.utc)
    reads = []

    def serve(route):
        url = urlparse(route.request.url)
        if url.path in ("/", "/admin", "/data", "/games"):
            asset = "dashboard.html" if url.path in ("/", "/admin") else "data.html"
            route.fulfill(path=ASSETS / asset, content_type="text/html")
        elif url.path == "/api/research/dashboard":
            query = {key: value[0] for key, value in parse_qs(url.query).items()}
            reads.append(query)
            if query.get("view") == "all":
                route.fulfill(status=503)
                return
            page_offset = int(query["offset"])
            ranked_page_two = query.get("view") == "upcoming" and page_offset > 0
            row = dict(
                offer(),
                bet_id="alternate" if ranked_page_two else "main",
                game="Minnesota at Chicago",
                line="-3.5" if ranked_page_two else "-1.5",
                venue="novig",
                native_source={"provider": "novig"},
                eligible_until=(now + timedelta(minutes=1)).isoformat(),
                calculation={"status": "positive", "net_ev_percent": "8.8"},
            )
            route.fulfill(
                json=dict(
                    rows=[row],
                    total=99,
                    offset=page_offset,
                    read_at=now.isoformat(),
                    source_authority="official_venue_apis",
                    venue_books=[dict(venue="novig", access={}, expiries=[])],
                )
            )
        elif (asset := ASSETS / Path(url.path).name).is_file():
            route.fulfill(path=asset)
        else:
            route.fulfill(status=404)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.route("**/*", serve)
        page.goto(
            "http://predict.fixture/?board_sport=NBA&board_family=moneyline&board_search=Chicago&board_sort=oldest"
        )
        expect(page.get_by_role("searchbox")).to_have_value("Chicago")
        expect(page.get_by_role("button", name="Quote age")).to_have_count(0)
        assert "board_search=Chicago" in page.url and "board_sort=oldest" in page.url
        page.get_by_label("Game time", exact=True).select_option("3")
        page.locator(".dashboard-more-filters > summary").click()
        expect(page.get_by_label("Show", exact=True)).to_have_value("")
        ranked_rows = page.locator("#dashboard-rows > tr")
        expect(ranked_rows).to_have_attribute("data-bet", "main")
        page.get_by_role("button", name="Next", exact=True).click()
        expect(ranked_rows).to_have_attribute("data-bet", "alternate")
        assert reads[-1]["offset"] == "50"
        page.get_by_role("button", name="Previous", exact=True).click()
        expect(ranked_rows).to_have_attribute("data-bet", "main")
        assert reads[-1]["offset"] == "0"
        page.get_by_label("Show", exact=True).select_option("all")
        expect(page.locator("#dashboard-status")).to_have_text(
            "Saved snapshot could not be read."
        )
        expect(page.get_by_label("Show", exact=True)).to_have_value("all")
        page.get_by_role("button", name="Show posted prices", exact=True).click()
        table = page.get_by_role("table", name="Posted prices")
        expect(table).to_contain_text("Minnesota at Chicago")
        assert reads[-1] == dict(
            limit="50",
            offset="0",
            sport="NBA",
            family="moneyline",
            view="fresh",
            horizon_hours="3",
            search="Chicago",
            sort="oldest",
        )

        page.get_by_role("button", name="Next", exact=True).click()
        expect(page.locator("#dashboard-page")).to_have_text("51–51 of 99 bets")
        page.get_by_role("link", name="Games", exact=True).click()
        page.get_by_role("link", name="Markets", exact=True).click()
        expect(table).to_be_visible()
        expect(page.get_by_label("Game time", exact=True)).to_have_value("3")
        expect(page.locator("#dashboard-page")).to_have_text("51–51 of 99 bets")
        assert reads[-1]["horizon_hours"] == "3" and reads[-1]["sort"] == "oldest"
        expect(page.get_by_label("Show", exact=True)).to_have_value("fresh")

        page.goto(market_coverage_url(page.url))
        page.get_by_role("button", name="Show posted Novig prices").click()
        expect(page.get_by_label("Venue", exact=True)).to_have_value("novig")
        expect(table).to_be_visible()
        assert reads[-1]["venue"] == "novig" and reads[-1]["search"] == "Chicago"


def test_dashboard_default_thresholds_and_persistent_saved_snapshot():
    from playwright.sync_api import expect, sync_playwright

    now = datetime.now(timezone.utc)
    expiry = (now + timedelta(seconds=12)).isoformat()
    withdraw = (now - timedelta(seconds=30)).isoformat()
    base = dict(
        offer(),
        venue="novig",
        native_source={"provider": "novig"},
        market_id="canonical:fixture|spread|full_game",
        eligible_until=expiry,
        book_status="fresh",
        game="Short Away at Long Home",
        display=dict(posted_odds="+300", fair_odds="+270", net_ev="+3.00%"),
        posted=dict(native_price_probability=".25"),
        calculation=dict(status="positive", net_ev_percent="3"),
        liquidity=dict(
            status="full_size",
            modeled_stake_usd="100",
            valid_until=expiry,
            fee_mode=dict(enabled=False),
        ),
        times=dict(received_at=now.isoformat()),
    )

    def quote(name, **fields):
        return {
            **base,
            "id": name,
            "bet_id": name,
            "revision": f"{name}-revision",
            "pull_id": f"native:{name}-revision",
            **fields,
        }

    main = quote("main", line_role="main", line="-1.5")
    alternate = quote(
        "alternate",
        line_role="alternate",
        line="-2.5",
        display=dict(posted_odds="-300", fair_odds="-275", net_ev="-2.00%"),
        posted=dict(native_price_probability=".75"),
        calculation=dict(status="negative", net_ev_percent="-2"),
    )
    withdrawn = quote(
        "withdrawn",
        line_role="alternate",
        line="-3.5",
        book_status="withdrawn",
        eligible_until=withdraw,
        venue="kalshi",
    )

    def snapshot_row(row):
        historical = {
            key: row[key]
            for key in (
                "posted",
                "display",
                "calculation",
                "times",
                "eligible_until",
                "liquidity",
            )
        }
        if row["book_status"] == "withdrawn":
            return dict(
                row,
                saved_quote=historical,
                posted={},
                display={},
                calculation={},
                liquidity=dict(status="unknown"),
            )
        return dict(row, saved_quote=historical)

    reads, details = [], []
    fail = False
    default = dict(min_depth_usd="25", odds_min=-300, odds_max=300)
    short_book = dict(
        priced=3, in_odds_range=3, at_price_minimum=0, current_reference=0, modeled=0
    )

    def serve(route):
        url = urlparse(route.request.url)
        query = {key: value[0] for key, value in parse_qs(url.query).items()}
        if url.path in ("/", "/admin"):
            route.fulfill(path=ASSETS / "dashboard.html")
        elif url.path == "/api/research/dashboard":
            reads.append(query)
            packet = dict(
                offset=0,
                read_at=now.isoformat(),
                source_authority="official_venue_apis",
            )
            if query.get("view") == "all":
                if fail:
                    route.fulfill(status=503)
                    return
                board = [snapshot_row(item) for item in (main, alternate, withdrawn)]
            elif query.get("min_depth_usd"):
                board = []
                packet.update(
                    filters=dict(min_depth_usd="101/2", odds_min=-250, odds_max=250),
                    valuation_coverage=short_book,
                )
            else:
                board = []
                for item, available, modeled in (
                    (main, "864.075", "25"),
                    (alternate, "134.9115", "24.9948"),
                ):
                    depth = dict(
                        item["liquidity"],
                        intended_stake_usd="25",
                        available_purchase_usd=available,
                        modeled_stake_usd=modeled,
                    )
                    board.append(dict(item, dashboard_depth=depth, liquidity=depth))
                packet.update(filters=default)
            route.fulfill(json=dict(packet, rows=board, total=len(board)))
        elif url.path == "/api/research/market":
            details.append(query)
            route.fulfill(
                json=dict(
                    native_offer=dict(
                        row=alternate,
                        reference=None,
                        book=dict(
                            event_id="native-event",
                            market_id="native-market",
                            outcome_id="native-outcome",
                            native_side="yes",
                            received_at=now.isoformat(),
                            valid_until=expiry,
                        ),
                        game_link=dict(
                            status="source_local",
                            canonical_game_id="source:novig:event",
                        ),
                    ),
                    liquidity=dict(status="unknown", reason="book_unobserved"),
                )
            )
        elif (asset := ASSETS / Path(url.path).name).is_file():
            route.fulfill(path=asset)
        else:
            route.fulfill(status=404)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(
            viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
        )
        page.route("**/*", serve)
        page.clock.install(time=now)
        page.goto("http://predict.fixture/")
        table = page.get_by_role("table", name="Upcoming markets")
        expect(table).to_be_visible()
        applied = page.locator("#dashboard-applied")
        expect(applied).to_have_text("$25 minimum size to rank")
        assert reads[0] == dict(limit="50", offset="0", view="upcoming", live="1")
        ev_cells = table.locator('[data-label="Recorded EV"], [data-label="EV"]')
        expect(ev_cells).to_have_text(["+3.00%", "-2.00%"])
        expect(
            table.locator(
                '[data-label="Observed size"], [data-label="Executable size"]'
            )
        ).to_have_text(
            [
                re.compile(r"^\$864\.08(?: observed)?$"),
                re.compile(r"^\$134\.91(?: observed)?$"),
            ]
        )
        expect(page.get_by_label("Min odds", exact=True)).to_be_hidden()
        page.locator(".dashboard-more-filters > summary").click()
        expect(page.get_by_label("Min odds", exact=True)).to_be_visible()
        page.locator("#dashboard-min-depth").fill("50.50")
        page.locator("#dashboard-odds-min").fill("-250")
        page.locator("#dashboard-odds-max").fill("250")
        page.get_by_role("button", name="Apply odds range").click()
        expect(applied).to_contain_text("$50.50 minimum size to rank")
        expect(page.locator("#dashboard-status")).to_contain_text(
            "No upcoming offers match these filters"
        )
        assert reads[-1] == dict(
            limit="50",
            offset="0",
            view="upcoming",
            live="1",
            min_depth_usd="50.5",
            filter_odds="1",
            odds_min="-250",
            odds_max="250",
        )
        page.get_by_role("button", name="Open latest saved snapshot").click()
        assert reads[-1] == dict(limit="50", offset="0", view="all")
        expect(page.locator("#dashboard-live-filters")).to_be_hidden()
        table = page.get_by_role("table", name="Latest saved snapshot")
        expect(applied).to_have_text("Main and alternate lines")
        saved_rows = table.locator("tbody tr")
        expect(saved_rows).to_have_count(3)
        expect(saved_rows.nth(1)).to_contain_text("Alternate")
        expect(saved_rows.nth(2)).to_contain_text("Withdrawn")
        expect(saved_rows.nth(1).locator('[data-label="Saved odds"]')).to_have_text(
            "1.33x (-300)"
        )
        expect(table.get_by_text("$100.00 supported")).to_have_count(0)
        as_of = page.locator("#dashboard-saved-as-of")
        expect(as_of).to_contain_text("Snapshot read")
        saved_clock = as_of.inner_text()
        page.clock.run_for(13000)
        expect(saved_rows).to_have_count(3)
        expect(saved_rows.nth(0)).to_contain_text("Current book")
        expect(saved_rows.nth(1)).to_contain_text("Current book")
        expect(saved_rows.nth(2)).to_contain_text("Withdrawn")
        opener = saved_rows.nth(1).get_by_role(
            "button", name=re.compile(r"View details$")
        )
        opener.click()
        dialog = page.get_by_role("dialog")
        expect(
            dialog.get_by_text(
                "Price and calculation from the saved snapshot.", exact=True
            )
        ).to_be_visible()
        open_advanced_sizing(dialog)
        expect(dialog.get_by_role("button", name="Evaluate amount")).to_be_visible()
        assert details[-1] == dict(
            market_id=alternate["market_id"],
            pull_id=alternate["pull_id"],
            offer_id=alternate["id"],
            revision=alternate["revision"],
            liquidity="1",
        )
        dialog.get_by_role("button", name="Close", exact=True).click()
        expect(opener).to_be_focused()
        fail = True
        page.get_by_role("button", name="Refresh Dashboard").click()
        expect(page.locator("#dashboard-status")).to_contain_text(
            "Showing the last successful read."
        )
        expect(as_of).to_have_text(saved_clock)
        expect(saved_rows).to_have_count(3)
        expect(saved_rows.nth(1).locator('[data-label="Saved odds"]')).to_have_text(
            "1.33x (-300)"
        )
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        browser.close()


def test_dashboard_coverage_keeps_same_scope_as_of_through_failed_retry():
    from playwright.sync_api import expect, sync_playwright

    now = datetime(2026, 11, 28, 23, 0, tzinfo=timezone.utc)
    broad_requests = []
    coverage_requests = []

    def serve(route):
        url = urlparse(route.request.url)
        if url.path in ("/", "/admin"):
            route.fulfill(path=ASSETS / "dashboard.html", content_type="text/html")
        elif url.path == "/api/research/dashboard":
            broad_requests.append(parse_qs(url.query))
            if len(broad_requests) == 1:
                route.fulfill(status=503)
            else:
                route.fulfill(
                    json=dict(
                        rows=[],
                        total=0,
                        offset=0,
                        read_at=now.isoformat(),
                        source_authority="official_venue_apis",
                    )
                )
        elif url.path == "/api/research/dashboard-coverage":
            coverage_requests.append(parse_qs(url.query))
            count = len(coverage_requests)
            if count in (1, 3, 5):
                route.fulfill(status=503)
            else:
                route.fulfill(
                    json=dict(
                        read_at=(now + timedelta(minutes=count)).isoformat(),
                        coverage=[
                            dict(
                                venue="kalshi",
                                league="NBA",
                                family="spread",
                                opportunities=count,
                            )
                        ],
                    )
                )
        elif (asset := ASSETS / Path(url.path).name).is_file():
            route.fulfill(path=asset)
        else:
            route.fulfill(status=404)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.route("**/*", serve)
        page.goto("http://predict.fixture/?board_view=all")
        board_status = page.locator("#dashboard-status")
        expect(board_status).to_have_text("Saved snapshot could not be read.")
        page.get_by_role("button", name="Retry this view").click()
        expect(board_status).to_have_text("No saved offers match these filters.")
        assert all(query["view"] == ["all"] for query in broad_requests)

        coverage = page.locator("#dashboard-liquidity-coverage")
        page.goto(market_coverage_url(page.url))
        coverage.get_by_text("Liquidity coverage", exact=True).click()
        status = coverage.get_by_role("status")
        retry = coverage.get_by_role("button", name="Refresh coverage")
        table = coverage.get_by_role("table")
        expect(status).to_have_text(
            "Coverage could not be read. Retrying…"
        )
        expect(status).to_contain_text("Last successful read")
        expect(table).to_contain_text("Kalshi")
        first_success = status.inner_text()
        retry.click()
        expect(status).to_contain_text(
            "Coverage could not be read. Showing saved coverage."
        )
        expect(status).to_contain_text(first_success)
        expect(table).to_contain_text("Kalshi")
        expect(status).to_contain_text("Last successful read")
        expect(status).not_to_contain_text(first_success)
        page.locator(".dashboard-more-filters > summary").click()
        page.get_by_role("combobox", name="Venue").select_option("novig")
        expect(status).to_have_text(
            "Coverage could not be read. Retrying…"
        )
        expect(table).to_have_count(0)
        expect(status).to_contain_text("Last successful read")
        assert coverage_requests[-2:] == [{"venue": ["novig"]}] * 2
        assert coverage_requests[-1] == {"venue": ["novig"]}


@pytest.mark.parametrize("legacy_frame", [False, True])
@pytest.mark.parametrize("width", [1113, 390])
def test_dashboard_preloaded_board_retries_cold_and_ages_without_losing_prices(
    legacy_frame, width
):
    from playwright.sync_api import expect, sync_playwright

    now = datetime(2026, 12, 4, 23, 30, tzinfo=timezone.utc)
    browser_time = now - timedelta(hours=4)
    built = now - timedelta(seconds=7)
    reads = []
    exact_reads = []
    pending_updates = []
    row = dict(
        offer(),
        id="a" * 64,
        market_id="fixture-market",
        pull_id="fixture-pull",
        revision="fixture-revision",
        kickoff=(now + timedelta(hours=1)).isoformat(),
        display=dict(posted_odds="+120", fair_odds="+100", net_ev="+10.00%"),
        posted=dict(value="120", units="american_odds"),
        calculation=dict(
            status="positive", net_ev_percent="10", as_of=built.isoformat()
        ),
        liquidity=dict(status="full_size", modeled_stake_usd="125"),
        times=dict(source_at=built.isoformat()),
    )
    refreshed_at = now + timedelta(seconds=75)
    refreshed = dict(
        row,
        revision="rechecked-revision",
        pull_id="rechecked-pull",
        display=dict(posted_odds="+115", fair_odds="+100", net_ev="+7.50%"),
        posted=dict(value="115", units="american_odds"),
        calculation=dict(status="positive", net_ev_percent="7.5"),
        execution_valid_until=(refreshed_at + timedelta(seconds=1)).isoformat(),
        times=dict(received_at=refreshed_at.isoformat()),
    )
    continuing = [
        dict(
            row,
            id=f"{index:064x}",
            bet_id=f"continuing-{index}",
            selection_label=f"Continuing offer {index}",
            display=dict(posted_odds="+125", fair_odds="+110", net_ev="+8.00%"),
            posted=dict(value="125", units="american_odds"),
            calculation=dict(status="positive", net_ev_percent="8"),
        )
        for index in range(1, 21)
    ]
    expired = dict(
        refreshed,
        book_status="unobserved",
        eligibility_reason="native_book_confirmation_expired",
        calculation=dict(status="unavailable"),
        display=dict(posted_odds=None, net_ev=None, fair_odds=None),
    )

    def serve(route):
        url = urlparse(route.request.url)
        if url.path in ("/", "/admin"):
            route.fulfill(path=ASSETS / "dashboard.html", content_type="text/html")
        elif url.path == "/api/workspace/collection":
            route.fulfill(
                json=dict(
                    state="Collection delayed",
                    sportsbook_reference={"state": "stale"},
                )
            )
        elif url.path == "/api/research/dashboard":
            reads.append(route)
            if len(reads) == 1:
                route.fulfill(
                    json=dict(
                        snapshot_state="preparing", reason="prepared_view_preparing"
                    ),
                )
            else:
                latest = len(reads) >= 4
                frame_at = refreshed_at if latest else built
                route.fulfill(
                    json=dict(
                        rows=[refreshed if latest else row, *continuing],
                        total=21,
                        live_total=21,
                        valuation_coverage=dict(priced=11, execution_recheck=8),
                        offset=0,
                        focused_updates=True,
                        schema="predict-dashboard-1"
                        if legacy_frame and not latest
                        else "predict-dashboard-prepared-2",
                        snapshot_state="delayed" if len(reads) == 3 else "ready",
                        snapshot_built_at=frame_at.isoformat(),
                        read_at=frame_at.isoformat(),
                        served_at=(
                            now + timedelta(seconds={2: 15, 3: 45}.get(len(reads), 75))
                        ).isoformat(),
                        snapshot_valid_until=(
                            now + timedelta(seconds=120 if latest else 45)
                        ).isoformat(),
                    )
                )
        elif url.path == "/api/research/dashboard-live":
            exact_reads.append(parse_qs(url.query))
            pending_updates.append(route)
        elif (asset := ASSETS / Path(url.path).name).is_file():
            route.fulfill(path=asset)
        else:
            route.fulfill(status=404)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(
            viewport={"width": width, "height": 844}, has_touch=width == 390
        )
        page.add_init_script("window.EventSource = undefined")
        page.clock.install(time=browser_time - timedelta(seconds=1))
        page.clock.pause_at(browser_time)
        page.route("**/*", serve)
        page.goto("http://predict.fixture/")
        status = page.locator("#dashboard-status")
        table = page.locator("#dashboard-table")
        loading = page.locator("#dashboard-loading")
        snapshot_clock = page.locator("#dashboard-saved-as-of")
        board_coverage = page.locator("#dashboard-board-coverage")
        expect(
            page.get_by_role("link", name="No recent sportsbook reference in Predict")
        ).to_be_visible()
        expect(status).to_have_text("Preparing the market list…")
        expect(table).to_be_hidden()
        expect(loading).to_be_visible()
        expect(loading).to_have_attribute("aria-hidden", "true")
        expect(loading.locator(".landing-skeleton-row")).to_have_count(3)
        expect(page.locator("#dashboard-rows tr")).to_have_count(0)
        expect(snapshot_clock).to_be_hidden()
        expect(board_coverage).to_be_hidden()
        assert len(reads) == 1

        page.clock.run_for(15_000)
        expect(loading).to_be_hidden()
        expect(snapshot_clock).to_contain_text(
            "Last published board" if legacy_frame else "Board updated"
        )
        expect(snapshot_clock.locator("time")).to_have_attribute(
            "datetime", built.isoformat()
        )
        expect(table.get_by_text("+120", exact=True)).to_be_visible()
        expect(board_coverage).to_be_hidden()
        expect(board_coverage).to_have_text(
            "At board check · 11 priced offers reviewed · 8 without current venue confirmation"
        )
        positive = table.locator('.dashboard-quoted-ev[data-sign="positive"]')
        expect(positive).to_have_count(0 if legacy_frame else 21)
        if legacy_frame:
            expect(table.get_by_text("Size unavailable", exact=True)).to_have_count(21)
            expect(page.locator("#dashboard-ranked-count")).to_be_hidden()
        else:
            expect(table.get_by_text("$125.00 supported", exact=True)).to_have_count(21)
            expect(page.locator("#dashboard-ranked-count")).to_have_text("21 ranked")
            expect(
                table.get_by_text("EV using last-known sportsbook odds")
            ).to_have_count(0)

        page.evaluate("document.activeElement.blur(); window.scrollTo(0, 420)")
        with page.expect_request("**/api/research/dashboard?*"):
            page.clock.run_for(30_000)
        expect(snapshot_clock).to_contain_text("Last published board")
        expect(status).to_have_text(
            "Board refresh delayed. Showing last published offers."
        )
        expect(table.get_by_text("+120", exact=True)).to_be_visible()
        expect(positive).to_have_count(0 if legacy_frame else 21)
        assert page.evaluate("window.scrollY") == 420
        page.clock.run_for(30_000)
        expect(table.get_by_text("+115", exact=True)).to_be_visible()
        expect(table.get_by_text("+7.50%", exact=True)).to_be_visible()
        expect(positive.first).to_have_text("+8.00%")
        expect(snapshot_clock).to_contain_text("Board updated")
        assert page.evaluate("window.scrollY") == 420
        assert all(
            "pins" not in parse_qs(urlparse(route.request.url).query) for route in reads
        )
        assert exact_reads == []
        # The observation stays visible without a quote-expiry read.
        page.clock.run_for(1_000)
        expect(positive).to_have_count(21)
        expect(table.get_by_text("+115", exact=True)).to_be_visible()
        expect(table.get_by_text("+7.50%", exact=True)).to_be_visible()
        assert exact_reads == pending_updates == []
        assert page.evaluate("window.scrollY") == 420
        assert len(reads) == 4
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        browser.close()


def test_exact_native_amount_check_reopens_without_reviving_interrupted_depth():
    from playwright.sync_api import expect, sync_playwright

    now = datetime(2026, 11, 29, 5, 14, 34, tzinfo=timezone.utc)
    book_expiry = (now + timedelta(seconds=9)).isoformat()
    list_expiry = (now + timedelta(minutes=5)).isoformat()
    row = dict(
        offer(),
        id="novig-over-147.5",
        revision="old-exact-revision",
        market_id="canonical:memphis-dayton|total|full_game",
        pull_id="native:old-exact-revision",
        native_source={"provider": "novig"},
        book_status="fresh",
        venue="novig",
        game="Memphis at Dayton",
        league="NCAAB",
        family="total",
        line="147.5",
        side="over",
        selection_label="Over",
        kickoff=(now + timedelta(hours=1)).isoformat(),
        eligible_until=list_expiry,
        posted={"native_price_probability": ".50"},
        display={"posted_odds": "+100", "fair_odds": None, "net_ev": None},
        calculation={"status": "unavailable", "net_ev_percent": None},
    )
    book = dict(
        market_id="native-total",
        outcome_id="native-over",
        received_at=now.isoformat(),
        valid_until=book_expiry,
        levels=[{"price": ".50", "quantity": "17300"}],
    )
    saved = dict(
        status="partial_size",
        size_status="partial_size",
        intended_stake_usd="100",
        modeled_stake_usd="86.50",
        modeled_average_price=".50",
        modeled_fee_usd="0",
        modeled_native_quantity="17300",
        fee_mode={"enabled": False},
        best_level_purchase_usd="86.50",
        available_purchase_usd="86.50",
        availability_is_lower_bound=True,
        book_received_at=now.isoformat(),
        book_valid_until=book_expiry,
        valid_until=list_expiry,
    )
    row["liquidity"] = saved
    rows = [row]
    later = now + timedelta(seconds=10)
    attempted = []
    opened = []

    def serve(route):
        url = urlparse(route.request.url)
        if url.path in ("/", "/admin"):
            route.fulfill(path=ASSETS / "dashboard.html", content_type="text/html")
        elif url.path == "/api/research/dashboard":
            route.fulfill(
                json=dict(
                    rows=rows,
                    total=1,
                    offset=0,
                    read_at=now.isoformat(),
                    source_authority="official_venue_apis",
                )
            )
        elif url.path == "/api/research/market":
            args = parse_qs(url.query)
            opened.append(args)
            route.fulfill(
                json=dict(
                    read_at=now.isoformat(),
                    liquidity=(
                        dict(status="unknown", reason="native_book_gap")
                        if attempted
                        else saved
                    ),
                    liquidity_evidence=book,
                    native_offer=dict(
                        row=rows[0],
                        book=book,
                        fee_mode={"enabled": False},
                        reference=None,
                        game_link={
                            "status": "matched",
                            "sgo_event_id": "exact-sgo-event",
                        },
                    ),
                )
            )
        elif url.path == "/api/research/dashboard-liquidity":
            attempted.append(route.request.post_data_json)
            route.fulfill(
                json=dict(
                    read_at=later.isoformat(),
                    provider_requests=0,
                    result=dict(
                        liquidity=dict(
                            saved,
                            status="unknown",
                            size_status="unknown",
                            reason="native_book_gap",
                        ),
                        liquidity_evidence=book,
                    ),
                )
            )
        elif (asset := ASSETS / Path(url.path).name).is_file():
            route.fulfill(path=asset)
        else:
            route.fulfill(status=404)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.clock.install(time=now)
        page.route("**/*", serve)
        page.goto("http://predict.fixture/?board_view=all")
        evidence = page.get_by_role("button", name=re.compile("View details"))
        evidence.click()
        dialog = page.get_by_role("dialog")
        open_advanced_sizing(dialog)
        summary = dialog.locator(".native-quote-summary")
        details = dialog.locator(".dashboard-advanced-sizing .liquidity-details")
        latest = dialog.locator(".amount-last-evaluation")
        expect(summary).to_contain_text(
            "$86.50 of $100.00 modeled · 2.00x (+100) average buy price"
        )
        expect(summary).to_contain_text("Fees excluded")
        history_href = dialog.get_by_role(
            "link", name="View market history"
        ).get_attribute("href")
        assert parse_qs(urlparse(history_href).query) == dict(
            market=[row["market_id"]],
            pull=[row["pull_id"]],
            offer=[row["id"]],
            revision=[row["revision"]],
            sport=["NCAAB"],
            family=["total"],
        )
        expect(latest).to_be_hidden()
        page.clock.fast_forward(10_000)
        expect(details).to_contain_text("$86.50")
        dialog.get_by_role("button", name="$100", exact=True).click()
        expect(latest).to_contain_text("$100.00 · Nov 29, 2026, 12:14:44 AM ET")
        expect(latest).to_contain_text(
            "Current size unavailable during a venue feed interruption."
        )
        expect(details).not_to_contain_text("$86.50")
        earlier = dialog.locator(".amount-saved-calculation")
        earlier.get_by_text("Earlier size estimate", exact=True).click()
        expect(earlier).to_contain_text("$86.50 · Fees excluded")
        expect(earlier).to_contain_text("2.00x (+100)")
        disposition = latest.inner_text()
        dialog.get_by_role("button", name="Close", exact=True).click()
        page.reload()
        page.clock.fast_forward(10_000)
        evidence.click()
        open_advanced_sizing(dialog)
        expect(latest).to_have_text(disposition)
        expect(details).not_to_contain_text("$86.50")
        dialog.get_by_role("button", name="Close", exact=True).click()
        rows[:] = [
            dict(
                row, revision="new-exact-revision", pull_id="native:new-exact-revision"
            )
        ]
        page.get_by_role("button", name="Refresh Dashboard", exact=True).click()
        expect(evidence).to_have_attribute(
            "data-exact-quote", re.compile("new-exact-revision")
        )
        evidence.click()
        open_advanced_sizing(dialog)
        expect(latest).to_be_hidden()
        assert [entry["revision"][0] for entry in opened] == [
            "old-exact-revision",
            "old-exact-revision",
            "new-exact-revision",
        ]
        assert attempted == [
            dict(
                market_id=row["market_id"],
                pull_id=row["pull_id"],
                offer_id=row["id"],
                revision=row["revision"],
                amount="100",
            )
        ]
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        browser.close()
