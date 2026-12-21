#!/usr/bin/env bash
# Run from the checkout with both pinned PG16 images and both web images loaded.
# Supply the previous PostgreSQL image as the sole argument. Only fresh Docker
# volumes are mounted. No Compose project, host database or .env is used.
set -euo pipefail
umask 077
previous=${1:?Pass the previous postgres:16-bookworm image including its digest}
candidate=$(awk '$1=="image:" && $2~/^postgres:/ {print $2}' deploy/compose.yml)
for pin in "$previous" "$candidate"; do
    [[ "$pin" =~ ^postgres:16-bookworm@sha256:[0-9a-f]{64}$ ]] || exit 1
done
[[ "$previous" != "$candidate" ]] || { echo "Expected a database pin change" >&2; exit 1; }
isolated=(--platform linux/amd64 --pull never --network none)
web_id() {
    local image
    image=$(docker image inspect --format '{{.Id}}' "$1") || return 1
    # Freeze local tags and check the database pin carried by each actual web bundle.
    docker run --rm "${isolated[@]}" --read-only --cap-drop ALL --security-opt no-new-privileges \
        "$image" sh -ec 'test "$(id -u):$(id -g)" = 10001:10001 &&
            grep -Fxq "    image: $1" deploy/managed/compose.yml' sh "$2" || {
        echo "Unexpected web user or PostgreSQL pin in $1" >&2
        return 1
    }
    echo "$image"
}
old_web=$(web_id "${PREDICT_PREVIOUS_WEB_IMAGE:?Set the previous web image}" "$previous")
new_web=$(web_id "${PREDICT_WEB_IMAGE:?Set the candidate web image}" "$candidate")
printf 'Previous web %s\nCandidate web %s\n' "$old_web" "$new_web"
scratch=$(mktemp -d)
db= data= restored= socket=
cleanup() {
    local status=$? volume
    if [[ -n $db ]]; then docker rm -fv "$db" >/dev/null || status=1; fi
    for volume in "$data" "$restored" "$socket"; do
        if [[ -n $volume ]]; then docker volume rm "$volume" >/dev/null || status=1; fi
    done
    rm -rf -- "$scratch"
    exit "$status"
}
trap cleanup EXIT

data=$(docker volume create)
restored=$(docker volume create)
socket=$(docker volume create)
access=(-h /var/run/postgresql -p 55432 -U prediction_arb -d prediction_arb)
query() {
    docker exec -i "$db" psql -X -v ON_ERROR_STOP=1 -Atq "${access[@]}" "$@"
}
stop_db() {
    docker stop --timeout 60 "$db" >/dev/null
    [[ $(docker inspect --format '{{.State.ExitCode}}' "$db") == 0 ]]
    docker rm -v "$db" >/dev/null
    db=
}
start_db() {
    local pin=$1 volume=$2
    db=$(POSTGRES_PASSWORD=$(openssl rand -hex 32) docker run -d "${isolated[@]}" \
        --shm-size 256m -e POSTGRES_PASSWORD -e POSTGRES_USER=prediction_arb \
        -e 'POSTGRES_INITDB_ARGS=--locale=C --encoding=UTF8' \
        -v "$socket:/var/run/postgresql" -v "$volume:/var/lib/postgresql/data" \
        "$pin" postgres -c listen_addresses= -c port=55432)
    # Wait for the final postmaster, not initdb's temporary server.
    for _ in {1..90}; do
        if docker exec "$db" grep -qx postgres /proc/1/comm &&
           [[ $(query -c "SELECT current_setting('server_version_num')::int/10000") == 16 ]]; then
            break
        fi
        sleep 1
    done
    docker exec "$db" sh -ec '
        grep -qx postgres /proc/1/comm
        test "$(stat -c %u /proc/1)" = "$(id -u postgres)"
        test "$(uname -m)" = x86_64'
    [[ $(query -c "SELECT current_setting('server_version_num')::int/10000") == 16 ]]
    [[ $(docker inspect --format '{{.Config.Image}}' "$db") == "$pin" ]]
    [[ $(docker inspect --format '{{.Image}}' "$db") == "$(docker image inspect --format '{{.Id}}' "$pin")" ]]
    docker inspect --format 'DB {{.Config.Image}} loaded {{.Image}}' "$db"
    cluster=$(query -c 'SELECT system_identifier FROM pg_control_system()')
    [[ $cluster =~ ^[0-9]+$ ]]
}

# Use root only for the bootstrap peer. Runtime checks exercise the shipped
# image user and the same private socket and SCRAM policy as a split deployment.
app() {
    local role=$1 user=(--env PREDICT_DB_PASSWORD) PREDICT_DB_PASSWORD=
    shift
    if [[ $role == prediction_arb ]]; then
        user=(--user 0:0)
    else
        PREDICT_DB_PASSWORD=$(<"$scratch/$role")
    fi
    export PREDICT_DB_PASSWORD
    docker run --rm -i "${isolated[@]}" "${user[@]}" --read-only \
        --cap-drop ALL --security-opt no-new-privileges -v "$socket:/run/predict-postgres:ro" \
        -e PREDICT_DB_SOCKET=/run/predict-postgres -e PREDICT_DB_ROLE="$role" \
        "$web" python "$@"
}

split_roles() {
    app prediction_arb -m app.storage roles-enable
    for role in predict_web predict_collector predict_archive predict_migrator; do
        if [[ ! -e "$scratch/$role" ]]; then openssl rand -hex 32 > "$scratch/$role"; fi
        printf "ALTER ROLE %s PASSWORD '%s';\n" "$role" "$(<"$scratch/$role")"
    done | query
    docker cp deploy/postgres-split-hba.conf "$db:/var/lib/postgresql/data/pg_hba.conf"
    docker cp deploy/postgres-split-ident.conf "$db:/var/lib/postgresql/data/pg_ident.conf"
    docker exec "$db" sh -ec 'chown postgres:postgres "$PGDATA/pg_hba.conf" "$PGDATA/pg_ident.conf"'
    [[ $(query -c 'SELECT pg_reload_conf()') == t ]]
}

snapshot() {
    query <<'SQL'
SELECT version,sha256 FROM schema_migration ORDER BY version;
SELECT row_to_json(r) FROM data_runtime r;
SELECT row_to_json(r) FROM paper_campaign r;
SELECT row_to_json(r) FROM paper_first_decision r;
SELECT row_to_json(r) FROM paper_first_decision_grade r;
SELECT row_to_json(r) FROM odds_archive_stage r;
SELECT row_to_json(r) FROM data_runtime_command r;
SQL
}
verify() {
    snapshot > "$scratch/readback"
    cmp "$1" "$scratch/readback"
    [[ $(app predict_migrator -m app.storage migration-status) == 0 ]]
    for role in predict_web predict_collector predict_archive; do
        app "$role" - <<'PY'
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
PY
    done
}

web=$old_web
start_db "$previous" "$data"
original_cluster=$cluster
app prediction_arb - <<'PY'
from app.storage.store import Store, connect
with connect() as db:
    store = Store(db)
    store.migrate(through="161_sgo_event_admission.sql")
    assert store.pending_migrations() > 0
    db.execute("CREATE EXTENSION pgstattuple")
PY
app prediction_arb -m app.storage migrate
echo "Migrated 161 to $(query -c 'SELECT count(*) FROM schema_migration')"
split_roles

# Small storage witnesses with real keys and constraints. The experiment
# calculation itself is covered by the database role suite.
app predict_collector - <<'PY'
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
PY
query <<'SQL'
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
SQL
snapshot > "$scratch/before"
verify "$scratch/before"
docker exec "$db" pg_dump "${access[@]}" -Fc -Z1 > "$scratch/backup"
stop_db

# A pin-only failure must recover the previous image without rewinding a
# committed write made since backup. Induce an actual web permission failure.
web=$new_web
start_db "$candidate" "$data"
[[ $cluster == "$original_cluster" ]]
verify "$scratch/before"
app predict_web - <<'PY'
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
PY
snapshot > "$scratch/latest"
[[ $(query -c "SELECT count(*) FROM data_runtime_command WHERE id='after-backup'") == 1 ]]
stop_db
web=$old_web
start_db "$previous" "$data"
[[ $cluster == "$original_cluster" ]]
verify "$scratch/latest"
stop_db
echo "Previous DB and web reopened the original volume including the later command."

# Restore to a distinct volume. The pre-backup snapshot must match exactly.
web=$new_web
start_db "$candidate" "$restored"
[[ $cluster != "$original_cluster" ]]
docker exec -i -e 'PGOPTIONS=-c session_replication_role=replica' "$db" pg_restore \
    "${access[@]}" --single-transaction --exit-on-error --no-owner --no-privileges < "$scratch/backup"
split_roles
verify "$scratch/before"
stop_db
echo "Candidate recovered the backup on independent storage and verified split role access."
