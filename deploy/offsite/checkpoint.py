"""Capture one daily PostgreSQL snapshot and its independent collector evidence."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import date, datetime, timezone
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import stat
import subprocess
from time import monotonic, sleep
import zipfile

if __package__:
    from . import database, odds
    from .r2_storage import backup_parts
else:
    import database
    from r2_storage import backup_parts
    import odds


BUDGET = "coordinated-budget-bytes"
LEDGER = "state/predict-odds/sportsgameodds-ledger.sqlite3"
ORIGINALS = "state/predict-odds/original-responses"
MARKETS = "state/predict-odds/market-evidence-v1/"
REQUIRED = {
    LEDGER, f"{ORIGINALS}/manifest.sqlite3", f"{ORIGINALS}/protected-tminus10/manifest.sqlite3",
    "state/predict-odds/quota.json", "state/predict-odds/initialized",
    "state/predict-current-config.json", "state/predict-odds-account.json",
    "state/predict-odds-window.json",
}
TABLES = (
    "data_runtime", "data_runtime_command", "availability_run", "availability_observation",
    "availability_gap", "verified_paper_attempt", "paper_first_decision_grade",
    "ev_experiment_accounting", "execution_configuration", "execution_control",
    "execution_order_intent", "execution_order_event", "odds_archive_stage",
    "odds_archive_usage", "odds_archive_feed_status", "native_trading_offer",
    "market_evidence_archive", "schema_migration",
)


class CapacityError(ValueError):
    """No coordinated transfer is allowed under the current allocation."""


class SnapshotChanged(ValueError):
    """A writer changed a checkpoint input while it was being inventoried."""


@contextmanager
def timed(seconds, phase):
    start = monotonic()
    try:
        yield
    finally:
        seconds[phase] = round(monotonic() - start, 3)


def check_budget(root, storage, key, size, *, objects=None, limit=None):
    """Operator allocates a peak limit after reserving other usage and projected growth."""
    if limit is None:
        limit = int((root / "r2" / BUDGET).read_text().strip())
    if objects is None:
        objects = storage.inventory()
    total = sum(objects.values())
    for name, length in (*backup_parts(key, size), (database.checksum_key(key),
                                        len(database.checksum_payload(key, "0" * 64, size)))):
        # An uncertain prior PUT may already occupy the bytes. put_verified
        # still checks exact content on retry.
        if name not in objects:
            total += length
    if total > limit:
        raise CapacityError("Coordinated backup exceeds the allocated peak storage")
    return objects


def identity(details):
    if not stat.S_ISREG(details.st_mode):
        raise ValueError("Unsupported checkpoint member")
    return (details.st_dev, details.st_ino, details.st_size, details.st_mtime_ns, details.st_ctime_ns)


def inventory(root):
    files = {}

    def add(path):
        name = path.relative_to(root).as_posix()
        details = identity(path.lstat())
        if name.endswith(("-wal", "-journal")) and details[2]:
            raise SnapshotChanged("Active SQLite journal")
        if not name.endswith(("-shm", "-wal", "-journal", ".lock")):
            files[name] = details

    if (root / "collection-enabled").exists():
        add(root / "collection-enabled")
    if (root / "state").is_symlink() or (root / "odds-archive").is_symlink():
        raise ValueError("Redirected checkpoint root")
    for path in (root / "state").glob("predict-*.json"):
        add(path)
    for group in ("state/predict-current", "state/predict-odds", "state/predict-personal", "odds-archive/v1"):
        directory = root / group
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError("Missing checkpoint root")
        def fail(error):
            raise error
        for parent, folders, names in os.walk(directory, onerror=fail):
            if any((Path(parent) / folder).is_symlink() for folder in folders):
                raise ValueError("Redirected checkpoint folder")
            for name in names:
                add(Path(parent) / name)
    if not REQUIRED.issubset(files):
        raise ValueError("Missing checkpoint control or accounting store")
    return files


@contextmanager
def member(path, expected):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as source:
        if identity(os.fstat(descriptor)) != expected:
            raise SnapshotChanged("Checkpoint member changed before read")
        yield source
        if identity(os.fstat(descriptor)) != expected:
            raise SnapshotChanged("Checkpoint member changed during read")


def check_originals(blobs, files):
    # Read only private, stable SQLite bytes. A locally missing original
    # must fail before this recovery point can count towards rotation.
    for name, data in blobs.items():
        if not name.endswith(".sqlite3"):
            continue
        with closing(sqlite3.connect(":memory:")) as db:
            db.deserialize(data)
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("Damaged checkpoint accounting store")
            if name == LEDGER:
                if not db.execute("SELECT 1 FROM sgo_active_account_window WHERE singleton=1").fetchone():
                    raise ValueError("Missing active provider window")
                continue
            for digest, pack in db.execute("""
                SELECT DISTINCT receipt.sha256, archived_original.pack
                FROM receipt LEFT JOIN archived_original USING(sha256)
                WHERE json_extract(receipt.metadata, '$.state')='retained'
            """):
                path = f"archive-v1/{pack}.zip" if pack else f"{digest}.json.gz"
                if (Path(name).parent / path).as_posix() not in files:
                    raise ValueError("Missing retained original")


def stable_inputs(root, day, query):
    # Retry only before writing any members. Each attempt must bracket a new
    # PostgreSQL snapshot with two identical inventories and fresh controls.
    delays = (0, 1, 2)
    for attempt, delay in enumerate(delays, 1):
        if delay:
            sleep(delay)
            if database.protected_capture_pending():
                raise ValueError("Protected capture due during checkpoint retry")
        transaction = False
        blobs = {}
        try:
            before = inventory(root)
            for name in before:
                if name in REQUIRED or name.endswith("/pmus-cooldown.json"):
                    with member(root / name, before[name]) as source:
                        blobs[name] = source.read()
            token, cutoff = query(
                "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY; SELECT pg_export_snapshot(),statement_timestamp()"
            ).split("|")
            transaction = True
            stamp = datetime.fromisoformat(cutoff)
            if (not re.fullmatch("[A-F0-9-]+", token) or stamp.utcoffset() is None
                    or stamp.astimezone(timezone.utc).date() != day):
                raise ValueError("Mismatched checkpoint snapshot")
            if before != inventory(root):
                raise SnapshotChanged("Unstable checkpoint inventory")
            return token, stamp, before, blobs
        except (SnapshotChanged, FileNotFoundError) as error:
            if transaction:
                query("ROLLBACK; SELECT 1")
            if attempt == len(delays):
                raise ValueError("Checkpoint inputs did not stabilize") from error


@contextmanager
def snapshot(root, day, seconds):
    command = database.database_command("psql", "-qXAt", "-v", "ON_ERROR_STOP=1", interactive=True)
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as session:
        def query(sql):
            session.stdin.write(sql + ";\n")
            session.stdin.flush()
            line = session.stdout.readline().strip()
            if not line:
                raise ValueError("Checkpoint query did not return a record")
            return line

        try:
            query("SET statement_timeout='10s'; SET lock_timeout='1s'; "
                  "SET idle_in_transaction_session_timeout='1800s'; SET timezone='UTC'; SELECT 1")
            with timed(seconds, "inventory"):
                token, stamp, before, blobs = stable_inputs(root, day, query)
            with timed(seconds, "originals"):
                check_originals(blobs, before)
            latest = json.loads(query("""
                SELECT coalesce(json_agg(last_verified_file),'[]') FROM odds_archive_feed_status WHERE verified>0
            """))
            for item in latest:
                if not item or not any(
                    "odds-archive/" + item.rsplit(".", 1)[0] + suffix in before for suffix in (".gz", ".zst")
                ):
                    raise ValueError("Missing last verified archive shard")
            fingerprints = {}
            # Full-table JSON conversion and hashing can exceed the short
            # control-query limit. The lock and overall capture limits remain.
            query("SET LOCAL statement_timeout='300s'; SELECT 1")
            for table in TABLES:
                with timed(seconds, f"hash_{table}"):
                    count, digest = query(f"""
                        SELECT count(*), encode(sha256(coalesce(string_agg(h,''::bytea ORDER BY h),''::bytea)),'hex')
                        FROM (SELECT sha256(convert_to(to_jsonb(t)::text,'UTF8')) h FROM public.{table} t) s
                    """).split("|")
                fingerprints[table] = [int(count), digest]
            metadata = dict(version=1, cutoff=stamp.isoformat(), fingerprints=fingerprints,
                            collection_enabled="collection-enabled" in before, members={}, remote={})
            yield token, metadata, before, blobs
        finally:
            session.stdin.close()
            try:
                session.wait(timeout=5)
            except subprocess.TimeoutExpired:
                session.kill()
                raise
        if session.returncode:
            raise RuntimeError("Checkpoint session failed")


def add_member(archive, metadata, name, source):
    size = 0
    digest = hashlib.sha256()
    entry = zipfile.ZipInfo(name)
    # The retained originals are ZIP packs with compressible records.
    # Preserve each pack byte-for-byte inside the outer compressed stream.
    original_pack = name.startswith(ORIGINALS + "/") and name.endswith(".zip")
    if original_pack or not name.endswith((".dump", ".gz", ".zst", ".zip")):
        entry.compress_type = zipfile.ZIP_ZSTANDARD
        entry.compress_level = 1
    with archive.open(entry, "w", force_zip64=True) as target:
        while chunk := source.read(1024**2):
            if not size and name == "database.dump" and not chunk.startswith(b"PGDMP"):
                raise ValueError("Invalid checkpoint dump")
            digest.update(chunk)
            size += target.write(chunk)
    if not size and name == "database.dump":
        raise ValueError("Empty checkpoint dump")
    if name.endswith(".zip") and Path(name).stem != digest.hexdigest():
        raise ValueError("Damaged archived pack")
    metadata["members"][name] = [size, digest.hexdigest()]


def write_bundle(root, day, connection, stream, objects, seconds):
    receipts = {key: [size, digest] for key, size, digest in connection.execute(
        "SELECT key, bytes, sha256 FROM verified"
    )}
    with snapshot(root, day, seconds) as (token, metadata, files, blobs), zipfile.ZipFile(stream, "w") as archive:
        started = monotonic()
        for name, details in files.items():
            path = root / name
            if name.startswith("odds-archive/v1/"):
                feed, stamp = path.parts[-3:-1]
                match = odds.SHARD.fullmatch(path.name)
                if not match or feed not in odds.FEEDS or date.fromisoformat(stamp) > day:
                    raise ValueError("Invalid checkpoint shard")
                key = f"routine/v1/{feed}/{stamp}/{match[1]}.jsonl.zst"
                if stamp < day.isoformat() and key in receipts and objects.get(key) == receipts[key][0]:
                    metadata["remote"][key] = receipts[key]
                    continue
                # The bundle keeps the original bytes. Validate this exact
                # file without constructing a second compressed R2 payload.
                odds.validate_shard(
                    odds._read_shard(path, compressed_with_gzip=name.endswith(".gz")), stamp, feed, match[1],
                )
            if name.startswith(ORIGINALS + "/") and name.endswith(".json.gz"):
                with member(path, details) as source, gzip.GzipFile(fileobj=source) as original:
                    if hashlib.file_digest(original, "sha256").hexdigest() != path.name.removesuffix(".json.gz"):
                        raise ValueError("Damaged original response")
            if name.startswith(MARKETS):
                key = f"market-evidence/v1/{path.name}"
                if objects.get(key) == details[2] and re.fullmatch(r"[a-f0-9]{64}\.zip", path.name):
                    metadata["remote"][key] = [details[2], path.stem]
                    continue
            if name in blobs:
                add_member(archive, metadata, name, io.BytesIO(blobs.pop(name)))
            else:
                with member(path, details) as source:
                    add_member(archive, metadata, name, source)
        seconds["members"] = round(monotonic() - started, 3)
        remaining = int(signal.getitimer(signal.ITIMER_REAL)[0])
        if remaining <= 1:
            raise TimeoutError("No time left for checkpoint dump")
        command = database.database_command(
            "pg_dump", "-Fc", "--compress=zstd:1", "--lock-wait-timeout=1s", "--snapshot=" + token,
            timeout_seconds=remaining,
        )
        with timed(seconds, "pg_dump"), subprocess.Popen(command, stdout=subprocess.PIPE) as dump:
            try:
                add_member(archive, metadata, "database.dump", dump.stdout)
                if dump.wait(timeout=15):
                    raise RuntimeError("Checkpoint pg_dump failed")
            finally:
                if dump.poll() is None:
                    dump.kill()
        archive.writestr("checkpoint.json", json.dumps(metadata, sort_keys=True), compress_type=zipfile.ZIP_ZSTANDARD)
        return metadata["remote"]


@contextmanager
def capture_deadline():
    # The uploader is a single-threaded Linux service. Bound reads from
    # both pipes, including a producer that starts but never reaches EOF.
    def expired(*_):
        raise TimeoutError("Coordinated capture exceeded the daily backup deadline")

    previous = signal.signal(signal.SIGALRM, expired)
    try:
        signal.alarm(database.BACKUP_TIMEOUT_SECONDS)
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def encrypt_checkpoint(root, day, connection, output, recipient, objects, seconds=None):
    # The non-seekable ZIP stream goes directly to CMS. No plaintext spool.
    seconds = {} if seconds is None else seconds
    with timed(seconds, "capture"), capture_deadline(), subprocess.Popen(
        database.encrypt_command(recipient), stdin=subprocess.PIPE, stdout=output,
    ) as seal:
        try:
            with seal.stdin as stream:
                references = write_bundle(root, day, connection, stream, objects, seconds)
            if seal.wait(timeout=15):
                raise RuntimeError("Checkpoint encryption failed")
            return references
        finally:
            if seal.poll() is None:
                seal.kill()


def verify_references(connection, storage, references, objects):
    """Pin a full SHA-256 read to an opaque version, never infer integrity from size."""
    connection.execute("""
        CREATE TABLE IF NOT EXISTS checkpoint_dependency (
            key TEXT PRIMARY KEY, sha256 TEXT NOT NULL, etag TEXT NOT NULL
        )
    """)
    known = {key: (digest, tag) for key, digest, tag in connection.execute(
        "SELECT key,sha256,etag FROM checkpoint_dependency"
    )}
    tags = getattr(storage, "inventory_etags", {})
    pending = []
    for key, (size, digest) in references.items():
        if objects.get(key) != size:
            raise ValueError("Missing checkpoint dependency")
        tag = tags.get(key)
        if not tag or known.get(key) != (digest, tag):
            pending.append((key, digest, size, tag))

    def verify(item):
        key, digest, size, tag = item
        if tag:
            storage.verify_object(key, digest, size, etag=tag)
            return key, digest, tag
        storage.verify_object(key, digest, size)
        return None

    # Only the uploader thread writes the cache. No transaction spans
    # a network read, and partial verification can resume at the next run.
    with capture_deadline(), ThreadPoolExecutor(max_workers=4) as workers:
        for row in workers.map(verify, pending, buffersize=8):
            if row:
                with connection:
                    connection.execute("INSERT OR REPLACE INTO checkpoint_dependency VALUES(?,?,?)", row)


def status(state, now):
    """Expose a missed UTC day even after a host restart or sibling job."""
    config = state / BUDGET
    if not config.is_file():
        return {"state": "disabled"}
    today = now.astimezone(timezone.utc).date()
    ledger = state / "uploads.sqlite3"
    if not ledger.is_file():
        return {"state": "missing"}
    with closing(sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='offsite_database'").fetchone() is None:
            return {"state": "missing"}
        row = db.execute("""
            SELECT max(object_key) FROM offsite_database WHERE retired_at IS NULL
              AND retirement_started_at IS NULL AND object_key LIKE 'databases/daily/%.joint.dump.cms'
        """).fetchone()
        if row[0] != f"databases/daily/{today}.joint.dump.cms" and db.execute("""
            SELECT 1 FROM offsite_database WHERE object_key=?
              AND retired_at IS NULL AND retirement_started_at IS NULL
        """, (f"databases/daily/{today}.dump.cms",)).fetchone():
            return {"state": "database_only", "day": today.isoformat()}
    if not row[0]:
        return {"state": "missing"}
    captured = date.fromisoformat(Path(row[0]).name.split(".")[0])
    age = (today - captured).days
    return dict(state={0: "current", 1: "due"}.get(age, "overdue"), latest_day=captured.isoformat())
