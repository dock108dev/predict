"""Rehearse an authenticated Predict dump in a new socket-only Docker sandbox.

Run from the checkout with locally loaded, trusted images. No DSN, existing
cluster, production configuration or host directory can be supplied.
"""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import time

from app.storage.database_roles import BOOTSTRAP, ROLES, WEB

ISOLATED = ("--platform", "linux/amd64", "--pull", "never", "--network", "none")
WEB_SANDBOX = (
    *ISOLATED, "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
)
ACCESS = (
    "-h",
    "/var/run/postgresql",
    "-p",
    "55432",
    "-U",
    BOOTSTRAP,
    "-d",
    "prediction_arb",
)
ROOT = Path(__file__).resolve().parents[1]
DIGEST = re.compile(r"[0-9a-f]{64}")
POSTGRES_PIN = r"postgres:16-bookworm@sha256:[0-9a-f]{64}"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


@contextmanager
def verified_file(path, expected):
    require(DIGEST.fullmatch(expected), "Expected an independently verified SHA-256")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        before = os.fstat(fd)
        require(
            stat.S_ISREG(before.st_mode) and before.st_size > 0,
            "Expected a regular file",
        )
        require(
            hashlib.file_digest(source, "sha256").hexdigest() == expected,
            "Digest mismatch",
        )
        source.seek(0)
        yield source
        after = os.fstat(fd)
        require(
            (before.st_ctime_ns, before.st_size) == (after.st_ctime_ns, after.st_size),
            "Input changed during rehearsal",
        )


def check_shard(path, digest):
    from app.storage.odds_archive_shards import (
        validate_shard,
        _read_zstd,
        MAX_RAW_BYTES,
        ZSTD_SUFFIX,
    )
    from deploy.offsite.odds import FEEDS

    feed, day = path.parts[-3:-1]
    require(
        feed in FEEDS and path.name.endswith(ZSTD_SUFFIX), "Unexpected archive path"
    )
    with verified_file(path, digest) as source:
        raw = _read_zstd(source, MAX_RAW_BYTES)
    rows = validate_shard(raw, path, feed, day)
    for row in rows:
        received = datetime.fromisoformat(row[6])
        require(
            received.utcoffset() is not None
            and received.astimezone(timezone.utc).date().isoformat() == day,
            "Receipt date mismatch",
        )
    return dict(feed=feed, day=day, rows=len(rows), sha256=digest)


def local_docker():
    # Resolve once, then explicitly pin the endpoint for every command.
    env = {
        k: v
        for k, v in os.environ.items()
        if k in ("HOME", "USER", "PATH", "DOCKER_CONTEXT")
    }
    endpoint = (
        os.environ.get("DOCKER_HOST")
        or subprocess.check_output(
            ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
            text=True,
            env=env,
        ).strip()
    )
    require(endpoint.startswith("unix:///"), "Use a trusted local Docker socket")
    env.pop("DOCKER_CONTEXT", None)

    def run(*args, password=None, postgres_password=None, stdout=subprocess.PIPE, **kwargs):
        runtime = dict(env)
        if password is not None:
            runtime["PREDICT_DB_PASSWORD"] = password
        if postgres_password is not None:
            runtime["POSTGRES_PASSWORD"] = postgres_password
        result = subprocess.run(
            ["docker", "--host", endpoint, *args],
            stdout=stdout,
            env=runtime,
            check=True,
            **kwargs,
        )
        if result.stdout is not None:
            return result.stdout.decode().strip()

    return run


def postgres_pin():
    pins = re.findall(
        rf"^\s*image: ({POSTGRES_PIN})$",
        (ROOT / "deploy/compose.yml").read_text(),
        re.M,
    )
    require(len(pins) == 1, "Expected one pinned PostgreSQL 16 image")
    return pins[0]


def image_id(run, image):
    identity = run("image", "inspect", "--format", "{{.Id}}", "--", image)
    require(identity.startswith("sha256:") and DIGEST.fullmatch(identity[7:]), "Invalid image ID")
    return identity


@contextmanager
def volume(run):
    identifier = run("volume", "create")
    require(DIGEST.fullmatch(identifier), "Unexpected Docker volume ID")
    try:
        yield identifier
    finally:
        run("volume", "rm", identifier)


@contextmanager
def database(run, pin, socket, *, data=None):
    # Only the image compatibility scenario reopens its own volume. The
    # recovery probe requires a fresh anonymous volume and a matching nonce.
    require(DIGEST.fullmatch(socket), "Unexpected socket volume ID")
    if data is not None:
        require(DIGEST.fullmatch(data) and data != socket, "Unexpected data volume ID")
    db = run(
        "run", "-d", *ISOLATED, "--shm-size", "256m",
        "-e", "POSTGRES_PASSWORD", "-e", f"POSTGRES_USER={BOOTSTRAP}",
        "-e", "POSTGRES_INITDB_ARGS=--locale=C --encoding=UTF8",
        "-v", socket + (":/var/run/postgresql" if data is None else ":/run/predict-postgres"),
        "-v", (data + ":" if data else "") + "/var/lib/postgresql/data",
        pin, "postgres", "-c", "listen_addresses=", "-c", "port=55432",
        "-c", ("predict.restore_sandbox=" + socket if data is None else
               "unix_socket_directories=/var/run/postgresql,/run/predict-postgres"),
        postgres_password=secrets.token_hex(32),
    )
    require(DIGEST.fullmatch(db), "Unexpected Docker container ID")
    try:
        yield db
    finally:
        run("rm", "-fv", db)


@contextmanager
def sandbox(run, pin):
    with volume(run) as socket, database(run, pin, socket) as db:
        yield db, socket


def stop(run, db):
    run("stop", "--timeout", "60", db)
    require(
        run("inspect", "--format", "{{.State.ExitCode}}", db) == "0",
        "Unclean shutdown",
    )


def restore_dump(run, db, source):
    # Replica mode is scoped to this one transaction, never application reads.
    run(
        "exec", "-i", "-e", "PGOPTIONS=-c session_replication_role=replica",
        db, "pg_restore", *ACCESS, "--single-transaction", "--exit-on-error",
        "--no-owner", "--no-privileges", stdin=source,
    )


def query(run, db, sql, **options):
    return run(
        "exec",
        "-i",
        db,
        "psql",
        "-XAtq",
        "-v",
        "ON_ERROR_STOP=1",
        *ACCESS,
        input=sql.encode(),
        **options,
    )


def ready(run, db):
    for _ in range(90):
        try:
            run(
                "exec",
                db,
                "grep",
                "-qx",
                "postgres",
                "/proc/1/comm",
                stderr=subprocess.DEVNULL,
            )
            version = query(
                run,
                db,
                "SELECT current_setting('server_version_num') WHERE current_setting('listen_addresses')=''",
                stderr=subprocess.DEVNULL,
            )
        except subprocess.CalledProcessError:
            require(
                run("inspect", "--format", "{{.State.Running}}", db) == "true",
                "Disposable PostgreSQL exited before readiness",
            )
            time.sleep(1)
            continue
        require(
            version.isdigit() and int(version) // 10000 == 16,
            "Unexpected server or network listener",
        )
        return version
    raise RuntimeError("Disposable PostgreSQL failed to start")


def app(run, socket, image, role, script=None, password=None, *, command=("-",)):
    access = ["--user", "0:0"] if role == BOOTSTRAP else ["-e", "PREDICT_DB_PASSWORD"]
    return run(
        "run",
        "--rm",
        "-i",
        *WEB_SANDBOX,
        *access,
        "--entrypoint",
        "python",
        "-v",
        socket + ":/run/predict-postgres:ro",
        "-e",
        "PREDICT_DB_SOCKET=/run/predict-postgres",
        "-e",
        f"PREDICT_DB_ROLE={role}",
        "-e",
        "RESTORE_SANDBOX=" + socket,
        image,
        "-B",
        *command,
        input=script,
        password=password,
    )


def split(run, db):
    passwords = {role: secrets.token_hex(32) for role in ROLES}
    query(
        run,
        db,
        "".join(
            f"ALTER ROLE {role} PASSWORD '{value}';\n"
            for role, value in passwords.items()
        ),
    )
    for name in ("hba", "ident"):
        source = ROOT / f"deploy/postgres-split-{name}.conf"
        run(
            "exec",
            "-i",
            "-u",
            "postgres",
            db,
            "sh",
            "-ec",
            f'cat > "$PGDATA/pg_{name}.conf"',
            input=source.read_bytes(),
        )
    require(
        query(run, db, "SELECT pg_reload_conf()") == "t", "Could not reload role policy"
    )
    return passwords


def verify_transition(checkpoint, application):
    before, after = (
        checkpoint["fingerprints"].copy(),
        application["fingerprints"].copy(),
    )
    require(
        application["pending"] == 0
        and application["migrations"]
        == checkpoint["migrations"] + checkpoint["pending"],
        "Unexpected migration count after restore",
    )
    # The probe checks every packaged checksum. Only an actual upgrade may
    # change the migration ledger, never the protected application records.
    if checkpoint["pending"]:
        del before["schema_migration"], after["schema_migration"]
    require(
        before == after and checkpoint["grades"] == application["grades"],
        "Protected records changed during restore",
    )


def rehearse(args):
    started = time.monotonic()
    report = dict(
        incident=args.incident.isoformat(), dump=args.sha256, postgres=postgres_pin()
    )
    report["shards"] = [check_shard(Path(path), digest) for path, digest in args.shard]
    with verified_file(args.dump, args.sha256) as source:
        run = local_docker()
        web = image_id(run, args.web)
        report["web"] = web
        with sandbox(run, report["postgres"]) as (db, socket):
            report["version"] = ready(run, db)

            checkpoint = time.monotonic()
            restore_dump(run, db, source)
            report["restore_seconds"] = round(time.monotonic() - checkpoint, 3)
            probe = (ROOT / "scripts/restore_checkpoint.py").read_bytes()
            client = partial(app, run, socket, web)
            report["checkpoint"] = json.loads(client(BOOTSTRAP, probe))
            passwords = split(run, db)

            def readback():
                return json.loads(client(WEB, probe, passwords[WEB]))

            first = readback()
            verify_transition(report["checkpoint"], first)
            report["application"] = first
            report["verified_seconds"] = round(time.monotonic() - started, 3)
            clocks = dict(
                heartbeat=first["controls"]["heartbeat_at"],
                price=first["published"],
                export=first["archive"]["exported"],
                observation=first["runs"][0]["latest"],
            )
            report["age_seconds"] = {
                name: (args.incident - datetime.fromisoformat(value)).total_seconds()
                if value
                else None
                for name, value in clocks.items()
            }
            require(
                all(
                    value is None or value >= 0
                    for value in report["age_seconds"].values()
                ),
                "Simulated incident predates recovered records",
            )
            # Exercise a misconfigured replacement without starting any services.
            refused = client(
                WEB,
                b"""
from app.storage.store import connect
import psycopg
try:
    with connect():
        raise RuntimeError("Unexpected successful login")
except psycopg.OperationalError as exc:
    if "password authentication failed" not in str(exc):
        raise
    print("denied")
""",
                secrets.token_hex(32),
            )
            require(refused == "denied", "Misconfigured web client did not fail closed")
            report["replacement_refused"] = True
            stop(run, db)
            run("start", db)
            ready(run, db)
            require(first == readback(), "Readback changed on restart")
            report["restart_verified"] = True
    report["elapsed_seconds"] = round(time.monotonic() - started, 3)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dump", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--web", required=True)
    parser.add_argument("--incident", required=True, type=datetime.fromisoformat)
    parser.add_argument(
        "--shard", action="append", nargs=2, metavar=("FILE", "SHA256"), required=True
    )
    args = parser.parse_args()
    require(
        args.incident.utcoffset() is not None, "Supply an incident time with offset"
    )
    print(json.dumps(rehearse(args), indent=2))


if __name__ == "__main__":
    main()
