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
import subprocess
from time import monotonic, sleep
import tempfile


MIGRATION_NAME = re.compile(r"before-migration\.[A-Za-z0-9]+\.dump")
SPOOL_NAME = re.compile(r"(daily|migrations)-(\d{4}-\d{2}-\d{2}|[0-9a-f]{64})\.dump\.cms")
MIN_FREE_BYTES = 6_000_000_000
ENCODING_ALLOWANCE = 64 * 1024 * 1024
BACKUP_TIMEOUT_SECONDS = 600
DEPLOY_LOCK_WAIT_SECONDS = 15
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


def latest_migration(root: Path) -> Path | None:
    directory = root / "backups"
    if not directory.is_dir():
        return None
    backups = (
        (path.stat().st_mtime_ns, path)
        for path in directory.iterdir()
        if MIGRATION_NAME.fullmatch(path.name) and not path.is_symlink() and path.is_file()
    )
    return max(backups, default=(0, None))[1]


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


def spool_backup(spool: Path, recipient: Path, *, source: Path | None) -> bool:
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
                    encrypt(original, output, recipient)
            output.flush()
            os.fsync(output.fileno())
        os.link(staging, spool)
        directory = os.open(spool.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        staging.unlink(missing_ok=True)
    return True


def verified(connection: sqlite3.Connection, key: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM offsite_database WHERE object_key = ?", (key,),
    ).fetchone() is not None


def migration_digest(connection: sqlite3.Connection, source: Path) -> str:
    stat = source.stat()
    identity = json.dumps([source.name, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns])
    cached = connection.execute(
        "SELECT sha256 FROM offsite_migration_source WHERE source_identity = ?", (identity,),
    ).fetchone()
    if cached is not None:
        return cached[0]
    with source.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    with connection:
        connection.execute(
            "INSERT INTO offsite_migration_source (source_identity, sha256) VALUES (?, ?)", (identity, digest),
        )
    return digest


def upload_spool(connection: sqlite3.Connection, storage, spool: Path, now: datetime) -> dict | None:
    key = object_key(spool.name)
    receipt = None
    if not verified(connection, key):
        receipt = storage.put_verified(spool, key)
        checksum_key = f"{key}.sha256.json"
        checksum = {"key": key, "sha256": receipt["sha256"], "bytes": receipt["bytes"]}
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", prefix=".database-checksum-", dir=spool.parent,
        ) as sidecar:
            json.dump(checksum, sidecar, sort_keys=True, separators=(",", ":"))
            sidecar.write("\n")
            sidecar.flush()
            storage.put_verified(Path(sidecar.name), checksum_key)
        with connection:
            connection.execute(
                "INSERT INTO offsite_database (object_key, sha256, bytes, verified_at) VALUES (?, ?, ?, ?)",
                (key, receipt["sha256"], receipt["bytes"], now.isoformat()),
            )
    # R2 must have verified both objects before removing the transfer spool.
    spool.unlink()
    return receipt


def upload_database(root: Path, storage, ledger: Path, *, now: datetime) -> dict:
    """Send the newest migration dump and one online dump per UTC day."""
    now = now.astimezone(timezone.utc)
    state = root / "r2"
    recipient = state / "recovery.crt"
    if not recipient.is_file():
        raise FileNotFoundError("Missing off-site database recovery certificate")
    spool_directory = state / "database-spool"
    spool_directory.mkdir(mode=0o700, exist_ok=True)
    result: dict[str, list] = {"uploaded": [], "deferred": []}
    with closing(sqlite3.connect(ledger)) as connection:
        with connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS offsite_database (
                    object_key TEXT PRIMARY KEY, sha256 TEXT NOT NULL, bytes INTEGER NOT NULL,
                    verified_at TEXT NOT NULL
                )""",
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS offsite_migration_source (
                    source_identity TEXT PRIMARY KEY, sha256 TEXT NOT NULL
                )""",
            )

        for staging in spool_directory.glob("*.dump.partial"):
            if SPOOL_NAME.fullmatch(staging.with_suffix(".cms").name):
                staging.unlink()
        for spool in sorted(spool_directory.glob("*.dump.cms")):
            receipt = upload_spool(connection, storage, spool, now)
            if receipt is not None:
                result["uploaded"].append(receipt)

        daily = spool_directory / f"daily-{now.date()}.dump.cms"
        for backup_kind in ("migrations", "daily"):
            # The release lock protects migration files. The online dump takes
            # a PostgreSQL snapshot and must allow ordinary deploys to proceed.
            lock = shared_deploy_lock(root) if backup_kind == "migrations" else nullcontext()
            try:
                with lock:
                    source = latest_migration(root) if backup_kind == "migrations" else None
                    if backup_kind == "migrations":
                        if source is None:
                            continue
                        identifier = migration_digest(connection, source)
                        spool = spool_directory / f"migrations-{identifier}.dump.cms"
                    else:
                        spool = daily

                    if verified(connection, object_key(spool.name)):
                        continue
                    try:
                        protected = protected_capture_pending()
                    except (OSError, subprocess.SubprocessError):
                        result["deferred"].append("protected capture state unavailable")
                        break
                    if protected:
                        result["deferred"].append("protected capture due")
                        break
                    if not spool_backup(spool, recipient, source=source):
                        result["deferred"].append(f"{backup_kind}: insufficient disk headroom")
                        continue
            except BlockingIOError:
                result["deferred"].append("migration backup: deploy lock busy")
                continue

            receipt = upload_spool(connection, storage, spool, now)
            if receipt is not None:
                result["uploaded"].append(receipt)
    return result
