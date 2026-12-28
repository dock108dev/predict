"""Controlled-clock discovery and retained activity intent with paid guards."""

import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.collection.activity_mode import (
    DEFAULT_SETTINGS,
    eligible,
    project,
    validate_settings,
    monitor_schedule,
)
from app.collection.activity_collector import (
    ActivityCollector,
    ActivityBudgetDelayed,
    budget_admit,
)
from app.collection.sportsgameodds_adapter import Page
from app.collection.sportsgameodds_ledger import ObjectLedger

AT = datetime(2026, 11, 19, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "detail",
    [
        "INTERNAL_MARKER database internal.example.invalid SELECT private_column",
        "INTERNAL_MARKER private configuration /srv/private/settings.json",
    ],
)
def test_owner_settings_http_never_exposes_value_error_details(monkeypatch, detail):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from app.dashboard import activity_mode_api

    def reject(**kwargs):
        raise ValueError(detail)

    monkeypatch.setattr(activity_mode_api.activity_mode, "patch", reject)

    async def scenario():
        app = web.Application()
        activity_mode_api.mount(app)
        async with TestClient(TestServer(app)) as client:
            response = await client.patch(
                "/api/admin/activity-mode", json={"mode": "live"}
            )
            assert response.status == 400
            assert await response.text() == "Invalid activity mode or settings"

    asyncio.run(scenario())


def row(mode="monitor"):
    return dict(
        mode=mode,
        settings=dict(DEFAULT_SETTINGS, monitor_phase_seconds=0),
        revision=1,
        reason="selected",
        last_activity_at=AT if mode == "live" else None,
        live_until=AT + timedelta(minutes=15) if mode == "live" else None,
    )


def test_monitor_clock_boundaries_custom_phase_legacy_settings_and_dst():
    from zoneinfo import ZoneInfo

    settings = deepcopy(DEFAULT_SETTINGS)
    legacy = dict(settings)
    legacy.pop("monitor_phase_seconds")
    assert validate_settings(legacy) == settings
    assert validate_settings({"monitor_phase_seconds": 0}, partial=True) == {
        "monitor_phase_seconds": 0
    }
    for minute, second, due, next_minute in (
        (19, 59, False, 20),
        (20, 0, True, 20),
        (20, 30, True, 20),
        (21, 1, False, 50),
        (49, 59, False, 50),
        (50, 0, True, 50),
    ):
        at = AT + timedelta(minutes=minute, seconds=second)
        plan = monitor_schedule(settings, at=at)
        assert plan["due"] is due
        assert datetime.fromisoformat(plan["next_monitor_at"]).minute == next_minute
    claimed = (AT + timedelta(minutes=20)).isoformat()
    assert not monitor_schedule(
        settings, at=AT + timedelta(minutes=20, seconds=10), last_slot=claimed
    )["due"]
    assert (
        monitor_schedule(
            dict(settings, monitor_phase_seconds=300), at=AT + timedelta(minutes=4)
        )["next_monitor_at"]
        == (AT + timedelta(minutes=5)).isoformat()
    )
    eastern = ZoneInfo("America/New_York")
    first = datetime(2026, 11, 1, 1, 20, tzinfo=eastern, fold=0)
    second = first.replace(fold=1)
    assert (
        monitor_schedule(settings, at=first)["current_slot_at"]
        != monitor_schedule(settings, at=second)["current_slot_at"]
    )
    assert monitor_schedule(
        settings,
        at=second,
        last_slot=monitor_schedule(settings, at=first)["current_slot_at"],
    )["due"]
    spring = datetime(2026, 3, 8, 1, 59, 59, tzinfo=eastern)
    following = datetime.fromisoformat(
        monitor_schedule(settings, at=spring)["next_monitor_at"]
    ).astimezone(eastern)
    assert (following.hour, following.minute) == (3, 20)
    rollback = monitor_schedule(
        settings,
        at=AT + timedelta(minutes=20),
        last_slot=(AT + timedelta(minutes=50)).isoformat(),
    )
    assert (
        not rollback["due"]
        and rollback["next_monitor_at"]
        == (AT + timedelta(hours=1, minutes=20)).isoformat()
    )


def test_monitor_keeps_service_available_after_storage_interruption(monkeypatch):
    from psycopg.errors import LockNotAvailable

    async def busy(params):
        raise LockNotAvailable()

    async def scenario():
        store, worker = Store(), Worker()
        fetch = worker._fetch
        monkeypatch.setattr(worker, '_fetch', busy)
        owner = ActivityCollector(worker, store=store)
        await owner.tick()
        assert len(store.runs) == 1
        _, interrupted = store.updates[-1]
        assert interrupted['state'] == 'partial'
        assert interrupted['reason'] == 'ordinary_storage_busy'
        assert owner.monitor is None

        monkeypatch.setattr(worker, '_fetch', fetch)
        await owner.tick()
        assert not worker.calls
        worker.at += timedelta(seconds=DEFAULT_SETTINGS['monitor_interval_seconds'])
        worker.events['near']['starts_at'] = (worker.at+timedelta(minutes=20)).isoformat()
        await owner.tick()
        assert len(store.runs) == 2
        assert worker.calls

    asyncio.run(scenario())


@pytest.mark.parametrize("reason", [
    "sgo_request_in_flight", "ordinary_storage_busy",
])
def test_monitor_retries_same_cursor_after_predispatch_deferral(monkeypatch, reason):
    async def scenario():
        store, worker = Store(), Worker()
        fetch = worker._fetch
        attempted = []

        async def interrupted(params):
            attempted.append(deepcopy(params))
            if len(attempted) == 1:
                return replace(await fetch(params), next_cursor='second-page')
            if len(attempted) == 2:
                raise ActivityBudgetDelayed(reason, worker.now() + timedelta(seconds=4))
            return replace(await fetch(params), events=[])

        monkeypatch.setattr(worker, '_fetch', interrupted)
        owner = ActivityCollector(worker, store=store)
        await owner.tick()
        assert store.updates[-1][1]['progress']['cursor'] == 'second-page'
        await owner.tick()
        assert store.updates[-1][1]['state'] == 'running'
        worker.at += timedelta(seconds=1)
        await owner.tick()
        assert len(attempted) == 2
        worker.at += timedelta(seconds=3)
        await owner.tick()
        assert attempted[1] == attempted[2]
        assert len(store.runs) == 1
        assert store.updates[-1][1]['state'] == 'complete'
        assert store.updates[-1][1]['event_count'] == 1

    asyncio.run(scenario())


def test_monitor_restart_claims_recent_slot_once_and_skips_old_catchup():
    async def scenario():
        store, worker = Store(), Worker()
        store.value["settings"]["monitor_phase_seconds"] = 1200
        worker.events["near"]["starts_at"] = (AT + timedelta(minutes=30)).isoformat()
        owner = ActivityCollector(worker, store=store)
        worker.at = AT + timedelta(minutes=19)
        await owner.tick()
        assert not store.runs and not worker.calls
        worker.at = AT + timedelta(minutes=20, seconds=30)
        await owner.tick()
        assert (
            len(store.runs) == 1
            and store.runs[0]["monitor_slot_at"]
            == (AT + timedelta(minutes=20)).isoformat()
        )
        restarted = ActivityCollector(worker, store=store)
        worker.at += timedelta(seconds=10)
        calls = len(worker.calls)
        await restarted.tick()
        assert len(store.runs) == 1 and len(worker.calls) == calls
        worker.at = AT + timedelta(minutes=50)
        await restarted.tick()
        assert (
            len(store.runs) == 2
            and store.runs[-1]["monitor_slot_at"] == worker.at.isoformat()
        )
        # A legacy off-phase run has no durable slot claim and cannot suppress
        # the newly configured20-minute boundary.
        old = Store()
        old.value["settings"]["monitor_phase_seconds"] = 1200
        old.runs = [
            dict(
                id="legacy",
                kind="monitor",
                started_at=(AT + timedelta(minutes=19)).isoformat(),
                event_count=1,
            )
        ]
        worker = Worker()
        worker.at = AT + timedelta(minutes=20)
        await ActivityCollector(worker, store=old).tick()
        assert len(old.runs) == 2

    asyncio.run(scenario())


def test_monitor_idle_reports_actual_next_slot_without_dispatch_or_control_changes():
    async def scenario():
        store, worker = Store(), Worker()
        store.value['settings']['monitor_phase_seconds'] = 1200
        before=deepcopy(store.value)
        worker.phase='initializing'
        worker.at=AT+timedelta(minutes=19)
        owner=ActivityCollector(worker,store=store)
        await owner.tick()
        assert worker.phase=='waiting_for_cycle'
        assert worker.metrics['next_refresh_at']==(AT+timedelta(minutes=20)).isoformat()
        assert not worker.calls and not store.runs and not store.updates
        assert store.value==before and not worker.stopped and not worker.paused
        assert 'last_received_at' not in worker.metrics
        worker.at=AT+timedelta(minutes=20)
        await owner.tick()
        assert worker.calls and store.runs[0]['monitor_slot_at']==worker.at.isoformat()
        assert store.value==before and not worker.stopped and not worker.paused
    asyncio.run(scenario())


def test_active_monitor_overrun_expires_both_missed_turns_and_phase_edit_never_cancels():
    async def scenario():
        store, worker = Store(), Worker()
        store.value["settings"]["monitor_phase_seconds"] = 1200
        owner = ActivityCollector(worker, store=store)

        async def active(status):
            pass

        owner.monitor_turn = active
        worker.at = AT + timedelta(minutes=20)
        await owner.tick()
        original = owner.monitor
        store.value["settings"]["monitor_phase_seconds"] = 300
        worker.at = AT + timedelta(minutes=21)
        await owner.tick()
        assert owner.monitor is original and not store.updates
        store.value["settings"]["monitor_phase_seconds"] = 1200
        worker.at = AT + timedelta(minutes=52)
        await owner.tick()
        assert len(store.runs) == 1 and owner.monitor is None
        assert store.updates[-1][1]['reason'] == 'discovery_turn_expired'
        worker.at += timedelta(seconds=1)
        await owner.tick()
        assert len(store.runs) == 1
        assert owner.monitor_due == AT + timedelta(hours=1, minutes=20)
        worker.at = owner.monitor_due
        await owner.tick()
        assert (
            len(store.runs) == 2
            and store.runs[-1]["monitor_slot_at"]
            == worker.at.isoformat()
        )
        await owner.tick()
        assert len(store.runs) == 2

    asyncio.run(scenario())


def test_horizon_change_closes_partial_walk_and_waits_for_next_discovery_slot():
    async def scenario():
        store, worker = Store(), Worker()
        store.value["settings"]["monitor_phase_seconds"] = 1200
        worker.service.config["sports"] = ["NFL", "NBA"]
        worker.at = AT + timedelta(minutes=20)
        owner = ActivityCollector(worker, store=store)
        await owner.tick()
        assert len(worker.calls) == 1 and owner.monitor is not None
        store.value["settings"]["monitor_horizon_seconds"] = 7200
        store.value["revision"] = 2
        worker.at += timedelta(minutes=1)
        await owner.tick()
        assert len(worker.calls) == 1 and len(store.runs) == 1
        assert owner.monitor is None
        assert store.updates[-1][1]["state"] == "partial"
        assert store.updates[-1][1]["reason"] == "settings_changed"
        worker.at = AT + timedelta(minutes=50)
        await owner.tick()
        assert len(worker.calls) == 2 and len(store.runs) == 2
        assert store.runs[-1]["monitor_slot_at"] == worker.at.isoformat()
        assert store.runs[-1]["scope_end_at"] == (worker.at + timedelta(hours=2)).isoformat()

    asyncio.run(scenario())


def test_monitor_discovers_each_league_without_extra_saved_game_requests():
    async def scenario():
        store, worker = Store(), Worker()
        store.value["settings"]["monitor_phase_seconds"] = 1200
        worker.at = AT + timedelta(minutes=20)
        worker.service.config["sports"] = ["NFL", "NBA"]
        worker.events = {
            name: dict(
                event_id=name,
                league=league,
                phase="pregame",
                status={},
                starts_at=(AT + timedelta(minutes=minute)).isoformat(),
            )
            for name, league, minute in (
                ("a-far", "NFL", 240),
                ("z-near", "NBA", 25),
                ("y-sooner", "NFL", 24),
            )
        }
        owner = ActivityCollector(worker, store=store)
        for _ in range(6):
            await owner.tick()
        params = [params for _, params in worker.calls]
        assert len(params) == 2
        assert [p["leagueID"] for p in params] == ["NFL", "NBA"]
        assert all("eventIDs" not in p and not p.get("includeAltLines") for p in params)
        assert all(
            p["startsBefore"] == (worker.at + timedelta(hours=24)).isoformat()
            for p in params
            if "leagueID" in p
        )
        assert owner.monitor is None and len(store.runs) == 1
        assert store.updates[-1][1]["state"] == "complete"
        assert store.updates[-1][1]["event_count"] == 3

    asyncio.run(scenario())


def test_discovery_walks_all_cursor_pages_then_waits_for_the_next_slot():
    async def scenario():
        store, worker = Store(), Worker()
        original = worker._fetch

        async def fetch(params):
            page = await original(params)
            return Page(page.events if not params.get("cursor") else (), page.quotes,
                        "next-page" if not params.get("cursor") else None,
                        page.receipt_sha256)

        worker._fetch = fetch
        owner = ActivityCollector(worker, store=store)
        await owner.tick()
        assert owner.monitor is not None
        assert store.updates[-1][1]["progress"]["cursor"] == "next-page"
        await owner.tick()
        await owner.tick()
        assert len(worker.calls) == 2 and len(store.runs) == 1
        assert [params.get("cursor") for _, params in worker.calls] == [None, "next-page"]
        assert all(params["leagueID"] == "NFL" and "eventIDs" not in params
                   for _, params in worker.calls)
        assert owner.monitor is None and store.updates[-1][1]["state"] == "complete"
        assert store.updates[-1][1]["event_count"] == 1

    asyncio.run(scenario())


def test_passive_reads_expire_live_without_renewing_activity_or_source_clocks():
    value = row("live")
    before = deepcopy(value)
    assert project(value, at=AT + timedelta(minutes=14))["mode"] == "live"
    expired = project(value, at=AT + timedelta(minutes=15))
    assert expired["mode"] == "monitor" and expired["reason"] == "inactivity"
    assert value == before
    assert project(row(), at=AT)["mode"] == "monitor"


def test_configurable_pregame_windows_preserve_kickoff_and_status_boundaries():
    status = project(row("live"), at=AT)

    def event(name, seconds, **values):
        return dict(
            event_id=name,
            phase="pregame",
            starts_at=(AT + timedelta(seconds=seconds)).isoformat(),
            status={},
            **values,
        )

    events = [
        event("now", 0),
        event("near", 1),
        event("edge", 3600),
        event("far", 3601),
    ]
    events += [
        dict(events[1], event_id="inplay", phase="live"),
        dict(events[1], event_id="started", status={"started": True}),
    ]
    assert [e["event_id"] for e in eligible(events, status, at=AT)] == ["near", "edge"]
    assert eligible(events, project(row(), at=AT), at=AT) == []
    assert [
        e["event_id"]
        for e in eligible(events, project(row(), at=AT), kind="monitor", at=AT)
    ] == ["near", "edge", "far"]
    for invalid in (
        {"live_interval_seconds": True},
        {"inactivity_seconds": 0},
        {"unknown": 1},
    ):
        with pytest.raises(ValueError):
            validate_settings(invalid, partial=True)
    assert (
        validate_settings({"monitor_horizon_seconds": None}, partial=True)[
            "monitor_horizon_seconds"
        ]
        is None
    )


class Store:
    def __init__(self):
        self.value = row()
        self.runs = []
        self.updates = []

    def status(self, at):
        latest = {run['id']: values for run, values in self.updates}
        runs = {
            run['kind']: dict(run, **values.get('progress', {}),
                              state=values.get('state', 'running'), event_count=values.get('event_count', 0))
            for run in self.runs for values in (latest.get(run['id'], {}),)
        }
        return project(self.value, at=at, runs=runs)

    def begin(self, kind, status, at):
        run = dict(
            id=str(len(self.runs) + 1),
            kind=kind,
            started_at=at.isoformat(),
            scope_start_at=at.isoformat(),
            scope_end_at=(
                at
                + timedelta(
                    seconds=status["settings"]["monitor_horizon_seconds"]
                    if kind == "monitor"
                    else status["settings"]["live_window_seconds"]
                )
            ).isoformat(),
            settings_revision=status["revision"],
        )
        for field in ('last_full_discovery_slot', 'next_discovery_league', 'discovery_slice_indices'):
            if status.get(field):
                run[field] = status[field]
        self.runs.append(run)
        return run

    def update(self, run, **values):
        self.updates.append((deepcopy(run), values))


class Worker:
    def __init__(self):
        self.at = AT
        self.ledger = None
        self.window_id = None
        self.collection_run = None
        self.activity_status = None
        self.metrics = {}
        self.max_discovery_pages = 100
        self.service = SimpleNamespace(
            config={"sports": ["NFL"], "aggregate_sports": []}
        )
        self.events = {
            "near": dict(
                event_id="near",
                league="NFL",
                phase="pregame",
                starts_at=(AT + timedelta(minutes=20)).isoformat(),
                status={},
            )
        }
        self.calls = []
        self.stopped = False
        self.paused = False

    def now(self):
        return self.at

    def controls(self):
        return dict(stopped=self.stopped, source_paused=self.paused)

    def params(
        self,
        *,
        league=None,
        starts_after=None,
        cursor=None,
        event_ids=None,
        include_alternates=False,
    ):
        if league:
            return dict(
                leagueID=league,
                startsAfter=starts_after,
                limit=2,
                **({"cursor": cursor} if cursor else {}),
            )
        return dict(
            eventIDs=",".join(event_ids),
            limit=len(event_ids),
            includeAltLines=include_alternates,
        )

    async def _fetch(self, params):
        self.calls.append((deepcopy(self.collection_run), deepcopy(params)))
        return Page(
            tuple(
                e
                for e in self.events.values()
                if datetime.fromisoformat(e["starts_at"]) > self.at
                and (
                    not params.get("eventIDs")
                    or e["event_id"] in params["eventIDs"].split(",")
                )
                and (not params.get("leagueID") or e["league"] == params["leagueID"])
            ),
            (),
            None,
            "a" * 64,
        )


@pytest.mark.parametrize(
    "failure, public_reason",
    [
        ("research_retention_capacity", "research_retention_capacity"),
        ("unexpected provider detail", "ValueError"),
    ],
)
def test_monitor_keeps_safe_capacity_refusal_in_the_run_record(
    monkeypatch, failure, public_reason
):
    async def scenario():
        store, worker = Store(), Worker()

        async def refuse_before_dispatch(_params):
            raise ValueError(failure)

        monkeypatch.setattr(worker, "_fetch", refuse_before_dispatch)
        monitor = ActivityCollector(worker, store=store)
        await monitor.tick()
        assert store.updates[-1][1]["state"] == "partial"
        assert store.updates[-1][1]["reason"] == public_reason
        assert store.updates[-1][1]["event_count"] == 0
        assert worker.calls == []

    asyncio.run(scenario())


def test_discovery_pacing_ignores_inherited_wide_walks_and_uses_only_matching_horizon(tmp_path):
    store, worker = Store(), Worker()
    worker.service.config['sports'] = ['NFL', 'NBA']
    worker.ledger = ObjectLedger(tmp_path/'fixture.sqlite')
    worker.window_id = 'fixture'
    worker.ledger.create_window(worker.window_id, limit=100000, initial_used=0, reserve=5000)
    worker.event_in_scope = lambda event, at: datetime.fromisoformat(event['starts_at']) > at
    worker.ordinary_planning_snapshot = lambda _: dict(daily_allowance=1730, available=300)
    worker.experiment_reserved_objects = 0
    worker.events = {str(index): dict(league='NFL', starts_at=(AT+timedelta(hours=3)).isoformat())
                     for index in range(83)}
    worker.ledger.record_discovery('NFL', completed_at=AT-timedelta(days=8), objects=850)
    worker.ledger.record_monitor_discovery('NFL', horizon_seconds=172800, completed_at=AT, objects=237)
    worker.ledger.record_monitor_discovery('NBA', horizon_seconds=86400, completed_at=AT, objects=3)
    owner = ActivityCollector(worker, store=store)
    plan = owner.planning(store.status(AT), AT)
    assert plan['discovery_league_objects'] == {'NFL': 83, 'NBA': 3}
    assert plan['discovery_walk_objects'] == 86
    assert plan['discovery_pace_seconds'] == 5*3600
    worker.experiment_reserved_objects = 1000
    assert ActivityCollector(worker, store=store).planning(store.status(AT), AT) == plan
    assert worker.ledger.discovery_cost(now=AT) == {'NFL': 850}


def test_tight_discovery_budget_uses_fresh_league_and_horizon_slices(tmp_path):
    async def scenario():
        store, worker = Store(), Worker()
        worker.service.config['sports'] = ['NFL', 'NBA']
        worker.ledger = ObjectLedger(tmp_path/'fixture.sqlite')
        worker.window_id = 'fixture'
        worker.ledger.create_window(worker.window_id, limit=100000, initial_used=0, reserve=5000, requests_per_minute=50)
        worker.event_in_scope = lambda event, at: datetime.fromisoformat(event['starts_at']) > at
        worker.ordinary_planning_snapshot = lambda _: dict(daily_allowance=16, available=300, reason=None)
        worker.publish_ordinary_plan_status = AsyncMock()
        worker.experiment_reserved_objects = 0
        worker.events = {str(index): dict(league='NFL' if index < 3 else 'NBA',
            starts_at=(AT+timedelta(hours=5+index)).isoformat()) for index in range(6)}
        owner = ActivityCollector(worker, store=store)

        async def fetch(params):
            attempt = str(len(worker.calls))
            worker.calls.append(deepcopy(params))
            worker.ledger.reserve('fixture', attempt, objects=params['limit'], now=worker.at,
                                  category='discovery', league=params['leagueID'])
            worker.ledger.resolve(attempt, charged=1, evidence='fixture page', now=worker.at)
            return Page((), (), 'next-page' if int(attempt) % 2 == 0 else None)

        worker._fetch = fetch
        for slot in range(5):
            worker.at = AT+timedelta(minutes=30*slot)
            if slot == 2:
                owner = ActivityCollector(worker, store=store)
            await owner.tick()
            await owner.tick()
        assert [request['leagueID'] for request in worker.calls] == ['NFL', 'NBA', 'NFL', 'NBA']
        assert all(request['limit'] == 1 and 'cursor' not in request for request in worker.calls)
        assert worker.calls[2]['startsAfter'] == (AT+timedelta(hours=9)).isoformat()
        assert {update[1]['reason'] for update in store.updates if update[1]['state'] == 'partial'} == {
            'discovery_slice_budget', 'discovery_budget_slice'}
        assert worker.ledger.monitor_discovery_cost(horizon_seconds=86400, now=worker.at) == {}
        assert worker.metrics['discovery_complete'] == {'NFL': False, 'NBA': False}
        assert worker.metrics['discovery_skipped_turns'] == {'discovery_daily_allocation': 1}

    asyncio.run(scenario())


@pytest.mark.parametrize('prior_state, carried, hours_since_slot, dispatch', [
    ('partial', False, 4, True), ('complete', False, 4, False),
    ('partial', True, 4, False), ('partial', False, 0, False),
])
def test_only_full_discovery_completion_paces_a_fresh_slot(prior_state, carried, hours_since_slot, dispatch):
    async def scenario():
        store, worker = Store(), Worker()
        prior = AT-timedelta(hours=hours_since_slot)
        run = store.begin('monitor', store.status(prior), prior)
        run['monitor_slot_at'] = prior.isoformat()
        progress = dict(monitor_slot_at=prior.isoformat())
        if carried:
            progress['last_full_discovery_slot'] = (prior-timedelta(minutes=30)).isoformat()
        store.update(run, state=prior_state, event_count=16, progress=progress)
        worker.publish_ordinary_plan_status = AsyncMock()
        owner = ActivityCollector(worker, store=store)

        def planning(status, at):
            plan = dict(available=300, reason=None, discovery_turn_objects=83,
                        discovery_full_walk_fits=True, discovery_pace_seconds=19800)
            status['ordinary_poll_plan'] = plan
            return plan

        owner.planning = planning
        await owner.tick()
        assert bool(worker.calls) == dispatch
        if dispatch:
            assert owner.last_full_discovery_slot == AT
            assert store.updates[-1][1]['progress']['last_full_discovery_slot'] == AT.isoformat()
        elif hours_since_slot:
            assert worker.metrics['last_discovery_skip']['reason'] == 'discovery_planning_pace'

    asyncio.run(scenario())


def test_full_discovery_completion_is_carried_when_next_run_opens():
    async def scenario():
        store, worker = Store(), Worker()
        worker.at = AT + timedelta(hours=6)
        owner = ActivityCollector(worker, store=store)
        owner.last_full_discovery_slot = AT
        run = await owner.new_job('monitor', store.status(worker.at))
        assert not store.updates
        prior = store.status(worker.at)['runs']['monitor']
        assert prior['monitor_slot_at'] == worker.at.isoformat()
        assert prior['last_full_discovery_slot'] == AT.isoformat()
        await owner.save(run, state='partial', reason='source_stopped_or_paused')
        assert store.status(worker.at)['runs']['monitor']['last_full_discovery_slot'] == AT.isoformat()

    asyncio.run(scenario())


def test_dashboard_reference_refresh_has_priority_over_monitor_during_checkpoint(monkeypatch):
    from app.collection import native_reference_refresh as refresh
    from app.collection.sportsgameodds_worker import SportsGameOddsWorker
    from app.comparison.reference_scope import REQUEST_BOOKS

    async def scenario():
        store, worker = Store(), Worker()
        worker.page_limit = 2
        worker.experiment_reserved_requests = 1
        worker.experiment_reserved_objects = 2
        worker.experiment_late_waiting = False
        worker.events["near"]["received_at"] = (AT - timedelta(minutes=16)).isoformat()
        worker.events["cold"] = dict(worker.events["near"], event_id="cold")
        controls = dict(available=2)
        worker.ledger = SimpleNamespace(
            rolling_objects=lambda *_args, **_kw: 0,
            request_capacity=lambda *_args, **_kw: dict(next_at=worker.at + timedelta(seconds=15), **controls),
        )
        worker.window_id = "disposable"
        worker.events["distant"] = dict(worker.events["near"], event_id="distant",
            starts_at=(AT + timedelta(hours=4)).isoformat(), received_at=(AT - timedelta(hours=2)).isoformat())
        requests = []
        original_fetch = worker._fetch
        original_params = worker.params
        worker.params = lambda *, include_alternates=False, **kw: (
            SportsGameOddsWorker.params(worker, include_alternates=True, **kw)
            if include_alternates else original_params(**kw))

        async def fetch(params):
            if "eventIDs" not in params:
                return await original_fetch(params)
            requests.append(params)
            return Page((), (), None, received_at=worker.at.isoformat())

        worker._fetch = fetch
        owner = ActivityCollector(worker, store=store, refresh_references=refresh.NativeReferenceRefresh(worker))
        worker.event_in_scope = lambda event, at: event["phase"] == "pregame"
        await owner.tick()
        assert [request["eventIDs"] for request in requests] == ["distant"]
        assert worker.metrics["dashboard_reference_refresh"]["state"] == "partial"
        assert worker.metrics["dashboard_reference_refresh"]["overdue"]
        assert not worker.calls and owner.monitor is not None
        controls["available"] = 3
        worker.at += timedelta(seconds=16)
        worker.experiment_late_windows = [(worker.at, worker.at + timedelta(seconds=1))]
        worker.experiment_late_waiting = True
        await owner.tick()
        request, second = requests
        assert request["eventIDs"] == "distant" and not request.get("includeAltLines")
        assert second["eventIDs"] == "cold" and second["includeAltLines"] is True
        assert second["limit"] == 1 and second["bookmakerID"].split(",") == list(REQUEST_BOOKS)
        assert len(store.runs) == 1 and worker.collection_run is None
        worker.at += timedelta(seconds=1)
        await owner.tick()
        assert len(requests) == 2

    asyncio.run(scenario())


def test_reference_refresh_batches_consecutive_due_events_and_yields_to_monitor(monkeypatch):
    from app.collection import native_reference_refresh as refresh
    from app.collection.sportsgameodds_worker import SportsGameOddsWorker

    async def scenario():
        store, worker = Store(), Worker()
        worker.page_limit = 2
        worker.experiment_late_waiting = False
        worker.event_in_scope = lambda event, at: event["phase"] == "pregame"
        worker.params = SportsGameOddsWorker.params.__get__(worker)
        worker.events = {}
        for eid, hours, last_polled in (
            ("first", 12, 70),
            ("second", 5, 64),
            ("third", 23, 63),
            ("fourth", 6, 62),
            ("no_price", 5, 75),
            ("near", 0.75, 8),
            ("not_due", 3, 4),
            ("outside", 25, 90),
        ):
            starts = AT + timedelta(hours=hours)
            worker.events[eid] = dict(event_id=eid, league="NFL", phase="pregame", starts_at=starts.isoformat(),
                                      received_at=(AT - timedelta(minutes=last_polled)).isoformat())
        worker.events["other_league"] = dict(worker.events["no_price"], event_id="other_league", league="NBA",
                                             received_at=(AT - timedelta(hours=2)).isoformat())
        admissions = []
        monkeypatch.setattr(refresh, "admit_dispatch", lambda worker, objects: admissions.append(objects))
        exact = []

        async def fetch(params):
            if "eventIDs" not in params:
                worker.calls.append((worker.collection_run, params))
                return Page((), (), None)
            exact.append(params)
            worker.at += timedelta(seconds=18)
            events = dict(event_id='no_price'), dict(event_id='first-renamed', aliases=['first'])
            return Page(events if len(exact) == 1 else (), (), 'provider-cursor', received_at=worker.at.isoformat())

        worker._fetch = fetch
        refresh_lane = refresh.NativeReferenceRefresh(worker)
        owner = ActivityCollector(worker, store=store, refresh_references=refresh_lane)
        assert refresh_lane.plan(AT, 2 * 3600) == (["near"], True)
        await owner.tick()
        assert [(params["eventIDs"], params["limit"]) for params in exact] == [("no_price,first", 2)]
        assert "includeAltLines" not in exact[0]
        assert admissions == [2] and not worker.calls
        assert worker.metrics['dashboard_reference_refresh']['state'] == 'ready'
        assert worker.metrics['dashboard_reference_refresh']['next_cursor_present'] is True

        await owner.tick()
        assert len(worker.calls) == 1 and "leagueID" in worker.calls[0][1]
        assert store.updates[-1][1]["state"] == "complete"
        assert len(exact) == 1
        worker.at += refresh.REQUEST_SPACING
        await owner.tick()
        assert exact[1]["includeAltLines"] is True
        assert worker.metrics['dashboard_reference_refresh']['state'] == 'partial'
        worker.at += refresh.REQUEST_SPACING
        await owner.tick()
        assert [(params["eventIDs"], params["limit"]) for params in exact] == [
            ("no_price,first", 2), ("near", 1), ("second,third,fourth", 3),
        ]
        assert "includeAltLines" not in exact[2]
        assert admissions == [2, 1, 3]

    asyncio.run(scenario())


@pytest.mark.parametrize("hours, period", [(1, 3), (4, 60)])
@pytest.mark.parametrize("offset", [-1, 0, 1, None])
def test_reference_refresh_paces_receipts_and_attempts(hours, period, offset):
    from app.collection import native_reference_refresh as refresh

    worker = Worker()
    worker.event_in_scope = lambda *_: True
    starts = AT + timedelta(hours=hours)
    received = AT if offset is None else AT - timedelta(minutes=period + offset)
    worker.events = {"event": dict(league="NFL", starts_at=starts.isoformat(), received_at=received.isoformat())}
    lane = refresh.NativeReferenceRefresh(worker)

    if offset is None:
        assert lane.plan(AT, 24 * 3600) == ([], False)
        assert lane.plan(AT + timedelta(minutes=period), 24 * 3600) == (["event"], hours == 1)
    elif offset < 0:
        assert lane.plan(AT, 24 * 3600) == ([], False)
        assert lane.plan(AT + timedelta(minutes=1), 24 * 3600) == (["event"], hours == 1)
    else:
        assert lane.plan(AT, 24 * 3600) == (["event"], hours == 1)
        lane.attempted["event"] = AT - timedelta(minutes=1)
        assert lane.plan(AT, 24 * 3600) == ([], False)
        lane.attempted.clear()
        worker.events["event"]["last_polled_at"] = (AT - timedelta(minutes=1)).isoformat()
        assert lane.plan(AT, 24 * 3600) == ([], False)
        assert worker.events["event"]["received_at"] == received.isoformat()


@pytest.mark.parametrize("last_minutes_before_start, next_minutes_before_start", [
    (150, 90), (120, 60), (90, 60), (63, 60), (61, 58), (60, 57), (10, 7),
])
def test_working_deadline_crosses_final_hour_without_waiting_or_double_polling(
        last_minutes_before_start, next_minutes_before_start):
    from app.collection.native_reference_refresh import NativeReferenceRefresh

    worker = Worker()
    worker.event_in_scope = lambda *_: True
    kickoff = AT + timedelta(minutes=last_minutes_before_start)
    due = kickoff - timedelta(minutes=next_minutes_before_start)
    worker.events = {"game": dict(league="NFL", starts_at=kickoff.isoformat(), received_at=AT.isoformat())}
    lane = NativeReferenceRefresh(worker)
    assert lane.plan(AT, 86400) == ([], False)
    assert lane.next_due_at == due
    assert lane.plan(due - timedelta(microseconds=1), 86400) == ([], False)
    assert lane.plan(due, 86400) == (["game"], True)
    assert lane.due_at == due


def test_working_deadlines_for_a_full_day_stop_before_kickoff():
    from app.collection.native_reference_refresh import NativeReferenceRefresh

    worker = Worker()
    worker.event_in_scope = lambda *_: True
    kickoff = AT + timedelta(hours=24)
    event = dict(league="NFL", starts_at=kickoff.isoformat(), received_at=AT.isoformat())
    worker.events = {"game": event}
    lane = NativeReferenceRefresh(worker)
    expected = [AT + timedelta(hours=n) for n in range(1, 23)]
    expected += [kickoff - timedelta(minutes=n) for n in range(60, 0, -3)]
    at = AT
    for due in expected:
        assert lane.plan(at, 86400) == ([], False)
        assert lane.next_due_at == due
        assert lane.plan(due, 86400) == (["game"], kickoff - due <= timedelta(hours=2))
        at = due
        event["received_at"] = at.isoformat()
    assert lane.plan(at, 86400) == ([], False)
    assert lane.next_due_at is None
    assert lane.plan(kickoff, 86400) == ([], False)


@pytest.mark.parametrize("minutes", [2, 3])
def test_working_scheduler_excludes_refreshes_due_at_or_after_kickoff(minutes):
    from app.collection.native_reference_refresh import NativeReferenceRefresh

    worker = Worker()
    worker.event_in_scope = lambda *_: True
    worker.events = {'kickoff': dict(league='NFL', received_at=AT.isoformat(),
                                    starts_at=(AT+timedelta(minutes=minutes)).isoformat())}
    lane = NativeReferenceRefresh(worker)
    assert lane.plan(AT, 24*3600) == ([], False)
    assert lane.next_due_at is None


def test_working_turn_shrinks_to_available_budget_and_rotates_past_a_refusal():
    from app.collection.native_reference_refresh import NativeReferenceRefresh

    async def scenario():
        worker = Worker()
        worker.experiment_late_waiting = False
        worker.event_in_scope = lambda *_: True
        worker.events = {}
        for index in range(3):
            event_id = f'distant-{index}'
            worker.events[event_id] = dict(event_id=event_id, league='NFL',
                starts_at=(AT+timedelta(hours=5)).isoformat(),
                received_at=(AT-timedelta(minutes=105-index)).isoformat())
        source_clocks = deepcopy(worker.events)
        quote_lane = worker.metrics['quote_lane'] = {}
        plan = dict(available=1, working_objects_per_day=1440, reason=None)
        status = dict(settings=DEFAULT_SETTINGS, ordinary_poll_plan=plan)
        lane = NativeReferenceRefresh(worker)
        requests = []

        async def fetch(params):
            requests.append(params['eventIDs'])
            assert params['limit'] == 1
            if len(requests) == 1:
                raise ActivityBudgetDelayed('ordinary_storage_busy', AT+timedelta(seconds=5))
            return Page((), (), None, received_at=worker.at.isoformat())

        worker._fetch = fetch
        assert not await lane(status)
        assert worker.metrics['working_skipped_turns'] == {'ordinary_storage_busy': 1}
        assert worker.metrics['last_working_skip']['due_at'] == (AT-timedelta(minutes=45)).isoformat()
        assert quote_lane['next_working_due_at'] == (AT-timedelta(minutes=44)).isoformat()
        assert quote_lane['next_working_check_at'] == (AT+timedelta(minutes=1)).isoformat()
        worker.at = AT + timedelta(seconds=6)
        assert not await lane(status)
        assert requests == ['distant-0']
        worker.at = AT + timedelta(minutes=8)
        assert await lane(status)
        assert requests == ['distant-0', 'distant-1']
        assert worker.metrics['dashboard_reference_refresh']['due_at'] == (AT-timedelta(minutes=44)).isoformat()
        assert quote_lane['next_working_due_at'] == (AT-timedelta(minutes=43)).isoformat()
        assert quote_lane['next_working_check_at'] == (AT+timedelta(minutes=9)).isoformat()
        assert worker.events == source_clocks

    asyncio.run(scenario())


def final_hour_slate(count):
    from app.collection.native_reference_refresh import NativeReferenceRefresh
    from app.collection.sportsgameodds_worker import SportsGameOddsWorker

    worker = Worker()
    worker.page_limit = 3
    worker.params = SportsGameOddsWorker.params.__get__(worker)
    worker.event_in_scope = lambda *_: True
    worker.metrics['quote_lane'] = {}
    worker.events = {str(i): dict(event_id=str(i), league="NFL", starts_at=(AT + timedelta(hours=1)).isoformat(),
                                   received_at=(AT - timedelta(minutes=10)).isoformat()) for i in range(count)}
    plan = dict(available=100, working_objects_per_day=2375, operating_day_objects=100, discovery_day_exposure=20)
    status = dict(settings=DEFAULT_SETTINGS, ordinary_poll_plan=plan)
    calls = []

    async def fetch(params):
        eid = params['eventIDs']
        calls.append((eid, worker.at, params.get('includeAltLines')))
        worker.at += timedelta(seconds=1)
        worker.events[eid]['received_at'] = worker.at.isoformat()
        plan['operating_day_objects'] += 1
        plan['available'] -= 1
        return Page((worker.events[eid],), (), None, received_at=worker.at.isoformat())

    worker._fetch = fetch
    return worker, NativeReferenceRefresh(worker), status, calls


def test_six_simultaneous_games_refresh_each_ladder_without_changing_normal_turns():
    async def scenario():
        worker, lane, status, calls = final_hour_slate(6)
        for _ in range(12):
            assert await lane(status)
            check = worker.metrics['quote_lane']['next_working_check_at']
            worker.at = datetime.fromisoformat(check)
        assert [eid for eid, _, _ in calls] == list('012345') * 2
        assert all(alternates for _, _, alternates in calls)
        for first, second in zip(calls[:6], calls[6:]):
            # The three-minute interval starts at receipt, one second after dispatch.
            assert second[1] - first[1] == timedelta(seconds=181)
        assert status['ordinary_poll_plan']['available'] == 88

    asyncio.run(scenario())


@pytest.mark.parametrize('count', [11, 12, 24, 27])
def test_busy_final_hour_complete_rounds_without_post_turn_delay(count):
    async def scenario():
        worker, lane, status, calls = final_hour_slate(count)
        plan = status['ordinary_poll_plan']
        plan.update(working_objects_per_day=2585, available=1000)
        while worker.at < AT + timedelta(hours=1):
            assert await lane(status)
            check = worker.metrics['quote_lane']['next_working_check_at']
            if not check:
                break
            worker.at = datetime.fromisoformat(check)
        assert len(calls) == count * 20
        assert plan['available'] == 1000 - len(calls)
        for event_id in worker.events:
            turns = [at for eid, at, alt in calls if event_id == eid and alt]
            assert len(turns) == 20
            assert all(b - a == timedelta(seconds=181) for a, b in zip(turns, turns[1:]))

    asyncio.run(scenario())


@pytest.mark.parametrize('early', [True, False])
def test_unpaid_slot_contention_preserves_original_due_time(early):
    from app.collection.native_reference_refresh import SgoTurnDeferred

    async def scenario():
        worker, lane, status, calls = final_hour_slate(2)
        if early:
            assert await lane(status)
        fetch = worker._fetch
        retry = worker.at + timedelta(seconds=1)

        async def busy(params):
            raise SgoTurnDeferred('sgo_request_in_flight', retry)

        worker._fetch = busy
        assert not await lane(status)
        original_due = worker.metrics['last_working_skip']['due_at']
        assert worker.metrics['quote_lane']['next_working_check_at'] == retry.isoformat()
        worker.at = retry
        worker._fetch = fetch
        assert await lane(status)
        assert worker.metrics['dashboard_reference_refresh']['due_at'] == original_due
        assert [eid for eid, *_ in calls] == (['0', '1'] if early else ['0'])

    asyncio.run(scenario())


@pytest.mark.parametrize('change', ['pause', 'stop', 'verification', 'pending', 'budget', 'working', 'kickoff', 'rescheduled'])
def test_earlier_final_hour_turn_rechecks_controls_and_never_pulls_forward_a_distant_game(change):
    async def scenario():
        worker, lane, status, calls = final_hour_slate(2)
        worker.events['later'] = dict(worker.events['0'], event_id='later',
            received_at=(AT-timedelta(minutes=60)).isoformat(), starts_at=(AT+timedelta(hours=5)).isoformat())
        assert await lane(status)
        assert lane.next_scan == AT + timedelta(seconds=37)
        assert lane.final_scan == AT + timedelta(seconds=1)
        worker.at = lane.final_scan - timedelta(microseconds=1)
        assert not await lane(status)
        worker.at = lane.final_scan
        plan = status['ordinary_poll_plan']
        if change == 'pause':
            worker.paused = True
        elif change == 'stop':
            worker.stopped = True
        elif change == 'verification':
            worker.availability_in_progress = True
        elif change == 'pending':
            worker.pending_publication = {'paid': True}
        elif change == 'budget':
            plan['available'] = 0
        elif change == 'working':
            plan['operating_day_objects'] = plan['working_objects_per_day'] + plan['discovery_day_exposure']
        else:
            start = worker.at if change == 'kickoff' else worker.at + timedelta(hours=5)
            worker.events['1']['starts_at'] = start.isoformat()
        assert not await lane(status)
        assert calls == [('0', AT, True)]
        assert lane.next_scan == AT + timedelta(seconds=37)
        assert '1' not in lane.attempted and 'later' not in lane.attempted

    asyncio.run(scenario())


def manual_reference_worker(count):
    from app.collection.sportsgameodds_worker import SportsGameOddsWorker

    service = SimpleNamespace(config=dict(sports=['NFL'], aggregate_sports=[]), activity_mode_enabled=True,
                              dispatch=True, globally_stopped=False, paused_sources=set())
    worker = SportsGameOddsWorker(service, now=lambda: AT)
    worker.events = {f'game-{i:02}':dict(event_id=f'game-{i:02}', league='NFL', phase='pregame',
        received_at=(AT-timedelta(minutes=i)).isoformat(), starts_at=(AT+timedelta(hours=5)).isoformat())
        for i in range(count)}
    return worker


def test_manual_request_lock_refusal_keeps_frozen_unpaid_batch():
    from app.collection.native_reference_refresh import NativeReferenceRefresh

    async def scenario():
        worker = manual_reference_worker(53)
        lane = NativeReferenceRefresh(worker)
        expected = list(worker.events)
        request = worker.queue_manual_reference_refresh()
        status = dict(settings=DEFAULT_SETTINGS)
        sent = []

        async def fetch(params):
            assert worker.manual_reference_dispatch == request['id']
            ids = params['eventIDs'].split(',')
            sent.append(ids)
            pull, attempt = f'pull-{len(sent)}', f'attempt-{len(sent)}'
            worker.metrics['recent_page_clocks'] = [dict(pull_id=pull, attempt_id=attempt,
                                                        sql_committed_at=AT.isoformat())]
            return Page(tuple(worker.events[eid] for eid in ids), (), None, received_at=AT.isoformat(),
                        pull_id=pull, attempt_id=attempt, receipt_sha256=f'{len(sent):064x}')

        worker._fetch_owned = fetch
        worker._manual_reference_commit_proof = lambda batch,*_: {
            eid:['moneyline'] for eid in batch['requested_event_ids']}
        for index in range(3):
            async with worker.request_lock:
                assert not await lane(status)
                pending = worker.queue_manual_reference_refresh()
                assert (pending['id'], pending['state'], pending['reason']) == (
                    request['id'], 'running', 'sgo_request_in_flight')
                assert pending['planned_events'] == 53
                assert pending['page_count'] == len(sent) == index
                assert pending['charged_objects'] == pending['requested_events'] == index * 25
                assert worker.manual_reference_batch is None
                assert worker.manual_reference_slate == expected[index*25:]
                assert set(lane.attempted) == set(expected[:index*25])
            worker.events['new'] = dict(worker.events['game-00'], event_id='new')
            worker.service.paused_sources.add('sportsgameodds')
            assert not await lane(status)
            worker.service.paused_sources.clear()
            assert await lane(status)
        result = worker.metrics['manual_reference_refresh']
        assert [len(page) for page in sent] == [25,25,3]
        assert [eid for page in sent for eid in page] == expected
        assert result['id'] == request['id'] and result['state'] == 'complete'
        assert result['committed_events'] == result['charged_objects'] == 53

    asyncio.run(scenario())


def test_manual_storage_lock_after_reservation_releases_hold_without_dispatch(tmp_path):
    from app.collection.native_reference_refresh import NativeReferenceRefresh
    from app.collection.sportsgameodds_collector import GuardedPageCollector

    async def scenario():
        worker = manual_reference_worker(1)
        worker.window_id = 'fixture'
        worker.ledger = ObjectLedger(tmp_path/'guard.sqlite')
        reset = AT + timedelta(days=30)
        worker.ledger.create_window('fixture', limit=100000, initial_used=0, reserve=10000,
                                    reset_at=reset, requests_per_minute=50)
        usage = AsyncMock(return_value=dict(used=0, limit=100000, reset_at=reset, requests_per_minute=50, at=AT))
        transport = SimpleNamespace(fetch=AsyncMock())
        worker.request_in_scope_async = AsyncMock(return_value=True)
        worker.collector = GuardedPageCollector(worker.ledger, worker.window_id, transport, controls=worker.controls,
            account_usage=usage, eligible=worker.request_in_scope_async, eligible_after_reservation=worker.dispatch_in_scope)
        worker.collector.pull_id = 'fixture-pull'

        def renew(_):
            from psycopg.errors import LockNotAvailable
            raise LockNotAvailable()

        worker._renew_pull = renew
        worker._fetch_owned = lambda params: worker.collector.fetch(params, 'fixture', now=AT)
        request = worker.queue_manual_reference_refresh()
        lane = NativeReferenceRefresh(worker)
        status = dict(settings=DEFAULT_SETTINGS)
        assert not await lane(status)
        pending = worker.queue_manual_reference_refresh()
        assert (pending['id'], pending['state'], pending['reason']) == (
            request['id'], 'running', 'ordinary_storage_busy')
        assert pending['requested_events'] == pending['charged_objects'] == pending['page_count'] == 0
        assert worker.manual_reference_batch is None and worker.manual_reference_slate == ['game-00']
        assert not await lane(status)
        usage.assert_awaited_once()
        transport.fetch.assert_not_awaited()
        balance = worker.ledger.status('fixture')
        assert balance['held'] == balance['charged'] == 0
        with worker.ledger._connect() as db:
            assert db.execute("""SELECT r.charged,t.dispatch_at,t.transport_outcome FROM sgo_request_trace t
                JOIN sgo_object_reservation r ON r.id=t.reservation_id""").fetchall() == [(0,None,'not_dispatched')]

    asyncio.run(scenario())


def test_manual_reference_refresh_freezes_and_completes_full_63_event_slate():
    from app.collection.native_reference_refresh import NativeReferenceRefresh

    async def scenario():
        worker = manual_reference_worker(63)
        lane = NativeReferenceRefresh(worker)
        lane.next_scan = AT + timedelta(minutes=2)
        calls = []
        expected = list(worker.events)
        request = worker.queue_manual_reference_refresh()
        assert request['state'] == 'queued'
        assert worker.queue_manual_reference_refresh() == request

        async def fetch(params, *, manual_request_id):
            assert manual_request_id == request['id']
            assert 'includeAltLines' not in params
            ids = params['eventIDs'].split(',')
            calls.append(ids)
            digest = f'{len(calls):064x}'
            pull_id, attempt_id = f'pull-{len(calls)}', f'attempt-{len(calls)}'
            worker.metrics['recent_page_clocks'] = [dict(pull_id=pull_id, attempt_id=attempt_id,
                sql_committed_at=(AT+timedelta(seconds=1)).isoformat())]
            return Page(tuple(worker.events[eid] for eid in ids), (), None, received_at=AT.isoformat(),
                        pull_id=pull_id, attempt_id=attempt_id, receipt_sha256=digest)

        worker._fetch = fetch
        worker._manual_reference_commit_proof = lambda batch,*_: {
            eid:['moneyline','spread','total'] for eid in batch['requested_event_ids']}
        status = dict(settings=DEFAULT_SETTINGS, ordinary_poll_plan=dict(available=100, working_objects_per_day=1440))
        worker.experiment_late_waiting = True
        assert await lane(status)
        assert len(calls) == 1
        worker.events['new-after-freeze'] = dict(worker.events['game-00'],event_id='new-after-freeze')
        for pages in range(2,4):
            assert await lane(status)
            assert len(calls) == pages
        assert [len(ids) for ids in calls] == [25,25,13]
        assert [eid for ids in calls for eid in ids] == expected
        result = worker.metrics['manual_reference_refresh']
        assert result['id'] == request['id'] and result['state'] == 'complete'
        assert (result['planned_events'],result['requested_events'],result['returned_events'],
                result['committed_events'],result['unrequested_events'],result['missing_events']) == (63,63,63,63,0,0)
        assert result['eligible_event_ids'] == expected
        assert [p['pull_id'] for p in result['pages']] == ['pull-1','pull-2','pull-3']
        assert result['sql_committed_at'] == (AT+timedelta(seconds=1)).isoformat()
        assert lane.next_scan == AT+timedelta(minutes=65)
        assert not await lane(status)
        assert len(calls) == 3

    asyncio.run(scenario())


def test_manual_reference_reports_omissions_and_unrequested_budget_remainder():
    from app.collection.native_reference_refresh import NativeReferenceRefresh
    from app.dashboard.current_state import SelectionError

    async def scenario():
        worker = manual_reference_worker(5)
        lane = NativeReferenceRefresh(worker)
        worker.service.paused_sources.add('sportsgameodds')
        with pytest.raises(SelectionError) as error:
            worker.queue_manual_reference_refresh()
        assert error.value.body['error'] == 'sgo_refresh_unavailable'
        worker.service.paused_sources.clear()
        worker.queue_manual_reference_refresh()
        fake = AsyncMock(return_value=Page((worker.events['game-00'],), (), 'still-more',
            received_at=AT.isoformat(),pull_id='pull-1',attempt_id='attempt-1',receipt_sha256='b'*64))
        worker._fetch = fake
        plan = dict(available=2, working_objects_per_day=1440, reason=None)
        status = dict(settings=DEFAULT_SETTINGS, ordinary_poll_plan=plan)
        assert await lane(status)
        assert fake.await_args.args[0]['eventIDs'] == 'game-00,game-01'
        plan.update(available=0, reason='sgo_ordinary_daily_planning_limit')
        assert not await lane(status)
        fake.assert_awaited_once()
        result = worker.metrics['manual_reference_refresh']
        assert (result['state'],result['planned_events'],result['requested_events'],
                result['returned_events'],result['committed_events']) == ('partial',5,2,1,0)
        assert (result['unrequested_events'],result['missing_events']) == (3,1)
        assert result['reason'] == plan['reason']
        assert result['pages'][0]['reason'] == 'sgo_exact_event_retrieval_incomplete'

    asyncio.run(scenario())


@pytest.mark.parametrize('reason', ['ordinary_storage_busy', 'sgo_request_in_flight'])
@pytest.mark.parametrize('dispatched', [False, True])
def test_manual_reference_does_not_retry_unproven_refusal(dispatched, reason):
    from app.collection.activity_collector import OrdinaryStorageBusy
    from app.collection.native_reference_refresh import NativeReferenceRefresh, SgoTurnDeferred

    async def scenario():
        worker = manual_reference_worker(1)
        lane = NativeReferenceRefresh(worker)
        request = worker.queue_manual_reference_refresh()
        status = dict(settings=DEFAULT_SETTINGS)

        async def fetch(*_, **__):
            retry_at = AT + timedelta(seconds=5)
            if dispatched:
                worker.manual_reference_batch['request_started_at'] = AT.isoformat()
                if reason == 'ordinary_storage_busy':
                    raise OrdinaryStorageBusy(retry_at)
                raise SgoTurnDeferred(reason, retry_at)
            raise ActivityBudgetDelayed(reason, retry_at)

        worker._fetch = AsyncMock(side_effect=fetch)
        assert await lane(status)
        result = worker.metrics['manual_reference_refresh']
        assert (result['id'],result['state'],result['reason']) == (request['id'],'failed',reason)
        assert result['requested_events'] == int(dispatched)
        assert 'retry_at' not in result
        assert not await lane(status)
        worker._fetch.assert_awaited_once()

    asyncio.run(scenario())


def test_manual_reference_storage_retry_rechecks_controls_and_remaining_budget():
    from app.collection.activity_collector import OrdinaryStorageBusy
    from app.collection.native_reference_refresh import NativeReferenceRefresh

    async def scenario():
        worker = manual_reference_worker(1)
        lane = NativeReferenceRefresh(worker)
        request = worker.queue_manual_reference_refresh()
        plan = dict(available=1, working_objects_per_day=1440)
        status = dict(settings=DEFAULT_SETTINGS, ordinary_poll_plan=plan)
        retry_at = AT + timedelta(seconds=5)
        worker._fetch = AsyncMock(side_effect=OrdinaryStorageBusy(retry_at))
        assert not await lane(status)
        result = worker.metrics['manual_reference_refresh']
        assert (result['id'],result['state'],result['retry_at']) == (request['id'],'running',retry_at.isoformat())

        worker.now = lambda: retry_at
        worker.service.globally_stopped = True
        assert not await lane(status)
        worker.service.globally_stopped = False
        worker.service.paused_sources.add('sportsgameodds')
        assert not await lane(status)
        worker.service.paused_sources.clear()
        worker.experiment_late_waiting = True
        plan.update(available=0, reason='sgo_ordinary_daily_planning_limit')
        assert not await lane(status)
        assert (result['state'],result['reason'],result['unrequested_events']) == ('failed',plan['reason'],1)
        assert 'retry_at' not in result
        worker._fetch.assert_awaited_once()

    asyncio.run(scenario())


def test_manual_reference_recovery_reports_the_original_paid_receipt():
    from app.collection.native_reference_refresh import NativeReferenceRefresh

    async def scenario():
        worker = manual_reference_worker(1)
        lane = NativeReferenceRefresh(worker)
        request = worker.queue_manual_reference_refresh()
        status = dict(settings=DEFAULT_SETTINGS, ordinary_poll_plan=dict(available=3, working_objects_per_day=1440))
        worker.ordinary_page_lease = 'lease-1'

        async def fetch(params, *, manual_request_id):
            worker.manual_reference_dispatch = manual_request_id
            try:
                worker.pending_publication = worker._working_publication('pull-1','attempt-1',params,
                    Page((worker.events['game-00'],),(),None,receipt_sha256='c'*64),
                    SimpleNamespace(received_at=AT.isoformat()),
                    dict(retention_state='retained', original_id='original-1'), AT)
            finally:
                worker.manual_reference_dispatch = None
            raise ActivityBudgetDelayed('sgo_publication_retry_pending',AT)

        worker._fetch = AsyncMock(side_effect=fetch)
        assert await lane(status)
        pending = worker.metrics['manual_reference_refresh']
        assert (pending['state'],pending['reason']) == ('running','sgo_publication_retry_pending')
        assert worker.queue_manual_reference_refresh()['id'] == request['id']
        worker._read_publication = lambda _: dict(sql_commit_observed_at=AT.isoformat(),
            reference_confirmation=dict(event_id='game-00',revision='quote-revision',quote_id='quote-1'),
            returned_event_ids=['game-00'])
        worker._manual_reference_commit_proof = lambda *_: {'game-00':['spread']}
        worker._finish_recovered_discovery = lambda _: None
        worker._clear_publication = lambda _: None
        assert await worker.recover_publication()
        worker._fetch.assert_awaited_once()
        result = worker.metrics['manual_reference_refresh']
        assert (result['id'],result['state'],result['pull_id']) == (request['id'],'complete','pull-1')
        assert result['sql_commit_observed_at'] == AT.isoformat() and result['receipt_sha256'] == 'c'*64
        assert result['requested_events'] == result['returned_events'] == result['committed_events'] == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("empty", [False, True])
def test_live_intent_adds_no_saved_game_requests_or_empty_minute_runs(empty):
    async def scenario():
        store, worker = Store(), Worker()
        if empty:
            worker.events = {}
        owner = ActivityCollector(worker, store=store)
        await owner.tick()
        assert [r["kind"] for r in store.runs] == ["monitor"]
        monitor_due = owner.monitor_due
        store.value = row("live")
        store.value["revision"] = 2
        worker.at = AT + timedelta(seconds=30)
        await owner.tick()
        assert [r["kind"] for r in store.runs] == ["monitor"]
        assert owner.monitor_due == monitor_due
        intent = deepcopy(store.value)
        worker.at += timedelta(seconds=1)
        await owner.tick()
        assert len(worker.calls) == 1
        worker.at = AT + timedelta(seconds=90)
        await owner.tick()
        assert len(worker.calls) == 1 and len(store.runs) == 1
        store.value["settings"]["live_interval_seconds"] = 1
        store.value["settings"]["live_window_seconds"] = 120
        worker.at += timedelta(seconds=1)
        await owner.tick()
        assert len(worker.calls) == 1 and len(store.runs) == 1
        store.value = intent
        worker.at = AT + timedelta(minutes=15)
        await owner.tick()
        assert len(worker.calls) == 1 and store.value == intent
        worker.at = AT + timedelta(minutes=30)
        await owner.tick()
        assert [r["kind"] for r in store.runs].count("monitor") == 2
        assert len(worker.calls) == 2
        assert all(run["kind"] == "monitor" and "leagueID" in params
                   for run, params in worker.calls)
        assert (
            next(params for _, params in worker.calls if "leagueID" in params)[
                "startsBefore"
            ]
            == (AT + timedelta(hours=24)).isoformat()
        )
        assert worker.collection_run is None

    asyncio.run(scenario())


def test_live_and_mode_settings_cannot_clear_source_stop_or_pause():
    async def scenario():
        for stopped, paused in ((True, False), (False, True)):
            store, worker = Store(), Worker()
            store.value = row("live")
            worker.stopped = stopped
            worker.paused = paused
            await ActivityCollector(worker, store=store).tick()
            assert worker.calls == [] and store.runs == []
            assert (worker.stopped, worker.paused) == (stopped, paused)

    asyncio.run(scenario())


def test_operational_caps_include_held_exposure_without_resolving_it(tmp_path):
    ledger = ObjectLedger(tmp_path / "objects.sqlite3")
    ledger.create_window(
        "account:window",
        limit=100000,
        initial_used=0,
        reserve=10000,
        reset_at=AT + timedelta(days=30),
        requests_per_minute=100,
    )
    ledger.reserve(
        "account:window", "uncertain", objects=300, now=AT - timedelta(minutes=5)
    )
    with pytest.raises(ActivityBudgetDelayed):
        budget_admit(ledger, "account:window", 1, AT)
    assert ledger.status("account:window")["held"] == 300
    ledger.interrupt("uncertain", evidence="fixture interrupted transport")
    with pytest.raises(ActivityBudgetDelayed):
        budget_admit(ledger, "account:window", 1, AT)
    assert ledger.status("account:window")["interrupted"] == 300
    budget_admit(ledger, "account:window", 1, AT + timedelta(minutes=11))
    daily = ObjectLedger(tmp_path / "daily.sqlite3")
    daily.create_window(
        "account:window",
        limit=100000,
        initial_used=0,
        reserve=10000,
        reset_at=AT + timedelta(days=30),
        requests_per_minute=100,
    )
    daily.reserve(
        "account:window", "earlier", objects=16800, now=AT - timedelta(hours=2)
    )
    daily.resolve(
        "earlier",
        charged=16800,
        evidence="fixture accumulated earlier charges",
        now=AT - timedelta(hours=2),
    )
    with pytest.raises(ActivityBudgetDelayed):
        budget_admit(daily, "account:window", 1, AT)


def test_activity_live_never_enables_in_game_collection_even_with_legacy_flag():
    from app.collection.current_policy import DEFAULT
    from app.collection.sportsgameodds_worker import SportsGameOddsWorker

    service = SimpleNamespace(
        config=dict(DEFAULT, live_enabled=True),
        activity_mode_enabled=True,
        dispatch=True,
        globally_stopped=False,
        paused_sources=set(),
    )
    worker = SportsGameOddsWorker(
        service,
        now=lambda: AT,
        activity_reader=lambda **kw: project(row("live"), at=kw["at"]),
    )
    worker.collection_run = {"kind": "live"}
    worker.activity_status = project(row("live"), at=AT)
    worker.events = {
        "near": dict(
            event_id="near",
            phase="pregame",
            starts_at=(AT + timedelta(minutes=10)).isoformat(),
            status={},
        )
    }
    assert worker.request_in_scope({"eventIDs": "near"})
    worker.events["near"]["phase"] = "live"
    assert not worker.request_in_scope({"eventIDs": "near"})
    assert not worker.request_in_scope(
        {
            "leagueID": "NFL",
            "startsAfter": AT.isoformat(),
            "started": True,
            "live": True,
        }
    )


def test_live_revocation_during_account_wait_and_after_reservation_blocks_dispatch(
    tmp_path,
):
    from app.collection.current_policy import DEFAULT, PregameWindowClosed
    from app.collection.sportsgameodds_worker import SportsGameOddsWorker
    from app.collection.sportsgameodds_collector import GuardedPageCollector
    from unittest.mock import AsyncMock

    async def scenario(stage):
        state = row("live")
        worker = SportsGameOddsWorker(
            SimpleNamespace(
                config=deepcopy(DEFAULT),
                activity_mode_enabled=True,
                dispatch=True,
                globally_stopped=False,
                paused_sources=set(),
            ),
            now=lambda: AT,
            activity_reader=lambda **kw: project(state, at=kw["at"]),
        )
        worker.collection_run = {"kind": "live"}
        worker.events = {
            "near": dict(
                event_id="near",
                phase="pregame",
                starts_at=(AT + timedelta(minutes=10)).isoformat(),
                status={},
            )
        }
        ledger = ObjectLedger(tmp_path / (stage + ".sqlite3"))
        reset = AT + timedelta(days=30)
        ledger.create_window(
            "account:window",
            limit=100000,
            initial_used=0,
            reserve=10000,
            reset_at=reset,
            requests_per_minute=50,
        )
        waiting, release = asyncio.Event(), asyncio.Event()

        async def usage():
            if stage == "account":
                waiting.set()
                await release.wait()
            return dict(
                used=0, limit=100000, reset_at=reset, requests_per_minute=50, at=AT
            )

        checks = 0

        async def eligible(params):
            nonlocal checks
            checks += 1
            if stage == "reservation" and checks == 3:
                waiting.set()
                await release.wait()
            return await worker.request_in_scope_async(params)

        transport = SimpleNamespace(fetch=AsyncMock())
        collector = GuardedPageCollector(
            ledger,
            "account:window",
            transport,
            controls=worker.controls,
            account_usage=usage,
            eligible=eligible,
        )
        task = asyncio.create_task(
            collector.fetch(worker.params(event_ids=["near"]), "fixture", now=AT)
        )
        await asyncio.wait_for(waiting.wait(), 1)
        state["mode"] = "monitor"
        state["live_until"] = None
        release.set()
        with pytest.raises(PregameWindowClosed):
            await task
        transport.fetch.assert_not_awaited()
        assert ledger.status("account:window")["held"] == 0
        assert not worker.service.globally_stopped and not worker.service.paused_sources
        if stage == "reservation":
            with ledger._connect() as db:
                assert db.execute(
                    "SELECT status,charged FROM sgo_object_reservation"
                ).fetchone() == ("resolved", 0)

    asyncio.run(scenario("account"))
    asyncio.run(scenario("reservation"))


def test_archive_backlog_and_historical_gaps_allow_paid_dispatch():
    async def scenario():
        store, worker = Store(), Worker()
        original = store.status
        store.status = lambda at: dict(
            original(at),
            retention=dict(staged_bytes=32 * 1024 * 1024, skipped_observations=10),
        )
        owner = ActivityCollector(worker, store=store)
        await owner.tick()
        assert len(worker.calls) == 1

    asyncio.run(scenario())


def test_sgo_envelope_tags_each_observation_without_renewing_source_timestamps():
    from app.collection.current_policy import DEFAULT
    from app.collection.sportsgameodds_worker import SportsGameOddsWorker
    from tests.test_sportsgameodds_adapter import parse, response

    page = parse(response())
    original = [deepcopy(q) for q in page.quotes]
    run = dict(
        id="fixture-run",
        kind="monitor",
        started_at=AT.isoformat(),
        scope_start_at=AT.isoformat(),
        scope_end_at=(AT + timedelta(hours=24)).isoformat(),
        settings_revision=1,
    )
    worker = SportsGameOddsWorker(
        SimpleNamespace(
            config=deepcopy(DEFAULT),
            dispatch=True,
            globally_stopped=False,
            paused_sources=set(),
            states={},
        )
    )
    prepared, _ = worker._prepare_page(page, DEFAULT["ingress_bytes"], run)
    envelope, _ = next(worker.admit.operation(worker, **prepared))
    assert (
        envelope["collection_mode"] == "monitor" and envelope["collection_run"] == run
    )
    assert all(r["quote"]["times"]["source_at"] for r in envelope["records"])
    assert list(page.quotes) == original


def test_prior_live_run_remains_partial_history_without_replacement_jobs():
    async def scenario():
        store, worker = Store(), Worker()
        store.value = row("live")
        store.value["settings"]["monitor_phase_seconds"] = 1200
        store.runs = [dict(id="prior-live", kind="live", started_at=AT.isoformat())]
        worker.at = AT + timedelta(minutes=1)
        intent = deepcopy(store.value)
        owner = ActivityCollector(worker, store=store)
        await owner.tick()
        live = [values for run, values in store.updates if run["kind"] == "live"]
        assert (
            live[-1]["state"] == "partial"
            and live[-1]["reason"] == "discovery_checkpoint_policy"
        )
        worker.at += timedelta(minutes=1)
        await owner.tick()
        assert len(store.runs) == 1 and not worker.calls
        assert store.value == intent

    asyncio.run(scenario())


def test_final_async_eligibility_rechecks_source_controls_and_releases_unused_reservation(
    tmp_path,
):
    from app.collection.current_policy import DEFAULT
    from app.collection.sportsgameodds_worker import SportsGameOddsWorker
    from app.collection.sportsgameodds_collector import GuardedPageCollector
    from unittest.mock import AsyncMock

    async def scenario(stage):
        state = row("live")
        backlog = {"bytes": 0}
        service = SimpleNamespace(
            config=deepcopy(DEFAULT),
            activity_mode_enabled=True,
            dispatch=True,
            globally_stopped=False,
            paused_sources=set(),
        )
        worker = SportsGameOddsWorker(
            service,
            now=lambda: AT,
            activity_reader=lambda **kw: dict(
                project(state, at=kw["at"]), staged_bytes=backlog["bytes"]
            ),
        )
        worker.collection_run = {"kind": "live"}
        worker.events = {
            "near": dict(
                event_id="near",
                phase="pregame",
                starts_at=(AT + timedelta(minutes=10)).isoformat(),
                status={},
            )
        }
        ledger = ObjectLedger(tmp_path / (stage + ".sqlite3"))
        reset = AT + timedelta(days=30)
        ledger.create_window(
            "account:window",
            limit=100000,
            initial_used=0,
            reserve=10000,
            reset_at=reset,
            requests_per_minute=50,
        )
        waiting, release = asyncio.Event(), asyncio.Event()
        checks = 0

        async def eligibility(params):
            nonlocal checks
            checks += 1
            if checks == 3:
                waiting.set()
                await release.wait()
                if stage == "error":
                    raise RuntimeError("fixture authority unavailable")
            return await worker.request_in_scope_async(params)

        async def usage():
            return dict(
                used=0, limit=100000, reset_at=reset, requests_per_minute=50, at=AT
            )

        transport = SimpleNamespace(fetch=AsyncMock())
        collector = GuardedPageCollector(
            ledger,
            "account:window",
            transport,
            controls=worker.controls,
            account_usage=usage,
            eligible=eligibility,
        )
        task = asyncio.create_task(
            collector.fetch(worker.params(event_ids=["near"]), "fixture", now=AT)
        )
        await asyncio.wait_for(waiting.wait(), 1)
        if stage == "stop":
            service.globally_stopped = True
        if stage == "pause":
            service.paused_sources.add("sportsgameodds")
        if stage == "cancel":
            task.cancel()
        else:
            release.set()
        with pytest.raises(
            asyncio.CancelledError if stage == "cancel" else RuntimeError
        ):
            await task
        transport.fetch.assert_not_awaited()
        with ledger._connect() as db:
            assert db.execute(
                "SELECT status,charged FROM sgo_object_reservation"
            ).fetchone() == ("resolved", 0)

    for stage in ("stop", "pause", "error", "cancel"):
        asyncio.run(scenario(stage))


def test_discovery_page_crossing_archive_threshold_allows_the_next_league():
    from app.collection.current_policy import DEFAULT
    from app.collection.sportsgameodds_worker import SportsGameOddsWorker

    async def scenario():
        store = Store()
        store.value = row("live")
        stage = {"bytes": 31 * 1024 * 1024}
        original_status = store.status
        store.status = lambda at: dict(
            original_status(at), retention={"staged_bytes": stage["bytes"]}
        )
        calls = []
        service = SimpleNamespace(
            config=dict(deepcopy(DEFAULT), sports=["NFL", "NBA"], aggregate_sports=[]),
            activity_mode_enabled=True,
            dispatch=True,
            globally_stopped=False,
            paused_sources=set(),
        )
        worker = SportsGameOddsWorker(
            service,
            now=lambda: AT,
            activity_reader=lambda **kw: dict(
                project(store.value, at=kw["at"]), staged_bytes=stage["bytes"]
            ),
        )
        worker.events = {
            "near": dict(
                event_id="near",
                league="NFL",
                phase="pregame",
                starts_at=(AT + timedelta(minutes=10)).isoformat(),
                status={},
            )
        }

        async def fetch(params):
            assert await worker.request_in_scope_async(params)
            calls.append(params["leagueID"])
            stage["bytes"] = 32 * 1024 * 1024
            return Page(tuple(worker.events.values()), (), None, "a" * 64)

        worker._fetch = fetch
        owner = ActivityCollector(worker, store=store)
        await owner.tick()
        assert calls == ["NFL"]
        await owner.tick()
        assert calls == ["NFL", "NBA"]

    asyncio.run(scenario())


def test_discovery_budget_delay_expires_and_next_slot_rotates_leagues(monkeypatch):
    from app.collection import activity_collector as module

    async def scenario():
        store, worker = Store(), Worker()
        store.value = row("live")
        worker.service.config["sports"] = ["NFL", "NBA"]
        worker.ledger = object()
        worker.window_id = "fixture"
        params = worker.params
        worker.params = lambda **kw: dict(params(**kw), limit=1)
        slots = {"available": 0}

        def budget(ledger, window, requested, at):
            if slots["available"] < requested:
                raise ActivityBudgetDelayed(
                    "operational_object_budget", at + timedelta(seconds=1)
                )
            slots["available"] -= requested

        monkeypatch.setattr(module, "budget_admit", budget)
        owner = ActivityCollector(worker, store=store)
        await owner.tick()
        assert not worker.calls and len(store.runs) == 1
        assert store.updates[-1][1]["state"] == "partial"
        for seconds in (1, 2, 60, 120):
            worker.at = AT + timedelta(seconds=seconds)
            slots["available"] = 1
            await owner.tick()
        assert worker.calls == []
        worker.at = owner.monitor_due
        await owner.tick()
        worker.at += timedelta(seconds=1)
        slots['available'] = 1
        await owner.tick()
        assert [params["leagueID"] for _, params in worker.calls] == ["NBA", "NFL"]
        assert all(run["kind"] == "monitor" for run, _ in worker.calls)
        assert len(store.runs) == 2 and store.updates[-1][1]["state"] == "complete"

    asyncio.run(scenario())


def test_operating_budget_reporting_dispatch_and_holds_share_the_policy(
    tmp_path, monkeypatch
):
    from app.collection import activity_mode

    assert activity_mode.operating_budget() == dict(
        units="returned_event_objects",
        objects_per_15_minutes=300,
        objects_per_day=16800,
        stricter_account_guards_apply=True,
    )
    monkeypatch.setattr(activity_mode, "OBJECTS_PER_15_MINUTES", 3)
    monkeypatch.setattr(activity_mode, "OBJECTS_PER_DAY", 9)
    monkeypatch.setattr(activity_mode, "retention_status", lambda db: {})

    class DB:
        def execute(self, sql):
            return (
                SimpleNamespace(fetchone=lambda: row())
                if sql == "SELECT * FROM activity_mode WHERE singleton"
                else []
            )

    status = activity_mode.read_status(DB(), at=AT)
    assert status["operating_budget"]["objects_per_15_minutes"] == 3
    assert status["operating_budget"]["objects_per_day"] == 9
    for name, amount, age in (
        ("rolling", 3, timedelta(minutes=5)),
        ("daily", 9, timedelta(hours=2)),
    ):
        ledger = ObjectLedger(tmp_path / (name + ".sqlite3"))
        ledger.create_window(
            "fixture",
            limit=100,
            initial_used=0,
            reserve=10,
            reset_at=AT + timedelta(days=30),
            requests_per_minute=100,
        )
        ledger.reserve("fixture", "uncertain", objects=amount, now=AT - age)
        with pytest.raises(ActivityBudgetDelayed):
            budget_admit(ledger, "fixture", 1, AT)
        assert ledger.status("fixture")["held"] == amount

    async def scenario():
        store, worker = Store(), Worker()
        owner = ActivityCollector(worker, store=store)

        async def delayed(status):
            raise ActivityBudgetDelayed(
                "operational_object_budget", AT + timedelta(minutes=1)
            )

        owner.monitor_turn = delayed
        await owner.tick()
        budget = worker.metrics["activity_budget"]
        assert budget["objects_per_15_minutes"] == 3
        assert budget["objects_per_day"] == 9
        assert budget["stricter_account_guards_apply"] is True
        assert not worker.calls
        assert store.updates[-1][1]["state"] == "partial"

    asyncio.run(scenario())


def test_legacy_monitor_phase_uses_the_same_default_as_validated_settings(monkeypatch):
    from app.collection import activity_mode

    monkeypatch.setitem(activity_mode.DEFAULT_SETTINGS, "monitor_phase_seconds", 300)
    legacy = dict(activity_mode.DEFAULT_SETTINGS)
    legacy.pop("monitor_phase_seconds")
    direct = activity_mode.monitor_schedule(legacy, at=AT)
    validated = activity_mode.monitor_schedule(
        activity_mode.validate_settings(legacy), at=AT
    )
    assert direct == validated
    assert direct["phase_seconds"] == 300


def test_refresh_priority_covers_between_pages_but_cannot_starve_background(monkeypatch):
    from app.collection import background_work, sportsgameodds_worker
    from app.collection.pregame_owner import PregameOwner

    at = 100
    monkeypatch.setattr(sportsgameodds_worker, 'monotonic', lambda: at)
    monkeypatch.setattr(background_work, 'time', SimpleNamespace(monotonic=lambda: at))
    worker = manual_reference_worker(53)
    owner = PregameOwner(worker.service)
    assert not owner.acquisition_due()
    request = worker.queue_manual_reference_refresh()
    assert owner.acquisition_due()
    worker.start_manual_reference_refresh(list(worker.events), AT)
    at += 24
    assert worker.queue_manual_reference_refresh()['id'] == request['id']
    assert owner.acquisition_due()
    at += 1
    assert not owner.acquisition_due()
    worker.finish_manual_reference_refresh('interrupted')
    worker.queue_manual_reference_refresh()
    assert not owner.acquisition_due()
    worker.finish_manual_reference_refresh('interrupted')
    at += 35
    worker.queue_manual_reference_refresh()
    assert owner.acquisition_due()
    worker.finish_manual_reference_refresh('interrupted')
    assert not owner.acquisition_due()


def test_distant_alternates_keep_object_pacing_and_restore_batches_after_a_slow_turn():
    from app.collection.native_reference_refresh import NativeReferenceRefresh
    from app.collection.sportsgameodds_worker import SportsGameOddsWorker
    from app.comparison.reference_scope import REQUEST_BOOKS

    async def scenario():
        worker = Worker()
        worker.event_in_scope = lambda *_: True
        worker.page_limit = 3
        worker.params = SportsGameOddsWorker.params.__get__(worker)
        worker.events = {
            str(i): dict(league="NFL", starts_at=(AT + timedelta(hours=12)).isoformat(),
                         received_at=(AT - timedelta(minutes=75 - i)).isoformat())
            for i in range(10)
        }
        lane = NativeReferenceRefresh(worker)
        plan = dict(available=10, working_objects_per_day=1440)
        status = dict(settings=DEFAULT_SETTINGS, ordinary_poll_plan=plan)
        calls = []

        async def fetch(params):
            calls.append(params)
            if len(calls) == 1:
                worker.at += timedelta(seconds=50)
            return Page(tuple(dict(event_id=eid) for eid in params["eventIDs"].split(",")),
                        (), None, received_at=worker.at.isoformat())

        worker._fetch = fetch
        worker.paused = True
        assert not await lane(status) and not calls
        worker.paused = False
        assert await lane(status)
        first, = calls
        assert first["eventIDs"] == "0" and first["limit"] == 1
        assert first["includeAltLines"] and first["includeOpposingOdds"]
        assert first["bookmakerID"].split(",") == list(REQUEST_BOOKS)
        assert lane.next_scan == AT + timedelta(minutes=1)
        assert not await lane(status)
        worker.at = lane.next_scan
        assert await lane(status)
        assert calls[1]["eventIDs"] == "1,2,3" and "includeAltLines" not in calls[1]
        assert lane.next_scan == worker.at + timedelta(minutes=3)
        worker.at = lane.next_scan
        assert await lane(status)
        assert calls[2]["eventIDs"] == "4" and calls[2]["includeAltLines"]
        assert lane.next_scan == worker.at + timedelta(minutes=1)
        # Keep the batch in front of a due near-start game intact.
        worker.events["8"]["starts_at"] = (AT + timedelta(minutes=90)).isoformat()
        worker.at = lane.next_scan
        assert await lane(status)
        assert calls[3]["eventIDs"] == "5,6,7" and "includeAltLines" not in calls[3]
        worker.at = lane.next_scan
        assert await lane(status)
        assert calls[4]["eventIDs"] == "8" and calls[4]["includeAltLines"]
        worker.stopped = True
        worker.at = lane.next_scan
        assert not await lane(status) and len(calls) == 5

    asyncio.run(scenario())


def test_idle_working_scan_wakes_at_first_due_game_without_spending_a_turn():
    from app.collection.native_reference_refresh import NativeReferenceRefresh
    from app.collection.sportsgameodds_worker import SportsGameOddsWorker

    async def scenario():
        worker = Worker()
        worker.page_limit = 2
        worker.event_in_scope = lambda *_: True
        worker.params = SportsGameOddsWorker.params.__get__(worker)
        worker.metrics['quote_lane'] = {}
        due = AT + timedelta(seconds=8)
        worker.events = {'first': dict(league='NFL', starts_at=(AT + timedelta(hours=1)).isoformat(),
                                       received_at=(due - timedelta(minutes=3)).isoformat())}
        worker._fetch = AsyncMock(return_value=Page((dict(event_id='first'),), (), None,
                                                    received_at=due.isoformat()))
        lane = NativeReferenceRefresh(worker)
        status = dict(settings=DEFAULT_SETTINGS, ordinary_poll_plan=dict(available=10, working_objects_per_day=2400))
        assert not await lane(status)
        assert lane.next_scan == due
        assert worker.metrics['quote_lane']['next_working_check_at'] == due.isoformat()
        worker.at = due - timedelta(microseconds=1)
        assert not await lane(status)
        worker._fetch.assert_not_awaited()
        worker.at = due
        assert await lane(status)
        worker._fetch.assert_awaited_once()
        assert lane.next_scan == due + timedelta(seconds=36)

    asyncio.run(scenario())


@pytest.mark.parametrize("seconds, state, failed", [
    (930, "retaining", False), (931, "delayed", False),
    (950, "delayed", False), (1800, "delayed", False), (1801, "delayed", True),
    (-1, "unknown", None),
])
def test_archive_lag_and_capacity_are_independent_of_old_gaps(monkeypatch, seconds, state, failed):
    from app.collection.activity_mode import retention_status
    from app.storage import odds_archive_export as archive

    feed = dict(verified=12, skipped=0, last_verified_at=AT)
    value = dict(staged_bytes=archive.STAGING_MAX, oldest_age_seconds=seconds, feeds=[feed])
    monkeypatch.setattr(archive, "status", lambda db: value)
    for skipped in (0, 1):
        feed.update(skipped=skipped)
        record = retention_status(None)
        assert record["full"]
        assert record["state"] == state
        assert record["lag_check_failed"] is failed
        assert record["skipped_observations"] == skipped
        assert record["last_gap_at"] is None
        assert record["gap_feeds_with_later_export"] == 0


def test_recovery_requires_later_verification_on_the_affected_feed(monkeypatch):
    from app.collection.activity_mode import retention_status
    from app.storage import odds_archive_export as archive

    feeds = []
    value = dict(staged_bytes=0, oldest_age_seconds=None, feeds=feeds)
    monkeypatch.setattr(archive, "status", lambda db: value)
    assert retention_status(None)["skipped_observations"] is None
    feeds.extend([dict(feed="kalshi", verified=0, skipped=3, last_gap_at=AT),
                  dict(feed="sportsgameodds", verified=8, skipped=0, last_verified_at=AT + timedelta(seconds=1))])
    assert retention_status(None)["gap_feeds_with_later_export"] == 0
    feeds[0].update(last_verified_at=AT + timedelta(seconds=2), verified=1)
    status = retention_status(None)
    assert status["gap_feeds_with_later_export"] == 1
    assert status["skipped_observations"] == 3
    assert status["last_gap_at"] == AT.isoformat()


@pytest.mark.parametrize("bank", [0, 3, 40])
def test_hourly_burst_only_recovers_elapsed_working_allowance(bank):
    async def scenario():
        worker, lane, status, calls = final_hour_slate(30)
        for event in worker.events.values():
            event.update(starts_at=(AT + timedelta(hours=6)).isoformat(),
                         received_at=(AT - timedelta(hours=1)).isoformat())
        plan = status["ordinary_poll_plan"]
        # 19:00 Eastern. At 100 per hour, 1900 working objects have accrued.
        plan.update(working_objects_per_day=2400, operating_day_objects=1920-bank)
        for _ in range(30):
            plan["observed_at"] = worker.at.isoformat()
            assert await lane(status)
            assert worker.metrics["dashboard_reference_refresh"]["working_window"] == "hourly"
            worker.at = datetime.fromisoformat(worker.metrics["quote_lane"]["next_working_check_at"])
        assert len(set(eid for eid, *_ in calls)) == 30
        assert calls[-1][1] - AT == timedelta(seconds=min(29, bank) + 36*max(0, 29-bank))
        assert plan["available"] == 70
    asyncio.run(scenario())


@pytest.mark.parametrize("boundary", [0, 1, 35])
def test_idle_hourly_allowance_preserves_the_next_final_hour_slot(boundary):
    async def scenario():
        worker, lane, status, calls = final_hour_slate(30)
        for event in worker.events.values():
            event.update(starts_at=(AT + timedelta(minutes=90)).isoformat(),
                         received_at=(AT - timedelta(minutes=61)).isoformat())
        worker.events["window"] = dict(worker.events["0"], event_id="window",
            starts_at=(AT + timedelta(hours=1, seconds=boundary)).isoformat(),
            received_at=(AT - timedelta(minutes=30)).isoformat())
        plan = status["ordinary_poll_plan"]
        plan.update(observed_at=AT.isoformat(), working_objects_per_day=2400)
        assert await lane(status)
        assert lane.next_scan == AT + timedelta(seconds=36)
        worker.at = datetime.fromisoformat(worker.metrics['quote_lane']['next_working_check_at'])
        plan.update(observed_at=worker.at.isoformat())
        assert await lane(status)
        assert calls[-1][:2] == ('window', AT + timedelta(seconds=max(1, boundary)))
        assert worker.metrics['dashboard_reference_refresh']['working_window'] == 'final_hour'
        assert lane.next_scan == AT + timedelta(seconds=36)
    asyncio.run(scenario())


def test_hourly_allowance_never_borrows_stale_or_incomplete_plans():
    from app.collection.native_reference_refresh import NativeReferenceRefresh

    plan = dict(observed_at=AT.isoformat(), working_objects_per_day=2400,
                operating_day_objects=1920, discovery_day_exposure=25, available=3)
    room = NativeReferenceRefresh._accrued
    assert room(plan, AT) == 3
    assert not room(plan, AT + timedelta(seconds=15))
    assert not room(dict(plan, reason="sgo_account_reservation_pending"), AT)
    assert not room(dict(plan, operating_day_objects=1950), AT)
    midnight = AT + timedelta(hours=5)
    assert not room(dict(plan, observed_at=(midnight-timedelta(seconds=1)).isoformat()), midnight)
