"""Independent native discovery and paced, deduplicated Dashboard book refresh."""

import asyncio
from collections import Counter, defaultdict
from datetime import timedelta
from itertools import count, islice
from time import monotonic

from app.comparison.native_observation import (
    PMUS_STREAM, STREAM_GAP, SYNCHRONIZED_STREAM, adopt, stream_witness,
)
from app.comparison.source_clock import native_dashboard_refresh_lead
from app.research.experiment import utc
from app.storage.store import connect, stamp

from .current_policy import aggregate_scope, native_markets, source_paused
from .dashboard_kalshi import Catalog
from .dashboard_pmus import read as pmus
from .native_trading_novig import discover as novig_discover, bindings as novig_bindings
from .native_trading_pmus_stream import distant_identity_scope as pmus_distant_scope, subscriptions as pmus_subscriptions
from .novig_experiment_depth import book_depth

DISCOVERY_SECONDS = 45
READ_SECONDS = 6
BOOKS_PER_TURN = {"novig": 3, "kalshi": 16, "polymarket_us": 6, "prophetx": 12}
MAX_BINDINGS = 32768
WRITE_BATCH = 24
SGO_REFERENCE_BATCH = 48
IDENTITY_RECHECK_LEAD = timedelta(seconds=18)
IDENTITY_RETRY_WAIT = timedelta(seconds=15)
COLD_BOOK_INTERVAL = timedelta(seconds=30)
TURN_PAUSE_SECONDS = 2
SGO_MONITOR_ADMISSION_PENDING = 'sgo_monitor_admission_pending'
SGO_MATERIAL_PUBLICATION_PENDING = 'sgo_material_publication_pending'


def _choose_books(due, limit):
    # Use at most half this cohort's existing slots for verified main lines.
    # Remaining slots preserve the oldest-due rotation and its broad discovery.
    mains = list(
        islice(
            (
                row
                for row in due
                if all(
                    binding["_record"]
                    .get("comparison_source_metadata", {})
                    .get("alternate")
                    is False
                    for binding in row[-1].values()
                )
            ),
            limit // 2,
        )
    )
    reserved = {row[2] for row in mains}
    return mains + list(
        islice((row for row in due if row[2] not in reserved), limit - len(mains))
    )


class NativeTrading:
    def __init__(self, owner, *, connector=connect, now=utc):
        self.owner, self.connector, self.now = owner, connector, now
        self.catalog = Catalog()
        self.bindings = {}
        self.attempted = {}
        self.discovered = {}
        self.references = {}
        self.priced_expiries = {}
        self.reference_pending = {}
        self.reference_wake = asyncio.Event()
        self.last_pruned = None
        self.prophetx = None
        self.stream = None
        self.progress = dict(
            state="starting",
            source_authority="official_venue_apis",
            access_gaps={"prophetx": "production_market_data_key_required"},
            league_access_gaps={"prophetx": {}},
            feed_activity={},
        )

    def enabled(self, venue=None):
        service = self.owner.service
        return (
            service.dispatch
            and not service.globally_stopped
            and (venue is None or not source_paused(venue, service.paused_sources))
        )

    def protected(self):
        return self.owner._near_checkpoint()

    def products(self):
        from app.fees.product_schedules import read_all

        with self.connector() as db:
            return read_all(db)

    def monitor_admission_idle(self):
        return getattr(getattr(self.owner.service, 'sink', None), 'sgo_monitor_admission_idle', None)

    def write(self, observations, *, timing=None, reference_ids=None, material=False):
        from psycopg.errors import LockNotAvailable

        from app.research.records import LOCK as STORAGE_ADMISSION_LOCK
        from app.storage.native_trading import PUBLICATION_LOCK, publish
        from app.storage import native_trading_sgo_work as sgo_work
        from .mens_d1_jobs import _late_capture_due
        from .runtime_status import AUTHORITY_LOCK

        monitor_idle = self.monitor_admission_idle()
        if timing is not None:
            timing["writer_started_at"] = self.now().isoformat()
        with self.connector() as db:
            # Take the session locks before the snapshot so waiters see the
            # preceding native commit and the latest runtime authority.
            # The dedicated connection releases both locks when it closes.
            lock_started = monotonic()
            def deferred(reason):
                if timing is not None:
                    timing["lock_and_guard_ms"] = round((monotonic() - lock_started) * 1000, 3)
                    timing["disposition"] = reason
                return dict(state="deferred", reason=reason)

            if not material and monitor_idle is not None and not monitor_idle.is_set():
                return deferred(SGO_MONITOR_ADMISSION_PENDING)
            try:
                db.execute("SELECT pg_advisory_lock(%s)", (PUBLICATION_LOCK,))
                if timing is not None:
                    timing["publication_lock_ms"] = round((monotonic() - lock_started) * 1000, 3)
                if not material:
                    db.execute("SELECT pg_advisory_lock_shared(%s)", (AUTHORITY_LOCK,))
            except LockNotAvailable:
                return deferred("native_publication_lock_timeout")
            if not self.enabled() or self.protected() or _late_capture_due(db, self.now()):
                return deferred("protected_checkpoint")
            storage_started = monotonic()
            if material:
                if not self.enabled("sportsgameodds"):
                    return deferred("sgo_source_paused")
                if monitor_idle is not None and not self.owner.service.sink.claim_sgo_material_turn():
                    return deferred(SGO_MONITOR_ADMISSION_PENDING)
                # Join the physical writer queue. A try-lock repeatedly lost
                # to consecutive admissions and routine native publications.
                try:
                    db.execute("SELECT pg_advisory_lock(%s)", (STORAGE_ADMISSION_LOCK,))
                except LockNotAvailable:
                    if timing is not None:
                        timing["storage_lock_ms"] = round((monotonic() - storage_started) * 1000, 3)
                    return deferred("native_storage_admission_timeout")
            else:
                if monitor_idle is not None and not monitor_idle.is_set():
                    return deferred(SGO_MONITOR_ADMISSION_PENDING)
                sink = getattr(self.owner.service, "sink", None)
                if (monitor_idle is not None and self.enabled("sportsgameodds")
                        and sink.sgo_material_turn_waiting(max_wait=TURN_PAUSE_SECONDS)
                        and sgo_work.material_pending(db, at=self.now(), paused={
                            venue for venue in BOOKS_PER_TURN if not self.enabled(venue)
                        })):
                    # Immediately after an SGO commit, a native write can
                    # arrive before the notified worker. Give material work
                    # first refusal for a bounded interval and release our
                    # publication lock so it can take that turn.
                    return deferred(SGO_MATERIAL_PUBLICATION_PENDING)
                if not db.execute(
                    "SELECT pg_try_advisory_lock(%s) acquired", (STORAGE_ADMISSION_LOCK,)
                ).fetchone()["acquired"]:
                    return deferred("native_storage_admission_busy")
                if monitor_idle is not None and not monitor_idle.is_set():
                    return deferred(SGO_MONITOR_ADMISSION_PENDING)
            if timing is not None:
                timing["storage_lock_ms"] = round((monotonic() - storage_started) * 1000, 3)
            if material and not db.execute(
                "SELECT pg_try_advisory_lock_shared(%s) acquired", (AUTHORITY_LOCK,)
            ).fetchone()["acquired"]:
                # A queued physical turn does not hold up Stop or Pause. Yield
                # if the authority writer is still working when storage opens.
                return deferred("native_runtime_authority_busy")
            with db.transaction():
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                runtime = db.execute(
                    "SELECT runtime_id,dispatch,global_stopped,paused_sources FROM public.data_runtime WHERE singleton"
                ).fetchone()
                if runtime and (
                    runtime["global_stopped"]
                    or not runtime["dispatch"]
                    or str(runtime["runtime_id"]) != self.owner.service.runtime_id
                ):
                    return deferred("native_runtime_authority_changed")
                if (
                    not self.enabled()
                    or self.protected()
                    or _late_capture_due(db, self.now())
                ):
                    return deferred("protected_checkpoint")
                paused = set(runtime["paused_sources"]) if runtime else set()
                if reference_ids and (source_paused("sportsgameodds", paused)
                                      or not self.enabled("sportsgameodds")):
                    return deferred("sgo_source_paused")
                accepted = {
                    key: value
                    for key, value in observations.items()
                    if self.enabled(value["venue"]) and not source_paused(value["venue"], paused)
                    and self._stream_valid(value)
                }
                if observations and not accepted:
                    return deferred("native_source_paused")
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
                write_started = monotonic()
                prune = not reference_ids and (
                    self.last_pruned is None or at - self.last_pruned >= timedelta(minutes=1)
                )
                if reference_ids:
                    paused_venues = {venue for venue in BOOKS_PER_TURN
                                     if not self.enabled(venue) or source_paused(venue, paused)}
                    accepted = sgo_work.observations(
                        db, reference_ids, at=at, paused=paused_venues,
                    )
                    result = publish(db, accepted, at=at, reference_only=True, timing=timing)
                    sgo_work.acknowledge(db, result.get("references", {}),
                                         selected_at=timing["selected_at"] if timing else at)
                else:
                    result = publish(db, accepted, at=at, prune=prune)
                if timing is not None:
                    timing["commit_started_at"] = self.now().isoformat()
            if timing is not None:
                timing.update(
                    writer_as_of=at.isoformat(),
                    commit_observed_by=self.now().isoformat(),
                    lock_and_guard_ms=round((write_started - lock_started) * 1000, 3),
                    publication_and_commit_ms=round((monotonic() - write_started) * 1000, 3),
                    published_rows=result.get("published", 0),
                )
            if prune:
                self.last_pruned = at
            return result

    async def save(self, observations, *, timing=None, wait_for_sgo_turn=True):
        for book in observations.values():
            self._note_feed_responses(book["venue"], book.get("receipts") or ())

        from .bulk_checkpoint import owned_thread

        values = list(observations.items())
        monitor_idle = self.monitor_admission_idle()
        for start in range(0, len(values) or 1, WRITE_BATCH):
            batch = dict(values[start : start + WRITE_BATCH])
            while True:
                if not self.enabled() or self.protected():
                    if timing is not None:
                        timing["disposition"] = "stopped_or_protected"
                    return False
                if monitor_idle is not None and not monitor_idle.is_set():
                    if wait_for_sgo_turn:
                        await owned_thread(monitor_idle.wait, .25)
                        continue
                    result = dict(state="deferred", reason=SGO_MONITOR_ADMISSION_PENDING)
                else:
                    result = await owned_thread(
                        self.write, batch, **({"timing": timing} if timing is not None else {})
                    )
                reason = result.get('reason')
                if not wait_for_sgo_turn:
                    break
                if reason == SGO_MATERIAL_PUBLICATION_PENDING:
                    await owned_thread(self.owner.service.sink.sgo_material_turn_claimed.wait, .25)
                    continue
                if reason != SGO_MONITOR_ADMISSION_PENDING:
                    break
            self.references.update(result.pop("references", {}))
            self.priced_expiries.update(result.pop("priced_expiries", {}))
            # The writer has exited its transaction. A partial admission can
            # commit rows before reporting that the remaining work deferred.
            if result.get("published", 0):
                self.progress["last_publication"] = self.now().isoformat()
            if result.get("state") == "deferred":
                if timing is not None:
                    timing["disposition"] = result.get("reason")
                self.progress.update(result)
                return False
        self.progress.update(state="ready", reason=None)
        return True

    def _note_feed_time(self, venue, field, observed):
        activity = self.progress["feed_activity"].setdefault(venue, {})
        if field not in activity or stamp(activity[field]) < stamp(observed):
            activity[field] = stamp(observed).isoformat()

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
        from app.storage.native_trading import PUBLICATION_LOCK

        with self.connector() as db:
            # A frame already entering the writer commits ahead of this read.
            # Later submissions from a lost subscription are fenced in write().
            if not db.execute("SELECT pg_try_advisory_lock_shared(%s) acquired", (PUBLICATION_LOCK,)).fetchone()["acquired"]:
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
            if pending:
                self._note_feed_time("polymarket_us", "last_stream_gap_at", max(pending.values()))
            if not self.enabled() or self.protected():
                await asyncio.sleep(1)
                continue
            rows = await asyncio.to_thread(self._stream_gap_rows, pending, startup=startup,
                                            runtime_id=stream.runtime_id)
            if rows is None or (rows and not await self.save(rows)):
                await asyncio.sleep(1)
                continue
            startup = False
            stream.pending_gaps.difference_update(pending)
            for subscription in pending:
                stream.gaps.pop(subscription, None)

    async def discovery(self, novig, native):
        leagues = aggregate_scope(self.owner.service.config)
        families = set(native_markets(self.owner.service.config))
        # Two-hour windows bound the larger college slate. The first window
        # is revisited before remote windows; native inventory never depends
        # on a represented trading quote in the aggregate feed.
        index = 0
        while True:
            at = self.now()
            if not self.enabled() or self.protected():
                await asyncio.sleep(1)
                continue
            windows = [(league, block) for block in range(13) for league in leagues]
            pool = [key for key in windows if (key[1] == 0) == (index % 2 == 0)]
            scope = min(
                pool,
                key=lambda k: (
                    self.discovered.get(k, at - timedelta(days=1)),
                    k[1],
                    k[0],
                ),
            )
            league, block = scope
            anchor = at.replace(minute=0, second=0, microsecond=0)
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

            async def find(venue):
                if not self.enabled(venue):
                    return {}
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
                )

            for venue, found in zip(
                ("novig", "kalshi", "polymarket_us", "prophetx"),
                await asyncio.gather(
                    *(
                        find(venue)
                        for venue in ("novig", "kalshi", "polymarket_us", "prophetx")
                    ),
                    return_exceptions=True,
                ),
                strict=True,
            ):
                if isinstance(found, Exception):
                    from app.diagnostics import failure

                    failure(__name__, "native_discovery_" + venue, found)
                    continue
                found = {
                    cid: b
                    for cid, b in found.items()
                    if b["contract"]["family"] in families
                }
                for cid, binding in found.items():
                    if cid in self.bindings or len(self.bindings) < MAX_BINDINGS:
                        self.bindings[cid] = binding
                # Novig's catalog itself is an official top-of-book receipt.
                if found:
                    await self.save(found)
            self.bindings = {
                cid: b
                for cid, b in self.bindings.items()
                if b.get("_record")
                and self.now()
                < stamp(b["_record"]["event"]["scheduled_start"])
                <= self.now() + timedelta(hours=24)
            }
            self.references = {
                cid: value
                for cid, value in self.references.items()
                if cid in self.bindings
            }
            renewal_floor = self.now() - COLD_BOOK_INTERVAL
            self.priced_expiries = {
                cid: value
                for cid, value in self.priced_expiries.items()
                if cid in self.bindings and value and value > renewal_floor
            }
            index += 1
            self.progress.update(
                discovery_cycles=index,
                inventory=len(self.bindings),
                last_scope=[league, block],
                public_requests=dict(native.requests),
            )
            await asyncio.sleep(1)

    def _book_plan(self, venue_filter):
        at = self.now()
        by_venue = defaultdict(dict)
        for cid, binding in self.bindings.items():
            if binding["venue"] != venue_filter:
                continue
            if binding.get("reason"):
                continue
            venue = binding["venue"]
            key = venue, binding["event_id"], binding["market_id"]
            by_venue[venue].setdefault(key, {})[cid] = binding
        self.attempted = {
            key: value
            for key, value in self.attempted.items()
            if key[0] != venue_filter or key in by_venue[venue_filter]
        }

        def rank(item):
            key, bindings = item
            starts = min(
                stamp(b["_record"]["event"]["scheduled_start"])
                for b in bindings.values()
            )
            due = self.attempted.get(key, at - timedelta(days=1))
            exact_ref = any(
                self.references.get(cid) and self.references[cid] > at
                for cid in bindings
            )
            near = starts <= at + timedelta(hours=2)
            hot = exact_ref and near
            due += timedelta(seconds=3) if hot else COLD_BOOK_INTERVAL
            return due, starts, key, hot, near, bindings

        result, stream_pmus = {}, {}
        for venue, groups in by_venue.items():
            ranked = [rank(item) for item in groups.items()]
            limit = BOOKS_PER_TURN[venue]
            share = max(1, limit // 4)
            oldest = at - COLD_BOOK_INTERVAL
            deadline = at + native_dashboard_refresh_lead(venue)
            last_attempt = at - timedelta(seconds=TURN_PAUSE_SECONDS)
            renewal = []
            for row in ranked:
                _, starts, key, _, near, sides = row
                expiries = (self.priced_expiries.get(cid) for cid in sides)
                expiry = max((value for value in expiries if value), default=None)
                if (
                    at < starts
                    and expiry
                    and oldest < expiry <= deadline
                    and self.attempted.get(key, oldest) <= last_attempt
                ):
                    renewal.append((expiry <= at, not near, expiry, row))
            # Keep a share of the existing turn for previously priced books
            # nearing expiry, even if the sportsbook reference is missing.
            renewals = [row for _, _, _, row in sorted(renewal)[:share]]
            renewing = {row[2] for row in renewals}
            due = sorted(row for row in ranked if row[0] <= at < row[1] and row[2] not in renewing)
            hot = [row for row in due if row[3]]
            near = [row for row in due if row[4] and not row[3]]
            distant = [row for row in due if not row[4]]
            limit -= len(renewals)
            distant_reserve = min(len(distant), share - sum(not row[4] for row in renewals))
            near_reserve = min(len(near), share - sum(row[4] and not row[3] for row in renewals))
            hot_count = min(len(hot), limit - near_reserve - distant_reserve)
            near_count = min(len(near), limit - hot_count - distant_reserve)
            selected = (
                renewals + _choose_books(hot, hot_count) + _choose_books(near, near_count)
                + _choose_books(distant, limit - hot_count - near_count)
            )
            for _, _, key, _, _, bindings in selected:
                self.attempted[key] = at
                result.update(bindings)
            if venue == "polymarket_us":
                stream_pmus = pmus_subscriptions({cid: b for sides in groups.values() for cid, b in sides.items()},
                    at=at, references=self.references)
        return result, stream_pmus

    def _identity_scope(self, venue, attempted):
        at = self.now()
        scopes = {}
        for cid, binding in self.bindings.items():
            if binding["venue"] != venue:
                continue
            event = binding["_record"]["event"]
            start = stamp(event["scheduled_start"])
            key = event["competition"], start
            if not at < start <= at + timedelta(hours=2):
                continue
            deadline = binding.get("terms_valid_until")
            if deadline and stamp(deadline) > at + IDENTITY_RECHECK_LEAD:
                continue
            if key in attempted and at - attempted[key] < IDENTITY_RETRY_WAIT:
                continue
            exact = bool(self.references.get(cid) and self.references[cid] > at)
            priced_until = self.priced_expiries.get(cid)
            priced = bool(venue == "kalshi" and priced_until and priced_until > at - COLD_BOOK_INTERVAL)
            expires = stamp(deadline) if priced and deadline else at
            # Preserve an in-window priced book before refreshing an
            # unpriced identity. This only reorders already-due scopes.
            priority = (not priced, not exact, priced and expires <= at, expires)
            scopes[key] = min(priority, scopes.get(key, priority))
        near = min(
            scopes,
            key=lambda key: (
                scopes[key],
                attempted.get(key, at - timedelta(days=1)),
                key[1],
            ),
            default=None,
        )
        if near is not None or venue != "polymarket_us" or self.stream is None:
            return near
        return pmus_distant_scope(self.bindings.values(), at=at, subscribed=self.stream.wanted,
            attempted=attempted, lead=IDENTITY_RECHECK_LEAD)

    async def refresh_identity(self, _, native, venue):
        """Renew identity for known priority occurrences independently of depth."""
        attempted = {}
        while True:
            if not self.enabled(venue) or self.protected():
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
            window = start, start + timedelta(milliseconds=1)
            products = await asyncio.to_thread(self.products)
            if not self.enabled(venue) or self.protected():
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
            if self.enabled(venue) and not self.protected():
                for cid, binding in found.items():
                    if cid in self.bindings and binding.get("terms_valid_until"):
                        current = self.bindings[cid].get("terms_valid_until")
                        if not current or stamp(binding["terms_valid_until"]) > stamp(
                            current
                        ):
                            self.bindings[cid] = binding
            await asyncio.sleep(1)

    def synchronized(self, bindings, cutoff, *, dashboard_confirmation=False):
        from .native_experiment_depth import synchronized_native

        with self.connector() as db:
            return synchronized_native(db, bindings, at=self.now(), cutoff=cutoff,
                                       dashboard_confirmation=dashboard_confirmation)

    async def read_exchanges(self, native, stream, plan, stream_pmus, cutoff):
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
        if stream is not None:
            for cid, book in (await stream.read(stream_pmus, cutoff, new_only=True, acknowledge=False)).items():
                results[cid] = adopt(results.get(cid), book, dashboard=True)
        pending = {cid: b for cid, b in bindings.items() if cid not in results
                   and (stream is None or cid not in stream_pmus or not stream.covers(b))}
        if pending:
            results.update(await native.read_native(pending, cutoff, batch=True, dashboard=True))
        return results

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

    async def read_novig(self, novig, plan, cutoff):
        if not plan:
            return False
        # At most one urgent batch per planned market and one catalog
        # remainder per event fit in the turn, plus the end marker.
        batches = asyncio.PriorityQueue(maxsize=2 * BOOKS_PER_TURN["novig"] + 1)
        orders = count()

        async def publish_batches():
            while True:
                priority, order, pending, remaining, timing, enqueued = await batches.get()
                if pending is None:
                    return
                chunk = dict(islice(pending, WRITE_BATCH))
                if timing is None:
                    accepted = await self.save(chunk)
                else:
                    started = monotonic()
                    timing["ordered_queue_ms"] = round((started - enqueued) * 1000, 3)
                    accepted = await self.save(chunk, timing=timing)
                    timing.update(accepted=accepted, writer_total_ms=round((monotonic() - started) * 1000, 3))
                    self.progress["novig_detail_publications"] = [
                        *self.progress.get("novig_detail_publications", ())[-11:], timing
                    ]
                if accepted and remaining > len(chunk):
                    # A catalog keeps its turn order and can only be passed
                    # by the finite urgent work from this same collection turn.
                    batches.put_nowait((priority, order, pending, remaining - len(chunk), timing, enqueued))

        queued = False
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(publish_batches())
            async for urgent, batch, timing in self._novig_batches(novig, plan, cutoff):
                await batches.put((0 if urgent else 1, next(orders), iter(batch.items()),
                                   len(batch), timing, monotonic()))
                queued = True
            await batches.put((2, next(orders), None, 0, None, None))
        return queued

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

        grouped = defaultdict(set)
        for b in plan.values():
            if b["venue"] == "novig":
                grouped[b["event_id"]].add(b["market_id"])
        for eid, wanted in grouped.items():
            if self.protected() or not self.enabled("novig") or self.now() >= cutoff:
                break
            (event, proof, reason), inventory = await asyncio.gather(
                novig.read_event_metadata(eid, cutoff, lifecycle=True),
                novig.read_event(eid, cutoff, moneyline=True),
            )
            if (
                reason == "native_market_withdrawn"
                or event
                and event["status"] != "OPEN_PREGAME"
            ):
                withdrawn = revoke(
                    proof,
                    reason or "native_market_halted",
                    {
                        cid: b
                        for cid, b in self.bindings.items()
                        if b["venue"] == "novig" and b["event_id"] == eid
                    },
                )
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
            for mid in sorted(wanted):
                if (
                    self.protected()
                    or not self.enabled("novig")
                    or self.now() >= cutoff
                ):
                    break
                sides = {cid: b for cid, b in refreshed.items() if b["market_id"] == mid}
                if not sides:
                    from app.comparison.native_observation import WITHDRAWALS

                    known = {cid: b for cid, b in plan.items() if b["event_id"] == eid
                             and b["market_id"] == mid}
                    if not reason and not inventory.reason:
                        _, witness, unavailable = await novig.read_market_metadata(eid, mid, cutoff)
                    else:
                        witness, unavailable = None, None
                    if unavailable in WITHDRAWALS and witness:
                        withdrawn = revoke(
                            witness, unavailable, known,
                        )
                        if withdrawn:
                            yield True, withdrawn, None
                        continue
                    # Exact book data can still qualify against the prior
                    # accepted identity when a catalog page is omitted or fails.
                    sides = known
                if not sides:
                    continue
                detail = await novig.read_book(mid, cutoff)
                validation_started = monotonic()
                if detail.receipt:
                    self._note_feed_responses("novig", (detail.receipt,))
                ready = {}
                for cid, base in sides.items():
                    book = book_depth(
                        base["_binding"], detail, self.now(), catalog=base, dashboard=True
                    )
                    if not book.get("reason"):
                        ready[cid] = dict(book, _record=base["_record"])
                        pending.pop(cid, None)
                if ready:
                    yield True, ready, dict(
                        event_id=eid, market_id=mid, offer_ids=sorted(ready),
                        receipt_sha256=detail.receipt["sha256"],
                        receipt_at=detail.receipt["received_at"],
                        validation_ms=round((monotonic() - validation_started) * 1000, 3),
                    )
            if pending:
                yield False, pending, None

    async def books(self, novig, native, venue, stream=None):
        while True:
            if not self.enabled(venue):
                if stream is not None:
                    await stream.close()
                await asyncio.sleep(1)
                continue
            if self.protected():
                await asyncio.sleep(1)
                continue
            plan, stream_pmus = self._book_plan(venue)
            cutoff = self.now() + timedelta(seconds=READ_SECONDS)
            if venue == "novig":
                results = {}
                queued = await self.read_novig(novig, plan, cutoff)
                if not queued and (
                    self.last_pruned is None
                    or self.now() - self.last_pruned >= timedelta(minutes=1)
                ):
                    await self.save({})
            elif venue == "prophetx":
                results = await self.read_prophetx(plan, cutoff)
            else:
                results = await self.read_exchanges(
                    native, stream, plan, stream_pmus, cutoff
                )
            if results and await self.save(results) and stream is not None:
                stream.acknowledge(results)
            await asyncio.sleep(TURN_PAUSE_SECONDS)

    def reference_changes(self, previous):
        """Retain the startup and fee-mode sweep outside exact SGO delivery."""
        from app.comparison.fee_mode import read as read_fee_mode
        from app.storage.native_trading import BOOK_OBSERVED

        with self.connector() as db, db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            revision = read_fee_mode(db)["revision"]
            if previous == revision:
                return revision, {}
            at = self.now()
            rows = db.execute(
                f"""SELECT o.id,o.venue,o.book,o.record FROM public.native_trading_offer o
                WHERE o.active AND o.starts_at>%s AND o.starts_at<=%s AND {BOOK_OBSERVED}
                ORDER BY o.reference_valid_until IS NULL,
                    o.line_role IS DISTINCT FROM 'main',o.starts_at,o.id""",
                (at, at + timedelta(hours=24)),
            ).fetchall()
            return revision, {
                row["id"]: dict(row["book"], _record=row["record"]) for row in rows
                if not source_paused(row["venue"], self.owner.service.paused_sources)
            }

    def sgo_reference_work(self):
        from app.storage import native_trading_sgo_work as sgo_work

        at = self.now()
        paused = [venue for venue in BOOKS_PER_TURN if not self.enabled(venue)]
        with self.connector() as db:
            batch = sgo_work.select(db, at=at, paused=paused, limit=SGO_REFERENCE_BATCH)
            pending = sgo_work.pending(db, at=at)
        material = [row for row in batch if row["material"]]
        return material or batch[:WRITE_BATCH], pending

    async def listen_sgo_references(self, *_):
        from app.storage.native_trading_sgo_work import CHANNEL
        from .bulk_checkpoint import owned_thread

        with self.connector() as db:
            db.execute(f"LISTEN {CHANNEL}")
            self.reference_wake.set()
            while True:
                # Keep this dedicated connection owned through cancellation.
                if await owned_thread(lambda: next(db.notifies(timeout=0.5, stop_after=1), None)):
                    self.reference_wake.set()

    async def references_loop(self, *_):
        previous = None
        while True:
            self.reference_wake.clear()
            if self.enabled():
                previous = await self.revalue_references(previous)
            progress = self.progress.get("reference_publication", {})
            if progress.get("state") == "pending":
                delay = 0.35 if progress.get("pending_heads") else TURN_PAUSE_SECONDS
            elif progress.get("state") == "deferred":
                delay = 1 if progress.get("reason") in ("protected_checkpoint", "sgo_source_paused",
                                                         "native_source_paused") else 0.35
            else:
                delay = 2
            try:
                await asyncio.wait_for(self.reference_wake.wait(), timeout=delay)
            except TimeoutError:
                pass

    async def revalue_references(self, previous):
        from .bulk_checkpoint import owned_thread

        selection_started = self.now()
        batch, pending = await asyncio.to_thread(self.sgo_reference_work)
        progress = self.progress.setdefault("reference_publication", {})
        oldest = pending["oldest"]
        progress.update(pending_heads=pending["n"], oldest_pending_at=oldest.isoformat() if oldest else None,
                        oldest_pending_ms=max(0, round((self.now() - oldest).total_seconds() * 1000))
                        if oldest else None)
        if self.protected():
            progress.update(state="deferred", reason="protected_checkpoint")
            return previous
        if batch and self.enabled("sportsgameodds"):
            selected = [row["offer_id"] for row in batch]
            material = any(row["material"] for row in batch)
            timing = dict(selection_started_at=selection_started.isoformat(),
                          selected_at=self.now().isoformat(), selected_offers=selected,
                          material=material, pending_heads=pending["n"],
                          selection_lanes=dict(Counter(row.get("lane", "remainder") for row in batch)))
            result = await owned_thread(self.write, {}, timing=timing, reference_ids=selected,
                                        material=material)
            self.references.update(result.pop("references", {}))
            self.priced_expiries.update(result.pop("priced_expiries", {}))
            if result.get("published"):
                self.progress["last_publication"] = timing["commit_observed_by"]
            reason = result.get("reason")
            if reason:
                timing["disposition"] = reason
                self.progress.update(result)
                deferrals = progress.setdefault("writer_deferrals", {})
                deferrals[reason] = deferrals.get(reason, 0) + 1
            progress.update(state="deferred" if reason else "pending", reason=reason, last_attempt=timing)
            attempts = progress.get("recent_attempts", [])
            progress["recent_attempts"] = (attempts + [timing])[-12:]
            if "commit_observed_by" in timing:
                progress["last_completed_batch_at"] = timing["commit_observed_by"]
            return previous
        if pending["n"]:
            reason = "native_source_paused" if self.enabled("sportsgameodds") else "sgo_source_paused"
            progress.update(state="deferred", reason=reason)
        cursor, books = await asyncio.to_thread(self.reference_changes, previous)
        if books:
            self.reference_pending = books
        batch = {}
        for cid, book in tuple(islice(self.reference_pending.items(), WRITE_BATCH)):
            if self.enabled(book["venue"]) and stamp(book["_record"]["event"]["scheduled_start"]) > self.now():
                batch[cid] = book
            else:
                self.reference_pending.pop(cid)
        # This loop also owns exact SGO publication. Keep the sweep batch
        # pending when it yields so the next turn can select material work.
        if batch and not await self.save(batch, wait_for_sgo_turn=False):
            progress.update(state="deferred", reason=self.progress.get("reason"))
            return cursor
        for cid in batch:
            self.reference_pending.pop(cid)
        if not pending["n"]:
            progress.update(state="pending" if self.reference_pending else "ready", reason=None)
        return cursor

    async def run(self, novig, native):
        from .native_trading_prophetx import MarketData, credentials
        from .native_trading_pmus_stream import DashboardMarketStream

        self.stream = stream = DashboardMarketStream(
            now=self.now,
            allowed=lambda: self.enabled("polymarket_us"),
            may_subscribe=lambda: not self.protected(),
        )

        async def supervise(name, work, *args):
            while True:
                try:
                    await work(novig, native, *args)
                except Exception as error:
                    from app.diagnostics import failure

                    failure(__name__, name, error)
                    self.progress.update(state="degraded", reason=type(error).__name__)
                else:
                    self.progress.update(state="degraded", reason=name + "_exited")
                await asyncio.sleep(5)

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
                tasks.create_task(supervise("native_sgo_wake", self.listen_sgo_references))
                tasks.create_task(supervise("native_references", self.references_loop))
        finally:
            try:
                await stream.close()
            finally:
                self.stream = None
                if self.prophetx is not None:
                    client, self.prophetx = self.prophetx, None
                    await client.close()
