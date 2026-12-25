"""The live ledger shows only committed tickets and their saved grades."""

from pathlib import Path
import re
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

from browser_tests.test_pregame_current import ASSETS
from browser_tests.test_research_workspace import research_http_fixture


@pytest.mark.parametrize("width", [390, 1280])
def test_archived_week_clears_stale_experiment_routes_without_retrying(width):
    campaign = dict(id="a" * 64, name="Retired paper week")
    state = "archived"
    reads = []

    def serve(route):
        url = urlsplit(route.request.url)
        if url.path.startswith("/view/current/"):
            return route.fulfill(path=ASSETS / Path(url.path).name)
        if url.path == "/experiments":
            return route.fulfill(path=ASSETS / "experiment-workspace.html")
        if url.path.startswith("/api/research/workspace/"):
            reads.append((route.request.method, url.path))
        if url.path.endswith("/novig-week"):
            return route.fulfill(
                json=dict(
                    state=state,
                    variants=[],
                    collector=None,
                    id=campaign["id"] if state == "active" else None,
                )
            )
        if url.path.endswith("/novig-week/report"):
            return route.fulfill(json=dict(state="archived"))
        if url.path.endswith("/paper-trades"):
            if state == "archived" and "campaign=" in url.query:
                return route.fulfill(status=404)
            visible = campaign if state == "active" else None
            return route.fulfill(
                json=dict(
                    campaign=visible,
                    campaigns=[visible] if visible else [],
                    rows=[],
                    has_next=False,
                    novig_week_archived=state == "archived",
                )
            )
        if url.path.endswith("/first-decisions") and state == "active":
            return route.fulfill(json=dict(campaign_id=campaign["id"], decisions=[]))
        route.fulfill(status=404)

    with research_http_fixture(serve) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport=dict(width=width, height=844))
        page.clock.install()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        home = base + "/experiments"
        week = page.get_by_role("link", name="Novig paper week")
        start = page.get_by_role("button", name="Start paper week")
        back = page.get_by_role("link", name="Back to Experiments")
        page.goto(home + "?view=novig-week")
        expect(page.get_by_text("This experiment was archived.")).to_be_visible()
        expect(start).to_have_count(0)
        expect(week).to_have_count(0)
        back.click()
        expect(page.get_by_text("No experiments yet")).to_be_visible()
        expect(week).to_have_count(0)
        for view in ("ledger", "games"):
            state = "active"
            page.goto(f"{home}?campaign={campaign['id']}&view={view}")
            expect(page.get_by_text(campaign["name"])).to_be_visible()
            if view == "games":
                expect(
                    page.get_by_text("No game decisions recorded", exact=False)
                ).to_be_visible()
            state = "archived"
            page.clock.fast_forward(11000)
            expect(back).to_be_visible()
            expect(page.get_by_text(campaign["name"])).to_have_count(0)
            expect(week).to_have_count(0)
            before = len(reads)
            page.clock.fast_forward(22000)
            assert len(reads) == before
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.goto(f"{home}?campaign={campaign['id']}&view=analysis")
        expect(back).to_be_visible()
        expect(page.get_by_role("button", name="Retry experiment")).to_have_count(0)
        assert not any(path.endswith("/report") for _, path in reads)
        # Archive between the week status read and the detailed report read.
        state = "active"
        page.goto(home + "?view=novig-week")
        expect(page.get_by_text("This experiment was archived.")).to_be_visible()
        expect(page.get_by_role("link", name="Convert to live")).to_have_count(0)
        expect(page.get_by_role("button", name="Refresh status")).to_have_count(0)
        state = "unconfigured"
        back.click()
        week.click()
        expect(start).to_be_visible()
        assert all(method == "GET" for method, _ in reads)
        assert sum(path.endswith("/report") for _, path in reads) == 1
        assert not errors
        browser.close()


@pytest.mark.parametrize("width", [390, 1280])
def test_ledger_distinguishes_the_filled_fallback_and_keeps_candidate_evidence(width):
    campaign = dict(id="a" * 64, name="Win $25 Novig Paper")
    rejected = dict(
        rank=1,
        selection="Stetson +6.5",
        revision="1" * 64,
        production_ev="0.065",
        paper_ev="0.028",
        status="skipped",
        reason="paper_ev_at_or_below_minimum",
    )
    accepted = dict(
        rank=2,
        selection="Under 146.5",
        revision="2" * 64,
        production_ev="0.052",
        paper_ev="0.041",
        status="filled",
        intent_id="paper-fixture-order",
    )
    execution = dict(
        ticket_id="fixture",
        status="filled",
        selected_candidate=accepted,
        attempts=[rejected, accepted],
        filled_quantity=5300,
        native_quantity=5300,
        average_price="0.50",
        spent="27.06",
        actual_fee="0.56",
        net_win_usd="25.94",
    )
    row = dict(
        title="Stetson at Miami (FL)",
        league="NCAAB",
        game_id="b" * 64,
        target_at="2026-12-20T17:50:00Z",
        board_read_at="2026-12-20T17:50:01Z",
        decided_at="2026-12-20T17:50:01Z",
        fees_included=True,
        tickets=[
            dict(
                id="fixture",
                label="Stetson",
                family="spread",
                line="6.5",
                venue="novig",
                posted_odds="+120",
                ev="0.065",
                stake_usd="22.00",
                win_profit_usd="25.00",
                returns=dict(win="47", loss="0"),
            )
        ],
        paper_executions={"fixture": execution},
    )
    path = f"/api/research/workspace/campaigns/{campaign['id']}/novig-paper/fixture"

    def serve(route):
        requested = urlsplit(route.request.url)
        if requested.path.startswith("/view/current/"):
            route.fulfill(path=ASSETS / Path(requested.path).name)
        elif requested.path == "/experiments":
            route.fulfill(path=ASSETS / "experiment-workspace.html")
        elif requested.path == "/api/research/workspace/paper-trades":
            route.fulfill(
                json=dict(
                    rows=[row], campaign=campaign, campaigns=[campaign], has_next=False
                )
            )
        elif requested.path == path and requested.query == "export=1":
            route.fulfill(json=execution)
        else:
            route.fulfill(status=404)

    with research_http_fixture(serve) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport=dict(width=width, height=844))
        page.goto(base + "/experiments?view=trades")
        page.get_by_role("list", name="Recorded paper trades").get_by_text(
            "View math", exact=True
        ).click()
        paper = page.get_by_role("heading", name="Novig Paper · Filled").locator("..")
        expect(paper).to_contain_text("Under 146.5")
        expect(paper).to_contain_text("$25.94")
        paper.get_by_text("Candidate checks (2)", exact=True).click()
        checks = paper.get_by_role("list")
        expect(checks.get_by_role("listitem").nth(0)).to_contain_text("Stetson +6.5")
        expect(checks.get_by_role("listitem").nth(0)).to_contain_text("2.80%")
        expect(checks.get_by_role("listitem").nth(0)).to_contain_text(
            "at or below the required threshold"
        )
        expect(checks.get_by_role("listitem").nth(1)).to_contain_text("Under 146.5")
        expect(checks.get_by_role("listitem").nth(1)).to_contain_text("4.10%")
        expect(checks.locator("code").nth(1)).to_have_attribute(
            "title", accepted["revision"]
        )
        export = paper.get_by_role("link", name="Export Paper evidence")
        response = page.request.get(base + export.get_attribute("href"))
        assert response.json()["attempts"] == [rejected, accepted]
        assert page.locator("body").evaluate("(body) => body.scrollWidth") == width
        browser.close()


@pytest.mark.parametrize(
    ("fees_included", "width"), [(False, 390), (True, 390), (True, 1280)]
)
def test_ledger_shows_only_committed_paper_trades(fees_included, width):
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
        expect(page.get_by_role("link", name="Replay results")).to_have_count(0)
        expect(
            page.get_by_text("No qualifying paper trades recorded yet.")
        ).to_be_visible()
        page.clock.fast_forward(11000)
        rows = page.get_by_role("list", name="Recorded paper trades")
        for value in (
            "Stetson at Miami (FL)",
            "Stetson +28.5",
            "+115" if fees_included else "+245",
            "3.54% net EV" if fees_included else "11.43% gross EV",
            "$22.39" if fees_included else "$10.20",
            "To win $25.01" if fees_included else "To win $25.00",
            "Won",
            "$25.00 P&L",
        ):
            expect(rows).to_contain_text(value)
        assert page.locator("body").evaluate("(body) => body.scrollWidth") == width
        address = page.url
        rows.get_by_text("+115" if fees_included else "+245", exact=True).click()
        expect(
            rows.get_by_text("How fair odds were calculated", exact=True)
        ).to_be_visible()
        expect(page.get_by_text("$1.17", exact=True)).to_be_visible()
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
        page.get_by_role("navigation", name="Experiment").get_by_role(
            "link", name="Games"
        ).click()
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


@pytest.mark.parametrize("width", [320, 390, 768, 1440])
def test_experiment_results_show_paired_values_and_keep_the_ledger_reachable(width):
    campaign = dict(
        id="a" * 64,
        name="Win $25 · After fees · Dec 8",
        start_date="2026-12-08",
        end_date="2026-12-31",
        active=True,
    )
    other = dict(campaign, id="b" * 64, name="Earlier campaign")
    summary = dict(
        recorded_trades=3,
        settled_trades=2,
        comparable_trades=2,
        pending_trades=1,
        traded_games=3,
        settled_games=2,
        unresolved_trades=0,
        wins=1,
        losses=1,
        pushes=0,
        voids=0,
        committed_usd="30",
        comparable_stake_usd="20",
        actual_pnl_usd="5",
        expected_pnl_usd="2",
        pnl_delta_usd="3",
        actual_roi=0.25,
        expected_roi=0.1,
        roi_delta=0.15,
        win_rate_trades=2,
        actual_win_rate=0.5,
        expected_win_rate=0.52,
        average_actual_profit_usd="2.5",
        average_expected_profit_usd="1",
        max_drawdown_usd="5",
    )
    points = [
        dict(
            label="1",
            at="2026-12-09T00:00:00+00:00",
            trades=1,
            actual_pnl_usd="-5",
            expected_pnl_usd="1",
        ),
        dict(
            label="2",
            at="2026-12-10T00:00:00+00:00",
            trades=2,
            actual_pnl_usd="5",
            expected_pnl_usd="2",
        ),
    ]

    def serve(route):
        path = urlsplit(route.request.url).path
        if path.startswith("/view/current/"):
            route.fulfill(path=ASSETS / Path(path).name)
        elif path == "/experiments":
            route.fulfill(path=ASSETS / "experiment-workspace.html")
        elif path == "/api/research/workspace/paper-trades":
            route.fulfill(
                json=dict(
                    campaign=campaign,
                    campaigns=[campaign, other],
                    rows=[],
                    has_next=False,
                )
            )
        elif path.endswith("/analytics"):
            route.fulfill(
                json=dict(
                    campaign=campaign,
                    summary=summary,
                    series=dict(game=points, trade=points, date=points),
                    assessment=dict(
                        text="Settled paper P&L is above the recorded expectation."
                    ),
                    participation=dict(
                        coverage="retained_campaign_decisions",
                        verified_passes=1,
                        unevaluated_games=1,
                    ),
                    analysis=dict(
                        descriptive=dict(
                            distributions=dict(
                                observed_liquidity=dict(
                                    unit="usd",
                                    n=2,
                                    missing=1,
                                    min=42.98,
                                    median=9307.87,
                                    max=18572.76,
                                    mean=9307.87,
                                ),
                                realized_return=dict(
                                    unit="ratio",
                                    n=2,
                                    missing=0,
                                    min=-1,
                                    median=0.25,
                                    max=1.5,
                                    mean=0.25,
                                ),
                            )
                        ),
                        predictive=dict(
                            state="unavailable",
                            reason="Same-game tickets can share an outcome.",
                        ),
                    ),
                    calculated_at="2026-12-10T00:00:00+00:00",
                )
            )
        elif path.endswith("/experiment-comparison"):
            route.fulfill(
                json=dict(
                    state="available",
                    left=dict(campaign=campaign, summary=summary, matched=summary),
                    right=dict(campaign=other, summary=summary, matched=summary),
                    overlap=dict(
                        shared_games=1, shared_selections=0, comparable_games=1
                    ),
                    inference=dict(
                        reason="Shared games can produce dependent results."
                    ),
                )
            )
        elif path == "/api/workspace/collection":
            route.fulfill(json=dict(state="Collecting"))
        else:
            route.fulfill(status=404)

    with research_http_fixture(serve) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport=dict(width=width, height=900))
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(base + "/experiments")
        pnl = page.get_by_role("row").filter(has_text="P&L")
        expect(pnl.get_by_text("$5.00", exact=True)).to_be_in_viewport()
        expect(pnl.get_by_text("$2.00", exact=True)).to_be_in_viewport()
        expect(pnl.get_by_text("$3.00", exact=True)).to_be_in_viewport()
        expect(
            page.get_by_text("2 comparable trades · $20.00 committed")
        ).to_be_visible()
        expect(page.get_by_role("combobox", name="Switch experiment")).to_be_visible()
        expect(page.locator(".experiment-results h2")).to_have_count(0)
        point = page.get_by_role("slider", name="Inspect a point")
        point.press("Home")
        expect(point).to_have_attribute(
            "aria-valuetext", re.compile(r"\-\$5\.00 actual")
        )
        nav = page.get_by_role("navigation", name="Experiment", exact=True)
        nav.get_by_role("link", name="Analysis").click()
        expect(
            page.get_by_text("Same-game tickets can share an outcome.")
        ).to_be_visible()
        expect(
            page.get_by_role("heading", name="Unavailable for this sample")
        ).to_have_count(1)
        expect(page.get_by_text("Probability calibration", exact=False)).to_be_visible()
        expect(
            page.get_by_text("3 recorded trades · 2 comparable settlements")
        ).to_be_visible()
        expect(
            page.get_by_role("row").filter(has_text="Observed liquidity")
        ).to_contain_text("1 missing")
        expect(
            page.get_by_role("row").filter(has_text="Settled return")
        ).to_contain_text("-100.00% to 150.00%")
        assert page.evaluate("document.documentElement.scrollWidth") == width
        nav.get_by_role("link", name="Compare").click()
        expect(page.get_by_role("heading", name="Matched games")).to_be_visible()
        nav.get_by_role("link", name="Ledger").click()
        expect(page.get_by_role("heading", name="Paper trade ledger")).to_be_visible()
        expect(
            page.get_by_text("No qualifying paper trades recorded yet.")
        ).to_be_visible()
        expect(page.get_by_label("League", exact=True)).to_be_hidden()
        page.get_by_text("More filters", exact=True).press("Space")
        expect(page.get_by_label("League", exact=True)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth") == width
        assert errors == []
        browser.close()
