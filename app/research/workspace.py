"""Append-only research definitions, runs and findings over retained evidence."""

from collections import Counter
from datetime import date
from fractions import Fraction
import json
import re


from app.storage import payload_codec
from app.storage.experiment_depth import NATIVE_CAMPAIGN_POLICY
from app.storage.store import ROOT, hashed
from . import experiment, mens_d1, paper, paper_evidence, records
from .ev_movement import _role

SCHEMA = "predict-research-workspace-1"
PILOT_VERSION = "ncaab-t10-paper-v1"
PILOT_DAY = paper.POLICY["default_date"]
ASSUMPTIONS = ("minimum_ev", "reference_bankroll_usd", "kelly_multiplier")
HASH = re.compile(r"[0-9a-f]{64}")


class SelectionError(ValueError):
    """An authored workspace validation error safe to display to the owner."""


class UnknownSelection(SelectionError):
    pass


class ReplayAdmissionError(SelectionError):
    """A safe, durable replay disposition produced by a storage guard."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def game_day(value):
    try:
        if date.fromisoformat(value).isoformat() == value:
            return value
    except (TypeError, ValueError):
        pass
    raise SelectionError("Use an Eastern game date in YYYY-MM-DD format.")


def assumptions(values):
    if not isinstance(values, dict) or set(values) - set(ASSUMPTIONS):
        raise SelectionError("Choose a screening EV, sizing reference, or Kelly fraction.")
    normalized = {}
    for key, raw in values.items():
        if not isinstance(raw, str) or not re.fullmatch(r"(?:\d{1,12}(?:\.\d{1,12})?|\.\d{1,12}|\d{1,12}/\d{1,12})", raw):
            raise SelectionError("Use decimal or fraction strings for replay assumptions.")
        try:
            value = Fraction(raw)
        except (ValueError, ZeroDivisionError):
            raise SelectionError("Use a valid decimal or fraction for each replay assumption.") from None
        if value <= 0 or key == "kelly_multiplier" and value > 1:
            raise SelectionError("Use positive replay assumptions and a Kelly fraction no greater than one.")
        normalized[key] = str(value)
    return normalized


def _record(row):
    result = dict(row["payload"], id=row["id"], version=row["version"],
                  recorded_at=row["recorded_at"].isoformat())
    if "supersedes" in row:
        result["supersedes"] = row["supersedes"]
    if "run_id" in row:
        result["run_id"] = row["run_id"]
    return result


def _definition(db, version):
    row = db.execute("SELECT * FROM public.research_workspace_definition WHERE version=%s", (version,)).fetchone()
    if row is None:
        raise UnknownSelection("Unknown experiment definition version.")
    return _record(row)


def _run_summary(row):
    return dict(row["summary"], id=row["id"], date=row["game_date"].isoformat(),
                created_at=row["recorded_at"].isoformat(), as_of=row["observed_at"].isoformat(),
                supersedes=row["supersedes"], definition_version=row["definition_version"],
                report_revision=row["report_revision"])


def index(db):
    from . import paper_campaigns
    catalog = list(db.execute("""SELECT * FROM public.research_workspace_catalog
        ORDER BY recorded_at,version"""))
    definitions = [_record(row) for row in db.execute("""SELECT * FROM public.research_workspace_definition
        ORDER BY recorded_at DESC,version""")]
    pilot = next(definition for definition in definitions if definition["version"] == PILOT_VERSION)
    runs = [_run_summary(row) for row in db.execute("""SELECT id,game_date,recorded_at,observed_at,supersedes,
        definition_version,report_revision,summary FROM public.research_workspace_run
        ORDER BY observed_at DESC,id""")]
    findings = [_record(row) for row in db.execute("""SELECT * FROM public.research_workspace_finding
        ORDER BY recorded_at DESC,version""")]
    # Date keys come from the retained checkpoint owner, independently of saved analyses.
    available = list(db.execute("""SELECT
        ((g.event->>'starts_at')::timestamptz AT TIME ZONE 'America/New_York')::date::text AS date,
        count(*) AS tracked_games,
        count(*) FILTER (WHERE g.late_id IS NOT NULL AND t.state='captured'
            AND t.schedule_id=g.schedule_id) AS captured_games
        FROM public.ev_experiment_game g
        LEFT JOIN public.ev_experiment_task t ON t.game_id=g.id AND t.checkpoint='late'
        WHERE g.event->>'league'=%s AND g.state<>'paper_only' GROUP BY 1 ORDER BY 1 DESC""",
        (pilot["policy"]["league"],)))
    return dict(schema=SCHEMA, pilot=dict(date=PILOT_DAY, title=pilot["title"], definition_version=PILOT_VERSION),
        theories=[_record(row) for row in catalog if row["kind"] == "theory"],
        claims=[_record(row) for row in catalog if row["kind"] == "claim"],
        definitions=definitions, mens_d1_template=mens_d1.template(pilot),
        runs=runs, findings=findings, available_dates=available, campaigns=paper_campaigns.index(db),
        provider_requests=0, orders_submitted=0)


def _sized_calculation(witness):
    if "sized_calculation" in witness:
        return witness["sized_calculation"]
    return json.loads(payload_codec.decode(witness["encoded_calculation"]))


def _admit(db, size):
    from app.collection.current_storage_policy import SQL_BYTE_CAP, require_disk_space, sql_usage

    if size > records.EVALUATION_RECORD_BYTE_CAP:
        raise ReplayAdmissionError('replay_evaluation_size_limit',
                                   'The replay exceeds the saved research evaluation size limit.')
    used = records.retention_usage(db, protect_late=True)
    append_runway = experiment.sql_runway_bytes(size)
    if used["total"] + used["reserved"] + append_runway > records.TOTAL_BYTE_CAP:
        raise ReplayAdmissionError('replay_research_retention_full',
                                   'Research retention is full. Existing captures and saved runs were preserved.')
    if sql_usage(db) + append_runway > SQL_BYTE_CAP:
        raise ReplayAdmissionError('replay_database_storage_limit',
                                   'Database storage has insufficient runway for this replay.')
    require_disk_space(ROOT / ".local/postgres", append_bytes=size * 3)


def _run(db, run_id):
    row = db.execute("SELECT * FROM public.research_workspace_run WHERE id=%s", (run_id,)).fetchone()
    if row is None:
        raise UnknownSelection("Unknown saved research run.")
    return row


def _run_comparison(before, after, prior_id):
    def change(old, new):
        return dict(before=old, after=new, delta=new - old if old is not None and new is not None else None)

    def counts(old, new):
        return {key:change(old.get(key, 0), new.get(key, 0)) for key in sorted(set(old) | set(new))}

    def offers(report):
        observed = [game.get("observed_offer_count") for game in report["games"]
                    if game["status"] in ("captured", "reconstructed")]
        return None if None in observed else sum(observed)

    def game_identities(report):
        population = report.get("population") or {}
        by_game = {game["game_id"]: game.get("provider_event_id") or game.get("occurrence_id")
                   for game in population.get("games", []) if game.get("game_id")}
        return {by_game.get(game["game_id"]) or game["game_id"]:game for game in report["games"]}

    old_games, new_games = game_identities(before), game_identities(after)
    variants = {}
    for name, new in after["portfolios"].items():
        old = before["portfolios"][name]
        turnover = dict(before=old["turnover_usd"], after=new["turnover_usd"],
                        delta=paper.money(Fraction(new["turnover_usd"]) - Fraction(old["turnover_usd"])))
        variants[name] = dict(tickets=change(old["count"], new["count"]), turnover_usd=turnover)
    return dict(prior_run_id=prior_id, games=change(len(old_games), len(new_games)),
        added_games=[new_games[key]["title"] for key in sorted(new_games.keys() - old_games.keys())],
        removed_games=[old_games[key]["title"] for key in sorted(old_games.keys() - new_games.keys())],
        captures=counts(Counter(game["status"] for game in before["games"]),
                        Counter(game["status"] for game in after["games"])),
        offers=change(offers(before), offers(after)), exclusions=counts(before["exclusions"], after["exclusions"]),
        variants=variants)


def run_detail(db, run_id, *, export=False):
    row = _run(db, run_id)
    definition = _definition(db, row["definition_version"])
    findings = [_record(value) for value in db.execute("""SELECT * FROM public.research_workspace_finding
        WHERE run_id=%s ORDER BY recorded_at,version""", (run_id,))]
    report = row["payload"]["report"]
    result = dict(schema=SCHEMA, run=_run_summary(row), definition=definition, findings=findings, report=report,
                  provider_requests=0, orders_submitted=0)
    if definition.get("campaign_snapshot"):
        from .paper_campaigns import sizing_run_detail

        result.update(sizing_run_detail(db, row, definition, report))
    if not export and report["policy"].get("depth_policy") == NATIVE_CAMPAIGN_POLICY:
        from . import paper_venue_coverage

        portfolios = report["portfolios"]
        games = list(paper_venue_coverage.game_rows(
            report["games"], portfolios["all_venues"]["tickets"], portfolios["best_venue"]["tickets"]))
        result["venue_coverage"] = dict(summary=paper_venue_coverage.summarize(games), games=games)
    if definition.get("designation") == mens_d1.RECONCILED and row["supersedes"]:
        prior = db.execute("SELECT payload->'report' report FROM public.research_workspace_run WHERE id=%s",
                           (row["supersedes"],)).fetchone()["report"]
        result["comparison"] = _run_comparison(prior, report, row["supersedes"])
    if export:
        result["witnesses"] = {identity:dict({key: witness[key] for key in ('offer_index', 'native_contract_id') if key in witness},
                                             sized_calculation=_sized_calculation(witness))
                               for identity, witness in row["payload"]["witnesses"].items()}
        if report["policy"].get("depth_policy"):
            from app.storage import experiment_depth

            result["depth_receipts"] = experiment_depth.read_ids(db, set(report["policy"]["depth_receipts"].values()))
        if definition.get("official_shadow_attachment"):
            result["official_shadow_export"] = official_shadow_url(run_id, "{game_id}")
        claims = list(db.execute("""SELECT * FROM public.research_workspace_catalog
            WHERE version=ANY(%s) ORDER BY version""", (definition["claim_versions"],)))
        result["claims"] = [_record(claim) for claim in claims]
        result["manifest"] = dict(bundle_sha256=hashed(result),
            exact_sources="/api/research/workspace/runs/" + run_id + "/evidence/{game_id}?export=1")
    return result


def official_shadow_url(run_id, game_id):
    return f"/api/research/workspace/runs/{run_id}/official-shadow/{game_id}"


def official_shadow_export(db, run_id, game_id):
    """Return the optional evidence pinned to this saved run and game."""
    from app.storage import experiment_depth
    from . import paper_depth

    row = _run(db, run_id)
    report = row["payload"]["report"]
    game = next((entry for entry in report["games"] if entry["game_id"] == game_id), None)
    if game is None:
        raise UnknownSelection("Unknown game in this saved run.")
    if report['policy'].get('depth_policy') == paper_depth.NATIVE_CAMPAIGN_POLICY:
        shadow = _native_book_evidence(db, game)
        value = dict(run_id=run_id, game_id=game_id, checkpoint_id=game['checkpoint_id'],
                     policy=paper_depth.NATIVE_CAMPAIGN_POLICY, provider_requests=0, orders_submitted=0,
                     status=game.get('native_depth_status') or game['status'], shadow_receipt=shadow)
        return dict(value, evidence_sha256=hashed(value))
    if legacy := report.get("official_shadow_replay"):
        decision = next((item for item in legacy["decisions"] if item["game_id"] == game_id), None)
        if decision:
            return dict(run_id=run_id, decision=decision, policy=legacy["policy"],
                        provider_requests=0, orders_submitted=0)
    refs = paper_depth.saved_shadows(db, run_id)
    ref = (refs or {}).get(game_id)
    if not ref:
        status = "shadow_attachment_unavailable" if refs is None else "shadow_evidence_unavailable"
        if not game.get("depth_receipt_id"):
            status = "original_decision_receipt_unavailable"
        return dict(run_id=run_id, game_id=game_id, status=status, provider_requests=0, orders_submitted=0)
    original = experiment_depth.read_ids(db, [ref["depth_receipt_id"]])[ref["depth_receipt_id"]]
    result = dict(paper_depth.official_shadow(db, game, original, ref), run_id=run_id,
                  provider_requests=0, orders_submitted=0)
    result["evidence_sha256"] = hashed(result)
    return result


def offer_export_plan(db, run_id):
    """Find the immutable games, policy and selected offer indices for this run."""
    row = _run(db, run_id)
    report = row["payload"]["report"]
    policy = report["policy"]
    if not (report.get("population") or policy.get("leagues")):
        raise UnknownSelection("Select a dated campaign or men’s D1 analysis to export its observed offers.")
    witnesses = row["payload"]["witnesses"]
    selected = {name: {(ticket["game_id"], witnesses[ticket["id"]]["offer_index"]):ticket["id"]
                       for ticket in portfolio["tickets"]} for name, portfolio in report["portfolios"].items()}
    fields = dict(date=report["date"], as_of=report["as_of"], run_id=run_id,
                  report_revision=row["report_revision"], minimum_ev=policy["minimum_ev"],
                  provider_requests=0, orders_submitted=0)
    if policy.get("leagues"):
        fields.update(scope=policy["scope"], leagues=policy["leagues"])
    if policy.get("sizing_mode"):
        fields["sizing"] = {key: policy[key] for key in (
            "sizing_mode", "sizing_rule", "target_profit_usd", "kelly_multiplier", "reference_bankroll_usd",
            "minimum_stake_usd", "portfolio_rule", "portfolios", "market_scope", "alternate_odds_below",
            "depth_policy", "depth_execution_version", "prospective_start_at", "decision_before"
        ) if key in policy}
    if policy.get("portfolio_rule") in (paper.MAIN_FIRST_ONE_PER_GAME, paper.MAIN_FIRST_SIDE_AND_TOTAL):
        selected["portfolio_selection"] = {
            (ticket["game_id"], witnesses[ticket["id"]]["offer_index"]): ticket["portfolio_selection"]
            for name in ("all_venues", "best_venue") for ticket in report["portfolios"][name]["tickets"]}
    return fields, report["games"], selected


def offer_export_game(db, game, minimum, selected, *, sizing=None):
    from .market_census import offer_rows, read_summaries, summarize_coverage
    from . import paper_depth

    entry = {key:game.get(key) for key in ("game_id", "title", "status", "checkpoint_id", "exclusions")}
    if "league" in game:
        entry["league"] = game["league"]
    if sizing and sizing.get('depth_policy') == paper_depth.NATIVE_CAMPAIGN_POLICY:
        shadow = _native_book_evidence(db, game)
        entry.update(native_depth_status=game.get('native_depth_status'),
                     native_depth_receipt_id=game.get('native_depth_receipt_id'),
                     source_gaps=game.get('native_source_gaps'))
        if not shadow:
            return dict(entry, offers=None)
        prefix = game['game_id']
        offers = []
        for position, (contract_id, value) in enumerate(sorted(shadow['official_shadow']['candidates'].items())):
            key = prefix, position
            offers.append(dict(native_contract_id=contract_id, offer_index=position, **value,
                               selected_tickets={name: selected[name][key] for name in sizing['portfolios']
                                                 if key in selected[name]},
                               portfolio_selection=selected['portfolio_selection'].get(key)))
        return dict(entry, decision_at=shadow['target_at'], offers=offers)
    if "depth_comparison" in game:
        entry.update(depth_comparison=game["depth_comparison"], depth_receipt_id=game["depth_receipt_id"])
    if game["status"] not in ("captured", "reconstructed"):
        return dict(entry, offers=None)
    identity = game["checkpoint_id"]
    index = experiment._closure(db, [identity])
    checkpoint = experiment._value(index[identity], index)
    at = checkpoint["received_at"] if game["status"] == "reconstructed" else experiment.clock(index[identity]["recorded_at"])
    offers = offer_rows(checkpoint, game_id=game["game_id"], minimum=minimum, at=at)
    sizing_exclusions = {item["offer_index"]: item for item in game.get("sizing_exclusions", ())}
    depth = {item["offer_index"]: item["depth"] for item in game.get("depth_candidates", ())}
    portfolios = sizing.get("portfolios", selected) if sizing else selected
    selection_evidence = selected.get("portfolio_selection")
    show_line_role = selection_evidence is not None or (sizing and sizing.get("market_scope"))
    for offer in offers:
        position = offer["offer_index"]
        key = game["game_id"], position
        offer["selected_tickets"] = {name: selected[name][key] for name in portfolios if key in selected[name]}
        if show_line_role:
            offer["source_line_role"] = _role(checkpoint["snapshot"]["offers"][position]["record"])
        if selection_evidence is not None and key in selection_evidence:
            offer["portfolio_selection"] = selection_evidence[key]
        if position in depth:
            offer["depth"] = depth[position]
        if sizing and position in sizing_exclusions:
            failure = sizing_exclusions[position]
            offer["sizing"] = dict(state="excluded", **{name: failure[name] for name in (
                "frozen_quote_id", "reason", "cash_commitment_usd", "minimum_stake_usd", "sized_ev"
            ) if name in failure})
        elif sizing and key in selected["all_venues"]:
            offer["sizing"] = dict(state="qualified",
                                   frozen_quote_id=hashed([identity, position, offer["exact_bet_id"]]))
    summary = summarize_coverage(game.get("coverage"), derived=read_summaries(db, [identity]).get(identity))
    return dict(entry, receipt_sha256=checkpoint["snapshot"].get("receipt_sha256"), decision_at=at,
                market_summary=summary, offers=offers)


def offer_export(db, run_id):
    fields, games, selected = offer_export_plan(db, run_id)
    value = dict(fields, games=[offer_export_game(db, game, fields["minimum_ev"], selected,
                                                sizing=fields.get("sizing")) for game in games])
    return dict(value, evidence_sha256=hashed(value))


def _game(report, game_id):
    for game in report["games"]:
        if game["game_id"] == game_id:
            return game
    raise UnknownSelection("Unknown game in this saved run.")


def _native_book_evidence(db, game):
    from app.storage import experiment_depth

    if identity := game.get('native_depth_receipt_id'):
        return experiment_depth.read_shadow_ids(db, [identity])[identity]
    return None


def _source_links(run_id, game_id):
    url = f"/api/research/workspace/runs/{run_id}/evidence/{game_id}"
    return dict(inspect=url, export=url + "?export=1", raw=url + "?raw=1")


def ticket_detail(db, run_id, ticket_id):
    row = _run(db, run_id)
    document = row["payload"]
    witness = document["witnesses"].get(ticket_id)
    if witness is None:
        raise UnknownSelection("Unknown ticket in this saved run.")
    report = document["report"]
    portfolio = report["portfolios"]["all_venues"]
    ticket = next(t for t in portfolio["tickets"] if t["id"] == ticket_id)
    if portfolio.get("candidate_pool_only"):
        ticket = next((t for t in report["portfolios"]["best_venue"]["tickets"] if t["id"] == ticket_id), ticket)
    game = _game(report, ticket["game_id"])
    checkpoint_id, outcome_id = game["checkpoint_id"], game["outcome_id"]
    index = experiment._closure(db, [key for key in (checkpoint_id, outcome_id) if key])
    checkpoint = experiment._value(index[checkpoint_id], index)
    outcome = dict(experiment._value(index[outcome_id], index), id=outcome_id) if outcome_id else None
    calculated = _sized_calculation(witness)
    links = _source_links(run_id, game["game_id"])
    if native_id := witness.get('native_contract_id'):
        from . import paper_native

        native = _native_book_evidence(db, game)
        candidate = native['official_shadow']['candidates'][native_id]
        original_offer = paper_native.original_offer(candidate)
        links['official_depth'] = official_shadow_url(run_id, game['game_id'])
    else:
        original_offer = checkpoint["snapshot"]["offers"][witness["offer_index"]]
    persisted_at = index[checkpoint_id]["recorded_at"].isoformat()
    trade = paper_evidence.inspect(ticket, checkpoint, original_offer, calculated, report["policy"])
    trade["clocks"]["persisted_at"] = persisted_at
    evidence = dict(checkpoint=dict(id=checkpoint_id, game_id=game["game_id"], revision=checkpoint_id,
        persisted_at=persisted_at,
        **{key: checkpoint.get(key) for key in ("target_at", "deadline_at", "requested_at", "received_at", "known_at", "source_kind", "recovery")}),
        trade=trade,
        sporting_result=outcome, original_offer=original_offer, sized_calculation=calculated, links=links)
    if "depth" in ticket:
        evidence["depth"] = dict(ticket["depth"], bundle_id=game["depth_receipt_id"])
        if native_id:
            evidence['depth'].update(native_contract_id=native_id, native_receipt_id=game['native_depth_receipt_id'])
    return dict(run=_run_summary(row), ticket=dict(ticket, witness=dict(original_offer=original_offer,
        sized_calculation=calculated)), evidence=evidence, provider_requests=0, orders_submitted=0)


def game_evidence(db, run_id, game_id, *, export=False):
    from app.collection.original_receipts import lookup

    row = _run(db, run_id)
    game = _game(row["payload"]["report"], game_id)
    checkpoint_id = game["checkpoint_id"]
    roots = [key for key in (game["schedule_id"], checkpoint_id, game["outcome_id"], *game["attempt_ids"]) if key]
    index = experiment._closure(db, roots)
    checkpoint = experiment._value(index[checkpoint_id], index) if checkpoint_id else None
    snapshot = checkpoint["snapshot"] if checkpoint else {}
    metadata = None
    if checkpoint:
        metadata = dict({k: v for k, v in checkpoint.items() if k != "snapshot"}, id=checkpoint_id,
                        persisted_at=index[checkpoint_id]["recorded_at"].isoformat())
    receipt = lookup(snapshot.get("receipt_sha256"))
    outcome = experiment._value(index[game["outcome_id"]], index) if game["outcome_id"] else None
    links = _source_links(run_id, game_id)
    if game.get('native_depth_receipt_id'):
        links['official_depth'] = official_shadow_url(run_id, game_id)
    result = dict(run=_run_summary(row), game=game, links=links,
        checkpoint=metadata,
        receipt_sha256=snapshot.get("receipt_sha256"), original_response=receipt,
        attempts=[dict(experiment._value(index[key], index), id=key) for key in game["attempt_ids"]],
        sporting_result=outcome, provider_requests=0, orders_submitted=0)
    if export:
        result.update(root_ids=roots, records=[dict(value, recorded_at=value["recorded_at"].isoformat())
                                               for value in index.values()])
        result["manifest"] = dict(bundle_sha256=hashed(result))
    return result


def raw_response(db, run_id, game_id):
    from app.collection.original_receipts import read

    value = game_evidence(db, run_id, game_id)
    receipt = value["original_response"]
    if receipt["state"] == "retained":
        candidates = [row for row in receipt["captures"] if row["state"] == "retained"]
        if candidates:
            metadata, body = read(candidates[-1]["id"])
            return metadata["receipt_sha256"], body
    raise UnknownSelection("Original provider response bytes are unavailable for this frozen capture.")
