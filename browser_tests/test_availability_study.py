"""The real same-origin Paper Trading controls and SQL report on a disposable database."""

import csv
from datetime import datetime, timezone
from functools import partial
from io import StringIO
import os
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect
from psycopg.types.json import Jsonb

from app.dashboard.workspace_app import create_app
from app.storage import database_roles
from app.storage.store import connect
from tests.current_fixture import InjectedTestProvider
from tests.latest_board_fixture import LatestBoardFixture, SOCKET
from tests.test_current_state import owner


async def check_layout(page, name):
    assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if folder := os.getenv("PREDICT_AVAILABILITY_SCREENSHOTS"):
        await page.screenshot(path=str(Path(folder) / (name + ".png")), full_page=True)


def main_grade(db, trade, state):
    """Project a retained grade and its correction after the disposable purchase."""
    terms = trade["execution"]["liquidity"]
    identity = "main-" + state
    if state == "win":
        db.execute("""INSERT INTO ev_experiment_record(id,kind,payload_bytes,payload,game_id)
            VALUES ('policy','policy',2,'{}',NULL),('schedule','schedule',2,'{}','game'),
            ('main-win','outcome',2,'{}','game'),('main-loss','outcome',2,'{}','game')""")
        db.execute("""INSERT INTO ev_experiment_game(id,policy_id,provider,source_event_id,event,
            discovered_at,first_observed_at,schedule_id,outcome_id)
            VALUES ('game','policy','sportsgameodds','sgo-game','{}',now(),now(),'schedule','main-win')""")
    else:
        db.execute(
            "UPDATE ev_experiment_game SET outcome_id='main-loss' WHERE id='game'"
        )
    grade = dict(
        state=state,
        result_head_id=identity,
        outcome_id=identity,
        home_score=5 if state == "win" else 3,
        away_score=4,
        observed_at=datetime.now(timezone.utc).isoformat(),
        staked_usd=terms["modeled_stake_usd"],
        expected_usd=terms["modeled_expected_profit_usd"],
        pnl_usd=terms["modeled_win_profit_usd"]
        if state == "win"
        else terms["modeled_loss_usd"],
    )
    db.execute(
        """UPDATE verified_paper_attempt SET grade=%s,game_id='game',schedule_id='schedule'
        WHERE observation_id=%s""",
        (Jsonb(grade), trade["observation_id"]),
    )


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class PaperReviewer(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            database_roles.enable(db)

    async def test_review_filters_rules_and_stop(self):
        from app.storage import market_opportunities, verified_paper
        from app.collection import availability_worker
        from tests.main_first_fixture import publish, transport, response, verify

        provider = InjectedTestProvider()
        provider.status = lambda: {}
        errors = []
        self.enterContext(patch("app.dashboard.research_api.connect", self.connect))
        async with (
            TestServer(create_app(provider, owner())) as server,
            async_playwright() as pw,
        ):
            browser = await pw.chromium.launch(
                executable_path=os.getenv("PREDICT_CI_CHROMIUM")
            )
            page = await browser.new_page(viewport=dict(width=360, height=844))
            page.set_default_timeout(7500)
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            home = str(server.make_url("/paper-trading"))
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

                async def capture(name):
                    await page.evaluate("document.fonts.ready")
                    for theme in ("light", "dark"):
                        await page.evaluate(
                            "(theme) => document.documentElement.dataset.theme = theme",
                            theme,
                        )
                        for width in (320, 390, 540, 768, 1280):
                            await page.set_viewport_size(dict(width=width, height=844))
                            await check_layout(page, f"{name}-{theme}-{width}")
                            if folder := os.getenv("PREDICT_REVIEW_SCREENS"):
                                await page.screenshot(
                                    path=Path(folder) / f"{name}-{theme}-{width}.png"
                                )

                await page.goto(home)
                await expect(
                    page.get_by_text("Automatic start pending", exact=True)
                ).to_be_visible()
                await capture("pending")
                from tests.availability_fixture import legacy_control

                with self.connect() as db:
                    legacy_control(db, "start_markets", None)
                await page.get_by_role("button", name="Refresh").click()
                authority = page.locator("#authority")
                await expect(authority).to_contain_text("Legacy Markets active")
                await expect(authority).to_contain_text("Worker · unavailable")
                await capture("legacy")

                async def controls():
                    await expect(authority.get_by_role("button")).to_have_count(0)
                    await page.get_by_role(
                        "link", name="Paper Trading controls"
                    ).click()
                    await expect(page.locator("#paper-control")).to_be_visible()

                await controls()
                await page.get_by_role("button", name="Stop legacy Markets").click()
                await expect(page.locator("#paper-actions")).to_contain_text("Off")
                await capture("stopped")
                # A page loaded before the upgrade can still submit a stale command.
                assert (
                    await page.evaluate("""async () => (await fetch('/api/research/workspace/availability',
                    {method:'POST',headers:{'Content-Type':'application/json'},
                     body:JSON.stringify({action:'start_markets',expected_run:null})})).status""")
                    == 405
                )
                await page.reload()
                await page.get_by_role("button", name="Enable", exact=True).press(
                    "Enter"
                )
                dialog = page.get_by_role("dialog")
                await expect(dialog).to_contain_text("sportsbook credits")
                await dialog.get_by_role("button", name="Enable Paper Trading").click()
                await expect(
                    page.get_by_role("button", name="Stop Paper Trading")
                ).to_be_visible()
                await page.get_by_role("link", name="View Paper Trading").click()
                await expect(
                    page.get_by_text("No eligible offers recorded", exact=False)
                ).to_be_visible()
                await capture("empty")
                with self.connect() as db:
                    publish(db)
                    market_opportunities.maintain(db, {"kalshi": {"requests": 0}})
                    assert not db.execute(
                        "SELECT 1 FROM availability_observation"
                    ).fetchone()
                await page.get_by_role("button", name="Refresh").click()
                rows = page.locator(".market-interval")
                await expect(rows).to_have_count(2)
                await expect(page.locator(".review-counts")).to_contain_text("Eligible")
                await expect(
                    page.get_by_role("link", name="Inspect purchase-range gaps")
                ).to_have_count(0)
                first_check = rows.first
                await expect(first_check).to_contain_text("Local check passed")
                await expect(first_check).to_contain_text("Local only")
                await expect(first_check).not_to_contain_text("Independently verified")
                await capture("deferred")
                await page.get_by_role("link", name="Audit", exact=True).click()
                await expect(
                    page.get_by_role("link", name="Inspect purchase-range gaps")
                ).to_be_visible()
                await page.get_by_role("link", name="Offers", exact=True).click()
                await expect(rows).to_have_count(2)
                with self.connect() as db:
                    market_opportunities.maintain(db)
                    async with transport(response) as native:
                        await verify(db, native)
                        job = verified_paper.claim(db, "kalshi")
                        assert job
                        await availability_worker._verify_one(db, native, job)
                    trade = db.execute(
                        "SELECT * FROM verified_paper_attempt WHERE status='filled'"
                    ).fetchone()
                    assert trade
                    main_grade(db, trade, "win")

                await page.get_by_role("button", name="Refresh").click()
                await expect(rows.filter(has_text="Alternate")).to_contain_text(
                    "A verified main took priority"
                )
                await expect(rows).to_have_count(2)
                await expect(first_check).to_contain_text("% checked")
                await expect(first_check).not_to_contain_text("Local only")
                await capture("offers")
                # The capture ends at desktop width. The first offer must
                # fit without scrolling through the status and filters.
                await expect(first_check).to_be_in_viewport(ratio=1)
                await expect(
                    page.get_by_role("searchbox", name="Game or selection")
                ).to_be_visible()
                with self.connect() as db:
                    exact = db.execute(
                        "SELECT offer_id FROM market_opportunity_revision ORDER BY id LIMIT 1"
                    ).fetchone()["offer_id"]
                await page.goto(str(server.make_url("/?board_venue=kalshi")))
                offer = page.locator("#dashboard-rows tr[data-offer-revision]").first
                await offer.locator("[data-exact-quote]").first.click()
                history_link = page.get_by_role("link", name="Paper history")
                href = await history_link.get_attribute("href")
                assert href.startswith("/paper-trading?offer=")
                await history_link.click()
                await expect(rows).to_have_count(1)
                assert "run=" not in page.url and "panel=audit" in page.url
                await expect(rows).to_contain_text("Furthest stage")
                await page.go_back()
                await expect(history_link).to_have_attribute("href", href)
                await page.goto(home + "?offer=" + exact)
                await expect(rows).to_have_count(1)
                await page.get_by_role("link", name="Clear filters").click()
                await expect(rows).to_have_count(2)
                coverage = page.get_by_text(
                    "Coverage, decisions and API usage", exact=True
                )
                await coverage.press("Enter")
                await expect(page.get_by_text("No independent census")).to_be_visible()
                await expect(
                    page.get_by_text("Known credits", exact=False)
                ).to_be_visible()
                await coverage.press("Enter")
                api = str(server.make_url("/api/paper-trading/history"))
                chosen = rows.filter(has_text="Filled")
                summary = chosen
                await summary.press("Enter")
                await expect(page.locator(".reading-pane")).to_contain_text("Kalshi")
                await expect(page.locator(".reading-pane")).to_contain_text("Win")
                await capture("evidence")
                await page.get_by_role("button", name="Refresh").click()
                # The open row is already visible in the old report. Wait for the
                # replacement read before checking restoration and editing filters.
                await expect(page.locator("#feedback")).to_have_text("")
                await expect(chosen).to_have_attribute("aria-pressed", "true")
                await page.get_by_text("Filters & sort").click()
                await page.get_by_label("Latest outcome").select_option("unselected")
                await page.get_by_role("button", name="Apply filters").click()
                await expect(rows).to_have_count(1)
                await expect(rows).to_contain_text("Qualified but unselected")
                async with page.expect_download() as download:
                    await page.get_by_role("link", name="Filtered CSV").click()
                path = await (await download.value).path()
                matches = list(csv.DictReader(StringIO(path.read_text())))
                assert [row["outcome"] for row in matches] == ["unselected"]
                await page.go_back()
                await expect(chosen).to_have_attribute("aria-pressed", "true")
                await page.get_by_role("link", name="Game decisions").click()
                decision = page.locator(".paper-decision")
                await expect(decision).to_have_count(1)
                await expect(decision).to_have_attribute("aria-pressed", "true")
                await page.get_by_role("link", name="View trade").click()
                await expect(page.locator(".portfolio-trade")).to_contain_text("Win")
                await page.get_by_role("link", name="Results", exact=True).click()
                await expect(page.locator("#report")).to_contain_text("$10.83")
                assert "game=" in page.url
                await capture("results")
                await page.get_by_role("link", name="Settings", exact=True).click()
                await capture("settings")
                await page.get_by_label("Minimum odds").fill("0")
                await page.get_by_role("button", name="Preview changes").click()
                await expect(
                    page.locator(".review-editor [role=status]")
                ).to_contain_text("Preview unavailable")
                await page.get_by_role("button", name="Discard draft").click()
                await page.get_by_label("Minimum EV (%)").fill("99.00")
                await page.get_by_label("Alternate opens (min)").fill("10")
                await page.get_by_role("button", name="Preview changes").click()
                await expect(page.locator(".review-preview")).to_contain_text(
                    "2 retained revisions"
                )
                await page.get_by_role(
                    "button", name="Apply to future decisions"
                ).click()
                await expect(
                    page.get_by_text("Future triggers · Version 1")
                ).to_be_visible()
                # Both lines received checks under version 0. The rule change
                # retains the interval without reopening the purchased game.
                with self.connect() as db:
                    market_opportunities.maintain(db)
                # Version 1 excludes the main on EV and the alternate on time.
                # The default list retains only eligible version 0 observations.
                await page.goto(home)
                await expect(rows).to_have_count(2)
                await expect(rows.filter(has_text="No check expected")).to_have_count(0)
                await page.goto(home + "?rule_id=1")
                await expect(
                    page.get_by_text("No eligible offers recorded", exact=False)
                ).to_be_visible()
                await page.get_by_role("link", name="Audit all positives").click()
                # Four revisions belong to two distinct opportunities.
                await expect(rows).to_have_count(4)
                await expect(page.locator(".review-counts strong").first).to_have_text(
                    "2"
                )
                await expect(
                    page.locator(".experiment-nav [aria-current]")
                ).to_have_text("Audit")
                await page.get_by_text("How an offer becomes a trade").press("Enter")
                await expect(page.locator(".offer-flow")).to_contain_text(
                    "window comes before independent verification"
                )
                await capture("workflow")
                scope = home + "?panel=audit&rule_id=1&checked="
                await page.goto(scope + "both")
                # Taking screenshots can outlast the fixture's verifier heartbeat.
                # Check membership independently of the coverage warning.
                await expect(page.locator(".review-counts strong").first).to_have_text(
                    "0"
                )
                await expect(rows).to_have_count(0)
                await page.goto(scope + "missing")
                await expect(rows).to_have_count(2)
                await expect(page.locator(".review-counts")).to_contain_text("0 / 2")
                await expect(rows.first).not_to_contain_text("Rule 1")
                early = rows.filter(has_text="Alternate window had not opened")
                await expect(early).to_contain_text("Screened out")
                await expect(early).to_contain_text("No check expected")
                await expect(early).not_to_contain_text("Execution failed")
                await expect(rows.filter(has_text="Main ·")).to_contain_text(
                    "EV below the trigger"
                )
                await capture("audit")
                await expect(first_check).not_to_contain_text(
                    "Earlier conclusive check"
                )
                await rows.first.press("Enter")
                await page.get_by_role("button", name="Timeline").click()
                await expect(page.get_by_role("dialog")).to_contain_text(
                    "Outside filters"
                )
                await expect(page.get_by_role("dialog")).to_contain_text("Check saved")
                await page.keyboard.press("Escape")
                async with page.expect_download() as download:
                    await page.get_by_role("link", name="Filtered CSV").click()
                path = await (await download.value).path()
                matches = list(csv.DictReader(StringIO(path.read_text())))
                assert len(matches) == 2
                assert any(
                    record["outcome"] == "screened_out"
                    and record["reason"] == "alternate_not_open"
                    for record in matches
                )
                for record in matches:
                    assert (
                        record["covered"]
                        == record["verified"]
                        == record["filled"]
                        == "False"
                    )
                    assert (
                        record["attempt_count"] == "0"
                        and record["revision_count"] == "1"
                    )
                await page.get_by_role("link", name="Clear filters").click()
                await expect(rows.get_by_text("Filled", exact=True)).to_have_count(1)

                async def lose_stop_reply(route):
                    response = await route.fetch()
                    assert response.ok
                    await route.abort()

                await controls()
                await page.route("**/api/admin/paper-trading", lose_stop_reply, times=1)
                await page.get_by_role("button", name="Stop Paper Trading").click()
                await expect(
                    page.get_by_role("button", name="Enable", exact=True)
                ).to_be_visible()
                await expect(page.locator("#paper-notice")).to_contain_text(
                    "Command unconfirmed"
                )
                await page.get_by_role("link", name="View Paper Trading").click()
                await page.get_by_role("link", name="Purchases").click()
                await expect(rows).to_have_count(1)
                with self.connect() as db:
                    main_grade(db, trade, "loss")
                await page.reload()
                await expect(page.locator("#feedback")).to_contain_text(
                    "history changed"
                )
                await capture("stale")
                await page.get_by_role("button", name="Retry Paper Trading").click()
                await expect(rows).to_contain_text("Loss")
                await page.route(
                    api + "*",
                    lambda route: route.fulfill(status=503, json={"error": "Offline"}),
                    times=1,
                )
                await page.reload()
                await expect(
                    page.get_by_role("button", name="Retry Paper Trading")
                ).to_be_visible()
                await capture("error")
                await page.get_by_role("button", name="Retry Paper Trading").click()
                await expect(rows).to_contain_text("Loss")
                await page.get_by_role("link", name="Results", exact=True).click()
                await expect(page.locator("#report")).to_contain_text("-$10.00")
                await page.get_by_role("link", name="Settled · 1").click()
                await page.locator(".portfolio-trade").press("Enter")
                settled_url = page.url
                await page.get_by_role("button", name="Timeline").click()
                await page.get_by_role(
                    "link", name="Open exact record in Support"
                ).click()
                assert "observation=" + str(trade["observation_id"]) in page.url
                grades = page.locator("article").filter(
                    has=page.get_by_role("heading", name="Grades and corrections")
                )
                await expect(grades.locator("summary")).to_have_count(2)
                await expect(grades.locator("summary").first).to_contain_text("$10.83")
                await expect(grades.locator("summary").last).to_contain_text("-$10.00")
                await page.get_by_role("link", name="Return to Paper Trading").click()
                assert page.url == settled_url
                await expect(page.locator(".portfolio-trade")).to_contain_text("Loss")
                await page.get_by_role("link", name="Results", exact=True).click()
                await controls()
                await page.get_by_role("button", name="Enable", exact=True).click()
                await (
                    page.get_by_role("dialog")
                    .get_by_role("button", name="Enable Paper Trading")
                    .click()
                )
                await expect(
                    page.get_by_role("button", name="Stop Paper Trading")
                ).to_be_visible()
                await page.goto(home + "?panel=results")
                await expect(page.locator("#report")).to_contain_text("-$10.00")
                await self.check_dispatch_labels(page, api, home)
                assert not errors
            await browser.close()

    async def check_dispatch_labels(self, page, api, home):
        # Synthetic response variants retain a numeric EV to catch a misleading
        # “Checked” price when one leg or the independent verdict is missing.
        async def incomplete(route):
            report = await (await route.fetch()).json()
            rows = report["market_opportunities"]["rows"]
            for row, both in zip(rows, (True, False), strict=True):
                attempt = row["revisions"][0]["attempts"][0]
                assert attempt["checked_modeled_net_ev"] is not None
                outcome = "inconclusive" if both else "blocked"
                row.update(
                    covered=both,
                    verified=False,
                    filled=False,
                    outcome=outcome,
                    reason="interrupted",
                )
                attempt.update(
                    both=both, conclusive=False, qualified=False, outcome=outcome
                )
                if not both:
                    attempt["sportsbook_requested_at"] = None
            await route.fulfill(json=report)

        await page.route(api + "*", incomplete, times=1)
        await page.goto(home + "?panel=offers&rule_id=0")
        summaries = page.locator(".market-interval")
        await expect(summaries).to_have_count(2)
        await expect(summaries.first).to_contain_text("Both sent")
        await expect(summaries.first).to_contain_text("No verdict")
        await expect(summaries.last).to_contain_text("Exchange only")
        await expect(summaries.filter(has_text="Checked ")).to_have_count(0)


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class DeliveryJourney(LatestBoardFixture):
    async def test_delivery_halt_and_historical_return(self):
        import json
        from app.collection.runtime_work import QUOTE_LANE_PROVIDERS
        from app.storage import market_delivery, market_opportunities, paper_control
        from tests.main_first_fixture import now, publish

        provider = InjectedTestProvider()
        provider.status = lambda: {}
        errors = []
        with self.connect() as db:
            database_roles.enable(db)
            publish(db, alternate=False)
            rid = paper_control.command(db, "enable", None, "0")["run_id"]
        self.enterContext(patch("app.dashboard.research_api.connect", self.connect))
        async with (
            TestServer(create_app(provider, owner())) as server,
            async_playwright() as pw,
        ):
            browser = await pw.chromium.launch(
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
                for stopped, width in enumerate((1280, 360), start=1):
                    page = await browser.new_page(
                        viewport=dict(width=width, height=844)
                    )
                    page.set_default_timeout(9000)
                    page.on("pageerror", lambda exc: errors.append(str(exc)))
                    home = str(
                        server.make_url("/paper-trading?panel=offers&venue=kalshi")
                    )
                    authority = page.locator("#authority")
                    report = page.locator("#report")
                    await page.clock.install()
                    await page.goto(home)
                    await expect(report).to_contain_text("No eligible offers recorded")
                    await expect(report.locator(".review-counts strong")).to_have_text(
                        ["0", "—", "—", "—", "0"]
                    )
                    await expect(report).not_to_contain_text("still being processed")
                    await expect(authority).to_contain_text("Worker ·")
                    await expect(authority).not_to_contain_text("seconds behind")
                    # An aged packet alerts and clears without a history read
                    # or a reload of an unsent search.
                    search = report.locator('input[type="search"]')
                    await search.fill("draft")
                    with self.connect() as db:
                        db.execute(
                            "UPDATE market_delivery SET accepted_at=now()-interval '35 seconds' WHERE run_id=%s",
                            (rid,),
                        )
                    await page.clock.fast_forward(16000)
                    await expect(authority).to_contain_text("seconds behind")
                    with self.connect() as db:
                        db.execute(
                            "UPDATE market_delivery SET accepted_at=now() WHERE run_id=%s",
                            (rid,),
                        )
                    await page.clock.fast_forward(16000)
                    await expect(authority).not_to_contain_text("seconds behind")
                    await expect(search).to_have_value("draft")
                    with self.connect() as db:
                        db.execute(
                            "UPDATE availability_run SET worker_at=now() WHERE id=%s",
                            (rid,),
                        )
                        with patch.object(
                            market_delivery,
                            "_apply",
                            side_effect=AttributeError("private input"),
                        ):
                            assert market_opportunities.maintain(db)
                    await page.route(
                        "**/api/paper-trading/history*",
                        lambda route: route.abort(),
                        times=1,
                    )
                    await page.get_by_role("button", name="Refresh").click()
                    await expect(page.locator("#feedback")).to_contain_text(
                        "History refresh failed"
                    )
                    await expect(authority).to_contain_text("Worker · fresh")
                    await expect(authority).to_contain_text("New checks · Blocked")
                    await expect(authority).to_contain_text("Offer delivery halted")
                    await page.get_by_role("button", name="Retry Paper Trading").click()
                    await expect(report).to_contain_text("Coverage gaps in this range")
                    await expect(report).not_to_contain_text("Delivery halted")
                    await check_layout(page, f"halt-{width}")
                    await authority.get_by_role(
                        "link", name="Inspect halt in Support"
                    ).press("Enter")
                    evidence = page.locator("#evidence")
                    await expect(evidence).to_contain_text(rid)
                    await expect(evidence).to_contain_text("Rolled back")
                    await expect(evidence).to_contain_text("Missed offers unknown")
                    await expect(evidence).not_to_contain_text("0 missed")
                    await expect(evidence).to_contain_text("Consumed 0")
                    await expect(evidence).to_contain_text("UTC")
                    await check_layout(page, f"halt-support-{width}")
                    await expect(
                        page.get_by_role("link", name="T−10 trail")
                    ).to_have_count(0)
                    await expect(
                        page.get_by_role("option", name="Campaign ID")
                    ).to_have_count(0)
                    direct = page.url
                    async with page.expect_download() as download:
                        await page.get_by_role(
                            "link", name="Export this selection"
                        ).click()
                    saved = (await (await download.value).path()).read_text()
                    assert "private input" not in saved
                    snapshot = json.loads(saved)
                    assert (
                        snapshot["delivery"]["gap"]["context"]["operation"] == "packet"
                    )
                    assert snapshot["gaps"][0]["missed"] is None
                    await page.get_by_role(
                        "link", name="Return to Paper Trading"
                    ).click()
                    await expect(page).to_have_url(home)
                    await expect(authority).to_contain_text("Offer delivery halted")
                    await expect(authority.get_by_role("button")).to_have_count(0)
                    await page.get_by_role(
                        "link", name="Paper Trading controls"
                    ).click()
                    controls = page.locator("#paper-control")
                    await expect(controls).to_contain_text("Enabled")
                    await page.route(
                        "**/api/paper-trading/state",
                        lambda route: route.abort(),
                        times=1,
                    )
                    await page.get_by_role("button", name="Reload settings").click()
                    await expect(controls).to_contain_text("Current state unknown")
                    async with page.expect_request(
                        lambda req: (
                            req.method == "POST"
                            and req.url.endswith("/api/admin/paper-trading")
                        )
                    ) as stop:
                        await controls.get_by_role(
                            "button", name="Stop Paper Trading"
                        ).click()
                    assert (await stop.value).post_data_json == {
                        "action": "stop",
                        "expected_run": rid,
                    }
                    await expect(controls).to_contain_text("Off")
                    with self.connect() as db:
                        lanes = {
                            name: dict(state="receiving")
                            for name in QUOTE_LANE_PROVIDERS
                        }
                        db.execute(
                            "UPDATE data_runtime SET heartbeat_at=now(),status=%s",
                            (Jsonb(dict(worker_health=dict(quote_lanes=lanes))),),
                        )
                        # Align the fixture runtime clock with this heartbeat.
                        self.at = now()
                        rid = paper_control.command(db, "enable", rid, "0")["run_id"]
                        db.execute(
                            "UPDATE availability_run SET worker_at=%s WHERE id=%s",
                            (now(), rid),
                        )
                    await page.goto(direct)
                    await expect(evidence).to_contain_text(
                        "Delivery halted in this stopped period"
                    )
                    await expect(
                        page.get_by_role("button", name="Stop Paper Trading")
                    ).to_have_count(0)
                    await page.get_by_role(
                        "link", name="Return to Paper Trading"
                    ).click()
                    await expect(report).to_contain_text("Coverage gaps in this range")
                    await expect(report).not_to_contain_text("delivery halted")
                    await expect(authority).to_contain_text("Worker · fresh")
                    await expect(authority).to_contain_text("New checks · Ready")
                    await expect(page.locator(".study-warning")).to_have_count(0)
                    await check_layout(page, f"recovered-{width}")
                    await report.get_by_role("link", name="Coverage gaps").click()
                    group = evidence.locator("details").filter(
                        has_text="Period stopped"
                    )
                    await expect(group).to_have_count(1)
                    await expect(group.locator("summary")).to_contain_text(
                        "delivery AttributeError"
                    )
                    await expect(group.locator("p")).to_have_count(stopped)
                    await expect(evidence).not_to_contain_text("No recovery recorded")
                    await page.close()
            await browser.close()
        assert not errors
