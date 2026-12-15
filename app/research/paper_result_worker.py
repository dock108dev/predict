"""Process paper results from PostgreSQL independently of the collector."""

from contextlib import closing
from datetime import timedelta
import json
import logging
import os
import signal
from threading import Event, Thread

from psycopg import OperationalError
from psycopg.errors import InsufficientPrivilege, SerializationFailure

from app.collection.odds_http import BudgetStop
from app.collection.current_policy import DEFAULT
from app.diagnostics import failure
from app.research import evidence_publication, experiment, market_census, paper_board, paper_live_results, records
from app.research import paper_price_audit_worker
from app.storage.paper_t10_trail import UPDATES_CHANNEL
from app.storage.store import connect

LOG = logging.getLogger(__name__)
CENSUS_INTERVAL = timedelta(seconds=15)
POLL_SECONDS = 2
FIRST_POLL_SECONDS = 1


def _ignore(_worker, _status):
    pass


def _report(worker, status):
    # Diagnostics must never block dispatch behind a busy collector.
    frame = json.dumps(dict(worker=worker, status=status), separators=(',', ':')).encode() + b'\n'
    if len(frame) > 4096:
        return
    try:
        os.write(1, frame)
    except (BlockingIOError, BrokenPipeError):
        pass


def _work_error(error, *, commit=False):
    if isinstance(error, InsufficientPrivilege):
        return 'database_permission_denied'
    if isinstance(error, OSError):
        return 'storage_io_error'
    if isinstance(error, (BudgetStop, ValueError)) and records._retention_failure(error):
        return str(error)
    if isinstance(error, OperationalError):
        return 'paper_database_unavailable'
    return 'decision_commit_failed' if commit else 'grade_commit_failed'


def run_dashboard_decisions(stop, *, connector=connect, report=_ignore):
    """Sample committed prices and record decisions independently of grading."""
    status = {}
    try:
        with connector() as db:
            db.execute("SET application_name = 'predict-paper-dashboard-dispatch'")
            db.execute(f'LISTEN {UPDATES_CHANNEL}')
            while not stop.is_set():
                woke_at = experiment.utc()
                status['last_attempt_at'] = woke_at.isoformat()
                try:
                    committed = paper_board.publish(db, connector=connector, woke_at=woke_at)
                except SerializationFailure:
                    # A working commit can update this occurrence during our
                    # repeatable read. Sample its new head on the next tick.
                    status.update(state='retrying', reason='working_offer_changed_during_read')
                    report('decisions', status)
                    stop.wait(FIRST_POLL_SECONDS)
                    continue
                status.update(state='running', reason=None, last_checked_at=experiment.utc().isoformat())
                if committed:
                    status['last_committed_at'] = status['last_checked_at']
                report('decisions', status)
                if not stop.is_set():
                    # Publications wake late-arriving offers immediately. The
                    # timer still opens and closes quiet windows and covers a
                    # missed notification or older collector during rollout.
                    with closing(db.notifies(timeout=FIRST_POLL_SECONDS, stop_after=1)) as notifications:
                        next(notifications, None)
    except Exception as error:
        status.update(state='failed', reason=_work_error(error, commit=True))
        report('decisions', status)
        raise


def _supervise_first_decisions(stop, report):
    failures = 0

    def record(worker, status):
        nonlocal failures
        if status['state'] == 'running':
            failures = 0
        report(worker, status)

    while not stop.is_set():
        try:
            run_dashboard_decisions(stop, report=record)
        except Exception as error:
            failure(__name__, 'paper_first_dispatch', error)
            reason = _work_error(error, commit=True)
            if isinstance(error, InsufficientPrivilege):
                report('decisions', dict(state='failed', reason=reason))
                return
        else:
            if stop.is_set():
                return
            reason = 'worker_exited'
        failures += 1
        if failures >= DEFAULT['reconnect_failures']:
            report('decisions', dict(state='failed', reason=reason, failures=failures))
            return
        delay = DEFAULT['backoff_seconds'][failures - 1]
        report('decisions', dict(state='retrying', reason=reason,
                                retry_at=(experiment.utc()+timedelta(seconds=delay)).isoformat(),
                                failures=failures))
        stop.wait(delay)


def run(stop, *, connector=connect, report=_ignore):
    census_at = experiment.utc()
    failures = 0
    status = {}
    while not stop.is_set():
        stage = 'database'
        try:
            with connector() as db:
                db.execute("SET application_name = 'predict-paper-result-grader'")
                while not stop.is_set():
                    now = experiment.utc()
                    status['last_attempt_at'] = now.isoformat()
                    stage = 'capture_priority'
                    if evidence_publication.late_capture_due(db, now):
                        status.update(state='waiting', reason='protected_t10_capture')
                    else:
                        stage = 'grade'
                        try:
                            committed = paper_live_results.publish(db)
                        except (ValueError, OSError, BudgetStop) as error:
                            if not records._retention_failure(error):
                                raise
                            status.update(state='waiting', reason=_work_error(error))
                            report('grading', status)
                            failure(__name__, 'live_paper_grade_storage', error)
                            stop.wait(POLL_SECONDS)
                            continue
                        status.update(state='running', reason=None)
                        if committed:
                            status['last_committed_at'] = experiment.utc().isoformat()
                        if now >= census_at:
                            try:
                                market_census.tick(db)
                            except Exception as error:
                                failure(__name__, 'paper_market_census', error)
                                status['census_reason'] = 'paper_market_census_failed'
                            else:
                                status['census_reason'] = None
                            census_at = now + CENSUS_INTERVAL
                    failures = 0
                    status['last_checked_at'] = now.isoformat()
                    report('grading', status)
                    stop.wait(POLL_SECONDS)
        except Exception as error:
            failure(__name__, 'paper_grade_worker', error)
            failures += 1
            reason = ('capture_priority_read_failed' if stage == 'capture_priority'
                      and not isinstance(error, InsufficientPrivilege) else _work_error(error))
            if isinstance(error, InsufficientPrivilege) or failures >= DEFAULT['reconnect_failures']:
                report('grading', dict(status, state='failed', reason=reason, failures=failures))
                # Keep the independent decision thread alive and visible.
                stop.wait()
                return
            delay = DEFAULT['backoff_seconds'][failures - 1]
            report('grading', dict(status, state='retrying', reason=reason, failures=failures,
                                   retry_at=(experiment.utc()+timedelta(seconds=delay)).isoformat()))
            stop.wait(delay)


def main(*, report=_ignore):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    os.nice(10)
    stop = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    first = Thread(target=_supervise_first_decisions, args=(stop, report), name='paper-first-dispatch', daemon=True)
    audits = [Thread(target=paper_price_audit_worker.run, args=(stop, stage),
                     name=f'paper-price-audit-{stage}', daemon=True) for stage in ('dispatch', 'sportsbook')]
    first.start()
    for worker in audits:
        worker.start()
    try:
        run(stop, report=report)
    finally:
        stop.set()
        first.join(timeout=2)


if __name__ == "__main__":
    os.set_blocking(1, False)
    main(report=_report)
