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
        "schema_migration",
        "data_runtime",
        "data_runtime_command",
        "public_fee_schedule",
        "availability_run",
        "availability_observation",
        "availability_gap",
        "availability_head",
        "verified_paper_attempt",
        "paper_campaign",
        "paper_campaign_retirement",
        "paper_campaign_archive",
        "paper_first_decision",
        "paper_first_decision_grade",
        "ev_experiment_accounting",
        "ev_experiment_game",
        "execution_configuration",
        "execution_control",
        "execution_order_intent",
        "execution_order_event",
        "novig_paper_activation",
        "novig_paper_work",
        "odds_archive_stage",
        "odds_archive_batch",
        "odds_archive_head",
        "odds_archive_usage",
        "odds_archive_feed_status",
        "market_evidence_archive",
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


def permissions(db):
    from app.storage import database_roles as roles

    # Compare effective grants, including column-only updates. No other
    # runtime or acquisition process needs to start to exercise this policy.
    rows = db.execute(
        """SELECT rolname,
        has_column_privilege(rolname,'verified_paper_attempt','grade','UPDATE') AS grade,
        has_table_privilege(rolname,'verified_paper_attempt','DELETE') AS delete_attempt,
        has_table_privilege(rolname,'execution_order_intent','INSERT') AS insert_intent,
        has_table_privilege(rolname,'odds_archive_stage','DELETE') AS delete_stage,
        has_table_privilege(rolname,'schema_migration','INSERT') AS migrate
        FROM pg_roles WHERE rolname=ANY(%s) AND rolcanlogin AND NOT rolsuper""",
        (list(roles.ROLES),),
    ).fetchall()
    grants = {
        row["rolname"]: sorted(key for key, value in row.items() if value is True)
        for row in rows
    }
    require(
        grants
        == {
            roles.WEB: ["insert_intent"],
            roles.COLLECTOR: ["grade"],
            roles.ARCHIVE: ["delete_stage"],
            roles.MIGRATOR: [
                "delete_attempt",
                "delete_stage",
                "grade",
                "insert_intent",
                "migrate",
            ],
        },
        "Unexpected restored permissions",
    )
    return grants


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
        report["migrations"] = report["fingerprints"]["schema_migration"][0]
        report["pending"] = store.Store(db).pending_migrations()
        state = db.execute("""SELECT heartbeat_at, global_stopped, paused_sources, dispatch FROM data_runtime
                              WHERE singleton""").fetchone()
        require(state, "Missing collection controls")
        report["controls"] = state
        report["orders"] = db.execute("""SELECT count(*) FILTER (WHERE state IN
            ('queued','open','partially_filled','needs_reconciliation')) AS unresolved,
            sum(actual_fee) AS fees,sum(actual_cost) AS cost FROM execution_order_intent""").fetchone()
        report["grades"] = (
            db.execute("""SELECT count(*) FILTER (WHERE p.status='filled') AS fills,
            count(p.grade) AS grade_documents, max(p.finished_at) AS last_finish,
            count(*) FILTER (WHERE p.grade->>'outcome_id' IS NOT NULL AND proof.id IS NULL) AS missing,
            encode(sha256(string_agg(sha256(convert_to(
                jsonb_build_array(p.observation_id,p.grade,proof)::text,'UTF8')),
                ''::bytea ORDER BY p.observation_id) FILTER (WHERE p.grade IS NOT NULL)), 'hex') AS sha256
            FROM verified_paper_attempt p
            LEFT JOIN ev_experiment_record proof ON proof.id=p.grade->>'outcome_id'
                AND proof.kind='outcome' AND proof.game_id=p.game_id""").fetchone()
        )
        require(not report["grades"]["missing"], "Missing retained grade outcome")
        report["published"] = db.execute(
            "SELECT max(published_at) AS at FROM native_trading_offer"
        ).fetchone()["at"]
        # Archive files identify the pull and its bytes, but have no SQL
        # lifecycle timestamps. Compare that portable identity separately.
        report["archive"] = db.execute("""WITH manifest AS (
            SELECT sha256(convert_to(jsonb_build_array(
                pull_id,batch_sha256,sha256,raw_bytes,compressed_bytes)::text,'UTF8')) AS h
            FROM market_evidence_archive
        ) SELECT staged_bytes,
            (SELECT count(*) FROM manifest) AS members,
            (SELECT encode(sha256(coalesce(string_agg(h,''::bytea ORDER BY h),''::bytea)), 'hex')
             FROM manifest) AS manifest_sha256,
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
            report["permissions"] = permissions(db)
            # Archive files may contain only status records. Require a priced
            # level for a quote sample and identify its committed snapshot.
            report["quotes"] = db.execute("""SELECT DISTINCT ON (o.venue)
                o.venue,o.id AS offer,s.id AS revision,s.created_at,
                s.payload#>>'{book,received_at}' AS received_at,
                s.payload#>>'{book,levels,0,price}' AS price,
                s.payload#>>'{book,levels,0,quantity}' AS quantity,
                encode(sha256(convert_to(s.payload::text,'UTF8')), 'hex') AS sha256
                FROM native_trading_offer o JOIN native_trading_snapshot s
                  ON s.id=o.snapshot_id AND s.offer_id=o.id
                WHERE o.venue IN ('kalshi','polymarket_us')
                  AND s.payload#>>'{row,revision}'=s.id
                  AND s.payload#>>'{book,levels,0,price}' IS NOT NULL
                  AND s.payload#>>'{book,levels,0,quantity}' IS NOT NULL
                ORDER BY o.venue,s.created_at DESC,s.id""").fetchall()
            runs = db.execute("""SELECT r.id::text, count(o.id) AS observations, max(o.committed_at) AS latest,
                                  encode(sha256(string_agg(sha256(convert_to(to_jsonb(o)::text,'UTF8')),
                                      ''::bytea ORDER BY o.id) FILTER (WHERE o.id IS NOT NULL)), 'hex') AS sha256
                                  FROM availability_run r LEFT JOIN availability_observation o ON o.run_id=r.id
                                  GROUP BY r.id ORDER BY r.started_at DESC, r.id LIMIT 2""").fetchall()
            require(runs, "No studies to verify")
            for run in runs:
                view = availability_report.read(db, run_id=run["id"])
                require(
                    view["total"] == run["observations"], "Unexpected application count"
                )
            report["runs"] = runs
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
                    if report["pending"]:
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
            if report["pending"]:
                store.Store(db).migrate()
            roles.enable(db)
            report["interruption_rolled_back"] = True
        else:
            require(db.info.user == roles.WEB, "Unexpected runtime role")
        print(json.dumps(report, default=str))


if __name__ == "__main__":
    main()
