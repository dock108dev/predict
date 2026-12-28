"""Read the current collection budgets and the two archive queues."""
from datetime import timedelta
from math import ceil

from app.collection.current_storage_policy import (
    BOARD_SNAPSHOT_BYTE_CAP, BOARD_SQL_BYTE_CAP, SQL_BYTE_CAP, board_sql_usage, disk_capacity, sql_usage,
)
from app.storage.native_trading import MAX_SNAPSHOT_BYTES, PUBLICATION_BATCH
from app.storage.native_trading_values import DASHBOARD_EVIDENCE_AGE
from app.storage.acquisition_snapshot import ORDINARY_PAGE_LEASE
from app.storage.odds_archive_export import retention_status as odds_archive_status
from app.storage.store import ROOT

from . import experiment, records


def board_status(db, at, previous=None):
    # Use a short, read-only sample. Infer removals by byte balance. Late and
    # out-of-order commits can distort the estimate, never the write guard.
    elapsed = (at - previous[0]).total_seconds() if previous else 0
    paired = 3 <= elapsed <= 90
    since = previous[0] if paired else at - timedelta(seconds=60)
    value = db.execute("""WITH inventory AS (
        SELECT s.created_at, s.payload_bytes,
               NOT EXISTS (SELECT 1 FROM public.native_trading_offer o
                           WHERE o.snapshot_id=s.id) AS retired
        FROM public.native_trading_snapshot s
    ) SELECT COALESCE(sum(payload_bytes),0) AS logical_bytes,
        COALESCE(sum(payload_bytes) FILTER (WHERE created_at>%s AND created_at<=%s),0) AS incoming,
        COALESCE(sum(payload_bytes) FILTER (WHERE retired AND created_at<=%s),0) AS reclaimable_bytes,
        min(created_at) FILTER (WHERE retired) AS earliest,
        pg_database_size(current_database()) AS database_bytes FROM inventory""",
        (since, at, at - DASHBOARD_EVIDENCE_AGE)).fetchone()
    used = value['logical_bytes']
    first = value.pop('earliest')
    cleanup = max(0, ceil((first + DASHBOARD_EVIDENCE_AGE - at).total_seconds())) if first else None
    interval = elapsed if paired else 60
    added = value.pop('incoming')
    growth = used - previous[1] if paired else None
    # Reconcile whole bytes before rounding either rate. An out-of-order
    # publication can increase inventory without a creation time in this
    # interval. Keep that growth visible without inferring negative cleanup.
    retired = round(max(0, added - growth) / interval) if paired else None
    free = max(0, BOARD_SNAPSHOT_BYTE_CAP - used)
    seconds = ceil(free * interval / added) if added else None
    physical = board_sql_usage(db)
    # Match the serialized writer's minimum for one full ordinary batch
    # plus the independent exact pair. It uses half the physical headroom.
    required = (PUBLICATION_BATCH + 2) * MAX_SNAPSHOT_BYTES
    margin = free - required
    until_cleanup = cleanup if first else DASHBOARD_EVIDENCE_AGE.total_seconds()
    # Cleanup eligibility alone does not mean the collector can retire
    # bytes fast enough. Use measured growth over one retention interval.
    net_seconds = ceil(max(0, margin) * interval / growth) if paired and growth > 0 else None
    pressure = (margin < 0 or (BOARD_SQL_BYTE_CAP - physical) // 2 < required
                or added * until_cleanup > margin * interval
                or (net_seconds is not None and net_seconds <= DASHBOARD_EVIDENCE_AGE.total_seconds()))
    runtime = db.execute("""SELECT heartbeat_at, state,
        status#>'{background_work,progress,dashboard_depth,feed_activity}' AS feeds
        FROM public.data_runtime WHERE singleton""").fetchone()
    lanes = {}
    if runtime:
        for venue, feed in (runtime['feeds'] or {}).items():
            queue = feed.get('publication_queue')
            if queue is not None:
                counts = feed.get('publication_outcomes', {})
                lanes[venue] = dict(queue, deferred=counts.get('deferred', 0), rejected=counts.get('rejected', 0))
    return dict(value, physical_bytes=physical, physical_cap_bytes=BOARD_SQL_BYTE_CAP,
                logical_cap_bytes=BOARD_SNAPSHOT_BYTE_CAP, protected_bytes=used - value['reclaimable_bytes'],
                incoming_bytes_per_second=round(added / interval), retired_bytes_per_second=retired,
                seconds_without_cleanup=seconds, ordinary_cleanup_seconds=cleanup,
                seconds_to_admission_at_net_growth=net_seconds, pressure=pressure,
                lanes=lanes, worker_state=runtime['state'] if runtime else None,
                heartbeat=runtime['heartbeat_at'].isoformat() if runtime else None)


def report(db, at, previous=None):
    used = records.retention_usage(db, protect_late=True, at=at)
    imminent = experiment.late_storage_commitments(
        db, at=at, horizon=ORDINARY_PAGE_LEASE, include_holds=True)
    page = experiment.ordinary_page_runway()
    scheduled = experiment.optional_write_reservation(used)
    disk = disk_capacity(ROOT / '.local/postgres')
    sql_free = SQL_BYTE_CAP - sql_usage(db)
    disk_free = disk['free_bytes'] - disk['floor_bytes']

    def lane(bytes):
        if sql_free < experiment.sql_runway_bytes(bytes):
            return 'research_sql_runway'
        if disk_free < bytes * 3:
            return 'current_observation_disk_free_floor'
        return None

    protected = imminent['capacity_bytes'] + page
    market = db.execute('''SELECT
        count(*) FILTER (WHERE a.pull_id IS NULL) AS awaiting_export,
        count(*) FILTER (WHERE a.pull_id IS NOT NULL AND a.verified_at IS NULL) AS awaiting_verification,
        count(*) FILTER (WHERE a.verified_at IS NOT NULL) AS awaiting_reclaim,
        COALESCE(sum(e.allocation_bytes) FILTER (WHERE a.pull_id IS NULL),0)::bigint AS unexported_bytes
        FROM public.market_pull_evidence e LEFT JOIN public.market_evidence_archive a USING(pull_id)''').fetchone()
    odds = odds_archive_status(db)
    optional = max(0, records.TOTAL_BYTE_CAP - used['total'] - used['reserved'])
    board = board_status(db, at, previous)
    return dict(
        board=board, recovery_margin_bytes=disk_free - 2 * board['database_bytes'],
        ordinary_page_bytes=page, ordinary_leased_bytes=used.get('market_page_reserved_bytes', 0),
        due_capture_bytes=imminent['capacity_bytes'], scheduled_capture_bytes=used.get('late_capacity_bytes', 0),
        ordinary_blocker=lane(page), due_capture_blocker=lane(protected),
        optional_blocker=lane(scheduled) or ('research_retention_capacity' if not optional else None),
        optional_research_headroom_bytes=optional,
        sql_headroom_bytes=max(0, sql_free),
        sql_headroom_after_due_bytes=max(0, sql_free - experiment.sql_runway_bytes(protected)),
        disk_headroom_bytes=max(0, disk_free),
        disk_headroom_after_due_bytes=max(0, disk_free - protected * 3),
        odds_archive=odds,
        market_evidence=market, observed_at=at.isoformat())
