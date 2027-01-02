"""Read-only availability report, observations and CSV over frozen evidence."""

import csv
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction as F
from io import StringIO
import json
import re
from tempfile import SpooledTemporaryFile

from app.collection.runtime_status import HEARTBEAT_SECONDS
from app.storage.paper_control import health as _health
from app.comparison.net_win import rounded_ev
from app.comparison.pregame_valuation import decimal_display
from app.storage.availability import SETTINGS, WINDOW
from app.storage.store import hashed, stamp
from app.storage.verified_paper import POLICY
from app.comparison.main_first import POLICY as MAIN_POLICY
from . import exchange_checks, market_opportunities, paper_diagnostics, verified_portfolio, verified_report
from .workspace import UnknownSelection

PAGE_SIZE = 25
VERIFICATIONS = ("combined", "exchange_only")
CONDITIONS = ("price_available", "sufficient_depth", "edge_survives", "timely")
DISPOSITIONS = (
    "confirmed",
    "price_moved",
    "insufficient_depth",
    "edge_below_threshold",
    "market_unavailable",
    "inconclusive",
    "late",
    "interrupted",
    "stopped",
    "pending",
    "checking",
)
CLOCKS = (
    "detected_at",
    "committed_at",
    "claimed_at",
    "sent_at",
    "response_at",
    "persisted_at",
)
TIMINGS = dict(
    queue_ms=("committed_at", "claimed_at"),
    dispatch_ms=("committed_at", "sent_at"),
    upstream_ms=("sent_at", "response_at"),
    result_ms=("committed_at", "persisted_at"),
)
CHECK_TIMINGS = dict(
    receipt_age_ms=("original_received_at", "detected_at"),
    evaluation_ms=("detected_at", "evaluated_at"),
    admission_ms=("evaluated_at", "committed_at"),
    detection_to_commit_ms=("detected_at", "committed_at"),
    sportsbook_after_receipt_ms=("sportsbook_received_at", "sportsbook_persisted_at"),
    sportsbook_pricing_ms=("sportsbook_pricing_started_at", "sportsbook_priced_at"),
    exchange_result_ms=("committed_at", "exchange_persisted_at"),
    sportsbook_dispatch_ms=("committed_at", "sportsbook_requested_at"),
    sportsbook_upstream_ms=("sportsbook_requested_at", "sportsbook_received_at"),
    sportsbook_result_ms=("committed_at", "sportsbook_persisted_at"),
)
MEASURES = (
    "best_price",
    "posted_odds",
    "effective_odds",
    "best_level_quantity",
    "available_native_quantity",
    "availability_is_lower_bound",
    "modeled_native_quantity",
    "modeled_average_price",
    "modeled_purchase_usd",
    "modeled_stake_usd",
    "modeled_entry_fee_usd",
    "modeled_settlement_fee_usd",
    "modeled_fee_usd",
    "modeled_win_profit_usd",
    "modeled_expected_profit_usd",
    "modeled_net_ev",
    "fee_revision",
    "fee_basis",
    "fee_coefficient",
    "version",
    "size_status",
)
COOLDOWN_FIELDS = exchange_checks.COOLDOWN
COLUMNS = (
    "id",
    "run_id",
    "revision",
    "selection_id",
    "episode",
    "offer_id",
    "main_classification",
    "main_decision",
    "evaluated_at",
    "quote_deadline",
    "sportsbook_delay",
    "sportsbook_pricing_started_at",
    "sportsbook_priced_at",
    "sportsbook_start",
    "change_reason",
    "venue",
    "game",
    "canonical_game_id",
    "sport",
    "league",
    "family",
    "selection_label",
    "line",
    "side",
    "line_role",
    "sportsbook_line_role",
    "kickoff",
    "market_id",
    "outcome_id",
    "native_side",
    "disposition",
    "reason",
    "flags",
    *CONDITIONS,
    *CLOCKS,
    *TIMINGS,
    "original_source_at",
    "original_received_at",
    "checked_source_at",
    "checked_received_at",
    "original_fair_probability",
    "checked_fair_probability",
    "original_fair_ev",
    "original_reference_book",
    "checked_reference_book",
    "reference_sampled_at",
    "original_receipt",
    "checked_receipt",
    *(f"{prefix}_{k}" for prefix in ("original", "checked") for k in MEASURES),
    "below_threshold_at",
    "stage",
    *(f"cooldown_{field}" for field in COOLDOWN_FIELDS),
    "period",
    "verification",
    "exchange_disposition",
    "exchange_reason",
    "exchange_timely",
    "exchange_sent_at",
    "exchange_response_at",
    "exchange_persisted_at",
    "sportsbook_status",
    "sportsbook_reason",
    "sportsbook_timely",
    "sportsbook_requested_at",
    "sportsbook_received_at",
    "sportsbook_persisted_at",
    "sportsbook_event_id",
    "sportsbook_request_id",
    "sportsbook_receipt_sha256",
    "sportsbook_credits",
    "sportsbook_http_status",
    "sportsbook_retry_at",
    "sportsbook_price_change",
    *CHECK_TIMINGS,
    "original_input_prices",
    "checked_input_prices",
    "sportsbook_attempted_prices",
    "original_modeled_net_ev_pct",
    "checked_modeled_net_ev_pct",
    "original_fair_ev_pct",
    *exchange_checks.COLUMNS,
)

# A superseded score drops out of both profit columns immediately. A closed
# score task explains missing grades without inventing a result or blocking
# a later correction from an ordinary receipt.
_CURRENT_GRADE = """
    CASE WHEN (p.grade->>'result_head_id') IS DISTINCT FROM g.outcome_id THEN NULL
         WHEN p.grade->>'state' IN ('win','loss','push','void') AND NOT EXISTS (
           SELECT 1 FROM public.ev_experiment_record proof WHERE proof.id=p.grade->>'outcome_id'
             AND proof.kind='outcome' AND proof.game_id=p.game_id
         ) THEN jsonb_build_object('state','unresolved','reason','inconsistent_grade_evidence')
         WHEN p.status='filled' AND COALESCE(p.grade->>'state','pending')='pending' THEN
           COALESCE((SELECT COALESCE(p.grade, jsonb_build_object()) ||
                       jsonb_build_object('state','unresolved','reason',
                           COALESCE(t.last_reason,t.state,'stopped_before_score_collection'))
                     FROM public.availability_run run
                     LEFT JOIN public.ev_experiment_task t ON t.game_id=p.game_id AND t.checkpoint='outcome'
                     WHERE run.id=p.run_id AND (t.state IN ('excluded','cancelled','exhausted','refused')
                         OR (t.game_id IS NULL AND run.stopped_at IS NOT NULL))), p.grade)
         ELSE p.grade END
"""

# Only the export needs both sets of sportsbook prices. The paginated report
# reads scalar evidence and Inspect loads the full snapshot for just one row.
_ROWS = """
SELECT o.id::text, o.run_id::text, o.selection_id, o.episode::text, o.venue, o.revision, o.change_reason,
       r.id AS offer_id, a.game_link->>'sgo_start' AS sportsbook_start,
       a.markets->>'revision_id' AS market_revision_id,
       a.markets->>'ev' AS markets_ev,
       a.markets->>'rule_id' AS rule_id, a.markets->'rules' AS paper_rules,
       (a.markets->>'purchase_range')::bool AS purchase_range,
       a.classification AS main_classification, c.decision AS main_decision,
       a.evaluated_at AS evaluated_at, o.deadline AS quote_deadline,
       c.sportsbook->>'pricing_started_at' AS sportsbook_pricing_started_at,
       c.sportsbook->>'priced_at' AS sportsbook_priced_at,
       o.detected_at, o.committed_at, o.claimed_at, o.sent_at, o.response_at, o.persisted_at, o.disposition,
       CASE WHEN p.observation_id IS NOT NULL THEN jsonb_build_object(
            'status',p.status,'reason',p.reason,'pick',p.pick,'claimed_at',p.claimed_at,'finished_at',p.finished_at,
            'requested_at',COALESCE(e.requests#>>'{0,requested_at}',e.book#>>'{receipts,0,requested_at}'),
            'received_at',e.book->>'received_at','receipt',e.book#>>'{receipts,0,sha256}',
            'updating',(p.grade->>'result_head_id') IS DISTINCT FROM g.outcome_id,
            'liquidity',e.liquidity,'grade',
            """ + _CURRENT_GRADE + """,
            'probability',e.reference->>'probability','book',e.reference->>'book') END AS paper,
       a.record#>>'{event,sport}' AS sport, r.game,r.canonical_game_id,r.league,r.family,r.selection_label,
       r.line,r.side,r.line_role,r.kickoff,r.liquidity AS original,
       r.period,
       -- A later heartbeat can report an interruption that already ended.
       CASE WHEN a.below_threshold_at IS NOT NULL AND NOT EXISTS (
           SELECT 1 FROM public.availability_gap g
           WHERE g.run_id=o.run_id AND g.venue IN ('all',o.venue) AND g.started_at<=o.detected_at
             AND (g.ended_at IS NULL OR g.ended_at>=a.below_threshold_at::timestamptz)
       ) THEN a.below_threshold_at END AS below_threshold_at,
       -- The EV benchmark's exact pair can differ from the priority book
       -- behind main_line_evidence. Both selected sides must agree explicitly.
       COALESCE((SELECT CASE WHEN count(*) FILTER (WHERE p->'alternate'='false'::jsonb)=2 THEN 'main'
                             WHEN count(*) FILTER (WHERE p->'alternate'='true'::jsonb)=2 THEN 'alternate' END
           FROM jsonb_array_elements(NULLIF(a.reference->'prices','null'::jsonb)) p
           HAVING count(*)=2 AND count(DISTINCT p->>'side')=2
             AND count(*) FILTER (WHERE p->>'venue'=a.reference->>'book'
                             AND p->>'event_id'=a.reference->>'event_id')=2), 'unknown') AS sportsbook_line_role,
       a.book->>'market_id' AS market_id, a.book->>'outcome_id' AS outcome_id, a.book->>'native_side' AS native_side,
       a.book->>'source_at' AS original_source_at, a.book->>'received_at' AS original_received_at,
       COALESCE(a.book#>>'{receipts,0,sha256}',a.book#>>'{receipts,0,receipt_id}',a.book#>>'{receipts,0,book_id}') AS original_receipt,
       a.reference->>'probability' AS original_fair_probability,a.reference->>'book' AS original_reference_book,
       c.reason,c.flags,COALESCE(c.stage,x.stage,c.prior_result->>'stage') AS stage,
       COALESCE(c.cooldown,x.cooldown,c.prior_result->'cooldown') AS cooldown,
       COALESCE(c.requests,c.exchange->'requests') AS attempts,
       COALESCE(c.budget_stop,c.exchange->'budget_stop',c.prior_result->'budget_stop') AS budget_stop,
       c.prior_result->>'reason' AS prior_reason,
       e.requests AS execution_attempts,e.budget_stop AS execution_budget,
       e.cooldown AS execution_cooldown,e.stage AS execution_stage,
       e.reason AS execution_reason,
       COALESCE(c.price_available,x.price_available) AS price_available,
       COALESCE(c.sufficient_depth,x.sufficient_depth) AS sufficient_depth,c.edge_survives,c.timely,
       -- A stopped or interrupted check can have exchange size and fees.
       -- Never substitute exchange-only EV for a combined calculation.
       COALESCE(c.liquidity,x.liquidity-'modeled_net_ev'-'modeled_expected_profit_usd') AS checked,
       COALESCE(c.original_fair_ev,x.original_fair_ev) AS original_fair_ev,c.reference_sampled_at,
       v.reference->>'probability' AS checked_fair_probability,
       v.reference->>'book' AS checked_reference_book,v.book->>'source_at' AS checked_source_at,
       v.book->>'received_at' AS checked_received_at,v.book#>>'{receipts,0,sha256}' AS checked_receipt,
       COALESCE(a.verification,'exchange_only') AS verification,
       x.disposition AS exchange_disposition,x.reason AS exchange_reason,x.timely AS exchange_timely,
       x.sent_at AS exchange_sent_at,x.response_at AS exchange_response_at,x.persisted_at AS exchange_persisted_at,
       s.status AS sportsbook_status,s.reason AS sportsbook_reason,s.timely AS sportsbook_timely,
       s.requested_at AS sportsbook_requested_at,s.received_at AS sportsbook_received_at,
       s.persisted_at AS sportsbook_persisted_at,s.event_id AS sportsbook_event_id,
       s.request_id AS sportsbook_request_id,s.receipt_sha256 AS sportsbook_receipt_sha256,
       s.http_status AS sportsbook_http_status,s.retry_at AS sportsbook_retry_at,
       s.credits AS sportsbook_credits,s.price_change AS sportsbook_price_change,
       CASE WHEN %s THEN COALESCE(NULLIF(a.reference->'required_input_prices','null'::jsonb),
                                  a.reference->'prices') END AS original_input_prices,
       CASE WHEN %s THEN COALESCE(NULLIF(v.reference->'required_input_prices','null'::jsonb),
                                  v.reference->'prices') END AS checked_input_prices,
       CASE WHEN %s THEN c.sportsbook->'attempted_prices' END AS sportsbook_attempted_prices
FROM public.availability_observation o
LEFT JOIN public.verified_paper_attempt p ON %s AND p.observation_id=o.id AND p.run_id=o.run_id
LEFT JOIN public.ev_experiment_game g ON g.id=p.game_id
LEFT JOIN LATERAL jsonb_to_record(CASE WHEN jsonb_typeof(p.execution)='object' THEN p.execution END)
    e(requests jsonb, book jsonb, reference jsonb, liquidity jsonb, budget_stop jsonb,
      cooldown jsonb, stage text, reason text) ON true
CROSS JOIN LATERAL jsonb_to_record(o.original) a("row" jsonb, record jsonb, book jsonb, reference jsonb,
                                                game_link jsonb, markets jsonb, classification jsonb,
                                                evaluated_at text, below_threshold_at text,verification text)
CROSS JOIN LATERAL jsonb_to_record(a."row") r(id text, game text,canonical_game_id text,league text,family text,
                       selection_label text,line text,side text,line_role text,kickoff text,liquidity jsonb,period text)
LEFT JOIN LATERAL jsonb_to_record(o.result) c(reason text,flags jsonb,stage text,cooldown jsonb,price_available bool,sufficient_depth bool,
                    edge_survives bool,timely bool,liquidity jsonb,original_fair_ev text,reference_sampled_at text,
                    reference jsonb,book jsonb,exchange jsonb,sportsbook jsonb,
                    decision jsonb, requests jsonb,budget_stop jsonb,prior_result jsonb) ON true
LEFT JOIN LATERAL jsonb_to_record(c.exchange) x(disposition text,reason text,timely bool,
                    stage text,cooldown jsonb,price_available bool,sufficient_depth bool,
                    liquidity jsonb,book jsonb,original_fair_ev text,
                    sent_at text,response_at text,persisted_at text) ON true
LEFT JOIN LATERAL jsonb_to_record(c.sportsbook) s(status text,reason text,timely bool,requested_at text,
                    received_at text,persisted_at text,event_id text,request_id text,receipt_sha256 text,
                    credits int,price_change text,reference jsonb,http_status int,retry_at text) ON true
CROSS JOIN LATERAL (SELECT COALESCE(c.book,x.book) AS book,COALESCE(c.reference,s.reference) AS reference) v
WHERE o.run_id=ANY(%s::uuid[]) AND (%s::bigint IS NULL OR o.id<=%s)
  AND (%s::bigint[] IS NULL OR o.id=ANY(%s))
ORDER BY o.id DESC
"""

# Offers needs exact totals over all revisions but detailed checks only on
# the visible page. Keep the same SQL semantics for both projections.
_OFFER_INDEX = """SELECT id,episode,venue,offer_id,market_revision_id,rule_id,paper_rules,
    main_decision,main_classification,disposition,reason,committed_at,persisted_at,sent_at,
    verification,exchange_disposition,exchange_reason,exchange_sent_at,exchange_timely,
    exchange_persisted_at,attempts,execution_attempts,execution_reason,paper,
    sportsbook_status,sportsbook_reason,sportsbook_requested_at,sportsbook_timely,
    sportsbook_received_at,sportsbook_http_status,sportsbook_persisted_at,
    sportsbook_request_id,sportsbook_credits,checked_reference_book
    FROM (""" + _ROWS + ") AS members ORDER BY id::bigint DESC"


def _sportsbook_delay(row):
    """Explain a late main-first check without changing the saved decision."""
    if not row.get("main_classification") or row.get("sportsbook_timely") is not False:
        return None
    cutoff = min(stamp(row["committed_at"]) + WINDOW, stamp(row["quote_deadline"]) - timedelta.resolution)
    sent, received = row["sportsbook_requested_at"], row["sportsbook_received_at"]
    if not sent:
        if not row["sportsbook_request_id"] and not received and row["sportsbook_credits"] == 0:
            return "expired_before_dispatch"
        return None
    if stamp(sent) > cutoff:
        return "sportsbook_dispatch_late"
    if not received:
        return None
    if stamp(received) > cutoff:
        return "sportsbook_response_late"
    saved = row["sportsbook_persisted_at"]
    if saved and stamp(saved) > cutoff:
        return "sportsbook_saved_late"
    return None


def _ms(start, end):
    if start is None or end is None:
        return None
    start, end = stamp(start), stamp(end)
    if end < start:
        return None
    return (end - start) // timedelta(microseconds=1) / 1000


def _display_ev(record):
    """Keep the exact ratio and round once, before crossing into browser floats."""
    for key in (
        "original_modeled_net_ev",
        "checked_modeled_net_ev",
        "original_fair_ev",
    ):
        value = record[key]
        record[key + "_pct"] = (
            decimal_display(100 * rounded_ev(F(value)))
            if value is not None and record["verification"] == "combined"
            else None
        )


def _records(db, run_id, through, *, export=False, paper=False, compact=False, ids=None):
    if not run_id:
        return
    first = None if paper else set(exchange_checks.first_picks(db, run_id))
    periods = run_id if isinstance(run_id, list) else [run_id]
    with db.cursor(name="study_report") as cursor:
        cursor.execute(_OFFER_INDEX if compact else _ROWS,
                       (export, export, export, paper, periods, through, through, ids, ids))
        for record in cursor:
            if record["market_revision_id"] is None:
                for key in ("market_revision_id", "markets_ev", "purchase_range", "paper_rules", "rule_id"):
                    del record[key]
            if not export and not compact:
                del record["original_input_prices"], record["checked_input_prices"]
                del record["sportsbook_attempted_prices"]
            if record["verification"] == "combined":
                # Stop and recovery can leave either check without a result.
                absent = record["disposition"]
                if absent not in ("pending", "checking"):
                    absent = "unverified"
                for key in ("exchange_disposition", "sportsbook_status"):
                    record[key] = record[key] or absent
            if compact:
                for key in ("committed_at","sent_at","persisted_at"):
                    if record[key]:
                        record[key] = record[key].isoformat()
                verified_report.fields(record, MEASURES, _ms, diagnostics=False)
                exchange_checks.project(record,"verification",record["exchange_reason"],record.pop("attempts"),None,None)
                exchange_checks.project(record,"execution",record["execution_reason"],record.pop("execution_attempts"),None,None)
                yield record
                continue
            for key, (start, end) in (TIMINGS | CHECK_TIMINGS).items():
                record[key] = _ms(record[start], record[end])
            record["sportsbook_delay"] = _sportsbook_delay(record)
            for key in (*CLOCKS, "quote_deadline"):
                if record[key] is not None:
                    record[key] = record[key].isoformat()
            for prefix in ("original", "checked"):
                terms = record.pop(prefix) or {}
                record.update({f"{prefix}_{key}": terms.get(key) for key in MEASURES})
            if paper:
                verified_report.fields(record, MEASURES, _ms)
            else:
                del record["paper"]
            _display_ev(record)
            record["first_full_pick"] = bool(record.get("paper_pick")) if paper else record["id"] in first
            prior = record.pop("prior_reason")
            reason = record["exchange_reason"] if record["verification"] == "combined" else prior or record["reason"]
            exchange_checks.project(record, "verification", reason, record.pop("attempts"),
                                    record.pop("budget_stop"), record.pop("cooldown"))
            execution = record.pop("execution_reason")
            if record.get("market_revision_id"):
                record["execution_reason"] = execution
            exchange_checks.project(record, "execution", execution, record.pop("execution_attempts"),
                                    record.pop("execution_budget"), record.pop("execution_cooldown"))
            yield record


def _selection_text(row):
    """Search labels as displayed, even when the stored line is a fraction."""
    label = row.get("selection_label") or row.get("side") or ""
    if row["family"] == "moneyline":
        return f"{label} ML"
    if row["line"] is None:
        return label
    line = F(row["line"])
    decimal = format(Decimal(line.numerator) / line.denominator, "f")
    if row["family"] == "total":
        return f"{label} {decimal} {label[:1]}{decimal}"
    return f"{label} {'+' if line > 0 else ''}{decimal}"


def _matches(row, filters):
    if filters.get("game") and row.get("canonical_game_id") != filters["game"]:
        return False
    if filters.get("cohort") and (
        row.get("paper_status") != "filled"
        or row.get("grade_state") not in verified_portfolio.DECISIVE
        or verified_portfolio.cohort(row, filters["cohort"]) != filters["band"]
    ):
        return False
    if filters.get("portfolio") == "comparable":
        if row.get("paper_status") != "filled" or row.get("grade_state") not in verified_portfolio.DECISIVE:
            return False
    elif filters.get("portfolio") and verified_portfolio.section(row) != filters["portfolio"]:
        return False
    for field in ("venue", "disposition", "verification", "paper_status", "paper_outcome"):
        if filters.get(field) and row.get(field) != filters[field]:
            return False
    text = filters.get("search", "").strip().casefold().replace("−", "-")
    if not text:
        return True
    if text in _selection_text(row).casefold():
        return True
    if any(
        text in (row.get(k) or "").replace("_", " ")
        for k in (
            "reason",
            "exchange_reason",
            "sportsbook_reason",
            "sportsbook_price_change",
            "paper_reason",
            "grade_reason",
            "grade_state",
        )
    ):
        return True
    return any(
        text in str(row.get(field) or "").casefold()
        for field in (
            "id",
            "game",
            "league",
            "sport",
            "family",
            "selection_label",
            "line",
            "market_id",
            "outcome_id",
            "selection_id",
            "episode",
            "revision",
            "change_reason",
            "reason",
            "exchange_reason",
            "sportsbook_reason",
            "sportsbook_price_change",
            "paper_reason",
            "grade_reason",
            "grade_state",
            "paper_date",
            "sportsbook_event_id",
            "sportsbook_request_id",
            "stage",
            "verification_cause",
            "execution_cause",
            "verification_budget_limits",
            "execution_budget_limits",
            "execution_cooldown_receipt_id",
            "cooldown_consumer",
            "cooldown_endpoint",
            "cooldown_receipt_id",
            "cooldown_status",
            "flags",
            "side",
            "line_role",
            "sportsbook_line_role",
        )
    )


def _bands(row):
    price = F(row["original_best_price"] or 0)
    ev = (
        F(row["original_modeled_net_ev_pct"]) / 100
        if row["original_modeled_net_ev_pct"]
        else F(row["original_modeled_net_ev"] or 0)
    )
    lead = stamp(row["kickoff"]) - stamp(row["committed_at"]) if row["kickoff"] else None
    latency = row["result_ms"]
    return dict(
        venue=row["venue"],
        verification=row["verification"],
        sport=row.get("sport") or "unknown",
        league=row["league"],
        family=row["family"],
        line_role=row.get("line_role") or "unknown",
        sportsbook_line_role=row.get("sportsbook_line_role") or "unknown",
        odds="Unavailable" if not price else "Shorter than −500" if price > F(5, 6)
        else "Longer than +500" if price < F(1, 6) else "−500 to −200"
        if price >= F(2, 3)
        else "Between −200 and +200"
        if price > F(1, 3)
        else "+200 to +500",
        ev="Unavailable" if row["original_modeled_net_ev"] is None
        else "Below 3%" if ev < F(3, 100) else "3% to <5%"
        if ev < F(1, 20)
        else "5% to <10%"
        if ev < F(1, 10)
        else "10% or more",
        kickoff="Unavailable"
        if lead is None
        else "Under 1 hour"
        if lead < timedelta(hours=1)
        else "1 to <6 hours"
        if lead < timedelta(hours=6)
        else "6 to <24 hours"
        if lead < timedelta(days=1)
        else "24 hours or more",
        latency="Unavailable"
        if latency is None
        else "Up to 1 s"
        if latency <= 1000
        else "Over 1 to 5 s"
        if latency <= 5000
        else "Over 5 s",
    )


def _percentiles(values):
    # Nearest rank. Only intervals with both recorded endpoints contribute.
    values.sort()
    n = len(values)
    return dict(
        n=n,
        p50=values[(n - 1) // 2] if n else None,
        p95=values[(95 * n - 1) // 100] if n else None,
    )


def _pick(row):
    """The same side of the same game can have multiple tickers and venues."""
    game, side, family = row["canonical_game_id"], row["side"], row["family"]
    line = row["line"] if family != "moneyline" else None
    if not game or not side or (family != "moneyline" and line is None):
        return ("unresolved", row["selection_id"])
    return (
        game,
        row.get("period"),
        family,
        side,
        str(F(line)) if line is not None else None,
    )


def _new_group(key, row):
    return dict(
        key=hashed(key),
        game=row["game"],
        league=row["league"],
        selection_label=row["selection_label"],
        family=row["family"],
        line=row["line"],
        side=row["side"],
        venues={},
        rules={},
        count=0,
        confirmed=0,
        changes=Counter(),
        last_at=row["committed_at"],
        last_ev=row["original_modeled_net_ev"],
        last_ev_pct=row["original_modeled_net_ev_pct"],
        last_odds=row["original_posted_odds"],
        high=row["original_modeled_net_ev"],
        low=row["original_modeled_net_ev"],
        low_pct=row["original_modeled_net_ev_pct"],
        returns=[],
    )


def _observe(group, row):
    # Records arrive newest first. For a tied high, show when it first appeared.
    ev = row["original_modeled_net_ev"]
    group["first_at"] = row["committed_at"]
    exact = F(ev) if ev is not None else None
    if exact is not None and (group["high"] is None or exact >= F(group["high"])):
        group.update(
            high=ev,
            high_pct=row["original_modeled_net_ev_pct"],
            high_at=row["committed_at"],
            high_venue=row["venue"],
        )
    if exact is not None and (group["low"] is None or exact < F(group["low"])):
        group.update(low=ev, low_pct=row["original_modeled_net_ev_pct"])
    if row.get("paper_status"):
        paper = group.setdefault("paper", Counter())
        paper[row["paper_status"]] += 1
    venue = group["venues"].setdefault(row["venue"], dict(count=0, confirmed=0))
    rule = group["rules"].setdefault(row["verification"], dict(count=0, confirmed=0))
    for stats in (group, venue, rule):
        stats["count"] += 1
        stats["confirmed"] += row["disposition"] == "confirmed"
    change = row["change_reason"] or ""
    if change.startswith("reentry:"):
        group["changes"]["reentry"] += 1
        # Only a captured exit on this contract establishes a below-3% window.
        # A gap between two qualifying rows alone is not evidence of a dip.
        if row.get("below_threshold_at"):
            group["changes"]["measured_returns"] += 1
        if row.get("below_threshold_at") and len(group["returns"]) < 5:
            group["returns"].append(
                dict(
                    venue=row["venue"],
                    native_side=row["native_side"],
                    start=row["below_threshold_at"],
                    end=row["detected_at"],
                    id=row["id"],
                )
            )
    elif change:
        group["changes"].update(change.split("+"))


def history(records, key, *, page, filters):
    """Page a single pick. Compare against the last quote on the *same* contract."""
    rows, awaiting = [], {}
    start = (page - 1) * PAGE_SIZE
    n = 0
    for row in records:
        if hashed(_pick(row)) != key:
            continue
        contract = row["selection_id"]
        newer = awaiting.pop(contract, None)
        if newer is not None:
            newer["previous"] = {
                k: row["original_" + k]
                for k in (
                    "best_level_quantity",
                    "posted_odds",
                    "modeled_net_ev",
                    "modeled_net_ev_pct",
                    "fair_probability",
                )
            }
        if not _matches(row, filters):
            continue
        if start <= n < start + PAGE_SIZE:
            row = row.copy()
            rows.append(row)
            awaiting[contract] = row
        n += 1
        if n > start + PAGE_SIZE and not awaiting:
            break
    return dict(rows=rows, has_next=n > start + PAGE_SIZE, page=page)


def _count_result(bucket, confirmed):
    bucket["total"] += 1
    bucket["confirmed"] += confirmed


def summarize(records, *, page=1, filters=None, paper=False, fills=None, window=None):
    """One denominator for each view, including outstanding and inconclusive checks."""
    filters = filters or {}
    attempts = verified_report.PaperReport() if paper else None
    traffic = exchange_checks.Traffic()
    summary = Counter()
    reasons = Counter()
    flags = Counter()
    groups = defaultdict(lambda: defaultdict(Counter))
    rules = defaultdict(Counter)
    combined = Counter()
    requests = {}
    checks = {key: Counter(yes=0, no=0, unknown=0) for key in CONDITIONS}
    times = {key: [] for key in TIMINGS | CHECK_TIMINGS}
    selections, episodes, games = set(), set(), set()
    page_rows = []
    picks = {}
    visible = {}
    start = (page - 1) * PAGE_SIZE
    all_count = all_confirmed = selected = 0
    through = None
    for row in records:
        through = through or row["id"]
        confirmed = row["disposition"] == "confirmed"
        all_count += 1
        all_confirmed += confirmed
        _count_result(rules[row["verification"]], confirmed)
        matched = _matches(row, filters)
        bands = _bands(row) if matched else None
        if attempts:
            attempts.observe(row, matched, bands)
        if not matched:
            continue
        traffic.observe(row)
        selections.add(row["selection_id"])
        episodes.add(row["episode"])
        games.add(row["canonical_game_id"])
        if start <= selected < start + PAGE_SIZE:
            page_rows.append(row)
        key = _pick(row)
        if key not in picks:
            if start <= len(picks) < start + PAGE_SIZE:
                visible[key] = _new_group(key, row)
            picks[key] = False
        picks[key] |= confirmed
        if key in visible:
            _observe(visible[key], row)
        selected += 1
        summary[row["disposition"]] += 1
        if row["reason"] and row["reason"] != "confirmed":
            reasons[row["reason"]] += 1
        # A skipped quote remains inspectable. It has no verification timing,
        # and neither a skip nor a missing ledger entry is an attempt.
        if row.get("paper_status") in ("skipped", "missing"):
            continue
        if row["verification"] == "combined":
            if request_id := row["sportsbook_request_id"]:
                # One request can verify many observations, including across venues.
                if request_id not in requests or requests[request_id] is None:
                    requests[request_id] = row["sportsbook_credits"]
            combined.update(
                total=1,
                exchange=int(
                    row["exchange_disposition"] == "confirmed"
                    and row["exchange_timely"] is True
                ),
                sportsbook=int(
                    row["sportsbook_status"] == "confirmed"
                    and row["sportsbook_timely"] is True
                ),
                confirmed=int(confirmed),
            )
        flags.update(set(row["flags"] or []))
        for key, values in checks.items():
            values[{True: "yes", False: "no", None: "unknown"}[row[key]]] += 1
        for key, values in times.items():
            if row[key] is not None:
                values.append(row[key])
        for dimension, label in bands.items():
            _count_result(groups[dimension][label], confirmed)
    if attempts and fills is not None:
        fills.extend(attempts.fills)
    return dict(
        paper=attempts.summary(start=start, size=PAGE_SIZE, sort=filters.get("sort", "newest"), window=window)
        if attempts else None,
        exchange_traffic=traffic.stats,
        total=all_count,
        confirmed=all_confirmed,
        rules=rules,
        selected_combined=dict(
            combined,
            requests=len(requests),
            known_credits=sum(n for n in requests.values() if n is not None),
            unknown_charges=sum(n is None for n in requests.values()),
        ),
        through=through,
        selected=selected,
        selected_confirmed=summary["confirmed"],
        selections=len(selections),
        unique_selections=len(picks),
        confirmed_selections=sum(picks.values()),
        selection_groups=list(visible.values()),
        has_more_selections=len(picks) > start + PAGE_SIZE,
        episodes=len(episodes),
        games=len(games),
        states=summary,
        reasons=reasons,
        flags=flags,
        conditions=checks,
        breakdowns=groups,
        timings={k: _percentiles(v) for k, v in times.items()},
        page=page,
        rows=page_rows,
        has_next=selected > start + PAGE_SIZE,
    )


def _csv_value(value):
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    # Leave signed numerical prices usable. Never hand a formula to a spreadsheet.
    if (
        isinstance(value, str)
        and value.lstrip().startswith(("=", "+", "-", "@"))
        and not re.fullmatch(r"[+-]?[0-9]+(?:[./][0-9]+)?", value)
    ):
        return "'" + value
    return value


def _export(records, filters, *, paper=False, origins=None, scope=None):
    columns = COLUMNS
    odds = {}
    if paper:
        columns += verified_report.COLUMNS + tuple("execution_" + key for key in MEASURES)
        # Append display columns, keeping the original evidence for exact replay.
        odds = {
            f"{stage}_{name}_odds": f"{stage}_{source}"
            for stage in ("original", "checked", "execution")
            for name, source in (("average", "modeled_average_price"), ("fair", "fair_probability"))
        }
    if origins is not None:
        columns += market_opportunities.ATTEMPT_COLUMNS + ("rule_id", "paper_rules")
    if scope:
        columns += ("grade_history", "comparable", "grade_difference_usd")
    output = SpooledTemporaryFile(max_size=1024 * 1024, mode="w+b")
    try:
        line = StringIO(newline="")
        writer = csv.writer(line)
        writer.writerow((*columns, *odds, *(scope or {})))
        for row in records:
            if _matches(row, filters):
                if scope:
                    row["comparable"] = row.get("grade_state") in verified_portfolio.DECISIVE
                if origins is not None:
                    row["opportunity_id"] = origins[row["market_revision_id"]]
                writer.writerow([
                    *(_csv_value(row[key]) for key in columns),
                    *(verified_report.american_price(row[key]) for key in odds.values()),
                    *(_csv_value(value) for value in (scope or {}).values()),
                ])
                output.write(line.getvalue().encode("utf-8"))
                line.seek(0)
                line.truncate()
        output.write(line.getvalue().encode("utf-8"))
        output.seek(0)
        return output
    except BaseException:
        output.close()
        raise


def gap_evidence(gap):
    """Keep the stored counter alongside the meaning of known uncounted gaps."""
    reason = gap["reason"]
    gap["recorded_missed"] = gap["missed"]
    if not gap["missed"] and (reason.startswith(("delivery_", "capture_", "sampling_", "measurement_"))
            or reason in ("decision_capacity", "storage_pressure", "worker_offline", "source_paused", "reference_interrupted",
                          "fees_disabled", "rest_interrupted", "stream_interrupted")):
        gap["missed"] = None
    gap["started_at"] = gap["started_at"].isoformat()
    if gap["ended_at"]:
        gap["ended_at"] = gap["ended_at"].isoformat()


def read(
    db,
    *,
    run_id=None,
    page=1,
    filters=None,
    export=False,
    through=None,
    history_key=None,
    full_measurements=False,
    opportunity_filters=None,
    offers_only=False,
):
    runs = db.execute("""SELECT id::text,started_at,stopped_at,settings,worker_at,pressure
        FROM public.availability_run ORDER BY started_at DESC""").fetchall()
    for entry in runs:
        for k in ("started_at", "stopped_at", "worker_at"):
            if entry[k]:
                entry[k] = entry[k].isoformat()
    latest = runs[0] if runs else None
    run = latest if not run_id else next((r for r in runs if r["id"] == run_id), None)
    if run_id and not run:
        raise UnknownSelection("This study run is unavailable.")
    run_id = run["id"] if run else None
    paper = bool(run and run["settings"].get("paper_policy") in (POLICY, MAIN_POLICY))
    records = _records(db, run_id, through, export=export, paper=paper)
    if history_key:
        return history(records, history_key, page=page, filters=filters or {})
    if export:
        origins = None
        if run and run["settings"].get("version") in ("markets-1","markets-2"):
            origins = {row["id"]: row["opportunity_id"] for row in db.execute(
                "SELECT id::text, opportunity_id::text FROM public.market_opportunity_revision WHERE run_id=%s", (run_id,))}
        return _export(records, filters or {}, paper=paper, origins=origins)
    # The first query fixes the report snapshot, which can include a heartbeat
    # committed after BEGIN. Sample health before processing the full run.
    at = db.execute("SELECT clock_timestamp() AS at").fetchone()["at"]
    health = _health(db)
    gaps = db.execute(
        """SELECT venue,reason,started_at,ended_at,missed FROM public.availability_gap
                 WHERE run_id=%s ORDER BY started_at DESC""",
        (run_id,),
    ).fetchall()
    for gap in gaps:
        gap_evidence(gap)
    overdue = bool(
        run
        and not run["stopped_at"]
        and at - stamp(run["worker_at"] or run["started_at"])
        > timedelta(seconds=HEARTBEAT_SECONDS)
    )
    if offers_only and run and run["settings"]["version"] == "markets-2":
        from app.storage import paper_configuration
        index = list(_records(db, run_id, None, paper=True, compact=True))
        ledger = market_opportunities.read(db, run, at,
            [market_opportunities.attempt(row) for row in reversed(index)], gaps, page=page,
            size=PAGE_SIZE, filters=opportunity_filters, compact=True, full=full_measurements)
        version, triggers = paper_configuration.latest(db)
        return dict(offers_only=True, run=run, settings=run["settings"], current=latest, runs=runs,
            as_of=at.isoformat(), health=health, gaps=gaps, verifier_overdue=overdue,
            reviewer=dict(rule_id=version,rules=triggers,incidents=ledger["incidents"]),
            paper=True, measurements=True, market_opportunities=ledger)
    fills = []
    window = (run["started_at"], run["stopped_at"] or at, through, gaps) if paper else None
    markets = bool(run and run["settings"].get("version") in ("markets-1","markets-2"))
    if markets:
        records = list(records)
    report = summarize(records, page=page, filters=filters, paper=paper, fills=fills, window=window)
    if markets and through is None:
        report["market_opportunities"] = market_opportunities.read(
            db, run, at, [market_opportunities.attempt(row) for row in reversed(records)], gaps,
            page=page, size=PAGE_SIZE, filters=opportunity_filters, full=full_measurements)
    main = bool(run and run["settings"].get("paper_policy") == MAIN_POLICY)
    if main:
        from app.storage import main_measurements
        from . import main_report

        report["measurements"] = main_measurements.report(db, run, game="*" if full_measurements else None)
        report["exposure"] = main_report.exposure(fills)
        report["purchase_groups"] = main_report.grouped(fills)
    from app.storage import paper_configuration, main_measurements
    if paper_configuration.installed(db):
        versions = paper_configuration.history(db)
        ledger = report.get("market_opportunities", {})
        report["reviewer"] = dict(rule_id=versions[-1]["id"], rules=versions[-1]["rules"],
            defaults=versions[0]["rules"], history=versions, incidents=ledger.get("incidents", []),
            storage=report.get("measurements",{}).get("storage") or main_measurements.reviewer_storage(db))
    if paper:
        from psycopg import Error as DatabaseError
        from app.diagnostics import failure
        from . import sportsbook_close

        # One transaction snapshot and the same filtered, unpaginated purchases.
        # Keep grades and the ledger readable if the research inputs are offline.
        try:
            with db.transaction():
                report["closing"] = sportsbook_close.read(
                    db, run_id=run_id, through=report["through"], at=at, rows=fills
                )
        except (DatabaseError, OSError, ValueError) as exc:
            failure(__name__, "sportsbook_close", exc)
            report["closing"] = sportsbook_close.summarize(fills, {}, at)
    return dict(
        report,
        run=run,
        current=latest,
        runs=runs,
        settings=run["settings"] if run else SETTINGS,
        as_of=at.isoformat(),
        gaps=gaps,
        verifier_overdue=overdue,
        dispositions=DISPOSITIONS,
        paper_statuses=tuple(k for k in verified_report.STATUSES if main or k != "contender") if paper else (),
        paper_outcomes=tuple(k for k in paper_diagnostics.OUTCOMES if main or k != "contender") if paper else (),
        health=health,
    )


def detail(db, observation_id):
    row = db.execute(
        """SELECT id::text,run_id::text,revision,selection_id,episode::text,original,result,
              change_reason,disposition,detected_at,committed_at,claimed_at,sent_at,response_at,persisted_at,
              (SELECT (to_jsonb(p) - 'observation_id' - 'run_id' - 'grade') || jsonb_build_object(
                 'grade',""" + _CURRENT_GRADE + """)
                FROM public.verified_paper_attempt p LEFT JOIN public.ev_experiment_game g ON g.id=p.game_id
                WHERE p.observation_id=o.id AND p.run_id=o.run_id) AS paper
              FROM public.availability_observation o WHERE o.id=%s""",
        (observation_id,),
    ).fetchone()
    if not row:
        raise UnknownSelection("This observation is unavailable.")
    if paper := row["paper"]:
        paper["previous_final"] = verified_report.previous_final(db, row["original"], paper.get("grade"))
        if paper.get("status") == "filled":
            row["grade_history"] = db.execute(
                """SELECT id::text, recorded_at, grade FROM public.market_grade_history
                   WHERE observation_id=%s ORDER BY id""", (observation_id,)
            ).fetchall()
            for version in row["grade_history"]:
                version["recorded_at"] = version["recorded_at"].isoformat()
    for key in CLOCKS:
        if row[key]:
            row[key] = row[key].isoformat()
    return row


def snapshot(db, run_id, *, cut=None):
    """Export membership, current corrections and closing proofs in one read-only snapshot."""
    from shutil import copyfileobj
    from zipfile import ZipFile, ZIP_DEFLATED
    from .workspace import SelectionError

    report = read(db, run_id=run_id, full_measurements=True)
    ledger = report.get("market_opportunities")
    if cut and (not ledger or ledger["cut"] != cut):
        raise SelectionError("This run changed. Refresh Opportunities before exporting a new snapshot.")
    if not report["paper"]:
        raise SelectionError("Choose a verified paper run.")
    with SpooledTemporaryFile(max_size=1024 * 1024, mode="w+b") as output:
        with ZipFile(output, "w", ZIP_DEFLATED) as archive:
            if ledger:
                market_opportunities.archive_tables(archive, db, report, _csv_value)
                # The normalized files carry the full population.
                ledger.pop("rows")
                ledger.pop("decisions")
            # Current controls and settings may postdate a historical run.
            # The ledger already carries its own version history and incidents.
            report.pop("reviewer", None)
            archive.writestr("context.json", json.dumps(report, ensure_ascii=False, allow_nan=False))
            with archive.open("opportunities.csv", "w", force_zip64=True) as sink, read(
                db, run_id=run_id, export=True
            ) as rows:
                copyfileobj(rows, sink)
        output.seek(0)
        return output.read()


def measured_game(db, run_id, game):
    from app.storage import main_measurements

    records = main_measurements.report(db, run_id, game=game)
    for item in records["games"]:
        if item["game"] == game or game in item.get("source_history", {}):
            return item
    raise UnknownSelection("This game has no saved measurements.")
