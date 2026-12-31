import {count,link,node,pct,readJSON,table,money} from './workspace-ui.js';
import {fairOdds,number,readable,venue} from './workspace-format.js';


import {comparison} from './main-first.js';
import {reviewTerms,settingsPanel} from './paper-review.js';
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
  return grid(headings,fields.map(([label,key,format])=>[label,...columns.map(prefix=>{
    const field=prefix+'_'+key;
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
const panels=['offers','decisions','trades','results','settings'];
const query=new URLSearchParams(location.search);
const panel=query.get('panel')||'offers';
const scope=Object.fromEntries(query);
for (const key of ['start','end','page','panel','cut','status']) delete scope[key];
let dates={}, reading=0, saving=false, latest, chart;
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
function tabs() {
  nav.replaceChildren(...panels.map(key=>{
    const shared=['trades','results'];
    const filters=shared.includes(key)&&shared.includes(panel)?scope:{};
    const tab=link(title(key),url({...filters,panel:key}));
    if (key===panel) tab.setAttribute('aria-current','page');
    return tab;
  }));
}

function confirmEnable(state) {
  const dialog=node('dialog',undefined,'paper-confirm');
  const heading=node('h2','Enable Paper Trading?');
  heading.id='confirm-title';
  dialog.setAttribute('aria-labelledby',heading.id);
  const buttons=node('div',undefined,'workspace-links');
  buttons.append(action('Cancel',()=>dialog.close()),action('Enable Paper Trading',()=>{
    dialog.close();
    void change(state,'enable');
  },'control-primary'));
  dialog.append(heading,...reviewTerms(state).map(note),buttons);
  dialog.onclose=()=>dialog.remove();
  document.body.append(dialog);
  dialog.showModal();
}

function status(state,failed=false) {
  // Authority and history refresh independently. A stale backlog must
  // never override a confirmed halt, including on a failed history read.
  report.querySelector('[data-backlog]')?.toggleAttribute('hidden',Boolean(state?.halted_at));
  const line=node('div',undefined,'paper-state');
  if (!state) {
    authority.replaceChildren(node('strong','Current state unknown · Refresh to check controls.','study-warning'));
    return;
  }
  const busy=state.enabled||state.legacy;
  const label=state.legacy?'Legacy '+state.legacy+' active':state.enabled?'Enabled':state.schedules.length?'Earlier schedule active':'Off';
  line.append(node('strong',failed?'Last known · '+label:label),
    node('span','Collection · '+state.collection),node('span','Worker · '+state.worker),
    ...(state.enabled?[node('span','New checks · '+(failed?'Unconfirmed':state.halted_at?'Blocked':state.can_proceed?'Ready':'Unconfirmed'))]:[]),
    state.halted_at?support('Inspect halt in Support',{run:state.expected_run},'research-button'):support('Support'));
  if (busy) line.append(action(state.legacy?'Stop legacy '+state.legacy:'Stop Paper Trading',
    ()=>change(state,'stop'),'paper-stop'));
  else if (!failed && state.can_enable) line.append(action('Enable',()=>confirmEnable(state),'control-primary'));
  const stamp=note('Status read '+when(state.as_of)+(busy?' · Last worker update '+when(state.worker_at):''));
  authority.replaceChildren(line,stamp);
  if (failed) authority.prepend(node('strong','Current state unknown. Stop targets only the last known work.','study-warning'));
  if (state.blockers.length) authority.append(node('p',state.blockers.join(' '),'study-warning'));
  if (state.halted_at) stamp.append(' · Delivery halted '+when(state.halted_at));
  for (const item of state.schedules) {
    const row=node('div',undefined,'paper-state');
    row.append(node('strong',item.name),item.cutoff_at?note('Ends '+when(item.cutoff_at)):
      action('Stop schedule',()=>change(state,'stop',item),'paper-stop'));
    if (item.cutoff_at) row.append(link('Collection controls','/admin?section=operations#collection'),
      link('Order controls','/admin?section=operations#execution'));
    authority.append(row);
  }
}
async function change(state,actionName,schedule) {
  if (saving) return;
  saving=true;
  // A control change invalidates the report cutoff. Retire old links immediately.
  report.replaceChildren();
  reading++;
  for (const el of authority.querySelectorAll('button')) el.disabled=true;
  feedback.textContent='Checking the change…';
  const endpoint=schedule?'/api/research/workspace/campaigns/'+schedule.id+'/retire':stateApi;
  const payload=schedule?{cutoff_at:null}:{action:actionName,expected_run:state.expected_run};
  if (actionName==='enable') payload.rule_id=state.rule_id;
  let error;
  try {
    await readJSON(endpoint,{signal:AbortSignal.timeout(15000),method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  } catch (e) { error=e; }
  saving=false;
  await refresh(true,error?'Command unconfirmed. '+error.message+' Check current status.':'');
}

function dateBar(data) {
  const form=node('form',undefined,'paper-dates');
  for (const key of ['start','end']) {
    const label=node('label',key==='start'?'From (UTC)':'Through (UTC)');
    const field=node('input');
    Object.assign(field,{type:'date',required:true,value:data[key],name:key});
    label.append(field);
    form.append(label);
  }
  form.append(node('button','Apply dates'),note(panel==='offers'?'By observation':panel==='decisions'?
    'By admission':'By fill or grade update · Each trade counted once'));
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
  const form=node('form',undefined,'paper-dates');
  const label=node('label','Search decisions');
  const input=node('input');
  Object.assign(input,{type:'search',value:scope.search||'',maxLength:200});
  label.append(input);
  form.append(label,node('button','Search'),link('Clear filters',url({panel})),link('Filtered CSV',tools.download()));
  const target={...scope,panel,cut:data.cut};
  form.onsubmit=event=>{
    event.preventDefault();
    delete target.search;
    if (input.value.trim()) target.search=input.value.trim();
    navigate(target);
  };
  const list=block('Decisions · '+count(p.decision_count));
  if (!p.decisions.length) list.append(note('No matching decisions. Offers can be recorded without a qualifying comparison.'));
  for (const d of p.decisions) {
    const card=node('details',undefined,'paper-decision');
    card.dataset.decision=d.episode;
    const heading=node('summary');
    heading.append(node('strong',d.name),node('span',when(d.committed_at||d.cutoff)),node('strong',title(d.status)));
    card.append(heading,note(count(d.contenders)+' compared · '+count(d.verified)+' confirmed · Rule '+d.rule_id));
    if (d.comparison) card.append(comparison(d.comparison,tools,d.sportsbook_delays));
    const links=node('div',undefined,'workspace-links');
    links.append(link('Game offers',url({panel:'offers',game:d.game,cut:data.cut})),support('Decision evidence',{observation:d.id}));
    if (d.status==='filled') {
      const settled=['win','loss','push','void'].includes(d.grade);
      links.append(link('View trade',url({panel:settled?'settled':'active',game:d.game,cut:data.cut})));
    }
    card.append(links);
    list.append(card);
  }
  const page=Number(query.get('page')||1);
  if (page>1) list.append(link('Previous',url({...target,page:page-1}),'research-button'));
  if (p.has_next) list.append(link('Next',url({...target,page:page+1}),'research-button'));
  return [form,list];
}

function render(data) {
  dates={start:data.start,end:data.end};
  tabs();
  const download=extra=>historyApi+'?'+new URLSearchParams({...dates,panel,...scope,...extra,cut:data.cut,export:1});
  const tools={url,download,block,title,when,choose,measures,navigate,terms,support};
  const parts=[dateBar(data)];
  if (!data.has_coverage) parts.push(note('No recorded coverage in this range. Earlier trades can still receive grades. See Support for older policies.'));
  if (data.gaps.length && panel!=='offers') parts.push(support('Coverage gaps · Inspect in Support',dates));
  if (panel==='offers') parts.push(...opportunities(data,tools));
  else if (panel==='decisions') parts.push(...decisions(data,tools));
  else {
    const portfolio=data.paper.portfolio;
    const links=node('nav',undefined,'workspace-sections');
    const current=query.get('status')||'active';
    for (const key of ['active','settled']) {
      const tab=link(title(key)+' · '+count(portfolio[key].count),url({...scope,panel:key,cut:data.cut}));
      if (panel==='trades'&&key===current) tab.setAttribute('aria-current','page');
      links.append(tab);
    }
    const pinned={...scope,cut:data.cut};
    if (Object.keys(scope).length) parts.push(link('Filtered trades · Clear filters',url({panel})));
    if (panel==='results') {
      links.append(link('Filtered CSV',download()));
      parts.push(links,...performanceReport(data,chart.signal,tools,pinned));
    } else parts.push(links,...tradeList(data,current,pinned,scope.sort,tools));
  }
  parts.push(note('History updated '+when(data.as_of)));
  report.replaceChildren(...parts);
  report.querySelector('[data-backlog]')?.toggleAttribute('hidden',Boolean(latest?.halted_at));
}

// Keep the exact expanded record and focus through refresh and browser Back.
const records='[data-interval],[data-trade],[data-decision]';
const identity=el=>el.dataset.interval||el.dataset.trade||el.dataset.decision;
function position() {
  const rows=[...report.querySelectorAll(records)];
  const active=document.activeElement?.closest(records);
  return {y:scrollY,focus:active&&identity(active),opened:rows.filter(r=>r.open).map(identity)};
}
function restore(saved) {
  if (!saved) return;
  for (const row of report.querySelectorAll(records)) {
    if (saved.opened.includes(identity(row))) row.open=true;
    if (saved.focus===identity(row)) row.querySelector('summary').focus({preventScroll:true});
  }
  requestAnimationFrame(()=>scrollTo(0,saved.y));
}
async function refresh(reset=false,message='') {
  if (saving) return;
  const id=++reading;
  const saved=report.hasChildNodes()?position():history.state;
  if (reset) {
    query.delete('cut');
    query.delete('page');
    history.replaceState(saved,'',location.pathname+(query.size?'?'+query:''));
  }
  feedback.textContent=message||'Reading Paper Trading…';
  const state=readJSON(stateApi,{signal:AbortSignal.timeout(12000)}).then(value=>{
    if (reading===id) status(latest=value);
    return value;
  }).catch(()=>{
    if (reading===id) status(latest,true);
    return null;
  });
  try {
    if (!panels.includes(panel)||query.has('export')||query.has('portfolio')||
        ![null,'active','settled'].includes(query.get('status'))) throw Error('Unsupported selection. Open Paper Trading from navigation.');
    if (panel==='settings') {
      const reviewer=await state;
      if (id!==reading) return;
      if (!reviewer) throw Error('Current settings unavailable.');
      report.replaceChildren(settingsPanel({reviewer},{api:stateApi,block,navigate,when,choose}));
    } else {
      const request=new URLSearchParams(query);
      request.delete('status');
      const data=await readJSON(historyApi+'?'+request);
      if (id!==reading) return;
      chart?.abort();
      chart=new AbortController();
      render(data);
      restore(saved);
    }
    if (id===reading) feedback.textContent=message;
  } catch (error) {
    if (id!==reading) return;
    feedback.textContent=message+' History refresh failed. '+error.message+(report.childElementCount?' Previous data may be stale. ':' ');
    feedback.append(action('Retry Paper Trading',()=>refresh(true)));
  }
}
window.addEventListener('pagehide',()=>history.replaceState(position(),''));
window.addEventListener('pageshow',event=>{if (event.persisted) void refresh();});
document.addEventListener('visibilitychange',()=>{
  if (!document.hidden&&!saving) {
    if (panel!=='settings') void refresh();
    else {
      const id=++reading;
      void readJSON(stateApi,{signal:AbortSignal.timeout(12000)}).then(value=>{
        if (id===reading) status(latest=value);
      }).catch(()=>{if (id===reading) status(latest,true);});
    }
  }
});
document.querySelector('#refresh').onclick=()=>refresh(true);
dates=Object.fromEntries([...query].filter(([key])=>key==='start'||key==='end'));
tabs();
void refresh();
