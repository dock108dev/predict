import {dateTime,venue,readable,percent,odds,selection,fairOdds,number} from './workspace-format.js';
import {nativeVenuePrice} from './pregame-prices.js';
import {calculationReason, lastKnownSportsbookEV, quoteContext} from './dashboard-price-evidence.js';
import {evidenceClock} from './pregame-liquidity.js';
import {makeRowClickable,node,link} from './workspace-ui.js';
import {nativePriceMath,priceMath} from './price-math.js';

function cell(row,label,...values){const cell=node('td');cell.dataset.label=label;for(const [i,value]of values.filter(v=>v!==null&&v!==undefined&&v!=='').entries())cell.append(node(i?'small':'strong',value));row.append(cell);return cell;}
const venueName=offer=>venue(offer.venue||offer.represented_venue||offer.book);
const offerPrice=offer=>odds(offer.price,offer.price_units,offer.calculation_payload?.display?.posted_odds,
 offer.venue||offer.represented_venue||offer.book);
const storedEV=offer=>percent(offer?.calculation?.net_ev_percent);

export function paperHistory(row) {
 if (!row.id || !['kalshi','polymarket_us'].includes(row.venue)) return null;
 const params = new URLSearchParams({offer:row.id,panel:'audit'});
 // A retained receipt can be well outside the default reporting week.
 const received=Date.parse(row.times?.received_at);
 if (Number.isFinite(received) && Date.now() - received > 6 * 86400000) {
  const day=new Date(received).toISOString().slice(0,10);
  params.set('start',day);
  params.set('end',day);
 }
 return link('Paper history','/paper-trading?' + params);
}

function priceHistory(root, points, exact, bounded, book) {
 const values=points.map(point=>({...point,x:Date.parse(point.observed_at),y:number(point.price_probability)}))
  .filter(point=>Number.isFinite(point.x)&&point.y!==null&&point.y>0&&point.y<1);
 if(!values.length){root.replaceChildren(node('p','No retained prices for this exact offer.'));return;}
 const first=values[0],last=values.at(-1);
 const start=first.x,end=last.x;
 const prob=value=>new Intl.NumberFormat('en-US',{style:'percent',maximumFractionDigits:2}).format(value);
 const observed=point=>new Date(point.observed_at).toISOString().replace('T',' ').replace('Z',' UTC');
 const quoted=point=>book==='novig' ? odds(point.price_probability,'probability',point.posted_odds,book) : point.posted_odds;
 const plot=node('div',undefined,'market-history-plot');
 plot.setAttribute('role','img');
 plot.setAttribute('aria-label',values.length===1 ? `1 recorded venue price at ${prob(first.y)}.` :
  `${values.length} recorded venue prices. First ${prob(first.y)} and last ${prob(last.y)}.`);
 const dots=node('div',undefined,'market-history-points');
 dots.setAttribute('aria-hidden','true');
 for(const point of values){
  const dot=node('span');
  dot.style.setProperty('--point-x',`${start===end?50:100*(point.x-start)/(end-start)}%`);
  dot.style.setProperty('--point-y',`${100*point.y}%`);
  dot.title=`${observed(point)} · ${quoted(point)}`;
  dots.append(dot);
 }
 const scale=node('div',undefined,'market-history-scale');
 scale.setAttribute('aria-hidden','true');
 scale.append(node('span','100%'),node('span','50%'),node('span','0%'));
 const dates=node('div',undefined,'market-history-dates');
 dates.append(node('span',dateTime(first.observed_at)));
 if(start!==end)dates.append(node('span',dateTime(last.observed_at)));
 plot.append(scale,dots,dates);
 const prices=node('details');
 prices.append(node('summary',`Recorded prices (${values.length})`));
 const list=node('ul',undefined,'market-history-values');
 for(const point of [...values].reverse()){
  const entry=node('li'), anchor=node('a',`${quoted(point)} · ${prob(point.y)}`);
  const query=new URLSearchParams({market:exact.get('market_id'),offer:exact.get('offer_id'),
   revision:point.revision,pull:'native:'+point.revision});
  const origin = new URLSearchParams(location.search);
  if (origin.has('upcoming_game')) {
   for (const key of ['upcoming_game','upcoming_start']) if (origin.has(key)) query.set(key, origin.get(key));
   for (const key of ['market','pull','offer','revision','upcoming_game','upcoming_start']) origin.delete(key);
   query.set('game_filters', origin.get('game_filters') || origin.toString());
  }
  anchor.href='/games?'+query;
  entry.append(node('span',observed(point)+(point.clock_basis==='receipt'?' (receipt time)':'')),anchor);
  list.append(entry);
 }
 prices.append(list);
 const caption=node('p',bounded?'Latest retained price observations through this revision.':'Recorded venue prices through this revision.','research-muted');
 root.replaceChildren(caption,plot,prices);
}

export function nativeHistoryPanel(exact, book, signal) {
 const panel=node('details',undefined,'market-history-panel');
 const status=node('div');
 panel.append(node('summary','Price history'),status);
 let request, loaded=false;
 panel.addEventListener('toggle',async()=>{
  if(!panel.open){request?.abort();return;}
  if(loaded || signal?.aborted)return;
  const controller=request=new AbortController();
  status.textContent='Reading retained prices…';
  status.setAttribute('role','status');
  try{
   const response=await fetch('/api/research/native-market-history?'+exact,
    {cache:'no-store',signal:AbortSignal.any([controller.signal,AbortSignal.timeout(5000),...(signal?[signal]:[])])});
   if(!response.ok)throw Error();
   const value=await response.json();
   if(signal?.aborted||controller.signal.aborted)return;
   if(!Array.isArray(value.points))throw Error();
   status.removeAttribute('role');
   priceHistory(status,value.points,exact,value.bounded,book);
   loaded=true;
  }catch{
   if(signal?.aborted||controller.signal.aborted)return;
   status.textContent='Could not read retained prices. Close and reopen Price history to retry.';
  }
 });
 return panel;
}

export function capturedOdds(offer, reference=offer?.calculation_payload?.reference||offer?.reference) {
 if(storedEV(offer)===null)return {};
 return comparisonOdds(offer,reference);
}
function comparisonOdds(offer,reference) {
 if(!reference || reference.available===false)return {};
 const side=reference.selected_outcome||offer.side;
 if(offer.side && side!==offer.side)return {};
 const prices=(reference.prices||[]).filter(price=>side && price.side===side && price.venue===reference.book);
 const sportsbook=prices.length===1 ? prices[0].price_american : offer.reference_price_american;
 return {book:reference.book, sportsbook,
  fair:reference.fair_odds||offer.calculation_payload?.display?.fair_odds||fairOdds(reference.probability)};
}
export function oddsStrip(venuePrice, name, comparison) {
 const strip=node('dl',undefined,'data-odds-strip');
 for (const [label,value,source] of [
  ['Venue odds',venuePrice,name],
  ...(comparison.sportsbook == null && !comparison.fair ? [] : [
   ['Sportsbook odds',comparison.sportsbook==null?'—':odds(comparison.sportsbook),comparison.book && venue(comparison.book)],
   ['Fair odds',comparison.fair||'—',comparison.fair && 'No vig'],
  ]),
 ]) {
  const metric=node('div'), price=node('dd');
  price.append(node('strong',value));
  if(source)price.append(node('small',source));
  metric.append(node('dt',label),price);strip.append(metric);
 }
 return strip;
}
const captureReason=reason=>({working_surface_only:'Working update · no capture saved',
 research_retention_capacity:'Research storage limit reached',
 research_retention_capacity_before_dispatch:'Research storage limit reached before dispatch',
 research_sql_runway:'Database space reserved for other captures'})[reason];
const stateLabel=row=>captureReason(row.reason)||
 ({in_progress:'Capture in progress',running:'Capture in progress',partial:'Partial capture',failed:'Capture failed',cancelled:'Capture cancelled',coverage_uncertain:'Coverage uncertain',legacy_unverified:'Acquisition membership unverified'})[row.state]||readable(row.reason||row.state);
const oddsPullPath=pull=>'/data?'+new URLSearchParams({evidence:'pulls',pull});
function action(text,query,onNavigate){const a=node('a',text,'research-button');a.href='/data?'+query;a.onclick=event=>{if(event.button||event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return;event.preventDefault();onNavigate(query);};return a;}
const auditStages=[['first_seen','First seen'],['t_minus_10','T−10']];

function capturedMarket(row,query){
 const exact=new URLSearchParams(query);
 for(const key of ['game','game_key','bet','revision','offer','market_tab'])exact.delete(key);
 exact.set('market',row.id);exact.set('pull',row.pull_id);
 return exact;
}

function captureEvidence(row){
 if(!row.saved_price)return 'No reference or calculation saved';
 if(row.calculation_saved)return 'Calculation saved';
 return row.reference_saved?'Reference saved':'No matching reference';
}

function capturePointStatus(point,key){
 if(point.state==='captured')return key==='t_minus_10'&&point.commit_verified!==true?
  'Saved · commit time unverified':'Saved';
 return captureReason(point.reason)||({pending:'Scheduled',claimed:'Capturing',missed:'Missed',refused:'Refused',
  cancelled:'Cancelled',failed:'Failed'})[point.state]||'Unavailable';
}

function auditPoints(row,query,onNavigate){
 const list=node('ul',undefined,'data-audit-points');
 list.setAttribute('aria-label','Capture points');
 for(const [key,label] of auditStages){
  const point=row.checkpoints?.[key]||{};
  const item=node('li');
  const link=point.capture?capturedMarket(point.capture,query):new URLSearchParams({evidence:'checkpoints',tracked_game:row.checkpoint_game_id});
  const open=row.checkpoint_game_id?action(label,link,onNavigate):node('span',label);open.className='data-audit-link';
  const date=point.received_at||point.target_at;
  item.append(open,node('span',[row.checkpoint_game_id?capturePointStatus(point,key):'No capture recorded',
   date&&dateTime(date)].filter(Boolean).join(' · ')));
  list.append(item);
 }
 return list;
}

function lastSeenDetails(row,token){
 const details=node('details',undefined,'data-last-seen');
 const summary=node('summary','Last seen');
 const clock=node('small',`${dateTime(row.last_seen.received_at)} · ${row.last_seen.books} ${row.last_seen.books===1?'book':'books'}`);
 const content=node('div');
 details.append(summary,clock,content);
 let requested=false;
 async function load(){
  if(requested)return;
  requested=true;
  const status=node('p','Reading saved prices…');status.setAttribute('role','status');content.replaceChildren(status);
  try{
   const filters=new URLSearchParams({token,event:row.event_id,family:row.family});
   const response=await fetch('/api/research/market-history-last-seen?'+filters,{cache:'no-store',signal:AbortSignal.timeout(10000)});
   const value=await response.json().catch(()=>null);
   if(!response.ok||!Array.isArray(value?.members))throw Error(value?.error||'Last seen prices are temporarily unavailable.');
   const prices=node('ul');prices.setAttribute('aria-label','Saved SportsGameOdds prices');
   for(const member of value.members){
    const entry=node('li');
    const outcome=selection({family:row.family,line:member.line,side:({home:'Home',away:'Away',over:'Over',under:'Under'})[member.side]||member.side});
    entry.append(node('strong',`${venue(member.bookmaker_id)} · ${outcome} ${odds(member.price_american)}`));
    if(member.source_at)entry.append(node('small',`Price time ${dateTime(member.source_at)}`));
    prices.append(entry);
   }
   content.replaceChildren(prices);
  }catch(error){
   status.textContent=error.message;
   if(!/expired/.test(error.message)){
    requested=false;
    const retry=node('button','Try again','research-button');retry.type='button';retry.onclick=load;
    content.append(retry);
   }
  }
 }
 details.addEventListener('toggle',()=>{if(details.open)void load();});
 return details;
}

export function recentCaptureRow(row,query,onNavigate,token){
 const tr=node('tr');tr.dataset.market=row.id;
 const offer=row.saved_price;
 const title=row.title&&row.title!==row.event_id?row.title:'Game name unavailable';
 cell(tr,'Game / market',title,[row.sport,readable(row.family),offer&&selection(offer)].filter(Boolean).join(' · '));
 const price=cell(tr,'Saved venue price',offer?offerPrice(offer):'No saved venue price',offer&&venueName(offer),
  offer?.main_role==='alternate'?'Alternate line':null);
 const evidence=cell(tr,'Evidence',captureEvidence(row),row.calculation_saved?(offer?.fee_mode?.enabled?'Fees included':offer?.fee_mode?'Fees excluded':null):null,
  offer?.reference?.book&&venue(offer.reference.book));
 const capture=row.pull_id?cell(tr,'Capture',dateTime(row.received_at||row.requested_at),
  row.state==='complete'?'Saved':stateLabel(row),row.received_at?null:'Attempt time'):
  cell(tr,'Capture',row.trail_unavailable?'Capture trail unavailable':'No checkpoint capture saved');
 if(row.pull_id&&row.trail_unavailable)capture.append(node('small','Capture trail unavailable'));
 if(row.pull_id){
  const open=action('Offers & history',capturedMarket(row,query),onNavigate);
  capture.append(open);
  makeRowClickable(tr,open);
 }
 if(row.checkpoint_game_id&&row.checkpoints){
  const trail=node('details',undefined,'data-capture-trail');
  trail.append(node('summary','Capture trail'),auditPoints(row,query,onNavigate));
  capture.append(trail);
 }
 if(row.last_seen&&token)capture.append(lastSeenDetails(row,token));
 if(row.checkpoints&&!offer){
  const attemptedAt=Date.parse(row.received_at||row.requested_at);
  const earlier=[row.checkpoints.t_minus_10?.capture,row.checkpoints.first_seen?.capture]
   .find(point=>point?.saved_price&&Date.parse(point.received_at||point.requested_at)<attemptedAt);
  if(earlier){
   const older=earlier.saved_price;
   price.append(node('small',`Earlier saved · ${offerPrice(older)} · ${venueName(older)}`),
    node('small',dateTime(earlier.received_at||earlier.requested_at)));
   evidence.append(node('small',`Earlier capture · ${captureEvidence(earlier)}`));
  }
 }
 return tr;
}
export function marketRow(row,query,onNavigate){
 const tr=node('tr');tr.dataset.market=row.id;const offer=row.headline;
 const comparison=capturedOdds(offer);
 cell(tr,'Market',offer?selection(offer):readable(row.family),row.title,
  [offer&&readable(row.family),row.sport,dateTime(row.start_at),offer?.main_role==='alternate'?'Alternate':null].filter(Boolean).join(' · '),
  row.identity_status==='source_local'?'Source-local identity':null);
 cell(tr,'Venue odds',offer?offerPrice(offer):'—',offer&&venueName(offer));
 const exact=new URLSearchParams(query);exact.set('market',row.id);exact.set('pull',row.pull_id);for(const key of ['game','game_key','bet','revision','offer','market_tab'])exact.delete(key);
 const expand=new URLSearchParams(exact);
 if(offer){exact.set('offer',offer.id);exact.set('revision',offer.revision);}
 const sportsbook=cell(tr,'Sportsbook odds');
 if(comparison.sportsbook!=null)sportsbook.append(node('strong',odds(comparison.sportsbook)));
 else sportsbook.append(node('span','—'));
 if(comparison.book)sportsbook.append(node('small',venue(comparison.book)));
 cell(tr,'Fair odds',comparison.fair||'—',comparison.fair&&'No vig');
 const ev=cell(tr,'Screening EV');
 if(storedEV(offer)!==null){
  const link=action(storedEV(offer),exact,onNavigate);link.className='market-ev catalog-status-'+offer.calculation.status;
  link.title='Inspect this exact offer and its stored calculation';ev.append(link);
 }else linesUnavailable(ev,row);
 const capture=cell(tr,'Capture',dateTime(row.received_at));
 const open=action('Offers & history',expand,onNavigate);
 capture.append(open);
 makeRowClickable(tr,open);
 return tr;
}
function linesUnavailable(cell,row){
 cell.append(node('small',row.state==='complete'?readable(row.reason||'No saved venue price'):stateLabel(row)));
}
function referenceLabel(ref,value){
 const facts=ref.facts||ref,side=facts.side,event=value.snapshot?.event||{},source=value.snapshot?.source_event||{};
 let label=facts.outcome;
 if(side==='home'||side==='away'){
  const sourceName=source.teams?.[side]?.name||facts.teams?.[side]?.name;
  const participant=Object.entries(event.participants||{}).find(([,identity])=>identity===event[side]);
  label=sourceName||participant?.[0]||`${side==='home'?'Home':'Away'} team name unavailable`;
 }else if(side==='over'||side==='under')label=side==='over'?'Over':'Under';
 const offer={...facts,family:facts.family||facts.market,outcome:label||'Selection identity unresolved'};
 return [venue(facts.venue||facts.book||facts.original_bookmaker_id),selection(offer),odds(facts.price??facts.price_american,facts.price_units),dateTime(facts.received_at||facts.times?.received_at)].join(' · ');
}
function quoteTime(offer){
 const source=offer.times?.source_at;
 if(!source)return 'Price time not recorded';
 const minutes=Math.floor((Date.now()-Date.parse(source))/60000);
 const age=minutes>=1440?`${Math.floor(minutes/1440)}d ago`:minutes>=60?`${Math.floor(minutes/60)}h ago`:minutes>=0?`${minutes}m ago`:null;
 return `Price time ${dateTime(source)}${age?' · '+age:''}`;
}
const capturedAvailability=offer=>offer.available===true?'Available at capture':offer.available===false?'Unavailable at capture':'Availability at capture unverified';
const comparisonReason=offer=>offer.captured_comparison?.reason==='acquisition_receipt_membership_unverified'?'The exact quote receipt could not be verified.':'The exact captured outcome could not be verified.';
function offerTable(root,offers,onSelect,grouped=false){
 const table=node('table',undefined,'catalog-table'),head=node('thead'),titles=node('tr');
 const headings=['Venue odds','Fair odds','Price timing / availability','Stored EV','Inspect'];
 if(!grouped)headings.unshift('Selection / line');
 for(const text of headings)titles.append(node('th',text));
 head.append(titles);
 const body=node('tbody');
 for(const offer of offers){
  const row=node('tr');
  if(!grouped)cell(row,'Selection / line',selection(offer),comparisonReason(offer));
  const comparison=capturedOdds(offer);
  cell(row,'Venue odds',offerPrice(offer),venueName(offer),offer.main_role==='alternate'?'Alternate':offer.main_role!=='main'?'Main status uncertain':null);
  cell(row,'Fair odds',comparison.fair||'—',comparison.book&&venue(comparison.book));
  cell(row,'Price timing / availability',capturedAvailability(offer),quoteTime(offer),`Received ${dateTime(offer.times?.received_at)}`);
  cell(row,'Stored EV',percent(offer.calculation?.net_ev_percent)||readable(offer.calculation?.reason||'No matching reference pair in this pull'));
  const button=node('button','Inspect');button.dataset.offerId=offer.id;button.dataset.offerRevision=offer.revision;
  button.type='button';
  button.onclick=()=>onSelect(offer,button);
  cell(row,'Inspect').append(button);makeRowClickable(row,button);body.append(row);
 }
 table.append(head,body);const scroll=node('div',undefined,'catalog-scroll');scroll.append(table);root.append(scroll);
}
function capturedOffers(root,offers,onSelect){
 if(!offers.length){root.append(node('p','No received offers in this captured selection.'));return;}
 const groups=new Map(),unverified=[];
 for(const offer of offers){
  const proof=offer.captured_comparison;
  if(proof?.status!=='matched'||!proof.key){unverified.push(offer);continue;}
  if(!groups.has(proof.key))groups.set(proof.key,[]);
  groups.get(proof.key).push(offer);
 }
 if(groups.size)root.append(node('p','Settlement and executable size unverified.','research-muted'));
 for(const sameOutcome of groups.values()){
  const group=node('section');group.append(node('h3',selection(sameOutcome[0])));
  offerTable(group,sameOutcome,onSelect,true);root.append(group);
 }
 if(unverified.length){
  root.append(node('h3','Ungrouped · identity or receipt unverified'));
  offerTable(root,unverified,onSelect);
 }
}
export function renderMarket(root,value,{positive=false,includeAlternates=false,activeTab,onTab,onSelect,onCapture}){
 root.replaceChildren();const row=value.row;root.append(node('p',`${readable(row.family)} · ${dateTime(row.received_at)} · ${row.state==='complete'?'Captured':stateLabel(row)}`));
 if(row.event_id&&(!row.title||row.title===row.event_id))root.append(node('p',`Source event ${row.event_id}`,'research-muted'));
 if(row.reason)root.append(node('p',readable(row.reason),'experiment-notice'));
 const related=node('div',undefined,'data-browser-links');
 for(const [title,params] of [['Open original odds pull',{evidence:'pulls',pull:row.pull_id}],
   ['Captures',{evidence:'checkpoints',event_id:row.event_id}]]){
  if(Object.values(params).some(value=>!value))continue;
  const anchor=node('a',title,'research-button');anchor.href='/data?'+new URLSearchParams(params);related.append(anchor);
 }
 if(related.childElementCount)root.append(related);
 const tabs=node('div',undefined,'market-offer-tabs'),content=node('div');root.append(tabs,content);
 const offers=value.offers||[],eligible=offers.filter(offer=>offer.main_role==='main'||includeAlternates&&offer.main_role==='alternate'),focused=positive?eligible.filter(offer=>number(offer.calculation?.net_ev_percent)>0):eligible;
 function select(id,label,render){
  const button=node('button',label);
  function show(){for(const other of tabs.children)other.setAttribute('aria-pressed',String(other===button));content.replaceChildren();render();}
  button.onclick=()=>{show();onTab?.(id);};tabs.append(button);
  return show;
 }
 const renderHistory=()=>{for(const capture of value.history||[]){const button=node('button',`${capture.pull_id===row.previous_capture?.pull_id?'Previous capture':'Capture'} · ${dateTime(capture.received_at||capture.requested_at)} · ${readable(capture.state)}`);button.onclick=()=>onCapture(capture);content.append(button);}if(!value.history?.length)content.append(node('p','No earlier capture retained for this market.'));};
 if(value.snapshot_evidence){select('history','History',renderHistory)();return;}
 const showMain=select('main',positive?'Positive offers':'Main offers',()=>capturedOffers(content,focused,onSelect));
 const showOther=select('other','Other offers',()=>capturedOffers(content,offers.filter(offer=>!focused.includes(offer)&&offer.main_role!=='alternate'),onSelect));
 const showReferences=select('references','Reference inputs',()=>{const references=value.reference_inputs||[];if(!references.length)content.append(node('p','No matching reference pair in this pull.'));else for(const ref of references){const p=node('p');p.textContent=referenceLabel(ref,value);content.append(p);}});
 const showAlternates=select('alternates','Alternates',()=>capturedOffers(content,offers.filter(offer=>offer.main_role==='alternate'),onSelect));
 const showHistory=select('history','History',renderHistory);
 switch(activeTab){
  case 'main': showMain(); break;
  case 'other': showOther(); break;
  case 'references': showReferences(); break;
  case 'alternates': showAlternates(); break;
  case 'history': showHistory(); break;
  default:
   if(value.selected_offer?.main_role==='alternate')showAlternates();
   else showMain();
 }
}
export function renderMarketInput(root,value){
 root.replaceChildren();const offer=value.selected_offer,row=value.row;
 if(value.snapshot_evidence){
  const pull=node('a','Open original odds pull','research-button');pull.href=oddsPullPath(row.pull_id);
  root.append(node('p','Exact offer evidence unavailable because the quote snapshot archive could not be verified.'),pull);
  return ()=>{};
 }
 if(!offer){root.append(node('p','The exact offer is absent from this captured snapshot. No replacement has been selected.'));return ()=>{};}
 const payload=offer.calculation_payload||{},reference=payload.reference||offer.reference;
 const mode=offer.fee_mode||payload.fee_mode||value.fee_mode;
 const fee=payload.fee, edge=number(offer.calculation?.net_ev_percent);
 root.append(node('h3',`${row.title} · ${selection(offer)}`),priceMath({
  posted:payload.display?.posted_odds||(offer.price_units==='american_odds'?offer.price:null),
  postedProbability:offer.price_units==='probability'?offer.price:null,
  book:offer.venue||offer.represented_venue||offer.book,
  fair:reference?.fair_odds,fairProbability:reference?.probability,reference,side:offer.side,identity:{...offer,game:row.title},
  ev:edge===null?null:edge/100,fees:mode?.enabled,committed:fee?.committed_usd,
  winReceipt:fee?.cashflows?.win?.net_receipt_usd,lossReceipt:fee?.cashflows?.loss?.net_receipt_usd,
  fee:fee?.cashflows?.win?.total_fee_usd,reason:calculationReason(offer.calculation?.reason),
 }));
 const source=node('details',undefined,'price-math-source');
 source.append(node('summary','Source records'),oddsStrip(offerPrice(offer),venueName(offer),capturedOdds(offer)));
 const summary=node('div',undefined,'market-inspector-summary');summary.append(node('p',`Stored screening EV ${storedEV(offer)||'unavailable'} · ${dateTime(row.received_at)}`));
 summary.append(node('p',`${capturedAvailability(offer)} · ${quoteTime(offer)} · Received ${dateTime(offer.times?.received_at)}`));
 summary.append(node('p',mode?(mode.enabled?'Captured with fees enabled':'Fees OFF'):'Captured fee treatment not recorded'));
 if(offer.captured_comparison?.status!=='matched')summary.append(node('p',comparisonReason(offer)+' This price stays separate from other venues.'));
 summary.append(node('p','Executable size was not verified in this capture.'));
 if(offer.calculation?.reason)summary.append(node('p',readable(offer.calculation.reason)));source.append(summary);
 const references=node('section');references.append(node('h3','Supporting reference prices in this pull'));const prices=reference?.prices||value.reference_inputs||[];
 for(const ref of prices)references.append(node('p',referenceLabel(ref,value)));
 if(!prices.length)references.append(node('p','No matching reference pair in this pull.'));source.append(references);
 const url=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)+'\n'],{type:'application/json'})),download=node('a','Export this exact offer & supporting calculation','research-button');download.href=url;download.download='predict-market-offer.json';source.append(download);
 const details=node('details',undefined,'market-evidence');details.append(node('summary','Normalized record and calculation evidence'),node('pre',JSON.stringify(value,null,2)));source.append(details);
 const related=node('div',undefined,'data-browser-links');
 for(const [title,params] of [['Open original odds pull',{evidence:'pulls',pull:row.pull_id}],
   ['Captures',{evidence:'checkpoints',event_id:row.event_id}]]){
  if(Object.values(params).some(item=>!item))continue;
  const anchor=node('a',title,'research-button');anchor.href='/data?'+new URLSearchParams(params);related.append(anchor);
 }
 if(related.childElementCount)source.append(related);
 root.append(source);
 return ()=>URL.revokeObjectURL(url);
}

export function renderNativeObservation(root, evidence, exact){
 const saved=evidence.native_offer, row=saved.row, book=saved.book;
 const quote=node('section'), quoteTitle=node('h3',selection(row));
 quote.append(quoteTitle);
 quote.append(oddsStrip(nativeVenuePrice(row),venue(row.venue),comparisonOdds(row,saved.reference)));
 quote.append(node('p',`${row.league} · ${dateTime(row.kickoff)}`,'research-muted'));
 const clocks=node('dl',undefined,'market-inspector-summary');
 const proof=saved.book_evidence;
 const ev=storedEV(row);
 const dashboardEV=percent(saved.dashboard_calculation?.net_ev_percent);
 const clock=value=>evidenceClock(value)||'—';
 for(const [name,value]of [
  ['Venue price time',clock(book.source_at)],['Receipt time',clock(book.received_at)],
  ...(proof?[
   ['Qualified confirmation',clock(proof.confirmed_at)],['Confirmation basis',readable(proof.confirmation_basis)],
   ['Evidence admitted',clock(proof.admitted_at)],['Valid through at capture',clock(proof.current_until)],
   ['Validity limited by',readable(proof.limiting_dependency)],
  ]:[]),
  ['Published in Predict',clock(saved.calculated_at)],
  ...(dashboardEV ? [['Published Dashboard EV',dashboardEV]] : []),
  ...(dashboardEV !== ev || !dashboardEV ? [['Saved EV',ev||'—']] : []),
  ...(ev && row.reference_status==='last_known' ? [['Calculation basis',lastKnownSportsbookEV]] : []),
  ...(!ev && (row.calculation?.reason || saved.reference_reason) ?
   [['EV unavailable',calculationReason(row.calculation?.reason || saved.reference_reason)]] : []),
  ...(row.liquidity?.reason==='truncated' && row.liquidity.full_size_supported===false
   ? [['Saved sizing','Insufficient proven depth']] : []),
  ['Captured fee treatment',saved.fee_mode?(saved.fee_mode.enabled?'Fees enabled':'Fees excluded'):'Unrecorded'],
 ])clocks.append(node('dt',name),node('dd',value));
 quote.append(clocks);
 const reference=node('section');
 reference.append(node('h3','Captured sportsbook comparison'));
 const used=saved.reference;
 if(used?.prices?.length){
  const prices=node('ul');
  for(const item of used.prices){
   const provider=item.provider || used.provider;
   const via=provider?' via '+(provider==='sportsgameodds'?'SportsGameOdds':provider):'';
   const side=readable(item.side)+(item.side===used.selected_outcome?' (this selection)':'');
   const referenceLine=node('li',`${venue(item.venue||used.book)}${via} · ${side} · ${odds(item.price_american)} · Price time ${clock(item.source_at)} · Last checked ${clock(item.checked_at || item.received_at)}`);
   const pull=item.acquisition?.pull_id;
   if(pull){
    const link=node('a','Open sportsbook pull');
    link.href='/data?'+new URLSearchParams({evidence:'pulls',pull});
    referenceLine.append(document.createTextNode(' '),link);
   }
   prices.append(referenceLine);
  }
  reference.append(prices);
 }else{
  reference.append(node('p','No verified sportsbook comparison was captured for this exact observation.'));
 }
 const download=node('a','Export this exact observation','research-button');
 download.href='/api/research/market-export?'+exact;
 const record=node('details',undefined,'market-evidence');
 record.append(node('summary','Native book and exact observation identifiers'),node('pre',JSON.stringify(saved,null,2)));
 const source=node('details',undefined,'price-math-source');
 source.append(node('summary','Source records'),quote,reference,download,record);
 const paper=paperHistory(row);
 root.replaceChildren(node('h3',selection(row)+' · '+venue(row.venue)),
  node('p',quoteContext(row)+' · '+dateTime(row.kickoff),'research-muted'),
  nativePriceMath(saved),nativeHistoryPanel(exact,row.venue),...(paper?[paper]:[]),source);
}
