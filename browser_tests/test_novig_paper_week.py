"""Exercise the installed paper week and disarmed preview as the owner."""

import os
from datetime import timedelta
from functools import partial
from unittest import skipUnless
from unittest.mock import patch

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from app.dashboard.workspace_app import create_app
from app.research import (
    experiment,
    novig_week_report,
    paper_board,
    paper_campaigns,
    paper_price_audit,
)
from app.storage import database_roles
from app.storage.store import connect, stamp
from tests.current_fixture import InjectedTestProvider
from tests.latest_board_fixture import LatestBoardFixture, SOCKET
from tests.test_current_state import owner
from tests.test_paper_first_decision_wave_sql import WaveFixture, seed_dashboard_wave
from tests.test_paper_price_audit import PNG

BASE = "/api/research/workspace"


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class NovigWeekReportBrowser(WaveFixture):
    async def test_week_report_reuses_one_capture_at_two_sizes_and_preserves_pending_grades(
        self,
    ):
        from tempfile import TemporaryDirectory
        from app.research import novig_paper_automation
        from tests.novig_paper_fixture import PaperVenue, setup_campaign

        venue = PaperVenue(self.enterContext(TemporaryDirectory()))
        with self.connect() as db:
            database_roles.enable(db)
            setup_campaign(db, experiment.utc())
            week = paper_campaigns.novig_week_status(db)
            with patch.dict(os.environ, venue.env):
                novig_paper_automation.change_control(db, "activate")
            at = experiment.utc()
            seed_dashboard_wave(
                self,
                db,
                at,
                at - timedelta(seconds=1),
                quotes=[("report-ask", ".30", "4200")],
                main_spread="report-ask",
                selected_bid=".28",
                production=True,
            )
            self.assertEqual(paper_board.publish(db), 3)
            (row,) = paper_price_audit.pending(db, "sportsbook", baseline=True)
            quote = row["payload"]
            reference = quote["reference"]
            captured = stamp(quote["observed_at"])
            observation = dict(
                status="observed",
                book=reference["book"],
                event_id=reference["event_id"],
                family=quote["market"]["family"],
                period=quote["market"]["period"],
                captured_at=captured.isoformat(),
                kickoff_at=quote["source_start_at"],
                screenshot_content_type="image/png",
                prices=[
                    {key: price[key] for key in ("side", "line", "price_american")}
                    for price in reference["prices"]
                ],
            )
            direct = paper_price_audit.compare_sportsbook(
                quote, observation, tolerance_seconds=30
            )
            self.assertEqual(direct["status"], "paired")
            paper_price_audit.save_stage(db, "sportsbook", row, captured, direct, PNG)

        provider = InjectedTestProvider()
        provider.status = lambda: {}
        real_read = novig_week_report.read
        clock = None
        async with (
            TestServer(create_app(provider, owner())) as server,
            async_playwright() as runtime,
        ):
            browser = await runtime.chromium.launch(
                executable_path=os.getenv("PREDICT_CI_CHROMIUM")
            )
            page = await browser.new_page()
            url = str(server.make_url("/experiments?view=novig-week"))
            with (
                patch.dict(
                    os.environ,
                    PREDICT_DB_ROLE=database_roles.WEB,
                    PREDICT_DB_SOCKET=SOCKET,
                ),
                patch(
                    "app.dashboard.research_workspace_api.connect",
                    side_effect=partial(connect, self.name),
                ),
                patch.object(
                    novig_week_report,
                    "read",
                    side_effect=lambda db, export=False, campaign_id=None: real_read(
                        db, export=export, at=clock, campaign_id=campaign_id
                    ),
                ),
            ):
                for width in (390, 1360):
                    await page.set_viewport_size({"width": width, "height": 844})
                    await page.goto(url)
                    await expect(
                        page.get_by_role("heading", name="Week report")
                    ).to_be_visible()
                    await expect(
                        page.get_by_text("Week to date", exact=True)
                    ).to_be_visible()
                    await expect(
                        page.get_by_text("Shared Win $25 capture")
                    ).to_be_visible()
                    tables = page.locator(".novig-week-report .catalog-scroll")
                    await expect(tables).to_have_count(3)
                    self.assertTrue(
                        await tables.evaluate_all(
                            "tables => tables.every(table => table.scrollWidth <= table.clientWidth + 1)"
                        )
                    )
                    links = page.get_by_role("link", name="Saved capture")
                    await expect(links).to_have_count(2)
                    screenshot = await links.first.get_attribute("href")
                    await expect(links.last).to_have_attribute("href", screenshot)
                    saved = await page.request.get(str(server.make_url(screenshot)))
                    self.assertEqual(await saved.body(), PNG)
                    href = await page.get_by_role(
                        "link", name="Export report and original inputs"
                    ).get_attribute("href")
                    response = await page.request.get(str(server.make_url(href)))
                    self.assertTrue(response.ok)
                    self.assertIn("attachment", response.headers["content-disposition"])
                    report = await response.json()
                    self.assertEqual(report["signed_paper"]["waiting"], 1)
                    self.assertEqual(
                        report["drift"]["reference"]["unique_direct_captures"], 1
                    )
                    self.assertEqual(
                        report["drift"]["reference"]["exact_variant_comparisons"], 2
                    )
                    self.assertEqual(report["window"]["decision_complete_games"], 1)
                    self.assertEqual(
                        report["variants"]["win_25"]["financial"]["pending_trades"], 1
                    )
                    self.assertEqual(
                        report["variants"]["win_5"]["financial"]["pending_trades"], 1
                    )
                    (capture,) = report["evidence"]["direct_captures"].values()
                    self.assertEqual(capture["prices"], observation["prices"])
                clock = stamp(week["expires_at"])
                await page.reload()
                await expect(
                    page.get_by_text("Decision window ended", exact=True)
                ).to_be_visible()
                await expect(page.get_by_text("Shared Win $25 capture")).to_be_visible()
                clock = None
                restart_path = str(server.make_url(BASE + "/novig-week/restart"))
                origin = {"Origin": str(server.make_url("/")).rstrip("/")}
                restart = await page.request.post(
                    restart_path, data={"campaign": week["id"]}, headers=origin
                )
                self.assertTrue(restart.ok, await restart.text())
                fresh = await restart.json()
                self.assertNotEqual(fresh["id"], week["id"])
                self.assertEqual(fresh["expires_at"], week["expires_at"])
                repeat = await page.request.post(
                    restart_path, data={"campaign": week["id"]}, headers=origin
                )
                self.assertEqual((await repeat.json())["id"], fresh["id"])
                await page.reload()
                await expect(
                    page.get_by_text("Week to date", exact=True)
                ).to_be_visible()
                await expect(
                    page.get_by_role("heading", name="Signed Novig Paper orders")
                ).to_be_visible()
                fresh_export = await page.get_by_role(
                    "link", name="Export report and original inputs"
                ).get_attribute("href")
                report = await (
                    await page.request.get(str(server.make_url(fresh_export)))
                ).json()
                self.assertEqual(report["campaign_id"], fresh["id"])
                self.assertEqual(report["evidence"]["decisions"], [])
                self.assertTrue(
                    all(total == 0 for total in report["signed_paper"].values())
                )
                await page.get_by_role("link", name="Previous Paper run").click()
                await expect(page.get_by_text("Shared Win $25 capture")).to_be_visible()
                old_export = await page.get_by_role(
                    "link", name="Export report and original inputs"
                ).get_attribute("href")
                retained = await (
                    await page.request.get(str(server.make_url(old_export)))
                ).json()
                self.assertEqual(retained["campaign_id"], week["id"])
                self.assertEqual(retained["signed_paper"]["waiting"], 0)
                self.assertEqual(retained["signed_paper"]["skipped"], 1)
                self.assertEqual(
                    retained["variants"]["win_25"]["financial"]["pending_trades"], 1
                )
                self.assertEqual(
                    retained["drift"]["reference"]["unique_direct_captures"], 1
                )
                for width in (390, 1360):
                    await page.set_viewport_size({"width": width, "height": 844})
                    await page.goto(
                        str(
                            server.make_url(
                                f"/experiments?campaign={week['id']}&view=games"
                            )
                        )
                    )
                    skipped = page.locator('[data-novig-paper-status="skipped"]')
                    await expect(skipped).to_contain_text(
                        "The campaign ended before this order was submitted."
                    )
                    link = await skipped.get_by_role(
                        "link", name="Export Paper evidence"
                    ).get_attribute("href")
                    detail = await (
                        await page.request.get(str(server.make_url(link)))
                    ).json()
                    self.assertEqual(detail["reason"], "paper_campaign_retired")
                    self.assertIsNone(detail["dispatched_at"])
                    self.assertEqual(detail["events"], [])
                    self.assertTrue(
                        await page.evaluate(
                            "document.documentElement.scrollWidth <= innerWidth"
                        )
                    )
                self.assertEqual(venue.posts, [])
            await browser.close()


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class NovigPaperWeekBrowser(LatestBoardFixture):
    async def test_trade_detail_reopens_frozen_price_audit(self):
        with self.connect() as db:
            database_roles.enable(db)
            at = experiment.utc()
            target = at - timedelta(seconds=1)
            db.execute(
                "UPDATE public.paper_first_decision_epoch SET board_active_at=%s",
                (target,),
            )
            seed_dashboard_wave(
                self,
                db,
                at,
                target,
                quotes=[("main", ".30", "4200")],
                main_spread="main",
                selected_bid=".28",
                production=True,
            )
            campaign = paper_campaigns.activate_novig_week(db)["id"]
            self.assertEqual(paper_board.publish(db), 3)
            row = next(
                row
                for row in paper_price_audit.pending(db, "dispatch")
                if row["campaign_id"] == campaign
            )
            submission = paper_price_audit.observe_submission(
                db, row["payload"], at=experiment.utc()
            )
            self.assertEqual(submission["status"], "qualifies")
            paper_price_audit.save_stage(
                db, "dispatch", row, stamp(submission["captured_at"]), submission
            )
            db.execute("DELETE FROM public.native_trading_offer")
        provider = InjectedTestProvider()
        provider.status = lambda: {}
        async with (
            TestServer(create_app(provider, owner())) as server,
            async_playwright() as runtime,
        ):
            browser = await runtime.chromium.launch(
                executable_path=os.getenv("PREDICT_CI_CHROMIUM")
            )
            page = await browser.new_page(viewport={"width": 390, "height": 844})
            with (
                patch.dict(
                    os.environ,
                    PREDICT_DB_ROLE=database_roles.WEB,
                    PREDICT_DB_SOCKET=SOCKET,
                ),
                patch(
                    "app.dashboard.research_workspace_api.connect",
                    side_effect=partial(connect, self.name),
                ),
            ):
                await page.goto(
                    str(
                        server.make_url(f"/experiments?campaign={campaign}&view=ledger")
                    )
                )
                for width in (390, 1280):
                    await page.set_viewport_size({"width": width, "height": 844})
                    await expect(
                        page.locator(".experiment-paper-tickets").get_by_text(
                            "3.33x (+233)", exact=True
                        )
                    ).to_be_visible()
                    await page.get_by_text("View math", exact=True).click()
                    await expect(
                        page.locator(".price-math-metrics dd").first
                    ).to_contain_text("3.33x (+233)")
                    await page.get_by_text("Price audit", exact=True).click()
                    audit = page.locator(".experiment-price-audit")
                    await expect(
                        audit.get_by_role("heading", name="Decision quote")
                    ).to_be_visible()
                    await expect(
                        audit.get_by_text("3.33x (30¢)", exact=True)
                    ).to_have_count(4)
                    await expect(
                        audit.get_by_text("Approved limit", exact=True)
                    ).to_be_visible()
                    await expect(
                        audit.get_by_text("Effective price with fees", exact=True)
                    ).to_be_visible()
                    await expect(
                        audit.get_by_text("Simulated fill", exact=True)
                    ).to_be_visible()
                    await expect(
                        audit.locator('td[data-label="Signed spread"]')
                    ).to_have_text(["-1.5", "+1.5"])
                    await page.reload()
            await browser.close()

    async def test_owner_activates_and_reopens_disarmed_configuration(self):
        with self.connect() as db:
            database_roles.enable(db)
        provider = InjectedTestProvider()
        provider.status = lambda: {}
        async with (
            TestServer(create_app(provider, owner())) as server,
            async_playwright() as runtime,
        ):
            browser = await runtime.chromium.launch(
                executable_path=os.getenv("PREDICT_CI_CHROMIUM")
            )
            week_api = str(server.make_url(BASE + "/novig-week"))
            owner_origin = {"Origin": str(server.make_url("/")).rstrip("/")}
            with (
                patch.dict(
                    os.environ,
                    PREDICT_DB_ROLE=database_roles.WEB,
                    PREDICT_DB_SOCKET=SOCKET,
                ),
                patch(
                    "app.dashboard.research_workspace_api.connect",
                    side_effect=partial(connect, self.name),
                ),
            ):
                for width in (390, 1360):
                    page = await browser.new_page(
                        viewport={"width": width, "height": 844}
                    )
                    page.set_default_timeout(7000)
                    await page.goto(str(server.make_url("/experiments")))
                    await page.get_by_role("link", name="Novig paper week").click()
                    if width == 390:
                        await page.get_by_role(
                            "button", name="Start paper week"
                        ).click()
                        await expect(
                            page.get_by_text("Taking paper decisions")
                        ).to_be_visible()
                        value = await (await page.request.get(week_api)).json()
                        campaign = value["id"]
                        self.assertEqual(value["venue_policy"]["allow"], ["novig"])
                        self.assertEqual(
                            (
                                stamp(value["expires_at"])
                                - stamp(value["activation_at"])
                            ).total_seconds(),
                            168 * 3600,
                        )
                        self.assertEqual(len(value["variants"]), 3)
                        retry = await (
                            await page.request.post(
                                week_api, data={}, headers=owner_origin
                            )
                        ).json()
                        self.assertEqual(value, retry)
                        with self.connect() as db:
                            paper_board.publish(db)
                        await page.get_by_role("button", name="Refresh status").click()
                    await expect(
                        page.get_by_text("No eligible games right now")
                    ).to_be_visible()
                    await expect(
                        page.get_by_text("Win $5 comparison", exact=True)
                    ).to_be_visible()
                    await page.get_by_role("link", name="Convert to live").click()
                    await expect(page.get_by_text("Approve each order")).to_be_visible()
                    for label in (
                        "Budget per order",
                        "Budget per game",
                        "Open exposure budget",
                        "Daily loss limit",
                    ):
                        await expect(page.get_by_label(label)).to_have_value("")
                    if width == 390:
                        await page.get_by_role(
                            "button", name="Save disarmed configuration"
                        ).click()
                        await expect(
                            page.get_by_text("Disarmed · version 1")
                        ).to_be_visible()
                        await page.get_by_role(
                            "button", name="Verify with mock"
                        ).click()
                    await expect(page.get_by_text("Mock verification")).to_be_visible()
                    await expect(page.get_by_text("filled", exact=True)).to_be_visible()
                    route = str(
                        server.make_url(BASE + f"/campaigns/{campaign}/convert-to-live")
                    )
                    refused = await page.request.post(
                        route, data={"action": "activate_live"}, headers=owner_origin
                    )
                    self.assertEqual(refused.status, 422)
                    paper_controls = page.get_by_role(
                        "link", name="View Paper controls"
                    )
                    admin_url = "/admin?section=operations#execution"
                    await expect(paper_controls).to_have_attribute("href", admin_url)
                    await paper_controls.click()
                    await expect(page).to_have_url(str(server.make_url(admin_url)))
                    settings = page.locator("#execution")
                    await expect(
                        settings.get_by_text("Disarmed", exact=True)
                    ).to_be_visible()
                    saved = settings.get_by_role("link", name="Disarmed", exact=False)
                    saved_url = f"/experiments?campaign={campaign}&view=convert-to-live"
                    await expect(saved).to_have_attribute("href", saved_url)
                    self.assertTrue(
                        await page.evaluate(
                            "document.documentElement.scrollWidth <= innerWidth"
                        )
                    )
                    await saved.click()
                    await expect(page).to_have_url(str(server.make_url(saved_url)))
                    await expect(
                        page.get_by_text("Disarmed · version 1")
                    ).to_be_visible()

                    await page.goto(str(server.make_url("/settings#execution")))
                    await expect(page).to_have_url(str(server.make_url(admin_url)))
                    await expect(
                        settings.get_by_text("Disarmed", exact=True)
                    ).to_be_visible()
                    await page.close()
            await browser.close()


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class NovigPaperAutomationBrowser(WaveFixture):
    async def test_full_size_paper_order_preserves_original_and_exports_signed_fills(
        self,
    ):
        import json
        from decimal import Decimal
        from fractions import Fraction
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from urllib.parse import urlencode
        from aiohttp import encode_basic_auth, web
        from app.research import novig_paper_automation as auto
        from app.research.paper_audit_storage import hydrate
        from tests.novig_paper_fixture import (
            PaperVenue,
            fingerprint,
            seed,
            setup_campaign,
        )
        from tests.system_replay.fixture import USERNAME, PASSWORD

        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        venue = PaperVenue(temporary.name)
        with self.connect() as db:
            setup_campaign(db, experiment.utc())
            database_roles.enable(db)
        provider = InjectedTestProvider()
        provider.database_mode = True
        provider.status = lambda: {}
        auth = encode_basic_auth(USERNAME, PASSWORD)

        @web.middleware
        async def private_owner(request, handler):
            if request.headers.get("Authorization") != auth:
                raise web.HTTPUnauthorized(
                    headers={"WWW-Authenticate": 'Basic realm="Predict fixture"'}
                )
            return await handler(request)

        def role(name):
            import psycopg
            from app.storage.payload_codec import payload_row

            return psycopg.connect(
                host=SOCKET,
                port=55432,
                user=name,
                dbname=self.name,
                autocommit=True,
                row_factory=payload_row,
                connect_timeout=5,
            )

        with patch(
            "app.dashboard.research_api.connect", lambda: role(database_roles.WEB)
        ):
            app = create_app(provider, owner())
        app.middlewares.insert(0, private_owner)
        with (
            patch(
                "app.dashboard.research_workspace_api.connect",
                lambda: role(database_roles.WEB),
            ),
            patch.dict(os.environ, venue.env),
        ):
            async with TestServer(app) as server, async_playwright() as runtime:
                browser = await runtime.chromium.launch(
                    executable_path=os.getenv("PREDICT_CI_CHROMIUM")
                )
                assert (
                    await (await browser.new_context()).request.get(
                        str(server.make_url("/settings"))
                    )
                ).status == 401
                context = await browser.new_context(
                    http_credentials=dict(username=USERNAME, password=PASSWORD),
                    viewport=dict(width=390, height=844),
                )
                tab = await context.new_page()
                await tab.goto(str(server.make_url("/settings")))
                await tab.get_by_role("button", name="Activate Paper orders").click()
                await expect(
                    tab.get_by_role("button", name="Stop Paper orders")
                ).to_be_visible()
                with self.connect() as db:
                    game = seed(self, db, venue, production_fee=True)
                    head = db.execute(
                        """SELECT o.id,o.snapshot_id,s.payload->'book' book,
                            s.payload->'reference' reference
                        FROM native_trading_offer o JOIN native_trading_snapshot s ON s.id=o.snapshot_id
                        WHERE o.venue='novig' AND o.game_link->>'sgo_event_id'=%s""",
                        (game["source_event_id"],),
                    ).fetchone()
                with role(database_roles.COLLECTOR) as collector:
                    assert paper_board.publish(collector) >= 1
                with self.connect() as db:
                    before = fingerprint(db)
                    decisions = [
                        saved["value"]
                        for saved in before["paper_first_decision"]
                        if saved["value"]["campaign_id"] == auto.CAMPAIGN
                    ]
                    assert len(decisions) == 1, db.execute(
                        """SELECT window_evidence
                        FROM paper_t10_trail WHERE campaign_id=%s""",
                        (auto.CAMPAIGN,),
                    ).fetchall()
                    (value,) = decisions
                    (ticket,) = value["payload"]["tickets"]
                    (audit,) = [
                        saved["value"]
                        for saved in before["paper_price_audit_decision"]
                        if saved["value"]["ticket_id"] == ticket["id"]
                    ]
                with role(database_roles.WEB) as web_db:
                    decision = hydrate(web_db, audit)["payload"]
                assert decision["offer_revision"] == head["snapshot_id"]
                assert (
                    decision["reference"]["fair_probability"]
                    == head["reference"]["probability"]
                )
                assert Fraction(decision["book"]["ask_price"]) == Fraction(".30")
                auto.tick(
                    partial(role, database_roles.WEB), adapter_factory=venue.adapter
                )
                with self.connect() as db:
                    assert before == fingerprint(db)
                    assert len(venue.posts) == 1
                games_query = urlencode(
                    dict(event=game["source_event_id"], start=game["starts_at"])
                )
                market_response = await context.request.get(
                    str(
                        server.make_url(
                            "/api/research/dashboard?view=upcoming&sport=NBA&venue=novig&family=spread"
                        )
                    )
                )
                assert market_response.ok
                (market,) = [
                    row
                    for row in (await market_response.json())["rows"]
                    if row["id"] == head["id"]
                ]
                game_response = await context.request.get(
                    str(server.make_url("/api/research/data-upcoming?" + games_query))
                )
                assert game_response.ok
                (game_detail,) = (await game_response.json())["rows"]
                (game_quote,) = [
                    row
                    for sides in game_detail["markets"].values()
                    for lines in sides.values()
                    for row in lines
                    if row.get("offer_id") == head["id"]
                ]
                assert (
                    market["revision"]
                    == game_quote["revision"]
                    == decision["offer_revision"]
                )
                assert int(market["display"]["posted_odds"]) == game_quote["american"]
                assert market["display"]["fair_odds"] == game_quote["fair_odds"]
                assert market["calculation"]["net_ev_ratio"] == game_quote["ev"]
                assert market["quote_authority"] == game_quote["quote_authority"]
                assert market["quote_authority"]["environment"] == "production"
                identity = dict(
                    market_id=market["market_id"],
                    pull_id=market["pull_id"],
                    offer_id=market["id"],
                    revision=market["revision"],
                )
                amount_path = str(server.make_url("/api/research/dashboard-liquidity"))
                origin = {"Origin": str(server.make_url("/")).rstrip("/")}
                target_response = await context.request.post(
                    amount_path,
                    data=dict(identity, target_profit_usd="25"),
                    headers=origin,
                )
                assert target_response.ok
                target = (await target_response.json())["result"]
                stake_response = await context.request.post(
                    amount_path, data=dict(identity, amount="25"), headers=origin
                )
                assert stake_response.ok
                stake = (await stake_response.json())["result"]
                net_win = target["liquidity"]
                assert target["preview_offer"]["revision"] == decision["offer_revision"]
                assert Fraction(net_win["modeled_net_ev"]) == Fraction(
                    decision["modeled_net_ev"]
                )
                assert Fraction(net_win["modeled_native_quantity"]) == Fraction(
                    decision["intended_native_quantity"]
                )
                assert Fraction(net_win["modeled_stake_usd"]) == Fraction(
                    decision["cash_commitment_usd"]
                )
                assert Fraction(net_win["modeled_win_profit_usd"]) >= 25
                assert Fraction(net_win["modeled_native_quantity"]) != Fraction(
                    stake["liquidity"]["modeled_native_quantity"]
                )
                fair = Fraction(decision["reference"]["fair_probability"])
                payout = Fraction(decision["intended_native_quantity"]) * Fraction(
                    decision["market"]["payout_usd"]
                )
                debit = Fraction(decision["cash_commitment_usd"])
                assert fair * payout / debit - 1 == Fraction(decision["modeled_net_ev"])
                assert payout - debit == Fraction(net_win["modeled_win_profit_usd"])
                for width in (390, 1360):
                    await tab.set_viewport_size(dict(width=width, height=844))
                    await tab.goto(
                        str(
                            server.make_url(
                                "/experiments?campaign=" + auto.CAMPAIGN + "&view=games"
                            )
                        )
                    )
                    filled = tab.locator('[data-novig-paper-status="filled"]')
                    await expect(filled).to_be_visible()
                    await expect(filled).to_contain_text("Production after-fee EV")
                    await expect(filled).to_contain_text(
                        "Paper after-fee EV at checked limit"
                    )
                    await expect(filled).to_contain_text("Amount spent including fees")
                    await expect(filled).to_contain_text("Net win if selection wins")
                    path = await filled.get_by_role(
                        "link", name="Export Paper evidence"
                    ).get_attribute("href")
                    response = await context.request.get(str(server.make_url(path)))
                    assert (
                        response.ok
                        and "attachment" in response.headers["content-disposition"]
                    )
                    saved = await response.json()
                    assert (
                        saved["ticket_id"] == ticket["id"]
                        and saved["venue_order_id"] == venue.order
                    )
                    assert saved["filled_quantity"] == saved["native_quantity"]
                    assert not saved["reason"]
                    assert [
                        event["venue_fill_id"]
                        for event in saved["events"]
                        if event["kind"] == "fill"
                    ] == [venue.fill]
                    assert await tab.evaluate(
                        "document.documentElement.scrollWidth <= innerWidth"
                    )
                    if artifact := os.environ.get("PREDICT_CI_REPORT_ROOT"):
                        await tab.screenshot(
                            path=Path(artifact) / f"novig-paper-{width}.png",
                            full_page=True,
                        )
                        (Path(artifact) / "ticket-to-order.json").write_text(
                            json.dumps(
                                dict(
                                    working_quote=head,
                                    markets=market,
                                    games=game_quote,
                                    stake=stake["liquidity"],
                                    net_win=net_win,
                                    decision=decision,
                                    modeled_ticket=ticket,
                                    submitted=venue.posts[0],
                                    execution=saved,
                                ),
                                indent=2,
                                default=str,
                            )
                            + "\n"
                        )
                assert len(venue.posts) == 1
                venue.sr = "sr:match:123457"
                venue.ask = Decimal(".74")
                with self.connect() as db:
                    seed(
                        self, db, venue, label="fixture-paper-skip", production_fee=True
                    )
                with role(database_roles.COLLECTOR) as collector:
                    assert paper_board.publish(collector) >= 1
                auto.tick(
                    partial(role, database_roles.WEB), adapter_factory=venue.adapter
                )
                assert len(venue.posts) == 1
                await tab.set_viewport_size(dict(width=390, height=844))
                await tab.reload()
                skipped = tab.locator('[data-novig-paper-status="skipped"]')
                await expect(skipped).to_contain_text(
                    "After-fee EV was at or below the required threshold."
                )
                await expect(skipped).to_contain_text("Production after-fee EV")
                await expect(skipped).to_contain_text(
                    "Paper after-fee EV at checked limit"
                )
                path = await skipped.get_by_role(
                    "link", name="Export Paper evidence"
                ).get_attribute("href")
                skipped_result = await (
                    await context.request.get(str(server.make_url(path)))
                ).json()
                assert skipped_result["reason"] == "paper_ev_at_or_below_minimum"
                assert skipped_result["dispatched_at"] is None
                assert Fraction(skipped_result["preflight"]["paper_ev"]) < 0
                if artifact:
                    await skipped.screenshot(
                        path=Path(artifact) / "novig-paper-skip-390.png"
                    )
                    (Path(artifact) / "skip.json").write_text(
                        json.dumps(skipped_result, indent=2) + "\n"
                    )
                await tab.goto(str(server.make_url("/settings")))
                await tab.get_by_role("button", name="Stop Paper orders").click()
                await expect(tab.locator("#paper-automation")).to_contain_text(
                    "Stopped"
                )
                await browser.close()


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class NovigMarketsVerifyBrowser(WaveFixture):
    async def test_owner_verifies_saved_quotes_at_every_ev_sign(self):
        import re
        from decimal import Decimal
        from email.utils import format_datetime
        from fractions import Fraction as F
        from tempfile import TemporaryDirectory
        from urllib.parse import parse_qs, urlencode, urlparse
        from uuid import uuid4

        import httpx
        from aiohttp import encode_basic_auth, web

        from app.collection.novig_experiment_depth import (
            EVENTS_PATH,
            MARKETS_PATH,
            NovigExperimentDepth,
        )
        from app.comparison.sgo_native_binding import settlement_profile
        from app.research.novig_quote_check_paper import check_paper_quote
        from app.storage import native_trading
        from app.storage.store import hashed
        from tests.novig_paper_fixture import (
            PaperVenue,
            fingerprint,
            production_receipt,
        )
        from tests.pregame_fixture import page
        from tests.system_replay.fixture import PASSWORD, USERNAME
        from tests.test_execution_framework import PHASE_TERMS
        from tests.test_native_trading_sql import native_book

        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        cases = {}
        responses, public_reads, paper_reads = {}, [], []
        at = experiment.utc()

        def even_reference():
            fixture = page()
            for odd in fixture["data"][0]["odds"].values():
                for book in odd["byBookmaker"].values():
                    book["odds"] = "-110"
            return fixture

        with self.connect() as db:
            for index, (sign, price, live_price, mode, home, away) in enumerate(
                (
                    (
                        "positive",
                        ".45",
                        ".46",
                        "fill",
                        "Boston Celtics",
                        "Los Angeles Lakers",
                    ),
                    ("zero", ".50", ".50", "fill", "New York Knicks", "Brooklyn Nets"),
                    (
                        "negative",
                        ".55",
                        ".54",
                        "wrong_line",
                        "Miami Heat",
                        "Orlando Magic",
                    ),
                    (
                        "unavailable",
                        ".50",
                        ".50",
                        "fill",
                        "Chicago Bulls",
                        "Detroit Pistons",
                    ),
                )
            ):
                venues_path = os.path.join(temporary.name, sign)
                os.mkdir(venues_path)
                venue = PaperVenue(venues_path)
                venue.sr = f"sr:match:{123570 + index}"
                venue.mode, venue.ask = mode, Decimal(".47")
                start = at + timedelta(hours=2, minutes=index * 20)
                venue.start = start.replace(
                    microsecond=start.microsecond // 1000 * 1000
                )
                venue.labels = dict(home=home, away=away)
                event_id, market_id, yes_id, no_id = (str(uuid4()) for _ in range(4))
                label = f"verify-{sign}"
                settlement = settlement_profile("NBA", "spread", F("-1.5"), "FMV")

                def source_book(*args, **kwargs):
                    source, book = native_book(*args, **kwargs)
                    record = book["_record"]
                    event = record["event"]
                    event.update(
                        id=event_id,
                        occurrence_id=event_id,
                        shared_provider_ids={"sportradar_match_urn": venue.sr},
                    )
                    event["native_role_evidence"]["subjects"] = venue.source_subjects
                    record["market_identity"]["rules"] = hashed(settlement)
                    record["quote"]["source"].update(
                        native_event_id=event_id, native_outcome_id=yes_id
                    )
                    book.update(
                        event_id=event_id, outcome_id=yes_id, opposite_outcome_id=no_id
                    )
                    return source, book

                with (
                    patch(
                        "tests.test_paper_first_decision_wave_sql.page", even_reference
                    ),
                    patch(
                        "tests.test_paper_first_decision_wave_sql.native_book",
                        source_book,
                    ),
                ):
                    seed_dashboard_wave(
                        self,
                        db,
                        at,
                        venue.start - timedelta(minutes=10),
                        variant=(label, home, away),
                        quotes=[(market_id, price, "10000")],
                        main_spread=market_id,
                        production=True,
                        missing_reference=sign == "unavailable",
                    )
                row = db.execute(
                    "SELECT id,snapshot_id FROM native_trading_offer WHERE native_market_id=%s",
                    (market_id,),
                ).fetchone()
                cases[event_id] = dict(
                    venue=venue,
                    sign=sign,
                    row=row,
                    market=market_id,
                    live_price=F(live_price),
                    price=F(price),
                )

                def capture_paper(request, *, send=venue._respond, key=event_id):
                    paper_reads.append((key, request.method))
                    return send(request)

                venue._respond = capture_paper
                starts_ts = int(venue.start.timestamp() * 1000)
                path = f"{MARKETS_PATH}/{market_id}"
                bid = dict(price=str(1 - Decimal(live_price)), qty=10000)
                responses[f"{EVENTS_PATH}/{event_id}"] = dict(
                    eventId=event_id,
                    league="NBA",
                    startsTs=starts_ts,
                    status="OPEN_PREGAME",
                )
                responses[path] = dict(
                    eventId=event_id,
                    marketId=market_id,
                    marketType="SPREAD",
                    status="OPEN",
                    period="full_game",
                    strike="-1.5",
                    startsTs=starts_ts,
                    voids="FMV",
                    fee=PHASE_TERMS,
                    outcomes=[
                        dict(
                            outcomeId=yes_id,
                            subjectId=venue.source_subjects["home"],
                            name=home + " -1.5",
                            side="HOME",
                            status="TBD",
                        ),
                        dict(
                            outcomeId=no_id,
                            subjectId=venue.source_subjects["away"],
                            name=away + " +1.5",
                            side="AWAY",
                            status="TBD",
                            bid=bid,
                        ),
                    ],
                )
                responses[path + "/book"] = dict(
                    marketId=market_id,
                    seq=11,
                    orders={no_id: [dict(bid, orderId=str(uuid4()))]},
                )
            baseline = fingerprint(db)
            self.assertEqual(
                db.execute("SELECT count(*) n FROM paper_campaign").fetchone()["n"], 0
            )

        def invoke_paper(book, record, reference, *, approved):
            venue = cases[book["event_id"]]["venue"]
            return check_paper_quote(
                book,
                record,
                reference,
                approved=approved,
                adapter_factory=venue.adapter,
            )

        def public_response(request):
            public_reads.append((request.url.path, request.method))
            return httpx.Response(
                200,
                json=responses[request.url.path],
                headers={
                    "date": format_datetime(experiment.utc(), usegmt=True),
                    "cache-control": "public, max-age=5",
                },
            )

        def production():
            return NovigExperimentDepth(transport=httpx.MockTransport(public_response))

        auth = encode_basic_auth(USERNAME, PASSWORD)

        @web.middleware
        async def private_owner(request, handler):
            if request.headers.get("Authorization") != auth:
                raise web.HTTPUnauthorized(
                    headers={"WWW-Authenticate": 'Basic realm="Predict fixture"'}
                )
            return await handler(request)

        provider = InjectedTestProvider()
        provider.database_mode = True
        provider.status = lambda: {}
        endpoint = "/api/markets/novig-verify"
        recorded_endpoint = "/api/markets/novig-recorded"
        with (
            patch("app.dashboard.research_api.connect", self.connect),
            patch("app.dashboard.workspace_collection.connect", self.connect),
            patch("app.dashboard.novig_verify.connect", self.connect),
            patch("app.dashboard.novig_verify.NovigExperimentDepth", production),
            patch("app.dashboard.novig_verify.RETRY_AFTER", 0),
            patch("app.research.novig_quote_check.check_paper_quote", invoke_paper),
        ):
            app = create_app(provider, owner())
            app.middlewares.insert(0, private_owner)
            async with TestServer(app) as server, async_playwright() as runtime:
                browser = await runtime.chromium.launch(
                    executable_path=os.getenv("PREDICT_CI_CHROMIUM")
                )
                auth_required = await browser.new_context()
                identity = next(iter(cases.values()))["row"]
                query = urlencode(
                    dict(
                        offer=identity["id"],
                        revision=identity["snapshot_id"],
                        stake="30",
                    )
                )
                denied = await auth_required.request.get(
                    str(server.make_url(endpoint + "?" + query))
                )
                assert denied.status == 401 and public_reads == paper_reads == []
                await auth_required.close()
                for width in (1360, 390):
                    context = await browser.new_context(
                        http_credentials=dict(username=USERNAME, password=PASSWORD),
                        viewport=dict(width=width, height=844),
                    )
                    tab = await context.new_page()
                    if width == 1360:
                        missing = urlencode(
                            dict(offer=identity["id"], revision="0" * 64, stake="30")
                        )
                        unavailable = await context.request.get(
                            str(server.make_url(endpoint + "?" + missing))
                        )
                        assert unavailable.status == 410
                        assert (await unavailable.json())[
                            "reason"
                        ] == "novig_snapshot_unavailable"
                        assert public_reads == paper_reads == []
                    for case in cases.values():
                        identity = case["row"]
                        url = "/?board_sport=NBA&board_family=spread&board_venue=novig"
                        await tab.goto(str(server.make_url(url)))
                        row = tab.locator("#dashboard-rows tr").filter(
                            has=tab.locator(f'[data-exact-quote*="{identity["id"]}"]')
                        )
                        await expect(row).to_be_visible()
                        if case["sign"] == "unavailable":
                            fair = row.locator('[data-label="Fair odds"]')
                            await expect(fair).to_contain_text("Fair odds unavailable")
                            await expect(fair).not_to_contain_text("false")
                        before_reads = len(public_reads), len(paper_reads)
                        await row.get_by_role(
                            "button", name=re.compile("View details")
                        ).click()
                        dialog = tab.get_by_role("dialog")
                        await expect(
                            dialog.get_by_role(
                                "button", name="Verify quote", exact=True
                            )
                        ).to_be_visible()
                        assert (len(public_reads), len(paper_reads)) == before_reads
                        await dialog.get_by_role(
                            "button", name="Verify quote", exact=True
                        ).click()
                        current = dialog.get_by_role(
                            "button", name="Check current Novig Production"
                        )
                        await expect(current).to_be_visible()
                        assert (len(public_reads), len(paper_reads)) == before_reads
                        async with tab.expect_response(
                            lambda response: urlparse(response.url).path == endpoint
                        ) as verified:
                            await current.click()
                        result = await verified.value
                        assert result.ok, await result.text()
                        request = parse_qs(urlparse(result.url).query)
                        assert request["offer"] == [identity["id"]]
                        assert request["revision"] == [identity["snapshot_id"]]
                        packet = await result.json()
                        assert (
                            packet["offer_id"] == identity["id"]
                            and packet["revision"] == identity["snapshot_id"]
                        )
                        assert (
                            packet["dashboard"]["stake_calculation"]["status"]
                            == case["sign"]
                        )
                        assert (
                            F(packet["dashboard"]["stake_usd"])
                            == F(request["stake"][0])
                            == 25
                        )
                        production = packet["production"]
                        assert production["book"]["sequence"] == 11
                        assert F(production["book"]["ask_price"]) == case["live_price"]
                        assert (
                            F(production["ask_change"])
                            == case["live_price"] - case["price"]
                        )
                        assert (
                            F(production["available_purchase_usd"])
                            == 100 * case["live_price"]
                        )
                        within_display = case["live_price"] <= case["price"]
                        assert F(production["displayed_price_purchase_usd"]) == (
                            100 * case["live_price"] if within_display else 0
                        )
                        assert (
                            production["displayed_price_stake_supported"]
                            is within_display
                        )
                        assert production["stake_supported"] and "paper" not in packet
                        assert len(public_reads) == before_reads[0] + 3
                        assert len(paper_reads) == before_reads[1]
                        verified_cards = dialog.locator("#dashboard-verification")
                        for heading in (
                            "Recorded Markets quote",
                            "Current Novig Production",
                        ):
                            await expect(
                                verified_cards.get_by_role("heading", name=heading)
                            ).to_be_visible()
                        await expect(verified_cards).to_contain_text(
                            packet["dashboard"]["stake_ev_as_displayed"]
                            or "Unavailable"
                        )
                        await expect(verified_cards).to_contain_text(
                            "Available at ask before fees"
                        )
                        await expect(verified_cards.locator("code")).to_have_attribute(
                            "title", identity["snapshot_id"]
                        )
                        await expect(verified_cards.get_by_role("status")).to_have_text(
                            "Current quote checked."
                            if within_display
                            else "Insufficient depth at the displayed price or better."
                        )
                        async with tab.expect_response(
                            lambda response: (
                                urlparse(response.url).path == endpoint + "-paper"
                            )
                        ) as paper_check:
                            await verified_cards.get_by_role(
                                "button", name="Check Signed Paper"
                            ).click()
                        paper_result = await paper_check.value
                        assert paper_result.ok, await paper_result.text()
                        paper_packet = await paper_result.json()
                        assert paper_packet["revision"] == identity["snapshot_id"]
                        assert len(public_reads) == before_reads[0] + 3
                        assert len(paper_reads) > before_reads[1]
                        if case["sign"] == "negative":
                            assert (
                                paper_packet["paper"]["reason"]
                                == "paper_exact_market_unavailable"
                            )
                            await expect(verified_cards).to_contain_text(
                                "No exact Paper market was found."
                            )
                        elif case["sign"] != "unavailable":
                            assert paper_packet["paper"]["sizing"][
                                "full_size_supported"
                            ]
                        await expect(
                            verified_cards.get_by_role(
                                "heading", name="Signed Novig Paper"
                            )
                        ).to_be_visible()
                        assert await tab.evaluate(
                            "document.documentElement.scrollWidth <= innerWidth"
                        )
                        await dialog.get_by_role(
                            "button", name="Close", exact=True
                        ).click()
                        await expect(dialog).not_to_be_visible()
                    custom = await context.request.get(
                        str(server.make_url(endpoint + "?" + query))
                    )
                    assert custom.ok, await custom.text()
                    assert F((await custom.json())["dashboard"]["stake_usd"]) == 30
                    await context.close()
                for width, sign, pressure in (
                    (1360, "unavailable", True),
                    (390, "zero", False),
                ):
                    case = next(case for case in cases.values() if case["sign"] == sign)
                    identity = case["row"]
                    quote_a = identity["snapshot_id"]
                    context = await browser.new_context(
                        http_credentials=dict(username=USERNAME, password=PASSWORD),
                        viewport=dict(width=width, height=844),
                    )
                    tab = await context.new_page()
                    await tab.goto(
                        str(
                            server.make_url(
                                "/?board_sport=NBA&board_family=spread&board_venue=novig"
                            )
                        )
                    )
                    row = tab.locator("#dashboard-rows tr").filter(
                        has=tab.locator(f'[data-exact-quote*="{quote_a}"]')
                    )
                    await expect(row).to_be_visible()
                    # Keep the previously painted frame while SQL commits and prunes.
                    # The board and inspector refresh independently.
                    await tab.route(
                        "**/api/research/dashboard-liquidity",
                        lambda route: route.fulfill(
                            status=503,
                            json={"error": "preview temporarily unavailable"},
                        ),
                    )
                    await tab.route(
                        "**/api/research/dashboard?*",
                        lambda route: route.fulfill(status=304),
                    )
                    await row.get_by_role(
                        "button", name=re.compile("View details")
                    ).click()
                    dialog = tab.get_by_role("dialog")
                    verify = dialog.get_by_role(
                        "button", name="Verify quote", exact=True
                    )
                    await expect(verify).to_be_visible()

                    with self.connect() as db:
                        saved = db.execute(
                            "SELECT created_at,payload FROM native_trading_snapshot WHERE id=%s",
                            (quote_a,),
                        ).fetchone()
                        now = experiment.utc()
                        clock = now.isoformat()
                        update = production_receipt(
                            dict(
                                saved["payload"]["book"],
                                _record=saved["payload"]["record"],
                                sequence=12,
                                levels=[dict(price=".48", quantity="10000")],
                                received_at=clock,
                                source_at=clock,
                                valid_until=(now + timedelta(seconds=20)).isoformat(),
                            )
                        )
                        assert (
                            native_trading.publish(
                                db, {case["market"]: update}, at=now
                            )["published"]
                            == 1
                        )
                        quote_b = db.execute(
                            "SELECT snapshot_id FROM native_trading_offer WHERE id=%s",
                            (identity["id"],),
                        ).fetchone()["snapshot_id"]
                        assert quote_b != quote_a

                    provider_book = responses[f"{MARKETS_PATH}/{case['market']}/book"]
                    provider_book["seq"] = 11
                    await verify.click()
                    current = dialog.get_by_role(
                        "button", name="Check current Novig Production"
                    )
                    await expect(current).to_be_visible()
                    if pressure:
                        async with tab.expect_response(
                            lambda response: urlparse(response.url).path == endpoint
                        ) as regressed:
                            await current.click()
                        rejected = await (await regressed.value).json()
                        assert (
                            rejected["revision"] == quote_a
                            and rejected["current_revision"] == quote_b
                        )
                        assert (
                            rejected["production"]["reason"]
                            == "production_sequence_regressed"
                        )
                        assert rejected["production"]["book"]["sequence"] == 11
                        assert "ask_price" not in rejected["production"]["book"]
                    provider_book["seq"] = 13
                    async with tab.expect_response(
                        lambda response: urlparse(response.url).path == endpoint
                    ) as opened:
                        await current.click()
                    original = await opened.value
                    assert original.ok, await original.text()
                    assert (await original.json())["revision"] == quote_a

                    with self.connect() as db:
                        if pressure:
                            retained = db.execute(
                                "SELECT sum(payload_bytes) n FROM native_trading_snapshot"
                            ).fetchone()["n"]
                            near_limit = (
                                retained + native_trading.MAX_SNAPSHOT_BYTES - 1
                            )
                            prune_at = (
                                saved["created_at"]
                                + native_trading.SUPERSEDED_PRESSURE_AGE
                                + timedelta(seconds=1)
                            )
                            with patch.object(
                                native_trading, "SNAPSHOT_BUDGET", near_limit
                            ):
                                native_trading.publish(
                                    db, {case["market"]: update}, at=prune_at
                                )
                        else:
                            prune_at = (
                                saved["created_at"]
                                + native_trading.DASHBOARD_EVIDENCE_AGE
                                + timedelta(seconds=1)
                            )
                            native_trading.publish(db, {}, at=prune_at, prune=True)
                        assert (
                            db.execute(
                                "SELECT 1 FROM native_trading_snapshot WHERE id=%s",
                                (quote_a,),
                            ).fetchone()
                            is None
                        )
                        assert db.execute(
                            "SELECT 1 FROM native_trading_snapshot WHERE id=%s",
                            (quote_b,),
                        ).fetchone()

                    reads = len(public_reads), len(paper_reads)
                    async with tab.expect_response(
                        lambda response: (
                            urlparse(response.url).path == recorded_endpoint
                        )
                    ) as expired:
                        await verify.click()
                    missing = await expired.value
                    assert missing.status == 410
                    assert parse_qs(urlparse(missing.url).query)["revision"] == [
                        quote_a
                    ]
                    assert (len(public_reads), len(paper_reads)) == reads
                    cards = dialog.locator("#dashboard-verification")
                    await expect(cards).to_contain_text(
                        "Exact quote evidence is unavailable."
                    )
                    async with tab.expect_response(
                        lambda response: (
                            urlparse(response.url).path == recorded_endpoint + "-latest"
                        )
                    ) as latest:
                        await cards.get_by_role(
                            "button", name="Verify latest quote", exact=True
                        ).click()
                    recovered = await latest.value
                    assert (len(public_reads), len(paper_reads)) == reads
                    assert recovered.ok, await recovered.text()
                    assert "revision" not in parse_qs(urlparse(recovered.url).query)
                    packet = await recovered.json()
                    assert (
                        packet["revision"] == quote_b
                        and packet["offer_id"] == identity["id"]
                    )
                    await expect(
                        cards.get_by_role(
                            "heading", name="Latest committed Markets quote"
                        )
                    ).to_be_visible()
                    await expect(cards.locator("code")).to_have_attribute(
                        "title", quote_b
                    )
                    await context.close()
                await browser.close()
        assert all(read[1] == "GET" for read in public_reads + paper_reads)
        assert all(not case["venue"].posts for case in cases.values())
        with self.connect() as db:
            assert fingerprint(db) == baseline
            for table in (
                "paper_campaign",
                "novig_paper_work",
                "execution_order_intent",
            ):
                assert (
                    db.execute("SELECT count(*) n FROM " + table).fetchone()["n"] == 0
                )
