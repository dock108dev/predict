#!/usr/bin/env bash
set -euo pipefail

# Stage only the Compose manifest and a disabled source policy. The disposable
# test has its own PostgreSQL volume and no credentials or production state.
scratch=$(mktemp -d)
project="predict-smoke-$$"
web_port=${PREDICT_SMOKE_WEB_PORT:-8784}
web=http://127.0.0.1:$web_port
sed "s/127\.0\.0\.1:8784:8784/127.0.0.1:$web_port:8784/" deploy/compose.yml > "$scratch/compose.yml"
sed 's|./state:/predict/.local:ro|./state:/predict/.local|' "$scratch/compose.yml" > "$scratch/compose-legacy.yml"
manifest=compose.yml
mkdir -p "$scratch"/{state,socket,provider-secrets,archive}
cp config/current.example.json "$scratch/state/predict-current-config.json"
openssl rand -hex 32 > "$scratch/postgres-bootstrap"
chmod 0777 "$scratch/state" "$scratch/socket"
chmod 0644 "$scratch/state/predict-current-config.json"
export PREDICT_ODDS_ARCHIVE_MOUNT="$scratch/archive" PREDICT_ODDS_ARCHIVE_ID=predict-smoke
printf '%s\n' "$PREDICT_ODDS_ARCHIVE_ID" > "$scratch/archive/.predict-archive-id"
chmod 0755 "$scratch/archive"
chmod 0644 "$scratch/archive/.predict-archive-id"

compose() {
    docker compose --env-file /dev/null -f "$scratch/$manifest" -p "$project" --profile collection --profile archive "$@"
}

request() {
    curl -H 'Host: 127.0.0.1:8784' "$@"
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

cleanup() {
    status=$?
    if (( status != 0 )); then compose logs --tail 50 >&2 || true; fi
    compose down --volumes >&2 || true
    docker image rm "$project:web-update" >/dev/null 2>&1 || true
    # UID 10001 owns the worker-created state directories on the Linux runner.
    rm -rf -- "$scratch" 2>/dev/null || sudo rm -rf -- "$scratch"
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
ledger_write_access web denied
ledger_write_access collector allowed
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
request -fsS -X DELETE -H 'Origin: http://127.0.0.1:8784' -H 'Content-Type: application/json' "$web/api/research/read?token=$catalog_token" >/dev/null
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
[[ $(curl -s -o /dev/null -w '%{http_code}' -H 'Host: unrelated.invalid' "$web/") == 403 ]]
ledger_write_access web denied

# Stop travels through the ordinary web endpoint to the collector. Both the
# SQL controls and independently stored ledger must remain after a restart.
request -fsS -X POST -H 'Origin: http://127.0.0.1:8784' -H 'Content-Type: application/json' \
    --data '{"action":"stop"}' "$web/api/admin/current" |
    jq -e '.data_runtime.global_stopped' >/dev/null
compose up -d --no-deps --force-recreate --wait --wait-timeout 180 collector
manifest=compose-legacy.yml
compose up -d --no-deps --wait --wait-timeout 180 web
ledger_write_access web allowed
request -fsS "$web/api/admin/status" |
    jq -e '.data_runtime.global_stopped and (.data_runtime.paused_sources == ["sportsgameodds"])' >/dev/null
compose exec -T collector python - <<'PY'
from pathlib import Path
from app.collection.sportsgameodds_ledger import ObjectLedger

ledger = ObjectLedger(Path("/predict/.local/predict-odds/sportsgameodds-ledger.sqlite3"))
state = ledger.status("fixture:existing")
assert (state["charged"], state["held"], state["interrupted"]) == (2, 3, 0), state
PY
echo 'State mount upgrade, web replacement, collector restart, and rollback preserved the Stop, pause, and ledger.'
