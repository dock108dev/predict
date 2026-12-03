"""Verify closed odds backup with disposable archives and a write-once store."""

from datetime import datetime, timezone
import gzip

import pytest

from app.storage.odds_archive import digest, observation
from app.storage.store import encoded
from deploy.offsite.odds import upload_odds


NOW = datetime(2026, 12, 3, 0, 30, tzinfo=timezone.utc)
FEED = "sportsgameodds"


@pytest.fixture
def zstd():
    return pytest.importorskip("compression.zstd")


class MemoryStore:
    def __init__(self):
        self.objects = {}
        self.attempts = []
        self.lose_confirmation = False

    def put_verified(self, source, key):
        payload = source.read_bytes()
        self.attempts.append((key, payload))
        assert self.objects.setdefault(key, payload) == payload
        if self.lose_confirmation:
            raise TimeoutError("simulated reply lost after object persisted")
        return {"bytes": len(payload)}


def write_shard(root, day, label, *, codec=gzip, suffix="gz", clock_day=None):
    item = observation(
        FEED, "top", label, "fixture-sgo-event", None, f"{clock_day or day}T23:59:00Z",
        None, {"price": "-110", "name": "Montréal"},
    )
    identity = digest([FEED, day, [item["id"]]])
    raw = encoded([item["id"], *item["body"]]) + b"\n"
    source = root / "v1" / FEED / day / f"{identity}.jsonl.{suffix}"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(codec.compress(raw))
    key = f"routine/v1/{FEED}/{day}/{identity}.jsonl.zst"
    return source, raw, key


def test_only_closed_utc_receipt_days_upload_with_one_key_per_shard(tmp_path, zstd):
    root = tmp_path / "archive"
    ledger = tmp_path / "private" / "odds.sqlite3"
    store = MemoryStore()
    gzip_source, raw, key = write_shard(root, "2026-12-02", "prior")
    dual = gzip_source.with_suffix(".zst")
    dual.write_bytes(zstd.compress(raw, level=18))
    zstd_source, zstd_raw, zstd_key = write_shard(root, "2026-12-02", "already compressed", codec=zstd, suffix="zst")
    today, _, today_key = write_shard(root, "2026-12-03", "still open")
    originals = {path: path.read_bytes() for path in (gzip_source, dual, zstd_source, today)}

    result = upload_odds(root, store, ledger, now=NOW)

    assert result["errors"] == []
    assert result["uploaded"] == 2
    assert result["uploaded_bytes"] == sum(len(content) for content in store.objects.values())
    assert zstd.decompress(store.objects[key]) == raw
    assert zstd.decompress(store.objects[zstd_key]) == zstd_raw
    assert set(store.objects) == {key, zstd_key}
    assert today_key not in store.objects
    assert {path: path.read_bytes() for path in originals} == originals
    assert upload_odds(root, store, ledger, now=NOW)["uploaded"] == 0
    assert len(store.attempts) == 2


def test_retry_uses_identical_pending_bytes_after_local_compaction(tmp_path, zstd):
    root = tmp_path / "archive"
    ledger = tmp_path / "odds.sqlite3"
    store = MemoryStore()
    source, raw, key = write_shard(root, "2026-12-02", "sgo")
    store.lose_confirmation = True

    interrupted = upload_odds(root, store, ledger, now=NOW)

    assert interrupted["uploaded"] == 0
    assert interrupted["pending"] is True
    assert interrupted["errors"] == [{"key": key, "stage": "upload", "error": "TimeoutError"}]
    assert set(store.objects) == {key}
    replacement = source.with_suffix(".zst")
    replacement.write_bytes(zstd.compress(raw, level=18))
    source.unlink()
    store.lose_confirmation = False

    recovered = upload_odds(root, store, ledger, now=NOW)

    assert recovered["uploaded"] == 1
    assert recovered["pending"] is False
    assert recovered["errors"] == []
    assert store.attempts == [(key, store.objects[key])] * 2
    assert zstd.decompress(store.objects[key]) == raw


def test_bounded_cursor_keeps_progress_and_revisits_earlier_days(tmp_path, zstd):
    root = tmp_path / "archive"
    ledger = tmp_path / "odds.sqlite3"
    store = MemoryStore()
    _, raw, first = write_shard(root, "2026-11-30", "oldest")
    _, _, second = write_shard(root, "2026-12-02", "next")

    too_small = upload_odds(root, store, ledger, now=NOW, max_bytes=len(zstd.compress(raw, level=6)) - 1, max_files=1)

    assert too_small["uploaded"] == 0
    assert too_small["examined"] == 1
    assert len(too_small["errors"]) == 1
    assert set(store.objects) == set()
    assert upload_odds(root, store, ledger, now=NOW, max_files=1)["uploaded"] == 1
    assert set(store.objects) == {second}
    assert upload_odds(root, store, ledger, now=NOW, max_files=1)["uploaded"] == 1
    assert set(store.objects) == {first, second}
    _, _, late = write_shard(root, "2026-11-29", "late archive export")
    assert upload_odds(root, store, ledger, now=NOW, max_files=1)["uploaded"] == 1
    assert set(store.objects) == {first, second, late}


def test_reject_corrupt_frames_and_wrong_receipt_dates_without_stalling_next_shard(tmp_path, zstd):
    root = tmp_path / "archive"
    ledger = tmp_path / "odds.sqlite3"
    store = MemoryStore()
    broken, _, broken_key = write_shard(root, "2026-11-30", "corrupt", codec=zstd, suffix="zst")
    broken.write_bytes(b"incomplete archive frame")
    wrong_day, _, wrong_key = write_shard(root, "2026-12-01", "wrong UTC day", clock_day="2026-12-02")
    _, _, valid_key = write_shard(root, "2026-12-02", "valid")

    result = upload_odds(root, store, ledger, now=NOW)

    assert result["uploaded"] == 1
    assert set(store.objects) == {valid_key}
    assert {error["key"] for error in result["errors"]} == {broken_key, wrong_key}
    assert {error["stage"] for error in result["errors"]} == {"archive"}
    assert broken.read_bytes() == b"incomplete archive frame"
    assert wrong_day.exists()
