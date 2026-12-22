from datetime import timedelta
from json import loads
from pathlib import Path

import pytest

from app.collection.native_trading_identity import link, native_event, team_evidence
from app.comparison.sgo_native_binding import pregame_subject_roles
from app.normalization.mens_d1_membership import load_membership
from app.storage.native_trading_schedule import NEUTRAL_SCHEDULE_REVIEWS, occurrence_groups, schedule_matches
from app.storage.store import stamp
from tests.pregame_occurrence_replay import NEW_HAVEN, SCREEN_CLOCK, SCREEN_FIXTURE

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
    ("NCAAB", "Montana Grizzlies", "MONTANA_NCAAB", "NCAAB:M:D1:NCAA441"),
    ("NCAAB", "Mercyhurst Lakers", "MERCYHURST_LAKERS_NCAAB", "NCAAB:M:D1:NCAA408"),
    ("NCAAB", "Michigan State Spartans", "MICHIGAN_STATE_NCAAB", "NCAAB:M:D1:NCAA416"),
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


@pytest.mark.parametrize("venue,role,label,school,opponent,kickoff", [
    ("kalshi", "home", "Kentucky Wildcats", 334, 590, "2026-12-22T18:00:00Z"),
    ("polymarket_us", "home", "Kentucky Wildcats", 334, 590, "2026-12-22T18:00:00Z"),
    ("kalshi", "away", "Texas Southern Tigers", 699, 574, "2026-12-22T19:00:00Z"),
])
def test_december_22_sgo_aliases_resolve_only_the_exact_ordered_matchup(venue, role, label, school, opponent, kickoff):
    peer = "away" if role == "home" else "home"
    roles = {role: f"NCAAB:M:D1:NCAA{school}", peer: f"NCAAB:M:D1:NCAA{opponent}"}
    labels = {role: label.rsplit(" ", 1)[0], peer: "Sacred Heart" if role == "home" else "Rice"}
    event = native_event(venue, "native", "NCAAB", kickoff, roles, labels, proof={})
    local = f"sportsgameodds:NCAAB:source:{role}"
    source = dict(id="source", competition="NCAAB", scheduled_start=kickoff, participants={label: local},
                  **{role: local, peer: roles[peer]})
    anchor = dict(event=source, canonical_game_id="scheduled")
    matched = link(event, [anchor])
    assert matched["status"] == "matched"
    assert matched["sgo_event_id"] == "source" and matched["roles"] == roles
    proof = matched["evidence"]["college_review"]["sportsgameodds"][role]
    assert proof["method"] == "reviewed_season_alias" and proof["school_evidence"]["sources"]
    assert source[role] == local
    membership = load_membership(stamp(kickoff).date())
    assert membership.lookup(name=label, canonical_id=roles[peer])["reason"] == "participant_identity_disagreement"
    assert link(dict(event, home=roles["away"], away=roles["home"]), [anchor])["status"] == "unresolved"
    later = dict(event, scheduled_start=(stamp(kickoff) + timedelta(hours=1)).isoformat())
    assert link(later, [anchor])["status"] == "unresolved"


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


def test_evening_slate_groups_reviewed_splits_with_original_roles():
    evidence = loads(Path(__file__).with_name("fixtures").joinpath(
        "pregame-occurrence-evening-20261218.json").read_text())
    for source_id, recorded in evidence.items():
        source = recorded["source"]
        start = stamp(source["scheduled_start"])
        sources = [("sportsgameodds", source), *((row["provider"], row) for row in recorded["native"])]
        members = [dict(provider=provider, source_id=row["id"], kickoff=stamp(row["scheduled_start"]),
                        event_id=row["id"] if provider == "sportsgameodds" else f"{provider}:{row['id']}",
                        league=row["competition"], facts=row, has_offers=provider != "sportsgameodds")
                   for provider, row in sources]
        game, = occurrence_groups(None, members, at=start - timedelta(minutes=10))
        assert game["event_id"] == source_id
        assert len(game["members"]) == len(sources)
        kalshi = [m for m in game["members"] if m["provider"] == "kalshi"]
        assert kalshi
        if source_id in NEUTRAL_SCHEDULE_REVIEWS:
            assert " vs " in game["title"]
            assert schedule_matches(game, kalshi[0]["facts"]["title"])
            assert schedule_matches(game, source["title"].replace(" at ", " vs ", 1))
            assert not schedule_matches(game, "Iowa State vs Iowa State")
            for venue_member in kalshi:
                assert venue_member["membership"] == "reviewed_neutral_schedule"
                assert venue_member["roles"]["home"] == source["away"]
                assert link(venue_member["facts"], [dict(event=source, canonical_game_id=source_id)])["status"] == "unresolved"
            unrelated = dict(kalshi[0], facts=dict(kalshi[0]["facts"], occurrence_id="unreviewed"))
            assert len(occurrence_groups(None, [members[0], unrelated], at=start - timedelta(minutes=10))) == 2
            wrong_proof = dict(kalshi[0]["facts"]["native_role_evidence"])
            wrong_proof["schedule"] = dict(wrong_proof["schedule"], milestone="unreviewed")
            unrelated = dict(kalshi[0], facts=dict(kalshi[0]["facts"], native_role_evidence=wrong_proof))
            assert len(occurrence_groups(None, [members[0], unrelated], at=start - timedelta(minutes=10))) == 2
        else:
            assert all(m["membership"] == "unique_exact_schedule_and_both_roles" for m in kalshi)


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


def test_novig_clock_witness_rejects_other_starts_roles_and_cutoff():
    fixture = SCREEN_FIXTURE
    witness = dict(fixture["catalogs"][NEW_HAVEN], revision="retained-catalog")
    source_start = stamp(fixture["frames"][NEW_HAVEN]["starts_at"])
    catalog_start = source_start - timedelta(minutes=1)
    native_id = witness["event"]["eventId"]
    native = next(o["record"]["event"] for o in fixture["offers"]
                  if o["record"]["event"]["id"] == native_id and o["replay_probability"])
    source = dict(member("sportsgameodds", NEW_HAVEN, league="NCAAB",
                         roles=("NCAAB:M:D1:NCAA683", "NCAAB:M:D1:NCAA470"))["facts"],
                  scheduled_start=source_start.isoformat(), shared_provider_ids={"novig_event":native_id})
    proof = pregame_subject_roles(source, witness, at=SCREEN_CLOCK)
    assert stamp(proof["catalog_start"]) == catalog_start
    anchor = dict(event=source, canonical_game_id=NEW_HAVEN, novig_subject_roles=proof)
    assert link(native, [anchor])["method"] == "typed_source_event_and_retained_subject_roles"
    corrected_roles = dict(native, home=source["home"], away=source["away"])
    other_start = dict(corrected_roles, scheduled_start=(catalog_start - timedelta(minutes=1)).isoformat())
    assert link(other_start, [anchor], for_timing=True)["status"] == "unresolved"
    roles = dict(native["native_role_evidence"], subjects={"away":proof["subjects"]["home"],
                                                         "home":proof["subjects"]["away"]})
    conflict = dict(corrected_roles, native_role_evidence=roles)
    assert link(conflict, [anchor], for_timing=True)["status"] == "unresolved"
    assert link(dict(conflict, scheduled_start=source_start.isoformat()), [anchor])["status"] == "unresolved"
    beyond_window = dict(witness, event=dict(witness["event"], startsTs=witness["event"]["startsTs"] - 900_000))
    assert pregame_subject_roles(source, beyond_window, at=SCREEN_CLOCK) is None
    baseball = dict(source, competition="MLB")
    assert pregame_subject_roles(baseball, dict(witness, event=dict(witness["event"], league="MLB")), at=SCREEN_CLOCK) is None
    assert pregame_subject_roles(dict(source, replacement_game_id="replacement"), witness, at=SCREEN_CLOCK) is None
    assert pregame_subject_roles(source, witness, at=catalog_start) is None
