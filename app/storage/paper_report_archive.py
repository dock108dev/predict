"""Passive reads of retained paper publications and their stored identities."""

VERSION = "paper-sporting-grades-1"
NHL_VERSION = "paper-sporting-grades-nhl-2"
NATIVE_VERSION = "paper-sporting-grades-native-1"

VERSION_FIELDS = "r.id,r.supersedes,r.processed_at,r.observed_at,r.evidence_revision,r.grading_rule,r.status"

def _version(row):
    return dict(id=row["id"], supersedes=row["supersedes"], processed_at=row["processed_at"].isoformat(),
        observed_at=row["observed_at"].isoformat() if row["observed_at"] else None,
        evidence_revision=row["evidence_revision"], grading_rule_version=row["grading_rule"], status=row["status"])


def read(db, run_id, result_id=None, *, status_only=False, include_history=True):
    """Read a saved report and any interrupted historical job metadata."""
    job = db.execute("""SELECT job.current_result_id,job.last_error,
        job.generation IS DISTINCT FROM job.processed_generation AS pending
        FROM public.research_workspace_run run LEFT JOIN public.paper_result_job job ON job.run_id=run.id
        WHERE run.id=%s AND (job.run_id IS NOT NULL OR public.paper_result_is_run(run.payload))""",
        (run_id,)).fetchone()
    if job is None:
        return None
    return load_versions(db, run_id, result_id, job, status_only=status_only, include_history=include_history)


def load_versions(db, run_id, result_id, job, *, status_only, include_history):
    identity = result_id or job["current_result_id"]
    current = None
    if identity:
        columns = VERSION_FIELDS if status_only else VERSION_FIELDS + ",r.payload"
        current = db.execute(f"""SELECT {columns} FROM public.paper_result_report r
            WHERE r.run_id=%s AND r.id=%s""", (run_id, identity)).fetchone()
        if current is None:
            raise KeyError(identity)
    state = current["status"] if current else "archived_unpublished"
    version = _version(current) if current else None
    versions = [] if status_only or not include_history else [_version(row) for row in db.execute(f"""
        SELECT {VERSION_FIELDS} FROM public.paper_result_report r
        WHERE r.run_id=%s ORDER BY r.processed_at DESC,r.id""", (run_id,))]
    return dict(state=state, pending=job["pending"], error=job["last_error"],
        updated_at=version["processed_at"] if version else None, latest_result_id=job["current_result_id"],
        version=version, versions=versions, report=current.get("payload") if current else None)
