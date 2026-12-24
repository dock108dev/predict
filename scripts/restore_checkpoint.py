"""Private stdin probe for rehearse_restore. Only run in its socket sandbox."""

import hashlib
import json
import os
from pathlib import Path


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def fingerprints(db):
    tables = (
        "data_runtime",
        "availability_run",
        "availability_observation",
        "verified_paper_attempt",
        "paper_first_decision_grade",
        "ev_experiment_accounting",
        "execution_configuration",
        "execution_control",
        "execution_order_intent",
        "execution_order_event",
        "odds_archive_stage",
        "odds_archive_usage",
        "odds_archive_feed_status",
        "native_trading_offer",
    )
    result = {}
    for table in tables:
        digest = hashlib.sha256()
        count = 0
        # Hash inside PostgreSQL before sorting. Never print source records.
        with db.cursor(name="verify_rows") as rows:
            rows.execute(f"""SELECT sha256(convert_to(to_jsonb(t)::text,'UTF8')) AS h
                             FROM public.{table} t ORDER BY h""")
            for row in rows:
                digest.update(row["h"])
                count += 1
        result[table] = [count, digest.hexdigest()]
    return result


def check(db):
    from app.research import availability_report
    from app.storage import database_roles as roles, store

    report = {}
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        require(
            db.execute("SHOW session_replication_role").fetchone()[
                "session_replication_role"
            ]
            == "origin",
            "Unexpected trigger bypass",
        )
        report["fingerprints"] = fingerprints(db)
        report["migrations"] = db.execute(
            "SELECT count(*) AS n FROM schema_migration"
        ).fetchone()["n"]
        report["pending"] = store.Store(db).pending_migrations()
        state = db.execute("""SELECT heartbeat_at, global_stopped, paused_sources, dispatch FROM data_runtime
                              WHERE singleton""").fetchone()
        require(state, "Missing collection controls")
        report["controls"] = state
        report["orders"] = db.execute("""SELECT count(*) FILTER (WHERE state IN
            ('queued','open','partially_filled','needs_reconciliation')) AS unresolved,
            sum(actual_fee) AS fees,sum(actual_cost) AS cost FROM execution_order_intent""").fetchone()
        report["grades"] = (
            db.execute("""SELECT count(*) FILTER (WHERE status='filled') AS fills,
            count(grade) AS grade_documents, max(finished_at) AS last_finish FROM verified_paper_attempt""").fetchone()
        )
        report["published"] = db.execute(
            "SELECT max(published_at) AS at FROM native_trading_offer"
        ).fetchone()["at"]
        report["archive"] = db.execute("""SELECT staged_bytes,
            (SELECT coalesce(sum(bytes),0) FROM odds_archive_stage) AS summed,
            (SELECT max(last_verified_at) FROM odds_archive_feed_status) AS exported
            FROM odds_archive_usage WHERE singleton""").fetchone()
        require(
            report["archive"]["staged_bytes"] == report["archive"]["summed"],
            "Archive usage mismatch",
        )
        if db.info.user == roles.WEB:
            store.Store(db).require_current_schema()
            require(roles.verify_socket_login(db) == roles.WEB, "Unexpected app login")
            require(
                not db.execute("""SELECT rolsuper OR has_table_privilege('verified_paper_attempt','DELETE')
                   AS unsafe FROM pg_roles WHERE rolname=current_user""").fetchone()[
                    "unsafe"
                ],
                "Unsafe web role",
            )
            runs = db.execute("""SELECT r.id::text, count(o.id) AS observations, max(o.committed_at) AS latest
                                  FROM availability_run r LEFT JOIN availability_observation o ON o.run_id=r.id
                                  GROUP BY r.id ORDER BY r.started_at DESC, r.id LIMIT 2""").fetchall()
            require(runs, "No studies to verify")
            report["runs"] = []
            for run in runs:
                view = availability_report.read(db, run_id=run["id"])
                require(
                    view["total"] == run["observations"], "Unexpected application count"
                )
                report["runs"].append(
                    dict(observations=view["total"], latest=run["latest"])
                )
    return report


class InterruptedUpgrade(Exception):
    pass


def main():
    from app.storage import database_roles as roles, store

    require(
        os.environ.get("PREDICT_DB_SOCKET") == "/run/predict-postgres",
        "Sandbox socket required",
    )
    # Some kernels expose unconfigured tunnel devices in a fresh namespace.
    up = {
        flag.parent.name
        for flag in Path("/sys/class/net").glob("*/flags")
        if int(flag.read_text(), 16) & 1
    }
    require(up == {"lo"}, "Only loopback may be up")
    with store.connect() as db:
        nonce = os.environ["RESTORE_SANDBOX"]
        require(
            nonce
            and db.execute(
                "SELECT current_setting('predict.restore_sandbox') AS id"
            ).fetchone()["id"]
            == nonce,
            "Refusing non-rehearsal cluster",
        )
        report = check(db)
        if db.info.user == roles.BOOTSTRAP:
            # Interrupt an actual upgrade before its outer COMMIT. A marker
            # also exercises DDL rollback for an already-current dump.
            try:
                with db.transaction():
                    db.execute("CREATE TABLE restore_interruption_probe (id int)")
                    store.Store(db).migrate()
                    raise InterruptedUpgrade
            except InterruptedUpgrade:
                pass
            require(
                not db.execute(
                    "SELECT to_regclass('restore_interruption_probe') AS t"
                ).fetchone()["t"],
                "Interrupted DDL persisted",
            )
            require(
                check(db) == report, "Interrupted migration changed protected records"
            )
            store.Store(db).migrate()
            roles.enable(db)
            report["interruption_rolled_back"] = True
        else:
            require(db.info.user == roles.WEB, "Unexpected runtime role")
        print(json.dumps(report, default=str))


if __name__ == "__main__":
    main()
