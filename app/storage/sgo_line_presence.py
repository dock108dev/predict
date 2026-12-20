"""Main-line replacement and scoped omissions, separate from quote facts."""

from psycopg.types.json import Jsonb

GRACE_SECONDS = 15 * 60


def retire_superseded_mains(db, events):
    """A newer main replaces the prior main for that book and exact outcome.

    A moved main is affirmative evidence, unlike an omitted alternate. Retain
    historical quote bodies, but stop offering their old main-line prices. A
    later explicit alternate can restore the exact line through normal admission.
    Compare canonical source clocks so a delayed old page cannot resurrect it.
    The caller holds the source writer lock and owns the transaction.
    """
    if not events:
        return 0
    retired = db.execute(
        """WITH mains AS MATERIALIZED (
          SELECT q.id,q.event_id,q.bookmaker_id,q.facts->>'odd_id' odd_id,
            q.source_order,q.received_order,
            max(q.source_order) OVER w head_source,
            first_value(q.received_order) OVER
              (PARTITION BY q.event_id,q.bookmaker_id,q.facts->>'odd_id'
               ORDER BY q.source_order DESC,q.received_order DESC,q.id) head_received
          FROM sgo_quote_revision q WHERE q.is_current AND q.event_id=ANY(%s)
            AND q.facts->'alternate'='false'::jsonb AND q.source_order IS NOT NULL
          WINDOW w AS (PARTITION BY q.event_id,q.bookmaker_id,q.facts->>'odd_id')
        ) UPDATE sgo_line_presence p SET expired=true,
          missing_since=COALESCE(p.missing_since,m.head_received),
          scope_received=GREATEST(p.scope_received,m.head_received)
        FROM mains m WHERE p.quote_id=m.id AND NOT p.expired
          AND m.source_order<m.head_source AND m.received_order<=m.head_received
        RETURNING p.event_id""",
        (sorted(set(events)),),
    ).fetchall()
    for event in sorted({r['event_id'] for r in retired}):
        db.execute("SELECT pregame_enqueue('sportsgameodds',%s)", (event,))
    return len(retired)


def dashboard_main_replacements(db, incoming):
    """Retire an exact main only when an accepted, newer main replaces it."""
    if not incoming:
        return set()
    # A previously retired line can return as an explicitly available
    # alternate with the same provider price clock, or as a newer main.
    restored = db.execute(
        """UPDATE public.sgo_line_presence p SET superseded_at=NULL,superseding_source_order=NULL
        FROM jsonb_to_recordset(%s) i(id text,at numeric,revision text)
        JOIN public.sgo_quote_revision q ON q.id=i.id AND q.revision=i.revision AND q.is_current
        WHERE p.quote_id=q.id AND p.superseded_at<i.at
          AND i.at=COALESCE(q.checked_order,q.received_order)
          AND q.facts->'available'='true'::jsonb
          AND (q.facts->'alternate'='true'::jsonb OR q.source_order>p.superseding_source_order)
        RETURNING p.quote_id""",
        (Jsonb(incoming),),
    ).fetchall()
    retired = db.execute(
        """WITH mains AS MATERIALIZED (
          SELECT q.id,q.source_order,q.received_order,
            first_value(q.source_order) OVER w AS latest_source,
            first_value(q.received_order) OVER w AS latest_receipt
          FROM public.sgo_quote_revision q
          WHERE q.is_current AND q.event_id=ANY(%s) AND q.facts->'alternate'='false'::jsonb
            AND q.facts->'available'='true'::jsonb AND q.source_order IS NOT NULL
          WINDOW w AS (PARTITION BY q.event_id,q.bookmaker_id,q.facts->>'odd_id'
              ORDER BY q.source_order DESC,q.received_order DESC,q.id)
        ) UPDATE public.sgo_line_presence p
          SET superseded_at=m.latest_receipt,superseding_source_order=m.latest_source
        FROM mains m WHERE p.quote_id=m.id AND m.source_order<m.latest_source
          AND m.received_order<=m.latest_receipt
          AND (p.superseded_at IS NULL OR m.latest_source>p.superseding_source_order)
        RETURNING p.quote_id""",
        (sorted({r['event'] for r in incoming}),),
    ).fetchall()
    return {r['quote_id'] for r in (*restored, *retired)}


def observe(db, rows, *, include_alternates=False, events=(), received_at=None, dashboard_quote_ids=None):
    if not rows and not (include_alternates and events and received_at):
        return 0
    incoming = [
        dict(
            id=r["id"],
            event=r["event_id"],
            book=r["bookmaker_id"],
            odd=r["facts"]["odd_id"],
            at=r["received_order"],
            revision=r["revision"],
        )
        for r in rows
    ]
    # RETURNING includes only rows that advanced. The outer SELECT sees
    # the pre-statement image of the same quote, so one input decode serves
    # both the update and the list of expired rows actually restored.
    restored = db.execute(
        """WITH advanced AS (
          INSERT INTO sgo_line_presence(quote_id,event_id,bookmaker_id,odd_id,last_seen,scope_received)
          SELECT id,event,book,odd,at,at FROM jsonb_to_recordset(%s) i(id text,event text,book text,odd text,at numeric)
          ON CONFLICT(quote_id) DO UPDATE SET last_seen=excluded.last_seen,
            scope_received=excluded.scope_received,missing_since=NULL,expired=false
          WHERE excluded.last_seen>sgo_line_presence.scope_received
          RETURNING quote_id
        ) SELECT a.quote_id FROM advanced a CROSS JOIN LATERAL (
            SELECT 1 FROM sgo_line_presence p WHERE p.quote_id=a.quote_id AND p.expired LIMIT 1
          ) restored""",
        (Jsonb(incoming),),
    ).fetchall()
    scope_rows = []
    if include_alternates and events and received_at:
        from app.collection.sportsgameodds_transport import ODD_IDS
        from app.collection.sportsgameodds_worker import ALTERNATE_REFRESH_BOOKS
        from app.storage.store import exact_time

        by_scope = {}
        for r in incoming:
            by_scope.setdefault((r["event"], r["book"], r["odd"]), []).append(r["id"])
        for prior in db.execute(
            "SELECT DISTINCT event_id,bookmaker_id,odd_id FROM sgo_line_presence WHERE event_id=ANY(%s) AND bookmaker_id=ANY(%s) AND odd_id=ANY(%s)",
            (list(events), list(ALTERNATE_REFRESH_BOOKS), list(ODD_IDS)),
        ):
            key = (prior["event_id"], prior["bookmaker_id"], prior["odd_id"])
            scope_rows.append(
                dict(
                    event=key[0],
                    book=key[1],
                    odd=key[2],
                    at=str(exact_time(received_at)),
                    ids=by_scope.get(key, []),
                )
            )
    expired = []
    if include_alternates:
        expired = db.execute(
            """WITH scopes AS (
          SELECT event,book,odd,max(at) at,array_agg(id) ids FROM
          jsonb_to_recordset(%s) i(id text,event text,book text,odd text,at numeric)
          GROUP BY event,book,odd
          UNION ALL SELECT event,book,odd,at,ids FROM jsonb_to_recordset(%s)
          s(event text,book text,odd text,at numeric,ids text[])
        ) UPDATE sgo_line_presence p SET
          missing_since=COALESCE(p.missing_since,s.at),scope_received=s.at,
          expired=(s.at-COALESCE(p.missing_since,s.at)>=%s)
        FROM scopes s WHERE (p.event_id,p.bookmaker_id,p.odd_id)=(s.event,s.book,s.odd)
          AND NOT(p.quote_id=ANY(s.ids)) AND s.at>p.scope_received
        RETURNING p.quote_id,p.expired""",
            (Jsonb(incoming), Jsonb(scope_rows), GRACE_SECONDS),
        ).fetchall()
    changed = len(restored) + sum(r["expired"] for r in expired)
    if changed:
        for event in sorted({r["event"] for r in incoming} | set(events)):
            db.execute("SELECT pregame_enqueue('sportsgameodds',%s)", (event,))
    changed += retire_superseded_mains(db, {r['event'] for r in incoming} | set(events))
    replacements = dashboard_main_replacements(db, incoming)
    if dashboard_quote_ids is not None:
        dashboard_quote_ids.update(replacements)
    return changed + len(replacements)
