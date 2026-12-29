"""Guarded twice-hourly discovery; the experiment owns game checkpoints."""

import asyncio
from collections import Counter
from datetime import timedelta
from math import ceil

from psycopg.errors import LockNotAvailable, QueryCanceled

from app.diagnostics import failure
from app.storage.store import connect, stamp
from . import activity_mode
from .bulk_checkpoint import owned_thread
from .current_policy import aggregate_scope
from .odds_http import BudgetStop
from .sportsgameodds_adapter import Traversal
from .sportsgameodds_collector import AccountAdmissionDelayed
from .sportsgameodds_schedule import operating_day_start, response_object_charge


class ActivityBudgetDelayed(RuntimeError):
    def __init__(self, reason, retry_at):
        super().__init__(reason)
        self.retry_at = retry_at


class OrdinaryStorageBusy(ActivityBudgetDelayed):
    """Ordinary intake could not acquire storage before provider dispatch."""

    def __init__(self, retry_at):
        super().__init__('ordinary_storage_busy', retry_at)


def bounded_failure_reason(error):
    reason = str(error)
    if isinstance(error, (ValueError, BudgetStop)) and reason in {
        "research_retention_capacity",
        "research_sql_runway",
        "ordinary_page_storage_already_reserved",
        "ordinary_page_storage_reservation_expired",
        "current_observation_disk_free_floor",
        "returned_event_outside_collection_window",
    }:
        return reason
    return type(error).__name__


def check_monitor_window(run, page):
    """Accept the full paid page only when every event belongs to the run."""
    start = stamp(run["scope_start_at"])
    end = stamp(run["scope_end_at"]) if run["scope_end_at"] else None
    for event in page.events:
        starts = stamp(event["starts_at"])
        if starts < start or (end is not None and starts > end):
            raise ValueError("returned_event_outside_collection_window")


def daily_shares(allowance):
    """Unspent discovery credits never belong to an independent reader."""
    discovery = allowance // 4
    return discovery, allowance - discovery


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


def admit_dispatch(worker, objects):
    budget_admit(worker.ledger, worker.window_id, objects, worker.now())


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
    """Start fresh discovery slots and working refreshes from the current slate."""

    def __init__(self, worker, *, store=None, refresh_references=None):
        self.worker = worker
        self.store = store or ModeStore()
        self.refresh_references = refresh_references
        self.monitor = None
        self.monitor_due = None
        self.discovery_turn = False
        self.last_monitor_slot = None
        self.last_full_discovery_slot = None
        self.next_discovery_league = None
        self.discovery_slices = Counter()
        self.planned_at = None
        self.poll_plan = None
        self.initialized = False
        self.previous_settings = None

    async def status(self):
        return await owned_thread(self.store.status, self.worker.now())

    async def save(self, job, *, state="running", reason=None):
        completed_slot = self.last_full_discovery_slot
        monitor_slot = job['run'].get('monitor_slot_at')
        if state == 'complete' and monitor_slot and not job['partial'] and job['leagues']:
            completed_slot = stamp(monitor_slot)
        progress = dict(
            league_index=job.get("league_index", 0),
            cursor=job.get("traversal").next_cursor if job.get("traversal") else None,
            remaining_events=job.get("remaining", []),
            next_discovery_league=self.next_discovery_league,
            discovery_slice_indices=dict(self.discovery_slices),
        )
        if job["run"].get("monitor_slot_at"):
            progress["monitor_slot_at"] = job["run"]["monitor_slot_at"]
        if completed_slot:
            progress['last_full_discovery_slot'] = completed_slot.isoformat()
        await owned_thread(
            self.store.update,
            job["run"],
            state=state,
            reason=reason,
            event_count=len(job["seen"]),
            progress=progress,
            at=self.worker.now(),
        )
        self.last_full_discovery_slot = completed_slot

    async def new_job(self, kind, status):
        at = self.worker.now()
        status = dict(status, next_discovery_league=self.next_discovery_league,
                      discovery_slice_indices=dict(self.discovery_slices),
                      last_full_discovery_slot=self.last_full_discovery_slot.isoformat()
                      if self.last_full_discovery_slot else None)
        run = await owned_thread(self.store.begin, kind, status, at)
        leagues = list(aggregate_scope(self.worker.service.config))
        plan = status.get('ordinary_poll_plan')
        horizon = status['settings']['monitor_horizon_seconds']
        scope = {key: run[key] for key in ('scope_start_at', 'scope_end_at')}
        partial = bool(plan and not plan['discovery_full_walk_fits'])
        next_league = None
        if kind == "monitor":
            run.setdefault(
                "monitor_slot_at",
                activity_mode.monitor_schedule(
                    status["settings"], at=self.worker.now()
                )["current_slot_at"],
            )
            self.last_monitor_slot = stamp(run["monitor_slot_at"])
            if self.next_discovery_league in leagues:
                offset = leagues.index(self.next_discovery_league)
                leagues = leagues[offset:] + leagues[:offset]
            if partial and leagues:
                league = leagues[0]
                next_league = leagues[1 % len(leagues)]
                leagues = [league]
                bands = ceil(plan['discovery_league_objects'][league] / plan['discovery_turn_objects'])
                if horizon and bands > 1:
                    bands = min(horizon, bands)
                    band = self.discovery_slices[league] % bands
                    self.discovery_slices[league] = (band+1) % bands
                    start = stamp(scope['scope_start_at'])
                    scope = dict(scope_start_at=(start + timedelta(seconds=horizon*band//bands)).isoformat(),
                                 scope_end_at=(start + timedelta(seconds=horizon*(band+1)//bands)).isoformat())
        limit = getattr(self.worker, 'page_limit', 2)
        return dict(
            run=run,
            seen=set(),
            league_index=0,
            traversal=None,
            leagues=leagues,
            page_limit=limit,
            remaining_objects=plan['discovery_turn_objects'] if plan else None,
            scope=scope,
            horizon=horizon,
            partial=partial,
            next_league=next_league,
            expires_at=stamp(activity_mode.monitor_schedule(status['settings'], at=at)['next_slot_at']),
        )

    async def end_monitor(self, reason):
        job = self.monitor
        if job is None:
            return
        pending = getattr(self.worker, 'pending_publication', None)
        if (pull_id := job.get('last_pull_id')) and (not pending or pending['pull_id'] != pull_id):
            await owned_thread(self.worker._finish_discovery, pull_id, job['traversal'], reason)
        await self.save(job, state='partial', reason=reason)
        self.monitor = None

    def record_skip(self, reason, at):
        counts = self.worker.metrics.setdefault('discovery_skipped_turns', {})
        counts[reason] = counts.get(reason, 0) + 1
        self.worker.metrics['last_discovery_skip'] = dict(at=at.isoformat(), reason=reason)

    def planning(self, status, at):
        snapshot = getattr(self.worker, 'ordinary_planning_snapshot', None)
        if snapshot is None or self.worker.ledger is None:
            return None
        if self.planned_at is not None and at-self.planned_at < timedelta(seconds=15):
            status['ordinary_poll_plan'] = self.poll_plan
            return self.poll_plan
        plan = snapshot(at)
        leagues = aggregate_scope(self.worker.service.config)
        horizon = status['settings']['monitor_horizon_seconds']
        events = Counter()
        for event in self.worker.events.values():
            if event['league'] not in leagues or not self.worker.event_in_scope(event, at):
                continue
            starts = stamp(event['starts_at'])
            if horizon is None or starts <= at + timedelta(seconds=horizon):
                events[event['league']] += 1
        prior_cost = self.worker.ledger.monitor_discovery_cost(horizon_seconds=horizon, now=at)
        league_objects = {league: max(1, events[league], prior_cost.get(league, 0)) for league in leagues}
        walk_objects = sum(league_objects.values())
        # Actual consumption and outstanding holds from every lane are
        # accounted for by the shared ledger before dispatch.
        discovery, working = daily_shares(plan['daily_allowance'])
        interval = status['settings']['monitor_interval_seconds']
        spent = self.worker.ledger.rolling_objects(self.worker.window_id, since=operating_day_start(at),
                                                 include_since=True, category='discovery')
        discovery_available = min(plan['available'], max(0, discovery-spent))
        full_walk_fits = walk_objects <= discovery_available
        pace = max(interval, ceil(86400 * walk_objects / max(1, discovery) / interval) * interval) if full_walk_fits else interval
        turn_objects = discovery_available if full_walk_fits else min(
            discovery_available, max(1, ceil(discovery * interval / 86400)))
        plan.update(observed_at=at.isoformat(), discovery_walk_objects=walk_objects, discovery_objects_per_day=discovery,
                    working_objects_per_day=working,
                    discovery_pace_seconds=pace, discovery_league_objects=league_objects,
                    discovery_day_exposure=spent, discovery_full_walk_fits=full_walk_fits,
                    discovery_turn_objects=turn_objects)
        self.worker.metrics['ordinary_poll_plan'] = plan
        status['ordinary_poll_plan'] = plan
        self.planned_at = at
        self.poll_plan = plan
        return plan

    async def dispatch(self, job, params, status):
        worker = self.worker
        admit_dispatch(worker, params["limit"])
        previous = getattr(worker, "collection_run", None)
        worker.collection_run = dict(job['run'], **job['scope'], turn_expires_at=job['expires_at'].isoformat())
        worker.activity_status = status
        try:
            page = await worker._fetch(params)
        finally:
            worker.collection_run = previous
            self.planned_at = None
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
        remaining = job['remaining_objects']
        if job["traversal"] is None:
            if remaining == 0:
                await self.end_monitor('discovery_slice_budget')
                return
            job["traversal"] = Traversal(max_pages=worker.max_discovery_pages)
            job['walk_limit'] = min(job['page_limit'], remaining) if remaining is not None else job['page_limit']
        if remaining is not None and remaining < job['walk_limit']:
            await self.end_monitor('discovery_slice_budget')
            return
        self.next_discovery_league = job['next_league'] or job['leagues'][(job['league_index'] + 1) % len(job['leagues'])]
        walk = job["traversal"]
        params = worker.params(
            league=league,
            starts_after=job['scope']['scope_start_at'],
            cursor=walk.next_cursor,
        )
        params['limit'] = min(params['limit'], job['walk_limit'])
        params.update(started=False, live=False)
        if job['scope']['scope_end_at']:
            params["startsBefore"] = job['scope']['scope_end_at']
        page = await self.dispatch(job, params, status)
        job['last_pull_id'] = page.pull_id
        walk.add(walk.next_cursor, page)
        # Traversal keeps identities and bounded metadata, not large page bodies.
        walk.pages[-1] = None
        charged = response_object_charge(len(page.events))
        walk.charged_objects += charged
        if remaining is not None:
            job['remaining_objects'] = max(0, remaining-charged)
        full_horizon = all(job['scope'][key] == job['run'][key] for key in job['scope'])
        worker.metrics.setdefault('discovery_complete', {})[league] = walk.complete and full_horizon
        if walk.complete:
            if page.pull_id:
                await owned_thread(worker._finish_discovery, page.pull_id, walk,
                                   'discovery_cursor_closed; moving_scope_omissions_uncertain')
            if full_horizon and worker.ledger is not None and hasattr(worker, 'ordinary_planning_snapshot'):
                worker.ledger.record_monitor_discovery(league, horizon_seconds=job['horizon'],
                                                       completed_at=worker.now(), objects=walk.charged_objects)
            job["league_index"] += 1
            job["traversal"] = None
            job.pop('last_pull_id')
        if job["league_index"] >= len(job["leagues"]):
            if job['partial']:
                await self.end_monitor('discovery_budget_slice')
            else:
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
            prior_monitor = status.get('runs', {}).get('monitor', {})
            latest = prior_monitor.get('monitor_slot_at')
            self.last_monitor_slot = stamp(latest) if latest else None
            if prior_monitor.get('scope_start_at'):
                start, end = prior_monitor['scope_start_at'], prior_monitor.get('scope_end_at')
                horizon = (stamp(end) - stamp(start)).total_seconds() if end else None
                if horizon == status['settings']['monitor_horizon_seconds']:
                    completed = prior_monitor.get('last_full_discovery_slot')
                    if not completed and prior_monitor.get('state') == 'complete':
                        completed = latest
                    self.last_full_discovery_slot = stamp(completed) if completed else None
                    stored_slices = prior_monitor.get('discovery_slice_indices')
                    if horizon and isinstance(stored_slices, dict):
                        self.discovery_slices.update({league: index for league, index in stored_slices.items()
                            if league in aggregate_scope(self.worker.service.config)
                            and type(index) is int and 0 <= index < horizon})
            self.next_discovery_league = prior_monitor.get('next_discovery_league')
        if (self.previous_settings is not None
                and self.previous_settings["monitor_horizon_seconds"]
                != status["settings"]["monitor_horizon_seconds"]):
            await self.end_monitor('settings_changed')
            self.last_full_discovery_slot = None
            self.discovery_slices.clear()
        if self.previous_settings != status['settings']:
            self.planned_at = None
        self.previous_settings = dict(status["settings"])
        self.worker.metrics["activity_mode"] = status
        if self.worker.controls()["stopped"] or self.worker.controls()["source_paused"]:
            return
        settings = status["settings"]
        schedule = activity_mode.monitor_schedule(settings, at=at, last_slot=self.last_monitor_slot)
        slot = stamp(schedule['current_slot_at'])
        self.monitor_due = stamp(schedule['next_slot_at'])
        self.worker.metrics['next_refresh_at'] = self.monitor_due.isoformat()
        if (recover := getattr(self.worker, 'recover_publication', None)) and await recover():
            return
        if self.monitor and at >= self.monitor['expires_at']:
            await self.end_monitor('discovery_turn_expired')
        if getattr(self.worker, 'availability_in_progress', False):
            # Do not cache zero headroom from the study's temporary hold or
            # consume a discovery slot. Reconsider both on the next tick.
            return
        plan = self.planning(status, at)
        if plan is not None and plan['reason'] in ('sgo_ordinary_account_planning_limit',
                                                   'sgo_ordinary_daily_planning_limit'):
            if await self.worker.observe_planning_account(at):
                self.planned_at = None
                plan = self.planning(status, self.worker.now())
        if plan is not None:
            await self.worker.publish_ordinary_plan_status(plan)
        if self.monitor is None and (self.last_monitor_slot is None or slot > self.last_monitor_slot):
            self.last_monitor_slot = slot
            if not schedule['due']:
                self.record_skip('discovery_turn_expired', at)
            elif plan is not None and not plan['available']:
                self.record_skip(plan['reason'] or 'sgo_ordinary_daily_planning_limit', at)
            elif plan is not None and not plan['discovery_turn_objects']:
                self.record_skip('discovery_daily_allocation', at)
            elif plan is not None and plan['discovery_full_walk_fits'] and self.last_full_discovery_slot and (
                    slot - self.last_full_discovery_slot < timedelta(seconds=plan['discovery_pace_seconds'])):
                self.record_skip('discovery_planning_pace', at)
            else:
                self.monitor = await self.new_job('monitor', status)
        if self.refresh_references is not None:
            manual = self.worker.metrics.get('manual_reference_refresh') or {}
            taking_manual_turn = manual.get('state') in ('queued','running')
            # Let a due discovery page use the slot between two queued
            # working turns. A blocked cursor must not stall the slate.
            discovery_ready = self.monitor is not None and at >= self.monitor.get('retry_at', at)
            yield_turn = self.discovery_turn and discovery_ready and not taking_manual_turn
            self.discovery_turn = False
            if not yield_turn and await self.refresh_references(status):
                # Final-hour turns can now settle inside the cache interval.
                # Recompute both allocations before the next paid page.
                self.planned_at = None
                self.discovery_turn = discovery_ready and bool(plan and plan['discovery_turn_objects'])
                if taking_manual_turn:
                    if manual.get('state') == 'running' and not manual.get('reason'):
                        return True
                return
        if self.monitor is not None and at >= self.monitor.get('retry_at', at):
            try:
                await self.monitor_turn(status)
            except (ActivityBudgetDelayed, AccountAdmissionDelayed) as exc:
                reason = exc.reason_code if isinstance(exc, AccountAdmissionDelayed) else str(exc)
                if isinstance(exc, ActivityBudgetDelayed) and reason in (
                    'sgo_request_in_flight', 'ordinary_storage_busy',
                ):
                    # Neither guard dispatched a request. Keep the paid pages
                    # and cursor in this slot while the other lane finishes.
                    self.monitor['retry_at'] = exc.retry_at
                    return
                self.record_skip(reason, at)
                await self.end_monitor(reason)
                if interrupted := getattr(self.worker, 'record_reference_interruption', None):
                    await interrupted(exc)
                self.worker.metrics["activity_budget"] = dict(
                    activity_mode.operating_budget(),
                    next_turn_at=self.monitor_due.isoformat(),
                    reason=reason,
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
                reason = 'account_or_rate_guard' if any(word in str(exc) for word in waits) else type(exc).__name__
                self.record_skip(reason, at)
                await self.end_monitor(reason)
                if interrupted := getattr(self.worker, 'record_reference_interruption', None):
                    await interrupted(exc)
                return
            except (LockNotAvailable, QueryCanceled) as exc:
                # Keep earlier pages if storage interrupted this turn.
                failure(__name__, "ordinary_monitor_storage_interrupted", exc)
                self.record_skip('ordinary_storage_busy', at)
                await self.end_monitor('ordinary_storage_busy')
                return
            except ValueError as exc:
                reason = bounded_failure_reason(exc)
                self.record_skip(reason, at)
                await self.end_monitor(reason)
                return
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
                try:
                    await self.worker.refresh_account_if_due()
                except AccountAdmissionDelayed:
                    await asyncio.sleep(60)
                    continue
                # Re-enter all dispatch checks immediately between successful
                # manual pages. Refusals and scheduled polls keep their delay.
                continuing_sweep = await self.tick()
                await asyncio.sleep(0 if continuing_sweep else 1)
        finally:
            stopped = getattr(self.worker.service, 'globally_stopped', False) or self.worker.controls()['source_paused']
            await self.end_monitor('source_stopped_or_paused' if stopped else 'collector_interrupted')
