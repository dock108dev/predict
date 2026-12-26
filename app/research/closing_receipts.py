"""Read-only reconstruction of exact sportsbook witnesses for purchased positions.

The query starts at selected fills, never at ranked offers. Only admitted ordinary
physical pages can supply prices. A trace or a digest on its own cannot.
"""

from contextlib import closing
from datetime import datetime, timezone, timedelta
from functools import lru_cache
import json
import sqlite3
import zlib

from app.collection import original_receipts
from app.collection.sportsgameodds_adapter import parse_page
from app.comparison import current_pregame, execution_contract, main_risk, net_win
from app.comparison.source_clock import CURRENT_DESK_MAX_AGE_SECONDS
from app.storage.store import hashed, stamp
from . import verified_grades

AGE = timedelta(seconds=CURRENT_DESK_MAX_AGE_SECONDS)
BAD = (ArithmeticError, AttributeError, KeyError, TypeError, ValueError, IndexError)
QUOTE = (
    "venue",
    "side",
    "line",
    "odd_id",
    "opposing_odd_id",
    "alternate",
    "price_american",
    "available",
    "source_at",
    "settlement",
)
FILL = """
SELECT o.id::text, p.finished_at, p.execution, m.closing_frames,
       o.original->'record' AS record, o.original->'game_link' AS link,
       g.event, g.schedule_id=p.schedule_id AS same_schedule
FROM public.verified_paper_attempt p
JOIN public.availability_observation o ON o.id=p.observation_id AND o.run_id=p.run_id
LEFT JOIN public.ev_experiment_game g ON g.id=p.game_id
LEFT JOIN public.main_paper_game m ON m.run_id=p.run_id AND m.game=p.main_game
WHERE p.run_id=%s AND p.status='filled' AND p.observation_id=ANY(%s::bigint[])
"""
MEMBERS = """
SELECT r.received_at, r.receipt_sha256, r.attempt_id, r.membership,
       p.state, p.details->'event_retrieval' AS retrieval
FROM public.market_pull_receipt r JOIN public.market_pull p USING(pull_id)
WHERE r.received_at >= %s AND r.received_at < %s
  AND r.membership->'event_ids' ? %s
ORDER BY r.received_at,r.attempt_id
"""
TRACE = """
SELECT t.reservation_id,t.query,t.response_at,t.parsed_at,t.retained_at,t.parse_state,
       t.response_sha256,t.lane,t.original_id,r.status
FROM sgo_request_trace t JOIN sgo_object_reservation r ON r.id=t.reservation_id
WHERE t.response_at>=? AND t.response_at<? AND t.lane IN ('event_refresh','monitor')
ORDER BY t.response_at
"""


def _price(q):
    return {k: q[k] for k in QUOTE}


def freeze(fill):
    """Validate the actual purchase independently of its eventual grade."""
    receipt, link = fill["execution"], fill["link"]
    reference, depth = receipt["reference"], receipt["liquidity"]
    cash = verified_grades._cashflows(receipt)
    expected = execution_contract.expected(fill["record"])
    contract = execution_contract.validate_receipt(
        receipt["book"], depth["as_of"], expected
    )
    execution_contract.completed_game_equality(contract)
    source = reference["required_input_prices"]
    book = receipt["book"]
    native = fill["record"]["quote"]["source"]
    market = {
        k: native[k]
        for k in (
            "provider",
            "native_event_id",
            "native_market_id",
            "native_outcome_id",
            "native_side",
        )
    }
    teams = source[0]["teams"]
    finished = stamp(fill["finished_at"])
    cutoff = min(stamp(link["native_start"]), stamp(link["sgo_start"]))
    if (
        link["status"] != "matched"
        or any(
            book[k] != market["native_" + k]
            for k in ("event_id", "market_id", "outcome_id")
        )
        or any(
            book.get(k) != depth.get(k)
            for k in ("contract_id", "market_id", "outcome_id", "venue")
        )
        or link["sgo_event_id"] != reference["event_id"]
        or stamp(link["native_start"]) != stamp(contract["starts_at"])
        or reference["selection_policy"] != current_pregame.REFERENCE_POLICY
        or reference["conditioning"] != "decisive_completed_game"
        or depth["version"] not in (net_win.VERSION, main_risk.VERSION)
        or depth["size_status"] != "full_size"
        or not stamp(depth["as_of"]) <= finished < cutoff
        or len({(q["received_at"], q["receipt_sha256"]) for q in source}) != 1
        or any(
            q["teams"] != teams
            or q["event_id"] != reference["event_id"]
            or q["league"] != contract["league"]
            or q["settlement"] != "unverified"
            or q["phase"] != "pregame"
            or q["period"] != "game"
            or q["market"] != contract["family"]
            or stamp(q["starts_at"]) != stamp(link["sgo_start"])
            for q in source
        )
    ):
        raise ValueError("incompatible execution")
    replay = current_pregame.reference(
        fill["record"],
        {
            reference["event_id"]: [
                dict(id=q["input_id"], revision=q["input_revision"], facts=q)
                for q in source
            ]
        },
        at=finished,
    )
    if any(
        replay[k] != reference[k]
        for k in (
            "market",
            "book",
            "probability",
            "candidate_probabilities",
            "selected_outcome",
        )
    ):
        raise ValueError("entry is not reproducible")
    game = fill["event"] or {}
    same = (
        fill["same_schedule"]
        and game.get("source_event_id") == link["sgo_event_id"]
        and stamp(game["starts_at"]) == stamp(link["sgo_start"])
        and all(game[k] == link["roles"][k] for k in ("home", "away"))
    )
    return dict(
        id=str(fill["id"]),
        native=market,
        execution_receipt=book["receipts"][0].get("sha256"),
        event_id=reference["event_id"],
        game_id=link["canonical_game_id"],
        teams=teams,
        starts_at=link["sgo_start"],
        cutoff=cutoff.isoformat(),
        finished=finished.isoformat(),
        same_schedule=bool(same),
        venue=receipt["book"]["venue"],
        contract=expected,
        settlement=hashed(contract["settlement"]),
        calculation=depth["version"],
        fee_revision=depth["fee_revision"],
        quantity=depth["modeled_native_quantity"],
        price=depth["modeled_average_price"],
        fee=depth["modeled_fee_usd"],
        policy=reference["selection_policy"],
        cash={k: str(v) for k, v in cash.items()},
        entry=reference["candidate_probabilities"],
        entry_prices=[_price(q) for q in source],
        entry_received=source[0]["received_at"],
        entry_receipt=source[0]["receipt_sha256"],
        frames=[],
    )


def _check(member, trace, scope, until):
    at = stamp(member["received_at"])
    membership = member["membership"]
    retrieval = member.get("retrieval") or {}
    if (
        member["state"] not in ("partial", "complete")
        or membership.get("receipt_only")
        or retrieval.get("unexpected_event_ids")
        or trace["parse_state"] != "accepted"
        or trace["status"] != "resolved"
        or trace["response_sha256"] != member["receipt_sha256"]
        or trace["response_at"] != at.timestamp()
        or not set(current_pregame.BEST_BOOKS).issubset(scope["bookmakerID"].split(","))
        or scope.get("includeOpposingOdds") is not True
    ):
        return "rejected"
    if not trace["retained_at"] or not trace["parsed_at"]:
        return "unavailable"
    if (
        not at.timestamp()
        <= trace["retained_at"]
        <= trace["parsed_at"]
        < until.timestamp()
    ):
        return "timing"
    return None


@lru_cache(maxsize=128)
def _read_page(root, identity, digest, at, scope, event_id, family, side, line):
    """Memoize only immutable, compact projections, never an evolving decision."""
    meta, body = original_receipts.read(identity, root=root)
    query = json.loads(scope)
    requested = {k: v for k, v in query.items() if k != "cursor"}
    recorded = {k: v for k, v in meta["request_scope"].items() if k != "cursor"}
    if (
        meta["receipt_sha256"] != digest
        or stamp(meta["received_at"]) != stamp(at)
        or recorded != requested
        or meta["id"] != identity
    ):
        raise ValueError("receipt identity")
    page = parse_page(body, at, venues=set(query["bookmakerID"].split(",")))
    event = next((e for e in page.events if e["event_id"] == event_id), None)
    if not event or page.receipt_sha256 != digest:
        raise ValueError("receipt member")
    quotes = []
    for q in page.quotes:
        if (
            q["event_id"] != event_id
            or q["venue"] not in current_pregame.BEST_BOOKS
            or q["market"] != family
            or q["period"] != "game"
            or q.get("partition") == "three_way"
        ):
            continue
        try:
            strike = current_pregame.target(family, q["side"], q["line"])
        except BAD:
            continue
        if strike == line:
            quotes.append(_price(q))
    return dict(
        received_at=at,
        receipt=digest,
        event_id=event_id,
        teams=event["teams"],
        league=event["league"],
        starts_at=event["starts_at"],
        phase=event["phase"],
        status=event["status"],
        previous_start=event.get("previous_starts_at"),
        alternates=query.get("includeAltLines") is True,
        quotes=quotes,
    )


def _frames(root, members, traces, proof):
    """Account for a targeted rejection even when it never got SQL membership."""
    event = proof["event_id"]
    finished, cutoff = stamp(proof["finished"]), stamp(proof["cutoff"])
    contract = proof["contract"]
    family, side = contract["family"], contract["selected_side"]
    line = current_pregame.target(family, side, contract["signed_line"])
    seen = set()
    for trace in traces:
        if trace["response_at"] <= finished.timestamp():
            continue
        scope = json.loads(trace["query"])
        attempt = trace["reservation_id"]
        member = members.get(attempt)
        if not member:
            if event in scope.get("eventIDs", "").split(","):
                yield dict(
                    error="rejected",
                    received_at=datetime.fromtimestamp(
                        trace["response_at"], timezone.utc
                    ).isoformat(),
                )
            continue
        seen.add(attempt)
        at = stamp(member["received_at"]).isoformat()
        reason = _check(member, trace, scope, cutoff)
        if reason:
            yield dict(error=reason, received_at=at)
            continue
        frame = _read_page(
            root,
            trace["original_id"],
            member["receipt_sha256"],
            at,
            trace["query"],
            event,
            family,
            side,
            line,
        )
        yield dict(
            frame,
            attempt=attempt,
            parsed_at=datetime.fromtimestamp(
                trace["parsed_at"], timezone.utc
            ).isoformat(),
        )
    for attempt, member in members.items():
        if attempt not in seen and stamp(member["received_at"]) > finished:
            yield dict(
                error="unavailable",
                received_at=stamp(member["received_at"]).isoformat(),
            )


def collect(db, run_id, ids, at):
    proofs = {}
    if not ids:
        return proofs
    # The time index on each database bounds the window. Release SQLite before
    # doing any parsing. Missing or busy storage should cost only this comparison.
    root = original_receipts.directory().resolve()
    ledger = (root.parent / "sportsgameodds-ledger.sqlite3").as_uri() + "?mode=ro"
    windows = {}
    for fill in db.execute(FILL, (run_id, ids)).fetchall():
        try:
            proof = freeze(fill)
        except BAD:
            proofs[fill["id"]] = dict(error="invalid_terms")
            continue
        proofs[fill["id"]] = proof
        until = stamp(proof["cutoff"])
        if until > stamp(at) or not proof["same_schedule"]:
            continue
        if fill.get("closing_frames"):
            # A proof is never transferred to a different game or revised schedule.
            # Replay the entire exact-line sequence, including negative evidence.
            try:
                saved = json.loads(zlib.decompress(fill["closing_frames"]))
                if saved["entry"] != hashed(proof):
                    raise ValueError("closing proof identity changed")
                proof["frames"] = saved["frames"]
            except (*BAD, zlib.error):
                proof["error"] = "invalid_terms"
            continue
        key = proof["event_id"], until
        try:
            if key not in windows:
                start = until - 2 * AGE
                records = db.execute(MEMBERS, (start, until, key[0])).fetchall()
                with closing(sqlite3.connect(ledger, uri=True, timeout=0)) as conn:
                    conn.row_factory = sqlite3.Row
                    traces = conn.execute(
                        TRACE, (start.timestamp(), until.timestamp())
                    ).fetchall()
                windows[key] = ({r["attempt_id"]: r for r in records}, traces)
            proof["frames"] = list(_frames(root, *windows[key], proof))
        except (*BAD, OSError, EOFError, sqlite3.Error):
            proof["error"] = "unavailable"
    return proofs
