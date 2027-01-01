"""Ordinary installed routes must serve each module their pages import."""

import re
import importlib.util
import tempfile
from unittest.mock import patch
import unittest
from pathlib import Path
from urllib.parse import urljoin, urlparse, parse_qs
from aiohttp.test_utils import TestClient, TestServer
from app.dashboard.multi_game_server import create_app
from tests.current_fixture import InjectedTestProvider
from tests.test_current_state import owner


PUBLIC_DESK_PAGES = {"/": "Markets · Predict", "/data": "Games · Predict", "/games": "Games · Predict",
                     "/paper-trading": "Paper Trading · Predict",
                     "/admin": "Predict · Admin"}


class Assets(unittest.IsolatedAsyncioTestCase):
    def app(self):
        provider = InjectedTestProvider()
        provider.database_mode = True
        return create_app(owner=owner(), sessions={}, current_provider=provider)

    async def test_compact_collection_retains_reference_block_and_receipt_without_promising_a_pull(self):
        provider = InjectedTestProvider()
        provider.database_mode = True
        observed, receipt = '2026-11-30T20:30:00+00:00', '2026-11-30T20:10:00+00:00'
        reset = '2026-12-01T00:00:00+00:00'
        admission = dict(state='blocked', reason_code='sgo_provider_interval_limit',
                         interval='per-hour', metric='objects', at=observed)
        raw = dict(dispatch_enabled=True, config=dict(aggregate_provider='sportsgameodds'),
                   data_runtime=dict(healthy=True), sources=[
                       dict(provider='sportsgameodds', last_valid_receipt_at=receipt,
                            metrics=dict(account_admission=admission, next_refresh_at=reset,
                                         provider_usage=dict(reset_at=reset, intervals={
                                             'per-hour': dict(used_objects=1000, max_objects=1000),
                                         }))),
                       dict(provider='kalshi', last_valid_receipt_at=observed),
                   ])
        provider.status = lambda: raw
        app = create_app(owner=owner(), sessions={}, current_provider=provider)
        with patch('app.dashboard.workspace_collection.connect') as connect:
            db = connect.return_value.__enter__.return_value
            db.execute.return_value.fetchone.return_value = {'fresh': False, 'committed_at': None}
            async with TestClient(TestServer(app)) as client:
                response = await client.get('/api/workspace/collection')
                self.assertEqual(response.status, 200)
                status = await response.json()
                scope = status['sportsbook_reference']
                self.assertEqual(status['state'], 'Collecting')
                self.assertIsNone(status['next_pull_at'])
                self.assertEqual(status['provider_requests'], 0)
                self.assertEqual(scope, dict(source='sportsgameodds', scope='sportsbook_reference',
                    state='blocked', reason_code='sgo_provider_interval_limit', observed_at=observed,
                    interval='per-hour', metric='objects', interval_used=1000, interval_limit=1000,
                    provider_reset_at=reset, last_valid_receipt_at=receipt, retry_at=None,
                    last_committed_quote_at=None, committed_quotes_fresh=False))

                retry = '2026-11-30T21:00:00+00:00'
                admission['retry_at'] = retry
                status = await (await client.get('/api/workspace/collection')).json()
                self.assertEqual(status['sportsbook_reference']['retry_at'], retry)
                self.assertIsNone(status['next_pull_at'])

                admission.update(reason_code='sgo_account_usage_unreconciled',
                                 fact='provider_usage_below_ledger_floor', usage_observed_at=receipt)
                scope = (await (await client.get('/api/workspace/collection')).json())['sportsbook_reference']
                self.assertEqual(scope['admission_fact'], 'provider_usage_below_ledger_floor')
                self.assertEqual(scope['usage_observed_at'], receipt)

                raw['data_runtime']['paused_sources'] = ['sportsgameodds']
                status = await (await client.get('/api/workspace/collection')).json()
                self.assertEqual(status['sportsbook_reference']['state'], 'paused')
                self.assertEqual(status['sportsbook_reference']['last_valid_receipt_at'], receipt)
                self.assertIsNone(status['sportsbook_reference']['retry_at'])
                self.assertNotIn('admission_fact', status['sportsbook_reference'])

    async def test_compact_collection_reports_wait_for_planning_reset_separate_from_provider_limits(self):
        provider = InjectedTestProvider()
        provider.database_mode = True
        observed = '2026-12-05T19:06:00+00:00'
        expected = '2026-12-12T00:00:00-05:00'
        provider.status = lambda: dict(dispatch_enabled=True, config=dict(aggregate_provider='sportsgameodds'),
            data_runtime=dict(healthy=True), sources=[dict(provider='sportsgameodds', metrics=dict(
                account_admission=dict(state='ready', at=observed), provider_usage=dict(reset_at=None),
                ordinary_poll_plan=dict(reason='sgo_ordinary_daily_planning_limit', observed_at=observed,
                    expected_reset_at=expected, account_target=95000, planning_headroom=11931, hard_headroom=11931,
                    daily_allowance=2061, operating_day_objects=2500)))])
        app = create_app(owner=owner(), sessions={}, current_provider=provider)
        with patch('app.dashboard.workspace_collection.connect') as connect:
            db = connect.return_value.__enter__.return_value
            db.execute.return_value.fetchone.return_value = {'fresh': False, 'committed_at': None}
            async with TestClient(TestServer(app)) as client:
                output = await (await client.get('/api/workspace/collection')).json()
        scope = output['sportsbook_reference']
        self.assertEqual(scope['state'], 'blocked')
        self.assertEqual(scope['reason_code'], 'sgo_ordinary_daily_planning_limit')
        self.assertEqual(scope['expected_reset_at'], expected)
        self.assertIsNone(scope['provider_reset_at'])
        self.assertEqual((scope['account_target'], scope['planning_headroom'], scope['hard_headroom']), (95000, 11931, 11931))
        self.assertEqual((scope['daily_plan_allowance'], scope['operating_day_plan_spend']), (2061, 2500))
        self.assertEqual(output['provider_requests'], 0)

    async def test_recent_postgame_receipt_does_not_make_pregame_references_ready(self):
        from datetime import datetime, timedelta, timezone

        provider = InjectedTestProvider()
        provider.database_mode = True
        now = datetime.now(timezone.utc)
        received = (now - timedelta(minutes=5)).isoformat()
        schedule = {'next_monitor_at': now.isoformat()}
        admission = dict(state='ready', at=received)
        provider.status = lambda: dict(dispatch_enabled=True, config=dict(aggregate_provider='sportsgameodds'),
            data_runtime=dict(healthy=True), sources=[dict(provider='sportsgameodds', last_valid_receipt_at=received,
                metrics=dict(account_admission=admission))])
        app = create_app(owner=owner(), sessions={}, current_provider=provider)
        with patch('app.dashboard.workspace_collection.connect') as connect, \
                patch('app.dashboard.workspace_collection.read_status', return_value=schedule):
            db = connect.return_value.__enter__.return_value
            db.execute.return_value.fetchone.side_effect = [
                {'at': None}, {'fresh': False, 'committed_at': datetime.fromisoformat(received)},
                {'at': None}, {'fresh': False}, {'at': None}, {'fresh': False, 'committed_at': datetime.fromisoformat(received)},
                {'at': None}, {'fresh': False, 'committed_at': datetime.fromisoformat(received)}, {'at': None}, {'fresh': True},
            ]
            async with TestClient(TestServer(app)) as client:
                status = await (await client.get('/api/workspace/collection')).json()
                self.assertEqual(status['sportsbook_reference']['state'], 'stale')
                self.assertEqual(status['sportsbook_reference']['reason_code'], 'sgo_pregame_reference_quotes_stale')
                self.assertEqual(status['sportsbook_reference']['last_valid_receipt_at'], received)
                admission.clear()
                checking = await (await client.get('/api/workspace/collection')).json()
                self.assertEqual(checking['sportsbook_reference']['state'], 'stale')

                monitor = dict(state='partial', reason='research_retention_capacity',
                               completed_at=(now - timedelta(minutes=1)).isoformat())
                schedule['runs'] = {'monitor': monitor}
                constrained = (await (await client.get('/api/workspace/collection')).json())['sportsbook_reference']
                self.assertEqual(constrained['state'], 'stale')
                self.assertEqual(constrained['reason_code'], 'research_retention_capacity')
                self.assertEqual(constrained['observed_at'], monitor['completed_at'])
                self.assertEqual(constrained['last_valid_receipt_at'], received)

                monitor['completed_at'] = (now - timedelta(minutes=6)).isoformat()
                previous = (await (await client.get('/api/workspace/collection')).json())['sportsbook_reference']
                self.assertEqual(previous['reason_code'], 'sgo_pregame_reference_quotes_stale')

                monitor['completed_at'] = now.isoformat()
                admission.update(state='ready', at=received)
                ready = await (await client.get('/api/workspace/collection')).json()
                self.assertEqual(ready['sportsbook_reference']['state'], 'ready')
                self.assertIsNone(ready['sportsbook_reference']['reason_code'])

    async def test_home_and_legacy_links_preserve_saved_selections(self):
        async with TestClient(TestServer(self.app())) as client:
            for path, expected, values in (
                ('/dashboard', '/', {}),
                ('/?id=exact-existing-contract', '/data', {'id':['exact-existing-contract']}),
                ('/research?section=experiments&campaign=frozen&run=saved&trade=exact', '/admin',
                 {'section':['support'],'campaign':['frozen'],'run':['saved'],'trade':['exact']}),
                ('/experiments/?campaign=frozen&trade_capture=retained_replay', '/admin',
                 {'section':['support'],'campaign':['frozen'],'trade_capture':['retained_replay']}),
                ('/experiments?context=1&offset=10', '/data', {'evidence':['checkpoints'],'context':['1'],'offset':['10']}),
                ('/research?id=experiment-one&revision=revision-one', '/data', {'id':['experiment-one'],'revision':['revision-one'],'evidence':['checkpoints']}),
                ('/game?game_key=combined%3Aevent%3Aone&game_capture=captured-one&line=exact-winner', '/data', {'game_key':['combined:event:one'],'game_capture':['captured-one'],'line':['exact-winner']}),
                ('/admin?section=inspection&bet=exact-bet', '/data', {'bet':['exact-bet']}),
                ('/settings', '/admin', {'section':['operations']}),
                ('/watchlist', '/', {}),
                ('/games?view=history', '/games', {}),
                ('/games?view=captures', '/admin', {'section':['sources']}),
                ('/games?evidence=populations', '/paper-trading', {}),
                ('/raw-odds?original_bookmaker_id=pinnacle', '/data', {'original_bookmaker_id':['pinnacle'],'reference_scope':['all']}),
                ('/view/current/research.html?book=pinnacle', '/data', {'book':['pinnacle'],'original_bookmaker_id':['pinnacle'],'reference_scope':['all']}),
                ('/browse-odds?venue=draftkings&reference_scope=all', '/data', {'venue':['draftkings'],'original_bookmaker_id':['draftkings'],'reference_scope':['all']}),
            ):
                response = await client.get(path, allow_redirects=False)
                self.assertEqual(response.status, 302, path)
                location=urlparse(response.headers['Location'])
                self.assertEqual(location.path, expected, path)
                self.assertEqual(parse_qs(location.query), values, path)
                page=await client.get(response.headers['Location'])
                self.assertEqual(page.status, 200, path)
                self.assertIn('data-workspace-nav', await page.text())

    async def test_static_bookmarks_resolve_to_workspace_context(self):
        async with TestClient(TestServer(self.app())) as client:
            for path, target in (
                ('/view/current/research.html?id=game-one&revision=frozen', '/data'),
                ('/view/current/pregame.html?game=canonical&bet=exact&capture=early', '/data'),
                ('/view/current/admin.html?section=usage', '/admin'),
                ('/view/dashboard.html?capture=retained-one', '/data'),
                ('/current/coverage', '/data'),
                ('/admin/retained?capture=retained-one', '/data'),
            ):
                response=await client.get(path,allow_redirects=False)
                self.assertEqual(response.status,302,path)
                destination=urlparse(response.headers['Location'])
                self.assertEqual(destination.path,target,path)
                context=parse_qs(urlparse(path).query)
                for key in ('id','revision','game','bet','capture'):
                    if key in context:self.assertEqual(parse_qs(destination.query)[key],context[key])
                page=await client.get(response.headers['Location'])
                self.assertEqual(page.status,200,path)
                self.assertIn('data-workspace-nav',await page.text())

    async def test_retired_bookmarks_have_working_workspace_navigation(self):
        app=self.app()
        async with TestClient(TestServer(app)) as client:
            for path in ('/arbs', '/scanner', '/my-bets', '/about', '/trading-fees',
                         '/view/current/scanner.html', '/view/current/bet-journal.html'):
                response = await client.get(path)
                self.assertEqual(response.status, 410, path)
                html = await response.text()
                self.assertIn('This page is retired', html)
                self.assertIn('href="/data"', html)
                self.assertIn('data-workspace-nav', html)
            for path in ('/api/scanner/client', '/api/scanner/summaries', '/api/bet-journal',
                         '/api/watchlists', '/api/signals', '/api/start', '/api/comparison-current',
                         '/api/pregame', '/api/pregame/updates', '/api/pregame/arbs',
                         '/api/appearance'):
                self.assertEqual((await client.get(path)).status, 404, path)
            response = await client.post('/api/start', json={})
            self.assertEqual(response.status, 403)

    async def test_workspace_titles_and_navigation(self):
        async with TestClient(TestServer(self.app())) as client:
            for path, title in PUBLIC_DESK_PAGES.items():
                html = await (await client.get(path)).text()
                self.assertIn(f"<title>{title}</title>", html)
                self.assertIn('data-workspace-nav', html)
            navigation = await (await client.get('/view/current/workspace-nav.js')).text()
            for title in ('Markets', 'Games', 'Paper Trading', 'Admin'):
                self.assertIn(f"label:'{title}'", navigation)
            self.assertNotIn("label:'Audit'", navigation)
            self.assertNotIn("label:'Watchlist'", navigation)
            self.assertNotIn("label:'Settings'", navigation)
            response = await client.get('/view/current/predict-icon.png')
            self.assertTrue((await response.read()).startswith(b"\x89PNG\r\n\x1a\n"))

    async def test_ordinary_pages_deliver_their_module_graph(self):
        async with TestClient(TestServer(self.app())) as client:
            for page in PUBLIC_DESK_PAGES:
                response=await client.get(page)
                self.assertEqual(response.status,200)
                html=await response.text()
                pending=[*re.findall(r'<script[^>]+src="([^"]+)"',html),*re.findall(r'<link[^>]+href="([^"]+\.css(?:\?[^"]*)?)"',html)]
                seen=set()
                while pending:
                    path=pending.pop()
                    if path in seen:continue
                    seen.add(path)
                    response=await client.get(path)
                    self.assertEqual(response.status,200,path)
                    suffix=Path(path.split('?')[0]).suffix
                    self.assertIn({'.css':'css','.js':'javascript','.ttf':'font','.woff2':'font'}[suffix],response.headers['Content-Type'])
                    if suffix in {'.ttf', '.woff2'}:continue
                    source=await response.text()
                    imports=(re.findall(r"url\([\"\']([^\"\']+)[\"\']\)",source) if suffix=='.css' else re.findall(r"(?:from\s+|import\s*)['\"]([^'\"]+)['\"]",source))
                    pending.extend(urljoin(path,module) for module in imports)
                self.assertTrue({'workbench-shell.css','workspace-nav.js', 'ibm-plex-sans.woff2'}
                                <= {Path(path.split('?')[0]).name for path in seen}, page)
            self.assertEqual((await client.get('/current/assets/unknown.js')).status,404)

    async def test_workspace_asset_route_serves_only_registered_files(self):
        async with TestClient(TestServer(self.app())) as client:
            response = await client.head('/view/current/dashboard.js')
            self.assertEqual(response.status, 200)
            self.assertIn('javascript', response.headers['Content-Type'])
            for name in ('scanner.js', 'pregame-explanation.js', 'pregame-ranking.js',
                         'research-ledger.js', 'research-results.js', 'unknown.js'):
                with self.subTest(name=name):
                    response = await client.get(f'/view/current/{name}')
                    self.assertEqual(response.status, 404)


    async def test_stale_forms_cannot_write_or_initiate_work(self):
        async with TestClient(TestServer(self.app())) as client:
            base = "/api/research/workspace"
            origin = {"Origin": str(client.make_url("/")).rstrip("/")}
            with patch("app.dashboard.research_workspace_api.connect") as connect:
                for action in ("start", "start_main", "start_paper", "start_markets", "start_reviewer"):
                    payload = dict(action=action, expected_run=None)
                    if action == "start_reviewer":
                        payload["rule_id"] = "0"
                    self.assertEqual((await client.post(base+"/availability", json=payload, headers=origin)).status,405)
                    self.assertEqual((await client.post("/api/paper-trading/state", json=payload, headers=origin)).status,422)
                for payload in (dict(action="enable", expected_run=None, rule_id="0"),
                                dict(action="stop", expected_run="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")):
                    response = await client.post("/api/paper-trading/state", json=payload, headers=origin)
                    self.assertEqual(response.status, 422)
                for path in ("/campaigns", "/novig-week", "/novig-week/restart", "/campaigns/old/convert-to-live"):
                    self.assertIn((await client.post(base+path,json={},headers=origin)).status,(404,405))
                future = {"cutoff_at":"2099-01-01T00:00:00Z"}
                response = await client.post(base+"/campaigns/"+'a'*64+"/retire",json=future,headers=origin)
                self.assertEqual(response.status,422)
                for path in ("/experiments?view=create","/experiments?view=schedule","/research?view=compare"):
                    self.assertEqual((await client.get(path)).status,410)
                duplicate = await client.get("/experiments?campaign=first&campaign=second",allow_redirects=False)
                self.assertEqual(duplicate.status,422)
                for name in ("experiment-workspace.js","availability.js","experiment-workspace.css","novig-experiment.js",
                             "research-campaigns.js","paper.js","verified-paper.js","experiment-analysis.js"):
                    self.assertEqual((await client.get("/view/current/"+name)).status,404)
                connect.assert_not_called()


class Composition(unittest.TestCase):
    def test_stable_loaded_asset_api_and_generated_drift_failure(self):
        root = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location(
            "build_stored_frontend", root / "scripts/build_stored_frontend.py"
        )
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        with tempfile.TemporaryDirectory() as folder:
            assets = Path(folder)
            for name in (*builder.JAVASCRIPT, *builder.SCANNER_JAVASCRIPT, *builder.STYLES, "scanner-shell.html", "scanner-style.css"):
                (assets / name).write_bytes((builder.ASSETS / name).read_bytes())
            builder.ASSETS = assets
            for name, body in builder.outputs().items():
                (assets / name).write_text(body)
            self.assertEqual(
                re.findall(
                    r"from\s+[\"\']([^\"\']+)[\"\']", (assets / "stored.js").read_text()
                ),
                [],
            )
            self.assertNotIn("@import", (assets / "stored.css").read_text())
            with patch("sys.argv", ["build_stored_frontend.py", "--check"]):
                builder.main()
                (assets / "stored.css").write_text("body {color: red}")
                with self.assertRaisesRegex(ValueError, "Generated asset drift"):
                    builder.main()
                (assets / "stored.css").write_text(builder.outputs()["stored.css"])
                for name in ("pregame-ranking.js", "appearance-policy.js"):
                    (assets / name).write_text("// stale generated metadata")
                    with self.assertRaisesRegex(ValueError, "Generated asset drift: " + name):
                        builder.main()
                    (assets / name).write_text(builder.outputs()[name])

    def test_ranking_catalog_output_tracks_the_python_owner(self):
        from app.storage.pregame_ranking import catalog
        import json

        root = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location("ranking_builder", root / "scripts/build_stored_frontend.py")
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)

        def emitted():
            return json.loads(builder.ranking_javascript().split("export const rankingCatalog = ")[1].rstrip(";\n"))

        self.assertEqual(emitted(), catalog())
        changed = dict(default="fixture", methods=dict(fixture=dict(label="Authored method")))
        with patch.object(builder, "run_path", return_value={"catalog": lambda: changed}):
            self.assertEqual(emitted(), changed)
