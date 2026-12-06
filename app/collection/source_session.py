"""Read and validate source-session settings and retained evidence."""
import base64
from copy import deepcopy
from datetime import datetime, timezone
import re
from app.collection.odds_http import mock_endpoint
from app.reference.odds_bindings import period_binding, normalize_event
from app.reference.product import SPORT_KEYS, time
from app.reference.aggregate import bind

VERSION = 'unified-source-session-1'
ROLES = dict(kalshi='native_comparison', polymarket_us='native_comparison',
             novig='aggregate_comparison', prophetx='aggregate_comparison',
             pinnacle='reference', draftkings='reference', betmgm='reference')


def normalize_native_scopes(value):
    """Canonical scope validation shared by aggregate and metadata-only specs."""
    native_scopes=deepcopy(value)
    if not isinstance(native_scopes,dict) or not native_scopes or set(native_scopes)-{'kalshi','polymarket_us'}:
        raise ValueError('Explicit native source scopes required')
    from .source_bindings import required_cells
    allowed_cells={(c['sport'],c['period'],c['family'],c['category']) for c in required_cells()}
    for source,scopes_for_source in native_scopes.items():
        if scopes_for_source=='required-63-v1':
            scopes_for_source=[{k:v for k,v in c.items() if k!='cell_id'} for c in required_cells()]
            native_scopes[source]=scopes_for_source
        if not isinstance(scopes_for_source,list) or not 1<=len(scopes_for_source)<=63:
            raise ValueError('Choose one to 63 canonical native cells per source')
        native_seen=set()
        for cell in scopes_for_source:
            if not isinstance(cell,dict) or set(cell)!={'sport','period','family','category'}:
                raise ValueError('Complete canonical native cell required')
            sport,period,family,category=(cell[k] for k in ('sport','period','family','category'))
            if any(type(v) is not str for v in (sport,period,family)) or sport not in SPORT_KEYS:
                raise ValueError('Unknown canonical native cell')
            if category is not None and type(category) is not str:raise ValueError('Unknown canonical native cell')
            key=(sport,period,family,category)
            if key not in allowed_cells:raise ValueError('Unknown canonical native cell')
            if key in native_seen:raise ValueError('Duplicate canonical native cell')
            native_seen.add(key)
    return native_scopes


def validate(value):
    from .acquisition_policy import STARTUP, policy as http_policy, validate_static
    startup=isinstance(value,dict) and value.get('quota_startup')==STARTUP
    required={'version','roles','scopes','refresh_seconds','stale_seconds','event_limit','http'} | ({'quota_startup','native_discovery'} if startup else {'quota_observed_at'})
    if not isinstance(value, dict) or set(value)-{'native_selection','native_scopes','correspondence_policy','max_cycles','coverage_policy'} != required:
        raise ValueError('Complete versioned source settings required; authority fields prohibited')
    value=deepcopy(value)
    if 'coverage_policy' in value and value['coverage_policy'] not in ('v1-missing-pairs-1','v1-counterpart-completion-1'):raise ValueError('Unknown coverage policy')
    if value['version'] != VERSION or value['roles'] != ROLES:
        raise ValueError('Source roles must preserve native, aggregate comparison and reference boundaries')
    if 'correspondence_policy' in value and value['correspondence_policy']!='source-correspondence-1':
        raise ValueError('Unknown source correspondence policy')
    if 'max_cycles' in value and (type(value['max_cycles']) is not int or not 1 <= value['max_cycles'] <= 3):
        raise ValueError('Acquisition cycles must be one to three')
    for k,lo,hi in (('refresh_seconds',1,300),('stale_seconds',1,3600),('event_limit',1,12)):
        if type(value[k]) is not int or not lo <= value[k] <= hi:raise ValueError('Invalid '+k)
    scopes=value['scopes']
    if not isinstance(scopes,list) or not 1<=len(scopes)<=6:raise ValueError('Choose one to six sports')
    seen=set()
    for scope in scopes:
        if not isinstance(scope,dict) or set(scope)!= {'sport','markets','event_ids'}:raise ValueError('Invalid source scope')
        sport=scope['sport']
        if sport not in SPORT_KEYS or sport in seen:raise ValueError('Unknown or duplicate sport')
        seen.add(sport)
        markets=scope['markets']
        if not isinstance(markets,list) or not 1<=len(markets)<=12 or len(set(markets))!=len(markets):raise ValueError('Invalid markets')
        if any(m not in ('h2h','spreads','totals') and not period_binding(sport,m) for m in markets):
            raise ValueError('Market mapping unavailable; unsupported cells remain in coverage')
        ids=scope['event_ids']
        if not isinstance(ids,list) or len(ids)>value['event_limit'] or len(set(ids))!=len(ids) or any(not isinstance(x,str) or not re.fullmatch('[A-Za-z0-9_-]{1,160}',x) for x in ids):raise ValueError('Invalid event selection')
    native=value.get('native_selection',{})
    if not isinstance(native,dict) or set(native)-{'kalshi','polymarket_us'}:raise ValueError('Invalid native selection')
    for selection in native.values():
        if not isinstance(selection,dict) or set(selection)!={'event_ids','market_ids'}:raise ValueError('Explicit native event and market selection required')
        for ids in selection.values():
            if not isinstance(ids,list) or len(ids)>100 or any(not isinstance(x,str) or not re.fullmatch('[A-Za-z0-9_.:-]{1,160}',x) for x in ids):raise ValueError('Invalid native identity selection')
    if 'native_scopes' in value:
        value['native_scopes']=normalize_native_scopes(value['native_scopes'])
    policy=http_policy(value)
    if policy.reserve_per_request < max(len(s['markets']) for s in scopes):raise ValueError('Credit reservation must cover all requested markets')
    if startup:validate_static(value)
    else:time(value['quota_observed_at'])
    return deepcopy(value)


def configure(spec, settings, endpoints, *, prepare_approved=False):
    settings=validate(settings)
    if spec.get('mode')!='mock' and not prepare_approved:raise ValueError('Unified real-source activation unavailable: fresh explicit source approval required')
    if spec.get('mode')=='real':
        from .venue_access import ENDPOINTS
        if not spec.get('native_sources') or endpoints!={**ENDPOINTS,'aggregate':'https://api.the-odds-api.com'}:raise ValueError('Approved source endpoints and native configuration required')
    elif spec.get('mode')!='mock':raise ValueError('Unsupported source-session mode')
    if spec.get('two_source_qualification') or spec.get('supervised_profile'):raise ValueError('Consumed qualification policies cannot be extended')
    if spec.get('mode')=='mock':mock_endpoint(endpoints.get('aggregate',''))
    if not settings.get('quota_startup') and not 0 <= (datetime.now(timezone.utc)-time(settings['quota_observed_at'])).total_seconds() <= 60:
        raise ValueError('Fresh quota baseline required at explicit Start; saved settings are not quota authority')
    value=deepcopy(spec);value['source_session']=settings;value['reference_enabled']=False
    # New ordinary sessions use manual admission. Existing journals and sealed
    # approval specs are never retroactively rewritten.
    from .v1_comparison import REPAIR_POLICY as POLICY
    value.setdefault('v1_comparison_policy',POLICY)
    if value.get('native_sources'):
        for v in ('novig','prophetx'):
            value['native_sources'][v]=dict(state='disabled',selected=False)
    return value


def decode(receipt):
    from app.reference.odds_observations import strict_json
    raw=base64.b64decode(receipt['body_b64'],validate=True)
    from hashlib import sha256
    if sha256(raw).hexdigest()!=receipt['body_sha256']:raise ValueError('Response digest mismatch')
    return raw,strict_json(raw)


def verify_rows(rows):
    """Recompute admitted mappings from the same durable raw response, offline."""
    receipts={};snapshots=0;dispatches=0
    for row in rows:
        if row['type']=='aggregate_dispatch':dispatches+=1
        if row['type']=='aggregate_http':
            from hashlib import sha256
            raw=base64.b64decode(row['body_b64'],validate=True)
            if sha256(raw).hexdigest()!=row['body_sha256']:raise ValueError('Aggregate capture digest mismatch')
            if row.get('complete') and row.get('status')==200:receipts[(row['body_sha256'],row['received_at'])]=row
        if row['type']=='aggregate_award_snapshot':
            from app.reference.outrights import normalize
            receipt=receipts.get((row['response_sha256'],row['received_at']))
            if receipt is None:raise ValueError('Award lacks durable response')
            raw,_=decode(receipt)
            if bind(normalize(raw,row['sport'],row['received_at']))!=row['records']:raise ValueError('Award replay mismatch')
            snapshots+=1
        if row['type']=='aggregate_snapshot':
            receipt=receipts.get((row['response_sha256'],row['received_at']))
            if receipt is None:raise ValueError('Aggregate snapshot lacks durable response')
            raw,body=decode(receipt)
            if body['id']!=row['event_id'] or bind(normalize_event(raw,row['sport'],row['received_at']))!=row['records']:
                raise ValueError('Aggregate projection does not reproduce response')
            snapshots+=1
    return dict(version=VERSION,verified=True,snapshots=snapshots,dispatch_reservations=dispatches,
                qualification='Offline raw response and mapping replay; no source semantics inferred')


def filter_native_catalog(catalog, source, settings):
    """Selection uses existing normalized identities; it never adds discovery keys."""
    from app.dashboard.session_projection import identity
    selection=settings.get('native_selection',{}).get(source,{})
    if 'native_scopes' in settings:
        wanted={(c['sport'],c['family'],c['period'],c['category'])
                for c in normalize_native_scopes(settings['native_scopes']).get(source,[])}
        events={e['id']:e for e in catalog['events']}
        for market in catalog['markets']:
            event=events.get(market['event_id'])
            if not event:continue
            if event.get('exclusion') or event.get('identity')!='resolved':
                market['exclusion']=market.get('exclusion') or 'Unresolved native event identity'
                continue
            ident=identity(event,market)
            key=(ident['competition'],ident['family'],ident['period'],ident['category'])
            excluded=(key not in wanted or
                bool(selection.get('event_ids')) and event['id'] not in selection['event_ids'] or
                bool(selection.get('market_ids')) and market['id'] not in selection['market_ids'])
            if excluded:market['exclusion']=market.get('exclusion') or 'Outside explicit native source cell selection'
        return catalog
    wanted=set()
    for scope in settings['scopes']:
        for key in scope['markets']:
            binding=period_binding(scope['sport'],key)
            base=binding['base'] if binding else key
            wanted.add((scope['sport'],{'h2h':'moneyline','h2h_3_way':'moneyline','spreads':'spread','totals':'total'}[base],binding['period'] if binding else 'full_game'))
    events={e['id']:e for e in catalog['events']}
    for market in catalog['markets']:
        event=events.get(market['event_id'])
        if not event:continue
        if event.get('exclusion') or event.get('identity')=='unresolved':
            market['exclusion']=market.get('exclusion') or 'Unresolved native event identity'
            continue
        ident=identity(event,market)
        excluded=((ident['competition'],ident['family'],ident['period']) not in wanted or
            bool(selection.get('event_ids')) and event['id'] not in selection['event_ids'] or
            bool(selection.get('market_ids')) and market['id'] not in selection['market_ids'])
        if excluded:market['exclusion']=market.get('exclusion') or 'Outside explicit source-session selection'
    return catalog
