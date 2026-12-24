"""Idle-tab recovery with held responses, no live services or provider access."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import expect, sync_playwright

from app.research.availability_report import summarize
from browser_tests.test_pregame_current import offer
from tests.test_verified_portfolio import purchase

ASSETS = Path(__file__).resolve().parents[1] / "app/dashboard/opportunity_static/current"
ORIGIN = "http://predict.fixture"
RUN = "00000000-1111-2222-3333-444444444444"
STUDY = f"{ORIGIN}/experiments?view=availability&run={RUN}&panel="
API = "/api/research/workspace/availability"
BOARD = "/api/research/dashboard"


@pytest.fixture(params=[390, 1360])
def screen(request):
    with sync_playwright() as engine:
        browser = engine.chromium.launch()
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
            name = {"/": "dashboard.html", "/experiments": "experiment-workspace.html"}.get(
                path, Path(path).name
            )
            if (ASSETS / name).is_file():
                route.fulfill(path=ASSETS / name)
            else:
                route.fulfill(status=404)

        page.route("**/*", assets)
        yield page
        browser.close()
        assert not errors


def portfolio(at, *rows):
    run = dict(id=RUN, started_at=at.isoformat(), stopped_at=None, settings=dict(
        paper_policy="first-full-v1", venues=["kalshi", "polymarket_us"]
    ))
    return dict(run=run, current=run, runs=[run], settings=run["settings"],
                gaps=[], as_of=at.isoformat(), **summarize(list(rows), paper=True))


def board(at, version):
    built = (at + timedelta(seconds=version)).isoformat()
    item = dict(offer(), book_status="fresh", revision=str(version) * 64,
                calculation=dict(status="positive", net_ev_percent=str(version)),
                dashboard_depth=dict(status="full_size", available_purchase_usd="99"))
    return dict(worktable=True, snapshot_version=str(version), snapshot_state="ready",
                read_at=built, snapshot_built_at=built, publication_revision=built,
                served_at=built, snapshot_valid_until=(at + timedelta(seconds=60)).isoformat(),
                rows=[item], total=1, offset=0)


def test_live_grade_after_tab_return(screen):
    page = screen
    at = datetime.now(timezone.utc)
    payload = portfolio(at, purchase())
    page.route("**" + API + "?*", lambda route: route.fulfill(json=payload))
    page.goto(STUDY + "active")
    trade = page.locator(".portfolio-trade > summary")
    expect(trade).to_contain_text("Pending")
    page.evaluate("hide(true)")
    payload = portfolio(at + timedelta(minutes=5), purchase(state="win"))
    page.clock.fast_forward(300_000)
    with page.expect_request("**" + API + "?*"):
        page.evaluate("hide(false)")
    expect(page.get_by_text("No active trades.", exact=True)).to_be_visible()
    expect(page.get_by_text("1 won", exact=False)).to_be_visible()


def test_ranked_warns_while_resumed_read_is_pending(screen):
    page = screen
    at = datetime.now(timezone.utc)
    held = []
    page.route("**" + BOARD + "?*", lambda route: held.append(route))
    page.route("**" + BOARD + "?*", lambda route: route.fulfill(json=board(at, 1)), times=1)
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
