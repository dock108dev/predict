"""Queue sportsbook changes and publish exact native reference dependencies."""

from datetime import timedelta
from time import monotonic

from psycopg.errors import DiskFull, LockNotAvailable, QueryCanceled, SerializationFailure
from psycopg.types.json import Jsonb

from app.collection.current_policy import source_paused
from app.comparison.pregame_reference import target
from app.comparison.sgo_reference import BEST_BOOKS
from app.comparison.snapshot_fee_outcome import VENUES
from .native_trading_views import VIEW_CAPACITY
from .pregame_clock import KICKOFF_TOLERANCE

REFERENCE_EVENT_LOCK = 901131
REFERENCE_BATCH = 18
RECONCILE_INTERVAL = 8


def queue_page(db, changes, *, received_at, receipt_sha256, paused=(), at=None, receipt_id=None):
    """Queue exact native revaluation atomically with its paid source receipt.

    Reference input revisions remain the source authority. The pending revision
    also invalidates a saved conservative comparison when a new reference book
    was absent from its old input list.
    """
    from .store import hashed, stamp

    targets = {}
    for item in changes:
        if not (item['material'] or item['kind'] == 'confirmed'):
            continue
        event = item['event_id']
        if item.get('family') is None or item.get('line') is None:
            targets[event] = None  # Lifecycle or identity change covers every line.
        elif targets.setdefault(event, set()) is not None:
            targets[event].add(item['family'] + ':' + item['line'])
    if not targets:
        return dict(affected=0, queued=0, published=0, expired=0)

    db.execute("""SELECT pg_advisory_xact_lock(%s,hashtext(event_id))
        FROM unnest(%s::text[]) WITH ORDINALITY AS e(event_id,pos) ORDER BY pos""",
        (REFERENCE_EVENT_LOCK, sorted(targets)))
    # Only exempt heads known to be unrelated at admission. A racing insert
    # must still prove its inputs. Carry outstanding work across changes
    # of line as well as successive confirmations of the same line.
    scope = {key: sorted(lines) if lines is not None else None for key, lines in targets.items()}
    result = db.execute(f"""WITH scope AS MATERIALIZED (
        SELECT t.key AS event_id,o.id,
            p.revision IS NOT NULL AND NOT (o.id=ANY(p.unaffected_ids))
              AND o.game_link->>'reference_delivery_revision' IS DISTINCT FROM p.revision AS outstanding,
            COALESCE((p.due_since->>o.id)::timestamptz,p.received_at) AS first_due,
            p.carried_receipts->o.id AS carried, p.received_at,p.receipt_id,p.receipt_sha256,
            COALESCE(t.value='null'::jsonb OR t.value ? (o.family||':'||({OFFER_LINE})),true) AS depends
        FROM jsonb_each(%s::jsonb) t
        LEFT JOIN public.native_trading_reference_pending p ON p.event_id=t.key
        LEFT JOIN public.native_trading_offer o ON o.active AND o.game_link->>'status'='matched'
            AND o.game_link->>'sgo_event_id'=t.key
    ), queued AS (
        INSERT INTO public.native_trading_reference_pending AS prior
            (event_id,revision,received_at,receipt_sha256,receipt_id,unaffected_ids,due_since,carried_receipts)
        SELECT event_id,%s,%s,%s,%s,
            COALESCE(array_agg(id ORDER BY id) FILTER (WHERE id IS NOT NULL AND NOT (outstanding OR depends)), '{{}}'),
            COALESCE(jsonb_object_agg(id,first_due) FILTER (WHERE id IS NOT NULL AND outstanding), '{{}}'),
            COALESCE(jsonb_object_agg(id,COALESCE(carried,jsonb_build_object(
                'received_at',received_at,'receipt_id',receipt_id,'receipt_sha256',receipt_sha256)))
                FILTER (WHERE id IS NOT NULL AND outstanding AND NOT depends), '{{}}')
        FROM scope GROUP BY event_id ORDER BY event_id
        ON CONFLICT(event_id) DO UPDATE SET revision=EXCLUDED.revision,
            received_at=EXCLUDED.received_at,receipt_sha256=EXCLUDED.receipt_sha256,
            receipt_id=EXCLUDED.receipt_id,after_offer_id='',completed=false,
            unaffected_ids=EXCLUDED.unaffected_ids,due_since=EXCLUDED.due_since,paused_venues='{{}}',
            carried_receipts=EXCLUDED.carried_receipts
        WHERE EXCLUDED.received_at>=prior.received_at AND EXCLUDED.revision<>prior.revision
        RETURNING event_id
    ) SELECT count(*) FILTER (WHERE id IS NOT NULL AND (outstanding OR depends)) AS affected,
        count(DISTINCT event_id) AS queued FROM scope JOIN queued USING(event_id)""",
        (Jsonb(scope), hashed([receipt_sha256, stamp(received_at).isoformat(), receipt_id]),
         stamp(received_at), receipt_sha256, receipt_id)).fetchone()
    return dict(result, published=0, expired=0)


def _finish_turn(db, trace, at, paused_venues, result):
    # The cursor is diagnostic. A concurrent exact write can already have
    # satisfied a head above it, while a skipped sibling below it is due.
    # Completion covers eligible venues. Park only residual paused venues
    # and reconsider them when persisted authority changes, even on restart.
    updated = db.execute('''UPDATE public.native_trading_reference_pending p SET after_offer_id=%s,
        (completed, paused_venues)=(
            SELECT COALESCE(bool_and(venue=ANY(paused)),true),
                   COALESCE(array_agg(venue ORDER BY venue) FILTER (WHERE venue=ANY(paused)), '{}')
            FROM (SELECT DISTINCT o.venue FROM public.native_trading_offer o
                WHERE o.active AND o.game_link->>'status'='matched'
                  AND o.game_link->>'sgo_event_id'=p.event_id AND o.starts_at>%s
                  AND NOT (o.id=ANY(p.unaffected_ids))
                  AND o.game_link->>'reference_delivery_revision' IS DISTINCT FROM p.revision) remaining
            CROSS JOIN (SELECT %s::text[] AS paused) controls)
        WHERE p.event_id=%s AND p.revision=%s RETURNING completed,paused_venues''',
        (trace['cursor_after'], at, paused_venues, trace['event_id'], trace['generation'])).fetchone()
    trace.update(completed=updated['completed'], paused_venues=updated.get('paused_venues', []))
    if result['published']:
        disposition = 'published'
    elif trace['paused_venues']:
        disposition = 'paused'
    else:
        disposition = 'current' if trace['heads'] else 'complete'
    return dict(result, completed=trace['completed'], reference_turn=dict(trace, disposition=disposition))


def drain_references(db, *, at, paused=(), rotation=None, foreground_only=False):
    """Publish a bounded turn. SQL owns progress, rotation is only a retry hint."""
    from app.collection.novig_experiment_depth import BOOK_FRESH_SECONDS
    from .native_trading import EXACT_MARKET_LOCK, publish
    from .store import stamp

    if source_paused('sportsgameodds', paused):
        return None
    rotation = {} if rotation is None else rotation
    selecting = monotonic()
    # Each changed event gets one priority turn interleaved with ordinary
    # work. SQL, not the wake-up hint, owns the latest generation.
    # A foreground probe may borrow one turn from earlier obligations.
    # A miss must leave the existing rotation completely intact.
    resume = None if foreground_only else rotation.get('resume')
    waiting = rotation.get('changed_events', ())
    preferred = () if resume else waiting
    priority, args = '', ()
    if resume:
        priority, args = '(event_id=%s),', (resume,)
    elif preferred:
        priority, args = 'array_position(%s::text[],event_id) NULLS LAST,', (list(preferred),)
    paused_venues = sorted(venue for venue in VENUES if source_paused(venue, paused))
    visible = rotation.get('visible_offers')
    material_due = not resume and rotation.get('material_due', False)
    if foreground_only and (not visible or material_due):
        return None
    recent_views = rotation.get('recent_views', ())
    fields, view_join, view_params = '', '', ()
    # Use the existing pending-row claim. Resolve exact foreground offer IDs
    # against SQL only when a priority turn is available. No generation, game
    # or valuation from a tab is trusted. Already-current heads cannot jump.
    if not resume and visible and not (material_due and preferred):
        fields = ', v.view_ids'
        view_join = ('' if foreground_only else 'LEFT ') + """JOIN (
            SELECT q.event_id AS view_event,array_agg(o.id) AS view_ids,min(h.pos) AS position
            FROM unnest(%s::text[]) WITH ORDINALITY AS h(id,pos)
            JOIN public.native_trading_offer o ON o.id=h.id
            JOIN public.native_trading_reference_pending q ON q.event_id=o.game_link->>'sgo_event_id'
            WHERE o.active AND o.game_link->>'status'='matched'
              AND o.starts_at>%s AND NOT (o.venue=ANY(%s))
              AND NOT (o.id=ANY(q.unaffected_ids))
              AND o.game_link->>'reference_delivery_revision' IS DISTINCT FROM q.revision
            GROUP BY q.event_id
        ) v ON v.view_event=p.event_id"""
        # Among visible games, try unserved views first, then the least
        # recently tried game. Two locked games must not alternate forever.
        priority = '(v.view_event IS NULL),array_position(%s::text[],v.view_event) NULLS FIRST,v.position,' + priority
        view_params = (list(visible), at, paused_venues)
        args = (list(recent_views), *args)
    foreground = ' OR v.view_event IS NOT NULL' if view_join else ''
    pending = db.execute(f'''SELECT p.event_id,p.revision,p.received_at,p.receipt_sha256,
            p.receipt_id,p.after_offer_id{fields} FROM public.native_trading_reference_pending p
        {view_join} WHERE NOT p.completed OR NOT (p.paused_venues <@ %s::text[]){foreground}
        ORDER BY {priority} (event_id<=%s),event_id LIMIT 1 FOR UPDATE OF p SKIP LOCKED''',
        (*view_params, paused_venues, *args, rotation.get('last_event', ''))).fetchone()
    # An independent first insert can commit its earlier snapshot after
    # the paid page and an empty drain have both committed. Exact writes
    # wake maintenance. Reconcile when idle and periodically during churn.
    # A foreground probe must never borrow a turn for an unrelated event.
    turns = rotation.get('since_reconcile', 0)
    if not foreground_only and (pending is None or turns >= RECONCILE_INTERVAL):
        rotation['since_reconcile'] = 0
        recovered = db.execute("""SELECT p.event_id,p.revision,p.received_at,p.receipt_sha256,
                p.receipt_id,p.after_offer_id FROM public.native_trading_reference_pending p
            WHERE p.completed AND EXISTS (
                SELECT FROM public.native_trading_offer o
                WHERE o.active AND o.venue='novig' AND o.game_link->>'status'='matched'
                  AND o.game_link->>'sgo_event_id'=p.event_id AND o.starts_at>%s
                  AND NOT (o.venue=ANY(%s)) AND NOT (o.id=ANY(p.unaffected_ids))
                  AND o.game_link->>'reference_delivery_revision' IS DISTINCT FROM p.revision)
            ORDER BY (p.event_id<=%s),p.event_id LIMIT 1 FOR UPDATE OF p SKIP LOCKED""",
            (at, paused_venues, rotation.get('last_recovered', ''))).fetchone()
        if recovered:
            rotation['last_recovered'] = recovered['event_id']
            pending = recovered
    elif not foreground_only:
        rotation['since_reconcile'] = turns + 1
    if pending is None:
        if not foreground_only:
            rotation.clear()
        return None
    if not foreground_only:
        rotation.pop('resume', None)
    if not resume:
        rotation.pop('material_due', None)
    rotation.pop('changed_events', None)
    event, revision = pending['event_id'], pending['revision']
    view_ids = pending.get('view_ids')
    jumped = bool(view_ids) or event in preferred
    if view_ids:
        prior = tuple(item for item in recent_views if item != event)
        rotation['recent_views'] = (*prior, event)[-VIEW_CAPACITY:]
        # Repeated demand, including a locked head, must yield to both the
        # ordinary rotation and the rest of a page's changed games.
        rotation['material_due'] = True
    # An ordinary turn may itself serve one of the waiting games. Retire
    # just that hint. If no preferred game was selectable, fall back to
    # the durable queue rather than carrying stale hints indefinitely.
    if waiting and (jumped or resume):
        rotation['changed_events'] = tuple(item for item in waiting if item != event)
    if jumped:
        rotation.setdefault('resume', event)
    else:
        rotation['last_event'] = event
    cursor = pending['after_offer_id']
    retry = rotation.setdefault('retry', {})
    if event in retry and retry[event][0] not in (None, revision):
        del retry[event]
    isolated = retry.get(event, (None, ''))[1]
    # After one refusal, try the oldest *other* head. Consecutive
    # refusals walk the ring so two blocked old heads cannot monopolize it.
    scan = bool(isolated and len(retry[event]) > 2 and retry[event][2])
    # Do not hold up a visible selection behind another market in the same
    # game. After a refusal retain the existing isolated sibling retry.
    view_filter, view_args = ('AND o.id=ANY(%s)', (view_ids,)) if view_ids and (foreground_only or not isolated) else ('', ())
    # The head carries the generation committed with its immutable snapshot.
    # A refresh above the cursor may already be current, and a blocked head
    # below it can still need work. Missing (pre-upgrade) stamps are due.
    # The indexed head's book_valid_until covers the lifecycle. The shorter
    # Production clock lives on the book. Only recently published Novig
    # mains could still have that deadline, so leave other books compressed.
    recent = stamp(at) - timedelta(seconds=BOOK_FRESH_SECONDS)
    # Preserve first-due order through supersession. Read only the newest
    # generation and use the deadline ordering within each arriving cohort.
    heads = db.execute(f'''WITH eligible AS (
            SELECT o.id,o.book,o.record,o.venue,o.line_role,o.published_at,o.book_valid_until,o.reference_valid_until,
                   p.carried_receipts->o.id AS carried,
                   COALESCE((p.due_since->>o.id)::timestamptz,p.received_at) due_at
            FROM public.native_trading_offer o
            JOIN public.native_trading_reference_pending p ON p.event_id=o.game_link->>'sgo_event_id'
            WHERE o.active AND o.game_link->>'status'='matched'
              AND p.event_id=%s AND o.starts_at>%s AND NOT (o.venue=ANY(%s))
              AND NOT (o.id=ANY(p.unaffected_ids))
              AND o.game_link->>'reference_delivery_revision' IS DISTINCT FROM p.revision
        )
        SELECT o.id,o.book,o.record,o.oldest_due_at,o.carried FROM
            (SELECT eligible.*, min(due_at) OVER () oldest_due_at FROM eligible) o
        WHERE true {view_filter}
        ORDER BY o.id=%s, CASE WHEN NOT %s THEN due_at END,
          CASE WHEN %s<>'' THEN (o.id<=%s)::integer ELSE 0 END,
          CASE WHEN %s<>'' THEN o.id END,
          CASE WHEN o.venue='novig' AND o.line_role='main' AND o.published_at>=%s AND o.book_valid_until>%s
              THEN CASE WHEN (o.book->>'valid_until')::timestamptz>%s AND o.book->>'reason' IS NULL
                  AND o.book#>'{{levels,0}}' IS NOT NULL THEN (o.book->>'valid_until')::timestamptz END
              END NULLS LAST,
          CASE WHEN o.line_role='main' AND o.book_valid_until>%s
              THEN o.book_valid_until END NULLS LAST,
          (o.book_valid_until>%s) DESC NULLS LAST,
          (o.reference_valid_until IS NOT NULL) DESC, (o.venue='novig') DESC,
          (o.line_role='main') DESC, o.id LIMIT %s''',
        (event, at, paused_venues, *view_args, isolated, scan, isolated, isolated, isolated, recent, at, at, at, at,
         1 if isolated else REFERENCE_BATCH)).fetchall()
    received = stamp(pending['received_at'])
    oldest = stamp(heads[0].get('oldest_due_at', received)) if heads else None
    trace = dict(event_id=event, generation=revision, receipt_id=pending['receipt_id'],
                 received_at=stamp(pending['received_at']).isoformat(), started_at=stamp(at).isoformat(),
                 material_priority=bool(event in preferred and not view_ids), visible_priority=bool(view_ids),
                 foreground_advance=foreground_only,
                 visible_count=sum(row['id'] in (visible or ()) for row in heads),
                 oldest_due_at=oldest.isoformat() if oldest else None,
                 queue_age_ms=round((stamp(at)-oldest).total_seconds()*1000, 3) if oldest else None,
                 generation_age_ms=round((stamp(at)-received).total_seconds()*1000, 3),
                 selection_ms=round((monotonic()-selecting)*1000, 3),
                 cursor_before=cursor, cursor_after=cursor, heads=[row['id'] for row in heads])
    if not heads:
        retry.pop(event, None)
        return _finish_turn(db, trace, at, paused_venues, dict(published=0))
    trigger = dict(received_at=trace['received_at'], receipt_sha256=pending['receipt_sha256'],
                   receipt_id=pending['receipt_id'])
    delivery = {row['id']: row.get('carried') or trigger for row in heads}
    reason = None
    try:
        with db.transaction():
            # Do not wait on an exact REST writer while holding source maintenance.
            markets = {(b['event_id'], b['market_id']): row['id'] for row in heads
                       if (b := row['book']).get('venue') == 'novig' and b.get('event_id') and b.get('market_id')}
            ordered = sorted(markets.items())
            if ordered:
                # A failed probe rolls back every lock in this savepoint.
                # Keep the first blocked head as the isolated retry cursor.
                locks = db.execute('''SELECT pos,hashtext(market) AS key,
                    pg_try_advisory_xact_lock(%s,hashtext(market)) AS held
                    FROM unnest(%s::text[]) WITH ORDINALITY AS m(market,pos) ORDER BY pos''',
                    (EXACT_MARKET_LOCK, [native+'|'+market for (native, market), _ in ordered]))
                if lock := next((item for item in locks if not item['held']), None):
                    head = ordered[lock['pos'] - 1][1]
                    trace.update(blocked_head=head, lock_class=EXACT_MARKET_LOCK, lock_key=lock['key'])
                    holder = db.execute("""SELECT l.pid,a.application_name,
                        CASE WHEN a.query ILIKE 'INSERT %%' THEN 'insert'
                             WHEN a.query ILIKE 'UPDATE %%' THEN 'update'
                             WHEN a.query ILIKE 'SELECT %%' THEN 'select' END AS operation
                        FROM pg_locks l LEFT JOIN pg_stat_activity a ON a.pid=l.pid
                        WHERE l.locktype='advisory' AND l.granted AND l.objsubid=2
                          AND l.database=(SELECT oid FROM pg_database WHERE datname=current_database())
                          AND l.classid::bigint=%s AND l.objid::bigint=%s LIMIT 1""",
                        (EXACT_MARKET_LOCK, lock['key'] & 0xffffffff)).fetchone()
                    if holder:
                        trace['holder'] = dict(holder)
                    raise NativePublicationDeferred('native_market_busy')
            result = publish(db, {row['id']: dict(row['book'], _record=row['record']) for row in heads},
                             at=at, reference_only=True, sgo_delivery=delivery)
            if result['state'] == 'deferred':
                raise NativePublicationDeferred(result['reason'])
    except NativePublicationDeferred as error:
        reason = str(error)
    except DiskFull:
        reason = 'native_snapshot_capacity'
    except (LockNotAvailable, QueryCanceled, SerializationFailure) as error:
        reason = 'native_reference_publication_busy'
        trace['sqlstate'] = error.sqlstate
    if reason:
        # Rotate to another event, then isolate one head beyond this failed
        # candidate. The SQL cursor remains unchanged until a real commit.
        if event not in retry and len(retry) >= 4096:
            retry.pop(next(iter(retry)))
        # Advisory locks belong to the market. A new receipt cannot clear
        # one, so preserve this skip hint across generations. Never retain
        # a book, price or witness from the failed generation.
        retry[event] = (None if reason == 'native_market_busy' else revision,
                        trace.get('blocked_head', heads[0]['id']), bool(isolated))
        return dict(state='deferred', reason=reason, published=0,
                    reference_turn=dict(trace, disposition=reason))
    retry.pop(event, None)
    trace['cursor_after'] = max(cursor, *trace['heads'])
    return _finish_turn(db, trace, at, paused_venues, result)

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


def publish_page(db, changes, *, received_at, receipt_sha256, paused=(), at=None, receipt_id=None, identity_only=False,
                 after_offer_id=None, max_offers=None):
    """Calculate only affected exact heads and commit their witness with the page.

    An unchanged check advances the source witness. Close to the campaign
    window, a still-executable Novig main may also commit that witness with
    its existing book and deadline.
    """
    from .native_trading import publish
    from .store import stamp

    changes = [change for change in changes if change["material"] or change["kind"] == "confirmed"]
    if not changes:
        return dict(affected=0, published=0, expired=0)
    at = stamp(at or received_at)
    events = sorted({change["event_id"] for change in changes})
    material_events = sorted({change["event_id"] for change in changes if change["material"]})
    paused_venues = sorted(venue for venue in VENUES if source_paused(venue, paused))
    has_identity = any(change["family"] is None for change in changes)
    identity_candidates = """ OR EXISTS (
        SELECT 1 FROM source AS dependency WHERE dependency.event_id=e.native_event_id
          AND dependency.family IS NULL
          AND (abs(extract(epoch FROM o.starts_at-e.scheduled_start::timestamptz)) <= %s
               OR e.facts->'shared_provider_ids'->>(o.venue || '_event') IN
                    (o.native_event_id,o.record#>>'{event,occurrence_id}'))
    )""" if has_identity else ""
    timing_allowance = (KICKOFF_TOLERANCE.total_seconds(),) if has_identity else ()
    rows = db.execute(f"""WITH source AS MATERIALIZED (
        SELECT * FROM jsonb_to_recordset(%s) AS i(
            event_id text,family text,line text,input_id text,revision text,kind text,material boolean)
    ), candidates AS MATERIALIZED (
        SELECT o.id,o.game_link->>'sgo_event_id' event_id,o.family,{OFFER_LINE} line,
            (o.venue='novig' AND o.line_role='main' AND o.reference_valid_until>%s
             AND o.book->>'reason' IS NULL AND o.book#>'{{levels,0}}' IS NOT NULL
             AND (o.book->>'valid_until')::timestamptz>%s) confirmation_ready
        FROM public.native_trading_offer o
        WHERE o.active AND o.game_link->>'status'='matched'
          AND o.game_link->>'sgo_event_id'=ANY(%s)
          AND o.starts_at>%s AND NOT (o.venue=ANY(%s))
        UNION ALL
        SELECT o.id,e.native_event_id,o.family,{OFFER_LINE},false
        FROM public.current_event e
        JOIN public.native_trading_offer o ON o.league=e.competition
          AND (o.starts_at=e.scheduled_start::timestamptz {identity_candidates})
        WHERE e.provider='sportsgameodds' AND e.native_event_id=ANY(%s)
          AND o.active AND o.game_link->>'status' IS DISTINCT FROM 'matched'
          AND o.starts_at>%s AND NOT (o.venue=ANY(%s))
    ), affected AS (
        SELECT o.id,jsonb_object_agg(source.input_id,
            jsonb_build_object('revision',source.revision,'kind',source.kind)
            ORDER BY source.kind) inputs, bool_or(source.material) material
        FROM source JOIN candidates o ON o.event_id=source.event_id
            AND (source.family IS NULL OR (source.family=o.family AND source.line=o.line))
        WHERE source.material OR o.confirmation_ready
        GROUP BY o.id
    )
    SELECT o.id,a.inputs,a.material,o.book->>'lifecycle_valid_until' AS lifecycle_valid_until
    FROM affected a
    JOIN public.native_trading_offer o ON o.id=a.id ORDER BY o.id""",
        (Jsonb(changes), at, at, events, at, paused_venues, *timing_allowance,
         material_events, at, paused_venues)).fetchall()
    if not rows:
        return dict(affected=0, published=0, expired=0)
    if max_offers is not None:
        rows = [row for row in rows if row['id'] > (after_offer_id or '')][:max_offers]
        if not rows:
            return dict(affected=0, published=0, expired=0)
    # Revalue the recorded native price without renewing its receipt clocks.
    eligible = {row["id"]: row["inputs"] for row in rows
                if identity_only or not row["lifecycle_valid_until"] or stamp(row["lifecycle_valid_until"]) > at}
    expired = len(rows) - len(eligible)
    if not eligible:
        return dict(affected=len(rows), published=0, expired=expired)
    observed = stamp(received_at).isoformat()
    delivery = {cid: dict(received_at=observed, receipt_sha256=receipt_sha256, inputs=inputs)
                for cid, inputs in eligible.items()}
    if receipt_id is not None:
        for witness in delivery.values():
            witness['receipt_id'] = receipt_id
    observations = {row["id"]: dict(row["book"], _record=row["record"]) for row in db.execute(
        "SELECT id,book,record FROM public.native_trading_offer WHERE id=ANY(%s) ORDER BY id",
        (list(delivery),))}
    reason = None
    try:
        # The surrounding transaction owns accepted SGO facts. The savepoint
        # discards all native snapshot mutations if the batch fits only partly.
        with db.transaction():
            result = publish(db, observations, at=at, reference_only=True, sgo_delivery=delivery,
                             identity_only=identity_only)
            if result["state"] == "deferred":
                raise NativePublicationDeferred(result["reason"])
    except NativePublicationDeferred as error:
        reason = str(error)
    except DiskFull:
        reason = "native_snapshot_capacity"
    except (LockNotAvailable, QueryCanceled):
        reason = "native_reference_publication_busy"
    if reason:
        # The native price and immutable revision remain available while
        # valuation waits for another publication opportunity.
        material = [row["id"] for row in rows if row["material"] and row["id"] in delivery]
        if material:
            db.execute("""UPDATE public.native_trading_offer o
                SET game_link=o.game_link || jsonb_build_object('reference_publication_reason',%s::text),
                    net_ev=NULL
                WHERE o.id=ANY(%s) AND (o.net_ev IS NOT NULL
                  OR o.game_link->>'reference_publication_reason' IS DISTINCT FROM %s)""",
                (reason, material, reason))
        return dict(affected=len(rows), published=0, expired=expired, unavailable=len(material), reason=reason)
    result = dict(affected=len(rows), published=result["published"], expired=expired)
    if max_offers is not None and len(rows) == max_offers:
        result['last_offer_id'] = rows[-1]['id']
    return result


def queue_identity(db, event_id, *, kind, observed_at, revision):
    """Record material identity evidence in the transaction that accepted it."""
    db.execute("""INSERT INTO public.native_trading_identity_pending
        (event_id, kind, observed_at, revision) VALUES (%s,%s,%s,%s)
        ON CONFLICT (event_id,kind) DO UPDATE
        SET observed_at=EXCLUDED.observed_at, revision=EXCLUDED.revision, processed=ARRAY[]::text[],after_offer_id=''
        WHERE EXCLUDED.observed_at>=native_trading_identity_pending.observed_at
          AND EXCLUDED.revision<>native_trading_identity_pending.revision""",
        (event_id, kind, observed_at, revision))


def queue_schedule_change(db, event_id, previous, current, *, observed_at):
    from .store import hashed, stamp

    def identity(frame):
        context = frame.get("event_context") or {}
        start = frame.get("starts_at")
        return (stamp(start).isoformat() if start else None,
                *(context.get(key) for key in ("league", "teams", "game_number", "bookmaker_event_links")))

    signature = identity(current)
    if signature != identity(previous):
        queue_identity(db, event_id, kind="schedule_identity", observed_at=observed_at,
                       revision=hashed(signature))


def drain_identity(db, *, at, paused=(), check_policy=False):
    """Run a bounded retained-evidence turn under the native publication owner."""
    from app.collection.native_trading_identity import OCCURRENCE_POLICY_VERSION
    from app.normalization.college_registry import sgo_registry
    from app.normalization.pregame_team_reviews import REVIEWS
    from .native_trading import HORIZON
    from .store import hashed

    if source_paused("sportsgameodds", paused):
        return
    if check_policy:
        db.execute("DELETE FROM public.native_trading_identity_pending WHERE observed_at < %s",
                   (at - HORIZON,))
        policy = hashed([sgo_registry().fingerprint, REVIEWS, OCCURRENCE_POLICY_VERSION])
        installed = db.execute("""INSERT INTO public.native_trading_identity_policy VALUES(true,%s)
            ON CONFLICT(singleton) DO UPDATE SET revision=EXCLUDED.revision
            WHERE native_trading_identity_policy.revision<>EXCLUDED.revision
            RETURNING revision""", (policy,)).fetchone()
        if installed:
            # One pass over the current acquisition horizon per registry
            # revision. The ongoing owner drains one occurrence per turn.
            db.execute("""INSERT INTO public.native_trading_identity_pending
                (event_id,kind,observed_at,revision)
                SELECT native_event_id,'identity_policy',%s,%s FROM public.current_event
                WHERE provider='sportsgameodds' AND scheduled_start::timestamptz>%s
                    AND scheduled_start::timestamptz<=%s
                ON CONFLICT(event_id,kind) DO UPDATE
                SET revision=EXCLUDED.revision, observed_at=EXCLUDED.observed_at, processed=ARRAY[]::text[],after_offer_id=''""",
                (at, policy, at, at + HORIZON))
    enabled = sorted(venue for venue in VENUES if not source_paused(venue, paused))
    row = db.execute("""SELECT p.event_id
        FROM public.native_trading_identity_pending p
        LEFT JOIN current_event e ON e.provider='sportsgameodds' AND e.native_event_id=p.event_id
        WHERE p.observed_at<=%s AND NOT p.processed@>%s::text[]
        ORDER BY e.scheduled_start::timestamptz NULLS LAST,p.observed_at,p.event_id LIMIT 1
        FOR UPDATE OF p SKIP LOCKED""", (at, enabled)).fetchone()
    if not row:
        return
    event = row["event_id"]
    changes = db.execute("""SELECT kind,revision,observed_at,processed,after_offer_id
        FROM public.native_trading_identity_pending
        WHERE event_id=%s AND observed_at<=%s AND NOT processed@>%s::text[]
        ORDER BY kind FOR UPDATE SKIP LOCKED""", (event, at, enabled)).fetchall()
    if not changes:
        return
    observed = max(item["observed_at"] for item in changes)
    result = publish_page(db, [
        dict(event_id=event, family=None, line=None, input_id=event + ":" + item["kind"],
             revision=item["revision"], material=True, kind=item["kind"])
        for item in changes
    ], received_at=observed, receipt_sha256=hashed([event, [item["revision"] for item in changes]]),
        paused=paused, at=at, identity_only=True,
        after_offer_id=min(item['after_offer_id'] for item in changes), max_offers=24)
    if not result.get("reason"):
        for item in changes:
            if result.get('last_offer_id'):
                db.execute('''UPDATE public.native_trading_identity_pending SET after_offer_id=%s
                    WHERE event_id=%s AND kind=%s AND revision=%s''',
                    (result['last_offer_id'], event, item['kind'], item['revision']))
                continue
            completed = sorted(set(item["processed"]) | set(enabled))
            if set(completed) >= set(VENUES):
                db.execute("""DELETE FROM public.native_trading_identity_pending
                    WHERE event_id=%s AND kind=%s AND revision=%s""", (event, item["kind"], item["revision"]))
            else:
                db.execute("""UPDATE public.native_trading_identity_pending SET processed=%s,after_offer_id=''
                    WHERE event_id=%s AND kind=%s AND revision=%s""",
                    (completed, event, item["kind"], item["revision"]))
    return result
