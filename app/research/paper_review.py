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


def matches_revision(r, filters):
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


def matches_summary(item, filters):
    if not filters:
        return True
    if filters.get('reason') and item['reason'] != filters['reason']:
        return False
    checked = filters.get('checked')
    if checked and not {'both':item['covered'], 'conclusive':item['verified'], 'missing':not item['covered']}[checked]:
        return False
    return True


# These are affirmative observations or deliberate controls, never provider faults.
REJECTIONS = {main_risk.LIQUIDITY_REASON, main_risk.ODDS_REASON, 'price_moved', 'insufficient_depth',
              'edge_below_threshold', 'insufficient_displayed_size', 'depth_changed', 'price_changed',
              'edge_lost', 'insufficient_liquidity'}
INTENTIONAL = {'owner_stop','stopped','source_paused','pre_pause_receipt','release_drain',
               'source_hold','held','already_filled','rule_changed','superseded','revision_superseded'}
NON_FAULTS = REJECTIONS | INTENTIONAL | {'confirmed'}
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


def _response(status, requested, received):
    """An HTTP 200 proves reachability only. Require a real response clock."""
    if status == 200 and requested and received:
        try:
            at = stamp(received)
            if stamp(requested) <= at:
                return at
        except (TypeError, ValueError, AttributeError):
            pass
    return None


def _transport(requests):
    failed = []
    response = None
    for q in requests or ():
        if q.get('requested_at') and q.get('status') != 200:
            failed.append(q.get('receipt_id'))
        at = _response(q.get('status'), q.get('requested_at'), q.get('received_at'))
        if at and (response is None or at > response):
            response = at
    return failed, response


def incidents(changes, window=None):
    """A success is specific to the same stage, source, league and market.

    A response cannot prove that both legs were usable at the combined save.
    Count affected intervals even when a failed page served many members.
    """
    groups = defaultdict(list)
    successes = {}
    responses = {}
    rejections = {}
    eligible = defaultdict(set)

    for r in changes:
        def record(stage, source, clock, cause=None, success=False, requests=(), checked_book=None,
                   response=None, rejection=None):
            broad = (stage,source,r.get('league'),r['family'])
            # A result or missing exact pair needs a narrower recovery
            # witness than a transport outage affecting a whole feed.
            book = checked_book if stage=='sportsbook' and success else r.get('book')
            exact = (r['game'], r.get('line'), r.get('side'), book)
            specific = r['game'] if stage == 'grading' else exact
            narrow = stage=='grading' or 'pair' in (cause or '') or (cause or '').startswith(
                ('reference_', 'classification_', 'main_anchor_', 'occurrence_'))
            scope = (*broad, specific if narrow else None)
            at = stamp(clock) if clock else None
            for detail in (specific, None):
                cohort = (*broad, detail)
                eligible[cohort].add(r['opportunity_id'])
                if response and at and response <= at:
                    responses[cohort] = max(response, responses.get(cohort, response))
                if success and at:
                    successes[cohort] = max(at, successes.get(cohort, at))
                elif at and rejection in REJECTIONS:
                    entry = (at, rejection)
                    rejections[cohort] = max(entry, rejections.get(cohort, entry))
            if at and not success and cause and cause not in NON_FAULTS:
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
                reqs, response = _transport(m.get('verification_requests'))
                timely = m.get('exchange_timely') is True
                # A confirmed leg can still have a stale or expired save.
                usable = timely and exchange == 'confirmed' and problem in (None, 'confirmed')
                record('exchange', venue, m.get('exchange_persisted_at') or saved, problem,
                       usable, reqs, response=response,
                       rejection=exchange if timely and not m.get('verification_cause') else None)
            if sports or m.get('sportsbook_reason'):
                requested = m.get('sportsbook_requested_at')
                reason = m.get('sportsbook_reason')
                usable = sports == 'confirmed' and m.get('sportsbook_timely') is True and reason in (None, 'confirmed')
                record('sportsbook', 'sportsgameodds', m.get('sportsbook_persisted_at') or saved,
                       reason or sports, usable, [m.get('sportsbook_request_id')] if requested else (),
                       checked_book=m.get('checked_reference_book'),
                       response=_response(m.get('sportsbook_http_status'), requested, m.get('sportsbook_received_at')))
            if m['conclusive'] or not (problem or m.get('sportsbook_reason')) or m.get('reason') == 'stale':
                # A conclusive rejection counts for coverage, never for recovery.
                reason = m.get('reason') or m['explanation']
                record('combined', venue, saved, reason, m.get('qualified') is True,
                       rejection=reason if m['conclusive'] else None)
            if m['selected'] and m['paper_status'] in ('filled','unfilled','abstained'):
                reqs, response = _transport(m.get('execution_requests'))
                reason = m.get('execution_cause') or m.get('execution_reason') or m.get('paper_reason')
                record('execution', venue, m.get('paper_finished_at'), reason,
                       m['paper_status']=='filled', reqs, response=response,
                       rejection=reason if m['paper_status']=='unfilled' else None)
            for grade in m.get('grades', ()):
                state = grade['grade'].get('state')
                if state in ('unresolved','win','loss','push','void'):
                    record('grading',venue,grade['recorded_at'],'result_unresolved',state!='unresolved')
    result = []
    for key, failures in groups.items():
        stage,source,league,family,specific,cause = key
        times = sorted(t for t,_,_ in failures)
        first,last = times[0],times[-1]
        cohort = key[:-1]
        success = successes.get(cohort)
        if success and success <= first:
            success = None
        # Show partial evidence only since the latest failure. Earlier
        # qualifying success still matters to distinguish recurrence.
        response = responses.get(cohort)
        economic, reason = rejections.get(cohort, (None, None))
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
            response_at=response.isoformat() if response and response > last else None,
            economic_at=economic.isoformat() if economic and economic > last else None,
            economic_reason=reason if economic and economic > last else None,
            intervals=len({r['opportunity_id'] for _,r,_ in failures}), games=len({r['game'] for _,r,_ in failures}),
            requests=None if None in requests else len(requests), eligible=len(eligible[key[:-1]]),
            prior=prior, recent=recent, action=_action(stage,cause)))
    return sorted(result,key=lambda i:i['last_at'],reverse=True)
