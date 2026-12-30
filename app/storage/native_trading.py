"""Publish native Dashboard observations atomically and expose committed readers."""

from datetime import timedelta
from decimal import Decimal
from fractions import Fraction as F
from functools import lru_cache
from time import monotonic

from psycopg import sql
from psycopg.types.json import Jsonb

from app.collection.current_storage_policy import BOARD_SNAPSHOT_BYTE_CAP
from app.collection.native_trading_identity import link, expected
from app.comparison import current_pregame as math
from app.comparison.cashflows import exact_wire as wire
from app.comparison.native_evidence import native_book, sportsbook_reference, sportsbook_side
from app.comparison.native_observation import (
    IDENTITY, PMUS_STREAM_LANE, WITHDRAWALS, adopt, clock, direct_confirmation,
    material_revision, quote_lane, revision,
)
from app.comparison.sgo_native_binding import pregame_subject_roles
from app.comparison.source_clock import CURRENT_DESK_MAX_AGE_SECONDS
from . import sgo_native_catalog
from . import native_trading_quote
from .current_rows import contract_id
from .pregame_known_withdrawals import phase_closed
from .sportsgameodds_reference import read_event
from .store import encoded, exact_time, hashed, stamp
from .native_trading_dashboard import (
    DASHBOARD_LIVE_MAX_BYTES as DASHBOARD_LIVE_MAX_BYTES,
    GAME_CLOSED as GAME_CLOSED,
    SOURCE_EVENT as SOURCE_EVENT,
    DashboardLiveCapacity as DashboardLiveCapacity,
    _coverage_access as _coverage_access,
    coverage as coverage,
    dashboard as dashboard,
    dashboard_books as dashboard_books,
    detail as detail,
    quote_instrument as quote_instrument,
    fresh_books as fresh_books,
)
from .native_trading_values import (
    DASHBOARD_EVIDENCE_AGE,
    DASHBOARD_STAKE_USD,
    DASHBOARD_LAST_SEEN as DASHBOARD_LAST_SEEN,
    DASHBOARD_MIN_DEPTH_USD as DASHBOARD_MIN_DEPTH_USD,
    DASHBOARD_ODDS_MAX as DASHBOARD_ODDS_MAX,
    DASHBOARD_ODDS_MIN as DASHBOARD_ODDS_MIN,
    HORIZON as HORIZON,
    PRIORITY_WINDOW as PRIORITY_WINDOW,
    _dashboard_depth, _default_dashboard_calculation, _default_dashboard_inputs, _reference_as_of,
    _saved_dashboard_values,
    comparison_depth, dashboard_calculation, dashboard_price as dashboard_price,
    projection as projection,
)


PUBLICATION_LOCK = 901128
EXACT_MARKET_LOCK = 901129
EXACT_QUOTE_LOCK = 901130
EXCHANGE_LOCKS = {"kalshi": 901133, "polymarket_us": 901134}
SERIAL_REQUIRED = "native_exclusive_publication_required"
# Ordinary native publication is limited to this many selections per turn.
PUBLICATION_BATCH = 24
DASHBOARD_UPDATES_CHANNEL = "predict_native_dashboard"
REFERENCE_AGE = timedelta(seconds=CURRENT_DESK_MAX_AGE_SECONDS)
MAX_SNAPSHOT_BYTES = 512 * 1024
SNAPSHOT_BUDGET = BOARD_SNAPSHOT_BYTE_CAP
SUPERSEDED_PRESSURE_AGE = timedelta(minutes=2)
PAST_OFFER_AGE = timedelta(hours=2)


class ExclusivePublicationRequired(Exception):
    """Roll back the venue lane before attempting a shared or dependent write."""


def anchors(db, at, *, novig_events=(), novig_starts=()):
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
                WHERE accepted.sgo_event_id IS NULL AND s.event_id=e.native_event_id
                  AND left(s.snapshot->>'canonical_game_id',10)='canonical:'
                AND s.state IN ('complete','partial') AND p.state IN ('complete','partial')
                ORDER BY p.started_order,s.family LIMIT 1
            ) legacy ON true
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
    from app.collection.sportsgameodds_current_rows import linked_event_ids
    from .sgo_schedule_review import canonical_roles

    # A schedule-only row can predate a frame that carries the typed venue
    # link. Read that frame only for the exact kickoffs in this native turn.
    missing = {}
    if novig_events and novig_starts:
        starts = {stamp(start) for start in novig_starts}
        missing = {
            row["event"]["id"]: row["event"]
            for row in rows
            if not (row["event"].get("shared_provider_ids") or {}).get("novig_event")
            and stamp(row["event"]["scheduled_start"]) in starts
        }
    if missing:
        frames = db.execute(
            """SELECT event_id,facts->>'starts_at' starts_at,
                      facts#>>'{event_context,league}' league,
                      facts#>>'{event_context,teams,home,name}' home,
                      facts#>>'{event_context,teams,away,name}' away,
                      facts#>'{event_context,bookmaker_event_links}' links
               FROM current_sgo_event_frame
               WHERE event_id=ANY(%s) AND received_order<=%s
                 AND facts#>>'{event_context,phase}'='pregame'""",
            (list(missing), exact_time(at.isoformat())),
        )
        for frame in frames:
            event = missing[frame["event_id"]]
            if (not frame["starts_at"] or stamp(frame["starts_at"]) != stamp(event["scheduled_start"])
                    or frame["league"] != event["competition"]
                    or any(event.get("participants", {}).get(frame[role]) != event[role]
                           for role in ("home", "away"))):
                continue
            novig_id = linked_event_ids(frame["links"] or {}).get("novig_event")
            if novig_id in novig_events:
                event["shared_provider_ids"] = dict(event.get("shared_provider_ids") or {}, novig_event=novig_id)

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


def reference_inputs(eid, observations, at, *, paper=False, kickoff=None):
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
                if (kickoff is None or entry["facts"].get("starts_at") and stamp(entry["facts"]["starts_at"]) == kickoff)
                and eligible(entry["facts"])
            ]
        }
    )


def reference(record, game_link, observations, *, at, paper=False):
    if game_link["status"] != "matched":
        return None, None, game_link["reason"]
    if not isinstance(observations, math.ReferenceInputs):
        observations = reference_inputs(game_link["sgo_event_id"], observations, at, paper=paper,
                                        kickoff=stamp(game_link["sgo_start"]) if game_link.get("sgo_start") else None)
    if record["market_identity"].get("period", "full_game") != "full_game":
        return None, None, "reference_period_unverified"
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


def event_league(record):
    return record["event"]["competition"]


def delivery_inputs(record, observations, *, receipt_sha256=None, received_at=None):
    """Retain exact paired input revisions attributable to the triggering receipt."""
    from app.comparison.pregame_reference import target

    contract = expected(record)
    wanted = target(contract['family'], contract['selected_side'], contract['signed_line'])
    received_at = stamp(received_at) if received_at is not None else None
    inputs = {}
    for row in observations:
        facts = row['facts']
        if facts.get('market') != contract['family'] or facts.get('period') != 'game':
            continue
        checked_receipt = facts.get('checked_receipt_sha256') or facts.get('receipt_sha256')
        checked_at = facts.get('checked_at') or facts.get('received_at')
        if receipt_sha256 is not None and checked_receipt != receipt_sha256:
            continue
        if received_at is not None and (not checked_at or stamp(checked_at) != received_at):
            continue
        try:
            line = target(facts['market'], facts.get('canonical_side', facts['side']), facts.get('line'))
        except (ArithmeticError, KeyError, TypeError, ValueError):
            continue
        if line == wanted:
            inputs[row['id']] = dict(revision=row['revision'], kind='committed_reference',
                available=facts.get('available'), received_at=facts.get('received_at'),
                checked_at=facts.get('checked_at'), receipt_sha256=checked_receipt)
    return inputs


def _publication_strikes(batch, priors):
    """Include both possible adopted records before sharing a read across the batch."""
    strikes = {}
    for cid, book in batch:
        for record in (book["_record"], priors.get(cid, {}).get("record")):
            if not record:
                continue
            try:
                family, _, line = math.reference_key(record)
            except (ArithmeticError, KeyError, TypeError, ValueError):
                return None
            lines = strikes.setdefault(family, set())
            if line is not None:
                if line.denominator not in (1, 2):
                    return None
                lines.add(Decimal(abs(line.numerator)) / line.denominator)
    return strikes


@lru_cache(maxsize=PUBLICATION_BATCH)
def _head_statement(count):
    """Only the placeholder count varies. All fields remain bound parameters."""
    if not 1 <= count <= PUBLICATION_BATCH:
        raise ValueError("native_publication_batch_bound")

    def values(width):
        row = sql.SQL("({})").format(sql.SQL(",").join([sql.Placeholder()] * width))
        return sql.SQL(",").join([row] * count)

    return sql.SQL("""WITH snapshot AS (
        INSERT INTO public.native_trading_snapshot(id,offer_id,created_at,payload_bytes,payload)
        VALUES {} ON CONFLICT DO NOTHING RETURNING id,payload_bytes
    ), admitted AS (
        INSERT INTO public.native_trading_offer AS old
        (id,venue,native_event_id,native_market_id,native_outcome_id,canonical_game_id,league,family,line_role,
         starts_at,discovered_at,published_at,snapshot_id,book,record,game_link,book_valid_until,
         reference_valid_until,net_ev,active)
        VALUES {}
        ON CONFLICT(id) DO UPDATE SET canonical_game_id=excluded.canonical_game_id,
         starts_at=excluded.starts_at,published_at=excluded.published_at,snapshot_id=excluded.snapshot_id,
         book=excluded.book,record=excluded.record,game_link=excluded.game_link,
         book_valid_until=excluded.book_valid_until,reference_valid_until=excluded.reference_valid_until,
         net_ev=excluded.net_ev,active=excluded.active,line_role=excluded.line_role
    ) SELECT id,payload_bytes FROM snapshot""").format(values(5), values(20)).as_string()


def _write_heads(db, rows):
    params = [value for row in rows for value in row[:5]]
    params.extend(value for row in rows for value in row[5:])
    return {row["id"]: row["payload_bytes"] for row in db.execute(_head_statement(len(rows)), params)}


SNAPSHOT_PRUNE_BATCH = 1024


def prune_snapshots(db, at):
    """One turn under the exclusive publication lock. Preserve every current link."""
    rows = db.execute(
        """WITH expired AS MATERIALIZED (
            SELECT s.id FROM public.native_trading_snapshot s
            WHERE s.created_at<=%s AND NOT EXISTS (
                SELECT 1 FROM public.native_trading_offer o WHERE o.snapshot_id=s.id)
            ORDER BY s.created_at, s.id LIMIT %s
        ) DELETE FROM public.native_trading_snapshot s USING expired e WHERE s.id=e.id""",
        (at - DASHBOARD_EVIDENCE_AGE, SNAPSHOT_PRUNE_BATCH),
    ).rowcount
    return dict(state="ready", published=0, retired=rows, prune_pending=rows == SNAPSHOT_PRUNE_BATCH)


def publish(db, observations, *, at, prune=False, reference_only=False, timing=None, sgo_delivery=None,
            identity_only=False, exact_quote=False, poll_outcomes=None, exchange=None):
    """One ordered current observation per exact native selection across restarts."""
    at = stamp(at)
    from app.collection.current_storage_policy import BOARD_SQL_BYTE_CAP, board_sql_usage, require_disk_space
    from app.collection.sgo_capabilities import CURRENT_BOOKS
    from app.collection.odds_http import BudgetStop
    from .store import ROOT
    from . import paper_t10_trail, pregame_clock, receipt_audit, sgo_receipt_audit

    def deferred(reason):
        return dict(state="deferred", reason=reason, published=0,
                    side_outcomes={key: dict(disposition="deferred", reason=reason)
                                   for key in observations})

    setup_started = monotonic()
    with db.transaction():
        if len(observations) > PUBLICATION_BATCH:
            raise ValueError('native_publication_batch_bound')
        if exchange is not None:
            if (exchange not in EXCHANGE_LOCKS or not observations or prune or exact_quote or reference_only
                    or identity_only or sgo_delivery is not None
                    or any(book["venue"] != exchange for book in observations.values())):
                raise ValueError("native_exchange_publication_scope")
            # The caller acquired both session locks before its repeatable read.
            # Never upgrade in place. An exclusive retry needs a new snapshot.
            db.execute("SELECT pg_advisory_xact_lock_shared(%s)", (PUBLICATION_LOCK,))
            db.execute("SELECT pg_advisory_xact_lock(%s)", (EXCHANGE_LOCKS[exchange],))
            from .availability import active_run
            from app.comparison.main_first import POLICY
            if (run := active_run(db)) and run["paper_policy"] != POLICY:
                return deferred(SERIAL_REQUIRED)
        elif exact_quote:
            identities = {(book.get('venue'), book.get('event_id'), book.get('market_id'))
                          for book in observations.values()}
            if (len(observations) > 2 or len(identities) != 1 or prune or reference_only
                    or next(iter(identities))[0] != 'novig'):
                raise ValueError('novig_exact_publication_scope')
            db.execute('SELECT pg_advisory_xact_lock(%s)', (EXACT_QUOTE_LOCK,))
        else:
            db.execute("SELECT pg_advisory_xact_lock(%s)", (PUBLICATION_LOCK,))
        # Every writer of an exact market participates, including ordinary
        # catalog and deferred reference writes. Due quotes do not need the
        # global publication fence held by unrelated markets.
        markets = sorted({(book.get('event_id'), book.get('market_id')) for book in observations.values()
                          if book.get('venue') == 'novig' and book.get('event_id') and book.get('market_id')})
        if markets:
            db.execute('''SELECT pg_advisory_xact_lock(%s,hashtext(market))
                FROM unnest(%s::text[]) WITH ORDINALITY AS m(market,pos) ORDER BY pos''',
                (EXACT_MARKET_LOCK, [event + '|' + market for event, market in markets]))
        if prune:
            db.execute('''DELETE FROM public.native_trading_reference_pending p WHERE p.event_id IN (
                SELECT pending.event_id FROM public.native_trading_reference_pending pending
                WHERE pending.completed AND pending.received_at<%s
                  AND NOT EXISTS (SELECT 1 FROM public.native_trading_offer o
                      WHERE o.game_link->>'sgo_event_id'=pending.event_id)
                ORDER BY pending.received_at,pending.event_id LIMIT 128)''', (at-HORIZON,))
            receipt_audit.prune(db, at)
            sgo_receipt_audit.repair_receipt_only(db, at)
            db.execute("DELETE FROM public.pregame_clock WHERE source_starts_at<=%s", (at - PAST_OFFER_AGE,))
            db.execute(
                "DELETE FROM public.native_trading_offer WHERE starts_at<=%s",
                (at - PAST_OFFER_AGE,),
            )
            cleanup = prune_snapshots(db, at)
            if not observations:
                return cleanup
        if not observations:
            return dict(state="ready", published=0)
        runway = max(0, (BOARD_SQL_BYTE_CAP - board_sql_usage(db)) // 2)
        if runway < MAX_SNAPSHOT_BYTES:
            return deferred("native_storage_capacity")
        retained = db.execute(
            "SELECT COALESCE(sum(payload_bytes),0) n FROM public.native_trading_snapshot"
        ).fetchone()["n"]
        # An exact pair must leave room for a concurrent ordinary batch.
        # Start rotation while the ordinary writer can still fit, so a small
        # batch cannot strand the next pair below that admission margin.
        pressure_bytes = (len(observations) + PUBLICATION_BATCH + 2) * MAX_SNAPSHOT_BYTES
        # Admission reserves a whole peer batch and the independent Novig
        # pair. Only an exclusive writer may rotate superseded snapshots.
        if exchange and min(runway, SNAPSHOT_BUDGET - retained) < pressure_bytes:
            return deferred(SERIAL_REQUIRED)
        if not exact_quote and SNAPSHOT_BUDGET - retained < pressure_bytes:
            # Preserve potential ranked rows and their successor clocks. A
            # placeholder without an earlier eligible image can rotate sooner.
            # Keep the ordered anti-join behind a planner barrier. Check
            # historical deadlines only for superseded candidates, stopping
            # after 1024 *eligible* removals, even across a protected prefix.
            expired = db.execute(
                """WITH evict AS (
                SELECT s.id FROM (
                    SELECT candidate.id,candidate.offer_id,candidate.created_at
                    FROM public.native_trading_snapshot candidate
                    WHERE candidate.created_at<=%s AND NOT EXISTS (
                        SELECT 1 FROM public.native_trading_offer o WHERE o.snapshot_id=candidate.id)
                    ORDER BY candidate.created_at,candidate.id OFFSET 0
                ) s WHERE (s.created_at<=%s OR NOT EXISTS (
                    SELECT 1 FROM public.native_trading_snapshot prior
                    WHERE prior.offer_id=s.offer_id AND prior.created_at BETWEEN %s AND s.created_at
                      AND prior.ranked_book_until::timestamptz>%s))
                ORDER BY s.created_at,s.id LIMIT 1024)
                DELETE FROM public.native_trading_snapshot s USING evict WHERE s.id=evict.id
                RETURNING s.payload_bytes""",
                (at - SUPERSEDED_PRESSURE_AGE, at - DASHBOARD_EVIDENCE_AGE,
                 at - DASHBOARD_EVIDENCE_AGE, at - DASHBOARD_LAST_SEEN),
            ).fetchall()
            retained -= sum(row["payload_bytes"] for row in expired)
        # A slow exact transaction can overlap several successive ordinary
        # transactions. Even an exclusive fallback leaves the entire pair
        # room to commit. Two disjoint venues also reserve each other's turn.
        margin = (PUBLICATION_BATCH if exact_quote else 2) * MAX_SNAPSHOT_BYTES
        if exchange:
            margin += PUBLICATION_BATCH * MAX_SNAPSHOT_BYTES
        available = min(runway, SNAPSHOT_BUDGET - retained) - margin
        if available <= 0:
            return deferred("native_snapshot_capacity")
        try:
            append = pressure_bytes if exchange else min(available, len(observations) * MAX_SNAPSHOT_BYTES)
            require_disk_space(ROOT / '.local/postgres', append * 2)
        except BudgetStop as error:
            return deferred(str(error))
        novig_events = {
            item["event_id"]
            for item in observations.values()
            if item.get("venue") == "novig" and item.get("event_id")
        }
        novig_starts = {
            item["contract"]["starts_at"]
            for item in observations.values()
            if item.get("venue") == "novig" and (item.get("contract") or {}).get("starts_at")
        }
        anchors_started = monotonic()
        games = anchors(db, at, novig_events=novig_events, novig_starts=novig_starts)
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
        links, timing_links, pregame_clocks = {}, {}, {}
        registered = {game["event"]["id"] for game in games if game["registered"]}
        count = 0
        from .availability import active_run
        markets = None
        if any(b.get('venue') in EXCHANGE_LOCKS for b in observations.values()):
            markets = run if exchange is not None else active_run(db)
            if markets and not markets.get('markets'):
                markets = None
        if markets:
            from app.collection.runtime_status import LATEST_HTTP_PAUSES_SQL
            pauses = {r['source']: r['paused_at'] for r in db.execute(LATEST_HTTP_PAUSES_SQL)}
        deliveries = []
        refs, reference_main_lines, priced_expiries = {}, {}, {}
        notices, confirmations, quote_lane_publications = {}, {}, {}
        study_updates = []
        novig_heads = {}
        material_notice = False
        witnesses = {} if timing is not None else None
        matching_seconds = writes_seconds = 0.0
        trail_offers = {}
        deferred_reason = None
        prior_sql = """SELECT o.*, snap.book_evidence->>'admitted_at' evidence_admitted_at,
                snap.dashboard_last_known, snap.fee_mode,
                snap.dashboard_depth, pending.revision pending_revision,
                CASE WHEN saved.reference_as_of IS NULL THEN snap.reference
                     ELSE jsonb_build_object('probability',snap.reference->'probability',
                          'main_line_evidence',snap.reference->'main_line_evidence') END reference,
                jsonb_build_object('id',o.id,'market_id',saved.market_id,'pull_id',saved.pull_id,
                    'revision',o.snapshot_id,'venue',o.venue,'bet_id',saved.bet_id,'kickoff',saved.kickoff,
                    'times',saved.times,'display',saved.display,'posted',saved.posted,
                    'eligible_until',saved.eligible_until,'reference_as_of',saved.reference_as_of,
                    'liquidity',jsonb_build_object(
                        'reference_valid_until',saved.liquidity->'reference_valid_until',
                        'best_level_purchase_usd',saved.liquidity->'best_level_purchase_usd')) previous_row
            FROM public.native_trading_offer o
            JOIN public.native_trading_snapshot s ON s.id=o.snapshot_id
            LEFT JOIN public.native_trading_reference_pending pending
                ON pending.event_id=o.game_link->>'sgo_event_id'
            LEFT JOIN LATERAL jsonb_to_record(s.payload)
                snap("row" jsonb, book_evidence jsonb, dashboard_last_known jsonb, fee_mode jsonb,
                     reference jsonb, dashboard_depth jsonb) ON true
            LEFT JOIN LATERAL jsonb_to_record(snap."row")
                saved(market_id text,pull_id text,bet_id text,kickoff text,times jsonb,display jsonb,
                      posted jsonb,eligible_until text,reference_as_of text,liquidity jsonb) ON true
            WHERE o.id=ANY(%s) ORDER BY o.id FOR UPDATE OF o"""
        # A caller can supply two successive versions of the same selection.
        # Account by submission key, not just by the resulting contract ID.
        keys = [key for key, book in observations.items() if book.get("_record") and book.get("contract")]
        batch = [(contract_id(observations[key]["_record"]), observations[key]) for key in keys]
        side_outcomes = {key: dict(disposition="rejected", reason="native_binding_missing")
                         for key in observations if key not in keys}
        ids = [cid for cid, _ in batch]
        # Distinct selections can share the prior read. Repeated identities
        # in an ordinary batch still see the earlier write to that same head.
        bulk_priors = reference_only or len(ids) == len(set(ids))
        # Use a single statement only for distinct ordinary venue keys.
        # Pressure, repeated keys, exact quotes, reference changes and
        # recovery keep the ordered path, including per-row capacity checks.
        staged = [] if (exchange and bulk_priors and len(batch) > 1
                        and available >= len(batch) * MAX_SNAPSHOT_BYTES) else None
        prior_ids = list(observations) if reference_only else ids
        priors = ({row["id"]: row for row in db.execute(prior_sql, (prior_ids,))}
                  if bulk_priors and prior_ids else {})
        # Catalog writers also hold PUBLICATION_LOCK. Reading every alternate
        # for every occurrence here can block an already paid page for seconds.
        # A bulk prior includes both possible adopted selections. Repeated
        # identities still need the full read as each write changes its prior.
        strikes = _publication_strikes(batch, priors) if bulk_priors else None
        novig_outcomes = sorted({image["outcome_id"] for cid, book in batch
                                 for image in (book, priors.get(cid, {}).get("book"))
                                 if image and image.get("venue") == "novig" and image.get("outcome_id")})
        # The locked prior read already has the current generation for each
        # known event, including a missing pending row. New or relinked events
        # still need a lookup when absent from this batch's prior identities.
        generations = {row["game_link"]["sgo_event_id"]: row["pending_revision"]
                       for row in priors.values() if row["game_link"].get("sgo_event_id")}
        generation_reads = 0

        def remember(cid, reference_until, book, ref, line_role=None):
            refs[cid] = reference_until
            reference_main_lines[cid] = line_role == "main" or bool(
                reference_until and line_role in (None, "unknown") and (ref or {}).get("main_line_evidence") is True
            )
            # This receipt clock is a collection-priority hint. The eligible
            # Dashboard book has an independent kickoff/lifecycle deadline.
            priced_expiries[cid] = (
                stamp(book["valid_until"]) if not book.get("reason") and book.get("levels") else None
            )

        audit_uses, audit_outcomes = [], {}
        # Notice fan-out is per filter scope. An exact Novig pair can share
        # that scope but has two independent offer IDs, sides and revisions.
        exact_outcomes = {} if exact_quote and timing is not None else None

        def note_input(reported, cid, disposition, reason, stage, *, snapshot_id=None):
            side_outcomes.setdefault(submission, dict(disposition=disposition, reason=reason,
                                                      revision=snapshot_id, last_stage=stage))
            if reference_only or not reported.get("market_id"):
                return
            if exact_outcomes is not None:
                exact_outcomes[cid].update(disposition=disposition, reason=reason)
            for proof in reported.get("receipts") or ():
                if not (receipt_id := proof.get("receipt_id")) or proof.get("status") not in (None, 200):
                    continue
                if proof.get("failure") or (reported.get("reason") == "native_book_invalid"
                                            and receipt_id not in physical_memberships):
                    continue
                if poll_outcomes is not None and reported["venue"] in EXCHANGE_LOCKS and proof.get("status") == 200:
                    # The collector combines these decisions with sides displaced
                    # before SQL. Only its successful commit can finish the poll.
                    poll_outcomes.setdefault((receipt_id, submission), dict(disposition=disposition, reason=reason,
                                                                      last_stage=stage, revision=snapshot_id))
                    continue
                locator = proof.get("market_slug") or reported["market_id"]
                members = physical_memberships.get(receipt_id)
                if members is not None and members.count(locator) != 1:
                    continue
                key = receipt_id, locator
                row = audit_outcomes.setdefault(key, dict(receipt_id=receipt_id, locator=locator,
                    game_id=reported.get("event_id"), source=reported["venue"], disposition=disposition,
                    reason=reason, last_stage=stage, destinations=[]))
                if row["disposition"] != disposition:
                    row.update(disposition="mixed", reason="mixed_outcomes")
                if stage == "publication":
                    row["last_stage"] = stage
                row["destinations"].append(dict(kind="offer", offer_id=cid, revision=snapshot_id,
                    market_id=reported["market_id"], side=reported.get("native_side"),
                    disposition=disposition, reason=reason))

        for submission, (cid, incoming) in zip(keys, batch, strict=True):
            physical_memberships = {
                proof["receipt_id"]: proof["_audit_members"] for proof in incoming.get("receipts", ())
                if proof.get("receipt_id") and "_audit_members" in proof
            }
            record = incoming["_record"]
            prior = priors.get(cid) if bulk_priors else db.execute(prior_sql, ([cid],)).fetchone()
            if exact_outcomes is not None:
                contract = incoming["contract"]
                exact_outcomes[cid] = dict(family=contract["family"], side=contract["selected_side"],
                    line=contract.get("signed_line"), outcome_id=incoming["outcome_id"],
                    prior_sequence=prior["book"].get("sequence") if prior else None)
            receipt = {
                key: value for key, value in incoming.items() if not key.startswith("_")
            }
            if proofs := receipt.get("receipts"):
                receipt["receipts"] = [{key: value for key, value in proof.items() if not key.startswith("_audit_")}
                                       for proof in proofs]
            if (receipt.pop("retain_prior_fee", False) and prior
                    and all(receipt.get(key) == prior["book"].get(key) for key in IDENTITY)
                    and receipt.get("contract") == prior["book"].get("contract")):
                preceding = prior["book"]
                if preceding.get("fee") and not preceding["fee"].get("reason"):
                    receipt.update(fee=preceding["fee"], lifecycle_valid_until=preceding.get("lifecycle_valid_until"),
                                   fee_identity_receipts=preceding.get("fee_identity_receipts")
                                   or preceding.get("identity_receipts"))
            if not prior and receipt.get("reason") == "native_book_gap":
                note_input(receipt, cid, "rejected", "native_book_gap", "admission")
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
            poll = (poll_outcomes is not None and receipt["venue"] in EXCHANGE_LOCKS
                    and any(proof.get("status") == 200 for proof in receipt.get("receipts", ())))
            if prior and reference_only:
                # Reuse the existing native image and its original authority.
                # A sportsbook delivery does not readmit or refresh a book.
                receipt, record = prior["book"], prior["record"]
                admitted_at = prior["evidence_admitted_at"] or prior["published_at"]
            elif prior:
                reported = receipt
                invalid = False
                try:
                    receipt = adopt(prior["book"], receipt, confirm_http=True,
                                    confirm_direct=True, dashboard=True)
                except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
                    receipt = prior["book"]
                    invalid = True
                if poll and receipt is not reported and receipt.get("receipts") == prior["book"].get("receipts"):
                    # A revaluation or a terms-only update can publish a revision
                    # with the prior price. It did not use this poll as depth.
                    rejection = reported.get("reason")
                    if invalid:
                        rejection = "invalid_native_book_comparison"
                    elif any(reported.get(key) != prior["book"].get(key) for key in IDENTITY):
                        rejection = "native_identity_changed"
                    note_input(reported, cid, "rejected" if rejection else "superseded",
                               rejection or "native_book_not_newer", "admission", snapshot_id=prior["snapshot_id"])
                if receipt is prior["book"]:
                    # Only the admitted receipt can be revalued against
                    # changed reference odds. A stale retry is read-only.
                    if revision(reported) != revision(receipt) or stamp(
                        reported["received_at"]
                    ) < stamp(receipt["received_at"]):
                        note_input(reported, cid, "excluded", "native_book_not_adopted", "admission")
                        # A queued removal must precede the re-entry, unless
                        # that exact side has already moved past it in SQL.
                        # An admission failure alone proves no such ordering.
                        if (not invalid and quote_lane(reported) == PMUS_STREAM_LANE
                                and not reported.get("levels") and reported.get("source_at")
                                and all(receipt.get(key) == reported.get(key) for key in IDENTITY)):
                            try:
                                head_clock = clock(receipt)
                                if proof := direct_confirmation(receipt):
                                    head_clock = max(head_clock or 0, exact_time(proof["confirmed_at"]))
                                if head_clock is not None and head_clock >= clock(reported):
                                    side_outcomes[submission]["superseding_revision"] = prior["snapshot_id"]
                            except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
                                pass  # Unproven ordering must leave the barrier intact.
                        remember(cid, prior["reference_valid_until"], receipt, prior["reference"], prior["line_role"])
                        continue
                    record = prior["record"]
                    admitted_at = prior["evidence_admitted_at"] or prior["published_at"]
            if (prior and not prior["active"] and receipt is prior["book"]
                    and not receipt.get("reason")):
                # Migrated heads need a new venue receipt. A reference wake
                # cannot restore an inactive feed's pre-migration image.
                note_input(incoming, cid, "excluded", "native_book_not_adopted", "admission")
                continue
            evidence = native_book(receipt, at=at, known_at=admitted_at)
            book_deadline = evidence["current_until"] or at.isoformat()
            if evidence["reason"] and not receipt.get("reason") and not reference_only:
                if prior:
                    note_input(receipt, cid, "rejected", evidence["reason"], "admission")
                    remember(cid, prior["reference_valid_until"], prior["book"], prior["reference"], prior["line_role"])
                    continue
                receipt = dict(receipt, reason=evidence["reason"], levels=[], complete=False)
            prior_link = prior["game_link"] if prior else None
            # The working head mirrors the immutable snapshot's generation
            # for the drain cursor. It is not part of occurrence identity.
            prior_generation = prior_link.pop("reference_delivery_revision", None) if prior_link else None
            matching_started = monotonic() if timing is not None else None
            # Both inputs are identical for multiple offers on the same
            # native occurrence. Keep the full ambiguity check once.
            match_key = hashed([record["event"], prior_link])
            if match_key not in links:
                game_link = link(record["event"], games, prior=prior_link)
                game_link.pop("reference_publication_reason", None)
                links[match_key] = game_link
            game_link = links[match_key]
            if match_key not in timing_links:
                timing_link = game_link
                if game_link.get("reason") == "occurrence_unmatched":
                    timing_link = link(record["event"], games, for_timing=True)
                timing_links[match_key] = timing_link
                if timing_link["status"] == "matched":
                    pregame_clock.note(pregame_clocks, timing_link, venue=receipt["venue"],
                                       native_event_id=record["quote"]["source"]["native_event_id"])
            if identity_only and prior_link and not prior_link.get("reference_publication_reason") and all(
                prior_link.get(key) == game_link.get(key) for key in (*_DASHBOARD_OCCURRENCE, "status", "reason")
            ):
                side_outcomes[submission] = dict(disposition="excluded", reason="native_identity_unchanged")
                continue
            eid = game_link.get("sgo_event_id")
            source_start = stamp(game_link["sgo_start"]) if game_link.get("sgo_start") else None
            if (eid, source_start) not in cached:
                rows = (read_event(db, eid, bookmakers=CURRENT_BOOKS.union(math.BEST_BOOKS), dashboard=True,
                                   strikes=strikes, novig_outcomes=novig_outcomes, include_mains=bool(markets))
                        if eid else [])
                if source_start is not None:
                    rows = [row for row in rows if stamp(row["facts"]["starts_at"]) == source_start]
                cached[eid, source_start] = reference_inputs(eid, rows, at), rows
                if eid and eid not in generations:
                    generation_reads += 1
                    pending = db.execute('''SELECT revision FROM public.native_trading_reference_pending
                        WHERE event_id=%s''', (eid,)).fetchone()
                    generations[eid] = pending["revision"] if pending else None
            indexed, rows = cached[eid, source_start]
            ref, reference_until, reason = reference(record, game_link, indexed, at=at)
            main_line = None
            if receipt["venue"] == "novig":
                main_line = native_trading_quote.classify_novig_line(
                    record, indexed if game_link["status"] == "matched" else {}, at=at,
                )
                if ref:
                    # Both sides keep their own conservative EV reference. They
                    # carry the same attributed role for their market.
                    books = main_line.get("main_books", ())
                    ref = dict(ref, main_line_evidence=bool(books),
                               main_line_reference_book=books[0] if books else None)
            if matching_started is not None:
                matching_seconds += monotonic() - matching_started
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
            if generation := generations.get(eid):
                payload['reference_delivery_revision'] = generation
            if sgo_delivery is not None:
                payload["sgo_delivery"] = dict(sgo_delivery[cid])
                delivery = payload['sgo_delivery']
                if 'inputs' not in delivery:
                    delivery['inputs'] = delivery_inputs(record, rows, receipt_sha256=delivery['receipt_sha256'],
                                                         received_at=delivery['received_at'])
            snapshot_parts = [revision(receipt), receipt["received_at"], receipt["valid_until"],
                              record, game_link, ref, reason, payload["sgo_comparison"], mode,
                              payload["book_evidence"]]
            if payload.get('reference_delivery_revision'):
                snapshot_parts.append(payload['reference_delivery_revision'])
            current_row = payload["row"]
            if main_line is not None:
                current_row.update(line_role=main_line["role"], main_line=main_line)
                payload["novig_quote"] = native_trading_quote.novig_quote_terms(receipt)
                snapshot_parts.extend((payload["novig_quote"], main_line))
            times = current_row["times"]
            state_changed_at = times.get("confirmed_at") or times.get("source_at") or times.get("received_at")
            changed_book = not prior or material_revision(prior["book"]) != evidence["state_revision"]
            if prior and (not changed_book
                          or receipt.get("reason") == "native_book_gap"):
                old_times = prior["previous_row"]["times"]
                state_changed_at = (old_times.get("state_changed_at") or old_times.get("confirmed_at")
                                    or old_times.get("source_at") or old_times.get("received_at"))
            times["state_changed_at"] = state_changed_at
            # Carry forward only missing display values. Three small witnesses
            # at most replace a missing value without extending snapshot TTL.
            current_calculation = _default_dashboard_inputs(current_row, check_odds=False)
            dashboard_depth = None
            if current_row["liquidity"].get("price_model"):
                snapshot_parts.append(current_row["liquidity"]["version"])
                dashboard_depth = comparison_depth(current_row["liquidity"])
            elif current_calculation:
                current_calculation.pop("at")
                dashboard_depth = _dashboard_depth(
                    current_calculation, dict(
                        book=receipt, record=record, reference=ref, book_valid_until=book_deadline,
                    ), at=at, stake=F(DASHBOARD_STAKE_USD), mode=mode,
                )
            payload["dashboard_depth"] = dashboard_depth
            payload["dashboard_calculation"] = dashboard_calculation(dashboard_depth)
            if sgo_delivery is not None:
                snapshot_parts.append(payload["sgo_delivery"])
            missing_value = not evidence["eligible"] or not ref or not dashboard_depth
            same_occurrence = prior and all(prior["game_link"].get(key) == game_link.get(key)
                                           for key in _DASHBOARD_OCCURRENCE)
            if same_occurrence and missing_value:
                previous_row = prior["previous_row"]
                if previous_row["bet_id"] == current_row["bet_id"] and previous_row["kickoff"] == current_row["kickoff"]:
                    previous_levels = prior["book"].get("levels") or []
                    previous_values = {
                        **(prior["dashboard_last_known"] or {}),
                        **_saved_dashboard_values(previous_row, _reference_as_of(prior["reference"]),
                                                  book_reason=prior["book"].get("reason"),
                                                  dashboard_depth=prior["dashboard_depth"],
                                                  observed_quantity=previous_levels[0].get("quantity") if previous_levels else None),
                    }
                    if not payload["dashboard_calculation"]:
                        prior_calculation = _default_dashboard_calculation(previous_row, dict(
                            book=prior["book"], record=prior["record"], reference=prior["reference"],
                            fee_mode=prior["fee_mode"], book_valid_until=previous_row.get("eligible_until"),
                            dashboard_depth=prior["dashboard_depth"],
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
            head_link = dict(game_link, reference_delivery_revision=generation) if generation else game_link
            ev = current_row["calculation"]["net_ev_ratio"]
            net_ev = None if ev is None else Decimal(F(ev).numerator) / Decimal(F(ev).denominator)
            if prior and prior["snapshot_id"] == snapshot:
                note_input(incoming, cid, "excluded", "native_revision_already_published", "admission",
                           snapshot_id=snapshot)
                if prior_link.get("reference_publication_reason") or prior_generation != generation:
                    db.execute("""UPDATE public.native_trading_offer SET game_link=%s,net_ev=%s
                        WHERE id=%s""", (Jsonb(head_link), net_ev, cid))
                if prior_link.get("reference_publication_reason"):
                    count += 1
                    notices[receipt["venue"], event_league(record), current_row["family"]] = snapshot
                    material_notice = True
                remember(cid, reference_until, receipt, ref, current_row["line_role"])
                continue
            payload["row"].update(
                revision=snapshot,
                pull_id="native:" + snapshot,
                market_id=game_link["canonical_game_id"]
                + "|"
                + receipt["contract"]["family"]
                + "|full_game",
            )
            body = encoded(payload)
            size = len(body)
            if size > MAX_SNAPSHOT_BYTES:
                note_input(incoming, cid, "rejected", "native_snapshot_capacity", "admission")
                if reference_only:
                    deferred_reason = "native_snapshot_capacity"
                continue
            if size > available:
                deferred_reason = "native_snapshot_capacity"
                if exact_outcomes is not None:
                    note_input(incoming, cid, "rejected", deferred_reason, "publication")
                for key in keys:
                    side_outcomes.setdefault(key, dict(disposition="deferred", reason=deferred_reason))
                break
            writes_started = monotonic() if timing is not None else None
            if game_link["status"] == "matched" and eid not in registered:
                if exchange:
                    # An earlier selection in this batch may already have
                    # written a head. Returning here would commit that prefix
                    # and then retry it. Unwind the whole transaction instead.
                    raise ExclusivePublicationRequired
                db.execute(
                    """INSERT INTO public.native_trading_sgo_game(sgo_event_id,canonical_game_id)
                    VALUES (%s,%s) ON CONFLICT (sgo_event_id) DO NOTHING""",
                    (eid, game_link["canonical_game_id"]),
                )
                registered.add(eid)
            source = record["quote"]["source"]
            value = payload["row"]
            values = (
                snapshot, cid, at, size, Jsonb(payload, dumps=lambda _, body=body: body),
                cid, receipt["venue"], source["native_event_id"], source["native_market_id"],
                source["native_outcome_id"], game_link["canonical_game_id"], event_league(record),
                value["family"], value["line_role"], value["kickoff"], at, at, snapshot,
                Jsonb(receipt), Jsonb(record), Jsonb(head_link), stamp(book_deadline), reference_until,
                net_ev, receipt.get("reason") not in WITHDRAWALS,
            )
            if staged is not None:
                staged.append(values)
                # The full worst-case reservation covers every staged input.
                # All provisional results below are discarded on a mismatch.
                inserted = size
            else:
                inserted = _write_heads(db, [values]).get(snapshot, 0)
            if receipt["venue"] in ("kalshi", "polymarket_us"):
                study_updates.append(payload)
            if markets and receipt["venue"] in EXCHANGE_LOCKS:
                # The SGO admission packet already covers a deferred board
                # projection. Clock-only book renewals do not create work.
                validity = ("reason", "continuity_lost_at", "fee_valid_until",
                            "terms_valid_until", "phase_valid_until", "identity_valid_until")
                pause = pauses.get(receipt["venue"])
                restored = (pause and prior and stamp(prior["book"]["received_at"]) <= pause
                            < stamp(receipt["received_at"]))
                if (changed_book or restored or prior_link != game_link or prior["record"] != record
                        or prior["fee_mode"] != mode or not prior["active"]
                        or any(receipt.get(k) != prior["book"].get(k) for k in validity)):
                    deliveries.append(payload)
            if not inserted:
                note_input(incoming, cid, "excluded", "native_revision_already_published", "admission",
                           snapshot_id=snapshot)
            if inserted:
                disposition = ("withdrawn" if receipt.get("reason") in WITHDRAWALS else
                               "rejected" if receipt.get("reason") else
                               "accepted" if changed_book else "unchanged")
                if receipt is not (prior or {}).get("book"):
                    note_input(receipt, cid, disposition, receipt.get("reason"), "publication",
                               snapshot_id=snapshot)
                else:
                    side_outcomes.setdefault(submission, dict(disposition="excluded",
                        reason="native_prior_book_revalued", revision=snapshot))
                receipt_ids = sorted({used["receipt_id"] for used in receipt_audit.inputs(
                    receipt, ref, payload.get("sgo_delivery")) if used.get("receipt_id")})
                if len(receipt_ids) > 64:
                    receipt_audit.gap(db, receipt["venue"], "publication", "item_bound", 1)
                elif receipt_ids:
                    audit_uses.append(dict(revision=snapshot, published_at=at.isoformat(),
                                           source=receipt["venue"], receipts=receipt_ids))
            available -= inserted
            count += 1
            remember(cid, reference_until, receipt, ref, value["line_role"])
            scope = receipt["venue"], event_league(record), value["family"]
            notices[scope] = snapshot
            if receipt["venue"] == "novig" and not reference_only:
                # The batch limit bounds this hint to 24 pairs of hashes. A
                # listener must still fetch actual terms from committed SQL.
                novig_heads.setdefault(scope, {})[cid] = snapshot
            if (changed_book or receipt.get("reason") == "native_book_gap" or reference_only
                    or prior_link != game_link or prior["fee_mode"] != mode
                    or prior["previous_row"].get("calculation", {}).get("net_ev_ratio") != current_row["calculation"]["net_ev_ratio"]):
                material_notice = True
            if writes_started is not None:
                writes_seconds += monotonic() - writes_started
                if exact_outcomes is not None:
                    # book_depth already aggregates same-price orders. Never
                    # add the next (worse) ask, even when no EV can be priced.
                    top = (receipt.get('levels') or [{}])[0]
                    exact_outcomes[cid].update(revision=snapshot, sequence=receipt.get('sequence'),
                        ask=top.get('price'), contracts=top.get('quantity'), sgo_event_id=eid,
                        reference_checked_at=current_row.get('reference_checked_at'),
                        reference_reason=reason, reference_generation=payload.get('reference_delivery_revision'),
                        reference_inputs=[(item.get('input_id'), item.get('input_revision'))
                                          for item in ((ref or {}).get('required_input_prices') or ())])
                requested_at, _ = paper_t10_trail.receipt_facts(receipt)
                witnesses[scope] = dict(offer_id=cid, revision=snapshot, venue=receipt["venue"],
                    event_id=receipt.get("event_id"), market_id=receipt.get("market_id"),
                    received_at=receipt["received_at"], source_at=receipt.get("source_at"),
                    requested_at=requested_at, book_valid_until=receipt["valid_until"],
                    terms_valid_until=receipt.get("lifecycle_valid_until"))
            if game_link["status"] == "matched":
                start = game_link["sgo_start"]
                received = receipt["received_at"]
                price = value["display"].get("posted_odds")
                priority = bool(price), bool(ref), received, cid
                key = eid, start, receipt["venue"] == "novig"
                if key not in trail_offers or priority > trail_offers[key][0]:
                    started, status = paper_t10_trail.receipt_facts(receipt)
                    trail_offers[key] = priority, dict(
                        event_id=eid, starts_at=start, venue=receipt["venue"],
                        market_id=source["native_market_id"], started_at=started,
                        response_at=received, http_status=status, valid_until=receipt["valid_until"],
                        match_status="matched", revision=snapshot, posted_odds=price, reference_present=bool(ref))
            if (not reference_only and evidence["eligible"] and
                    (not prior or stamp(receipt["received_at"]) > stamp(prior["book"]["received_at"]))):
                venue = receipt["venue"]
                confirmation = confirmations.setdefault(venue, {})
                received = stamp(receipt["received_at"]).isoformat()
                confirmation["last_accepted_at"] = max(confirmation.get("last_accepted_at", received), received)
                preceding = (prior["previous_row"].get("posted") or {}) if prior else {}
                ask = current_row["posted"].get("native_price_probability")
                if ask and ask == preceding.get("native_price_probability"):
                    confirmation["last_unchanged_price_at"] = max(
                        confirmation.get("last_unchanged_price_at", received), received)
                if (lane := quote_lane(receipt)) and received >= quote_lane_publications.get(lane, {}).get(
                        "last_committed_receipt_at", ""):
                    quote_lane_publications[lane] = dict(last_committed_receipt_at=received,
                        last_committed_confirmation_at=evidence["confirmed_at"], latest_revision=snapshot, offer_id=cid)
        if staged:
            writes_started = monotonic()
            inserted_ids = _write_heads(db, staged)
            if inserted_ids != {row[0]: row[3] for row in staged}:
                # Re-visiting a retained revision changes byte and receipt
                # accounting. Re-evaluate in order after releasing all locks.
                raise ExclusivePublicationRequired
            writes_seconds += monotonic() - writes_started
            if timing is not None:
                timing["batched_rows"] = len(staged)
        receipt_audit.record_publication(db, audit_uses, list(audit_outcomes.values()))
        pregame_clock.record(db, pregame_clocks)
        if trail_offers:
            paper_t10_trail.record_offer(db, [image for _, image in trail_offers.values()], at=at)
        if (any(at < stamp(start) <= at + paper_t10_trail.LEAD for _, start, _ in trail_offers)
                or any(at < native <= at + paper_t10_trail.LEAD for native, _, _ in pregame_clocks.values())):
            db.execute("SELECT pg_notify(%s, '')", (paper_t10_trail.UPDATES_CHANNEL,))
        if notices:
            # One committed invalidation per filter scope is enough to re-read the board.
            payloads = []
            for scope, snapshot in notices.items():
                venue, sport, family = scope
                notice = dict(venue=venue, sport=sport, family=family, revision=snapshot)
                if scope in novig_heads:
                    notice["novig_heads"] = novig_heads[scope]
                payloads.append(encoded(notice).decode())
            # Exchange confirmations can advance the working revision and
            # book clock with no price, depth or EV change. These rows have
            # no separate narrow publisher like Novig's.
            if material_notice or any(venue in EXCHANGE_LOCKS for venue, _, _ in notices):
                payloads.append('board_material')
            db.execute(
                "SELECT pg_notify(%s, payload) FROM unnest(%s::text[]) payload",
                (DASHBOARD_UPDATES_CHANNEL, payloads),
            )
        if timing is not None:
            if exact_outcomes is not None:
                timing['exact_outcomes'] = exact_outcomes
            timing.update(offer_projection_ms=round((monotonic() - projection_started) * 1000, 3),
                          exact_matches_checked=len(links), reference_events_read=len(cached),
                          generation_reads=generation_reads,
                          matching_and_reference_ms=round(matching_seconds * 1000, 3),
                          snapshot_and_head_writes_ms=round(writes_seconds * 1000, 3),
                          notice_witnesses=[w for scope, w in witnesses.items()
                                            if notices.get(scope) == w["revision"]])
        feed_publications = {venue: dict(confirmations.get(venue, {}), last_publication_at=at.isoformat())
                             for venue, _, _ in notices}
        if study_updates:
            from .availability import capture, guarded_capture

            if deliveries:
                from .market_delivery import exchange as deliver
                delivery_started = monotonic() if timing is not None else None
                deliver(db, markets, at, deliveries, cached, mode, exchange)
                if delivery_started is not None:
                    timing["market_delivery_ms"] = round((monotonic() - delivery_started) * 1000, 3)
            if not markets:
                guarded_capture(db, capture, study_updates, at)
        result = dict(state="ready", published=count, references=refs, reference_main_lines=reference_main_lines,
                      priced_expiries=priced_expiries, side_outcomes=side_outcomes,
                      feed_publications=feed_publications, quote_lane_publications=quote_lane_publications)
        if deferred_reason:
            result.update(state="deferred", reason=deferred_reason)
        return result
