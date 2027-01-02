"""Admin groups preserve independent controls and connect issues to retained evidence."""

import asyncio
from datetime import datetime, timedelta, timezone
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
        unavailable = set()
        reads = []
        now = datetime.now(timezone.utc)
        recent = (now - timedelta(hours=1)).isoformat()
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
                    last_at=recent,
                ),
                dict(
                    provider="sportsgameodds",
                    code="source_commit_failed",
                    impact="An earlier publication failure.",
                    attempt_id="fixture-earlier-attempt",
                    last_at=(now - timedelta(hours=2)).isoformat(),
                ),
                dict(
                    provider="service",
                    code="database_unavailable",
                    impact="A runtime-only failure without a request receipt.",
                    runtime_id="fixture-runtime",
                    attempt_id="fixture-runtime",
                    last_at=recent,
                ),
                dict(
                    provider="the_odds_api",
                    code="aggregate_authentication",
                    impact="Retired provider record",
                    last_at=recent,
                ),
                dict(
                    provider="service",
                    code="dashboard_worker_retrying",
                    impact="Older retry record",
                    last_at=(now - timedelta(days=2)).isoformat(),
                ),
            ],
            background_work=dict(
                storage_maintenance=dict(reason="vacuum_requires_migration_role")
            ),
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
            elif url.path.startswith("/api/"):
                reads.append(url.path)
            if url.path in unavailable:
                await route.fulfill(status=503, json={"error": "Fixture unavailable"})
                return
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
            elif url.path == "/api/paper-trading/state":
                await route.fulfill(
                    json=dict(
                        enabled=True,
                        can_proceed=True,
                        worker="fresh",
                        blockers=[],
                        schedules=[],
                    )
                )
            elif url.path == "/api/admin/status":
                await route.fulfill(json=status)
            elif url.path == "/api/admin/sgo-refresh":
                await route.fulfill(json={"enabled": True, "refresh": None})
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
                        live_configurations=[
                            dict(
                                campaign_name="Old week",
                                campaign_id="a" * 64,
                                version=1,
                                archived=True,
                            ),
                            dict(
                                campaign_name="Current study",
                                campaign_id="b" * 64,
                                version=2,
                            ),
                        ],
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
            browser = await runtime.chromium.launch(
                executable_path=os.getenv("PREDICT_CI_CHROMIUM")
            )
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
                "Collection",
                "Paper Trading",
                "Novig Paper",
                "Recent issues",
            ):
                await expect(
                    page.get_by_role("heading", name=group, exact=True)
                ).to_be_visible()
            await expect(page.locator("#admin-collection-state")).to_have_text(
                "Running"
            )
            await expect(page.locator("#admin-paper-state")).to_have_text("Active")
            await expect(page.locator("#admin-trading-note")).to_contain_text(
                "New checks · Ready"
            )
            await expect(
                page.get_by_role("link", name="Paper Trading controls")
            ).to_have_attribute("href", "/admin?section=preferences#paper-control")
            await expect(page.locator("#admin-issues li")).to_have_count(3)
            await expect(page.locator("#admin-issues")).to_contain_text(
                "Database maintenance needed"
            )
            await expect(page.locator("#admin-issues")).to_contain_text(
                "A source publication failed."
            )
            for collapsed in (
                "An earlier publication failure.",
                "Retired provider record",
                "Older retry record",
            ):
                await expect(page.get_by_text(collapsed, exact=True)).to_have_count(0)
            for name in ("Quote trace", "Database", "Collection diagnostics"):
                await expect(page.get_by_role("link", name=name)).to_have_count(0)
            assert set(reads) == {
                "/api/admin/status",
                "/api/paper-trading/state",
                "/api/research/workspace/execution",
            }
            assert await page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            artifact = os.environ.get("PREDICT_CI_REPORT_ROOT")
            if artifact:
                await page.screenshot(
                    path=Path(artifact) / f"admin-overview-{width}.png"
                )
            tools = page.get_by_text("Investigation tools", exact=True)
            await tools.focus()
            await tools.press("Enter")
            for name in ("Quote trace", "Database", "Collection diagnostics"):
                await expect(page.get_by_role("link", name=name)).to_be_visible()

            refresh = page.get_by_role("button", name="Refresh status", exact=True)
            unavailable.add("/api/admin/status")
            await refresh.click()
            await expect(page.locator("#admin-collection-state")).to_have_text(
                "Unavailable"
            )
            await expect(page.locator("#admin-paper-state")).to_have_text("Active")
            unavailable.clear()
            unavailable.add("/api/paper-trading/state")
            paper["state"] = "expired"
            await refresh.click()
            await expect(page.locator("#admin-trading-state")).to_have_text(
                "Unavailable"
            )
            await expect(page.locator("#novig-status")).to_be_hidden()
            await expect(
                page.get_by_role("link", name="Novig connection")
            ).to_be_visible()
            paper["state"] = "active"
            unavailable.clear()
            unavailable.add("/api/research/workspace/execution")
            existing_issues = status.pop("issues")
            maintenance = status.pop("background_work")
            status["issues"] = []
            await refresh.click()
            await expect(page.locator("#admin-collection-state")).to_have_text(
                "Running"
            )
            await expect(page.locator("#admin-paper-state")).to_have_text("Unavailable")
            await expect(page.locator("#admin-issues")).to_contain_text(
                "No issues recorded in the past 24 hours."
            )
            unavailable.clear()
            status["issues"] = existing_issues
            status["background_work"] = maintenance

            await page.get_by_role(
                "link", name="Collection controls", exact=True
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
            await page.get_by_text("Request evidence (2)", exact=True).click()
            await expect(
                page.get_by_role("link", name="Trace request 1", exact=True)
            ).to_have_attribute(
                "href", "/admin?section=data-flow&identity=fixture-attempt"
            )
            await expect(
                page.get_by_role("link", name="Trace request 2", exact=True)
            ).to_have_attribute(
                "href", "/admin?section=data-flow&identity=fixture-earlier-attempt"
            )
            recent_trace = page.get_by_role("link", name="Trace request 1", exact=True)
            await recent_trace.focus()
            status["issues"][0]["occurrences"] = 3
            await page.locator("#settings-refresh").evaluate("button => button.click()")
            await expect(page.locator("#failure-list")).to_contain_text("4 occurrences")
            await expect(recent_trace).to_be_focused()
            assert await page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            await expect(page.locator("#diagnostics")).to_have_js_property(
                "open", False
            )
            await expect(page.locator("#source-rows")).to_be_hidden()
            if artifact:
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
            if width == 390:
                await page.set_viewport_size({"width": 320, "height": 760})
                assert await page.evaluate(
                    "document.documentElement.scrollWidth <= innerWidth"
                )
                await page.set_viewport_size({"width": width, "height": 900})
            # A temporarily missing relation must never change the exact job bookmark.
            bookmark = page.url
            await page.route(
                "**/api/admin/database/catalog",
                lambda route: route.fulfill(
                    json=dict(
                        database="Disposable fixture", schemas=["public"], relations=[]
                    )
                ),
                times=1,
            )
            await page.reload()
            await expect(page.locator("#db-status")).to_contain_text(
                "exact job table is unavailable"
            )
            assert page.url == bookmark
            await page.locator("#db-refresh").click()
            await expect(page.locator("#db-read-status")).to_contain_text(
                "Exact primary key"
            )
            await page.route(
                "**/api/admin/database/catalog",
                lambda route: route.fulfill(status=403, body="not authorized"),
                times=1,
            )
            await page.locator("#db-refresh").click()
            await expect(page.locator("#db-status")).to_contain_text("Access denied")
            await expect(page.locator("#db-content")).to_be_empty()
            assert page.url == bookmark

            await page.goto("https://predict.fixture/admin")
            await page.get_by_role("link", name="Preferences", exact=True).click()
            await expect(page.get_by_label("Appearance")).to_be_visible()
            await expect(page.locator("#preferences > summary")).to_be_hidden()
            await expect(page.locator("#settings-operations")).to_be_hidden()
            await page.get_by_label("Appearance").select_option("dark")
            assert (
                await page.evaluate("localStorage.getItem('predict-desk-theme')")
                == "dark"
            )
            await page.goto("https://predict.fixture/admin")
            await expect(page.locator("html")).to_have_attribute("data-theme", "dark")
            await expect(page.locator("#admin-collection-state")).to_have_text(
                "Running"
            )
            if artifact:
                await page.screenshot(
                    path=Path(artifact) / f"admin-overview-dark-{width}.png"
                )
            await page.goto("https://predict.fixture/admin?section=calculations")
            await expect(
                page.get_by_role("checkbox", name="Include fees")
            ).to_be_checked()
            assert await page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            assert not writes
            # A lost response leaves the last confirmed value visible but not editable.
            await page.route(
                "**/api/workspace/fees",
                lambda route: route.fulfill(
                    status=403, json={"error": "Owner access required."}
                ),
                times=1,
            )
            fees = page.locator("#include-fees")
            await fees.uncheck()
            await expect(page.locator("#fee-mode-status")).to_contain_text(
                "Owner access required."
            )
            await expect(fees).to_be_checked()
            await expect(fees).to_be_disabled()
            await page.locator("#settings-refresh").click()
            await expect(fees).to_be_enabled()
            await expect(fees).to_be_checked()

            await page.goto(
                "https://predict.fixture/admin?section=operations#collection"
            )
            settings = page.locator("#execution-state")
            await expect(settings).to_contain_text("Disarmed")
            await expect(settings).not_to_contain_text("Old week")
            await expect(settings).not_to_contain_text("Current study")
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
            await expect(page.locator("#paper-automation")).to_be_empty()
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


@pytest.mark.parametrize("width", [390, 1360])
def test_operations_refreshes_sportsbook_and_keeps_stop_available(width):
    async def journey():
        endpoint = "/api/admin/sgo-refresh"
        at = datetime.now(timezone.utc).isoformat()
        enabled = True
        fail_read = False
        latest = None
        posts = []
        polls = 0
        errors = []

        def admin_status():
            return dict(
                dispatch_enabled=enabled,
                runtime_id="fixture-runtime",
                config=dict(aggregate_provider="sportsgameodds"),
                data_runtime=dict(healthy=True, paused_sources=[]),
            )

        def receipt(number, first, count):
            events = [f"event-{index}" for index in range(first, first + count)]
            return dict(
                requested_event_ids=events,
                returned_event_ids=events,
                pull_id=f"fixture-pull-{number}",
                attempt_id=f"fixture-attempt-{number}",
                receipt_sha256=str(number) * 64,
                received_at=at,
                sql_committed_at=at,
            )

        async def serve(route):
            nonlocal enabled, latest, fail_read, polls
            request = route.request
            url = urlsplit(request.url)
            if url.path == "/admin":
                await route.fulfill(path=ASSETS / "settings.html")
            elif url.path.startswith("/view/current/"):
                await route.fulfill(path=ASSETS / Path(url.path).name)
            elif url.path == "/api/admin/status":
                await route.fulfill(json=admin_status())
            elif url.path == "/api/workspace/status":
                await route.fulfill(json={})
            elif url.path == "/api/research/workspace/execution":
                await route.fulfill(json={})
            elif url.path == endpoint and request.method == "GET":
                polls += 1
                if fail_read:
                    fail_read = False
                    await route.fulfill(
                        status=503, json={"error": "Fixture status unavailable"}
                    )
                else:
                    await route.fulfill(
                        json=dict(
                            enabled=enabled,
                            runtime_id="fixture-runtime",
                            refresh=latest,
                        )
                    )
            elif url.path == endpoint and request.method == "POST":
                assert request.headers["origin"] == "https://predict.fixture"
                posts.append(request.post_data_json)
                latest = dict(
                    id=str(len(posts)), state="queued", requested_at=at, **posts[-1]
                )
                await route.fulfill(
                    status=202, json=dict(runtime_id="fixture-runtime", refresh=latest)
                )
            elif url.path == "/api/admin/current" and request.method == "POST":
                assert request.post_data_json == {"action": "stop"}
                enabled = False
                latest = None
                await route.fulfill(json=admin_status())
            else:
                await route.fulfill(status=404, json={})

        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                executable_path=os.getenv("PREDICT_CI_CHROMIUM")
            )
            page = await browser.new_page(viewport={"width": width, "height": 844})
            await page.clock.install()
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.route("https://predict.fixture/**", serve)
            await page.goto(
                "https://predict.fixture/admin?section=operations#collection"
            )
            submit = page.get_by_role(
                "button", name="Refresh full SportsGameOdds slate"
            )
            stop = page.get_by_role("button", name="Stop collection", exact=True)
            feedback = page.locator("#sgo-refresh-status")
            details = page.locator("#sgo-refresh-details")

            await expect(submit).to_be_enabled()
            await expect(page.get_by_label("Event ID", exact=False)).to_have_count(0)
            await submit.click()
            await expect(feedback).to_have_text("Refresh queued. Awaiting collection.")
            await expect(details).to_contain_text("Active pregame slate")
            await expect(submit).to_be_disabled()
            await expect(stop).to_be_enabled()
            assert posts == [{}]

            queued = latest
            latest = None
            async with page.expect_response(
                lambda response: response.url.endswith(endpoint)
            ):
                await page.clock.run_for(1000)
            await expect(feedback).to_have_text("Refresh queued. Awaiting collection.")
            latest = queued
            fail_read = True
            await expect(feedback).to_contain_text(
                "Showing the last response.", timeout=3000
            )
            await expect(details).to_contain_text("Active pregame slate")
            latest = dict(
                latest,
                state="running",
                started_at=at,
                planned_events=63,
                requested_events=25,
                returned_events=25,
                committed_events=25,
                unrequested_events=38,
                pages=[receipt(1, 0, 25)],
            )
            await expect(feedback).to_have_text(
                "Refreshing SportsGameOdds…", timeout=3000
            )
            await expect(details).to_contain_text("Eligible games63")
            await expect(details).to_contain_text("Games not requested38")
            latest = dict(
                latest,
                state="complete",
                received_at=at,
                sql_committed_at=at,
                completed_at=at,
                requested_events=63,
                returned_events=63,
                committed_events=63,
                unrequested_events=0,
                missing_events=0,
                pages=[receipt(1, 0, 25), receipt(2, 25, 25), receipt(3, 50, 13)],
            )
            await expect(feedback).to_have_text("Refresh completed.", timeout=3000)
            await expect(details).to_contain_text(
                "Games with committed reference inputs63"
            )
            await expect(
                page.get_by_role("link", name="Trace latest refresh receipt")
            ).to_have_attribute(
                "href", "/admin?section=data-flow&identity=fixture-attempt-3"
            )
            pages = page.locator("#sgo-refresh-pages")
            await pages.get_by_text("Refresh pages (3)").click()
            await expect(
                pages.get_by_role("link", name="Trace page 1 receipt")
            ).to_have_attribute(
                "href", "/admin?section=data-flow&identity=fixture-attempt-1"
            )
            await expect(pages.get_by_role("link")).to_have_count(3)
            if artifact := os.environ.get("PREDICT_CI_REPORT_ROOT"):
                await page.locator("#collection").screenshot(
                    path=Path(artifact) / f"admin-sgo-refresh-{width}.png"
                )
            fast_polls = polls
            await page.clock.run_for(1100)
            assert polls == fast_polls
            await page.reload()
            await expect(feedback).to_have_text("Refresh completed.")

            await expect(submit).to_be_enabled()
            await submit.click()
            await expect(feedback).to_contain_text("Refresh queued")
            assert posts[-1] == {}
            await expect(details).to_contain_text("Active pregame slate")
            latest = dict(
                latest,
                state="partial",
                planned_events=63,
                requested_events=25,
                returned_events=22,
                unrequested_events=38,
                missing_events=3,
                reason="sgo_exact_event_retrieval_incomplete",
            )
            await expect(feedback).to_contain_text(
                "Refresh partially completed.", timeout=3000
            )
            await expect(details).to_contain_text("Games returned22")
            await expect(details).to_contain_text("Games missing from responses3")
            await expect(details).not_to_contain_text(
                "Games with committed reference inputs"
            )

            await submit.click()
            await expect(feedback).to_contain_text("Refresh queued")
            await stop.click()
            await expect(feedback).to_contain_text(
                "Refresh outcome unconfirmed.", timeout=3000
            )
            await expect(submit).to_be_disabled()
            assert await page.evaluate(
                "document.documentElement.scrollWidth <= innerWidth"
            )
            assert not errors
            await browser.close()

    asyncio.run(journey())
