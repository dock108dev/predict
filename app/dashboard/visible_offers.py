"""Short-lived foreground priorities. Never accept prices or revisions from a browser."""
import asyncio
from time import monotonic

from aiohttp import web

from app.diagnostics import failure
from app.owned_work import joined_thread
from app.storage.native_trading_views import VIEW_CAPACITY, VIEW_CHANNEL, VIEW_LIMIT, merge_view_deadlines, valid_view_ids
from app.storage.native_trading_views import OVERDUE_SECONDS, RANKED_PREFIX
from app.storage.store import stamp
from .local_security import HEADERS, PublicRequestError, read_json

DEDUP_SECONDS = 5
RETRY_SECONDS = 1


class VisibleOffers:
    def __init__(self, connector):
        self.connector = connector
        self.deadlines = {}
        self.sending = False
        self.pending = {}
        self.notified_until = {}
        self.retry_at = 0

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
        if self.connector is not None and not await self.note(ids):
            return web.Response(status=503, headers={**HEADERS, 'Retry-After': str(RETRY_SECONDS)})
        return web.Response(status=204, headers=HEADERS)

    async def _send(self, batch):
        # A cancelled handler still joins its worker. Preserve the actual
        # outcome even when joined_thread must propagate cancellation.
        committed = False

        def notify():
            nonlocal committed
            self._notify(batch)
            committed = True

        try:
            await joined_thread(__name__, 'visible_offer_notice', notify)
        except Exception as error:
            failure(__name__, 'visible_offer_notice', error)
        finally:
            now = monotonic()
            if committed:
                # Successful context exit proves SQL completion only. A
                # collector may be disconnected, so keep periodic heartbeats.
                for cid in batch:
                    self.pending.pop(cid, None)
                    if self.deadlines.get(cid, 0) > now:
                        self.notified_until[cid] = now + DEDUP_SECONDS
            else:
                self.retry_at = now + RETRY_SECONDS
        return committed

    async def note(self, ids):
        now = monotonic()
        # Local demand remains useful during a notification outage. Only a
        # successful send can suppress an ID in a later report.
        self.deadlines = merge_view_deadlines(self.deadlines, ids, now)
        self.notified_until = {cid: end for cid, end in self.notified_until.items()
                               if end > now and cid in self.deadlines}
        self.pending = dict.fromkeys(cid for cid in (*self.pending, *ids)
                                     if cid in self.deadlines and cid not in self.notified_until)
        if self.pending and not self.sending and now >= self.retry_at:
            self.sending = True
            try:
                # Keep a single owner, oldest pending IDs first. At most one
                # pass over capacity even if tabs keep submitting new work.
                for _ in range(VIEW_CAPACITY // VIEW_LIMIT):
                    now = monotonic()
                    batch = tuple(cid for cid in self.pending if self.deadlines[cid] > now)[:VIEW_LIMIT]
                    if not batch or not await self._send(batch):
                        break
            finally:
                self.sending = False
        now = monotonic()
        return all(self.notified_until.get(cid, 0) > now for cid in ids)


class RankedBooks:
    """Coalesce default pages without making HTTP publication wait on a notification."""

    def __init__(self, connector):
        self.connector = connector
        self.pending = asyncio.Queue(maxsize=1)
        self.sent_hints = False

    def offer(self, landing):
        if self.pending.full():
            self.pending.get_nowait()
        self.pending.put_nowait(landing)

    def _notify(self, landing):
        at = stamp(landing['snapshot_built_at'])
        ids = []
        for row in landing['rows'][:VIEW_LIMIT]:
            if (row.get('venue') != 'polymarket_us' or row.get('upcoming_unranked')
                    or (row.get('calculation') or {}).get('net_ev_ratio') is None):
                continue
            received = (row.get('times') or {}).get('received_at')
            if received and (at - stamp(received)).total_seconds() >= OVERDUE_SECONDS:
                ids.append(row['id'])
        # Only send an empty list to clear outstanding hints. A page with
        # no ranked Polymarket work otherwise needs no database connection.
        if not ids and not self.sent_hints:
            return
        if ids and not valid_view_ids(ids):
            return
        with self.connector() as db:
            db.execute('SELECT pg_notify(%s, %s)', (VIEW_CHANNEL, RANKED_PREFIX + ','.join(ids)))
        self.sent_hints = bool(ids)

    async def run(self):
        while True:
            landing = await self.pending.get()
            try:
                await joined_thread(__name__, 'ranked_book_notice', self._notify, landing)
            except Exception as error:
                failure(__name__, 'ranked_book_notice', error)
            finally:
                del landing
