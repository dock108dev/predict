"""Publish complete Dashboard pages in one background lane."""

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
from .local_security import HEADERS
from .prepared_views import MAX_FRAME_BYTES, _encoded, utc


# A visible Dashboard polls the published page every five seconds. Leave
# room between builds and keep only the scopes that a private session can use.
REFRESH_SECONDS = 5
STALE_SECONDS = 30
ACTIVE_SECONDS = 60
MAX_SCOPES = 4


@dataclass
class Page:
    build: Callable[[], Awaitable[dict | None]]
    touched: float
    due: float = 0
    packet: dict | None = None
    failed: bool = False


class DashboardWorktable:
    def __init__(self, prepared, build_default):
        self.prepared = prepared
        self.default = Page(build_default, monotonic())
        self.scopes = OrderedDict()
        self.wake = asyncio.Event()

    def response(self, key, build, known_version):
        if key is None:
            page = self.default
            page.touched = monotonic()
            self.wake.set()
        else:
            page = self.scopes.get(key)
            if page is None:
                page = self.scopes[key] = Page(build, monotonic())
                if len(self.scopes) > MAX_SCOPES:
                    self.scopes.popitem(last=False)
                self.wake.set()
            else:
                page.touched = monotonic()
                self.scopes.move_to_end(key)
                self.wake.set()
        at = utc()
        packet = page.packet
        if packet is None and key is None:
            saved = self.prepared.frame('dashboard', at=at)
            # An older prepared page used a different presentation contract.
            if saved.get('worktable') and saved.get('snapshot_version'):
                packet = saved
        if packet is None:
            state = 'unavailable' if page.failed else 'preparing'
            return web.json_response(dict(worktable=True, snapshot_state=state), headers=HEADERS)

        deadline = stamp(packet['snapshot_built_at']) + timedelta(seconds=STALE_SECONDS)
        state = 'delayed' if page.failed or at >= deadline else 'ready'
        version = packet['snapshot_version']
        headers = {**HEADERS, 'ETag': f'"{version}"', 'Server-Timing': 'worktable;desc="published page"'}
        if state == 'ready' and known_version == headers['ETag']:
            return web.Response(status=304, headers=headers)
        return web.json_response(dict(packet, snapshot_state=state, snapshot_valid_until=deadline.isoformat(),
                                      served_at=at.isoformat()), headers=headers)

    async def run(self):
        while True:
            self.wake.clear()
            now = monotonic()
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
            try:
                packet = await page.build()
                if packet is None:
                    page.due = monotonic() + REFRESH_SECONDS
                    continue
                packet.update(worktable=True, snapshot_built_at=packet['read_at'], snapshot_version=uuid4().hex)
                if len(_encoded(packet)) > MAX_FRAME_BYTES:
                    raise ValueError('Dashboard worktable exceeds its publication capacity')
                if page is self.default:
                    try:
                        with self.prepared.producer_lock('dashboard'):
                            self.prepared.publish('dashboard', packet)
                            packet = self.prepared.frame('dashboard')
                    except BlockingIOError:
                        # This process can still serve its own completed frame.
                        pass
            except Exception as error:
                if not page.failed:
                    failure(__name__, 'publish_dashboard_worktable', error)
                page.failed = True
            else:
                page.packet = packet
                page.failed = False
            page.due = monotonic() + REFRESH_SECONDS
