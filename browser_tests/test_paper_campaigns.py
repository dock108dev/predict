"""Old tabs cannot relaunch retired work. Historical navigation stays passive."""

import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ASSETS = Path("app/dashboard/opportunity_static/current")


def check_layout(page):
    for theme in ("light", "dark"):
        page.evaluate("(v)=>document.documentElement.dataset.theme=v", theme)
        for width in (320, 390, 540, 768, 1280):
            page.set_viewport_size({"width": width, "height": 844})
            assert page.evaluate(
                "document.documentElement.scrollWidth <= innerWidth"
            ), (theme, width)


def test_legacy_stop_and_failed_refresh_preserve_the_current_target():
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(
            executable_path=os.getenv("PREDICT_CI_CHROMIUM")
        )
        page = browser.new_page()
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
                writes.append((request.method, request.url, request.post_data_json))
                route.fulfill(status=503)
            elif request.url.endswith("/state"):
                route.fulfill(json=state)
            elif "/admin?section=preferences" in request.url:
                route.fulfill(path=ASSETS / "settings.html")
            elif "/paper-trading?" in request.url:
                route.fulfill(path=ASSETS / "paper-trading.html")
            elif "/view/current/" in request.url:
                route.fulfill(path=ASSETS / request.url.split("/")[-1])
            else:
                route.fulfill(status=503)

        page.route("**/*", serve)
        history = "/paper-trading?start=2026-11-01&end=2026-11-30"
        url = "http://predict.fixture" + history
        page.goto(url)
        stop = page.get_by_role("button", name="Stop legacy Markets")
        expect(page.get_by_text("Worker · unavailable")).to_be_visible()
        expect(page.locator("#authority")).to_contain_text("Kalshi source held")
        # Even if history fails, every view remains reachable for the selected dates.
        navigation = page.get_by_role("navigation", name="Paper Trading", exact=True)
        for view in ("Offers", "Audit", "Decisions", "Trades", "Results", "Settings"):
            tab = navigation.get_by_role("link", name=view, exact=True)
            expect(tab).to_be_visible()
            expect(tab).to_have_attribute("href", f"{history}&panel={view.lower()}")
        expect(stop).to_have_count(0)
        assert page.url == url
        check_layout(page)
        page.route("**/state", lambda route: route.abort(), times=1)
        page.get_by_role("button", name="Refresh", exact=True).press("Enter")
        expect(page.locator("#authority")).to_contain_text("Current state unknown")
        expect(stop).to_have_count(0)

        page.get_by_role("link", name="Paper Trading controls").press("Enter")
        expect(stop).to_be_visible()
        check_layout(page)
        page.route("**/state", lambda route: route.abort(), times=1)
        page.get_by_role("button", name="Reload settings").press("Enter")
        notice = page.locator("#paper-notice")
        expect(notice).to_contain_text("Current state unknown")
        assert not writes
        stop.press("Enter")
        expect(notice).to_contain_text("Command unconfirmed")
        expect(notice).to_contain_text("Kalshi source held")
        assert writes == [
            (
                "POST",
                "http://predict.fixture/api/admin/paper-trading",
                dict(action="stop", expected_run=state["expected_run"]),
            )
        ]
        expect(page.get_by_role("button", name="Enable")).to_have_count(0)
        state.update(
            legacy=None,
            schedules=[dict(name="Older schedule", cutoff_at="2026-12-31T01:00:00Z")],
            blockers=["A recorded cutoff cannot change."],
        )
        page.reload()
        expect(page.locator("#paper-actions")).to_contain_text(
            "Earlier schedule active"
        )
        expect(page.locator("#paper-actions button")).to_have_count(0)
        expect(page.get_by_role("link", name="Collection controls")).to_have_attribute(
            "href", "/admin?section=operations#collection"
        )
        check_layout(page)
        page.goto(url)
        expect(page.locator("#authority")).to_contain_text("Earlier schedule active")
        expect(page.locator("#authority button")).to_have_count(0)
        assert len(writes) == 1
        browser.close()
