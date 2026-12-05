"""Prepare first views in one read-only lane independently of web requests."""

from contextlib import contextmanager
import logging
import os
import signal
from threading import Event
from time import monotonic

from app.collection.mens_d1_jobs import _late_capture_due
from app.diagnostics import failure
from app.storage.store import connect
from .prepared_views import PreparedViews, utc


LOG = logging.getLogger(__name__)
CADENCE = {'experiments': 5, 'dashboard': 90, 'market-history': 60}


def _builder_connector(name, connector):
    @contextmanager
    def open_view():
        with connector() as db:
            db.execute("SELECT set_config('application_name', %s, false)", ('predict-prepare-' + name,))
            db.execute("SET default_transaction_read_only = on")
            db.execute("SET statement_timeout = '4s'")
            db.execute("SET lock_timeout = '250ms'")
            yield db

    return open_view


def _builders():
    from .experiment_landing import ExperimentLanding
    from .market_history import build_market_history
    from .research_api import build_dashboard

    experiments = ExperimentLanding()

    def dashboard(connector, _previous, timings):
        return build_dashboard(connector, timings=timings)

    def campaign(connector, previous, _timings):
        packet = experiments.build(connector)
        if all(key in previous and previous[key] == value for key, value in packet.items()):
            return None
        return packet

    def market_history(connector, previous, _timings):
        return build_market_history(connector, previous)

    return {'experiments': campaign, 'dashboard': dashboard, 'market-history': market_history}


def run(stop, views, *, connector=connect, builders=None):
    builders = _builders() if builders is None else builders
    due = dict.fromkeys(builders, 0.0)
    connections = {name: _builder_connector(name, connector) for name in builders}
    protected = set()
    failing = set()
    while not stop.is_set():
        name = min(due, key=due.__getitem__)
        if stop.wait(max(0, due[name] - monotonic())):
            break
        started = monotonic()
        timings = {}
        source = connections[name]
        try:
            if name == 'market-history':
                with source() as db:
                    busy = _late_capture_due(db, utc())
                if busy:
                    if name not in protected:
                        LOG.info('Prepared view %s deferred during protected capture', name)
                    protected.add(name)
                    due[name] = monotonic() + 15
                    continue
                protected.discard(name)
            previous = views.frame(name) if name != 'dashboard' else None
            packet = builders[name](source, previous, timings)
            size = views.publish(name, packet)
        except Exception as error:
            if name not in failing:
                failure(__name__, 'prepare_' + name, error)
            failing.add(name)
            try:
                views.publish(name, None, failed=True)
            except OSError as publish_error:
                failure(__name__, 'record_prepared_view_failure', publish_error)
        else:
            recovered = name in failing
            failing.discard(name)
            if size or recovered:
                LOG.info('Prepared view %s in %.0fms, bytes=%d, stages_ms=%s', name,
                         (monotonic() - started) * 1000, size,
                         {key: round(value) for key, value in timings.items()})
        due[name] = monotonic() + CADENCE[name]


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    os.nice(10)
    stop = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    views = PreparedViews()
    while not stop.is_set():
        try:
            lock = views.producer_lock()
        except BlockingIOError:
            stop.wait(5)
            continue
        with lock:
            run(stop, views)


if __name__ == '__main__':
    main()
