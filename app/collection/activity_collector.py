"""Guarded twice-hourly discovery; the experiment owns game checkpoints."""

import asyncio
from datetime import timedelta

from psycopg.errors import LockNotAvailable, QueryCanceled

from app.diagnostics import failure
from app.storage.store import connect, stamp
from . import activity_mode
from .bulk_checkpoint import owned_thread
from .current_policy import aggregate_scope
from .sportsgameodds_adapter import Traversal
from .sportsgameodds_collector import DailyObjectPacing, RejectedCursor


class ActivityBudgetDelayed(RuntimeError):
    def __init__(self, reason, retry_at):
        super().__init__(reason)
        self.retry_at = retry_at


def bounded_failure_reason(error):
    reason = str(error)
    if isinstance(error, ValueError) and reason in {
        "research_retention_capacity",
        "research_sql_runway",
        "ordinary_page_storage_already_reserved",
        "ordinary_page_storage_reservation_expired",
        "returned_event_outside_collection_window",
    }:
        return reason
    return type(error).__name__


def budget_admit(ledger, window_id, requested, at):
    """Read exposure, never alter or release a reservation/hold to fit a mode."""
    if ledger is None or window_id is None:
        return
    for seconds, ceiling in (
        (900, activity_mode.OBJECTS_PER_15_MINUTES),
        (86400, activity_mode.OBJECTS_PER_DAY),
    ):
        used = ledger.rolling_objects(window_id, since=at - timedelta(seconds=seconds))
        if used + requested > ceiling:
            expirations = ledger.rolling_expirations(window_id, now=at)
            deadlines = [
                when - timedelta(days=1) + timedelta(seconds=seconds)
                for when, _ in expirations
                if when - timedelta(days=1) + timedelta(seconds=seconds) > at
            ]
            raise ActivityBudgetDelayed(
                "operational_object_budget",
                min(deadlines, default=at + timedelta(seconds=60)),
            )


def admit_dispatch(worker, status, objects, *, extra_objects=0, extra_requests=0):
    if status.get("retention", {}).get("staged_bytes", 0) >= 32 * 1024 * 1024:
        raise ActivityBudgetDelayed("archive_backlog", worker.now() + timedelta(seconds=30))
    budget_admit(worker.ledger, worker.window_id, objects + extra_objects
                 + max(0, getattr(worker, "experiment_reserved_objects", 0)), worker.now())
    reserved_requests = extra_requests + max(0, getattr(worker, "experiment_reserved_requests", 0))
    if reserved_requests and worker.ledger is not None and worker.window_id is not None:
        rate = worker.ledger.request_capacity(worker.window_id, now=worker.now())
        if rate['available'] <= reserved_requests:
            raise ActivityBudgetDelayed('experiment_checkpoint_rate_headroom',
                                        max(worker.now()+timedelta(seconds=1), rate['next_at']))


class ModeStore:
    def __init__(self, connector=connect):
        self.connector = connector

    def status(self, at):
        with self.connector() as db, db.transaction():
            activity_mode.expire(db, at=at)
            return activity_mode.read_status(db, at=at)

    def begin(self, kind, status, at):
        with self.connector() as db:
            return activity_mode.begin_run(db, kind, status, at=at)

    def update(self, run, **values):
        with self.connector() as db:
            activity_mode.update_run(db, run, **values)


class ActivityCollector:
    """Page through league discovery without paid saved-game refresh loops."""

    def __init__(self, worker, *, store=None, refresh_references=None):
        self.worker = worker
        self.store = store or ModeStore()
        self.refresh_references = refresh_references
        self.monitor = None
        self.monitor_due = None
        self.last_monitor_slot = None
        self.retry_at = None
        self.initialized = False
        self.previous_settings = None

    async def status(self):
        return await owned_thread(self.store.status, self.worker.now())

    async def save(self, job, *, state="running", reason=None):
        progress = dict(
            league_index=job.get("league_index", 0),
            cursor=job.get("traversal").next_cursor if job.get("traversal") else None,
            remaining_events=job.get("remaining", []),
        )
        if job["run"].get("monitor_slot_at"):
            progress["monitor_slot_at"] = job["run"]["monitor_slot_at"]
        await owned_thread(
            self.store.update,
            job["run"],
            state=state,
            reason=reason,
            event_count=len(job["seen"]),
            progress=progress,
            at=self.worker.now(),
        )

    async def new_job(self, kind, status):
        run = await owned_thread(self.store.begin, kind, status, self.worker.now())
        if kind == "monitor":
            run.setdefault(
                "monitor_slot_at",
                activity_mode.monitor_schedule(
                    status["settings"], at=self.worker.now()
                )["current_slot_at"],
            )
            self.last_monitor_slot = stamp(run["monitor_slot_at"])
        return dict(
            run=run,
            seen=set(),
            league_index=0,
            traversal=None,
            leagues=aggregate_scope(self.worker.service.config),
        )

    async def dispatch(self, job, params, status):
        worker = self.worker
        admit_dispatch(worker, status, params["limit"])
        previous = getattr(worker, "collection_run", None)
        worker.collection_run = job["run"]
        worker.activity_status = status
        try:
            page = await worker._fetch(params)
        finally:
            worker.collection_run = previous
        start = stamp(job["run"]["scope_start_at"])
        end = stamp(job["run"]["scope_end_at"]) if job["run"]["scope_end_at"] else None
        if any(
            stamp(event["starts_at"]) < start
            or (end and stamp(event["starts_at"]) > end)
            for event in page.events
        ):
            raise ValueError("returned_event_outside_collection_window")
        job["seen"].update(event["event_id"] for event in page.events)
        return page

    async def monitor_turn(self, status):
        job = self.monitor
        worker = self.worker
        if job["league_index"] >= len(job["leagues"]):
            await self.save(job, state="complete")
            self.monitor = None
            return
        league = job["leagues"][job["league_index"]]
        if job["traversal"] is None:
            job["traversal"] = Traversal(max_pages=worker.max_discovery_pages)
        walk = job["traversal"]
        params = worker.params(
            league=league,
            starts_after=job["run"]["scope_start_at"],
            cursor=walk.next_cursor,
        )
        params.update(started=False, live=False)
        if job["run"]["scope_end_at"]:
            params["startsBefore"] = job["run"]["scope_end_at"]
        page = await self.dispatch(job, params, status)
        walk.add(walk.next_cursor, page)
        # Traversal keeps identities and bounded metadata, not large page bodies.
        walk.pages[-1] = None
        if walk.complete:
            job["league_index"] += 1
            job["traversal"] = None
        if job["league_index"] >= len(job["leagues"]):
            await self.save(job, state="complete")
            self.monitor = None
        else:
            await self.save(job)

    async def tick(self):
        status = await self.status()
        at = self.worker.now()
        if not self.initialized:
            # A former process's partial captures remain inspectable. Starting a
            # new run does not pretend its missing pages were ever observed.
            for prior in status.get("runs", {}).values():
                if prior["state"] in ("running", "budget_delayed"):
                    await owned_thread(
                        self.store.update,
                        prior,
                        state="partial",
                        reason=("discovery_checkpoint_policy" if prior["kind"] == "live"
                                else "runtime_restarted"),
                        event_count=prior["event_count"],
                        at=at,
                    )
            self.initialized = True
            latest = status.get("runs", {}).get("monitor", {}).get("monitor_slot_at")
            initial = activity_mode.monitor_schedule(
                status["settings"], at=at, last_slot=latest
            )
            self.last_monitor_slot = stamp(latest) if latest else None
            if not initial["due"]:
                slot = stamp(initial["current_slot_at"])
                self.last_monitor_slot = (
                    max(self.last_monitor_slot, slot)
                    if self.last_monitor_slot
                    else slot
                )
            self.monitor_due = stamp(initial["next_monitor_at"])
        if (self.previous_settings is not None
                and self.previous_settings["monitor_horizon_seconds"]
                != status["settings"]["monitor_horizon_seconds"]):
            if self.monitor:
                await self.save(self.monitor, state="partial", reason="settings_changed")
                self.monitor = None
        self.previous_settings = dict(status["settings"])
        self.worker.metrics["activity_mode"] = status
        if self.retry_at and at < self.retry_at:
            return
        if self.worker.controls()["stopped"] or self.worker.controls()["source_paused"]:
            return
        settings = status["settings"]
        schedule = activity_mode.monitor_schedule(
            settings, at=at, last_slot=self.last_monitor_slot, catch_up=True
        )
        self.monitor_due = stamp(schedule["next_monitor_at"])
        if self.monitor is None and schedule["due"]:
            self.monitor = await self.new_job("monitor", status)
            self.monitor_due = stamp(
                activity_mode.monitor_schedule(
                    settings, at=at, last_slot=self.last_monitor_slot
                )["next_monitor_at"]
            )
        job = self.monitor
        if self.refresh_references is not None and await self.refresh_references(status):
            return
        if job is not None:
            try:
                await self.monitor_turn(status)
            except (ActivityBudgetDelayed, DailyObjectPacing) as exc:
                self.retry_at = max(at + timedelta(seconds=1), exc.retry_at)
                await self.save(job, state="budget_delayed", reason=str(exc))
                self.worker.metrics["activity_budget"] = dict(
                    activity_mode.operating_budget(),
                    retry_at=self.retry_at.isoformat(),
                    reason=str(exc),
                    account_guards="also_required",
                )
                return
            except RuntimeError as exc:
                waits = (
                    "rate",
                    "object allowance",
                    "account usage",
                    "account reset",
                    "reservation",
                )
                if any(word in str(exc) for word in waits):
                    self.retry_at = at + timedelta(seconds=60)
                    await self.save(
                        job, state="budget_delayed", reason="account_or_rate_guard"
                    )
                    return
                await self.save(job, state="partial", reason=type(exc).__name__)
                self.monitor = None
                self.retry_at = at + timedelta(seconds=60)
                return
            except (LockNotAvailable, QueryCanceled) as exc:
                # Admission may have succeeded already. Preserve the partial
                # run and its receipts without replaying the current page.
                failure(__name__, "ordinary_monitor_storage_interrupted", exc)
                await self.save(job, state="partial", reason="ordinary_storage_busy")
                self.monitor = None
                return
            except (ValueError, RejectedCursor) as exc:
                await self.save(job, state="partial", reason=bounded_failure_reason(exc))
                self.monitor = None
                self.retry_at = at + timedelta(seconds=60)
                return
        self.retry_at = None
        if self.monitor is None:
            # Initialization has completed even when the next configured slot
            # is in the future. A waiting source is not a connecting source;
            # this diagnostic never renews a receipt or changes owner intent.
            self.worker.phase = 'waiting_for_cycle'
            self.worker.metrics['next_refresh_at'] = self.monitor_due.isoformat()

    async def run(self):
        try:
            while (
                not self.worker.controls()["stopped"]
                and not self.worker.controls()["source_paused"]
            ):
                if (
                    self.worker.ledger is not None
                    and self.worker.now()
                    >= self.worker.ledger.status(self.worker.window_id)["reset_at"]
                ):
                    await self.worker.initialize()
                await self.tick()
                await asyncio.sleep(1)
        finally:
            if self.monitor:
                await self.save(
                    self.monitor, state="partial", reason="source_stopped_or_paused"
                )
