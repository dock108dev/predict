"""Admin groups preserve independent controls and connect issues to retained evidence."""

import asyncio
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import async_playwright, expect
import pytest

from browser_tests.test_pregame_current import ASSETS


@pytest.mark.parametrize("width", [390, 1360])
def test_admin_operations_trace_jobs_database_and_preferences(width):
    async def journey():
        writes = []
        errors = []
        status = dict(
            dispatch_enabled=True,
            runtime_id="fixture-runtime",
            candidate_digest="fixture-digest",
            config=dict(aggregate_provider="sportsgameodds"),
            data_runtime=dict(healthy=True, paused_sources=[]),
            sources=[],
            exclusions=[
                dict(
                    source="novig",
                    event_id="fixture-event",
                    market_id="fixture-market",
                    reason="participant_roles_unverified",
                )
            ],
            issues=[
                dict(
                    provider="sportsgameodds",
                    code="source_commit_failed",
                    impact="A source publication failed.",
                    next_action="Inspect the original request.",
                    attempt_id="fixture-attempt",
                    last_at="2026-12-19T15:00:00Z",
                ),
                dict(
                    provider="service",
                    code="database_unavailable",
                    impact="A runtime-only failure without a request receipt.",
                    runtime_id="fixture-runtime",
                    attempt_id="fixture-runtime",
                    last_at="2026-12-19T15:00:00Z",
                ),
            ],
            worker_health=dict(
                paper=dict(
                    decisions=dict(state="running", due=1, committed=1),
                    grading=dict(state="waiting", pending_finals=1),
                )
            ),
        )
        paper = dict(state="active", cutoff_at="2026-12-22T23:27:00Z")

        async def serve(route):
            request = route.request
            url = urlsplit(request.url)
            query = parse_qs(url.query)
            if request.method != "GET":
                writes.append((url.path, request.post_data_json))
            if url.path == "/admin":
                section = query.get("section", [""])[0]
                name = (
                    "admin-database.html"
                    if section == "database"
                    else (
                        "settings.html"
                        if section in ("operations", "preferences", "calculations")
                        else "administration.html"
                    )
                )
                await route.fulfill(path=ASSETS / name)
            elif url.path.startswith("/view/current/"):
                await route.fulfill(path=ASSETS / Path(url.path).name)
            elif url.path == "/api/admin/status":
                await route.fulfill(json=status)
            elif url.path == "/api/admin/current" and request.method == "POST":
                status["dispatch_enabled"] = (
                    request.post_data_json["action"] == "recover"
                )
                await route.fulfill(json=status)
            elif url.path == "/api/workspace/status":
                await route.fulfill(
                    json=dict(
                        storage={},
                        readiness={},
                        reference_scope=dict(books=[]),
                        fee_mode=dict(enabled=True),
                    )
                )
            elif url.path == "/api/workspace/mens-d1/status":
                await route.fulfill(
                    json=dict(
                        source="college_basketball_data",
                        credits={},
                        storage={},
                        overdue_jobs=1,
                        jobs=[
                            dict(
                                source="college_basketball_data",
                                game_date="2026-12-19",
                                purpose="results",
                                state="failed",
                                attempts=2,
                                last_reason="provider_result_unavailable",
                            )
                        ],
                    )
                )
            elif url.path == "/api/admin/activity-mode":
                await route.fulfill(
                    json=dict(settings=dict(monitor_interval_seconds=900))
                )
            elif url.path == "/api/research/workspace/execution":
                await route.fulfill(
                    json=dict(
                        live_configurations=[],
                        paper_connection=dict(state="verified"),
                        paper_automation=paper,
                    )
                )
            elif (
                url.path == "/api/research/workspace/execution/paper/control"
                and request.method == "POST"
            ):
                assert request.post_data_json == {"action": "stop"}
                paper["state"] = "stopped"
                await route.fulfill(json=dict(paper_automation=paper))
            elif url.path == "/api/admin/database/catalog":
                await route.fulfill(
                    json=dict(
                        database="Disposable fixture",
                        schemas=["public"],
                        relations=[
                            dict(
                                schema="public",
                                name="mens_d1_job",
                                kind="r",
                                readable=True,
                                partition=False,
                            )
                        ],
                    )
                )
            elif url.path == "/api/admin/database/record":
                import json

                key = dict(
                    source="college_basketball_data",
                    game_date="2026-12-19",
                    purpose="results",
                )
                assert query == dict(
                    schema=["public"],
                    name=["mens_d1_job"],
                    key=[json.dumps(key, separators=(",", ":"))],
                )
                await route.fulfill(
                    json=dict(
                        columns=[
                            "source",
                            "game_date",
                            "purpose",
                            "state",
                            "last_reason",
                        ],
                        primary_key=["source", "game_date", "purpose"],
                        record_key=key,
                        rows=[
                            [
                                dict(text=value, more=False)
                                for value in (
                                    "college_basketball_data",
                                    "2026-12-19",
                                    "results",
                                    "failed",
                                    "provider_result_unavailable",
                                )
                            ]
                        ],
                        offset=0,
                        next_offset=None,
                        previous_offset=None,
                    )
                )
            elif url.path == "/api/admin/storage":
                await route.fulfill(json=dict(odds_archive={}, market_evidence={}))
            elif url.path == "/api/workspace/collection":
                await route.fulfill(json={})
            else:
                await route.fulfill(status=404)

        async with async_playwright() as runtime:
            browser = await runtime.chromium.launch()
            page = await browser.new_page(
                viewport=dict(width=width, height=900),
                is_mobile=width == 390,
                has_touch=width == 390,
            )
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.route("**/*", serve)
            await page.goto("https://predict.fixture/admin")
            await expect(
                page.get_by_role("heading", name="Admin", exact=True)
            ).to_be_visible()
            for group in (
                "Operations",
                "Sources and storage",
                "Trace and mapping",
                "Database",
            ):
                await expect(
                    page.get_by_role("heading", name=group, exact=True)
                ).to_be_visible()
            await page.get_by_role(
                "link", name="Runtime health and collection controls"
            ).click()
            await expect(
                page.get_by_role("button", name="Stop collection", exact=True)
            ).to_be_enabled()
            await expect(
                page.get_by_role("button", name="Stop Paper orders", exact=True)
            ).to_be_enabled()
            await expect(page.locator("#paper-state")).to_contain_text(
                "Retained finals awaiting grading"
            )
            await expect(page.locator("#failure-list")).to_contain_text(
                "A source publication failed."
            )
            await expect(page.locator("#failure-list")).to_contain_text(
                "A runtime-only failure without a request receipt."
            )
            await expect(
                page.get_by_role("link", name="Trace request evidence")
            ).to_have_attribute(
                "href", "/admin?section=data-flow&identity=fixture-attempt"
            )
            assert await page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            if artifact := os.environ.get("PREDICT_CI_REPORT_ROOT"):
                await page.screenshot(
                    path=Path(artifact) / f"admin-operations-{width}.png",
                    full_page=True,
                )
            # The current mapping reason stays visible without conflating it with parser rejection.
            await page.goto("https://predict.fixture/admin?section=operations#mapping")
            await expect(page.locator("#mapping-exclusions")).to_contain_text(
                "participant roles unverified"
            )
            await expect(
                page.get_by_role("link", name="Trace source event")
            ).to_have_attribute("href", "/admin?section=data-flow&game=fixture-event")
            await page.goto(
                "https://predict.fixture/admin?section=operations#mens-d1-jobs"
            )
            await expect(page.locator("#mens-d1-job-rows")).to_contain_text("failed")
            await expect(page.locator("#mens-d1-job-rows")).to_contain_text(
                "provider result unavailable"
            )
            await page.get_by_role("link", name="Open job record").click()
            await expect(page.locator("#db-object-title")).to_have_text(
                "public.mens_d1_job"
            )
            await expect(page.locator("#db-content")).to_contain_text(
                "provider_result_unavailable"
            )
            await expect(page.locator("#db-read-status")).to_contain_text(
                "Exact primary key"
            )
            await expect(
                page.get_by_role("button", name="Browse all rows")
            ).to_be_visible()
            await expect(page.locator("#db-catalog-summary")).to_contain_text(
                "Read only"
            )
            if artifact:
                await page.screenshot(
                    path=Path(artifact) / f"admin-exact-job-{width}.png"
                )
            assert await page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            await page.goto("https://predict.fixture/admin?section=preferences")
            await expect(page.get_by_label("Appearance")).to_be_visible()
            await page.get_by_label("Appearance").select_option("dark")
            assert (
                await page.evaluate("localStorage.getItem('predict-desk-theme')")
                == "dark"
            )
            await page.goto("https://predict.fixture/admin?section=calculations")
            await expect(
                page.get_by_role("checkbox", name="Include fees")
            ).to_be_checked()
            assert await page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            assert not writes

            await page.goto(
                "https://predict.fixture/admin?section=operations#collection"
            )
            await page.get_by_role(
                "button", name="Stop Paper orders", exact=True
            ).click()
            await expect(page.locator("#paper-recheck-status")).to_have_text(
                "New Paper orders are stopped."
            )
            await page.get_by_role("button", name="Stop collection", exact=True).click()
            await expect(page.locator("#control-result")).to_contain_text(
                "Collection stopped"
            )
            await page.get_by_role(
                "button", name="Resume collection", exact=True
            ).click()
            await expect(page.locator("#collection-state")).to_have_text("Running")
            await expect(page.locator("#paper-automation")).to_contain_text("Stopped")
            assert writes == [
                ("/api/research/workspace/execution/paper/control", {"action": "stop"}),
                ("/api/admin/current", {"action": "stop"}),
                (
                    "/api/admin/current",
                    dict(
                        action="recover",
                        runtime_id="fixture-runtime",
                        candidate_digest="fixture-digest",
                    ),
                ),
            ]
            assert not errors
            await browser.close()

    asyncio.run(journey())
