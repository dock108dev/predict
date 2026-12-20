"""Retain main-line SGO prices from the latest accepted material receipt."""
import json
from collections import defaultdict

from psycopg.types.json import Jsonb

from app.comparison.reference_scope import REQUEST_BOOKS
from app.storage.odds_retention import sgo_pregame
from app.storage.store import exact_time, stamp


MAX_MEMBERS = len(REQUEST_BOOKS) * 6
MAX_RECORD_BYTES = 48 * 1024
MAX_EVENTS = 2048
MAX_TOTAL_BYTES = 16 * 1024 * 1024
MAX_PHYSICAL_BYTES = 48 * 1024 * 1024
SQL_RUNWAY_BYTES = 64 * 1024 * 1024
SIDES = {'moneyline': ('home', 'away'), 'spread': ('home', 'away'), 'total': ('over', 'under')}


def in_scope(facts):
    return (facts.get('venue') in REQUEST_BOOKS and facts.get('period') == 'game'
            and facts.get('side') in SIDES.get(facts.get('market'), ())
            and facts.get('alternate') is False and facts.get('partition') != 'three_way'
            and sgo_pregame(facts))


def available(facts):
    return facts.get('available') is True and facts.get('provider_available') is True and (
        facts.get('source_at') is not None and facts.get('price_american') is not None)


def changed(facts, previous):
    """A newly priced main or revised odds qualify. Clock-only repeats do not."""
    return in_scope(facts) and available(facts) and (
        not available(previous) or previous.get('alternate') is not False
        or facts['price_american'] != previous.get('price_american'))


def _head_members(db, event_ids, input_rows, received, digest):
    candidates = {row['id']: row for row in input_rows if row['event_id'] in event_ids
                  and available(row['facts']) and in_scope(row['facts'])}
    if not candidates:
        return []
    # Keep work proportional to this receipt's exact events. PostgreSQL can
    # otherwise turn an older-main anti-join into a scan of unrelated history.
    # The owning transaction has validated identities and revision hashes.
    # Reuse a matching input's facts, preserving both original receipt fields
    # omitted from that hash. A different revision must use its stored body.
    revisions = {key: row['revision'] for key, row in candidates.items()}
    rows = db.execute('''WITH frames AS MATERIALIZED (
        SELECT event_id,facts->>'starts_at' AS starts_at,facts->'event_context' AS event_context
        FROM public.current_sgo_event_frame
        WHERE event_id=ANY(%s) AND received_order=%s AND facts->>'receipt_sha256'=%s
    ), heads AS MATERIALIZED (
        SELECT f.event_id,q.* FROM frames f CROSS JOIN LATERAL (
            SELECT id,revision,facts,bookmaker_id,source_order,checked_order,checked_receipt_sha256,
                   max(source_order) OVER (PARTITION BY bookmaker_id,facts->>'odd_id') AS newest_main
            FROM public.sgo_quote_revision q
            WHERE q.event_id=f.event_id AND q.is_current
              AND q.facts->'alternate'='false'::jsonb AND q.facts->>'starts_at'=f.starts_at
              AND q.source_order IS NOT NULL
            OFFSET 0
        ) q
    ) SELECT q.event_id,f.starts_at,f.event_context,q.id,q.revision,
        q.facts->>'received_at' price_at,q.facts->>'receipt_sha256' price_digest,
        CASE WHEN q.revision<>(%s::jsonb->>q.id) THEN q.facts END quote
      FROM heads q JOIN frames f USING(event_id)
      WHERE q.id=ANY(%s) AND q.checked_order=%s AND q.checked_receipt_sha256=%s
        AND q.source_order=q.newest_main
        AND q.source_order<=q.checked_order AND q.facts->'available'='true'::jsonb
        AND NOT EXISTS (SELECT 1 FROM public.sgo_line_presence p
                        WHERE p.quote_id=q.id AND p.superseded_at IS NOT NULL)
      ORDER BY event_id,q.bookmaker_id,q.facts->>'market',q.facts->>'side',q.id''',
      (sorted(event_ids), received, digest, Jsonb(revisions), list(candidates), received, digest)).fetchall()
    for row in rows:
        if row['quote'] is None:
            row['quote'] = dict(candidates[row['id']]['facts'], received_at=row['price_at'],
                                receipt_sha256=row['price_digest'])
    return rows


def _pack(rows, received_at, digest, changes):
    members, frames = defaultdict(list), {}
    for row in rows:
        event_id, quote = row['event_id'], row['quote']
        if event_id not in frames:
            frames[event_id] = (row if sgo_pregame(dict(starts_at=row['starts_at'], received_at=received_at,
                                                     event_context=row['event_context'])) else None)
        frame = frames[event_id]
        if not frame or not in_scope(quote) or not available(quote):
            continue
        if stamp(quote['starts_at']) != stamp(frame['starts_at']):
            continue
        members[event_id].append(dict(
            bookmaker_id=quote['venue'], family=quote['market'], side=quote['side'], line=quote['line'],
            price_american=quote['price_american'], odd_id=quote['odd_id'], quote_id=row['id'], revision=row['revision'],
            source_at=quote['source_at'], source_at_original=quote.get('source_at_original'),
            price_received_at=quote['received_at'], price_receipt_sha256=quote['receipt_sha256']))
    for event_id, prices in members.items():
        if not any((event_id, price['quote_id']) in changes for price in prices):
            continue
        size = len(json.dumps(prices, ensure_ascii=False).encode('utf-8'))
        slots = {(price['bookmaker_id'], price['family'], price['side']) for price in prices}
        if len(prices) > MAX_MEMBERS or len(slots) != len(prices) or size > MAX_RECORD_BYTES:
            continue
        frame = frames[event_id]
        context = frame['event_context']
        title = f"{context['teams']['away']['name']} at {context['teams']['home']['name']}"
        yield dict(event_id=event_id, league=context['league'], title=title,
                   starts_at=frame['starts_at'], received_at=received_at, receipt_sha256=digest,
                   members=prices, payload_bytes=size)


def _write(db, candidates, received_at):
    if not candidates:
        return dict(state='unchanged', saved=0)
    existing = {row['event_id']: row for row in db.execute('''SELECT event_id,received_at,payload_bytes
        FROM public.sgo_last_seen WHERE event_id=ANY(%s)''', ([row['event_id'] for row in candidates],)).fetchall()}
    totals = db.execute('SELECT count(*) AS events, COALESCE(sum(payload_bytes),0) AS bytes FROM public.sgo_last_seen').fetchone()
    events, used = totals['events'], totals['bytes']
    accepted, skipped = [], 0
    for row in sorted(candidates, key=lambda value: (value['event_id'] not in existing, value['event_id'])):
        prior = existing.get(row['event_id'])
        if prior and prior['received_at'] >= stamp(received_at):
            continue
        new_events = events + int(prior is None)
        new_bytes = used + row['payload_bytes'] - (prior['payload_bytes'] if prior else 0)
        if new_events > MAX_EVENTS or new_bytes > MAX_TOTAL_BYTES:
            skipped += 1
            continue
        accepted.append(row)
        events, used = new_events, new_bytes
    if not accepted:
        return dict(state='capacity' if skipped else 'unchanged', saved=0, skipped_capacity=skipped)
    saved = db.execute('''INSERT INTO public.sgo_last_seen AS current
        (event_id,league,title,starts_at,received_at,receipt_sha256,members)
        SELECT event_id,league,title,starts_at,received_at,receipt_sha256,members
        FROM jsonb_to_recordset(%s) AS incoming(event_id text,league text,title text,
              starts_at timestamptz,received_at timestamptz,receipt_sha256 text,members jsonb)
        ON CONFLICT(event_id) DO UPDATE SET league=excluded.league,title=excluded.title,
           starts_at=excluded.starts_at,received_at=excluded.received_at,
           receipt_sha256=excluded.receipt_sha256,members=excluded.members
        WHERE excluded.received_at>current.received_at''', (Jsonb(accepted),)).rowcount
    return dict(state='saved', saved=saved, skipped_capacity=skipped)


def _project(db, changes, input_rows, received_at, digest, at):
    from app.collection.current_storage_policy import SQL_BYTE_CAP, sql_usage
    from app.collection.mens_d1_jobs import _late_capture_due

    if _late_capture_due(db, stamp(at)):
        return dict(state='protected_checkpoint', saved=0)
    database_headroom = SQL_BYTE_CAP - SQL_RUNWAY_BYTES - sql_usage(db)
    if database_headroom <= 0:
        return dict(state='database_headroom', saved=0)
    relation_headroom = MAX_PHYSICAL_BYTES - db.execute(
        "SELECT pg_total_relation_size('public.sgo_last_seen') AS bytes").fetchone()['bytes']
    if relation_headroom <= 0:
        return dict(state='relation_capacity', saved=0)
    event_ids = {event_id for event_id, _ in changes}
    rows = _head_members(db, event_ids, input_rows, str(exact_time(received_at)), digest)
    candidates = list(_pack(rows, received_at, digest, changes))
    physical_allowance = 2 * sum(row['payload_bytes'] + 8192 for row in candidates)
    if physical_allowance > database_headroom:
        return dict(state='database_headroom', saved=0)
    if physical_allowance > relation_headroom:
        return dict(state='relation_capacity', saved=0)
    return _write(db, candidates, received_at)


def project(db, changes, input_rows, *, received_at, digest, at):
    """Retain the exact receipt under the caller's storage lock and savepoint."""

    with db.transaction():
        settings = db.execute("SELECT current_setting('statement_timeout') AS statement, "
                              "current_setting('lock_timeout') AS lock").fetchone()
        db.execute("SELECT set_config('statement_timeout','125ms',true),set_config('lock_timeout','25ms',true)")
        result = _project(db, changes, input_rows, received_at, digest, at)
        db.execute("SELECT set_config('statement_timeout',%s,true),set_config('lock_timeout',%s,true)",
                   (settings['statement'], settings['lock']))
        return result
