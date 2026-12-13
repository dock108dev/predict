"""Use game results, trades, and coverage across the installed pages."""

import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from app.dashboard.workspace_app import ASSETS, WORKSPACE_ASSETS
from app.dashboard.workspace_routes import PAGES


def test_reference_block_stays_separate_from_native_books_and_retains_last_status():
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    receipt = now - timedelta(minutes=5)
    reset = now + timedelta(minutes=25)
    reference = dict(
        state="blocked",
        reason_code="sgo_provider_interval_limit",
        interval="per-hour",
        metric="objects",
        interval_used=2000,
        interval_limit=2000,
        last_valid_receipt_at=receipt.isoformat(),
        observed_at=now.isoformat(),
        provider_reset_at=reset.isoformat(),
    )
    collection_responses = iter(
        [
            (200, reference),
            (503, None),
            (
                200,
                dict(
                    reference,
                    state="ready",
                    reason_code=None,
                    observed_at=receipt.isoformat(),
                ),
            ),
            (200, dict(reference, state="ready", reason_code=None)),
            (200, dict(reference, retry_at=reset.isoformat())),
            (
                200,
                dict(
                    reference, state="stale", reason_code="research_retention_capacity"
                ),
            ),
        ]
    )

    def serve(route):
        path = urlsplit(route.request.url).path
        if path in PAGES:
            route.fulfill(path=ASSETS / PAGES[path], content_type="text/html")
        elif path == "/api/workspace/collection":
            status, reported = next(collection_responses)
            route.fulfill(
                status=status,
                json=dict(
                    state="Collecting",
                    last_pull_at=receipt.isoformat(),
                    sportsbook_reference=reported,
                ),
            )
        elif path == "/api/research/dashboard":
            route.fulfill(
                json=dict(
                    rows=[],
                    total=0,
                    offset=0,
                    read_at=now.isoformat(),
                    venue_books=[
                        dict(
                            venue="novig",
                            access={},
                            expiries=[dict(at=reset.isoformat(), count=1)],
                        )
                    ],
                )
            )
        elif path == "/api/research/workspace/paper-trades":
            route.fulfill(
                json=dict(campaign=None, campaigns=[], rows=[], has_next=False)
            )
        elif path.startswith("/view/current/") and Path(path).name in WORKSPACE_ASSETS:
            route.fulfill(path=ASSETS / Path(path).name)
        else:
            route.fulfill(status=404)

    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(
            executable_path=os.getenv("PREDICT_CI_CHROMIUM")
        )
        page = browser.new_page(viewport={"width": 390, "height": 850})
        page.route("**/*", serve)
        page.goto("http://predict.fixture/")
        reference_issue = page.locator("#dashboard-reference-issue")
        expect(reference_issue).to_have_text("Sportsbook updates blocked")
        reference_issue.click()
        native_books = page.get_by_role("region", name="Venue markets")
        expect(native_books).to_contain_text("1 market with a stored price")
        banner = page.locator("[data-reference-collection]")
        expect(banner).to_contain_text("Sportsbook references blocked (SportsGameOdds)")
        expect(banner).to_contain_text(
            "Provider per-hour object limit blocks collection (2,000 of 2,000 used)"
        )
        expect(banner).to_contain_text("Last valid receipt")
        expect(banner).to_contain_text("Retry time unknown")
        collection = page.locator(".workspace-collection summary")
        collection.click()
        expect(banner).to_contain_text("Status refresh unavailable")
        expect(reference_issue).to_be_visible()
        expect(banner).to_contain_text("Retry time unknown")
        collection.click()
        collection.click()
        expect(banner).to_contain_text("Awaiting refreshed reference status")
        collection.click()
        collection.click()
        expect(banner).to_be_hidden()
        expect(reference_issue).to_be_hidden()
        expect(
            page.get_by_text("Sportsbook references ready (SportsGameOdds)", exact=True)
        ).to_be_visible()
        expect(native_books).to_contain_text("1 market with a stored price")

        page.get_by_role("link", name="Experiments", exact=True).click()
        expect(banner).to_have_count(0)
        details = page.locator(".workspace-collection")
        message = "Provider per-hour object limit blocks collection"
        expect(details).to_contain_text(message)
        expect(details.get_by_text(message, exact=False)).to_be_hidden()
        collection.click()
        expect(details).to_contain_text("Sportsbook references stale (SportsGameOdds)")
        expect(details).to_contain_text(
            "The latest scheduled pull could not reserve space for sportsbook receipts."
        )
        for width in (320, 393):
            page.set_viewport_size({"width": width, "height": 850})
            nav = page.get_by_role("navigation", name="Main")
            nav_bounds = nav.bounding_box()
            collection_bounds = collection.bounding_box()
            popover_bounds = page.locator(".workspace-collection > div").bounding_box()
            assert collection_bounds["y"] <= nav_bounds["y"]
            assert nav_bounds["x"] < collection_bounds["x"]
            for name, href in (
                ("Audit", "/admin?section=data-flow"),
                ("Settings", "/settings"),
            ):
                item = nav.get_by_role("link", name=name, exact=True)
                expect(item).to_be_in_viewport()
                expect(item).to_have_attribute("href", href)
            assert 0 <= popover_bounds["x"]
            assert popover_bounds["x"] + popover_bounds["width"] <= width
            assert page.evaluate("document.documentElement.scrollWidth") == width
        browser.close()
