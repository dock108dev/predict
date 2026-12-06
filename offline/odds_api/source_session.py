"""Loopback-only Odds API source sessions for checkout fixtures."""
import asyncio
from copy import deepcopy
import json
import re

from app.collection.odds_http import OddsHTTP, BudgetStop, utc
from app.collection.source_session import decode, validate
from app.reference.aggregate import bind, VERSION as MAPPING
from app.reference.odds_bindings import BOOKS, normalize_event
from app.reference.product import SPORT_KEYS, time


def fixture_session(*args, **kwargs):
    from app.collection.continuous import ContinuousSession

    return ContinuousSession(*args, aggregate_factory=AggregateWorker, **kwargs)


class AggregateHTTP(OddsHTTP):
    """Reuse bounded capture, quota reconciliation and cancellation; no key loader."""
    def __init__(self, endpoint, policy, sink):
        super().__init__(endpoint,'pending',policy,sink)
        self.target=None
    def metadata(self):
        return deepcopy(self.target)
    def reservation_cost(self):
        if not getattr(self,'acquisition_settings',None):return self.policy.reserve_per_request
        from app.collection.acquisition_policy import request_cost
        return request_cost(self.acquisition_settings,self.target)


class AggregateWorker:
    def __init__(self, session):
        self.session=session;self.settings=validate(session.spec['source_session'])
        from app.collection.acquisition_policy import policy as http_policy, StartupBudget
        if session.spec['mode'] != 'mock':
            from app.collection.current_policy import RETIRED_ODDS_REASON

            raise ValueError(RETIRED_ODDS_REASON)
        policy = http_policy(self.settings)
        self.http = AggregateHTTP(session.endpoints['aggregate'], policy, self.capture)
        if self.settings.get('quota_startup'):
            self.http.budget=StartupBudget(policy)
            self.http.acquisition_settings=self.settings
        self.http.before_dispatch=lambda request,accounting:self.emit('aggregate_dispatch',request=request,decision='reserved_dispatch_uncertain',attempt_consumed=True,accounting=accounting)
        self.health='idle';self.poll=0;self.failures={};self.unavailable_scopes=set();self.selected_events={};self.last_dispatch=None;self.counterpart_empty=set();self.counterpart_markets={}
    @property
    def budget(self):return self.http.budget
    def emit(self,typ,**data):return self.session.emit('the_odds_api',dict(type=typ,**data))
    def capture(self,row):
        # Capture cancellation even after Stop; it is an audit receipt, never a price.
        if self.session.stop_event.is_set() and not self.session.persistence_error:
            self.session.save_observed(dict(row,source='the_odds_api',session_id=self.session.sid,observed_at=utc()))
        else:self.emit('aggregate_http',**{k:v for k,v in row.items() if k!='type'})
    def status(self,state,reason=None):
        self.health=state
        self.emit('aggregate_status',state=state,reason=reason,accounting=self.budget.snapshot(),poll=self.poll,event_failures=deepcopy(self.failures))
    async def request(self,path,params):
        if self.session.stop_event.is_set():raise asyncio.CancelledError()
        if self.settings.get('coverage_policy') in ('v1-missing-pairs-1','v1-counterpart-completion-1'):
            import time as wall
            if self.last_dispatch is not None:await self.session.pause(max(0,.5-(wall.monotonic()-self.last_dispatch)))
            if self.session.stop_event.is_set():raise asyncio.CancelledError()
            self.last_dispatch=wall.monotonic()
        self.http.target=dict(path=path,params=params)
        result=await self.http.request()
        if self.session.stop_event.is_set():raise asyncio.CancelledError()
        if self.budget.reason:raise BudgetStop(self.budget.reason)
        if not result['complete'] or result['status']!=200:
            raise ValueError('Incomplete or failed aggregate response')
        return result
    async def cycle(self,scope):
        sport=scope['sport'];key=SPORT_KEYS[sport]
        if self.settings.get('coverage_policy') in ('v1-missing-pairs-1','v1-counterpart-completion-1') and sport in self.selected_events:
            for event in self.selected_events[sport]:await self.event(scope,event)
            return
        self.status('discovering')
        receipt=await self.request('/v4/sports/'+key+'/events',dict(dateFormat='iso'))
        _,events=decode(receipt)
        if not isinstance(events,list) or len(events)>512:raise ValueError('Discovery bound or shape')
        ids=set();eligible=[]
        for event in events:
            if event.get('sport_key')!=key or not isinstance(event.get('id'),str) or not re.fullmatch('[A-Za-z0-9_-]{1,160}',event['id']) or event['id'] in ids:raise ValueError('Ambiguous discovery identity')
            ids.add(event['id'])
            if not all(isinstance(event.get(k),str) and event[k] for k in ('home_team','away_team')) or event['home_team']==event['away_team']:raise ValueError('Discovery participants missing')
            if time(event['commence_time'])>time(receipt['received_at']) and (not scope['event_ids'] or event['id'] in scope['event_ids']):eligible.append(event)
        from app.collection.v1_coverage import counterpart_rank
        eligible=sorted(eligible,key=lambda e:((counterpart_rank(e,getattr(self.session,'projection',None)) if self.settings.get('coverage_policy') else 1),time(e['commence_time']),e['id']))[:self.settings['event_limit']]
        if self.settings.get('coverage_policy') in ('v1-missing-pairs-1','v1-counterpart-completion-1'):self.selected_events[sport]=eligible
        self.emit('aggregate_inventory',sport=sport,event_ids=[e['id'] for e in eligible],discovery_sha256=receipt['body_sha256'],
                  missing_requested=sorted(set(scope['event_ids'])-ids),truncated=len(events)>len(eligible))
        if not eligible and 'max_cycles' in self.settings:
            self.unavailable_scopes.add(sport)
            self.emit('aggregate_scope_unavailable',sport=sport,reason='No eligible event; no repeat discovery in this bounded attempt')
        active={sport+':'+e['id'] for e in eligible}
        self.failures={k:v for k,v in self.failures.items() if not k.startswith(sport+':') or k in active}
        for event in eligible:
            event_key=sport+':'+event['id']
            try:
                await self.event(scope,event)
                self.failures.pop(event_key,None)
            except asyncio.CancelledError:raise
            except (ValueError,KeyError,TypeError,ArithmeticError) as exc:
                self.failures[event_key]='Incomplete, malformed or unsupported event response ('+type(exc).__name__+')'
                self.status('unavailable',self.failures[event_key])
            if self.budget.reason:raise BudgetStop(self.budget.reason)
        if self.failures:self.status('unavailable','Some event responses unavailable; valid independent observations retained')
    async def event(self,scope,event):
        sport=scope['sport'];key=SPORT_KEYS[sport]
        if self.session.spec.get('v1_comparison_policy')=='manual-comparison-2' and (sport,event['id']) in self.counterpart_markets:
            allowed=self.counterpart_markets[(sport,event['id'])]
            scope=dict(scope,markets=[m for m in scope['markets'] if m in allowed])
            if not scope['markets']:return
        self.status('receiving')
        response=await self.request('/v4/sports/'+key+'/events/'+event['id']+'/odds',
            dict(bookmakers=','.join(BOOKS),markets=','.join(scope['markets']),oddsFormat='decimal',dateFormat='iso',includeSids='true'))
        raw,body=decode(response)
        if not isinstance(body,dict) or any(body.get(k)!=event.get(k) for k in ('id','sport_key','home_team','away_team','commence_time')):raise ValueError('Odds/discovery identity changed')
        for book in body['bookmakers']:
            if any(m['key'] not in scope['markets'] for m in book['markets']):raise ValueError('Unrequested market')
        if self.settings.get('quota_startup'):
            returned={m['key'] for book in body['bookmakers'] for m in book['markets']}
            charged=int(dict(response['headers'])['x-requests-last'])
            if charged!=len(returned):
                self.budget.reason='quota_response_market_count_contradiction'
                raise BudgetStop(self.budget.reason)
        records=bind(normalize_event(raw,sport,response['received_at']))
        if len(records)>5000 or len(json.dumps(records).encode())>16*1024*1024:raise ValueError('Aggregate projection bound')
        projection=getattr(self.session,'projection',None)
        if projection:
            other=[r for r in projection.aggregates.values() if (r['original']['sport'],r['original']['source_event_id'])!=(sport,event['id'])]
            if len(other)+len(records)>5000 or len(json.dumps(other+records).encode())>16*1024*1024:raise ValueError('Aggregate resident bound')
        if self.session.stop_event.is_set():raise asyncio.CancelledError()
        if self.session.spec.get('v1_comparison_policy')=='manual-comparison-2':
            eligible={r['original']['market'] for r in records if r['role']=='aggregated_venue_observation' and not r['reasons'] and r.get('implied') is not None}
            self.counterpart_markets[(sport,event['id'])]=eligible
            omitted=sorted(set(scope['markets'])-eligible)
            if omitted:self.emit('aggregate_counterpart_unavailable',kind='game_markets',sport=sport,event_id=event['id'],markets=omitted,disposition='no_eligible_comparison_prices',next_poll='omitted; no documented update objective')
        self.emit('aggregate_snapshot',version=MAPPING,sport=sport,event_id=event['id'],records=records,
                  response_sha256=response['body_sha256'],received_at=response['received_at'],processing_at=utc(),poll=self.poll)
        self.status('connected')
    def counterpart_interest(self,kind,sport,records):
        if self.session.spec.get('v1_comparison_policy')!='manual-comparison-2':return
        if not any(r['role']=='aggregated_venue_observation' and not r['reasons'] and r.get('implied') is not None for r in records):
            self.counterpart_empty.add((kind,sport))
            self.emit('aggregate_counterpart_unavailable',kind=kind,sport=sport,disposition='no_eligible_comparison_prices',reference_only_retained=True,next_poll='omitted; no documented update objective')

    async def award(self,scope):
        from app.reference.odds_bindings import CHAMPIONSHIPS
        from app.reference.outrights import normalize
        sport=scope['sport']
        response=await self.request('/v4/sports/'+CHAMPIONSHIPS[sport]+'/odds',dict(bookmakers=','.join(BOOKS),markets='outrights',oddsFormat='decimal',dateFormat='iso'))
        raw,body=decode(response);records=bind(normalize(raw,sport,response['received_at']))
        expected=1 if body else 0
        if int(dict(response['headers'])['x-requests-last'])!=expected:
            self.budget.reason='award_quota_contradiction';raise BudgetStop(self.budget.reason)
        self.counterpart_interest('award',sport,records)
        self.emit('aggregate_award_snapshot',version=MAPPING,sport=sport,records=records,response_sha256=response['body_sha256'],received_at=response['received_at'],processing_at=utc(),poll=self.poll)
        self.status('connected')

    async def run(self):
        try:
            if self.settings.get('quota_startup'):
                self.status('quota_preflight')
                receipt=await self.request('/v4/sports',dict(all='true'))
                if self.budget.reason or self.budget.baseline_pending:
                    raise BudgetStop(self.budget.reason or 'fresh_quota_required')
                _,body=decode(receipt)
                if not isinstance(body,list):raise BudgetStop('malformed_quota_startup_response')
                self.emit('aggregate_quota_baseline',received_at=receipt['received_at'],response_sha256=receipt['body_sha256'],accounting=self.budget.snapshot())
            while not self.session.stop_event.is_set():
                if self.poll >= self.settings.get('max_cycles', 256):
                    self.status('completed','Explicit acquisition cycle cap reached')
                    return
                self.poll+=1
                for scope in self.settings['scopes']:
                    if self.settings.get('coverage_policy')=='v1-missing-pairs-1' and ('award',scope['sport']) not in self.counterpart_empty:
                        try:await self.award(scope)
                        except asyncio.CancelledError:raise
                        except (ValueError,KeyError,TypeError,ArithmeticError):self.status('unavailable','Award response unavailable; independent game work continues')
                    if scope['sport'] in self.unavailable_scopes:continue
                    try:await self.cycle(scope)
                    except asyncio.CancelledError:raise
                    except (ValueError,KeyError,TypeError,ArithmeticError) as exc:
                        self.status('unavailable','Incomplete, malformed or unsupported aggregate response; inputs not refreshed ('+type(exc).__name__+')')
                    if self.budget.reason:raise BudgetStop(self.budget.reason)
                self.status('waiting' if self.health=='connected' else self.health)
                await self.session.pause(self.settings['refresh_seconds'])
        except BudgetStop as exc:self.status('unavailable',str(exc))
        except (ValueError,KeyError,TypeError,ArithmeticError):
            self.status('unavailable','Invalid startup quota response; no paid dispatch')
        except asyncio.CancelledError:raise
    async def aclose(self):
        if self.http:await self.http.aclose()
