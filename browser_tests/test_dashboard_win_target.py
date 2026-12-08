"""Size to a win target from the first click on the installed Dashboard surface."""

from datetime import datetime, timedelta, timezone
from fractions import Fraction
import json
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import urlsplit

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from app.collection.novig_experiment_depth import _fee as novig_fee
from app.comparison import fee_mode
from app.dashboard.workspace_app import create_app
from app.storage import native_trading
from tests.current_fixture import InjectedTestProvider
from tests.latest_board_fixture import SOCKET
from tests.pregame_fixture import PregameFixture, page as sgo_page
from tests.test_current_state import owner
from tests.test_native_trading_sql import native_book


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class DashboardWinTarget(PregameFixture):
    async def test_win_target_on_phone(self):
        await self.verify_target(width=390, include_fees=True)

    async def test_win_target_in_split_view(self):
        await self.verify_target(width=1360, include_fees=False)

    async def verify_target(self, *, width, include_fees):
        at = datetime.now(timezone.utc)
        schedule = json.loads(
            json.dumps(sgo_page())
            .replace("2026-11-17T19:59:00Z", (at - timedelta(minutes=1)).isoformat())
            .replace("2026-11-17T21:00:00Z", (at + timedelta(hours=1)).isoformat())
        )
        with self.connect() as db:
            db.execute(
                "TRUNCATE native_trading_offer,native_trading_book_summary,native_trading_snapshot"
            )
            with patch("tests.pregame_fixture.AT", at.isoformat()):
                self.ingest(db, schedule)
            if not include_fees:
                fee_mode.set_enabled(db, False)
            assert fee_mode.read(db)['enabled'] is include_fees
            _, book = native_book(db, at)
            book.update(
                levels=[
                    dict(price=".5", quantity="16000"),
                    dict(price=".6", quantity="50000"),
                ],
                valid_until=(at + timedelta(minutes=2)).isoformat(),
                fee=novig_fee({"preGame": {"coefficient": "0.03"},
                               "live": {"coefficient": "0.06"},
                               "charged": "WHEN_LIVE", "coefficient": "0.06"}, at, dashboard=True),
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
            browser = await playwright.chromium.launch()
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
                target = dialog.get_by_role("combobox", name="To win")
                depth = dialog.locator(".dashboard-target-liquidity")
                async with tab.expect_response(
                    lambda response: for_target(response, "25")
                ) as checked:
                    await offer.click()
                first = await modeled(checked)
                assert first["target_status"] == "supported"
                assert Fraction(first["modeled_stake_usd"]) == Fraction('25.76578' if include_fees else '25')
                assert Fraction(first["modeled_entry_fee_usd"]) == Fraction('0.38078' if include_fees else '0')
                assert Fraction(first["at_price_liquidity"]["total_purchase_usd"]) == 80
                assert (
                    Fraction(first["at_price_liquidity"]["remaining_purchase_usd"])
                    == Fraction('54.615' if include_fees else '55')
                )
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
                await expect(
                    dialog.get_by_text("Net EV" if include_fees else "EV before fees", exact=True)
                ).to_be_visible()
                if include_fees:
                    await expect(dialog.locator('.dashboard-amount-summary')).to_contain_text('$25.77')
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
                assert Fraction(fifty["modeled_stake_usd"]) == Fraction('51.52648' if include_fees else '50')
                assert (
                    Fraction(fifty["at_price_liquidity"]["remaining_purchase_usd"])
                    == Fraction('29.235' if include_fees else '30')
                )
                if not include_fees:
                    await expect(depth).to_contain_text("$30.00 left")

                async with tab.expect_response(
                    lambda response: for_target(response, "100")
                ) as checked:
                    await target.select_option("100")
                hundred = await modeled(checked)
                assert hundred["target_status"] == "shortage"
                assert hundred.get("modeled_net_ev") is None
                assert (
                    Fraction(hundred["at_price_liquidity"]["total_net_win_profit_usd"])
                    == Fraction('78.8' if include_fees else '80')
                )
                await expect(
                    dialog.get_by_text(f"Up to {'$78.80' if include_fees else '$80.00'} to win at this price.")
                ).to_be_visible()
                assert {request["target_profit_usd"] for request in checks} == {
                    "25",
                    "50",
                    "100",
                }
            finally:
                await browser.close()
