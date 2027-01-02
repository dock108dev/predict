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


def test_delivery_signals_and_settings_draft_across_recovery():
    from app.comparison.paper_rules import DEFAULTS

    now = "2026-12-10T18:00:00Z"
    usage = dict(paper_bytes=8388608, sql_bytes=16777216, free_bytes=33554432)
    pipeline = dict(
        packets=174,
        timers=9,
        age_seconds=91,
        live_bytes=524288,
        consumed_at=None,
        compared_at=None,
        resumed_at=None,
        usage=usage,
        remaining=dict(usage, paper_bytes=0),
        growth=dict(
            daily_bytes=dict(paper_bytes=1048576),
            hours=12,
            days_left=0,
            first_limit="paper_bytes",
        ),
        blocked=True,
        admission_refused=True,
        reservations=2097152,
        warning="Storage running low.",
    )
    state = dict(
        enabled=True,
        collection="active",
        worker="fresh",
        worker_at=now,
        as_of=now,
        expected_run="period-1",
        can_enable=False,
        can_proceed=False,
        blockers=[
            "Offer delivery halted. New checks are blocked.",
            "Automatic recovery is waiting for storage and ordered delivery.",
        ],
        schedules=[],
        rules=DEFAULTS,
        defaults=DEFAULTS,
        rule_id="0",
        history=[dict(id="0", rules=DEFAULTS)],
        halted_at=now,
        delivery_delayed=True,
        pipeline=pipeline,
    )
    writes = []

    def serve(route):
        request = route.request
        if request.url.endswith("/state"):
            if request.method == "GET":
                route.fulfill(json=state)
                return
            writes.append(request.post_data_json)
            route.fulfill(status=403, json={"error": "Owner access required."})
        elif "/view/current/" in request.url:
            route.fulfill(path=ASSETS / request.url.split("/")[-1])
        elif "/admin?section=preferences" in request.url:
            route.fulfill(path=ASSETS / "settings.html")
        elif "/paper-trading?" in request.url:
            route.fulfill(path=ASSETS / "paper-trading.html")
        else:
            route.fulfill(status=404)

    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(
            executable_path=os.getenv("PREDICT_CI_CHROMIUM")
        )
        page = browser.new_page()
        page.route("**/*", serve)
        page.clock.install()
        page.goto("http://predict.fixture/paper-trading?panel=settings")
        authority = page.locator("#authority")
        expect(authority).to_contain_text("New checks · Blocked")
        expect(authority).to_contain_text("Worker · fresh")
        expect(
            authority.get_by_role("link", name="Inspect halt in Support")
        ).to_have_attribute(
            "href",
            "/admin?section=support&run=period-1&back=%2Fpaper-trading%3Fpanel%3Dsettings",
        )
        progress = authority.locator(".paper-progress")
        progress.locator("summary").press("Enter")
        expect(progress).to_contain_text("174 pending")
        expect(progress).to_contain_text("0 MiB available")
        authority.locator(".paper-alerts summary").click()
        expect(authority.get_by_text("Storage running low.")).to_be_visible()
        draft = page.get_by_label("Minimum EV (%)")
        draft.fill("4.50")
        check_layout(page)
        page.clock.fast_forward(16000)
        expect(progress.locator("dl")).to_be_visible()
        expect(draft).to_be_focused()
        page.locator("#refresh").click()
        expect(draft).to_have_value("4.50")
        preview = page.get_by_role("button", name="Preview changes")
        preview.click()
        expect(page.locator(".review-editor [role=status]")).to_contain_text(
            "Owner access required."
        )
        assert [
            (r["action"], r["expected_run"], r["rules"]["minimum_ev_bps"])
            for r in writes
        ] == [("preview_rules", "period-1", 450)]
        page.route("**/state", lambda route: route.abort(), times=1)
        page.clock.fast_forward(16000)
        expect(authority).to_contain_text("Current state unknown")
        expect(preview).to_be_disabled()
        expect(draft).to_have_value("4.50")
        state.update(
            halted_at=None,
            delivery_delayed=False,
            blockers=["SportsGameOdds credit hold."],
        )
        pipeline.update(
            blocked=False,
            admission_refused=False,
            warning=None,
            packets=0,
            age_seconds=0,
            remaining=usage,
        )
        page.clock.fast_forward(16000)
        expect(authority).to_contain_text("SportsGameOdds credit hold")
        expect(preview).to_be_enabled()
        state.update(expected_run="period-2", can_proceed=True, blockers=[])
        pipeline.update(resumed_at=now)
        page.clock.fast_forward(16000)
        expect(authority).to_contain_text("New checks · Ready")
        expect(progress).to_contain_text("Awaiting first consumption")
        expect(preview).to_be_disabled()
        expect(draft).to_have_value("4.50")
        expect(page.locator(".review-editor [role=status]")).to_contain_text(
            "Period or rules changed."
        )
        pipeline.update(consumed_at=now)
        page.clock.fast_forward(16000)
        expect(progress).to_contain_text("Received")
        state.update(enabled=False, can_proceed=False, can_enable=True, worker="off")
        page.clock.fast_forward(16000)
        expect(authority).to_contain_text("Off")
        page.get_by_role("link", name="Paper Trading controls").click()
        enable = page.get_by_role("button", name="Enable", exact=True)
        enable.press("Enter")
        dialog = page.get_by_role("dialog")
        dialog.locator("summary").click()
        expect(dialog).to_contain_text("$10.00")
        check_layout(page)
        page.keyboard.press("Escape")
        expect(enable).to_be_focused()
        assert len(writes) == 1
        browser.close()
