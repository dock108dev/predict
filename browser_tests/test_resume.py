"""Idle-tab recovery with held responses, no live services or provider access."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import expect, sync_playwright

from app.research.availability_report import summarize
from browser_tests.test_pregame_current import offer
from tests.test_verified_portfolio import purchase

ASSETS = (
    Path(__file__).resolve().parents[1] / "app/dashboard/opportunity_static/current"
)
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
            name = {
                "/": "dashboard.html",
                "/experiments": "experiment-workspace.html",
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
    run = dict(
        id=RUN,
        started_at=at.isoformat(),
        stopped_at=None,
        settings=dict(paper_policy="first-full-v1", venues=["kalshi", "polymarket_us"]),
    )
    return dict(
        run=run,
        current=run,
        runs=[run],
        settings=run["settings"],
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


@pytest.mark.parametrize("panel", ["active", "unknown-panel"])
def test_live_grade_after_tab_return(screen, panel):
    page = screen
    at = datetime.now(timezone.utc)
    payload = portfolio(at, purchase())
    page.route("**" + API + "?*", lambda route: route.fulfill(json=payload))
    with page.expect_request("**" + API + "?*") as initial:
        page.goto(STUDY + panel + "&sort=ev")
    assert "sort=ev" in urlparse(initial.value.url).query.split("&")
    expect(
        page.get_by_role("link", name="Active trades", exact=True)
    ).to_have_attribute("aria-current", "page")
    trade = page.locator(".portfolio-trade > summary")
    expect(trade).to_contain_text("Pending")
    page.evaluate("hide(true)")
    payload = portfolio(at + timedelta(minutes=5), purchase(state="win"))
    page.clock.fast_forward(300_000)
    with page.expect_request("**" + API + "?*") as resumed:
        page.evaluate("hide(false)")
    assert "sort=ev" in urlparse(resumed.value.url).query.split("&")
    expect(page.get_by_text("No active trades.", exact=True)).to_be_visible()
    expect(page.get_by_text("1 won", exact=False)).to_be_visible()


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


def test_live_portfolio_preserves_state_and_rejects_older_data(screen):
    page = screen
    at = datetime.now(timezone.utc)
    current = portfolio(at, purchase(2), purchase(1))
    calls = []

    def serve(route):
        calls.append(route.request.url)
        route.fulfill(json=current)

    page.route("**" + API + "?*", serve)
    page.goto(STUDY + "active&sort=ev&venue=kalshi")
    page.get_by_text("Filter & sort").click()
    search = page.get_by_role("searchbox")
    search.fill("draft filter")
    item = page.locator('.portfolio-trade[data-trade="1"]')
    summary = item.locator("summary")
    summary.press("Enter")
    details = item.get_by_role("button", name="Inspect evidence #1")
    details.focus()
    page.evaluate("window.scrollTo(0, 100)")
    top = page.evaluate("scrollY")
    first = current
    # An added trade can move the focused trade to a different list index.
    current = portfolio(
        at + timedelta(minutes=1), purchase(3), purchase(2), purchase(1)
    )
    page.evaluate("""() => {
      hide(true); hide(false);
      dispatchEvent(new PageTransitionEvent("pageshow", {persisted:true}));
      dispatchEvent(new Event("online"));
    }""")
    expect(page.locator(".portfolio-trade")).to_have_count(3)
    assert len(calls) == 2
    assert all(RUN in s and "venue=kalshi" in s and "sort=ev" in s for s in calls)
    expect(search).to_have_value("draft filter")
    expect(details).to_be_focused()
    assert page.evaluate("scrollY") == top
    # An older server response must not replace the visible report.
    newest, current = current, first
    page.evaluate("dispatchEvent(new Event('online'))")
    status = page.locator("#experiments-status")
    expect(status).to_contain_text("delayed")
    expect(page.locator(".portfolio-trade")).to_have_count(3)
    current = newest
    page.evaluate("dispatchEvent(new Event('offline'))")
    expect(status).to_contain_text("Offline")
    page.evaluate("dispatchEvent(new Event('online'))")
    expect(status).to_be_hidden()
    expect(details).to_be_focused()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_performance_refresh_same_cutoff_restore_and_pin(screen):
    page = screen
    at = datetime.now(timezone.utc)
    data = portfolio(at, purchase())
    calls = []

    def serve(route):
        calls.append(route.request.url)
        route.fulfill(json=data)

    page.route("**" + API + "?*", serve)
    page.goto(STUDY + "performance")
    expect(page.get_by_text("No matching wins or losses yet.")).to_be_visible()
    page.evaluate(
        "dispatchEvent(new PageTransitionEvent('pagehide', {persisted:true}))"
    )
    page.clock.fast_forward(300_000)
    assert len(calls) == 1
    data = portfolio(at + timedelta(minutes=5), purchase(state="win"))
    page.evaluate(
        "dispatchEvent(new PageTransitionEvent('pageshow', {persisted:true}))"
    )
    expect(page.get_by_text("1 of 1 trade compared")).to_be_visible()
    expect(page.locator(".portfolio-figures")).to_contain_text("+$25.00")
    data = portfolio(at + timedelta(minutes=6), purchase(state="loss"))
    page.clock.fast_forward(61_000)
    expect(page.locator(".portfolio-figures")).to_contain_text("-$5.49")
    assert len(calls) == 3
    page.goto(STUDY + "performance&through=1")
    expect(
        page.get_by_text("Showing observations through #1", exact=False)
    ).to_be_visible()
    data = portfolio(at + timedelta(minutes=8), purchase(state="win"))
    page.evaluate("hide(true); hide(false); dispatchEvent(new Event('online'))")
    page.clock.fast_forward(120_000)
    assert len(calls) == 4
    expect(page.locator(".portfolio-figures")).to_contain_text("-$5.49")
    page.get_by_role("button", name="Refresh", exact=True).click()
    expect(page.locator(".portfolio-figures")).to_contain_text("+$25.00")
    assert "through=" not in page.url and "through=" not in calls[-1]


def test_settled_ignores_superseded_read_and_recovers_from_error(screen):
    page = screen
    at = datetime.now(timezone.utc)
    state = "empty"
    held = []

    def serve(route):
        if state == "slow":
            held.append(route)
        elif state == "failed":
            route.fulfill(status=503)
        else:
            route.fulfill(
                json=portfolio(
                    at + timedelta(minutes=2 if state == "win" else 0),
                    purchase(state="win" if state == "win" else "pending"),
                )
            )

    page.route("**" + API + "?*", serve)
    page.goto(STUDY + "settled")
    expect(page.get_by_text("No settled trades yet.")).to_be_visible()
    state = "failed"
    page.evaluate("dispatchEvent(new Event('online'))")
    status = page.locator("#experiments-status")
    expect(status).to_contain_text("delayed")
    state = "slow"
    with page.expect_request("**" + API + "?*"):
        page.evaluate("dispatchEvent(new Event('online'))")
    expect(status).to_contain_text("Checking paper results")
    expect(page.get_by_text("No settled trades yet.")).to_be_visible()
    state = "win"
    page.evaluate("hide(true); hide(false)")
    expect(page.locator(".portfolio-trade summary")).to_contain_text("Win")
    held.pop().fulfill(json=portfolio(at, purchase()))
    page.clock.fast_forward(500)
    expect(page.locator(".portfolio-trade summary")).to_contain_text("Win")
    expect(status).to_be_hidden()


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


def test_passive_read_cannot_interfere_with_stop(screen):
    page = screen
    at = datetime.now(timezone.utc)
    methods, held = [], []

    def serve(route):
        methods.append(route.request.method)
        if route.request.method == "POST":
            held.append(route)
        else:
            route.fulfill(json=portfolio(at, purchase()))

    page.route("**" + API + "*", serve)
    page.goto(STUDY + "active")
    stop = page.get_by_role("button", name="Stop paper experiment")
    with page.expect_request("**" + API):
        stop.click()
    page.evaluate("hide(true); hide(false); dispatchEvent(new Event('online'))")
    page.clock.fast_forward(30_000)
    expect(stop).to_be_disabled()
    status = page.locator("#experiments-status")
    expect(status).to_contain_text("Stopping")
    held.pop().fulfill(status=503, json={"error": "Unknown result"})
    expect(status).to_contain_text("Could not confirm")
    page.clock.fast_forward(120_000)
    expect(status).to_contain_text("Could not confirm")
    expect(page.get_by_role("button", name="Refresh", exact=True)).to_be_enabled()
    assert methods == ["GET", "POST"]


def test_pinned_restore_retains_expansion_and_focus(screen):
    page = screen
    calls = []

    def serve(route):
        calls.append(route.request.url)
        route.fulfill(json=portfolio(datetime.now(timezone.utc), purchase()))

    page.route("**" + API + "?*", serve)
    page.goto(STUDY + "active&through=1")
    page.locator(".portfolio-trade summary").click()
    inspect = page.get_by_role("button", name="Inspect evidence #1")
    inspect.focus()
    page.evaluate(
        "dispatchEvent(new PageTransitionEvent('pagehide', {persisted:true}))"
    )
    page.clock.fast_forward(300_000)
    page.evaluate(
        "dispatchEvent(new PageTransitionEvent('pageshow', {persisted:true}))"
    )
    expect(inspect).to_be_focused()
    assert len(calls) == 1 and "through=1" in calls[0]
