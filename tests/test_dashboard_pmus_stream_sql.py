"""One eligible official Polymarket US image reaches the normal Dashboard SQL owner."""

from datetime import timedelta
from email.utils import format_datetime
from types import SimpleNamespace
from unittest import skipUnless

from app.collection.native_trading import NativeTrading
from app.collection.native_trading_identity import expected, native_event, record
from app.comparison.native_observation import STREAM_GAP
from app.dashboard.receipt_audit import ReceiptScope, report
from app.storage import native_trading
from app.storage.store import stamp
from tests.latest_board_fixture import LatestBoardFixture, SOCKET
from tests.test_dashboard_pmus_stream import AT, market_stream


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class DashboardMarketStreamSQL(LatestBoardFixture):
    async def test_far_main_stream_remains_on_dashboard_through_quiet_time_gap_and_resync(
        self,
    ):
        kickoff = AT + timedelta(hours=14)
        event = native_event(
            "polymarket_us",
            "live-pmus-fixture",
            "NBA",
            kickoff,
            {"home": "NBA:CLE", "away": "NBA:MIA"},
            {"home": "Cleveland Cavaliers", "away": "Miami Heat"},
            proof={"fixture": "official market shape and exact sides"},
        )
        slug = "aec-nba-mia-cle-2026-11-29"
        settlement = dict(
            available=True,
            rule_id="verified-full-game",
            overtime="included",
            equality="not_feasible",
        )
        service = SimpleNamespace(
            dispatch=True, globally_stopped=False, paused_sources=set()
        )
        now = [AT]
        with self.connect() as db:
            snapshot = db.execute('SELECT runtime_id FROM public.data_runtime WHERE singleton').fetchone()
            db.execute('UPDATE public.data_runtime SET started_at=%s,heartbeat_at=%s WHERE singleton', (AT, AT))
            service.runtime_id = str(snapshot['runtime_id'])
        trader = NativeTrading(
            SimpleNamespace(service=service, _near_checkpoint=lambda: False),
            connector=self.connect,
            now=lambda: now[0],
        )
        for side, direction, opposite in (
            ("away", "Long", "Short"),
            ("home", "Short", "Long"),
        ):
            selection = record(
                "polymarket_us",
                event,
                "moneyline",
                direction,
                direction,
                "moneyline",
                side,
                None,
                settlement=settlement,
                main=True,
            )
            contract = expected(selection)
            cid = contract["contract_id"]
            trader.bindings[cid] = dict(
                _record=selection,
                venue="polymarket_us",
                market_id="moneyline",
                route=slug,
                event_id=event["id"],
                native_side=direction,
                outcome_id=direction,
                opposite_outcome_id=opposite,
                scheduled_start=kickoff.isoformat(),
                reason=None,
                liquidity=None,
                payout_usd="1",
                currency="USD",
                quantity_increment=".01",
                quantity_minimum=".01",
                price_bands=[[".01", ".99", ".01"]],
                fee=dict(model="polymarket_us_standard_taker_bound", coefficient=".11"),
                contract=dict(contract, phase="pregame", settlement=settlement),
                identity_receipts=[],
                terms_valid_until=(AT + timedelta(seconds=23)).isoformat(),
            )
        self.assertEqual(trader.references, {})
        trader.stream, socket = await market_stream(lambda: now[0])
        trader.stream.receipt_observer = trader.note_receipt

        async def no_fallback(needed, cutoff, *, batch, pace_polymarket, dashboard):
            self.assertFalse(needed)
            return {}

        try:
            plan, subscriptions = trader._book_plan("polymarket_us")
            observations = await trader.read_exchanges(
                SimpleNamespace(read_native=no_fallback),
                trader.stream,
                plan,
                subscriptions,
                AT + timedelta(seconds=6),
            )
            self.assertEqual(set(observations), set(trader.bindings))
            self.assertEqual(socket.command["marketSlugs"], [slug])
            self.assertEqual(trader.write(observations)["published"], 2)
            await trader.flush_receipts("polymarket_us")
        finally:
            now[0] += timedelta(seconds=61)
            await trader.stream.close()

        proof = next(iter(observations.values()))["receipts"][0]
        scoped = ReceiptScope(AT-timedelta(seconds=1), now[0], receipt=proof["receipt_id"])
        identified = report(scoped, connector=self.connect)["sections"]
        (receipt,) = identified["receipt"]["rows"]
        (item,) = identified["items"]["rows"]
        self.assertEqual(receipt["lane"], "stream")
        self.assertEqual((receipt["item_count"], receipt["accounted_count"], receipt["unaccounted_count"]), (1, 1, 0))
        self.assertEqual(receipt["scope"]["subscription"], proof["subscription_id"])
        self.assertEqual(receipt["scope"]["connection"], proof["connection_id"])
        self.assertEqual((item["locator"], item["disposition"]), (slug, "accepted"))
        destinations = {entry["offer_id"]: entry["revision"] for entry in item["destinations"]
                        if entry.get("kind") == "offer"}
        self.assertEqual(set(destinations), set(observations))
        for revision in destinations.values():
            reverse = report(ReceiptScope(scoped.start, scoped.end, revision=revision), connector=self.connect)
            (source,) = reverse["sections"]["reverse"]["rows"]
            self.assertEqual(source["receipt_id"], proof["receipt_id"])

        with self.connect() as db, db.transaction():
            db.execute("SET TRANSACTION READ ONLY")
            board = native_trading.dashboard(
                db, at=AT, until=AT + timedelta(days=1), view="all"
            )
            self.assertEqual(len(board["rows"]), 2)
            self.assertFalse(
                native_trading.dashboard(db, at=AT, until=AT + timedelta(days=1))[
                    "rows"
                ]
            )
            prices = {
                row["side"]: row["posted"]["native_price_probability"]
                for row in board["rows"]
            }
            self.assertEqual(prices, {"away": "0.51", "home": "0.5"})
            row = next(row for row in board["rows"] if row["side"] == "away")
            query = dict(
                offer_id=row["id"],
                **{key: row[key] for key in ("market_id", "pull_id", "revision")},
            )
            preview = native_trading.detail(
                db, dict(query, amount="10"), at=AT, stake="10"
            )
            self.assertEqual(preview["liquidity"]["size_status"], "full_size")
            self.assertIsNone(preview["liquidity"]["modeled_net_ev"])
            self.assertEqual(
                preview["liquidity_evidence"]["receipts"][0]["source"],
                "polymarket_us_market_stream",
            )
            pregame = native_trading.fresh_books(
                db, at=AT, until=AT + timedelta(days=1)
            )
            (expiry,) = next(
                value["expiries"]
                for value in pregame
                if value["venue"] == "polymarket_us"
            )
            self.assertEqual(expiry["count"], 1)
            self.assertEqual(stamp(expiry["at"]), kickoff)
            later = AT + timedelta(seconds=60)
            # A quiet book still has a healthy independent collector heartbeat.
            with self.connect() as runtime:
                runtime.execute('UPDATE public.data_runtime SET heartbeat_at=%s WHERE singleton', (later,))
            scoped = native_trading.dashboard(
                db, at=later, until=later + timedelta(days=1), view="all"
            )
            self.assertEqual({row["book_status"] for row in scoped["rows"]}, {"fresh"})
            self.assertEqual({row["side"]: row["posted"]["native_price_probability"]
                              for row in scoped["rows"]}, prices)

        gaps = trader._stream_gap_rows(trader.stream.gaps, startup=False, runtime_id=None)
        self.assertEqual(set(gaps), set(observations))
        self.assertEqual(trader.write(gaps)["published"], 2)
        self.assertEqual(trader.write(observations)["state"], "deferred")
        with self.connect() as db:
            current = native_trading.dashboard(db, at=now[0], until=now[0] + timedelta(days=1), view="all")
            self.assertEqual(len(current["rows"]), 2)
            self.assertEqual({row["book_status"] for row in current["rows"]}, {"needs_recheck"})
            self.assertEqual({row["side"]: row["posted"]["native_price_probability"]
                              for row in current["rows"]}, prices)
            self.assertEqual({row["reason"] for row in (saved["book"] for saved in db.execute(
                "SELECT book FROM public.native_trading_offer WHERE venue='polymarket_us'"))}, {STREAM_GAP})

        now[0] += timedelta(seconds=1)
        original = observations[row["id"]]
        cached = dict(original, received_at=now[0].isoformat(),
                      receipts=[dict(status=200, received_at=now[0].isoformat(),
                                     headers=dict(date=format_datetime(AT, usegmt=True)))])
        self.assertEqual(trader.write({row['id']: cached})['published'], 0)
        rest = dict(original, source_at=now[0].isoformat(), received_at=now[0].isoformat(),
                    receipts=[dict(status=200, received_at=now[0].isoformat(),
                                   headers=dict(date=format_datetime(now[0], usegmt=True)))])
        self.assertEqual(trader.write({row["id"]: rest})["published"], 1)
        self.assertEqual(trader.write(gaps)["published"], 0)
        with self.connect() as db:
            result = db.execute("SELECT book FROM public.native_trading_offer WHERE id=%s", (row["id"],)).fetchone()
            self.assertEqual(result["book"]["source_at"], rest["source_at"])
            self.assertIsNone(result["book"]["reason"])


        from app.storage.receipt_audit import prune

        with self.connect() as db:
            prune(db, AT+timedelta(minutes=16))
            self.assertIsNone(db.execute("SELECT 1 FROM receipt_audit_item WHERE receipt_id=%s",
                                         (proof["receipt_id"],)).fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM receipt_audit_use WHERE revision=ANY(%s)",
                                         (list(destinations.values()),)).fetchone())
        expired = report(ReceiptScope(AT-timedelta(seconds=1), now[0], receipt=proof["receipt_id"]),
                         connector=self.connect)
        self.assertIn("receipt_outside_retention_or_missing", expired["evidence_gaps"])
        for revision in destinations.values():
            reverse = report(ReceiptScope(AT-timedelta(seconds=1), now[0], revision=revision),
                             connector=self.connect)
            self.assertEqual(reverse["sections"]["reverse"]["rows"][0]["receipt_id"], proof["receipt_id"])
