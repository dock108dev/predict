"""The real same-origin experiment controls and SQL report on a disposable database."""

import asyncio
import csv
from datetime import datetime, timedelta, timezone
from functools import partial
from io import StringIO
import json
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
                period="full_game",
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
            reason=reason,
            flags=[reason],
            timely=True,
            stage=stage,
            cooldown=cooldown,
            requests=[
                dict(
                    endpoint="book",
                    requested_at=at.isoformat(),
                    received_at=(
                        at + timedelta(milliseconds=500 if index else 1000)
                    ).isoformat(),
                    receipt_id="shared-book" if index else cooldown["receipt_id"],
                    status=200 if index else 429,
                )
            ],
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


def seed_combined(db, ids):
    """One selection crosses the release. A fourth check stops after the book."""
    saved = {}
    for outcome in ("confirmed", "edge_below_threshold", "inconclusive", "interrupted"):
        moved = outcome == "edge_below_threshold"
        at = datetime.now(timezone.utc)

        def iso(ms):
            return (at + timedelta(milliseconds=ms)).isoformat()

        source = db.execute(
            "SELECT original,result FROM public.availability_observation WHERE id=%s",
            (ids["edge_below_threshold" if moved else "confirmed"],),
        ).fetchone()
        original, result = source["original"], source["result"]
        original["verification"] = "combined"
        old = [
            dict(
                venue=venue,
                side=side,
                price_american=odds,
                source_at=iso(-900000),
                received_at=iso(-600000),
            )
            for venue in ("fanduel", "draftkings")
            for side, odds in (("away", -130), ("home", 110))
        ]
        original["reference"]["required_input_prices"] = old
        fresh = [dict(p, received_at=iso(160)) for p in old]
        if moved:
            fresh[0].update(price_american=-125, source_at=iso(100))
        result["reference"]["required_input_prices"] = fresh
        if outcome == "confirmed":
            # Exercise display rounding at the exact half-cent percentage boundary.
            for terms in (original["row"]["liquidity"], result["liquidity"]):
                terms.update(
                    modeled_net_ev="599/20000",
                    modeled_expected_profit_usd="16173/20000",
                )
            for reference in (original["reference"], result["reference"]):
                reference.update(probability="556173/1040000")
            result["original_fair_ev"] = "599/20000"
        exchange = dict(
            disposition="confirmed",
            reason="confirmed",
            timely=True,
            price_available=True,
            sufficient_depth=True,
            liquidity=result["liquidity"],
            sent_at=iso(17),
            response_at=iso(201),
            persisted_at=iso(230),
        )
        sportsbook = dict(
            status="confirmed",
            reason="confirmed",
            timely=True,
            requested_at=iso(30),
            received_at=iso(160),
            persisted_at=iso(190),
            event_id="sgo-game",
            receipt_sha256="abc123",
            request_id="request-" + outcome,
            credits=1,
            http_status=200,
            reference=result["reference"],
            price_change="changed" if moved else "unchanged",
        )
        if outcome == "interrupted":
            result = dict(exchange=exchange, reason="worker_interrupted")
        elif outcome == "inconclusive":
            reason = "reference_two_trusted_books_required"
            sportsbook.update(
                status="unverified",
                reason=reason,
                reference=None,
                price_change=None,
                attempted_prices=fresh[:-1],
            )
            result = dict(
                exchange=exchange, sportsbook=sportsbook, reason=reason, timely=True
            )
        else:
            result.update(exchange=exchange, sportsbook=sportsbook)
        saved[outcome] = db.execute(
            """INSERT INTO public.availability_observation
                (run_id,selection_id,episode,venue,revision,original,change_reason,deadline,
                 detected_at,sent_at,response_at,persisted_at,disposition,result)
               SELECT run_id,selection_id,episode,venue,%s,%s,'quantity',deadline,
                      %s,%s,%s,%s,%s,%s
               FROM public.availability_observation WHERE id=%s RETURNING id""",
            (
                "both-" + outcome,
                Jsonb(original),
                at,
                iso(17),
                iso(201),
                iso(250),
                outcome,
                Jsonb(result),
                ids["confirmed"],
            ),
        ).fetchone()["id"]
    db.execute(
        "UPDATE public.availability_observation SET committed_at=detected_at WHERE id=ANY(%s)",
        (list(saved.values()),),
    )
    return saved


async def check_combined(page, api, home, ids):
    assert (await page.request.get(api + "?verification=other")).status == 422
    data = await (await page.request.get(api)).json()
    assert data["rules"] == dict(
        exchange_only=dict(total=6, confirmed=1), combined=dict(total=4, confirmed=1)
    )
    assert data["selected_combined"] == dict(
        total=4,
        exchange=4,
        sportsbook=2,
        confirmed=1,
        requests=3,
        known_credits=3,
        unknown_charges=0,
    )
    assert data["timings"]["sportsbook_upstream_ms"] == dict(n=3, p50=130, p95=130)
    assert data["rows"][0]["checked_modeled_net_ev"] is None
    assert data["rows"][0]["sufficient_depth"] is True
    assert data["rows"][0]["sportsbook_status"] == "unverified"
    assert data["rows"][4]["verification"] == "exchange_only"
    assert data["rows"][4]["sportsbook_status"] is None
    assert "original_input_prices" not in data["rows"][0]
    for width in (1360, 390, 320):
        await page.set_viewport_size(dict(width=width, height=900))
        await page.emulate_media(color_scheme="dark" if width == 390 else "light")
        await page.goto(home + "?view=availability")
        await expect(page.locator(".study-headline")).to_contain_text(
            "1 confirmed / 4 combined checks"
        )
        await expect(page.locator(".study-headline")).to_contain_text(
            "Earlier checks · 1 / 6"
        )
        await expect(
            page.get_by_text("Fresh sportsbook pairs", exact=True)
        ).to_be_visible()
        await check_layout(page, "combined-" + str(width))
        await page.get_by_role("link", name="Inspect observations").click()
        summary = page.locator(".study-pick > summary")
        await expect(summary).to_contain_text("Earlier 1 / 6")
        await page.get_by_label("Verification", exact=True).select_option("combined")
        await page.get_by_role("button", name="Apply", exact=True).click()
        await expect(page.get_by_text("Filtered results", exact=False)).to_contain_text(
            "1 confirmed / 4 matching"
        )
        await summary.press("Enter")
        await expect(page.locator(".study-check")).to_have_count(4)
        await expect(page.locator(".study-history")).to_contain_text("Odds unchanged")
        await expect(page.locator(".study-history")).to_contain_text("+3.00% → +3.00%")
        await check_layout(page, "both-history-" + str(width))
        dialog = page.get_by_role("dialog")
        for state, check in (
            ("edge_below_threshold", "EV below 3%"),
            ("confirmed", "Confirmed · Odds unchanged"),
            ("inconclusive", "Fewer than two trusted reference pairs"),
            ("interrupted", "Unverified"),
        ):
            button = page.get_by_role(
                "button", name=f"Inspect #{ids[state]}", exact=True
            )
            await button.press("Enter")
            await expect(dialog).to_contain_text(check)
            await expect(dialog).to_contain_text("both-" + state)
            if state == "edge_below_threshold":
                await expect(dialog).to_contain_text("Confirmed · Odds changed")
                await expect(dialog).to_contain_text("2.60%")
                await check_layout(page, "both-detail-" + str(width))
                inputs = dialog.get_by_role(
                    "heading", name="Sportsbook inputs"
                ).locator("..")
                await expect(inputs).to_contain_text("−125")
                await expect(inputs).to_contain_text("DraftKings")
                await inputs.scroll_into_view_if_needed()
                assert await inputs.locator("td").evaluate_all(
                    "cells=>cells.every(cell=>cell.scrollWidth<=cell.clientWidth+1)"
                )
                await check_layout(page, "both-pairs-" + str(width))
            elif state == "confirmed":
                await expect(dialog).to_contain_text("599/20000")
                await expect(dialog).to_contain_text("3.00%")
                await expect(dialog).to_contain_text("HTTP 200")
            else:
                await expect(dialog).not_to_contain_text("2.60%")
            assert await dialog.evaluate("d=>d.scrollWidth<=d.clientWidth")
            await page.keyboard.press("Escape")
            await expect(button).to_be_focused()
    async with page.expect_download() as download:
        await page.get_by_role("link", name="Export CSV").click()
    path = await (await download.value).path()
    with path.open() as src:
        rows = list(csv.DictReader(src))
    assert len(rows) == 4
    for item, record in zip(rows, data["rows"][:4], strict=True):
        for key in (
            "id",
            "verification",
            "exchange_disposition",
            "exchange_timely",
            "sportsbook_status",
            "sportsbook_price_change",
            "sportsbook_reason",
            "sportsbook_requested_at",
            "sportsbook_received_at",
            "sportsbook_request_id",
            "sportsbook_credits",
            "sportsbook_http_status",
            "disposition",
            "checked_modeled_net_ev",
            "original_modeled_net_ev_pct",
            "checked_modeled_net_ev_pct",
        ):
            assert item[key] == ("" if record[key] is None else str(record[key]))
    assert json.loads(rows[2]["original_input_prices"])[0]["price_american"] == -130
    assert json.loads(rows[2]["checked_input_prices"])[0]["price_american"] == -125
    assert rows[1]["checked_input_prices"] == ""
    assert len(json.loads(rows[1]["sportsbook_attempted_prices"])) == 3
    assert rows[3]["checked_modeled_net_ev"] == "599/20000"
    assert rows[3]["checked_modeled_net_ev_pct"] == "3.00"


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
                    page.get_by_role("heading", name="Availability · 3% net EV")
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
                    await expect(
                        page.get_by_role("heading", name="Exchange requests")
                    ).to_be_visible()
                    await check_layout(page, "results-" + str(width))
                    nav = page.get_by_role("navigation", name="Availability study")
                    await nav.get_by_role("link", name="Observations").click()
                    await expect(page.locator(".study-headline")).to_have_count(0)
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
                        "first_full_pick",
                        "verification_cause",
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
                traffic = data["exchange_traffic"]["polymarket_us"]
                self.assertEqual((traffic["unique_429"], traffic["cooldown"]), (1, 1))
                self.assertEqual(rows[0]["verification_cause"], "cooldown")
                self.assertEqual(rows[1]["verification_cause"], "http_429")
                self.assertEqual(rows[3]["verification_cause"], "unknown_rate_limit")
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
                            await expect(detail).to_contain_text("HTTP 200")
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
                with self.connect() as db:
                    combined_ids = seed_combined(db, ids)
                await check_combined(page, api, home, combined_ids)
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


def seed_paper(db, run):
    """One filled Kalshi selection, a repeat, and a missed Polymarket US fill."""
    ids = seed(db, run)
    source = db.execute(
        "SELECT original,result,persisted_at FROM availability_observation WHERE id=%s",
        (ids["confirmed"],),
    ).fetchone()
    saved = source["persisted_at"]
    at = lambda ms: (saved + timedelta(milliseconds=ms)).isoformat()
    original, result = source["original"], source["result"]
    original.update(verification="combined")
    original["row"]["liquidity"].update(size_status="full_size")
    result["liquidity"].update(size_status="full_size")
    result.update(
        exchange=dict(disposition="confirmed", timely=True),
        sportsbook=dict(status="confirmed", timely=True, reference=result["reference"]),
    )
    db.execute(
        """UPDATE availability_observation SET original=%s,result=%s,
        disposition='confirmed',persisted_at=%s WHERE id=ANY(%s)""",
        (Jsonb(original), Jsonb(result), saved, [ids["confirmed"], ids["pending"]]),
    )
    for key, reason in [
        ("edge_below_threshold", "paper_duplicate"),
        ("inconclusive", "paper_partial"),
    ]:
        db.execute(
            """UPDATE availability_observation SET original=%s,result=%s,
            disposition='inconclusive' WHERE id=%s""",
            (Jsonb(original), Jsonb(dict(reason=reason)), ids[key]),
        )
    db.execute(
        """INSERT INTO ev_experiment_record(id,kind,payload_bytes,payload,game_id) VALUES
        ('policy','policy',2,'{}',NULL),('schedule','schedule',2,'{}','game'),
        ('final','outcome',2,'{}','game'),('correction','outcome',2,'{}','game')"""
    )
    db.execute(
        """INSERT INTO ev_experiment_game(id,policy_id,provider,source_event_id,event,
        discovered_at,first_observed_at,schedule_id,outcome_id)
        VALUES ('game','policy','sportsgameodds','sgo-game','{}',now(),now(),'schedule','final')"""
    )
    for key, status, reason in (
        ("confirmed", "filled", "filled"),
        ("pending", "unfilled", "price_moved"),
    ):
        execution = dict(
            requests=[dict(requested_at=at(23))],
            book=dict(received_at=at(204), receipts=[dict(sha256="execution-proof")]),
            reference=result["reference"],
            liquidity=result["liquidity"]
            if status == "filled"
            else dict(best_price="0.51"),
        )
        grade = (
            dict(
                state="loss",
                result_head_id="final",
                outcome_id="final",
                home_score=101,
                away_score=91,
                observed_at=at(12345678),
                staked_usd="27",
                expected_usd="1107/1000",
                pnl_usd="-27",
            )
            if status == "filled"
            else None
        )
        db.execute(
            """INSERT INTO verified_paper_attempt(observation_id,run_id,pick,status,reason,
               claimed_at,finished_at,execution,game_id,schedule_id,grade)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                ids[key],
                run,
                key,
                status,
                reason,
                at(5),
                at(225),
                Jsonb(execution),
                "game" if grade else None,
                "schedule" if grade else None,
                Jsonb(grade) if grade else None,
            ),
        )
    return ids["confirmed"]


async def exercise_portfolio_replay(page, home, data):
    """Inject a controlled read failure, then replay actual report projections."""
    from app.research.availability_report import summarize
    from tests.test_verified_portfolio import purchase

    release = asyncio.Event()
    path = "**/api/research/workspace/availability?*"

    async def failed_read(route):
        await release.wait()
        await route.fulfill(status=503, json={"error": "Unavailable"})

    await page.route(path, failed_read, times=1)
    await page.goto(home)
    await expect(page.get_by_text("Reading paper decisions…")).to_be_visible()
    release.set()
    retry = page.get_by_role("button", name="Retry Paper Trading")
    await expect(retry).to_be_visible()
    await check_layout(page, "portfolio-retry")

    async def replay(*rows):
        payload = dict(data, **summarize(list(rows), paper=True))
        await page.route(path, lambda route: route.fulfill(json=payload), times=1)

    await replay(
        purchase(), purchase(2, status="skipped"), purchase(3, status="unfilled")
    )
    await retry.press("Enter")
    trade = page.locator(".portfolio-trade > summary")
    await expect(trade).to_have_count(1)
    await expect(trade).to_contain_text("Indiana −11.5")
    await expect(trade).to_contain_text("+488")
    await expect(trade).not_to_contain_text("¢")
    await expect(trade).to_contain_text("+3.16%")
    await expect(trade).not_to_contain_text("+4.56%")
    await trade.press("Enter")
    path_steps = page.locator(".portfolio-path li")
    await expect(path_steps.nth(0)).to_contain_text("+4.56%")
    await expect(path_steps.nth(0)).to_contain_text("+500 ask")
    await expect(path_steps.nth(1)).to_contain_text("+3.16%")
    await expect(path_steps.nth(3)).to_contain_text("+3.16%")
    await expect(path_steps.nth(3)).to_contain_text("+488 average")
    await check_layout(page, "portfolio-synthetic-active")
    # Feed the normal Performance and Settled screens the same frozen example.
    from tests.test_sportsbook_close import fixture, END
    from app.research.sportsbook_close import summarize as benchmark

    row, proof, _ = fixture()
    control = dict(purchase(state="win"), **row)
    payload = dict(data, **summarize([control], paper=True))
    payload["closing"] = benchmark([row], {"1": proof}, END)
    for name in ("performance", "settled"):
        await page.route(path, lambda route: route.fulfill(json=payload), times=1)
        await page.goto(home + "&panel=" + name)
        if name == "performance":
            report = page.locator(".closing-report")
            await expect(report).to_contain_text("+14.29%")
            await expect(report).to_contain_text("-8.57%")
            await expect(report).to_contain_text("0 of 1 positive")
            await expect(report.locator("svg circle")).to_have_count(1)
            await report.locator("summary").first.press("Enter")
            await expect(report).to_contain_text("-22.86 pp")
            await expect(report).to_contain_text("Fair close")
            await expect(report).to_contain_text("+400")
        else:
            await expect(trade).to_contain_text(
                "Sportsbook close · +400 fair · EV -8.57%"
            )
            await trade.press("Enter")
            detail = page.locator(".trade-benchmark")
            await expect(detail).to_contain_text("Below the 3% rule")
            await expect(detail).to_contain_text("Fair odds at entry · FanDuel +300")
            await expect(detail).to_contain_text("Fair odds at close · FanDuel +350")
            await expect(detail).to_contain_text("DraftKings +400")
        await check_layout(page, "closing-" + name)
    await replay(purchase(modeled_stake_usd=None))
    await page.goto(home)
    await expect(trade).to_contain_text("Unresolved")
    await expect(trade).to_contain_text("Unavailable")
    await expect(trade).not_to_contain_text("+3.16%")
    await check_layout(page, "portfolio-missing")
    push = dict(
        purchase(2, state="push"),
        line="-10",
        game="Chicago at Miami",
        selection_label="Chicago",
        canonical_game_id="other-game",
    )
    void = dict(
        purchase(3, state="void"),
        line="-3/2",
        game="Denver at Boston",
        selection_label="Denver",
        canonical_game_id="cancelled-game",
        grade_away_score=None,
        grade_home_score=None,
    )
    for state, expected in [("loss", "-$5.49"), ("win", "+$25.00")]:
        await replay(purchase(state=state), push, void)
        await page.goto(home + "&panel=settled")
        await expect(trade).to_have_count(3)
        await expect(trade.last).to_contain_text(expected)
        await expect(trade.first).to_contain_text("Void")
        await expect(trade.nth(1)).to_contain_text("Push")
        await check_layout(page, "portfolio-synthetic-" + state)


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class VerifiedPaperStudy(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            database_roles.enable(db)

    async def test_opt_in_compare_execution_and_ignore_superseded_grade(self):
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
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.set_default_timeout(6500)
            api = str(server.make_url("/api/research/workspace/availability"))
            page.set_default_timeout(7000)
            home = str(server.make_url("/experiments?view=availability"))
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
                review = page.get_by_role("button", name="Review paper trading")
                dialog = page.get_by_role("dialog")
                await review.press("Enter")
                await expect(dialog).to_contain_text("No orders are sent")
                await expect(dialog).to_contain_text("five postgame score requests")
                await check_layout(page, "paper-confirm")
                await page.keyboard.press("Escape")
                await expect(review).to_be_focused()
                self.assertIsNone((await (await page.request.get(api)).json())["run"])
                await review.click()
                await dialog.get_by_role(
                    "button", name="Start paper experiment"
                ).click()
                stop = page.get_by_role("button", name="Stop paper experiment")
                await expect(stop).to_be_visible()
                await expect(review).to_have_count(0)
                await expect(
                    page.get_by_text("No simulated purchases yet.")
                ).to_be_visible()
                data = await (await page.request.get(api)).json()
                self.assertEqual(data["settings"]["paper_policy"], "first-full-v1")
                self.assertEqual(data["paper"]["run_attempts"], 0)
                self.assertEqual(
                    (await page.request.get(api + "?paper_status=unknown")).status, 422
                )
                with self.connect() as db:
                    oid = seed_paper(db, data["run"]["id"])
                data = await (await page.request.get(api)).json()
                self.assertEqual(data["selected_combined"]["total"], 2)
                diagnostic = data["paper"]["diagnostics"]
                self.assertEqual(diagnostic["total"]["verified"], 2)
                self.assertEqual(diagnostic["total"]["execution_failed"], 1)
                self.assertEqual(
                    diagnostic["failures"]["execution"], {"price_moved": 1}
                )
                self.assertEqual(
                    (await page.request.get(api + "?paper_outcome=unknown")).status, 422
                )
                self.assertEqual(data["breakdowns"]["venue"]["kalshi"]["total"], 1)
                skipped = await (
                    await page.request.get(api + "?paper_status=skipped")
                ).json()
                self.assertEqual(skipped["selected"], 2)
                self.assertEqual(skipped["paper"]["run_attempts"], 2)
                self.assertEqual(skipped["paper"]["results"]["overall"]["attempts"], 0)
                self.assertFalse(skipped["breakdowns"])
                self.assertEqual(
                    data["paper"]["statuses"], dict(filled=1, unfilled=1, skipped=2)
                )
                self.assertEqual(
                    data["paper"]["results"]["overall"]["pnl_usd"], "-27.0000"
                )
                exported = await page.request.get(api + "?export=1&paper_status=filled")
                (row,) = list(csv.DictReader(StringIO(await exported.text())))
                self.assertEqual(row["paper_status"], "filled")
                self.assertEqual(row["grade_pnl_usd"], "-27")
                self.assertEqual(row["execution_modeled_net_ev_pct"], "4.10")
                self.assertEqual(row["execution_average_odds"], "+100")
                self.assertEqual(row["execution_fair_odds"], "-118")
                self.assertEqual(row["execution_receipt"], "execution-proof")
                self.assertEqual(float(row["execution_dispatch_ms"]), 23)
                for width in (390, 540, 820, 1366):
                    await page.set_viewport_size(dict(width=width, height=900))
                    await page.emulate_media(
                        color_scheme="dark" if width in (390, 820) else "light"
                    )
                    await page.goto(home)
                    await expect(page.get_by_text("No active trades.")).to_be_visible()
                    await page.get_by_role("link", name="Settled trades").first.click()
                    trade = page.locator(".portfolio-trade > summary")
                    await expect(trade).to_contain_text("Toronto")
                    await expect(trade).to_contain_text("Loss")
                    await expect(trade).to_contain_text("-108 after fees")
                    await expect(trade).to_contain_text("-$27.00")
                    await expect(trade).to_contain_text("-$28.11")
                    await check_layout(page, "portfolio-settled-" + str(width))
                    await page.get_by_role(
                        "link", name="Performance", exact=True
                    ).click()
                    figure = page.locator(".experiment-figure")
                    await expect(figure).to_contain_text("-$27.00 actual")
                    await expect(figure).to_contain_text("$1.11 expected")
                    await expect(page.locator(".closing-report")).to_contain_text(
                        "1 awaiting kickoff"
                    )
                    await expect(
                        page.locator(".closing-report .portfolio-figures")
                    ).to_have_count(0)
                    await page.get_by_text("Cumulative values").click()
                    await expect(page.locator(".portfolio-values")).to_contain_text(
                        "Toronto"
                    )
                    await check_layout(page, "portfolio-performance-" + str(width))
                    await page.get_by_role("link", name="Diagnostics").click()
                    await expect(
                        page.get_by_text("1 simulated fill / 2 first attempts")
                    ).to_be_visible()
                    await expect(page.get_by_text("-$27.00").first).to_be_visible()
                    await check_layout(page, "paper-results-" + str(width))
                    await page.get_by_role("link", name="Breakdowns").click()
                    await expect(
                        page.get_by_text("Partial day", exact=False)
                    ).to_be_visible()
                    await page.get_by_label("Group by").select_option("game")
                    await expect(page.get_by_role("table").first).to_contain_text(
                        "Toronto at Washington"
                    )
                    await check_layout(page, "paper-groups-" + str(width))
                    await page.get_by_role("link", name="Execution", exact=True).click()
                    await page.get_by_role(
                        "link", name="Execution failed after verification"
                    ).press("Enter")
                    await expect(page.get_by_label("Diagnostic result")).to_have_value(
                        "execution_failed"
                    )
                    async with page.expect_download() as export:
                        await page.get_by_role("link", name="Export CSV").click()
                    with (await (await export.value).path()).open() as file:
                        (failed,) = list(csv.DictReader(file))
                    self.assertEqual(failed["paper_reason"], "price_moved")
                    self.assertEqual(failed["paper_outcome"], "execution_failed")
                    await page.get_by_role("link", name="Clear filters").click()
                    await page.get_by_role("link", name="Diagnostics").click()
                    if width in (540, 820):
                        continue
                    await page.get_by_role("link", name="Inspect observations").click()
                    await page.get_by_label("Paper outcome").select_option("filled")
                    await page.get_by_role("button", name="Apply").click()
                    await expect(page.locator(".study-group-tools h3")).to_contain_text(
                        "1 selection · 1 observation"
                    )
                    await page.locator(".study-pick summary").first.click()
                    inspect = page.get_by_role("button", name=f"Inspect #{oid}")
                    await inspect.press("Enter")
                    await expect(dialog).to_contain_text("Simulated fill · Loss")
                    await expect(dialog).to_contain_text("Exchange ask")
                    await expect(dialog).to_contain_text("50¢")
                    await expect(dialog).to_contain_text("Fair odds")
                    await expect(dialog).to_contain_text("-118")
                    await expect(dialog).to_contain_text("23 ms")
                    await expect(
                        dialog.get_by_text("Frozen evidence", exact=True)
                    ).to_be_visible()
                    await check_layout(page, "paper-detail-" + str(width))
                    await page.keyboard.press("Escape")
                    await expect(inspect).to_be_focused()
                with self.connect() as db:
                    db.execute(
                        "UPDATE ev_experiment_game SET outcome_id='correction' WHERE id='game'"
                    )
                data = await (await page.request.get(api)).json()
                self.assertEqual(data["paper"]["results"]["overall"]["pending"], 1)
                self.assertIsNone(data["paper"]["results"]["overall"]["pnl_usd"])
                detail = await (await page.request.get(api + "/" + str(oid))).json()
                self.assertIsNone(detail["paper"]["grade"])
                await stop.click()
                await expect(review).to_be_visible()
                await expect(trade).to_contain_text("Pending")
                await expect(trade).to_contain_text("+4.10%")
                await expect(trade).not_to_contain_text("-$27.00")
                await trade.press("Enter")
                await expect(page.locator(".portfolio-path")).to_contain_text(
                    "FanDuel · Fair odds -118"
                )
                await expect(page.locator(".portfolio-path")).to_contain_text(
                    "Result update pending"
                )
                inspect = page.get_by_role("button", name=f"Inspect evidence #{oid}")
                await inspect.press("Enter")
                await expect(dialog).to_contain_text("Frozen evidence")
                await page.keyboard.press("Escape")
                await expect(inspect).to_be_focused()
                async with page.expect_download() as download:
                    await page.get_by_role("link", name="Export CSV").click()
                with (await (await download.value).path()).open() as file:
                    (active,) = list(csv.DictReader(file))
                self.assertEqual(active["id"], str(oid))
                self.assertEqual(active["grade_state"], "pending")
                self.assertEqual(active["execution_modeled_net_ev_pct"], "4.10")
                await page.get_by_role("link", name="Performance", exact=True).click()
                await expect(
                    page.get_by_text("No matching wins or losses yet.")
                ).to_be_visible()
                await expect(figure).to_have_count(0)
                await page.set_viewport_size(dict(width=390, height=844))
                await exercise_portfolio_replay(page, home, data)
                self.assertFalse(errors)
            await browser.close()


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
            home = str(server.make_url("/experiments?view=availability&paper=1"))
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
                await expect(page.get_by_text("Reviewer off")).to_be_visible()
                await capture("off")
                await page.get_by_role("button", name="Review start").press("Enter")
                dialog = page.get_by_role("dialog")
                await expect(dialog).to_contain_text("sportsbook credits")
                await dialog.get_by_role("button", name="Start Paper Trading").click()
                await expect(
                    page.get_by_text("No positive offers recorded", exact=False)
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
                await expect(
                    page.get_by_role("link", name="Inspect purchase-range gaps")
                ).to_be_visible()
                first_check = rows.first.locator(":scope > summary")
                await expect(first_check).to_contain_text("Local check passed")
                await expect(first_check).to_contain_text("Local only")
                await expect(first_check).not_to_contain_text("Independently verified")
                await capture("deferred")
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
                await expect(first_check).to_contain_text("Independently verified")
                await expect(first_check).not_to_contain_text("Local only")
                await capture("offers")
                coverage = page.get_by_text(
                    "Coverage, decisions and API usage", exact=True
                )
                await coverage.press("Enter")
                await expect(page.get_by_text("No independent census")).to_be_visible()
                await expect(
                    page.get_by_text("Known credits", exact=False)
                ).to_be_visible()
                await coverage.press("Enter")
                api = str(server.make_url("/api/research/workspace/availability"))
                if folder := os.getenv("PREDICT_REVIEW_SCREENS"):
                    report = await page.request.get(api)
                    (Path(folder) / "offers.json").write_bytes(await report.body())
                    export_url = await page.get_by_role(
                        "link", name="Export full run ZIP"
                    ).evaluate("el => el.href")
                    exported = await page.request.get(export_url)
                    assert exported.ok
                    (Path(folder) / "offers.zip").write_bytes(await exported.body())
                chosen = rows.filter(has_text="Filled")
                summary = chosen.locator(":scope > summary")
                await summary.press("Enter")
                await expect(chosen).to_contain_text("Local validation · Consistent")
                await expect(chosen).to_contain_text("Current result · Win")
                await capture("evidence")
                await page.get_by_role("button", name="Refresh").click()
                await expect(chosen).to_have_attribute("open", "")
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
                await page.get_by_role("link", name="Diagnostics", exact=True).click()
                await expect(
                    page.get_by_text("Shared evidence storage")
                ).to_be_visible()
                await expect(
                    page.get_by_text("Decision pool estimate · Unavailable")
                ).to_be_visible()
                await capture("diagnostics")
                await page.get_by_role("link", name="Settings", exact=True).click()
                await capture("settings")
                await page.get_by_label("Minimum odds").fill("0")
                await page.get_by_role("button", name="Preview changes").click()
                await expect(
                    page.locator(".review-editor [role=status]")
                ).to_contain_text("Preview unavailable")
                await page.get_by_role("button", name="Discard draft").click()
                await page.get_by_label("Minimum EV (%)").fill("5.00")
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
                scope = home + "&panel=positive&rule_id=1&checked="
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
                await expect(rows.first.locator("summary")).to_contain_text("Rule 1")
                await expect(first_check).to_contain_text("No sends recorded")
                await expect(first_check).not_to_contain_text(
                    "Earlier conclusive check"
                )
                await rows.first.locator("summary").press("Enter")
                await expect(rows.first).to_contain_text("Outside filters")
                await expect(rows.first).to_contain_text("Check #")
                async with page.expect_download() as download:
                    await page.get_by_role("link", name="Filtered CSV").click()
                path = await (await download.value).path()
                matches = list(csv.DictReader(StringIO(path.read_text())))
                assert len(matches) == 2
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
                await page.get_by_role("button", name="Stop Paper Trading").click()
                await expect(
                    page.get_by_role("button", name="Review start")
                ).to_be_visible()
                await page.get_by_role("link", name="Purchases").click()
                await expect(rows).to_have_count(1)
                with self.connect() as db:
                    main_grade(db, trade, "loss")
                await page.reload()
                await expect(page.get_by_text("Results changed")).to_be_visible()
                await capture("stale")
                await page.get_by_role("link", name="Refresh opportunities").click()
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
        await page.goto(home + "&panel=positive&rule_id=0")
        summaries = page.locator(".market-interval > summary")
        await expect(summaries).to_have_count(2)
        await expect(summaries.first).to_contain_text("Both sent")
        await expect(summaries.first).to_contain_text("No verdict")
        await expect(summaries.last).to_contain_text("Exchange only")
        await expect(summaries.filter(has_text="Checked ")).to_have_count(0)


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class MarketsStudy(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            database_roles.enable(db)

    async def test_markets_review_to_corrected_export(self):
        from io import BytesIO
        from zipfile import ZipFile
        from app.storage import market_opportunities, verified_paper
        from app.collection import availability_worker
        from tests.main_first_fixture import publish, transport, response, verify
        from scripts.weekly_paper import evaluate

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
            page = await browser.new_page(viewport=dict(width=360, height=844))
            page.set_default_timeout(7500)
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            home = str(server.make_url("/experiments?view=availability"))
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
                await page.get_by_role(
                    "button", name="Review Markets experiment"
                ).press("Enter")
                dialog = page.get_by_role("dialog")
                await expect(dialog).to_contain_text("tiny positives")
                await dialog.get_by_role(
                    "button", name="Start Markets experiment"
                ).click()
                await expect(
                    page.get_by_text("No positive offers recorded", exact=False)
                ).to_be_visible()
                await page.get_by_role("link", name="Checks", exact=True).click()
                with self.connect() as db:
                    publish(db)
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
                await page.reload()
                await expect(page.get_by_text("Results changed")).to_be_visible()
                await page.get_by_role("link", name="Refresh opportunities").click()
                rows = page.locator(".market-interval")
                await expect(rows).to_have_count(2)
                await expect(
                    page.get_by_text("Purchase-range verification coverage")
                ).to_be_visible()
                chosen = rows.filter(has_text="Filled")
                await chosen.locator("summary").press("Enter")
                await expect(chosen).to_contain_text("Current result · Win")
                for width in (360, 540, 768, 960, 1440):
                    await page.set_viewport_size(dict(width=width, height=844))
                    await check_layout(page, "markets-" + str(width))
                await page.get_by_label("Latest outcome").select_option("unselected")
                await page.get_by_role("button", name="Apply", exact=True).click()
                await expect(rows).to_have_count(1)
                await expect(rows).to_contain_text("Qualified but unselected")
                export = page.get_by_role("link", name="Export full run ZIP")
                old = await export.evaluate("(link) => link.href")
                original = await page.request.get(old)
                assert original.ok, await original.text()
                await page.get_by_role("button", name="Stop paper experiment").click()
                await expect(
                    page.get_by_role("button", name="Review Markets experiment")
                ).to_be_visible()
                with self.connect() as db:
                    market_opportunities.maintain(db)
                    main_grade(db, trade, "loss")
                assert (await page.request.get(old)).status == 422
                await page.goto(home + "&panel=positive&run=" + str(trade["run_id"]))
                await chosen.locator("summary").click()
                await expect(chosen).to_contain_text("Current result · Loss")
                await chosen.get_by_role("button", name="Inspect #").click()
                versions = (
                    page.get_by_role("dialog")
                    .get_by_role("table")
                    .filter(has_text="Version")
                )
                await expect(versions).to_contain_text("Win")
                await expect(versions).to_contain_text("Loss")
                await page.keyboard.press("Escape")
                corrected = await page.request.get(
                    await export.evaluate("(link) => link.href")
                )
                assert corrected.ok
                for result, grade, n in ((original, "win", 1), (corrected, "loss", 2)):
                    with ZipFile(BytesIO(await result.body())) as archive:
                        manifest = json.loads(archive.read("manifest.json"))
                        assert manifest["file_counts"]["intervals.csv"] == 2
                        assert manifest["file_counts"]["grades.csv"] == n
                        context = json.loads(archive.read("context.json"))
                        members = list(
                            csv.DictReader(
                                StringIO(archive.read("opportunities.csv").decode())
                            )
                        )
                        assert [
                            m["grade_state"]
                            for m in members
                            if m["paper_status"] == "filled"
                        ] == [grade]
                        evaluate(members, context)
                assert not errors
            await browser.close()


async def exercise_decision_populations(page, home):
    """Controlled report replay. A high sample peak and two mains cannot prove a mixed choice."""
    from copy import deepcopy
    from urllib.parse import urljoin

    path = "**/api/research/workspace/availability?*"
    report = await (
        await page.request.get(urljoin(home, "/api/research/workspace/availability"))
    ).json()
    measurements = report["measurements"]
    template = next(g for g in measurements["games"] if g.get("cohorts"))
    first = report["paper"]["decisions"][0]
    games = []
    choices = []
    for i in range(61):
        game = deepcopy(template)
        game.update(
            game=str(i),
            name=f"Long Beach State at Southern California {i}",
            source_history={},
        )
        if i >= 7:
            game.update(
                kickoff=(
                    datetime.fromisoformat(report["as_of"]) + timedelta(hours=2)
                ).isoformat(),
                windows={},
                peaks={},
                sampled_purchase=False,
            )
        games.append(game)
    for i in range(8):
        choice = deepcopy(first)
        choice.update(game=str(i % 7), episode=str(uuid4()))
        if i:
            choice["comparison"]["candidates"] = choice["comparison"]["candidates"][:1]
            choice.update(contenders=1, verified=1)
        else:
            choice["comparison"]["candidates"][1].update(
                role="main", venue="polymarket_us"
            )
        if i >= 3:
            choice.update(status="unfilled", reason="insufficient_depth")
        choices.append(choice)
    report["paper"]["decisions"] = choices
    measurements.update(games=games, observed=61)
    for i, game in enumerate(games[:7]):
        sample = game["windows"]["both"]["screening"]
        sample.update(
            seen=24757 if not i else 1,
            stale=3788 if not i else 0,
            evaluated=20969 if not i else 1,
            skipped=20853 if not i else 1,
            qualified=116 if not i else 0,
            rejected=0,
            reference=0,
        )

    async def show(panel="decisions"):
        await page.route(path, lambda route: route.fulfill(json=report), times=1)
        await page.goto(home + "&panel=" + panel)
        await expect(page.locator(".decision-run")).to_be_visible()

    await show()
    await expect(page.locator(".run-counts strong")).to_have_text(
        ["7 / 61", "9", "8", "3"]
    )
    await expect(page.locator(".run-finding")).to_contain_text("0 of 8 decisions")
    await expect(page.locator(".game-list > details")).to_have_count(7)
    await expect(
        page.get_by_role("button", name="Browse observing games · 54")
    ).to_be_visible()
    for theme in ("light", "dark"):
        await page.evaluate(
            "theme=>document.documentElement.dataset.theme=theme", theme
        )
        for width in (320, 390, 540, 768, 853, 959, 960, 1024, 1280):
            await page.set_viewport_size(dict(width=width, height=844))
            await expect(page.locator(".game-list summary").first).to_be_in_viewport()
            await check_layout(page, f"decisions-{theme}-{width}")
    report["health"].update(
        kalshi_rest="stalled",
        sportsgameodds="retrying",
        polymarket_us_rest="unavailable",
        polymarket_us_stream="failed",
    )
    report["verifier_overdue"] = True
    await show()
    warning = page.get_by_role("link", name="view coverage")
    for problem in (
        "Verifier overdue",
        "Kalshi books stalled",
        "SportsGameOdds retrying",
        "Polymarket US books unavailable",
        "Polymarket US stream failed",
    ):
        await expect(warning).to_contain_text(problem)
    await expect(
        page.get_by_role("button", name="Stop paper experiment")
    ).to_be_enabled()
    await show("sampling")
    await expect(page.locator(".study-history tbody").first.locator("td")).to_have_text(
        ["24,763", "3,788", "20,975", "20,859", "116"]
    )
    choices[0]["comparison"]["candidates"][1]["role"] = "alternate"
    choices[0]["status"] = "unfilled"
    await show()
    await expect(page.locator(".run-finding")).to_contain_text(
        "1 main selected · 0 filled"
    )
    choices[0]["comparison"].pop("candidates")
    await show()
    await expect(page.locator(".run-finding")).to_contain_text(
        "Evidence incomplete for 1"
    )
    report["paper"]["decisions"] = []
    measurements.update(games=games[7:], observed=54)
    await show()
    await expect(page.get_by_label("Show games")).to_have_value("Observing")
    await expect(page.locator(".game-list summary").first).to_contain_text("Mains open")
    await expect(page.locator(".run-finding")).to_contain_text(
        "No completed comparisons"
    )


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class MainFirstStudy(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            database_roles.enable(db)

    async def test_review_choice_stop_history_correction_and_weekly_snapshot(self):
        from fractions import Fraction as F
        from zipfile import ZipFile
        from tests.main_first_fixture import purchase
        from scripts.weekly_paper import evaluate
        from scripts.weekly_paper_view import render
        from app.storage import availability, main_measurements, main_sampler

        with self.connect() as db:
            legacy = availability.control(db, "start_paper", None)["run_id"]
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
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.set_default_timeout(7000)
            home = str(server.make_url("/experiments?view=availability"))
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
                review = page.get_by_role("button", name="Review main-first")
                stop = page.get_by_role("button", name="Stop paper experiment")
                dialog = page.get_by_role("dialog")
                await review.press("Enter")
                await expect(dialog).to_contain_text("Review only")
                start = dialog.get_by_role("button", name="Start main-first experiment")
                await expect(start).to_have_count(0)
                await page.keyboard.press("Escape")
                await stop.click()
                await expect(stop).to_have_count(0)
                await review.click()
                await expect(dialog).to_contain_text("$10 including fees")
                await expect(dialog).to_contain_text("60 minutes")
                await check_layout(page, "main-review")
                await start.click()
                await expect(
                    page.get_by_text("No games sampled yet.", exact=False)
                ).to_be_visible()
                with self.connect() as db:
                    run = availability.active_run(db)
                    assert (
                        str(run["id"]) != legacy
                        and run["paper_policy"] == "main-first-v1"
                    )
                    trade = await purchase(db)
                    # The same occurrence was observed under its exchange ID
                    # before the matched decision. Retain those original lines.
                    from app.collection.native_trading_identity import source_game

                    raw = db.execute(
                        "SELECT record,starts_at FROM native_trading_offer WHERE venue='kalshi' LIMIT 1"
                    ).fetchone()
                    source = source_game(raw["record"]["event"])
                    main_measurements.observe(
                        db,
                        run,
                        source,
                        raw["starts_at"],
                        raw["starts_at"] - timedelta(hours=2),
                        [
                            dict(
                                id="early-quote",
                                name="Earlier title",
                                venue="kalshi",
                                role="unknown",
                                family="total",
                                side="under",
                                line="7.5",
                                period="full_game",
                                reason="occurrence_changed",
                                covered=False,
                            )
                        ],
                    )
                    main_sampler.sample(db, {})
                    at = datetime.now(timezone.utc)
                    # A retained earlier interval spans the upgrade. Its
                    # incomplete zero cannot become an eligible result.
                    kickoff = at + timedelta(minutes=45)
                    earlier = at - timedelta(seconds=30)
                    old = main_measurements._summary(
                        {},
                        [dict(id="before", role="main", reason="edge_below_threshold")],
                        "main",
                        kickoff,
                        earlier,
                        gap=False,
                    )
                    del old["measurement_version"], old["purchase"]
                    old["gaps"] = 1
                    db.execute(
                        """INSERT INTO public.main_paper_window
                        (run_id,game,phase,kickoff,measured_at,summary)
                        VALUES (%s,'Single','main',%s,%s,%s)""",
                        (run["id"], kickoff, earlier, main_measurements._pack(old)),
                    )
                    # A skip recorded before the window opens belongs only in the all-window column.
                    main_measurements.observe(
                        db,
                        run,
                        "Thin",
                        at + timedelta(minutes=45),
                        at - timedelta(hours=1),
                        [
                            dict(
                                name="Thin",
                                id="early",
                                venue="kalshi",
                                family="moneyline",
                                side="away",
                                period="full_game",
                                role="main",
                                reason="edge_below_threshold",
                            )
                        ],
                    )
                    for key, reason, covered in (
                        ("Thin", "insufficient_displayed_size", True),
                        ("Stale", "stale", False),
                        ("Single", None, True),
                    ):
                        main_measurements.observe(
                            db,
                            run,
                            key,
                            at + timedelta(minutes=45),
                            at,
                            [
                                dict(
                                    name=key,
                                    id=key,
                                    venue="kalshi",
                                    family="moneyline",
                                    side="away",
                                    period="full_game",
                                    role="main",
                                    price="1/2",
                                    liquidity="1",
                                    covered=covered,
                                    reason=reason,
                                )
                            ]
                            + (
                                [
                                    dict(
                                        name=key,
                                        id="missing",
                                        role="unknown",
                                        reason="reference_exact_pair_unavailable",
                                        covered=False,
                                    )
                                ]
                                if key == "Stale"
                                else [
                                    dict(
                                        name=key,
                                        id=cause,
                                        venue="kalshi",
                                        family="moneyline",
                                        side="away",
                                        period="full_game",
                                        role="main",
                                        covered=True,
                                        reason=cause,
                                    )
                                    for cause in (
                                        "edge_below_threshold",
                                        "effective_odds_out_of_range",
                                    )
                                    if key == "Thin"
                                ]
                            ),
                        )
                await exercise_decision_populations(page, home)
                for width in (390, 1280):
                    await page.set_viewport_size(dict(width=width, height=900))
                    await page.goto(home)
                    panel = page.locator(".experiment-analytics")
                    await expect(panel).to_contain_text(
                        "1 of 1 decision had both a verified main and alternate"
                    )
                    await page.get_by_role(
                        "link", name="Diagnostics", exact=True
                    ).click()
                    await page.get_by_role("link", name="Discovery", exact=True).click()
                    await expect(panel).to_contain_text("4 games observed")
                    await expect(panel).to_contain_text("Rows can overlap")
                    await expect(panel).to_contain_text("Earlier rules")
                    await expect(panel).to_contain_text("Eligible lines v2")
                    await expect(panel).to_contain_text("Purchase window coverage")
                    await expect(panel).to_contain_text("Exchange stale")
                    await expect(panel).to_contain_text("lacked sportsbook evidence")
                    await expect(panel).to_contain_text(
                        "Contenders 2 · Comparison groups 1 · Paper purchases 1"
                    )
                    await expect(panel).to_contain_text(
                        "1 of 1 decision had multiple verified candidates"
                    )
                    await page.get_by_role("link", name="Decisions", exact=True).click()
                    await (
                        panel.locator("summary").filter(has_text="Stale").press("Enter")
                    )
                    stale = (
                        panel.locator(".study-pick")
                        .filter(has_text="Stale")
                        .filter(has_text="No observed qualifier")
                    )
                    await expect(stale).to_contain_text(
                        "Gaps leave other opportunities unknown"
                    )
                    await expect(stale).to_contain_text(
                        "1 lacked sportsbook evidence, including 1 without an exact pair"
                    )
                    await expect(
                        stale.locator("table").first.locator("tbody td")
                    ).to_have_text(["1", "1", "0", "0", "0"])
                    await (
                        panel.locator("summary").filter(has_text="Thin").press("Enter")
                    )
                    thin = panel.locator(".study-pick").filter(has_text="Thin")
                    await expect(
                        thin.locator("table").first.locator("thead th")
                    ).to_have_text(
                        [
                            "Readings",
                            "Exchange stale",
                            "Evaluated",
                            "Skipped",
                            "Qualified",
                        ]
                    )
                    await expect(
                        thin.locator("table").first.locator("tbody td")
                    ).to_have_text(["3", "0", "3", "3", "0"])
                    skipped = thin.locator("table").filter(has_text="All windows")
                    await expect(skipped.locator("thead th")).to_have_text(
                        ["Skipped", "Purchase windows", "All windows"]
                    )
                    for reason in (
                        "EV below 3%",
                        "After-fee odds outside −300 to +300",
                        "Too little depth for the full $10 model",
                    ):
                        row = skipped.locator("tbody tr").filter(has_text=reason)
                        await expect(row.locator("td")).to_have_text(
                            [reason, "1", "2" if reason == "EV below 3%" else "1"]
                        )
                    await expect(thin).not_to_contain_text("Rejected")
                    await thin.get_by_text("Sample history and exclusions").click()
                    await thin.get_by_role("button", name="Show sampled lines").click()
                    await expect(
                        thin.locator("td[data-label='Last state'] strong")
                    ).to_have_text(["Skipped"] * 4)
                    await (
                        panel.locator("summary")
                        .filter(has_text="Purchased")
                        .press("Enter")
                    )
                    await expect(panel).to_contain_text(
                        "Highest verified EV among mains"
                    )
                    await expect(panel.locator(".main-contender")).to_have_count(2)
                    await expect(panel).to_contain_text("Main takes priority")
                    await expect(panel).to_contain_text(
                        "Exchange history before matching"
                    )
                    await expect(panel.locator(".study-pick")).to_have_count(4)
                    await expect(panel).to_contain_text(
                        "A purchase already filled in this game"
                    )
                    await expect(panel).to_contain_text("Grade pending")
                    await expect(panel).to_contain_text("Awaiting kickoff")
                    await expect(panel).to_contain_text("Fair odds at entry")
                    await (
                        panel.locator("[data-game]")
                        .filter(has_text="Purchased on")
                        .get_by_text("Sample history and exclusions")
                        .click()
                    )
                    await panel.get_by_role(
                        "button", name="Show sampled lines"
                    ).first.click()
                    await expect(panel).to_contain_text("Omitted line samples")
                    await expect(panel).to_contain_text("Before matching")
                    await check_layout(page, "main-decisions-" + str(width))
                    await expect(
                        panel.locator(".game-trail .check-legs")
                    ).to_have_count(2)
                    await expect(
                        panel.locator(".game-trail .check-legs").first
                    ).to_contain_text("SportsGameOdds")
                    jump = panel.get_by_role("link", name="Open trade")
                    await jump.press("Enter")
                    await page.locator(".portfolio-trade > summary").press("Enter")
                    await page.get_by_role("button", name="Inspect evidence").click()
                    await expect(dialog).to_contain_text("Frozen evidence")
                    await expect(dialog).to_contain_text("Full $10 model")
                    await expect(dialog).not_to_contain_text("$25")
                    await check_layout(page, "main-inspect-" + str(width))
                    await page.keyboard.press("Escape")
                    await page.go_back()
                    await expect(jump).to_be_focused()
                    await expect(jump).to_be_in_viewport()
                    await page.get_by_role("link", name="Results", exact=True).click()
                    await expect(panel).to_contain_text("Simulated exposure")
                    await check_layout(page, "main-performance-" + str(width))

                async def lose_stop_reply(route):
                    await route.fetch()
                    await route.abort()

                await page.route(
                    "**/api/research/workspace/availability", lose_stop_reply, times=1
                )
                await stop.click()
                await expect(page.locator("#experiments-status")).to_contain_text(
                    "Could not confirm"
                )
                await expect(stop).to_be_disabled()
                await page.get_by_role("button", name="Refresh", exact=True).click()
                await expect(stop).to_have_count(0)
                for state in ("win", "loss"):
                    width = 390 if state == "loss" else 1280
                    await page.set_viewport_size(dict(width=width, height=900))
                    with self.connect() as db:
                        main_grade(db, trade, state)
                    await page.goto(home + "&run=" + str(run["id"]) + "&panel=settled")
                    await expect(page.locator(".portfolio-trade")).to_contain_text(
                        state.title()
                    )
                    await page.locator(".portfolio-trade > summary").press("Enter")
                    await expect(page.locator(".portfolio-path")).to_contain_text(
                        "Grade · " + state.title()
                    )
                    await check_layout(page, "main-settled-" + str(width))
                    await page.get_by_role("link", name="Results", exact=True).click()
                    for key in ("venue", "league", "family", "ev_band", "lead"):
                        await page.get_by_label("Breakdown", exact=True).select_option(
                            key
                        )
                        await expect(
                            page.locator(".result-breakdown table tbody tr")
                        ).to_have_count(1)
                    await page.locator(".result-breakdown a").press("Enter")
                    await expect(page.locator(".portfolio-trade")).to_have_count(1)
                    await expect(page.locator(".portfolio-trade")).to_contain_text(
                        state.title()
                    )
                    await page.get_by_role("link", name="Decisions", exact=True).click()
                    export = page.get_by_role("link", name="Export full run ZIP")
                    await page.route(
                        "**/availability?*snapshot=1*",
                        lambda route: route.abort(),
                        times=1,
                    )
                    await export.click()
                    await expect(page.locator("#experiments-status")).to_contain_text(
                        "Full ZIP unavailable"
                    )
                    async with page.expect_download() as download:
                        await export.click()
                    path = await (await download.value).path()
                    with ZipFile(path) as archive:
                        context = json.loads(archive.read("context.json"))
                        rows = list(
                            csv.DictReader(
                                StringIO(archive.read("opportunities.csv").decode())
                            )
                        )
                    stats = context["measurements"]
                    [matched] = [g for g in stats["games"] if g.get("source_history")]
                    assert (
                        matched["source_history"][source]["early"]["lines"][0]["id"]
                        == "early-quote"
                    )
                    thin_game = next(g for g in stats["games"] if g["game"] == "Thin")
                    screening = thin_game["windows"]["main"]["screening"]
                    assert screening["skipped"] == 3 and screening["rejected"] == 0
                    stale_game = next(g for g in stats["games"] if g["game"] == "Stale")
                    causes = stale_game["windows"]["main"]["screening"][
                        "unclassified_reasons"
                    ]
                    assert causes == {"reference_exact_pair_unavailable": 1}
                    current = stats["by_version"]["eligible-roles-v2"]
                    prior = stats["by_version"]["legacy"]
                    assert (
                        current["sampled"] == stats["sampled"] == stats["observed"] == 4
                    )
                    assert current["without_comparison"] == 1
                    assert prior["sampled"] == prior["unknown"] == 1
                    assert prior["zero"] == 0 and stats["zero"] is None
                    assert (
                        current["unknown"],
                        current["zero"],
                        current["one"],
                        current["multiple"],
                    ) == (1, 1, 1, 1)
                    assert sorted(r["paper_status"] for r in rows) == [
                        "contender",
                        "filled",
                    ]
                    result = evaluate(rows, context)
                    assert result["exposure"]["active_usd"] == "0"
                    assert F(result["exposure"]["peak_usd"]) == F("9.9984")
                    assert result["total"]["actual"] == F(
                        "10.8316" if state == "win" else "-9.9984"
                    )
                    weekly = render(result)
                    assert "Main-first" in weekly
                    assert '<th scope="row">eligible-roles-v2</th><td>4</td>' in weekly
                    assert '<th scope="row">legacy</th><td>1</td>' in weekly
                assert not errors, errors
            await browser.close()


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class MarketsDiagnostics(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            database_roles.enable(db)

    async def test_verified_then_depth_lost_at_execution(self):
        import httpx
        from app.collection import availability_worker
        from app.storage import availability, market_opportunities, verified_paper
        from tests.main_first_fixture import publish, response, transport, verify

        def thin(request):
            result = response(request)
            if request.url.path.endswith("/orderbooks"):
                payload = result.json()
                payload["orderbooks"][0]["orderbook_fp"]["no_dollars"][0][1] = "1.00"
                return httpx.Response(200, json=payload, headers=result.headers)
            return result

        with self.connect() as db:
            publish(db, alternate=False)
            availability.control(db, "start_markets", None)
            market_opportunities.maintain(db)
            async with transport(response) as native:
                await verify(db, native)
            job = verified_paper.claim(db, "kalshi")
            assert job
            async with transport(thin) as native:
                await availability_worker._verify_one(db, native, job)
            row = db.execute(
                "SELECT status,reason FROM verified_paper_attempt"
            ).fetchone()
            assert row == dict(status="unfilled", reason="insufficient_depth")

        provider = InjectedTestProvider()
        provider.status = lambda: {}
        async with (
            TestServer(create_app(provider, owner())) as server,
            async_playwright() as pw,
        ):
            browser = await pw.chromium.launch(
                executable_path=os.getenv("PREDICT_CI_CHROMIUM")
            )
            page = await browser.new_page(viewport=dict(width=390, height=844))
            page.set_default_timeout(7000)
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
                commands = []
                page.on(
                    "request",
                    lambda req: (
                        commands.append(req.url) if req.method == "POST" else None
                    ),
                )
                await page.goto(str(server.make_url("/experiments")))
                game = page.locator(".game-list > details > summary")
                await expect(page.locator(".run-finding")).to_contain_text(
                    "0 of 1 decision had both"
                )
                await expect(game).to_contain_text(
                    "Execution failed · Insufficient depth"
                )
                await game.press("Enter")
                trail = page.locator(".game-trail")
                await expect(trail).to_contain_text(
                    "Execution · Unfilled · Insufficient depth"
                )
                await expect(trail.locator(".check-legs section")).to_have_count(2)
                for leg in await trail.locator(".check-legs section").all():
                    await expect(leg).to_contain_text("Sent")
                    await expect(leg).to_contain_text("Reply")
                await expect(trail).to_contain_text("Combined · Confirmed")
                await trail.get_by_role("button", name="Inspect #").click()
                await expect(page.get_by_role("dialog")).to_contain_text(
                    "Frozen evidence"
                )
                await page.keyboard.press("Escape")
                await check_layout(page, "failed-execution-390")
                await page.get_by_role("link", name="Checks", exact=True).click()
                await expect(page.locator(".market-interval")).to_contain_text(
                    "Execution failed"
                )
                await page.get_by_role("button", name="Refresh", exact=True).click()
                await expect(page.locator(".market-interval")).to_have_count(1)
                await page.locator(".market-interval summary").first.click()
                await page.get_by_role("link", name="Open game timeline").click()
                await expect(game).to_be_focused()
                await expect(trail).to_contain_text("Execution · Unfilled")
                await page.goto(
                    str(
                        server.make_url(
                            "/experiments?view=availability&panel=positive&outcome=filled"
                        )
                    )
                )
                await expect(page.get_by_label("Latest outcome")).to_have_value(
                    "filled"
                )
                await expect(page.locator(".market-interval")).to_have_count(0)
                assert not commands
            await browser.close()


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class MarketsCoverage(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            database_roles.enable(db)

    async def test_expired_readings_and_purchase_range_gap_to_fill(self):
        from io import BytesIO
        from zipfile import ZipFile
        from app.collection import availability_worker
        from app.storage import (
            availability,
            main_sampler,
            market_opportunities,
            verified_paper,
        )
        from tests.main_first_fixture import now, publish, response, transport, verify

        with self.connect() as db:
            kickoff = publish(
                db, alternate=False, at=now() - timedelta(seconds=31), expire=30
            )
            run = availability.control(db, "start_markets", None)["run_id"]
            market_opportunities.maintain(db, {"kalshi": {"service": 3}})
        provider = InjectedTestProvider()
        provider.status = lambda: {}
        async with (
            TestServer(create_app(provider, owner())) as server,
            async_playwright() as pw,
        ):
            browser = await pw.chromium.launch(
                executable_path=os.getenv("PREDICT_CI_CHROMIUM")
            )
            page = await browser.new_page(viewport=dict(width=360, height=844))
            page.set_default_timeout(7500)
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
                home = str(server.make_url("/experiments?view=availability"))
                api = "/api/research/workspace/availability"
                value = await page.request.get(str(server.make_url(api)))
                assert value.ok, await value.text()
                report = await value.json()
                assert report["market_opportunities"]["range_uncovered_reasons"] == {
                    "verification_capacity": 1
                }, report["market_opportunities"]["outcomes"]
                await page.goto(home)
                await page.get_by_role(
                    "link", name="Inspect purchase-range gaps"
                ).press("Enter")
                await expect(page.get_by_label("Request coverage")).to_have_value(
                    "range"
                )
                row = page.locator(".market-interval")
                await row.locator("summary").press("Enter")
                await expect(row).to_contain_text("Too little verification capacity")
                await expect(row).to_contain_text(
                    "No dispatch recorded for exchange and sportsbook"
                )
                link = page.get_by_role("link", name="Export full run ZIP")
                snapshot = await page.request.get(
                    await link.evaluate("(link) => link.href")
                )
                assert snapshot.ok
                with ZipFile(BytesIO(await snapshot.body())) as archive:
                    manifest = json.loads(archive.read("manifest.json"))
                    assert manifest["range_uncovered_reasons"] == {
                        "verification_capacity": 1
                    }
                    (interval,) = csv.DictReader(
                        StringIO(archive.read("intervals.csv").decode())
                    )
                    assert (
                        interval["range_gap_revision_id"]
                        == interval["origin_revision_id"]
                    )
                    assert not interval["range_gap_attempt_id"]
                await page.get_by_role("link", name="Decisions", exact=True).press(
                    "Enter"
                )
                game = page.locator(".study-pick")
                await game.locator(":scope > summary").press("Enter")
                await expect(game).to_contain_text("No screening totals available")
                await expect(game).to_contain_text(
                    "0 of 1 opportunity received both requests"
                )
                with self.connect() as db:
                    market_opportunities.maintain(db)
                    async with transport(response) as native:
                        await verify(db, native)
                        job = verified_paper.claim(db, "kalshi")
                        assert job
                        await availability_worker._verify_one(db, native, job)
                    active = availability.active_run(db)
                    key = job["original"]["row"]["canonical_game_id"]
                    at = now()
                    for elapsed in (0, 31):
                        main_sampler.sample_game(
                            db, active, key, kickoff, at=at + timedelta(seconds=elapsed)
                        )
                await page.reload()
                await expect(game).to_have_count(1)
                await game.locator(":scope > summary").press("Enter")
                await expect(game).to_contain_text("Purchased on Kalshi")
                await expect(game).to_contain_text(
                    "1 of 1 opportunity received both requests"
                )
                await expect(
                    page.get_by_text("No observed qualifier", exact=False)
                ).to_have_count(0)
                stale = game.get_by_text("2 had expired exchange books", exact=False)
                await expect(stale).to_be_hidden()
                await (
                    game.locator("summary")
                    .filter(has_text="Collection diagnostics")
                    .press("Enter")
                )
                await expect(stale).to_be_visible()
                await expect(game).to_contain_text(
                    "Repeated readings can describe the same offer"
                )
                for width in (360, 540, 768, 960, 1440):
                    await page.set_viewport_size(dict(width=width, height=844))
                    await check_layout(page, "market-samples-" + str(width))
                await game.get_by_role(
                    "link", name="Inspect opportunities and both requests"
                ).press("Enter")
                await expect(row).to_have_count(1)
                await row.locator("summary").press("Enter")
                await expect(row).to_contain_text("1 verification attempt")
                await expect(row).to_contain_text("Execution · Simulated fill")
                await expect(row).to_contain_text("SportsGameOdds")
            await browser.close()
