from datetime import datetime, timezone
import fcntl
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from deploy.offsite import database


NOW = datetime(2026, 12, 3, 23, 50, tzinfo=timezone.utc)
DAILY_BYTES = b"PGDMP\r\n\x00 encrypted daily fixture\n"


class FakeBucket:
    def __init__(self, *, interrupt: str | None = None):
        self.values: dict[str, bytes] = {}
        self.attempts: list[str] = []
        self.interrupt = interrupt

    def put_verified(self, source: Path, key: str) -> dict:
        data = source.read_bytes()
        self.attempts.append(key)
        assert self.values.setdefault(key, data) == data
        if self.interrupt is not None and key.endswith(self.interrupt):
            self.interrupt = None
            raise OSError("readback interrupted after accepting upload")
        return {"key": key, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}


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
