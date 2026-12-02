"""Filtered Market history through the real catalog and disposable SQL."""

from copy import deepcopy
from datetime import timedelta
from time import monotonic
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from app.dashboard import research_api
from app.dashboard.request_guard import dashboard_guard
from app.storage import native_trading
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
        url = "/data?" + urlencode(exact)
        app, _ = self.workspace()
        async with TestServer(app) as server, async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page(viewport={"width": 390, "height": 660})
            reads = []
            page.on("request", lambda request: reads.append(urlsplit(request.url).path))
            await page.goto(str(server.make_url(url)))
            evidence = page.locator("#game-detail")
            await expect(
                evidence.get_by_role("heading", name="Orlando Magic -1.5")
            ).to_be_visible()
            odds = evidence.locator(".data-odds-strip")
            await expect(odds.get_by_text("Novig", exact=True)).to_be_visible()
            await expect(odds.get_by_text("25% (+300)", exact=True)).to_be_visible()
            await expect(odds.get_by_text("-110", exact=True)).to_be_visible()
            await expect(odds.get_by_text("+100", exact=True)).to_be_visible()
            await expect(evidence).to_contain_text("via SportsGameOdds")
            await expect(evidence).to_contain_text("Price time Nov 17, 2:59 PM EST")
            await expect(evidence).to_contain_text("Received Nov 17, 3:00 PM EST")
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
            await page.goto(str(server.make_url("/data")))
            await expect(page.locator("#catalog-status")).to_have_text("0 markets")
            await page.get_by_role("link", name="Market history").click()
            apply = filters.get_by_role("button", name="Apply filters")
            await expect(page.locator("#catalog")).to_have_attribute(
                "aria-busy", "false"
            )
            await filters.get_by_text("More filters", exact=True).click()
            await filters.get_by_label("Venue or book").fill("novig")
            await filters.get_by_label("Game", exact=True).fill("Oregon State")
            path, applied = await _applied_catalog_filters(page, apply)
            assert path == "/api/research/games"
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
            await expect(page.locator("#catalog")).to_have_attribute(
                "aria-busy", "false"
            )
            await filters.locator("#sport").select_option("NBA")
            await filters.locator("#family").select_option("moneyline")
            for city in ("Sacramento", "Chicago"):
                await filters.get_by_label("Game", exact=True).fill(
                    f"Minnesota at {city}"
                )
                path, applied = await _applied_catalog_filters(page, apply)
                assert path == "/api/research/markets"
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
