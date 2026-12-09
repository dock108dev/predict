"""Publish Dashboard worktables for the default and active custom stakes."""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from datetime import timedelta
from collections.abc import Awaitable, Callable
from time import monotonic
from uuid import uuid4

from aiohttp import web

from app.diagnostics import failure
from app.storage.store import stamp
from .dashboard_snapshot import DEFAULT_VIEW, DashboardSnapshot, page_etag
from .local_security import HEADERS
from .prepared_views import MAX_FRAME_BYTES, _encoded, utc


# A visible Dashboard polls the published page every five seconds. Leave
# room between builds. Keep one optional basis beside the default worktable.
REFRESH_SECONDS = 5
DELIVERY_STATUS_SECONDS = 30
SLOW_BUILD_SECONDS = 30
ACTIVE_SECONDS = 60
MAX_CUSTOM_BASES = 1


@dataclass
class Page:
    build: Callable[[], Awaitable[DashboardSnapshot | None]]
    touched: float
    due: float = 0
    snapshot: DashboardSnapshot | None = None
    failed: bool = False
    started: float | None = None
    deferred: bool = False


class DashboardWorktable:
    def __init__(self, prepared, build_default):
        self.prepared = prepared
        self.default = Page(build_default, monotonic())
        self.scopes = OrderedDict()
        self.wake = asyncio.Event()

    def response(self, key, build, known_version, selection, options):
        if key is None:
            page = self.default
            page.touched = monotonic()
            self.wake.set()
        else:
            page = self.scopes.get(key)
            if page is None:
                page = self.scopes[key] = Page(build, monotonic())
                if len(self.scopes) > MAX_CUSTOM_BASES:
                    self.scopes.popitem(last=False)
                self.wake.set()
            else:
                page.touched = monotonic()
                self.scopes.move_to_end(key)
                self.wake.set()
        at = utc()
        snapshot = page.snapshot
        packet = snapshot.packet if snapshot is not None else None
        default_landing = key is None and not any(selection.values()) and options == DEFAULT_VIEW
        if packet is None and default_landing:
            saved = self.prepared.frame('dashboard', at=at)
            # An older prepared page used a different presentation contract.
            if saved.get('worktable') and saved.get('snapshot_version'):
                packet = saved
        overdue = page.started is not None and monotonic() - page.started >= SLOW_BUILD_SECONDS
        delayed = page.failed or overdue
        if packet is None:
            state = 'unavailable' if delayed else 'preparing'
            return web.json_response(dict(worktable=True, snapshot_state=state), headers=HEADERS)

        deadline = stamp(packet['snapshot_built_at']) + timedelta(seconds=DELIVERY_STATUS_SECONDS)
        if delayed:
            state = 'delayed'
        elif page.deferred:
            state = 'deferred'
        elif snapshot is None or at >= deadline:
            state = 'refreshing'
        else:
            state = 'ready'
        version = packet['snapshot_version']
        etag = page_etag(version, {**selection, **{name: str(value) for name, value in options.items()}})
        headers = {**HEADERS, 'ETag': f'"{etag}"', 'Server-Timing': 'worktable;desc="published rows"'}
        if state == 'ready' and known_version == headers['ETag']:
            return web.Response(status=304, headers=headers)
        if snapshot is not None:
            packet = snapshot.select(**selection, **options)
        return web.json_response(dict(packet, snapshot_etag=etag, snapshot_state=state,
                                      publication_revision=packet['read_at'], delivery_due_at=deadline.isoformat(),
                                      snapshot_valid_until=deadline.isoformat(),
                                      served_at=at.isoformat()), headers=headers)

    async def run(self):
        while True:
            self.wake.clear()
            now = monotonic()
            for key, cached in tuple(self.scopes.items()):
                if now - cached.touched >= ACTIVE_SECONDS:
                    del self.scopes[key]
            active = [page for page in (self.default, *self.scopes.values()) if now - page.touched < ACTIVE_SECONDS]
            if not active:
                await self.wake.wait()
                continue
            page = min(active, key=lambda item: item.due)
            if page.due > now:
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=page.due - now)
                except TimeoutError:
                    pass
                continue
            page.started = monotonic()
            try:
                snapshot = await page.build()
                # A protected capture takes priority over starting a database read.
                page.deferred = snapshot is None
                if page.deferred:
                    continue
                packet = snapshot.packet
                packet.update(worktable=True, snapshot_built_at=packet['read_at'], snapshot_version=uuid4().hex)
                if page is self.default:
                    landing = snapshot.select(None, None, None, **DEFAULT_VIEW)
                    try:
                        with self.prepared.producer_lock('dashboard'):
                            if len(_encoded(landing)) <= MAX_FRAME_BYTES:
                                self.prepared.publish('dashboard', landing)
                    except BlockingIOError:
                        # This process can still serve its own completed frame.
                        pass
            except Exception as error:
                if not page.failed:
                    failure(__name__, 'publish_dashboard_worktable', error)
                page.failed = True
            else:
                page.snapshot = snapshot
                page.failed = False
            finally:
                page.started = None
                page.due = monotonic() + REFRESH_SECONDS
