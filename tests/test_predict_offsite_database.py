from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest
from cryptography.exceptions import InvalidTag

from deploy.offsite import database
from scripts.decrypt_predict_backup import decrypt_backup


NOW = datetime(2026, 12, 3, 23, 50, tzinfo=timezone.utc)
DAILY_BYTES = b"PGDMP\r\n\x00 encrypted daily fixture\n"


class FakeBucket:
    def __init__(self, *, interrupt: str | None = None):
        self.values: dict[str, bytes] = {}
        self.attempts: list[str] = []
        self.interrupt = interrupt
        self.interrupt_delete: str | None = None
        self.deletions: list[str] = []

    def put_verified(self, source: Path, key: str) -> dict:
        data = source.read_bytes()
        self.attempts.append(key)
        assert self.values.setdefault(key, data) == data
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


def test_migration_backlog_drains_one_per_run_without_losing_latest_daily(backup_root, recovery_certificate):
    root, ledger = backup_root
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
        assert decrypt(storage.values[key], recovery_certificate) == expected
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


def test_retired_copy_is_reverified_off_host_before_removing_local_source(backup_root, recovery_certificate):
    root, ledger = backup_root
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
    assert decrypt(storage.values[key], recovery_certificate) == original
    assert key in report["kept"]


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
