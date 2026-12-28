"""Bounded receipt metadata written by the owning collection transactions."""

from datetime import timedelta
from functools import wraps
from collections import Counter

from psycopg import errors, sql
from psycopg.types.json import Jsonb

from app.collection.current_storage_policy import MIB, SQL_BYTE_CAP, sql_usage
from app.storage.store import encoded

# Installed Polymarket US traffic produced 2,796 stream messages in under
# three minutes. Rotate that high-volume evidence and the derived use index
# sooner, while other receipts and exact price snapshots have their own ages.
RETENTION = timedelta(hours=6)
STREAM_RETENTION = timedelta(minutes=10)
USE_RETENTION = timedelta(minutes=15)
# A Kalshi batch creates up to 100 item records. Polymarket polls
# cover one market each and need a full hour for freshness comparisons.
BOOK_MINUTES = {('kalshi', 'http_book_batch'): 20, ('polymarket_us', 'http_fallback'): 90}
# Allow simultaneous subscriptions and full Kalshi batches to share
# existing SQL space. The global database runway still gates every write.
CAP = 192 * MIB
TABLES = ('receipt_audit_native', 'receipt_audit_item', 'receipt_audit_use')
MAX_FACT_BYTES = 12 * 1024
MAX_ITEMS = 256


def gap(db, source, boundary, reason, count):
    if count:
        db.execute('''INSERT INTO public.receipt_audit_gap(source,boundary,reason,occurrences)
            VALUES(%s,%s,%s,%s) ON CONFLICT(source,boundary,reason) DO UPDATE
            SET last_at=transaction_timestamp(),occurrences=receipt_audit_gap.occurrences+excluded.occurrences''',
                   (source, boundary, reason, count))


def _has_room(db, estimated):
    # Leave available shared runway for the existing collection owners.
    # Postgres can reuse retired pages, but this margin also accounts for
    # indexes, TOAST and concurrent allocation between checks.
    physical = _physical_bytes(db)
    return physical + estimated < CAP and sql_usage(db) + estimated + CAP < SQL_BYTE_CAP


def _physical_bytes(db):
    return db.execute('''SELECT sum(pg_total_relation_size(('public.'||name)::regclass)) AS n
                            FROM unnest(%s::text[]) AS name''', (list(TABLES),)).fetchone()['n']


def optional_write(boundary, *, concurrent_errors=(), unavailable_errors=()):
    deferred = (errors.DiskFull, errors.QueryCanceled, errors.LockNotAvailable, *concurrent_errors, *unavailable_errors)

    def decorate(write):
        @wraps(write)
        def run(db, *args, **kwargs):
            try:
                with db.transaction():
                    return write(db, *args, **kwargs)
            except deferred as error:
                reason = 'concurrent_write' if isinstance(error, concurrent_errors) else 'write_unavailable'
                try:
                    with db.transaction():
                        gap(db, 'all', boundary, reason, 1)
                except deferred:
                    # No diagnostic may overturn the surrounding admission.
                    pass
                return False
        return run
    return decorate


@optional_write('items')
def record_items(db, receipt_id, items):
    if not items:
        return True
    source = receipt_id.split(':', 1)[0]
    bounded = []
    for item in items[:MAX_ITEMS]:
        if len(encoded(item.get('destinations', []))) > MAX_FACT_BYTES:
            continue
        bounded.append(dict(receipt_id=receipt_id, destinations=[]) | item)
    gap(db, source, 'items', 'item_bound', len(items) - len(bounded))
    if not bounded:
        return False
    if not _has_room(db, 3 * len(encoded(bounded))):
        gap(db, source, 'items', 'storage_capacity', len(bounded))
        return False
    _insert_items(db, bounded)
    return len(bounded) == len(items)


def _insert_items(db, rows):
    db.execute('''INSERT INTO public.receipt_audit_item
        (receipt_id,locator,game_id,disposition,reason,last_stage,destinations)
        SELECT receipt_id,locator,game_id,disposition,reason,last_stage,destinations FROM
        jsonb_to_recordset(%s) AS j(receipt_id text,locator text,game_id text,disposition text,
                                    reason text,last_stage text,destinations jsonb)
        ON CONFLICT (receipt_id,locator) DO NOTHING''', (Jsonb(rows),))


def record_native(db, receipts):
    rows, items, dropped = [], [], Counter()
    for row in receipts:
        facts = {key: value for key, value in row.items()
                 if key not in ('receipt_id', 'source', 'lane', 'received_at', 'digest', 'items')}
        if len(encoded(facts)) > MAX_FACT_BYTES:
            dropped[row['source']] += 1
            continue
        entry = {key: row.get(key) for key in ('receipt_id', 'source', 'lane', 'received_at', 'digest')}
        if minutes := BOOK_MINUTES.get((entry['source'], entry['lane'])):
            entry['book_minutes'] = minutes
        rows.append(entry | {'facts': facts})
        for item in row.get('items', ()):
            items.append(dict(receipt_id=row['receipt_id'], destinations=[]) | item)
    for source, count in dropped.items():
        gap(db, source, 'receipt', 'item_bound', count)
    if not rows:
        return
    if not _has_room(db, 3 * (len(encoded(rows)) + len(encoded(items)))):
        for source, count in Counter(row['source'] for row in rows).items():
            gap(db, source, 'receipt', 'storage_capacity', count)
        return
    db.execute('''INSERT INTO public.receipt_audit_native
        (receipt_id,source,lane,received_at,digest,facts,book_expires_at)
        SELECT receipt_id,source,lane,received_at,digest,facts,received_at + book_minutes * interval '1 minute'
        FROM jsonb_to_recordset(%s) AS j(receipt_id text,source text,lane text,received_at timestamptz,
                                       digest text,facts jsonb,book_minutes integer)
        ON CONFLICT(receipt_id) DO NOTHING''', (Jsonb(rows),))
    if items:
        _insert_items(db, items)
        # The stream can advance after the preceding diagnostic flush.
        # Only close an unresolved validation item. A concurrent publisher
        # can still supply its actual outcome, in either commit order.
        retired = [item for item in items if item.get('reason') in
                   ('stream_image_superseded', 'stream_subscription_ended')]
        if retired:
            db.execute('''UPDATE public.receipt_audit_item prior
                SET disposition=j.disposition,reason=j.reason,
                    game_id=j.game_id,destinations=j.destinations
                FROM jsonb_to_recordset(%s) AS j(receipt_id text,locator text,game_id text,
                    disposition text,reason text,destinations jsonb)
                WHERE prior.receipt_id=j.receipt_id AND prior.locator=j.locator
                  AND prior.last_stage='validation' AND prior.disposition='pending'
                  AND prior.reason='awaiting_book_use' ''', (Jsonb(retired),))


def inputs(book, reference, trigger=None, *, include_revision=False):
    """Read physical keys from the actual evidence embedded in a revision."""
    from app.comparison.native_observation import revision

    book_revision = revision(book) if book and include_revision else None
    for proof in book.get('receipts') or ():
        yield dict(kind='venue', source=book.get('venue'), receipt_id=proof.get('receipt_id'),
                   input_id=proof.get('book_id') or book.get('market_id'),
                   received_at=proof.get('received_at') or book.get('received_at'),
                   source_at=book.get('source_at'), input_revision=proof.get('revision') or book_revision,
                   digest=proof.get('sha256'))
    reference = reference or {}
    for price in reference.get('required_input_prices') or reference.get('prices') or ():
        acquisition = price.get('acquisition') or {}
        attempt = acquisition.get('attempt_id')
        yield dict(kind='reference', source='sportsgameodds',
                   receipt_id=f'sgo:{attempt}' if attempt else None, input_id=price.get('input_id'),
                   received_at=price.get('received_at') or acquisition.get('received_at'),
                   source_at=price.get('source_at'), input_revision=price.get('input_revision'),
                   digest=acquisition.get('receipt_sha256'))
    if trigger and trigger.get('receipt_id'):
        witness = dict(kind='reference_update', source='sportsgameodds', receipt_id=trigger['receipt_id'],
                       received_at=trigger.get('received_at'), digest=trigger.get('receipt_sha256'))
        if include_revision and trigger.get('inputs'):
            for input_id, change in sorted(trigger['inputs'].items()):
                yield dict(witness, input_id=input_id, input_revision=change.get('revision'),
                           disposition=change.get('kind'))
        else:
            yield witness


# Concurrent exact and reference writers can both hit the same capacity
# counter after taking their publication snapshots. Roll back only the
# optional audit write, never the accepted head or its queue progress.
@optional_write('publication', concurrent_errors=(errors.SerializationFailure,))
def record_publication(db, rows, outcomes):
    if not rows and not outcomes:
        return
    if not _has_room(db, 3 * (len(encoded(rows)) + len(encoded(outcomes)))):
        for source, count in Counter(row['source'] for row in [*rows, *outcomes]).items():
            gap(db, source, 'publication', 'storage_capacity', count)
        return
    if outcomes:
        # A stream frame can straddle a batch boundary. Resolve provisional
        # validation as before, then allow exactly the opposite side to join
        # the decision. Replays cannot replace either original outcome.
        db.execute('''INSERT INTO public.receipt_audit_item AS prior
            (receipt_id,locator,game_id,disposition,reason,last_stage,destinations)
            SELECT receipt_id,locator,game_id,disposition,reason,last_stage,destinations
            FROM jsonb_to_recordset(%s) AS j(receipt_id text,locator text,game_id text,disposition text,
                                        reason text,last_stage text,destinations jsonb)
            ON CONFLICT (receipt_id,locator) DO UPDATE SET
                (disposition,reason,last_stage,game_id,destinations) = (
                SELECT CASE WHEN provisional OR prior.disposition=excluded.disposition
                            THEN excluded.disposition ELSE 'mixed' END,
                       CASE WHEN provisional OR (prior.disposition=excluded.disposition AND
                            prior.reason IS NOT DISTINCT FROM excluded.reason)
                            THEN excluded.reason ELSE 'mixed_outcomes' END,
                       CASE WHEN NOT provisional AND prior.last_stage='publication'
                            THEN 'publication' ELSE excluded.last_stage END,
                       excluded.game_id,
                       CASE WHEN provisional THEN excluded.destinations
                            ELSE prior.destinations || excluded.destinations END
                FROM (SELECT prior.last_stage='validation' OR prior.disposition='pending' AS provisional) guard)
            WHERE prior.last_stage='validation' OR prior.disposition='pending'
               OR (starts_with(prior.receipt_id,'polymarket_us:') AND prior.game_id=excluded.game_id
                   AND prior.destinations->1 IS NULL AND excluded.destinations->1 IS NULL
                   AND (prior.destinations#>>'{0,side}',excluded.destinations#>>'{0,side}')
                       IN (('Long','Short'),('Short','Long'))
                   AND octet_length((prior.destinations || excluded.destinations)::text) <= 16384)
            ''', (Jsonb(outcomes),))
    db.execute('''INSERT INTO public.receipt_audit_use(revision,published_at,receipts)
        SELECT revision,published_at,receipts FROM jsonb_to_recordset(%s)
        AS j(revision text,published_at timestamptz,receipts text[]) ON CONFLICT(revision) DO NOTHING''',
        (Jsonb(rows),))


@optional_write('retention')
def prune(db, at):
    db.execute('''WITH expired AS (
        DELETE FROM public.receipt_audit_native WHERE receipt_id IN (
            SELECT receipt_id FROM public.receipt_audit_native
            WHERE (source='polymarket_us' AND lane='stream' AND received_at<%s)
               OR book_expires_at<%s
            ORDER BY received_at,receipt_id LIMIT 4096) RETURNING receipt_id
    ) DELETE FROM public.receipt_audit_item i USING expired e WHERE i.receipt_id=e.receipt_id''',
        (at-STREAM_RETENTION, at))
    for table, clock, keys, age in (
        ('receipt_audit_native', 'received_at', ('receipt_id',), RETENTION),
        ('receipt_audit_item', 'recorded_at', ('receipt_id', 'locator'), RETENTION),
        ('receipt_audit_use', 'published_at', ('revision',), USE_RETENTION),
    ):
        columns = sql.SQL(',').join(map(sql.Identifier, keys))
        db.execute(sql.SQL('''DELETE FROM public.{table} WHERE ({keys}) IN
            (SELECT {keys} FROM public.{table} WHERE {clock}<%s ORDER BY {clock} LIMIT 4096)''').format(
            table=sql.Identifier(table), keys=columns, clock=sql.Identifier(clock)), (at-age,))


def reclaim_empty(connector):
    """After pruning commits, return stranded heap and index space to the cap.

    Never upgrade a lock inside the publisher's repeatable-read snapshot.
    A receipt committed between that snapshot and the exclusive lock must
    be visible to the emptiness check. No lock waits or live-table rewrites.
    """
    from psycopg import Error
    from app.diagnostics import failure

    reclaimed = []
    try:
        with connector() as db:
            with db.transaction():
                db.execute("SET LOCAL lock_timeout = '10ms'")
                db.execute("SET LOCAL statement_timeout = '100ms'")
                if _physical_bytes(db) < CAP * 9 // 10:
                    return reclaimed
            for name in TABLES:
                table = sql.Identifier('public', name)
                try:
                    with db.transaction():
                        db.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
                        db.execute("SET LOCAL lock_timeout = '10ms'")
                        db.execute("SET LOCAL statement_timeout = '100ms'")
                        # Skip small relations and avoid exclusive locks on live data.
                        probe = sql.SQL('SELECT 1 FROM {} LIMIT 1').format(table)
                        if db.execute(probe).fetchone() or db.execute(
                                "SELECT pg_total_relation_size(%s::regclass) AS size",
                                ('public.' + name,)).fetchone()['size'] < 128 * 1024:
                            continue
                        db.execute(sql.SQL('LOCK TABLE {} IN ACCESS EXCLUSIVE MODE NOWAIT').format(table))
                        if db.execute(probe).fetchone():
                            continue
                        db.execute(sql.SQL('TRUNCATE TABLE {}').format(table))
                    reclaimed.append(name)
                except (errors.LockNotAvailable, errors.QueryCanceled):
                    continue
    except Error as error:
        failure(__name__, 'receipt_audit_reclaim', error)
    return reclaimed
