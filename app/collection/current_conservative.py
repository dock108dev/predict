"""Exact, durable authority for conservative same-account recovery.

Balance evidence never becomes a missing request's charge evidence. Legacy
ledgers have no coverage. All helpers are inert and share the quota transaction.
"""
from hashlib import sha256
from app.dashboard.current_contract import packed, stamp

POLICY = 'predict-conservative-recovery-1'
AUTHORITY = 'owner-approved-conservative-accounting-20261013'
CAP = 64

def digest(value):
    return sha256(packed(value)).hexdigest()


def validate_audits(v):
    audits = v.get('conservative_recoveries', [])
    if not isinstance(audits, list) or len(audits) > CAP:
        raise ValueError('recovery audit capacity')
    seen = set()
    for a in audits:
        if (a['schema'] != POLICY or a['authority'] != AUTHORITY
                or a['id'] in seen or not isinstance(a['id'], str)
                or len(packed(a)) > 128 * 1024 or not 1 <= len(a['covered']) <= 32
                or a['record_sha256'] != digest({k: x for k, x in a.items() if k != 'record_sha256'})):
            raise ValueError('recovery audit integrity')
        seen.add(a['id'])
        stamp(a['at']); stamp(a['balance']['at'])
        if a['balance']['used'] + a['balance']['remaining'] != a['ceiling']:
            raise ValueError('recovery balance integrity')
        for aid, row in a['covered'].items():
            if row['sha256'] != digest(row['original']) or row['original']['id'] != aid:
                raise ValueError('covered identity integrity')


def applicable(v, audit):
    return (audit['account_id'] == v.get('account_id') and audit['window'] == v['window']
            and audit['ceiling'] == v['ceiling']
            and audit['account_history_sha256'] == digest(v.get('account_transitions', [])))


def covering(v, attempt, *, exact=True):
    for audit in reversed(v.get('conservative_recoveries', [])):
        row = audit['covered'].get(attempt['id'])
        if row and applicable(v, audit):
            if exact and row['sha256'] != digest(attempt):
                continue
            if not exact and any(attempt.get(k) != row['original'].get(k) for k in
                    ('id', 'runtime_id', 'candidate_digest', 'request', 'cost', 'baseline', 'window_id', 'at', 'dispatch_at', 'consumed')):
                continue
            return audit
    return None


def pending_reason(v, *, own_reservation=None):
    """Only dispatch's own reservation is exempt; never another active request."""
    for a in v['attempts'].values():
        if a['state'] not in ('reserved', 'uncertain') or a['id'] == own_reservation:
            continue
        if a['state'] == 'uncertain' and covering(v, a):
            continue
        return 'ambiguous_dispatch_unresolved'
    return None


def exposure(v):
    return sum(a['cost'] if a['state'] in ('reserved', 'uncertain') else a.get('budget_exposure', 0)
               for a in v['attempts'].values())
