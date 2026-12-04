"""Process paper results from PostgreSQL independently of the collector."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import logging
import os
import signal
from threading import Event, Thread

from psycopg import Error

from app.collection.odds_http import BudgetStop
from app.diagnostics import failure
from app.research import market_census, paper_campaigns
from app.storage import paper_result_queue as queue
from app.storage.store import connect

LOG = logging.getLogger(__name__)
REPAIR_INTERVAL = timedelta(minutes=10)
POLL_SECONDS = 2
FIRST_POLL_SECONDS = 1
FIRST_WORKERS = 3


def _decide(connector, row):
    with connector() as db:
        db.execute("SET application_name = 'predict-paper-first-decision'")
        return paper_campaigns.record_first_decision(db, row)


def run_first_decisions(stop, *, connector=connect):
    """Run short exact decisions independently of dated replay and grading."""
    inflight = {}
    with ThreadPoolExecutor(max_workers=FIRST_WORKERS) as pool:
        while not stop.is_set():
            for key, work in list(inflight.items()):
                if work.done():
                    del inflight[key]
                    if (error := work.exception()) is not None:
                        LOG.warning('First paper decision retry (%s)', type(error).__name__)
            try:
                with connector() as db:
                    db.execute("SET application_name = 'predict-paper-first-dispatch'")
                    for row in paper_campaigns.pending_first_decisions(db):
                        key = (row['campaign_id'], row['game_id'], row['schedule_id'], row['target_at'])
                        if not row['source_ready'] or row['decision_window_closed']:
                            # A stalled pricing job cannot delay closing other slots.
                            paper_campaigns.record_first_decision(db, row)
                        elif key not in inflight and len(inflight) < FIRST_WORKERS:
                            inflight[key] = pool.submit(_decide, connector, row)
            except Error as error:
                LOG.warning('First paper decision database temporarily unavailable (%s)', type(error).__name__)
            except (BudgetStop, ValueError, OSError) as error:
                LOG.warning('First paper decision admission deferred (%s)', type(error).__name__)
            stop.wait(FIRST_POLL_SECONDS)


def _supervise_first_decisions(stop):
    while not stop.is_set():
        try:
            run_first_decisions(stop)
        except Exception as error:
            failure(__name__, 'paper_first_dispatch', error)
        else:
            if stop.is_set():
                return
            LOG.warning('First paper decision dispatcher exited; retrying')
        # Pending occurrences live in SQL, so a new dispatch loop can recover
        # after the previous executor's in-flight transactions have settled.
        stop.wait(FIRST_POLL_SECONDS)


def run(stop, *, connector=connect):
    repair_at = queue.utc()
    census_priority = ()
    while not stop.is_set():
        try:
            with connector() as db:
                db.execute("SET application_name = 'predict-paper-result-grader'")
                while not stop.is_set():
                    now = queue.utc()
                    if not queue._late_capture_due(db, now):
                        if now >= repair_at:
                            queue.repair(db)
                            census_priority = market_census.campaign_checkpoints(db, now)
                            repair_at = now + REPAIR_INTERVAL
                        queue.dispatch(db)
                        if queue.process_one(db):
                            # A paired replay queues two grades. Give both a turn
                            # before starting the next potentially large replay.
                            queue.process_one(db)
                        paper_campaigns.tick(db)
                        market_census.tick(db, priority=census_priority)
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
