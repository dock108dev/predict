"""Retained December 18 roles and prices with explicit replay book inputs."""

from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
from unittest.mock import patch

from app.collection.native_trading_identity import expected
from app.storage import native_trading, sgo_native_catalog
from app.storage.current_rows import contract_id
from app.storage.store import stamp
from tests.test_liquidity_execution import admitted

FIXTURE = json.loads(Path(__file__).with_name("fixtures").joinpath("pregame-occurrence-20261218.json").read_text())
SCREEN_FIXTURE = json.loads(Path(__file__).with_name("fixtures").joinpath(
    "pregame-occurrence-screen-splits-20261218.json").read_text())
NEW_HAVEN, BINGHAMTON = SCREEN_FIXTURE["events"]
CINCINNATI, COLORADO_STATE, PIEDMONT, LOYOLA = FIXTURE["events"]
CLOCK = stamp(FIXTURE["clock"])
SCREEN_CLOCK = stamp(SCREEN_FIXTURE["clock"])
CINCINNATI_NATIVE = "novig:01a2511d-626e-78a1-90ee-d41e39f3e42a"
COLLEGE_NAMES = {
    CINCINNATI: ("CIN", "ALA"),
    COLORADO_STATE: ("CSU", "NEV"),
    LOYOLA: ("Loyola (IL)", "FAU"),
}


def schedule(received_at, *, short=False, fixture=FIXTURE, refresh_reference=False):
    shift = received_at - stamp(fixture["clock"])
    events = {}
    for eid, frame in fixture["frames"].items():
        context = frame["event_context"]
        teams = {role: {"teamID": row["id"], "names": {"long": row["name"]}}
                 for role, row in context["teams"].items()}
        if short and eid in COLLEGE_NAMES:
            for role, name in zip(("away", "home"), COLLEGE_NAMES[eid], strict=True):
                teams[role]["names"]["long"] = name
        links = {
            book: "https://" + f["host"] + f["path"]
            for book, f in context.get("bookmaker_event_links", {}).items()
        }
        events[eid] = dict(eventID=eid, leagueID=context["league"], teams=teams,
                           status=dict(startsAt=(stamp(frame["starts_at"]) + shift).isoformat(),
                                       started=False, live=False),
                           odds={}, links={"bookmakers": links})
    for entry in fixture["reference"]:
        f = entry["facts"]
        odds = events[f["event_id"]]["odds"]
        family = {"moneyline": "ml", "spread": "sp", "total": "ou"}[f["market"]]
        scope = "all" if family == "ou" else f["side"]
        odd = odds.setdefault(f["odd_id"], dict(oddID=f["odd_id"], opposingOddID=f["opposing_odd_id"],
                                                periodID="game", statID="points", statEntityID=scope,
                                                betTypeID=family, sideID=f["side"], byBookmaker={}))
        source_at = received_at - timedelta(seconds=3) if refresh_reference else stamp(f["source_at"]) + shift
        price = dict(available=True, odds=f["price_american"], lastUpdatedAt=source_at.isoformat())
        if f["line"] is not None:
            price["spread" if family == "sp" else "overUnder"] = f["line"]
        odd["byBookmaker"][f["venue"]] = price
    return dict(success=True, data=list(events.values()))


def observations(at, *, fixture=FIXTURE):
    shift = at - stamp(fixture["clock"])
    books = {}
    for head in fixture["offers"]:
        row = deepcopy(head["record"])
        row["event"]["scheduled_start"] = (stamp(row["event"]["scheduled_start"]) + shift).isoformat()
        source = row["quote"]["source"]
        family = row["market_identity"]["family"]
        line = row["selection"]["signed_line"]
        price = head["replay_probability"]
        depth = [(price, head.get("replay_quantity", "200000"))] if price else []
        book = admitted(*depth, league=row["event"]["competition"], family=family, side=head["side"], line=line)
        book.update(event_id=source["native_event_id"], market_id=source["native_market_id"],
                    outcome_id=source["native_outcome_id"], venue=row["quote"]["venue"],
                    opposite_outcome_id=head["opposite_outcome_id"], native_side=source["native_side"],
                    source_at=(at - timedelta(seconds=2)).isoformat(), received_at=at.isoformat(),
                    valid_until=(at + timedelta(minutes=3)).isoformat(), _record=row)
        book["contract"].update(expected(row))
        assert head["offer_id"] == contract_id(row)
        books[head["offer_id"]] = book
    return books


def seed(db, ingest, *, at=CLOCK, short=False, with_offers=True, fixture=FIXTURE, refresh_reference=False):
    with patch("tests.pregame_fixture.AT", at.isoformat()):
        ingest(db, schedule(at, short=short, fixture=fixture, refresh_reference=refresh_reference))
    if with_offers:
        result = native_trading.publish(db, observations(at, fixture=fixture), at=at)
        if result["published"] != len(fixture["offers"]):
            raise AssertionError(result)


def screen_catalogs(at):
    shift = at - SCREEN_CLOCK
    catalogs = deepcopy(SCREEN_FIXTURE["catalogs"])
    for witness in catalogs.values():
        witness["event"]["startsTs"] += round(shift.total_seconds() * 1000)
        for key in ("observed_at", "expires_at"):
            witness[key] = (stamp(witness[key]) + shift).isoformat()
    return catalogs


def write_screen_catalogs(db, at):
    for event_id, witness in screen_catalogs(at).items():
        sgo_native_catalog.write(db, event_id, witness)


def seed_screen(db, ingest, *, at):
    def admitted_schedule(db, data):
        return ingest(db, data, lifecycle=True)

    seed(db, admitted_schedule, at=at, fixture=SCREEN_FIXTURE, refresh_reference=True)
