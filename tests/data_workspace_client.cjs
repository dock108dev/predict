// Deterministic browser-controller regression using the repo's existing DOM harness.
// The real data.js controls navigation/fetches; evidence renderers are outside this test.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const {Element}=require('./ev07_dom.cjs');
Element.prototype.scrollIntoView=function(){};
Element.prototype.showModal=function(){this.open=true;};
Element.prototype.close=function(){this.open=false;this.onclose?.();};
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const game={id:'canonical:fixture-game',title:'Away at Home',sport:'NCAAB',start_at:'2026-11-24T00:00:00Z',identity_status:'canonical',records:1,books:['kalshi','fanduel'],markets:['spread'],source_events:[{provider:'sportsgameodds',event_id:'received-game'}],latest_received_at:'2026-11-23T21:00:00Z',experiment:null,calculation_counts:{positive:0,negative:1,unavailable:0},best_net_ev_percent:'-3'};
const row={id:'sgo:negative-bet',game_id:game.id,revision:'exact-input-revision',kind:'sgo',title:game.title,sport:'NCAAB',provider:'sportsgameodds',original_bookmaker_id:'kalshi',represented_venue:'kalshi',family:'spread',period:'full_game',outcome:'home',line:'-4.5',main_role:'main',price:'+110',price_units:'american_odds',available:true,times:{source_at:'2026-11-23T20:59:59Z',received_at:'2026-11-23T21:00:00Z'},calculation:{status:'negative',display:'-3%',net_ev_percent:'-3',reason:null}};
const market={id:'source:sportsgameodds:received-game|spread|full_game',revision:'market-revision',game_id:game.id,title:game.title,sport:game.sport,start_at:game.start_at,family:'spread',period:'full_game',pull_id:'authentic-pull',state:'complete',received_at:game.latest_received_at,headline:{...row,venue:'kalshi'},reason:null};
const marketDetail=()=>({row:structuredClone(market),offers:[structuredClone(market.headline)],reference_inputs:[],history:[],selected_offer:structuredClone(market.headline),provider_requests:0});
const listing=(token='fresh-token')=>({token,total:1,offset:0,next_offset:null,captured_at:'2026-11-23T21:00:00Z',counts:{canonical_games:1,source_local_games:0},rows:[structuredClone(game)]});
const detail=()=>({game:structuredClone(game),total:1,offset:0,next_offset:null,rows:[structuredClone(row)]});
const input=()=>({...structuredClone(row),captured_at:'2026-11-23T21:00:00Z'});
const initial='?sport=NCAAB&search=Away&provider=sportsgameodds&reference_scope=selected';
const dataPage=fs.readFileSync('app/dashboard/opportunity_static/current/data.html','utf8');
function mountCatalog($){
 const scroll=new Element('div'), head=new Element('thead'), headings=new Element('tr');
 scroll.className='catalog-scroll';
 $('catalog').append(scroll);
 scroll.append($('catalog-table'));
 $('catalog-table').append(head,$('catalog-loading'),$('catalog-rows'));
 head.append(headings);
 const markup=dataPage.match(/<table id="catalog-table"[\s\S]*?<\/table>/)[0];
 for(const match of markup.matchAll(/<th\b([^>]*)>([^<]*)<\/th>/g)){
  const heading=new Element('th');heading.hidden=match[1].includes('hidden');heading.textContent=match[2];headings.append(heading);
 }
 $('catalog-loading').setAttribute('aria-hidden','true');
 for(const match of markup.matchAll(/<tr class="landing-skeleton-row">([\s\S]*?)<\/tr>/g)){
  const row=new Element('tr');row.className='landing-skeleton-row';
  for(const cellMarkup of match[1].matchAll(/<td\b([^>]*)>/g)){
   const cell=new Element('td');cell.hidden=cellMarkup[1].includes('hidden');row.append(cell);
  }
  row.cells=row.children;
  $('catalog-loading').append(row);
 }
 $('catalog-loading').rows=$('catalog-loading').children;
}
function harness(query=initial,{mobile=false}={}){
 document.body=new Element('body');
 for(const match of dataPage.matchAll(/id="([^"]+)"/g)){const el=new Element('div');el.id=match[1];document.body.append(el);}
 const $=id=>document.getElementById(id),listeners={},calls=[],historyEntries=['/data'+query];let historyIndex=0;
 mountCatalog($);
 const location={pathname:'/data',search:query,assign:url=>locate(url)};
 function locate(url){const parsed=new URL(url,'http://fixture');location.pathname=parsed.pathname;location.search=parsed.search;}
 const history={replaceState(_,__,url){historyEntries[historyIndex]=url;locate(url);},pushState(_,__,url){historyEntries.splice(++historyIndex);historyEntries.push(url);locate(url);},back(){assert(historyIndex>0,'history must have a prior owner selection');locate(historyEntries[--historyIndex]);listeners.popstate?.();}};
 document.querySelectorAll=selector=>selector==='#catalog th'?$('catalog').querySelectorAll('th'):document.body.querySelectorAll(selector);
 const listEndpoint=(query.includes('game=')||query.includes('view=history'))?'/api/research/games':'/api/research/markets';
 const window={addEventListener(type,fn){listeners[type]=fn;},location};
 document.addEventListener=window.addEventListener;
 const context={document,window,history,location,URLSearchParams,URL,Blob,Date,Intl,JSON,Math,Number,String,Error,AbortController,AbortSignal,DOMException,EventTarget,Event,console,
  matchMedia:()=>({matches:mobile}),
  referenceOnly:value=>value.original_bookmaker_id==='fanduel',isTradingVenue:value=>['kalshi','polymarket','polymarket_us','novig','prophetx','prophetexchange'].includes(value),tradingContext:()=>false,
  hasSavedSession:()=>false,renderSavedSession:()=>{throw Error('unexpected legacy source read');},renderSavedCapture:()=>{throw Error('unexpected capture source read');},inspectExperiment:()=>{throw Error('unexpected checkpoint read');},closeExperiment:()=>{},
  renderInput(root,value){root.replaceChildren(new Element('p'));root.children[0].textContent='Exact evidence '+value.id+' '+value.revision;return ()=>{};},
  fetch:(url,options={})=>new Promise((resolve,reject)=>{const call={url:String(url),options,resolve,reject,settled:false,aborted:false};calls.push(call);options.signal?.addEventListener('abort',()=>{call.aborted=true;if(!call.settled){call.settled=true;reject(new DOMException('Aborted','AbortError'));}},{once:true});})};
 context.clock=value=>new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',month:'short',day:'numeric',hour:'numeric',minute:'2-digit',timeZoneName:'short'}).format(new Date(value));
 context.watchQuoteLanes=()=>{};
 let elapsed=0;
 const deadlines=new Map();
 context.performance={now:()=>elapsed};
 context.setTimeout=(fn,delay)=>{deadlines.set(fn,elapsed+delay);return fn;};
 context.clearTimeout=fn=>deadlines.delete(fn);
 context.adjustViewport=()=>{};
 context.visibleDashboardRow=()=>true;
 $('data-upcoming-filters').elements={namedItem:()=>new Element('input')};
 function advance(ms) {
   elapsed+=ms;
   for(const [fn,at] of [...deadlines]) if(at<=elapsed && deadlines.delete(fn)) fn();
 }
 const strip=source=>source.replace(/^import .*;\n/gm,'').replace(/export /g,'');
 Object.assign(context,vm.runInNewContext('(()=>{'+strip(fs.readFileSync('app/dashboard/opportunity_static/current/comparison-board.js','utf8'))+';return {american,rational};})()',context));
 Object.assign(context,vm.runInNewContext('(()=>{'+strip(fs.readFileSync('app/dashboard/opportunity_static/current/workspace-format.js','utf8'))+';return {dateTime,venue,percent,odds,selection,number,readable,fairOdds};})()',context));
 for(const [file,exports] of [
  ['workspace-ui.js','byId,link,makeRowClickable,node,pct,readJSON'],
  ['dashboard-committed.js','compareReadTimes,dashboardQuotes'],
  ['workspace-quote-lanes.js','quoteFreshnessChanges,quoteWasInterrupted'],
  ['dashboard-price-evidence.js','calculationReason,referenceComparisons,quoteContext,quoteIdentity,quoteExecutionReason,novigDepth,afterFeeOdds'],
  ['dashboard-delivery.js','quoteClock,markDelivery,noteDeliveryResponse,inViewport,deliveryHeaders'],
  ['price-pair.js','pairPanel,implied'],
  ['price-math.js','priceMath,nativePriceMath'],
 ]) Object.assign(context,vm.runInNewContext('(()=>{'+strip(fs.readFileSync('app/dashboard/opportunity_static/current/'+file,'utf8'))+';return {'+exports+'};})()',context));
 context.bookName=context.venue;
 Object.assign(context,vm.runInNewContext('(()=>{'+strip(fs.readFileSync('app/dashboard/opportunity_static/current/data-market.js','utf8'))+';return {marketRow,recentCaptureRow,renderMarket,renderMarketInput,nativeHistoryPanel,paperHistory};})()',context));
 Object.assign(context,vm.runInNewContext('(()=>{'+strip(fs.readFileSync('app/dashboard/opportunity_static/current/data-upcoming.js','utf8'))+';return {cancelUpcoming,isUpcomingData,showUpcoming,upcomingGameHref};})()',context));
 vm.runInNewContext(fs.readFileSync('app/dashboard/opportunity_static/current/data.js','utf8').replace(/^import .*;\n/gm,''),context,{filename:'data.js'});
 const path=call=>new URL(call.url,'http://fixture').pathname;
 async function reply(endpoint,value,status=200){const call=calls.find(call=>!call.settled&&!call.aborted&&path(call)===(endpoint==='/api/research/games'?listEndpoint:endpoint));assert(call,'expected pending '+endpoint+'; got '+calls.filter(call=>!call.settled).map(call=>call.url));call.settled=true;call.resolve({ok:status>=200&&status<300,status,headers:new Headers(),json:async()=>structuredClone(endpoint==='/api/research/games'&&listEndpoint.endsWith('markets')&&value.rows?{...value,rows:[market]}:value)});await tick();await tick();return call;}
 const count=endpoint=>calls.filter(call=>path(call)===(endpoint==='/api/research/games'?listEndpoint:endpoint)).length;
 const pending=()=>calls.filter(call=>!call.settled&&!call.aborted);
 const clickOpen=()=>{const link=$('catalog-rows').querySelector('a');assert(link,'a real Open game link must be rendered');link.onclick({button:0,preventDefault(){}});};
 async function pump(){for(let n=0;n<12;n++){await tick();const call=pending()[0];if(!call)return;if(path(call)==='/api/research/games'||path(call)==='/api/research/markets')await reply(path(call),listing());else if(path(call)==='/api/research/market')await reply(path(call),marketDetail());else if(path(call)==='/api/research/game')await reply(path(call),detail());else if(path(call)==='/api/research/input')await reply(path(call),input());else throw Error('Unexpected passive route '+call.url);}throw Error('Navigation did not settle');}
 return {$,calls,count,pending,reply,clickOpen,pump,history,location,advance,query:()=>new URLSearchParams(location.search)};
}
const scenarios={
 async quote_deadlines(){
  // Match browser append(string) in the small repository DOM fixture.
  Object.defineProperties(Element.prototype,{
    firstChild:{get(){return this.children.at(0);}},lastChild:{get(){return this.children.at(-1);}},
  });
  const append=Element.prototype.append;
  Element.prototype.append=function(...nodes) {
    append.apply(this,nodes.map(value=>typeof value==='string' ? Object.assign(new Element('span'),{textContent:value}) : value));
  };
  const h=harness('?sport=NBA');
  const endpoint='/api/research/data-upcoming';
  const text=()=>h.$('data-upcoming-results').textContent;
  const clock=ms=>new Date(Date.parse('2026-12-20T15:00:00Z')+ms).toISOString();
  const quote={book:'novig',side:'away',line:'16.5',label:'Army',offer_id:'venue',pull_id:'pull1',revision:'A',
    american:178,posted_probability:'9/25',observed_quantity:'20500',observed_purchase_usd:'73.80',
    fair_odds:'+150',ev:'1/10',reference_checked_at:clock(0),
    quote_authority:{environment:'production',eligible:true,book_valid_until:clock(4000),reference_valid_until:clock(2000)}};
  const frame=(ms,...main)=>({read_at:clock(ms),total:1,offset:0,page_size:25,next_offset:null,rows:[{
    id:'fixture',sport:'NBA',starts_at:clock(3600000),title:'Army at Rutgers',markets:{spread:{main}}}]});
  await h.reply(endpoint,frame(0,quote));
  assert.equal(h.$('data-upcoming-status').textContent,'1 game');
  assert.match(text(),/20,500 contracts at 36¢ · \$73.80/);
  assert.match(text(),/Fair \+150/);
  assert.doesNotMatch(text(),/Saved/);
  h.advance(2000);
  assert.match(text(),/Saved fair \+150/);
  assert.match(text(),/Recorded EV/);
  assert.doesNotMatch(text(),/Saved price|Saved depth/);
  h.$('data-upcoming-refresh').onclick();
  h.advance(2000);
  // Both deadlines have passed. Only the sportsbook comparison is historical.
  const observed=()=>{
    assert.match(text(),/Recheck before execution/);
    assert.match(text(),/20,500 contracts at 36¢ · \$73.80/);
    assert.match(text(),/Saved fair \+150/);
    assert.match(text(),/Recorded EV \+10\.00%/);
    assert.doesNotMatch(text(),/Saved price|Saved depth/);
  };
  observed();
  await h.reply(endpoint,null,304);
  observed();
  // Lost wake. Reconcile and accept a price even with no fair reference.
  h.advance(5000);
  const moved={...quote,revision:'B',pull_id:'pull2',posted_probability:'.35',observed_quantity:'16000',
    observed_purchase_usd:'56',fair_odds:null,ev:null,quote_authority:{...quote.quote_authority,
      eligible:false,reason:'reference_unavailable',book_valid_until:clock(14000),reference_valid_until:null}};
  await h.reply(endpoint,frame(9000,moved));
  assert.match(text(),/16,000 contracts at 35¢/);
  assert.match(text(),/EV unavailable/);
  assert.doesNotMatch(text(),/Saved/);
  h.$('data-upcoming-refresh').onclick();
  await h.reply(endpoint,frame(8000,quote));
  assert.match(text(),/16,000 contracts at 35¢/);
  h.$('data-upcoming-refresh').onclick();
  h.advance(6000);
  await h.reply(endpoint,frame(10000,{...moved,revision:'C',observed_quantity:'8000',observed_purchase_usd:'28'}));
  assert.match(text(),/8,000 contracts at 35¢/);
  assert.match(text(),/EV unavailable/);
  assert.doesNotMatch(text(),/Saved price|Saved depth/);
  h.$('data-upcoming-refresh').onclick();
  // A new quote can lose action authority before the exact pair goes stale.
  const next={...quote,revision:'D',pull_id:'pull4',reference_checked_at:clock(15000),
    quote_authority:{...quote.quote_authority,book_valid_until:clock(16000),reference_valid_until:clock(30000)}};
  await h.reply(endpoint,frame(15000,next));
  assert.doesNotMatch(text(),/Recheck before execution/);
  h.advance(1000);
  assert.match(text(),/Recheck before execution/);
  assert.match(text(),/Fair \+150/);
  assert.match(text(),/EV \+10\.00%/);
  assert.doesNotMatch(text(),/Saved|Recorded EV/);
  h.$('data-upcoming-refresh').onclick();
  await h.reply(endpoint,frame(17000));
  assert.doesNotMatch(text(),/contracts/);
  // A genuinely interrupted venue moves to the game detail's historical list.
  const detail=harness('?sport=NBA&upcoming_game=fixture');
  const past=frame(17000);
  past.rows[0].markets.spread={main:[],references:[],alternates:[],last_observed:[{
    ...next,last_observed:true,ev:null,recorded_ev:'10',reference_status:'last_known',
    quote_authority:{...next.quote_authority,eligible:false,reason:'native_book_gap'},
  }]};
  await detail.reply(endpoint,past);
  const history=detail.$('data-upcoming-results').textContent;
  assert.match(history,/Last observed venue offers/);
  assert.match(history,/Saved price/);
  assert.match(history,/Saved depth · 20,500 contracts at 36¢/);
  assert.match(history,/Recorded EV \+10\.00%/);
 },
 async prepared_loading_lifecycle(){
  const h=harness('?view=captures',{mobile:true}), endpoint='/api/research/markets';
  const state=(snapshot_state,rows=[])=>({schema:'predict-market-history-1',snapshot_state,rows,total:rows.length,offset:0});
  const loading=h.$('catalog-loading'), retry=h.$('refresh-recent'), older=h.$('search-older-captures');
  assert.equal(loading.hidden,false);
  assert.deepEqual(loading.rows[0].cells.filter(cell=>!cell.hidden).map(cell=>cell.dataset.label),
   ['Game / market','Saved venue price','Evidence','Capture']);
  await h.reply(endpoint,state('preparing'));
  assert.equal(loading.hidden,false);assert.equal(retry.textContent,'Check again');
  await tick();assert.equal(h.count(endpoint),1,'A warming view waits for an explicit check');
  retry.onclick();await h.reply(endpoint,state('unavailable'));
  assert.equal(loading.hidden,true);assert.equal(retry.textContent,'Try again');
  retry.onclick();await h.reply(endpoint,state('ready'));
  assert.equal(loading.hidden,true);assert.equal(retry.hidden,true);assert.equal(older.hidden,false);
  older.onclick();assert.equal(h.$('data-filter-panel').open,true);assert.equal(document.activeElement,h.$('date'));
  assert.equal(h.count(endpoint),3);assert.equal(h.pending().length,0);
 },
 async rapid_open(){const h=harness();await h.reply('/api/research/games',listing());h.clickOpen();h.clickOpen();assert.equal(h.count('/api/research/games'),1,'Open game must reuse the valid captured game list');assert.equal(h.count('/api/research/market'),1,'rapid same-game clicks must share one read');await h.reply('/api/research/market',marketDetail());assert.equal(h.$('game-title').textContent,game.title+' · spread');assert.equal(h.$('catalog').hidden,false);assert.equal(h.query().get('sport'),'NCAAB');assert.equal(h.query().get('search'),'Away');assert.equal(h.pending().length,0);},
 async busy_token_read(){const h=harness(initial+'&token=existing-token');await h.reply('/api/research/games',{error:'Catalog read capacity reached; close another view.'},429);assert.equal(h.count('/api/research/games'),1,'429 must not be retried as an expired token');assert.equal(h.pending().length,0);assert.match(h.$('catalog-status').textContent,/busy|capacity/i);assert(!h.$('catalog-status').textContent.startsWith('1 games'));assert.equal(h.query().get('token'),'existing-token');},
 async busy_game_read(){const h=harness();await h.reply('/api/research/games',listing());h.clickOpen();await h.reply('/api/research/market',{error:'Too Many Requests'},429);assert.equal(h.count('/api/research/games'),1);assert.equal(h.count('/api/research/market'),1);assert.equal(h.pending().length,0);assert.match(h.$('game-content').textContent,/busy|retry|Refresh/i);assert.equal(h.$('game-title').textContent,'Game could not load');assert.equal(h.query().get('token'),'fresh-token');},
 async expired_token_once(){const h=harness(initial+'&token=expired-token');await h.reply('/api/research/games',{error:'Catalog snapshot expired or filters changed; refresh data.'},422);assert.equal(h.count('/api/research/games'),2);const retry=h.pending()[0];assert(!new URL(retry.url,'http://fixture').searchParams.has('token'));await h.reply('/api/research/games',listing('replacement-token'));assert.equal(h.query().get('token'),'replacement-token');assert.equal(h.query().get('sport'),'NCAAB');assert.equal(h.$('catalog-rows').children.length,1);assert.equal(h.pending().length,0);const failed=harness(initial+'&token=expired-token');await failed.reply('/api/research/games',{error:'Catalog snapshot expired; refresh data.'},422);await failed.reply('/api/research/games',{error:'Catalog snapshot expired; refresh data.'},422);assert.equal(failed.count('/api/research/games'),2,'one expiry refresh only');assert.equal(failed.pending().length,0);assert.match(failed.$('catalog-status').textContent,/could not load/i);},
 async expired_game_once(){const h=harness();await h.reply('/api/research/games',listing());h.clickOpen();await h.reply('/api/research/market',{error:'Catalog snapshot expired; refresh data.'},422);assert.equal(h.count('/api/research/games'),2);const refresh=new URL(h.pending()[0].url,'http://fixture');assert(!refresh.searchParams.has('token'));assert.equal(refresh.searchParams.get('release'),'fresh-token');await h.reply('/api/research/games',listing('replacement-token'));const gameRead=h.pending().find(call=>new URL(call.url,'http://fixture').pathname==='/api/research/market');assert.equal(new URL(gameRead.url,'http://fixture').searchParams.get('token'),'replacement-token');await h.reply('/api/research/market',marketDetail());assert.equal(h.count('/api/research/market'),2);assert.equal(h.$('game-title').textContent,game.title+' · spread');assert.equal(h.query().get('token'),'replacement-token');assert.equal(h.pending().length,0);},
 async direct_back_reload(){const direct=initial+'&token=fresh-token&game='+encodeURIComponent(game.id)+'&bet='+encodeURIComponent(row.id)+'&revision='+row.revision;const h=harness(direct);await h.pump();assert.equal(h.$('input-detail').open,true);assert.match(h.$('input-content').textContent,/exact-input-revision/);assert.equal(h.count('/api/research/games'),1);const request=new URL(h.calls.find(call=>call.url.startsWith('/api/research/input?')).url,'http://fixture');assert.equal(request.searchParams.get('revision'),row.revision);h.$('close-detail').onclick();assert(!h.query().has('bet'));assert.equal(h.query().get('game'),game.id);h.history.back();await h.pump();assert.equal(h.query().get('bet'),row.id);assert.equal(h.query().get('revision'),row.revision);assert.equal(h.query().get('sport'),'NCAAB');assert.equal(h.$('input-detail').open,true);const reload=harness(h.location.search);await reload.pump();assert.equal(reload.query().get('game'),game.id);assert.equal(reload.query().get('bet'),row.id);assert.equal(reload.query().get('search'),'Away');assert.equal(reload.$('input-detail').open,true);assert.match(reload.$('input-content').textContent,/exact-input-revision/);},
 async market_exact_reload(){const h=harness();await h.reply('/api/research/games',listing());h.clickOpen();assert.equal(h.count('/api/research/market'),1);const exact=new URL(h.pending()[0].url,'http://fixture').searchParams;assert.equal(exact.get('pull_id'),market.pull_id);assert.equal(exact.get('offer_id'),row.id);assert.equal(exact.get('revision'),row.revision);await h.reply('/api/research/market',marketDetail());assert(h.$('input-detail').open);assert.match(h.$('input-content').textContent,/-3.00%/);assert.equal(h.query().get('market'),market.id);assert.equal(h.query().get('pull'),market.pull_id);const reload=harness(h.location.search);await reload.pump();assert(reload.$('input-detail').open);assert.equal(reload.query().get('offer'),row.id);assert.equal(reload.query().get('revision'),row.revision);assert.equal(reload.query().get('pull'),market.pull_id);},
 async market_expired_exact(){const selected=initial+'&market='+encodeURIComponent(market.id)+'&pull='+market.pull_id+'&offer='+encodeURIComponent(row.id)+'&revision='+row.revision+'&token=expired';const h=harness(selected);await h.reply('/api/research/games',{error:'Catalog snapshot expired; refresh data.'},422);await h.reply('/api/research/games',listing('reopened'));const request=new URL(h.pending()[0].url,'http://fixture').searchParams;assert.equal(request.get('pull_id'),market.pull_id);assert.equal(request.get('offer_id'),row.id);assert.equal(request.get('revision'),row.revision);await h.reply('/api/research/market',{error:'Exact captured offer or revision differs; selection was not substituted.'},422);assert.equal(h.count('/api/research/market'),1);assert(h.$('input-detail').open);assert.match(h.$('input-content').textContent,/not been substituted/);assert.equal(h.query().get('revision'),row.revision);assert.equal(h.pending().length,0);},
 async legacy_history_view(){const h=harness(initial+'&view=history');await h.reply('/api/research/games',listing());assert.equal(h.$('data-view').value,'history');assert.match(h.$('catalog-rows').textContent,/EV coverage/);assert(!h.$('catalog-rows').textContent.includes('Best stored EV'));assert.match(h.$('catalog-snapshot').textContent,/does not establish current snapshot eligibility/);h.clickOpen();assert.equal(h.count('/api/research/game'),1);await h.reply('/api/research/game',detail());assert.match(h.$('game-content').textContent,/Received observations/);assert.equal(h.query().get('view'),'history');},
 async catalog_page_size(){
  const h=harness();
  const request=async value=>new URL((await h.reply('/api/research/markets',value)).url,'http://fixture').searchParams;
  assert.equal((await request(listing())).get('limit'),'50');
  h.$('data-rows').value='100';
  h.$('catalog-filters').onsubmit({preventDefault(){}});
  assert.equal((await request({...listing(),total:101,next_offset:100})).get('limit'),'100');
  assert.equal(h.query().get('data_rows'),'100');
  h.$('next').onclick();
  const next=await request({...listing(),total:101,offset:100});
  assert.equal(next.get('offset'),'100');
  assert.equal(next.get('limit'),'100');
  h.$('previous').onclick();
  assert.equal((await request(listing())).get('offset'),'0');
  h.$('clear').onclick();
  assert.equal(h.location.pathname,'/games');
  assert.equal(h.query().get('data_rows'),null);
  assert.equal(h.pending().length,0,'Leaving retained evidence must not start broad history work');
 },
 async contextual_scope_survives_filter_changes(){
  const h=harness('?view=history&event_id=received-game&game_start=2026-11-24T00%3A00%3A00Z&upcoming_game=fixture-game&upcoming_start=2026-11-24T00%3A00%3A00Z&game_filters=sport%3DNBA');
  await h.reply('/api/research/games',listing());
  h.$('search').value='Changed search';
  h.$('catalog-filters').onsubmit({preventDefault(){}});
  const changed=await h.reply('/api/research/games',listing());
  assert.equal(new URL(changed.url,'http://fixture').searchParams.get('event_id'),'received-game');
  assert.equal(h.query().get('game_start'),'2026-11-24T00:00:00Z');
  assert.equal(h.query().get('upcoming_game'),'fixture-game');
  assert.equal(h.query().get('game_filters'),'sport=NBA');
  h.$('clear').onclick();
  await h.reply('/api/research/games',listing());
  assert.equal(h.query().get('event_id'),'received-game','Clear only resets filters within this game');
  h.$('close-game').onclick();
  assert.equal(h.query().get('upcoming_game'),'fixture-game');
  assert.equal(h.query().get('sport'),'NBA');
  assert.equal(h.query().get('view'),null,'Back returns to the upcoming game rather than general history');
 },
 async historical_market_identity(){
  const canonical={...market,id:'canonical:fixture-game|spread|full_game'},early={market_id:market.id,pull_id:'early-source-pull',state:'complete',received_at:'2026-11-23T20:00:00Z'},current={...marketDetail(),row:{...canonical,previous_capture:early},history:[early],selected_offer:null};
  const h=harness();await h.reply('/api/research/markets',{...listing(),rows:[canonical]});
  h.$('catalog-rows').querySelectorAll('a')[1].onclick({button:0,preventDefault(){}});await h.reply('/api/research/market',current);
  h.$('game-content').querySelectorAll('button').find(button=>button.textContent==='History').onclick();
  h.$('game-content').querySelectorAll('button').find(button=>button.textContent.startsWith('Previous capture')).onclick();
  const request=new URL(h.pending()[0].url,'http://fixture').searchParams;
  assert.equal(request.get('market_id'),early.market_id,'History uses the selected capture own source-local identity');assert.equal(request.get('pull_id'),early.pull_id);assert(!request.has('offer_id'));assert(!request.has('revision'));assert.equal(h.query().get('sport'),'NCAAB');assert.equal(h.query().get('search'),'Away');
  const previous={...marketDetail(),row:{...market,pull_id:early.pull_id},selected_offer:null,history:[early]};await h.reply('/api/research/market',previous);assert.equal(h.query().get('market'),market.id);assert.equal(h.query().get('pull'),early.pull_id);assert.equal(h.count('/api/research/markets'),1);
  const reload=harness(h.location.search);await reload.reply('/api/research/markets',{...listing(),rows:[canonical]});const reopened=new URL(reload.pending()[0].url,'http://fixture').searchParams;assert.equal(reopened.get('market_id'),early.market_id);assert.equal(reopened.get('pull_id'),early.pull_id);await reload.reply('/api/research/market',previous);assert.equal(reload.pending().length,0);
  // Reloading uses the same DOM harness, so restore the original surface before Back.
  const back=harness(initial+'&token=fresh-token&market='+encodeURIComponent(canonical.id)+'&pull='+canonical.pull_id);await back.reply('/api/research/markets',{...listing(),rows:[canonical]});await back.reply('/api/research/market',current);back.$('game-content').querySelectorAll('button').find(button=>button.textContent==='History').onclick();back.$('game-content').querySelectorAll('button').find(button=>button.textContent.startsWith('Previous capture')).onclick();await back.reply('/api/research/market',previous);back.history.back();const returned=new URL(back.pending()[0].url,'http://fixture').searchParams;assert.equal(returned.get('market_id'),canonical.id);assert.equal(returned.get('pull_id'),canonical.pull_id);await back.reply('/api/research/market',current);assert.equal(back.pending().length,0);
 },
 async back_during_read(){const h=harness();await h.reply('/api/research/games',listing());h.clickOpen();assert.equal(h.count('/api/research/market'),1);h.history.back();await h.reply('/api/research/market',{...marketDetail(),row:{...market,title:'Obsolete response must never appear'}});await h.pump();assert.equal(h.query().get('market'),null);assert.equal(h.$('game-detail').hidden,true);assert.equal(h.$('catalog').hidden,false);assert(!h.$('game-content').textContent.includes('Obsolete response must never appear'));assert.equal(h.count('/api/research/games'),1);assert.equal(h.query().get('sport'),'NCAAB');}
};
const name=process.argv[2];assert(scenarios[name],'unknown scenario '+name);scenarios[name]().then(()=>console.log('Data controller passed: '+name)).catch(error=>{console.error(error);process.exitCode=1;});
