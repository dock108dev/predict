"""Fresh SportsGameOdds event receipts against an exact frozen selection."""
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from fractions import Fraction as F
import json

import pytest

from app.collection.native_trading_identity import link
from app.collection.sportsgameodds_adapter import parse_page
from app.collection.sportsgameodds_current_rows import event_record
from app.comparison.availability_sportsbook import combine, exchange_result, verify
from app.normalization.college_registry import sgo_registry
from app.storage import native_trading
from app.storage.sportsgameodds_reference import prepare_page
from app.storage.store import stamp
from tests.test_availability_result import AT, evidence, original

CLOCK = dict(trigger_at=AT-timedelta(seconds=1), at=AT)


def body(at=AT, *, event_id='game', kickoff=None, prices=None):
    odds = {}
    if prices is None:
        prices = {'fanduel': ('-120', '+110'), 'draftkings': ('-130', '+110')}
    for index, (side, opposite) in enumerate((('over', 'under'), ('under', 'over'))):
        key = 'points-all-game-ou-' + side
        books = {}
        for name, pair in prices.items():
            if pair[index] is None:
                continue
            main = dict(available=True, odds='-110', lastUpdatedAt=(at-timedelta(hours=9)).isoformat(),
                        overUnder='8.5')
            books[name] = dict(main, altLines=[dict(main, odds=pair[index], overUnder='7.5')])
        odds[key] = dict(oddID=key, opposingOddID='points-all-game-ou-' + opposite,
                         periodID='game', statID='points', statEntityID='all', betTypeID='ou',
                         sideID=side, byBookmaker=books)
    event = dict(eventID=event_id, leagueID='NBA', odds=odds,
                 teams=dict(home=dict(names=dict(long='Boston Celtics'), teamID='BOS'),
                            away=dict(names=dict(long='New York Knicks'), teamID='NYK')),
                 status=dict(startsAt=(kickoff or at+timedelta(hours=2)).isoformat(),
                             live=False, started=False))
    return json.dumps(dict(success=True, data=[event])).encode()


def fresh_page(at=AT, **kwargs):
    page = parse_page(body(at, **kwargs), at.isoformat())
    return replace(page, request_scope=dict(eventIDs=kwargs.get('event_id', 'game'), limit=1),
                   request_started_at=(at-timedelta(milliseconds=200)).isoformat(),
                   received_at=at.isoformat())


def detection(at=AT):
    frozen = original(at)
    frozen['row']['league'] = 'NBA'
    native = frozen['record']['event']
    native.update(home='NBA:BOS', away='NBA:NYK',
                  participants={'Boston Celtics': 'NBA:BOS', 'New York Knicks': 'NBA:NYK'})
    page = fresh_page(at-timedelta(minutes=34), kickoff=at+timedelta(hours=2))
    event = event_record(page.events[0], page.receipt_sha256, page.received_at, sgo_registry())
    game = link(native, [dict(event=event, canonical_game_id='canonical')])
    frozen['game_link'] = game
    ref, _, reason = native_trading.reference(frozen['record'], game, prepare_page(page), at=at)
    assert reason is None
    frozen['reference'] = ref
    return frozen


def recheck(page, *, price='.50', size=50, fee='0', frozen=None):
    frozen = frozen or detection()
    frozen['book']['fee']['coefficient'] = fee
    image = evidence(frozen, [(price, size)])
    exchange = exchange_result(frozen, image, **CLOCK)
    sportsbook = verify(frozen, page, **CLOCK)
    return combine(frozen, exchange, sportsbook, **CLOCK)


def test_fresh_unchanged_uses_complete_alternate_pairs_even_with_old_update_clocks():
    frozen = detection()
    before = deepcopy(frozen)
    page = fresh_page()
    result = recheck(page, frozen=frozen)
    assert frozen == before
    assert result['disposition'] == result['exchange']['disposition'] == 'confirmed'
    assert result['sportsbook']['status'] == 'confirmed'
    assert result['sportsbook']['price_change'] == 'unchanged'
    assert result['sportsbook']['receipt_sha256'] == page.receipt_sha256
    assert result['reference']['book'] == 'fanduel'
    assert result['reference']['candidate_probabilities'] == {
        'fanduel': '63/118', 'draftkings': '273/503'}
    # -120 implies 6/11, +110 implies 10/21. Normalize away the book's margin.
    p = F(6, 11) / (F(6, 11) + F(10, 21))
    assert F(result['reference']['probability']) == p
    assert F(result['liquidity']['modeled_net_ev']) == (50*p - 25)/25
    prices = result['reference']['required_input_prices']
    assert len(prices) == 4 and all(q['alternate'] and q['line'] == '7.5' for q in prices)
    assert all(stamp(q['received_at']) == AT and stamp(q['source_at']) == AT-timedelta(hours=9)
               and q['receipt_sha256'] == page.receipt_sha256 for q in prices)


def test_movement_at_a_non_selected_book_cannot_be_called_unchanged():
    prices = {'fanduel': ('-120', '+110'), 'draftkings': ('-130', '+115')}
    result = recheck(fresh_page(prices=prices))
    assert result['sportsbook']['price_change'] == 'changed'
    assert 'sportsbook_moved' not in result['flags']  # Fair probability did not change.
    prices['betmgm'] = ('-125', '+115')
    assert recheck(fresh_page(prices=prices))['sportsbook']['price_change'] == 'coverage_changed'


@pytest.mark.parametrize('odds,disposition', [(('-145', '+145'), 'confirmed'),
                                              (('-129', '-113'), 'confirmed'),
                                              (('-128', '-113'), 'edge_below_threshold')])
def test_refreshed_after_fee_ev_uses_rounded_threshold(odds, disposition):
    result = recheck(fresh_page(prices={'fanduel': odds, 'draftkings': ('-155', '+155')}))
    assert result['exchange']['disposition'] == result['sportsbook']['status'] == 'confirmed'
    assert result['sportsbook']['price_change'] == 'changed'
    assert result['disposition'] == disposition
    assert 'sportsbook_moved' in result['flags']
    ev = F(result['liquidity']['modeled_net_ev'])
    if odds[0] == '-145':
        assert ev == 2*F(145, 245)-1 > F(result['original_fair_ev'])
    elif odds[0] == '-129':
        p = F(129, 229) / (F(129, 229) + F(113, 213))
        assert ev == 2*p-1 < F('0.03') and F('.02995') <= ev
    else:
        assert ev < F('.02995')


@pytest.mark.parametrize('probability,expected', [('.514975', 'confirmed'), ('.5149745', 'edge_below_threshold')])
def test_half_up_boundary_keeps_the_exact_return(probability, expected):
    frozen = detection()
    exchange = exchange_result(frozen, evidence(frozen, [('.50', 50)]), **CLOCK)
    sportsbook = dict(status='confirmed', reference=dict(probability=probability))
    result = combine(frozen, exchange, sportsbook, **CLOCK)
    assert result['disposition'] == expected
    assert F(result['liquidity']['modeled_net_ev']) == 2*F(probability)-1


def test_fee_changes_required_quantity_and_return_but_not_sportsbook_price():
    result = recheck(fresh_page(), size='51.82', fee='.07')
    assert result['disposition'] == 'confirmed'
    assert result['sportsbook']['price_change'] == 'unchanged'
    execution = result['liquidity']
    quantity = F('51.82')
    # 51.82 × 7% × .50 × .50 = $0.90685. Kalshi debits on a $0.0001 grid.
    fee = F('.9069')
    basis = quantity/2 + fee
    assert F(execution['modeled_fee_usd']) == fee
    assert F(execution['modeled_net_ev']) == (quantity*F(63, 118)-basis)/basis
    assert F(execution['modeled_win_profit_usd']) == quantity-basis >= 25
    assert recheck(fresh_page(), size='51.81', fee='.07')['disposition'] == 'insufficient_depth'


def test_improved_exchange_price_is_separate_from_fair_movement():
    result = recheck(fresh_page(), price='.49')
    assert result['disposition'] == 'confirmed'
    assert result['flags'] == ['price_improved']
    assert F(result['liquidity']['modeled_net_ev']) == F(63, 118)/F('.49') - 1
    assert result['original_fair_ev'] == result['liquidity']['modeled_net_ev']


@pytest.mark.parametrize('prices,reason', [
    ({'fanduel': ('-120', None), 'draftkings': (None, '+110')}, 'reference_exact_pair_unavailable'),
    ({'fanduel': ('-120', '+110'), 'draftkings': ('-130', None),
      'untrusted': ('-110', '-110')}, 'reference_two_trusted_books_required'),
])
def test_never_complete_missing_opposing_prices_from_another_book_or_detection(prices, reason):
    result = recheck(fresh_page(prices=prices))
    assert result['exchange']['disposition'] == 'confirmed'
    assert result['sportsbook']['status'] == 'unverified'
    assert result['sportsbook']['attempted_prices']
    assert result['disposition'] == 'inconclusive' and result['reason'] == reason
    assert result['reference'] is result['liquidity']['modeled_net_ev'] is None
    assert F(result['original_fair_ev']) == F(4, 59)


@pytest.mark.parametrize('change', [dict(period='first_half'), dict(market='spread'), dict(line='8.5'),
    dict(phase='live'), dict(venue='other'), dict(event_id='other'), dict(partition='three_way'),
    dict(league='MLB')])
def test_only_the_exact_eligible_line_in_this_response_can_contribute(change):
    page = fresh_page()
    page = replace(page, quotes=tuple(dict(q, **change) for q in page.quotes))
    result = recheck(page)
    assert result['reason'] == 'reference_line_missing'
    assert result['reference'] is None


@pytest.mark.parametrize('change', [dict(opposing_odd_id='another'), dict(available=False),
    dict(source_at=None), dict(source_at=(AT+timedelta(seconds=1)).isoformat())])
def test_ineligible_opposite_side_is_not_counted(change):
    page = fresh_page()
    page = replace(page, quotes=tuple(dict(q, **change) if q['side'] == 'under' else q for q in page.quotes))
    assert recheck(page)['reason'] == 'reference_exact_pair_unavailable'


def test_wrong_game_or_phase_cannot_reuse_prices():
    page = fresh_page()
    event, = page.events
    teams = event['teams']
    for changed in (dict(event, teams=dict(home=teams['away'], away=teams['home'])),
                    dict(event, starts_at=(AT+timedelta(hours=1)).isoformat()),
                    dict(event, event_id='other')):
        assert recheck(replace(page, events=(changed,)))['reason'] == 'occurrence_changed'
    event['status']['postponed'] = True
    assert recheck(page)['reason'] == 'event_unavailable'


def test_shared_page_checks_each_commit_and_exact_selection():
    page, frozen = fresh_page(), detection()
    over = verify(frozen, page, **CLOCK)
    frozen['record']['selection']['predicate'] = 'under'
    under = verify(frozen, page, trigger_at=AT-timedelta(milliseconds=201), at=AT)
    assert over['receipt_sha256'] == under['receipt_sha256']
    assert under['reference']['selected_outcome'] == 'under'
    assert F(under['reference']['probability']) == F(230, 503)  # Lower of the two under probabilities.
    for committed in (stamp(page.request_started_at), AT-timedelta(milliseconds=1)):
        late = verify(frozen, page, trigger_at=committed, at=AT)
        assert late['status'] == 'unverified' and late['reason'] == 'sportsbook_pre_trigger'
    frozen['record']['market_identity']['period'] = 'first_half'
    assert verify(frozen, page, **CLOCK)['reason'] == 'reference_period_unverified'


def test_missing_or_invalid_receipt_does_not_erase_exchange_decline():
    frozen = detection()
    exchange = exchange_result(frozen, evidence(frozen, [('.51', 500)]), **CLOCK)
    for sportsbook in (verify(frozen, None, evidence=dict(reason='budget_blocked'), **CLOCK),
                       verify(frozen, fresh_page(), evidence=dict(receipt_sha256='wrong'), **CLOCK)):
        result = combine(frozen, exchange, sportsbook, **CLOCK)
        assert result['disposition'] == 'inconclusive' and result['price_available'] is False
        assert result['exchange']['disposition'] == 'price_moved'
        assert result['reason'] in ('budget_blocked', 'sportsbook_invalid_receipt')


def test_late_receipt_or_late_save_cannot_confirm():
    frozen = detection()
    exchange = exchange_result(frozen, evidence(frozen, [('.50', 50)]), **CLOCK)
    sportsbook = verify(frozen, fresh_page(), **CLOCK)
    delayed = verify(frozen, fresh_page(), trigger_at=AT-timedelta(seconds=5, microseconds=1), at=AT)
    assert delayed['status'] == 'late' and delayed['reference']
    for first, second in ((exchange, delayed), (dict(exchange, timely=False), sportsbook),
                          (exchange, dict(sportsbook, timely=False))):
        result = combine(frozen, first, second, **CLOCK)
        assert result['disposition'] == 'inconclusive'
        assert result['edge_survives'] is None


def test_attempt_and_quote_must_belong_to_the_returned_receipt():
    frozen, page = detection(), replace(fresh_page(), attempt_id='new')
    conflicting = verify(frozen, page, evidence=dict(request_id='old'), **CLOCK)
    assert conflicting['reason'] == 'sportsbook_invalid_receipt'
    assert verify(frozen, page, evidence=dict(status='unverified'), **CLOCK)['status'] == 'unverified'
    price = next(q for q in page.quotes if q['alternate'])
    price['received_at'] = frozen['reference']['prices'][0]['received_at']
    assert verify(frozen, page, **CLOCK)['reason'] == 'sportsbook_invalid_receipt'


@pytest.mark.parametrize('market,line,opposite', [('spread', '+7.5', '-7.5'), ('moneyline', None, None)])
def test_away_selection_needs_matching_participants_and_opposite_home_handicap(market, line, opposite):
    frozen, page = detection(), fresh_page()
    record = frozen['record']
    record['market_identity']['family'] = market
    record['selection'] = dict(predicate='cover' if line else 'win',
                               participant=record['event']['away'], signed_line=line)
    quotes = []
    for q in page.quotes:
        if q['alternate']:
            away = q['side'] == 'over'
            quotes.append(dict(q, market=market, side='away' if away else 'home', line=line if away else opposite,
                               odd_id='away' if away else 'home', opposing_odd_id='home' if away else 'away'))
    page = replace(page, quotes=tuple(quotes))
    ref = verify(frozen, page, **CLOCK)['reference']
    assert ref['selected_outcome'] == 'away' and F(ref['probability']) == F(63, 118)
    if line:
        for q in page.quotes:
            q['line'] = line
        assert verify(frozen, page, **CLOCK)['reason'] == 'reference_exact_pair_unavailable'
    record['selection']['participant'] = 'other'
    assert verify(frozen, page, **CLOCK)['reason'] == 'reference_outcome_identity_conflict'


def test_single_requested_event_can_have_cursor_without_relaxing_identity_or_line_checks():
    page = replace(fresh_page(), next_cursor='synthetic-page-token')
    assert recheck(page)['disposition'] == 'confirmed'
    event, = page.events
    other = dict(event, event_id='other')
    for events in ((), (other,), (event, other), (event, event)):
        assert recheck(replace(page, events=events))['reason'] == 'occurrence_changed'
    for scope in (None, dict(leagueID='NBA', limit=1), dict(eventIDs='other', limit=1),
                  dict(eventIDs='game,other', limit=2), dict(page.request_scope, cursor='previous')):
        assert recheck(replace(page, request_scope=scope))['reason'] == 'occurrence_changed'
    assert recheck(replace(page, physical_event_ids=('game', 'other')))['reason'] == 'occurrence_changed'
    one_side = tuple(q for q in page.quotes if q['side'] == 'over')
    assert recheck(replace(page, quotes=one_side))['sportsbook']['status'] == 'unverified'


@pytest.mark.parametrize("venue", ["kalshi", "polymarket_us"])
def test_offline_fixed_target_requires_an_independent_executable_receipt(venue):
    from tests.paper_verification_replay import CASES, replay

    for simple in (True, False):
        results = {case: replay(venue, case, simplified=simple) for case in CASES}
        expected = {"normal", "leading_book", "improved"}
        if simple:
            expected.update(("pre_stale", "pre_late", "pre_capacity"))
            if venue == "kalshi":
                expected.add("early_expiry")
        else:
            expected.update(("feed_gap", "restart", "feed_missing", "feed_stale"))
        assert {case for case, row in results.items() if row["fill"]} == expected
        assert results["leading_book"]["book"] == "caesars"
        assert results["below_threshold"]["reason"] == "edge_below_threshold"
        assert results["worse"]["reason"] == "price_moved"
        assert results["unproven_depth"]["reason"] == "truncated"
        assert results["missing_size"]["reason"] == "insufficient_depth"
        assert results["wrong_contract"]["reason"] == "mismatched_receipt"
        assert results["pre_decision"]["reason"] == "pre_decision_or_trigger"
        assert results["execution_capacity"]["exchange_gets"] == (0 if simple else 2)
        assert results["late_execution"]["exchange_gets"] == (1 if simple else 3)
        improved = results["improved"]
        assert F(improved["execution_quantity"]) < F(improved["quantity"])
        assert F(improved["fee"]) > 0
        assert improved["starts_ms"][-2] > improved["decision_ms"]
        for row in results.values():
            assert row["sports_gets"] == 1
            starts = row["starts_ms"]
            assert row["exchange_gets"] == len(starts)
            if venue == "polymarket_us":
                assert all(b-a >= 500 for a, b in zip(starts, starts[1:]))


def test_offline_selection_exhausted_even_on_restart_and_inclusive_threshold():
    from app.comparison.net_win import qualifies
    from tests.paper_verification_replay import replay

    assert qualifies(F(".45"), F(".03"))
    assert qualifies(F(".45"), F(".02995"))
    assert not qualifies(F(".45"), F(".029949"))
    seen = set()
    assert not replay("kalshi", "restart", simplified=True, seen=seen)["fill"]
    repeat = replay("kalshi", "normal", simplified=True, seen=seen)
    assert repeat["reason"] == "duplicate" and not repeat["exchange_gets"] and not repeat["sports_gets"]
    assert replay("polymarket_us", "normal", simplified=True, seen=seen)["fill"]


@pytest.mark.parametrize("family", ["moneyline", "spread"])
def test_offline_team_identity_survives_two_independent_kalshi_checks(family):
    from tests.test_availability_kalshi import fixture, check

    original, market = fixture(family=family)
    decision, _ = check(original, market)
    assert decision["reason"] is None
    # Offline control. Preserve exactly the discovery binding required by
    # the second listing, alongside the newly verified listing evidence.
    preserved = [r for r in original["identity_receipts"] if "native_team_ids" in r]
    listing = [r for r in decision["identity_receipts"] if "native_team_ids" not in r]
    restored = dict(decision, identity_receipts=preserved + listing)
    execution, calls = check(restored, market)
    assert execution["reason"] is None and len(calls) == 2
    changed = dict(market, custom_strike=dict(basketball_team="wrong"))
    assert check(restored, changed)[0]["reason"] == "mismatched_receipt"
