"""Reopen a synthetic cluster across two pinned PG16 images, then restore separately."""

from contextlib import contextmanager
from functools import partial
import os
import re
import sys
from tempfile import TemporaryFile

from app.storage.database_roles import BOOTSTRAP, COLLECTOR, MIGRATOR, RUNTIME, WEB
from . import rehearse_restore as pg


def web_id(run, image, pin):
    web = pg.image_id(run, image)
    run(
        "run", "--rm", *pg.WEB_SANDBOX, web, "sh", "-ec",
        'test "$(id -u):$(id -g)" = 10001:10001 && grep -Fxq "    image: $1" deploy/managed/compose.yml',
        "sh", pin,
    )
    return web


@contextmanager
def shared_socket(run, previous):
    # Model the service mount, which the entrypoint does not prepare. Only
    # initialize a fresh disposable volume, once, under the previous identity.
    with pg.volume(run) as socket:
        run(
            "run", "--rm", *pg.ISOLATED, "--entrypoint", "sh",
            "-v", socket + ":/run/predict-postgres", previous, "-ec",
            "chown postgres:postgres /run/predict-postgres && chmod 0755 /run/predict-postgres",
        )
        yield socket


@contextmanager
def server(run, pin, socket, data):
    with pg.database(run, pin, socket, data=data) as db:
        pg.ready(run, db)
        # A private connection alone cannot verify the application mount.
        run("exec", db, "test", "-S", "/run/predict-postgres/.s.PGSQL.55432")
        run(
            "exec", db, "sh", "-ec",
            'test "$(stat -c %u /proc/1)" = "$(id -u postgres)" && test "$(uname -m)" = x86_64',
        )
        image = pg.image_id(run, pin)
        loaded = run("inspect", "--format", "{{.Config.Image}} {{.Image}}", db)
        pg.require(loaded == f"{pin} {image}", "Wrong PostgreSQL image")
        print("DB", loaded)
        cluster = pg.query(run, db, "SELECT system_identifier FROM pg_control_system()")
        pg.require(cluster.isdigit(), "Invalid cluster identity")
        yield db, cluster
        pg.stop(run, db)


def split(run, db, client):
    client(BOOTSTRAP, command=("-m", "app.storage", "roles-enable"))
    return pg.split(run, db)


def verify(run, db, client, passwords, expected):
    pg.require(pg.query(run, db, SNAPSHOT) == expected, "Storage witnesses changed")
    pending = client(MIGRATOR, command=("-m", "app.storage", "migration-status"),
                     password=passwords[MIGRATOR])
    pg.require(pending == "0", "Pending migrations")
    for role in RUNTIME:
        client(role, VERIFY, passwords[role])


def rehearse(previous):
    candidate = pg.postgres_pin()
    pg.require(re.fullmatch(pg.POSTGRES_PIN, previous),
               "Expected a pinned PostgreSQL 16 image")
    pg.require(previous != candidate, "Expected a database pin change")
    run = pg.local_docker()
    old_web = web_id(run, os.environ["PREDICT_PREVIOUS_WEB_IMAGE"], previous)
    new_web = web_id(run, os.environ["PREDICT_WEB_IMAGE"], candidate)
    print(f"Previous web {old_web}\nCandidate web {new_web}")
    with shared_socket(run, previous) as socket, pg.volume(run) as data, TemporaryFile() as dump:
        old = partial(pg.app, run, socket, old_web)
        new = partial(pg.app, run, socket, new_web)
        with server(run, previous, socket, data) as (db, original):
            old(BOOTSTRAP, MIGRATE)
            old(BOOTSTRAP, command=("-m", "app.storage", "migrate"))
            print("Migrated 161 to", pg.query(run, db, "SELECT count(*) FROM schema_migration"))
            passwords = split(run, db, old)
            old(COLLECTOR, POPULATE, passwords[COLLECTOR])
            pg.query(run, db, DECISION)
            before = pg.query(run, db, SNAPSHOT)
            verify(run, db, old, passwords, before)
            run("exec", db, "pg_dump", *pg.ACCESS, "-Fc", "--compress=zstd:1", stdout=dump)

        # Rollback must keep the command written after the dump.
        with server(run, candidate, socket, data) as (db, cluster):
            pg.require(cluster == original, "Candidate reopened another cluster")
            verify(run, db, new, passwords, before)
            print(new(WEB, DENIED_WRITE, passwords[WEB]))
            latest = pg.query(run, db, SNAPSHOT)
            count = pg.query(run, db, "SELECT count(*) FROM data_runtime_command WHERE id='after-backup'")
            pg.require(count == "1", "Missing post-backup command")
        with server(run, previous, socket, data) as (db, cluster):
            pg.require(cluster == original, "Rollback reopened another cluster")
            verify(run, db, old, passwords, latest)
        print("Previous DB and web reopened the original volume including the later command.")

        with pg.volume(run) as restored, server(run, candidate, socket, restored) as (db, cluster):
            pg.require(cluster != original, "Expected an independent cluster")
            dump.seek(0)
            pg.restore_dump(run, db, dump)
            restored_passwords = split(run, db, new)
            verify(run, db, new, restored_passwords, before)
        print("Candidate recovered the backup on independent storage and verified split role access.")


# Application checks run inside the exact web images associated with each pin.
MIGRATE = b'''
from app.storage.store import Store, connect
with connect() as db:
    store = Store(db)
    store.migrate(through="161_sgo_event_admission.sql")
    assert store.pending_migrations() > 0
    db.execute("CREATE EXTENSION pgstattuple")
'''

POPULATE = b'''
from datetime import datetime, timezone
from app.collection.runtime_status import RuntimeState
from app.storage.odds_archive import observation, record
from app.storage.store import connect

with connect() as db:
    RuntimeState()._write_authority(db, dict(runtime_id="fixture", state="stopped", config={},
        states={}, dispatch=False, status={}, fingerprint="fixture",
        paused_sources=["sportsgameodds"], global_stopped=True))
    now = datetime.now(timezone.utc).isoformat()
    record(db, "kalshi", [observation("kalshi","top",["away"],"game",now,now,["fixture"],["available"])])
'''

DENIED_WRITE = b'''
import psycopg
from app.storage.store import connect
with connect() as db:
    db.execute("""INSERT INTO data_runtime_command(id,runtime_id,action,body,expires_at)
                  VALUES ('after-backup','fixture','stop','{}',now()+interval '1 minute')""")
    try:
        db.execute("DELETE FROM paper_first_decision_grade")
    except psycopg.errors.InsufficientPrivilege:
        print("Candidate web write to protected grades denied as expected.")
    else:
        raise AssertionError("Web could erase a protected grade")
'''

VERIFY = b'''
import os
from app.storage import database_roles as roles, store

assert os.getuid() == 10001
with store.connect() as db:
    role = roles.verify_socket_login(db)
    assert role == os.environ["PREDICT_DB_ROLE"]
    assert not db.execute("SELECT rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()["rolsuper"]
    if role == roles.ARCHIVE:
        assert db.execute("SELECT count(*) AS n FROM odds_archive_stage").fetchone()["n"] == 1
    else:
        store.Store(db).require_current_schema()
        assert db.execute("SELECT global_stopped,paused_sources,dispatch FROM data_runtime").fetchone() == dict(
            global_stopped=True, paused_sources=["sportsgameodds"], dispatch=False)
        assert db.execute("""SELECT 1 FROM paper_first_decision JOIN paper_first_decision_grade
                             USING(campaign_id,game_id,schedule_id,target_at) WHERE state='trade'""").fetchone()
'''

DECISION = '''
BEGIN;
INSERT INTO paper_campaign(id,payload,payload_bytes) VALUES ('fixture','{}',2);
INSERT INTO ev_experiment_record(id,kind,payload_bytes,payload)
    SELECT kind,kind,2,'{}' FROM unnest(ARRAY['policy','schedule','outcome']) AS kind;
INSERT INTO ev_experiment_game(id,policy_id,provider,source_event_id,event,discovered_at,first_observed_at,schedule_id)
    VALUES ('game','policy','fixture','event','{}',now(),now(),'schedule');
INSERT INTO paper_first_decision(campaign_id,game_id,schedule_id,target_at,deadline_at,
    decided_at,state,reason,board_read_at,quote_expires_at,payload)
    VALUES ('fixture','game','schedule',now(),now(),now(),'trade','fixture',now(),now()+interval '1 minute',
            '{"frozen_quote_id":"fixture"}');
INSERT INTO paper_first_decision_grade(campaign_id,game_id,schedule_id,target_at,outcome_id,payload)
    VALUES ('fixture','game','schedule',now(),'outcome','{"state":"win"}');
COMMIT;
'''

SNAPSHOT = '''
SELECT version,sha256 FROM schema_migration ORDER BY version;
SELECT row_to_json(r) FROM data_runtime r;
SELECT row_to_json(r) FROM paper_campaign r;
SELECT row_to_json(r) FROM paper_first_decision r;
SELECT row_to_json(r) FROM paper_first_decision_grade r;
SELECT row_to_json(r) FROM odds_archive_stage r;
SELECT row_to_json(r) FROM data_runtime_command r;
'''

if __name__ == "__main__":
    rehearse(sys.argv[1])
