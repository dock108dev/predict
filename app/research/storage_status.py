"""Read the current collection budgets and the two archive queues."""
from app.collection.current_storage_policy import SQL_BYTE_CAP, disk_capacity, sql_usage
from app.storage.acquisition_snapshot import ORDINARY_PAGE_LEASE
from app.storage.odds_archive import STAGING_MAX
from app.storage.odds_archive_export import status as odds_archive_status
from app.storage.store import ROOT

from . import experiment, records


def report(db, at):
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
    odds = odds_archive_status(db)['usage']
    optional = max(0, records.TOTAL_BYTE_CAP - used['total'] - used['reserved'])
    return dict(
        ordinary_page_bytes=page, ordinary_leased_bytes=used.get('market_page_reserved_bytes', 0),
        due_capture_bytes=imminent['capacity_bytes'], scheduled_capture_bytes=used.get('late_capacity_bytes', 0),
        ordinary_blocker=lane(protected), due_capture_blocker=lane(protected),
        optional_blocker=lane(scheduled) or ('research_retention_capacity' if not optional else None),
        optional_research_headroom_bytes=optional,
        sql_headroom_bytes=max(0, sql_free),
        sql_headroom_after_due_bytes=max(0, sql_free - experiment.sql_runway_bytes(protected)),
        disk_headroom_bytes=max(0, disk_free),
        disk_headroom_after_due_bytes=max(0, disk_free - protected * 3),
        odds_archive=dict(staged_bytes=odds['staged_bytes'], max_bytes=STAGING_MAX,
                          oldest_age_seconds=odds['oldest_age_seconds']),
        market_evidence=market, observed_at=at.isoformat())
