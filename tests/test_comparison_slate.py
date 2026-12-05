"""Authored slate units and installed Dashboard HTTP boundary checks."""

import asyncio
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import ANY, MagicMock, patch
from urllib.parse import urlparse

from aiohttp import ClientSession
from aiohttp.test_utils import TestClient, TestServer

from app.comparison.estimated_policy import DEFAULT_POLICY
from app.dashboard import comparison_slate as slate
from app.dashboard.multi_game_server import create_app
from app.storage.store import hashed
from tests.current_fixture import InjectedTestProvider
from tests.test_current_state import owner

AT = datetime(2026, 10, 14, 12, 0, tzinfo=timezone.utc)


class SlateRead(TestCase):
    def read(self,**options):
        from contextlib import nullcontext
        from tests.test_current_board_reads import latest_frame
        db=MagicMock();db.transaction.return_value=nullcontext()
        with patch('app.storage.latest_board.snapshot',return_value=latest_frame()),patch('app.storage.latest_board.slate_authority',return_value=hashed(['authored-authority',False])),patch('app.storage.latest_board.calculate_current',side_effect=AssertionError('request finance forbidden')):
            return slate.read(db,DEFAULT_POLICY,view='odds',filter='all',stopped=False,**options)

    def test_current_rows_produce_v2_page_without_saved_queue(self):
        output,pending=self.read()
        self.assertEqual(output['version'],'predict-comparison-slate-2')
        self.assertEqual(output['bounds']['maximum_games'],len(output['games']))
        self.assertEqual(output['bounds']['maximum_page_games'],50)
        self.assertTrue(output['boards'])
        self.assertTrue(output['coverage']['complete'])
        self.assertEqual(output['provider_requests'],0)
        self.assertEqual(pending,[])

    def test_changed_cross_page_revision_fails_explicitly(self):
        with self.assertRaisesRegex(ValueError,'current_slate_changed'):
            self.read(expected_revision='retired-page-revision')

    def test_page_capacity_is_checked_before_inputs(self):
        for options in ({'offset':-1},{'limit':51},{'limit':0}):
            with self.subTest(options=options),self.assertRaisesRegex(ValueError,'slate_page_capacity'):
                self.read(**options)

    def test_later_page_requires_frozen_read_token(self):
        with self.assertRaisesRegex(ValueError, 'current_slate_read_token_required'):
            self.read(offset=500)

    def test_current_serialized_capacity_is_explicit(self):
        with patch.object(slate,'MAX_BYTES',1),self.assertRaisesRegex(ValueError,'slate_response_byte_capacity'):
            self.read()


class DashboardLoopback(IsolatedAsyncioTestCase):
    path = "/api/research/dashboard"

    async def asyncSetUp(self):
        self.provider = InjectedTestProvider()
        self.provider.database_mode = True
        self.provider.dispatch = True
        self.provider.acquire = MagicMock(
            side_effect=AssertionError("Provider acquisition is forbidden")
        )
        self.db = MagicMock()
        self.db.execute.return_value.fetchone.return_value = {"at": AT}
        connection = MagicMock()
        connection.__enter__.return_value = self.db
        self.connect = self.enterContext(
            patch("app.dashboard.research_api.connect", return_value=connection)
        )
        self.read = self.enterContext(patch(
            "app.storage.native_trading.dashboard",
            return_value=dict(rows=[], offset=2, total=2),
        ))
        original = ClientSession._request

        async def loopback_only(session, method, url, **kwargs):
            if urlparse(str(url)).hostname not in ("127.0.0.1", "localhost", "::1"):
                raise AssertionError("External provider traffic is forbidden")
            return await original(session, method, url, **kwargs)

        self.enterContext(patch.object(ClientSession, "_request", new=loopback_only))
        app = create_app(owner=owner(), sessions={}, current_provider=self.provider)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.addCleanup(self.provider.acquire.assert_not_called)

    async def test_read_forwards_scope_and_uses_bounded_sql_snapshot(self):
        from app.storage.native_trading import (
            DASHBOARD_MIN_DEPTH_USD, DASHBOARD_ODDS_MAX, DASHBOARD_ODDS_MIN, HORIZON,
        )

        book_status = self.enterContext(patch(
            "app.storage.native_trading.dashboard_books",
            return_value={"venue_books": []},
        ))
        response = await self.client.get(self.path, params={
            "sport": "NCAAB", "family": "spread", "venue": "novig",
            "view": "all", "offset": 2, "limit": 5,
        })
        self.assertEqual(response.status, 200)
        payload = await response.json()
        pre_read_ms = payload.pop("pre_read_ms")
        self.assertIsInstance(pre_read_ms, int)
        self.assertGreaterEqual(pre_read_ms, 0)
        self.assertEqual(payload, {
            "schema": "predict-dashboard-1", "rows": [], "offset": 2, "total": 2,
            "read_at": AT.isoformat(), "provider_requests": 0,
            "scheduled_calculations": 0, "venue_books": [],
        })
        self.read.assert_called_once_with(
            self.db, at=AT, until=AT + HORIZON, sport="NCAAB", family="spread",
            venue="novig", view="all", offset=2, limit=5,
            search=None, sort=None, min_depth_usd=Fraction(DASHBOARD_MIN_DEPTH_USD),
            odds_min=DASHBOARD_ODDS_MIN, odds_max=DASHBOARD_ODDS_MAX,
            live_projection=False, pins=[], focused=False, update_scope={}, timings=ANY,
        )
        book_status.assert_called_once_with(
            self.db, at=AT, sport="NCAAB", family="spread", focused=False,
            timings=self.read.call_args.kwargs["timings"],
        )
        self.db.transaction.assert_called_once_with()
        self.assertEqual(
            [call.args[0] for call in self.db.execute.call_args_list],
            [
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY",
                "SET LOCAL statement_timeout='10s'",
                "SET LOCAL jit='off'",
                "SELECT transaction_timestamp() at",
            ],
        )

    async def test_invalid_or_duplicate_queries_refuse_before_sql(self):
        for query in (
            "view=invalid",
            "sport=unknown",
            "family=first-period",
            "venue=novig&venue=kalshi",
            "offset=-1",
            "limit=0",
            "limit=101",
            "provider_refresh=true",
        ):
            with self.subTest(query=query):
                response = await self.client.get(self.path + "?" + query)
                self.assertEqual(response.status, 422, query)
        self.connect.assert_not_called()
        self.read.assert_not_called()

    async def test_cross_origin_read_refuses_before_sql(self):
        response = await self.client.get(
            self.path, headers={"Origin": "https://provider.invalid"}
        )
        self.assertEqual(response.status, 403)
        self.connect.assert_not_called()
        self.read.assert_not_called()

    async def test_stopped_owner_can_read_saved_dashboard_without_scheduling(self):
        self.provider.dispatch = False
        response = await self.client.get(self.path)
        self.assertEqual(response.status, 200)
        value = await response.json()
        self.assertEqual((value["provider_requests"], value["scheduled_calculations"]), (0, 0))
        self.read.assert_called_once()

    async def test_storage_error_returns_public_failure_without_provider_fallback(self):
        self.read.side_effect = RuntimeError("fixture-private-database-detail")
        response = await self.client.get(self.path)
        self.assertEqual(response.status, 503)
        self.assertEqual(await response.json(), {"error": "Local data unavailable"})
        self.connect.assert_called_once_with()
        self.read.assert_called_once()


class DashboardLandingSnapshot(IsolatedAsyncioTestCase):
    async def test_landing_reads_prepared_frame_during_refresh_failure_and_restart(self):
        from app.dashboard.prepared_views import PreparedViews
        from app.dashboard.research_api import build_dashboard
        from app.dashboard.workspace_app import create_app as create_workspace

        path = '/api/research/dashboard?view=upcoming&limit=50&offset=0&live=1'
        at = datetime.now(timezone.utc)
        db = MagicMock()
        db.execute.return_value.fetchone.side_effect = [{'at': at}, {'at': at + timedelta(seconds=1)}]
        connection = MagicMock()
        connection.__enter__.return_value = db
        connect = self.enterContext(patch('app.dashboard.research_api.connect', return_value=connection))
        self.enterContext(patch('app.storage.native_trading.dashboard_books', return_value={}))
        read = self.enterContext(patch('app.storage.native_trading.dashboard', side_effect=[
            dict(rows=[{'posted': '+125'}], total=1, offset=0, positive_offers=[]),
            dict(rows=[{'posted': '+130'}], total=1, offset=0, positive_offers=[]),
        ]))
        directory = self.enterContext(TemporaryDirectory())
        producer = PreparedViews(directory)
        provider = InjectedTestProvider()
        provider.database_mode = provider.remote_runtime = True

        def app():
            return create_workspace(provider, owner(), prepared=PreparedViews(directory))

        async def get(client):
            async with client.get(path) as response:
                self.assertEqual(response.status, 200)
                return await response.json()

        async with TestClient(TestServer(app())) as client:
            self.assertEqual((await get(client))['snapshot_state'], 'preparing')
            connect.assert_not_called()
            producer.publish('dashboard', build_dashboard(connect))
            frames = await asyncio.gather(*(get(client) for _ in range(6)))
            frame = frames[0]
            self.assertTrue(all(copy['rows'] == [{'posted': '+125'}] for copy in frames))
            self.assertEqual(len({copy['snapshot_version'] for copy in frames}), 1)
            self.assertIsNone(frame.get('pre_read_ms'))
            self.assertEqual(frame['read_at'], frame['snapshot_built_at'])
            self.assertGreater(datetime.fromisoformat(frame['served_at']), at)
            self.assertEqual((frame['provider_requests'], frame['scheduled_calculations']), (0, 0))
            validator = {'If-None-Match': f'"{frame["snapshot_version"]}"'}
            async with client.get(path, headers=validator) as response:
                self.assertEqual(response.status, 304)
                self.assertEqual(await response.read(), b'')
            connect.assert_called_once_with()

        producer.publish('dashboard', None, failed=True)
        async with TestClient(TestServer(app())) as client:
            async with client.get(path, headers=validator) as response:
                self.assertEqual(response.status, 200)
                delayed = await response.json()
            self.assertEqual(delayed['snapshot_state'], 'delayed')
            self.assertEqual(delayed['snapshot_version'], frame['snapshot_version'])
            self.assertEqual(delayed['read_at'], frame['read_at'])
            self.assertEqual(delayed['rows'], frame['rows'])
            connect.assert_called_once_with()
            producer.publish('dashboard', build_dashboard(connect))
            refreshed = await get(client)
            self.assertEqual(refreshed['snapshot_state'], 'ready')
            self.assertEqual(refreshed['rows'], [{'posted': '+130'}])
            self.assertNotEqual(refreshed['snapshot_version'], frame['snapshot_version'])
            self.assertEqual(read.call_count, connect.call_count)
            self.assertEqual(read.call_count, 2)
