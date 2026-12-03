"""Repack verified odds archive shards without dropping any archived records."""

from bisect import bisect_right
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
import fcntl
import gzip
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import zlib

from .odds_archive import FEEDS
from .odds_archive_shards import (
    GZIP_SUFFIX, ZSTD_SUFFIX, alternate_shard_path, compress_zstd, read_raw_exact, validate_shard,
)

MIN_AGE_DAYS = 3
MAX_SHARDS = 64
MAX_BYTES = 32 * 1024 * 1024
FREE_BYTES = 512 * 1024 * 1024
MIN_FILE_AGE = timedelta(days=1)
LOCK_NAME = '.predict-archive-compaction.lock'


def sync_directory(path):
    descriptor = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def eligible(root, now, min_age_days, restore_gzip):
    suffix = ZSTD_SUFFIX if restore_gzip else GZIP_SUFFIX
    cutoff = now.date() - timedelta(days=min_age_days)
    files = []
    for feed in sorted(FEEDS):
        directory = root / 'v1' / feed
        if not directory.is_dir() or directory.is_symlink():
            continue
        for day in directory.iterdir():
            if not day.is_dir() or day.is_symlink():
                continue
            try:
                receipt_day = date.fromisoformat(day.name)
            except ValueError:
                continue
            if day.name != receipt_day.isoformat() or not restore_gzip and receipt_day > cutoff:
                continue
            files.extend(day.glob(f'*{suffix}'))
    return sorted(path.relative_to(root).as_posix() for path in files if not path.name.startswith('.'))


def regular_file(path):
    value = path.lstat()
    if not stat.S_ISREG(value.st_mode):
        raise ValueError('odds_archive_shard_not_regular')
    return value


def file_version(value):
    return value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns


def repack(archive, source, original, *, restore_gzip):
    raw = read_raw_exact(source)
    validate_shard(raw, source, source.parent.parent.name, source.parent.name)
    destination = alternate_shard_path(source)
    try:
        old_destination = regular_file(destination)
    except FileNotFoundError:
        old_destination = None
    if old_destination is None:
        packed = gzip.compress(raw, compresslevel=6, mtime=0) if restore_gzip else compress_zstd(raw)
        if not restore_gzip and len(packed) >= original.st_size:
            return None
        if shutil.disk_usage(archive.path).free < FREE_BYTES + len(packed):
            raise ValueError('odds_archive_compaction_disk_floor')
        suffix = GZIP_SUFFIX if restore_gzip else ZSTD_SUFFIX
        with tempfile.NamedTemporaryFile(prefix='.repack-', suffix=suffix, dir=source.parent) as temporary:
            temporary.write(packed)
            temporary.flush()
            os.fsync(temporary.fileno())
            if read_raw_exact(Path(temporary.name)) != raw:
                raise ValueError('odds_archive_compaction_round_trip')
            archive.verify_mount()
            try:
                os.link(temporary.name, destination)
            except FileExistsError:
                pass

    destination_stat = regular_file(destination)
    if read_raw_exact(destination) != raw:
        raise ValueError('odds_archive_compaction_existing_conflict')
    if not restore_gzip and destination_stat.st_size >= original.st_size:
        return None
    # Persist the replacement before removing the redundant encoding. The
    # paired reader can use either pathname during this transition.
    sync_directory(source.parent)
    archive.verify_mount()
    if (file_version(regular_file(source)) != file_version(original)
            or file_version(regular_file(destination)) != file_version(destination_stat)):
        raise ValueError('odds_archive_compaction_file_changed')
    source.unlink()
    sync_directory(source.parent)
    return destination_stat.st_size


def previous_path(path):
    try:
        cursor = json.loads(path.read_text()).get('last_path')
        return cursor if isinstance(cursor, str) else ''
    except (OSError, AttributeError, ValueError):
        return ''


def save_report(path, report):
    with tempfile.NamedTemporaryFile(mode='w', prefix='.repack-state-', dir=path.parent, delete=False) as temporary:
        name = Path(temporary.name)
        try:
            json.dump(report, temporary)
            temporary.write('\n')
            temporary.flush()
            os.fsync(temporary.fileno())
            os.replace(name, path)
            sync_directory(path.parent)
        finally:
            name.unlink(missing_ok=True)


def compact(archive, *, now=None, min_age_days=MIN_AGE_DAYS, max_shards=MAX_SHARDS,
            max_bytes=MAX_BYTES, dry_run=False, restore_gzip=False):
    """Inspect or replace a bounded batch, with exact read-back before unlink."""
    if any(type(value) is not int or value < minimum for value, minimum in (
        (min_age_days, 2), (max_shards, 1), (max_bytes, 1),
    )):
        raise ValueError('odds_archive_compaction_bounds')
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    archive.verify_mount()
    root = archive.path
    mode = 'restore' if restore_gzip else 'compact'
    state = root / f'.predict-archive-{mode}.json'
    report = dict(mode=mode, at=now.isoformat(), dry_run=dry_run, examined=0, candidates=0,
                  compacted=0, skipped=0, errors=[], before_bytes=0, after_bytes=0, saved_bytes=0)
    lock = nullcontext() if dry_run else (root / LOCK_NAME).open('a+b')
    with lock as handle:
        if handle is not None:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return dict(report, busy=True)
        files = eligible(root, now, min_age_days, restore_gzip)
        report['shard_files'] = len(files)
        offset = bisect_right(files, previous_path(state))
        scanned_bytes = 0
        for relative in files[offset:] + files[:offset]:
            if report['examined'] >= max_shards:
                break
            source = root / relative
            try:
                original = regular_file(source)
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as exc:
                report['examined'] += 1
                report['last_path'] = relative
                report['errors'].append(dict(path=relative, error=str(exc) or type(exc).__name__))
                continue
            if not restore_gzip and original.st_mtime > (now - MIN_FILE_AGE).timestamp():
                continue
            if original.st_size <= max_bytes and scanned_bytes + original.st_size > max_bytes:
                break
            report['examined'] += 1
            report['last_path'] = relative
            if original.st_size > max_bytes:
                report['skipped'] += 1
                continue
            report['candidates'] += 1
            scanned_bytes += original.st_size
            if dry_run:
                continue
            try:
                packed_size = repack(archive, source, original, restore_gzip=restore_gzip)
            except (EOFError, OSError, ValueError, zlib.error) as exc:
                report['errors'].append(dict(path=relative, error=str(exc) or type(exc).__name__))
                continue
            if packed_size is None:
                report['skipped'] += 1
            else:
                report['compacted'] += 1
                report['before_bytes'] += original.st_size
                report['after_bytes'] += packed_size
        report['saved_bytes'] = report['before_bytes'] - report['after_bytes']
        if not dry_run:
            save_report(state, report)
    return report
