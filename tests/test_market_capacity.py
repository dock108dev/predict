"""Synthetic admission clocks. Neither account access nor a running collector."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.collection import availability_sgo as sgo, availability_worker as worker
from app.collection.market_capacity import group_blocker, weak_turn_available
from app.collection.native_experiment_depth import NativeExperimentDepth, ordinary_book_turn
from app.collection.sportsgameodds_ledger import ObjectLedger
from app.collection.sportsgameodds_worker import SportsGameOddsWorker
from scripts.replay_kalshi_hour import BUDGET, HOUR, READ
from scripts.replay_market_capacity import GAMES, POLICIES, hourly, waves


AT = datetime(2026, 12, 22, 18, tzinfo=timezone.utc)


def test_physical_minimum_accounts_for_repeated_slugs_and_typed_listings():
    offers = [dict(book=dict(venue='polymarket_us', route=str(i), event_id='game',
                             contract=dict(league='NBA', starts_at='start', family='spread')))
              for i in range(17)]
    # Only the first two pairs have time to share. Repeated slugs require twelve.
    assert group_blocker(offers[:6], 5) is None
    assert group_blocker(offers[:6], 5, {'polymarket_us': dict(requests=9)}) == 'provider_budget'
    assert group_blocker(offers[:1] * 6, 5) == 'verification_capacity'
    assert group_blocker(offers[:7], 5) == 'verification_capacity'
    for i, o in enumerate(offers):
        o['book']['event_id'] = str(i)
    assert group_blocker(offers[:6], 5) == 'verification_capacity'
    assert group_blocker(offers[:1], .5) == 'verification_capacity'
    assert group_blocker(offers[:1], 0) == 'deadline_expired'
    kalshi = [dict(book=dict(venue='kalshi'))] * 17
    assert group_blocker(kalshi, 5, {'kalshi': dict(service=.1)}) is None
    assert group_blocker(kalshi, 5, {'kalshi': dict(service=.2)}) == 'verification_capacity'
    assert group_blocker(kalshi, 5, {'kalshi': dict(requests=33)}) == 'provider_budget'
    assert group_blocker(offers[:1] + kalshi, 5, {'kalshi': dict(delay=6)}) == 'local_cooldown'


def test_listing_capacity_only_credits_adjacent_claims_with_time_to_share():
    def offer(route, event='game', **terms):
        contract = dict(league='NBA', starts_at='start', family='spread') | terms
        return dict(book=dict(venue='polymarket_us', route=route, event_id=event, contract=contract))

    def forecast(books, requests, **capacity):
        return group_blocker(books, 5, {'polymarket_us': dict(requests=requests, **capacity)})

    a, b = offer('a'), offer('b')
    assert forecast([a, a, b, b], 6) == 'provider_budget'
    assert forecast([a, a, b, b], 7) is None
    assert forecast([a, b, a, b], 6) is None
    assert forecast([a, dict(book=dict(venue='kalshi')), b], 3) is None
    assert forecast([a, b], 3, delay=2.375, service=.125) is None
    assert forecast([a, b], 3, delay=2.376, service=.125) == 'provider_budget'
    for change in (dict(event='other'), dict(league='WNBA'), dict(family='total'), dict(starts_at='later')):
        alternating = [offer(str(i), **(change if i % 2 else {})) for i in range(6)]
        assert group_blocker(alternating, 5) == 'verification_capacity'
        assert group_blocker(alternating[::2]+alternating[1::2], 5) is None


def test_hourly_forecast_excludes_study_bytes_and_releases_on_rollover():
    # 130 MiB of ordinary responses in half an hour plus 10 MiB of study traffic.
    usage = dict(until=HOUR, requests=4200, study_requests=200, bytes=140*1024**2,
                 study_bytes=10*1024**2, reserved=0)
    evidence = {}
    assert worker._ordinary_reserve(usage, BUDGET, 3, HOUR / 2, READ)
    assert not worker._ordinary_reserve(usage, BUDGET, 3, HOUR / 2, READ,
                                        markets=True, evidence=evidence)
    assert evidence['limits'] == ['protected_bytes']
    assert evidence['ordinary_requests'] == 4000
    assert evidence['ordinary_bytes'] == 130*1024**2
    assert worker._ordinary_reserve(usage, BUDGET, 3, HOUR, READ, markets=True)


def test_calibration_matches_original_stress_trace_and_yields_to_ordinary():
    baseline = hourly(0, 'ordinary')
    prior = hourly(4, 'uncapped')
    assert prior['displaced'] == 248 and prior['first_complete'] == 224
    for games in GAMES:
        result = hourly(games, 'adaptive')
        assert result['displaced'] == 0
        assert result['tail'] == baseline['tail'] == .367
        assert result['requests'] <= BUDGET['request_limit']
        assert result['bytes'] <= BUDGET['byte_limit']
        assert result['first_complete'] > 0


def test_weaker_revisions_and_later_purchase_range_have_distinct_populations():
    for games in GAMES:
        fixed, uncapped, adaptive = [waves(games, policy) for policy in POLICIES]
        if games == 1:
            assert fixed['reasons'] == {'attempt_capacity': 1}
            assert adaptive['groups'] == 5 and adaptive['verification_coverage'] == [1, 1]
            assert adaptive['purchase_range_verification_coverage'] == [1, 1]
        if games == 20:
            assert uncapped['purchase_range_verification_coverage'] == [0, 20]
            assert adaptive['purchase_range_verification_coverage'][0] > 0
            assert adaptive['reasons']['sgo_purchase_headroom'] > 0
        for report in (fixed, uncapped, adaptive):
            assert report['event_objects'] <= 49
            assert report['verification_conclusiveness'][0] + sum(report['reasons'].values()) == 5*games
            assert report['discovery_completeness'] is report['execution_success'] is None


def test_sportsbook_headroom_uses_current_ledger_and_preserves_legacy_share(tmp_path):
    ledger = ObjectLedger(tmp_path/'synthetic')
    window = 'test:window'
    ledger.create_window(window, limit=100000, initial_used=0, reserve=5000, requests_per_minute=50)
    service = SimpleNamespace(config={}, activity_mode_enabled=True)
    owner = SportsGameOddsWorker(service, transport=SimpleNamespace())
    owner.ledger, owner.window_id, owner.expected_reset_day = ledger, window, None
    for i in range(9):
        ledger.reserve(window, str(i), objects=1, now=AT,
                       request=dict(eventIDs='game', limit=1, oddID='points-all-game-ou-over'),
                       usage=dict(used=i, at=AT), lane='availability')
        ledger.resolve(str(i), charged=1, now=AT, evidence='settled')
    with pytest.raises(sgo.Blocked, match='sgo_verification_cycle_budget'):
        sgo._admit(owner, AT)
    # Weak scheduling uses the actual oldest charged request and rate.
    with pytest.raises(sgo.Blocked, match='sgo_purchase_headroom'):
        sgo._admit(owner, AT, markets=True, weak_only=True)
    service.workers = {'sportsgameodds':owner}
    owner.now = lambda: AT
    assert sgo.defer_weak(service)
    owner.window_id = 'new:window'
    assert not sgo.defer_weak(service)
    owner.window_id = window
    owner.now = lambda: AT + timedelta(seconds=5)
    assert not sgo.defer_weak(service)
    owner.now = lambda: AT
    sgo._admit(owner, AT, markets=True)
    assert not sgo.defer_weak(service)
    sgo._admit(owner, AT+timedelta(seconds=12), markets=True, weak_only=True)
    ledger.reserve(window, 'unresolved', objects=1, now=AT)
    with pytest.raises(sgo.Blocked, match='sgo_account_reservation_pending'):
        sgo._admit(owner, AT, markets=True)
    assert ledger.status(window)['held'] == 1
    assert not weak_turn_available(dict(limit=50, used=49, next_at=AT), 1, AT, 5)


def test_ordinary_event_due_and_discovery_reserve_block_independent_request():
    owner = SimpleNamespace(
        ledger=SimpleNamespace(rolling_objects=lambda *a, **k: 0),
        ordinary_planning_snapshot=lambda at: dict(
            operating_day_objects=0, available=9, daily_allowance=3200),
        page_limit=2, window_id='test', event_in_scope=lambda *_: True,
        events={'game': dict(starts_at=(AT+timedelta(minutes=40)).isoformat(),
                             received_at=(AT-timedelta(minutes=4)).isoformat())},
        metrics=dict(next_refresh_at=(AT+timedelta(minutes=6)).isoformat(),
                     ordinary_poll_plan=dict(discovery_walk_objects=4)))
    evidence = {}
    with pytest.raises(sgo.Blocked, match='sgo_ordinary_headroom'):
        sgo._markets_room(owner, AT, 3, evidence)
    assert evidence['capacity']['scheduled'] == 5 and evidence['capacity']['reserve'] == 9
    owner.metrics['next_refresh_at'] = (AT+timedelta(minutes=16)).isoformat()
    sgo._markets_room(owner, AT, 3, evidence)


@pytest.mark.parametrize('venue', ('polymarket_us', 'kalshi'))
def test_ordinary_reads_have_priority_and_controls_run_without_owning_turn(venue):
    async def exercise():
        handler = AsyncMock(return_value=httpx.Response(200, json={}))
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        async with NativeExperimentDepth(client=client, now=lambda: AT) as native:
            assert worker.capacity_snapshot(native)[venue]['blocked'] == 'provider_budget_unavailable'
            native.ordinary_budget = dict(**BUDGET, usage={})
            job = dict(venue=venue, original=dict(markets=dict(purchase_range=True)),
                       deadline=AT+timedelta(seconds=5), committed_at=AT)
            reader = worker.DirectReads(native, None, job)
            url = 'https://example.invalid/orderbook'
            task = asyncio.current_task()
            native.attempts[task] = dict(venue=venue)
            snapshot = worker.capacity_snapshot(native)
            assert snapshot[venue]['blocked'] == 'ordinary_collection_due'
            assert group_blocker([dict(book=dict(venue='kalshi'))], 5, snapshot) == (
                'ordinary_collection_due' if venue == 'kalshi' else None)
            with pytest.raises(worker.Refused, match='ordinary_collection_due'):
                await reader.get(url)
            native.attempts.pop(task)
            handler.assert_not_awaited()
            native.blocked_until[venue] = AT + timedelta(seconds=1)
            assert worker.capacity_snapshot(native)[venue]['blocked'] == 'local_cooldown'
            native.blocked_until.clear()
            assert worker.capacity_snapshot(native)[venue]['blocked'] is None

            async def allowed():
                assert not native.pmus.start.locked()
                assert not native.semaphores[venue].locked()
                return None

            reader._allowed = allowed
            await reader.get(url)
            assert handler.await_count == 1
            assert reader.requests[0]['capacity']['ordinary_requests'] > 0
            capacity = worker.capacity_snapshot(native)
            assert capacity[venue]['requests'] > 0
            assert native.ordinary_budget['usage'][venue]['study_requests'] == 1
    asyncio.run(exercise())


def test_next_minute_preserves_due_work_before_any_paid_request():
    ledger = SimpleNamespace(
        request_capacity=lambda *_a, **_kw: dict(available=3),
        rolling_objects=lambda *a, **k: 0,
    )
    owner = SimpleNamespace(
        ledger=ledger, window_id='test', event_in_scope=lambda *_: True, page_limit=2,
        checkpoint_capacity=lambda: (0, 0),
        ordinary_planning_snapshot=lambda at: dict(
            operating_day_objects=0, available=100, daily_allowance=3200),
        events={'event': dict(starts_at=(AT+timedelta(minutes=40)).isoformat(),
                              received_at=(AT-timedelta(seconds=140)).isoformat())},
        metrics=dict(next_refresh_at=(AT+timedelta(seconds=45)).isoformat(),
                     ordinary_poll_plan=dict(discovery_walk_objects=4)))
    evidence = {}
    with pytest.raises(sgo.Blocked, match='sgo_request_headroom'):
        sgo._admit(owner, AT, markets=True, evidence=evidence)
    assert evidence['capacity']['scheduled_requests'] == 3
    ledger.request_capacity = lambda *_a, **_kw: dict(available=4)
    assert sgo._admit(owner, AT, markets=True) == (3, 3)


def test_ordinary_start_during_study_permission_check_revokes_study_turn():
    async def exercise():
        venue = 'polymarket_us'
        sent = []
        checked = asyncio.Event()
        release = asyncio.Event()

        def serve(request):
            sent.append(request.url.path)
            return httpx.Response(200, json={})

        client = httpx.AsyncClient(transport=httpx.MockTransport(serve))
        async with NativeExperimentDepth(client=client, now=lambda: AT) as native:
            native.ordinary_budget = dict(**BUDGET, usage={})
            job = dict(venue=venue, original=dict(markets=dict(purchase_range=True)),
                       deadline=AT+timedelta(seconds=5), committed_at=AT)
            reader = worker.DirectReads(native, None, job)

            async def allowed():
                if checked.is_set():
                    return 'stopped'
                checked.set()
                await release.wait()

            reader._allowed = allowed
            async with asyncio.timeout(3):
                task = asyncio.create_task(reader.get('https://example.invalid/verification/book'))
                await checked.wait()
                with ordinary_book_turn({}):
                    await native._read(venue, 'https://example.invalid/ordinary/book', AT+timedelta(seconds=1))
                assert native.pmus.counts['dashboard_book_sent'] == 1
                release.set()
                with pytest.raises(worker.Refused, match='stopped'):
                    await task
            assert sent == ['/ordinary/book'] and not reader.requests
    asyncio.run(exercise())


def test_early_slate_costs_only_in_supplementary_simulation(tmp_path):
    from scripts.replay_paper_capacity import slate

    current = slate(tmp_path/'current', policy='markets')
    review = slate(tmp_path/'review', policy='review')
    assert current['captured'] == 4 and review['captured'] == 16
    for key in ('exchange_bytes', 'paid_requests', 'paired', 'conclusive', 'purchase_paired'):
        assert current[key] == review[key]
    same = slate(tmp_path/'one', policy='surplus', early_games=1, lines=12)
    separate = slate(tmp_path/'many', policy='paced')
    assert same['paired'] == separate['paired'] == 16
    assert (same['objects'], separate['objects']) == (5,16)
    empty = slate(tmp_path/'empty', policy='surplus', fault='empty')
    assert empty['objects'] == empty['paired'] > 0 and empty['conclusive'] == 0
    assert empty['returned_events'] == 0
    lost = slate(tmp_path/'lost', policy='surplus', fault='uncertain')
    assert lost['held'] == 1 and lost['paired'] == lost['objects'] == 0
    assert lost['returned_events'] is None
    assert lost['reasons']['sgo_account_reservation_pending'] == 15


def test_mixed_listing_order_preserves_the_next_complete_game(tmp_path):
    from scripts.replay_paper_capacity import matched

    normal = matched(tmp_path/'normal', 'normal')
    assert normal['complete_games'] == normal['objects'] == 2
    assert normal['paired'] == normal['conclusive'] == 4
    assert normal['exchange_gets'] == 6
    busy = matched(tmp_path/'busy', 'busy')
    assert busy['by_game']['0']['deferred_ms']['verification_capacity'] == 0
    assert busy['by_game']['0']['exchange_gets'] == 0
    assert busy['by_game']['1']['conclusive'] == 6
    assert busy['complete_games'] == busy['objects'] == busy['paid_requests'] == 1
    assert busy['purchase_paired'] == [6, 12] and busy['exchange_gets'] == 10
    assert busy['oldest_unserved_ms'] == 5000


@pytest.mark.parametrize('scenario,conclusive', [('burst', 2), ('empty', 1)])
def test_rate_burst_keeps_weak_work_pending_and_counts_empty_pages(tmp_path, scenario, conclusive):
    from scripts.replay_paper_capacity import matched

    result = matched(tmp_path/scenario, scenario)
    assert result['purchase_paired'] == [2, 2]
    assert result['paid_requests'] == result['objects'] == result['paired'] == 2
    assert result['returned_events'] == (1 if scenario == 'empty' else 2)
    assert result['conclusive'] == conclusive
    assert result['by_game']['3']['wait_ms'] == 0
    assert result['exchange_gets'] == 4
    for event in ('1', '2'):
        game = result['by_game'][event]
        assert game['reason'] == 'sgo_purchase_headroom' and 'wait_ms' not in game
        assert game['exchange_gets'] == game['paired'] == 0
