"""No ordinary diagnostic bootstrap; explicit retained preparation stays separate."""
import asyncio
from contextlib import ExitStack
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from app.collection.current_aggregate_admission import diagnostic
from app.collection.current_policy import DEFAULT, RETIRED_ODDS_SOURCE, source_paused
from app.collection.current_service import CurrentService
from app.collection.local_ownership import LocalOwnership
from app.dashboard.current_state import CurrentStore, SelectionError
from tests.test_current_aggregate import body


class OrdinaryRetained(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.at = '2026-10-03T00:00:01+00:00'
        value = diagnostic(body('NFL'), 'NFL', self.at, {})
        (self.root/'NFL.json').write_text(json.dumps(value))
        self.service = CurrentService(dict(DEFAULT, enabled=False), directory=self.root/'service',
            ownership=LocalOwnership(self.root/'owner'), retained_directory=self.root)
        self.store = CurrentStore(self.service)

    async def asyncTearDown(self):
        await self.store.close()
        self.temp.cleanup()

    async def test_disabled_start_does_not_import_retired_diagnostics(self):
        with patch('offline.odds_api.current_aggregate.credential',side_effect=AssertionError('credential read')), \
             patch('app.collection.current_retained.prepare',side_effect=AssertionError('startup diagnostic import')):
            await self.service.start(self.store)
            await self.service.close()
        self.assertFalse(self.store._state['events'])
        self.assertFalse(self.service.dispatch)
        self.assertFalse(self.service.workers)
        self.assertFalse(hasattr(self.service,'bootstrap_task'))
        self.assertFalse(list((self.root/'service').glob('attempt-*.json')))
        self.assertTrue(self.service.cleanup_complete)

    async def test_explicit_retained_prepare_is_separate_and_sport_isolated(self):
        from app.collection.current_retained import prepare
        from app.dashboard.current_state import unavailable
        (self.root/'MLB.json').write_text('{bad json')
        config=dict(DEFAULT,enabled=False,aggregate_sports=['NFL','MLB'])
        raw,_,refused=prepare(unavailable(),config,self.root)
        self.assertTrue(raw['events']);self.assertEqual(refused,['MLB'])


class RetiredOddsRuntime(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_config_and_retained_holds_survive_start_refresh_and_recovery(self):
        from app.collection.current_conservative import AUTHORITY, POLICY, digest
        from app.collection.current_quota import RetainedQuotaLedger, packed
        from app.collection.data_runtime import DataRuntime
        from app.dashboard.workspace_app import create_app
        from tests.test_current_quota import AT, WINDOW

        class NativeWorker:
            def __init__(self, _service, _venue):
                self.metrics = {}

            async def run(self):
                await asyncio.Event().wait()

            async def close(self):
                pass

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ledger = RetainedQuotaLedger(root)
            covered = dict(id='covered', runtime_id='historical', consumed=True, cost=3,
                           dispatch_at=AT, state='uncertain')
            unresolved = dict(covered, id='unresolved', cost=2, response_receipt={'status': 503})
            balance = dict(used=10, remaining=490, last=0, at=AT)
            audit = dict(schema=POLICY, authority=AUTHORITY, id='recorded-audit',
                         account_id='fixture-account', window=WINDOW, ceiling=500,
                         account_history_sha256=digest([]), at=AT, balance=balance,
                         covered={'covered': dict(original=covered, sha256=digest(covered))},
                         evidence={'credential_binding': {'size': 10}})
            audit['record_sha256'] = digest(audit)
            value = dict(ledger._read(), account_id='fixture-account', window=WINDOW,
                         attempts={'covered': covered, 'unresolved': unresolved},
                         observation=balance, conservative_recoveries=[audit])
            path = root / 'quota.json'
            original = packed(dict(value=value,
                                   sha256=sha256(packed(value)).hexdigest()))
            path.write_bytes(original)

            service = CurrentService(dict(DEFAULT, aggregate_provider=RETIRED_ODDS_SOURCE),
                                     directory=root / 'service', retained_directory=root / 'diagnostics',
                                     ownership=LocalOwnership(root / 'owner.lock'),
                                     paused_sources=[RETIRED_ODDS_SOURCE], worker_factory=NativeWorker)
            store = CurrentStore(service)
            runtime = DataRuntime(service=service)
            stat = Path.stat

            def no_credential_stat(file, **kwargs):
                if file.name in {'.env', 'predict-odds-account.json', 'predict-odds-window.json'}:
                    raise AssertionError('Retired credential or live account access')
                return stat(file, **kwargs)

            def forbidden(*_args, **_kwargs):
                raise AssertionError('Retired transport or credential access')

            try:
                with ExitStack() as stack:
                    stack.enter_context(patch.object(Path, 'stat', no_credential_stat))
                    stack.enter_context(patch('offline.odds_api.current_aggregate.credential', side_effect=forbidden))
                    stack.enter_context(patch('offline.odds_api.current_aggregate.CurrentOddsTransport.request', side_effect=forbidden))
                    stack.enter_context(patch('offline.odds_api.current_account_recovery.credential_binding', side_effect=forbidden))
                    stack.enter_context(patch('app.collection.sportsgameodds_worker.SportsGameOddsWorker', side_effect=forbidden))
                    stack.enter_context(patch('socket.getaddrinfo', side_effect=forbidden))
                    await service.start(store)
                    self.assertTrue(service.dispatch)
                    self.assertEqual(set(service.workers), {'kalshi', 'polymarket_us'})
                    self.assertTrue(source_paused('novig', service.paused_sources))
                    source = next(s for s in service.status()['sources'] if s['provider'] == RETIRED_ODDS_SOURCE)
                    self.assertEqual(source['worker_behavior'], 'retired')
                    async with TestClient(TestServer(create_app(service))) as client:
                        async with client.get('/api/workspace/collection') as response:
                            self.assertEqual(response.status, 200)
                            payload = await response.json()
                            self.assertEqual(payload['sportsbook_reference']['state'], 'retired')
                            self.assertEqual(payload['provider_requests'], 0)
                        for action, body in [('refresh', {}), ('recover_accounting', {}),
                                             ('pause', {'source': RETIRED_ODDS_SOURCE})]:
                            headers = {'Origin': str(client.make_url('/')).rstrip('/')}
                            async with client.post('/api/admin/current', json={'action': action, **body},
                                                   headers=headers) as response:
                                self.assertEqual(response.status, 409)
                                self.assertEqual((await response.json())['error'], 'provider_retired')
                            with self.assertRaises(SelectionError) as caught:
                                await runtime.control(action, body)
                            self.assertEqual(caught.exception.body['error'], 'provider_retired')

                    old_id = service.runtime_id
                    await runtime.control('recover', {'runtime_id': old_id, 'candidate_digest': service.digest})
                    self.assertNotEqual(service.runtime_id, old_id)
                    self.assertEqual(service.paused_sources, {RETIRED_ODDS_SOURCE})
                    self.assertEqual(set(service.workers), {'kalshi', 'polymarket_us'})
                    quota = service.status()['quota']
                    self.assertEqual(quota['used'], 10)
                    self.assertEqual(quota['reserved'], 5)
                    self.assertEqual(quota['held_uncertain_credits'], 5)
                    self.assertEqual(quota['covered_uncertain_attempts'], 1)
                    self.assertEqual(quota['blocking_reason'], 'ambiguous_dispatch_unresolved')
                    self.assertIsNone(quota['publication_pending'])
                    self.assertEqual(quota['recovery_incident']['attempts'][0]['status'], 503)
                    self.assertEqual(quota['recovery_authority'], [audit])
                    self.assertEqual(path.read_bytes(), original)
            finally:
                await store.close()


class SynchronousConstruction(unittest.TestCase):
    def test_ordinary_app_constructs_before_event_loop(self):
        from app.dashboard.current_state import CURRENT_KEY
        from app.dashboard.opportunity_board import create_app
        with tempfile.TemporaryDirectory() as directory:
            service = CurrentService(dict(DEFAULT, enabled=False), retained_directory=Path(directory))
            app = create_app(sessions={}, current_provider=service)
            store = app[CURRENT_KEY]
            self.assertIsNone(store.admission.latest)
            async def check():
                await service.start(store)
                self.assertFalse(hasattr(service,'bootstrap_task'))
                await store.close()
            asyncio.run(check())


class OrdinaryReference(unittest.TestCase):
    def test_retained_opposition_preserves_originals_and_refuses_misbinding(self):
        from app.collection.current_retained import prepare
        from app.dashboard.current_state import unavailable
        from app.dashboard.current_contract import serialize, quotes_of
        from app.comparison.current_dependencies import references
        from app.comparison.estimated_ev import _reference
        from app.comparison.domain import CanonicalSelection
        at = '2026-10-03T00:00:01+00:00'
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            value = diagnostic(body('NFL', books=('novig','pinnacle')), 'NFL', at, {})
            (path/'NFL.json').write_text(json.dumps(value))
            raw = unavailable()
            with patch('app.collection.current_sink.utc', return_value=at):
                raw, _, _ = prepare(raw, dict(DEFAULT,aggregate_sports=['NFL']), path)
            raw['clock_at'] = at
            state = serialize(raw, allow_synthetic=False, details=True)
        event = state['events'][0]
        q = next(q for g in event['groups'] if g['market']=='winner'
            for o in g['outcomes'] for q in quotes_of(o) if q['venue']=='novig')
        values = references(q, state['comparison_profiles'])
        roles = {p['role']:p['id'] for p in event['participants']}
        weight, reference = _reference(q, values, roles)
        self.assertEqual(weight, __import__('fractions').Fraction(1,2))
        self.assertEqual([r.source_at for r in reference.outcomes], ['2026-10-03T00:00:00Z']*2)
        self.assertTrue(all(r.received_at==at for r in reference.outcomes))
        self.assertEqual(CanonicalSelection.from_dict(values['identity']['payload']['selection']).scope.overtime,'unknown')
        self.assertEqual([r.decimal_odds.original for r in reference.outcomes], ['2.0']*2)
        for field, replacement in (('source',dict(values['reference']['payload']['outcomes'][0]['source'],native_event_id='other')),
                ('decimal_odds','9.9'),('source_at','2026-10-03T00:00:01Z')):
            bad = deepcopy(values)
            bad['reference']['payload']['outcomes'][0][field] = replacement
            with self.assertRaises(ValueError):
                _reference(q,bad,roles)


if __name__ == '__main__':
    unittest.main()
