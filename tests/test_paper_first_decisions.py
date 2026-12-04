"""Live selection reuses cutoff pricing and applies the last usable quote clock."""

from datetime import timedelta

from app.research import paper, paper_depth, paper_native
from app.research.paper_first_decisions import _priced_outcome
from app.storage.store import stamp
from tests.test_paper_native import decision


def test_expired_main_does_not_hide_live_alternate_for_the_same_slot():
    main, _, _ = paper_depth.live_candidates(*decision())
    alternate, _, _ = paper_depth.live_candidates(*decision(family='moneyline', main=False))
    now = main[0]['quote_expires_at']
    alternate[0]['quote_expires_at'] = now + timedelta(seconds=1)
    inputs = main + alternate, {}, None, {}, paper.MAIN_FIRST_SIDE_AND_TOTAL

    state, reason, expires, payload = _priced_outcome(inputs, now)
    assert (state, reason, expires) == ('trade', 'qualified_paper_trade', alternate[0]['quote_expires_at'])
    assert [ticket['family'] for ticket in payload['tickets']] == ['moneyline']

    state, reason, expires, payload = _priced_outcome(inputs, alternate[0]['quote_expires_at'])
    assert (state, reason, expires) == ('pass', 'quote_expired', alternate[0]['quote_expires_at'])
    assert not payload.get('tickets')


def test_reference_expiry_can_close_a_still_valid_venue_quote():
    shadow, entry, checkpoint, policy = decision()
    candidate, = shadow['official_shadow']['candidates'].values()
    expiry = stamp(candidate['book']['valid_until']) - timedelta(seconds=1)
    candidate['reference_valid_until'] = expiry.isoformat()
    [ticket], _, _ = paper_depth.live_candidates(shadow, entry, checkpoint, policy)
    assert ticket['quote_expires_at'] == expiry


def test_completed_pass_and_missing_terms_keep_their_separate_outcomes():
    inputs = decision(probability='.26')
    passes, exclusions, control = paper_depth.live_candidates(*inputs)
    status = _priced_outcome((passes, exclusions, control, {}, paper.MAIN_FIRST_SIDE_AND_TOTAL), None)
    assert status[:2] == ('pass', 'ev_below_floor')
    identity, = inputs[0]['official_shadow']['candidates']
    assert status[2] == stamp(control['quote_expires_at'])
    assert status[3]['control']['contract_id'] == identity

    shadow, entry, checkpoint, policy = decision()
    candidate, = shadow['official_shadow']['candidates'].values()
    candidate['reference_reason'] = 'reference_exact_pair_unavailable'
    passes, exclusions, reason = paper_depth.live_candidates(shadow, entry, checkpoint, policy)
    status = _priced_outcome((passes, exclusions, reason, {}, paper.MAIN_FIRST_SIDE_AND_TOTAL), None)
    assert status[:2] == ('evidence_failure', 'reference_exact_pair_unavailable')


def test_verified_size_shortage_retains_one_control_when_venue_has_no_qualifiers():
    shadow, entry, checkpoint, policy = decision(capacity=1000)
    original = shadow['official_shadow']
    candidates, audit = paper_native.retained_candidates(original, checkpoint['target_at'])
    assert len(candidates) == 1
    assert audit['venues']['novig']['control_exclusion_reason'] == 'partial_size'
    compact = dict(shadow, official_shadow=dict(original, candidates=candidates), retention_audit=audit)
    tickets, exclusions, control = paper_depth.live_candidates(compact, entry, checkpoint, policy)
    assert not tickets
    assert exclusions == {'partial_size': 1}
    identity, = candidates
    assert control == dict(contract_id=identity, exclusion='partial_size', reason='insufficient_displayed_size',
                           quote_expires_at=stamp(candidates[identity]['book']['valid_until']).isoformat())


def test_audit_only_screen_cannot_certify_a_pass():
    shadow, entry, checkpoint, policy = decision()
    audit = {'native_odds_outside_band': 25, 'partial_size': 2, 'fee_terms_unverified': 1}
    shadow.update(official_shadow=dict(candidates={}), retention_audit=dict(exclusions=audit))
    tickets, exclusions, reason = paper_depth.live_candidates(shadow, entry, checkpoint, policy)
    result = _priced_outcome((tickets, exclusions, reason, {}, paper.MAIN_FIRST_SIDE_AND_TOTAL), None)
    assert result[:2] == ('evidence_failure', 'fee_terms_unverified')
