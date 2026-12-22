import asyncio


def test_cursor_error_classification_is_narrow():
    from app.collection.sportsgameodds_transport import _invalid_cursor
    assert _invalid_cursor(b'{"success":false,"error":"Invalid cursor"}')
    assert _invalid_cursor(b'{"success":false,"error":"Cursor expired"}')
    assert not _invalid_cursor(b'{"success":false,"error":"Invalid league"}')
    assert not _invalid_cursor(b'{"success":true,"error":"Invalid cursor"}')
    assert not _invalid_cursor(b'not json')

import pytest

from app.collection.sportsgameodds_transport import SportsgameoddsTransport, TransportFailure, validate_params

PARAMS = {'leagueID': 'NBA,NHL', 'oddID': 'points-home-game-ml-home', 'limit': 5}


class Content:
    def __init__(self, body):
        self.body = body

    async def iter_chunked(self, _size):
        yield self.body


class Response:
    def __init__(self, status=200, body=b'{}', headers=None):
        self.status = status
        self.headers = headers or {}
        self.content = Content(body)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        pass


class Session:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.response


def test_filters_are_scoped_and_bounded():
    assert validate_params(PARAMS) == PARAMS
    for change in ({'limit': 101}, {'leagueID': 'NBA,SOCCER'}, {'oddID': 'player-prop'}, {'apiKey': 'secret'}, {'eventIDs': 'id'}, {'cursor': '\n'}):
        with pytest.raises(ValueError):
            validate_params({**PARAMS, **change})


def test_novig_only_scope_is_enforced_before_reservation_and_transport(monkeypatch, tmp_path):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from app.collection.sportsgameodds_ledger import ObjectLedger
    from app.collection.sportsgameodds_worker import SportsGameOddsWorker
    from app.comparison.reference_scope import REFERENCE_BOOKS, REQUEST_BOOKS, public_scope
    from app.storage.acquisition_snapshot import coverage

    now = datetime.now(timezone.utc)
    ledger = ObjectLedger(tmp_path / 'ledger.sqlite')
    ledger.create_window('test', limit=100, initial_used=0, reserve=10)
    monkeypatch.setenv('PREDICT_NOVIG_ONLY', '1')
    session = Session(Response())
    transport = SportsgameoddsTransport(session=session)
    worker = SportsGameOddsWorker(SimpleNamespace(config={}), transport=transport)
    expected = ['novig', *REFERENCE_BOOKS]
    assert public_scope()['collection_bookmakers'] == expected
    assert public_scope()['trading_venues'] == ['novig']
    assert worker.metrics['alternate_refresh']['bookmaker_filter'] == expected
    main = worker.params(event_ids=['exact'])
    alternate = worker.params(event_ids=['exact'], include_alternates=True)
    discovery = worker.params(league='NFL', starts_after=now.isoformat())
    for params in (main, alternate, discovery):
        assert params['bookmakerID'].split(',') == expected
    assert coverage(alternate)['covers_board']
    assert not coverage(main)['covers_board']
    assert not coverage(dict(alternate, bookmakerID='novig'))['covers_board']
    for request in (PARAMS, dict(main, bookmakerID=','.join(REQUEST_BOOKS)),
                    dict(alternate, bookmakerID='novig,polymarket')):
        # Retained evidence is still structurally valid.
        assert validate_params(request) == request
        with pytest.raises(ValueError, match='unauthorized sportsbook request scope'):
            asyncio.run(transport.fetch(request, 'fixture'))
        with pytest.raises(ValueError, match='unauthorized sportsbook request scope'):
            ledger.reserve('test', 'forbidden', objects=request['limit'], now=now,
                           request=request, usage=dict(used=0, at=now))
    assert not session.calls
    assert ledger.status('test')['held'] == 0
    asyncio.run(transport.fetch(alternate, 'fixture'))
    assert session.calls[0][1]['params']['bookmakerID'].split(',') == expected
    monkeypatch.delenv('PREDICT_NOVIG_ONLY')
    assert public_scope()['collection_bookmakers'] == list(REQUEST_BOOKS)


def test_transport_limits_and_no_retries_or_error_body():
    asyncio.run(_transport_limits_and_no_retries_or_error_body())


def test_transport_preserves_single_event_alternate_shape(monkeypatch):
    timing = iter([10.0, 10.5])
    monkeypatch.setattr('app.collection.sportsgameodds_transport.monotonic', lambda: next(timing))

    async def scenario():
        session = Session(Response())
        transport = SportsgameoddsTransport(session=session)
        params = dict(eventIDs='fixture-event',oddID=PARAMS['oddID'],limit=1,
                      includeAltLines=True,includeOpposingOdds=True,bookmakerID='novig,kalshi,fanduel')
        response = await transport.fetch(params, 'secret')
        assert response.http_seconds == 0.5
        sent = session.calls[0][1]['params']
        assert sent == dict(params, includeAltLines='true', includeOpposingOdds='true')
        assert len(session.calls) == 1

    asyncio.run(scenario())


async def _transport_limits_and_no_retries_or_error_body():
    session = Session(Response(429, b'error with private details', {'Retry-After': '30'}))
    transport = SportsgameoddsTransport(session=session)
    result = await transport.fetch({**PARAMS, 'includeAltLines': False}, 'secret')
    assert result.status == 429 and result.body == b'' and result.retry_after_seconds == 30
    assert len(session.calls) == 1
    assert session.calls[0][1]['headers']['x-api-key'] == 'secret'
    assert session.calls[0][1]['params']['includeAltLines'] == 'false'
    assert session.calls[0][1]['allow_redirects'] is False


def test_response_bound_and_secret_echo_are_suppressed():
    asyncio.run(_response_bound_and_secret_echo_are_suppressed())


async def _response_bound_and_secret_echo_are_suppressed():
    transport = SportsgameoddsTransport(session=Session(Response(body=b'0123456789')), response_bytes=5)
    with pytest.raises(TransportFailure, match='size') as bounded:
        await transport.fetch(PARAMS, 'secret')
    receipt = bounded.value.response
    assert (receipt.status, receipt.body, receipt.body_complete) == (200, b'', False)
    assert bounded.value.reason == 'transport_body_limit'
    transport = SportsgameoddsTransport(session=Session(Response(body=b'secret')))
    with pytest.raises(TransportFailure, match='suppressed') as sensitive:
        await transport.fetch(PARAMS, 'secret')
    assert not sensitive.value.response.body
