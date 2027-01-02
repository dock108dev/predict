import {paperControls} from './paper-review.js';
import {accountingFacts,accountingEvidence} from './settings-accounting.js';
import {applyTheme, readPreference, savePreference, timezone} from './desk-preferences.js';
import {groupOperatingIssues, operatingIssueTitle} from './operating-issues.js';
const $=id=>document.getElementById(id);
const node=(tag,text)=>{const item=document.createElement(tag);if(text!==undefined)item.textContent=text;return item;};
const known=value=>value==null||value===''?'—':String(value);
const words=value=>value==null?'':String(value).replaceAll('_',' ');
const names={sportsgameodds:'SportsGameOdds',the_odds_api:'The Odds API',kalshi:'Kalshi',polymarket_us:'Polymarket US',novig:'Novig',prophetx:'ProphetX',public_sportsbook:'Public sportsbook board'};
const sourceProblems={terminal_failure:'Worker stopped',unavailable:'Unavailable',accounting_hold:'Credit hold',retrying:'Retry pending'};
const ownerNames={dashboard_collector:'Dashboard collector',sportsbook_reference:'Sportsbook reference',direct_adapter:'Direct adapter',fee_catalog:'Fee catalog'};
const workerStates={receiving:'Receiving',running:'Running',starting:'Starting',quiet:'Scheduled idle',waiting:'Waiting',deferred:'Deferred',stalled:'Stalled',retrying:'Retry pending',failed:'Worker stopped',unavailable:'Unavailable',paused:'Paused',stopped:'Stopped',degraded:'Degraded'};
const workerReasons={
 waiting_for_scheduled_sgo_turn:'Waiting for scheduled refresh',no_pregame_markets:'No scheduled pregame markets in the current roster',
 waiting_for_scheduled_book_turn:'Next book refresh is scheduled',paper_worker_poll_overdue:'No worker poll during the last T−10 window',
 no_due_occurrences:'No T−10 occurrences due',no_ungraded_final:'No retained finals awaiting grading',
 no_active_pregame_events:'The current slate has no active pregame games.',
 sgo_manual_event_outside_active_slate:'This event is outside the active pregame slate.',
 sgo_exact_event_retrieval_incomplete:'Some requested games did not return.',
 sgo_reference_commit_unconfirmed:'The working reference commit could not be confirmed.',
 decision_window_open:'Decision window is open',awaiting_decision_commit:'Waiting for the decision commit deadline',
 dashboard_read_window_missed:'T−10 decision window missed',duplicate_decisions:'Duplicate decisions detected',
 dashboard_offer_evidence_unavailable:'A decision recorded missing offer evidence',retained_final_awaiting_grade:'A retained final is awaiting grading',
 protected_t10_capture:'Waiting for protected T−10 capture',source_commit_failed:'Publication could not commit',
 grade_commit_failed:'Grade could not commit',decision_commit_failed:'Decision could not commit',
 database_permission_denied:'Database permission denied',database_unavailable:'Database unavailable',
 paper_database_unavailable:'Paper database session unavailable',paper_database_schema_error:'Paper database schema error',
 paper_worker_start_failed:'Paper worker process could not start',paper_worker_exited:'Paper worker process exited',
 venue_turn_overdue:'Book refresh worker has stopped advancing',
 research_sql_runway:'PostgreSQL storage limit',
 current_observation_disk_free_floor:'Working filesystem free-space floor',
 research_retention_capacity:'Research storage limit',
 venue_receipt_overdue:'Book attempts have no new accepted receipt',vacuum_requires_migration_role:'Physical maintenance requires the migration role'
};
const reasonText=value=>workerReasons[value]||words(value);
const clock=value=>{if(!value)return 'Not reported';const date=new Date(value);return Number.isFinite(date.getTime())?date.toLocaleString('en-US',{timeZone:timezone(),timeZoneName:'short'}):'Not reported';};
const bytes=value=>value===null||value===undefined?'Unavailable':(Number(value)/1048576).toFixed(1)+' MiB';
let current=null,busy=false,refreshing=false,feeMode=null,feePending=false,feeRequested=false,feeNotice=null;
let adminRead=null, adminCheckedAt=null, feeUnconfirmed=false;
let issueSignature=null;
const sgoRefreshPath='/api/admin/sgo-refresh';
const sgoRefreshStates={queued:'Refresh queued. Awaiting collection.',running:'Refreshing SportsGameOdds…',
 complete:'Refresh completed.',partial:'Refresh partially completed.',failed:'Refresh failed.',
 refused:'Refresh refused.',unconfirmed:'Refresh outcome unconfirmed.'};
const sgoRefreshForm=$('sgo-refresh-form');
let sgoRefresh=null,sgoRuntime=null,sgoEnabled=null,sgoSending=false,sgoRead=null,sgoTimer;
let sgoFastPollUntil=0,sgoControlNotice='',sgoReadFailed=false,sgoDetailsKey,sgoPagesKey;
async function request(path,options={}) {const response=await fetch(path,{cache:'no-store',credentials:'same-origin',signal:AbortSignal.timeout(10000),...options});let value;try{value=await response.json();}catch{throw Error('Operating status is unavailable.');}if(!response.ok)throw Error(value.reason||value.error||'Operating control failed.');return value;}
function facts(root,values){
 const grid=node('dl');grid.className='research-detail-grid';
 for(const [label,value] of values){
  const missing=value==null||value===''||/^(Unavailable|Not reported|Unknown)( (of|\/) (Unavailable|Not reported|Unknown))?$/.test(value);
  const dd=node('dd',missing?'—':known(value));
  if(missing)dd.setAttribute('aria-label','Not reported');
  grid.append(node('dt',label),dd);
 }
 root.replaceChildren(grid);
}
function renderFeeMode(value){
 if(value&&typeof value.enabled==='boolean')feeMode=value;
 const checkbox=$('include-fees');checkbox.checked=feePending?feeRequested:feeMode?.enabled===true;checkbox.disabled=!feeMode||busy||refreshing||feePending||feeUnconfirmed;
 $('fee-mode-status').textContent=feeNotice||(feeMode?(feeMode.enabled?'':'Calculations assume zero fees.'):'Fee setting unavailable. Refresh status to retry.');
}
function renderPaper(paper) {
 const decisions=paper?.decisions,grading=paper?.grading;
 $('paper-workers').hidden=false;
 if(!decisions||!grading){$('paper-state').textContent='Decision and grading worker health unavailable.';return;}
 const worker=row=>[workerStates[row.state],reasonText(row.reason),
  row.retry_at?`Next attempt ${clock(row.retry_at)}`:null].filter(Boolean).join(' · ');
 const audit=row=>row.audit_error?reasonText(row.audit_error):clock(row.audit_checked_at);
 facts($('paper-state'),[
  ['T−10 decisions',worker(decisions)],
  ['Due / committed (recent)',decisions.due==null?'Unavailable':decisions.due+' / '+decisions.committed],
  ['Missing / missed / duplicate',decisions.missing==null?'Unavailable':decisions.missing+' / '+decisions.missed+' / '+decisions.duplicates],
  ['Decision audit',audit(decisions)],
  ['Last decision check / commit',clock(decisions.last_checked_at)+' / '+clock(decisions.last_committed_at||decisions.last_decision_at)],
  ['Grading',worker(grading)],['Retained finals awaiting grading',grading.pending_finals],
  ['Grading audit',audit(grading)],['Latest retained final available',clock(grading.last_final_available_at)],
  ['Last grading check / commit',clock(grading.last_checked_at)+' / '+clock(grading.last_committed_at)],
 ]);
}
function evidenceLink(label,query){const link=node('a',label);link.href='/admin?'+new URLSearchParams(query);return link;}
function renderRecentIssues(s){
 const issues=groupOperatingIssues(s.issues,{ignoreProviders:s.config?.aggregate_provider==='the_odds_api'?[]:['the_odds_api']});
 const cutoff=Date.now()-24*60*60*1000;
 const recent=issues.filter(issue=>Date.parse(issue.last_at)>=cutoff).slice(0,3);
 const earlier=issues.filter(issue=>!recent.includes(issue));
 const signature=JSON.stringify([recent,earlier]);
 if(issueSignature===signature)return;
 issueSignature=signature;

 const recentList=$('failure-list'),earlierList=$('earlier-failure-list'),active=document.activeElement;
 const interactions=new Map();
 for(const card of [...recentList.children,...earlierList.children]){
  if(card.dataset.issueKey)interactions.set(card.dataset.issueKey,{open:card.querySelector('details')?.open,focused:card.contains(active)});
 }
 let focusTarget=null;
 const issueCard=issue=>{
  const item=node('article');item.className='admin-operating-issue';
  item.dataset.issueKey=JSON.stringify([issue.provider,issue.code||issue.kind]);
  const prior=interactions.get(item.dataset.issueKey);
  item.append(node('h3',operatingIssueTitle(issue)));
  if(issue.impact)item.append(node('p',issue.impact));
  if(issue.next_action)item.append(node('p',issue.next_action));
  const timing=node('p',[clock(issue.last_at),issue.occurrences>1?`${issue.occurrences} occurrences`:null].filter(Boolean).join(' · '));
  timing.className='research-muted';item.append(timing);
  if(issue.attempt_ids.length===1)item.append(evidenceLink('Trace request evidence',{section:'data-flow',identity:issue.attempt_ids[0]}));
  if(issue.attempt_ids.length>1){
   const requests=node('details');requests.append(node('summary',`Request evidence (${issue.attempt_ids.length})`));
   requests.open=prior?.open===true;
   issue.attempt_ids.forEach((identity,index)=>requests.append(evidenceLink(`Trace request ${index+1}`,{section:'data-flow',identity})));
   item.append(requests);
  }
  if(prior?.focused)focusTarget=active.matches('summary')?item.querySelector('summary'):[...item.querySelectorAll('a')].find(link=>link.href===active.href);
  return item;
 };
 recentList.replaceChildren(...(recent.length?recent.map(issueCard):[node('p','No failures recorded in the last 24 hours.')]));
 $('earlier-failures').hidden=!earlier.length;
 $('earlier-failures-summary').textContent=`Earlier failures (${earlier.length})`;
 earlierList.replaceChildren(...earlier.map(issueCard));
 if(focusTarget){
  if(earlierList.contains(focusTarget))$('earlier-failures').open=true;
  focusTarget.focus({preventScroll:true});
 }
}
function renderOperatingEvidence(s){
 renderRecentIssues(s);
 const exclusions=(s.exclusions||[]).slice(0,100);
 $('mapping-exclusions').replaceChildren(node('p',exclusions.length?exclusions.length+' current admission exclusions':'No current admission exclusions reported. Retained receipt and reconciliation views show historical mapping evidence.'),...exclusions.map(item=>{
  const row=node('article');row.className='admin-operating-issue';
  row.append(node('p',[names[item.source]||item.source,item.market_id,reasonText(item.reason)].filter(Boolean).join(' · ')));
  const game=item.game_id||item.event_id||item.native_event_id;
  if(game)row.append(evidenceLink('Trace source event',{section:'data-flow',game}));
  return row;
 }));
}
function render() {
 renderFeeMode(feeMode);renderSgoRefresh();const s=current;if(!s)return;const healthy=s.data_runtime?.healthy!==false,running=healthy&&s.dispatch_enabled;
 const retryStop=healthy&&!running&&Boolean(s.cleanup_errors?.length);
 $('collection-state').textContent=!healthy?'Collection service unavailable':running?'Running'
  :retryStop?'Stop cleanup unconfirmed':s.data_runtime?.global_stopped?'Stopped'
  :s.config?.enabled===false?'Disabled in configuration':s.data_runtime?.reason_code==='data_runtime_not_dispatching'?'Dispatch blocked':'Stopped';
 const stop=document.querySelector('[data-control="stop"]'),resume=document.querySelector('[data-control="recover"]');stop.hidden=!running&&!retryStop;stop.textContent=retryStop?'Retry Stop':'Stop collection';resume.hidden=running;stop.disabled=busy||!healthy;resume.disabled=busy||!healthy||!!s.recovery?.reason;
 const storagePressure=s.background_work?.storage_maintenance;
 $('collection-problem').textContent=retryStop?'Retry Stop to confirm cleanup.'
  : healthy&&s.data_runtime?.reason_code==='data_runtime_not_dispatching'?'Collector heartbeat is current. Check source ownership and acquisition limits before resuming.'
  : healthy&&!running&&s.recovery?.reason?`Resume unavailable · ${reasonText(s.recovery.reason)}`
  : running&&storagePressure?.reason?operatingIssueTitle({code:storagePressure.reason}):'';
 const evidence=accountingEvidence(s);
 const retiredOddsApi=s.config?.aggregate_provider!=='the_odds_api';
 facts($('credits-state'),accountingFacts(s,clock));
 const hasHold=evidence.sportsgameodds.object_holds.length||evidence.sportsgameodds.interrupted_scans.length||evidence.the_odds_api.recovery_incident||evidence.the_odds_api.reserved_exposure||evidence.the_odds_api.uncertain_held_credits;
 $('hold-details').hidden=$('hold-link').hidden=!hasHold;
 $('hold-evidence').textContent=JSON.stringify(evidence,null,2);
 const paused=s.data_runtime?.paused_sources||[];
 const config=s.config||{};
 const sources=s.sources||[];
 const unlistedPauses=paused.filter(provider=>!sources.some(item=>item.provider===provider)).map(provider=>({provider}));
 const sourceConfigured=id=>paused.includes(id)||(id===(config.aggregate_provider||'sportsgameodds')
  ?config.aggregate_enabled!==false:config['direct_'+id+'_enabled']!==false&&['kalshi','polymarket_us'].includes(id));
 const rows=s.worker_health?.feeds||[...sources,...unlistedPauses].filter(p=>sourceConfigured(p.provider)).map(p=>{
  const states=Object.values(p.status||{});
  const problem=running&&!paused.includes(p.provider)&&(sourceProblems[p.worker_behavior]||(states.some(v=>v.state==='budget_delayed')?'Budget delayed':null));
  const availability=paused.includes(p.provider)?'Paused':!healthy?'Service unavailable':!running?'Stopped':problem||
   (p.worker_done?'Worker stopped':states.some(v=>v.state==='available')?'Available':'Waiting / unavailable');
  return {provider:p.provider,can_pause:true,availability,reason:problem&&p.next_action,
   last_accepted_at:p.last_valid_receipt_at||p.received_at||p.last_book_receipt_at};
 });
 const controls=new Set();
 const active=document.activeElement;
 const sourceFocus=$('source-rows').contains(active)?active:null;
 $('source-rows').replaceChildren(...rows.filter(p=>!retiredOddsApi||p.provider!=='the_odds_api').map(p=>{
  const row=node('tr'),isPaused=p.state==='paused'||paused.includes(p.provider);
  const owner=ownerNames[p.owner];
  const state=p.availability||workerStates[p.state]||words(p.state);
  for(const [label,value] of [['Source',[names[p.provider]||p.provider,owner].filter(Boolean).join(' · ')],
   ['Availability',state],['Last attempt',clock(p.last_attempt_at)],['Last accepted receipt',clock(p.last_accepted_at)],
   ['Last publication',clock(p.last_publication_at)]]){
   const cell=node('td',value);cell.dataset.label=label;
   if(label==='Source'&&['sportsgameodds','novig','kalshi','polymarket_us'].includes(p.provider))cell.append(evidenceLink('Receipt evidence',{section:'data-flow',source:p.provider}));
   if(label==='Availability'&&p.reason)cell.append(node('small',reasonText(p.reason)));
   if(label==='Availability'&&(p.retry_at||p.next_due_at))cell.append(node('small','Next check '+clock(p.retry_at||p.next_due_at)));
   if(label==='Last accepted receipt'&&p.last_unchanged_price_at)cell.append(node('small','Same ask confirmed '+clock(p.last_unchanged_price_at)));
   row.append(cell);
  }
  const control=node('td');control.dataset.label='Control';
  if(p.can_pause&&!controls.has(p.provider)){
   controls.add(p.provider);
   const pause=node('button',isPaused?'Paused':'Pause source');
   pause.type='button';pause.dataset.control='pause';pause.dataset.source=p.provider;
   pause.setAttribute('aria-label',pause.textContent+' · '+(names[p.provider]||p.provider));
   pause.disabled=busy||!healthy||!running||isPaused;control.append(pause);
  }
  row.append(control);return row;
 }));
 if(sourceFocus){
  const target=[...$('source-rows').querySelectorAll('a,button')].find(el=>
   sourceFocus.href?el.href===sourceFocus.href:el.dataset.source===sourceFocus.dataset.source);
  (target&&!target.disabled?target:$('sources').querySelector('summary')).focus({preventScroll:true});
 }
 $('sources-empty').hidden=!!$('source-rows').children.length;
 renderPaper(s.worker_health?.paper);
 renderOperatingEvidence(s);
 const maintenance=[s.database?.maintenance,s.background_work?.startup_storage_maintenance];
 const maintenanceReasons=[...new Set(maintenance.flatMap(report=>report?.deferred||[]).map(row=>reasonText(row.reason)).filter(Boolean))];
 $('maintenance-state').textContent=maintenanceReasons.length?'Storage maintenance · '+maintenanceReasons.join(' · '):'';
 facts($('collection-scope'),[['Leagues',(s.config?.aggregate_sports||s.config?.sports||[]).join(', ')],
  ['Markets',(s.config?.families||[]).join(', ')]]);
 $('operating-evidence').textContent=JSON.stringify({service:s.service_state,recovery:s.recovery,background:s.background_work,workers:s.worker_health,issues:s.issues,source_pauses:paused},null,2);
}
function renderMode({settings, next_monitor_at}) {
 if (!settings) return;
 const interval = settings.monitor_interval_seconds / 60;
 facts($('collection-schedule'), [['Next discovery', clock(next_monitor_at)], ['Discovery interval', interval + ' minutes']]);
}
function renderWorkspace(value){
 const {storage={},reference_scope:referenceScope,readiness}=value;
 renderFeeMode(value.fee_mode);
 $('reference-books').textContent=referenceScope?.books?.length
  ? referenceScope.books.map(book=>book.label).join(', ')+'. SportsGameOdds supplies these sportsbook references. Polymarket US prices come from the Polymarket US API.'
  : 'The selected sportsbook reference list is unavailable for this status read.';
 const retention=readiness?.retention;
 const knownStorage=[
  ['Retained research',bytes(storage.retained_bytes)+' of '+bytes(storage.byte_cap)],
  ['Unreserved capacity',bytes(storage.remaining_bytes)],
  ['Protected late-capture reservations',bytes(storage.late_reserved_bytes)],
  ['Next checkpoint capture',value.next_capture?value.next_capture.checkpoint+' · '+clock(value.next_capture.target_at):'No eligible pending checkpoint'],
 ];
 if(retention)knownStorage.push(
  ['Retained tracked games',retention.tracked_games],
  ['Games awaiting capture or results',retention.active_games==null?null:`${retention.active_games} of ${retention.max_active_games}`],
  ['Current price database',bytes(retention.database_bytes)+' of '+bytes(retention.database_byte_cap)],
  ['Host disk available',bytes(retention.disk_free_bytes)+' (free-space floor '+bytes(retention.disk_floor_bytes)+')'],
 );
 facts($('storage-state'),knownStorage);
 $('retention-readiness').textContent=readiness?.blockers?.length
  ? readiness.blockers.map(issue=>issue.message).join(' ')
  : readiness?.state==='limited'
    ? 'Unreserved capacity is below the measured mean for a retained checkpoint pair.'
    : '';
 if(!retention){$('retention-gaps').textContent='Historical gap counts were not reported.';return;}
 const gaps=[
  ['Historical checkpoint and outcome refusals',retention.checkpoint_refusals],
  ['Last checkpoint or outcome refusal',clock(retention.last_checkpoint_refused_at)],
  ['Missed price checkpoints',retention.missed_checkpoints],
  ['Legacy observation refusals',retention.observation_refusals],
  ['Legacy capture refusals',retention.capture_refusals],
 ];
 if(retention.historical_gap_started_at)gaps.push(
  ['Earlier uncounted refusal window',clock(retention.historical_gap_started_at)],
  ['Earlier refused attempts',retention.historical_gap_attempts??'Unknown'],
 );
 facts($('retention-gaps'),gaps);
}
async function refreshDailyCoverage(){
 try{
  const value=await request('/api/workspace/mens-d1/status'), credits=value.credits, storage=value.storage, forecast=value.forecast;
  const sourceNames={college_basketball_data:'CollegeBasketballData API',sports_reference:'Sports Reference'};
  const isCbbd=value.source==='college_basketball_data';
  const problems=[];
  if(value.state==='paused')problems.push(`${sourceNames[value.source]} paused${value.reason?' · '+words(value.reason):''}`);
  if(value.overdue_jobs>0)problems.push(`${value.overdue_jobs} past-due ${value.overdue_jobs===1?'job':'jobs'}`);
  $('mens-d1-problem').textContent=problems.length?`Men’s D1 schedule and results · ${problems.join(' · ')}`:'';
  const exposures=(value.sources||[value]).flatMap(source=>Number(source.credits?.held)>0
   ? [[`${sourceNames[source.source]} unconfirmed ${source.source==='college_basketball_data'?'calls':'credits'}`,source.credits.held]] : []);
  if(isCbbd&&credits.budget?.window_ends_at)exposures.push(['Last reported CollegeBasketballData balance',
   `${credits.budget.remaining_calls_at_check} of ${credits.budget.monthly_call_limit} calls · resets ${clock(credits.budget.window_ends_at)}`]);
  if(exposures.length)facts($('mens-d1-credits'),exposures);
  else $('mens-d1-credits').replaceChildren();
  const late=forecast?.late_capture, latency=late?.current_execution_latency;
  const busyWindow=late?.windows?.reduce((busiest,window)=>!busiest||window.scheduled_tasks>busiest.scheduled_tasks?window:busiest,null);
  const seconds=value=>value==null?'Unknown':`${Number(value).toFixed(2)} s`;
  facts($('mens-d1-source'),[
   ...(value.sources||[value]).map(source=>[sourceNames[source.source],
    [words(source.state),words(source.reason)].filter(Boolean).join(' · ')]),
   ['Scheduled job source',sourceNames[value.source]],
   ['Next scheduled job',clock(value.next_run_at)],['Past due within job window',value.overdue_jobs],
   ['Last successful source read',clock(value.last_success_at)],
   ['Recorded game requests',credits.requests],['Unconfirmed dispatches',credits.unconfirmed_dispatches],
   [isCbbd?'Confirmed metered calls':'Confirmed credits',credits.confirmed],
   [isCbbd?'Unconfirmed call exposure':'Unconfirmed credit exposure',credits.held],
   ...(isCbbd&&credits.budget?.window_ends_at?[['Shared monthly balance at account check',
    `${credits.budget.remaining_calls_at_check} of ${credits.budget.monthly_call_limit} calls`],
    ['Account allowance resets',clock(credits.budget.window_ends_at)]]:[]),
   ['Source cost (USD)',credits.cost_usd],['Daily source evidence retained',bytes(storage.source_bytes)],
   ['Daily source in-flight reservations',bytes(storage.source_reserved_bytes)],
   ['Unreserved shared research headroom',bytes(storage.headroom_bytes)+' of '+bytes(storage.allocation_bytes)],
   ['Database runway',bytes(storage.sql_bytes)+' of '+bytes(storage.sql_cap_bytes)],
   ['Host disk available',bytes(storage.disk?.free_bytes)+' (free-space floor '+bytes(storage.disk?.floor_bytes)+')'],
   ...(forecast ? [['Next 24 hours, planned source jobs',forecast.next_24h_pending_jobs],
    [isCbbd?'Forecast game calls before retries':'Forecast basic credits before additional retries or detail requests',forecast.planned_basic_credits],
    ['Forecast maximum source response bytes',bytes(forecast.maximum_response_bytes)],
    ['Next 24 hours, T−10 tasks',`${forecast.next_24h_cbb_late_tasks} college basketball · ${forecast.next_24h_late_tasks} all sports`]] : []),
   ...(busyWindow ? [['Busiest upcoming T−10 window',`${clock(busyWindow.target_at)} to ${clock(busyWindow.deadline_at)}`],
    ['Tasks and planned requests',`${busyWindow.scheduled_tasks} tasks · ${busyWindow.planned_event_requests} requests · ${busyWindow.ncaab_tasks} college basketball`],
    ['Window storage',`${bytes(busyWindow.reserved_bytes)} reserved · ${busyWindow.estimated_storage_top_up_bytes==null
      ?`${busyWindow.tasks_without_storage_reservation} tasks use shared headroom`
      :`${bytes(busyWindow.estimated_storage_top_up_bytes)} estimated from shared headroom`}`],
    ...(latency?[['Measured batch samples',`${latency.samples} successful captures · ${latency.observed_physical_requests} observed request receipts`]]:[]),
    ['Window capacity estimate',`${seconds(busyWindow.estimated_window_service_p95_seconds)} service · ${seconds(busyWindow.seconds_available)} available · ${words(busyWindow.risk)}`],
    ['Competing work',`${busyWindow.competing_non_late_tasks} ordinary checkpoint or result tasks · discovery slot ${clock(busyWindow.ordinary_discovery_slot_at)}`],
    ['In-flight and retry allowances',`${late.permitted_in_flight_event_requests} in flight · ${late.paid_retry_allowance} paid retries`]] : []),
  ]);
  $('mens-d1-job-table').hidden=!value.jobs.length;
  $('mens-d1-job-rows').replaceChildren(...value.jobs.map(job=>{
   const row=node('tr');
   const columns=[['Eastern game date',job.game_date],['Job',words(job.purpose)],['State',words(job.state)],
    ['Due / retry',clock(job.next_attempt_at||job.due_at)],['Last attempt',clock(job.last_attempt_at)],['Last success',clock(job.last_success_at)],
    ['Attempts / reason',`${job.attempts}${job.last_reason?' · '+words(job.last_reason):''}`]];
   for(const [name,item] of columns){const cell=node('td',item);cell.dataset.label=name;row.append(cell);}
   if(job.game_date){
    const dateLink=node('a',job.game_date);
    dateLink.href='/data?'+new URLSearchParams({evidence:'mens-d1',scope:'mens-d1',date:job.game_date});
    row.firstElementChild.replaceChildren(dateLink);
   }
   const record=node('td');record.dataset.label='Database';
   record.append(evidenceLink('Open job record',{section:'database',schema:'public',object:'mens_d1_job',key:JSON.stringify({source:job.source||value.source,game_date:job.game_date,purpose:job.purpose})}));
   row.append(record);
   return row;
  }));
 }catch(error){
  $('mens-d1-source').textContent='Daily job status unavailable. '+error.message;
  $('mens-d1-job-table').hidden=true;
  $('mens-d1-problem').textContent='Men’s D1 job status unavailable.';
 }
}
function adoptAdminStatus(value){
 current=value;
 adminCheckedAt=new Date().toISOString();
 $('settings-status').textContent='';
 $('settings-checked').textContent='Status read '+clock(adminCheckedAt);
}
async function refreshAdminStatus(){
 if(adminRead)return;
 const read=Symbol();adminRead=read;
 if(!adminCheckedAt)$('settings-status').textContent='Checking collection status…';
 try{
  const value=await request('/api/admin/status');
  if(adminRead!==read)return;
  adoptAdminStatus(value);
  render();
 }catch{
  if(adminRead!==read)return;
  current=null;
  renderSgoRefresh();
  for (const button of document.querySelectorAll('[data-control]')) button.disabled=true;
  const lastStatus=adminCheckedAt
   ? `Showing collection status from ${clock(adminCheckedAt)}.`
   : 'Collection status unavailable.';
  $('settings-status').textContent=lastStatus+' Refresh status to use collection controls.';
  if(!adminCheckedAt){$('failure-list').textContent='Operating issues unavailable. Refresh status to retry.';$('mapping-exclusions').textContent='Current admission exclusions unavailable. Retained receipt and reconciliation views remain available.';}
 }finally{if(adminRead===read)adminRead=null;}
}

function sgoPending() {
 return ['queued','running'].includes(sgoRefresh?.state);
}
function sgoVisible() {
 return !document.hidden&&!$('settings-operations').hidden;
}
function sgoReceiptIdentity(page) {
 return page?.attempt_id||page?.receipt_sha256||page?.pull_id;
}
function renderSgoPages(pages) {
 const key=JSON.stringify(pages);
 if(key===sgoPagesKey)return;
 sgoPagesKey=key;
 $('sgo-refresh-pages').hidden=!pages.length;
 $('sgo-refresh-pages-summary').textContent=`Refresh pages (${pages.length})`;
 $('sgo-refresh-pages-list').replaceChildren(...pages.map((page,index)=>{
  const requested=page.requested_event_ids?.length;
  const returned=page.returned_event_ids?.length;
  const item=node('li',[`Page ${index+1}`,
   requested!=null&&`${requested} requested`,returned!=null&&`${returned} returned`,
   page.sql_committed_at&&`Committed ${clock(page.sql_committed_at)}`,
   page.reason&&reasonText(page.reason)].filter(Boolean).join(' · '));
  const identity=sgoReceiptIdentity(page);
  if(identity)item.append(evidenceLink(`Trace page ${index+1} receipt`,{section:'data-flow',identity}));
  return item;
 }));
}
function renderSgoRefresh() {
 const controlBlocked=!current?.dispatch_enabled||current.data_runtime?.healthy===false;
 const paused=current?.data_runtime?.paused_sources?.includes('sportsgameodds');
 $('sgo-refresh-now').disabled=sgoSending||sgoPending()||!sgoEnabled||sgoReadFailed||controlBlocked||paused;
 const blocked=paused?'SportsGameOdds is paused.':current&&(controlBlocked||sgoEnabled===false)&&!sgoReadFailed
  ? 'SportsGameOdds refresh is unavailable.':'';
 const state=sgoSending?'Submitting refresh request…':sgoRefreshStates[sgoRefresh?.state]||'';
 const notice=[sgoControlNotice||state,sgoRefresh?.reason&&reasonText(sgoRefresh.reason),
  sgoReadFailed&&(sgoRefresh?'Refresh status unavailable. Showing the last response.':'Refresh status unavailable.'),
  blocked].filter(Boolean).join(' ');
 const status=$('sgo-refresh-status');
 if(status.textContent!==notice)status.textContent=notice;
 const pages=Array.isArray(sgoRefresh?.pages)?sgoRefresh.pages:[];
 const latestPage=[...pages].reverse().find(sgoReceiptIdentity)||sgoRefresh;
 const fields=sgoRefresh?[
  ['Scope',sgoRefresh.event_id||'Active pregame slate'],['Eligible games',sgoRefresh.planned_events],
  ['Games requested',sgoRefresh.requested_events],['Games returned',sgoRefresh.returned_events],
  ['Games with committed reference inputs',sgoRefresh.committed_events],['Games not requested',sgoRefresh.unrequested_events],
  ['Games missing from responses',sgoRefresh.missing_events],
  ['Requested',sgoRefresh.requested_at&&clock(sgoRefresh.requested_at)],['Started',sgoRefresh.started_at&&clock(sgoRefresh.started_at)],
  ['Latest response',latestPage?.received_at&&clock(latestPage.received_at)],
  ['Latest commit',(latestPage?.sql_committed_at||latestPage?.sql_commit_observed_at)&&clock(latestPage.sql_committed_at||latestPage.sql_commit_observed_at)],
  ['Finished',sgoRefresh.completed_at&&clock(sgoRefresh.completed_at)],
 ].filter(([,value])=>value!=null):[];
 const details=$('sgo-refresh-details');
 details.hidden=!fields.length;
 const key=JSON.stringify(fields);
 if(key!==sgoDetailsKey){facts(details,fields);sgoDetailsKey=key;}
 const identity=sgoReceiptIdentity(latestPage);
 const evidence=$('sgo-refresh-evidence');
 evidence.hidden=!identity;
 if(identity){
  evidence.href='/admin?'+new URLSearchParams({section:'data-flow',identity});
  evidence.title=latestPage.receipt_sha256||'';
 }
 renderSgoPages(pages);
}
function adoptSgoRefresh(value) {
 if(typeof value.enabled==='boolean')sgoEnabled=value.enabled;
 if(value.refresh){
  if(sgoRefresh?.id!==value.refresh.id||sgoRuntime!==value.runtime_id){
   sgoFastPollUntil=performance.now()+60_000;
   sgoControlNotice='';
  }
  sgoRefresh=value.refresh;
 }else if(sgoPending()&&(!sgoEnabled||value.runtime_id!==sgoRuntime||performance.now()>=sgoFastPollUntil)){
  sgoRefresh={...sgoRefresh,state:'unconfirmed'};
 }
 sgoRuntime=value.runtime_id;
}
function scheduleSgoStatus() {
 clearTimeout(sgoTimer);
 if(sgoVisible()&&sgoPending()&&performance.now()<sgoFastPollUntil)sgoTimer=setTimeout(readSgoStatus,1000);
}
async function readSgoStatus() {
 if(!sgoVisible()||sgoRead||sgoSending)return;
 clearTimeout(sgoTimer);
 const controller=new AbortController();sgoRead=controller;
 try{
  const value=await request(sgoRefreshPath,{signal:AbortSignal.any([controller.signal,AbortSignal.timeout(4000)])});
  if(controller.signal.aborted)return;
  adoptSgoRefresh(value);
  sgoReadFailed=false;
 }catch{
  if(!controller.signal.aborted)sgoReadFailed=true;
 }finally{
  if(sgoRead===controller){sgoRead=null;renderSgoRefresh();scheduleSgoStatus();}
 }
}
sgoRefreshForm.onsubmit=async event=>{
 event.preventDefault();
 if($('sgo-refresh-now').disabled)return;
 sgoRead?.abort();sgoRead=null;sgoSending=true;sgoControlNotice='';renderSgoRefresh();
 try{
  const value=await request(sgoRefreshPath,{method:'POST',headers:{'Content-Type':'application/json'},
   body:'{}'});
  if(!value.refresh?.id)throw Error('Refresh request acknowledgment unavailable.');
  adoptSgoRefresh(value);
 }catch(error){sgoControlNotice=error.message;sgoReadFailed=true;}
 finally{sgoSending=false;renderSgoRefresh();if(sgoReadFailed)void readSgoStatus();else scheduleSgoStatus();}
};
document.addEventListener('visibilitychange',()=>{
 if(document.hidden){clearTimeout(sgoTimer);sgoRead?.abort();sgoRead=null;}
 else void readSgoStatus();
});

function renderSportsbook(value){
 const reference=value.sportsbook_reference;
 if(!reference){$('sportsbook-clocks').textContent='Sportsbook reference status unavailable.';return;}
 facts($('sportsbook-clocks'),[
  ['Latest committed quote check',clock(reference.last_committed_quote_at)],
  reference.last_provider_response_at
   ? ['Last provider response',clock(reference.last_provider_response_at)+' · HTTP '+reference.last_provider_response_status]
   : ['Last valid provider response',clock(reference.last_valid_receipt_at)],
  ['Reference status',[words(reference.state),reasonText(reference.reason_code)].filter(Boolean).join(' · ')],
 ]);
}
function renderArchive(odds,observedAt){
 const current=$('archive-now'),history=$('archive-history'),action=$('archive-action');
 const delayed=odds.state==='delayed',failed=odds.lag_check_failed===true;
 let state='Unknown';
 if(failed)state='Delay exceeds the release limit';
 else if(delayed)state='Delayed';
 else if(odds.state==='awaiting_first_capture')state='Awaiting first capture';
 else if(odds.state==='retaining')state=odds.staged_bytes?'Within export window':'Queue empty';
 const alert=failed||delayed||odds.full;
 current.dataset.alert=String(Boolean(alert));
 current.textContent=state+(odds.full?' · Queue full':'');
 action.textContent=alert?'Check archive logs, destination access and free space. Keep queued records in place.':
  state==='Unknown'?'Refresh status and check the archive service.':'The queue does not confirm service availability.';
 const age=odds.oldest_age_seconds;
 const head=odds.oldest_id;
 const size=odds.staged_bytes>0&&odds.staged_bytes<1048576?odds.staged_bytes.toLocaleString()+' bytes':bytes(odds.staged_bytes);
 const rows=[
  ['Queue size',size+' of '+bytes(odds.max_bytes)],
  ['Oldest queued record',age==null&&odds.staged_bytes===0?'None':
    age==null||age<0?'Unknown':age+' s'+(head?' · '+head.slice(0,12):'')],
  ['Batches awaiting verification',odds.pending_batches],
  ['Last verified export',clock(odds.last_verified_at)],
  ['Verified records',odds.verified_observations],
  ['Status read',clock(observedAt)],
 ];
 facts($('archive-progress'),rows);
 if(head)$('archive-progress').dataset.oldestId=head;
 else delete $('archive-progress').dataset.oldestId;
 const skipped=odds.skipped_observations;
 history.textContent=skipped==null?'Skipped history unknown.':skipped===0?'No recorded skips.':
  `${skipped} skipped · Last gap ${odds.last_gap_at?clock(odds.last_gap_at):'unknown'}.`;
 if(skipped&&odds.gap_feeds){
  history.textContent+=` Later export verified for ${odds.gap_feeds_with_later_export} of ${odds.gap_feeds} affected feeds. Skips remain in history.`;
 }
}
function boardRunway(board,margin){
 if(!board)return [];
 const rate=n=>n==null?'Waiting for a second reading':n.toLocaleString()+' B/s';
 const rows=[
  ['Database on disk',bytes(board.database_bytes)],
  ['Board on disk',bytes(board.physical_bytes)+' of '+bytes(board.physical_cap_bytes)],
  ['Logical snapshots',bytes(board.logical_bytes)+' of '+bytes(board.logical_cap_bytes)],
  ['Protected / reclaimable at ordinary cleanup',bytes(board.protected_bytes)+' / '+bytes(board.reclaimable_bytes)],
  ['Estimated intake / retirement',rate(board.incoming_bytes_per_second)+' / '+rate(board.retired_bytes_per_second)],
  ['Time to snapshot limit without cleanup',board.seconds_without_cleanup==null?'No recent intake':board.seconds_without_cleanup+' s'],
  ['Earliest ordinary cleanup',board.ordinary_cleanup_seconds==null?'No replaced snapshots':board.ordinary_cleanup_seconds+' s'],
  ['Storage outlook',board.pressure?'At risk of capacity deferrals':'Within current limits'],
  ['Disk margin after two database copies for backup and restore (estimate)',bytes(margin)],
  ['Collector sample',board.heartbeat?board.worker_state+' · '+clock(board.heartbeat):'Unavailable'],
 ];
 if(!Object.keys(board.lanes).length)rows.push(['Market updates','No queue sample']);
 for(const [venue,lane] of Object.entries(board.lanes)){
  rows.push([venue+' · active / waiting',lane.active_sides+' / '+lane.waiting_sides+' · '+lane.waiting_bytes.toLocaleString()+' bytes waiting'],
   [venue+' · oldest waiting receipt',lane.oldest_waiting_at?clock(lane.oldest_waiting_at):'None'],
   [venue+' · deferred / rejected this session',lane.deferred+' / '+lane.rejected]);
 }
 return rows;
}
function renderRunway(value){
 const odds=value.odds_archive, market=value.market_evidence;
 renderArchive(odds,value.observed_at);
 facts($('collection-runway'),[
  ['Scheduled sportsbook intake',value.ordinary_blocker?reasonText(value.ordinary_blocker):'Storage available'],
  ['Due T−10 captures',value.due_capture_blocker?reasonText(value.due_capture_blocker):'Storage available'],
  ['Optional saves',value.optional_blocker?reasonText(value.optional_blocker):'Storage available'],
  ['Reserved for upcoming T−10 captures',bytes(value.scheduled_capture_bytes)],
  ['PostgreSQL runway after due captures and one ordinary page',bytes(value.sql_headroom_after_due_bytes)],
  ['Working filesystem runway after due captures and one ordinary page',bytes(value.disk_headroom_after_due_bytes)],
  ...boardRunway(value.board,value.recovery_margin_bytes),
  ['Market captures awaiting export',market.awaiting_export==null?null:market.awaiting_export+' · '+bytes(market.unexported_bytes)],
  ['Market captures awaiting verification / reclaim',market.awaiting_verification==null?null:market.awaiting_verification+' / '+known(market.awaiting_reclaim)],
 ]);
}
const diagnosticReads=new Set();
function refreshDiagnostic(id,read){
 if(!$(id).open||diagnosticReads.has(id))return;
 diagnosticReads.add(id);
 void read().finally(()=>diagnosticReads.delete(id));
}
function refreshDiagnostics(){
 if($('settings-operations').hidden||!$('diagnostics').open)return;
 refreshDiagnostic('sources',()=>request('/api/workspace/collection').then(renderSportsbook,()=>{$('sportsbook-clocks').textContent='Sportsbook reference status unavailable.';}));
 refreshDiagnostic('storage',()=>request('/api/admin/storage').then(renderRunway).catch(()=>{
  renderArchive({},null);
  $('archive-progress').replaceChildren();
  $('collection-runway').textContent='Collection capacity unavailable.';
 }));
 refreshDiagnostic('collection-plan',()=>request('/api/admin/activity-mode').then(renderMode,()=>{$('collection-schedule').textContent='Collection schedule unavailable.';}));
 const daily=$('mens-d1-jobs').open?'mens-d1-jobs':'credits';
 if(!diagnosticReads.has('mens-d1-jobs')&&!diagnosticReads.has('credits'))refreshDiagnostic(daily,refreshDailyCoverage);
}
document.addEventListener('toggle',event=>{
 if(event.target.open&&['diagnostics','sources','storage','collection-plan','mens-d1-jobs','credits'].includes(event.target.id))refreshDiagnostics();
},true);
async function refresh(reload=false){
 if(busy)return;
 const operations=!$('settings-operations').hidden;
 if(operations)void refreshAdminStatus();
 if(operations)void readSgoStatus();
 if(operations)refreshDiagnostics();
 if(refreshing)return;
 refreshing=true;renderFeeMode(feeMode);
 try{
  const value=await request('/api/workspace/status');
  if(typeof value.fee_mode?.enabled==='boolean'){
   if(reload||feeUnconfirmed)feeNotice=null;
   feeUnconfirmed=false;
  }else{
   feeUnconfirmed=true;
   feeNotice='Fee setting unavailable. Refresh to retry.';
  }
  renderWorkspace(value);
 }catch{
  feeUnconfirmed=true;
  feeNotice='Fee setting could not be refreshed. Refresh to retry.';
  $('storage-state').textContent='Storage status is unavailable. Collection still enforces existing storage limits.';
  $('retention-readiness').textContent='Capture readiness unavailable.';$('retention-gaps').replaceChildren();
 }finally{refreshing=false;renderFeeMode(feeMode);}
}
$('settings-refresh').onclick=()=>refresh(true);
$('include-fees').onchange=async()=>{
 if(!feeMode||busy||refreshing||feePending||feeUnconfirmed){renderFeeMode(feeMode);return;}
 feeRequested=$('include-fees').checked;feePending=true;busy=true;feeNotice='Saving fee setting…';renderFeeMode(feeMode);
 try{const saved=await request('/api/workspace/fees',{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({enabled:feeRequested})});if(typeof saved.enabled!=='boolean')throw Error('The saved fee setting could not be verified.');feeMode=saved;feeNotice=(saved.enabled?'Fees included.':'Zero fees assumed.')+' Calculation setting updated without collecting prices.';}
 catch(error){feeUnconfirmed=true;feeNotice='Fee setting was not confirmed. Reload settings before retrying. '+error.message;}
 finally{feePending=false;busy=false;render();renderFeeMode(feeMode);}
};

document.addEventListener('click',async event=>{
 const button=event.target.closest('[data-control]');
 if(!button||button.disabled||busy||!current)return;
 const action=button.dataset.control,body={action};
 if(action==='pause')body.source=button.dataset.source;
 if(action==='recover')Object.assign(body,{runtime_id:current.runtime_id,candidate_digest:current.candidate_digest});
 busy=true;adminRead=null;render();
 try{
  const value=await request('/api/admin/current',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  adoptAdminStatus(value);
  $('control-result').textContent=action==='stop'?'Collection stopped. Stored data remains available.':action==='pause'?'Source pause acknowledged and preserved across restarts.':'Collection resumed under its existing guards.';
 }catch(error){$('control-result').textContent=error.message;}
 finally{busy=false;render();}
});
function revealDiagnostic(){
 const requested=new URLSearchParams(location.search).get('section');
 const fallback={sources:'sources',storage:'storage',preferences:'preferences',calculations:'calculations',execution:'execution'}[requested];
 const section=$(location.hash.slice(1)||fallback);
 const operational=$('settings-operations');
 const focusedSetting=['preferences','calculations'].includes(requested);
 const operations=(location.pathname==='/admin'&&!focusedSetting)||Boolean(section&&operational.contains(section));
 const changed=operational.hidden===operations;
 operational.hidden=!operations;
 $('preferences').hidden=requested==='calculations';
 $('calculations').hidden=requested==='preferences';
 if(!operations)$(requested==='calculations'?'calculations':'preferences').open=true;
 $('settings-refresh').textContent=operations?'Refresh status':'Reload settings';
 $('settings-heading').textContent=operations?'Operations':requested==='calculations'?'Calculation controls':'Preferences';
 document.title=$('settings-heading').textContent;
 for(let element=section;element&&element!==$('settings-main');element=element.parentElement){
  if(element.tagName==='DETAILS')element.open=true;
 }
 if(section&&operations)requestAnimationFrame(()=>section.scrollIntoView({block:'start'}));
 if(changed)void refresh();
}
window.addEventListener('hashchange',revealDiagnostic);
revealDiagnostic();
for(const zone of [...new Set(['UTC',Intl.DateTimeFormat().resolvedOptions().timeZone,...(Intl.supportedValuesOf?.('timeZone')||[])])].sort())$('timezone').append(new Option(zone.replaceAll('_',' '),zone));for(const key of ['theme','timezone']){$(key).value=readPreference(key);$(key).onchange=()=>{savePreference(key,$(key).value);applyTheme();};}$('display-form').onsubmit=event=>event.preventDefault();
refresh();setInterval(()=>{if(!document.hidden&&!$('settings-operations').hidden)refresh();},15000);

if(location.pathname==='/admin' && new URLSearchParams(location.search).get('section')==='preferences'){
 paperControls($('paper-control'),$('settings-refresh'));
}
