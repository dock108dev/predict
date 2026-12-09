"""The installed Experiments page can configure live capture and leave old reports alone."""

import os
from datetime import timedelta
from functools import partial
from unittest import skipUnless
from unittest.mock import patch

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from app.dashboard.workspace_app import create_app
from app.research import paper_campaigns, paper_depth
from app.storage import database_roles
from app.storage.store import connect
from tests.current_fixture import InjectedTestProvider
from tests.latest_board_fixture import LatestBoardFixture, SOCKET
from tests.test_current_state import owner


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class LiveExperimentIntegration(LatestBoardFixture):
    async def test_create_revise_and_end_a_live_experiment(self):
        with self.connect() as db:
            database_roles.enable(db)
        provider = InjectedTestProvider()
        provider.status = lambda: {}
        today = (
            paper_campaigns.experiment.utc().astimezone(paper_campaigns.EASTERN).date()
        )
        start, end = str(today), str(today + timedelta(days=7))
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
                    page.get_by_text("No qualifying paper trades recorded yet.")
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

                await page.get_by_role("link", name="Review games").click()
                await page.get_by_text("Manage experiment", exact=True).click()
                await page.get_by_role("link", name="Revise experiment").click()
                await page.get_by_role("textbox", name="Name").fill(name + " revised")
                await page.get_by_role("button", name="Start experiment").click()
                await expect(
                    page.get_by_text("No qualifying paper trades recorded yet.")
                ).to_be_visible()
                with self.connect() as db:
                    (revised,) = [
                        item
                        for item in paper_campaigns.index(db)
                        if item.get("supersedes") == original
                    ]
                await page.get_by_role("link", name="Review games").click()
                await page.get_by_text("Manage experiment", exact=True).click()
                await page.get_by_text("End experiment", exact=True).click()
                await page.get_by_role("button", name="End experiment now").click()
                await expect(page.locator(".experiment-campaign-dates")).to_have_text(
                    name + " revised · Ended"
                )
                with self.connect() as db:
                    assert db.execute(
                        "SELECT 1 FROM public.paper_campaign_retirement WHERE campaign_id=%s",
                        (revised["id"],),
                    ).fetchone()
                    assert not db.execute(
                        "SELECT 1 FROM public.research_workspace_run LIMIT 1"
                    ).fetchone()
            await browser.close()
