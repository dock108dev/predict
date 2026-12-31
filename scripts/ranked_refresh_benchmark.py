"""Opt-in Chromium benchmark using a disposable SQL board, with no external traffic."""

from datetime import datetime, timedelta, timezone
from time import perf_counter
from tempfile import TemporaryDirectory
import asyncio
from unittest.mock import patch
import json
import os

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from app.dashboard import research_api
from app.dashboard.dashboard_updates import DashboardUpdates
from app.dashboard.prepared_views import PreparedViews
from app.dashboard.workspace_app import create_app
from app.storage import native_trading
from app.storage.current_rows import contract_id
from browser_tests import test_dashboard_win_target as targets
from tests.availability_fixture import legacy_control
from tests.current_fixture import InjectedTestProvider
from scripts.dashboard_refresh_benchmark import burst_books, expand_board
from tests.pregame_fixture import PregameFixture
from tests.test_current_state import owner


class RankedRefresh(PregameFixture):
    async def test_visible_revision(self):
        width = int(os.environ.get("RANKED_WIDTH", "1360"))
        paper = os.environ.get("RANKED_PAPER") == "1"
        modeled = int(os.environ.get("RANKED_MODELED", "245"))
        baseline = os.environ.get("RANKED_BASELINE") == "1"
        at = datetime.now(timezone.utc)
        targets.DashboardWinTarget.ingest_current_schedule(self, at)
        with self.connect() as db:
            assert db.info.dbname.startswith("prediction_arb_latest_board_")
            db.execute("TRUNCATE availability_run CASCADE")
            if paper:
                legacy_control(db, "start_paper", None)
            seed = expand_board(db, datetime.now(timezone.utc), modeled=modeled)[
                "kalshi"
            ]
            exact = contract_id(seed["_record"])

        def revision(db):
            return db.execute(
                "SELECT snapshot_id FROM native_trading_offer WHERE id=%s", (exact,)
            ).fetchone()["snapshot_id"]

        packet = research_api._dashboard_packet
        board_reads = []
        publications = []

        class ObservedViews(PreparedViews):
            def publish(self, name, data, **kwargs):
                result = super().publish(name, data, **kwargs)
                if name == "dashboard" and data is not None:
                    publications.append(
                        (perf_counter(), {r["revision"] for r in data["rows"]})
                    )
                return result

        prepared = ObservedViews(self.enterContext(TemporaryDirectory()))

        class CountingCache(dict):
            hits = 0

            def __getitem__(self, revision):
                value = super().__getitem__(revision)
                self.hits += 1
                return value

        cache = CountingCache()

        def read(connector, selection, options, **kwargs):
            before = cache.hits
            if options.get("snapshot_cache") is not None:
                options = dict(options, snapshot_cache=None if baseline else cache)
            result = packet(connector, selection, options, **kwargs)
            if kwargs.get("publication") and not kwargs.get("novig_board"):
                board_reads.append(cache.hits - before)
            return result

        if baseline:
            self.enterContext(
                patch.object(
                    DashboardUpdates,
                    "wide_board_ready",
                    lambda self, snapshot, default: None,
                )
            )
        provider = InjectedTestProvider()
        provider.status = lambda: {}
        with patch.object(research_api, "connect", self.connect):
            app = create_app(provider, owner(), prepared=prepared)
        with patch.object(research_api, "_dashboard_packet", read):
            async with TestServer(app) as server, async_playwright() as runtime:
                browser = await runtime.chromium.launch()
                try:
                    tab = await browser.new_page(viewport=dict(width=width, height=844))
                    await tab.goto(str(server.make_url("/?board_view=ranked")))
                    leader = tab.locator(
                        "#dashboard-rows tr[data-offer-revision]"
                    ).first
                    with self.connect() as db:
                        previous = revision(db)
                    await expect(leader).to_have_attribute(
                        "data-offer-revision", previous, timeout=30000
                    )
                    # Anchor bursts to the first publication, not the last paint.
                    # Otherwise faster notification feeds back into earlier writes.
                    async with asyncio.timeout(30):
                        while not publications:
                            await asyncio.sleep(0.05)
                    for turn, price in enumerate((".26", ".27", ".25"), 1):
                        target = publications[0][0] + 6.5 + (turn - 1) * 11.5
                        await asyncio.sleep(max(0, target - perf_counter()))
                        with self.connect() as db:
                            now = datetime.now(timezone.utc)
                            received = perf_counter()
                            books = burst_books(db, now, turn)
                            books[0] = dict(
                                seed,
                                levels=[dict(price=price, quantity="1000")],
                                sequence=100 + turn,
                                received_at=now.isoformat(),
                                source_at=now.isoformat(),
                                valid_until=(now + timedelta(seconds=20)).isoformat(),
                            )
                            submitted = perf_counter()
                            with db.transaction():
                                assert native_trading.publish(db, books, at=now)[
                                    "published"
                                ] == len(books)
                                current = revision(db)
                                assert current != previous
                            committed = perf_counter()
                        await expect(leader).to_have_attribute(
                            "data-offer-revision", current, timeout=30000
                        )
                        await expect(leader).to_be_in_viewport()
                        await tab.evaluate(
                            "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r())))"
                        )
                        painted = perf_counter()
                        assert (
                            await leader.get_attribute("data-offer-revision") == current
                        )
                        async with asyncio.timeout(30):
                            while not any(current in rows for _, rows in publications):
                                await asyncio.sleep(0.05)
                        published = next(
                            t for t, rows in publications if current in rows
                        )
                        assert board_reads and (baseline or max(board_reads) > 0)
                        print(
                            "RANKED",
                            json.dumps(
                                dict(
                                    width=width,
                                    paper=paper,
                                    modeled=modeled,
                                    baseline=baseline,
                                    revision=current,
                                    arrival_lag=received - target,
                                    head_reused=max(board_reads),
                                    commit_to_published=published - committed,
                                    receipt_to_submit=submitted - received,
                                    submit_to_commit=committed - submitted,
                                    commit_to_visible=painted - committed,
                                    receipt_to_visible=painted - received,
                                )
                            ),
                            flush=True,
                        )
                        previous = current
                finally:
                    await browser.close()
