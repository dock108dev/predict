"""Exact native selections and conservative links to Predict's existing games."""

from copy import deepcopy
from fractions import Fraction as F
from functools import lru_cache
import json
from pathlib import Path

from app.storage.pregame_clock import KICKOFF_TOLERANCE
from app.storage.store import hashed, stamp


OCCURRENCE_POLICY_VERSION = 2
SPORT = dict(
    NFL="american_football",
    NCAAF="american_football",
    NBA="basketball",
    NCAAB="basketball",
    NHL="ice_hockey",
    MLB="baseball",
)


def record(
    venue,
    event,
    market_id,
    outcome_id,
    native_side,
    family,
    side,
    line,
    *,
    settlement,
    main=None,
):
    """Do not copy the provider's price or contract IDs into a native offer."""
    selected = dict(
        participant=event.get(side),
        predicate=side
        if family == "total"
        else "cover"
        if family == "spread"
        else "win",
        signed_line=None if line is None else str(F(line)),
    )
    source = dict(
        provider=venue,
        native_event_id=event["id"],
        native_market_id=market_id,
        native_outcome_id=outcome_id,
        native_side=native_side,
        native_line=selected["signed_line"],
    )
    return dict(
        event=deepcopy(event),
        selection=selected,
        market_identity=dict(
            family=family, period="full_game", rules=hashed(settlement)
        ),
        quote=dict(venue=venue, source=source),
        comparison_source_metadata=dict(alternate=None if main is None else not main),
    )


def expected(row):
    from app.comparison.execution_contract import expected as exact

    return exact(row)


def native_event(
    venue,
    eid,
    league,
    start,
    roles,
    labels,
    *,
    proof,
    shared=None,
    game_number=None,
    occurrence_id=None,
    occurrence_links=(),
):
    if (
        set(roles) != {"home", "away"}
        or not all(roles.values())
        or len(set(roles.values())) != 2
    ):
        raise ValueError("native_event_roles_unverified")
    return dict(
        id=str(eid),
        competition=league,
        sport=SPORT[league],
        scheduled_start=stamp(start).isoformat(),
        **roles,
        participants={labels[side]: roles[side] for side in roles},
        title=labels["away"] + " at " + labels["home"],
        native_role_evidence=proof,
        shared_provider_ids=shared or {},
        provider=venue,
        game_number=game_number,
        occurrence_id=occurrence_id or str(eid),
        occurrence_links=list(occurrence_links),
    )


@lru_cache(maxsize=1)
def college_reviews():
    return json.loads(
        (
            Path(__file__).resolve().parents[1]
            / "fixtures/native-trading-college-20261127.json"
        ).read_text()
    )


@lru_cache(maxsize=1)
def _college_aliases():
    document = college_reviews()
    aliases = {}
    for sgo_id, review in document["events"].items():
        for role, evidence in review["teams"].items():
            proof = dict(
                evidence,
                reviewed_role=role,
                sgo_event=sgo_id,
                novig_event=review["novig_event"],
                novig_market=review["novig_market"],
                school_schedule=review["school_schedule"],
                version=document["version"],
            )
            for venue, alias in (
                ("sportsgameodds", evidence["sgo_name"]),
                ("novig", evidence["novig_subject"]),
            ):
                key = review["league"], venue, alias
                if key in aliases and aliases[key]["canonical"] != proof["canonical"]:
                    raise ValueError("conflicting native trading college alias review")
                aliases[key] = proof
    return aliases


def _sgo_d1_alias(label, day):
    from app.normalization.mens_d1_membership import load_membership
    from .admission_enrichment import college_entrant

    membership = load_membership(day)
    reviewed = membership.lookup(name=label)
    institution = college_entrant(label, "NCAAB")
    canonical = reviewed["canonical_id"] or institution
    school_review = None
    if not canonical:
        entry = college_reviews().get("sgo_school_aliases", {}).get(label)
        if entry and entry["season"] == membership.season:
            canonical = entry["canonical"]
            school_review = entry["school_source"]
    if not canonical or (
        institution and reviewed["canonical_id"] not in (None, institution)
    ):
        return None
    proof = membership.lookup(name=label, canonical_id=canonical)
    if proof["division"] != "d1":
        return None
    method = (
        "reviewed_season_alias"
        if reviewed["canonical_id"]
        else "exact_institutional_alias"
    )
    sources = proof["sources"]
    if school_review:
        method = "reviewed_school_alias"
        sources = [*sources, school_review]
    return dict(
        canonical=canonical,
        sgo_name=label,
        method=method,
        membership_version=proof["membership_version"],
        sources=sources,
    )


@lru_cache(maxsize=4096)
def team_evidence(label, typed_id, league, venue, start, *, registry=None):
    """Adjudicate a label and typed source ID independently for an ordered role."""
    from app.normalization.college_registry import sgo_registry
    from app.normalization.pregame_team_reviews import VERSION, team_review
    from .admission_enrichment import college_entrant, repair_registry

    day = stamp(start).date()
    registry = registry or (sgo_registry() if venue == "sportsgameodds" else repair_registry())
    named, typed, sources = team_review(venue, league, day, label, typed_id)
    identities = registry.resolve("team", label, league=league, venue=venue)
    mapped = registry.resolve("team", league=league, venue=venue, environment="production",
                              native_id=typed_id)
    named.update(identities.candidates)
    typed.update(mapped.candidates)
    alias = None
    if league == "NCAAF" and label and not identities.candidates:
        if canonical := college_entrant(label, league):
            named.add(canonical)
            alias = dict(method="exact_institutional_alias", canonical=canonical)
    if league == "NCAAB" and label and not identities.candidates:
        alias = _sgo_d1_alias(label, day)
        if alias:
            named.add(alias["canonical"])
    # Both halves of a reviewed provider binding must agree. A known
    # conflicting ID must not win merely because the label was unmapped.
    binding_conflict = False
    if league == "NCAAB" and venue == "sportsgameodds":
        from app.normalization.mens_d1_membership import load_membership

        for reviewed_label, review in college_reviews()["sgo_school_bindings"].items():
            required = review["sgo_team_id"]
            if label != reviewed_label and typed_id != required:
                continue
            membership = load_membership(day)
            if membership.season != review["season"]:
                continue
            if label != reviewed_label or typed_id != required:
                binding_conflict = True
                continue
            proof = membership.lookup(name=label, canonical_id=review["canonical"])
            if proof["division"] != "d1":
                binding_conflict = True
                continue
            typed.add(review["canonical"])
            sources.extend([*proof["sources"], review["school_source"]])
    retained = _college_aliases().get((league, venue, typed_id if venue == "novig" else label))
    if retained:
        if venue == "novig":
            typed.add(retained["canonical"])
        else:
            named.add(retained["canonical"])
    conflict = binding_conflict or len(typed) > 1 or bool(typed and named and not typed <= named)
    candidates = typed or named
    canonical = next(iter(candidates)) if len(candidates) == 1 and not conflict else None
    method = ("typed_source_id" if typed else (alias or {}).get("method") or
              ("reviewed_provider_alias" if sources else "registry_alias"))
    return dict(label=label, typed_id=typed_id, venue=venue, league=league,
                status=("conflicting" if conflict else "resolved" if canonical else
                        "ambiguous" if candidates or league == "NCAAB" and label
                        and label.casefold() in ("csu", "loyola") else "unresolved"),
                canonical=canonical, candidates=sorted(named | typed), method=method,
                registry_version=registry.version, review_version=VERSION,
                sources=[*sources, *((alias or {}).get("sources") or ())], provenance=[*identities.provenance, *mapped.provenance],
                **({"school_evidence": alias} if alias else {}),
                **{key: value for key, value in (retained or {}).items() if key != "canonical"})


def _roles(event, venue):
    """Resolve retained ordered roles without rewriting the recorded selection."""
    roles = {role: event.get(role) for role in ("home", "away")}
    league = event["competition"]
    if venue not in ("sportsgameodds", "novig"):
        return roles, {}
    evidence = {}
    for role, current in roles.items():
        if not current:
            continue
        saved = (event.get("participant_evidence") or {}).get(role) or {}
        names = [name for name, value in event.get("participants", {}).items() if value == current]
        label = saved.get("label") or (names[0] if len(names) == 1 else None)
        subject = (event.get("native_role_evidence") or {}).get("subjects", {}).get(role)
        typed_id = saved.get("typed_id") or subject
        source_local = current in (f"sportsgameodds:{league}:{event['id']}:{role}",
                                   f"novig:team:{subject}")
        if not (saved or source_local or subject):
            continue
        proof = team_evidence(label, typed_id, league, venue, event["scheduled_start"])
        canonical = proof["canonical"]
        if proof["status"] == "conflicting" or canonical and not source_local and canonical != current:
            roles[role] = None
            evidence[role] = dict(proof, status="conflicting", stored=current)
        elif canonical and (source_local or saved):
            roles[role] = canonical
            evidence[role] = dict(proof, role=role)
    return roles, evidence


def _novig_role_proof(event, anchor, source_roles, native_roles):
    proof = anchor.get("novig_subject_roles")
    source = anchor["event"]
    subjects = (event.get("native_role_evidence") or {}).get("subjects")
    if (
        event["provider"] != "novig"
        or not proof
        or proof["event_id"] != event["id"]
        or (source.get("shared_provider_ids") or {}).get("novig_event") != event["id"]
        or proof["sgo_event_id"] != source["id"]
        or proof["subjects"] != subjects
    ):
        return None
    source_start = stamp(source["scheduled_start"])
    native_start = stamp(event["scheduled_start"])
    if native_start != source_start:
        catalog_start = proof.get("catalog_start")
        if (not catalog_start or stamp(catalog_start) != native_start
                or not all(team.startswith(source["competition"] + ":") for team in source_roles.values())):
            return None
    # Exact subject IDs may establish unresolved aliases. A known canonical
    # team disagreement remains a contradiction even with typed event links.
    if any(
        native_roles[role] not in (source_roles[role], "novig:team:" + subjects[role])
        for role in subjects
    ):
        return None
    return proof


def source_game(event):
    """The exchange occurrence before it has a verified sportsbook match."""
    return "source:" + event["provider"] + ":" + event.get("occurrence_id", event["id"])


def link(event, anchors, *, prior=None, for_timing=False):
    """Resolve one sportsbook occurrence using ordered roles and schedule evidence."""
    exact_candidates, strong_candidates, conflicts = [], [], {}
    native = event.get("shared_provider_ids") or {}
    native_start = stamp(event["scheduled_start"])
    native_roles, native_aliases = _roles(event, event["provider"])
    occurrence = event.get("occurrence_id", event["id"])
    if (any(not team for team in native_roles.values())
            or len(set(native_roles.values())) != 2
            or event.get("schedule_conflict") or event.get("occurrence_conflict")):
        return dict(canonical_game_id=source_game(event),
                    sgo_event_id=None, status="unresolved", reason="occurrence_identity_conflict",
                    native_start=event["scheduled_start"], evidence={"native_roles": native_aliases})
    venue_ids = {event["id"], occurrence, *event.get("occurrence_links", ())}
    previous_sgo = (
        prior.get("sgo_event_id")
        if prior and prior.get("roles") == native_roles
        else None
    )
    previous_present = False
    for anchor in anchors:
        source = anchor["event"]
        previous_present |= source["id"] == previous_sgo
        if source["competition"] != event["competition"] or source.get(
            "schedule_conflict"
        ):
            continue
        shared = source.get("shared_provider_ids") or {}
        venue_id = shared.get(event["provider"] + "_event")
        common = {
            key for key in shared.keys() & native.keys() if shared[key] and native[key]
        }
        same_time = stamp(source["scheduled_start"]) == native_start
        nearby = (for_timing and abs(stamp(source["scheduled_start"]) - native_start) <= KICKOFF_TOLERANCE
                  and event.get("game_number") == source.get("game_number"))
        retained = source["id"] == previous_sgo
        same_typed_id = bool(venue_id and str(venue_id) in venue_ids) or any(
            str(shared[key]) == str(native[key]) for key in common
        )
        if (
            venue_id
            and str(venue_id) not in venue_ids
            or any(str(shared[key]) != str(native[key]) for key in common)
        ):
            if retained or same_typed_id or (same_time or nearby) and _roles(source, "sportsgameodds")[0] == native_roles:
                conflicts[source["id"]] = "typed_event_id_conflict"
            continue
        typed = bool(venue_id or common)
        if (typed or retained) and abs(stamp(source["scheduled_start"]) - native_start) > KICKOFF_TOLERANCE:
            previous = {stamp(value) for value in (*source.get("previous_starts_at", ()), source.get("original_start"))
                        if value}
            if native_start not in previous:
                conflicts[source["id"]] = "occurrence_start_conflict"
                continue
        if not same_time and event.get("game_number") != source.get("game_number"):
            if typed or retained:
                conflicts[source["id"]] = "occurrence_number_conflict"
            continue
        if not (typed or same_time or retained or nearby):
            continue
        # Baseball needs an occurrence number or a shared event ID. A time
        # match cannot distinguish a separately listed doubleheader game.
        if event["competition"] == "MLB":
            numbers = {
                str(value)
                for value in (event.get("game_number"), source.get("game_number"))
                if value
            }
            if (
                len(numbers) > 1
                or not (typed or retained)
                and not all((event.get("game_number"), source.get("game_number")))
            ):
                if typed or retained:
                    conflicts[source["id"]] = "doubleheader_occurrence_conflict"
                continue
        source_roles, source_aliases = _roles(source, "sportsgameodds")
        if len(set(source_roles.values())) != 2 or not all(source_roles.values()):
            continue
        novig_roles = None
        subject_witness = anchor.get("novig_subject_roles") or {}
        separate_clocks = (event["provider"] == "novig" and subject_witness.get("event_id") == event["id"]
                           and bool(subject_witness.get("catalog_start")))
        if source_roles != native_roles or separate_clocks:
            novig_roles = _novig_role_proof(event, anchor, source_roles, native_roles)
        if separate_clocks and not novig_roles:
            observed_subjects = (event.get("native_role_evidence") or {}).get("subjects")
            if not same_time or observed_subjects and observed_subjects != subject_witness["subjects"]:
                conflicts[source["id"]] = "occurrence_start_or_subject_conflict"
                continue
        if source_roles != native_roles and not novig_roles:
            if typed or retained or set(source_roles.values()) == set(native_roles.values()):
                conflicts[source["id"]] = "team_role_conflict"
            continue
        method = (
            "typed_source_event_and_retained_subject_roles"
            if novig_roles
            else "typed_source_event_and_both_roles"
            if typed
            else "retained_source_event_and_both_roles"
            if retained and not same_time
            else "unique_nearby_schedule_and_both_roles"
            if not same_time
            else "unique_exact_schedule_and_both_roles"
        )
        (strong_candidates if typed or retained else exact_candidates).append(
            (anchor, source_aliases, method, novig_roles)
        )
    if previous_sgo and not previous_present and not strong_candidates and not conflicts:
        # A current source row can close or age out before a later venue clock.
        # Keep the accepted occurrence for passive closure guards. It cannot
        # supply a reference while it is absent from the current anchor slate.
        return dict(
            prior,
            status="unresolved",
            reason="sgo_occurrence_unavailable",
            native_start=event["scheduled_start"],
            schedule_skew_seconds=str(
                (native_start - stamp(prior["sgo_start"])).total_seconds()
            ),
        )
    candidates = strong_candidates or exact_candidates
    if len(candidates) != 1:
        unresolved = dict(
            canonical_game_id=source_game(event),
            sgo_event_id=None,
            status="unresolved",
            reason=("ambiguous_occurrence" if candidates else
                    "occurrence_identity_conflict" if conflicts else "occurrence_unmatched"),
            native_start=event["scheduled_start"],
        )
        if conflicts:
            unresolved["evidence"] = {"candidate_rejections": conflicts}
        return unresolved
    anchor, source_aliases, method, novig_roles = candidates[0]
    source = anchor["event"]
    schedule = source.get("schedule_metadata") or {}
    original = (schedule.get("reviewed_correction") or {}).get("original", {})
    return dict(
        canonical_game_id=anchor["canonical_game_id"],
        sgo_event_id=source["id"],
        status="matched",
        method=method,
        native_start=event["scheduled_start"],
        sgo_start=source["scheduled_start"],
        sgo_original_start=original.get("start", source["scheduled_start"]),
        sgo_prior_start=source.get("original_start"),
        schedule_skew_seconds=str(
            (native_start - stamp(source["scheduled_start"])).total_seconds()
        ),
        roles=native_roles,
        evidence=dict(
            native=event.get("native_role_evidence"),
            sgo=source.get("schedule_metadata"),
            shared_provider_ids=source.get("shared_provider_ids"),
            **({"novig_subject_roles": novig_roles} if novig_roles else {}),
            **(
                {
                    "college_review": dict(
                        novig=native_aliases, sportsgameodds=source_aliases
                    )
                }
                if native_aliases or source_aliases
                else {}
            ),
        ),
    )
