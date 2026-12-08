"""Create restart-safe encrypted PostgreSQL backups for the off-site worker."""

from contextlib import closing, contextmanager, nullcontext
from datetime import date, datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
from time import monotonic, sleep
import tempfile
from typing import NamedTuple

if __package__:
    from .r2_storage import R2StorageError
else:
    from r2_storage import R2StorageError


MIGRATION_NAME = re.compile(r"before-migration\.[A-Za-z0-9]+\.dump")
SPOOL_NAME = re.compile(r"(daily|migrations)-(\d{4}-\d{2}-\d{2}|[0-9a-f]{64})\.dump\.cms")
MIN_FREE_BYTES = 6_000_000_000
ENCODING_ALLOWANCE = 64 * 1024 * 1024
BACKUP_TIMEOUT_SECONDS = 600
DEPLOY_LOCK_WAIT_SECONDS = 15
DATABASE_BACKUPS_TO_KEEP = 3
LOCAL_MIGRATION_BACKUPS_TO_KEEP = 2
PROTECTION = """
SET statement_timeout='4s';
SELECT CASE WHEN EXISTS (
    SELECT 1 FROM ev_experiment_task t
    JOIN ev_experiment_game g ON g.id=t.game_id AND g.schedule_id=t.schedule_id
    WHERE t.checkpoint='late' AND t.state IN ('pending','claimed')
      AND t.target_at<=statement_timestamp()+interval '12 minutes'
      AND t.deadline_at>=statement_timestamp()-interval '1 minute'
      AND g.event#>'{status,cancelled}' IS DISTINCT FROM 'true'::jsonb
) THEN 1 ELSE 0 END;
"""




def object_key(name: str) -> str:
    match = SPOOL_NAME.fullmatch(name)
    if match is None:
        raise ValueError("Unrecognized encrypted database backup spool")
    category, identifier = match.groups()
    if category == "daily":
        date.fromisoformat(identifier)
    elif len(identifier) != 64:
        raise ValueError("Invalid migration backup identifier")
    return f"databases/{category}/{identifier}.dump.cms"


def migration_files(root: Path) -> list[Path]:
    directory = root / "backups"
    if not directory.is_dir():
        return []
    backups = (
        (path.stat().st_mtime_ns, path)
        for path in directory.iterdir()
        if MIGRATION_NAME.fullmatch(path.name) and not path.is_symlink() and path.is_file()
    )
    return [path for _, path in sorted(backups, reverse=True)]


def database_command(program: str, *args: str) -> list[str]:
    return [
        "docker", "exec", "predict-db-1", program,
        "-h", "/run/predict-postgres", "-p", "55432", "-U", "prediction_arb",
        "-d", "prediction_arb", *args,
    ]


def protected_capture_pending() -> bool:
    command = database_command("psql", "-qXAt", "-v", "ON_ERROR_STOP=1", "-c", PROTECTION)
    result = subprocess.run(command, text=True, capture_output=True, check=True, timeout=8)
    return result.stdout.strip() != "0"


def may_start_backup(result):
    try:
        if not protected_capture_pending():
            return True
        reason = "protected capture due"
    except (OSError, subprocess.SubprocessError):
        reason = "protected capture state unavailable"
    if reason not in result["deferred"]:
        result["deferred"].append(reason)
    return False


def database_bytes() -> int:
    command = database_command("psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-c",
                               "SELECT pg_database_size(current_database())")
    output = subprocess.run(command, check=True, capture_output=True, timeout=15).stdout
    return int(output.strip())


def encrypt(input_file, output_file, recipient: Path) -> None:
    subprocess.run(
        [
            "openssl", "cms", "-encrypt", "-binary", "-stream", "-aes-256-gcm", "-outform", "DER",
            "-recip", str(recipient), "-keyopt", "rsa_padding_mode:oaep", "-keyopt", "rsa_oaep_md:sha256",
        ],
        stdin=input_file, stdout=output_file, check=True, timeout=BACKUP_TIMEOUT_SECONDS,
    )


def encrypt_daily(output_file, recipient: Path) -> None:
    command = database_command("pg_dump", "-Fc", "-Z1", "--lock-wait-timeout=15s")
    with subprocess.Popen(command, stdout=subprocess.PIPE) as dump:
        try:
            with dump.stdout as stream:
                encrypt(stream, output_file, recipient)
            if dump.wait(timeout=15) != 0:
                raise RuntimeError("pg_dump failed during encrypted database backup")
        except BaseException:
            if dump.poll() is None:
                dump.kill()
            raise


@contextmanager
def shared_deploy_lock(root: Path):
    with (root / "deploy.lock").open("rb") as lock:
        deadline = monotonic() + DEPLOY_LOCK_WAIT_SECONDS
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if monotonic() >= deadline:
                    raise
                sleep(0.25)
        yield


def sync_directory(path: Path):
    directory = os.open(path, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def spool_backup(spool: Path, recipient: Path, *, source: Path | None,
                 source_identity: str | None) -> bool:
    if spool.exists():
        return True
    size = source.stat().st_size if source is not None else database_bytes()
    if size <= 0:
        raise ValueError("Database backup source is empty")
    if shutil.disk_usage(spool.parent).free < size + ENCODING_ALLOWANCE + MIN_FREE_BYTES:
        return False

    # The caller serializes runs. Replace only this job's interrupted staging
    # file. A finished spool is never regenerated for an immutable object key.
    staging = spool.with_suffix(".partial")
    staging.unlink(missing_ok=True)
    descriptor = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as output:
            if source is None:
                encrypt_daily(output, recipient)
            else:
                with source.open("rb") as original:
                    if migration_identity(source, os.fstat(original.fileno())) != source_identity:
                        raise RuntimeError("Migration backup changed before encryption")
                    encrypt(original, output, recipient)
                    if migration_identity(source, os.fstat(original.fileno())) != source_identity:
                        raise RuntimeError("Migration backup changed during encryption")
            output.flush()
            os.fsync(output.fileno())
        os.link(staging, spool)
        sync_directory(spool.parent)
    finally:
        staging.unlink(missing_ok=True)
    return True


def verified(connection: sqlite3.Connection, key: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM offsite_database WHERE object_key = ?", (key,),
    ).fetchone() is not None


def migration_identity(source: Path, stat=None) -> str:
    if stat is None:
        stat = source.stat()
    return json.dumps([source.name, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns])


def migration_archive_valid(stream) -> bool:
    # Listing an archive only reads its catalog, which can survive a truncated dump.
    restored = subprocess.run(
        ["docker", "exec", "-i", "predict-db-1", "pg_restore", "--exit-on-error", "--file=/dev/null"],
        stdin=stream, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=BACKUP_TIMEOUT_SECONDS,
    )
    if restored.returncode == 0:
        return True
    if b"pg_restore: error:" in restored.stderr:
        return False
    raise RuntimeError("Could not run PostgreSQL migration archive validation")


def validated_migration(connection: sqlite3.Connection, source: Path) -> tuple[str, str] | None:
    identity = migration_identity(source)
    cached = connection.execute(
        "SELECT sha256, archive_valid FROM offsite_migration_source WHERE source_identity = ?", (identity,),
    ).fetchone()
    if cached is not None and cached["archive_valid"] is not None:
        return (cached["sha256"], identity) if cached["archive_valid"] else None
    with source.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        stream.seek(0)
        valid = migration_archive_valid(stream)
    if identity != migration_identity(source):
        raise RuntimeError("Migration backup changed during archive validation")
    with connection:
        connection.execute(
            """INSERT INTO offsite_migration_source (source_identity, sha256, archive_valid)
               VALUES (?, ?, ?) ON CONFLICT(source_identity) DO UPDATE SET
               sha256 = excluded.sha256, archive_valid = excluded.archive_valid""",
            (identity, digest, valid),
        )
    return (digest, identity) if valid else None


class MigrationSource(NamedTuple):
    path: Path
    digest: str
    identity: str

    @property
    def key(self):
        return f"databases/migrations/{self.digest}.dump.cms"


def qualified_migrations(connection: sqlite3.Connection, sources: list[Path], result: dict) -> list[MigrationSource]:
    qualified = []
    for source in sources:
        evidence = validated_migration(connection, source)
        if evidence is None:
            result["unqualified_migrations"].append(source.name)
        else:
            qualified.append(MigrationSource(source, *evidence))
    return qualified


def qualified_backup(connection: sqlite3.Connection, key: str) -> bool:
    if not key.startswith("databases/migrations/"):
        return True
    digest = key.rsplit("/", maxsplit=1)[1].removesuffix(".dump.cms")
    return connection.execute(
        "SELECT 1 FROM offsite_migration_source WHERE sha256 = ? AND archive_valid = 1", (digest,),
    ).fetchone() is not None


def upload_spool(connection: sqlite3.Connection, storage, spool: Path) -> dict | None:
    key = object_key(spool.name)
    receipt = None
    current = connection.execute(
        "SELECT retired_at FROM offsite_database WHERE object_key = ?", (key,),
    ).fetchone()
    if current is None or (current["retired_at"] is not None and key.startswith("databases/migrations/")):
        receipt = storage.put_verified(spool, key)
        with tempfile.NamedTemporaryFile(
            prefix=".database-checksum-", dir=spool.parent,
        ) as sidecar:
            sidecar.write(checksum_payload(key, receipt["sha256"], receipt["bytes"]))
            sidecar.flush()
            storage.put_verified(Path(sidecar.name), checksum_key(key))
        with connection:
            connection.execute(
                """INSERT INTO offsite_database (object_key, sha256, bytes, verified_at) VALUES (?, ?, ?, ?)
                   ON CONFLICT(object_key) DO UPDATE SET sha256 = excluded.sha256, bytes = excluded.bytes,
                   verified_at = excluded.verified_at, retirement_started_at = NULL, retired_at = NULL
                   WHERE offsite_database.retired_at IS NOT NULL""",
                (key, receipt["sha256"], receipt["bytes"], datetime.now(timezone.utc).isoformat()),
            )
    # R2 must have verified both objects before removing the transfer spool.
    spool.unlink()
    return receipt


def checksum_key(key: str) -> str:
    return f"{key}.sha256.json"


def checksum_payload(key: str, sha256: str, size: int) -> bytes:
    value = {"key": key, "sha256": sha256, "bytes": size}
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode() + b"\n"


def database_receipt(row: sqlite3.Row) -> bool:
    key, digest, size = row["object_key"], row["sha256"], row["bytes"]
    if not (key and re.fullmatch(r"[0-9a-f]{64}", digest) and type(size) is int and size > 0):
        return False
    parts = key.split("/")
    if len(parts) != 3 or parts[0] != "databases":
        return False
    try:
        return object_key(f"{parts[1]}-{parts[2]}") == key
    except ValueError:
        return False


def active_backups(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    rows = connection.execute(
        """SELECT object_key, sha256, bytes, verified_at, retirement_started_at
           FROM offsite_database WHERE retired_at IS NULL
           ORDER BY verified_at DESC, (object_key LIKE 'databases/daily/%') DESC, object_key""",
    )
    return [row for row in rows if database_receipt(row)]


class RetentionBlocked(RuntimeError):
    """A remote backup no longer matches the evidence required for deletion."""

    def __init__(self, reason: str, key: str | None = None):
        super().__init__(reason)
        self.key = key


def verify_remote_backup(storage, row: sqlite3.Row, *, partial=False) -> tuple[bool, bool]:
    key = row["object_key"]
    checksum = checksum_key(key)
    verifying = checksum
    try:
        has_dump = not partial or storage.object_size(key) is not None
        if not has_dump and storage.object_size(checksum) is None:
            # Both deletes may have finished before retirement was recorded.
            return False, False
        payload = checksum_payload(key, row["sha256"], row["bytes"])
        storage.verify_object(checksum, hashlib.sha256(payload).hexdigest(), len(payload))
        if has_dump:
            verifying = key
            storage.verify_object(key, row["sha256"], row["bytes"])
    except (OSError, R2StorageError) as error:
        raise RetentionBlocked(f"{verifying}: {error}", key) from None
    return has_dump, True


def rotate_database_backups(connection: sqlite3.Connection, storage, result: dict) -> bool:
    receipts = active_backups(connection)
    eligible = [row for row in receipts if qualified_backup(connection, row["object_key"])]
    result["unqualified_backups"] = [row["object_key"] for row in receipts if row not in eligible]
    result["last_verified_backup_at"] = eligible[0]["verified_at"] if eligible else None
    complete = [row for row in eligible if row["retirement_started_at"] is None]
    # Verifying an older migration today must not push the newest daily
    # snapshot out of rotation.
    newest_daily = max((row for row in complete if row["object_key"].startswith("databases/daily/")),
                       key=lambda row: row["object_key"], default=None)
    kept = [newest_daily] if newest_daily is not None else []
    kept += [row for row in complete if row != newest_daily][:DATABASE_BACKUPS_TO_KEEP - len(kept)]
    retire = [row for row in reversed(eligible) if row not in kept]
    result["retirement_pending_reason"] = None
    if retire and len(kept) < DATABASE_BACKUPS_TO_KEEP:
        # An upgraded job can inherit a partial retirement whose old replacements
        # are no longer eligible. Permit a new backup to supply the missing point.
        result["retirement_pending_reason"] = "fewer than three eligible replacement backups"
        retire = []
    suspect = None
    try:
        if result["retirement_pending_reason"]:
            for replacement in kept:
                verify_remote_backup(storage, replacement)
        for old in retire:
            for newer in kept:
                verify_remote_backup(storage, newer)
            key = old["object_key"]
            has_dump, has_checksum = verify_remote_backup(
                storage, old, partial=old["retirement_started_at"] is not None,
            )

            # Persist the exact deletion intent before the first delete so an
            # interrupted run can distinguish a partial retirement from lost evidence.
            with connection:
                connection.execute(
                    """UPDATE offsite_database
                       SET retirement_started_at = COALESCE(retirement_started_at, ?) WHERE object_key = ?""",
                    (datetime.now(timezone.utc).isoformat(), key),
                )
            try:
                if has_dump:
                    storage.delete(key)
                if has_checksum:
                    storage.delete(checksum_key(key))
            except (OSError, R2StorageError) as error:
                raise RetentionBlocked(f"{key}: could not confirm retirement ({error})") from None
            with connection:
                connection.execute(
                    "UPDATE offsite_database SET retired_at = ? WHERE object_key = ?",
                    (datetime.now(timezone.utc).isoformat(), key),
                )
            result["retired"].append(key)
    except RetentionBlocked as error:
        suspect = error.key
        result["retention_blocked"] = str(error)
        result["deferred"].append(f"database retention: {error}")
    remaining = active_backups(connection)
    result["retirement_pending"] = [row["object_key"] for row in remaining if row["retirement_started_at"] is not None]
    result["kept"] = [
        row["object_key"] for row in remaining
        if row["retirement_started_at"] is None and row["object_key"] != suspect
        and row["object_key"] not in result["unqualified_backups"]
    ]
    return result["retention_blocked"] is None


def reclaim_verified_migrations(root, connection, storage, migrations, result):
    protected = migrations[:LOCAL_MIGRATION_BACKUPS_TO_KEEP]
    older = migrations[LOCAL_MIGRATION_BACKUPS_TO_KEEP:]
    receipts = {row["object_key"]: row for row in active_backups(connection)
                if row["object_key"] in result["kept"]}
    uploaded = {receipt["key"] for receipt in result["uploaded"]}
    reclaimed = {item["file"] for item in result["local_migrations_reclaimed"]}
    for candidate in older:
        source = candidate.path
        key = candidate.key
        if source.name in reclaimed or key not in receipts:
            continue
        try:
            if key not in uploaded:
                if not may_start_backup(result):
                    break
                verify_remote_backup(storage, receipts[key])
            with shared_deploy_lock(root):
                # The release owns the exclusive lock. Confirm the recovery
                # pair and removal candidate still refer to the validated files.
                for entry in [*protected, candidate]:
                    details = entry.path.lstat()
                    if not stat.S_ISREG(details.st_mode) or migration_identity(entry.path, details) != entry.identity:
                        raise ValueError("migration backup changed after validation")
                source.unlink()
                sync_directory(source.parent)
        except RetentionBlocked as error:
            result["retention_blocked"] = str(error)
            result["deferred"].append(f"database retention: {error}")
            result["kept"].remove(key)
            return False
        except (OSError, ValueError):
            reason = "local migration reclaim: source changed, unavailable, or deploy lock busy"
            if reason not in result["deferred"]:
                result["deferred"].append(reason)
            continue
        result["local_migrations_reclaimed"].append(
            {"file": source.name, "offsite_key": key, "bytes": details.st_size},
        )
        result["local_migrations_pending"].remove(source.name)
    return True


def migration_to_upload(connection, migrations, result):
    if not migrations:
        return None
    newest = migrations[0]
    if not verified(connection, newest.key):
        return newest
    reclaimed = {item["file"] for item in result["local_migrations_reclaimed"]}
    older = migrations[LOCAL_MIGRATION_BACKUPS_TO_KEEP:]
    # A questionable active receipt is not a retired key. Leave its source
    # pending instead of regenerating ciphertext for an existing object.
    active = {row["object_key"] for row in connection.execute(
        "SELECT object_key FROM offsite_database WHERE retired_at IS NULL",
    )}
    return next((row for row in reversed(older) if row.path.name not in reclaimed and row.key not in active), None)


def upload_database(root: Path, storage, ledger: Path, *, now: datetime) -> dict:
    """Send database backups, retain verified off-site copies and reclaim older local dumps."""
    now = now.astimezone(timezone.utc)
    state = root / "r2"
    recipient = state / "recovery.crt"
    if not recipient.is_file():
        raise FileNotFoundError("Missing off-site database recovery certificate")
    spool_directory = state / "database-spool"
    spool_directory.mkdir(mode=0o700, exist_ok=True)
    result = {
        "uploaded": [], "deferred": [], "kept": [], "retired": [],
        "unqualified_migrations": [], "unqualified_backups": [], "unqualified_spools": [],
        "retention_blocked": None, "last_verified_backup_at": None,
        "retirement_pending": [], "retirement_pending_reason": None,
        "local_migrations_reclaimed": [],
        "local_migrations_pending": [],
    }
    with closing(sqlite3.connect(ledger)) as connection:
        connection.row_factory = sqlite3.Row
        with connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS offsite_database (
                    object_key TEXT PRIMARY KEY, sha256 TEXT NOT NULL, bytes INTEGER NOT NULL,
                    verified_at TEXT NOT NULL, retirement_started_at TEXT, retired_at TEXT
                )""",
            )
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(offsite_database)")}
            for column in ("retirement_started_at", "retired_at"):
                if column not in columns:
                    connection.execute(f"ALTER TABLE offsite_database ADD COLUMN {column} TEXT")
            connection.execute(
                """CREATE TABLE IF NOT EXISTS offsite_migration_source (
                    source_identity TEXT PRIMARY KEY, sha256 TEXT NOT NULL, archive_valid INTEGER
                )""",
            )
            source_columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(offsite_migration_source)")
            }
            if "archive_valid" not in source_columns:
                connection.execute("ALTER TABLE offsite_migration_source ADD COLUMN archive_valid INTEGER")

        sources = []
        try:
            with shared_deploy_lock(root):
                sources = migration_files(root)
        except BlockingIOError:
            result["deferred"].append("migration backup: deploy lock busy")
        # The immutable input and file identity check make a minutes-long shared
        # deploy lock unnecessary while PostgreSQL decodes legacy archive payloads.
        migrations = qualified_migrations(connection, sources, result)
        result["local_migrations_pending"] = [
            entry.path.name for entry in migrations[LOCAL_MIGRATION_BACKUPS_TO_KEEP:]
        ]

        if not rotate_database_backups(connection, storage, result):
            return result
        for staging in spool_directory.glob("*.dump.partial"):
            if SPOOL_NAME.fullmatch(staging.with_suffix(".cms").name):
                staging.unlink()
        for spool in sorted(spool_directory.glob("*.dump.cms")):
            if not qualified_backup(connection, object_key(spool.name)):
                result["unqualified_spools"].append(spool.name)
                continue
            receipt = upload_spool(connection, storage, spool)
            if receipt is not None:
                result["uploaded"].append(receipt)
                if not rotate_database_backups(connection, storage, result):
                    return result

        if not reclaim_verified_migrations(root, connection, storage, migrations, result):
            return result
        migration = migration_to_upload(connection, migrations, result)
        daily = spool_directory / f"daily-{now.date()}.dump.cms"
        if migration is None:
            backup_kinds = ("daily",)
        else:
            backup_kinds = ("migrations", "daily")
        for backup_kind in backup_kinds:
            # The release lock protects migration files. The online dump takes
            # a PostgreSQL snapshot and must allow ordinary deploys to proceed.
            lock = shared_deploy_lock(root) if backup_kind == "migrations" else nullcontext()
            try:
                with lock:
                    source = identity = None
                    if backup_kind == "migrations":
                        source, identifier, identity = migration
                        if identity != migration_identity(source):
                            result["deferred"].append("migration backup: source changed after validation")
                            continue
                        spool = spool_directory / f"migrations-{identifier}.dump.cms"
                    else:
                        spool = daily

                    if backup_kind == "daily" and verified(connection, object_key(spool.name)):
                        continue
                    if not may_start_backup(result):
                        break
                    if not spool_backup(spool, recipient, source=source, source_identity=identity):
                        result["deferred"].append(f"{backup_kind}: insufficient disk headroom")
                        continue
            except BlockingIOError:
                result["deferred"].append("migration backup: deploy lock busy")
                continue

            receipt = upload_spool(connection, storage, spool)
            if receipt is not None:
                result["uploaded"].append(receipt)
                if not rotate_database_backups(connection, storage, result):
                    return result
                if backup_kind == "migrations":
                    if not reclaim_verified_migrations(root, connection, storage, migrations, result):
                        return result
    return result
