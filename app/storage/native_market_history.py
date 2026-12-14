"""Read exact retained venue observations for one native market selection."""

from .store import stamp


REVISION_LIMIT = 256


def read(connector, query):
    """Use the selected observation's cutoff and reject replaced occurrences."""
    with connector() as db, db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db.execute("SET LOCAL statement_timeout='3s'")
        anchor = db.execute(
            """
            SELECT created_at, payload#>>'{row,kickoff}' kickoff
            FROM public.native_trading_snapshot
            WHERE id=%s AND offer_id=%s AND payload#>>'{row,market_id}'=%s
            """,
            (query["revision"], query["offer_id"], query["market_id"]),
        ).fetchone()
        if not anchor or not anchor["kickoff"]:
            return None
        revisions = db.execute(
            """
            SELECT id, created_at, payload#>>'{row,kickoff}' kickoff,
                payload#>>'{row,market_id}' market_id,
                payload#>>'{row,posted,native_price_probability}' probability,
                payload#>>'{row,display,posted_odds}' odds,
                payload#>>'{row,times,source_at}' source_at,
                payload#>>'{row,times,received_at}' received_at,
                payload#>>'{book,reason}' book_reason
            FROM public.native_trading_snapshot
            WHERE offer_id=%s AND created_at<=%s
            ORDER BY created_at DESC LIMIT %s
            """,
            (query["offer_id"], anchor["created_at"], REVISION_LIMIT + 1),
        ).fetchall()

    # Valuation-only revisions can retain the same native price and price clock.
    # Prefer the newest qualifying revision and leave gaps between observations.
    points = {}
    for row in revisions[:REVISION_LIMIT]:
        clock = row["source_at"] or row["received_at"]
        if (
            row["kickoff"] != anchor["kickoff"]
            or row["market_id"] != query["market_id"]
            or row["created_at"] == anchor["created_at"]
            and row["id"] != query["revision"]
            or row["book_reason"]
            or not row["probability"]
            or not row["odds"]
            or not clock
        ):
            continue
        observed = stamp(clock)
        if observed > row["created_at"]:
            continue
        points.setdefault(
            (observed, row["probability"]),
            dict(
                revision=row["id"],
                observed_at=observed.isoformat(),
                clock_basis="venue" if row["source_at"] else "receipt",
                price_probability=row["probability"],
                posted_odds=row["odds"],
            ),
        )
    return dict(
        points=[point for _, point in sorted(points.items())],
        cutoff=anchor["created_at"].isoformat(),
        bounded=len(revisions) > REVISION_LIMIT,
        provider_requests=0,
    )
