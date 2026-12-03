"""Deliver committed SGO changes to the exact affected Dashboard offers."""

from psycopg.types.json import Jsonb

from app.comparison.pregame_reference import target
from app.comparison.sgo_reference import BEST_BOOKS
from .native_trading_values import PRIORITY_WINDOW

CHANNEL = "predict_native_sgo_work"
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


def enqueue(db, changes, *, received_at, receipt_sha256):
    if not changes:
        return 0
    events = sorted({change["event_id"] for change in changes})
    # Evaluate the signed line once per native offer. Otherwise each source
    # side at every alternate line can expand the same large book document.
    count = db.execute(f"""WITH source AS MATERIALIZED (
        SELECT *,jsonb_build_object('revision',revision,'kind',kind,
            'receipt_sha256',%s::text,'received_at',%s::timestamptz) witness
        FROM jsonb_to_recordset(%s) AS i(event_id text,family text,line text,
            input_id text,revision text,material boolean,kind text)
    ), offers AS MATERIALIZED (
        SELECT o.id,o.family,o.game_link->>'sgo_event_id' event_id,{OFFER_LINE} line
        FROM public.native_trading_offer o
        WHERE o.active AND o.game_link->>'status'='matched'
          AND o.game_link->>'sgo_event_id'=ANY(%s) AND o.starts_at>%s
    ), clock AS MATERIALIZED (SELECT clock_timestamp() at)
    INSERT INTO public.native_trading_sgo_work AS w
        (offer_id,first_enqueued_at,admitted_at,received_at,receipt_sha256,
         input_revisions,material_revisions,material)
    SELECT o.id,clock.at,clock.at,%s,%s,
        jsonb_object_agg(source.input_id,source.witness ORDER BY source.material,source.kind),
        COALESCE(jsonb_object_agg(source.input_id,source.witness ORDER BY source.kind)
                 FILTER (WHERE source.material),'{{}}'::jsonb),
        bool_or(source.material)
    FROM source JOIN offers o ON o.event_id=source.event_id
        AND (source.family IS NULL OR (source.family=o.family AND source.line=o.line))
    CROSS JOIN clock
    GROUP BY o.id,clock.at
    ORDER BY o.id
    ON CONFLICT (offer_id) DO UPDATE SET
        first_enqueued_at=CASE WHEN w.completed_at IS NULL THEN w.first_enqueued_at
                              ELSE excluded.first_enqueued_at END,
        admitted_at=excluded.admitted_at,received_at=excluded.received_at,
        receipt_sha256=excluded.receipt_sha256,
        input_revisions=CASE WHEN w.completed_at IS NULL THEN w.input_revisions || excluded.input_revisions
                             ELSE excluded.input_revisions END,
        material_revisions=CASE WHEN w.completed_at IS NULL THEN w.material_revisions || excluded.material_revisions
                                ELSE excluded.material_revisions END,
        material=excluded.material OR (w.completed_at IS NULL AND w.material),
        superseded=CASE WHEN w.completed_at IS NULL THEN w.superseded+1 ELSE 0 END,
        superseded_material=CASE WHEN w.completed_at IS NULL THEN w.superseded_material+(
            SELECT count(*) FROM jsonb_each(excluded.material_revisions) AS latest(id,witness)
            WHERE w.material_revisions ? latest.id
              AND (w.material_revisions->latest.id->>'revision',w.material_revisions->latest.id->>'kind')
              IS DISTINCT FROM (latest.witness->>'revision',latest.witness->>'kind'))
            ELSE 0 END,
        selected_at=NULL,completed_at=NULL,snapshot_id=NULL""",
        (receipt_sha256, received_at, Jsonb(changes), events, received_at, received_at, receipt_sha256)).rowcount
    if count:
        db.execute("SELECT pg_notify(%s,'')", (CHANNEL,))
    return count


def select(db, *, at, paused, limit):
    """Share each material turn between waiting and time-sensitive offers."""
    waiting = (limit + 1) // 2
    return db.execute("""WITH eligible AS MATERIALIZED (
        SELECT w.offer_id,w.material,w.first_enqueued_at,o.net_ev,
            (o.starts_at<=%(priority_until)s AND (o.net_ev>0 OR o.line_role='main')) IS TRUE urgent
        FROM public.native_trading_sgo_work w
        JOIN public.native_trading_offer o ON o.id=w.offer_id
        WHERE w.completed_at IS NULL AND o.active AND o.starts_at>%(at)s
            AND NOT (o.venue=ANY(%(paused)s))
    ), waiting AS MATERIALIZED (
        SELECT offer_id FROM eligible WHERE material
        ORDER BY first_enqueued_at,offer_id LIMIT %(waiting)s
    ), time_sensitive AS MATERIALIZED (
        SELECT offer_id FROM eligible WHERE material AND urgent
            AND NOT EXISTS (SELECT 1 FROM waiting WHERE waiting.offer_id=eligible.offer_id)
        ORDER BY (net_ev>0) DESC NULLS LAST,first_enqueued_at DESC,offer_id
        LIMIT %(time_sensitive)s
    )
    SELECT e.offer_id,e.material,
        CASE WHEN w.offer_id IS NOT NULL THEN 'waiting'
             WHEN u.offer_id IS NOT NULL THEN 'time_sensitive' ELSE 'remainder' END lane
    FROM eligible e
    LEFT JOIN waiting w USING (offer_id) LEFT JOIN time_sensitive u USING (offer_id)
    ORDER BY e.material DESC,(w.offer_id IS NOT NULL) DESC,(u.offer_id IS NOT NULL) DESC,
        e.first_enqueued_at,e.offer_id LIMIT %(limit)s""",
        dict(at=at, priority_until=at + PRIORITY_WINDOW, paused=sorted(paused),
             limit=limit, waiting=waiting, time_sensitive=limit - waiting)).fetchall()


def pending(db, *, at):
    return db.execute("""SELECT count(*) n,min(w.first_enqueued_at) oldest
        FROM public.native_trading_sgo_work w JOIN public.native_trading_offer o ON o.id=w.offer_id
        WHERE w.completed_at IS NULL AND o.active AND o.starts_at>%s""", (at,)).fetchone()


def material_pending(db, *, at, paused):
    return db.execute("""SELECT EXISTS (SELECT 1 FROM public.native_trading_sgo_work w
        JOIN public.native_trading_offer o ON o.id=w.offer_id
        WHERE w.completed_at IS NULL AND w.material AND o.active AND o.starts_at>%s
          AND NOT (o.venue=ANY(%s))) pending""", (at, sorted(paused))).fetchone()["pending"]


def observations(db, offer_ids, *, at, paused):
    """Read the latest admitted native image inside the publication transaction."""
    rows = db.execute("""SELECT o.id,o.book,o.record FROM public.native_trading_sgo_work w
        JOIN public.native_trading_offer o ON o.id=w.offer_id
        WHERE w.completed_at IS NULL AND o.active AND o.starts_at>%s AND NOT (o.venue=ANY(%s))
          AND o.id=ANY(%s) ORDER BY array_position(%s::text[],o.id)""",
        (at, sorted(paused), offer_ids, offer_ids))
    return {r["id"]: dict(r["book"], _record=r["record"]) for r in rows}


def acknowledge(db, offer_ids, *, selected_at):
    """Commit the revision witness with the exact offer revalued under the writer locks."""
    if not offer_ids:
        return
    db.execute("""UPDATE public.native_trading_sgo_work w
        SET selected_at=%s,completed_at=clock_timestamp(),snapshot_id=o.snapshot_id
        FROM public.native_trading_offer o
        WHERE w.offer_id=o.id AND w.completed_at IS NULL AND w.offer_id=ANY(%s)""",
        (selected_at, sorted(offer_ids)))


def prune(db, *, at):
    db.execute("""DELETE FROM public.native_trading_sgo_work w
        WHERE NOT EXISTS (SELECT 1 FROM public.native_trading_offer o
                          WHERE o.id=w.offer_id AND o.active AND o.starts_at>%s)""", (at,))
