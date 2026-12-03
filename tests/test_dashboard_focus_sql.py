"""Focused reads retain exact pins and exclude heads that fail ranking bounds."""

from copy import deepcopy
from datetime import timedelta
from unittest import skipUnless
from unittest.mock import patch

from app.storage import native_trading, native_trading_dashboard
from app.storage.store import stamp
from tests.latest_board_fixture import SOCKET
from tests.pregame_fixture import AT, PregameFixture, page
from tests.test_native_trading_sql import native_book


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class DashboardFocusSQL(PregameFixture):
    async def test_capacity_counts_qualifying_heads_and_keeps_out_of_range_pin(self):
        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            _, original = native_book(db, at)
            books = {}
            for name, price, quantity in (
                ("qualifying", ".25", "10000"),
                ("narrow", ".25", "9999"),
                ("odds", ".20", "20000"),
                ("other_narrow", ".25", "9999"),
            ):
                book = deepcopy(original)
                book["market_id"] = name
                book["_record"]["quote"]["source"]["native_market_id"] = name
                book["levels"] = [dict(price=price, quantity=quantity)]
                books[name] = book
            self.assertEqual(native_trading.publish(db, books, at=at)["published"], 4)
            offers = {row["native_market_id"]: row["id"] for row in db.execute(
                "SELECT native_market_id,id FROM public.native_trading_offer"
            )}
            pins = [offers["narrow"]]
            params = dict(at=at + timedelta(minutes=1), until=at + native_trading.HORIZON,
                          view="ranked", min_depth_usd="25", live_projection=True, pins=pins)
            full = native_trading.dashboard(db, **params)
            with patch.object(native_trading_dashboard, "DASHBOARD_LIVE_MAX_HEADS", 1):
                focused = native_trading.dashboard(db, **params, focused=True)
            self.assertEqual([row["id"] for row in focused["positive_offers"]], [offers["qualifying"]])
            self.assertEqual(focused["positive_offers"], full["positive_offers"])
            self.assertEqual(focused["tracked_offers"], full["tracked_offers"])
            self.assertEqual(focused["tracked_offers"][0]["eligibility_reason"], "below_minimum_size")
