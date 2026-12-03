"""Publish verified Predict backups from the server to its private R2 bucket."""

import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import subprocess
import tempfile

from database import upload_database
from odds import upload_odds
from r2_storage import R2Storage

ROOT = Path('/srv/predict')
PROTECTION = """
SET statement_timeout='4s';
SELECT CASE WHEN EXISTS (
    SELECT 1 FROM ev_experiment_task t
    JOIN ev_experiment_game g ON g.id=t.game_id AND g.schedule_id=t.schedule_id
    WHERE t.checkpoint='late' AND t.state IN ('pending','claimed')
      AND t.target_at<=statement_timestamp()+interval '8 minutes'
      AND t.deadline_at>=statement_timestamp()-interval '1 minute'
      AND g.event#>'{status,cancelled}' IS DISTINCT FROM 'true'::jsonb
) THEN 1 ELSE 0 END;
"""


def protected_capture_pending():
    command = ('docker', 'exec', '-i', 'predict-db-1', 'psql', '-qXAt', '-v', 'ON_ERROR_STOP=1',
               '-h', '/run/predict-postgres', '-p', '55432', '-U', 'prediction_arb', '-d', 'prediction_arb')
    result = subprocess.run(command, input=PROTECTION, text=True, capture_output=True, check=True, timeout=8)
    return result.stdout.strip() != '0'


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


def upload(root, only, max_odds_files):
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
                storage = R2Storage(state / 'credentials.json')
                ledger = state / 'uploads.sqlite3'
                jobs = (
                    ('database', lambda: upload_database(root, storage, ledger, now=start)),
                    ('odds', lambda: upload_odds(root / 'odds-archive', storage, ledger, now=start,
                                                max_files=max_odds_files)),
                )
                for name, work in jobs:
                    if only not in ('all', name):
                        continue
                    try:
                        report[name] = work()
                    except Exception as exc:
                        report['errors'].append(dict(job=name, error=type(exc).__name__, detail=str(exc)[:240]))
                    else:
                        if report[name].get('errors'):
                            report['errors'].append(dict(job=name, error='one_or_more_uploads_failed'))
                report['state'] = 'failed' if report['errors'] else 'completed'
        report['finished_at'] = datetime.now(timezone.utc).isoformat()
        save_report(report_path, report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--only', choices=('odds', 'database', 'all'), default='all')
    parser.add_argument('--max-odds-files', type=int, default=192)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--status', action='store_true')
    mode.add_argument('--restore-key')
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
    if args.status:
        path = args.root / 'r2' / 'last-run.json'
        print(path.read_text() if path.exists() else json.dumps(dict(state='awaiting_first_run')))
        return 0
    os.umask(0o077)
    report = upload(args.root, args.only, args.max_odds_files)
    print(json.dumps(report), flush=True)
    return int(report['state'] == 'failed')
