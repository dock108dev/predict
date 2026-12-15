from copy import deepcopy
from datetime import timedelta
from fractions import Fraction as F
import json

import httpx
import pytest

from app.comparison.experiment_depth_execution import NOVIG_RETAIL_FEE_VERSION, evaluate_at_posted_profit
from app.research import paper_price_audit as audit, paper_sportsbook_capture as sportsbook
from app.storage.store import stamp
from tests.test_liquidity_execution import AT, START, admitted

PNG = b'\x89PNG\r\n\x1a\nfixture-image'
URL = 'https://sportsbook.draftkings.com/event/fixture'


def fixture():
    book = admitted(('.47', 9144, 9144), side='away', line='14.5', coefficient='.03')
    book['fee']['version'] = NOVIG_RETAIL_FEE_VERSION
    depth = evaluate_at_posted_profit(book, at=AT, target=25, probability='.5', expected=None, fees_enabled=True)
    assert round(float(F(depth['modeled_net_ev'])) * 100, 2) == 4.72
    reference = dict(book='draftkings', event_id='sgo', url=URL, fair_probability='.5',
                     prices=[dict(side='away', line='14.5', price_american='-110'),
                             dict(side='home', line='-14.5', price_american='-110')])
    decision = dict(variant='win_25', observed_at=AT, source_start_at=START, kickoff_at=START,
                    source_event_id='sgo', home='Nevada', away='Sam Houston',
                    market=audit._quote_identity(book), book=audit._book_observation(book),
                    modeled_fee_usd=depth['modeled_fee_usd'], modeled_net_ev=depth['modeled_net_ev'],
                    cash_commitment_usd=depth['modeled_stake_usd'], win_receipt_usd=depth['modeled_win_receipt_usd'],
                    loss_receipt_usd='0', expected=None, minimum_ev='.03', target_profit_usd='25', reference=reference)
    return decision, dict(book=book, snapshot_id='new-head-revision', state=dict(ranked_until=START))


def mock_profile():
    return dict(method='firecrawl', full_game_market_label='Game Spread', sides=['away', 'home'],
                selectors={key: dict(selector=f'[data-audit={key}]') for key in sportsbook._fields('spread')})


def page_values(**overrides):
    return dict(dict(home='Nevada', away='Sam Houston', kickoff_at=START, market_label='Game Spread',
                     first_line='+14.5', second_line='-14.5', first_price='-110', second_price='-120'), **overrides)


def test_decision_stays_at_47_cents_when_current_48_cent_quote_is_a_pass():
    decision, offer = fixture()
    at = stamp(AT) + timedelta(seconds=1)
    frozen = deepcopy(decision)
    original = audit.simulate_submission(decision, offer, at=at)
    assert original['status'] == 'qualifies' and original['evidence_kind'] == 'simulated_fill'
    assert original['environment'] == 'production_book_simulated'
    offer['book']['levels'] = [dict(price='.48', quantity='8000', orders=['8000'])]
    moved = audit.simulate_submission(decision, offer, at=at)
    assert moved['status'] == 'pass' and moved['evidence_kind'] == 'observed_quote'
    assert moved['reason'] == 'ev_below_minimum'
    assert round(float(F(moved['modeled_net_ev'])) * 100, 2) == 2.57
    assert {'price_movement', 'depth_loss', 'fee_difference'} <= set(moved['attribution'])
    assert decision == frozen


def test_reference_line_change_and_late_capture_cannot_reprice_the_reference():
    decision, _ = fixture()
    at = stamp(AT) + timedelta(seconds=12)
    capture = sportsbook.qualified_capture(decision, mock_profile(), page_values(first_line='+14', second_line='-14'),
                                           PNG, url=URL, captured_at=at)
    changed = audit.compare_sportsbook(decision, capture, tolerance_seconds=30)
    assert changed['status'] == 'line_mismatch' and changed['pairing_seconds'] == 12
    assert 'modeled_net_ev' not in changed
    capture = sportsbook.qualified_capture(decision, mock_profile(), page_values(), PNG, url=URL, captured_at=at)
    paired = audit.compare_sportsbook(decision, capture, tolerance_seconds=30)
    assert paired['status'] == 'paired' and paired['attribution'] == ['reference_price_difference']
    assert F(paired['modeled_net_ev']) < F(decision['modeled_net_ev'])
    capture['captured_at'] = (at + timedelta(seconds=19)).isoformat()
    late = audit.compare_sportsbook(decision, capture, tolerance_seconds=30)
    assert late['reason'] == 'sportsbook_capture_late' and 'modeled_net_ev' not in late


def test_firecrawl_requests_fresh_exact_profile_and_downloads_screenshot_without_key():
    def handler(request):
        if request.method == 'POST':
            payload = json.loads(request.content)
            assert payload['url'] == URL and payload['maxAge'] == 0 and not payload['storeInCache']
            assert request.headers['Authorization'] == 'Bearer test-only'
            assert payload['formats'][0]['rules']['first_price']['type'] == 'list'
            return httpx.Response(200, json=dict(data=dict(metadata=dict(statusCode=200, url=URL),
                parsed={key: [value] for key, value in page_values().items()},
                screenshot='https://evidence.example/image.png')))
        assert 'Authorization' not in request.headers
        assert request.url.host == 'evidence.example'
        return httpx.Response(200, content=PNG)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        values, image, at = sportsbook.firecrawl(URL, mock_profile(), 'spread', api_key='test-only',
                                                  asset_host='evidence.example', client=client, now=lambda: stamp(AT))
    assert values == page_values() and at == stamp(AT)
    assert image == PNG


def test_post_only_confirmation_keeps_unknown_fill_and_checks_current_spread():
    decision, offer = fixture()
    at = stamp(AT) + timedelta(seconds=1)
    decision.update(variant='post_only', resting_intent=dict(limit_price='.469', quote_expires_at=START))
    offer['book']['selected_best_bid_probability'] = '.46'
    preview = audit.simulate_submission(decision, offer, at=at)
    assert preview['status'] == 'resting_intent' and preview['fill_state'] == 'unknown'
    offer['book']['selected_best_bid_probability'] = '.469'
    preview = audit.simulate_submission(decision, offer, at=at)
    assert preview['status'] == 'pass' and preview['reason'] == 'post_only_limit_outside_current_spread'


def test_sportsbook_contract_rejects_rematch_and_preserves_exact_capture_revision():
    decision, _ = fixture()
    with pytest.raises(ValueError, match='sportsbook_contract_unverified'):
        sportsbook.qualified_capture(decision, mock_profile(),
            page_values(kickoff_at=(stamp(START) + timedelta(days=7)).isoformat()),
            PNG, url=URL, captured_at=stamp(AT))
    result = sportsbook.qualified_capture(decision, mock_profile(), page_values(),
                                         PNG, url=URL, captured_at=stamp(AT))
    assert len(result['capture_revision']) == 64
