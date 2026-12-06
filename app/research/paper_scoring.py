"""Bind retained results to saved paper occurrences and score the stored selection."""

from fractions import Fraction
import json

from app.collection import original_receipts
from app.collection.sgo_nhl_scoring import BASIS as NHL_SCORE_BASIS, nhl_scoring
from app.storage.store import stamp
from . import records


SPORT_SCORING = {
    "NCAAB": "full-game points including overtime",
    "NBA": "full-game points including overtime",
    "NCAAF": "full-game points including overtime",
    "NFL": "full-game points including overtime",
    "MLB": "full-game runs including extra innings",
    "NHL": "the full-game winner including a shootout",
}

EXCEPTION = frozenset(("cancelled", "postponed", "removed"))

SGO = "sportsgameodds"

SGO_ORIGINAL = "/api/research/workspace/result-evidence"

NHL_LINE_FAMILIES = frozenset(("spread", "total"))

def scores_for_teams(teams):
    result = {}
    for team in teams:
        identity, score = team.get("canonical_id"), team.get("score")
        if not identity or score is None or isinstance(score, bool) or identity in result:
            return {}
        try:
            value = Fraction(score)
        except (TypeError, ValueError, ZeroDivisionError):
            return {}
        if value.denominator != 1 or value < 0:
            return {}
        result[identity] = int(value)
    return result if len(result) == 2 else {}


def clock_match(left, right):
    return bool(left and right and stamp(left) == stamp(right))

def sgo_evidence(game, known, roles, identity, data, recorded_at, url=None):
    source = data.get("source_result") or {}
    if (source.get("source"), source.get("event_id"), source.get("league")) != (
            SGO, known["source_event_id"], known["league"]):
        return None
    if not source.get("receipt_sha256") or not clock_match(source.get("starts_at"), known["starts_at"]):
        return None
    if game.get("schedule_id") and data.get("schedule_id") and game["schedule_id"] != data["schedule_id"]:
        return None
    reason = source.get("reason")
    observed_at = data.get("observed_at") or source.get("received_at")
    if not observed_at or (reason != "sporting_result_cancelled"
                           and stamp(observed_at) < stamp(known["starts_at"])):
        return None
    same_orientation = all(source.get(role) == known.get(role) for role in ("home", "away"))
    if not same_orientation and reason != "sporting_result_canonical_role_mapping_changed":
        return None
    state = ("conflicting" if reason and ("conflict" in reason or "role_mapping" in reason)
             else "cancelled" if reason == "sporting_result_cancelled"
             else "final" if data.get("final") and data.get("result") == "completed"
             else "unresolved")
    scores = scores_for_teams([dict(canonical_id=roles.get(role), score=data.get(role + "_score"))
                      for role in ("home", "away")]) if state == "final" else {}
    return dict(id=identity, source=SGO, source_game_id=source["event_id"], state=state, scores=scores,
                observed_at=observed_at,
                recorded_at=recorded_at, published_at=data.get("published_at"),
                receipt_sha256=source["receipt_sha256"], url=url)

def original_events(digest):
    body = original_receipts.read_by_digest(digest)
    if body is None:
        return ()
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError):
        return ()
    events = payload.get("data") if isinstance(payload, dict) else None
    return tuple(event for event in events if isinstance(event, dict)) if isinstance(events, list) else ()

def nhl_result_scoring(known, result, source, originals):
    roles = ("home", "away")
    final_scores = {role: result["scores"].get(known[role]) for role in roles}
    source = source.get("source_result") or {}
    stored = source.get("nhl_scoring")
    if (isinstance(stored, dict) and stored.get("basis") == NHL_SCORE_BASIS and
            stored.get("scores") == final_scores and stored.get("decision") in ("regulation", "overtime", "shootout")):
        return stored
    event_id = result["source_game_id"]
    events = [event for event in originals(result["receipt_sha256"]) if event.get("eventID") == event_id]
    if len(events) != 1:
        return None
    return nhl_scoring(events[0], event_id=event_id, starts_at=known["starts_at"],
        team_ids={role: source.get(f"{role}_provider_id") for role in roles},
        final_scores=final_scores)

def native_game(known, occurrence):
    provider = (occurrence or {}).get("provider_evidence") or {}
    teams = {team["role"]: team for team in provider.get("teams", ())}
    roles, names = {}, {}
    away, separator, home = known.get("title", "").partition(" at ")
    labels = dict(away=away, home=home) if separator else {}
    for role in ("home", "away"):
        team = teams.get(role, {})
        if (team.get("original_canonical_id") or team.get("canonical_id")) == known.get(role):
            roles[role] = team.get("canonical_id") or known.get(role)
        else:
            roles[role] = known.get(role)
        names[role] = labels.get(role) or team.get("name") or roles[role]
    return roles, names

def game_result(roles, names, evidence, unavailable=None):
    ids = {roles.get("home"), roles.get("away")}
    finals = [item for item in evidence if item["state"] == "final" and set(item["scores"]) == ids]
    scores = finals[0]["scores"] if finals else {}
    state, reason = "pending", "final_not_yet_retained"
    if any(item["state"] == "conflicting" for item in evidence) or any(
            item["scores"] != scores for item in finals[1:]) or (finals and any(
                item["state"] in EXCEPTION for item in evidence)):
        state, reason = "conflicting", "retained_result_evidence_disagrees"
    elif unavailable:
        state, reason = unavailable
    elif any(item["state"] == "final" and item["scores"] and set(item["scores"]) != ids for item in evidence):
        state, reason = "unresolved", "retained_result_participants_disagree"
    elif finals:
        state, reason = "final", "retained_final_score"
    elif evidence:
        state = evidence[0]["state"] if evidence[0]["state"] in EXCEPTION else "unresolved"
        reason = "retained_" + state if state in EXCEPTION else "retained_final_score_or_participant_binding_unavailable"
    result = dict(state=state, reason=reason, home=names.get("home"), away=names.get("away"),
                home_id=roles.get("home"), away_id=roles.get("away"),
                home_score=scores.get(roles.get("home")) if state == "final" else None,
                away_score=scores.get(roles.get("away")) if state == "final" else None,
                overtime_periods=next((item["overtime_periods"] for item in finals
                                      if item.get("overtime_periods") is not None), None),
                observed_at=max((item["observed_at"] for item in evidence if item.get("observed_at")),
                                key=stamp, default=None),
                evidence=evidence)
    if state == "final" and (scoring := finals[0].get("nhl_scoring")):
        result["nhl_scoring"] = scoring
    return result

def score_selection(identity, league, result):
    family, line, side = identity["family"], identity["line"], identity["outcome"]
    basis = SPORT_SCORING[league]
    scores = {role: result[role + "_score"] for role in ("home", "away")}
    if league == "NHL" and family in NHL_LINE_FAMILIES:
        scoring = result.get("nhl_scoring") or {}
        if scoring.get("basis") != NHL_SCORE_BASIS or scoring.get("scores") != scores:
            return None, "shootout_score_basis_unverified", None
        basis = "the official NHL full-game score"
        if scoring["decision"] == "shootout":
            basis += " including one goal for the shootout winner"
    if family == "spread" and side == "away":
        line = str(-Fraction(line))
    winner, reason = records.resolved_side(dict(family=family, period=identity["period"], line=line),
        dict(final=True, result="completed", home_score=scores["home"], away_score=scores["away"]))
    return winner, reason, basis
