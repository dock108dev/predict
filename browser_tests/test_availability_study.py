"""The real same-origin experiment controls and SQL report on a disposable database."""

import csv
from datetime import datetime, timedelta, timezone
from functools import partial
from io import StringIO
import os
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect
from psycopg.types.json import Jsonb

from app.dashboard.workspace_app import create_app
from app.storage import database_roles
from app.storage.store import connect
from tests.current_fixture import InjectedTestProvider
from tests.latest_board_fixture import LatestBoardFixture, SOCKET
from tests.test_current_state import owner


def seed(db, run):
    at = datetime.now(timezone.utc)
    old = dict(
        best_price="0.5",
        posted_odds="+100",
        effective_odds="-108",
        best_level_quantity="24",
        available_native_quantity="24",
        modeled_native_quantity="52",
        modeled_average_price="1/2",
        modeled_purchase_usd="26",
        modeled_stake_usd="27",
        modeled_fee_usd="1",
        modeled_win_profit_usd="25",
        modeled_net_ev="41/1000",
        modeled_expected_profit_usd="1107/1000",
    )
    episode = uuid4()
    ids = {}
    for i, state in enumerate(
        ("confirmed", "edge_below_threshold", "inconclusive", "pending")
    ):
        venue = "kalshi" if i < 2 else "polymarket_us"
        labels = [(True, True), (False, False), (True, False), (True, None)][i]
        original = dict(
            record=dict(event=dict(sport="basketball")),
            row=dict(
                game="Toronto at Washington",
                canonical_game_id="test-game",
                league="NBA",
                family="moneyline",
                selection_label="Toronto",
                line_role="unknown" if i < 2 else "main",
                side="away",
                kickoff=(at + timedelta(hours=3)).isoformat(),
                liquidity=old,
            ),
            book=dict(
                market_id="nba-example",
                outcome_id="side-1",
                native_side="yes" if i < 2 else "Long",
                source_at=at.isoformat(),
                received_at=at.isoformat(),
                receipts=[dict(sha256="oldproof")],
            ),
            reference=dict(
                book="fanduel",
                probability="28107/52000",
                event_id="sgo-game",
                main_line_evidence=False,
                prices=[
                    dict(
                        venue="fanduel", event_id="sgo-game", side=side, alternate=flag
                    )
                    for side, flag in zip(("home", "away"), labels, strict=True)
                ],
            ),
        )
        if i == 1:
            original["below_threshold_at"] = (at - timedelta(minutes=2)).isoformat()
        if i < 2:
            result = dict(
                reason=state,
                price_available=True,
                sufficient_depth=True,
                edge_survives=i == 0,
                timely=True,
                flags=["sportsbook_moved"] if i else [],
                original_fair_ev="41/1000",
                book=dict(receipts=[dict(sha256="newproof")]),
                reference=dict(
                    book="fanduel", probability="27702/52000" if i else "28107/52000"
                ),
                liquidity=dict(
                    old,
                    best_level_quantity="60",
                    available_native_quantity="60",
                    modeled_net_ev="13/500" if i else "41/1000",
                    modeled_expected_profit_usd="702/1000" if i else "1107/1000",
                ),
            )
        else:
            result = (
                dict(reason="rate_limited", flags=["rate_limited"], timely=True)
                if i == 2
                else None
            )
        ids[state] = db.execute(
            """INSERT INTO public.availability_observation
           (run_id,selection_id,episode,venue,revision,original,change_reason,deadline,
            detected_at,committed_at,sent_at,response_at,persisted_at,disposition,result)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (
                run,
                venue,
                episode if i < 2 else uuid4(),
                venue,
                "revision-" + str(i),
                Jsonb(original),
                "reentry:outside_rule" if i == 1 else "initial",
                at + timedelta(hours=3),
                at,
                at,
                at + timedelta(milliseconds=17) if result else None,
                at + timedelta(milliseconds=201) if result else None,
                at + timedelta(milliseconds=250) if result else None,
                state,
                Jsonb(result) if result else None,
            ),
        ).fetchone()["id"]
    # The database stamps the commit phase after each insert. Place synthetic
    # transport clocks relative to that production timestamp.
    db.execute(
        """UPDATE public.availability_observation SET
          sent_at=committed_at+interval '17 milliseconds',
          response_at=committed_at+interval '201 milliseconds',
          persisted_at=committed_at+interval '250 milliseconds'
          WHERE run_id=%s AND result IS NOT NULL""",
        (run,),
    )
    db.execute(
        """INSERT INTO public.availability_gap(run_id,venue,reason,started_at,missed)
                   VALUES (%s,'kalshi','source_paused',clock_timestamp(),2)""",
        (run,),
    )
    db.execute(
        """INSERT INTO public.data_runtime(runtime_id,owner_pid,started_at,heartbeat_at,
            state,config,source_status,dispatch,status,fingerprint,paused_sources)
            VALUES ('study-test',1,clock_timestamp(),clock_timestamp(),'running','{}',
            '{}',true,%s,'test','["kalshi","novig"]')""",
        (
            Jsonb(
                dict(
                    worker_health=dict(
                        quote_lanes={
                            "kalshi_rest": dict(provider="kalshi", state="receiving"),
                            "polymarket_us_rest": dict(
                                provider="polymarket_us", state="receiving"
                            ),
                            "polymarket_us_stream": dict(
                                provider="polymarket_us", state="retrying"
                            ),
                            "sportsgameodds": dict(
                                provider="sportsgameodds", state="receiving"
                            ),
                        }
                    )
                )
            ),
        ),
    )
    db.execute(
        "UPDATE public.availability_run SET worker_at=clock_timestamp() WHERE id=%s",
        (run,),
    )
    return ids


def seed_limits(db, original_id):
    # The second observation received its book, then another consumer's
    # HTTP 429 prevented the listing request. Keep both clocks distinct.
    cases = [
        ("exchange_rate_limited", "book", "availability", "book"),
        ("local_cooldown", "events", "dashboard", "events"),
    ]
    ids = []
    for index, (reason, stage, consumer, endpoint) in enumerate(cases):
        at = datetime.now(timezone.utc) + timedelta(seconds=1 + index * 15)
        cooldown = dict(
            consumer=consumer,
            endpoint=endpoint,
            receipt_id=f"polymarket_us:{index}",
            status=429,
            requested_at=at.isoformat(),
            received_at=(at + timedelta(seconds=1)).isoformat(),
            until=(at + timedelta(seconds=11)).isoformat(),
            retry_after="10",
            backoff_seconds=1,
        )
        result = dict(
            reason=reason, flags=[reason], timely=True, stage=stage, cooldown=cooldown
        )
        row = db.execute(
            """INSERT INTO public.availability_observation
                (run_id,selection_id,episode,venue,revision,original,change_reason,deadline,
                 detected_at,sent_at,response_at,persisted_at,disposition,result)
               SELECT run_id,selection_id,episode,venue,%s,original,'quantity',deadline,
                      %s,%s,%s,%s,'inconclusive',%s
               FROM public.availability_observation WHERE id=%s RETURNING id""",
            (
                reason,
                at - timedelta(milliseconds=100),
                at,
                at + timedelta(milliseconds=500 if index else 1000),
                at + timedelta(milliseconds=1200),
                Jsonb(result),
                original_id,
            ),
        ).fetchone()
        ids.append(row["id"])
    db.execute(
        "UPDATE public.availability_observation SET committed_at=detected_at WHERE id=ANY(%s)",
        (ids,),
    )
    return ids


async def check_layout(page, name):
    assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if folder := os.getenv("PREDICT_AVAILABILITY_SCREENSHOTS"):
        await page.screenshot(path=str(Path(folder) / (name + ".png")), full_page=True)


async def next_read_deadline(page):
    """Control one experiment read without making the browser wait 15 seconds."""
    return await page.evaluate_handle("""() => {
        const deadline = new AbortController();
        const timeout = AbortSignal.timeout;
        AbortSignal.timeout = ms => {
            if (ms !== 15000) return timeout.call(AbortSignal, ms);
            AbortSignal.timeout = timeout;
            return deadline.signal;
        };
        return deadline;
    }""")


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class AvailabilityStudy(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            database_roles.enable(db)

    async def test_start_inspect_export_stop_and_history(self):
        provider = InjectedTestProvider()
        provider.status = lambda: {}
        errors = []
        async with (
            TestServer(create_app(provider, owner())) as server,
            async_playwright() as pw,
        ):
            browser = await pw.chromium.launch(
                executable_path=os.getenv("PREDICT_CI_CHROMIUM")
            )
            page = await browser.new_page(viewport=dict(width=390, height=844))
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.set_default_timeout(6500)
            api = str(server.make_url("/api/research/workspace/availability"))
            home = str(server.make_url("/experiments"))

            async def read():
                response = await page.request.get(api)
                self.assertEqual(response.status, 200, await response.text())
                return await response.json()

            async def post(action, expected, **extra):
                return await page.evaluate(
                    """async body=>(await fetch('/api/research/workspace/availability',{
                 method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})).status""",
                    dict(action=action, expected_run=expected, **extra),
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
                await page.goto(home)
                await expect(
                    page.get_by_role(
                        "heading", name="3% After-Fee EV — Availability Study"
                    )
                ).to_be_visible()
                start = page.get_by_role("button", name="Start study")
                stop = page.get_by_role("button", name="Stop study")
                await expect(start).to_be_visible()
                await expect(
                    page.get_by_text("No observations", exact=True)
                ).to_be_visible()
                await check_layout(page, "empty")
                self.assertEqual(
                    (
                        await page.request.post(
                            api, data=dict(action="start", expected_run=None)
                        )
                    ).status,
                    403,
                )
                self.assertEqual(
                    (
                        await page.request.get(
                            api, headers={"Origin": "https://other.invalid"}
                        )
                    ).status,
                    403,
                )
                self.assertEqual(await post("start", None, force=True), 422)
                self.assertIsNone((await read())["run"])
                await page.goto(home + "?view=availability&venue=kalshi")
                await expect(start).to_be_visible()
                await start.click()
                await expect(stop).to_be_visible()
                run = (await read())["run"]["id"]
                self.assertEqual(await post("stop", str(uuid4())), 422)
                with self.connect() as db:
                    ids = seed(db, run)
                data = await read()
                self.assertEqual(data["health"]["kalshi_rest"], "paused")
                self.assertEqual(data["health"]["polymarket_us_rest"], "receiving")
                self.assertEqual(data["health"]["polymarket_us_stream"], "retrying")
                self.assertEqual(
                    (
                        data["confirmed"],
                        data["total"],
                        data["selections"],
                        data["episodes"],
                    ),
                    (1, 4, 2, 3),
                )
                self.assertEqual(
                    data["timings"]["dispatch_ms"], dict(n=3, p50=17, p95=17)
                )
                self.assertEqual(
                    data["conditions"]["sufficient_depth"], dict(yes=2, no=0, unknown=2)
                )
                self.assertEqual(
                    data["conditions"]["edge_survives"], dict(yes=1, no=1, unknown=2)
                )
                self.assertEqual(data["unique_selections"], 1)
                self.assertEqual(data["confirmed_selections"], 1)
                (pick,) = data["selection_groups"]
                self.assertEqual((pick["count"], pick["confirmed"]), (4, 1))
                self.assertEqual(len(pick["returns"]), 1)
                query = f"?run={run}&history={pick['key']}&through={ids['edge_below_threshold']}"
                for invalid in (
                    "?history=bad",
                    query + "&export=1",
                    "?history=" + pick["key"],
                ):
                    self.assertEqual(
                        (await page.request.get(api + invalid)).status, 422
                    )
                history = await (await page.request.get(api + query)).json()
                self.assertEqual(
                    [r["id"] for r in history["rows"]],
                    [str(ids["edge_below_threshold"]), str(ids["confirmed"])],
                )
                exported = await page.request.get(api + "?export=1")
                self.assertEqual(exported.status, 200, await exported.text())
                rows = list(csv.DictReader(StringIO(await exported.text())))
                self.assertEqual(
                    [r["id"] for r in rows], [r["id"] for r in data["rows"]]
                )
                self.assertEqual(rows[2]["checked_modeled_net_ev"], "13/500")
                self.assertEqual(
                    [r["sportsbook_line_role"] for r in rows],
                    ["unknown", "unknown", "main", "alternate"],
                )
                self.assertEqual(
                    [r["line_role"] for r in rows],
                    ["main", "main", "unknown", "unknown"],
                )
                self.assertEqual(
                    data["breakdowns"]["sportsbook_line_role"]["unknown"],
                    dict(total=2, confirmed=0),
                )
                self.assertEqual(
                    data["breakdowns"]["line_role"]["unknown"],
                    dict(total=2, confirmed=1),
                )
                self.assertEqual(rows[0]["disposition"], "pending")
                await page.goto(
                    home
                    + "?view=availability&panel=observations&through="
                    + str(ids["edge_below_threshold"])
                )
                await expect(
                    page.get_by_text("Showing observations through", exact=False)
                ).to_be_visible()
                await expect(
                    page.get_by_text("50.00%", exact=True).first
                ).to_be_visible()
                initial_read = await next_read_deadline(page)
                await page.get_by_role("button", name="Refresh", exact=True).click()
                await expect(
                    page.get_by_text("25.00%", exact=True).first
                ).to_be_visible()
                self.assertNotIn("through=", page.url)
                # Someone can read the summary long after its request has finished.
                await initial_read.evaluate(
                    "c => c.abort(new DOMException('Expired', 'TimeoutError'))"
                )
                await page.locator(".study-pick > summary").click()
                await expect(page.locator(".study-check")).to_have_count(4)

                # Expiring the history request itself should offer a working retry.
                await page.get_by_role("button", name="Refresh", exact=True).click()
                await expect(page.locator(".study-pick > summary")).to_be_visible()
                history_read = await next_read_deadline(page)
                await history_read.evaluate(
                    "c => c.abort(new DOMException('Expired', 'TimeoutError'))"
                )
                await page.locator(".study-pick > summary").click()
                await page.get_by_role("button", name="Retry", exact=True).click()
                await expect(page.locator(".study-check")).to_have_count(4)
                for width in (1360, 390, 768, 320):
                    await page.set_viewport_size(dict(width=width, height=900))
                    await page.emulate_media(
                        color_scheme="dark" if width in (390, 768) else "light"
                    )
                    await page.goto(home + "?view=availability")
                    await expect(
                        page.get_by_text("25.00%", exact=True).first
                    ).to_be_visible()
                    await check_layout(page, "results-" + str(width))
                    nav = page.get_by_role("navigation", name="Availability study")
                    await nav.get_by_role("link", name="Observations").click()
                    await page.get_by_role(
                        "searchbox", name="Search observations"
                    ).fill("Toronto")
                    await page.get_by_label("Exchange", exact=True).select_option(
                        "kalshi"
                    )
                    await page.get_by_role("button", name="Apply", exact=True).click()
                    await expect(
                        page.get_by_text("Filtered results", exact=False)
                    ).to_contain_text("1 confirmed / 2 matching")
                    await check_layout(page, "observations-" + str(width))
                    await expect(page.locator(".study-pick")).to_have_count(1)
                    pick_button = page.locator(".study-pick > summary")
                    await expect(pick_button).to_contain_text("Toronto ML")
                    await expect(pick_button).to_contain_text("1 / 2")
                    await expect(page.locator(".study-check")).to_have_count(0)
                    await pick_button.press("Enter")
                    await expect(page.locator(".study-check")).to_have_count(2)
                    await expect(page.locator(".study-history")).to_contain_text(
                        "Below 3% from"
                    )
                    await check_layout(page, "history-" + str(width))
                    await pick_button.press("Space")
                    await expect(page.locator(".study-history")).not_to_be_visible()
                    await pick_button.click()
                    inspect = page.get_by_role(
                        "button", name="Inspect #" + str(ids["edge_below_threshold"])
                    )
                    await inspect.press("Enter")
                    detail = page.get_by_role("dialog")
                    await expect(detail).to_contain_text("2.60%")
                    await expect(detail).to_contain_text("Sportsbook moved")
                    await expect(detail).to_contain_text("revision-1")
                    await expect(detail).to_contain_text("$25.00")
                    await check_layout(page, "detail-" + str(width))
                    await page.keyboard.press("Escape")
                    await expect(inspect).to_be_focused()
                    async with page.expect_download() as download:
                        await page.get_by_role("link", name="Export CSV").click()
                    path = await (await download.value).path()
                    with path.open() as src:
                        self.assertEqual(
                            [r["venue"] for r in csv.DictReader(src)],
                            ["kalshi", "kalshi"],
                        )
                    await nav.get_by_role("link", name="Breakdowns").click()
                    await expect(
                        page.get_by_role("heading", name="Time to kickoff")
                    ).to_be_visible()
                    await expect(
                        page.get_by_role("heading", name="Selected sportsbook line")
                    ).to_be_visible()
                    await expect(
                        page.get_by_text("Alternate", exact=True)
                    ).to_be_visible()
                    await check_layout(page, "breakdowns-" + str(width))
                    await nav.get_by_role("link", name="Coverage").click()
                    await expect(
                        page.get_by_text("Source paused", exact=True)
                    ).to_be_visible()
                    await check_layout(page, "coverage-" + str(width))
                    await nav.get_by_role("link", name="Rules").click()
                    await page.get_by_text("Saved settings", exact=True).click()
                    await expect(
                        page.get_by_text("availability-1", exact=False)
                    ).to_be_visible()
                    await check_layout(page, "rules-" + str(width))
                with self.connect() as db:
                    direct, local = seed_limits(db, ids["inconclusive"])
                data = await read()
                self.assertEqual(data["total"], 6)
                self.assertEqual(data["confirmed"], 1)
                exported = await page.request.get(api + "?export=1")
                rows = list(csv.DictReader(StringIO(await exported.text())))
                for record, exported_row in zip(data["rows"], rows, strict=True):
                    for field in (
                        "id",
                        "reason",
                        "stage",
                        "cooldown_consumer",
                        "cooldown_endpoint",
                        "cooldown_status",
                        "cooldown_receipt_id",
                        "cooldown_requested_at",
                        "cooldown_received_at",
                        "cooldown_until",
                        "cooldown_retry_after",
                        "cooldown_backoff_seconds",
                    ):
                        value = record[field]
                        self.assertEqual(
                            exported_row[field], "" if value is None else str(value)
                        )
                self.assertEqual(rows[0]["reason"], "local_cooldown")
                self.assertEqual(rows[0]["cooldown_consumer"], "dashboard")
                until = datetime.fromisoformat(rows[0]["cooldown_until"]).astimezone(
                    ZoneInfo("America/New_York")
                )
                self.assertNotEqual(
                    rows[0]["response_at"], rows[0]["cooldown_received_at"]
                )
                self.assertEqual(rows[1]["reason"], "exchange_rate_limited")
                self.assertEqual(rows[1]["cooldown_status"], "429")
                self.assertEqual(rows[3]["reason"], "rate_limited")
                self.assertEqual(rows[3]["stage"], "")
                self.assertEqual(rows[3]["cooldown_until"], "")
                await page.goto(home + "?view=availability&panel=observations")
                await page.locator(".study-pick > summary").click()
                for width in (1360, 390, 768, 320):
                    await page.set_viewport_size(dict(width=width, height=900))
                    await page.emulate_media(
                        color_scheme="dark" if width in (390, 768) else "light"
                    )
                    for oid, text in (
                        (local, "Predict did not send the event listing request."),
                        (direct, "Polymarket US refused the order book request."),
                        (ids["inconclusive"], "This earlier result used one label"),
                    ):
                        button = page.get_by_role(
                            "button", name=f"Inspect #{oid}", exact=True
                        )
                        await button.press("Enter")
                        await expect(detail).to_contain_text(text)
                        if oid == local:
                            await expect(detail).to_contain_text(
                                "Dashboard · event listing"
                            )
                            await expect(detail).to_contain_text(
                                until.strftime("%-I:%M:%S %p %Z")
                            )
                            await expect(detail).to_contain_text("10 s")
                            await expect(detail).to_contain_text("HTTP 429")
                            await check_layout(page, "cooldown-" + str(width))
                        elif oid == direct:
                            await expect(detail).to_contain_text(
                                "Availability study · order book"
                            )
                        else:
                            await expect(detail).not_to_contain_text(
                                "What started the cooldown"
                            )
                        self.assertTrue(
                            await detail.evaluate("d => d.scrollWidth <= d.clientWidth")
                        )
                        await page.keyboard.press("Escape")
                        await expect(button).to_be_focused()
                await stop.click()
                await expect(start).to_be_visible()
                data = await read()
                self.assertEqual(data["states"]["stopped"], 1)
                self.assertIsNotNone(data["run"]["stopped_at"])
                await start.click()
                await expect(stop).to_be_visible()
                self.assertEqual(await post("stop", run), 422)
                await stop.click()
                await expect(start).to_be_visible()
                await page.get_by_label("Study run").select_option(run)
                await expect(
                    page.get_by_role("link", name="Current study")
                ).to_be_visible()
                await expect(start).to_have_count(0)
                with self.connect() as db:
                    self.assertFalse(
                        db.execute(
                            "SELECT * FROM public.availability_run WHERE stopped_at IS NULL"
                        ).fetchall()
                    )
                    self.assertFalse(
                        db.execute("SELECT * FROM public.paper_campaign").fetchall()
                    )
                    self.assertEqual(
                        db.execute(
                            "SELECT paused_sources FROM public.data_runtime"
                        ).fetchone()["paused_sources"],
                        ["kalshi", "novig"],
                    )
                self.assertFalse(errors)
            await browser.close()
