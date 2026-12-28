"""Passive current-board, exact-offer and coverage reads from committed native storage."""

from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from fractions import Fraction as F
import json
import os
from sys import getsizeof
from time import monotonic

from psycopg.types.json import Jsonb

from app.collection.native_trading_identity import expected
from app.collection.runtime_status import (
    HEARTBEAT_SECONDS, HTTP_PAUSE_SOURCES, LATEST_HTTP_PAUSES_SQL, NOVIG_WATERMARK_SQL,
    QUOTE_INTERRUPTION_TIMES, novig_runtime_gap,
)
from app.comparison import net_win
from app.comparison.cashflows import exact_wire as wire
from app.comparison.experiment_depth_execution import evaluate_current_net_win, posted_profit_unknown
from app.comparison.native_evidence import native_book
from app.comparison.native_observation import IDENTITY, STREAM_BOOK_SOURCES, quote_lane
from app.comparison.snapshot_fee_outcome import VENUES
from .current_pregame_depth import unknown
from .native_comparison_coverage import explain_missing_pairs
from .native_trading_eligibility import (
    BOOK_CONFIRMATION_EXPIRED, BOOK_GAP, apply_market_deadlines, classify_head, current_reference_reason, dashboard_exclusion, rejected_reference,
    depth_candidates, in_odds_range, supports_stake,
)
from .native_trading_projection import (
    annotate_quote_lane, dashboard_bet_key, dashboard_live_packet, dashboard_row, projection_view, reference_status,
)
from .native_trading_quote import (
    NOVIG_PRODUCTION_SOURCE, REFERENCE_CONFIRMATION_AGE, legacy_main_books_sql,
    line_role_sql,
)
from .native_trading_schedule import occurrence_groups, schedule_display, schedule_matches
from .pregame_known_withdrawals import phase_closed, reference_known_unavailable
from .store import hashed, stamp
from .native_trading_values import (
    DASHBOARD_EVIDENCE_AGE, DASHBOARD_LAST_SEEN, DASHBOARD_MIN_DEPTH_USD, DASHBOARD_STAKE_USD,
    DASHBOARD_ODDS_MAX, DASHBOARD_ODDS_MIN, HORIZON, PRIORITY_WINDOW,
    _dashboard_depth, _default_dashboard_calculation, _default_dashboard_inputs,
    dashboard_calculation, dashboard_price,
    projection, verified_main_line,
)


# Each focused packet contains the complete positive set for its scope.
# Exact pins can also be read across scopes in the same snapshot.
DASHBOARD_LIVE_MAX_HEADS = 512
DASHBOARD_LIVE_MAX_BYTES = 512 * 1024
DASHBOARD_PAGE_SIZE = 50
DASHBOARD_WORKTABLE_HEAD_BATCH = 512
NOVIG_HEAD_BATCH = 128
# One wide-board refresh cycle separates new publication work from
# catch-up work. This is never a validity window for a market observation.
DASHBOARD_REFRESH_SECONDS = 5
NOVIG_BOARD_RECENT = timedelta(seconds=30)
# Repay three old pairs even on a busy turn. Larger unseen expired tails
# must not delay a fresh pair or occupy the next wake for a full read.
NOVIG_BACKGROUND_HEADS = 6


def _reference_publication_reason(game_link='o.game_link', reference_delivery_revision="s.payload->>'reference_delivery_revision'"):
    return f"""CASE WHEN EXISTS (
        SELECT 1 FROM public.native_trading_reference_pending pending
        WHERE pending.event_id={game_link}->>'sgo_event_id'
          AND NOT (o.id=ANY(pending.unaffected_ids))
          AND pending.revision IS DISTINCT FROM {reference_delivery_revision})
        THEN 'native_reference_publication_pending'
        ELSE {game_link}->>'reference_publication_reason' END"""


_STREAM_BOOK_PAIRS = ",".join(f"('{venue}','{source}')" for venue, source in sorted(STREAM_BOOK_SOURCES))
# Keep each lookup independent of the offer row so PostgreSQL can read
# the control log once per venue, not once per candidate.
_PAUSE_CASES = " ".join(
    f"WHEN '{provider}' THEN (SELECT paused_at FROM ({LATEST_HTTP_PAUSES_SQL}) p WHERE p.source='{provider}')"
    for provider in HTTP_PAUSE_SOURCES
)


def _http_pause_gap(source, venue, received):
    # A reference reprice or fee change can republish a pre-pause HTTP
    # book. Only a new book receipt establishes continuity for that offer.
    return (f"(NOT COALESCE((({venue}),({source})) IN ({_STREAM_BOOK_PAIRS}),false)"
            f" AND COALESCE(COALESCE(({received}),'-infinity'::timestamptz)"
            f" <= CASE ({venue}) {_PAUSE_CASES} END,false))")


def _execution_deadline_sql(book, source, *, valid_until=None):
    valid_until = valid_until or f"({book}->>'valid_until')::timestamptz"
    return (f"CASE WHEN NOT COALESCE((o.venue,{source}) IN ({_STREAM_BOOK_PAIRS}),false)"
            f" THEN {valid_until} END")


def _novig_interrupted(venue, received, snapshot_id, *, confirmation=None, at="%(at)s"):
    watermark = (f"(SELECT CASE WHEN {novig_runtime_gap(at)} THEN 'infinity'::timestamptz"
                 f" ELSE {NOVIG_WATERMARK_SQL} END FROM public.data_runtime WHERE singleton)")
    if confirmation is None:
        confirmation = ("(SELECT (s.payload#>>'{book_evidence,confirmed_at}')::timestamptz "
                        f"FROM public.native_trading_snapshot s WHERE s.id={snapshot_id})")
    return (f"(CASE WHEN ({venue})='novig' AND {watermark} IS NOT NULL THEN "
            f"COALESCE(({received}) <= {watermark},true) OR COALESCE({confirmation} <= {watermark},true) "
            "ELSE false END)")


def novig_availability(db, *, at=None):
    value = db.execute(f"""SELECT {NOVIG_WATERMARK_SQL} AS interrupted_through,
        {novig_runtime_gap("COALESCE(%s::timestamptz,statement_timestamp())")} AS unknown,
        (SELECT jsonb_build_object('state',feed->'state','reason',feed->'reason')
         FROM jsonb_array_elements(status#>'{{worker_health,feeds}}') feed
         WHERE feed->>'provider'='novig' AND feed->>'owner'='dashboard_collector' LIMIT 1) health
        FROM public.data_runtime WHERE singleton""", (at,)).fetchone() or {}
    if value.get("unknown"):
        value["health"] = {"state": "unavailable", "reason": "data_runtime_unavailable"}
    # The worktable can outlive the outage and subsequent recovery.
    # A different game's successful check cannot refresh this pair.
    reference = _reference_health(db, at)
    # A recovered pair can be published before the next availability
    # poll. A prior outage cannot invalidate newer committed witnesses.
    if reference.get('rejected_events'):
        value['rejected_events'] = reference['rejected_events']
    through = reference['through']
    if reference['interrupted']:
        value['reference_interrupted'] = True
        through = max(through or reference['sampled_at'], reference['sampled_at'])
    if through:
        value['reference_interrupted_through'] = through.isoformat()
    return value


def _stream_interrupted(source, venue, received, *, subscription, at="%(at)s"):
    # Status can commit before capacity permits per-offer gap snapshots.
    # Connection loss applies to the entire stream. A replaced request on
    # a continuous socket only invalidates the images it supplied.
    feed = "status#>'{background_work,progress,dashboard_depth,feed_activity,polymarket_us}'"
    return f"""(COALESCE(({source}) IN
      ('polymarket_us_market_stream','synchronized_native_book'),false) AND (
       (({source})='polymarket_us_market_stream' AND ({venue})='polymarket_us'
        AND (COALESCE(({received}) <= (
          SELECT (({feed})->>'last_stream_gap_at')::timestamptz
          FROM public.data_runtime WHERE singleton),false)
        OR COALESCE((SELECT ({feed})->'lost_stream_subscriptions'
          FROM public.data_runtime WHERE singleton) ? ({subscription}),false)))
       OR EXISTS (
        SELECT 1 FROM public.data_runtime runtime WHERE runtime.singleton AND (
          runtime.global_stopped OR runtime.paused_sources ? ({venue})
          OR runtime.state<>'running' OR runtime.started_at>({received})
          OR runtime.heartbeat_at<({at})::timestamptz-interval '{HEARTBEAT_SECONDS} seconds'
          OR EXISTS (SELECT 1 FROM public.data_runtime_command command
            WHERE command.runtime_id=runtime.runtime_id AND command.state='acknowledged'
              AND command.created_at>=({received})
              AND (command.action='stop' OR (command.action='pause'
                AND command.body->>'source'=({venue}))))
        )
    )))"""


def _book_lifecycle_deadline(book, kickoff):
    explicit = book.get("lifecycle_valid_until")
    return min(kickoff, stamp(explicit)) if explicit else kickoff


# The same negative authority applies to the board, the detail/amount route,
# and the coverage report. The historical evidence stays replayable as saved.
def _reference_current(game_link, reference="(s.payload->'reference')", *, check_witnesses=True, phase=None):
    current = (
        "NOT COALESCE(" + (phase or phase_closed("source_event")) + ",false)"
        " AND (source_event.scheduled_start IS NULL OR source_event.scheduled_start::timestamptz"
        f" = ({game_link}->>'sgo_start')::timestamptz)"
    )
    if not check_witnesses:
        return current
    return current + (
        " AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(COALESCE("
        f" {reference}->'required_input_prices',{reference}->'prices',"
        " '[]'::jsonb)) witness WHERE "
        + reference_known_unavailable("witness->>'input_id'", dashboard=True)
        + ")"
    )


def _reference_witnesses(reference):
    return f"COALESCE({reference}->'required_input_prices',{reference}->'prices','[]'::jsonb)"


def _reference_state_matches():
    keys = ("price_american", "line", "opposing_odd_id", "phase", "starts_at",
            "alternate", "partition", "market", "period")
    current = ",".join(f"current_input.facts->'{key}'" for key in keys)
    previous = ",".join(f"witness->'{key}'" for key in keys)
    return (f"({current},COALESCE(current_input.facts->>'canonical_side',current_input.facts->>'side')) "
            f"IS NOT DISTINCT FROM ({previous},witness->>'side')")


def _reference_changed(reference):
    return f"""EXISTS (
        SELECT 1 FROM jsonb_array_elements({_reference_witnesses(reference)}) witness
        JOIN public.sgo_quote_revision current_input ON current_input.id=witness->>'input_id'
        WHERE current_input.is_current AND NOT ({_reference_state_matches()})
    )"""


def _reference_check(witnesses, *, at=None):
    # Confirmation-only pages leave the priced revision intact. The oldest
    # exact contributing side determines how far confirmation can advance.
    # The partial current-head index admits at most one row per witness ID.
    # Keep this lookup local to the witness instead of joining the current
    # quote book anew for every displayed offer.
    if at:
        checked = f"""CASE WHEN bool_and(COALESCE(confirmed.checked_at <= {at},false))
                            THEN min(confirmed.checked_at) END"""
    else:
        checked = """min(COALESCE(confirmed.checked_at,
            (COALESCE(witness->>'checked_at',witness->>'received_at'))::timestamptz))"""
    return f"""(SELECT {checked}
        FROM jsonb_array_elements({witnesses}) witness
        LEFT JOIN LATERAL (
            SELECT to_timestamp(COALESCE(current_input.checked_order,current_input.received_order)) AS checked_at
            FROM public.sgo_quote_revision current_input
            WHERE current_input.id=witness->>'input_id' AND current_input.is_current
              AND ({_reference_state_matches()}) AND current_input.facts->'available'='true'::jsonb
              {"AND current_input.facts->'provider_available'='true'::jsonb" if at else ""}
            LIMIT 1
        ) confirmed ON true)"""


def _reference_health(db, at):
    return db.execute(f"""SELECT EXISTS (
        SELECT 1 FROM public.current_source_status
        WHERE venue='sportsgameodds' AND (
          COALESCE(state->>'state','available') NOT IN ('available','budget_delayed')
          OR state->>'reason_code' IN (
              'ordinary_storage_busy', 'sgo_scan_interrupted', 'sgo_ordinary_account_planning_limit',
              'sgo_ordinary_daily_planning_limit', 'sgo_account_usage_unreconciled',
              'sgo_provider_interval_limit', 'sgo_provider_interval_usage_unreported',
              'sgo_provider_interval_usage_stale', 'sgo_provider_rate_limited', 'sgo_account_object_allowance'))
    ) OR EXISTS (
        SELECT 1 FROM public.data_runtime WHERE singleton
          AND (global_stopped OR paused_sources ? 'sportsgameodds' OR NOT dispatch
               OR state<>'running' OR heartbeat_at<COALESCE(%s::timestamptz, statement_timestamp())
                  - interval '{HEARTBEAT_SECONDS} seconds'
               OR status#>>'{{worker_health,quote_lanes,sportsgameodds,state}}' IN ('stopped','paused','unavailable'))
    ) interrupted, (SELECT GREATEST(
           (status#>>'{{{QUOTE_INTERRUPTION_TIMES},sportsgameodds}}')::timestamptz,
           (status#>>'{{worker_health,quote_lanes,sportsgameodds,interrupted_through}}')::timestamptz)
        FROM public.data_runtime WHERE singleton) AS through,
        (SELECT state->'rejected_events' FROM public.current_source_status
            WHERE venue='sportsgameodds') AS rejected_events,
        COALESCE(%s::timestamptz, statement_timestamp()) AS sampled_at""", (at, at)).fetchone()


def _reference_interrupted(db, at):
    return _reference_health(db, at)['interrupted']


def _source_event(game_link=None):
    event_key = f"{game_link}->>'sgo_event_id'" if game_link else "o.sgo_event_id"
    return (
        " LEFT JOIN public.current_event source_event ON source_event.provider='sportsgameodds'"
        f" AND source_event.native_event_id={event_key} "
    )


def _schedule_changed(game_link):
    return (
        "(source_event.scheduled_start IS NOT NULL AND source_event.scheduled_start::timestamptz"
        f" IS DISTINCT FROM ({game_link}->>'sgo_start')::timestamptz)"
    )


def _game_closed(game_link=None, clock_parameter="%s", *, phase=None):
    start = f"{game_link}->>'sgo_start'" if game_link else "o.sgo_start::text"
    return (
        "COALESCE(" + (phase or phase_closed("source_event")) + " OR "
        f"COALESCE(source_event.scheduled_start,{start})::timestamptz"
        f"<={clock_parameter},false)"
    )


REFERENCE_CURRENT = _reference_current("(s.payload->'game_link')")
SOURCE_EVENT = _source_event("(s.payload->'game_link')")
GAME_CLOSED = _game_closed("(s.payload->'game_link')")


def _dashboard_inputs(db, rows):
    if not rows:
        return {}
    inputs = db.execute(
        """SELECT snapshot.id, saved.book, saved.record, saved.reference, saved.fee_mode,
                 saved.book_evidence->>'current_until' book_valid_until,
                 snapshot.payload->'dashboard_depth' dashboard_depth
        FROM public.native_trading_snapshot snapshot
        CROSS JOIN LATERAL jsonb_to_record(snapshot.payload) saved(
            book jsonb, record jsonb, reference jsonb, fee_mode jsonb, book_evidence jsonb
        ) WHERE snapshot.id=ANY(%s)""",
        ([row["snapshot_id"] for row in rows],),
    ).fetchall()
    return {entry["id"]: entry for entry in inputs}


def _rank_dashboard_depth(db, rows, *, at, mode, stake, shortest, longest, minimum=None):
    candidates, coverage = depth_candidates(rows, stake=stake if minimum is None else minimum,
                                             shortest=shortest, longest=longest)
    # The writer publishes the default basis together with each offer. A
    # user-selected amount can still be previewed against that same image.
    default = stake == F(DASHBOARD_STAKE_USD)
    # Unranked Novig observations still need the posted-price basis. Never
    # substitute the discovery projection (a different size and price scope).
    # Older heads without a pair predate publication of venue-only depth.
    price_only = []
    for row in rows:
        if not row.get("observed") or not row["fresh"] or row["venue"] in net_win.VENUES:
            continue
        if not supports_stake(row["best_level_purchase_usd"], stake):
            row.update(comparison_stake=wire(stake), venue_depth=None, comparison_shortage=True)
            continue
        if row["venue"] != "novig":
            continue
        row["venue_depth"] = None
        row["comparison_stake"] = wire(stake)
        if row["fee_mode"] != mode or not row["posted_probability"]:
            continue
        if default and row["committed_depth"]:
            row["venue_depth"] = row["committed_depth"]
        elif (not row["reference_valid_until"] or row["valuation_gap"]
              or not in_odds_range(F(row["posted_probability"]), longest, shortest)):
            price_only.append(row)
    by_id = _dashboard_inputs(db, price_only + [
        row for row, legacy in candidates if row["venue"] not in net_win.VENUES and (legacy or not default)
    ])
    for row in price_only:
        evidence = by_id[row["snapshot_id"]]
        row["venue_depth"] = _dashboard_depth(row, dict(evidence, reference=None), at=at, stake=stake, mode=mode)
    qualified = []
    for row, _ in candidates:
        if row.get("comparison_shortage"):
            continue
        evidence = by_id.get(row["snapshot_id"])
        depth = (_dashboard_depth(row, evidence, at=at, stake=stake, mode=mode)
                 if evidence else row["committed_depth"])
        if row["venue"] in net_win.VENUES and (depth or {}).get("version") != net_win.VERSION:
            continue
        if depth and depth.get("modeled_net_ev") is not None:
            if not evidence:
                row["published_calculation"] = row["committed_calculation"]
            row["net_ev"] = F(depth["modeled_net_ev"])
            row["dashboard_depth"] = depth
            qualified.append(row)
    coverage["modeled"] = len(qualified)
    return qualified, coverage


def _retained_dashboard_depth(
    db, live, *, parameters, search_filter, stake, minimum, shortest, longest, offer_ids=None
):
    at = parameters["at"]
    floor = at - DASHBOARD_LAST_SEEN
    use_published_depth = stake == F(DASHBOARD_STAKE_USD)
    rows = db.execute(
        """WITH live_slots AS (
            SELECT * FROM unnest(%(live_ids)s::text[],%(live_bets)s::text[],
                                 %(live_starts)s::timestamptz[]) live(id,bet_id,occurrence_start)
        ), recent AS (
            SELECT s.id snapshot_id,s.offer_id,s.created_at,s.payload,o.native_event_id,
              lead(s.created_at) OVER revision_order replaced_at,
              lead(s.id) OVER revision_order successor_id
            FROM public.native_trading_snapshot s
            JOIN public.native_trading_offer o ON o.id=s.offer_id
            WHERE (s.created_at>%(evidence_floor)s OR o.published_at>%(floor)s)
              AND s.created_at<=%(at)s
              AND (%(sport)s::text IS NULL OR o.league=%(sport)s)
              AND (%(family)s::text IS NULL OR o.family=%(family)s)
              AND (%(venue)s::text IS NULL OR o.venue=%(venue)s)
              AND (%(retained_offer_ids)s::text[] IS NULL OR s.offer_id=ANY(%(retained_offer_ids)s))
            WINDOW revision_order AS (PARTITION BY s.offer_id
              ORDER BY s.created_at,(s.id=o.snapshot_id),s.id)
        ) SELECT o.offer_id id,o.snapshot_id,o.created_at,ended.stopped_at,ended.reason,
            rank.bet_id,rank.kickoff,rank.market_id,rank.venue,snap.fee_mode,
            CASE WHEN %(use_published_depth)s THEN o.payload ? 'dashboard_depth' END dashboard_depth_published,
            CASE WHEN %(use_published_depth)s THEN snap.dashboard_depth END dashboard_depth,
            rank.display->>'posted_odds' posted_odds,
            rank.posted->>'native_price_probability' posted_probability,
            rank.liquidity->>'best_level_purchase_usd' best_level_purchase_usd,
            deadlines.reference_valid_until,deadlines.occurrence_start,
            EXTRACT(EPOCH FROM COALESCE(rank.times->>'confirmed_at',rank.times->>'source_at',rank.times->>'received_at')::timestamptz) quote_clock
        FROM recent o LEFT JOIN public.native_trading_snapshot successor ON successor.id=o.successor_id
        CROSS JOIN LATERAL jsonb_to_record(o.payload)
            snap("row" jsonb, game_link jsonb, fee_mode jsonb, reference jsonb, book_evidence jsonb,
                 book jsonb, dashboard_depth jsonb)
        CROSS JOIN LATERAL jsonb_to_record(snap."row")
            rank(bet_id text,kickoff text,market_id text,venue text,game text,times jsonb,
                 posted jsonb,display jsonb,liquidity jsonb)
        """
        + _source_event("snap.game_link")
        + """ CROSS JOIN LATERAL (
            SELECT COALESCE(snap.book_evidence->>'current_until',
                            snap.book->>'valid_until')::timestamptz book_until,
                (rank.liquidity->>'reference_valid_until')::timestamptz reference_valid_until,
                rank.kickoff::timestamptz native_start,
                COALESCE((snap.game_link->>'sgo_start')::timestamptz,rank.kickoff::timestamptz) occurrence_start
        ) deadlines
        LEFT JOIN LATERAL (
            SELECT min(to_timestamp(LEAST(known_ref.received_order,known_line.superseded_at))) at
            FROM jsonb_array_elements(COALESCE(snap.reference->'required_input_prices',
                snap.reference->'prices','[]'::jsonb)) witness
            LEFT JOIN public.sgo_quote_revision known_ref ON known_ref.id=witness->>'input_id'
                AND known_ref.is_current AND (known_ref.facts->'available'='false'::jsonb
                    OR known_ref.facts->'provider_available'='false'::jsonb)
            LEFT JOIN public.sgo_line_presence known_line ON known_line.quote_id=witness->>'input_id'
                AND known_line.superseded_at IS NOT NULL
        ) withdrawal ON true
        CROSS JOIN LATERAL (
            SELECT stopped_at,reason FROM (VALUES
                (o.replaced_at, CASE successor.payload#>>'{book,reason}'
                    WHEN 'native_market_withdrawn' THEN 'withdrawn'
                    WHEN 'native_market_halted' THEN 'closed'
                    WHEN 'native_book_gap' THEN 'interrupted' ELSE 'replaced' END, 1),
                (CASE WHEN source_event.scheduled_start IS NOT NULL
                    AND source_event.scheduled_start::timestamptz IS DISTINCT FROM deadlines.occurrence_start
                    THEN (source_event.facts#>>'{schedule_metadata,received_at}')::timestamptz END, 'replaced', 2),
                (withdrawal.at, 'withdrawn', 3),
                (LEAST(deadlines.occurrence_start,deadlines.native_start, CASE WHEN """
        + phase_closed("source_event")
        + """ THEN COALESCE(source_event.facts->>'sgo_closed_at',
                     source_event.facts#>>'{schedule_metadata,received_at}')::timestamptz END), 'closed', 4),
                ((snap.book->>'lifecycle_valid_until')::timestamptz, 'closed', 5)
            ) clocks(stopped_at,reason,tie_break)
            WHERE stopped_at IS NOT NULL ORDER BY stopped_at,tie_break LIMIT 1
        ) ended
        WHERE rank.bet_id IS NOT NULL AND deadlines.native_start>%(floor)s
          AND deadlines.native_start<=%(until)s
          AND deadlines.book_until>o.created_at AND deadlines.reference_valid_until>o.created_at
          AND (o.replaced_at IS NULL OR o.replaced_at>%(floor)s)
          AND snap.fee_mode ? 'enabled' AND rank.posted->>'native_price_probability' IS NOT NULL
          AND rank.liquidity->>'best_level_purchase_usd' IS NOT NULL
          AND o.created_at>=(rank.times->>'received_at')::timestamptz
          AND ended.stopped_at>%(floor)s AND ended.stopped_at<=%(at)s AND o.created_at<ended.stopped_at
          AND NOT EXISTS(SELECT 1 FROM live_slots l WHERE l.id=o.offer_id
            AND l.bet_id=rank.bet_id AND l.occurrence_start=deadlines.occurrence_start)
        """
        + search_filter
        + " ORDER BY o.created_at DESC,o.snapshot_id",
        dict(
            parameters,
            floor=floor,
            evidence_floor=at - DASHBOARD_EVIDENCE_AGE,
            retained_offer_ids=offer_ids,
            use_published_depth=use_published_depth,
            live_ids=[row["id"] for row in live],
            live_bets=[row["bet_id"] for row in live],
            live_starts=[row["occurrence_start"] for row in live],
        ),
    ).fetchall()

    # Reuse the committed default sizing from the retained query. Legacy
    # revisions and custom stakes still need the exact book and fee inputs.
    newest = {}
    older = []
    for row in rows:
        if (
            not in_odds_range(F(row["posted_probability"]), longest, shortest)
            or not supports_stake(row["best_level_purchase_usd"], minimum)
        ):
            continue
        key = row["id"], dashboard_bet_key(row)
        if key in newest:
            older.append((key, row))
        else:
            newest[key] = row
    seen = set()
    retained = []
    for batch in (newest.items(), older):
        pending = [(key, row) for key, row in batch if key not in seen]
        by_id = _dashboard_inputs(db, [row for _, row in pending if not row["dashboard_depth_published"]])
        for key, row in pending:
            if key in seen:
                continue
            if row["dashboard_depth_published"]:
                depth = row["dashboard_depth"]
            else:
                evidence = by_id[row["snapshot_id"]]
                depth = _dashboard_depth(row, evidence, at=row["created_at"], stake=stake, mode=row["fee_mode"])
            if depth is None or row["venue"] in net_win.VENUES and depth.get("version") != net_win.VERSION:
                continue
            seen.add(key)
            ended_at = row["stopped_at"]
            retained.append(
                dict(
                    row,
                    dashboard_depth=depth,
                    net_ev=F(depth["modeled_net_ev"]),
                    last_seen=dict(
                        stopped_at=ended_at.isoformat(),
                        expires_at=(ended_at + DASHBOARD_LAST_SEEN).isoformat(),
                        reason=row["reason"],
                    ),
                )
            )
    return retained


def current_games(db, *, at, until, sport=None, family=None, venue=None, search=None, event=None, start=None):
    """Read and group the bounded, committed schedule before availability or search filters."""
    from app.collection.current_policy import SPORTS
    from app.collection.sportsgameodds_current_rows import event_record
    from app.normalization.college_registry import sgo_registry

    leagues = [sport] if sport else list(SPORTS)
    # Resolve the source schedule once per event. Exclude covered fallback
    # frames before extracting their much larger retained JSON documents.
    members = db.execute(
        f"""WITH source_schedule AS MATERIALIZED (
            SELECT e.native_event_id source_id,e.competition league,e.scheduled_start::timestamptz kickoff,
                e.facts,COALESCE({phase_closed("e")},false) closed
            FROM public.current_event e WHERE e.provider='sportsgameodds'
        ), frame_only AS MATERIALIZED (
            SELECT f.event_id,f.facts FROM public.current_sgo_event_frame f
            WHERE NOT EXISTS (SELECT 1 FROM source_schedule e WHERE e.source_id=f.event_id)
        ), schedule AS (
            SELECT e.source_id,e.league,e.kickoff,e.facts,NULL::jsonb frame
            FROM source_schedule e WHERE e.league=ANY(%(leagues)s)
              AND e.kickoff>%(at)s AND e.kickoff<=%(until)s AND NOT e.closed
            UNION ALL
            SELECT f.event_id, context.facts->>'league',
                (f.facts->>'starts_at')::timestamptz, NULL, f.facts
            FROM frame_only f
            CROSS JOIN LATERAL (SELECT f.facts->'event_context' AS facts) context
            WHERE context.facts->>'phase'='pregame' AND context.facts->>'league'=ANY(%(leagues)s)
              AND (f.facts->>'starts_at')::timestamptz>%(at)s AND (f.facts->>'starts_at')::timestamptz<=%(until)s
              AND NOT COALESCE({phase_closed("context")},false)
        ), offered AS (
            SELECT DISTINCT ON (o.venue,o.native_event_id,o.starts_at)
                o.venue,o.native_event_id,o.league,o.starts_at,o.offer_id,
                bool_or((%(family)s::text IS NULL OR o.family=%(family)s)
                        AND (%(venue)s::text IS NULL OR o.venue=%(venue)s))
                    OVER (PARTITION BY o.venue,o.native_event_id,o.starts_at) has_offers
            FROM public.native_trading_book_summary o
            LEFT JOIN source_schedule e ON e.source_id=o.sgo_event_id
            WHERE o.starts_at>%(at)s AND o.starts_at<=%(until)s AND o.published_at<=%(at)s
              AND o.league=ANY(%(leagues)s)
              AND NOT COALESCE(e.closed OR COALESCE(e.kickoff,o.sgo_start)<=%(at)s,false)
            ORDER BY o.venue,o.native_event_id,o.starts_at,o.published_at DESC,o.offer_id
        )
        SELECT source_id event_id, source_id, 'sportsgameodds' provider, league, kickoff,
            facts, frame, false has_offers FROM schedule
        UNION ALL
        SELECT o.venue || ':' || o.native_event_id,o.native_event_id,o.venue,o.league,o.starts_at,
            head.record->'event',NULL,o.has_offers
        FROM offered o JOIN public.native_trading_offer head ON head.id=o.offer_id
        ORDER BY kickoff,league,event_id""",
        dict(at=at, until=until, leagues=leagues, family=family, venue=venue)
    ).fetchall()
    for member in members:
        if frame := member.pop("frame"):
            context = dict(frame["event_context"], event_id=member["source_id"], starts_at=frame["starts_at"])
            member["facts"] = event_record(context, frame["receipt_sha256"], frame["received_at"], sgo_registry())
            member["kickoff"] = stamp(member["facts"]["scheduled_start"])
        elif member["provider"] == "sportsgameodds":
            # Older schedule rows and diagnostic inserts can omit event fields.
            member["facts"] = dict(id=member["source_id"], competition=member["league"],
                                   scheduled_start=member["kickoff"].isoformat(), **{
                key: value for key, value in member["facts"].items() if key not in ("id", "competition", "scheduled_start")
            })
        else:
            # Several heads can supply the same native source tuple. Use its
            # admitted event competition, even if a legacy head disagrees.
            member["league"] = member["facts"]["competition"]
    members = sorted((member for member in members if at < member["kickoff"] <= until
                      and member["league"] in leagues),
                     key=lambda member: (member["kickoff"], member["league"], member["event_id"]))
    games = occurrence_groups(db, members, at=at)
    if event:
        return [game for game in games if any(member["event_id"] == event and
                (start is None or member["kickoff"] == start) for member in game["members"])]
    return [game for game in games if (not (family or venue) or game["has_offers"])
            and schedule_matches(game, search)]


def _first_page_heads(db, *, at, until, limit):
    """Include every rankable head and enough unranked inventory for the first page."""
    return db.execute(
        """WITH window_heads AS MATERIALIZED (
            SELECT o.offer_id,head.reference_valid_until IS NOT NULL AS has_reference,
                row_number() OVER (ORDER BY o.starts_at,head.line_role<>'main',
                    NOT (o.active AND o.reason IS NULL AND COALESCE(o.lifecycle_until>%(at)s,true)),
                    o.priced IS NOT TRUE,o.offer_id) AS position
            FROM public.native_trading_book_summary o
            JOIN public.native_trading_offer head ON head.id=o.offer_id
            """ + _source_event() + """
            WHERE o.starts_at>%(at)s AND o.starts_at<=%(until)s AND o.published_at<=%(at)s
              AND NOT """ + _game_closed(clock_parameter="%(at)s") + """
        ) SELECT count(*) AS offers,
            ARRAY(SELECT offer_id FROM window_heads WHERE has_reference OR position<=%(fallback)s) AS selected
        FROM window_heads""",
        dict(at=at, until=until, fallback=limit * len(VENUES)),
    ).fetchone()


class DashboardLiveCapacity(ValueError):
    pass


def _wire_ratio_bound(field, op, name):
    # Stored exact numbers can be either decimals or fractions. Compare by
    # cross multiplication to preserve inclusive price and size boundaries.
    return (f"split_part({field}, '/', 1)::numeric * %({name}_denominator)s {op} "
            f"%({name}_numerator)s * COALESCE(NULLIF(split_part({field}, '/', 2), '')::numeric, 1)")


def _legacy_reference(saved, view):
    return f"""CASE WHEN {view}->>'reference_as_of' IS NULL
                AND {view}#>>'{{display,fair_odds}}' IS NOT NULL
                THEN {saved}.reference END"""


def _dashboard_witness_columns(saved, view, witness_scope='true'):
    return f""" ,{saved}.dashboard_last_known,{saved}.book->>'reason' snapshot_book_reason,
            {saved}.book#>>'{{levels,0,quantity}}' observed_quantity,
            {saved}.book->'sequence' observed_sequence,
            {_legacy_reference(saved, view)} legacy_reference,
            CASE WHEN {witness_scope} THEN ARRAY(
                SELECT original.id FROM public.native_trading_snapshot original
                WHERE {saved}.dashboard_last_known IS NOT NULL AND original.id = ANY(ARRAY[
                    {saved}.dashboard_last_known#>>'{{last_calculation,revision}}',
                    {saved}.dashboard_last_known#>>'{{saved_price,revision}}',
                    {saved}.dashboard_last_known#>>'{{saved_reference,revision}}'
                ])
            ) END available_dashboard_witnesses
            """


def _sportsbook_line_role(reference):
    """Classify the exact line from complete pairs, independently of EV selection."""
    return f"""(SELECT CASE WHEN bool_or(pair.role='main') THEN 'main'
                            WHEN bool_or(pair.role='alternate') THEN 'alternate' END
        FROM (SELECT CASE WHEN bool_and(input->'alternate'='false'::jsonb) THEN 'main'
                          WHEN bool_and(input->'alternate'='true'::jsonb) THEN 'alternate' END AS role
              FROM jsonb_array_elements(
                  COALESCE(NULLIF({reference}->'required_input_prices','null'::jsonb),
                           NULLIF({reference}->'prices','null'::jsonb),'[]'::jsonb)) input
              WHERE input->>'venue' IS NOT NULL AND input->>'alternate' IS NOT NULL
              GROUP BY input->>'venue',input->>'event_id'
              HAVING count(*)=2 AND count(DISTINCT input->>'side')=2) pair)"""


def _alternate_odds_limit():
    from .store import ROOT

    raw = os.environ.get("PREDICT_DASHBOARD_ALT_ODDS_LIMIT")
    if raw is None:
        # Web and collection already share this read-only configuration path.
        try:
            raw = (ROOT / ".local" / "dashboard-alt-odds-limit").read_text(encoding="ascii").strip()
        except FileNotFoundError:
            raw = "500"
    if not raw.isascii() or not raw.isdecimal() or not 100 <= int(raw) <= 100_000:
        raise ValueError("PREDICT_DASHBOARD_ALT_ODDS_LIMIT must be an integer from 100 to 100000")
    return int(raw)


ALTERNATE_ODDS_LIMIT = _alternate_odds_limit()


def _dashboard_offer_scope(posted, reference, parameters):
    """One pre-ranking boundary for Dashboard offers, including raw reads.

    Check the posted ask, never rounded odds, fair probability or fees.
    Resolve unknown native roles from the same exact pairs as the board.
    Unpriced and unclassified offers still provide coverage evidence.
    """
    for key, odds in (("alt_low", ALTERNATE_ODDS_LIMIT), ("alt_high", -ALTERNATE_ODDS_LIMIT)):
        bound = dashboard_price(odds)
        parameters[key + "_numerator"] = bound.numerator
        parameters[key + "_denominator"] = bound.denominator
    price = f"NULLIF({posted}->>'native_price_probability','')"
    outside = f"{_wire_ratio_bound(price, '<', 'alt_low')} OR {_wire_ratio_bound(price, '>', 'alt_high')}"
    return f"""CASE WHEN o.family NOT IN ('spread','total') OR o.line_role='main' THEN true
        WHEN {outside} THEN COALESCE(NULLIF(o.line_role,'unknown'), {_sportsbook_line_role(reference)})
             IS DISTINCT FROM 'alternate'
        ELSE true END"""


def raw_game_offers(db, game, venues):
    """Dashboard membership with the original book, independent of any EV calculation."""
    parameters = dict(game=game, venues=list(venues))
    # Extract the two exact inputs once per linked snapshot. Repeated JSON
    # operators on the full toasted payload decompress it for every bound.
    scope = _dashboard_offer_scope('''(saved."row"->'posted')''', "saved.reference", parameters)
    return db.execute(f"""SELECT o.active,o.book,o.record,o.game_link,
            saved."row" - ARRAY['other_quotes','liquidity','display','calculation'] AS view
        FROM public.native_trading_offer o JOIN public.native_trading_snapshot s ON o.snapshot_id=s.id
        CROSS JOIN LATERAL jsonb_to_record(s.payload) saved("row" jsonb,reference jsonb)
        WHERE o.canonical_game_id=%(game)s AND o.venue=ANY(%(venues)s) AND {scope}
        ORDER BY o.id""", parameters).fetchall()


def _dashboard_displayed(db, ids, *, show_witnesses, witness_ids=None, include_reference=False,
                         include_inputs=False, exact=False):
    if not ids:
        return {}
    # Focused updates attach saved links only to tracked offers. The array
    # supports one indexed probe for the three saved links.
    witness_scope = 'true' if witness_ids is None else 's.id=ANY(%s::text[])'
    witnesses = _dashboard_witness_columns('s', 's.view', witness_scope) if show_witnesses else ""
    params = (list(ids), list(witness_ids)) if show_witnesses and witness_ids is not None else (list(ids),)
    # Alternate offers can share exactly the same reference witnesses. Check
    # each contributing set once in the caller's repeatable-read transaction.
    # Retain full reference JSON only for exact readers and displays
    # missing the original reference clock. Large slates can spill this CTE.
    reference = "saved.reference" if include_reference else _legacy_reference('saved', 'saved."row"')
    snapshots = db.execute(
        f"""WITH displayed AS MATERIALIZED (
            SELECT s.id,saved."row" AS view,saved.game_link->>'sgo_event_id' source_event_id,
                   {reference} AS reference,{_reference_witnesses('saved.reference')} reference_inputs,
                   saved.reference->'main_line_evidence' AS reference_main_line,
                   saved.reference->>'book' AS reference_book,
                   {_sportsbook_line_role('saved.reference')} AS sportsbook_line_role,
                   saved.book,saved.dashboard_last_known
                   {",saved.record" if include_inputs else ""}
                   {',s.payload' if exact else ''}
            FROM public.native_trading_snapshot s
            CROSS JOIN LATERAL jsonb_to_record(s.payload) saved("row" jsonb,game_link jsonb,
                reference jsonb,book jsonb,dashboard_last_known jsonb{",record jsonb" if include_inputs else ""})
            WHERE s.id=ANY(%s)
        ), checked AS MATERIALIZED (
            SELECT inputs,{_reference_check('inputs')} reference_checked_at
            FROM (SELECT DISTINCT reference_inputs AS inputs FROM displayed) distinct_inputs
        )
        SELECT s.id,s.view,s.source_event_id,s.book#>>'{{receipts,0,source}}' receipt_source,
            s.book @? '$.receipts[*] ? (@.status == 200)' has_http_book,
            s.reference_main_line,s.reference_book,s.sportsbook_line_role,
            checked.reference_checked_at {witnesses}
            {",s.reference" if include_reference else ""}
            {",s.book,s.record" if include_inputs else ""}
            {",s.payload" if exact else ""}
            FROM displayed s JOIN checked ON checked.inputs=s.reference_inputs""",
        params,
    ).fetchall()
    for row in snapshots:
        annotate_quote_lane(row['view'], row['receipt_source'], row['has_http_book'])
        row["view"]["main_line_verified"] = verified_main_line(
            row["view"].get("line_role"), {"main_line_evidence": row["reference_main_line"]})
        row["view"]["sportsbook_line_role"] = row["sportsbook_line_role"]
    return {row["id"]: row for row in snapshots}


def _hydrated_reference_sql():
    """Verify exact inputs in the same query as the Dashboard or Games offer.

    Keep validation in PostgreSQL and return the exact ordered keys
    needed for Verify. The planner can memoize shared inputs within this
    statement. A missing current input withholds strict confirmation, while
    only a known withdrawal or superseded line revokes availability.
    """
    return f"""
        LEFT JOIN LATERAL (
            SELECT CASE WHEN o.venue='novig' THEN
                       CASE WHEN bool_and(COALESCE(matched.checked_at<=%(at)s,false))
                           THEN min(matched.checked_at) END
                     ELSE min(COALESCE(matched.checked_at,
                          COALESCE(witness->>'checked_at',witness->>'received_at')::timestamptz)) END checked,
                bool_or(known.superseded OR matched.unavailable) unavailable,
                bool_or(matched.changed) changed,
                CASE WHEN o.venue='novig' THEN jsonb_agg(jsonb_build_array(
                    witness->'input_id',witness->'input_revision') ORDER BY position)
                    FILTER (WHERE NULLIF(witness->>'input_id','') IS NOT NULL) END reference_keys
            FROM jsonb_array_elements({_reference_witnesses('snap.reference')})
                WITH ORDINALITY entries(witness,position)
            LEFT JOIN LATERAL (
                SELECT CASE WHEN confirmed.same_price AND confirmed.available='true'::jsonb
                         AND (o.venue<>'novig' OR confirmed.provider_available='true'::jsonb)
                    THEN to_timestamp(confirmed.checked_order) END checked_at,
                    confirmed.available='false'::jsonb OR confirmed.provider_available='false'::jsonb unavailable,
                    NOT confirmed.same_price changed
                FROM (
                    SELECT {_reference_state_matches()} same_price,
                        current_input.facts->'available' available,
                        current_input.facts->'provider_available' provider_available,
                        COALESCE(current_input.checked_order,current_input.received_order) checked_order
                    FROM public.sgo_quote_revision current_input
                    WHERE current_input.id=witness->>'input_id' AND current_input.is_current
                    LIMIT 1
                ) confirmed
            ) matched ON true
            LEFT JOIN LATERAL (
                SELECT true superseded FROM public.sgo_line_presence
                WHERE quote_id=witness->>'input_id' AND superseded_at IS NOT NULL LIMIT 1
            ) known ON true
        ) verdict ON true"""


def _novig_reference_checks(db, rows, *, at):
    # Unhydrated reads only need strict Novig confirmation. Deduplicate
    # identical inputs across the publication before probing current prices.
    inputs = {}
    for row in rows:
        row["reference_checked_at"] = None
        if witnesses := row.pop("reference_inputs"):
            inputs.setdefault(hashed(witnesses), (Jsonb(witnesses), []))[1].append(row)
    groups = list(inputs.values())
    for start in range(0, len(groups), DASHBOARD_LIVE_MAX_HEADS):
        batch = groups[start:start + DASHBOARD_LIVE_MAX_HEADS]
        checks = db.execute(f"""SELECT ordinal, {_reference_check('inputs', at='%s::timestamptz')} checked
            FROM unnest(%s::jsonb[]) WITH ORDINALITY witness_set(inputs,ordinal)""",
            (at, [value for value, _ in batch]))
        for check in checks:
            for row in batch[check["ordinal"] - 1][1]:
                row["reference_checked_at"] = check["checked"]


# Only frozen snapshot projections. Never retain authority from a previous
# read, a reference verdict, a saved witness link, or a mutable display row.
# Extra heads above the cache budget take the regular uncached path.
_CACHE_COLUMNS = (
    "view", "period", "committed_reference_checked_at", "bet_id", "kickoff", "net_ev_ratio",
    "valuation_reason", "posted_odds", "fee_mode",
    "posted_probability", "best_level_purchase_usd", "source_event_id", "has_http_book",
    "snapshot_book_reason", "observed_quantity", "observed_sequence",
)
_CACHE_LIMIT = 8192
_CACHE_VIEW_BYTES = 32 * 1024 * 1024


def _hydrate_snapshots(rows, cache):
    following = {}
    remaining = _CACHE_VIEW_BYTES
    for row in rows:
        revision = row["snapshot_id"]
        cacheable = row.pop("cacheable")
        previous = cache[revision] if row.pop("cache_hit") else None
        if previous:
            row.update(previous)
        if row["view"] is None:
            continue
        if cacheable and len(following) < _CACHE_LIMIT:
            size = getsizeof(row["view"])
            if size <= remaining:
                remaining -= size
                following[revision] = previous or {key: row[key] for key in _CACHE_COLUMNS}
        # dashboard_row mutates this view. Keep the original JSON text
        # for the next stake, expiry or change in source authority.
        row["view"] = json.loads(row["view"])
    cache.clear()
    cache.update(following)


def _current_market_heads(
    db, *, parameters, at, timings, event=None, games=None, members=None, ids=None, pins=(),
    search=None, update_scope=None, focused=False, compact=None,
    qualified=True, stake=None, shortest=None, longest=None, filter_odds=False, priced_only=False, main_only=False,
    paper=False, observed=False, include_recheck=False, worktable=False, by_member=False, snapshot_cache=None,
    removed_pins=None,
):
    """Read and classify the committed offer, book and valuation together.

    The caller owns the transaction. Pins can inspect a withdrawn head to
    remove it from a live page without removing unrelated current offers.
    """
    from app.comparison.fee_mode import read as read_fee_mode

    if update_scope:
        parameters.update({f"update_{name}": value for name, value in update_scope.items()})
    search_filter = ""
    if search:
        from .research_catalog import game_search

        native, native_args = game_search(
            search, "o.native_event_id", title="rank.game"
        )
        matched, matched_args = game_search(
            search, "source_event.native_event_id", title="(source_event.facts->>'title')"
        )
        search_filter = " AND (" + native + " OR " + matched + ")"
        for i, value in enumerate((*native_args, *matched_args)):
            name = f"search_{i}"
            search_filter = search_filter.replace("%s", f"%({name})s", 1)
            parameters[name] = value

    start = monotonic()
    mode = read_fee_mode(db)
    selected_venues = """(%(sport)s::text IS NULL OR o.league=%(sport)s)
          AND (%(family)s::text IS NULL OR o.family=%(family)s)
          AND (%(venue)s::text IS NULL OR o.venue=%(venue)s)"""
    occurrence_id = "COALESCE(o.game_link->>'sgo_event_id',o.venue || ':' || o.native_event_id)"
    occurrence_start = "COALESCE((o.game_link->>'sgo_start')::timestamptz,o.starts_at)"
    if event is not None:
        parameters["event"] = event
        selected_venues += f" AND {occurrence_id}=%(event)s"
    if games is not None and members is None:
        occurrences = tuple(games)
        if len(occurrences) == 1:
            parameters["occurrence_event"], parameters["occurrence_start"] = occurrences[0]
            selected_venues += f""" AND {occurrence_id}=%(occurrence_event)s
                AND {occurrence_start}=%(occurrence_start)s"""
        else:
            events, starts = zip(*occurrences, strict=True)
            parameters.update(events=list(events), starts=list(starts))
            selected_venues += f""" AND ({occurrence_id},{occurrence_start}) IN (
                    SELECT * FROM unnest(%(events)s::text[],%(starts)s::timestamptz[]))"""
    if members is not None:
        venues, events, starts, leagues = zip(*members, strict=True)
        parameters.update(member_venues=list(venues), member_events=list(events), member_starts=list(starts),
                          member_leagues=list(leagues))
        selected_venues += """ AND (o.venue,o.native_event_id,o.starts_at,o.league) IN (
            SELECT * FROM unnest(%(member_venues)s::text[],%(member_events)s::text[],
                                 %(member_starts)s::timestamptz[],%(member_leagues)s::text[]))"""
    if ids is not None:
        parameters["ids"] = list(ids)
        selected_venues += " AND o.id=ANY(%(ids)s)"
    if main_only:
        # Publication stores a reference deadline alongside each saved
        # reference. Without one, an unknown line cannot be a verified main.
        selected_venues += """ AND (o.line_role='main'
            OR (o.line_role='unknown' AND o.reference_valid_until IS NOT NULL))"""
    scope_filter = selected_venues + search_filter
    update_filter = ""
    if update_scope:
        update_filter = "".join(
            f" AND o.{column}=%(update_{name})s" for name, column in (
                ("sport", "league"), ("family", "family"), ("venue", "venue"),
            ) if name in update_scope
        )
        if "prefix" in update_scope:
            update_filter += " AND starts_with(o.id,%(update_prefix)s)"
    horizon_filter = "o.starts_at>%(at)s AND o.starts_at<=%(until)s"
    schedule_changed = _schedule_changed("o.game_link")
    reason_column = "checked_book.reason" if worktable else "o.book_reason"
    book_eligible = f"({reason_column} IS NULL AND COALESCE(o.lifecycle_until>%(at)s,true) AND NOT {schedule_changed})"
    execution_until = _execution_deadline_sql('o.book', 'o.receipt_source')
    sportsbook_role = _sportsbook_line_role('snap.reference')
    legacy_novig = """(o.venue='novig' AND NOT COALESCE(snap."row" ? 'main_line',false))"""
    line_role = f"""CASE WHEN {legacy_novig} THEN {line_role_sql('o.line_role', 'snap.reference')}
        ELSE o.line_role END"""
    offer_scope = _dashboard_offer_scope("rank.posted", "snap.reference", parameters)
    pin_verdict = ""
    if pins and removed_pins is not None:
        # Omitting a pinned price means "partial update" to the client.
        # Return its identity once to retire the old price, without ranking it.
        pin_verdict = f", CASE WHEN o.id=ANY(%(pins)s) THEN NOT ({offer_scope}) END AS remove_pin"
        offer_scope = f"(o.id=ANY(%(pins)s) OR {offer_scope})"
    if focused:
        # A scope notification only invalidates the previous read. It can
        # represent many offers. Check every exact pin and every in-scope
        # head that can meet the price and size requirements.
        read_limit = DASHBOARD_LIVE_MAX_HEADS + len(pins)
        parameters["read_limit"] = read_limit + 1
        for name, value in (("size", stake), ("shortest", shortest), ("longest", longest)):
            parameters[f"{name}_numerator"] = value.numerator
            parameters[f"{name}_denominator"] = value.denominator
        price = "(rank.posted->>'native_price_probability')"
        size_ok = _wire_ratio_bound("(rank.liquidity->>'best_level_purchase_usd')", ">=", "size")
        qualifies = " AND ".join((
            size_ok,
            _wire_ratio_bound(price, "<=", "shortest"),
            _wire_ratio_bound(price, ">=", "longest"),
        ))
        # Cap the same comparison population as the wide board. Only
        # the reference clock, never the action deadline, limits EV here.
        reference_age = int(REFERENCE_CONFIRMATION_AGE.total_seconds())
        qualifies += f""" AND CASE WHEN o.venue='novig' AND o.receipt_source='{NOVIG_PRODUCTION_SOURCE}'
            THEN o.reference_valid_until>%(at)s
                AND (snap."row"->>'reference_checked_at')::timestamptz
                    + interval '{reference_age} seconds'>%(at)s
            ELSE true END"""
        membership = (
            f"WHERE {offer_scope} AND ((({horizon_filter}) AND o.active AND {book_eligible}"
            f" AND o.reference_valid_until IS NOT NULL AND ({scope_filter}{update_filter}) AND {qualifies})"
            " OR o.id=ANY(%(pins)s)) LIMIT %(read_limit)s"
        )
        candidate_heads = (f"(({horizon_filter}) AND o.active AND o.reference_valid_until IS NOT NULL"
                           f" AND ({selected_venues}{update_filter})) OR o.id=ANY(%(pins)s)")
        in_scope = f", ({scope_filter}{update_filter}) IS TRUE in_scope"
    else:
        membership_scope = search_filter if worktable else f" AND ({scope_filter})"
        membership = f"WHERE {offer_scope} AND (NOT %(fresh_only)s OR (o.active AND {book_eligible})){membership_scope}"
        candidate_heads = f"(({horizon_filter}) OR o.id=ANY(%(pins)s)) AND ({selected_venues})"
        in_scope = ""
    if priced_only:
        candidate_heads += " AND o.active"
        saved = (f" OR (o.venue='novig' AND o.book_reason='{BOOK_GAP}' AND NOT {schedule_changed})"
                 if include_recheck else "")
        membership += (f" AND ({book_eligible}{saved})"
                       " AND NULLIF(rank.posted->>'native_price_probability','') IS NOT NULL")
    if main_only:
        membership += f""" AND ({line_role}='main' OR (o.venue<>'novig' AND o.line_role='unknown'
            AND COALESCE({sportsbook_role},
                CASE WHEN snap.reference->'main_line_evidence'='true'::jsonb THEN 'main' END)='main'))"""
    if compact:
        parameters["first_page_heads"] = compact["selected"]
        candidate_heads = f"({candidate_heads}) AND (o.id=ANY(%(first_page_heads)s) OR o.id=ANY(%(pins)s))"
    interrupted = _http_pause_gap("book.receipt_source", "o.venue", "book.received_at::timestamptz")
    if not worktable:
        novig_gap = _novig_interrupted("o.venue", "book.received_at::timestamptz", "o.snapshot_id")
        interrupted = f"({interrupted} OR {novig_gap})"
    if not observed and not worktable:
        stream_gap = _stream_interrupted("book.receipt_source", "o.venue", "book.received_at::timestamptz",
                                         subscription="o.book#>>'{receipts,0,subscription_id}'")
        interrupted = f"({interrupted} OR {stream_gap})"
    if priced_only:
        priced_filter = """WHERE book.priced IS DISTINCT FROM false AND book.reason IS NULL
          AND COALESCE(book.lifecycle_until>%(at)s,true)"""
    else:
        priced_filter = ""
    # Fence the small focused head set before PostgreSQL joins snapshot JSON.
    # The full board can stream its broader in-scope heads through the joins.
    # Read committed book facts for both; load depth only to classify an unpriced current offer.
    # Games already resolved the exact native members. Fence those keys
    # before either JSON join, even for an all-lines detail request.
    hydrated = worktable or by_member
    wide = worktable and parameters["show_upcoming"] and not paper
    source_join = _source_event("o.game_link")
    phase = None
    scoped_events = event_id = ""
    source_id = "o.game_link->>'sgo_event_id'"
    if wide and snapshot_cache is not None:
        # A game can have hundreds of offers. Resolve lifecycle once per
        # current event in this batch, in the same SQL snapshot as its prices.
        event_id = ", o.game_link->>'sgo_event_id' sgo_event_id"
        source_id = "o.sgo_event_id"
        scoped_events = f"""scoped_events AS MATERIALIZED (
            SELECT event.scheduled_start,event.native_event_id,event.facts,
                   {phase_closed("event")} closed
            FROM public.current_event event
            WHERE event.provider='sportsgameodds' AND event.native_event_id IN (
                SELECT sgo_event_id FROM scoped_heads)
        ),"""
        source_join = " LEFT JOIN scoped_events source_event ON source_event.native_event_id=o.sgo_event_id"
        phase = "source_event.closed"
    if hydrated:
        witness_join = _hydrated_reference_sql()
        witnesses = "verdict.checked reference_checked_at, verdict.reference_keys"
        reference_current = (_reference_current("o.game_link", "snap.reference", check_witnesses=False, phase=phase)
                             + " AND NOT COALESCE(verdict.unavailable, false)")
        reference_changed = "COALESCE(verdict.changed, false)"
    else:
        witness_join = ""
        witnesses = f"""CASE WHEN o.venue='novig' THEN {_reference_witnesses('snap.reference')}
                           END reference_inputs"""
        reference_current = _reference_current("o.game_link", "snap.reference")
        reference_changed = _reference_changed("snap.reference")
    head_strategy = "MATERIALIZED" if focused or compact or paper or main_only or by_member or scoped_events else "NOT MATERIALIZED"
    book_strategy = "MATERIALIZED" if priced_only else "NOT MATERIALIZED"
    book_reason = f"COALESCE(book.reason, CASE WHEN {interrupted} THEN '{BOOK_GAP}' END)"
    snapshot_payload = "s.payload" if worktable else f"""CASE WHEN %(show_all)s OR %(show_upcoming)s
                OR o.id=ANY(%(pins)s) OR (o.active AND {book_eligible}) THEN s.payload END"""
    checked_book = ""
    pending_join = ""
    publication_reason = _reference_publication_reason(reference_delivery_revision='snap.reference_delivery_revision')
    worktable_fields = ""
    if worktable:
        pending_join = f"""LEFT JOIN public.native_trading_reference_pending pending
            ON pending.event_id={source_id} AND NOT (o.id=ANY(pending.unaffected_ids))"""
        publication_reason = """CASE WHEN pending.event_id IS NOT NULL
            AND pending.revision IS DISTINCT FROM snap.reference_delivery_revision
            THEN 'native_reference_publication_pending' ELSE o.game_link->>'reference_publication_reason' END"""
        # The exact confirmation lives in the same snapshot already joined for
        # valuation. Read it once and reuse the result for every projection.
        interruption = _novig_interrupted(
            "o.venue", "o.received_at::timestamptz", "o.snapshot_id",
            confirmation="(snap.book_evidence->>'confirmed_at')::timestamptz",
        )
        checked_book = f"""LEFT JOIN LATERAL (
            SELECT COALESCE(o.book_reason, CASE WHEN {interruption} THEN '{BOOK_GAP}' END) reason
            OFFSET 0
        ) checked_book ON true"""
    cache_fields = ""
    view = 'snap."row"'
    reuse = (snapshot_cache is not None and wide and ids is None and not search
             and not parameters["sort_age"] and not (focused or main_only or priced_only))
    if reuse:
        # A hit still joins the current head, book, snapshot, schedule and
        # pending publication in this transaction. Suppress only JSON
        # expansion for unchanged, priced, reference-free exchange offers.
        # Require a priced book so book_observed needs no snapshot fallback.
        cacheable = """o.venue IN ('kalshi','polymarket_us') AND o.priced IS TRUE
            AND o.reference_valid_until IS NULL AND pending.event_id IS NULL"""
        hit = f"({cacheable} AND o.snapshot_id=ANY(%(cached)s::text[]))"
        snapshot_payload = f"CASE WHEN {hit} THEN NULL ELSE s.payload END"
        cache_fields = f""", {hit} cache_hit, ({cacheable}
            AND snap.reference IS NULL AND snap.dashboard_last_known IS NULL
            AND snap.dashboard_calculation IS NULL AND snap.dashboard_depth IS NULL) cacheable"""
        view += "::text"
    if hydrated:
        worktable_fields = f""",{view} AS view{cache_fields}, snap.game_link->>'sgo_event_id' source_event_id,
            snap.reference->'main_line_evidence' reference_main_line,
            snap.reference->>'book' reference_book,
            CASE WHEN o.venue<>'novig' THEN {sportsbook_role} END sportsbook_line_role,
            snap.book @? '$.receipts[*] ? (@.status == 200)' has_http_book,
            true show_witnesses
            {_dashboard_witness_columns('snap', 'snap."row"')}"""
        if by_member:
            worktable_fields += ",snap.reference"
    # Paper needs scalar selection inputs and the identity/clock of its ledger
    # witness. Full depth, contracts, and reference documents stay in PostgreSQL
    # until a head clears the exact before-fee screen.
    paper_fields = """, snap."row"->'id' paper_offer_id,
        rank.posted->'native_price_probability' paper_price,
        snap.reference->'probability' paper_probability,
        jsonb_typeof(snap.reference)='object' paper_reference_object,
        COALESCE(snap.reference NOT IN ('null','{}','[]','""','false','0'),false) paper_has_reference,
        COALESCE(snap.reference->'main_line_evidence'='true'::jsonb,false) paper_reference_main,
        o.family paper_family,snap."row"->>'period' paper_period,
        snap.book->>'received_at' paper_received_at""" if paper else ""
    calculation_fields = ("NULL committed_depth,NULL committed_calculation" if paper else """
        CASE WHEN %(qualified)s OR (o.venue='novig' AND NOT %(show_all)s) THEN snap.dashboard_depth END committed_depth,
        CASE WHEN %(qualified)s OR (o.venue='novig' AND NOT %(show_all)s) THEN snap.dashboard_calculation END committed_calculation""")
    snapshot_join = """JOIN LATERAL (
        SELECT payload FROM public.native_trading_snapshot WHERE id=o.snapshot_id LIMIT 1
    ) s ON true""" if paper or hydrated else "JOIN public.native_trading_snapshot s ON s.id=o.snapshot_id"
    book_summary_join = """JOIN LATERAL (
        SELECT lifecycle_until,priced,receipt_source,received_at,reason
        FROM public.native_trading_book_summary WHERE offer_id=o.id LIMIT 1
    ) book ON true""" if paper or hydrated else "JOIN public.native_trading_book_summary book ON book.offer_id=o.id"
    # The worktable freezes membership once before taking these batches. Feed
    # that ordered list to primary-key lookups instead of rescanning each table.
    head_source = """unnest(%(worktable_heads)s::text[]) head(id) CROSS JOIN LATERAL (
            SELECT id,snapshot_id,reference_valid_until,active,published_at,starts_at,line_role,
                   game_link,native_event_id,league,family,venue,book
            FROM public.native_trading_offer WHERE id=head.id LIMIT 1
        ) o""" if worktable else f"""public.native_trading_offer o
            WHERE o.published_at<=%(at)s AND ({candidate_heads})"""
    query = (
        f"""WITH scoped_heads AS {head_strategy} (
          SELECT o.id,o.snapshot_id,o.reference_valid_until,o.active,o.published_at,o.starts_at,o.line_role,
                 o.game_link,o.native_event_id,o.league,o.family,o.venue,o.book{event_id}
          FROM {head_source}
        ), {scoped_events} book_heads AS {book_strategy} (
          SELECT o.id,o.snapshot_id,o.reference_valid_until,o.active,o.published_at,o.starts_at,o.line_role,
                 o.game_link,o.native_event_id,o.league,o.family,o.venue,
                 o.book, book.lifecycle_until, book.priced,book.receipt_source,book.received_at,
                 {book_reason} book_reason{',o.sgo_event_id' if scoped_events else ''}
          FROM scoped_heads o {book_summary_join}
          {priced_filter}
        )
        SELECT o.id,o.snapshot_id,o.reference_valid_until,o.active,o.published_at,
        o.venue,o.family,snap."row"->>'period' period,o.receipt_source,
        (snap."row"->>'reference_checked_at')::timestamptz committed_reference_checked_at,
        CASE WHEN o.venue='novig' AND jsonb_typeof(snap.reference->'required_input_prices')='array'
             THEN LEAST(COALESCE((snap.reference->>'trusted_book_count')::integer,0),
                        jsonb_array_length(snap.reference->'required_input_prices') / 2) ELSE 0 END reference_pair_count,
        CASE WHEN {legacy_novig} AND o.line_role='unknown' AND o.reference_valid_until IS NOT NULL
             THEN {legacy_main_books_sql('snap.reference')} END legacy_main_books,
        {witnesses},
        {schedule_changed} schedule_changed,
        CASE WHEN {schedule_changed} THEN 'native_schedule_changed'
             ELSE {reason_column} END book_reason,
        CASE WHEN o.priced THEN true
             WHEN %(qualified)s AND o.active AND {book_eligible}
                  AND NULLIF(rank.posted->>'native_price_probability', '') IS NULL
             THEN (o.book->'levels' NOT IN ('[]'::jsonb,'null'::jsonb)
                   OR (o.book->>'complete')::boolean IS TRUE) IS TRUE
             ELSE false END book_observed,
        {book_eligible} book_eligible,
        {execution_until} execution_valid_until,
        o.lifecycle_until,{publication_reason} reference_publication_reason,
        o.game_link,o.line_role head_line_role,{line_role} line_role,rank.bet_id,rank.kickoff,
        rank.calculation->>'net_ev_ratio' net_ev_ratio,
        COALESCE(rank.calculation->>'reason',rank.liquidity->>'reference_reason',
                 rank.liquidity->>'reason') valuation_reason,
        {calculation_fields},
        {occurrence_start} occurrence_start, o.starts_at member_start,
        LEAST(o.lifecycle_until,o.starts_at,
            (source_event.scheduled_start)::timestamptz) ranked_until,
        rank.display->>'posted_odds' posted_odds,snap.fee_mode,
        rank.posted->>'native_price_probability' posted_probability,
        rank.liquidity->>'best_level_purchase_usd' best_level_purchase_usd,
        CASE WHEN %(show_all)s THEN EXTRACT(EPOCH FROM
          (rank.times->>'received_at')::timestamptz) END saved_received_clock,
        CASE WHEN %(sort_age)s THEN EXTRACT(EPOCH FROM
          COALESCE(CASE WHEN o.venue<>'novig' THEN rank.times->>'confirmed_at' END,
            rank.times->>'source_at',rank.times->>'received_at',rank.times->>'state_changed_at')::timestamptz) END quote_clock,
        CASE WHEN o.reference_valid_until IS NOT NULL AND (
          o.active OR %(show_upcoming)s OR o.id=ANY(%(pins)s)) THEN
        """
        + reference_current
        + """ ELSE true END reference_current,
        CASE WHEN o.reference_valid_until IS NOT NULL THEN """
        + reference_changed
        + """ ELSE false END reference_changed,
        """
        + _game_closed("o.game_link", "%(at)s", phase=phase)
        + """ game_closed,
        o.starts_at<=%(at)s OR o.starts_at>%(until)s outside_window
        """ + in_scope + pin_verdict + paper_fields + worktable_fields + " FROM book_heads o " + snapshot_join
        + source_join
        + f""" {pending_join} LEFT JOIN LATERAL jsonb_to_record({snapshot_payload})
        snap("row" jsonb, fee_mode jsonb, reference jsonb, reference_delivery_revision text,
             {'book_evidence jsonb,book jsonb,game_link jsonb,dashboard_last_known jsonb,' if hydrated else ''}
             {'book jsonb' if paper else 'dashboard_depth jsonb, dashboard_calculation jsonb'}) ON true
        {checked_book}
        {witness_join}
        LEFT JOIN LATERAL jsonb_to_record(snap."row")
            rank(bet_id text,kickoff text,calculation jsonb,display jsonb,game text,times jsonb,
                 posted jsonb,liquidity jsonb) ON true
        """
        + membership
    )
    if worktable:
        # Fix membership in the caller's repeatable-read snapshot, then
        # hydrate bounded sets regardless of how large any venue grows.
        if ids is not None:
            heads = list(ids)
        else:
            heads = db.execute(
                f"""SELECT o.id{',o.snapshot_id' if reuse else ''} FROM public.native_trading_offer o
                WHERE o.published_at<=%(at)s AND ({candidate_heads})
                ORDER BY o.venue,o.league,o.native_event_id,o.id""", parameters).fetchall()
        batch = NOVIG_HEAD_BATCH if ids is not None else DASHBOARD_WORKTABLE_HEAD_BATCH
        rows = []
        executing = decoding = 0
        for offset in range(0, len(heads), batch):
            began = monotonic()
            group = heads[offset:offset + batch]
            if ids is None:
                if reuse:
                    parameters["cached"] = [head["snapshot_id"] for head in group
                                            if head["snapshot_id"] in snapshot_cache]
                group = [head["id"] for head in group]
            cursor = db.execute(query, dict(parameters, worktable_heads=group))
            received = monotonic()
            rows.extend(cursor.fetchall())
            executing += received - began
            decoding += monotonic() - received
        if reuse:
            began = monotonic()
            _hydrate_snapshots(rows, snapshot_cache)
            decoding += monotonic() - began
        timings['head_execute'] = executing * 1000
        timings['head_decode'] = decoding * 1000
    else:
        rows = db.execute(query, parameters).fetchall()
    timings["eligibility"] = (monotonic() - start) * 1000
    if focused and len(rows) > read_limit:
        raise DashboardLiveCapacity
    start = monotonic()
    current = []
    tracked = {}
    pinned_ids = set(pins)
    if hydrated:
        for row in rows:
            if row["venue"] == "novig":
                keys = row["reference_keys"] or []
                # Games historically omits falsey non-string IDs as well as
                # absent IDs. Preserve that boundary for malformed snapshots.
                row["reference_keys"] = [pair for pair in keys if pair[0]] if by_member else keys
            else:
                row.pop("reference_keys")
            if row["view"] is not None:
                row["view"]["main_line_verified"] = verified_main_line(
                    row["view"].get("line_role"), {"main_line_evidence": row.pop("reference_main_line")})
                row["view"]["sportsbook_line_role"] = row.pop("sportsbook_line_role")
    else:
        _novig_reference_checks(db, rows, at=at)
    if worktable:
        # With inline witnesses, head_execute includes the SQL verdict.
        # This clock covers the remaining Python witness preparation.
        timings['head_witnesses'] = (monotonic() - start) * 1000
    health = parameters.get('reference_health')
    if health is None and (rows or qualified):
        health = parameters['reference_health'] = _reference_health(db, at)
    for found in rows:
        if found["bet_id"] is None:
            continue
        if found.get("remove_pin"):
            removed_pins.append(dict(id=found["id"], venue=found["venue"],
                                     ranked_bet_id=hashed(dashboard_bet_key(found)),
                                     outside_odds_filter=True, eligibility_reason="outside_odds_filter"))
            continue
        if rejected_reference(health, (found.get('game_link') or {}).get('sgo_event_id'),
                              found['committed_reference_checked_at']):
            found['reference_publication_reason'] = 'reference_update_rejected'
        reference_interrupted = bool(health and health['interrupted'])
        if found["venue"] == "novig" and health["through"]:
            current_check = found["reference_checked_at"]
            committed_check = found["committed_reference_checked_at"]
            if not (current_check and committed_check and min(current_check, committed_check) > health["through"]):
                reference_interrupted = True
        if found["venue"] in net_win.VENUES and health["through"]:
            checked = found["committed_reference_checked_at"]
            if not checked or checked <= health["through"]:
                reference_interrupted = True
        item = classify_head(found, observed=observed, paper=paper, at=at, mode=mode,
                             reference_interrupted=reference_interrupted, filter_odds=qualified and filter_odds,
                             longest=longest, shortest=shortest)
        if found["id"] in pinned_ids:
            tracked[found["id"]] = item
        if not (found["game_closed"] or found["outside_window"] or observed and found["schedule_changed"]):
            current.append(item)
    if wide and current and not health['interrupted']:
        explain_missing_pairs(db, current, at=at, batch_size=DASHBOARD_WORKTABLE_HEAD_BATCH)
    timings["head_classification"] = (monotonic() - start) * 1000
    return current, tracked, mode, search_filter, len(rows)


def current_offers(
    db, *, at, until=None, games=None, members=None, sport=None, family=None, event=None, ids=None,
    paper=False, exact=False, priced_only=False, main_only=False, observed=False, include_recheck=False,
    comparison_stake=DASHBOARD_STAKE_USD,
):
    """Read current offers on the Dashboard's published basis without paging.

    A paper read adds the exact sizing inputs and retains observed offers for
    the decision record. The executable flag identifies candidates for sizing.
    """
    if (games is not None and not games) or (members is not None and not members) or (ids is not None and not ids):
        return []
    pins = list(ids or ()) if exact else []
    by_member = members is not None and observed and priced_only and not (paper or exact)
    parameters = dict(at=at, until=min(until or at + HORIZON, at + HORIZON),
                      show_all=False, show_upcoming=True, qualified=True, fresh_only=False,
                      sport=sport, family=family, venue=None, sort_age=False, pins=pins)
    rows, tracked, mode, *_ = _current_market_heads(
        db, at=at, timings={}, event=event, games=games, members=members, ids=ids, pins=pins,
        priced_only=priced_only, main_only=main_only, include_recheck=include_recheck, by_member=by_member,
        observed=observed, parameters=parameters,
    )
    if exact:
        rows = list(tracked.values())
    if observed and not paper:
        apply_market_deadlines(rows, tracked, at=at)
    stake, shortest, longest = F(comparison_stake), F(1), F(0)
    # Game and Details reads share the Dashboard's default admission, while
    # legacy paper reads and manual comparison budgets retain their own size.
    minimum = (F(DASHBOARD_MIN_DEPTH_USD) if observed and not paper and stake == F(DASHBOARD_STAKE_USD)
               else stake)
    _rank_dashboard_depth(db, rows, at=at, mode=mode, minimum=minimum, stake=stake, shortest=shortest, longest=longest)
    # Games already has the projection, exact witnesses and interruption
    # verdict on each classified head. Direct and paper reads reopen evidence.
    if by_member:
        interrupted = parameters["reference_health"]["interrupted"]
    else:
        displayed = _dashboard_displayed(
            db, {row["snapshot_id"] for row in rows}, show_witnesses=True,
            include_reference=True, include_inputs=paper, exact=exact,
        )
        interrupted = bool(displayed) and _reference_interrupted(db, at)
    offers = []
    for row in sorted(rows, key=lambda item: item["id"]):
        saved = row if by_member else displayed[row["snapshot_id"]]
        authority = row.get("quote_authority")
        if not row.get("dashboard_depth"):
            row["eligibility_reason"] = dashboard_exclusion(row, stake=minimum, shortest=shortest, longest=longest)
        quote = dashboard_row(saved["view"], {
            **row, **saved, "show_witnesses": True, "reference_interrupted": interrupted or row.get("reference_interrupted"),
            "upcoming_unranked": "eligibility_reason" in row,
        })
        if observed and not paper and row.get("eligibility_reason"):
            quote["eligibility_reason"] = row["eligibility_reason"]
        reason = current_reference_reason(row)
        if row["venue"] in net_win.VENUES and row.get("reference_interrupted"):
            reason = reason or "reference_source_interrupted"
        link = row["game_link"]
        offers.append(dict(
            snapshot_id=row["snapshot_id"], published_at=row["published_at"], game_link=link, quote=quote,
            event_id=link.get("sgo_event_id") or quote["venue"] + ":" + quote["native_source"]["native_event_id"],
            starts_at=row["occurrence_start"], member_start=row["member_start"],
            reference=None if reason else saved["reference"],
            reference_valid_until=None if reason else row["reference_valid_until"],
            executable=authority["eligible"] if authority is not None else bool(
                row["fresh"] and not row["execution_expired"] and row["posted_probability"]
                and (row["venue"] not in net_win.VENUES or not (reason or row["valuation_gap"]))),
            **({"quote_authority": authority} if authority is not None else {}),
            **({key: saved[key] for key in ("book", "record")} if paper else {}),
            **(dict(payload=saved["payload"], state=dict(row, reference_checked_at=(
                row["reference_checked_at"] if authority is not None else saved["reference_checked_at"])),
                    fee_mode=mode) if exact else {}),
        ))
    return offers


def _novig_board_heads(db, *, at, until, previous, seen, view_ids, interrupted, continuation=None):
    # Read scalar clocks before any snapshot JSON. Prioritize visible
    # selections and recently published changes, including reference replay.
    # Republished references can change a row whose last native receipt is
    # old or lacks Production authority. Hydrate it without renewing its book.
    # The summary trigger runs on every offer write, including withdrawal
    # and same-price confirmation. Compare MVCC versions only within this
    # short overlap, never use a timestamp as a commit-order cursor. A late
    # commit with an earlier publish time must still reach the overlay.
    rows = db.execute("""
        WITH candidates AS (
            SELECT head.offer_id, head.published_at, head.xmin::text AS version, head.sgo_event_id,
                   candidate.recent_book AND head.starts_at>%s AND head.starts_at<=%s AS current_book,
                   head.offer_id=ANY(%s::text[]) AS visible,
                   COALESCE(head.active AND head.reason IS NULL AND head.receipt_source=%s
                            AND head.published_at<=%s, false) AS background
            FROM public.native_trading_book_summary head
            CROSS JOIN LATERAL (SELECT head.received_at::timestamptz received) clock
            CROSS JOIN LATERAL (SELECT COALESCE(head.active AND head.reason IS NULL AND head.priced
                AND head.receipt_source=%s AND head.published_at>%s,false) recent_book) candidate
            WHERE head.venue='novig' AND head.published_at<=%s
              AND ((head.receipt_source=%s AND clock.received>=%s) OR head.published_at>=%s
                   OR head.offer_id=ANY(%s::text[]))
        ), recent AS MATERIALIZED (
            SELECT * FROM candidates
            WHERE visible OR (NOT current_book, offer_id) > (%s::boolean, %s::text)
            ORDER BY visible DESC, current_book DESC, offer_id
            LIMIT %s
        )
        SELECT recent.*, pending.revision, schedule.xmin::text AS schedule_version
        FROM recent
        LEFT JOIN public.native_trading_reference_pending pending ON pending.event_id=recent.sgo_event_id
        LEFT JOIN public.current_event schedule ON schedule.provider='sportsgameodds'
            AND schedule.native_event_id=recent.sgo_event_id
        ORDER BY visible DESC, current_book DESC, offer_id
    """, (at, until, list(view_ids), NOVIG_PRODUCTION_SOURCE, at - timedelta(seconds=DASHBOARD_REFRESH_SECONDS),
          NOVIG_PRODUCTION_SOURCE, at - timedelta(seconds=DASHBOARD_REFRESH_SECONDS), at,
          NOVIG_PRODUCTION_SOURCE, at - NOVIG_BOARD_RECENT, at - NOVIG_BOARD_RECENT,
          list(view_ids), *(continuation or (False, '')), DASHBOARD_LIVE_MAX_HEADS + 1)).fetchall()
    heads, generations, older = [], {}, set()
    urgent = False
    for row in rows[:DASHBOARD_LIVE_MAX_HEADS]:
        identity = row['offer_id']
        generation = row['version'], row['published_at'], row['revision'], row['schedule_version'], interrupted
        generations[identity] = generation
        # Always recheck live authority. Only an unchanged, already expired
        # Production image can be retained instead of decoding its JSON again.
        if previous.get(identity) == generation and not row['visible']:
            continue
        heads.append(identity)
        if row['visible'] or not row['background']:
            urgent |= seen.get(identity) != generation
        elif identity not in seen:
            older.add(identity)
    deferred = 0
    # After a protected pause the first read can be entirely expired.
    # Limit that work too so the next live notice need only wait for one
    # slice. A protected pause can accumulate hundreds of stale offers.
    budget = NOVIG_BACKGROUND_HEADS if urgent else 2 * NOVIG_BACKGROUND_HEADS
    if len(older) > budget:
        # Never defer a withdrawal, an empty current receipt, a visible
        # selection or any change to an already observed generation.
        tail = [identity for identity in heads if identity in older][budget:]
        for identity in tail:
            generations.pop(identity)
        heads = [identity for identity in heads if identity in generations]
        deferred = len(tail)
    # Advance a stable keyset, never a publication timestamp. A changing
    # prefix cannot exclude a quiet tail. A visible or newly committed ID
    # always bypasses the cursor, even between continuation turns.
    more = len(rows) > DASHBOARD_LIVE_MAX_HEADS
    if deferred or more:
        # Stop immediately before the first unprocessed old receipt. Even
        # if every foreground ID changes on every turn the tail progresses.
        stop = next(i for i, row in enumerate(rows) if row['offer_id'] == tail[0]) if deferred else DASHBOARD_LIVE_MAX_HEADS
        last = rows[stop - 1]
        continuation = not last['current_book'], last['offer_id']
    else:
        continuation = None
    return heads, generations, more, deferred, continuation


def dashboard(
    db,
    *,
    at,
    until,
    offset=0,
    limit=30,
    sport=None,
    family=None,
    venue=None,
    view=None,
    search=None,
    sort=None,
    min_depth_usd=DASHBOARD_MIN_DEPTH_USD,
    odds_min=DASHBOARD_ODDS_MIN,
    odds_max=DASHBOARD_ODDS_MAX,
    filter_odds=False,
    live_projection=False,
    pins=(),
    focused=False,
    compact=False,
    worktable=False,
    snapshot_cache=None,
    include_schedule=True,
    recent_novig=False,
    previous_novig=None,
    novig_continuation=None,
    view_ids=(),
    update_scope=None,
    timings=None,
    **_,
):
    """Passive reads over the same 24-hour native inventory; no provider I/O."""
    timings = {} if timings is None else timings
    upcoming = view == "upcoming"
    qualified = upcoming or view in (None, "", "ranked")
    if focused and not (live_projection and qualified):
        raise ValueError("Focused Dashboard requires a ranked projection.")
    # The default filter must not silently turn a $25 stake preview into
    # a $1 purchase. Custom amounts retain the existing preview contract.
    minimum = F(min_depth_usd)
    stake = F(DASHBOARD_STAKE_USD) if minimum == F(DASHBOARD_MIN_DEPTH_USD) else minimum
    shortest = longest = None
    if qualified:
        shortest, longest = ((F(1), F(0)) if worktable
                             else (dashboard_price(odds_min), dashboard_price(odds_max)))
    parameters = dict(
        at=at,
        until=min(until, at + HORIZON),
        show_all=view == "all",
        show_upcoming=upcoming and not focused,
        qualified=qualified,
        fresh_only=view == "fresh",
        sport=sport or None,
        family=family or None,
        venue=venue or None,
        sort_age=sort in ("newest", "oldest"),
        pins=list(pins),
    )
    first_page_heads = None
    recent_heads = None
    if recent_novig:
        from app.comparison.fee_mode import read as read_fee_mode

        start = monotonic()
        previous = seen = {}
        if previous_novig and previous_novig[0] == read_fee_mode(db):
            previous = previous_novig[1]
            seen = previous_novig[2] if len(previous_novig) > 2 else previous
        health = parameters['reference_health'] = _reference_health(db, at)
        recent_heads, generations, sampled, deferred, continuation = _novig_board_heads(
            db, at=at, until=parameters['until'], previous=previous, seen=seen, view_ids=view_ids,
            interrupted=(health['interrupted'], health['through']), continuation=novig_continuation)
        timings['novig_board_heads'] = (monotonic() - start) * 1000
        selected_at = datetime.now(timezone.utc).isoformat()
    if compact:
        start = monotonic()
        first_page_heads = _first_page_heads(db, at=at, until=parameters["until"], limit=limit)
        timings["first_page_heads"] = (monotonic() - start) * 1000
    removed_pins = []
    current, tracked, mode, search_filter, count = _current_market_heads(
        db, removed_pins=removed_pins if live_projection and not worktable else None,
        parameters=parameters, at=at, timings=timings, pins=pins, search=search,
        ids=recent_heads,
        update_scope=update_scope, focused=focused, compact=first_page_heads,
        qualified=qualified, stake=minimum, shortest=shortest, longest=longest, filter_odds=filter_odds,
        observed=True, worktable=worktable, snapshot_cache=snapshot_cache,
    )
    if recent_novig:
        hydrated_at = datetime.now(timezone.utc).isoformat()
    apply_market_deadlines(current, tracked, at=at)
    start = monotonic()
    if view in ("fresh", "unavailable"):
        # The same displayed ask has the same sizing basis in inventory
        # and ranked views. Only the latter applies an EV/odds filter.
        observed = [row for row in current if row["venue"] == "novig" and row["fresh"]]
        _rank_dashboard_depth(db, observed, at=at, mode=mode, stake=stake, minimum=minimum, shortest=F(1), longest=F(0))
        for row in observed:
            if not row.get("dashboard_depth"):
                row.update(net_ev=None, upcoming_unranked=True, eligibility_reason=dashboard_exclusion(
                    row, stake=minimum, shortest=F(1), longest=F(0)))
    price_available = any(
        row["fresh"] and row["posted_odds"] is not None for row in current
    )
    inputs_unavailable = any(row["net_ev"] is None for row in current)
    valuation_coverage = None
    inventory = current if upcoming and not focused else []
    if inventory and filter_odds:
        inventory = [row for row in inventory if not row['outside_odds_filter']]
    timings["classification"] = (monotonic() - start) * 1000
    start = monotonic()
    if qualified:
        current, valuation_coverage = _rank_dashboard_depth(
            db,
            current,
            at=at,
            mode=mode,
            stake=stake, minimum=minimum,
            shortest=shortest,
            longest=longest,
        )
        for item in tracked.values():
            if not item.get("dashboard_depth"):
                item["eligibility_reason"] = dashboard_exclusion(
                    item, stake=minimum, shortest=shortest, longest=longest,
                )
    elif view == "fresh":
        current = [
            row for row in current if row["fresh"] and not row["execution_expired"] and row["posted_odds"] is not None
        ]
    elif view == "unavailable":
        current = [
            row
            for row in current
            if row["posted_odds"] is not None and row["net_ev"] is None
        ]
    timings["current_valuation"] = (monotonic() - start) * 1000
    if focused:
        start = monotonic()
        in_scope = sorted(
            (row for row in current if row["in_scope"]),
            key=lambda row: (-row["net_ev"], row["kickoff"], row["id"]),
        )
        positive = [row for row in in_scope if row["net_ev"] > 0]
        best = {}
        for row in in_scope:
            best.setdefault(dashboard_bet_key(row), row)
        ranked = list(best.values())[:DASHBOARD_PAGE_SIZE]
        ids = {row["snapshot_id"] for row in (*tracked.values(), *positive, *ranked)}
        displayed = _dashboard_displayed(db, ids, show_witnesses=True,
                                         witness_ids={row["snapshot_id"] for row in tracked.values()})
        packet = dashboard_live_packet(tracked, positive, displayed, {},
                                        bool(displayed) and parameters["reference_health"]["interrupted"], ranked=ranked)
        timings["presentation"] = (monotonic() - start) * 1000
        packet["tracked_offers"].extend(removed_pins)
        return dict(packet,
                    filters=dict(min_depth_usd=wire(minimum), odds_min=odds_min, odds_max=odds_max),
                    fee_mode=mode)

    grouped = {}
    start = monotonic()
    if parameters["show_all"]:
        current.sort(
            key=lambda row: (
                row["kickoff"],
                row["line_role"] != "main",
                row["posted_odds"] is None,
                row["id"],
            )
        )
    else:
        current.sort(
            key=lambda row: (
                row["net_ev"] is None,
                -(row["net_ev"] or 0),
                row["kickoff"],
                row["id"],
            )
        )
    for row in current:
        key = dashboard_bet_key(row) if parameters["qualified"] else row["bet_id"]
        grouped.setdefault(key, []).append(row)
    live_total = len(grouped)
    timings["grouping"] = (monotonic() - start) * 1000
    start = monotonic()
    retained = []
    if upcoming:
        ranked_ids = {row["id"] for row in current}
        inventory = [row for row in inventory if row["id"] not in ranked_ids]
        inventory.sort(key=lambda row: (
            row["kickoff"], row["line_role"] != "main",
            not row["fresh"], row["posted_odds"] is None, row["id"],
        ))
        for row in inventory:
            grouped.setdefault(dashboard_bet_key(row), []).append(
                dict(row, upcoming_unranked=True, eligibility_reason=dashboard_exclusion(
                    row, stake=minimum, shortest=shortest, longest=longest,
                ))
            )
    groups = list(grouped.values())
    if parameters["show_all"]:
        for group in groups:
            group.sort(key=lambda row: (-(row["saved_received_clock"] or 0), row["id"]))
    if sort in ("newest", "oldest"):
        direction = -1 if sort == "newest" else 1
        def observation_order(row):
            return (bool(row.get("upcoming_unranked")), bool(row.get("last_seen")),
                    row["quote_clock"] is None, (row["quote_clock"] or 0) * direction, row["id"])

        if not parameters["show_all"]:
            for group in groups:
                group.sort(key=observation_order)
        groups.sort(key=lambda group: observation_order(group[0]))
    page = groups if worktable else groups[offset : offset + limit]
    timings["pagination"] = (monotonic() - start) * 1000
    start = monotonic()
    last_calculations = {}
    visible = [] if worktable else [row for group in page for row in group]
    if live_projection and upcoming and not worktable:
        # Look up historical estimates for displayed or pinned offers only.
        history_ids = sorted({row["id"] for row in (*visible, *tracked.values())
                              if not row.get("dashboard_depth") and not row["game_closed"]
                              # A stale exact valuation is its own dated
                              # witness. Never overwrite it with an older price.
                              and not (row["venue"] in net_win.VENUES and row.get("reference_interrupted")
                                       and row["fresh"] and row["net_ev_ratio"] is not None)
                              and not row["outside_window"]})
        if history_ids:
            retained = _retained_dashboard_depth(
                db, current, parameters=parameters, search_filter=search_filter,
                stake=stake, minimum=minimum, shortest=shortest, longest=longest, offer_ids=history_ids,
            )
        for row in retained:
            last_calculations[row["id"], dashboard_bet_key(row)] = dict(
                id=row["id"], market_id=row["market_id"], venue=row["venue"],
                pull_id="native:" + row["snapshot_id"], revision=row["snapshot_id"],
                net_ev_percent=wire(row["net_ev"] * 100), calculated_at=row["created_at"].isoformat(),
                **(dict(target_profit_usd=row["dashboard_depth"]["target_profit_usd"])
                   if row["dashboard_depth"].get("price_model") else dict(basis_usd=wire(stake))),
                fee_enabled=row["fee_mode"]["enabled"],
                posted_odds=row["posted_odds"],
            )
    timings["retained_visible"] = (monotonic() - start) * 1000
    start = monotonic()
    positive = [row for row in current if row["net_ev"] > 0] if live_projection and qualified and not worktable else []
    displayed = {}
    if not worktable:
        ids = {row["snapshot_id"] for row in visible}
        ids.update(row["snapshot_id"] for row in (*tracked.values(), *positive))
        displayed = _dashboard_displayed(db, ids, show_witnesses=upcoming or (live_projection and qualified))
    # A cold page can have no heads precisely because the source is down.
    # Carry the same verdict used for classification even on an empty page.
    health = parameters.get('reference_health')
    reference_interrupted = (health['interrupted'] if health is not None else
                             bool(qualified or displayed) and _reference_interrupted(db, at))
    if upcoming and not worktable:
        # A current head can outlive the recent-history window. Recover its
        # original admitted valuation at the default stake for visible rows
        # only, using the same frozen inputs and booking time as that image.
        missing = {row["snapshot_id"]: row for row in (*visible, *tracked.values())
                   if not row.get("dashboard_depth") and (not row["fresh"] or row.get("execution_expired"))
                   and not row["game_closed"] and not row["outside_window"]
                   and (row["id"], dashboard_bet_key(row)) not in last_calculations
                   and _default_dashboard_inputs(displayed[row["snapshot_id"]]["view"])}
        if missing:
            for revision, evidence in _dashboard_inputs(db, missing.values()).items():
                row = missing[revision]
                saved = _default_dashboard_calculation(displayed[revision]["view"], evidence)
                if saved:
                    last_calculations[row["id"], dashboard_bet_key(row)] = saved
    values = []
    for group in page:
        quotes = []
        for row in group:
            saved = row if worktable else displayed[row["snapshot_id"]]
            quote = dashboard_row(
                saved["view"] if worktable else projection_view(saved["view"]),
                {**row, **saved, "wide_projection": snapshot_cache is not None,
                 "show_saved": parameters["show_all"] or worktable, "show_upcoming": upcoming,
                 "reference_interrupted": reference_interrupted or row.get("reference_interrupted")},
            )
            if parameters["qualified"]:
                quote["ranked_bet_id"] = hashed(dashboard_bet_key(row))
                if reason := row.get("eligibility_reason"):
                    quote["eligibility_reason"] = reason
                if not row.get("last_seen") and not row.get("upcoming_unranked"):
                    quote["ranked_until"] = row["ranked_until"].isoformat()
                if previous := last_calculations.get((row["id"], dashboard_bet_key(row))):
                    quote["last_calculation"] = previous
            if worktable:
                quote["_posted_probability"] = row["posted_probability"]
                quote["_valuation_unavailable"] = (row["valuation_gap"] is not None or row["net_ev"] is None
                                                   or "venue_depth" in row and not row.get("dashboard_depth"))
                # The worktable owns one copy. The page expands the display alias.
                if "dashboard_depth" in quote:
                    quote.pop("dashboard_depth")
            quotes.append(quote)
        best, *others = quotes
        best["other_quotes"] = others
        values.append(best)
    packet = dict(
        rows=values,
        total=len(grouped),
        **({"live_total": live_total} if parameters["qualified"] else {}),
        offset=offset,
        stored_offers=first_page_heads["offers"] if first_page_heads else count,
        filters=dict(
            min_depth_usd=wire(minimum), odds_min=odds_min, odds_max=odds_max
        )
        if parameters["qualified"]
        else None,
        valuation_coverage=valuation_coverage,
        source_authority="official_venue_apis",
        availability=dict(
            price_available=price_available,
            inputs_unavailable=inputs_unavailable,
            pull_incomplete=False,
            reference_interrupted=reference_interrupted,
        ),
    )
    if worktable:
        packet["fee_mode"] = mode
        if recent_heads is not None:
            packet['novig_refresh_ids'] = recent_heads
            packet['novig_generations'] = generations
            packet['novig_selected_at'] = selected_at
            packet['novig_hydrated_at'] = hydrated_at
            if deferred:
                packet['novig_deferred_heads'] = deferred
            if sampled or deferred:
                packet['novig_sampled'] = True
            if continuation:
                packet['novig_continuation'] = continuation
    elif live_projection and qualified:
        packet.update(dashboard_live_packet(tracked, positive, displayed, last_calculations, reference_interrupted))
        packet["tracked_offers"].extend(removed_pins)
        packet["fee_mode"] = mode
    if first_page_heads and first_page_heads["offers"] > len(first_page_heads["selected"]):
        packet["landing_sampled"] = True
    timings["presentation"] = (monotonic() - start) * 1000
    if upcoming and include_schedule:
        start = monotonic()
        schedule = current_games(
            db, at=at, until=parameters["until"], sport=sport, family=family, venue=venue, search=search,
        )
        if worktable:
            packet["scheduled_games"] = schedule
        else:
            packet["scheduled_games"], packet["schedule_only"] = schedule_display(schedule)
        timings["schedule_only"] = (monotonic() - start) * 1000
    return packet


def quote_instrument(value):
    book, record, game_link = value["book"], value["record"], value["game_link"]
    event = record["event"]
    return hashed(
        [
            value["row"]["market_id"],
            expected(record),
            [event.get(field) for field in ("id", "home", "away", "occurrence_id", "game_number")],
            [game_link.get(field) for field in ("canonical_game_id", "sgo_event_id", "native_start", "sgo_start")],
            [book.get(field) for field in IDENTITY],
            book["contract"].get("starts_at"),
            book["contract"].get("settlement"),
        ]
    )


def _novig_target_preview(output, current, value, target, at):
    authority = current["quote_authority"]
    book_until = authority["book_valid_until"]
    quote = dict(current["quote"], reference=current["reference"])
    if not current["state"]["active"]:
        return dict(output, liquidity=posted_profit_unknown(target, "native_market_withdrawn"))
    if quote["book_status"] != "fresh":
        return dict(output, liquidity=posted_profit_unknown(target, authority["reason"]))
    quote["observed_until"] = quote["eligible_until"]
    if not book_until or book_until <= at:
        deadline = (book_until or at).isoformat()
        depth = dict(posted_profit_unknown(target, authority["reason"]), valid_until=deadline)
        return dict(output, liquidity=depth, preview_offer=quote)
    book, ref = value["book"], current["reference"]
    depth = evaluate_current_net_win(
        book, at=at, target=target, probability=ref["probability"] if ref else None,
        expected=expected(value["record"]), book_valid_until=book_until,
        fees_enabled=current["fee_mode"]["enabled"],
    )
    reference_until = authority["reference_valid_until"]
    deadline = min(book_until, reference_until).isoformat() if authority["eligible"] else book_until.isoformat()
    depth.update(fee_mode=current["fee_mode"],
                 published_at=current["published_at"].isoformat(), valid_until=deadline,
                 book_valid_until=book_until.isoformat(),
                 reference_valid_until=reference_until.isoformat() if reference_until else None)
    return dict(output, liquidity=depth, liquidity_evidence=book, preview_offer=quote)


def detail(db, query, *, at, stake="100", frozen=False, quote_identity=None):
    from app.dashboard.local_security import PublicRequestError
    from app.comparison.fee_mode import read as read_fee_mode

    snapshot = query["pull_id"].removeprefix("native:")
    http_gap = _http_pause_gap("s.payload#>>'{book,receipts,0,source}'", "s.payload#>>'{book,venue}'",
                               "(s.payload#>>'{book,received_at}')::timestamptz")
    columns = (
        "SELECT s.payload, s.created_at published_at, "
        + REFERENCE_CURRENT
        + " reference_current, "
        + _reference_changed("(s.payload->'reference')")
        + " reference_changed, "
        + _reference_check(_reference_witnesses("(s.payload->'reference')"))
        + " reference_checked_at, "
        + f"COALESCE(s.payload#>>'{{book,reason}}', CASE WHEN {http_gap} THEN '{BOOK_GAP}' END)"
        + " book_reason, "
        + GAME_CLOSED
        + " game_closed, "
        + _schedule_changed("(s.payload->'game_link')")
        + " schedule_changed, "
        "s.payload#>>'{row,liquidity,reference_valid_until}' reference_valid_until, "
        + _reference_publication_reason() + " reference_publication_reason, "
        "COALESCE(o.active AND o.book=s.payload->'book', false) book_current "
    )
    join = " FROM public.native_trading_snapshot s LEFT JOIN public.native_trading_offer o ON o.id=s.offer_id "
    lookup = " WHERE s.id=%s AND s.offer_id=%s"
    keys = snapshot, query.get("offer_id")
    target_profit = query.get("target_profit_usd")
    preview_requested = "amount" in query or target_profit is not None
    output = {}

    def unavailable(reason):
        liquidity = (unknown(reason, stake=stake) if target_profit is None
                     else posted_profit_unknown(target_profit, reason))
        return dict(output, liquidity=liquidity)

    if quote_identity is None:
        if frozen or preview_requested:
            row = db.execute(
                "SELECT s.payload FROM public.native_trading_snapshot s" + lookup, keys
            ).fetchone()
        else:
            row = db.execute(columns + join + SOURCE_EVENT + lookup, (at, *keys)).fetchone()
        if (
            not row
            or query.get("revision") != snapshot
            or row["payload"]["row"]["market_id"] != query["market_id"]
        ):
            raise PublicRequestError("Exact native offer revision unavailable.")
        payload = row["payload"]
        output = dict(
            native_offer=payload,
            liquidity_evidence=payload["book"],
            selected_offer=dict(
                normalized_record=payload["record"],
                calculation=payload["row"]["calculation"],
            ),
        )
        if frozen:
            return dict(output, liquidity=payload["row"]["liquidity"])
        quote_identity = quote_instrument(payload)
    if preview_requested or query.get("liquidity") == "1":
        output["_quote_identity"] = quote_identity
    current = None
    if preview_requested:
        output["liquidity_evidence"] = None
        # The selected purchase budget is independent of the optional
        # target net profit. Both previews must use the same committed head.
        comparison_stake = query.get("comparison_stake_usd") or DASHBOARD_STAKE_USD
        offers = current_offers(db, at=at, ids=[query["offer_id"]], exact=True, observed=True,
                                comparison_stake=comparison_stake)
        if not offers:
            return unavailable("native_observation_superseded")
        current = offers[0]
        value = current["payload"]
        if quote_instrument(value) != quote_identity:
            return unavailable("native_identity_changed")
        row = dict(current["state"], book_current=current["state"]["active"])
    else:
        value = row["payload"]
    book = value["book"]
    if current and target_profit is not None and book["venue"] == "novig":
        return _novig_target_preview(output, current, value, target_profit, at)
    game_link = value["game_link"]
    kickoff = min(
        stamp(start)
        for start in (book["contract"]["starts_at"], game_link.get("native_start"), game_link.get("sgo_start"))
        if start
    )
    if row["game_closed"] or kickoff <= at:
        return unavailable("native_game_started")
    if row["schedule_changed"]:
        return unavailable("native_schedule_changed")
    invalid = current_reference_reason(row)
    if book["venue"] in net_win.VENUES:
        if current:
            interrupted = row.get("reference_interrupted")
        else:
            health = _reference_health(db, at)
            checked = value["row"].get("reference_checked_at")
            if rejected_reference(health, game_link.get('sgo_event_id'), checked):
                invalid = invalid or 'reference_update_rejected'
            interrupted = health["interrupted"] or health["through"] and (
                not checked or stamp(checked) <= health["through"])
        if interrupted:
            invalid = invalid or "reference_source_interrupted"
    if (book["venue"] in net_win.VENUES and row["reference_valid_until"]
            and stamp(row["reference_valid_until"]) <= at):
        invalid = invalid or "reference_stale"
    ref = None if invalid else value["reference"]
    reason = invalid or value.get("reference_reason")
    book_until = _book_lifecycle_deadline(book, kickoff)
    book_reason = row['book_reason']
    if not row['book_current']:
        book_reason = book_reason or 'native_observation_superseded'
    elif book_until <= at:
        book_reason = book_reason or 'native_market_halted'
    if book_reason:
        if (preview_requested and row['book_current'] and book_reason == BOOK_GAP
                and row['published_at'] <= at):
            output["liquidity_evidence"] = book
            output["preview_offer"] = dict(
                current["quote"], book_status="needs_recheck", reference=ref,
                last_calculation=(value.get("dashboard_last_known") or {}).get("last_calculation"),
            )
        return unavailable(book_reason)
    mode = current["fee_mode"] if current else read_fee_mode(db)
    at_posted_price = query.get("price_scope") != "displayed_depth"
    if preview_requested:
        if row["published_at"] > at or not (book.get("levels") or book.get("complete")):
            return unavailable("book_unobserved")
        if (book["venue"] in net_win.VENUES and target_profit is not None and F(target_profit) == net_win.TARGET
                and value.get("fee_mode") == mode and not invalid
                and value["row"]["liquidity"].get("version") == net_win.VERSION):
            # A default check is a read of this exact valuation. Only custom
            # sizing requests need to run a second calculation.
            price_model = dict(value["row"]["liquidity"], custom_preview=False,
                               valid_until=book_until.isoformat(), book_valid_until=book_until.isoformat())
            return dict(output, liquidity=price_model, liquidity_evidence=book,
                        preview_offer=dict(current["quote"], reference=ref))
        until = kickoff if ref else None
        book_evidence = value.get("book_evidence") or native_book(book, at=at, known_at=row["published_at"])
        projected = dict(book_evidence, current_until=book_until.isoformat(), reason=None)
        updated = projection(
            value["record"],
            book,
            value["game_link"],
            ref,
            until,
            reason,
            at=at,
            stake=stake,
            target_profit=target_profit,
            fee_mode=mode,
            at_posted_price=at_posted_price,
            book_evidence=projected,
        )["row"]
        if lane := quote_lane(book):
            updated['times']['quote_lane'] = lane
        preview = updated["liquidity"]
        if book["venue"] in net_win.VENUES:
            preview["custom_preview"] = target_profit is None or F(target_profit) != net_win.TARGET
        # A valid price grid is independent of an available reference or fee model.
        if preview.get("limit_price") is None and target_profit is None:
            return unavailable(preview.get("reason") or "book_unobserved")
        valid_until = book_until.isoformat()
        limit_reason = "kickoff" if book_until == kickoff else "market_lifecycle"
        preview.update(published_at=row["published_at"].isoformat(),
                       valid_until=valid_until, book_valid_until=valid_until)
        if preview.get("reason") == "fee_rounding_ambiguous" and target_profit is None:
            preview = {key: value for key, value in preview.items() if not key.startswith("modeled_")}
            preview.update(size_status="unknown", full_size_supported=False, supported_eligible=False)
        if target_profit is None and preview.get("modeled_stake_usd") is not None:
            commitment = F(preview["modeled_stake_usd"])
            preview["unfilled_stake_usd"] = wire(F(stake) - commitment)
            preview["modeled_win_receipt_usd"] = wire(commitment + F(preview["modeled_win_profit_usd"]))
        if (target_profit is None and at_posted_price and preview.get("full_size_supported")
                and updated["calculation"].get("net_ev_ratio") is not None):
            # Preserve the board's calculation clock only for the same published
            # revision, posted price, fee policy, amount and valuation.
            calculation = dashboard_calculation(preview)
            quote = current["quote"]
            depth = quote.get("dashboard_depth") or {}
            published = quote["calculation"]
            if (quote["revision"] == current["snapshot_id"] and not invalid
                    and depth.get("price_limit_policy") == "explicit_limit"
                    and depth.get("limit_price") == preview.get("limit_price")
                    and depth.get("fee_mode") == mode and depth.get("full_size_supported")
                    and all(published.get(k) == calculation[k] for k in ("basis_usd", "net_ev_ratio"))):
                calculation = published
            updated["calculation"] = calculation
        output["liquidity_evidence"] = book
        output["preview_offer"] = dict(
            **{field: value["row"][field] for field in ("id", "market_id", "pull_id", "revision")},
            **{field: updated[field] for field in ("venue", "native_source", "posted", "display", "calculation", "times",
                                                 "reference_checked_at", "reference_as_of")},
            book_status="fresh",
            quote_authority=current["quote"].get("quote_authority"),
            eligible_until=valid_until,
            eligible_until_reason=limit_reason,
            reference=ref,
        )
        if book["venue"] in net_win.VENUES:
            # Keep preview economics in liquidity and always show the
            # committed comparison for this exact revision alongside them.
            output["preview_offer"] = dict(current["quote"], reference=ref)
        reference_status(output["preview_offer"], interrupted=_reference_interrupted(db, at),
                          checked=row["reference_checked_at"], invalid=invalid)
    else:
        preview = deepcopy(payload["row"]["liquidity"])
        preview.update(valid_until=book_until.isoformat(), book_valid_until=book_until.isoformat(),
                       reference_valid_until=kickoff.isoformat() if ref else None)
        if ref is None or payload.get("fee_mode") != mode:
            preview.update(
                **(dict(qualifies=False, modeled_expected_profit_usd=None) if preview.get("price_model") else {}),
                modeled_net_ev=None,
                eligible=False,
                supported_eligible=False,
                reason=reason or "fee_mode_changed",
            )
    return dict(output, liquidity=preview)


def _coverage_access(db, *, sport):
    # Read the bounded collector status already committed for Settings.
    row = db.execute("""SELECT status#>'{background_work,progress,dashboard_depth,access_gaps}' access,
        status#>'{background_work,progress,dashboard_depth,league_access_gaps}' leagues,
        status#>'{background_work,progress,dashboard_depth,feed_activity}' activity,
        (SELECT jsonb_object_agg(feed->>'provider', jsonb_build_object('state', feed->'state', 'reason', feed->'reason'))
         FROM jsonb_array_elements(status#>'{worker_health,feeds}') feed
         WHERE feed->>'owner'='dashboard_collector' AND feed->>'provider' IS NOT NULL) health,
        paused_sources,global_stopped FROM public.data_runtime WHERE singleton""").fetchone() or {}
    scoped = {
        venue: {league: reason for league, reason in leagues.items() if not sport or sport == league}
        for venue, leagues in (row.get("leagues") or {}).items()
    }
    activity = row.get("activity") or {}
    health = row.get("health") or {}
    return {
        venue: dict(
            reason=(row.get("access") or {}).get(venue),
            leagues=scoped.get(venue, {}),
            collection="collection_stopped" if row.get("global_stopped") else
            "source_paused" if venue in (row.get("paused_sources") or ()) else None,
            **({"activity": {**activity.get(venue, {}), **health.get(venue, {})}}
               if venue in activity or venue in health else {}),
        )
        for venue in VENUES
    }


_VENUE_BOOK_SCOPE = """o.starts_at>%(at)s AND o.starts_at<=%(until)s AND o.published_at<=%(at)s
          AND (%(sport)s::text IS NULL OR o.league=%(sport)s)
          AND (%(family)s::text IS NULL OR o.family=%(family)s)
          AND NOT COALESCE(""" + phase_closed("source_event") + """,false)
          AND COALESCE(source_event.scheduled_start::timestamptz,o.sgo_start,o.starts_at)>%(at)s"""


def _priced_level(level):
    try:
        return 0 < F(level['price']) < 1 and F(level['quantity']) > 0
    except (ArithmeticError, KeyError, TypeError, ValueError):
        return False


def _venue_book_facts(db, *, at, until, sport, family, include_known, observed=False):
    # The projection and offer are committed together. Source closure,
    # schedule and stream authority are evaluated at this read's timestamp.
    interrupted = _stream_interrupted("o.receipt_source", "o.venue", "o.received_at::timestamptz",
        subscription="""SELECT current_offer.book#>>'{receipts,0,subscription_id}'
            FROM public.native_trading_offer current_offer WHERE current_offer.id=o.offer_id""")
    qualified = (
        "o.active AND o.reason IS NULL AND COALESCE(o.lifecycle_until>%(at)s,true)"
        " AND (source_event.scheduled_start IS NULL"
        " OR source_event.scheduled_start::timestamptz=o.sgo_start)"
    )
    if not observed:
        qualified += f" AND NOT {interrupted}"
    qualified += f" AND NOT {_http_pause_gap('o.receipt_source', 'o.venue', 'o.received_at::timestamptz')}"
    qualified += f" AND NOT {_novig_interrupted('o.venue', 'o.received_at::timestamptz', 'novig.snapshot_id')}"
    priced = f"CASE WHEN {qualified} THEN o.priced ELSE false END" if include_known else "o.priced"
    membership = _VENUE_BOOK_SCOPE if include_known else (
        f"({qualified}) AND o.priced IS DISTINCT FROM false AND " + _VENUE_BOOK_SCOPE
    )
    saved = ",o.priced AS saved_priced,o.received_at" if include_known else ""
    rows = db.execute(
        f"""SELECT o.venue,o.native_event_id,o.native_market_id, {priced} AS priced,legacy.levels,
            LEAST(o.lifecycle_until,o.starts_at,
                CASE WHEN o.venue='novig' AND o.receipt_source='{NOVIG_PRODUCTION_SOURCE}'
                     THEN (novig.book->>'valid_until')::timestamptz END,
                COALESCE(source_event.scheduled_start::timestamptz,o.sgo_start)) AS expires_at
            {saved}
        FROM public.native_trading_book_summary o
        LEFT JOIN public.native_trading_offer novig ON o.venue='novig' AND novig.id=o.offer_id
        LEFT JOIN public.current_event source_event ON source_event.provider='sportsgameodds'
            AND source_event.native_event_id=o.sgo_event_id
        LEFT JOIN LATERAL (
            SELECT owner.book->'levels' AS levels FROM public.native_trading_offer owner
            WHERE owner.id=o.offer_id AND o.priced IS NULL AND {qualified}
            OFFSET 0
        ) legacy ON true
        WHERE {membership}""",
        dict(at=at, until=until, sport=sport, family=family),
    ).fetchall()
    known = {venue: set() for venue in VENUES}
    markets = {}
    last_priced_received = {}
    for row in rows:
        key = row['venue'], row['native_event_id'], row['native_market_id']
        if include_known:
            known[row['venue']].add(key[1:])
        priced = row['priced'] or (row['priced'] is None and any(_priced_level(level) for level in row['levels'] or ()))
        # These buckets count confirmed markets, separately from the
        # population of observed prices eligible for comparison.
        if priced and row['expires_at'] > at:
            markets[key] = max(markets.get(key, at), row['expires_at'])
        if (priced or row.get('saved_priced')) and (received_at := row.get('received_at')):
            try:
                received = stamp(received_at)
            except ValueError:
                continue
            venue = row['venue']
            last_priced_received[venue] = max(last_priced_received.get(venue, received), received)

    expiries = {venue: Counter() for venue in VENUES}
    for (venue, _, _), expires_at in markets.items():
        expiries[venue][expires_at] += 1
    return expiries, known, last_priced_received


def _venue_book_metadata(db, *, sport, expiries, known, last_priced_received):
    access = _coverage_access(db, sport=sport)
    return [dict(venue=venue, access=access[venue], known_markets=len(known[venue]),
                 last_priced_book_received_at=(last_priced_received[venue].isoformat()
                                               if venue in last_priced_received else None),
                 expiries=[dict(at=expiry.isoformat(), count=count)
                           for expiry, count in sorted(expiries[venue].items())]) for venue in VENUES]


def fresh_books(db, *, at, until, sport=None, family=None):
    """Report known markets and the last qualified priced side in the same scope."""
    scope = dict(at=at, until=min(until, at + HORIZON), sport=sport, family=family)
    expiries, known, last_priced_received = _venue_book_facts(db, **scope, include_known=True)
    return _venue_book_metadata(db, sport=sport, expiries=expiries, known=known,
                                last_priced_received=last_priced_received)


def dashboard_books(db, *, at, sport, family, focused, timings, horizon=HORIZON, worktable=False):
    """Attach current counts to the same transaction that read Dashboard offers."""
    if worktable:
        # DashboardSnapshot counts the rows that survive each request's scope
        # and current Novig interruption check. It only needs collector status
        # from this read.
        access = _coverage_access(db, sport=sport)
        return dict(venue_books=[dict(venue=venue, access=access[venue]) for venue in VENUES])
    scope = dict(at=at, until=at + horizon, sport=sport, family=family)
    start = monotonic()
    expiries, known, last_priced_received = _venue_book_facts(
        db, **scope, include_known=not focused, observed=True)
    result = {}
    if not focused:
        result['venue_books'] = _venue_book_metadata(db, sport=sport, expiries=expiries, known=known,
                                                    last_priced_received=last_priced_received)
        timings['venue_books'] = (monotonic() - start) * 1000
        start = monotonic()
    result['confirmed_venue_books'] = dict(
        scope=dict(sport=sport, family=family, horizon_seconds=int(horizon.total_seconds())),
        read_at=at.isoformat(),
        venues=[
            dict(venue=venue, confirmed_priced_markets=sum(buckets.values()),
                 next_expiry_at=min(buckets).isoformat() if buckets else None)
            for venue, buckets in expiries.items()
        ],
    )
    timings['confirmed_venue_books'] = (monotonic() - start) * 1000
    return result


def coverage(db, *, at, sport=None, family=None, venue=None):
    from app.comparison.fee_mode import read as read_fee_mode

    mode = read_fee_mode(db)
    health = _reference_health(db, at)
    schedule_changed = _schedule_changed("o.game_link")
    receipt_source = "book.receipts#>>'{0,source}'"
    execution = _execution_deadline_sql('o.book', receipt_source, valid_until='book.valid_until')
    stream_gap = _stream_interrupted(receipt_source, 'book.venue', 'book.received_at',
                                     subscription="book.receipts#>>'{0,subscription_id}'")
    http_gap = _http_pause_gap(receipt_source, 'book.venue', 'book.received_at')
    novig_gap = _novig_interrupted('book.venue', 'book.received_at', 'o.snapshot_id',
                                   confirmation="(snap.book_evidence->>'confirmed_at')::timestamptz")
    eligible = (f"o.active AND book.reason IS NULL AND NOT checks.interrupted"
                f" AND COALESCE(book.lifecycle_valid_until>%(at)s,true) AND NOT checks.schedule_changed"
                f" AND COALESCE(checks.execution_until>%(at)s,true)")
    # Coverage consumes four fields. Preserve malformed documents for
    # the same failure handling instead of treating them as empty quotes.
    rows = db.execute(
        f"""SELECT o.venue,o.league,o.family,o.line_role,o.native_event_id,o.native_market_id,
        o.starts_at,o.active,o.reference_valid_until, assessed.eligible book_eligible,
        o.game_link->>'sgo_event_id' AS source_event_id,
        {_reference_publication_reason()} reference_publication_reason,
        o.game_link->>'status' match_status,o.game_link->>'reason' match_reason,
        CASE WHEN checks.schedule_changed THEN 'native_schedule_changed'
             ELSE COALESCE(book.reason, CASE WHEN checks.interrupted THEN '{BOOK_GAP}' END,
                           CASE WHEN checks.execution_until<=%(at)s
                           THEN '{BOOK_CONFIRMATION_EXPIRED}' END) END book_reason,book.fee->>'reason' fee_reason,
        book.contract#>>'{{settlement,reason}}' settlement_reason,
        snap.reference_reason,(snap."row"->>'reference_checked_at')::timestamptz checked_at,
        CASE WHEN assessed.eligible IS NOT TRUE THEN '{{}}'::jsonb
             WHEN jsonb_typeof(snap."row"->'liquidity')='object' THEN jsonb_build_object(
                'size_status',snap."row"#>'{{liquidity,size_status}}',
                'reason',snap."row"#>'{{liquidity,reason}}',
                'eligible',snap."row"#>'{{liquidity,eligible}}',
                'modeled_net_ev',snap."row"#>'{{liquidity,modeled_net_ev}}')
             ELSE snap."row"->'liquidity' END liquidity,
        CASE WHEN assessed.eligible THEN snap.fee_mode END fee_mode,
        CASE WHEN o.reference_valid_until IS NOT NULL THEN
        """
        + _reference_current("o.game_link", "snap.reference")
        + """ ELSE true END reference_current,
        CASE WHEN o.reference_valid_until IS NOT NULL THEN """
        + _reference_changed("snap.reference")
        + """ ELSE false END reference_changed,
        """
        + _game_closed("o.game_link", "%(at)s")
        + """ game_closed
        FROM public.native_trading_offer o JOIN public.native_trading_snapshot s ON s.id=o.snapshot_id
        """
        + _source_event("o.game_link")
        + f""" LEFT JOIN LATERAL jsonb_to_record(s.payload)
            snap("row" jsonb,fee_mode jsonb,reference jsonb,reference_reason text,book_evidence jsonb) ON true
        LEFT JOIN LATERAL jsonb_to_record(o.book)
            book(reason text,fee jsonb,contract jsonb,venue text,
                 lifecycle_valid_until timestamptz,valid_until timestamptz,received_at timestamptz,receipts jsonb) ON true
        LEFT JOIN LATERAL (SELECT ({stream_gap} OR {http_gap} OR {novig_gap}) interrupted,
            {schedule_changed} schedule_changed,{execution} execution_until OFFSET 0) checks ON true
        LEFT JOIN LATERAL (SELECT {eligible} eligible OFFSET 0) assessed ON true
        WHERE o.starts_at>%(at)s AND o.starts_at<=%(until)s AND o.published_at<=%(at)s
        AND (%(sport)s::text IS NULL OR o.league=%(sport)s)
        AND (%(family)s::text IS NULL OR o.family=%(family)s)
        AND (%(venue)s::text IS NULL OR o.venue=%(venue)s)""",
        dict(at=at, until=at + HORIZON, sport=sport, family=family, venue=venue),
    ).fetchall()
    groups = defaultdict(lambda: (Counter(), Counter(), Counter(), Counter(), set(), set(), set()))
    for row in rows:
        key = row["venue"], row["league"], row["family"], row["line_role"]
        (
            group,
            priority_group,
            reasons,
            priority_reasons,
            books,
            fresh_books,
            priority_books,
        ) = groups[key]
        priority = row["starts_at"] <= at + PRIORITY_WINDOW
        book_key = row["native_event_id"], row["native_market_id"]
        books.add(book_key)
        fresh = row["book_eligible"] and not row["game_closed"]
        if fresh:
            fresh_books.add(book_key)
            if priority:
                priority_books.add(book_key)
        reference_gap = current_reference_reason(row)
        if rejected_reference(health, row['source_event_id'], row['checked_at']):
            reference_gap = reference_gap or 'reference_update_rejected'
        if row["venue"] in net_win.VENUES and row["reference_valid_until"]:
            if row["reference_valid_until"] <= at:
                reference_gap = reference_gap or "reference_stale"
            if health["interrupted"] or health["through"] and (
                    not row["checked_at"] or row["checked_at"] <= health["through"]):
                reference_gap = reference_gap or "reference_source_interrupted"
        usable = bool(
            not row["game_closed"]
            and row["reference_valid_until"]
            and not reference_gap
        )
        value = row["liquidity"]
        size = value.get("size_status")
        counts = dict(
            offers=1,
            exact_matches=int(row["match_status"] == "matched"),
            fresh_books=int(fresh),
            usable_references=int(usable),
            fresh_books_with_usable_reference=int(fresh and usable),
            assessable=int(fresh and size != "unknown"),
            full_size=int(fresh and size == "full_size"),
            ev_assessable=int(
                fresh
                and usable
                and row["fee_mode"] == mode
                and value.get("modeled_net_ev") is not None
            ),
            ev_eligible=int(fresh and usable and row["fee_mode"] == mode and bool(value.get("eligible"))),
        )
        group.update(counts)
        if priority:
            priority_group.update(counts)
        else:
            priority_group.update(dict.fromkeys(counts, 0))
        states = set()
        if row["match_status"] != "matched":
            states.add(row["match_reason"] or "unmatched")
        elif not row["game_closed"] and not usable:
            states.add(
                reference_gap or row["reference_reason"] or "reference_unavailable"
            )
        if row["game_closed"]:
            states.add("game_no_longer_pregame")
        elif not row["active"]:
            states.add(row["book_reason"] or "withdrawn")
        elif not fresh:
            states.add(row["book_reason"] or "book_unobserved")
        else:
            if size in ("confirmed_empty", "above_limit"):
                states.add(size)
            if row["fee_mode"] != mode:
                states.add("fee_mode_changed")
            states.update(reason for reason in (value.get("reason"), row["fee_reason"],
                                                  row["settlement_reason"]) if reason)
        reasons.update(states)
        if priority:
            priority_reasons.update(states)
    output = []
    for (venue, league, family, role), values in sorted(groups.items()):
        (
            group,
            priority,
            reasons,
            priority_reasons,
            books,
            fresh_books,
            priority_books,
        ) = values
        output.append(
            dict(
                venue=venue,
                league=league,
                family=family,
                line_role=role,
                main=role == "main",
                opportunities=group["offers"],
                unique_books=len(books),
                unique_fresh_books=len(fresh_books),
                priority_unique_fresh_books=len(priority_books),
                reasons=dict(reasons),
                priority_reasons=dict(priority_reasons),
                **{f"priority_{key}": number for key, number in priority.items()},
                **group,
            )
        )
    inventory = {row["venue"] for row in output}
    access = _coverage_access(db, sport=sport)
    for source in (venue,) if venue else VENUES:
        if source not in inventory:
            output.append(dict(venue=source, league=sport, family=family, line_role=None,
                opportunities=0, offers=0, exact_matches=0, fresh_books=0, usable_references=0,
                assessable=0, full_size=0, ev_assessable=0, ev_eligible=0, unique_books=0,
                fresh_books_with_usable_reference=0,
                unique_fresh_books=0, priority_unique_fresh_books=0,
                priority_offers=0, priority_exact_matches=0, priority_fresh_books=0,
                priority_usable_references=0, priority_fresh_books_with_usable_reference=0,
                priority_assessable=0, priority_full_size=0, priority_ev_assessable=0,
                priority_ev_eligible=0, reasons={}, priority_reasons={}))
    return dict(
        coverage=output,
        access={source: value for source, value in access.items() if not venue or source == venue},
        total=len(rows),
        provider_requests=0,
        scheduled_calculations=0,
        read_at=at.isoformat(),
        liquidity_basis={venue: (dict(target_profit_usd=wire(net_win.TARGET)) if venue in net_win.VENUES
                                 else dict(stake_usd="100")) for venue in VENUES},
        source_authority="official_venue_apis",
    )
