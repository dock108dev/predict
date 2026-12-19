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
        with self.connect() as db:
            database_roles.enable(db)
            week = paper_campaigns.activate_novig_week(db)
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
                    side_effect=lambda db, export=False: real_read(
                        db, export=export, at=clock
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
                    await expect(audit.get_by_text("Approved limit", exact=True)).to_be_visible()
                    await expect(audit.get_by_text("Effective price with fees", exact=True)).to_be_visible()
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
                    await page.get_by_role(
                        "link", name="View execution settings"
                    ).click()
                    settings = page.locator("#execution")
                    await expect(
                        settings.get_by_text("Disarmed", exact=True)
                    ).to_be_visible()
                    await expect(
                        settings.get_by_role("link", name="Disarmed", exact=False)
                    ).to_be_visible()
                    self.assertTrue(
                        await page.evaluate(
                            "document.documentElement.scrollWidth <= innerWidth"
                        )
                    )
                    await page.close()
            await browser.close()


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class NovigPaperAutomationBrowser(WaveFixture):
    async def test_full_size_paper_order_preserves_original_and_exports_signed_fills(self):
        import json
        from decimal import Decimal
        from fractions import Fraction
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from urllib.parse import urlencode
        from aiohttp import encode_basic_auth, web
        from app.research import novig_paper_automation as auto
        from tests.novig_paper_fixture import PaperVenue, fingerprint, seed, setup_campaign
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
            if request.headers.get('Authorization') != auth:
                raise web.HTTPUnauthorized(headers={'WWW-Authenticate':'Basic realm="Predict fixture"'})
            return await handler(request)

        def role(name):
            import psycopg
            from app.storage.payload_codec import payload_row
            return psycopg.connect(host=SOCKET,port=55432,user=name,dbname=self.name,
                                   autocommit=True,row_factory=payload_row,connect_timeout=5)

        with patch('app.dashboard.research_api.connect', lambda: role(database_roles.WEB)):
            app = create_app(provider, owner())
        app.middlewares.insert(0, private_owner)
        with (patch('app.dashboard.research_workspace_api.connect', lambda: role(database_roles.WEB)),
              patch.dict(os.environ, venue.env)):
            async with TestServer(app) as server, async_playwright() as runtime:
                browser = await runtime.chromium.launch(executable_path=os.getenv('PREDICT_CI_CHROMIUM'))
                assert (await (await browser.new_context()).request.get(str(server.make_url('/settings')))).status == 401
                context = await browser.new_context(http_credentials=dict(username=USERNAME,password=PASSWORD),
                                                    viewport=dict(width=390,height=844))
                tab = await context.new_page()
                await tab.goto(str(server.make_url('/settings')))
                await tab.get_by_role('button',name='Activate Paper orders').click()
                await expect(tab.get_by_role('button',name='Stop Paper orders')).to_be_visible()
                with self.connect() as db:
                    game = seed(self,db,venue,production_fee=True)
                    head = db.execute('''SELECT o.id,o.snapshot_id,s.payload->'book' book,
                            s.payload->'reference' reference
                        FROM native_trading_offer o JOIN native_trading_snapshot s ON s.id=o.snapshot_id
                        WHERE o.venue='novig' AND o.game_link->>'sgo_event_id'=%s''',
                        (game['source_event_id'],)).fetchone()
                with role(database_roles.COLLECTOR) as collector:
                    assert paper_board.publish(collector) >= 1
                with self.connect() as db:
                    before = fingerprint(db)
                    decisions = [saved['value'] for saved in before['paper_first_decision']
                                 if saved['value']['campaign_id'] == auto.CAMPAIGN]
                    assert len(decisions) == 1, db.execute('''SELECT window_evidence
                        FROM paper_t10_trail WHERE campaign_id=%s''', (auto.CAMPAIGN,)).fetchall()
                    value, = decisions
                    ticket, = value['payload']['tickets']
                    decision, = [saved['value']['payload'] for saved in before['paper_price_audit_decision']
                                 if saved['value']['ticket_id'] == ticket['id']]
                assert decision['offer_revision'] == head['snapshot_id']
                assert decision['reference']['fair_probability'] == head['reference']['probability']
                assert Fraction(decision['book']['ask_price']) == Fraction('.30')
                auto.tick(partial(role,database_roles.WEB),adapter_factory=venue.adapter)
                with self.connect() as db:
                    assert before == fingerprint(db)
                    assert len(venue.posts) == 1
                games_query = urlencode(dict(event=game['source_event_id'], start=game['starts_at']))
                market_response = await context.request.get(str(server.make_url(
                    '/api/research/dashboard?view=upcoming&sport=NBA&venue=novig&family=spread')))
                assert market_response.ok
                market, = [row for row in (await market_response.json())['rows'] if row['id'] == head['id']]
                game_response = await context.request.get(str(server.make_url('/api/research/data-upcoming?' + games_query)))
                assert game_response.ok
                game_detail, = (await game_response.json())['rows']
                game_quote, = [row for sides in game_detail['markets'].values() for lines in sides.values()
                               for row in lines if row.get('offer_id') == head['id']]
                assert market['revision'] == game_quote['revision'] == decision['offer_revision']
                assert int(market['display']['posted_odds']) == game_quote['american']
                assert market['display']['fair_odds'] == game_quote['fair_odds']
                assert market['calculation']['net_ev_ratio'] == game_quote['ev']
                assert market['quote_authority'] == game_quote['quote_authority']
                assert market['quote_authority']['environment'] == 'production'
                identity = dict(market_id=market['market_id'], pull_id=market['pull_id'],
                                offer_id=market['id'], revision=market['revision'])
                amount_path = str(server.make_url('/api/research/dashboard-liquidity'))
                origin = {'Origin': str(server.make_url('/')).rstrip('/')}
                target_response = await context.request.post(
                    amount_path, data=dict(identity, target_profit_usd='25'), headers=origin)
                assert target_response.ok
                target = (await target_response.json())['result']
                stake_response = await context.request.post(
                    amount_path, data=dict(identity, amount='25'), headers=origin)
                assert stake_response.ok
                stake = (await stake_response.json())['result']
                net_win = target['liquidity']
                assert target['preview_offer']['revision'] == decision['offer_revision']
                assert Fraction(net_win['modeled_net_ev']) == Fraction(decision['modeled_net_ev'])
                assert Fraction(net_win['modeled_native_quantity']) == Fraction(decision['intended_native_quantity'])
                assert Fraction(net_win['modeled_stake_usd']) == Fraction(decision['cash_commitment_usd'])
                assert Fraction(net_win['modeled_win_profit_usd']) >= 25
                assert Fraction(net_win['modeled_native_quantity']) != Fraction(stake['liquidity']['modeled_native_quantity'])
                fair = Fraction(decision['reference']['fair_probability'])
                payout = Fraction(decision['intended_native_quantity']) * Fraction(decision['market']['payout_usd'])
                debit = Fraction(decision['cash_commitment_usd'])
                assert fair * payout / debit - 1 == Fraction(decision['modeled_net_ev'])
                assert payout - debit == Fraction(net_win['modeled_win_profit_usd'])
                for width in (390,1360):
                    await tab.set_viewport_size(dict(width=width,height=844))
                    await tab.goto(str(server.make_url('/experiments?campaign='+auto.CAMPAIGN+'&view=games')))
                    filled = tab.locator('[data-novig-paper-status="filled"]')
                    await expect(filled).to_be_visible()
                    await expect(filled).to_contain_text('Amount spent including fees')
                    await expect(filled).to_contain_text('Net win if selection wins')
                    path = await filled.get_by_role('link',name='Export Paper evidence').get_attribute('href')
                    response = await context.request.get(str(server.make_url(path)))
                    assert response.ok and 'attachment' in response.headers['content-disposition']
                    saved = await response.json()
                    assert saved['ticket_id'] == ticket['id'] and saved['venue_order_id'] == venue.order
                    assert saved['filled_quantity'] == saved['native_quantity']
                    assert not saved['reason']
                    assert [event['venue_fill_id'] for event in saved['events'] if event['kind']=='fill'] == [venue.fill]
                    assert await tab.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    if artifact := os.environ.get('PREDICT_CI_REPORT_ROOT'):
                        await tab.screenshot(path=Path(artifact)/f'novig-paper-{width}.png',full_page=True)
                        (Path(artifact)/'ticket-to-order.json').write_text(
                            json.dumps(dict(working_quote=head, markets=market, games=game_quote,
                                            stake=stake['liquidity'], net_win=net_win,
                                            decision=decision, modeled_ticket=ticket, submitted=venue.posts[0],
                                            execution=saved),indent=2,default=str)+'\n')
                assert len(venue.posts)==1
                venue.sr = 'sr:match:123457'
                venue.ask = Decimal('.74')
                with self.connect() as db:
                    seed(self,db,venue,label='fixture-paper-skip',production_fee=True)
                with role(database_roles.COLLECTOR) as collector:
                    assert paper_board.publish(collector) >= 1
                auto.tick(partial(role,database_roles.WEB),adapter_factory=venue.adapter)
                assert len(venue.posts) == 1
                await tab.set_viewport_size(dict(width=390,height=844))
                await tab.reload()
                skipped = tab.locator('[data-novig-paper-status="skipped"]')
                await expect(skipped).to_contain_text('After-fee EV was at or below the required threshold.')
                await expect(skipped).to_contain_text('Production after-fee EV')
                await expect(skipped).to_contain_text('Paper after-fee EV at checked limit')
                path = await skipped.get_by_role('link',name='Export Paper evidence').get_attribute('href')
                skipped_result = await (await context.request.get(str(server.make_url(path)))).json()
                assert skipped_result['reason'] == 'paper_ev_at_or_below_minimum'
                assert skipped_result['dispatched_at'] is None
                assert Fraction(skipped_result['preflight']['paper_ev']) < 0
                if artifact:
                    await skipped.screenshot(path=Path(artifact)/'novig-paper-skip-390.png')
                    (Path(artifact)/'skip.json').write_text(json.dumps(skipped_result,indent=2)+'\n')
                await tab.goto(str(server.make_url('/settings')))
                await tab.get_by_role('button',name='Stop Paper orders').click()
                await expect(tab.locator('#paper-automation')).to_contain_text('Stopped')
                await browser.close()
