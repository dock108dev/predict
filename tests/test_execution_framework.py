"""Exercise durable mock recovery and Novig Paper's signed environment contract."""

from base64 import b64decode
from decimal import Decimal
from hashlib import sha256
import json
from uuid import uuid4
from unittest import skipUnless
from unittest.mock import patch

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from psycopg.types.json import Jsonb
import pytest

from app.research import execution_framework as execution
from app.research import novig_paper_execution as paper, novig_paper_smoke
from app.storage.store import encoded, hashed, stamp
from tests.latest_board_fixture import LatestBoardFixture, SOCKET


PHASE_TERMS = dict(preGame=dict(coefficient='0.03'), live=dict(coefficient='0.06'))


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
        queued = novig_paper_smoke.run(self.connect, fixture, identity, market_id, outcome_id, '0.47')
        assert queued['state'] == 'queued' and queued['venue_order_id'] == fixture.order_id
        with self.connect() as db:
            execution.stop(db, first['id'], paper.PAPER_ENVIRONMENT)
            revised = execution.save_preview(db, identity, {'per_order_budget': '5'})['configuration']
        fixture.state = 'CANCELED'
        expired = novig_paper_smoke.run(self.connect, fixture, identity, market_id, outcome_id, '0.47')
        assert expired['id'] == queued['id'] and expired['state'] == 'canceled'
        assert expired['maximum_cash'] == Decimal('0.00478') and fixture.placements == 1
        with (patch.dict('os.environ', {paper.PAPER_KEY_ID: str(fixture.connection_id),
                                      paper.PAPER_KEY_FILE: '/paper-key-example.pem'}),
              self.connect() as db):
            assert execution.settings(db)['paper_connection']['state'] == 'verified'
            assert revised['version'] == 2
        with pytest.raises(execution.ExecutionStopped):
            novig_paper_smoke.run(self.connect, fixture, identity, market_id, uuid4(), '0.47')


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
