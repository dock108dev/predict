"""Forward committed native revisions to visible, scoped Dashboard tabs."""

import asyncio
from datetime import datetime, timezone
import json
import re
from threading import Event, Lock

import psycopg
from aiohttp import web

from app.collection.current_aggregate_policy import MARKET_FAMILIES
from app.collection.current_policy import SPORTS
from app.comparison.snapshot_fee_outcome import VENUES
from app.diagnostics import failure
from app.owned_work import joined_thread
from app.storage.native_trading import DASHBOARD_UPDATES_CHANNEL, PUBLICATION_BATCH
from app.storage.native_trading_dashboard import DASHBOARD_LIVE_MAX_HEADS

from .local_security import HEADERS, PublicRequestError


MAX_STREAMS = 4
READY = b'data: {"ready":true}\n\n'
RESUMED = b'data: {"ready":true,"resumed":true}\n\n'
STREAM_HEADERS = {"Content-Type": "text/event-stream", **HEADERS}


def _merge_heads(*notices):
    # At most one revision per offer. Overflow is reconciled by the SQL
    # reader, independent of the representative scope notification.
    heads = {}
    for notice in notices:
        for identity, revision in notice.get('novig_heads', {}).items():
            heads.pop(identity, None)
            heads[identity] = revision
    if not heads:
        return {}
    if len(heads) > DASHBOARD_LIVE_MAX_HEADS or any(n.get('novig_heads_overflow') for n in notices):
        return dict(novig_heads=dict(list(heads.items())[-DASHBOARD_LIVE_MAX_HEADS:]), novig_heads_overflow=True)
    return dict(novig_heads=heads)


class DashboardUpdates:
    def __init__(self, connector, on_change=None, on_availability=None, on_novig=None):
        self.connector = connector
        self.on_change = on_change
        self.on_availability = on_availability
        self.on_novig = on_novig
        self.stopping = Event()
        self.clients = {}
        self.listener = None
        self.ready = False
        self.connection_revision = 0
        self.commit_revision = 0
        self.pending = {}
        self.pending_lock = Lock()

    def receive(self, loop):
        # A dedicated autocommit session listens once for all open tabs.
        with self.connector() as db:
            db.execute(f"LISTEN {DASHBOARD_UPDATES_CHANNEL}")
            loop.call_soon_threadsafe(self.connected)
            while not self.stopping.is_set():
                for entry in db.notifies(timeout=0.5, stop_after=1):
                    self.enqueue(loop, entry.payload)

    def enqueue(self, loop, payload):
        if payload == 'board_material':
            if self.on_change:
                loop.call_soon_threadsafe(self.on_change)
            return
        if payload == 'novig_availability':
            if self.on_availability:
                loop.call_soon_threadsafe(self.on_availability)
            return
        try:
            notice = json.loads(payload)
        except ValueError:
            return
        if (not isinstance(notice, dict) or set(notice) - {"novig_heads"} != {"sport", "family", "venue", "revision"}
                or notice["sport"] not in SPORTS
                or not ((notice["family"] is None and notice["venue"] is None)
                        or (notice["family"] in MARKET_FAMILIES.values() and notice["venue"] in VENUES))
                or not isinstance(notice["revision"], str) or len(notice["revision"]) != 64):
            return
        if 'novig_heads' in notice:
            heads = notice['novig_heads']
            if (notice['venue'] != 'novig' or not isinstance(heads, dict) or len(heads) > PUBLICATION_BATCH
                    or not all(re.fullmatch('[a-f0-9]{64}', key) and isinstance(value, str)
                               and re.fullmatch('[a-f0-9]{64}', value) for key, value in heads.items())):
                return
        # Record listener observation after commit. Wake on the first notice
        # and retain at most one invalidation per scope while the loop is busy.
        notice["commit_observed_at"] = datetime.now(timezone.utc).isoformat()
        scope = notice["sport"], notice["family"], notice["venue"]
        with self.pending_lock:
            self.commit_revision += 1
            wake = not self.pending
            previous = self.pending.pop(scope, None)
            if previous and previous.get('novig_heads'):
                notice.update(_merge_heads(previous, notice))
            self.pending[scope] = notice
        if wake:
            loop.call_soon_threadsafe(self.flush)

    def flush(self):
        with self.pending_lock:
            notices = tuple(self.pending.values())
            self.pending.clear()
        self.publish(notices)

    @staticmethod
    def offer(queue, event):
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(event)

    def connected(self):
        if self.stopping.is_set():
            return
        marker = RESUMED if self.connection_revision else READY
        self.connection_revision += 1
        self.ready = True
        if self.on_change:
            self.on_change()
        if self.on_novig:
            self.on_novig()
        for queue in self.clients:
            self.offer(queue, marker)

    def revision(self):
        """A scoped response can also contain pins and counts from other sports."""
        if not self.ready:
            return None
        with self.pending_lock:
            return self.connection_revision, self.commit_revision

    def publish(self, notices):
        if self.stopping.is_set():
            return
        # A sportsbook commit can clear an interruption sampled between
        # receipt and commit. Refresh that evidence along with the wide page.
        refresh = self.on_availability or self.on_change
        if refresh and any(notice['venue'] is None for notice in notices):
            refresh()
        if self.on_novig:
            notice = next((item for item in reversed(notices) if item['venue'] in (None, 'novig')), None)
            if notice:
                self.on_novig({**notice, **_merge_heads(*notices)})
        pending = {}
        for notice in notices:
            for queue, (_, filters) in self.clients.items():
                if all(notice[key] is None or notice[key] == value for key, value in filters.items()):
                    pending.setdefault(queue, []).append(notice)
        for queue, matches in pending.items():
            previous = json.loads(queue.get_nowait().removeprefix(b"data: ")) if queue.full() else {}
            sports = dict.fromkeys([*previous.get("sports", ()), *(item["sport"] for item in matches)])
            event = {**matches[-1], "sports": list(sports)}
            event.update(_merge_heads(previous, *matches))
            if previous.get("ready"):
                event["ready"] = True
            if previous.get("resumed"):
                event["resumed"] = True
            if previous.get("wide_ready"):
                event["wide_ready"] = previous["wide_ready"]
            if previous.get("novig_board_ready"):
                event["novig_board_ready"] = True
                event["novig_version"] = previous.get("novig_version")
                event["novig_ready_at"] = previous.get("novig_ready_at")
            self.offer(queue, b"data: " + json.dumps(event).encode() + b"\n\n")

    def wide_board_ready(self, snapshot, default):
        """Coalesce readiness hints independently of commit and Novig notices.

        Each tab applies its own filter to the whole page. Keep at most one
        default and one custom publication, matching the publisher's scopes.
        """
        if self.stopping.is_set():
            return
        packet = snapshot.packet
        hint = dict(cents=int(snapshot.stake * 100), version=packet['snapshot_version'],
                    built_at=packet['snapshot_built_at'])
        for queue in self.clients:
            event = json.loads(queue.get_nowait().removeprefix(b'data: ')) if queue.full() else {}
            event.setdefault('wide_ready', {})['default' if default else 'custom'] = hint
            self.offer(queue, b'data: ' + json.dumps(event).encode() + b'\n\n')

    def novig_board_ready(self, delivery):
        if self.stopping.is_set():
            return
        for queue, (_, filters) in self.clients.items():
            if filters.get('venue') not in (None, 'novig'):
                continue
            event = json.loads(queue.get_nowait().removeprefix(b'data: ')) if queue.full() else {}
            event.update(novig_board_ready=True, novig_version=delivery['version'], novig_ready_at=delivery['ready_at'])
            self.offer(queue, b'data: ' + json.dumps(event).encode() + b'\n\n')

    async def listen(self):
        loop = asyncio.get_running_loop()
        while not self.stopping.is_set():
            try:
                await joined_thread(__name__, "dashboard_update_listener", self.receive, loop)
            except psycopg.Error as error:
                if self.ready:
                    failure(__name__, "dashboard_update_listener", error)
                self.ready = False
                await asyncio.sleep(1)

    async def stream(self, request):
        filters = dict(request.query)
        if (set(filters) - {"sport", "family", "venue"} or filters.get("sport") not in (None, *SPORTS)
                or filters.get("family") not in (None, *MARKET_FAMILIES.values())
                or filters.get("venue") not in (None, *VENUES)):
            raise PublicRequestError("Unknown Dashboard update filter.")
        if request.method == "HEAD":
            return web.Response(headers=STREAM_HEADERS)
        for queue, (subscriber, _) in tuple(self.clients.items()):
            if subscriber.transport is None or subscriber.transport.is_closing():
                self.clients.pop(queue)
                self.offer(queue, None)
        if self.stopping.is_set() or len(self.clients) >= MAX_STREAMS:
            raise web.HTTPServiceUnavailable(headers={"Retry-After": "2"})
        queue = asyncio.Queue(maxsize=1)
        self.clients[queue] = request, filters
        self.start()
        if self.ready:
            self.offer(queue, READY)
        response = web.StreamResponse(headers=STREAM_HEADERS)
        try:
            await response.prepare(request)
            while request.transport is not None and not request.transport.is_closing():
                try:
                    event = await asyncio.wait_for(queue.get(), 10)
                except TimeoutError:
                    event = b": connection heartbeat\n\n"
                if event is None:
                    break
                async with asyncio.timeout(2):
                    await response.write(event)
        except (ConnectionError, TimeoutError):
            pass
        finally:
            self.clients.pop(queue, None)
        return response

    def start(self):
        if self.listener is None:
            self.listener = asyncio.create_task(self.listen())

    async def close(self, _):
        self.stopping.set()
        for queue in self.clients:
            self.offer(queue, None)
        if self.listener is not None:
            self.listener.cancel()
            try:
                await self.listener
            except asyncio.CancelledError:
                pass
