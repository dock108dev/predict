"""Publish verified Predict backups from the server to its private R2 bucket."""

import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import subprocess
import tempfile

from checkpoint import status as checkpoint_status
from database import protected_capture_pending, review_retention, upload_database
from market_evidence import upload_market_evidence, upload_original_evidence
from odds import upload_odds
from r2_storage import R2Storage

ROOT = Path('/srv/predict')


def save_report(path, report):
    with tempfile.NamedTemporaryFile(mode='w', prefix='.report-', dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(report, file, indent=2)
            file.write('\n')
            file.flush()
            os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def lane_outcome(name, result):
    if result.get("errors"):
        return "failed", "one_or_more_uploads_failed"
    if name == "database":
        if result.get("retention_blocked"):
            return "blocked", "database_retention_blocked"
        if result.get("checkpoint_error"):
            return "failed", "coordinated_backup_failed"
        if result.get("retirement_pending_reason"):
            return "pending_maintenance", "database_replacements_pending"
        if result.get("deferred"):
            state = "partial" if result.get("uploaded") else "deferred"
            return state, "database_backup_deferred"
    if name == "odds" and result.get("busy"):
        return "deferred", "odds_upload_lock_busy"
    return result.get("state", "completed"), result.get("reason")


def report_outcome(report, lanes):
    for state in ("failed", "blocked", "partial", "deferred", "pending_maintenance"):
        incomplete = next(
            (lane for lane in lanes.values() if lane["state"] == state), None
        )
        if incomplete is None:
            continue
        if state == "deferred" and any(
            lane["state"] in ("completed", "verified", "caught_up")
            for lane in lanes.values()
        ):
            state = "partial"
        report.update(state=state, reason=incomplete["reason"])
        return
    report["state"] = "completed"


def upload_lanes(root, report, start, max_odds_files, *, reclaim_market_evidence, reclaim_original_evidence):
    state = root / 'r2'
    only = report['only']
    try:
        storage = R2Storage(state / 'credentials.json')
    except Exception as exc:
        report.update(state='failed', reason='offsite_storage_unavailable')
        report['errors'].append(dict(job='storage', error=type(exc).__name__))
        return
    ledger = state / 'uploads.sqlite3'
    jobs = (
        ('database', lambda: upload_database(root, storage, ledger, now=start)),
        ('odds', lambda: upload_odds(root / 'odds-archive', storage, ledger, now=start,
                                    max_files=max_odds_files)),
    )
    market_enabled = (state / 'market-evidence-enabled').is_file()
    if only == 'market' or (only == 'all' and market_enabled):
        reclaim = reclaim_market_evidence or (state / 'market-evidence-reclaim').is_file()
        jobs += (('market', lambda: upload_market_evidence(root, storage, reclaim=reclaim)),)
    if only == 'originals' or (only == 'all' and (state / 'original-evidence-enabled').is_file()):
        reclaim_originals = reclaim_original_evidence or (state / 'original-evidence-reclaim').is_file()
        jobs += (('originals', lambda: upload_original_evidence(root, storage, reclaim=reclaim_originals)),)
    lanes = report['lanes'] = {}
    for name, work in jobs:
        if only not in ('all', name):
            continue
        try:
            report[name] = work()
        except Exception as exc:
            report['errors'].append(dict(job=name, error=type(exc).__name__))
            lanes[name] = dict(state='failed', reason='upload_failed')
            continue
        lane_state, reason = lane_outcome(name, report[name])
        lanes[name] = dict(state=lane_state, reason=reason)
        if lane_state == 'failed':
            report['errors'].append(dict(job=name, error=reason or 'upload_failed'))
    report_outcome(report, lanes)


def upload(root, only, max_odds_files, *, reclaim_market_evidence=False, reclaim_original_evidence=False):
    state = root / 'r2'
    report_path = state / 'last-run.json'
    start = datetime.now(timezone.utc)
    report = dict(started_at=start.isoformat(), state='running', errors=[], only=only)
    with (state / 'upload.lock').open('a+b') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return dict(report, state='already_running')
        try:
            protected = protected_capture_pending()
        except (OSError, subprocess.SubprocessError):
            report.update(state='deferred', reason='protected_capture_state_unavailable')
        else:
            if protected:
                report.update(state='deferred', reason='protected_capture_due')
            else:
                upload_lanes(root, report, start, max_odds_files, reclaim_market_evidence=reclaim_market_evidence,
                             reclaim_original_evidence=reclaim_original_evidence)
        report['finished_at'] = datetime.now(timezone.utc).isoformat()
        save_report(report_path, report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--only', choices=('odds', 'database', 'market', 'originals', 'all'), default='all')
    parser.add_argument('--reclaim-market-evidence', action='store_true')
    parser.add_argument('--reclaim-original-evidence', action='store_true')
    parser.add_argument('--max-odds-files', type=int, default=192)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--status', action='store_true')
    mode.add_argument('--restore-key')
    mode.add_argument('--retire-database', choices=('preview', 'apply'))
    parser.add_argument('--sha256')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.restore_key:
        if not args.sha256 or args.output is None:
            parser.error('--restore-key requires --sha256 and --output')
        client = R2Storage(args.root / 'r2' / 'credentials.json')
        print(json.dumps(client.get_verified(args.restore_key, args.output, args.sha256)))
        return 0
    if args.sha256 or args.output is not None:
        parser.error('--sha256 and --output require --restore-key')
    if not 1 <= args.max_odds_files <= 1024:
        parser.error('Select between 1 and 1024 odds files per run.')
    if args.retire_database:
        state = args.root / 'r2'
        report = review_retention(state, R2Storage(state / 'credentials.json'), apply=args.retire_database == 'apply')
        print(json.dumps(report))
        return int(bool(report['deferred'] or report.get('retirement_pending_reason')))
    if args.status:
        path = args.root / 'r2' / 'last-run.json'
        report = json.loads(path.read_bytes()) if path.exists() else dict(state='awaiting_first_run')
        report['checkpoint'] = checkpoint_status(path.parent, datetime.now(timezone.utc))
        print(json.dumps(report))
        return int(report['checkpoint']['state'] in ('missing', 'overdue', 'database_only') or report['state'] in ('blocked', 'failed'))
    os.umask(0o077)
    report = upload(args.root, args.only, args.max_odds_files,
                    reclaim_market_evidence=args.reclaim_market_evidence,
                    reclaim_original_evidence=args.reclaim_original_evidence)
    print(json.dumps(report), flush=True)
    return int(report['state'] in ('blocked', 'failed'))
