#!/usr/bin/env bash
# Invoked by the restricted SSH key. Accept only tested Predict image digests.
set -euo pipefail
umask 077

roles=(web collector archive)
RELEASE_PROTOCOL_VERSION=2
DATABASE_TRANSITION_VERSION=1
COLLECTION_CONTINUITY_VERSION=1
COLLECTOR_DRAIN_VERSION=1
keys=(PREDICT_WEB_IMAGE PREDICT_COLLECTOR_IMAGE PREDICT_ARCHIVE_IMAGE)
digest_pattern='^ghcr\.io/dock108dev/predict@sha256:[a-f0-9]{64}$'
inputs_pattern='^[a-f0-9]{64}$'
CADDY_DIRECTORY=/etc/caddy

compose() {
    PREDICT_WEB_IMAGE="${images[0]}" PREDICT_COLLECTOR_IMAGE="${images[1]}" PREDICT_ARCHIVE_IMAGE="${images[2]}" \
        docker compose --env-file "$compose_env" --env-file "$roles_env" --project-directory "$release_root" \
        -f "$compose_file" --profile collection --profile archive "$@"
}

prepare_managed() {
    local container name failed=0
    container=$(docker create --network none --read-only --cap-drop ALL \
        --security-opt no-new-privileges --entrypoint /bin/true "${images[0]}") || return 1
    for name in compose.yml predict.Caddyfile release.sh managed-config.py image-cleanup.py; do
        docker cp "$container:/predict/deploy/managed/$name" "$staging/$name" || failed=1
    done
    docker rm "$container" >/dev/null || return 1
    (( failed == 0 )) || return 1
    python3 -I "$staging/managed-config.py" bundle "$staging" || return 1
    bash -n "$staging/release.sh" || return 1
    grep -Fxq "RELEASE_PROTOCOL_VERSION=$RELEASE_PROTOCOL_VERSION" "$staging/release.sh" || return 1
    grep -Fxq "DATABASE_TRANSITION_VERSION=$DATABASE_TRANSITION_VERSION" "$staging/release.sh" || return 1
    compose config --format json > "$staging/previous-compose.json" || return 1
    compose_file="$staging/compose.yml" compose config --format json > "$staging/candidate-compose.json" || return 1
    python3 -I "$staging/managed-config.py" prepare "$CADDY_DIRECTORY/Caddyfile" "$staging/candidate-compose.json" \
        "$staging/previous-compose.json" "$release_root" > "$staging/db-images" || return 1
    read -r previous_db candidate_db compose_scope profile < "$staging/db-images" || return 1
    [[ -n $previous_db && -n $candidate_db && ( $compose_scope == web || $compose_scope == shared ) ]] || return 1
    [[ $profile == legacy || $profile == split ]] || return 1
    caddy validate --config "$staging/Caddyfile" --adapter caddyfile || return 1
}

install_managed() {
    python3 -I "$staging/managed-config.py" install "$staging" "$release_root" "$CADDY_DIRECTORY"
}

queue_offsite_upload() {
    if ! systemctl --quiet is-enabled predict-r2-upload.timer; then return 0; fi
    local container result=0
    mkdir "$staging/offsite" || return 1
    container=$(docker create --network none --read-only --cap-drop ALL \
        --security-opt no-new-privileges --entrypoint /bin/true "${images[0]}") || return 1
    docker cp "$container:/predict/deploy/offsite/." "$staging/offsite/" || result=1
    docker rm "$container" >/dev/null || result=1
    (( result == 0 )) || return 1
    bash "$staging/offsite/install.sh" --refresh
}

cleanup_images() {
    python3 -I "$staging/image-cleanup.py" --root "$release_root" --apply
}

publish_migration_backup() {
    local partial backup
    partial=$(mktemp backups/.before-migration.partial.XXXXXXXX) || return 1
    backup="backups/before-migration.${partial##*.}.dump"
    if ! compose exec -T db timeout 1800 pg_dump --lock-wait-timeout=5s -h /run/predict-postgres -U prediction_arb -p 55432 -Fc --compress=zstd:1 -d prediction_arb > "$partial" ||
        [[ ! -s $partial ]] || ! compose exec -T db timeout 1800 pg_restore --file=/dev/null < "$partial"; then
        rm -f -- "$partial"
        return 1
    fi
    python3 -I - "$partial" "$backup" <<'PY'
import os
import sys

partial, backup = sys.argv[1:]
with open(partial, "rb") as file:
    os.fsync(file.fileno())
os.link(partial, backup)
os.unlink(partial)
directory = os.open(os.path.dirname(backup), os.O_RDONLY | os.O_DIRECTORY)
try:
    os.fsync(directory)
finally:
    os.close(directory)
PY
}

verify_health() {
    local service container health
    for service in "$@"; do
        unhealthy_service=$service
        container=$(compose ps --all --quiet "$service") || return 1
        if [[ -z $container || $container == *$'\n'* ]]; then
            unhealthy_service=$service
            return 1
        fi
        health=$(docker inspect --format '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{else}}missing{{end}}' "$container") || return 1
        if [[ $health != 'running healthy' ]]; then
            unhealthy_service=$service
            return 1
        fi
    done
}

verify_database() {
    local ref=$1 container expected running cluster
    container=$(compose ps --all --quiet db) || return 1
    [[ -n $container && $container != *$'\n'* ]] || return 1
    expected=$(docker image inspect --format '{{.Id}}' "$ref") || return 1
    running=$(docker inspect --format '{{.Image}}' "$container") || return 1
    if [[ ! $expected =~ ^sha256:[a-f0-9]{64}$ || $running != "$expected" ]]; then
        echo 'Running PostgreSQL image differs from the pinned reference.' >&2
        return 1
    fi
    if (( db_changed )); then
        cluster=$(compose exec -T db psql -X -h /run/predict-postgres -p 55432 -U prediction_arb \
            -d prediction_arb -Atqc 'SELECT system_identifier FROM pg_control_system()') || return 1
        if [[ ! $cluster =~ ^[0-9]+$ || ( -n $prior_cluster && $cluster != "$prior_cluster" ) ]]; then
            echo 'PostgreSQL cluster identity did not match the prior installation.' >&2
            return 1
        fi
        prior_cluster=$cluster
    fi
    printf 'PREDICT_DATABASE_VERIFIED %s %s\n' "$ref" "$running"
}

image_label() {
    docker image inspect --format '{{index .Config.Labels "dev.dock108.predict.role"}} {{index .Config.Labels "dev.dock108.predict.inputs"}}' "$1"
}

current_main() {
    # The repository token stays on stdin and the HTTPS response must name the
    # exact branch and a commit. Redirects and cached conditional reads are unused.
    printf 'Authorization: Bearer %s\n' "$1" |
        curl -q --silent --fail --max-time 10 --header @- \
            --header 'Accept: application/vnd.github+json' \
            --header 'Cache-Control: no-cache' \
            https://api.github.com/repos/dock108dev/predict/git/ref/heads/main |
        python3 -I -c '
import json, re, sys
try:
    result = json.load(sys.stdin)
    commit = result["object"]
    assert result["ref"] == "refs/heads/main" and commit["type"] == "commit"
    assert re.fullmatch(r"[a-f0-9]{40}", commit["sha"])
except (ValueError, KeyError, AttributeError, TypeError, AssertionError):
    sys.exit(1)
print(commit["sha"])
'
}

require_current_main() {
    local tip
    if ! tip=$(current_main "$registry_token"); then
        echo 'Production main freshness could not be verified; current services unchanged.' >&2
        return 1
    fi
    if [[ $tip != "$candidate_sha" ]]; then
        printf 'PREDICT_RELEASE_SUPERSEDED %s\n' "$candidate_sha"
        return 2
    fi
}

read_installed() {
    local index line image
    if [[ -f current-images.env ]]; then
        for index in 0 1 2; do
            IFS= read -r line || return 1
            [[ $line == "${keys[$index]}="* ]] || return 1
            image=${line#*=}
            [[ $image =~ $digest_pattern ]] || return 1
            previous[$index]=$image
        done < current-images.env
    elif [[ -f current-image ]]; then
        IFS= read -r image < current-image
        [[ $image =~ $digest_pattern ]] || return 1
        previous=("$image" "$image" "$image")
    fi
}

write_images() {
    local file=$1 index
    shift
    for index in 0 1 2; do
        printf '%s=%s\n' "${keys[$index]}" "$1"
        shift
    done > "$file.tmp"
    mv "$file.tmp" "$file"
}

recovery_capacity() {
    local size free database_free
    size=$(compose exec -T db psql -XAtq -h /run/predict-postgres -p 55432 -U prediction_arb -d prediction_arb \
        -c "SELECT pg_database_size(current_database())") || return 1
    free=$(df -Pk backups | awk 'END { print $4 }') || return 1
    database_free=$(compose exec -T db df -Pk /var/lib/postgresql/data | awk 'END { print $4 }') || return 1
    [[ $size =~ ^[1-9][0-9]*$ && $free =~ ^[0-9]+$ && $database_free =~ ^[0-9]+$ ]] &&
        (( free * 1024 > 2 * size && database_free * 1024 > 2 * size ))
}

safe_to_resume() {
    [[ -n $checked ]] || return 0
    if (( drained )); then
        # Web can be stopped during backup and recovery. Check paid work
        # independently of the owner socket before migrating or resuming.
        verify_stopped_collector verify-provider
    else
        [[ ! -f collection-enabled ]] && collector_idle
    fi
}

migration_count() {
    compose run --rm --no-deps -T web python -m app.storage migration-status
}

migrate_database() {
    if (( split_roles )); then
        local secret="$release_root/postgres-migrator"
        if [[ ! -f $secret || -L $secret ]] || [[ $(stat -c '%a:%u' "$secret") != '400:10001' ]]; then
            echo 'A private migration credential must be prepared before schema maintenance.' >&2
            return 1
        fi
        compose run --rm --no-deps -T \
            -e PREDICT_DB_ROLE=predict_migrator -e PREDICT_DB_PASSWORD= \
            -e PREDICT_DB_PASSWORD_FILE=/run/predict-migrator \
            --volume "$secret:/run/predict-migrator:ro" web python -m app.storage migrate
    else
        compose run --rm --no-deps -T web python -m app.storage migrate
    fi
}

verify_socket_roles() {
    local role
    for role in "${roles[@]}"; do
        [[ $role != archive || -f archive.env ]] || continue
        compose run --rm --no-deps -T "$role" python -m app.storage verify-role || return 1
    done
}

collector_identity() {
    local container expected observed
    container=$(compose ps --all --quiet collector) || return 1
    [[ -n $container && $container != *$'\n'* ]] || return 1
    expected=$(docker image inspect --format '{{.Id}}' "${1:-${previous[1]}}") || return 1
    [[ $expected =~ ^sha256:[a-f0-9]{64}$ ]] || return 1
    observed=$(docker inspect --format '{{.Image}} {{.State.Status}} {{.State.StartedAt}}' "$container") || return 1
    [[ $observed == "$expected running "?* ]] || return 1
    printf '%s %s\n' "$container" "$observed"
}

# The predecessor cannot fence new work atomically. Recheck open claims and
# commands just before shutdown, even when maintenance was approved earlier.
collector_idle() {
    local idle
    idle=$(compose exec -T db psql -qXAt -v ON_ERROR_STOP=1 -h /run/predict-postgres -p 55432 -U prediction_arb -d prediction_arb -c "
SET statement_timeout='3s';
SELECT NOT EXISTS (SELECT FROM public.availability_observation o JOIN public.availability_run r ON r.id=o.run_id
    WHERE r.stopped_at IS NULL AND o.disposition IN ('pending','checking'))
AND NOT EXISTS (SELECT FROM public.verified_paper_attempt p JOIN public.availability_run r ON r.id=p.run_id
    WHERE r.stopped_at IS NULL AND p.status IN ('waiting','checking'))
AND NOT EXISTS (SELECT FROM public.data_runtime_command WHERE state='pending')
AND NOT EXISTS (SELECT FROM public.execution_configuration WHERE state <> 'disarmed')
AND NOT EXISTS (SELECT FROM public.execution_order_intent WHERE state IN ('queued','open','partially_filled','needs_reconciliation'));
") || return 1
    [[ $idle == t ]]
}

# Read authority from PostgreSQL independently of Docker health. A stopped
# owner is only clean after both its terminal write and lock release.
collector_state() {
    local state
    state=$(compose exec -T db psql -qXAt -v ON_ERROR_STOP=1 -h /run/predict-postgres -p 55432 -U prediction_arb -d prediction_arb -c "
SET statement_timeout='3s';
WITH authority AS (
    SELECT count(*) AS owners FROM pg_locks WHERE locktype='advisory' AND granted
    AND classid=0 AND objid=120013 AND objsubid=1
    AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
)
SELECT runtime_id, encode(sha256(convert_to(jsonb_build_array(global_stopped,paused_sources,config)::text,'UTF8')),'hex'),
    CASE WHEN owners=0 AND state='stopped' AND NOT dispatch THEN 'stopped'
         WHEN owners=1 AND state='running' AND dispatch
              AND heartbeat_at BETWEEN clock_timestamp()-interval '8 seconds' AND clock_timestamp()
              AND heartbeat_at > started_at + interval '1 second' THEN 'running' END,
    EXISTS (SELECT FROM jsonb_array_elements(status#>'{worker_health,feeds}') feed
        WHERE feed->>'owner'='dashboard_collector' AND feed->>'state'='receiving'
        AND (feed->>'last_accepted_at')::timestamptz BETWEEN
            greatest(started_at,clock_timestamp()-interval '60 seconds') AND clock_timestamp())
FROM public.data_runtime, authority WHERE singleton AND NOT global_stopped
AND NOT EXISTS (SELECT FROM public.data_runtime_command WHERE state='pending')
AND NOT EXISTS (SELECT FROM public.execution_configuration WHERE state <> 'disarmed')
AND NOT EXISTS (SELECT FROM public.execution_order_intent WHERE state IN ('queued','open','partially_filled','needs_reconciliation'));
") || return 1
    [[ $state =~ ^[a-f0-9-]{36}\|[a-f0-9]{64}\|(running|stopped)\|[tf]$ ]] || return 1
    printf '%s\n' "$state"
}

drain_command() {
    docker exec "${incumbent%% *}" python -m app.collection.release_drain "$@"
}

collector_authorized() {
    if [[ -e collector-replacement.once || -L collector-replacement.once ]]; then
        python3 -I "$staging/managed-config.py" check-collector-window "$candidate_sha" "$incumbent"
        return
    fi
    cmp -s "$staging/compose.yml" compose.yml &&
        cmp -s "$staging/predict.Caddyfile" "$CADDY_DIRECTORY/predict.Caddyfile" &&
        cmp -s "$staging/release.sh" release.sh || return 1
    drain_capable
}

drain_capable() {
    local protocol snapshot phase
    protocol=$(drain_command probe) && [[ $protocol == predict-drain-v1 ]] || {
        echo 'Collector lacks drain support. Install the first capable image in a one-time maintenance window.' >&2
        return 1
    }
    snapshot=$(collector_state) || return 1
    IFS='|' read -r runtime controls phase receiving <<< "$snapshot"
    [[ $phase == running ]] || return 1
    automatic=1
}

prepare_collector_stop() {
    if (( ! automatic )); then
        collector_idle &&
            python3 -I "$staging/managed-config.py" consume-collector-window "$candidate_sha" "$incumbent"
        return
    fi
    local result snapshot image=${previous[1]}
    if [[ $1 == rollback ]]; then image=${images[1]}; fi
    if [[ $1 == rollout ]]; then
        echo 'PREDICT_COLLECTOR_DRAIN_STARTED'
    fi
    result=$(drain_command drain "$runtime") && [[ $result == ready ]] || return 1
    if ! python3 -I "$staging/managed-config.py" verify-drain ||
        { [[ $1 == rollout ]] && { ! require_current_main || ! verify_health collector; }; } ||
        [[ ! -f collection-enabled || -e collector-replacement.once || -L collector-replacement.once ]] ||
        [[ $(collector_identity "$image") != "$incumbent" ]] || ! collector_idle ||
        ! snapshot=$(collector_state) || [[ $snapshot != "$runtime|$controls|running|"* ]] ||
        ! result=$(drain_command confirm "$runtime") || [[ $result != ready ]]; then
        drain_command cancel || echo 'Collector admission lease will expire automatically.' >&2
        return 1
    fi
}

verify_stopped_collector() {
    local snapshot
    [[ -f collection-enabled && ! -e collector-replacement.once && ! -L collector-replacement.once ]] &&
        snapshot=$(collector_state) && [[ $snapshot == "$runtime|$controls|stopped|"* ]] &&
        collector_idle && python3 -I "$staging/managed-config.py" "${1:-verify-drain}"
}

stop_drained_collector() {
    local id=${incumbent%% *}
    gap_start=$SECONDS
    docker stop --timeout 120 "$id" >/dev/null &&
        [[ $(docker inspect --format '{{.State.Status}} {{.State.ExitCode}}' "$id") == 'exited 0' ]] &&
        verify_stopped_collector
}

verify_replacement() {
    local image=$1 deadline=$((SECONDS + 60)) snapshot next protocol
    while (( SECONDS < deadline )); do
        if snapshot=$(collector_state); then
            next=${snapshot%%|*}
            if [[ $next != "$runtime" && $snapshot == "$next|$controls|running|"* &&
                    ( $receiving == f || $snapshot == *'|t' ) ]]; then
                local identity
                identity=$(collector_identity "$image") && verify_health collector || return 1
                protocol=$(docker exec "${identity%% *}" python -m app.collection.release_drain probe) &&
                    [[ $protocol == predict-drain-v1 ]] || return 1
                echo "Verified new collector owner and retained controls after $((SECONDS - gap_start)) seconds."
                return 0
            fi
        fi
        sleep 2
    done
    echo 'Collector recovery could not be verified.' >&2
    return 1
}

needs_rollout() {
    local index=$1
    if (( host_changed || (index == 0 && web_changed) || pending > 0 || (roles_changed || (index != 0 && archive_changed)) )) \
        || [[ ${images[$index]} != "${previous[$index]}" ]]; then
        return 0
    fi
    local running
    running=$(compose ps --status running --quiet "${roles[$index]}") || return 0
    [[ -z $running ]]
}

rollback() (
    [[ -n ${previous[0]} ]] || return 1
    local candidate=${images[1]} running snapshot
    images=("${previous[@]}")
    compose_file="$release_root/compose.yml"
    local previous_pending
    previous_pending=$(migration_count) || return 1
    [[ $previous_pending == 0 ]] || return 1
    # A candidate can begin taking work before its health check fails.
    # Never let Compose tear down a running replacement without a new drain.
    if (( automatic && candidate_started )); then
        running=$(compose ps --status running --quiet collector) || return 1
        if [[ -n $running ]]; then
            incumbent=$(collector_identity "$candidate") || return 1
            snapshot=$(collector_state) || return 1
            [[ $snapshot == *"|$controls|running|"* ]] || return 1
            runtime=${snapshot%%|*}
            images[1]=$candidate
            prepare_collector_stop rollback && stop_drained_collector || return 1
            images[1]=${previous[1]}
        else
            # A failed Compose start does not prove the old drain is still valid.
            verify_stopped_collector || return 1
        fi
    fi
    compose up -d --no-deps --wait --wait-timeout 180 "$@" || return 1
    if (( automatic && candidate_started )); then
        verify_replacement "${previous[1]}" || return 1
    fi
)

# Databases are replaced only within the pinned major and on the same
# protected volume. Never replay a dump over later writes automatically.
recover_database() (
    local previous_pending
    if (( db_attempted )); then
        # Never tear down a replacement that may already own new work.
        if (( drained )); then
            local running
            running=$(compose ps --status running --quiet collector) || return 1
            [[ -z $running ]] || return 1
        fi
        compose stop web collector archive || return 1
    fi
    images=("${previous[@]}")
    compose_file="$release_root/compose.yml"
    if (( db_attempted )); then
        compose up -d --wait --wait-timeout 180 db || return 1
    fi
    verify_database "$previous_db" || return 1
    previous_pending=$(migration_count) || return 1
    if [[ $previous_pending != 0 ]]; then
        echo 'The previous application cannot use the current schema.' >&2
        return 1
    fi
    if (( split_roles )); then verify_socket_roles || return 1; fi
    safe_to_resume || return 1
    if (( ${#prior_roles[@]} )); then
        compose up -d --no-deps --wait --wait-timeout 180 "${prior_roles[@]}" || return 1
    fi
    verify_health db "${prior_roles[@]}"
)

database_failure() {
    echo "$1" >&2
    if recover_database; then
        echo 'Restored the previous images and verified the database and running services.' >&2
    else
        echo 'Database recovery is unverified. Check the image, schema, services and retained backup before restarting.' >&2
    fi
    return 1
}

failed_release() {
    local reason=$1 role requested
    if (( db_changed )); then
        database_failure "$reason"
        return 1
    fi
    shift
    local restore=()
    # A role can be affected by both its image and host configuration. Restart it
    # once while keeping unrelated services out of a selective rollback.
    for role in db web collector archive; do
        for requested in "$@"; do
            if [[ $role == "$requested" ]]; then restore+=("$role"); break; fi
        done
    done
    echo "$reason" >&2
    if (( ! drained && pending == 0 && ${#restore[@]} > 0 )) && rollback "${restore[@]}"; then
        echo 'Restored the previous images and host Compose for the affected services.' >&2
    else
        echo 'Inspect the affected services and any retained migration backup before recovery.' >&2
    fi
    return 1
}

release() {
    local header=${1:-} checked='' expected='' target='' drained=0
    local registry_user registry_token candidate_sha freshness index extra label pending planned
    local host_changed=0 web_changed=0 compose_scope='' incumbent='' archive_was_running='' collector_was_running='' registry_config staging
    local archive_settings archive_changed=0 archive_rollout=0 unhealthy_service='unknown' fast_release=0
    local split_roles=0 profile roles_settings roles_changed=0 replace_collector=0
    local previous_db candidate_db db_changed=0 db_attempted=0 prior_cluster='' role running
    local automatic=0 candidate_started=0 runtime='' controls='' receiving='' gap_start=-1
    local prior_roles=()
    local services=() previous=('' '' '') images=() inputs=('' '' '') db_flags=(--wait)
    local health_services=(db web)
    local release_root=$PWD compose_file="$PWD/compose.yml"
    local compose_env=/dev/null roles_env=/dev/null
    [[ ! -f archive.env ]] || compose_env=archive.env
    [[ ! -f postgres-roles.env ]] || roles_env=postgres-roles.env

    if [[ -z $header ]]; then IFS= read -r -t 10 header || return 1; fi
    if [[ $header =~ ^predict-checked-v1\ (deploy|upgrade|maintenance)\ ([a-f0-9]{64})\ ([a-f0-9]{64})$ ]]; then
        checked=${BASH_REMATCH[1]}
        expected=${BASH_REMATCH[2]}
        target=${BASH_REMATCH[3]}
        [[ $checked != deploy ]] || fast_release=1
        python3 -I release_state.py check "$expected" || return 1
    elif [[ -e installed-release.json ]]; then
        echo 'Use the checked delivery protocol with a fresh host observation.' >&2
        return 1
    elif [[ $header == predict-images-fast-v2 ]]; then
        fast_release=1
    elif [[ $header != predict-images-v2 ]]; then
        echo 'Release requires the checked SHA and exact role digests (protocol v2).' >&2
        return 1
    fi
    IFS= read -r -t 10 candidate_sha || return 1
    [[ $candidate_sha =~ ^[a-f0-9]{40}$ ]] || return 1
    IFS= read -r -t 10 registry_user || return 1
    [[ $registry_user =~ ^[a-zA-Z0-9][a-zA-Z0-9_-]*$ ]] || return 1
    IFS= read -r -t 10 registry_token || return 1
    [[ $registry_token =~ ^[a-zA-Z0-9_.-]+$ ]] || return 1
    for index in 0 1 2; do
        read -r -t 10 "images[$index]" "inputs[$index]" extra || return 1
        [[ ${images[$index]} =~ $digest_pattern && ${inputs[$index]} =~ $inputs_pattern && -z $extra ]] || return 1
    done
    freshness=0
    require_current_main || freshness=$?
    if (( freshness == 2 )); then return 0; fi
    (( freshness == 0 )) || return 1

    read_installed
    archive_settings=$(sha256sum < "$compose_env")
    if [[ -f applied-archive-env ]]; then
        [[ $archive_settings == $(<applied-archive-env) ]] || archive_changed=1
    elif [[ -f archive.env ]]; then
        archive_changed=1
    fi
    roles_settings=$(sha256sum < "$roles_env")
    if [[ -f applied-postgres-roles-env ]]; then
        [[ $roles_settings == $(<applied-postgres-roles-env) ]] || roles_changed=1
    elif [[ -f postgres-roles.env ]]; then
        roles_changed=1
    fi
    registry_config=$(mktemp -d)
    staging=$(mktemp -d "$release_root/.release.XXXXXXXX")
    trap "rm -rf -- $(printf '%q' "$registry_config") $(printf '%q' "$staging")" EXIT
    printf '%s' "$registry_token" | docker --config "$registry_config" login ghcr.io -u "$registry_user" --password-stdin >/dev/null
    for index in 0 1 2; do
        label="${roles[$index]} ${inputs[$index]}"
        if [[ ${images[$index]} != "${previous[$index]}" ]]; then
            docker --config "$registry_config" pull "${images[$index]}"
        fi
        if [[ $(image_label "${images[$index]}") != "$label" ]]; then
            echo "Image role or inputs do not match ${roles[$index]}." >&2
            return 1
        fi
    done
    rm -rf -- "$registry_config"

    if ! prepare_managed; then
        echo 'Managed host configuration validation failed; no services or installed configuration changed.' >&2
        return 1
    fi
    [[ $profile != split ]] || split_roles=1
    # Compare expanded service definitions only against the last applied file.
    # A web-only edit must not stop a writer or let Compose recreate PostgreSQL.
    if [[ -n ${previous[0]} ]] && ! cmp -s compose.yml applied-compose.yml; then
        host_changed=1
    elif [[ -n ${previous[0]} ]] && ! cmp -s "$staging/compose.yml" applied-compose.yml; then
        if [[ $compose_scope == web ]]; then
            web_changed=1
        else
            host_changed=1
        fi
    fi
    if [[ $candidate_db != "$previous_db" ]]; then
        db_changed=1
        if [[ -z ${previous[0]} ]] || ! cmp -s compose.yml applied-compose.yml; then
            echo 'Reconcile installed images and applied Compose before replacing PostgreSQL.' >&2
            return 1
        fi
        verify_database "$previous_db" || return 1
        docker pull "$candidate_db" || return 1
    fi
    if [[ -n $checked ]]; then
        # Check the image contents before taking a writer down. The candidate
        # has no mounts, credentials or network during this inspection.
        planned=$(docker run --rm --network none --read-only --cap-drop ALL --entrypoint python "${images[0]}" -c '
from pathlib import Path
from hashlib import sha256
for p in sorted(Path("app/storage/migrations").glob("*.sql")):
    print(p.name, sha256(p.read_bytes()).hexdigest())
' | python3 -I release_state.py candidate "$target") || return 1
        if [[ $checked != maintenance ]] && (( db_changed || host_changed || roles_changed || archive_changed )); then
            echo 'Shared host or database changes require a maintenance decision.' >&2
            return 1
        fi
    fi
    if (( fast_release )) || [[ -n $checked ]]; then
        if ! pending=$(migration_count) || [[ ! $pending =~ ^[0-9]+$ ]]; then
            echo 'Fast release could not verify the existing schema; current services unchanged.' >&2
            return 1
        fi
        [[ -z $checked || $pending == "$planned" ]] || return 1
        if (( fast_release && pending > 0 )); then
            echo 'Schema maintenance required; current services unchanged. Use the full maintenance release for backup and migration.' >&2
            return 1
        fi
    fi
    if [[ -n $checked ]]; then python3 -I release_state.py check "$expected" || return 1; fi
    freshness=0
    require_current_main || freshness=$?
    if (( freshness == 2 )); then return 0; fi
    (( freshness == 0 )) || return 1
    if (( fast_release )) && [[ -f collection-enabled ]]; then
        # Only a digest change is eligible. An existing operator decision
        # always takes precedence, even if stale or malformed.
        if [[ -z ${previous[0]} ]] || (( db_changed )) || needs_rollout 1; then
            if [[ -z ${previous[1]} || ${previous[1]} == "${images[1]}" ]] ||
                (( db_changed || host_changed || roles_changed || archive_changed )) ||
                ! incumbent=$(collector_identity) || ! verify_health collector ||
                ! collector_authorized; then
                echo 'Collection continuity unavailable. No services changed. Keep the running owner and review the handoff or maintenance plan.' >&2
                return 1
            fi
            replace_collector=1
        else
            incumbent=$(collector_identity) || return 1
        fi
    elif (( fast_release )); then
        running=$(compose ps --status running --quiet collector) || return 1
        if [[ -n $running ]]; then
            echo 'Collection continuity unavailable. Reconcile running collector with collection-enabled.' >&2
            return 1
        fi
    fi
    if [[ $checked == deploy ]] && needs_rollout 0; then
        collector_idle || { echo 'Writer activity blocks web replacement.' >&2; return 1; }
    fi
    if [[ $checked == maintenance ]] && (( ! pending && ! db_changed && ! host_changed && ! roles_changed )); then
        echo 'No disruptive maintenance required. Dispatch ordinary deploy instead.' >&2
        return 1
    fi
    if [[ $checked == upgrade ]]; then
        if (( pending == 0 )) || ! python3 -I release_state.py authorize "$target"; then
            echo 'Automatic migration requires a current host permit.' >&2
            return 1
        fi
    fi
    if [[ -n $checked && $checked != deploy ]]; then
        # Maintenance authorizes a class of work, never bypasses admission.
        # After the last safe point finish or reconcile, even if main advances.
        if (( pending || db_changed )); then recovery_capacity || return 1; fi
        if [[ -f collection-enabled ]]; then
            [[ ! -e collector-replacement.once && ! -L collector-replacement.once ]] || return 1
            incumbent=$(collector_identity) && verify_health collector || return 1
            drain_capable || return 1
            prepare_collector_stop rollout || return 1
            stop_drained_collector || return 1
            drained=1
            incumbent=''
        else
            collector_idle && require_current_main || return 1
        fi
    fi
    if (( db_changed )); then
        host_changed=1
        if (( drained )); then prior_roles+=(collector); fi
        for role in "${roles[@]}"; do
            running=$(compose ps --status running --quiet "$role") || return 1
            [[ -n $running ]] || continue
            [[ $role != collector || -f collection-enabled ]] || continue
            [[ $role != archive || -f archive.env ]] || continue
            prior_roles+=("$role")
        done
        if ! compose stop web collector archive || ! publish_migration_backup; then
            database_failure 'Could not quiesce writers and validate a PostgreSQL recovery point.'
            return 1
        fi
        db_attempted=1
    fi
    compose_file="$staging/compose.yml"
    if (( db_changed )); then
        db_flags+=(--wait-timeout 180)
    elif (( host_changed )); then
        # Shared Compose changes can replace PostgreSQL. Quiesce its writers first.
        collector_was_running=$(compose ps --status running --quiet collector)
        archive_was_running=$(compose ps --status running --quiet archive)
        [[ -z $collector_was_running ]] || compose stop collector
        [[ -z $archive_was_running ]] || compose stop archive
    elif [[ -n ${previous[0]} ]]; then
        db_flags+=(--no-recreate)
    fi
    if ! compose up -d "${db_flags[@]}" db || ! verify_database "$candidate_db" ||
        ! pending=$(migration_count) || [[ ! $pending =~ ^[0-9]+$ ]]; then
        if (( db_changed )); then
            database_failure 'Candidate database startup, identity or schema verification failed.'
            return 1
        fi
        [[ -z $collector_was_running ]] || compose start collector
        [[ -z $archive_was_running ]] || compose start archive
        return 1
    fi

    if [[ -n $checked && $pending != "$planned" ]]; then
        echo 'Ledger changed after admission. Reconcile writers and schema before retrying.' >&2
        return 1
    fi
    if (( fast_release && pending > 0 )); then
        echo 'Schema changed during fast release. Refusing automatic maintenance.' >&2
        if (( db_changed )); then
            database_failure 'Restoring the prior database pin.'
        elif (( host_changed )); then
            [[ -z $archive_was_running ]] || compose start archive
        fi
        return 1
    fi

    if (( split_roles && (host_changed || archive_changed || roles_changed || ${#previous[0]} == 0) )); then
        if ! verify_socket_roles; then
            echo 'Database role authentication check failed. Inspect the split socket and role files before rollout.' >&2
            if (( db_changed )); then
                database_failure 'The new database failed role verification.'
                return 1
            fi
            resume_previous
            return 1
        fi
    fi

    if (( pending > 0 && ! db_changed )); then
        archive_was_running=${archive_was_running:-$(compose ps --status running --quiet archive)}
        compose stop web collector
        [[ -z $archive_was_running ]] || compose stop archive
        if ! publish_migration_backup; then
            echo 'Could not publish a complete migration backup.' >&2
            resume_previous
            return 1
        fi
    fi
    if [[ -n $checked ]] && (( pending > 0 )); then
        if [[ $(migration_count) != "$planned" ]] || ! safe_to_resume || { [[ $checked == upgrade ]] &&
            { ! python3 -I release_state.py authorize "$target" || ! require_current_main; }; }; then
            echo 'Maintenance inputs changed. No migration attempted.' >&2
            if (( db_changed )); then recover_database; else resume_previous; fi
            return 1
        fi
    fi
    if (( pending > 0 )) && ! migrate_database; then
        if (( db_changed )); then
            database_failure 'Migration failed during database replacement.'
            return 1
        fi
        resume_previous
        return 1
    fi

    if [[ -n $checked ]] && (( pending > 0 )); then
        [[ $(migration_count) == 0 ]] || return 1
        if (( split_roles )); then verify_socket_roles || return 1; fi
    fi
    if [[ -n $checked ]] && (( drained || pending > 0 )); then safe_to_resume || return 1; fi
    if needs_rollout 0; then services+=(web); fi
    if (( ! fast_release )) && [[ -f collection-enabled ]] && needs_rollout 1; then services+=(collector); fi
    if [[ ${#services[@]} -gt 0 ]] && ! compose up -d --no-deps --wait --wait-timeout 180 "${services[@]}"; then
        [[ -z $archive_was_running ]] || services+=(archive)
        failed_release 'A candidate service failed its health check.' "${services[@]-}"
        return 1
    fi

    if (( drained )); then verify_replacement "${images[1]}" || return 1; fi
    if [[ -f archive.env ]] && needs_rollout 2; then
        archive_rollout=1
        if ! compose up -d --no-deps --wait --wait-timeout 180 archive; then
            failed_release 'The candidate archive failed its health check.' "${services[@]-}" archive
            return 1
        fi
    fi
    [[ ! -f collection-enabled ]] || health_services+=(collector)
    [[ ! -f archive.env ]] || health_services+=(archive)
    if (( replace_collector )); then
        # Wait for every other role before spending the one authorized gap.
        # Any earlier failure rolls back only those roles. No automatic retry.
        if ! cmp -s "$staging/compose.yml" compose.yml ||
            ! cmp -s "$staging/predict.Caddyfile" "$CADDY_DIRECTORY/predict.Caddyfile" ||
            ! cmp -s "$staging/release.sh" release.sh ||
            ! verify_health "${health_services[@]}" || ! require_current_main ||
            [[ ! -f collection-enabled || $(collector_identity) != "$incumbent" ]] ||
            ! prepare_collector_stop rollout; then
            (( archive_rollout == 0 )) || services+=(archive)
            failed_release 'Collector maintenance preconditions changed.' "${services[@]-}"
            return 1
        fi
        echo 'PREDICT_COLLECTOR_MAINTENANCE_STARTED'
        if (( automatic )) && ! stop_drained_collector; then
            # Reconcile an uncertain shutdown before any collector restart.
            (( archive_rollout == 0 )) || services+=(archive)
            failed_release 'Collector shutdown unverified. Reconcile ownership, controls and paid work before restart.' "${services[@]-}"
            return 1
        fi
        services+=(collector)
        candidate_started=1
        if ! compose up -d --no-deps --wait --wait-timeout 180 collector ||
            ! collector_identity "${images[1]}" >/dev/null ||
            { (( automatic )) && ! verify_replacement "${images[1]}"; }; then
            (( archive_rollout == 0 )) || services+=(archive)
            failed_release 'Collector recovery failed.' "${services[@]}"
            return 1
        fi
        incumbent=''
    fi
    unset registry_token
    if [[ -n $incumbent ]] && [[ $(collector_identity) != "$incumbent" ]]; then
        (( archive_rollout == 0 )) || services+=(archive)
        failed_release 'Collector identity changed during release.' "${services[@]-}"
        return 1
    fi
    if ! verify_health "${health_services[@]}"; then
        (( archive_rollout == 0 )) || services+=(archive)
        # Never send a reused collector through Compose rollback. It did
        # not participate in this release and may be processing a paid page.
        (( host_changed == 0 )) || services+=(db)
        failed_release "Configured service is not healthy: $unhealthy_service" "${services[@]-}"
        return 1
    fi
    # A maintenance permit requires byte-identical installed configuration
    # and probes the owner socket before replacement. Avoid a second reload.
    if (( ! replace_collector )) && ! install_managed; then
        (( archive_rollout == 0 )) || services+=(archive)
        (( host_changed == 0 )) || services+=(db)
        failed_release 'Managed host configuration installation/reload failed; inspect configuration recovery.' "${services[@]-}"
        return 1
    fi

    if [[ -n ${previous[0]} && ${images[*]} != "${previous[*]}" ]]; then
        write_images previous-images.env "${previous[@]}"
    fi
    write_images current-images.env "${images[@]}"
    cp compose.yml applied-compose.yml
    printf '%s\n' "$archive_settings" > applied-archive-env.tmp
    mv applied-archive-env.tmp applied-archive-env
    printf '%s\n' "$roles_settings" > applied-postgres-roles-env.tmp
    mv applied-postgres-roles-env.tmp applied-postgres-roles-env
    if [[ -n $checked ]]; then
        python3 -I release_state.py record "$candidate_sha" "$target" || return 1
    fi
    echo 'Verified images, managed host configuration and all configured service health.'
    printf 'PREDICT_RELEASE_DEPLOYED %s %s %s %s\n' "$candidate_sha" "${images[@]}"
    if ! queue_offsite_upload; then
        echo 'Maintenance warning: could not queue the R2 upload; check the host timer.' >&2
    fi
    if ! cleanup_images; then
        echo 'Maintenance warning: obsolete-image cleanup failed; the verified release remains installed.' >&2
    fi
}

resume_previous() (
    # A failed migration command can report failure after committing. Reopen
    # the ledger from the previous image before restarting its services.
    local previous_pending
    if [[ -z ${previous[0]} ]]; then
        return 1
    fi
    images=("${previous[@]}")
    compose_file="$release_root/compose.yml"
    if ! previous_pending=$(migration_count) || [[ $previous_pending != 0 ]]; then
        echo 'Previous roles were not restarted. Verify the applied schema and retained backup before recovery.' >&2
        return 1
    fi
    safe_to_resume || return 1
    compose start web
    if [[ -f collection-enabled ]]; then compose start collector; fi
    [[ -z $archive_was_running ]] || compose start archive
)

run_release() (
    # A disconnected runner must not interrupt health verification or rollback.
    # Keep the host log outside the SSH pipe until the operation finishes.
    trap '' HUP
    trap 'cat ./last-release.log >&2 || true' EXIT
    (release "$@") >./last-release.log 2>&1
)

run_locked_release() (
    local waiting=$SECONDS acquired
    exec 9>deploy.lock
    flock -x 9 || return 1
    acquired=$SECONDS
    local header
    IFS= read -r -t 10 header || return 1
    [[ ! -e staging-channel/active.json ]] || { echo 'Staging evaluation in progress. Main handoff refused.' >&2; return 1; }
    if [[ $header == predict-observe-v1 ]]; then
        [[ -f release_state.py ]] || { echo 'Missing inventory guard.' >&2; return 1; }
        [[ -f installed-release.json ]] || { echo 'Missing installation receipt.' >&2; return 1; }
        python3 -I release_state.py observe
    else
        run_release "$header"
        echo "Host lock wait $((acquired - waiting)) seconds, action $((SECONDS - acquired)) seconds." >&2
    fi
)

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    export PATH=/usr/sbin:/usr/bin:/sbin:/bin
    cd /srv/predict
    unset DOCKER_HOST DOCKER_CONTEXT COMPOSE_FILE COMPOSE_PROJECT_NAME COMPOSE_PROFILES
    run_locked_release
fi
