// All amounts, rankings and comparable populations come from the same frozen report.
import {count,link,node,pct,stack,table,money} from './workspace-ui.js';
import {number,selection} from './workspace-format.js';
import {observation,reader} from './paper-reader.js';
import {performanceFigure} from './paper-chart.js';

const missing='Unavailable';
const positive=value=>number(value)>0?'+':'';
const profit=value=>positive(value)+money(value);
const rate=value=>positive(value)+pct(value);
const note=text=>node('p',text,'experiment-note');
const date=new Intl.DateTimeFormat('en-US',{timeZone:'UTC',month:'short',day:'numeric',hour:'numeric',minute:'2-digit'});
const at=value=>value?date.format(new Date(value)):missing;
const pick=row=>selection(row).replace(' -',' −');
function figures(values) {
  const list=node('dl',undefined,'portfolio-figures');
  for (const [name,value] of values) {
    const pair=node('div');
    pair.append(node('dt',name),node('dd',value));
    list.append(pair);
  }
  return list;
}

function toolsBar(data,scope,panel,sort,{url,download,choose,navigate,title}) {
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
  form.append(field,exchange.label,order.label,node('button','Apply','control-primary'),link('Reset',url({panel})));
  form.onsubmit=event=>{
    event.preventDefault();
    const next={...target,sort:order.select.value};
    delete next.search;
    delete next.venue;
    if (search.value.trim()) next.search=search.value.trim();
    if (exchange.select.value) next.venue=exchange.select.value;
    navigate(next);
  };
  filters.append(node('summary','Filter & sort'),form);
  bar.append(filters,node('small','American odds · After-fee EV · '+'UTC'));
  const page=data.page;
  const pinned={...target};
  if (page>1) bar.append(link('Previous',url({...pinned,page:page-1})));
  if (page>1||data.paper.portfolio[panel].has_next) bar.append(node('span','Page '+count(page)));
  if (data.paper.portfolio[panel].has_next) bar.append(link('Next',url({...pinned,page:page+1})));
  if (data.paper.portfolio[panel].count) {
    bar.append(link('Export CSV',download({portfolio:panel})));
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
      note('Scores away–home · Difference = actual − expected · Pushes and voids excluded from performance.'));
  } else {
    if (list.count) {
      const metrics=[['Active trades',count(list.count)],['Games',count(list.games)]];
      if (!list.missing_terms) metrics.push(['Stake incl. fees',money(list.staked_usd)],
        ['Weighted EV',rate(list.expected_roi)],['Expected profit',profit(list.expected_usd)]);
      head.append(figures(metrics));
    }
    head.append(coverage(portfolio));
  }
  if (list.missing_terms) {
    const reason=count(list.missing_terms)+(list.missing_terms===1?' trade lacks':' trades lack')+' execution evidence.';
    head.append(node('p',reason+(settled?'':' Portfolio totals are incomplete.'),'study-warning'));
  }
  const rows=node('div',undefined,settled?'portfolio-rows settled':'portfolio-rows');
  if (!list.rows.length) {
    const empty=list.count?'No trades on this page.':scope.search||scope.venue||scope.cohort?'No matching trades.':settled?'No settled trades yet.':
      data.paper.run_filled?'No active trades.':'No simulated purchases yet.';
    rows.append(node('h3',empty));
  } else {
    rows.append(reader(list.rows.map(row=>observation(row,tools)),tools,settled?'Settled':'Active'));
  }
  const parts=[head,toolsBar(data,scope,panel,sort,tools),rows];

  return parts;
}

function comparison(name,groups,title,href) {
  const segment=node('section',undefined,'experiment-section');
  const rows=Object.entries(groups).map(([label,g])=>[
    href?link(title(label),href(label)):title(label),count(g.count),count(g.games),money(g.staked_usd),profit(g.expected_usd),
    profit(g.pnl_usd),profit(g.difference_usd),rate(g.expected_roi),rate(g.actual_roi),
  ]);
  segment.setAttribute('aria-label',name);
  segment.append(table([name,'Trades','Games','Stake','Expected','Actual','Difference','Expected return','Actual return'],rows));
  return segment;
}

export function performanceReport(data,signal,tools,scope) {
  const {url,title,choose}=tools;
  const portfolio=data.paper.portfolio;
  const {performance:p,active,settled}=portfolio;
  const head=node('div');
  head.append(node('h3',count(p.count)+' of '+count(active.count+settled.count)+(active.count+settled.count===1?' trade':' trades')+' compared'),coverage(portfolio));
  if (!p.count) return [head,node('strong','No matching wins or losses yet.')];
  head.className='results-summary';
  const pp=p.actual_roi==null||p.expected_roi==null?null:100*(number(p.actual_roi)-number(p.expected_roi));
  head.append(figures([['Settled in comparison',count(p.count)],['Games',count(p.games)],['Graded stake',money(p.staked_usd)],
    ['Expected profit',profit(p.expected_usd)],['Actual profit',profit(p.pnl_usd)]]),
    table(['Measure','Actual','Expected','Difference'],[
      ['Profit',profit(p.pnl_usd),profit(p.expected_usd),profit(p.difference_usd)],
      ['Return',rate(p.actual_roi),rate(p.expected_roi),pp==null?missing:positive(pp)+pp.toFixed(2)+' pp']]),
    note('Win rate '+pct(p.win_rate)+(p.max_per_game>1?' · Peak of '+count(p.max_per_game)+' trades in one game · Shared risk within games':'')));
  const parts=[head];
  if (p.count===1&&p.single) {
    const record=observation(p.single,tools);
    parts.push(reader([record],{...tools,selected:tools.selected||record.key},'Settled trade'));
  }
  if (p.count>1) {
    const chart=performanceFigure({trade:p.series.map((item,i)=>({at:item.paper_finished_at,trades:i+1,
      actual_pnl_usd:item.pnl_usd,expected_pnl_usd:item.expected_usd}))});
    signal.addEventListener('abort',chart.close,{once:true});
    const values=node('details',undefined,'portfolio-values');
    values.append(node('summary','Cumulative values'),table(['Trade in fill order','Selection','Expected','Actual'],
      p.series.map((item,i)=>[stack(String(i+1),at(item.paper_finished_at)+' '+'UTC'),
        link(pick(item)+' · '+item.game+' · '+title(item.venue),url({...scope,panel:'settled',selected:item.id})),profit(item.expected_usd),profit(item.pnl_usd)])));
    parts.push(chart.figure,values);
  }
  const options=[['venue','Exchange'],['league','League'],['family','Market'],['ev_band','Entry EV'],['lead','Time to start']]
    .filter(([key])=>p.breakdowns[key]);
  const group=choose('Breakdown',options,'venue');
  const breakdown=node('div',undefined,'result-breakdown');
  const render=()=>{
    const key=group.select.value;
    const label=group.select.selectedOptions[0].textContent;
    const href=band=>url({...scope,panel:'settled',cohort:key,band});
    breakdown.replaceChildren(comparison(label,p.breakdowns[key],title,scope.cohort&&scope.cohort!==key?null:href));
  };
  group.select.onchange=render;
  render();
  const methods=node('details');
  methods.append(node('summary','How results are compared'),
    note('Only matching wins and losses count. Both returns divide profit by the same all-in stake, including fees. Difference = actual − expected. Expected profit uses the verified probability and frozen execution cashflows. A small sample cannot establish profitability.'),
    note('Entry EV uses the exact execution ratio before rounding. Each band includes its lower bound.'),note(data.measurements?
      'Minutes from fill to the earlier recorded start. Each band includes its upper bound only. Missing times are unknown.':
      'Hours from fill to scheduled start. Each band includes its lower bound.'));
  return [...parts,group.label,breakdown,methods];
}
