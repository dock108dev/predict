"""Rehearse an authenticated Predict dump in a new socket-only Docker sandbox.

Run from the checkout with locally loaded, trusted images. No DSN, existing
cluster, production configuration or host directory can be supplied.
"""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import time

ISOLATED = ("--platform", "linux/amd64", "--pull", "never", "--network", "none")
ACCESS = (
    "-h",
    "/var/run/postgresql",
    "-p",
    "55432",
    "-U",
    "prediction_arb",
    "-d",
    "prediction_arb",
)
ROOT = Path(__file__).resolve().parents[1]
DIGEST = re.compile(r"[0-9a-f]{64}")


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
    )
    from deploy.offsite.odds import FEEDS

    feed, day = path.parts[-3:-1]
    require(
        feed in FEEDS and path.name.endswith(".jsonl.zst"), "Unexpected archive path"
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

    def run(*args, password=None, postgres_password=None, **kwargs):
        runtime = dict(env)
        if password is not None:
            runtime["PREDICT_DB_PASSWORD"] = password
        if postgres_password is not None:
            runtime["POSTGRES_PASSWORD"] = postgres_password
        result = subprocess.run(
            ["docker", "--host", endpoint, *args],
            stdout=subprocess.PIPE,
            env=runtime,
            check=True,
            **kwargs,
        )
        return result.stdout.decode().strip()

    return run


def postgres_pin():
    pins = re.findall(
        r"^\s*image: (postgres:16-bookworm@sha256:[0-9a-f]{64})$",
        (ROOT / "deploy/compose.yml").read_text(),
        re.M,
    )
    require(len(pins) == 1, "Expected one pinned PostgreSQL 16 image")
    return pins[0]


@contextmanager
def sandbox(run, pin):
    socket = run("volume", "create")
    require(DIGEST.fullmatch(socket), "Unexpected Docker volume ID")
    try:
        db = run(
            "run",
            "-d",
            *ISOLATED,
            "--shm-size",
            "256m",
            "-e",
            "POSTGRES_PASSWORD",
            "-e",
            "POSTGRES_USER=prediction_arb",
            "-e",
            "POSTGRES_INITDB_ARGS=--locale=C --encoding=UTF8",
            "-v",
            socket + ":/var/run/postgresql",
            "-v",
            "/var/lib/postgresql/data",
            pin,
            "postgres",
            "-c",
            "listen_addresses=",
            "-c",
            "port=55432",
            "-c",
            "predict.restore_sandbox=" + socket,
            postgres_password=secrets.token_hex(32),
        )
        require(DIGEST.fullmatch(db), "Unexpected Docker container ID")
        try:
            yield db, socket
        finally:
            run("rm", "-fv", db)
    finally:
        run("volume", "rm", socket)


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
            version = run(
                "exec",
                db,
                "psql",
                "-XAtq",
                *ACCESS,
                "-c",
                "SELECT current_setting('server_version_num') WHERE current_setting('listen_addresses')=''",
                stderr=subprocess.DEVNULL,
            )
        except subprocess.CalledProcessError:
            time.sleep(1)
            continue
        require(version.startswith("16"), "Unexpected server or network listener")
        return version
    raise RuntimeError("Disposable PostgreSQL failed to start")


def app(run, socket, image, role, script, password=None):
    access = (
        ["--user", "0:0"] if role == "prediction_arb" else ["-e", "PREDICT_DB_PASSWORD"]
    )
    return run(
        "run",
        "--rm",
        "-i",
        *ISOLATED,
        *access,
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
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
        "-",
        input=script,
        password=password,
    )


def split(run, db, query):
    roles = ("predict_web", "predict_collector", "predict_archive", "predict_migrator")
    passwords = {role: secrets.token_hex(32) for role in roles}
    query(
        "".join(
            f"ALTER ROLE {role} PASSWORD '{value}';\n"
            for role, value in passwords.items()
        )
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
    require(query("SELECT pg_reload_conf()") == "t", "Could not reload role policy")
    return passwords


def rehearse(args):
    started = time.monotonic()
    report = dict(
        incident=args.incident.isoformat(), dump=args.sha256, postgres=postgres_pin()
    )
    report["shards"] = [check_shard(Path(path), digest) for path, digest in args.shard]
    with verified_file(args.dump, args.sha256) as source:
        run = local_docker()
        web = run("image", "inspect", "--format", "{{.Id}}", "--", args.web)
        require(
            web.startswith("sha256:") and DIGEST.fullmatch(web[7:]), "Invalid web image"
        )
        report["web"] = web
        with sandbox(run, report["postgres"]) as (db, socket):
            report["version"] = ready(run, db)

            def query(sql):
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
                )

            # With no live writers, an interrupted restore cannot create a
            # partially valid checkpoint. Never carry replica mode into reads.
            checkpoint = time.monotonic()
            run(
                "exec",
                "-i",
                "-e",
                "PGOPTIONS=-c session_replication_role=replica",
                db,
                "pg_restore",
                *ACCESS,
                "--single-transaction",
                "--exit-on-error",
                "--no-owner",
                "--no-privileges",
                stdin=source,
            )
            report["restore_seconds"] = round(time.monotonic() - checkpoint, 3)
            bootstrap = (ROOT / "scripts/restore_checkpoint.py").read_bytes()
            report["checkpoint"] = json.loads(
                app(run, socket, web, "prediction_arb", bootstrap)
            )
            passwords = split(run, db, query)

            def readback():
                return json.loads(
                    app(
                        run,
                        socket,
                        web,
                        "predict_web",
                        bootstrap,
                        passwords["predict_web"],
                    )
                )

            first = readback()
            require(
                first["fingerprints"] == report["checkpoint"]["fingerprints"],
                "Protected records changed during upgrade",
            )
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
            refused = app(
                run,
                socket,
                web,
                "predict_web",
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
            run("stop", "--timeout", "60", db)
            require(
                run("inspect", "--format", "{{.State.ExitCode}}", db) == "0",
                "Unclean shutdown",
            )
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
