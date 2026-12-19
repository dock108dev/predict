"""Shared schedule membership with exact provider event and start witnesses."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from functools import lru_cache
import re

from app.normalization.names import name_key
from app.normalization.pregame_team_reviews import team_aliases
from .pregame_clock import KICKOFF_TOLERANCE
from .sgo_schedule_review import canonical_roles
from .store import stamp

SIDES = ("away", "home")
MATCHUP = re.compile(r"\s+(?:at|vs\.?|versus|v\.?)\s+|\s*@\s+", re.IGNORECASE)

# School schedules verify the neutral site and exact matchup. Kalshi's
# milestone establishes the source occurrence across its family event IDs.
NEUTRAL_SCHEDULE_REVIEWS = {
    "3eGHSFiRaaQLcTh5Vt13": (
        "KXNCAAMBGAME-26DEC18MOSUISU", "2026-12-19T02:30:00Z",
        "9dc84d78-24e2-55aa-9387-4ef69d321eab",
        {"away": "NCAAB:M:D1:NCAA311", "home": "NCAAB:M:D1:NCAA669"},
        "https://cyclones.com/news/2026/12/17/mens-basketball-primer-iowa-state-vs-missouri-state",
    ),
    "HNr7xn2XfBLE5GRNZdWN": (
        "KXNCAAMBGAME-26DEC19TOWSGMU", "2026-12-19T20:30:00Z",
        "cac985ed-4200-5ba5-8865-c68cd982be83",
        {"away": "NCAAB:M:D1:NCAA248", "home": "NCAAB:M:D1:NCAA711"},
        "https://gomason.com/news/2026/8/24/mens-basketball-patriots-to-take-on-towson-december-19-in-the-charm-city.aspx",
    ),
    "3QuYwrBosGBDCnyu8Aqo": (
        "KXNCAAMBGAME-26DEC19MSUGONZ", "2026-12-19T22:00:00Z",
        "2c94437f-46eb-5223-a7c8-f611c590ba50",
        {"away": "NCAAB:M:D1:NCAA260", "home": "NCAAB:M:D1:NCAA416"},
        "https://msuspartans.com/news/2026/12/18/mens-basketball-no-4-michigan-state-plays-gonzaga-on-saturday-in-the-acrisure-classic-in-palm-springs",
    ),
    "slfq0mFPSeF9CK5BeQ5c": (
        "KXNCAAMBGAME-26DEC19GWSF", "2026-12-19T23:00:00Z",
        "fb00ff84-da99-57ac-9f3c-10e138d941e7",
        {"away": "NCAAB:M:D1:NCAA629", "home": "NCAAB:M:D1:NCAA249"},
        "https://gwsports.com/news/2026/12/18/mens-basketball-mens-basketball-takes-aim-at-san-francisco-no-18-utah-state-in-final-non-conference-matchup",
    ),
}


def _reviewed_neutral_schedule(member, nearby):
    facts = member["facts"]
    if member["provider"] != "kalshi" or not _known_roles(member):
        return None
    for anchor in nearby:
        source = anchor["event"]
        review = NEUTRAL_SCHEDULE_REVIEWS.get(source["id"])
        if not review:
            continue
        occurrence, start, milestone, source_roles, school = review
        schedule = (facts.get("native_role_evidence") or {}).get("schedule") or {}
        typed_id = (source.get("shared_provider_ids") or {}).get("kalshi_event")
        reversed_roles = {"home": source_roles["away"], "away": source_roles["home"]}
        if (facts.get("occurrence_id") == occurrence and schedule.get("milestone") == milestone
                and schedule.get("kickoff") and typed_id in (None, occurrence, member["source_id"])
                and stamp(schedule["kickoff"]) == stamp(start) == member["kickoff"]
                and stamp(source["scheduled_start"]) == member["kickoff"]
                and not any(source.get(key) for key in ("schedule_conflict", "occurrence_conflict",
                                                        "replacement_game_id", "conflicting_duplicate"))
                and anchor["schedule_roles"] == source_roles
                and member["roles"] == schedule.get("roles") == reversed_roles):
            return dict(status="matched", method="reviewed_neutral_schedule", sgo_event_id=source["id"],
                        sgo_start=start, evidence={"school_url": school})
    return None


def _known_roles(member):
    roles = member["roles"]
    league = member["league"]
    return (not any(member["facts"].get(key) for key in
                    ("schedule_conflict", "occurrence_conflict", "replacement_game_id", "conflicting_duplicate"))
            and all(isinstance(roles.get(side), str) and roles[side].startswith(league + ":")
                    for side in SIDES) and roles["home"] != roles["away"])


@lru_cache(maxsize=1)
def _search_registry():
    from app.normalization.college_registry import sgo_registry

    aliases = defaultdict(set)
    for row in sgo_registry().aliases.values():
        if row["kind"] == "team":
            for target in row["targets"]:
                aliases[target].add(row["text"])
    return aliases


def _labels(member):
    event = member["facts"]
    display = {role: set() for role in SIDES}
    for side in SIDES:
        for label, participant in (event.get("participants") or {}).items():
            if participant and participant == event.get(side):
                display[side].add(label)
        if proof := (event.get("participant_evidence") or {}).get(side):
            if proof.get("label"):
                display[side].add(proof["label"])
        if _known_roles(member):
            display[side].update(_search_registry().get(member["roles"][side], ()))
            display[side].update(team_aliases(member["league"], member["kickoff"].date(),
                                              member["roles"][side]))
    # Legacy rows can lack the participant labels. Use the rendered text for
    # search only. Ordered membership comes from the structured role fields.
    sides = event.get("title", "").split(" at ")
    if len(sides) == 2:
        for role, label in zip(SIDES, sides, strict=True):
            display[role].add(label)
    return display


def _group(anchor, members):
    members = sorted(members, key=lambda m: (m["kickoff"], m["event_id"]))
    neutral = any(m["membership"] == "reviewed_neutral_schedule" for m in members)
    aliases = {side: set() for side in SIDES}
    for member in members:
        for side, labels in _labels(member).items():
            role = ({"away": "home", "home": "away"}[side]
                    if member["membership"] == "reviewed_neutral_schedule" else side)
            aliases[role].update(map(name_key, labels))
    facts = anchor["facts"]
    match = (facts.get("native_role_evidence") or {}).get("schedule_matchup") or {}
    schedule_title = next((value["title"] for member in members
                           if (value := (member["facts"].get("native_role_evidence") or {}).get("schedule_matchup"))
                           and value.get("title")), None)
    title = match.get("title") or facts.get("title") or anchor["event_id"]
    if neutral:
        title = title.replace(" at ", " vs ", 1)
    source = next((m for m in members if m["provider"] == "sportsgameodds"), None)
    return dict(event_id=anchor["event_id"], league=anchor["league"], kickoff=anchor["kickoff"],
                title=title, schedule_title=schedule_title, members=members, neutral=neutral,
                aliases={side: sorted(labels) for side, labels in aliases.items()},
                trail_event_id=source["source_id"] if source else None,
                trail_start=source["kickoff"] if source else None,
                has_offers=any(m["has_offers"] for m in members))


def occurrence_groups(db, members, *, at):
    """Resolve the slate before search and paging, retaining every member."""
    from app.collection.native_trading_identity import _roles, link
    from app.comparison.sgo_native_binding import pregame_subject_roles
    from . import sgo_native_catalog

    sgo = {}
    native = defaultdict(list)
    for member in members:
        facts, provider = member["facts"], member["provider"]
        if provider == "sportsgameodds" and not facts.get("schedule_conflict"):
            league, home, away = member["league"], facts.get("home"), facts.get("away")
            _, _, revised_home, revised_away = canonical_roles(
                member["source_id"], (league, member["kickoff"], home, away), at=at)
            if (revised_home, revised_away) != (home, away):
                facts = dict(facts, home=revised_home, away=revised_away)
                member["facts"] = facts
        member["roles"], member["role_evidence"] = _roles(facts, provider)
        if provider == "sportsgameodds":
            member["membership"] = "source_schedule"
            sgo[member["source_id"], member["kickoff"]] = member
        else:
            # One native occurrence can expose separate family event IDs. A
            # changed start or contradictory original roles stays independent.
            occurrence = facts.get("occurrence_id") or member["source_id"]
            roles = member["roles"]
            if not all(roles.values()) or facts.get("occurrence_conflict") or facts.get("schedule_conflict"):
                occurrence = member["source_id"]
            native[provider, member["league"], occurrence, member["kickoff"],
                   roles["away"], roles["home"], facts.get("game_number")].append(member)

    novig_ids = {member["source_id"] for member in members if member["provider"] == "novig"}
    catalog = sgo_native_catalog.read(db, [
        m["source_id"] for m in sgo.values() if
        (m["facts"].get("shared_provider_ids") or {}).get("novig_event") in novig_ids
    ], include_markets=False)
    slate, starts = defaultdict(list), defaultdict(list)
    for member in sgo.values():
        facts = member["facts"]
        anchor = dict(event=facts, canonical_game_id=member["source_id"], schedule_roles=member["roles"])
        proof = pregame_subject_roles(facts, catalog.get(member["source_id"]), at=at)
        if proof:
            anchor["novig_subject_roles"] = proof
        slate[member["league"]].append(anchor)
        starts[member["league"]].append(member["kickoff"])

    proposals = defaultdict(list)
    unanchored = []
    for cohort in native.values():
        links = []
        for member in cohort:
            start = member["kickoff"]
            clock = starts[member["league"]]
            low = bisect_left(clock, start - KICKOFF_TOLERANCE)
            high = bisect_right(clock, start + KICKOFF_TOLERANCE)
            nearby = slate[member["league"]][low:high]
            evidence = link(member["facts"], nearby)
            if evidence.get("reason") == "occurrence_unmatched":
                evidence = link(member["facts"], nearby, for_timing=True)
            if evidence.get("reason") == "occurrence_identity_conflict":
                evidence = _reviewed_neutral_schedule(member, nearby) or evidence
            member["membership"] = evidence.get("method") or evidence["reason"]
            links.append(evidence)
        accepted = {(e["sgo_event_id"], stamp(e["sgo_start"])) for e in links if e["status"] == "matched"}
        if len(accepted) == 1 and all(e["status"] == "matched" for e in links):
            key, = accepted
            typed = any(e["method"].startswith("typed_") for e in links)
            witnesses = [(e.get("evidence") or {}).get("novig_subject_roles") for e in links]
            witness = witnesses[0] if all(w == witnesses[0] for w in witnesses) else None
            proposals[key, cohort[0]["provider"]].append((typed, cohort, witness))
        else:
            unanchored.append(cohort)

    grouped = {key: [member] for key, member in sgo.items()}
    for (key, _), candidates in proposals.items():
        trusted = [candidate for candidate in candidates if candidate[0]]
        picked = trusted or candidates
        subject_proof = picked[0][2] or {}
        # The catalog can corroborate two recorded clocks for one typed event.
        # Both cohorts must name the same event and carry the same ordered
        # subject witness. Retain the exact source tuple from each clock.
        witnessed_clocks = subject_proof.get("catalog_start") and {
            key[1], stamp(subject_proof["catalog_start"])}
        same_subjects = len(picked) == 2 and all(
            witness == subject_proof and all(m["source_id"] == subject_proof["event_id"] for m in cohort)
            for _, cohort, witness in picked
        ) and {c[0]["kickoff"] for _, c, _ in picked} == witnessed_clocks
        for candidate in candidates:
            _, cohort, _ = candidate
            if candidate in picked and (len(picked) == 1 or same_subjects):
                grouped[key].extend(cohort)
            else:
                for member in cohort:
                    member["membership"] = "ambiguous_occurrence"
                unanchored.append(cohort)

    for key, found in grouped.items():
        if max(m["kickoff"] for m in found) - min(m["kickoff"] for m in found) > KICKOFF_TOLERANCE:
            grouped[key] = [member for member in found if member["kickoff"] == key[1]]
            rejected = defaultdict(list)
            for member in found:
                if member["kickoff"] != key[1]:
                    member["membership"] = "ambiguous_occurrence"
                    rejected[member["provider"], member["facts"].get("occurrence_id", member["source_id"]),
                             member["kickoff"]].append(member)
            unanchored.extend(rejected.values())
    groups = [_group(sgo[key], found) for key, found in grouped.items()]
    source_only = defaultdict(list)
    for cohort in unanchored:
        representative = cohort[0]
        facts, roles = representative["facts"], representative["roles"]
        number = facts.get("game_number")
        # A same-time match between source-only games requires verified roles
        # and unique provider occurrences. Baseball requires a game number.
        if (_known_roles(representative) and representative["membership"] == "occurrence_unmatched"
                and (representative["league"] != "MLB" or number)):
            source_only[representative["league"], representative["kickoff"],
                        roles["away"], roles["home"], number].append(cohort)
        else:
            groups.append(_group(representative, cohort))
    for cohorts in source_only.values():
        external = defaultdict(set)
        for cohort in cohorts:
            for member in cohort:
                for namespace, value in (member["facts"].get("shared_provider_ids") or {}).items():
                    if value:
                        external[namespace].add(str(value))
        if (len({c[0]["provider"] for c in cohorts}) == len(cohorts)
                and all(len(values) == 1 for values in external.values())):
            if len(cohorts) > 1:
                for cohort in cohorts:
                    for member in cohort:
                        member["membership"] = "unique_exact_schedule_and_both_roles"
            groups.append(_group(cohorts[0][0], [member for cohort in cohorts for member in cohort]))
        else:
            groups.extend(_group(cohort[0], cohort) for cohort in cohorts)
    return sorted(groups, key=lambda game: (game["kickoff"], game["league"], game["title"], game["event_id"]))


def schedule_matches(game, search):
    if not search:
        return True
    aliases = game.get("aliases", {})
    sides = MATCHUP.split(search.strip())
    if len(sides) == 2 and all(sides) and aliases:
        terms = list(map(name_key, sides))
        orders = (SIDES, SIDES[::-1]) if game.get("neutral") else (SIDES,)
        return any(all(any(label == term or label.startswith(term + " ") for label in aliases.get(role, ()))
                       for role, term in zip(order, terms, strict=True)) for order in orders)
    term = name_key(search)
    labels = [game["title"], game["event_id"], *(m["event_id"] for m in game.get("members", ()))]
    return (any(term in name_key(label) for label in labels)
            or any(re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", label)
                   for values in aliases.values() for label in values))


def schedule_display(games, represented=None, *, represented_only=False):
    """Project the shared groups into Markets coverage."""
    schedule, missing = [], []
    for game in games:
        kickoff = stamp(game["kickoff"])
        members = game.get("members", [game])
        has_offers = (game["has_offers"] if represented is None else
                      any((member["event_id"], stamp(member["kickoff"])) in represented for member in members))
        if represented_only and not has_offers:
            continue
        item = {key: game.get(key) for key in ("event_id", "league", "title", "trail_event_id")}
        item["kickoff"] = kickoff.isoformat()
        schedule.append(item)
        if not has_offers:
            missing.append(item)
    return schedule, missing
