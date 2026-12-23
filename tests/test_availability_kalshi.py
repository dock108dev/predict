"""Kalshi GET-only study reads, independent native bids and expected asks."""

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from fractions import Fraction as F

import httpx
import pytest

from app.collection.availability_kalshi import read_book

AT = datetime(2026, 12, 22, 4, 0, 0, 300000, tzinfo=timezone.utc)
KICKOFF = (AT + timedelta(hours=2)).isoformat()
BOOK = dict(no_dollars=[['0.1300', '2.00'], ['0.4400', '200.00']],
            yes_dollars=[['0.2800', '91.00'], ['0.4200', '37.00']])


def fixture(native='yes', family='total'):
    key = {'moneyline': 'GAME', 'spread': 'SPREAD', 'total': 'TOTAL'}[family]
    event = 'KXNBA' + key + '-TEST'
    ticker = event + '-HOME'
    side = 'home' if native == 'yes' else 'away'
    if family == 'total':
        side = 'over' if native == 'yes' else 'under'
    line = {'moneyline': None, 'total': '15/2', 'spread': '-15/2' if native == 'yes' else '15/2'}[family]
    receipt = dict(venue='kalshi', route=ticker, event_id=event, market_id=ticker, native_side=native,
                   opposite_outcome_id='no' if native == 'yes' else 'yes', outcome_id=native,
                   price_bands=[['0', '1', '0.01']], quantity_increment='0.01', quantity_minimum='0.01',
                   identity_receipts=[dict(native_team_ids=dict(home='abc', away='xyz'))],
                   contract=dict(league='NBA', family=family, period='full_game', phase='pregame',
                                 starts_at=KICKOFF, selected_side=side, signed_line=line,
                                 settlement=dict(native_rules=dict(primary='First', secondary='Second'))),
                   levels=[dict(price='0.01', quantity='99')], payout_usd='1', sequence=99)
    market = dict(ticker=ticker, event_ticker=event, market_type='binary', status='active',
                  notional_value_dollars='1.0000', price_ranges=[dict(start='0', end='1', step='0.01')],
                  rules_primary='First', rules_secondary='Second', custom_strike=dict(basketball_team='abc'),
                  open_time=(AT - timedelta(hours=1)).isoformat(), close_time=KICKOFF,
                  strike_type='structured' if family == 'moneyline' else 'greater')
    if family != 'moneyline':
        market['floor_strike'] = 7.5
    return receipt, market


def check(receipt, market, *, book=BOOK, ticker=None, headers=None, status=200, early=False):
    seen = []

    async def get(url):
        is_book = not seen
        seen.append(url)
        if is_book:
            assert f'/markets/orderbooks?tickers={receipt["market_id"]}&request_id=' in url
            body = dict(orderbooks=[dict(ticker=ticker or receipt['market_id'], orderbook_fp=book)])
        else:
            assert f'/markets/{receipt["market_id"]}?request_id=' in url
            body = dict(market=market)
        sent = AT + timedelta(milliseconds=-1 if early else 50 * len(seen))
        h = {'date': format_datetime(AT, usegmt=True)}
        h.update((headers or {}) if is_book else {'x-kalshi-cache-hits': '1'})
        return httpx.Response(status, request=httpx.Request('GET', url), headers=h, json=body,
                              extensions=dict(requested_at=sent, received_at=sent + timedelta(milliseconds=25)))

    before = deepcopy(receipt)
    result = asyncio.run(read_book(receipt, get=get, trigger_at=AT))
    assert before == receipt
    return result, seen


@pytest.mark.parametrize('family', ['moneyline', 'spread', 'total'])
@pytest.mark.parametrize('side,expected', [
    ('yes', [('0.56', 200), ('0.87', 2)]), ('no', [('0.58', 37), ('0.72', 91)])])
def test_complemented_prices_keep_opposing_quantities(side, expected, family):
    result, seen = check(*fixture(side, family))
    assert result['reason'] is None and len(seen) == 2
    assert result['native_book'] == BOOK
    assert result['complete'] and not result['truncated'] and result['source_at'] is None
    assert 'sequence' not in result
    assert result['receipts'][0]['sha256'] != result['identity_receipts'][0]['sha256']
    assert [(F(level['price']), F(level['quantity'])) for level in result['levels']] == [
        (F(price), count) for price, count in expected]


def test_fractional_grid_and_full_depth():
    receipt, market = fixture()
    receipt.update(quantity_increment='0.01', quantity_minimum='0.01', price_bands=[['0', '1', '0.001']])
    market.update(fractional_trading_enabled=True, price_ranges=[dict(start='0', end='1', step='0.001')])
    bids = [[f'0.{n:03d}0', '1.25'] for n in range(1, 45)]
    result, _ = check(receipt, market, book=dict(BOOK, no_dollars=bids))
    assert len(result['levels']) == 44
    assert F(result['levels'][-1]['price']) == F('0.999')
    assert F(result['levels'][-1]['quantity']) == F('1.25')


@pytest.mark.parametrize('rows', [
    None, [['0.555', '1']], [['0.5500', '1.505']], [['0.4300', '0']], [['0.4300', '-1']],
    [['0.4', '1'], ['0.4', '1']], [['0.4', '1'], ['0.2', '1']], [['0.43', '1.000']],
    [['0.43', 2]], [['0.44000', '1']], [['0.59', '5']], [['0.23']]])
def test_malformed_or_crossed_ladder_is_not_a_shortage(rows):
    result, seen = check(*fixture(), book=dict(BOOK, no_dollars=rows))
    assert len(seen) == 1 and result['reason'] == 'native_book_invalid'


@pytest.mark.parametrize('alteration,reason', [
    (dict(status='inactive'), 'market_unavailable'), (dict(status='closed'), 'market_unavailable'),
    (dict(status='unknown'), 'native_market_open_unverified'), (dict(ticker='other'), 'mismatched_receipt'),
    (dict(event_ticker='other'), 'mismatched_receipt'), (dict(floor_strike=8.5), 'mismatched_receipt'),
    (dict(rules_secondary='changed'), 'market_terms_changed'),
    (dict(fractional_trading_enabled=False), 'market_terms_changed'),
    (dict(fee_waiver_expiration_time=KICKOFF), 'market_terms_changed'),
])
def test_empty_book_must_have_verified_open_market(alteration, reason):
    receipt, market = fixture()
    empty = dict(yes_dollars=[], no_dollars=[])
    result, _ = check(receipt, market, book=empty)
    assert result['complete'] and result['levels'] == []
    result, _ = check(receipt, dict(market, **alteration), book=empty)
    assert result['reason'] == reason and 'levels' not in result


@pytest.mark.parametrize('options,reason', [
    (dict(status=404), 'market_unavailable'), (dict(status=429), 'rate_limited'),
    (dict(ticker='unrelated'), 'mismatched_receipt'), (dict(early=True), 'stale'),
    (dict(headers={'age': '1'}), 'stale'), (dict(headers={'x-cache': 'HIT'}), 'stale'),
    (dict(headers={'x-kalshi-cache-hits': '1'}), 'stale'),
    (dict(headers={'date': format_datetime(AT - timedelta(seconds=1))}), 'stale'),
    (dict(headers={'date': format_datetime(AT + timedelta(seconds=1))}), 'stale'),
])
def test_invalid_provenance_or_throttle_skips_second_request(options, reason):
    result, seen = check(*fixture(), **options)
    assert result['reason'] == reason and len(seen) == 1


def test_identity_and_expiry_boundaries():
    receipt, market = fixture('no', 'spread')
    market['custom_strike']['basketball_team'] = 'xyz'
    assert check(receipt, market)[0]['reason'] == 'mismatched_receipt'
    for change in (dict(market_id='../orders'), dict(outcome_id='yes'), dict(route='different')):
        assert check(dict(receipt, **change), market) == (dict(reason='mismatched_receipt'), [])
    receipt['contract']['starts_at'] = AT.isoformat()
    assert check(receipt, market) == (dict(reason='market_unavailable'), [])


def test_retired_fractional_flag_does_not_round_current_active_markets_to_whole_contracts():
    receipt, market = fixture()
    assert 'fractional_trading_enabled' not in market
    result, _ = check(receipt, market, book=dict(BOOK, no_dollars=[['0.4800', '2884.26']]))
    assert F(result['levels'][0]['quantity']) == F('2884.26')
    assert F(result['quantity_increment']) == F('.01')


def test_busy_hour_protects_collection_and_preserves_first_attempts():
    from scripts.replay_kalshi_hour import BUDGET, simulate

    demand = [(i*14, 'first' if i % 21 == 0 else 'other') for i in range(241)]
    old, paper = [simulate(demand, paper=flag, ordinary=9800, size=16384) for flag in (False, True)]
    assert old['requests'] == BUDGET['request_limit'] and old['ordinary_blocked'] > 0
    assert paper['requests'] == 9800 + 12*4
    assert paper['first_complete'] == paper['execution_complete'] == 12
    assert paper['ordinary_sent'] == 9800
    assert paper['tail'] < old['tail']
    pressure = simulate([(3598, 'first')], paper=True, ordinary=6400, size=42000)
    assert pressure['first_blocked'] == 1 and not pressure.get('first_sent')
    assert pressure['bytes'] <= BUDGET['byte_limit']
    assert pressure['requests'] < BUDGET['request_limit']


def test_verification_rechecks_outstanding_reservations_and_rollover():
    from app.collection.availability_worker import _ordinary_reserve
    from app.collection.dashboard_pmus import DOCUMENT_BYTES
    from scripts.replay_kalshi_hour import BUDGET, HOUR, READ

    window = dict(until=HOUR, requests=BUDGET['request_limit']-2, reserved=READ,
                  bytes=BUDGET['byte_limit']-DOCUMENT_BYTES-READ)
    assert not _ordinary_reserve(window, BUDGET, 3, HOUR-.1, READ)
    window['reserved'] = 0
    assert _ordinary_reserve(window, BUDGET, 3, HOUR-.1, READ)
    window['requests'] += 1
    assert not _ordinary_reserve(window, BUDGET, 3, HOUR-.1, READ)
    assert _ordinary_reserve(window, BUDGET, 3, HOUR, READ)


def test_inflight_at_hour_end_is_charged_but_not_completed():
    from scripts.replay_kalshi_hour import HOUR, simulate

    result = simulate([(HOUR - .1, 'first')], paper=True, ordinary=0, size=0)
    assert result['requests'] == result['first_sent'] == result['censored'] == 1
    assert not result.get('first_complete') and not result.get('execution_sent')
