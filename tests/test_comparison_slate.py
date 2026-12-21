"""Authored slate units and installed Dashboard HTTP boundary checks."""

import asyncio
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import ANY, AsyncMock, MagicMock, patch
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
            timings=self.read.call_args.kwargs["timings"], horizon=HORIZON, worktable=False,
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


class DashboardLandingRead(IsolatedAsyncioTestCase):
    async def test_landing_and_refresh_read_one_published_board_without_rebuilding(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from app.dashboard.dashboard_worktable import DashboardWorktable
        from app.dashboard.prepared_views import PreparedViews
        from app.dashboard.workspace_app import create_app as create_workspace

        path = '/api/research/dashboard?view=upcoming&limit=50&offset=0&live=1'
        at = datetime.now(timezone.utc)
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = {'at': at}
        connection = MagicMock()
        connection.__enter__.return_value = db
        connect = self.enterContext(patch('app.dashboard.research_api.connect', return_value=connection))
        self.enterContext(patch('app.collection.mens_d1_jobs._late_capture_due', side_effect=AssertionError))
        self.enterContext(patch('app.storage.native_trading.dashboard_books', return_value={}))
        # A MagicMock connection has no blocking LISTEN iterator. Leave the
        # periodic notification and availability owners to their SQL tests.
        self.enterContext(patch('app.dashboard.research_api.DashboardUpdates.start'))
        self.enterContext(patch('app.dashboard.research_api.DashboardWorktable.refresh_availability', new_callable=AsyncMock))
        quote = dict(id='offer', league='NCAAB', family='spread', venue='novig',
                     posted=dict(native_price_probability='4/9'), display=dict(posted_odds='+125'))
        # Each publisher consumes its own packet, including the rows array.
        def packet(*args, **kwargs):
            return dict(rows=[quote.copy()], total=1, offset=0, positive_offers=[])

        read = self.enterContext(patch('app.storage.native_trading.dashboard', side_effect=packet))
        tables = []

        def capture_table(*args):
            tables.append(DashboardWorktable(*args))
            return tables[-1]

        self.enterContext(patch('app.dashboard.research_api.DashboardWorktable', capture_table))
        prepared = PreparedViews(Path(self.enterContext(TemporaryDirectory())))
        provider = InjectedTestProvider()
        provider.database_mode = provider.remote_runtime = True
        async with TestClient(TestServer(create_workspace(provider, owner(), prepared=prepared))) as client:
            table, = tables
            # Land on the first completed wide page. The first HTTP read
            # also wakes the separate Novig publisher. Wait for its commit
            # before testing whether conditional reads or filters rebuild.
            async with asyncio.timeout(2):
                while table.default.snapshot is None:
                    await asyncio.sleep(.01)
                first = await client.get(path)
                frame = await first.json()
                while table.default.novig_snapshot is None:
                    await asyncio.sleep(.01)
            self.assertEqual(frame['snapshot_state'], 'ready')
            self.assertEqual(first.status, 200)
            self.assertEqual(frame['schema'], 'predict-dashboard-1')
            self.assertEqual(frame['rows'][0]['display']['posted_odds'], '+125')
            self.assertEqual(frame['read_at'], at.isoformat())
            self.assertEqual((frame['provider_requests'], frame['scheduled_calculations']), (0, 0))
            self.assertTrue(frame['worktable'])
            self.assertNotIn('focused_updates', frame)
            refreshed = await client.get(path, headers={'If-None-Match': first.headers['ETag']})
            self.assertEqual(refreshed.status, 304)
            filtered = await client.get(path + '&sport=NCAAB&family=spread&venue=novig&horizon_hours=6')
            selected = await filtered.json()
            self.assertEqual(selected['snapshot_version'], frame['snapshot_version'])
            self.assertEqual(selected['rows'][0]['id'], 'offer')
            empty = await client.get(path + '&sport=NHL')
            absent = await empty.json()
            self.assertEqual(absent['snapshot_version'], frame['snapshot_version'])
            self.assertEqual(absent['rows'], [])
        self.assertEqual([(c.kwargs['venue'], c.kwargs['recent_novig'], c.kwargs['include_schedule'])
                          for c in read.call_args_list], [(None, False, True), ('novig', True, False)])
        self.assertEqual(connect.call_count, 2)
