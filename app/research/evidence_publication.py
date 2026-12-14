"""Storage admission for derived evidence during protected capture."""

from app.collection.mens_d1_jobs import _late_capture_due as late_capture_due
from app.collection.odds_http import BudgetStop
from . import experiment, records


class PublicationDeferred(ValueError):
    """An explicit capacity or capture constraint prevented publication."""


def admit(db, size):
    from app.collection.current_storage_policy import SQL_BYTE_CAP, require_disk_space, sql_usage
    from app.storage.acquisition_snapshot import ORDINARY_LEASE_METADATA_BYTES, ORDINARY_PAGE_BYTES
    from app.storage.store import ROOT

    # Never wait on a collection writer or publish over a protected capture.
    for lock in (records.CURRENT_LOCK, records.LOCK):
        if not db.execute("SELECT pg_try_advisory_xact_lock(%s) held", (lock,)).fetchone()["held"]:
            raise PublicationDeferred("writer_busy")
    if late_capture_due(db, experiment.utc()):
        raise PublicationDeferred("protected_tminus10_capture_due")
    used = records.retention_usage(db, protect_late=True)
    retained = used["total"] + used["reserved"]
    if size > records.EVALUATION_RECORD_BYTE_CAP or retained + size > records.TOTAL_BYTE_CAP:
        raise PublicationDeferred("research_result_storage_capacity")
    ordinary_page = ORDINARY_PAGE_BYTES + ORDINARY_LEASE_METADATA_BYTES
    ordinary_headroom = max(0, ordinary_page - used["market_page_reserved_bytes"])
    if retained + experiment.sql_runway_bytes(size) + ordinary_headroom > records.TOTAL_BYTE_CAP:
        raise PublicationDeferred("research_result_ordinary_page_headroom")
    # A retained lease reserves logical bytes. Its receipt can still grow the
    # database, so keep the ordinary page's physical runway as well.
    required_bytes = size + experiment.optional_write_reservation(used)
    append_bytes = required_bytes * 3
    if sql_usage(db) + experiment.sql_runway_bytes(required_bytes) > SQL_BYTE_CAP:
        raise PublicationDeferred("research_result_storage_runway")
    try:
        require_disk_space(ROOT / ".local/postgres", append_bytes=append_bytes)
    except BudgetStop as error:
        raise PublicationDeferred("research_result_disk_runway") from error
