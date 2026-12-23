"""Inject fixture clients and due times before the normal collector entry point."""

from datetime import datetime
import json
import os
from pathlib import Path
import socket
import sys

import aiohttp

from tests.system_replay.fixture import API_KEY, LEDGER, append, entries


def confine_collector():
    """Allow only Unix-socket HTTP in the disposable collector process."""
    connect = socket.socket.connect
    connect_ex = socket.socket.connect_ex

    def unix_only(method):
        def guarded(stream, address):
            if stream.family != socket.AF_UNIX:
                raise OSError(
                    "System replay restricts collector networking to Unix sockets"
                )
            return method(stream, address)

        return guarded

    socket.socket.connect = unix_only(connect)
    socket.socket.connect_ex = unix_only(connect_ex)

    def no_dns(*args, **kwargs):
        raise OSError("System replay collector DNS is disabled")

    socket.getaddrinfo = no_dns


def collector(workdir, provider_socket):
    from app.collection import (
        current_database,
        current_quota,
        data_runtime,
        native_reference_refresh,
    )
    from app.collection import (
        research_result_capture,
        sportsgameodds_transport,
        sportsgameodds_usage,
    )
    from app.collection.local_ownership import LocalOwnership
    from app.collection.sportsgameodds_worker import SportsGameOddsWorker
    from app.storage import store

    confine_collector()
    # Leave candidate hashing at the actual checkout / installed image.
    state = workdir / "state"
    (state / "predict-odds/diagnostics").mkdir(parents=True, exist_ok=True)
    isolated_root = workdir / "collector-root"
    isolated_root.mkdir(exist_ok=True)
    (isolated_root / ".local").symlink_to(state, target_is_directory=True)
    data_runtime.ROOT = isolated_root
    research_result_capture.ROOT = isolated_root
    store.ROOT = isolated_root
    current_quota.DIRECTORY = state / "predict-odds"
    current_quota.WINDOW_PATH = state / "predict-odds-window.json"
    sportsgameodds_transport.ENDPOINT = "http://fixture/v2/events/"
    sportsgameodds_usage.URL = "http://fixture/v2/account/usage"

    def session():
        client = aiohttp.ClientSession(
            connector=aiohttp.UnixConnector(
                path=str(provider_socket), limit=1, force_close=True
            ),
            timeout=aiohttp.ClientTimeout(total=15),
            trust_env=False,
        )
        client._retry_connection = False
        return client

    class EventsClient(sportsgameodds_transport.SportsgameoddsTransport):
        async def close(self):
            await super().close()
            await self._session.close()

    async def usage(key):
        async with session() as client:
            return await sportsgameodds_usage.read_usage(key, session=client)

    def worker(service):
        instance = SportsGameOddsWorker(
            service,
            key_loader=lambda: API_KEY,
            usage_reader=usage,
            transport=EventsClient(session=session()),
            ledger_path=workdir / LEDGER,
            study_path=state / "predict-odds/diagnostics/sgo-study.sqlite3",
        )
        instance.owns_transport = True
        return instance

    class Service(data_runtime.CurrentService):
        def __init__(self, **kwargs):
            super().__init__(
                **kwargs,
                directory=state / "predict-current",
                ownership=LocalOwnership(state / "native-owner.lock"),
                sgo_factory=worker,
            )

    data_runtime.CurrentService = Service

    class FixtureDue(native_reference_refresh.NativeReferenceRefresh):
        def pending(self):
            path = workdir / "command.json"
            if not path.is_file():
                return None
            command = json.loads(path.read_text())
            served = entries(workdir / "provider-events.jsonl")
            if any(item.get("transition") == command["transition"] for item in served):
                return None
            return command

        async def __call__(self, status):
            if not self.pending():
                return False
            # Move only the scheduling edge to the fixture's due time. The
            # inherited working refresh runs every dispatch and budget guard.
            self.next_scan = None
            return await super().__call__(status)

        def plan(self, at, horizon, *, object_limit=3, expand_distant=False):
            command = self.pending()
            if command is None:
                return [], False
            from tests.system_replay.fixture import EVENT_ID

            self.due_at = datetime.fromisoformat(command["due_at"])
            if EVENT_ID not in self.worker.events:
                return [], False
            return [EVENT_ID], False

    native_reference_refresh.NativeReferenceRefresh = FixtureDue

    class ObservedIngress(current_database.DatabaseIngressSink):
        async def commit_async(self, row, *args, **kwargs):
            result = await super().commit_async(row, *args, **kwargs)
            if (
                row.get("type") == "current_aggregate_records"
                and row.get("source") == "sportsgameodds"
            ):
                samples = self.metrics.get("recent_sgo_preparations", [])
                sample = next(
                    (
                        item
                        for item in reversed(samples)
                        if item["receipt_sha256"] == row["receipt_sha256"]
                    ),
                    None,
                )
                if sample:
                    fields = (
                        "receipt_sha256",
                        "sql_committed_at",
                        "sql_lock_wait_seconds",
                        "sql_execution_seconds",
                        "sql_commit_seconds",
                        "dashboard_published_offers",
                        "retry_attempts",
                        "reference_confirmation",
                    )
                    append(
                        workdir / "admission.jsonl",
                        {field: sample.get(field) for field in fields},
                    )
            return result

    current_database.DatabaseIngressSink = ObservedIngress
    data_runtime.main()


def main():
    if len(sys.argv) < 2 or sys.argv.pop(1) != "collector":
        raise SystemExit("expected collector role")
    workdir = Path(os.environ["REPLAY_WORKDIR"]).resolve()
    if not (workdir / "fixture.json").is_file():
        raise SystemExit("missing disposable system replay fixture")
    collector(workdir, Path(os.environ["REPLAY_PROVIDER_SOCKET"]))


if __name__ == "__main__":
    main()
