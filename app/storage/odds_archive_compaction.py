"""Repack verified odds archive shards without dropping any archived records."""

from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
import errno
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
from .odds_archive_discovery import PAGES_PER_TURN, read_page
from .odds_archive_shards import (
    GZIP_SUFFIX, ZSTD_SUFFIX, alternate_shard_path, compress_zstd, read_raw_exact, validate_shard,
)

MIN_AGE_DAYS = 3
MAX_SHARDS = 64
MAX_BYTES = 32 * 1024 * 1024
FREE_BYTES = 512 * 1024 * 1024
MIN_FILE_AGE = timedelta(days=1)
LOCK_NAME = '.predict-archive-compaction.lock'
FEED_ORDER = sorted(FEEDS)
PAGE_LIMIT = object()


def sync_directory(path):
    descriptor = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def partition_day(name):
    try:
        value = date.fromisoformat(name or '')
    except ValueError:
        return None
    return value if value.isoformat() == name else None


def directory_key(root, directory, report):
    try:
        info = directory.lstat()
    except FileNotFoundError:
        return None
    except OSError as error:
        report['errors'].append(dict(path=directory.relative_to(root).as_posix(),
                                     error=error.strerror or type(error).__name__))
        return None
    return [info.st_dev, info.st_ino] if stat.S_ISDIR(info.st_mode) else None


def refresh_page(page, identity):
    changed = page.get('identity') not in (None, identity)
    if changed:
        page.clear()
    page['identity'] = identity
    return changed


def next_entry(root, directory, page, report):
    while not page.get('names'):
        if report['discovery_pages'] == PAGES_PER_TURN:
            return PAGE_LIMIT
        report['discovery_pages'] += 1
        try:
            names, offset, identity, done = read_page(directory, page.get('offset', 0), page.get('identity'))
        except OSError as error:
            if error.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                report['errors'].append(dict(path=directory.relative_to(root).as_posix(),
                                             error=error.strerror or type(error).__name__))
            return None
        report['entries_visited'] += len(names)
        if done:
            return None
        page.update(names=names, offset=offset, identity=identity)
    return page['names'].pop(0)


def candidates(root, cutoff, suffix, cursor, report):
    """Keep one bounded directory page per level and advance over failed partitions."""
    if directory_key(root, root / 'v1', report) is None:
        report['cycle_complete'] = True
        return
    while cursor['feed'] < len(FEED_ORDER):
        feed = root / 'v1' / FEED_ORDER[cursor['feed']]
        feed_key = directory_key(root, feed, report)
        if feed_key is None:
            cursor.update(feed=cursor['feed'] + 1, day=None, feed_page={}, shard_page={})
            continue
        # A later turn may consume persisted names without opening another
        # directory page. Confirm their directory still belongs to the mount.
        if refresh_page(cursor['feed_page'], feed_key):
            cursor.update(day=None, shard_page={})
        if cursor['day'] is None:
            name = next_entry(root, feed, cursor['feed_page'], report)
            if name is PAGE_LIMIT:
                return
            if name is None:
                cursor['feed'] += 1
                cursor['feed_page'] = {}
                continue
            day = partition_day(name)
            if day is not None and day <= cutoff:
                cursor['day'] = name
            continue
        day = feed / cursor['day']
        if partition_day(cursor['day']) > cutoff:
            cursor.update(day=None, shard_page={})
            continue
        day_key = directory_key(root, day, report)
        if day_key is None:
            cursor.update(day=None, shard_page={})
            continue
        refresh_page(cursor['shard_page'], day_key)
        name = next_entry(root, day, cursor['shard_page'], report)
        if name is PAGE_LIMIT:
            return
        if name is None:
            cursor.update(day=None, shard_page={})
        elif not name.startswith('.') and name.endswith(suffix):
            yield day / name
    report['cycle_complete'] = True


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


def empty_cursor():
    return dict(feed=0, day=None, feed_page={}, shard_page={})


def load_cursor(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return empty_cursor()
            with os.fdopen(fd, 'rb', closefd=False) as stream:
                cursor = json.loads(stream.read(65536))['resume']
        finally:
            os.close(fd)
        if type(cursor['feed']) is not int or not 0 <= cursor['feed'] < len(FEED_ORDER):
            return empty_cursor()
        if cursor['day'] is not None and not partition_day(cursor['day']):
            return empty_cursor()
        for page in (cursor['feed_page'], cursor['shard_page']):
            if not isinstance(page, dict):
                return empty_cursor()
            offset, names = page.get('offset', 0), page.get('names', [])
            if type(offset) is not int or not 0 <= offset < 1 << 63 or not isinstance(names, list):
                return empty_cursor()
            if any(not isinstance(name, str) or not name or '/' in name or '\0' in name or name in ('.', '..')
                   for name in names):
                return empty_cursor()
    except (OSError, KeyError, TypeError, ValueError):
        return empty_cursor()
    return cursor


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
                  compacted=0, skipped=0, errors=[], before_bytes=0, after_bytes=0, saved_bytes=0,
                  shard_files=0, discovery_pages=0, entries_visited=0, cycle_complete=False)
    lock = nullcontext() if dry_run else (root / LOCK_NAME).open('a+b')
    with lock as handle:
        if handle is not None:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return dict(report, busy=True)
        cursor = load_cursor(state)
        cutoff = date.max if restore_gzip else now.date() - timedelta(days=min_age_days)
        suffix = ZSTD_SUFFIX if restore_gzip else GZIP_SUFFIX
        scanned_bytes = 0
        paths = candidates(root, cutoff, suffix, cursor, report)
        while report['examined'] < max_shards and (source := next(paths, None)) is not None:
            relative = source.relative_to(root).as_posix()
            report['shard_files'] += 1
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
                cursor['shard_page']['names'].insert(0, source.name)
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
            report['resume'] = empty_cursor() if report['cycle_complete'] else cursor
            save_report(state, report)
    return report
