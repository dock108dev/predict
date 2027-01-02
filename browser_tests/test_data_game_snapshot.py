"""Filtered Market history through the real catalog and disposable SQL."""

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from functools import partial
import json
import re
from tempfile import TemporaryDirectory
from time import monotonic
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect
from psycopg.types.json import Jsonb

from app.dashboard import data_browser, market_history, prepared_worker, research_api
from app.dashboard.prepared_views import PreparedViews
from app.dashboard.request_guard import dashboard_guard
from app.dashboard.workspace_app import WORKSPACE_ASSETS
from app.dashboard.workspace_routes import compatibility_middleware
from app.research import experiment
from app.storage import acquisition_snapshot, native_trading
from app.storage.store import stamp
from browser_tests.test_pregame_current import ASSETS
from tests import test_market_board_sql, test_research_catalog_sql
from tests.latest_board_fixture import SOCKET
from tests.pregame_fixture import AT, PregameFixture, page as fixture_page
from tests.test_native_trading_sql import native_book


async def _applied_catalog_filters(page, apply):
    async with page.expect_request(
        lambda request: (
            urlsplit(request.url).path
            in ("/api/research/games", "/api/research/markets")
        )
    ) as started:
        await apply.click()
    target = urlsplit((await started.value).url)
    return target.path, parse_qs(target.query)


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class DataGameSnapshot(PregameFixture):
    ingest_linked = test_research_catalog_sql.ResearchCatalogSQL.ingest_linked
    start = test_market_board_sql.MarketBoardSQL.start
    publish = test_market_board_sql.MarketBoardSQL.publish

    async def asyncSetUp(self):
        await super().asyncSetUp()
        with self.connect() as db:
            db.execute("TRUNCATE public.market_pull,public.sgo_last_seen CASCADE")

    def workspace(self, prepared=None):
        reads = research_api.CatalogReads(self.connect)
        app = web.Application(middlewares=[dashboard_guard(None, logger=__name__)])

        async def data_page(_):
            return web.FileResponse(ASSETS / "data.html")

        async def asset(request):
            if request.match_info["name"] not in WORKSPACE_ASSETS:
                raise web.HTTPNotFound()
            return web.FileResponse(ASSETS / request.match_info["name"])

        async def collection(_):
            return web.json_response({})

        app.router.add_get("/data", data_page)
        app.router.add_get("/games", data_page)
        app.router.add_get("/view/current/{name}", asset)
        app.router.add_get("/api/workspace/collection", collection)
        with (
            patch.object(research_api, "CatalogReads", return_value=reads),
            patch.object(
                data_browser,
                "mount",
                partial(data_browser.mount, connector=self.connect),
            ),
        ):
            research_api.mount(app, prepared=prepared)
        return app, reads

    async def test_games_uses_exact_book_main_numbers_and_keeps_an_expired_quote(self):
        from app.collection.native_trading_identity import expected, record

        observed = datetime.now(timezone.utc) - timedelta(minutes=6)
        checked = observed - timedelta(seconds=1)
        kickoff = (observed + timedelta(hours=1)).isoformat()
        schedule = json.loads(
            json.dumps(fixture_page())
            .replace("2026-11-17T19:59:00Z", checked.isoformat())
            .replace("2026-11-17T21:00:00Z", kickoff)
        )
        for odd in schedule["data"][0]["odds"].values():
            multiplier = -1 if odd["sideID"] == "home" else 1
            prototype = odd["byBookmaker"]["fanduel"]
            odd["byBookmaker"] = {
                "prophetx": odd["byBookmaker"]["prophetx"],
                **{
                    book: dict(
                        prototype,
                        spread=str(multiplier * line),
                        altLines=[
                            dict(prototype, spread=str(multiplier * other))
                            for other in (4 - line, 3.5)
                        ],
                    )
                    for book, line in (
                        ("fanduel", 1.5),
                        ("draftkings", 1.5),
                        ("betmgm", 2.5),
                        ("caesars", 2.5),
                    )
                },
            }

        with (
            self.connect() as db,
            patch("tests.pregame_fixture.AT", checked.isoformat()),
        ):
            self.ingest(db, schedule)
            _, original = native_book(db, observed)
            books = {}
            for line, ask in (("-1.5", ".25"), ("-2.5", ".30"), ("-3.5", ".35")):
                for side in ("home", "away"):
                    book = deepcopy(original)
                    outcome = line + "-" + side
                    signed = line if side == "home" else line.removeprefix("-")
                    selected = record(
                        "novig",
                        original["_record"]["event"],
                        line,
                        outcome,
                        "buy",
                        "spread",
                        side,
                        signed,
                        settlement={},
                        main=None,
                    )
                    book.update(
                        _record=selected,
                        market_id=line,
                        outcome_id=outcome,
                        levels=[dict(price=ask, quantity="200000")],
                        contract=dict(book["contract"], **expected(selected)),
                        receipts=[
                            dict(
                                source="novig_public_v3",
                                status=200,
                                sequence=10,
                                received_at=observed.isoformat(),
                            )
                        ],
                    )
                    books[outcome] = book
            assert native_trading.publish(db, books, at=observed)["published"] == 6

        app, _ = self.workspace()
        async with TestServer(app) as server, async_playwright() as pw:
            browser = await pw.chromium.launch()
            for width in (1180, 390):
                page = await browser.new_page(viewport={"width": width, "height": 760})
                await page.goto(str(server.make_url("/games")))
                game = page.locator("[data-upcoming-id]")
                await expect(game).to_have_count(1)
                preview = game.locator("section").nth(1)
                await expect(preview).to_contain_text("4.00x (+300)")
                await expect(preview).not_to_contain_text("3.33x")
                await game.get_by_role("link").click()
                spread = page.locator('[data-upcoming-anchor="spread"]')
                main = spread.locator(":scope > ul")
                await expect(main.locator(".data-main-line")).to_have_count(2)
                await expect(main).to_contain_text("Recheck before execution")
                await expect(main).not_to_contain_text("Recorded EV")
                await expect(main).to_contain_text("% EV")
                await expect(main).not_to_contain_text("Saved depth")
                await spread.get_by_text("Other main lines", exact=True).click()
                other = spread.locator('[data-upcoming-disclosure="spread:other-main"]')
                await expect(other).to_contain_text("3.33x")
                await expect(other).to_contain_text("Main line at BetMGM, Caesars")
                await expect(
                    spread.get_by_text("Alternates (2)", exact=False)
                ).to_be_visible()
                assert await page.evaluate(
                    "document.documentElement.scrollWidth === innerWidth"
                )
                await page.close()
            await browser.close()

    async def test_upcoming_data_groups_main_lines_and_opens_alternates_by_game(self):
        from app.collection.native_trading_identity import expected, record
        from app.comparison import fee_mode

        at = datetime.now(timezone.utc) - timedelta(seconds=1)
        kickoff = (at + timedelta(minutes=50)).isoformat()
        title = "Milwaukee Bucks at Orlando Magic"
        schedule = json.loads(
            json.dumps(fixture_page())
            .replace("2026-11-17T19:59:00Z", (at - timedelta(minutes=1)).isoformat())
            .replace("2026-11-17T21:00:00Z", kickoff)
        )
        with self.connect() as db, patch("tests.pregame_fixture.AT", at.isoformat()):
            db.execute("""TRUNCATE public.native_trading_offer,public.native_trading_snapshot,
                public.native_trading_book_summary,public.native_trading_sgo_game CASCADE""")
            self.ingest(db, schedule)
            fee_mode.set_enabled(db, False)
            _, main = native_book(db, at)
            main["_record"]["comparison_source_metadata"]["alternate"] = False
            main["levels"] = [dict(price=".25", quantity="200000")]
            main["valid_until"] = (at + timedelta(minutes=3)).isoformat()
            alternate = deepcopy(main)
            alternate["market_id"] = "alternate-market"
            alternate["_record"] = record(
                "novig",
                main["_record"]["event"],
                alternate["market_id"],
                main["outcome_id"],
                "buy",
                "spread",
                "home",
                "-8",
                settlement={},
                main=False,
            )
            alternate["contract"] = dict(
                alternate["contract"], **expected(alternate["_record"])
            )
            assert (
                native_trading.publish(db, dict(main=main, alternate=alternate), at=at)[
                    "published"
                ]
                == 2
            )

            earlier = deepcopy(schedule)
            earlier.pop("_fixture_acquisition", None)
            game = earlier["data"][0]
            game.update(eventID="reference-only", leagueID="NCAAB")
            game["status"]["startsAt"] = (at + timedelta(minutes=30)).isoformat()
            for side, name in (("home", "First Home"), ("away", "First Away")):
                game["teams"][side]["names"]["long"] = name
            self.ingest(db, earlier)

            # A different price and EV for the same game are retained as history.
            scope = dict(test_market_board_sql.SCOPE, eventIDs="event")
            pull = self.start(db, scope=scope, game=title, starts_at=kickoff)
            self.publish(
                db,
                pull,
                test_market_board_sql.captured_offer(ev="1/2"),
                game=title,
                event_id="event",
                starts_at=kickoff,
                transform=lambda item: item["record"]["quote"]["original"].update(
                    value="+175"
                ),
            )

        app, _ = self.workspace()
        async with TestServer(app) as server, async_playwright() as pw:
            browser = await pw.chromium.launch()
            for width in (1180, 390):
                page = await browser.new_page(viewport={"width": width, "height": 760})
                await page.goto(str(server.make_url("/data")))
                rows = page.locator("[data-upcoming-id]")
                await expect(rows).to_have_count(2)
                await expect(rows.first).to_contain_text("First Away at First Home")
                await expect(rows.first).to_contain_text("Sportsbook reference")
                await expect(rows.last).to_contain_text("4.00x (+300)")
                await expect(rows.last).to_contain_text("Fair ")
                await expect(rows.last).not_to_contain_text("+175")
                assert await page.evaluate(
                    "document.documentElement.scrollWidth === innerWidth"
                )

                form = page.locator("#data-upcoming-filters")
                clear = form.get_by_role("button", name="Clear filters")
                await expect(clear).to_be_hidden()
                await expect(form.get_by_label("Min odds")).to_be_hidden()
                await form.get_by_label("Game", exact=True).fill(
                    "Milwaukee Bucks @ Orlando Magic"
                )
                await expect(clear).to_be_visible()
                await form.get_by_label("Sport").select_option("NBA")
                await form.get_by_label("Game time").select_option("1")
                await form.get_by_text("More filters", exact=True).click()
                await form.get_by_label("Min odds").fill("+300")
                await form.get_by_label("Max odds").fill("+300")
                await form.get_by_role("button", name="Apply").click()
                await expect(rows).to_have_count(1)
                await expect(rows.first).to_contain_text("+300")
                if width == 1180:
                    address = page.url
                    await rows.first.locator(".data-main-odds").first.click()
                    math = page.locator("#data-price-dialog")
                    pair = math.locator(".pair-panel")
                    await pair.get_by_text("Fair odds", exact=True).press("Enter")
                    await expect(pair.locator(".fair-details")).to_be_visible()
                    await expect(
                        math.get_by_text("How EV was calculated")
                    ).to_be_visible()
                    await expect(
                        math.locator(".price-math-metrics dd").first
                    ).to_contain_text("4.00x (+300)")
                    assert page.url == address
                    await math.get_by_role("button", name="Close").click()
                    await rows.first.locator("div > small").first.click()
                else:
                    await rows.first.get_by_role("link", name=title).press("Enter")
                await expect(form).to_be_hidden()
                alternates = page.get_by_text("Alternates (1)", exact=True)
                await expect(alternates).to_be_visible()
                await alternates.click()
                await expect(
                    page.locator("details[open] .data-game-offers")
                ).to_contain_text("-8")
                if width == 1180:
                    await page.get_by_role(
                        "link", name="Saved prices for this game"
                    ).click()
                    await page.get_by_role(
                        "link", name="Back to game", exact=True
                    ).click()
                    await expect(
                        page.get_by_role("heading", name=title)
                    ).to_be_visible()
                await page.get_by_role("button", name="Back to games").click()
                await expect(rows.first.get_by_role("link")).to_be_focused()
                await expect(form.get_by_label("Max odds")).to_have_value("+300")
                if width == 1180:
                    await clear.click()
                    await expect(rows).to_have_count(2)
                    await expect(form.get_by_label("Game", exact=True)).to_be_focused()
                    await expect(clear).to_be_hidden()
                    await page.close()

            # Read A from the current board before a one-transaction B and withdrawal.
            event_url = str(server.make_url("/api/research/data-upcoming?event=event"))
            a = await (await page.request.get(event_url)).json()
            a_line = a["rows"][0]["markets"]["spread"]["main"][0]
            await rows.first.get_by_role("link", name=title).click()
            main_line = page.locator(".data-game-market .data-main-line").first
            await expect(main_line).to_have_attribute(
                "data-offer-revision", a_line["revision"]
            )
            a_evidence = "/data?" + urlencode(
                dict(
                    view="captures",
                    upcoming_game="event",
                    market=a_line["market_id"],
                    pull=a_line["pull_id"],
                    offer=a_line["offer_id"],
                    revision=a_line["revision"],
                )
            )
            await alternates.click()
            sportsbook = page.get_by_text("Sportsbook main lines", exact=True)
            await sportsbook.click()
            await sportsbook.focus()
            await page.evaluate("window.scrollTo(0, 210)")
            scroll = await page.evaluate("scrollY")

            changed = datetime.now(timezone.utc)
            clock = dict(
                source_at=changed.isoformat(),
                received_at=changed.isoformat(),
                sequence=11,
            )
            with self.connect() as db:
                updated = dict(
                    main, **clock, levels=[dict(price=".30", quantity="200000")]
                )
                withdrawn = dict(
                    alternate, **clock, levels=[], reason="native_market_withdrawn"
                )
                assert (
                    native_trading.publish(
                        db, dict(main=updated, alternate=withdrawn), at=changed
                    )["published"]
                    == 2
                )
            b = await (await page.request.get(event_url)).json()
            b_line = b["rows"][0]["markets"]["spread"]["main"][0]
            assert b_line["revision"] != a_line["revision"]
            assert b_line["fair_odds"] == a_line["fair_odds"]
            assert b_line["ev"] != a_line["ev"]
            assert (b["provider_requests"], b["scheduled_calculations"]) == (0, 0)
            await expect(main_line).to_have_attribute(
                "data-offer-revision", b_line["revision"]
            )
            await expect(main_line).to_contain_text("+233")
            await expect(alternates).to_have_count(0)
            await expect(sportsbook).to_be_focused()
            await expect(sportsbook.locator("..")).to_have_attribute("open", "")
            assert abs(await page.evaluate("scrollY") - scroll) <= 1

            refresh = page.get_by_role("button", name="Reload prices")

            def match(url):
                parsed = urlsplit(url)
                query = parse_qs(parsed.query)
                return (
                    parsed.path == "/api/research/data-upcoming"
                    and query.get("event") == ["event"]
                    and stamp(query["start"][0]) == stamp(kickoff)
                )

            @asynccontextmanager
            async def reload_with(**response):
                # An automatic read can race the click. Hold the simulated
                # condition until its visible effect has been verified.
                served = asyncio.Event()

                async def respond(route):
                    await route.fulfill(**response)
                    served.set()

                await page.route(match, respond)
                try:
                    results = page.locator("#data-upcoming-results")
                    await expect(results).to_have_attribute("aria-busy", "false")
                    if not served.is_set():
                        await page.locator("#data-upcoming-refresh").click()
                    await asyncio.wait_for(served.wait(), timeout=5)
                    await expect(results).to_have_attribute("aria-busy", "false")
                    yield
                finally:
                    await page.unroute(match, respond)

            async with reload_with(json=a):
                await expect(main_line).to_have_attribute(
                    "data-offer-revision", b_line["revision"]
                )
            async with reload_with(status=503):
                await expect(page.locator("#data-upcoming-status")).to_contain_text(
                    "Showing the last successful read"
                )
                await expect(main_line).to_have_attribute(
                    "data-offer-revision", b_line["revision"]
                )
            async with page.expect_response(lambda r: match(r.url)) as retry:
                await page.get_by_role("button", name="Try again").click()
            assert (await retry.value).ok
            await expect(refresh).to_be_visible()
            await expect(main_line).to_have_attribute(
                "data-offer-revision", b_line["revision"]
            )

            await page.goto(str(server.make_url(a_evidence)))
            await page.get_by_text("Source records", exact=True).click()
            saved = page.get_by_role("link", name="Export this exact observation")
            await expect(saved).to_have_attribute(
                "href", re.compile("revision=" + a_line["revision"])
            )
            await expect(page.locator("#game-content .price-math")).to_contain_text(
                "25.00% implied"
            )
            await page.get_by_role("link", name="Back to game").click()
            await expect(main_line).to_have_attribute(
                "data-offer-revision", b_line["revision"]
            )
            address = page.url
            await main_line.locator(".data-main-odds").click()
            dialog = page.locator("#data-price-dialog")
            await dialog.get_by_text("Source records", exact=True).click()
            await expect(
                dialog.get_by_role("link", name="Export this exact observation")
            ).to_have_attribute("href", re.compile("revision=" + b_line["revision"]))
            await expect(dialog.locator(".price-math")).to_contain_text("+233")
            assert page.url == address

            from app.collection.runtime_status import RuntimeState

            with self.connect() as db:
                status = dict(
                    worker_health=dict(
                        feeds=[
                            dict(
                                provider="novig",
                                owner="dashboard_collector",
                                state="stalled",
                                last_accepted_at=changed.isoformat(),
                            )
                        ]
                    )
                )
                RuntimeState()._write_authority(
                    db,
                    dict(
                        runtime_id="data-ui-stall",
                        state="running",
                        status=status,
                        config={},
                        states={},
                        dispatch=True,
                        fingerprint="fixture",
                        paused_sources=[],
                        global_stopped=False,
                    ),
                )
            for width in (1180, 390):
                stalled = await browser.new_page(
                    viewport={"width": width, "height": 760}
                )
                await stalled.goto(str(server.make_url("/data?upcoming_game=event")))
                witness = stalled.get_by_text(
                    "Last observed venue offers", exact=True
                ).locator("..")
                await expect(witness).to_contain_text("+233")
                await expect(witness).to_contain_text("Recorded EV")
                await expect(witness).to_contain_text("Observed size")
                await expect(witness.locator(".data-positive-ev")).to_have_count(0)
                await expect(witness.locator(".data-main-line")).to_have_attribute(
                    "data-offer-revision", b_line["revision"]
                )
                await stalled.close()
            await browser.close()

    async def test_recent_market_landing_is_prepared_and_pages_same_capture_version(
        self,
    ):
        with TemporaryDirectory() as root:
            prepared = PreparedViews(root)
            # The unrelated Dashboard publishers periodically use the same
            # connector. Keep the actual catalog and prepared-history routes
            # under the strict no-SQL assertion regardless of journey length.
            with patch.object(research_api, "DashboardWorktable", autospec=True):
                app, reads = self.workspace(prepared)
            empty = market_history.build_market_history(self.connect)
            assert empty["rows"] == []
            with self.connect() as db:
                old = self.start(db, game="Earlier high EV")
                self.publish(
                    db,
                    old,
                    test_market_board_sql.captured_offer(ev="22357/10000"),
                    game="Earlier high EV",
                )
                with patch.object(test_market_board_sql, "AT", "2026-11-22T22:02:00Z"):
                    recent = self.start(
                        db,
                        scope=dict(test_market_board_sql.SCOPE, eventIDs="recent"),
                        game="Newest saved game",
                    )

                    def missing_reference(item):
                        item["calculation_payload"].pop("reference")
                        item["reason"] = "reference_exact_pair_unavailable"

                    self.publish(
                        db,
                        recent,
                        test_market_board_sql.captured_offer(venue="novig"),
                        game="Newest saved game",
                        event_id="recent",
                        state="partial",
                        transform=missing_reference,
                    )
            first = market_history.build_market_history(self.connect, empty)
            assert stamp(first["range_end"]) == stamp("2026-11-22T22:02:00Z")
            assert {row["pull_id"] for row in first["rows"][:3]} == {recent}
            saved_price = next(
                row
                for row in first["rows"]
                if row["pull_id"] == recent and row["saved_price"]
            )
            assert saved_price["saved_price"]["venue"] == "novig"
            assert (
                not saved_price["reference_saved"]
                and not saved_price["calculation_saved"]
            )
            assert market_history.build_market_history(self.connect, first) is None

            async with TestServer(app) as server, async_playwright() as pw:
                browser = await pw.chromium.launch()
                list_url = str(server.make_url("/api/research/markets"))
                data_url = str(server.make_url("/data?view=captures"))
                desktop = await browser.new_page(
                    viewport={"width": 1280, "height": 800}
                )
                mobile = await browser.new_page(
                    viewport={"width": 390, "height": 650},
                    is_mobile=True,
                    has_touch=True,
                )
                with patch.object(
                    reads,
                    "connector",
                    side_effect=AssertionError("passive market page opened SQL"),
                ) as sql:
                    await mobile.route(
                        "**/api/research/markets?*",
                        lambda route: route.fulfill(
                            json={
                                "schema": "predict-market-history-1",
                                "snapshot_state": "unavailable",
                            }
                        ),
                        times=1,
                    )
                    await mobile.goto(data_url)
                    await expect(mobile.locator("#catalog-status")).to_contain_text(
                        "temporarily unavailable"
                    )
                    await expect(
                        mobile.get_by_role("button", name="Try again")
                    ).to_be_visible()
                    warming = await (await desktop.request.get(list_url)).json()
                    assert (
                        warming["snapshot_state"] == "preparing"
                        and warming["rows"] == []
                    )
                    await mobile.goto(data_url)
                    loading = mobile.locator("#catalog-loading")
                    await expect(loading).to_be_visible()
                    await expect(loading).to_have_attribute("aria-hidden", "true")
                    await expect(mobile.locator("#catalog-status")).to_contain_text(
                        "being prepared"
                    )
                    await expect(mobile.locator("#catalog")).to_have_attribute(
                        "aria-busy", "true"
                    )
                    prepared.publish(market_history.NAME, None, failed=True)
                    await mobile.get_by_role("button", name="Check again").click()
                    await expect(mobile.locator("#catalog-status")).to_contain_text(
                        "could not be prepared"
                    )
                    await expect(loading).to_be_hidden()
                    prepared.publish(market_history.NAME, empty)
                    zero = await (await desktop.request.get(list_url)).json()
                    assert zero["snapshot_state"] == "ready" and zero["rows"] == []
                    await mobile.get_by_role("button", name="Try again").click()
                    await expect(mobile.locator("#catalog-status")).to_contain_text(
                        "No market captures were saved"
                    )
                    await expect(loading).to_be_hidden()
                    await mobile.get_by_role(
                        "button", name="Find older captures"
                    ).click()
                    await expect(mobile.locator("#date")).to_be_focused()
                    prepared.publish(market_history.NAME, first)
                    requests = []
                    for page in (desktop, mobile):
                        page.on(
                            "request",
                            lambda request: requests.append(urlsplit(request.url).path),
                        )
                    await asyncio.gather(desktop.goto(data_url), mobile.goto(data_url))
                    for page in (desktop, mobile):
                        await expect(page.locator("#catalog-status")).to_contain_text(
                            "newest first"
                        )
                        await expect(
                            page.locator("#catalog-rows tr").first
                        ).to_contain_text("Newest saved game")
                        await expect(page.locator("#catalog-rows")).to_contain_text(
                            "Novig"
                        )
                        await expect(page.locator("#catalog-rows")).to_contain_text(
                            "Partial capture"
                        )
                        await expect(page.locator("#catalog-rows")).not_to_contain_text(
                            "+223.57%"
                        )
                        await expect(page.locator("#catalog-loading")).to_be_hidden()
                        contrasts = await page.evaluate("""() => {
                          const channels = rgb => rgb.match(/[\\d.]+/g).map(Number);
                          const luminance = rgb => channels(rgb).slice(0, 3).map(channel => {
                            const c = channel / 255;
                            return c <= .04045 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4;
                          }).reduce((value, channel, index) => value + channel * [.2126, .7152, .0722][index], 0);
                          const targets = ['#catalog-status', '#catalog-table th', '#catalog-rows strong',
                            '#catalog-rows small', '#catalog-rows .research-button', '#refresh-recent'];
                          return Object.fromEntries(targets.map(selector => {
                            const element = document.querySelector(selector);
                            const foreground = getComputedStyle(element).color;
                            let background = getComputedStyle(element).backgroundColor;
                            for (let parent = element.parentElement; parent && channels(background)[3] === 0;
                                 parent = parent.parentElement) {
                              background = getComputedStyle(parent).backgroundColor;
                            }
                            const [lighter, darker] = [luminance(foreground), luminance(background)].sort((a, b) => b - a);
                            return [selector, (lighter + .05) / (darker + .05)];
                          }));
                        }""")
                        assert min(contrasts.values()) >= 4.5, contrasts
                    await expect(
                        mobile.locator("#data-filter-panel")
                    ).not_to_have_attribute("open", "")
                    first_mobile_row = mobile.locator("#catalog-rows tr").first
                    await expect(first_mobile_row).to_be_in_viewport()
                    for column in ("Saved venue price", "Evidence", "Capture"):
                        await expect(
                            first_mobile_row.locator(
                                f'td[data-label="{column}"] strong'
                            )
                        ).to_be_in_viewport()
                    desktop_version, mobile_version = await asyncio.gather(
                        desktop.evaluate("window.predictDataPage.token"),
                        mobile.evaluate("window.predictDataPage.token"),
                    )
                    assert desktop_version == mobile_version
                    assert requests.count("/api/research/markets") == 2
                    assert "/api/research/read" not in requests and not reads.frames

                    prepared.publish(market_history.NAME, None, failed=True)
                    await desktop.reload()
                    await expect(desktop.locator("#catalog-status")).to_contain_text(
                        "Showing the last saved view"
                    )
                    assert (
                        await desktop.evaluate("window.predictDataPage.token")
                        == desktop_version
                    )
                    prepared.publish(
                        market_history.NAME, dict(first, rows=first["rows"][3:])
                    )
                    continuation = await (
                        await desktop.request.get(
                            list_url,
                            params=dict(token=desktop_version, limit=1, offset=1),
                        )
                    ).json()
                    assert (
                        continuation["token"] == desktop_version
                        and continuation["rows"] == first["rows"][1:2]
                    )
                    assert not sql.called
                original = saved_price["saved_price"]
                export = await desktop.request.get(
                    str(server.make_url("/api/research/market-export")),
                    params=dict(
                        token=desktop_version,
                        market_id=saved_price["id"],
                        pull_id=recent,
                        offer_id=original["id"],
                        revision=original["revision"],
                    ),
                )
                assert export.ok, await export.text()
                selected = (await export.json())["selected_offer"]
                assert (selected["id"], selected["revision"], selected["price"]) == (
                    original["id"],
                    original["revision"],
                    original["price"],
                )
                await browser.close()

    async def test_recent_market_keeps_fixed_captures_and_last_seen_on_its_exact_version(
        self,
    ):
        first_at = "2026-11-22T22:00:02Z"
        failed_at = "2026-11-23T00:45:02Z"
        late_at = "2026-11-23T00:50:02Z"
        kickoff = "2026-11-23T01:00:00Z"
        event_id = "checkpoint-event"
        scope = dict(test_market_board_sql.SCOPE, eventIDs=event_id)
        event = dict(
            provider="sportsgameodds",
            source_event_id=event_id,
            event_id="canonical-checkpoint-game",
            title="Checkpoint game",
            league="NBA",
            home="home",
            away="away",
            starts_at=kickoff,
            status={},
        )

        def save_point(db, game, checkpoint, at):
            with patch.object(test_market_board_sql, "AT", at):
                pull = self.start(db, scope=scope, game=event["title"])
                self.publish(
                    db,
                    pull,
                    test_market_board_sql.captured_offer(),
                    event_id=event_id,
                    game=event["title"],
                )
            saved, _ = experiment._write(
                db,
                "checkpoint",
                dict(snapshot={}),
                game_id=game["id"],
                checkpoint=checkpoint,
                summary=dict(received_at=at),
            )
            db.execute(
                """UPDATE public.ev_experiment_task SET state='captured', result_id=%s
                WHERE game_id=%s AND checkpoint=%s""",
                (saved, game["id"], checkpoint),
            )
            db.execute(
                """UPDATE public.ev_experiment_game SET early_id=CASE WHEN %s THEN %s ELSE early_id END,
                late_id=CASE WHEN %s THEN %s ELSE late_id END WHERE id=%s""",
                (checkpoint == "early", saved, checkpoint == "late", saved, game["id"]),
            )
            db.execute(
                """UPDATE public.market_pull SET details=details||%s WHERE pull_id=%s""",
                (
                    Jsonb(
                        dict(
                            checkpoint=checkpoint,
                            checkpoint_identity=dict(
                                id=saved, schedule_id=game["schedule_id"]
                            ),
                        )
                    ),
                    pull,
                ),
            )
            if checkpoint == "late":
                db.execute(
                    """INSERT INTO public.ev_experiment_checkpoint_commit
                    (checkpoint_id,game_id,schedule_id,target_at,deadline_at,checkpoint_recorded_at,pull_id,
                     attempt_id,receipt_sha256,received_at,commit_observed_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (
                        saved,
                        game["id"],
                        game["schedule_id"],
                        "2026-11-23T00:50:00Z",
                        "2026-11-23T00:51:00Z",
                        at,
                        pull,
                        "accepted:" + pull,
                        "a" * 64,
                        at,
                        at,
                    ),
                )
            return pull

        def last_seen(db, event_id, title, at, quote, digest):
            members = [
                dict(
                    bookmaker_id="hardrockbet",
                    family="spread",
                    side="home",
                    line="-3",
                    price_american=quote,
                    revision="c" * 64,
                    source_at=at,
                    price_received_at=at,
                )
            ]
            db.execute(
                """INSERT INTO public.sgo_last_seen
                (event_id,league,title,starts_at,received_at,receipt_sha256,members) VALUES (%s,'NBA',%s,%s,%s,%s,%s)
                ON CONFLICT (event_id) DO UPDATE SET received_at=excluded.received_at,
                receipt_sha256=excluded.receipt_sha256,members=excluded.members""",
                (event_id, title, kickoff, at, digest * 64, Jsonb(members)),
            )

        with self.connect() as db:
            assert (
                experiment.discover(db, [event], at=stamp(first_at))["discovered"] == 1
            )
            game = db.execute(
                """SELECT id,schedule_id FROM public.ev_experiment_game
                WHERE provider='sportsgameodds' AND source_event_id=%s""",
                (event_id,),
            ).fetchone()
            early = save_point(db, game, "early", first_at)
            with patch.object(test_market_board_sql, "AT", failed_at):
                failed = self.start(db, scope=scope, game=event["title"])
                acquisition_snapshot.finish(
                    db,
                    failed,
                    "failed",
                    details=dict(reason="research_retention_capacity"),
                )
            last_seen(
                db,
                "only-working",
                "Last-seen-only game",
                "2026-11-23T00:47:00Z",
                "-112",
                "b",
            )
        prepare = prepared_worker._builders()[market_history.NAME]
        source = prepared_worker._builder_connector(market_history.NAME, self.connect)
        old = prepare(source, None, {})
        spread = next(
            row
            for row in old["rows"]
            if row["event_id"] == event_id and row["family"] == "spread"
        )
        assert spread["pull_id"] == failed and not spread["saved_price"]
        earlier = spread["checkpoints"]["first_seen"]["capture"]
        assert (
            earlier["pull_id"] == early
            and earlier["saved_price"]
            and earlier["calculation_saved"]
        )
        with self.connect() as db:
            late = save_point(db, game, "late", late_at)
            last_seen(
                db,
                "only-working",
                "Last-seen-only game",
                "2026-11-23T00:55:00Z",
                "-105",
                "d",
            )
        with self.connect() as lock, lock.transaction():
            lock.execute("LOCK TABLE ev_experiment_task IN ACCESS EXCLUSIVE MODE")
            busy = prepare(source, old, {})
            updated = next(row for row in busy["rows"] if row["id"] == spread["id"])
            assert updated["pull_id"] == late and updated["saved_price"]
            assert updated["trail_unavailable"] and "checkpoints" not in updated

        # The exact links must recover without waiting for another price change.
        fresh = prepare(source, busy, {})
        assert prepare(source, fresh, {}) is None
        latest = next(
            row
            for row in fresh["rows"]
            if row["event_id"] == event_id and row["family"] == "spread"
        )
        assert latest["pull_id"] == late and latest["saved_price"]
        assert latest["checkpoints"]["first_seen"]["capture"]["pull_id"] == early
        assert latest["checkpoints"]["t_minus_10"]["capture"]["pull_id"] == late
        assert latest["checkpoints"]["t_minus_10"]["commit_verified"]

        with TemporaryDirectory() as root:
            prepared = PreparedViews(root)
            prepared.publish(market_history.NAME, old)
            app, reads = self.workspace(prepared)
            async with TestServer(app) as server, async_playwright() as pw:
                browser = await pw.chromium.launch()
                page = await browser.new_page(viewport={"width": 390, "height": 720})
                url = str(server.make_url("/data?view=captures"))
                with patch.object(
                    reads,
                    "connector",
                    side_effect=AssertionError("prepared history read SQL"),
                ) as sql:
                    await page.goto(url)
                    working = page.locator("#catalog-rows tr").filter(
                        has_text="Last-seen-only game"
                    )
                    await expect(
                        working.get_by_text("Capture trail", exact=True)
                    ).to_have_count(0)
                    await expect(working).to_contain_text("No checkpoint capture saved")
                    failed_spread = (
                        page.locator("#catalog-rows tr")
                        .filter(has_text="Checkpoint game")
                        .filter(has_text="spread")
                    )
                    await expect(failed_spread).to_contain_text(
                        "Research storage limit reached"
                    )
                    await expect(failed_spread).to_contain_text("No saved venue price")
                    await expect(failed_spread).not_to_contain_text(
                        "No matching reference"
                    )
                    await expect(failed_spread).to_contain_text("Earlier saved")
                    await expect(
                        failed_spread.locator(".data-audit-points")
                    ).to_be_hidden()
                    await failed_spread.get_by_text("Capture trail", exact=True).click()
                    await expect(
                        failed_spread.get_by_role("link", name="First seen")
                    ).to_have_attribute("href", re.compile(re.escape(f"pull={early}")))
                    await expect(
                        failed_spread.get_by_role("link", name="Offers & history")
                    ).to_have_attribute("href", re.compile(re.escape(f"pull={failed}")))
                    version = await page.evaluate("window.predictDataPage.token")
                    prepared.publish(market_history.NAME, busy)
                    busy_tab = await browser.new_page()
                    await busy_tab.goto(url)
                    await expect(
                        busy_tab.locator("#catalog-rows tr").filter(
                            has_text="Last-seen-only game"
                        )
                    ).to_contain_text("Capture trail unavailable")
                    await busy_tab.close()
                    prepared.publish(market_history.NAME, fresh)
                    await working.get_by_text("Last seen", exact=True).click()
                    await expect(working).to_contain_text("-112")
                    detail_url = str(
                        server.make_url("/api/research/market-history-last-seen")
                    )
                    original = await page.request.get(
                        detail_url,
                        params=dict(
                            token=version, event="only-working", family="spread"
                        ),
                    )
                    assert (await original.json())["receipt_sha256"] == "b" * 64
                    missing = await page.request.get(
                        detail_url,
                        params=dict(
                            token=version, event="only-working", family="total"
                        ),
                    )
                    assert missing.status == 404
                    expired = await page.request.get(
                        detail_url,
                        params=dict(
                            token=market_history.TOKEN_PREFIX + "0" * 32,
                            event="only-working",
                            family="spread",
                        ),
                    )
                    assert expired.status == 410
                    await page.reload()
                    await working.get_by_text("Last seen", exact=True).click()
                    await expect(working).to_contain_text("-105")
                    await failed_spread.get_by_text("Capture trail", exact=True).click()
                    await expect(
                        failed_spread.get_by_role("link", name="First seen")
                    ).to_have_attribute("href", re.compile(re.escape(f"pull={early}")))
                    await expect(
                        failed_spread.get_by_role("link", name="T−10")
                    ).to_have_attribute("href", re.compile(re.escape(f"pull={late}")))
                    assert await page.evaluate(
                        "document.documentElement.scrollWidth === innerWidth"
                    )
                    assert not sql.called
                await browser.close()

    async def test_cancelled_capture_names_exact_source_game_without_substituting_capture(
        self,
    ):
        data = fixture_page()
        event = data["data"][0]
        event["eventID"] = "cancelled-labelled"
        event["teams"]["home"]["names"]["long"] = "Dallas Mavericks"
        event["teams"]["away"]["names"]["long"] = "San Antonio Spurs"
        id_without_evidence = "cancelled-without-evidence"
        with self.connect() as db:
            for source_id in (event["eventID"], id_without_evidence):
                scope = dict(test_market_board_sql.SCOPE, eventIDs=source_id)
                pull = acquisition_snapshot.start(db, scope, at=stamp(AT))
                acquisition_snapshot.finish(db, pull, "cancelled")
        empty_titles = market_history.build_market_history(self.connect)
        assert len(empty_titles["rows"]) == 6 and all(
            row["title"] is None for row in empty_titles["rows"]
        )
        legacy = dict(
            empty_titles,
            rows=[dict(row, title=row["event_id"]) for row in empty_titles["rows"]],
        )
        with self.connect() as db:
            self.ingest_linked(db, data)
        result = market_history.build_market_history(self.connect, legacy)
        assert result["source_watermark"] == legacy["source_watermark"]
        for original, row in zip(legacy["rows"], result["rows"]):
            actual_title = (
                None
                if row["event_id"] == id_without_evidence
                else "San Antonio Spurs at Dallas Mavericks"
            )
            assert row == dict(original, title=actual_title)
        assert market_history.build_market_history(self.connect, result) is None

        with TemporaryDirectory() as root:
            prepared = PreparedViews(root)
            prepared.publish(market_history.NAME, result)
            app, _ = self.workspace(prepared)
            async with TestServer(app) as server, async_playwright() as pw:
                browser = await pw.chromium.launch()
                page = await browser.new_page(viewport={"width": 390, "height": 650})
                await page.goto(str(server.make_url("/data?view=captures")))
                rows = page.locator("#catalog-rows")
                await expect(rows).to_contain_text(
                    "San Antonio Spurs at Dallas Mavericks"
                )
                unknown = rows.locator("tr", has_text="Game name unavailable").first
                await expect(unknown).to_contain_text("Capture cancelled")
                await expect(unknown).not_to_contain_text(id_without_evidence)
                await unknown.get_by_role("link", name="Offers & history").click()
                await expect(page.locator("#game-content")).to_contain_text(
                    id_without_evidence
                )
                await browser.close()

    async def test_damaged_quote_snapshot_keeps_market_and_odds_pull_evidence(self):
        title = "Away at Home"
        history = "/data?view=captures&event_id=source-game"
        with self.connect() as db:
            pull = self.start(db, game=title)
            self.publish(
                db, pull, test_market_board_sql.captured_offer(), legacy_projection=True
            )

        app, catalog_reads = self.workspace()
        async with TestServer(app) as server, async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page(viewport={"width": 390, "height": 650})
            reads = []
            page.on("request", lambda request: reads.append(request))
            await page.goto(str(server.make_url(history)))
            market = page.locator("#catalog-rows tr").filter(has_text=title).first
            await market.get_by_role("link", name="Offers & history").click()
            detail = page.locator("#game-content")
            await detail.get_by_role("button", name="Inspect").click()
            await (
                page.get_by_role("dialog")
                .get_by_text("Source records", exact=True)
                .click()
            )
            dialog = page.get_by_role("dialog")
            export = dialog.get_by_role(
                "link", name="Export this exact offer & supporting calculation"
            )
            async with page.expect_download() as downloaded:
                await export.click()
            retained = json.loads((await (await downloaded.value).path()).read_text())
            exact = parse_qs(urlsplit(page.url).query)
            identity = {"id": exact["offer"][0], "revision": exact["revision"][0]}
            assert retained["selected_offer"]["id"] == identity["id"]
            assert retained["selected_offer"]["revision"] == identity["revision"]
            assert (
                retained["provider_requests"] == retained["scheduled_calculations"] == 0
            )
            await dialog.get_by_role("button", name="Close").click()

            catalog_reads.close()
            catalog_reads.reference_prices.clear()
            # Inject storage damage in this isolated database. Restore the write
            # guard in the same transaction before serving the browser again.
            with self.connect() as db, db.transaction():
                db.execute(
                    "ALTER TABLE public.market_pull_evidence DISABLE TRIGGER market_pull_evidence_immutable"
                )
                db.execute(
                    "UPDATE public.market_pull_evidence SET body=%s WHERE pull_id=%s",
                    (b"damaged", pull),
                )
                db.execute(
                    "ALTER TABLE public.market_pull_evidence ENABLE TRIGGER market_pull_evidence_immutable"
                )

            await page.goto(str(server.make_url(history)))
            market = page.locator("#catalog-rows tr").filter(has_text=title).first
            async with page.expect_response("**/api/research/market?*") as opened:
                await market.get_by_role("link", name="Offers & history").click()
            market_evidence = await (await opened.value).json()
            assert market_evidence["row"]["id"] == exact["market"][0]
            assert market_evidence["acquisition"]["coverage"]["covers_board"]
            await expect(detail).to_contain_text("Quote snapshot archive unavailable")
            await expect(detail.get_by_role("button", name="Inspect")).to_have_count(0)
            async with page.expect_response("**/api/research/data/pull?*") as odds_pull:
                await detail.get_by_role("link", name="Open original odds pull").click()
            pull_evidence = await (await odds_pull.value).json()
            assert pull_evidence["pull"]["pull_id"] == pull
            assert pull_evidence["pull"]["request_scope"]["eventIDs"] == "source-game"
            assert pull_evidence["receipts"][0]["attempt_id"] == "accepted:" + pull
            assert pull_evidence["snapshot_evidence"] == {
                "state": "unavailable",
                "reason": "market_snapshot_evidence_integrity",
            }
            assert pull_evidence["total_records"] is None and not pull_evidence["rows"]
            await expect(
                page.get_by_text("Quote snapshot archive unavailable.", exact=False)
            ).to_be_visible()
            await expect(
                page.get_by_text("Receipt identity and returned events")
            ).to_be_visible()

            bookmark = {
                key: exact[key][0] for key in ("market", "pull", "offer", "revision")
            }
            async with page.expect_response("**/api/research/market?*") as opened_exact:
                await page.goto(str(server.make_url("/data?" + urlencode(bookmark))))
            degraded = await (await opened_exact.value).json()
            assert (
                degraded["requested_offer"] == identity
                and degraded["selected_offer"] is None
            )
            assert degraded["snapshot"] is None and not (
                degraded["offers"]
                or degraded["reference_inputs"]
                or degraded["raw_quotes"]
            )
            for key, value in bookmark.items():
                assert parse_qs(urlsplit(page.url).query)[key] == [value]
            await expect(dialog).to_contain_text("Exact offer evidence unavailable")
            await expect(export).to_have_count(0)
            blocked = await page.request.get(
                str(server.make_url("/api/research/market-export")),
                params=dict(
                    market_id=bookmark["market"],
                    pull_id=pull,
                    offer_id=identity["id"],
                    revision=identity["revision"],
                ),
            )
            assert (
                blocked.status == 409 and "content-disposition" not in blocked.headers
            )
            assert all(
                request.method == "GET"
                and urlsplit(request.url).netloc == urlsplit(page.url).netloc
                for request in reads
                if request.url.startswith("http")
            )
            assert (
                market_evidence["provider_requests"]
                == pull_evidence["provider_requests"]
                == degraded["provider_requests"]
                == 0
            )
            await browser.close()

    async def test_native_link_uses_original_snapshot_and_dated_sportsbook_inputs(self):
        at = stamp(AT)
        with self.connect() as db:
            self.ingest(db, fixture_page())
            _, original = native_book(db, at)
            self.assertEqual(
                native_trading.publish(db, {"novig": original}, at=at)["published"], 1
            )
            (saved,) = native_trading.dashboard(
                db, at=at, until=at + timedelta(hours=2), view="all"
            )["rows"]
            next_at = at + timedelta(seconds=4)
            replacement = dict(
                original,
                sequence=11,
                levels=[dict(price=".30", quantity="200000")],
                source_at=next_at.isoformat(),
                received_at=next_at.isoformat(),
            )
            self.assertEqual(
                native_trading.publish(db, {"novig": replacement}, at=next_at)[
                    "published"
                ],
                1,
            )

        exact = dict(
            market=saved["market_id"],
            pull=saved["pull_id"],
            offer=saved["id"],
            revision=saved["revision"],
        )
        url = "/game?" + urlencode(exact)
        app, _ = self.workspace()
        app.middlewares.append(compatibility_middleware())
        async with TestServer(app) as server, async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page(viewport={"width": 390, "height": 660})
            reads = []
            page.on("request", lambda request: reads.append(urlsplit(request.url).path))
            await page.goto(str(server.make_url(url)))
            assert urlsplit(page.url).path == "/data"
            current = parse_qs(urlsplit(page.url).query)
            assert {key: current.get(key) for key in exact} == {
                key: [value] for key, value in exact.items()
            }
            evidence = page.locator("#game-detail")
            await expect(
                evidence.get_by_role("heading", name="Orlando Magic -1.5")
            ).to_be_visible()
            await expect(evidence.locator(".price-math")).to_contain_text("50.00%")
            await evidence.get_by_text("Source records", exact=True).click()
            odds = evidence.locator(".data-odds-strip")
            await expect(odds.get_by_text("Novig", exact=True)).to_be_visible()
            await expect(odds.get_by_text("4.00x (+300)", exact=True)).to_be_visible()
            await expect(odds.get_by_text("-110", exact=True)).to_be_visible()
            await expect(odds.get_by_text("+100", exact=True)).to_be_visible()
            await expect(evidence).to_contain_text("via SportsGameOdds")
            await expect(evidence).to_contain_text(
                "Price time Nov 17, 2026, 2:59:00 PM ET"
            )
            await expect(evidence).to_contain_text(
                "Last checked Nov 17, 2026, 3:00:00 PM ET"
            )
            export = evidence.get_by_role("link", name="Export this exact observation")
            export_query = parse_qs(urlsplit(await export.get_attribute("href")).query)
            self.assertEqual(
                export_query,
                dict(
                    market_id=[exact["market"]],
                    pull_id=[exact["pull"]],
                    offer_id=[exact["offer"]],
                    revision=[exact["revision"]],
                ),
            )
            self.assertEqual(
                [path for path in reads if path.startswith("/api/research/")],
                ["/api/research/market-export"],
            )

            with self.connect() as db:
                db.execute(
                    "DELETE FROM native_trading_snapshot WHERE id=%s",
                    (exact["revision"],),
                )
            await page.reload()
            await expect(evidence.get_by_role("status")).to_contain_text(
                "no longer retained"
            )
            await expect(export).to_have_count(0)
            await browser.close()

    async def test_novig_oregon_state_reopens_exact_game_after_lease_expiry(self):
        data = fixture_page()
        event = data["data"][0]
        event.update(eventID="oregon-state", leagueID="NCAAB")
        event["teams"]["home"]["names"]["long"] = "Oregon State Beavers"
        event["teams"]["away"]["names"]["long"] = "Wisconsin-Milwaukee Panthers"
        for odd in event["odds"].values():
            odd["byBookmaker"]["novig"] = deepcopy(odd["byBookmaker"]["prophetx"])
        with self.connect() as db:
            self.ingest_linked(db, data)

        app, reads = self.workspace()
        async with TestServer(app) as server, async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page(viewport={"width": 390, "height": 520})
            filters = page.locator("#catalog-filters")
            game_reads = []

            def observe(response):
                target = urlsplit(response.url)
                if target.path == "/api/research/game":
                    game_reads.append((response.status, parse_qs(target.query)))

            page.on("response", observe)
            await page.goto(
                str(server.make_url("/data?view=captures&event_id=oregon-state"))
            )
            await expect(page.locator("#catalog-status")).to_have_text("0 markets")
            await page.goto(
                str(server.make_url("/data?view=history&event_id=oregon-state"))
            )
            apply = filters.get_by_role("button", name="Apply filters")
            await expect(page.locator("#catalog")).to_have_attribute(
                "aria-busy", "false"
            )
            await filters.get_by_text("More filters", exact=True).click()
            await filters.get_by_label("Venue or book").fill("novig")
            await filters.get_by_label("Game", exact=True).fill("Oregon State")
            path, applied = await _applied_catalog_filters(page, apply)
            assert path == "/api/research/games"
            assert applied["event_id"] == ["oregon-state"]
            assert applied["original_bookmaker_id"] == ["novig"]
            assert applied["search"] == ["Oregon State"]
            assert parse_qs(urlsplit(page.url).query).get("search") == ["Oregon State"]
            assert parse_qs(urlsplit(page.url).query).get("view") == ["history"]
            await expect(page.locator("#catalog-status")).to_have_text("1 game")
            open_game = page.get_by_role("link", name="Open game", exact=True)
            query = parse_qs(urlsplit(await open_game.get_attribute("href")).query)
            token, game_id = query["token"][0], query["game"][0]

            # The old Game request appended the form's default sort to a lease
            # opened without it. Prove the same mounted route rejects that pair.
            mismatched = await page.request.get(
                str(server.make_url("/api/research/game")),
                params={
                    "token": token,
                    "game_id": game_id,
                    "reference_scope": query["reference_scope"][0],
                    "original_bookmaker_id": "novig",
                    "event_id": "oregon-state",
                    "search": "Oregon State",
                    "sort": "ev_desc",
                },
            )
            assert mismatched.status == 422
            assert "filters changed" in (await mismatched.json())["error"]

            await open_game.scroll_into_view_if_needed()
            list_y = await page.evaluate("scrollY")
            assert list_y > 0
            await open_game.click()
            await expect(page.locator("#game-title")).to_contain_text("Oregon State")
            assert len(game_reads) == 1 and game_reads[0][0] == 200
            await page.get_by_role("button", name="Back to games").click()
            await expect(open_game).to_be_focused()
            assert abs(await page.evaluate("scrollY") - list_y) <= 1

            reads.frames[token]["expires"] = monotonic() - 1
            async with page.expect_response(
                lambda response: (
                    urlsplit(response.url).path == "/api/research/game" and response.ok
                )
            ):
                await open_game.click()
            await expect(page.locator("#game-title")).to_contain_text("Oregon State")
            await expect(page.locator("#game-content")).to_contain_text(
                "Received observations"
            )
            assert [status for status, _ in game_reads] == [200, 422, 200]
            for _, request in game_reads:
                assert request["game_id"] == [game_id]
                assert request["search"] == ["Oregon State"]
                assert request["original_bookmaker_id"] == ["novig"]
                assert "sort" not in request
            assert game_reads[-1][1]["token"] != [token]
            await page.get_by_role("button", name="Back to games").click()
            await expect(open_game).to_be_focused()
            assert abs(await page.evaluate("scrollY") - list_y) <= 1
            await expect(filters.get_by_label("Venue or book")).to_have_value("novig")
            await expect(filters.get_by_label("Game", exact=True)).to_have_value(
                "Oregon State"
            )

            unrelated = await page.request.get(
                str(server.make_url("/api/research/games")),
                params={"reference_scope": "all", "search": "Wisconsin"},
            )
            wrong_token = (await unrelated.json())["token"]
            bookmarked = {key: values[0] for key, values in query.items()}
            bookmarked["token"] = wrong_token
            async with page.expect_response(
                lambda response: (
                    urlsplit(response.url).path == "/api/research/games"
                    and response.status == 422
                )
            ):
                await page.goto(
                    str(server.make_url("/data")) + "?" + urlencode(bookmarked)
                )
            await expect(page.locator("#game-content")).to_be_visible()
            await expect(page.locator("#game-title")).to_contain_text("Oregon State")
            assert game_reads[-1][1]["game_id"] == [game_id]
            assert game_reads[-1][1]["token"] != [wrong_token]
            await browser.close()

    async def test_dashboard_names_and_exact_alternate_return_in_market_history(self):
        teams = {
            "sacramento": "Minnesota Timberwolves at Sacramento Kings",
            "chicago": "Minnesota Timberwolves at Chicago Bulls",
            "cleveland": "Miami Heat at Cleveland Cavaliers",
        }
        captured_offer = test_market_board_sql.captured_offer
        with self.connect() as db:
            for event_id, title in teams.items():
                pull = self.start(
                    db,
                    scope=dict(test_market_board_sql.SCOPE, eventIDs=event_id),
                    game=title,
                )

                def bind(item):
                    record = item["record"]
                    record["event"]["id"] = event_id
                    record["quote"]["source"]["native_event_id"] = event_id
                    if record["quote"]["venue"] == "kalshi":
                        record["comparison_source_metadata"]["acquisition"][
                            "attempt_id"
                        ] = "unproven-receipt"

                items = [captured_offer(family="moneyline")]
                if event_id == "cleveland":
                    items = [captured_offer(family="total", line="238.5", side="over")]
                    for venue, price in (
                        ("polymarket_us", "+177"),
                        ("novig", "+170"),
                        ("kalshi", "+159"),
                    ):
                        alternate = captured_offer(
                            family="total",
                            line="230.5",
                            side="under",
                            venue=venue,
                            main="alternate",
                        )
                        alternate["record"]["quote"]["original"]["value"] = price
                        items.append(alternate)
                    items.append(
                        captured_offer(
                            family="total",
                            line="230.5",
                            side="over",
                            venue="novig",
                            main="alternate",
                        )
                    )
                self.publish(
                    db, pull, *items, game=title, event_id=event_id, transform=bind
                )

        app, _ = self.workspace()
        async with TestServer(app) as server, async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page(
                viewport={"width": 390, "height": 650}, is_mobile=True, has_touch=True
            )
            filters = page.locator("#catalog-filters")
            apply = filters.get_by_role("button", name="Apply filters")
            for city in ("Sacramento", "Chicago"):
                await page.goto(
                    str(server.make_url("/data?view=captures&event_id=" + city.lower()))
                )
                await expect(page.locator("#catalog")).to_have_attribute(
                    "aria-busy", "false"
                )
                await filters.locator("#sport").select_option("NBA")
                await filters.locator("#family").select_option("moneyline")
                await filters.get_by_label("Game", exact=True).fill(
                    f"Minnesota at {city}"
                )
                path, applied = await _applied_catalog_filters(page, apply)
                assert path == "/api/research/markets"
                assert applied["event_id"] == [city.lower()]
                assert applied["sport"] == ["NBA"] and applied["family"] == [
                    "moneyline"
                ]
                assert applied["search"] == [f"Minnesota at {city}"]
                await expect(page.locator("#catalog-status")).to_have_text("1 market")
                await expect(page.locator("#catalog-rows")).to_contain_text(
                    teams[city.lower()]
                )
            await filters.get_by_label("Game", exact=True).fill("Chicago at Minnesota")
            await apply.click()
            await expect(page.locator("#catalog-status")).to_have_text("0 markets")

            await page.goto(
                str(server.make_url("/data?view=captures&event_id=cleveland"))
            )
            await filters.get_by_label("Game", exact=True).fill("Miami")
            await filters.locator("#family").select_option("total")
            await apply.click()
            await page.get_by_role("link", name="Offers & history").click()
            alternates = page.get_by_role("button", name="Alternates", exact=True)
            await alternates.click()
            detail = page.locator("#game-content")
            under = detail.locator("section").filter(
                has=page.get_by_role("heading", name="Under 230.5", exact=True)
            )
            await expect(under.locator("tbody tr")).to_have_count(2)
            for price in ("+177", "+170"):
                await expect(under).to_contain_text(price)
            await expect(under).to_contain_text("Available at capture")
            await expect(under).to_contain_text("Price time")
            await expect(under).not_to_contain_text("+159")
            await expect(
                detail.get_by_role("heading", name="Over 230.5", exact=True)
            ).to_be_visible()
            await expect(detail).to_contain_text(
                "Ungrouped · identity or receipt unverified"
            )
            await expect(detail).to_contain_text(
                "The exact quote receipt could not be verified"
            )

            price_row = under.get_by_role("row").filter(has_text="+177")
            inspect = price_row.get_by_role("button", name="Inspect")
            await inspect.scroll_into_view_if_needed()
            list_y = await page.evaluate("scrollY")
            assert list_y > 0
            await inspect.click()
            dialog = page.get_by_role("dialog")
            await expect(dialog).to_contain_text("Under 230.5")
            await dialog.get_by_text("Source records", exact=True).click()
            odds = dialog.locator(".data-odds-strip")
            await expect(odds.get_by_text("Polymarket", exact=True)).to_be_visible()
            await expect(odds.get_by_text("+177", exact=True)).to_be_visible()
            await expect(dialog).to_contain_text(
                "Executable size was not verified in this capture"
            )
            await dialog.get_by_role("button", name="Close").click()
            await expect(alternates).to_have_attribute("aria-pressed", "true")
            await expect(inspect).to_be_focused()
            assert abs(await page.evaluate("scrollY") - list_y) <= 1
            assert parse_qs(urlsplit(page.url).query).get("market_tab") == [
                "alternates"
            ]
            assert "offer" not in parse_qs(urlsplit(page.url).query)
            await page.reload()
            await expect(alternates).to_have_attribute("aria-pressed", "true")
            await expect(inspect).to_be_visible()

            bookmarked = parse_qs(urlsplit(page.url).query)
            bookmarked["market_tab"] = ["unknown-tab"]
            await page.goto(
                str(server.make_url("/data")) + "?" + urlencode(bookmarked, doseq=True)
            )
            await expect(
                page.get_by_role("button", name="Main offers")
            ).to_have_attribute("aria-pressed", "true")
            await browser.close()
