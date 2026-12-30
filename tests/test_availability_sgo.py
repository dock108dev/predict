"""One isolated, real reservation ledger and a fake provider. No paid requests."""
import asyncio
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.collection import availability_sgo as sgo
from app.collection.sportsgameodds_ledger import ObjectLedger
from app.collection.sportsgameodds_transport import PageResponse
from app.collection.sportsgameodds_worker import SportsGameOddsWorker
from app.comparison.sgo_reference import BEST_BOOKS
from tests.test_availability_sportsbook import body
from tests.test_sportsgameodds_collector import interval, run_async


def now():
    return datetime.now(timezone.utc)


async def setup(tmp_path):
    service = SimpleNamespace(workers={}, globally_stopped=False, dispatch=True, paused_sources=set(),
                              config=dict(enabled=True, aggregate_provider='sportsgameodds', sports=['NBA']))
    usage = dict(limit=100000, used=30000, requests_per_minute=50, reset_at=None, intervals={})
    args = dict(event_id='game', league='NBA', starts_at=now()+timedelta(hours=2),
                deadline=now()+timedelta(seconds=5), allowed=AsyncMock(return_value=None))

    async def respond(params, key):
        at = now()
        return PageResponse(200, body(at, kickoff=args['starts_at']), at.isoformat(), None)

    worker = SportsGameOddsWorker(service, ledger_path=tmp_path/'ledger', study_path=tmp_path/'study',
                                  key_loader=lambda: 'test-key', transport=SimpleNamespace(fetch=AsyncMock(side_effect=respond)),
                                  usage_reader=AsyncMock(side_effect=lambda _: dict(usage, at=now())))
    service.workers['sportsgameodds'] = worker
    await worker.initialize()
    worker.usage_reader.reset_mock()
    return worker, args, usage


@run_async
async def test_paid_event_scope_receipt_and_no_dashboard_publication(tmp_path):
    worker, args, _ = await setup(tmp_path)
    before = now()
    evidence, page = await sgo.fetch(worker.service, **args)
    params, _ = worker.transport.fetch.call_args.args
    assert params == dict(worker.params(event_ids=['game'], include_alternates=True),
                          bookmakerID=','.join(BEST_BOOKS))
    assert params['limit'] == 1 and params['includeOpposingOdds'] and params['includeAltLines']
    assert evidence['status'] == 'received' and evidence['reason'] is None
    assert evidence['request_id'] == page.attempt_id and evidence['credits'] == 1
    assert evidence['requested_at'] == page.request_started_at
    assert evidence['received_at'] == page.received_at
    assert before <= datetime.fromisoformat(page.request_started_at) <= datetime.fromisoformat(page.received_at)
    assert evidence['receipt_sha256'] == page.receipt_sha256
    assert {q['line'] for q in page.quotes} == {'7.5', '8.5'}
    assert {q['side'] for q in page.quotes} == {'over', 'under'}
    assert worker.ledger.rolling_objects(worker.window_id, since=before, lane='availability') == 1
    assert worker.ledger.working_publication() is None and not worker.pending_publication
    assert not worker.events and not worker.request_lock.locked() and not worker.page_in_progress
    worker.transport.fetch.assert_awaited_once()
    assert 'test-key' not in json.dumps(evidence)


@pytest.mark.parametrize('schedule', ['working', 'discovery', 'already_due', 'no_slack', 'moves_under_lock'])
@run_async
async def test_independent_request_only_uses_measured_whole_turn_slack(tmp_path, schedule):
    worker, args, usage = await setup(tmp_path)
    first, _ = await sgo.fetch(worker.service, **args)
    usage['used'] += 1
    args['deadline'] = now() + timedelta(seconds=5)
    due = now() + timedelta(seconds=4)
    if schedule == 'discovery':
        worker.metrics['next_refresh_at'] = due.isoformat()
    else:
        if schedule == 'already_due':
            due = now() - timedelta(milliseconds=655)
        elif schedule == 'no_slack':
            due = now() + timedelta(milliseconds=100)
        worker.quote_lane['next_working_check_at'] = due.isoformat()
    if schedule == 'moves_under_lock':
        async def freeze():
            assert worker.request_lock.locked()
            worker.quote_lane['next_working_check_at'] = now().isoformat()
        args['freeze'] = freeze
    proof, page = await sgo.fetch(worker.service, **args)
    if schedule in ('working', 'discovery'):
        assert page and proof['request_id'] != first['request_id']
        slot = proof['before_scheduled_turn']
        assert slot['stage'] == 'recheck' and slot['scheduled'][schedule] == due.isoformat()
        assert slot['deadline'] == args['deadline'].isoformat()
        assert slot['required_seconds'] == first['turn_seconds'] + sgo.HANDOFF_SECONDS
        assert worker.transport.fetch.await_count == 2
    else:
        assert not page and proof['reason'] == 'sgo_ordinary_busy'
        gate = proof['reader_gate']
        assert gate['schedule_state']['working'] == ('future' if schedule == 'no_slack' else 'due')
        assert gate['stage'] == ('recheck' if schedule == 'moves_under_lock' else 'entry')
        assert not worker.ledger.holds(worker.window_id)
        worker.transport.fetch.assert_awaited_once()


@pytest.mark.parametrize(('change', 'reason'), [
    ('stopped', 'stopped'), ('pause', 'source_paused'), ('cutoff', 'deadline_expired'),
    ('not_scheduled', 'sgo_game_started'), ('scope', 'sgo_out_of_scope'), ('queued', 'sgo_ordinary_busy'),
    ('locked', 'sgo_request_in_flight'), ('checkpoint', 'sgo_checkpoint_due'),
    ('storage', 'stopped'), ('multiple', 'sgo_event_id_invalid'), ('pending', 'sgo_ordinary_busy'),
    ('discovery_due', 'sgo_ordinary_busy'), ('working_due', 'sgo_ordinary_busy')])
@run_async
async def test_refuse_before_meter_read(tmp_path, change, reason):
    worker, args, _ = await setup(tmp_path)
    if change == 'stopped':
        worker.service.globally_stopped = True
    elif change == 'pause':
        worker.service.paused_sources.add('sportsgameodds')
    elif change == 'cutoff':
        args['deadline'] = now()
    elif change == 'not_scheduled':
        args['starts_at'] = now()
    elif change == 'scope':
        args['league'] = 'NFL'
    elif change == 'queued':
        worker.metrics['manual_reference_refresh'] = dict(state='queued')
    elif change == 'locked':
        await worker.request_lock.acquire()
    elif change == 'checkpoint':
        worker.experiment_late_windows = [(now()+timedelta(seconds=30), now()+timedelta(seconds=60))]
    elif change == 'storage':
        worker.request_storage_interval()
    elif change == 'multiple':
        args['event_id'] = 'game,another'
    elif change == 'pending':
        worker.pending_publication = {'pending': True}
    elif change == 'discovery_due':
        worker.metrics['next_refresh_at'] = args['deadline'].isoformat()
    elif change == 'working_due':
        worker.quote_lane['next_working_check_at'] = args['deadline'].isoformat()
    evidence, page = await sgo.fetch(worker.service, **args)
    assert page is None and evidence['status'] == 'unverified' and evidence['reason'] == reason
    assert evidence['request_id'] is None and evidence['credits'] == 0
    worker.transport.fetch.assert_not_awaited()
    worker.usage_reader.assert_not_awaited()


@pytest.mark.parametrize('reason', ['stopped', 'source_paused'])
@run_async
async def test_final_durable_control_recheck_releases_only_own_unsent_reservation(tmp_path, reason):
    worker, args, _ = await setup(tmp_path)
    args['allowed'].side_effect = [None, reason]
    evidence, page = await sgo.fetch(worker.service, **args)
    assert page is None and evidence['credits'] == 0 and evidence['reason'] == reason
    with sqlite3.connect(worker.ledger.path) as db:
        assert db.execute('SELECT status,charged FROM sgo_object_reservation').fetchall() == [('resolved', 0)]
    worker.transport.fetch.assert_not_awaited()


@pytest.mark.parametrize(('change', 'reason'), [
    ('empty', 'sgo_event_missing'), ('id', 'sgo_event_mismatch'), ('start', 'sgo_event_mismatch'),
    ('live', 'sgo_event_unavailable'), ('cancelled', 'sgo_event_unavailable')])
@run_async
async def test_bad_event_is_paid_but_cannot_verify(tmp_path, change, reason):
    worker, args, _ = await setup(tmp_path)
    data = json.loads(body(now(), kickoff=args['starts_at']))
    event = data['data'][0]
    if change == 'empty':
        data['data'] = []
    elif change == 'id':
        event['eventID'] = 'other'
    elif change == 'start':
        event['status']['startsAt'] = (args['starts_at']+timedelta(minutes=1)).isoformat()
    else:
        event['status'][change] = True
    raw = json.dumps(data).encode()
    worker.transport.fetch.side_effect = lambda *_: PageResponse(200, raw, now().isoformat(), None)
    evidence, page = await sgo.fetch(worker.service, **args)
    assert page is None and evidence['reason'] == reason and evidence['credits'] == 1
    assert evidence['receipt_sha256'] == sha256(raw).hexdigest()
    assert worker.ledger.status(worker.window_id)['charged'] == 1


@pytest.mark.parametrize(('status', 'reason'), [
    (429, 'sgo_provider_rate_limited'), (503, 'sgo_http_error'), (200, 'sgo_invalid_response')])
@run_async
async def test_unsettled_refusal_retains_exposure_and_rate_limit(tmp_path, status, reason):
    worker, args, _ = await setup(tmp_path)
    worker.transport.fetch.side_effect = lambda *_: PageResponse(status, b'bad', now().isoformat(), 90)
    evidence, page = await sgo.fetch(worker.service, **args)
    assert page is None and evidence['reason'] == reason and evidence['credits'] is None
    assert evidence['request_id'] and evidence['requested_at'] and evidence['http_status'] == status
    assert worker.ledger.status(worker.window_id)['interrupted'] == 1
    if status == 429:
        blocked, _ = await sgo.fetch(worker.service, **args)
        assert blocked['reason'] == reason and blocked['credits'] == 0
        assert blocked['retry_at'] == evidence['retry_at']
    worker.transport.fetch.assert_awaited_once()


@pytest.mark.parametrize('stage', ['usage', 'request'])
@run_async
async def test_timeout_preserves_uncertainty_only_after_dispatch(tmp_path, stage):
    worker, args, _ = await setup(tmp_path)

    async def stalled(*_):
        await asyncio.Event().wait()

    if stage == 'usage':
        worker.usage_reader.side_effect = stalled
    else:
        worker.transport.fetch.side_effect = stalled
    args['deadline'] = now()+timedelta(milliseconds=300)
    evidence, page = await sgo.fetch(worker.service, **args)
    assert page is None and not worker.request_lock.locked() and not worker.page_in_progress
    assert worker.ledger.status(worker.window_id)['interrupted'] == int(stage == 'request')
    assert evidence['credits'] == (None if stage == 'request' else 0)
    assert evidence['reason'] == ('sgo_timeout' if stage == 'request' else 'deadline_expired')


@pytest.mark.parametrize(('remaining', 'reason'), [(0, 'sgo_provider_interval_limit'),
                                                    (1, 'sgo_protected_checkpoint_headroom')])
@run_async
async def test_provider_interval_preserves_next_ordinary_request(tmp_path, remaining, reason):
    worker, args, usage = await setup(tmp_path)
    usage['intervals']['per-minute'] = interval(requests=50, used_requests=50-remaining)
    evidence, _ = await sgo.fetch(worker.service, **args)
    assert evidence['reason'] == reason and evidence['credits'] == 0
    worker.transport.fetch.assert_not_awaited()


@run_async
async def test_reservations_and_normal_capacity_take_priority(tmp_path):
    worker, args, _ = await setup(tmp_path)
    worker.experiment_reserved_requests = 49
    blocked, _ = await sgo.fetch(worker.service, **args)
    assert blocked['reason'] == 'sgo_request_headroom'
    worker.experiment_reserved_requests = 0
    worker.experiment_reserved_objects = 298
    blocked, _ = await sgo.fetch(worker.service, **args)
    assert blocked['reason'] == 'operational_object_budget'
    worker.experiment_reserved_objects = 0
    worker.ledger.reserve(worker.window_id, 'ordinary', objects=2, now=now())
    blocked, _ = await sgo.fetch(worker.service, **args)
    assert blocked['reason'] == 'sgo_account_reservation_pending'
    assert worker.ledger.status(worker.window_id)['held'] == 2
    worker.transport.fetch.assert_not_awaited()
    worker.usage_reader.assert_not_awaited()


@pytest.mark.parametrize(('prior', 'minutes', 'reason'), [
    (7, 10, None), (8, 10, 'sgo_verification_cycle_budget'),
    (315, 20, None), (316, 20, 'sgo_verification_daily_budget')])
def test_study_caps_survive_restart_and_include_uncertain_exposure(tmp_path, prior, minutes, reason):
    # 95,000 account target / 30 = 3,166 planned per day. Study share is 316.
    at = datetime(2026, 12, 23, 20, tzinfo=timezone.utc)
    ledger = ObjectLedger(tmp_path/'ledger')
    ledger.create_window('account:old', limit=100000, initial_used=0, reserve=5000, requests_per_minute=50)
    ledger.create_window('account:new', limit=100000, initial_used=0, reserve=5000, requests_per_minute=50)
    earlier = at - timedelta(minutes=minutes)
    # Aggregate history into synthetic reservations. One interrupted study
    # request also costs headroom. Ordinary usage only counts against totals.
    count = prior - 1
    while count:
        size = min(count, 100)
        ledger.reserve('account:old', str(count), objects=size, now=earlier,
                       request=dict(eventIDs='game', limit=size, oddID='points-all-game-ou-over'),
                       usage=dict(used=0, at=earlier), lane='availability')
        ledger.resolve(str(count), charged=size, now=earlier, evidence='settled')
        count -= size
    ledger.reserve('account:old', 'ordinary', objects=15, now=earlier)
    ledger.resolve('ordinary', charged=15, now=earlier, evidence='settled')
    ledger.reserve('account:old', 'interrupted', objects=1, now=earlier,
                   request=dict(eventIDs='game', limit=1, oddID='points-all-game-ou-over'),
                   usage=dict(used=0, at=earlier), lane='availability')
    worker = SportsGameOddsWorker(SimpleNamespace(), ledger_path=tmp_path/'ledger', transport=SimpleNamespace())
    worker.expected_reset_day = None
    worker.window_id = 'account:new'
    worker.ledger = ObjectLedger(worker.ledger_path)
    assert worker.ledger.recover_interrupted('account', now=at, minimum_age=60) == 1
    assert worker.ledger.rolling_objects(worker.window_id, since=earlier, include_since=True) == prior+15
    if reason:
        with pytest.raises(sgo.Blocked, match=reason):
            sgo._admit(worker, at)
    else:
        sgo._admit(worker, at)


@run_async
async def test_cancellation_after_dispatch_keeps_charge_and_releases_shared_slot(tmp_path):
    worker, args, _ = await setup(tmp_path)
    started = asyncio.Event()

    async def slow(*_):
        started.set()
        await asyncio.Event().wait()

    worker.transport.fetch.side_effect = slow
    task = asyncio.create_task(sgo.fetch(worker.service, **args))
    await asyncio.wait_for(started.wait(), timeout=2)
    blocked, _ = await sgo.fetch(worker.service, **args)
    assert blocked['reason'] == 'sgo_request_in_flight'
    task.cancel()
    with pytest.raises(sgo.Interrupted) as interrupted:
        await task
    evidence = interrupted.value.evidence
    assert evidence['reason'] == 'collector_interrupted' and evidence['credits'] is None
    assert evidence['request_id'] and evidence['requested_at'] and not evidence['received_at']
    assert worker.ledger.status(worker.window_id)['interrupted'] == 1
    assert not worker.request_lock.locked() and not worker.page_in_progress
    worker.transport.fetch.assert_awaited_once()


@pytest.mark.parametrize('study_active', [True, False])
@pytest.mark.parametrize('minutes_to_start, elapsed', [(120, 60), (45, 3)])
@run_async
async def test_study_receipt_preserves_ordinary_due_turn(tmp_path, study_active, minutes_to_start, elapsed):
    from app.collection.activity_collector import ActivityCollector
    from app.collection.activity_mode import project
    from app.collection.native_reference_refresh import NativeReferenceRefresh
    from tests.test_availability_sportsbook import fresh_page

    worker, args, _ = await setup(tmp_path)
    worker.service.activity_mode_enabled = True
    at = now()
    args['starts_at'] = at + timedelta(minutes=minutes_to_start)
    status = project(None, at=at)
    worker.events['game'] = dict(league='NBA', phase='pregame', starts_at=args['starts_at'].isoformat(),
                                 received_at=(at-timedelta(minutes=elapsed)).isoformat())
    worker._fetch = AsyncMock(return_value=fresh_page(at, kickoff=args['starts_at']))
    refresh = NativeReferenceRefresh(worker)
    collector = ActivityCollector(worker, refresh_references=refresh)
    collector.status = AsyncMock(return_value=status)
    collector.initialized = True
    collector.last_monitor_slot = at
    if study_active:
        started, finish = asyncio.Event(), asyncio.Event()
        respond = worker.transport.fetch.side_effect

        async def slow(*args):
            started.set()
            await finish.wait()
            return await respond(*args)

        worker.transport.fetch.side_effect = slow
        task = asyncio.create_task(sgo.fetch(worker.service, **args))
        await asyncio.wait_for(started.wait(), timeout=2)
        await collector.tick()
        assert collector.planned_at is None
        assert not await refresh(status)
        assert not refresh.attempted and not refresh.next_scan
        worker._fetch.assert_not_awaited()
        finish.set()
        evidence, _ = await task
        assert evidence['credits'] == 1
    await collector.tick()
    assert collector.poll_plan['available'] > 0 and 'game' in refresh.attempted
    worker._fetch.assert_awaited_once()
    assert worker.metrics['dashboard_reference_refresh']['state'] == 'ready'


@run_async
async def test_extra_event_charge_retains_provider_hold_and_blocks_followup(tmp_path):
    worker, args, _ = await setup(tmp_path)
    data = json.loads(body(now(), kickoff=args['starts_at']))
    data['data'].append(dict(data['data'][0], eventID='extra'))
    worker.transport.fetch.side_effect = lambda *_: PageResponse(200, json.dumps(data).encode(), now().isoformat(), None)
    result, page = await sgo.fetch(worker.service, **args)
    assert page is None and result['reason'] == 'sgo_credit_overrun' and result['credits'] == 2
    status = worker.ledger.status(worker.window_id)
    assert status['paused'] and status['held'] == 2
    blocked, _ = await sgo.fetch(worker.service, **args)
    assert blocked['reason'] == 'sgo_account_reservation_pending'
    worker.transport.fetch.assert_awaited_once()


@run_async
async def test_ninth_check_is_locally_blocked_before_any_network_activity(tmp_path):
    worker, args, usage = await setup(tmp_path)
    request_ids = set()
    for _ in range(8):
        result, _ = await sgo.fetch(worker.service, **args)
        request_ids.add(result['request_id'])
        assert result['credits'] == 1
        usage['used'] += 1
    blocked, _ = await sgo.fetch(worker.service, **args)
    assert blocked['reason'] == 'sgo_verification_cycle_budget'
    assert blocked['request_id'] is None and blocked['credits'] == 0
    assert worker.transport.fetch.await_count == worker.usage_reader.await_count == len(request_ids) == 8


@pytest.mark.parametrize('stop', [False, True])
@run_async
async def test_weak_hint_uses_last_preflight_only_after_a_real_attempt(tmp_path, stop):
    worker, args, usage = await setup(tmp_path)
    account = worker.window_id.split(':', 1)[0]

    async def refresh(_):
        # The initial sample is empty. Consume other slots during metering.
        for _ in range(9):
            worker.ledger.reserve_request(account, requests_per_minute=50, now=now())
        return dict(usage, at=now())

    worker.usage_reader.side_effect = refresh
    args['freeze'] = AsyncMock(return_value='stopped' if stop else None)
    evidence, page = await sgo.fetch(worker.service, **args, markets=True)
    if stop:
        assert not page and evidence['reason'] == 'stopped'
        assert not sgo.defer_weak(worker.service)
        worker.transport.fetch.assert_not_awaited()
    else:
        assert page and evidence['credits'] == 1
        assert sgo.defer_weak(worker.service)
        assert worker.availability_rate_hint[2] == worker.ledger.request_capacity(worker.window_id, now=now())
        worker.transport.fetch.assert_awaited_once()
        # A qualifying comparison retains its ordinary admission rights.
        assert sgo._admit(worker, now(), markets=True)
    worker.usage_reader.assert_awaited_once()


@run_async
async def test_exact_event_with_next_cursor_costs_one_read_and_still_requires_complete_pairs(tmp_path):
    from app.comparison.availability_sportsbook import verify
    from tests.test_availability_sportsbook import detection

    worker, args, _ = await setup(tmp_path)
    at = args['starts_at'] - timedelta(hours=2)
    frozen = detection(at)
    trigger = now()
    data = json.loads(body(at, kickoff=args['starts_at']))
    data['nextCursor'] = 'synthetic-page-token'
    raw = json.dumps(data).encode()
    worker.transport.fetch.side_effect = lambda *_: PageResponse(200, raw, now().isoformat(), None)
    evidence, page = await sgo.fetch(worker.service, **args)
    assert evidence['status'] == 'received', evidence['reason']
    assert page.next_cursor == data['nextCursor']
    result = verify(frozen, page, trigger_at=trigger, at=now(), evidence=evidence)
    assert result['status'] == 'confirmed' and result['price_change'] == 'unchanged', result['reason']
    assert len(result['reference']['required_input_prices']) == 4
    assert evidence['credits'] == worker.ledger.status(worker.window_id)['charged'] == 1
    worker.transport.fetch.assert_awaited_once()


@run_async
async def test_reader_traces_overlapping_gates_without_delaying_later_claims(tmp_path):
    from app.collection import runtime_work
    worker, args, _ = await setup(tmp_path)
    watch = sgo.ReaderWatch()
    worker.collection_run = {'private': 'unexported'}
    worker.pending_publication = {'private': 'unexported'}
    worker.metrics['manual_reference_refresh'] = dict(state='running')
    worker.metrics['next_refresh_at'] = args['deadline'].isoformat()
    worker.quote_lane['next_working_check_at'] = args['deadline'].isoformat()
    worker.page_in_progress = True
    await worker.request_lock.acquire()
    proof, page = await sgo.fetch(worker.service, **args, watch=watch)
    gate = proof['reader_gate']
    assert page is None and gate['flags'] == [
        'collection', 'pending_publication', 'manual_running', 'discovery_due', 'working_due',
        'request_lock', 'page_in_progress']
    assert gate['scheduled']['working'] == gate['deadline']
    assert 0 < gate['remaining_ms'] <= 5000
    assert 'unexported' not in json.dumps(proof)
    worker.collection_run = worker.pending_publication = None
    worker.metrics['manual_reference_refresh'] = None
    worker.metrics['next_refresh_at'] = worker.quote_lane['next_working_check_at'] = None
    worker.page_in_progress = False
    second, _ = await sgo.fetch(worker.service, **args, watch=watch)
    assert second['reader_gate']['flags'] == ['request_lock']
    worker.request_lock.release()
    await asyncio.wait_for(asyncio.gather(*watch.tasks), timeout=1)
    traces = runtime_work.prepare(worker.service, None, {}, {})['diagnostics']['availability_reader_traces']
    assert len(traces) == 2
    for proof, trace in zip((proof, second), traces, strict=True):
        assert trace['trace_id'] == proof['reader_gate']['trace_id']
        assert trace['state'] == 'reader_clear' and trace['samples'] >= 1
        assert 0 < trace['remaining_ms'] < proof['reader_gate']['remaining_ms']
        assert 'first_clear_at' not in proof['reader_gate']
        assert proof['credits'] == 0
    worker.transport.fetch.assert_not_awaited()
    worker.usage_reader.assert_not_awaited()
    await watch.close()


@pytest.mark.parametrize('change', ['stopped', 'source_paused', 'deadline_expired', 'interrupted'])
@run_async
async def test_reader_watch_stops_at_controls_or_deadline(tmp_path, change):
    worker, args, _ = await setup(tmp_path)
    watch = sgo.ReaderWatch()
    worker.pending_publication = True
    if change == 'deadline_expired':
        args['deadline'] = now() + timedelta(milliseconds=30)
    evidence, _ = await sgo.fetch(worker.service, **args, watch=watch)
    assert evidence['reason'] == 'sgo_ordinary_busy'
    await asyncio.sleep(0)
    if change == 'stopped':
        worker.service.globally_stopped = True
    elif change == 'source_paused':
        worker.service.paused_sources.add('sportsgameodds')
    elif change == 'interrupted':
        await watch.close()
    await asyncio.wait_for(asyncio.gather(*watch.tasks), timeout=1)
    trace, = worker.metrics['availability_reader_traces']
    assert trace['state'] == change and trace['first_clear_at'] is None
    worker.transport.fetch.assert_not_awaited()
    worker.usage_reader.assert_not_awaited()


@run_async
async def test_reader_replay_protects_ordinary_and_future_study_calls_and_individual_deadlines(tmp_path, monkeypatch):
    from app.collection import availability_worker as owner
    from scripts.replay_availability_reader import replay

    worker, args, _ = await setup(tmp_path)
    worker.pending_publication = True
    watch = sgo.ReaderWatch()
    at = now()
    original = dict(row=dict(league='NBA'), game_link=dict(sgo_event_id='game', sgo_start=args['starts_at']))
    group = [dict(venue='kalshi', original=original, committed_at=at-timedelta(seconds=age),
                  deadline=at+timedelta(seconds=5)) for age in (4, 0)]
    received = []
    monkeypatch.setattr(owner.jobs, 'allowed', lambda *a, **kw: None)
    monkeypatch.setattr(owner.checks, 'save', lambda db, job, leg, value: received.append(value))
    await owner.verify_event(None, SimpleNamespace(closed=False, allowed=lambda _: True, now=now),
                             worker.service, group, watch)
    assert len(received) == 2 and received[0]['reader_gate']['member_remaining_ms'] <= 1000
    assert received[0]['reader_gate']['trace_id'] == received[1]['reader_gate']['trace_id']
    worker.pending_publication = None
    await asyncio.wait_for(asyncio.gather(*watch.tasks), timeout=1)
    traces = worker.metrics['availability_reader_traces']
    members = [dict(sportsbook=r, exchange=dict(timely=True, disposition='confirmed')) for r in received]
    def simulate(*requests):
        return replay(members, traces*2, requests, 2113)['counts']

    assert simulate() == dict(hypothetical_requests=1, on_time_members=1, on_time_exchange_passes=1)
    opening = datetime.fromisoformat(traces[0]['first_clear_at'])
    def call(offset, lane='availability', charge=1):
        start = opening + timedelta(seconds=offset)
        return dict(start=start, end=start+timedelta(seconds=.2), lane=lane,
                    charged=charge, reserved=1, reserved_at=start)

    assert simulate(call(1, 'ordinary')) == dict(ordinary_starts_at_risk=1, ordinary_delay_avoided_ms=1113)
    assert simulate(call(1)) == dict(study_starts_at_risk=1)
    prior = [call(-i) for i in range(1, 8)]
    assert simulate(*prior, call(10)) == dict(later_study_credit_conflicts=1)
    assert simulate(*prior, call(-10, charge=None)) == dict(cycle_full_groups=1)
    assert simulate(call(-1, 'ordinary') | {'end': None}) == dict(already_occupied=1)
    worker.transport.fetch.assert_not_awaited()


@run_async
async def test_reader_watch_bounds_bursts_and_fails_closed_during_storage(tmp_path):
    worker, args, _ = await setup(tmp_path)
    watch = sgo.ReaderWatch()
    worker.pending_publication = True
    for _ in range(sgo.TRACE_LIMIT + 1):
        proof, _ = await sgo.fetch(worker.service, **args, watch=watch)
    assert proof['reader_gate']['observation'] == 'capacity'
    assert len(watch.tasks) == sgo.TRACE_LIMIT
    worker.request_storage_interval()
    stopped, _ = await sgo.fetch(worker.service, **args, watch=watch)
    assert stopped['reason'] == 'stopped'
    assert 'storage_interval' in stopped['reader_gate']['flags']
    await asyncio.wait_for(asyncio.gather(*watch.tasks), timeout=1)
    assert len(worker.metrics['availability_reader_traces']) == sgo.TRACE_LIMIT
    assert all(t['state'] == 'stopped' for t in worker.metrics['availability_reader_traces'])
    worker.transport.fetch.assert_not_awaited()


async def working_page(worker):
    worker.quote_lane['next_working_check_at'] = now().isoformat()
    worker.page_in_progress = True
    await worker.request_lock.acquire()


@pytest.mark.parametrize(('change', 'reason'), [
    ('ready', None), ('paused', 'source_paused'), ('stop', 'stopped'),
    ('due', 'sgo_ordinary_busy'), ('held', 'sgo_account_reservation_pending'),
    ('last_credit', 'sgo_verification_cycle_budget'), ('quota', 'sgo_provider_interval_limit')])
@run_async
async def test_initial_working_page_handoff_rechecks_priority_and_authority(tmp_path, change, reason):
    worker, args, usage = await setup(tmp_path)
    if change == 'last_credit':
        for _ in range(sgo.STUDY_CYCLE_OBJECTS - 1):
            prior, _ = await sgo.fetch(worker.service, **args)
            assert prior['credits'] == 1
            usage['used'] += 1
        worker.transport.fetch.reset_mock()
        worker.usage_reader.reset_mock()
    await working_page(worker)
    if change == 'quota':
        usage['intervals']['per-minute'] = interval(requests=50, used_requests=50)
    if change == 'held':
        worker.ledger.reserve(worker.window_id, 'prior', objects=1, now=now())

    def finish():
        worker.page_in_progress = False
        worker.request_lock.release()
        worker.quote_lane['next_working_check_at'] = None
        if change == 'due':
            worker.metrics['next_refresh_at'] = args['deadline'].isoformat()
        if change == 'paused':
            worker.service.paused_sources.add('sportsgameodds')
        if change == 'stop':
            args['allowed'].return_value = 'stopped'

    asyncio.get_running_loop().call_soon(finish)
    evidence, page = await sgo.fetch(worker.service, **args)
    assert evidence['initial_reader_gate']['reason'] == 'sgo_ordinary_busy'
    assert evidence['reason'] == reason
    assert not worker.request_lock.locked()
    if change == 'ready':
        assert page and 'reader_gate' not in evidence
        assert evidence['credits'] == worker.ledger.status(worker.window_id)['charged'] == 1
        worker.transport.fetch.assert_awaited_once()
        worker.usage_reader.assert_awaited_once()
    else:
        assert not page and evidence['credits'] == 0 and evidence['request_id'] is None
        worker.transport.fetch.assert_not_awaited()
        if change != 'quota':
            worker.usage_reader.assert_not_awaited()


@pytest.mark.parametrize('change', ['busy', 'near_deadline', 'cancel'])
@run_async
async def test_handoff_leaves_an_unfinished_page_alone(tmp_path, change):
    worker, args, _ = await setup(tmp_path)
    await working_page(worker)
    if change == 'near_deadline':
        args['deadline'] = now() + timedelta(seconds=sgo.HANDOFF_SECONDS / 2)
    task = asyncio.create_task(sgo.fetch(worker.service, **args))
    if change == 'cancel':
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(sgo.Interrupted) as interrupted:
            await task
        assert interrupted.value.evidence['credits'] == 0
    else:
        evidence, page = await asyncio.wait_for(task, timeout=1)
        assert not page and evidence['reason'] == 'sgo_ordinary_busy'
        assert ('initial_reader_gate' in evidence) == (change == 'busy')
    assert worker.request_lock.locked() and worker.page_in_progress
    worker.transport.fetch.assert_not_awaited()
    worker.usage_reader.assert_not_awaited()


@run_async
async def test_reviewer_anchor_reconciles_uncertain_charge_without_inferring_a_dispatch(tmp_path):
    from app.storage.availability_checks import reviewer_pull_id
    from scripts.reconcile_market_opportunities import reservations

    worker, args, _ = await setup(tmp_path)
    keys = [dict(possible_pull_id=reviewer_pull_id('run',i), observation_id=str(i)) for i in (1,2)]
    worker.transport.fetch.side_effect = lambda *_: PageResponse(503,b'unavailable',now().isoformat(),None)
    evidence, page = await sgo.fetch(worker.service, **args, markets=True, pull_id=keys[1]['possible_pull_id'])
    assert page is None and evidence['request_id'] and evidence['credits'] is None
    # Simulate loss of the SQL reply after the account ledger was charged.
    attempts = [dict(id=str(i),sportsbook_request_id='',sportsbook_credits='') for i in (1,2)]
    audit = reservations(tmp_path/'ledger','run',keys,attempts)
    assert audit['unresolved_objects']==1 and not audit['unmatched_requests']
    row, = audit['reservations']
    assert row['anchor']=='2' and not row['linked_to_saved_request'] and row['status']=='interrupted'
    for attempt in attempts:
        attempt['sportsbook_request_id']=evidence['request_id']
    audit = reservations(tmp_path/'ledger','run',keys,attempts)
    assert audit['unresolved_objects']==1 and audit['reservations'][0]['linked_to_saved_request']
    assert not reservations(tmp_path/'ledger','unrelated',[],[])['reservations']
    worker.transport.fetch.assert_awaited_once()
