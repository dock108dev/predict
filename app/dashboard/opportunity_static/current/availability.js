import {count,details,link,node,pairs,pct,readJSON,stack,table,money} from './workspace-ui.js';
import {fairOdds,number,readable,selection,venue} from './workspace-format.js';

import {paperBreakdowns,paperFacts,paperHeadline,paperLabel,paperResults,paperRules,reviewPaper} from './verified-paper.js';

import {timezone} from './desk-preferences.js';
import {comparison,gameDecisions,samplingReport,verification,mainPolicy,mainRules,riskReport} from './main-first.js';
import {diagnosticsPanel,markets,reviewing,reviewTerms,settingsPanel} from './paper-review.js';
import {marketRules,opportunities,opportunityFilters} from './market-opportunities.js';
import {watchPaper} from './paper-live.js';
import {tradeList,performanceReport} from './paper-portfolio.js';

const api='/api/research/workspace/availability';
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
  market_terms_changed:'Market terms changed',dispatch_late:'Dispatch too late',owner_stop:'Owner stopped the study',
  initial:'First qualifying quote',price:'New ask',quantity:'Size changed',probability:'Fair value changed',
  economics:'Economics changed',kalshi:'Kalshi',polymarket_us:'Polymarket US',sportsgameodds:'SportsGameOdds',all:'All sources'};
// Current quote-lane states are independent of the selected run's verifier.
const interruptions=new Set(['paused','held','blocked','stopped','interrupted','stalled','failed','retrying','unavailable']);
const laneNames={kalshi_rest:'Kalshi books',polymarket_us_rest:'Polymarket US books',
  polymarket_us_stream:'Polymarket US stream',sportsgameodds:'SportsGameOdds'};
const title=value=>labels[value]||readable(value).replace(/^sgo /,'SportsGameOdds ').replace(/^./,letter=>letter.toUpperCase());
const signed=value=>value==null?missing:String(value).replace(/^-/, '−');
const units=value=>number(value)?.toLocaleString('en-US',{maximumFractionDigits:6})??missing;
const odds=value=>fairOdds(value)??missing;
const exchangeAsk=value=>number(value)==null?missing:units(number(value)*100)+'¢';
const latency=value=>value==null?missing:units(value)+' ms';
const rate=(confirmed,total)=>total?pct(confirmed/total):'No observations';
const verdict=value=>value==null?'Unknown':value?'Yes':'No';
const clock=new Intl.DateTimeFormat('en-US',{timeZone:timezone(),month:'short',day:'numeric',year:'numeric',
  hour:'numeric',minute:'2-digit',second:'2-digit',timeZoneName:'short'});
const when=value=>value?clock.format(new Date(value)):missing;
const preciseClock=new Intl.DateTimeFormat('en-US',{timeZone:timezone(),month:'short',day:'numeric',year:'numeric',
  hour:'numeric',minute:'2-digit',second:'2-digit',fractionalSecondDigits:3,timeZoneName:'short'});
const preciseTime=value=>value?preciseClock.format(new Date(value)):missing;
const url=params=>'/experiments?'+new URLSearchParams({view:'availability',...params});
const tabs=[['results','Results'],['observations','Observations'],['breakdowns','Breakdowns'],['coverage','Coverage'],['rules','Rules']];
const paperTabs=[['active','Active trades'],['settled','Settled trades'],['performance','Performance'],
  ['observations','Opportunities'],['results','Diagnostics'],['rules','Rules']];
const workspaceTabs=markets=>[['decisions','Decisions'],[markets?'positive':'observations','Checks'],
  ['active','Trades'],['performance','Results'],['results','Diagnostics']];
const reviewerTabs=[['positive','Offers'],['decisions','Decisions'],['active','Trades'],['incidents','Diagnostics'],['settings','Settings'],['performance','Results']];
const sectionsFor=data=>reviewing(data.settings)?reviewerTabs:data.measurements?workspaceTabs(markets(data.settings)):data.paper?paperTabs:tabs;
const localSections=data=>{
  if (data.offers_only) return [];
  const {active,settled}=data.paper.portfolio;
  return [
    markets(data.settings)?[['positive','Opportunities'],['observations','Check history']]:[],
    [['active','Active · '+count(active.count)],['settled','Settled · '+count(settled.count)]],
    [...(reviewing(data.settings)?[['incidents','Incidents']]:[]),['sampling','Discovery'],...diagnostics],
  ];
};
const diagnostics=[['results','Execution'],['breakdowns','Breakdowns'],['coverage','Coverage']];
const conditions={price_available:'Same price or better',sufficient_depth:'Enough for $25 net',edge_survives:'EV ≥3% after fees',timely:'Result saved within 5 seconds'};
const timingNames={receipt_age_ms:'Exchange receipt age at detection',evaluation_ms:'Game evaluation',
  admission_ms:'Evaluation to commit',detection_to_commit_ms:'Detection to commit',queue_ms:'Queue to claim',dispatch_ms:'Commit to exchange request',upstream_ms:'Exchange response',
  exchange_result_ms:'Commit to exchange result',sportsbook_dispatch_ms:'Commit to sportsbook request',
  sportsbook_upstream_ms:'Sportsbook response',sportsbook_after_receipt_ms:'Sportsbook reply to saved result',
  sportsbook_pricing_ms:'Sportsbook pricing',sportsbook_result_ms:'Commit to sportsbook result',result_ms:'Commit to overall result'};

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

function controls(data,navigate,setStatus,beforeCommand,landing) {
  const reviewer=reviewing(data.settings);
  const home=landing?{view:'availability',paper:'1'}:{view:'availability'};
  const header=node('header',undefined,'experiment-header');
  const heading=node('div');
  const run=data.run, active=run&&!run.stopped_at;
  const state=active?'Running':run?'Stopped':'Off';
  const period=run ? ' · Started '+when(run.started_at)+(run.stopped_at?' – '+when(run.stopped_at):'') : ' · Fresh quotes only';
  heading.append(node('strong',state+(reviewer?' · Paper only':markets(data.settings)?' · Markets':data.measurements?' · Main-first':data.paper?' · $25 net win':'')));
  if (data.measurements) {
    heading.append(node('span',(run.id===data.current?.id?' · Run ':' · Historical ')+run.id.slice(0,8),'run-id'),
      node('small',period.slice(3),'experiment-note'));
    header.classList.add('paper-controls');
  } else if (data.runs.length<2 || run?.stopped_at) heading.append(node('span',period,'experiment-note'));
  if (!data.paper&&!landing) heading.append(node('small','Read '+when(data.as_of),'study-read'));
  const bar=node('div',undefined,'workspace-links');
  let uncertain=false,exportFailed=false;
  if (run?.id===data.current?.id) {
    const change=async command=>{
      if (!bar.isConnected) return;
      // A passive read must never re-enable Stop or obscure an unconfirmed command.
      beforeCommand();
      for (const button of bar.querySelectorAll('button')) button.disabled=true;
      setStatus(active?'Stopping the run…':'Starting a new run…');
      try {
        await readJSON(api,{method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({action:command,expected_run:run?.id??null,...(command==='start_reviewer'?{rule_id:data.reviewer.rule_id}:{})})});
        if (bar.isConnected) navigate(home);
      } catch(error) {
        if (bar.isConnected) {
          setStatus('Could not confirm the change. Refresh to check the current run. '+error.message);
          uncertain=true;
          refresh.disabled=false;
        }
      }
    };
    if (active) {
      bar.append(action(reviewer?'Stop Paper Trading':data.paper?'Stop paper experiment':'Stop study',()=>change('stop'),'study-stop'));
      if (!data.measurements) bar.append(action('Review main-first',()=>reviewPaper(null,mainRules)));
    } else if (reviewer||landing) {
      if (data.reviewer?.rules)
        bar.append(action('Review start',()=>reviewPaper(()=>change('start_reviewer'),reviewTerms(data.reviewer),'reviewer'),'control-primary'));
    } else bar.append(action('Review Markets experiment',()=>reviewPaper(()=>change('start_markets'),marketRules,'Markets'),'control-primary'),
      action('Review main-first',()=>reviewPaper(()=>change('start_main'),mainRules)),
      action('Review paper trading · $25 net win',()=>reviewPaper(()=>change('start_paper'))),
      action('Start study',()=>change('start')));
  } else {
    bar.append(link('Current study',url({}),'research-button'));
  }
  const refresh=action('Refresh',()=>{
    if (uncertain) return navigate(home);
    const params=new URLSearchParams(location.search);
    params.delete('through');
    if (!reviewer) params.delete('page');
    params.delete('cut');
    if (data.measurements&&!landing) params.set('run',run.id);
    if (reviewer) rememberStudy(header.closest('.availability-study'),refresh);
    navigate({view:'availability',...Object.fromEntries(params)},reviewer);
  });
  bar.append(refresh);
  if (data.measurements) {
    const stop=bar.querySelector('.study-stop');
    if (stop) {
      stop.setAttribute('aria-label',stop.textContent);
      stop.textContent='Stop';
    }
    const rules=link('Rules',url({run:run.id,panel:'rules'}),'research-button');
    const cut=data.market_opportunities?.cut;
    if (!reviewer) bar.append(rules);
    if (new URLSearchParams(location.search).get('panel')==='rules') rules.setAttribute('aria-current','page');
    if (!data.cut_changed) {
      const zip=link('Full ZIP',api+'?'+new URLSearchParams({run:run.id,snapshot:1,...(cut?{cut}:{})}),'research-button');
      zip.setAttribute('aria-label','Export full run ZIP');
      zip.title=cut?'Unfiltered run at this snapshot':'Unfiltered run at download time';
      zip.onclick=async event=>{
        if (event.altKey||event.metaKey||event.ctrlKey||event.shiftKey) return;
        event.preventDefault();
        if (zip.hasAttribute('aria-busy')) return;
        if (exportFailed&&!uncertain) setStatus();
        exportFailed=false;
        zip.setAttribute('aria-busy','true');
        zip.textContent='Preparing…';
        try {
          const response=await fetch(zip.href);
          if (!response.ok||!response.headers.get('Content-Type')?.startsWith('application/zip')) throw Error();
          const blob=await response.blob();
          if (!bar.isConnected) return;
          const download=document.createElement('a');
          download.href=URL.createObjectURL(blob);
          download.download='predict-paper.zip';
          download.click();
          setTimeout(()=>URL.revokeObjectURL(download.href),60000);
        } catch {
          exportFailed=true;
          if (bar.isConnected&&!uncertain) setStatus('Full ZIP unavailable. Retry or refresh the run if the snapshot changed.');
        } finally {
          zip.textContent='Full ZIP';
          zip.removeAttribute('aria-busy');
        }
      };
      bar.append(zip);
    }
  }
  header.append(heading,bar);
  if (data.runs.length>1) {
    const selector=choose('Study run',data.runs.map(r=>[r.id,(reviewing(r.settings)?'Reviewer · ':markets(r.settings)?'Markets · ':r.settings.paper_policy===mainPolicy?'Main-first · ':r.settings.paper_policy?'Paper · $25 · ':'Study · ')+when(r.started_at)+(r.stopped_at?' · Stopped':' · Running')]),run.id);
    selector.select.onchange=()=>navigate({view:'availability',run:selector.select.value});
    if (reviewer||landing) {
      const history=node('details',undefined,'review-history');
      history.append(node('summary','Run history'),selector.label);
      header.append(history);
    } else header.append(selector.label);
  }
  return header;
}

function headline(data) {
  const panel=node('div',undefined,'study-headline');
  const result=node('div');
  if (!data.total) {
    panel.append(node('strong','No observations'),node('p','Same price or better · $25 net win · Both sources within 5s · No orders or fills','experiment-note'));
    return panel;
  }
  const {combined,exchange_only:earlier}=data.rules;
  const primary=combined||earlier||{confirmed:0,total:0};
  result.append(node('strong',rate(primary.confirmed,primary.total)),
    node('p',count(primary.confirmed)+' confirmed / '+count(primary.total)+(combined||!earlier?' combined checks':' earlier checks')));
  const text=node('div');
  if (combined||!earlier) text.append(node('p','Same price or better · $25 net win · ≥3% after fees · Both sources within 5s'));
  if (earlier) text.append(node('p',combined?
    'Earlier checks · '+count(earlier.confirmed)+' / '+count(earlier.total)+' confirmed with stored sportsbook odds.':
    'Earlier checks used stored sportsbook odds.'));
  text.append(node('p','Includes pending and inconclusive checks. Quotes may share liquidity. No orders or fills.','experiment-note'));
  panel.append(result,text);
  return panel;
}

function results(data,scope) {
  if (!data.run) return [];
  const states=data.states;
  const target={...scope,panel:'observations'};
  if (data.paper&&data.through) target.through=data.through;
  const inspect=link('Inspect observations',url(target),'research-button');
  const attemptLink=(label,paper_outcome)=>link(label,url({...target,paper_outcome}));
  const location=node('div');
  if (data.selected&&!data.paper) {
    location.append(measures([['Selections',data.unique_selections],['Contract sides',data.selections],['Episodes',data.episodes],['Games',data.games],
      ['Outstanding',(states.pending||0)+(states.checking||0)],['Inconclusive',states.inconclusive||0],
      ['Late',states.late||0],['Interrupted',states.interrupted||0],['Stopped',states.stopped||0]]),
      inspect);
  } else if (!data.selected) {
    location.append(node('p',data.total?'No observations match these filters.':
      !data.run.stopped_at?'Waiting for a fresh qualifying quote.':
      'Run stopped before any qualifying quotes.'));
  }
  const sections=data.paper&&data.selected?
    paperResults(data,{block,title,grid,quantity,inspect,attemptLink}):[block('Study population',location)];
  if (!data.selected) return sections;
  const fresh=data.selected_combined;
  if (fresh.total&&!data.paper) {
    const checked=[['Exchange price and size',fresh.exchange],['Fresh sportsbook pairs',fresh.sportsbook],['Overall, including EV',fresh.confirmed]];
    sections.push(block('Combined checks',grid(['Confirmed on time','Count','Total','Share'],
      checked.map(([label,n])=>[label,count(n),count(fresh.total),rate(n,fresh.total)])),
      node('p','Both checks can pass with EV below 3%.','experiment-note'),
      node('p',quantity(fresh.requests,'sportsbook request ID')+' · '+quantity(fresh.known_credits,'known credit')+
        (fresh.unknown_charges?' · '+quantity(fresh.unknown_charges,'unknown charge'):'')+'. Shared requests count once in this selection.','experiment-note')));
  }
  const traffic=Object.entries(data.exchange_traffic||{});
  if (traffic.length) {
    const metrics=[['observations','Observations'],['first',data.measurements?'Decision records':'First full-size picks'],['unique_429','Distinct direct refusals (HTTP 429)'],
      ['http_429','Checks refused directly'],['cooldown','Checks blocked by a pause'],['unknown_origin','Pauses with unknown origin'],
      ['unknown_rate_limit','Rate limit with unknown cause'],['affected_first',data.measurements?'Decision records refused or paused':'First picks refused or paused'],
      ['local_budget','Local budget stops'],['capacity','No scheduling capacity'],...(markets(data.settings)?
        [['verification_deadline','Verification deadline passed'],['verification_stale','Stale exchange evidence at verification'],
         ['execution_deadline','Execution deadline passed'],['execution_stale','Stale execution book']]:
        [['deadline','Deadline passed'],['stale','Stale data']]),
      ['timeout','Request timed out'],['transport_error','Connection failed'],['exchange_unavailable','Exchange unavailable'],
      ['response_capacity','Response too large']];
    sections.push(block('Exchange requests',grid(['Selected observations',...traffic.map(([source])=>title(source))],
      metrics.map(([key,label])=>[label,...traffic.map(([,stats])=>count(stats[key]||0))])),
      node('p','One refusal can pause several checks. Distinct refusals count identifiable exchange requests only.','experiment-note'),
      node('p',data.paper?'Includes verification and simulated execution. Skipped observations do not count as checks.':
        'First picks are reconstructed from the first full-size quote per exchange and exact selection across the run.','experiment-note')));
  }
  if (data.paper) return sections;
  if (fresh.total&&data.breakdowns.verification.exchange_only) sections.push(
    node('p','The remaining results include both rules as recorded. Use the Verification filter in Observations to separate them.','experiment-note'));
  const checks=Object.entries(conditions).map(([key,label])=>{
    const values=data.conditions[key];
    return [label,...['yes','no','unknown'].map(k=>count(values[k]))];
  });
  sections.push(block('What survived',grid(['Condition','Yes','No','Unknown'],checks),
    node('p','Conditions include late checks and can overlap.','experiment-note')));
  const list=values=>Object.entries(values).map(([key,n])=>[title(key),count(n),pct(n/data.selected)]);
  sections.push(block('Outcomes',grid(['One per observation','Count','Share'],list(states))));
  if (Object.keys(data.reasons).length) sections.push(block('Reasons',grid(['Primary reason','Count','Share'],list(data.reasons))));
  if (Object.keys(data.flags).length) sections.push(block('Other evidence',grid(['Signals can overlap','Count','Share'],list(data.flags))));
  return sections;
}

function coverage(data) {
  const status=Object.entries(data.health).map(([key,value])=>[laneNames[key]||title(key),title(value)]);
  const timing=Object.entries(timingNames).filter(([key])=>data.timings[key]).map(([key,label])=>{
    const t=data.timings[key];
    return [label,count(t.n),latency(t.p50),latency(t.p95)];
  });
  const gaps=data.gaps.length?table(['Source','Coverage gap','From','To','Known missed'],data.gaps.map(g=>[
    title(g.venue),title(g.reason),when(g.started_at),g.ended_at?when(g.ended_at):'Ongoing',g.missed?count(g.missed):'Unknown'])):
    node('p','No coverage gaps recorded for this run.');
  return [block('Source status now',grid(['Source','State'],status),
    link('Open collection settings','/admin?section=operations#collection')),
    block('Run coverage',node('p','Last verifier heartbeat · '+when(data.run?.worker_at)+(data.verifier_overdue?' · Overdue':'')),gaps,
      node('p','Full run · Gaps affect only the listed feed. Confirmation rates exclude unseen opportunities.','experiment-note')),
    block('Verification latency',grid(['Interval','Count','Median','p95'],timing),
      node('p','Includes commit time · Dispatch target ≤1s at p95 · Late after 5s · Nearest rank, complete intervals only.','experiment-note'))];
}

function breakdowns(data) {
  if (!data.selected) return [node('p','No observations in this selection.')];
  const dimensions={verification:'Verification rule',venue:'Exchange',sport:'Sport',league:'League',family:'Market',line_role:'Exchange line',
    sportsbook_line_role:'Selected sportsbook line',
    odds:'Posted American odds',ev:'Original after-fee EV',kickoff:'Time to kickoff',latency:'Time to result'};
  if (data.measurements) delete dimensions.line_role;
  if (data.paper) return paperBreakdowns(data,dimensions,{block,title,choose,when});
  const panels=Object.entries(dimensions).map(([key,name])=>block(name,grid(['Group','Confirmed','Total','Rate'],
    Object.entries(data.breakdowns[key]).map(([label,value])=>[title(label),count(value.confirmed),
      count(value.total),rate(value.confirmed,value.total)]))));
  panels.unshift(node('p','Rates use each observation’s recorded rule. Line types are source-specific and require both sportsbook sides to agree. Unknowns count.','experiment-note'));
  return panels;
}

function rules(settings) {
  if (settings.version==='markets-1') return [block('Markets paper trading',
    ...marketRules.map(text=>node('p',text)),details('Saved settings',settings))];
  if (settings.paper_policy===mainPolicy) return [block('Main-first paper trading',
    ...mainRules.map(text=>node('p',text)),details('Saved settings',settings))];
  const paper=settings.paper_policy?[block('Verified paper trading',...paperRules.map(text=>node('p',text)))]:[];
  return [...paper,block('Qualifying quotes',
    node('p','Kalshi and Polymarket US are checked independently throughout pregame. All supported leagues, both directions and full-game moneylines, spreads and totals are included, across main and alternate lines.'),
    node('p','Posted American odds from −500 through +500 qualify at 3.00% after-fee EV or higher. Thin quotes count. SportsGameOdds provides paired sportsbook prices for the exact selection.'),
    node('p','Combined checks round after-fee EV to two percentage decimals at detection and verification. Half rounds up. For example, 2.995% passes at 3.00% and 2.9949% falls short at 2.99%. Earlier checks used the exact unrounded value.'),
    node('p','The smallest legal contract quantity must win at least $25 after fees. EV is expected profit divided by cash committed. The model uses Kalshi direct taker terms and the Polymarket US standard retail fee cap without rebates.')),
    block('Counting and verification',
      node('p','A selection is one game, market, side and exact line. Each exchange contract keeps its own checks. Last and peak EV use the qualifying quote before verification. A below-3% window needs a measured drop and return on the same contract.'),
      node('p','A qualifying episode starts on entry. Changes in price, size, fair probability or economics count separately. Unchanged refreshes do not. Regaining eligibility starts a new episode.'),
      node('p','Combined checks request an exchange book and SportsGameOdds data after saving the observation. Both checks and the overall result must finish within 5 seconds. Only asks at the original price or better count. A partial book can leave size unknown.'),
      node('p','The fresh response must include both sides of the exact game, period, market and line at two or more eligible sportsbooks. Predict removes the margin from each pair, then uses the lowest fair probability for this selection. Unchanged odds can pass. Missing sides stay unverified.'),
      node('p','A confirmed exchange and confirmed sportsbook prices can still produce an overall EV below 3%. Earlier checks used stored odds and keep their original outcomes. One request can serve several observations already saved when it began.'),
      node('p','The study runs until Stop. Starting again creates a separate run. Existing source pauses and collection controls still apply.'),
      details('Saved settings',settings))];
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

function belowWindow(start,end,format) {
  return `Below 3% from ${format(start)} to ${format(end)}`;
}

function requestExplanation(row,phase) {
  const execution=phase==='execution';
  const cause=row[phase+'_cause'];
  const requests=row[phase+'_requests'];
  const reason=execution?row.paper_reason:row.exchange_reason||row.reason;
  const endpoints={book:'order book',events:'event listing',markets:'market listing',milestones:'milestones',
    series:'series',fees:'fee changes'};
  const stage=endpoints[execution?row.execution_stage:row.stage];
  const notes=[];
  if (cause) notes.push(node('strong',(execution?'Simulated execution':'Exchange verification')+' · '+title(cause)));
  if (cause==='unknown_rate_limit') {
    notes.push(node('p','This earlier result used one label for exchange refusals and local waits. Request evidence is missing.','experiment-note'));
  }
  if (stage) {
    const what=cause==='cooldown'?`Predict did not send the ${stage} request.`:
      cause==='http_429'?`${title(row.venue)} refused the ${stage} request.`:
      `Last exchange step · ${stage}`;
    notes.push(node('p',what));
  }
  for (const request of requests||[]) {
    notes.push(pairs({'Request':endpoints[request.endpoint]||missing,'Sent':when(request.requested_at),
      'Response':request.status?'HTTP '+request.status:missing,'Received':when(request.received_at),
      ...(request.retry_after!=null?{'Retry-After':request.retry_after}:{})}));
  }
  const budget=name=>row[phase+'_budget_'+name];
  if (budget('limits')) {
    notes.push(block('Hourly budget at dispatch',pairs({
      'Blocked by':budget('limits').map(title).join(' · '),
      'Requests left':count(budget('requests_left')),'Requests protected':count(budget('protected_requests')),
      'Bytes left before reservations':count(budget('bytes_left')),'Bytes reserved':count(budget('reserved_bytes')),
      'Bytes protected':count(budget('protected_bytes')),'Bytes required':count(budget('request_bytes')),
      'Checked':when(budget('checked_at')),'Window resets':when(budget('reset_at')),
    })));
  } else if (reason==='provider_budget') notes.push(node('p','The binding allowance was not recorded.'));
  const origin=name=>row[(execution?'execution_':'')+'cooldown_'+name];
  if (origin('until')) {
    const consumers={dashboard:'Dashboard',checkpoint:'Experiment checkpoint',availability:'Availability study',paper_execution:'Simulated execution'};
    const source=consumers[origin('consumer')]||missing;
    const endpoint=endpoints[origin('endpoint')]||missing;
    const retry=String(origin('retry_after')??'').slice(0,80);
    notes.push(block('What started the cooldown',pairs({
      'Request':source+' · '+endpoint,'Receipt':origin('receipt_id')||missing,
      'Response':origin('status')?'HTTP '+origin('status'):missing,
      'Sent':when(origin('requested_at')),'Received':when(origin('received_at')),
      'Exchange wait (Retry-After)':/^\d+$/.test(retry)?retry+' s':retry||missing,
      'Minimum local wait':origin('backoff_seconds')==null?missing:origin('backoff_seconds')+' s',
      'Cooldown until':when(origin('until')),
    })));
  } else if (cause==='cooldown') notes.push(node('p','The request that started the pause is unknown.'));
  return notes;
}

function checkText(status,reason,timely,change) {
  const parts=[status,reason,timely===false?'late':null,change].filter(Boolean);
  return [...new Set(parts.map(title))].join(' · ')||'Unverified';
}

function checks(row) {
  return {
    Exchange:checkText(row.exchange_disposition,row.exchange_reason,row.exchange_timely),
    ...(row.main_classification?{
      'Exchange receipt age at detection':latency(row.receipt_age_ms),
      'Detection to commit':latency(row.detection_to_commit_ms),
      'Sportsbook response':latency(row.sportsbook_upstream_ms),
      'Reply to saved result':latency(row.sportsbook_after_receipt_ms),
    }:{}),
    Sportsbooks:checkText(row.sportsbook_status,row.sportsbook_reason,row.sportsbook_timely,row.sportsbook_price_change),
  };
}

function sportsbookPrices(saved) {
  const original=saved.original.reference;
  const checked=saved.result?.sportsbook?.reference||saved.result?.reference;
  const prices=r=>r?.required_input_prices||r?.prices||[];
  const rows=new Map();
  for (const [column,reference] of [[1,original],[2,checked]]) {
    for (const price of prices(reference)) {
      const key=JSON.stringify([price.venue,price.side,number(price.line)]);
      const name=stack(venue(price.venue),selection(price));
      if (!rows.has(key)) rows.set(key,[name,missing,missing]);
      const odds=price.price_american;
      const label=Number(odds)>0?'+'+Number(odds):signed(odds);
      rows.get(key)[column]=stack(label,when(price.source_at));
    }
  }
  if (!rows.size) return [];
  return [block('Sportsbook inputs',node('p','American odds and source update times. A fresh response can repeat an older price. Only complete eligible pairs contribute to EV.','experiment-note'),
    grid(['Book and side','Original','Recheck'],[...rows.values()]))];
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
  const combined=row.verification==='combined';
  dialog.append(heading,node('h3',row.game),node('p',[title(row.venue),title(row.family),selection(row)].join(' · ')),
    node('strong',(row.paper_status?'Verification · ':'Overall · ')+evidenceLabels.map(key=>
      key==='edge_below_threshold'&&!row.paper_rules?'EV below 3%':title(key==='sportsbook_late'&&row.sportsbook_delay||key)).join(' · ')),
    combined?pairs(checks(row)):node('p','Earlier check · Exchange + stored odds. Sportsbook prices were not independently rechecked.'),
    ...paperFacts(row,{block,title,when,latency}),
    ...(row.main_decision?[comparison(row.main_decision,{title,when},{[row.id]:row.sportsbook_delay})]:[]),
    ...requestExplanation(row,'verification'),
    ...requestExplanation(row,'execution'),
    pairs(Object.fromEntries(Object.entries(conditions).map(([key,label])=>[row.main_classification?({sufficient_depth:row.paper_rules?'Full risk model supported':'Full $10 model supported',edge_survives:'EV meets trigger'}[key]||label):label,verdict(row[key])]))),
    terms(row),node('p','Rechecked exchange prices at original fair odds '+odds(row.original_fair_probability)+' · '+evPercent(row.original_fair_ev,row.original_fair_ev_pct)+' EV'),
    node('p',combined?'The saved threshold uses EV rounded to two percentage decimals, with halves rounded up.':'This earlier check applied the 3% threshold before rounding.','experiment-note'),
    node('p','Original required size is modeled at the posted ask. Rechecked size uses observed eligible levels. Monetary amounts are rounded for display.','experiment-note'),
    block('Timing',pairs(Object.fromEntries(Object.entries(timingNames).filter(([key])=>combined||row[key]!=null)
      .map(([key,label])=>[label,latency(row[key])])))));
  if (row.main_classification) heading.after(verification(row,{title,when}));
  if (row.paper_rules) heading.after(node('p','Rule '+row.rule_id+' · '+money(row.paper_rules.risk_cents/100)+' all-in risk · '+
    pct(row.paper_rules.minimum_ev_bps/10000)+' minimum EV'));
  if (combined) dialog.append(block('SportsGameOdds request',pairs({
    'Event':row.sportsbook_event_id,'Requested':when(row.sportsbook_requested_at),'Received':when(row.sportsbook_received_at),
    ...(row.sportsbook_http_status?{'Response':'HTTP '+row.sportsbook_http_status}:{}),
    ...(row.sportsbook_retry_at?{'Blocked until':when(row.sportsbook_retry_at)}:{}),
    'Saved':when(row.sportsbook_persisted_at),'Request ID':row.sportsbook_request_id,'Credits for this request':count(row.sportsbook_credits),
  }),node('p','Several observations may share one request ID. Count its credits once.','experiment-note')));
  dialog.append(evidence);
  if (row.below_threshold_at) evidence.before(node('p',belowWindow(row.below_threshold_at,row.detected_at,when)));
  dialog.onclose=()=>{
    dialog.remove();
    // Native close restores focus before this event. Don't steal it back if
    // the owner has already moved to the next observation.
    if (document.activeElement===document.body) {
      const target=button.isConnected?button:
        document.querySelector('[data-trade="'+row.id+'"] button')||
        document.querySelector('.paper-portfolio [aria-current=page]');
      target?.focus();
    }
  };
  document.body.append(dialog);
  dialog.showModal();
  try {
    const saved=await readJSON(api+'/'+row.id);
    const paperChanged=saved.paper&&(saved.paper.status!==row.paper_status||
      (saved.paper.grade?.state??(saved.paper.status==='filled'?'pending':null))!==(row.source_grade_state??row.grade_state)||
      (saved.paper.grade?.outcome_id??null)!==row.grade_outcome_id||
      (saved.paper.grade?.result_head_id??null)!==row.grade_result_head_id);
    const changed=paperChanged||saved.disposition!==row.disposition||combined&&(
      (saved.result?.exchange?.persisted_at??null)!==row.exchange_persisted_at||
      (saved.result?.sportsbook?.persisted_at??null)!==row.sportsbook_persisted_at);
    if (changed) {
      evidence.replaceChildren(node('p','The result changed after this report was read. Close and refresh to update the comparison.'));
      return;
    }
    const prior=saved.paper?.previous_final;
    if (saved.grade_history?.length) evidence.before(block('Grade history',
      node('p','One purchase · Only the current binding contributes to results.','experiment-note'),
      table(['Version','Recorded','State','P&L'],saved.grade_history.map(({id,recorded_at,grade})=>
        [id,when(recorded_at),title(grade.state),money(grade.pnl_usd)]))));
    else if (row.main_classification&&row.grade_state) evidence.before(node('p','No saved grade versions. Current result and any previous final score are shown.','experiment-note'));
    evidence.replaceChildren(...(prior?[block('Previous final score',pairs({
      'Score · away / home':prior.away_score+' / '+prior.home_score,'Observed':when(prior.observed_at),
      'Previous result':prior.outcome_id}))]:[]),
      ...(combined?sportsbookPrices(saved):[]),node('h3','Frozen evidence'),
      pairs({'Observation revision':saved.revision,'Episode':saved.episode,'Change':title(saved.change_reason),
        [row.main_classification?'Policy line':'Exchange line']:title(row.line_role||'unknown'),'Selected sportsbook line':title(row.sportsbook_line_role||'unknown'),
        'Exchange market':row.market_id,'Outcome':row.outcome_id,'Direction':row.native_side}),
      details('Original and rechecked sportsbook prices',{original:saved.original.reference,checked:saved.result?.sportsbook?.reference||saved.result?.reference}),
      details('Exchange levels, fees and modeled allocations',{original:saved.original.row.liquidity,
        checked:saved.result?.liquidity||saved.result?.exchange?.liquidity,
        levels:(saved.result?.book||saved.result?.exchange?.book)?.levels}),details('Complete observation and verification',saved));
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
  const state=choose(data.paper?'Verification outcome':'Outcome',[['','All outcomes'],...data.dispositions.map(k=>[k,title(k)])],params.disposition);
  const rule=choose('Verification',[['','All rules'],['combined',title('combined')],['exchange_only',title('exchange_only')]],params.verification);
  const execution=choose('Paper outcome',[['','All paper outcomes'],...data.paper_statuses.map(k=>[k,title(k)])],params.paper_status);
  const outcome=choose('Diagnostic result',[['','All results'],...(data.paper_outcomes||[]).map(k=>[k,title(k)])],params.paper_outcome);
  const apply=node('button','Apply','control-primary');
  const reset={run:data.run.id,panel:'observations'};
  if (data.paper&&params.through) reset.through=params.through;
  form.append(field,source.label,state.label,...(data.paper?[execution.label,outcome.label]:[rule.label]),apply,link('Reset',url(reset)));
  form.onsubmit=event=>{
    event.preventDefault();
    const target={view:'availability',...reset};
    if (search.value.trim()) target.search=search.value.trim();
    if (source.select.value) target.venue=source.select.value;
    if (state.select.value) target.disposition=state.select.value;
    if (!data.paper&&rule.select.value) target.verification=rule.select.value;
    if (data.paper&&execution.select.value) target.paper_status=execution.select.value;
    if (data.paper&&outcome.select.value) target.paper_outcome=outcome.select.value;
    navigate(target);
  };
  return form;
}

const shortClock=new Intl.DateTimeFormat('en-US',{timeZone:timezone(),month:'short',day:'numeric',
  hour:'numeric',minute:'2-digit',second:'2-digit'});
const moment=value=>shortClock.format(new Date(value));
const quantity=(n,single,plural=single+'s')=>count(n)+' '+(n===1?single:plural);
const pickName=row=>selection(row)+(row.family==='moneyline'?' ML':'');
const sideLabel=side=>['yes','no'].includes(side)?side.toUpperCase():side;
const origin=row=>[title(row.venue),sideLabel(row.native_side)].filter(Boolean).join(' · ');
const evText=(value,rounded)=>(number(value)>0?'+':'')+evPercent(value,rounded);

function changeText(row) {
  const reason=row.change_reason||'';
  if (reason.startsWith('reentry:')) return 'Qualified again';
  const fields={quantity:['best_level_quantity','Size',units],price:['posted_odds','Odds',signed],
    probability:['fair_probability','Fair odds',odds],economics:['modeled_net_ev','EV',evText]};
  return reason.split('+').map(key=>{
    if (!fields[key]) return title(key);
    const [field,label,format]=fields[key];
    const prior=row.previous?.[field], current=row['original_'+field];
    const before=format(prior,row.previous?.[field+'_pct']), after=format(current,row['original_'+field+'_pct']);
    if (prior==null||current==null||before===after) return title(key);
    return label+' '+before+' → '+after;
  }).join(' · ');
}

function historyRow(row) {
  const item=node('li',undefined,'study-check');
  const time=stack(moment(row.committed_at),origin(row));
  const change=stack(changeText(row),signed(row.original_posted_odds)+' posted · '+units(row.original_best_level_quantity)+' contracts');
  if (row.below_threshold_at) change.append(node('small','Returned after drop at '+moment(row.below_threshold_at)));
  else if (row.change_reason==='reentry:outside_rule') change.append(node('small','Earlier exit time unavailable'));
  const result=row.disposition==='inconclusive'&&row.reason&&row.verification!=='combined'?title(row.reason):title(row.disposition);
  const ev=stack(evText(row.original_modeled_net_ev,row.original_modeled_net_ev_pct)+' → '+
    evText(row.checked_modeled_net_ev,row.checked_modeled_net_ev_pct),result);
  if (row.verification==='combined') {
    for (const [source,value] of Object.entries(checks(row))) ev.append(node('small',source+' · '+value));
  } else ev.append(node('small',title(row.verification)));
  if (row.verification_cause) ev.append(node('small','Exchange · '+title(row.verification_cause)));
  if (row.paper_status) ev.append(node('strong','Paper · '+paperLabel(row,title)));
  if (row.execution_cause) ev.append(node('small','Execution · '+title(row.execution_cause)));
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
    stack('Qualifying EV',group.low===group.high?evText(group.high,group.high_pct):evText(group.low,group.low_pct)+' to '+evText(group.high,group.high_pct)),
    stack('First peak · '+title(group.high_venue),moment(group.high_at)),
    stack('Confirmed as recorded',counts.join(' · ')));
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
  panel.append(node('p','Newest first · Original EV → rechecked EV · '+timezone(),'experiment-note'),eventsList,more);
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
  const {combined,exchange_only:earlier}=group.rules;
  const primary=combined||earlier;
  const fraction=checks=>count(checks.confirmed)+' / '+count(checks.count);
  const decisions=group.count-(group.paper?.skipped||0)-(group.paper?.missing||0)-(group.paper?.contender||0);
  summary.append(heading,
    group.paper?metric('Simulated fills',count(group.paper.filled||0)+' / '+count(decisions),
      count(group.confirmed)+' combined passes'):metric(combined?'Combined confirmed':'Earlier confirmed',fraction(primary),
      combined&&earlier?'Earlier '+fraction(earlier):rate(primary.confirmed,primary.count)),
    metric('Last EV',evText(group.last_ev,group.last_ev_pct),signed(group.last_odds)+' posted'),
    metric('Peak EV',evText(group.high,group.high_pct),moment(group.high_at)),
    metric('Last seen',moment(group.last_at),quantity(group.count,'observation')));
  entry.dataset.selection=group.key;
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
  children.push(node('p',count(data.confirmed_selections)+' confirmed at least once · '+timezone()+(data.measurements?' · One purchase per game':data.paper?' · First attempt per exchange for fills':data.rules.exchange_only?' · Earlier checks used stored odds':''),'experiment-note'),
    list,
    node('p','CSV · All matches through #'+data.through+'. Pending outcomes can change before export.','experiment-note'));
  return children;
}

// Save identifiers, not an old DOM tree or command handlers. Re-read on Back.
const recordSelector='[data-game],[data-trade],[data-interval],[data-selection]';
function recordId(element) {
  const data=element.closest(recordSelector)?.dataset;
  return data?.game||data?.trade||data?.interval||data?.selection;
}

function rememberStudy(pane,target) {
  const opened=Array.from(pane.querySelectorAll('details[open]'),item=>({
    id:recordId(item),summary:item.matches(recordSelector)?null:item.querySelector('summary')?.textContent,
  }));
  const state={opened,scroll:scrollY,id:recordId(target),focus:target.textContent,
    games:pane.querySelector('.game-tools select')?.value,
    breakdown:pane.querySelector('[aria-label="Breakdown"]')?.value};
  history.replaceState({...history.state,study:state},'');
}

function restoreStudy(pane,state,signal) {
  if (!state) return;
  for (const [selector,value] of [['.game-tools select',state.games],['[aria-label="Breakdown"]',state.breakdown]]) {
    const select=pane.querySelector(selector);
    if (select&&value&&Array.from(select.options).some(o=>o.value===value)) {
      select.value=value;
      select.onchange();
    }
  }
  const find=id=>id?Array.from(pane.querySelectorAll(recordSelector)).find(row=>recordId(row)===id):pane;
  for (const {id,summary} of state.opened) {
    const owner=find(id);
    const item=summary?Array.from(owner?.querySelectorAll('details')||[]).find(d=>d.querySelector('summary')?.textContent===summary):owner;
    if (item?.matches('details')) {
      item.open=true;
      item.ontoggle?.();
    }
  }
  requestAnimationFrame(()=>{
    if (signal.aborted||!pane.isConnected) return;
    const owner=find(state.id);
    const focus=Array.from(owner?.querySelectorAll('a,summary,button')||[]).find(el=>el.textContent===state.focus);
    (focus||owner?.querySelector('summary')||pane.querySelector('[aria-current]'))?.focus({preventScroll:true});
    if (state.scroll==null) owner?.scrollIntoView();
    else window.scrollTo({top:state.scroll,behavior:'instant'});
  });
}

function studyNavigation(pane,navigate,signal) {
  pane.addEventListener('click',event=>{
    const anchor=event.target.closest('a');
    if (!anchor||event.defaultPrevented||event.button||event.altKey||event.metaKey||event.ctrlKey||event.shiftKey) return;
    const target=new URL(anchor.href);
    if (target.origin!==location.origin||target.pathname!=='/experiments'||target.searchParams.get('view')!=='availability') return;
    event.preventDefault();
    rememberStudy(pane,anchor);
    navigate(Object.fromEntries(target.searchParams));
  },{signal});
}

export async function showAvailability(root,query,{heading,signal,navigationSignal,navigate,setStatus}) {
  const params={};
  const requested=query.get('panel');
  for (const key of ['run','venue','search','disposition','verification','paper_status','paper_outcome','page','through','cohort','band']) {
    if (query.get(key)) params[key]=query.get(key);
  }
  if (!['positive','observations','active','settled'].includes(requested)) delete params.page;
  const sort=['newest','ev','stake','kickoff'].includes(query.get('sort'))?query.get('sort'):null;
  if (requested==='positive') {
    for (const key of Object.keys(params)) if (!['run','search','venue','page'].includes(key)) delete params[key];
  }
  const request=new URLSearchParams(params);
  const opportunityKeys=['outcome','cut','gap','game',...opportunityFilters];
  const selectIntervals=run=>{
    if (run) request.set('run',run);
    request.set('opportunities','1');
    request.set('compact','1');
    for (const key of opportunityKeys) if (query.get(key)) request.set(key,query.get(key));
  };
  if (requested==='positive'||(!requested&&query.has('paper')&&params.run&&request.size===1)) {
    if (params.run||query.has('paper')) selectIntervals(params.run);
  } else if (sort) request.set('sort',sort);
  if (!requested&&query.has('paper')&&!request.size) request.set('compact','1');
  let data=await readJSON(api+'?'+request,{signal});
  if (signal.aborted) return;
  if (params.run&&params.run!==data.run?.id) throw Error('The selected study changed.');
  const landing=query.has('paper')&&!reviewing(data.settings)&&!query.has('run');
  const sections=sectionsFor(data);
  const diagnostic=data.paper&&diagnostics.some(([key])=>key===requested);
  const local=data.measurements&&(requested==='rules'||localSections(data).some(items=>items.some(([key])=>key===requested)));
  const panel=landing?'landing':local||diagnostic||sections.some(([key])=>key===requested)?requested:sections[0][0];
  if (panel==='positive'&&!params.run&&!request.has('opportunities')&&(Object.keys(params).length||opportunityKeys.some(key=>query.has(key)))) {
    // Resolve unqualified bookmarks once, then bind interval filters to that run.
    selectIntervals(data.run.id);
    data=await readJSON(api+'?'+request,{signal});
  } else if (['decisions','sampling'].includes(panel)&&Object.keys(params).some(key=>key!=='run')) {
    // Windows are whole-run aggregates. Never mix them with a truncated comparison.
    data=await readJSON(api+'?'+new URLSearchParams({run:data.run.id}),{signal});
    for (const key of Object.keys(params)) delete params[key];
  }
  if (signal.aborted) return;
  setStatus();
  if (data.run) params.run=data.run.id;
  if (data.measurements&&!landing&&!query.has('run')) {
    const target=new URL(location.href);
    target.searchParams.set('view','availability');
    target.searchParams.set('run',params.run);
    history.replaceState(history.state,'',target);
  }
  delete params.page;
  const passive=new AbortController();
  let chart;
  navigationSignal.addEventListener('abort',()=>chart?.abort(),{once:true});
  const paint=report=>{
    const next=new AbortController();
    const pane=availabilityPane(report,{...params},panel,sort,navigate,setStatus,next.signal,()=>passive.abort());
    if (report.measurements) studyNavigation(pane,navigate,next.signal);
    chart?.abort();
    chart=next;
    return pane;
  };
  const pane=paint(data);
  heading.textContent=landing||reviewing(data.settings)?'Paper Trading':markets(data.settings)?'Markets paper trading':data.measurements?'Main-first paper trading':data.paper?'Verified paper trading':'Availability · 3% net EV';
  root.replaceChildren(pane);
  if (landing||reviewing(data.settings)) document.title='Paper Trading · Predict';
  if (data.measurements) {
    const game=query.get('focus_game');
    restoreStudy(pane,history.state?.study||(game&&panel==='decisions'?{
      games:'all',opened:[{id:game}],id:game,
    }:null),navigationSignal);
  }
  if (data.paper&&!params.through&&['active','settled','performance'].includes(panel)) {
    request.set('run',data.run.id);
    watchPaper({root,initial:data,endpoint:api+'?'+request,signal:AbortSignal.any([navigationSignal,passive.signal]),paint,setStatus,when});
  }
}

function availabilityPane(data,params,active,sort,navigate,setStatus,navigationSignal,beforeCommand) {
  if (active==='landing') {
    const pane=node('section',undefined,'availability-study decision-run review-workspace');
    const busy=data.run&&!data.run.stopped_at;
    const read=node('p','Read '+when(data.as_of)+' · Paper simulation only.','experiment-note');
    const links=node('div',undefined,'workspace-links');
    links.append(link('Open previous studies',url({}),'research-button'),link('Earlier campaigns','/experiments?view=results','research-button'));
    const status=block('Reviewer off',node('p',!data.reviewer?.rules?'Reviewer settings unavailable. Check the database upgrade before starting.':busy?
      'Another study is running. Its controls and records are unchanged. Stop it before starting the reviewer.':
      'No reviewer history here. Review your settings before starting. Starting can use sportsbook credits.'),
      links);
    const settings=node('details');
    settings.open=new URLSearchParams(location.search).get('panel')==='settings';
    settings.append(node('summary','Trigger settings'),settingsPanel(data,{api,block,navigate,when,choose}));
    pane.append(controls(data,navigate,setStatus,beforeCommand,true),read,status,settings);
    return pane;
  }
  const reviewer=reviewing(data.settings);
  const pinned=params.through;
  if (!data.paper) delete params.through;
  const sections=sectionsFor(data);
  const diagnostic=data.paper&&diagnostics.some(([key])=>key===active);
  const sub=data.measurements?localSections(data).find(group=>group.some(([key])=>active===key)):null;
  const selected=diagnostic||active==='sampling'?(reviewer?'incidents':'results'):sub?.[0][0]||active;
  const nav=node('nav',undefined,'experiment-nav');
  nav.setAttribute('aria-label',data.paper?'Paper portfolio':'Availability study');
  for (const [key,label] of sections) {
    const target=key==='decisions'||key==='positive'||active==='positive'?{run:data.run.id,panel:key}:{...params,panel:key};
    if (key==='positive'&&data.market_opportunities&&!data.cut_changed) target.cut=data.market_opportunities.cut;
    if (sort&&active!=='positive'&&['active','settled'].includes(key)) target.sort=sort;
    const tab=link(label,url(target));
    if (key===selected) tab.setAttribute('aria-current','page');
    nav.append(tab);
  }
  const body=node('div',undefined,'experiment-content experiment-analytics');
  const warnings=[];
  if (data.verifier_overdue) warnings.push('Verifier overdue');
  if (data.gaps.some(g=>!g.ended_at)||(data.run?.pressure&&!data.run.stopped_at)||data.market_opportunities?.frontier.gap)
    warnings.push('Coverage interrupted');
  if (data.measurements&&!data.run.stopped_at) {
    for (const [key,value] of Object.entries(data.health)) {
      if (interruptions.has(value)) warnings.push((laneNames[key]||title(key))+' '+value);
    }
    if (data.market_opportunities?.frontier.pending) warnings.push('Markets updates pending');
  }
  if (warnings.length) {
    body.append(link(warnings.join(' · ')+' · view coverage',
      url({...params,panel:'coverage'}),'study-warning'));
  }
  if (pinned) body.append(node('p','Showing observations through #'+pinned+'. Grades can change. Refresh for the latest quotes.'));
  if (active!=='positive'&&data.run&&(params.search||params.venue||params.disposition||params.verification||params.cohort||params.paper_status||params.paper_outcome)) {
    const subset=node('p',data.paper?'Filtered results · '+quantity(data.selected,'observation')+' · '+
      quantity(data.paper.results.overall.attempts,data.measurements?'decision':'first attempt')+' · '+quantity(data.paper.results.overall.filled,'simulated fill')+'. ':
      'Filtered results · '+data.selected_confirmed+' confirmed / '+data.selected+' matching observations · '+
      (params.verification?title(params.verification):'All rules as recorded')+'. ');
    if (params.cohort) subset.append(node('span','Comparable trades · '+title(params.band)+'. '));
    if (params.paper_outcome) subset.append(node('span',title(params.paper_outcome)+'. '));
    subset.append(link('Clear filters',url({run:data.run.id,panel:active,...(params.through?{through:params.through}:{})})));
    body.append(subset);
  }
  if (!data.paper&&active==='results') body.append(headline(data));
  if (data.measurements&&active!=='decisions') {
    const stamp=node('small','Read ','experiment-note');
    const time=node('span',when(data.as_of));
    time.dataset.paperRead='';
    stamp.append(time);
    if (active==='positive') stamp.append(' · Snapshot '+(data.market_opportunities?.cut?.slice(0,8)||missing));
    body.append(stamp);
  }
  if ((diagnostic||sub)&&!(reviewer&&active==='positive')) {
    const links=node('nav',undefined,'workspace-sections');
    links.setAttribute('aria-label',['results','incidents'].includes(selected)?'Diagnostics':selected==='active'?'Trades':'Checks');
    for (const [key,label] of sub||diagnostics) {
      const options=key==='positive'||key==='sampling'||active==='positive'?{run:data.run.id}:{...params};
      if (sort&&['active','settled'].includes(key)) options.sort=sort;
      const tab=link(label,url({...options,panel:key}));
      if (key===active) tab.setAttribute('aria-current','page');
      links.append(tab);
    }
    body.append(links);
    if (active==='results') body.append(paperHeadline(data.paper,quantity,pinned,!!data.measurements));
  }
  switch (active) {
    case 'settings': body.append(settingsPanel(data,{api,block,navigate,when,choose})); break;
    case 'incidents': body.append(diagnosticsPanel(data,{block,title,url,when:preciseTime})); break;
    case 'sampling': body.append(...samplingReport(data,{block,when})); break;
    case 'positive': body.append(...opportunities(data,{api,url,block,when:reviewer?preciseTime:when,title,choose,measures,navigate,terms,inspect})); break;
    case 'decisions': body.append(...gameDecisions(data,{api,url,block,when,title,choose,inspect,signal:navigationSignal})); break;
    case 'active':
    case 'settled':
      body.append(...tradeList(data,active,params,sort,{api,url,navigate,inspect,choose,when,title}));
      break;
    case 'performance':
      body.append(...performanceReport(data,navigationSignal,{url,title,choose},params));
      if (data.measurements) body.append(...riskReport(data,{block,when,title}));
      break;
    case 'results': body.append(...results(data,params)); break;
    case 'observations': body.append(...observations(data,params,navigate,navigationSignal)); break;
    case 'breakdowns': body.append(...breakdowns(data)); break;
    case 'coverage': body.append(...coverage(data)); break;
    case 'rules': body.append(...(reviewer?[settingsPanel(data,{api,block,navigate,when,choose})]:rules(data.settings))); break;
  }
  const layout=node('div',undefined,'experiment-study');
  layout.append(nav,body);
  const pane=node('section',undefined,'availability-study');
  pane.append(controls(data,navigate,setStatus,beforeCommand));
  if (data.paper) {
    pane.classList.add('paper-portfolio');
    if (data.measurements) pane.classList.add('decision-run');
    if (reviewer) pane.classList.add('review-workspace');
    if (pinned||['active','settled','performance'].includes(active)) pane.dataset.paperRestore='';
    const note=node('p','Paper simulation · No real orders · Read ','experiment-note');
    const read=node('span',when(data.as_of));
    read.dataset.paperRead='';
    note.append(read);
    if (data.measurements) note.append(data.market_opportunities?' · Full ZIP uses this run snapshot, ignoring filters.':' · Full ZIP includes all records at download time.');
    if (data.measurements) note.append(' · ',link('Earlier campaigns','/experiments?view=results'));
    pane.append(layout,note);
  } else {
    pane.append(layout,node('p','Pregame · −500 to +500 posted · Kalshi and Polymarket US vs SportsGameOdds','experiment-note'));
  }
  return pane;
}
