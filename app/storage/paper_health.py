"""Operational readings. A heartbeat never substitutes for a committed cursor."""

from datetime import timedelta

from app.collection import current_storage_policy as storage
from . import main_measurements as measures, market_delivery
from .store import ROOT


def installed(db):
    return db.execute("SELECT to_regclass('public.paper_storage_sample') IS NOT NULL AS ok").fetchone()['ok']


def _reading(db):
    disk = storage.disk_capacity(ROOT / '.local/postgres')
    return dict(paper_bytes=sum(measures._physical(db)), sql_bytes=storage.sql_usage(db),
                free_bytes=disk['free_bytes'])


def sample(db, at):
    """Called with the open owner locked. Ten-minute samples cost 52,560 rows/year."""
    if not installed(db) or db.execute("""SELECT 1 FROM public.paper_storage_sample
            WHERE sampled_at > %s - interval '10 minutes' LIMIT 1""", (at,)).fetchone():
        return
    reading = _reading(db)
    db.execute("""INSERT INTO public.paper_storage_sample VALUES
        (%(at)s,%(paper_bytes)s,%(sql_bytes)s,%(free_bytes)s) ON CONFLICT DO NOTHING""", dict(reading, at=at))


def _growth(db, at, reading, rooms):
    prior = db.execute("""SELECT * FROM public.paper_storage_sample WHERE sampled_at >= %s - interval '7 days'
        AND sampled_at <= %s - interval '1 hour' ORDER BY sampled_at LIMIT 1""", (at, at)).fetchone()
    if not prior:
        return dict(hours=None, daily_bytes={}, days_left=None, first_limit=None)
    hours = (at - prior['sampled_at']).total_seconds() / 3600
    daily = {k: round((v - prior[k]) * 24 / hours) for k, v in reading.items()}
    daily['free_bytes'] *= -1
    # Even if other workloads just released space, retained paper growth
    # will keep using both SQL and disk. Never extrapolate a negative rate.
    days = {}
    for key, room in rooms.items():
        rate = max(daily[key], daily['paper_bytes'])
        if rate > 0:
            days[key] = round(room / rate, 1)
    return dict(hours=round(hours, 2), daily_bytes=daily, days_left=min(days.values(), default=None),
                first_limit=min(days, key=days.get) if days else None)


def read(db, run, at):
    if not installed(db):
        return None
    rid = run['id'] if run and not run['stopped_at'] else None
    progress = db.execute("""SELECT
        (SELECT max(consumed_at) FROM public.market_delivery_cursor WHERE run_id=%(rid)s) AS consumed,
        (SELECT max(persisted_at) FROM public.availability_observation WHERE run_id=%(rid)s
           AND persisted_at IS NOT NULL AND result ?& array['exchange','sportsbook']
           AND disposition IN ('confirmed','price_moved','insufficient_depth','edge_below_threshold')) AS compared,
        (SELECT started_at FROM public.availability_run WHERE id=%(rid)s AND settings ? 'continued_from') AS resumed,
        (SELECT min(observed_at) FROM public.market_opportunity_revision WHERE run_id=%(rid)s
           AND closed_at IS NULL AND status IN ('storage_pressure','decision_capacity')) AS refused,
        (SELECT min(committed_at) FROM public.availability_observation WHERE run_id=%(rid)s
           AND disposition IN ('pending','checking')) AS pending,
        (SELECT min(o.committed_at) FROM public.verified_paper_attempt p
           JOIN public.availability_observation o ON o.id=p.observation_id
           WHERE p.run_id=%(rid)s AND p.status IN ('waiting','checking')) AS execution,
        (SELECT min(o.committed_at) FROM public.availability_observation o
           WHERE o.run_id=%(rid)s AND NOT o.cohort_complete AND o.original ? 'markets'
           AND NOT EXISTS (SELECT FROM public.availability_observation m
               JOIN public.verified_paper_attempt p ON p.observation_id=m.id
               WHERE m.run_id=o.run_id AND m.episode=o.episode AND NOT m.cohort_complete)) AS unresolved""", dict(rid=rid)).fetchone()
    queue = market_delivery.queue_usage(db)
    clocks = (queue['oldest'], queue['due'], progress['pending'], progress['execution'], progress['unresolved'])
    oldest = min((t for t in clocks if t and t <= at), default=None)
    age = int((at - oldest).total_seconds()) if oldest else 0
    reading = _reading(db)
    holds, _ = measures._holds(db)
    rooms = dict(paper_bytes=max(0, measures.BUDGET - measures.WINDOW_POOL - reading['paper_bytes'] - holds),
                 sql_bytes=max(0, storage.SQL_BYTE_CAP - reading['sql_bytes'] - holds
                               - storage.sql_runway_bytes(32 * storage.MIB)),
                 free_bytes=max(0, reading['free_bytes'] - storage.FREE_DISK_BYTE_FLOOR - holds - 96 * storage.MIB))
    growth = _growth(db, at, reading, rooms)
    warning = None
    if min(rooms.values()) < min(storage.SQL_BYTE_CAP // 10, 8 * storage.GIB) or (
            growth['days_left'] is not None and growth['days_left'] < 30):
        warning = 'Storage running low. Check Paper capacity and verify backup space before maintenance.'
    if queue['bytes'] >= (market_delivery.DELIVERY_LIMIT - market_delivery.PACKET_LIMIT) * 3 // 4:
        warning = 'Delivery queue nearly full. Check consumer progress in Support.'
    return dict(packets=queue['packets'], timers=queue['timers'], age_seconds=age, live_bytes=queue['bytes'],
                consumed_at=progress['consumed'].isoformat() if progress['consumed'] else None,
                compared_at=progress['compared'].isoformat() if progress['compared'] else None,
                resumed_at=progress['resumed'].isoformat() if progress['resumed'] else None,
                admission_refused=bool(progress['refused']), usage=reading, remaining=rooms, growth=growth,
                reservations=holds, warning=warning, blocked=min(rooms.values()) == 0)
