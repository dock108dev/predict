"""The live ledger shows only committed tickets and their saved grades."""

from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

from browser_tests.test_pregame_current import ASSETS
from browser_tests.test_research_workspace import research_http_fixture


@pytest.mark.parametrize(
    ("fees_included", "width"), [(False, 390), (True, 390), (True, 1280)]
)
def test_default_experiments_shows_only_committed_paper_trades(fees_included, width):
    campaign = dict(
        id="a" * 64, name="Win $25 · Official Liquidity", fees_included=fees_included
    )
    previous = dict(
        id="d" * 64,
        name="Win $25 · Official Liquidity · Dec 3, 7:50 PM ET · Original campaign revision",
        active=False,
    )
    game = dict(
        result=dict(
            tickets={"ticket": dict(state="win", pnl_usd="25.00", expected_usd="1.17")},
            score=dict(away=80, home=76),
        ),
        title="Stetson at Miami (FL)",
        league="NCAAB",
        target_at="2026-12-05T21:50:00Z",
        board_read_at="2026-12-05T21:50:00.320Z",
        decided_at="2026-12-05T21:50:00.420Z",
        fees_included=fees_included,
        game_id="c" * 64,
        pull_id="pull-example",
        tickets=[
            dict(
                id="ticket",
                label="Stetson",
                family="spread",
                line="28.5",
                venue="polymarket_us",
                posted_odds="+245",
                ev="1143/10000",
                stake_usd="10.20",
                win_profit_usd="25.00",
            )
        ],
    )
    if fees_included:
        game["tickets"][0].update(
            posted_odds="+115",
            ev="6089471/172253029",
            stake_usd="22.39",
            fair_odds="+104",
            probability="903/1846",
            cash_commitment_usd="22.39476",
            win_profit_usd="25.01",
            fee_usd="0.35376",
            returns=dict(win="47.4", loss="0"),
        )
    responses = iter([[], [game], None, None, [game]])
    requests = []

    def serve(route):
        path = urlsplit(route.request.url).path
        if path.startswith("/view/current/"):
            route.fulfill(path=ASSETS / Path(path).name)
        elif path == "/experiments":
            route.fulfill(path=ASSETS / "experiment-workspace.html")
        elif path == "/api/research/workspace/paper-trades":
            requests.append(path)
            rows = next(responses)
            if rows is None:
                route.fulfill(status=503, json={"error": "Busy"})
            else:
                summary = (
                    dict(
                        trades=1,
                        wins=1,
                        losses=0,
                        priced_grades=1,
                        pnl_usd="25.00",
                        expected_usd="1.17",
                    )
                    if rows
                    else None
                )
                route.fulfill(
                    json=dict(
                        rows=rows,
                        campaign=campaign,
                        campaigns=[campaign, previous],
                        summary=summary,
                        has_next=False,
                    )
                )
        elif (
            path
            == f"/api/research/workspace/campaigns/{campaign['id']}/first-decisions"
        ):
            requests.append(path)
            route.fulfill(json=dict(campaign_id=campaign["id"], decisions=[]))
        else:
            if path.startswith("/api/research/workspace/"):
                requests.append(path)
            route.fulfill(status=404)

    with research_http_fixture(serve) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport=dict(width=width, height=844))
        page.clock.install()
        page.goto(base + "/experiments?view=trades&trade_capture=retained_replay")
        assert page.url == base + "/experiments"
        expect(page.get_by_role("link", name="Replay results")).to_have_count(0)
        expect(
            page.get_by_text("No qualifying paper trades recorded yet.")
        ).to_be_visible()
        if fees_included:
            expect(
                page.get_by_text("Above 3% EV after fees", exact=False)
            ).to_be_visible()
        expect(page.get_by_role("link", name="Review games")).to_have_attribute(
            "href", f"/experiments?campaign={campaign['id']}&view=audit"
        )
        page.clock.fast_forward(11000)
        rows = page.get_by_role("list", name="Recorded paper trades")
        for value in (
            "Stetson at Miami (FL)",
            "Stetson +28.5",
            "+115" if fees_included else "+245",
            "3.54% EV after fees" if fees_included else "11.43% EV before fees",
            "$22.39" if fees_included else "$10.20",
            "To win $25.01" if fees_included else "To win $25.00",
            "Won",
            "$25.00 paper P&L",
        ):
            expect(rows).to_contain_text(value)
        expect(page.get_by_text("Expected P&L")).to_be_visible()
        expect(page.get_by_text("$1.17", exact=True)).to_be_visible()
        assert page.locator("body").evaluate("(body) => body.scrollWidth") == width
        address = page.url
        rows.get_by_text("+115" if fees_included else "+245", exact=True).click()
        expect(
            rows.get_by_text("How fair odds were calculated", exact=True)
        ).to_be_visible()
        if fees_included:
            expect(rows.locator(".price-math")).to_contain_text("48.9166%")
            expect(rows.locator(".price-math")).to_contain_text("Modeled fees $0.35376")
            expect(rows.locator(".price-math")).to_contain_text(
                "EV = expected profit ÷ $22.39476 = +3.54%."
            )
            expect(rows.locator(".price-math")).to_contain_text(
                "original two sportsbook prices are unavailable"
            )
        expect(rows.get_by_role("link", name="Capture log")).to_be_hidden()
        rows.get_by_text("Source records", exact=True).click()
        expect(rows.get_by_role("link", name="Capture log")).to_have_attribute(
            "href",
            f"/admin?section=t-10&campaign_id={campaign['id']}&game_id={game['game_id']}&target_at=2026-12-05T21%3A50%3A00Z",
        )
        assert page.url == address
        rows.get_by_text("View math", exact=True).press("Space")
        expect(
            rows.get_by_text("How fair odds were calculated", exact=True)
        ).to_be_hidden()
        page.clock.fast_forward(11000)
        expect(page.locator("#experiments-status")).to_contain_text(
            "Showing the last saved paper trades."
        )
        expect(rows).to_contain_text("Stetson at Miami (FL)")
        assert requests == ["/api/research/workspace/paper-trades"] * 3
        page.get_by_role("link", name="Review games").click()
        expect(
            page.get_by_role("heading", name="Game-by-game review", level=1)
        ).to_be_visible()
        expect(page.locator("#experiments-status")).to_have_text(
            "The experiment could not be loaded."
        )
        page.get_by_role("button", name="Retry experiment").click()
        expect(page.get_by_role("region", name="Game decisions")).to_contain_text(
            "No game decisions recorded"
        )
        expect(page.get_by_role("button", name="Retry experiment")).to_be_hidden()
        browser.close()
