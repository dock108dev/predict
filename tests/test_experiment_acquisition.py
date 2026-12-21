"""Guarded checkpoint dispatch, full scope and causal timing without a provider."""
import asyncio
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.collection import experiment_acquisition as acquisition
from app.collection.activity_collector import ActivityBudgetDelayed, ActivityCollector
from app.collection.sportsgameodds_ledger import ObjectLedger
from app.collection.sportsgameodds_schedule import OPERATING_TIMEZONE
from app.collection.sportsgameodds_transport import PageResponse
from app.collection.sportsgameodds_usage import parse_usage
from app.collection.sportsgameodds_worker import SportsGameOddsWorker
from app.storage.acquisition_snapshot import receipt_index


def setup(tmp_path, *, latency=2, started=False, source_flags=None):
    at = datetime.now(timezone.utc)
    clock = [at]
    event = dict(event_id='event', league='NBA', starts_at=(at+timedelta(minutes=10)).isoformat())
    source_status=dict(live=False, started=started, startsAt=event['starts_at'])
    source_status.update(source_flags or {})
    body = json.dumps(dict(success=True, data=[dict(eventID='event', leagueID='NBA',
        status=source_status,
        teams=dict(home=dict(teamID='home', names=dict(long='Home')),
                   away=dict(teamID='away', names=dict(long='Away'))), odds={})])).encode()
    ledger = ObjectLedger(tmp_path/'ledger.sqlite3')
    reset = at+timedelta(days=10)
    ledger.create_window('account:window', limit=100000, initial_used=0, reserve=10000,
                         reset_at=reset, requests_per_minute=50)
    dispatched = []

    async def fetch(params, key):
        dispatched.append(dict(params))
        clock[0] += timedelta(seconds=latency)
        return PageResponse(200, body, clock[0].isoformat(), None)

    async def usage():
        return dict(used=ledger.status('account:window')['charged'], limit=100000,
                    reset_at=reset, requests_per_minute=50, at=datetime.now(timezone.utc))

    control = dict(stopped=False, source_paused=False)
    worker = SimpleNamespace(
        service=SimpleNamespace(config=dict(enabled=True, aggregate_enabled=True,
            aggregate_provider='sportsgameodds', sports=['NBA'])),
        controls=lambda:dict(control), ledger=ledger, window_id='account:window',
        collector=SimpleNamespace(account_usage=usage), transport=SimpleNamespace(fetch=fetch),
        request_lock=asyncio.Lock(), key='fixture-key', now=lambda:clock[0],
        metrics={}, original_response_root=tmp_path/'originals', experiment_late_waiting=False,
        experiment_reserved_objects=0, experiment_reserved_requests=0)
    task = dict(game_id='game', checkpoint='late', token='claim',
                event=dict(source_event_id='event', league='NBA', starts_at=event['starts_at'],
                           phase='pregame', status=dict(started=False, live=False)),
                target_at=(at-timedelta(seconds=1)).isoformat(),
                deadline_at=(at+timedelta(seconds=60)).isoformat())
    return worker, task, control, dispatched


def storage_patches():
    from contextlib import ExitStack
    stack = ExitStack()
    stack.enter_context(patch.object(acquisition, 'connect', side_effect=lambda:nullcontext(None)))
    stack.enter_context(patch.object(acquisition, '_start_pull', return_value='fixture-pull'))
    stack.enter_context(patch.object(acquisition, '_end_pull'))
    stack.enter_context(patch('app.collection.current_storage_policy.sql_usage', return_value=0))
    stack.enter_context(patch('app.collection.current_storage_policy.require_disk_space'))
    return stack


def test_full_declared_book_surface_and_postgame_request_scope(tmp_path):
    _, task, _, _ = setup(tmp_path)
    params = acquisition.request_scope(task)
    assert params['limit'] == 1 and params['eventIDs'] == 'event'
    assert params['includeAltLines'] is True and params['includeOpposingOdds'] is True
    assert set(params['bookmakerID'].split(',')) == {
        'kalshi','novig','prophetexchange','fanduel','draftkings','betmgm','caesars','betonline'}
    assert set(params['oddID'].split(',')) == set(acquisition.ODD_IDS)
    assert 'includeAltLines' not in acquisition.request_scope(dict(task, checkpoint='outcome'))


def test_game_declared_scope_overrides_current_books_without_widening_old_tasks(tmp_path):
    from app.comparison.reference_scope import REQUEST_BOOKS, REFERENCE_BOOKS
    from app.comparison.sgo_reference import BEST_BOOKS
    _, task, _, _ = setup(tmp_path)
    old = acquisition.request_scope(task)
    new = acquisition.request_scope(dict(task, requested_scope=dict(bookmakers=list(REQUEST_BOOKS),
        odd_ids=list(acquisition.ODD_IDS), includeAltLines=True)))
    assert old['bookmakerID'].split(',') == list(acquisition.LEGACY_BOOKS)
    assert new['bookmakerID'].split(',') == list(REQUEST_BOOKS)
    old_declared = dict(bookmakers=['kalshi', 'polymarket', 'fanduel'], odd_ids=list(acquisition.ODD_IDS))
    assert acquisition.request_scope(dict(task, requested_scope=old_declared))['bookmakerID'] == 'kalshi,fanduel'
    assert old_declared['bookmakers'] == ['kalshi', 'polymarket', 'fanduel']
    assert len(REFERENCE_BOOKS) == 10 and len(REQUEST_BOOKS) == 13
    assert set(REFERENCE_BOOKS).isdisjoint({'kalshi','polymarket','novig','prophetexchange','matchbook','betfairexchange','sporttrade'})
    assert BEST_BOOKS == ('fanduel','draftkings','betmgm','caesars')


def test_control_scope_and_checkpoint_window_are_rechecked(tmp_path):
    worker, task, controls, _ = setup(tmp_path)
    assert acquisition.authorized(worker, task, at=worker.now())
    assert not acquisition.authorized(worker, task, at=worker.now()-timedelta(seconds=2))
    assert not acquisition.authorized(worker, task, at=worker.now()+timedelta(seconds=61))
    controls['source_paused'] = True
    assert not acquisition.authorized(worker, task, at=worker.now())
    controls['source_paused'] = False
    controls['stopped'] = True
    assert not acquisition.authorized(worker, task, at=worker.now())
    controls['stopped'] = False
    task['event']['league'] = 'NFL'
    assert not acquisition.authorized(worker, task, at=worker.now())


def test_guarded_page_keeps_paid_receipt_and_dispatch_clocks(tmp_path):
    async def scenario():
        worker, task, _, dispatched = setup(tmp_path)
        with storage_patches():
            result = await acquisition.acquire(worker, task)
        assert len(dispatched) == 1
        assert result['request_scope'] == dispatched[0]
        assert result['dispatch_at'] < result['received_at'] == result['known_at']
        assert result['acquisition']['charged_objects'] == 1
        assert result['acquisition']['original_response']['state'] == 'retained'
        state = worker.ledger.status(worker.window_id)
        assert (state['charged'],state['held'],state['interrupted']) == (1,0,0)
        assert not worker.experiment_late_waiting
    asyncio.run(scenario())


def managed_worker(tmp_path, worker, observation, *, now=None):
    service = SimpleNamespace(config=worker.service.config, dispatch=True, globally_stopped=False,
                              paused_sources=set())
    return SportsGameOddsWorker(service, key_loader=lambda: 'fixture-key', usage_reader=observation,
        transport=worker.transport, ledger_path=tmp_path/'managed.sqlite3',
        study_path=tmp_path/'study.sqlite3', now=now or worker.now)


@pytest.mark.parametrize('case, fact', [
    ('insufficient_report', 'provider_usage_required_interval_missing'),
    ('changed_limit', 'usage_limit_does_not_match_active_window'),
    ('changed_reset', 'usage_reset_does_not_match_active_window'),
    ('unreported_zero', 'provider_usage_below_ledger_floor'),
])
def test_protected_usage_callback_refusals_leave_no_paid_attempt(tmp_path, case, fact):
    async def scenario():
        fixture, task, _, dispatched = setup(tmp_path)
        original = dict(limit=100000, used=40, requests_per_minute=50, reset_at=None, at=fixture.now())
        observation = AsyncMock(return_value=original)
        worker = managed_worker(tmp_path, fixture, observation)
        # The unreported-zero case must be outside the authorized reset interval.
        local_day = fixture.now().astimezone(OPERATING_TIMEZONE).day
        worker.expected_reset_day = 5 if local_day <= 4 else 1
        await worker.initialize()
        if case == 'insufficient_report':
            async def read_incomplete(_):
                return parse_usage(b'{"success":true,"data":{"isActive":true,"rateLimits":{}}}', fixture.now())
            worker.usage_reader = read_incomplete
        elif case == 'changed_limit':
            observation.return_value = dict(original, limit=200000)
        elif case == 'changed_reset':
            observation.return_value = dict(original, reset_at=fixture.now()+timedelta(days=7))
        else:
            observation.return_value = dict(original, used=0, intervals={'per-month': dict(
                max_objects=100000, used_objects=0, used_requests=0)})
        with storage_patches(), pytest.raises(acquisition.CheckpointUnavailable) as blocked:
            await acquisition.acquire(worker, task)
        error = blocked.value
        assert str(error) == 'sgo_account_usage_unreconciled'
        assert error.details['timings']['usage_requested_at']
        assert 'usage_ready_at' not in error.details['timings']
        diagnostic = error.details['account_admission']
        assert diagnostic['fact'] == worker.metrics['account_admission']['fact'] == fact
        assert diagnostic['usage_observed_at'] == original['at'].isoformat()
        assert not error.dispatched and not dispatched
        with worker.ledger._connect() as db:
            assert db.execute('SELECT count(*) FROM sgo_object_reservation').fetchone()[0] == 0
            assert db.execute('SELECT count(*) FROM sgo_request_trace').fetchone()[0] == 0

    asyncio.run(scenario())


def test_verified_zero_during_protected_usage_reserves_the_new_window(tmp_path, monkeypatch):
    from app.collection import sportsgameodds_collector

    async def scenario():
        fixture, task, _, dispatched = setup(tmp_path)
        boundary = datetime(2026, 12, 12, 5, tzinfo=timezone.utc)
        current = [boundary-timedelta(seconds=5)]
        meter = [40]

        class FixtureClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return current[0]

        monkeypatch.setattr(sportsgameodds_collector, 'datetime', FixtureClock)

        async def observation(_):
            return dict(limit=100000, used=meter[0], requests_per_minute=50, reset_at=None,
                        at=FixtureClock.fromisoformat(current[0].isoformat()),
                        intervals={'per-month': dict(max_objects=100000,
                            used_objects=meter[0], max_requests=None, used_requests=None, reset_at=None)})

        worker = managed_worker(tmp_path, fixture, observation, now=lambda: current[0])
        worker.expected_reset_day = 12
        await worker.initialize()
        first_window = worker.window_id
        worker.ledger.reserve(first_window, 'prior-exposure', objects=3, now=current[0])
        worker.ledger.interrupt('prior-exposure', evidence='prior outcome unknown')
        prior, = worker.ledger.interruptions(first_window)
        meter[0] = 0
        current[0] = boundary + timedelta(seconds=4)
        with pytest.raises(RuntimeError, match='usage evidence'):
            await worker.dispatch_usage()
        current[0] += timedelta(seconds=61)
        start = (current[0]+timedelta(minutes=10)).isoformat()
        task = dict(task, target_at=current[0].isoformat(),
                    deadline_at=(current[0]+timedelta(seconds=60)).isoformat(),
                    event=dict(task['event'], starts_at=start))

        async def fetch(params, key):
            dispatched.append(params)
            current[0] += timedelta(seconds=1)
            body = json.dumps(dict(success=True, data=[dict(eventID='event', leagueID='NBA',
                status=dict(live=False, started=False, startsAt=start), odds={},
                teams=dict(home=dict(teamID='home', names=dict(long='Home')),
                           away=dict(teamID='away', names=dict(long='Away'))))])).encode()
            return PageResponse(200, body, current[0].isoformat(), None)

        worker.transport.fetch = fetch
        with storage_patches():
            result = await acquisition.acquire(worker, task)
        assert dispatched == [result['request_scope']]
        assert worker.window_id == worker.collector.window_id != first_window
        assert worker.ledger.status(worker.window_id)['charged'] == 1
        assert worker.ledger.status(first_window)['charged'] == 0
        assert worker.ledger.interruptions(worker.window_id) == [prior]
        assert result['acquisition']['original_response']['state'] == 'retained'
        assert result['acquisition']['charged_objects'] == 1

    asyncio.run(scenario())


def test_late_storage_runway_refusal_precedes_any_paid_request(tmp_path):
    from app.collection.current_storage_policy import SQL_BYTE_CAP, MIB

    async def scenario():
        worker, task, _, dispatched = setup(tmp_path)
        task['storage_reservation_bytes'] = 2 * MIB
        with (storage_patches(),
              patch('app.collection.current_storage_policy.sql_usage', return_value=SQL_BYTE_CAP - 10 * MIB),
              pytest.raises(acquisition.CheckpointUnavailable, match='research_sql_runway') as failure):
            await acquisition.acquire(worker, task)
        assert not failure.value.dispatched and not dispatched
        state = worker.ledger.status(worker.window_id)
        assert (state['charged'], state['held'], state['interrupted']) == (0, 0, 0)

    asyncio.run(scenario())


def test_checkpoint_ingress_revocation_leaves_scheduler_running(tmp_path):
    async def scenario():
        from app.collection.sportsgameodds_adapter import Page

        worker, task, _, _ = setup(tmp_path)
        event = dict(task['event'], status={})
        page = Page((dict(event, event_id='event'),), (), None, 'a' * 64, pull_id='pull',
                    attempt_id='attempt', received_at=worker.now().isoformat())
        scheduler = acquisition.ExperimentAcquisition(worker.service)
        worker._publish = AsyncMock(side_effect=asyncio.CancelledError)

        await scheduler._publish_checkpoint_working_page(worker, page, checkpoint='early')

        admission = worker.metrics['early_checkpoint_working_admission']
        assert (admission['state'], admission['reason']) == ('skipped', 'working_ingress_revoked')
        worker._publish.assert_awaited_once_with(page, include_alternates=True,
                                                  receipt_index=receipt_index(page), checkpoint=True)

    asyncio.run(scenario())


def test_delayed_receipt_is_paid_but_never_backdated_into_checkpoint(tmp_path):
    async def scenario():
        worker, task, _, dispatched = setup(tmp_path, latency=61)
        with storage_patches(), pytest.raises(acquisition.CheckpointUnavailable, match='response_after_deadline') as failure:
            await acquisition.acquire(worker, task)
        assert len(dispatched) == 1 and failure.value.dispatched
        assert failure.value.details['received_at'] > task['deadline_at']
        assert worker.ledger.status(worker.window_id)['charged'] == 1
        assert worker.ledger.status(worker.window_id)['held'] == 0
        assert not worker.experiment_late_waiting
    asyncio.run(scenario())


def test_delayed_early_receipt_reaches_working_writer_and_misses_research_deadline(tmp_path):
    async def scenario():
        worker, task, _, dispatched = setup(tmp_path, latency=61)
        task['checkpoint'] = 'early'
        worker._publish = AsyncMock(return_value={'ingress_returned_at': task['deadline_at']})
        scheduler = acquisition.ExperimentAcquisition(worker.service)
        with (storage_patches(), patch.object(scheduler, '_failed_turn', new_callable=AsyncMock) as fail):
            acquired = await acquisition.acquire(worker, task)
            await scheduler._complete_turn(worker, task, acquired)

        worker._publish.assert_awaited_once_with(acquired['page'], include_alternates=True,
                                                  receipt_index=receipt_index(acquired['page']), checkpoint=True)
        fail.assert_awaited_once()
        assert str(fail.await_args.args[2]) == 'experiment_response_after_deadline'
        assert len(dispatched) == 1 and worker.ledger.status(worker.window_id)['charged'] == 1

    asyncio.run(scenario())


def test_failed_pull_cleanup_preserves_paid_checkpoint_failure(tmp_path):
    async def scenario():
        worker, task, _, dispatched = setup(tmp_path, latency=61)
        with (storage_patches(), patch.object(acquisition, '_end_pull', side_effect=OSError('cleanup failed')),
              pytest.raises(acquisition.CheckpointUnavailable, match='experiment_response_after_deadline') as error):
            await acquisition.acquire(worker, task)
        assert error.value.dispatched and len(dispatched) == 1
        details = error.value.details
        assert details['dispatch_at'] and details['attempt_id']
        assert details['original_response']['state'] == 'retained'
        assert details['receipt_sha256'] == details['original_response']['receipt_sha256']
        assert worker.ledger.status(worker.window_id)['charged'] == 1

    asyncio.run(scenario())


def test_failed_pull_cleanup_preserves_cancellation_and_dispatch_clock(tmp_path):
    async def scenario():
        worker, task, _, _ = setup(tmp_path)
        original = asyncio.CancelledError('original cancellation')
        worker.transport.fetch = AsyncMock(side_effect=original)
        with (storage_patches(), patch.object(acquisition, '_end_pull', side_effect=OSError('cleanup failed')) as close,
              pytest.raises(asyncio.CancelledError) as cancelled):
            await acquisition.acquire(worker, task)
        assert cancelled.value is original
        pull, state, details = close.call_args.args
        assert (pull, state) == ('fixture-pull', 'cancelled')
        assert details['dispatch_at'] and details['request_scope']['eventIDs'] == 'event'
        assert cancelled.value.checkpoint_details['dispatch_at'] == details['dispatch_at']
        attempt, = worker.ledger.interruptions(worker.window_id)
        assert attempt['reserved'] == 1 and attempt['charged'] is None
        assert not worker.experiment_late_waiting

    asyncio.run(scenario())


def test_unexpected_transport_failure_records_safe_reason_and_keeps_the_hold(tmp_path, caplog):
    async def scenario():
        worker, task, _, _ = setup(tmp_path)
        sensitive = 'dsn=private-fixture.invalid request-token=private-fixture'
        worker.transport.fetch = AsyncMock(side_effect=OSError(sensitive))
        with (storage_patches(), patch.object(acquisition, '_end_pull') as close,
              pytest.raises(acquisition.CheckpointUnavailable) as raised):
            await acquisition.acquire(worker, task)
        pull, state, details = close.call_args.args
        assert (pull, state) == ('fixture-pull', 'failed')
        assert details['reason'] == 'experiment_acquisition_unexpected_failure'
        assert details['failure']['exception'] == 'OSError' and details['failure']['frames']
        assert raised.value.dispatched and details['dispatch_at']
        assert sensitive not in json.dumps(details) + str(raised.value) + caplog.text
        accounting = worker.ledger.status(worker.window_id)
        assert (accounting['held'], accounting['charged'], accounting['interrupted']) == (1, 0, 0)

    asyncio.run(scenario())


@pytest.mark.parametrize('revoke_at', [3,4])
def test_authority_revoked_after_usage_or_reservation_never_dispatches(tmp_path, revoke_at):
    async def scenario():
        worker, task, _, dispatched = setup(tmp_path)
        checks = 0
        def eligible(_task, at):
            nonlocal checks
            checks += 1
            return checks < revoke_at
        with storage_patches(), pytest.raises(acquisition.CheckpointUnavailable):
            await acquisition.acquire(worker, task, eligible=eligible)
        assert not dispatched
        state=worker.ledger.status(worker.window_id)
        assert (state['charged'],state['held'],state['interrupted']) == (0,0,0)
    asyncio.run(scenario())


@pytest.mark.parametrize('reserved_objects,reserved_requests', [(0, 0), (1, 0), (0, 3), (1, 3)])
def test_ordinary_dispatch_respects_actual_usage_independent_of_study_forecast(
    tmp_path, reserved_objects, reserved_requests
):
    async def scenario():
        worker, task, _, _ = setup(tmp_path)
        worker.experiment_reserved_objects = reserved_objects
        worker.experiment_reserved_requests = reserved_requests
        worker.ledger.reserve(worker.window_id, 'prior-cycle', objects=299, now=worker.now())
        worker.ledger.resolve('prior-cycle', charged=299, evidence='fixture prior cycle', now=worker.now())
        # The prior cycle already occupied one of the 50 request slots.
        for _ in range(46):
            worker.ledger.reserve_request('account', requests_per_minute=50, now=worker.now())
        before = worker.ledger.status(worker.window_id)
        capacity = worker.ledger.request_capacity(worker.window_id, now=worker.now())
        assert capacity['available'] == 3
        collector = ActivityCollector(worker, store=SimpleNamespace())
        job = dict(run={}, scope=dict(scope_start_at=worker.now().isoformat(), scope_end_at=None),
                   expires_at=worker.now() + timedelta(seconds=15), seen=set())
        worker._fetch = AsyncMock(return_value=SimpleNamespace(events=[dict(event_id='event')]))
        params = acquisition.request_scope(task)
        await collector.dispatch(job, params, {})
        assert job['seen'] == {'event'}
        # One object fits. A page of two must still stop before the transport.
        with pytest.raises(ActivityBudgetDelayed, match='operational_object_budget'):
            await collector.dispatch(job, dict(params, limit=2), {})
        worker._fetch.assert_awaited_once_with(params)
        assert before == worker.ledger.status(worker.window_id)
        assert capacity == worker.ledger.request_capacity(worker.window_id, now=worker.now())
    asyncio.run(scenario())


@pytest.mark.parametrize('checkpoint', ['early','outcome'])
def test_early_and_postgame_cannot_spend_the_last_reserved_late_object(tmp_path, checkpoint):
    async def scenario():
        worker, task, _, dispatched = setup(tmp_path)
        task['checkpoint'] = checkpoint
        if checkpoint == 'outcome':
            task['event']['starts_at'] = (worker.now()-timedelta(hours=3)).isoformat()
        worker.experiment_reserved_objects = 1
        worker.ledger.reserve(worker.window_id,'prior-cycle',objects=299,now=worker.now())
        worker.ledger.resolve('prior-cycle',charged=299,evidence='fixture prior cycle',now=worker.now())
        before=worker.ledger.status(worker.window_id)
        rate=worker.ledger.request_capacity(worker.window_id,now=worker.now())
        with storage_patches(), pytest.raises(acquisition.CheckpointUnavailable,match='operational_object_budget'):
            await acquisition.acquire(worker,task)
        assert not dispatched
        assert worker.ledger.status(worker.window_id) == before
        assert worker.ledger.request_capacity(worker.window_id,now=worker.now()) == rate
        # The late task consumes its own reserved allowance under the same cap.
        task['checkpoint']='late'
        task['event']['starts_at']=(worker.now()+timedelta(minutes=10)).isoformat()
        with storage_patches():
            await acquisition.acquire(worker,task)
        assert len(dispatched)==1
        assert worker.ledger.status(worker.window_id)['charged']==300
    asyncio.run(scenario())


@pytest.mark.parametrize('checkpoint', ['early','outcome'])
def test_early_and_postgame_preserve_imminent_late_request_rate_slot(tmp_path, checkpoint):
    async def scenario():
        worker,task,_,dispatched=setup(tmp_path)
        task['checkpoint']=checkpoint
        if checkpoint == 'outcome':
            task['event']['starts_at']=(worker.now()-timedelta(hours=3)).isoformat()
        worker.experiment_reserved_requests=1
        for _ in range(49):
            worker.ledger.reserve_request('account',requests_per_minute=50,now=worker.now())
        before=worker.ledger.status(worker.window_id)
        with storage_patches(), pytest.raises(acquisition.CheckpointUnavailable,match='checkpoint_rate_headroom'):
            await acquisition.acquire(worker,task)
        assert not dispatched and worker.ledger.status(worker.window_id)==before
        assert worker.ledger.request_capacity(worker.window_id,now=worker.now())['used']==49
        task['checkpoint']='late'
        task['event']['starts_at']=(worker.now()+timedelta(minutes=10)).isoformat()
        with storage_patches():
            await acquisition.acquire(worker,task)
        assert len(dispatched)==1
        assert worker.ledger.request_capacity(worker.window_id,now=worker.now())['used']==50
        assert worker.ledger.status(worker.window_id)['charged']==1
    asyncio.run(scenario())


def test_ordinary_and_experiment_requests_share_one_owned_slot(tmp_path):
    async def scenario():
        from app.collection.sportsgameodds_worker import SportsGameOddsWorker
        worker, task, _, dispatched = setup(tmp_path)
        entered, release = asyncio.Event(), asyncio.Event()
        async def ordinary(_params):
            entered.set()
            await release.wait()
            return 'ordinary'
        worker._fetch_owned = ordinary
        normal = asyncio.create_task(SportsGameOddsWorker._fetch(worker, {}))
        await entered.wait()
        with storage_patches():
            checkpoint = asyncio.create_task(acquisition.acquire(worker, task))
            await asyncio.sleep(0)
            assert worker.experiment_late_waiting and not dispatched
            release.set()
            assert await normal == 'ordinary'
            assert (await checkpoint)['page'].events[0]['event_id'] == 'event'
        assert len(dispatched) == 1
    asyncio.run(scenario())


def test_source_metadata_failure_cannot_starve_already_due_checkpoint(tmp_path):
    async def scenario():
        worker, task, _, _ = setup(tmp_path)
        worker.service.workers = {'sportsgameodds':worker}
        scheduler = acquisition.ExperimentAcquisition(worker.service)
        acquired = dict(page='paid-page')
        with patch.object(scheduler,'_pressure',return_value=dict(windows={},objects=0,requests=0)), \
                patch.object(scheduler,'_prepare',side_effect=ValueError('bad source metadata')), \
                patch.object(scheduler,'_claim',return_value=task), \
                patch.object(scheduler,'_finish',return_value=dict(state='captured')), \
                patch.object(acquisition,'acquire',AsyncMock(return_value=acquired)):
            await scheduler.tick()
        assert scheduler.progress['last_saved']['state'] == 'captured'
        assert scheduler.progress['discovery_reason'] == 'experiment_acquisition_unexpected_failure'
        assert not worker.page_in_progress and not worker.experiment_late_waiting
    asyncio.run(scenario())


@pytest.mark.parametrize('phase_flag', ['started','live','ended','completed','finalized','cancelled'])
def test_actual_started_or_closed_response_cannot_be_a_pregame_checkpoint(tmp_path, phase_flag):
    async def scenario():
        from app.collection.background_work import BackgroundWork
        from app.research import experiment
        worker,task,_,_=setup(tmp_path,source_flags={phase_flag:True})
        with storage_patches():
            acquired=await acquisition.acquire(worker,task)
        # The source's event-ID query can ignore phase/start filters. The
        # contradictory lifecycle comes from the actual retained response.
        scheduler=acquisition.ExperimentAcquisition(worker.service,connector=lambda:nullcontext(SimpleNamespace(transaction=nullcontext)))
        memory=BackgroundWork(sampler=lambda:64*1024*1024)
        with patch('app.collection.background_work.BACKGROUND',memory), \
                patch.object(experiment,'discover') as discover, \
                patch('app.research.ev_movement.build_snapshot',side_effect=AssertionError('post-start math ran')):
            with pytest.raises(acquisition.CheckpointUnavailable,match='response_not_pregame') as failure:
                scheduler._finish(worker,task,acquired)
        assert failure.value.dispatched and discover.call_count == 1
        assert worker.ledger.status(worker.window_id)['charged'] == 1
    asyncio.run(scenario())
