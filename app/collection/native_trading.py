"""Independent native discovery and paced, deduplicated Dashboard book refresh."""

import asyncio
from collections import Counter, defaultdict, deque
from contextlib import aclosing, asynccontextmanager
from datetime import timedelta
from itertools import count, islice
from os import environ
from threading import Event
from time import monotonic
from uuid import uuid4

from app.comparison import main_first
from app.comparison.native_evidence import native_book
from app.comparison.native_observation import (
    PMUS_STREAM, PMUS_STREAM_LANE, REST_LANES, STREAM_GAP, SYNCHRONIZED_STREAM, WITHDRAWALS,
    adopt, confirmed_after_lane_interruption, discovery_only, identity, quote_lane, stream_witness,
)
from app.comparison.source_clock import NATIVE_BOOK_MAX_AGE_SECONDS, exchange_expiry, native_dashboard_refresh_lead
from app.diagnostics import failure, failure_details
from app.storage.native_trading_views import RANKED_PREFIX, RANKED_TTL
from app.storage.native_trading_views import VIEW_CHANNEL, merge_view_deadlines, valid_view_ids
from app.storage.store import connect, encoded, stamp

from . import native_trading_pmus_priority as priority
from .current_policy import DEFAULT, aggregate_scope, native_markets, source_paused
from .dashboard_kalshi import Catalog
from .dashboard_pmus import read as pmus
from .native_experiment_depth import KALSHI_BATCH_MARKETS, PMUS_DASHBOARD_BOOKS, ordinary_book_turn
from .native_receipt_audit import PollResults, observation_receipts, physical
from .native_trading_novig import discover as novig_discover, bindings as novig_bindings
from .native_trading_pmus_stream import distant_identity_scope as pmus_distant_scope, subscriptions as pmus_subscriptions
from .novig_experiment_depth import REQUEST_SPACING_SECONDS, book_depth
from .runtime_status import clock
from .shutdown import cancel_and_join

DISCOVERY_SECONDS = 45
READ_SECONDS = 6
BOOKS_PER_TURN = {"novig": 3, "kalshi": KALSHI_BATCH_MARKETS, "polymarket_us": PMUS_DASHBOARD_BOOKS, "prophetx": 12}
# Keep market retries within the former half-second lock wait. No SQL
# session or local publication slot is held between attempts.
NOVIG_MARKET_BACKOFF = (.025, .05, .1, .125, .2)
MAX_BINDINGS = 32768
WRITE_BATCH = 24
# One busy writer transaction saw 1,327 audit receipts across four
# subscriptions. Keep flushes small and allow a burst during the write.
RECEIPT_FLUSH = 512
RECEIPT_BUFFER = 4096
IDENTITY_RECHECK_LEAD = timedelta(seconds=18)
IDENTITY_RETRY_WAIT = timedelta(seconds=15)
DISTANT_IDENTITY_INTERVAL = timedelta(seconds=30)
IDENTITY_PRIORITY_WINDOW = timedelta(hours=2)
DASHBOARD_DISCOVERY_WINDOW = timedelta(hours=24)
COLD_BOOK_INTERVAL = timedelta(seconds=30)
TURN_PAUSE_SECONDS = 2
STREAM_BATCH_SECONDS = .5
PUBLICATION_MAINTENANCE_INTERVAL = timedelta(minutes=1)
SGO_MONITOR_ADMISSION_PENDING = 'sgo_monitor_admission_pending'
REST_STALL_TURNS = 2
# Match the publication owner's maximum number of active game anchors.
# SQL remains authoritative if an event falls outside the hint buffer.
MAX_REFERENCE_HINTS = 4096


class VenueWriter:
    """One active publication turn and at most the next bounded read per venue."""

    def __init__(self, group, activity, now):
        self.group, self.now = group, now
        self.active = None
        self.waiting = {}
        self.queue = activity["publication_queue"] = dict(waiting_sides=0, waiting_bytes=0, active_sides=0)

    def _measure(self):
        # During one read the fallback and stream can both be waiting.
        rows = self.waiting.values()
        self.queue.update(waiting_sides=sum(row[0] for row in rows),
                          waiting_bytes=sum(row[1] for row in rows),
                          waiting_since=min((row[2] for row in rows), default=None),
                          oldest_waiting_at=min((row[3] for row in rows), default=None))

    async def drain(self, observations):
        if self.active is None or not observations:
            return
        if self.active.done():
            await self.active
            return
        # Measure the serialized waiting payload only on backpressure.
        # The source page limits and MAX_BINDINGS bound an entire turn.
        ticket = object()
        now = self.now()
        oldest = min((stamp(book['received_at']) for book in observations.values()
                      if book.get("received_at")), default=now)
        self.waiting[ticket] = (len(observations), sum(len(encoded(book)) for book in observations.values()),
                                now.isoformat(), oldest.isoformat())
        self._measure()
        waiting = monotonic()
        try:
            await self.active
        finally:
            del self.waiting[ticket]
            self._measure()
            self.queue["last_wait_ms"] = round((monotonic() - waiting) * 1000, 3)

    def start(self, publish, observations):
        async def write():
            started = monotonic()
            self.queue.update(active_sides=len(observations), started_at=self.now().isoformat())
            try:
                await publish(observations)
            finally:
                self.queue.update(active_sides=0, last_service_ms=round((monotonic() - started) * 1000, 3))

        self.active = self.group.create_task(write())


def _merge_changed_events(waiting, incoming):
    """Keep the earliest position when successive receipts change the same game."""
    return tuple(islice(dict.fromkeys((*waiting, *incoming)), MAX_REFERENCE_HINTS))


def _worker_failure(error):
    # TaskGroup's outer traceback ends in __aexit__. Retain a bounded leaf
    # location without exception messages, HTTP bodies or frame locals.
    while isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    return failure_details(error)


def _purchase_window(start, at):
    return main_first.CLOSE < start - at <= main_first.OPEN['main']


def _covered(stream, binding, at, expiry):
    # Continuity suffices for display. A quiet subscription must yield a
    # normal refresh slot before its executable evidence runs out.
    through = at + timedelta(seconds=READ_SECONDS)
    if (_purchase_window(stamp(binding['scheduled_start']), at)
            and (expiry is None or exchange_expiry(binding, expiry) <= through)):
        return stream.covers(binding, through=through)
    return stream.covers(binding)


def _book_game(row):
    event = next(iter(row[-1].values()))["_record"]["event"]
    return event.get("occurrence_id") or row[2][1]


def _choose_books(due, limit, *, at=None, reference_mains=()):
    def main(row):
        return any(cid in reference_mains for cid in row[-1]) or all(
            binding["_record"].get("comparison_source_metadata", {}).get("alternate") is False
            for binding in row[-1].values()
        )

    # Promote at most half the existing slots. Keep the oldest due
    # strike, then prioritize one main per open occurrence. Count both
    # against the game before distributing the remaining strikes.
    if at is not None and limit >= 2 and len(due) > limit:
        selected = [due[0]]
        positions = Counter()
        promoted = set()
        for row in due:
            if not _purchase_window(row[1], at):
                continue
            game = _book_game(row)
            if row is due[0]:
                positions[game] += 1
                if main(row):
                    promoted.add(game)
            elif len(promoted) < limit // 2 and game not in promoted and main(row):
                selected.append(row)
                promoted.add(game)
                positions[game] += 1
        reserved = {row[2] for row in selected}
        # An unused main slot can still promote another main within a
        # game's own turns. It cannot displace a less-served occurrence.
        extra = limit // 2 - len(promoted)
        remaining = [row for row in due if row[2] not in reserved and _purchase_window(row[1], at)]
        if extra:
            preferred = {row[2] for row in islice(filter(main, remaining), extra)}
            remaining.sort(key=lambda row: row[2] not in preferred)
        ranked = []
        for order, row in enumerate(remaining):
            game = _book_game(row)
            ranked.append((positions[game], order, row))
            positions[game] += 1
        if positions:
            selected.extend(row for _, _, row in sorted(ranked)[:limit - len(selected)])
            if len(selected) == limit:
                return selected
            reserved = {row[2] for row in selected}
            return selected + list(islice((row for row in due if row[2] not in reserved), limit - len(selected)))

    mains = list(islice(filter(main, due), limit // 2))
    reserved = {row[2] for row in mains}
    return mains + list(islice((row for row in due if row[2] not in reserved), limit - len(mains)))


class NativeTrading:
    def __init__(self, owner, *, connector=connect, now=clock):
        self.owner, self.connector, self.now = owner, connector, now
        self.catalog = Catalog()
        self.bindings = {}
        self.attempted = {}
        self.pmus_rotation = 0
        self.pmus_displaced = None
        self.pmus_swap = None
        self.pmus_overdue = []
        self.pmus_priority_until = 0
        self.pmus_renewals = set()
        self.planned_books = {}
        self.discovered = {}
        self.restart_events = {venue: {} for venue in REST_LANES}
        self.last_recovery = {}
        self.references = {}
        self.reference_main_lines = {}
        self.priced_expiries = {}
        self.task = None
        self.novig_attempts = None
        self.novig_catalog_after = {}
        self.last_pruned = None
        self.snapshot_prune_at = None
        self.yield_after_prune = False
        self.last_identity_policy_check = None
        self.reference_rotation = {}
        self.reference_turns_since_identity = 0
        self.changed_reference_events = ()
        self.view_ready = asyncio.Event()
        self.view_deadlines = {}
        self.view_requested = False
        self.maintenance_ticket = None
        self.maintenance_queued_at = None
        self.maintenance_operation = None
        self.maintenance_refusal = None
        self.maintenance_work = asyncio.Event()
        self.storage_rotation = asyncio.Event()
        self.maintenance_work.set()
        self.reference_arrived = asyncio.Event()
        self.publication_turn = asyncio.Condition()
        self.exchange_writers = int(environ.get("PREDICT_EXCHANGE_WRITERS", "2"))
        if self.exchange_writers not in (1, 2):
            raise ValueError("PREDICT_EXCHANGE_WRITERS must be 1 or 2")
        self.exact_publication_turn = asyncio.Lock()
        self.publication_active = False
        self.active_exchanges = set()
        self.last_slot_maintenance = False
        self.promoted_book = None
        self.repay_ordinary = False
        self.reference_backlog = False
        self.due_publications = deque()
        self.ordinary_publications = deque()
        self.pending_publications = {}
        self.prophetx = None
        self.stream = None
        self.receipt_evidence = defaultdict(dict)
        self.receipt_gaps = Counter()
        self.rest_sequences = Counter()
        self.last_writer_retry = {}
        self.progress = dict(
            state="starting",
            exchange_writers=self.exchange_writers,
            source_authority="official_venue_apis",
            access_gaps={"prophetx": "production_market_data_key_required"},
            league_access_gaps={"prophetx": {}},
            feed_activity={},
            quote_lanes={**{lane: dict(provider=venue, state="quiet", threshold_turns=REST_STALL_TURNS)
                            for venue, lane in REST_LANES.items()},
                         PMUS_STREAM_LANE: dict(provider="polymarket_us", state="quiet")},
            workers={},
        )

    def _rest_turn_finished(self, native, venue, attempts):
        lane = self.progress["quote_lanes"][REST_LANES[venue]]
        deadline = asyncio.get_running_loop().time()
        owned = [(task, row) for task, row in attempts.items() if row["venue"] == venue]
        attempts = [row for _, row in owned]
        # An overlapping reader may still own a healthy request past this
        # turn's cutoff. Grade its transport only at completion or its own
        # bounded response deadline. Headers (including 429) are recorded on arrival.
        fresh = [row for task, row in owned if row.get("ordinary_dispatch")
                 and row.get("sequence", 0) > self.rest_sequences[venue]
                 and (task.done() or row["response_deadline"] <= deadline)]
        if fresh:
            self.rest_sequences[venue] = max(row["sequence"] for row in fresh)
        if dispatched := [row for row in attempts if row.get("sequence")]:
            lane.setdefault("first_dispatch_at", min(row["requested_at"] for row in dispatched))
            last = max(dispatched, key=lambda row: row["requested_at"])
            lane.update(last_attempt_at=last["requested_at"], attempt_receipt_id=last["receipt_id"])
        responses = [row for row in attempts if row.get("status") is not None]
        if responses:
            last = max(responses, key=lambda row: row["response_at"])
            lane.update(missed_turns=0, last_response_at=last["response_at"],
                        last_http_status=last["status"], response_receipt_id=last["receipt_id"])
        elif fresh:
            lane["missed_turns"] = lane.get("missed_turns", 0) + 1

        now = self.now()
        reason_codes = {row.get("reason") for row in attempts}
        blocked_until = getattr(native, "blocked_until", {}).get(venue)
        if blocked_until is not None and now < blocked_until:
            lane.update(state="waiting", reason="provider_retry_after",
                        next_due_at=blocked_until.isoformat())
            return
        if "native_dashboard_source_budget" in reason_codes:
            lane.update(state="deferred", reason="native_dashboard_source_budget")
            return
        if not fresh:
            return
        if responses:
            if all(row["status"] != 200 for row in responses):
                lane.update(state="deferred", reason="native_rest_http_response")
            elif lane.get("state") not in ("receiving", "recovering"):
                lane.update(state="running", reason=None)
            return
        if lane["missed_turns"] < REST_STALL_TURNS:
            return
        at = now.isoformat()
        if confirmed_after_lane_interruption(lane):
            lane["interrupted_through"] = at
        if not self.enabled(venue):
            lane.update(state="waiting", reason="native_source_paused")
            return
        if lane.get("retry_at", "") > at:
            state = "failed" if lane.get("recovery_escalated") else "backoff"
            lane.update(state=state, reason="native_rest_no_response", stage="transport")
            return
        if any(not task.done() and row.get("response_deadline", 0) > deadline and row.get("status") is None
               for task, row in owned):
            lane.update(state="waiting", reason="native_rest_transport_response_pending", stage="transport")
            return
        if not native.replace_transport(venue):
            lane.update(state="stalled", reason="native_rest_transport_cleanup_pending", stage="transport")
            return
        config = self.owner.service.config
        repeats = lane.get("recovery_count", 0) + 1
        retries = config.get("backoff_seconds", DEFAULT["backoff_seconds"])
        limit = config.get("reconnect_failures", DEFAULT["reconnect_failures"])
        escalated = repeats >= limit
        delay = max(READ_SECONDS + TURN_PAUSE_SECONDS, retries[min(repeats - 1, len(retries) - 1)])
        if escalated:
            delay = max(delay, config.get("rediscovery_seconds", DEFAULT["rediscovery_seconds"]))
        lane.update(state="failed" if escalated else "recovering", reason="native_rest_no_response", stage="transport",
                    recovery_count=repeats, recovery_started_at=at, recovery_escalated=escalated, missed_turns=0,
                    retry_at=(now + timedelta(seconds=delay)).isoformat())

    async def _read_ordinary_rest(self, native, pending, cutoff, *, completed_polls=None):
        # Keep the expiry renewal first. Rotate the starting market among
        # the remaining selected books, keeping both sides together.
        # Otherwise a tight book allowance can strand the same last market.
        if len(pending) > 1 and all(b["venue"] == "polymarket_us" for b in pending.values()):
            markets = defaultdict(dict)
            for cid, binding in pending.items():
                markets[binding["market_id"]][cid] = binding
            renewals = [group for mid, group in markets.items() if mid in self.pmus_renewals]
            groups = [group for mid, group in markets.items() if mid not in self.pmus_renewals]
            offset = self.pmus_rotation % len(groups) if groups else 0
            order = renewals + groups[offset:] + groups[:offset]
            pending = {cid: b for group in order for cid, b in group.items()}
        attempts = {}
        with ordinary_book_turn(attempts, completed_polls=completed_polls, discarded_poll=self._discarded_poll):
            # Use the same venue pacing as exact checkpoints so a full
            # fallback turn cannot send all six Polymarket books at once.
            result = await native.read_native(
                pending, cutoff, batch=True, pace_polymarket=True, dashboard=True
            )
        # A locally deferred book remains due. Advance rotation only on a
        # real request so repeated blocked turns cannot skip a market.
        dispatched = False
        for book in result.values():
            if book["venue"] == "polymarket_us" and book.get("receipts"):
                key = book["venue"], book["event_id"], book["market_id"]
                sent = stamp(book["receipts"][0]["requested_at"])
                self.attempted[key] = max(sent, self.attempted.get(key, sent))
                if self.pmus_swap and key == self.pmus_swap[0]:
                    self.pmus_displaced = self.pmus_swap[1]
                    self.pmus_swap = None  # Count the physical book once across both sides.
                    activity = self.progress["feed_activity"].setdefault("polymarket_us", {})
                    activity["ranked_book_requests"] = activity.get("ranked_book_requests", 0) + 1
                if key == self.pmus_displaced:
                    self.pmus_displaced = None
                dispatched = True
        if dispatched:
            self.pmus_rotation += 1
        for venue in {row["venue"] for row in attempts.values()}:
            self._rest_turn_finished(native, venue, attempts)
            if not any(row["venue"] == venue and row.get("status") == 200 for row in attempts.values()):
                continue
            lane = self.progress["quote_lanes"][REST_LANES[venue]]
            observations = [book for book in result.values() if book["venue"] == venue]
            accepted = any(not book.get("reason") or book["reason"] in WITHDRAWALS for book in observations)
            lane["missed_confirmations"] = 0 if accepted else lane.get("missed_confirmations", 0) + 1
            if lane["missed_confirmations"] >= REST_STALL_TURNS and lane.get("state") in ("running", "receiving"):
                lane.update(state="deferred", reason="native_rest_confirmation_unavailable", stage="confirmation")
        return result

    def enabled(self, venue=None):
        service = self.owner.service
        return (
            service.dispatch
            and not service.globally_stopped
            and (venue is None or not source_paused(venue, service.paused_sources))
        )

    async def start(self, novig, native):
        # Counts describe physical GETs, including ordinary requests with
        # no study running. Keep this bounded across supervised task restarts.
        self.progress["pmus_requests"] = native.pmus.counts
        self.progress["kalshi_requests"] = native.kalshi_counts
        self.progress["last_cooldowns"] = native.cooldown_origins
        self.progress["last_read_failures"] = native.last_read_failures
        # Keep one HTTP allowance across supervised Dashboard worker restarts.
        async def collect():
            await native.dashboard_call(
                self.supervise("native_dashboard", self.run, novig, native), self.owner.service.config)

        self.task = asyncio.create_task(collect(), name="predict-dashboard-public-depth")

    async def close(self):
        if self.task:
            await cancel_and_join(self.task)

    def products(self):
        from app.fees.product_schedules import read_all

        with self.connector() as db:
            return read_all(db)

    def monitor_admission_idle(self):
        service = getattr(self.owner, 'service', None)
        return getattr(getattr(service, 'sink', None), 'sgo_monitor_admission_idle', None)

    def _publication_pauses(self, db):
        runtime = db.execute(
            "SELECT runtime_id,dispatch,global_stopped,paused_sources FROM public.data_runtime WHERE singleton"
        ).fetchone()
        if not self.enabled() or runtime and (
            runtime["global_stopped"] or not runtime["dispatch"]
            or str(runtime["runtime_id"]) != self.owner.service.runtime_id
        ):
            return None
        return set(runtime["paused_sources"]) if runtime else set()

    def write(self, observations, *, timing=None, exact_quote=False, polls=None, exchange=None):
        from psycopg.errors import LockNotAvailable

        from app.storage.native_trading import EXACT_MARKET_LOCK, EXACT_QUOTE_LOCK, EXCHANGE_LOCKS, PUBLICATION_LOCK, publish
        from .runtime_status import AUTHORITY_LOCK

        monitor_idle = self.monitor_admission_idle()
        connection_started = monotonic()
        if timing is not None:
            timing["writer_started_at"] = self.now().isoformat()
        with self.connector() as db:
            # Take the session locks before the snapshot so waiters see the
            # preceding native commit and the latest runtime authority.
            # The dedicated connection releases all locks when it closes.
            lock_started = monotonic()
            if timing is not None:
                timing["connection_ms"] = round((lock_started - connection_started) * 1000, 3)
            def deferred(reason):
                if timing is not None:
                    timing["lock_and_guard_ms"] = round((monotonic() - lock_started) * 1000, 3)
                    timing["disposition"] = reason
                return dict(state="deferred", reason=reason)

            if not exact_quote and monitor_idle is not None and not monitor_idle.is_set():
                return deferred(SGO_MONITOR_ADMISSION_PENDING)
            try:
                if exact_quote:
                    identities = {(b['event_id'], b['market_id']) for b in observations.values()}
                    if len(identities) != 1 or len(observations) > 2:
                        raise ValueError('novig_exact_publication_scope')
                    # Bound database work independently of the receipt clock.
                    # publish() still validates ordering, source and lifecycle.
                    db.execute("SET lock_timeout = '500ms'")
                    if timing is not None:
                        timing['lock_stage'] = 'exact_quote'
                    db.execute('SELECT pg_advisory_lock(%s)', (EXACT_QUOTE_LOCK,))
                    event, market = next(iter(identities))
                    if timing is not None:
                        timing.update(quote_fence_ms=round((monotonic() - lock_started) * 1000, 3),
                                      lock_stage='exact_market')
                    market_started = monotonic()
                    held = db.execute('SELECT pg_try_advisory_lock(%s,hashtext(%s)) AS held',
                                      (EXACT_MARKET_LOCK, event + '|' + market)).fetchone()['held']
                    if timing is not None:
                        timing['market_fence_ms'] = round((monotonic() - market_started) * 1000, 3)
                    if not held:
                        return dict(deferred('native_publication_lock_timeout'), retry_market=True)
                    if timing is not None:
                        timing['lock_stage'] = 'authority'
                elif exchange:
                    # Different venues have disjoint offer keys. Exclusive
                    # maintenance and paid SGO writes still fence both lanes.
                    db.execute("SELECT pg_advisory_lock_shared(%s)", (PUBLICATION_LOCK,))
                    db.execute("SELECT pg_advisory_lock(%s)", (EXCHANGE_LOCKS[exchange],))
                else:
                    db.execute("SELECT pg_advisory_lock(%s)", (PUBLICATION_LOCK,))
                if timing is not None:
                    timing["publication_lock_ms"] = round((monotonic() - lock_started) * 1000, 3)
                db.execute("SELECT pg_advisory_lock_shared(%s)", (AUTHORITY_LOCK,))
                if timing is not None:
                    timing.pop('lock_stage', None)
            except LockNotAvailable:
                return deferred("native_publication_lock_timeout")
            if not exact_quote and monitor_idle is not None and not monitor_idle.is_set():
                return deferred(SGO_MONITOR_ADMISSION_PENDING)
            with db.transaction():
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                if exact_quote:
                    db.execute("SELECT set_config('statement_timeout',%s,true)", (f"{READ_SECONDS}s",))
                paused = self._publication_pauses(db)
                if paused is None:
                    return deferred("native_runtime_authority_changed")
                unpaused = {
                    key: value
                    for key, value in observations.items()
                    if self.enabled(value["venue"]) and not source_paused(value["venue"], paused)
                }
                accepted = {key: value for key, value in unpaused.items() if self._stream_valid(value)}
                shared = {key: witness["book_id"] for key, book in accepted.items()
                          if book.get("reason") != STREAM_GAP and (witness := stream_witness(book))
                          and witness["source"] == SYNCHRONIZED_STREAM}
                if shared:
                    current = {row["id"] for row in db.execute("""
                        SELECT b.id FROM public.native_book_revision b
                        LEFT JOIN public.current_source_status h ON h.venue=b.venue
                        WHERE b.id=ANY(%s) AND b.is_current AND b.sync='synchronized'
                        AND COALESCE(h.state->>'state','available') IN ('available','budget_delayed')
                        AND (h.state->>'book_continuity_lost_at' IS NULL OR
                            b.received_at::timestamptz>(h.state->>'book_continuity_lost_at')::timestamptz)
                        """, (list(shared.values()),))}
                    accepted = {key: book for key, book in accepted.items()
                                if key not in shared or shared[key] in current}
                at = self.now()
                expired = {key for key, book in accepted.items()
                           if book.get("_retry_publication") and not book.get("reason")
                           and (book.get("levels") or not book.get("complete"))
                           and book.get("valid_until") and exchange_expiry(book, stamp(book["valid_until"])) <= at}
                for key in expired:
                    del accepted[key]
                write_started = monotonic()
                prepared = {}
                if observations and not accepted:
                    result = deferred('native_book_expired' if expired else
                                      'native_stream_interrupted' if unpaused else 'native_source_paused')
                else:
                    result = publish(db, accepted, at=at,
                                 **({"exchange": exchange} if exchange else {}),
                                 **({"poll_outcomes": prepared} if polls is not None else {}),
                                 **({'timing': timing} if timing is not None else {}),
                                 **({'exact_quote': True} if exact_quote else {}))
                for key in observations.keys() - accepted.keys():
                    result.setdefault('side_outcomes', {})[key] = dict(disposition='rejected',
                        reason='native_book_expired' if key in expired else
                        'native_stream_interrupted' if key in unpaused else 'native_source_paused')
                commit_started = monotonic()
                if timing is not None:
                    timing["commit_started_at"] = self.now().isoformat()
            if polls is not None:
                # A rolled-back attempt must not supply a saved revision.
                polls.committed.update(prepared)
            if timing is not None:
                timing.update(
                    writer_as_of=at.isoformat(),
                    commit_observed_by=self.now().isoformat(),
                    lock_and_guard_ms=round((write_started - lock_started) * 1000, 3),
                    publication_and_commit_ms=round((monotonic() - write_started) * 1000, 3),
                    commit_ms=round((monotonic() - commit_started) * 1000, 3),
                    published_rows=result.get("published", 0),
                )
            return result

    def visible_offers(self):
        now = monotonic()
        self.view_deadlines = {cid: end for cid, end in self.view_deadlines.items() if end > now}
        return tuple(self.view_deadlines)

    def note_visible(self, payload):
        if payload.startswith(RANKED_PREFIX):
            value = payload.removeprefix(RANKED_PREFIX)
            ids = value.split(',') if value else []
            if not ids or valid_view_ids(ids):
                self.pmus_overdue = ids
                self.pmus_priority_until = monotonic() + RANKED_TTL
            return
        ids = payload.split(',')
        if not valid_view_ids(ids):
            return
        # Heartbeats extend the hint without issuing new work.
        now = monotonic()
        if any(self.view_deadlines.get(cid, 0) <= now for cid in ids):
            self.view_requested = True
            self.maintenance_queued_at = self.maintenance_queued_at or self.now().isoformat()
            self.reference_arrived.set()
            self.maintenance_work.set()
        self.view_deadlines = merge_view_deadlines(self.view_deadlines, ids, now)

    async def listen_views(self):
        """One autocommit listener. Hints carry no authority over source facts."""
        from .bulk_checkpoint import owned_thread

        loop = asyncio.get_running_loop()
        stopping = Event()

        def listen():
            with self.connector() as db:
                db.execute(f"LISTEN {VIEW_CHANNEL}")
                loop.call_soon_threadsafe(self.view_ready.set)
                while not stopping.is_set():
                    for notice in db.notifies(timeout=.5, stop_after=1):
                        loop.call_soon_threadsafe(self.note_visible, notice.payload)

        worker = asyncio.create_task(owned_thread(listen))
        try:
            await asyncio.shield(worker)
        finally:
            stopping.set()
            try:
                await worker
            finally:
                self.view_ready.clear()

    def _maintenance_window_open(self):
        monitor_idle = self.monitor_admission_idle()
        if not self.enabled():
            self.maintenance_refusal = 'stopped'
        elif monitor_idle is not None and not monitor_idle.is_set():
            self.maintenance_refusal = SGO_MONITOR_ADMISSION_PENDING
        else:
            self.maintenance_refusal = None
        return self.maintenance_refusal is None

    def _write_maintenance(self):
        from app.storage.native_trading import PUBLICATION_LOCK, publish, prune_snapshots
        from app.storage.native_trading_sgo_publication import drain_identity, drain_references
        from .runtime_status import AUTHORITY_LOCK

        with self.connector() as db:
            # The exact quote owns a separate commit and notification. One
            # ordinary maintenance turn tries the same lock order without
            # joining the PostgreSQL queue ahead of settled source admission.
            if not self._maintenance_window_open():
                return False
            if not db.execute("SELECT pg_try_advisory_lock(%s) held", (PUBLICATION_LOCK,)).fetchone()["held"]:
                self.maintenance_refusal = 'publication_lock_busy'
                return False
            if not db.execute("SELECT pg_try_advisory_lock_shared(%s) held", (AUTHORITY_LOCK,)).fetchone()["held"]:
                self.maintenance_refusal = 'authority_lock_busy'
                return False
            with db.transaction():
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                if not self._maintenance_window_open():
                    return False
                paused = self._publication_pauses(db)
                if paused is None:
                    self.maintenance_refusal = 'native_runtime_authority_changed'
                    return None
                at = self.now()
                prune = self.last_pruned is None or at - self.last_pruned >= PUBLICATION_MAINTENANCE_INTERVAL
                allowed = self.enabled('sportsgameodds') and not source_paused('sportsgameodds', paused)
                if self.snapshot_prune_at:
                    # Give normal material, identity and reference work the
                    # next turn, even if an entire retention horizon is due.
                    prune = not (allowed and self.yield_after_prune)
                identity_due = self.reference_turns_since_identity >= 8
                rotation = self.reference_rotation
                result = None
                # A new view or committed receipt can advance one exact turn.
                # The existing resume and material_due flags then require
                # repayment even through renewed wakes or a blocked head.
                if (allowed and not (prune and self.snapshot_prune_at)
                        and rotation.get('foreground_requested') and not rotation.get('material_due')
                        and (prune or identity_due or rotation.get('resume'))):
                    self.maintenance_operation = 'foreground_probe'
                    result = drain_references(db, at=at, paused=paused, rotation=rotation, foreground_only=True)
                check_policy = False
                if result is not None:
                    self.reference_turns_since_identity += 1
                    prune = False
                elif prune and self.snapshot_prune_at is None:
                    self.maintenance_operation = 'prune'
                    result = publish(db, {}, at=at, prune=True)
                elif not prune and allowed:
                    check_policy = (self.last_identity_policy_check is None
                                    or at - self.last_identity_policy_check >= PUBLICATION_MAINTENANCE_INTERVAL)
                    # A persistent reference refusal must not starve schedule
                    # corrections. Give identity work one bounded turn after
                    # eight reference turns, including failed attempts.
                    if identity_due:
                        self.maintenance_operation = 'identity'
                        result = drain_identity(db, at=at, paused=paused, check_policy=check_policy)
                        self.reference_turns_since_identity = 0
                    if result is None:
                        self.maintenance_operation = 'reference'
                        result = drain_references(db, at=at, paused=paused, rotation=self.reference_rotation)
                        if result is not None:
                            self.reference_turns_since_identity += 1
                            check_policy = check_policy and identity_due
                        elif not identity_due:
                            self.maintenance_operation = 'identity'
                            result = drain_identity(db, at=at, paused=paused, check_policy=check_policy)
                            self.reference_turns_since_identity = 0
                elif not prune:
                    self.maintenance_refusal = 'sportsgameodds_paused'
                    return None
                if result is None and self.snapshot_prune_at:
                    self.maintenance_operation = 'prune_snapshots'
                    result = prune_snapshots(db, self.snapshot_prune_at)
                    prune = True
            self.yield_after_prune = prune
            if prune:
                # Rejoin the ordinary writer queue between chunks. Freeze
                # this pass's horizon so new expiries cannot keep it open.
                if result.get('prune_pending'):
                    self.snapshot_prune_at = self.snapshot_prune_at or at
                else:
                    self.last_pruned = at
                    self.snapshot_prune_at = None
            if check_policy:
                self.last_identity_policy_check = at
            return result

    async def maintain_publication(self):
        from .bulk_checkpoint import owned_thread

        worker = self.progress["workers"].setdefault("native_publication_maintenance", {})
        sink = getattr(getattr(self.owner, 'service', None), 'sink', None)

        def wake(changed_events=()):
            worker['last_reference_wake_at'] = self.now().isoformat()
            self.reference_arrived.set()
            self.maintenance_queued_at = self.maintenance_queued_at or worker['last_reference_wake_at']
            if self.visible_offers():
                self.view_requested = True
            if changed_events:
                # A receipt can commit during the worker thread's SQL turn.
                # Only merge into that thread's rotation at the next boundary.
                self.changed_reference_events = _merge_changed_events(self.changed_reference_events, changed_events)
            self.maintenance_work.set()

        if sink is not None:
            sink.native_reference_wake = wake
        try:
            while True:
                try:
                    async with asyncio.timeout(PUBLICATION_MAINTENANCE_INTERVAL.total_seconds()):
                        await self.maintenance_work.wait()
                except TimeoutError:
                    pass
                # The REST polling interval is independent of committed SGO
                # work. Yield the writer between transactions and back off
                # when paused or the snapshot pool is full.
                delay = min(TURN_PAUSE_SECONDS, .2)
                self.reference_arrived.clear()
                queued = self.maintenance_queued_at or self.now().isoformat()
                self.maintenance_queued_at = queued
                sample = dict(queued_at=queued, turn_type='admission')
                self.maintenance_operation = 'admission'
                if self._maintenance_window_open():
                    self.maintenance_work.clear()
                    eligible = self.now().isoformat()
                    waiting = monotonic()
                    worker.update(eligible_at=eligible, stage='waiting_for_publication')
                    sample.update(eligible_at=eligible)
                    try:
                        async with self._publication_slot(due=False, maintenance=True):
                            wait_ms = round((monotonic()-waiting)*1000, 3)
                            sample.update(slot_acquired_at=self.now().isoformat(), slot_wait_ms=wait_ms)
                            worker.update(slot_wait_ms=wait_ms, stage='maintenance')
                            self.reference_rotation['visible_offers'] = self.visible_offers()
                            requested = self.view_requested
                            self.reference_rotation['foreground_requested'] = requested
                            self.view_requested = False
                            self.maintenance_queued_at = None
                            if self.changed_reference_events:
                                self.reference_rotation['changed_events'] = _merge_changed_events(
                                    self.reference_rotation.get('changed_events', ()), self.changed_reference_events)
                                self.changed_reference_events = ()
                            result = await owned_thread(self._write_maintenance)
                            if result is False:
                                self.view_requested |= requested
                                self.maintenance_queued_at = queued
                    except Exception:
                        self.maintenance_work.set()
                        self.view_requested = True
                        raise
                    if self.maintenance_operation in ('prune', 'prune_snapshots') and result:
                        sample.update(retired=result.get('retired', 0), prune_pending=result.get('prune_pending', False))
                        if result.get('prune_pending'):
                            delay = 0
                        self.storage_rotation.set()
                        self.storage_rotation = asyncio.Event()
                        # Release both the publication slot and SQL session
                        # locks before attempting optional space recovery.
                        if self.maintenance_operation == 'prune':
                            from app.storage.receipt_audit import reclaim_empty
                            sample['reclaimed_tables'] = await owned_thread(reclaim_empty, self.connector)
                    if result is not None:
                        self.maintenance_work.set()
                    # A useful turn proves there may be more debt. After a
                    # refusal or an empty probe rejoin ordinary FIFO instead.
                    self.reference_backlog = bool(result and result.get('reference_turn')
                                                  and result.get('published')
                                                  and result.get('state') != 'deferred')
                    if result is not False and not self.maintenance_refusal:
                        worker["last_completed_at"] = self.now().isoformat()
                        sample['commit_observed_by'] = worker['last_completed_at']
                    if result:
                        sample.update(published=result.get('published', 0), reason=result.get('reason'))
                    if result and (turn := result.get("reference_turn")):
                        self.maintenance_operation = ('foreground' if turn.get('visible_priority') else
                                                      'material' if turn.get('material_priority') else 'ordinary')
                        sample.update(event_id=turn['event_id'], completed=turn.get('completed', False),
                                      disposition=turn['disposition'])
                        latest = dict(turn, commit_observed_by=worker["last_completed_at"],
                                      writer_eligible_at=eligible, slot_wait_ms=wait_ms,
                                      queued_at=queued, slot_acquired_at=sample['slot_acquired_at'],
                                      published=result["published"])
                        if turn.get('completed') and not turn.get('paused_venues'):
                            worker["completed_generations"] = worker.get("completed_generations", 0) + 1
                        worker["published_references"] = worker.get("published_references", 0) + result["published"]
                        worker["reference_turns"] = (worker.get("reference_turns", []) + [latest])[-12:]
                        if result.get("state") == "deferred":
                            worker["last_deferred_reference"] = latest
                            if result["reason"] in ("native_storage_capacity", "native_snapshot_capacity"):
                                delay = TURN_PAUSE_SECONDS
                        else:
                            # The next turn must rejoin the fair slot queue.
                            # No idle timer is needed while SQL still has work.
                            delay = 0
                    elif result is None or (result and not result.get('reason') and self.reference_rotation.get('resume')):
                        # wait() handles idle pacing, and wakes immediately
                        # when a paid receipt commits.
                        delay = 0
                worker["stage"] = "idle"
                if self.maintenance_refusal:
                    refusals = worker.setdefault("refusals", {})
                    reason = self.maintenance_refusal
                    refusals[reason] = refusals.get(reason, 0) + 1
                    worker.update(last_refusal=reason, last_refused_at=self.now().isoformat())
                    sample.update(reason=reason, refused_at=worker['last_refused_at'])
                sample['turn_type'] = self.maintenance_operation
                if self.maintenance_work.is_set() and not self.maintenance_queued_at:
                    self.maintenance_queued_at = self.now().isoformat()
                history = worker.get('maintenance_turns', [])
                # Coalesce repeated admission refusals so they do not push
                # neighboring committed turns out of the history.
                if (history and 'refused_at' in sample and 'slot_acquired_at' not in sample
                        and history[-1].get('reason') == sample['reason'] and 'slot_acquired_at' not in history[-1]):
                    sample.update(first_refused_at=history[-1].get('first_refused_at', history[-1]['refused_at']),
                                  checks=history[-1].get('checks', 1) + 1)
                    history = history[:-1]
                worker['maintenance_turns'] = (history + [sample])[-24:]
                # A completed page can arrive just after an admission check
                # or during identity pacing. Interrupt only that idle wait.
                # Never shorten a storage or lock backoff.
                if delay and (self.maintenance_refusal == SGO_MONITOR_ADMISSION_PENDING
                              or self.maintenance_operation in ('prune', 'prune_snapshots', 'identity') and not sample.get('reason')):
                    try:
                        async with asyncio.timeout(delay):
                            await self.reference_arrived.wait()
                    except TimeoutError:
                        pass
                else:
                    await asyncio.sleep(delay)
        finally:
            if sink is not None and sink.native_reference_wake == wake:
                sink.native_reference_wake = None

    def _discarded_poll(self, task, pairs, reason):
        """Observe a shielded GET without publishing it or modifying a shared checkpoint."""
        def finished(done):
            if done.cancelled() or done.exception() is not None:
                return
            try:
                proof = done.result()[1]
                if not proof or not proof.get("receipt_id"):
                    return
                books = {cid: dict(binding, receipts=[proof], reason=reason, levels=[],
                                   complete=False, source_at=None) for cid, binding in pairs}
                for row in observation_receipts(books):
                    row.update(parse_disposition="not_parsed", admission_disposition="rejected",
                               last_stage="validation")
                    if row["receipt_id"] not in self.receipt_evidence["polymarket_us"]:
                        self.note_receipt(row)
            except Exception as error:
                failure(__name__, "discarded_poll_audit", error)

        if task.done():
            finished(task)
        else:
            task.add_done_callback(finished)

    def note_receipt(self, row):
        if row:
            lane = self.receipt_evidence[row['source']]
            if len(lane) >= RECEIPT_BUFFER and row['receipt_id'] not in lane:
                self.receipt_gaps[row['source']] += 1
            else:
                lane[row['receipt_id']] = row

    def _write_receipts(self, receipts, dropped, source):
        from app.storage.receipt_audit import gap, record_native

        with self.connector() as db:
            record_native(db, receipts)
            gap(db, source, 'receipt', 'buffer_capacity', dropped)

    async def flush_receipts(self, venue):
        from .bulk_checkpoint import owned_thread

        pending = self.receipt_evidence[venue]
        dropped = self.receipt_gaps.pop(venue, 0)
        if pending or dropped:
            self.receipt_evidence[venue] = {}
            try:
                await owned_thread(self._write_receipts, list(pending.values()), dropped, venue)
            except Exception as error:
                failure(__name__, 'native_receipt_audit', error)
                # This diagnostic write has no authority over the book.
                self.receipt_gaps[venue] += dropped + len(pending)
                return False
        return True

    def _record_quote_rejection(self, observations, reason):
        from app.comparison.native_observation import revision
        from app.storage.receipt_audit import record_native, record_publication

        outcomes = {}
        for book in observations.values():
            for proof in book.get('receipts', ()):
                if not proof.get('receipt_id'):
                    continue
                outcome = outcomes.setdefault((proof['receipt_id'], book['market_id']),
                    dict(receipt_id=proof['receipt_id'], locator=book['market_id'],
                    game_id=book['event_id'], source='novig', disposition='rejected', reason=reason,
                    last_stage='publication', destinations=[]))
                outcome['destinations'].append(dict(kind='quote_rejection',
                        market_id=book['market_id'], outcome_id=book.get('outcome_id'),
                        book_revision=revision(book), sequence=book.get('sequence'),
                        requested_at=proof.get('requested_at'), received_at=book.get('received_at'),
                        valid_until=book.get('valid_until'), reason=reason))
        with self.connector() as db:
            record_native(db, list(observation_receipts(observations)))
            record_publication(db, [], list(outcomes.values()))

    async def save(self, observations, *, timing=None, wait_for_sgo_turn=True, committed=None, outcomes=None):
        polls = PollResults()
        for row in observation_receipts(observations):
            if row and (row['lane'] == 'http_fallback' or row['source'] == 'kalshi'):
                polls.collect(row)
            else:
                self.note_receipt(row)
        for book in observations.values():
            self._note_feed_responses(book["venue"], book.get("receipts") or ())
            lane_name = quote_lane(book)
            if lane_name and not book.get("reason") and (observed := book.get("received_at")):
                lane = self.progress["quote_lanes"][lane_name]
                lane["last_accepted_at"] = max(observed, lane.get("last_accepted_at", observed))
                if lane.get("state") not in ("recovering", "failed"):
                    lane.update(stage="publication")

        if not wait_for_sgo_turn:
            idle = self.monitor_admission_idle()
            if idle is not None and not idle.is_set():
                # Do not replace an outstanding ticket or wait on the local
                # publication slot for catalog work that cannot enter SQL.
                self.progress.update(state='deferred', reason=SGO_MONITOR_ADMISSION_PENDING)
                for row in polls.finish(SGO_MONITOR_ADMISSION_PENDING):
                    self.note_receipt(row)
                return False
        tickets = {}
        for key, book in observations.items():
            # Discovery queues a binding for every selection before submitting
            # its first chunk. A binding has no depth clock. Give it the same
            # status as the SQL publisher so it cannot shadow an actual book.
            if discovery_only(book):
                book = dict(book, reason="book_unobserved")
            if previous := self.pending_publications.get(key):
                try:
                    book = adopt(previous, book, confirm_http=True, confirm_direct=True, dashboard=True)
                except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
                    polls.skipped(key, 'rejected', 'invalid_pending_book_comparison')
                    continue
                if book is previous:
                    polls.skipped(key, 'superseded', 'pending_book_retained')
                    continue
            ticket = dict(book)
            tickets[key] = self.pending_publications[key] = ticket
        reason = 'publication_interrupted'
        try:
            if observations and not tickets:
                if timing is not None:
                    timing['disposition'] = 'superseded_before_calculation'
                return True
            pending = tickets
            while True:
                rotated = self.storage_rotation
                saved = await self._save_pending(pending, observations, timing=timing,
                                                 wait_for_sgo_turn=wait_for_sgo_turn, polls=polls)
                reason = ('publication_outcome_unavailable' if saved else
                          self.progress.get('reason') if self.enabled() else 'stopped')
                if saved or reason != 'native_snapshot_capacity' or not wait_for_sgo_turn:
                    return saved
                # Reuse the original response if maintenance frees space before
                # the next ordinary turn. Never hold a lock or reissue a GET.
                pending = {key: book for key, book in pending.items()
                           if book['venue'] in ('kalshi', 'polymarket_us') and book.get('received_at')
                           and self.pending_publications.get(key) is book
                           and polls.outcomes.get(key, {}).get('disposition', 'deferred') == 'deferred'}
                if not pending:
                    return False
                self.maintenance_work.set()
                try:
                    async with asyncio.timeout(TURN_PAUSE_SECONDS):
                        await rotated.wait()
                except TimeoutError:
                    return False
                for book in pending.values():
                    book["_retry_publication"] = True
                if timing is not None:
                    timing["capacity_retry_sides"] = len(pending)
        finally:
            for key, ticket in tickets.items():
                if self.pending_publications.get(key) is ticket:
                    del self.pending_publications[key]
                else:
                    polls.skipped(key, 'superseded', 'replaced_before_calculation')
            for key, book in observations.items():
                outcome = polls.outcomes.setdefault(key, dict(disposition="deferred", reason=reason))
                if outcome.get("superseding_revision") and self.stream is not None:
                    # Release only the stale barrier, never mark it committed.
                    self.stream.release_removal(book)
                if committed is not None and (outcome["disposition"] in ("accepted", "unchanged", "withdrawn")
                                              or outcome["reason"] == "native_revision_already_published"):
                    committed[key] = book
                if book["venue"] in ("kalshi", "polymarket_us"):
                    activity = self.progress["feed_activity"].setdefault(book["venue"], {})
                    counts = activity.setdefault("publication_outcomes", {})
                    state = outcome["disposition"]
                    counts[state] = counts.get(state, 0) + 1
            if outcomes is not None:
                outcomes.update(polls.outcomes)
            for row in polls.finish(reason or 'publication_deferred'):
                self.note_receipt(row)

    @asynccontextmanager
    async def _publication_slot(self, *, due, independent=False, maintenance=False, window_book=False, exchange=None):
        if independent:
            async with self.exact_publication_turn:
                yield
            return
        turn = self.publication_turn
        waiters = self.due_publications if due else self.ordinary_publications
        ticket = object()
        async with turn:
            if maintenance:
                self.maintenance_ticket = ticket
            # Alternate productive reference work with the oldest queued
            # catalog writer. Never jump a due quote or a repayment slot.
            if (maintenance and not self.last_slot_maintenance and (
                    self.reference_backlog
                    or self.view_requested and self.visible_offers() and not self.reference_rotation.get('material_due')
                    or not self.reference_rotation.get('resume') and (
                        self.changed_reference_events or self.reference_rotation.get('changed_events')))):
                waiters.appendleft(ticket)
            elif (window_book and not due and waiters and self.promoted_book is None
                  and not self.repay_ordinary and self.maintenance_ticket is None):
                # One fresh book can pass queued catalog chunks. Repay the
                # oldest ordinary writer before granting another promotion.
                self.promoted_book = ticket
                waiters.appendleft(ticket)
            else:
                waiters.append(ticket)
            try:
                # Give queued work the next transaction boundary even if the
                # preceding writer is ready to submit another catalog chunk.
                def available():
                    if waiters[0] is not ticket or (not due and self.due_publications):
                        return False
                    return not self.publication_active or bool(
                        exchange and self.active_exchanges and exchange not in self.active_exchanges)

                await turn.wait_for(available)
                self.publication_active = True
                if exchange:
                    self.active_exchanges.add(exchange)
                if not due:
                    self.last_slot_maintenance = maintenance
                    if not maintenance:
                        self.repay_ordinary = ticket is self.promoted_book
            finally:
                waiters.remove(ticket)
                if ticket is self.promoted_book:
                    self.promoted_book = None
                if maintenance:
                    self.maintenance_ticket = None
                turn.notify_all()
        try:
            yield
        finally:
            async with turn:
                if exchange:
                    self.active_exchanges.remove(exchange)
                self.publication_active = bool(self.active_exchanges)
                # A paid wake can arrive while this maintenance ticket is
                # already behind catalog chunks. Promote at the boundary,
                # preserving due quotes and at least one intervening writer.
                if (not self.last_slot_maintenance and self.maintenance_ticket and (
                        self.reference_backlog or self.view_requested
                        and not self.reference_rotation.get('material_due') and self.visible_offers())):
                    self.ordinary_publications.remove(self.maintenance_ticket)
                    self.ordinary_publications.appendleft(self.maintenance_ticket)
                turn.notify_all()

    def _refresh_queued_images(self, batch):
        """Sample continuous books at the writer turn, never a bounded poll or checkpoint."""
        if self.stream is None:
            return {}
        watched = {}
        for cid, book in batch.items():
            proofs = book.get("receipts")
            if (book.get("reason") or not proofs or proofs[0].get("source") != PMUS_STREAM
                    or not self.stream.accepts(book)):
                continue
            binding = self.bindings.get(cid)
            if (binding and not binding.get("reason") and binding.get("contract") == book.get("contract")
                    and binding.get("route") == book.get("route")
                    and identity(binding) == identity(book)
                    and stamp(binding["terms_valid_until"]) >= stamp(book["terms_valid_until"])):
                watched[cid] = binding
        if not watched:
            return {}
        updates = {}
        for cid, latest in self.stream.ready(watched, None, new_only=True).items():
            prior = batch[cid]
            if stamp(latest["received_at"]) > stamp(prior["received_at"]):
                updates[cid] = adopt(prior, latest, dashboard=True)
        return updates

    async def _save_pending(self, tickets, observations, *, timing, wait_for_sgo_turn, polls):
        from psycopg.errors import DeadlockDetected, LockNotAvailable, QueryCanceled, SerializationFailure

        from app.storage.native_trading import EXCHANGE_LOCKS, SERIAL_REQUIRED, ExclusivePublicationRequired

        from .bulk_checkpoint import owned_thread

        values = list(tickets.items())
        independent = bool(timing and timing.get('independent_quote'))
        monitor_idle = self.monitor_admission_idle()
        for start in range(0, len(values) or 1, WRITE_BATCH):
            entries = values[start : start + WRITE_BATCH]
            submitted = self.now().isoformat()
            batch_started = monotonic()
            monitor_wait = publication_turn_wait = market_wait = 0.0
            retried = False
            market_retries = 0
            exclusive = False
            sample = {} if timing is not None or any(book.get("_record") for _, book in entries) else None
            while True:
                if not self.enabled():
                    if timing is not None:
                        timing["disposition"] = "stopped"
                    return False
                if not independent and wait_for_sgo_turn and monitor_idle is not None and not monitor_idle.is_set():
                    waiting = monotonic()
                    await owned_thread(monitor_idle.wait, .25)
                    monitor_wait += monotonic() - waiting
                    continue
                waiting_for_turn = monotonic()
                # A due exact book can pass queued catalog writes at a
                # transaction boundary. A settled SGO page keeps its turn.
                due = bool(timing and timing.get('pregame_main'))
                now = self.now()
                window_book = any(
                    book["venue"] in ("kalshi", "polymarket_us") and book.get("received_at")
                    and book.get("scheduled_start") and _purchase_window(stamp(book["scheduled_start"]), now)
                    and (book.get("reason") or book.get("valid_until") and stamp(book["valid_until"]) > now)
                    for _, book in entries
                )
                exchange = None
                if self.exchange_writers == 2 and window_book and not (independent or due or exclusive):
                    venues = {book["venue"] for _, book in entries}
                    if len(venues) == 1 and venues <= EXCHANGE_LOCKS.keys():
                        exchange = next(iter(venues))
                async with self._publication_slot(due=due, independent=independent,
                                                  window_book=window_book, exchange=exchange):
                    publication_turn_wait += monotonic() - waiting_for_turn
                    # Once selected, the batch stays fixed through commit.
                    # A newer receipt can only replace a waiting ticket.
                    batch = {key: ticket for key, ticket in entries
                             if self.pending_publications.get(key) is ticket}
                    if entries and not batch:
                        if timing is not None:
                            timing["disposition"] = "superseded_before_calculation"
                        result = dict(state="ready", published=0)
                    elif not independent and monitor_idle is not None and not monitor_idle.is_set():
                        result = dict(state="deferred", reason=SGO_MONITOR_ADMISSION_PENDING)
                    else:
                        try:
                            # The queue may span a paid page. Only a still-owned
                            # stream ticket can advance, before the writer freezes it.
                            updates = self._refresh_queued_images(batch)
                            batch.update(updates)
                            # Recheck exchange deadlines in the new SQL
                            # transaction, including serial fallback and an
                            # image sampled while waiting to retry.
                            if exclusive or retried or any(book.get("_retry_publication") for _, book in entries):
                                batch = {key: dict(book, _retry_publication=True)
                                         if book["venue"] in EXCHANGE_LOCKS else book
                                         for key, book in batch.items()}
                            result = await owned_thread(self.write, batch,
                                **({"exchange": exchange} if exchange else {}),
                                **({"polls": polls} if polls.destinations else {}),
                                **({"timing": sample} if sample is not None else {}),
                                **({'exact_quote': True} if independent else {}))
                            if updates and (result.get("state") == "ready" or result.get("published")):
                                # Acknowledge the actual image on success only.
                                observations.update(updates)
                        except ExclusivePublicationRequired:
                            result = dict(state='deferred', reason=SERIAL_REQUIRED)
                        except (SerializationFailure, DeadlockDetected):
                            result = dict(state='deferred', reason='native_publication_serialization_conflict')
                        except (LockNotAvailable, QueryCanceled) as error:
                            # Exact Novig and optional catalog timeouts must
                            # leave the other publisher in the turn running.
                            if (not independent and wait_for_sgo_turn
                                    and not any(quote_lane(book) for book in batch.values())):
                                raise
                            if sample is not None and (independent or not wait_for_sgo_turn):
                                sample['failure'] = _worker_failure(error)
                            result = dict(state="deferred", reason="native_publication_timeout")
                if independent and 'commit_observed_by' not in sample:
                    # A rolled-back or retried projection is not a delivered revision.
                    sample.pop('notice_witnesses', None)
                    sample.pop('exact_outcomes', None)
                reason = result.get('reason')
                if exchange and reason in (SERIAL_REQUIRED, 'native_publication_serialization_conflict'):
                    # Retry this receipt under exclusive admission, outside
                    # the shared transaction. Recheck ownership and Stop.
                    exclusive = True
                    if sample is not None:
                        sample.clear()
                        sample['exclusive_retry'] = reason
                    continue
                # Never spend another read turn retrying a busy publication.
                retry_budget = not independent or monotonic() - batch_started < READ_SECONDS
                if independent and result.pop('retry_market', False):
                    # Only this market was busy. Recheck ticket ownership and
                    # runtime authority after peers take their turns.
                    if not retry_budget or market_retries == len(NOVIG_MARKET_BACKOFF):
                        break
                    delay = NOVIG_MARKET_BACKOFF[market_retries]
                    market_retries += 1
                    timing['market_retries'] = market_retries
                    waiting = monotonic()
                    await asyncio.sleep(delay)
                    market_wait += monotonic() - waiting
                    timing['market_retry_wait_ms'] = round(market_wait * 1000, 3)
                    if not self.enabled('novig'):
                        timing['disposition'] = 'native_source_paused' if self.enabled() else 'stopped'
                        return False
                    sample.clear()
                    continue
                if not wait_for_sgo_turn and reason == SGO_MONITOR_ADMISSION_PENDING:
                    break
                if retry_budget and not retried and reason == 'native_publication_serialization_conflict':
                    # Concurrent markets can first register the same occurrence.
                    # Reopen the snapshot and keep the original receipt deadline.
                    retried = True
                    if timing is not None:
                        timing['serialization_retries'] = 1
                    continue
                if (not independent and not retried and reason in ("native_publication_lock_timeout", "native_publication_timeout")
                        and self._retry_quote_publication(batch, reason)):
                    retried = True
                    # The pending ticket still holds the exact receipt. Drop
                    # the local lock and re-enter the ordinary writer guards.
                    await asyncio.sleep(0)
                    if all(self.enabled(book["venue"]) for book in batch.values()):
                        continue
                if reason != SGO_MONITOR_ADMISSION_PENDING:
                    break
            outcomes = result.pop("side_outcomes", {})
            polls.outcomes.update(outcomes)
            if skipped := len(entries) - len(batch):
                self.progress["pending_publications_replaced"] = self.progress.get("pending_publications_replaced", 0) + skipped
            if sample is not None:
                sample["outcome_counts"] = dict(Counter(row["disposition"] for row in outcomes.values()))
                sample.update(submitted_at=submitted, monitor_wait_ms=round(monitor_wait * 1000, 3),
                              local_publication_queue_ms=round(publication_turn_wait * 1000, 3),
                              save_batch_ms=round((monotonic() - batch_started) * 1000, 3))
                for witness in sample.get("notice_witnesses", ()):
                    plan = self.planned_books.get(witness["venue"], {}).get(
                        (witness["event_id"], witness["market_id"]))
                    requested = witness["requested_at"]
                    if plan and requested and stamp(requested) >= plan[0]:
                        witness["planned_at"] = plan[0].isoformat()
                        if plan[1] is not None:
                            witness["scheduled_due_at"] = plan[1].isoformat()
                for venue in {book["venue"] for book in batch.values()}:
                    activity = self.progress["feed_activity"].setdefault(venue, {})
                    activity["recent_publications"] = [*activity.get("recent_publications", ())[-7:], sample]
                if timing is not None:
                    timing.update(sample)
            self.references.update(result.pop("references", {}))
            self.reference_main_lines.update(result.pop("reference_main_lines", {}))
            self.priced_expiries.update(result.pop("priced_expiries", {}))
            for venue, clocks in result.pop("feed_publications", {}).items():
                for key, observed in clocks.items():
                    self._note_feed_time(venue, key, observed)
                if "last_accepted_at" in clocks:
                    self.progress["feed_activity"][venue].update(state="receiving", reason=None)
            for lane_name, committed in result.get("quote_lane_publications", {}).items():
                lane = self.progress["quote_lanes"][lane_name]
                if committed["last_committed_receipt_at"] < lane.get("last_committed_receipt_at", ""):
                    continue
                lane.update(committed, last_publication_at=self.now().isoformat())
                if confirmed_after_lane_interruption(lane):
                    lane.update(state="receiving", reason=None, stage="publication")
                    # A publishing stream cannot reset the REST recovery cycle.
                    lane.pop("retry_at", None)
                    lane.pop("recovery_count", None)
                    lane.pop("recovery_escalated", None)
            # The writer has exited its transaction. A partial admission can
            # commit rows before reporting that the remaining work deferred.
            if result.get("published", 0):
                self.progress["last_publication"] = self.now().isoformat()
            if result.get("state") == "ready" or result.get("published", 0):
                self.maintenance_work.set()
            if result.get("state") == "deferred":
                if not wait_for_sgo_turn:
                    # Optional metadata does not own current book availability.
                    self.progress.update(result)
                    return False
                if independent and batch and not result.get('published'):
                    await owned_thread(self._record_quote_rejection, batch, result['reason'])
                for venue in {book["venue"] for book in batch.values()}:
                    self.progress["feed_activity"].setdefault(venue, {}).update(
                        state="deferred", reason=result["reason"])
                for lane_name in {quote_lane(book) for book in batch.values()} - {None}:
                    self.progress["quote_lanes"][lane_name].update(
                        state="deferred", reason=result["reason"], stage="publication")
                if timing is not None:
                    timing["disposition"] = result.get("reason")
                self.progress.update(result)
                return False
        self.progress.update(state="ready", reason=None)
        return True

    def _retry_quote_publication(self, batch, reason):
        now = self.now()
        confirmations = defaultdict(list)
        for book in batch.values():
            if ((lane := quote_lane(book)) and self.enabled(book["venue"]) and not book.get("reason")
                    and book.get("valid_until") and stamp(book["valid_until"]) > now):
                evidence = native_book(book, at=now, known_at=now)
                if evidence["eligible"]:
                    confirmations[lane].append(stamp(evidence["confirmed_at"]))
        if not confirmations:
            return False
        cooldown = timedelta(seconds=READ_SECONDS + TURN_PAUSE_SECONDS)
        if any(self.last_writer_retry.get(lane, now - cooldown) + cooldown > now for lane in confirmations):
            return False
        for lane, clocks in confirmations.items():
            self.last_writer_retry[lane] = now
            progress = self.progress["quote_lanes"][lane]
            if confirmed_after_lane_interruption(progress):
                cutoff = min(clocks) - timedelta(microseconds=1)
                if previous := progress.get("last_committed_confirmation_at"):
                    cutoff = max(cutoff, stamp(previous))
                progress["interrupted_through"] = cutoff.isoformat()
            progress.update(state="recovering", reason=reason, stage="publication", recovery_started_at=now.isoformat())
        return True

    def _note_feed_time(self, venue, field, observed):
        activity = self.progress["feed_activity"].setdefault(venue, {})
        if field not in activity or stamp(activity[field]) < stamp(observed):
            activity[field] = stamp(observed).isoformat()

    def _book_attempt(self, venue):
        activity = self.progress["feed_activity"].setdefault(venue, {})
        self._note_feed_time(venue, "last_attempt_at", self.now())
        activity.setdefault("first_attempt_at", activity["last_attempt_at"])
        if activity.get("state") in (None, "starting", "quiet"):
            activity.update(state="running", reason=None)

    def _note_feed_responses(self, venue, receipts):
        for proof in receipts:
            received = proof.get("received_at")
            stream = proof.get("source") == PMUS_STREAM
            if received and (proof.get("status") == 200 or stream):
                self._note_feed_time(venue, "last_response_at", received)
                if stream:
                    self._note_feed_time(venue, "last_stream_response_at", received)

    def _stream_valid(self, book):
        witness = stream_witness(book)
        return (not witness or book.get("reason") == STREAM_GAP
                or witness["source"] != PMUS_STREAM
                or self.stream is not None and self.stream.accepts(book))

    def _stream_gap_rows(self, subscriptions, *, startup, runtime_id):
        from app.storage.native_trading import EXCHANGE_LOCKS, PUBLICATION_LOCK

        with self.connector() as db:
            # A frame already entering the writer commits ahead of this read.
            # Later submissions from a lost subscription are fenced in write().
            # Release the barrier before scanning the heads. A gap image that
            # races a replacement is compared with the exact current stream
            # witness again under the writer lock.
            with db.transaction():
                if not db.execute("SELECT pg_try_advisory_xact_lock_shared(%s) acquired",
                                  (PUBLICATION_LOCK,)).fetchone()["acquired"]:
                    return None
                # The shared publication barrier alone doesn't fence a
                # Polymarket writer running alongside the Kalshi writer.
                if (startup or subscriptions) and not db.execute(
                        "SELECT pg_try_advisory_xact_lock(%s) acquired",
                        (EXCHANGE_LOCKS["polymarket_us"],)).fetchone()["acquired"]:
                    return None
            at = self.now()
            rows = db.execute(
                """SELECT id,book,record,NULL::timestamptz lost_at FROM public.native_trading_offer
                WHERE venue='polymarket_us' AND active AND starts_at>%s
                  AND book#>>'{receipts,0,source}'=%s
                  AND book->>'reason' IS NULL
                  AND (book#>>'{receipts,0,subscription_id}'=ANY(%s::text[])
                    OR (%s AND book#>>'{receipts,0,runtime_id}' IS DISTINCT FROM %s))
                UNION ALL
                SELECT o.id,o.book,o.record,(h.state->>'book_continuity_lost_at')::timestamptz lost_at
                FROM public.native_trading_offer o
                LEFT JOIN public.current_source_status h ON h.venue=o.venue
                LEFT JOIN public.current_event e ON e.provider=o.venue AND e.native_event_id=o.native_event_id
                LEFT JOIN public.native_book_revision b ON (b.venue,b.event_id,b.native_market_id) =
                    (o.venue,e.id,o.native_market_id) AND b.is_current AND b.sync='synchronized'
                WHERE o.venue IN ('kalshi','polymarket_us') AND o.active AND o.starts_at>%s
                  AND o.book#>>'{receipts,0,source}'=%s AND o.book->>'reason' IS NULL
                  AND (b.id IS NULL OR COALESCE(h.state->>'state','available') NOT IN ('available','budget_delayed')
                     OR (h.state->>'book_continuity_lost_at')::timestamptz >=
                          (o.book->>'received_at')::timestamptz)""",
                (at, PMUS_STREAM, sorted(subscriptions), startup, runtime_id, at, SYNCHRONIZED_STREAM),
            )
            return {
                row["id"]: dict(row["book"], reason=STREAM_GAP,
                    continuity_lost_at=max(stamp(row["book"]["received_at"]),
                        subscriptions.get(stream_witness(row["book"]).get("subscription_id"))
                        or row["lost_at"] or at).isoformat(),
                    _record=row["record"])
                for row in rows
            }

    async def stream_gaps(self, stream):
        startup = True
        while True:
            if not startup and not stream.pending_gaps:
                try:
                    await asyncio.wait_for(stream.gap_signal.wait(), timeout=1)
                except TimeoutError:
                    pass
                stream.gap_signal.clear()
            pending = {key: stream.gaps[key] for key in stream.pending_gaps}
            activity = self.progress["feed_activity"].setdefault("polymarket_us", {})
            if stream.full_gap_at:
                self._note_feed_time("polymarket_us", "last_stream_gap_at", stream.full_gap_at)
            if pending:
                activity["lost_stream_subscriptions"] = sorted(pending)
            if not self.enabled():
                await asyncio.sleep(1)
                continue
            rows = await asyncio.to_thread(self._stream_gap_rows, pending, startup=startup,
                                            runtime_id=stream.runtime_id)
            if rows is None or (rows and not await self.save(rows)):
                await asyncio.sleep(1)
                continue
            if (startup or pending) and any(
                    stream_witness(row)["source"] == PMUS_STREAM for row in rows.values()):
                # A newer ticket can supersede a gap but fail to commit.
                # Confirm no interrupted heads remain before clearing status.
                await asyncio.sleep(1)
                continue
            startup = False
            stream.pending_gaps.difference_update(pending)
            for subscription in pending:
                stream.gaps.pop(subscription, None)
            activity.pop("lost_stream_subscriptions", None)

    def _restart_hints(self, at, venues, leagues, families):
        """Read only the schedules and venue event IDs needed to request live catalogs."""
        from psycopg import Error

        try:
            with self.connector() as db, db.transaction():
                db.execute("SELECT set_config('statement_timeout',%s,true)", (f"{TURN_PAUSE_SECONDS}s",))
                hints = defaultdict(set)
                for row in db.execute("""
                    SELECT DISTINCT league, starts_at, venue, native_event_id FROM public.native_trading_offer
                    WHERE active AND starts_at > %s AND starts_at < %s
                      AND venue = ANY(%s) AND league = ANY(%s) AND family = ANY(%s)
                    """, (at, at + DASHBOARD_DISCOVERY_WINDOW, venues, leagues, sorted(families))):
                    hints[row["league"], row["starts_at"]].add((row["venue"], row["native_event_id"]))
                return dict(hints)
        except (Error, OSError) as error:
            failure(__name__, "native_restart_hints", error)
            return {}

    async def _publish_catalog(self, venue, scope, found):
        activity = self.progress["feed_activity"][venue]
        started = monotonic()
        try:
            if self.enabled(venue):
                await self.save(self._novig_discovery_order(found) if venue == "novig" else found)
        except Exception as exc:
            failure(__name__, "native_discovery_" + venue, exc)
            activity.update(discovery_error=type(exc).__name__, discovery_error_stage="publication")
        finally:
            activity.update(catalog_save_scope=scope, catalog_save_rows=len(found),
                            catalog_save_ms=round((monotonic() - started) * 1000, 3))

    async def discovery(self, novig, native):
        # Keep large writes owned by discovery, including cancellation on Stop.
        async with asyncio.TaskGroup() as publications:
            await self._discover(novig, native, publications)

    async def _discover(self, novig, native, publications):
        pending = {}
        leagues = aggregate_scope(self.owner.service.config)
        families = set(native_markets(self.owner.service.config))
        # Two-hour windows bound the larger college slate. The first window
        # is revisited before remote windows; native inventory never depends
        # on a represented trading quote in the aggregate feed.
        index = 0
        priority_scans = 0
        hints = []
        check_restart = not self.discovered
        while True:
            at = self.now()
            if not self.enabled():
                await asyncio.sleep(1)
                continue
            if check_restart and index == 1:
                # The first near scan never waits for the optional read.
                check_restart = False
                venues = [venue for venue in REST_LANES if self.enabled(venue)]
                if venues:
                    hints = await asyncio.to_thread(self._restart_hints, at, venues, leagues, families)
                    for scope, events in hints.items():
                        if scope[1] <= at + IDENTITY_PRIORITY_WINDOW:
                            for venue, event in events:
                                self.restart_events[venue].setdefault(scope, set()).add(event)
                    continue  # Recheck controls and refresh the clock after the optional read.
            anchor = at.replace(minute=0, second=0, microsecond=0)
            # Keep near order and every oldest-first revisit. Recompute
            # distant blocks if the hour changed during startup.
            block_width = timedelta(hours=2)
            preferred = {
                (league, (start - anchor) // block_width)
                for league, start in hints if anchor + block_width <= start < at + DASHBOARD_DISCOVERY_WINDOW
            } - self.discovered.keys()
            # Saved starts only order the first live scan of each league.
            # A slow distant catalog must not precede an open purchase window.
            urgent = sorted((start, league) for league, start in hints
                            if (league, 0) not in self.discovered and _purchase_window(start, at))
            if not preferred and not urgent:
                hints = []
            windows = [(league, block) for block in range(13) for league in leagues]
            pool = [key for key in windows if (key[1] == 0) == ((index - priority_scans) % 2 == 0)]
            if urgent:
                priority_scans += 1
            scope = (urgent[0][1], 0) if urgent else min(
                pool,
                key=lambda k: (
                    self.discovered.get(k, at - timedelta(days=1)),
                    k not in preferred,
                    k[1],
                    k[0],
                ),
            )
            league, block = scope
            start = max(at, anchor + timedelta(hours=2 * block))
            end = min(at + timedelta(hours=24), anchor + timedelta(hours=2 * block + 2))
            cutoff = at + timedelta(seconds=READ_SECONDS)
            if (
                at - self.discovered.get(scope, at - timedelta(days=1))
            ).total_seconds() < DISCOVERY_SECONDS:
                index += 1
                await asyncio.sleep(1)
                continue
            self.discovered[scope] = at
            if start >= end:
                index += 1
                continue
            products = await asyncio.to_thread(self.products)

            async def find(venue, gaps):
                self._note_feed_time(venue, "last_discovery_attempt_at", self.now())
                activity = self.progress["feed_activity"][venue]
                activity.setdefault("first_discovery_attempt_at", activity["last_discovery_attempt_at"])
                if venue == "novig":
                    results, reasons = await novig_discover(
                        novig, league, start, end, cutoff=cutoff
                    )
                    self.progress["novig_discovery_reasons"] = dict(
                        Counter(r for r in reasons if r)
                    )
                    return results
                if venue == "kalshi":
                    return await self.catalog.read(
                        native,
                        league,
                        {},
                        cutoff=cutoff,
                        products=products,
                        discover_window=(start, end),
                        discovery_gaps=gaps,
                    )
                if venue == "prophetx":
                    if self.prophetx is None:
                        return {}
                    result, reason = await self.prophetx.discover(
                        league, start, end, cutoff
                    )
                    league_gaps = self.progress["league_access_gaps"]["prophetx"]
                    if reason and reason.startswith("prophetx_tournament_"):
                        league_gaps[league] = reason
                    elif reason and reason != "deferred":
                        self.progress["access_gaps"]["prophetx"] = reason
                    elif not reason:
                        league_gaps.pop(league, None)
                        self.progress["access_gaps"].pop("prophetx", None)
                    return result
                return await pmus(
                    native,
                    league,
                    {},
                    at=at,
                    cutoff=cutoff,
                    products=products,
                    discover_window=(start, end),
                    discovery_gaps=gaps,
                )

            async def discover_venue(venue):
                if not self.enabled(venue):
                    return
                activity = self.progress["feed_activity"].setdefault(venue, {})
                gaps = {}
                activity["discovery_scope"] = [league, block]
                try:
                    found = {cid: book for cid, book in (await find(venue, gaps)).items()
                             if book["contract"]["family"] in families}
                    activity.update(discovery_completed_at=self.now().isoformat(),
                                    discovery_bindings=len(found), discovery_gaps=gaps)
                    if found:
                        activity.setdefault("first_catalog_ready_at", activity["discovery_completed_at"])
                        activity.update(discovery_catalog_ready_at=activity["discovery_completed_at"],
                                        discovery_catalog_scope=[league, block])
                        for cid, binding in found.items():
                            if cid in self.bindings or len(self.bindings) < MAX_BINDINGS:
                                self.bindings[cid] = binding
                except Exception as exc:
                    failure(__name__, "native_discovery_" + venue, exc)
                    activity.update(discovery_error=type(exc).__name__, discovery_error_stage="catalog")
                    return
                # One scan of lookahead per venue. Bind the next live catalog
                # for the book worker before waiting for the previous write.
                # Never queue unbounded inventories or write them out of order.
                if previous := pending.pop(venue, None):
                    await previous
                if not self.enabled(venue):
                    return
                if found or activity.get("discovery_error_stage") == "catalog":
                    activity.pop("discovery_error", None)
                    activity.pop("discovery_error_stage", None)
                if found:
                    save = self._publish_catalog(venue, [league, block], found)
                    if venue in ("kalshi", "polymarket_us") and len(found) > WRITE_BATCH:
                        pending[venue] = publications.create_task(save)
                    else:
                        await save

            # Each venue submits its next bounded batch through the same
            # writer lock without waiting for another venue's entire catalog.
            async with asyncio.TaskGroup() as discoveries:
                for venue in BOOKS_PER_TURN:
                    discoveries.create_task(discover_venue(venue))
            self.bindings = {
                cid: b
                for cid, b in self.bindings.items()
                if b.get("_record")
                and self.now()
                < stamp(b["_record"]["event"]["scheduled_start"])
                <= self.now() + DASHBOARD_DISCOVERY_WINDOW
            }
            self.references = {
                cid: value
                for cid, value in self.references.items()
                if cid in self.bindings
            }
            self.reference_main_lines = {
                cid: value for cid, value in self.reference_main_lines.items() if cid in self.references
            }
            # Keep overdue stream deadlines until a genuine new receipt
            # supersedes them, including across discovery sweeps.
            subscribed = self.stream.wanted if self.stream is not None else ()
            renewal_floor = self.now() - COLD_BOOK_INTERVAL
            self.priced_expiries = {
                cid: value
                for cid, value in self.priced_expiries.items()
                if cid in self.bindings and value and (
                    value > renewal_floor or self.bindings[cid].get('route') in subscribed
                )
            }
            index += 1
            self.progress.update(
                discovery_cycles=index,
                inventory=len(self.bindings),
                last_scope=[league, block],
                public_requests=dict(native.requests),
            )
            self.progress["workers"].setdefault("native_discovery", {})["last_completed_at"] = self.now().isoformat()
            await asyncio.sleep(1)

    def _novig_discovery_order(self, books):
        """Give each discovered event a priced market before publishing its remaining lines."""
        at = self.now()
        first_by_event = {}
        for cid, book in books.items():
            if book.get("reason") or not book.get("levels"):
                continue
            ends = book.get("lifecycle_valid_until"), book["_record"].get("event", {}).get("scheduled_start")
            if any(stamp(end) <= at for end in ends if end):
                continue
            reference = self.references.get(cid)
            role = (book["_record"].get("comparison_source_metadata") or {}).get("alternate")
            priority = (not (reference and reference > at), role is not False)
            event = book["event_id"]
            first = first_by_event.get(event)
            if first is None or priority < first[0]:
                first_by_event[event] = priority, book["market_id"]
        return {
            **{
                cid: book for cid, book in books.items()
                if first_by_event.get(book["event_id"], (None, None))[1] == book["market_id"]
            },
            **books,
        }

    def _main_line(self, sides):
        for cid, binding in sides.items():
            alternate = binding["_record"].get("comparison_source_metadata", {}).get("alternate")
            if alternate is False or (alternate is None and self.reference_main_lines.get(cid)):
                return True
        return False

    def _book_plan(self, venue_filter, stream=None):
        at = self.now()
        venue = venue_filter
        self.planned_books[venue] = planned = {}
        groups = defaultdict(dict)
        reference_mains = set()
        for cid, binding in self.bindings.items():
            if binding["venue"] == venue and not binding.get("reason"):
                # Spreads and totals may lack a native line role. A current
                # reference can prioritize a retry, never qualify the offer.
                if (venue in ("kalshi", "polymarket_us") and self.reference_main_lines.get(cid)
                        and self.references.get(cid) and self.references[cid] > at
                        and (binding["_record"].get("comparison_source_metadata") or {}).get("alternate") is None
                        and _purchase_window(stamp(binding["_record"]["event"]["scheduled_start"]), at)):
                    reference_mains.add(cid)
                groups[venue, binding["event_id"], binding["market_id"]][cid] = binding
        self.attempted = {
            key: value for key, value in self.attempted.items()
            if key[0] != venue or key in groups
        }
        self.progress["feed_activity"].setdefault(venue, {})["bindings"] = bool(groups)
        result, stream_pmus = {}, {}
        if venue == "polymarket_us":
            stream_pmus = pmus_subscriptions({cid: b for sides in groups.values() for cid, b in sides.items()},
                at=at, references=self.references, reference_mains=reference_mains,
                subscribed=getattr(stream, "wanted", ()))
            if stream is not None and stream.matches_scope(stream_pmus):
                # A covered stream only yields the slot while its active
                # book is usable for the approaching purchase decision.
                groups = {key: sides for key, sides in groups.items() if not all(
                    cid in stream_pmus and _covered(stream, b, at, self.priced_expiries.get(cid)) for cid, b in sides.items()
                )}

        limit = BOOKS_PER_TURN[venue]
        lead = native_dashboard_refresh_lead(venue)
        oldest = at - COLD_BOOK_INTERVAL
        last_attempt = at - timedelta(seconds=TURN_PAUSE_SECONDS)
        unattempted = at - timedelta(days=1)
        near_until = at + timedelta(hours=2)
        hot_interval = timedelta(seconds=3)
        next_due = None
        ready, renewal = [], []
        for key, sides in groups.items():
            starts = min(stamp(b["_record"]["event"]["scheduled_start"]) for b in sides.values())
            if starts <= at:
                continue
            near = starts <= near_until
            hot = near and any(self.references.get(cid) and self.references[cid] > at for cid in sides)
            attempted = self.attempted.get(key, unattempted)
            due_at = attempted + (hot_interval if hot else COLD_BOOK_INTERVAL)
            if next_due is None or due_at < next_due:
                next_due = due_at
            row = due_at, starts, key, hot, near, sides
            if due_at <= at:
                ready.append(row)
            if lead and attempted <= last_attempt:
                expiry = min((value for cid in sides if (value := self.priced_expiries.get(cid))), default=None)
                if expiry and oldest < expiry <= at + lead:
                    renewal.append((not _purchase_window(starts, at), expiry <= at, not near, expiry, row))
        if venue in REST_LANES:
            lane = self.progress["quote_lanes"][REST_LANES[venue]]
            if next_due is None:
                lane.update(state="quiet", reason="no_eligible_rest_markets", next_due_at=None)
            else:
                lane["next_due_at"] = max(at, next_due).isoformat()
                if next_due > at and lane.get("state") not in ("deferred", "stalled", "recovering", "backoff", "failed"):
                    lane.update(state="quiet", reason="waiting_for_scheduled_book_turn")
        active = []
        live_renewals = set()
        if venue == "kalshi":
            # The GET can cover a whole open slate. Rotate games and main
            # lines within that slate before considering future games, whose
            # mains would otherwise claim half the batch. Keep one turn for
            # each waiting background cohort even on a packed slate.
            live = [row for row in ready if _purchase_window(row[1], at)]
            ready = [row for row in ready if not _purchase_window(row[1], at)]
            cohorts = {(row[3], row[4]) for row in ready}
            urgent = [row for outside, *_, row in sorted(renewal) if not outside]
            renewal = [item for item in renewal if item[0]]
            # A single HTTP response gives every market the same clock.
            # Use recent productive transaction times (including queueing)
            # to dispatch only what can reach the writer before renewal.
            # Fast writers recover the full exchange batch automatically.
            recent = self.progress["feed_activity"][venue].get("recent_publications", ())
            costs = [s["save_batch_ms"] for s in recent if s.get("published_rows") and s.get("save_batch_ms")]
            if costs and (live or urgent):
                usable_ms = 1000 * (NATIVE_BOOK_MAX_AGE_SECONDS - READ_SECONDS - lead.total_seconds())
                batches = max(1, int(usable_ms * len(costs) / sum(costs)))
                limit = min(limit, batches * WRITE_BATCH // 2)
            slots = limit - len(cohorts)
            active = urgent[:slots // 4]
            live_renewals = {row[2] for row in active}
            active += _choose_books(sorted(row for row in live if row[2] not in live_renewals),
                                    slots - len(active), at=at, reference_mains=reference_mains)
            # Do not queue hundreds of unrelated projections ahead of the
            # next live turn. One writer batch fits two sides per market.
            limit = min(limit - len(active), WRITE_BATCH // 2)
        share = min(limit, max(1, limit // 4))
        # Keep a share of the existing turn for previously priced books
        # nearing expiry, even if the sportsbook reference is missing.
        renewals = [item[-1] for item in sorted(renewal)[:share]]
        renewing = live_renewals | {row[2] for row in renewals}
        if venue == "polymarket_us":
            self.pmus_renewals = {market for _, _, market in renewing}
        due = sorted(row for row in ready if row[2] not in renewing)
        hot = [row for row in due if row[3]]
        near = [row for row in due if row[4] and not row[3]]
        distant = [row for row in due if not row[4]]
        limit -= len(renewals)
        distant_reserve = min(len(distant), share - sum(not row[4] for row in renewals))
        near_reserve = min(len(near), share - sum(row[4] and not row[3] for row in renewals))
        # A renewal can leave only two slots for three cohorts. Include
        # the oldest referenced book so repeated renewals cannot starve it.
        reserved = sorted(hot[:1] + near[:near_reserve] + distant[:distant_reserve])[:limit]
        distant_reserve = sum(not row[4] for row in reserved)
        hot_count = min(len(hot), limit - sum(not row[3] for row in reserved))
        near_count = min(len(near), limit - hot_count - distant_reserve)
        spread_at = at if venue in ("kalshi", "polymarket_us") else None
        selected = (
            _choose_books(hot, hot_count, at=spread_at, reference_mains=reference_mains)
            + _choose_books(near, near_count, at=spread_at)
            + _choose_books(distant, limit - hot_count - near_count)
        )
        if venue == "polymarket_us":
            if monotonic() >= self.pmus_priority_until:
                self.pmus_overdue = []
            priority.prioritize(self, due, selected, at)
        for due_at, starts, key, hot, near, bindings in active + renewals + selected:
            # A first observation or a renewal picked by expiry has no
            # elapsed interval from an ordinary scheduled due time.
            ordinary_due = due_at if key in self.attempted and key not in renewing else None
            planned[key[1:]] = (at, ordinary_due)
            if venue not in ("novig", "polymarket_us"):
                self.attempted[key] = at
            if venue == "polymarket_us":
                bindings = priority.planned_bindings(self, key, bindings, starts, hot, near)
            result.update(bindings)
        return result, stream_pmus

    def _identity_scope(self, venue, attempted):
        at = self.now()
        scopes = {}
        distant = {}
        urgent = set()
        subscribed = self.stream.wanted if venue == "polymarket_us" and self.stream is not None else ()
        recovery = self.restart_events[venue]
        for key in list(recovery):
            if key[1] - at <= main_first.CLOSE:
                del recovery[key]
        if not self.bindings and not recovery:
            return None
        recheck = at + IDENTITY_RECHECK_LEAD
        latest_start = at + DASHBOARD_DISCOVERY_WINDOW
        priority_until = at + IDENTITY_PRIORITY_WINDOW
        price_floor = at - COLD_BOOK_INTERVAL
        read_until = at + timedelta(seconds=READ_SECONDS)
        for cid, binding in self.bindings.items():
            if binding["venue"] != venue:
                continue
            event = binding["_record"]["event"]
            start = stamp(event["scheduled_start"])
            key = event["competition"], start
            if key in recovery:
                recovery[key].discard(binding["event_id"])
                if not recovery[key]:
                    del recovery[key]
            if not at < start <= latest_start:
                continue
            deadline = binding.get("terms_valid_until")
            deadline = stamp(deadline) if deadline else None
            # The catalog and the subsequent depth read have independent
            # deadlines. Leave room for one catalog retry and both reads
            # while a priced game is open. Never extend its terms.
            in_window = _purchase_window(start, at)
            priced_until = self.priced_expiries.get(cid)
            renew_by = recheck
            if in_window and priced_until and priced_until > price_floor:
                renew_by = max(recheck, at + IDENTITY_RETRY_WAIT + timedelta(seconds=2 * READ_SECONDS))
            if deadline and deadline > renew_by:
                continue
            if key in attempted and at - attempted[key] < IDENTITY_RETRY_WAIT:
                continue
            exact = bool(self.references.get(cid) and self.references[cid] > at)
            if start > priority_until:
                main = binding["_record"].get("comparison_source_metadata", {}).get("alternate") is False
                if deadline and not binding.get("reason") and (exact or main):
                    distant[key] = min(distant.get(key, not exact), not exact)
                continue
            # Advance renewal for priced games, but leave the reserved
            # distant turn intact when a near scope has no usable book.
            if binding.get("route") in subscribed or (
                deadline and priced_until and priced_until > price_floor
                and (in_window or deadline <= read_until)
            ):
                urgent.add(key)
            priced = bool(venue == "kalshi" and priced_until and priced_until > price_floor)
            expires = deadline if priced and deadline else at
            # Preserve an in-window priced book before refreshing an
            # unpriced identity. This only reorders already-due scopes.
            priority = (not in_window, not priced, not exact, priced and expires <= at, expires)
            scopes[key] = min(priority, scopes.get(key, priority))
        # An empty or partial first catalog leaves no binding to renew.
        # Reuse this venue's identity turn after the ordinary retry delay.
        # Rotate misses and leave the intervening turns for known markets.
        if recovery and (venue not in self.last_recovery or at - self.last_recovery[venue] >= IDENTITY_RETRY_WAIT):
            missing = []
            for scope in recovery:
                league, start = scope
                scanned = self.discovered.get((league, 0))
                if scanned and _purchase_window(start, at):
                    previous = max(scanned, attempted.get(scope, scanned))
                    if at - previous >= IDENTITY_RETRY_WAIT:
                        missing.append((previous, start, scope))
            if missing:
                return min(missing)[-1]
        near = min(
            scopes,
            key=lambda key: (
                scopes[key],
                attempted.get(key, at - timedelta(days=1)),
                key[1],
            ),
            default=None,
        )
        # An order-book receipt cannot renew the independent catalog terms.
        # Give one sparse turn to distant inventory behind near subscriptions
        # and priced near occurrences whose terms can expire during a read.
        if urgent:
            return min(urgent, key=lambda key: (scopes[key], key[1], key[0]))
        if any(start > priority_until and at - previous < DISTANT_IDENTITY_INTERVAL
               for (_, start), previous in attempted.items()):
            return near
        if subscribed:
            subscribed_scope = pmus_distant_scope(self.bindings.values(), at=at, subscribed=subscribed,
                attempted=attempted, lead=IDENTITY_RECHECK_LEAD)
            if subscribed_scope is not None:
                return subscribed_scope
        return min(distant, key=lambda key: (
            attempted.get(key, at - timedelta(days=1)), distant[key], key[1], key[0],
        ), default=near)

    async def refresh_identity(self, _, native, venue):
        """Renew identity for known priority occurrences independently of depth."""
        attempted = {}
        while True:
            if not self.enabled(venue):
                await asyncio.sleep(1)
                continue
            scope = self._identity_scope(venue, attempted)
            if scope is None:
                await asyncio.sleep(1)
                continue
            at = self.now()
            attempted = {key: prior for key, prior in attempted.items() if key[1] > at}
            attempted[scope] = at
            league, start = scope
            recovering = self.restart_events[venue].get(scope) if _purchase_window(start, at) else None
            if recovering:
                self.last_recovery[venue] = at
            window = start, start + timedelta(milliseconds=1)
            products = await asyncio.to_thread(self.products)
            if not self.enabled(venue):
                continue
            cutoff = self.now() + timedelta(seconds=READ_SECONDS)
            if venue == "kalshi":
                found = await Catalog().read(
                    native,
                    league,
                    {},
                    cutoff=cutoff,
                    products=products,
                    discover_window=window,
                )
            else:
                found = await pmus(
                    native,
                    league,
                    {},
                    at=at,
                    cutoff=cutoff,
                    products=products,
                    discover_window=window,
                )
            if self.enabled(venue):
                recovered = 0
                received = self.now()
                for cid, binding in found.items():
                    if cid not in self.bindings:
                        # A hint is never price evidence. Only a fresh catalog
                        # for the exact missing event can seed the book worker.
                        if (recovering and binding.get("event_id") in recovering and binding.get("venue") == venue
                                and _purchase_window(start, received) and binding.get("terms_valid_until")
                                and binding["_record"]["event"]["competition"] == league
                                and binding["contract"]["family"] in native_markets(self.owner.service.config)
                                and stamp(binding["scheduled_start"]) == start
                                and stamp(binding["terms_valid_until"]) > received
                                and len(self.bindings) < MAX_BINDINGS):
                            self.bindings[cid] = binding
                            recovered += 1
                    elif binding.get("terms_valid_until"):
                        current = self.bindings[cid].get("terms_valid_until")
                        if not current or stamp(binding["terms_valid_until"]) > stamp(
                            current
                        ):
                            self.bindings[cid] = binding
                if recovering:
                    activity = self.progress["feed_activity"].setdefault(venue, {})
                    activity.update(recovery_scope=[league, start.isoformat()], recovery_at=received.isoformat(),
                                    recovery_expected_events=len(recovering), recovery_bindings=recovered)
            await asyncio.sleep(1)

    def synchronized(self, bindings, cutoff, *, dashboard_confirmation=False):
        from .native_experiment_depth import synchronized_native

        with self.connector() as db:
            return synchronized_native(db, bindings, at=self.now(), cutoff=cutoff,
                                       dashboard_confirmation=dashboard_confirmation)

    async def read_exchanges(self, native, stream, plan, stream_pmus, cutoff, *, publish_ready=None, completed_polls=None):
        bindings = {
            cid: b
            for cid, b in plan.items()
            if b["venue"] in ("kalshi", "polymarket_us")
        }
        results = (
            await asyncio.to_thread(self.synchronized, bindings, cutoff, dashboard_confirmation=True)
            if bindings
            else {}
        )
        streamed = (
            await stream.read(stream_pmus, cutoff, new_only=True, acknowledge=False)
            if stream is not None else {}
        )
        for cid, book in streamed.items():
            results[cid] = adopt(results.get(cid), book, dashboard=True)
        at = self.now()
        # An active but expiring synchronized image cannot consume the
        # scheduled read. Explicit withdrawals still take precedence.
        pending = {}
        for cid, binding in bindings.items():
            book = results.get(cid)
            if book and (book.get("reason") in WITHDRAWALS
                         or not _purchase_window(stamp(binding["scheduled_start"]), at)
                         or book.get("valid_until") and not book.get("reason")
                         and exchange_expiry(binding, stamp(book["valid_until"])) > cutoff):
                continue
            if stream is not None and cid in stream_pmus and _covered(
                    stream, binding, at, self.priced_expiries.get(cid)):
                continue
            if cid not in streamed:
                results.pop(cid, None)
            pending[cid] = binding
        # Only a fully covered market can yield its slot without an HTTP
        # request. A synchronized side alone cannot defer its missing peer.
        def pmus_markets(rows):
            return {(b["venue"], b["event_id"], b["market_id"]) for b in rows.values()
                    if b["venue"] == "polymarket_us"}

        for key in pmus_markets(bindings) - pmus_markets(pending):
            self.attempted[key] = self.now()
            if key == self.pmus_displaced:
                self.pmus_displaced = None
        if pending and stream is not None and stream_pmus and publish_ready is not None:
            # Start the fallback once. Drain newly arriving images in bounded
            # batches under the same publisher while the book allowance is
            # busy. If both paths return a book, SQL orders the two receipts.
            async def poll():
                books = await self._read_ordinary_rest(native, pending, cutoff, completed_polls=completed_polls)
                if len(results) <= WRITE_BATCH:
                    return books
                # A wide stream can span many transactions. Queue the HTTP
                # reply on the same serialized writer as soon as it arrives.
                await publish_ready(books)
                return {}

            fallback = asyncio.create_task(poll())
            try:
                if results and not await publish_ready(results):
                    return await fallback
                while not fallback.done() and self.now() < cutoff:
                    await asyncio.wait({fallback}, timeout=STREAM_BATCH_SECONDS)
                    updates = stream.ready(stream_pmus, cutoff, new_only=True)
                    if updates and not await publish_ready(updates):
                        break
                return await fallback
            finally:
                if not fallback.done():
                    fallback.cancel()
                await asyncio.gather(fallback, return_exceptions=True)
        if pending:
            for cid, reply in (await self._read_ordinary_rest(
                    native, pending, cutoff, completed_polls=completed_polls)).items():
                if cid in results:
                    # A one-shot caller has no separate SQL publisher to
                    # reconcile fallback failure or an out-of-order reply.
                    results[cid] = adopt(results[cid], reply, confirm_http=True, dashboard=True)
                else:
                    results[cid] = reply
        return results

    def _stream_bindings(self, scope, keys):
        # A catalog renewal can finish while an earlier transaction waits.
        # Validate the current binding and image together, never splice a
        # later deadline onto an earlier book.
        watched = {}
        for cid in keys:
            binding = scope[cid]
            current = self.bindings.get(cid)
            if (current and not current.get("reason") and current.get("terms_valid_until")
                    and current.get("contract") == binding.get("contract")
                    and stamp(current["terms_valid_until"]) > stamp(binding["terms_valid_until"])):
                binding = current
            watched[cid] = binding
        return watched

    def _expiring_images(self, stream, scope, written):
        at = self.now()
        through = at + native_dashboard_refresh_lead("polymarket_us")
        due = [cid for cid, expiry in written.items() if expiry <= through
               and _purchase_window(stamp(scope[cid]["scheduled_start"]), at)]
        if not due:
            return {}
        changed = stream.ready(self._stream_bindings(scope, due), None, new_only=True)
        # Rotate the oldest due mains first. A new halt always takes
        # precedence. An old or unchanged image cannot renew a price.
        def priority(cid):
            metadata = scope[cid]["_record"].get("comparison_source_metadata") or {}
            main = metadata.get("alternate") is False or (
                metadata.get("alternate") is None and self.reference_main_lines.get(cid)
                and self.references.get(cid) and self.references[cid] > at)
            return not changed[cid].get("reason"), not main, written[cid]

        ready = [cid for cid, book in changed.items()
                 if book.get("reason") or stamp(book["valid_until"]) > max(at, written[cid])]
        return {cid: changed[cid] for cid in sorted(ready, key=priority)[:WRITE_BATCH]}

    async def publish_exchange_books(self, native, stream, plan, stream_pmus, cutoff, *, writer=None):
        # A sibling stream can still be publishing when HTTP completes.
        # Keep the actual response until save() takes ownership, even while
        # waiting for the previous turn or a task's first scheduled step.
        completed = {}

        def handoff(batch):
            for cid, book in batch.items():
                if completed.get(cid) is book:
                    del completed[cid]

        def interrupted(_task=None):
            if not completed:
                return
            polls = PollResults()
            for row in observation_receipts(completed):
                if row:
                    polls.collect(row)
            for row in polls.finish('turn_interrupted_before_selection', stage='validation'):
                self.note_receipt(row)
            completed.clear()

        async def publish_ready(observations):
            if not observations:
                return False
            if stream is None:
                handoff(observations)
                return await self.save(observations)

            written = {}

            async def commit(batch):
                # A batch can commit a prefix, or return ready while every
                # ticket was superseded. Only advance the committed cursors.
                committed = {}
                handoff(batch)
                ready = await self.save(batch, committed=committed)
                if committed:
                    stream.acknowledge(committed)
                for cid, book in committed.items():
                    if (cid in stream_pmus and book.get("receipts")
                            and book["receipts"][0].get("source") == PMUS_STREAM and not book.get("reason")):
                        written[cid] = stamp(book["valid_until"])
                if len(self.receipt_evidence["polymarket_us"]) >= RECEIPT_FLUSH:
                    await self.flush_receipts("polymarket_us")
                return ready

            # A single HTTP response can span transactions or fail on a
            # prefix. Let save() account for every side of that response
            # together while still writing at most WRITE_BATCH per turn.
            if any(quote_lane(book) in REST_LANES.values() for book in observations.values()):
                return await commit(observations)
            pending = iter(observations)
            while keys := list(islice(pending, WRITE_BATCH)):
                # Between ordinary transactions, give expiring live prices
                # one writer turn. Each pass still advances the full slate.
                updates = self._expiring_images(stream, stream_pmus, written)
                if updates and not await commit(updates):
                    return False
                batch = {cid: observations[cid] for cid in keys}
                watched = self._stream_bindings(stream_pmus, (
                    cid for cid, book in batch.items() if cid in stream_pmus and book.get("receipts")
                    and book["receipts"][0].get("source") == PMUS_STREAM))
                if watched:
                    for cid, latest in stream.ready(watched, None, new_only=True).items():
                        batch[cid] = adopt(batch[cid], latest, dashboard=True)
                if not await commit(batch):
                    return False
            return True

        async def intermediate(books):
            # read_exchanges can interleave stream batches and an in-flight
            # fallback. The preceding turn must finish before either starts.
            if writer:
                await writer.drain(books)
            return await publish_ready(books)

        observations_scheduled = False
        try:
            observations = await self.read_exchanges(
                native, stream, plan, stream_pmus, cutoff, publish_ready=intermediate, completed_polls=completed,
            )
            if writer and observations:
                completed.update(observations)
                await writer.drain(observations)
                writer.start(publish_ready, observations)
                writer.active.add_done_callback(interrupted)
                observations_scheduled = True
                return
            await publish_ready(observations)
        finally:
            if not observations_scheduled:
                interrupted()

    async def read_prophetx(self, plan, cutoff):
        if self.prophetx is None or not self.enabled("prophetx"):
            return {}
        events = {b["event_id"] for b in plan.values() if b["venue"] == "prophetx"}
        found, reason = await self.prophetx.refresh(events, cutoff)
        if reason and reason != "deferred":
            self.progress["access_gaps"]["prophetx"] = reason
        elif found:
            self.progress["access_gaps"].pop("prophetx", None)
        for cid, binding in self.bindings.items():
            if binding["venue"] != "prophetx":
                continue
            changed = self.prophetx.event_changes.get(binding["event_id"])
            if changed and stamp(binding["_record"]["event"]["scheduled_start"]) == changed[2]:
                why, proof, _ = changed
                found[cid] = dict(binding, reason=why, levels=[], complete=False,
                                  receipts=[proof], source_at=None, received_at=proof["received_at"])
        return {cid: book for cid, book in found.items() if cid in self.bindings}

    async def _publish_novig_detail(self, chunk, timing, enqueued):
        started = monotonic()
        timing["ordered_queue_ms"] = round((started - enqueued) * 1000, 3)
        try:
            accepted = await self.save(chunk, timing=timing)
        except (Exception, asyncio.CancelledError) as error:
            timing.update(disposition='publication_outcome_unknown', failure=_worker_failure(error))
            raise
        finally:
            timing["writer_total_ms"] = round((monotonic() - started) * 1000, 3)
        timing['accepted'] = accepted
        if (committed := timing.get("commit_observed_by")) and (deadline := timing.get("book_valid_until")):
            remaining = (stamp(deadline) - stamp(committed)).total_seconds()
            timing["book_remaining_ms_at_commit"] = round(remaining * 1000, 3)
            if timing.get('receipt_at'):
                timing['receipt_to_commit_ms'] = round(
                    (stamp(committed) - stamp(timing['receipt_at'])).total_seconds() * 1000, 3)
            if timing.get('published_rows') and accepted:
                timing['disposition'] = 'committed' if remaining > 0 else 'commit_observed_after_deadline'
            else:
                timing.setdefault('disposition', 'no_new_revision')
        return accepted

    async def read_novig(self, novig, plan, cutoff):
        if not plan:
            return False
        # A turn has at most one validated quote pair per market. Keep
        # catalog and lifecycle work outside the exact quote lane.
        catalog_batches = asyncio.PriorityQueue(maxsize=2 * BOOKS_PER_TURN["novig"] + 1)
        quote_batches = asyncio.PriorityQueue(maxsize=BOOKS_PER_TURN['novig'] + 1)
        quote_pick = asyncio.Lock()
        orders = count()
        publications = []

        async def next_batch(queue):
            if queue is catalog_batches:
                return await queue.get()
            # Keep one picker. Leave arrivals in their queue until the
            # current SQL attempt finishes, including a busy-market refusal.
            async with quote_pick:
                async with self.exact_publication_turn:
                    if not queue.empty():
                        return queue.get_nowait()
                # Never hold the writer while waiting for another HTTP read.
                return await queue.get()

        async def publish_batches(queue):
            while True:
                priority, order, pending, remaining, timing, enqueued = await next_batch(queue)
                if pending is None:
                    return
                # Metadata renewal can return hundreds of unrelated sides.
                # Do not drain them across several subsequent REST turns.
                # Priority 1 withdrawals and timed quotes always run.
                if priority == 2:
                    at = self.now()
                    busy = self.publication_active or self.due_publications or self.ordinary_publications
                    if at > cutoff or busy:
                        self.progress['novig_catalog_deferred'] = dict(
                            at=at.isoformat(), sides=remaining,
                            reason='turn_cutoff' if at > cutoff else 'publication_slot_busy')
                        continue
                chunk = dict(islice(pending, WRITE_BATCH))
                if timing is None:
                    # Discovery revisits optional catalog bindings. Allow the
                    # next REST turn during paid admission. Always wait for
                    # authoritative withdrawals.
                    accepted = await self.save(chunk, wait_for_sgo_turn=priority == 1)
                    if accepted and priority == 2:
                        event = next(iter(chunk.values())).get('event_id')
                        cursors = self.novig_catalog_after
                        cursors.pop(event, None)
                        if remaining > len(chunk):
                            cursors[event] = next(reversed(chunk))
                            if len(cursors) > 128:
                                del cursors[next(iter(cursors))]
                    if not accepted and priority == 2:
                        self.progress['novig_catalog_deferred'] = dict(
                            at=self.now().isoformat(), sides=remaining, reason=self.progress.get('reason'))
                else:
                    accepted = await self._publish_novig_detail(chunk, timing, enqueued)
                if accepted and remaining > len(chunk):
                    # Keep catalog order while allowing an urgent lifecycle
                    # change to pass work outside its transaction boundary.
                    queue.put_nowait((priority, order, pending, remaining - len(chunk), timing, enqueued))

        async def run_turn(tasks):
            queued = False
            tasks.create_task(publish_batches(catalog_batches))
            # Each planned pair can yield its slot on a busy market without
            # blocking another pair. The exact writer itself remains serial.
            for _ in range(BOOKS_PER_TURN['novig']):
                tasks.create_task(publish_batches(quote_batches))
            async with aclosing(self._novig_batches(novig, plan, cutoff)) as received:
                async for urgent, batch, timing in received:
                    if timing is not None:
                        queue = quote_batches
                        priority = 0 if timing.get('pregame_main') else 1
                        timing['independent_quote'] = True
                        publications.append(timing)
                        self.progress["novig_detail_publications"] = [
                            *self.progress.get("novig_detail_publications", ())[-11:], timing
                        ]
                    else:
                        queue = catalog_batches
                        priority = 1 if urgent else 2
                    if priority == 2:
                        # Rotate only the current inventory. Never replay stale
                        # metadata from an earlier turn or defer a withdrawal.
                        cursor = self.novig_catalog_after.get(next(iter(batch.values())).get('event_id'))
                        if cursor in batch:
                            rows = deque(batch.items())
                            rows.rotate(-list(batch).index(cursor) - 1)
                            batch = dict(rows)
                    # Preserve FIFO within each service class, independent of
                    # the age of a cached public response.
                    order = next(orders)
                    if timing is not None:
                        timing['ordered_queue_depth'] = queue.qsize()
                    await queue.put((priority, order, iter(batch.items()),
                                       len(batch), timing, monotonic()))
                    queued = True
            await catalog_batches.put((3, next(orders), None, 0, None, None))
            for _ in range(BOOKS_PER_TURN['novig']):
                await quote_batches.put((3, next(orders), None, 0, None, None))
            return queued

        try:
            async with asyncio.TaskGroup() as tasks:
                return await run_turn(tasks)
        finally:
            # Retain a compact disposition as long as the selected attempt,
            # even when the shorter detailed timing ring has rotated.
            by_operation = {attempt['operation_id']: attempt
                            for attempt in self.progress.get('novig_recent_book_attempts', ())}
            for timing in publications:
                if 'writer_total_ms' not in timing:
                    timing['disposition'] = 'interrupted_before_publication'
                if attempt := by_operation.get(timing.get('operation_id')):
                    attempt.update(publication=timing.get('disposition'),
                                   published_rows=timing.get('published_rows'),
                                   commit_observed_by=timing.get('commit_observed_by'))

    def _record_novig_attempts(self, attempts):
        # Observers can fall behind without delaying a dispatch or publication.
        if self.novig_attempts is not None and attempts:
            try:
                self.novig_attempts.put_nowait(attempts)
            except asyncio.QueueFull:
                self.progress['novig_attempt_batches_dropped'] = self.progress.get('novig_attempt_batches_dropped', 0) + 1

    async def _novig_batches(self, novig, plan, cutoff):
        def revoke(proof, reason, bindings):
            received = proof["received_at"]
            return {
                cid: dict(
                    binding,
                    reason=reason,
                    levels=[],
                    complete=False,
                    catalog_only=False,
                    received_at=received,
                    valid_until=received,
                    receipts=[proof],
                )
                for cid, binding in bindings.items()
            }

        selected_at = self.now()
        selected = defaultdict(dict)
        for cid, binding in plan.items():
            if binding['venue'] == 'novig':
                selected[binding['event_id'], binding['market_id']][cid] = binding
        outcomes = {}
        for (eid, mid), sides in selected.items():
            start = next(iter(sides.values())).get('_record', {}).get('event', {}).get('scheduled_start')
            outcomes[eid, mid] = dict(native_event_id=eid, market_id=mid,
                starts_at=stamp(start) if start else None, selected_at=selected_at,
                started_at=None, response_at=None, http_status=None, valid_until=None, reason=None)

        attempts = dict(planned=len(selected), dispatched=0, ended_before_dispatch={})
        self.progress["novig_book_turn"] = attempts
        operations = {key: dict(operation_id=uuid4().hex,
                                scheduled_due_at=self.planned_books.get('novig', {}).get(key, (None, None))[1])
                      for key in outcomes}
        turn_ended = False

        async def read_detail(eid, mid, sides, *, due_main=False):
            operation = operations[eid, mid]
            operation['detail_entered_at'] = self.now().isoformat()
            operation['failure_phase'] = 'admission'
            try:
                return await validate_detail(eid, mid, sides, due_main)
            except (Exception, asyncio.CancelledError) as error:
                outcomes[eid, mid]['reason'] = ('turn_interrupted' if isinstance(error, asyncio.CancelledError)
                                                 else 'worker_exception')
                operation['failure'] = _worker_failure(error)
                raise

        async def validate_detail(eid, mid, sides, due_main):
            outcome = outcomes[eid, mid]
            operation = operations[eid, mid]

            def dispatched(at):
                if turn_ended or not self.enabled('novig'):
                    return False
                self.attempted['novig', eid, mid] = at
                attempts['dispatched'] += 1
                outcome['started_at'] = at
                operation.update(attempt_id=uuid4().hex, failure_phase='http',
                    selection_to_http_ms=round((at - selected_at).total_seconds() * 1000, 3),
                    admission_wait_before_http_ms=round(
                        (at - stamp(operation['detail_entered_at'])).total_seconds() * 1000, 3))
                self._record_novig_attempts([dict(outcome)])

            detail = await novig.read_book(mid, cutoff, on_dispatch=dispatched)
            validation_started = monotonic()
            operation['failure_phase'] = 'validation'
            if detail.receipt:
                self._note_feed_responses('novig', (detail.receipt,))
                status = detail.receipt.get('status')
                outcome.update(http_status=status,
                               response_at=detail.receipt.get('received_at') if status is not None else None)
                operation.update(receipt_sha256=detail.receipt.get('sha256'),
                                 receipt_id=detail.receipt.get('receipt_id'),
                                 book_sequence=detail.receipt.get('sequence'))
                if detail.receipt.get('requested_at') and outcome['response_at']:
                    operation['http_ms'] = round((stamp(outcome['response_at']) -
                                                  stamp(detail.receipt['requested_at'])).total_seconds() * 1000, 3)
            elif outcome['started_at'] is not None:
                operations[eid, mid]['failure_phase'] = 'response_unobserved_by_cutoff'

            ready = {}
            rejected = {}
            for cid, base in sides.items():
                book = book_depth(base['_binding'], detail, self.now(), catalog=base, dashboard=True)
                if not book.get('reason'):
                    ready[cid] = dict(book, _record=base['_record'])
                else:
                    rejected[cid] = book['reason']
                    if outcome['reason'] is None:
                        outcome['reason'] = book['reason']
            if rejected:
                operation['rejected_offers'] = rejected
            if detail.receipt:
                self.note_receipt(physical('novig', detail.receipt, market=mid, event=eid,
                    reason=detail.reason or outcome['reason'], observations=tuple(ready.items())))
            if ready:
                outcome['valid_until'] = min(stamp(book['valid_until']) for book in ready.values())
                outcome['reason'] = None
                operation['validated_offers'] = sorted(ready)
                operation['failure_phase'] = None
            elif detail.receipt and detail.receipt.get('failure_phase'):
                operation['failure_phase'] = detail.receipt['failure_phase']
            if outcome['started_at'] is None:
                # A shared request can return a usable receipt without this
                # turn initiating another HTTP request for the same market.
                requested = (detail.receipt or {}).get('requested_at')
                outcome['reason'] = ('coalesced_request' if requested else
                                     outcome['reason'] or detail.reason or 'no_request_started')
                if requested:
                    key = 'novig', eid, mid
                    requested = stamp(requested)
                    self.attempted[key] = max(requested, self.attempted.get(key, requested))
                else:
                    operation['failure_phase'] = 'admission'
            if ready:
                return True, ready, dict(event_id=eid, market_id=mid, offer_ids=sorted(ready),
                    pregame_main=due_main, admission_wait_before_http_ms=operation.get('admission_wait_before_http_ms'),
                    selected_at=selected_at.isoformat(), selection_to_http_ms=operation.get('selection_to_http_ms'),
                    http_ms=operation.get('http_ms'), receipt_id=operation.get('receipt_id'),
                    kickoff=outcome['starts_at'].isoformat() if outcome['starts_at'] else None,
                    book_sequence=operations[eid, mid]['book_sequence'],
                    book_valid_until=outcome['valid_until'].isoformat(),
                    requested_at=detail.receipt.get('requested_at'),
                    operation_id=operations[eid, mid]['operation_id'],
                    attempt_id=operations[eid, mid].get('attempt_id'),
                    receipt_sha256=detail.receipt['sha256'], receipt_at=detail.receipt['received_at'],
                    validation_ms=round((monotonic() - validation_started) * 1000, 3))
            return None

        pending_events = defaultdict(list)
        self._record_novig_attempts([dict(row) for row in outcomes.values()])
        completed = False
        try:
            for (eid, mid), sides in selected.items():
                at = self.now()
                if not self.enabled('novig') or at >= cutoff:
                    break
                outcome = outcomes[eid, mid]
                starts = outcome['starts_at']
                pregame_main = starts and at < starts and self._main_line(sides)
                # These clocks belong to the previously accepted market and
                # phase metadata. Refresh them normally as they approach expiry.
                usable_through = at + timedelta(seconds=REQUEST_SPACING_SECONDS)
                if not all(all(b.get(field) and stamp(b[field]) > usable_through
                               for field in ('identity_valid_until', 'phase_valid_until')) for b in sides.values()):
                    pending_events[eid].append(mid)
                    continue
                result = await read_detail(eid, mid, sides, due_main=pregame_main)
                if result is not None:
                    yield result

            for eid, wanted in pending_events.items():
                if not self.enabled('novig') or self.now() >= cutoff:
                    break
                renewal_started = monotonic()
                (event, proof, reason), inventory = await asyncio.gather(
                    novig.read_event_metadata(eid, cutoff, lifecycle=True),
                    novig.read_event(eid, cutoff, moneyline=True),
                )
                renewal_ms = round((monotonic() - renewal_started) * 1000, 3)
                for mid in wanted:
                    operations[eid, mid]['metadata_ms'] = renewal_ms
                if reason == 'native_market_withdrawn' or (event and event['status'] != 'OPEN_PREGAME'):
                    for mid in wanted:
                        outcomes[eid, mid]['reason'] = 'event_closed_or_withdrawn'
                    withdrawn = revoke(proof, reason or 'native_market_halted', {
                        cid: b for cid, b in self.bindings.items()
                        if b['venue'] == 'novig' and b['event_id'] == eid
                    })
                    if withdrawn:
                        yield True, withdrawn, None
                    continue
                refreshed = {}
                if not reason:
                    try:
                        refreshed = novig_bindings(event, inventory.markets, proof, at=self.now(), dashboard=True)
                    except (ArithmeticError, KeyError, TypeError, ValueError):
                        # A partial catalog need not establish both participant
                        # roles. The exact accepted identities remain usable.
                        pass
                for cid, binding in refreshed.items():
                    if cid in self.bindings or len(self.bindings) < MAX_BINDINGS:
                        self.bindings[cid] = binding
                pending = dict(refreshed)
                for mid in wanted:
                    if not self.enabled('novig') or self.now() >= cutoff:
                        break
                    starts = outcomes[eid, mid]['starts_at']
                    # A reschedule can keep the same event, market and both
                    # outcomes. Never send a book against the old occurrence
                    # or attach a new kickoff to the original selection.
                    if (not reason and proof and starts and type(event.get('startsTs')) is int
                            and event['startsTs'] != round(starts.timestamp() * 1000)):
                        outcomes[eid, mid]['reason'] = 'native_schedule_changed'
                        yield True, revoke(proof, 'native_identity_changed', selected[eid, mid]), None
                        continue
                    sides = {cid: b for cid, b in refreshed.items() if b['market_id'] == mid}
                    if not sides:
                        from app.comparison.native_observation import WITHDRAWALS

                        sides = selected[eid, mid]
                        if not reason and not inventory.reason:
                            _, witness, unavailable = await novig.read_market_metadata(eid, mid, cutoff)
                            if unavailable in WITHDRAWALS and witness:
                                outcomes[eid, mid]['reason'] = 'market_withdrawn'
                                yield True, revoke(witness, unavailable, sides), None
                                continue
                    at = self.now()
                    due_main = starts and at < starts and self._main_line(sides)
                    result = await read_detail(eid, mid, sides, due_main=bool(due_main))
                    if result is not None:
                        for cid in result[1]:
                            pending.pop(cid, None)
                        yield result
                if pending:
                    yield False, pending, None
            completed = True
        finally:
            # A detached shared HTTP task cannot dispatch after this turn has ended.
            turn_ended = True
            ended = attempts['ended_before_dispatch']
            for outcome in outcomes.values():
                if outcome['started_at'] is not None:
                    continue
                if not outcome['reason']:
                    if not self.enabled('novig'):
                        outcome['reason'] = 'source_disabled'
                    else:
                        outcome['reason'] = 'turn_cutoff' if completed else 'turn_interrupted'
                reason = outcome['reason']
                ended[reason] = ended.get(reason, 0) + 1
            attempts['not_dispatched'] = attempts['planned'] - attempts['dispatched']
            if outcomes:
                self.progress['novig_recent_book_attempts'] = [
                    *self.progress.get('novig_recent_book_attempts', ())[-24:],
                    *({name: value.isoformat() if hasattr(value, 'isoformat') else value
                       for name, value in (outcome | operations[key]).items()} for key, outcome in outcomes.items()),
                ][-32:]
            self._record_novig_attempts([dict(row) for row in outcomes.values()])

    async def books(self, novig, native, venue, stream=None):
        activity = self.progress["feed_activity"].setdefault(venue, {})
        if venue in ("kalshi", "polymarket_us") and self.exchange_writers == 2:
            try:
                async with asyncio.TaskGroup() as group:
                    await self._book_turns(novig, native, venue, stream, activity,
                                           VenueWriter(group, activity, self.now))
            finally:
                # TaskGroup joins the in-flight SQL write before audit flush.
                await self.flush_receipts(venue)
        else:
            await self._book_turns(novig, native, venue, stream, activity, None)

    async def _book_turns(self, novig, native, venue, stream, activity, writer):
        worker = self.progress["workers"].setdefault("native_books_" + venue, {})
        while True:
            if not self.enabled(venue):
                if venue in REST_LANES:
                    self.progress["quote_lanes"][REST_LANES[venue]].update(
                        state="waiting", reason="native_source_paused", next_due_at=None, missed_turns=0)
                if stream is not None:
                    await stream.close()
                await asyncio.sleep(1)
                continue
            plan, stream_pmus = self._book_plan(venue, stream)
            checked = self.now()
            # A stream can receive a new depth image even between planned HTTP turns.
            has_inventory = activity.get("bindings")
            activity["checked_at"] = checked.isoformat()
            if plan:
                self._book_attempt(venue)
            elif not has_inventory or activity.get("state") in (None, "starting", "quiet"):
                activity.update(state="quiet", reason="no_pregame_markets" if not has_inventory
                                else "waiting_for_scheduled_book_turn")
            cutoff = self.now() + timedelta(seconds=READ_SECONDS)
            try:
                if venue == "novig":
                    await self.read_novig(novig, plan, cutoff)
                elif venue == "prophetx":
                    results = await self.read_prophetx(plan, cutoff)
                    if results:
                        await self.save(results)
                else:
                    await self.publish_exchange_books(native, stream, plan, stream_pmus, cutoff, writer=writer)
            finally:
                # A supervised restart may be the last turn for this source.
                await self.flush_receipts(venue)
            worker["last_completed_at"] = self.now().isoformat()
            pause = TURN_PAUSE_SECONDS
            if (venue == 'novig' or venue in REST_LANES) and (plan or stream_pmus):
                # Pace active turns from dispatch, independent of game time.
                pause = max(0, pause - (self.now() - checked).total_seconds())
            await asyncio.sleep(pause)

    async def supervise(self, name, work, *args):
        from psycopg.errors import InsufficientPrivilege

        worker = self.progress["workers"].setdefault(name, {})
        config = self.owner.service.config
        limit = config.get("reconnect_failures", DEFAULT["reconnect_failures"])
        retries = config.get("backoff_seconds", DEFAULT["backoff_seconds"])
        recovery = timedelta(seconds=config.get("rediscovery_seconds", DEFAULT["rediscovery_seconds"]))
        issue = getattr(self.owner.service, "issue", None)
        venue = next((venue for venue in BOOKS_PER_TURN if name.endswith("_" + venue)), "service")
        failures = 0
        while True:
            started = self.now()
            worker.update(state="running", started_at=started.isoformat())
            try:
                await work(*args)
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
                reason = "worker_cancelled"
            except Exception as error:
                failure(__name__, name, error)
                worker['last_failure'] = _worker_failure(error)
                denied = isinstance(error, InsufficientPrivilege) or (
                    isinstance(error, ExceptionGroup) and error.subgroup(InsufficientPrivilege) is not None)
                reason = "database_permission_denied" if denied else type(error).__name__
            else:
                reason = "worker_exited"
            failed_at = self.now()
            if (worker.get("last_completed_at", "") >= started.isoformat()
                    and failed_at - started >= recovery):
                failures = 0
            failures += 1
            worker.update(reason=reason, failed_at=failed_at.isoformat(), failures=failures)
            if reason == "database_permission_denied":
                break
            cooldown = failures >= limit
            worker["state"] = "retrying"
            if issue:
                issue(venue, "local_defect", "dashboard_worker_failed" if cooldown else "dashboard_worker_retrying")
            delay = (max(recovery.total_seconds(), retries[-1]) if cooldown
                     else retries[min(failures - 1, len(retries) - 1)])
            worker["retry_at"] = (self.now() + timedelta(seconds=delay)).isoformat()
            await asyncio.sleep(delay)
            worker.pop("retry_at", None)
        worker.update(state="failed", reason=reason)
        if issue:
            issue(venue, "local_defect", "dashboard_worker_failed")

    async def run(self, novig, native):
        from .native_trading_prophetx import MarketData, credentials
        from .native_trading_pmus_stream import DashboardMarketStream

        self.stream = stream = DashboardMarketStream(
            now=self.now,
            allowed=lambda: self.enabled("polymarket_us"),
            receipt_observer=self.note_receipt,
            progress=self.progress["quote_lanes"][PMUS_STREAM_LANE],
            initial_image_seconds=REST_STALL_TURNS * (READ_SECONDS + TURN_PAUSE_SECONDS),
        )

        async def supervise(name, work, *args):
            await self.supervise(name, work, novig, native, *args)
        try:
            try:
                config = await asyncio.to_thread(credentials)
                self.prophetx = MarketData(
                    config,
                    now=self.now,
                    allowed=lambda: self.enabled("prophetx"),
                    requests=self.owner.service.config["requests_per_source"],
                    bytes_limit=self.owner.service.config["source_bytes"],
                )
                self.progress["access_gaps"].pop("prophetx", None)
            except ValueError as error:
                self.progress["access_gaps"]["prophetx"] = str(error)

            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(supervise("native_discovery", self.discovery))
                tasks.create_task(supervise("native_stream_continuity",
                    lambda _novig, _native: self.stream_gaps(stream)))
                tasks.create_task(self.supervise("native_view_listener", self.listen_views))
                tasks.create_task(self.supervise("native_publication_maintenance", self.maintain_publication))
                for venue in BOOKS_PER_TURN:
                    tasks.create_task(
                        supervise(
                            "native_books_" + venue,
                            self.books,
                            venue,
                            stream if venue == "polymarket_us" else None,
                        )
                    )
                for venue in ("kalshi", "polymarket_us"):
                    tasks.create_task(
                        supervise(
                            "native_identity_" + venue, self.refresh_identity, venue
                        )
                    )
        finally:
            try:
                await stream.close()
            finally:
                self.stream = None
                if self.prophetx is not None:
                    client, self.prophetx = self.prophetx, None
                    await client.close()
