"""Exercise the paced REST owner without a network listener or a paid request."""

import asyncio
from datetime import datetime, timedelta
from email.utils import format_datetime
import json
from threading import Event
from types import SimpleNamespace

import httpx
import pytest

from app.collection.native_trading import NativeTrading, SGO_MONITOR_ADMISSION_PENDING
from app.collection.native_trading_novig import bindings
from app.collection.novig_experiment_depth import NovigExperimentDepth
from app.storage.native_trading_values import projection
from tests.test_novig_experiment_depth import CUTOFF, binding, market, receipt, uid


def _worker(now):
    idle = Event()  # The scheduled reference owner is busy.
    service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set(),
                              sink=SimpleNamespace(sgo_monitor_admission_idle=idle))
    worker = NativeTrading(SimpleNamespace(service=service, _near_checkpoint=lambda: False), now=now)
    proof = dict(receipt(), status=200, sha256='a' * 64, source='novig_public_v3')
    books = {}
    for number, kind in enumerate(('SPREAD', 'MONEY', 'TOTAL'), start=10):
        raw = dict(market(binding(number)), receipt=proof)
        if kind == 'MONEY':
            raw.update(marketType=kind, strike=None)
            for side in raw['outcomes']:
                side['name'] = side['name'].split()[0]
        if kind == 'TOTAL':
            raw.update(marketType=kind, strike='157.5')
            for side, name in zip(raw['outcomes'], ('Over', 'Under'), strict=True):
                side.update(name=name + ' 157.5', subjectId=None)
        books[raw['marketId']] = raw
    event = dict(eventId=uid(1), league='NCAAB', status='OPEN_PREGAME', startsTs=books[uid(10)]['startsTs'])
    worker.bindings = bindings(event, books, proof, at=CUTOFF, dashboard=True)
    worker._record_novig_attempts = lambda rows: None
    return worker


def test_all_families_use_exact_level_and_empty_opposing_side_without_fair_odds():
    async def run():
        now = CUTOFF
        worker = _worker(lambda: now)
        writes = {}

        def write(rows, *, timing, exact_quote):
            assert exact_quote and len(rows) == 2
            assert not worker.monitor_admission_idle().is_set()
            for row in rows.values():
                contract = row['contract']
                writes[contract['family'], contract['selected_side']] = row
            timing['commit_observed_by'] = now.isoformat()
            timing['published_rows'] = 2
            return dict(state='ready', published=2)

        def serve(request):
            nonlocal now
            now += timedelta(milliseconds=120)
            mid = request.url.path.split('/')[-2]
            opposite = binding({uid(n): n for n in range(10, 13)}[mid])['opposite_outcome_id']
            orders = [dict(price=price, qty=qty, orderId=uid(i + 400))
                      for i, (price, qty) in enumerate([('0.64', 20000), ('0.64', 500), ('0.63', 95000)])]
            return httpx.Response(200, headers={'date': format_datetime(now, usegmt=True),
                                                'cache-control': 'public, max-age=5'},
                                  json=dict(marketId=mid, seq=4133, orders={opposite: orders}))

        worker.write = write
        plan, _ = worker._book_plan('novig')
        assert not worker.references
        assert len(plan) == 6
        async with NovigExperimentDepth(transport=httpx.MockTransport(serve), clock=lambda: now) as client:
            assert await worker.read_novig(client, plan, now + timedelta(seconds=6))
        assert len(writes) == 6
        for (family, side), row in writes.items():
            assert row['sequence'] == 4133
            view = projection(row['_record'], row, dict(canonical_game_id='fixture'), None, None,
                              'reference_unavailable', at=now)['row']
            assert view['display']['fair_odds'] is None and view['display']['net_ev'] is None
            if side in ('away', 'over'):
                best, worse = row['levels']
                assert (best['price'], best['quantity'], worse['quantity']) == ('9/25', '20500', '95000')
                assert view['posted']['native_price_probability'] == '0.36'
                assert view['liquidity']['best_level_purchase_usd'] == '73.8'
            else:
                assert row['levels'] == [] and row['complete']
                assert view['posted']['native_price_probability'] is None
            assert family in ('moneyline', 'spread', 'total')
        attempts = worker.progress['novig_recent_book_attempts']
        publications = worker.progress['novig_detail_publications']
        assert len(attempts) == len(publications) == 3
        for attempt, published in zip(attempts, publications, strict=True):
            assert attempt['receipt_id'] == published['receipt_id']
            assert attempt['operation_id'] == published['operation_id']
            assert published['book_sequence'] == 4133
            assert published['http_ms'] == 120
            assert published['disposition'] == 'committed'
            assert published['monitor_wait_ms'] == 0
            assert published['book_remaining_ms_at_commit'] > 0

    asyncio.run(run())


def test_optional_catalog_does_not_delay_the_next_turn_during_paid_ingress(monkeypatch):
    async def run():
        worker = _worker(lambda: CUTOFF)
        sent = []

        async def batches(*args):
            yield False, {'extra': {'venue': 'novig'}}, None
            yield True, {'quote': {'venue': 'novig'}}, {'pregame_main': False}

        def write(rows, *, timing, exact_quote):
            assert exact_quote
            sent.extend(rows)
            return dict(state='ready', published=1)

        monkeypatch.setattr(worker, '_novig_batches', batches)
        monkeypatch.setattr(worker, 'write', write)
        for _ in range(2):
            assert await asyncio.wait_for(worker.read_novig(None, {'quote': {}}, CUTOFF), 1)
        assert sent == ['quote', 'quote']
        assert worker.progress['novig_catalog_deferred']['reason'] == SGO_MONITOR_ADMISSION_PENDING

    asyncio.run(run())


def test_optional_catalog_timeout_does_not_interrupt_exact_quote_publication(monkeypatch):
    from psycopg.errors import QueryCanceled

    async def run():
        worker = _worker(lambda: CUTOFF)
        worker.monitor_admission_idle().set()
        deadline = (CUTOFF + timedelta(seconds=5)).isoformat()

        async def batches(*args):
            yield False, {'catalog': {'venue': 'novig'}}, None
            yield True, {'quote': {'venue': 'novig', 'valid_until': deadline}}, dict(book_valid_until=deadline)

        def write(rows, *, timing=None, exact_quote=False):
            if 'catalog' in rows:
                assert not exact_quote
                raise QueryCanceled('optional catalog projection timed out')
            assert exact_quote and list(rows) == ['quote']
            timing.update(commit_observed_by=CUTOFF.isoformat(), published_rows=1)
            return dict(state='ready', published=1)

        monkeypatch.setattr(worker, '_novig_batches', batches)
        monkeypatch.setattr(worker, 'write', write)
        for _ in range(2):
            assert await worker.read_novig(None, {'quote': {}}, CUTOFF)
        assert [sample['disposition'] for sample in worker.progress['novig_detail_publications']] == [
            'committed', 'committed']
        assert worker.progress['novig_catalog_deferred']['reason'] == 'native_publication_timeout'
        assert worker.progress['feed_activity']['novig'].get('state') != 'deferred'

    asyncio.run(run())


def test_worker_failure_has_a_terminal_phase_without_leaking_the_exception():
    async def run():
        worker = _worker(lambda: CUTOFF)

        async def fail(mid, cutoff, *, on_dispatch):
            on_dispatch(CUTOFF + timedelta(milliseconds=350))
            raise ExceptionGroup('private', [RuntimeError('secret exception payload')])

        plan, _ = worker._book_plan('novig')
        with pytest.raises(ExceptionGroup):
            await worker.read_novig(SimpleNamespace(read_book=fail), plan, CUTOFF + timedelta(seconds=6))
        attempts = worker.progress['novig_recent_book_attempts']
        failed, = [attempt for attempt in attempts if attempt['started_at']]
        assert failed['reason'] == 'worker_exception'
        assert failed['failure_phase'] == 'http'
        assert failed['failure']['exception'] == 'RuntimeError'
        assert failed['admission_wait_before_http_ms'] == failed['selection_to_http_ms'] == 350
        assert failed['response_at'] is None
        assert 'secret' not in json.dumps(attempts)
        assert worker.progress['novig_book_turn']['ended_before_dispatch'] == {'turn_interrupted': 2}

    asyncio.run(run())


def test_commit_observed_after_original_deadline_is_counted_separately(monkeypatch):
    async def run():
        worker = _worker(lambda: CUTOFF)

        async def save(chunk, *, timing):
            timing.update(commit_observed_by=(CUTOFF + timedelta(seconds=5)).isoformat(), published_rows=1)
            return True

        monkeypatch.setattr(worker, 'save', save)
        timing = dict(receipt_at=CUTOFF.isoformat(), book_valid_until=(CUTOFF + timedelta(seconds=5)).isoformat())
        await worker._publish_novig_detail({}, timing, 0)
        assert timing['disposition'] == 'commit_observed_after_deadline'
        assert timing['receipt_to_commit_ms'] == 5000
        assert timing['book_remaining_ms_at_commit'] == 0

    asyncio.run(run())


@pytest.mark.parametrize('expired', [False, True])
def test_independent_sql_timeout_closes_one_market_and_keeps_its_peer(monkeypatch, expired):
    from psycopg.errors import QueryCanceled

    async def run():
        worker = _worker(lambda: CUTOFF)
        rejected = []
        deadline = (CUTOFF + timedelta(seconds=5)).isoformat()

        async def batches(*args):
            for market_id in ('blocked', 'healthy'):
                expires = CUTOFF.isoformat() if expired and market_id == 'blocked' else deadline
                yield True, {market_id: dict(venue='novig', valid_until=expires)}, dict(
                    market_id=market_id, book_valid_until=expires)

        def write(rows, *, timing, exact_quote):
            assert exact_quote
            if 'blocked' in rows:
                timing['exact_outcomes'] = {'blocked': {'revision': 'rolled-back'}}
                raise QueryCanceled('private details')
            timing.update(commit_observed_by=CUTOFF.isoformat(), published_rows=1)
            return dict(state='ready', published=1)

        monkeypatch.setattr(worker, '_novig_batches', batches)
        monkeypatch.setattr(worker, 'write', write)
        monkeypatch.setattr(worker, '_record_quote_rejection', lambda rows, reason: rejected.append((list(rows), reason)))
        assert await worker.read_novig(None, {'plan': {}}, CUTOFF)
        first, second = worker.progress['novig_detail_publications']
        reason = 'native_publication_timeout'
        assert first['disposition'] == reason and rejected == [(['blocked'], reason)]
        assert 'exact_outcomes' not in first
        assert first['failure']['sqlstate'] == '57014'
        assert second['disposition'] == 'committed'

    asyncio.run(run())


def test_fresh_reschedule_cannot_fall_back_to_the_selected_kickoff():
    async def run():
        from app.collection.novig_experiment_depth import PublicEventDepth

        worker = _worker(lambda: CUTOFF)
        plan = {key: dict(row, phase_valid_until=CUTOFF.isoformat()) for key, row in worker.bindings.items()
                if row['market_id'] == uid(10)}
        kickoff = CUTOFF + timedelta(hours=1)
        proof = dict(receipt(), status=200, sha256='3' * 64)

        async def metadata(*args, **kwargs):
            return dict(eventId=uid(1), status='OPEN_PREGAME', league='NCAAB',
                        startsTs=int(kickoff.timestamp()*1000)), proof, None

        async def inventory(*args, **kwargs):
            return PublicEventDepth({}, (), 'unavailable')

        client = SimpleNamespace(read_event_metadata=metadata, read_event=inventory)
        (urgent, revoked, timing), = [batch async for batch in worker._novig_batches(
            client, plan, CUTOFF + timedelta(seconds=6))]
        assert urgent and timing is None and set(revoked) == set(plan)
        assert all(book['reason'] == 'native_identity_changed' and not book['levels'] for book in revoked.values())
        attempt, = worker.progress['novig_recent_book_attempts']
        assert attempt['reason'] == 'native_schedule_changed'
        assert attempt['started_at'] is None and not worker.attempted

    asyncio.run(run())


def test_queued_exact_pairs_observe_fifo_across_different_execution_deadlines():
    async def run():
        worker = _worker(lambda: CUTOFF)
        order = []

        async def batches(*args):
            for name, seconds in (('later', 5), ('first', 2), ('second', 2)):
                yield True, {name: {}}, dict(pregame_main=True,
                    book_valid_until=(CUTOFF + timedelta(seconds=seconds)).isoformat())

        async def save(batch, *, timing):
            order.append((next(iter(batch)), timing['ordered_queue_depth']))
            return True

        worker._novig_batches = batches
        worker.save = save
        assert await worker.read_novig(None, worker.bindings, CUTOFF)
        assert order == [('later', 0), ('first', 1), ('second', 2)]

    asyncio.run(asyncio.wait_for(run(), 2))


def test_later_arrival_with_earlier_deadline_cannot_jump_the_queue():
    async def run():
        worker = _worker(lambda: CUTOFF)
        release = Event()
        started = Event()
        order = []

        async def batches(*args):
            for name, seconds in (('active', 5), ('later', 4), ('due', 2)):
                deadline = (CUTOFF + timedelta(seconds=seconds)).isoformat()
                yield True, {name: dict(venue='novig', valid_until=deadline)}, dict(
                    pregame_main=True, book_valid_until=deadline)
                if name == 'active':
                    assert await asyncio.to_thread(started.wait, 2)
                await asyncio.sleep(0)
            release.set()

        def write(rows, *, timing, exact_quote):
            assert exact_quote
            order.extend(rows)
            started.set()
            assert release.wait(2)
            return dict(state='ready', published=1)

        worker._novig_batches = batches
        worker.write = write
        assert await worker.read_novig(None, worker.bindings, CUTOFF)
        assert order == ['active', 'later', 'due']

    asyncio.run(run())


@pytest.mark.parametrize('spent_turn', [False, True])
def test_serialization_retry_uses_writer_budget_and_preserves_original_evidence(monkeypatch, spent_turn):
    from psycopg.errors import SerializationFailure
    from app.collection import native_trading

    async def run():
        worker = _worker(lambda: CUTOFF)
        original = dict(venue='novig', valid_until=CUTOFF.isoformat(), sequence=51)
        timing = dict(independent_quote=True, book_valid_until=original['valid_until'])
        clock, attempts, rejected = [0], [], []

        def write(rows, *, timing, exact_quote):
            assert exact_quote and rows == {'a': original}
            attempts.append(rows['a'])
            if len(attempts) == 1:
                if spent_turn:
                    clock[0] += native_trading.READ_SECONDS
                raise SerializationFailure()
            return dict(state='ready', published=1)

        monkeypatch.setattr(native_trading, 'monotonic', lambda: clock[0])
        monkeypatch.setattr(worker, 'write', write)
        monkeypatch.setattr(worker, '_record_quote_rejection', lambda rows, reason: rejected.append(reason))
        assert await worker.save({'a': original}, timing=timing) == (not spent_turn)
        assert len(attempts) == (1 if spent_turn else 2)
        assert rejected == (['native_publication_serialization_conflict'] if spent_turn else [])

    asyncio.run(run())


@pytest.mark.parametrize('action', ['stop', 'pause', 'cancel', 'expire', 'supersede', 'blocked'])
def test_busy_market_wait_is_bounded_and_respects_authority_and_original_ticket(monkeypatch, action):
    async def run():
        now = CUTOFF
        worker = _worker(lambda: now)
        deadline = now + timedelta(milliseconds=10 if action == 'expire' else 5000)
        original = dict(venue='novig', valid_until=deadline.isoformat(), sequence=51)
        replacement = dict(original, sequence=52)
        timing = dict(independent_quote=True, book_valid_until=original['valid_until'])
        attempts, waits, rejected = [], [], []

        def write(rows, *, timing, exact_quote):
            assert exact_quote and rows == {'a': original}
            attempts.append(rows['a'])
            if action == 'expire' and len(attempts) == 2:
                assert now > deadline == datetime.fromisoformat(rows['a']['valid_until'])
                timing.update(commit_observed_by=now.isoformat(), published_rows=1)
                return dict(state='ready', published=1)
            timing.update(lock_stage='exact_market', disposition='native_publication_lock_timeout')
            return dict(state='deferred', reason='native_publication_lock_timeout', retry_market=True)

        async def wait(delay):
            nonlocal now
            assert not worker.exact_publication_turn.locked()
            assert delay > 0
            waits.append(delay)
            now += timedelta(seconds=delay)
            if action == 'stop':
                worker.owner.service.globally_stopped = True
            elif action == 'pause':
                worker.owner.service.paused_sources.add('novig')
            elif action == 'cancel':
                raise asyncio.CancelledError()
            elif action == 'supersede':
                worker.pending_publications['a'] = replacement

        monkeypatch.setattr('app.collection.native_trading.asyncio', SimpleNamespace(sleep=wait))
        monkeypatch.setattr(worker, 'write', write)
        monkeypatch.setattr(worker, '_record_quote_rejection', lambda rows, reason: rejected.append(reason))
        if action == 'cancel':
            with pytest.raises(asyncio.CancelledError):
                await worker.save({'a': original}, timing=timing)
        else:
            accepted = await worker.save({'a': original}, timing=timing)
            assert accepted == (action in ('supersede', 'expire'))
            assert timing.get('disposition') == {
                'stop': 'stopped', 'pause': 'native_source_paused',
                'expire': None, 'supersede': 'superseded_before_calculation',
                'blocked': 'native_publication_lock_timeout',
            }[action]
        assert 0 < len(waits) == timing['market_retries'] <= 5
        assert sum(waits) <= .5
        assert len(attempts) == (len(waits) + 1 if action in ('blocked', 'expire') else 1)
        assert rejected == ([timing['disposition']] if action == 'blocked' else [])
        assert worker.pending_publications == ({'a': replacement} if action == 'supersede' else {})

    asyncio.run(run())
