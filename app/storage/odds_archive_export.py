"""Export sealed UTC daily shards to a verified remote filesystem."""
import argparse
from datetime import date, timedelta, timezone
import gzip
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re
import signal
import shutil
import tempfile
from threading import Event
from time import monotonic

from .odds_archive import FEEDS, STAGING_MAX, digest
from .odds_archive_compaction import MAX_BYTES as COMPACT_MAX_BYTES, MAX_SHARDS as COMPACT_MAX_SHARDS, compact
from .odds_archive_shards import (
    GZIP_SUFFIX, SHARD_BYTES, SHARD_ROWS, ZSTD_SUFFIX, alternate_shard_path, read_raw_with_path,
)
from .store import connect, encoded

LOGGER = logging.getLogger(__name__)
LOCK = 120094
MAX_WAIT = timedelta(minutes=15)
CHECK_INTERVAL = 30
LAG_LIMIT_SECONDS = 1800
COMPACTION_STAGING_CEILING = STAGING_MAX // 4
MARKER = '.predict-archive-id'


def claim(db, *, feed=None, force=False):
    """Commit immutable membership before any filesystem operation."""
    with db.transaction():
        db.execute('SELECT pg_advisory_xact_lock(%s)', (LOCK,))
        existing = db.execute('''SELECT id,feed,receipt_day FROM odds_archive_batch
            WHERE (%s::text IS NULL OR feed=%s) ORDER BY claimed_at,id LIMIT 1''', (feed,feed)).fetchone()
        if existing:
            return existing
        group = db.execute('''SELECT feed,receipt_day FROM odds_archive_stage
            WHERE batch_id IS NULL AND (%s::text IS NULL OR feed=%s) GROUP BY feed,receipt_day
            HAVING %s OR min(received_at)<=clock_timestamp()-%s OR sum(bytes)>=%s OR count(*)>=%s
            ORDER BY receipt_day,min(received_at),feed LIMIT 1''',
            (feed, feed, force, MAX_WAIT, SHARD_BYTES, SHARD_ROWS)).fetchone()
        if not group:
            return None
        ids = [row['id'] for row in db.execute('''WITH ordered AS (
            SELECT id,bytes,row_number() OVER (ORDER BY (body->>3) COLLATE "C" NULLS FIRST,
                (body->>2),received_at,id) position
            FROM odds_archive_stage WHERE batch_id IS NULL AND feed=%s AND receipt_day=%s
        ), limited AS (
            SELECT id,position,sum(bytes) OVER (ORDER BY position) running
            FROM ordered WHERE position<=%s
        ) SELECT id FROM limited WHERE position=1 OR running<=%s ORDER BY id''',
            (group['feed'], group['receipt_day'], SHARD_ROWS, SHARD_BYTES)).fetchall()]
        batch_id = digest([group['feed'], group['receipt_day'].isoformat(), [bytes(i).hex() for i in ids]])
        db.execute('INSERT INTO odds_archive_batch(feed,receipt_day,id) VALUES (%s,%s,%s)',
                   (group['feed'], group['receipt_day'], batch_id))
        db.execute('UPDATE odds_archive_stage SET batch_id=%s WHERE id=ANY(%s)', (batch_id, ids))
        return dict(group, id=batch_id)


def load_batch(db, batch):
    rows = db.execute('''SELECT id,body FROM odds_archive_stage WHERE batch_id=%s
        ORDER BY (body->>3) COLLATE "C" NULLS FIRST,(body->>2),received_at,id''',
                      (batch['id'],)).fetchall()
    ids = [bytes(row['id']).hex() for row in rows]
    if not rows or digest([batch['feed'], batch['receipt_day'].isoformat(), sorted(ids)]) != batch['id']:
        raise ValueError('odds_archive_batch_membership_conflict')
    for identity, row in zip(ids, rows):
        if digest(row['body']) != identity:
            raise ValueError('odds_archive_change_hash_conflict')
    return b''.join(encoded([identity,*row['body']])+b'\n' for identity,row in zip(ids,rows))


def _sync_directory(path):
    descriptor = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class DirectoryArchive:
    """POSIX remote mount with no-replace writes and verified read-back."""

    def __init__(self, path, expected_identity):
        self.path = Path(path)
        self.expected_identity = expected_identity
        if not self.path.is_absolute() or not expected_identity or len(expected_identity) > 128:
            raise ValueError('odds_archive_mount_configuration_required')

    def verify_mount(self):
        with (self.path / MARKER).open(encoding='utf-8') as marker:
            if marker.read(130).strip() != self.expected_identity:
                raise ValueError('odds_archive_mount_identity_mismatch')

    def write(self, batch, raw):
        self.verify_mount()
        feed, day, identity = batch['feed'], batch['receipt_day'], batch['id']
        if feed not in FEEDS or type(day) is not date or not re.fullmatch(r'[0-9a-f]{64}', identity):
            raise ValueError('odds_archive_invalid_path')
        relative = Path('v1',feed,day.isoformat(),f'{identity}.jsonl.gz')
        target = self.path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        # Persist directory entries as well as the data file before ACK.
        for directory in reversed(tuple(target.parents)[:4]):
            _sync_directory(directory)
        if not target.exists() and not alternate_shard_path(target).exists():
            compressed = gzip.compress(raw, compresslevel=6, mtime=0)
            if shutil.disk_usage(self.path).free < len(compressed)+512*1024*1024:
                raise ValueError('odds_archive_destination_capacity')
            with tempfile.NamedTemporaryFile(prefix=f'.{identity}.', dir=target.parent) as temporary:
                temporary.write(compressed)
                temporary.flush()
                os.fsync(temporary.fileno())
                try:
                    os.link(temporary.name, target)
                except FileExistsError:
                    pass
                _sync_directory(target.parent)
        try:
            actual, verified, size = read_raw_with_path(target, max_bytes=len(raw))
        except ValueError as exc:
            raise ValueError('odds_archive_remote_content_conflict') from exc
        if verified != raw:
            raise ValueError('odds_archive_remote_content_conflict')
        self.verify_mount()
        return dict(path=actual.relative_to(self.path).as_posix(), bytes=size, sha256=sha256(raw).hexdigest())


def acknowledge(db, batch, receipt):
    """Clear only the exact verified membership; repeat ACK is harmless."""
    with db.transaction():
        db.execute('SELECT pg_advisory_xact_lock(%s)', (LOCK,))
        if not db.execute('SELECT 1 FROM odds_archive_batch WHERE id=%s', (batch['id'],)).fetchone():
            return False
        stem = f"v1/{batch['feed']}/{batch['receipt_day']}/{batch['id']}"
        expected_paths = (stem + GZIP_SUFFIX, stem + ZSTD_SUFFIX)
        raw = load_batch(db, batch)
        if (receipt.get('path') not in expected_paths or type(receipt.get('bytes')) is not int
                or receipt['bytes'] <= 0 or receipt.get('sha256') != sha256(raw).hexdigest()):
            raise ValueError('odds_archive_remote_receipt_conflict')
        db.execute('SELECT 1 FROM odds_archive_usage WHERE singleton FOR UPDATE')
        removed = db.execute('''WITH rows AS (
            DELETE FROM odds_archive_stage WHERE batch_id=%s RETURNING bytes
        ) SELECT count(*) count,coalesce(sum(bytes),0) bytes FROM rows''', (batch['id'],)).fetchone()
        db.execute('UPDATE odds_archive_usage SET staged_bytes=staged_bytes-%s WHERE singleton', (removed['bytes'],))
        db.execute('''UPDATE odds_archive_feed_status SET
            verified=verified+%s,verified_file_bytes=verified_file_bytes+%s,
            last_verified_at=clock_timestamp(),last_verified_file=%s WHERE feed=%s''',
            (removed['count'],receipt['bytes'],receipt['path'],batch['feed']))
        db.execute('DELETE FROM odds_archive_batch WHERE id=%s', (batch['id'],))
        return True


def expire_heads(db):
    return db.execute('''DELETE FROM odds_archive_head WHERE identity IN (
        SELECT identity FROM odds_archive_head WHERE expires_at<clock_timestamp()
        ORDER BY expires_at LIMIT 10000)''').rowcount


def status(db):
    # One snapshot across queue admission, acknowledgement and feed counters.
    # The received_at index serves the oldest row. Never read receipt bodies.
    rows = db.execute('''WITH queue AS MATERIALIZED (
        SELECT staged_bytes,received_at oldest,encode(id,'hex') oldest_id,
          extract(epoch FROM clock_timestamp()-received_at)::bigint oldest_age_seconds,
          (SELECT count(*) FROM odds_archive_batch) pending_batches
        FROM odds_archive_usage
        LEFT JOIN (SELECT received_at,id FROM odds_archive_stage
            ORDER BY received_at,id LIMIT 1) head ON true WHERE singleton
    ) SELECT queue.*, f.* FROM queue LEFT JOIN odds_archive_feed_status f ON true
      ORDER BY f.feed''').fetchall()
    fields = ('staged_bytes', 'oldest', 'oldest_id', 'oldest_age_seconds', 'pending_batches')
    feeds = [{k: v for k, v in row.items() if k not in fields} for row in rows if row['feed']]
    return dict({k: rows[0][k] for k in fields}, feeds=feeds)


def retention_status(db):
    """Public projection of durable queue facts. Never expose archive paths."""
    value = status(db)
    feeds = value['feeds']
    verified = sum(row['verified'] for row in feeds)
    gaps = [row for row in feeds if row['skipped']]
    staged = value['staged_bytes']
    age = value['oldest_age_seconds']
    if (staged and age is None) or (age is not None and age < 0):
        state = 'unknown'
    elif age is not None and age > MAX_WAIT.total_seconds() + CHECK_INTERVAL:
        state = 'delayed'
    elif verified or staged:
        state = 'retaining'
    else:
        state = 'awaiting_first_capture'

    def latest(field):
        at = max((row[field] for row in feeds if row.get(field)), default=None)
        return at.astimezone(timezone.utc).isoformat() if at else None

    # Progress on a different feed says nothing about recovery for a skipped feed.
    progress = sum(1 for row in gaps if row.get('last_gap_at') and row.get('last_verified_at')
                   and row['last_verified_at'] > row['last_gap_at'])
    return dict(
        state=state, staged_bytes=staged, max_bytes=STAGING_MAX, full=staged >= STAGING_MAX,
        oldest_age_seconds=age, oldest_id=value.get('oldest_id'), pending_batches=value.get('pending_batches'),
        lag_check_failed=None if state == 'unknown' else (age or 0) > LAG_LIMIT_SECONDS,
        verified_observations=verified, last_verified_at=latest('last_verified_at'),
        skipped_observations=sum(row['skipped'] for row in gaps) if feeds else None,
        last_gap_at=latest('last_gap_at') if all(row.get('last_gap_at') for row in gaps) else None,
        gap_feeds=len(gaps), gap_feeds_with_later_export=progress,
    )


def run(archive, stop, *, compaction_interval=0):
    next_compaction = monotonic() + compaction_interval
    while not stop.is_set():
        compaction_due = compaction_interval and monotonic() >= next_compaction
        staged_bytes = None
        try:
            with connect() as db:
                if not db.execute('SELECT pg_try_advisory_lock(%s) held', (LOCK,)).fetchone()['held']:
                    stop.wait(CHECK_INTERVAL)
                    continue
                archive.verify_mount()
                for feed in sorted(FEEDS):
                    try:
                        for _ in range(8):
                            if stop.is_set() or not (batch := claim(db, feed=feed)):
                                break
                            receipt = archive.write(batch, load_batch(db,batch))
                            acknowledge(db,batch,receipt)
                            LOGGER.info('Verified odds archive shard %s (%s bytes)', receipt['path'],receipt['bytes'])
                    except Exception:
                        LOGGER.exception('Odds archive delivery failed for %s; staged evidence retained', feed)
                if compaction_due:
                    staged_bytes = db.execute('SELECT staged_bytes FROM odds_archive_usage WHERE singleton').fetchone()['staged_bytes']
        except Exception:
            LOGGER.exception('Odds archive delivery failed; staged evidence retained')
        # Give normal exports priority as staging approaches the Monitor limit.
        if staged_bytes is not None and staged_bytes < COMPACTION_STAGING_CEILING and not stop.is_set():
            try:
                report = compact(archive)
                if report['compacted'] or report['errors']:
                    LOGGER.info('Odds archive compaction %s', json.dumps(report))
            except Exception:
                LOGGER.exception('Odds archive compaction failed')
            next_compaction = monotonic() + compaction_interval
        stop.wait(CHECK_INTERVAL)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--status', action='store_true')
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--flush', action='store_true', help='Verify and export currently staged rows once, without waiting for shard age')
    mode.add_argument('--compact', action='store_true', help='Inventory older shards for lossless recompression')
    mode.add_argument('--restore-gzip', action='store_true', help='Inventory zstd shards to restore for older readers')
    parser.add_argument('--apply', action='store_true', help='Apply the requested conversion after read-back verification')
    parser.add_argument('--max-shards', type=int, help=f'Maximum shards per manual batch (default {COMPACT_MAX_SHARDS})')
    parser.add_argument('--max-bytes', type=int, help=f'Maximum input bytes per manual batch (default {COMPACT_MAX_BYTES})')
    args = parser.parse_args()
    if (args.apply or args.max_shards is not None or args.max_bytes is not None) and not (args.compact or args.restore_gzip):
        parser.error('Select --compact or --restore-gzip to use conversion options.')
    if args.status:
        with connect() as db:
            print(json.dumps(status(db), default=str))
        return
    archive = DirectoryArchive(os.environ.get('PREDICT_ODDS_ARCHIVE_ROOT','/archive'),
                               os.environ.get('PREDICT_ODDS_ARCHIVE_ID'))
    if args.compact or args.restore_gzip:
        report = compact(archive, dry_run=not args.apply, restore_gzip=args.restore_gzip,
                         max_shards=COMPACT_MAX_SHARDS if args.max_shards is None else args.max_shards,
                         max_bytes=COMPACT_MAX_BYTES if args.max_bytes is None else args.max_bytes)
        print(json.dumps(report))
        return int(bool(report['errors']))
    if args.check:
        archive.verify_mount()
        with connect() as db:
            lag = status(db)['oldest_age_seconds'] or 0
        return int(lag > LAG_LIMIT_SECONDS)
    if args.flush:
        archive.verify_mount()
        with connect() as db:
            if not db.execute('SELECT pg_try_advisory_lock(%s) held', (LOCK,)).fetchone()['held']:
                raise ValueError('odds_archive_export_already_running')
            for feed in sorted(FEEDS):
                for _ in range(64):
                    batch = claim(db,feed=feed,force=True)
                    if not batch:
                        break
                    acknowledge(db,batch,archive.write(batch,load_batch(db,batch)))
            print(json.dumps(status(db),default=str))
        return
    logging.basicConfig(level=logging.INFO)
    stop = Event()
    for sig in (signal.SIGINT,signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    interval = int(os.environ.get('PREDICT_ODDS_ARCHIVE_COMPACT_INTERVAL_SECONDS', '0'))
    if interval < 0 or 0 < interval < CHECK_INTERVAL:
        parser.error(f'Use 0 to disable scheduling or an interval of at least {CHECK_INTERVAL} seconds.')
    run(archive, stop, compaction_interval=interval)


if __name__ == '__main__':
    raise SystemExit(main())
