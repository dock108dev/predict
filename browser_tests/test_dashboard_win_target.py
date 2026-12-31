"""Size to a win target from the first click on the installed Dashboard surface."""

from tests import legacy_campaign_fixture
from datetime import datetime, timedelta, timezone
from fractions import Fraction
import json
import os
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from aiohttp import encode_basic_auth, web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from app.collection.dashboard_kalshi import _fee as kalshi_fee
from app.collection.native_trading_identity import expected
from app.collection.novig_experiment_depth import _fee as novig_fee
from app.comparison import fee_mode
from app.dashboard.workspace_app import create_app
from app.research import experiment, paper_board, paper_campaigns
from app.storage import native_trading
from app.storage.store import stamp
from tests.current_fixture import InjectedTestProvider
from tests.latest_board_fixture import SOCKET
from tests.novig_paper_fixture import production_receipt
from tests.pregame_fixture import PregameFixture, page as sgo_page
from tests.system_replay.fixture import PASSWORD, USERNAME
from tests.test_current_state import owner
from tests.test_native_trading_sql import native_book
from tests.test_paper_first_decision_wave_sql import (
    WaveFixture,
    committed_rows,
    seed_dashboard_wave,
)


@web.middleware
async def require_fixture_owner(request, handler):
    if request.headers.get("Authorization") != encode_basic_auth(USERNAME, PASSWORD):
        raise web.HTTPUnauthorized(
            headers={"WWW-Authenticate": 'Basic realm="Predict fixture"'}
        )
    return await handler(request)


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class DashboardWinTarget(PregameFixture):
    async def test_exact_ask_membership_across_publications_with_and_without_paper(
        self,
    ):
        from os import environ
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from time import monotonic

        from app.dashboard.prepared_views import PreparedViews
        from app.storage.paper_control import command
        from tests.availability_fixture import legacy_control
        from tests.test_native_trading_sql import exchange_book

        self.ingest_current_schedule(datetime.now(timezone.utc))
        with self.connect() as db:
            assert not db.execute("SELECT 1 FROM availability_run").fetchone()

        def publish(quantity, sequence):
            at = datetime.now(timezone.utc)
            with self.connect() as db:
                book = exchange_book(db, at, "kalshi", size=quantity)
                book["sequence"] = sequence
                book["levels"].append(dict(price=".26", quantity="1000"))
                assert (
                    native_trading.publish(db, {"fixture": book}, at=at)["published"]
                    == 1
                )
                return db.execute(
                    "SELECT id,snapshot_id FROM native_trading_offer"
                ).fetchone()

        provider = InjectedTestProvider()
        provider.status = lambda: {}
        first = publish("4", 10)
        report = environ.get("PREDICT_CI_REPORT_ROOT")
        changes = []
        with (
            TemporaryDirectory() as root,
            patch("app.dashboard.research_api.connect", self.connect),
        ):
            app = create_app(provider, owner(), prepared=PreparedViews(root))
            async with TestServer(app) as server, async_playwright() as runtime:
                async with await runtime.chromium.launch(
                    executable_path=os.getenv("PREDICT_CI_CHROMIUM")
                ) as browser:
                    tabs = []
                    for width in (390, 1360):
                        tab = await browser.new_page(
                            viewport={"width": width, "height": 844}
                        )
                        tabs.append(tab)
                        await tab.goto(str(server.make_url("/?board_venue=kalshi")))
                        row = tab.locator("#dashboard-rows tr[data-offer-revision]")
                        await expect(row).to_have_attribute(
                            "data-offer-revision", first["snapshot_id"]
                        )
                        await expect(row).to_contain_text("Thin at ask")
                        await expect(row).to_contain_text("$1.00")
                        await expect(tab.locator("#dashboard-applied")).to_contain_text(
                            "$1 minimum"
                        )
                        await tab.locator(".dashboard-more-filters > summary").click()
                        await expect(tab.locator("#dashboard-min-depth")).to_have_value(
                            "1"
                        )
                        await tab.locator("#dashboard-view").select_option("ranked")
                        await expect(
                            tab.locator("#dashboard-opportunities")
                        ).to_have_text("Ranked EV")
                        await expect(row).to_have_attribute(
                            "data-offer-revision", first["snapshot_id"]
                        )
                        assert await tab.evaluate(
                            "document.documentElement.scrollWidth === innerWidth"
                        )

                    async def inspect(tab, head):
                        row = tab.locator("#dashboard-rows tr[data-offer-revision]")
                        await expect(row).to_have_attribute(
                            "data-offer-revision", head["snapshot_id"]
                        )
                        async with tab.expect_response(
                            "**/api/research/dashboard-liquidity"
                        ) as checked:
                            await row.locator(
                                f'button[data-quote$=":{head["id"]}"]'
                            ).first.click()
                        response = await checked.value
                        packet = await response.json()
                        assert (
                            packet["provider_requests"]
                            == packet["scheduled_calculations"]
                            == 0
                        )
                        assert (
                            packet["result"]["preview_offer"]["revision"]
                            == head["snapshot_id"]
                        )
                        assert not packet["result"]["preview_offer"].get(
                            "eligibility_reason"
                        )
                        model = packet["result"]["liquidity"]
                        assert (
                            model["target_profit_usd"] == "25"
                            and not model["full_size_supported"]
                        )
                        dialog = tab.get_by_role("dialog")
                        await expect(dialog).to_contain_text(
                            "Thin at ask. The modeled size exceeds displayed liquidity."
                        )
                        if report:
                            await tab.screenshot(
                                path=Path(
                                    report,
                                    f"ask-{tab.viewport_size['width']}-{model['best_level_quantity']}.png",
                                )
                            )
                        await tab.keyboard.press("Escape")
                        await expect(dialog).not_to_be_visible()

                    for tab in tabs:
                        await inspect(tab, first)
                    with self.connect() as db:
                        run = legacy_control(db, "start_main", None)["run_id"]
                    for quantity, sequence in (("3.99", 11), ("4.04", 12)):
                        started = monotonic()
                        latest = publish(quantity, sequence)
                        assert latest["id"] == first["id"]
                        for tab in tabs:
                            row = tab.locator("#dashboard-rows tr[data-offer-revision]")
                            # Allow two ordinary five-second updates with no manual refresh.
                            if sequence == 11:
                                await expect(row).to_have_count(0, timeout=12000)
                            else:
                                await expect(row).to_have_attribute(
                                    "data-offer-revision",
                                    latest["snapshot_id"],
                                    timeout=12000,
                                )
                                await expect(row).to_contain_text("$1.01")
                            changes.append(
                                dict(
                                    width=tab.viewport_size["width"],
                                    quantity=quantity,
                                    head=latest,
                                    observed_ms=round((monotonic() - started) * 1000),
                                )
                            )
                    for tab in tabs:
                        await inspect(tab, latest)
                        await tab.close()
                    with self.connect() as db:
                        command(db, "stop", run)
                        assert not db.execute(
                            "SELECT 1 FROM availability_observation"
                        ).fetchone()
                    if report:
                        Path(report, "ask-changes.json").write_text(
                            json.dumps(changes, indent=2)
                        )

    async def test_exchange_revision_after_foreground_and_resume_with_no_study(self):
        """Follow both published heads through a hidden phone and an open desktop."""
        import asyncio
        import os
        from pathlib import Path
        import re
        from tempfile import TemporaryDirectory

        from app.collection.native_trading_pmus_stream import DashboardMarketStream
        from app.dashboard.prepared_views import PreparedViews
        from app.storage.native_trading_dashboard import raw_game_offers
        from tests.test_native_trading_sql import exchange_book

        def now():
            return datetime.now(timezone.utc)

        self.ingest_current_schedule(now())
        venues = ("kalshi", "polymarket_us")

        # Both exchanges have a price here, but the sportsbook fixture
        # supplies no matching line, so there is no EV to trigger a wake.
        def unmatched_line(db, venue, **options):
            book = exchange_book(db, now(), venue, **options)
            record = book["_record"]
            record["selection"]["signed_line"] = "-9/2"
            record["quote"]["source"]["native_line"] = "-9/2"
            book["contract"].update(expected(record))
            return book

        stream = DashboardMarketStream(now=now, allowed=lambda: True)
        with self.connect() as db:
            binding = unmatched_line(db, venues[1])
        binding.update(
            route="line",
            native_side="Long",
            reason=None,
            scheduled_start=binding["_record"]["event"]["scheduled_start"],
            terms_valid_until=(now() + timedelta(minutes=2)).isoformat(),
        )
        binding.pop("sequence")
        identity = tuple(
            binding[k]
            for k in ("event_id", "market_id", "outcome_id", "opposite_outcome_id")
        )
        stream.wanted_markets["line"] = identity
        subscribed = now().isoformat()

        def publish(price, sequence):
            tick = now()
            frame = dict(
                marketSlug="line",
                state="MARKET_STATE_OPEN",
                transactTime=tick.isoformat(),
                bids=[],
                offers=[dict(px=dict(currency="USD", value=price), qty="1000")],
            )
            stream._image(
                frame,
                json.dumps(frame).encode(),
                subscribed,
                subscription_id="fixture",
                market_identity=identity,
            )
            updates = stream.ready({"polymarket_us": binding}, None, new_only=True)
            with self.connect() as db:
                updates["kalshi"] = dict(
                    unmatched_line(db, "kalshi", price=price), sequence=sequence
                )
                assert native_trading.publish(db, updates, at=now())["published"] == 2
                committed = now().isoformat()
            stream.acknowledge(updates)
            with self.connect() as db:
                assert not db.execute("SELECT 1 FROM availability_run").fetchone()
                heads = db.execute("""SELECT id,venue,canonical_game_id AS game,snapshot_id AS revision,
                          book->>'received_at' AS receipt_at FROM native_trading_offer WHERE reference_valid_until IS NULL""").fetchall()
                assert len(heads) == 2 and heads[0]["game"] == heads[1]["game"]
                screen = raw_game_offers(db, heads[0]["game"], venues)
                assert {row["view"]["revision"] for row in screen} == {
                    h["revision"] for h in heads
                }
                return {
                    h["venue"]: dict(
                        h,
                        commit_observed_by=committed,
                        times=next(
                            r["view"]["times"]
                            for r in screen
                            if r["view"]["id"] == h["id"]
                        ),
                    )
                    for h in heads
                }

        provider = InjectedTestProvider()
        provider.database_mode = True
        provider.status = lambda: {}
        first = publish("0.25", 11)
        log = []
        with (
            TemporaryDirectory() as root,
            patch("app.dashboard.research_api.connect", self.connect),
            patch("app.dashboard.workspace_collection.connect", self.connect),
        ):
            prepared = PreparedViews(root)
            app = create_app(provider, owner(), prepared=prepared)
            app.middlewares.insert(0, require_fixture_owner)
            async with TestServer(app) as server, async_playwright() as runtime:
                async with await runtime.chromium.launch(
                    executable_path=os.getenv("PREDICT_CI_CHROMIUM")
                ) as browser:
                    tabs = []
                    for venue in venues:
                        for width in (390, 1360):
                            tab = await browser.new_page(
                                http_credentials={
                                    "username": USERNAME,
                                    "password": PASSWORD,
                                },
                                viewport={"width": width, "height": 844},
                            )
                            await tab.add_init_script("""window.events = [];
                              window.EventSource = class extends EventSource {
                                constructor(...args) {
                                  super(...args);
                                  this.addEventListener('message', event => {
                                    const notice=JSON.parse(event.data);
                                    window.events.push({ready:!!notice.ready,revision:notice.revision,
                                       wide:notice.wide_ready?.default?.version,at:new Date().toISOString()});
                                  });
                                }
                              };
                              window.hideBoard = hidden => {
                                Object.defineProperty(document, 'hidden', {configurable:true,value:hidden});
                                document.dispatchEvent(new Event('visibilitychange'));
                              };""")
                            await tab.goto(
                                str(
                                    server.make_url(
                                        "/?board_venue=" + venue + "&delivery_trace=1"
                                    )
                                )
                            )
                            row = tab.locator("#dashboard-rows tr[data-offer-revision]")
                            await expect(row).to_have_attribute(
                                "data-offer-revision", first[venue]["revision"]
                            )
                            await tab.wait_for_function(
                                "events.some(event=>event.ready)", timeout=5000
                            )
                            await row.scroll_into_view_if_needed()
                            tabs.append((tab, row, venue, width))

                    def revisions(packet):
                        return {
                            quote["id"]: quote["revision"]
                            for row in packet.get("rows", [])
                            for quote in (row, *row.get("other_quotes", []))
                            if quote.get("revision")
                        }

                    async def check(
                        tab, row, venue, width, first, latest, prepared_at, change
                    ):
                        head = latest[venue]
                        assert (
                            head["id"] == first[venue]["id"]
                            and head["revision"] != first[venue]["revision"]
                        )
                        resumed = None
                        if width == 390:
                            await expect(row).to_have_attribute(
                                "data-offer-revision", first[venue]["revision"]
                            )
                            resumed = now().isoformat()
                            await tab.evaluate("hideBoard(false)")
                        await expect(row).to_have_attribute(
                            "data-offer-revision", head["revision"], timeout=12000
                        )
                        await expect(row).to_contain_text("28¢")
                        await expect(row).to_be_in_viewport()

                        async def painted(surface):
                            handle = await tab.wait_for_function(
                                """([surface,revision]) =>
                              performance.getEntriesByName('predict-'+surface+'-visible','mark')
                              .find(entry=>entry.detail.revisions.includes(revision))?.detail""",
                                arg=[surface, head["revision"]],
                                timeout=5000,
                            )
                            detail = await handle.json_value()
                            assert detail["response_at"] and detail["request_at"]
                            return {
                                k: detail.get(k)
                                for k in (
                                    "publication_id",
                                    "snapshot_built_at",
                                    "request_at",
                                    "response_at",
                                    "observed_at",
                                    "operation_id",
                                )
                            }

                        visible = await painted("dashboard")
                        async with tab.expect_response(
                            "**/api/research/dashboard-liquidity"
                        ) as response:
                            await row.locator("[data-exact-quote]").first.click()
                        body = await (await response.value).json()
                        assert (
                            body["result"]["preview_offer"]["revision"]
                            == head["revision"]
                        )
                        await expect(
                            tab.locator("#dashboard-inspector-content")
                        ).to_have_attribute(
                            "data-current-exact", re.compile(head["revision"])
                        )
                        inspector = await painted("inspector")
                        await tab.keyboard.press("Escape")
                        async with tab.expect_response(
                            lambda response: (
                                urlsplit(response.url).path == "/api/research/dashboard"
                                and response.status == 200
                            )
                        ) as manual:
                            await tab.locator("#dashboard-reload").click()
                        refreshed = await (await manual.value).json()
                        assert revisions(refreshed)[head["id"]] == head["revision"]
                        await expect(row).to_have_attribute(
                            "data-offer-revision", head["revision"]
                        )
                        if resumed:
                            await tab.wait_for_function(
                                "events.some(event=>event.ready)",
                                timeout=5000,
                            )
                        events = await tab.evaluate("events")
                        if not resumed:
                            # Scoped changes can coalesce. The ready event
                            # identifies the wide publication both tabs read.
                            assert any(
                                e.get("wide") == visible["publication_id"]
                                for e in events
                            ), events
                        log.append(
                            dict(
                                **head,
                                change=change,
                                width=width,
                                prepared_at=prepared_at,
                                resume_at=resumed,
                                events=events,
                                visible=visible,
                                inspector=inspector,
                            )
                        )

                    for sequence, change in ((12, "reprice"), (13, "reconfirm")):
                        for tab, _, _, width in tabs:
                            await tab.evaluate("window.events=[]")
                            if width == 390:
                                await tab.evaluate("hideBoard(true)")
                        latest = publish("0.28", sequence)
                        if change == "reconfirm":
                            for venue in venues:
                                old = first[venue]["times"]
                                new = latest[venue]["times"]
                                assert old["confirmed_at"] < new["confirmed_at"]
                                assert (
                                    old["state_changed_at"] == new["state_changed_at"]
                                )
                        async with asyncio.timeout(15):
                            while True:
                                packet = prepared.frame("dashboard")
                                if all(
                                    revisions(packet).get(h["id"]) == h["revision"]
                                    for h in latest.values()
                                ):
                                    prepared_at = packet["snapshot_built_at"]
                                    break
                                await asyncio.sleep(0.05)

                        await asyncio.gather(
                            *(
                                check(*args, first, latest, prepared_at, change)
                                for args in tabs
                            )
                        )
                        first = latest

                    # Keep desktop Inspectors open across one more same-price
                    # confirmation. The modal covers the underlying table.
                    inspectors = {}
                    for tab, row, venue, width in tabs:
                        if width == 1360:
                            await row.locator("[data-exact-quote]").first.click()
                            inspectors[venue] = tab.locator(
                                "#dashboard-inspector-content"
                            )
                            await expect(inspectors[venue]).to_have_attribute(
                                "data-current-exact",
                                re.compile(first[venue]["revision"]),
                            )
                    latest = publish("0.28", 14)
                    for venue, detail in inspectors.items():
                        await expect(detail).to_have_attribute(
                            "data-current-exact",
                            re.compile(latest[venue]["revision"]),
                            timeout=12000,
                        )
                    if report := os.getenv("PREDICT_CI_REPORT_ROOT"):
                        Path(report, "exchange-resume.json").write_text(
                            json.dumps(log, indent=2)
                        )

    async def test_kalshi_win_target_includes_direct_entry_fee(self):
        at = datetime.now(timezone.utc)
        self.ingest_current_schedule(at)
        with self.connect() as db:
            _, book = native_book(db, at)
            selection = book["_record"]
            event = "KXNBASPREAD-fixture"
            market = event + "-home"
            selection["event"].update(provider="kalshi", id=event)
            selection["quote"]["venue"] = "kalshi"
            selection["quote"]["source"].update(
                provider="kalshi",
                native_event_id=event,
                native_market_id=market,
                native_outcome_id="yes",
                native_side="yes",
            )
            fee, _ = kalshi_fee(
                {"ticker": "KXNBASPREAD", "fee_type": "quadratic", "fee_multiplier": 2},
                {"series_fee_change_arr": []},
                {
                    "cursor": "",
                    "event_fee_changes": [
                        {
                            "series_ticker": "KXNBASPREAD",
                            "event_ticker": event,
                            "scheduled_ts": (at - timedelta(hours=1)).isoformat(),
                            "fee_type_override": None,
                            "fee_multiplier_override": 1,
                        },
                    ],
                },
                review={
                    "reviewed_at": (at - timedelta(days=1)).isoformat(),
                    "version": "test",
                    "fee_rate": "0.07",
                    "source_url": "https://kalshi.com/docs/kalshi-fee-schedule.pdf",
                    "sha256": "fixture",
                },
                event=event,
                market=market,
                at=at,
                evidence=[{"received_at": at.isoformat(), "sha256": "fixture"}],
                dashboard_start=selection["event"]["scheduled_start"],
            )
            book["contract"].update(expected(selection))
            book.update(
                venue="kalshi",
                event_id=event,
                market_id=market,
                native_side="yes",
                outcome_id="yes",
                opposite_outcome_id="no",
                payout_usd="1",
                quantity_increment=".01",
                levels=[{"price": ".555", "quantity": "100"}],
                price_bands=[["0", "1", ".005"]],
                fee=fee,
            )
            assert (
                native_trading.publish(db, {"fixture": book}, at=at)["published"] == 1
            )
            exact = db.execute("SELECT id FROM native_trading_offer").fetchone()["id"]

        provider = InjectedTestProvider()
        provider.status = lambda: {}
        with patch("app.dashboard.research_api.connect", self.connect):
            app = create_app(provider, owner())

        async with TestServer(app) as server, async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                executable_path=os.getenv("PREDICT_CI_CHROMIUM")
            )
            try:
                tab = await browser.new_page(viewport={"width": 390, "height": 844})
                await tab.goto(
                    str(
                        server.make_url(
                            "/?board_sport=NBA&board_venue=kalshi&board_view=fresh"
                        )
                    )
                )
                async with tab.expect_response(
                    lambda response: (
                        urlsplit(response.url).path
                        == "/api/research/dashboard-liquidity"
                    )
                ) as checked:
                    await tab.locator(
                        f'#dashboard-rows button[data-quote$=":{exact}"]'
                    ).first.click()
                packet = await (await checked.value).json()
                depth = packet["result"]["liquidity"]
                # At .555 each .01 fill costs at most .000173 in trade fees.
                # 5,846 fills cost 1.011358 before the direct balance ceiling
                # on 32.4453 + 1.011358. The prior increment earns only 24.999.
                assert depth["fee_is_upper_bound"] is True
                assert depth["fee_basis"] == "direct_member_fragmented_fill_bound"
                assert Fraction(depth["modeled_native_quantity"]) == Fraction("58.46")
                assert Fraction(depth["modeled_entry_fee_usd"]) == Fraction("1.0114")
                assert Fraction(depth["modeled_stake_usd"]) == Fraction("33.4567")
                assert Fraction(depth["modeled_win_profit_usd"]) == Fraction("25.0033")
                assert (
                    packet["provider_requests"] == packet["scheduled_calculations"] == 0
                )
                dialog = tab.get_by_role("dialog")
                stake = dialog.locator(".dashboard-amount-summary > div").filter(
                    has=tab.get_by_text("Required capital", exact=True)
                )
                await expect(
                    stake.get_by_text(
                        "Up to $1.0114 Kalshi direct entry fee included", exact=True
                    )
                ).to_be_visible()
                await expect(stake.get_by_text("$33.4567", exact=True)).to_be_visible()
                await expect(
                    stake.get_by_text("58.46 contracts required", exact=True)
                ).to_be_visible()
            finally:
                await browser.close()

    async def test_win_target_on_phone(self):
        await self.verify_target(width=390, include_fees=True)

    async def test_win_target_in_split_view(self):
        await self.verify_target(width=1360, include_fees=False)

    async def test_novig_inspector_and_verify_keep_the_custom_dashboard_budget(self):
        # This $15 ask supports the phone's $10.25 budget. It would disappear
        # if the win-target response replaced the comparison with a $25 one.
        at = datetime.now(timezone.utc) - timedelta(seconds=10)
        self.ingest_current_schedule(at)

        def publish(quantity):
            with self.connect() as db:
                _, book = native_book(db, at)
                book["_record"]["comparison_source_metadata"] = {"alternate": False}
                terms = {
                    "preGame": {"coefficient": "0.03"},
                    "live": {"coefficient": "0.06"},
                }
                book.update(
                    levels=[dict(price=".48", quantity=quantity)],
                    valid_until=(at + timedelta(seconds=5)).isoformat(),
                    fee=novig_fee(terms, at, dashboard=True),
                    sequence=int(quantity),
                )
                image = production_receipt(book)
                assert (
                    native_trading.publish(db, {"ask": image}, at=at)["published"] == 1
                )

        provider = InjectedTestProvider()
        provider.status = lambda: {}
        with patch("app.dashboard.research_api.connect", self.connect):
            app = create_app(provider, owner())
        async with TestServer(app) as server, async_playwright() as runtime:
            browser = await runtime.chromium.launch(
                executable_path=os.getenv("PREDICT_CI_CHROMIUM")
            )
            try:
                for width, budget, quantity in (
                    (390, "10.25", "3125"),
                    (1360, "50", "12500"),
                ):
                    at += timedelta(seconds=1)
                    publish(quantity)
                    tab = await browser.new_page(
                        viewport={"width": width, "height": 844}
                    )
                    path = "/?board_venue=novig&board_view=ranked&board_min_depth_usd="
                    await tab.goto(str(server.make_url(path + budget)))
                    row = tab.locator("#dashboard-rows tr[data-offer-revision]")
                    await expect(row).to_contain_text("+105")
                    ev = await row.locator(".dashboard-quoted-ev").text_content()
                    for target in ("25", "50"):
                        async with tab.expect_response(
                            "**/api/research/dashboard-liquidity"
                        ) as checked:
                            if target == "25":
                                await row.locator(".dashboard-bet").first.click()
                            else:
                                await tab.locator(
                                    "#dashboard-win-target"
                                ).select_option(target)
                        reply = await checked.value
                        assert reply.ok
                        request = reply.request.post_data_json
                        assert request["target_profit_usd"] == target
                        assert request["comparison_stake_usd"] == budget
                        packet = await reply.json()
                        assert (
                            packet["provider_requests"]
                            == packet["scheduled_calculations"]
                            == 0
                        )
                        result = packet["result"]
                        comparison = result["preview_offer"]
                        assert Fraction(
                            comparison["calculation"]["basis_usd"]
                        ) == Fraction(budget)
                        depth = comparison["liquidity"]
                        assert Fraction(depth["best_level_purchase_usd"]) == Fraction(
                            ".0048"
                        ) * int(quantity)
                        assert not comparison["quote_authority"]["eligible"]
                        assert (
                            result["liquidity"]["reason"]
                            == "native_book_confirmation_expired"
                        )
                        strip = tab.locator("#dashboard-odds-comparison")
                        await expect(strip).to_contain_text(
                            f"${float(budget):.2f} stake"
                        )
                        await expect(strip).to_contain_text(ev)
                        await expect(strip).to_contain_text("+105")
                    with patch("app.dashboard.novig_verify.connect", self.connect):
                        async with tab.expect_response(
                            "**/api/markets/novig-recorded?*"
                        ) as checked:
                            await tab.locator("#dashboard-inspector-verify").click()
                        verified = await checked.value
                        assert verified.ok
                        recorded = (await verified.json())["dashboard"]
                        assert Fraction(recorded["stake_usd"]) == Fraction(budget)
                        assert recorded["stake_ev_as_displayed"] == ev
                    invalid = await tab.request.post(
                        reply.url,
                        data={**request, "comparison_stake_usd": "10.001"},
                        headers={"Origin": str(server.make_url("/")).rstrip("/")},
                    )
                    assert invalid.status == 422
                    assert await tab.evaluate(
                        "document.documentElement.scrollWidth === innerWidth"
                    )
                    await tab.close()
            finally:
                await browser.close()

    def ingest_current_schedule(self, at):
        schedule = json.loads(
            json.dumps(sgo_page())
            .replace("2026-11-17T19:59:00Z", (at - timedelta(minutes=1)).isoformat())
            .replace("2026-11-17T21:00:00Z", (at + timedelta(hours=1)).isoformat())
        )
        with self.connect() as db:
            # The disposable database is shared across this test class.
            # A stopped study from a prior journey still leaves a run row.
            db.execute("TRUNCATE availability_run CASCADE")
            db.execute(
                "TRUNCATE native_trading_offer,native_trading_book_summary,native_trading_snapshot"
            )
            with patch("tests.pregame_fixture.AT", at.isoformat()):
                self.ingest(db, schedule)

    async def verify_target(self, *, width, include_fees):
        at = datetime.now(timezone.utc)
        self.ingest_current_schedule(at)
        with self.connect() as db:
            if not include_fees:
                fee_mode.set_enabled(db, False)
            assert fee_mode.read(db)["enabled"] is include_fees
            _, book = native_book(db, at)
            book.update(
                levels=[
                    dict(price=".5", quantity="16000"),
                    dict(price=".6", quantity="50000"),
                ],
                valid_until=(at + timedelta(minutes=2)).isoformat(),
                fee=novig_fee(
                    {
                        "preGame": {"coefficient": "0.03"},
                        "live": {"coefficient": "0.06"},
                        "charged": "WHEN_LIVE",
                        "coefficient": "0.06",
                    },
                    at,
                    dashboard=True,
                ),
            )
            outcome = native_trading.publish(db, {"fixture": book}, at=at)
            assert outcome["published"] == 1, outcome
            exact = db.execute("SELECT id FROM native_trading_offer").fetchone()

        provider = InjectedTestProvider()
        provider.status = lambda: {}
        with patch("app.dashboard.research_api.connect", self.connect):
            app = create_app(provider, owner())

        amount_path = "/api/research/dashboard-liquidity"
        with_fixture = "/?board_sport=NBA&board_venue=novig&board_view=fresh"
        async with TestServer(app) as server, async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                executable_path=os.getenv("PREDICT_CI_CHROMIUM")
            )
            try:
                tab = await browser.new_page(viewport={"width": width, "height": 844})
                checks = []

                def requested(request):
                    if urlsplit(request.url).path == amount_path:
                        checks.append(request.post_data_json)

                def for_target(response, amount):
                    return urlsplit(response.url).path == amount_path and (
                        response.request.post_data_json.get("target_profit_usd")
                        == amount
                    )

                async def modeled(response):
                    reply = await response.value
                    packet = await reply.json()
                    assert reply.ok, packet
                    assert (
                        packet["provider_requests"]
                        == packet["scheduled_calculations"]
                        == 0
                    )
                    assert reply.request.post_data_json["offer_id"] == exact["id"]
                    return packet["result"]["liquidity"]

                tab.on("request", requested)
                await tab.goto(str(server.make_url(with_fixture)))
                offer = tab.locator(
                    f'#dashboard-rows button[data-quote$=":{exact["id"]}"]'
                ).first
                dialog = tab.get_by_role("dialog")
                target = dialog.get_by_role("combobox", name="Net win target")
                depth = dialog.locator(".dashboard-target-liquidity")
                async with tab.expect_response(
                    lambda response: for_target(response, "25")
                ) as checked:
                    await offer.click()
                first = await modeled(checked)
                assert first["target_status"] == "supported"
                assert Fraction(first["modeled_stake_usd"]) == Fraction(
                    "25.76578" if include_fees else "25"
                )
                assert Fraction(first["modeled_entry_fee_usd"]) == Fraction(
                    "0.38078" if include_fees else "0"
                )
                assert Fraction(first["at_price_liquidity"]["total_purchase_usd"]) == 80
                assert Fraction(
                    first["at_price_liquidity"]["remaining_purchase_usd"]
                ) == Fraction("54.615" if include_fees else "55")
                assert first["modeled_net_ev"] is not None
                await expect(target).to_have_value("25")
                assert await target.locator("option").evaluate_all(
                    "options => options.map(option => option.value)"
                ) == ["25", "50", "100"]
                unsupported = await tab.request.post(
                    str(server.make_url(amount_path)),
                    data={**checks[0], "target_profit_usd": "30"},
                    headers={"Origin": str(server.make_url("/")).rstrip("/")},
                )
                assert unsupported.status == 422
                assert (
                    "Choose a $25, $50, or $100 win target" in await unsupported.text()
                )
                summary = dialog.locator(".dashboard-amount-summary")
                await expect(
                    summary.get_by_text(
                        "Net EV" if include_fees else "EV before fees", exact=True
                    )
                ).to_be_visible()
                if include_fees:
                    await expect(summary).to_contain_text("$25.77")
                else:
                    await expect(depth).to_contain_text("$55.00 left")
                await expect(depth).to_contain_text("$80.00 total displayed")
                await expect(dialog.get_by_role("combobox")).to_have_count(1)
                await expect(
                    dialog.get_by_role("spinbutton", name="Cash budget")
                ).not_to_be_visible()
                await expect(
                    dialog.get_by_role("button", name="Evaluate amount")
                ).not_to_be_visible()
                assert await tab.evaluate(
                    "document.documentElement.scrollWidth === innerWidth"
                )

                async with tab.expect_response(
                    lambda response: for_target(response, "50")
                ) as checked:
                    await target.select_option("50")
                fifty = await modeled(checked)
                assert fifty["target_status"] == "supported"
                assert Fraction(fifty["modeled_stake_usd"]) == Fraction(
                    "51.52648" if include_fees else "50"
                )
                assert Fraction(
                    fifty["at_price_liquidity"]["remaining_purchase_usd"]
                ) == Fraction("29.235" if include_fees else "30")
                if not include_fees:
                    await expect(depth).to_contain_text("$30.00 left")

                async with tab.expect_response(
                    lambda response: for_target(response, "100")
                ) as checked:
                    await target.select_option("100")
                hundred = await modeled(checked)
                assert hundred["target_status"] == "shortage"
                assert hundred.get("modeled_net_ev") is None
                assert Fraction(
                    hundred["at_price_liquidity"]["total_net_win_profit_usd"]
                ) == Fraction("78.8" if include_fees else "80")
                await expect(
                    dialog.get_by_text(
                        f"Up to {'$78.80' if include_fees else '$80.00'} to win at this price."
                    )
                ).to_be_visible()
                assert {request["target_profit_usd"] for request in checks} == {
                    "25",
                    "50",
                    "100",
                }
            finally:
                await browser.close()


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class NovigProductionQuoteJourney(WaveFixture):
    async def test_markets_games_and_win_25_share_the_committed_revision(self):
        provider = InjectedTestProvider()
        provider.database_mode = True
        provider.status = lambda: {}
        with (
            patch("app.dashboard.research_api.connect", self.connect),
            patch("app.dashboard.workspace_collection.connect", self.connect),
        ):
            app = create_app(provider, owner())
            app.middlewares.insert(0, require_fixture_owner)
            async with TestServer(app) as server, async_playwright() as runtime:
                async with await runtime.chromium.launch(
                    executable_path=os.getenv("PREDICT_CI_CHROMIUM")
                ) as browser:
                    tab = await browser.new_page(
                        http_credentials={"username": USERNAME, "password": PASSWORD},
                        viewport={"width": 390, "height": 844},
                    )
                    with self.connect() as db:
                        campaign = legacy_campaign_fixture.activate_novig_week(db)["id"]
                        at = experiment.utc()
                        target = at - timedelta(seconds=1)
                        seed_dashboard_wave(
                            self,
                            db,
                            at,
                            target,
                            variant=(
                                "novig-journey",
                                "Boston Celtics",
                                "Los Angeles Lakers",
                            ),
                            quotes=[("journey-main", ".30", "10000")],
                            main_spread="journey-main",
                            selected_bid=".26",
                            production=True,
                        )
                        published = db.execute("""
                            SELECT id,snapshot_id,book,published_at,reference_valid_until
                            FROM public.native_trading_offer WHERE native_market_id='journey-main'
                        """).fetchone()
                    identity, revision = published["id"], published["snapshot_id"]
                    markets = "/?board_sport=NBA&board_venue=novig&board_view=ranked"
                    response = await tab.goto(str(server.make_url(markets)))
                    assert response.ok
                    row = tab.locator(
                        f'#dashboard-rows tr[data-offer-revision="{revision}"]'
                    )
                    await expect(row).to_be_visible()
                    await expect(row).to_contain_text("Main line")
                    await row.get_by_role("button", name="View details").click()
                    view_game = tab.get_by_role("link", name="View game", exact=True)
                    await expect(view_game).to_be_visible()
                    async with tab.expect_response(
                        lambda response: (
                            urlsplit(response.url).path == "/api/research/data-upcoming"
                            and "event" in parse_qs(urlsplit(response.url).query)
                        )
                    ) as games:
                        await view_game.click()
                    game_response = await games.value
                    assert game_response.ok
                    packet = await game_response.json()
                    (game,) = packet["rows"]
                    (line,) = [
                        line
                        for lines in game["markets"]["spread"].values()
                        for line in lines
                        if line.get("offer_id") == identity
                    ]
                    assert line["revision"] == revision
                    assert Fraction(line["posted_probability"]) == Fraction("0.30")
                    await expect(tab.locator("#data-upcoming-results h2")).to_have_text(
                        game["title"]
                    )
                    await expect(
                        tab.locator(f'button[data-upcoming-control="offer:{identity}"]')
                    ).to_be_visible()
                    with self.connect() as db:
                        assert paper_board.publish(db) == 3
                        (decision,) = committed_rows(db, campaign)
                        (ticket,) = decision["payload"]["tickets"]
                        assert decision["state"] == "trade"
                        assert ticket["frozen_quote_id"] == revision
                        assert Fraction(ticket["win_profit_usd"]) >= 25
                        deadline = min(
                            stamp(published["book"]["valid_until"]),
                            published["reference_valid_until"],
                            decision["deadline_at"],
                        )
                        assert (
                            published["published_at"]
                            <= decision["board_read_at"]
                            < deadline
                        )
