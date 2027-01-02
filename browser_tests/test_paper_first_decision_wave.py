"""Support can read a saved ticket only after commit."""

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
from psycopg import sql

from app.dashboard import receipt_audit
from app.dashboard.workspace_app import create_app
from app.research import experiment, paper_board, paper_result_worker
from app.storage import database_roles, paper_t10_trail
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
    worker_tick,
)


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class FirstDecisionBrowser(WaveFixture):
    async def test_assessed_window_and_blocked_capture_link_to_passive_receipt_audit(
        self,
    ):
        now = experiment.utc()
        target = now - timedelta(minutes=2)
        kickoff = target + timedelta(minutes=10)
        with self.connect() as db:
            database_roles.enable(db)
            campaign = fixture_campaign(db, target, live_net=True)
            db.execute(
                "UPDATE public.paper_first_decision_epoch SET board_active_at=%s",
                (target,),
            )
            game = seed_dashboard_wave(
                self, db, now, target, quotes=[("unverified", ".30", "5000")]
            )
            db.execute("""UPDATE public.ev_experiment_task SET state='missed',
                last_reason='sgo_account_usage_unreconciled' WHERE checkpoint='late' """)
            self.assertEqual(paper_board.publish(db), 0)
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
            revision = committed_rows(db, campaign)[0]["payload"]["window_evidence"][
                "assessment"
            ]["example"]["revision"]
            before = db.execute(
                """SELECT xmin FROM public.paper_t10_trail
                WHERE campaign_id=%s""",
                (campaign,),
            ).fetchone()

        provider = InjectedTestProvider()
        provider.database_mode = True
        provider.status = lambda: {}
        report = receipt_audit.report
        with (
            patch.dict(
                os.environ,
                {"PREDICT_DB_ROLE": database_roles.WEB, "PREDICT_DB_SOCKET": SOCKET},
            ),
            patch(
                "app.dashboard.paper_t10_api.connect",
                side_effect=lambda: connect(self.name),
            ),
            patch.object(
                receipt_audit,
                "report",
                side_effect=lambda scope: report(
                    scope, connector=lambda: connect(self.name)
                ),
            ),
        ):
            async with (
                TestServer(create_app(provider, owner())) as server,
                async_playwright() as pw,
            ):
                browser = await pw.chromium.launch(
                    executable_path=os.getenv("PREDICT_CI_CHROMIUM")
                )
                for width in (390, 1360):
                    page = await browser.new_page(
                        viewport=dict(width=width, height=844)
                    )
                    requests = []
                    page.on("request", lambda request: requests.append(request.method))
                    await page.goto(
                        str(
                            server.make_url(
                                "/admin?section=t-10&event_id="
                                + game["source_event_id"]
                            )
                        )
                    )
                    trail = page.locator("#trail-results > details")
                    await expect(trail).to_contain_text(
                        "Assessed in window, no qualifying offer"
                    )
                    await expect(
                        trail.get_by_role(
                            "heading", name="First and latest material assessment"
                        )
                    ).to_be_visible()
                    await expect(trail).to_contain_text(
                        "pregame window closed without trade"
                    )
                    await expect(trail).to_contain_text(
                        "sgo account usage unreconciled"
                    )
                    self.assertEqual(
                        await page.locator("body").evaluate(
                            "(body) => body.scrollWidth"
                        ),
                        width,
                    )
                    await trail.get_by_role(
                        "link", name="Trace offer revision " + revision
                    ).click()
                    await expect(
                        page.get_by_role("heading", name="Paper outcomes")
                    ).to_be_visible()
                    await expect(
                        page.get_by_role("link", name="Return to T−10 trail")
                    ).to_be_visible()
                    await expect(
                        page.get_by_role(
                            "heading", name="Assessed in window, no qualifying offer"
                        )
                    ).to_be_visible()
                    await expect(
                        page.get_by_role(
                            "heading", name="Protected SportsGameOdds capture"
                        )
                    ).to_be_visible()
                    self.assertEqual(
                        await page.locator("body").evaluate(
                            "(body) => body.scrollWidth"
                        ),
                        width,
                    )
                    self.assertEqual(set(requests), {"GET"})
                    await page.close()
                await browser.close()
        with self.connect() as db:
            self.assertEqual(
                db.execute(
                    """SELECT xmin FROM public.paper_t10_trail
                WHERE campaign_id=%s""",
                    (campaign,),
                ).fetchone(),
                before,
            )

    async def test_unavailable_games_link_to_expired_quote_and_read_timeout_in_admin(
        self,
    ):
        now = experiment.utc()
        target = now - timedelta(seconds=1)
        with self.connect() as db:
            database_roles.enable(db)
            campaign = fixture_campaign(db, target)
            db.execute(
                "UPDATE public.paper_first_decision_epoch SET board_active_at=%s",
                (target,),
            )
            game = seed_dashboard_wave(self, db, now - timedelta(seconds=25), target)
            slow = seed_dashboard_wave(
                self,
                db,
                now,
                target,
                variant=("slow-audit", "Boston Celtics", "Miami Heat"),
            )
            paper_t10_trail.record_attempts(
                db,
                [
                    dict(
                        source_event_id=game["source_event_id"],
                        native_event_id="fixture-native-event",
                        market_id="selected-sibling-market",
                        starts_at=game["starts_at"],
                        selected_at=target,
                        reason="ended_before_dispatch",
                    )
                ],
            )
        read = paper_board.paper_offers

        def time_out_one(connection, **kwargs):
            if kwargs["game"][0] == slow["source_event_id"]:
                connection.execute("SET LOCAL statement_timeout='75ms'")
                connection.execute("SELECT pg_sleep(0.5)")
                raise AssertionError("PostgreSQL did not cancel the slow read")
            return read(connection, **kwargs)

        with patch.object(paper_board, "paper_offers", side_effect=time_out_one):
            self.assertIn(
                "last_committed_at", await asyncio.to_thread(worker_tick, self.connect)
            )
        with self.connect() as db:
            decisions = {
                row["source_event_id"]: row for row in committed_rows(db, campaign)
            }
        decision = decisions[game["source_event_id"]]
        timeout = decisions[slow["source_event_id"]]
        observed = decision["payload"]["board"]["observed"]
        provider = InjectedTestProvider()
        provider.database_mode = True
        provider.status = lambda: {}
        with (
            patch.dict(
                os.environ,
                {"PREDICT_DB_ROLE": database_roles.WEB, "PREDICT_DB_SOCKET": SOCKET},
            ),
            patch(
                "app.dashboard.research_workspace_api.connect",
                side_effect=lambda: connect(self.name),
            ),
            patch(
                "app.dashboard.paper_t10_api.connect",
                side_effect=lambda: connect(self.name),
            ),
        ):
            async with (
                TestServer(create_app(provider, owner())) as server,
                async_playwright() as pw,
            ):
                browser = await pw.chromium.launch(
                    executable_path=os.getenv("PREDICT_CI_CHROMIUM")
                )
                page = await browser.new_page(viewport=dict(width=390, height=844))
                await page.goto(
                    str(server.make_url(f"/experiments?campaign={campaign}&view=audit"))
                )
                game = page.locator(
                    f"[data-first-decision-game='{decision['game_id']}']"
                )
                await expect(game).to_contain_text(observed["posted_odds"])
                await game.get_by_text("Decision details", exact=True).click()
                from urllib.parse import urlsplit

                support_url = page.url
                await game.get_by_role("link", name="Capture log").click()
                await expect(
                    page.get_by_role("link", name="Return to Support")
                ).to_have_attribute(
                    "href",
                    urlsplit(support_url).path + "?" + urlsplit(support_url).query,
                )
                await expect(
                    page.get_by_role("heading", name="T−10 trail")
                ).to_be_visible()
                trail = page.locator("#trail-results > details")
                await expect(trail).to_have_count(1)
                await expect(trail).to_contain_text(observed["posted_odds"])
                await expect(trail).to_contain_text("Valid until")
                attempts = trail.locator("details")
                await attempts.get_by_text("Novig book requests", exact=True).click()
                await expect(
                    attempts.get_by_role("heading", name="selected-sibling-market")
                ).to_be_visible()
                await expect(
                    attempts.get_by_text("ended before dispatch", exact=True)
                ).to_be_visible()
                self.assertEqual(
                    await page.locator("body").evaluate("(body) => body.scrollWidth"),
                    390,
                )
                response = await page.request.get(
                    str(
                        server.make_url(
                            "/api/admin/t-10?event_id=" + decision["source_event_id"]
                        )
                    )
                )
                self.assertTrue(response.ok)
                value = await response.json()
                (row,) = value["rows"]
                self.assertEqual(row["posted_odds"], observed["posted_odds"])
                self.assertEqual(
                    experiment.stamp(row["valid_until"]),
                    experiment.stamp(
                        observed.get("valid_until") or observed["confirmation_until"]
                    ),
                )
                self.assertEqual(value["provider_requests"], 0)
                self.assertEqual(
                    (
                        await page.request.get(
                            str(server.make_url("/api/admin/t-10?target_at=tomorrow"))
                        )
                    ).status,
                    422,
                )
                await page.goto(
                    str(server.make_url(f"/experiments?campaign={campaign}&view=audit"))
                )
                slow_game = page.locator(
                    f"[data-first-decision-game='{timeout['game_id']}']"
                )
                await expect(slow_game).to_contain_text(
                    "dashboard evidence read timeout"
                )
                await slow_game.get_by_text("Decision details", exact=True).click()
                await slow_game.get_by_role("link", name="Capture log").click()
                await expect(trail).to_have_count(1)
                await expect(trail).to_contain_text(
                    "The committed offer read timed out"
                )
                await expect(
                    trail.get_by_text("decision read", exact=True)
                ).to_be_visible()
                response = await page.request.get(
                    str(
                        server.make_url(
                            "/api/admin/t-10?event_id=" + timeout["source_event_id"]
                        )
                    )
                )
                self.assertTrue(response.ok)
                (row,) = (await response.json())["rows"]
                self.assertEqual(
                    (row["skip_reason"], row["missing_stage"]),
                    ("dashboard_evidence_read_timeout", "decision_read"),
                )
                await browser.close()

    async def test_support_refresh_reads_only_committed_tickets(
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
        stop, saving, allow_commit, committed = (Event() for _ in range(4))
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
                await page.goto(
                    str(server.make_url(f"/admin?section=support&campaign={campaign}"))
                )
                empty = page.get_by_text("No saved decisions in this selection.")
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

                def on_status(_, status):
                    if status.get("last_committed_at"):
                        committed.set()

                worker = Thread(
                    target=paper_result_worker.run_dashboard_decisions,
                    args=(stop,),
                    kwargs={"connector": collector, "report": on_status},
                )
                worker.start()
                try:
                    self.assertTrue(await asyncio.to_thread(saving.wait, 8))
                    with self.connect() as db:
                        self.assertEqual(committed_rows(db, campaign), [])
                    await expect(empty).to_be_visible()
                    allow_commit.set()
                    self.assertTrue(await asyncio.to_thread(committed.wait, 8))
                    await page.reload()
                    ledger = page.locator("#evidence")
                    await expect(
                        ledger.locator("dt:text-is('To win') + dd")
                    ).to_have_text("$25.01", timeout=15000)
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
                    self.assertEqual(workspace, set())
                finally:
                    stop.set()
                    allow_commit.set()
                    await asyncio.to_thread(worker.join, 6)
                    await browser.close()
