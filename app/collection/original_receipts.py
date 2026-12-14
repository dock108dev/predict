"""Bounded original SGO responses, outside the normalized SQL ingress contract.

No fetch/retry, eviction, credentials, request URLs or cursor values. A full store
records a gap instead of making a successful paid response fail admission.
"""
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from functools import lru_cache
import fcntl
import gzip
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import zlib
from zipfile import BadZipFile, ZIP_STORED, ZipFile

from .current_policy import ROOT
from .current_storage_policy import FREE_DISK_BYTE_FLOOR, disk_capacity
from .sportsgameodds_adapter import MAX_PAGE_BYTES, parse_page, project_event
from .sportsgameodds_transport import validate_params
from .sgo_capabilities import supported_odd

FORMAT = 'predict-original-response-1'
PARSER_VERSION = 'sgo-full-game-points-1'
# A storage allocation, not a coverage/completion target. No automatic deletion.
# Temporary recovery runway sized from the recorded 4,093-receipt busy day.
MAX_COMPRESSED_BYTES = 224 * 1024 * 1024
MAX_RECEIPTS = 32_768
MANIFEST_RUNWAY = 64 * 1024
# December campaign runway, separate from the ordinary archive allocation.
# The prior eight days averaged under 10 KiB per full-alt event and the
# physical page p99 was under 50 KiB. Leave room for 4,096 physical pages
# plus one worst-case transport response without reducing today's scope.
PROTECTED_MAX_COMPRESSED_BYTES = 256 * 1024 * 1024
PROTECTED_MAX_RECEIPTS = 4_096
# The extra space covers gzip framing and incompressible DEFLATE expansion.
PROTECTED_PAGE_RUNWAY = MAX_PAGE_BYTES + 64 * 1024
PROTECTED_DIRECTORY = 'protected-tminus10'
ARCHIVE_DIRECTORY = 'archive-v1'


def directory(root=None):
    return Path(root or ROOT / '.local/predict-odds/original-responses')


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def safe_scope(params):
    params = validate_params(params)
    return {key: sha256(value.encode()).hexdigest() if key == 'cursor' else value
            for key, value in params.items()}


def checkpoint_request_scope(metadata, params, batch, event_id):
    """Verify a logical one-event scope against its exact physical request."""
    physical = metadata['request_scope']
    if params.get('eventIDs') != event_id or params.get('cursor') or physical.get('cursor'):
        raise ValueError('retained_explicit_event_scope_unproven')
    if not batch:
        if physical != params:
            raise ValueError('retained_explicit_event_scope_unproven')
        return physical
    ids = physical.get('eventIDs', '').split(',')
    if (physical != batch.get('request_scope') or event_id not in ids or '' in ids
            or len(set(ids)) != len(ids) or batch.get('size') != len(ids)
            or physical.get('limit') != len(ids)
            or params != dict(physical, eventIDs=event_id, limit=1)):
        raise ValueError('retained_batch_event_scope_unproven')
    return physical


def checkpoint_page(body, metadata, params, batch, event_id, *, pull_id, attempt_id, venues=None):
    """Reparse the authenticated body and project the claimed member only."""
    checkpoint_request_scope(metadata, params, batch, event_id)
    parsed = parse_page(body, metadata['received_at'], venues=venues)
    if parsed.receipt_sha256 != metadata['receipt_sha256']:
        raise ValueError('retained_page_receipt_differs')
    returned = [event['event_id'] for event in parsed.events]
    if event_id not in returned or (batch and returned != batch.get('response_event_ids')):
        raise ValueError('retained_explicit_event_membership_unproven')
    if not batch and returned != [event_id]:
        raise ValueError('retained_explicit_event_membership_unproven')
    parsed = replace(parsed, attempt_id=attempt_id, received_at=metadata['received_at'],
                     physical_event_ids=tuple(returned) if batch else None)
    event = next(event for event in parsed.events if event['event_id'] == event_id)
    quotes = (quote for quote in parsed.quotes if quote['event_id'] == event_id)
    return project_event(parsed, event, quotes, pull_id=pull_id, request_scope=params)


def field_census(body, params):
    """Count received classes without claiming discarded fields were requested."""
    result = dict(requested_odd_ids=sorted(params['oddID'].split(',')),
                  other_markets='not_requested', received_supported_markets=0,
                  received_unsupported_markets=0, received_result_events=0,
                  classification='response_unparseable')
    try:
        value = json.loads(body)
        events = value.get('data') if isinstance(value, dict) else None
        if not isinstance(events, list):
            return result
        for event in events:
            if not isinstance(event, dict):
                continue
            if event.get('results'):
                result['received_result_events'] += 1
            odds = event.get('odds') or {}
            if isinstance(odds, dict):
                for odd in odds.values():
                    supported = supported_odd(odd)
                    result['received_supported_markets' if supported else
                           'received_unsupported_markets'] += 1
        result['classification'] = 'received_field_census'
    except (ValueError, UnicodeError, RecursionError):
        pass
    return result


@contextmanager
def writable(root, *, nonblocking=False):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (root / '.lock').open('a+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0))
        with sqlite3.connect(root / 'manifest.sqlite3', timeout=5) as db:
            db.row_factory = sqlite3.Row
            db.executescript('''
                CREATE TABLE IF NOT EXISTS receipt (
                    id TEXT PRIMARY KEY, sha256 TEXT NOT NULL, received_at TEXT NOT NULL,
                    metadata TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS receipt_body ON receipt(sha256);
                CREATE TABLE IF NOT EXISTS archived_original (
                    sha256 TEXT PRIMARY KEY, pack TEXT NOT NULL,
                    gzip_bytes INTEGER NOT NULL, receipt_count INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS gap (
                    reason TEXT PRIMARY KEY, count INTEGER NOT NULL,
                    first_at TEXT NOT NULL, last_at TEXT NOT NULL);
            ''')
            yield db


def readonly(root):
    path = root / 'manifest.sqlite3'
    if not path.is_file():
        return None
    db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    return db


def _record_gap(db, reason, received_at):
    db.execute('''INSERT INTO gap VALUES (?,1,?,?) ON CONFLICT(reason) DO UPDATE SET
                  count=count+1,last_at=excluded.last_at''', (reason, received_at, received_at))


def _compressed_usage(root):
    return sum(path.stat().st_size for path in root.glob('*.json.gz'))


def _archive_available(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='archived_original'").fetchone() is not None


def _hot_receipt_count(db, *, archived=True):
    count = db.execute('SELECT count(*) FROM receipt').fetchone()[0]
    return count - db.execute('SELECT COALESCE(sum(receipt_count),0) FROM archived_original').fetchone()[0] if archived else count


def _archived_original(db, digest):
    if _archive_available(db):
        return db.execute('SELECT pack,gzip_bytes FROM archived_original WHERE sha256=?', (digest,)).fetchone()
    return None


def _original_body(db, root, digest, *, verify_only=False):
    path = root / (digest + '.json.gz')
    try:
        return _verified(path, digest) if verify_only else _read_payload(path, digest)
    except FileNotFoundError:
        archived = _archived_original(db, digest)
        if not archived:
            raise
    pack = archived['pack']
    size = archived['gzip_bytes']
    if not re.fullmatch('[0-9a-f]{64}', pack) or not 0 < size <= PROTECTED_PAGE_RUNWAY:
        raise ValueError('original receipt archive identity')
    try:
        with ZipFile(root / ARCHIVE_DIRECTORY / (pack + '.zip')) as source:
            member = source.getinfo(digest)
            if member.compress_type != ZIP_STORED or member.file_size != size:
                raise ValueError('original receipt archive member size')
            return _read_payload(BytesIO(source.read(member)), digest)
    except (BadZipFile, KeyError) as error:
        raise ValueError('original receipt archive integrity') from error


def _protected_store_reason(error):
    code = getattr(error, 'sqlite_errorcode', 0) & 255
    if code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
        return 'protected_original_manifest_integrity'
    return 'protected_original_storage_unavailable'


def protected_capacity(*, root=None, append_bytes=0):
    """Check a full response in the protected lane before a paid dispatch.

    The collector already owns the request lock and durable account reservation
    by its final check. Ordinary capture never writes this manifest or payload
    namespace. Filesystem availability is rechecked when the bytes arrive.
    """
    root = directory(root) / PROTECTED_DIRECTORY
    result = dict(required_response_bytes=PROTECTED_PAGE_RUNWAY)
    try:
        disk = disk_capacity(root, append_bytes + PROTECTED_PAGE_RUNWAY + MANIFEST_RUNWAY)
        result.update(free_disk_bytes=disk['free_bytes'], required_disk_bytes=disk['required_bytes'])
        if not disk['available']:
            return dict(result, reason='protected_original_disk_floor')
        with writable(root) as db:
            count = _hot_receipt_count(db)
            used = _compressed_usage(root)
            result.update(available_entries=max(0, PROTECTED_MAX_RECEIPTS - count),
                          available_compressed_bytes=max(0, PROTECTED_MAX_COMPRESSED_BYTES - used))
            reason = ('protected_original_entry_capacity' if count >= PROTECTED_MAX_RECEIPTS else
                      'protected_original_byte_capacity' if used + PROTECTED_PAGE_RUNWAY > PROTECTED_MAX_COMPRESSED_BYTES else None)
    except (OSError, sqlite3.Error) as error:
        reason = _protected_store_reason(error)
    return dict(result, reason=reason)


def _capture_integrity_gap(db, root, unavailable, *, verify_only=False):
    try:
        _original_body(db, root, unavailable['receipt_sha256'], verify_only=verify_only)
    except (OSError, EOFError, ValueError):
        _record_gap(db, unavailable['reason'], unavailable['received_at'])
        return unavailable
    return None


def capture(params, response, *, root=None, max_bytes=None, max_receipts=None, protected=False):
    """Retain HTTP-200 bytes once; identical retries never duplicate payloads."""
    if max_bytes is None:
        max_bytes = PROTECTED_MAX_COMPRESSED_BYTES if protected else MAX_COMPRESSED_BYTES
    if max_receipts is None:
        max_receipts = PROTECTED_MAX_RECEIPTS if protected else MAX_RECEIPTS
    if type(max_bytes) is not int or max_bytes < 0 or type(max_receipts) is not int or max_receipts < 0:
        raise ValueError('nonnegative retention bounds required')
    scope = safe_scope(params)
    if response.status != 200:
        return dict(state='not_retained', reason='transport_does_not_retain_error_bodies')
    body = response.body
    if not isinstance(body, bytes) or len(body) > MAX_PAGE_BYTES:
        raise ValueError('bounded original bytes required')
    at = datetime.fromisoformat(response.received_at.replace('Z', '+00:00'))
    if at.utcoffset() is None:
        raise ValueError('receipt timezone required')
    digest = sha256(body).hexdigest()
    identity = sha256(encoded([digest, response.received_at, scope, PARSER_VERSION])).hexdigest()
    root = directory(root)
    if protected:
        root /= PROTECTED_DIRECTORY
    unavailable = dict(state='not_retained', reason='protected_original_storage_unavailable' if protected else
                       'original_receipt_storage_error',
                       receipt_sha256=digest, received_at=response.received_at)
    integrity = (dict(unavailable, reason='protected_original_payload_integrity') if protected else unavailable)
    try:
        if not disk_capacity(root, MANIFEST_RUNWAY)['available']:
            # Even diagnostic metadata must preserve the floor. This refusal
            # remains visible in the collector heartbeat/request trace.
            return dict(state='not_retained', reason='protected_original_disk_floor' if protected else 'disk_free_floor', receipt_sha256=digest,
                        received_at=response.received_at, manifest_written=False)
        with writable(root) as db:
            existing = db.execute('SELECT metadata FROM receipt WHERE id=?', (identity,)).fetchone()
            path = root / (digest + '.json.gz')
            if existing:
                prior = json.loads(existing['metadata'])
                if prior['state'] == 'retained':
                    return _capture_integrity_gap(db, root, integrity, verify_only=not protected) or prior
                return prior
            count = _hot_receipt_count(db)
            archived = _archived_original(db, digest)
            reason = ('protected_original_entry_capacity' if protected else 'receipt_count_cap') if count >= max_receipts and not archived else None
            if archived:
                gzip_bytes = archived['gzip_bytes']
            elif reason is None:
                payload = gzip.compress(body, compresslevel=6, mtime=0)
                gzip_bytes = len(payload)
                if not path.exists():
                    used = _compressed_usage(root)
                    if used + len(payload) > max_bytes:
                        reason = 'protected_original_byte_capacity' if protected else 'compressed_byte_cap'
                    elif shutil.disk_usage(root).free < FREE_DISK_BYTE_FLOOR + len(payload) + MANIFEST_RUNWAY:
                        reason = 'protected_original_disk_floor' if protected else 'disk_free_floor'
            metadata = dict(format=FORMAT, id=identity, provider='sportsgameodds',
                            receipt_sha256=digest, received_at=response.received_at,
                            parser_version=PARSER_VERSION, request_scope=scope,
                            cursor_is_hash='cursor' in scope, raw_bytes=len(body),
                            gzip_bytes=gzip_bytes if reason is None else None,
                            state='not_retained' if reason else 'retained', reason=reason,
                            fields=field_census(body, params), normalized_link=dict(receipt_sha256=digest),
                            admission='not_inferred_from_retention')
            if protected:
                metadata['retention_lane'] = 'protected_tminus10'
            if reason:
                _record_gap(db, reason, response.received_at)
            else:
                if archived:
                    gap = _capture_integrity_gap(db, root, integrity)
                    if gap is not None:
                        return gap
                elif not path.exists():
                    fd, temporary = tempfile.mkstemp(prefix='.receipt-', dir=root)
                    try:
                        with os.fdopen(fd, 'wb') as out:
                            out.write(payload)
                            out.flush()
                            os.fsync(out.fileno())
                        os.replace(temporary, path)
                        if protected:
                            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
                            try:
                                os.fsync(fd)
                            finally:
                                os.close(fd)
                            gap = _capture_integrity_gap(db, root, integrity)
                            if gap is not None:
                                return gap
                    finally:
                        if os.path.exists(temporary):
                            os.unlink(temporary)
                else:
                    # An interrupted write or damaged payload must never become
                    # a claimed reprocessing witness on retry.
                    gap = _capture_integrity_gap(db, root, integrity)
                    if gap is not None:
                        return gap
            if not reason or (not protected and count < max_receipts):
                db.execute('INSERT INTO receipt VALUES (?,?,?,?)',
                           (identity, digest, response.received_at, encoded(metadata).decode()))
                if archived:
                    db.execute('UPDATE archived_original SET receipt_count=receipt_count+1 WHERE sha256=?', (digest,))
            return metadata
    except (OSError, sqlite3.Error, EOFError, ValueError) as error:
        # Preserve paid accounting/admission, expose a retention failure. The
        # runtime heartbeat records this result even if its manifest is broken.
        return dict(unavailable, reason=_protected_store_reason(error)) if protected else unavailable


def _read_payload(path, digest):
    try:
        with gzip.open(path, 'rb') as stream:
            body = stream.read(MAX_PAGE_BYTES + 1)
    except zlib.error as exc:
        raise ValueError('original receipt integrity failure') from exc
    if len(body) > MAX_PAGE_BYTES or sha256(body).hexdigest() != digest:
        raise ValueError('original receipt integrity failure')
    return body


@lru_cache(maxsize=128)
def _verified_stat(path, digest, size, modified_ns):
    # Cache only verification facts, never response bodies. Immutable files
    # shared by many rows are decompressed once per observed file revision.
    _read_payload(Path(path), digest)
    return True


def _verified(path, digest):
    info = path.stat()
    return _verified_stat(str(path), digest, info.st_size, info.st_mtime_ns)


def _lookup(receipt_sha256, root):
    try:
        db = readonly(root)
    except (OSError, sqlite3.Error):
        return dict(state='unavailable', reason='original_receipt_manifest_unavailable', captures=[])
    if db is None:
        return dict(state='not_recorded', reason='original_response_retention_not_active_at_receipt', captures=[])
    try:
        rows = db.execute('SELECT metadata FROM receipt WHERE sha256=? ORDER BY received_at,id',
                          (receipt_sha256,)).fetchall()
        captures = [json.loads(row['metadata']) for row in rows]
        retained = [row for row in captures if row['state'] == 'retained']
        try:
            verified = retained and _original_body(db, root, receipt_sha256, verify_only=True)
        except FileNotFoundError:
            verified = False
        state = 'retained' if verified else 'not_retained' if captures else 'not_recorded'
        return dict(state=state, reason=None if state == 'retained' else
                    'retained_payload_missing' if retained else captures[-1]['reason'] if captures else
                    'original_response_not_recorded', captures=captures,
                    raw_bytes=retained[-1]['raw_bytes'] if retained else None,
                    gzip_bytes=retained[-1]['gzip_bytes'] if retained else None,
                    integrity='sha256_verified' if verified else 'not_established')
    except (OSError, sqlite3.Error, ValueError, EOFError):
        return dict(state='unavailable', reason='original_receipt_integrity_or_manifest_failure', captures=[])
    finally:
        db.close()


def lookup(receipt_sha256, *, root=None):
    if not isinstance(receipt_sha256, str) or not re.fullmatch('[0-9a-f]{64}', receipt_sha256):
        return dict(state='not_recorded', reason='receipt_hash_unavailable', captures=[])
    root = directory(root)
    ordinary = _lookup(receipt_sha256, root)
    protected_root = root / PROTECTED_DIRECTORY
    if not (protected_root / 'manifest.sqlite3').is_file():
        return ordinary
    protected = _lookup(receipt_sha256, protected_root)
    if protected['state'] == 'not_recorded':
        return ordinary
    if ordinary['state'] == 'retained' and protected['state'] == 'retained':
        captures = {row['id']: row for row in ordinary['captures'] + protected['captures']}
        protected['captures'] = sorted(captures.values(), key=lambda row: (row['received_at'], row['id']))
    return ordinary if protected['state'] != 'retained' and ordinary['state'] == 'retained' else protected


def receipts_for_event_clock(received_at, event_id, *, root=None):
    """Find exact single-event manifests for legacy attempts missing a receipt ID."""
    root = directory(root)
    matches = {}
    for archive in (root, root / PROTECTED_DIRECTORY):
        db = readonly(archive)
        if db is None:
            continue
        try:
            for row in db.execute('SELECT metadata FROM receipt WHERE received_at IN (?,?)',
                                  (received_at, received_at.replace('+00:00', 'Z'))):
                metadata = json.loads(row['metadata'])
                if metadata['request_scope'].get('eventIDs') == event_id:
                    matches[metadata['id']] = metadata
        finally:
            db.close()
    return sorted(matches.values(), key=lambda item: (item['received_at'], item['id']))


def _read(receipt_id, root):
    db = readonly(root)
    if db is None:
        raise KeyError('original receipt not recorded')
    try:
        row = db.execute('SELECT metadata FROM receipt WHERE id=?', (receipt_id,)).fetchone()
        if row is None:
            raise KeyError('original receipt not recorded')
        metadata = json.loads(row['metadata'])
        if metadata['state'] != 'retained':
            raise ValueError('original receipt not retained')
        return metadata, _original_body(db, root, metadata['receipt_sha256'])
    finally:
        db.close()


def read(receipt_id, *, root=None):
    root = directory(root)
    first_error = None
    for archive in (root / PROTECTED_DIRECTORY, root):
        try:
            return _read(receipt_id, archive)
        except KeyError:
            continue
        except (OSError, EOFError, ValueError, sqlite3.Error) as error:
            if first_error is None:
                first_error = error
    if first_error is not None:
        raise first_error
    raise KeyError('original receipt not recorded')


def read_by_digest(receipt_sha256, *, root=None):
    """Read a retained original by its verified response digest."""
    archive = lookup(receipt_sha256, root=root)
    if archive.get('state') != 'retained':
        return None
    capture = next(item for item in reversed(archive['captures']) if item['state'] == 'retained')
    try:
        metadata, body = read(capture['id'], root=root)
        if metadata['receipt_sha256'] == receipt_sha256:
            return body
    except (OSError, EOFError, ValueError, KeyError, sqlite3.Error):
        pass
    return None


def _status(root, *, byte_cap, receipt_cap):
    try:
        db = readonly(root)
    except (OSError, sqlite3.Error):
        return dict(state='unavailable', reason='original_receipt_manifest_unavailable')
    if db is None:
        return dict(state='not_started', captured_receipts=0, compressed_bytes=0, gaps=[],
                    compressed_byte_cap=byte_cap, receipt_cap=receipt_cap)
    try:
        row = db.execute('SELECT count(*) AS count,min(received_at) AS first_at,max(received_at) AS last_at FROM receipt').fetchone()
        return dict(state='bounded_capture', captured_receipts=row['count'], first_at=row['first_at'],
                    last_at=row['last_at'], compressed_bytes=_compressed_usage(root),
                    hot_receipts=_hot_receipt_count(db, archived=_archive_available(db)),
                    compressed_byte_cap=byte_cap, receipt_cap=receipt_cap,
                    gaps=[dict(row) for row in db.execute('SELECT * FROM gap ORDER BY reason')],
                    retention='no_automatic_eviction', complete_history=False,
                    observed_at=datetime.now(timezone.utc).isoformat())
    except (OSError, sqlite3.Error):
        return dict(state='unavailable', reason='original_receipt_manifest_unavailable')
    finally:
        db.close()


def status(*, root=None):
    root = directory(root)
    ordinary = _status(root, byte_cap=MAX_COMPRESSED_BYTES, receipt_cap=MAX_RECEIPTS)
    ordinary['protected_tminus10'] = _status(root / PROTECTED_DIRECTORY,
        byte_cap=PROTECTED_MAX_COMPRESSED_BYTES, receipt_cap=PROTECTED_MAX_RECEIPTS)
    return ordinary
