"""A foreground Experiments tab reads the saved ticket only after commit."""

import asyncio
import os
from datetime import timedelta
from functools import partial
from threading import Event, Thread
from unittest import skipUnless
from unittest.mock import patch

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect
import psycopg

from app.dashboard.workspace_app import create_app
from app.research import experiment, paper_board, paper_result_worker
from app.storage import database_roles
from app.storage.payload_codec import payload_row
from app.storage.store import connect
from tests.current_fixture import InjectedTestProvider
from tests.latest_board_fixture import SOCKET
from tests.test_current_state import owner
from tests.test_paper_first_decision_wave_sql import (
    WaveFixture,
    committed_rows,
    fixture_campaign,
    seed_dashboard_wave,
)


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class FirstDecisionBrowser(WaveFixture):
    async def test_experiments_shows_a_committed_dashboard_ticket_without_navigation(
        self,
    ):
        with self.connect() as db:
            database_roles.enable(db)
        provider = InjectedTestProvider()
        provider.database_mode = True
        provider.status = lambda: {}
        server = TestServer(create_app(provider, owner()))
        await server.start_server()
        self.addAsyncCleanup(server.close)
        stop, saving, allow_commit = (Event() for _ in range(3))
        save = paper_board._save

        def hold_commit(*args, **kwargs):
            written = save(*args, **kwargs)
            saving.set()
            if not allow_commit.wait(8):
                raise AssertionError("test reader did not release the decision commit")
            return written

        with (
            patch.dict(
                os.environ,
                {"PREDICT_DB_ROLE": database_roles.WEB, "PREDICT_DB_SOCKET": SOCKET},
            ),
            patch(
                "app.dashboard.research_workspace_api.connect",
                side_effect=lambda: connect(self.name),
            ),
            patch.object(paper_board, "_save", side_effect=hold_commit),
        ):
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(
                    executable_path=os.getenv("PREDICT_CI_CHROMIUM")
                )
                page = await browser.new_page(viewport=dict(width=390, height=844))
                errors, requests = [], []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on(
                    "request",
                    lambda request: requests.append((request.method, request.url)),
                )
                with self.connect() as db:
                    # Let the browser start before creating a due occurrence.
                    campaign = fixture_campaign(
                        db, experiment.utc() - timedelta(seconds=3)
                    )
                await page.goto(str(server.make_url("/experiments")))
                empty = page.get_by_text("No T−10 paper trades recorded yet.")
                await expect(empty).to_be_visible()
                now = experiment.utc()
                target = now - timedelta(seconds=1)
                with self.connect() as db:
                    db.execute(
                        "UPDATE public.paper_first_decision_epoch SET board_active_at=%s",
                        (target,),
                    )
                    seed_dashboard_wave(self, db, now, target)

                collector = partial(
                    psycopg.connect,
                    host=SOCKET,
                    port=55432,
                    user=database_roles.COLLECTOR,
                    dbname=self.name,
                    autocommit=True,
                    row_factory=payload_row,
                    connect_timeout=5,
                )
                worker = Thread(
                    target=paper_result_worker.run_dashboard_decisions,
                    args=(stop,),
                    kwargs={"connector": collector},
                )
                worker.start()
                try:
                    self.assertTrue(await asyncio.to_thread(saving.wait, 8))
                    with self.connect() as db:
                        self.assertEqual(committed_rows(db, campaign), [])
                    await expect(empty).to_be_visible()
                    allow_commit.set()
                    ledger = page.get_by_role("list", name="Recorded paper trades")
                    await expect(ledger).to_contain_text("To win $25.01", timeout=15000)
                    await expect(ledger).to_contain_text("EV before fees")
                    await expect(ledger).to_contain_text("$8.34")
                    await expect(
                        ledger.get_by_role("link", name="View capture")
                    ).to_have_count(0)
                    with self.connect() as db:
                        (row,) = committed_rows(db, campaign)
                        self.assertEqual(row["state"], "trade")
                        self.assertLessEqual(row["board_read_at"], row["decided_at"])
                    self.assertEqual(
                        await page.locator("body").evaluate(
                            "(body) => body.scrollWidth"
                        ),
                        390,
                    )
                    self.assertEqual(errors, [])
                    self.assertTrue(all(method == "GET" for method, _ in requests))
                    workspace = {
                        url.split("?", 1)[0].rsplit("/", 1)[-1]
                        for _, url in requests
                        if "/api/research/workspace/" in url
                    }
                    self.assertEqual(workspace, {"paper-trades"})
                finally:
                    stop.set()
                    allow_commit.set()
                    await asyncio.to_thread(worker.join, 6)
                    await browser.close()
