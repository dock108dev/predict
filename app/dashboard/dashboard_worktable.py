"""Publish Dashboard worktables for the default and active custom stakes."""

import asyncio
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from collections.abc import Awaitable, Callable
from time import monotonic
from uuid import uuid4

from aiohttp import web

from app.diagnostics import failure
from app.owned_work import joined_thread
from app.storage.native_trading_dashboard import (
    ALTERNATE_ODDS_LIMIT, DASHBOARD_LIVE_MAX_HEADS, DASHBOARD_REFRESH_SECONDS as REFRESH_SECONDS, NOVIG_HEAD_BATCH,
)
from app.storage.native_trading_values import DASHBOARD_MIN_DEPTH_USD
from app.storage.store import hashed, stamp
from .dashboard_snapshot import DEFAULT_VIEW, DashboardSnapshot, apply_saved_availability, apply_saved_deadlines, page_etag
from .local_security import HEADERS
from .prepared_views import MAX_FRAME_BYTES, VIEW_TTL, _encoded, utc


# A visible Dashboard polls the published page every five seconds. Leave
# room between builds. Keep one optional basis beside the default worktable.
# Do not phase-lock to a 250 ms sequence of REST responses. Re-read on
# demand only, with one in-flight build and at most one following wake.
NOVIG_READ_INTERVAL = 0.05
DELIVERY_STATUS_SECONDS = 30
SLOW_BUILD_SECONDS = 30
ACTIVE_SECONDS = 60
MAX_CUSTOM_BASES = 1


@dataclass
class Page:
    build: Callable[[], Awaitable[DashboardSnapshot]]
    touched: float
    due: float = 0
    snapshot: DashboardSnapshot | None = None
    failed: bool = False
    started: float | None = None
    novig_snapshot: DashboardSnapshot | None = None
    novig_failed: bool = False
    pending_heads: dict = field(default_factory=dict)
    continuation: tuple | None = None
    reconcile_after: datetime | None = None
    projection: DashboardSnapshot | None = None
    trace_until: float = 0
    turns: deque = field(default_factory=lambda: deque(maxlen=16))


class DashboardWorktable:
    def __init__(self, prepared, build_default, availability=None, build_novig=None):
        self.prepared = prepared
        self.default = Page(build_default, monotonic())
        self.scopes = OrderedDict()
        self.wake = asyncio.Event()
        self.default_requested = 0
        self.default_built = -1
        self.default_earliest = 0
        self.default_active_earliest = 0
        self.default_viewed = False
        self.availability = availability
        self.availability_signal = asyncio.Event()
        self.build_novig = build_novig
        self.novig_wake = asyncio.Event()
        self.novig_notice = None
        self.novig_queued_at = None
        self.novig = {'unknown': True} if availability else {}

    def invalidate_default(self):
        self.default_requested += 1
        self.wake.set()

    def invalidate_availability(self):
        self.availability_signal.set()
        self.invalidate_default()
        self.invalidate_novig()

    def invalidate_novig(self, notice=None):
        if not self.novig_wake.is_set():
            self.novig_queued_at = utc().isoformat()
        if notice:
            self.novig_notice = {k: v for k, v in notice.items() if k != 'novig_heads'}
            if heads := notice.get('novig_heads'):
                for page in (self.default, *self.scopes.values()):
                    # A hot offer cannot keep an older quiet ID out of the
                    # next priority batch indefinitely.
                    for identity, revision in heads.items():
                        page.pending_heads.pop(identity, None)
                        page.pending_heads[identity] = revision
                    if notice.get('novig_heads_overflow') or len(page.pending_heads) > DASHBOARD_LIVE_MAX_HEADS:
                        # An evicted hint must never restore a saved price.
                        page.reconcile_after = utc()
                        page.continuation = None
                    while len(page.pending_heads) > DASHBOARD_LIVE_MAX_HEADS:
                        del page.pending_heads[next(iter(page.pending_heads))]
        self.novig_wake.set()

    async def run_novig(self, notify):
        """One coalesced Novig read lane independent of the wide publisher."""
        while True:
            await self.novig_wake.wait()
            cycle = monotonic()
            queued_at = self.novig_queued_at
            self.novig_wake.clear()
            notice, self.novig_notice = self.novig_notice, None
            retry = False
            # A recently viewed custom stake should not wait for an idle
            # default projection. Still service every active scope per wake.
            pages = [(None, self.default), *self.scopes.items()]
            for key, page in sorted(pages, key=lambda pair: -pair[1].touched):
                if monotonic() - page.touched >= ACTIVE_SECONDS:
                    continue
                started = monotonic()
                started_at = utc().isoformat()
                try:
                    previous = page.novig_snapshot
                    pending = page.pending_heads.copy()
                    options = {}
                    if previous and previous.novig_generations:
                        options['previous_novig'] = (previous.packet['fee_mode'], previous.expired_novig_generations(),
                                                     previous.novig_generations)
                    if pending:
                        options['changed_ids'] = tuple(pending)[:NOVIG_HEAD_BATCH]
                    if page.continuation:
                        options['continuation'] = page.continuation
                    snapshot = await self.build_novig(key, **options)
                except Exception as error:
                    if not page.novig_failed:
                        failure(__name__, 'publish_dashboard_novig', error)
                    page.novig_failed = True
                    retry = True
                    continue
                page.novig_failed = False
                if page.novig_snapshot and snapshot.at <= page.novig_snapshot.at:
                    continue
                # Only this turn's authoritative reads can acknowledge a
                # notice. A second commit during hydration remains fenced.
                # The SQL priority set (128 changed + 240 foreground)
                # always fits ahead of the 512-head cut. A changed ID
                # missing even there was deleted or left this projection.
                if snapshot.novig_reads is not None:
                    for identity in options.get('changed_ids', ()):
                        snapshot.novig_reads.setdefault(identity, snapshot.at)
                for identity in snapshot.novig_reads or ():
                    if identity in pending and page.pending_heads.get(identity) == pending[identity]:
                        del page.pending_heads[identity]
                page.continuation = snapshot.packet.pop('novig_continuation', None)
                hydrated = len(snapshot.novig_reads or {})
                deferred = snapshot.packet.pop('novig_deferred_heads', 0)
                if started < page.trace_until:
                    included = {row['id']: row['revision'] for row, *_ in snapshot._quotes()
                                if page.pending_heads.get(row['id'], row['revision']) == row['revision']}
                    excluded = [cid for cid in snapshot.novig_reads or () if cid not in included]
                if page.novig_snapshot:
                    snapshot.retain_novig(page.novig_snapshot,
                                          keep_removals_since=snapshot.at - timedelta(seconds=VIEW_TTL['dashboard']))
                built_at = self.finish(snapshot, started)
                # A coalesced wake is representative. Only the actual hydrated
                # row's exact revision establishes whether this read included it.
                frame = snapshot.packet
                delivery = dict(version=frame['snapshot_version'], ready_at=built_at.isoformat(),
                                queued_at=queued_at, started_at=started_at,
                                selected_at=frame.pop('novig_selected_at', None),
                                hydrated_at=frame.pop('novig_hydrated_at', None),
                                read_at=frame['read_at'], build_ms=frame['board_build_ms'],
                                hydrated_heads=hydrated, recent_heads=len(snapshot.novig_generations) + deferred,
                                deferred_heads=deferred,
                                read_ms=frame.get('board_read_ms'), wake=notice)
                frame['novig_delivery'] = delivery
                if started < page.trace_until:
                    # Record this read only. Retained rows belong to their
                    # original ready version, even when selected again.
                    page.turns.append(dict(delivery, included=list(included.values()), excluded=excluded))
                page.novig_snapshot = snapshot
                page.projection = None
                notify(delivery)
                if deferred or page.continuation or page.pending_heads:
                    # Publish live and on-screen changes before decoding the
                    # inactive tail. A quiet source must still finish the read.
                    self.invalidate_novig()
            # Coalesce starts. A notification received during a slow build
            # has already waited through the interval.
            await asyncio.sleep(max(0, NOVIG_READ_INTERVAL - (monotonic() - cycle)))
            if retry and not self.novig_wake.is_set():
                try:
                    await asyncio.wait_for(self.novig_wake.wait(), timeout=1)
                except TimeoutError:
                    self.invalidate_novig(notice)

    @staticmethod
    def finish(snapshot, started):
        built_at = utc()
        snapshot.packet.update(worktable=True, alternate_odds_limit=ALTERNATE_ODDS_LIMIT,
                               snapshot_built_at=built_at.isoformat(), snapshot_version=uuid4().hex,
                               board_build_ms=round((monotonic() - started) * 1000, 3))
        # Retained rows keep the original ready clock when a later overlay
        # updates a different offer. Do not attribute them to its wake.
        for group in snapshot.groups:
            for row, *_ in group:
                if row.get('venue') == 'novig' and 'ready_version' not in row:
                    row.update(ready_version=snapshot.packet['snapshot_version'], ready_at=built_at.isoformat())
        return built_at

    async def refresh_availability(self):
        while True:
            self.availability_signal.clear()
            try:
                latest = await self.availability()
            except Exception as error:
                if not self.novig.get('unknown'):
                    failure(__name__, 'dashboard_availability', error)
                latest = dict(self.novig, unknown=True)
            if latest != self.novig:
                self.novig = latest
                self.invalidate_default()
                # The first narrow read may already have notified tabs
                # while the old interruption still masked this revision.
                if self.build_novig:
                    self.invalidate_novig()
            try:
                await asyncio.wait_for(self.availability_signal.wait(), timeout=REFRESH_SECONDS)
            except TimeoutError:
                pass

    def response(self, key, build, known_version, selection, options, *, trace_after=None):
        started = monotonic()
        if key is None:
            page = self.default
            self.default_viewed = True
        else:
            page = self.scopes.get(key)
            if page is None:
                page = self.scopes[key] = Page(build, monotonic())
                if len(self.scopes) > MAX_CUSTOM_BASES:
                    self.scopes.popitem(last=False)
                self.wake.set()
            else:
                self.scopes.move_to_end(key)
                self.wake.set()
        inactive = monotonic() - page.touched >= ACTIVE_SECONDS
        page.touched = monotonic()
        if trace_after is not None:
            page.trace_until = page.touched + ACTIVE_SECONDS
        if self.build_novig and (inactive or page.novig_snapshot is None or page.novig_failed):
            self.invalidate_novig()
        at = utc()
        snapshot = page.snapshot
        novig = page.novig_snapshot
        novig_only = False
        projection_ms = 0
        if novig and at < stamp(novig.packet['snapshot_built_at']) + timedelta(seconds=VIEW_TTL['dashboard']):
            if snapshot is None or at >= stamp(snapshot.packet['snapshot_built_at']) + timedelta(seconds=VIEW_TTL['dashboard']):
                if selection['venue'] in (None, 'novig'):
                    novig_only = True
                    snapshot = novig
            elif novig.at > snapshot.at and novig.packet.get('fee_mode') == snapshot.packet.get('fee_mode'):
                if page.projection is None:
                    projecting = monotonic()
                    page.projection = snapshot.with_novig(novig)
                    projection_ms = (monotonic() - projecting) * 1000
                snapshot = page.projection
        packet = snapshot.packet if snapshot is not None else None
        default_landing = key is None and not any(selection.values()) and options == DEFAULT_VIEW
        if packet is None and default_landing:
            saved = self.prepared.frame('dashboard', at=at)
            # An older prepared page used a different presentation contract.
            # A landing page ranked at another minimum cannot establish
            # membership or ordering for this default after a restart.
            basis = (saved.get('filters') or {}).get('min_depth_usd')
            if (saved.get('worktable') and saved.get('snapshot_version')
                    and saved.get('alternate_odds_limit') == ALTERNATE_ODDS_LIMIT
                    and basis in (None, DASHBOARD_MIN_DEPTH_USD)):
                packet = saved
        overdue = page.started is not None and monotonic() - page.started >= SLOW_BUILD_SECONDS
        delayed = page.novig_failed if snapshot is novig and novig is not None else page.failed or overdue
        expires = None
        if packet is not None:
            expires = stamp(packet['snapshot_built_at']) + timedelta(seconds=VIEW_TTL['dashboard'])
            if at >= expires:
                return web.json_response(dict(worktable=True, snapshot_state='expired',
                                              served_at=at.isoformat()), headers=HEADERS)
        if packet is None:
            state = 'unavailable' if delayed else 'preparing'
            return web.json_response(dict(worktable=True, snapshot_state=state), headers=HEADERS)

        deadline = stamp(packet['snapshot_built_at']) + timedelta(seconds=DELIVERY_STATUS_SECONDS)
        if delayed:
            state = 'delayed'
        elif snapshot is None or at >= deadline:
            state = 'refreshing'
        else:
            state = 'ready'
        historical = options['view'] == 'all'
        pending_heads = {} if historical else page.pending_heads
        if not historical and snapshot is not None and page.reconcile_after:
            # Restore each Novig side as soon as it has a post-overflow SQL
            # read. Other venues remain available during reconciliation.
            if not novig_only and page.snapshot.at > page.reconcile_after:
                page.reconcile_after = None
            else:
                pending_heads = pending_heads.copy()
                for row, *_ in snapshot._quotes():
                    if row['venue'] != 'novig':
                        continue
                    if snapshot is not page.snapshot:
                        checked = novig.at if novig.novig_reads is None else novig.novig_reads.get(row['id'])
                        if checked and checked > page.reconcile_after:
                            continue
                    pending_heads[row['id']] = ''  # No revision can match a lost hint.
        version = packet['snapshot_version']
        availability_revision = hashed(None if historical else self.novig)
        live = snapshot is not None and not historical
        eligibility = snapshot.eligibility_revision(at, options['horizon']) if live else None
        etag = page_etag(version, {**selection, **{name: str(value) for name, value in options.items()},
                                   'alternate_odds_limit': ALTERNATE_ODDS_LIMIT,
                                   'availability': availability_revision, 'pending': pending_heads, 'eligibility': eligibility,
                                   'quote_expiry': snapshot.quote_expiry_revision(at) if live else 0})
        headers = {**HEADERS, 'ETag': f'"{etag}"', 'Server-Timing': f'worktable;dur={(monotonic() - started) * 1000:.3f}'}
        if state == 'ready' and known_version == headers['ETag']:
            return web.Response(status=304, headers=headers)
        selecting = monotonic()
        if snapshot is not None:
            packet = snapshot.select(**selection, **options, novig=self.novig, at=at,
                                     current_book_first=snapshot is novig, pending_heads=pending_heads)
            if novig_only:
                packet.update(valuation_coverage=None,
                              confirmed_venue_books=dict(packet['confirmed_venue_books'], venues=[]),
                              venue_books=[{name: value for name, value in entry.items() if name != 'known_markets'}
                                           for entry in packet['venue_books'] if entry['venue'] == 'novig'])
        else:
            landing = apply_saved_availability(apply_saved_deadlines(packet, at), at)
            # Only the first page survives a restart. If it now needs a
            # replacement from page two, don't claim an incomplete total.
            if packet.get('total', 0) > len(packet['rows']) > len(landing['rows']):
                state = 'unavailable' if delayed else 'preparing'
                return web.json_response(dict(worktable=True, snapshot_state=state), headers=HEADERS)
            packet = landing
        selected = monotonic()
        if trace_after is not None:
            turns = list(page.turns)
            previous = next((i for i, turn in enumerate(turns) if turn['version'] == trace_after), None)
            packet = dict(packet, delivery_turns=turns[previous + 1:] if previous is not None else turns,
                          delivery_gap=trace_after != 'start' and previous is None)
        headers['Server-Timing'] = (f'worktable;dur={(selected - started) * 1000:.3f}, '
                                    f'projection;dur={projection_ms:.3f}, select;dur={(selected - selecting) * 1000:.3f}')
        return web.json_response(dict(packet, operation_id=uuid4().hex,
                                      snapshot_etag=etag, snapshot_state=state,
                                      availability_revision=availability_revision,
                                      publication_revision=packet['read_at'], delivery_due_at=deadline.isoformat(),
                                      snapshot_valid_until=deadline.isoformat(),
                                      snapshot_expires_at=expires.isoformat(),
                                      served_at=at.isoformat(), **({'novig_only': True} if novig_only else {})), headers=headers)

    def _finish_wide(self, snapshot, started, default):
        # This snapshot is still private to the builder. Finish selection
        # and the atomic saved-page write before sharing it with HTTP.
        built_at = self.finish(snapshot, started)
        if not default:
            return
        landing = snapshot.select(None, None, None, **DEFAULT_VIEW, at=built_at)
        deadlines = snapshot.quote_expiries[snapshot.quote_expiry_revision(built_at):]
        landing['quote_recheck_at'] = deadlines[0].isoformat() if deadlines else None
        try:
            with self.prepared.producer_lock('dashboard'):
                if len(_encoded(landing)) <= MAX_FRAME_BYTES:
                    self.prepared.publish('dashboard', landing)
        except BlockingIOError:
            # This process can still serve its own completed frame.
            pass

        return landing

    def _default_due(self, now):
        if self.default_requested == self.default_built:
            return self.default.due
        active = self.default_viewed and now - self.default.touched < ACTIVE_SECONDS
        earliest = self.default_active_earliest if active and not self.scopes else self.default_earliest
        return min(self.default.due, earliest)

    async def run(self, notify=None, ranked=None):
        while True:
            self.wake.clear()
            now = monotonic()
            for key, cached in tuple(self.scopes.items()):
                if now - cached.touched >= ACTIVE_SECONDS:
                    del self.scopes[key]
            page, due = self.default, self._default_due(now)
            for custom in self.scopes.values():
                if custom.due < due:
                    page, due = custom, custom.due
            if due > now:
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=due - now)
                except TimeoutError:
                    pass
                continue
            page.started = monotonic()
            requested = self.default_requested
            snapshot = None
            try:
                snapshot = await page.build()
                landing = await joined_thread(__name__, 'finish_dashboard_worktable', self._finish_wide,
                                              snapshot, page.started, page is self.default)
            except Exception as error:
                if not page.failed:
                    failure(__name__, 'publish_dashboard_worktable', error)
                page.failed = True
            else:
                page.snapshot = snapshot
                if ranked and landing is not None:
                    ranked.offer(landing)
                page.projection = None
                page.failed = False
                # An evicted custom stake can finish building in the background.
                # Notify only once the new page is actually available to HTTP.
                if notify and (page is self.default or any(page is active for active in self.scopes.values())):
                    notify(snapshot, page is self.default)
            finally:
                finished = monotonic()
                elapsed = finished - page.started
                page.started = None
                due = finished + REFRESH_SECONDS
                page.due = due
                if page is self.default:
                    self.default_earliest = self.default_active_earliest = due
                    self.default_built = requested
                    if snapshot is not None and not page.failed:
                        # On a pending wake only, wait at least a second
                        # and four times the last complete build (including
                        # saving). Slow slates keep their existing interval.
                        self.default_active_earliest = min(due, finished + max(1, 4 * elapsed))
                        deadlines = [kickoff for kickoff, _ in snapshot.schedule if kickoff > snapshot.at]
                        reconcile = DELIVERY_STATUS_SECONDS
                        if deadlines:
                            reconcile = min(reconcile, (min(deadlines) - utc()).total_seconds())
                        page.due = max(due, monotonic() + reconcile)
