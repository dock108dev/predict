"""A comparable Novig ask cannot authorize an expired Paper order."""

from datetime import timedelta
from fractions import Fraction as F
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.collection.novig_experiment_depth import BOOK_FRESH_SECONDS, _expiry
from app.dashboard.dashboard_snapshot import DEFAULT_VIEW, apply_saved_deadlines
from app.research import experiment, novig_paper_automation as auto, novig_quote_check, paper_board
from app.storage import native_trading
from app.storage.native_trading_dashboard import current_offers
from app.storage.native_trading_paper import current_paper_revision, paper_offers
from app.storage.store import stamp
from integration_tests.test_f13_comparison import cached_book, paired_page, read, snapshot
from integration_tests.test_f13_reference import head, refresh
from tests import legacy_campaign_fixture
from tests.novig_paper_fixture import PaperVenue, fingerprint, production_receipt, running_sources, seed, setup_campaign
from tests.pregame_fixture import AT, PregameFixture
from tests.test_paper_first_decision_wave_sql import WaveFixture, committed_rows


def reconfirm(saved, at):
    book = production_receipt(dict(saved["book"], _record=saved["record"], received_at=at.isoformat()))
    book["receipts"][0]["cache-control"] = "public, max-age=5"
    book["valid_until"] = _expiry(book["receipts"][0], BOOK_FRESH_SECONDS).isoformat()
    return book


class OfferAuthority(PregameFixture):
    async def test_reopen_resize_republish_and_restart_need_a_new_receipt(self):
        at = stamp(AT)
        deadline = at + timedelta(seconds=1)
        with self.connect() as db:
            self.ingest(db, paired_page())
            source, book = cached_book(db, at)
            native_trading.publish(db, {"one": book}, at=at)
            board = snapshot(db, at).select(None, None, None, **DEFAULT_VIEW)
            row, = board["rows"]
            game = row["source_event_id"], stamp(source["scheduled_start"])
            selection = dict(game=game, minimum_ev=0, venue="novig", observed=True, require_execution_authority=True)
            original, = paper_offers(db, at=at, **selection).candidates
            self.assertTrue(current_paper_revision(db, game=game, offer=original, at=at))
            query = dict(offer_id=row["id"], market_id=row["market_id"], revision=row["revision"], pull_id=row["pull_id"])
            self.assertTrue(native_trading.detail(db, dict(query, target_profit_usd="25"), at=at)["liquidity"]["eligible"])
            self.assertFalse(current_paper_revision(db, game=game, offer=original, at=deadline))

        # Rebuild from committed state in a new connection. Hold onto the
        # originally rendered page and exact inspector link throughout.
        with self.connect() as db:
            for step, when in enumerate((deadline, at + timedelta(seconds=20), at + timedelta(minutes=2))):
                if step == 1:
                    self.assertEqual(refresh(db, when, odds=("-105", "-110"))["published"], 1)
                elif step == 2:
                    native_trading.publish(db, {"one": book}, at=when)
                resized = native_trading.detail(db, dict(query, amount="10"), at=when, stake="10")
                self.assertTrue(resized["liquidity"]["full_size_supported"])
                self.assertIsNotNone(resized["liquidity"]["modeled_fee_usd"])
                target = native_trading.detail(db, dict(query, target_profit_usd="25"), at=when)
                self.assertFalse(target["liquidity"]["eligible"])
                self.assertEqual(target["liquidity"]["reason"], "native_book_confirmation_expired")
                self.assertEqual(stamp(target["liquidity"]["valid_until"]), deadline)
                current, = current_offers(db, ids=[row["id"]], observed=True, paper=True, exact=True, at=when)
                self.assertFalse(current["executable"])
                latest, = snapshot(db, when).select(None, None, None, at=when, **DEFAULT_VIEW)["positive_offers"]
                self.assertEqual(latest["revision"] == row["revision"], step == 0)
                cached, = apply_saved_deadlines(board, when)["positive_offers"]
                for quote in (latest, cached, resized["preview_offer"], target["preview_offer"]):
                    authority = quote["quote_authority"]
                    self.assertFalse(authority["eligible"])
                    self.assertEqual(stamp(authority["book_valid_until"]), deadline)
                self.assertFalse(current_paper_revision(db, game=game, offer=original, at=when))
                self.assertEqual(paper_offers(db, at=when, **selection).rejections,
                                 {"native_book_confirmation_expired": 1})
            confirmed = reconfirm(head(db), when)
            self.assertEqual(native_trading.publish(db, {"one": confirmed}, at=when)["published"], 1)
            replacement, = paper_offers(db, at=when, **selection).candidates
            self.assertNotEqual(replacement["snapshot_id"], original["snapshot_id"])
            self.assertTrue(current_paper_revision(db, game=game, offer=replacement, at=when))
            self.assertFalse(current_paper_revision(db, game=game, offer=original, at=when))
            self.assertEqual(stamp(replacement["book"]["received_at"]), when)
            self.assertEqual(replacement["book"]["levels"], original["book"]["levels"])


class QueuedPaper(WaveFixture):
    async def test_verify_cannot_renew_and_queued_worker_rechecks_production(self):
        with TemporaryDirectory() as folder:
            venue = PaperVenue(folder)
            with self.connect() as db, patch.dict("os.environ", venue.env):
                setup_campaign(db, experiment.utc())
                legacy_campaign_fixture.activate_orders(db)
                seed(self, db, venue, price=".45", quote_age=timedelta(seconds=25), production_fee=True)
                saved = head(db)
                row, = read(db, experiment.utc())["rows"]
                self.assertEqual(row["calculation"]["status"], "positive")
                self.assertFalse(row["quote_authority"]["eligible"])
                paper_board.publish(db)
                self.assertEqual(committed_rows(db, auto.CAMPAIGN), [])

            # Simulate a successful read-only Verify, including its second
            # database read. Its probe is not an admitted Dashboard receipt.
            async def probe(*args, refresh, **kwargs):
                await refresh()
                return dict(stake_supported=True)

            with patch.object(novig_quote_check, "check_production", probe):
                report = await novig_quote_check.verify_quote(
                    None, (row["id"], row["revision"]), connector=self.connect, stake=F(25), probe="production")
            self.assertTrue(report["production"]["stake_supported"])
            self.assertEqual(report["current_authority"]["reason"], "native_book_confirmation_expired")
            with self.connect() as db:
                self.assertEqual(head(db), saved)
                paper_board.publish(db)
                self.assertEqual(committed_rows(db, auto.CAMPAIGN), [])
                now = experiment.utc()
                native_trading.publish(db, {"one": reconfirm(saved, now)}, at=now)
                paper_board.publish(db)
                decision, = committed_rows(db, auto.CAMPAIGN)
                ticket, = decision["payload"]["tickets"]
                deadline = stamp(ticket["evidence"]["book_valid_until"])
                before = fingerprint(db)
                running_sources(db, deadline)
                row, = read(db, deadline)["rows"]
                self.assertEqual(row["calculation"]["status"], "positive")
                self.assertFalse(row["quote_authority"]["eligible"])

            # The consumer wakes at the exclusive deadline after committing
            # a valid decision. It must not prepare an order or attempt a send.
            with patch.object(auto, "_clock", return_value=deadline):
                auto.tick(self.connect, adapter_factory=venue.adapter)
            with self.connect() as db:
                result = auto.read_result(db, auto.CAMPAIGN, ticket["id"])
                self.assertEqual((result["status"], result["reason"]), ("skipped", "paper_source_book_stale"))
                self.assertEqual(fingerprint(db), before)
                self.assertFalse(db.execute("SELECT 1 FROM execution_order_intent").fetchone())
            self.assertEqual(venue.posts, [])
