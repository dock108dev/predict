"""Build retrospective reports over retained checkpoints on an explicit offline database."""

from collections import Counter, defaultdict
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone

from app.research import experiment, paper_depth
from app.research.paper import (
    MAIN_FIRST_ONE_PER_GAME, MAIN_FIRST_SIDE_AND_TOTAL, POLICY, candidates, portfolios, scoped_candidates,
)
from app.storage.store import hashed, stamp


def _native_scoped_candidates(db, entry, checkpoint, policy, bundle):
    from app.research import paper_native

    entry.update({key: checkpoint.get(key) for key in ('requested_at', 'received_at', 'known_at', 'persisted_at')})
    entry['depth_receipt_id'] = bundle['id'] if bundle else None
    ref = policy['native_depth_refs'].get(entry['game_id'])
    retained_original = ((checkpoint['snapshot'].get('acquisition') or {}).get('original_response') or {}
                         if policy.get('decision_from_at') else None)
    shadow, reason = paper_depth.native_inputs(db, entry, bundle, ref, retained_original=retained_original)
    if reason:
        entry.update(exclusions={reason: 1}, native_depth_status=reason, official_depth_usable=False,
                     coverage=dict(incomplete=True, reason=reason))
        return [], entry['exclusions']
    evidence = shadow['official_shadow']
    tickets, gaps = paper_native.candidates(shadow, entry, checkpoint, policy)
    audit = shadow.get('retention_audit') or {}
    counted = Counter(gaps)
    for venue in audit.get('venues', {}).values():
        counted.update(venue['exclusions'])
    usable = bool(tickets or gaps.get('net_ev_below_minimum'))
    entry.update(native_depth_status='official_depth_replayed', native_depth_receipt_id=shadow['id'],
                 official_depth_usable=usable,
                 observed_offer_count=audit.get('observed_candidates', len(evidence['candidates'])),
                 evaluated_offers=len(evidence['candidates']), exclusions=dict(counted), tickets=len(tickets),
                 native_source_gaps=evidence['source_gaps'],
                 coverage=dict(incomplete=not usable or bool(evidence['source_gaps'])))
    if audit:
        entry['native_retention_audit'] = audit
    return tickets, dict(counted)


def _replay_games(db, day, at, policy, population):
    """Yield one game and verified retained checkpoint at a time."""
    from app.research import experiment as owner
    from app.research.mens_d1 import in_paper_cohort

    frozen_policy = policy or POLICY
    reconciled = population is not None and population["kind"] == "reconciled_occurrences"
    leagues = frozen_policy.get("leagues")
    replay_start = frozen_policy.get("retained_replay_start_at")
    prospective_start = frozen_policy.get("prospective_start_at")
    start = frozen_policy.get("decision_from_at") or replay_start or prospective_start
    begin = stamp(start) if start else None
    end = stamp(frozen_policy["decision_before"]) if frozen_policy.get("decision_before") else None
    games = list(db.execute("""SELECT g.* FROM public.ev_experiment_game g
        WHERE event->>'league'=ANY(%s) AND
        ((event->>'starts_at')::timestamptz AT TIME ZONE 'America/New_York')::date=%s::date
        AND (NOT %s OR EXISTS (SELECT 1 FROM public.ev_experiment_task t
            WHERE t.game_id=g.id AND t.checkpoint='late'
                AND (%s::timestamptz IS NULL OR t.target_at>=%s)
                AND (%s::timestamptz IS NULL OR t.target_at<%s)))
        ORDER BY (event->>'starts_at')::timestamptz,id""",
        (list(leagues) if leagues is not None else [frozen_policy["league"]], day,
         reconciled or leagues is not None or bool(begin or end), begin, begin, end, end)))
    untracked = []
    if population is not None:
        by_provider = {game["event"]["source_event_id"]: game["id"] for game in games}
        for row in population["games"]:
            row["game_id"] = by_provider.get(row.get("provider_event_id"))
            if not in_paper_cohort(row) or row["game_id"]:
                continue
            if not reconciled:
                continue
            if begin or end:
                if not row.get("starts_at"):
                    continue
                target = stamp(row["starts_at"]) - timedelta(seconds=owner.LATE_SECONDS)
                if (begin and target < begin) or (end and target >= end):
                    continue
            row["game_id"] = hashed([day, row["occurrence_id"], "absent_capture_task"])
            untracked.append(dict(game_id=row["game_id"], occurrence_id=row["occurrence_id"],
                title=row.get("title") or row["occurrence_id"], starts_at=row.get("starts_at"),
                status="no_task", reason="no_retained_t10_capture_task", checkpoint_id=None, tickets=0,
                schedule_id=None, outcome_id=None, attempt_ids=[]))
        eligible = {row["game_id"] for row in population["games"] if in_paper_cohort(row)}
        games = [game for game in games if game["id"] in eligible]
    for game in games:
        checkpoint = owner._checkpoint_view(db, game, "late")
        original_status = checkpoint["status"]
        recovered_id = frozen_policy.get("recovered_checkpoints", {}).get(game["id"])
        if recovered_id:
            index = owner._closure(db, [recovered_id])
            row = index[recovered_id]
            recovered = owner._value(row, index)
            if (row["game_id"] != game["id"] or row["kind"] != "checkpoint"
                    or recovered.get("source_kind") != "retrospective_raw_t10"
                    or recovered["schedule_id"] != game["schedule_id"]
                    or recovered["target_at"] != checkpoint["target_at"]
                    or recovered["deadline_at"] != checkpoint["deadline_at"]
                    or not stamp(checkpoint["target_at"]) <= stamp(recovered["received_at"]) <= stamp(checkpoint["deadline_at"])):
                raise ValueError("recovery_checkpoint_ineligible")
            checkpoint = dict(recovered, id=recovered_id, persisted_at=owner.clock(row["recorded_at"]))
        status = checkpoint["status"]
        entry = dict(game_id=game["id"], title=game["event"]["title"], starts_at=game["event"]["starts_at"],
                     status=status, reason=checkpoint.get("reason"), checkpoint_id=checkpoint.get("id"), tickets=0)
        if replay_start:
            entry["decision_mode"] = ("retained_replay" if stamp(checkpoint["target_at"]) < stamp(prospective_start)
                                      else "prospective")
        if leagues is not None:
            entry["league"] = game["event"]["league"]
        if status in ("pending", "claimed") and stamp(checkpoint["deadline_at"]) < stamp(at):
            entry.update(status="missed", reason="capture_window_closed")
        if policy is not None:
            entry.update(schedule_id=game["schedule_id"], outcome_id=None if frozen_policy.get("defer_results") else game.get("outcome_id"),
                target_at=checkpoint["target_at"], deadline_at=checkpoint["deadline_at"],
                attempt_ids=[row["id"] for row in db.execute("""SELECT id FROM public.ev_experiment_record
                    WHERE game_id=%s AND kind='attempt' AND checkpoint='late' ORDER BY recorded_at,id""", (game["id"],))])
        if recovered_id and status in ("captured", "reconstructed"):
            entry.update(original_capture_status=original_status, reconstructed_at=checkpoint["persisted_at"],
                         recovery=checkpoint["recovery"])
        yield game, entry, checkpoint, recovered_id
    for entry in untracked:
        yield None, entry, None, None


def scoped_reports(db, day, policies, *, population=None, as_of=None, evidence=False):
    """Price each sizing mode on the same frozen checkpoint before advancing to the next game."""
    date.fromisoformat(day)
    at = (stamp(as_of) if as_of is not None else datetime.now(timezone.utc)).isoformat()
    shared = policies[0]
    frozen = shared or POLICY
    binding_fields = ("league", "leagues", "recovered_checkpoints", "defer_results",
                      "retained_replay_start_at", "prospective_start_at", "decision_from_at", "decision_before")
    if any(policy is None or any(policy.get(key) != frozen.get(key) for key in binding_fields)
           for policy in policies[1:]):
        raise ValueError("paper_replay_checkpoint_policy_mismatch")
    bundles = {}
    depth_ids = {identity for policy in policies if policy for identity in policy.get("depth_receipts", {}).values()}
    if depth_ids:
        from app.storage import experiment_depth

        bundles = experiment_depth.read_ids(db, depth_ids)
        if depth_ids != bundles.keys():
            raise ValueError("paper_depth_receipts_unavailable")
    replays = [(policy or POLICY, [], [], Counter()) for policy in policies]
    for _, entry, checkpoint, _ in _replay_games(db, day, at, shared, population):
        for policy, dispositions, tickets, exclusions in replays:
            disposition = dict(entry)
            if entry["status"] in ("captured", "reconstructed"):
                bundle_id = policy.get("depth_receipts", {}).get(entry["game_id"])
                bundle = bundles.get(bundle_id) if entry["status"] == "captured" else None
                if bundle and (bundle["game_id"] != entry["game_id"] or bundle["schedule_id"] != entry["schedule_id"]
                               or stamp(bundle["target_at"]) != stamp(checkpoint["target_at"])):
                    raise ValueError("paper_depth_receipt_checkpoint_mismatch")
                if policy.get('depth_policy') == paper_depth.NATIVE_CAMPAIGN_POLICY:
                    found, gaps = _native_scoped_candidates(db, disposition, checkpoint, policy, bundle)
                else:
                    found, gaps = scoped_candidates(disposition, checkpoint, policy, depth_bundle=bundle)
                tickets.extend(found)
                exclusions.update(gaps)
            dispositions.append(disposition)
    return [assemble(day, at, policy, dispositions, tickets, exclusions,
                     evidence=evidence, population=deepcopy(population) if len(policies) > 1 else population)
            for policy, dispositions, tickets, exclusions in replays]


def report(db, day=POLICY["default_date"], *, evidence=False, policy=None, population=None, as_of=None):
    """Passive backtest, independent of early-positive retention and live prices."""
    from app.research import experiment as owner

    if population is not None or (policy and policy.get("depth_policy")):
        return scoped_reports(db, day, [policy], population=population, as_of=as_of, evidence=evidence)[0]
    date.fromisoformat(day)
    frozen_policy = policy or POLICY
    at = (stamp(as_of) if as_of is not None else datetime.now(timezone.utc)).isoformat()
    tickets, dispositions, exclusions = [], [], Counter()
    outcome_evidence = {}
    for game, entry, checkpoint, recovered_id in _replay_games(db, day, at, policy, None):
        if entry["status"] in ("captured", "reconstructed"):
            snapshot = checkpoint["snapshot"]
            outcome = None
            if game.get("outcome_id") and not frozen_policy.get("defer_results"):
                index = owner._closure(db, [game["outcome_id"]])
                outcome = owner._value(index[game["outcome_id"]], index)
                outcome_evidence[game["id"]] = dict(id=game["outcome_id"], **outcome)
            found, gaps = candidates(snapshot, game_id=game["id"], checkpoint_id=checkpoint["id"],
                at=checkpoint["received_at"] if recovered_id else checkpoint["persisted_at"], outcome=outcome, policy=policy)
            if recovered_id:
                for ticket in found:
                    ticket.update(source_kind="retrospective_raw_t10", reconstructed_at=checkpoint["persisted_at"])
            if frozen_policy.get("defer_results"):
                for ticket in found:
                    ticket["grading"] = dict(state="unresolved", reason="results_integration_deferred", pnl_usd=None, released_at=None)
            if outcome and outcome.get("schedule_id") != checkpoint.get("schedule_id"):
                for ticket in found:
                    ticket["grading"] = dict(state="unresolved", reason="result_schedule_changed", pnl_usd=None, released_at=None)
            tickets.extend(found)
            exclusions.update(gaps)
            entry.update(tickets=len(found), coverage=snapshot.get("coverage"),
                         fee_mode=snapshot.get("fee_mode"), exclusions=gaps)
        dispositions.append(entry)
    return assemble(day, at, frozen_policy, dispositions, tickets, exclusions,
                    outcome_evidence=outcome_evidence, evidence=evidence)


def assemble(day, at, frozen_policy, dispositions, tickets, exclusions, *,
             outcome_evidence=None, evidence=False, population=None):
    policy_id = hashed(frozen_policy)
    rule = frozen_policy.get("portfolio_rule")
    values = portfolios(tickets, as_of=at, portfolio_rule=rule)
    if rule in (MAIN_FIRST_ONE_PER_GAME, MAIN_FIRST_SIDE_AND_TOTAL):
        values["all_venues"]["candidate_pool_only"] = True
        selected_games = Counter(ticket["game_id"] for ticket in values["best_venue"]["tickets"])
        tiers = defaultdict(Counter)
        for ticket in tickets:
            tiers[ticket["game_id"]][ticket["portfolio_selection"]["tier"]] += 1
        for game in dispositions:
            if game["status"] in ("captured", "reconstructed"):
                game["tickets"] = selected_games[game["game_id"]]
                game["selection_audit"] = dict(tiers[game["game_id"]])
    result = dict(policy=deepcopy(frozen_policy), policy_id=policy_id, date=day, as_of=at,
        designation=("Opportunity record only; original frozen checkpoints plus explicitly reconstructed T−10 raw responses; results deferred"
                     if frozen_policy.get("recovered_checkpoints") else
                     "Retrospective paper replay of frozen T−10 evidence; no actual orders or fills"),
        portfolio_revision=hashed([policy_id, day, sorted(t["id"] for t in tickets)]),
        tracked_games=sum(g["status"] != "no_task" for g in dispositions),
        captured_games=sum(g["status"] == "captured" for g in dispositions),
        games=dispositions, exclusions=dict(exclusions), portfolios=values,
        coverage=("tracked_games_only; no later prices or inferred missing markets" if frozen_policy.get("recovered_checkpoints")
                  else "tracked_games_only; missing/untracked games cannot be reconstructed"),
        outcome_evidence=(outcome_evidence or {}) if evidence else {}, provider_requests=0, orders_submitted=0)
    if population is not None:
        result.update(population=population, coverage=population["kind"],
                      designation="Men’s D1 opportunity analysis. Sporting results are reported separately.")
    if frozen_policy.get("recovered_checkpoints"):
        result["reconstructed_games"] = sum(g["status"] == "reconstructed" for g in dispositions)
    if frozen_policy.get("depth_policy") == paper_depth.NATIVE_CAMPAIGN_POLICY:
        result["designation"] = "Paper replay of original multi-venue order books and committed sportsbook references."
    elif frozen_policy.get("depth_policy"):
        result["depth_analysis"] = paper_depth.summarize(dispositions, version=frozen_policy["depth_policy"])
        result["designation"] = ("Paper replay of frozen " + result["depth_analysis"]["scope"]
                                 + " with public displayed capacity.")
    if not evidence:
        for portfolio in values.values():
            portfolio["tickets"] = [{k: v for k, v in t.items() if k != "witness"} for t in portfolio["tickets"]]
    result["report_revision"] = hashed([policy_id, day, dispositions,
        {k: dict(v, tickets=[{a: b for a, b in t.items() if a != "witness"} for t in v["tickets"]])
         for k, v in values.items()}])
    return result


def replay_retained(db, day, policy, population, original):
    """Recalculate only with the exact frozen/corrected checkpoints named by the saved run."""
    dispositions, tickets, gaps = [], [], Counter()
    eligible = {row["game_id"] for row in population["games"] if row["scope_state"] == "eligible"}
    for game in original["payload"]["report"]["games"]:
        if game["game_id"] not in eligible:
            continue
        entry = dict(game, outcome_id=None)
        if entry["status"] in ("captured", "reconstructed"):
            key = entry["checkpoint_id"]
            index = experiment._closure(db, [key])
            row = index[key]
            checkpoint = experiment._value(row, index)
            if row["game_id"] != entry["game_id"] or checkpoint["schedule_id"] != entry["schedule_id"]:
                raise ValueError("saved_checkpoint_binding_changed")
            checkpoint = dict(checkpoint, persisted_at=experiment.clock(row["recorded_at"]))
            found, excluded = scoped_candidates(entry, checkpoint, policy)
            tickets.extend(found)
            gaps.update(excluded)
        dispositions.append(entry)
    return assemble(day, datetime.now(timezone.utc).isoformat(), policy, dispositions, tickets, gaps,
                          evidence=True, population=population)
