from hashlib import sha256
from unittest.mock import MagicMock

import pytest

from app.research import paper_audit_storage as storage
from app.storage.store import encoded


def decision(size=24000):
    return dict(version='novig-price-audit-2',variant='win_25',
                market=dict(event_id='native-xavier',native_start_at='2026-12-20T01:00:00+00:00'),
                source_book=dict(sequence=17796,native_orders=[dict(id='maker-b',quantity='31'),
                    dict(id='maker-a',quantity='17')], detail='é🏀'*size),
                reference=dict(prices=[dict(input_id='second',input_revision='r2'),
                                      dict(input_id='first',input_revision='r1')]),
                modeled_net_ev='337/10000',approved_limit_price='25/91',modeled_fee_usd='1/100',
                quote_expires_at='2026-12-20T00:50:05+00:00')


def rows(parts):
    return [dict(part=index,sha256=sha256(body).hexdigest(),body=body) for index,body in enumerate(parts)]


def test_large_exact_canonical_replay_preserves_order_economics_unicode_and_version():
    original = decision()
    manifest, parts = storage.prepare(original)
    assert len(parts)>2 and all(len(body)<=8192 for body in parts)
    assert len(encoded(manifest))<=storage.INLINE_BYTES
    assert manifest['version'] == original['version']
    assert manifest['market'] == original['market']
    assert manifest['variant'] == 'win_25'
    assert encoded(storage.restore(manifest,rows(parts))) == encoded(original)
    assert original['source_book']['native_orders'][0]['id'] == 'maker-b'


@pytest.mark.parametrize('fault',['missing','reverse','duplicate_index','tamper','oversized','digest','identity','version'])
def test_missing_reordered_corrupt_or_unrecognized_evidence_fails_closed(fault):
    manifest, parts = storage.prepare(decision())
    evidence = rows(parts)
    if fault == 'missing':
        evidence.pop()
    elif fault == 'reverse':
        evidence.reverse()
    elif fault == 'duplicate_index':
        evidence[1]['part'] = 0
    elif fault == 'tamper':
        evidence[0]['body'] = b'x'+evidence[0]['body'][1:]
    elif fault == 'oversized':
        evidence[0]['body'] += b'x'
    elif fault == 'digest':
        manifest['audit_storage']['sha256'] = '0'*64
    elif fault == 'identity':
        manifest['market']['event_id'] = 'wrong-event'
    else:
        manifest['audit_storage']['version'] = 'future-unrecognized'
    with pytest.raises(ValueError):
        storage.restore(manifest,evidence)


def test_inline_legacy_and_near_inline_limit_remain_exact_without_evidence_queries():
    for original in (decision(0), dict(value=['',{},[]]*800)):
        manifest,parts = storage.prepare(original)
        assert not parts and manifest is original
        assert storage.restore(manifest,()) is original
        db = MagicMock()
        row = dict(payload=manifest)
        assert storage.hydrate(db,row) is row
        db.execute.assert_not_called()


def test_total_evidence_and_manifest_capacity_are_bounded():
    with pytest.raises(storage.AuditCapacityExceeded):
        storage.prepare(decision(storage.MAX_BYTES))
    original = decision()
    original['market']['oversized_identity'] = 'x'*(storage.INLINE_BYTES+1)
    with pytest.raises(storage.AuditCapacityExceeded):
        storage.prepare(original)


def test_hydration_uses_only_exact_ticket_evidence_and_propagates_storage_faults():
    original = decision()
    manifest,parts = storage.prepare(original)
    db = MagicMock()
    db.execute.return_value.fetchall.return_value = rows(parts)
    row = dict(campaign_id='campaign',ticket_id='ticket',payload=manifest,other='preserved')
    restored = storage.hydrate(db,row)
    assert restored['payload'] == original and restored['other']=='preserved'
    assert db.execute.call_args.args[1] == ('campaign','ticket')
    db.execute.return_value.fetchall.return_value = []
    with pytest.raises(ValueError):
        storage.hydrate(db,row)
