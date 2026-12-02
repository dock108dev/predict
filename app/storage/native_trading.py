"""Native Dashboard publication; SGO references and frozen experiments stay separate."""

from collections import Counter
from copy import deepcopy
from datetime import timedelta, timezone
from decimal import Decimal
from fractions import Fraction as F
from time import monotonic

from psycopg.types.json import Jsonb

from app.collection.native_trading_identity import link, expected
from app.comparison import current_pregame as math
from app.comparison.cashflows import exact_wire as wire
from app.comparison.experiment_depth_execution import evaluate_at_stake
from app.comparison.native_evidence import native_book, sportsbook_reference, sportsbook_side
from app.comparison.native_observation import IDENTITY, WITHDRAWALS, adopt, clock, material_revision, revision
from app.comparison.pregame_valuation import american, decimal_display
from app.comparison.sgo_native_binding import pregame_subject_roles
from app.comparison.snapshot_fee_outcome import VENUES
from app.comparison.source_clock import CURRENT_DESK_MAX_AGE_SECONDS, NATIVE_BOOK_MAX_AGE_SECONDS, eligibility_window
from . import sgo_native_catalog
from .current_pregame_depth import _present, unknown
from .current_rows import contract_id
from .pregame_known_withdrawals import phase_closed, reference_known_unavailable
from .sportsgameodds_reference import read_event
from .store import encoded, hashed, stamp

VERSION = "native-trading-offers-1"
PUBLICATION_LOCK = 901128
DASHBOARD_UPDATES_CHANNEL = "predict_native_dashboard"
HORIZON = timedelta(hours=24)
DASHBOARD_MIN_DEPTH_USD = "25"
DASHBOARD_ODDS_MIN = -300
DASHBOARD_ODDS_MAX = 300
# The focused packet is a complete set. Above its work or wire limits, the
# caller must reconcile with the full board instead of adopting a partial set.
DASHBOARD_LIVE_MAX_HEADS = 512
DASHBOARD_LIVE_MAX_BYTES = 512 * 1024
REFERENCE_AGE = timedelta(seconds=CURRENT_DESK_MAX_AGE_SECONDS)
MAX_SNAPSHOT_BYTES = 512 * 1024
SNAPSHOT_BUDGET = 384 * 1024 * 1024
DASHBOARD_LAST_SEEN = timedelta(minutes=5)
# Retain recent historical revisions separately from current offer heads.
DASHBOARD_EVIDENCE_AGE = DASHBOARD_LAST_SEEN + timedelta(seconds=NATIVE_BOOK_MAX_AGE_SECONDS)
SUPERSEDED_PRESSURE_AGE = timedelta(minutes=2)
PAST_OFFER_AGE = timedelta(hours=2)
PRIORITY_WINDOW = timedelta(hours=2)
BOOK_OBSERVED = """(o.book->'levels' NOT IN ('[]'::jsonb,'null'::jsonb)
    OR o.book->'complete'='true'::jsonb) IS TRUE"""
BOOK_GAP = "native_book_gap"


def _dashboard_book_eligible(book="o.book", at="%(at)s"):
    return (f"({book}->>'reason' IS NULL AND COALESCE("
            f"({book}->>'lifecycle_valid_until')::timestamptz>{at},true)"
            f" AND NOT {_dashboard_stream_interrupted(book)})")


def _dashboard_stream_interrupted(book="o.book"):
    return _stream_interrupted(f"{book}#>>'{{receipts,0,source}}'", f"{book}->>'venue'",
                               f"({book}->>'received_at')::timestamptz")


def _stream_interrupted(source, venue, received):
    return f"""(COALESCE(({source}) IN
      ('polymarket_us_market_stream','synchronized_native_book'),false) AND EXISTS (
        SELECT 1 FROM public.data_runtime runtime WHERE runtime.singleton AND (
          runtime.global_stopped OR runtime.paused_sources ? ({venue})
          OR runtime.state<>'running' OR runtime.started_at>({received})
          OR EXISTS (SELECT 1 FROM public.data_runtime_command command
            WHERE command.runtime_id=runtime.runtime_id AND command.state='acknowledged'
              AND command.created_at>=({received})
              AND (command.action='stop' OR (command.action='pause'
                AND command.body->>'source'=({venue}))))
        )
    ))"""


def _dashboard_book_reason(book="o.book"):
    return f"""COALESCE({book}->>'reason', CASE WHEN {_dashboard_stream_interrupted(book)}
        THEN '{BOOK_GAP}' END)"""


def _book_lifecycle_deadline(book, kickoff):
    explicit = book.get("lifecycle_valid_until")
    return min(kickoff, stamp(explicit)) if explicit else kickoff


# The same negative authority applies to the board, the detail/amount route,
# and the coverage report. The historical evidence stays replayable as saved.
def _reference_current(game_link, reference="(s.payload->'reference')"):
    return (
        "NOT COALESCE(" + phase_closed("source_event") + ",false)"
        " AND (source_event.scheduled_start IS NULL OR source_event.scheduled_start::timestamptz"
        f" = ({game_link}->>'sgo_start')::timestamptz)"
        " AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(COALESCE("
        f" {reference}->'required_input_prices',{reference}->'prices',"
        " '[]'::jsonb)) witness WHERE "
        + reference_known_unavailable("witness->>'input_id'", dashboard=True)
        + ")"
    )


def _reference_changed(reference):
    return f"""EXISTS (
        SELECT 1 FROM jsonb_array_elements(COALESCE(
          {reference}->'required_input_prices',{reference}->'prices','[]'::jsonb)) witness
        JOIN public.sgo_quote_revision current_input ON current_input.id=witness->>'input_id'
        WHERE current_input.is_current AND current_input.facts->>'price_american'
          IS DISTINCT FROM witness->>'price_american'
    )"""


def _source_event(game_link):
    return (
        " LEFT JOIN public.current_event source_event ON source_event.provider='sportsgameodds'"
        f" AND source_event.native_event_id={game_link}->>'sgo_event_id' "
    )


def _schedule_changed(game_link):
    return (
        "(source_event.scheduled_start IS NOT NULL AND source_event.scheduled_start::timestamptz"
        f" IS DISTINCT FROM ({game_link}->>'sgo_start')::timestamptz)"
    )


def _game_closed(game_link, clock_parameter="%s"):
    return (
        "COALESCE(" + phase_closed("source_event") + " OR "
        f"COALESCE(source_event.scheduled_start,{game_link}->>'sgo_start')::timestamptz"
        f"<={clock_parameter},false)"
    )


REFERENCE_CURRENT = _reference_current("(s.payload->'game_link')")
SOURCE_EVENT = _source_event("(s.payload->'game_link')")
GAME_CLOSED = _game_closed("(s.payload->'game_link')")


def _current_reference(row):
    if not row["reference_current"]:
        return "reference_withdrawn"
    if row["reference_changed"]:
        return "reference_revision_changed"
    return None


def anchors(db, at, *, novig_events=()):
    rows = db.execute(
        f"""WITH upcoming AS MATERIALIZED (
            SELECT e.native_event_id, e.facts, e.scheduled_start FROM public.current_event e
            WHERE e.provider='sportsgameodds'
            AND e.scheduled_start::timestamptz>%s AND e.scheduled_start::timestamptz<%s
            AND NOT COALESCE({phase_closed("e")},false)
            ORDER BY e.scheduled_start,e.native_event_id LIMIT 4096
        ), proposals AS (
            SELECT e.*, accepted.canonical_game_id accepted, legacy.canonical_game_id legacy
            FROM upcoming e
            LEFT JOIN public.native_trading_sgo_game accepted ON accepted.sgo_event_id=e.native_event_id
            LEFT JOIN LATERAL (
                SELECT s.snapshot->>'canonical_game_id' canonical_game_id
                FROM public.market_pull_scope s JOIN public.market_pull p USING(pull_id)
                WHERE s.event_id=e.native_event_id AND left(s.snapshot->>'canonical_game_id',10)='canonical:'
                AND s.state IN ('complete','partial') AND p.state IN ('complete','partial')
                ORDER BY p.started_order,s.family LIMIT 1
            ) legacy ON accepted.sgo_event_id IS NULL
        )
        SELECT candidate.facts event, COALESCE(candidate.accepted,
            CASE WHEN count(*) OVER(PARTITION BY candidate.legacy)=1 AND owner.sgo_event_id IS NULL
            THEN candidate.legacy END, 'source:sportsgameodds:'||candidate.native_event_id) canonical_game_id,
            candidate.accepted IS NOT NULL registered
        FROM proposals candidate LEFT JOIN public.native_trading_sgo_game owner
        ON owner.canonical_game_id=candidate.legacy
        ORDER BY candidate.scheduled_start,candidate.native_event_id""",
        (at, at + HORIZON),
    ).fetchall()
    # Apply only the existing authoritative, role-scoped schedule review.
    from .sgo_schedule_review import canonical_roles

    witnesses = sgo_native_catalog.read(
        db,
        [
            row["event"]["id"]
            for row in rows
            if (row["event"].get("shared_provider_ids") or {}).get("novig_event")
            in novig_events
        ],
        include_markets=False,
    )

    for row in rows:
        event = dict(row["event"])
        _, _, event["home"], event["away"] = canonical_roles(
            event["id"],
            (
                event["competition"],
                stamp(event["scheduled_start"]),
                event["home"],
                event["away"],
            ),
            at=at,
        )
        row["event"] = event
        proof = pregame_subject_roles(event, witnesses.get(event["id"]), at=at)
        if proof:
            row["novig_subject_roles"] = proof
    return rows


def reference_inputs(eid, observations, at, *, paper=False):
    def eligible(price):
        if paper:
            # Preserve the current paper policy and its archived witnesses.
            return price.get("source_at") and (
                at - REFERENCE_AGE <= stamp(price["source_at"]) <= stamp(price["received_at"]) <= at
            )
        window = sportsbook_side(price, at=at)
        return window is not None and window["known"] and not window["expired"]

    return math.ReferenceInputs(
        {
            eid: [
                entry
                for entry in observations
                if eligible(entry["facts"])
            ]
        }
    )


def reference(record, game_link, observations, *, at, paper=False):
    if game_link["status"] != "matched":
        return None, None, game_link["reason"]
    if not isinstance(observations, math.ReferenceInputs):
        observations = reference_inputs(game_link["sgo_event_id"], observations, at, paper=paper)
    try:
        result = math.reference(record, observations, at=at, include_required_prices=not paper)
    except ValueError as exc:
        return None, None, str(exc)
    prices = result.get("required_input_prices") or result["prices"]
    if paper:
        return result, min(stamp(row["source_at"]) + REFERENCE_AGE for row in prices), None
    decision = sportsbook_reference(
        prices, at=at, kickoff=min(
            stamp(record["event"]["scheduled_start"]),
            stamp(game_link.get("sgo_start") or record["event"]["scheduled_start"]),
        ),
    )
    if decision is None or decision["expired"]:
        return None, None, "reference_stale"
    return result, stamp(decision["current_until"]), None


def _reference_as_of(reference):
    if not reference:
        return None
    prices = reference.get("required_input_prices") or reference.get("prices") or ()
    if prices and all(price.get("source_at") for price in prices):
        return min(stamp(price["source_at"]) for price in prices).isoformat()
    return None


def _reference_checked_at(reference):
    prices = (reference or {}).get("required_input_prices") or (reference or {}).get("prices") or ()
    clocks = [price.get("checked_at") or price.get("received_at") for price in prices]
    return min(map(stamp, clocks)).isoformat() if clocks and all(clocks) else None


def _saved_dashboard_values(row, reference_as_of=None, *, book_reason=None):
    """Display values from one exact admitted image, never live authority."""
    if not row:
        return {}
    key = {field: row[field] for field in ("id", "market_id", "pull_id", "revision", "venue")}
    times, display = row["times"], row["display"]
    values = {}
    price_at = times.get("confirmed_at", times.get("source_at") or times.get("received_at"))
    known_at = times.get("admitted_at") or times.get("received_at")
    book_until = row.get("eligible_until")
    if (not book_reason and display.get("posted_odds") and price_at and known_at and book_until
            and stamp(price_at) <= stamp(known_at) < stamp(book_until)):
        values["saved_price"] = dict(key, posted=row["posted"], odds=display["posted_odds"], as_of=price_at)
    if display.get("fair_odds"):
        values["saved_reference"] = dict(key, odds=display["fair_odds"],
                                         as_of=row.get("reference_as_of") or reference_as_of)
    return values


_DASHBOARD_OCCURRENCE = ("canonical_game_id", "sgo_event_id", "native_start", "sgo_start", "roles")


def audit(record, book, observations):
    """Compare exact sides/lines while reporting observation skew separately."""
    from app.comparison.sgo_reference import american_probability
    from app.comparison.sgo_native_binding import outcome_link_id
    from app.collection.sgo_capabilities import DISPLAY_NAMES

    contract = expected(record)
    native_clock = clock(book)
    levels = book.get("levels") or []
    output = []
    for row in observations:
        q = row["facts"]
        line = q.get("line")
        venue = DISPLAY_NAMES.get(q.get("venue"), q.get("venue"))
        if venue != book["venue"]:
            continue
        counterpart = q.get("bookmaker_market_link")
        exact_outcome = outcome_link_id(counterpart) if venue == "novig" else None
        linked = exact_outcome is not None and exact_outcome == book.get("outcome_id")
        signature = (q.get("market") == contract["family"] and q.get("period") == "game"
            and q.get("side") == contract["selected_side"]
            and (None if line is None else F(line))
            == (None if contract["signed_line"] is None else F(contract["signed_line"])))
        if not signature and not linked:
            continue
        conflict = exact_outcome is not None and signature != linked
        source_at = q.get("source_at")
        from .store import exact_time

        skew = (
            None
            if not source_at or native_clock is None
            else native_clock - exact_time(source_at)
        )
        original = q.get("price_american")
        diff = (
            None
            if conflict or not levels or original is None
            else F(levels[0]["price"]) - F(american_probability(original))
        )
        output.append(
            dict(
                sgo_id=row["id"],
                sgo_revision=row["revision"],
                sgo_bookmaker=q.get("venue"),
                sgo_link=counterpart,
                instrument_match="identity_conflict" if conflict else "exact_outcome_link"
                if linked
                else "selection_signature",
                sgo_price_american=original,
                native_price=None if not levels else levels[0]["price"],
                native_source_at=book.get("source_at"),
                native_observation_clock=None
                if native_clock is None
                else str(native_clock),
                native_received_at=book.get("received_at"),
                sgo_source_at=source_at,
                sgo_received_at=q.get("received_at"),
                time_skew_seconds=None if skew is None else str(skew),
                price_difference=wire(diff) if diff is not None else None,
                comparison="identity_conflict" if conflict else "venue_equivalence_unverified"
                if q.get("venue") == "polymarket"
                else "clock_unavailable"
                if skew is None
                else "comparable_window"
                if abs(skew) <= 30
                else "time_skew",
            )
        )
    return output


def settlement_key(book):
    """Group only verified equivalent score and exceptional payoff rules."""
    contract = book["contract"]
    rules = contract["settlement"]
    if not rules.get("available"):
        return book["venue"], rules.get("rule_id") or book["market_id"]
    family = contract["family"]
    league = contract["league"]
    equality = rules.get("equality")
    if family != "moneyline" and F(contract["signed_line"]).denominator == 2:
        if equality in ("not_feasible", "not_possible", "predicate"):
            equality = "unreachable"
    elif (
        family == "moneyline"
        and league != "NFL"
        and equality
        in ("not_feasible", "not_possible", "half_face", "void_without_official_winner")
    ):
        equality = "unreachable"
    # Unreviewed exceptional terms retain venue ownership. Evidence URLs and
    # IDs can change without changing a fully qualified settlement.
    exceptions = tuple(
        rules.get(key) for key in ("shortened_game", "forfeit", "void", "void_payout")
    )
    if not all(exceptions[:3]):
        exceptions = (book["venue"], rules.get("rule_id"))
    return dict(
        equality=equality,
        equality_cashflow=None
        if equality == "unreachable"
        else rules.get("equality_cashflow"),
        overtime=rules.get("overtime"),
        extra_innings=rules.get("extra_innings") if league == "MLB" else None,
        shootout=rules.get("shootout") if league == "NHL" else None,
        shootout_count=rules.get("shootout_count")
        if league == "NHL" and family != "moneyline"
        else None,
        normal_win=wire(F(rules.get("normal_win", "1"))),
        normal_loss=wire(F(rules.get("normal_loss", "0"))),
        exceptions=exceptions,
    )


def projection(
    record,
    book,
    game_link,
    ref,
    reference_until,
    reference_reason,
    *,
    at,
    stake="100",
    fee_mode=None,
    at_posted_price=False,
    book_evidence=None,
):
    """Reuse the exact native sizing/fee model even without a fair reference."""
    levels = book.get("levels") or []
    price = F(levels[0]["price"]) if levels else None
    evidence = book_evidence or native_book(book, at=at, known_at=at)
    deadline = evidence["current_until"]
    valuation = eligibility_window(at, deadlines=(
        (evidence["limiting_dependency"], deadline), ("sportsbook_reference", reference_until),
    ))
    calculation_book = dict(book, valid_until=deadline, reason=evidence["reason"])
    result = evaluate_at_stake(
        calculation_book,
        at=at,
        stake=stake,
        probability=(ref or {}).get("probability"),
        minimum="0",
        price_limit=price if at_posted_price else None,
        expected=expected(record),
        fees_enabled=True if fee_mode is None else fee_mode["enabled"],
    )
    if fee_mode is not None:
        result["fee_mode"] = fee_mode
    result.update(
        _present(result),
        valid_until=deadline,
        published_at=at.isoformat(),
        reference_valid_until=None
        if reference_until is None
        else reference_until.isoformat(),
    )
    if ref is None:
        result["modeled_net_ev"] = None
        result["reference_reason"] = reference_reason
    ev = result.get("modeled_net_ev") if result.get("status") != "unknown" else None
    contract = expected(record)
    event = record["event"]
    native = record["quote"]["source"]
    identity = dict(
        game=game_link["canonical_game_id"],
        family=contract["family"],
        period=contract["period"],
        side=contract["selected_side"],
        line=contract["signed_line"],
        settlement=settlement_key(book),
    )
    # Venue-specific rule IDs remain separate until equivalent semantics are
    # established. Never merge two unknown settlements on labels alone.
    bet_id = hashed(identity)
    selection = record["selection"]
    label = next(
        (
            name
            for name, cid in event["participants"].items()
            if cid == selection.get("participant")
        ),
        contract["selected_side"].title(),
    )
    row = dict(
        id=contract_id(record),
        venue=book["venue"],
        game=event["title"],
        league=event["competition"],
        kickoff=event["scheduled_start"],
        family=contract["family"],
        period=contract["period"],
        bet_id=bet_id,
        selection_label=label,
        line=contract["signed_line"],
        side=contract["selected_side"],
        line_role="unknown"
        if record["comparison_source_metadata"].get("alternate") is None
        else "alternate"
        if record["comparison_source_metadata"]["alternate"]
        else "main",
        posted=dict(
            value=wire(price * F(book.get("payout_usd", "1")))
            if price is not None
            else None,
            units="usd_per_contract",
            payout_usd=book.get("payout_usd"),
            native_price_probability=None if price is None else wire(price),
        ),
        times=dict(
            source_at=book.get("source_at"),
            received_at=book.get("received_at"),
            confirmed_at=evidence["confirmed_at"],
            confirmation_basis=evidence["confirmation_basis"],
            admitted_at=evidence["admitted_at"],
            calculated_at=at.isoformat(),
        ),
        display=dict(
            posted_odds=None if price is None else american(1 / price),
            fair_odds=(ref or {}).get("fair_odds"),
            net_ev=None if ev is None else decimal_display(F(ev) * 100) + "%",
        ),
        calculation=dict(
            status="unavailable"
            if ev is None
            else "positive"
            if F(ev) > 0
            else "negative"
            if F(ev) < 0
            else "zero",
            net_ev_ratio=ev,
            net_ev_percent=None if ev is None else wire(F(ev) * 100),
        ),
        eligible_until=deadline,
        eligible_until_reason=evidence["limiting_dependency"],
        calculation_until=valuation["current_until"] if ev is not None else None,
        calculation_until_reason=valuation["limiting_dependency"] if ev is not None else None,
        reference_as_of=_reference_as_of(ref),
        reference_checked_at=_reference_checked_at(ref),
        liquidity=result,
        native_source=native,
        canonical_game_id=game_link["canonical_game_id"],
        other_quotes=[],
    )
    return dict(
        version=VERSION,
        row=row,
        record=record,
        book=book,
        reference=ref,
        reference_reason=reference_reason,
        game_link=game_link,
        calculated_at=at.isoformat(),
        fee_mode=fee_mode,
        book_evidence={key: value for key, value in evidence.items()
                       if key not in ("eligible", "known", "expired", "reason")},
    )


def publish(db, observations, *, at, prune=False, reference_only=False, timing=None):
    """One ordered current observation per exact native selection across restarts."""
    at = stamp(at)
    from app.collection.current_storage_policy import SQL_BYTE_CAP, sql_usage
    from app.collection.sgo_capabilities import CURRENT_BOOKS
    from app.research.experiment import next_late_storage_reservation, sql_runway_bytes
    from app.research.records import LOCK as STORAGE_ADMISSION_LOCK
    from .sportsgameodds_reference import HISTORY_RUNWAY

    setup_started = monotonic()
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(%s)", (PUBLICATION_LOCK,))
        if not db.execute(
            "SELECT pg_try_advisory_xact_lock(%s) acquired", (STORAGE_ADMISSION_LOCK,)
        ).fetchone()["acquired"]:
            return dict(
                state="deferred", reason="native_storage_admission_busy", published=0
            )
        if prune:
            db.execute(
                "DELETE FROM public.native_trading_offer WHERE starts_at<=%s",
                (at - PAST_OFFER_AGE,),
            )
            db.execute(
                """DELETE FROM public.native_trading_snapshot s
                WHERE created_at<=%s AND NOT EXISTS (SELECT 1 FROM public.native_trading_offer o
                    WHERE o.snapshot_id=s.id)""",
                (at - DASHBOARD_EVIDENCE_AGE,),
            )
            from .native_trading_sgo_work import prune as prune_sgo_work

            prune_sgo_work(db, at=at)
        if not observations:
            return dict(state="ready", published=0)
        # A checkpoint can enter its window after the collector's last
        # priority check. Leave room for its full reservation, including
        # any late-claim top-up, when optional native snapshots are admitted.
        protected = max(HISTORY_RUNWAY, sql_runway_bytes(next_late_storage_reservation(db, at=at)))
        runway = max(0, (SQL_BYTE_CAP - protected - sql_usage(db)) // 2)
        if runway < MAX_SNAPSHOT_BYTES:
            return dict(state="deferred", reason="native_storage_capacity", published=0)
        retained = db.execute(
            "SELECT COALESCE(sum(payload_bytes),0) n FROM public.native_trading_snapshot"
        ).fetchone()["n"]
        if SNAPSHOT_BUDGET - retained < len(observations) * MAX_SNAPSHOT_BYTES:
            # Preserve potential ranked rows and their successor clocks. A
            # placeholder without an earlier eligible image can rotate sooner.
            expired = db.execute(
                """WITH evict AS (
                SELECT s.id FROM public.native_trading_snapshot s WHERE s.created_at<=%s
                AND (s.created_at<=%s OR NOT EXISTS (
                    SELECT 1 FROM public.native_trading_snapshot prior
                    WHERE prior.offer_id=s.offer_id AND prior.created_at BETWEEN %s AND s.created_at
                      AND prior.payload->>'reference' IS NOT NULL
                      AND prior.payload#>'{book,levels,0}' IS NOT NULL
                      AND (prior.payload#>>'{book,valid_until}')::timestamptz>%s))
                AND NOT EXISTS (SELECT 1 FROM public.native_trading_offer o WHERE o.snapshot_id=s.id)
                ORDER BY s.created_at,s.id LIMIT 1024)
                DELETE FROM public.native_trading_snapshot s USING evict WHERE s.id=evict.id
                RETURNING s.payload_bytes""",
                (at - SUPERSEDED_PRESSURE_AGE, at - DASHBOARD_EVIDENCE_AGE,
                 at - DASHBOARD_EVIDENCE_AGE, at - DASHBOARD_LAST_SEEN),
            ).fetchall()
            retained -= sum(row["payload_bytes"] for row in expired)
        available = min(runway, SNAPSHOT_BUDGET - retained)
        if available <= 0:
            return dict(
                state="deferred", reason="native_snapshot_capacity", published=0
            )
        novig_events = {
            item["event_id"]
            for item in observations.values()
            if item.get("venue") == "novig" and item.get("event_id")
        }
        anchors_started = monotonic()
        games = anchors(db, at, novig_events=novig_events)
        if timing is not None:
            timing.update(
                valuation_setup_ms=round((anchors_started - setup_started) * 1000, 3),
                anchor_read_ms=round((monotonic() - anchors_started) * 1000, 3),
                anchors_read=len(games),
            )
        projection_started = monotonic()
        from app.comparison.fee_mode import read as read_fee_mode

        mode = read_fee_mode(db)
        cached = {}
        links = {}
        registered = {game["event"]["id"] for game in games if game["registered"]}
        count = 0
        refs, priced_expiries = {}, {}
        notices = {}
        deferred_reason = None

        def remember(cid, reference_until, book):
            refs[cid] = reference_until
            # This receipt clock is a collection-priority hint. The eligible
            # Dashboard book has an independent kickoff/lifecycle deadline.
            priced_expiries[cid] = (
                stamp(book["valid_until"]) if not book.get("reason") and book.get("levels") else None
            )

        for incoming in observations.values():
            record = incoming.get("_record")
            if not record or not incoming.get("contract"):
                continue
            cid = contract_id(record)
            prior = db.execute(
                """SELECT o.*, snap.book_evidence->>'admitted_at' evidence_admitted_at,
                          snap.dashboard_last_known, snap.fee_mode,
                          CASE WHEN saved.reference_as_of IS NULL THEN snap.reference
                               ELSE jsonb_build_object('probability',snap.reference->'probability') END reference,
                          jsonb_build_object('id',o.id,'market_id',saved.market_id,'pull_id',saved.pull_id,
                              'revision',o.snapshot_id,'venue',o.venue,'bet_id',saved.bet_id,'kickoff',saved.kickoff,
                              'times',saved.times,'display',saved.display,'posted',saved.posted,
                              'eligible_until',saved.eligible_until,'reference_as_of',saved.reference_as_of,
                              'liquidity',jsonb_build_object(
                                  'reference_valid_until',saved.liquidity->'reference_valid_until',
                                  'best_level_purchase_usd',saved.liquidity->'best_level_purchase_usd')) previous_row
                   FROM public.native_trading_offer o
                   JOIN public.native_trading_snapshot s ON s.id=o.snapshot_id
                   LEFT JOIN LATERAL jsonb_to_record(s.payload)
                      snap("row" jsonb, book_evidence jsonb, dashboard_last_known jsonb, fee_mode jsonb,
                           reference jsonb) ON true
                   LEFT JOIN LATERAL jsonb_to_record(snap."row")
                      saved(market_id text,pull_id text,bet_id text,kickoff text,times jsonb,display jsonb,
                            posted jsonb,eligible_until text,reference_as_of text,liquidity jsonb) ON true
                   WHERE o.id=%s FOR UPDATE OF o""",
                (cid,),
            ).fetchone()
            receipt = {
                key: value for key, value in incoming.items() if not key.startswith("_")
            }
            if (receipt.pop("retain_prior_fee", False) and prior
                    and all(receipt.get(key) == prior["book"].get(key) for key in IDENTITY)
                    and receipt.get("contract") == prior["book"].get("contract")):
                preceding = prior["book"]
                if preceding.get("fee") and not preceding["fee"].get("reason"):
                    receipt.update(fee=preceding["fee"], lifecycle_valid_until=preceding.get("lifecycle_valid_until"),
                                   fee_identity_receipts=preceding.get("fee_identity_receipts")
                                   or preceding.get("identity_receipts"))
            if not prior and receipt.get("reason") == "native_book_gap":
                continue
            if not receipt.get("received_at") or not receipt.get("valid_until"):
                proofs = [
                    proof.get("received_at") or proof.get("observed_at")
                    for proof in receipt.get("identity_receipts", ())
                ]
                clocks = [stamp(value) for value in proofs if value]
                receipt = dict(
                    receipt,
                    received_at=(max(clocks) if clocks else at).isoformat(),
                    valid_until=at.isoformat(),
                    reason=receipt.get("reason") or "book_unobserved",
                )
            elif not receipt.get("reason") and not receipt.get("levels") and not receipt.get("complete"):
                receipt = dict(receipt, reason="book_unobserved")
            admitted_at = at
            if prior and reference_only:
                # Reuse the existing native image and its original authority.
                # A sportsbook delivery does not readmit or refresh a book.
                receipt, record = prior["book"], prior["record"]
                admitted_at = prior["evidence_admitted_at"] or prior["published_at"]
            elif prior:
                reported = receipt
                try:
                    receipt = adopt(prior["book"], receipt, confirm_http=True,
                                    confirm_direct=True, dashboard=True)
                except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
                    receipt = prior["book"]
                if receipt is prior["book"]:
                    # Only the admitted receipt can be revalued against
                    # changed reference odds. A stale retry is read-only.
                    if revision(reported) != revision(receipt) or stamp(
                        reported["received_at"]
                    ) < stamp(receipt["received_at"]):
                        remember(cid, prior["reference_valid_until"], receipt)
                        continue
                    record = prior["record"]
                    admitted_at = prior["evidence_admitted_at"] or prior["published_at"]
            evidence = native_book(receipt, at=at, known_at=admitted_at)
            book_deadline = evidence["current_until"] or at.isoformat()
            if evidence["reason"] and not receipt.get("reason") and not reference_only:
                if prior:
                    remember(cid, prior["reference_valid_until"], prior["book"])
                    continue
                receipt = dict(receipt, reason=evidence["reason"], levels=[], complete=False)
            prior_link = prior["game_link"] if prior else None
            if reference_only:
                # Both inputs are identical for multiple offers on the same
                # native occurrence. Keep the full ambiguity check once.
                match_key = hashed([record["event"], prior_link])
                if match_key not in links:
                    links[match_key] = link(record["event"], games, prior=prior_link)
                game_link = links[match_key]
            else:
                game_link = link(record["event"], games, prior=prior_link)
            eid = game_link.get("sgo_event_id")
            if eid not in cached:
                rows = (
                    read_event(db, eid, bookmakers=CURRENT_BOOKS.union(math.BEST_BOOKS), dashboard=True)
                    if eid
                    else []
                )
                cached[eid] = reference_inputs(eid, rows, at), rows
            indexed, rows = cached[eid]
            ref, reference_until, reason = reference(record, game_link, indexed, at=at)
            payload = projection(
                record,
                receipt,
                game_link,
                ref,
                reference_until,
                reason,
                at=at,
                fee_mode=mode,
                book_evidence=evidence,
            )
            payload["sgo_comparison"] = audit(record, receipt, rows)
            snapshot_parts = [revision(receipt), receipt["received_at"], receipt["valid_until"],
                              record, game_link, ref, reason, payload["sgo_comparison"], mode,
                              payload["book_evidence"]]
            current_row = payload["row"]
            times = current_row["times"]
            state_changed_at = times.get("confirmed_at") or times.get("source_at") or times.get("received_at")
            if prior and (material_revision(prior["book"]) == evidence["state_revision"]
                          or receipt.get("reason") == "native_book_gap"):
                old_times = prior["previous_row"]["times"]
                state_changed_at = (old_times.get("state_changed_at") or old_times.get("confirmed_at")
                                    or old_times.get("source_at") or old_times.get("received_at"))
            times["state_changed_at"] = state_changed_at
            # Carry forward only missing display values. Three small witnesses
            # at most replace a missing value without extending snapshot TTL.
            current_calculation = _default_dashboard_inputs(current_row)
            missing_value = not evidence["eligible"] or not ref or not current_calculation
            same_occurrence = prior and all(prior["game_link"].get(key) == game_link.get(key)
                                           for key in _DASHBOARD_OCCURRENCE)
            if same_occurrence and missing_value:
                previous_row = prior["previous_row"]
                if previous_row["bet_id"] == current_row["bet_id"] and previous_row["kickoff"] == current_row["kickoff"]:
                    previous_values = {
                        **(prior["dashboard_last_known"] or {}),
                        **_saved_dashboard_values(previous_row, _reference_as_of(prior["reference"]),
                                                  book_reason=prior["book"].get("reason")),
                    }
                    if not current_calculation:
                        prior_calculation = _default_dashboard_calculation(previous_row, dict(
                            book=prior["book"], record=prior["record"], reference=prior["reference"],
                            fee_mode=prior["fee_mode"], book_valid_until=previous_row.get("eligible_until"),
                        ))
                        if prior_calculation:
                            previous_values["last_calculation"] = prior_calculation
                    else:
                        previous_values.pop("last_calculation", None)
                    for field in _saved_dashboard_values(dict(
                        current_row, market_id=None, pull_id=None, revision=None,
                    ), book_reason=receipt.get("reason")):
                        previous_values.pop(field, None)
                    if previous_values:
                        payload["dashboard_last_known"] = previous_values
                        snapshot_parts.append(previous_values)
            snapshot = hashed(snapshot_parts)
            if prior and prior["snapshot_id"] == snapshot:
                remember(cid, reference_until, receipt)
                continue
            payload["row"].update(
                revision=snapshot,
                pull_id="native:" + snapshot,
                market_id=game_link["canonical_game_id"]
                + "|"
                + receipt["contract"]["family"]
                + "|full_game",
            )
            size = len(encoded(payload))
            if size > MAX_SNAPSHOT_BYTES:
                if reference_only:
                    deferred_reason = "native_snapshot_capacity"
                continue
            if size > available:
                deferred_reason = "native_snapshot_capacity"
                break
            if game_link["status"] == "matched" and eid not in registered:
                db.execute(
                    """INSERT INTO public.native_trading_sgo_game(sgo_event_id,canonical_game_id)
                    VALUES (%s,%s) ON CONFLICT (sgo_event_id) DO NOTHING""",
                    (eid, game_link["canonical_game_id"]),
                )
                registered.add(eid)
            changed = db.execute(
                """INSERT INTO public.native_trading_snapshot(id,offer_id,created_at,payload_bytes,payload)
                VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (snapshot, cid, at, size, Jsonb(payload)),
            ).rowcount
            available -= size * changed
            source = record["quote"]["source"]
            value = payload["row"]
            ev = value["calculation"]["net_ev_ratio"]
            db.execute(
                """INSERT INTO public.native_trading_offer AS old
                (id,venue,native_event_id,native_market_id,native_outcome_id,canonical_game_id,league,family,line_role,
                 starts_at,discovered_at,published_at,snapshot_id,book,record,game_link,book_valid_until,
                 reference_valid_until,net_ev,active)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(id) DO UPDATE SET canonical_game_id=excluded.canonical_game_id,
                 starts_at=excluded.starts_at,published_at=excluded.published_at,snapshot_id=excluded.snapshot_id,
                 book=excluded.book,record=excluded.record,game_link=excluded.game_link,
                 book_valid_until=excluded.book_valid_until,reference_valid_until=excluded.reference_valid_until,
                 net_ev=excluded.net_ev,active=excluded.active,line_role=excluded.line_role""",
                (
                    cid,
                    receipt["venue"],
                    source["native_event_id"],
                    source["native_market_id"],
                    source["native_outcome_id"],
                    game_link["canonical_game_id"],
                    event_league(record),
                    value["family"],
                    value["line_role"],
                    value["kickoff"],
                    at,
                    at,
                    snapshot,
                    Jsonb(receipt),
                    Jsonb(record),
                    Jsonb(game_link),
                    stamp(book_deadline),
                    reference_until,
                    None
                    if ev is None
                    else Decimal(F(ev).numerator) / Decimal(F(ev).denominator),
                    receipt.get("reason") not in WITHDRAWALS,
                ),
            )
            count += 1
            remember(cid, reference_until, receipt)
            notices[receipt["venue"], event_league(record), value["family"]] = snapshot
        if notices:
            # One committed invalidation per filter scope is enough to re-read the board.
            payloads = [encoded(dict(venue=venue, sport=sport, family=family, revision=snapshot)).decode()
                        for (venue, sport, family), snapshot in notices.items()]
            db.execute(
                "SELECT pg_notify(%s, payload) FROM unnest(%s::text[]) payload",
                (DASHBOARD_UPDATES_CHANNEL, payloads),
            )
        if timing is not None:
            timing.update(offer_projection_ms=round((monotonic() - projection_started) * 1000, 3),
                          exact_matches_checked=len(links), reference_events_read=len(cached))
        if deferred_reason:
            return dict(state="deferred", reason=deferred_reason, published=count,
                        references=refs, priced_expiries=priced_expiries)
        return dict(state="ready", published=count, references=refs, priced_expiries=priced_expiries)


def event_league(record):
    return record["event"]["competition"]


def _dashboard_row(row, found):
    if found.get("show_upcoming") or found.get("show_witnesses"):
        values = {
            **(found["dashboard_last_known"] or {}),
            **_saved_dashboard_values(row, _reference_as_of(found["legacy_reference"]),
                                      book_reason=found["snapshot_book_reason"]),
        }
        for state in values.values():
            state["evidence_available"] = (state["revision"] == row["revision"]
                                           or state["revision"] in found["available_dashboard_witnesses"])
        if saved_reference := values.get("saved_reference"):
            saved_reference["valid_until"] = (
                found["ranked_until"].isoformat()
                if saved_reference["revision"] == row["revision"] and not _current_reference(found) else None
            )
        if found.get("dashboard_depth"):
            values.pop("last_calculation", None)
        row.update(values)
    if found.get("show_saved"):
        row["saved_quote"] = {
            key: deepcopy(row[key])
            for key in (
                "posted",
                "display",
                "calculation",
                "times",
                "eligible_until",
                "liquidity",
            )
        }
    if found.get("show_upcoming"):
        row["upcoming"] = True
        row["upcoming_unranked"] = found.get("upcoming_unranked", False)
    if depth := found.get("dashboard_depth"):
        ev = found["net_ev"]
        row["display"]["net_ev"] = decimal_display(ev * 100) + "%"
        row["calculation"].update(
            status="positive" if ev > 0 else "negative" if ev < 0 else "zero",
            net_ev_ratio=wire(ev),
            net_ev_percent=wire(ev * 100),
            basis_usd=depth["intended_stake_usd"],
            as_of=depth["as_of"],
        )
        row["dashboard_depth"] = depth
        row["liquidity"] = depth
    if last_seen := found.get("last_seen"):
        row.update(
            book_status="last_seen",
            last_seen=last_seen,
            ranked_until=last_seen["stopped_at"],
            liquidity=unknown("last_seen", stake=depth["intended_stake_usd"]),
        )
        row.pop("dashboard_depth")
        return row
    fresh = found["fresh"]
    gap = found["active"] and found["book_reason"] == BOOK_GAP
    lifecycle_until = found["ranked_until"].isoformat()
    row["eligible_until"] = lifecycle_until
    row["eligible_until_reason"] = (
        "market_lifecycle" if found["lifecycle_until"] == found["ranked_until"] else "kickoff"
    )
    if not found["active"]:
        row["book_status"] = "withdrawn"
    elif fresh:
        row["book_status"] = "fresh"
    elif gap:
        row["book_status"] = "needs_recheck"
    else:
        row["book_status"] = "unobserved"
    if not fresh and not gap:
        row["posted"].update(value=None, native_price_probability=None)
        row["display"]["posted_odds"] = None
    if not fresh:
        row["liquidity"] = unknown(found["book_reason"] or "book_unobserved")
    else:
        row["liquidity"].update(valid_until=lifecycle_until, book_valid_until=lifecycle_until,
                                reference_valid_until=lifecycle_until if not _current_reference(found) and
                                found["reference_valid_until"] else None)
    if not (fresh or gap) or found["valuation_gap"]:
        row["display"]["fair_odds"] = None
    if not fresh or found["valuation_gap"] or found.get("upcoming_unranked"):
        row["display"]["net_ev"] = None
        row["calculation"].update(
            status="unavailable", net_ev_ratio=None, net_ev_percent=None
        )
        row["liquidity"].update(
            modeled_net_ev=None,
            eligible=False,
            supported_eligible=False,
            reason=(found["valuation_gap"] if fresh else None) or row["liquidity"].get("reason"),
        )
    return row


def dashboard_price(odds):
    return F(100, odds + 100) if odds > 0 else F(-odds, 100 - odds)


def _dashboard_depth(row, evidence, *, at, stake, mode):
    book, record, ref = evidence["book"], evidence["record"], evidence["reference"]
    effective_until = row.get("ranked_until")
    if effective_until is None:
        effective_until = stamp(evidence["book_valid_until"] or book["valid_until"])
        if row.get("book_valid_until"):
            effective_until = min(effective_until, row["book_valid_until"])
    effective_until = effective_until.isoformat()
    result = evaluate_at_stake(
        dict(book, valid_until=effective_until),
        at=at,
        stake=stake,
        probability=(ref or {}).get("probability"),
        minimum="0",
        price_limit=row["posted_probability"],
        expected=expected(record),
        fees_enabled=mode["enabled"],
    )
    if (
        not result.get("full_size_supported")
        or result.get("status") == "unknown"
        or result.get("modeled_net_ev") is None
        or F(result.get("available_purchase_usd") or 0) < stake
    ):
        return None
    return dict(
        _present(result),
        full_size_supported=True,
        fee_mode=mode,
        valid_until=effective_until,
        reference_valid_until=(row.get("ranked_until") or row["reference_valid_until"]).isoformat(),
        best_level_purchase_usd=result["best_level_purchase_usd"],
        modeled_entry_fee_usd=result.get("modeled_entry_fee_usd"),
    )


def _default_dashboard_inputs(row):
    captured = row["times"].get("calculated_at")
    book_until, reference_until = row.get("eligible_until"), row["liquidity"].get("reference_valid_until")
    price = row["posted"].get("native_price_probability")
    size = row["liquidity"].get("best_level_purchase_usd")
    if not (captured and book_until and reference_until and price and size):
        return None
    at, book_until, reference_until = stamp(captured), stamp(book_until), stamp(reference_until)
    if (at >= min(book_until, reference_until) or F(size) < F(DASHBOARD_MIN_DEPTH_USD)
            or not dashboard_price(DASHBOARD_ODDS_MAX) <= F(price) <= dashboard_price(DASHBOARD_ODDS_MIN)):
        return None
    return dict(at=at, book_valid_until=book_until, reference_valid_until=reference_until, posted_probability=price)


def _default_dashboard_calculation(row, evidence):
    """Recover a dated calculation at the board's default posted-price stake."""
    inputs = _default_dashboard_inputs(row)
    if not inputs or not evidence["fee_mode"] or not evidence["reference"]:
        return None
    at = inputs.pop("at")
    stake = F(DASHBOARD_MIN_DEPTH_USD)
    depth = _dashboard_depth(inputs, evidence, at=at, stake=stake, mode=evidence["fee_mode"])
    if not depth:
        return None
    key = {field: row[field] for field in ("id", "market_id", "pull_id", "revision", "venue")}
    return dict(key, net_ev_percent=wire(F(depth["modeled_net_ev"]) * 100), calculated_at=at.isoformat(),
                basis_usd=wire(stake), posted_odds=row["display"]["posted_odds"])


def _dashboard_inputs(db, rows):
    if not rows:
        return {}
    inputs = db.execute(
        """SELECT snapshot.id, saved.book, saved.record, saved.reference, saved.fee_mode,
                 saved.book_evidence->>'current_until' book_valid_until
        FROM public.native_trading_snapshot snapshot
        CROSS JOIN LATERAL jsonb_to_record(snapshot.payload) saved(
            book jsonb, record jsonb, reference jsonb, fee_mode jsonb, book_evidence jsonb
        ) WHERE snapshot.id=ANY(%s)""",
        ([row["snapshot_id"] for row in rows],),
    ).fetchall()
    return {entry["id"]: entry for entry in inputs}


def _rank_dashboard_depth(db, rows, *, at, mode, stake, shortest, longest):
    candidates = []
    coverage = dict(
        priced=0, in_odds_range=0, at_price_minimum=0, current_reference=0, modeled=0
    )
    for row in rows:
        price = row["posted_probability"]
        capacity = row["best_level_purchase_usd"]
        if not row["fresh"] or not price:
            continue
        coverage["priced"] += 1
        if not longest <= F(price) <= shortest:
            continue
        coverage["in_odds_range"] += 1
        if not capacity or F(capacity) < stake:
            continue
        coverage["at_price_minimum"] += 1
        if not row["reference_valid_until"] or _current_reference(row):
            continue
        coverage["current_reference"] += 1
        if not row["valuation_gap"]:
            candidates.append(row)
    by_id = _dashboard_inputs(db, candidates)
    qualified = []
    for row in candidates:
        evidence = by_id[row["snapshot_id"]]
        if depth := _dashboard_depth(row, evidence, at=at, stake=stake, mode=mode):
            row["net_ev"] = F(depth["modeled_net_ev"])
            row["dashboard_depth"] = depth
            qualified.append(row)
    coverage["modeled"] = len(qualified)
    return qualified, coverage


def _dashboard_bet_key(row):
    return row["bet_id"], row["occurrence_start"].astimezone(timezone.utc).isoformat()


def _dashboard_exclusion(row, *, stake, shortest, longest):
    if row["game_closed"] or row["outside_window"]:
        return "native_game_started"
    if not row["active"]:
        return "native_market_withdrawn"
    if not row["fresh"]:
        return row["book_reason"] or "book_unobserved"
    if not row["posted_probability"]:
        return "confirmed_empty" if row["book_observed"] else "book_unobserved"
    if not longest <= F(row["posted_probability"]) <= shortest:
        return "odds_outside_range"
    if F(row["best_level_purchase_usd"] or 0) < stake:
        return "below_minimum_size"
    return row["valuation_gap"] or "valuation_unavailable"


def _retained_dashboard_depth(
    db, live, *, parameters, search_filter, stake, shortest, longest, offer_ids=None
):
    at = parameters["at"]
    floor = at - DASHBOARD_LAST_SEEN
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
            rank.display->>'posted_odds' posted_odds,
            rank.posted->>'native_price_probability' posted_probability,
            rank.liquidity->>'best_level_purchase_usd' best_level_purchase_usd,
            deadlines.reference_valid_until,deadlines.occurrence_start,
            EXTRACT(EPOCH FROM COALESCE(rank.times->>'confirmed_at',rank.times->>'source_at',rank.times->>'received_at')::timestamptz) quote_clock
        FROM recent o LEFT JOIN public.native_trading_snapshot successor ON successor.id=o.successor_id
        CROSS JOIN LATERAL jsonb_to_record(o.payload)
            snap("row" jsonb, game_link jsonb, fee_mode jsonb, reference jsonb, book_evidence jsonb, book jsonb)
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
            live_ids=[row["id"] for row in live],
            live_bets=[row["bet_id"] for row in live],
            live_starts=[row["occurrence_start"] for row in live],
        ),
    ).fetchall()

    # Most exact slots qualify on their newest priced image. Fetch full ladders
    # for earlier candidates only when precise stake/fee sizing rejects it.
    newest = {}
    older = []
    for row in rows:
        if (
            not longest <= F(row["posted_probability"]) <= shortest
            or F(row["best_level_purchase_usd"]) < stake
        ):
            continue
        key = row["id"], _dashboard_bet_key(row)
        if key in newest:
            older.append((key, row))
        else:
            newest[key] = row
    seen = set()
    retained = []
    for batch in (newest.items(), older):
        pending = [(key, row) for key, row in batch if key not in seen]
        by_id = _dashboard_inputs(db, [row for _, row in pending])
        for key, row in pending:
            if key in seen:
                continue
            depth = _dashboard_depth(
                row,
                by_id[row["snapshot_id"]],
                at=row["created_at"],
                stake=stake,
                mode=row["fee_mode"],
            )
            if depth is None:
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


def _scheduled_dashboard_games(db, *, at, until, sport, family, venue, search):
    from app.collection.current_policy import SPORTS
    from .research_catalog import game_search

    search_filter, terms = game_search(search, "event_id") if search else ("true", [])
    games = db.execute(
        """WITH schedule AS (
            SELECT e.native_event_id event_id, e.competition league,
                e.scheduled_start::timestamptz kickoff, e.facts->>'title' title
            FROM public.current_event e
            WHERE e.provider='sportsgameodds' AND NOT COALESCE("""
        + phase_closed("e")
        + """,false)
            UNION ALL
            SELECT f.event_id, f.facts#>>'{event_context,league}' league,
                (f.facts->>'starts_at')::timestamptz kickoff,
                concat(f.facts#>>'{event_context,teams,away,name}', ' at ',
                       f.facts#>>'{event_context,teams,home,name}') title
            FROM public.current_sgo_event_frame f
            CROSS JOIN LATERAL (SELECT f.facts->'event_context' AS facts) context
            WHERE f.facts#>>'{event_context,phase}'='pregame'
              AND NOT COALESCE("""
        + phase_closed("context")
        + """,false)
              AND NOT EXISTS (SELECT 1 FROM public.current_event e
                  WHERE e.provider='sportsgameodds' AND e.native_event_id=f.event_id)
        ), offered AS (
            SELECT DISTINCT ON (event_id)
                COALESCE(o.game_link->>'sgo_event_id',o.venue || ':' || o.native_event_id) event_id,
                o.league,o.starts_at kickoff,o.id offer_id
            FROM public.native_trading_offer o """
        + _source_event("o.game_link")
        + """ WHERE o.starts_at>%s AND o.starts_at<=%s
              AND o.published_at<=%s AND o.league=ANY(%s)
              AND (%s::text IS NULL OR o.family=%s)
              AND (%s::text IS NULL OR o.venue=%s)
              AND NOT """
        + _game_closed("o.game_link")
        + """ ORDER BY event_id,o.starts_at,o.id
        ), games AS (
            SELECT s.*,o.event_id IS NOT NULL has_offers FROM schedule s LEFT JOIN offered o USING(event_id)
            WHERE %s::boolean OR o.event_id IS NOT NULL
            UNION ALL
            SELECT o.event_id,o.league,o.kickoff,head.record#>>'{event,title}',true
            FROM offered o JOIN public.native_trading_offer head ON head.id=o.offer_id
            WHERE NOT EXISTS (SELECT 1 FROM schedule s WHERE s.event_id=o.event_id)
        )
        SELECT event_id,league,kickoff,title,has_offers FROM games
        WHERE kickoff>%s AND kickoff<=%s AND league=ANY(%s)
          AND """
        + search_filter
        + " ORDER BY kickoff,league,title,event_id",
        (at, until, at, [sport] if sport else list(SPORTS), family, family, venue, venue, at, not (venue or family),
         at, until, [sport] if sport else list(SPORTS), *terms),
    ).fetchall()
    return games



class DashboardLiveCapacity(ValueError):
    pass


def _wire_ratio_bound(field, op, name):
    # Stored exact numbers can be either decimals or fractions. Compare by
    # cross multiplication to preserve inclusive price and size boundaries.
    return (f"split_part({field}, '/', 1)::numeric * %({name}_denominator)s {op} "
            f"%({name}_numerator)s * COALESCE(NULLIF(split_part({field}, '/', 2), '')::numeric, 1)")


def _dashboard_displayed(db, ids, *, show_witnesses):
    if not ids:
        return {}
    witnesses = """ ,s.payload->'dashboard_last_known' dashboard_last_known,
            s.payload#>>'{book,reason}' snapshot_book_reason,
            CASE WHEN s.payload#>>'{row,reference_as_of}' IS NULL
                AND s.payload#>>'{row,display,fair_odds}' IS NOT NULL
                THEN s.payload->'reference' END legacy_reference,
            ARRAY(SELECT original.id FROM public.native_trading_snapshot original WHERE original.id IN (
                s.payload#>>'{dashboard_last_known,last_calculation,revision}',
                s.payload#>>'{dashboard_last_known,saved_price,revision}',
                s.payload#>>'{dashboard_last_known,saved_reference,revision}'
            )) available_dashboard_witnesses
            """ if show_witnesses else ""
    snapshots = db.execute(
        f"""SELECT s.id,s.payload->'row' view {witnesses}
            FROM public.native_trading_snapshot s
            WHERE s.id=ANY(%s)""",
        (list(ids),),
    ).fetchall()
    return {row["id"]: row for row in snapshots}


def _dashboard_live_packet(tracked, positive, displayed, last_calculations):
    exact = []
    for row in tracked.values():
        saved = displayed[row["snapshot_id"]]
        offer = _dashboard_row(
            deepcopy(saved["view"]),
            {**row, **saved, "upcoming_unranked": "eligibility_reason" in row, "show_witnesses": True},
        )
        bet_key = _dashboard_bet_key(row)
        offer["ranked_bet_id"] = hashed(bet_key)
        if row.get("dashboard_depth"):
            offer["ranked_until"] = row["ranked_until"].isoformat()
        else:
            offer["eligibility_reason"] = row["eligibility_reason"]
            if previous := last_calculations.get((row["id"], bet_key)):
                offer["last_calculation"] = previous
        exact.append(offer)
    keys = ("id", "market_id", "pull_id", "revision", "venue", "game", "league", "kickoff",
            "family", "selection_label", "line", "side", "native_source", "posted", "times")
    arrivals = []
    for row in positive:
        offer = displayed[row["snapshot_id"]]["view"]
        ev = row["net_ev"]
        arrivals.append(dict(
            {key: offer[key] for key in keys},
            ranked_bet_id=hashed(_dashboard_bet_key(row)),
            ranked_until=row["ranked_until"].isoformat(),
            eligible_until=row["ranked_until"].isoformat(),
            eligible_until_reason=("market_lifecycle" if row["lifecycle_until"]
                                   and row["ranked_until"] == row["lifecycle_until"] else "kickoff"),
            reference_as_of=offer.get("reference_as_of"),
            reference_checked_at=offer.get("reference_checked_at"),
            display=dict(offer["display"], net_ev=decimal_display(ev * 100) + "%"),
            calculation=dict(status="positive", net_ev_percent=wire(ev * 100)),
        ))
    return dict(tracked_offers=exact, positive_offers=arrivals)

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
    live_projection=False,
    pins=(),
    focused=False,
    timings=None,
    **_,
):
    """Passive reads over the same 24-hour native inventory; no provider I/O."""
    from app.comparison.fee_mode import read as read_fee_mode

    timings = {} if timings is None else timings
    upcoming = view == "upcoming"
    qualified = upcoming or view in (None, "", "ranked")
    if focused and not (live_projection and qualified):
        raise ValueError("Focused Dashboard requires a ranked projection.")
    if qualified:
        stake = F(min_depth_usd)
        shortest, longest = dashboard_price(odds_min), dashboard_price(odds_max)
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
    scope_filter = selected_venues + search_filter
    horizon_filter = "o.starts_at>%(at)s AND o.starts_at<=%(until)s"
    schedule_changed = _schedule_changed("o.game_link")
    book_eligible = f"(o.book_reason IS NULL AND COALESCE(o.lifecycle_until>%(at)s,true) AND NOT {schedule_changed})"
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
        qualifies = " AND ".join((
            _wire_ratio_bound("(rank.liquidity->>'best_level_purchase_usd')", ">=", "size"),
            _wire_ratio_bound(price, "<=", "shortest"),
            _wire_ratio_bound(price, ">=", "longest"),
        ))
        membership = (
            f"WHERE ((({horizon_filter}) AND o.active AND {book_eligible}"
            f" AND o.reference_valid_until IS NOT NULL AND ({scope_filter}) AND {qualifies})"
            " OR o.id=ANY(%(pins)s)) LIMIT %(read_limit)s"
        )
        candidate_heads = (f"(({horizon_filter}) AND o.active AND o.reference_valid_until IS NOT NULL"
                           f" AND ({selected_venues})) OR o.id=ANY(%(pins)s)")
        in_scope = f", ({scope_filter}) IS TRUE in_scope"
    else:
        membership = (
            f"WHERE (NOT %(fresh_only)s OR (o.active AND {book_eligible}))"
            f" AND ({scope_filter})"
        )
        candidate_heads = f"(({horizon_filter}) OR o.id=ANY(%(pins)s)) AND ({selected_venues})"
        in_scope = ""
    interrupted = _stream_interrupted("book.receipt_source", "o.venue", "book.received_at::timestamptz")
    # Fence the small focused head set before PostgreSQL joins snapshot JSON.
    # The full board can stream its broader in-scope heads through the joins.
    # Read committed book facts for both; load depth only to classify an unpriced current offer.
    head_strategy = "MATERIALIZED" if focused else "NOT MATERIALIZED"
    rows = db.execute(
        f"""WITH scoped_heads AS {head_strategy} (
          SELECT o.id,o.snapshot_id,o.reference_valid_until,o.active,o.starts_at,o.line_role,
                 o.game_link,o.native_event_id,o.league,o.family,o.venue,o.book
          FROM public.native_trading_offer o
          WHERE o.published_at<=%(at)s AND ({candidate_heads})
        ), book_heads AS (
          SELECT o.id,o.snapshot_id,o.reference_valid_until,o.active,o.starts_at,o.line_role,
                 o.game_link,o.native_event_id,o.league,o.family,o.venue,
                 o.book, book.lifecycle_until, book.priced,
                 COALESCE(book.reason, CASE WHEN {interrupted} THEN '{BOOK_GAP}' END) book_reason
          FROM scoped_heads o JOIN public.native_trading_book_summary book ON book.offer_id=o.id
        )
        SELECT o.id,o.snapshot_id,o.reference_valid_until,o.active,
        CASE WHEN {schedule_changed} THEN 'native_schedule_changed'
             ELSE o.book_reason END book_reason,
        CASE WHEN o.priced THEN true
             WHEN %(qualified)s AND o.active AND {book_eligible}
                  AND NULLIF(rank.posted->>'native_price_probability', '') IS NULL
             THEN (o.book->'levels' NOT IN ('[]'::jsonb,'null'::jsonb)
                   OR (o.book->>'complete')::boolean IS TRUE) IS TRUE
             ELSE false END book_observed,
        {book_eligible} book_eligible,
        o.lifecycle_until,
        o.line_role,rank.bet_id,rank.kickoff,rank.calculation->>'net_ev_ratio' net_ev_ratio,
        COALESCE((o.game_link->>'sgo_start')::timestamptz,o.starts_at) occurrence_start,
        LEAST(o.lifecycle_until,o.starts_at,
            (source_event.scheduled_start)::timestamptz) ranked_until,
        rank.display->>'posted_odds' posted_odds,snap.fee_mode,
        CASE WHEN %(qualified)s THEN rank.posted->>'native_price_probability' END posted_probability,
        CASE WHEN %(qualified)s THEN rank.liquidity->>'best_level_purchase_usd' END best_level_purchase_usd,
        CASE WHEN %(show_all)s THEN EXTRACT(EPOCH FROM
          (rank.times->>'received_at')::timestamptz) END saved_received_clock,
        CASE WHEN %(sort_age)s THEN EXTRACT(EPOCH FROM
          COALESCE(rank.times->>'state_changed_at',rank.times->>'confirmed_at',
            rank.times->>'source_at',rank.times->>'received_at')::timestamptz) END quote_clock,
        CASE WHEN o.reference_valid_until IS NOT NULL AND (
          o.active OR %(show_upcoming)s OR o.id=ANY(%(pins)s)) THEN
        """
        + _reference_current("o.game_link", "snap.reference")
        + """ ELSE true END reference_current,
        CASE WHEN o.reference_valid_until IS NOT NULL THEN """
        + _reference_changed("snap.reference")
        + """ ELSE false END reference_changed,
        """
        + _game_closed("o.game_link", "%(at)s")
        + """ game_closed,
        o.starts_at<=%(at)s OR o.starts_at>%(until)s outside_window
        """ + in_scope + """
        FROM book_heads o JOIN public.native_trading_snapshot s ON s.id=o.snapshot_id
        """
        + _source_event("o.game_link")
        + f""" LEFT JOIN LATERAL jsonb_to_record(
            CASE WHEN %(show_all)s OR %(show_upcoming)s OR o.id=ANY(%(pins)s)
                OR (o.active AND {book_eligible})
                THEN s.payload END
        ) snap("row" jsonb, fee_mode jsonb, reference jsonb) ON true
        LEFT JOIN LATERAL jsonb_to_record(snap."row")
            rank(bet_id text,kickoff text,calculation jsonb,display jsonb,game text,times jsonb,
                 posted jsonb,liquidity jsonb) ON true
        """
        + membership,
        parameters,
    ).fetchall()
    timings["eligibility"] = (monotonic() - start) * 1000
    if focused and len(rows) > read_limit:
        raise DashboardLiveCapacity
    start = monotonic()
    current = []
    tracked = {}
    pinned_ids = set(pins)
    for found in rows:
        if found["bet_id"] is None:
            continue
        fresh = bool(
            found["active"]
            and not found["game_closed"]
            and not found["outside_window"]
            and found["book_eligible"]
        )
        gap = _current_reference(found) or (
            "fee_mode_changed" if found["fee_mode"] != mode else None
        )
        net_ev = (
            F(found["net_ev_ratio"])
            if fresh and not gap and found["net_ev_ratio"] is not None
            else None
        )
        item = dict(found, fresh=fresh, valuation_gap=gap, net_ev=net_ev)
        if found["id"] in pinned_ids:
            tracked[found["id"]] = item
        if not (found["game_closed"] or found["outside_window"]):
            current.append(item)
    price_available = any(
        row["fresh"] and row["posted_odds"] is not None for row in current
    )
    inputs_unavailable = any(row["net_ev"] is None for row in current)
    valuation_coverage = None
    inventory = current if upcoming and not focused else []
    timings["classification"] = (monotonic() - start) * 1000
    start = monotonic()
    if qualified:
        current, valuation_coverage = _rank_dashboard_depth(
            db,
            current,
            at=at,
            mode=mode,
            stake=stake,
            shortest=shortest,
            longest=longest,
        )
        for item in tracked.values():
            if not item.get("dashboard_depth"):
                item["eligibility_reason"] = _dashboard_exclusion(
                    item, stake=stake, shortest=shortest, longest=longest,
                )
    elif view == "fresh":
        current = [
            row for row in current if row["fresh"] and row["posted_odds"] is not None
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
        # Only current positives can enter New +EV; pins may include
        # off-filter, negative or ineligible offers for in-place updates.
        positive = sorted(
            (row for row in current if row["in_scope"] and row["net_ev"] > 0),
            key=lambda row: (-row["net_ev"], row["kickoff"], row["id"]),
        )
        ids = {row["snapshot_id"] for row in (*tracked.values(), *positive)}
        displayed = _dashboard_displayed(db, ids, show_witnesses=True)
        packet = _dashboard_live_packet(tracked, positive, displayed, {})
        timings["presentation"] = (monotonic() - start) * 1000
        return dict(packet,
                    filters=dict(min_depth_usd=wire(stake), odds_min=odds_min, odds_max=odds_max),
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
        key = _dashboard_bet_key(row) if parameters["qualified"] else row["bet_id"]
        grouped.setdefault(key, []).append(row)
    live_total = len(grouped)
    timings["grouping"] = (monotonic() - start) * 1000
    start = monotonic()
    retained = []
    if parameters["qualified"] and not upcoming:
        retained = _retained_dashboard_depth(
            db,
            current,
            parameters=parameters,
            search_filter=search_filter,
            stake=stake,
            shortest=shortest,
            longest=longest,
        )
        retained.sort(key=lambda row: (-row["net_ev"], row["kickoff"], row["id"]))
        for row in retained:
            grouped.setdefault(_dashboard_bet_key(row), []).append(row)
    timings["retained_ranking"] = (monotonic() - start) * 1000
    start = monotonic()
    if upcoming:
        ranked_ids = {row["id"] for row in current}
        inventory.sort(key=lambda row: (
            row["kickoff"], row["line_role"] != "main",
            not row["fresh"], row["posted_odds"] is None, row["id"],
        ))
        for row in inventory:
            if row["id"] in ranked_ids:
                continue
            grouped.setdefault(_dashboard_bet_key(row), []).append(
                dict(row, upcoming_unranked=True, eligibility_reason=_dashboard_exclusion(
                    row, stake=stake, shortest=shortest, longest=longest,
                ))
            )
    groups = list(grouped.values())
    if parameters["show_all"]:
        for group in groups:
            group.sort(key=lambda row: (-(row["saved_received_clock"] or 0), row["id"]))
    if sort in ("newest", "oldest"):
        direction = -1 if sort == "newest" else 1
        groups.sort(
            key=lambda group: (
                bool(group[0].get("upcoming_unranked")),
                bool(group[0].get("last_seen")),
                group[0]["quote_clock"] is None,
                (group[0]["quote_clock"] or 0) * direction,
            )
        )
    page = groups[offset : offset + limit]
    timings["pagination"] = (monotonic() - start) * 1000
    start = monotonic()
    last_calculations = {}
    visible = [row for group in page for row in group]
    if live_projection and qualified:
        if upcoming:
            # Only look up estimates for displayed or pinned exact offers.
            # The existing snapshot retention and eligibility guards still apply.
            history_ids = sorted({row["id"] for row in (*visible, *tracked.values())
                                  if not row.get("dashboard_depth") and not row["game_closed"]
                                  and not row["outside_window"]})
            if history_ids:
                retained = _retained_dashboard_depth(
                    db, current, parameters=parameters, search_filter=search_filter,
                    stake=stake, shortest=shortest, longest=longest, offer_ids=history_ids,
                )
        for row in retained:
            last_calculations[row["id"], _dashboard_bet_key(row)] = dict(
                id=row["id"], market_id=row["market_id"], venue=row["venue"],
                pull_id="native:" + row["snapshot_id"], revision=row["snapshot_id"],
                net_ev_percent=wire(row["net_ev"] * 100), calculated_at=row["created_at"].isoformat(),
                basis_usd=wire(stake), fee_enabled=row["fee_mode"]["enabled"],
                posted_odds=row["posted_odds"],
            )
    timings["retained_visible"] = (monotonic() - start) * 1000
    start = monotonic()
    positive = [row for row in current if row["net_ev"] > 0] if live_projection and qualified else []
    ids = {row["snapshot_id"] for group in page for row in group}
    ids.update(row["snapshot_id"] for row in (*tracked.values(), *positive))
    displayed = _dashboard_displayed(db, ids, show_witnesses=upcoming or (live_projection and qualified))
    if upcoming:
        # A current head can outlive the recent-history window. Recover its
        # original admitted valuation at the default stake for visible rows
        # only, using the same frozen inputs and booking time as that image.
        missing = {row["snapshot_id"]: row for row in (*visible, *tracked.values())
                   if not row.get("dashboard_depth") and not row["fresh"]
                   and not row["game_closed"] and not row["outside_window"]
                   and (row["id"], _dashboard_bet_key(row)) not in last_calculations
                   and _default_dashboard_inputs(displayed[row["snapshot_id"]]["view"])}
        if missing:
            for revision, evidence in _dashboard_inputs(db, missing.values()).items():
                row = missing[revision]
                saved = _default_dashboard_calculation(displayed[revision]["view"], evidence)
                if saved:
                    last_calculations[row["id"], _dashboard_bet_key(row)] = saved
    values = []
    for group in page:
        quotes = []
        for row in group:
            saved = displayed[row["snapshot_id"]]
            quote = _dashboard_row(
                deepcopy(saved["view"]),
                {**row, **saved, "show_saved": parameters["show_all"], "show_upcoming": upcoming},
            )
            if parameters["qualified"]:
                quote["ranked_bet_id"] = hashed(_dashboard_bet_key(row))
                if reason := row.get("eligibility_reason"):
                    quote["eligibility_reason"] = reason
                if not row.get("last_seen") and not row.get("upcoming_unranked"):
                    quote["ranked_until"] = row["ranked_until"].isoformat()
                if previous := last_calculations.get((row["id"], _dashboard_bet_key(row))):
                    quote["last_calculation"] = previous
            quotes.append(quote)
        best, *others = quotes
        best["other_quotes"] = others
        values.append(best)
    packet = dict(
        rows=values,
        total=len(grouped),
        **({"live_total": live_total} if parameters["qualified"] else {}),
        offset=offset,
        stored_offers=len(rows),
        filters=dict(
            min_depth_usd=wire(F(min_depth_usd)), odds_min=odds_min, odds_max=odds_max
        )
        if parameters["qualified"]
        else None,
        valuation_coverage=valuation_coverage,
        source_authority="official_venue_apis",
        availability=dict(
            price_available=price_available,
            inputs_unavailable=inputs_unavailable,
            pull_incomplete=False,
        ),
    )
    if live_projection and qualified:
        packet.update(_dashboard_live_packet(tracked, positive, displayed, last_calculations))
        packet["fee_mode"] = mode
    timings["presentation"] = (monotonic() - start) * 1000
    if upcoming:
        start = monotonic()
        schedule = _scheduled_dashboard_games(
            db, at=at, until=parameters["until"], sport=sport, family=family, venue=venue, search=search,
        )
        packet["scheduled_games"] = [
            dict(event_id=game["event_id"], league=game["league"],
                 kickoff=game["kickoff"].isoformat(), title=game["title"])
            for game in schedule
        ]
        packet["schedule_only"] = [game for game, status in zip(packet["scheduled_games"], schedule)
                                   if not status["has_offers"]]
        timings["schedule_only"] = (monotonic() - start) * 1000
    return packet


def follow_instrument(value):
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


def detail(db, query, *, at, stake="100", frozen=False, follow_identity=None):
    from app.dashboard.local_security import PublicRequestError
    from app.comparison.fee_mode import read as read_fee_mode

    snapshot = query["pull_id"].removeprefix("native:")
    columns = (
        "SELECT s.payload, s.created_at published_at, "
        + REFERENCE_CURRENT
        + " reference_current, "
        + _reference_changed("(s.payload->'reference')")
        + " reference_changed, "
        + _dashboard_book_reason("(s.payload->'book')")
        + " book_reason, "
        + GAME_CLOSED
        + " game_closed, "
        + _schedule_changed("(s.payload->'game_link')")
        + " schedule_changed, "
        "s.payload#>>'{row,liquidity,reference_valid_until}' reference_valid_until, "
        "COALESCE(o.active AND o.book=s.payload->'book', false) book_current "
    )
    join = " FROM public.native_trading_snapshot s LEFT JOIN public.native_trading_offer o ON o.id=s.offer_id "
    lookup = " WHERE s.id=%s AND s.offer_id=%s"
    keys = snapshot, query.get("offer_id")
    preview_requested = "amount" in query
    output = {}
    if follow_identity is None:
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
        follow_identity = follow_instrument(payload)
    if preview_requested or query.get("liquidity") == "1":
        output["_follow_identity"] = follow_identity
    if preview_requested:
        output["liquidity_evidence"] = None
        row = db.execute(
            columns + join + SOURCE_EVENT + " WHERE o.snapshot_id=s.id AND o.id=%s",
            (at, query["offer_id"]),
        ).fetchone()
        if not row or follow_instrument(row["payload"]) != follow_identity:
            change = (
                "native_identity_changed" if row else "native_observation_superseded"
            )
            return dict(output, liquidity=unknown(change, stake=stake))
    value = row["payload"]
    book = value["book"]
    game_link = value["game_link"]
    kickoff = min(
        stamp(start)
        for start in (book["contract"]["starts_at"], game_link.get("native_start"), game_link.get("sgo_start"))
        if start
    )
    if row["game_closed"] or kickoff <= at:
        return dict(output, liquidity=unknown("native_game_started", stake=stake))
    if row["schedule_changed"]:
        return dict(output, liquidity=unknown("native_schedule_changed", stake=stake))
    invalid = _current_reference(row)
    ref = None if invalid else value["reference"]
    reason = invalid or value.get("reference_reason")
    book_until = _book_lifecycle_deadline(book, kickoff)
    if not row["book_current"] or book_until <= at or row["book_reason"]:
        book_reason = row["book_reason"] or ("native_observation_superseded"
                                            if not row["book_current"] else "native_market_halted")
        if preview_requested and row["book_current"] and book_reason == BOOK_GAP and row["published_at"] <= at:
            output["liquidity_evidence"] = book
            output["preview_offer"] = dict(
                {field: value["row"][field] for field in (
                    "id", "market_id", "pull_id", "revision", "venue", "native_source", "posted", "display",
                    "calculation", "times",
                )},
                book_status="needs_recheck",
                eligible_until=book_until.isoformat(), reference=ref,
                last_calculation=(value.get("dashboard_last_known") or {}).get("last_calculation"),
            )
        return dict(output, liquidity=unknown(book_reason, stake=stake))

    mode = read_fee_mode(db)
    if preview_requested:
        if row["published_at"] > at or not (book.get("levels") or book.get("complete")):
            return dict(output, liquidity=unknown("book_unobserved", stake=stake))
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
            fee_mode=mode,
            at_posted_price=query.get('price_scope') != 'displayed_depth',
            book_evidence=projected,
        )["row"]
        preview = updated["liquidity"]
        # A valid price grid is independent of an available reference or fee model.
        if preview.get("limit_price") is None:
            return dict(output, liquidity=unknown(preview.get("reason") or "book_unobserved", stake=stake))
        valid_until = book_until.isoformat()
        limit_reason = "kickoff" if book_until == kickoff else "market_lifecycle"
        preview.update(published_at=row["published_at"].isoformat(),
                       valid_until=valid_until, book_valid_until=valid_until)
        if preview.get("reason") == "fee_rounding_ambiguous":
            preview = {key: value for key, value in preview.items() if not key.startswith("modeled_")}
            preview.update(size_status="unknown", full_size_supported=False, supported_eligible=False)
        if preview.get("modeled_stake_usd") is not None:
            commitment = F(preview["modeled_stake_usd"])
            preview["unfilled_stake_usd"] = wire(F(stake) - commitment)
            preview["modeled_win_receipt_usd"] = wire(commitment + F(preview["modeled_win_profit_usd"]))
        output["liquidity_evidence"] = book
        output["preview_offer"] = dict(
            **{field: value["row"][field] for field in ("id", "market_id", "pull_id", "revision")},
            **{field: updated[field] for field in ("venue", "native_source", "posted", "display", "calculation", "times",
                                                 "reference_checked_at", "reference_as_of")},
            book_status="fresh",
            eligible_until=valid_until,
            eligible_until_reason=limit_reason,
            reference=ref,
        )
    else:
        preview = deepcopy(payload["row"]["liquidity"])
        preview.update(valid_until=book_until.isoformat(), book_valid_until=book_until.isoformat(),
                       reference_valid_until=kickoff.isoformat() if ref else None)
        if ref is None or payload.get("fee_mode") != mode:
            preview.update(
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
        paused_sources,global_stopped FROM public.data_runtime WHERE singleton""").fetchone() or {}
    scoped = {
        venue: {league: reason for league, reason in leagues.items() if not sport or sport == league}
        for venue, leagues in (row.get("leagues") or {}).items()
    }
    activity = row.get("activity") or {}
    return {
        venue: dict(
            reason=(row.get("access") or {}).get(venue),
            leagues=scoped.get(venue, {}),
            collection="collection_stopped" if row.get("global_stopped") else
            "source_paused" if venue in (row.get("paused_sources") or ()) else None,
            **({"activity": activity[venue]} if venue in activity else {}),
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


def _venue_book_facts(db, *, at, until, sport, family, include_known):
    # The projection and offer are committed together. Source closure,
    # schedule and stream authority are evaluated at this read's timestamp.
    interrupted = _stream_interrupted("o.receipt_source", "o.venue", "o.received_at::timestamptz")
    qualified = (
        "o.active AND o.reason IS NULL AND COALESCE(o.lifecycle_until>%(at)s,true)"
        " AND (source_event.scheduled_start IS NULL"
        " OR source_event.scheduled_start::timestamptz=o.sgo_start)"
        f" AND NOT {interrupted}"
    )
    priced = f"CASE WHEN {qualified} THEN o.priced ELSE false END" if include_known else "o.priced"
    membership = _VENUE_BOOK_SCOPE if include_known else (
        f"({qualified}) AND o.priced IS DISTINCT FROM false AND " + _VENUE_BOOK_SCOPE
    )
    rows = db.execute(
        f"""SELECT o.venue,o.native_event_id,o.native_market_id, {priced} AS priced,legacy.levels,
            LEAST(o.lifecycle_until,o.starts_at,
                COALESCE(source_event.scheduled_start::timestamptz,o.sgo_start)) AS expires_at
        FROM public.native_trading_book_summary o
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
    for row in rows:
        key = row['venue'], row['native_event_id'], row['native_market_id']
        if include_known:
            known[row['venue']].add(key[1:])
        if row['priced'] or (row['priced'] is None and any(_priced_level(level) for level in row['levels'] or ())):
            markets[key] = max(markets.get(key, at), row['expires_at'])

    expiries = {venue: Counter() for venue in VENUES}
    for (venue, _, _), expires_at in markets.items():
        expiries[venue][expires_at] += 1
    return expiries, known


def _venue_book_metadata(db, *, sport, expiries, known):
    access = _coverage_access(db, sport=sport)
    return [dict(venue=venue, access=access[venue], known_markets=len(known[venue]),
                 expiries=[dict(at=expiry.isoformat(), count=count)
                           for expiry, count in sorted(expiries[venue].items())]) for venue in VENUES]


def fresh_books(db, *, at, until, sport=None, family=None):
    """Report known markets and the last qualified priced side in the same scope."""
    scope = dict(at=at, until=min(until, at + HORIZON), sport=sport, family=family)
    expiries, known = _venue_book_facts(db, **scope, include_known=True)
    return _venue_book_metadata(db, sport=sport, expiries=expiries, known=known)


def dashboard_books(db, *, at, sport, family, focused, timings):
    """Attach current counts to the same transaction that read Dashboard offers."""
    scope = dict(at=at, until=at + HORIZON, sport=sport, family=family)
    start = monotonic()
    expiries, known = _venue_book_facts(db, **scope, include_known=not focused)
    result = {}
    if not focused:
        result['venue_books'] = _venue_book_metadata(db, sport=sport, expiries=expiries, known=known)
        timings['venue_books'] = (monotonic() - start) * 1000
        start = monotonic()
    result['confirmed_venue_books'] = dict(
        scope=dict(sport=sport, family=family, horizon_seconds=int(HORIZON.total_seconds())),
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
    schedule_changed = _schedule_changed("o.game_link")
    eligible = "o.active AND " + _dashboard_book_eligible() + " AND NOT " + schedule_changed
    rows = db.execute(
        f"""SELECT o.venue,o.league,o.family,o.line_role,o.native_event_id,o.native_market_id,
        o.starts_at,o.active,o.reference_valid_until, {eligible} book_eligible,
        o.game_link->>'status' match_status,o.game_link->>'reason' match_reason,
        CASE WHEN {schedule_changed} THEN 'native_schedule_changed'
             ELSE {_dashboard_book_reason()} END book_reason,book.fee->>'reason' fee_reason,
        book.contract#>>'{{settlement,reason}}' settlement_reason,
        (book.levels NOT IN ('[]'::jsonb,'null'::jsonb) OR book.complete='true'::jsonb) IS TRUE book_observed,
        snap.reference_reason,
        CASE WHEN {eligible}
             THEN snap."row"->'liquidity' ELSE '{{}}'::jsonb END liquidity,
        CASE WHEN {eligible} THEN snap.fee_mode END fee_mode,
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
        + """ LEFT JOIN LATERAL jsonb_to_record(s.payload)
            snap("row" jsonb,fee_mode jsonb,reference jsonb,reference_reason text) ON true
        LEFT JOIN LATERAL jsonb_to_record(o.book)
            book(reason text,fee jsonb,contract jsonb,levels jsonb,complete jsonb) ON true
        WHERE o.starts_at>%(at)s AND o.starts_at<=%(until)s AND o.published_at<=%(at)s
        AND (%(sport)s::text IS NULL OR o.league=%(sport)s)
        AND (%(family)s::text IS NULL OR o.family=%(family)s)
        AND (%(venue)s::text IS NULL OR o.venue=%(venue)s)""",
        dict(at=at, until=at + HORIZON, sport=sport, family=family, venue=venue),
    ).fetchall()
    groups = {}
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
        ) = groups.setdefault(
            key, (Counter(), Counter(), Counter(), Counter(), set(), set(), set())
        )
        priority = row["starts_at"] <= at + PRIORITY_WINDOW
        book_key = row["native_event_id"], row["native_market_id"]
        books.add(book_key)
        value = row["liquidity"]
        fresh = row["book_eligible"] and not row["game_closed"]
        if fresh:
            fresh_books.add(book_key)
            if priority:
                priority_books.add(book_key)
        reference_gap = _current_reference(row)
        usable = bool(
            not row["game_closed"]
            and row["reference_valid_until"]
            and not reference_gap
        )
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
        liquidity_stake_usd="100",
        source_authority="official_venue_apis",
    )
