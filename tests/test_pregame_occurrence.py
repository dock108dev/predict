from datetime import timedelta

import pytest

from app.collection.native_trading_identity import native_event, team_evidence
from app.storage.native_trading_schedule import occurrence_groups, schedule_matches
from app.storage.store import stamp

AT = stamp("2026-12-18T18:49:00Z")
START = stamp("2026-12-18T21:30:00Z")


@pytest.mark.parametrize("league,label,typed,expected", [
    ("NCAAF", "C.I.N.", "CINCINNATI_NCAAF", "NCAAF:NCAA140"),
    ("NCAAF", "Cincinnati Bearcats", None, "NCAAF:NCAA140"),
    ("NCAAF", "Alabama Crimson Tide", None, "NCAAF:ALA"),
    ("NCAAF", "Alabama State", None, "NCAAF:NCAA7"),
    ("NCAAF", "Alabama A&M", None, "NCAAF:AAMU"),
    ("NCAAB", "CSU", "COLORADO_STATE_NCAAB", "NCAAB:M:D1:NCAA156"),
    ("NCAAB", "CSU", None, None),
    ("NCAAB", "Charleston Southern Buccaneers", None, "NCAAB:M:D1:NCAA48"),
    ("NCAAB", "Nevada Wolf Pack", None, "NCAAB:M:D1:NCAA466"),
    ("NCAAB", "UNLV", None, "NCAAB:M:D1:NCAA465"),
    ("NCAAB", "Loyola", None, None),
    ("NCAAB", "Loyola (IL)", None, "NCAAB:M:D1:NCAA371"),
    ("NCAAB", "Loyola (MD)", None, "NCAAB:M:D1:NCAA369"),
    ("NCAAB", "Loyola Marymount", None, "NCAAB:M:D1:NCAA370"),
    ("NCAAB", "FAU", "FLORIDA_ATLANTIC_NCAAB", "NCAAB:M:D1:NCAA229"),
    ("NFL", "CIN", None, "NFL:CIN"),
    ("MLB", "CIN", None, "MLB:CIN"),
    ("NBA", "BOS", None, "NBA:BOS"),
    ("NHL", "BOS", None, "NHL:BOS"),
])
def test_scoped_team_labels(league, label, typed, expected):
    result = team_evidence(label, typed, league, "sportsgameodds", START)
    assert result["canonical"] == expected
    assert result["label"] == label and result["typed_id"] == typed


def member(provider, identity, *, minute=0, roles=("NBA:BOS", "NBA:NYK"), league="NBA", game_number=None):
    kickoff = START + timedelta(minutes=minute)
    event = native_event(provider, identity, league, kickoff, dict(zip(("home","away"), roles)),
                         dict(home="Home", away="Away"), proof={}, game_number=game_number)
    return dict(provider=provider, source_id=identity,
                event_id=identity if provider == "sportsgameodds" else provider + ":" + identity,
                kickoff=kickoff, league=league, facts=event, has_offers=provider != "sportsgameodds")


def group(*members):
    return occurrence_groups(None, list(members), at=AT)


def test_occurrence_controls_keep_exact_start_roles_and_competing_anchors():
    base = member("sportsgameodds", "anchor")
    exact = member("kalshi", "same")
    assert len(group(base, exact)) == 1
    assert len(group(base, member("kalshi", "swapped", roles=("NBA:NYK", "NBA:BOS")))) == 2
    assert len(group(base, member("kalshi", "missing", roles=("NBA:BOS", "kalshi:team:unknown")))) == 2
    conflict = member("kalshi", "conflict")
    conflict["facts"]["schedule_conflict"] = {"reason":"fixture"}
    assert len(group(base, conflict)) == 2
    assert len(group(base, exact, member("sportsgameodds", "other-anchor"))) == 3
    assert len(group(base, exact, member("kalshi", "same", minute=17))) == 2
    assert len(group(base, member("kalshi", "earlier", minute=-15))) == 1
    assert len(group(base, member("kalshi", "earlier", minute=-16))) == 2
    assert len(group(member("sportsgameodds", "baseball", league="MLB", roles=("MLB:BOS","MLB:NYY"),game_number=1),
                     member("kalshi", "game2", league="MLB", roles=("MLB:BOS","MLB:NYY"),game_number=2))) == 2


def test_verified_abbreviation_search_preserves_exact_member():
    kickoff = START.isoformat()
    proof = team_evidence("Alabama", "CINCINNATI_NCAAF", "NCAAF", "sportsgameodds", kickoff)
    assert proof["status"] == "conflicting"
    reviewed = team_evidence("CIN", None, "NCAAF", "sportsgameodds", "2027-10-01T21:30:00Z")
    assert reviewed["canonical"] is None
    sgo = member("sportsgameodds", "a", league="NCAAF", roles=("NCAAF:ALA", "NCAAF:NCAA140"))
    source = member("kalshi", "b", league="NCAAF", roles=("NCAAF:ALA", "NCAAF:NCAA140"))
    result, = group(sgo, source)
    assert schedule_matches(result, "c.i.n. @ ALA")
    assert schedule_matches(result, "Cincinnati Bearcats vs Alabama Crimson Tide")
    assert not schedule_matches(result, "Alabama at Cincinnati")
    assert {m["event_id"] for m in result["members"]} == {"a","kalshi:b"}
