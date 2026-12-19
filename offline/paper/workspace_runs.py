"""Build a dated paper replay from retained inputs on an offline database."""

from collections import Counter
from datetime import datetime, timezone
from fractions import Fraction
import re

from psycopg.types.json import Jsonb

from app.research import mens_d1, paper_evidence, records
from app.research.workspace import (
    PILOT_VERSION, SelectionError, UnknownSelection,
    _admit, _definition, _run, run_detail,
)
from app.storage import payload_codec
from app.storage.store import encoded, hashed, stamp
from . import reports


def experiment_registration(value):
    if not isinstance(value, dict) or set(value) != {"title", "question", "claim_ids"}:
        raise SelectionError("Provide a title, question and claims for the new experiment.")
    title, question, claim_ids = value["title"], value["question"], value["claim_ids"]
    if (not isinstance(title, str) or not 1 <= len(title.strip()) <= 120
            or not isinstance(question, str) or not 1 <= len(question.strip()) <= 600):
        raise SelectionError("Enter a short title and question for the new experiment.")
    if (not isinstance(claim_ids, list) or not claim_ids
            or any(not isinstance(claim, str) or not re.fullmatch(r"[0-9a-z-]{1,64}", claim) for claim in claim_ids)):
        raise SelectionError("Select at least one recorded claim for the new experiment.")
    return dict(title=title.strip(), question=question.strip(), claim_ids=sorted(set(claim_ids)))

def _changed_definition(parent, values):
    prior = parent["policy"]
    changes = {name: value for name, value in values.items() if value != prior[name]}
    if not changes:
        return parent
    version = hashed([parent["version"], changes])
    policy = dict(prior, **changes)
    policy.update(version=f"paper-tminus10-exploratory-{version}", baseline=None,
                  selection="unrounded captured screening EV at the versioned threshold; recheck at sized cash commitment",
                  sizing_scale_usd=str(Fraction(policy["reference_bankroll_usd"]) * Fraction(policy["kelly_multiplier"])))
    changed = dict(parent, version=version, supersedes=parent["version"], policy=policy,
                   designation="exploratory_replay", registration="Exploratory assumptions recorded when this version is saved.")
    changed.pop("recorded_at")
    return changed

def _register_definition(db, template, proposed, registration):
    claim_ids = registration["claim_ids"]
    claims = list(db.execute("""SELECT DISTINCT ON (id) id,version FROM public.research_workspace_catalog
        WHERE kind='claim' AND id=ANY(%s) ORDER BY id,recorded_at DESC,version""", (claim_ids,)))
    if len(claims) != len(claim_ids):
        raise SelectionError("Select existing research claims for the new experiment.")
    identity = hashed([template["id"], registration])
    claim_versions = [row["version"] for row in claims]
    version = hashed([identity, template["version"], proposed["policy"], claim_versions])
    definition = dict(proposed, **registration, id=identity, version=version, supersedes=None,
                      template_version=template["version"], designation="exploratory_replay",
                      claim_versions=claim_versions,
                      registration="Separate experiment registered at the time of replay, using a recorded template policy.")
    definition.pop("recorded_at", None)
    return definition

def _compact_report(report):
    from app.research.paper_campaigns import _age_bucket

    compact_evidence = ((report.get("population") or {}).get("kind") == "reconciled_occurrences"
                        or "leagues" in report["policy"])
    versioned_sizing = "sizing_mode" in report["policy"]
    witnesses = {}
    for portfolio in report["portfolios"].values():
        compact = []
        for ticket in portfolio["tickets"]:
            ticket = dict(ticket)
            witness = ticket.pop("witness")
            identity = ticket["id"]
            offer_index = ticket.pop("offer_index")
            if identity not in witnesses:
                calculation = witness["sized_calculation"]
                if compact_evidence:
                    witnesses[identity] = dict(offer_index=offer_index,
                        encoded_calculation=payload_codec.encode(encoded(calculation).decode()))
                else:
                    witnesses[identity] = dict(offer_index=offer_index, sized_calculation=calculation)
                if 'native_contract_id' in witness:
                    witnesses[identity]['native_contract_id'] = witness['native_contract_id']
                if versioned_sizing:
                    witnesses[identity]["reference_age_bucket"] = _age_bucket(paper_evidence.reference_age(calculation))
            if versioned_sizing:
                ticket["reference_age_bucket"] = witnesses[identity]["reference_age_bucket"]
            compact.append(ticket)
        portfolio["tickets"] = compact
    # The exact sporting result stays under its immutable source ID.
    report.pop("outcome_evidence")
    if compact_evidence:
        # Detailed rejected quotes and exact lines remain on the frozen checkpoint.
        for game in report["games"]:
            if game.get("coverage"):
                game["coverage"] = {key:value for key,value in game["coverage"].items()
                                    if key not in ("rejected_projection", "line_ranges")}
    return dict(report=report, witnesses=witnesses)

def _summary(report, title):
    games = report["games"]
    states = Counter(game["status"] for game in games)
    pending = states["pending"] + states["claimed"]
    captured = states["captured"]
    reconstructed = states["reconstructed"]
    missing = len(games) - captured - reconstructed - pending
    partial = sum(game["status"] in ("captured", "reconstructed") and (game.get("coverage") or {}).get("incomplete") is not False
                  for game in games)
    coverage = dict(expected_games=None, tracked_games=len(games), captured_games=captured,
                    missing_tracked_games=missing, pending_games=pending, untracked_games=None,
                    source_coverage_unconfirmed_games=partial, dispositions=dict(states))
    if reconstructed:
        coverage["reconstructed_games"] = reconstructed
    population = report.get("population")
    uncovered = 0
    if population:
        scopes = Counter(entry["scope_state"] for entry in population["games"])
        coverage.update(population_kind=population["kind"], population_revision=population["revision"],
                        eligible_games=scopes["eligible"], excluded_games=scopes["excluded"],
                        unverified_membership_games=scopes["unresolved"])
        if population["kind"] == "verified_daily_schedule":
            coverage.update(expected_games=scopes["eligible"], untracked_games=scopes["eligible"] - len(games))
        elif population["kind"] == "reconciled_occurrences":
            coverage.update(tracked_games=len(games) - states["no_task"],
                            missing_tracked_games=missing - states["no_task"], untracked_games=states["no_task"],
                            expected_games=population.get("expected_games"), dated_eligible_games=len(games),
                            disputed_date_games=sum(row.get("day_applicability") == "disputed" for row in population["games"]))
        uncovered = scopes["unresolved"] + (coverage["untracked_games"] or 0)
    if not captured and not reconstructed:
        validity = "no_valid_capture"
    elif missing or pending or partial or uncovered:
        validity = "incomplete_tracked_capture"
    else:
        validity = "tracked_captures_only"
    status = {"no_valid_capture": "awaiting_captures" if pending else "incomplete",
              "incomplete_tracked_capture": "incomplete", "tracked_captures_only": "screened"}[validity]
    return dict(title=title, status=status, validity=validity, coverage=coverage,
                variants={name: {k: v for k, v in portfolio.items() if k != "tickets"}
                          for name, portfolio in report["portfolios"].items()
                          if not portfolio.get("candidate_pool_only")})

def _finding_payloads(run_id, definition, report, summary):
    all_venues = report["portfolios"]["all_venues"]
    ranked = all_venues.get("candidate_pool_only") is True
    selected = report["portfolios"]["best_venue"] if ranked else all_venues
    capture_evidence = [dict(label="Run population and coverage", run_id=run_id)]
    ticket_evidence = [dict(label="Selected paper trades" if ranked else "Both venue variants", run_id=run_id)]
    for game in report["games"]:
        capture_evidence.append(dict(label=game["title"], run_id=run_id, game_id=game["game_id"],
                                     checkpoint_id=game["checkpoint_id"]))
    if selected["tickets"]:
        ticket = next((row for row in selected["tickets"] if row["grading"]["pnl_usd"] is not None),
                      selected["tickets"][0])
        ticket_evidence.append(dict(label="Frozen quote, sized calculation and result evidence", run_id=run_id,
                                    ticket_id=ticket["id"], game_id=ticket["game_id"],
                                    checkpoint_id=ticket["checkpoint_id"]))
    coverage = summary["coverage"]
    rows = (
        ("law", "Expected value identity", ["net-ev-law"],
         "The saved calculations show the recorded state probabilities, receipts and committed capital used by the EV rule.",
         "unexamined", ["A paper replay applies the arithmetic under its assumptions. The identity follows from the definition of expectation."],
         ticket_evidence),
        ("coverage", "Capture coverage", ["evidence-quality", "t10-selection"],
         (f'{coverage["captured_games"]} of {coverage["tracked_games"]} tracked games had an eligible frozen T−10 capture.'
          + (f' Another {coverage["reconstructed_games"]} were calculated retrospectively from original responses received in the T−10 window; these are not original EV captures.'
             if coverage.get("reconstructed_games") else "")),
         "support" if summary["validity"] == "tracked_captures_only" else "inconclusive",
         ["The expected league-wide population and untracked games are unknown.",
          "Missing captures and incomplete source returns limit what this run can examine."], capture_evidence),
        ("sizing", "Paper selection and sizing", ["t10-selection", "fee-sizing"],
         (f'{selected["count"]} paper trades selected with at most one trade per game.' if ranked else
          f'{selected["count"]} tickets qualified across {selected["unique_games"]} games in All qualifying venues.'),
         "support" if selected["count"] else "unexamined",
         ["The replay documents which branch ran. Independent checks are needed to verify the calculation.",
          "Every ticket uses a modeled amount and captured price. Execution and venue settlement remain unverified."],
         ticket_evidence),
        ("returns", "Repeated profitability", ["positive-net-returns"],
         "This pipeline replay leaves repeated net returns and the 12-month risk objective unexamined.",
         "unexamined", ["A retrospective day does not establish representative return behavior.",
                        "Finite capital, fill and dependence assumptions are still open."],
         [dict(label="Pipeline run and limitations", run_id=run_id)]),
    )
    linked = set()
    for key, title, claim_ids, statement, disposition, limitations, evidence in rows:
        claim_ids = [claim for claim in claim_ids if claim in definition["claim_ids"]]
        if not claim_ids:
            continue
        linked.update(claim_ids)
        identity = hashed([run_id, key])
        payload = dict(definition_version=definition["version"], title=title, statement=statement,
                       disposition=disposition, claim_ids=claim_ids, limitations=limitations, evidence=evidence)
        yield identity, hashed([identity, payload]), payload
    unsupported = sorted(set(definition["claim_ids"]) - linked)
    if unsupported:
        identity = hashed([run_id, "unexamined"])
        payload = dict(definition_version=definition["version"], title="Claims left unexamined",
            statement="This replay produced no specific finding for these selected claims.",
            disposition="unexamined", claim_ids=unsupported, limitations=["The replay evaluates the recorded template policy."],
            evidence=[dict(label="Run population and evaluation", run_id=run_id)])
        yield identity, hashed([identity, payload]), payload

def _unchanged_recovery_run(db, day, definition, *, population=None):
    """Reopen an unchanged, terminal opportunity record without decoding quotes.

    Applies to the versioned recovery and verified D1 opportunity projections.
    Any scope, schedule, task, checkpoint or attempt change requires a new
    calculation. Deadline passage changes a pending report even without writes.
    """
    policy = definition["policy"]
    legacy = (definition.get("designation") == "retrospective_raw_recovery"
              and policy.get("recovery_version") == "raw-t10-opportunity-recovery-1")
    if (not legacy and population is None) or policy.get("defer_results") is not True:
        return None
    previous = db.execute("""SELECT id,payload FROM public.research_workspace_run
        WHERE definition_version=%s AND game_date=%s ORDER BY observed_at DESC,id LIMIT 1""",
        (definition["version"], day)).fetchone()
    if not previous:
        return None
    saved = {g["game_id"]:g for g in previous["payload"]["report"]["games"] if g["status"] != "no_task"}
    current = list(db.execute("""SELECT g.*,t.state AS task_state,t.schedule_id AS task_schedule_id,
        t.target_at,t.deadline_at,t.last_reason FROM public.ev_experiment_game g
        JOIN public.ev_experiment_task t ON t.game_id=g.id AND t.checkpoint='late'
        WHERE g.event->>'league'=%s AND
        ((g.event->>'starts_at')::timestamptz AT TIME ZONE 'America/New_York')::date=%s::date""",
        (policy["league"], day)))
    if population is not None:
        allowed = {row.get("provider_event_id") for row in population["games"] if mens_d1.in_paper_cohort(row)}
        current = [game for game in current if game["event"]["source_event_id"] in allowed]
    if set(saved) != {g["id"] for g in current}:
        return None
    attempts = {row["game_id"]:row["ids"] for row in db.execute("""SELECT game_id,
        array_agg(id ORDER BY recorded_at,id) AS ids FROM public.ev_experiment_record
        WHERE game_id=ANY(%s) AND kind='attempt' AND checkpoint='late' GROUP BY game_id""", (list(saved),))}
    now = datetime.now(timezone.utc)
    for game in current:
        prior = saved[game["id"]]
        if (legacy and (game["task_state"] not in ("captured", "refused", "missed") or game["deadline_at"] >= now)
                or game["baseline_correction_id"]
                or game["schedule_id"] != prior["schedule_id"]
                or game["task_schedule_id"] != game["schedule_id"]
                or game["event"]["title"] != prior["title"]
                or game["event"]["starts_at"] != prior["starts_at"]
                or game["target_at"] != stamp(prior["target_at"])
                or game["deadline_at"] != stamp(prior["deadline_at"])
                or attempts.get(game["id"], []) != prior["attempt_ids"]):
            return None
        if prior["status"] == "reconstructed":
            if (game["late_id"] is not None or game["task_state"] != prior["original_capture_status"]
                    or policy.get("recovered_checkpoints", {}).get(game["id"]) != prior["checkpoint_id"]):
                return None
        else:
            state, reason = game["task_state"], game["last_reason"]
            if state in ("pending", "claimed") and game["deadline_at"] < now:
                state, reason = "missed", "capture_window_closed"
            if (state != prior["status"] or game["late_id"] != prior["checkpoint_id"]
                    or not legacy and state != "captured" and reason != prior["reason"]):
                return None
    return previous["id"]

def replay(db, day, definition_version, values, *, registration=None):
    """Use a stable evidence snapshot, then publish the definition and run atomically."""
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        population = None
        if definition_version == mens_d1.DAILY:
            if values or registration:
                raise SelectionError("Daily coverage uses the published paper policy.")
            parent = _definition(db, PILOT_VERSION)
            population = mens_d1.daily_population(db, day)
            if population is None:
                raise SelectionError("This date has no retained occurrence evidence. Review the date in Data.")
            recovery = mens_d1.daily_recovery(db, day, population)
            definition = mens_d1.definition(mens_d1.template(parent), population, mens_d1.RECONCILED,
                                            recovery=recovery)
        else:
            parent = _definition(db, definition_version)
            if parent["policy"].get("scope") == mens_d1.SCOPE:
                if values or registration:
                    raise SelectionError("This saved scope and policy are fixed.")
                record = db.execute("""SELECT id FROM public.research_workspace_run
                    WHERE definition_version=%s AND game_date=%s ORDER BY observed_at DESC,id LIMIT 1""",
                    (parent["version"], day)).fetchone()
                if record:
                    return run_detail(db, record["id"])
                raise UnknownSelection("This scoped definition belongs to a different game date.")
            definition = _changed_definition(parent, values)
            if registration:
                definition = _register_definition(db, parent, definition, registration)
        existing = _unchanged_recovery_run(db, day, definition, population=population)
        if existing:
            return run_detail(db, existing)
        report = reports.report(db, day, evidence=True, policy=definition["policy"], population=population)
    return _publish(db, day, parent, definition, report)

def correct_mens_d1_recovery(db):
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        original = _run(db, mens_d1.ORIGINAL_RUN)
        parent = _definition(db, original["definition_version"])
        day = original["game_date"].isoformat()
        population = mens_d1.retained_population(db, original)
        definition = mens_d1.definition(parent, population, mens_d1.RECOVERY)
        record = db.execute("""SELECT id FROM public.research_workspace_run
            WHERE definition_version=%s AND game_date=%s LIMIT 1""", (definition["version"], day)).fetchone()
        if record:
            return run_detail(db, record["id"])
        report = reports.replay_retained(db, day, definition["policy"], population, original)
    return _publish(db, day, parent, definition, report)

def save_mens_d1_provider_snapshot(db, day):
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        parent = _definition(db, PILOT_VERSION)
        population = mens_d1.retained_provider_population(db, day)
        if population is None:
            raise SelectionError("No odds-provider game observations were retained on this date.")
        recovery = mens_d1.daily_recovery(db, day, population)
        definition = mens_d1.definition(mens_d1.template(parent), population, mens_d1.RETAINED, recovery=recovery)
        existing = _unchanged_recovery_run(db, day, definition, population=population)
        if existing:
            return run_detail(db, existing)
        report = reports.report(db, day, evidence=True, policy=definition["policy"], population=population)
    return _publish(db, day, parent, definition, report)

def _publish(db, day, parent, definition, report, *, details=True):
    document = _compact_report(report)
    revision = hashed(dict(document, report={k: v for k, v in report.items() if k != "as_of"}))
    run_id = hashed([definition["version"], day, revision])
    summary = _summary(report, definition["title"])
    findings = list(_finding_payloads(run_id, definition, report, summary))

    with db.transaction():
        records._writer_lock(db)
        if db.execute("SELECT 1 FROM public.research_workspace_run WHERE id=%s", (run_id,)).fetchone():
            return run_detail(db, run_id) if details else run_id
        create_definition = definition["version"] != parent["version"] and db.execute(
            "SELECT 1 FROM public.research_workspace_definition WHERE version=%s",
            (definition["version"],)).fetchone() is None
        definition_body = {k: v for k, v in definition.items() if k not in ("version", "id", "supersedes", "recorded_at")}
        document_bytes = len(encoded(document)) + len(encoded(summary))
        _admit(db, document_bytes + sum(len(encoded(item[2])) for item in findings)
               + (len(encoded(definition_body)) if create_definition else 0))
        if create_definition:
            db.execute("""INSERT INTO public.research_workspace_definition
                (version,id,supersedes,payload_bytes,payload) VALUES (%s,%s,%s,%s,%s)""",
                (definition["version"], definition["id"], definition["supersedes"],
                 len(encoded(definition_body)), Jsonb(definition_body)))
        if definition.get("campaign_id"):
            prior = db.execute("""SELECT r.id FROM public.research_workspace_run r
                JOIN public.research_workspace_definition d ON r.definition_version=d.version
                WHERE r.game_date=%s AND d.payload->>'campaign_id'=%s
                AND COALESCE(d.payload->>'sizing_mode','kelly')=%s
                ORDER BY r.recorded_at DESC,r.id LIMIT 1""",
                (day, definition["campaign_id"], definition.get("sizing_mode", "kelly"))).fetchone()
        elif definition.get("designation") == mens_d1.RECONCILED:
            prior = db.execute("""SELECT r.id FROM public.research_workspace_run r
                JOIN public.research_workspace_definition d ON r.definition_version=d.version
                WHERE r.game_date=%s AND r.observed_at<=%s AND d.payload->>'designation'=ANY(%s)
                ORDER BY r.observed_at DESC,r.id LIMIT 1""", (day, report["as_of"],
                [mens_d1.RECONCILED, mens_d1.DAILY_DESIGNATION, mens_d1.RETAINED, mens_d1.RECOVERY])).fetchone()
        else:
            prior = db.execute("""SELECT id FROM public.research_workspace_run
                WHERE definition_version=%s AND game_date=%s AND observed_at<=%s
                ORDER BY observed_at DESC,id LIMIT 1""", (definition["version"], day, report["as_of"])).fetchone()
        db.execute("""INSERT INTO public.research_workspace_run
            (id,definition_version,game_date,report_revision,observed_at,supersedes,summary,payload_bytes,payload)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (run_id, definition["version"], day, revision, report["as_of"], prior["id"] if prior else None,
             Jsonb(summary), document_bytes, Jsonb(document)))
        from app.research import result_scope

        for game_id in {ticket['game_id'] for ticket in
                        document['report']['portfolios']['all_venues']['tickets']}:
            result_scope.schedule(db, game_id)
        with db.cursor() as cursor:
            cursor.executemany("""INSERT INTO public.research_workspace_finding
                (version,id,run_id,payload_bytes,payload) VALUES (%s,%s,%s,%s,%s)""",
                [(version, identity, run_id, len(encoded(payload)), Jsonb(payload))
                 for identity, version, payload in findings])
    return run_detail(db, run_id) if details else run_id
