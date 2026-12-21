"""Exercise maintenance rotation without an installed database or live feeds."""

from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timezone
import json
from time import monotonic
from unittest.mock import Mock

import pytest
from psycopg.errors import DiskFull, SerializationFailure

from app.collection.current_database import prepare_sgo_current, validate_sgo_page
from app.collection.sportsgameodds_adapter import parse_page
from app.collection.sportsgameodds_current_rows import current_rows
from app.storage import native_trading
from app.storage.current_rows import prepare
from app.storage.native_trading_sgo_publication import REFERENCE_BATCH, drain_references
from app.storage.sportsgameodds_reference import prepare_frames, prepare_page, validate_rows
from tests.test_sgo_monitor_admission_sql import full_slate_pages


AT = datetime(2026, 12, 20, 14, 32, tzinfo=timezone.utc)


def test_prepared_page_cannot_be_reused_for_changed_inputs():
    from app.collection.current_database import _SgoPreparation
    from app.dashboard.current_contract import packed_size

    row = dict(receipt_sha256='b' * 64, prices=[dict(line='1/2', team='Montréal', price='+120')])
    retry = _SgoPreparation()
    assert retry.measure(row) == retry.measure(deepcopy(row)) == packed_size(row)
    row['prices'][0]['price'] = '+121'
    with pytest.raises(ValueError, match='sgo_page_changed_during_retry'):
        retry.measure(row)


def test_prepared_sgo_batch_is_identical_and_does_not_mutate_accepted_records():
    traces = []
    for group in full_slate_pages(AT):
        start = monotonic()
        parsed = parse_page(json.dumps(dict(success=True, data=group)).encode(), AT.isoformat())
        records = current_rows(parsed, parsed.receipt_sha256)[0]
        refs = prepare_page(parsed)
        page = dict(source='sportsgameodds', records=records, receipt_sha256=parsed.receipt_sha256,
                    sgo_reference_rows=refs, sgo_event_frames=prepare_frames(parsed, refs),
                    event_scopes={row['event_id']: row['league'] for row in parsed.events},
                    complete_venues=[], received_at=AT.isoformat())
        before = deepcopy(page)
        links = validate_sgo_page(page)
        validate_rows(refs)
        prepared = prepare_sgo_current(records)
        traces.append((len(group), len(refs), len(links), round(monotonic()-start, 4)))
        assert list(prepared.values()) == [prepare(row) for row in records]
        assert {row['contract_id'] for row in prepared.values()} == links.keys()
        assert page == before
    assert [row[:2] for row in traces] == [(25, 1750), (25, 1750), (13, 904)]
    print("Portable (games, refs, offers, preparation seconds incl. fixture copy, no SQL)", traces)


def scripted_turn(db, event, ids, *, revision='a', cursor='', held=True):
    pending = dict(event_id=event, revision=revision*64, receipt_id='sgo:' + revision,
                   receipt_sha256=revision*64, received_at=AT, after_offer_id=cursor)
    rows = [dict(id=cid, book=dict(venue='novig', event_id=event, market_id='m',
                                    valid_until=AT.isoformat()), record={}) for cid in ids]
    db.reset_mock()
    db.transaction.return_value = nullcontext()
    db.execute.side_effect = [Mock(fetchone=lambda: pending), Mock(fetchall=lambda: rows),
                              [dict(held=held, pos=1, key=-7)],
                              Mock(fetchone=lambda: dict(pid=42, operation='insert', completed=False))]


@pytest.mark.parametrize('failure', ['busy', 'capacity', 'disk', 'serialization'])
def test_deferred_generation_rotates_and_isolates_failed_batch(monkeypatch, failure):
    db, rotation = Mock(), {}
    publish = Mock(return_value=dict(state='deferred', reason='native_snapshot_capacity', published=1))
    if failure in ('disk', 'serialization'):
        publish.side_effect = DiskFull() if failure == 'disk' else SerializationFailure()
    monkeypatch.setattr(native_trading, 'publish', publish)
    scripted_turn(db, 'a', ['1', '2'], held=failure != 'busy')
    first = drain_references(db, at=AT, rotation=rotation)
    assert first['state'] == 'deferred' and first['published'] == 0
    trace = first['reference_turn']
    assert trace['cursor_before'] == trace['cursor_after'] == ''
    assert trace['generation'] == 'a'*64 and trace['heads'] == ['1', '2']
    assert all('UPDATE public' not in call.args[0] for call in db.execute.call_args_list)
    if failure == 'busy':
        assert trace['holder']['pid'] == 42 and trace['lock_key'] == -7
        publish.assert_not_called()
    publish.side_effect = None
    publish.return_value = dict(state='ready', published=1)
    scripted_turn(db, 'b', ['3'])
    second = drain_references(db, at=AT, rotation=rotation)
    assert db.execute.call_args_list[0].args[1] == ([], 'a')
    assert second['reference_turn']['cursor_after'] == '3'
    assert db.execute.call_args.args[1] == ('3', AT, [], 'b', 'a'*64)
    assert publish.call_args.kwargs['reference_only']
    assert publish.call_args.kwargs['sgo_delivery']['3']['receipt_id'] == 'sgo:a'
    scripted_turn(db, 'a', ['2'])
    drain_references(db, at=AT, rotation=rotation)
    assert db.execute.call_args_list[1].args[1][-1] == 1
    assert publish.call_args.args[1]['2']['valid_until'] == AT.isoformat()
    rotation['retry']['a'] = ('a'*64, '1')
    scripted_turn(db, 'a', ['1', '2'], revision='c')
    drain_references(db, at=AT, rotation=rotation)
    assert db.execute.call_args_list[1].args[1][-1] == REFERENCE_BATCH
    assert db.execute.call_args.args[1] == ('2', AT, [], 'a', 'c'*64)
    assert 'revision=%s' in db.execute.call_args.args[0]


def test_paused_source_never_opens_a_reference_turn():
    db = Mock()
    assert drain_references(db, at=AT, paused=['sportsgameodds']) is None
    db.execute.assert_not_called()


def test_material_hints_are_bounded_and_keep_the_earliest_unserved_game():
    from app.collection.native_trading import MAX_REFERENCE_HINTS, _merge_changed_events

    events = tuple(map(str, range(MAX_REFERENCE_HINTS + 1)))
    assert _merge_changed_events(events[:2], events) == events[:-1]


def test_foreground_hints_are_bounded_and_heartbeats_expire_without_waking_sql(monkeypatch):
    from app.collection import native_trading as collector
    from app.storage.native_trading_views import VIEW_LIMIT, VIEW_TTL, valid_view_ids

    worker = collector.NativeTrading(None)
    seconds = 0
    monkeypatch.setattr(collector, "monotonic", lambda: seconds)
    worker.maintenance_work.clear()
    ids = [f"{number:064x}" for number in range(5 * VIEW_LIMIT)]
    for invalid in (ids[0], None, [0], [None], [], ids[:VIEW_LIMIT + 1]):
        assert not valid_view_ids(invalid)
    for bad in ("", "1", "g" * 64, "A" * 64, ids[0] + ",!", ",".join(ids[:VIEW_LIMIT + 1])):
        worker.note_visible(bad)
    assert not worker.maintenance_work.is_set() and not worker.visible_offers()
    for start in range(0, len(ids), VIEW_LIMIT):
        worker.note_visible(",".join(ids[start:start + VIEW_LIMIT]))
    assert worker.maintenance_work.is_set()
    assert len(worker.visible_offers()) == 4 * VIEW_LIMIT
    assert not set(ids[:VIEW_LIMIT]).intersection(worker.visible_offers())
    worker.maintenance_work.clear()
    seconds += 10
    worker.note_visible(",".join([ids[-1], ids[-1]]))
    assert not worker.maintenance_work.is_set()
    seconds = VIEW_TTL
    assert worker.visible_offers() == (ids[-1],)
    seconds += 10
    assert not worker.visible_offers()


def test_foreground_priority_never_overrides_novig_pause_stop_or_book_turn_limit():
    import asyncio
    from datetime import timedelta
    from types import SimpleNamespace

    from app.collection.native_trading import BOOKS_PER_TURN, NativeTrading
    from app.collection.native_trading_novig import bindings
    from app.collection.novig_experiment_depth import PublicBookDepth
    from tests.test_novig_experiment_depth import CUTOFF, binding, market, receipt

    async def exercise():
        limit = BOOKS_PER_TURN["novig"]
        specs = [binding(i, f"-{i}.5") for i in range(10, 10 + 2 * limit)]
        proof = dict(receipt(), status=200, sha256="1" * 64)
        raw = {spec["market_id"]: dict(market(spec), receipt=proof) for spec in specs}
        event = dict(eventId=specs[0]["event_id"], league="NCAAB", status="OPEN_PREGAME",
                     startsTs=next(iter(raw.values()))["startsTs"])
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources={"novig"})
        worker = NativeTrading(SimpleNamespace(service=service), now=lambda: CUTOFF)
        worker.bindings = bindings(event, raw, proof, at=CUTOFF, dashboard=True)
        ordinary, _ = worker._book_plan("novig")
        # Foreground demand for an unplanned market must only affect reference work.
        cid = next(key for key in worker.bindings if key not in ordinary)
        for _ in range(100):
            worker.note_visible(cid)
        assert worker.visible_offers() == (cid,)
        assert worker._book_plan("novig")[0] == ordinary
        requests = []

        async def read_book(mid, cutoff, *, on_dispatch):
            requests.append(mid)
            assert on_dispatch(CUTOFF) is not False
            return PublicBookDepth(None, None, "unavailable")

        async def turn():
            plan, _ = worker._book_plan("novig")
            batches = worker._novig_batches(SimpleNamespace(read_book=read_book), plan, CUTOFF + timedelta(seconds=1))
            assert [batch async for batch in batches] == []

        await turn()
        service.paused_sources.clear()
        service.globally_stopped = True
        await turn()
        assert not requests and not worker.attempted
        service.globally_stopped = False
        await turn()
        assert len(requests) == limit and set(requests) == {row["market_id"] for row in ordinary.values()}
        worker.note_visible(cid)
        await turn()
        assert len(requests) == 2 * limit and set(requests) == set(raw)
        await turn()
        assert len(requests) == 2 * limit

    asyncio.run(exercise())


@pytest.mark.parametrize('parked', [[], ['novig']])
def test_material_wake_joins_after_due_quote_then_resumes_catalog_fifo(monkeypatch, parked):
    import asyncio
    from types import SimpleNamespace

    from app.collection.native_trading import NativeTrading

    async def exercise():
        loop = asyncio.get_running_loop()
        sink = SimpleNamespace(native_reference_wake=None)
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set(), sink=sink)
        worker = NativeTrading(SimpleNamespace(service=service, _near_checkpoint=lambda: False), now=lambda: AT)
        worker.maintenance_work.clear()
        worker.reference_rotation["changed_events"] = ("earlier", "material")
        finished = asyncio.Event()
        order = []

        def write():
            events = worker.reference_rotation.pop("changed_events", ())
            if events:
                order.append(events)
                return dict(published=2, reference_turn=dict(event_id=events[0], disposition="published",
                                                            completed=True, paused_venues=parked))
            loop.call_soon_threadsafe(finished.set)
            return None

        async def visit(label, *, due=False):
            async with worker._publication_slot(due=due):
                order.append(label)

        monkeypatch.setattr(worker, "_write_maintenance", write)
        async with worker._publication_slot(due=False):
            maintenance = asyncio.create_task(worker.maintain_publication())
            catalog = asyncio.create_task(visit("catalog"))
            due = asyncio.create_task(visit("due", due=True))
            await asyncio.sleep(0)
            sink.native_reference_wake(("material", "second"))
            sink.native_reference_wake(("second", "third"))
            await asyncio.sleep(0)
        try:
            await asyncio.gather(due, catalog, finished.wait())
        finally:
            maintenance.cancel()
            await asyncio.gather(maintenance, return_exceptions=True)
        assert order == ["due", ("earlier", "material", "second", "third"), "catalog"]
        status = worker.progress["workers"]["native_publication_maintenance"]
        assert status["published_references"] == 2
        assert status.get("completed_generations", 0) == (0 if parked else 1)
        turn, = status["reference_turns"]
        assert turn["slot_wait_ms"] >= 0
        assert turn["writer_eligible_at"] == turn["commit_observed_by"] == AT.isoformat()
        assert sink.native_reference_wake is None

    asyncio.run(asyncio.wait_for(exercise(), 2))


def test_failed_references_yield_to_identity_across_checkpoint_and_honor_stop(monkeypatch):
    from types import SimpleNamespace

    from app.collection.native_trading import NativeTrading
    from app.storage import native_trading_sgo_publication as publication

    db = Mock()
    db.transaction.return_value = nullcontext()
    db.execute.return_value.fetchone.return_value = dict(held=True)
    service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set())
    owner = SimpleNamespace(service=service, _near_checkpoint=lambda: False)
    worker = NativeTrading(owner, connector=lambda: nullcontext(db), now=lambda: AT)
    worker.last_pruned = AT
    monkeypatch.setattr(worker, '_publication_pauses', lambda db: service.paused_sources)
    reference = Mock(return_value=dict(state='deferred', reason='native_snapshot_capacity', published=0))
    identity = Mock(return_value=dict(published=1))
    monkeypatch.setattr(publication, 'drain_references', reference)
    monkeypatch.setattr(publication, 'drain_identity', identity)
    for _ in range(8):
        assert worker._write_maintenance()['state'] == 'deferred'
    owner._near_checkpoint = lambda: True
    assert worker._maintenance_window_open()
    service.paused_sources.add('sportsgameodds')
    assert worker._write_maintenance() is None
    service.paused_sources.clear()
    service.globally_stopped = True
    assert worker._write_maintenance() is False
    identity.assert_not_called()
    service.globally_stopped = False
    assert worker._write_maintenance()['published'] == 1
    identity.assert_called_once_with(db, at=AT, paused=set(), check_policy=True)
    assert reference.call_count == 8


def test_new_visible_demand_promotes_waiting_ticket_once_at_catalog_boundary():
    import asyncio

    from app.collection.native_trading import NativeTrading

    async def exercise():
        worker = NativeTrading(None, now=lambda: AT)
        worker.reference_rotation["resume"] = "previous-material"
        order = []

        async def visit(label, **options):
            async with worker._publication_slot(**options):
                order.append(label)

        for repaying in (False, True):
            worker.reference_rotation["material_due"] = repaying
            worker.view_requested = False
            async with worker._publication_slot(due=False):
                queue = [asyncio.create_task(visit("catalog", due=False)),
                         asyncio.create_task(visit("maintenance", due=False, maintenance=True)),
                         asyncio.create_task(visit("due", due=True))]
                await asyncio.sleep(0)
                assert worker.maintenance_ticket == worker.ordinary_publications[-1]
                worker.note_visible(("1" if repaying else "0") * 64)
            await asyncio.gather(*queue)
            assert worker.maintenance_ticket is None
        assert order == ["due", "maintenance", "catalog", "due", "catalog", "maintenance"]

    asyncio.run(asyncio.wait_for(exercise(), 2))


def test_visible_probe_miss_preserves_ordinary_and_material_obligations():
    db = Mock()
    db.execute.return_value.fetchone.return_value = None
    rotation = dict(resume="first", last_event="prior", changed_events=("next",), visible_offers=("0"*64,))
    before = deepcopy(rotation)
    assert drain_references(db, at=AT, rotation=rotation, foreground_only=True) is None
    assert rotation == before


def test_productive_backlog_alternates_with_oldest_catalog_even_across_due_quotes():
    import asyncio

    from app.collection.native_trading import NativeTrading

    async def exercise():
        worker = NativeTrading(None, now=lambda: AT)
        worker.reference_backlog = True
        order = []

        async def visit(label, **options):
            async with worker._publication_slot(**options):
                order.append(label)

        for previous in (False, True):
            async with worker._publication_slot(due=False, maintenance=previous):
                queue = [asyncio.create_task(visit("first", due=False)),
                         asyncio.create_task(visit("second", due=False)),
                         asyncio.create_task(visit("maintenance", due=False, maintenance=True)),
                         asyncio.create_task(visit("due", due=True))]
                await asyncio.sleep(0)
            await asyncio.gather(*queue)
        assert order == ["due", "maintenance", "first", "second",
                         "due", "first", "maintenance", "second"]

    asyncio.run(asyncio.wait_for(exercise(), 2))
