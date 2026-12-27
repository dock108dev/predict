"""Back up closed v1 archive shards while preserving their decoded bytes."""

from bisect import bisect_left
from contextlib import closing
from datetime import date, datetime, timezone
import fcntl
import gzip
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import sqlite3
import stat


FEEDS = ("kalshi", "polymarket_us", "sportsgameodds")
SHARD = re.compile(r"([0-9a-f]{64})\.jsonl\.(?:gz|zst)")
MAX_RAW_BYTES = 32 * 1024 * 1024
MAX_COMPRESSED_BYTES = MAX_RAW_BYTES + 256 * 1024
SHARD_ROWS = 12000


def _digest(value):
    # Archive v1 hashes canonical JSON, independently of its on-disk codec.
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return sha256(raw.encode()).hexdigest()


def _closed_folders(root, today):
    folders = []
    for feed in FEEDS:
        directory = root / "v1" / feed
        if directory.is_symlink() or not directory.is_dir():
            continue
        for day in directory.iterdir():
            try:
                receipt_day = date.fromisoformat(day.name)
            except ValueError:
                continue
            if receipt_day.isoformat() == day.name and receipt_day < today and not day.is_symlink() and day.is_dir():
                folders.append((day.name, feed))
    return sorted(folders)


def _identities(directory):
    with os.scandir(directory) as entries:
        return sorted({match[1] for entry in entries if (match := SHARD.fullmatch(entry.name))})


def _candidates(root, folders, cursor):
    folder_index = bisect_left(folders, cursor[:2]) if cursor else 0
    after_cursor = folders[folder_index:]
    for day, feed in after_cursor:
        folder = (day, feed)
        for identity in _identities(root / "v1" / feed / day):
            if not cursor or (*folder, identity) > cursor:
                yield (*folder, identity)
    if cursor:
        # Closing a day does not prevent a delayed exporter from adding shards.
        for day, feed in folders[:folder_index + 1]:
            folder = (day, feed)
            if folder > cursor[:2]:
                break
            for identity in _identities(root / "v1" / feed / day):
                if (*folder, identity) <= cursor:
                    yield (*folder, identity)


def _read_shard(path, *, compressed_with_gzip):
    from compression import zstd

    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as source:
        details = os.fstat(source.fileno())
        if not stat.S_ISREG(details.st_mode) or details.st_size > MAX_COMPRESSED_BYTES:
            raise ValueError("invalid odds archive file")
        if compressed_with_gzip:
            with gzip.GzipFile(fileobj=source) as decoded:
                raw = decoded.read(MAX_RAW_BYTES + 1)
        else:
            compressed = source.read(MAX_COMPRESSED_BYTES + 1)
            if len(compressed) > MAX_COMPRESSED_BYTES:
                raise ValueError("odds archive compressed byte limit")
            declared_bytes = zstd.get_frame_info(compressed).decompressed_size
            if declared_bytes is None or declared_bytes > MAX_RAW_BYTES:
                raise ValueError("odds archive declared byte limit")
            decoder = zstd.ZstdDecompressor()
            raw = decoder.decompress(compressed, max_length=MAX_RAW_BYTES + 1)
            if not decoder.eof or decoder.unused_data or len(raw) != declared_bytes:
                raise ValueError("invalid odds archive zstd frame")
    if len(raw) > MAX_RAW_BYTES:
        raise ValueError("odds archive decoded byte limit")
    return raw


def _canonical_shard(root, day, feed, identity):
    from compression import zstd

    stem = root / "v1" / feed / day / identity
    # Both archive conversions install their verified replacement before
    # removing the old filename. Retry gzip after checking the zstd sibling.
    for suffix in (".jsonl.gz", ".jsonl.zst", ".jsonl.gz"):
        try:
            raw = _read_shard(stem.with_suffix(suffix), compressed_with_gzip=suffix == ".jsonl.gz")
            break
        except FileNotFoundError:
            continue
    else:
        raise FileNotFoundError("odds archive shard unavailable")
    validate_shard(raw, day, feed, identity)
    return zstd.compress(raw, level=6)


def validate_shard(raw, day, feed, identity):
    """Validate decoded v1 rows whether or not a new R2 encoding is needed."""
    ids = set()
    for index, line in enumerate(BytesIO(raw)):
        if index >= SHARD_ROWS:
            raise ValueError("odds archive row limit")
        row = json.loads(line)
        if (not isinstance(row, list) or len(row) != 9 or row[1] != 1
                or row[0] != _digest(row[1:]) or row[0] in ids):
            raise ValueError("odds archive row identity mismatch")
        received = datetime.fromisoformat(row[6])
        if received.utcoffset() is None or received.astimezone(timezone.utc).date().isoformat() != day:
            raise ValueError("odds archive receipt date mismatch")
        ids.add(row[0])
    if not ids or _digest([feed, day, sorted(ids)]) != identity:
        raise ValueError("odds archive shard identity mismatch")


def _save_cursor(db, cursor):
    db.execute(
        "INSERT INTO cursor VALUES(1, ?) ON CONFLICT(id) DO UPDATE SET path=excluded.path",
        ("/".join(cursor),),
    )


def _put_pending(db, storage, temp, report, max_bytes):
    pending = db.execute("SELECT key, sha256, payload FROM pending").fetchone()
    if pending is None:
        return True
    key, digest, payload = pending
    report["pending"] = True
    report["examined"] += 1
    if len(payload) > max_bytes:
        report["errors"].append({"key": key, "stage": "pending", "error": "upload byte limit"})
        return False
    if sha256(payload).hexdigest() != digest:
        report["errors"].append({"key": key, "stage": "pending", "error": "pending body integrity"})
        return False
    try:
        descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "wb") as output:
            output.write(payload)
        storage.put_verified(temp, key)
    except Exception as error:
        report["errors"].append({"key": key, "stage": "upload", "error": type(error).__name__})
        return False
    finally:
        temp.unlink(missing_ok=True)
    with db:
        db.execute("INSERT INTO verified VALUES(?, ?, ?, ?)", (key, digest, len(payload), datetime.now(timezone.utc).isoformat()))
        db.execute("DELETE FROM pending")
    report["pending"] = False
    report["uploaded"] += 1
    report["uploaded_bytes"] += len(payload)
    return True


def _upload(root, storage, ledger, now, max_files, max_bytes, report):
    temp = ledger.with_name(f".{ledger.name}.upload.zst")
    with closing(sqlite3.connect(ledger)) as db:
        db.executescript("""
            PRAGMA synchronous=FULL;
            CREATE TABLE IF NOT EXISTS verified (
                key TEXT PRIMARY KEY, sha256 TEXT NOT NULL, bytes INTEGER NOT NULL, verified_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS pending (
                id INTEGER PRIMARY KEY CHECK (id=1), key TEXT NOT NULL, sha256 TEXT NOT NULL, payload BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS cursor (id INTEGER PRIMARY KEY CHECK (id=1), path TEXT NOT NULL);
        """)
        if not _put_pending(db, storage, temp, report, max_bytes):
            return
        saved = db.execute("SELECT path FROM cursor").fetchone()
        cursor = tuple(saved[0].split("/")) if saved else None
        last = cursor
        folders = _closed_folders(root, now.date())
        for day, feed, identity in _candidates(root, folders, cursor):
            if report["examined"] >= max_files or report["scanned"] >= max_files * 64:
                break
            remaining = max_bytes - report["uploaded_bytes"]
            if remaining <= 0:
                break
            report["scanned"] += 1
            position = (day, feed, identity)
            key = f"routine/v1/{feed}/{day}/{identity}.jsonl.zst"
            if db.execute("SELECT 1 FROM verified WHERE key=?", (key,)).fetchone():
                last = position
                continue
            try:
                payload = _canonical_shard(root, day, feed, identity)
            except Exception as error:
                report["examined"] += 1
                report["errors"].append({"key": key, "stage": "archive", "error": type(error).__name__})
                last = position
                continue
            if len(payload) > max_bytes:
                report["examined"] += 1
                report["errors"].append({"key": key, "stage": "archive", "error": "upload byte limit"})
                last = position
                continue
            if len(payload) > remaining:
                break
            with db:
                db.execute("INSERT INTO pending VALUES(1, ?, ?, ?)", (key, sha256(payload).hexdigest(), payload))
                _save_cursor(db, position)
            last = position
            if not _put_pending(db, storage, temp, report, remaining):
                break
        if last and last != cursor:
            with db:
                _save_cursor(db, last)


def upload_odds(root: Path, storage, ledger: Path, *, now: datetime, max_files: int = 64,
                max_bytes: int = 32 * 1024 * 1024) -> dict:
    """Upload a bounded batch of closed-day shards with durable retry bytes."""
    if now.utcoffset() is None or any(type(value) is not int or value <= 0 for value in (max_files, max_bytes)):
        raise ValueError("odds archive backup requires an aware clock and positive batch limits")
    if not root.is_dir():
        raise FileNotFoundError("configured odds archive directory is unavailable")
    ledger.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    report = dict(scanned=0, examined=0, uploaded=0, uploaded_bytes=0, pending=False, errors=[])
    lock_path = ledger.with_name(f".{ledger.name}.lock")
    descriptor = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return dict(report, busy=True)
        os.close(os.open(ledger, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600))
        _upload(root, storage, ledger, now.astimezone(timezone.utc), max_files, max_bytes, report)
    return report
