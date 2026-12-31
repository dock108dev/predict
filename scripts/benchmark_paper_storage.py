"""Offline PostgreSQL sizing only. Use the isolated scripts/ci/postgres.py lane.

Seed a real two-member comparison, then replicate payload shapes, indexes and
grade updates in bulk. This bypasses admission deliberately to price workloads
that do not fit. Never use the clones as evidence of actual decisions or EV.
"""

from io import BytesIO
import json
import os
from random import Random
import subprocess
from time import perf_counter
from uuid import uuid4
from zipfile import ZipFile
import zlib

from psycopg import sql

from app.storage import paper_control
from app.collection import availability_worker
from app.research import availability_report
from app.storage import (
    main_measurements,
    market_opportunities,
    verified_paper,
)
from app.storage.store import encoded
from tests.availability_fixture import legacy_control
from tests.latest_board_fixture import LatestBoardFixture
from tests.main_first_fixture import publish, response, transport, verify


def sample(db):
    metrics = db.execute("""SELECT sum(pg_total_relation_size(oid))::bigint AS physical,
        sum(pg_indexes_size(oid))::bigint AS indexes,
        sum(pg_total_relation_size(nullif(reltoastrelid,0)))::bigint AS toast,
        pg_wal_lsn_diff(pg_current_wal_insert_lsn(),'0/0')::bigint AS wal
        FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind='r'
        AND (relname LIKE 'availability_%' OR relname LIKE 'main_paper_%'
              OR relname LIKE 'market_%' OR relname LIKE 'paper_%' OR relname='verified_paper_attempt')""").fetchone()
    started = perf_counter()
    charge = main_measurements.reviewer_storage(db)
    return dict(
        **metrics,
        charge=charge["decision"]["used_bytes"],
        holds=charge["reservations"],
        fills=charge["fills"],
        charge_ms=round((perf_counter() - started) * 1000, 2),
    )


def replicate(db, *, count, label):
    """New interval or changed revision for each original, all on committed rows."""
    db.execute(
        """INSERT INTO market_opportunity_revision
        (run_id,opportunity_id,game,offer_id,selection_key,cause,observed_at,economic_key,
          purchase_range,original,status,closed_at,close_reason)
        SELECT run_id,md5(offer_id||i::text)::uuid,'game-'||i,offer_id||'-'||i,
            selection_key||i,%s,observed_at,economic_key,purchase_range,
            jsonb_set(evidence,'{row,canonical_game_id}',to_jsonb('game-'||i)),
            'superseded',observed_at,'revised'
        FROM (SELECT * FROM paper_revision_evidence ORDER BY id LIMIT 2) src
        CROSS JOIN generate_series(1,%s) i""",
        (label, count),
    )


def attempts(db, label, *, success):
    # Clone the final result shape, including both receipts. A failed comparison
    # is given the same large result shape as a successful one for sizing.
    db.execute(
        """INSERT INTO availability_observation
        (run_id,selection_id,episode,venue,revision,original,change_reason,deadline,detected_at,
         claimed_at,sent_at,response_at,persisted_at,disposition,result)
        SELECT o.run_id,o.selection_id,md5(m.game||m.cause)::uuid,o.venue,o.revision,
         jsonb_set(jsonb_set(o.original,'{row,canonical_game_id}',to_jsonb(m.game)),
            '{markets,revision_id}',to_jsonb(m.id)),o.change_reason,o.deadline,
         o.detected_at-(m.id/100)*interval '1 day',o.claimed_at,o.sent_at,o.response_at,
         o.persisted_at,CASE WHEN %s THEN o.disposition ELSE 'inconclusive' END, o.result
        FROM (SELECT * FROM availability_observation ORDER BY id LIMIT 2) o
        JOIN market_opportunity_revision m ON m.cause=%s AND m.offer_id = (o.original#>>'{row,id}')||'-'||substr(m.game,6)""",
        (success, label),
    )
    db.execute(
        """UPDATE market_opportunity_revision m SET evidence_id=o.id
        FROM availability_observation o WHERE m.id=(o.original#>>'{markets,revision_id}')::bigint
        AND m.cause=%s AND o.original#>>'{markets,rule_id}' IS NOT NULL""",
        (label,),
    )
    db.execute(
        """INSERT INTO main_paper_game (run_id,game,attempts,market_driven)
        SELECT DISTINCT run_id,game,1,true FROM market_opportunity_revision WHERE cause=%s
        ON CONFLICT (run_id,game) DO UPDATE SET attempts=main_paper_game.attempts+1""",
        (label,),
    )


def fills(db, label):
    db.execute(
        """INSERT INTO verified_paper_attempt
        (observation_id,run_id,pick,main_game,status,claimed_at,finished_at,execution)
        SELECT o.id,p.run_id,p.pick||m.game,m.game,'filled',p.claimed_at,p.finished_at,p.execution
        FROM verified_paper_attempt p JOIN availability_observation src ON src.id=p.observation_id
        JOIN availability_observation o ON o.selection_id=src.selection_id
        JOIN market_opportunity_revision m ON (o.original#>>'{markets,revision_id}')::bigint=m.id
        WHERE m.cause=%s""",
        (label,),
    )
    db.execute("""INSERT INTO paper_game_claim SELECT md5(main_game||i)||md5(pick),observation_id
        FROM verified_paper_attempt CROSS JOIN generate_series(1,4) i WHERE main_game LIKE 'game-%'""")
    db.execute("""UPDATE verified_paper_attempt SET grade=jsonb_build_object(
        'state','pending','reason','sporting_result_not_final','at',finished_at,
        'home_score',102,'away_score',93,'outcome_id',md5(pick),'previous_final',NULL)""")
    db.execute("""UPDATE verified_paper_attempt SET grade=grade||jsonb_build_object(
        'state','unresolved','reason','sporting_result_score_conflict','previous_final',grade,
        'outcome_id',md5(pick||'corrected'))""")


def compact_options(db):
    """Physical lower bounds for alternative body storage only, in session-local tables."""
    db.execute("CREATE TEMP TABLE compressed (id bigint PRIMARY KEY, body bytea)")
    db.execute("CREATE TEMP TABLE grouped (episode uuid PRIMARY KEY, body bytea)")
    db.execute("CREATE TEMP TABLE pointers (id bigint PRIMARY KEY, revision bigint)")
    # One immutable reference to the original would still require an admission
    # delta for evaluated_at, cutoff, opportunity and the assigned revision.
    db.execute("""INSERT INTO pointers SELECT id,(original#>>'{markets,revision_id}')::bigint
                  FROM availability_observation""")
    with db.transaction(), db.cursor(name="bodies") as cursor:
        cursor.execute(
            "SELECT id,evidence AS original FROM paper_revision_evidence ORDER BY id"
        )
        batch = []
        for item in cursor:
            batch.append((item["id"], zlib.compress(encoded(item["original"]))))
            if len(batch) >= 100:
                db.cursor().executemany("INSERT INTO compressed VALUES (%s,%s)", batch)
                batch.clear()
        if batch:
            db.cursor().executemany("INSERT INTO compressed VALUES (%s,%s)", batch)
    with db.transaction(), db.cursor(name="groups") as cursor:
        cursor.execute("""SELECT episode, jsonb_agg(jsonb_build_array(id,original,result) ORDER BY id) payload
               FROM availability_observation GROUP BY episode""")
        for item in cursor:
            db.execute(
                "INSERT INTO grouped VALUES (%s,%s)",
                (item["episode"], zlib.compress(encoded(item["payload"]))),
            )
    return db.execute("""SELECT pg_total_relation_size('compressed') compact_revisions,
            pg_total_relation_size('grouped') compact_comparisons,
            pg_total_relation_size('pointers') revision_links,
            pg_total_relation_size('market_opportunity_revision') revisions,
            pg_total_relation_size('availability_observation') comparisons""").fetchone()


def export(db, run):
    started = perf_counter()
    with db.transaction():
        db.execute("SET LOCAL statement_timeout='10s'")
        offers = availability_report.read(db, run_id=run, offers_only=True)
        page = perf_counter()
        report = availability_report.read(db, run_id=run)
        read = perf_counter()
        assert offers["market_opportunities"] == report["market_opportunities"]
        data = availability_report.snapshot(
            db, run, cut=report["market_opportunities"]["cut"]
        )
    done = perf_counter()
    with ZipFile(BytesIO(data)) as archive:
        assert archive.testzip() is None
        size = sum(i.file_size for i in archive.infolist())
    return dict(
        page_s=round(page - started, 3),
        read_s=round(read - page, 3),
        zip_s=round(done - read, 3),
        zip_bytes=len(data),
        raw_bytes=size,
    )


def backup(owner, db, *, revisions=4000, fills=1000, grades=2000):
    """Utility commands inherit only the disposable postgresql lane's connection."""
    assert db.info.host == os.environ["PGHOST"] == os.environ["DA_TEST_PGSOCKET"]
    assert db.info.host.startswith("/tmp/predict-pg-")

    def fingerprints(conn):
        return conn.execute("""SELECT 'revision' AS kind,id,md5(evidence::text) AS checksum FROM paper_revision_evidence
            UNION ALL SELECT 'attempt',id,md5(to_jsonb(o)::text) FROM availability_observation o
            UNION ALL SELECT 'execution',observation_id,md5(to_jsonb(p)::text) FROM verified_paper_attempt p
            UNION ALL SELECT 'grade',id,md5(to_jsonb(g)::text) FROM market_grade_history g
            UNION ALL SELECT 'claim',observation_id,md5(occurrence) FROM paper_game_claim
            UNION ALL SELECT 'game',0,md5(to_jsonb(g)::text) FROM main_paper_game g
            ORDER BY 1,2,3""").fetchall()

    before = fingerprints(db)
    assert sum(row["kind"] == "revision" for row in before) == revisions
    assert all(row["checksum"] for row in before)
    dest = "sizing_" + uuid4().hex
    data = subprocess.check_output(["pg_dump", "-Fc", owner.name], timeout=120)
    db.execute(
        sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(dest))
    )
    subprocess.run(
        ["pg_restore", "--exit-on-error", "-d", dest],
        input=data,
        check=True,
        timeout=120,
    )
    with owner.connect(dest) as restored:
        assert fingerprints(restored) == before
        assert sample(restored)["fills"] == fills
        assert (
            restored.execute(
                "SELECT count(*) AS n FROM market_grade_history"
            ).fetchone()["n"]
            == grades
        )
        return dict(
            backup_bytes=len(data),
            restored=sample(restored),
            restored_db_bytes=restored.execute(
                "SELECT pg_database_size(current_database()) AS n"
            ).fetchone()["n"],
        )


class PaperStorage(LatestBoardFixture):
    async def asyncSetUp(self):
        pass

    async def test_measure(self):
        with self.connect() as db:
            publish(db)
            run = (legacy_control(db, 'start_markets', None)
                   if os.getenv("PREDICT_STORAGE_ACTION") == 'start_markets'
                   else paper_control.command(db, 'enable', None, '0'))['run_id']
            market_opportunities.maintain(db)
            async with transport(response) as native:
                await verify(db, native)
                job = verified_paper.claim(db, "kalshi")
                assert job
                await availability_worker._verify_one(db, native, job)
            paper_control.command(db, 'stop', run)
            market_opportunities.maintain(db)
            assert (
                db.execute(
                    "SELECT count(*) AS n FROM availability_observation"
                ).fetchone()["n"]
                == 2
            )
            original = db.execute("""SELECT evidence AS original,pg_column_size(evidence) AS size
                FROM paper_revision_evidence ORDER BY id LIMIT 1""").fetchone()
            raw = encoded(original["original"])
            print(
                "shape",
                json.dumps(
                    dict(
                        raw=len(raw),
                        postgres=original["size"],
                        zlib=len(zlib.compress(raw)),
                    )
                ),
                flush=True,
            )
            stats = {}

            def record(step):
                stats[step] = sample(db)
                print(step, json.dumps(stats[step]), flush=True)

            record("seed")
            replicate(db, count=999, label="initial")
            record("origins")
            attempts(db, "initial", success=True)
            record("confirmed")
            db.execute("VACUUM market_opportunity_revision")
            record("after_vacuum")
            fills(db, "initial")
            record("filled")
            assert stats["filled"]["fills"] == 1000
            db.execute(
                "UPDATE main_paper_game SET closing_frames=%s",
                (Random(42).randbytes(1536),),
            )
            record("closes")
            assert stats["closes"]["holds"] == 0
            replicate(db, count=1000, label="changed")
            record("revisions")
            attempts(db, "changed", success=False)
            record("inconclusive")
            db.execute("VACUUM market_opportunity_revision")
            record("after_final_vacuum")
            assert (
                db.execute(
                    "SELECT count(*) AS n FROM availability_observation"
                ).fetchone()["n"]
                == 4000
            )
            assert stats["inconclusive"]["holds"] == 0
            assert main_measurements.reviewer_storage(db)["forecast_fills"] is not None
            print("compact", json.dumps(compact_options(db)), flush=True)
            print("backup", json.dumps(backup(self, db)), flush=True)
            print("export", json.dumps(export(db, run)), flush=True)
