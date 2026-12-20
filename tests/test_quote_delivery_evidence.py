"""Portable controls for the dashboard's historical reads and compact receipts."""

import asyncio
from contextlib import nullcontext
from datetime import datetime, timezone
from fractions import Fraction as F
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from multidict import MultiDict
import pytest

from app.dashboard import novig_verify as api
from app.dashboard.dashboard_worktable import DashboardWorktable
from app.dashboard.receipt_audit import _retained_page, _summary_items
from app.research import novig_quote_check as check
from app.storage import acquisition_snapshot as admission
from app.storage.sgo_receipt_audit import page_evidence
from tests.test_novig_paper_automation import paper_read_fixture


def test_cancel_during_first_board_build_preserves_cancellation():
    async def run():
        started = asyncio.Event()

        async def build():
            started.set()
            await asyncio.Event().wait()

        board = DashboardWorktable(None, build)
        publisher = asyncio.create_task(board.run())
        await started.wait()
        publisher.cancel()
        with pytest.raises(asyncio.CancelledError):
            await publisher
        assert board.default.snapshot is None

    asyncio.run(run())


def test_prior_sweep_fallback_requires_the_whole_receipt_and_exact_membership():
    now = datetime.now(timezone.utc)
    row = dict(attempt_id='attempt', pull_id='pull', received_at=now,
               receipt_sha256='a' * 64, membership=dict(event_ids=['game']))
    page = dict(row, received_at=now.isoformat(), confirmed_event_ids=['game', 'wrong'],
                confirmed_families={'game': ['spread', 'total'], 'wrong': ['moneyline']})
    for key in ('attempt_id', 'pull_id', 'receipt_sha256', 'received_at'):
        assert _retained_page(row, [dict(page, **{key: None})]) is None
    evidence = _retained_page(row, [page])
    item, = _summary_items(evidence['events'], [], {})
    assert item['locator'] == 'game' and item['unconfirmed_main_families'] == ['moneyline']
    assert item['reference_delivery'] == 'unobserved' and not item['destinations']


def test_recorded_reads_remain_on_the_displayed_revision_without_any_provider(tmp_path):
    _, book, record = paper_read_fixture(tmp_path)
    now = datetime.now(timezone.utc)
    offer, a, b = 'e' * 64, 'a' * 64, 'b' * 64

    def read(_connector, identity, recorded_only):
        assert recorded_only and identity[0] == offer
        if identity[1] == 'c' * 64:
            raise check.ObservationUnavailable
        revision = identity[1] or b
        row = dict(id=offer, revision=revision, game='Game', selection_label='Home -1.5',
                   posted={}, display=dict(posted_odds=None, fair_odds=None))
        quote = dict(book, received_at=now.isoformat(), valid_until=now.isoformat(),
                     sequence=17 if revision == a else 18, levels=[dict(price='.36', quantity='20500')])
        return dict(row=row, book=quote, record=record), None, None, now

    async def run():
        route = api._Verification('recorded')
        for revision, expected in ((a, a), ('c' * 64, None), (None, b)):
            query = MultiDict(offer=offer)
            if revision:
                query['revision'] = revision
            request = SimpleNamespace(query=query, path=api.RECORDED_ROUTE if revision else api.RECORDED_LATEST_ROUTE)
            response = await route.request(request)
            data = json.loads(response.body)
            if expected is None:
                assert response.status == 410 and data['reason'] == 'novig_snapshot_unavailable'
                continue
            assert response.status == 200 and data['revision'] == expected
            saved = data['dashboard']
            assert saved['book']['sequence'] == (17 if expected == a else 18)
            assert saved['book']['available_best_ask_quantity'] == '20500'
            assert saved['native_market']['market_id'] == 'production-market'
            assert saved['stake_ev_as_displayed'] is None
            assert not {'paper', 'production'}.intersection(data)

    with (patch.object(check, 'read_snapshot', side_effect=read),
          patch.object(api, 'NovigExperimentDepth') as public,
          patch.object(check, 'check_paper_quote') as paper):
        asyncio.run(run())
        public.assert_not_called()
        paper.assert_not_called()


@pytest.mark.parametrize('levels, expected', [
    ([('.36', '20500')], (F('73.8'), 20500, 0)),
    ([('.35', '1000'), ('.36', '20000'), ('.37', '90000')], (F('75.50'), 21000, 500)),
    ([('.37', '11000')], (0, 0, -20500)),
    ([], (0, 0, -20500)),
])
def test_depth_change_at_original_limit_excludes_worse_asks(levels, expected):
    saved = dict(levels=[dict(price='9/25', quantity='20500')], payout_usd='1/100')
    assert check._depth_at_limit(saved, [dict(price=p, quantity=q) for p, q in levels]) == expected


def test_page_summary_does_not_infer_a_main_price_or_a_visible_quote_from_membership():
    receipt = dict(attempt_id='attempt', membership=dict(event_ids=['game', 'metadata']))
    observations = [('moneyline', False, 'unchanged'), ('spread', False, 'admitted'),
                    ('total', True, 'admitted'), ('total', False, 'withdrawn'), ('total', False, 'excluded')]
    rows = [dict(id=i, event_id='game', facts=dict(market=family, period='game', alternate=alt,
                 available=outcome != 'withdrawn')) for i, (family, alt, outcome) in enumerate(observations)]
    outcomes = {i: (outcome, 'revision', None) for i, (_, _, outcome) in enumerate(observations)}
    proof = page_evidence(receipt, {'game', 'metadata', 'missing'}, rows, outcomes)
    items = _summary_items(proof['events'], [], {'game': 'pending'})
    game, metadata = items
    assert game['reference_delivery'] == 'pending'
    assert game['confirmed_main_families'] == ['moneyline', 'spread']
    assert game['unconfirmed_main_families'] == ['total']
    assert game['destinations']['reference_counts'] == dict(unchanged=1, admitted=2, withdrawn=1, excluded=1)
    assert metadata['reference_delivery'] == 'unobserved'
    assert metadata['reason'] == 'event_metadata_only'
    full = dict(locator='game', disposition='admitted', destinations={'links': ['exact']})
    merged = _summary_items(proof['events'], [full], {'game': 'drained'})
    assert len(merged) == 2 and merged[0]['destinations']['links'] == ['exact']
    assert merged[0]['reference_delivery'] == 'drained'
    assert page_evidence(dict(receipt, membership=dict(event_ids=list(range(26)))), {}, [], {}) is None


def test_optional_summary_cannot_block_paid_acceptance_or_retry_a_membership_error():
    db = Mock()
    db.transaction.side_effect = nullcontext
    receipt = dict(pull_id='pull', membership=dict(event_ids=['a']))
    retrieval = dict(requested_event_ids=['a'])
    with (patch.object(admission, '_accept_receipt', side_effect=[ValueError('research_sql_runway'), True]) as accept,
          patch.object(admission, 'finish') as finish):
        admission.accept_working_receipt(db, receipt, retrieval=retrieval, evidence={'events': {}})
        assert accept.call_count == 2
        assert all(call.kwargs['release_lease'] and call.kwargs['ordinary'] for call in accept.call_args_list)
        finish.assert_called_once_with(db, 'pull', 'partial',
                                       details=dict(reason='working_surface_only', event_retrieval=retrieval))
    with (patch.object(admission, '_accept_receipt', side_effect=ValueError('acquisition_response_membership_contradictory')) as accept,
          pytest.raises(ValueError, match='membership_contradictory')):
        admission.accept_working_receipt(db, receipt, retrieval=retrieval, evidence={'events': {}})
    accept.assert_called_once()


def test_opt_in_delivery_clocks_cover_unchanged_markets_and_games_only():
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from app.dashboard.request_guard import dashboard_guard

    async def exercise():
        async def unchanged(request):
            return web.Response(status=304)

        app = web.Application(middlewares=[dashboard_guard(SimpleNamespace(), logger=__name__)])
        paths = ['/api/research/dashboard', '/api/research/data-upcoming', '/unrelated']
        for path in paths:
            app.router.add_get(path, unchanged)
        async with TestClient(TestServer(app)) as client:
            for path in paths:
                ordinary = await client.get(path)
                assert 'X-Predict-Handler-Start' not in ordinary.headers
                traced = await client.get(path, headers={'X-Predict-Delivery-After': 'start'})
                assert traced.status == 304
                if path == '/unrelated':
                    assert 'X-Predict-Handler-Start' not in traced.headers
                else:
                    start = datetime.fromisoformat(traced.headers['X-Predict-Handler-Start'])
                    end = datetime.fromisoformat(traced.headers['X-Predict-Handler-End'])
                    assert start.tzinfo == timezone.utc and start <= end

    asyncio.run(exercise())
