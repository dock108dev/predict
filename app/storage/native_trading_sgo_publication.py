"""Publish exact native reference dependencies inside SGO source admission."""

from psycopg.errors import DiskFull, LockNotAvailable, QueryCanceled
from psycopg.types.json import Jsonb

from app.collection.current_policy import source_paused
from app.comparison.pregame_reference import target
from app.comparison.sgo_reference import BEST_BOOKS
from app.comparison.snapshot_fee_outcome import VENUES

OFFER_LINE = """CASE WHEN o.family='moneyline' THEN ''
    WHEN o.family='spread' AND o.book#>>'{contract,selected_side}'='away'
        AND o.book#>>'{contract,signed_line}'<>'0'
    THEN CASE WHEN left(o.book#>>'{contract,signed_line}',1)='-'
        THEN substr(o.book#>>'{contract,signed_line}',2)
        ELSE '-' || (o.book#>>'{contract,signed_line}') END
    ELSE o.book#>>'{contract,signed_line}' END"""


def change(row, *, material, kind):
    """Route either sportsbook side to the existing paired valuation identity."""
    facts = row["facts"]
    if (row["bookmaker_id"] not in BEST_BOOKS or facts["period"] != "game"
            or facts.get("partition") == "three_way"):
        return None
    family = facts["market"]
    try:
        line = target(family, facts.get("canonical_side", facts["side"]), facts["line"])
    except (ArithmeticError, KeyError, TypeError, ValueError):
        return None
    return dict(event_id=row["event_id"], family=family, line="" if line is None else str(line),
                input_id=row["id"], revision=row["revision"], material=material, kind=kind)


def line_changes(db, ids):
    if not ids:
        return []
    rows = db.execute("""SELECT q.id,q.revision,q.event_id,q.bookmaker_id,q.facts,p.superseded_at
        FROM public.sgo_quote_revision q JOIN public.sgo_line_presence p ON p.quote_id=q.id
        WHERE q.is_current AND q.id=ANY(%s)""", (sorted(ids),))
    return [delivery for row in rows if (delivery := change(
        row, material=True, kind="line_replaced" if row["superseded_at"] is not None
        else "line_restored")) is not None]


class NativePublicationDeferred(Exception):
    """Abort an optional native write batch without rejecting sportsbook evidence."""


def publish_page(db, changes, *, received_at, receipt_sha256, paused=(), at=None):
    """Calculate only affected exact heads and commit their witness with the page.

    An unchanged exact check has already advanced the quote's receipt clock.
    Readers join that clock by exact input identity without copying the book.
    """
    from .native_trading import publish
    from .native_trading_values import dashboard_execution_until
    from .store import stamp

    changes = [change for change in changes if change["material"]]
    if not changes:
        return dict(affected=0, published=0, expired=0)
    at = stamp(at or received_at)
    events = sorted({change["event_id"] for change in changes})
    paused_venues = sorted(venue for venue in VENUES if source_paused(venue, paused))
    rows = db.execute(f"""WITH source AS MATERIALIZED (
        SELECT * FROM jsonb_to_recordset(%s) AS i(
            event_id text,family text,line text,input_id text,revision text,kind text)
    ), candidates AS MATERIALIZED (
        SELECT o.id,o.game_link->>'sgo_event_id' event_id,o.family,{OFFER_LINE} line
        FROM public.native_trading_offer o
        WHERE o.active AND o.game_link->>'status'='matched'
          AND o.game_link->>'sgo_event_id'=ANY(%s)
          AND o.starts_at>%s AND NOT (o.venue=ANY(%s))
        UNION ALL
        SELECT o.id,e.native_event_id,o.family,{OFFER_LINE}
        FROM public.current_event e
        JOIN public.native_trading_offer o ON o.league=e.competition
          AND o.starts_at=e.scheduled_start::timestamptz
        WHERE e.provider='sportsgameodds' AND e.native_event_id=ANY(%s)
          AND o.active AND o.game_link->>'status' IS DISTINCT FROM 'matched'
          AND o.starts_at>%s AND NOT (o.venue=ANY(%s))
    ), affected AS (
        SELECT o.id,jsonb_object_agg(source.input_id,
            jsonb_build_object('revision',source.revision,'kind',source.kind)
            ORDER BY source.kind) inputs
        FROM source JOIN candidates o ON o.event_id=source.event_id
            AND (source.family IS NULL OR (source.family=o.family AND source.line=o.line))
        GROUP BY o.id
    )
    SELECT o.id,a.inputs,o.book->>'venue' AS book_venue,
        o.book->>'valid_until' AS valid_until,
        o.book->>'lifecycle_valid_until' AS lifecycle_valid_until,
        o.book#>>'{{receipts,0,source}}' AS receipt_source
    FROM affected a
    JOIN public.native_trading_offer o ON o.id=a.id ORDER BY o.id""",
        (Jsonb(changes), events, at, paused_venues, events, at, paused_venues)).fetchall()
    if not rows:
        return dict(affected=0, published=0, expired=0)
    # A new sportsbook line cannot renew native depth or terms. It is still
    # accepted as source authority, immediately invalidating the old exact
    # reference in readers. The next executable native image uses this line.
    eligible = {}
    for row in rows:
        book = dict(venue=row["book_venue"], valid_until=row["valid_until"],
                    receipts=[dict(source=row["receipt_source"])])
        depth_until = dashboard_execution_until(book)
        terms_until = row["lifecycle_valid_until"]
        if (depth_until and depth_until <= at) or (terms_until and stamp(terms_until) <= at):
            continue
        eligible[row["id"]] = row["inputs"]
    expired = len(rows) - len(eligible)
    if not eligible:
        return dict(affected=len(rows), published=0, expired=expired)
    observed = stamp(received_at).isoformat()
    delivery = {cid: dict(received_at=observed, receipt_sha256=receipt_sha256, inputs=inputs)
                for cid, inputs in eligible.items()}
    observations = {row["id"]: dict(row["book"], _record=row["record"]) for row in db.execute(
        "SELECT id,book,record FROM public.native_trading_offer WHERE id=ANY(%s) ORDER BY id",
        (list(delivery),))}
    reason = None
    try:
        # The surrounding transaction owns accepted SGO facts. The savepoint
        # discards all native snapshot mutations if the batch fits only partly.
        with db.transaction():
            result = publish(db, observations, at=at, reference_only=True, sgo_delivery=delivery)
            if result["state"] == "deferred":
                raise NativePublicationDeferred(result["reason"])
    except NativePublicationDeferred as error:
        reason = str(error)
    except DiskFull:
        reason = "native_snapshot_capacity"
    except (LockNotAvailable, QueryCanceled):
        reason = "native_reference_publication_busy"
    if reason:
        # The native price and immutable revision remain available. A new
        # eligible book will restore valuation using the newest exact SGO facts.
        db.execute("""UPDATE public.native_trading_offer o
            SET game_link=o.game_link || jsonb_build_object('reference_publication_reason',%s::text),
                net_ev=NULL
            WHERE o.id=ANY(%s) AND (o.net_ev IS NOT NULL
              OR o.game_link->>'reference_publication_reason' IS DISTINCT FROM %s)""",
            (reason, list(observations), reason))
        return dict(affected=len(rows), published=0, expired=expired, unavailable=len(delivery), reason=reason)
    return dict(affected=len(rows), published=result["published"], expired=expired)
