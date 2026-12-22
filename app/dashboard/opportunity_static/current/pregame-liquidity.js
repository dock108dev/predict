import {ratio} from './pregame-prices.js';
import {ageNode} from './board-elements.js';
import {fairOdds,priceWithAmerican} from './workspace-format.js';

const node=(tag,text,cls)=>{
  const element=document.createElement(tag);
  if(text!==undefined)element.textContent=text;
  if(cls)element.className=cls;
  return element;
};
const shown=(value,format)=>value!=null&&Number.isFinite(ratio(value))?format(ratio(value)):null;
const money=(value,digits=2)=>shown(value,n=>n.toLocaleString('en-US',{style:'currency',currency:'USD',minimumFractionDigits:2,maximumFractionDigits:digits}));
const percent=value=>shown(value,n=>(n>0?'+':'')+(100*n).toFixed(2)+'%');
const price=(value,book)=>shown(value,n=>{
  if(book==='novig')return priceWithAmerican(value,'probability',null,book);
  const american=fairOdds(value);
  return (100*n).toFixed(2)+'¢'+(american?` (${american})`:'');
});
const labels={
  full_size:'Full size', partial_size:'Partial size', confirmed_empty:'No displayed size',
  empty:'No displayed size', price_above_limit:'Price above limit', above_limit:'Price above limit',
  below_ev_floor:'Below EV floor',
  unknown:'Depth unknown'
};
const reasons={
  book_unobserved:'No matching book has been collected.',
  native_book_unverified:'A current matching book has not been verified.',
  book_time_unverified:'The book’s validity could not be verified.',
  stale_book:'The last matching book is stale.',
  reference_stale:'The fair-price reference is stale.',
  reference_withdrawn:'A sportsbook price or game schedule changed after this calculation.',
  reference_revision_changed:'A new fair-price reference is awaiting a depth calculation.',
  depth_reference_unavailable:'An exact sportsbook reference is unavailable.',
  native_observation_superseded:'The saved book has been superseded.',
  native_identity_changed:'The latest book identifies a different instrument or settlement.',
  native_market_withdrawn:'The venue withdrew the book.',
  native_market_halted:'The venue halted the book.',
  native_identity_expired:'The exact market identity is no longer current.',
  native_game_started:'This game is outside the pregame window.',
  native_schedule_changed:'The schedule changed. Wait for the venue to confirm the new kickoff.',
  fee_mode_changed:'The saved calculation used a different fee setting.',
  identity_revision_changed:'The contract changed since the book was collected.',
  native_identity_unmatched:'The exact venue contract is unverified.',
  source_paused:'The source is paused.',
  truncated:'The public book retains only the displayed levels.',
  fee_schedule_unverified:'The applicable fee schedule is unverified.',
  fee_cutover_time_unverified:'The venue has not confirmed the fee transition time.',
  fee_rounding_ambiguous:'The available levels do not establish exact per-fill fees.',
  prophetx_account_fee_schedule_unverified:'The ProphetX account fee schedule is unverified.',
  timeout:'The venue response did not arrive in time.',
  unavailable:'The venue book was unavailable.',
  throttled:'The venue throttled the book request.',
};

function statusText(depth){
  const state=depth.status==='unknown'&&depth.size_status&&depth.size_status!=='unknown'?depth.size_status:depth.status;
  const status=labels[state]||(depth.available_purchase_usd!=null?'Displayed depth':labels.unknown);
  const ev=percent(depth.modeled_net_ev);
  const at=money(depth.modeled_stake_usd);
  if(ev&&at)return `${status} · ${depth.status==='unknown'?'Observed size ':''}${ev} at ${at} · ${depthFeeAssumption(depth)}`;
  return status;
}

export function depthFeeAssumption(depth){
  if(depth.fee_mode?.enabled===false)return 'Fees excluded';
  return depth.fee_mode?.enabled===true&&money(depth.modeled_fee_usd)!==null?'Fees included':'Fees unverified';
}

export function modeledSizeSummary(depth,book){
  const requested=money(depth.intended_stake_usd||depth.requested_stake_usd);
  const supported=money(depth.modeled_stake_usd);
  const average=price(depth.modeled_average_price,book);
  if(supported!==null&&['full_size','partial_size'].includes(depth.size_status||depth.status)){
    return [requested?`${supported} of ${requested} modeled`:supported+' modeled',average&&`${average} average buy price`].filter(Boolean).join(' · ');
  }
  return labels[depth.size_status||depth.status]||'Depth unknown';
}

export function bookValidity(depth,evidence){
  return [depth?.valid_until,depth?.book_valid_until,evidence?.valid_until].reduce((first,value)=>{
    const time=Date.parse(value);
    return Number.isFinite(time)&&(!first||time<Date.parse(first))?value:first;
  },null);
}

export function modeledCashflowRows(depth,book){
  const assumption=depthFeeAssumption(depth);
  const modeledFee=money(depth.modeled_fee_usd),feeLower=money(depth.fee_lower_bound_usd);
  const entryFee=money(depth.modeled_entry_fee_usd);
  const applied=assumption==='Fees included';
  const fee=applied&&depth.fee_is_upper_bound?(feeLower&&feeLower!==modeledFee?
    feeLower+' to '+modeledFee:'Up to '+modeledFee):modeledFee;
  const cashTreatment=applied&&entryFee?`${entryFee} entry fee included`:assumption;
  const returnTreatment=applied&&ratio(depth.modeled_fee_usd)>0?`${fee} in fees included`:assumption;
  const evTreatment=applied&&ratio(depth.modeled_fee_usd)>0?
    `${assumption} (${[entryFee&&`${entryFee} entry`,`${fee} total on a win`].filter(Boolean).join(', ')})`:assumption;
  const evLabel=assumption==='Fees excluded'?'Modeled EV before fees':
    applied?'Modeled EV after fees':'Modeled EV (fees unverified)';
  const withTreatment=(value,treatment)=>value===null?null:`${value} · ${treatment}`;
  const quantity=depth.quantity_unit==='usd_stake'?money(depth.modeled_native_quantity):
    shown(depth.modeled_native_quantity,n=>n.toLocaleString('en-US',{maximumFractionDigits:6})+' native units');
  return [
    [depth.price_model?'Required capital':'Supported cash budget',withTreatment(money(depth.modeled_stake_usd),cashTreatment)],
    ['Modeled purchase',money(depth.modeled_purchase_usd)],
    [depth.price_model?'Required quantity':'Modeled fill quantity',quantity],
    ['Modeled average buy price',price(depth.modeled_average_price,book)],
    ['Modeled fee',applied?fee:depth.fee_mode?assumption:null],
    ['Modeled win profit',withTreatment(money(depth.modeled_win_profit_usd),returnTreatment)],
    [evLabel,withTreatment(percent(depth.modeled_net_ev),evTreatment)],
  ];
}

export function liquidityBadge(row){
  const depth=row.liquidity;
  if(!depth)return null;
  const section=node('small',row.liquidity_book_inactive?'Depth unknown':statusText(depth),'liquidity-badge');
  section.dataset.depthStatus=row.liquidity_book_inactive?'unknown':depth.status||'unknown';
  const best=money(depth.best_level_purchase_usd,5),available=money(depth.available_purchase_usd,best?5:2);
  if(best&&!row.liquidity_book_inactive)section.append(node('span',`${best} at posted price`));
  if(available&&!row.liquidity_book_inactive&&(!best||best!==available||depth.availability_is_lower_bound)){
    const range=best?' across displayed levels':' available';
    section.append(node('span',`${depth.availability_is_lower_bound?'At least ':''}${available}${range}`));
  }
  return section;
}

export function dashboardAmountDetails(row, now){
  return liquidityDetails(row, {dashboard:true, now, audit:false});
}

export function liquidityDetails(row,{saved=false,dashboard=false,now=Date.now(),audit=true}={}){
  const depth=row.liquidity;
  if(!depth)return null;
  const section=node('section',undefined,'liquidity-details');
  const target=money(depth.intended_stake_usd||depth.requested_stake_usd);
  const current=dashboard&&row.preview_offer&&!row.liquidity_book_inactive;
  section.append(node('h3',dashboard?'Size at displayed odds':
    target?(saved?'Saved liquidity at ':'Liquidity at ')+target:saved?'Saved liquidity':'Liquidity'));
  if(!saved&&!dashboard)section.append(liquidityBadge(row));
  const rows=node('dl');
  const add=(label,value)=>{
    if(value===null||value===undefined||value==='')return;
    const cell=node('dd');
    cell.append(value);
    rows.append(node('dt',label),cell);
  };
  if(dashboard){
    add('Requested cash budget',target);
    if(!current){
      section.append(node('p','Current size unavailable'),rows);
      if(depth.reason)section.append(node('p',reasons[depth.reason]||depth.reason.replaceAll('_',' '),'comparison-context'));
      return section;
    }
    const shortfall=ratio(depth.unfilled_stake_usd);
    add('Size status',labels[depth.size_status]||labels.unknown);
    add('Unfilled budget',shortfall>0&&shortfall<.01?'<$0.01':money(depth.unfilled_stake_usd));
    if(depth.modeled_stake_usd==null){
      add('Supported cash budget','Unavailable');
      add('Displayed purchase amount',money(depth.available_purchase_usd));
    }
  }
  for(const [label,value] of modeledCashflowRows(depth,row.venue))add(saved&&label==='Supported cash budget'?'Earlier modeled cash':label,value);
  if(dashboard){
    add('Modeled net payout on a win',money(depth.modeled_win_receipt_usd));
    add('Modeled loss',money(depth.modeled_loss_usd));
    if(depth.modeled_net_ev==null)add('Modeled EV','Unavailable');
  }
  if(saved){
    add('Earlier displayed cost at posted price',money(depth.best_level_purchase_usd,5));
    const available=money(depth.available_purchase_usd,5);
    add('Earlier displayed cost across levels',available&&`${depth.availability_is_lower_bound?'At least ':''}${available}`);
  }else if(!row.liquidity_book_inactive&&depth.best_level_quantity!=null&&depth.quantity_unit!=='usd_stake'){
    add('Contracts at posted price',ratio(depth.best_level_quantity).toLocaleString('en-US',{maximumFractionDigits:6}));
  }
  add(dashboard&&row.venue!=='novig'?'Price limit per $1 payout':'Price limit used',price(depth.limit_price,row.venue));
  if(audit)add('Calculated',clock(depth.as_of));
  const evidence=row.liquidity_evidence;
  const sameBook=evidence&&!row.liquidity_evidence_is_saved?evidence:null;
  const sourceAt=depth.book_source_at||sameBook?.source_at;
  const receivedAt=depth.book_received_at||depth.book_known_at||sameBook?.received_at;
  const confirmedAt=row.preview_offer?.times?.confirmed_at;
  const validUntil=dashboard?(row.preview_offer?.eligible_until||depth.valid_until):bookValidity(depth,sameBook);
  const prefix=saved||row.liquidity_book_inactive?'Saved book':'Book';
  if(dashboard&&(confirmedAt||sourceAt||receivedAt))add('Book age',confirmedAt?ageNode(confirmedAt,'Confirmed ',now):
    sourceAt?ageNode(sourceAt,'Source ',now):ageNode(receivedAt,'Received ',now));
  if(audit&&(sameBook||sourceAt||receivedAt||validUntil)){
    add(prefix+' source time',evidenceClock(sourceAt)||'Not recorded');
    add(prefix+' received',evidenceClock(receivedAt)||'Not recorded');
    add(dashboard?'Pregame eligible through':prefix+' expires',evidenceClock(validUntil)||'Not recorded');
    if(dashboard&&row.preview_offer?.eligible_until_reason){
      add('Validity limited by',row.preview_offer.eligible_until_reason.replaceAll('_',' '));
    }
  }
  if(audit&&evidence&&row.liquidity_evidence_is_saved){
    add('Saved book source time',evidenceClock(evidence.source_at)||'Not recorded');
    add('Saved book received',evidenceClock(evidence.received_at)||'Not recorded');
    add('Saved book expires',evidenceClock(evidence.valid_until)||'Not recorded');
  }
  if(audit)add('Published',clock(depth.published_at));
  if(rows.childElementCount)section.append(rows);
  if(depth.reason&&(!dashboard||depth.reason!=='net_ev_below_minimum')){
    section.append(node('p',reasons[depth.reason]||depth.reason.replaceAll('_',' '),'comparison-context'));
  }
  if(audit&&evidence){
    const details=node('details');
    const facts=node('dl');
    for(const [label,value] of [['Receipt',evidence.receipt_id||depth.receipt_id],['Market',evidence.market_id],['Outcome',evidence.outcome_id],
      ['Opposite outcome',evidence.opposite_outcome_id],['Book sequence',evidence.sequence],
      ['Identity revision',evidence.market_revision||evidence.binding_revision],['Fee schedule',evidence.fee?.schedule_revision||evidence.fee?.version],
      ['Settlement rule',evidence.contract?.settlement?.rule_id]]){
      if(value!==undefined&&value!==null)facts.append(node('dt',label),node('dd',String(value)));
    }
    details.append(node('summary','Public book evidence'),facts);
    if(evidence.levels?.length){
      const levels=node('ol',undefined,'liquidity-levels');
      for(const level of evidence.levels)levels.append(node('li',`${price(level.price,row.venue)} · ${level.quantity} native units`));
      details.append(levels);
    }
    if(evidence.receipts?.length){
      const source=node('dl');
      for(const proof of evidence.receipts){
        const timing=[clock(proof.requested_at),clock(proof.received_at||proof.observed_at)].filter(Boolean).join(' → ');
        const value=[timing, proof.status&&'HTTP '+proof.status, proof.cache_control, proof.age&&'Age '+proof.age+'s'].filter(Boolean).join(' · ');
        if(value)source.append(node('dt','Venue receipt'),node('dd',value));
      }
      details.append(source);
    }
    section.append(details);
  }
  return section;
}

function clock(value){
  if(!value||!Number.isFinite(Date.parse(value)))return null;
  return new Date(value).toLocaleTimeString('en-US',{timeZone:'America/New_York',
    hour:'numeric',minute:'2-digit',second:'2-digit'})+' ET';
}

export function evidenceClock(value){
  if(!value||!Number.isFinite(Date.parse(value)))return null;
  return new Date(value).toLocaleString('en-US',{timeZone:'America/New_York',dateStyle:'medium',timeStyle:'medium'})+' ET';
}

export function coverageRows(rows,bookName,stake,basis){
  const table=node('table',undefined,'liquidity-coverage-table');
  const headings=node('tr');
  const native=rows.some(row=>row.fresh_books!==undefined);
  const measures=native?['Discovered offers','Exact matches','Fresh offers','Fair references',
    stake?'Full size at '+money(stake):'Full size','Sized EV','EV eligible','Gaps']
    :['All','Size checked','Full size','EV checked','Stake covered','Gaps'];
  if(native){
    const caption=node('caption','24-hour slate and next 2 hours' +
      (basis?.kalshi?.target_profit_usd ? ' · Full size for Kalshi and Polymarket US means a $25 net win. Other venues use a $100 budget.' : ''));
    table.append(caption);
  }
  for(const label of ['Venue','League','Market','Lines',...measures]){
    const heading=node('th',label);heading.scope='col';headings.append(heading);
  }
  const head=node('thead');head.append(headings);table.append(head);
  const body=node('tbody');
  for(const row of rows){
    const entry=node('tr');
    const intended=ratio(row.intended_stake_usd),supported=ratio(row.observed_supported_stake_usd);
    const share=intended?(100*supported/intended).toFixed(1)+'%':'—';
    const gaps=Object.entries(row.reasons||{}).map(([reason,n])=>reason.replaceAll('_',' ')+' '+n);
    const priorityGaps=Object.entries(row.priority_reasons||{}).map(([reason,n])=>reason.replaceAll('_',' ')+' '+n);
    const count=(all,priority)=>priority===undefined?all??'—':`${all} / ${priority}`;
    const values=native?[
      count(row.opportunities,row.priority_offers),count(row.exact_matches,row.priority_exact_matches),
      count(row.fresh_books,row.priority_fresh_books),count(row.usable_references,row.priority_usable_references),
      count(row.full_size,row.priority_full_size),count(row.ev_assessable,row.priority_ev_assessable),
      count(row.ev_eligible,row.priority_ev_eligible),
      row.opportunities===0?'No stored offers':
        [gaps.join(' · '),priorityGaps.length&&'Next 2h: '+priorityGaps.join(' · ')].filter(Boolean).join(' / ')||'—',
    ]:[row.opportunities,row.assessable,row.full_size,row.ev_assessable,share,gaps.join(' · ')||'—'];
    for(const value of [bookName(row.venue),row.league??'—',row.family??'—',
      row.line_role==null?'—':row.line_role==='unknown'?'Unclassified':row.main?'Main':'Alternate',
      ...values])entry.append(node('td',String(value)));
    body.append(entry);
  }
  table.append(body);
  return table;
}
