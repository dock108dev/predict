import {marketRow,recentCaptureRow,renderMarket,renderMarketInput,renderNativeObservation} from './data-market.js';
import {dateTime,venue as bookName,percent,odds,selection} from './workspace-format.js';
import {dashboardReturnHref} from './dashboard-position.js';
import {dashboardHref} from './workspace-nav.js';
import {referenceOnly,isTradingVenue,tradingContext} from './workspace-scope.js';
import {hasSavedSession,renderSavedSession} from './data-sessions.js';
import {renderSavedCapture} from './data-captures.js';
import {renderInput} from './data-evidence.js';
import {inspectExperiment,closeExperiment} from './experiment.js';
import {cancelUpcoming,isUpcomingData,showUpcoming,upcomingGameHref} from './data-upcoming.js';
import {makeRowClickable} from './workspace-ui.js';
const $=id=>document.getElementById(id);
const fields={'reference-scope':'reference_scope',search:'search',provider:'provider',book:'original_bookmaker_id',sport:'sport',date:'date',family:'family',calculation:'calculation_status',age:'max_age_minutes',sort:'sort',view:'view'};
const node=(tag,text,cls)=>{const value=document.createElement(tag);if(text!==undefined)value.textContent=text;if(cls)value.className=cls;return value;};
const known=value=>value==null||value===''?'Not recorded':String(value);
const readable=value=>known(value).replaceAll('_',' ');
let frame=null,frameKey=null,selectedGame=null,displayedGameId=null,returnPosition=null,busy=false,loading=false,loadQueued=false,sequence=0,inputCleanup=null,savedCleanup=null,suppressInputClose=false,suppressExperimentClose=false;
let marketPosition=null;
let recentFiltersOpened=false;
const state=()=>new URLSearchParams(location.search);
const gamesPath=location.pathname==='/games'?'/games':'/data';
const preparedToken=token=>Boolean(token?.startsWith('market-history:'));
const rowsPerPage=query=>['25','50','100'].includes(query.get('data_rows')) ? query.get('data_rows') : '50';
function link(text,query){const value=node('a',text,'research-button');value.href=gamesPath+'?'+query;return value;}
function navigate(query,replace=false){history[replace?'replaceState':'pushState'](null,'',gamesPath+(query.size?'?'+query:''));window.dispatchEvent?.(new Event('predict:data-selection'));load();}
function formFilters(){const query=new URLSearchParams();for(const [id,key]of Object.entries(fields))if(id!=='view'&&$(id).value.trim())query.set(key,$(id).value.trim());if($('alternates').checked)query.set('include_alternates','1');return query;}
function appliedFilters(query,historical){
 const filters=new URLSearchParams();
 for(const key of [...Object.values(fields),'include_alternates','event_id','game_start']){
  if(key==='view'||historical&&['sort','include_alternates'].includes(key))continue;
  const value=query.get(key)||(key==='sport'?query.get('league'):key==='sort'?'capture_desc':null);
  if(value?.trim())filters.set(key,value.trim());
 }
 filters.sort();
 return filters;
}
function sync(){
 const query=state();
 const legacy=['id','bet_id','quote_key','line','game_key','bet'].some(key=>query.has(key));
 const historyView=query.get('view')==='history'||Boolean(query.get('provider')&&query.get('provider')!=='sportsgameodds')||query.get('original_bookmaker_id')&&!query.get('market');
 if(historyView&&query.get('view')!=='history')query.set('view','history');
 if(!query.has('reference_scope'))query.set('reference_scope',legacy||historyView?'all':'selected');
 if(query.get('provider')&&query.get('provider')!=='sportsgameodds')query.set('reference_scope','all');
 history.replaceState(null,'',gamesPath+'?'+query);
 for(const [id,key]of Object.entries(fields))$(id).value=query.get(key)||'';
 if(!query.has('sport')&&query.has('league'))$('sport').value=query.get('league');
 $('alternates').checked=query.get('include_alternates')==='1';
 $('sort').value=query.get('sort')||'capture_desc';
 $('data-rows').value=rowsPerPage(query);
 $('data-view').value=query.get('view')==='history'?'history':'';
 $('provider').placeholder=historyView?'All retained sources':'All current sources';
 if(!query.has('event_id')&&query.has('source_event'))query.set('event_id',query.get('source_event'));
 return query;
}
function scopeSummary(scope, query) {
 const provider = query.get('provider');
 const historical = query.get('reference_scope') === 'all' || query.get('original_bookmaker_id') === 'polymarket';
 const summary = $('reference-summary');
 if (provider === 'polymarket_us') summary.textContent = 'Prices from the Polymarket US API.';
 else if (historical) summary.textContent = 'Stored observations keep their original sources.';
 else if (provider === 'sportsgameodds') summary.textContent = 'Prices and sportsbook references from SportsGameOdds.';
 else summary.textContent = 'Polymarket US uses its direct feed. SportsGameOdds supplies sportsbook references.';
 if (!scope?.books) return;
 const books = scope.books.map(({id, label}) => [id, label]);
 const tradingLabels = {kalshi: 'Kalshi', polymarket_us: 'Polymarket US', novig: 'Novig', prophetx: 'ProphetX'};
 for (const id of scope.trading_venues || []) books.push([id === 'prophetx' ? 'prophetexchange' : id, tradingLabels[id] || id]);
 if (historical) books.push(['polymarket', 'Polymarket via SGO (historical)']);
 $('books').replaceChildren(...books.map(([id, label]) => {
  const option = node('option');
  option.value = id;
  option.label = label;
  return option;
 }));
}
function feeSummary(mode){$('fee-mode-summary').textContent=mode?(mode.enabled?'New calculations: fees enabled · captures keep their recorded fee assumption.':'New calculations: Fees OFF · captures keep their recorded fee assumption.'):'Each retained calculation keeps its captured fee assumption.';}
function controls(){const visible=window.predictDataPage;for(const id of ['apply','clear','refresh','refresh-recent','search-older-captures'])$(id).disabled=busy;$('previous').disabled=busy||!visible||visible.offset===0;$('next').disabled=busy||!visible||visible.next_offset==null;$('catalog').setAttribute('aria-busy',String(busy||visible?.snapshot_state==='preparing'));}
function resultHeadings(recent,historical){
 const table=$('catalog-table');
 $('catalog').setAttribute('aria-label',recent?'Recent market captures':historical?'Retained game observations':'Market comparisons');
 table.classList.toggle('data-market-comparisons',!historical);
 table.classList.toggle('data-recent-captures',recent);
 const headings=recent?['Game / market','Saved venue price','Evidence','Capture']:
  historical?['Game / start','Trading markets','Sportsbook references','Historical evidence','Open','']:
  ['Market','Venue odds','Sportsbook odds','Fair odds','Screening EV','Capture'];
 table.querySelectorAll('th').forEach((heading,index)=>{heading.hidden=index>=headings.length;heading.textContent=headings[index]||'';});
 for(const row of $('catalog-loading').rows){
  Array.from(row.cells).forEach((cell,index)=>{cell.hidden=index>=headings.length;cell.dataset.label=headings[index]||'';});
 }
}
function catalogLayout({loading=false,rows=false}={}){
 $('catalog-loading').hidden=!loading;
 $('catalog').querySelector('.catalog-scroll').hidden=!loading&&!rows;
 $('game-pagination').hidden=$('catalog').hidden||!rows;
 $('catalog-source-details').hidden=!rows;
}
function recentStatus(value){
 if(value.snapshot_state==='expired')return 'This saved page expired. Start again from the newest captures.';
 if(value.snapshot_state==='preparing')return 'The first view of saved captures is being prepared.';
 if(value.snapshot_state==='unavailable')return 'The recent capture view could not be prepared.';
 if(value.total&&!value.rows.length)return 'This page is outside the recent capture window. Start again from the newest captures.';
 const range=value.range_start===value.range_end? dateTime(value.range_end):`${dateTime(value.range_start)} to ${dateTime(value.range_end)}`;
 const summary=value.total?`${value.total.toLocaleString()} recent ${value.total===1?'market':'markets'} · ${range} · newest first`:
  'No market captures were saved in the recent window.';
 return value.snapshot_state==='delayed'?`Showing the last saved view. ${summary}`:summary;
}
function recentActions(value){
 const refresh=$('refresh-recent'), search=$('search-older-captures');
 const empty=value.total===0&&['ready','delayed'].includes(value.snapshot_state);
 refresh.hidden=empty;
 refresh.textContent=({preparing:'Check again',unavailable:'Try again'})[value.snapshot_state]||'Show latest captures';
 search.hidden=!empty;
}
function clearCatalog(){
 window.predictDataPage=null;
 $('catalog-rows').replaceChildren();
 $('catalog-snapshot').textContent='';
 $('reference-summary').textContent='';
 $('page').textContent='';
}
function openCatalogSelection(query){
 if(busy||!window.predictDataPage)return;
 returnPosition={key:frameKey,offset:frame.offset,y:window.scrollY,left:$('catalog').querySelector('.catalog-scroll')?.scrollLeft,
  game:query.get('game'),market:query.get('market'),exact:query.has('offer')};
 navigate(query);
}
function restoreCatalogPosition(key,offset){
 if(returnPosition?.key===key&&returnPosition.offset===offset){
  const {game,market,exact,y,left}=returnPosition;
  const row=[...$('catalog-rows').children].find(row=>game?row.dataset.game===game:row.dataset.market===market);
  const target=row?.querySelector(exact?'.market-ev':'td:last-child a');
  target?.focus({preventScroll:true});
  const scroll=$('catalog').querySelector('.catalog-scroll');
  if(scroll)scroll.scrollLeft=left??0;
  window.scrollTo?.(0,y??0);
 }else if(displayedGameId){
  const row=[...$('catalog-rows').children].find(row=>row.dataset.game===displayedGameId);
  row?.querySelector('a')?.focus({preventScroll:true});
  row?.scrollIntoView({block:'center'});
 }
 returnPosition=null;displayedGameId=null;
}
function openMarketInput(offer,button,pull){
 if(busy)return;
 const query=state();
 marketPosition={market:query.get('market'),pull,id:offer.id,revision:offer.revision,
  top:window.scrollY,left:button.closest('.catalog-scroll')?.scrollLeft};
 query.set('offer',offer.id);query.set('revision',offer.revision);query.set('pull',pull);
 navigate(query);
}
function restoreMarketPosition(query){
 if(!marketPosition||query.has('offer')||query.get('market')!==marketPosition.market||query.get('pull')!==marketPosition.pull)return;
 const position=marketPosition;
 const button=[...$('game-content').querySelectorAll('button[data-offer-id]')].find(item=>item.dataset.offerId===position.id&&item.dataset.offerRevision===position.revision);
 if(!button)return;
 button.focus({preventScroll:true});
 const table=button.closest('.catalog-scroll');
 if(table)table.scrollLeft=position.left??0;
 window.scrollTo?.(0,position.top??0);
 marketPosition=null;
 return true;
}
async function get(url,timeout=15000){const response=await fetch(url,{cache:'no-store',signal:AbortSignal.timeout(timeout)});const value=await response.json().catch(()=>null);if(!response.ok||!value){const error=Error(value?.error||value?.message||`Stored read failed (${response.status})`);error.status=response.status;error.snapshotExpired=response.status===422&&/^Catalog snapshot expired(?: or filters changed)?;/.test(error.message);throw error;}return value;}
function lines(cell,...values){for(const [index,value]of values.filter(value=>value!==null&&value!==undefined&&value!=='').entries())cell.append(node(index===0?'strong':'small',known(value)));}
function cell(tr,title,...values){const item=node('td');item.dataset.label=title;lines(item,...values);tr.append(item);return item;}
function gameRow(game) {
 const tr=node('tr');
 tr.dataset.game=game.id;
 cell(tr,'Game / start',game.title,`${known(game.sport)} · ${dateTime(game.start_at||game.starts_at)}`,
  game.identity_status==='source_local'?'Source-local game · identity unconfirmed':'');
 const trading=game.trading_books||(game.books||[]).filter(id=>isTradingVenue(id)||tradingContext(id));
 const references=game.reference_books||(game.books||[]).filter(id=>!isTradingVenue(id)&&!tradingContext(id));
 cell(tr,'Trading markets',trading.length?trading.map(bookName).join(', '):'No trading prices captured',
  (game.markets||game.families||[]).map(readable).join(', '));
 const refCell=cell(tr,'Sportsbook references',references.length?null:'No reference prices captured');
 if(references.length){
  const books=node('details');
  books.append(node('summary',`${references.length} sportsbook${references.length===1?'':'s'}`),
   node('p',references.map(bookName).join(', ')));
  refCell.append(books);
 }
 const evidence=cell(tr,'Historical evidence',`${game.records} saved prices`,dateTime(game.latest_received_at));
 const counts=game.calculation_counts||{};
 const breakdownLabels=[['positive','positive'],['negative','negative'],['zero','break-even'],['unavailable','unavailable']]
  .filter(([key])=>counts[key]).map(([key,label])=>`${counts[key]} ${label}`);
 if(breakdownLabels.length){
  const breakdown=node('details');
  breakdown.append(node('summary','EV coverage'),node('p',breakdownLabels.join(' · ')));
  evidence.append(breakdown);
 }
 const query=state();
 query.set('game',game.id);
 query.set('token',frame.token);
 for(const key of ['bet','revision','capture','record_offset'])query.delete(key);
 const open=link('Open game',query);
 open.onclick=event=>{
  if(event.button||event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return;
  event.preventDefault();
  openCatalogSelection(query);
 };
 cell(tr,'Open').append(open);
 makeRowClickable(tr,open);
 return tr;
}
function quoteRow(row){const tr=node('tr');tr.dataset.record=row.id;cell(tr,'Book / source',bookName(row.original_bookmaker_id),row.provider);cell(tr,'Market / exact bet',`${row.family} · ${row.period}`,selection(row),`Role: ${readable(row.main_role)}`);cell(tr,'Source price',row.price==null?(row.kind==='raw'?'Inspect raw values':'Price unavailable'):odds(row.price,row.price_units),row.available===false?`Unavailable: ${readable(row.availability_reason)}`:'');cell(tr,'Observation times',`Source: ${dateTime(row.times.source_at)}`,`Received: ${dateTime(row.times.received_at)}`);const reference=referenceOnly(row),context=tradingContext(row),c=cell(tr,'Calculation',reference?'Reference only':context?'Trading market · calculation unavailable':percent(row.calculation.net_ev_percent)||readable(row.calculation.status),reference?'Sportsbook source price':context?'Existing numeric integration unavailable':row.calculation.reason?readable(row.calculation.reason):percent(row.calculation.net_ev_percent));if(!reference){c.className='catalog-status-'+row.calculation.status;if(row.fee_mode)c.append(node('small',row.fee_mode.enabled?'Fees included':'0 fees assumed'));}const button=node('button','Inspect exact observation');button.type='button';button.onclick=()=>{const q=state();q.set('bet',row.id);q.set('revision',row.revision);q.set('token',frame.token);q.set('capture','latest');navigate(q);};cell(tr,'Inspect').append(button);makeRowClickable(tr,button);return tr;}
function table(root,columns,rows){const scroll=node('div',undefined,'catalog-scroll'),value=node('table',undefined,'catalog-table'),head=node('thead'),tr=node('tr'),body=node('tbody');for(const title of columns)tr.append(node('th',title));head.append(tr);body.replaceChildren(...rows);value.append(head,body);scroll.append(value);root.append(scroll);return body;}
function checkpointLink(game,caseId){if(!game.experiment)return null;const q=state();q.set('game',game.id);q.set('capture','checkpoints');q.delete('bet');q.delete('revision');if(caseId)q.set('case',caseId);else q.delete('case');const a=link(caseId?'Compare this exact bet at first observation / T−10':'Inspect first observation / T−10',q);a.onclick=event=>{if(event.button||event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return;event.preventDefault();navigate(q);};return a;}
function renderGame(value,query){
 const game=value.game||selectedGame;selectedGame=game;$('game-detail').hidden=false;$('game-title').textContent=game?.title||'Selected game';const root=$('game-content');root.replaceChildren();
 if(game&&game.id!==displayedGameId){displayedGameId=game.id;$('game-title').tabIndex=-1;$('game-title').focus({preventScroll:true});$('game-detail').scrollIntoView({block:'start'});}
 if(!game){root.append(node('p','This game is absent from the captured filters. Clear filters or refresh stored data.'));return;}
 $('catalog').hidden=true;$('game-pagination').hidden=true;
 root.append(node('p',`${known(game.sport)} · ${dateTime(game.start_at||game.starts_at)}`));
 const identity=node('details');identity.append(node('summary','Source identity and stored read'),node('p',`${readable(game.identity_status)} · ${game.source_events?.map(item=>`${item.provider}: ${item.event_id}`).join('; ')||'No source identity retained'}`));root.append(identity);
 const actions=node('div',undefined,'catalog-actions');
 const sourceEvents=(game.source_events||[]).filter(item=>item.provider==='sportsgameodds'&&item.event_id);
 const scope=sourceEvents.length===1?{event_id:sourceEvents[0].event_id}
  :sourceEvents.length&&game.experiment?{tracked_game:game.experiment.id}:null;
 if(scope)actions.append(link('Odds pulls',new URLSearchParams({evidence:'pulls',...scope})));
 if(game.experiment)actions.append(link('Captures',new URLSearchParams({evidence:'checkpoints',id:game.experiment.id,revision:game.experiment.revision,...scope})));
 else if(scope)actions.append(link('Captures',new URLSearchParams({evidence:'checkpoints',...scope})));
 root.append(actions);
 root.append(node('h3','Received observations'));
 table(root,['Book / source','Market / exact bet','Source price','Observation times','Calculation','Inspect'],(value.rows||[]).map(quoteRow));
 if(!value.rows?.length)root.append(node('p','No current source observations match. Frozen experiment evidence remains available when retained.'));
 const paging=node('nav',undefined,'catalog-pagination');paging.setAttribute('aria-label','Game observation pages');const current=Number(query.get('record_offset')||0);for(const [title,target]of [['Previous observations',Math.max(0,current-Number(rowsPerPage(query)))],['Next observations',value.next_offset]]){const button=node('button',title);button.disabled=target==null||title.startsWith('Previous')&&current===0;button.onclick=()=>{const q=state();q.set('record_offset',String(target));q.delete('bet');q.delete('revision');navigate(q);};paging.append(button);}paging.insertBefore(node('span',value.total?`${current+1}–${current+(value.rows||[]).length} of ${value.total}`:'No latest records'),paging.lastChild);root.append(paging);
}
async function inspectInput(query,version){
 const id=query.get('bet');if(!id)return;if(!query.get('revision')){$('catalog-status').textContent='The saved observation needs its exact revision. Open its game and select the retained observation again.';return;}
 $('input-title').textContent='Exact captured observation';$('input-content').replaceChildren(node('p','Reading captured source and calculation…'));if(!$('input-detail').open)$('input-detail').showModal();
 try{const value=await get('/api/research/input?'+new URLSearchParams({token:frame.token,id,revision:query.get('revision'),...(query.get('game')?{game_id:query.get('game')}:query.get('game_key')?{game_id:'canonical:'+query.get('game_key')}:{})}));if(version!==sequence)return;inputCleanup?.();inputCleanup=renderInput($('input-content'),value);$('input-title').textContent=`${value.title} · ${selection(value)}`;const capture=checkpointLink(selectedGame||{},value.checkpoint_bet_id);if(capture)$('input-content').prepend(capture);}
 catch(error){if(version===sequence)$('input-content').replaceChildren(node('p',error.message+' The saved exact selection has not been replaced with another quote.'));}
}
async function showNativeObservation(query,version){
 const exact=new URLSearchParams();
 for(const [key,param]of Object.entries({market:'market_id',pull:'pull_id',offer:'offer_id',revision:'revision'})){
  if(query.get(key))exact.set(param,query.get(key));
 }
 const title=$('game-title'), root=$('game-content');
 const upcomingGame=query.has('upcoming_game');
 const back=node('a',upcomingGame?'Back to game':'Back to Dashboard','research-button');
 back.href=upcomingGame?upcomingGameHref(query):dashboardReturnHref(query,dashboardHref());
 const content=node('div');
 const progress=node('p','Reading the retained native observation…');
 progress.setAttribute('role','status');
 content.append(progress);
 root.replaceChildren(back,content);
 $('game-detail').hidden=false;
 title.textContent='Exact native observation';
 title.tabIndex=-1;
 title.focus({preventScroll:true});
 if(exact.size!==4){progress.textContent='The native market, pull, offer, and revision are required to open this saved observation.';return;}
 try{
  const value=await get('/api/research/market-export?'+exact);
  if(version!==sequence)return;
  const row=value.native_offer?.row;
  if(!row||row.market_id!==exact.get('market_id')||row.pull_id!==exact.get('pull_id')||row.id!==exact.get('offer_id')||row.revision!==exact.get('revision'))throw Error('The stored response did not match this exact observation.');
  title.textContent=`${row.game} · ${readable(row.family)}`;
  renderNativeObservation(content,value,exact);
 }catch(error){
  if(version!==sequence)return;
  progress.textContent=error.status===404||(error.status===422&&error.message==='Exact native offer revision unavailable.')
   ? 'This exact native observation is no longer retained. The original saved link has not been replaced with another observation.'
   : `This exact native observation could not be read. ${error.message}`;
 }
}
// One navigation read at a time. Back keeps only the newest pending selection.
function workbenchView(){return ['pulls','checkpoints','populations','mens-d1','tables'].includes(state().get('evidence'));}
function scopedHistoryDetail(query){
 return Boolean(query.get('event_id'))&&!query.get('pull')?.startsWith('native:')&&
  ['market','game','game_key'].some(key=>query.has(key));
}
function load(){
 const version=++sequence, dashboard=document.querySelector?.('[data-workspace-nav] a');
 if(dashboard)dashboard.href=dashboardReturnHref(state(),dashboardHref());
 const upcoming=!workbenchView()&&isUpcomingData(state());
 $('data-upcoming').hidden=!upcoming;
 $('data-market-history').hidden=upcoming;
 if(upcoming){loadQueued=false;return showUpcoming(state(),navigate);}
 cancelUpcoming();
 if(workbenchView()){loadQueued=false;return;}
 if(loading){loadQueued=true;return;}
 return runLoad(version);
}
async function runLoad(version){
 loading=true;const query=sync();feeSummary(null);busy=true;controls();$('catalog-status').textContent='Reading stored data…';$('game-detail').hidden=true;selectedGame=null;
 let defaultMarket=false;
 const native=Boolean(query.get('pull')?.startsWith('native:'));
 const fromUpcoming=query.has('upcoming_game');
 const back=$('data-back-to-game');
 back.hidden=native||!fromUpcoming;
 if(!back.hidden){
  back.href=upcomingGameHref(query);
  back.onclick=event=>{
   if(event.button||event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return;
   event.preventDefault();
   navigate(new URLSearchParams(new URL(back.href,location.href).search));
  };
 }
 $('close-game').hidden=native&&fromUpcoming;
 $('data-filter-panel').hidden=native;
 const catalogStatus=$('catalog-status').parentElement;
 if(catalogStatus)catalogStatus.hidden=native;
 $('close-game').textContent=scopedHistoryDetail(query)&&query.has('market')?'Back to markets':'Back to games';
 $('catalog').hidden=native||Boolean(query.get('game')||query.get('game_key'));$('game-pagination').hidden=$('catalog').hidden;
 const historical=Boolean(query.get('view')==='history'||query.get('game')||query.get('game_key')||query.get('bet'));
 $('refresh-recent').hidden=true;
 $('search-older-captures').hidden=true;
 $('refresh').hidden=false;
 if(!query.get('offer')&&!query.get('bet')&&!query.get('saved_bet')&&!((query.has('result_id')||query.has('game_capture')||query.has('dataset'))&&(query.has('id')||query.has('bet_id')||query.has('quote_key')||query.has('selection')||query.has('line')))&&!(hasSavedSession(query)&&query.get('contract'))&&$('input-detail').open){suppressInputClose=true;$('input-detail').close();}if(query.get('capture')!=='checkpoints'&&$('experiment-detail').open){suppressExperimentClose=true;closeExperiment();}
 try{
  if(native){
   savedCleanup?.();savedCleanup=null;
   if($('input-detail').open){suppressInputClose=true;$('input-detail').close();}
   await showNativeObservation(query,version);return;
  }
  if(hasSavedSession(query)){
   catalogLayout();
   savedCleanup?.();$('game-detail').hidden=false;$('game-title').textContent='Saved session';$('catalog-rows').replaceChildren();$('catalog-status').textContent='Inspecting verified saved session evidence';$('catalog-snapshot').textContent='This selection reads source inputs at its saved cutoff, with no new calculations.';$('page').textContent='Saved session';$('reference-summary').textContent='Retained historical session evidence keeps its original source scope and cutoff.';frame=null;
   savedCleanup=await renderSavedSession($('game-content'),query,{inspectRoot:$('input-content'),inspectTitle:$('input-title'),dialog:$('input-detail'),isCurrent:()=>version===sequence,onSelect:contract=>{const q=state();q.set('contract',contract);history.pushState(null,'',gamesPath+'?'+q);}});return;
  }
  if(query.has('result_id')||query.has('game_capture')||query.has('dataset')){
   catalogLayout();
   savedCleanup?.();$('game-detail').hidden=false;$('game-title').textContent='Saved capture';$('catalog-rows').replaceChildren();$('catalog-status').textContent='Inspecting retained capture evidence';$('catalog-snapshot').textContent='This selection reads its saved observation, with original source clocks.';$('page').textContent='Saved capture';$('reference-summary').textContent='Retained historical capture evidence keeps its original source scope.';frame=null;
   savedCleanup=await renderSavedCapture($('game-content'),query,{inspectRoot:$('input-content'),inspectTitle:$('input-title'),dialog:$('input-detail'),isCurrent:()=>version===sequence,onSelect:id=>{const q=state();q.set('saved_bet',id);history.pushState(null,'',gamesPath+'?'+q);}});return;
  }
  savedCleanup?.();savedCleanup=null;
  const legacy=Boolean(query.get('view')==='history'||query.get('game')||query.get('game_key')||query.get('bet')||['bet_id','quote_key','id','line'].some(key=>query.has(key)));
  const applied=appliedFilters(query,legacy),limit=rowsPerPage(query),key=(legacy?'games:':'markets:')+applied.toString()+':'+limit;
  defaultMarket=!legacy&&Array.from(applied).every(([key,value])=>
   (key==='sort'&&value==='capture_desc')||(key==='reference_scope'&&value==='selected'));
  const offset=Number(query.get('offset')||0),token=query.get('token'),matchingPage=frameKey===key&&frame?.offset===offset;
  const pendingRecent=matchingPage?frame.schema==='predict-market-history-1':defaultMarket;
  resultHeadings(pendingRecent,historical);
  catalogLayout({loading:!matchingPage||frame.snapshot_state==='preparing',rows:matchingPage&&frame.rows.length>0});
  const compactPending=pendingRecent&&!recentFiltersOpened&&matchMedia('(max-width: 760px)').matches;
  if(compactPending)$('data-filter-panel').open=false;
  if(!matchingPage)clearCatalog();
  async function readList(useToken){
   const request=new URLSearchParams(applied);request.set('offset',String(offset));request.set('limit',limit);
   if(useToken&&token)request.set('token',token);else if(frame?.token)request.set('release',frame.token);
   const value=await get((legacy?'/api/research/games?':'/api/research/markets?')+request);
   if(!Array.isArray(value.rows))throw Error('Stored read response has no rows array.');
   return value;
  }
  let value;if(token&&frame?.token===token&&matchingPage)value=frame;else{try{value=await readList(true);}catch(error){if(!token||!error.snapshotExpired||version!==sequence)throw error;value=await readList(false);}}
  if(version!==sequence)return;
  function showCatalog(){frame=value;frameKey=key;feeSummary(value.fee_mode);window.predictDataPage=value;scopeSummary(value.reference_scope,query);
   const recent=value.schema==='predict-market-history-1', current=state();
   if(value.token)current.set('token',value.token);
   const display=new URLSearchParams(current);
   if(recent&&offset===0&&!query.has('market'))display.delete('token');
   history.replaceState(null,'',gamesPath+'?'+display);
   resultHeadings(recent,historical);
   catalogLayout({loading:recent&&value.snapshot_state==='preparing',rows:value.rows.length>0});
   if(recent)recentActions(value);
   $('refresh').hidden=recent;
   if(recent&&!recentFiltersOpened){
    recentFiltersOpened=true;
   }else if(!recent&&compactPending)$('data-filter-panel').open=true;
   $('catalog-rows').replaceChildren(...value.rows.map(row=>legacy?gameRow(row):recent?recentCaptureRow(row,current,openCatalogSelection,value.token):marketRow(row,current,openCatalogSelection)));
   if(!query.has('game')&&!query.has('game_key')&&!query.has('market'))restoreCatalogPosition(key,offset);
   $('catalog-status').textContent=recent?recentStatus(value):`${value.total.toLocaleString()} ${legacy?(value.total===1?'game':'games'):(value.total===1?'market':'markets')}${query.get('calculation_status')?' · '+readable(query.get('calculation_status'))+' EV filter':''}`;
   $('catalog-snapshot').textContent=recent?(value.captured_at?`Prepared ${dateTime(value.captured_at)}. Last seen shows the latest saved SportsGameOdds prices.`:''):
    `${legacy?'Historical source evidence':'Stored comparisons'} as of ${dateTime(value.captured_at)}.${legacy?' This view does not establish current snapshot eligibility.':' Refresh to read newer captures.'}`;
   $('page').textContent=value.rows.length?`${value.offset+1}–${value.offset+value.rows.length} of ${value.total}`:recent?'':'No market comparisons match these filters.';
  }
  showCatalog();
  async function readSelection(endpoint,request){
   if(value.token)request.set('token',value.token);
   try{return await get(endpoint+request);}catch(error){
    if(!error.snapshotExpired||version!==sequence)throw error;
    value=await readList(false);
    if(version!==sequence)return;
    showCatalog();if(value.token)request.set('token',value.token);else request.delete('token');
    return get(endpoint+request);
   }
  }
  if(query.get('market')){
   const request=new URLSearchParams({market_id:query.get('market'),pull_id:query.get('pull')||''});
   if(query.get('offer')){request.set('offer_id',query.get('offer'));request.set('revision',query.get('revision')||'');}
   const detail=await readSelection('/api/research/market?',request);
   if(version!==sequence)return;
   const captured=detail.row;
   const preparedTitle=value.schema==='predict-market-history-1'&&value.rows.find(row=>row.id===captured.id&&row.pull_id===captured.pull_id)?.title;
   const title=captured.title===captured.event_id?preparedTitle:captured.title;
   $('game-detail').hidden=false;$('game-title').textContent=(title&&title!==captured.event_id?title:'Game name unavailable')+' · '+readable(captured.family);
   renderMarket($('game-content'),detail,{
    positive:query.get('calculation_status')==='positive',includeAlternates:query.get('include_alternates')==='1',activeTab:query.get('market_tab'),
    onTab:tab=>{const next=state();next.set('market_tab',tab);history.replaceState(null,'',gamesPath+'?'+next);},
    onSelect:(offer,button)=>openMarketInput(offer,button,detail.row.pull_id),
    onCapture:capture=>{const next=state();next.set('market',capture.market_id||detail.row.id);next.set('pull',capture.pull_id);for(const key of ['offer','revision','market_tab'])next.delete(key);navigate(next);}
   });
   if(query.get('offer')){$('input-title').textContent='Exact headline offer';inputCleanup?.();inputCleanup=renderMarketInput($('input-content'),detail);if(!$('input-detail').open)$('input-detail').showModal();}
   else if(!restoreMarketPosition(query))$('game-detail').scrollIntoView({block:'start'});
   return;
  }
  const legacyKey=['bet_id','quote_key','id','line'].find(key=>query.has(key));
  if(legacyKey&&!query.get('bet')){
   const lookup=new URLSearchParams(applied);lookup.set('limit','50');lookup.set(legacyKey==='bet_id'||legacyKey==='line'?'exact_bet_id':'contract_id',query.get(legacyKey));
   const resolved=await readSelection('/api/research/catalog?',lookup);if(version!==sequence)return;
   if(resolved.rows?.length===1){const row=resolved.rows[0],next=state();next.set('game',row.game_id);next.set('provider',row.provider);next.set('bet',row.id);next.set('revision',row.revision);for(const key of ['bet_id','quote_key','id','line'])next.delete(key);navigate(next,true);return;}
   if(resolved.rows?.length){$('catalog-status').textContent+=' Saved selection has several retained source observations; inspect an exact record below.';selectedGame=resolved.game||{title:'Saved exact bet observations',sport:resolved.rows[0].sport,identity_status:'separate source observations',records:resolved.rows.length};renderGame(resolved,query);return;}
   $('catalog-status').textContent+=' The bookmarked exact observation is no longer in current storage; no substitute has been selected.';
  }
  let game=query.get('game');if(!game&&query.get('game_key'))game='canonical:'+query.get('game_key');
  if(game){const gameQuery=new URLSearchParams(applied);Object.entries({game_id:game,offset:query.get('record_offset')||'0',limit}).forEach(([k,v])=>gameQuery.set(k,v));
   const detail=await readSelection('/api/research/game?',gameQuery);
   if(version!==sequence)return;selectedGame=detail.game||value.rows.find(row=>row.id===game);renderGame(detail,query);if(query.get('capture')==='checkpoints'&&selectedGame?.experiment){const e=selectedGame.experiment;await inspectExperiment(e.id,e.revision,query.get('case'),null,{updateURL:false});}}
  await inspectInput(query,version);

 }catch(error){if(version===sequence){
  const previous=window.predictDataPage;
  const message=error.status===429||error.status===503?'Stored reads are busy.':
   error.status?error.message:'The stored view is temporarily unavailable.';
  if(!previous?.rows?.length)window.predictDataPage=null;
  $('catalog-status').textContent='Stored data could not load. '+message;
  catalogLayout({rows:Boolean(previous?.rows?.length)});
  if(query.get('offer')){$('input-content').replaceChildren(node('p',message+' The exact selection has not been substituted.'));if(!$('input-detail').open)$('input-detail').showModal();}
  if(query.get('market')||query.get('game')||query.get('game_key')){$('game-detail').hidden=false;$('game-title').textContent='Game could not load';$('game-content').replaceChildren(node('p',message));}
  else{
   if(previous?.rows?.length)$('catalog-status').textContent+=' The table below is the last successful read.';
   $('refresh').hidden=defaultMarket;
   $('refresh-recent').hidden=!defaultMarket;
   $('refresh-recent').textContent='Try again';
   if(!defaultMarket)$('catalog-status').textContent+=' Refresh stored data to try again.';
  }
 }}
 finally{loading=false;if(loadQueued){loadQueued=false;runLoad(sequence);}else{busy=false;controls();}}
}
$('catalog-filters').onsubmit=event=>{
 event.preventDefault();
 const q=formFilters(), previous=state();
 if($('data-rows').value!=='50')q.set('data_rows',$('data-rows').value);
 if($('data-view').value)q.set('view',$('data-view').value);
 else if(previous.get('view')==='captures'||q.get('search')||q.get('sport')||q.get('date')||q.get('family'))q.set('view','captures');
 for(const key of ['event_id','game_start','game','game_key','upcoming_game','upcoming_start','game_filters'])if(previous.has(key))q.set(key,previous.get(key));
 if(q.get('provider')&&q.get('provider')!=='sportsgameodds')q.set('reference_scope','all');
 navigate(q);
};
$('clear').onclick=()=>{const previous=state();if(previous.has('event_id')){const q=new URLSearchParams({view:'history'});for(const key of ['event_id','game_start','provider','upcoming_game','upcoming_start','game_filters'])if(previous.has(key))q.set(key,previous.get(key));navigate(q);}else location.assign('/games');};$('refresh').onclick=()=>{const q=state();q.delete('token');navigate(q,true);};
$('refresh-recent').onclick=()=>{const q=state();for(const key of ['token','offset'])q.delete(key);navigate(q,true);};
$('search-older-captures').onclick=()=>{$('data-filter-panel').open=true;$('date').focus();};
for(const [id,direction]of [['previous',-1],['next',1]])$(id).onclick=()=>{const q=state(),offset=Number(q.get('offset')||0);q.set('offset',String(direction>0?frame.next_offset:Math.max(0,offset-Number(rowsPerPage(q)))));if(frame.token)q.set('token',frame.token);for(const key of ['market','market_tab','pull','offer','game','bet','revision','capture','record_offset'])q.delete(key);navigate(q);};
$('close-game').onclick=()=>{
 const q=state();
 if(scopedHistoryDetail(q)){
  for(const key of ['market','market_tab','pull','offer','game','game_key','bet','revision','capture','record_offset'])q.delete(key);
  navigate(q);
 }else if(q.has('upcoming_game'))location.assign(upcomingGameHref(q));
 else location.assign('/games');
};
$('close-detail').onclick=()=>$('input-detail').close();
$('input-detail').addEventListener('close',()=>{inputCleanup?.();inputCleanup=null;if(suppressInputClose){suppressInputClose=false;return;}const q=state();for(const key of ['offer','bet','revision','saved_bet','selection','line','id','bet_id','quote_key','contract'])q.delete(key);if(!hasSavedSession(q))q.delete('capture');history.pushState(null,'',gamesPath+'?'+q);restoreMarketPosition(q);});
$('experiment-detail').addEventListener('close',()=>{if(suppressExperimentClose){suppressExperimentClose=false;return;}const q=state();if(q.get('capture')==='checkpoints'){q.delete('capture');q.delete('case');history.pushState(null,'',gamesPath+'?'+q);}});
window.addEventListener('pagehide',()=>{if(frame?.token&&!preparedToken(frame.token))fetch('/api/research/read?token='+encodeURIComponent(frame.token),{method:'DELETE',headers:{'Content-Type':'application/json'},keepalive:true});});
window.addEventListener('popstate',load);
load();
