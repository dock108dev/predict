"""Read-only interval scope and incident attribution over one Markets snapshot."""
from collections import defaultdict
from datetime import date, timezone
from fractions import Fraction as F
import re

from app.collection.native_trading_identity import SPORT
from app.comparison import main_risk
from app.storage.store import hashed, stamp
from .workspace import SelectionError

NUMERIC = ('min_ev','min_odds','max_odds','max_minutes','min_quantity')
FILTERS = {'offer','incident','sport','league','family','role','book','rule_id','reason','since','until',
           *NUMERIC,'checked','sort','venue','search','outcome','gap','game'}


def validate(filters):
    try:
        for name, value in filters.items():
            if not 0 < len(value) <= 512:
                raise ValueError
            if name in NUMERIC and not re.fullmatch(r'[+-]?[0-9]{1,10}(?:\.[0-9]{1,10})?', value):
                raise ValueError
            if name in ('since','until') and date.fromisoformat(value).isoformat() != value:
                raise ValueError
        if (filters.get('checked') not in (None,'both','missing','conclusive')
                or filters.get('sort') not in (None,'oldest','ev','newest')
                or filters.get('until','9999') < filters.get('since','')):
            raise ValueError
    except ValueError:
        raise SelectionError('Check dates, numeric filters and sort order.') from None


def _matches(r, filters):
    for name in ('offer','sport','league','family','role','book','rule_id'):
        if name in filters:
            value = SPORT.get(r.get('league')) if name=='sport' else r.get('offer_id' if name=='offer' else name)
            if value is None or filters[name].casefold() != str(value).casefold():
                return False
    if 'incident' in filters and filters['incident'] not in r.get('incident_ids', ()):
        return False
    if 'since' in filters or 'until' in filters or 'max_minutes' in filters:
        at = stamp(r['observed_at'])
        day = at.astimezone(timezone.utc).date().isoformat()
        if not filters.get('since','') <= day <= filters.get('until','9999'):
            return False
        if 'max_minutes' in filters and (stamp(r['kickoff'])-at).total_seconds() > F(filters['max_minutes'])*60:
            return False
    for name, key, factor in (('min_quantity','available',1),('min_ev','ev',100),
                              ('min_odds','odds',1),('max_odds','odds',1)):
        if name in filters:
            if r.get(key) is None:
                return False
            value, bound = F(r[key])*factor, F(filters[name])
            if (name == 'max_odds' and value > bound) or (name != 'max_odds' and value < bound):
                return False
    return True


def matches(item, changes, filters):
    if not filters:
        return True
    if filters.get('reason') and item['reason'] != filters['reason']:
        return False
    checked = filters.get('checked')
    if checked and not {'both':item['covered'], 'conclusive':item['verified'], 'missing':not item['covered']}[checked]:
        return False
    return any(_matches(r, filters) for r in changes)


# These are affirmative observations or deliberate controls, never provider faults.
ECONOMIC = {main_risk.LIQUIDITY_REASON,'confirmed','price_moved','insufficient_depth','edge_below_threshold','effective_odds_out_of_range',
            'insufficient_displayed_size','depth_changed','price_changed','edge_lost','insufficient_liquidity'}
INTENTIONAL = {'owner_stop','stopped','source_paused','pre_pause_receipt','release_drain',
               'source_hold','held','already_filled','rule_changed','superseded','revision_superseded'}
ADMISSION = {'comparison_incomplete','sgo_purchase_headroom','storage_pressure','evidence_too_large','verification_capacity','ordinary_collection_due','provider_budget','provider_budget_unavailable',
             'delivery_gap','local_cooldown','storage_capacity','decision_capacity','occurrence_changed',
             'reference_interrupted','stream_interrupted','local_contradiction','local_unknown'}


def _action(stage, cause):
    if 'budget' in cause or 'capacity' in cause or 'cooldown' in cause:
        return 'Inspect reserves, outstanding work and cooldowns. Keep ordinary collection protected.'
    if stage == 'admission':
        return 'Check delivery progress, storage and source health before allowing new work.'
    if stage == 'sportsbook':
        return 'Inspect the event mapping, exact pair and sportsbook response time.'
    if stage == 'grading':
        return 'Check the recorded game result and correction history.'
    return 'Compare the request, response and save clocks with the source status and evidence expiry.'


def incidents(changes, window=None):
    """A success is specific to the same stage, source, league and market.

    A response cannot prove that both legs were usable at the combined save.
    Count affected intervals even when a failed page served many members.
    """
    groups = defaultdict(list)
    successes = defaultdict(list)
    eligible = defaultdict(set)

    for r in changes:
        def record(stage, source, clock, cause=None, success=False, requests=(), checked_book=None):
            broad = (stage,source,r.get('league'),r['family'])
            # A result or missing exact pair needs a narrower recovery
            # witness than a transport outage affecting a whole feed.
            book = checked_book if stage=='sportsbook' and success else r.get('book')
            exact = (r['game'], r.get('line'), r.get('side'), book)
            specific = r['game'] if stage == 'grading' else exact
            narrow = stage=='grading' or 'pair' in (cause or '') or (cause or '').startswith(
                ('reference_', 'classification_', 'main_anchor_', 'occurrence_'))
            scope = (*broad, specific if narrow else None)
            for detail in (specific, None):
                eligible[(*broad,detail)].add(r['opportunity_id'])
            if not clock:
                return
            at = stamp(clock)
            if success:
                for detail in (specific, None):
                    successes[(*broad,detail)].append(at)
            elif cause and cause not in ECONOMIC | INTENTIONAL:
                key = (*scope, cause)
                groups[key].append((at,r,requests))
                r.setdefault('incident_ids',[]).append(hashed(key))

        venue = r['venue']
        status = r['status']
        blockers = r.get('admission_faults') or {}
        for cause, clock in blockers.items():
            if cause in ADMISSION:
                record('admission',venue,clock,cause)
        if r['attempts'] or status in ADMISSION and status not in blockers:
            record('admission',venue,r['attempts'][0].get('committed_at') if r['attempts'] else r['observed_at'],
                   status if status in ADMISSION else None, bool(r['attempts']))
        for m in r['attempts']:
            if m['outcome'] in ('pending','stopped') or m.get('reason') in INTENTIONAL:
                continue
            saved = m.get('persisted_at')
            sports = m.get('sportsbook_status')
            exchange = m.get('exchange_disposition')
            problem = m.get('verification_cause') or m.get('exchange_reason')
            if exchange or problem:
                reqs = [q.get('receipt_id') for q in m.get('verification_requests') or ()
                        if q.get('requested_at') and q.get('status') != 200]
                record('exchange',venue,m.get('exchange_persisted_at') or saved, problem,
                       exchange in ECONOMIC and m.get('exchange_timely') is True,reqs)
            if sports or m.get('sportsbook_reason'):
                record('sportsbook','sportsgameodds',m.get('sportsbook_persisted_at') or saved,
                       m.get('sportsbook_reason') or sports, sports=='confirmed' and m.get('sportsbook_timely') is True,
                       [m.get('sportsbook_request_id')] if m.get('sportsbook_requested_at') else (),
                       checked_book=m.get('checked_reference_book'))
            if m['conclusive'] or not (problem or m.get('sportsbook_reason')) or m.get('reason') == 'stale':
                record('combined',venue,saved,m.get('reason') or m['explanation'],m['conclusive'])
            if m['selected'] and m['paper_status'] in ('filled','unfilled','abstained'):
                record('execution',venue,m.get('paper_finished_at'),m.get('execution_cause') or
                       m.get('execution_reason') or m.get('paper_reason'),m['paper_status']=='filled',
                       [q.get('receipt_id') for q in m.get('execution_requests') or ()
                        if q.get('requested_at') and q.get('status') != 200])
            for grade in m.get('grades', ()):
                state = grade['grade'].get('state')
                if state in ('unresolved','win','loss','push','void'):
                    record('grading',venue,grade['recorded_at'],'result_unresolved',state!='unresolved')
    result = []
    for key, failures in groups.items():
        stage,source,league,family,specific,cause = key
        times = sorted(t for t,_,_ in failures)
        first,last = times[0],times[-1]
        success = max(successes[key[:-1]],default=None)
        state = ('unknown' if cause=='unknown' else 'recovered' if success and success>last else
                 'recurring' if success and first<success<last else 'ongoing' if last>first else 'new')
        requests = {q for _,_,ids in failures for q in ids}
        prior = recent = None
        if window:
            start, end = map(stamp, window)
            middle = start + (end-start)/2
            prior = len({r['opportunity_id'] for t,r,_ in failures if start <= t < middle})
            recent = len({r['opportunity_id'] for t,r,_ in failures if middle <= t <= end})
        result.append(dict(id=hashed(key), cause=cause, source=source, stage=stage,
            scope=' · '.join(filter(None,(league,family, 'Exact line' if isinstance(specific,tuple) else 'Game' if specific else None))), first_at=first.isoformat(),last_at=last.isoformat(),
            success_at=success.isoformat() if success else None, state=state, duration_seconds=(last-first).total_seconds(),
            intervals=len({r['opportunity_id'] for _,r,_ in failures}), games=len({r['game'] for _,r,_ in failures}),
            requests=None if None in requests else len(requests), eligible=len(eligible[key[:-1]]),
            prior=prior, recent=recent, action=_action(stage,cause)))
    return sorted(result,key=lambda i:i['last_at'],reverse=True)
