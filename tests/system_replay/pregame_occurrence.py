"""Signed-in Games and Markets replay on the isolated system roles."""

import asyncio
from datetime import datetime, timezone
import hashlib
import json
import os
from urllib.parse import urlencode

from playwright.async_api import async_playwright, expect

from app.storage.store import stamp
from tests.pregame_fixture import PregameFixture
from tests.pregame_occurrence_replay import (
    BINGHAMTON, CINCINNATI, CINCINNATI_NATIVE, CLOCK, COLORADO_STATE, FIXTURE, NEW_HAVEN,
    SCREEN_CLOCK, SCREEN_FIXTURE, seed, seed_screen, write_screen_catalogs,
)
from tests.system_replay.scenario import sign_in


async def replay_incident_games(backend, report_dir):
    evidence = []
    at = datetime.now(timezone.utc).replace(microsecond=0)
    with backend.connect() as db:
        seed(db, PregameFixture().ingest, at=at, short=True)
        write_screen_catalogs(db, at)
        seed_screen(db, PregameFixture().ingest, at=at)
    await backend.replace_web()
    async with async_playwright() as pw, await pw.chromium.launch(executable_path=os.getenv("PREDICT_CI_CHROMIUM")) as browser:
        state = await sign_in(browser, backend.base_url)
        for width in (390, 1280):
            context = await browser.new_context(
                storage_state=state, ignore_https_errors=True,
                viewport=dict(width=width, height=900),
            )
            tab = await context.new_page()
            for query, game, name, odds in (
                ("Cincinnati at Alabama", CINCINNATI, "CIN", "+488"),
                ("Colorado State Rams @ Nevada Wolf Pack", COLORADO_STATE, "CSU", "+106"),
                ("Loyola Chicago at Florida Atlantic Owls", FIXTURE["events"][3], "Loyola", None),
            ):
                await tab.goto(backend.base_url + "/games?" + urlencode({"search":query}))
                entry = tab.locator("[data-upcoming-id]")
                await expect(entry).to_have_count(1)
                await expect(entry).to_have_attribute("data-upcoming-id", game)
                await entry.get_by_role("link").first.click()
                await expect(tab.locator("#data-upcoming-results h2")).to_contain_text(name)
                if odds:
                    await tab.get_by_text("Game sources", exact=True).click()
                    await expect(tab.get_by_text(game, exact=False).last).to_be_visible()
                    if game == COLORADO_STATE:
                        await expect(tab.locator("#data-upcoming-results")).to_contain_text("4.5")
                    dialog_button = tab.get_by_role("button", name="View math for CIN · Novig")
                    if game == CINCINNATI:
                        await dialog_button.click()
                        original = tab.get_by_text("Source records", exact=True).last
                        await original.click()
                        export = tab.get_by_role("link", name="Export this exact observation")
                        href = await export.get_attribute("href")
                        wanted = FIXTURE["offers"][0]["offer_id"]
                        assert wanted in href
                        a = await context.request.get(backend.base_url + href)
                        b = await context.request.get(backend.base_url + href)
                        assert a.ok and b.ok and await a.body() == await b.body()
                        contents = await a.body()
                        evidence.append(dict(viewport=width, offer_id=wanted,
                                             original_sha256=hashlib.sha256(contents).hexdigest()))
                        (report_dir / f"incident-original-{width}.json").write_bytes(contents)
                        await tab.keyboard.press("Escape")
                await tab.screenshot(path=report_dir / f"incident-{width}-{game}.png", full_page=True)

            await tab.goto(backend.base_url + "/games?" + urlencode({
                "upcoming_game":CINCINNATI_NATIVE,
                "upcoming_start":(stamp(FIXTURE["frames"][CINCINNATI]["starts_at"]) + (at - CLOCK)).isoformat(),
            }))
            await expect(tab.locator("#data-upcoming-results h2")).to_contain_text("CIN")
            url = backend.base_url + "/api/research/dashboard?view=upcoming&sport=NCAAF&horizon_hours=1"
            async with asyncio.timeout(12):
                while True:
                    response = await context.request.get(url)
                    assert response.ok
                    schedule = await response.json()
                    if any(game["event_id"] == CINCINNATI for game in schedule.get("scheduled_games", ())):
                        break
                    await asyncio.sleep(0.2)
            assert schedule["provider_requests"] == schedule["scheduled_calculations"] == 0
            assert [game["event_id"] for game in schedule["scheduled_games"]] == [CINCINNATI]
            assert all("CIN" in game["title"] for game in schedule["scheduled_games"])
            await tab.goto(backend.base_url + "/")
            await tab.locator("#dashboard-sport").select_option("NCAAF")
            await tab.locator("#dashboard-time").select_option("1")
            toggle = tab.get_by_role("button", name="Show full schedule")
            region = tab.locator("#dashboard-schedule-only")
            await expect(region).to_be_visible()
            if await toggle.is_visible():
                await toggle.click()
            await expect(region.get_by_role("link", name="CIN at ALA")).to_have_count(1)
            await tab.screenshot(path=report_dir / f"incident-markets-{width}.png", full_page=True)
            evidence.extend(await replay_screen_splits(backend, context, tab, width, report_dir, at))
            await context.close()

    (report_dir / "incident-browser-evidence.json").write_text(json.dumps(evidence, indent=2) + "\n")


async def replay_screen_splits(backend, context, tab, width, report_dir, at):
    ids = {BINGHAMTON, NEW_HAVEN}
    evidence = []
    endpoint = backend.base_url + "/api/research/data-upcoming?sport=NCAAB&hours=6"
    response = await context.request.get(endpoint)
    packet = await response.json()
    screen_rows = [game["id"] for game in packet["rows"] if game["id"] in ids or any(
        label in game["title"].lower() for label in ("binghamton", "bing at", "new haven", "nhvn at"))]
    assert screen_rows == [BINGHAMTON, NEW_HAVEN]
    assert packet["provider_requests"] == packet["scheduled_calculations"] == 0
    endpoint = backend.base_url + "/api/research/dashboard?view=upcoming&sport=NCAAB&horizon_hours=6"
    schedule = await (await context.request.get(endpoint)).json()
    assert [g["event_id"] for g in schedule["scheduled_games"] if g["event_id"] in ids or any(
        label in g["title"].lower() for label in ("binghamton", "bing at", "new haven", "nhvn at"))] == screen_rows
    assert schedule["provider_requests"] == schedule["scheduled_calculations"] == 0

    for queries, game, title, button, offer in (
        (("BING @ NIAG", "Binghamton Bearcats at Niagara"), BINGHAMTON, "Binghamton", "BING · Novig", "12a1b6"),
        (("NHVN vs. STBK", "New Haven Chargers at Stony Brook Seawolves"), NEW_HAVEN, "New Haven", "STBK · Novig", "6da3c3"),
    ):
        for query in queries:
            await tab.goto(backend.base_url + "/games?" + urlencode({"search":query}))
            entry = tab.locator("[data-upcoming-id]")
            await expect(entry).to_have_count(1)
            await expect(entry).to_have_attribute("data-upcoming-id", game)
        await entry.get_by_role("link").first.click()
        await expect(tab.locator("#data-upcoming-results h2")).to_contain_text(title)
        await tab.get_by_text("Game sources", exact=True).click()
        await expect(tab.get_by_text(game, exact=False).last).to_be_visible()
        if game == NEW_HAVEN:
            await expect(tab.get_by_role("button", name="View math for New Haven · Kalshi", exact=True)).to_be_visible()
        await tab.get_by_role("button", name="View math for " + button, exact=True).click()
        await tab.get_by_text("Source records", exact=True).last.click()
        export = tab.get_by_role("link", name="Export this exact observation")
        href = await export.get_attribute("href")
        wanted = next(item["offer_id"] for item in SCREEN_FIXTURE["offers"] if item["offer_id"].startswith(offer))
        assert wanted in href
        a = await context.request.get(backend.base_url + href)
        b = await context.request.get(backend.base_url + href)
        assert a.ok and b.ok and await a.body() == await b.body()
        evidence.append(dict(viewport=width, game_id=game, offer_id=wanted,
                             original_sha256=hashlib.sha256(await a.body()).hexdigest()))
        await tab.keyboard.press("Escape")
        await tab.screenshot(path=report_dir / f"screen-split-{width}-{game}.png", full_page=True)

    native = SCREEN_FIXTURE["catalogs"][NEW_HAVEN]["event"]["eventId"]
    later = stamp(SCREEN_FIXTURE["frames"][NEW_HAVEN]["starts_at"]) + (at - SCREEN_CLOCK)
    await tab.goto(backend.base_url + "/games?" + urlencode({
        "upcoming_game":"novig:" + native, "upcoming_start":later.isoformat(),
    }))
    await expect(tab.locator("#data-upcoming-results h2")).to_contain_text("New Haven")
    return evidence
