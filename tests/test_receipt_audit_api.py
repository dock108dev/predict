"""The installed read route bounds input, execution, and response size."""

import asyncio
from dataclasses import asdict
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from aiohttp.test_utils import TestClient, TestServer
from yarl import URL

from app.dashboard.data_flow_audit import encode
from app.dashboard.receipt_audit_api import PATH, RECENT_WINDOW
from app.dashboard.workspace_app import create_app


def fixture(scope):
    return dict(contract='predict-receipt-audit-1', scope=asdict(scope),
                generated_at=scope.end, sections={'incoming': dict(state='empty', rows=[])},
                evidence_gaps=[], provider_requests=0, scheduled_calculations=0)


def test_audit_route_reuses_workspace_security_and_bookmarks():
    async def check():
        forbidden = Mock(side_effect=AssertionError('A read invoked a collection control'))
        provider = SimpleNamespace(stop=forbidden, pause=forbidden, recover=forbidden, status=forbidden)
        report = Mock(side_effect=fixture)
        with patch('app.dashboard.receipt_audit.report', report):
            async with TestClient(TestServer(create_app(provider))) as client:
                response = await client.get(PATH)
                assert response.status == 200
                scope = report.call_args.args[0]
                assert scope.end - scope.start == RECENT_WINDOW
                assert await response.read() == encode(fixture(scope)).encode()
                assert response.headers['Cache-Control'] == 'no-store'
                assert 'raw' not in await response.text()
                report.reset_mock()

                for selection in ('?start=2026-12-10T18:00:00Z', '?source=novig&source=kalshi',
                                  '?page=0', '?limit=51', '?foreground=secret-path',
                                  '?identity=../../etc', '?receipt=test&revision=' + 'a' * 64,
                                  '?start=2026-12-10T18:00:00&end=2026-12-10T18:05:00Z'):
                    response = await client.get(PATH + selection)
                    assert response.status == 422, selection
                for headers in ({'Origin': 'https://outside.example'},
                                {'Sec-Fetch-Site': 'same-site'}, {'Host': 'outside.example'}):
                    assert (await client.get(PATH, headers=headers)).status == 403
                assert (await client.post(PATH, json={}, headers={
                    'Origin': str(client.make_url('/')).rstrip('/'),
                })).status == 405
                report.assert_not_called()
                forbidden.assert_not_called()

                audit = await client.get('/admin?section=data-flow')
                assert audit.status == 200 and '<h1>Data-flow audit</h1>' in await audit.text()
                t10 = await client.get('/admin?section=t-10&event_id=old-bookmark')
                assert t10.status == 200 and '<h1>T−10 trail</h1>' in await t10.text()
                sources = await client.get('/admin?section=sources', allow_redirects=False)
                assert sources.status == 200 and '<h2>Sources and publication</h2>' in await sources.text()
                settings = await client.get('/settings', allow_redirects=False)
                assert settings.status == 302 and settings.headers['Location'] == '/admin?section=operations'
                shortcut = await client.get('/admin/?section=data-flow&receipt=sgo:fixture&raw=ignored',
                                            allow_redirects=False)
                assert shortcut.status == 302
                location = URL(shortcut.headers['Location'])
                assert location.path == '/admin'
                assert dict(location.query) == {'section': 'data-flow', 'receipt': 'sgo:fixture'}

    asyncio.run(check())


def test_audit_route_refuses_an_oversize_response_without_emitting_partial_content():
    async def check():
        with patch('app.dashboard.receipt_audit.report', return_value={'fixture': 'oversize-response'}), \
                patch('app.dashboard.receipt_audit_api.MAX_BYTES', 20):
            async with TestClient(TestServer(create_app(None))) as client:
                response = await client.get(PATH)
                assert response.status == 422
                assert await response.json() == {
                    'error': 'response_byte_limit', 'provider_requests': 0, 'scheduled_calculations': 0,
                }

    asyncio.run(check())


def test_audit_timeout_releases_the_request_while_bounding_outstanding_work():
    async def check():
        finish = Event()

        def pending(scope):
            finish.wait()
            return fixture(scope)

        with patch('app.dashboard.receipt_audit.report', side_effect=pending) as reader, \
                patch('app.dashboard.receipt_audit_api.READ_TIMEOUT', 0), \
                patch('app.dashboard.receipt_audit_api.READ_SLOTS', 1):
            async with TestClient(TestServer(create_app(None))) as client:
                try:
                    response = await client.get(PATH)
                    assert response.status == 503
                    assert (await response.json())['error'] == 'query_time_bound'
                    response = await client.get(PATH + '?source=novig')
                    assert response.status == 429
                    assert response.headers['Retry-After'] == '1'
                    reader.assert_called_once()
                finally:
                    finish.set()

    asyncio.run(check())
