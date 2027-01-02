import {node,pct} from './workspace-ui.js';
import {fairOdds,number,selection,venue} from './workspace-format.js';
const note=text=>node('p',text,'experiment-note');
import {bookPrices} from './price-pair.js';
const reasons={
  reference_revision_changed:'The sportsbook was revising this line',
  sgo_ordinary_busy:'Scheduled collection occupied the sportsbook feed',
  comparison_changed:'A competing quote changed before execution',
  rule_changed:'The rules changed during the comparison',
  expired_before_dispatch:'The deadline passed before a fresh request could be sent',
  already_expired:'Delivery arrived after the check deadline',
  stale_at_delivery:'The delivered quote had already expired',
  storage_pressure:'Storage protection paused admission',
  edge_below_threshold:'EV below the trigger',
  below_minimum_quantity:'Too few contracts at the best price',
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

const signed=value=>value>0?'+'+value:String(value);
export function pick(row) {
  return selection({...row,selection_label:row.selection_label||row[row.side+'_team']})
    .replace(/^./,letter=>letter.toUpperCase());
}

export function verdict(c,decision,rules,title,delays={}) {
  if (decision.winner!=null&&c.id===decision.winner) return 'Selected';
  if (c.reason==='effective_odds_out_of_range'&&rules?.max_odds!=null) {
    const price=number(c.effective_odds);
    if (price!==null&&price>rules.max_odds) return 'Above the '+signed(rules.max_odds)+' limit';
    if (price!==null&&price<rules.min_odds) return 'Below the '+signed(rules.min_odds)+' limit';
    return 'Outside '+signed(rules.min_odds)+' to '+signed(rules.max_odds)+' before rounding';
  }
  if (c.reason==='edge_below_threshold'&&rules?.minimum_ev_bps!=null) return 'Below '+pct(rules.minimum_ev_bps/10000)+' minimum';
  if (c.reason===undefined) return 'Verdict not recorded';
  if (c.reason) return mainLabel(delays[c.observation_id]||c.reason,title);
  return c.role==='alternate'&&decision.reason==='highest_main_ev'?'A verified main took priority':'Qualified';
}

export function comparison(decision,{title},rules,delays={}) {
  const body=node('section',undefined,'main-comparison');
  for (const c of decision.candidates||[]) {
    const item=node('div',undefined,'main-contender');
    const outcome=verdict(c,decision,rules,title,delays);
    if (outcome==='Selected') item.classList.add('winner');
    const label=node('div');
    label.append(node('strong',pick(c)),node('small',[venue(c.venue),title(c.role),title(c.family)].join(' · ')));
    item.append(label);
    const metrics=node('dl');
    for (const [name,value] of [['After fees',c.effective_odds],['Fair odds',fairOdds(c.probability)],[decision.reason==='comparison_incomplete'?'Partial EV':'Net EV',c.ev==null?null:pct(c.ev)]]) {
      if (value==null) continue;
      const cell=node('div');
      cell.append(node('dt',name),node('dd',value));
      metrics.append(cell);
    }
    if (metrics.childElementCount) item.append(metrics);
    const why=node('div',outcome,'line-verdict');
    if (!metrics.childElementCount&&c.original_reference?.book) {
      const {prices,first,second}=bookPrices(c.original_reference,c);
      const pair=prices.find(p=>p.selected);
      const sides=[pair?.take&&first+' '+pair.take.price_american,pair?.opposite&&second+' '+pair.opposite.price_american].filter(Boolean);
      if (sides.length) why.append(node('small',venue(pair.book)+' observed · '+sides.join(' / ')));
    }
    item.append(why);
    body.append(item);
  }
  if (decision.unchanged_failures?.length) body.append(note('Unchanged terms were skipped after an earlier failed check.'));
  return body;
}
