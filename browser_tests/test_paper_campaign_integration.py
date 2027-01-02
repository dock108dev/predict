"""Support resolves historical bookmarks without making collection or trading requests."""

import os
from datetime import timedelta, timezone
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import urlencode

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect
from psycopg import sql

from app.dashboard.workspace_app import create_app
from app.research import experiment, paper_board
from app.storage import database_roles
from app.storage.store import connect, hashed
from tests.current_fixture import InjectedTestProvider
from tests.latest_board_fixture import LatestBoardFixture, SOCKET
from tests.test_current_state import owner
from tests.test_paper_first_decision_wave_sql import (
    fixture_campaign,
    seed_dashboard_wave,
)


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class SupportIntegration(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            database_roles.enable(db)
            db.execute("""TRUNCATE availability_run, paper_rule, ev_experiment_game, paper_campaign,
                native_trading_offer, native_trading_snapshot, current_event, sgo_quote_revision CASCADE""")

    async def test_old_bookmarks_open_only_the_exact_campaign_and_ticket(self):
        at = experiment.utc()
        target = at - timedelta(minutes=2)
        kickoff = target + timedelta(minutes=10)
        with TemporaryDirectory() as folder, self.connect() as db:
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

            ticket = db.execute(
                """SELECT payload#>>'{tickets,0,id}' AS id FROM paper_first_decision
                    WHERE campaign_id=%s AND state='trade'""",
                (campaign,),
            ).fetchone()["id"]
            other = fixture_campaign(db, target, name="Similar campaign", live_net=True)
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
                    methods = []
                    page.on("request", lambda request: methods.append(request.method))
                    base = "/experiments?campaign=" + campaign
                    await page.goto(str(server.make_url(base)))
                    evidence = page.locator("#evidence")
                    await expect(evidence).to_contain_text(ticket)
                    await expect(evidence).to_contain_text("pass")
                    await expect(evidence).to_contain_text("Awaiting result")
                    assert "/admin?section=support&campaign=" in page.url
                    assert (
                        await page.locator("body").evaluate("body => body.scrollWidth")
                        == width
                    )
                    await page.goto(
                        str(server.make_url(base + "&view=ledger&trade=" + ticket))
                    )
                    await expect(page.locator("#message")).to_contain_text(
                        "Evidence cutoff"
                    )
                    await expect(
                        evidence.locator("[data-first-decision-game]")
                    ).to_have_count(1)
                    await expect(evidence).to_contain_text(ticket)
                    await expect(
                        page.get_by_text("Result source and recorded occurrence")
                    ).to_be_visible()
                    await page.get_by_text("Decision details", exact=True).click()
                    await expect(evidence).to_contain_text("win_profit_usd")
                    await page.goto(
                        str(
                            server.make_url(
                                f"/research?section=experiments&campaign={other}&ticket={ticket}"
                            )
                        )
                    )
                    await expect(page.locator("#message")).to_contain_text(
                        "No such ticket"
                    )
                    await expect(evidence).to_be_empty()
                    assert set(methods) == {"GET"}
                    await page.close()
            await browser.close()

    async def test_offer_incident_recovery_and_export_preserve_original_period(self):
        from app.storage import market_opportunities
        from app.storage.paper_control import command
        from tests.availability_fixture import legacy_control
        from tests.main_first_fixture import publish

        with self.connect() as db:
            publish(db, alternate=False)
            older = legacy_control(db, "start_markets", None)["run_id"]
            market_opportunities.maintain(db)
            command(db, "stop", older)
            market_opportunities.maintain(db)
            current = command(db, "enable", older, "0")["run_id"]
            market_opportunities.maintain(db, {"kalshi": {"requests": 0}})
            market_opportunities.maintain(db)
            command(db, "stop", current)
            market_opportunities.maintain(db)
            row = db.execute(
                """SELECT id,offer_id,evidence,observed_at FROM paper_revision_evidence
                    WHERE run_id=%s""",
                (current,),
            ).fetchone()
            (observation,) = db.execute(
                "SELECT id FROM availability_observation WHERE run_id=%s", (current,)
            ).fetchall()

        provider = InjectedTestProvider()
        provider.status = lambda: {}
        async with (
            TestServer(create_app(provider, owner())) as server,
            async_playwright() as runtime,
        ):
            browser = await runtime.chromium.launch(
                executable_path=os.getenv("PREDICT_CI_CHROMIUM")
            )
            page = await browser.new_page(viewport={"width": 320, "height": 844})
            page.set_default_timeout(5000)
            methods = []
            page.on("request", lambda request: methods.append(request.method))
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
                day = row["observed_at"].astimezone(timezone.utc).date().isoformat()
                daily = "/paper-trading?" + urlencode(
                    dict(panel="offers", start=day, end=day, offer=row["offer_id"])
                )
                entry = "/admin?" + urlencode(
                    dict(section="support", start=day, end=day, back=daily)
                )
                external = "/admin?" + urlencode(
                    dict(section="support", back="https://example.invalid/")
                )
                await page.goto(str(server.make_url(external)))
                await expect(page.locator("#return")).to_have_attribute(
                    "href", "/paper-trading"
                )
                await page.goto(str(server.make_url(entry)))
                await expect(
                    page.get_by_role("link", name="Inspect delivery, incidents")
                ).to_have_count(1)
                await page.get_by_role("link", name="Paper capacity").click()
                await expect(page.locator("#evidence")).to_contain_text(
                    "Outstanding reservations"
                )
                for width in (1280, 320):
                    await page.set_viewport_size({"width": width, "height": 844})
                    await expect(page.locator(".support-summary")).to_contain_text(
                        "Last consumed"
                    )
                    await expect(page.locator("#evidence")).to_contain_text(
                        "Allocated delivery"
                    )
                    assert (
                        await page.locator("body").evaluate("body => body.scrollWidth")
                        <= width
                    )
                await page.locator("#identity").fill(
                    row["observed_at"].astimezone(timezone.utc).date().isoformat()
                )
                await page.get_by_role("button", name="Find evidence").press("Enter")
                evidence = page.locator("#evidence")
                await expect(evidence).to_contain_text("markets-1")
                await expect(evidence).to_contain_text("markets-2")
                await page.locator("#kind").select_option("offer")
                await page.locator("#identity").fill(row["offer_id"])
                await page.get_by_role("button", name="Find evidence").click()
                await page.get_by_role("link", name="markets-2").click()
                await expect(evidence).to_contain_text(current)
                assert (
                    await page.locator("body").evaluate("body => body.scrollWidth")
                    == 320
                )
                href = await page.get_by_role(
                    "link", name="Export this selection"
                ).get_attribute("href")
                response = await page.request.get(str(server.make_url(href)))
                assert response.ok, await response.text()
                exported = await response.json()
                assert exported["revision"]["evidence"] == row["evidence"]
                assert exported["period"]["id"] == current
                assert (
                    exported["provider_requests"] == exported["orders_submitted"] == 0
                )
                digest = exported.pop("evidence_sha256")
                exported.pop("as_of")
                assert hashed(exported) == digest
                stale = await page.request.get(
                    str(server.make_url(href.replace(digest, "a" * 64)))
                )
                assert stale.status == 422
                assert "evidence changed" in (await stale.json())["error"]
                await expect(page.locator("#return")).to_have_attribute("href", daily)
                await page.get_by_role("link", name="Inspect period").click()
                await expect(evidence).to_contain_text("Recovered", ignore_case=True)
                if folder := os.getenv("PREDICT_REVIEW_SCREENS"):
                    await page.evaluate("document.fonts.ready")
                    for width, theme in [
                        (320, "dark"),
                        (768, "light"),
                        (1280, "light"),
                    ]:
                        await page.set_viewport_size({"width": width, "height": 844})
                        await page.evaluate(
                            "t=>document.documentElement.dataset.theme=t", theme
                        )
                        assert (
                            await page.locator("body").evaluate(
                                "body => body.scrollWidth"
                            )
                            == width
                        )
                        await page.screenshot(
                            path=Path(folder) / f"support-{width}.png", full_page=True
                        )
                await page.get_by_role(
                    "link", name="Inspect affected offers"
                ).first.click()
                await expect(evidence).to_contain_text("Revision " + str(row["id"]))
                await page.goto(
                    str(
                        server.make_url(
                            f"/admin?section=support&observation={observation['id']}&run={older}"
                        )
                    )
                )
                await expect(page.locator("#message")).to_contain_text(
                    "different period"
                )
                await expect(evidence).to_be_empty()
                assert set(methods) == {"GET"}
            await browser.close()
