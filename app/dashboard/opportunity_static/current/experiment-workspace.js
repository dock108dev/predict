import {paperExecution} from './novig-paper-result.js';
import {byId,link,makeRowClickable,node,pairs,pct,readJSON,time,usd} from './workspace-ui.js';
import {firstDecisions,resultCollection} from './experiment-depth.js';
import {fairOdds,number,odds,selection,venue} from './workspace-format.js';
import {t10TrailHref} from './paper-t10-link.js';
import {priceMath} from './price-math.js';
import {rational} from './comparison-board.js';
import {showAnalysis,showComparison,showResults} from './experiment-analysis.js';
import {convertToLive,showNovigWeek} from './novig-experiment.js';
import {priceAudit} from './novig-price-audit.js';
import {tradePrice} from './research-run.js';
import {showAvailability} from './availability.js';

const endpoint='/api/research/workspace';
const root=byId('experiment-view');
const status=byId('experiments-status');
const heading=byId('experiment-heading');
const create=byId('create-experiment');
const weekLink=byId('novig-week-link');
const studyLink=link('Availability study','/experiments?view=availability','research-button');
create.before(studyLink);
const tradeReadTimeout=6500;
const easternClock=new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',month:'short',
  day:'numeric',hour:'numeric',minute:'2-digit',timeZoneName:'short'});
const easternDay=new Intl.DateTimeFormat('en-CA',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'});
const paperTradeFields=['campaign','page','search','league','venue','family','trade','sort'];
const outcomeNames={win:'Won',loss:'Lost',pending:'Awaiting result',unresolved:'Result unverified',
  conflicting:'Conflicting result',cancelled:'Game cancelled',push:'Push',void:'Void'};
let requestVersion=0, stopLanding=null;

function url(values={}) {
  const query=new URLSearchParams(values);
  return '/experiments'+(query.size ? '?'+query : '');
}

function setStatus(message='') {
  status.textContent=message;
  status.hidden=!message;
}

function showReadRetry(label) {
  const retry=node('button',label);
  retry.type='button';
  retry.onclick=()=>render();
  root.replaceChildren(retry);
}

const views = [['results','Results'], ['analysis','Analysis'], ['ledger','Ledger'],
  ['games','Games'], ['compare','Compare'], ['configuration','Configuration'],
  ['convert-to-live','Convert to live']];

function campaignNav(campaign, campaigns, active) {
  const header = node('header', undefined, 'experiment-header');
  const identity = node('div');
  identity.append(node('h2', campaign.name));
  if (campaign.configuration?.variant) {
    identity.append(link('Paper week status',url({view:'novig-week',
      campaign:campaign.configuration.parent_experiment_id || campaign.id})));
    if (campaign.active === false) identity.append(' · Ended');
  } else {
    const dates = campaign.start_date && campaign.end_date ? campaign.start_date + ' to ' + campaign.end_date + ' ET' : '';
    const state = campaign.active === false ? 'Ended' : 'Paper experiment';
    if (dates || campaign.active === false) identity.append(node('p',[dates,state].filter(Boolean).join(' · ')));
  }
  header.append(identity);
  if (campaigns.length > 1) {
    const select = campaignSelect(campaigns, campaign.id);
    select.setAttribute('aria-label', 'Switch experiment');
    select.className = 'campaign-switch';
    const prompt = new Option('Switch experiment', '', true, true);
    prompt.disabled = true;
    select.prepend(prompt);
    select.value = '';
    select.onchange = () => navigate({campaign:select.value, ...(active === 'results' ? {} : {view:active})});
    header.append(select);
  }
  const nav = node('nav', undefined, 'experiment-nav');
  nav.setAttribute('aria-label', 'Experiment');
  for (const [view, label] of views) {
    const tab = link(label, url({campaign:campaign.id, ...(view === 'results' ? {} : {view})}));
    if (view === active) tab.setAttribute('aria-current', 'page');
    nav.append(tab);
  }
  return [header, nav];
}

function campaignSelect(campaigns, selected) {
  const select = node('select');
  for (const choice of campaigns) {
    const option = node('option', choice.name + (choice.active === false ? ' · Ended' : ''));
    option.value = choice.id;
    select.append(option);
  }
  select.value = selected;
  return select;
}

function openStudy(campaign, campaigns, view) {
  const [header, nav] = campaignNav(campaign, campaigns, view);
  const layout = node('div', undefined, 'experiment-study');
  const content = node('div', undefined, 'experiment-content');
  layout.append(nav, content);
  root.replaceChildren(header, layout);
  return content;
}

function emptyCampaign() {
  root.replaceChildren(node('h2','No experiments yet'));
}

function unavailableCampaign(archived=false) {
  stopLanding?.();
  stopLanding=null;
  weekLink.hidden=true;
  setStatus();
  root.replaceChildren(node('h2',archived ? 'This experiment was archived.' : 'This experiment is unavailable.'),
    link('Back to Experiments','/experiments','research-button'));
}

function effectiveOdds(ticket) {
  if (ticket.cash_commitment_usd == null || ticket.returns?.win == null) return 'Unavailable';
  try {
    const [cost, costScale] = rational(String(ticket.cash_commitment_usd));
    const [payout, payoutScale] = rational(String(ticket.returns.win));
    return fairOdds(`${cost * payoutScale}/${payout * costScale}`) ?? 'Unavailable';
  } catch {
    return 'Unavailable';
  }
}

function expectedProfit(ticket, grade) {
  if (number(grade?.expected_usd) != null) return usd(grade.expected_usd);
  if (ticket.cash_commitment_usd == null || ticket.ev == null) return 'Unavailable';
  try {
    const [cash, cashScale] = rational(String(ticket.cash_commitment_usd));
    const [edge, edgeScale] = rational(String(ticket.ev));
    return usd(`${cash * edge}/${cashScale * edgeScale}`);
  } catch {
    return 'Unavailable';
  }
}

function paperTradeRow(row,campaign,openRows) {
  const campaignId=campaign.id;
  const item=node('li',undefined,'experiment-paper-row');
  const game=node('div');
  const recorded=row.decided_at || row.board_read_at || row.target_at;
  const meta=[row.league,recorded && `${row.decided_at ? 'Recorded' : 'Pregame check'} ${easternClock.format(new Date(recorded))}`];
  const score=row.result?.score;
  if (score?.away!=null && score?.home!=null) meta.push(`Final ${score.away}–${score.home} (away–home)`);
  game.append(node('h3',row.title || 'Tracked game'),node('p',meta.filter(Boolean).join(' · ')));
  const resultStatus=resultCollection(row.result_collection);
  if (resultStatus) game.append(resultStatus);
  const tickets=node('ul',undefined,'experiment-paper-tickets');
  for (const ticket of row.tickets || []) {
    const entry=node('li');
    const grade=row.result?.tickets?.[ticket.id];
    if (!ticket.venue || !ticket.label) {
      entry.append(node('strong','Paper trade recorded'),node('small','Ticket details unavailable'));
    } else {
      const wager=node('div');
      wager.append(node('strong',selection({...ticket,outcome:ticket.label})),node('small',venue(ticket.venue)));
      const quote=node('div');
      quote.append(node('strong',ticket.venue==='novig' ? tradePrice(ticket) : odds(ticket.posted_odds)));
      if (row.fees_included) quote.append(node('small', effectiveOdds(ticket) + ' after fees'));
      if (ticket.fair_odds != null) quote.append(node('small',
        [odds(ticket.fair_odds) + ' fair', ticket.reference_math?.book && venue(ticket.reference_math.book)].filter(Boolean).join(' · ')));
      if (ticket.ev!=null) quote.append(node('small',pct(ticket.ev)+(row.fees_included
        ? ' net EV' : row.board_read_at ? ' gross EV' : ' EV'),'experiment-paper-ev'));
      const stake=node('div');
      if (ticket.stake_usd!=null) stake.append(node('strong',usd(ticket.stake_usd)),node('small','Stake'));
      if (row.board_read_at && ticket.win_profit_usd!=null) stake.append(node('small','To win '+usd(ticket.win_profit_usd)));
      const result=node('div');
      result.append(node('strong',outcomeNames[grade?.state] || (grade ? 'Result unverified' : 'Awaiting result')));
      if (grade?.pnl_usd!=null) result.append(node('small',usd(grade.pnl_usd)+' P&L'));
      else if (grade?.reason==='saved_cashflow_unavailable') result.append(node('small','P&L unavailable'));
      entry.append(wager,quote,stake,result);
    }
    tickets.append(entry);
  }
  const details=node('details',undefined,'experiment-paper-details');
  const summary=node('summary','View math');
  details.dataset.paperTrade=[row.game_id,row.schedule_id,row.target_at].join('|');
  details.open=openRows.has(details.dataset.paperTrade);
  const sources=node('details');
  const links=node('div',undefined,'workspace-links');
  if (row.game_id) links.append(link('Capture log',t10TrailHref({...row,campaign_id:campaignId})));
  if (row.game_id) links.append(link('Result and grade evidence','/data?'+new URLSearchParams({
    evidence:'populations',tracked_game:row.game_id,
  })));
  if (row.pull_id) links.append(link('Original odds pull','/data?'+new URLSearchParams({
    evidence:'pulls',pull:row.pull_id,tracked_game:row.game_id,
  })));
  details.append(summary);
  for (const ticket of row.tickets || []) {
    if (row.tickets.length>1) details.append(node('h3',selection({...ticket,outcome:ticket.label})));
    const grade = row.result?.tickets?.[ticket.id];
    const paid = number(ticket.returns?.win);
    details.append(pairs({
      'Market': ticket.family,
      'Selected sportsbook': ticket.reference_math?.book ? venue(ticket.reference_math.book) : 'Unavailable',
      'Reference observed': time(ticket.evidence?.reference_as_of),
      'Modeled expected profit': expectedProfit(ticket,grade),
      'Effective odds after fees': row.fees_included ? effectiveOdds(ticket) : 'Fees excluded by this experiment',
      'Net receipt on win': paid != null ? usd(paid) : 'Unavailable',
      'Result receipt': time(row.result_recorded_at),
    }));
    details.append(priceMath({
      posted:ticket.posted_odds, postedProbability:ticket.evidence?.posted_probability, book:ticket.venue,
      fair:ticket.fair_odds, fairProbability:ticket.probability, reference:ticket.reference_math,
      side:ticket.side, ev:ticket.ev,
      fees:row.fees_included ?? (row.board_read_at ? false : undefined),
      committed:ticket.cash_commitment_usd, winReceipt:ticket.returns?.win,
      lossReceipt:ticket.returns?.loss, fee:ticket.fee_usd, upperBound:ticket.fee_is_upper_bound,
    }));
    const execution=row.paper_executions?.[ticket.id];
    if (execution) details.append(paperExecution(execution,campaignId));
    if (campaign.configuration?.variant) details.append(priceAudit(campaignId,ticket.id));
  }
  sources.append(node('summary','Source records'),pairs({
    'Pregame check':row.target_at ? easternClock.format(new Date(row.target_at)) : 'Time unavailable',
    ...(row.received_at ? {'Odds saved':easternClock.format(new Date(row.received_at))} : {}),
  }));
  if (links.childElementCount) sources.append(links);
  details.append(sources);
  item.append(game,tickets,details);
  makeRowClickable(item,summary);
  return item;
}

function ledgerFilters(campaign, query) {
  const form = node('form', undefined, 'experiment-filters');
  const advanced = node('details', undefined, 'experiment-filter-details');
  const filters = node('div', undefined, 'experiment-filter-fields');
  advanced.append(node('summary', 'More filters', 'control-disclosure'), filters);
  advanced.open = ['league','venue','family'].some(name => query.get(name)) || query.get('sort') === 'oldest';
  for (const [name, title, options] of [
    ['search','Game'], ['league','League'], ['venue','Venue', [['','All venues'], ['novig','Novig'],
      ['kalshi','Kalshi'], ['polymarket_us','Polymarket US'], ['prophetx','ProphetX']]],
    ['family','Market', [['','All markets'], ['moneyline','Moneyline'], ['spread','Spread'], ['total','Total']]],
    ['sort','Order', [['newest','Newest first'], ['oldest','Oldest first']]],
  ]) {
    const label = node('label', title);
    const input = options ? node('select') : node('input');
    const current = query.get(name);
    if (options) {
      if (current && !options.some(([key]) => key === current)) options.push([current, current]);
      for (const [value, text] of options) {
        const option = node('option', text);
        option.value = value;
        input.append(option);
      }
    } else {
      input.type = 'search';
      input.maxLength = 200;
    }
    if (current) input.value = current;
    input.name = name;
    if (name === 'search') {
      input.placeholder = 'Team or matchup';
      const search = node('span', undefined, 'control-search');
      search.append(input);
      label.append(search);
    } else label.append(input);
    (name === 'search' ? form : filters).append(label);
  }
  const apply = node('button', 'Apply filters', 'control-primary');
  form.append(apply);
  if (advanced.open || query.get('search') || query.get('trade'))
    form.append(link('Clear', url({campaign:campaign.id, view:'ledger'})));
  form.append(advanced);
  form.onsubmit = event => {
    event.preventDefault();
    const fields = Object.fromEntries([...new FormData(form)].filter(([, value]) => value));
    navigate({campaign:campaign.id, view:'ledger', ...fields});
  };
  return form;
}

function paintPaperTrades({campaign,campaigns,rows,has_next:hasNext},page,query) {
  const openRows=new Set([...root.querySelectorAll('details[open][data-paper-trade]')]
    .map(details=>details.dataset.paperTrade));
  root.replaceChildren();
  if (!campaign) {
    emptyCampaign();
    return;
  }
  const content = openStudy(campaign,campaigns,'ledger');
  const header=node('div',undefined,'experiment-paper-heading');
  header.append(node('h2','Paper trade ledger'));
  if (rows.length) header.append(link('Export this page', endpoint + '/paper-trades?' +
    new URLSearchParams({...Object.fromEntries(query), campaign:campaign.id, export:'1'}),'research-button'));
  content.append(header, ledgerFilters(campaign,query));
  if (rows.length) {
    const trades=node('ul',undefined,'experiment-paper-list');
    trades.setAttribute('aria-label','Recorded paper trades');
    trades.append(...rows.map(row=>paperTradeRow(row,campaign,openRows)));
    content.append(trades);
  } else {
    const empty=node('div',undefined,'experiment-paper-empty');
    const filtered = ['search','league','venue','family','trade'].some(key => query.get(key));
    empty.append(node('p',page>1 ? 'No more paper trades.' : filtered ? 'No paper trades match these filters.' :
      'No qualifying paper trades recorded yet.'));
    content.append(empty);
  }
  if (page>1 || hasNext) {
    const nav=node('nav',undefined,'catalog-pagination');
    nav.setAttribute('aria-label','Paper trade pages');
    const selection = {...Object.fromEntries(query),campaign:campaign.id,view:'ledger'};
    if (page>1) nav.append(link('Previous',url({...selection,page:page-1})));
    if (hasNext) nav.append(link('Next',url({...selection,page:page+1})));
    content.append(nav);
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
  setStatus('Reading paper trades…');
  const params=new URLSearchParams(paperTradeFields.filter(key=>query.has(key)).map(key=>[key,query.get(key)]));
  const page=Number(query.get('page') || 1);
  let timer,request,last,displayedCampaign;
  const visible=()=>{if (!document.hidden) void refresh();};
  const stop=()=>{
    last=null;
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
        {signal:AbortSignal.any([request.signal,AbortSignal.timeout(tradeReadTimeout)])});
      if (version!==requestVersion) return;
      weekLink.hidden=!!value.novig_week_archived;
      const key=JSON.stringify(value);
      if (last!==key && (!last || displayedCampaign!==value.campaign?.id || !root.contains(document.activeElement))) {
        paintPaperTrades(value,page,params);
        displayedCampaign=value.campaign?.id;
        last=key;
      }
      setStatus();
    } catch(error) {
      if (version!==requestVersion) return;
      if (error.status===404) return unavailableCampaign();
      setStatus(last ? 'Refresh unavailable. Showing the last saved paper trades.' :
        error.name==='TimeoutError' ? 'Paper trades took too long to load.' : error.message);
      if (!last) showReadRetry('Retry paper trades');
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

function openForm(campaign) {
  heading.textContent=campaign ? 'Revise experiment' : 'Create experiment';
  const form=node('form',undefined,'campaign-form');
  const fields=node('div',undefined,'campaign-fields');
  const today=easternDay.format(new Date());
  const inputs={};
  for (const [key,label,type,value] of [
    ['name','Name','text',campaign?.name || ''],
    ['start_date','Start date (Eastern)','date',campaign?.start_date >= today ? campaign.start_date : today],
    ['end_date','End date (Eastern)','date',campaign?.end_date >= today ? campaign.end_date : today],
  ]) {
    const wrapper=node('label',label);
    const input=node('input');
    Object.assign(input,{type,value,required:true});
    if (type==='date') input.min=today;
    else input.maxLength=120;
    wrapper.append(input);
    fields.append(wrapper);
    inputs[key]=input;
  }
  const save=node('button','Start experiment','control-primary');
  save.type='submit';
  form.append(fields,save);
  form.onsubmit=async event=>{
    event.preventDefault();
    save.disabled=true;
    try {
      const body=Object.fromEntries(Object.entries(inputs).map(([key,input])=>[key,input.value]));
      if (campaign) body.supersedes=campaign.id;
      if (campaign?.fees_included) body.fees_included=true;
      const saved=await readJSON(endpoint+'/campaigns',{method:'POST',
        headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
      navigate({campaign:saved.id});
    } catch(error) {
      setStatus(error.message);
      save.disabled=false;
    }
  };
  root.replaceChildren(node('p',campaign?.fees_included
    ? 'Win $25 after fees · Final 10 minutes · Above 3% EV after fees · One main-line trade per game.'
    : 'Win $25 · 4% minimum EV · One side and one total per game.'),
    form,link('Back to experiment',url(campaign ? {campaign:campaign.id,view:'configuration'} : {})));
}

async function showAudit(campaign,campaigns,date) {
  const id=campaign.id;
  const content = openStudy(campaign,campaigns,'games');
  const form = node('form',undefined,'experiment-filters');
  const label = node('label','Game date (Eastern)');
  const input = node('input');
  input.type = 'date';
  input.value = date || '';
  label.append(input);
  form.append(label,node('button','Show decisions'),link('Recent decisions',url({campaign:id,view:'games'})));
  form.onsubmit = event => {
    event.preventDefault();
    navigate({campaign:id,view:'games',...(input.value ? {date:input.value} : {})});
  };
  const decisions=firstDecisions(endpoint+'/campaigns/'+id+'/first-decisions'+
    (date ? '?'+new URLSearchParams({date}) : ''),id,date,unavailableCampaign);
  stopLanding=decisions.close;
  content.append(form,decisions.section);
  await decisions.refresh();
}

function showConfiguration(content,campaign) {
  const config = campaign.configuration || {};
  const id = campaign.id;
  const path=endpoint+'/campaigns/'+id;
  const panel = node('section', undefined, 'experiment-section');
  panel.append(node('h2','Recorded rules'), pairs({
    ...(config.variant || !campaign.start_date || !campaign.end_date ?
      {'Start date': campaign.start_date, 'End date': campaign.end_date} : {}),
    'Decisions from': time(config.prospective_start_at),
    'Fees': campaign.fees_included ? 'Included' : 'Excluded',
    'Target win': config.target_profit_usd == null ? 'Unavailable' : usd(config.target_profit_usd),
    'Minimum recorded EV': pct(config.minimum_ev),
    'Portfolio': ({main_first_one_per_game:'One trade per game', main_first_side_and_total:'One side and one total per game'})[config.portfolio_rule] || 'Unavailable',
  }));
  if (Object.keys(config).length) {
    const rules = node('details');
    rules.append(node('summary','Saved configuration'), node('pre',JSON.stringify(config,null,2)));
    panel.append(rules);
  }
  content.append(panel);
  if (campaign.active) {
    const management=node('section',undefined,'experiment-section');
    const edit=link('Revise experiment',url({campaign:id,view:'revise'}),'research-button');
    const stop=node('details');
    const submit=node('button','End experiment now');
    submit.type='button';
    stop.append(node('summary','End experiment'),node('p',config.variant ?
      'End all three paper week variants. Saved trades will still appear in the ledger.' :
      'Saved trades will still appear in the ledger.'),submit);
    submit.onclick=async ()=>{
      submit.disabled=true;
      try {
        await readJSON(path+'/retire',{method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({cutoff_at:null})});
        navigate({campaign:id});
      } catch(error) {
        setStatus(error.message);
        submit.disabled=false;
      }
    };
    if (!config.variant) management.append(edit);
    management.append(stop);
    content.append(management);
  }
}

function navigate(params,restore=false) {
  if (restore) history.replaceState(history.state,'',url(params));
  else history.pushState(null,'',url(params));
  if (params.view==='availability') window.scrollTo({top:0,behavior:'instant'});
  void render();
}

async function researchView(view, query, version, navigationSignal) {
  const signal=AbortSignal.any([navigationSignal,AbortSignal.timeout(15000)]);
  const showStudy=async () => {
    studyLink.hidden=true;
    await showAvailability(root,query,{heading,signal,navigationSignal,navigate,setStatus});
  };
  if (view==='availability') {
    create.hidden=true;
    return showStudy();
  }
  const id = query.get('campaign');
  const params = new URLSearchParams(id ? {campaign:id} : {});
  const {campaign, campaigns, novig_week_archived, decision_run} = await readJSON(endpoint+'/paper-trades?'+params,{signal});
  if (version !== requestVersion) return;
  weekLink.hidden=!!novig_week_archived;
  if (decision_run&&!query.size) {
    create.hidden=true;
    weekLink.hidden=true;
    return showStudy();
  }
  if (!campaign) {
    if (view==='results' && !id) {
      create.hidden=!!novig_week_archived;
      try { return await showStudy(); }
      catch (error) {
        if (error.status!==404) throw error;
      }
    }
    setStatus();
    emptyCampaign();
    return;
  }
  if (view === 'revise' && campaign.active && !campaign.configuration?.variant) {
    setStatus();
    openForm(campaign);
    return;
  }
  if (view === 'games') {
    setStatus();
    await showAudit(campaign,campaigns,query.get('date'));
    return;
  }
  const content = openStudy(campaign,campaigns,view === 'revise' ? 'configuration' : view);
  if (view === 'convert-to-live') {
    const preview = await readJSON(endpoint+'/campaigns/'+campaign.id+'/convert-to-live',{signal});
    if (version !== requestVersion) return;
    setStatus();
    convertToLive(content,campaign,preview);
    return;
  }
  if (view === 'configuration' || view === 'revise') {
    setStatus();
    showConfiguration(content,campaign);
    return;
  }
  if (view === 'compare') {
    const alternatives = campaigns.filter(choice => choice.id !== campaign.id);
    if (!alternatives.length) {
      setStatus();
      content.append(node('p','Record a second experiment to compare results.'));
      return;
    }
    const label = node('label','Compare with', 'experiment-compare-select');
    const other = alternatives.some(choice => choice.id === query.get('with')) ? query.get('with') : alternatives[0].id;
    const select = campaignSelect(alternatives, other);
    select.onchange = () => navigate({campaign:campaign.id,view:'compare',with:select.value});
    label.append(select);
    content.append(label);
    const result = await readJSON(endpoint+'/experiment-comparison?'+new URLSearchParams({left:campaign.id,right:other}),{signal});
    if (version !== requestVersion) return;
    setStatus();
    showComparison(content,result);
    return;
  }
  const analytics = endpoint+'/campaigns/'+encodeURIComponent(campaign.id)+'/analytics';
  const result = await readJSON(analytics,{signal});
  if (version !== requestVersion) return;
  setStatus();
  const rendered = node('div',undefined,'experiment-analytics');
  content.append(rendered);
  if (result.state === 'unavailable') {
    rendered.append(node('p', result.reason));
    return;
  }
  const close = view === 'analysis' ? showAnalysis(rendered,result,url) : showResults(rendered,result,url);
  if (close) {
    const abort = stopLanding;
    stopLanding = () => { abort?.(); close(); };
  }
  rendered.append(node('p', 'Calculated ' + time(result.calculated_at), 'experiment-note'));
  rendered.append(link('Export analysis', analytics+'?export=1','research-button'));
}

async function render() {
  const version=++requestVersion;
  stopLanding?.();
  stopLanding=null;
  setStatus();
  const query=new URLSearchParams(location.search);
  const requested = query.get('view');
  const view = ({audit:'games',trades:'ledger'})[requested] || requested ||
    (query.has('page') || query.has('trade') ? 'ledger' : 'results');
  heading.textContent=view==='games' ? 'Game-by-game review' : view==='revise' ? 'Revise experiment' : 'Experiments';
  studyLink.hidden=false;
  weekLink.hidden=true;
  create.hidden=['games','revise','create','schedule','novig-week'].includes(view);
  if (view==='novig-week') {
    const panel=node('section',undefined,'experiment-section');
    root.replaceChildren(panel);
    await showNovigWeek(panel,query.get('campaign'),unavailableCampaign);
  } else if (view==='create' || view==='schedule') {
    openForm();
  } else if (view==='ledger') {
    await renderPaperTrades(query,version);
  } else {
    const active = views.some(([key]) => view === key) || ['revise','availability'].includes(view) ? view : 'results';
    root.replaceChildren();
    const paper=active==='availability';
    if (paper) heading.textContent='Paper Trading';
    setStatus(paper?'Reading paper decisions…':'Loading experiment…');
    const request=new AbortController();
    stopLanding=()=>request.abort();
    try {
      await researchView(active,query,version,request.signal);
    } catch(error) {
      if (version===requestVersion) {
        if (paper) {
          setStatus('Paper Trading could not be loaded. '+error.message);
          showReadRetry('Retry Paper Trading');
          root.append(link('Clear display filters','/experiments?view=availability&paper=1','research-button'));
          return;
        }
        if (error.status===404) return unavailableCampaign();
        setStatus(error.name==='TimeoutError' ? 'The experiment took too long to load.' : 'The experiment could not be loaded.');
        showReadRetry('Retry experiment');
      }
    }
  }
}

window.addEventListener('popstate',render);
window.addEventListener('pageshow',event=>{
  const view=new URLSearchParams(location.search).get('view');
  if (event.persisted && !root.querySelector('[data-paper-restore]') && view!=='create' && view!=='schedule') void render();
});
void render();
