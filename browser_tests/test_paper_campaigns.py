"""Old tabs cannot relaunch retired work. Historical navigation stays passive."""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

ASSETS = Path("app/dashboard/opportunity_static/current")


@pytest.mark.parametrize("width", [320, 390, 540, 768, 1280])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_legacy_stop_and_failed_refresh_preserve_the_current_target(width, theme):
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(
            executable_path=os.getenv("PREDICT_CI_CHROMIUM")
        )
        page = browser.new_page(viewport={"width": width, "height": 844})
        page.set_default_timeout(4000)
        writes = []
        state = dict(
            enabled=False,
            legacy="Markets",
            collection="stopped",
            worker="unavailable",
            worker_at=None,
            can_enable=False,
            schedules=[],
            as_of="2026-12-29T10:15:00Z",
            expected_run="00000000-1111-2222-3333-444444444444",
            blockers=[
                "Stop legacy Markets before enabling Paper Trading.",
                "Kalshi source held.",
            ],
        )

        def serve(route):
            request = route.request
            if request.method != "GET":
                writes.append(request.post_data_json)
                route.fulfill(status=503)
            elif request.url.endswith("/state"):
                route.fulfill(json=state)
            elif "/paper-trading?" in request.url:
                route.fulfill(path=ASSETS / "paper-trading.html")
            elif "/view/current/" in request.url:
                route.fulfill(path=ASSETS / request.url.split("/")[-1])
            else:
                route.fulfill(status=503)

        page.route("**/*", serve)
        url = "http://predict.fixture/paper-trading?start=2026-11-01&end=2026-11-30"
        page.goto(url)
        page.evaluate("(v)=>document.documentElement.dataset.theme=v", theme)
        stop = page.get_by_role("button", name="Stop legacy Markets")
        expect(stop).to_be_visible()
        expect(page.get_by_text("Worker · unavailable")).to_be_visible()
        expect(page.locator("#authority")).to_contain_text("Kalshi source held")
        expect(page.locator(".experiment-nav a")).to_have_count(5)
        assert page.url == url
        assert layout_fits(page)
        page.route("**/state", lambda route: route.abort(), times=1)
        page.get_by_role("button", name="Refresh", exact=True).press("Enter")
        expect(page.locator("#authority")).to_contain_text("Current state unknown")
        assert not writes
        stop.click()
        expect(page.locator("#feedback")).to_contain_text("unconfirmed")
        assert writes == [dict(action="stop", expected_run=state["expected_run"])]
        expect(page.get_by_role("button", name="Enable")).to_have_count(0)
        state.update(
            legacy=None,
            schedules=[dict(name="Older schedule", cutoff_at="2026-12-31T01:00:00Z")],
            blockers=["A recorded cutoff cannot change."],
        )
        page.reload()
        expect(page.locator("#authority")).to_contain_text("Earlier schedule active")
        expect(page.get_by_role("button", name="Enable")).to_have_count(0)
        expect(page.get_by_role("link", name="Collection controls")).to_have_attribute(
            "href", "/admin?section=operations#collection"
        )
        assert len(writes) == 1
        browser.close()


def layout_fits(page):
    return page.evaluate("document.documentElement.scrollWidth <= innerWidth")
