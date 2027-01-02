"""Idle-tab recovery with held responses, no live services or provider access."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import os
import pytest
from playwright.sync_api import expect, sync_playwright

from app.research.availability_report import summarize
from browser_tests.test_pregame_current import offer
from tests.test_verified_portfolio import purchase

ASSETS = (
    Path(__file__).resolve().parents[1] / "app/dashboard/opportunity_static/current"
)
ORIGIN = "http://predict.fixture"
STUDY = f"{ORIGIN}/paper-trading?panel="
API = "/api/paper-trading/history"
BOARD = "/api/research/dashboard"


@pytest.fixture(params=[390, 1360])
def screen(request):
    with sync_playwright() as engine:
        browser = engine.chromium.launch(
            executable_path=os.getenv("PREDICT_CI_CHROMIUM")
        )
        page = browser.new_page(viewport={"width": request.param, "height": 820})
        page.add_init_script("""
            window.EventSource = class {
              constructor() {window.subscriptions = (window.subscriptions || 0) + 1}
              close() {window.subscriptions--}
            };
            window.hide = hidden => {
              Object.defineProperty(document,'hidden',{configurable:true,value:hidden});
              document.dispatchEvent(new Event('visibilitychange'));
            };
        """)
        page.clock.install()
        page.set_default_timeout(3500)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        def assets(route):
            path = urlparse(route.request.url).path
            name = {
                "/": "dashboard.html",
                "/paper-trading": "paper-trading.html",
                "/admin": "support.html",
            }.get(path, Path(path).name)
            if (ASSETS / name).is_file():
                route.fulfill(path=ASSETS / name)
            else:
                route.fulfill(status=404)

        page.route("**/*", assets)
        yield page
        browser.close()
        assert not errors


def portfolio(at, *rows):
    return dict(
        start="2026-12-30",
        end="2026-12-31",
        cut="a" * 64,
        has_coverage=True,
        settings=dict(venues=["kalshi", "polymarket_us"]),
        gaps=[],
        as_of=at.isoformat(),
        **summarize(list(rows), paper=True),
    )


def board(at, version):
    built = (at + timedelta(seconds=version)).isoformat()
    item = dict(
        offer(),
        book_status="fresh",
        revision=str(version) * 64,
        calculation=dict(status="positive", net_ev_percent=str(version)),
        dashboard_depth=dict(status="full_size", available_purchase_usd="99"),
    )
    return dict(
        worktable=True,
        snapshot_version=str(version),
        snapshot_state="ready",
        read_at=built,
        snapshot_built_at=built,
        publication_revision=built,
        served_at=built,
        snapshot_valid_until=(at + timedelta(seconds=60)).isoformat(),
        rows=[item],
        total=1,
        offset=0,
    )


def test_live_grade_after_tab_return(screen):
    page = screen
    at = datetime.now(timezone.utc)
    payload = portfolio(at, purchase())
    page.route("**" + API + "?*", lambda route: route.fulfill(json=payload))
    with page.expect_request("**" + API + "?*") as initial:
        page.goto(STUDY + "trades" + "&sort=ev")
    assert "sort=ev" in urlparse(initial.value.url).query.split("&")
    expect(page.get_by_role("link", name="Active · 1", exact=True)).to_have_attribute(
        "aria-current", "page"
    )
    trade = page.locator(".portfolio-trade")
    expect(trade).to_contain_text("Pending")
    summary = page.locator(".portfolio-figures")
    expect(summary.locator("dd")).to_have_text(["1", "1", "$5.49", "+3.16%", "+$0.17"])
    page.evaluate("hide(true)")
    payload = portfolio(at + timedelta(minutes=5), purchase(state="win"))
    page.clock.fast_forward(300_000)
    with page.expect_request("**" + API + "?*") as resumed:
        page.evaluate("hide(false)")
    assert "sort=ev" in urlparse(resumed.value.url).query.split("&")
    expect(page.get_by_text("No active trades.", exact=True)).to_be_visible()
    expect(page.get_by_text("1 won", exact=False)).to_be_visible()
    expect(summary).to_have_count(0)
    expect(page.locator("#report")).not_to_contain_text("Unavailable")


def test_active_summary_requires_complete_execution_terms(screen):
    at = datetime.now(timezone.utc)
    payload = portfolio(at, purchase(modeled_stake_usd=None), purchase(2))
    screen.route("**" + API + "?*", lambda route: route.fulfill(json=payload))
    screen.goto(STUDY + "trades")
    expect(screen.locator(".portfolio-figures dd")).to_have_text(["2", "1"])
    expect(
        screen.get_by_text("1 trade lacks execution evidence.", exact=False)
    ).to_be_visible()
    expect(screen.locator(".portfolio-trade")).to_have_count(2)


def test_ranked_warns_while_resumed_read_is_pending(screen):
    page = screen
    at = datetime.now(timezone.utc)
    held = []
    page.route("**" + BOARD + "?*", lambda route: held.append(route))
    page.route(
        "**" + BOARD + "?*", lambda route: route.fulfill(json=board(at, 1)), times=1
    )
    page.goto(ORIGIN)
    value = page.locator("#dashboard-rows .dashboard-quoted-ev")
    expect(value).to_have_text("+1.00%")
    page.evaluate("hide(true)")
    with page.expect_request("**" + BOARD + "?*"):
        page.evaluate("hide(false)")
    expect(page.locator("#dashboard-status")).to_contain_text("Checking")
    expect(value).to_have_text("+1.00%")
    held.pop().fulfill(json=board(at, 2))
    expect(value).to_have_text("+2.00%")
    expect(page.locator("#dashboard-status")).not_to_contain_text("Checking")


def test_ranked_foreground_wake_offline_and_out_of_order(screen):
    page = screen
    at = datetime.now(timezone.utc)
    version = 1
    calls, held = [], []

    def serve(route):
        calls.append(version)
        if version == 0:
            held.append(route)
        elif version == -1:
            route.fulfill(status=503)
        elif version == -2:
            assert route.request.headers.get("if-none-match") == '"3"'
            route.fulfill(status=304)
        else:
            route.fulfill(json=board(at, version))

    page.route("**" + BOARD + "?*", serve)
    page.goto(ORIGIN)
    value = page.locator("#dashboard-rows .dashboard-quoted-ev")
    status = page.locator("#dashboard-status")
    expect(value).to_have_text("+1.00%")
    version = 2
    page.clock.fast_forward(5100)
    expect(value).to_have_text("+2.00%")
    version = 0
    with page.expect_request("**" + BOARD + "?*"):
        page.evaluate("hide(true); hide(false); dispatchEvent(new Event('online'))")
    expect(status).to_contain_text("Checking")
    assert len(held) == 1
    version = 3
    page.evaluate("hide(true); hide(false)")
    expect(value).to_have_text("+3.00%")
    held.pop().fulfill(json=board(at, 1))
    page.clock.fast_forward(500)
    expect(value).to_have_text("+3.00%")
    assert page.evaluate("window.subscriptions") == 1
    version = -2
    page.evaluate("hide(true); hide(false)")
    expect(status).not_to_contain_text("Checking")
    expect(value).to_have_text("+3.00%")
    version = -1
    page.evaluate("dispatchEvent(new Event('offline'))")
    expect(status).to_contain_text("Offline")
    page.evaluate("dispatchEvent(new Event('online'))")
    expect(status).to_contain_text("last successful read")
    version = 4
    page.clock.fast_forward(90_000)
    expect(value).to_have_text("+4.00%")
    assert calls == [1, 2, 0, 3, -2, -1, 4]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_late_refresh_cannot_replace_newer_results_or_collapse_detail(screen):
    page = screen
    at = datetime.now(timezone.utc)
    payload = portfolio(at, purchase(state="win"))
    held = []
    path = "**" + API + "?*"
    page.route(path, lambda route: route.fulfill(json=payload))
    page.goto(STUDY + "trades&status=settled")
    row = page.locator(".portfolio-trade")
    row.press("Enter")
    expect(row).to_have_attribute("aria-pressed", "true")
    page.route(path, lambda route: held.append(route), times=1)
    refresh = page.get_by_role("button", name="Refresh", exact=True)
    with page.expect_request(path):
        refresh.click()
    payload = portfolio(at + timedelta(minutes=5), purchase(state="loss"))
    refresh.click()
    expect(row).to_contain_text("Loss")
    held.pop().fulfill(json=portfolio(at, purchase(state="win")))
    expect(row).to_have_attribute("aria-pressed", "true")
    page.route(path, lambda route: route.fulfill(status=503), times=1)
    refresh.click()
    expect(page.locator("#feedback")).to_contain_text("stale")
    expect(row).to_contain_text("Loss")
    expect(row).to_have_attribute("aria-pressed", "true")
