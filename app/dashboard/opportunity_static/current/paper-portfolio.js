// All amounts, rankings and comparable populations come from the same frozen report.
import {count,link,node,pct,stack,table,usd} from './workspace-ui.js';
import {number,readable,selection,venue} from './workspace-format.js';
import {closingDetail,closingLabel,closingReport} from './sportsbook-close.js';
import {performanceFigure} from './experiment-analysis.js';

const missing='Unavailable';
const money=value=>number(value)==null?missing:usd(value);
const positive=value=>number(value)>0?'+':'';
const profit=value=>positive(value)+money(value);
const rate=value=>positive(value)+pct(value);
const cents=value=>number(value)==null?missing:(number(value)*100).toLocaleString('en-US',{maximumFractionDigits:5})+'¢';
const contracts=value=>number(value)?.toLocaleString('en-US',{maximumFractionDigits:6})??missing;
const note=text=>node('p',text,'experiment-note');
const date=new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',month:'short',day:'numeric',hour:'numeric',minute:'2-digit'});
const at=value=>value?date.format(new Date(value)):missing;
const pick=row=>selection(row).replace(' -',' −');
const status=row=>({pending:'Pending',unresolved:'Unresolved',win:'Win',loss:'Loss',push:'Push',void:'Void'})[row.grade_state]||'Unresolved';
const score=row=>row.grade_away_score!=null&&row.grade_home_score!=null?row.grade_away_score+'–'+row.grade_home_score:missing;
const ev=(row,stage)=>{
  if (stage==='execution'&&row.missing_terms) return missing;
  const rounded=row[stage+'_modeled_net_ev_pct'];
  return rounded==null?rate(row[stage+'_modeled_net_ev']):positive(rounded)+rounded+'%';
};

function figures(values) {
  const list=node('dl',undefined,'portfolio-figures');
  for (const [name,value] of values) {
    const pair=node('div');
    pair.append(node('dt',name),node('dd',value));
    list.append(pair);
  }
  return list;
}

function path(row,{when,title,inspect},close) {
  const panel=node('div',undefined,'portfolio-details');
  const steps=node('ol',undefined,'portfolio-path');
  const step=(name,time,...values)=>{
    const li=node('li');
    li.append(node('strong',name));
    if (time!==undefined) li.append(node('small',when(time)));
    li.append(...values.map(value=>node('span',value)));
    steps.append(li);
  };
  const book=row.checked_reference_book?venue(row.checked_reference_book):missing;
  const available=(row.execution_availability_is_lower_bound?'≥ ':'')+contracts(row.execution_available_native_quantity);
  step('Detected',row.detected_at,ev(row,'original')+' EV · '+cents(row.original_best_price)+' ask');
  step('Verified',row.persisted_at,ev(row,'checked')+' EV · '+cents(row.checked_best_price)+' ask',
    book+' · '+pct(row.checked_fair_probability)+' fair chance');
  step('Execution check',row.execution_received_at,cents(row.execution_best_price)+' ask · '+available+' eligible contracts',
    'New request · '+when(row.execution_requested_at));
  step('Simulated fill',row.paper_finished_at,ev(row,'execution')+' EV · '+cents(row.execution_modeled_average_price)+' average',
    contracts(row.execution_modeled_native_quantity)+' contracts');
  const reason=row.grade_reason?title(row.grade_reason):row.grade_state==='pending'?'Awaiting a matching result':missing;
  const observed=row.grade_state==='pending'&&!row.grade_observed_at?undefined:row.grade_observed_at;
  step('Grade · '+status(row),observed,reason,...(score(row)===missing?[]:['Away–home · '+score(row)]));
  const inspectButton=node('button','Inspect evidence #'+row.id);
  inspectButton.type='button';
  inspectButton.onclick=()=>inspect(inspectButton,row);
  panel.append(steps,figures([
    ['Posted odds',row.execution_posted_odds??missing],['After-fee odds',row.execution_effective_odds??missing],
    ['Modeled fees',money(row.execution_modeled_fee_usd)],['Profit if won',profit(row.execution_modeled_win_profit_usd)],
    ['Expected profit',row.missing_terms?missing:profit(row.execution_modeled_expected_profit_usd)],
  ]),closingDetail(close),inspectButton);
  return panel;
}

function measure(label,value) {
  const part=node('span',undefined,'study-metric');
  part.append(node('small',label),node('strong',value));
  if (value===missing) part.classList.add('portfolio-missing');
  return part;
}

function trade(row,settled,tools,close) {
  const item=node('details',undefined,'study-pick portfolio-trade');
  item.dataset.trade=row.id;
  const summary=node('summary');
  const heading=node('span',undefined,'study-pick-name');
  heading.append(node('strong',pick(row)),node('small',[row.game||missing,row.league||missing].join(' · ')),
    node('small',tools.title(row.period)+' '+readable(row.family)+' · Starts '+at(row.kickoff)));
  if (row.game_trades>1) heading.append(node('small',count(row.game_trades)+' trades in game'));
  heading.append(node('small',closingLabel(close),'trade-close'));
  const entry=node('span',undefined,'portfolio-entry');
  entry.append(node('strong',tools.title(row.venue)),node('small','Filled '+at(row.paper_finished_at)),
    node('small',status(row)+(settled?' · '+score(row):''),row.grade_state==='unresolved'?'study-warning':''));
  summary.append(heading,entry,measure('Entry',cents(row.execution_modeled_average_price)),
    measure('Stake',row.missing_terms?missing:money(row.execution_modeled_stake_usd)),measure('EV at fill',ev(row,'execution')),
    measure('Expected',row.missing_terms?missing:profit(row.execution_modeled_expected_profit_usd)));
  if (settled) {
    const decisive=['win','loss'].includes(row.grade_state);
    summary.append(measure('Actual',decisive?profit(row.grade_pnl_usd):'Excluded'),
      measure('Difference',decisive?profit(row.grade_difference_usd):'Excluded'));
  }
  if (row.missing_terms) heading.append(node('small','Missing execution evidence','study-warning'));
  item.append(summary);
  item.ontoggle=()=>{
    if (item.open&&item.childElementCount===1) item.append(path(row,tools,close));
  };
  return item;
}

function toolsBar(data,scope,panel,sort,{url,api,choose,navigate,title}) {
  const bar=node('div',undefined,'portfolio-tools');
  const filters=node('details');
  const form=node('form',undefined,'experiment-filters');
  const field=node('label','Search trades');
  const search=node('input');
  search.type='search';
  search.maxLength=200;
  search.placeholder='Game, selection or result';
  search.value=scope.search||'';
  const icon=node('span',undefined,'control-search');
  icon.append(search);
  field.append(icon);
  const exchange=choose('Exchange',[['','All exchanges'],...data.settings.venues.map(key=>[key,title(key)])],scope.venue);
  const order=choose('Sort by',[['newest','Latest fill'],['kickoff','Game start'],['ev','Highest EV'],['stake','Largest stake']],sort||'newest');
  const target={...scope,panel};
  if (sort) target.sort=sort;
  form.append(field,exchange.label,order.label,node('button','Apply','control-primary'),link('Reset',url({run:scope.run,panel})));
  form.onsubmit=event=>{
    event.preventDefault();
    const next={...target,view:'availability',sort:order.select.value};
    delete next.search;
    delete next.venue;
    if (search.value.trim()) next.search=search.value.trim();
    if (exchange.select.value) next.venue=exchange.select.value;
    navigate(next);
  };
  filters.append(node('summary','Filter & sort'),form);
  bar.append(filters,node('small','After-fee EV · Eastern time'));
  const page=data.page;
  const pinned={...target,through:data.through};
  if (page>1) bar.append(link('Previous',url({...pinned,page:page-1})));
  if (page>1||data.paper.portfolio[panel].has_next) bar.append(node('span','Page '+count(page)));
  if (data.paper.portfolio[panel].has_next) bar.append(link('Next',url({...pinned,page:page+1})));
  if (data.paper.portfolio[panel].count) {
    const query=new URLSearchParams({...scope,through:data.through,export:'1',portfolio:panel});
    bar.append(link('Export CSV',api+'?'+query));
  }
  return bar;
}

function coverage({active,settled,performance}) {
  const result=note(count(active.pending)+' pending · '+count(active.unresolved)+' unresolved · ');
  result.append(!settled.count?'No graded results':
    count(performance.wins)+' won · '+count(performance.losses)+' lost · '+count(settled.pushes)+' pushed · '+count(settled.voids)+' voided');
  return result;
}

export function tradeList(data,panel,scope,sort,tools) {
  const portfolio=data.paper.portfolio;
  const list=portfolio[panel];
  const settled=panel==='settled';
  const head=node('div');
  if (settled) {
    head.append(node('h3','Settled trades · '+count(list.count)),coverage(portfolio),
      note('Scores show away–home. Difference is actual minus expected. Pushes and voids are excluded from performance.'));
  } else {
    head.append(figures([['Active trades',count(list.count)],['Games',count(list.games)],
      ['Stake incl. fees',money(list.staked_usd)],['Weighted EV',rate(list.expected_roi)],['Expected profit',profit(list.expected_usd)]]),
      coverage(portfolio));
  }
  if (list.missing_terms) head.append(node('p',count(list.missing_terms)+' with missing execution evidence. Review the saved terms.','study-warning'));
  const rows=node('div',undefined,settled?'portfolio-rows settled':'portfolio-rows');
  if (!list.rows.length) {
    const empty=list.count?'No trades on this page.':settled?'No settled trades yet.':
      data.paper.run_filled?'No active trades.':'No simulated purchases yet.';
    rows.append(node('h3',empty),note(settled?'A matching result is required, even after kickoff.':
      'Only simulated fills appear here. Review checks and missed trades in Opportunities.'));
  } else {
    rows.append(...list.rows.map(row=>trade(row,settled,tools,data.closing?.trades[row.id])));
  }
  const basis=note('Entry is the average price. Expected profit uses the verified probability and $25 net-win sizing. Weighted EV divides total expected profit by stake including fees.');
  if (list.count) basis.append(' CSV includes all matching '+panel+' trades through #'+data.through+'. Grades can change before export.');
  return [head,toolsBar(data,scope,panel,sort,tools),rows,basis];
}

function comparison(name,groups,title) {
  const segment=node('section',undefined,'experiment-section');
  const rows=Object.entries(groups).map(([label,g])=>[
    title(label),count(g.count),count(g.games),money(g.staked_usd),profit(g.expected_usd),
    profit(g.pnl_usd),profit(g.difference_usd),rate(g.expected_roi),rate(g.actual_roi),
  ]);
  segment.append(node('h3',name),table([name,'Trades','Games','Stake','Expected','Actual','Difference','Expected return','Actual return'],rows));
  return segment;
}

export function performanceReport(portfolio,signal,title,closing) {
  const {performance:p,active,settled}=portfolio;
  const head=node('div');
  if (closing) head.append(closingReport(closing,p));
  head.append(node('h3',count(p.count)+' of '+count(active.count+settled.count)+(active.count+settled.count===1?' trade':' trades')+' compared'),coverage(portfolio));
  if (!p.count) return [head,node('strong','No matching wins or losses yet.'),
    note('Expected and actual profit will appear together when a matching score settles a trade. Open expectations are in Active trades.')];
  head.append(figures([['Graded stake',money(p.staked_usd)],['Expected profit',profit(p.expected_usd)],
    ['Actual profit',profit(p.pnl_usd)],['Difference',profit(p.difference_usd)],['Win rate',pct(p.win_rate)]]),
    node('p',count(p.games)+(p.games===1?' game':' games')+' · Most trades in a game · '+count(p.max_per_game)),
    node('p',rate(p.expected_roi)+' expected return · '+rate(p.actual_roi)+' actual return'),
    note('Both returns use the same stake including fees for wins and losses. Difference is actual minus expected. Trades in one game can share risk.'));
  const chart=performanceFigure({trade:p.series.map((item,i)=>({at:item.paper_finished_at,trades:i+1,
    actual_pnl_usd:item.pnl_usd,expected_pnl_usd:item.expected_usd}))});
  signal.addEventListener('abort',chart.close,{once:true});
  const values=node('details',undefined,'portfolio-values');
  values.append(node('summary','Cumulative values'),table(['Trade in fill order','Selection','Expected','Actual'],
    p.series.map((item,i)=>[stack((i+1)+' · #'+item.id,at(item.paper_finished_at)+' ET'),
      stack(pick(item),item.game+' · '+title(item.venue)),profit(item.expected_usd),profit(item.pnl_usd)])));
  return [head,chart.figure,values,...[['venue','Exchange'],['league','League'],['family','Market']].map(
    ([key,label])=>comparison(label,p.breakdowns[key],title))];
}
