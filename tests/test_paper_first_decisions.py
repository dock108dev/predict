"""Retained native checkpoint candidates preserve evidence and expiry semantics."""

from datetime import timedelta

from app.research import paper_depth, paper_native
from app.storage.store import stamp
from tests.test_paper_native import decision


def test_reference_expiry_can_close_a_still_valid_venue_quote():
    shadow, entry, checkpoint, policy = decision()
    candidate, = shadow['official_shadow']['candidates'].values()
    expiry = stamp(candidate['book']['valid_until']) - timedelta(seconds=1)
    candidate['reference_valid_until'] = expiry.isoformat()
    [ticket], _, _ = paper_depth.live_candidates(shadow, entry, checkpoint, policy)
    assert ticket['quote_expires_at'] == expiry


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
    assert tickets == []
    assert exclusions == audit
    assert reason is None
