import asyncio
import json
import sqlite3
from functools import wraps
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.collection.current_policy import PregameWindowClosed
from app.collection.sportsgameodds_collector import (
    AccountAdmissionDelayed, DailyObjectPacing, GuardedPageCollector, RejectedCursor,
)
from app.collection.sportsgameodds_ledger import ObjectLedger
from app.collection.sportsgameodds_transport import PageResponse, TransportFailure

NOW = datetime(2026, 11, 10, 20, tzinfo=timezone.utc)
RESET = NOW + timedelta(days=10)
PARAMS = {'leagueID': 'NBA', 'oddID': 'points-home-game-ml-home', 'limit': 5}


def interval(*, requests='unlimited', used_requests=None, objects='unlimited', used_objects=None, reset_at=None):
    return dict(max_requests=requests, used_requests=used_requests,
                max_objects=objects, used_objects=used_objects, reset_at=reset_at)


def run_async(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))
    return wrapper


def setup(tmp_path, response):
    ledger = ObjectLedger(tmp_path / 'book.sqlite')
    ledger.create_window('w', limit=100, initial_used=10, reserve=10, reset_at=RESET, requests_per_minute=10)
    usage = AsyncMock(return_value={'used': 10, 'limit': 100, 'reset_at': RESET, 'requests_per_minute': 10, 'at': NOW})
    transport = SimpleNamespace(fetch=AsyncMock(return_value=response))
    collector = GuardedPageCollector(ledger, 'w', transport, controls=lambda: {'stopped': False, 'source_paused': False}, account_usage=usage)
    return collector, ledger, usage, transport


@run_async
async def test_slow_ordinary_request_releases_transport_and_keeps_unsettled_charge(tmp_path):
    c, ledger, _, transport = setup(tmp_path, None)
    cancelled = asyncio.Event()

    async def slow(*args):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    transport.fetch.side_effect = slow
    c.request_deadline = lambda: NOW + timedelta(milliseconds=20)
    with pytest.raises(TransportFailure, match='turn deadline'):
        await c.fetch(PARAMS, 'private', now=NOW)
    assert cancelled.is_set()
    status = ledger.status('w')
    assert (status['charged'], status['held'], status['interrupted']) == (0, 0, 5)


@run_async
async def test_returned_ordinary_page_settles_after_transport_deadline(tmp_path):
    c, ledger, _, _ = setup(tmp_path, PageResponse(200, b'{"success":true,"data":[]}', NOW.isoformat(), None))
    c.request_deadline = lambda: NOW + timedelta(milliseconds=20)

    async def retain(*args):
        await asyncio.sleep(.04)

    c.receipt_retainer = retain
    assert (await c.fetch(PARAMS, 'private', now=NOW)).received_at == NOW.isoformat()
    status = ledger.status('w')
    assert (status['charged'], status['held'], status['interrupted']) == (1, 0, 0)


@run_async
async def test_ordinary_planning_guard_does_not_spend_checkpoint_headroom(tmp_path):
    ledger = ObjectLedger(tmp_path / 'above-daily.sqlite')
    ledger.create_window('fixture', limit=100000, initial_used=79234, reserve=5000,
                         requests_per_minute=50)
    before = NOW - timedelta(hours=1)
    ledger.reserve('fixture', 'earlier-spend', objects=3680, now=before)
    ledger.resolve('earlier-spend', charged=3680, evidence='earlier actual usage', now=before)
    observed = dict(used=82914, limit=100000, reset_at=None, requests_per_minute=50, at=NOW)
    transport = SimpleNamespace(fetch=AsyncMock(return_value=PageResponse(
        200, b'{"success":true,"data":[]}', NOW.isoformat(), None)))
    controls = lambda: dict(stopped=False, source_paused=False)
    ordinary = GuardedPageCollector(ledger, 'fixture', transport, controls=controls,
        account_usage=AsyncMock(return_value=observed), plan_ordinary=True, protect_capacity=lambda: (1, 1))
    with pytest.raises(AccountAdmissionDelayed, match='sgo_ordinary_daily_planning_limit'):
        await ordinary.fetch(PARAMS, 'fixture-key', now=NOW)
    transport.fetch.assert_not_awaited()
    assert ledger.status('fixture')['available'] == 12086
    protected = GuardedPageCollector(ledger, 'fixture', transport, controls=controls,
        account_usage=AsyncMock(return_value=observed), pace_known_window=False)
    await protected.fetch(dict(eventIDs='fixture-event', limit=1, oddID=PARAMS['oddID']), 'fixture-key', now=NOW)
    transport.fetch.assert_awaited_once()
    assert ledger.status('fixture')['charged'] == 3681


@run_async
async def test_successful_empty_page_accounts_minimum(tmp_path):
    c, ledger, _, _ = setup(tmp_path, PageResponse(200, b'{"success":true,"data":[]}', NOW.isoformat(), None,
                                                   http_seconds=0.5))
    page = await c.fetch(PARAMS, 'private', now=NOW)
    assert not page.events
    assert page.http_seconds == 0.5
    assert ledger.status('w')['charged'] == 1
    assert ledger.status('w')['held'] == 0
    with sqlite3.connect(ledger.path) as db:
        assert db.execute('SELECT category, league FROM sgo_reservation_context').fetchall() == [('discovery', 'NBA')]
        assert db.execute('SELECT league, phase, objects FROM sgo_charge_breakdown').fetchall() == [('NBA', 'unknown', 1)]
        assert db.execute('''SELECT reservation_id,pull_id,transport_outcome,parse_state,item_count,item_locator
            FROM sgo_request_trace''').fetchall() == [
                (page.attempt_id, page.pull_id, 'received', 'valid_empty', 0, None)]
        assert page.pull_id != page.attempt_id


@run_async
async def test_identical_rejections_have_distinct_attempts_and_safe_parse_locator(tmp_path):
    payload = b'{"success":true,"data":[{}]}'
    collector, ledger, _, _ = setup(tmp_path, PageResponse(200, payload, NOW.isoformat(), None))
    collector.receipt_retainer = lambda *_: dict(state='not_retained', reason='receipt_count_cap')
    parent = None
    for _ in range(2):
        collector.parent_attempt_id = parent
        with pytest.raises(TransportFailure) as error:
            await collector.fetch(dict(PARAMS, limit=1), 'private', now=NOW, pull_id='fixture-pull')
        assert error.value.stage == 'field_identity'
        parent = error.value.attempt_id
    with sqlite3.connect(ledger.path) as db:
        rows = db.execute('''SELECT reservation_id,pull_id,parent_attempt_id,response_sha256,parse_state,
            parse_reason,item_count,item_locator,retention_state,retention_reason
            FROM sgo_request_trace ORDER BY rowid''').fetchall()
    first, retry = rows
    assert first[0] != retry[0] == error.value.attempt_id
    assert first[1] == retry[1] == 'fixture-pull'
    assert first[2] is None and retry[2] == first[0]
    assert first[3:] == retry[3:]
    assert first[4:] == ('rejected', 'field_identity', 1, '/data/0', 'not_retained', 'receipt_count_cap')


@run_async
async def test_event_refresh_category_is_recorded_before_dispatch(tmp_path):
    c, ledger, _, transport = setup(tmp_path, PageResponse(200, b'{"success":true,"data":[]}', NOW.isoformat(), None))
    async def fetch(*args):
        with sqlite3.connect(ledger.path) as db:
            assert db.execute('SELECT category, league FROM sgo_reservation_context').fetchall() == [('event_refresh', None)]
        return PageResponse(200, b'{"success":true,"data":[]}', NOW.isoformat(), None)
    transport.fetch.side_effect = fetch
    await c.fetch({'eventIDs': 'event-1', 'oddID': PARAMS['oddID'], 'limit': 1}, 'private', now=NOW)
    assert ledger.status('w')['charged'] == 1


@run_async
@pytest.mark.parametrize('checks', [(True, False), (True, True, False)])
async def test_pregame_scope_expiring_during_request_preparation_never_dispatches(tmp_path, checks):
    collector, ledger, usage, transport = setup(tmp_path, None)
    checks = iter(checks)
    collector.eligible = lambda params: next(checks)
    params = {'eventIDs': 'event-1', 'oddID': PARAMS['oddID'], 'limit': 1}
    with pytest.raises(PregameWindowClosed):
        await collector.fetch(params, 'private', now=NOW)
    usage.assert_awaited_once()
    transport.fetch.assert_not_awaited()
    status = ledger.status('w')
    assert (status['charged'], status['held'], status['interrupted']) == (0, 0, 0)


@run_async
async def test_cancelled_final_authority_recheck_settles_only_the_undispatched_reservation(tmp_path):
    collector, ledger, _, transport = setup(tmp_path, None)
    ledger.reserve('w', 'earlier-unknown', objects=2, now=NOW)
    ledger.interrupt('earlier-unknown', evidence='earlier transport outcome unknown')
    prior = ledger.interruptions('w')
    reserved = asyncio.Event()

    async def final_check(_params):
        assert ledger.status('w')['held'] == 1
        reserved.set()
        await asyncio.Future()

    collector.eligible = lambda _params: True
    collector.eligible_after_reservation = final_check
    pending = asyncio.create_task(collector.fetch(dict(PARAMS, limit=1), 'private', now=NOW))
    await asyncio.wait_for(reserved.wait(), timeout=2)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    transport.fetch.assert_not_awaited()

    reopened = ObjectLedger(ledger.path)
    assert reopened.interruptions('w') == prior
    assert reopened.status('w')['held'] == reopened.status('w')['charged'] == 0
    with sqlite3.connect(ledger.path) as db:
        assert db.execute('''SELECT r.status,r.charged,t.transport_outcome,t.dispatch_at,t.response_at
            FROM sgo_request_trace t JOIN sgo_object_reservation r ON r.id=t.reservation_id''').fetchall() == [
                ('resolved', 0, 'not_dispatched', None, None)]


@run_async
@pytest.mark.parametrize('change, fact', [
    ({'at': NOW-timedelta(seconds=61)}, 'usage_observation_age_invalid'),
    ({'used': 9}, 'provider_usage_below_ledger_floor'),
    ({'limit': 200}, 'usage_observation_conflicts_at_same_time'),
    ({'reset_at': RESET}, 'usage_reset_does_not_match_active_window'),
])
async def test_managed_observation_refusal_remains_guarded_until_new_agreeing_read(tmp_path, change, fact):
    received = NOW+timedelta(seconds=1)
    collector, _, reader, transport = setup(tmp_path, PageResponse(
        200, b'{"success":true,"data":[]}', received.isoformat(), None))
    ledger = ObjectLedger(tmp_path/'managed.sqlite')
    balance = dict(reader.return_value, reset_at=None)
    collector.ledger = ledger
    collector.window_id = ledger.select_account_window(balance, initialize=True, now=NOW)
    reader.return_value = dict(balance, **change)
    with pytest.raises(AccountAdmissionDelayed) as rejected:
        await collector.fetch(PARAMS, 'private', now=NOW)
    assert rejected.value.diagnostic()['fact'] == fact
    transport.fetch.assert_not_awaited()
    assert ledger.status(collector.window_id)['held'] == 0
    reader.return_value = dict(balance, at=received)
    page = await collector.fetch(PARAMS, 'private', now=received)
    transport.fetch.assert_awaited_once()
    assert page.received_at == received.isoformat() and page.receipt_sha256
    assert ledger.status(collector.window_id)['charged'] == 1


@run_async
@pytest.mark.parametrize('provider_increase', [0, 2])
async def test_interrupted_response_keeps_trace_and_next_scan_proceeds(tmp_path, provider_increase):
    from hashlib import sha256

    params = dict(PARAMS, cursor='opaque-cursor')
    response = PageResponse(200, b'broken provider response', NOW.isoformat(), None,
                            provider_request_id='provider-request-1')
    collector, ledger, usage, transport = setup(tmp_path, response)
    with pytest.raises(TransportFailure, match='could not be parsed') as error:
        await collector.fetch(params, 'private', now=NOW)
    assert error.value.stage == 'json'
    reopened = ObjectLedger(ledger.path)
    assert not reopened.holds('w')
    interrupted, = reopened.interruptions('w')
    assert interrupted['reserved'] == 5 and interrupted['charged'] is None
    assert interrupted['query'] == dict(params, cursor='[present]')
    assert interrupted['provider_used_before'] == 10
    assert interrupted['provider_request_id'] == 'provider-request-1'
    assert interrupted['response_sha256'] == sha256(response.body).hexdigest()
    next_scan = NOW + timedelta(minutes=1)
    usage.return_value.update(used=10 + provider_increase, at=next_scan)
    transport.fetch.return_value = PageResponse(200, b'{"success":true,"data":[]}', next_scan.isoformat(), None)
    collector.ledger = reopened
    await collector.fetch(dict(params, limit=2), 'private', now=next_scan)
    assert transport.fetch.await_count == 2
    status = reopened.status('w')
    assert (status['held'], status['interrupted'], status['charged']) == (0, 5, 1)
    assert status['available'] == 74 - provider_increase
    assert reopened.rolling_objects('w', since=NOW - timedelta(seconds=1)) == 6


@run_async
async def test_single_event_alternate_refresh_keeps_event_billing_and_book_scope(tmp_path):
    import json
    from tests.test_sportsgameodds_adapter import response

    body = response()
    odd = body['data'][0]['odds']['points-home-game-sp-home']
    main = odd['byBookmaker']['book']
    odd['byBookmaker'] = {'novig':dict(main,altLines=[dict(main,spread='-2.5')]), 'other':main}
    params = dict(eventIDs='event',oddID=odd['oddID'],limit=1,bookmakerID='novig',includeAltLines=True)
    provider = PageResponse(200,json.dumps(body).encode(),NOW.isoformat(),None)
    collector, ledger, usage, _ = setup(tmp_path, provider)
    page = await collector.fetch(params,'private',now=NOW)
    assert {q['venue'] for q in page.quotes} == {'novig'}
    assert page.alternate_rows == page.ignored_bookmaker_groups == 1
    assert ledger.status('w')['charged'] == 1 and ledger.status('w')['held'] == 0

    odd['byBookmaker']['novig']['altLines'] *= 101
    usage.return_value['used'] = 11
    collector.transport.fetch.return_value = PageResponse(200,json.dumps(body).encode(),NOW.isoformat(),None)
    page = await collector.fetch(params,'private',now=NOW+timedelta(seconds=1))
    assert page.alternate_rows == 101 and page.duplicate_alternate_rows == 100
    assert ledger.status('w')['charged'] == 2 and not ledger.status('w')['interrupted']


@run_async
async def test_refresh_attributes_returned_events_not_requested_ids(tmp_path):
    from tests.test_sportsgameodds_adapter import response

    first, = response()['data']
    first.update(eventID='a', status=dict(first['status'], started=True, live=True))
    second = dict(first, eventID='b', leagueID='NCAAB', status=dict(first['status'], live=False))
    body = json.dumps(dict(success=True, data=[first, second])).encode()
    c, ledger, _, _ = setup(tmp_path, PageResponse(200, body, NOW.isoformat(), None))
    page = await c.fetch({'eventIDs': 'a,b', 'oddID': PARAMS['oddID'], 'limit': 2}, 'private', now=NOW)
    assert {event['event_id'] for event in page.events} == {'a', 'b'}
    assert ledger.charge_breakdown('w', since=NOW - timedelta(seconds=1)) == [
        {'category': 'event_refresh', 'league': 'NBA', 'phase': 'live', 'objects': 1},
        {'category': 'event_refresh', 'league': 'NCAAB', 'phase': 'started', 'objects': 1},
    ]


@run_async
async def test_bad_response_or_429_retains_uncertain_reservation(tmp_path):
    c, ledger, usage, transport = setup(tmp_path, PageResponse(429, b'', NOW.isoformat(), None))
    with pytest.raises(RuntimeError, match='rate limited'):
        await c.fetch(PARAMS, 'private', now=NOW)
    assert ledger.status('w')['interrupted'] == 5
    with sqlite3.connect(ledger.path) as db:
        assert db.execute('SELECT category, league FROM sgo_reservation_context').fetchall() == [('discovery', 'NBA')]
    assert ledger.status('w')['retry_after'] == NOW + timedelta(seconds=60)
    with pytest.raises(RuntimeError, match='rate limited'):
        await c.fetch(PARAMS, 'private', now=NOW + timedelta(seconds=59))
    transport.fetch.assert_awaited_once()
    next_scan = NOW + timedelta(minutes=1)
    usage.return_value['at'] = next_scan
    transport.fetch.return_value = PageResponse(200, b'{"success":true,"data":[]}', next_scan.isoformat(), None)
    await c.fetch(dict(PARAMS, limit=2), 'private', now=next_scan)
    assert ledger.status('w')['charged'] == 1


@run_async
async def test_rejected_cursor_retains_reservation(tmp_path):
    c, ledger, _, transport = setup(tmp_path, PageResponse(400, b'', NOW.isoformat(), None, True))
    with pytest.raises(RejectedCursor):
        await c.fetch(dict(PARAMS, cursor='opaque'), 'private', now=NOW)
    assert ledger.status('w')['interrupted'] == 5
    transport.fetch.return_value = PageResponse(200, b'{"success":true,"data":[]}', NOW.isoformat(), None)
    await c.fetch(dict(PARAMS, limit=2), 'private', now=NOW)
    assert ledger.status('w')['charged'] == 1


@run_async
async def test_changed_account_or_stop_never_dispatches(tmp_path):
    c, ledger, usage, transport = setup(tmp_path, PageResponse(200, b'', NOW.isoformat(), None))
    usage.return_value['used'] = 9
    with pytest.raises(RuntimeError, match='usage evidence'):
        await c.fetch(PARAMS, 'private', now=NOW)
    usage.return_value['used'] = 10
    c.controls = lambda: {'stopped': True, 'source_paused': False}
    with pytest.raises(RuntimeError, match='stopped'):
        await c.fetch(PARAMS, 'private', now=NOW)
    transport.fetch.assert_not_awaited()
    assert ledger.status('w')['held'] == 0


@run_async
async def test_other_client_usage_reduces_available_allowance(tmp_path):
    c, ledger, usage, _ = setup(tmp_path, PageResponse(200, b'{"success":true,"data":[]}', NOW.isoformat(), None))
    usage.return_value['used'] = 13
    await c.fetch(PARAMS, 'private', now=NOW)
    state = ledger.status('w')
    assert state['initial_used'] == 13
    assert state['charged'] == 1
    assert state['available'] == 76


@run_async
async def test_account_observation_timestamp_after_request_start_is_accepted(tmp_path):
    from datetime import datetime, timezone
    c, ledger, usage, _ = setup(tmp_path, PageResponse(200, b'{"success":true,"data":[]}', NOW.isoformat(), None))
    reset = datetime.now(timezone.utc) + timedelta(days=2)
    ledger = ObjectLedger(tmp_path / 'current.sqlite')
    ledger.create_window('w', limit=1000, initial_used=10, reserve=10, reset_at=reset, requests_per_minute=10)
    c.ledger = ledger
    async def observe():
        return {'used':10, 'limit':1000, 'requests_per_minute':10, 'reset_at':reset, 'at':datetime.now(timezone.utc)}
    c.account_usage = observe
    await c.fetch(PARAMS, 'private')
    assert ledger.status('w')['charged'] == 1


@run_async
async def test_daily_pacing_refuses_an_oversized_page_before_dispatch(tmp_path):
    c, ledger, usage, transport = setup(tmp_path, PageResponse(200, b'', NOW.isoformat(), None))
    ledger = ObjectLedger(tmp_path / 'paced.sqlite')
    ledger.create_window('w', limit=100, initial_used=10, reserve=10, reset_at=NOW+timedelta(days=30), requests_per_minute=10)
    c.ledger = ledger
    usage.return_value['reset_at'] = NOW+timedelta(days=30)
    with pytest.raises(DailyObjectPacing, match='daily object pacing') as blocked:
        await c.fetch(PARAMS, 'private', now=NOW)
    assert blocked.value.retry_at == NOW+timedelta(days=14)
    assert (blocked.value.requested, blocked.value.rolling, blocked.value.allowance) == (5, 0, 2)
    transport.fetch.assert_not_awaited()
    assert ledger.status('w')['held'] == 0


@run_async
async def test_unreported_reset_allows_one_object_without_releasing_rolling_exposure(tmp_path):
    ledger = ObjectLedger(tmp_path / 'rollover.sqlite')
    ledger.create_window('account:old', limit=100000, initial_used=0, reserve=10000,
                         reset_at=NOW-timedelta(seconds=1), requests_per_minute=50)
    interrupted_at = NOW-timedelta(days=2)
    ledger.reserve('account:old', 'interrupted', objects=148, now=interrupted_at)
    ledger.interrupt('interrupted', evidence='unresolved prior account activity')
    previous = NOW-timedelta(minutes=15)
    ledger.reserve('account:old', 'old-resolved', objects=1587, now=previous)
    ledger.resolve('old-resolved', charged=1587, evidence='accepted provider page', now=previous)
    ledger.create_window('account:current', limit=100000, initial_used=63161, reserve=10000,
                         reset_at=None, requests_per_minute=50)
    usage = AsyncMock(return_value=dict(used=63161, limit=100000, reset_at=None, requests_per_minute=50, at=NOW,
        intervals={'per-minute': interval(requests=50, used_requests=0),
                   'per-day': interval(objects=3000000, used_objects=342, requests=500000, used_requests=265),
                   'per-month': interval(objects=100000, used_objects=63161)}))
    transport = SimpleNamespace(fetch=AsyncMock(return_value=PageResponse(
        200, b'{"success":true,"data":[]}', NOW.isoformat(), None)))
    health = []
    collector = GuardedPageCollector(ledger, 'account:current', transport, account_usage=usage,
        controls=lambda: dict(stopped=False, source_paused=False), account_health=health.append)
    assert ledger.status('account:current')['available'] == 26691
    assert ledger.rolling_objects('account:current', since=NOW-timedelta(days=1)) == 1587
    await collector.fetch(dict(PARAMS, limit=1), 'private', now=NOW)
    transport.fetch.assert_awaited_once()
    assert health == [None]
    assert ledger.status('account:current')['interrupted'] == 148
    assert ledger.status('account:current')['available'] == 26690
    assert ledger.rolling_objects('account:current', since=NOW-timedelta(days=1)) == 1588


@run_async
@pytest.mark.parametrize('name, usage_bucket, metric, reason, retry', [
    ('per-second', interval(requests=1, used_requests=1), 'requests', 'sgo_provider_interval_limit', None),
    ('per-hour', interval(objects=20, used_objects=16, reset_at=NOW+timedelta(minutes=5)),
     'objects', 'sgo_provider_interval_limit', NOW+timedelta(minutes=5)),
    ('per-day', interval(requests=500, used_requests=None), 'requests', 'sgo_provider_interval_usage_unreported', None),
    ('per-hour', interval(objects=20, used_objects=4, reset_at=NOW), 'objects', 'sgo_provider_interval_usage_stale', None),
])
async def test_provider_interval_guard_refuses_before_reserving_or_sending(tmp_path, name, usage_bucket, metric, reason, retry):
    collector, ledger, usage, transport = setup(tmp_path, None)
    usage.return_value['intervals'] = {name: usage_bucket}
    health = []
    collector.account_health = health.append
    with pytest.raises(AccountAdmissionDelayed) as failed:
        await collector.fetch(PARAMS, 'private', now=NOW)
    assert failed.value.reason_code == reason
    assert failed.value.interval == name and failed.value.metric == metric
    assert failed.value.retry_at == retry
    assert health == [failed.value]
    assert ledger.request_capacity('w', now=NOW)['used'] == ledger.status('w')['held'] == 0
    transport.fetch.assert_not_awaited()


@run_async
async def test_protected_checkpoint_capacity_cannot_be_spent_by_optional_work(tmp_path):
    collector, ledger, usage, transport = setup(tmp_path, None)
    usage.return_value['intervals'] = {'per-minute': interval(requests=10, used_requests=7)}
    collector.protect_capacity = lambda: (0, 3)
    with pytest.raises(AccountAdmissionDelayed) as failed:
        await collector.fetch(PARAMS, 'private', now=NOW)
    assert failed.value.reason_code == 'sgo_protected_checkpoint_headroom'
    assert (failed.value.interval, failed.value.metric, failed.value.retry_at) == ('per-minute', 'requests', None)
    assert ledger.request_capacity('w', now=NOW)['used'] == 0
    transport.fetch.assert_not_awaited()


@run_async
async def test_optional_request_preserves_account_capacity_beyond_provider_counter(tmp_path):
    collector, ledger, usage, transport = setup(tmp_path, None)
    usage.return_value['intervals'] = {'per-month': interval(objects=100, used_objects=10)}
    collector.protect_capacity = lambda: (76, 0)
    collector.pace_known_window = False
    # The provider shows 90 left, but this five-object page plus 76 protected
    # objects would cross the ledger's own 10-object account reserve.
    with pytest.raises(AccountAdmissionDelayed) as failed:
        await collector.fetch(PARAMS, 'private', now=NOW)
    assert failed.value.reason_code == 'sgo_protected_checkpoint_headroom'
    assert ledger.request_capacity('w', now=NOW)['used'] == ledger.status('w')['held'] == 0
    transport.fetch.assert_not_awaited()


@run_async
async def test_managed_guard_applies_fresh_provider_limit_and_request_rate_changes(tmp_path):
    collector, _, usage, transport = setup(tmp_path, PageResponse(
        200, b'{"success":true,"data":[]}', NOW.isoformat(), None))
    ledger = ObjectLedger(tmp_path / 'managed.sqlite')
    collector.ledger = ledger
    original = dict(usage.return_value, at=NOW-timedelta(seconds=1), reset_at=None)
    window = ledger.select_account_window(original, initialize=True, now=NOW)
    collector.window_id = window
    usage.return_value.update(limit=200, requests_per_minute=8, reset_at=None)
    await collector.fetch(PARAMS, 'private', now=NOW)
    state = ledger.status(window)
    assert state['managed'] and (state['limit'], state['requests_per_minute'], state['charged']) == (200, 8, 1)
    transport.fetch.assert_awaited_once()


@run_async
async def test_live_checkpoint_can_use_verified_known_window_headroom_without_local_pacing(tmp_path):
    collector, _, usage, transport = setup(tmp_path, PageResponse(
        200, b'{"success":true,"data":[]}', NOW.isoformat(), None))
    ledger = ObjectLedger(tmp_path / 'protected-window.sqlite')
    ledger.create_window('w', limit=100, initial_used=10, reserve=10,
                         reset_at=NOW+timedelta(days=30), requests_per_minute=10)
    collector.ledger = ledger
    usage.return_value['reset_at'] = NOW+timedelta(days=30)
    collector.pace_known_window = False
    await collector.fetch(PARAMS, 'private', now=NOW)
    transport.fetch.assert_awaited_once()
    assert ledger.status('w')['charged'] == 1


@pytest.mark.parametrize(('alternates', 'reason'), [
    (100, None), (101, None), (257, None), ('wrong', 'alternate_type'), ([None], 'alternate_shape'),
])
@run_async
async def test_exact_failure_scope_requires_a_complete_retained_single_event(tmp_path, alternates, reason):
    from app.collection.sportsgameodds_collector import InvalidProviderPage
    from tests.test_sportsgameodds_adapter import response

    body = response()
    market = body['data'][0]['odds']['points-home-game-sp-home']
    book = market['byBookmaker'].pop('book')
    if type(alternates) is int:
        alternates = [dict(book, spread=str(n+.5)) for n in range(alternates)]
    market['byBookmaker']['hardrockbet'] = dict(book, altLines=alternates)
    params = dict(eventIDs='event', oddID=market['oddID'], limit=1, bookmakerID='hardrockbet', includeAltLines=True)
    raw = PageResponse(200, json.dumps(body).encode(), NOW.isoformat(), None)
    collector, ledger, usage, transport = setup(tmp_path, raw)
    collector.receipt_retainer = lambda *_: dict(state='retained', id='fixture')
    if not reason:
        page = await collector.fetch(params, 'fixture', now=NOW)
        assert page.alternate_rows == len(alternates)
        assert {q['line'] for q in page.quotes if q['alternate']} == {a['spread'] for a in alternates}
        assert any(not q['alternate'] for q in page.quotes)
        assert ledger.status('w')['charged'] == 1
        return
    for n, target in enumerate(('event', 'other')):
        usage.return_value['used'] = 10+n
        with pytest.raises(InvalidProviderPage) as caught:
            await collector.fetch(dict(params, eventIDs=target), 'fixture', now=NOW+timedelta(seconds=n))
        assert caught.value.stage == reason and caught.value.exposure_reserved
        assert bool(caught.value.rejected_event) == (target == 'event')
        assert ledger.status('w')['interrupted'] == transport.fetch.await_count == n+1
        assert ledger.status('w')['charged'] == 0
