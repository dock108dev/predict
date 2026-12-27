"""An original quote, its later revisions and their sizing bases remain distinguishable."""

from datetime import timedelta
from fractions import Fraction as F

from app.comparison import fee_mode
from app.dashboard.dashboard_snapshot import DEFAULT_VIEW, DashboardSnapshot
from app.research import novig_quote_check
from app.storage import native_trading
from app.storage.store import stamp
from integration_tests.test_f13_comparison import cached_book, paired_page, read
from integration_tests.test_f13_reference import head, refresh
from tests.novig_paper_fixture import production_receipt
from tests.pregame_fixture import AT, PregameFixture


class ComparisonLineage(PregameFixture):
    async def test_fee_revaluation_reconfirmation_and_depth_loss_are_separate_events(self):
        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, paired_page())
            _, book = cached_book(db, at)
            native_trading.publish(db, {"ask": book}, at=at)
            original = head(db)
            later = at + timedelta(seconds=20)
            fee_mode.set_enabled(db, False)
            pending, = read(db, later)["rows"]
            self.assertIsNone(pending["display"]["net_ev"])
            self.assertIsNone(pending["liquidity"].get("modeled_fee_usd"))
            native_trading.publish(db, {"ask": book}, at=later)
            excluded, = read(db, later)["rows"]
            self.assertFalse(excluded["liquidity"]["fee_mode"]["enabled"])
            self.assertEqual(excluded["liquidity"]["modeled_fee_usd"], "0")
            self.assertEqual(excluded["display"]["net_ev"], "4.17%")
            self.assertFalse(excluded["quote_authority"]["eligible"])
            self.assertEqual(head(db)["book"], original["book"])

            def replace(seconds, **updates):
                now = later + timedelta(seconds=seconds)
                image = production_receipt(dict(book, received_at=now.isoformat(),
                                                 valid_until=(now + timedelta(seconds=5)).isoformat(), **updates))
                self.assertEqual(native_trading.publish(db, {"ask": image}, at=now)["published"], 1)
                return read(db, now)["rows"][0]

            confirmed = replace(1)
            self.assertTrue(confirmed["quote_authority"]["eligible"])
            self.assertEqual(confirmed["times"]["state_changed_at"], excluded["times"]["state_changed_at"])
            self.assertNotEqual(confirmed["times"]["received_at"], excluded["times"]["received_at"])
            self.assertNotEqual(confirmed["revision"], excluded["revision"])
            thin = replace(2, sequence=11, levels=[dict(price="0.48", quantity="2500")])
            self.assertEqual(thin["eligibility_reason"], "insufficient_model_depth")
            self.assertEqual(thin["saved_price"]["observed_quantity"], "2500")
            self.assertNotIn("fee_basis", thin["saved_price"])
            self.assertIsNone(thin["display"]["net_ev"])
            self.assertEqual(thin["last_calculation"]["revision"], confirmed["revision"])
            halted = replace(3, sequence=12, levels=[], reason="native_market_halted")
            self.assertIsNone(halted["display"]["posted_odds"])
            self.assertIsNone(halted["display"]["net_ev"])
            self.assertFalse(halted["quote_authority"]["eligible"])
            self.assertEqual(halted["saved_price"]["revision"], thin["revision"])
            self.assertNotIn("fee_basis", halted["saved_price"])
            self.assertEqual(halted["last_calculation"]["revision"], confirmed["revision"])
            restored = replace(4, sequence=13)
            self.assertEqual(restored["display"]["net_ev"], "4.17%")
            self.assertEqual(restored["saved_price"]["revision"], restored["revision"])
            self.assertNotIn("last_calculation", restored)

    async def test_interrupt_keeps_the_selected_stake_on_the_last_calculation(self):
        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, paired_page())
            _, book = cached_book(db, at)
            native_trading.publish(db, {"ask": book}, at=at)
            later = at + timedelta(seconds=20)
            packet = read(db, later, worktable=True, min_depth_usd="50")
            board = DashboardSnapshot(dict(packet, read_at=later.isoformat()))
            current, = board.select(None, None, None, **DEFAULT_VIEW)["rows"]
            self.assertEqual(current["calculation"]["basis_usd"], "50")
            self.assertEqual(current["liquidity"]["modeled_fee_usd"], "0.76797")
            query = dict(offer_id=current["id"], market_id=current["market_id"], pull_id=current["pull_id"],
                         revision=current["revision"], comparison_stake_usd="50", target_profit_usd="25")
            target = native_trading.detail(db, query, at=later)
            self.assertEqual(target["liquidity"]["reason"], "native_book_confirmation_expired")
            preview = target["preview_offer"]
            self.assertEqual(preview["revision"], current["revision"])
            self.assertEqual(preview["calculation"], current["calculation"])
            self.assertEqual(preview["liquidity"]["modeled_fee_usd"], "0.76797")
            interrupted, = board.select(None, None, None, novig={"unknown": True}, **DEFAULT_VIEW)["rows"]
            self.assertIsNone(interrupted["calculation"]["net_ev_ratio"])
            self.assertEqual(interrupted["last_calculation"]["revision"], current["revision"])
            self.assertEqual(interrupted["last_calculation"]["basis_usd"], "50")
            self.assertEqual(F(interrupted["last_calculation"]["net_ev_percent"]),
                             F(current["calculation"]["net_ev_percent"]))
            self.assertEqual(interrupted["saved_price"]["fee_basis"]["intended_stake_usd"], "50")


class ComparisonRevisions(PregameFixture):
    async def test_exact_export_and_latest_verification_diverge_then_original_rotates(self):
        at = stamp(AT)
        later = at + timedelta(seconds=20)
        changed = later + timedelta(seconds=5)
        with self.connect() as db:
            self.ingest(db, paired_page())
            _, book = cached_book(db, at)
            native_trading.publish(db, {"ask": book}, at=at)
            original = head(db)
            row = original["row"]
            query = dict(offer_id=row["id"], **{k: row[k] for k in ("market_id", "pull_id", "revision")})
            frozen = native_trading.detail(db, query, at=at, frozen=True)
            self.assertEqual(frozen["native_offer"], original)
            self.assertEqual(original["dashboard_depth"]["modeled_fee_usd"], "0.38398")
            self.assertEqual(original["dashboard_calculation"]["net_ev_ratio"], "32081/1249919")

            refresh(db, later, odds=("+110", "-120"))
            reference_update = head(db)
            self.assertEqual(reference_update["book"], original["book"])
            self.assertNotEqual(reference_update["reference"], original["reference"])
            self.assertEqual(F(reference_update["reference"]["probability"]), F(55, 118))
            self.assertEqual(stamp(reference_update["book"]["valid_until"]), at + timedelta(seconds=1))
            reprice = production_receipt(dict(
                book, sequence=11, levels=[dict(price="0.60", quantity="10625")],
                received_at=changed.isoformat(), valid_until=(changed + timedelta(seconds=5)).isoformat(),
            ))
            native_trading.publish(db, {"ask": reprice}, at=changed)

        # Reopen from committed tables after the replacement's own deadline.
        now = changed + timedelta(seconds=10)
        with self.connect() as db:
            current, = read(db, now)["rows"]
            revised = head(db)
            self.assertEqual(revised["book"]["sequence"], 11)
            self.assertEqual(current["revision"], revised["row"]["revision"])
            self.assertEqual(current["id"], row["id"])
            self.assertNotEqual(current["revision"], row["revision"])
            self.assertEqual(current["display"]["posted_odds"], "-150")
            self.assertEqual(current["liquidity"]["modeled_fee_usd"], "0.29642")
            self.assertEqual(current["liquidity"]["available_purchase_usd"], "63.75")
            self.assertFalse(current["quote_authority"]["eligible"])
            # 4,117 contracts at $0.006 plus the rounded retail fee.
            ratio = F(55, 118) * F("41.17") / F("24.99842") - 1
            self.assertEqual(F(current["calculation"]["net_ev_ratio"]), ratio)
            preview = native_trading.detail(db, dict(query, amount="25"), at=now, stake="25")
            self.assertEqual(preview["preview_offer"]["revision"], current["revision"])
            self.assertEqual(preview["liquidity_evidence"], revised["book"])
            self.assertEqual(preview["native_offer"], original)
            self.assertEqual(native_trading.detail(db, query, at=now, frozen=True), frozen)

        async def verify(revision, **kwargs):
            return await novig_quote_check.verify_quote(
                None, (row["id"], revision), stake=F(25), connector=self.connect, probe="recorded", **kwargs,
            )

        saved, latest = await verify(row["revision"]), await verify(None)
        self.assertEqual(saved["dashboard"]["stake_calculation"], original["dashboard_calculation"])
        self.assertEqual(latest["dashboard"]["stake_calculation"], revised["dashboard_calculation"])
        self.assertEqual(latest["revision"], current["revision"])
        self.assertEqual(latest["observation_source"], "latest_database_quote")
        self.assertEqual(saved["revision"], row["revision"])

        with self.connect() as db:
            withdrawal = production_receipt(dict(
                reprice, sequence=12, reason="native_market_withdrawn", levels=[], received_at=now.isoformat(),
                valid_until=(now + timedelta(seconds=5)).isoformat(),
            ))
            native_trading.publish(db, {"ask": withdrawal}, at=now)
            self.assertEqual(native_trading.detail(db, query, at=now, frozen=True), frozen)
            after = now + native_trading.DASHBOARD_EVIDENCE_AGE + timedelta(seconds=1)
            native_trading.publish(db, {}, at=after, prune=True)
            withdrawn, = read(db, after)["rows"]
            self.assertEqual(withdrawn["book_status"], "withdrawn")
            self.assertIsNone(withdrawn["display"]["net_ev"])
            self.assertEqual(withdrawn["saved_price"]["revision"], current["revision"])
            self.assertEqual(withdrawn["saved_price"]["fee_basis"]["modeled_fee_usd"], "0.29642")
            self.assertFalse(withdrawn["saved_price"]["evidence_available"])
        with self.assertRaises(novig_quote_check.ObservationUnavailable):
            await verify(row["revision"])
        exported = await verify(row["revision"], exported=frozen["native_offer"])
        self.assertEqual(exported["dashboard"], saved["dashboard"])
        self.assertEqual(exported["observation_source"], "market_evidence_export")
