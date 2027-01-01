from pathlib import Path
import subprocess
import json
import os
import shutil
import sqlite3
from hashlib import sha256

import pytest


ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "deploy/release.sh"
ROLES = ("web", "collector", "archive")
DIGEST_PREFIX = "ghcr.io/dock108dev/predict@sha256:"
POSTGRES_PREFIX = "postgres:16-bookworm@sha256:"
SHA = "a" * 40


@pytest.fixture
def release_host(tmp_path):
    previous = [DIGEST_PREFIX + value * 64 for value in "abc"]
    candidate = [DIGEST_PREFIX + value * 64 for value in "def"]
    installed = tmp_path / "current-images.env"

    def image_env(images):
        return "".join(
            f"PREDICT_{role.upper()}_IMAGE={image}\n"
            for role, image in zip(ROLES, images, strict=True)
        )

    installed.write_text(image_env(previous))
    for name in ("compose.yml", "applied-compose.yml"):
        (tmp_path / name).write_text("original-compose\n")
    (tmp_path / "release.sh").write_text("original-release\n")
    (tmp_path / "collection-enabled").touch()
    (tmp_path / "archive.env").touch()
    (tmp_path / "applied-archive-env").write_text(sha256(b"").hexdigest() + "  -\n")
    (tmp_path / "backups").mkdir()
    caddy = tmp_path / "caddy"
    caddy.mkdir()
    (caddy / "Caddyfile").write_text("import /etc/caddy/predict.Caddyfile\n")
    (caddy / "predict.Caddyfile").write_text("original-proxy\n")
    executable = tmp_path / "bin"
    executable.mkdir()
    (executable / "caddy").write_text(
        "#!/bin/sh\nprintf 'caddy %s\\n' \"$*\" >> invocations\n"
    )
    (executable / "systemctl").write_text(
        "#!/bin/sh\nprintf 'systemctl %s\\n' \"$*\" >> invocations\n"
        "if [ -f fail-proxy ]; then rm fail-proxy; exit 1; fi\n"
    )
    if not shutil.which("flock"):
        (executable / "flock").write_text(
            "#!/usr/bin/env python3\nimport fcntl, sys\n"
            "fcntl.flock(int(sys.argv[-1]), fcntl.LOCK_EX)\n"
        )
    for file in executable.iterdir():
        file.chmod(0o755)
    payload = tmp_path / "bundle"
    payload.mkdir()
    for name in ("release.sh", "managed-config.py", "image-cleanup.py"):
        source = ROOT / "deploy" / name
        body = source.read_text() if source.exists() else "print('fixture cleanup')\n"
        if name == "managed-config.py":
            # This fake root has no caddy account, Unix listener or managed
            # directory ownership. Keep the actual Compose validation.
            body = body.replace(
                "    owner_proxy_permissions(root)", "    pass"
            ).replace("        owner_proxy_probe()", "        pass")
        (payload / name).write_text(body)
    (payload / "compose.yml").write_text("original-compose\n")
    (payload / "predict.Caddyfile").write_text("candidate-proxy\n")

    def configuration(*, read_only_web=False):
        def bind(source, target, readonly=False):
            return dict(
                type="bind",
                source=str(tmp_path / source),
                target=target,
                read_only=readonly,
            )

        socket = bind("socket", "/run/predict-postgres", True)
        return dict(
            name="predict",
            volumes=dict(
                postgres=dict(name="predict_postgres"),
                prepared=dict(name="predict_prepared"),
            ),
            services=dict(
                db=dict(
                    image=POSTGRES_PREFIX + "1" * 64,
                    network_mode="none",
                    volumes=[
                        dict(
                            type="volume",
                            source="postgres",
                            target="/var/lib/postgresql/data",
                        ),
                        bind("socket", "/run/predict-postgres"),
                    ],
                ),
                web=dict(
                    environment=dict(PREDICT_DATABASE_CAP_GIB="4"),
                    ports=[dict(host_ip="127.0.0.1", published="8784", target=8784)],
                    volumes=[bind("state", "/predict/.local", read_only_web), socket],
                ),
                collector=dict(
                    environment=dict(PREDICT_DATABASE_CAP_GIB="4"),
                    volumes=[
                        bind("state", "/predict/.local"),
                        socket,
                        bind("provider-secrets", "/run/predict-secrets", True),
                    ],
                ),
                archive=dict(
                    network_mode="none", volumes=[socket, bind("archive", "/archive")]
                ),
            ),
        )

    (tmp_path / "previous-compose.json").write_text(json.dumps(configuration()))
    labels = tmp_path / "labels"
    invocations = tmp_path / "invocations"

    def run(
        *,
        changed,
        pending=0,
        bad_web=False,
        bad_label=False,
        legacy=False,
        bad_managed=False,
        bad_archive=False,
        bad_proxy=False,
        managed_changed=False,
        db_config_change=False,
        database_change=False,
        database_fault="",
        unhealthy_reused="",
        cleanup_failure=False,
        fast=False,
        split_roles=False,
        web_state_fault=None,
        interrupted_dump=False,
        migration_failure_after_commit=False,
        database_caps=("4", "4"),
        requested_sha=SHA,
        tip_sequence=None,
        protocol_override=None,
        wire_request=None,
        release_script=RELEASE,
    ):
        config = configuration(read_only_web=web_state_fault != "writable")
        if db_config_change:
            config["services"]["db"]["shm_size"] = 512 * 1024 * 1024
        if database_change:
            config["services"]["db"]["image"] = POSTGRES_PREFIX + "2" * 64
            managed_changed = True
        for role, cap in zip(("web", "collector"), database_caps, strict=True):
            config["services"][role]["environment"]["PREDICT_DATABASE_CAP_GIB"] = cap
        config["volumes"]["prepared"] = {"name": "predict_prepared"}
        config["services"]["web"]["environment"]["PREDICT_PREPARED_VIEWS"] = (
            "/predict/prepared"
        )
        config["services"]["web"]["volumes"].append(
            dict(type="volume", source="prepared", target="/predict/prepared")
        )
        config["services"]["web"].pop("ports")
        config["services"]["web"]["command"] = [
            "python",
            "-m",
            "app.dashboard.web_runtime",
            "--owner-socket",
            "/run/predict-owner-proxy/web.sock",
            "--port",
            "8784",
        ]
        config["services"]["web"]["volumes"].extend(
            [
                dict(
                    type="bind",
                    source="/run/predict-owner-proxy",
                    target="/run/predict-owner-proxy",
                ),
                dict(
                    type="bind",
                    source=str(tmp_path / "owner-auth"),
                    target="/run/predict-owner-auth",
                    read_only=True,
                ),
            ]
        )
        if web_state_fault == "bypass":
            config["services"]["web"]["volumes"].append(
                dict(
                    type="bind",
                    source=str(tmp_path / "state"),
                    target="/alternate-state",
                )
            )
        if split_roles:
            for role in ROLES:
                service = config["services"][role]
                service.setdefault("environment", {}).update(
                    PREDICT_DB_ROLE="predict_" + role,
                    PREDICT_DB_PASSWORD_FILE="/run/predict-db-password",
                )
                service["volumes"].append(
                    dict(
                        type="bind",
                        source=str(tmp_path / ("postgres-" + role)),
                        target="/run/predict-db-password",
                        read_only=True,
                    )
                )
            # In the unprivileged fake host, skip only the real UID/mode check.
            # PostgreSQL role names and mount isolation still use the validator.
            managed = payload / "managed-config.py"
            managed.write_text(
                managed.read_text()
                .replace("info = Path(source).lstat()", "info = Path(__file__).stat()")
                .replace(
                    "stat.S_IMODE(info.st_mode) == 0o400 and info.st_uid == 10001",
                    "True",
                )
            )
            (tmp_path / "postgres-roles.env").touch()
        if bad_managed:
            config["services"]["db"]["volumes"][0]["source"] = "new-database"
        (tmp_path / "candidate-compose.json").write_text(json.dumps(config))
        if managed_changed:
            (payload / "compose.yml").write_text("candidate-compose\n")
        if bad_proxy:
            (tmp_path / "fail-proxy").touch()
        old_inputs = [value * 64 for value in "123"]
        new_inputs = [
            "9" * 64 if role in changed else old_inputs[index]
            for index, role in enumerate(ROLES)
        ]
        labels.write_text(
            "".join(
                f"{image} {role} {key}\n"
                for images, keys in ((previous, old_inputs), (candidate, new_inputs))
                for role, image, key in zip(ROLES, images, keys, strict=True)
                if not (bad_label and image == candidate[0])
            )
        )
        if legacy:
            installed.unlink()
            (tmp_path / "current-image").write_text(previous[0] + "\n")
        protocol = protocol_override or (
            "predict-images-fast-v2" if fast else "predict-images-v2"
        )
        header = protocol + "\n"
        if protocol.endswith("-v2") or protocol.startswith("predict-checked-v1 "):
            header += requested_sha + "\n"
        header += "fixture-user\nfixture-token\n"
        supplied_images = [
            new if name in changed else old
            for name, old, new in zip(ROLES, previous, candidate, strict=True)
        ]
        if legacy:
            supplied_images = candidate
        request = header + "".join(
            f"{image} {key}\n"
            for image, key in zip(supplied_images, new_inputs, strict=True)
        )
        invocations.write_text("")
        (tmp_path / "main-tips").write_text(
            "\n".join(tip_sequence or [SHA, SHA]) + "\n"
        )
        result = subprocess.run(
            [
                "bash",
                "-c",
                r"""
source "$1"
pending_fixture=$2
bad_web=$3
candidate_web=$4
old_web=$5
bad_archive=$6
unhealthy_reused=$7
cleanup_failure=$8
interrupted_dump=$9
migration_failure_after_commit=${10}
database_fault=${11}
# Advance Bash's elapsed clock without spinning for the progress deadline.
sleep() { SECONDS=$((SECONDS + $1 + 60)); }
db_id() { printf 'sha256:%064d\n' "$1"; }
db_id 1 > running-db
CADDY_DIRECTORY="$PWD/caddy"
cleanup_images() { echo cleanup-images >> invocations; [[ $cleanup_failure == 0 ]]; }
curl() {
    read -r token_header
    [[ $token_header == 'Authorization: Bearer fixture-token' ]] || return 1
    echo lookup-main >> invocations
    tip=$(head -1 main-tips)
    tail -n +2 main-tips >main-tips.next
    mv main-tips.next main-tips
    [[ $tip != unavailable ]] || return 22
    printf '{"ref":"refs/heads/main","object":{"type":"commit","sha":"%s"}}\n' "$tip"
}
flock() {
    # Exercise the lock wrapper portably; actual flock is used on Linux.
    echo "lock $*" >> invocations
    if command -v flock >/dev/null 2>&1; then command flock "$@"; fi
}
stage_publication() {
    python3 -c 'import sqlite3
with sqlite3.connect("state/predict-odds/sportsgameodds-ledger.sqlite3") as db:
    db.execute("INSERT INTO sgo_working_publication VALUES (1)")'
}
docker() {
    printf '%s\n' "$*" >> invocations
    case "$1 $2" in
        'exec fixture-collector')
            [[ -f capable ]] || return 1
            case "$6" in
                probe) echo predict-drain-v1 ;;
                drain|confirm) [[ $database_fault != "$6" ]] || return 1; echo ready ;;
                cancel) ;;
                *) return 1 ;;
            esac ;;
        'stop --timeout')
            if [[ -f replaced ]]; then touch reverse; fi
            touch stopped ;;
        'image inspect')
            if [[ $4 == '{{.Id}}' && $5 == ghcr.io/* ]]; then
                if [[ $5 == *'eeeeeeee' && $database_fault == wrong-image ]]; then db_id 43; else db_id 42; fi
                return
            fi
            case "$5" in
                postgres:*11111111) db_id 1 ;;
                postgres:*22222222) db_id 2 ;;
                *) awk -v ref="$5" '$1==ref {print $2, $3}' labels ;;
            esac ;;
        'pull postgres:'*) [[ $database_fault != pull ]] ;;
        'run --rm') cat packaged-ledger ;;
        'create --network') echo managed-fixture ;;
        'cp '*) cp "bundle/${2##*/}" "$3" ;;
        'rm managed-fixture') ;;
        'inspect --format')
            if [[ $3 == *'{{.State.ExitCode}}'* ]]; then
                if [[ $database_fault == killed ]]; then echo 'exited 137'; else echo 'exited 0'; fi
                return
            fi
            if [[ $3 == *'{{.State.StartedAt}}'* ]]; then
                stamp=first
                if [[ $database_fault == restart && -f checked ]]; then stamp=second; fi
                touch checked
                echo "$(db_id 42) running $stamp"
                return
            fi
            if [[ $3 == '{{.Image}}' ]]; then
                if [[ $database_fault == drift ]]; then db_id 3; else cat running-db; fi
                return
            fi
            if [[ $database_fault == late-health && $4 == fixture-collector && -f replaced && ! -f restored ]]; then
                echo 'running unhealthy'
                return
            fi
            if [[ $4 == "fixture-$unhealthy_reused" ]]; then echo 'running unhealthy'; else echo 'running healthy'; fi ;;
        --config*) if [[ $3 == login ]]; then [[ $(cat) == fixture-token && $6 == fixture-user ]]; fi ;;
        'compose --env-file')
            shift
            compose_path=
            while [[ $1 == --* || $1 == -f ]]; do
                if [[ $1 == -f ]]; then compose_path=$2; fi
                shift 2
            done
            case "$1" in
                config)
                    if [[ $compose_path == *'.release.'* ]]; then cat candidate-compose.json; else cat previous-compose.json; fi ;;
                ps)
                    if [[ $* == *'--status running'* ]]; then
                        if [[ ${*: -1} == collector && -f replaced && $database_fault == startup* ]]; then return 0; fi
                        [[ ${*: -1} != collector || -f collection-enabled || $database_fault == unmarked ]] || return 0
                        [[ ${*: -1} != archive || -f archive.env ]] || return 0
                    fi
                    echo "fixture-${*: -1}" ;;
                exec)
                    if [[ $* == *'WITH authority AS'* ]]; then
                        phase=running
                        generation=1
                        if [[ -f stopped ]]; then phase=stopped; fi
                        if [[ -f replaced && $database_fault != startup* ]]; then phase=running; generation=2; fi
                        if [[ -f reverse ]]; then phase=stopped; fi
                        if [[ -f restored ]]; then phase=running; generation=3; fi
                        if [[ $database_fault == controls && -f stopped && ! -f replaced ]]; then return 0; fi
                        [[ $database_fault != no-owner ]] || return 0
                        receiving=t
                        if [[ $database_fault == quiet || ( $database_fault == stale && -f replaced ) ]]; then receiving=f; fi
                        printf '%036d|%064d|%s|%s\n' "$generation" 4 "$phase" "$receiving"
                        return
                    fi
                    if [[ $* == *'public.verified_paper_attempt'* ]]; then
                        if [[ $database_fault == paper ]]; then echo f; else echo t; fi
                        return
                    fi
                    if [[ $* == *' pg_restore '* ]]; then
                        if [[ $database_fault == backup-paid ]]; then stage_publication; fi
                        [[ $(cat) == dump && $database_fault != dump ]]
                        return
                    elif [[ $* == *' pg_control_system()'* ]]; then
                        if [[ $database_fault == cluster && $(cat running-db) == "$(db_id 2)" ]]; then echo 987; else echo 123; fi
                        return
                    fi
                    if [[ $* == *pg_database_size* ]]; then echo 1024; return; fi
                    if [[ $* == *' df -Pk '* ]]; then echo 'fixture 4096 10 4086'; return; fi
                    echo dump
                    if [[ $interrupted_dump == 1 && $* == *' pg_dump '* ]]; then
                        kill -KILL "$$"
                    fi
                    ;;
                run)
                    if [[ $* == *' app.storage migration-status' ]]; then
                        if [[ $database_fault == late && $compose_path == *'.release.'* ]]; then echo $((pending_fixture+1)); return; fi
                        if [[ $database_fault == schema && $(cat running-db) == "$(db_id 2)" ]]; then return 1; fi
                        if [[ $PREDICT_WEB_IMAGE == "$old_web" && -f migration-committed ]]; then return 1; fi
                        if [[ -f migration-committed ]]; then echo 0; return; fi
                        if [[ $PREDICT_WEB_IMAGE == "$old_web" ]]; then echo 0; else echo "$pending_fixture"; fi
                    elif [[ $* == *' app.storage migrate' && $migration_failure_after_commit == 1 ]]; then
                        touch migration-committed
                        return 1
                    elif [[ $* == *' app.storage migrate' ]]; then
                        touch migration-committed
                        if [[ $database_fault == committed-paid ]]; then stage_publication; fi
                        if [[ $database_fault == overlap ]]; then
                            until [[ -e observer-waiting ]]; do
                                (( SECONDS < 9 )) || return 1
                                command sleep .02
                            done
                        fi
                    elif [[ $* == *' app.storage verify-role' && $database_fault == auth && $(cat running-db) == "$(db_id 2)" ]]; then
                        return 1
                    fi
                    ;;
                up)
                    if [[ -f stopped && " $* " == *' collector '* ]]; then
                        touch replaced
                        if [[ $PREDICT_COLLECTOR_IMAGE == *'bbbbbbbb' ]]; then touch restored; fi
                    fi
                    printf 'active %s %s %s\n' "$PREDICT_WEB_IMAGE" "$PREDICT_COLLECTOR_IMAGE" "$PREDICT_ARCHIVE_IMAGE" >> invocations
                    if [[ ${*: -1} == db ]]; then
                        if [[ $compose_path == *'.release.'* ]] && grep -q 'postgres:16-bookworm@sha256:22222222' candidate-compose.json; then
                            db_id 2 > running-db
                            if [[ $database_fault == startup ]]; then return 1; fi
                            if [[ $database_fault == identity ]]; then db_id 3 > running-db; fi
                        elif [[ $database_fault != rollback ]]; then db_id 1 > running-db
                        fi
                    fi
                    if [[ $database_fault == startup* && ${*: -1} == collector && $PREDICT_COLLECTOR_IMAGE == *'eeeeeeee' ]]; then
                        if [[ $database_fault == startup-paid ]]; then
                            stage_publication
                        fi
                        return 1
                    fi
                    if [[ $bad_web == 1 && $PREDICT_WEB_IMAGE == "$candidate_web" && "${*: -1}" == web ]]; then return 1; fi
                    if [[ $bad_archive == 1 && $PREDICT_ARCHIVE_IMAGE == *'ffffffff' && "${*: -1}" == archive ]]; then return 1; fi
                    ;;
            esac
            ;;
    esac
}
if [[ $interrupted_dump == 1 ]]; then
    release
elif ! declare -F run_locked_release >/dev/null; then
    run_release
else
    run_locked_release
fi
""",
                "fixture",
                str(release_script),
                str(pending),
                str(int(bad_web)),
                candidate[0],
                previous[0],
                str(int(bad_archive)),
                unhealthy_reused,
                str(int(cleanup_failure)),
                str(int(interrupted_dump)),
                str(int(migration_failure_after_commit)),
                database_fault,
            ],
            cwd=tmp_path,
            input=wire_request if wire_request is not None else request,
            capture_output=True,
            text=True,
            timeout=10,
            env=dict(
                os.environ, PATH=str(executable) + os.pathsep + os.environ["PATH"]
            ),
        )
        return result, invocations.read_text().splitlines()

    return previous, candidate, installed, image_env, run


def collector_permit(installed, reservation="interrupted"):
    root = installed.parent
    ledger = root / "state/predict-odds/sportsgameodds-ledger.sqlite3"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    if reservation != "missing":
        db = sqlite3.connect(ledger, isolation_level=None)
        try:
            db.execute("CREATE TABLE sgo_object_reservation(status text)")
            db.execute("CREATE TABLE sgo_working_publication(id int)")
            if reservation == "publication":
                db.execute("INSERT INTO sgo_working_publication VALUES (1)")
                reservation = "resolved"
            db.execute("INSERT INTO sgo_object_reservation VALUES (?)", (reservation,))
        finally:
            db.close()
    shutil.copyfile(RELEASE, root / "release.sh")
    shutil.copyfile(root / "bundle/predict.Caddyfile", root / "caddy/predict.Caddyfile")
    path = installed.with_name("collector-replacement.once")
    path.write_text(f"{SHA}\nfixture-collector sha256:{42:064d} running first\n")
    path.chmod(0o600)
    return path
