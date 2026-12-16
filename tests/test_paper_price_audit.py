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


@pytest.mark.parametrize('minutes', [-16, -15, 5, 15, 16])
def test_kickoff_tolerance_requires_the_same_market_and_pregame_observations(minutes):
    decision, _ = fixture()
    reference = stamp(START)
    observed_at = reference - timedelta(minutes=20)
    decision['observed_at'] = observed_at.isoformat()
    at = observed_at + timedelta(seconds=18)
    capture = sportsbook.qualified_capture(decision, mock_profile(), page_values(),
                                           PNG, url=URL, captured_at=at)
    capture['kickoff_at'] = (reference + timedelta(minutes=minutes)).isoformat()
    result = audit.compare_sportsbook(decision, capture, tolerance_seconds=30)
    assert result['schedule_offset_seconds'] == 60 * minutes
    assert result['schedule_tolerance_seconds'] == 900
    assert result['pairing_seconds'] == 18
    if abs(minutes) <= 15:
        assert result['status'] == 'paired' and 'modeled_net_ev' in result
    else:
        assert result['reason'] == 'sportsbook_schedule_mismatch' and 'modeled_net_ev' not in result

    wrong_event = dict(capture, event_id='different-occurrence')
    assert audit.compare_sportsbook(decision, wrong_event, tolerance_seconds=30)['reason'] == 'sportsbook_contract_unverified'


def test_capture_at_the_earlier_sportsbook_kickoff_cannot_reprice_the_reference():
    decision, _ = fixture()
    earlier = stamp(AT) + timedelta(seconds=15)
    capture = sportsbook.qualified_capture(decision, mock_profile(),
        page_values(kickoff_at=earlier.isoformat()), PNG, url=URL, captured_at=earlier)
    result = audit.compare_sportsbook(decision, capture, tolerance_seconds=30)
    assert result['pairing_seconds'] == 15 and result['pairing_status'] == 'late'
    assert result['reason'] == 'sportsbook_capture_late' and 'modeled_net_ev' not in result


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


def _fan_duel_event(url, kickoff, buttons):
    event = json.dumps({
        '@type': 'SportsEvent', 'url': url, 'startDate': kickoff,
        'homeTeam': {'name': 'Nevada'}, 'awayTeam': {'name': 'Sam Houston'},
    })
    return f'<script type="application/ld+json">{event}</script>' + ''.join(buttons)


def _button(label):
    return f'<div role="button" aria-label="{label}"></div>'


def test_public_firecrawl_retains_rendered_prices_and_screenshot_without_credentials():
    decision, _ = fixture()
    url = 'https://sportsbook.fanduel.com/basketball/-/36439001'
    decision['reference'].update(book='fanduel', url=url)
    page = _fan_duel_event(url, START, [
        _button('Spread, Sam Houston, 14.5, -102 Odds'),
        _button('Spread, Nevada, -14.5, -120 Odds'),
        _button('Alternate Spread 1, Nevada, -12.5, -145 Odds'),
    ])
    seen = []

    def respond(request):
        assert 'Authorization' not in request.headers
        seen.append(request.method)
        if request.method == 'POST':
            body = json.loads(request.content)
            assert body['maxAge'] == 0 and body['storeInCache'] is False
            assert body['formats'] == ['rawHtml', {'type': 'screenshot'}]
            return httpx.Response(200, json={'data': {'rawHtml': page,
                'metadata': {'statusCode': 200, 'url': url},
                'screenshot': 'https://storage.googleapis.com/fixture/a.png'}})
        assert request.url.host == 'storage.googleapis.com'
        return httpx.Response(200, content=PNG)

    at = stamp(AT) + timedelta(seconds=3)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        capture, image = sportsbook._public_firecrawl(decision, client=client, now=lambda: at)
    assert seen == ['POST', 'GET']
    assert image == PNG and capture['access'] == 'public'
    assert {p['side']: p['price_american'] for p in capture['prices']} == {'away': '-102', 'home': '-120'}
    paired = audit.compare_sportsbook(decision, capture, tolerance_seconds=30)
    assert paired['status'] == 'paired' and paired['pairing_seconds'] == 3
    moved = dict(capture, kickoff_at=(stamp(START) + timedelta(minutes=8)).isoformat())
    paired_with_difference = audit.compare_sportsbook(decision, moved, tolerance_seconds=30)
    assert paired_with_difference['status'] == 'paired'
    assert paired_with_difference['schedule_offset_seconds'] == 480
    assert paired_with_difference['screenshot_sha256'] == capture['screenshot_sha256']
    assert paired_with_difference['modeled_net_ev'] == paired['modeled_net_ev']


def test_public_event_rejects_wrong_occurrence_and_ambiguous_main_selection():
    from app.research.sportsbook_event_page import extract

    decision, _ = fixture()
    url = 'https://sportsbook.fanduel.com/basketball/-/36439001'
    decision['reference'].update(book='fanduel', url=url)
    away = _button('Spread, Sam Houston, 14.5, -102 Odds')
    home = _button('Spread, Nevada, -14.5, -120 Odds')
    with pytest.raises(ValueError, match='sportsbook_contract_unverified'):
        extract(decision, url, _fan_duel_event(url + '2', START, [away, home]))
    with pytest.raises(ValueError, match='sportsbook_pair_unverified'):
        extract(decision, url, _fan_duel_event(url, START, [away, home, home]))


def test_draftkings_canonical_redirect_and_main_board_ignore_player_markets():
    from app.research.sportsbook_event_page import extract

    decision, _ = fixture()
    decision.update(home='Boston Bruins', away='Florida Panthers', league='NHL')
    decision['reference']['url'] = 'https://sportsbook.draftkings.com/event/123456'
    canonical = 'https://sportsbook.draftkings.com/event/fla-panthers-%40-bos-bruins/123456'
    state = {'pageData': {'123456': {'data': {'eventStatus': 'NOT_STARTED',
        'startEventDate': START, 'participants': [
            {'name': 'BOS Bruins', 'venueRole': 'Home', 'metadata': {'shortName': 'BOS'}},
            {'name': 'FLA Panthers', 'venueRole': 'Away', 'metadata': {'shortName': 'FLA'}},
        ]}}}}
    html = f'<script>window.__INITIAL_STATE__ = {json.dumps(state)};</script>'
    html += '<div class="cb-static-parlay__wrapper">'
    html += ''.join(f'<div data-testid="market-label">{name}</div>' for name in ('Puck Line', 'Total', 'Moneyline'))
    html += '<div data-testid="label-parlay">FLA Panthers</div><div data-testid="label-parlay">BOS Bruins</div>'
    for i, (line, price) in enumerate([('-1.5', '+205'), ('6.5', '-105'), (None, '-120'),
                                       ('+1.5', '-250'), ('6.5', '-115'), (None, '+100')]):
        html += (f'<button data-testid="component-builder-market-button-123456-{i}">'
                 f'<span data-testid="button-odds-market-board">{price}</span>')
        if line:
            html += f'<span data-testid="button-points-market-board">{line}</span>'
        html += '</button>'
    html += '</div><div data-testid="market-label">Player Shots</div>'
    kickoff, _, pairs = extract(decision, canonical, html)
    assert stamp(kickoff) == stamp(START)
    assert pairs == [dict(side='away', line='-1.5', price_american='+205'),
                     dict(side='home', line='+1.5', price_american='-250')]
    with pytest.raises(ValueError, match='sportsbook_contract_unverified'):
        extract(decision, canonical.replace('123456', '123457'), html)
    decision.update(home='East Tennessee St', away='Northern Kentucky', league='NCAAB')
    college = html.replace('BOS Bruins', 'ETSU').replace('FLA Panthers', 'Northern Kentucky')
    assert extract(decision, canonical, college)[2] == pairs
    with pytest.raises(ValueError, match='sportsbook_contract_unverified'):
        extract(dict(decision, home='Eastern Kentucky'), canonical, college)


def test_caesars_canonical_event_keeps_same_sport_and_uuid():
    from app.research.sportsbook_event_page import extract, public_event_request

    decision, _ = fixture()
    event_id = 'bea8acbd-dd19-4bb4-82b8-7e66324b6af8'
    decision['reference'].update(book='caesars',
        url=f'https://sportsbook.caesars.com/us/nj/bet/americanfootball/{event_id}/sam-houston-at-nevada')
    rendered = f'https://sportsbook.caesars.com/sport/americanfootball/event/{event_id}'
    assert public_event_request('caesars', decision['reference']['url']) == {'url': rendered, 'waitFor': 1500}
    html = _fan_duel_event(rendered, START, [
        _button('Sam Houston, Spread, odds at -112 with a +14.5 line'),
        _button('Nevada, Spread, odds at -109 with a -14.5 line'),
    ])
    _, _, pairs = extract(decision, rendered, html)
    assert [p['line'] for p in pairs] == ['+14.5', '-14.5']
    with pytest.raises(ValueError, match='sportsbook_page_identity_ambiguous'):
        extract(decision, rendered.replace('americanfootball', 'basketball'), html)
