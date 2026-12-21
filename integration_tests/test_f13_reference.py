"""Exact sportsbook revaluation cannot refresh a Novig execution receipt."""

from datetime import timedelta
from fractions import Fraction as F
import json

from app.collection.sportsgameodds_adapter import parse_page
from app.dashboard.dashboard_snapshot import DEFAULT_VIEW
from app.storage import native_trading
from app.storage.native_trading_sgo_publication import drain_references, line_changes, queue_page
from app.storage.sgo_line_presence import observe
from app.storage.sportsgameodds_reference import prepare_page, upsert_rows
from app.storage.store import stamp
from integration_tests.test_f13_comparison import cached_book, paired_page, read, snapshot
from tests.pregame_fixture import AT, PregameFixture


def head(db):
    return db.execute("""SELECT s.payload FROM native_trading_offer o
        JOIN native_trading_snapshot s ON s.id=o.snapshot_id""").fetchone()["payload"]


def refresh(db, at, *, odds=("-110", "-110"), available=True, line="1.5", direct=False, partial=False):
    data = paired_page()
    for odd in data["data"][0]["odds"].values():
        home = odd["sideID"] == "home"
        odd["byBookmaker"]["fanduel"].update(
            odds=odds[0 if home else 1], spread=("-" if home else "") + line,
            available=available or home, lastUpdatedAt=at.isoformat(),
        )
        odd["byBookmaker"]["draftkings"]["lastUpdatedAt"] = at.isoformat()
        if partial and not home:
            del odd["byBookmaker"]["fanduel"]
    parsed = parse_page(json.dumps(data).encode(), at.isoformat())
    rows = prepare_page(parsed)
    if direct:
        upsert_rows(db, rows)
        return
    changes, replacements = [], set()
    upsert_rows(db, rows, dashboard_changes=changes)
    observe(db, rows, dashboard_quote_ids=replacements)
    routes = [change for change, _ in changes] + line_changes(db, replacements)
    queue_page(db, routes, received_at=at, receipt_sha256=parsed.receipt_sha256)
    return drain_references(db, at=at)


class NovigReferences(PregameFixture):
    def start(self, db, at, *, alternate=False):
        self.ingest(db, paired_page())
        _, book = cached_book(db, at)
        book["_record"]["comparison_source_metadata"]["alternate"] = alternate
        self.assertEqual(native_trading.publish(db, {"offer": book}, at=at)["published"], 1)
        return head(db)

    async def test_direct_unchanged_confirmation_advances_only_the_reference(self):
        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            original = self.start(db, at, alternate=True)
            later = at + timedelta(minutes=16)
            # Three fresh sides cannot renew the absent fourth witness.
            refresh(db, later, direct=True, partial=True)
            self.assertEqual(stamp(head(db)["row"]["reference_checked_at"]), at)
            for packet in (read(db, later), snapshot(db, later).select(None, None, None, **DEFAULT_VIEW)):
                row, = packet["rows"]
                self.assertEqual(packet["live_total"], 0)
                self.assertEqual(row["calculation"]["reason"], "reference_stale")
                self.assertEqual(row["liquidity"]["modeled_fee_usd"], "0.38398")
            later += timedelta(seconds=1)
            refresh(db, later, direct=True)
            confirmed = head(db)
            self.assertEqual(confirmed["book"], original["book"])
            self.assertEqual(confirmed["row"]["reference_as_of"], original["row"]["reference_as_of"])
            self.assertEqual(stamp(confirmed["row"]["reference_checked_at"]), later)
            packet = read(db, later)
            self.assertEqual(packet["live_total"], 1)
            row, = packet["rows"]
            self.assertFalse(row["quote_authority"]["eligible"])

    async def test_queued_exact_pair_changes_after_execution_expiry(self):
        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            original = self.start(db, at)
            later = at + timedelta(seconds=20)
            self.assertEqual(refresh(db, later, odds=("+110", "-120"))["published"], 1)
            revised = head(db)
            self.assertEqual(revised["book"], original["book"])
            self.assertEqual(revised["book_evidence"], original["book_evidence"])
            self.assertNotEqual(revised["row"]["revision"], original["row"]["revision"])
            self.assertEqual(revised["reference"]["book"], "fanduel")
            self.assertEqual({(q["venue"], q["side"], q["line"]) for q in revised["reference"]["required_input_prices"]},
                             {(venue, side, line) for venue in ("fanduel", "draftkings")
                              for side, line in (("home", "-1.5"), ("away", "1.5"))})
            self.assertEqual(F(revised["reference"]["probability"]), F(55, 118))
            self.assertEqual(stamp(revised["row"]["reference_checked_at"]), later)
            self.assertEqual(revised["row"]["reference_as_of"], original["row"]["reference_as_of"])
            for packet in (read(db, later), snapshot(db, later).select(None, None, None, **DEFAULT_VIEW)):
                row, = packet["rows"]
                self.assertEqual(row["revision"], revised["row"]["revision"])
                self.assertEqual(row["times"]["state_changed_at"], original["row"]["times"]["state_changed_at"])
                self.assertEqual(packet["live_total"], 1)
                self.assertEqual(row["display"], dict(posted_odds="+108", fair_odds="+115", net_ev="-4.39%"))
                self.assertEqual(F(row["calculation"]["net_ev_ratio"]), F(55, 118) * F("51.28") / F("24.99838") - 1)
                self.assertEqual(row["liquidity"]["modeled_fee_usd"], "0.38398")
                self.assertFalse(row["quote_authority"]["eligible"])
                self.assertEqual(stamp(row["quote_authority"]["book_valid_until"]), at + timedelta(seconds=1))

            for change in (dict(available=False), dict(line="2.5")):
                later += timedelta(seconds=1)
                self.assertEqual(refresh(db, later, **change)["published"], 1)
                self.assertIsNone(head(db)["reference"])
                for packet in (read(db, later), snapshot(db, later).select(None, None, None, **DEFAULT_VIEW)):
                    row, = packet["rows"]
                    self.assertEqual(packet["live_total"], 0)
                    self.assertEqual(row["display"], dict(posted_odds="+108", fair_odds=None, net_ev=None))
                    self.assertEqual(row["calculation"]["reason"], "reference_two_trusted_books_required")
                    self.assertEqual(row["liquidity"]["intended_stake_usd"], "25")
                    self.assertEqual(row["liquidity"]["modeled_fee_usd"], "0.38398")
                later += timedelta(seconds=1)
                self.assertEqual(refresh(db, later)["published"], 1)
                self.assertEqual(read(db, later)["live_total"], 1)
                self.assertEqual(head(db)["book"], original["book"])

            for previous in (original, revised):
                retained = db.execute("SELECT payload FROM native_trading_snapshot WHERE id=%s",
                                      (previous["row"]["revision"],)).fetchone()
                self.assertEqual(retained["payload"], previous)
