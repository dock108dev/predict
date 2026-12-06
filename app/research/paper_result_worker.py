"""Process paper results from PostgreSQL independently of the collector."""

from datetime import timedelta
import logging
import os
import signal
from threading import Event, Thread

from psycopg import Error

from app.collection.odds_http import BudgetStop
from app.diagnostics import failure
from app.research import evidence_publication, experiment, market_census, paper_board, paper_live_results, records
from app.storage.store import connect

LOG = logging.getLogger(__name__)
CENSUS_INTERVAL = timedelta(seconds=15)
POLL_SECONDS = 2
FIRST_POLL_SECONDS = 1


def run_dashboard_decisions(stop, *, connector=connect):
    """Sample committed prices and record decisions independently of grading."""
    while not stop.is_set():
        try:
            with connector() as db:
                db.execute("SET application_name = 'predict-paper-dashboard-dispatch'")
                while not stop.is_set():
                    paper_board.publish(db)
                    stop.wait(FIRST_POLL_SECONDS)
        except Error as error:
            LOG.warning('Dashboard paper decision database temporarily unavailable (%s)', type(error).__name__)
            stop.wait(FIRST_POLL_SECONDS)
        except (BudgetStop, ValueError, OSError) as error:
            LOG.warning('Dashboard paper decision admission deferred (%s)', type(error).__name__)
            stop.wait(FIRST_POLL_SECONDS)


def _supervise_first_decisions(stop):
    while not stop.is_set():
        try:
            run_dashboard_decisions(stop)
        except Exception as error:
            failure(__name__, 'paper_first_dispatch', error)
        else:
            if stop.is_set():
                return
            LOG.warning('First paper decision dispatcher exited; retrying')
        stop.wait(FIRST_POLL_SECONDS)


def run(stop, *, connector=connect):
    census_at = experiment.utc()
    while not stop.is_set():
        try:
            with connector() as db:
                db.execute("SET application_name = 'predict-paper-result-grader'")
                while not stop.is_set():
                    now = experiment.utc()
                    if not evidence_publication.late_capture_due(db, now):
                        try:
                            paper_live_results.publish(db)
                        except (ValueError, OSError) as error:
                            if not records._retention_failure(error):
                                raise
                            # Continue serving existing grades during storage pressure.
                            failure(__name__, 'live_paper_grade_storage', error)
                        if now >= census_at:
                            market_census.tick(db)
                            census_at = now + CENSUS_INTERVAL
                    stop.wait(POLL_SECONDS)
        except Error as error:
            LOG.warning("Paper result database temporarily unavailable (%s)", type(error).__name__)
            stop.wait(POLL_SECONDS)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    os.nice(10)
    stop = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    first = Thread(target=_supervise_first_decisions, args=(stop,), name='paper-first-dispatch', daemon=True)
    first.start()
    try:
        run(stop)
    finally:
        stop.set()
        first.join(timeout=2)


if __name__ == "__main__":
    main()
