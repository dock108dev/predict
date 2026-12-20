"""Owner request validation for the collector-owned SGO refresh."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from app.dashboard.request_guard import dashboard_guard
from app.dashboard.workspace_collection import mount


def test_sgo_refresh_endpoint_hands_one_valid_request_to_the_collector():
    async def exercise():
        refresh = {'id': 'request-fixture', 'state': 'queued', 'event_id': 'exact-event'}
        submit = AsyncMock(return_value={'runtime_id': 'runtime-fixture', 'refresh': refresh})
        status = Mock(return_value={'enabled': True, 'runtime_id': 'runtime-fixture', 'refresh': refresh})
        provider = SimpleNamespace(refresh_sgo=submit, sgo_refresh_status=status)
        app = web.Application(middlewares=[dashboard_guard(provider, logger=__name__)])
        mount(app, provider)
        async with TestClient(TestServer(app)) as client:
            url = '/api/admin/sgo-refresh'
            owner = {'Origin': str(client.make_url('/')).rstrip('/')}
            assert (await client.post(url, json={})).status == 403
            assert (await client.post(url, json={}, headers={'Origin': 'https://foreign.invalid'})).status == 403
            for body in ([], {'event_id': None}, {'event_id': ''}, {'event_id': 'a,b'}, {'all': True}):
                assert (await client.post(url, json=body, headers=owner)).status == 422
            assert (await client.post(url+'?repeat=1', json={}, headers=owner)).status == 422
            submit.assert_not_awaited()
            accepted = await client.post(url, json={'event_id': 'exact-event'}, headers=owner)
            assert accepted.status == 202
            assert await accepted.json() == {'runtime_id': 'runtime-fixture', 'refresh': refresh}
            loaded = await client.get(url)
            assert loaded.status == 200
            assert (await loaded.json())['refresh'] == refresh
            submit.assert_awaited_once_with('exact-event')
            status.assert_called_once()

    asyncio.run(exercise())
