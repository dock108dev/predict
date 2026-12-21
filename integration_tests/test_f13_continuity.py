"""A healthy owner cannot requalify evidence collected before a source interruption."""

from datetime import timedelta
from unittest.mock import patch

from app.collection.runtime_status import QUOTE_INTERRUPTION_TIMES, RuntimeState
from app.collection.runtime_work import dashboard_feeds
from app.dashboard.dashboard_snapshot import DEFAULT_VIEW
from app.storage import native_trading
from app.storage.native_trading_dashboard import novig_availability
from app.storage.native_trading_paper import paper_offers
from app.storage.store import stamp
from integration_tests.test_f13_comparison import cached_book, paired_page, read, snapshot
from integration_tests.test_f13_execution import reconfirm
from integration_tests.test_f13_reference import head, refresh
from tests.pregame_fixture import AT, PregameFixture


def write_health(db, at, *, progress=None, interrupted=None):
    runtime = RuntimeState()
    runtime.started_at = stamp(AT) - timedelta(seconds=2)
    feeds = (dashboard_feeds(progress, at) if progress else [
        dict(provider="novig", owner="dashboard_collector", state="receiving", last_accepted_at=AT)])
    lane = dict(provider="sportsgameodds", state="receiving")
    status = dict(worker_health=dict(feeds=feeds, quote_lanes=dict(sportsgameodds=lane)))
    if interrupted:
        status[QUOTE_INTERRUPTION_TIMES] = {"sportsgameodds": interrupted.isoformat()}
    owner = dict(runtime_id="fixture", state="running", dispatch=True, config={}, states={}, status=status,
                 fingerprint="health", paused_sources=[], global_stopped=False)
    with patch("app.collection.runtime_status.clock", return_value=at):
        runtime._write_authority(db, owner)


class Continuity(PregameFixture):
    def seed(self, db):
        at = stamp(AT)
        self.ingest(db, paired_page())
        write_health(db, at)
        source, book = cached_book(db, at)
        self.assertEqual(native_trading.publish(db, {"one": book}, at=at)["published"], 1)
        self.board = snapshot(db, at)
        row, = self.board.select(None, None, None, **DEFAULT_VIEW)["rows"]
        self.offer = row["id"]
        self.game = row["source_event_id"], stamp(source["scheduled_start"])
        self.check(db, at, cached=True)

    def check(self, db, at, *, gap=None, cached=False):
        availability = novig_availability(db, at=at)
        direct = read(db, at, live_projection=True)
        focused = read(db, at, focused=True, live_projection=True, pins=[self.offer])
        pages = [direct, snapshot(db, at).select(None, None, None, at=at, novig=availability, **DEFAULT_VIEW)]
        if cached:
            pages.append(self.board.select(None, None, None, at=at, novig=availability, **DEFAULT_VIEW))
        paper = paper_offers(db, game=self.game, at=at, minimum_ev=0, venue="novig", observed=True,
                             require_execution_authority=True)
        reason = {"novig": "native_book_gap", "reference": "reference_source_interrupted"}.get(gap)
        self.assertEqual(paper.rejections, {reason: 1} if gap else {})
        self.assertEqual(len(paper.candidates), int(gap is None))
        for packet in (*pages, focused):
            self.assertEqual(len(packet["positive_offers"]), int(gap is None))
            if packet is not focused:
                self.assertEqual(packet["live_total"], int(gap is None))
            row, = packet["tracked_offers"] if packet is focused else packet["rows"]
            self.assertEqual(row["quote_authority"]["eligible"], gap is None)
            self.assertGreater(stamp(row["quote_authority"]["book_valid_until"]), at)
            self.assertEqual(row["display"]["net_ev"], "2.57%" if gap is None else None)
            if gap == "novig":
                self.assertEqual(row["book_status"], "needs_recheck")
            else:
                self.assertEqual(row["liquidity"]["modeled_fee_usd"], "0.38398")

    async def test_failed_worker_with_no_attempt_time_needs_an_exact_new_book(self):
        at = stamp(AT)
        for progress in (dict(state="failed", reason="dashboard_owner_exited"),
                         dict(state="failed", reason="dashboard_owner_exited",
                              feed_activity=dict(novig=dict(last_accepted_at=(at - timedelta(seconds=10)).isoformat()))),
                         dict(access_gaps={"novig": "venue_discovery_failed"})):
            with self.subTest(progress=progress), self.connect() as db, db.transaction(force_rollback=True):
                self.seed(db)
                gap = at + timedelta(milliseconds=300)
                write_health(db, gap, progress=progress)
                self.check(db, at + timedelta(milliseconds=650), gap="novig", cached=True)
                write_health(db, at + timedelta(milliseconds=700))
                # The worker resumed and SGO rechecked both pairs, but the
                # old venue receipt is still on the wrong side of the gap.
                checked = at + timedelta(milliseconds=800)
                refresh(db, checked, direct=True)
                self.check(db, checked, gap="novig", cached=True)
                received = at + timedelta(seconds=2)
                new = reconfirm(head(db), received)
                self.assertEqual(native_trading.publish(db, {"one": new}, at=received)["published"], 1)
                self.check(db, received)

    async def test_recovered_sportsbook_lane_needs_all_exact_witnesses_after_gap(self):
        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.seed(db)
            original = head(db)
            write_health(db, at + timedelta(milliseconds=500), interrupted=at + timedelta(milliseconds=300))
            self.check(db, at + timedelta(milliseconds=650), gap="reference", cached=True)
            partial = at + timedelta(milliseconds=750)
            refresh(db, partial, direct=True, partial=True)
            self.check(db, partial, gap="reference", cached=True)
            complete = at + timedelta(milliseconds=900)
            refresh(db, complete, direct=True)
            self.check(db, complete)
            self.assertEqual(head(db)["book"], original["book"])
