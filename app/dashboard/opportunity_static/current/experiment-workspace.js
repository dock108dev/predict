import {byId,count,link,makeRowClickable,node,pairs,pct,readJSON,usd} from './workspace-ui.js';
import {firstDecisions} from './experiment-depth.js';
import {odds,selection,venue} from './workspace-format.js';
import {t10TrailHref} from './paper-t10-link.js';
import {priceMath} from './price-math.js';

const endpoint='/api/research/workspace';
const root=byId('experiment-view');
const status=byId('experiments-status');
const heading=byId('experiment-heading');
const create=byId('create-experiment');
const tradeReadTimeout=6500;
const easternClock=new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',month:'short',
  day:'numeric',hour:'numeric',minute:'2-digit',timeZoneName:'short'});
const easternDay=new Intl.DateTimeFormat('en-CA',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'});
const paperTradeFields=['campaign','page'];
const outcomeNames={win:'Won',loss:'Lost',pending:'Awaiting result',unresolved:'Result unverified',
  conflicting:'Conflicting result',cancelled:'Game cancelled'};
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

function paperTradeRow(row,campaignId,openRows) {
  const item=node('li',undefined,'experiment-paper-row');
  const game=node('div');
  const recorded=row.decided_at || row.board_read_at || row.target_at;
  const meta=[row.league,recorded && `${row.decided_at ? 'Recorded' : 'Pregame check'} ${easternClock.format(new Date(recorded))}`];
  const score=row.result?.score;
  if (score?.away!=null && score?.home!=null) meta.push(`Final ${score.away}–${score.home} (away–home)`);
  game.append(node('h3',row.title || 'Tracked game'),node('p',meta.filter(Boolean).join(' · ')));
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
      quote.append(node('strong',odds(ticket.posted_odds)));
      if (ticket.ev!=null) quote.append(node('small',pct(ticket.ev)+(row.fees_included
        ? ' EV after fees' : row.board_read_at ? ' EV before fees' : ' EV'),'experiment-paper-ev'));
      const stake=node('div');
      if (ticket.stake_usd!=null) stake.append(node('strong',usd(ticket.stake_usd)),node('small','Paper stake'));
      if (row.board_read_at && ticket.win_profit_usd!=null) stake.append(node('small','To win '+usd(ticket.win_profit_usd)));
      const result=node('div');
      result.append(node('strong',outcomeNames[grade?.state] || (grade ? 'Result unverified' : 'Awaiting result')));
      if (grade?.pnl_usd!=null) result.append(node('small',usd(grade.pnl_usd)+' paper P&L'));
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
  if (row.pull_id) links.append(link('Original odds pull','/data?'+new URLSearchParams({
    evidence:'pulls',pull:row.pull_id,tracked_game:row.game_id,
  })));
  details.append(summary);
  for (const ticket of row.tickets || []) {
    if (row.tickets.length>1) details.append(node('h3',selection({...ticket,outcome:ticket.label})));
    details.append(priceMath({
      posted:ticket.posted_odds, postedProbability:ticket.evidence?.posted_probability,
      fair:ticket.fair_odds, fairProbability:ticket.probability, reference:ticket.reference_math,
      side:ticket.side, ev:ticket.ev,
      fees:row.fees_included ?? (row.board_read_at ? false : undefined),
      committed:ticket.cash_commitment_usd, winReceipt:ticket.returns?.win,
      lossReceipt:ticket.returns?.loss, fee:ticket.fee_usd, upperBound:ticket.fee_is_upper_bound,
    }));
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

function paintPaperTrades({campaign,campaigns,rows,summary,has_next:hasNext},page) {
  const openRows=new Set([...root.querySelectorAll('details[open][data-paper-trade]')]
    .map(details=>details.dataset.paperTrade));
  root.replaceChildren();
  if (!campaign) {
    root.append(node('h2','No experiments yet'),node('p','Create an experiment to track practice bets before games start.'));
    return;
  }
  const header=node('div',undefined,'experiment-paper-heading');
  const title=node('div');
  const name=campaign.active===false ? campaign.name+' · Ended' : campaign.name;
  title.append(node('h2','Paper trades'),
    node('p',name,'experiment-campaign-dates'));
  if (campaign.fees_included) title.append(node('p',
    'Final 10 minutes · Above 3% EV after fees · −300 to +300 · Main lines · One trade per game'));
  header.append(title);
  if (campaigns.length>1) {
    const field=node('label','Experiment'), select=node('select');
    for (const choice of campaigns) {
      const option=node('option',choice.name+(choice.active===false ? ' · Ended' : ''));
      option.value=choice.id;
      select.append(option);
    }
    select.value=campaign.id;
    select.onchange=()=>navigate({campaign:select.value});
    field.append(select);
    header.append(field);
  }
  const review=url({campaign:campaign.id,view:'audit',...(page>1 ? {page} : {})});
  if (rows.length || page>1) header.append(link('Review games',review,'research-button'));
  root.append(header);
  if (summary?.trades) {
    const graded=summary.wins+summary.losses;
    root.append(node('p',`${count(summary.trades)} recorded · ${count(graded)} with results`,'experiment-paper-summary'));
    if (summary.priced_grades) root.append(pairs({
      'Paper P&L':usd(summary.pnl_usd),'Expected P&L':usd(summary.expected_usd),
      'Trades in P&L comparison':count(summary.priced_grades),
    },'workspace-stats'));
  }
  if (rows.length) {
    const trades=node('ul',undefined,'experiment-paper-list');
    trades.setAttribute('aria-label','Recorded paper trades');
    trades.append(...rows.map(row=>paperTradeRow(row,campaign.id,openRows)));
    root.append(trades);
  } else {
    const empty=node('div',undefined,'experiment-paper-empty');
    empty.append(node('p',page>1 ? 'No more paper trades.' : 'No qualifying paper trades recorded yet.'));
    if (page===1) empty.append(link('Review games',review,'research-button'));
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
  setStatus('Reading paper trades…');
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
        {signal:AbortSignal.any([request.signal,AbortSignal.timeout(tradeReadTimeout)])});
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
  const save=node('button','Start experiment');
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
    form,link('Back to paper trades',url(campaign ? {campaign:campaign.id} : {})));
}

async function showAudit(campaign,page) {
  heading.textContent='Game-by-game review';
  const id=campaign.id;
  const path=endpoint+'/campaigns/'+id;
  root.replaceChildren(link('Back to paper trades',url({campaign:id,...(page ? {page} : {})}),'research-button'),
    node('h2',campaign.name));
  const decisions=firstDecisions(path+'/first-decisions',id);
  stopLanding=decisions.close;
  root.append(decisions.section);
  if (campaign.active) {
    const management=node('details');
    const edit=link('Revise experiment',url({campaign:id,view:'revise'}),'research-button');
    const stop=node('details');
    const submit=node('button','End experiment now');
    submit.type='button';
    stop.append(node('summary','End experiment'),node('p','Saved trades will still appear in the ledger.'),submit);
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
    management.append(node('summary','Manage experiment'),edit,stop);
    root.append(management);
  }
  await decisions.refresh();
}

function navigate(params) {
  history.pushState(null,'',url(params));
  void render();
}

async function render() {
  const version=++requestVersion;
  stopLanding?.();
  stopLanding=null;
  setStatus();
  const query=new URLSearchParams(location.search);
  const view=query.get('view');
  const id=query.get('campaign');
  heading.textContent=view==='audit' ? 'Game-by-game review' : view==='revise' ? 'Revise experiment' : 'Experiments';
  create.hidden=['audit','revise','create','schedule'].includes(view);
  if (view==='create' || view==='schedule') {
    openForm();
  } else if (view==='audit' || view==='revise') {
    root.replaceChildren();
    setStatus('Loading experiment…');
    const request=new AbortController();
    stopLanding=()=>request.abort();
    try {
      const signal=AbortSignal.any([request.signal,AbortSignal.timeout(tradeReadTimeout)]);
      const value=await readJSON(endpoint+'/paper-trades?'+new URLSearchParams(id ? {campaign:id} : {}),{signal});
      if (version!==requestVersion) return;
      setStatus();
      if (!value.campaign) {
        create.hidden=false;
        paintPaperTrades(value,1);
      } else if (view==='revise' && value.campaign.active) {
        openForm(value.campaign);
      } else {
        await showAudit(value.campaign,query.get('page'));
      }
    } catch(error) {
      if (version===requestVersion) {
        setStatus(error.name==='TimeoutError' ? 'The experiment took too long to load.' : 'The experiment could not be loaded.');
        showReadRetry('Retry experiment');
      }
    }
  } else {
    const legacy=[...query.keys()].some(key=>!paperTradeFields.includes(key));
    const filters=legacy ? new URLSearchParams(id ? {campaign:id} : {}) : query;
    if (legacy) history.replaceState(null,'',url(Object.fromEntries(filters)));
    await renderPaperTrades(filters,version);
  }
}

window.addEventListener('popstate',render);
void render();
