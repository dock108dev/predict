"""The installed Experiments page can configure live capture and leave old reports alone."""

import os
from datetime import timedelta
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect
from psycopg import sql

from app.dashboard.workspace_app import create_app
from app.research import experiment, paper_board, paper_campaigns, paper_depth
from app.storage import database_roles
from app.storage.store import connect, stamp
from tests.current_fixture import InjectedTestProvider
from tests.latest_board_fixture import LatestBoardFixture, SOCKET
from tests.test_current_state import owner
from tests.test_paper_first_decision_wave_sql import (
    fixture_campaign,
    seed_dashboard_wave,
)


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class LiveExperimentIntegration(LatestBoardFixture):
    async def test_live_game_review_opens_trade_math_and_explains_completed_pass(self):
        at = experiment.utc()
        target = at - timedelta(minutes=2)
        kickoff = target + timedelta(minutes=10)
        with TemporaryDirectory() as folder, self.connect() as db:
            database_roles.enable(db)
            campaign = fixture_campaign(db, target, live_net=True)
            db.execute(
                "UPDATE public.paper_first_decision_epoch SET board_active_at=%s",
                (target,),
            )
            aged = at - timedelta(seconds=35)
            seed_dashboard_wave(
                self,
                db,
                aged,
                target,
                variant=("browser-main", "Boston Celtics", "Miami Heat"),
                main_spread="main",
                quotes=[("main", ".30", "5000")],
            )
            seed_dashboard_wave(
                self,
                db,
                aged,
                target,
                variant=("browser-unverified", "Denver Nuggets", "Chicago Bulls"),
                quotes=[("unverified", ".30", "5000")],
            )
            with patch.dict(
                os.environ, PREDICT_BET_JOURNAL_PATH=str(Path(folder) / "bets.sqlite3")
            ):
                self.assertEqual(paper_board.publish(db), 1)
                db.execute("CREATE SCHEMA fixture_clock")
                db.execute(
                    sql.SQL("""CREATE FUNCTION fixture_clock.clock_timestamp() RETURNS timestamptz
                    LANGUAGE sql VOLATILE RETURN {}""").format(sql.Literal(kickoff))
                )
                db.execute("SET search_path=fixture_clock,pg_catalog,public,retained")
                try:
                    self.assertEqual(paper_board.publish(db), 1)
                finally:
                    db.execute("DROP SCHEMA fixture_clock CASCADE")

        provider = InjectedTestProvider()
        provider.status = lambda: {}
        async with (
            TestServer(create_app(provider, owner())) as server,
            async_playwright() as runtime,
        ):
            browser = await runtime.chromium.launch(
                executable_path=os.getenv("PREDICT_CI_CHROMIUM")
            )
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
                    await page.goto(
                        str(server.make_url("/experiments?campaign=" + campaign))
                    )
                    navigation = page.get_by_role(
                        "navigation", name="Experiment", exact=True
                    )
                    await navigation.get_by_role("link", name="Ledger").click()
                    trade = page.get_by_role("list", name="Recorded paper trades")
                    await trade.get_by_text("View math", exact=True).click()
                    await expect(
                        trade.get_by_text("How fair odds were calculated")
                    ).to_be_visible()
                    await expect(
                        trade.get_by_text("Modeled fees", exact=False)
                    ).to_be_visible()
                    await expect(trade.get_by_text("Awaiting result")).to_be_visible()
                    await navigation.get_by_role("link", name="Games").click()
                    await page.get_by_text("Why games were skipped", exact=True).click()
                    await expect(
                        page.get_by_text("Full-game main line unverified", exact=False)
                    ).to_be_visible()
                    await (
                        page.locator('[data-first-decision-state="trade"]')
                        .get_by_text("View math", exact=True)
                        .click()
                    )
                    await expect(
                        page.get_by_text("Pregame offer deadline")
                    ).to_be_visible()
                    await page.close()
            await browser.close()

    async def test_create_revise_and_end_a_live_experiment(self):
        with self.connect() as db:
            database_roles.enable(db)
        provider = InjectedTestProvider()
        provider.status = lambda: {}
        # create_live opens the next game day ten minutes before Eastern
        # midnight. Pick that already-open day so starting Chromium across
        # midnight cannot leave the form with yesterday's date.
        eastern = paper_campaigns.experiment.utc().astimezone(paper_campaigns.EASTERN)
        day = (eastern + timedelta(minutes=10)).date()
        start, end = str(day), str(day + timedelta(days=7))
        name = "Live Win $25 fixture"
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
                await page.goto(str(server.make_url("/experiments")))
                await page.get_by_role("link", name="Create experiment").click()
                await page.get_by_role("textbox", name="Name").fill(name)
                await page.get_by_label("Start date (Eastern)").fill(start)
                await page.get_by_label("End date (Eastern)").fill(end)
                await page.get_by_role("button", name="Start experiment").click()
                await expect(
                    page.get_by_text(
                        "No settled trade has both a saved paper result and expectation."
                    )
                ).to_be_visible()
                with self.connect() as db:
                    (campaign,) = [
                        item
                        for item in paper_campaigns.index(db)
                        if item["name"] == name
                    ]
                    self.assertEqual(
                        campaign["depth_policy"], paper_depth.NATIVE_CAMPAIGN_POLICY
                    )
                    self.assertIn("prospective_start_at", campaign)
                    self.assertNotIn("retained_replay_start_at", campaign)
                    original = campaign["id"]

                status = await page.evaluate(
                    """async payload => (await fetch('/api/research/workspace/campaigns', {
                    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)
                })).status""",
                    dict(
                        name="Retired replay config",
                        start_date=start,
                        end_date=end,
                        retained_replay_start_at=campaign["prospective_start_at"],
                    ),
                )
                self.assertEqual(status, 422)
                for path in (
                    f"/api/research/workspace/campaigns/{original}/trades",
                    f"/api/research/workspace/campaigns/{original}/days/{start}",
                    "/api/research/workspace/landing",
                    "/api/research/paper",
                ):
                    response = await page.request.get(str(server.make_url(path)))
                    self.assertEqual(response.status, 404, path)
                for dataset in ("frozen", "preview"):
                    response = await page.request.get(
                        str(server.make_url("/api/odds-replay")),
                        params={"dataset": dataset},
                    )
                    self.assertEqual(response.status, 410)

                await page.get_by_role("link", name="Configuration").click()
                await page.get_by_role("link", name="Revise experiment").click()
                await page.get_by_role("textbox", name="Name").fill(name + " revised")
                await page.get_by_role("button", name="Start experiment").click()
                await expect(
                    page.get_by_text(
                        "No settled trade has both a saved paper result and expectation."
                    )
                ).to_be_visible()
                with self.connect() as db:
                    (revised,) = [
                        item
                        for item in paper_campaigns.index(db)
                        if item.get("supersedes") == original
                    ]
                await page.get_by_role("link", name="Configuration").click()
                header = page.locator(".experiment-header")
                await expect(
                    header.get_by_role("heading", name=name + " revised", exact=True)
                ).to_be_visible()
                await expect(header.locator("p")).to_contain_text("Paper experiment")
                await page.get_by_text("End experiment", exact=True).click()
                retire_url = str(
                    server.make_url(
                        f"/api/research/workspace/campaigns/{revised['id']}/retire"
                    )
                )
                async with page.expect_response(
                    lambda response: (
                        response.request.method == "POST" and response.url == retire_url
                    )
                ) as retired:
                    await page.get_by_role("button", name="End experiment now").click()
                response = await retired.value
                assert response.ok, await response.text()
                receipt = await response.json()
                self.assertEqual(receipt["id"], revised["id"])
                await expect(header.locator("p")).to_contain_text("Ended")
                with self.connect() as db:
                    saved = db.execute(
                        "SELECT cutoff_at,recorded_at FROM public.paper_campaign_retirement WHERE campaign_id=%s",
                        (revised["id"],),
                    ).fetchone()
                    self.assertEqual(
                        saved,
                        {
                            field: stamp(receipt[field])
                            for field in ("cutoff_at", "recorded_at")
                        },
                    )
                    assert not db.execute(
                        "SELECT 1 FROM public.research_workspace_run LIMIT 1"
                    ).fetchone()
            await browser.close()
