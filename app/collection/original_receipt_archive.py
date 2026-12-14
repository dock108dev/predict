"""Archive validated physical response bytes and their exact receipt manifests."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import fcntl
from hashlib import file_digest
from io import BytesIO
import json
import os
import re
import tempfile
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from app.storage.odds_archive_export import _sync_directory
from . import original_receipts as originals
from .current_storage_policy import require_disk_space

BATCH_BYTES = 24 * 1024 * 1024
BATCH_ROWS = 512
MANIFEST_BYTES = 8 * 1024 * 1024
DIGEST = re.compile(r'[0-9a-f]{64}')
PENDING = '.pending'


def _pack(directory, digest):
    if not DIGEST.fullmatch(digest):
        raise ValueError('original archive pack identity')
    return directory / (digest + '.zip')


def _metadata(db, digest):
    return [json.loads(row['metadata']) for row in db.execute('''SELECT metadata FROM receipt
        WHERE sha256=? ORDER BY received_at,id''', (digest,))]


def _verify(path, digest):
    with path.open('rb') as source:
        size = os.fstat(source.fileno()).st_size
        if size > BATCH_BYTES + MANIFEST_BYTES + BATCH_ROWS * 256 or file_digest(source, 'sha256').hexdigest() != digest:
            raise ValueError('original archive pack integrity')
        source.seek(0)
        with ZipFile(source) as archive:
            info = archive.getinfo('manifest.json')
            if info.compress_type != ZIP_STORED or info.file_size > MANIFEST_BYTES:
                raise ValueError('original archive manifest capacity')
            manifest = json.loads(archive.read(info))
            if (not 0 < len(manifest) <= BATCH_ROWS
                    or sorted(archive.namelist()) != sorted(['manifest.json', *manifest])):
                raise ValueError('original archive manifest membership')
            sizes = {}
            for sha, rows in manifest.items():
                if not DIGEST.fullmatch(sha) or not rows or any(row['receipt_sha256'] != sha for row in rows):
                    raise ValueError('original archive receipt identity')
                body = archive.getinfo(sha)
                if body.compress_type != ZIP_STORED or not 0 < body.file_size <= originals.PROTECTED_PAGE_RUNWAY:
                    raise ValueError('original archive body size')
                originals._read_payload(BytesIO(archive.read(body)), sha)
                sizes[sha] = body.file_size
    return dict(sha256=digest, bytes=size, bodies=len(sizes)), manifest, sizes


def _plan(db, root, cutoff):
    rows = db.execute('''SELECT r.sha256,min(r.received_at) first_at FROM receipt r
        LEFT JOIN archived_original a ON a.sha256=r.sha256
        WHERE a.sha256 IS NULL AND json_extract(r.metadata,'$.state')='retained'
        GROUP BY r.sha256 HAVING max(r.received_at)<=? ORDER BY first_at,r.sha256 LIMIT ?''',
        (cutoff, BATCH_ROWS))
    manifest, sizes = {}, {}
    body_bytes = metadata_bytes = 0
    for row in rows:
        digest = row['sha256']
        if not DIGEST.fullmatch(digest):
            raise ValueError('original archive receipt identity')
        path = root / (digest + '.json.gz')
        size = path.stat().st_size
        if not 0 < size <= originals.PROTECTED_PAGE_RUNWAY:
            raise ValueError('original archive body size')
        metadata = _metadata(db, digest)
        body_bytes += size
        metadata_bytes += len(originals.encoded(metadata)) + 128
        if body_bytes > BATCH_BYTES or metadata_bytes > MANIFEST_BYTES:
            break
        manifest[digest] = metadata
        sizes[digest] = size
    return manifest, sizes


def stage(root, *, at=None):
    """Publish a restartable read-only copy. SQLite and hot bodies stay authoritative."""
    if not (root / 'manifest.sqlite3').is_file():
        return None
    directory = root / originals.ARCHIVE_DIRECTORY
    directory.mkdir(mode=0o700, exist_ok=True)
    pending = directory / PENDING
    with (directory / '.export.lock').open('a+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if pending.is_file():
            digest = pending.read_text().strip()
            return _verify(_pack(directory, digest), digest)[0]
        # Add the index once without holding the intake lock during export.
        with originals.writable(root, nonblocking=True):
            pass
        at = at or datetime.now(timezone.utc)
        # Leave the entire discovery/capture horizon in the online store.
        with closing(originals.readonly(root)) as db:
            manifest, sizes = _plan(db, root, (at - timedelta(days=1)).isoformat())
        if not manifest:
            return None
        require_disk_space(directory, sum(sizes.values()) + MANIFEST_BYTES)
        for abandoned in directory.glob('.export-*.zip'):
            abandoned.unlink(missing_ok=True)
        with tempfile.NamedTemporaryFile(dir=directory, prefix='.export-', suffix='.zip') as temporary:
            with ZipFile(temporary, 'w', compression=ZIP_STORED) as archive:
                archive.writestr(ZipInfo('manifest.json'), originals.encoded(manifest))
                for sha in sorted(manifest):
                    archive.writestr(ZipInfo(sha), (root / (sha + '.json.gz')).read_bytes())
            temporary.flush()
            os.fsync(temporary.fileno())
            temporary.seek(0)
            digest = file_digest(temporary, 'sha256').hexdigest()
            path = _pack(directory, digest)
            try:
                os.link(temporary.name, path)
            except FileExistsError:
                pass
            _sync_directory(directory)
            result, _, _ = _verify(path, digest)
        with tempfile.NamedTemporaryFile(mode='w', dir=directory) as marker:
            marker.write(digest + '\n')
            marker.flush()
            os.fsync(marker.fileno())
            os.link(marker.name, pending)
        _sync_directory(directory)
        _sync_directory(root)
        return result


def reclaim(root, digest):
    """Called after durable transfer and full readback by the off-site owner."""
    directory = root / originals.ARCHIVE_DIRECTORY
    pending = directory / PENDING
    with (directory / '.export.lock').open('a+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        verified, manifest, sizes = _verify(_pack(directory, digest), digest)
        if not pending.is_file():
            return dict(verified, reclaimed=0)
        if pending.read_text().strip() != digest:
            raise ValueError('original archive pending pack changed')
        with originals.writable(root, nonblocking=True) as db:
            for sha, metadata in manifest.items():
                prior = originals._archived_original(db, sha)
                if prior and prior['pack'] != digest:
                    raise ValueError('original archive acknowledgement conflict')
                if prior is None and _metadata(db, sha) != metadata:
                    # A newly observed alias supersedes this pending manifest.
                    # Its hot payload remains eligible for a new pack.
                    pending.unlink()
                    _sync_directory(directory)
                    return dict(verified, reclaimed=0, reason='original_archive_receipt_membership_changed')
            db.executemany('INSERT OR IGNORE INTO archived_original VALUES (?,?,?,?)',
                           [(sha, digest, sizes[sha], len(manifest[sha])) for sha in manifest])
        # The verified pointer commits before the first unlink. After
        # interruption, running this same batch again finishes the unlink.
        released = 0
        for sha in manifest:
            path = root / (sha + '.json.gz')
            try:
                size = path.stat().st_size
                path.unlink()
            except FileNotFoundError:
                continue
            released += size
        _sync_directory(root)
        pending.unlink()
        _sync_directory(directory)
        return dict(verified, reclaimed=released)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('lane', choices=('ordinary', originals.PROTECTED_DIRECTORY))
    parser.add_argument('--reclaim')
    args = parser.parse_args()
    root = originals.directory()
    if args.lane != 'ordinary':
        root /= args.lane
    print(json.dumps(reclaim(root, args.reclaim) if args.reclaim else stage(root)))


if __name__ == '__main__':
    main()
