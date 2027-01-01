"""Locked release evidence. Only the host can record or adopt an installation."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

ROLES = ("web", "collector", "archive")
CADDY = Path("/etc/caddy")
RECEIPT = Path("installed-release.json")
PIN = r"postgres:16-bookworm@sha256:[a-f0-9]{64}"
IMAGE = r"ghcr\.io/dock108dev/predict@sha256:[a-f0-9]{64}"
HEX = r"[a-f0-9]{64}"
REVISION = r"[a-f0-9]{40}"
MIGRATION = r"[0-9]+_[A-Za-z0-9_]+\.sql"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return sha256(data).hexdigest()


def ledger(rows):
    """Commit to ordered version names and byte checksums, including every prefix."""
    names = [name for name, _ in rows]
    require(names and names == sorted(set(names)), "Invalid migration order")
    for name, checksum in rows:
        require(
            re.fullmatch(MIGRATION, name) and re.fullmatch(HEX, checksum),
            "Invalid ledger",
        )
    return digest("".join(f"{name} {checksum}\n" for name, checksum in rows).encode())


def batch(previous, target):
    return digest(f"{previous} {target}\n".encode())


def identity(state):
    return digest(json.dumps(state, sort_keys=True, separators=(",", ":")).encode())


def validate(state):
    require(
        set(state)
        == {
            "revision",
            "images",
            "inputs",
            "database",
            "schema",
            "count",
            "configuration",
            "services",
            "cluster",
            "guard",
        },
        "Unexpected inventory",
    )
    for key, pattern in (
        ("revision", REVISION),
        ("schema", HEX),
        ("configuration", HEX),
        ("database", PIN),
        ("cluster", HEX),
        ("guard", HEX),
    ):
        require(re.fullmatch(pattern, state[key]), "Malformed " + key)
    require(type(state["count"]) is int and state["count"] > 0, "Missing ledger")
    for key, pattern in (("images", IMAGE), ("inputs", HEX)):
        require(
            set(state[key]) == set(ROLES)
            and all(re.fullmatch(pattern, state[key][role]) for role in ROLES),
            "Missing role identity",
        )
    require(len(set(state["images"].values())) == 3, "Ambiguous role images")
    services = state["services"]
    require(
        services == [role for role in ROLES if role in services] and "web" in services,
        "Invalid services",
    )
    return state


def ssh(directory):
    host = os.environ.pop("SSH_HOST")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]+", host):
        raise ValueError("Invalid deployment host")
    key, known = directory / "key", directory / "known_hosts"
    for path, value in (
        (key, os.environ.pop("SSH_KEY")),
        (known, os.environ.pop("SSH_KNOWN_HOSTS")),
    ):
        if not value.strip():
            raise ValueError("Existing restricted SSH configuration is required")
        path.write_text(value + "\n")
        path.chmod(0o600)
    return [
        "ssh",
        "-i",
        str(key),
        "-o",
        "BatchMode=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "UserKnownHostsFile=" + str(known),
        "-o",
        "ConnectTimeout=10",
        "predict-deploy@" + host,
    ]


def run(*args):
    return subprocess.check_output(
        args, timeout=20, text=True, stderr=subprocess.DEVNULL
    ).strip()


def inventory(revision):
    """Observe installed containers and PostgreSQL without starting or replacing them."""
    refs = Path("current-images.env").read_text().splitlines()
    require(len(refs) == len(ROLES), "Missing role manifest")
    images, inputs = {}, {}
    services = ["web"]
    if Path("collection-enabled").is_file():
        services.append("collector")
    if Path("archive.env").is_file():
        services.append("archive")
    for role, line in zip(ROLES, refs, strict=True):
        key, sep, ref = line.partition("=")
        require(
            key == f"PREDICT_{role.upper()}_IMAGE" and sep and re.fullmatch(IMAGE, ref),
            "Invalid role",
        )
        images[role] = os.environ[key] = ref
        label, inputs[role] = run(
            "docker",
            "image",
            "inspect",
            "--format",
            '{{index .Config.Labels "dev.dock108.predict.role"}} {{index .Config.Labels "dev.dock108.predict.inputs"}}',
            ref,
        ).split()
        require(label == role, "Wrong image role")
    compose = ["docker", "compose"]
    for name in ("archive.env", "postgres-roles.env"):
        compose.extend(["--env-file", name if Path(name).is_file() else "/dev/null"])
    compose.extend(
        ["-f", "compose.yml", "--profile", "collection", "--profile", "archive"]
    )
    db = json.loads(run(*compose, "config", "--format", "json"))["services"]["db"][
        "image"
    ]
    require(re.fullmatch(PIN, db), "Invalid database pin")
    ids = {}
    for role, ref in dict(db=db, **images).items():
        if role != "db" and role not in services:
            require(
                not run(*compose, "ps", "--status", "running", "--quiet", role),
                "Unexpected writer",
            )
            continue
        container = run(*compose, "ps", "--all", "--quiet", role)
        require(re.fullmatch(HEX, container), "Missing or duplicate service")
        expected = run("docker", "image", "inspect", "--format", "{{.Id}}", ref)
        require(re.fullmatch("sha256:" + HEX, expected), "Unknown local image")
        actual = run(
            "docker",
            "inspect",
            "--format",
            "{{.Image}} {{.State.Status}} {{.State.Health.Status}}",
            container,
        )
        require(actual == expected + " running healthy", "Container drift")
        ids[role] = container
    run("docker", "exec", ids["web"], "python", "deploy/check-health.py", "web")
    challenge = run(
        "runuser",
        "--user",
        "caddy",
        "--",
        "curl",
        "--silent",
        "--max-time",
        "4",
        "--unix-socket",
        "/run/predict-owner-proxy/web.sock",
        "--header",
        "Host: 127.0.0.1:8784",
        "--output",
        "/dev/null",
        "--write-out",
        "%{http_code}",
        "http://localhost/api/health",
    )
    require(challenge == "401", "Unsigned owner boundary failed")
    if "archive" in services:
        run(
            "docker",
            "exec",
            ids["archive"],
            "python",
            "-m",
            "app.storage.odds_archive_export",
            "--check",
        )
    sql = [
        "docker",
        "exec",
        ids["db"],
        "psql",
        "-XqAt",
        "-v",
        "ON_ERROR_STOP=1",
        "-h",
        "/run/predict-postgres",
        "-U",
        "prediction_arb",
        "-p",
        "55432",
        "-d",
        "prediction_arb",
        "-c",
    ]
    rows = run(
        *sql, "SELECT version,sha256 FROM public.schema_migration ORDER BY version"
    ).splitlines()
    cluster = run(*sql, "SELECT system_identifier FROM pg_control_system()")
    require(cluster.isdigit(), "Unknown database cluster")
    owners = run(
        *sql,
        """SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND granted
       AND classid=0 AND objid=120013 AND objsubid=1
       AND database=(SELECT oid FROM pg_database WHERE datname=current_database())""",
    )
    require(
        owners == ("1" if "collector" in services else "0"),
        "Collector ownership conflict",
    )
    if "collector" in services:
        run(
            "docker",
            "exec",
            ids["collector"],
            "python",
            "deploy/check-health.py",
            "collector",
        )
    require(
        Path("compose.yml").read_bytes() == Path("applied-compose.yml").read_bytes(),
        "Compose drift",
    )
    for name in ("archive", "postgres-roles"):
        source = Path(name + ".env")
        applied = Path("applied-" + name + "-env")
        if applied.exists() or source.exists():
            require(
                applied.read_text().strip()
                == digest(source.read_bytes() if source.exists() else b"") + "  -",
                "Environment drift",
            )
    config = {
        path.name: digest(path.read_bytes())
        for path in (
            Path("compose.yml"),
            Path("release.sh"),
            CADDY / "predict.Caddyfile",
            CADDY / "Caddyfile",
        )
    }
    for name in ("archive.env", "postgres-roles.env", "novig-paper.env"):
        config[name] = digest(Path(name).read_bytes()) if Path(name).is_file() else None
    return validate(
        dict(
            revision=revision,
            images=images,
            inputs=inputs,
            database=db,
            services=services,
            schema=ledger([line.split("|") for line in rows]),
            count=len(rows),
            configuration=identity(config),
            cluster=digest(cluster.encode()),
            guard=digest(Path(__file__).read_bytes()),
        )
    )


def observe():
    saved = validate(json.loads(RECEIPT.read_text()))
    require(saved == inventory(saved["revision"]), "Reconcile installed state")
    return saved


def record(state, *, create=False):
    validate(state)
    with tempfile.NamedTemporaryFile(dir=".", mode="w", delete=False) as stream:
        json.dump(state, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    if create:
        # Adoption must never replace a conflicting receipt, even after inspection.
        try:
            os.link(stream.name, RECEIPT)
        finally:
            os.unlink(stream.name)
    else:
        os.replace(stream.name, RECEIPT)
    directory = os.open(".", os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def approved(key):
    path = Path("automatic-migration")
    if not path.exists():
        return False
    info = path.lstat()
    return (
        info.st_mode == 0o100600
        and info.st_uid == os.geteuid()
        and info.st_nlink == 1
        and info.st_size < 100
        and (match := re.fullmatch(key + r" ([0-9]{10})\n", path.read_text()))
        is not None
        and info.st_mtime <= time.time() < int(match[1])
    )


def main(action, *args):
    if action == "observe":
        print(
            json.dumps(
                dict(state=observe(), observed=int(time.time())), separators=(",", ":")
            )
        )
    elif action == "check":
        (expected,) = args
        require(identity(observe()) == expected, "Installation changed since planning")
    elif action == "candidate":
        (target,) = args
        prior = validate(json.loads(RECEIPT.read_text()))
        rows = [line.split() for line in sys.stdin]
        require(
            len(rows) >= prior["count"]
            and ledger(rows) == target
            and ledger(rows[: prior["count"]]) == prior["schema"],
            "Migration mismatch",
        )
        print(len(rows) - prior["count"])
    elif action == "authorize":
        (target,) = args
        previous = validate(json.loads(RECEIPT.read_text()))
        require(
            re.fullmatch(HEX, target) and approved(batch(previous["schema"], target)),
            "Unapproved migration",
        )
    elif action == "record":
        sha, target = args
        state = inventory(sha)
        prior = validate(json.loads(RECEIPT.read_text()))
        require(
            state["schema"] == target
            and state["cluster"] == prior["cluster"]
            and state["services"] == prior["services"],
            "Postcondition failed",
        )
        record(state)
    elif action in ("inspect", "adopt"):
        # Local administrator only, with forced commands paused and deploy.lock held.
        require(not os.path.lexists(RECEIPT), "An installed receipt already exists")
        require(
            not os.path.lexists("staging-channel/active.json"), "Staging owns delivery"
        )
        if action == "inspect":
            (sha,) = args
            state = inventory(sha)
            print(
                json.dumps(
                    dict(
                        state=state, expected=identity(state), observed=int(time.time())
                    )
                )
            )
        else:
            sha, expected = args
            state = inventory(sha)
            require(
                identity(state) == expected, "Installation changed since inspection"
            )
            record(state, create=True)
    else:
        raise ValueError("Unknown inventory operation")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        sys.exit(
            "Installation unverified. Reconcile services, configuration and ledger under deploy.lock."
        )
