"""Filtered Market history through the real catalog and disposable SQL."""

from copy import deepcopy
from time import monotonic
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from app.dashboard import research_api
from app.dashboard.request_guard import dashboard_guard
from browser_tests.test_pregame_current import ASSETS
from tests import test_market_board_sql, test_research_catalog_sql
from tests.latest_board_fixture import SOCKET
from tests.pregame_fixture import PregameFixture, page as fixture_page


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class DataGameSnapshot(PregameFixture):
    ingest_linked = test_research_catalog_sql.ResearchCatalogSQL.ingest_linked
    start = test_market_board_sql.MarketBoardSQL.start
    publish = test_market_board_sql.MarketBoardSQL.publish

    async def asyncSetUp(self):
        await super().asyncSetUp()
        with self.connect() as db:
            db.execute("TRUNCATE public.market_pull CASCADE")

    def workspace(self):
        reads = research_api.CatalogReads(self.connect)
        app = web.Application(middlewares=[dashboard_guard(None, logger=__name__)])

        async def data_page(_):
            return web.FileResponse(ASSETS / "data.html")

        async def asset(request):
            return web.FileResponse(ASSETS / request.match_info["name"])

        async def collection(_):
            return web.json_response({})

        app.router.add_get("/data", data_page)
        app.router.add_get("/view/current/{name}", asset)
        app.router.add_get("/api/workspace/collection", collection)
        with patch.object(research_api, "CatalogReads", return_value=reads):
            research_api.mount(app, campaigns_only=True)
        return app, reads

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
            await page.goto(str(server.make_url("/data")))
            await expect(page.locator("#catalog-status")).to_have_text("0 markets")
            await page.get_by_role("link", name="Market history").click()
            apply = filters.get_by_role("button", name="Apply filters")
            await expect(apply).to_be_enabled()
            await filters.get_by_label("Venue or book").fill("novig")
            await filters.get_by_label("Game", exact=True).fill("Oregon State")
            await apply.click()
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
            await page.goto(str(server.make_url("/data")))
            await page.get_by_role("link", name="Market history").click()
            filters = page.locator("#catalog-filters")
            apply = filters.get_by_role("button", name="Apply filters")
            await expect(apply).to_be_enabled()
            await filters.locator("#sport").select_option("NBA")
            await filters.locator("#family").select_option("moneyline")
            for city in ("Sacramento", "Chicago"):
                await filters.get_by_label("Game", exact=True).fill(
                    f"Minnesota at {city}"
                )
                await apply.click()
                await expect(page.locator("#catalog-status")).to_have_text("1 market")
                await expect(page.locator("#catalog-rows")).to_contain_text(
                    teams[city.lower()]
                )
            await filters.get_by_label("Game", exact=True).fill("Chicago at Minnesota")
            await apply.click()
            await expect(page.locator("#catalog-status")).to_have_text("0 markets")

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
            await expect(dialog).to_contain_text("Polymarket · +177")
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
            await browser.close()
