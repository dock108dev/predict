"""Run the common source-to-screen case through disposable built role images."""

import argparse
import asyncio
import os
from pathlib import Path
from secrets import token_hex
import subprocess
import tempfile
from time import monotonic, sleep

import psycopg
from psycopg.rows import dict_row

from tests.system_replay.compose_proxy import ROOT, prepare_proxy


def replay_images(environment):
    """Resolve the legacy shared image before Compose interpolates required roles."""
    roles = {}
    for role in ("WEB", "COLLECTOR", "ARCHIVE"):
        key = f"PREDICT_{role}_IMAGE"
        image = environment.get(key) or environment.get("PREDICT_IMAGE")
        if not image:
            raise ValueError(f"Missing replay image for {role}")
        roles[key] = image
    return roles


class ComposeReplay:
    def __init__(self, folder, report_dir):
        from tests.system_replay.fixture import PASSWORD_HASH, USERNAME

        self.folder = folder
        self.workdir = folder / "replay"
        self.report_dir = report_dir
        self.base_url = prepare_proxy(folder)
        self.pg_port = None
        self.command = [
            "docker",
            "compose",
            "--env-file",
            "/dev/null",
            "-p",
            f"predict-system-{token_hex(5)}",
            "--profile",
            "collection",
            "--profile",
            "archive",
        ]
        for manifest in ("compose.yml", "proxy.yml", "replay.yml"):
            self.command.extend(("-f", str(folder / manifest)))
        self.environment = {
            key: value
            for key, value in os.environ.items()
            if key in ("HOME", "PATH")
            or key.startswith("DOCKER_")
            or key
            in {
                "PREDICT_IMAGE",
                "PREDICT_WEB_IMAGE",
                "PREDICT_COLLECTOR_IMAGE",
                "PREDICT_ARCHIVE_IMAGE",
            }
        }
        self.environment.update(replay_images(self.environment))
        self.environment.update(
            PREDICT_REPLAY_TESTS=str(ROOT / "tests"),
            PREDICT_ODDS_ARCHIVE_ID="predict-fixture",
            PREDICT_ODDS_ARCHIVE_MOUNT=str(folder / "archive"),
        )
        deployed = (ROOT / "deploy/compose.yml").read_text()
        (folder / "compose.yml").write_text(
            deployed.replace("source: /run/predict-owner-proxy", "source: ./proxy")
        )
        (folder / "replay.yml").write_text(
            (ROOT / "deploy/system-replay.compose.yml").read_text()
        )
        for path in (
            "archive",
            "owner-auth",
            "provider-secrets",
            "proxy",
            "replay",
            "socket",
            "state",
        ):
            target = folder / path
            target.mkdir()
            if path in ("archive", "proxy", "replay", "socket", "state"):
                # These mounts contain only fixtures, under a private run directory.
                target.chmod(0o777)
        (self.workdir / "state").mkdir(mode=0o777)
        (self.workdir / "state").chmod(0o777)
        (folder / "archive/.predict-archive-id").write_text("predict-fixture\n")
        (folder / "postgres-bootstrap").write_text(token_hex(32) + "\n")
        credential = folder / "owner-auth/predict-auth"
        credential.write_text(f"{USERNAME} {PASSWORD_HASH}\n")
        credential.chmod(0o444)

    def compose(self, *args, check=True):
        result = subprocess.run(
            [*self.command, *args],
            env=self.environment,
            check=False,
            capture_output=True,
            text=True,
            timeout=190,
        )
        with (self.report_dir / "compose.log").open("a") as log:
            log.write(f"$ {' '.join(args)}\n{result.stdout}{result.stderr}")
        if check:
            result.check_returncode()
        return result.stdout.strip()

    def connect(self):
        if self.pg_port is None:
            raise RuntimeError("Disposable PostgreSQL bridge is unavailable")
        return psycopg.connect(
            host="127.0.0.1",
            port=self.pg_port,
            user="prediction_arb",
            dbname="prediction_arb",
            sslmode="disable",
            row_factory=dict_row,
            connect_timeout=3,
        )

    def start(self):
        from tests.system_replay.fixture import prepare

        self.compose("up", "-d", "--wait", "db")
        self.compose(
            "run",
            "--rm",
            "--no-deps",
            "-T",
            "web",
            "python",
            "-m",
            "app.storage",
            "migrate",
        )
        self.compose("up", "-d", "--no-deps", "replay_database_bridge")
        binding = self.compose("port", "replay_database_bridge", "15432")
        host, port = binding.rsplit(":", 1)
        if host != "127.0.0.1":
            raise RuntimeError("Disposable database bridge is not on loopback")
        self.pg_port = int(port)
        deadline = monotonic() + 10
        while True:
            try:
                connection = self.connect()
                break
            except psycopg.OperationalError:
                if monotonic() >= deadline:
                    raise
                sleep(0.1)
        with connection as db:
            if not 160000 <= db.info.server_version < 170000:
                raise RuntimeError("Built replay requires disposable PostgreSQL 16")
            prepare(db, self.workdir)
        self.compose("up", "-d", "--no-deps", "--wait", "replay_provider")
        self.compose("up", "-d", "--no-deps", "--wait", "collector", "web", "archive")
        self.compose("up", "-d", "--no-deps", "replay_proxy")

    async def replace_web(self):
        def replace():
            previous = self.compose("ps", "-q", "web")
            data = self.compose("ps", "-q", "db", "collector", "archive")
            self.compose("up", "-d", "--no-deps", "--force-recreate", "--wait", "web")
            current = self.compose("ps", "-q", "web")
            if not current or current == previous:
                raise AssertionError("Built web role was not replaced")
            if self.compose("ps", "-q", "db", "collector", "archive") != data:
                raise AssertionError("Web replacement changed another role's identity")
            return {"before": previous, "after": current}

        return await asyncio.to_thread(replace)

    def close(self):
        try:
            self.compose("logs", "--tail", "140", check=False)
        finally:
            try:
                if (self.workdir / "collector-root").exists():
                    self.compose(
                        "stop", "collector", "web", "archive", "replay_provider"
                    )
                    # Linux runners cannot traverse the collector's private
                    # directories. Use the same nonroot UID on the disposable
                    # replay mount only, after stopping all writers.
                    self.compose(
                        "run",
                        "--rm",
                        "--no-deps",
                        "-T",
                        "replay_provider",
                        "python",
                        "-c",
                        "import shutil; shutil.rmtree('/replay/collector-root'); "
                        "shutil.rmtree('/replay/state')",
                    )
            finally:
                self.compose("down", "--volumes", "--remove-orphans")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-dir", required=True, type=Path)
    args = parser.parse_args()
    report_dir = args.report_dir.resolve()
    report_dir.mkdir(parents=True, exist_ok=True)
    if any(report_dir.iterdir()):
        parser.error("Use an empty built replay report directory")
    from tests.system_replay.fixture import write_json
    from tests.system_replay.scenario import run_scenario

    local = ROOT / ".local"
    local.mkdir(exist_ok=True)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    write_json(
        report_dir / "system-replay.json",
        dict(
            schema="system-replay-1",
            revision=revision,
            profile="ordinary",
            status="FAIL",
            stage="built_role_startup",
            samples=[],
        ),
    )
    with tempfile.TemporaryDirectory(
        prefix="predict-built-replay-", dir=local
    ) as scratch:
        backend = ComposeReplay(Path(scratch), report_dir)
        try:
            backend.start()
            images = backend.compose("images", "--format", "json")
            (report_dir / "role-images.json").write_text(images + "\n")
            asyncio.run(
                run_scenario(
                    backend=backend,
                    report_dir=report_dir,
                    profile="ordinary",
                    revision=revision,
                )
            )
        finally:
            try:
                for filename in (
                    "provider-events.jsonl",
                    "admission.jsonl",
                    "fixture.json",
                ):
                    evidence = backend.workdir / filename
                    if evidence.exists():
                        (report_dir / filename).write_bytes(evidence.read_bytes())
            finally:
                backend.close()


if __name__ == "__main__":
    main()
