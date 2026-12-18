from copy import deepcopy
from datetime import timedelta
from unittest import skipUnless

from psycopg.types.json import Jsonb

from app.collection.native_trading_identity import expected
from app.dashboard.data_upcoming import read
from app.storage.current_rows import contract_id
from app.storage.store import stamp
from app.storage import native_trading, native_trading_sgo_publication as publication, sgo_native_catalog
from tests.latest_board_fixture import SOCKET
from tests.pregame_fixture import PregameFixture
from tests.pregame_occurrence_replay import (
    BINGHAMTON, CINCINNATI, CINCINNATI_NATIVE, CLOCK, COLORADO_STATE, FIXTURE, LOYOLA, NEW_HAVEN,
    PIEDMONT, SCREEN_CLOCK, SCREEN_FIXTURE, observations, screen_catalogs, seed, seed_screen,
)


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class PregameOccurrenceSQL(PregameFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        with self.connect() as db:
            db.execute("""TRUNCATE native_trading_book_summary,native_trading_offer,
                native_trading_snapshot,native_trading_sgo_game,native_trading_identity_pending""")

    async def test_catalog_clock_correction_republishes_without_repricing_screen_splits(self):
        at = SCREEN_CLOCK
        catalogs = screen_catalogs(at)
        witness = catalogs[NEW_HAVEN]
        event_id = witness["event"]["eventId"]
        later_start = stamp(SCREEN_FIXTURE["frames"][NEW_HAVEN]["starts_at"])
        earlier_start = later_start - timedelta(minutes=1)
        earlier_offer = next(item["offer_id"] for item in SCREEN_FIXTURE["offers"]
                             if item["record"]["event"]["id"] == event_id and item["replay_probability"])
        earlier_catalog = dict(witness,
                               event=dict(witness["event"], startsTs=witness["event"]["startsTs"] + 60_000),
                               observed_at=(stamp(witness["observed_at"]) - timedelta(minutes=1)).isoformat(),
                               expires_at=(stamp(witness["expires_at"]) - timedelta(minutes=1)).isoformat())

        def published(db):
            return db.execute("""SELECT o.snapshot_id,o.book,o.net_ev,o.game_link,s.payload
                FROM native_trading_offer o JOIN native_trading_snapshot s ON s.id=o.snapshot_id
                WHERE o.id=%s""", (earlier_offer,)).fetchone()

        with self.connect() as db:
            sgo_native_catalog.write(db, BINGHAMTON, catalogs[BINGHAMTON])
            sgo_native_catalog.write(db, NEW_HAVEN, earlier_catalog)
            seed_screen(db, self.ingest, at=at)
            before = published(db)
            assert before["game_link"]["status"] == "unresolved" and before["net_ev"] is None
            db.execute("DELETE FROM native_trading_identity_pending")
        assert read(self.connect, {"sport":"NCAAB"}, at=at)["total"] == 3

        with self.connect() as db:
            quotes = db.execute("SELECT id,revision FROM sgo_quote_revision ORDER BY id,revision").fetchall()
            sgo_native_catalog.write(db, NEW_HAVEN, witness)
            result = publication.drain_identity(db, at=at)
            assert result["published"] >= 1, result
            after = published(db)
            assert after["book"] == before["book"] and after["snapshot_id"] != before["snapshot_id"]
            assert after["game_link"]["native_start"] == earlier_start.isoformat()
            assert after["game_link"]["sgo_start"] == later_start.isoformat()
            assert after["payload"]["reference"]["event_id"] == NEW_HAVEN and after["net_ev"] is not None
            assert db.execute("SELECT id,revision FROM sgo_quote_revision ORDER BY id,revision").fetchall() == quotes
            repeated = dict(witness, observed_at=(stamp(witness["observed_at"]) + timedelta(seconds=1)).isoformat())
            sgo_native_catalog.write(db, NEW_HAVEN, repeated)
            assert publication.drain_identity(db, at=at) is None
            assert published(db)["snapshot_id"] == after["snapshot_id"]

        packet = read(self.connect, {"sport":"NCAAB"}, at=at)
        assert [g["id"] for g in packet["rows"]] == [BINGHAMTON, NEW_HAVEN]
        assert packet["provider_requests"] == packet["scheduled_calculations"] == 0
        for game_id, searches in ((BINGHAMTON, ("BING @ NIAG", "Binghamton Bearcats at Niagara")),
                                  (NEW_HAVEN, ("NHVN vs. STBK", "New Haven Chargers at Stony Brook Seawolves"))):
            for search in searches:
                assert [g["id"] for g in read(self.connect, {"search":search}, at=at)["rows"]] == [game_id]

        for start in (earlier_start, later_start):
            game, = read(self.connect, {"event":"novig:" + event_id, "start":start.isoformat()}, at=at)["rows"]
            assert game["id"] == NEW_HAVEN
            assert {stamp(m["start"]) for m in game["members"] if m["event_id"] == event_id} == {
                earlier_start, later_start}
            lines = [line for market in game["markets"].values() for slot in ("main", "alternates")
                     for line in market[slot]]
            novig, = [line for line in lines if line["book"] == "novig"]
            assert (novig["offer_id"], stamp(novig["source_start"]), novig["revision"], novig["american"]) == (
                earlier_offer, earlier_start, after["snapshot_id"], -1329)
            kalshi, = [line for line in game["markets"]["moneyline"]["main"] if line["book"] == "kalshi"]
            assert kalshi["american"] == 1150 and kalshi["ev"] is None

    async def test_retained_incidents_keep_exact_selected_offers_and_sources(self):
        with self.connect() as db:
            seed(db, self.ingest)
        for league, eid, searches in (
            ("NCAAF", CINCINNATI, ("CIN at ALA", "Cincinnati at Alabama", "cincinnati bearcats @ alabama crimson tide")),
            ("NCAAB", COLORADO_STATE, ("CSU @ NEV", "Colorado State at Nevada", "Colorado State Rams vs. Nevada Wolf Pack")),
            ("NCAAB", LOYOLA, ("Loyola (IL) at FAU", "Loyola Chicago at Florida Atlantic Owls")),
        ):
            listed = read(self.connect, {"sport":league}, at=CLOCK)
            assert sum(game["id"] == eid for game in listed["rows"]) == 1
            for search in searches:
                result = read(self.connect, {"sport":league,"search":search}, at=CLOCK)
                assert [game["id"] for game in result["rows"]] == [eid]
                assert result["provider_requests"] == result["scheduled_calculations"] == 0
        cincinnati = read(self.connect, {"event":CINCINNATI_NATIVE}, at=CLOCK)["rows"][0]
        assert cincinnati["id"] == CINCINNATI and len(cincinnati["members"]) == 6
        assert cincinnati["source_event_id"] == CINCINNATI
        colorado = read(self.connect, {"event":COLORADO_STATE}, at=CLOCK)["rows"][0]
        assert len(colorado["members"]) == 2
        for game in (cincinnati, colorado):
            lines = {line["offer_id"]: line for market in game["markets"].values()
                     for line in (*market["main"], *market["alternates"])}
            for item in FIXTURE["offers"]:
                if item["offer_id"] not in lines:
                    continue
                line = lines[item["offer_id"]]
                assert line["side"] == item["side"]
                assert line["line"] == item["record"]["selection"]["signed_line"]
                assert line["american"] == item["observed_american"]
        assert any(line["side"] == "away" and line["line"] == "9/2" and line["american"] == 106
                   for category in ("main","alternates") for line in colorado["markets"]["spread"][category])
        source_only = read(self.connect, {"event":PIEDMONT}, at=CLOCK)["rows"][0]
        assert len(source_only["members"]) == 1
        assert any(market["references"] for market in source_only["markets"].values())

    async def test_same_native_id_at_two_starts_cannot_cross_attach_prices(self):
        earlier = next(value for value in observations(CLOCK).values()
                       if value["event_id"] == CINCINNATI_NATIVE.split(":",1)[1])
        first = stamp(earlier["_record"]["event"]["scheduled_start"])
        second = first + timedelta(minutes=20)
        later = deepcopy(earlier)
        source = later["_record"]["quote"]["source"]
        source.update(native_market_id="second-game-line", native_outcome_id="second-game-outcome")
        later.update(market_id=source["native_market_id"], outcome_id=source["native_outcome_id"],
                     opposite_outcome_id="second-game-opposite", levels=[dict(price=".2",quantity="200000")])
        later["_record"]["event"]["scheduled_start"] = second.isoformat()
        later["contract"].update(expected(later["_record"]))
        with self.connect() as db:
            seed(db, self.ingest)
            assert native_trading.publish(db, {"later":later}, at=CLOCK)["published"] == 1
            row = db.execute("SELECT game_link FROM native_trading_offer WHERE id=%s",
                             (contract_id(later["_record"]),)).fetchone()
            assert row["game_link"]["status"] == "unresolved"
        assert read(self.connect, {"event":CINCINNATI_NATIVE}, at=CLOCK)["ambiguous_game"]
        for start, price, book in ((first, 488, earlier), (second, 400, later)):
            detail = read(self.connect, {"event":CINCINNATI_NATIVE,"start":start.isoformat()}, at=CLOCK)
            game, = detail["rows"]
            lines = game["markets"]["moneyline"]
            selection, = [line for line in (*lines["main"], *lines["alternates"]) if line["book"] == "novig"]
            assert selection["offer_id"] == contract_id(book["_record"])
            assert selection["american"] == price

    async def test_identity_queue_reuses_price_clock_and_does_not_repeat_a_publication(self):
        with self.connect() as db:
            seed(db, self.ingest, short=True, with_offers=False)
            accepted = db.execute("SELECT facts FROM current_event WHERE native_event_id=%s",
                                  (CINCINNATI,)).fetchone()["facts"]
            local = "sportsgameodds:NCAAF:" + CINCINNATI + ":away"
            incomplete = dict(accepted, away=local, participants={"Unresolved team":local, "ALA":"NCAAF:ALA"},
                              participant_evidence={key:value for key,value in accepted["participant_evidence"].items()
                                                    if key != "away"})
            db.execute("UPDATE current_event SET facts=%s WHERE native_event_id=%s",
                       (Jsonb(incomplete), CINCINNATI))
            books = observations(CLOCK)
            source = next(key for key,value in books.items()
                          if value["event_id"] == CINCINNATI_NATIVE.split(":",1)[1])
            assert native_trading.publish(db, {source:books[source]}, at=CLOCK)["published"] == 1
            before = db.execute("SELECT snapshot_id,book,net_ev FROM native_trading_offer WHERE id=%s",(source,)).fetchone()
            assert before["net_ev"] is None
            quotes = db.execute("SELECT id,revision FROM sgo_quote_revision ORDER BY id,revision").fetchall()
            # Make the independent role available without a native or SGO quote.
            db.execute("UPDATE current_event SET facts=%s WHERE native_event_id=%s",
                       (Jsonb(accepted), CINCINNATI))
            db.execute("DELETE FROM native_trading_identity_pending WHERE event_id<>%s",(CINCINNATI,))
        with self.connect() as db:
            at = CLOCK + timedelta(seconds=1)
            result = publication.drain_identity(db, at=at)
            assert result["published"] == 1
            after = db.execute("""SELECT o.snapshot_id,o.book,o.net_ev,o.game_link,s.payload
                FROM native_trading_offer o JOIN native_trading_snapshot s ON s.id=o.snapshot_id
                WHERE o.id=%s""",(source,)).fetchone()
            assert after["game_link"]["sgo_event_id"] == CINCINNATI
            assert after["book"] == before["book"]
            assert after["snapshot_id"] != before["snapshot_id"]
            assert after["payload"]["reference"]["event_id"] == CINCINNATI
            assert after["net_ev"] is not None
            assert db.execute("SELECT id,revision FROM sgo_quote_revision ORDER BY id,revision").fetchall() == quotes
            assert publication.drain_identity(db, at=at) is None
            publication.queue_identity(db,CINCINNATI,kind="schedule_identity",observed_at=at,revision="confirmation")
            assert publication.drain_identity(db, at=at)["published"] == 0
            assert db.execute("SELECT count(*) n FROM native_trading_snapshot WHERE offer_id=%s",(source,)).fetchone()["n"] == 2
            # A corrected role contradicts the typed Novig event. Re-evaluate
            # without changing its held price or prior snapshot.
            db.execute("""UPDATE current_event SET facts = facts || %s WHERE native_event_id=%s""",
                       (Jsonb(dict(schedule_conflict={"reason":"controlled_conflict"})), CINCINNATI))
            publication.queue_identity(db,CINCINNATI,kind="schedule_identity",observed_at=at,revision="conflict")
            result = publication.drain_identity(db, at=at)
            assert result["published"] == 1
            invalid = db.execute("SELECT book,net_ev FROM native_trading_offer WHERE id=%s",(source,)).fetchone()
            assert invalid == {"book":before["book"],"net_ev":None}
