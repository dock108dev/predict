"""Lossless archive compaction keeps exact receipts available to old readers."""

from contextlib import nullcontext
from datetime import date, datetime, time, timezone
import gzip
from hashlib import sha256
import json
import os
import sys
from threading import Event

import pytest

from app.storage.odds_archive import digest, observation
from app.storage.odds_archive_census import census
from app.storage import odds_archive_compaction as compaction
from app.storage.odds_archive_compaction import compact
from app.storage import odds_archive_export as exporter
from app.storage.odds_archive_export import DirectoryArchive, MARKER
from app.storage.odds_archive_replay import daily, odds, read_shard, replay_event
from app.storage.store import encoded


FEED = "kalshi"
EVENT = "fixture-event"
MARKET = ["fixture-market", "away", "asks"]
OLD_DAY = date(2026, 11, 18)
NOW = datetime(2026, 11, 26, 12, tzinfo=timezone.utc)


@pytest.fixture
def archive(tmp_path):
    (tmp_path / MARKER).write_text("compaction-fixture\n")
    return DirectoryArchive(tmp_path, "compaction-fixture")


@pytest.fixture
def zstd():
    module = "compression.zstd" if sys.version_info >= (3, 14) else "zstandard"
    return pytest.importorskip(module)


def write_shard(archive, day=OLD_DAY, *, label="first", modified=None):
    received_at = f"{day.isoformat()}T11:00:00Z"
    source_at = f"{day.isoformat()}T10:59:59Z"
    items = [
        observation(
            FEED, "definition", f"fixture-contract-{label}", EVENT, None, received_at, ["definition", label],
            {"source": {"native_market_id": MARKET[0], "native_outcome_id": MARKET[1]}, "contract": {"line": "1.5"}},
        ),
        observation(
            FEED, "top", MARKET, EVENT, source_at, received_at, ["book", label],
            [*MARKET, "0.51000000000000000001", "usd", "9007199254740993.00001", "contracts", True],
        ),
    ]
    # A closed-day shard can contain many unchanged receipts. Keep them distinct
    # while making the payload repeat, as an actual collection snapshot would.
    for index in range(128):
        items.append(observation(
            FEED, "confirmation", ["fixture-market", label, index], EVENT, source_at,
            f"{day.isoformat()}T09:{index // 60:02}:{index % 60:02}Z",
            ["confirmed-book", label, index],
            {"market": MARKET, "levels": [[f"0.{price:02}", f"{price * 10}.25"] for price in range(1, 91)]},
        ))
    batch = {"feed": FEED, "receipt_day": day, "id": digest([FEED, day.isoformat(), sorted(
        item["id"] for item in items)])}
    raw = b"".join(encoded([item["id"], *item["body"]]) + b"\n" for item in items)
    path = archive.path / "v1" / FEED / day.isoformat() / f"{batch['id']}.jsonl.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(raw, compresslevel=6, mtime=0))
    modified = modified or datetime.combine(day, time(23), timezone.utc)
    os.utime(path, (modified.timestamp(), modified.timestamp()))
    return path, raw, batch


def physical_files(archive, *, shards_only=False):
    root = archive.path / "v1" if shards_only else archive.path
    return {file.relative_to(archive.path): file.read_bytes()
            for file in root.rglob("*") if file.is_file()}


def replay(archive):
    return replay_event(archive.path, FEED, EVENT, OLD_DAY, OLD_DAY, "2026-11-18T11:01:00Z")


def test_dry_run_excludes_recent_days_and_recently_written_late_shards(archive):
    write_shard(archive)
    write_shard(archive, date(2026, 11, 23))
    write_shard(archive, date(2026, 11, 24))
    write_shard(archive, label="late", modified=NOW)
    before = physical_files(archive)

    result = compact(archive, now=NOW, dry_run=True)

    assert result["candidates"] == 2
    assert result["compacted"] == 0
    assert result["saved_bytes"] == 0
    assert not result["errors"]
    assert physical_files(archive) == before


def test_compaction_and_rollback_preserve_exact_decoded_bytes_and_replay(archive, zstd):
    source, raw, _ = write_shard(archive)
    replacement = source.with_suffix(".zst")
    source_size = source.stat().st_size
    changes = replay(archive)
    captured_rows = read_shard(source, FEED, OLD_DAY.isoformat())
    prior_daily = daily(archive.path, OLD_DAY)[FEED]
    prior_census = census(archive.path)["feeds"][FEED]

    result = compact(archive, now=NOW)

    assert result["compacted"] == 1
    assert not result["errors"]
    assert not source.exists()
    assert replacement.exists()
    assert zstd.decompress(replacement.read_bytes()) == raw
    assert result["before_bytes"] == source_size
    assert result["after_bytes"] == replacement.stat().st_size
    assert result["saved_bytes"] == source_size - replacement.stat().st_size > 0
    assert replay(archive) == changes
    assert read_shard(source, FEED, OLD_DAY.isoformat()) == captured_rows
    witness = odds(changes, FEED, EVENT, MARKET)
    assert witness["definition"]["contract"]["line"] == "1.5"
    assert witness["price"] == "0.51000000000000000001"
    actual_daily = daily(archive.path, OLD_DAY)[FEED]
    assert actual_daily == dict(prior_daily, compressed_bytes=replacement.stat().st_size)
    after_census = census(archive.path)["feeds"][FEED]
    for key in ("files", "verified_records", "records_by_kind", "distinct_events",
                "first_received_at", "last_received_at", "first_source_at", "last_source_at"):
        assert after_census[key] == prior_census[key]
    assert after_census["compressed_bytes"] == replacement.stat().st_size

    restored = compact(archive, now=NOW, restore_gzip=True)
    assert restored["compacted"] == 1
    assert not restored["errors"]
    assert not replacement.exists()
    assert gzip.decompress(source.read_bytes()) == raw
    assert read_shard(replacement, FEED, OLD_DAY.isoformat()) == captured_rows
    assert replay(archive) == changes


def test_reader_counts_verified_dual_copies_once_and_retry_removes_old_copy(archive, zstd):
    source, raw, _ = write_shard(archive)
    changes = replay(archive)
    replacement = source.with_suffix(".zst")
    replacement.write_bytes(zstd.compress(raw, level=8))
    installed = replacement.read_bytes()

    assert replay(archive) == changes
    assert daily(archive.path, OLD_DAY)[FEED]["files"] == 1
    feed = census(archive.path)["feeds"][FEED]
    assert feed["files"] == 1
    assert feed["verified_records"] == len(changes)

    result = compact(archive, now=NOW)

    assert result["compacted"] == 1
    assert not result["errors"]
    assert not source.exists()
    assert replacement.read_bytes() == installed
    assert compact(archive, now=NOW)["compacted"] == 0


def test_late_exporter_retry_reuses_verified_compacted_path(archive, zstd):
    source, raw, batch = write_shard(archive)
    replacement = source.with_suffix(".zst")
    assert compact(archive, now=NOW)["compacted"] == 1
    before = physical_files(archive, shards_only=True)

    receipt = archive.write(batch, raw)

    assert receipt == {
        "path": replacement.relative_to(archive.path).as_posix(),
        "bytes": replacement.stat().st_size,
        "sha256": sha256(raw).hexdigest(),
    }
    assert not source.exists()
    assert physical_files(archive, shards_only=True) == before
    with pytest.raises(ValueError, match="odds_archive_remote_content_conflict"):
        archive.write(batch, raw.replace(b"confirmed-book", b"corrupted-book", 1))
    assert physical_files(archive, shards_only=True) == before


@pytest.mark.parametrize(
    "interval, backed_up_at, expected", [(0, None, []), (60, None, [60, 120]), (60, 60, [90])],
)
def test_scheduled_compaction_runs_between_normal_export_turns(archive, monkeypatch, interval, backed_up_at, expected):
    stop = Event()
    seconds = 0
    claims = []
    conversions = []

    class ExportConnection:
        def execute(self, query, args=None):
            if "pg_try_advisory_lock" in query:
                assert args == (exporter.LOCK,)
                self.result = {"held": True}
            else:
                assert "SELECT staged_bytes" in query
                self.result = {"staged_bytes": exporter.COMPACTION_STAGING_CEILING if seconds == backed_up_at else 0}
            return self

        def fetchone(self):
            return self.result

    def step(delay):
        nonlocal seconds
        seconds += delay
        if seconds >= 150:
            stop.set()

    def no_staged_batch(db, *, feed):
        claims.append((seconds, feed))

    def compact_after_export(selected):
        assert selected is archive
        conversions.append(seconds)
        if len(conversions) == 1:
            raise OSError("temporary file problem")
        return {"compacted": 1, "errors": []}

    monkeypatch.setattr(exporter, "connect", lambda: nullcontext(ExportConnection()))
    monkeypatch.setattr(exporter, "monotonic", lambda: seconds)
    monkeypatch.setattr(exporter, "claim", no_staged_batch)
    monkeypatch.setattr(exporter, "compact", compact_after_export)
    monkeypatch.setattr(stop, "wait", step)

    exporter.run(archive, stop, compaction_interval=interval)

    assert conversions == expected
    assert claims == [(when, feed) for when in range(0, 150, exporter.CHECK_INTERVAL)
                      for feed in sorted(exporter.FEEDS)]


@pytest.mark.parametrize(
    "existing_encoding", ["invalid-frame", "invalid-row", "equivalent-records-with-different-bytes"],
)
def test_bad_replacement_and_corrupt_gzip_leave_originals_untouched(archive, zstd, existing_encoding):
    source, raw, _ = write_shard(archive)
    replacement = source.with_suffix(".zst")
    if existing_encoding == "invalid-frame":
        replacement.write_bytes(b"incomplete zstd")
    else:
        alternative = (raw.replace(b"confirmed-book", b"tampered-book", 1) if existing_encoding == "invalid-row"
                       else raw.replace(b"\n", b"\r\n"))
        replacement.write_bytes(zstd.compress(alternative))
    corrupt_source, _, _ = write_shard(archive, label="corrupt")
    corrupt_source.write_bytes(b"incomplete original gzip")
    modified_at = datetime.combine(OLD_DAY, time(23), timezone.utc).timestamp()
    os.utime(corrupt_source, (modified_at, modified_at))
    before = physical_files(archive, shards_only=True)

    result = compact(archive, now=NOW)

    assert result["compacted"] == 0
    assert len(result["errors"]) == 2
    assert physical_files(archive, shards_only=True) == before


def test_shard_and_compressed_byte_limits_bound_each_pass(archive, zstd):
    sources = [write_shard(archive, label=str(index))[0] for index in range(3)]
    smallest = min(source.stat().st_size for source in sources)
    largest = max(source.stat().st_size for source in sources)
    before = physical_files(archive, shards_only=True)

    no_runway = compact(archive, now=NOW, max_bytes=smallest - 1)
    assert no_runway["compacted"] == 0
    assert physical_files(archive, shards_only=True) == before

    one_shard = compact(archive, now=NOW, max_shards=1)
    assert one_shard["compacted"] == 1
    assert sum(source.exists() for source in sources) == 2

    one_shard_by_bytes = compact(archive, now=NOW, max_bytes=largest)
    assert one_shard_by_bytes["compacted"] == 1
    assert one_shard_by_bytes["before_bytes"] <= largest
    assert sum(source.exists() for source in sources) == 1


def test_one_shard_turn_pages_through_retained_partitions_after_restart(archive, monkeypatch):
    days = [date(2026, 11, number) for number in (18, 19, 20, 21)]
    paths = {}
    for day_index, day in enumerate(days):
        # Put most of the history inside one partition so a date cap by itself
        # could not pass this test.
        count = (282, 8, 2, 8)[day_index]
        directory = archive.path / 'v1' / FEED / day.isoformat()
        directory.mkdir(parents=True)
        modified = datetime.combine(day, time(23), timezone.utc).timestamp()
        for index in range(count):
            path = directory / f'{digest([day.isoformat(), index])}.jsonl.gz'
            item = observation(FEED, 'definition', str(index), EVENT, None,
                               f'{day.isoformat()}T11:00:00Z', ['definition', index], {'index': index})
            path.write_bytes(gzip.compress(encoded([item['id'], *item['body']]) + b'\n', mtime=0))
            os.utime(path, (modified, modified))
            paths[path] = path.read_bytes()

    unreadable = archive.path / 'v1' / FEED / days[2].isoformat()
    disappeared = next(path for path in paths if path.parent.name == days[1].isoformat())
    examined = []
    original_reader = compaction.read_page
    original_stat = compaction.regular_file

    def read_page(directory, offset, identity):
        if directory == unreadable:
            raise PermissionError(13, 'Permission denied', directory)
        return original_reader(directory, offset, identity)

    def regular_file(path):
        if path == disappeared:
            raise FileNotFoundError(path)
        return original_stat(path)

    def retry_next_cycle(selected, source, original, *, restore_gzip):
        assert not restore_gzip
        examined.append(source)
        if len(examined) == 1:
            raise ValueError('corrupt fixture shard')
        return None

    monkeypatch.setattr(compaction, 'read_page', read_page)
    monkeypatch.setattr(compaction, 'regular_file', regular_file)
    monkeypatch.setattr(compaction, 'repack', retry_next_cycle)

    reports = [compact(archive, now=NOW, max_shards=1)]
    assert reports[0]['entries_visited'] < 300
    assert reports[0]['examined'] == 1
    first = examined[0]
    # Reopening constructs a new archive adapter. No directory handle or
    # in-memory queue survives between otherwise independent invocations.
    reopened = DirectoryArchive(archive.path, 'compaction-fixture')
    for _ in range(len(paths) + len(days)):
        report = compact(reopened, now=NOW, max_shards=1)
        reports.append(report)
        assert report['discovery_pages'] <= compaction.PAGES_PER_TURN
        assert report['examined'] <= 1
        if report['cycle_complete']:
            break
    assert reports[-1]['cycle_complete']
    assert examined[1] != first
    assert len(examined) == len(set(examined)) == 297
    assert set(examined) == {path for path in paths if path.parent != unreadable and path != disappeared}
    assert any(error['path'].endswith(days[2].isoformat()) for report in reports for error in report['errors'])
    assert compact(reopened, now=NOW, max_shards=1)['examined'] == 1
    assert examined[-1] == first
    assert physical_files(archive, shards_only=True) == {
        path.relative_to(archive.path): original for path, original in paths.items()
    }
    print(f'archive discovery: {len(paths)} retained paths, first turn visited {reports[0]["entries_visited"]}, '
          f'maximum {max(report["entries_visited"] for report in reports)} entries per turn, '
          f'{len(reports)} turns and {len(set(examined))} readable shards examined')


@pytest.mark.parametrize('level', ['day', 'feed'])
def test_reopened_page_never_repacks_a_replaced_directory_symlink(archive, zstd, level):
    shards = [write_shard(archive, label=str(index))[0] for index in range(3)]
    assert compact(archive, now=NOW, max_shards=1)['compacted'] == 1
    directory = shards[0].parent if level == 'day' else shards[0].parent.parent
    outside = archive.path / 'detached-partition'
    directory.rename(outside)
    directory.symlink_to(outside, target_is_directory=True)
    before = {path.relative_to(outside): path.read_bytes() for path in outside.rglob('*.jsonl.*')}

    reopened = DirectoryArchive(archive.path, 'compaction-fixture')
    assert compact(reopened, now=NOW, max_shards=1)['compacted'] == 0
    assert {path.relative_to(outside): path.read_bytes() for path in outside.rglob('*.jsonl.*')} == before


def test_invalid_resume_file_falls_back_to_fresh_discovery(archive):
    write_shard(archive)
    state = archive.path / '.predict-archive-compact.json'
    state.write_text(json.dumps({'resume': {'feed': 0, 'day': None, 'shard_page': {},
                                            'feed_page': {'names': OLD_DAY.isoformat()}}}))
    assert compact(archive, now=NOW, max_shards=1, dry_run=True)['candidates'] == 1
    state.unlink()
    os.mkfifo(state)
    assert compact(archive, now=NOW, max_shards=1, dry_run=True)['candidates'] == 1
