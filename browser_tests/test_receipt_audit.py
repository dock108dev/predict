"""Owner workspace reads, receipt drilldown, and fixed-scope exact exports."""

import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
from threading import Event
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect
from psycopg.errors import QueryCanceled

from app.dashboard.workspace_app import create_app
from tests.current_fixture import InjectedTestProvider
from tests.latest_board_fixture import LatestBoardFixture, SOCKET
from tests.test_current_state import owner


MIXED = "novig:fixture-mixed"
EMPTY = "sgo:fixture-empty"
REJECTED = "sgo:fixture-rejected"
OLDER = "novig:fixture-older"
REFERENCE = "sgo:fixture-reference"
REVISION = "a" * 64
CLOCK = datetime(2026, 12, 10, 18, 23, 0, tzinfo=timezone.utc)
END = CLOCK + timedelta(minutes=1)
START = CLOCK - timedelta(minutes=15)
API = "/api/admin/data-flow"
PAGE = "/admin?section=data-flow"


def section(rows, *, next_page=None, reason=None):
    return dict(
        rows=rows,
        state="partial" if reason else "observed" if rows else "empty",
        next_page=next_page,
        reason=reason,
    )


def row(receipt_id, parse, count, **extra):
    provider = receipt_id.split(":", 1)[0]
    return dict(
        receipt_id=receipt_id,
        parse_disposition=parse,
        item_count=count,
        accounted_count=count,
        unaccounted_count=0 if count is not None else None,
        scope=dict(league="NBA"),
        source="sportsgameodds" if provider == "sgo" else provider,
        lane="monitor" if provider == "sgo" else "http_book",
        received_at=CLOCK,
        transport_disposition="received",
        http_status=200,
        **extra,
    )


def packet(scope):
    if scope.receipt:
        rows = {
            MIXED: row(MIXED, "mixed", 3),
            REJECTED: row(
                REJECTED,
                "rejected",
                None,
                parse_reason="json",
                last_stage="parse",
                retention=dict(state="refused"),
                accounting=dict(status="interrupted"),
            ),
            EMPTY: row(EMPTY, "empty", 0),
        }
        items = (
            [
                dict(
                    locator="contract-home",
                    disposition="admitted",
                    last_stage="publication",
                    destinations=[dict(kind="offer", revision=REVISION)],
                ),
                dict(
                    locator="contract-away",
                    disposition="unchanged",
                    last_stage="admission",
                ),
                dict(
                    locator="item-2",
                    disposition="rejected",
                    reason="invalid_price",
                    last_stage="validation",
                ),
            ]
            if scope.receipt == MIXED
            else []
        )
        sections = dict(receipt=section([rows[scope.receipt]]), items=section(items))
    elif scope.revision:
        sections = dict(
            reverse=section(
                [
                    dict(
                        kind="venue",
                        source="novig",
                        receipt_id=OLDER,
                        received_at=CLOCK - timedelta(seconds=32),
                        input_id="book-record",
                    ),
                    dict(
                        kind="reference",
                        source="sportsgameodds",
                        receipt_id=REFERENCE,
                        received_at=CLOCK,
                        input_id="reference-record",
                    ),
                ]
            ),
            paper=section([]),
        )
    else:
        entries = [
            row(MIXED, "mixed", 3),
            row(REJECTED, "rejected", None, parse_reason="json"),
        ]
        if scope.source == "kalshi":
            entries = []
        if scope.source == "novig":
            entries = entries[:1]
        if scope.source == "sportsgameodds":
            entries = entries[1:]
        if scope.page == 2:
            entries = [row(EMPTY, "empty", 0)]
        next_page = 2 if scope.page == 1 and scope.source is None else None
        sections = dict(
            incoming=section(
                entries, next_page=next_page, reason="row_limit" if next_page else None
            )
        )
    return dict(
        contract="predict-receipt-audit-1",
        generated_at=CLOCK,
        scope=asdict(scope),
        sections=sections,
        evidence_gaps=["browser_consumption_gap"],
        coverage=[
            dict(source="kalshi", lane="http_book_batch", first_retained_at=CLOCK)
        ],
        book_evidence_minutes={"kalshi.http_book_batch": 20},
        provider_requests=0,
        scheduled_calculations=0,
    )


def href(**filters):
    return (
        PAGE
        + "&"
        + urlencode(dict(start=START.isoformat(), end=END.isoformat(), **filters))
    )


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class ReceiptAuditBrowser(LatestBoardFixture):
    def protected_data(self):
        with self.connect() as db:
            runtime = db.execute("""
                SELECT global_stopped,paused_sources,dispatch FROM data_runtime WHERE singleton
            """).fetchone()
            counts = db.execute("""
                SELECT (SELECT count(*) FROM data_runtime_command) AS commands,
                       (SELECT count(*) FROM paper_first_decision) AS frozen,
                       (SELECT count(*) FROM market_pull) AS pulls
            """).fetchone()
        return runtime, counts

    async def test_receipt_journeys_show_exact_links_and_export_at_phone_and_desktop_widths(
        self,
    ):
        before = self.protected_data()
        provider = InjectedTestProvider()
        provider.status = lambda: {}
        http = self.enterContext(
            patch(
                "aiohttp.ClientSession._request",
                side_effect=AssertionError("Provider request"),
            )
        )
        calculation = self.enterContext(
            patch(
                "app.storage.native_trading.publish",
                side_effect=AssertionError("Scheduled calculation"),
            )
        )
        self.enterContext(
            patch("app.dashboard.receipt_audit.report", side_effect=packet)
        )
        app = create_app(provider, owner())
        async with TestServer(app) as server, async_playwright() as playwright:
            base = str(server.make_url("/")).rstrip("/")
            browser = await playwright.chromium.launch()
            for width, mobile in ((390, True), (1360, False)):
                with self.subTest(width=width):
                    context = await browser.new_context(
                        viewport=dict(width=width, height=844),
                        is_mobile=mobile,
                        has_touch=mobile,
                        accept_downloads=True,
                        timezone_id="UTC",
                    )
                    tab = await context.new_page()
                    requests = []
                    errors = []
                    tab.on(
                        "request",
                        lambda request: requests.append((request.method, request.url)),
                    )
                    tab.on("pageerror", lambda error: errors.append(str(error)))
                    await tab.goto(base + "/")
                    main_nav = tab.get_by_role("navigation", name="Main")
                    await main_nav.get_by_role("link", name="Admin", exact=True).click()
                    await tab.get_by_text("Investigation tools", exact=True).click()
                    await tab.get_by_role(
                        "link",
                        name="Quote trace",
                    ).click()
                    await expect(
                        tab.get_by_role("heading", name="Incoming data")
                    ).to_be_visible()
                    await expect(
                        main_nav.get_by_role("link", name="Admin", exact=True)
                    ).to_have_attribute("aria-current", "page")
                    await expect(
                        tab.get_by_text("Receipts on this page")
                    ).to_be_visible()
                    await tab.get_by_text("Evidence gaps", exact=True).click()
                    await expect(
                        tab.get_by_text("Up to 20 minutes", exact=True)
                    ).to_be_visible()
                    self.assertEqual(
                        await tab.evaluate("document.documentElement.scrollWidth"),
                        width,
                    )
                    await tab.get_by_role(
                        "link", name=f"Open receipt {REJECTED}"
                    ).click()
                    detail = tab.locator("#audit-results")
                    await expect(
                        detail.get_by_role("heading", name="Receipt detail")
                    ).to_be_visible()
                    await expect(
                        detail.locator(".audit-metrics > div > dt + dd")
                    ).to_have_count(3)
                    await expect(
                        tab.get_by_role("list", name="Receipt stages")
                    ).to_be_visible()
                    await expect(detail).to_contain_text("Invalid JSON")
                    await expect(detail).to_contain_text("Accounting")
                    await expect(detail).to_contain_text("Original retention")
                    await tab.get_by_role("link", name="Back to incoming data").click()
                    await tab.get_by_role("link", name=f"Open receipt {MIXED}").click()
                    await detail.get_by_text(
                        re.compile(r"^contract-home · admitted$", re.I)
                    ).click()
                    await expect(detail).to_contain_text("Unchanged confirmation")
                    await detail.get_by_text("item-2 · Rejected", exact=True).click()
                    await expect(detail).to_contain_text(
                        re.compile(r"invalid price", re.I)
                    )
                    await detail.get_by_role(
                        "link", name="Trace offer revision"
                    ).click()
                    await expect(
                        detail.get_by_role("heading", name="Offer revision")
                    ).to_be_visible()
                    await expect(
                        detail.get_by_text("Original receipt time")
                    ).to_have_count(2)
                    await expect(
                        detail.get_by_role("link", name=f"Open receipt {OLDER}")
                    ).to_be_visible()
                    await expect(
                        detail.get_by_role("link", name=f"Open receipt {REFERENCE}")
                    ).to_be_visible()
                    await tab.goto(base + href())
                    page_link = tab.get_by_role("link", name="Next page")
                    async with tab.expect_response(
                        lambda response: (
                            API in response.url and "page=2" in response.url
                        )
                    ) as paged:
                        await page_link.click()
                    page_response = await paged.value
                    displayed = await page_response.body()
                    query = parse_qs(urlsplit(page_response.url).query)
                    self.assertEqual(
                        (query["start"], query["end"]),
                        ([START.isoformat()], [END.isoformat()]),
                    )
                    await expect(tab.locator("#audit-scope")).to_contain_text("Page 2")
                    await expect(tab.locator("#audit-results")).to_contain_text(
                        "0 items"
                    )
                    async with tab.expect_download() as output:
                        await tab.get_by_role("button", name="Export report").click()
                    downloaded = await output.value
                    self.assertEqual(
                        Path(await downloaded.path()).read_bytes(), displayed
                    )
                    self.assertEqual(
                        json.loads(displayed)["evidence_gaps"],
                        ["browser_consumption_gap"],
                    )
                    await tab.get_by_role("link", name=f"Open receipt {EMPTY}").click()
                    await expect(detail).to_contain_text(
                        "This receipt returned zero items."
                    )
                    self.assertEqual(errors, [])
                    self.assertTrue(
                        all(
                            method == "GET" and request.startswith(base + "/")
                            for method, request in requests
                        ),
                        requests,
                    )
                    await context.close()
            await browser.close()
        self.assertEqual(self.protected_data(), before)
        http.assert_not_called()
        calculation.assert_not_called()

    async def test_older_filter_response_and_failed_refresh_preserve_latest_display_and_export(
        self,
    ):
        entered_old_filter, finish_old_filter = Event(), Event()
        reject_refresh = Event()

        def fixture(scope):
            if scope.source == "sportsgameodds":
                entered_old_filter.set()
                if not finish_old_filter.wait(5):
                    raise TimeoutError("Fixture response was not released")
            if reject_refresh.is_set():
                raise QueryCanceled("Fixture query time bound")
            return packet(scope)

        self.enterContext(
            patch("app.dashboard.receipt_audit.report", side_effect=fixture)
        )
        app = create_app(InjectedTestProvider(), owner())
        async with TestServer(app) as server, async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            tab = await browser.new_page(accept_downloads=True, timezone_id="UTC")
            base = str(server.make_url("/")).rstrip("/")
            await tab.goto(base + href())
            options = tab.locator('select[name="source"]')
            submit = tab.get_by_role("button", name="Apply filters")
            await expect(
                tab.get_by_role("link", name=f"Open receipt {MIXED}")
            ).to_be_visible()
            await options.select_option("sportsgameodds")
            await submit.click()
            try:
                self.assertTrue(await asyncio.to_thread(entered_old_filter.wait, 4))
                await options.select_option("novig")
                async with tab.expect_response(
                    lambda r: API in r.url and "source=novig" in r.url
                ) as resp:
                    await submit.click()
                newer = await (await resp.value).body()
                await expect(tab.locator("#audit-scope")).to_contain_text("Novig")
                await expect(
                    tab.get_by_role("link", name=f"Open receipt {REJECTED}")
                ).to_have_count(0)
            finally:
                finish_old_filter.set()
            reject_refresh.set()
            await tab.get_by_role("button", name="Refresh report").click()
            await expect(tab.locator("#audit-status")).to_contain_text(
                "Showing the last successful report"
            )
            await expect(tab.locator("#audit-scope")).to_contain_text("Novig")
            await expect(
                tab.get_by_role("link", name=f"Open receipt {MIXED}")
            ).to_be_visible()
            async with tab.expect_download() as saved:
                await tab.get_by_role("button", name="Export report").click()
            self.assertEqual(Path(await (await saved.value).path()).read_bytes(), newer)
            reject_refresh.clear()
            await options.select_option("kalshi")
            await submit.click()
            await expect(tab.locator("#audit-results")).to_contain_text(
                "No receipts in this selection."
            )
            await expect(tab.locator("#audit-scope")).to_contain_text("Kalshi")
            await browser.close()


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class ArchiveHealthBrowser(LatestBoardFixture):
    async def test_storage_queue_from_committed_receipt_to_admin_and_back(self):
        import os
        from tempfile import TemporaryDirectory
        from app.storage import odds_archive as archive
        from app.storage import odds_archive_export as export

        tmp_path = Path(self.enterContext(TemporaryDirectory()))
        now = datetime.now(timezone.utc)
        at = (now - timedelta(seconds=950)).isoformat()
        record = archive.observation(
            "kalshi", "top", ["winner"], "fixture", at, at, ["receipt"], ["0.51"]
        )
        marker = "fixture-mount"
        (tmp_path / export.MARKER).write_text(marker)
        destination = export.DirectoryArchive(tmp_path, marker)
        self.enterContext(
            patch("app.dashboard.workspace_collection.connect", self.connect)
        )
        self.enterContext(patch("app.collection.activity_mode.connect", self.connect))
        provider = InjectedTestProvider()
        provider.status = lambda: dict(
            dispatch_enabled=False,
            issues=[],
            config=dict(enabled=True),
            data_runtime=dict(healthy=True, reason_code="data_runtime_not_dispatching"),
        )
        app = create_app(provider, owner())
        errors, writes, pages = [], [], []
        async with TestServer(app) as server, async_playwright() as playwright:
            base = str(server.make_url("/")).rstrip("/")
            browser = await playwright.chromium.launch()
            with self.connect() as db:
                archive.record(db, "kalshi", [record])
                archive.note_gap(db, "kalshi", 1, "archive_staging_limit")
            for width in (390, 1360):
                page = await browser.new_page(
                    viewport=dict(width=width, height=844), timezone_id="UTC"
                )
                pages.append(page)
                page.on("pageerror", lambda error: errors.append(str(error)))

                async def serve(route):
                    request = route.request
                    if request.method != "GET" or not request.url.startswith(
                        base + "/"
                    ):
                        writes.append(request.url)
                        await route.abort()
                    elif urlsplit(request.url).path in (
                        "/api/workspace/status",
                        "/api/research/workspace/execution",
                    ):
                        await route.fulfill(json={})
                    else:
                        await route.continue_()

                await page.route("**/*", serve)
                await page.goto(base + "/admin")
                await expect(page.locator("#admin-collection-state")).to_have_text(
                    "Dispatch blocked"
                )
                async with page.expect_response("**/api/admin/storage") as response:
                    await page.get_by_role(
                        "link", name="Archive queue and gaps"
                    ).click()
                queue = (await (await response.value).json())["odds_archive"]
                assert queue["state"] == "delayed" and not queue["lag_check_failed"]
                assert queue["oldest_id"] == record["id"]
                await expect(page.locator("#collection-state")).to_have_text(
                    "Dispatch blocked"
                )
                await expect(page.locator("#archive-now")).to_have_text("Delayed")
                await expect(page.locator("#archive-history")).to_contain_text(
                    "1 skipped"
                )
                await expect(page.locator("#collection-runway")).to_contain_text(
                    "Logical snapshots"
                )
                await expect(page.locator("#collection-runway")).to_contain_text(
                    "Earliest ordinary cleanup"
                )
                progress = page.locator("#archive-progress")
                await expect(progress).to_contain_text(record["id"][:12])
                await expect(progress).to_contain_text(f"{record['bytes']} bytes")
                await expect(progress).to_contain_text(
                    str(queue["oldest_age_seconds"]) + " s"
                )
                revision = await progress.get_attribute("data-oldest-id")
                with self.connect() as db:
                    body = db.execute(
                        "SELECT body FROM odds_archive_stage WHERE id=%s",
                        (bytes.fromhex(revision),),
                    ).fetchone()["body"]
                    assert archive.digest(body) == queue["oldest_id"]
                await page.locator("#archive-now").scroll_into_view_if_needed()
                await expect(page.locator("#archive-now")).to_be_in_viewport()
                assert await page.evaluate(
                    "document.documentElement.scrollWidth <= window.innerWidth"
                )
                if output := os.getenv("PREDICT_CI_REPORT_ROOT"):
                    await page.locator("#archive-health").screenshot(
                        path=Path(output) / f"archive-{width}.png"
                    )
            with self.connect() as db:
                batch = export.claim(db)
                receipt = destination.write(batch, export.load_batch(db, batch))
                assert export.acknowledge(db, batch, receipt)
            for page in pages:
                await page.reload()
                await expect(page.locator("#archive-now")).to_have_text("Queue empty")
                await expect(page.locator("#archive-history")).to_contain_text(
                    "1 skipped"
                )
                await expect(page.locator("#archive-history")).to_contain_text(
                    "1 of 1 affected feeds"
                )
                assert not await page.locator("#archive-progress").get_attribute(
                    "data-oldest-id"
                )
                await page.route(
                    "**/api/admin/storage",
                    lambda route: route.fulfill(status=503, json={}),
                )
                await page.locator("#settings-refresh").click()
                await expect(page.locator("#archive-now")).to_have_text("Unknown")
                await expect(page.locator("#archive-history")).to_have_text(
                    "Skipped history unknown."
                )
                await page.close()
            assert not errors and not writes, (errors, writes)
            await browser.close()
