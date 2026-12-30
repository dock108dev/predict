import {count,node,pairs,pct,money,stack,table} from './workspace-ui.js';

const note=text=>node('p',text,'experiment-note');
const first='Each exchange gets one attempt per game, period, market, side and exact line. The first quote with enough contracts to win $25 after fees uses that attempt, even if verification fails.';
const after='Both fresh checks must pass within 5 seconds. Predict then requests a new exchange book and has up to 5 more seconds, before the original cutoff, to record a simulated fill.';
const limits='The new book must still offer the original price or better, $25 net win capacity and at least 3.00% after-fee EV using the verified sportsbook probability. No orders are sent.';
const credits='Verification uses sportsbook credits. Fills in the same game share up to five postgame score requests within the existing limits. Stop ends new requests for this run. Scores from ordinary collection can still settle fills.';
export const paperRules=[first,after,limits,credits,
  'Expected profit uses verified probability and simulated fill terms for a $25 net win. Weighted EV divides total expected profit by stake including fees. Difference is actual minus expected on the same wins and losses.',
  'Abstained means the attempt stopped before a fill. Diagnostics separates economic rejections from incomplete checks and failures after verification. Unfilled means a later price, quantity or EV failed the test. Skipped quotes do not consume an attempt.',
  'Partial and repeat quotes stay in Opportunities without new verification requests. A missing attempt record indicates an evidence gap.',
  'A simulated fill uses visible depth and modeled fees. Execution, queue position and settlement payouts are not guaranteed. Results use matching recorded outcomes.'];

export function reviewPaper(start,policy,name='main-first') {
  const dialog=node('dialog',undefined,'study-detail');
  dialog.setAttribute('aria-labelledby','paper-start-title');
  const header=node('header',undefined,'experiment-header');
  const heading=node('h2',policy?(start?name==='reviewer'?'Start Paper Trading?':'Start '+name+' paper trading?':'Main-first paper trading'):'Start verified paper trading?');
  heading.id='paper-start-title';
  header.append(heading);
  const buttons=node('div',undefined,'workspace-links');
  const cancel=node('button',start?'Cancel':'Close');
  cancel.onclick=()=>dialog.close();
  const submit=node('button',name==='reviewer'?'Start Paper Trading':policy?'Start '+name+' experiment':'Start paper experiment','control-primary');
  submit.onclick=()=>{
    submit.disabled=true;
    dialog.close();
    start();
  };
  buttons.append(cancel);
  if (start) buttons.append(submit);
  if (policy) {
    dialog.append(header,...policy.map(text=>node('p',text)),
      ...(!start?[note('A run is active. Review only. Starting a new study requires an explicit Stop.')]:[]),buttons);
  } else dialog.append(header,node('p','Start a new pregame simulation on Kalshi and Polymarket US. Only new quotes count.'),
    node('p',first),node('p',after),node('p',limits),
    note(credits),buttons);
  dialog.onclose=()=>dialog.remove();
  document.body.append(dialog);
  dialog.showModal();
  cancel.focus();
}

export function paperHeadline(paper,quantity,pinned,main) {
  const panel=node('div',undefined,'study-headline');
  const result=node('div'), text=node('div');
  result.append(node('strong',paper.run_attempts?pct(paper.run_filled/paper.run_attempts):'No attempts'),
    node('p',quantity(paper.run_filled,'simulated fill')+' / '+quantity(paper.run_attempts,main?'decision':'first attempt')));
  text.append(note((pinned?'All observations through #'+pinned:'Full run')+(main?' · One decision per comparison. A game can fill only once.':' · First full-size attempt per selection and exchange. Fills require a fresh order book after both checks.')));
  panel.append(result,text);
  return panel;
}

const ratio=(n=0,d=0)=>d?stack(count(n)+' / '+count(d),pct(n/d)):'Unavailable';

export function paperResults(data,{block,title,grid,quantity,inspect,attemptLink}) {
  const {paper,selected_combined:fresh}=data;
  const main=!!data.measurements;
  const {statuses:s,results,most_attempts_one_game:peak,games,diagnostics}=paper;
  const {overall:all,kalshi,polymarket_us:poly}=results;
  const {total:t,groups,failures,filled_games}=diagnostics;
  const byVenue=(label,fn)=>[label,...[all,kalshi,poly].map(fn)];
  const comparison=rows=>grid(['Measure','All','Kalshi','Polymarket US'],rows);
  const outcomes=data.paper_outcomes.filter(key=>!['missing','skipped','contender'].includes(key)).map(key=>[
    t[key]?attemptLink(title(key),key):title(key),count(t[key]||0),all.attempts?pct((t[key]||0)/all.attempts):'Unavailable'
  ]);
  const sections=[block(main?'Decision outcomes':'First attempt outcomes',
    main?note(quantity(data.selected,'contender')+' · '+quantity(all.attempts,'decision')+
      '. Each decision appears on the selected offer or one representative row if the comparison failed.'):
    note(quantity(data.selected,'observation')+' · '+quantity(s.skipped||0,'skip')+' · '+quantity(all.attempts,'first attempt')),
    main?note('Venue filters keep decisions represented on that exchange. See Game decisions for all contenders together.'):note(count(t.full_size||0)+' full size · '+count(t.paper_duplicate||0)+' repeats · '+count(t.paper_partial||0)+' partial size'+
      (t.unknown_size?' · '+count(t.unknown_size)+' with unknown size':'')),
    grid(['One per attempt','Count','Share'],outcomes),
    note(quantity(games,'game')+' with attempts · '+quantity(filled_games,'game')+' with fills'+
      (peak>1?' · Peak of '+count(peak)+(main?' comparisons in one game':' attempts in one game · Shared risk within games'):'')),inspect)];
  if (s.missing) sections.push(node('p',count(s.missing)+' observations have a missing attempt record. Check the evidence before interpreting results.','study-warning'));
  const stage=(name,key,base='attempts')=>[name,...[t,groups.venue.kalshi||{},groups.venue.polymarket_us||{}].map(g=>ratio(g[key],g[base]))];
  sections.push(block('Verification and execution',comparison([
    stage(main?'Decisions / contenders':'First attempts / observations','attempts','observed'),
    stage('Conclusive verification','conclusive'),
    stage('Exchange price held or improved','price'),
    stage('Exchange price and size','exchange'),
    stage('Fresh sportsbook pairs','sportsbook'),
    stage('Both checks passed','both'),
    stage(main?'Verified at saved EV trigger / both passed':'Verified at ≥3% EV / both passed','verified','both'),
    stage('Execution request / verified','execution_sent','verified'),
    stage('Fills / verified','verified_fills','verified'),
    stage('Fill rate','filled'),
  ]),note(main?'Rates are per decision unless labeled otherwise. A contender alone contributes only to the observation count. An unresolved higher-priority choice can block a fill.':'Rates use first attempts unless labeled otherwise. Conclusive means verified at ≥3% after fees or ruled out. A timely exchange rejection on price or size can rule out a purchase even if sportsbook verification was incomplete.'),
  note(quantity(fresh.requests,'sportsbook request ID')+' · '+quantity(fresh.known_credits,'known verification credit')+
    (fresh.unknown_charges?' · '+quantity(fresh.unknown_charges,'unknown charge'):'')+'. Shared requests count once in this selection.')));
  if ((t.filled||0)>(t.verified_fills||0)) sections.push(note('Some recorded fills lack complete verification evidence. They count toward fill rate and are excluded from fills per verified attempt.'));
  const stops=Object.entries(failures).flatMap(([step,values])=>Object.entries(values).map(([reason,n])=>[
    stack(title(reason),title(step)),count(n),pct(n/all.attempts)
  ]));
  if (stops.length) sections.push(block('Where checks stopped',grid(['Reason and stage','Count','Share of attempts'],stops),
    note(quantity(t.both_unconfirmed||0,'attempt')+' with neither check confirmed on time. Reasons can overlap. Each attempt counts once above.')));
  if (all.filled) {
    sections.push(block('Paper performance',comparison([
      byVenue('Wins / losses',v=>count(v.wins)+' / '+count(v.losses)),
      byVenue('Decisive fills',v=>count(v.graded)),
      byVenue('Total stake',v=>money(v.staked_usd)),
      byVenue('Actual profit',v=>money(v.pnl_usd)),
      byVenue('Expected profit',v=>money(v.expected_usd)),
      byVenue('Profit difference',v=>money(v.difference_usd)),
      byVenue('Actual return',v=>pct(v.actual_roi)),
      byVenue('Expected return',v=>pct(v.expected_roi)),
      byVenue('Pending / unresolved',v=>count(v.pending)+' / '+count(v.unresolved)),
      byVenue('Pushes / voids',v=>count(v.pushes)+' / '+count(v.voids)),
    ]),note('Wins and losses only · Returns use the same after-fee stake · Difference = actual − expected')));
  }
  const recorded=node('details',undefined,'experiment-section');
  recorded.append(node('summary','Recorded statuses and primary reasons'),
    grid(['Paper status','Count'],Object.entries(s).map(([key,n])=>[title(key),count(n)])));
  if (Object.keys(paper.reasons).length) recorded.append(grid(['Reason without a fill','Count'],
    Object.entries(paper.reasons).map(([key,n])=>[title(key),count(n)])));
  sections.push(recorded);
  return sections;
}

export function paperBreakdowns(data,dimensions,{block,title,choose,when}) {
  const {groups,games}=data.paper.diagnostics;
  const names={date:'Operating date',game:'Game',...dimensions};
  const selector=choose('Group by',Object.entries(names),'date');
  const results=node('div');
  const render=()=>{
    const key=selector.select.value;
    const dated=key==='date';
    const entries=Object.entries(groups[key]||{});
    if (dated) entries.sort(([a],[b])=>b.localeCompare(a));
    if (key==='game') entries.sort(([,a],[,b])=>(b.attempts||0)-(a.attempts||0));
    const rows=entries.map(([label,g])=>{
      let group=title(label);
      if (key==='game') group=stack(games[label].game||'Unknown game',when(games[label].kickoff));
      if (dated) group=stack(label,[g.partial?'Partial day':'',g.gaps?count(g.gaps)+' run gaps':''].filter(Boolean).join(' · '));
      return [group,count(g.observed||0),count(g.attempts||0),ratio(g.conclusive,g.attempts),
        ratio(g.incomplete_verification,g.attempts),ratio(g.verified,g.attempts),ratio(g.filled,g.attempts),
        ...(dated?[count(g.purchases||0)]:[])];
    });
    results.replaceChildren(table([names[key],'Observed','Attempts','Conclusive','Incomplete','Verified','Filled',...(dated?['Purchases']:[])],rows));
    if (dated) results.append(note('Eastern time · Rates follow the day each attempt was saved. Purchases count on the day of the fill. Boundary days may be partial. Run gaps include all sources. Missed volume can be unknown.'));
  };
  selector.select.onchange=render;
  render();
  return [block(data.measurements?'Decisions and fills':'First attempts and fills',selector.label,
    note(data.measurements?'All rates use the decision representative. Contenders count separately in Observed.':'All rates use first attempts. Conclusive includes economic rejections. Verified requires both checks and at least 3% after fees.'),results)];
}

export function paperLabel(row,title) {
  const grade=row.grade_state==='pending'?'Result pending':row.grade_state?title(row.grade_state):null;
  return [title(row.paper_status),row.paper_status==='filled'?grade:row.paper_reason&&title(row.paper_reason)].filter(Boolean).join(' · ');
}

export function paperFacts(row,{block,title,when,latency}) {
  if (!row.paper_status) return [];
  const facts={'Paper outcome':paperLabel(row,title),'Diagnostic result':title(row.paper_outcome)};
  if (row.paper_claimed_at) Object.assign(facts,{
    'Combined result saved':when(row.persisted_at),
    'New request':when(row.execution_requested_at),
    'Book received':when(row.execution_received_at),
    'Decision to request':latency(row.execution_dispatch_ms),
    'Decision to execution result':latency(row.execution_result_ms),
  });
  if (row.grade_state) {
    if (row.grade_away_score!=null&&row.grade_home_score!=null) {
      facts['Score · away / home']=row.grade_away_score+' / '+row.grade_home_score;
      facts['Result observed']=when(row.grade_observed_at);
    }
    if (row.grade_reason) facts['Grade reason']=title(row.grade_reason);
    facts['Actual profit']=money(row.grade_pnl_usd);
    facts['Comparable expected profit']=money(row.grade_expected_usd);
  }
  return [block('Paper trading',pairs(facts))];
}
