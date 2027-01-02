import {count,link,node,pct,readJSON,table,money} from './workspace-ui.js';
import {fairOdds,number,readable,venue} from './workspace-format.js';


import {reader,observation} from './paper-reader.js';
import {paperStatus,checkStatus,currentAlerts,progressDetails,settingsPanel,watchPaperState} from './paper-review.js';
import {opportunities} from './market-opportunities.js';
import {tradeList,performanceReport} from './paper-portfolio.js';

const missing='Unavailable';
const labels={contender:'Comparison candidate',main_first:'Main-first comparison',economic_rejection:'Ruled out on price, size or EV',incomplete_verification:'Incomplete verification',
  execution_failed:'Execution failed after verification',verification_pending:'Verification pending',execution_pending:'Execution pending',
  paper_duplicate:'Already attempted on this exchange',paper_partial:'Full size unconfirmed at detection',
  paper_identity_unverified:'Selection identity unverified',missing:'Missing attempt record',filled:'Simulated fill',
  unfilled:'Unfilled',abstained:'Abstained',skipped:'Skipped',waiting:'Awaiting verification',
  confirmed:'Confirmed',price_moved:'Price moved',insufficient_depth:'Insufficient depth',
  combined:'Combined',exchange_only:'Exchange + stored odds',unchanged:'Odds unchanged',
  changed:'Odds changed',coverage_changed:'Eligible books changed',reference_line_missing:'Exact line missing',
  reference_period_unverified:'Game period unverified',sportsbook_pre_trigger:'Sportsbook request started too early',
  sportsbook_invalid_receipt:'Sportsbook response could not be verified',sportsbook_late:'Sportsbook check late',
  observation_expired:'Original evidence or purchase window expired',
  expired_before_dispatch:'Expired before sportsbook request',
  sportsbook_dispatch_late:'Sportsbook request sent late',
  sportsbook_response_late:'Sportsbook reply arrived late',
  sportsbook_saved_late:'Sportsbook reply on time, result saved late',
  sgo_verification_cycle_budget:'Verification credit limit for 15 minutes reached',
  sgo_verification_daily_budget:'Daily verification credit limit reached',
  ordinary_collection_due:'A scheduled Markets update took priority',
  sgo_ordinary_headroom:'Sportsbook capacity reserved for ordinary collection',
  sgo_purchase_headroom:'Sportsbook capacity reserved for purchase-range checks',
  missing_verification_attempt:'Check record missing',unknown:'Reason unknown',queued:'Awaiting admission',
  comparison_expired:'Comparison evidence expired',execution_expired:'Execution window or proof expired',
  reference_exact_pair_unavailable:'Exact sportsbook pair unavailable',
  verification_capacity:'Too little verification capacity for the full comparison',
  delivery_gap:'A Markets update is missing',deadline_expired:'Verification deadline passed',
  sgo_request_headroom:'Request capacity reserved for collection',sgo_ordinary_busy:'Regular collection in progress',
  sgo_request_in_flight:'Another sportsbook request in progress',sgo_checkpoint_due:'Scheduled check takes priority',
  sgo_event_missing:'Event missing from response',sgo_event_mismatch:'Sportsbook event mismatch',
  sgo_event_unavailable:'Sportsbook event unavailable',sgo_timeout:'Sportsbook request timed out',
  sgo_http_error:'Sportsbook request refused',sgo_not_ready:'Sportsbook collection unavailable',
  sgo_credit_overrun:'Account on hold after exceeding reserved credits',
  sgo_provider_rate_limited:'SportsGameOdds rate limit reached',sgo_provider_interval_limit:'SportsGameOdds request interval limit reached',
  sgo_account_reservation_pending:'Waiting for account reservation to settle',
  sgo_protected_checkpoint_headroom:'Capacity reserved for scheduled checks',
  sgo_transport_failed:'Sportsbook request failed',sgo_invalid_response:'Invalid sportsbook response',
  sgo_out_of_scope:'Outside collection settings',operational_object_budget:'Collection credit budget reached',
  edge_below_threshold:'EV below the trigger',market_unavailable:'Market unavailable',inconclusive:'Inconclusive',
  late:'Late',interrupted:'Interrupted',stopped:'Stopped',pending:'Queued',checking:'Checking',
  sportsbook_moved:'Sportsbook moved',price_improved:'Price improved',source_paused:'Source paused',
  reference_interrupted:'Sportsbook interrupted',worker_offline:'Verifier offline',worker_interrupted:'Verifier interrupted',
  rest_interrupted:'REST book requests interrupted',stream_interrupted:'Live stream interrupted',
  http_429:'HTTP 429',cooldown:'Local cooldown',unknown_rate_limit:'Rate limit · cause unknown',
  request_limit:'Hourly request limit',byte_limit:'Hourly byte limit',outstanding_reservations:'Bytes reserved in flight',
  protected_requests:'Requests protected for collection',protected_bytes:'Bytes protected for collection',
  capacity:'No request capacity',deadline:'Deadline passed',local_budget:'Local budget',
  rate_limited:'Rate limited',timeout:'Timed out',stale:'Stale evidence',truncated:'Incomplete book',
  exchange_rate_limited:'Exchange refused request (HTTP 429)',local_cooldown:'Local cooldown',
  cutoff_passed:'Verification deadline passed',capacity_unavailable:'No request capacity',
  provider_budget:'Request or data budget exhausted',provider_budget_unavailable:'Request budget unavailable',
  market_terms_changed:'Market terms changed',dispatch_late:'Dispatch too late',owner_stop:'Owner stopped Paper Trading',
  initial:'First qualifying quote',price:'New ask',quantity:'Size changed',probability:'Fair value changed',
  economics:'Economics changed',kalshi:'Kalshi',polymarket_us:'Polymarket US',sportsgameodds:'SportsGameOdds',all:'All sources'};
const title=value=>labels[value]||readable(value).replace(/^sgo /,'SportsGameOdds ').replace(/^./,letter=>letter.toUpperCase());
const signed=value=>value==null?missing:String(value).replace(/^-/, '−');
const units=value=>number(value)?.toLocaleString('en-US',{maximumFractionDigits:6})??missing;
const odds=value=>fairOdds(value)??missing;
const exchangeAsk=value=>number(value)==null?missing:units(number(value)*100)+'¢';
const preciseClock=new Intl.DateTimeFormat('en-US',{timeZone:'UTC',month:'short',day:'numeric',year:'numeric',
  hour:'numeric',minute:'2-digit',second:'2-digit',fractionalSecondDigits:3,timeZoneName:'short'});
const when=value=>value?preciseClock.format(new Date(value)):missing;
function action(label,call,style) {
  const button=node('button',label,style);
  button.type='button';
  button.onclick=call;
  return button;
}

function block(name,...content) {
  const section=node('section',undefined,'experiment-section');
  section.append(node('h3',name),...content);
  return section;
}

function grid(headers,rows) {
  const panel=table(headers,rows);
  panel.classList.add('experiment-aligned');
  return panel;
}

function measures(entries) {
  const list=node('dl',undefined,'experiment-counts');
  for (const [name,value] of entries) {
    const pair=node('div');
    pair.append(node('dt',name),node('dd',count(value)));
    list.append(pair);
  }
  return list;
}

function choose(name,items,current) {
  const label=node('label',name);
  const select=node('select');
  select.setAttribute('aria-label',name);
  for (const [key,caption] of items) {
    const option=node('option',caption);
    option.value=key;
    select.append(option);
  }
  select.value=current||'';
  label.append(select);
  return {label,select};
}

const evPercent=(ratio,rounded)=>rounded==null?pct(ratio):rounded+'%';

function terms(row) {
  const fields=[['After-fee EV','modeled_net_ev',evPercent],['Profit if won','modeled_win_profit_usd',money],
    ['Exchange ask','best_price',exchangeAsk],['Posted American odds','posted_odds',signed],['After-fee odds','effective_odds',signed],
    ['At best ask','best_level_quantity',units],['Eligible contracts','available_native_quantity',units],
    ['Required contracts','modeled_native_quantity',units],['Average odds','modeled_average_price',odds],
    ['Purchase','modeled_purchase_usd',money],['Total fees','modeled_fee_usd',money],['Cash committed','modeled_stake_usd',money],
    ['Fair odds','fair_probability',odds],
    ['Sportsbook','reference_book',v=>v?venue(v):missing],['Expected profit','modeled_expected_profit_usd',money],
    ['Exact EV ratio','modeled_net_ev',v=>v??missing]];
  const columns=['original','checked'], headings=['Measure','Original','Recheck'];
  if (row.execution_requested_at) {
    columns.push('execution');
    headings.push('Execution');
  }
  const populated=fields.filter(([,key])=>columns.some(prefix=>row[prefix+'_'+key]!=null));
  if (!populated.length) return note('No pricing terms were saved.');
  return grid(headings,populated.map(([label,key,format])=>[label,...columns.map(prefix=>{
    const field=prefix+'_'+key;
    if (row[field]==null) {
      const blank=node('span','—');
      blank.setAttribute('aria-label','Not recorded');
      return blank;
    }
    const value=format(row[field],row[field+'_pct']);
    return key==='available_native_quantity'&&row[prefix+'_availability_is_lower_bound']?'≥ '+value:value;
  })]));
}

const stateApi='/api/paper-trading/state';
const historyApi='/api/paper-trading/history';
const authority=document.querySelector('#authority');
const report=document.querySelector('#report');
const feedback=document.querySelector('#feedback');
const nav=document.querySelector('.experiment-nav');
const panels={
  offers:'M3 4h9l9 9-8 8-10-10z M8 8h.1',
  audit:'M18 10a8 8 0 1 1-16 0 8 8 0 1 1 16 0M16 16l6 6M7 8h6M7 12h4',
  decisions:'M9 5h11M9 12h11M9 19h11M2 5l1.5 1.5L6.5 3M2 12l1.5 1.5L6.5 10M2 19h4',
  trades:'M3 7h18l-4-4M21 17H3l4 4',
  results:'M3 3v18h18M8 16v-5M13 16V5M18 16V9',
  settings:'M3 7h4m5 0h9M3 17h10m5 0h3M7 5h5v4H7zM13 15h5v4h-5z',
};
let query=new URLSearchParams(location.search);
const panel=query.get('panel')||(query.has('offer')?'audit':'offers');
const offerView=panel==='offers'||panel==='audit';
const scope=Object.fromEntries(query);
for (const key of ['start','end','page','panel','cut','status','selected']) delete scope[key];
let dates={}, reading=0, latest, chart;
const note=text=>node('p',text,'experiment-note');
const support=(label,params={},style)=>link(label,'/admin?'+new URLSearchParams({
  section:'support',...params,back:location.pathname+location.search,
}),style);
function url(target) {
  const next={...dates,...target};
  if (['active','settled'].includes(next.panel)) {
    next.status=next.panel;
    next.panel='trades';
  }
  return '/paper-trading?'+new URLSearchParams(next);
}
function navigate(target) {
  location.assign(url(target));
}
function tabs(cut) {
  nav.replaceChildren(...Object.entries(panels).map(([key,path])=>{
    const shared=['trades','results'];
    const filters=shared.includes(key)&&shared.includes(panel)?{...scope,...(cut?{cut}:{})}:{};
    const tab=link(title(key),url({...filters,panel:key}));
    const icon=document.createElementNS('http://www.w3.org/2000/svg','svg');
    icon.setAttribute('viewBox','0 0 24 24');
    icon.setAttribute('aria-hidden','true');
    const shape=document.createElementNS(icon.namespaceURI,'path');
    shape.setAttribute('d',path);
    icon.append(shape);
    tab.prepend(icon);
    if (key===panel) tab.setAttribute('aria-current','page');
    return tab;
  }));
}

const readStatus=watchPaperState(value=>{
  const failed=!value;
  if (value) latest=value;
  const state=latest;
  const focus=authority.contains(document.activeElement)?document.activeElement:null;
  const line=node('div',undefined,'paper-state');
  if (!state) {
    authority.replaceChildren(node('strong','Current state unknown · Refresh to check controls.','study-warning'));
    return;
  }
  const checks=checkStatus(state,failed);
  const label=failed?'Current state unknown':state.enabled?'New checks · '+checks:paperStatus(state);
  const badge=node('strong',label,'paper-badge');
  if (failed||state.enabled) badge.dataset.tone=checks==='Ready'?'positive':'warning';
  const info=node('div',undefined,'paper-signals');
  info.append(badge);
  if (failed) info.append(node('span','Refresh to verify. Last known · '+paperStatus(state)));
  else if (state.enabled) info.append(node('span',paperStatus(state)));
  info.append(node('span','Collection · '+state.collection),node('span','Worker · '+state.worker));
  const actions=node('div',undefined,'paper-tools');
  actions.append(state.halted_at?support('Inspect halt in Support',{run:state.expected_run}):
    state.delivery_delayed?support('Inspect delivery in Support',{run:state.expected_run}):
    state.pipeline?.warning||state.pipeline?.blocked?support('Paper capacity in Support',{storage:1}):support('Support'),
    link('Paper Trading controls','/admin?section=preferences#paper-control'));
  const progress=progressDetails(state);
  progress.open=!!authority.querySelector('.paper-progress[open]');
  line.append(info,actions,progress);
  const alerts=currentAlerts(state);
  if (alerts.length) {
    const warning=node('div',undefined,'study-warning');
    warning.append(node('span',(failed?'Last known · ':'')+alerts[0]));
    if (alerts.length>1) {
      const rest=node('details',undefined,'paper-alerts');
      rest.open=!!authority.querySelector('.paper-alerts[open]');
      rest.append(node('summary',count(alerts.length-1)+' more '+(alerts.length===2?'notice':'notices')),
        ...alerts.slice(1).map(note));
      warning.append(rest);
    }
    line.append(warning);
  }
  authority.replaceChildren(line);
  if (focus) {
    const target=focus.href?[...actions.children].find(a=>a.href===focus.href):
      line.querySelector(focus.closest('.paper-alerts')?'.paper-alerts summary':'.paper-progress summary');
    (target||actions.firstChild).focus({preventScroll:true});
  }
  if (panel==='settings') report.querySelector('.review-editor')?.updateAuthority(value);
});

function dateBar(data) {
  const form=node('form',undefined,'paper-dates');
  for (const key of ['start','end']) {
    const label=node('label',key==='start'?'From (UTC)':'Through (UTC)');
    const field=node('input');
    Object.assign(field,{type:'date',required:true,value:data[key],name:key});
    label.append(field);
    form.append(label);
  }
  const basis=offerView?'Observation date':panel==='decisions'?'Admission date':'Fill or grade date · Each trade counted once';
  form.append(node('button','Apply dates','control-primary'),note(basis));
  form.onsubmit=event=>{
    event.preventDefault();
    const next=new URLSearchParams(query);
    for (const [key,value] of new FormData(form)) next.set(key,value);
    next.delete('cut');
    next.delete('page');
    location.assign('/paper-trading?'+next);
  };
  return form;
}

function decisions(data,tools) {
  const p=data.paper;
  const form=node('form',undefined,'decision-search');
  const label=node('label',undefined,'control-search');
  const input=node('input');
  Object.assign(input,{type:'search',value:scope.search||'',maxLength:200});
  input.placeholder='Search decisions';
  input.setAttribute('aria-label','Search decisions');
  label.append(input);
  form.append(label,node('button','Search','control-primary'));
  if (Object.keys(scope).length) form.append(link('Clear filters',url({panel})));
  form.append(link('Filtered CSV',tools.download(),'research-button'));
  const target={...scope,panel,cut:data.cut};
  form.onsubmit=event=>{
    event.preventDefault();
    delete target.search;
    if (input.value.trim()) target.search=input.value.trim();
    navigate(target);
  };
  const list=node('section');
  if (!p.decisions.length) {
    const empty=node('div',undefined,'paper-empty');
    empty.append(node('strong','No matching decisions'),note('Only offers admitted for comparison appear here.'),
      link('View offers',url({panel:'offers'}),'research-button'));
    list.append(empty);
  }
  if (p.decisions.length) list.append(reader(p.decisions.map(d=>observation(d.observation,tools,d)),tools,'Decisions · '+count(p.decision_count)));
  const page=data.page;
  if (page>1) list.append(link('Previous',url({...target,page:page-1}),'research-button'));
  if (p.has_next) list.append(link('Next',url({...target,page:page+1}),'research-button'));
  return [form,list];
}

function render(data) {
  dates={start:data.start,end:data.end};
  tabs(data.cut);
  const download=extra=>historyApi+'?'+new URLSearchParams({...dates,panel,...scope,...extra,cut:data.cut,export:1});
  const tools={url,download,block,title,when,choose,measures,navigate,terms,support};
  const range=node('details',undefined,'date-selection');
  range.append(node('summary',data.start+(data.end===data.start?'':' – '+data.end)+' · UTC'),dateBar(data));
  const parts=[range];
  Object.assign(tools,{panel,signal:chart.signal,cut:data.cut,selected:query.get('selected'),gap:data.gaps.length||data.market_opportunities?.frontier.gap,
    select:key=>selectRecord(key,data),back:()=>backToList()});
  if (!data.has_coverage) parts.push(note('No recorded coverage in this range. Earlier trades can still receive grades. See Support for older policies.'));
  if (offerView) parts.push(...opportunities(data,tools));
  else if (panel==='decisions') parts.push(...decisions(data,tools));
  else {
    const portfolio=data.paper.portfolio;
    const links=node('nav',undefined,'workspace-sections');
    const current=data.located_section||query.get('status')||'active';
    for (const key of ['active','settled']) {
      const tab=link(title(key)+' · '+count(portfolio[key].count),url({...scope,panel:key,cut:data.cut}));
      if (panel==='trades'&&key===current) tab.setAttribute('aria-current','page');
      links.append(tab);
    }
    const pinned={...scope,cut:data.cut};
    if (Object.keys(scope).length) parts.push(link('Filtered trades · Clear filters',url({panel})));
    if (panel==='results') {
      links.append(link('All fills CSV',download()),link('Comparable CSV',download({portfolio:'comparable'})));
      parts.push(links,...performanceReport(data,chart.signal,tools,pinned));
    } else parts.push(links,...tradeList(data,current,pinned,scope.sort,tools));
  }
  if (query.has('selected')&&!parts.some(el=>el.matches('.paper-reader')||el.querySelector('.paper-reader'))) parts.push(note('The selected record is outside this view. Check dates and filters.'));
  const history=note('History updated '+when(data.as_of));
  if (data.gaps.length || data.market_opportunities?.frontier.gap) {
    history.append(' · ',support('Coverage gaps in this range',dates,'paper-gap'));
  }
  parts.push(history);
  report.replaceChildren(...parts);
}

// The URL identifies the immutable revision and attempt. Position belongs
// to the history entry, including the independently scrolled game list.
let activeData;
function position() {
  const list=report.querySelector('.reader-list');
  const button=document.activeElement.closest('.reader-entry')||list?.querySelector('[aria-pressed=true]');
  const controls=[...report.querySelectorAll('form:not(.review-editor) input,form:not(.review-editor) select')];
  const fields=controls.map(el=>el.value);
  const disclosures=[...report.querySelectorAll('details')].filter(el=>el.open).map(el=>el.querySelector('summary')?.textContent);
  const field=controls.indexOf(document.activeElement);
  return {fields,field,disclosures,y:scrollY,focus:button?.dataset.key,top:list?.scrollTop,detail:report.querySelector('.reading-pane')?.scrollTop,
    offset:button&&list?button.getBoundingClientRect().top-list.getBoundingClientRect().top:null};
}
function restore(saved) {
  if (!saved) return;
  for (const el of report.querySelectorAll('details')) {
    if (saved.disclosures?.includes(el.querySelector('summary')?.textContent)) el.open=true;
  }
  const controls=[...report.querySelectorAll('form:not(.review-editor) input,form:not(.review-editor) select')];
  if (saved.fields?.length===controls.length) controls.forEach((el,i)=>el.value=saved.fields[i]);
  const list=report.querySelector('.reader-list'), pane=report.querySelector('.reading-pane');
  if (list) {
    list.scrollTop=saved.top||0;
    const button=[...list.querySelectorAll('button')].find(b=>b.dataset.key===saved.focus);
    if (button&&list.clientWidth) {
      if (saved.offset!=null) list.scrollTop+=button.getBoundingClientRect().top-list.getBoundingClientRect().top-saved.offset;
      button.focus({preventScroll:true});
    } else if (pane.clientWidth&&saved.focus) pane.focus({preventScroll:true});
    pane.scrollTop=saved.detail||0;
  }
  controls[saved.field]?.focus({preventScroll:true});
  scrollTo(0,saved.y);
}
function selectRecord(key,data) {
  const saved=position();
  saved.focus=key;
  if (query.get('selected')===key) return;
  ++reading;
  feedback.textContent='';
  history.replaceState({...history.state,...saved},'');
  query.set('selected',key);
  query.set('cut',data.cut);
  query.set('start',data.start);
  query.set('end',data.end);
  history.pushState({prior:saved},'',location.pathname+'?'+query);
}
function backToList() {
  const saved=history.state?.prior||position();
  query.delete('selected');
  history.replaceState(saved,'',location.pathname+'?'+query);
  requestAnimationFrame(()=>restore(saved));
}
window.addEventListener('popstate',event=>{
  document.querySelector('.paper-dialog[open]')?.close();
  query=new URLSearchParams(location.search);
  if (activeData&&(!query.has('cut')||query.get('cut')===activeData.cut)) {
    ++reading;
    feedback.textContent='';
    chart?.abort();
    chart=new AbortController();
    render(activeData);
    restore(event.state);
  } else void refresh(false,event.state);
});
async function refresh(reset=false,returning=undefined) {
  const id=++reading;
  const saved=returning!==undefined?returning:report.hasChildNodes()?{...history.state,...position()}:history.state;

  feedback.textContent='Reading Paper Trading…';
  const state=readStatus();
  try {
    if (!Object.hasOwn(panels,panel)||query.has('export')||query.has('portfolio')||
        ![null,'active','settled'].includes(query.get('status'))) throw Error('Unsupported selection. Open Paper Trading from navigation.');
    if (panel==='settings') {
      const reviewer=await state;
      if (id!==reading) return;
      if (!reviewer) throw Error('Current settings unavailable.');
      if (!report.querySelector('.review-editor')) report.replaceChildren(settingsPanel({reviewer},{api:stateApi,block,navigate,when,choose}));
    } else {
      const request=new URLSearchParams(query);
      request.delete('status');
      if (reset) {
        request.delete('cut');
        request.delete('page');
      }
      const selected=request.get('selected');
      request.delete('selected');
      if (selected) {
        if (!/^[1-9]\d{0,17}(\.\d{1,18})?$/.test(selected)) throw Error('Invalid saved record.');
        request.set('locate',selected.split('.')[0]);
      }
      if (!request.has('panel')) request.set('panel',panel);
      const data=await readJSON(historyApi+'?'+request);
      if (id!==reading) return;
      chart?.abort();
      chart=new AbortController();
      activeData=data;
      if (selected||(reset&&(query.has('cut')||query.has('page')))) {
        query.set('cut',data.cut);
        if (data.page>1) query.set('page',data.page);
        else query.delete('page');
        if (data.located_section&&panel==='trades') query.set('status',data.located_section);
        history.replaceState(saved,'',location.pathname+'?'+query);
      }
      feedback.textContent='';
      render(data);
      restore(saved);
      if (!saved&&selected) {
        const target=report.querySelector(matchMedia('(max-width:800px)').matches?'.reading-pane':'.reader-entry[aria-pressed=true]');
        if (target?.clientWidth) {
          target.focus({preventScroll:true});
          target.scrollIntoView({block:'nearest'});
        }
      }
    }
    if (id===reading) feedback.textContent='';
  } catch (error) {
    if (id!==reading) return;
    feedback.textContent='History refresh failed. '+error.message+(report.childElementCount?' Previous data may be stale. ':' ');
    feedback.append(action('Retry Paper Trading',()=>refresh(true)));
  }
}
// An explicit Support return is a new navigation, unlike browser Back.
const returnKey='predict.paper.return';
try {
  const saved=JSON.parse(sessionStorage.getItem(returnKey));
  if (saved?.href===location.href&&!history.state) history.replaceState(saved.state,'');
  sessionStorage.removeItem(returnKey);
} catch { /* Exact URL selection still works with storage disabled. */ }
window.addEventListener('pagehide',()=>{
  const state={...history.state,...position()};
  history.replaceState(state,'');
  if (query.has('selected')) {
    try { sessionStorage.setItem(returnKey,JSON.stringify({href:location.href,state})); } catch {}
  }
});
window.addEventListener('pageshow',event=>{if (event.persisted) void refresh();});
document.addEventListener('visibilitychange',()=>{
  if (!document.hidden) {
    if (panel!=='settings'&&!document.querySelector('dialog[open]')) void refresh();
    else void readStatus();
  }
});
document.querySelector('#refresh').onclick=()=>refresh(true);
dates=Object.fromEntries([...query].filter(([key])=>key==='start'||key==='end'));
tabs();
void refresh();
