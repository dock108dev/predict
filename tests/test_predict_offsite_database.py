from datetime import datetime, timedelta, timezone
import fcntl
import gzip
import hashlib
import io
import json
import os
import signal
from pathlib import Path
import sqlite3
import subprocess
import sys
from types import SimpleNamespace
import zipfile

import pytest
from cryptography.exceptions import InvalidTag

from deploy.offsite import checkpoint, database
from scripts.decrypt_predict_backup import decrypt_backup
from scripts.restore_checkpoint_bundle import restore_bundle


NOW = datetime(2026, 12, 3, 23, 50, tzinfo=timezone.utc)
DAILY_BYTES = b"PGDMP\r\n\x00 encrypted daily fixture\n"


class FakeBucket:
    def __init__(self, *, interrupt: str | None = None):
        self.values: dict[str, bytes] = {}
        self.accepted: dict[str, bytes] = {}
        self.attempts: list[str] = []
        self.interrupt = interrupt
        self.interrupt_delete: str | None = None
        self.deletions: list[str] = []

    def put_verified(self, source: Path, key: str) -> dict:
        data = source.read_bytes()
        self.attempts.append(key)
        assert self.values.setdefault(key, data) == data
        self.accepted[key] = data
        if self.interrupt is not None and key.endswith(self.interrupt):
            self.interrupt = None
            raise OSError("readback interrupted after accepting upload")
        return {"key": key, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}

    def object_size(self, key: str) -> int | None:
        value = self.values.get(key)
        return len(value) if value is not None else None

    def verify_object(self, key: str, expected_sha256: str, expected_size: int) -> None:
        data = self.values.get(key)
        if data is None or len(data) != expected_size or hashlib.sha256(data).hexdigest() != expected_sha256:
            raise OSError("remote checksum mismatch")

    def delete(self, key: str) -> None:
        self.deletions.append(key)
        self.values.pop(key, None)
        if key == self.interrupt_delete:
            self.interrupt_delete = None
            raise OSError("delete readback interrupted")


@pytest.fixture(scope="module")
def recovery_certificate(tmp_path_factory):
    path = tmp_path_factory.mktemp("database-recovery-certificate")
    certificate = path / "recovery.crt"
    private_key = path / "recovery.key"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "30",
         "-subj", "/CN=Predict backup test", "-keyout", str(private_key), "-out", str(certificate)],
        check=True, capture_output=True, timeout=20,
    )
    return certificate, private_key


@pytest.fixture
def backup_root(tmp_path, monkeypatch, recovery_certificate):
    state = tmp_path / "r2"
    state.mkdir()
    (tmp_path / "deploy.lock").touch()
    (state / "recovery.crt").write_bytes(recovery_certificate[0].read_bytes())
    monkeypatch.setattr(
        database.shutil, "disk_usage",
        lambda _path: SimpleNamespace(free=database.MIN_FREE_BYTES + 1024**3),
    )
    monkeypatch.setattr(database, "database_bytes", lambda: len(DAILY_BYTES))
    monkeypatch.setattr(database, "protected_capture_pending", lambda: False)
    monkeypatch.setattr(database, "migration_archive_valid", lambda stream: not stream.read().startswith(b"truncated"))
    monkeypatch.setattr(database, "database_command", lambda *_: [
        sys.executable, "-c", f"import sys; sys.stdout.buffer.write({DAILY_BYTES!r})",
    ])
    return tmp_path, state / "ledger.sqlite"


def decrypt(data, recovery_certificate):
    certificate, private_key = recovery_certificate
    return subprocess.run(
        ["openssl", "cms", "-decrypt", "-binary", "-inform", "DER", "-recip", str(certificate),
         "-inkey", str(private_key)], input=data, capture_output=True, check=True, timeout=20,
    ).stdout


def test_migration_and_daily_uploads_restore_exact_original_bytes(backup_root, recovery_certificate):
    root, ledger = backup_root
    (root / "backups").mkdir()
    migration = root / "backups/before-migration.test.dump"
    original = b"PGDMP\n\r\x00 migration backup fixture\r\n"
    migration.write_bytes(original)
    storage = FakeBucket()
    report = database.upload_database(root, storage, ledger, now=NOW)

    migration_key = f"databases/migrations/{hashlib.sha256(original).hexdigest()}.dump.cms"
    daily_key = "databases/daily/2026-12-03.dump.cms"
    assert {upload["key"] for upload in report["uploaded"]} == {migration_key, daily_key}
    assert report["deferred"] == []
    assert decrypt(storage.values[migration_key], recovery_certificate) == original
    assert decrypt(storage.values[daily_key], recovery_certificate) == DAILY_BYTES
    for upload in report["uploaded"]:
        sidecar = json.loads(storage.values[f"{upload['key']}.sha256.json"])
        assert sidecar == upload
    assert migration.read_bytes() == original
    assert list((root / "r2/database-spool").iterdir()) == []
    assert database.upload_database(root, storage, ledger, now=NOW)["uploaded"] == []
    assert storage.attempts == [migration_key, f"{migration_key}.sha256.json", daily_key, f"{daily_key}.sha256.json"]


def test_streaming_restore_publishes_only_authenticated_plaintext(tmp_path, recovery_certificate):
    plaintext = tmp_path / "source.dump"
    sealed = tmp_path / "backup.cms"
    restored = tmp_path / "restored.dump"
    plaintext.write_bytes(DAILY_BYTES * 1024)
    with plaintext.open("rb") as source, sealed.open("wb") as output:
        database.encrypt(source, output, recovery_certificate[0])

    decrypt_backup(sealed, restored, *recovery_certificate)
    assert restored.read_bytes() == plaintext.read_bytes()
    assert restored.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        decrypt_backup(sealed, restored, *recovery_certificate)

    damaged = bytearray(sealed.read_bytes())
    damaged[-7] ^= 1
    sealed.write_bytes(damaged)
    unavailable = tmp_path / "unauthenticated.dump"
    with pytest.raises(InvalidTag):
        decrypt_backup(sealed, unavailable, *recovery_certificate)
    assert not unavailable.exists()
    assert not list(tmp_path.glob(".predict-decrypt-*"))


@pytest.mark.parametrize("interrupted_object", [".dump.cms", ".sha256.json"])
def test_uncertain_upload_reuses_durable_sealed_dump(backup_root, monkeypatch, interrupted_object):
    root, ledger = backup_root
    storage = FakeBucket(interrupt=interrupted_object)
    with pytest.raises(OSError, match="readback interrupted"):
        database.upload_database(root, storage, ledger, now=NOW)
    spool = root / "r2/database-spool/daily-2026-12-03.dump.cms"
    key = "databases/daily/2026-12-03.dump.cms"
    expected = storage.values[key]
    assert spool.read_bytes() == expected

    def no_new_dump(*_):
        raise AssertionError("Completed encrypted spool must not be regenerated")

    monkeypatch.setattr(database, "encrypt_daily", no_new_dump)
    upload, = database.upload_database(root, storage, ledger, now=NOW)["uploaded"]
    assert upload["sha256"] == hashlib.sha256(expected).hexdigest()
    assert json.loads(storage.values[f"{key}.sha256.json"]) == upload
    assert storage.attempts.count(key) == 2
    assert storage.attempts.count(f"{key}.sha256.json") == (1 if interrupted_object == ".dump.cms" else 2)
    assert not spool.exists()


def test_incomplete_pg_dump_never_uploads(backup_root, monkeypatch):
    root, ledger = backup_root
    storage = FakeBucket()
    monkeypatch.setattr(database, "database_command", lambda *_: [
        sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'PGDMP partial'); sys.exit(4)",
    ])
    with pytest.raises(RuntimeError, match="pg_dump failed"):
        database.upload_database(root, storage, ledger, now=NOW)
    assert storage.attempts == []
    assert list((root / "r2/database-spool").iterdir()) == []


def test_busy_deploy_defers_migration_file_but_allows_online_dump(backup_root, monkeypatch):
    root, ledger = backup_root
    storage = FakeBucket()
    monkeypatch.setattr(database, "DEPLOY_LOCK_WAIT_SECONDS", 0)
    with (root / "deploy.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = database.upload_database(root, storage, ledger, now=NOW)
    assert result["deferred"] == ["migration backup: deploy lock busy"]
    backup, = result["uploaded"]
    assert backup["key"].startswith("databases/daily/")


def test_low_disk_defers_new_database_dump(backup_root, monkeypatch):
    root, ledger = backup_root
    storage = FakeBucket()
    monkeypatch.setattr(database.shutil, "disk_usage", lambda _: SimpleNamespace(free=database.MIN_FREE_BYTES))
    assert database.upload_database(root, storage, ledger, now=NOW)["deferred"] == [
        "daily: insufficient disk headroom",
    ]
    assert storage.attempts == []
    assert list((root / "r2/database-spool").iterdir()) == []


def test_daily_dump_rechecks_capture_priority_after_migration_upload(backup_root, monkeypatch):
    root, ledger = backup_root
    backups = root / "backups"
    backups.mkdir()
    (backups / "before-migration.fixture.dump").write_bytes(b"existing migration dump")
    storage = FakeBucket()
    checks = iter([False, True])
    monkeypatch.setattr(database, "protected_capture_pending", lambda: next(checks))

    result = database.upload_database(root, storage, ledger, now=NOW)

    backup, = result["uploaded"]
    assert backup["key"].startswith("databases/migrations/")
    assert result["deferred"] == ["protected capture due"]
    assert all("daily" not in key for key in storage.attempts)


def test_migration_source_modified_during_encryption_never_publishes(backup_root, monkeypatch):
    root, ledger = backup_root
    backups = root / "backups"
    backups.mkdir()
    source = backups / "before-migration.fixture.dump"
    source.write_bytes(b"first bytes")
    storage = FakeBucket()
    encrypt = database.encrypt

    def mutate_then_encrypt(original, output, recipient):
        source.write_bytes(b"other bytes")
        encrypt(original, output, recipient)

    monkeypatch.setattr(database, "encrypt", mutate_then_encrypt)
    with pytest.raises(RuntimeError, match="changed during encryption"):
        database.upload_database(root, storage, ledger, now=NOW)
    assert not storage.attempts
    assert not list((root / "r2/database-spool").iterdir())


def existing_backups(backup_root):
    root, ledger = backup_root
    backups = root / "backups"
    backups.mkdir()
    migration = backups / "before-migration.fixture.dump"
    migration.write_bytes(b"old migration dump retained locally")
    os.utime(migration, (1, 1))
    migration_key = f"databases/migrations/{hashlib.sha256(migration.read_bytes()).hexdigest()}.dump.cms"
    oldest_daily = "databases/daily/2026-12-01.dump.cms"
    recent_daily = "databases/daily/2026-12-02.dump.cms"
    unrelated = "routine/v1/sportsgameodds/2026-12-01/unrelated.jsonl.zst"
    storage = FakeBucket()
    connection = sqlite3.connect(ledger)
    with connection:
        connection.execute(
            "CREATE TABLE offsite_database (object_key TEXT PRIMARY KEY, sha256 TEXT, bytes INTEGER, verified_at TEXT)",
        )
        for key, timestamp in (
            (migration_key, "2025-01-01T02:00:00+00:00"),
            (oldest_daily, "2025-01-01T02:00:00+00:00"),
            (recent_daily, "2025-01-02T02:00:00+00:00"),
            (unrelated, "2025-01-03T02:00:00+00:00"),
        ):
            data = key.encode()
            digest = hashlib.sha256(data).hexdigest()
            storage.values[key] = data
            storage.values[database.checksum_key(key)] = database.checksum_payload(key, digest, len(data))
            connection.execute("INSERT INTO offsite_database VALUES (?, ?, ?, ?)", (key, digest, len(data), timestamp))
    connection.close()
    return storage, migration, migration_key, oldest_daily, recent_daily, unrelated


def write_migration(root, sequence):
    backups = root / "backups"
    backups.mkdir(exist_ok=True)
    source = backups / f"before-migration.fixture{sequence}.dump"
    source.write_bytes(f"PGDMP migration {sequence}".encode())
    os.utime(source, (sequence, sequence))
    key = f"databases/migrations/{hashlib.sha256(source.read_bytes()).hexdigest()}.dump.cms"
    return source, key


@pytest.mark.parametrize("latest", [False, True])
def test_migration_backlog_drains_one_per_run_without_losing_latest_daily(backup_root, recovery_certificate, latest):
    root, ledger = backup_root
    if latest:
        (root / "r2" / database.RETENTION).write_text("latest")
    storage = FakeBucket()
    migrations = [write_migration(root, sequence) for sequence in range(1, 6)]
    newest, newest_key = migrations[-1]
    daily = "databases/daily/2026-12-03.dump.cms"

    first = database.upload_database(root, storage, ledger, now=NOW)
    assert [receipt["key"] for receipt in first["uploaded"]] == [newest_key, daily]
    assert first["local_migrations_pending"] == [source.name for source, _ in reversed(migrations[:-2])]
    for source, key in migrations[:-2]:
        expected = source.read_bytes()
        report = database.upload_database(root, storage, ledger, now=NOW)
        assert [receipt["key"] for receipt in report["uploaded"]] == [key]
        assert report["local_migrations_reclaimed"] == [
            {"file": source.name, "offsite_key": key, "bytes": len(expected)},
        ]
        assert not source.exists()
        assert decrypt(storage.accepted[key], recovery_certificate) == expected
        assert daily in report["kept"] and daily in storage.values
    assert database.migration_files(root) == [newest, migrations[-2][0]]
    idle = database.upload_database(root, storage, ledger, now=NOW)
    assert idle["uploaded"] == idle["local_migrations_pending"] == []


@pytest.mark.parametrize("damage", ["ciphertext", "sidecar"])
def test_archived_migration_must_verify_again_before_local_reclaim(backup_root, damage):
    root, ledger = backup_root
    storage = FakeBucket()
    old, key = write_migration(root, 1)
    database.upload_database(root, storage, ledger, now=NOW)
    write_migration(root, 2)
    database.upload_database(root, storage, ledger, now=NOW)
    write_migration(root, 3)
    affected = key if damage == "ciphertext" else database.checksum_key(key)
    storage.values[affected] = b"x" * len(storage.values[affected])
    attempts = storage.attempts.copy()

    report = database.upload_database(root, storage, ledger, now=NOW)

    assert report["retention_blocked"] == f"{affected}: remote checksum mismatch"
    assert report["local_migrations_pending"] == [old.name]
    assert report["local_migrations_reclaimed"] == storage.deletions == []
    assert old.is_file()
    assert storage.attempts == attempts


def test_reclaim_preserves_source_replaced_after_remote_readback(backup_root, monkeypatch):
    root, ledger = backup_root
    storage = FakeBucket()
    old, key = write_migration(root, 1)
    database.upload_database(root, storage, ledger, now=NOW)
    write_migration(root, 2)
    database.upload_database(root, storage, ledger, now=NOW)
    write_migration(root, 3)
    verify = storage.verify_object
    replacement = b"replacement migration dump"

    def verify_then_replace(object_key, digest, size):
        verify(object_key, digest, size)
        if object_key == key:
            old.write_bytes(replacement)

    monkeypatch.setattr(storage, "verify_object", verify_then_replace)
    report = database.upload_database(root, storage, ledger, now=NOW)

    assert report["local_migrations_reclaimed"] == []
    assert report["local_migrations_pending"] == [old.name]
    assert old.read_bytes() == replacement


@pytest.mark.parametrize("latest", [False, True])
def test_retired_copy_is_reverified_off_host_before_removing_local_source(backup_root, recovery_certificate, latest):
    root, ledger = backup_root
    if latest:
        (root / "r2" / database.RETENTION).write_text("latest")
    storage = FakeBucket()
    old, key = write_migration(root, 1)
    original = old.read_bytes()
    for day in range(3):
        database.upload_database(root, storage, ledger, now=NOW + timedelta(days=day))
    assert key not in storage.values and old.is_file()
    write_migration(root, 2)
    write_migration(root, 3)
    at = NOW + timedelta(days=2)
    database.upload_database(root, storage, ledger, now=at)

    storage.interrupt = database.checksum_key(key)
    with pytest.raises(OSError, match="readback interrupted"):
        database.upload_database(root, storage, ledger, now=at)
    assert old.is_file()
    report = database.upload_database(root, storage, ledger, now=at)

    assert report["local_migrations_reclaimed"] == [
        {"file": old.name, "offsite_key": key, "bytes": len(original)},
    ]
    assert not old.exists()
    assert decrypt(storage.accepted[key], recovery_certificate) == original
    assert key in report["retired"] and key not in storage.values
    for _ in range(2):
        assert not database.upload_database(root, storage, ledger, now=at)["uploaded"]


def test_reclaim_reopens_daily_spool_headroom_after_migration(backup_root, monkeypatch):
    root, ledger = backup_root
    storage = FakeBucket()
    old, _ = write_migration(root, 1)
    database.upload_database(root, storage, ledger, now=NOW)
    write_migration(root, 2)
    database.upload_database(root, storage, ledger, now=NOW)
    write_migration(root, 3)
    low = database.MIN_FREE_BYTES + database.ENCODING_ALLOWANCE
    monkeypatch.setattr(database.shutil, "disk_usage", lambda _: SimpleNamespace(
        free=low if old.exists() else low + 1024**3,
    ))

    report = database.upload_database(root, storage, ledger, now=NOW + timedelta(days=1))

    assert not old.exists()
    assert report["deferred"] == []
    assert any(receipt["key"].startswith("databases/daily/") for receipt in report["uploaded"])


def test_fourth_backup_rotates_oldest_verified_with_legacy_ledger_and_preserves_unrelated(backup_root):
    root, ledger = backup_root
    storage, local_migration, migration, oldest, recent, unrelated = existing_backups(backup_root)
    report = database.upload_database(root, storage, ledger, now=NOW)

    new, = [receipt["key"] for receipt in report["uploaded"]]
    assert report["kept"] == [new, recent, oldest]
    assert report["retired"] == [migration]
    assert storage.deletions == [migration, database.checksum_key(migration)]
    assert local_migration.read_bytes() == b"old migration dump retained locally"
    assert unrelated in storage.values
    assert database.checksum_key(unrelated) in storage.values
    assert database.upload_database(root, storage, ledger, now=NOW)["uploaded"] == []
    assert migration not in storage.attempts


def test_failed_fourth_backup_does_not_rotate_an_earlier_backup(backup_root):
    root, ledger = backup_root
    storage, *_ = existing_backups(backup_root)
    storage.interrupt = ".sha256.json"
    with pytest.raises(OSError, match="readback interrupted"):
        database.upload_database(root, storage, ledger, now=NOW)
    assert storage.deletions == []


@pytest.mark.parametrize("missing", ["recent_dump", "candidate_checksum"])
def test_missing_backup_evidence_blocks_rotation(backup_root, missing):
    root, ledger = backup_root
    storage, _, migration, _, recent, _ = existing_backups(backup_root)
    storage.values.pop(recent if missing == "recent_dump" else database.checksum_key(migration))
    report = database.upload_database(root, storage, ledger, now=NOW)
    assert storage.deletions == []
    assert report["retired"] == []
    assert any(reason.startswith("database retention: ") for reason in report["deferred"])

    attempts = storage.attempts.copy()
    following_day = database.upload_database(root, storage, ledger, now=NOW + timedelta(days=1))
    assert following_day["deferred"] == report["deferred"]
    assert following_day["uploaded"] == []
    assert storage.attempts == attempts


def test_checksum_with_equal_length_but_different_bytes_blocks_rotation(backup_root):
    root, ledger = backup_root
    storage, _, _, _, recent, _ = existing_backups(backup_root)
    key = database.checksum_key(recent)
    storage.values[key] = b"x" * len(storage.values[key])
    report = database.upload_database(root, storage, ledger, now=NOW)
    assert report["retention_blocked"] == f"{key}: remote checksum mismatch"
    assert storage.deletions == []


def test_encrypted_dump_with_equal_length_but_different_bytes_blocks_rotation(backup_root):
    root, ledger = backup_root
    storage, _, migration, _, recent, _ = existing_backups(backup_root)
    storage.values[recent] = b"x" * len(storage.values[recent])
    report = database.upload_database(root, storage, ledger, now=NOW)

    assert report["deferred"] and report["retired"] == []
    assert report["retention_blocked"] == f"{recent}: remote checksum mismatch"
    assert report["last_verified_backup_at"]
    assert storage.deletions == []
    assert migration in storage.values and database.checksum_key(migration) in storage.values
    attempts = storage.attempts.copy()
    following_day = database.upload_database(root, storage, ledger, now=NOW + timedelta(days=1))
    assert following_day["last_verified_backup_at"] == report["last_verified_backup_at"]
    assert following_day["uploaded"] == []
    assert storage.attempts == attempts


@pytest.mark.parametrize("after_sidecar", [False, True])
def test_restart_completes_an_interrupted_retirement(backup_root, after_sidecar):
    root, ledger = backup_root
    storage, local_migration, migration, oldest, recent, _ = existing_backups(backup_root)
    checksum = database.checksum_key(migration)
    storage.interrupt_delete = checksum if after_sidecar else migration
    blocked = database.upload_database(root, storage, ledger, now=NOW)
    assert "delete readback interrupted" in blocked["retention_blocked"]
    assert migration not in storage.values
    assert (checksum in storage.values) == (not after_sidecar)

    report = database.upload_database(root, storage, ledger, now=NOW)
    assert report["kept"] == ["databases/daily/2026-12-03.dump.cms", recent, oldest]
    assert report["retired"] == [migration]
    assert report["uploaded"] == []
    assert storage.deletions == [migration, checksum]
    assert local_migration.is_file()


def test_legacy_invalid_migration_files_spools_and_remote_receipts_remain_preserved(backup_root):
    root, ledger = backup_root
    storage, migration, previous_key, _, _, _ = existing_backups(backup_root)
    invalid = migration.with_name("before-migration.invalid.dump")
    invalid.write_bytes(b"truncated archive with surviving catalog")
    invalid_digest = hashlib.sha256(invalid.read_bytes()).hexdigest()
    bad_key = f"databases/migrations/{invalid_digest}.dump.cms"
    bad_object = b"encrypted truncated archive"
    storage.values[bad_key] = bad_object
    bad_sha = hashlib.sha256(bad_object).hexdigest()
    sidecar = database.checksum_payload(bad_key, bad_sha, len(bad_object))
    storage.values[database.checksum_key(bad_key)] = sidecar
    with sqlite3.connect(ledger) as connection:
        connection.execute("INSERT INTO offsite_database VALUES (?, ?, ?, ?)", (
            bad_key, bad_sha, len(bad_object), "2026-12-03T23:00:00+00:00",
        ))
    spool_dir = root / "r2/database-spool"
    spool_dir.mkdir()
    bad_spool = spool_dir / f"migrations-{invalid_digest}.dump.cms"
    bad_spool.write_bytes(bad_object)
    partial = migration.with_name(".before-migration.partial.fixture")
    partial.write_bytes(b"unpublished archive")

    report = database.upload_database(root, storage, ledger, now=NOW)

    assert report["unqualified_migrations"] == [invalid.name]
    assert report["unqualified_backups"] == [bad_key]
    assert report["unqualified_spools"] == [bad_spool.name]
    assert len(report["kept"]) == 3
    assert report["retired"] == [previous_key]
    assert bad_key not in storage.attempts
    assert storage.values[bad_key] == bad_object
    assert storage.values[database.checksum_key(bad_key)] == sidecar
    assert bad_spool.read_bytes() == bad_object
    assert invalid.read_bytes() == b"truncated archive with surviving catalog"
    assert partial.read_bytes() == b"unpublished archive"


def test_restarted_retirement_checks_replacements_again_before_deleting_sidecar(backup_root):
    root, ledger = backup_root
    storage, _, migration, _, recent, _ = existing_backups(backup_root)
    checksum = database.checksum_key(migration)
    storage.interrupt_delete = migration
    assert database.upload_database(root, storage, ledger, now=NOW)["retention_blocked"]
    storage.values[recent] = b"x" * len(storage.values[recent])

    report = database.upload_database(root, storage, ledger, now=NOW)

    assert report["retention_blocked"] == f"{recent}: remote checksum mismatch"
    assert report["retired"] == []
    assert report["retirement_pending"] == [migration]
    assert migration not in report["kept"] and recent not in report["kept"]
    assert storage.deletions == [migration]
    assert checksum in storage.values


@pytest.mark.parametrize("drift", [False, True])
def test_upgrade_can_fill_missing_valid_replacement_and_resume_partial_retirement(backup_root, drift):
    root, ledger = backup_root
    storage, local_migration, migration, oldest, recent, _ = existing_backups(backup_root)
    local_migration.unlink()
    storage.values.pop(oldest)
    fourth = "databases/daily/2026-12-03.dump.cms"
    data = b"fourth uploaded by the legacy job"
    digest = hashlib.sha256(data).hexdigest()
    storage.values[fourth] = data
    storage.values[database.checksum_key(fourth)] = database.checksum_payload(fourth, digest, len(data))
    with sqlite3.connect(ledger) as connection:
        connection.execute("ALTER TABLE offsite_database ADD COLUMN retirement_started_at TEXT")
        connection.execute("UPDATE offsite_database SET retirement_started_at = ? WHERE object_key = ?", (
            "2026-12-03T22:20:00+00:00", oldest,
        ))
        connection.execute(
            """INSERT INTO offsite_database (object_key,sha256,bytes,verified_at) VALUES (?, ?, ?, ?)""",
            (fourth, digest, len(data), "2026-12-03T22:00:00+00:00"),
        )

    incomplete = database.upload_database(root, storage, ledger, now=NOW)
    assert incomplete["retirement_pending"] == [oldest]
    assert incomplete["retirement_pending_reason"] == "fewer than three eligible replacement backups"
    assert incomplete["kept"] == [fourth, recent]
    assert not storage.deletions

    if drift:
        storage.values[recent] = b"x" * len(storage.values[recent])
    report = database.upload_database(root, storage, ledger, now=NOW + timedelta(days=1))
    if drift:
        assert report["retention_blocked"] == f"{recent}: remote checksum mismatch"
        assert report["kept"] == [fourth]
        assert report["retirement_pending"] == [oldest]
        assert not storage.attempts and not storage.deletions
        assert database.checksum_key(oldest) in storage.values
        return
    new, = report["uploaded"]
    assert report["unqualified_backups"] == [migration]
    assert report["kept"] == [new["key"], fourth, recent]
    assert report["retirement_pending"] == []
    assert report["retired"] == [oldest]
    assert storage.deletions == [database.checksum_key(oldest)]
    assert migration in storage.values and database.checksum_key(migration) in storage.values


class CheckpointBucket(FakeBucket):
    def inventory(self):
        return {key: len(payload) for key, payload in self.values.items()}

    def _download(self, key, *, output, limit):
        assert len(self.values[key]) <= limit
        output.write(self.values[key])

    def get_verified(self, key, path, expected):
        data = self.values[key]
        self.verify_object(key, expected, len(data))
        with path.open("xb") as out:
            out.write(data)
        return {"key": key, "bytes": len(data), "sha256": expected}


@pytest.fixture
def coordinated(backup_root, monkeypatch):
    root, ledger = backup_root
    ledger = root / "r2/uploads.sqlite3"
    storage = CheckpointBucket()
    (root / "r2" / checkpoint.BUDGET).write_text("1000000")
    for group in ("state/predict-current", "state/predict-personal", "odds-archive/v1"):
        (root / group).mkdir(parents=True)
    for name in checkpoint.REQUIRED:
        path = root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        if name == checkpoint.LEDGER:
            with sqlite3.connect(path) as db:
                db.executescript("""
                    CREATE TABLE sgo_active_account_window(singleton INTEGER);
                    INSERT INTO sgo_active_account_window VALUES (1);
                    CREATE TABLE reservation(state TEXT, amount INTEGER);
                    INSERT INTO reservation VALUES ('interrupted',9);
                """)
        elif name.endswith(".sqlite3"):
            with sqlite3.connect(path) as db:
                db.executescript("""
                    CREATE TABLE receipt(sha256 TEXT, metadata TEXT);
                    CREATE TABLE archived_original(sha256 TEXT, pack TEXT);
                """)
                digest = hashlib.sha256(b"retained").hexdigest()
                db.execute("INSERT INTO receipt VALUES (?,?)", (digest, '{"state":"retained"}'))
            (path.parent / (digest + ".json.gz")).write_bytes(gzip.compress(b"retained"))
        else:
            path.write_bytes(b"preserve")
    from app.storage.odds_archive import digest, observation
    from app.storage.store import encoded
    for day in ("2026-12-03", "2026-12-02"):
        item = observation("kalshi", "top", "fixture", "event", None, f"{day}T20:00:00Z", None, {"price": "1"})
        identity = digest(["kalshi", day, [item["id"]]])
        shard = root / "odds-archive/v1/kalshi" / day / (identity + ".jsonl.gz")
        shard.parent.mkdir(parents=True)
        shard.write_bytes(gzip.compress(encoded([item["id"], *item["body"]]) + b"\n"))
    key = f"routine/v1/kalshi/2026-12-02/{identity}.jsonl.zst"
    storage.values[key] = b"verified canonical shard"
    with sqlite3.connect(ledger) as db:
        db.execute("CREATE TABLE verified(key,bytes,sha256)")
        db.execute("INSERT INTO verified VALUES (?,?,?)", (key, len(storage.values[key]),
                                                           hashlib.sha256(storage.values[key]).hexdigest()))

    def command(program, *args, interactive=False, timeout_seconds=None):
        if program == "psql":
            assert interactive
            script = """
import sys
hash_budget = False
for line in sys.stdin:
    if "SET LOCAL statement_timeout='300s'" in line: hash_budget = True
    if 'SELECT 1;' in line: print(1, flush=True)
    elif 'pg_export_snapshot' in line: print('A-B-C|2026-12-03T23:50:00+00:00', flush=True)
    elif 'json_agg(last_verified_file)' in line: print('[]', flush=True)
    elif 'FROM public.' in line:
        assert hash_budget
        print('1|' + 'e' * 64, flush=True)
"""
        else:
            assert program == "pg_dump"
            if any(arg.startswith("--snapshot") for arg in args):
                assert "--snapshot=A-B-C" in args
                assert "--compress=zstd:1" in args
                assert "--lock-wait-timeout=1s" in args
                assert 0 < timeout_seconds <= database.BACKUP_TIMEOUT_SECONDS
            script = f"import sys; sys.stdout.buffer.write({DAILY_BYTES!r})"
        return [sys.executable, "-c", script]

    monkeypatch.setattr(database, "database_command", command)
    monkeypatch.setattr(checkpoint, "sleep", lambda _: None)
    return root, storage, ledger


def test_checkpoint_compresses_original_packs_without_rewriting_them():
    pack = io.BytesIO()
    with zipfile.ZipFile(pack, "w") as original:
        original.writestr("receipt.json", b'{"ok":true}')
    data = pack.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    name = f"{checkpoint.ORIGINALS}/archive-v1/{digest}.zip"
    target = io.BytesIO()
    metadata = {"members": {}}
    with zipfile.ZipFile(target, "w") as archive:
        checkpoint.add_member(archive, metadata, name, io.BytesIO(data))
    with zipfile.ZipFile(target) as archive:
        assert archive.getinfo(name).compress_type == zipfile.ZIP_ZSTANDARD
        assert archive.read(name) == data
    assert metadata["members"][name] == [len(data), digest]


def test_dump_deadline_runs_inside_database_container():
    args = database.database_command("pg_dump", "-Fc", timeout_seconds=123)
    assert args[:7] == ["docker", "exec", "predict-db-1", "timeout", "--kill-after=5s", "123s", "pg_dump"]
    assert "timeout" not in database.database_command("psql", interactive=True)


def test_checkpoint_retries_moving_control_before_opening_transaction(coordinated, monkeypatch):
    root, storage, ledger = coordinated
    original = checkpoint.inventory
    calls = []

    def moving(directory):
        found = original(directory)
        calls.append(found)
        if len(calls) == 1:
            (root / "state/predict-current-config.json").write_bytes(b"new stable control")
        return found

    monkeypatch.setattr(checkpoint, "inventory", moving)
    monkeypatch.setattr(checkpoint.odds, "_canonical_shard", lambda *_: pytest.fail("unneeded compression"))
    report = database.upload_database(root, storage, ledger, now=NOW)
    assert len(calls) == 3
    assert report["kept"] == ["databases/daily/2026-12-03.joint.dump.cms"]
    assert {"inventory", "pg_dump", "members", "hash_availability_observation",
            "hash_native_trading_offer", "capture", "references"} <= report["checkpoint_seconds"].keys()


def test_changed_inventory_restarts_entire_snapshot_with_new_controls(coordinated, monkeypatch):
    root, _, _ = coordinated
    original = checkpoint.inventory
    calls = []
    sql = []

    def moving(directory):
        if len(calls) == 1:
            (root / "state/predict-current-config.json").write_bytes(b"next generation")
        calls.append(original(directory))
        return calls[-1]

    def query(command):
        sql.append(command.split()[0].rstrip(";"))
        return f"A-B-{len(sql)}|{NOW.isoformat()}"

    monkeypatch.setattr(checkpoint, "inventory", moving)
    token, _, files, controls = checkpoint.stable_inputs(root, NOW.date(), query)
    assert sql == ["BEGIN", "ROLLBACK", "BEGIN"]
    assert token == "A-B-3" and files == calls[2] == calls[3]
    assert controls["state/predict-current-config.json"] == b"next generation"


def test_retry_yields_to_protected_capture(coordinated, monkeypatch):
    root, _, _ = coordinated
    calls = []

    def busy(_):
        calls.append(True)
        raise checkpoint.SnapshotChanged("Active SQLite journal")

    monkeypatch.setattr(checkpoint, "inventory", busy)
    monkeypatch.setattr(database, "protected_capture_pending", lambda: True)
    with pytest.raises(ValueError, match="Protected capture"):
        checkpoint.stable_inputs(root, NOW.date(), lambda _: pytest.fail("unexpected query"))
    assert len(calls) == 1


def test_exhausted_capture_never_starts_dump(coordinated, monkeypatch):
    root, storage, ledger = coordinated
    monkeypatch.setattr(signal, "getitimer", lambda _: (0.5, 0))
    report = database.upload_database(root, storage, ledger, now=NOW)
    assert report["checkpoint_error"] == "TimeoutError"
    assert "pg_dump" not in report["checkpoint_seconds"]
    assert report["kept"] == ["databases/daily/2026-12-03.dump.cms"]


def test_coordinated_daily_roundtrip_and_uncertain_retry(coordinated, recovery_certificate):
    root, storage, ledger = coordinated
    storage.interrupt = ".sha256.json"
    assert checkpoint.status(root / "r2", NOW)["state"] == "missing"
    with pytest.raises(OSError, match="interrupted"):
        database.upload_database(root, storage, ledger, now=NOW)
    assert storage.deletions == []
    day_key = "databases/daily/2026-12-03.joint.dump.cms"
    previous = storage.values[day_key]
    (root / checkpoint.LEDGER).write_bytes(b"post-cutoff change")
    report = database.upload_database(root, storage, ledger, now=NOW)
    assert report["kept"] == [day_key] and storage.values[day_key] == previous
    assert checkpoint.status(root / "r2", NOW)["state"] == "current"
    assert checkpoint.status(root / "r2", NOW + timedelta(days=2))["state"] == "overdue"
    target = root / "restored"
    metadata = restore_bundle(storage, NOW.date(), *recovery_certificate, target)
    assert not metadata["collection_enabled"] and not (target / "collection-enabled").exists()
    assert (target / "database.dump").read_bytes() == DAILY_BYTES
    assert (target / "state/predict-odds/quota.json").read_bytes() == b"preserve"
    assert next((target / "odds-archive/v1/kalshi/2026-12-02").iterdir()).read_bytes() == b"verified canonical shard"
    current = next((root / "odds-archive/v1/kalshi/2026-12-03").iterdir())
    assert (target / current.relative_to(root)).read_bytes() == current.read_bytes()
    with sqlite3.connect(target / checkpoint.LEDGER) as db:
        assert db.execute("SELECT * FROM reservation").fetchall() == [("interrupted", 9)]
    reference, = metadata["remote"]
    storage.values[reference] = b"wrong remote"
    with pytest.raises(OSError, match="checksum"):
        restore_bundle(storage, NOW.date(), *recovery_certificate, root / "partial")
    assert not (root / "partial").exists()


@pytest.mark.parametrize("fault", ["budget", "journal", "missing", "changed", "date", "symlink", "shard", "body"])
def test_checkpoint_failure_cannot_promote_or_retire(coordinated, fault, monkeypatch):
    root, storage, ledger = coordinated
    when = NOW
    if fault == "budget":
        (root / "r2" / checkpoint.BUDGET).write_text("512")
    if fault == "journal":
        (root / (checkpoint.LEDGER + "-wal")).write_bytes(b"uncommitted pages")
    if fault == "missing":
        next((root / checkpoint.ORIGINALS).glob("*.json.gz")).unlink()
    if fault == "body":
        next((root / checkpoint.ORIGINALS).glob("*.json.gz")).write_bytes(gzip.compress(b"drift"))
    if fault == "shard":
        next((root / "odds-archive/v1/kalshi/2026-12-03").iterdir()).write_bytes(gzip.compress(b"[]"))
    if fault == "date":
        when += timedelta(days=1)
    if fault == "symlink":
        (root / "state/predict-current/linked").symlink_to(root / "r2")
    if fault == "changed":
        real = checkpoint.inventory
        def changing(directory):
            found = real(directory)
            (directory / "state/predict-current-config.json").write_bytes(os.urandom(16))
            return found
        monkeypatch.setattr(checkpoint, "inventory", changing)
    previous = storage.values.copy()
    report = database.upload_database(root, storage, ledger, now=when)
    if fault == "budget":
        assert report["checkpoint_error"] == "peak_budget_exceeded"
        assert not report["kept"] and storage.values == previous
        assert not storage.attempts
        return
    assert report["checkpoint_error"] in ("CapacityError", "ValueError")
    assert report["kept"] == [f"databases/daily/{when.date()}.dump.cms"]
    assert all(storage.values[key] == value for key, value in previous.items())
    assert all(".joint." not in key for key in storage.attempts)
    assert storage.deletions == []
    assert not list((root / "r2/database-spool").iterdir())


def test_last_joint_survives_legacy_daily_and_migration_rotation(coordinated, monkeypatch):
    root, storage, ledger = coordinated
    first = database.upload_database(root, storage, ledger, now=NOW)
    joint, = first["kept"]
    (root / "r2" / checkpoint.BUDGET).unlink()
    monkeypatch.setattr(database, "encrypt_daily", lambda out, _: out.write(b"legacy daily"))
    for sequence in range(1, 5):
        write_migration(root, sequence)
        result = database.upload_database(root, storage, ledger, now=NOW + timedelta(days=sequence))
        assert joint in result["kept"] and len(result["kept"]) <= database.DATABASE_BACKUPS_TO_KEEP
    assert joint not in storage.deletions


def test_pending_joint_frozen_on_disable_does_not_block_later_daily(coordinated, monkeypatch):
    root, storage, ledger = coordinated
    storage.interrupt = ".joint.dump.cms"
    with pytest.raises(OSError, match="interrupted"):
        database.upload_database(root, storage, ledger, now=NOW)
    pending, = (root / "r2/database-spool").glob("*.joint.dump.cms")
    sealed = pending.read_bytes()
    attempts = storage.attempts.copy()
    (root / "r2" / checkpoint.BUDGET).unlink()
    result = database.upload_database(root, storage, ledger, now=NOW)
    assert result["checkpoint_error"] == "disabled_pending_transfer"
    assert storage.attempts == attempts
    monkeypatch.setattr(database, "encrypt_daily", lambda out, _: out.write(b"legacy daily"))
    result = database.upload_database(root, storage, ledger, now=NOW + timedelta(days=1))
    assert result["kept"] == ["databases/daily/2026-12-04.dump.cms"]
    assert pending.read_bytes() == sealed
    assert storage.attempts.count("databases/daily/2026-12-03.joint.dump.cms") == 1


def test_interrupted_capture_reverts_to_plain_daily_and_exposes_failure(coordinated, monkeypatch):

    root, storage, ledger = coordinated
    handler = signal.getsignal(signal.SIGALRM)
    monkeypatch.setattr(checkpoint, "write_bundle", lambda *_: signal.raise_signal(signal.SIGALRM))
    report = database.upload_database(root, storage, ledger, now=NOW)
    assert report["checkpoint_error"] == "TimeoutError"
    assert report["kept"] == ["databases/daily/2026-12-03.dump.cms"]
    assert signal.getsignal(signal.SIGALRM) == handler


def test_joint_cannot_publish_after_local_spool_drift(coordinated, monkeypatch):
    root, storage, ledger = coordinated
    with monkeypatch.context() as patch:
        def unavailable(*_):
            raise OSError("transfer failed")
        patch.setattr(storage, "put_verified", unavailable)
        with pytest.raises(OSError, match="transfer"):
            database.upload_database(root, storage, ledger, now=NOW)
    spool, = (root / "r2/database-spool").glob("*.joint.dump.cms")
    spool.write_bytes(spool.read_bytes()[:256])
    report = database.upload_database(root, storage, ledger, now=NOW)
    assert report["checkpoint_error"] == "ValueError"
    assert storage.attempts == storage.deletions == report["kept"] == []
    assert checkpoint.status(root / "r2", NOW)["state"] == "missing"


def test_opt_in_freezes_existing_backups_separately_from_rolling_three(backup_root):
    root, ledger = backup_root
    storage, migration, *_ = existing_backups(backup_root)
    original = storage.values.copy()
    storage.inventory = lambda: {key: len(payload) for key, payload in storage.values.items()}
    (root / "r2" / checkpoint.BUDGET).write_text("1000000")
    first = database.upload_database(root, storage, ledger, now=NOW)
    assert "checkpoint_error" in first
    assert not storage.deletions
    second = database.upload_database(root, storage, ledger, now=NOW)
    assert second["checkpoint_error"] == first["checkpoint_error"]
    assert not second["uploaded"]
    (root / "r2" / checkpoint.BUDGET).unlink()
    for i in range(1, 5):
        write_migration(root, 1900000000 + i)
        report = database.upload_database(root, storage, ledger, now=NOW + timedelta(days=i))
    assert all(storage.values[key] == value for key, value in original.items())
    assert migration.read_bytes() == b"old migration dump retained locally"
    assert len(report["kept"]) == 3 + database.DATABASE_BACKUPS_TO_KEEP
    assert storage.deletions


def test_reference_verification_rejects_same_length_drift_and_caches_only_matched_etags(coordinated):
    root, storage, ledger = coordinated
    key, = storage.values
    data = storage.values[key]
    references = {key: [len(data), hashlib.sha256(data).hexdigest()]}
    calls = []
    real = storage.verify_object

    def read(name, digest, size, *, etag=None):
        calls.append((name, etag))
        real(name, digest, size)

    storage.verify_object = read
    storage.inventory_etags = {key: '"first"'}
    with sqlite3.connect(ledger) as db:
        checkpoint.verify_references(db, storage, references, storage.inventory())
        checkpoint.verify_references(db, storage, references, storage.inventory())
        assert calls == [(key, '"first"')]
        storage.inventory_etags[key] = '"second"'
        storage.values[key] = b"x" * len(data)
        with pytest.raises(OSError, match="checksum"):
            checkpoint.verify_references(db, storage, references, storage.inventory())
        assert db.execute("SELECT etag FROM checkpoint_dependency").fetchone() == ('"first"',)
    storage.inventory_etags.clear()
    result = database.upload_database(root, storage, ledger, now=NOW)
    assert result["checkpoint_error"] == "OSError"
    assert result["kept"] == ["databases/daily/2026-12-03.dump.cms"]
    assert checkpoint.status(root / "r2", NOW)["state"] == "database_only"


@pytest.mark.parametrize("latest", [False, True])
def test_same_day_upgrade_retries_capture_and_keeps_plain_until_verified(coordinated, latest):
    root, storage, ledger = coordinated
    state = root / "r2"
    if latest:
        (state / database.RETENTION).write_text("latest")
    budget = state / checkpoint.BUDGET
    budget.unlink()
    first = database.upload_database(root, storage, ledger, now=NOW)
    plain, = first["kept"]
    budget.write_text("1000000")
    journal = root / (checkpoint.LEDGER + "-wal")
    journal.write_bytes(b"busy")
    for _ in range(2):
        pending = database.upload_database(root, storage, ledger, now=NOW)
        assert pending["checkpoint_error"] == "ValueError"
        assert pending["kept"] == [plain] and not pending["uploaded"]
        assert checkpoint.status(state, NOW)["state"] == "database_only"
    journal.unlink()
    storage.interrupt = ".joint.dump.cms.sha256.json"
    with pytest.raises(OSError, match="interrupted"):
        database.upload_database(root, storage, ledger, now=NOW)
    assert plain in storage.values and not storage.deletions
    joint = plain.removesuffix(".dump.cms") + ".joint.dump.cms"
    sealed = storage.values[joint]
    report = database.upload_database(root, storage, ledger, now=NOW)
    assert storage.values[joint] == sealed
    assert storage.attempts.count(plain) == 1 and storage.attempts.count(joint) == 2
    assert checkpoint.status(state, NOW)["state"] == "current"
    assert set(report["kept"]) == ({joint} if latest else {joint, plain})
    assert report["retired"] == ([plain] if latest else [])
    assert not database.upload_database(root, storage, ledger, now=NOW)["uploaded"]


def test_latest_only_retention_preview_apply_and_interrupted_delete(backup_root):
    root, _ = backup_root
    state = root / "r2"
    (state / "upload.lock").touch()
    ledger = state / "uploads.sqlite3"
    storage, migration, migration_key, oldest, recent, unrelated = existing_backups((root, ledger))
    database.upload_database(root, storage, ledger, now=NOW - timedelta(days=1))
    previous = storage.values.copy()
    before = ledger.read_bytes()
    plan = database.review_retention(state, storage)
    assert set(plan["would_retire"]) == {oldest, migration_key}
    assert not storage.deletions and ledger.read_bytes() == before
    with pytest.raises(ValueError, match="explicit"):
        database.review_retention(state, storage, apply=True)
    (state / database.RETENTION).write_text("latest")
    storage.values[recent] = b"x" * len(previous[recent])
    assert database.review_retention(state, storage, apply=True)["retention_blocked"]
    assert storage.deletions == []
    storage.values[recent] = previous[recent]
    storage.interrupt_delete = plan["would_retire"][0]
    blocked = database.review_retention(state, storage, apply=True)
    assert blocked["retention_blocked"] and blocked["retirement_pending"]
    final = database.review_retention(state, storage, apply=True)
    assert not final["retention_blocked"] and final["kept"] == [recent]
    assert set(final["retired"]) == {oldest, migration_key}
    assert migration.exists()
    assert storage.values == {k: previous[k] for k in (recent, unrelated, database.checksum_key(recent),
                                                       database.checksum_key(unrelated))}
    assert not database.review_retention(state, storage, apply=True)["retired"]


def test_latest_only_keeps_joint_during_later_fallback_and_migration(coordinated, monkeypatch):
    root, storage, ledger = coordinated
    (root / "r2" / database.RETENTION).write_text("latest")
    joint, = database.upload_database(root, storage, ledger, now=NOW)["kept"]
    (root / "r2" / checkpoint.BUDGET).unlink()
    monkeypatch.setattr(database, "encrypt_daily", lambda out, _: out.write(b"legacy daily"))
    for number in range(1, 5):
        write_migration(root, number)
        current = NOW + timedelta(days=number)
        result = database.upload_database(root, storage, ledger, now=current)
        assert set(result["kept"]) == {joint, f"databases/daily/{current.date()}.dump.cms"}
    assert joint not in storage.deletions


def test_late_backfill_cannot_retire_newer_migration(backup_root, recovery_certificate):
    root, ledger = backup_root
    (root / "r2" / database.RETENTION).write_text("latest")
    storage = FakeBucket()
    daily, = database.upload_database(root, storage, ledger, now=NOW)["kept"]
    oldest, middle, newest = [write_migration(root, int(NOW.timestamp()) + offset)
                              for offset in (1, 2, 3)]
    at = NOW + timedelta(minutes=1)
    first = database.upload_database(root, storage, ledger, now=at)
    assert set(first["kept"]) == {daily, newest[1]}
    second = database.upload_database(root, storage, ledger, now=at)
    assert second["local_migrations_reclaimed"][0]["file"] == oldest[0].name
    assert not oldest[0].exists() and middle[0].exists()
    assert set(second["kept"]) == {daily, newest[1]}
    assert decrypt(storage.values[newest[1]], recovery_certificate) == newest[0].read_bytes()
    assert database.upload_database(root, storage, ledger, now=at)["uploaded"] == []


def test_retired_newest_migration_is_repaired_until_next_daily(backup_root):
    root, ledger = backup_root
    (root / "r2" / database.RETENTION).write_text("latest")
    storage = FakeBucket()
    database.upload_database(root, storage, ledger, now=NOW)
    source, key = write_migration(root, int(NOW.timestamp()) + 1)
    at = NOW + timedelta(minutes=1)
    database.upload_database(root, storage, ledger, now=at)
    with sqlite3.connect(ledger) as connection:
        connection.execute("UPDATE offsite_database SET retired_at=verified_at WHERE object_key=?", (key,))
    storage.values.pop(key)
    storage.values.pop(database.checksum_key(key))
    repaired = database.upload_database(root, storage, ledger, now=at)
    assert [r["key"] for r in repaired["uploaded"]] == [key]
    assert key in repaired["kept"] and source.exists()
    later = NOW + timedelta(days=1)
    assert key in database.upload_database(root, storage, ledger, now=later)["retired"]
    assert not database.upload_database(root, storage, ledger, now=later)["uploaded"]


def test_retried_daily_keeps_capture_time_and_legacy_preview_is_conservative(backup_root):
    root, _ = backup_root
    state = root / "r2"
    ledger = state / "uploads.sqlite3"
    (state / "upload.lock").touch()
    (state / database.RETENTION).write_text("latest")
    storage = FakeBucket(interrupt=".sha256.json")
    with pytest.raises(OSError, match="readback interrupted"):
        database.upload_database(root, storage, ledger, now=NOW)
    _, key = write_migration(root, int(NOW.timestamp()) + 1)
    at = NOW + timedelta(minutes=1)
    result = database.upload_database(root, storage, ledger, now=at)
    daily = "databases/daily/2026-12-03.dump.cms"
    assert set(result["kept"]) == {daily, key}
    with sqlite3.connect(ledger) as connection:
        connection.execute("DROP TABLE daily_capture")
    assert set(database.review_retention(state, storage)["would_keep"]) == {daily, key}
    with sqlite3.connect(ledger) as connection:
        connection.execute("UPDATE offsite_migration_source SET source_identity='unknown'")
        connection.execute("UPDATE offsite_database SET verified_at=?", (at.isoformat(),))
    assert set(database.review_retention(state, storage)["would_keep"]) == {daily, key}
    assert not storage.deletions
    later = NOW + timedelta(days=1)
    assert key in database.upload_database(root, storage, ledger, now=later)["retired"]
    assert database.upload_database(root, storage, ledger, now=later)["uploaded"] == []


def test_later_joint_supersedes_migration_only_after_readback(coordinated):
    root, storage, ledger = coordinated
    (root / "r2" / database.RETENTION).write_text("latest")
    source, key = write_migration(root, int(NOW.timestamp()) - 5)
    storage.interrupt = ".joint.dump.cms.sha256.json"
    with pytest.raises(OSError, match="readback interrupted"):
        database.upload_database(root, storage, ledger, now=NOW)
    assert key in storage.values and not storage.deletions
    report = database.upload_database(root, storage, ledger, now=NOW)
    assert report["kept"] == ["databases/daily/2026-12-03.joint.dump.cms"]
    assert report["retired"] == [key] and source.exists()
    assert not database.upload_database(root, storage, ledger, now=NOW)["uploaded"]


def test_latest_cap_refusal_keeps_recovery_pair_and_retries_same_spool(coordinated):
    root, storage, ledger = coordinated
    (root / "r2" / database.RETENTION).write_text("latest")
    daily, = database.upload_database(root, storage, ledger, now=NOW)["kept"]
    old, _ = write_migration(root, int(NOW.timestamp()) + 1)
    new, key = write_migration(root, int(NOW.timestamp()) + 2)
    budget = root / "r2" / checkpoint.BUDGET
    budget.write_text(str(sum(storage.inventory().values())))
    previous = storage.values.copy()
    at = NOW + timedelta(minutes=1)
    result = database.upload_database(root, storage, ledger, now=at)
    assert result["checkpoint_error"] == "peak_budget_exceeded"
    assert database.migration_files(root) == [new, old]
    assert storage.values == previous and not storage.deletions
    spool, = (root / "r2/database-spool").glob("*.dump.cms")
    sealed = spool.read_bytes()
    budget.write_text("1000000")
    assert set(database.upload_database(root, storage, ledger, now=at)["kept"]) == {daily, key}
    assert storage.values[key] == sealed and not spool.exists()


def test_interrupted_legacy_retirement_rescues_intact_newest_pair(backup_root):
    root, ledger = backup_root
    (root / "r2" / database.RETENTION).write_text("latest")
    storage = FakeBucket()
    daily, = database.upload_database(root, storage, ledger, now=NOW)["kept"]
    _, key = write_migration(root, int(NOW.timestamp()) + 1)
    at = NOW + timedelta(minutes=1)
    database.upload_database(root, storage, ledger, now=at)
    with sqlite3.connect(ledger) as connection:
        connection.execute("UPDATE offsite_database SET retirement_started_at=verified_at WHERE object_key=?", (key,))
    before = storage.attempts.copy()
    report = database.upload_database(root, storage, ledger, now=at)
    assert set(report["kept"]) == {daily, key}
    assert not report["retirement_pending"] and not storage.deletions
    assert storage.attempts == before


@pytest.mark.parametrize("sidecar", [False, True])
def test_damaged_newest_blocks_backfill_reclaim_and_retirement(backup_root, sidecar):
    root, ledger = backup_root
    (root / "r2" / database.RETENTION).write_text("latest")
    storage = FakeBucket()
    database.upload_database(root, storage, ledger, now=NOW)
    (old, old_key), _, (_, key) = [write_migration(root, int(NOW.timestamp()) + i) for i in (1, 2, 3)]
    at = NOW + timedelta(minutes=1)
    database.upload_database(root, storage, ledger, now=at)
    damaged = database.checksum_key(key) if sidecar else key
    original = storage.values.pop(damaged)
    blocked = database.upload_database(root, storage, ledger, now=at)
    assert blocked["retention_blocked"] == f"{damaged}: remote checksum mismatch"
    assert old.exists() and old_key in storage.values and not storage.deletions
    storage.values[damaged] = original
    resumed = database.upload_database(root, storage, ledger, now=at)
    assert not resumed["uploaded"] and resumed["retired"] == [old_key]
    assert not old.exists() and key in storage.values


def test_busy_reclaim_defers_remote_retirement_without_reupload(backup_root, monkeypatch):
    root, ledger = backup_root
    (root / "r2" / database.RETENTION).write_text("latest")
    storage = FakeBucket()
    database.upload_database(root, storage, ledger, now=NOW)
    (old, key), _, (_, newest) = [write_migration(root, int(NOW.timestamp()) + i) for i in (1, 2, 3)]
    at = NOW + timedelta(minutes=1)
    database.upload_database(root, storage, ledger, now=at)
    monkeypatch.setattr(database, "DEPLOY_LOCK_WAIT_SECONDS", 0)
    put = storage.put_verified
    with (root / "deploy.lock").open("rb") as lock:
        def lock_after_upload(path, object_key):
            receipt = put(path, object_key)
            if object_key == database.checksum_key(key):
                fcntl.flock(lock, fcntl.LOCK_EX)
            return receipt

        monkeypatch.setattr(storage, "put_verified", lock_after_upload)
        blocked = database.upload_database(root, storage, ledger, now=at)
        assert blocked["local_migrations_pending"] == [old.name]
        assert key in storage.values and old.exists() and not storage.deletions
    resumed = database.upload_database(root, storage, ledger, now=at)
    assert not resumed["uploaded"] and resumed["retired"] == [key]
    assert not old.exists() and newest in storage.values
