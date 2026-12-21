"""Supporting facts and an isolated HTTP replay for the two SGO clients."""

import argparse
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path

from aiohttp import web


EVENT_ID = "system-replay-event"
API_KEY = "system-replay-source"
USERNAME = "fixture"
PASSWORD = "predict-compose-fixture"
PASSWORD_HASH = "$2b$04$kZ3fvh2LgfFS1Vfowc4YCOC6caYRg/Djrgivlv3MjD7Qo7ghWiBzq"
LEDGER = Path("state/predict-odds/sportsgameodds-ledger.sqlite3")
INITIAL_USAGE = 4


def utc():
    return datetime.now(timezone.utc)


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value) + "\n")
    temporary.replace(path)


def append(path, value):
    with path.open("a", encoding="utf-8") as output:
        output.write(json.dumps(value) + "\n")


def entries(path):
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text().splitlines(keepends=True)
        if line.endswith("\n")
    ]


def prepare(db, workdir):
    """Seed supporting schedule, price pair and executable book in the empty DB."""
    from psycopg.types.json import Jsonb

    from app.collection.activity_mode import DEFAULT_SETTINGS
    from app.collection.current_policy import DEFAULT
    from app.collection.sportsgameodds_adapter import parse_page
    from app.collection.sportsgameodds_current_rows import current_rows
    from app.comparison import fee_mode
    from app.storage import native_trading
    from app.storage.current_rows import CurrentRowStore
    from app.storage.sportsgameodds_reference import (
        prepare_frames,
        prepare_page,
        upsert_frames,
        upsert_rows,
    )
    from tests.novig_paper_fixture import production_receipt
    from tests.pregame_fixture import page
    from tests.test_native_trading_sql import native_book

    at = utc()
    payload = page()
    (event,) = payload["data"]
    event["eventID"] = EVENT_ID
    event["status"]["startsAt"] = (at + timedelta(hours=1)).isoformat()
    for odd in event["odds"].values():
        for book in odd["byBookmaker"].values():
            book["lastUpdatedAt"] = (at - timedelta(seconds=10)).isoformat()
    parsed = parse_page(json.dumps(payload).encode(), at.isoformat())
    refs = prepare_page(parsed)
    with db.transaction():
        assert not db.execute(
            "SELECT 1 FROM native_trading_offer LIMIT 1"
        ).fetchone(), "System replay requires a fresh disposable database"
        upsert_rows(db, refs)
        upsert_frames(db, prepare_frames(parsed, refs))
        CurrentRowStore(db).upsert_records(
            current_rows(parsed, parsed.receipt_sha256)[0], now=at.isoformat()
        )
        fee_mode.set_enabled(db, False)
        # Move daily discovery out of the case. The exact working refresh
        # retains normal request, account, schedule and publication guards.
        settings = dict(
            DEFAULT_SETTINGS,
            monitor_interval_seconds=86400,
            monitor_phase_seconds=(int(at.timestamp()) + 43200) % 86400,
        )
        db.execute(
            "UPDATE activity_mode SET settings=%s WHERE singleton", (Jsonb(settings),)
        )
        _, book = native_book(db, at, source_event_id=EVENT_ID)
        book["valid_until"] = (at + timedelta(minutes=15)).isoformat()
        book["levels"] = [dict(price=".30", quantity="200000")]
        book["_record"]["comparison_source_metadata"]["alternate"] = False
        native_trading.publish(db, {"book": production_receipt(book)}, at=at)
        initial = db.execute(
            "SELECT payload->'row' AS offer FROM native_trading_snapshot"
        ).fetchone()["offer"]
        assert initial["calculation"]["net_ev_ratio"], initial
    write_json(
        workdir / "fixture.json",
        dict(
            event_id=EVENT_ID,
            initial=initial,
            payload=payload,
            reset_at=(at + timedelta(days=29)).isoformat(),
        ),
    )
    write_json(
        workdir / "collector.json",
        dict(
            DEFAULT,
            sports=["NBA"],
            families=["spread"],
            aggregate_provider="sportsgameodds",
            direct_kalshi_enabled=False,
            direct_polymarket_us_enabled=False,
            direct_novig_enabled=False,
            experiment_capture_enabled=False,
            live_enabled=False,
        ),
    )
    return initial


def change_book(backend, previous):
    """Replace the authored book after the last paid SGO observation."""
    from app.storage import native_trading
    from tests.novig_paper_fixture import production_receipt
    from tests.test_native_trading_sql import native_book

    with backend.connect() as db:
        at = utc()
        _, book = native_book(db, at, source_event_id=EVENT_ID)
        book["_record"]["comparison_source_metadata"]["alternate"] = False
        book.update(
            sequence=book["sequence"] + 1,
            levels=[dict(price=".31", quantity="100000")],
            valid_until=(at + timedelta(seconds=6)).isoformat(),
        )
        result = native_trading.publish(db, {"book": production_receipt(book)}, at=at)
        assert result["published"] == 1
    with backend.connect() as db:
        snapshot = db.execute(
            """SELECT s.payload FROM native_trading_offer o
               JOIN native_trading_snapshot s ON s.id=o.snapshot_id WHERE o.id=%s""",
            (previous["id"],),
        ).fetchone()["payload"]
    assert snapshot["row"]["revision"] != previous["revision"]
    assert snapshot["book"]["sequence"] == book["sequence"]
    assert snapshot["book"]["levels"] == book["levels"]
    return snapshot


def arm(workdir, transition):
    """Release exactly one source response with a distinct authored source clock."""
    data = json.loads((workdir / "fixture.json").read_text())
    payload = deepcopy(data["payload"])
    books = payload["data"][0]["odds"]["points-home-game-sp-home"]["byBookmaker"]
    at = utc()
    if transition == "reprice":
        books["fanduel"].update(odds="+120", lastUpdatedAt=at.isoformat())
    elif transition == "withdrawal":
        for name in ("fanduel", "draftkings"):
            books[name].update(available=False, lastUpdatedAt=at.isoformat())
    else:
        raise ValueError(transition)
    command = dict(
        transition=transition,
        due_at=at.isoformat(),
        source_at=at.isoformat(),
        payload=payload,
    )
    write_json(workdir / "command.json", command)
    return command


class ReplayProvider:
    def __init__(self, workdir):
        self.workdir = workdir
        self.events = workdir / "provider-events.jsonl"
        self.before_response = None
        self.runner = None

    async def start(self, socket):
        app = web.Application()
        app.router.add_get("/v2/events/", self.event)
        app.router.add_get("/v2/account/usage", self.usage)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        await web.UnixSite(self.runner, str(socket)).start()
        socket.chmod(0o777)

    async def close(self):
        if self.runner is not None:
            await self.runner.cleanup()

    def authenticate(self, request):
        if request.headers.get("x-api-key") != API_KEY:
            raise web.HTTPUnauthorized()

    async def event(self, request):
        self.authenticate(request)
        path = self.workdir / "command.json"
        command = json.loads(path.read_text()) if path.exists() else {}
        transition = command.get("transition")
        if (
            request.query.get("eventIDs") != EVENT_ID
            or not transition
            or any(
                item.get("transition") == transition for item in entries(self.events)
            )
        ):
            append(
                self.events,
                dict(
                    kind="unexpected_events",
                    at=utc().isoformat(),
                    query=dict(request.query),
                ),
            )
            raise web.HTTPBadRequest()
        body = json.dumps(command["payload"]).encode()
        request_id = f"replay-{transition}"
        if self.before_response is not None:
            await asyncio.to_thread(self.before_response)
        append(
            self.events,
            dict(
                kind="events",
                transition=transition,
                at=utc().isoformat(),
                request_id=request_id,
                digest=sha256(body).hexdigest(),
                query=dict(request.query),
            ),
        )
        return web.Response(
            body=body,
            content_type="application/json",
            headers={"X-Request-ID": request_id},
        )

    async def usage(self, request):
        self.authenticate(request)
        served = sum(item["kind"] == "events" for item in entries(self.events))
        used = INITIAL_USAGE + served
        reset = json.loads((self.workdir / "fixture.json").read_text())["reset_at"]
        append(self.events, dict(kind="usage", at=utc().isoformat(), used=used))
        return web.json_response(
            dict(
                success=True,
                data=dict(
                    isActive=True,
                    tier="pro",
                    rateLimits={
                        "per-month": {
                            "max-entities": 100000,
                            "current-entities": used,
                            "currentIntervalEndTime": reset,
                        },
                        "per-minute": {"max-requests": 60, "current-requests": served},
                    },
                ),
            )
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["serve"])
    parser.add_argument("--workdir", required=True, type=Path)
    parser.add_argument("--socket", required=True, type=Path)
    args = parser.parse_args()
    provider = ReplayProvider(args.workdir)
    args.socket.unlink(missing_ok=True)
    os.umask(0o022)

    async def serve():
        import signal

        stopping = asyncio.Event()
        for signum in (signal.SIGTERM, signal.SIGINT):
            asyncio.get_running_loop().add_signal_handler(signum, stopping.set)
        await provider.start(args.socket)
        try:
            await stopping.wait()
        finally:
            await provider.close()

    asyncio.run(serve())


if __name__ == "__main__":
    main()
