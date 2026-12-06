"""Read and export versioned sporting grades for one immutable paper run."""

from urllib.parse import urlencode

from app.collection import original_receipts
from app.research import experiment, paper_campaigns, paper_report_stats, workspace
from app.storage import paper_report_archive
from app.storage.store import hashed
from .pipeline import serial

BASE = "/api/research/workspace"
SCHEMA = "predict-paper-results-view-1"
VARIANTS = ("best_venue", "all_venues")
EXPORTS = ("report", "games", "trades")


def read(db, run_id, *, variant, version_id, status_only):
    run = db.execute("""SELECT id, report_revision, game_date, payload#>'{report,policy}' policy,
        public.paper_result_is_run(payload) AS paper
        FROM public.research_workspace_run WHERE id=%s""", (run_id,)).fetchone()
    if run is None or not run["paper"]:
        raise workspace.UnknownSelection("Unknown saved paper run.")
    policy = run["policy"] or {}
    versioned_sizing = "sizing_mode" in policy
    if versioned_sizing and variant not in policy["portfolios"]:
        raise workspace.SelectionError("Choose a portfolio saved for this experiment.")
    try:
        state = paper_report_archive.read(db, run_id, result_id=version_id, status_only=status_only)
    except KeyError:
        raise workspace.UnknownSelection("Unknown result version for this paper run.") from None

    state = state or {}
    current = state.get("latest_result_id")
    version = state.get("version")
    report = state.get("report")
    status = state.get("state", "archived_unpublished")
    reason = ("Historical grading stopped before the last update. Showing the saved version."
              if version else "No result was published before historical grading ended."
              ) if state.get("pending") or state.get("error") or not version else None
    links = {}
    quality = None
    if version:
        path = f"{BASE}/runs/{run_id}/results"
        links = {name: path + "?" + urlencode(dict(version=version["id"], variant=variant, export=name))
                 for name in EXPORTS}
    if report:
        config = db.execute("""SELECT c.payload FROM public.paper_campaign c
            JOIN public.research_workspace_definition d ON d.payload->>'campaign_id'=c.id
            JOIN public.research_workspace_run r ON r.definition_version=d.version
            WHERE r.id=%s""", (run_id,)).fetchone()
        if config:
            settings = config["payload"]
            document = (paper_campaigns.snapshot_document(db, run_id) if versioned_sizing else
                        workspace._run(db, run_id)["payload"])
            tickets = paper_campaigns.analysis_tickets(document, report)
            quality = paper_campaigns.quality(tickets, settings["bucket_edges"], variant,
                                              inputs=version["id"], portfolio_rule=settings.get("portfolio_rule"))
            odds_edges = settings.get("odds_bucket_edges", paper_campaigns.DEFAULT_ODDS_EDGES)
            report = dict(report, portfolios={name: dict(portfolio,
                odds_buckets=paper_campaigns.odds_buckets(portfolio["tickets"], odds_edges))
                for name, portfolio in report["portfolios"].items()})
    if report and versioned_sizing:
        portfolio_status = paper_report_stats.portfolio_status(report, variant)
        status = portfolio_status
        report = dict(report, status=portfolio_status,
                      portfolios={name: report["portfolios"][name] for name in policy["portfolios"]})
    return serial(dict(schema=SCHEMA, run_id=run_id, date=run["game_date"],
        report_revision=run["report_revision"], variant=variant,
        status=dict(state=status, reason=reason, stale=False, updated_at=state.get("updated_at"),
                    latest_version=current),
        version=version, versions=state.get("versions", []), report=report, quality=quality, links=links,
        provider_requests=0, orders_submitted=0))


def export(view, kind):
    """Use the persisted version and selected rows without including live queue state."""
    report = view["report"]
    variant = view["variant"]
    result = {name: view[name] for name in ("run_id", "date", "report_revision", "version",
                                            "provider_requests", "orders_submitted")}
    result.update(schema=SCHEMA, export=kind, variant=variant)
    if "sizing_policy" in report:
        result["sizing_policy"] = report["sizing_policy"]
    if kind == "report":
        result["report"] = report
        if view.get("quality") is not None:
            result["quality"] = view["quality"]
    elif kind == "games":
        by_game = report["portfolios"][variant]["by_game"]
        result["rows"] = [dict(game, totals=by_game[game["game_id"]]
                              if game.get("capture_status", "captured") in paper_report_stats.CAPTURED else None)
                          for game in report["games"]]
    else:
        result["rows"] = report["portfolios"][variant]["tickets"]
    result["manifest"] = dict(bundle_sha256=hashed(result))
    return result


def original_result(db, identity):
    row = db.execute("""SELECT 1 FROM public.ev_experiment_record r
        JOIN public.ev_experiment_game g ON g.id=r.game_id
        WHERE r.id=%s AND r.kind='outcome' AND g.provider='sportsgameodds'""", (identity,)).fetchone()
    digest = None
    if row is not None:
        index = experiment._closure(db, [identity])
        data = experiment._value(index[identity], index)["data"]
        digest = (data.get("source_result") or {}).get("receipt_sha256") or data.get("receipt_sha256")
    else:
        legacy = db.execute("""SELECT payload FROM public.research_record WHERE id=%s
            AND kind='sporting' AND public.paper_result_sgo_event(payload) IS NOT NULL""", (identity,)).fetchone()
        if legacy is not None:
            data = legacy["payload"]
            source = (data.get("data") or {}).get("source_result") or data.get("source_result") or {}
            digest = source.get("receipt_sha256")
    body = original_receipts.read_by_digest(digest)
    if body is not None:
        return digest, body
    raise workspace.UnknownSelection("Original provider result response was not retained.")
