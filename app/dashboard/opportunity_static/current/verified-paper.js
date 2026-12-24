import {count,node,pairs,pct,usd} from './workspace-ui.js';
import {number} from './workspace-format.js';

const money=value=>number(value)==null?'Unavailable':usd(value);
const note=text=>node('p',text,'experiment-note');
const first='Each exchange gets one attempt per game, period, market, side and exact line. The first quote with enough contracts to win $25 after fees uses that attempt, even if verification fails.';
const after='Both fresh checks must pass within 5 seconds. Predict then requests a new exchange book and has up to 5 more seconds, before the original cutoff, to record a simulated fill.';
const limits='The new book must still offer the original price or better, $25 net win capacity and at least 3.00% after-fee EV using the verified sportsbook probability. No orders are sent.';
const credits='Verification uses sportsbook credits. Fills in the same game share up to five postgame score requests within the existing limits. Stop ends new requests for this run. Scores from ordinary collection can still settle fills.';
export const paperRules=[first,after,limits,credits,
  'Partial and repeat quotes stay in Opportunities without new verification requests. A missing attempt record indicates an evidence gap.',
  'A simulated fill uses visible depth and modeled fees. Execution, queue position and settlement payouts are not guaranteed. Results use matching recorded outcomes.'];

export function reviewPaper(start) {
  const dialog=node('dialog',undefined,'study-detail');
  dialog.setAttribute('aria-labelledby','paper-start-title');
  const header=node('header',undefined,'experiment-header');
  const heading=node('h2','Start verified paper trading?');
  heading.id='paper-start-title';
  header.append(heading);
  const buttons=node('div',undefined,'workspace-links');
  const cancel=node('button','Cancel');
  cancel.onclick=()=>dialog.close();
  const submit=node('button','Start paper experiment','control-primary');
  submit.onclick=()=>{
    submit.disabled=true;
    dialog.close();
    start();
  };
  buttons.append(cancel,submit);
  dialog.append(header,node('p','Start a new pregame simulation on Kalshi and Polymarket US. Only new quotes count.'),
    node('p',first),node('p',after),node('p',limits),
    note(credits),buttons);
  dialog.onclose=()=>dialog.remove();
  document.body.append(dialog);
  dialog.showModal();
  cancel.focus();
}

export function paperHeadline(paper,quantity) {
  const panel=node('div',undefined,'study-headline');
  const result=node('div'), text=node('div');
  result.append(node('strong',paper.run_attempts?pct(paper.run_filled/paper.run_attempts):'No attempts'),
    node('p',quantity(paper.run_filled,'simulated fill')+' / '+quantity(paper.run_attempts,'first attempt')));
  text.append(node('p','Run total · One full-size attempt per selection on each exchange.'),
    note('A fill requires a new order book after combined confirmation. No real orders. Partial and repeat quotes are excluded from the fill rate.'));
  panel.append(result,text);
  return panel;
}

export function paperResults(paper,{block,title,grid,quantity,inspect}) {
  const {statuses:s,results,most_attempts_one_game:peak,games}=paper;
  const {overall:all,kalshi,polymarket_us:poly}=results;
  const byVenue=(label,fn)=>[label,...[all,kalshi,poly].map(fn)];
  const comparison=rows=>grid(['Measure','All','Kalshi','Polymarket US'],rows);
  const statusRows=Object.entries(s).map(([key,n])=>[title(key),count(n)]);
  const reasons=Object.entries(paper.reasons).map(([key,n])=>[title(key),count(n)]);
  const sections=[block('Simulated execution',comparison([
    byVenue('First attempts',v=>count(v.attempts)),
    ['Combined passes',count((paper.confirmations.kalshi||0)+(paper.confirmations.polymarket_us||0)),
      count(paper.confirmations.kalshi||0),count(paper.confirmations.polymarket_us||0)],
    byVenue('Simulated fills',v=>count(v.filled)),
    byVenue('Fill rate',v=>v.attempts?pct(v.filled/v.attempts):'Unavailable'),
  ]),note(quantity(games,'game')+' with attempts · Most attempts in one game · '+count(peak)+'. Results within a game can be correlated.'),inspect)];
  if (s.missing) sections.push(node('p',count(s.missing)+' observations have a missing attempt record. Check the evidence before interpreting results.','study-warning'));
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
    ]),note('Profit difference is actual minus expected for the same wins and losses. Return is profit divided by the same after-fee stake. Expected profit uses the verified probability and simulated fill terms.')));
  }
  if (statusRows.length) sections.push(block('Observed quotes',grid(['Paper outcome','Count'],statusRows),
    note('Abstained means verification or execution lacked a valid decision. Unfilled means a later price, quantity or EV failed the test. Skipped quotes do not consume an attempt.'),
    ...(reasons.length?[grid(['Reason without a fill','Count'],reasons)]:[])));
  return sections;
}

export function paperLabel(row,title) {
  const grade=row.grade_state==='pending'?'Result pending':row.grade_state?title(row.grade_state):null;
  return [title(row.paper_status),row.paper_status==='filled'?grade:row.paper_reason&&title(row.paper_reason)].filter(Boolean).join(' · ');
}

export function paperFacts(row,{block,title,when,latency}) {
  if (!row.paper_status) return [];
  const facts={'Paper outcome':paperLabel(row,title)};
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
