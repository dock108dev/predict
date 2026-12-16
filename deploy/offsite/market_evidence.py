"""Verify archival market evidence off host before retiring its online copy."""
import json
import re
import shutil
import subprocess

if __package__:
    from .database import ENCODING_ALLOWANCE, MIN_FREE_BYTES, database_bytes, database_command, protected_capture_pending
else:
    from database import ENCODING_ALLOWANCE, MIN_FREE_BYTES, database_bytes, database_command, protected_capture_pending

BATCH_BYTES = 32 * 1024 * 1024
DIGEST = re.compile(r'[0-9a-f]{64}')


def _collector(*args):
    command = ['docker', 'exec', 'predict-collector-1',
               'python', '-m', 'app.storage.market_evidence_archive', *args]
    return json.loads(subprocess.run(command, check=True, capture_output=True, timeout=120).stdout)


def _originals(lane, *args):
    command = ['docker', 'exec', 'predict-collector-1',
               'python', '-m', 'app.collection.original_receipt_archive', lane, *args]
    return json.loads(subprocess.run(command, check=True, capture_output=True, timeout=120).stdout)


def _sql(query):
    command = database_command('psql', '-XAtq', '-v', 'ON_ERROR_STOP=1', '-c', query)
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=20).stdout.strip()


def _reclaim(digest):
    removed = _sql(f"""SET lock_timeout='100ms'; SET statement_timeout='4s';
        WITH removed AS (
            DELETE FROM public.market_pull_evidence e USING public.market_evidence_archive a
            WHERE e.pull_id=a.pull_id AND a.batch_sha256='{digest}' AND a.verified_at IS NOT NULL
            RETURNING e.pull_id,e.allocation_bytes
        ), marked AS (
            UPDATE public.market_evidence_archive SET reclaimed_at=clock_timestamp()
            FROM removed WHERE market_evidence_archive.pull_id=removed.pull_id AND reclaimed_at IS NULL
            RETURNING market_evidence_archive.pull_id
        ) SELECT json_build_object('rows',count(*),'bytes',coalesce(sum(allocation_bytes),0)) FROM removed;""")
    return json.loads(removed)


def _market_space():
    return json.loads(_sql("""SELECT json_build_object(
        'allocated_bytes',pg_total_relation_size(c.oid),
        'toast_allocated_bytes',pg_relation_size(c.reltoastrelid),
        'toast_fsm_bytes',pg_relation_size(c.reltoastrelid,'fsm'),
        'heap_vacuumed_at',pg_stat_get_last_vacuum_time(c.oid),
        'toast_vacuumed_at',pg_stat_get_last_vacuum_time(c.reltoastrelid),
        'dead_tuples',pg_stat_get_dead_tuples(c.oid)+pg_stat_get_dead_tuples(c.reltoastrelid)
        ) FROM pg_class c WHERE c.oid='public.market_pull_evidence'::regclass"""))


def _vacuum(digest):
    before = _market_space()
    # VACUUM runs outside the acknowledgement and delete transactions.
    command = database_command('psql', '-Xq', '-v', 'ON_ERROR_STOP=1',
                               '-c', "SET lock_timeout='100ms'; SET statement_timeout='60s'",
                               '-c', 'VACUUM (VERBOSE, INDEX_CLEANUP ON, TRUNCATE FALSE) public.market_pull_evidence')
    result = subprocess.run(command, check=True, capture_output=True, text=True, timeout=65)
    after = _market_space()
    observed = all(after[key] and after[key] != before[key] for key in ('heap_vacuumed_at', 'toast_vacuumed_at'))
    complete = observed and after['dead_tuples'] == 0
    # A reader can still see the removed rows when VACUUM exits successfully.
    # Keep the batch pending until PostgreSQL reports both relations cleaned.
    if complete:
        _sql(f"""UPDATE public.market_evidence_archive SET vacuumed_at=clock_timestamp()
            WHERE batch_sha256='{digest}' AND reclaimed_at IS NOT NULL AND vacuumed_at IS NULL""")
    return dict(state='completed' if complete else 'pending', before=before, after=after, statistics=[
        line.strip() for line in result.stderr.splitlines()
        if line.startswith(('INFO:', 'pages:', 'tuples:', 'WAL usage:'))
    ])


def _verify_offsite(archive, storage, pack):
    digest = pack['sha256']
    if not DIGEST.fullmatch(digest):
        raise ValueError('market_evidence_archive_identity')
    key = f'market-evidence/v1/{digest}.zip'
    remote = storage.put_verified(archive / f'{digest}.zip', key)
    if remote['sha256'] != digest or remote['bytes'] != pack['bytes'] or _collector('--verify', digest) != pack:
        raise ValueError('market_evidence_archive_verification')
    # An interruption after ACK leaves both copies. The next reclaim turn
    # re-verifies both copies before deleting exactly the acknowledged rows.
    _sql(f"""UPDATE public.market_evidence_archive SET verified_at=clock_timestamp()
        WHERE batch_sha256='{digest}' AND verified_at IS NULL""")
    return dict(state='verified', batch=digest, rows=pack['rows'], bytes=pack['bytes'], object_key=key)


def upload_market_evidence(root, storage, *, reclaim=False):
    spool = root / "r2/database-spool"
    archive = root / "state/predict-odds/market-evidence-v1"
    # All current hosted paths share one device. Also check the actual archive
    # destination if an installation has mounted it separately.
    if (
        shutil.disk_usage(spool).free
        < database_bytes() + MIN_FREE_BYTES + ENCODING_ALLOWANCE + BATCH_BYTES
        or shutil.disk_usage(archive.parent).free < MIN_FREE_BYTES + BATCH_BYTES
    ):
        return dict(state="deferred", reason="market_archive_backup_disk_runway")
    previous = None
    maintenance = None
    online = None
    if reclaim:
        pending = _sql("""SELECT batch_sha256 FROM public.market_evidence_archive
            WHERE reclaimed_at IS NOT NULL AND vacuumed_at IS NULL
            ORDER BY reclaimed_at,pull_id LIMIT 1""")
        if pending and not protected_capture_pending():
            previous = _verify_offsite(
                archive, storage, _collector("--verify", pending)
            )
            if not protected_capture_pending():
                previous["vacuum"] = _vacuum(pending)
        if (
            not pending
            or (previous or {}).get("vacuum", {}).get("state") == "completed"
        ):
            online = _sql("""SELECT a.batch_sha256 FROM public.market_evidence_archive a
                WHERE a.verified_at IS NOT NULL AND EXISTS (
                    SELECT 1 FROM public.market_pull_evidence e WHERE e.pull_id=a.pull_id)
                ORDER BY a.staged_at,a.pull_id LIMIT 1""")
        else:
            # A reader still owns the freed rows. Keep exporting without
            # accumulating additional physical cleanup behind that snapshot.
            maintenance = "market_archive_vacuum_pending"
            reclaim = False
    if protected_capture_pending():
        result = dict(
            state="partial" if previous else "deferred", reason="protected_capture_due"
        )
        if previous:
            result["previous_reclaim"] = previous
        return result
    pack = _collector("--verify", online) if online else _collector("--stage")
    if pack is None:
        result = dict(previous or dict(state="caught_up"))
        if maintenance:
            result.update(state="pending_maintenance", reason=maintenance)
        return result
    result = _verify_offsite(archive, storage, pack)
    if previous:
        result["previous_reclaim"] = previous
    if reclaim and protected_capture_pending():
        return dict(result, state="partial", reason="protected_capture_due")
    if reclaim:
        result["reclaimed"] = _reclaim(result["batch"])
        if protected_capture_pending():
            return dict(
                result, state="pending_maintenance", reason="protected_capture_due"
            )
        result["vacuum"] = _vacuum(result["batch"])
        if result["vacuum"].get("state") == "pending":
            maintenance = "market_archive_vacuum_pending"
    if maintenance:
        result.update(state="pending_maintenance", reason=maintenance)
    return result


def _upload_original_lane(archive, storage, lane, *, reclaim):
    pack = _originals(lane)
    if pack is None:
        return dict(state="caught_up")
    digest = pack["sha256"]
    if not DIGEST.fullmatch(digest):
        raise ValueError("original_evidence_archive_identity")
    base = archive if lane == "ordinary" else archive / lane
    key = f"original-evidence/v1/{lane}/{digest}.zip"
    remote = storage.put_verified(base / "archive-v1" / f"{digest}.zip", key)
    if remote["sha256"] != digest or remote["bytes"] != pack["bytes"]:
        raise ValueError("original_evidence_archive_verification")
    result = dict(state="verified", object_key=key, **pack)
    if reclaim:
        if protected_capture_pending():
            return dict(result, state="partial", reason="protected_capture_due")
        try:
            result.update(_originals(lane, "--reclaim", digest))
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            return dict(
                result,
                state="failed",
                reason="original_archive_reclaim_failed",
                error=type(exc).__name__,
            )
        if result.get("reason"):
            result["state"] = "partial"
    return result


def upload_original_evidence(root, storage, *, reclaim=False):
    archive = root / "state/predict-odds/original-responses"
    if not archive.is_dir():
        return dict(state="caught_up")
    spool = root / "r2/database-spool"
    if (
        shutil.disk_usage(spool).free
        < database_bytes() + MIN_FREE_BYTES + ENCODING_ALLOWANCE + BATCH_BYTES
        or shutil.disk_usage(archive).free < MIN_FREE_BYTES + BATCH_BYTES
    ):
        return dict(state="deferred", reason="original_archive_backup_disk_runway")
    lanes = {}
    for lane in ("ordinary", "protected-tminus10"):
        if protected_capture_pending():
            lanes[lane] = dict(state="deferred", reason="protected_capture_due")
            continue
        try:
            lanes[lane] = _upload_original_lane(archive, storage, lane, reclaim=reclaim)
        except Exception as exc:
            lanes[lane] = dict(
                state="failed",
                reason="original_archive_upload_failed",
                error=type(exc).__name__,
            )
    for state in ("failed", "partial", "deferred"):
        incomplete = next(
            (lane for lane in lanes.values() if lane["state"] == state), None
        )
        if incomplete:
            if state == "deferred" and any(
                lane["state"] != "deferred" for lane in lanes.values()
            ):
                state = "partial"
            return dict(state=state, reason=incomplete["reason"], lanes=lanes)
    return dict(state="completed", lanes=lanes)
