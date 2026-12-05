"""Exact passive native pairing through the same Dashboard read route."""

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from fractions import Fraction as F
from unittest import skipUnless
from unittest.mock import MagicMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from app.collection.native_trading_identity import expected, native_event, record
from app.comparison import fee_mode
from app.dashboard.request_guard import dashboard_guard
from app.dashboard.research_api import CatalogReads, mount
from app.storage import dashboard_pair, native_trading
from tests.latest_board_fixture import LatestBoardFixture, SOCKET
from tests.test_liquidity_execution import admitted


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class DashboardPairSQL(LatestBoardFixture):
    async def test_pinned_pair_funding_fees_continuity_and_settlement(self):
        at = datetime.now(timezone.utc)
        event = native_event(
            "novig",
            "exact-pair-study",
            "NBA",
            at + timedelta(hours=1),
            {"home": "NBA:CHI", "away": "NBA:MIN"},
            {"home": "Chicago", "away": "Minnesota"},
            proof={"fixture": "same native occurrence and verified team roles"},
        )

        def offer(
            market, side, price, ttl, *, overtime="included", void="stake_refund"
        ):
            terms = dict(
                available=True,
                rule_id=f"fixture-rules-{overtime}",
                overtime=overtime,
                equality="not_feasible",
                void=void,
            )
            selection = record(
                "novig",
                event,
                market,
                side,
                "buy",
                "moneyline",
                side,
                None,
                settlement=terms,
            )
            book = admitted(
                (price, 2000, 2000),
                league="NBA",
                family="moneyline",
                side=side,
                line=None,
                coefficient=".03",
                equality="not_feasible",
            )
            received = at - timedelta(seconds=1)
            book.update(
                event_id=event["id"],
                market_id=market,
                outcome_id=side,
                opposite_outcome_id="away" if side == "home" else "home",
                native_side="buy",
                _record=selection,
                source_at=None,
                received_at=received.isoformat(),
                receipts=[dict(status=200, received_at=received.isoformat(),
                               path=f"/v3/public/catalog/markets/{market}/book",
                               sequence=1, date=format_datetime(received, usegmt=True))],
                valid_until=(at + timedelta(seconds=ttl)).isoformat(),
                sequence=1,
            )
            book["contract"].update(expected(selection), settlement=terms)
            return book

        with self.connect() as db:
            db.execute("TRUNCATE native_trading_offer,native_trading_book_summary,native_trading_snapshot")
            with db.transaction(force_rollback=True):
                fee_mode.set_enabled(db, True)
                books = {
                    "chicago": offer("chicago-money", "home", ".31", 30),
                    "minnesota": offer("minnesota-money", "away", ".71", 10),
                    "other_rules": offer(
                        "minnesota-regulation", "away", ".70", 30, overtime="excluded"
                    ),
                    "other_void": offer(
                        "minnesota-other-void",
                        "away",
                        ".70",
                        30,
                        void="fair_market_value",
                    ),
                }
                self.assertEqual(
                    native_trading.publish(db, books, at=at)["published"], 4
                )
                packet = native_trading.dashboard(
                    db, at=at, until=at + timedelta(hours=2), view="all"
                )
                all_rows = [
                    quote
                    for row in packet["rows"]
                    for quote in (row, *row["other_quotes"])
                ]
                by_market = {
                    row["native_source"]["native_market_id"]: row for row in all_rows
                }

                def identity(market):
                    row = by_market[market]
                    return dict(
                        offer_id=row["id"],
                        **{
                            key: row[key]
                            for key in ("market_id", "pull_id", "revision")
                        },
                    )

                first = identity("chicago-money")
                second = identity("minnesota-money")
                mismatched = identity("minnesota-regulation")
                result = dashboard_pair.read(
                    db, [first, second], at=at, payout_target=F(10)
                )
                self.assertEqual(result["status"], "modeled")
                self.assertTrue(result["simultaneously_usable"])
                self.assertFalse(result["execution_qualified"])
                self.assertEqual(result["minimum_modeled_payout_usd"], "10")
                self.assertEqual(result["combined_funding_usd"], "10.32594")
                self.assertEqual(result["minimum_modeled_profit_usd"], "-0.32594")
                self.assertEqual(
                    [leg["fill"]["modeled_entry_fee_usd"] for leg in result["legs"]],
                    ["0.06417", "0.06177"],
                )
                self.assertEqual(
                    [leg["fill"]["modeled_native_quantity"] for leg in result["legs"]],
                    ["1000", "1000"],
                )
                self.assertEqual(
                    [leg["access"]["status"] for leg in result["legs"]],
                    ["unverified", "unverified"],
                )
                self.assertEqual(
                    [leg["identity"] for leg in result["legs"]], [first, second]
                )

                quiet = dashboard_pair.read(
                    db,
                    [first, second],
                    at=at + timedelta(minutes=5),
                    payout_target=F(10),
                )
                self.assertEqual(quiet["status"], "unavailable")
                self.assertEqual(quiet["legs"][1]["reason"], "native_book_confirmation_expired")
                self.assertEqual(quiet["legs"][1]["valid_until"], books["minnesota"]["valid_until"])
                self.assertEqual(quiet["legs"][1]["saved_price"], "0.71")

                conflict = dashboard_pair.read(
                    db, [first, mismatched], at=at, payout_target=F(10)
                )
                self.assertEqual(
                    conflict["reason"], "depth_settlement_scoring_mismatch"
                )
                self.assertNotIn("minimum_modeled_payout_usd", conflict)
                canceled = dashboard_pair.read(
                    db,
                    [first, identity("minnesota-other-void")],
                    at=at,
                    payout_target=F(10),
                )
                self.assertEqual(canceled["reason"], "exceptional_settlement_conflict")
                self.assertEqual(
                    canceled["exceptional_settlement"],
                    dict(status="conflicting", fields=["void"]),
                )
                self.assertNotIn("minimum_modeled_payout_usd", canceled)
                shallow = dashboard_pair.read(
                    db, [first, second], at=at, payout_target=F(21)
                )
                self.assertEqual(
                    shallow["legs"][0]["reason"], "insufficient_displayed_size"
                )
                self.assertEqual(
                    shallow["legs"][0]["fill"]["supported_payout_usd"], "20"
                )
                forged = dashboard_pair.read(
                    db,
                    [first, dict(second, revision="unavailable")],
                    at=at,
                    payout_target=F(10),
                )
                self.assertEqual(
                    forged["legs"][1]["reason"], "exact_native_evidence_missing"
                )
                db.execute(
                    "UPDATE native_trading_offer SET book = book || %s::jsonb WHERE id=%s",
                    ('{"reason":"native_book_gap"}', second["offer_id"]),
                )
                gap = dashboard_pair.read(
                    db, [first, second], at=at + timedelta(minutes=5), payout_target=F(10)
                )
                self.assertEqual(gap["legs"][1]["reason"], "native_book_gap")
                self.assertEqual(gap["legs"][1]["saved_price"], "0.71")
                self.assertFalse(gap["simultaneously_usable"])
                self.assertNotIn("minimum_modeled_payout_usd", gap)
                began = dashboard_pair.read(
                    db, [first, second], at=at + timedelta(hours=1, seconds=1), payout_target=F(10)
                )
                self.assertEqual([leg["reason"] for leg in began["legs"]], ["native_game_started"] * 2)

    async def test_two_exact_quote_keys_are_required_by_passive_endpoint(self):
        reads = CatalogReads(self.connect)
        app = web.Application(
            middlewares=[
                dashboard_guard(MagicMock(database_mode=True), logger=MagicMock())
            ]
        )
        with patch("app.dashboard.research_api.CatalogReads", return_value=reads):
            mount(app)
        async with TestClient(TestServer(app)) as client:
            origin = str(client.make_url("/")).rstrip("/")
            query = dict(
                offer_id="first",
                market_id="market-a",
                revision="saved-a",
                pull_id="native:saved-a",
            )
            body = dict(
                legs=[query, dict(query, offer_id="second")], payout_target="10"
            )
            path = "/api/research/dashboard-pair"
            response = await client.post(path, json=body, headers={"Origin": origin})
            self.assertEqual(response.status, 200, await response.text())
            packet = await response.json()
            self.assertEqual(packet["provider_requests"], 0)
            self.assertEqual(packet["orders_submitted"], 0)
            self.assertEqual(
                packet["result"]["reason"], "exact_native_evidence_missing"
            )
            self.assertEqual(
                [leg["identity"] for leg in packet["result"]["legs"]], body["legs"]
            )
            duplicate = await client.post(
                path, json=dict(body, legs=[query, query]), headers={"Origin": origin}
            )
            self.assertEqual(duplicate.status, 422)
