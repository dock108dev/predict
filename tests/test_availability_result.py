"""Independent size, exchange movement, SGO movement and failure evidence."""
from datetime import timedelta
from fractions import Fraction as F

import pytest

from app.collection.native_trading_identity import native_event, record
from app.comparison.availability_result import assess
from app.storage.store import stamp
from tests.test_availability_kalshi import fixture, AT


def original(at=AT, *, limit='.50', p='.54'):
    book, _ = fixture()
    event = native_event('kalshi', book['event_id'], 'NBA', at+timedelta(hours=2),
                         dict(home='a', away='b'), dict(home='Home', away='Away'), proof={})
    contract = book['contract']
    contract['starts_at'] = event['scheduled_start']
    contract['settlement'].update(available=True, rule_id='authored', overtime='included', equality='not_possible')
    selected = record('kalshi', event, book['market_id'], 'yes', 'yes', 'total', 'over', '15/2',
                      settlement=contract['settlement'])
    book.update(fee=dict(model='kalshi_direct_taker_order', schedule_revision='fixture', coefficient='0'),
                levels=[dict(price=limit, quantity='1')], received_at=at.isoformat(), complete=True)
    return dict(book=book, record=selected, reference=dict(probability=p), game_link={},
                row=dict(posted=dict(native_price_probability=limit)))


def evidence(value, levels, **changes):
    proof = dict(requested_at=AT.isoformat(), received_at=AT.isoformat(), status=200)
    image = dict(value['book'], receipts=[proof], valid_until=(AT+timedelta(seconds=10)).isoformat(),
                 levels=[dict(price=p, quantity=q) for p, q in levels])
    return dict(image, **changes)


def check(levels, *, latest='.54', **changes):
    frozen = original()
    ref = dict(probability=latest) if latest else None
    return assess(frozen, evidence(frozen, levels, **changes), ref, at=AT, trigger_at=AT)


def test_exchange_survives_but_fair_moves_to_two_point_six():
    result = check([('.50', 50)], latest='.513')
    assert result['disposition'] == 'edge_below_threshold'
    assert result['price_available'] and result['sufficient_depth'] and not result['edge_survives']
    assert result['flags'] == ['edge_below_threshold', 'sportsbook_moved']
    assert F(result['liquidity']['modeled_net_ev']) == F(26, 1000)
    assert F(result['original_fair_ev']) == F(8, 100)
    assert F(result['liquidity']['modeled_win_profit_usd']) == 25


def test_combined_better_levels_and_excluded_worse_price():
    image = [('.40', 10), ('.50', 38), ('.51', 1000)]
    result = check(image, latest='.515')
    assert result['disposition'] == 'confirmed'
    assert F(result['liquidity']['modeled_stake_usd']) == 23
    assert F(result['liquidity']['modeled_native_quantity']) == 48
    assert check([('.40', 10), ('.50', 37), ('.51', 1000)])['disposition'] == 'insufficient_depth'
    assert check([('.51', 1000)])['disposition'] == 'price_moved'
    assert check([('.50', 50)], latest='.515')['disposition'] == 'confirmed'
    assert check([('.50', 50)], latest='.514999')['disposition'] == 'edge_below_threshold'


@pytest.mark.parametrize('change,reason', [({'complete':False}, 'truncated'),
    ({'market_id':'another'}, 'mismatched_receipt'), ({'native_side':'no'}, 'mismatched_receipt'),
    ({'valid_until': AT.isoformat()}, 'stale'), ({'receipts':[]}, 'stale')])
def test_no_false_failure_on_incomplete_evidence(change, reason):
    result = check([('.50', 49)], **change)
    assert result['disposition'] == 'inconclusive'
    assert result['reason'] == reason and result['sufficient_depth'] is None


def test_missing_reference_preserves_size_and_original_fair_calculation():
    result = check([('.50', 50)], latest=None)
    assert result['price_available'] and result['sufficient_depth']
    assert result['edge_survives'] is None and result['disposition'] == 'inconclusive'
    assert F(result['original_fair_ev']) == F('.08')
    assert stamp(result['book']['received_at']) == AT
