"""Documented pregame protocol and signed REST controls; zero provider traffic."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json

import httpx
import pytest

from app.research.novig_stream_shadow import PregameShadow, limit_budgets, run_shadow

AT = datetime(2026, 12, 20, 3, tzinfo=timezone.utc)


def subject(mid='market', family='MONEY'):
    return dict(linked=True, main=True,
                event=dict(eventId='event', status='OPEN_PREGAME', startsTs=int((AT + timedelta(minutes=5)).timestamp() * 1000)),
                market=dict(eventId='event', marketId=mid, status='OPEN', marketType=family,
                            startsTs=int((AT + timedelta(minutes=5)).timestamp() * 1000),
                            strike=None if family == 'MONEY' else '2.5',
                            outcomes=[dict(outcomeId='home'), dict(outcomeId='away')],
                            fee=dict(preGame=None, live=dict(coefficient='0.06', makerCredit='0.25'))))


def frame(seq=10, mid='market', *, orders=None):
    return dict(ts=int(AT.timestamp() * 1000), nonce=1, snapshot={mid: dict(
        eventId='event', lifecycle=dict(seq=4, status='OPEN'),
        book=dict(seq=seq, orders=orders if orders is not None else {
            'home': [dict(orderId='h1', price='0.665', qty=110), dict(orderId='h2', price='0.660', qty=250)],
            'away': [dict(orderId='a1', price='0.340', qty=90)]}))})


def delta(seq, changes, mid='market'):
    return dict(ts=int(AT.timestamp() * 1000), delta={mid: dict(eventId='event', book=dict(seq=seq, deltas=changes))})


def setup():
    s = subject()
    shadow = PregameShadow([s], clock=lambda: AT)
    shadow.apply(frame(), AT.isoformat())
    return shadow, s


def rest(shadow, s, seq=10, orders=None, generation=None):
    book = dict(marketId=s['market']['marketId'], seq=seq,
                orders=orders if orders is not None else deepcopy(frame()['snapshot']['market']['book']['orders']))
    return shadow.compare_rest('market', book, s['event'], s['market'],
                               generation=generation or shadow.session.generation, received_at=AT.isoformat())


@pytest.mark.parametrize('family', ['MONEY', 'SPREAD', 'TOTAL'])
def test_exact_reciprocal_pregame_comparison(family):
    s = subject(family=family)
    shadow = PregameShadow([s], clock=lambda: AT)
    shadow.apply(frame(), AT.isoformat())
    result = rest(shadow, s)
    assert result['result'] == 'exact_comparisons'
    image = next(iter(shadow.history.values()))[0]['image']
    assert image['outcomes']['away']['top_ask'] == '0.335'
    assert image['outcomes']['away']['executable_depth'][0] == dict(price='0.335', qty=110, maker='h1')
    assert image['outcomes']['home']['top_ask'] == '0.66'
    assert shadow.quote_authority == 'REST' and shadow.executable_authority is False


def test_same_sequence_depth_mismatch_is_distinct_from_intervening_change_and_missing_coverage():
    shadow, s = setup()
    orders = deepcopy(frame()['snapshot']['market']['book']['orders'])
    orders['home'][0]['qty'] = 109
    assert rest(shadow, s, orders=orders)['result'] == 'comparable_mismatches'
    assert rest(shadow, s, seq=11)['result'] == 'intervening_sequence_changes'
    wrong = deepcopy(s)
    wrong['market']['strike'] = '1.5'
    assert rest(shadow, wrong)['result'] == 'missing_coverage'
    assert shadow.counts['exact_comparisons'] == 0
    assert [shadow.counts[key] for key in ('comparable_mismatches', 'intervening_sequence_changes', 'missing_coverage')] == [1, 1, 1]


def test_partial_fill_matches_rest_and_heartbeat_does_not_confirm_book():
    shadow, s = setup()
    shadow.apply(delta(11, [dict(kind='update', orderId='h1', remaining=50)]), AT.isoformat())
    before = shadow.session.markets['market'].book_at
    shadow.apply(dict(heartbeat=True, ts=int((AT + timedelta(seconds=2)).timestamp() * 1000)), (AT + timedelta(seconds=2)).isoformat())
    assert shadow.session.markets['market'].book_at == before
    orders = deepcopy(frame()['snapshot']['market']['book']['orders'])
    orders['home'][0]['qty'] = 50
    assert rest(shadow, s, seq=11, orders=orders)['result'] == 'exact_comparisons'
    assert shadow.counts['heartbeats'] == 1


def test_gap_and_depth_depletion_require_authoritative_covering_snapshot():
    shadow, s = setup()
    assert shadow.apply(delta(12, [dict(kind='update', orderId='h1', remaining=50)]), AT.isoformat()) == ['market']
    assert shadow.session.markets['market'].orders is None
    gap = rest(shadow, s)
    assert (gap['result'], gap['reason']) == ('missing_coverage', 'novig_shadow_awaiting_snapshot')
    assert shadow.apply(frame(seq=11), AT.isoformat()) == ['market']
    assert shadow.apply(frame(seq=12), AT.isoformat()) == []
    assert shadow.counts['gap_recoveries'] == 1
    assert rest(shadow, s)['result'] == 'intervening_sequence_changes'
    assert rest(shadow, s, seq=12)['result'] == 'exact_comparisons'
    assert shadow.apply(delta(13, [dict(kind='remove', orderId='h1', reason='fill'),
                                  dict(kind='remove', orderId='h2', reason='fill')]), AT.isoformat()) == ['market']
    assert shadow.session.markets['market'].orders is None
    assert shadow.counts['depth_depletions'] == 1
    assert rest(shadow, s, seq=12)['result'] == 'missing_coverage'
    shadow.apply(frame(seq=14), AT.isoformat())
    assert shadow.counts['gap_recoveries'] == 2


def test_pending_delta_advances_recovery_floor_and_snapshot_drops_covered_deltas():
    shadow, _ = setup()
    shadow.apply(delta(12, [dict(kind='update', orderId='h1', remaining=50)]), AT.isoformat())
    shadow.apply(delta(14, [dict(kind='update', orderId='h1', remaining=40)]), AT.isoformat())
    assert shadow.apply(frame(seq=13), AT.isoformat()) == ['market']
    assert shadow.apply(frame(seq=14), AT.isoformat()) == []
    assert shadow.session.markets['market'].book_seq == 14


def test_reconnect_is_new_generation_and_old_sequences_are_never_compared():
    shadow, s = setup()
    previous = shadow.session
    generation = previous.generation
    previous.disconnect()
    disconnected = rest(shadow, s, generation=generation)
    assert (disconnected['result'], disconnected['reason']) == ('missing_coverage', 'novig_shadow_stream_disconnected')
    shadow.reconnect()
    assert not previous.connected and previous.markets['market'].orders is None
    assert rest(shadow, s, generation=generation)['result'] == 'missing_coverage'
    shadow.apply(frame(seq=2), AT.isoformat())
    assert rest(shadow, s, seq=2)['result'] == 'exact_comparisons'
    assert shadow.counts['reconnects'] == 1 and shadow.counts['reconnect_recoveries'] == 1


@pytest.mark.parametrize('kind', ['START', 'GOLIVE', 'UNLIVE', 'END', 'CLOSE', 'GRADE'])
def test_lifecycle_reset_revokes_pregame_until_catalog_refresh(kind):
    shadow, s = setup()
    status = 'CLOSED' if kind == 'CLOSE' else 'SETTLED' if kind == 'GRADE' else 'OPEN'
    shadow.apply(dict(ts=int(AT.timestamp() * 1000), delta={'market': dict(eventId='event', lifecycle=dict(
        seq=5, deltas=[dict(kind=kind, status=status)]))}), AT.isoformat())
    assert shadow.session.markets['market'].orders is None
    assert rest(shadow, s)['result'] == 'missing_coverage'
    assert shadow.counts['lifecycle_resets'] == 1


def test_multi_market_batch_stays_atomic_and_missing_market_is_not_resubscribed():
    s1, s2 = subject(), subject('market2')
    shadow = PregameShadow([s1, s2], clock=lambda: AT)
    initial = frame()
    initial['snapshot'].update(frame(mid='market2')['snapshot'])
    shadow.apply(initial, AT.isoformat())
    update = delta(11, [dict(kind='update', orderId='h1', remaining=50)])
    update['delta'].update(delta(13, [dict(kind='update', orderId='h1', remaining=50)], mid='market2')['delta'])
    assert shadow.apply(update, AT.isoformat()) == ['market', 'market2']
    assert all(owner.orders is None for owner in shadow.session.markets.values())
    shadow.apply(dict(unsubscribed=dict(markets={'market':'book'})), AT.isoformat())
    assert shadow.apply(frame(seq=13), AT.isoformat()) == ['market2']


def test_caps_exact_subjects_and_limits_are_fail_closed():
    with pytest.raises(ValueError, match='subscription_bound'):
        PregameShadow([subject(str(i)) for i in range(13)])
    s = subject(); s['main'] = False
    with pytest.raises(ValueError, match='exact_pregame'):
        PregameShadow([s])
    with pytest.raises(ValueError, match='limits_unqualified'):
        limit_budgets(dict(maxWatchedMarkets=1))
    maximum, budgets = limit_budgets(dict(maxWatchedMarkets=12, read=dict(capacity=64, refillPerSec=16), stream=dict(capacity=2048, refillPerSec=125)))
    assert maximum == 12 and budgets['read'].refill == 1.6 and budgets['read'].tokens == 0


def test_shadow_requires_collection_stop_guard_before_provider_requests():
    async def run():
        with pytest.raises(ValueError, match='collection_guard_required'):
            await run_shadow([subject()])
    asyncio.run(run())


def test_collection_stop_during_stream_pacing_prevents_connection(monkeypatch):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.research.novig_stream_shadow import ReadBudget

    stopped = False
    connections = []
    limits = dict(maxWatchedMarkets=1, read=dict(capacity=64, refillPerSec=100),
                  stream=dict(capacity=2048, refillPerSec=100))

    async def take(_budget, cost):
        nonlocal stopped
        if cost == 32:
            stopped = True

    async def handler(request):
        if request.url.path != '/v3/limits':
            await asyncio.sleep(1)
        return httpx.Response(200, json=limits)

    monkeypatch.setattr(ReadBudget, 'take', take)
    report = asyncio.run(run_shadow(
        [subject()], duration=1, key=('fixture', Ed25519PrivateKey.generate()),
        transport=httpx.MockTransport(handler), connect_factory=lambda *args, **kwargs: connections.append(args),
        allowed=lambda: not stopped,
    ))
    assert (report['state'], report['reason']) == ('blocked', 'novig_collection_stopped')
    assert connections == []


def test_signed_rest_and_stream_fixture_only_reads_and_subscribes():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    # A high-throughput fixture schedule avoids real waits. Production uses its
    # signed GET /limits values and only a tenth of that reported refill.
    limits = dict(maxWatchedMarkets=12, read=dict(capacity=64, refillPerSec=1000000),
                  stream=dict(capacity=2048, refillPerSec=1000000))
    now = datetime.now(timezone.utc)
    s = subject(); s['event']['startsTs'] = s['market']['startsTs'] = int((now + timedelta(minutes=5)).timestamp() * 1000)
    requests, sent = [], []
    snapshot_applied = asyncio.Event()
    snap = frame(); snap['ts'] = int(now.timestamp() * 1000)
    async def handler(request):
        requests.append(request)
        assert request.method == 'GET' and request.headers['Novig-Key-Id'] == 'fixture'
        path = request.url.path
        if path == '/v3/limits':
            return httpx.Response(200, json=limits)
        if path.endswith('/book'):
            await snapshot_applied.wait()
            return httpx.Response(200, json=dict(marketId='market', seq=10, orders=snap['snapshot']['market']['book']['orders']))
        if path == '/v3/exchange/locks':
            return httpx.Response(200, json=dict(eventIds=[], marketIds=[]))
        return httpx.Response(200, json=s['event'] if '/events/' in path else s['market'])
    class Socket:
        def __init__(self): self.index = 0
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return None
        async def send(self, payload): sent.append(json.loads(payload))
        def __aiter__(self): return self
        async def recv(self):
            if self.index:
                snapshot_applied.set()
                await asyncio.Future()
            self.index += 1
            return json.dumps(snap)
    async def run():
        return await run_shadow([s], duration=1, key=('fixture', Ed25519PrivateKey.generate()),
                                transport=httpx.MockTransport(handler), connect_factory=lambda *a, **kw: Socket(), allowed=lambda:True)
    report = asyncio.run(run())
    assert report['executable_authority'] is False and report['quote_authority'] == 'REST'
    assert sent and all(set(item) == {'nonce', 'subscribe'} for item in sent)
    assert sent[0]['subscribe']['depth'] == 20
    assert any(request.url.path.endswith('/book') for request in requests)
    assert report['counts']['exact_comparisons'] == 1


def test_provider_403_preserves_concrete_safe_code_and_small_buckets_are_rejected():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from app.research.novig_stream_shadow import ReadBudget
    async def handler(request):
        assert request.method == 'GET'
        return httpx.Response(403, json=dict(code='SCOPE_INSUFFICIENT', message='provider detail'))
    async def run():
        with pytest.raises(ValueError, match='novig_shadow_provider_403_SCOPE_INSUFFICIENT'):
            await run_shadow([subject()], duration=0.1, key=('fixture', Ed25519PrivateKey.generate()),
                             transport=httpx.MockTransport(handler), allowed=lambda:True)
        with pytest.raises(ValueError, match='exceeds_bucket'):
            await ReadBudget(16, 1).take(32)
    asyncio.run(run())
    with pytest.raises(ValueError, match='limits_unqualified'):
        limit_budgets(dict(maxWatchedMarkets=12, read=dict(capacity=64, refillPerSec=16),
                           stream=dict(capacity=16, refillPerSec=1)))


def test_exact_catalog_refresh_needs_new_snapshot_after_phase_reset():
    shadow, s = setup()
    shadow.apply(dict(ts=int(AT.timestamp() * 1000), delta={'market': dict(eventId='event', lifecycle=dict(
        seq=5, deltas=[dict(kind='UNLIVE', status='OPEN')]))}), AT.isoformat())
    assert shadow.refresh_catalog('market', s['event'], s['market'])
    assert shadow.session.markets['market'].orders is None and 'market' in shadow.pending
    pending = rest(shadow, s)
    assert (pending['result'], pending['reason']) == ('missing_coverage', 'novig_shadow_awaiting_snapshot')
    assert shadow.history_bytes == 0
    resumed = frame()
    resumed['snapshot']['market']['lifecycle']['seq'] = 5
    shadow.apply(resumed, AT.isoformat())
    assert rest(shadow, s)['result'] == 'exact_comparisons'
