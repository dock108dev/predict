// Positive intervals, even when the collector could not dispatch an independent check.
import {count,details,link,money,node,pct,table} from './workspace-ui.js';
import {fairOdds,number,selection,venue} from './workspace-format.js';
import {reviewing,triggerSummary} from './paper-review.js';
import {comparison,mainLabel,mainRules,verification} from './main-first.js';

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

export const opportunityFilters=['offer','incident','sport','league','family','role','book','rule_id','reason','since','until',
  'min_ev','min_odds','max_odds','max_minutes','min_quantity','checked','sort'];

function reviewFilters(ledger,run,{choose,navigate,url,api}) {
  const active=ledger.filters;
  const scope={run,panel:'positive',cut:ledger.cut};
  const form=node('form',undefined,'review-filter');
  const fields=node('div',undefined,'review-inputs');
  const detail=node('details');
  const controls=node('div',undefined,'review-search');
  const selectors=new Map();
  const input=(key,text,type='text',parent=fields)=>{
    const wrapper=node('label',text), el=node('input');
    el.type=type;
    if (type==='number') el.step='any';
    if (type==='search'||type==='text') el.maxLength=200;
    el.value=active[key]??'';
    selectors.set(key,el);
    wrapper.append(el);
    parent.append(wrapper);
  };
  const select=(key,text,options,any='Any')=>{
    const field=choose(text,[['',any],...Object.entries(options)],active[key]);
    selectors.set(key,field.select);
    fields.append(field.label);
  };
  input('search','Game or selection','search',controls);
  select('venue','Exchange',{kalshi:'Kalshi',polymarket_us:'Polymarket US'});
  select('outcome','Latest outcome',outcomes);
  select('checked','Check status',{both:'Both requests sent',conclusive:'Conclusive',missing:'Missing requests'});
  select('gap','Coverage gap',{range:'Missing in purchase range'});
  select('sort','Sort by',{oldest:'Oldest first',ev:'Highest EV'},'Newest first');
  select('family','Market',{moneyline:'Moneyline',spread:'Spread',total:'Total'});
  select('role','Line',{main:'Main',alternate:'Alternate'});
  select('sport','Sport',{american_football:'Football',basketball:'Basketball',ice_hockey:'Hockey',baseball:'Baseball'});
  input('league','League');
  input('book','Reference book');
  input('reason','Reason code');
  input('rule_id','Rule version','number');
  input('since','From (UTC)','date');
  input('until','Until (UTC)','date');
  input('min_ev','Minimum EV (%)','number');
  input('min_odds','Minimum odds','number');
  input('max_odds','Maximum odds','number');
  input('max_minutes','Max min to start','number');
  input('min_quantity','Minimum quantity','number');
  const extra={};
  for (const key of ['offer','incident','game']) if (active[key]) extra[key]=active[key];
  const chips=Object.entries(active).filter(([,v])=>v!=null&&v!=='');
  detail.append(node('summary','Filters & sort'+(chips.length?' · '+chips.length:'')),fields,
    note('Display only. Dates include both endpoints. Checks, counts and peak EV use matching revisions only. Expand an offer for its full history. Applying filters never changes purchase settings.'),
    node('button','Apply filters','control-primary'));
  controls.append(node('button','Search','control-primary'));
  const exportLink=link('Filtered CSV',api+'?'+new URLSearchParams({run,cut:ledger.cut,opportunities:1,export:1,...active}),'research-button');
  exportLink.title='All matching intervals at this snapshot';
  const message=node('span');
  message.setAttribute('role','status');
  exportLink.onclick=async event=>{
    if (event.altKey||event.ctrlKey||event.shiftKey||event.metaKey) return;
    event.preventDefault();
    if (exportLink.hasAttribute('aria-busy')) return;
    exportLink.setAttribute('aria-busy','true');
    message.textContent='Preparing intervals…';
    try {
      const response=await fetch(exportLink.href,{signal:AbortSignal.timeout(60000)});
      if (!response.ok||!response.headers.get('Content-Type')?.includes('csv')) throw Error();
      const blob=await response.blob();
      if (!form.isConnected) return;
      const download=link('',URL.createObjectURL(blob));
      download.download='paper-intervals.csv';
      download.click();
      setTimeout(()=>URL.revokeObjectURL(download.href),60000);
      message.textContent='';
    } catch {
      message.textContent='CSV unavailable. Refresh to check the latest snapshot and retry.';
    } finally { exportLink.removeAttribute('aria-busy'); }
  };
  const actions=node('div',undefined,'review-actions');
  actions.append(detail,exportLink,link('Check history',url({run,panel:'observations'})));
  form.append(controls,actions,message);
  if (chips.length) {
    const selected=node('div',undefined,'review-scope');
    for (const [key,value] of chips) {
      const el=selectors.get(key);
      const label=el?.closest('label')?.firstChild.textContent||key;
      const text=el?.selectedOptions?.[0]?.textContent||value;
      const target={...active};
      delete target[key];
      selected.append(link(label+' · '+text+' ×',url({...scope,...target})));
    }
    selected.append(link('Clear filters',url(scope)));
    form.append(selected);
  }
  form.onsubmit=event=>{
    event.preventDefault();
    const target={view:'availability',...scope,...extra};
    for (const [key,el] of selectors) if (el.value.trim()) target[key]=el.value.trim();
    navigate(target);
  };
  return form;
}

function counts(data,{url}) {
  const ledger=data.market_opportunities;
  const c=ledger.counts;
  const target={run:data.run.id,panel:'positive',...ledger.filters,cut:ledger.cut};
  const strip=node('nav',undefined,'review-counts');
  strip.setAttribute('aria-label','Opportunity counts in this selection');
  const item=(label,n,to,d)=>{
    const anchor=n&&d!==0?link('',url(to)):node('div');
    anchor.append(node('span',label),node('strong',d===0||n==null?'Unavailable':count(n)+(d!=null?' / '+count(d):'')));
    strip.append(anchor);
  };
  item('Positives',c.opportunities,target);
  item('Both sent',c.covered,{...target,checked:target.checked||'both'},c.opportunities);
  item('Conclusive',c.verified,{...target,checked:'conclusive'},c.opportunities);
  item('Range gaps',c.purchase_range-c.range_covered,{...target,gap:'range'},c.purchase_range);
  item('Purchases',c.filled,{...target,outcome:'filled'});
  const open=data.reviewer?.incidents?.filter(i=>i.state!=='recovered').length;
  item('Open run faults',open,{run:data.run.id,panel:'incidents'});
  strip.lastChild.title='Unresolved incidents across this entire run, ignoring display filters';
  return strip;
}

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
    const target={view:'availability',run,panel:'positive',cut:ledger.cut};
    if (ledger.filters.game) target.game=ledger.filters.game;
    if (search.value.trim()) target.search=search.value.trim();
    if (exchange.select.value) target.venue=exchange.select.value;
    if (result.select.value) target.outcome=result.select.value;
    if (coverage.select.value) target.gap=coverage.select.value;
    navigate(target);
  };
  return form;
}

function evidenceCell(value,detail) {
  const cell=node('span',value);
  if (detail) cell.append(node('small',detail));
  return cell;
}

// A stored price or two dispatch timestamps alone cannot establish a verdict.
function independentCheck(a,local) {
  if (a?.conclusive) return evidenceCell(a.checked_modeled_net_ev==null?'EV unavailable':'Checked '+ev(a.checked_modeled_net_ev),
    a.qualified?'Independently verified':'Independent rejection');
  if (a?.both) return evidenceCell('Both sent',a.outcome==='pending'?'Awaiting verdict':'No verdict');
  if (a?.exchange_sent_at||a?.sent_at) return evidenceCell('Exchange only','Partial check recorded');
  if (a?.sportsbook_requested_at) return evidenceCell('Sportsbook only','Partial check recorded');
  if (a?.outcome==='pending') return evidenceCell('Pending','No sends recorded');
  if (local==='consistent') return evidenceCell('Local only','No sends recorded');
  return evidenceCell('No sends recorded');
}

function timeline(item,ledger,tools) {
  const {title,when,terms}=tools;
  const panel=node('details',undefined,'market-interval');
  const summary=node('summary');
  const ids=item.matching_revision_ids&&new Set(item.matching_revision_ids);
  const matches=ids?item.revisions.filter(r=>ids.has(r.id)):item.revisions;
  const first=item.revisions[0],last=matches.at(-1);
  const name=node('span');
  name.append(node('strong',item.name),node('small',title(item.venue)+' · '+title(item.family)+' · '+selection(item)));
  if (ledger.filters.sort==='ev') {
    const peak=matches.reduce((best,change)=>Math.max(best,number(change.markets.ev)),0);
    name.append(node('small','Peak EV '+ev(peak)));
  }
  const latest=last.attempts.at(-1);
  const purchase=item.filled&&matches.find(change=>change.attempts.some(a=>a.paper_status==='filled'));
  if (last.markets.rule_id!=null) name.append(node('small',title(last.role)+' · Rule '+last.markets.rule_id));
  const status=node('span');
  const reason=item.outcome==='unselected'&&item.reason==='highest_main_ev'&&last.role==='alternate'?
    'A verified main took priority':mainLabel(item.reason,title);
  status.append(node('strong',outcomes[item.outcome]||title(item.outcome)),node('small',reason));
  if (purchase&&last!==purchase) status.append(node('small','Purchased on revision #'+purchase.id+' · Prices shown are latest'));
  if (ids) status.append(node('small','Showing matching revisions only'));
  if (item.range_gap_reason) status.append(node('small','Purchase-range gap · #'+item.range_gap_revision_id));
  if (!purchase&&item.verified&&!latest?.conclusive) status.append(node('small','Earlier conclusive check'));
  else if (!purchase&&item.covered&&!latest?.both) status.append(node('small','Both requests sent earlier'));
  const local=last.markets.local;
  const validation=last.markets.rule_id==null?null:
    local==='consistent'?'Local check passed':local==='contradiction'?'Local conflict':'Local check unknown';
  summary.append(name,evidenceCell('Markets '+ev(last.markets.ev),validation),independentCheck(latest,local),status);
  panel.dataset.interval=item.opportunity_id;
  panel.append(summary);
  panel.ontoggle=()=>{
    if (!panel.open || panel.childElementCount>1) return;
    const body=node('div',undefined,'study-history');
    body.append(link('Open game timeline',tools.url({run:item.run_id,panel:'decisions',focus_game:item.game})));
    body.append(note('First positive · '+when(first.observed_at)+(ids?' · Matching the filters · ':' · ')+count(item.revision_count)+(item.revision_count===1?' revision':' revisions')+' · '+
      count(item.attempt_count)+(item.attempt_count===1?' verification attempt':' verification attempts')));
    for (const change of item.revisions) {
      const m=change.markets,r=change.reference;
      body.append(node('h4','Markets #'+change.id+' · '+when(change.observed_at)+' · '+title(change.role)+
        (ids&&!ids.has(change.id)?' · Outside filters':'')),
        note('Posted '+odds(change.price)+' · After fees '+(m.effective_odds??'Unavailable')+' · Fair '+odds(r.probability)+' at '+venue(r.book)+' · Net EV '+ev(m.ev)),
        note('Depth '+amount(change.quantity)+' · $25 net target · '+amount(m.quantity)+' contracts · Fees '+money(m.fee)+' · Cost '+money(m.cost)),
        note('Provisional '+money((m.rules?.risk_cents??1000)/100)+' risk model · '+ev(change.terms.modeled_net_ev)+(change.purchase_range?' · In purchase range':' · Outside purchase range')),
        note('Source '+when(change.source_at)+' · Received '+when(change.received_at)+(m.valid_until?' · Calculation expires '+when(m.valid_until):'')),
        details('Reference prices and exact inputs',{reference:r,market:m,revision:change.revision,terms:change.terms,cause:change.cause}));
      if (m.rule_id!=null) {
        body.append(node('strong','Local validation · '+title(m.local)),
          note('Reconciles saved inputs using the Markets valuation. Local checks use no independent requests.'),
          note('Rule '+m.rule_id+' · '+(m.exclusion?mainLabel(m.exclusion,title):change.purchase_range?'Eligible for comparison':'Outside purchase range')));
        if (m.rules) {
          const settings=node('details');
          settings.append(node('summary','Saved triggers · Version '+m.rule_id),note(triggerSummary(m.rules)));
          body.append(settings);
        }
        const proof=change.corroboration;
        if (proof) body.append(note('Ordinary collection repeated '+(proof.exchange_only?'the displayed price and size':'these terms')+
          ' '+amount((Date.parse(proof.observed_at)-Date.parse(change.observed_at))/1000)+
          ' seconds later · Exchange '+when(proof.received_at)+(proof.exchange_only?'':' · Reference '+when(proof.reference_at))+
          '. This does not prove independent verification.'));
        else body.append(note('No later matching observation recorded.'));
      }
      for (const [cause,at] of Object.entries(change.admission_faults||{})) {
        body.append(note('Admission delayed · '+mainLabel(cause,title)+' · '+when(at)));
      }
      if (item.range_gap_revision_id===change.id) {
        const missing={both:'exchange and sportsbook',exchange:'exchange',sportsbook:'sportsbook'}[item.range_gap_missing];
        const check=item.range_gap_attempt_id?' · Check #'+item.range_gap_attempt_id:'';
        body.append(node('strong','Purchase-range gap'+check+' · '+mainLabel(item.range_gap_reason,title)),
          note('No dispatch recorded for '+missing+'.'));
      } else if (!change.attempts.length) body.append(node('p','No check recorded · '+mainLabel(change.status,title)));
      for (const a of change.attempts) {
        const prices=node('details');
        prices.append(node('summary','Original and verified terms'),terms(a));
        body.append(node('h4','Check #'+a.id+' · '+(a.qualified?'Qualified':outcomes[a.outcome]+' · '+mainLabel(a.explanation,title))),
          verification(a,tools),prices);
        if (a.disposition==='late') body.append(note('Verification deadline missed · '+title(a.sportsbook_delay||a.reason)));
        const decision=ledger.decisions[a.episode];
        if (decision) body.append(comparison(decision,{title,when}));
        if (a.selected) {
          const failure=a.paper_reason&&a.paper_reason!==a.paper_status?' · '+title(a.paper_reason):'';
          body.append(node('p','Execution · '+title(a.paper_status)+failure+' · '+when(a.paper_finished_at)),
            note('Separate book · '+(a.execution_requested_at?when(a.execution_requested_at)+' · Reply '+when(a.execution_received_at):'No dispatch recorded')));
          if (a.execution_available_native_quantity!=null) body.append(note('Available contracts · '+
            (a.execution_availability_is_lower_bound?'At least ':'')+amount(a.execution_available_native_quantity)+
            ' · Posted '+(a.execution_posted_odds??'Unavailable')));
        }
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
  };
  return panel;
}

function coverage(ledger,reviewer,settings,{block,measures}) {
  const c=ledger.counts;
  const range=['In purchase range',c.purchase_range];
  const decisions=[['Economic skip',c.skipped],['Qualified',c.qualified],['Selected',c.selected]];
  const section=reviewer?node('details'):block('Positive opportunities');
  if (reviewer) section.append(node('summary','Coverage, decisions and API usage'));
  const metricRows=Object.entries(metricLabels).map(([key,label])=>{
    const {numerator:n,denominator:d}=ledger.metrics[key];
    return [label,d===null?'No independent census':count(n)+' / '+count(d),d?pct(n/d):'Unavailable'];
  });
  section.append(measures(reviewer?[range,...decisions]:[
    ['Recorded',c.opportunities],range,['Both requests sent',c.covered],['Conclusive check',c.verified],...decisions,['Filled',c.filled]]),
    note('Distinct opportunities in this selection. Milestones can overlap across revisions.'+(reviewer?' Rows show the latest matching prices. Range gaps count missing paired requests in purchase range. Open run faults ignore display filters.':'')),
    table(['Measure','Count','Rate'],metricRows),
    note('Coverage counts opportunities with both requests sent, including late or inconclusive checks. Purchase range requires both sends on a provisionally eligible revision. Conclusiveness uses all two-leg attempts. Execution compares fills with selected attempts.'),
    note('Revisions '+count(c.revisions)+' · Member attempts '+count(c.attempts)+' · Comparisons '+count(c.groups)+' · Sportsbook requests '+count(c.sportsbook_requests)+' · Known credits '+count(c.known_credits)+' · Unknown charges '+count(c.unknown_charges)));
  if (reviewer) section.append(note('Discovery scope · Kalshi and Polymarket US pregame offers at the $25 net target. Alternate limit ±'+
    settings.alternate_odds_limit+' posted. Fee-disabled observations are local only. Novig uses a separate sizing model and has no automated checks here. Custom sizing does not create another opportunity.'));
  return section;
}

export function opportunities(data,tools) {
  const {block,choose,navigate,url}=tools;
  const ledger=data.market_opportunities;
  const run=data.run.id;
  if (!ledger||data.cut_changed) return [block('Results changed',node('p','Refresh to view a consistent set of opportunities and grades.'),
    link('Refresh opportunities',url({run,panel:'positive',...ledger?.filters}),'research-button'))];
  const c=ledger.counts;
  const reviewer=reviewing(data.settings);
  const content=reviewer?[counts(data,tools),reviewFilters(ledger,run,tools)]:[filters(ledger,run,choose,navigate)];
  if (ledger.filters.game&&!reviewer) content.push(link('Show all games',url({run,panel:'positive',cut:ledger.cut}),'research-button'));
  if (ledger.frontier.pending) content.push(note('Markets updates are still being processed. Counts may increase.'));
  const gap=ledger.frontier.gap||data.gaps.length||data.run.pressure||data.verifier_overdue;
  if (gap) content.push(link('Coverage incomplete · Inspect gaps',url({run,panel:'coverage'}),'study-warning'));
  const bar=node('div',undefined,'workspace-links');
  const target={run,panel:'positive',...ledger.filters,cut:ledger.cut};
  if (ledger.page>1) bar.append(link('Previous',url({...target,page:ledger.page-1}),'research-button'));
  if (ledger.has_next) bar.append(link('Next',url({...target,page:ledger.page+1}),'research-button'));

  if (c.opportunities&&!reviewer) {
    const totals=node('div',undefined,'workspace-links');
    for (const [outcome,n] of Object.entries(ledger.outcomes))
      totals.append(link(outcomes[outcome]+' · '+count(n),url({...target,outcome})));
    content.push(totals);
  }
  if (bar.childElementCount) content.push(bar);
  if (!ledger.rows.length) content.push(node('p',ledger.filters.gap?'No purchase-range gaps recorded for these filters.':gap||ledger.frontier.pending?
    'No positives recorded in this selection. Coverage is incomplete. The total is unknown.':
    'No positive offers recorded in this selection. Complete discovery requires an independent census.'));
  else content.push(block(reviewer?'Positive opportunities · Page '+ledger.page:'Opportunity history',...ledger.rows.map(item=>timeline(item,ledger,tools))));
  content.push(coverage(ledger,reviewer,data.settings,tools));
  if (ledger.splits.length) {
    const split=node('details');
    split.append(node('summary','Verification by exchange and game'),
      table(['Exchange or game','Both sent / all','Both sent / purchase range'],ledger.splits.map(s=>[
        link(s.dimension==='game'?s.label:tools.title(s.label),url({...target,[s.dimension]:s.key})),count(s.covered)+' / '+count(s.opportunities),
        s.purchase_range?count(s.range_covered)+' / '+count(s.purchase_range):'Unavailable'])));
    content.push(split);
  }
  if (c.range_covered<c.purchase_range) {
    const target={run,panel:'positive',...ledger.filters,gap:'range',cut:ledger.cut};
    content.push(block('Missing requests in purchase range',
      table(['Last in-range reason','Opportunities'],Object.entries(ledger.range_uncovered_reasons).map(
        ([reason,n])=>[mainLabel(reason,tools.title),count(n)])),
      note('One entry per opportunity without both sends on a single in-range attempt. A later weaker quote cannot explain this gap.'),
      ledger.filters.gap?note('Expand each opportunity above for the revision and request evidence.'):
        link('Inspect purchase-range gaps',url(target),'research-button')));
  }
  if (c.covered<c.opportunities) content.push(block('Missing one or both requests across matching revisions',
    table(['Latest reason','Opportunities'],Object.entries(ledger.uncovered_reasons).sort((a,b)=>b[1]-a[1]).map(
      ([k,n])=>[mainLabel(k,tools.title),count(n)])),
    note('Expand the opportunity above for each request, its timing and any blocker.')));
  if (c.filled) {
    const r=ledger.results;
    content.push(block('Paper results',
      note(count(c.settled)+' settled · '+count(c.pending_results)+' pending · '+count(c.unresolved)+' unresolved'),
      table(['Same wins and losses','Actual','Expected','Difference'],[
        ['Profit',money(r.pnl_usd),money(r.expected_usd),money(r.difference_usd)],
        ['ROI',pct(r.actual_roi),pct(r.expected_roi),r.graded?((r.actual_roi-r.expected_roi)*100).toFixed(2)+' pp':'Unavailable']]),
      note(count(r.graded)+' decisive purchases · '+money(r.staked_usd)+' all-in risk · Pushes and voids excluded.')));
  }
  if (c.attempts) content.push(block('Verification and execution',
    table(['Member outcome','Attempts'],Object.entries(ledger.attempt_outcomes).map(([k,n])=>[outcomes[k],count(n)])),
    note('Each comparison member counts once per attempt. A shared sportsbook request can serve several members.')));
  return content;
}
