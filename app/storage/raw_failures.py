"""The 24-hour retention boundary for unusable native wire frames."""

RECENT = "received_at > statement_timestamp() - interval '24 hours'"
COLUMNS = "id,source,received_at,stage,disposition,body_sha256,wire_bytes"
PURGE_BATCH = 128


def read(db, *, identity=None, include_body=False):
    columns = COLUMNS + (",body" if include_body else "")
    query = f"SELECT {columns} FROM current_acquisition_failure WHERE {RECENT}"
    if identity is not None:
        return db.execute(query + " AND id=%s", (identity,))
    return db.execute(query + (" ORDER BY id" if include_body else " ORDER BY id DESC"))


def prune(db):
    return db.execute(
        f"""WITH expired AS (
                SELECT position FROM acquisition_receipt WHERE kind='failure' AND NOT ({RECENT})
                ORDER BY position LIMIT %s FOR UPDATE SKIP LOCKED
            )
            DELETE FROM acquisition_receipt r USING expired
            WHERE r.kind='failure' AND r.position=expired.position""",
        (PURGE_BATCH,),
    ).rowcount
