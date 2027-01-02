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
    from . import checkpoint
    from .r2_storage import R2StorageError, backup_parts
else:
    import checkpoint
    from r2_storage import R2StorageError, backup_parts


MIGRATION_NAME = re.compile(r"before-migration\.[A-Za-z0-9]+\.dump")
SPOOL_NAME = re.compile(r"(daily|migrations)-(\d{4}-\d{2}-\d{2}(?:\.joint)?|[0-9a-f]{64})\.dump\.cms")
MIN_FREE_BYTES = 6_000_000_000
ENCODING_ALLOWANCE = 64 * 1024 * 1024
BACKUP_TIMEOUT_SECONDS = 1800
DEPLOY_LOCK_WAIT_SECONDS = 15
DATABASE_BACKUPS_TO_KEEP = 3
LOCAL_MIGRATION_BACKUPS_TO_KEEP = 2
RETENTION = "database-retention"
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
        date.fromisoformat(identifier.removesuffix(".joint"))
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


def database_command(program: str, *args: str, interactive=False, timeout_seconds=None) -> list[str]:
    # Killing the docker client does not stop a running pg_dump in the container.
    limit = [] if timeout_seconds is None else ["timeout", "--kill-after=5s", f"{timeout_seconds}s"]
    return [
        "docker", "exec", *(["-i"] if interactive else []), "predict-db-1", *limit, program,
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


def encrypt_command(recipient: Path):
    return [
        "openssl", "cms", "-encrypt", "-binary", "-stream", "-aes-256-gcm", "-outform", "DER",
        "-recip", str(recipient), "-keyopt", "rsa_padding_mode:oaep", "-keyopt", "rsa_oaep_md:sha256",
    ]


def encrypt(input_file, output_file, recipient: Path) -> None:
    subprocess.run(encrypt_command(recipient), stdin=input_file, stdout=output_file,
                   check=True, timeout=BACKUP_TIMEOUT_SECONDS)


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


def spool_backup(connection, spool: Path, recipient: Path, *, now: datetime, source: Path | None,
                 source_identity: str | None, joint=None) -> bool:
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
            if joint is not None:
                root, objects, storage, timings = joint
                dependencies = checkpoint.encrypt_checkpoint(
                    root, now.date(), connection, output, recipient, objects, timings,
                )
            elif source is None:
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
        if joint is not None:
            # One sealed point replaces this day's ordinary spool. Cap it
            # at the same disk allocation used to admit the database dump.
            length = staging.stat().st_size
            if length > size + ENCODING_ALLOWANCE:
                raise checkpoint.CapacityError("Checkpoint exceeds available spool capacity")
            checkpoint.check_budget(root, storage, object_key(spool.name), length, objects=objects)
            with checkpoint.timed(timings, "references"):
                checkpoint.verify_references(connection, storage, dependencies, objects)
            with staging.open("rb") as sealed:
                digest = hashlib.file_digest(sealed, "sha256").hexdigest()
            with connection:
                connection.execute(
                    "INSERT OR REPLACE INTO checkpoint_seal (object_key, sha256, bytes, dependencies) VALUES (?,?,?,?)",
                    (object_key(spool.name), digest, length, json.dumps(dependencies)),
                )
        if source is None:
            # Commit the job start before publishing the spool. A transfer
            # retry must never advance the snapshot's lower bound.
            with connection:
                connection.execute(
                    "INSERT OR REPLACE INTO daily_capture VALUES (?, ?)",
                    (object_key(spool.name), int(now.timestamp()) * 1_000_000_000),
                )
        os.link(staging, spool)
        sync_directory(spool.parent)
    finally:
        staging.unlink(missing_ok=True)
    return True


def has_receipt(connection: sqlite3.Connection, key: str) -> bool:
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
        expected = None
        if spool.name.endswith(".joint.dump.cms"):
            row = connection.execute("SELECT sha256, bytes FROM checkpoint_seal WHERE object_key=?", (key,)).fetchone()
            if row is None or spool.is_symlink():
                raise ValueError("Missing coordinated backup seal")
            with spool.open("rb") as sealed:
                size = os.fstat(sealed.fileno()).st_size
                digest = hashlib.file_digest(sealed, "sha256").hexdigest()
            if (digest, size) != tuple(row):
                raise ValueError("Coordinated backup spool changed")
            expected = dict(key=key, sha256=digest, bytes=size)
        policy = connection.execute("SELECT peak_bytes FROM checkpoint_limit").fetchone()
        if policy:
            objects = checkpoint.check_budget(spool.parents[2], storage, key, spool.stat().st_size, limit=policy[0])
            if expected is not None:
                dependencies = connection.execute(
                    "SELECT dependencies FROM checkpoint_seal WHERE object_key=?", (key,)
                ).fetchone()
                checkpoint.verify_references(connection, storage, json.loads(dependencies[0]), objects)
        receipt = storage.put_verified(spool, key)
        if expected is not None and receipt != expected:
            raise ValueError("Coordinated backup acknowledgement changed")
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
            connection.execute("DELETE FROM checkpoint_seal WHERE object_key=?", (key,))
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


def capture_ns(connection, key):
    """Earliest daily snapshot time, or the validated immutable dump's final write."""
    if key.startswith("databases/daily/"):
        day = datetime.fromisoformat(key.split("/")[-1][:10]).replace(tzinfo=timezone.utc)
        midnight = int(day.timestamp()) * 1_000_000_000
        # Retention preview also runs read-only against pre-upgrade ledgers.
        if connection.execute("PRAGMA table_info(daily_capture)").fetchone():
            row = connection.execute("SELECT started_ns FROM daily_capture WHERE object_key=?", (key,)).fetchone()
            if row and type(row[0]) is int and midnight <= row[0] < midnight + 86_400_000_000_000:
                return row[0]
        return midnight

    digest = key.split("/")[-1].removesuffix(".dump.cms")
    times = set()
    for (identity,) in connection.execute(
        "SELECT source_identity FROM offsite_migration_source WHERE sha256=? AND archive_valid=1", (digest,),
    ):
        try:
            name, _, _, _, modified, _ = json.loads(identity)
            if not MIGRATION_NAME.fullmatch(name) or type(modified) is not int or modified <= 0:
                return None
        except (TypeError, ValueError):
            return None
        times.add(modified)
    return times.pop() if len(times) == 1 else None


def superseded(connection, key, latest_ns):
    stamp = capture_ns(connection, key)
    if stamp is None:
        # Even an undated dump existed by verification. This upper bound
        # can expire it, but can never make it a replacement for another.
        verified_at, = connection.execute(
            "SELECT verified_at FROM offsite_database WHERE object_key=?", (key,),
        ).fetchone()
        try:
            verified = datetime.fromisoformat(verified_at)
            if verified.tzinfo is None:
                return False
            stamp = (int(verified.timestamp()) + 1) * 1_000_000_000
        except (TypeError, ValueError, OverflowError):
            return False
    return latest_ns > stamp


def active_backups(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    rows = connection.execute(
        """SELECT object_key, sha256, bytes, verified_at, retirement_started_at
           FROM offsite_database WHERE retired_at IS NULL
           ORDER BY object_key DESC""",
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


def latest_only(state):
    policy = state / RETENTION
    if not policy.exists() and not policy.is_symlink():
        return False
    if policy.is_symlink() or not policy.is_file() or policy.read_text().strip() != "latest":
        raise ValueError("Invalid database retention policy")
    return True


def rotate_database_backups(connection: sqlite3.Connection, storage, result: dict, *,
                            preview=False, root=None, migrations=()) -> bool:
    latest = result.get("latest_only", False)
    count = 1 if latest else DATABASE_BACKUPS_TO_KEEP
    receipts = active_backups(connection)
    eligible = [row for row in receipts if qualified_backup(connection, row["object_key"])]
    result["unqualified_backups"] = [row["object_key"] for row in receipts if row not in eligible]
    result["last_verified_backup_at"] = max((row["verified_at"] for row in eligible), default=None)
    pinned = set() if latest else {row[0] for row in connection.execute("SELECT identity FROM checkpoint_baseline")}
    complete = [row for row in eligible if row["retirement_started_at"] is None and row["object_key"] not in pinned]
    # Verifying an older migration today must not push the newest daily
    # snapshot out of rotation.
    newest_daily = max((row for row in complete if row["object_key"].startswith("databases/daily/")),
                       key=lambda row: row["object_key"], default=None)
    kept = [newest_daily] if newest_daily is not None else []
    # A legacy daily or a migration must never displace the last joint point.
    newest_joint = max((row for row in complete if row["object_key"].endswith(".joint.dump.cms")),
                       key=lambda row: row["object_key"], default=None)
    if newest_joint is not None and newest_joint != newest_daily:
        kept.append(newest_joint)
    # Keep tied and uncertain migration captures until a strictly
    # later point is complete, regardless of transfer order.
    times = {row["object_key"]: capture_ns(connection, row["object_key"]) or 0 for row in complete}
    latest_ns = max(times.values(), default=0)
    complete.sort(key=lambda row: times[row["object_key"]], reverse=True)
    for row in complete:
        key = row["object_key"]
        if key.startswith("databases/migrations/") and not superseded(connection, key, latest_ns):
            kept.append(row)
    kept += [row for row in complete if row not in kept][:max(0, count - len(kept))]
    retire = [row for row in reversed(eligible) if row not in kept and row["object_key"] not in pinned]
    if preview:
        result["would_keep"] = [row["object_key"] for row in kept]
    result["retirement_pending_reason"] = None
    if retire and len(kept) < count:
        # An upgraded job can inherit a partial retirement whose old replacements
        # are no longer eligible. Permit a new backup to supply the missing point.
        result["retirement_pending_reason"] = (
            "no complete replacement backup" if latest else "fewer than three eligible replacement backups"
        )
        retire = []
    suspect = None
    try:
        if retire or result["retirement_pending_reason"]:
            for replacement in kept:
                verify_remote_backup(storage, replacement)
        # Reclaim verified backfills while the remote pair still exists.
        # If the deploy lock is busy, leave both copies for the next run.
        if migrations:
            receipts = {row["object_key"]: row for row in eligible if row["retirement_started_at"] is None}
            reclaim_verified_migrations(root, storage, migrations, result, receipts)
        pending = {entry.key for entry in migrations if entry.path.name in result["local_migrations_pending"]}
        for index, old in enumerate(retire):
            key = old["object_key"]
            if key in pending and old["retirement_started_at"] is None:
                continue
            if index:
                for replacement in kept:
                    verify_remote_backup(storage, replacement)
            has_dump, has_checksum = verify_remote_backup(
                storage, old, partial=old["retirement_started_at"] is not None,
            )

            # A legacy job may have recorded intent against the wrong
            # migration. Rescue an intact pair after complete readback.
            if (has_dump and old["retirement_started_at"] is not None
                    and key.startswith("databases/migrations/") and not superseded(connection, key, latest_ns)):
                if preview:
                    result["would_keep"].append(key)
                else:
                    with connection:
                        connection.execute(
                            "UPDATE offsite_database SET retirement_started_at=NULL WHERE object_key=?", (key,),
                        )
                continue
            if preview:
                result["would_retire"].append(key)
                continue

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
                # Part zero is the retirement marker. After a crash its
                # absence allows us to finish the same persisted intent.
                for name, _ in backup_parts(key, old["bytes"]):
                    if name != key:
                        storage.delete(name)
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


def review_retention(state, storage, *, apply=False):
    """Check the existing ledger under the timer lock. Never create a backup or touch local rollbacks."""
    if apply and not latest_only(state):
        raise ValueError("Latest-only retirement requires explicit configuration")
    result = dict(latest_only=True, would_retire=[], retired=[], deferred=[], retention_blocked=None)
    mode = "rw" if apply else "ro"
    uri = (state / "uploads.sqlite3").resolve().as_uri() + "?mode=" + mode
    with (state / "upload.lock").open("rb") as lock, closing(sqlite3.connect(uri, uri=True)) as connection:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        connection.row_factory = sqlite3.Row
        if may_start_backup(result):
            rotate_database_backups(connection, storage, result, preview=not apply)
    return result


def reclaim_verified_migrations(root, storage, migrations, result, receipts):
    protected = migrations[:LOCAL_MIGRATION_BACKUPS_TO_KEEP]
    older = migrations[LOCAL_MIGRATION_BACKUPS_TO_KEEP:]
    uploaded = {receipt["key"] for receipt in result["uploaded"]}
    for candidate in older:
        source = candidate.path
        key = candidate.key
        if source.name not in result["local_migrations_pending"] or key not in receipts:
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
        except (OSError, ValueError):
            reason = "local migration reclaim: source changed, unavailable, or deploy lock busy"
            if reason not in result["deferred"]:
                result["deferred"].append(reason)
            continue
        result["local_migrations_reclaimed"].append(
            {"file": source.name, "offsite_key": key, "bytes": details.st_size},
        )
        result["local_migrations_pending"].remove(source.name)


def migration_to_upload(connection, migrations, result):
    if not migrations:
        return None
    newest = migrations[0]
    older = migrations[LOCAL_MIGRATION_BACKUPS_TO_KEEP:]
    # A questionable active receipt is not a retired key. Leave its source
    # pending instead of regenerating ciphertext for an existing object.
    active = {row["object_key"] for row in connection.execute(
        "SELECT object_key FROM offsite_database WHERE retired_at IS NULL",
    )}
    if newest.key not in active:
        if not has_receipt(connection, newest.key):
            return newest
        # A retired receipt records history only. Repair the required copy
        # unless a complete, strictly newer recovery point covers it.
        latest_ns = max((capture_ns(connection, key) or 0 for key in result["kept"]), default=0)
        if not superseded(connection, newest.key, latest_ns):
            return newest
    return next((row for row in reversed(older)
                 if row.path.name in result["local_migrations_pending"] and row.key not in active), None)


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
        "latest_only": latest_only(state),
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
            connection.execute("CREATE TABLE IF NOT EXISTS checkpoint_baseline (identity TEXT PRIMARY KEY)")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS checkpoint_limit (id INTEGER PRIMARY KEY CHECK(id=1), peak_bytes INTEGER)"
            )
            if (state / checkpoint.BUDGET).is_file():
                limit = int((state / checkpoint.BUDGET).read_text())
                if limit <= 0:
                    raise ValueError("Invalid coordinated backup allocation")
                connection.execute("INSERT OR REPLACE INTO checkpoint_limit VALUES(1, ?)", (limit,))
            connection.execute(
                "CREATE TABLE IF NOT EXISTS checkpoint_seal "
                "(object_key TEXT PRIMARY KEY, sha256 TEXT, bytes INTEGER, dependencies TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS daily_capture (object_key TEXT PRIMARY KEY, started_ns INTEGER NOT NULL)"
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
                # Pin once, before any transfer, rotation or reclaim. These
                # rows survive fallback and later deactivation of the writer.
                if not result["latest_only"] and (state / checkpoint.BUDGET).is_file() and not connection.execute(
                    "SELECT 1 FROM checkpoint_baseline"
                ).fetchone():
                    with connection:
                        connection.execute("INSERT INTO checkpoint_baseline VALUES ('initialized')")
                        connection.execute(
                            "INSERT INTO checkpoint_baseline SELECT object_key FROM offsite_database WHERE retired_at IS NULL"
                        )
                        connection.executemany(
                            "INSERT INTO checkpoint_baseline VALUES (?)", [(path.name,) for path in sources],
                        )
        except BlockingIOError:
            result["deferred"].append("migration backup: deploy lock busy")
            if not result["latest_only"] and (state / checkpoint.BUDGET).is_file() and not connection.execute(
                "SELECT 1 FROM checkpoint_baseline"
            ).fetchone():
                return result
        # The immutable input and file identity check make a minutes-long shared
        # deploy lock unnecessary while PostgreSQL decodes legacy archive payloads.
        migrations = qualified_migrations(connection, sources, result)
        pinned = {row[0] for row in connection.execute("SELECT identity FROM checkpoint_baseline")}
        result["local_migrations_pending"] = [
            entry.path.name for entry in migrations[LOCAL_MIGRATION_BACKUPS_TO_KEEP:] if entry.path.name not in pinned
        ]

        if not rotate_database_backups(connection, storage, result, root=root, migrations=migrations):
            return result
        for staging in spool_directory.glob("*.dump.partial"):
            if SPOOL_NAME.fullmatch(staging.with_suffix(".cms").name):
                staging.unlink()
        coordinated = state / checkpoint.BUDGET
        joint_daily = spool_directory / f"daily-{now.date()}.joint.dump.cms"
        for spool in sorted(spool_directory.glob("*.dump.cms")):
            if not qualified_backup(connection, object_key(spool.name)):
                result["unqualified_spools"].append(spool.name)
                continue
            if spool.name.endswith(".joint.dump.cms"):
                if not coordinated.is_file():
                    result["checkpoint_error"] = "disabled_pending_transfer"
                    continue
                try:
                    receipt = upload_spool(connection, storage, spool)
                except Exception as error:
                    # Preserve the uncertain object and retry its exact bytes.
                    # A blocked older point must not starve today's backup.
                    result["checkpoint_error"] = type(error).__name__
                    continue
            else:
                try:
                    receipt = upload_spool(connection, storage, spool)
                except checkpoint.CapacityError:
                    result["checkpoint_error"] = "peak_budget_exceeded"
                    return result
            if receipt is not None:
                result["uploaded"].append(receipt)
                if not rotate_database_backups(connection, storage, result, root=root, migrations=migrations):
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

                    if backup_kind == "daily" and has_receipt(connection, object_key(joint_daily.name)):
                        continue
                    plain_done = backup_kind == "daily" and has_receipt(connection, object_key(daily.name))
                    if plain_done and (not coordinated.is_file() or "checkpoint_error" in result):
                        continue
                    if backup_kind == "daily" and joint_daily.exists():
                        # Today's remote acknowledgement is uncertain. Never
                        # create a second daily for the same UTC date.
                        result["deferred"].append("coordinated upload awaiting verification")
                        continue
                    if not may_start_backup(result):
                        break
                    if backup_kind == "daily" and coordinated.is_file() and "checkpoint_error" not in result:
                        try:
                            objects = checkpoint.check_budget(root, storage, object_key(joint_daily.name), 0)
                            result["checkpoint_seconds"] = {}
                            joint = (root, objects, storage, result["checkpoint_seconds"])
                            if not spool_backup(
                                connection, joint_daily, recipient, now=now, source=None, source_identity=None, joint=joint,
                            ):
                                raise checkpoint.CapacityError("Insufficient checkpoint runway")
                            spool = joint_daily
                        except Exception as error:
                            # This attempt made no remote writes. Preserve
                            # ordinary protection and expose the failure.
                            result["checkpoint_error"] = type(error).__name__
                            if plain_done:
                                continue
                            if not may_start_backup(result):
                                break
                    if spool != joint_daily and not spool_backup(
                        connection, spool, recipient, now=now, source=source, source_identity=identity,
                    ):
                        result["deferred"].append(f"{backup_kind}: insufficient disk headroom")
                        continue
            except BlockingIOError:
                result["deferred"].append("migration backup: deploy lock busy")
                continue

            try:
                receipt = upload_spool(connection, storage, spool)
            except checkpoint.CapacityError:
                result["checkpoint_error"] = "peak_budget_exceeded"
                return result
            if receipt is not None:
                result["uploaded"].append(receipt)
                if not rotate_database_backups(connection, storage, result, root=root, migrations=migrations):
                    return result
    return result
