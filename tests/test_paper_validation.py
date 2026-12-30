"""Offline reconciliation of the frozen reference and posted cash flow."""
from dataclasses import replace
from fractions import Fraction as F
import json

import pytest

from app.storage import native_trading
from app.storage.paper_validation import local_check
from app.storage.sportsgameodds_reference import prepare_page
from app.storage.store import stamp
from tests.test_availability_sportsbook import AT, detection, fresh_page


def saved(*, prices=None, family='total'):
    original = detection()
    link, record, book = original['game_link'], original['record'], original['book']
    page = fresh_page(prices=prices)
    side, line = 'over', '15/2'
    if family != 'total':
        side, line = 'away', '15/2' if family == 'spread' else None
        record['market_identity']['family'] = family
        record['selection'].update(predicate='cover' if line else 'win',
                                   participant=record['event']['away'], signed_line=line)
        quotes = []
        for q in page.quotes:
            if not q['alternate']:
                continue
            selected = q['side'] == 'over'
            quotes.append(dict(q, market=family, side='away' if selected else 'home',
                               line=('7.5' if selected else '-7.5') if line else None,
                               odd_id='away' if selected else 'home', opposing_odd_id='home' if selected else 'away'))
        page = replace(page, quotes=tuple(quotes))
    ref, _, reason = native_trading.reference(record, link, prepare_page(page), at=AT)
    assert reason is None
    original['reference'] = ref
    book['contract'].update(family=family, selected_side=side, signed_line=line)
    book['levels'][0].update(price='.40', quantity='10')
    original['row'].update(family=family, side=side, line=line, period='full_game',
                           canonical_game_id=link['canonical_game_id'], kickoff=link['native_start'],
                           posted=dict(native_price_probability='.40'))
    original['markets'] = dict(quantity='10', cost='4', fee='0', ev=str(F(ref['probability'])*10/4 - 1))
    # Saved JSON has independent copies of the chosen pair and required inputs.
    return json.loads(json.dumps(original))


@pytest.mark.parametrize('family', ['total', 'spread', 'moneyline'])
def test_reconstructs_complete_pairs_independent_of_input_order(family):
    original = saved(family=family)
    ref = original['reference']
    ref['required_input_prices'].reverse()
    assert ref['book'] == 'fanduel' and F(ref['probability']) == F(63, 118)
    assert local_check(original, AT) == 'consistent'


@pytest.mark.parametrize('length', [0, 1, 2, 3])
def test_truncated_pairs_cannot_support_two_books(length):
    original = saved()
    del original['reference']['required_input_prices'][length:]
    assert local_check(original, AT) in ('unknown', 'contradiction')


def test_missing_required_inputs_does_not_fall_back_to_winning_pair():
    original = saved()
    del original['reference']['required_input_prices']
    assert local_check(original, AT) == 'unknown'


def test_equal_prices_do_not_erase_side_or_book_priority():
    original = saved(prices={venue: ('-110', '-110') for venue in ('fanduel', 'draftkings')})
    ref = original['reference']
    assert F(ref['probability']) == F(1, 2) and local_check(original, AT) == 'consistent'
    ref['prices'].reverse()
    assert local_check(original, AT) == 'contradiction'
    ref.update(book='draftkings', prices=ref['required_input_prices'][2:])
    assert local_check(original, AT) == 'contradiction'


def test_lowest_probability_can_come_from_a_third_book():
    original = saved(prices={'fanduel': ('-120', '+110'), 'draftkings': ('-130', '+110'),
                             'betmgm': ('-110', '-110')})
    assert original['reference']['book'] == 'betmgm'
    assert local_check(original, AT) == 'consistent'
    assert local_check(original, stamp(original['row']['kickoff'])) == 'contradiction'


def test_rejects_higher_probability_even_when_chosen_pair_and_ev_agree():
    original = saved()
    ref = original['reference']
    ref.update(book='draftkings', prices=ref['required_input_prices'][2:],
               probability='273/503', fair_decimal_odds='503/273', fair_odds='-119')
    original['markets']['ev'] = str(F(273, 503)*10/4 - 1)
    assert local_check(original, AT) == 'contradiction'


@pytest.mark.parametrize('patch', [
    dict(event_id='wrong'), dict(period='quarter'), dict(phase='live'), dict(available=False),
    dict(venue='untrusted'), dict(venue='fanduel'), dict(opposing_odd_id='wrong'), dict(side='over'),
    dict(price_american='-150'), dict(received_at=None), dict(input_id='wrong'), dict(input_revision='wrong'),
])
def test_even_the_nonwinning_pair_must_be_valid(patch):
    original = saved()
    original['reference']['required_input_prices'][-1].update(patch)
    assert local_check(original, AT) in ('unknown', 'contradiction')


def test_strike_must_match_inputs_even_if_display_contract_and_record_agree():
    original = saved(family='spread')
    original['record']['selection']['signed_line'] = '-7.5'
    original['book']['contract']['signed_line'] = original['row']['line'] = '-7.5'
    original['reference']['market']['line'] = '7.5'
    assert local_check(original, AT) == 'contradiction'


@pytest.mark.parametrize('patch', [
    dict(trusted_book_count=3), dict(required_trusted_books=1), dict(event_id='wrong'),
    dict(selected_outcome='under'), dict(candidate_probabilities={'fanduel': '63/118', 'draftkings': '1/2'}),
])
def test_conflicting_summary_cannot_certify_valid_inputs(patch):
    original = saved()
    original['reference'].update(patch)
    assert local_check(original, AT) == 'contradiction'
