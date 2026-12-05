"""Read two pinned revisions and their current native authority in one snapshot."""

from app.comparison import dashboard_pair, fee_mode
from app.comparison.native_evidence import native_book
from . import native_trading
from .native_trading_dashboard import BOOK_CONFIRMATION_EXPIRED
from .native_trading_values import dashboard_execution_until
from .store import stamp


def read(db, identities, *, at, payout_target):
    keys = tuple(
        key["pull_id"].removeprefix("native:")
        for key in identities
        if key["pull_id"].startswith("native:")
    )
    saved = db.execute(
        "SELECT s.id,s.offer_id,s.payload,s.created_at,o.active,"
        + native_trading._dashboard_book_reason(at="%s")
        + " current_reason,"
        " o.book=s.payload->'book' AND o.record=s.payload->'record'"
        " AND o.canonical_game_id=s.payload#>>'{game_link,canonical_game_id}' exact_current_book, "
        + native_trading.GAME_CLOSED
        + " game_closed, "
        " source_event.scheduled_start IS NOT NULL AND source_event.scheduled_start::timestamptz"
        " IS DISTINCT FROM (s.payload#>>'{game_link,sgo_start}')::timestamptz schedule_changed"
        " FROM public.native_trading_snapshot s LEFT JOIN public.native_trading_offer o ON o.id=s.offer_id "
        + native_trading.SOURCE_EVENT
        + " WHERE s.id=ANY(%s)",
        (at, at, list(keys)),
    ).fetchall()
    snapshots = {row["id"]: row for row in saved}
    access = native_trading._coverage_access(db, sport=None)
    members = []
    for key in identities:
        identifier = key["pull_id"].removeprefix("native:")
        row = (
            snapshots.get(identifier) if key["pull_id"].startswith("native:") else None
        )
        member = dict(identity=key, saved=None, reason="exact_native_evidence_missing")
        members.append(member)
        if not key["pull_id"].startswith("native:"):
            member["reason"] = "single_quote_capture_has_no_pinned_native_book"
            continue
        if (
            not row
            or identifier != key["revision"]
            or row["offer_id"] != key["offer_id"]
            or row["payload"]["row"]["market_id"] != key["market_id"]
        ):
            continue
        payload = row["payload"]
        book = payload["book"]
        venue_access = access.get(book["venue"], {})
        league = book["contract"]["league"]
        evidence = native_book(book, at=at, known_at=(payload.get("book_evidence", {}).get("admitted_at")
                                                     or row["created_at"]))
        execution_until = dashboard_execution_until(book)
        valid_until = evidence["current_until"]
        if execution_until and (not valid_until or execution_until < stamp(valid_until)):
            valid_until = execution_until.isoformat()
        member.update(
            saved=payload,
            published_at=row["created_at"].isoformat(),
            reason=_reason(row, book, at, execution_until) or evidence["reason"],
            valid_until=valid_until,
            access=dict(
                status="unverified",
                collection=venue_access.get("collection"),
                gap=venue_access.get("leagues", {}).get(league)
                or venue_access.get("reason"),
            ),
        )
    return dashboard_pair.evaluate(
        members, at=at, payout_target=payout_target, fee_mode=fee_mode.read(db)
    )


def _reason(row, book, at, execution_until):
    if row["game_closed"] or stamp(book["contract"]["starts_at"]) <= at:
        return "native_game_started"
    if row["schedule_changed"]:
        return "native_schedule_changed"
    if row["created_at"] > at:
        return "book_not_yet_published"
    if book.get("reason"):
        return book["reason"]
    if row["active"] is False:
        return "native_offer_withdrawn"
    if row["current_reason"] == "native_book_gap":
        return "native_book_gap"
    if not row["exact_current_book"]:
        return "native_observation_superseded"
    if execution_until and execution_until <= at:
        return BOOK_CONFIRMATION_EXPIRED
    return None
