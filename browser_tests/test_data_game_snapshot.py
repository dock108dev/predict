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
from tests import test_research_catalog_sql
from tests.latest_board_fixture import SOCKET
from tests.pregame_fixture import PregameFixture, page as fixture_page


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class DataGameSnapshot(PregameFixture):
    ingest_linked = test_research_catalog_sql.ResearchCatalogSQL.ingest_linked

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
