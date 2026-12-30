#!/usr/bin/env bash
set -euo pipefail

# Preserve the role and rollback checks on disabled sources, then run the
# shared provider replay in a fresh disposable project.
replay_python=${PREDICT_REPLAY_PYTHON:-python3}
report_root=${PREDICT_CI_REPORT_ROOT:-test-results/compose-rehearsal}
scratch=$(mktemp -d)
project="predict-smoke-$$"
web=$("$replay_python" -m tests.system_replay.compose_proxy "$scratch")
sed 's|source: /run/predict-owner-proxy|source: ./proxy|' deploy/compose.yml > "$scratch/compose.yml"
sed 's|./state:/predict/.local:ro|./state:/predict/.local|' "$scratch/compose.yml" > "$scratch/compose-legacy.yml"
manifest=compose.yml
mkdir -p "$scratch"/{state,socket,provider-secrets,archive,owner-auth,proxy}
# The outer scratch directory is private to the runner. Give the container
# write access and inherit the runner group only on the disposable socket.
chmod 2777 "$scratch/proxy"
printf '%s\n' 'fixture $2b$04$kZ3fvh2LgfFS1Vfowc4YCOC6caYRg/Djrgivlv3MjD7Qo7ghWiBzq' > "$scratch/owner-auth/predict-auth"
chmod 0444 "$scratch/owner-auth/predict-auth"
printf '%s\n' 'machine 127.0.0.1 login fixture password predict-compose-fixture' > "$scratch/owner.netrc"
chmod 0600 "$scratch/owner.netrc"
cp config/current.example.json "$scratch/state/predict-current-config.json"
openssl rand -hex 32 > "$scratch/postgres-bootstrap"
chmod 0777 "$scratch/state" "$scratch/socket"
chmod 0644 "$scratch/state/predict-current-config.json"
export PREDICT_ODDS_ARCHIVE_MOUNT="$scratch/archive" PREDICT_ODDS_ARCHIVE_ID=predict-smoke
printf '%s\n' "$PREDICT_ODDS_ARCHIVE_ID" > "$scratch/archive/.predict-archive-id"
chmod 0777 "$scratch/archive"
chmod 0644 "$scratch/archive/.predict-archive-id"

compose() {
    docker compose --env-file /dev/null -f "$scratch/$manifest" -f "$scratch/proxy.yml" \
        -p "$project" --profile collection --profile archive "$@"
}

request() {
    curl --netrc-file "$scratch/owner.netrc" "$@"
}

ledger_write_access() {
    compose exec -T "$1" python -c '
import errno
import os
import sys
from pathlib import Path

ledger = Path("/predict/.local/predict-odds/sportsgameodds-ledger.sqlite3")
assert ledger.stat().st_size
try:
    fd = os.open(ledger, os.O_WRONLY)
except OSError as exc:
    assert sys.argv[1] == "denied" and exc.errno == errno.EROFS, exc
else:
    os.close(fd)
    assert sys.argv[1] == "allowed", "The web process could open the paid ledger for writing"
' "$2"
}

assert_retained_ledger() {
    compose exec -T collector python - <<'PY'
from pathlib import Path
from app.collection.sportsgameodds_ledger import ObjectLedger

ledger = ObjectLedger(Path("/predict/.local/predict-odds/sportsgameodds-ledger.sqlite3"))
state = ledger.status("fixture:existing")
assert (state["charged"], state["held"], state["interrupted"]) == (2, 3, 0), state
PY
}

cleanup() {
    local status=$?
    if (( status != 0 )); then compose logs --tail 50 >&2 || true; fi
    compose down --volumes >&2 || true
    docker image rm "$project:web-update" >/dev/null 2>&1 || true
    # UID 10001 owns the worker-created state directories on the Linux runner.
    rm -rf -- "$scratch" 2>/dev/null || sudo rm -rf -- "$scratch"
    exit "$status"
}
trap cleanup EXIT

compose up -d --wait db
compose run --rm --no-deps -T web python -m app.storage migrate
# The data service must start and report readiness before the first web process.
compose up -d --no-deps --wait --wait-timeout 180 collector
compose up -d --no-deps --wait --wait-timeout 180 archive
compose stop collector
compose run --rm --no-deps -T collector python - <<'PY'
from datetime import datetime, timezone
from pathlib import Path
from psycopg.types.json import Jsonb
from app.collection.sportsgameodds_ledger import ObjectLedger
from app.storage.store import connect

path = Path("/predict/.local/predict-odds/sportsgameodds-ledger.sqlite3")
path.parent.mkdir(mode=0o700, exist_ok=True)
ledger = ObjectLedger(path)
at = datetime.now(timezone.utc)
ledger.create_window("fixture:existing", limit=100, initial_used=0, reserve=10, requests_per_minute=10)
ledger.reserve("fixture:existing", "paid-receipt", objects=2, now=at)
ledger.resolve("paid-receipt", charged=2, evidence="fixture receipt", now=at)
ledger.reserve("fixture:existing", "unresolved-hold", objects=3, now=at)
with connect() as db:
    db.execute("UPDATE public.data_runtime SET paused_sources=%s WHERE singleton", (Jsonb(["sportsgameodds"]),))
PY
compose up -d --no-deps --force-recreate --wait --wait-timeout 180 collector
before=$(compose exec -T collector python -c '
from app.collection.runtime_status import RuntimeState

runtime = RuntimeState().read()
assert runtime["healthy"] and runtime["service_state"] == "running" and not runtime["active"]
print(runtime["runtime_id"])
')
# Demonstrate the former permission without changing an accounting byte.
manifest=compose-legacy.yml
compose up -d --no-deps --wait --wait-timeout 180 web
ledger_write_access web allowed
manifest=compose.yml
compose up -d --no-deps --wait --wait-timeout 180 web
compose up -d --no-deps replay_proxy
for _ in {1..25}; do
    if request -fsS "$web/" >/dev/null 2>&1; then break; fi
    sleep 0.2
done
ledger_write_access web denied
ledger_write_access collector allowed
# Exercise libc-dependent behavior inside the actual runtime, including
# wrong-password rejection and resuming a directory across multiple pages.
compose exec -T web python - <<'PYTHON'
from pathlib import Path
from tempfile import TemporaryDirectory
from app.dashboard.owner_session import bcrypt_matches
from app.storage.odds_archive_discovery import read_page

stored = Path("/run/predict-owner-auth/predict-auth").read_bytes().split()[1]
assert bcrypt_matches(b"predict-compose-fixture", stored)
assert not bcrypt_matches(b"incorrect", stored)
with TemporaryDirectory() as directory:
    names = [f"receipt-{i}-é" for i in range(120)]
    for name in names:
        (Path(directory) / name).touch()
    offset, identity, seen = 0, None, []
    for count in range(len(names) + 2):
        page, offset, identity, end = read_page(directory, offset, identity)
        seen.extend(page)
        if end:
            break
    assert end and count > 1 and sorted(seen) == sorted(names)
PYTHON
first=$(request -fsS "$web/api/admin/status" | jq -er 'select(.dispatch_enabled == false and .data_runtime.healthy) | .runtime_id')
[[ "$before" == "$first" ]]
[[ $(request -s -o /dev/null -w '%{http_code}' "$web/") == 200 ]]
request -fsS "$web/" > "$scratch/dashboard.html"
grep -q '/view/current/dashboard.js' "$scratch/dashboard.html"
request -fsS "$web/experiments" > "$scratch/experiments.html"
grep -q '/view/current/experiment-workspace.js' "$scratch/experiments.html"
for path in /scanner /arbs /my-bets /trading-fees; do
    [[ $(request -s -o /dev/null -w '%{http_code}' "$web$path") == 410 ]]
done
for asset in scanner.js pregame-explanation.js pregame-ranking.js research-ledger.js research-results.js; do
    [[ $(request -s -o /dev/null -w '%{http_code}' "$web/view/current/$asset") == 404 ]]
done
[[ $(request -s -o /dev/null -w '%{http_code}' "$web/api/scanner/summaries") == 404 ]]
request -fsS "$web/api/research/catalog" > "$scratch/research-catalog.json"
jq -e '.schema == "predict-research-catalog-1" and .provider_requests == 0 and .scheduled_calculations == 0' "$scratch/research-catalog.json" >/dev/null
catalog_token=$(jq -er '.token' "$scratch/research-catalog.json")
request -fsS -X DELETE -H "Origin: $web" -H 'Content-Type: application/json' "$web/api/research/read?token=$catalog_token" >/dev/null
compose exec -T web python -c '
from app.storage.store import connect

with connect() as db:
    assert db.execute(
        "SELECT 1 FROM pg_stat_activity WHERE application_name=%s",
        ("predict-paper-result-grader",),
    ).fetchone()
'
data_containers=$(compose ps --status running --quiet db collector archive | sort)
[[ $(wc -l <<< "$data_containers") -eq 3 ]]
web_container=$(compose ps --status running --quiet web)
docker build -t "$project:web-update" - <<DOCKERFILE
FROM ${PREDICT_WEB_IMAGE:-${PREDICT_IMAGE:?Set the tested web image}}
LABEL dev.dock108.predict.smoke-update=true
DOCKERFILE
PREDICT_WEB_IMAGE="$project:web-update" compose up -d --no-deps --wait web
[[ $(compose ps --status running --quiet web) != "$web_container" ]]
[[ $(compose ps --status running --quiet db collector archive | sort) == "$data_containers" ]]
after=$(request -fsS "$web/api/admin/status" | jq -er '.runtime_id')
[[ "$before" == "$after" ]]
compose exec -T web python - <<'PY'
from base64 import b64encode
import socket

with socket.socket(socket.AF_UNIX) as connection:
    connection.settimeout(5)
    connection.connect("/run/predict-owner-proxy/web.sock")
    auth = b64encode(b"fixture:predict-compose-fixture")
    connection.sendall(b"GET / HTTP/1.1\r\nHost: unrelated.invalid\r\nAuthorization: Basic " + auth + b"\r\n\r\n")
    with connection.makefile("rb") as response:
        assert response.readline().startswith(b"HTTP/1.1 403"), "Foreign Host reached the owner workspace"
PY
ledger_write_access web denied

# Stop travels through the ordinary web endpoint to the collector. Both the
# SQL controls and independently stored ledger must remain after a restart.
request -fsS -X POST -H "Origin: $web" -H 'Content-Type: application/json' \
    --data '{"action":"stop"}' "$web/api/admin/current" |
    jq -e '.data_runtime.global_stopped' >/dev/null
compose up -d --no-deps --force-recreate --wait --wait-timeout 180 collector
manifest=compose-legacy.yml
compose up -d --no-deps --wait --wait-timeout 180 web
ledger_write_access web allowed
request -fsS "$web/api/admin/status" |
    jq -e '.data_runtime.global_stopped and (.data_runtime.paused_sources == ["sportsgameodds"])' >/dev/null
assert_retained_ledger
echo 'State mount upgrade, web replacement, collector restart, and rollback preserved the Stop, pause, and ledger.'

# Qualify the split socket against the same volume and preserved controls.
manifest=compose.yml
db_psql() {
    compose exec -T db psql -X -v ON_ERROR_STOP=1 \
        -h /run/predict-postgres -p 55432 -U prediction_arb -d prediction_arb "$@"
}
bootstrap() {
    compose run --rm --no-deps -T --user 0:0 \
        -e PREDICT_DB_ROLE=prediction_arb web python -m app.storage "$@"
}
migrator() {
    compose run --rm --no-deps -T \
        -e PREDICT_DB_ROLE=predict_migrator \
        -e PREDICT_DB_PASSWORD_FILE=/run/predict-migrator \
        --volume "$scratch/postgres-migrator:/run/predict-migrator:ro" \
        web "$@"
}
verify_login() {
    "$@" python -c '
import os
from app.storage.store import connect

with connect() as db:
    expected = os.environ["PREDICT_DB_ROLE"]
    row = db.execute("SELECT session_user,current_user,rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()
    assert row == dict(session_user=expected,current_user=expected,rolsuper=False), row
    print("Verified restricted", expected)
'
}
split_socket() {
    compose cp deploy/postgres-split-hba.conf db:/var/lib/postgresql/data/pg_hba.conf
    compose cp deploy/postgres-split-ident.conf db:/var/lib/postgresql/data/pg_ident.conf
    compose exec -T db chown postgres:postgres /var/lib/postgresql/data/pg_hba.conf /var/lib/postgresql/data/pg_ident.conf
    [[ $(db_psql -Atqc 'SELECT count(*) FROM pg_hba_file_rules WHERE error IS NOT NULL') == 0 ]]
    [[ $(db_psql -Atqc 'SELECT count(*) FROM pg_ident_file_mappings WHERE error IS NOT NULL') == 0 ]]
    db_psql -Atqc 'SELECT pg_reload_conf()'
    export PREDICT_WEB_DB_ROLE=predict_web PREDICT_WEB_DB_SECRET="$scratch/postgres-web"
    export PREDICT_COLLECTOR_DB_ROLE=predict_collector PREDICT_COLLECTOR_DB_SECRET="$scratch/postgres-collector"
    export PREDICT_ARCHIVE_DB_ROLE=predict_archive PREDICT_ARCHIVE_DB_SECRET="$scratch/postgres-archive"
}
stage_receipt() {
    compose exec -T collector python - "$1" <<'PY'
from datetime import datetime, timezone
import sys
from app.storage.odds_archive import observation, record
from app.storage.store import connect

revision = sys.argv[1]
now = datetime.now(timezone.utc).isoformat()
identity = ['fixture-winner', 'away', 'asks']
receipt = observation('kalshi', 'top', identity, 'role-fixture', now, now, [revision],
                      [*identity, revision, 'usd_per_contract', '1500', 'contracts', 'available'])
with connect() as db:
    record(db, 'kalshi', [receipt])
PY
}
manifest_sql='SELECT version,sha256 FROM public.schema_migration ORDER BY version'
compose stop web collector archive
db_container=$(compose ps --quiet db)
ledger=$(db_psql -Atqc "$manifest_sql")
compose exec -T db pg_dump -h /run/predict-postgres -p 55432 \
    -U prediction_arb -d prediction_arb -Fc -Z1 > "$scratch/pre-split.dump"
db_psql -qc 'CREATE DATABASE prediction_arb_recovery'
compose exec -T -e 'PGOPTIONS=-c session_replication_role=replica' db pg_restore \
    -h /run/predict-postgres -p 55432 \
    -U prediction_arb -d prediction_arb_recovery --exit-on-error < "$scratch/pre-split.dump"
[[ $(db_psql -d prediction_arb_recovery -Atqc "$manifest_sql") == "$ledger" ]]
db_psql -qc 'DROP DATABASE prediction_arb_recovery'
db_psql -qc 'CREATE EXTENSION IF NOT EXISTS pgstattuple'
bootstrap roles-enable

# Provision through the trusted database socket. Application containers with
# dropped capabilities cannot traverse the Linux runner's private scratch root.
(
    umask 077
    printf '%s\n' "SET log_statement='none'; SET password_encryption='scram-sha-256'; BEGIN;"
    for role in web collector archive migrator; do
        credential=$(openssl rand -hex 32)
        printf '%s\n' "$credential" > "$scratch/postgres-$role"
        printf "ALTER ROLE predict_%s PASSWORD '%s';\n" "$role" "$credential"
    done
    printf '%s\n' 'COMMIT;'
) | db_psql -q
# This disposable helper changes the four generated fixture files only.
docker run --rm --user 0:0 --volume "$scratch:$scratch" --entrypoint /bin/sh \
    "${PREDICT_WEB_IMAGE:-${PREDICT_IMAGE:?Set the tested web image}}" -ec '
        for role in web collector archive migrator; do
            file="$1/postgres-$role"
            chown 10001:10001 "$file"
            chmod 0400 "$file"
            test "$(stat -c "%u:%a" "$file")" = 10001:400
        done
    ' sh "$scratch"

compose exec -T db sh -ec 'cp "$PGDATA/pg_hba.conf" /tmp/pg_hba.legacy; cp "$PGDATA/pg_ident.conf" /tmp/pg_ident.legacy'
split_socket
profile=$(compose config --format json | docker run --rm -i --user 0:0 \
    --volume "$scratch:$scratch:ro" --entrypoint /predict/.venv/bin/python \
    "${PREDICT_WEB_IMAGE:-${PREDICT_IMAGE:?Set the tested web image}}" /predict/deploy/managed/managed-config.py database-profile /dev/stdin "$scratch")
[[ $profile == split ]]
for role in web collector archive; do
    compose run --rm --no-deps -T "$role" python -m app.storage verify-role |
        jq -e --arg role "predict_$role" '.role == $role' >/dev/null
done
[[ $(migrator python -m app.storage migration-status) == 0 ]]
verify_login migrator
migrator python -m app.storage maintain | jq -e 'has("after_bytes") and has("rewrites")' >/dev/null
compose up -d --no-deps --force-recreate --wait --wait-timeout 180 web collector archive
for role in web collector archive; do
    compose exec -T "$role" python -m app.storage verify-role |
        jq -e --arg role "predict_$role" '.role == $role' >/dev/null
    verify_login compose exec -T "$role"
    compose exec -T "$role" test ! -e /run/predict-migrator
done
[[ $(db_psql -Atqc "SELECT count(DISTINCT application_name) FROM pg_stat_activity
    WHERE usename='predict_collector' AND application_name IN
    ('predict-paper-dashboard-dispatch','predict-paper-result-grader')") == 2 ]]
assert_retained_ledger
compose stop archive
stage_receipt 0.51
compose run --rm --no-deps -T archive python -m app.storage.odds_archive_export --flush |
    jq -e '.staged_bytes == 0 and any(.feeds[]; .feed == "kalshi" and .verified == 1)' >/dev/null
stage_receipt 0.52
staged=$(db_psql -Atqc "SELECT encode(id,'hex') FROM public.odds_archive_stage")
[[ -n $staged ]]

campaign=$(compose exec -T web python - <<'PY'
from datetime import datetime
from app.research.paper_campaigns import EASTERN, create_live
from app.storage.store import connect

day = datetime.now(EASTERN).date().isoformat()
with connect() as db:
    print(create_live(db, dict(name='After role cutover', start_date=day, end_date=day))['id'])
PY
)
request -fsS "$web/api/research/workspace/paper-trades?campaign=$campaign" |
    jq -e --arg campaign "$campaign" '.campaign.id == $campaign' >/dev/null
request -fsS "$web/api/admin/status" |
    jq -e '.data_runtime.global_stopped and (.data_runtime.paused_sources == ["sportsgameodds"])' >/dev/null

compose stop web collector archive
bootstrap roles-rollback
compose exec -T db sh -ec 'cat /tmp/pg_hba.legacy > "$PGDATA/pg_hba.conf"; cat /tmp/pg_ident.legacy > "$PGDATA/pg_ident.conf"'
db_psql -Atqc 'SELECT pg_reload_conf()'
unset PREDICT_WEB_DB_ROLE PREDICT_WEB_DB_SECRET PREDICT_COLLECTOR_DB_ROLE PREDICT_COLLECTOR_DB_SECRET \
    PREDICT_ARCHIVE_DB_ROLE PREDICT_ARCHIVE_DB_SECRET
compose up -d --no-deps --force-recreate --wait --wait-timeout 180 web collector archive
[[ $(compose ps --quiet db) == "$db_container" ]]
[[ $(db_psql -Atqc "$manifest_sql") == "$ledger" ]]
[[ $(db_psql -Atqc "SELECT encode(id,'hex') FROM public.odds_archive_stage") == "$staged" ]]
request -fsS "$web/api/research/workspace/paper-trades?campaign=$campaign" |
    jq -e --arg campaign "$campaign" '.campaign.id == $campaign' >/dev/null
request -fsS "$web/api/admin/status" |
    jq -e '.data_runtime.global_stopped and (.data_runtime.paused_sources == ["sportsgameodds"])' >/dev/null
assert_retained_ledger
echo 'Verified split socket logins, recoverable backup, migrator maintenance, and same-volume rollback with the new campaign.'

# Re-enable the exact same volume and credentials after the real rollback.
# SCRAM authentication alone cannot establish the migrator's ledger privileges.
compose stop web collector archive
bootstrap roles-enable
split_socket
[[ $(migrator python -m app.storage migration-status) == 0 ]]
migrator python -m app.storage maintain | jq -e 'has("after_bytes") and has("rewrites")' >/dev/null
[[ $(compose ps --quiet db) == "$db_container" ]]
[[ $(db_psql -Atqc "$manifest_sql") == "$ledger" ]]
[[ $(db_psql -Atqc "SELECT encode(id,'hex') FROM public.odds_archive_stage") == "$staged" ]]
echo 'Verified split reactivation, restricted migration status and maintenance on the same volume.'

compose stop web collector archive replay_proxy
"$replay_python" -m tests.system_replay.compose --report-dir "$report_root/system"
