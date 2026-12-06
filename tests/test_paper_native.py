"""Exact, gradeable paper candidates over retained native books."""

from copy import deepcopy
from fractions import Fraction as F

import pytest

from app.collection.native_trading_identity import native_event, record
from app.comparison.execution_contract import expected
from app.comparison.experiment_depth_execution import NATIVE_FIXED_PROFIT_VERSION
from app.research import paper_native
from offline.paper import paper_results
from tests.test_liquidity_execution import AT, START, admitted


def decision(*, ask='.25', probability='.40', family='spread', capacity=12000, main=True):
    side, line, reference_line = ('away', '10.5', '-10.5') if family == 'spread' else ('home', None, None)
    book = admitted((ask, capacity, capacity), family=family, side=side, line=line, coefficient='.03')
    event = native_event('novig', book['event_id'], 'NCAAB', START,
        dict(home='home', away='away'), dict(home='Home', away='Away'), proof={'source': 'fixture'})
    quote = record('novig', event, book['market_id'], book['outcome_id'], 'buy',
        family, side, line, settlement=book['contract']['settlement'], main=main)
    book['receipt_refs'] = ['native-receipt']
    prices = [dict(source_at=book['source_at'], received_at=book['received_at']) for _ in range(2)]
    reference = dict(probability=probability, fair_odds='fixture', fair_decimal_odds=str(1/F(probability)),
        prices=prices, event_id='sgo-match', selected_outcome=side,
        market=dict(family=family, period='full_game', line=reference_line))
    link = dict(status='matched', sgo_event_id='sgo-match', sgo_start=START, canonical_game_id='canonical:match')
    candidate = dict(record=quote, book=book, game_link=link, reference=reference,
        reference_valid_until=book['valid_until'], reference_reason=None)
    contract_id = expected(quote)['contract_id']
    shadow = dict(id='frozen-shadow', known_at=AT, official_shadow=dict(candidates={contract_id: candidate}))
    checkpoint = dict(id='sgo-checkpoint', target_at=AT,
        snapshot=dict(event=dict(scheduled_start=START), source_event=dict(event_id='sgo-match')))
    entry = dict(game_id='game', title='Away at Home', starts_at=START)
    policy = dict(target_profit_usd='25', minimum_ev='1/25')
    return shadow, entry, checkpoint, policy


@pytest.mark.parametrize('family,ask,probability,odds', [
    ('spread', '.25', '.40', '+300'),
    ('moneyline', '.75', '.84', '-300'),
])
def test_size_both_odds_endpoints_from_original_native_book(family, ask, probability, odds):
    inputs = decision(family=family, ask=ask, probability=probability)
    saved = deepcopy(inputs[0])
    tickets, gaps = paper_native.candidates(*inputs)
    assert not gaps
    ticket, = tickets
    witness = ticket['witness']
    original = witness['original_offer']
    calculation = witness['sized_calculation']
    assert ticket['decision_at'] == AT and ticket['family'] == family and ticket['posted_odds'] == odds
    assert ticket['native_game_link']['sgo_event_id'] == 'sgo-match'
    assert ticket['identity']['provider'] == calculation['source']['provider'] == 'novig'
    assert F(original['record']['quote']['original']['native_price_probability']) == F(ask)
    assert ticket['portfolio_selection'] == {'tier': 'main', 'line_role': 'main', 'line_role_basis': 'native_source'}
    assert ticket['depth']['version'] == calculation['sizing']['execution_rule'] == NATIVE_FIXED_PROFIT_VERSION
    assert ticket['depth']['full_size_supported'] and ticket['depth']['receipt_refs'] == ['native-receipt']
    assert F(ticket['depth']['modeled_fee_usd']) > 0
    cash = calculation['fee']
    stake = F(ticket['cash_commitment_usd'])
    assert F(cash['cashflows']['loss']['net_receipt_usd']) == 0
    win_profit = F(cash['cashflows']['win']['net_receipt_usd']) - stake
    assert abs(win_profit - 25) < F('.01')
    assert F(ticket['ev']) == F(probability) * (win_profit + stake) / stake - 1 >= F('1/25')
    raw_candidate = inputs[0]['official_shadow']['candidates'][witness['native_contract_id']]
    assert original == paper_native.original_offer(raw_candidate)
    assert inputs[0] == saved


@pytest.mark.parametrize('overrides,reason', [
    ({'ask': '.245'}, 'native_odds_outside_band'),
    ({'ask': '.755'}, 'native_odds_outside_band'),
    ({'probability': '.26'}, 'net_ev_below_minimum'),
    ({'capacity': 1000}, 'partial_size'),
    ({'main': None}, 'native_line_role_unverified'),
])
def test_requires_band_ev_capacity_and_native_role(overrides, reason):
    assert paper_native.candidates(*decision(**overrides)) == ([], {reason: 1})


def test_requires_retained_reference_for_the_exact_sgo_occurrence_and_line():
    inputs = decision()
    candidate, = inputs[0]['official_shadow']['candidates'].values()
    candidate['reference']['market']['line'] = '-9.5'
    assert paper_native.candidates(*inputs) == ([], {'native_reference_binding_unverified': 1})
    candidate['reference']['market']['line'] = '-10.5'
    candidate['reference']['prices'][0]['received_at'] = '2026-11-27T23:50:01Z'
    assert paper_native.candidates(*inputs) == ([], {'native_reference_timing_unverified': 1})
    candidate['game_link']['sgo_event_id'] = 'different-sgo-event'
    assert paper_native.candidates(*inputs) == ([], {'native_game_binding_unverified': 1})


def test_exact_reference_role_is_available_when_the_native_source_has_no_role():
    inputs = decision(main=None)
    candidate, = inputs[0]['official_shadow']['candidates'].values()
    reference = candidate['reference']
    reference.update(main_line_reference_book='fanduel', main_line_evidence=True)
    [ticket], gaps = paper_native.candidates(*inputs)
    assert not gaps
    assert ticket['portfolio_selection'] == dict(line_role='main', tier='main', line_role_basis='exact_reference_main')

    reference['main_line_evidence'] = False
    assert paper_native.candidates(*inputs) == ([], {'native_line_role_unverified': 1})
    reference['required_input_prices'] = [
        dict(row, market='spread', venue='fanduel', side=side, line=line, alternate=True)
        for row, side, line in zip(reference['prices'], ('away', 'home'), ('10.5', '-10.5'), strict=True)
    ]
    [ticket], gaps = paper_native.candidates(*inputs)
    assert not gaps
    assert ticket['portfolio_selection'] == dict(line_role='alternate', tier='alternate',
                                                 line_role_basis='exact_reference_alternate')

    candidate['record']['comparison_source_metadata']['alternate'] = False
    [ticket], _ = paper_native.candidates(*inputs)
    assert ticket['portfolio_selection'] == dict(line_role='main', tier='main', line_role_basis='native_source')


def test_grade_native_spread_only_against_its_bound_retained_game():
    [ticket], _ = paper_native.candidates(*decision())
    calculation = ticket['witness']['sized_calculation']
    commitment = F(ticket['cash_commitment_usd'])
    known = dict(league='NCAAB', source_event_id='sgo-match', starts_at=START)
    result = dict(state='final', home='Home', away='Away', home_score=81, away_score=76)
    state, reason, _, returned = paper_results._grade(ticket, calculation, known, result, commitment)
    assert (state, reason) == ('win', 'decisive_full_game_score')
    assert returned == F(calculation['fee']['cashflows']['win']['net_receipt_usd'])
    state, reason, _, returned = paper_results._grade(
        ticket, calculation, dict(known, source_event_id='different-event'), result, commitment)
    assert (state, reason, returned) == ('unsupported', 'frozen_contract_binding_unverified', None)


def test_requires_native_book_provenance_beyond_admissible_clocks():
    inputs = decision()
    shadow = inputs[0]
    candidate, = shadow['official_shadow']['candidates'].values()
    candidate['book']['receipt_refs'] = []
    candidate['book']['identity_receipt_refs'] = ['note']
    shadow['identity_receipts'] = {'note': {'source': 'catalog_only'}}
    assert paper_native.candidates(*inputs) == ([], {'native_book_provenance_unverified': 1})

    candidate['book_committed_at'] = '2026-11-27T23:50:00.1Z'
    assert paper_native.candidates(*inputs) == ([], {'native_book_provenance_unverified': 1})
    candidate['book_committed_at'] = AT
    assert len(paper_native.candidates(*inputs)[0]) == 1
    candidate['book_committed_at'] = None
    shadow['identity_receipts']['note']['source'] = 'synchronized_native_book'
    assert len(paper_native.candidates(*inputs)[0]) == 1


def test_strategy_retention_keeps_all_qualifiers_or_one_control_and_counts_omissions():
    originals = {
        name: next(iter(decision(**options)[0]['official_shadow']['candidates'].values()))
        for name, options in {
            'main': {'ask': '.25', 'probability': '.40'},
            'role-unresolved': {'ask': '.75', 'probability': '.84', 'main': None},
            'near-threshold': {'probability': '.26'},
            'low-ev': {'probability': '.20'},
            'partial': {'capacity': 1000},
            'outside': {'ask': '.245'},
        }.items()
    }
    candidates, audit = paper_native.retained_candidates(dict(candidates=originals), AT)
    assert list(candidates) == ['main', 'role-unresolved']
    assert (audit['observed_candidates'], audit['retained_candidates'], audit['qualifying_candidates']) == (6, 2, 2)
    assert audit['full_size_in_band_venues'] == audit['complete_book_venues'] == ['novig']
    assert audit['exclusions'] == dict(native_odds_outside_band=1, partial_size=1, net_ev_below_minimum=2)
    assert audit['venues']['novig']['control_contract_id'] is None

    below = {key: candidate for key, candidate in originals.items() if key not in candidates}
    candidates, audit = paper_native.retained_candidates(dict(candidates=below), AT)
    assert candidates == {'near-threshold': originals['near-threshold']}
    assert (audit['observed_candidates'], audit['retained_candidates'], audit['qualifying_candidates']) == (4, 1, 0)
    assert audit['exclusions'] == dict(native_odds_outside_band=1, partial_size=1, net_ev_below_minimum=1)
    control = audit['venues']['novig']
    assert control['control_contract_id'] == 'near-threshold'
    assert control['control_exclusion_reason'] == 'net_ev_below_minimum'
    assert (candidates, audit) == paper_native.retained_candidates(dict(candidates=dict(reversed(list(below.items())))), AT)


@pytest.mark.parametrize('venue', ('kalshi', 'polymarket_us', 'prophetx'))
def test_other_official_venue_fills_preserve_their_gradeable_fee_cashflows(venue):
    from app.comparison.scanner_kalshi import resolve
    from tests.test_scanner_kalshi import AT as kalshi_at, inputs as kalshi_inputs

    shadow, entry, checkpoint, policy = decision(ask='.4', probability='.65', capacity=100)
    candidate, = shadow['official_shadow']['candidates'].values()
    book = candidate['book']
    venue_terms = {
        'kalshi': dict(price_bands=[['.01', '.99', '.01']],
            fee=dict(model='kalshi_direct_taker_bound', terms=resolve(*kalshi_inputs(), at=kalshi_at)['fee'])),
        'polymarket_us': dict(quantity_increment='.01', price_bands=[['.01', '.99', '.01']],
            fee=dict(model='polymarket_us_standard_taker_bound', coefficient='.095')),
        'prophetx': dict(quantity_unit='usd_stake', quantity_increment='.01', quantity_minimum='1',
            legal_prices=['.4'], fee=dict(model='prophetx_market_commission', rate='.02',
                rounding='nearest_cent_profit_then_commission', schedule_revision='fixture')),
    }
    book.update(venue=venue, payout_usd='1', **venue_terms[venue])
    quote_record = candidate['record']
    quote_record['event']['provider'] = venue
    quote_record['quote'].update(venue=venue)
    quote_record['quote']['source']['provider'] = venue
    contract_id = expected(quote_record)['contract_id']
    shadow['official_shadow']['candidates'] = {contract_id: candidate}

    [ticket], gaps = paper_native.candidates(shadow, entry, checkpoint, policy)
    assert not gaps
    calculation = ticket['witness']['sized_calculation']
    stake = F(ticket['cash_commitment_usd'])
    win = F(calculation['fee']['cashflows']['win']['net_receipt_usd']) - stake
    assert ticket['venue'] == calculation['source']['provider'] == venue
    assert F(ticket['depth']['modeled_fee_usd']) > 0
    assert win == F(ticket['depth']['modeled_win_profit_usd']) and abs(win - 25) <= F('.20')
    assert F(ticket['ev']) == F(ticket['depth']['modeled_net_ev'])
