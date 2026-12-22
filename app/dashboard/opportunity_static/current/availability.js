import {count,details,link,node,pairs,pct,readJSON,stack,table,usd} from './workspace-ui.js';
import {number,readable,selection,venue} from './workspace-format.js';

const api='/api/research/workspace/availability';
const missing='Unavailable';
const labels={confirmed:'Confirmed',price_moved:'Price moved',insufficient_depth:'Insufficient depth',
  edge_below_threshold:'EV below 3%',market_unavailable:'Market unavailable',inconclusive:'Inconclusive',
  late:'Late',interrupted:'Interrupted',stopped:'Stopped',pending:'Queued',checking:'Checking',
  sportsbook_moved:'Sportsbook moved',price_improved:'Price improved',source_paused:'Source paused',
  reference_interrupted:'Sportsbook interrupted',worker_offline:'Verifier offline',worker_interrupted:'Verifier interrupted',
  rest_interrupted:'REST book requests interrupted',stream_interrupted:'Live stream interrupted',
  rate_limited:'Rate limited',timeout:'Timed out',stale:'Stale evidence',truncated:'Incomplete book',
  exchange_rate_limited:'Exchange refused request (HTTP 429)',local_cooldown:'Local cooldown',
  cutoff_passed:'Verification deadline passed',capacity_unavailable:'No request capacity',
  provider_budget:'Request or data budget exhausted',provider_budget_unavailable:'Request budget unavailable',
  market_terms_changed:'Market terms changed',dispatch_late:'Dispatch too late',owner_stop:'Owner stopped the study',
  initial:'First qualifying quote',price:'New ask',quantity:'Size changed',probability:'Fair value changed',
  economics:'Economics changed',kalshi:'Kalshi',polymarket_us:'Polymarket US',sportsgameodds:'SportsGameOdds',all:'All sources'};
const laneNames={kalshi_rest:'Kalshi books',polymarket_us_rest:'Polymarket US books',
  polymarket_us_stream:'Polymarket US stream',sportsgameodds:'SportsGameOdds'};
const title=value=>labels[value]||readable(value).replace(/^./,letter=>letter.toUpperCase());
const signed=value=>value==null?missing:String(value).replace(/^-/, '−');
const money=value=>number(value)==null?missing:usd(value);
const units=value=>number(value)?.toLocaleString('en-US',{maximumFractionDigits:6})??missing;
const latency=value=>value==null?missing:units(value)+' ms';
const rate=(confirmed,total)=>total?pct(confirmed/total):'No observations';
const verdict=value=>value==null?'Unknown':value?'Yes':'No';
const clock=new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',month:'short',day:'numeric',year:'numeric',
  hour:'numeric',minute:'2-digit',second:'2-digit',timeZoneName:'short'});
const when=value=>value?clock.format(new Date(value)):missing;
const url=params=>'/experiments?'+new URLSearchParams({view:'availability',...params});
const tabs=[['results','Results'],['observations','Observations'],['breakdowns','Breakdowns'],['coverage','Coverage'],['rules','Rules']];
const conditions={price_available:'Same price or better',sufficient_depth:'Enough for $25 net',edge_survives:'EV ≥3% after fees',timely:'Result saved within 5 seconds'};
const timingNames={queue_ms:'Queue to claim',dispatch_ms:'Commit to dispatch',upstream_ms:'Dispatch to response',result_ms:'Commit to result'};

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

function controls(data,navigate,setStatus) {
  const header=node('header',undefined,'experiment-header');
  const heading=node('div');
  const run=data.run, active=run&&!run.stopped_at;
  const state=active?'Running':run?'Stopped':'Off';
  heading.append(node('h2','3% After-Fee EV — Availability Study'),
    node('p',state+(run?' · '+when(run.started_at)+(run.stopped_at?' – '+when(run.stopped_at):''):' · Starts with fresh quotes')));
  const bar=node('div',undefined,'workspace-links');
  if (run?.id===data.current?.id) {
    const button=action(active?'Stop study':'Start study',async()=>{
      button.disabled=true;
      setStatus(active?'Stopping the study…':'Starting a new study run…');
      try {
        await readJSON(api,{method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({action:active?'stop':'start',expected_run:run?.id??null})});
        if (button.isConnected) navigate({view:'availability'});
      } catch(error) {
        if (button.isConnected) setStatus('Could not confirm the change. Refresh to check the current run. '+error.message);
      }
    },active?'study-stop':'control-primary');
    bar.append(button);
  } else {
    bar.append(link('Current study',url({}),'research-button'));
  }
  bar.append(action('Refresh',()=>{
    const params=new URLSearchParams(location.search);
    params.delete('through');
    params.delete('page');
    navigate({view:'availability',...Object.fromEntries(params)});
  }));
  header.append(heading,bar);
  if (data.runs.length>1) {
    const period=choose('Study run',data.runs.map(r=>[r.id,when(r.started_at)+(r.stopped_at?' · Stopped':' · Running')]),run.id);
    period.select.onchange=()=>navigate({view:'availability',run:period.select.value});
    header.append(period.label);
  }
  return header;
}

function headline(data) {
  const panel=node('div',undefined,'study-headline');
  const result=node('div');
  result.append(node('strong',rate(data.confirmed,data.total)),
    node('p',count(data.confirmed)+' confirmed / '+count(data.total)+' qualifying observations'));
  const text=node('div');
  text.append(node('p','A fresh exchange book must show the same price or better, enough size to win $25 net and at least 3% EV after fees within 5 seconds.'),
    node('p','All logged quotes count, including pending and inconclusive checks. Quotes may share liquidity. No orders or fills.','experiment-note'));
  panel.append(result,text);
  return panel;
}

function results(data,scope) {
  const states=data.states;
  const location=node('div');
  if (data.selected) {
    location.append(measures([['Selections',data.unique_selections],['Contract sides',data.selections],['Episodes',data.episodes],['Games',data.games],
      ['Outstanding',(states.pending||0)+(states.checking||0)],['Inconclusive',states.inconclusive||0],
      ['Late',states.late||0],['Interrupted',states.interrupted||0],['Stopped',states.stopped||0]]),
      link('Inspect observations',url({...scope,panel:'observations'}),'research-button'));
  } else {
    location.append(node('p',data.total?'No observations match these filters.':
      data.run&&!data.run.stopped_at?'Waiting for a fresh qualifying quote. Check Coverage for any gaps.':
      'Start a run to measure fresh qualifying quotes. The study stays off until you start it.'));
  }
  const sections=[block('Study population',location)];
  if (!data.selected) return sections;
  const checks=Object.entries(conditions).map(([key,label])=>{
    const values=data.conditions[key];
    return [label,...['yes','no','unknown'].map(k=>count(values[k]))];
  });
  sections.push(block('What survived',grid(['Condition','Yes','No','Unknown'],checks),
    node('p','Each condition is measured separately, including on late checks. A missing answer stays unknown.','experiment-note')));
  const list=values=>Object.entries(values).map(([key,n])=>[title(key),count(n),pct(n/data.selected)]);
  sections.push(block('Outcomes',grid(['One per observation','Count','Share'],list(states))));
  if (Object.keys(data.reasons).length) sections.push(block('Reasons',grid(['Primary reason','Count','Share'],list(data.reasons))));
  if (Object.keys(data.flags).length) sections.push(block('Other evidence',grid(['Signals can overlap','Count','Share'],list(data.flags))));
  return sections;
}

function coverage(data) {
  const status=Object.entries(data.health).map(([key,value])=>[laneNames[key]||title(key),title(value)]);
  const timing=Object.entries(timingNames).map(([key,label])=>{
    const t=data.timings[key];
    return [label,count(t.n),latency(t.p50),latency(t.p95)];
  });
  const gaps=data.gaps.length?table(['Source','Coverage gap','From','To','Known missed'],data.gaps.map(g=>[
    title(g.venue),title(g.reason),when(g.started_at),g.ended_at?when(g.ended_at):'Ongoing',g.missed?count(g.missed):'Unknown'])):
    node('p','No coverage gaps recorded for this run.');
  return [block('Source status now',grid(['Source','State'],status),
    link('Open collection settings','/admin?section=operations#collection')),
    block('Run coverage',node('p','Last verifier heartbeat · '+when(data.run?.worker_at)+(data.verifier_overdue?' · Overdue':'')),gaps,
      node('p','Gaps apply to the full run. A REST or stream interruption affects only that feed. Other feeds can still provide valid quotes. Unseen opportunities cannot be counted in the confirmation rate.','experiment-note')),
    block('Verification latency',grid(['Interval','Count','Median','p95'],timing),
      node('p','The clock starts just before commit, so measured delays include the final commit time. Dispatch target is 1 second at p95. Checks saved after 5 seconds are late. Percentiles use nearest rank with both endpoints recorded.','experiment-note'))];
}

function breakdowns(data) {
  if (!data.selected) return [node('p','No observations in this selection.')];
  const dimensions={venue:'Exchange',sport:'Sport',league:'League',family:'Market',line_role:'Exchange line',
    sportsbook_line_role:'Selected sportsbook line',
    odds:'Posted American odds',ev:'Original after-fee EV',kickoff:'Time to kickoff',latency:'Time to result'};
  const panels=Object.entries(dimensions).map(([key,name])=>block(name,grid(['Group','Confirmed','Total','Rate'],
    Object.entries(data.breakdowns[key]).map(([label,value])=>[title(label),count(value.confirmed),
      count(value.total),rate(value.confirmed,value.total)]))));
  panels.unshift(node('p','Main and alternate labels belong to each source. Both sides at the original selected sportsbook must agree. Unknown labels still count in the study.','experiment-note'));
  return panels;
}

function rules(settings) {
  return [block('Qualifying quotes',
    node('p','Kalshi and Polymarket US are checked independently throughout pregame. All supported leagues, both directions and full-game moneylines, spreads and totals are included, across main and alternate lines.'),
    node('p','Posted American odds from −500 through +500 qualify at exactly 3% after-fee EV or higher, before rounding. Thin quotes count. SportsGameOdds provides paired sportsbook prices for the exact selection.'),
    node('p','The smallest legal contract quantity must win at least $25 after fees. EV is expected profit divided by cash committed. The model uses Kalshi direct taker terms and the Polymarket US standard retail fee cap without rebates.')),
    block('Counting and verification',
      node('p','A selection is one game, market, side and exact line. Each exchange contract keeps its own checks. Last and peak EV use the qualifying quote before verification. A below-3% window needs a measured drop and return on the same contract.'),
      node('p','A qualifying episode starts on entry. Changes in price, size, fair probability or economics count separately. Unchanged refreshes do not. Regaining eligibility starts a new episode.'),
      node('p','Only eligible asks at the original price or better count on recheck. A new SportsGameOdds reference can remove the edge even when enough size remains. A short partial book can leave size unknown.'),
      node('p','The study runs until Stop. Starting again creates a separate run. Existing source pauses and collection controls still apply.'),
      details('Saved settings',settings))];
}

function terms(row) {
  const fields=[['After-fee EV','modeled_net_ev',pct],['Profit if won','modeled_win_profit_usd',money],
    ['Best ask','best_price',units],['Posted American odds','posted_odds',signed],['After-fee odds','effective_odds',signed],
    ['At best ask','best_level_quantity',units],['Eligible contracts','available_native_quantity',units],
    ['Required contracts','modeled_native_quantity',units],['Average price','modeled_average_price',units],
    ['Purchase','modeled_purchase_usd',money],['Total fees','modeled_fee_usd',money],['Cash committed','modeled_stake_usd',money],
    ['Fair probability','fair_probability',pct],
    ['Sportsbook','reference_book',v=>v?venue(v):missing],['Expected profit','modeled_expected_profit_usd',money],
    ['Exact EV ratio','modeled_net_ev',v=>v??missing]];
  return grid(['Measure','Original','Verified'],fields.map(([label,key,format])=>[label,...['original','checked'].map(prefix=>{
    const value=format(row[prefix+'_'+key]);
    return key==='available_native_quantity'&&row[prefix+'_availability_is_lower_bound']?'≥ '+value:value;
  })]));
}

function belowWindow(start,end,format) {
  return `Below 3% from ${format(start)} to ${format(end)}`;
}

function requestExplanation(row) {
  if (row.venue!=='polymarket_us') return [];
  if (row.reason==='rate_limited') {
    return [node('p','This earlier result used one label for exchange refusals and local waits. The cause of the cooldown was not recorded separately.','experiment-note')];
  }
  const endpoints={book:'order book',events:'event listing'};
  const stage=endpoints[row.stage];
  const notes=[];
  if (stage) {
    const what=row.reason==='local_cooldown'?`Predict did not send the ${stage} request.`:
      row.reason==='exchange_rate_limited'?`Polymarket US refused the ${stage} request.`:
      `Last exchange step · ${stage}`;
    notes.push(node('p',(row.stage==='events'?'The order book arrived. ':'')+what));
  }
  if (row.cooldown_until) {
    const consumers={dashboard:'Dashboard',checkpoint:'Experiment checkpoint',availability:'Availability study'};
    const source=consumers[row.cooldown_consumer]||missing;
    const endpoint=endpoints[row.cooldown_endpoint]||missing;
    const retry=String(row.cooldown_retry_after??'').slice(0,80);
    notes.push(block('What started the cooldown',pairs({
      'Request':source+' · '+endpoint,
      'Response':row.cooldown_status?'HTTP '+row.cooldown_status:missing,
      'Received':when(row.cooldown_received_at),
      'Exchange wait (Retry-After)':/^\d+$/.test(retry)?retry+' s':retry||missing,
      'Minimum local wait':row.cooldown_backoff_seconds==null?missing:row.cooldown_backoff_seconds+' s',
      'Cooldown until':when(row.cooldown_until),
    })));
  }
  return notes;
}

async function inspect(button,row) {
  const dialog=node('dialog',undefined,'study-detail');
  dialog.setAttribute('aria-labelledby','study-detail-title');
  const heading=node('header',undefined,'experiment-header');
  const name=node('h2','Observation #'+row.id);
  name.id='study-detail-title';
  const close=action('Close',()=>dialog.close());
  heading.append(name,close);
  const evidence=node('div','Reading frozen evidence…','experiment-section');
  const evidenceLabels=[...new Set([row.disposition,row.reason,...(row.flags||[])].filter(Boolean))];
  dialog.append(heading,node('h3',row.game),node('p',[title(row.venue),title(row.family),selection(row)].join(' · ')),
    node('p',evidenceLabels.map(title).join(' · ')),
    ...requestExplanation(row),
    pairs(Object.fromEntries(Object.entries(conditions).map(([key,label])=>[label,verdict(row[key])]))),
    terms(row),node('p','Verified prices with the original fair probability · '+pct(row.original_fair_ev)+' EV'),
    node('p','Original required size is modeled at the posted ask. Verified size uses observed eligible levels. Monetary amounts are rounded for display.','experiment-note'),
    block('Timing',pairs(Object.fromEntries(Object.entries(timingNames).map(([key,label])=>[label,latency(row[key])])))),evidence);
  if (row.below_threshold_at) evidence.before(node('p',belowWindow(row.below_threshold_at,row.detected_at,when)));
  dialog.onclose=()=>{dialog.remove();button.focus();};
  document.body.append(dialog);
  dialog.showModal();
  try {
    const saved=await readJSON(api+'/'+row.id);
    evidence.replaceChildren(node('h3','Frozen evidence'),
      pairs({'Observation revision':saved.revision,'Episode':saved.episode,'Change':title(saved.change_reason),
        'Exchange line':title(row.line_role||'unknown'),'Selected sportsbook line':title(row.sportsbook_line_role||'unknown'),
        'Exchange market':row.market_id,'Outcome':row.outcome_id,'Direction':row.native_side}),
      details('Original and verified sportsbook prices',{original:saved.original.reference,checked:saved.result?.reference}),
      details('Exchange levels, fees and modeled allocations',{original:saved.original.row.liquidity,checked:saved.result?.liquidity,
        levels:saved.result?.book?.levels}),details('Complete observation and verification',saved));
    if (saved.disposition!==row.disposition) evidence.prepend(node('p','The result changed after this report was read. Close and refresh to update the comparison.'));
  } catch {
    evidence.replaceChildren(node('p','Could not read the saved evidence. Close and reopen to retry.'));
  }
}

function filters(data,params,navigate) {
  const form=node('form',undefined,'experiment-filters');
  const field=node('label','Search observations');
  const search=node('input');
  search.type='search';
  search.placeholder='Game, selection or reason';
  search.maxLength=200;
  search.value=params.search||'';
  const icon=node('span',undefined,'control-search');
  icon.append(search);
  field.append(icon);
  const source=choose('Exchange',[['','All exchanges'],...data.settings.venues.map(k=>[k,title(k)])],params.venue);
  const state=choose('Outcome',[['','All outcomes'],...data.dispositions.map(k=>[k,title(k)])],params.disposition);
  const apply=node('button','Apply','control-primary');
  form.append(field,source.label,state.label,apply,link('Reset',url({run:data.run.id,panel:'observations'})));
  form.onsubmit=event=>{
    event.preventDefault();
    const target={view:'availability',run:data.run.id,panel:'observations'};
    if (search.value.trim()) target.search=search.value.trim();
    if (source.select.value) target.venue=source.select.value;
    if (state.select.value) target.disposition=state.select.value;
    navigate(target);
  };
  return form;
}

const shortClock=new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',month:'short',day:'numeric',
  hour:'numeric',minute:'2-digit',second:'2-digit'});
const moment=value=>shortClock.format(new Date(value));
const quantity=(n,single,plural=single+'s')=>count(n)+' '+(n===1?single:plural);
const pickName=row=>selection(row)+(row.family==='moneyline'?' ML':'');
const sideLabel=side=>['yes','no'].includes(side)?side.toUpperCase():side;
const origin=row=>[title(row.venue),sideLabel(row.native_side)].filter(Boolean).join(' · ');
const evText=value=>number(value)>0?'+'+pct(value):pct(value);

function changeText(row) {
  const reason=row.change_reason||'';
  if (reason.startsWith('reentry:')) return 'Qualified again';
  const fields={quantity:['best_level_quantity','Size',units],price:['posted_odds','Odds',signed],
    probability:['fair_probability','Fair chance',pct],economics:['modeled_net_ev','EV',evText]};
  return reason.split('+').map(key=>{
    if (!fields[key]) return title(key);
    const [field,label,format]=fields[key];
    const prior=row.previous?.[field], current=row['original_'+field];
    if (prior==null||current==null||format(prior)===format(current)) return title(key);
    return label+' '+format(prior)+' → '+format(current);
  }).join(' · ');
}

function historyRow(row) {
  const item=node('li',undefined,'study-check');
  const time=stack(moment(row.committed_at),origin(row));
  const change=stack(changeText(row),signed(row.original_posted_odds)+' posted · '+units(row.original_best_level_quantity)+' contracts');
  if (row.below_threshold_at) change.append(node('small','Returned after drop at '+moment(row.below_threshold_at)));
  else if (row.change_reason==='reentry:outside_rule') change.append(node('small','Earlier exit time unavailable'));
  const result=row.disposition==='inconclusive'&&row.reason?title(row.reason):title(row.disposition);
  const ev=stack(evText(row.original_modeled_net_ev)+' → '+evText(row.checked_modeled_net_ev),result);
  const button=action('Inspect #'+row.id,()=>inspect(button,row));
  item.append(time,change,ev,button);
  return item;
}

function historyPanel(group,pinned,navigationSignal) {
  const panel=node('div',undefined,'study-history');
  const counts=Object.entries(group.venues).map(([key,v])=>title(key)+' '+count(v.confirmed)+' / '+count(v.count));
  const changes={quantity:'size',price:'price',probability:'fair probability',economics:'economics'};
  const events=Object.entries(changes).filter(([k])=>group.changes[k]).map(([k,label])=>count(group.changes[k])+' '+label);
  const overview=node('div',undefined,'study-overview');
  overview.append(stack('First seen',moment(group.first_at)),
    stack('Qualifying EV',group.low===group.high?evText(group.high):evText(group.low)+' to '+evText(group.high)),
    stack('First peak · '+title(group.high_venue),moment(group.high_at)),
    stack('Confirmed by exchange',counts.join(' · ')));
  panel.append(overview);
  if (events.length) panel.append(node('p','Changes · '+events.join(' · ')));
  if (group.changes.reentry) {
    panel.append(node('p',quantity(group.changes.reentry,'return to eligibility','returns to eligibility')+' across contracts.'));
    for (const span of group.returns) {
      panel.append(node('p',origin(span)+' · '+belowWindow(span.start,span.end,moment)+' (#'+span.id+')','study-warning'));
    }
    if (group.changes.measured_returns>group.returns.length) panel.append(node('p','Showing the last five windows. All return times are in the history.','experiment-note'));
    if (!group.returns.length) panel.append(node('p','No below-3% window was recorded.','experiment-note'));
  }
  const eventsList=node('ol',undefined,'study-history-list');
  const more=node('div',undefined,'workspace-links');
  const status=node('span');
  status.setAttribute('role','status');
  const load=async page=>{
    button.disabled=true;
    status.textContent='Reading observations…';
    try {
      const query=new URLSearchParams({...pinned,history:group.key,page});
      // Each expansion, next page and retry gets its own deadline.
      const signal=AbortSignal.any([navigationSignal,AbortSignal.timeout(15000)]);
      const response=await readJSON(api+'?'+query,{signal});
      if (navigationSignal.aborted) return;
      const rows=response.rows.map(historyRow);
      eventsList.append(...rows);
      if (page>1) rows[0]?.querySelector('button')?.focus({preventScroll:true});
      button.hidden=!response.has_next;
      button.textContent='Show older observations';
      button.onclick=()=>load(page+1);
      status.textContent=rows.length?count(eventsList.childElementCount)+' of '+count(group.count)+' shown':
        'No matching observations. Refresh to check for updates.';
    } catch {
      if (navigationSignal.aborted) return;
      status.textContent='Could not load observations.';
      button.textContent='Retry';
      button.onclick=()=>load(page);
    } finally {
      button.disabled=false;
    }
  };
  const button=action('Show older observations',()=>load(1));
  more.append(status,button);
  panel.append(node('p','Newest first · Original EV → verified EV · Eastern time','experiment-note'),eventsList,more);
  load(1);
  return panel;
}

function selectionRow(group,pinned,signal) {
  const entry=node('details',undefined,'study-pick');
  const summary=node('summary');
  const heading=node('span',undefined,'study-pick-name');
  heading.append(node('strong',pickName(group)),node('small',group.game),
    node('small',[group.league,...Object.keys(group.venues).map(title)].join(' · ')));
  const metric=(label,primary,secondary)=>{
    const cell=node('span',undefined,'study-metric');
    cell.append(node('small',label),node('strong',primary),node('small',secondary));
    return cell;
  };
  summary.append(heading,
    metric('Confirmed',count(group.confirmed)+' / '+count(group.count),rate(group.confirmed,group.count)),
    metric('Last EV',evText(group.last_ev),signed(group.last_odds)+' posted'),
    metric('Peak EV',evText(group.high),moment(group.high_at)),
    metric('Last seen',moment(group.last_at),quantity(group.count,'observation')));
  entry.append(summary);
  entry.ontoggle=()=>{
    if (entry.open&&entry.childElementCount===1) entry.append(historyPanel(group,pinned,signal));
  };
  return entry;
}

function observations(data,params,navigate,signal) {
  if (!data.run) return [node('p','Start a run to record observations.')];
  const children=[filters(data,params,navigate)];
  const bar=node('div',undefined,'workspace-links study-group-tools');
  const pinned={...params,through:data.through};
  bar.append(node('h3',quantity(data.unique_selections,'selection')+' · '+quantity(data.selected,'observation')));
  if (data.page>1) bar.append(link('Previous',url({...pinned,panel:'observations',page:data.page-1}),'research-button'));
  if (data.has_more_selections) bar.append(link('Next',url({...pinned,panel:'observations',page:data.page+1}),'research-button'));
  if (data.page>1||data.has_more_selections) bar.append(node('span','Page '+data.page));
  if (data.total) bar.append(link('Export CSV',api+'?'+new URLSearchParams({...pinned,export:'1'}),'research-button'));
  children.push(bar);
  if (!data.selection_groups.length) return [...children,node('p','No selections on this page. Reset filters to see the full run.')];
  const list=node('div',undefined,'study-picks');
  list.append(...data.selection_groups.map(group=>selectionRow(group,pinned,signal)));
  children.push(node('p',count(data.confirmed_selections)+' confirmed at least once. Expand a selection for changes and exchange checks. Times are Eastern.','experiment-note'),
    list,
    node('p','CSV includes all matching observations through #'+data.through+'. Pending outcomes can change before export.','experiment-note'));
  return children;
}

export async function showAvailability(root,query,{signal,navigationSignal,navigate,setStatus}) {
  const params={};
  const active=tabs.find(([key])=>key===query.get('panel'))?.[0]||'results';
  for (const key of ['run','venue','search','disposition','page','through']) {
    if (query.get(key)) params[key]=query.get(key);
  }
  if (active!=='observations') {
    delete params.page;
    delete params.through;
  }
  const data=await readJSON(api+'?'+new URLSearchParams(params),{signal});
  if (signal.aborted) return;
  setStatus();
  if (data.run) params.run=data.run.id;
  delete params.page;
  const pinned=params.through;
  delete params.through;
  const nav=node('nav',undefined,'experiment-nav');
  nav.setAttribute('aria-label','Availability study');
  for (const [key,label] of tabs) {
    const tab=link(label,url({...params,panel:key}));
    if (key===active) tab.setAttribute('aria-current','page');
    nav.append(tab);
  }
  const body=node('div',undefined,'experiment-content experiment-analytics');
  if (data.verifier_overdue||data.gaps.some(g=>!g.ended_at)||(data.run?.pressure&&!data.run.stopped_at)) {
    body.append(link(data.verifier_overdue?'Verifier overdue · view coverage':'Coverage interrupted · view gaps',
      url({...params,panel:'coverage'}),'study-warning'));
  }
  if (pinned) body.append(node('p','Showing observations through #'+pinned+'. Refresh for the latest quotes.'));
  if (data.run&&(params.search||params.venue||params.disposition)) {
    const subset=node('p','Filtered results · '+data.selected_confirmed+' confirmed / '+data.selected+' matching observations. ');
    subset.append(link('Show full run',url({run:data.run.id,panel:active})));
    body.append(subset);
  }
  const content={results:()=>results(data,params),observations:()=>observations(data,params,navigate,navigationSignal),
    breakdowns:()=>breakdowns(data),coverage:()=>coverage(data),rules:()=>rules(data.settings)};
  body.append(...content[active]());
  const layout=node('div',undefined,'experiment-study');
  layout.append(nav,body);
  const pane=node('section',undefined,'availability-study');
  pane.append(controls(data,navigate,setStatus),headline(data),
    node('p','Pregame · −500 to +500 posted · Kalshi and Polymarket US vs SportsGameOdds · Read '+when(data.as_of),'experiment-note'),layout);
  root.replaceChildren(pane);
}
