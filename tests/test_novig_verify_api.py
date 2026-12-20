import asyncio
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import ClientSession, UnixConnector, web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from app.dashboard import novig_verify
from app.dashboard.owner_session import OwnerSessions
from app.dashboard.request_guard import dashboard_guard
from app.research.novig_paper_automation import Skip
from app.research.novig_quote_check import ObservationUnavailable, UnsupportedObservation
from app.research.novig_quote_check_paper import _PaperQuoteReader


OFFER = 'a' * 64
REVISION = 'b' * 64
AT = datetime(2026, 12, 19, 16, 28, tzinfo=timezone.utc)


def app_for_verify(*, owner=None):
    middleware = [dashboard_guard(SimpleNamespace(database_mode=True), logger=__name__)]
    if owner is not None:
        middleware.insert(0, owner.protect)
    app = web.Application(middlewares=middleware)
    novig_verify.mount(app)
    return app


def packet():
    return dict(kind='novig-read-only-comparison', offer_id=OFFER, revision=REVISION, as_of=AT,
                dashboard=dict(book=dict(ask_price='12/25', received_at=AT.isoformat()),
                               posted_odds='+108', stake_usd='25', stake_ev_as_displayed=None,
                               fee_mode=dict(enabled=False), stake_calculation=dict(status='unavailable')),
                production=dict(book=dict(ask_price='12/25'), book_receipt=dict(received_at=AT.isoformat(),
                    headers={'Authorization': 'test-only-header'})),
                paper=dict(status='observed', reference_status='unavailable',
                           book_receipt=dict(received_at=AT.isoformat(), sha256='raw-test-receipt'),
                           levels=[dict(price='1/2', quantity=15), dict(price='51/100', quantity=6000)],
                           sizing=dict(full_size_supported=True, best_ask_ev=None,
                                       full_size=dict(limit='51/100', quantity=5500))),
                receipt_skew_seconds=0)


def test_owner_guard_and_get_only_route_keep_observed_asks_separate_from_size():
    async def scenario():
        with TemporaryDirectory(prefix='nvverify-', dir='/tmp') as directory:
            root = Path(directory)
            credentials = root / 'owner-auth'
            credentials.write_text('test-owner $2b$04$' + 'x' * 53 + '\n')
            owner = OwnerSessions(credentials, root / 'owner.sqlite3', check=lambda pw, _: pw == b'fixture-pass')
            runner = web.AppRunner(app_for_verify(owner=owner))
            await runner.setup()
            socket = str(root / 'app.sock')
            await web.UnixSite(runner, socket).start()
            try:
                async with ClientSession(connector=UnixConnector(path=socket)) as client:
                    url = 'http://127.0.0.1:8784' + novig_verify.ROUTE
                    params = dict(offer=OFFER, revision=REVISION, stake='25/1')
                    auth = {'Authorization': 'Basic ' + b64encode(b'test-owner:fixture-pass').decode('ascii')}
                    async def read(_client, _identity, *, probe, **options):
                        result = packet()
                        result.pop('production' if probe == 'paper' else 'paper')
                        return result

                    with patch.object(novig_verify, 'verify_quote', AsyncMock(side_effect=read)) as verify:
                        response = await client.get(url, params=params)
                        assert response.status == 401
                        response = await client.get(url, params=params,
                                                    headers={**auth, 'Sec-Fetch-Site': 'cross-site'})
                        assert response.status == 403
                        response = await client.head(url, params=params, headers=auth)
                        assert response.status == 405
                        verify.assert_not_awaited()

                        response = await client.get(url, params=params, headers=auth)
                        assert response.status == 200
                        assert response.headers['Cache-Control'] == 'no-store'
                        wire = await response.text()
                        assert 'test-only-header' not in wire and 'raw-test-receipt' not in wire
                        result = await response.json()
                        assert result['production']['book']['ask_price'] == '12/25'
                        assert result['dashboard']['fee_mode']['enabled'] is False
                        assert result['dashboard']['stake_ev_as_displayed'] is None
                        assert 'paper' not in result
                        assert verify.await_args.kwargs['probe'] == 'production'
                        paper = await client.get('http://127.0.0.1:8784' + novig_verify.PAPER_ROUTE,
                                                 params=params, headers=auth)
                        assert paper.status == 200
                        result = await paper.json()
                        assert 'production' not in result
                        assert result['paper']['levels'] == [{'price': '1/2', 'quantity': 15}]
                        assert result['paper']['sizing']['full_size']['limit'] == '51/100'
                        assert result['paper']['book_receipt']['received_at'] == AT.isoformat()
                        assert verify.await_args.args[1] == (OFFER, REVISION)
                        assert verify.await_args.kwargs['stake'] == Fraction(25)
                        assert verify.await_args.kwargs['connector'] is novig_verify.connect
                        assert verify.await_args.kwargs['probe'] == 'paper'
            finally:
                await runner.cleanup()

    asyncio.run(scenario())


def test_paper_quote_transport_refuses_non_catalog_calls_and_spends_a_bounded_budget():
    reader = object.__new__(_PaperQuoteReader)
    reader.kickoff = datetime.now(timezone.utc) + timedelta(minutes=1)
    reader.deadline = monotonic() + 10
    reader.remaining_requests = 1
    with patch.object(reader, '_catalog_read', AsyncMock(return_value='signed-catalog')) as read:
        with pytest.raises(Skip, match='paper_quote_read_only'):
            reader._request('POST', '/v3/orders')
        with pytest.raises(Skip, match='paper_quote_read_only'):
            reader._request('GET', '/v3/orders')
        assert reader._request('GET', '/v3/catalog/events') == 'signed-catalog'
        with pytest.raises(Skip, match='paper_quote_request_budget'):
            reader._request('GET', '/v3/catalog/events')
        read.assert_awaited_once()


@pytest.mark.parametrize(('params', 'failure', 'status', 'reason'), [
    (dict(offer=OFFER, revision='current'), None, 400, 'invalid_novig_verification_request'),
    (dict(offer=OFFER, revision=REVISION, stake='2/3'), None, 400, 'invalid_novig_verification_request'),
    (dict(offer=OFFER, revision=REVISION, extra='value'), None, 400, 'invalid_novig_verification_request'),
    (dict(offer=OFFER, revision=REVISION), ObservationUnavailable, 410, 'novig_snapshot_unavailable'),
    (dict(offer=OFFER, revision=REVISION), UnsupportedObservation, 422, 'novig_quote_outside_scope'),
])
def test_verify_errors_are_typed_and_invalid_requests_never_start_a_probe(params, failure, status, reason):
    async def scenario():
        async with TestClient(TestServer(app_for_verify())) as client:
            with patch.object(novig_verify, 'verify_quote', AsyncMock(side_effect=failure)) as verify:
                response = await client.get(novig_verify.ROUTE, params=params)
                assert response.status == status
                assert await response.json() == {'reason': reason}
                assert verify.await_count == int(failure is not None)

    asyncio.run(scenario())


def test_duplicate_requests_share_a_probe_without_queueing_other_quotes():
    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()

        async def probe(*_args, **_kwargs):
            started.set()
            await release.wait()
            return packet()

        async with TestClient(TestServer(app_for_verify())) as client:
            params = dict(offer=OFFER, revision=REVISION)
            with patch.object(novig_verify, 'verify_quote', AsyncMock(side_effect=probe)) as verify:
                first = asyncio.create_task(client.get(novig_verify.ROUTE, params=params))
                await asyncio.wait_for(started.wait(), timeout=2)
                same = asyncio.create_task(client.get(novig_verify.ROUTE, params=dict(params, stake='25.00')))
                try:
                    busy = await client.get(novig_verify.ROUTE, params=dict(params, revision='c' * 64))
                    assert busy.status == 503
                    assert await busy.json() == {'reason': 'novig_verification_busy'}
                finally:
                    release.set()
                first, second = await asyncio.gather(first, same)
                assert first.status == second.status == 200
                assert await first.json() == await second.json()
                verify.assert_awaited_once()

    asyncio.run(scenario())


def test_missing_exact_revision_can_check_latest_without_resubmitting_a_revision():
    async def scenario():
        current = 'c' * 64

        async def verify(_client, identity, **_):
            if identity == (OFFER, REVISION):
                raise ObservationUnavailable
            assert identity == (OFFER, None)
            return dict(packet(), revision=current, observation_source='latest_database_quote')

        async with TestClient(TestServer(app_for_verify())) as client:
            with patch.object(novig_verify, 'verify_quote', AsyncMock(side_effect=verify)) as probe:
                exact = await client.get(novig_verify.ROUTE, params=dict(offer=OFFER, revision=REVISION))
                assert exact.status == 410
                ambiguous = await client.get(novig_verify.LATEST_ROUTE, params=dict(offer=OFFER, revision=REVISION))
                assert ambiguous.status == 400
                latest = await client.get(novig_verify.LATEST_ROUTE, params=dict(offer=OFFER))
                assert latest.status == 200
                assert (await latest.json())['revision'] == current
                double = await client.get(novig_verify.LATEST_ROUTE, params=dict(offer=OFFER))
                assert double.status == 503
                assert probe.await_count == 2

    asyncio.run(scenario())
