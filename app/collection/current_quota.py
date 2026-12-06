"""Read and verify the retired Odds API accounting ledger without credentials."""
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import re

from app.dashboard.current_contract import stamp
from .current_policy import ROOT
from .current_aggregate_policy import POLICY
from .current_conservative import covering, digest, exposure, pending_reason, validate_audits

SCHEMA = 'predict-shared-odds-quota-1'
DIRECTORY = ROOT / '.local/predict-odds'
WINDOW_PATH = ROOT / '.local/predict-odds-window.json'
# The historical bootstrap ceiling is retained until an evidenced account transition.
CEILING, RESERVE = 500, POLICY.engineering_reserve
# Six maximum operating days at 153 requests/cycle * 56 cycles/day, plus
# protected pre-existing attempts. Capacity is local, never spending authority.
ATTEMPT_CAP=65536
LEDGER_BYTE_CAP=128*1024*1024


def packed(value):
    """Same canonical bytes as the contract encoder, without its two-pass copy.

    Ledgers are admitted by a separate byte bound; no HTTP staging allocation or
    repeated per-field encoding is needed for an atomic accounting file.
    """
    return json.dumps(value,sort_keys=True,separators=(',', ':'),
                      ensure_ascii=False,allow_nan=False).encode()


class QuotaStop(ValueError):
    pass


def now():
    return datetime.now(timezone.utc).isoformat()


def window(value):
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {'id', 'starts_at', 'ends_at', 'evidence', 'evidence_sha256'}:
        raise QuotaStop('reset_window_evidence_invalid')
    if not all(isinstance(value[k], str) and 0 < len(value[k]) <= 2048 for k in value):
        raise QuotaStop('reset_window_evidence_invalid')
    if not re.fullmatch('[a-f0-9]{64}', value['evidence_sha256']):
        raise QuotaStop('reset_window_evidence_invalid')
    duration = (stamp(value['ends_at']) - stamp(value['starts_at'])).total_seconds()
    if not 27*86400 <= duration <= 32*86400:
        raise QuotaStop('reset_window_evidence_invalid')
    return deepcopy(value)


def headers(items, ceiling=CEILING):
    if not isinstance(items,(list,tuple)) or any(not isinstance(row,(list,tuple)) or len(row)!=2 or not isinstance(row[0],str) for row in items):
        raise QuotaStop('quota_missing_duplicate_or_malformed')
    result = {}
    for key in ('x-requests-used', 'x-requests-remaining', 'x-requests-last'):
        found = [v for k, v in items if k.lower() == key]
        if len(found) != 1 or not isinstance(found[0], str) or not re.fullmatch(r'[0-9]{1,12}', found[0]):
            raise QuotaStop('quota_missing_duplicate_or_malformed')
        result[key] = int(found[0])
    used, remaining, last = (result[k] for k in ('x-requests-used', 'x-requests-remaining', 'x-requests-last'))
    if used + remaining != ceiling or last > used:
        raise QuotaStop('quota_ceiling_or_headers_contradictory')
    return dict(used=used, remaining=remaining, last=last)


class RetainedQuotaLedger:
    def __init__(self, directory=DIRECTORY, *, clock=now):
        self.directory = Path(directory)
        self.clock = clock
        self.failed = None

    def eligibility(self, value, _at, *, own_reservation=None):
        # A retained hold still needs its original accounting disposition in Settings.
        return pending_reason(value, own_reservation=own_reservation) or 'provider_retired'

    def _read(self):
        path = self.directory/'quota.json'
        if not path.exists():
            if (self.directory/'initialized').exists():raise QuotaStop('quota_ledger_missing')
            return dict(schema=SCHEMA, ceiling=CEILING, engineering_reserve=RESERVE,
                window=None, windows=[], observation=None, attempts={}, next_due_at=None,
                rotation=0, bootstrap_due_at=None, last_clock=None, clock_anchor=None, pause=None,
                clock_recoveries=[], accounting_epoch=None)
        if path.is_symlink() or path.stat().st_size > LEDGER_BYTE_CAP:
            raise QuotaStop('quota_ledger_corrupt_or_oversize')
        try:
            envelope = json.loads(path.read_text())
            if set(envelope)!={'value','sha256'} or sha256(packed(envelope['value'])).hexdigest()!=envelope['sha256']:raise ValueError()
            value=envelope['value']
            required = {'schema','ceiling','engineering_reserve','window','windows','observation','attempts','next_due_at','rotation','bootstrap_due_at','last_clock','clock_anchor','pause'}
            optional={'clock_recoveries','accounting_epoch','account_transitions','account_id','cycle','sports_inventory','manual_cycle','conservative_recoveries','recovery_probes','admission_repairs'}
            if required-set(value) or set(value)-required-optional or value['schema'] != SCHEMA or value['ceiling'] not in (CEILING,POLICY.monthly_ceiling) or value['engineering_reserve'] != RESERVE:
                raise ValueError()
            value.setdefault('clock_recoveries',[])
            value.setdefault('accounting_epoch',None)
            if not isinstance(value['clock_recoveries'],list) or len(value['clock_recoveries'])>12:
                raise ValueError()
            epoch=value['accounting_epoch']
            if epoch is not None and (not isinstance(epoch,dict) or epoch.get('state') not in ('awaiting_bootstrap','current') or epoch.get('id') not in [r['id'] for r in value['clock_recoveries']]):
                raise ValueError()
            validate_audits(value)
            repairs=value.get('admission_repairs',[])
            if not isinstance(repairs,list) or len(repairs)>12:raise ValueError()
            for repair in repairs:
                if repair.get('sha256')!=digest({k:x for k,x in repair.items() if k!='sha256'}):raise ValueError()
            probes=value.get('recovery_probes',[])
            if not isinstance(probes,list) or len(probes)>64 or any(p.get('state') not in ('observing','activated','failed') for p in probes):raise ValueError()
            window(value['window'])
            if not isinstance(value['attempts'], dict) or len(value['attempts']) > ATTEMPT_CAP or not isinstance(value['windows'], list) or len(value['windows']) > 12:
                raise ValueError()
            for aid, a in value['attempts'].items():
                if type(a.get('budget_exposure',0)) is not int or not 0<=a.get('budget_exposure',0)<=a['cost']:raise ValueError()
                if aid != a['id'] or a['state'] not in ('reserved','uncertain','confirmed','not_dispatched') or type(a['cost']) is not int or not 0 <= a['cost'] <= 30 or a['consumed'] is not True:
                    raise ValueError()
            if type(value['rotation']) is not int or value['rotation'] < 0:
                raise ValueError()
            for k in ('next_due_at','bootstrap_due_at','last_clock'):
                stamp(value[k], True)
            anchor=value['clock_anchor']
            if anchor is not None:
                stamp(anchor['at'])
                if type(anchor['monotonic']) not in (int,float) or not math.isfinite(anchor['monotonic']) or anchor['monotonic']<0:raise ValueError()
                if anchor.get('boot') is not None:
                    boot=anchor['boot'];stamp(boot['started_at'])
                    if not isinstance(boot['id'],str) or not boot['id'] or type(boot['uptime']) not in (int,float) or not math.isfinite(boot['uptime']) or boot['uptime']<0:raise ValueError()
            o=value['observation']
            if o is not None:
                if any(type(o[k]) is not int or o[k]<0 for k in ('used','remaining','last')) or o['used']+o['remaining'] != value['ceiling']:
                    raise ValueError()
                stamp(o['at'])
            return value
        except (ValueError, KeyError, TypeError, AttributeError):
            raise QuotaStop('quota_ledger_corrupt_or_oversize') from None

    def snapshot(self):
        from .quota_status import read, encoded_size
        try:
            v=read(self)
        except (OSError, QuotaStop):
            return dict(schema=SCHEMA,used=None,remaining=None,reserved=None,available=None,reset=None,next_due_at=None,observation=None,
                unresolved_attempts=None,engineering_reserve=RESERVE,ceiling=CEILING,ledger_byte_ceiling=LEDGER_BYTE_CAP,attempt_ceiling=ATTEMPT_CAP,pause='quota_ledger_unavailable')
        unresolved=[a for a in v['attempts'].values() if a['state'] in ('reserved','uncertain')]
        pending=[a for a in unresolved if not (a['state']=='uncertain' and covering(v,a))]
        # Read authority is independent of permission to dispatch again. This
        # witness is useful only when the live owner attests the same task.
        progress=None
        if len(pending)==1:
            a=pending[0]
            if not self.eligibility(v,self.clock(),own_reservation=a['id']):
                progress={k:a.get(k) for k in ('id','runtime_id','candidate_digest','state','at','dispatch_at')}
        incident=None
        if pending and len(unresolved)<=32:
            covered={a['id']:digest(a) for a in unresolved}
            incident=dict(recovery_id='incident-'+digest(covered)[:32],covered_attempts=covered,
                preserved_credits=sum(a['cost'] for a in unresolved),
                attempts=[dict(id=a['id'],at=a.get('dispatch_at'),cost=a['cost'],
                    status=(a.get('response_receipt') or {}).get('status'),
                    reason=a.get('quota_failure') or a.get('interruption'),runtime_id=a['runtime_id']) for a in pending])
        reserved=exposure(v)
        o=v['observation']
        return dict(schema=SCHEMA,used=None if o is None else o['used'],remaining=None if o is None else o['remaining'],
            reserved=reserved,available=None if o is None else max(0,o['remaining']-reserved-RESERVE),
            reset=v['window'],next_due_at=v['next_due_at'],rotation=v['rotation'],
            bootstrap_due_at=v['bootstrap_due_at'],observation=deepcopy(o),pause=self.failed or v['pause'],
            held_uncertain_credits=sum(a['cost'] for a in unresolved if a['state']=='uncertain'),
            covered_uncertain_attempts=sum(bool(covering(v,a)) for a in unresolved),
            blocking_reason=self.eligibility(v,self.clock()),
            publication_pending=progress,
            recovery_incident=incident,
            recovery_authority=deepcopy(v.get('conservative_recoveries',[])),
            independent_balance=deepcopy(v.get('conservative_recoveries',[])[-1]['balance']) if v.get('conservative_recoveries') else None,
            recovery_probes=deepcopy(v.get('recovery_probes',[])),
            local_repairs=deepcopy(v.get('admission_repairs',[])),
            attempts=len(v['attempts']),unresolved_attempts=len(unresolved),engineering_reserve=RESERVE,ceiling=v['ceiling'],account_id=v.get('account_id'),account_transitions=deepcopy(v.get('account_transitions',[])),cycle=deepcopy(v.get('cycle')),sports_inventory=deepcopy(v.get('sports_inventory')),
            observation_age_seconds=None if o is None or stamp(self.clock())<stamp(o['at']) else (stamp(self.clock())-stamp(o['at'])).total_seconds(),
            observation_clock_skew=o is not None and stamp(self.clock())<stamp(o['at']),
            ledger_encoded_bytes=encoded_size(self,v),ledger_byte_ceiling=LEDGER_BYTE_CAP,attempt_ceiling=ATTEMPT_CAP,
            last_clock=v['last_clock'],clock_anchor=deepcopy(v['clock_anchor']),
            clock_recoveries=deepcopy(v['clock_recoveries']),accounting_epoch=deepcopy(v['accounting_epoch']))
