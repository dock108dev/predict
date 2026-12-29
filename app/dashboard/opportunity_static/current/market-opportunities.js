// Positive intervals, even when the collector could not dispatch an independent check.
import {count,details,link,money,node,pct,table} from './workspace-ui.js';
import {fairOdds,number,selection,venue} from './workspace-format.js';
import {comparison,mainLabel,mainRules} from './main-first.js';

export const marketRules=[
  'Markets records one opportunity per exchange selection while exact after-fee EV stays positive. This includes tiny positives and thin offers. The standard Markets model targets $25 net profit. Browser filters do not apply.',
  'An expired original quote can trigger fresh checks. Only new exchange and SportsGameOdds evidence can qualify a purchase. A separate book must support execution.',
  ...mainRules.slice(0,5),
  'One paper purchase per game across exchanges. Verification requires independent requests and uses sportsbook credits. Ordinary collection has priority. Unavailable capacity, storage pressure, pauses and holds can prevent checks.',
  'Stop ends new requests and purchases. Ordinary scores can still settle or correct fills. No real orders are sent.'
];

const metricLabels={
  discovery_completeness:'Discovery completeness',
  verification_coverage:'Verification coverage',
  purchase_range_verification_coverage:'Purchase-range verification coverage',
  verification_conclusiveness:'Verification conclusiveness',
  execution_success:'Execution success'
};
const outcomes={
  pending:'Pending check',blocked:'Blocked',inconclusive:'Inconclusive',economic_skip:'Economic skip',
  comparison_pending:'Decision pending',unselected:'Qualified but unselected',execution_pending:'Selected · awaiting execution',
  execution_failed:'Execution failed',filled:'Filled',already_filled:'Game already filled',
  superseded:'Superseded',stopped:'Stopped',purchase_closed:'Window closed'
};
const note=text=>node('p',text,'experiment-note');
const amount=value=>number(value)?.toLocaleString('en-US',{maximumFractionDigits:6})??'Unavailable';
const odds=value=>fairOdds(value)??'Unavailable';
const ev=value=>number(value)>0 && number(value)<.00005?'<0.01%':pct(value);

function filters(ledger,run,choose,navigate) {
  const form=node('form',undefined,'experiment-filters');
  const label=node('label','Game or selection');
  const search=node('input');
  search.type='search';
  search.value=ledger.filters.search||'';
  search.maxLength=200;
  label.append(search);
  const exchange=choose('Exchange',[['','All exchanges'],['kalshi','Kalshi'],['polymarket_us','Polymarket US']],ledger.filters.venue);
  const result=choose('Latest outcome',[['','All outcomes'],...Object.entries(outcomes)],ledger.filters.outcome);
  const coverage=choose('Request coverage',[['','All opportunities'],['range','Missing in purchase range']],ledger.filters.gap);
  const apply=node('button','Apply','control-primary');
  form.append(label,exchange.label,result.label,coverage.label,apply);
  form.onsubmit=event=>{
    event.preventDefault();
    const target={view:'availability',run,panel:'positive'};
    if (ledger.filters.game) target.game=ledger.filters.game;
    if (search.value.trim()) target.search=search.value.trim();
    if (exchange.select.value) target.venue=exchange.select.value;
    if (result.select.value) target.outcome=result.select.value;
    if (coverage.select.value) target.gap=coverage.select.value;
    navigate(target);
  };
  return form;
}

function timeline(item,ledger,{title,when,terms}) {
  const panel=node('details',undefined,'market-interval');
  const summary=node('summary');
  const first=item.revisions[0],last=item.revisions.at(-1);
  const name=node('span');
  name.append(node('strong',item.name),node('small',title(item.venue)+' · '+title(item.family)+' · '+selection(item)));
  const latest=last.attempts.at(-1);
  const status=node('span');
  status.append(node('strong',outcomes[item.outcome]||title(item.outcome)),node('small',mainLabel(item.reason,title)));
  if (item.range_gap_reason) status.append(node('small','Purchase-range gap · #'+item.range_gap_revision_id));
  summary.append(name,node('span','Markets '+ev(last.markets.ev)),node('span','Checked '+ev(latest?.checked_modeled_net_ev)),status);
  panel.append(summary);
  panel.addEventListener('toggle',()=>{
    if (!panel.open || panel.childElementCount>1) return;
    const body=node('div',undefined,'study-history');
    body.append(note('First positive · '+when(first.observed_at)+' · '+count(item.revision_count)+(item.revision_count===1?' revision':' revisions')+' · '+
      count(item.attempt_count)+(item.attempt_count===1?' verification attempt':' verification attempts')));
    for (const change of item.revisions) {
      const m=change.markets,r=change.reference;
      body.append(node('h4','Markets #'+change.id+' · '+when(change.observed_at)+' · '+title(change.role)),
        note('Posted '+odds(change.price)+' · After fees '+(m.effective_odds??'Unavailable')+' · Fair '+odds(r.probability)+' at '+venue(r.book)+' · Net EV '+ev(m.ev)),
        note('Depth '+amount(change.quantity)+' · $25 net target · '+amount(m.quantity)+' contracts · Fees '+money(m.fee)+' · Cost '+money(m.cost)),
        note('Provisional $10 risk model · '+ev(change.terms.modeled_net_ev)+(change.purchase_range?' · In purchase range':' · Outside purchase range')),
        note('Source '+when(change.source_at)+' · Received '+when(change.received_at)),
        details('Reference prices and exact inputs',{reference:r,market:m,revision:change.revision,terms:change.terms,cause:change.cause}));
      if (item.range_gap_revision_id===change.id) {
        const missing={both:'exchange and sportsbook',exchange:'exchange',sportsbook:'sportsbook'}[item.range_gap_missing];
        const check=item.range_gap_attempt_id?' · Check #'+item.range_gap_attempt_id:'';
        body.append(node('strong','Purchase-range gap'+check+' · '+mainLabel(item.range_gap_reason,title)),
          note('No dispatch recorded for '+missing+'.'));
      } else if (!change.attempts.length) body.append(node('p','No check recorded · '+mainLabel(change.status,title)));
      for (const a of change.attempts) {
        const sent=a.exchange_sent_at||a.sent_at;
        body.append(node('h4','Check #'+a.id+' · '+outcomes[a.outcome]+' · '+mainLabel(a.explanation,title)),
          note(title(item.venue)+' · '+(sent?when(sent):'No dispatch recorded')+' · '+title(a.exchange_reason||a.exchange_disposition)),
          note('SportsGameOdds · '+(a.sportsbook_requested_at?when(a.sportsbook_requested_at):'No dispatch recorded')+' · '+title(a.sportsbook_reason||a.sportsbook_status)),
          terms(a));
        if (a.verification_cause==='stale') body.append(note(a.exchange_reason==='stale'?
          'Independent exchange evidence was stale at verification.':
          'Exchange evidence expired by the combined verdict. The original response is shown above.'));
        if (a.disposition==='late') body.append(note('Verification deadline missed · '+title(a.sportsbook_delay||a.reason)));
        const decision=ledger.decisions[a.episode];
        if (decision) body.append(comparison(decision,{title,when}));
        if (a.selected) body.append(node('p','Execution · '+title(a.paper_status)+' · '+title(a.paper_reason)+' · '+when(a.paper_finished_at)),
          note('Separate book · '+(a.execution_requested_at?when(a.execution_requested_at):'No dispatch recorded')+
            (a.execution_reason?' · '+title(a.execution_reason):'')));
        if (a.paper_status==='filled') {
          body.append(node('p','Current result · '+title(a.grade_state)+' · Expected '+money(a.execution_modeled_expected_profit_usd)+' · Realized '+money(a.grade_pnl_usd)));
          for (const {grade:g,id,recorded_at} of a.grades) {
            const score=g.home_score==null?'':g.home_score+'–'+g.away_score+' · ';
            body.append(note('Grade #'+id+' · '+when(recorded_at)+' · '+score+title(g.state)+' · '+money(g.pnl_usd)));
          }
        }
        body.append(details('Check and result evidence',a));
      }
      if (change.closed_at) body.append(note('Revision ended · '+when(change.closed_at)+' · '+title(change.close_reason)));
    }
    panel.append(body);
  });
  return panel;
}

export function opportunities(data,tools) {
  const {api,block,choose,measures,navigate,url}=tools;
  const ledger=data.market_opportunities;
  const run=data.run.id;
  if (!ledger||data.cut_changed) return [block('Results changed',node('p','Refresh to view a consistent set of opportunities and grades.'),
    link('Refresh opportunities',url({run,panel:'positive',...ledger?.filters}),'research-button'))];
  const c=ledger.counts;
  const content=[filters(ledger,run,choose,navigate)];
  if (ledger.filters.game) content.push(link('Show all games',url({run,panel:'positive',cut:ledger.cut}),'research-button'));
  if (ledger.frontier.pending) content.push(note('Markets updates are still being processed. Counts may increase.'));
  const gap=ledger.frontier.gap||data.gaps.length||data.run.pressure||data.verifier_overdue;
  if (gap) content.push(link('Coverage incomplete · Inspect gaps',url({run,panel:'coverage'}),'study-warning'));
  const metricRows=Object.entries(metricLabels).map(([key,label])=>{
    const {numerator:n,denominator:d}=ledger.metrics[key];
    return [label,d===null?'No independent census':count(n)+' / '+count(d),d?pct(n/d):'Unavailable'];
  });
  content.push(block('Positive opportunities',measures([
    ['Recorded',c.opportunities],['In purchase range',c.purchase_range],['Both requests sent',c.covered],['Conclusive check',c.verified],['Economic skip',c.skipped],['Qualified',c.qualified],
    ['Selected',c.selected],['Filled',c.filled]]),
    note('Distinct opportunities in this selection. Milestones can overlap across revisions.'),
    table(['Measure','Count','Rate'],metricRows),
    note('Coverage counts opportunities with both requests sent. Purchase range requires both sends on a provisionally eligible revision. Conclusiveness uses all two-leg attempts. Late and inconclusive checks still count as sends. Execution compares fills with selected attempts.'),
    note(count(c.revisions)+' revisions · '+count(c.attempts)+' member attempts · '+count(c.groups)+' comparisons · '+count(c.sportsbook_requests)+' sportsbook requests · '+count(c.known_credits)+' known credits · '+count(c.unknown_charges)+' unknown charges')));
  if (ledger.splits.length) {
    const split=node('details');
    split.append(node('summary','Verification by exchange and game'),
      table(['Exchange or game','Checked / all','Checked / purchase range'],ledger.splits.map(s=>[
        s.dimension==='game'?s.label:tools.title(s.label),count(s.covered)+' / '+count(s.opportunities),
        s.purchase_range?count(s.range_covered)+' / '+count(s.purchase_range):'Unavailable'])));
    content.push(split);
  }
  if (c.range_covered<c.purchase_range) {
    const target={run,panel:'positive',...ledger.filters,gap:'range',cut:ledger.cut};
    content.push(block('Missing requests in purchase range',
      table(['Last in-range reason','Opportunities'],Object.entries(ledger.range_uncovered_reasons).map(
        ([reason,n])=>[mainLabel(reason,tools.title),count(n)])),
      note('One entry per opportunity without both sends on a single in-range attempt. A later weaker quote cannot explain this gap.'),
      ledger.filters.gap?note('Expand each opportunity below for the revision and request evidence.'):
        link('Inspect purchase-range gaps',url(target),'research-button')));
  }
  if (c.covered<c.opportunities) content.push(block('Missing one or both requests across all revisions',
    table(['Latest reason','Opportunities'],Object.entries(ledger.uncovered_reasons).sort((a,b)=>b[1]-a[1]).map(
      ([k,n])=>[mainLabel(k,tools.title),count(n)])),
    note('Expand the opportunity below for each request, its timing and any blocker.')));
  if (c.filled) {
    const r=ledger.results;
    content.push(block('Paper results',
      note(count(c.settled)+' settled · '+count(c.pending_results)+' pending · '+count(c.unresolved)+' unresolved'),
      table(['Same wins and losses','Actual','Expected','Difference'],[
        ['Profit',money(r.pnl_usd),money(r.expected_usd),money(r.difference_usd)],
        ['ROI',pct(r.actual_roi),pct(r.expected_roi),r.graded?((r.actual_roi-r.expected_roi)*100).toFixed(2)+' pp':'Unavailable']]),
      note(count(r.graded)+' decisive purchases · '+money(r.staked_usd)+' all-in risk · Pushes and voids excluded.')));
  }
  if (c.opportunities) content.push(note('Latest outcomes · '+Object.entries(ledger.outcomes).map(([k,n])=>outcomes[k]+' '+count(n)).join(' · ')));
  const bar=node('div',undefined,'workspace-links');
  const target={run,panel:'positive',...ledger.filters,cut:ledger.cut};
  if (ledger.page>1) bar.append(link('Previous',url({...target,page:ledger.page-1}),'research-button'));
  if (ledger.has_next) bar.append(link('Next',url({...target,page:ledger.page+1}),'research-button'));
  bar.append(link('Export full run ZIP',api+'?'+new URLSearchParams({run,snapshot:'1',cut:ledger.cut}),'research-button'));
  content.push(bar);
  if (c.attempts) content.push(block('Verification and execution',
    table(['Member outcome','Attempts'],Object.entries(ledger.attempt_outcomes).map(([k,n])=>[outcomes[k],count(n)])),
    note('Each comparison member counts once per attempt. A shared sportsbook request can serve several members.')));
  if (!ledger.rows.length) content.push(node('p',ledger.filters.gap?'No purchase-range gaps recorded for these filters.':gap||ledger.frontier.pending?
    'No positives recorded in this selection. Coverage is incomplete. The total is unknown.':
    'No positive offers recorded in this selection. Complete discovery requires an independent census.'));
  else content.push(block('Opportunity history',...ledger.rows.map(item=>timeline(item,ledger,tools))));
  return content;
}
