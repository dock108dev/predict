import {byId,card,count,link,node,pairs,pct,readJSON,table,time,usd} from './workspace-ui.js';
import {band,campaignDays,campaignForm,configuredModes,configuredPortfolio,decisionCutoff,mainFirstRule,nativeDepthPolicy,ruleSummary,sideAndTotalRule,sizingTitle,validCutoff} from './research-campaigns.js';
import {coverageURL} from './mens-d1-coverage.js';
import {campaignTradeLedger,campaignTradeEvidence,oddsBreakdown,renderResults} from './research-results.js';
import {qualityComparison} from './research-quality.js';
import {renderRun,renderSavedEvidence} from './research-run.js';
import {captureHealth,captureReason,depthCandidates,depthComparison,depthDecisions,depthTrade,firstDecisions,gameVenueCoverage,recentFirstDecisions,venueCoverage,verifiedDecisionWave} from './experiment-depth.js';
import {odds,selection,venue} from './workspace-format.js';

const endpoint='/api/research/workspace';
// The saved Win $10 campaign has a fixed-profit results page. Other campaigns use their own rules.
const win10Campaign='521543a8363cd0a945e792726e387a23b2003e743fe7364945cd2ebfb5d65864';
const root=byId('experiment-view');
const status=byId('experiments-status');
const source=byId('experiment-source');
const portfolioTitles={best_venue:'Best venue only',all_venues:'All qualifying venues'};
const hash=/^[0-9a-f]{64}$/;
const ledgerPreferences=['ledger_view','filter','game_sport','trade_filter','trade_ev','trade_sort',
  'trade_sport','trade_family','trade_venue','trade_rows','trade_capture'];
const tradePreferences=[...ledgerPreferences.filter(key=>key.startsWith('trade_')),'trade_page'];
const dayViews=['daily','weekly','by-day'];
const captureCohorts={prospective:'Prospective capture',retained_replay:'Original-book replay',unspecified:'Origin unrecorded'};
const captureStates={missing:'Missed capture',partial:'Partial capture',zero:'Captured · no qualifying trades',
  pending:'Awaiting capture',refused:'Capture refused',cancelled:'Cancelled',excluded:'Excluded from capture'};
let requestVersion=0;
let syncTradeBookmark=null;
let captureHealthPanel=null;
let firstDecisionPanel=null;
let stopLanding=null;

const present=values=>Object.fromEntries(Object.entries(values).filter(([,value])=>value!=null));
const url=(overrides={})=>{
  const params=new URLSearchParams(present(overrides));
  return '/experiments'+(params.size ? '?'+params : '');
};
const runAPI=id=>endpoint+'/runs/'+encodeURIComponent(id);
const campaignAPI=id=>endpoint+'/campaigns/'+encodeURIComponent(id);
const money=value=>value==null ? '—' : usd(value);
const quantity=value=>value==null ? '—' : count(value);
const action=(name,destination)=>link(name,destination,'research-button');
const gameDate=new Intl.DateTimeFormat('en-CA',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'});
const displayDate=new Intl.DateTimeFormat('en-US',{timeZone:'UTC',month:'short',day:'numeric',year:'numeric'});
const easternClock=new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',month:'short',day:'numeric',
  hour:'numeric',minute:'2-digit',timeZoneName:'short'});
const dateLabel=value=>displayDate.format(new Date(value+'T12:00:00Z'));
const easternAt=value=>easternClock.format(new Date(value));
const paperTradeFields=['campaign','page'];
const unit=(value,singular,plural=singular+'s')=>`${count(value || 0)} ${value===1 ? singular : plural}`;
const replayReasons={
  replay_evaluation_size_limit:'Replay report exceeded its size limit',
  replay_research_retention_full:'Research retention is full',
  replay_database_storage_limit:'Database storage limit reached',
  replay_disk_free_floor:'The host reached its disk space floor',
};

function defaultDate(config) {
  // Start with the latest elapsed game date for a campaign already in progress.
  const yesterday=new Date(gameDate.format(new Date())+'T12:00:00Z');
  yesterday.setUTCDate(yesterday.getUTCDate()-1);
  return [config.reporting_start_date || config.start_date,yesterday.toISOString().slice(0,10),config.end_date].sort()[1];
}

function wantsDetails(query) {
  return ['run','result','ticket','evidence','game','trade','sizing_quote','sizing_bet','ledger_view','game_sport','filter']
    .some(key=>query.has(key)) ||
    (query.get('view')==='daily' && query.has('mode'));
}

function ledgerSelection(query, keys=ledgerPreferences) {
  return present(Object.fromEntries(keys.map(key=>[key,query.get(key)])));
}

function currentDestination(campaign, query, savedDate) {
  const details=wantsDetails(query);
  const requested=query.get('date') || savedDate;
  const view=query.get('view');
  const variant=configuredPortfolio(campaign,query.get('variant'));
  if (view==='trades' || (!details && !requested && !dayViews.includes(view))) {
    return {campaign:campaign.id,variant,view:'trades',...ledgerSelection(query,tradePreferences)};
  }
  if (!details && ['weekly','by-day'].includes(view)) {
    return {campaign:campaign.id,variant,view:'by-day',...ledgerSelection(query,tradePreferences)};
  }
  const usesDate=details || requested || view==='daily';
  const date=campaignDays(campaign).includes(requested) ? requested : usesDate ? defaultDate(campaign) : null;
  return {campaign:campaign.id,date,variant,view:date ? 'daily' : 'by-day',
    ...ledgerSelection(query),ledger_view:query.get('ledger_view') || (details ? 'trades' : null)};
}

function versionNotice(message, title, destination) {
  const notice=node('aside',undefined,'workspace-notice experiment-version-notice');
  notice.append(node('p',message),action(title,destination));
  return notice;
}

function setStatus(message='') {
  status.textContent=message;
  status.hidden=!message;
}

function paperTradeRow(row) {
  const item=node('li',undefined,'experiment-paper-row');
  const game=node('div');
  game.append(node('h3',row.title || 'Tracked game'),node('p',[row.league,`T−10 ${easternAt(row.target_at)}`].filter(Boolean).join(' · ')));
  if (row.pull_id) game.append(link('View capture','/data?'+new URLSearchParams({
    evidence:'pulls',pull:row.pull_id,tracked_game:row.game_id,
  })));
  const tickets=node('ul',undefined,'experiment-paper-tickets');
  for (const ticket of row.tickets || []) {
    const entry=node('li');
    if (!ticket.venue || !ticket.label) {
      entry.append(node('strong','Paper trade recorded'),node('small','Ticket details unavailable'));
    } else {
      const wager=node('div');
      wager.append(node('strong',selection({...ticket,outcome:ticket.label})),node('small',venue(ticket.venue)));
      const quote=node('div');
      quote.append(node('strong',odds(ticket.posted_odds)));
      if (ticket.ev!=null) quote.append(node('small',pct(ticket.ev)+' EV','experiment-paper-ev'));
      const stake=node('div');
      if (ticket.stake_usd!=null) stake.append(node('strong',money(ticket.stake_usd)),node('small','Paper stake'));
      entry.append(wager,quote,stake);
    }
    tickets.append(entry);
  }
  item.append(game,tickets);
  return item;
}

function paintPaperTrades({campaign,campaigns,rows,has_next:hasNext},page) {
  root.replaceChildren();
  if (!campaign) {
    root.append(node('h2','No active experiments'),node('p','Create an experiment to record T−10 paper trades.'),
      link('Past experiment results',url({view:'trades'})));
    return;
  }
  const header=node('div',undefined,'experiment-paper-heading');
  const title=node('div');
  title.append(node('h2','T−10 paper trades'),node('p',campaign.name,'experiment-campaign-dates'));
  header.append(title);
  if (campaigns.length>1) {
    const choices=campaigns.some(item=>item.id===campaign.id) ? campaigns : [...campaigns,campaign];
    header.append(field('Experiment',choices.map(item=>[item.id,item.name]),campaign.id,
      id=>change({campaign:id}),'experiment-choice'));
  }
  header.append(link('Replay results',url({campaign:campaign.id,view:'trades'})));
  root.append(header);
  if (rows.length) {
    const trades=node('ul',undefined,'experiment-paper-list');
    trades.setAttribute('aria-label','Recorded paper trades');
    trades.append(...rows.map(paperTradeRow));
    root.append(trades);
  } else {
    const empty=node('div',undefined,'experiment-paper-empty');
    empty.append(node('p',page>1 ? 'No more paper trades.' : 'No T−10 paper trades recorded yet.'));
    if (page===1) empty.append(link('Open experiment audit',url({campaign:campaign.id,view:'audit'})));
    root.append(empty);
  }
  if (page>1 || hasNext) {
    const nav=node('nav',undefined,'catalog-pagination');
    nav.setAttribute('aria-label','Paper trade pages');
    if (page>1) nav.append(link('Previous',url({campaign:campaign.id,page:page-1})));
    if (hasNext) nav.append(link('Next',url({campaign:campaign.id,page:page+1})));
    root.append(nav);
  }
}

async function renderPaperTrades(query,version) {
  root.replaceChildren();
  root.setAttribute('aria-busy','true');
  const skeleton=node('div',undefined,'experiment-paper-list landing-skeleton');
  skeleton.setAttribute('aria-hidden','true');
  for (let i=0;i<2;i++) {
    const row=node('div',undefined,'experiment-paper-row');
    row.append(node('span',undefined,'landing-skeleton-line'),node('span',undefined,'landing-skeleton-line'));
    skeleton.append(row);
  }
  root.append(skeleton);
  setStatus('Reading T−10 paper trades…');
  const params=new URLSearchParams(paperTradeFields.filter(key=>query.has(key)).map(key=>[key,query.get(key)]));
  const page=Number(query.get('page') || 1);
  let timer,request,last;
  const visible=()=>{if (!document.hidden) void refresh();};
  const stop=()=>{
    clearTimeout(timer);
    request?.abort();
    document.removeEventListener('visibilitychange',visible);
  };
  async function refresh() {
    if (request || document.hidden || version!==requestVersion) return;
    clearTimeout(timer);
    request=new AbortController();
    try {
      const value=await readJSON(endpoint+'/paper-trades?'+params,
        {signal:AbortSignal.any([request.signal,AbortSignal.timeout(6500)])});
      if (version!==requestVersion) return;
      const key=JSON.stringify(value);
      if (last!==key && (!last || !root.contains(document.activeElement))) {
        paintPaperTrades(value,page);
        last=key;
      }
      setStatus();
    } catch(error) {
      if (version!==requestVersion) return;
      setStatus(last ? 'Refresh unavailable. Showing the last saved paper trades.' :
        error.name==='TimeoutError' ? 'Paper trades took too long to load.' : error.message);
      if (!last) {
        const retry=node('button','Retry paper trades');
        retry.type='button';
        retry.onclick=()=>render();
        root.replaceChildren(retry);
      }
    } finally {
      request=null;
      if (version===requestVersion) {
        root.setAttribute('aria-busy','false');
        if (page===1 && last) timer=window.setTimeout(refresh,10000);
      }
    }
  }
  stopLanding=stop;
  document.addEventListener('visibilitychange',visible);
  await refresh();
}

function field(title, options, value, change, inputId) {
  const wrapper=node('label'), caption=node('span',title);
  const select=node('select');
  select.id=inputId;
  caption.id=inputId+'-label';
  select.setAttribute('aria-labelledby',caption.id);
  select.append(...options.map(([id,caption])=>new Option(caption,id)));
  select.value=value;
  select.onchange=()=>change(select.value);
  wrapper.append(caption,select);
  return wrapper;
}

function dayStatus(day) {
  const result={
    no_selected_tickets:'Valid zero-trade result',
    partially_graded:'Partially graded',
    graded:'Graded',
    awaiting_results:'Awaiting sporting results',
    unresolved:'Unresolved grades',
    collecting:'Capturing or grading',
  };
  if (day.error) return ['Replay failed',replayReasons[day.error],day.run_id && 'Earlier result retained'].filter(Boolean).join(' · ');
  if (day.result_error) return day.analysis ? 'Saved grades · grading update failed' : 'Grading failed';
  if (day.replay_state==='before_first_decision') return 'Before the first decision cutoff';
  if (day.replay_state==='retired') return 'Retired before this game date';
  if (day.capture_state==='missing') return 'Missing usable T−10 evidence';
  if (day.result_state==='no_selected_tickets') return day.capture_state==='partial' ? 'No selected trades' : result.no_selected_tickets;
  if (day.replay_state==='scheduled') return 'Scheduled';
  if (day.replay_state==='replaying') return day.run_id ? 'Saved snapshot · replaying update' : 'Replaying retained odds';
  if (day.replay_state==='replay_queued') return 'Replay queued';
  if (!day.run_id || day.capture_state==='pending') return 'Capture in progress · awaiting T−10 odds';
  if (day.result_pending) return day.analysis ? 'Saved grades · update pending' : 'Selected trades saved · grades pending';
  return result[day.result_state] || 'Saved snapshot';
}

function datedCaptureCoverage(day) {
  const official=day.official_coverage;
  if(!official) return '';
  const captures=day.captures;
  const sportsbook=(captures.captured || 0)+(captures.reconstructed || 0);
  const pending=(captures.pending || 0)+(captures.claimed || 0);
  const missed=official.tracked_games-sportsbook-pending-(captures.refused || 0)-(captures.cancelled || 0);
  return [`${count(official.usable_games)} of ${count(official.tracked_games)} with usable official depth`,
    official.zero_trade_games && `${count(official.zero_trade_games)} with a valid zero-trade result`,
    sportsbook && `${count(sportsbook)} sportsbook captures`,missed && `${count(missed)} missing`,
    captures.refused && `${count(captures.refused)} refused`,captures.cancelled && `${count(captures.cancelled)} cancelled`,
    pending && `${count(pending)} pending`].filter(Boolean).join(' · ');
}

function roiPercent(summary) {
  if (summary?.roi_percent != null) return summary.roi_percent+'%';
  return summary?.roi == null ? '—' : pct(summary.roi);
}

function roi(summary) {
  return summary?.roi == null ? '—' : roiPercent(summary)+' on '+usd(summary.roi_stake_usd)+' graded stake';
}

function metrics(summary, selection=summary) {
  return [
    quantity(selection?.tickets),quantity(summary?.resolved ?? (selection ? 0 : null)),
    money(selection?.stake_usd),money(selection?.expected_profit_usd),
    selection?.expected_roi_percent == null ? '—' : selection.expected_roi_percent+'%',
    money(summary?.return_usd),money(summary?.pnl_usd),roi(summary),money(summary?.pnl_vs_expected_usd),
  ];
}
const metricLabels=['Selected trades','Graded trades','Stake','Expected paper profit','Expected ROI',
  'Return on graded trades','Paper P/L','ROI','P/L vs expected (graded)'];
const metricBasis='Expected profit and ROI use entry EV and all selected stake. Return, paper P/L, realized ROI and P/L vs expected use graded trades.';

function summaryTable(config, modes, rows) {
  const cells=(tag, values)=>values.map(value=>{
    const cell=node(tag);
    if (value instanceof Node) cell.append(value);
    else cell.textContent=value;
    return cell;
  });
  const summary=node('table');
  const head=node('thead'), headings=node('tr');
  headings.append(...cells('th',['Paper results',...modes.map(mode=>sizingTitle(config,mode))]));
  for (const heading of headings.children) heading.scope='col';
  head.append(headings);
  const body=node('tbody');
  for (const [heading,value] of rows) {
    const row=node('tr'), title=node('th',heading);
    title.scope='row';
    row.append(title,...cells('td',modes.map(value)));
    body.append(row);
  }
  summary.append(head,body);
  return summary;
}

function comparisonTable(data, context) {
  const {config,modes}=data;
  const values=Object.fromEntries(context.sizingModes.map(mode=>{
    const day=modes[mode], summary=day.analysis?.summary;
    return [mode,metrics(summary,day.selection || summary)];
  }));
  return summaryTable(config,context.sizingModes,[
    ['Status',mode=>{
      const day=modes[mode];
      return node('span',context.visible || day.run_id ? dayStatus(day) : 'No saved snapshot','experiment-status');
    }],
    ...metricLabels.map((label,index)=>[label,mode=>values[mode][index]]),
  ]);
}

function campaignPath(id, variant, mode, options={}) {
  return campaignAPI(id)+'?'+new URLSearchParams({variant,mode,comparison:'0',...options});
}

function campaignRules(config, context) {
  const rules=context.campaign===win10Campaign ? {...config,kelly_comparison:false} : config;
  const detail=node('details');
  detail.append(node('summary','Experiment rules'),pairs(ruleSummary(rules)));
  return detail;
}

function isRetired(campaign, at) {
  return Date.parse(campaign.retirement?.cutoff_at)<=at;
}

function retiredExperiments(campaigns) {
  const disclosure=node('details');
  const links=node('ul');
  for (const campaign of campaigns) {
    const item=node('li');
    item.append(link(campaign.name,url({campaign:campaign.id,view:'trades'})));
    links.append(item);
  }
  disclosure.append(node('summary','Retired experiments'),links);
  return disclosure;
}

function campaignEvidence(config, context, reports=[{mode:context.mode}]) {
  const history=node('details',undefined,'experiment-history');
  history.append(node('summary','History & evidence'),campaignRules(config,context));
  const links=node('div',undefined,'workspace-links');
  const historyParams=context.history ? {history:'1'} : {};
  for (const report of reports) {
    const title=reports.length>1 ? 'Export '+sizingTitle(config,report.mode)+' campaign results' : 'Export campaign results';
    links.append(action(title,campaignPath(context.campaign,context.variant,report.mode,{export:'1',...historyParams})));
  }
  if(config.reporting_start_date) {
    links.append(action('Export full trade history',campaignAPI(context.campaign)+'/trades?'+new URLSearchParams({
      export:'1',variant:context.variant,mode:context.mode,
    })));
  }
  const refresh=node('button','Refresh results');
  refresh.type='button';
  refresh.onclick=()=>render({keepComparison:true});
  links.append(refresh);
  history.append(links);
  if (context.retiredCampaigns.length) history.append(retiredExperiments(context.retiredCampaigns));
  return history;
}

function signedMoney(value) {
  return Number(value)>0 ? '+'+money(value) : money(value);
}

function campaignResultSummary(summary, selected=summary?.tickets, captures={}) {
  const header=node('div',undefined,'experiment-campaign-pnl');
  header.setAttribute('role','group');
  header.setAttribute('aria-label','Campaign results');
  const graded=summary?.resolved || 0;
  if (!graded) {
    const headline=selected ? 'Awaiting grades' : !summary ? 'No saved results yet' : 'No trades simulated';
    header.append(node('strong',headline,'experiment-campaign-pnl-value'));
    const details=selected ? `${count(selected)} selected · 0 graded`
      : captures.zero && !captures.missing && !captures.partial && !captures.refused && !captures.pending
        ? 'Captured games produced zero qualifying trades.'
        : captures.missing || captures.partial || captures.refused
          ? 'Some games lacked the evidence needed to qualify. See coverage for the gaps.'
        : !Object.keys(captures).length ? 'No usable capture is recorded for this view yet.' : '';
    if (details) header.append(node('p',details,'experiment-campaign-expected'));
    return header;
  }
  const pnl=node('strong',signedMoney(summary.pnl_usd),'experiment-campaign-pnl-value');
  if (Number(summary.pnl_usd)>0) pnl.classList.add('result-positive');
  if (Number(summary.pnl_usd)<0) pnl.classList.add('result-negative');
  const result=node('div',undefined,'experiment-campaign-headline');
  result.append(pnl,node('span','Paper P&L','experiment-campaign-pnl-label'));
  const gradedLabel=graded===1 ? 'graded trade' : 'graded trades';
  header.append(result,node('p',`${signedMoney(summary.resolved_expected_profit_usd)} expected across the same ${count(graded)} ${gradedLabel}`,
    'experiment-campaign-expected'));
  if (selected>graded) header.append(node('span',`${count(graded)} / ${count(selected)} graded`,'experiment-campaign-graded'));
  return header;
}

function coverageLine(captures, compact=false) {
  if (!captures) return 'Capture coverage';
  const entries=Object.entries(captures);
  const total=entries.reduce((sum,[state,value])=>sum+(['excluded','cancelled'].includes(state) ? 0 : value),0);
  const expected=total-(captures.pending || 0);
  const show=(value,singular,plural=singular+'s')=>value && `${count(value)} ${value===1 ? singular : plural}`;
  if (compact && expected) {
    const elapsed=[captures.missing && `${count(captures.missing)} of ${count(expected)} missed`,
      show(captures.refused,'refused capture'),show(captures.cancelled,'cancelled game'),
      captures.partial && `${count(captures.partial)} with incomplete trade evidence`,
      captures.zero && `${count(captures.zero)} captured with zero trades`,
    ].filter(Boolean).join(' · ') || show(expected,'game captured','games captured');
    return [elapsed,captures.pending && `${count(captures.pending)} awaiting capture`].filter(Boolean).join(' · ');
  }
  return [captures.missing && `${count(captures.missing)} of ${count(expected)} ${expected===1 ? 'game' : 'games'} missed a capture`,
    show(captures.partial,'partial capture'),show(captures.zero,'captured game with zero qualifying trades','captured games with zero qualifying trades'),
    show(captures.refused,'refused capture'),show(captures.cancelled,'cancelled game'),
    show(captures.pending,'game awaiting capture','games awaiting capture'),show(captures.excluded,'excluded game'),
  ].filter(Boolean).join(' · ') || (total ? show(total,'game captured','games captured') : 'No saved game coverage yet');
}

function campaignCoverage(container, captureCounts, captureDetails, context, cohort, venuePanel) {
  const disclosure=node('details',undefined,'experiment-campaign-coverage');
  disclosure.id='experiment-campaign-coverage';
  const summary=node('summary');
  summary.append(node('span',coverageLine(captureCounts,true),'experiment-coverage-note'),node('strong','Review coverage'));
  disclosure.append(summary);
  if (captureCounts) disclosure.append(node('p',coverageLine(captureCounts),'workspace-caption'));
  const gaps=node('ul',undefined,'experiment-campaign-gaps');
  for (const row of captureDetails || []) {
    if (cohort!=='all' && row.cohort!==cohort) continue;
    const item=node('li');
    const saved=url({...context.base,date:row.game_date,run:row.run_id,mode:context.mode,view:'daily',
      ledger_view:'games',game:row.game_id,snapshot:'1'});
    item.append(link(row.title || 'Open saved game',saved),node('small',[
      displayDate.format(new Date(row.game_date+'T12:00:00Z')),captureStates[row.state],
      row.zero_trade_evidence ? 'Zero qualifying trades on usable depth' : null,
      row.reason ? captureReason(row.reason) : null,
    ].filter(Boolean).join(' · ')));
    gaps.append(item);
  }
  if (gaps.childElementCount) disclosure.append(gaps);
  if (venuePanel) disclosure.append(venuePanel);
  const games=url({...context.base,view:'daily',date:context.date,mode:context.mode,ledger_view:'games'});
  disclosure.append(link('Open games and coverage by date',games));
  container.replaceChildren(disclosure);
  return disclosure;
}

function renderCampaignResults(body, reports, config, context) {
  const primary=reports.find(report=>report.mode===context.mode) || reports[0];
  const through=primary.as_of ? gameDate.format(new Date(primary.as_of)) : gameDate.format(new Date());
  const days=primary.days.filter(day=>day.date<=through).reverse();
  const values=Object.fromEntries(reports.map(report=>[report.mode,
    metrics(report.weekly?.summary,report.selection || report.weekly?.summary)]));
  const panel=node('section');
  const history=campaignEvidence(config,context,reports);
  if (days.length) {
    const summary=primary.weekly?.summary;
    panel.append(campaignResultSummary(summary,primary.selection?.tickets));
    const rows=days.map(day=>{
      const summary=day.analysis?.summary, selection=day.selection || summary;
      const status=dayStatus(day)+(day.capture_state==='partial' ? ' · Partial T−10' : '');
      const coverage=datedCaptureCoverage(day);
      const evidence=coverage ? node('div',status) : status;
      if(coverage) evidence.append(node('small',' · '+coverage));
      const realized=roiPercent(summary);
      return [link(displayDate.format(new Date(day.date+'T12:00:00Z')),
        url({...context.base,...context.filters,view:'daily',date:day.date,mode:context.mode})),evidence,
        selection ? node('span',`${count(summary?.resolved ?? 0)} / ${count(selection.tickets)}`,'experiment-day-graded') : '—',
        money(summary?.pnl_usd),realized==='—' ? realized : node('span',realized,'experiment-day-roi'),
        ...(primary.depth_analysis ? [day.depth_analysis ? `${count(day.depth_analysis.scenarios.quoted.full_size)} / ${count(day.depth_analysis.scenarios.quoted.targeted_picks)}` : '—'] : [])];
    });
    const dates=table(['Date (ET)','Status','Graded / selected','Paper P/L','Realized ROI',
      ...(primary.depth_analysis ? ['Full size / quoted picks'] : [])],rows);
    dates.classList.add('experiment-date-table');
    dates.tabIndex=0;
    dates.setAttribute('role','region');
    dates.setAttribute('aria-label','Results by date');
    dates.querySelector('table').setAttribute('role','table');
    for (const row of dates.querySelectorAll('tr')) row.setAttribute('role','row');
    for (const cell of dates.querySelectorAll('th')) cell.setAttribute('role','columnheader');
    for (const cell of dates.querySelectorAll('td')) cell.setAttribute('role','cell');
    panel.append(dates);
    const totals=node('details',undefined,'experiment-totals');
    totals.append(node('summary','Campaign totals'),summaryTable(config,context.sizingModes,[
      ...metricLabels.map((label,index)=>[label,mode=>values[mode][index]]),
      ['Ungraded trades',mode=>{
        const report=reports.find(value=>value.mode===mode);
        const selected=report.selection?.tickets ?? report.weekly?.summary.tickets;
        return quantity(selected == null ? null : selected-(report.weekly?.summary.resolved || 0));
      }],
    ]),node('p',metricBasis,'workspace-caption'));
    panel.append(totals);
  } else panel.append(node('p','No results yet.','workspace-caption'));
  for (const report of reports) {
    const odds=oddsBreakdown(report.selection?.odds_buckets,reports.length>1 ? sizingTitle(config,report.mode) : '');
    if (odds) history.append(odds);
    if (!report.weekly) continue;
    const analysis=node('details');
    const suffix=reports.length>1 ? ' · '+sizingTitle(config,report.mode) : '';
    analysis.append(node('summary','EV and quote evidence'+suffix),
      node('h4','EV buckets'),table(['Screening EV',...metricLabels],
        report.weekly.buckets.map(bucket=>[band(bucket),...metrics(bucket.summary)])),
      node('h4','Minimum EV comparisons'),
      table(['Minimum EV',...metricLabels],
        report.weekly.thresholds.map(bucket=>['≥'+pct(bucket.minimum),...metrics(bucket.summary)])));
    const quality=qualityComparison(report.weekly.quality);
    if (quality) analysis.append(quality);
    history.append(analysis);
  }
  body.replaceChildren(panel,...(primary.depth_analysis ?
    [depthComparison(primary.depth_analysis,primary.depth_followup_analysis)] : []),history);
}

function showResults(config, visible, context) {
  const panel=card(config.name);
  panel.classList.add('experiment-comparison');
  if (context.allTrades) panel.classList.add('experiment-ledger-page');
  const heading=node('div',undefined,'experiment-heading');
  heading.append(panel.firstElementChild);
  panel.prepend(heading);
  if (context.currentHref) panel.append(versionNotice('Archived experiment · previous rules',
    'Open current results',context.currentHref));
  if (context.archiveHref) panel.append(versionNotice('This link used previous rules. Showing current results.',
    'Open archived snapshot',context.archiveHref));
  if (config.retirement) {
    const cutoff=config.retirement.cutoff_at;
    const state=context.retired ? 'Retired' : 'Retirement scheduled';
    panel.append(node('p',`${state} · ${decisionCutoff(cutoff)}. Saved runs and sporting grades remain available.`,'workspace-notice'));
  }
  const start=context.history ? config.start_date : config.reporting_start_date || config.start_date;
  const dates=campaignDays(config).filter(value=>value>=start)
    .map(value=>[value,displayDate.format(new Date(value+'T12:00:00Z'))]);
  const portfolios=(config.portfolios || Object.keys(portfolioTitles)).map(value=>[value,portfolioTitles[value]]);
  if (visible && !context.retired && context.activeCampaigns.length>1) {
    const picker=field('Experiment',context.activeCampaigns.map(item=>[item.id,item.name]),context.campaign,
      campaign=>change({campaign,variant:context.variant,mode:context.mode,
        view:context.games ? 'daily' : context.allTrades ? 'trades' : 'by-day',
        ledger_view:context.games ? 'games' : null}), 'experiment-choice');
    picker.classList.add('experiment-picker');
    heading.append(picker);
  }
  if (context.retired && context.activeCampaigns.length) heading.append(link('Back to active experiments',url({view:'trades'})));
  const campaignDates=node('p',`${displayDate.formatRange(new Date(start+'T12:00:00Z'),
    new Date(config.end_date+'T12:00:00Z'))} ET`,'experiment-campaign-dates');
  heading.append(campaignDates);
  if(config.reporting_start_date) heading.append(link(context.history ? 'Active reporting period' : 'Full campaign history',
    url({...context.base,history:context.history ? null : '1',date:null,view:context.allTrades ? 'trades' : 'by-day'})));
  const overview=node('section',undefined,'experiment-overview');
  const headline=node('div',undefined,'experiment-headline');
  headline.setAttribute('aria-live','polite');
  const coverage=node('div');
  overview.append(headline,coverage);
  if (context.allTrades) panel.append(overview);
  const period=node('nav',undefined,'workspace-variant');
  period.setAttribute('aria-label','Experiment results');
  const {filters}=context;
  const common={...context.base,mode:context.mode,...filters};
  const tradesLink=link('Trade ledger',url({...common,view:'trades',date:null}));
  tradesLink.setAttribute('aria-label','All trades');
  const dailyLink=link('By day',url({...common,view:'by-day',date:null}));
  dailyLink.setAttribute('aria-label','Results by day');
  const coverageLink=action('Games and coverage',url({...common,...context.gameFilters,
    view:'daily',date:context.date,ledger_view:'games'}));
  coverageLink.setAttribute('aria-label','Games and coverage');
  coverageLink.replaceChildren(node('span','Games and coverage','experiment-tab-full'),
    node('span','Coverage','experiment-tab-short'));
  tradesLink.dataset.tradeTab='';
  dailyLink.dataset.tradeTab='';
  coverageLink.dataset.tradeTab='';
  (context.allTrades ? tradesLink : context.games ? coverageLink : dailyLink).setAttribute('aria-current','page');
  const openEvidence=rules=>{
    const evidence=panel.querySelector('.experiment-history');
    if (!evidence) return;
    evidence.open=true;
    if (rules) evidence.querySelector('details').open=true;
    const selected=rules ? evidence.querySelector('details > summary') : evidence.querySelector('summary');
    selected.focus({preventScroll:true});
    selected.scrollIntoView({block:'nearest'});
  };
  const evidenceButton=node('button','Run evidence');
  evidenceButton.type='button';
  evidenceButton.onclick=()=>openEvidence(window.matchMedia('(max-width: 480px)').matches);
  period.append(link('T−10 paper trades',url({campaign:context.campaign})),tradesLink,dailyLink,coverageLink,evidenceButton);
  panel.append(period);
  const controls=node('div',undefined,'experiment-controls');
  const changeSelection=override=>{
    const latest=new URLSearchParams(location.search);
    change({...context.base,date:context.day ? latest.get('date') || context.date : undefined,
      variant:latest.get('variant') || context.variant,mode:latest.get('mode') || context.mode,
      ...ledgerSelection(latest,context.allTrades ? tradePreferences : ledgerPreferences),...override});
  };
  if (context.day) controls.append(
    field('Game date (Eastern)',dates,context.date,date=>changeSelection({date}),'experiment-date'));
  if (portfolios.length>1) controls.append(
    field('Portfolio',portfolios,context.variant,variant=>changeSelection({variant}),'experiment-portfolio'));
  if (context.sizingModes.length>1) controls.append(field('Sizing',context.sizingModes.map(mode=>[mode,sizingTitle(config,mode)]),
    context.mode,mode=>changeSelection({mode}),'experiment-sizing'));
  if (context.day && !context.games) controls.append(link('All dates',dailyLink.href));
  panel.append(controls);
  const activeRules=node('div',undefined,'experiment-active-rules');
  const selectionRule=config.portfolio_rule===sideAndTotalRule.id ? sideAndTotalRule.title
    : config.portfolio_rule===mainFirstRule.id ? 'One trade per game, main lines first' : 'All qualifying bets';
  activeRules.append(node('p',[
    selectionRule,config.minimum_ev != null && `EV ≥${pct(config.minimum_ev)}`,
    config.minimum_stake_usd != null && `Stake ≥${money(config.minimum_stake_usd)}`,
    sizingTitle(config,context.mode).replace(/^Win /,'Win\u00a0'),
  ].filter(Boolean).join(' · '),'workspace-caption'));
  if (config.retained_replay_start_at) activeRules.append(node('p',
    'First retained T−10 decision · '+decisionCutoff(config.retained_replay_start_at),'workspace-caption'));
  if (config.prospective_start_at) activeRules.append(node('p',
    (config.retained_replay_start_at ? 'Scheduled capture starts · ' : 'First eligible T−10 decision · ')+
    decisionCutoff(config.prospective_start_at),'workspace-caption'));
  const ruleButton=node('button','Active rule','experiment-rule-trigger');
  ruleButton.type='button';
  ruleButton.onclick=()=>openEvidence(true);
  if (!context.day) period.append(ruleButton);
  const body=node('div');
  body.id='experiment-comparison-body';
  panel.append(body,activeRules);
  if (visible && !config.retirement) {
    const edit=link('Edit experiment',url({...context.base,view:'revise'}));
    edit.setAttribute('aria-label','Edit experiment');
    edit.replaceChildren(node('span','Edit experiment','experiment-tab-full'),node('span','Edit','experiment-tab-short'));
    activeRules.append(edit);
    panel.append(retirementForm(context.campaign));
  }
  return panel;
}

function closeCaptureHealth() {
  captureHealthPanel?.close();
  captureHealthPanel=null;
}

function placeFirstDecisions(body, context) {
  const {campaign,config}=context;
  if (config.depth_policy!==nativeDepthPolicy || !config.prospective_start_at) {
    closeFirstDecisions();
    return;
  }
  const date=context.day ? context.date : null;
  const endpoint=campaignAPI(campaign)+'/first-decisions'+(date ? '?'+new URLSearchParams({date}) : '');
  if (firstDecisionPanel?.endpoint!==endpoint) {
    closeFirstDecisions();
    firstDecisionPanel={endpoint,...firstDecisions(endpoint,campaign,date)};
  }
  const anchor=body.parentElement.querySelector('.experiment-overview') || body;
  if (anchor.previousElementSibling!==firstDecisionPanel.section) anchor.before(firstDecisionPanel.section);
  void firstDecisionPanel.refresh();
}

function closeFirstDecisions() {
  firstDecisionPanel?.close();
  firstDecisionPanel=null;
}

function placeCaptureHealth(body, context) {
  const {campaign,config}=context;
  if (!context.visible || context.retired || config.depth_policy!==nativeDepthPolicy || !config.prospective_start_at) {
    closeCaptureHealth();
    return;
  }
  const fresh=captureHealthPanel?.campaign!==campaign || captureHealthPanel?.variant!==context.variant ||
    captureHealthPanel?.mode!==context.mode;
  if (fresh) {
    closeCaptureHealth();
    const gameHref=game=>game.saved_state==='published' && hash.test(game.run_id || '') && hash.test(game.game_id || '')
      && /^\d{4}-\d\d-\d\d$/.test(game.game_date || '')
      ? url({campaign,date:game.game_date,run:game.run_id,view:'daily',ledger_view:'games',game:game.game_id,
        variant:context.variant,mode:context.mode,snapshot:'1'}) : null;
    captureHealthPanel={campaign,variant:context.variant,mode:context.mode,
      ...captureHealth(campaignAPI(campaign)+'/capture-health',campaign,gameHref)};
  }
  if (body.nextElementSibling!==captureHealthPanel.section) body.after(captureHealthPanel.section);
  if (fresh) void captureHealthPanel.refresh();
}

function retirementForm(campaign) {
  const section=node('details');
  const form=node('form',undefined,'workspace-form');
  const label=node('label','Retirement cutoff');
  const cutoff=node('input');
  cutoff.type='text';
  cutoff.maxLength=36;
  cutoff.placeholder='YYYY-MM-DDTHH:MM:SS-05:00';
  label.append(cutoff);
  const save=node('button','Confirm retirement');
  save.type='submit';
  const feedback=node('p');
  feedback.setAttribute('role','status');
  section.append(node('summary','Retire experiment'),node('p',
    'Decisions before the cutoff can finish. Saved runs and sporting grades stay available. Leave the cutoff blank to retire now.',
    'workspace-caption'),form,feedback);
  form.append(label,save);
  form.onsubmit=async event=>{
    event.preventDefault();
    const value=cutoff.value.trim();
    if (value && !validCutoff(value)) {
      feedback.textContent='Enter a retirement cutoff with a time zone.';
      return;
    }
    save.disabled=true;
    try {
      await readJSON(campaignAPI(campaign)+'/retire',{
        method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({cutoff_at:value || null}),
      });
      await render();
    } catch (error) {
      feedback.textContent=error.message;
      save.disabled=false;
    }
  };
  return section;
}

function ledgerNavigation(mount, params, paint) {
  return {
    embedded:true,params,href:overrides=>url({...params,...overrides}),
    go:overrides=>{
      const focus=document.activeElement?.dataset.workbenchFocus;
      const moreFilters=mount.querySelector('.result-more-filters');
      const expanded=moreFilters?.open;
      const next={...params,...overrides};
      history.pushState(history.state,'',url(next));
      for (const tab of root.querySelectorAll('[data-trade-tab]')) {
        const target=new URL(tab.href);
        for (const key of tradePreferences) {
          if (next[key]) target.searchParams.set(key,next[key]);
          else target.searchParams.delete(key);
        }
        tab.href=target.href;
      }
      paint(next);
      if (expanded) {
        const nextFilters=mount.querySelector('.result-more-filters');
        if (nextFilters) nextFilters.open=true;
      }
      if (focus) Array.from(mount.querySelectorAll('[data-workbench-focus]'))
        .find(element=>element.dataset.workbenchFocus===focus)?.focus({preventScroll:true});
    },
  };
}

function paintCampaignTrades(body, ledger, context, query) {
  const {trades,summary,cohorts,capture_counts,capture_details,depth_analysis,depth_candidates,depth_decisions,
    depth_followup_analysis,venue_coverage}=ledger;
  const section=node('section',undefined,'experiment-detail');
  const historyPanel=campaignEvidence(context.config,context,context.sizingModes.map(mode=>({mode})));
  body.replaceChildren(section,historyPanel);
  const overview=body.parentElement.querySelector('.experiment-overview');
  const headline=overview.querySelector('.experiment-headline');
  const coverage=overview.lastElementChild;
  const venuePanel=venue_coverage ? venueCoverage(venue_coverage) : null;
  const cohortChoices=Object.keys(captureCohorts).filter(key=>cohorts?.[key]);
  if (depth_analysis) {
    const exportParams=new URLSearchParams({mode:context.mode,variant:context.variant,export:'1'});
    const actions=node('div',undefined,'workspace-links');
    actions.append(action('Export trades and public book evidence',campaignAPI(context.campaign)+'/trades?'+exportParams));
    historyPanel.before(depthComparison(depth_analysis,depth_followup_analysis),
      depthDecisions(depth_decisions || []),depthCandidates(depth_candidates),actions);
  }
  const readEvidence=new Map();
  function paint(params) {
    const navigation=ledgerNavigation(section,params,paint);
    const cohort=cohortChoices.includes(params.trade_capture) ? params.trade_capture : 'all';
    const visibleCohort=cohort==='all' ? undefined : cohorts[cohort];
    const current=visibleCohort?.summary || summary;
    const coverageCounts=visibleCohort?.capture_counts || capture_counts;
    headline.replaceChildren(campaignResultSummary(current,current?.tickets,coverageCounts));
    const previouslyOpen=coverage.firstElementChild?.open;
    const disclosure=campaignCoverage(coverage,coverageCounts,capture_details,context,cohort,cohort==='all' ? venuePanel : null);
    disclosure.open=Boolean(previouslyOpen);
    const captureFilter=cohortChoices.some(key=>key!=='unspecified') ? field('Capture source',
      [['all','All captures'],...cohortChoices.map(key=>[key,captureCohorts[key]])],cohort,
      value=>navigation.go({trade_capture:value==='all' ? null : value,trade_page:null,trade:null}),'experiment-capture-source') : null;
    if (captureFilter) captureFilter.querySelector('select').dataset.workbenchFocus='capture-source';
    const filters=ledgerSelection(new URLSearchParams(present(params)),tradePreferences.filter(key=>key!=='trade_page'));
    const dailyHref=trade=>url({...context.base,view:'daily',mode:context.mode,date:trade.game_date,run:trade.run_id,...filters,
      ...(trade.result_id ? {trade:trade.id,result:trade.result_id} : {ticket:trade.id,snapshot:'1'})});
    const campaignInspect=(container,trade,loaded)=>{
      const path=runAPI(trade.run_id);
      const frozen=node('div');
      const grade=node('div');
      const details=node('details');
      details.append(node('summary','History & evidence'),frozen);
      if (trade.depth) container.append(depthTrade(trade.depth));
      if (venue_coverage) container.append(link('Compare venues for this game',url({...context.base,
        view:'daily',mode:context.mode,date:trade.game_date,run:trade.run_id,ledger_view:'games',game:trade.game_id})));
      container.append(grade,details);
      frozen.append(node('p','Reading frozen trade evidence…'));
      const read=address=>{
        if (!readEvidence.has(address)) readEvidence.set(address,readJSON(address).catch(error=>{
          readEvidence.delete(address);
          throw error;
        }));
        return readEvidence.get(address);
      };
      read(path+'/tickets/'+encodeURIComponent(trade.id)).then(evidence=>{
        if (!container.isConnected) return;
        loaded(evidence);
        renderSavedEvidence(frozen,evidence,{ticket:true,resultReview:true,showPortfolioSelection:true,exportLink:path+'?export=1',
          gameLink:game=>detailLink(new URL(dailyHref(trade),location.href).searchParams,{ticket:null,evidence:game})});
        if (!trade.result_id) campaignTradeEvidence(grade,details,trade,null,context.variant,evidence.evidence?.checkpoint);
      }).catch(error=>{if (container.isConnected) frozen.replaceChildren(node('p',error.message));});
      if (trade.result_id) {
        const resultQuery=new URLSearchParams({variant:context.variant,version:trade.result_id});
        read(path+'/results?'+resultQuery).then(value=>{
          if (container.isConnected) campaignTradeEvidence(grade,details,trade,value.report,context.variant);
        }).catch(error=>{if (container.isConnected) grade.replaceChildren(node('p',error.message));});
      }
    };
    const shown=cohort==='all' ? trades : trades.filter(trade=>trade.capture_cohort===cohort);
    const tradeLedger=campaignTradeLedger(shown,context.config,navigation,{dailyHref,campaignInspect,captureFilter});
    section.replaceChildren(tradeLedger.section);
    const bookmark=address=>{
      const cleaned=new URL(address,location.href);
      cleaned.searchParams.delete('trade');
      cleaned.searchParams.sort();
      return cleaned.pathname+cleaned.search;
    };
    const compatible=new Set([bookmark(location.href),bookmark(navigation.href({trade:null}))]);
    syncTradeBookmark=()=>{
      const current=new URL(location.href);
      const trade=current.searchParams.get('trade');
      return compatible.has(bookmark(current.href)) && tradeLedger.select(trade);
    };
  }
  paint({...context.base,mode:context.mode,...ledgerSelection(query,tradePreferences),trade:query.get('trade')});
}

function paintDay(body,data,config,context,detail) {
  const {sizingModes}=context;
  const day=data.modes[context.mode] || data.modes[sizingModes[0]];
  body.replaceChildren(detail || node('p',context.visible ? dayStatus(day) : 'No saved snapshot','workspace-caption'));
  const totals=node('details',undefined,'experiment-totals');
  totals.append(node('summary','Daily totals'),comparisonTable(data,context),node('p',metricBasis,'workspace-caption'));
  const coverage=datedCaptureCoverage(day);
  if(coverage) totals.append(node('p',coverage,'workspace-caption'));
  if (day.depth_analysis) totals.append(depthComparison(day.depth_analysis,day.depth_followup_analysis));
  const history=campaignEvidence(config,context);
  const snapshotsPanel=node('details');
  snapshotsPanel.append(node('summary','Saved snapshots'));
  for (const mode of sizingModes) {
    const odds=oddsBreakdown(data.modes[mode].selection?.odds_buckets,sizingModes.length>1 ? sizingTitle(config,mode) : '');
    if (odds) totals.append(odds);
    if (sizingModes.length>1) snapshotsPanel.append(node('h3',sizingTitle(config,mode)));
    const snapshots=data.modes[mode].snapshots || [];
    if (!snapshots.length) snapshotsPanel.append(node('p','No snapshot published yet.'));
    else {
      const list=node('ul');
      for (const snapshot of snapshots) {
        const item=node('li');
        item.append(link(time(snapshot.recorded_at),url({...context.base,mode,run:snapshot.id,snapshot:'1'})));
        list.append(item);
      }
      snapshotsPanel.append(list);
    }
  }
  history.append(snapshotsPanel);
  body.append(totals,history);
  if (sizingModes.length>1) {
    const destination=campaignAPI(context.campaign)+'/days/'+context.date+'?'+new URLSearchParams({
      variant:context.variant,export:'1',
    });
    history.querySelector('.workspace-links').append(action('Export comparison',destination));
  }
  return history;
}

function detailLink(query,changes) {
  return url({...Object.fromEntries(query),...changes});
}

async function sourceDialog(id, query, version) {
  const ticket=query.get('ticket'), evidence=query.get('evidence');
  const selected=ticket || evidence;
  if (!hash.test(selected || '')) return;
  const content=byId('experiment-source-content');
  byId('experiment-source-title').textContent=ticket ? 'Saved paper trade' : 'Frozen game evidence';
  content.replaceChildren(node('p','Reading saved evidence…'));
  const openedAt=location.pathname+location.search;
  source.onclose=()=>{
    if (openedAt===location.pathname+location.search) {
      history.replaceState(history.state,'',detailLink(query,{ticket:null,evidence:null}));
    }
  };
  if (!source.open) source.showModal();
  try {
    const evidence=await readJSON(runAPI(id)+(ticket ? '/tickets/' : '/evidence/')+selected);
    if (version!==requestVersion) return;
    renderSavedEvidence(content,evidence,{
      ticket:Boolean(ticket),exportLink:runAPI(id)+'?export=1',
      gameLink:game=>detailLink(query,{evidence:game,ticket:null}),
    });
  } catch (error) {
    if (version===requestVersion) content.replaceChildren(node('p',error.message));
  }
}

async function openDetail(mount,selected,query,context,version,historyPanel=null) {
  const id=selected.run.id;
  const {config,date,variant,campaign}=context;
  const mode=selected.definition.sizing_mode || selected.report.policy.sizing_mode || 'kelly';
  const base={...context.base,date,campaign,mode,run:id};
  const initial={...Object.fromEntries(query),...base,ticket:null,evidence:null};
  const resultRoot=node('div');
  mount.tabIndex=-1;
  mount.setAttribute('aria-label','Games and trades');
  mount.replaceChildren(resultRoot);
  const savedSnapshot=query.get('snapshot')==='1' || (context.latestRun && context.latestRun!==id);
  if (savedSnapshot && !context.currentHref) {
    mount.insertBefore(node('p','Saved snapshot','workspace-caption'),resultRoot);
  }
  const href=overrides=>url({...initial,...overrides});
  const paper=String(selected.report.policy.execution || '').startsWith('paper_only');
  const audit=panel=>{
    renderRun(panel,selected,{
      embedded:Boolean(campaign),variant,variantLink:key=>href({variant:key,result:null,trade:null}),
      ticketLink:ticket=>href({ticket:ticket.id}),
      gameLink:game=>href({evidence:game.game_id}),
      exportLink:runAPI(id)+'?export=1',offerExportLink:runAPI(id)+'/offers',
      priorRunLink:prior=>href({run:prior,result:null,trade:null,snapshot:'1'}),
    });
  };
  if (!paper) audit(resultRoot);
  else {
    resultRoot.append(node('p','Loading trades…','workspace-caption'));
    const details=node('details',undefined,'workspace-panel');
    details.append(node('summary','Original selection and capture evidence'));
    details.addEventListener('toggle',()=>{if (details.open && details.childElementCount===1) audit(details);});
    (historyPanel || mount).append(details);
    const tickets=new Map();
    const inspect=(container, trade, loaded)=>{
      container.append(node('p','Reading frozen quote and sizing calculation…'));
      if (!tickets.has(trade.id)) tickets.set(trade.id,readJSON(runAPI(id)+'/tickets/'+trade.id));
      tickets.get(trade.id).then(evidence=>{
        if (version!==requestVersion || !container.isConnected) return;
        loaded?.(evidence);
        renderSavedEvidence(container,evidence,{
          ticket:true,resultReview:true,exportLink:runAPI(id)+'?export=1',
          gameLink:game=>href({evidence:game}),
        });
      }).catch(error=>{
        tickets.delete(trade.id);
        if (container.isConnected) container.replaceChildren(node('p',error.message));
      });
    };
    let analysis;
    try {
      const filters=new URLSearchParams(present({variant,version:initial.result}));
      analysis=await readJSON(runAPI(id)+'/results?'+filters);
    } catch(error) {
      analysis={error:error.message};
    }
    if (version!==requestVersion) return;
    function paint(params) {
      const navigation={
        ...ledgerNavigation(resultRoot,params,paint),variant,mode,config,historyPanel,topCoverage:Boolean(campaign),
        pinned:Boolean(params.result),showSnapshotOdds:!campaign || savedSnapshot || Boolean(params.result),
        game:params.game,trade:params.trade,
        filter:['traded','zero','missing','missing_results','unresolved','frozen','reconstructed'].includes(params.filter) ? params.filter : 'all',
        tradeFilter:['win','loss','push','void','unresolved'].includes(params.trade_filter) ? params.trade_filter : 'all',
        modeHref:(target,trade)=>url({...base,...ledgerSelection(new URLSearchParams(present(params))),mode:target,run:selected.sizing_runs?.[target],
          sizing_quote:trade?.frozen_quote_id,sizing_bet:trade?.equivalent_bet_id}),
        coverageHref:game=>game.league && game.league!=='NCAAB' ? null
          : coverageURL(new URLSearchParams(present({...base,scope:'mens-d1'})),
            {coverage_game:game.occurrence_id || game.game_id})+'#mens-d1-issues',
      };
      renderResults(resultRoot,selected,analysis,navigation,inspect);
      const coverage=selected.venue_coverage;
      if (coverage && (params.ledger_view==='games' || navigation.game || navigation.filter!=='all')) {
        const selectedGame=coverage.games.find(game=>game.game_id===navigation.game);
        const panel=selectedGame ? gameVenueCoverage(selectedGame) : venueCoverage(coverage.summary);
        if (!analysis.report && !selectedGame && coverage.games.length) {
          const games=node('details'), list=node('ul');
          games.append(node('summary','Compare venues for a game'),list);
          for (const game of coverage.games) {
            const item=node('li');
            item.append(link(game.title,navigation.href({game:game.game_id,ledger_view:'games'})));
            list.append(item);
          }
          panel.append(games);
        }
        resultRoot.prepend(panel);
      }
    }
    paint(initial);
  }
  if (version!==requestVersion) return;
  if (query.get('trade') || query.get('game')) {
    mount.querySelector('.paper-result-trade h3, .paper-result-trade h4, .paper-result-game h3')?.focus();
  } else if (query.has('run') && !source.open) {
    mount.focus({preventScroll:true});
  }
  await sourceDialog(id,query,version);
}

function change(overrides) {
  const focus=document.activeElement;
  history.pushState(null,'',url(overrides));
  render({focus});
}

async function showArchive(selected,query,version) {
  const variant=query.get('variant')==='all_venues' ? 'all_venues' : 'best_venue';
  const config=selected.report.policy;
  root.replaceChildren();
  const section=node('section',undefined,'experiment-detail');
  root.append(node('p','Archived experiment · saved run evidence','workspace-notice'),section);
  const context={date:selected.run.date,variant,config,base:{run:selected.run.id,variant}};
  await openDetail(section,selected,query,context,version);
}

function liveTotals(states) {
  const recorded=Object.values(states).reduce((sum,value)=>sum+value,0);
  const blocked=(states.source_failure || 0)+(states.evidence_failure || 0)+(states.deadline_miss || 0);
  return {recorded,blocked,passes:states.pass || 0,trades:states.trade || 0};
}

function savedCoverage(saved) {
  return [`${count(saved.usable)} of ${count(saved.tracked)} games with usable inputs`,
    saved.blocked && unit(saved.blocked,'blocked game'),saved.pending && unit(saved.pending,'game awaiting capture','games awaiting capture'),
  ].filter(Boolean).join(' · ');
}

function landingDayStatus(day) {
  if (day.replay_error) return ['Replay failed',replayReasons[day.replay_error]].filter(Boolean).join(' · ');
  if (day.state==='replaying') return 'Replay in progress';
  if (day.state==='deferred_for_capture') return 'Replay waiting for protected capture';
  if (day.state==='before_first_decision') return 'Before the first decision cutoff';
  if (day.state==='replay_queued') return 'Replay queued';
  if (day.grading_error) return 'Grading update failed';
  if (!day.saved) return 'Awaiting saved replay';
  const {summary,usable,pending}=day.saved;
  if (summary.tickets) {
    if (day.grading_pending && summary.resolved) return 'Grades updating · last grades shown';
    if (summary.resolved===summary.tickets) return 'Graded';
    return summary.resolved ? 'Partially graded' : 'Awaiting grades';
  }
  if (pending) return 'Capture pending';
  return usable ? 'No qualifying paper trades' : 'No usable inputs saved';
}

function preparedDateRows(result, base) {
  const rows=result.days.map(day=>{
    const {saved,decisions}=day;
    const live=liveTotals(decisions);
    const outcome=node('div',landingDayStatus(day));
    if (day.replay_error) outcome.append(node('small',` · Attempted ${easternAt(day.checked_at)}`));
    if (saved) outcome.append(node('small',` · ${savedCoverage(saved)}`));
    if (day.replay_error && saved) outcome.append(node('small',` · Earlier result saved ${easternAt(saved.saved_at)}`));
    if (live.recorded) outcome.append(node('small',` · ${unit(live.passes,'verified pass','verified passes')}, ${unit(day.live_tickets,'live paper trade')}, ${unit(live.blocked,'blocked first decision')}`));
    return [link(dateLabel(day.date),url({...base,view:'daily',date:day.date})),outcome,
      saved ? `${count(saved.summary.resolved)} / ${count(saved.summary.tickets)}` : '—',
      saved?.summary.resolved ? money(saved.summary.pnl_usd) : '—',roiPercent(saved?.summary)];
  });
  if (!rows.length) {
    const empty=node('div',undefined,'experiment-prepared-state');
    empty.append(node('p','The first Eastern game date has yet to arrive.'),link('T−10 paper trades',url()));
    return empty;
  }
  const dates=table(['Date (ET)','Outcome and evidence','Graded / selected','Paper P/L','Realized ROI'],rows);
  dates.classList.add('experiment-date-table');
  dates.tabIndex=0;
  dates.setAttribute('role','region');
  dates.setAttribute('aria-label','Results by date');
  dates.querySelector('table').setAttribute('role','table');
  for (const row of dates.querySelectorAll('tr')) row.setAttribute('role','row');
  for (const cell of dates.querySelectorAll('th')) cell.setAttribute('role','columnheader');
  for (const cell of dates.querySelectorAll('td')) cell.setAttribute('role','cell');
  return dates;
}

function preparedLoading(byDay) {
  const shell=node('div',undefined,'workspace-card experiment-prepared-state experiment-prepared-loading landing-skeleton');
  shell.setAttribute('aria-hidden','true');
  const line=()=>node('span',undefined,'landing-skeleton-line');
  const row=length=>{
    const group=node('div',undefined,'landing-skeleton-row');
    group.append(...Array.from({length},line));
    return group;
  };
  const content=node('div',undefined,`experiment-skeleton-content${byDay ? '' : ' experiment-skeleton-summary'}`);
  content.append(...(byDay ? [row(2),row(2)] : Array.from({length:5},line)));
  shell.append(line(),line(),row(3),content);
  root.replaceChildren(shell);
  root.setAttribute('aria-busy','true');
}

function paintPreparedExperiment(value, byDay) {
  const {campaigns,result}=value;
  root.setAttribute('aria-busy','false');
  if (!result) {
    const empty=card('No active experiments');
    empty.classList.add('experiment-prepared','experiment-prepared-state');
    empty.append(node('p','Use Create experiment to schedule the first paper decisions.'));
    if (campaigns.length) empty.append(retiredExperiments(campaigns));
    root.replaceChildren(empty);
    return null;
  }
  const config=campaigns.find(campaign=>campaign.id===result.campaign_id);
  const base={campaign:config.id,mode:result.mode,variant:result.variant};
  const panel=card(config.name);
  panel.classList.add('experiment-comparison','experiment-prepared');
  panel.append(node('p',`${dateLabel(config.start_date)} – ${dateLabel(config.end_date)} · Eastern time`,'experiment-campaign-dates'));
  const nav=node('nav',undefined,'workspace-variant');
  nav.setAttribute('aria-label','Experiment results');
  const overview=link('Experiment audit',url({view:'audit'}));
  const dates=link('By day',url({view:'by-day'}));
  dates.setAttribute('aria-label','Results by day');
  (byDay ? dates : overview).setAttribute('aria-current','page');
  nav.append(link('T−10 paper trades',url({campaign:config.id})),dates,link('Replay trades',url({...base,view:'trades'})),overview);
  panel.append(nav);
  let health;
  if (byDay) panel.append(preparedDateRows(result,base));
  else {
    const status=node('section',undefined,'experiment-overview experiment-prepared-summary');
    status.setAttribute('aria-label','Campaign outcome');
    const {coverage,saved_summary:summary,saved_days:days,live}=result;
    const liveCounts=liveTotals(live.counts);
    const headline=summary.tickets ? campaignResultSummary(summary) : node('h3',
      liveCounts.trades ? 'Live paper trades recorded' : days || liveCounts.recorded ? 'No paper trades selected' : 'Awaiting the first saved result');
    status.append(headline);
    if (days) status.append(node('p',`${savedCoverage(coverage)} in saved results, ${dateLabel(result.start)} – ${dateLabel(result.end)}.`));
    else status.append(node('p','Saved input coverage will appear after the first replay finishes.'));
    const firstDecisions=node('section',undefined,'experiment-prepared-decisions');
    firstDecisions.setAttribute('aria-label','First paper decisions');
    if (live.since) firstDecisions.append(node('p',liveCounts.recorded
      ? `${unit(liveCounts.passes,'verified pass','verified passes')} · ${unit(live.tickets,'live paper trade')} · ${unit(liveCounts.blocked,'blocked first decision')} across ${unit(liveCounts.recorded,'recorded decision')} since ${easternAt(live.since)}.`
      : `No first paper decisions recorded since ${easternAt(live.since)}.`));
    status.append(firstDecisions);
    const latest=result.days.find(day=>day.replay_error || day.saved);
    if (latest) status.append(node('p',[`${dateLabel(latest.date)} · ${landingDayStatus(latest)}`,
      latest.replay_error && `attempted ${easternAt(latest.checked_at)}`,
      latest.saved && `${latest.replay_error ? 'earlier result' : 'result'} saved ${easternAt(latest.saved.saved_at)}`,
    ].filter(Boolean).join(' · ')));
    if (live.preview.length) {
      const [first]=live.preview;
      const state={trade:'Paper trade',pass:'Verified pass',source_failure:'Sportsbook capture blocked',
        evidence_failure:'Evidence blocked',deadline_miss:'Decision deadline missed'}[first.state];
      status.append(node('p',`Latest first decision · ${state} · ${first.title || 'Tracked game'} · ${easternAt(first.decided_at)}`));
      const wave=verifiedDecisionWave(live.preview);
      if (wave.childElementCount) firstDecisions.append(wave);
    }
    if (result.saved_reasons.length || live.reasons.length) {
      const gaps=node('ul',undefined,'experiment-prepared-gaps');
      for (const [label,reasons] of [['Saved input gaps',result.saved_reasons],['First-decision blockers',live.reasons]]) {
        if (reasons.length) gaps.append(node('li',`${label} · ${reasons.map(([reason,n])=>`${count(n)} ${captureReason(reason)}`).join(' · ')}`));
      }
      status.append(gaps);
    }
    panel.append(status);
  }
  if (value.snapshot_built_at) panel.append(node('p',`Prepared ${easternAt(value.snapshot_built_at)}`,'workspace-caption'));
  const context={base,campaign:config.id,mode:result.mode,variant:result.variant,retiredCampaigns:campaigns.filter(item=>isRetired(item,Date.now()))};
  const evidence=campaignEvidence(config,context);
  const analysis=node('div',undefined,'workspace-links');
  analysis.append(action('Detailed campaign results',url({...base,view:'by-day'})),
    action('Games and coverage',url({...base,view:'daily',date:defaultDate(config),ledger_view:'games'})));
  evidence.append(analysis);
  const auditPath=campaignAPI(config.id);
  if (!byDay && result.live.preview.length) evidence.append(recentFirstDecisions(result.live.preview,auditPath+'/first-decisions'));
  if (!byDay && config.depth_policy===nativeDepthPolicy && config.prospective_start_at) {
    const audit=node('details');
    audit.append(node('summary','Rolling capture health'));
    health=captureHealth(auditPath+'/capture-health',config.id,
      game=>game.saved_state==='published' && hash.test(game.run_id || '') && hash.test(game.game_id || '')
        ? url({...base,date:game.game_date,run:game.run_id,view:'daily',ledger_view:'games',game:game.game_id,snapshot:'1'}) : null,
      {poll:false});
    audit.append(health.section);
    audit.addEventListener('toggle',()=>{if (audit.open) void health.refresh();});
    evidence.append(audit);
  }
  const active=campaigns.filter(item=>!isRetired(item,Date.now()));
  if (active.length>1) evidence.append(field('Experiment',active.map(item=>[item.id,item.name]),config.id,
    campaign=>change({campaign,view:byDay ? 'by-day' : 'audit'}),'experiment-choice'));
  if (config.retirement) evidence.append(node('p',`Retirement scheduled · ${easternAt(config.retirement.cutoff_at)}`,'workspace-caption'));
  else evidence.append(link('Edit experiment',url({...base,view:'revise'})),retirementForm(config.id));
  panel.append(evidence);
  root.replaceChildren(panel);
  return health;
}

async function renderPrepared(query, version) {
  const view=query.get('view');
  const options=['view','campaign','mode','variant'];
  if (!['by-day','audit'].includes(view) || [...query.keys()].some(key=>!options.includes(key)) ||
      query.size!==new Set(query.keys()).size) return false;
  let timer, request, snapshot, snapshotState, pending, health;
  const byDay=view==='by-day';
  const stop=()=>{
    if (stopLanding===stop) stopLanding=null;
    clearTimeout(timer);
    request?.abort();
    health?.close();
    document.removeEventListener('visibilitychange',visibility);
  };
  const visibility=()=>{if (!document.hidden && !request) void refresh();};
  const hasResult=()=>snapshot || root.querySelector('.experiment-prepared');
  function unavailable(message) {
    root.setAttribute('aria-busy','false');
    setStatus(message);
    if (root.querySelector('.experiment-prepared, .experiment-prepared-state button')) return;
    const panel=node('div',undefined,'experiment-prepared-state');
    const retry=node('button','Retry results');
    retry.type='button';
    retry.onclick=async()=>{
      if (request) return;
      const hadFocus=document.activeElement===retry;
      retry.disabled=true;
      setStatus('Checking for a prepared result…');
      await refresh();
      retry.disabled=false;
      if (hadFocus && document.activeElement===document.body) {
        const target=retry.isConnected ? retry : root.querySelector('h2');
        if (target) {
          if (target!==retry) target.tabIndex=-1;
          target.focus({preventScroll:true});
        }
      }
    };
    panel.append(retry);
    root.replaceChildren(panel);
  }
  function paintPending() {
    if (!pending || root.querySelector('details[open]') || root.contains(document.activeElement)) return;
    health?.close();
    health=paintPreparedExperiment(pending,byDay);
    pending=null;
  }
  async function refresh() {
    clearTimeout(timer);
    if (document.hidden || request || version!==requestVersion) return true;
    request=new AbortController();
    try {
      const suffix=snapshot ? '?'+new URLSearchParams({version:snapshot}) : '';
      const response=await fetch(endpoint+'/landing'+suffix,{cache:'no-store',
        signal:AbortSignal.any([request.signal,AbortSignal.timeout(6000)])});
      if (version!==requestVersion) return true;
      if (!snapshot && response.status===404) {
        stop();
        root.querySelector('.experiment-prepared-loading')?.remove();
        root.setAttribute('aria-busy','false');
        return false;
      }
      if (response.status===304) {snapshotState='ready'; paintPending(); setStatus(); return true;}
      const value=await response.json();
      if (version!==requestVersion) return true;
      if (!Array.isArray(value.campaigns)) {
        if (value.snapshot_state==='preparing' && !root.querySelector('.experiment-prepared')) {
          if (!root.querySelector('.experiment-prepared-loading')) preparedLoading(byDay);
          setStatus('Preparing campaign results…');
        } else unavailable(hasResult() ? 'Refresh unavailable. Showing the last prepared campaign results.' : 'Campaign results are temporarily unavailable.');
        return true;
      }
      if (!snapshot && [['campaign','campaign_id'],['mode','mode'],['variant','variant']].some(([key,field])=>
         query.has(key) && query.get(key)!==value.result?.[field])) {
        stop();
        root.querySelector('.experiment-prepared-loading')?.remove();
        root.setAttribute('aria-busy','false');
        return false;
      }
      if (value.snapshot_version!==snapshot || value.snapshot_state!==snapshotState) {
        const first=!snapshot;
        if (first || value.snapshot_version!==snapshot) pending=value;
        snapshot=value.snapshot_version;
        snapshotState=value.snapshot_state;
        if (first) {
          health=paintPreparedExperiment(value,byDay);
          pending=null;
        }
      }
      paintPending();
      setStatus(value.snapshot_state==='delayed' ? 'Refresh delayed. Showing the last prepared campaign results.' : '');
    } catch {
      if (version===requestVersion) unavailable(hasResult()
        ? 'Refresh unavailable. Showing the last prepared campaign results.' : 'Campaign results are temporarily unavailable.');
    } finally {
      request=null;
      if (version===requestVersion && stopLanding===stop) timer=window.setTimeout(refresh,10000);
    }
    return true;
  }
  closeCaptureHealth();
  closeFirstDecisions();
  if (!root.querySelector('.experiment-prepared')) preparedLoading(byDay);
  stopLanding=stop;
  document.addEventListener('visibilitychange',visibility);
  return refresh();
}

async function render({keepComparison=false,focus=null}={}) {
  const version=++requestVersion;
  stopLanding?.();
  stopLanding=null;
  syncTradeBookmark=null;
  let query=new URLSearchParams(location.search);
  const audit=query.get('view')==='audit';
  const heading=byId('experiments-main').querySelector('h1');
  heading.textContent=audit ? 'Experiment audit' : 'Experiments';
  heading.nextElementSibling.hidden=audit;
  closeCaptureHealth();
  closeFirstDecisions();
  if ([...query.keys()].every(key=>paperTradeFields.includes(key))) {
    await renderPaperTrades(query,version);
    return;
  }
  const isCreate=['create','schedule'].includes(query.get('view'));
  if (source.open) source.close();
  if (isCreate) {
    root.replaceChildren();
    setStatus();
    campaignForm(root,null,null,undefined,undefined,{
      dataFilters:query.get('from')==='data' ? query : null,backHref:url(),
      afterSave:(value,variant)=>url({campaign:value.id,variant}),
    });
    return;
  }
  setStatus('Reading experiments…');
  try {
    if (await renderPrepared(query,version) || version!==requestVersion) return;
    const {campaigns,successors={}}=await readJSON(endpoint+'/campaigns');
    if (version!==requestVersion) return;
    const now=Date.now();
    const activeCampaigns=campaigns.filter(campaign=>!isRetired(campaign,now));
    const retiredCampaigns=campaigns.filter(campaign=>isRetired(campaign,now));
    const pinned=query.get('snapshot')==='1' || hash.test(query.get('result') || '');
    const requestedCampaign=query.get('campaign');
    const knownSuccessor=!pinned && campaigns.some(item=>item.id===successors[requestedCampaign]);
    const run=query.get('run');
    let selected;
    if (query.get('view')!=='trades' && hash.test(run || '') && (!knownSuccessor || !query.has('date'))) {
      const readRun=readJSON(runAPI(run));
      selected=await (knownSuccessor ? readRun.catch(()=>null) : readRun);
    }
    if (version!==requestVersion) return;
    const original=requestedCampaign || selected?.definition.campaign_id;
    const successor=campaigns.find(item=>item.id===successors[original]);
    const redirected=successor && !pinned;
    if (redirected) {
      const editing=query.get('view')==='revise';
      const destination=currentDestination(successor,query,selected?.run.date);
      if (editing) Object.assign(destination,{view:'revise',ledger_view:null});
      const archiveHref=url({...Object.fromEntries(query),campaign:original,snapshot:'1',
        view:editing ? null : query.get('view')});
      history.replaceState({experimentRedirect:{campaign:successor.id,archiveHref}},'',url(destination));
      query=new URLSearchParams(present(destination));
      selected=null;
    }
    if (selected && !selected.definition.campaign_id) {
      closeCaptureHealth();
      closeFirstDecisions();
      setStatus();
      await showArchive(selected,query,version);
      return;
    }
    const id=query.get('campaign') || selected?.definition.campaign_id || activeCampaigns[0]?.id;
    if (!id) {
      closeCaptureHealth();
      closeFirstDecisions();
      root.replaceChildren(node('p',retiredCampaigns.length ? 'No active experiments.' :
        'No saved experiments are available. Create an experiment to replay retained paper data.'));
      if (retiredCampaigns.length) root.append(retiredExperiments(retiredCampaigns));
      setStatus();
      return;
    }
    const known=campaigns.find(experiment=>experiment.id===id);
    const config=known || (await readJSON(campaignAPI(id))).config;
    if (version!==requestVersion) return;
    const dates=campaignDays(config);
    const wanted=selected?.run.date || query.get('date');
    const historical=Boolean(config.reporting_start_date && (query.get('history')==='1' ||
      (dates.includes(wanted) && wanted<config.reporting_start_date)));
    const date=dates.includes(wanted) ? wanted : defaultDate(config);
    const variant=configuredPortfolio(config,query.get('variant'));
    const detailRequested=wantsDetails(query);
    const view=query.get('view');
    const allTrades=view==='trades' || (!detailRequested && !wanted && !dayViews.includes(view));
    const day=!allTrades && Boolean(detailRequested || view==='daily' || (wanted && !['weekly','by-day'].includes(view)));
    const cumulative=!day && !allTrades;
    const games=day && (query.get('ledger_view')==='games' || query.has('game') || query.has('filter'));
    const base={campaign:id,date:day ? date : undefined,variant,history:historical ? '1' : undefined,
      view:allTrades ? 'trades' : day ? 'daily' : 'by-day',...(!known ? {snapshot:'1'} : {})};
    if (known && !config.retirement && query.get('view')==='revise') {
      root.replaceChildren();
      setStatus();
      campaignForm(root,config,id,variant,base,{
        backHref:url({campaign:id,date:query.get('date'),variant}),
        afterSave:(value,key)=>url({campaign:value.id,date:query.get('date'),variant:key}),
      });
      return;
    }
    const sizingModes=id===win10Campaign ? ['fixed_profit'] : configuredModes(config);
    const requestedMode=selected?.definition.sizing_mode || query.get('mode');
    const mode=sizingModes.includes(requestedMode) ? requestedMode : sizingModes[0];
    const currentHref=successor && !redirected ? url(currentDestination(successor,query,wanted)) : null;
    const redirect=history.state?.experimentRedirect;
    const archiveHref=redirect?.campaign===id ? redirect.archiveHref : null;
    const context={base,campaign:id,date,variant,config,mode,sizingModes,day,cumulative,games,allTrades,activeCampaigns,retiredCampaigns,
      history:historical,
      filters:ledgerSelection(query,tradePreferences),gameFilters:ledgerSelection(query,['game_sport','filter']),
      visible:Boolean(known),retired:isRetired(config,now),archiveHref,currentHref};
    if (audit) {
      const panel=card(config.name);
      const body=node('div');
      panel.append(link('T−10 paper trades',url({campaign:id})),body);
      const details=url({campaign:id,view:'daily',date,ledger_view:'games'});
      body.append(link('Games and coverage',details));
      if (config.depth_policy!==nativeDepthPolicy || !config.prospective_start_at) {
        body.append(node('p','Live capture audit is unavailable for this experiment.'));
      }
      root.replaceChildren(panel);
      placeFirstDecisions(body,context);
      placeCaptureHealth(body,context);
      setStatus();
      return;
    }
    let body=keepComparison && !redirected && root.querySelector('#experiment-comparison-body');
    if (!body) {
      const heading=showResults(config,known,context);
      const restoreFocus=focus && document.activeElement===focus && root.contains(focus);
      root.replaceChildren(heading);
      if (restoreFocus && focus.id) byId(focus.id)?.focus({preventScroll:true});
      body=heading.querySelector('#experiment-comparison-body');
    }
    if (allTrades) {
      const params=new URLSearchParams({variant,mode});
      if(historical) params.set('history','1');
      const path=campaignAPI(id)+'/trades?';
      const ledger=await readJSON(path+params);
      const trade=query.get('trade');
      if(version===requestVersion && config.reporting_start_date && !historical && hash.test(trade || '') &&
          !ledger.trades.some(row=>row.id===trade)) {
        params.set('history','1');
        const archive=await readJSON(path+params);
        if(version!==requestVersion) return;
        if(archive.trades.some(row=>row.id===trade)) {
          history.replaceState(history.state,'',url({...Object.fromEntries(query),history:'1'}));
          await render();
          return;
        }
      }
      if (version!==requestVersion) return;
      paintCampaignTrades(body,ledger,context,query);
      setStatus();
      return;
    }
    if (cumulative) {
      const options=historical ? {history:'1'} : {};
      const reports=await Promise.all(sizingModes.map(mode=>readJSON(campaignPath(id,variant,mode,options))));
      if (version!==requestVersion) return;
      renderCampaignResults(body,reports,config,context);
      setStatus();
      return;
    }
    const data=await readJSON(campaignAPI(id)+'/days/'+date+'?'+new URLSearchParams({variant}));
    if (version!==requestVersion) return;
    context.latestRun=data.modes[selected?.definition.sizing_mode || mode]?.run_id;
    const detail=selected || context.latestRun ? node('section',undefined,'experiment-detail') : null;
    const historyPanel=paintDay(body,data,config,context,detail);
    setStatus();
    if (!selected && context.latestRun) selected=await readJSON(runAPI(context.latestRun));
    if (version!==requestVersion || !selected) return;
    if (selected.definition.campaign_id!==id) {
      setStatus('The saved run belongs to another experiment.');
      return;
    }
    await openDetail(detail,selected,query,context,version,historyPanel);
  } catch(error) {
    if (version===requestVersion) setStatus(error.message);
  }
}

window.addEventListener('popstate',()=>{if (!syncTradeBookmark?.()) render();});
render();
