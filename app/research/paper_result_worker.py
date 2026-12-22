"""Process paper results from PostgreSQL independently of the collector."""

from contextlib import closing
from datetime import timedelta
import json
import logging
import os
import signal
from threading import Event, Thread

from psycopg import OperationalError, ProgrammingError
from psycopg.errors import InsufficientPrivilege, SerializationFailure

from app.collection.odds_http import BudgetStop
from app.collection.current_policy import DEFAULT
from app.diagnostics import failure
from app.research import (
    evidence_publication,
    experiment,
    market_census,
    paper_board,
    paper_live_results,
    records,
)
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
    frame = (
        json.dumps(dict(worker=worker, status=status), separators=(",", ":")).encode()
        + b"\n"
    )
    if len(frame) > 4096:
        return
    try:
        os.write(1, frame)
    except (BlockingIOError, BrokenPipeError):
        pass


def _work_error(error, *, commit=False):
    sqlstate = getattr(error, "sqlstate", None) or ""
    if isinstance(error, InsufficientPrivilege) or sqlstate.startswith("28"):
        return "database_permission_denied"
    if isinstance(error, ProgrammingError):
        return "paper_database_schema_error"
    if isinstance(error, OSError):
        return "storage_io_error"
    if isinstance(error, (BudgetStop, ValueError)) and records._retention_failure(
        error
    ):
        return str(error)
    if isinstance(error, OperationalError):
        return "paper_database_unavailable"
    return "decision_commit_failed" if commit else "grade_commit_failed"


def _recover(stop, connector, report, name, operation, poll):
    status = dict(failures=0)
    backoff = DEFAULT["backoff_seconds"]
    while not stop.is_set():
        status["last_attempt_at"] = experiment.utc().isoformat()
        try:
            with connector() as db:
                poll(db, stop, connector, report, status)
        except Exception as error:
            failure(__name__, operation, error)
            status["reason"] = _work_error(error, commit=name == "decisions")
            status["failures"] += 1
            status["sqlstate"] = getattr(error, "sqlstate", None)
            if (
                not isinstance(error, OperationalError)
                or status["reason"] == "database_permission_denied"
            ):
                status.update(state="failed", retry_at=None)
                report(name, dict(status))
                return
            delay = backoff[min(status["failures"], len(backoff)) - 1]
            status.update(
                state="retrying",
                retry_at=(experiment.utc() + timedelta(seconds=delay)).isoformat(),
            )
            report(name, dict(status))
            stop.wait(delay)


def _checked(status, *, at, state="running", reason=None, committed=0):
    status.update(
        state=state,
        reason=reason,
        last_checked_at=at.isoformat(),
        failures=0,
        retry_at=None,
        sqlstate=None,
    )
    if committed:
        status["last_committed_at"] = status["last_checked_at"]


def _decision_polls(db, stop, connector, report, status):
    db.execute("SET application_name = 'predict-paper-dashboard-dispatch'")
    db.execute(f"LISTEN {UPDATES_CHANNEL}")
    while not stop.is_set():
        woke_at = experiment.utc()
        status["last_attempt_at"] = woke_at.isoformat()
        try:
            committed = paper_board.publish(db, connector=connector, woke_at=woke_at)
        except SerializationFailure:
            # A working commit can update this occurrence during our
            # repeatable read. Sample its new head on the next tick.
            status.update(
                state="retrying",
                reason="working_offer_changed_during_read",
                retry_at=(
                    experiment.utc() + timedelta(seconds=FIRST_POLL_SECONDS)
                ).isoformat(),
            )
            report("decisions", dict(status))
            stop.wait(FIRST_POLL_SECONDS)
            continue
        _checked(status, at=experiment.utc(), committed=committed)
        report("decisions", dict(status))
        if not stop.is_set():
            # Publications wake late-arriving offers immediately. The timer
            # opens and closes quiet windows and covers missed notifications.
            with closing(
                db.notifies(timeout=FIRST_POLL_SECONDS, stop_after=1)
            ) as notifications:
                next(notifications, None)


def run_dashboard_decisions(stop, *, connector=connect, report=_ignore):
    """Sample committed prices and record decisions independently of grading."""
    _recover(
        stop, connector, report, "decisions", "paper_first_dispatch", _decision_polls
    )


def _grade_polls(db, stop, _connector, report, status):
    census_at = experiment.utc()
    db.execute("SET application_name = 'predict-paper-result-grader'")
    while not stop.is_set():
        now = experiment.utc()
        status["last_attempt_at"] = now.isoformat()
        if evidence_publication.late_capture_due(db, now):
            _checked(status, at=now, state="waiting", reason="protected_t10_capture")
        else:
            try:
                committed = paper_live_results.publish(db)
            except (ValueError, OSError, BudgetStop) as error:
                if not records._retention_failure(error):
                    raise
                _checked(status, at=now, state="waiting", reason=_work_error(error))
                failure(__name__, "live_paper_grade_storage", error)
            else:
                _checked(status, at=experiment.utc(), committed=committed)
                if now >= census_at:
                    try:
                        market_census.tick(db)
                    except Exception as error:
                        failure(__name__, "paper_market_census", error)
                        status["census_reason"] = "paper_market_census_failed"
                    else:
                        status["census_reason"] = None
                    census_at = now + CENSUS_INTERVAL
        report("grading", dict(status))
        stop.wait(POLL_SECONDS)


def run(stop, *, connector=connect, report=_ignore):
    _recover(stop, connector, report, "grading", "paper_grade_worker", _grade_polls)


def main(*, report=_ignore):
    from app.collection.current_policy import load_operating_mode, novig_only
    load_operating_mode()
    if novig_only():
        return
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    os.nice(10)
    stop = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    first = Thread(
        target=run_dashboard_decisions,
        args=(stop,),
        kwargs={"report": report},
        name="paper-first-dispatch",
        daemon=True,
    )
    audits = [
        Thread(
            target=paper_price_audit_worker.run,
            args=(stop, stage),
            name=f"paper-price-audit-{stage}",
            daemon=True,
        )
        for stage in ("dispatch", "sportsbook")
    ]
    first.start()
    for worker in audits:
        worker.start()
    try:
        run(stop, report=report)
        # A terminal grade error must leave decisions and price audits alive.
        stop.wait()
    finally:
        stop.set()
        first.join(timeout=2)


if __name__ == "__main__":
    os.set_blocking(1, False)
    main(report=_report)
