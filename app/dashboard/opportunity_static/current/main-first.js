import {count,money,node,pct,stack} from './workspace-ui.js';
import {fairOdds,number,selection} from './workspace-format.js';
const note=text=>node('p',text,'experiment-note');
const quantity=(n,label)=>count(n)+' '+label+(n===1?'':'s');
const odds=value=>fairOdds(value)??'Unavailable';
const point=value=>number(value)==null?'Unavailable':String(number(value));
const reasons={
  highest_main_ev:'Highest verified EV among mains',
  nearest_then_even:'Nearest alternate in each market, then fair probability closest to 50%',
  comparison_incomplete:'An unresolved comparison prevented a purchase',
  no_verified_choice:'No contender qualified for selection',
  effective_odds_out_of_range:'After-fee odds outside the configured range',
  insufficient_displayed_size:'Too little depth for the full risk model',
  classification_changed:'Main line or role changed during verification',
  main_anchor_missing:'No verified sportsbook main line',
  main_anchor_conflict:'Conflicting sportsbook main lines',
  alternate_not_open:'Alternate window had not opened',
  main_not_open:'Main window had not opened',
  purchase_closed:'Purchases closed',
  decision_capacity:'Required decision evidence exceeded capacity',
  measurement_missing:'Optional measurements unavailable',
  attempt_capacity:'Game comparison limit reached',
  already_filled:'A purchase already filled in this game',
  comparison_pending:'Another comparison or execution was still pending',
  comparison_cooldown:'Within ten seconds of a failed attempt',
  comparison_unchanged:'No new terms since previous comparisons',
  comparison_capacity:'Too many candidates to verify as one group',
};
export const mainLabel=(key,title)=>reasons[key]||title(key);

function metric(label,value) {
  const cell=node('span',undefined,'study-metric');
  cell.append(node('small',label),node('strong',value));
  return cell;
}

export function comparison(decision,{title,when},delays={}) {
  const body=node('div',undefined,'main-comparison');
  body.append(node('strong',mainLabel(decision.reason,title)),note('Decision cutoff · '+when(decision.cutoff)));
  if (decision.unchanged_failures?.length) {
    body.append(note('Skipped unchanged terms after an earlier failed check.'));
  }
  if (!decision.candidates) return body;
  body.append(note(quantity(decision.candidates.length,'contender')+' · '+
    count(decision.candidates.filter(c=>c.reason===null).length)+' qualified'));
  for (const c of decision.candidates) {
    const selected=c.id===decision.winner;
    const role=title(c.role)+(c.anchor==null||c.role==='main'?'':' · Main '+point(c.anchor)+' · Distance '+point(c.distance));
    const item=node('div',undefined,'main-contender');
    const reason=c.reason==='sportsbook_late'?delays[c.observation_id]||c.reason:c.reason;
    const outcome=selected?'Selected':reason===undefined?'Verdict unavailable':reason?mainLabel(reason,title):
      c.role==='alternate'&&decision.reason==='highest_main_ev'?'Verified · Main takes priority':'Verified';
    item.append(stack(title(c.venue)+' · '+title(c.family)+' · '+selection(c),
      role+' · '+outcome),metric('After fees',c.effective_odds??'Unavailable'),metric('Fair',odds(c.probability)),
      metric('Net EV',pct(c.ev)),metric('Risk',money(c.risk)),metric('Expected',money(c.expected)));
    body.append(item);
  }
  body.append(note('Verified terms before execution. Spread anchors use the home side. Each quote keeps its original side.'));
  return body;
}

// Send, receipt and final verdict have separate clocks. Never substitute a claim.
export function verification(row,{title,when}) {
  const panel=node('div',undefined,'leg-evidence');
  const legs=node('div',undefined,'check-legs');
  const leg=(label,sent,reply,status,reason,timely)=>{
    const cell=node('section');
    cell.append(node('strong',label),node('span',mainLabel(reason||status,title)+(timely===false?' · Late':'')),
      node('small',sent?'Sent '+when(sent):'No dispatch recorded'),
      node('small',reply?'Reply '+when(reply):'No reply recorded'));
    legs.append(cell);
    return cell;
  };
  leg(title(row.venue),row.exchange_sent_at||row.sent_at,row.exchange_response_at,
    row.exchange_disposition,row.exchange_reason,row.exchange_timely);
  const sports=leg('SportsGameOdds',row.sportsbook_requested_at,row.sportsbook_received_at,
    row.sportsbook_status,row.sportsbook_delay||row.sportsbook_reason,row.sportsbook_timely);
  panel.append(legs,node('strong','Combined · '+mainLabel(row.reason||row.disposition,title)+' · '+when(row.persisted_at)));
  if (row.verification_cause==='stale') panel.append(note(row.exchange_reason==='stale'?
    'Independent exchange evidence was stale at verification.':
    'Exchange evidence expired by the combined verdict. The original response is shown above.'));
  return panel;
}
