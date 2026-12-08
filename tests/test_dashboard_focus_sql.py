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
                ("expired", ".25", "10000"),
                ("expired_pin", ".25", "10000"),
            ):
                book = deepcopy(original)
                book["market_id"] = name
                book["_record"]["quote"]["source"]["native_market_id"] = name
                book["levels"] = [dict(price=price, quantity=quantity)]
                if name not in ("expired", "expired_pin"):
                    book["valid_until"] = (at + timedelta(minutes=2)).isoformat()
                books[name] = book
            self.assertEqual(native_trading.publish(db, books, at=at)["published"], 6)
            offers = {row["native_market_id"]: row["id"] for row in db.execute(
                "SELECT native_market_id,id FROM public.native_trading_offer"
            )}
            pins = [offers["narrow"], offers["expired_pin"]]
            params = dict(at=at + timedelta(minutes=1), until=at + native_trading.HORIZON,
                          view="ranked", min_depth_usd="25", live_projection=True, pins=pins)
            earlier = native_trading.dashboard(db, **dict(params, at=at), focused=True)
            self.assertEqual({row["id"] for row in earlier["positive_offers"]},
                             {offers[name] for name in ("qualifying", "expired", "expired_pin")})
            full = native_trading.dashboard(db, **params)
            self.assertNotIn("execution_recheck", full["valuation_coverage"])
            with patch.object(native_trading_dashboard, "DASHBOARD_LIVE_MAX_HEADS", 3):
                focused = native_trading.dashboard(db, **params, focused=True)
            self.assertEqual({row["id"] for row in focused["positive_offers"]},
                             {offers[name] for name in ("qualifying", "expired", "expired_pin")})
            self.assertEqual(len(focused["ranked_offers"]), 1)
            self.assertEqual(focused["ranked_offers"][0]["calculation"]["status"], "positive")
            self.assertEqual(focused["positive_offers"], full["positive_offers"])
            tracked = {row["id"]: row for row in focused["tracked_offers"]}
            self.assertEqual(tracked, {row["id"]: row for row in full["tracked_offers"]})
            self.assertEqual(tracked[offers["narrow"]]["eligibility_reason"], "below_minimum_size")
            saved = tracked[offers["expired_pin"]]
            self.assertNotIn("eligibility_reason", saved)
            self.assertEqual(saved["display"]["posted_odds"], "+300")
            self.assertEqual(saved["calculation"]["status"], "positive")
