// Rates arrive in percentage units. Preserve nulls and the server's full-precision verdicts.
import {node,table,usd,pct} from './workspace-ui.js';
import {fairOdds,venue,selection,percent,number,dateTime} from './workspace-format.js';

const labels={
  awaiting:'Awaiting kickoff',missing_line:'Missing exact sportsbook line',
  insufficient_books:'Insufficient trusted sportsbooks',stale:'Stale sportsbook information',
  timing:'Invalid or uncertain timing',rejected:'Rejected sportsbook update',
  invalid_terms:'Trade terms unverified',unavailable:'Evidence unavailable',
};
const exchange=id=>['polymarket','polymarket_us'].includes(id)?'Polymarket US':venue(id);
const reason=status=>labels[status]||labels.unavailable;
const rate=value=>percent(value)||'Unavailable';
const change=value=>rate(value).replaceAll('%',' pp');
const share=(n,d)=>d?pct(n/d):'Unavailable';
const age=s=>s==null?'Unavailable':Math.floor(s/60)+'m '+Math.floor(s%60)+'s';
const note=text=>node('p',text,'experiment-note');
const percentage=p=>number(p)==null?'Unavailable':number(p).toFixed(2)+'%';
// Book maps use percentage units. The selected close also has an exact fraction.
const bookOdds=p=>fairOdds(p,100n)??'Unavailable';
const closeOdds=t=>fairOdds(t.probability_exact)??bookOdds(t.probability_pct);
const books=map=>Object.entries(map).map(([book,p])=>venue(book)+' '+bookOdds(p)).join(' · ')||'Unavailable';

export function closingLabel(t) {
  return 'Sportsbook close · '+(t?.status==='available'?closeOdds(t)+' fair · EV '+rate(t.close_pct)+' ('+change(t.change_pp)+')':reason(t?.status));
}

export function closingDetail(t) {
  const body=node('div',undefined,'trade-benchmark');
  body.append(node('strong',closingLabel(t)));
  if (t?.status!=='available'&&Object.keys(t?.entry_books||{}).length) {
    body.append(note('Fair odds at entry · '+books(t.entry_books)));
  }
  if (t?.status==='available') {
    body.append(note((t.positive?'Beat the close':'Did not beat the close')+' · '+
      (t.improved?'Improved':number(t.change_pp)<0?'Deteriorated':'Unchanged')+' · '+
      (t.threshold?'Met the 3% rule':'Below the 3% rule')),
      note(venue(t.book)+' · Fair odds '+closeOdds(t)+' · Oldest contributing price '+age(t.age_seconds)+' before kickoff'),
      note('Fair odds at entry · '+books(t.entry_books)),note('Fair odds at close · '+books(t.books)),
      note((t.books_changed?'Contributing books changed':'Same contributing books')+
        (t.common_book_change_pp==null?'':' · Change in lowest fair probability across shared books '+change(t.common_book_change_pp))),
      note('Oldest source '+dateTime(t.source_at)+' · Received '+dateTime(t.received_at)+' · Cutoff '+dateTime(t.cutoff)));
  } else if (t?.status==='stale') {
    body.append(note('Fewer than two complete pairs passed the 15-minute source age check at kickoff.'));
  }
  return body;
}

function draw(name,attributes,text) {
  const el=document.createElementNS('http://www.w3.org/2000/svg',name);
  for (const [key,value] of Object.entries(attributes)) el.setAttribute(key,value);
  if (text!=null) el.textContent=text;
  return el;
}

function scatter(points) {
  const figure=node('figure',undefined,'closing-plot');
  const heading=node('figcaption','Entry vs. closing EV · '+points.length+' matched');
  const svg=draw('svg',{viewBox:'0 0 360 254',role:'img','aria-label':'Entry EV horizontally and closing EV vertically. Above the dashed line means EV improved. Exact purchases follow.'});
  const values=points.flatMap(([,t])=>[Number(t.entry_pct),Number(t.close_pct)]);
  const low=Math.floor(Math.min(0,...values)/5)*5;
  const high=Math.ceil(Math.max(5,...values)/5)*5;
  const x=n=>50+286*(n-low)/(high-low);
  const y=n=>204-174*(n-low)/(high-low);
  svg.append(draw('text',{x:50,y:15},'Closing EV'),draw('text',{x:193,y:248,'text-anchor':'middle'},'Entry EV'));
  const ticks=new Set([low,0,high]);
  for (const n of ticks) {
    svg.append(draw('line',{x1:50,x2:336,y1:y(n),y2:y(n)}),
      draw('line',{x1:x(n),x2:x(n),y1:30,y2:204}),
      draw('text',{x:44,y:y(n)+4,'text-anchor':'end'},n+'%'),
      draw('text',{x:x(n),y:222,'text-anchor':'middle'},n+'%'));
  }
  svg.append(draw('line',{x1:x(low),y1:y(low),x2:x(high),y2:y(high),class:'equal'}));
  for (const [id,t] of points) {
    const cx=x(Number(t.entry_pct)),cy=y(Number(t.close_pct));
    const point=t.venue==='kalshi'?draw('circle',{cx,cy,r:4}):draw('rect',{x:cx-4,y:cy-4,width:8,height:8});
    point.append(draw('title',{},'#'+id+' · '+t.game+' · '+rate(t.entry_pct)+' to '+rate(t.close_pct)));
    svg.append(point);
  }
  figure.append(heading,svg,note('● Kalshi   ■ Polymarket US · Above the dashed line means EV improved. Points can overlap.'));
  return figure;
}

function disclosure(label,content) {
  const detail=node('details',undefined,'closing-details');
  detail.append(node('summary',label),content);
  return detail;
}

export function closingReport(c) {
  const box=node('section',undefined,'closing-report');
  const stats=node('dl',undefined,'portfolio-figures');
  for (const [label,value,n] of [
    ['Average entry EV',rate(c.entry_pct)],
    ['Average closing EV',rate(c.close_pct)],
    ['Beat the close',share(c.positive,c.matched),c.positive+' of '+c.matched+' positive'],
  ]) {
    const item=node('div');
    item.append(node('dt',label),node('dd',value));
    if (n) item.append(node('small',n));
    stats.append(item);
  }
  const points=Object.entries(c.trades).filter(([,t])=>t.status==='available');
  box.append(node('h3','Sportsbook benchmark'));
  if (c.matched) box.append(stats);
  const grid=node('div',undefined,'closing-grid');
  const text=node('div');
  text.append(node('strong',c.elapsed?c.matched+' of '+c.elapsed+' past kickoff matched · '+percentage(c.coverage_pct):'Closing EV unavailable'),
    note(c.total+(c.total===1?' purchase':' purchases')+' · '+c.awaiting+' awaiting kickoff'));
  for (const [key,n] of Object.entries(c.missing)) text.append(note(n+' · '+reason(key)));
  if (c.matched) {
    text.append(note('Mean change '+change(c.change_pp)+' · '+c.games+(c.games===1?' game':' games')),
      note('Stake-weighted EV '+rate(c.weighted_entry_pct)+' at entry and '+rate(c.weighted_close_pct)+' at close on '+usd(c.stake_usd)+'.'),
      table(['At the close','Trades','Share'],[['Improved',c.improved],['Positive',c.positive],['Met 3% rule',c.threshold],['Negative',c.negative]]
        .map(([name,n])=>[name,n+' / '+c.matched,share(n,c.matched)])));
    const s=c.settled;
    if (s.n) text.append(note(s.n+' matched wins and losses · '+usd(s.stake_usd)+' staked · Expected '+usd(s.entry_usd)+
      ' at entry and '+usd(s.close_usd)+' at close · Actual '+usd(s.actual_usd)+' ('+percentage(s.roi_pct)+' ROI).'));
    grid.append(scatter(points));
  }
  grid.prepend(text);
  box.append(grid);
  if (c.matched) box.append(note('Fixed fill, fees and stake · Missing closes can bias the sample. Trades in one game share risk.'));
  if (points.length) {
    box.append(disclosure('Matched purchases and source ages',table(['Trade','Exchange','Entry EV','Closing EV','Change','Fair close','Book','Age'],
      points.map(([id,t])=>['#'+id+' · '+t.game+' · '+selection({...t,selection_label:t.selection}),exchange(t.venue),rate(t.entry_pct),rate(t.close_pct),change(t.change_pp),closeOdds(t),venue(t.book),age(t.age_seconds)]))));
    const names={venue:'Exchange',league:'League',family:'Market',age:'Source age',lead:'Time to start',books:'Books at close',entry_ev:'Entry EV'};
    box.append(disclosure('Closing coverage by group',table(['Group','Matched / elapsed','Entry EV','Closing EV','Change'],
      Object.entries(c.breakdowns).flatMap(([key,groups])=>Object.entries(groups).map(([label,v])=>[
        names[key]+' · '+(key==='venue'?exchange(label):label),v.elapsed?v.matched+' / '+v.elapsed:'Awaiting',rate(v.entry_pct),rate(v.close_pct),change(v.change_pp)])))));
  }
  box.append(disclosure('How the benchmark works',note('Only the estimated win probability changes. Source age and book count groups include matched purchases only. The last qualifying pregame update after purchase must include both sides of the exact line at two or more trusted books. We remove each margin and use the lowest fair chance. Prices must be within 15 minutes of scheduled kickoff. A positive closing EV beats that estimate. The 3% rule uses the experiment’s rounding. Small samples cannot establish profitability.')));
  return box;
}
