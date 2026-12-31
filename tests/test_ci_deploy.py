from pathlib import Path
from runpy import run_path
import subprocess
import sys
import json
import os
import shutil
import sqlite3
from hashlib import sha256

import pytest

from tests.ci_support import load


ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "deploy/release.sh"
ROLES = ("web", "collector", "archive")
DIGEST_PREFIX = "ghcr.io/dock108dev/predict@sha256:"
POSTGRES_PREFIX = "postgres:16-bookworm@sha256:"
SHA = "a" * 40


@pytest.mark.parametrize(
    ("path", "affected"),
    [
        ("app/dashboard/opportunity_static/current/desk.js", {"web"}),
        ("app/dashboard/opportunity_static/current/predict-icon.png", {"web"}),
        ("app/collection/ordinary_worker.py", {"collector"}),
        ("deploy/compose.yml", {"web"}),
        ("deploy/predict.Caddyfile", {"web"}),
        ("deploy/release.sh", {"web"}),
        ("deploy/offsite/main.py", {"web"}),
        ("deploy/managed-config.py", {"web"}),
        ("deploy/image-cleanup.py", {"web"}),
        ("app/dashboard/snapshot_api.py", set(ROLES)),
        ("app/storage/migrations/093_shared.sql", set(ROLES)),
        ("uv.lock", set(ROLES)),
        ("deploy/alpine/SHA256SUMS", set(ROLES)),
        ("deploy/alpine/packages.sh", set(ROLES)),
        ("docs/hetzner.md", set()),
    ],
)
def test_role_fingerprints_route_shared_and_role_only_changes(path, affected):
    fingerprints = run_path(str(ROOT / "deploy/image-inputs.py"))["fingerprints"]
    before = fingerprints(b"100644 blob old\t" + path.encode() + b"\0")
    after = fingerprints(b"100644 blob new\t" + path.encode() + b"\0")
    assert {role for role in ROLES if before[role] != after[role]} == affected


def test_advisory_targets_follow_checked_role_and_base_digests():
    module = load("image_advisories")
    manifest = dict(
        sha=SHA,
        status="PASS",
        images=[
            dict(role=role, digest=DIGEST_PREFIX + ch * 64)
            for role, ch in zip(ROLES, "abc", strict=True)
        ],
    )
    sources = (
        (ROOT / "Dockerfile").read_text(),
        (ROOT / "deploy/compose.yml").read_text(),
    )
    targets = module.targets(manifest, SHA, *sources)
    assert tuple(targets) == (*ROLES, "base-uv", "base-dependencies", "postgres")
    assert all(module.PIN.fullmatch(ref) for ref in targets.values())
    assert [targets[role] for role in ROLES] == [
        entry["digest"] for entry in manifest["images"]
    ]
    with pytest.raises(ValueError, match="checked revision"):
        module.targets(manifest, "b" * 40, *sources)
    mutable = sources[0].replace(targets["base-uv"], "ghcr.io/astral-sh/uv:latest")
    with pytest.raises(ValueError, match="all be pinned"):
        module.targets(manifest, SHA, mutable, sources[1])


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
        (executable / "flock").write_text("#!/bin/sh\nexit 0\n")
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
        release_script=RELEASE,
        guard_request="",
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
        if protocol.endswith("-v2"):
            header += requested_sha + "\n"
        header += "fixture-user\nfixture-token\n"
        supplied_images = [
            new if name in changed else old
            for name, old, new in zip(ROLES, previous, candidate, strict=True)
        ]
        if legacy:
            supplied_images = candidate
        request = (
            header
            + "".join(
                f"{image} {key}\n"
                for image, key in zip(supplied_images, new_inputs, strict=True)
            )
            + guard_request
        )
        if guard_request:
            for role, image in zip(ROLES, supplied_images, strict=True):
                config["services"][role]["image"] = image
            (tmp_path / "candidate-compose.json").write_text(json.dumps(config))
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
                        if [[ ${*: -1} == collector && -f replaced && $database_fault == startup ]]; then return 0; fi
                        [[ ${*: -1} != collector || -f collection-enabled || $database_fault == unmarked ]] || return 0
                        [[ ${*: -1} != archive || -f archive.env ]] || return 0
                    fi
                    echo "fixture-${*: -1}" ;;
                exec)
                    if [[ $* == *'WITH authority AS'* ]]; then
                        phase=running
                        generation=1
                        if [[ -f stopped ]]; then phase=stopped; fi
                        if [[ -f replaced ]]; then phase=running; generation=2; fi
                        if [[ -f reverse ]]; then phase=stopped; fi
                        if [[ -f restored ]]; then phase=running; generation=3; fi
                        if [[ $database_fault == controls && -f stopped && ! -f replaced ]]; then return 0; fi
                        [[ $database_fault != no-owner ]] || return 0
                        printf '%036d|%064d|%s|t\n' "$generation" 4 "$phase"
                        return
                    fi
                    if [[ $* == *'public.verified_paper_attempt'* ]]; then
                        if [[ $database_fault == paper ]]; then echo f; else echo t; fi
                        return
                    fi
                    if [[ $* == *' pg_restore '* ]]; then
                        [[ $(cat) == dump && $database_fault != dump ]]
                        return
                    elif [[ $* == *' pg_control_system()'* ]]; then
                        if [[ $database_fault == cluster && $(cat running-db) == "$(db_id 2)" ]]; then echo 987; else echo 123; fi
                        return
                    fi
                    echo dump
                    if [[ $interrupted_dump == 1 && $* == *' pg_dump '* ]]; then
                        kill -KILL "$$"
                    fi
                    ;;
                run)
                    if [[ $* == *' python -c '* ]]; then
                        if [[ $database_fault == late && $compose_path == *'.release.'* ]]; then echo 1; return; fi
                        if [[ $database_fault == schema && $(cat running-db) == "$(db_id 2)" ]]; then return 1; fi
                        if [[ $PREDICT_WEB_IMAGE == "$old_web" && -f migration-committed ]]; then return 1; fi
                        if [[ $PREDICT_WEB_IMAGE == "$old_web" ]]; then echo 0; else echo "$pending_fixture"; fi
                    elif [[ $* == *' app.storage migrate' && $migration_failure_after_commit == 1 ]]; then
                        touch migration-committed
                        return 1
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
                    if [[ $database_fault == startup && ${*: -1} == collector && $PREDICT_COLLECTOR_IMAGE == *'eeeeeeee' ]]; then return 1; fi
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
            input=request,
            capture_output=True,
            text=True,
            timeout=10,
            env=dict(
                os.environ, PATH=str(executable) + os.pathsep + os.environ["PATH"]
            ),
        )
        return result, invocations.read_text().splitlines()

    return previous, candidate, installed, image_env, run


@pytest.mark.parametrize("fast", [True, False])
@pytest.mark.parametrize("failure", ["stale", "invalid", "unavailable"])
def test_host_freshness_before_rollout(release_host, fast, failure):
    previous, _, installed, image_env, run = release_host
    value = {"stale": "b" * 40, "invalid": "not-a-sha", "unavailable": "unavailable"}[
        failure
    ]
    result, commands = run(changed={"web"}, fast=fast, tip_sequence=[SHA, value])
    assert commands[:2] == ["lock -x 9", "lookup-main"]
    assert commands.count("lookup-main") == 2
    assert not any(" up " in line or " stop " in line for line in commands)
    assert installed.read_text() == image_env(previous)
    if failure == "stale":
        assert result.returncode == 0
        assert f"PREDICT_RELEASE_SUPERSEDED {SHA}" in result.stderr
    else:
        assert result.returncode != 0
        assert "freshness could not be verified" in result.stderr
    assert "PREDICT_RELEASE_DEPLOYED" not in result.stderr


def test_delayed_handoff_cannot_replace_newer_release(release_host):
    _, candidate, installed, image_env, run = release_host
    newer = "b" * 40
    healthy, _ = run(
        changed=set(ROLES), requested_sha=newer, tip_sequence=[newer, newer]
    )
    assert healthy.returncode == 0, healthy.stderr
    assert " ".join(["PREDICT_RELEASE_DEPLOYED", newer, *candidate]) in healthy.stderr
    delayed, commands = run(changed=set(), requested_sha=SHA, tip_sequence=[newer])
    assert delayed.returncode == 0
    assert f"PREDICT_RELEASE_SUPERSEDED {SHA}" in delayed.stderr
    assert commands == ["lock -x 9", "lookup-main"]
    assert installed.read_text() == image_env(candidate)


def test_v2_rejects_legacy_protocol_before_role_work(release_host):
    _, _, _, _, run = release_host
    result, commands = run(changed={"web"}, protocol_override="predict-images-fast-v1")
    assert result.returncode != 0
    assert "protocol v2" in result.stderr
    assert commands == ["lock -x 9"]


def bootstrap_release(live, checked, digest):
    env = dict(
        os.environ, PATH=str(live.parent / "bin") + os.pathsep + os.environ["PATH"]
    )
    return subprocess.run(
        [
            "bash",
            str(ROOT / "deploy/bootstrap-release.sh"),
            str(live.parent),
            str(checked),
            digest,
        ],
        env=env,
        text=True,
        capture_output=True,
        timeout=10,
    )


def test_bootstrap_retries_after_old_script_is_restored(release_host):
    previous, _, installed, image_env, run = release_host
    live = installed.with_name("release.sh")
    # The old parser accepts only v1. This parser is also rehearsed against
    # the exact retained script locally (see the host runbook).
    legacy = (
        "run_release() { read -r header; "
        "[[ $header == predict-images-fast-v1 || $header == predict-images-v1 ]]; }\n"
    )
    if exact_legacy := os.environ.get("PREDICT_PRE_V2_RELEASE"):
        legacy = Path(exact_legacy).read_text()
    live.write_text(legacy)
    result, commands = run(changed={"web"}, release_script=live)
    assert result.returncode != 0
    assert not any(" up " in line or " stop " in line for line in commands)
    assert installed.read_text() == image_env(previous)

    checked = RELEASE
    if built_web := os.environ.get("PREDICT_RELEASE_CANDIDATE_IMAGE"):
        checked = live.with_name("built-release.sh")
        container = subprocess.check_output(
            [
                "docker",
                "create",
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--entrypoint",
                "/bin/true",
                built_web,
            ],
            text=True,
            timeout=30,
        ).strip()
        try:
            subprocess.run(
                [
                    "docker",
                    "cp",
                    container + ":/predict/deploy/managed/release.sh",
                    str(checked),
                ],
                check=True,
                timeout=30,
            )
        finally:
            subprocess.run(["docker", "rm", container], check=True, timeout=30)
        assert checked.read_bytes() == RELEASE.read_bytes()
        shutil.copyfile(checked, live.parent / "bundle/release.sh")

    def bootstrap(digest):
        return bootstrap_release(live, checked, digest)

    assert bootstrap("f" * 64).returncode != 0
    assert live.read_text() == legacy
    digest = sha256(checked.read_bytes()).hexdigest()
    assert bootstrap(digest).returncode == 0
    assert live.read_text() == RELEASE.read_text()
    assert installed.read_text() == image_env(previous)
    failed, _ = run(changed={"web"}, bad_web=True, release_script=live)
    assert failed.returncode != 0
    assert "Restored the previous images" in failed.stderr
    assert live.read_text() == RELEASE.read_text()

    live.write_text(legacy)
    assert "RELEASE_PROTOCOL_VERSION" not in live.read_text()
    assert bootstrap(digest).returncode == 0
    healthy, _ = run(changed={"web"}, release_script=live)
    assert healthy.returncode == 0, healthy.stderr
    assert "PREDICT_RELEASE_DEPLOYED" in healthy.stderr


@pytest.mark.parametrize("role", ROLES)
def test_rolls_only_the_service_with_changed_inputs(release_host, role):
    previous, candidate, installed, image_env, run = release_host
    result, commands = run(changed={role})
    assert result.returncode == 0, result.stderr
    assert [
        line.rsplit(" ", 1)[-1]
        for line in commands
        if "compose " in line and " up " in line
    ] == ["db", role]
    assert not any(" stop " in line for line in commands)
    assert any(" up -d --wait --no-recreate db" in line for line in commands)
    assert [line.rsplit(" ", 1)[-1] for line in commands if " pull " in line] == [
        candidate[ROLES.index(role)]
    ]
    active = [
        candidate[i] if name == role else previous[i] for i, name in enumerate(ROLES)
    ]
    assert installed.read_text() == image_env(active)


def test_rebuilding_the_same_inputs_reuses_all_installed_images(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed=set())
    assert result.returncode == 0, result.stderr
    assert not any(" pull " in line or " up -d --no-deps " in line for line in commands)
    assert installed.read_text() == image_env(previous)


def test_archive_settings_change_does_not_recreate_web(release_host):
    previous, _, installed, image_env, run = release_host
    (installed.parent / "archive.env").write_text("PREDICT_ODDS_ARCHIVE_CAPTURE=1\n")
    (installed.parent / "applied-archive-env").write_text("prior checkout\n")
    result, commands = run(changed=set())
    assert result.returncode == 0, result.stderr
    assert [line.rsplit(" ", 1)[-1] for line in commands if " up " in line] == [
        "db",
        "collector",
        "archive",
    ]
    assert installed.read_text() == image_env(previous)


def test_split_database_profile_does_not_activate_an_unconfigured_archive(release_host):
    previous, _, installed, image_env, run = release_host
    (installed.parent / "archive.env").unlink()
    result, commands = run(changed=set(), split_roles=True)
    assert result.returncode == 0, result.stderr
    probes = [
        line for line in commands if line.endswith("python -m app.storage verify-role")
    ]
    assert [line.split()[-5] for line in probes] == ["web", "collector"]
    assert all("--env-file postgres-roles.env" in line for line in probes)
    assert not any(" up " in line and line.endswith(" archive") for line in commands)
    assert (installed.parent / "applied-postgres-roles-env").is_file()
    assert installed.read_text() == image_env(previous)


def test_failed_web_rolls_back_web_only(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed={"web"}, bad_web=True)
    assert result.returncode != 0
    assert "Restored the previous images" in result.stderr
    assert sum(" up " in line and line.endswith(" web") for line in commands) == 2
    assert not any(
        " up " in line and line.endswith((" collector", " archive"))
        for line in commands
    )
    assert installed.read_text() == image_env(previous)


def test_forward_migration_backs_up_and_releases_together(release_host):
    _, candidate, installed, image_env, run = release_host
    result, commands = run(changed=set(ROLES), pending=1)
    assert result.returncode == 0, result.stderr
    stops = [i for i, command in enumerate(commands) if " stop " in command]
    backup = next(i for i, command in enumerate(commands) if " pg_dump " in command)
    migrate = next(
        i
        for i, command in enumerate(commands)
        if command.endswith("app.storage migrate")
    )
    rollout = next(
        i for i, command in enumerate(commands) if command.endswith("180 web collector")
    )
    assert len(stops) == 2 and max(stops) < backup < migrate < rollout
    assert "-Fc -Z1" in commands[backup]
    assert not any("stop db" in line for line in commands)
    (dump,) = (installed.parent / "backups").glob("before-migration.*.dump")
    assert dump.read_text() == "dump\n"
    assert installed.read_text() == image_env(candidate)


def test_interrupted_release_does_not_publish_a_partial_migration_dump(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed=set(ROLES), pending=1, interrupted_dump=True)
    assert result.returncode == -9
    directory = installed.parent / "backups"
    assert not list(directory.glob("before-migration.*.dump"))
    (partial,) = directory.glob(".before-migration.partial.*")
    assert partial.read_text() == "dump\n"
    assert not any(command.endswith("app.storage migrate") for command in commands)
    assert installed.read_text() == image_env(previous)


def test_wrong_image_label_fails_before_compose(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed={"web"}, bad_label=True)
    assert result.returncode != 0
    assert not any(command.startswith("compose ") for command in commands)
    assert installed.read_text() == image_env(previous)


def test_first_split_release_accepts_existing_single_image_state(release_host):
    previous, candidate, installed, image_env, run = release_host
    result, _ = run(changed=set(ROLES), legacy=True)
    assert result.returncode == 0, result.stderr
    assert installed.read_text() == image_env(candidate)
    assert installed.with_name("previous-images.env").read_text() == image_env(
        [previous[0]] * 3
    )


def test_managed_bundle_refuses_a_different_owner_database_before_rollout(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed={"web"}, bad_managed=True)
    assert result.returncode != 0
    assert "Managed host configuration validation failed" in result.stderr
    assert not any(" up " in line or " stop " in line for line in commands)
    assert installed.read_text() == image_env(previous)
    assert (installed.parent / "compose.yml").read_text() == "original-compose\n"
    assert (
        installed.parent / "caddy/predict.Caddyfile"
    ).read_text() == "original-proxy\n"


@pytest.mark.parametrize("fault", ["writable", "bypass"])
def test_managed_bundle_rejects_writable_web_owner_state(release_host, fault):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed={"web"}, web_state_fault=fault)
    assert result.returncode != 0
    assert "Managed host configuration validation failed" in result.stderr
    assert not any(" up " in line or " stop " in line for line in commands)
    assert installed.read_text() == image_env(previous)


@pytest.mark.parametrize(
    "pending, message",
    [
        (
            1,
            "Schema maintenance required; current services unchanged. Use the full maintenance release for backup and migration.",
        ),
        (
            "unknown",
            "Fast release could not verify the existing schema; current services unchanged.",
        ),
    ],
    ids=["pending", "unverified"],
)
def test_fast_release_refuses_pending_schema_before_touching_services(
    release_host, pending, message
):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed={"web"}, pending=pending, fast=True)
    assert result.returncode == 1
    assert result.stderr.splitlines()[-1] == message
    assert not any(
        " up " in line or " stop " in line or " pg_dump " in line for line in commands
    )
    assert installed.read_text() == image_env(previous)
    assert (installed.parent / "compose.yml").read_text() == "original-compose\n"
    assert not any(line.startswith("systemctl") for line in commands)


def test_fast_release_refuses_new_pending_schema_after_recheck(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed={"web"}, database_fault="late", fast=True)
    assert result.returncode != 0
    assert "Schema changed during fast release" in result.stderr
    assert any(" up -d --wait --no-recreate db" in c for c in commands)
    assert not any(
        " stop " in c
        or " pg_dump " in c
        or "app.storage migrate" in c
        or " up -d --no-deps" in c
        for c in commands
    )
    assert installed.read_text() == image_env(previous)


def test_fast_release_of_unchanged_schema_uses_no_backup(release_host):
    _, _, _, _, run = release_host
    result, commands = run(changed={"web"}, fast=True)
    assert result.returncode == 0, result.stderr
    assert not any(
        " pg_dump " in line or "app.storage migrate" in line for line in commands
    )


def test_failed_migration_command_after_commit_cannot_restart_older_roles(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(
        changed=set(ROLES), pending=1, migration_failure_after_commit=True
    )
    assert result.returncode != 0
    assert "Previous roles were not restarted" in result.stderr
    assert any(" pg_dump " in line for line in commands)
    assert any(" app.storage migrate" in line for line in commands)
    assert not any(
        " start " in line or " up -d --no-deps " in line for line in commands
    )
    assert installed.read_text() == image_env(previous)


@pytest.mark.parametrize("cap", ["4.5", "4.75", "16"])
def test_guarded_release_accepts_shared_bounded_sql_increase(release_host, cap):
    _, _, installed, _, run = release_host
    result, commands = run(
        changed={"web", "collector"}, managed_changed=True, database_caps=(cap, cap)
    )
    assert result.returncode == 0, result.stderr
    assert (installed.parent / "compose.yml").read_text() == "candidate-compose\n"
    assert not any(
        " pg_dump " in line or "app.storage migrate" in line for line in commands
    )


@pytest.mark.parametrize(
    "caps", [("4", "4.5"), ("5", "5"), ("16", "4.75"), ("17", "17")]
)
def test_guarded_release_rejects_mismatched_or_unbounded_sql_guard(release_host, caps):
    previous, _, installed, image_env, run = release_host
    result, _ = run(changed={"web", "collector"}, database_caps=caps)
    assert result.returncode != 0
    assert (
        "Web and collector must use the same supported SQL storage guard"
        in result.stderr
    )
    assert installed.read_text() == image_env(previous)


def test_success_installs_managed_configuration_after_all_service_health(release_host):
    _, _, installed, _, run = release_host
    result, commands = run(changed={"web"})
    assert result.returncode == 0, result.stderr
    inspected = [i for i, line in enumerate(commands) if "{{.State.Status}}" in line]
    assert any("{{.Image}} fixture-db" in line for line in commands)
    reload = next(
        i for i, line in enumerate(commands) if line == "systemctl reload caddy"
    )
    assert len(inspected) == 4 and max(inspected) < reload
    assert (
        installed.parent / "caddy/predict.Caddyfile"
    ).read_text() == "candidate-proxy\n"
    assert (installed.parent / "release.sh").read_text() == RELEASE.read_text()
    assert (installed.parent / "release.sh").stat().st_mode & 0o777 == 0o755
    assert commands[-1] == "cleanup-images"


def test_proxy_reload_failure_restores_files_and_rolls_back_changed_web(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed={"web"}, bad_proxy=True)
    assert result.returncode != 0
    assert "inspect configuration recovery" in result.stderr
    assert installed.read_text() == image_env(previous)
    assert (installed.parent / "compose.yml").read_text() == "original-compose\n"
    assert (installed.parent / "release.sh").read_text() == "original-release\n"
    assert (
        installed.parent / "caddy/predict.Caddyfile"
    ).read_text() == "original-proxy\n"
    assert sum(line == "systemctl reload caddy" for line in commands) == 2
    assert sum(" up " in line and line.endswith(" web") for line in commands) == 2
    assert "cleanup-images" not in commands


def test_archive_health_failure_is_a_failed_release_even_after_rollback(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed={"archive"}, bad_archive=True)
    assert result.returncode != 0
    assert "candidate archive failed its health check" in result.stderr
    assert "Restored the previous images" in result.stderr
    rollouts = [
        line for line in commands if " up " in line and line.endswith(" archive")
    ]
    assert len(rollouts) == 2
    assert all("--wait --wait-timeout 180" in line for line in rollouts)
    assert installed.read_text() == image_env(previous)
    assert not any(line.startswith("systemctl") for line in commands)


def test_host_release_keeps_its_log_and_finishes_after_disconnect(tmp_path):
    result = subprocess.run(
        [
            "bash",
            "-c",
            """
source "$1"
release() {
    kill -HUP 0
    echo 'Previous images restored after failed health check.'
    return 1
}
run_release
""",
            "fixture",
            str(RELEASE),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        start_new_session=True,
        timeout=10,
    )
    assert result.returncode != 0
    assert "Previous images restored" in (tmp_path / "last-release.log").read_text()


def test_reused_unhealthy_service_cannot_produce_success(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed=set(), unhealthy_reused="web")
    assert result.returncode != 0
    assert "Configured service is not healthy: web" in result.stderr
    assert installed.read_text() == image_env(previous)
    assert not any(line.startswith("systemctl") for line in commands)
    assert "cleanup-images" not in commands


@pytest.mark.parametrize("failure", ["", "restart", "unhealthy", "proxy"])
def test_web_compose_change_never_restarts_collector_on_failure_or_rollback(
    release_host, failure
):
    previous, _, installed, image_env, run = release_host
    result, commands = run(
        changed={"web"},
        fast=True,
        managed_changed=True,
        database_fault=failure,
        bad_proxy=failure == "proxy",
        unhealthy_reused="collector" if failure == "unhealthy" else "",
    )
    assert (result.returncode == 0) == (not failure), result.stderr
    assert any(" up -d --wait --no-recreate db" in c for c in commands)
    assert sum(" up " in c and c.endswith(" web") for c in commands) == (
        2 if failure else 1
    )
    assert not any(
        " stop " in c or (" up " in c and c.endswith((" collector", " archive")))
        for c in commands
    )
    if failure:
        assert installed.read_text() == image_env(previous)
        assert "PREDICT_RELEASE_DEPLOYED" not in result.stderr


@pytest.mark.parametrize(
    "change",
    [
        "collector",
        "db",
        "shared",
        "drift",
        "archive",
        "missing",
        "unapplied",
        "unmarked",
        "unverified",
    ],
)
def test_automatic_release_refuses_unsafe_collection_replacement(release_host, change):
    previous, _, installed, image_env, run = release_host
    if change == "unmarked":
        installed.with_name("collection-enabled").unlink()
    if change == "unverified":
        installed.with_name("applied-archive-env").unlink()
    if change == "unapplied":
        installed.with_name("compose.yml").write_text("edited\n")
    if change == "missing":
        installed.unlink()
    if change == "drift":
        installed.with_name("applied-compose.yml").write_text("other\n")
    if change == "archive":
        installed.with_name("applied-archive-env").write_text("prior\n")
    result, commands = run(
        changed={"web", "collector"} if change == "collector" else {"web"},
        fast=True,
        database_change=change == "db",
        database_fault=change,
        managed_changed=change == "shared",
        db_config_change=change == "shared",
    )
    assert result.returncode != 0
    assert "Collection continuity unavailable" in result.stderr
    assert not any(" stop " in c or " up " in c or " pg_dump " in c for c in commands)
    if change == "missing":
        assert not installed.exists()
    else:
        assert installed.read_text() == image_env(previous)
    assert "PREDICT_RELEASE_DEPLOYED" not in result.stderr


def collector_permit(installed, reservation="interrupted"):
    root = installed.parent
    ledger = root / "state/predict-odds/sportsgameodds-ledger.sqlite3"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    if reservation != "missing":
        db = sqlite3.connect(ledger, isolation_level=None)
        try:
            db.execute("CREATE TABLE sgo_object_reservation(status text)")
            db.execute("INSERT INTO sgo_object_reservation VALUES (?)", (reservation,))
        finally:
            db.close()
    shutil.copyfile(RELEASE, root / "release.sh")
    shutil.copyfile(root / "bundle/predict.Caddyfile", root / "caddy/predict.Caddyfile")
    path = installed.with_name("collector-replacement.once")
    path.write_text(f"{SHA}\nfixture-collector sha256:{42:064d} running first\n")
    path.chmod(0o600)
    return path


@pytest.mark.parametrize(
    "fault", ["", "startup", "proxy", "restart", "stale", "archive", "wrong-image"]
)
def test_collector_window_is_consumed_once_after_other_roles(release_host, fault):
    previous, candidate, installed, image_env, run = release_host
    permit = collector_permit(installed)
    if fault == "proxy":
        installed.with_name("caddy").joinpath("predict.Caddyfile").write_text("other")
    result, commands = run(
        changed=set(ROLES),
        fast=True,
        database_fault=fault,
        bad_proxy=fault == "proxy",
        bad_archive=fault == "archive",
        tip_sequence=[SHA, SHA, "b" * 40 if fault == "stale" else SHA],
    )
    assert (result.returncode == 0) == (not fault), result.stderr
    assert installed.read_text() == image_env(previous if fault else candidate)
    started = fault in ("", "startup", "wrong-image")
    assert permit.exists() != started
    assert ("PREDICT_COLLECTOR_MAINTENANCE_STARTED" in result.stderr) == started
    updates = [
        line.split("180 ")[-1] for line in commands if " up " in line and "180 " in line
    ]
    if started:
        assert updates[:3] == ["web", "archive", "collector"]
        assert updates[3:] == (["web collector archive"] if fault else [])
        if fault:
            retry, retried = run(changed=set(ROLES), fast=True)
            assert retry.returncode != 0 and not any(" up " in c for c in retried)
    else:
        assert all("collector" not in update for update in updates)
    assert not any(" migrate" in c or " stop " in c for c in commands)


@pytest.mark.parametrize(
    "fault",
    [
        "held",
        "overrun",
        "paper",
        "missing",
        "revision",
        "worker",
        "expired",
        "future",
        "unsafe",
        "link",
        "config",
        "database",
        "late",
        "unhealthy",
    ],
)
def test_collector_window_rejects_drift(release_host, fault):
    previous, _, installed, image_env, run = release_host
    permit = collector_permit(installed, fault)
    if fault == "revision":
        permit.write_text(permit.read_text().replace(SHA, "b" * 40))
    if fault == "worker":
        permit.write_text(permit.read_text().replace("first", "other"))
    if fault == "expired":
        os.utime(permit, (1, 1))
    if fault == "future":
        os.utime(permit, (4102444800, 4102444800))
    if fault == "unsafe":
        permit.chmod(0o644)
    if fault == "link":
        original = permit.rename(permit.with_name("other"))
        permit.symlink_to(original)
    if fault == "config":
        installed.with_name("applied-archive-env").write_text("changed")
    result, commands = run(
        fast=True,
        changed=set(ROLES),
        database_change=fault == "database",
        database_fault=fault,
        unhealthy_reused="collector" if fault == "unhealthy" else "",
    )
    assert result.returncode != 0
    if fault in ("paper", "held", "overrun", "missing"):
        assert not any(" up " in c and c.endswith(" collector") for c in commands)
        assert "Collector maintenance preconditions changed" in result.stderr
    else:
        assert not any(
            " stop " in c or (" up " in c and not c.endswith(" db")) for c in commands
        )
    assert permit.exists() and installed.read_text() == image_env(previous)


def test_compose_change_quiesces_writers_before_database_reconfiguration(release_host):
    _, _, installed, _, run = release_host
    result, commands = run(changed=set(), managed_changed=True, db_config_change=True)
    assert result.returncode == 0, result.stderr
    stops = [i for i, line in enumerate(commands) if " stop " in line]
    db = next(
        i for i, line in enumerate(commands) if " up " in line and line.endswith(" db")
    )
    assert len(stops) == 2 and max(stops) < db
    assert (installed.parent / "compose.yml").read_text() == "candidate-compose\n"


@pytest.mark.parametrize(
    "fault",
    ["", "unknown", "digest", "role", "pin", "lock", "volume", "symlink", "candidate"],
)
def test_checked_v2_upgrade_installs_only_the_guard_and_stops(release_host, fault):
    previous, candidate, installed, _, run = release_host
    root = installed.parent
    old = root / "release.sh"
    guard = run_path(str(ROOT / "deploy/managed-config.py"))
    if source := os.environ.get("PREDICT_PRE_DATABASE_RELEASE"):
        predecessor = Path(source).read_bytes()
        assert sha256(predecessor).hexdigest() == guard["OLD_HANDLER"]
    else:
        # Portable old invocation. The legacy handler did not capture stdout.
        predecessor = (
            RELEASE.read_text()
            .replace(
                ' --database-transition --collector-drain > "$staging/db-images"', ""
            )
            .encode()
        )
    old.write_bytes(predecessor)
    managed = root / "bundle/managed-config.py"
    managed.write_text(
        managed.read_text()
        .replace(guard["OLD_HANDLER"], sha256(predecessor).hexdigest())
        .replace('HOST_ROOT = Path("/srv/predict")', "HOST_ROOT = Path.cwd()")
        .replace("info.st_uid != 0", "info.st_uid != os.getuid()")
        .replace(guard["DATABASE_CHANGE"][0], POSTGRES_PREFIX + "1" * 64)
        .replace(
            guard["DATABASE_CHANGE"][1],
            POSTGRES_PREFIX + ("3" if fault == "pin" else "2") * 64,
        )
    )
    if fault == "lock" or not shutil.which("flock"):
        flock = root / "bin/flock"
        flock.write_text(
            "#!/bin/sh\n"
            + (
                "exit 0\n"
                if fault == "lock"
                else "exec python3 -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX)'\n"
            )
        )
        flock.chmod(0o755)
    if fault == "unknown":
        old.write_bytes(predecessor + b"# unknown\n")
    if fault == "symlink":
        old.rename(root / "original")
        old.symlink_to(root / "original")
    if fault == "candidate":
        (root / "bundle/release.sh").write_bytes(RELEASE.read_bytes() + b"# unknown\n")
    before = (installed.read_bytes(), old.read_bytes())
    checksum = sha256(RELEASE.read_bytes()).hexdigest()
    assert checksum == guard["DATABASE_HANDLER"]
    refs = previous if fault == "role" else candidate
    binding = " ".join([SHA, "0" * 64 if fault == "digest" else checksum, *refs])
    result, commands = run(
        changed=set(ROLES),
        database_change=True,
        release_script=old,
        bad_managed=fault == "volume",
        guard_request=f"predict-guard-v1 {binding}\n",
    )
    assert result.returncode == 1
    assert not any(
        " up " in c or " stop " in c or " pg_dump " in c or " run " in c
        for c in commands
    )
    assert installed.read_bytes() == before[0]
    assert (root / "compose.yml").read_text() == "original-compose\n"
    assert (root / "caddy/predict.Caddyfile").read_text() == "original-proxy\n"
    assert "PREDICT_RELEASE_DEPLOYED" not in result.stderr
    if fault:
        assert old.read_bytes() == before[1]
        assert "PREDICT_DATABASE_GUARD_INSTALLED" not in result.stderr
        return
    assert result.stderr.splitlines()[-2:] == [
        f"PREDICT_DATABASE_GUARD_INSTALLED {binding}",
        "Managed host configuration validation failed; no services or installed configuration changed.",
    ], result.stderr
    assert old.read_bytes() == RELEASE.read_bytes()
    result, commands = run(changed=set(ROLES), database_change=True, release_script=old)
    assert result.returncode == 0, result.stderr
    assert "PREDICT_RELEASE_DEPLOYED" in result.stderr
    assert any(" pg_dump " in c for c in commands)


@pytest.mark.parametrize("predecessor", ["PRE_CONTINUITY_HANDLER", "PRE_DRAIN_HANDLER"])
def test_installed_handler_upgrades_guard_then_refuses_active_replacement(
    release_host, predecessor
):
    previous, candidate, installed, image_env, run = release_host
    root = installed.parent
    old = root / "release.sh"
    guard = run_path(str(ROOT / "deploy/managed-config.py"))
    if source := os.environ.get(
        "PREDICT_" + predecessor.replace("_HANDLER", "_RELEASE")
    ):
        old.write_bytes(Path(source).read_bytes())
        assert sha256(old.read_bytes()).hexdigest() == guard[predecessor]
    else:
        option = " --continuity" if predecessor == "PRE_DRAIN_HANDLER" else ""
        old.write_text(RELEASE.read_text().replace(" --collector-drain", option))
    managed = root / "bundle/managed-config.py"
    managed.write_text(
        managed.read_text()
        .replace(guard[predecessor], sha256(old.read_bytes()).hexdigest())
        .replace('HOST_ROOT = Path("/srv/predict")', "HOST_ROOT = Path.cwd()")
        .replace("info.st_uid != 0", "info.st_uid != os.getuid()")
    )
    if not shutil.which("flock"):
        (root / "bin/flock").write_text(
            "#!/bin/sh\nexec python3 -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX)'\n"
        )
    binding = " ".join([SHA, guard["DATABASE_HANDLER"], *candidate])
    result, commands = run(
        changed=set(ROLES),
        fast=True,
        release_script=old,
        guard_request=f"predict-guard-v1 {binding}\n",
    )
    assert result.returncode == 1
    assert result.stderr.splitlines()[-2:] == [
        f"PREDICT_DATABASE_GUARD_INSTALLED {binding}",
        "Managed host configuration validation failed; no services or installed configuration changed.",
    ], result.stderr
    assert old.read_bytes() == RELEASE.read_bytes()
    assert not any(" up " in c or " stop " in c or " run " in c for c in commands)
    result, commands = run(changed=set(ROLES), fast=True, release_script=old)
    assert result.returncode == 1
    assert "Collection continuity unavailable" in result.stderr
    assert not any(" up " in c or " stop " in c for c in commands)
    assert installed.read_text() == image_env(previous)


def test_database_pin_requires_updated_host_handler_before_service_changes(
    release_host,
):
    _, _, installed, _, run = release_host
    old = installed.with_name("release.sh")
    # Reproduce the earlier protocol v2 invocation of the incoming validator.
    if previous_handler := os.environ.get("PREDICT_PRE_DATABASE_RELEASE"):
        old.write_bytes(Path(previous_handler).read_bytes())
    else:
        old.write_text(
            RELEASE.read_text().replace(" --database-transition --collector-drain", "")
        )
    result, commands = run(changed={"web"}, database_change=True, release_script=old)
    assert result.returncode != 0
    assert "bootstrap-release.sh" in result.stderr
    assert not any(" up " in c or " stop " in c or " pg_dump " in c for c in commands)

    # Require the database guard even if the old parser already accepts v2.
    old.write_text("RELEASE_PROTOCOL_VERSION=2\n")
    assert (
        bootstrap_release(old, old, sha256(old.read_bytes()).hexdigest()).returncode
        != 0
    )
    assert (
        bootstrap_release(
            old, RELEASE, sha256(RELEASE.read_bytes()).hexdigest()
        ).returncode
        == 0
    )
    result, _ = run(changed={"web"}, database_change=True, release_script=old)
    assert result.returncode == 0, result.stderr


def test_current_host_consumes_guard_request_without_extra_handoff(release_host):
    _, candidate, _, _, run = release_host
    binding = " ".join([SHA, sha256(RELEASE.read_bytes()).hexdigest(), *candidate])
    result, commands = run(
        changed=set(ROLES),
        database_change=True,
        guard_request=f"predict-guard-v1 {binding}\n",
        fast=False,
    )
    assert result.returncode == 0, result.stderr
    assert "PREDICT_DATABASE_GUARD_INSTALLED" not in result.stderr
    assert result.stderr.count("PREDICT_RELEASE_DEPLOYED") == 1
    assert sum(" pg_dump " in c for c in commands) == 1


@pytest.mark.parametrize("pending", [0, 2])
def test_database_pin_validates_dump_before_switch_and_preserves_disabled_roles(
    release_host, pending
):
    _, _, installed, _, run = release_host
    installed.with_name("collection-enabled").unlink()
    installed.with_name("archive.env").unlink()
    result, commands = run(
        changed={"web"}, database_change=True, fast=not pending, pending=pending
    )
    assert result.returncode == 0, result.stderr
    stop = next(i for i, c in enumerate(commands) if " stop " in c and "web" in c)
    (dump,) = [i for i, c in enumerate(commands) if " pg_dump " in c]
    verify = next(i for i, c in enumerate(commands) if " pg_restore " in c)
    db = next(i for i, c in enumerate(commands) if " up " in c and c.endswith(" db"))
    assert stop < dump < verify < db
    assert not any(
        " up " in c and c.endswith((" collector", " archive")) for c in commands
    )
    assert "PREDICT_DATABASE_VERIFIED " + POSTGRES_PREFIX + "2" * 64 in result.stderr
    assert installed.with_name("running-db").read_text().strip() == f"sha256:{2:064d}"


@pytest.mark.parametrize("fault", ["drift", "pull", "dump"])
def test_database_pin_preparation_failure_preserves_original_database(
    release_host, fault
):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed={"web"}, database_change=True, database_fault=fault)
    assert result.returncode != 0
    assert not any(" up " in c and c.endswith(" db") for c in commands)
    if fault == "dump":
        assert not list((installed.parent / "backups").glob("*.dump"))
        assert any(" start " in c or " up " in c for c in commands)
    else:
        assert not any(" stop " in c for c in commands)
    assert installed.read_text() == image_env(previous)


@pytest.mark.parametrize(
    "fault",
    ["startup", "identity", "cluster", "schema", "auth", "web", "archive", "proxy"],
)
def test_database_pin_failure_restores_database_before_previous_roles(
    release_host, fault
):
    previous, _, installed, image_env, run = release_host
    result, commands = run(
        changed=set(ROLES),
        database_change=True,
        database_fault=fault,
        split_roles=fault == "auth",
        unhealthy_reused="web" if fault == "web" else "",
        bad_archive=fault == "archive",
        bad_proxy=fault == "proxy",
    )
    assert result.returncode != 0
    assert "PREDICT_RELEASE_DEPLOYED" not in result.stderr
    assert installed.read_text() == image_env(previous)
    assert installed.with_name("running-db").read_text().strip() == f"sha256:{1:064d}"
    switches = [i for i, c in enumerate(commands) if " up " in c and c.endswith(" db")]
    assert len(switches) == 2
    candidate, prior = switches
    assert any(" stop " in c and "web" in c for c in commands[candidate:prior])
    restore = next(i for i, c in enumerate(commands) if i > prior and " up " in c)
    assert commands[restore].endswith(" web collector archive")
    assert any("python -c" in c for c in commands[prior:restore])
    assert "active " + " ".join(previous) in commands[restore:]
    if fault == "web":
        assert "Restored the previous images" not in result.stderr
    else:
        assert "Restored the previous images" in result.stderr


def test_database_pin_blocks_roles_when_database_restore_is_unverified(release_host):
    _, _, _, _, run = release_host
    result, commands = run(
        changed=set(ROLES),
        database_change=True,
        database_fault="rollback",
        bad_archive=True,
    )
    assert result.returncode != 0
    assert "Restored the previous images" not in result.stderr
    assert "PREDICT_RELEASE_DEPLOYED" not in result.stderr
    assert [c for c in commands if " up " in c][-1].endswith(" db")


def test_database_pin_with_failed_committed_migration_keeps_writers_off(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(
        changed=set(ROLES),
        database_change=True,
        pending=1,
        migration_failure_after_commit=True,
    )
    assert result.returncode != 0
    assert "Database recovery is unverified" in result.stderr
    assert "Restored the previous images" not in result.stderr
    assert not any(" start " in c or " up -d --no-deps " in c for c in commands)
    assert sum(" pg_dump " in c for c in commands) == 1
    assert installed.read_text() == image_env(previous)


def test_database_pin_rollback_leaves_disabled_roles_off(release_host):
    _, _, installed, _, run = release_host
    installed.with_name("collection-enabled").unlink()
    installed.with_name("archive.env").unlink()
    result, commands = run(changed={"web"}, database_change=True, bad_web=True)
    assert result.returncode != 0
    assert "Restored the previous images" in result.stderr
    assert [c.split()[-1] for c in commands if " up " in c] == [
        "db",
        "web",
        "db",
        "web",
    ]


def test_cleanup_failure_is_a_maintenance_warning_after_verified_install(release_host):
    _, _, installed, _, run = release_host
    result, commands = run(changed={"web"}, cleanup_failure=True)
    assert result.returncode == 0, result.stderr
    assert "Maintenance warning" in result.stderr
    assert (
        installed.parent / "caddy/predict.Caddyfile"
    ).read_text() == "candidate-proxy\n"
    assert commands[-1] == "cleanup-images"


def test_managed_caddy_staging_requires_one_known_import(tmp_path):
    stage = run_path(str(ROOT / "deploy/managed-config.py"))["stage_caddy"]
    main, site, destination = (
        tmp_path / name for name in ("Caddyfile", "site", "candidate")
    )
    site.touch()
    main.write_text(
        "{\n    email owner@example.invalid\n}\nimport /etc/caddy/predict.Caddyfile\n"
    )
    stage(main, site, destination)
    assert 'import "' + str(site) + '"' in destination.read_text()
    main.write_text("import /etc/caddy/unmanaged.Caddyfile\n")
    with pytest.raises(ValueError, match="exactly once"):
        stage(main, site, destination)


def test_managed_paper_mount_is_optional_and_private_to_web(tmp_path):
    validate = run_path(str(ROOT / "deploy/managed-config.py"))[
        "validate_paper_credentials"
    ]
    key_mount = dict(
        type="bind",
        source=str(tmp_path / "novig-paper"),
        target="/run/predict-novig-paper",
        read_only=True,
    )
    services = {
        "web": {"volumes": [key_mount]},
        "collector": {},
        "archive": {},
        "db": {},
    }
    validate(services, tmp_path)
    key_mount["read_only"] = False
    with pytest.raises(ValueError, match="read-only web mount"):
        validate(services, tmp_path)
    key_mount["read_only"] = True
    services["collector"]["environment"] = {
        "NOVIG_PAPER_TRADING_KEY_FILE": "/run/predict-novig-paper/trading.pem"
    }
    with pytest.raises(ValueError, match="private to Predict web"):
        validate(services, tmp_path)


def test_managed_owner_proxy_requires_permissioned_host_paths(tmp_path, monkeypatch):
    import pwd
    import stat
    from types import SimpleNamespace

    module = run_path(str(ROOT / "deploy/managed-config.py"))
    validate = module["owner_proxy_permissions"]
    monkeypatch.setattr(
        pwd, "getpwnam", lambda _: SimpleNamespace(pw_uid=999, pw_gid=983)
    )
    nodes = {
        Path("/run/predict-owner-proxy"): (stat.S_IFDIR | 0o2750, 10001, 983),
        Path("/run/predict-caddy-admin"): (stat.S_IFDIR | 0o700, 999, 983),
        Path("/run/predict-caddy-admin/admin.sock"): (stat.S_IFSOCK | 0o755, 999, 983),
        tmp_path / "owner-auth": (stat.S_IFDIR | 0o700, 10001, 10001),
        tmp_path / "owner-auth/predict-auth": (stat.S_IFREG | 0o400, 10001, 10001),
    }

    def metadata(path):
        mode, uid, gid = nodes[path]
        return SimpleNamespace(st_mode=mode, st_uid=uid, st_gid=gid)

    monkeypatch.setattr(Path, "lstat", metadata)
    validate(tmp_path)
    for path, (mode, uid, gid) in list(nodes.items()):
        nodes[path] = (mode, uid, gid + 1)
        with pytest.raises(ValueError, match="permissioned owner proxy"):
            validate(tmp_path)
        nodes[path] = (mode, uid, gid)


@pytest.mark.parametrize(
    "fault",
    [
        "",
        "no-owner",
        "drain",
        "confirm",
        "paper",
        "held",
        "overrun",
        "publication",
        "main",
        "controls",
        "killed",
        "startup",
        "wrong-image",
        "late-health",
    ],
)
def test_automatic_drained_replacement(release_host, fault):
    previous, candidate, installed, image_env, run = release_host
    root = installed.parent
    permit = collector_permit(
        installed, fault if fault in ("held", "overrun") else "resolved"
    )
    permit.unlink()
    (root / "capable").touch()
    db = sqlite3.connect(
        root / "state/predict-odds/sportsgameodds-ledger.sqlite3", isolation_level=None
    )
    try:
        db.execute("CREATE TABLE sgo_working_publication(id int)")
        if fault == "publication":
            db.execute("INSERT INTO sgo_working_publication VALUES (1)")
    finally:
        db.close()
    result, commands = run(
        changed=set(ROLES),
        fast=True,
        database_fault=fault,
        tip_sequence=[SHA, SHA, SHA, "b" * 40 if fault == "main" else SHA],
    )
    assert (result.returncode == 0) == (not fault), result.stderr
    assert installed.read_text() == image_env(previous if fault else candidate)
    assert ("PREDICT_RELEASE_DEPLOYED" in result.stderr) == (not fault)
    stop = [
        i for i, c in enumerate(commands) if c == "stop --timeout 120 fixture-collector"
    ]
    if fault == "no-owner":
        assert not any(" up " in c for c in commands)
    if fault in ("", "controls", "killed", "startup", "wrong-image", "late-health"):
        assert len(stop) == (2 if fault == "late-health" else 1), result.stderr
        if fault == "wrong-image":
            assert "Inspect the affected services" in result.stderr
            assert "Restored the previous images" not in result.stderr
            return
        if fault == "late-health":
            assert any(
                "release_drain confirm " in c for c in commands[stop[0] : stop[1]]
            )
        assert any(" up " in c and c.endswith(" archive") for c in commands[: stop[0]])
        assert any("release_drain confirm " in c for c in commands[: stop[0]])
        assert "Verified new collector owner" in result.stderr
        if fault:
            assert "Restored the previous images" in result.stderr
    else:
        assert not stop
        assert not any(" up " in c and " collector" in c for c in commands)
        if fault != "no-owner":
            assert "Restored the previous images" in result.stderr
            assert "Verified new collector owner" not in result.stderr
        if fault not in ("no-owner", "drain"):
            assert any("release_drain cancel" in c for c in commands)
    assert not permit.exists()


def test_locked_packages_survive_retirement_and_reject_corruption(tmp_path):
    script = tmp_path / "packages.sh"
    shutil.copyfile(ROOT / "deploy/alpine/packages.sh", script)
    (tmp_path / "SHA256SUMS").write_text(
        f"{sha256(b'approved').hexdigest()}  signed.apk\n"
    )
    packages = tmp_path / "packages"
    packages.mkdir()
    (packages / "extra.apk").write_bytes(b"other")
    for name, body in {
        "wget": 'echo fetch >> ../calls\ntest -f ../available || exit 1\nprintf approved > "$6"',
        "apk": 'echo "$@" >> ../calls',
    }.items():
        tool = tmp_path / name
        tool.write_text("#!/bin/sh\n" + body + "\n")
        tool.chmod(0o755)

    def run():
        return subprocess.run(
            ["sh", script, "--install"],
            env={"PATH": f"{tmp_path}:{os.environ['PATH']}"},
        ).returncode

    available = tmp_path / "available"
    available.touch()
    assert run() == 0
    available.unlink()
    assert run() == 0
    (packages / "signed.apk").write_bytes(b"changed")
    assert run() == 3
    (packages / "signed.apk").unlink()
    assert run() == 2
    install = "add --no-network --no-cache ./signed.apk"
    assert (tmp_path / "calls").read_text().splitlines() == [
        "fetch",
        install,
        install,
        "fetch",
    ]
