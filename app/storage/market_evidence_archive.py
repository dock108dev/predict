"""Move exact normalized snapshot bodies while keeping their SQL identities."""
import fcntl
from hashlib import file_digest, sha256
import json
import os
import re
import tempfile
from zipfile import BadZipFile, ZIP_STORED, ZipFile, ZipInfo

from .acquisition_snapshot import SnapshotEvidenceUnavailable, decode_snapshot_body
from .odds_archive_export import _sync_directory
from .store import ROOT, connect, encoded

ARCHIVE = ROOT / '.local/predict-odds/market-evidence-v1'
BATCH_BYTES = 32 * 1024 * 1024
BATCH_ROWS = 128
DIGEST = re.compile(r'[0-9a-f]{64}')
MANIFEST = 'manifest.json'
MEMBER_FIELDS = ('pull_id', 'sha256', 'raw_bytes', 'compressed_bytes')


def _member(pull_id):
    return sha256(pull_id.encode()).hexdigest()


def _batch_path(root, digest):
    if not DIGEST.fullmatch(digest):
        raise ValueError('market_evidence_archive_identity')
    return root / f'{digest}.zip'


def _read_member(archive, row):
    info = archive.getinfo(_member(row['pull_id']))
    size = row['compressed_bytes']
    if info.compress_type != ZIP_STORED or info.file_size != size or not 0 < size <= BATCH_BYTES:
        raise ValueError('market_evidence_archive_member_size')
    return archive.read(info)


def read(db, pull_id, *, root=None):
    """The online body remains preferred until verified reclaim commits."""
    row = db.execute('''SELECT * FROM public.market_evidence_archive
        WHERE pull_id=%s AND verified_at IS NOT NULL''', (pull_id,)).fetchone()
    if row is None:
        return None
    try:
        with ZipFile(_batch_path(root or ARCHIVE, row['batch_sha256'])) as archive:
            return dict(row, body=_read_member(archive, row))
    except (OSError, ValueError, KeyError, BadZipFile) as error:
        raise SnapshotEvidenceUnavailable('market_snapshot_evidence_integrity') from error


def _members(db, digest):
    return db.execute('''SELECT * FROM public.market_evidence_archive
        WHERE batch_sha256=%s ORDER BY pull_id''', (digest,)).fetchall()


def verify(db, digest, *, root=None):
    """Verify the durable batch and every historical body through the normal decoder."""
    path = _batch_path(root or ARCHIVE, digest)
    rows = _members(db, digest)
    if not rows:
        raise ValueError('market_evidence_archive_batch_unknown')
    maximum = BATCH_BYTES + BATCH_ROWS * 1024
    if not 0 < path.stat().st_size <= maximum:
        raise ValueError('market_evidence_archive_batch_size')
    with path.open('rb') as source:
        if file_digest(source, 'sha256').hexdigest() != digest:
            raise ValueError('market_evidence_archive_batch_integrity')
        source.seek(0)
        with ZipFile(source) as archive:
            expected = sorted([MANIFEST, *(_member(row['pull_id']) for row in rows)])
            if sorted(archive.namelist()) != expected:
                raise ValueError('market_evidence_archive_membership')
            manifest = encoded([{field: row[field] for field in MEMBER_FIELDS} for row in rows])
            info = archive.getinfo(MANIFEST)
            if info.compress_type != ZIP_STORED or info.file_size != len(manifest) or archive.read(info) != manifest:
                raise ValueError('market_evidence_archive_manifest')
            for row in rows:
                decode_snapshot_body(dict(row, body=_read_member(archive, row)))
    return dict(sha256=digest, rows=len(rows), bytes=path.stat().st_size)


def _candidates(db, max_bytes):
    return db.execute('''WITH oldest AS (
        SELECT e.pull_id,e.sha256,e.raw_bytes,(e.allocation_bytes-256)::integer compressed_bytes,
               p.requested_at,p.started_order
        FROM public.market_pull_evidence e JOIN public.market_pull p USING(pull_id)
        WHERE p.state IN ('complete','partial') AND e.allocation_bytes<=%s+256
          AND NOT EXISTS (SELECT 1 FROM public.market_evidence_archive a WHERE a.pull_id=e.pull_id)
          AND NOT EXISTS (
              SELECT 1 FROM public.ev_experiment_game g JOIN public.ev_experiment_task t
                  ON (t.game_id,t.schedule_id)=(g.id,g.schedule_id)
              WHERE g.source_event_id=p.request_scope->>'eventIDs'
                AND t.state IN ('pending','claimed') AND t.deadline_at>=statement_timestamp())
        ORDER BY p.requested_at,p.started_order LIMIT %s
    ), planned AS (
        SELECT *,sum(compressed_bytes) OVER (ORDER BY requested_at,started_order) packing_bytes
        FROM oldest
    )
    SELECT pull_id,sha256,raw_bytes,compressed_bytes FROM planned WHERE packing_bytes<=%s
    ORDER BY requested_at,started_order''', (max_bytes, BATCH_ROWS, max_bytes)).fetchall()


def stage(db, *, root=None, max_bytes=BATCH_BYTES):
    root = root or ARCHIVE
    if not 0 < max_bytes <= BATCH_BYTES:
        raise ValueError('market_evidence_archive_batch_size')
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (root / '.stage.lock').open('a+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        pending = db.execute('''SELECT batch_sha256 FROM public.market_evidence_archive
            WHERE verified_at IS NULL ORDER BY staged_at,pull_id LIMIT 1''').fetchone()
        if pending:
            return verify(db, pending['batch_sha256'], root=root)
        rows = _candidates(db, max_bytes)
        if not rows:
            return None
        from app.collection.current_storage_policy import require_disk_space

        require_disk_space(root, sum(row['compressed_bytes'] + 1024 for row in rows))
        for abandoned in root.glob('.stage-*.zip'):
            abandoned.unlink(missing_ok=True)
        with tempfile.NamedTemporaryFile(dir=root, prefix='.stage-', suffix='.zip') as temporary:
            with ZipFile(temporary, 'w', compression=ZIP_STORED) as archive:
                for row in rows:
                    body = db.execute('SELECT body FROM public.market_pull_evidence WHERE pull_id=%s',
                                      (row['pull_id'],)).fetchone()['body']
                    decode_snapshot_body(dict(row, body=body))
                    # Explicit ZipInfo timestamp keeps retry output identical.
                    archive.writestr(ZipInfo(_member(row['pull_id'])), body)
                archive.writestr(ZipInfo(MANIFEST), encoded(sorted(rows, key=lambda row: row['pull_id'])))
            temporary.flush()
            os.fsync(temporary.fileno())
            temporary.seek(0)
            digest = file_digest(temporary, 'sha256').hexdigest()
            try:
                os.link(temporary.name, _batch_path(root, digest))
            except FileExistsError:
                pass
            _sync_directory(root)
        _sync_directory(root.parent)
        with db.transaction():
            with db.cursor() as cursor:
                cursor.executemany('''INSERT INTO public.market_evidence_archive
                    (pull_id,batch_sha256,sha256,raw_bytes,compressed_bytes)
                    VALUES (%s,%s,%s,%s,%s)''',
                    [(row['pull_id'], digest, row['sha256'], row['raw_bytes'], row['compressed_bytes']) for row in rows])
            return verify(db, digest, root=root)


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    command = parser.add_mutually_exclusive_group(required=True)
    command.add_argument('--stage', action='store_true')
    command.add_argument('--verify')
    args = parser.parse_args()
    with connect() as db:
        print(json.dumps(stage(db) if args.stage else verify(db, args.verify)))


if __name__ == '__main__':
    main()
