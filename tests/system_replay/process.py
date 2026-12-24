"""Run the production processes against the existing disposable PG16 harness."""

import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory

import httpx

from tests.system_replay.fixture import (
    PASSWORD,
    PASSWORD_HASH,
    USERNAME,
    ReplayProvider,
    prepare,
)


ROOT = Path(__file__).resolve().parents[2]


def port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def spawn(command, *, environment, log):
    with log.open("ab") as output:
        return subprocess.Popen(
            command, cwd=ROOT, env=environment, stdout=output, stderr=subprocess.STDOUT
        )


async def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            await asyncio.to_thread(process.wait, 12)
        except subprocess.TimeoutExpired:
            process.kill()
            await asyncio.to_thread(process.wait, 5)


def start_caddy(workdir, web_socket, *, listen_port=None, executable=None):
    listen_port = listen_port or port()
    executable = (
        executable
        or os.environ.get("CADDY_BIN")
        or shutil.which("caddy")
        or ROOT / ".local/system-testing-tools/caddy"
    )
    if not Path(executable).is_file() and not shutil.which(executable):
        raise RuntimeError("System replay requires Caddy on PATH or CADDY_BIN")
    url = f"http://localhost:{listen_port}"
    product = (ROOT / "deploy/predict.Caddyfile").read_text()
    config = "{\n\tadmin off\n\tauto_https off\n}\n" + product.replace(
        "unix//run/predict-owner-proxy/web.sock", f"unix/{web_socket}"
    ).replace("https://predict.dock108.dev", url).replace(
        "predict.dock108.dev {", f"{url} {{\n\tbind 127.0.0.1"
    )
    path = workdir / "Caddyfile"
    path.write_text(config)
    environment = dict(
        os.environ, XDG_DATA_HOME=str(workdir), XDG_CONFIG_HOME=str(workdir)
    )
    return url, spawn(
        [str(executable), "run", "--config", str(path)],
        environment=environment,
        log=workdir / "caddy.log",
    )


class ProcessBackend:
    def __init__(self, workdir):
        self.workdir = workdir
        self.provider = ReplayProvider(workdir)
        self.web_port = port()
        self.web_generation = 0
        self.web = self.collector = self.proxy = None
        prepared = workdir / "views"
        prepared.mkdir()
        credentials = workdir / "predict-auth"
        credentials.write_text(f"{USERNAME} {PASSWORD_HASH}\n")
        credentials.chmod(0o600)
        # Keep libpq on the CI harness's unique Unix socket and omit any
        # provider or owner credentials belonging to the real installation.
        self.environment = {
            name: os.environ[name]
            for name in (
                "PATH",
                "LANG",
                "LC_ALL",
                "PREDICT_DB_SOCKET",
                "PREDICT_CI_COVERAGE",
            )
            if name in os.environ
        }
        self.environment.update(
            TMPDIR=str(workdir),
            PYTHONPATH=str(ROOT / "scripts/ci"),
            PREDICT_CI_ISOLATED_ROOT=str(ROOT),
            PYTHONUNBUFFERED="1",
            REPLAY_WORKDIR=str(workdir),
            PREDICT_COLLECTOR_SUPERVISED="1",
            PREDICT_PREPARED_VIEWS=str(prepared),
            REPLAY_PROVIDER_SOCKET=str(workdir / "provider.sock"),
        )

    def connect(self):
        from app.storage.store import connect

        return connect()

    async def wait_web(self):
        async with httpx.AsyncClient(trust_env=False, timeout=1) as client:
            for _ in range(160):
                if self.web.poll() is not None or self.proxy.poll() is not None:
                    raise RuntimeError("Web or Caddy process exited during startup")
                try:
                    response = await client.get(
                        self.base_url + "/api/health", auth=(USERNAME, PASSWORD)
                    )
                except httpx.RequestError:
                    pass
                else:
                    if response.status_code == 200:
                        return
                await asyncio.sleep(0.1)
        raise RuntimeError("Caddy's signed-in web health did not become ready")

    async def replace_web(self):
        before = self.web.pid if self.web else None
        if self.web is not None:
            await stop(self.web)
        environment = dict(
            self.environment,
            REPLAY_LOCAL_WEB="1",
            PREDICT_CI_PROCESS=f"web-{self.web_generation}",
            PYTHONPATH=os.pathsep.join(
                (str(Path(__file__).resolve().parent), str(ROOT))
            ),
        )
        self.web_generation += 1
        self.web = spawn(
            [
                sys.executable,
                "-m",
                "app.dashboard.web_runtime",
                "--port",
                str(self.web_port),
                "--owner-socket",
                str(self.workdir / "web.sock"),
            ],
            environment=environment,
            log=self.workdir / "web.log",
        )
        await self.wait_web()
        return dict(before=before, after=self.web.pid)

    async def start(self):
        from app.storage.store import Store

        with self.connect() as db:
            assert db.info.server_version // 10000 == 16, (
                "System replay requires PostgreSQL 16"
            )
            Store(db).migrate()
            prepare(db, self.workdir)
        await self.provider.start(self.workdir / "provider.sock")
        self.collector = spawn(
            [
                sys.executable,
                "-m",
                "tests.system_replay.bootstrap",
                "collector",
                "--current-config",
                str(self.workdir / "collector.json"),
            ],
            environment=dict(self.environment, PREDICT_CI_PROCESS="collector"),
            log=self.workdir / "collector.log",
        )
        self.base_url, self.proxy = start_caddy(self.workdir, self.workdir / "web.sock")
        await self.replace_web()

    async def close(self):
        processes = [
            process for process in (self.web, self.collector, self.proxy) if process
        ]
        await asyncio.gather(*(stop(process) for process in processes))
        await self.provider.close()


@asynccontextmanager
async def process_backend(report_dir):
    pg_socket = Path(os.environ.get("PREDICT_DB_SOCKET", "")).resolve()
    version = pg_socket.parent.parent / "db/PG_VERSION"
    if not (
        pg_socket.parent.name == ".local"
        and pg_socket.parent.parent.name.startswith("predict-pg-")
        and version.is_file()
        and version.read_text().strip() == "16"
    ):
        raise RuntimeError(
            "Use scripts/ci/postgres.py to start the disposable PG16 system replay"
        )
    with TemporaryDirectory(prefix="pr-system-", dir="/tmp") as directory:
        backend = ProcessBackend(Path(directory))
        try:
            await backend.start()
            yield backend
        finally:
            await backend.close()
            report_dir.mkdir(parents=True, exist_ok=True)
            for name in (
                "web.log",
                "collector.log",
                "caddy.log",
                "provider-events.jsonl",
                "admission.jsonl",
            ):
                path = backend.workdir / name
                if path.is_file():
                    shutil.copyfile(path, report_dir / f"system-replay-{name}")
