import {card,count,label,link,node,pairs,pct,readJSON,table,time,usd} from './workspace-ui.js';
import {qualityComparison} from './research-quality.js';
import {number} from './workspace-format.js';
import {rational} from './comparison-board.js';

const API='/api/research/workspace/campaigns';
const titles={best_venue:'Best venue only',all_venues:'All qualifying venues'};
const allPortfolios=Object.keys(titles);
const modes={fixed_profit:'Win fixed profit',kelly:'Kelly'};
export const gameScopes={'mens-d1':'Men’s NCAA Division I vs. Division I','all-sports':'All supported sports'};
const mainSpreadsTotals='main_spreads_totals';
const depthPolicy='public-book-win25-1';
const allSportsDepthPolicy='public-book-win25-2';
export const nativeDepthPolicy='official-native-book-win25-1';
const cutoffFormatter=new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',year:'numeric',month:'short',
  day:'numeric',hour:'numeric',minute:'2-digit',second:'2-digit',timeZoneName:'short'});
export const decisionCutoff=value=>cutoffFormatter.format(new Date(value));
export const validCutoff=value=>/^\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d{1,6})?)?(?:Z|[+-]\d\d:\d\d)$/.test(value)
  && Number.isFinite(Date.parse(value));
export const mainFirstRule={
  id:'main_first_one_per_game',title:'One bet per game, main lines first',
  description:'Rank qualifying main lines by fair win probability, then net EV. If none qualify, consider eligible alternate lines closest to a recorded main line.',
};
export const sideAndTotalRule={
  id:'main_first_side_and_total',title:'One side and one total per game',
  description:'Choose one moneyline or spread and one total. Rank main lines first within each group, then by net EV after fees.',
};
const defaultOddsEdges=['200','300','500','1000'];
const oddsEdgeList=edges=>edges.map(edge=>'+'+edge).join(', ');
export const campaignHref=(id,variant='best_venue',context={})=>'/research?'+new URLSearchParams({
  section:'experiments',campaign:id,variant,...Object.fromEntries(Object.entries(context).filter(([,value])=>value!=null)),
});
const href=campaignHref;
const money=value=>value==null?'—':usd(value);
const summaryRows=s=>[count(s.tickets),money(s.stake_usd),money(s.expected_profit_usd),money(s.return_usd),money(s.pnl_usd),pct(s.roi),`${count(s.wins)} / ${count(s.losses)} / ${count(s.unresolved)}`];
const headers=['Tickets','Staked','Expected profit','Returned','Modeled P/L','ROI on graded stake','Win / loss / unresolved'];
export const band=b=>`${percent(b.minimum)}%${b.maximum?'–<'+percent(b.maximum)+'%':'+'}`;
const rendered = new WeakMap();

export function workbenchPeriod(daily, weekly, active) {
  const nav=node('nav',undefined,'paper-workbench-period workspace-variant');
  nav.setAttribute('aria-label','Report period');
  for (const [name,title,destination] of [['daily','Daily',daily],['weekly','Weekly',weekly]]) {
    const tab=destination ? link(title,destination,'research-button') : node('span',title,'research-button');
    if (name===active) tab.setAttribute('aria-current','page');
    nav.append(tab);
  }
  return nav;
}

export function workbenchSizing(config, available, active, destination) {
  if (available.length<2 || !destination) return null;
  const nav=node('nav',undefined,'workspace-variant');
  nav.setAttribute('aria-label','Sizing mode');
  for (const mode of available) {
    const tab=link(sizingTitle(config,mode),destination(mode),'research-button');
    if (mode===active) tab.setAttribute('aria-current','page');
    nav.append(tab);
  }
  return nav;
}

export function sizingTitle(config, mode=config.sizing_mode || 'kelly') {
  if (mode!=='fixed_profit') return 'Kelly';
  const amount=number(config.target_profit_usd);
  return amount==null ? modes.fixed_profit : 'Win '+(Number.isInteger(amount) ? '$'+amount.toLocaleString('en-US') : exactMoney(config.target_profit_usd));
}

export function exactMoney(value) {
  if(value==null)return 'Unavailable';
  const [numerator,denominator]=rational(String(value).replace(/^(-?)\./,(_,sign)=>sign+'0.'));
  return 100n*numerator%denominator ? `${usd(value)} (${value} USD exact)` : usd(value);
}

export function fixedProfitFields(sizing) {
  return {
    'Target win profit':exactMoney(sizing.target_profit_usd),
    'Modeled net profit on a win':exactMoney(sizing.modeled_win_profit_usd),
    'Modeled profit minus target':exactMoney(sizing.profit_difference_usd),
  };
}

export function configuredModes(config) {
  return config.kelly_comparison ? ['fixed_profit','kelly'] : [config.sizing_mode || 'kelly'];
}

export function configuredPortfolio(config, requested) {
  const portfolios=config?.portfolios || allPortfolios;
  return portfolios.includes(requested) ? requested : portfolios[0];
}

function rescale(input, numerator, denominator) {
  const raw = String(input).trim();
  const decimal = /^(\d*)(?:\.(\d+))?$/.exec(raw);
  const fraction = /^(\d+)\/(\d+)$/.exec(raw);
  if (!raw || (!decimal && !fraction)) throw Error('Enter percentages as decimals or fractions.');
  const digits = decimal?.[2] || '';
  let a = numerator * BigInt(fraction ? fraction[1] : (decimal[1] || '0') + digits);
  let b = denominator * (fraction ? BigInt(fraction[2]) : 10n ** BigInt(digits.length));
  if (!b) throw Error('Use a nonzero fraction denominator.');
  const gcd = (a, b) => b === 0n ? a : gcd(b, a % b);
  const divisor = gcd(a, b);
  a /= divisor;
  b /= divisor;
  const whole = a / b;
  let remainder = a % b;
  if (!remainder) return String(whole);
  let tail = '';
  while (remainder && tail.length < 12) {
    remainder *= 10n;
    tail += String(remainder / b);
    remainder %= b;
  }
  return remainder ? `${a}/${b}` : `${whole}.${tail}`;
}

const percent=value=>rescale(value,100n,1n);
const decimalRate=value=>{
  if (String(value).trim().length > 32) throw Error('Enter percentages as decimals or fractions.');
  return rescale(value,1n,100n);
};

export function campaignList(values){
  const root=card('Daily & weekly experiments');
  root.append(link('Create experiment','/research?section=experiments&view=schedule','research-button'));
  const entries=node('ul',undefined,'campaign-list');
  for(const c of values||[]) {
    const item=node('li');
    item.append(link(c.name,href(c.id,configuredPortfolio(c,'best_venue'),{view:'daily'})),
      node('p',`${c.start_date}–${c.end_date} Eastern · ${configuredModes(c).map(mode=>sizingTitle(c,mode)).join(' + ')}`));
    entries.append(item);
  }
  if(entries.childElementCount)root.append(entries);
  return root;
}

const evidenceRules = {
  'Capture timing':'Final eligible retained observation at T−10 (ten minutes before the scheduled start)',
  'Reference prices':'Exact-line reference inputs and probability recorded with each capture',
  'Fee assumption':'Use the captured fee model. Retrospective reconstructions assume $0 fees.',
};

export function ruleSummary(config) {
  const fixed=config.sizing_mode==='fixed_profit';
  const kelly=config.kelly_multiplier!=null
    ? `${percent(config.kelly_multiplier)}% of full Kelly on a ${usd(config.reference_bankroll_usd)} reference bankroll` : null;
  const mainFirst=config.portfolio_rule===mainFirstRule.id;
  const native=config.depth_policy===nativeDepthPolicy;
  const marketRules=native ? {'Eligible markets':'Full-game moneylines, spreads and totals at −300 to +300, inclusive'}
    : config.market_scope===mainSpreadsTotals
    ? {'Eligible markets':config.alternate_odds_below
      ? `Full-game main spreads and totals plus alternates priced below +${config.alternate_odds_below}`
      : 'Full-game main spreads and totals only'} : {};
  return {
    'Game scope':config.depth_policy===depthPolicy ? 'NCAAB full-game spreads and totals'
      : config.depth_policy===allSportsDepthPolicy ? 'NFL, NCAAF, NBA, NCAAB, MLB and NHL'
        : gameScopes[config.scope] || gameScopes['mens-d1'],
    'Game dates':`${config.start_date} through ${config.end_date}, inclusive (Eastern)`,
    ...(config.reporting_start_date ? {
      'Active reporting starts':`${config.reporting_start_date} Eastern`,
      'Active retained T−10 cutoff':decisionCutoff(config.active_retained_replay_start_at),
    } : {}),
    ...(config.retained_replay_start_at ? {
      'First retained T−10 decision':decisionCutoff(config.retained_replay_start_at),
    } : {}),
    ...(config.prospective_start_at ? {
      [config.reporting_start_date ? 'Original prospective capture cutoff' : config.retained_replay_start_at
        ? 'Scheduled capture starts' : 'First eligible T−10 decision']:
        decisionCutoff(config.prospective_start_at),
    } : {}),
    ...(config.retirement ? {'Retirement cutoff':decisionCutoff(config.retirement.cutoff_at)} : {}),
    ...marketRules,
    'Primary sizing':fixed ? `${sizingTitle(config)} per winning paper trade, using the nearest achievable positive net profit` : kelly,
    ...(fixed&&config.kelly_comparison ? {'Kelly comparison':kelly} : {}),
    'Minimum EV':`${percent(config.minimum_ev)}% unrounded, including after sizing`,
    'Minimum stake':config.minimum_stake_usd == null ? 'No minimum' : `${exactMoney(config.minimum_stake_usd)} per trade after sizing`,
    'EV buckets':config.bucket_edges.map((minimum,i,edges)=>band({minimum,maximum:edges[i+1]})).join(', '),
    'Posted odds bucket boundaries':oddsEdgeList(config.odds_bucket_edges || defaultOddsEdges),
    'Bet selection':native ? `${sideAndTotalRule.title}. ${sideAndTotalRule.description}`
      : mainFirst ? `${mainFirstRule.title}. ${mainFirstRule.description}` : 'All qualifying bets in the selected portfolio',
    Portfolios:(config.portfolios || allPortfolios).map(portfolio=>titles[portfolio]).join(' and '),
    ...evidenceRules,
    ...(config.depth_policy ? {
      'Paper execution':native ? 'Full Win $25 from the venue’s original T−10 order book and a committed sportsbook reference.'
        : 'Full Win $25 position at the frozen odds or better, using decision-time public book size.',
      'Fee assumption':'Apply the versioned public venue fee schedule to modeled fills.',
    } : {}),
  };
}

export function campaignForm(root,config=null,revision=null,variant='best_venue',context={},options={}){
  const panel=card(config?'Revise experiment':'Create experiment');
  panel.append(node('p',config?'Saving changes creates a new version. Earlier reports remain available.':'Save a paper experiment to replay retained evidence and schedule upcoming game dates.'));
  const form=node('form',undefined,'campaign-form'), fields=node('div',undefined,'campaign-fields'), inputs={};
  const parts=new Intl.DateTimeFormat('en-CA',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date());
  const get=type=>parts.find(p=>p.type===type).value;
  const monday=new Date(`${get('year')}-${get('month')}-${get('day')}T12:00:00Z`);monday.setUTCDate(monday.getUTCDate()-(monday.getUTCDay()+6)%7);
  const sunday=new Date(monday);sunday.setUTCDate(sunday.getUTCDate()+6);
  const defaults={
    name:'', scope:'mens-d1', start_date:monday.toISOString().slice(0,10), end_date:sunday.toISOString().slice(0,10),
    minimum_ev:'4', minimum_stake_usd:'1.00', sizing_mode:'fixed_profit', target_profit_usd:'10', kelly_comparison:false,
    kelly_multiplier:'2.5', reference_bankroll_usd:'10000', bucket_edges:'4, 8, 15, 25', portfolios:allPortfolios,
    odds_bucket_edges:oddsEdgeList(defaultOddsEdges), portfolio_rule:'', market_scope:'', alternate_odds_below:'',
    depth_policy:'', prospective_start_at:'', retained_replay_start_at:'',
  };
  if(config)Object.assign(defaults,config,{
    sizing_mode:config.sizing_mode || 'kelly', minimum_ev:percent(config.minimum_ev),
    minimum_stake_usd:config.minimum_stake_usd == null ? '' : rescale(config.minimum_stake_usd,1n,1n),
    target_profit_usd:config.target_profit_usd==null ? defaults.target_profit_usd : rescale(config.target_profit_usd,1n,1n),
    kelly_multiplier:config.kelly_multiplier==null ? defaults.kelly_multiplier : percent(config.kelly_multiplier),
    reference_bankroll_usd:config.reference_bankroll_usd==null ? defaults.reference_bankroll_usd : rescale(config.reference_bankroll_usd,1n,1n),
    bucket_edges:config.bucket_edges.map(percent).join(', '),
    odds_bucket_edges:oddsEdgeList(config.odds_bucket_edges || defaultOddsEdges),
  });
  const handoff=options.dataFilters;
  if (handoff) {
    const date=handoff.get('date');
    const useDate=(keys,fallback)=>keys.map(key=>handoff.get(key)).find(value=>value && /^\d{4}-\d{2}-\d{2}$/.test(value)) || fallback;
    defaults.start_date=useDate(['start_date','date_from','date'], date || '');
    defaults.end_date=useDate(['end_date','date_to','date'], date || '');
    defaults.scope=Object.hasOwn(gameScopes,handoff.get('scope')) ? handoff.get('scope') : '';
  }
  function field(parent,key,title,{type='text',options,required=true,maxLength=32}={}) {
    const lab=node('label'), caption=node('span',title), input=node(options ? 'select' : 'input');
    input.name=key;
    caption.id='campaign-field-'+key;
    input.setAttribute('aria-labelledby',caption.id);
    lab.append(caption);
    if(options) input.append(...Object.entries(options).map(([value,text])=>new Option(text,value)));
    else input.type=type;
    if(type==='checkbox') {
      lab.className='campaign-check';
      input.checked=Boolean(defaults[key]);
      lab.prepend(input);
    } else {
      input.value=defaults[key];
      input.required=required;
      lab.append(input);
      if(type==='text')input.maxLength=maxLength;
    }
    parent.append(lab);
    inputs[key]=input;
    return input;
  }
  field(fields,'name','Experiment name',{maxLength:120});
  field(fields,'scope','Game scope',{options:{'':'Choose game scope',...gameScopes}});
  field(fields,'start_date','First game date (Eastern)',{type:'date'});
  field(fields,'end_date','Last game date (Eastern)',{type:'date'});
  const marketScope=field(fields,'market_scope','Eligible markets',{
    options:{'':'All supported markets',[mainSpreadsTotals]:'Spreads and totals'},required:false,
  });
  const alternateOdds=field(fields,'alternate_odds_below','Alternate-line odds below (American odds)',{
    required:false,maxLength:10,
  });
  const alternateHelp=node('small','Leave blank for main lines only. The odds cutoff applies only to alternate lines.');
  alternateHelp.id='campaign-alternate-odds-help';
  alternateOdds.setAttribute('aria-describedby',alternateHelp.id);
  alternateOdds.parentElement.append(alternateHelp);
  marketScope.onchange=()=>{
    alternateOdds.disabled=alternateOdds.parentElement.hidden=marketScope.value!==mainSpreadsTotals;
  };
  marketScope.onchange();
  const retained=node('fieldset',undefined,'campaign-fields campaign-evidence-rules');
  retained.append(node('legend','Captured data and assumptions'), pairs(evidenceRules));
  fields.append(retained);
  field(fields,'sizing_mode','Sizing method',{options:modes});
  const execution=field(fields,'depth_policy','Paper execution',{required:false,
    options:{'':'Quoted price only',[nativeDepthPolicy]:'Win $25 using official venue order books',
      [allSportsDepthPolicy]:'Win $25 using public book size (all sports)',
      [depthPolicy]:'Win $25 using public book size (NCAAB pilot)'}});
  const prospective=field(fields,'prospective_start_at','First eligible T−10 decision cutoff',{required:false,maxLength:36});
  prospective.placeholder='YYYY-MM-DDTHH:MM:SS-05:00';
  const prospectiveHelp=node('small','Include the time zone. Decisions at this instant or later can qualify.');
  prospectiveHelp.id='campaign-start-cutoff-help';
  prospective.setAttribute('aria-describedby',prospectiveHelp.id);
  prospective.parentElement.append(prospectiveHelp);
  const replayStart=field(fields,'retained_replay_start_at','Replay retained decisions from (optional)',
    {required:false,maxLength:36});
  replayStart.placeholder=prospective.placeholder;
  const replayHelp=node('small','Use an earlier T−10 cutoff with saved sportsbook and native book evidence. Include the time zone.');
  replayHelp.id='campaign-replay-start-help';
  replayStart.setAttribute('aria-describedby',replayHelp.id);
  replayStart.parentElement.append(replayHelp);
  const fixed=node('fieldset',undefined,'campaign-fields');
  fixed.append(node('legend','Fixed profit settings'));
  field(fixed,'target_profit_usd','Target win profit ($)');
  field(fixed,'kelly_comparison','Compare with Kelly',{type:'checkbox'});
  const kelly=node('fieldset',undefined,'campaign-fields');
  kelly.append(node('legend','Kelly settings'));
  field(kelly,'kelly_multiplier','Full Kelly used (%)');
  field(kelly,'reference_bankroll_usd','Reference bankroll ($)');
  fields.append(fixed,kelly);
  const minimumStake=field(fields,'minimum_stake_usd','Minimum stake ($)',{required:false});
  minimumStake.setAttribute('aria-describedby','campaign-minimum-stake-help');
  const stakeHelp=node('small','Applied after sizing and modeled fees. Leave blank for no minimum.');
  stakeHelp.id='campaign-minimum-stake-help';
  minimumStake.parentElement.append(stakeHelp);
  field(fields,'minimum_ev','Minimum EV (%)');
  const edges=field(fields,'bucket_edges','EV bucket boundaries (%)',{maxLength:420});
  edges.setAttribute('aria-describedby','campaign-ev-help');
  const edgeHelp=node('small','Separate boundaries with commas. Start with the minimum EV.');
  edgeHelp.id='campaign-ev-help';
  edges.parentElement.append(edgeHelp);
  const oddsEdges=field(fields,'odds_bucket_edges','Posted odds bucket boundaries (American odds)',{maxLength:144});
  oddsEdges.setAttribute('aria-describedby','campaign-odds-help');
  const oddsHelp=node('small','Enter increasing whole-number odds above +100, separated by commas. Favorites and even money have fixed buckets.');
  oddsHelp.id='campaign-odds-help';
  oddsEdges.parentElement.append(oddsHelp);
  const portfolios=node('fieldset',undefined,'campaign-portfolios'), picks=[];
  portfolios.append(node('legend','Portfolios'));
  const selectionRule=field(portfolios,'portfolio_rule','Bet selection',{
    options:{'':'All qualifying bets',[mainFirstRule.id]:mainFirstRule.title,[sideAndTotalRule.id]:sideAndTotalRule.title},required:false,
  });
  const portfolioHelp=node('p');
  portfolioHelp.id='campaign-portfolio-help';
  selectionRule.setAttribute('aria-describedby',portfolioHelp.id);
  for(const [id,title] of Object.entries(titles)) {
    const lab=node('label',title,'campaign-check'), input=node('input');
    input.type='checkbox';input.value=id;input.checked=defaults.portfolios.includes(id);
    lab.prepend(input);portfolios.append(lab);picks.push(input);
  }
  portfolios.append(portfolioHelp);
  fields.append(portfolios);
  let acceptFilters;
  if (handoff) {
    const dataFilters={sport:'Sport',game:'Game',search:'Search',provider:'Source',source:'Source',venue:'Venue',
      book:'Venue',original_bookmaker_id:'Venue',market:'Market',family:'Market',calculation_status:'Calculation',
      pull:'Original pull',receipt:'Original raw response',event_id:'Source event',competition:'Competition',include_alternates:'Alternate lines',
      reference_scope:'Reference scope',max_age_minutes:'Maximum quote age'};
    if (handoff.has('scope') && !Object.hasOwn(gameScopes,handoff.get('scope'))) dataFilters.scope='Scope';
    const unsupported=Object.entries(dataFilters).filter(([key])=>handoff.get(key));
    if (unsupported.length) {
      const disclosure=node('fieldset',undefined,'campaign-fields campaign-handoff');
      disclosure.append(node('legend','Review filters from Data'),
        node('p','These filters apply to the Data view. Choose the markets and portfolios for this experiment below.'),
        pairs(Object.fromEntries(unsupported.map(([key,title])=>[title,handoff.get(key)]))));
      const acceptance=node('label','Use the experiment’s game scope and dates','campaign-check');
      acceptFilters=node('input');acceptFilters.type='checkbox';acceptFilters.required=true;
      acceptance.prepend(acceptFilters);disclosure.append(acceptance);fields.prepend(disclosure);
    }
  }
  function updateFields(){
    const isFixed=inputs.sizing_mode.value==='fixed_profit';
    fixed.hidden=fixed.disabled=!isFixed;
    kelly.hidden=kelly.disabled=isFixed&&!inputs.kelly_comparison.checked;
  }
  inputs.sizing_mode.onchange=inputs.kelly_comparison.onchange=updateFields;
  updateFields();
  let unrestricted=picks.map(input=>input.checked);
  selectionRule.onchange=()=>{
    const native=selectionRule.value===sideAndTotalRule.id;
    const limit=native||selectionRule.value===mainFirstRule.id;
    if (limit && !picks[0].disabled) unrestricted=picks.map(input=>input.checked);
    picks.forEach((input,i)=>{
      input.disabled=limit;
      input.checked=limit ? input.value==='best_venue' : unrestricted[i];
    });
    portfolioHelp.textContent=native ? sideAndTotalRule.description : limit
      ? `This rule saves at most one trade per game, across all markets and venues. ${mainFirstRule.description}`
      : 'Best venue keeps one qualifying venue per exact bet. Different lines stay separate.';
  };
  selectionRule.onchange();
  const scopeLabel=inputs.scope.querySelector('option[value="all-sports"]');
  function updateExecutionScope() {
    scopeLabel.textContent=execution.value===depthPolicy ? 'NCAAB public book pilot' : gameScopes['all-sports'];
    const allSportsDepth=[allSportsDepthPolicy,nativeDepthPolicy].includes(execution.value);
    prospective.parentElement.hidden=replayStart.parentElement.hidden=!allSportsDepth;
    prospective.required=allSportsDepth;
  }
  updateExecutionScope();
  execution.onchange=()=>{
    updateExecutionScope();
    if (!execution.value) return;
    inputs.scope.value='all-sports';
    const native=execution.value===nativeDepthPolicy;
    marketScope.value=native ? '' : mainSpreadsTotals;
    if (native||execution.value===allSportsDepthPolicy) {
      alternateOdds.value=native ? '' : '400';
      minimumStake.value='';
      if (number(inputs.minimum_ev.value)!==4) {
        inputs.minimum_ev.value='4';
        inputs.bucket_edges.value='4, 8, 15, 25';
      }
    } else if (!alternateOdds.value) alternateOdds.value='400';
    marketScope.onchange();
    inputs.sizing_mode.value='fixed_profit';
    inputs.target_profit_usd.value='25';
    inputs.kelly_comparison.checked=false;
    updateFields();
    selectionRule.value=native ? sideAndTotalRule.id : mainFirstRule.id;
    selectionRule.onchange();
  };
  const review=node('section',undefined,'campaign-review'), feedback=node('p');
  const reviewHeading=node('h3','Review experiment');
  reviewHeading.tabIndex=-1;
  review.setAttribute('aria-label','Review experiment');
  review.hidden=true;
  feedback.setAttribute('role','status');
  const next=node('button','Review'), back=node('button','Edit settings'), save=node('button','Save and run');
  next.type=save.type='submit';back.type='button';
  const actions=node('div',undefined,'workspace-links');
  actions.append(back,save);
  function build(){
    const body=Object.fromEntries(Object.entries(inputs).filter(([,input])=>!input.closest('fieldset:disabled'))
      .map(([key,input])=>[key,input.type==='checkbox' ? input.checked : input.value.trim()]));
    if(!body.name)throw Error('Enter an experiment name.');
    if(acceptFilters && !acceptFilters.checked)throw Error('Review which Data filters the experiment supports.');
    if(body.end_date<body.start_date)throw Error('Choose a last game date on or after the first.');
    if((Date.parse(body.end_date)-Date.parse(body.start_date))/86400000>=366)throw Error('Choose an experiment period of up to one year.');
    for(const key of ['minimum_ev','kelly_multiplier'])if(body[key]!=null)body[key]=decimalRate(body[key]);
    body.bucket_edges=body.bucket_edges.split(',').map(decimalRate);
    const boundaryPairs=body.bucket_edges.map(rational);
    if(body.bucket_edges.length>12 || body.bucket_edges[0]!==body.minimum_ev ||
       boundaryPairs.some(([a,b],i,pairs)=>i>0&&a*pairs[i-1][1]<=b*pairs[i-1][0])) {
      throw Error('Enter up to twelve increasing EV boundaries, beginning at the minimum EV.');
    }
    const oddsInputs=body.odds_bucket_edges.split(',').map(value=>value.trim());
    const oddsBoundaries=oddsInputs.map(Number);
    if (oddsInputs.length>12 || oddsInputs.some(value=>!/^\+?\d{1,9}$/.test(value)) ||
        oddsBoundaries.some((value,i)=>value<=(oddsBoundaries[i-1] ?? 100))) {
      throw Error('Enter one to twelve increasing whole-number odds boundaries above +100.');
    }
    const normalizedOdds=oddsBoundaries.map(String);
    if (normalizedOdds.join(',')===defaultOddsEdges.join(','))delete body.odds_bucket_edges;
    else body.odds_bucket_edges=normalizedOdds;
    if(number(body.minimum_ev)<=0)throw Error('Enter a positive minimum EV.');
    if(body.kelly_multiplier!=null&&!(number(body.kelly_multiplier)>0&&number(body.kelly_multiplier)<=1)) {
      throw Error('Enter a Kelly fraction greater than 0% and at most 100%.');
    }
    if(body.minimum_stake_usd==='')delete body.minimum_stake_usd;
    if(!body.portfolio_rule)delete body.portfolio_rule;
    if(!body.market_scope)delete body.market_scope;
    if(alternateOdds.disabled || !body.alternate_odds_below)delete body.alternate_odds_below;
    else {
      const odds=body.alternate_odds_below;
      if(!/^\+?\d{1,9}$/.test(odds) || Number(odds)<=100)throw Error('Enter alternate-line odds as a whole number above +100.');
      body.alternate_odds_below=String(Number(odds));
    }
    for(const [key,title] of [['target_profit_usd','win profit target'],['reference_bankroll_usd','reference bankroll'],
      ['minimum_stake_usd','minimum stake']]) {
      if(body[key]!=null && (!(number(body[key])>0) || !/^(\d+(\.\d+)?|\.\d+|\d+\/\d+)$/.test(body[key]))) {
        throw Error(`Enter a positive ${title}.`);
      }
    }
    body.portfolios=picks.filter(input=>input.checked).map(input=>input.value);
    if(!body.portfolios.length)throw Error('Choose at least one portfolio.');
    if(!body.depth_policy)delete body.depth_policy;
    const native=body.depth_policy===nativeDepthPolicy;
    const win25=body.scope==='all-sports'&&body.sizing_mode==='fixed_profit'&&
      number(body.target_profit_usd)===25&&!body.kelly_comparison;
    if(native&&(!win25||body.market_scope||body.minimum_stake_usd||number(body.minimum_ev)!==0.04||
       body.portfolio_rule!==sideAndTotalRule.id)) {
      throw Error('Official venue depth uses Win $25, 4% minimum EV, no minimum stake, and one side plus one total per game.');
    }
    if(!native&&body.depth_policy&&(!win25||body.market_scope!==mainSpreadsTotals||body.portfolio_rule!==mainFirstRule.id)) {
      throw Error('Public book depth requires Win $25, Spreads and totals, and one trade per game.');
    }
    if(native||body.depth_policy===allSportsDepthPolicy) {
      if(!validCutoff(body.prospective_start_at))throw Error('Enter the first eligible T−10 cutoff with a time zone.');
      if(body.retained_replay_start_at) {
        if(!validCutoff(body.retained_replay_start_at) || Date.parse(body.retained_replay_start_at)>=Date.parse(body.prospective_start_at)) {
          throw Error('Enter a retained T−10 cutoff with a time zone before scheduled capture starts.');
        }
      } else delete body.retained_replay_start_at;
      if(!native&&(body.alternate_odds_below!=='400' || body.minimum_stake_usd!=null || number(body.minimum_ev)!==0.04)) {
        throw Error('All-sports depth uses 4% minimum EV, no minimum stake, and alternates below +400.');
      }
    } else {
      delete body.prospective_start_at;
      delete body.retained_replay_start_at;
    }
    if(revision && config?.depth_policy===body.depth_policy)body.supersedes=revision;
    return body;
  }
  let reviewed;
  back.onclick=()=>{
    reviewed=null;review.hidden=true;fields.hidden=next.hidden=false;
    feedback.textContent='';inputs.name.focus();
  };
  form.onsubmit=async event=>{
    event.preventDefault();
    if(save.disabled)return;
    feedback.textContent='';
    try{
      if(!reviewed){
        const body=build();
        review.replaceChildren(reviewHeading,node('p',body.name),pairs(ruleSummary(body)),
          node('p','Elapsed dates replay automatically from retained evidence. Future dates wait for their capture windows. All results are paper only.'),actions);
        if (config && config.depth_policy!==body.depth_policy) {
          review.insertBefore(node('p','This saves a separate experiment alongside the original.'),actions);
        }
        reviewed=body;fields.hidden=next.hidden=true;review.hidden=false;
        reviewHeading.focus();
        return;
      }
      save.disabled=back.disabled=true;feedback.textContent='Saving experiment…';
      const value=await readJSON(API,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(reviewed)});
      location.href=options.afterSave ? options.afterSave(value,configuredPortfolio(reviewed,variant))
        : href(value.id,configuredPortfolio(reviewed,variant),{view:'weekly',mode:reviewed.sizing_mode});
    }catch(error){feedback.textContent=error.message;save.disabled=back.disabled=false;}
  };
  form.append(fields,next,review,feedback);panel.append(form);
  panel.append(options.backHref ? link(revision?'Back to experiment':'Back to experiments',options.backHref)
    : revision?link('Back to experiment',href(revision,variant,{...context,view:'weekly'}))
    :link('Back to experiments','/research?section=experiments'));
  root.append(panel);
}

export function readCampaign(id,variant,mode) {
  return readJSON(`${API}/${encodeURIComponent(id)}?`+new URLSearchParams({variant,...(mode ? {mode}: {})}))
    .then(data=>({...data,variant:data.variant||variant,mode:data.mode||data.config.sizing_mode||'kelly'}));
}

export function campaignDays(campaign) {
  if (!campaign) return [];
  const days=[], day=new Date(campaign.start_date+'T12:00:00Z'), end=new Date(campaign.end_date+'T12:00:00Z');
  while (day<=end) {
    days.push(day.toISOString().slice(0,10));
    day.setUTCDate(day.getUTCDate()+1);
  }
  return days;
}

function campaignHeader(data,period,portfolioHref,modeHref) {
  const {config,variant,mode}=data;
  const heading=card(config.name);
  heading.classList.add('paper-workbench-header');
  const scope=config.scope==='all-sports' ? gameScopes[config.scope] : 'Men’s D1 vs. D1';
  heading.append(node('p',`${config.start_date}–${config.end_date} Eastern · ${scope} · ${sizingTitle(config,mode)} · Paper experiment`,'workspace-caption'));
  const controls=node('div',undefined,'results-controls');
  controls.append(period);
  const sizing=workbenchSizing(config,data.available_modes || configuredModes(config),mode,modeHref);
  if(sizing)controls.append(sizing);
  const portfolios=node('nav',undefined,'workspace-variant');
  portfolios.setAttribute('aria-label','Paper portfolios');
  for(const key of config.portfolios || allPortfolios){
    const a=link(titles[key],portfolioHref(key),'research-button');
    if(key===variant)a.setAttribute('aria-current','true');
    portfolios.append(a);
  }
  controls.append(portfolios);
  heading.append(controls);
  return heading;
}

const dayStatus={
  scheduled:'Scheduled',
  replay_queued:'Replay queued',
  replaying:'Replaying retained evidence',
  waiting_for_evidence:'Waiting for capture evidence',
  deferred_for_capture:'Waiting for T−10 capture',
  no_usable_capture:'Missing usable T−10 evidence',
  no_selected_tickets:'Valid zero-trade result',
  awaiting_results:'Awaiting sporting results',
  partially_graded:'Partially graded',
  graded:'Graded',
  collecting:'Capture in progress',
  unresolved:'Grading unresolved',
  published:'Replay published',
};

function statusText(day) {
  if(day.replay_state==='replaying') {
    const prior=dayStatus[day.result_state] || (day.result_pending ? 'Grading update pending' : null);
    return [dayStatus.replaying,prior,day.capture_state==='partial' ? 'Partial T−10 coverage' : null].filter(Boolean).join(' · ');
  }
  if(day.error) return 'Replay failed';
  return [dayStatus[day.result_state] || dayStatus[day.replay_state] || dayStatus[day.state] || label(day.state),
    day.capture_state==='partial' ? 'Partial T−10 coverage' : null,
    day.result_pending ? 'Grading update pending' : null, day.retrospective ? 'Retrospective replay' : null].filter(Boolean).join(' · ');
}

export function comparisonCounts(counts) {
  return {
    'Qualify in both modes':count(counts.jointly_qualifying_quotes),
    'Qualify only at fixed profit':count(counts.fixed_profit_only_qualifying_quotes),
    'Qualify only at Kelly size':count(counts.kelly_only_qualifying_quotes),
    'Selected in both modes':count(counts.jointly_selected_quotes),
    'Selected only at fixed profit':count(counts.fixed_profit_only_selected_quotes),
    'Selected only at Kelly size':count(counts.kelly_only_selected_quotes),
    'Best venue changes':count(counts.venue_changes),
  };
}

export function renderScheduledDay(root,data,day,{daily,weekly,dayHref,portfolioHref,modeHref,editHref}) {
  const snapshot=JSON.stringify(day), previous=rendered.get(root);
  if(previous?.heading===root.firstElementChild&&previous.snapshot===snapshot)return;
  const heading=campaignHeader(data,workbenchPeriod(daily,weekly,'daily'),portfolioHref,modeHref);
  const dateLabel=node('label','Game date (Eastern)'), select=node('select');
  select.append(...data.days.map(entry=>new Option(entry.date,entry.date)));
  select.value=day.date;
  select.onchange=()=>dayHref(select.value);
  dateLabel.append(select);
  const form=node('div',undefined,'workspace-form');
  form.append(dateLabel);
  heading.querySelector('.results-controls').append(form);
  const notice=node('div',undefined,'workspace-notice results-status');
  notice.setAttribute('role','status');
  const replaying=['replay_queued','replaying'].includes(day.replay_state);
  notice.append(node('strong',statusText(day)),
    node('p',replaying ? 'Paper financials appear after the retained-evidence replay and grading.'
      : day.error || 'Awaiting retained capture evidence. Paper financials are unavailable.'),
    ...(day.next_check_at ? [node('p',`Next evidence check ${time(day.next_check_at)}`)] : []));
  const actions=node('div',undefined,'workspace-links');
  if (data.config.scope!=='all-sports') actions.append(link('Daily coverage and issue decisions','/data?'+new URLSearchParams({
    evidence:'mens-d1',scope:'mens-d1',date:day.date,variant:data.variant,
  })+'#mens-d1-issues'));
  actions.append(link('Edit as a new version',editHref,'research-button'));
  heading.append(notice,actions);
  root.replaceChildren(heading);
  rendered.set(root,{heading,snapshot});
}

export function renderCampaign(root,data,{edit=false,daily,weekly,dayHref,portfolioHref,modeHref,editHref,context}={}){
  const {id,variant,config,mode,weekly:weekData}=data;
  if(edit){root.replaceChildren();campaignForm(root,config,id,variant,context);return;}
  const snapshot=JSON.stringify(data), previous=rendered.get(root);
  if(previous?.heading===root.firstElementChild&&previous.snapshot===snapshot)return;
  const qualityOpened=root.querySelector('.paper-quality')?.open;
  root.replaceChildren();
  const heading=campaignHeader(data,workbenchPeriod(daily,weekly,'weekly'),portfolioHref,modeHref);
  const policy=node('details');
  policy.append(node('summary','Experiment rules'),pairs(ruleSummary(config)));
  heading.append(policy);
  const actions=node('div',undefined,'workspace-links');
  actions.append(link('Export daily, weekly and EV analysis',`${API}/${id}?`+new URLSearchParams({variant,mode,export:'1'})),
    config.scope==='all-sports' ? link('Collection controls','/admin?section=operations') : link('Collection and results jobs','/admin?section=operations#mens-d1-jobs'));
  if(config.supersedes)actions.append(link('Open previous experiment version',href(config.supersedes,variant)));
  const revise=node('button','Edit as a new version');
  revise.onclick=()=>{location.href=editHref;};
  actions.append(revise);heading.append(actions);root.append(heading);
  rendered.set(root,{heading,snapshot});
  const week=card('Week / experiment total');week.append(node('p',`${data.reported_days} of ${data.days.length} daily reports available. Pending days and ungraded trades are not zero-result days. Only the latest run for each day is counted.`));
  const s=weekData?.summary, available=Boolean(s&&data.reported_days>0);
  week.append(pairs({'Modeled P/L':available?money(s.pnl_usd):'Pending','ROI on graded stake':available?pct(s.roi):'Pending','Total staked':available?money(s.stake_usd):'Pending','Expected profit':available?money(s.expected_profit_usd):'Pending','Tickets':available?count(s.tickets):'Pending','Ungraded stake':available?money(s.unresolved_stake_usd):'Pending'},'workspace-stats'));
  if(data.days.some(d=>d.result_pending||d.error))week.append(node('p','Some reports are updating. Totals use the last published results shown for each day.'));
  week.append(table(headers,[available?summaryRows(s):Array(headers.length).fill('Pending')]));
  const quality=available&&qualityComparison(weekData.quality);
  if(quality){quality.open=Boolean(qualityOpened);week.append(quality);}
  root.append(week);
  if(data.comparison) {
    const comparison=card('Win profit and Kelly comparison');
    comparison.append(node('p','Counts use dates with both replays available and match the same frozen quotes and exact bets.'),pairs(comparisonCounts(data.comparison)));
    root.append(comparison);
  }
  const days=card('Daily results');days.append(table(['Game date','Recording / results','Next evidence check','Frozen / rebuilt / missing / pending',...headers],data.days.map(day=>{
    const c=day.captures||{}, dateCell=node('div');
    dateCell.append(link(day.date,dayHref(day.date,day.run_id)));
    const older=(day.snapshots||[]).filter(snapshot=>snapshot.id!==day.run_id);
    if(older.length){
      const history=node('details'), revisions=node('ul');
      history.append(node('summary',`Previous snapshots (${count(older.length)})`),revisions);
      for(const snapshot of older){
        const item=node('li');item.append(link(`${time(snapshot.recorded_at)} · ${snapshot.id.slice(0,12)}`,dayHref(day.date,snapshot.id)));revisions.append(item);
      }
      dateCell.append(history);
    }
    const description=day.error && day.replay_state!=='replaying'
      ? 'Replay failed. The next scheduled check will retry.' : statusText(day);
    const financials=day.analysis?summaryRows(day.analysis.summary):Array(headers.length).fill(day.result_state==='no_usable_capture'?'Unavailable':'Pending');
    return [dateCell,description,day.next_check_at?time(day.next_check_at):'—',
      day.captures?`${c.captured||0} / ${c.reconstructed||0} / ${(c.missed||0)+(c.failed||0)+(c.refused||0)+(c.no_task||0)} / ${(c.pending||0)+(c.claimed||0)}`:'Awaiting evidence', ...financials];
  })));root.append(days);
  if(!available)return;
  const buckets=card('EV buckets');buckets.append(node('p','Non-overlapping buckets use unrounded screening EV. They partition the selected portfolio; percentages have no gaps.'));
  buckets.append(table(['Screening EV',...headers],weekData.buckets.map(b=>[band(b),...summaryRows(b.summary)])));root.append(buckets);
  const thresholds=card('What if the minimum EV changed?');thresholds.append(node('p','Separate counterfactual screens over the same retained opportunities. Each minimum reselects the best qualifying venue where applicable. Rows overlap and must not be added together.'));
  thresholds.append(table(['Minimum EV',...headers],weekData.thresholds.map(b=>[`≥${percent(b.minimum)}%`,...summaryRows(b.summary)])));root.append(thresholds);
  const comparisons=card('EV comparisons by day');
  for(const day of data.days.filter(d=>d.analysis)){
    comparisons.append(node('h3',day.date),
      table(['EV bucket',...headers],day.analysis.buckets.map(b=>[band(b),...summaryRows(b.summary)])),
      table(['Minimum EV',...headers],day.analysis.thresholds.map(b=>[`≥${percent(b.minimum)}%`,...summaryRows(b.summary)])));
  }
  root.append(comparisons);
  root.append(node('p','Modeled results assume recorded fee and quoted-size inputs. Full-slate and market completeness can remain unknown; each daily report shows missing captures and sources. Result corrections update the daily and weekly views automatically.'));
}
