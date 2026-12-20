"""Short-lived foreground priorities. Never accept prices or revisions from a browser."""
from time import monotonic

from aiohttp import web

from app.owned_work import joined_thread
from app.storage.native_trading_views import VIEW_CHANNEL, VIEW_LIMIT, VIEW_TTL, merge_view_deadlines, valid_view_ids
from .local_security import HEADERS, PublicRequestError, read_json


class VisibleOffers:
    def __init__(self, connector):
        self.connector = connector
        self.deadlines = {}
        self.sending = False
        self.pending = {}

    def visible_ids(self):
        now = monotonic()
        return tuple(cid for cid, end in self.deadlines.items() if end > now)

    def _notify(self, ids):
        with self.connector() as db:
            db.execute('SELECT pg_notify(%s, %s)', (VIEW_CHANNEL, ','.join(ids)))

    async def report(self, request):
        ids = await read_json(request)
        if not valid_view_ids(ids):
            raise PublicRequestError('Expected a bounded list of visible offer IDs.')
        if self.connector is not None:
            await self.note(ids)
        return web.Response(status=204, headers=HEADERS)

    async def note(self, ids):
        now = monotonic()
        # Heartbeats refresh priority even when an open view only receives 304s.
        if all(self.deadlines.get(cid, 0) > now + VIEW_TTL - 5 for cid in ids):
            return
        self.deadlines = merge_view_deadlines(self.deadlines, ids, now)
        # Only one notification in flight per web process. Coalesce overlapping reports.
        self.pending = dict.fromkeys(cid for cid in self.deadlines if cid in ids or cid in self.pending)
        if self.sending:
            return
        self.sending = True
        try:
            while self.pending:
                batch = tuple(self.pending)[:VIEW_LIMIT]
                for cid in batch:
                    del self.pending[cid]
                await joined_thread(__name__, 'visible_offer_notice', self._notify, batch)
        finally:
            self.sending = False
