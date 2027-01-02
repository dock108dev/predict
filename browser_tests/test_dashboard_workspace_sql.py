"""Dashboard and inspector journeys backed by disposable PostgreSQL."""

from datetime import datetime, timedelta, timezone
import re
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlparse

from browser_tests.dashboard_workspace_support import (
    INSPECTOR_DETAILS,
    market_coverage_url,
)
from tests.latest_board_fixture import LatestBoardFixture, SOCKET
from tests.pregame_fixture import PregameFixture


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class DashboardUpcoming(PregameFixture):
    async def test_thin_ask_keeps_price_model_and_custom_preview_separate(self):
        import json

        from aiohttp.test_utils import TestServer
        from playwright.async_api import async_playwright, expect

        from app.dashboard.workspace_app import create_app
        from app.storage import native_trading
        from tests.current_fixture import InjectedTestProvider
        from tests.pregame_fixture import page as sgo_page
        from tests.test_current_state import owner
        from tests.test_native_trading_sql import exchange_book

        await LatestBoardFixture.asyncSetUp(self)
        at = datetime.now(timezone.utc)
        schedule = json.loads(
            json.dumps(sgo_page())
            .replace("2026-11-17T19:59:00Z", (at - timedelta(minutes=1)).isoformat())
            .replace("2026-11-17T21:00:00Z", (at + timedelta(hours=1)).isoformat())
        )
        with self.connect() as db:
            with patch("tests.pregame_fixture.AT", at.isoformat()):
                self.ingest(db, schedule)
            books = {
                venue: exchange_book(db, at, venue, size="10")
                for venue in ("kalshi", "polymarket_us")
            }
            self.assertEqual(native_trading.publish(db, books, at=at)["published"], 2)
        self.at = at
        self.state.write(self.service)
        provider = InjectedTestProvider()
        provider.database_mode = True
        provider.status = lambda: {}
        with (
            patch("app.dashboard.research_api.connect", self.connect),
            patch("app.dashboard.workspace_collection.connect", self.connect),
        ):
            async with (
                TestServer(create_app(provider, owner())) as server,
                async_playwright() as playwright,
            ):
                browser = await playwright.chromium.launch()
                for width, venue in ((1360, "kalshi"), (390, "polymarket_us")):
                    tab = await browser.new_page(
                        viewport={"width": width, "height": 850}
                    )
                    await tab.goto(
                        str(
                            server.make_url(
                                f"/?board_sport=NBA&board_family=spread&board_venue={venue}"
                            )
                        )
                    )
                    row = tab.locator("#dashboard-rows tr[data-bet]")
                    await expect(row).to_contain_text("Thin at ask")
                    await expect(row).to_contain_text("10 contracts")
                    value = await row.locator(".dashboard-quoted-ev").inner_text()
                    self.assertIn("%", value)
                    await row.locator("[data-exact-quote]").click()
                    target = tab.locator(".dashboard-target")
                    await expect(target).to_contain_text("Required capital")
                    await expect(target).to_contain_text("10 contracts displayed")
                    await expect(target).to_contain_text("Thin at ask")
                    odds = tab.locator("#dashboard-odds-comparison")
                    await expect(odds).to_contain_text(value)
                    await expect(odds).to_contain_text("$25.00 net win")
                    await tab.locator("#dashboard-win-target").select_option("50")
                    await expect(target).to_contain_text("Custom preview")
                    await expect(odds).to_contain_text(value)
                    await expect(odds).to_contain_text("$25.00 net win")
                    await tab.get_by_text("Pricing calculation", exact=True).click()
                    inspector = tab.locator("#dashboard-pricing-evidence")
                    await expect(inspector).to_contain_text("Required contracts")
                    await expect(inspector).to_contain_text("Expected profit")
                    self.assertTrue(
                        await tab.evaluate(
                            "document.documentElement.scrollWidth <= window.innerWidth"
                        )
                    )
                    await tab.close()
                await browser.close()

    async def test_rest_recovery_requires_the_exact_committed_quote_in_markets_games_and_inspector(
        self,
    ):
        from copy import deepcopy
        from email.utils import format_datetime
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

        await LatestBoardFixture.asyncSetUp(self)
        at = datetime.now(timezone.utc)
        schedule = json.loads(
            json.dumps(sgo_page())
            .replace("2026-11-17T19:59:00Z", (at - timedelta(minutes=1)).isoformat())
            .replace("2026-11-17T21:00:00Z", (at + timedelta(hours=1)).isoformat())
        )
        with self.connect() as db:
            with patch("tests.pregame_fixture.AT", at.isoformat()):
                self.ingest(db, schedule)
            fee_mode.set_enabled(db, True)
            _, original = native_book(db, at)
        original.update(
            venue="kalshi",
            fee=dict(
                model="kalshi_direct_taker_order",
                coefficient=".07",
                schedule_revision="reviewed-fixture",
            ),
            payout_usd="1",
            price_bands=[[".01", ".99", ".01"]],
            quantity_increment="1",
        )
        record = original["_record"]
        record["event"]["provider"] = "kalshi"
        record["quote"]["venue"] = "kalshi"
        record["quote"]["source"]["provider"] = "kalshi"
        record["comparison_source_metadata"]["alternate"] = False
        original["contract"].update(expected(record))
        sequence = 9

        def publish(price, *, stale=False):
            nonlocal sequence
            sequence += 1
            received = datetime.now(timezone.utc)
            confirmed = received - timedelta(hours=2) if stale else received
            book = dict(
                deepcopy(original),
                source_at=confirmed.isoformat(),
                received_at=received.isoformat(),
                valid_until=(received + timedelta(minutes=1)).isoformat(),
                levels=[dict(price=price, quantity="200000")],
                sequence=sequence,
                receipts=[
                    dict(
                        status=200,
                        received_at=received.isoformat(),
                        headers={"date": format_datetime(confirmed, usegmt=True)},
                    )
                ],
            )
            with self.connect() as db:
                outcome = native_trading.publish(db, {"target": book}, at=received)
                self.assertEqual(outcome["published"], 1, outcome)
                return db.execute(
                    "SELECT payload->'row' AS row FROM native_trading_snapshot "
                    "ORDER BY created_at DESC LIMIT 1"
                ).fetchone()["row"]

        initial = publish(".25", stale=True)
        interruption = datetime.now(timezone.utc).isoformat()

        def feed(state, *, extra_lanes=None, **fields):
            self.at = datetime.now(timezone.utc)
            self.service.worker_health = dict(
                quote_lanes={
                    "kalshi_rest": dict(provider="kalshi", state=state, **fields),
                    **(extra_lanes or {}),
                }
            )
            self.state.write(self.service)

        def exact(row):
            return json.dumps(
                [row[key] for key in ("market_id", "pull_id", "id", "revision")],
                separators=(",", ":"),
            )

        feed("quiet")
        provider = InjectedTestProvider()
        provider.database_mode = True
        provider.status = lambda: {}
        with (
            patch("app.dashboard.research_api.connect", self.connect),
            patch("app.dashboard.workspace_collection.connect", self.connect),
        ):
            async with (
                TestServer(create_app(provider, owner())) as server,
                async_playwright() as playwright,
            ):
                browser = await playwright.chromium.launch()
                tab = await browser.new_page(viewport={"width": 1360, "height": 850})
                await tab.add_init_script("""window.setDashboardHidden = hidden => {
                    Object.defineProperty(document, 'hidden', {configurable: true, value: hidden});
                    document.dispatchEvent(new Event('visibilitychange'));
                };""")
                await tab.goto(
                    str(
                        server.make_url(
                            "/?board_sport=NBA&board_family=spread&board_venue=kalshi"
                        )
                    )
                )
                row = tab.locator("#dashboard-rows tr[data-bet]")
                offer = row.locator("[data-exact-quote]")
                current_quote = tab.locator("#dashboard-inspector-content")
                banner = tab.locator("#dashboard-quote-feeds")
                await expect(offer).to_have_attribute(
                    "data-exact-quote", exact(initial)
                )
                await expect(row).to_contain_text("25¢")
                await expect(row).not_to_contain_text("Last known price")
                await offer.click()
                await expect(current_quote).to_have_attribute(
                    "data-current-exact", exact(initial)
                )
                await tab.locator("#dashboard-back").click()

                retry = {
                    "reason": "provider_retry_after",
                    "next_due_at": (at + timedelta(minutes=1)).isoformat(),
                    "last_committed_confirmation_at": initial["times"]["confirmed_at"],
                }
                current = datetime.now(timezone.utc)
                feed(
                    "waiting",
                    **retry,
                    extra_lanes={
                        "polymarket_us_rest": dict(
                            provider="polymarket_us", state="waiting", **retry
                        ),
                        "sportsgameodds": dict(
                            provider="sportsgameodds",
                            state="quiet",
                            last_committed_confirmation_at=current.isoformat(),
                            next_due_at=(current + timedelta(minutes=2)).isoformat(),
                            next_working_due_at=(
                                current - timedelta(minutes=26)
                            ).isoformat(),
                        ),
                    },
                )
                collection = tab.locator(".workspace-collection")
                await collection.locator("summary").click()
                diagnostics = collection.locator(".workspace-quote-feeds")
                await expect(diagnostics).to_contain_text(
                    "Polymarket US REST", timeout=7000
                )
                await expect(diagnostics).to_contain_text(
                    "Waiting for the provider’s retry window", timeout=7000
                )
                await expect(diagnostics).to_contain_text("Next check")
                await expect(diagnostics).to_contain_text(
                    re.compile(
                        r"Scheduled · Last confirmed .* · Next scheduled check .* · Oldest game refresh due since"
                    )
                )
                await expect(banner).to_be_hidden()
                await expect(offer).to_have_attribute(
                    "data-exact-quote", exact(initial)
                )
                await collection.locator("summary").click()

                feed(
                    "recovering",
                    stage="transport",
                    interrupted_through=interruption,
                    last_committed_confirmation_at=initial["times"]["confirmed_at"],
                )
                await expect(banner).to_contain_text(
                    "Kalshi REST · Recovering · Provider response", timeout=7000
                )
                await expect(banner).to_contain_text("Last confirmed")
                await expect(row).to_contain_text("Last known price")
                await expect(row).to_contain_text("Saved EV")
                await expect(row.locator(".relative-age")).to_have_attribute(
                    "data-age-at", initial["times"]["confirmed_at"]
                )
                await tab.set_viewport_size({"width": 390, "height": 850})
                feed("waiting", interrupted_through=interruption, **retry)
                await expect(banner).to_contain_text(
                    "Waiting for the provider’s retry window", timeout=7000
                )
                await offer.click()
                await expect(
                    tab.locator("#dashboard-inspector-status")
                ).to_contain_text("Last known price")
                await expect(tab.get_by_role("dialog")).to_contain_text(
                    "Current size unavailable for the last known price."
                )
                await tab.locator(INSPECTOR_DETAILS).click()
                await expect(
                    tab.get_by_role("link", name="View market history")
                ).to_have_attribute("href", re.compile(initial["revision"]))
                await tab.locator("#dashboard-back").click()

                game = await browser.new_page(viewport={"width": 390, "height": 850})
                await game.goto(
                    str(
                        server.make_url(
                            "/games?"
                            + urlencode(
                                dict(upcoming_game=schedule["data"][0]["eventID"])
                            )
                        )
                    )
                )
                await expect(
                    game.locator(f'[data-offer-revision="{initial["revision"]}"]').first
                ).to_contain_text("Last known price")

                await tab.evaluate("setDashboardHidden(true)")
                # A different offer's newer confirmation can restore the lane whilst this quote stays last known.
                feed(
                    "receiving",
                    last_committed_confirmation_at=datetime.now(
                        timezone.utc
                    ).isoformat(),
                )
                await tab.evaluate("setDashboardHidden(false)")
                await expect(banner).to_be_hidden()
                await expect(row).to_contain_text("Last known price")

                confirmed = publish(".25")
                await expect(offer).to_have_attribute(
                    "data-exact-quote", exact(confirmed), timeout=10000
                )
                await expect(row).to_contain_text("25¢")
                await expect(row).not_to_contain_text("Last known price")
                await offer.click()
                await expect(current_quote).to_have_attribute(
                    "data-current-exact", exact(confirmed)
                )

                repaired = publish(".32")
                await expect(offer).to_have_attribute(
                    "data-exact-quote", exact(repaired), timeout=10000
                )
                await expect(row).to_contain_text("32¢")
                await expect(row).not_to_contain_text("Last known price")
                await expect(current_quote).to_have_attribute(
                    "data-current-exact", exact(repaired)
                )

                same = game.locator(
                    f'[data-offer-revision="{repaired["revision"]}"]'
                ).first
                await expect(same).to_be_visible(timeout=12000)
                await expect(same).to_contain_text("Kalshi")
                await expect(same).not_to_contain_text("Last known price")
                await browser.close()

    async def test_default_keeps_negative_unranked_and_schedule_only_games(self):
        from copy import deepcopy
        import json

        from aiohttp.test_utils import TestServer
        from playwright.async_api import async_playwright, expect

        from app.collection.native_trading_identity import (
            expected,
            native_event,
            record,
        )
        from app.comparison import fee_mode
        from app.dashboard.workspace_app import create_app
        from app.storage import native_trading
        from tests.current_fixture import InjectedTestProvider
        from tests.pregame_fixture import page as sgo_page
        from tests.test_current_state import owner
        from tests.test_liquidity_execution import admitted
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
            observed_depth = observed.locator('td[data-label="Observed size"]')
            await expect(observed_depth).to_contain_text("$500.00")
            await expect(observed_depth).to_contain_text("200,000 contracts at 25¢")
            observed_price = await observed.locator(
                'td[data-label="Posted odds"]'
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
            # The partial $10 discovery fill cannot supply a $25 comparison.
            await expect(thin.locator('td[data-label="Recorded EV"]')).to_contain_text(
                "EV unavailable"
            )
            thin_depth = thin.locator('td[data-label="Observed size"]')
            await expect(thin_depth).to_contain_text("$10.00")
            await expect(thin_depth).to_contain_text("4,000 contracts at 25¢")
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
            self.assertEqual(outside["eligibility_reason"], "odds_outside_range")
            self.assertIsNone(outside["calculation"]["net_ev_percent"])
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
            pending_labels = []

            async def observe_pending(route):
                pending_labels.append(
                    await tab.locator(
                        "#dashboard-odds-comparison dt"
                    ).first.inner_text()
                )
                await route.continue_()

            await tab.route(
                "**/api/research/dashboard-liquidity", observe_pending, times=1
            )
            await quiet.get_by_role("button", name=re.compile("View details")).click()
            dialog = tab.get_by_role("dialog")
            await dialog.locator(INSPECTOR_DETAILS).click()
            await expect(dialog.get_by_role("link", name="T−10 trail")).to_have_count(0)
            # Wait for the inspector's sizing response. The initial frame is
            # drawn directly from the board before the independent read lands.
            target = dialog.locator("#dashboard-inspector-content")
            await expect(target).to_contain_text(
                "Novig Production confirmation unavailable"
            )
            self.assertEqual(pending_labels, ["Venue ask"])
            await expect(target).not_to_contain_text("total displayed")
            odds = dialog.locator("#dashboard-odds-comparison")
            await expect(odds).to_contain_text("Venue ask")
            await expect(odds).to_contain_text("+300")
            await expect(odds.get_by_text("Saved ask")).to_have_count(0)
            await dialog.get_by_role("button", name="Close").click()
            games = tab.get_by_role(
                "region", name="Scheduled games without venue offers"
            )
            await expect(games.get_by_role("listitem")).to_have_count(1)
            await expect(games).to_contain_text("Schedule Only at Orlando Magic")
            await expect(
                games.get_by_role("link", name="Schedule Only at Orlando Magic")
            ).to_have_attribute(
                "href",
                re.compile(
                    r"^/games\?upcoming_game=Schedule-Only&upcoming_start=.*&sport=NBA$"
                ),
            )
            await tab.clock.fast_forward(15_000)
            await expect(observed.locator('td[data-label="Posted odds"]')).to_have_text(
                observed_price
            )
            await expect(observed_depth).to_contain_text("$500.00")
            await expect(observed_depth).to_contain_text("200,000 contracts at 25¢")
            await expect(observed).to_contain_text("-20.00%")
            await expect(thin.locator('td[data-label="Fair odds"]')).to_contain_text(
                "+300"
            )
            await expect(thin_depth).to_contain_text("$10.00")
            await expect(thin_depth).to_contain_text("4,000 contracts at 25¢")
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
            ).to_have_count(3)
            nfl_at = datetime.now(timezone.utc)
            kickoff = nfl_at + timedelta(hours=1)
            event = native_event(
                "novig",
                "nfl-ranked",
                "NFL",
                kickoff,
                {"home": "NFL:DEN", "away": "NFL:SEA"},
                {"home": "Denver Broncos", "away": "Seattle Seahawks"},
                proof={"fixture": "exact team roles"},
            )
            selected = record(
                "novig",
                event,
                "nfl-ranked-spread",
                "home",
                "buy",
                "spread",
                "home",
                "-1.5",
                settlement={},
                main=True,
            )
            nfl_book = dict(
                admitted((".25", 20000), league="NFL", line="-1.5"),
                event_id=event["id"],
                market_id="nfl-ranked-spread",
                outcome_id="home",
                opposite_outcome_id="away",
                native_side="buy",
                _record=selected,
                sequence=1,
                source_at=nfl_at.isoformat(),
                received_at=nfl_at.isoformat(),
                valid_until=kickoff.isoformat(),
            )
            nfl_book["contract"].update(expected(selected))
            fair = dict(probability=".275", fair_odds="+264", book="pinnacle")
            with (
                self.connect() as db,
                patch(
                    "app.storage.native_trading.reference",
                    return_value=(fair, kickoff, None),
                ),
            ):
                assert (
                    native_trading.publish(db, {"nfl": nfl_book}, at=nfl_at)[
                        "published"
                    ]
                    == 1
                )
            await tab.goto(
                str(
                    server.make_url(
                        "/?board_sport=NFL&board_family=spread&board_view=ranked"
                    )
                )
            )
            nfl = (
                tab.get_by_role("table", name="Ranked EV")
                .locator("tbody tr")
                .filter(has_text="Denver Broncos -1.5")
            )
            await expect(nfl.locator(".dashboard-quoted-ev")).to_contain_text("+10.00%")
            await browser.close()


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class DashboardInspectorBooks(PregameFixture):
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
                    const surface = 'arrival', attribute = 'exactQuote';
                    for (const item of document.querySelectorAll('#dashboard-new-list button[data-exact-quote]')) {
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
                    offer = row.locator(".dashboard-bet")
                    initial_exact = json.dumps(
                        [
                            initial[key]
                            for key in ("market_id", "pull_id", "id", "revision")
                        ],
                        separators=(",", ":"),
                    )
                    await expect(offer).to_have_attribute(
                        "data-exact-quote", initial_exact
                    )
                    await fast.wait_for_function(
                        "() => dashboardNotices.some(notice => notice.ready)"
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
                        "exact => dashboardPaints.some(frame => frame.exact === exact)",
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
                    await arrival.click()
                    current_quote = fast.locator("#dashboard-inspector-content")
                    await expect(current_quote).to_have_attribute(
                        "data-current-exact", exact
                    )
                    publish(None, 5, 12)
                    await expect(current_quote).to_contain_text(
                        "No liquidity at this price."
                    )
                    await expect(arrival).to_have_count(0)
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

    async def test_ranked_inspector_refreshes_committed_depth_on_desktop(self):
        await self.verify_inspector(width=1360, view="ranked")

    async def test_fresh_inspector_refreshes_and_returns_from_history_on_phone(self):
        await self.verify_inspector(width=390, view="fresh")

    async def verify_inspector(self, *, width, view):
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
        detail_requests = []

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
                    detail_requests.append(body)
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
                row = button.locator("xpath=ancestor::tr")
                await button.click()
                current = tab.locator("#dashboard-inspector-content")
                await expect(current).to_have_attribute(
                    "data-current-exact", re.compile(initial["revision"])
                )
                await expect(current).to_contain_text("$25.00 total displayed")
                thin_posted = publish([(".25", "8000"), (".30", "50000")])
                await expect(current).to_have_attribute(
                    "data-current-exact", re.compile(thin_posted["revision"])
                )
                await expect(current).to_contain_text("$20.00 total displayed")
                if view == "ranked":
                    await expect(row).to_contain_text("$20.00 available")
                    await expect(row).not_to_contain_text("$170.00 available")
                await tab.locator("#dashboard-back").click()
                closed_count = len(detail_requests)
                assert closed_count > 0
                initial = publish([(".25", "10000"), (".30", "300000")])
                identity.update(
                    pull_id=initial["pull_id"], revision=initial["revision"]
                )
                await expect(button).to_have_attribute(
                    "data-exact-quote", re.compile(initial["revision"])
                )
                assert len(detail_requests) == closed_count
                assert not any(
                    "follow" in body or "follow_anchor" in body
                    for body in detail_requests
                )
                amount_requests.clear()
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
                odds_details = references.get_by_text("Fair odds", exact=True)
                await odds_details.click()
                selected = references.locator(".pair-candidate").filter(
                    has_text="Selected"
                )
                await expect(selected).to_contain_text(sportsbook["price_american"])
                await selected.get_by_text("Quote times · UTC").click()
                selected_book = selected.locator("details")
                await expect(selected_book).to_have_attribute("open", "")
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
                # The ask clears discovery, but cannot cover the modeled stake.
                # Keep following the exact instrument in the open drawer.
                thin = publish([(".4", "2000")], ttl=8)
                await expect(result).to_contain_text("$8.00", timeout=5500)
                await expect(selected_book).to_have_attribute("open", "")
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
                    await expect(row).to_contain_text("Thin at the modeled stake")
                    await expect(row).to_contain_text("$8.00 available")
                    await expect(button).to_have_attribute(
                        "data-exact-quote", re.compile(thin["revision"])
                    )
                assert any(
                    packet["result"].get("preview_offer", {}).get("revision")
                    == thin["revision"]
                    for packet in previews
                )
                await expect(result).to_contain_text("$8.00")
                if view == "ranked":
                    below = publish([(".4", "200")])
                    await expect(row).to_contain_text("Below minimum size")
                    await expect(row).to_contain_text("$0.80 available")
                    await expect(button).to_have_attribute(
                        "data-exact-quote", re.compile(below["revision"])
                    )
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
                # The requested budget remains in the details while the
                # separate sizing preview is still unavailable.
                await expect(
                    result.locator(".dashboard-amount-result-status")
                ).to_contain_text("$100.00 of $100.00 modeled", timeout=7500)
                await expect(budget).to_have_value("100")
                assert any(
                    packet["result"].get("preview_offer", {}).get("revision")
                    == repaired["revision"]
                    and packet["result"]["liquidity"]["intended_stake_usd"] == "100"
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
                async with tab.expect_download() as opened_download:
                    await dialog.get_by_role(
                        "link", name="Export original quote"
                    ).click()
                exported = json.loads(
                    (await (await opened_download.value).path()).read_bytes()
                )
                assert exported["native_offer"] == opening_native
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
                    await button.click()
                    odds = dialog.locator("#dashboard-odds-comparison")
                    await expect(odds).to_contain_text("2.08x (+108)")
                    await dialog.locator(INSPECTOR_DETAILS).click()
                    original_link = dialog.get_by_role(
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
                    publish([], reason="native_market_withdrawn")
                    await expect(current).to_contain_text("Quote withdrawn")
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
                    restored = publish([(".55", "45000")], source_time=True)
                    await expect(current).to_have_attribute(
                        "data-current-exact", re.compile(restored["revision"])
                    )
                    await expect(odds).to_contain_text("1.82x (-122)")
                    await expect(current).to_contain_text("-9.09%")
                    await dialog.get_by_text(
                        "Originally opened quote", exact=True
                    ).click()
                    await expect(
                        dialog.locator(".dashboard-facts").filter(
                            has_text="Saved venue price"
                        )
                    ).to_contain_text("2.08x (+108)")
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
                    ).to_have_text(
                        "1 market with a confirmed price"
                        if venue == "novig"
                        else "1 market with a stored price"
                    )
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
