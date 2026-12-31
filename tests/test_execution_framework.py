"""Exercise durable mock recovery and Novig Paper's signed environment contract."""

import asyncio
from base64 import b64decode
from decimal import Decimal
from hashlib import sha256
import json
from datetime import timedelta
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5
from unittest import skipUnless
from unittest.mock import patch

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from psycopg.types.json import Jsonb
import pytest

from app.research import execution_framework as execution
from app.research import novig_paper_execution as paper
from app.storage.store import encoded, hashed, now, stamp
from tests.latest_board_fixture import LatestBoardFixture, SOCKET


PHASE_TERMS = dict(preGame=dict(coefficient='0.03'), live=dict(coefficient='0.06'))


def simulate_order(connect, adapter, campaign_id, market_id, outcome_id, price):
    """Resume the same exact Paper smoke intent on every invocation."""
    price = execution._limit_price(price)
    market_id, outcome_id = UUID(str(market_id)), UUID(str(outcome_id))
    with connect() as db, db.transaction():
        config = execution.preview(db, campaign_id)['configuration']
        if config is None:
            raise ValueError('Save a disarmed configuration for this campaign first.')
        identity = uuid5(NAMESPACE_URL, f'predict:novig-paper-smoke:{campaign_id}:{adapter.connection_id}:'
                         f'{market_id}:{outcome_id}:{execution._as_decimal(price)}')
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', (str(identity),))
        intent = execution._order(db, identity)
        if intent is None:
            market = adapter.market(market_id)
            at = stamp(now())
            intent = execution.create_intent(db, intent_id=identity, configuration_id=config['id'],
                environment=adapter.environment, market_id=market_id, outcome_id=outcome_id,
                connection_id=adapter.connection_id, limit_price=price, native_quantity=1,
                expires_at=at + timedelta(seconds=30), fee_terms=market['fee'], phase='OPEN_PREGAME',
                evidence_reference='novig_paper_smoke:signed_catalog', at=at)
    current = execution.dispatch(connect, intent['id'], adapter)
    if current['dispatched_at'] is not None:
        current = execution.reconcile(connect, intent['id'], adapter)
    return current


@skipUnless(SOCKET, 'Disposable PostgreSQL required')
class ExecutionSQL(LatestBoardFixture):
    def source(self, name):
        strategy = dict(name=name, minimum_ev='3/100', target_profit_usd='25', execution='paper_only',
                        venue_policy=dict(version='paper-venue-allowlist-1', allow=['novig']))
        identity = hashed(strategy)
        with self.connect() as db:
            db.execute('INSERT INTO public.paper_campaign (id,payload,payload_bytes) VALUES (%s,%s,%s)',
                       (identity, Jsonb(strategy), len(encoded(strategy))))
        return identity

    async def test_configuration_and_mock_survive_reopen(self):
        identity = self.source('Novig · Final 10 Minutes')
        with self.connect() as db:
            initial = execution.preview(db, identity)
            assert not initial['configuration'] and initial['risk']['minimum_ev'] == '0.03'
            assert all(initial['risk'][key] is None for key in execution.DOLLAR_FIELDS)
            with pytest.raises(ValueError, match='valid execution|supported execution'):
                execution.save_preview(db, identity, {'environment': 'production'})
            with pytest.raises(ValueError, match='saved|Save'):
                execution.verify_mock(self.connect, identity)
            saved = execution.save_preview(db, identity)['configuration']
            assert saved['state'] == 'disarmed' and saved['approval_mode'] == 'approve_each_order'
            assert execution.save_preview(db, identity)['configuration'] == saved

        result = execution.verify_mock(self.connect, identity)
        assert execution.verify_mock(self.connect, identity) == result
        validation = result['mock_validation']
        assert validation['state'] == 'filled' and validation['filled_quantity'] == 100
        assert Decimal(validation['actual_fee']) == Decimal('.00747')
        assert set(validation['checks']) == set(execution.MOCK_CHECKS)

        with self.connect() as db:
            assert execution.preview(db, identity) == result
            events = db.execute('SELECT * FROM public.execution_order_event WHERE intent_id=%s',
                                (validation['intent_id'],)).fetchall()
            assert sum(e['kind'] == 'dispatch_started' for e in events) == 1
            assert sum(e['kind'] == 'fill' for e in events) == 2
            assert len({e['venue_fill_id'] for e in events if e['kind'] == 'fill'}) == 2
            assert {e['evidence']['vwap'] for e in events if e['kind'] == 'fill'} == {'0.46', '0.465'}
            assert {'OPEN', 'FILLED'} <= {e['evidence'].get('status') for e in events}
            assert db.execute('SELECT stopped FROM public.execution_control WHERE configuration_id=%s',
                              (saved['id'],)).fetchone()['stopped']
            revised = execution.save_preview(db, identity, {'per_order_budget': '5.00'})
            assert revised['configuration']['version'] == 2
            assert revised['configuration']['risk']['per_order_budget'] == '5'
            assert revised['mock_validation'] is None
            assert revised['configuration'] in execution.settings(db)['live_configurations']
            assert db.execute('SELECT count(*) FROM public.execution_order_intent WHERE configuration_id=%s',
                              (saved['id'],)).fetchone()['count'] == 1

    async def test_paper_smoke_reconciles_queued_expiry_and_preserves_stop(self):
        identity = self.source('Paper smoke verification')
        with self.connect() as db:
            first = execution.save_preview(db, identity)['configuration']

        class SignedWalletFixture:
            environment = paper.PAPER_ENVIRONMENT
            connection_id = uuid4()
            order_id = uuid4()
            placements = 0
            state = 'PENDING'

            def market(self, market_id):
                return {'fee': PHASE_TERMS}

            def place(self, order, *, at):
                self.placements += 1
                return {'order_id': self.order_id}

            def read(self, order):
                return (dict(clientId=str(order['id']), orderId=str(self.order_id),
                             marketId=str(order['market_id']), outcomeId=str(order['outcome_id']),
                             qty=1, price='0.47', remaining=1, status=self.state), [])

        fixture = SignedWalletFixture()
        market_id, outcome_id = uuid4(), uuid4()
        queued = simulate_order(self.connect, fixture, identity, market_id, outcome_id, '0.47')
        assert queued['state'] == 'queued' and queued['venue_order_id'] == fixture.order_id
        with self.connect() as db:
            execution.stop(db, first['id'], paper.PAPER_ENVIRONMENT)
            revised = execution.save_preview(db, identity, {'per_order_budget': '5'})['configuration']
        fixture.state = 'CANCELED'
        expired = simulate_order(self.connect, fixture, identity, market_id, outcome_id, '0.47')
        assert expired['id'] == queued['id'] and expired['state'] == 'canceled'
        assert expired['maximum_cash'] == Decimal('0.00478') and fixture.placements == 1
        with (patch.dict('os.environ', {paper.PAPER_KEY_ID: str(fixture.connection_id),
                                      paper.PAPER_KEY_FILE: '/paper-key-example.pem'}),
              self.connect() as db):
            assert execution.settings(db)['paper_connection']['state'] == 'configured_unverified'
            assert revised['version'] == 2
        with pytest.raises(execution.ExecutionStopped):
            simulate_order(self.connect, fixture, identity, market_id, uuid4(), '0.47')

    async def test_paper_wallet_readback_reopens_one_uncertain_fill_after_stop(self):
        identity = self.source('Paper filled verification')
        order_id, fill_id = uuid4(), uuid4()
        market_id, outcome_id, key_id = uuid4(), uuid4(), uuid4()
        with self.connect() as db:
            config = execution.save_preview(db, identity)['configuration']

        class SignedWalletFixture:
            environment = paper.PAPER_ENVIRONMENT
            connection_id = key_id
            placements = 0
            readable = False
            charged = '-0.00008'

            def market(self, _market_id):
                return {'fee': PHASE_TERMS}

            def place(self, order, *, at):
                self.placements += 1
                raise paper.SubmissionUncertain()

            def read(self, order):
                if not self.readable:
                    return None
                self.filled_at = int(order['dispatched_at'].timestamp() * 1000)
                identifiers = dict(clientId=str(order['id']), orderId=str(order_id),
                                   marketId=str(market_id), outcomeId=str(outcome_id))
                return (dict(identifiers, qty=1, price='0.485', remaining=0, status='FILLED'),
                        [dict(identifiers, fillId=str(fill_id), qty=1, cost='0.00485', fee='0.00008',
                              taker=True, ts=self.filled_at)])

            def wallet_transactions(self, *, starts_after, starts_before):
                assert starts_after < self.filled_at < starts_before
                return [dict(kind='FILL', ref=str(fill_id), amount='-0.00485'),
                        dict(kind='FEE', ref=str(fill_id), amount=self.charged)]

        active = SignedWalletFixture()
        uncertain = simulate_order(self.connect, active, identity, market_id, outcome_id, '0.485')
        assert uncertain['state'] == 'needs_reconciliation' and active.placements == 1
        with self.connect() as db:
            execution.stop(db, config['id'], paper.PAPER_ENVIRONMENT)
        reopened = SignedWalletFixture()
        with pytest.raises(ValueError, match='unavailable for signed readback'):
            execution.reconcile(self.connect, uncertain['id'], reopened, verify_wallet=True)
        reopened.readable = True
        reopened.charged = '-0.00007'
        with pytest.raises(ValueError, match='wallet debits do not match'):
            execution.reconcile(self.connect, uncertain['id'], reopened, verify_wallet=True)
        reopened.charged = '-0.00008'
        result = execution.reconcile(self.connect, uncertain['id'], reopened, verify_wallet=True)
        assert result == execution.reconcile(self.connect, uncertain['id'], reopened, verify_wallet=True)
        assert result['id'] == uncertain['id'] and result['state'] == 'filled' and reopened.placements == 0
        with (patch.dict('os.environ', {paper.PAPER_KEY_ID: str(key_id),
                                      paper.PAPER_KEY_FILE: '/paper-key-example.pem'}),
              self.connect() as db):
            saved = execution.settings(db)['paper_connection']
        assert saved['state'] == 'saved_verification' and saved['order_id'] == str(order_id)
        assert saved['fill_count'] == 1 and saved['filled_quantity'] == 1
        assert saved['actual_cost'] == '0.00485' and saved['actual_fee'] == '0.00008'


def test_v3_rounding_uses_phase_and_fill_vwap():
    p = Decimal('0.46')
    assert execution.modeled_fee(PHASE_TERMS, 'OPEN_PREGAME', p, 50) == Decimal('0.00373')
    assert execution.modeled_fee(PHASE_TERMS, 'DELAYED', p, 50) == Decimal('0.00746')
    assert execution.modeled_fee(PHASE_TERMS, 'OPEN_PREGAME', p, 1) == Decimal('0.00008')
    assert execution.modeled_fee(PHASE_TERMS, 'OPEN_INGAME', p, 50, taker=False) == 0


def test_signed_paper_placement_and_reconciliation_are_scoped(tmp_path, monkeypatch):
    private = Ed25519PrivateKey.generate()
    file = tmp_path / 'test-paper.pem'
    file.write_bytes(private.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    account, market, event, outcome, intent, order = [str(uuid4()) for _ in range(6)]
    for key in (paper.PAPER_KEY_ID, paper.PAPER_KEY_FILE):
        monkeypatch.delenv(key, raising=False)
    assert paper.paper_connection()['state'] == 'credentials_missing'
    monkeypatch.setenv(paper.PAPER_KEY_ID, account)
    monkeypatch.setenv(paper.PAPER_KEY_FILE, str(file))
    monkeypatch.setenv('NOVIG_HOST', 'https://api.novig.com')
    assert paper.paper_connection()['state'] == 'configured_unverified'
    captured = []

    def transport(req):
        assert req.url.host == 'api.paper.novig.com'
        fields = ('NOVIG-V3', req.headers['Novig-Timestamp'], req.method, req.url.path, req.url.query.decode(),
                  sha256(req.content).hexdigest())
        assert req.headers['Novig-Key-Id'] == account
        private.public_key().verify(b64decode(req.headers['Novig-Signature']), '\n'.join(fields).encode())
        captured.append(req.method)
        if req.url.path == '/v3/catalog/markets/' + market:
            return httpx.Response(200, json=dict(marketId=market, status='OPEN', eventId=event,
                startsTs=1893456000000, outcomes=[{'outcomeId': outcome}], fee=PHASE_TERMS))
        if req.url.path == '/v3/catalog/events/' + event:
            return httpx.Response(200, json=dict(eventId=event, status='OPEN_PREGAME'))
        if req.method == 'POST':
            assert json.loads(req.content) == dict(clientId=intent, outcomeId=outcome, price='0.47',
                                                   qty=100, tif='GTT', ttl=60_000)
            return httpx.Response(201, json=dict(clientId=intent, orderId=order))
        if req.url.path == '/v3/orders':
            item = dict(clientId=intent, orderId=order)
            return httpx.Response(200, json=dict(items=[item] if req.url.params['status'] == 'FILLED' else []))
        assert req.url.path == '/v3/portfolio/fills' and req.url.params['order'] == order
        return httpx.Response(200, json=dict(items=[{'fee': '0.00373'}]))

    at = stamp('2026-12-15T20:00:00Z')
    monkeypatch.setattr(paper.time, 'time_ns', lambda: int(at.timestamp()) * 1_000_000_000)
    adapter = paper.NovigPaper(transport=httpx.MockTransport(transport))
    record = dict(environment=paper.PAPER_ENVIRONMENT, connection_id=adapter.connection_id,
                  market_id=market, outcome_id=outcome, id=intent, limit_price=Decimal('0.47'),
                  native_quantity=100, expires_at=stamp('2026-12-15T20:01:00Z'), venue_order_id=None,
                  evidence_reference=dict(phase='OPEN_PREGAME', fee_terms=PHASE_TERMS))
    assert str(adapter.place(record, at=at)['order_id']) == order
    result, fills = adapter.read(record)
    assert result['orderId'] == order and fills == [{'fee': '0.00373'}]
    assert captured.count('POST') == 1
    with pytest.raises(ValueError, match='same Novig Paper connection'):
        adapter.place(dict(record, environment='production'), at=at)
    assert captured.count('POST') == 1


def test_settings_checks_current_credential_against_saved_fill(tmp_path, monkeypatch):
    private = Ed25519PrivateKey.generate()
    file = tmp_path / 'paper.pem'
    file.write_bytes(private.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    monkeypatch.setenv(paper.PAPER_KEY_ID, str(uuid4()))
    monkeypatch.setenv(paper.PAPER_KEY_FILE, str(file))
    intent, order = str(uuid4()), str(uuid4())
    saved = dict(state='saved_verification', order_id=order, intent_id=intent, filled_quantity=1)
    status = 200
    requests = []

    def request(req):
        requests.append(req.method)
        assert req.url.host == 'api.paper.novig.com'
        if req.url.path == '/v3/orders':
            assert req.url.params['limit'] == '1'
            return httpx.Response(status, json=dict(items=[]))
        assert req.url.path == '/v3/orders/' + order
        return httpx.Response(status, json=dict(orderId=order, clientId=intent, status='FILLED', qty=1, remaining=0))

    monkeypatch.setattr(execution, 'NovigPaper', lambda: paper.NovigPaper(transport=httpx.MockTransport(request)))
    assert asyncio.run(execution.check_paper_connection(saved))['state'] == 'verified'
    assert asyncio.run(execution.check_paper_connection({'state': 'configured_unverified'}))['state'] == 'accessible_unverified'
    status = 401
    assert asyncio.run(execution.check_paper_connection(saved))['state'] == 'unavailable'
    assert asyncio.run(execution.check_paper_connection({'state': 'configured_unverified'}))['state'] == 'unavailable'
    file.unlink()
    assert asyncio.run(execution.check_paper_connection(saved))['state'] == 'unavailable'
    assert requests == ['GET'] * 4


def test_settings_recheck_is_explicit_bounded_single_and_retains_fill(tmp_path, monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from app.dashboard import paper_connection_settings, research_workspace_api
    from app.dashboard.request_guard import dashboard_guard

    private = Ed25519PrivateKey.generate()
    key = tmp_path / 'paper.pem'
    key.write_bytes(private.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    monkeypatch.setenv(paper.PAPER_KEY_ID, str(uuid4()))
    monkeypatch.setenv(paper.PAPER_KEY_FILE, str(key))
    monkeypatch.setattr(paper_connection_settings, 'prepared_root', lambda: tmp_path)
    monkeypatch.setattr(paper, 'PAPER_PROBE_SECONDS', .15)
    monkeypatch.setattr(paper, 'PAPER_PROBE_BYTES', 1024)
    intent, order = str(uuid4()), str(uuid4())
    saved = dict(state='saved_verification', order_id=order, intent_id=intent, filled_quantity=1,
                 verified_at='2026-12-15T00:00:00Z', actual_cost='0.01', actual_fee='0')
    calls = []

    async def work(fn, *_args, **_kwargs):
        assert fn == execution.settings
        return dict(paper_connection=saved, live_configurations=[])

    monkeypatch.setattr(research_workspace_api, 'workspace_work', lambda: work)
    monkeypatch.setattr(execution, 'NovigPaper', lambda: paper.NovigPaper(transport=httpx.MockTransport(request)))

    class Oversize(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'x' * 600
            yield b'x' * 600

    async def request(req):
        calls.append(req)
        if mode == 'slow':
            await asyncio.sleep(2)
        if mode == 'oversize':
            return httpx.Response(200, stream=Oversize())
        started.set()
        await release.wait()
        return httpx.Response(200, json=dict(orderId=order, clientId=intent, status='FILLED', qty=1, remaining=0))

    async def check():
        nonlocal started, release, mode
        started, release = asyncio.Event(), asyncio.Event()
        path = research_workspace_api.BASE + '/execution'
        app = web.Application(middlewares=[dashboard_guard(None, logger=__name__)])
        research_workspace_api.mount(app)
        async with TestClient(TestServer(app)) as client:
            headers = {'Origin': str(client.make_url('/')).rstrip('/')}
            first = await client.get(path)
            assert (await first.json())['paper_connection'] == saved
            assert (await client.head(path)).status == 405
            assert not calls
            async with asyncio.timeout(2):
                pending = asyncio.create_task(client.post(path + '/paper/recheck', json={}, headers=headers))
                await started.wait()
                sibling = asyncio.create_task(client.post(path + '/paper/recheck', json={}, headers=headers))
                read = await client.get(path)
                assert (await read.json())['paper_connection']['state'] == 'saved_verification'
                await asyncio.sleep(.01)
                release.set()
                values = [(await response.json())['paper_connection'] for response in await asyncio.gather(pending, sibling)]
            assert len(calls) == 1
            assert values[0] == values[1] and values[0]['state'] == 'verified'
            assert values[0]['verified_at'] == saved['verified_at']
            assert values[0]['last_verified_at'] == values[0]['checked_at']
            for mode, expected in [('slow', 'timeout'), ('oversize', 'response_too_large')]:
                response = await client.post(path + '/paper/recheck', json={}, headers=headers)
                value = (await response.json())['paper_connection']
                assert value['state'] == 'unavailable' and value['check_reason'] == expected
                assert value['order_id'] == order
                assert value['last_verified_at'] == values[0]['last_verified_at']
            last = await client.get(path)
            assert (await last.json())['paper_connection'] == value
            assert len(calls) == 3
        assert paper_connection_settings.PaperConnectionSettings().saved(saved) == value

    started = release = None
    mode = 'success'
    asyncio.run(check())
