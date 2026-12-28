"""Trusted root-only staging maintenance. No candidate scripts run on the host."""

from contextlib import closing
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import runpy
import select
import signal
import sqlite3
import subprocess
import sys
import time

ROOT = Path("/srv/predict")
JOB = Path(__file__).resolve().parent
MAIN = "4303a277962d44d8a42cabf09aac87b93aa53432"
ROLES = ("web", "collector", "archive")
# Known-good main release 52199991191. Retain these images independent of "previous".
PINNED = (
    "57d247f088e9d88e9fef2912e27a2cd70bfcfc0e486b828ef6fbe203e8f35bc3",
    "d974ceab0cd8bf72c8a64ef6603b93a5546c7f951c7545ff6a744ac45a87f117",
    "d9ebe4b2aff5268fac713f759d094687ccdecb9dbf5a813fadd736ccba667ab0",
)
GUARD = "215637b7c02bbf0c0bfe7943395f06148e1144ea63687187fe857c4338336deb"
BLOCK = b"#!/bin/sh\necho 'Staging evaluation in progress. Main handoff refused.' >&2\nexit 1\n"
CHANNEL = Path("staging-channel")
ACTIVE = CHANNEL / "active.json"
BARRIER = CHANNEL / "main-release.sh"
STATE = """SELECT json_build_object(
 'owner', (SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND granted
           AND classid=0 AND objid=120013 AND objsubid=1 AND database=(SELECT oid FROM pg_database WHERE datname=current_database())),
 'controls', (SELECT json_build_array(global_stopped, paused_sources) FROM data_runtime WHERE singleton),
 'dispatch', (SELECT dispatch FROM data_runtime WHERE singleton),
 'runtime', (SELECT runtime_id FROM data_runtime WHERE singleton),
 'pending', EXISTS(SELECT FROM availability_run WHERE stopped_at IS NULL)
 OR EXISTS(SELECT FROM availability_observation WHERE disposition IN ('pending','checking'))
 OR EXISTS(SELECT FROM verified_paper_attempt WHERE status IN ('waiting','checking'))
 OR EXISTS(SELECT FROM data_runtime_command WHERE state='pending')
 OR EXISTS(SELECT FROM execution_configuration WHERE state <> 'disarmed')
 OR EXISTS(SELECT FROM execution_order_intent WHERE state IN ('queued','open','partially_filled','needs_reconciliation')),
 'logical', (SELECT coalesce(sum(payload_bytes),0) FROM native_trading_snapshot),
 'board', (SELECT sum(pg_total_relation_size(oid)) FROM pg_class WHERE relnamespace='public'::regnamespace AND relname IN
 ('native_trading_offer','native_trading_snapshot','native_trading_book_summary','native_trading_sgo_game','native_trading_reference_pending')),
 'size', pg_database_size(current_database()))"""


def require(value, reason):
    if not value:
        raise ValueError(reason)


def stamp(event):
    print(datetime.now(timezone.utc).isoformat(), event, flush=True)


def digest(path):
    with Path(path).open("rb") as stream:
        value = sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
        return value.hexdigest()


def call(*cmd, env=None):
    return subprocess.check_output(
        cmd, env=env, text=True, stdin=subprocess.DEVNULL
    ).strip()


def docker(*args):
    return call("docker", *args)


def compose(config, *args):
    env = dict(os.environ)
    for role, image in config["images"].items():
        env[f"PREDICT_{role.upper()}_IMAGE"] = image["tag"]
    return call(
        "docker",
        "compose",
        "--project-directory",
        str(ROOT),
        "--env-file",
        "archive.env",
        "--env-file",
        "postgres-roles.env",
        "-f",
        str(JOB / config["file"]),
        "--profile",
        "collection",
        "--profile",
        "archive",
        *args,
        env=env,
    )


def state():
    command = docker(
        "exec",
        "predict-db-1",
        "psql",
        "-XqAt",
        "-v",
        "ON_ERROR_STOP=1",
        "-h",
        "/run/predict-postgres",
        "-p",
        "55432",
        "-U",
        "prediction_arb",
        "-d",
        "prediction_arb",
        "-c",
        "SET statement_timeout='3s'; " + STATE,
    )
    return json.loads(command)


def paid_idle(*, drain=False):
    """Preserve historical interrupted exposure. Never clear or retry a paid hold.

    Let the current owner finish a settled page before initiating maintenance.
    A page staged during shutdown is recoverable by worker.initialize().
    """
    ledger = Path("state/predict-odds/sportsgameodds-ledger.sqlite3").absolute()
    with closing(
        sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True, timeout=1)
    ) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        return (
            db.execute(
                """SELECT 1 FROM sgo_object_reservation
                   WHERE status IS NULL OR status NOT IN ('resolved','interrupted')
                   UNION ALL SELECT 1 FROM sgo_working_publication WHERE ? LIMIT 1""",
                (drain,),
            ).fetchone()
            is None
        )


def safe(snapshot, owners, target):
    require(
        snapshot["owner"] == owners
        and snapshot["controls"] is not None
        and not snapshot["pending"]
        and paid_idle(),
        "Ownership, paid work, commands or paper work unresolved",
    )
    if target["sha"] == MAIN:
        mib = 1024**2
        require(
            snapshot["size"] - snapshot["board"] < 4864 * mib
            and snapshot["board"] < 512 * mib
            and snapshot["logical"] < 384 * mib,
            "Main storage limits exceeded. Keep compatible images and reconcile before rollback",
        )
    else:
        gib = 1024**3
        require(
            snapshot["size"] - snapshot["board"] < 16 * gib
            and snapshot["board"] < 8 * gib
            and snapshot["logical"] < 4 * gib,
            "Hosted storage limits exceeded",
        )


def inspect(config):
    for role in ROLES:
        item = config["images"][role]
        image = json.loads(docker("image", "inspect", item["tag"]))[0]
        labels = image["Config"]["Labels"]
        require(
            image["Id"] == item["id"]
            and labels["dev.dock108.predict.role"] == role
            and labels["dev.dock108.predict.inputs"] == item["inputs"]
            and labels["org.opencontainers.image.revision"] == config["sha"],
            "Unexpected image identity: " + role,
        )


def identity(config):
    result = {}
    for role in (*ROLES, "db"):
        container = compose(config, "ps", "--all", "--quiet", role)
        require(
            re.fullmatch("[a-f0-9]{64}", container), "Expected one container per role"
        )
        image_id = (
            config["images"][role]["id"]
            if role != "db"
            else docker("image", "inspect", "--format", "{{.Id}}", config["db"])
        )
        details = docker(
            "inspect",
            "--format",
            "{{.Image}} {{.State.Status}} {{.State.Health.Status}} {{.State.StartedAt}}",
            container,
        )
        require(
            details.startswith(image_id + " running healthy "),
            "Unhealthy or unexpected " + role,
        )
        result[role] = container + " " + details
    return result


def manifest(config):
    return "".join(
        f"PREDICT_{role.upper()}_IMAGE={config['images'][role]['tag']}\n"
        for role in ROLES
    ).encode()


def pin_channel(write):
    handler = Path("release.sh")
    if not BARRIER.exists():
        require(digest(handler) == GUARD, "Unknown deployment guard")
        write(BARRIER, handler.read_bytes(), 0o700)
    require(digest(BARRIER) == GUARD, "Unverified main guard backup")
    if digest(handler) == GUARD:
        write(handler, BLOCK, 0o755)
    require(handler.read_bytes() == BLOCK, "Deployment channel mismatch")
    # A pre-bootstrap invocation might be waiting behind this lock with the old script.
    for proc in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            argv = proc.read_bytes().split(b"\0")
        except ProcessLookupError:
            continue
        except FileNotFoundError:
            continue
        require(
            not any(
                arg.endswith(b"/release.sh") or arg == b"release.sh" for arg in argv
            ),
            "Release command already in progress. Reconcile before continuing",
        )


def permit(request, incarnation, packet, channel):
    # Bind the exact preflight under lock to one online launcher confirmation.
    body = json.dumps(
        [packet, request, incarnation, time.time_ns()], sort_keys=True
    ).encode()
    challenge = sha256(body).hexdigest()
    path = JOB / "permit"
    with path.open("xb") as stream:
        stream.write(body)
    started = time.monotonic()
    print("READY", challenge, file=channel, flush=True)
    require(
        select.select([sys.stdin], [], [], 900)[0]
        and sys.stdin.readline() == challenge + "\n"
        and time.monotonic() - started <= 900
        and path.read_bytes() == body,
        "Expired or interrupted handoff",
    )
    path.rename(JOB / "consumed")


def verify_schema(config):
    require(
        compose(
            config,
            "run",
            "--rm",
            "--pull",
            "never",
            "--no-deps",
            "-T",
            "web",
            "python",
            "-m",
            "app.storage",
            "migration-status",
        )
        == "0",
        "Incompatible schema. Use the guarded migration route",
    )


def fence(config):
    stamp("Stopping collector")
    compose(config, "stop", "collector")
    require(
        not compose(config, "ps", "--status", "running", "--quiet", "collector"),
        "Collector still running",
    )
    stamp("Collector stopped")


def start(config, controls, managed):
    compose(
        config,
        "up",
        "-d",
        "--no-deps",
        "--pull",
        "never",
        "--wait",
        "--wait-timeout",
        "180",
        "web",
        "archive",
    )
    managed["owner_proxy_probe"]()
    stopped = state()
    safe(stopped, 0, config)
    require(stopped["controls"] == controls, "Controls changed during replacement")
    stamp("Starting collector")
    compose(
        config,
        "up",
        "-d",
        "--no-deps",
        "--pull",
        "never",
        "--wait",
        "--wait-timeout",
        "180",
        "collector",
    )
    roles = identity(config)
    observed = state()
    require(
        observed["owner"] == 1
        and observed["controls"] == controls
        and not (controls[0] and observed["dispatch"]),
        "Runtime authority or controls changed",
    )
    stamp("Roles healthy, collector owns runtime lock")
    return roles


def publish(config, write):
    body = (JOB / config["file"]).read_bytes()
    write("compose.yml", body, 0o600)
    write("applied-compose.yml", body, 0o600)
    write("current-images.env", manifest(config), 0o600)
    write(ACTIVE, json.dumps(config, sort_keys=True).encode(), 0o600)


def transition(before, target, snapshot, managed):
    write = managed["atomic_write"]
    try:
        fence(before)
        stopped = state()
        safe(stopped, 0, target)
        require(stopped["controls"] == snapshot["controls"], "Stop or pause changed")
        roles = start(target, snapshot["controls"], managed)
        publish(target, write)
        if target.get("registry"):
            inspect(target)
            require(
                Path("current-images.env").read_bytes() == manifest(target)
                and Path("compose.yml").read_bytes()
                == Path("applied-compose.yml").read_bytes()
                == (JOB / target["file"]).read_bytes()
                and roles == identity(target),
                "Registry handoff readback failed",
            )
        return roles
    except Exception:
        stamp("Replacement failed. Checking authority before restoring incumbent")
        # Never start another owner while one is running. Never restore a database dump.
        running = compose(target, "ps", "--status", "running", "--quiet", "collector")
        if running:
            observed = state()
            require(observed["owner"] in (0, 1), "Unexpected concurrent owner")
            safe(observed, observed["owner"], before)
            fence(target)
        stopped = state()
        safe(stopped, 0, before)
        verify_schema(before)
        start(before, stopped["controls"], managed)
        publish(before, write)
        stamp("Restored and verified incumbent")
        raise


def pinned_target(request):
    main = dict(file="main.yml", sha=MAIN, images={})
    for role, pinned in zip(ROLES, PINNED, strict=True):
        tag = "ghcr.io/dock108dev/predict@sha256:" + pinned
        main["images"][role] = dict(
            tag=tag,
            id=docker("image", "inspect", "--format", "{{.Id}}", tag),
            inputs=request["main_inputs"][role],
        )
    inspect(main)
    return main


def registry_target(request):
    images = request["images"]
    require(set(images) == set(ROLES), "Incomplete role set")
    for role, item in images.items():
        tag = item["tag"]
        require(
            re.fullmatch(r"ghcr[.]io/dock108dev/predict@sha256:[a-f0-9]{64}", tag)
            and item["inputs"] == request["main_inputs"][role],
            "Expected checked registry digest",
        )
        # A runner's config ID and the local engine's image ID may differ.
        # Bind the local ID via a real pull by digest, never via a tag.
        image = json.loads(docker("image", "inspect", tag))[0]
        require(tag in image["RepoDigests"], "Missing local registry digest")
        item["id"] = image["Id"]
    return dict(file="main.yml", sha=request["main"], images=images, registry=True)


def restore_authority(target, write):
    require(
        Path("release.sh").read_bytes() == BLOCK
        and digest(BARRIER) == GUARD
        and json.loads(ACTIVE.read_bytes()) == target,
        "Guard or release changed",
    )
    # The release handler is the last write. On failure the verified main
    # services can stay up behind the block until an operator reconciles.
    ACTIVE.rename(JOB / "promoted.json")
    write("release.sh", BARRIER.read_bytes(), 0o755)
    require(digest("release.sh") == GUARD, "Main guard restoration uncertain")


def execute(request, packet, channel):
    managed = runpy.run_path(str(JOB / "managed-config.py"))
    promoting = request["action"] == "promote"
    require(
        (request["main"] == MAIN and request["action"] in ("install", "rollback"))
        or (
            promoting
            and request["main"] != MAIN
            and request["staging"] == "7e9664c1c161357d639acd1451b908d2c8bfb876"
        ),
        "Unexpected channel",
    )
    require(
        Path("collection-enabled").is_file()
        and not Path("collector-replacement.once").exists()
        and Path("archive.env").is_file()
        and Path("postgres-roles.env").is_file(),
        "Unexpected service authority or outstanding maintenance permit",
    )
    for config, applied in (
        ("archive.env", "applied-archive-env"),
        ("postgres-roles.env", "applied-postgres-roles-env"),
    ):
        require(
            Path(applied).read_text().strip() == digest(config) + "  -",
            "Role environment drift",
        )
    require(
        digest("/etc/caddy/predict.Caddyfile")
        == "e7713f0e50333100f7ca5a28868f4bd698f9175d757e65c97734ed8669a56c4d",
        "Unexpected Caddy site",
    )
    if promoting:
        require(
            ACTIVE.is_file()
            and Path("release.sh").read_bytes() == BLOCK
            and digest(BARRIER) == GUARD,
            "Expected active staging guard and verified backup",
        )
        main = registry_target(request)
        before = json.loads(ACTIVE.read_bytes())
        require(
            before["file"] == "candidate.yml" and before["sha"] == request["staging"],
            "Expected installed staging revision",
        )
    else:
        main = pinned_target(request)
        before = json.loads(ACTIVE.read_bytes()) if ACTIVE.exists() else main
    require(
        before["sha"] == request["incumbent"]
        and Path("current-images.env").read_bytes() == manifest(before)
        and (JOB / before["file"]).read_bytes()
        == Path("compose.yml").read_bytes()
        == Path("applied-compose.yml").read_bytes(),
        "Installed manifest or incumbent differs from the request",
    )
    if request["action"] == "install":
        archive = JOB / "roles.tar.gz"
        require(digest(archive) == request["checksum"], "Image transfer mismatch")
        docker("image", "load", "--input", str(archive))
        target = dict(
            file="candidate.yml", sha=request["staging"], images=request["images"]
        )
    else:
        target = main
    for config in (before, target):
        inspect(config)
        config["expanded"] = json.loads(compose(config, "config", "--format", "json"))
    prior_db, new_db = managed["validate_compose"](
        target["expanded"], before["expanded"], ROOT
    )
    require(
        prior_db == new_db
        and managed["database_profile"](target["expanded"], ROOT) == "split",
        "Incompatible database or role transition",
    )
    for config in (before, target):
        del config["expanded"]
        config["db"] = prior_db
    managed["owner_proxy_probe"]()
    incarnation = identity(before)
    if promoting:
        verify_schema(before)
    verify_schema(target)
    for role in ROLES:
        result = compose(
            target,
            "run",
            "--rm",
            "--pull",
            "never",
            "--no-deps",
            "-T",
            role,
            "python",
            "-m",
            "app.storage",
            "verify-role",
        )
        require(
            json.loads(result)["role"] == "predict_" + role, "Database role mismatch"
        )
    permit(request, incarnation, packet, channel)
    require(incarnation == identity(before), "Incumbent changed")
    snapshot = state()
    safe(snapshot, 1, target)
    require(paid_idle(drain=True), "Wait for retained sportsbook publication")
    # Bootstrap only after all preflight checks and the fresh online permit.
    CHANNEL.mkdir(mode=0o700, exist_ok=True)
    pin_channel(managed["atomic_write"])
    stamp("Before " + json.dumps(snapshot))
    roles = transition(before, target, snapshot, managed)
    if promoting:
        restore_authority(target, managed["atomic_write"])
    receipt = dict(
        revision=target["sha"],
        roles=roles,
        nonce=request["nonce"],
        controls=snapshot["controls"],
    )
    managed["atomic_write"](JOB / "receipt.json", json.dumps(receipt).encode(), 0o600)
    stamp("Verified " + target["sha"])


def main():
    os.umask(0o077)
    require(
        os.geteuid() == 0
        and JOB.parent == ROOT
        and JOB.stat().st_uid == 0
        and JOB.stat().st_mode & 0o077 == 0,
        "Root-only administrative handoff required",
    )
    os.environ.clear()
    os.environ.update(PATH="/usr/sbin:/usr/bin:/sbin:/bin", HOME="/root")
    os.chdir(ROOT)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    packet = sys.argv[1]
    require(digest(JOB / "request.json") == packet, "Permit input mismatch")
    request = json.loads((JOB / "request.json").read_bytes())
    require(JOB.name == ".staging-" + request["nonce"], "Job mismatch")
    for name, expected in request["files"].items():
        require(digest(JOB / name) == expected, "Trusted input transfer mismatch")
    with (JOB / "log").open("x") as log, Path("deploy.lock").open("r+") as lock:
        channel = os.fdopen(os.dup(1), "w")
        os.dup2(log.fileno(), 1)
        os.dup2(log.fileno(), 2)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        execute(request, packet, channel)
        print("VERIFIED", (JOB / "receipt.json").read_text(), file=channel, flush=True)


if __name__ == "__main__":
    main()
