"""Retained December 18 roles and prices with explicit replay book inputs."""

from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
from unittest.mock import patch

from app.collection.native_trading_identity import expected
from app.storage import native_trading
from app.storage.current_rows import contract_id
from app.storage.store import stamp
from tests.test_liquidity_execution import admitted

FIXTURE = json.loads(Path(__file__).with_name("fixtures").joinpath("pregame-occurrence-20261218.json").read_text())
CINCINNATI, COLORADO_STATE, PIEDMONT, LOYOLA = FIXTURE["events"]
CLOCK = stamp(FIXTURE["clock"])
CINCINNATI_NATIVE = "novig:01a2511d-626e-78a1-90ee-d41e39f3e42a"
COLLEGE_NAMES = {
    CINCINNATI: ("CIN", "ALA"),
    COLORADO_STATE: ("CSU", "NEV"),
    LOYOLA: ("Loyola (IL)", "FAU"),
}


def schedule(received_at, *, short=False):
    shift = received_at - CLOCK
    events = {}
    for eid, frame in FIXTURE["frames"].items():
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
    for entry in FIXTURE["reference"]:
        f = entry["facts"]
        odds = events[f["event_id"]]["odds"]
        family = {"moneyline": "ml", "spread": "sp", "total": "ou"}[f["market"]]
        scope = "all" if family == "ou" else f["side"]
        odd = odds.setdefault(f["odd_id"], dict(oddID=f["odd_id"], opposingOddID=f["opposing_odd_id"],
                                                periodID="game", statID="points", statEntityID=scope,
                                                betTypeID=family, sideID=f["side"], byBookmaker={}))
        price = dict(available=True, odds=f["price_american"],
                     lastUpdatedAt=(stamp(f["source_at"]) + shift).isoformat())
        if f["line"] is not None:
            price["spread" if family == "sp" else "overUnder"] = f["line"]
        odd["byBookmaker"][f["venue"]] = price
    return dict(success=True, data=list(events.values()))


def observations(at):
    shift = at - CLOCK
    books = {}
    for head in FIXTURE["offers"]:
        row = deepcopy(head["record"])
        row["event"]["scheduled_start"] = (stamp(row["event"]["scheduled_start"]) + shift).isoformat()
        source = row["quote"]["source"]
        family = row["market_identity"]["family"]
        line = row["selection"]["signed_line"]
        price = head["replay_probability"]
        depth = [(price, "200000")] if price else []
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


def seed(db, ingest, *, at=CLOCK, short=False, with_offers=True):
    with patch("tests.pregame_fixture.AT", at.isoformat()):
        ingest(db, schedule(at, short=short))
    if with_offers:
        result = native_trading.publish(db, observations(at), at=at)
        if result["published"] != len(FIXTURE["offers"]):
            raise AssertionError(result)
