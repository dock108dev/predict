// One selected saved occurrence. No verification or live price reads here.
import {money,node,orderedEvents,pct,link} from './workspace-ui.js';
import {fairOdds,number,venue,readable} from './workspace-format.js';
import {quoteContext} from './dashboard-price-evidence.js';
import {comparison,mainLabel,pick} from './main-first.js';
import {bookPrices,fairDetails,pairPanel,strip} from './price-pair.js';

const basis=value=>number(value)==null?null:number(value)>0&&number(value)<.00005?'<0.01%':pct(value);
const note=text=>node('p',text,'experiment-note');
const cash=value=>number(value)==null?null:(number(value)>0?'+':'')+money(value);
const quantity=value=>number(value)?.toLocaleString('en-US',{maximumFractionDigits:6});
const compact=time=>time&&Number.isFinite(Date.parse(time))?new Date(time).toISOString().slice(0,19).replace('T',' · '):'Time not recorded';
const grade=row=>({pending:'Pending',unresolved:'Unresolved',win:'Win',loss:'Loss',push:'Push',void:'Void'})[row.grade_state]||'Awaiting grade';
const grades=row=>row.grade_history||row.grades||[];
const checked=row=>row.conclusive??(['confirmed','price_moved','insufficient_depth','edge_below_threshold'].includes(row.disposition)&&
  (row.paper_status==='filled'||Boolean((row.exchange_sent_at||row.sent_at)&&row.sportsbook_requested_at)));
const gradeText=row=>(grades(row).length>1?'Corrected · ':'')+grade(row);
function action(label,handler) {
  const button=node('button',label);
  button.type='button';
  button.onclick=handler;
  return button;
}
function modal(title,record,build) {
  const dialog=node('dialog',undefined,'paper-dialog');
  dialog.setAttribute('aria-labelledby','receipt-title');
  const head=node('header'),heading=node('h2',title);
  heading.id='receipt-title';
  head.append(heading,action('Close',()=>dialog.close()));
  dialog.append(head,note(record.name+' · '+pick(record.identity)+' · '+compact(record.at)+' UTC'));
  build(dialog);
  document.body.append(dialog);
  dialog.onclose=()=>dialog.remove();
  dialog.showModal();
}

function timeline(r,tools,body) {
  const {row,decision,revision:v,item}=r;
  const entries=[];
  const add=(at,label,status)=>entries.push([at,label,status]);
  for (const change of item?.revisions||[]) {
    const other=change.id!==v.id;
    const excluded=item.matching_revision_ids&&!item.matching_revision_ids.includes(change.id);
    add(change.observed_at,other?'Other revision'+(excluded?' · Outside filters':''):'Offer observed',
      [fairOdds(change.price),change.markets.ev!=null&&pct(change.markets.ev)+' EV',change.status&&tools.title(change.status)].filter(Boolean).join(' · '));
    for (const [cause,at] of Object.entries(change.admission_faults||{})) add(at,'Admission delayed',mainLabel(cause,tools.title));
    if (other) for (const prior of change.attempts) add(prior.persisted_at,'Other revision · Check saved',tools.title(prior.outcome));
    add(change.closed_at,'Revision ended',tools.title(change.close_reason));
  }
  if (!v) for (const [cause,at] of Object.entries(row.admission_faults||{})) add(at,'Admission delayed',mainLabel(cause,tools.title));
  if (!v) add(row.market_observed_at||row.detected_at,'Offer observed',row.original_posted_odds);
  add(v?.received_at||row.original_received_at,'Exchange receipt',venue(r.identity.venue));
  const proof=v?.corroboration||row.corroboration;
  add(proof?.observed_at,'Ordinary collection',proof?.exchange_only?'Price and size repeated':'Terms repeated');
  add(decision?.cutoff,'Decision cutoff');
  for (const a of r.members||[row]) {
    const tag=r.members?.length>1?pick(a)+' · ':'';
    add(a.committed_at,tag+'Admitted for checks');
    add(a.exchange_sent_at||a.sent_at,tag+venue(a.venue)+' requested');
    const exchange=a.exchange_reason||a.exchange_disposition;
    const sportsbook=a.sportsbook_delay||a.sportsbook_reason||a.sportsbook_status;
    add(a.exchange_response_at,tag+venue(a.venue)+' replied',exchange&&tools.title(exchange));
    add(a.sportsbook_requested_at,tag+'SportsGameOdds requested');
    add(a.sportsbook_received_at,tag+'SportsGameOdds replied',sportsbook&&tools.title(sportsbook));
    add(a.persisted_at,tag+'Check saved',mainLabel(a.reason||a.disposition,tools.title));
  }
  if (decision) {
    // The decision is saved after all members finish. A member's persisted_at
    // is its own verdict clock, never a synthetic group decision timestamp.
    body.append(note('Decision · '+mainLabel(decision.reason,tools.title)));
  }
  add(row.paper_claimed_at,'Selected for execution');
  add(row.execution_requested_at,'Execution book requested');
  add(row.execution_received_at,'Execution book received',row.execution_posted_odds);
  add(row.paper_finished_at,row.paper_status==='filled'?'Simulated fill':tools.title(row.paper_status),row.paper_status==='filled'?money(row.execution_modeled_stake_usd)+' risk':mainLabel(row.paper_reason,tools.title));
  grades(row).forEach(({grade:g,recorded_at},i)=>add(recorded_at,i?'Correction':'Original grade',[tools.title(g.state),cash(g.pnl_usd)].filter(Boolean).join(' · ')));
  if (!grades(row).length) add(row.grade_observed_at,'Grade received',gradeText(row));
  body.append(orderedEvents(entries));
  if (v) {
    const m=v.markets;
    if (m.rule_id!=null) body.append(note('Local validation · '+tools.title(m.local)+' · Rule version '+m.rule_id));
    if (v.quantity!=null) body.append(note('At best ask · '+quantity(v.quantity)+' contracts'));
    if (item.range_gap_revision_id===v.id) body.append(note('Purchase-range gap · '+mainLabel(item.range_gap_reason,tools.title)));
  }
  if (r.gap) body.append(note('Coverage was interrupted in this date range. See Support for measured and unknown gaps.'));
  if (v&&tools.panel==='offers') body.append(link('All revisions of this line',tools.url({panel:'audit',offer:v.offer_id,selected:r.key,cut:tools.cut})));
  if (row.id) {
    const detail=node('details');
    detail.append(node('summary','Price and size by stage'),tools.terms(row));
    body.append(detail);
  }
  body.append(tools.support('Open exact record in Support',row.id?{observation:row.id}:{revision:v.id}));
}

function receipt(r,tools,body) {
  const a=r.row,m=r.revision?.markets||a.markets;
  const risk=a.missing_terms?null:a.execution_modeled_stake_usd;
  const expected=a.missing_terms?null:a.execution_modeled_expected_profit_usd;
  const decisive=['win','loss'].includes(a.grade_state);
  const score=a.grade_away_score==null||a.grade_home_score==null?null:a.grade_away_score+'–'+a.grade_home_score;
  body.append(node('h3',venue(a.venue)+' · '+gradeText(a)),note('Filled '+tools.when(a.paper_finished_at)));
  const fields=node('dl',undefined,'receipt-fields');
  for (const [name,value] of [
    ['Average price',a.execution_modeled_average_price&&money(a.execution_modeled_average_price)],
    ['After fees',a.execution_effective_odds],['Contracts',quantity(a.execution_modeled_native_quantity)],
    ['Purchase',a.execution_modeled_purchase_usd!=null&&money(a.execution_modeled_purchase_usd)],
    [a.venue==='kalshi'?'Modeled fee ceiling':'Modeled fees',a.execution_modeled_fee_usd!=null&&money(a.execution_modeled_fee_usd)],
    ['Total risk',risk!=null&&money(risk)],['Expected profit',cash(expected)],
    ['Score · away–home',score],['Realized profit',cash(a.grade_pnl_usd)],
    ['Actual − expected',decisive&&(cash(a.grade_difference_usd)??(number(a.grade_pnl_usd)!=null&&number(expected)!=null&&cash(number(a.grade_pnl_usd)-number(expected))))],
  ]) {
    if (!value) continue;
    const cell=node('div');
    cell.append(node('dt',name),node('dd',value));
    fields.append(cell);
  }
  body.append(fields);
  if (a.missing_terms) body.append(note('The saved execution evidence is incomplete.'));
  if (!decisive) body.append(note(['push','void'].includes(a.grade_state)?'Excluded from comparable wins and losses.':a.grade_reason?tools.title(a.grade_reason):'Awaiting a matching final result.'));
  if (m?.cost!=null) body.append(node('h3','Why the amounts differ'),note('Markets modeled '+(m.quantity!=null?quantity(m.quantity)+' contracts for ':'')+money(m.cost)+' to target '+money(m.target_profit_usd??25)+' profit. Paper Trading sized the fill for '+(risk==null?'the saved risk limit':money(risk)+' of risk including fees')+'.'));
  if (r.decision?.candidates) body.append(node('h3','Lines at the decision'),comparison(r.decision,tools,r.rules));
}

function priceCards(r,tools,body) {
  const {row:a,revision:v,identity:id}=r;
  const saved=stage=>a[stage+'_reference']||(a[stage+'_reference_book']?{
    book:a[stage+'_reference_book'],probability:a[stage+'_fair_probability'],selected_outcome:id.side,
    prices:a[stage+'_input_prices']||[],
  }:null);
  const original=a.original_reference||v?.reference||saved('original');
  const reply=saved('checked');
  const verified=checked(a);
  const ref=verified&&reply?.book?reply:original;
  const cards=node('div',undefined,'reading-prices');
  const quote=node('section',undefined,'pair-panel');
  const heading=node('div',undefined,'pair-heading');
  const m=v?.markets||a.markets;
  const risk=verified?a.checked_modeled_stake_usd:a.original_modeled_stake_usd??v?.terms?.modeled_stake_usd;
  const observed=a.original_modeled_net_ev??v?.terms?.modeled_net_ev;
  const posted=verified?a.checked_posted_odds??fairOdds(a.checked_best_price):a.original_posted_odds??fairOdds(v?.price);
  const effective=verified?a.checked_effective_odds:a.original_effective_odds??v?.terms?.effective_odds;
  const ev=verified?a.checked_modeled_net_ev:observed;
  heading.append(node('strong',venue(id.venue)),node('small',risk!=null?money(risk)+' risk':verified?'Independent check':'Observation'));
  quote.append(heading);
  if (posted||effective||ev!=null) quote.append(strip([['Posted',posted],['After fees',effective],[verified?'Checked EV':'Observed EV',basis(ev)]]));
  if (m?.ev!=null) quote.append(node('small','Markets · '+basis(m.ev)+' EV at '+money(m.target_profit_usd??25)+' target'));
  if (!verified&&m?.effective_odds&&effective==null) quote.append(node('small','After fees at target · '+m.effective_odds));
  if (!posted&&!effective&&ev==null&&m?.ev==null) quote.append(note('No exchange price retained.'));
  cards.append(quote);
  if (ref?.book) cards.append(pairPanel(ref,id,ref===reply?'Recheck':'Original',false));
  body.append(cards);
  const priceKey=value=>bookPrices(value,id).prices.find(p=>p.selected);
  if (original?.book&&reply?.book) {
    const first=priceKey(original),last=priceKey(reply);
    const describe=p=>[venue(p.book),p.take?.price_american,p.opposite?.price_american].filter(Boolean).join(' ');
    if (describe(first)!==describe(last)) body.append(note('Sportsbook changed · '+describe(first)+' → '+describe(last)));
  } else if (original?.book&&a.sportsbook_requested_at) body.append(note('No complete sportsbook pair returned on recheck.'));
  if (!reply?.book&&a.sportsbook_attempted_prices?.length) {
    const partial=a.sportsbook_attempted_prices.map(q=>[venue(q.venue),pick({...id,...q,selection_label:null}),q.price_american].filter(Boolean).join(' '));
    body.append(note('Partial sportsbook reply · '+partial.join(' / ')));
  }
  if (a.original_posted_odds&&a.checked_posted_odds&&a.original_posted_odds!==a.checked_posted_odds) {
    body.append(note('Posted price changed · '+a.original_posted_odds+' → '+a.checked_posted_odds));
  }
  if (verified&&a.original_effective_odds&&a.checked_effective_odds&&a.original_effective_odds!==a.checked_effective_odds) {
    body.append(note('After fees changed · '+a.original_effective_odds+' → '+a.checked_effective_odds));
  }
  const sources=[['Original',original,id],['Independent reply',reply,id]];
  for (const c of r.decision?.candidates||[]) {
    if (String(c.observation_id)===String(a.id)) continue;
    for (const [label,ref] of [['observed',c.original_reference],['recheck',c.checked_reference]]) {
      if (ref?.book) sources.push([pick(c)+' · '+label,ref,c]);
    }
  }
  return sources.filter(([,ref])=>ref?.book);
}

function explanation(r,tools) {
  const {row:a,decision:d,rules,revision:v}=r;
  const blocked=d?.reason==='comparison_incomplete';
  const failed=r.outcome==='execution_failed'||a.paper_status==='unfilled';
  const minimum=rules?.minimum_ev_bps!=null?pct(rules.minimum_ev_bps/10000):null;
  const edge=checked(a)&&a.checked_modeled_net_ev!=null?pct(a.checked_modeled_net_ev):null;
  const cause=r.reason||a.paper_reason||d?.reason||a.reason;
  if (failed) return 'Verification passed. Execution failed · '+mainLabel(a.paper_reason||cause,tools.title);
  if (blocked) return 'Incomplete comparison · No trade could be selected.';
  if (a.paper_status==='filled') {
    const score=a.grade_away_score!=null&&a.grade_home_score!=null?' · '+a.grade_away_score+'–'+a.grade_home_score+' away–home':'';
    return gradeText(a)+score+' · '+pick(r.identity)+(edge&&minimum?' qualified at '+edge+' EV against a '+minimum+' minimum.':' · Simulated fill');
  }
  if (r.outcome==='execution_pending') return 'Selected · Waiting for a fresh execution book.';
  if (r.outcome==='unselected') return 'Qualified but unselected · '+mainLabel(cause,tools.title);
  if (edge&&minimum&&a.original_modeled_net_ev!=null) return 'Observed EV '+pct(a.original_modeled_net_ev)+' → checked '+edge+' · Minimum '+minimum+' · '+mainLabel(cause,tools.title);
  if (!a.id&&v&&/expired|purchase_closed|kickoff/.test(v.close_reason||cause)) return 'Expired before a fresh request · '+tools.title(v.close_reason||cause);
  return mainLabel(cause,tools.title);
}

function detail(r,tools,pane) {
  const {identity:id,row:a,decision:d,revision:v}=r;
  const filled=a.paper_status==='filled';
  const heading=node('header');
  const title=node('div');
  title.append(node('h2',r.name),note(quoteContext(id)+' · '+pick(id)+' · '+venue(id.venue)));
  heading.append(title,badge(r));
  pane.append(heading,node('h3',explanation(r,tools)));
  if (filled&&a.missing_terms) pane.append(note('Missing execution evidence · Risk and profit are unresolved.'));
  if (filled&&!a.missing_terms) {
    const values=strip([['Risk',a.execution_modeled_stake_usd==null?null:money(a.execution_modeled_stake_usd)],
      ['Expected',cash(a.execution_modeled_expected_profit_usd)],['Realized',cash(a.grade_pnl_usd)??grade(a)]]);
    values.classList.add('trade-money');
    if (number(a.grade_pnl_usd)<0) values.classList.add('negative');
    pane.append(values);
  }
  if (d) pane.append(comparison(d,tools,r.rules,r.delays));
  if (v?.markets.local&&v.markets.local!=='consistent') pane.append(note('Local validation · '+tools.title(v.markets.local)));
  const refs=priceCards(r,tools,pane);
  const actions=node('footer');
  if (refs.length) actions.append(action('Fair odds',()=>modal('How fair odds were calculated',r,body=>{
    for (const [stage,ref,identity] of refs) body.append(fairDetails(ref,identity,stage));
  })));
  if (filled) actions.append(action('Trade details',()=>modal('Simulated trade',r,body=>receipt(r,tools,body))));
  actions.append(action('Timeline',()=>modal('Timeline',r,body=>timeline(r,tools,body))));
  if (v&&a.id) actions.append(link('Game decisions',tools.url({panel:'decisions',game:r.game,selected:d?.anchor_id||a.id,cut:tools.cut})));
  if (filled&&tools.panel!=='trades') actions.append(link('View trade',tools.url({panel:['win','loss','push','void'].includes(a.grade_state)?'settled':'active',game:r.game,selected:a.id,cut:tools.cut})));
  pane.append(actions);
}

function badge(r) {
  const status=node('span',r.status,'reader-badge');
  status.dataset.outcome=r.outcome;
  return status;
}

function entry(r,tools) {
  const {row:a,revision:v,identity:id}=r;
  const button=action('',()=>{});
  button.dataset.key=r.key;
  button.className='reader-entry '+r.style;
  button.setAttribute('aria-controls','reading-pane');
  button.setAttribute('aria-pressed','false');
  const line=node('span',undefined,'entry-line');
  line.append(node('strong',pick(id)),badge(r));
  const observed=a.original_modeled_net_ev??v?.terms?.modeled_net_ev;
  const evs=[];
  if (observed!=null) evs.push(basis(observed)+' observed');
  if (checked(a)&&a.checked_modeled_net_ev!=null) evs.push(basis(a.checked_modeled_net_ev)+' checked');
  else if (a.both) evs.push('Both sent · No verdict');
  else if (a.exchange_sent_at||a.sent_at) evs.push('Exchange only');
  else if (a.sportsbook_requested_at) evs.push('Sportsbook only');
  else if (v?.markets.local==='consistent') evs.push('Local only');
  button.append(line,node('small',[venue(id.venue),tools.title(id.line_role),tools.title(id.family),readable(id.period)].filter(Boolean).join(' · ')),
    node('small',compact(r.at)+(r.duplicate?' · Attempt '+r.duplicate:'')));
  if (evs.length) button.append(node('small',evs.join(' · ')));
  if (r.extra) button.append(node('small',r.extra));
  if (a.paper_status==='filled') button.append(node('small',[gradeText(a),cash(a.grade_pnl_usd)].filter(Boolean).join(' · ')));
  return button;
}

export function offers(ledger,tools) {
  const records=[];
  for (const item of ledger.rows) {
    const matching=item.revisions.filter(v=>!item.matching_revision_ids||item.matching_revision_ids.includes(v.id));
    for (const v of matching.slice().reverse()) {
      for (const a of (v.attempts.length?v.attempts.slice().reverse():[{}])) {
        const outcome=a.outcome||(/expired|kickoff/.test(v.close_reason||v.status)?'expired':v.markets.exclusion?'screened_out':v===matching.at(-1)&&!item.filled?item.outcome:v.status);
        const decision=ledger.decisions[a.episode];
        const reason=a.explanation||v.markets.exclusion||(v===matching.at(-1)&&!item.filled?item.reason:v.status);
        const extra=[];
        if (v.markets.local==='consistent'&&!a.id) extra.push('Local check passed');
        if (outcome==='screened_out') extra.push('No check expected');
        if (outcome==='unselected'&&reason==='highest_main_ev'&&v.role==='alternate') extra.push('A verified main took priority');
        if (!a.conclusive&&item.verified&&v===matching.at(-1)&&(!v.attempts.length||v.attempts.at(-1)===a)) extra.push('Earlier conclusive check');
        if (ledger.panel==='audit') extra.push('Furthest stage in interval · '+tools.stage(item,matching));
        if (!a.id&&reason) extra.push(mainLabel(reason,tools.title));
        if (!v.purchase_range&&v.terms?.reason&&v.terms.reason!==reason) extra.push(mainLabel(v.terms.reason,tools.title));
        if (ledger.filters.sort==='ev') extra.push('Markets EV '+pct(v.markets.ev));
        records.push({key:v.id+'.'+(a.id||'0'),style:'market-interval',identity:{...item,...v,line_role:v.role||item.line_role},
          game:item.game,name:item.name,at:a.committed_at||v.observed_at,item,revision:v,row:a,decision,reason,outcome,
          status:tools.outcomes[outcome]||tools.title(outcome),rules:v.markets.rules,extra:extra.join(' · ')});
      }
    }
  }
  return records;
}

export function observation(row,tools,decision) {
  const d=decision?.comparison||row.main_decision;
  const outcome=row.paper_status==='unfilled'?'execution_failed':d?.reason==='comparison_incomplete'?'blocked':
    d?.winner&&['waiting','checking'].includes(row.paper_status)?'execution_pending':
    row.paper_status==='abstained'?'skipped':row.paper_status||decision?.status;
  return {key:String(row.id),row,decision:d,identity:row,game:row.canonical_game_id,name:row.game,
    rules:row.paper_rules||decision?.rules,style:decision?'paper-decision':'portfolio-trade',
    delays:decision?.sportsbook_delays,members:decision?.members,
    at:decision?decision.committed_at||d?.cutoff:row.paper_finished_at,
    status:outcome==='filled'?'Filled':outcome==='execution_pending'?'Selected':tools.title(outcome),outcome};
}

export function reader(records,tools,label) {
  const shell=node('div',undefined,'paper-reader');
  const list=node('section',undefined,'reader-list');
  const pane=node('section',undefined,'reading-pane');
  pane.id='reading-pane';
  pane.tabIndex=-1;
  pane.setAttribute('aria-label','Selected record');
  list.append(node('h3',label+' · UTC'));
  const groups=new Map(),buttons=new Map(),repeats=new Map();
  for (const r of records) {
    const key=JSON.stringify([r.game||r.key,r.identity.kickoff]);
    if (!groups.has(key)) {
      const group=node('section');
      const head=node('header');
      const context=r.identity.league?quoteContext(r.identity).split(' · ').slice(0,2).join(' · '):
        (r.identity.sport?tools.title(r.identity.sport)+' · League not recorded':'Sport and league not recorded');
      head.append(node('strong',r.name),node('small',context+(r.identity.kickoff?' · Starts '+compact(r.identity.kickoff):'')));
      group.append(head);
      groups.set(key,group);
      list.append(group);
    }
    const repeated=key+pick(r.identity)+compact(r.at);
    if (repeats.has(repeated)) r.duplicate=repeats.get(repeated)+1;
    repeats.set(repeated,r.duplicate||1);
    r.gap=tools.gap;
    const button=entry(r,tools);
    button.setAttribute('aria-label',r.name+' · '+quoteContext(r.identity)+' · '+[...button.children].map(el=>el.className==='entry-line'?pick(r.identity)+' · '+r.status:el.textContent).join(' · '));
    button.onclick=()=>select(r,true);
    buttons.set(r.key,button);
    groups.get(key).append(button);
  }
  function select(record,explicit=false) {
    if (explicit) tools.select(record.key);
    for (const [key,button] of buttons) button.setAttribute('aria-pressed',String(key===record?.key));
    shell.classList.toggle('reading',Boolean(record));
    pane.replaceChildren();
    if (!record) {
      pane.append(note('Select a record to see its prices and outcome.'));
      return;
    }
    const back=action('← All '+tools.panel,()=>{
      tools.back();
      shell.classList.remove('reading');
      buttons.get(record.key).focus({preventScroll:true});
    });
    back.className='return-list';
    if (tools.panel!=='results') pane.append(back);
    detail(record,tools,pane);
    pane.scrollTop=0;
    if (explicit&&matchMedia('(max-width: 800px)').matches) {
      pane.focus({preventScroll:true});
      pane.scrollIntoView({block:'start'});
    }
  }
  shell.append(list,pane);
  const narrow=matchMedia('(max-width:800px)');
  narrow.addEventListener('change',()=>{
    if (!shell.classList.contains('reading')) return;
    if (narrow.matches&&list.contains(document.activeElement)) pane.focus({preventScroll:true});
    if (!narrow.matches&&document.activeElement.classList.contains('return-list')) list.querySelector('[aria-pressed=true]')?.focus();
  },{signal:tools.signal});
  const selected=records.find(r=>r.key===tools.selected);
  if (tools.selected&&!selected) shell.prepend(node('p','The exact record is no longer in this selection. Check the dates or filters.','study-warning'));
  select(selected);
  return shell;
}
