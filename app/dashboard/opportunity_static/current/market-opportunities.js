// Positive intervals, even when the collector could not dispatch an independent check.
import {count,link,money,node,pct,table} from './workspace-ui.js';
import {offers,reader} from './paper-reader.js';
import {mainLabel} from './main-first.js';

const metricLabels={
  discovery_completeness:'Discovery completeness',
  verification_coverage:'Verification coverage',
  purchase_range_verification_coverage:'Purchase-range verification coverage',
  verification_conclusiveness:'Verification conclusiveness',
  execution_success:'Execution success'
};
const outcomes={
  pending:'Pending check',blocked:'Checks blocked',inconclusive:'Inconclusive',economic_skip:'Economic skip',
  comparison_pending:'Decision pending',unselected:'Qualified but unselected',execution_pending:'Selected · awaiting execution',
  execution_failed:'Execution failed',filled:'Filled',already_filled:'Game already filled',
  superseded:'Superseded',stopped:'Stopped',purchase_closed:'Window closed'
};
const note=text=>node('p',text,'experiment-note');
function reviewFilters(ledger,{choose,navigate,url,download}) {
  const active=ledger.filters;
  const scope={panel:ledger.panel,cut:ledger.cut};
  const form=node('form',undefined,'review-filter');
  const fields=node('div',undefined,'review-inputs');
  const detail=node('details');
  const controls=node('div',undefined,'review-search');
  const selectors=new Map();
  const input=(key,text,type='text',parent=fields)=>{
    const wrapper=node('label'), el=node('input');
    if (type==='search') {
      wrapper.className='control-search';
      el.placeholder='Search by game or selection';
      el.setAttribute('aria-label',text);
    } else wrapper.append(text);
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
  select('outcome','Latest outcome',ledger.panel==='audit'?{screened_out:'Screened out',...outcomes}:outcomes);
  select('checked','Check status',{both:'Both requests sent',conclusive:'Conclusive',missing:'No paired requests'});
  select('gap','Coverage gap',{range:'Missing in purchase range'});
  select('sort','Sort by',{oldest:'Oldest first',ev:'Highest Markets EV'},'Newest first');
  select('family','Market',{moneyline:'Moneyline',spread:'Spread',total:'Total'});
  select('role','Line',{main:'Main',alternate:'Alternate'});
  select('sport','Sport',{american_football:'Football',basketball:'Basketball',ice_hockey:'Hockey',baseball:'Baseball'});
  input('league','League');
  input('book','Reference book');
  input('reason','Reason code');
  input('rule_id','Rule version','number');
  input('min_ev','Minimum Markets EV (%)','number');
  input('min_odds','Minimum odds','number');
  input('max_odds','Maximum odds','number');
  input('max_minutes','Max min to start','number');
  input('min_quantity','Minimum quantity','number');
  const extra={};
  for (const key of ['offer','incident','game']) if (active[key]) extra[key]=active[key];
  const chips=Object.entries(active).filter(([,v])=>v!=null&&v!=='');
  detail.append(node('summary','Filters & sort'+(chips.length?' · '+chips.length:''),'control-disclosure'),fields,
    note('Display only. Dates include both endpoints. Checks, counts and peak EV use matching revisions only. Rows show individual attempts. Counts and exports use distinct opportunities.'),
    node('button','Apply filters','control-primary'));
  controls.append(node('button','Search','control-primary'));
  const exportLink=link('Filtered CSV',download(),'research-button');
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
      download.download='paper-'+ledger.panel+'.csv';
      download.click();
      setTimeout(()=>URL.revokeObjectURL(download.href),60000);
      message.textContent='';
    } catch {
      message.textContent='CSV unavailable. Refresh to check the latest snapshot and retry.';
    } finally { exportLink.removeAttribute('aria-busy'); }
  };
  form.append(controls,detail,exportLink,message);
  if (chips.length) {
    const selected=node('div',undefined,'review-scope');
    for (const [key,value] of chips) {
      const el=selectors.get(key);
      const label=el?.getAttribute('aria-label')||el?.closest('label')?.firstChild.textContent||({game:'Selected game',offer:'Markets line',incident:'Incident'})[key]||key;
      const text=el?.selectedOptions?.[0]?.textContent||(el?value:'');
      const target={...active};
      delete target[key];
      selected.append(link(label+' · '+text+' ×',url({...scope,...target})));
    }
    selected.append(link('Clear filters',url(scope)));
    form.append(selected);
  }
  form.onsubmit=event=>{
    event.preventDefault();
    const target={...scope,...extra};
    for (const [key,el] of selectors) if (el.value.trim()) target[key]=el.value.trim();
    navigate(target);
  };
  return form;
}

function counts(data,{url}) {
  const ledger=data.market_opportunities;
  const c=ledger.counts;
  const target={panel:ledger.panel,...ledger.filters,cut:ledger.cut};
  const strip=node('nav',undefined,'review-counts');
  strip.setAttribute('aria-label','Opportunity counts in this selection');
  const item=(label,n,to,d)=>{
    const anchor=to&&n&&d!==0?link('',url(to)):node('div');
    const value=node('strong',n==null?'Unavailable':d===0?'—':count(n)+(d!=null?' / '+count(d):''));
    if (d===0 && n!=null) value.title='No offers in this selection';
    anchor.append(node('span',label),value);
    strip.append(anchor);
  };
  item(ledger.panel==='audit'?'Positives':'Eligible',c.opportunities);
  item('Both sent',c.covered,target.checked?null:{...target,checked:'both'},c.opportunities);
  item('Conclusive',c.verified,target.checked==='conclusive'?null:{...target,checked:'conclusive'},c.opportunities);
  item('Verified',c.qualified,null,c.opportunities);
  item('Purchases',c.filled,target.outcome==='filled'?null:{...target,outcome:'filled'});
  return strip;
}

function workflow() {
  const guide=node('details',undefined,'offer-flow');
  const steps=node('ol');
  for (const [stage,text] of [
    ['Markets', 'Record positive EV at the $25 net target. Estimate EV again at the saved paper risk, including fees and available depth.'],
    ['Screen', 'Check local inputs, market scope and the main or alternate window. An early line can be screened again at opening if still valid. The window comes before independent verification.'],
    ['Eligibility', 'To appear in Offers, a line must pass the screen and meet the saved EV, odds and depth rules for the full order. Weaker lines stay in Audit and can still be checked inside the window.'],
    ['Verification', 'When controls and capacity allow, get fresh exchange and sportsbook prices. Recheck EV and size against the saved rules. Both checks must be timely.'],
    ['Selection', 'Compare verified lines for the game using the saved priority. A verified line can lose to another line.'],
    ['Simulated fill', 'Read the exchange book again. Recheck price, depth, EV and time limits. Only a selected line can fail execution. A fill goes to Trades for grading.'],
  ]) {
    const step=node('li');
    step.append(node('strong',stage+' · '),text);
    steps.append(step);
  }
  guide.append(node('summary','How an offer becomes a trade','control-disclosure'),steps);
  return guide;
}

function furthest(item,matches) {
  if (item.filled) return 'Filled';
  if (item.selected) return matches.some(r=>r.attempts.some(a=>a.selected&&a.execution_requested_at))?
    'Execution attempted':'Selected for execution';
  if (item.qualified) return 'Verified';
  if (item.verified) return 'Verification verdict';
  if (item.covered) return 'Both requests sent';
  if (item.attempt_count) return 'Admitted for checks';
  return item.purchase_range?'Eligible':'Screened';
}

function coverage(ledger,settings,{block,measures}) {
  const c=ledger.counts;
  const range=['In purchase range',c.purchase_range];
  const decisions=[['Economic skip',c.skipped],['Qualified',c.qualified],['Selected',c.selected]];
  const section=node('details');
  section.append(node('summary','Coverage, decisions and API usage'));
  const metricRows=Object.entries(metricLabels).map(([key,label])=>{
    const {numerator:n,denominator:d}=ledger.metrics[key];
    return [label,d===null?'No independent census':count(n)+' / '+count(d),d?pct(n/d):'Unavailable'];
  });
  section.append(measures([range,...decisions]),
    note('Distinct opportunities in this selection. Milestones can overlap across revisions.'+' Each row shows its own saved prices. Range gaps count missing paired requests in purchase range.'),
    table(['Measure','Count','Rate'],metricRows),
    note('Coverage counts opportunities with both requests sent, including late or inconclusive checks. Purchase range requires both sends on a provisionally eligible revision. Conclusiveness uses all two-leg attempts. Execution compares fills with selected attempts.'),
    note('Revisions '+count(c.revisions)+' · Member attempts '+count(c.attempts)+' · Comparisons '+count(c.groups)+' · Sportsbook requests '+count(c.sportsbook_requests)+' · Known credits '+count(c.known_credits)+' · Unknown charges '+count(c.unknown_charges)));
  section.append(note('Discovery scope · Kalshi and Polymarket US pregame offers at the $25 net target. Alternate limit ±'+
    (settings.alternate_odds_limit??'unavailable')+' posted. Fee-disabled observations are local only. Novig uses a separate sizing model and has no automated checks here. Custom sizing does not create another opportunity.'));
  return section;
}

export function opportunities(data,tools) {
  const {block,url}=tools;
  const ledger=data.market_opportunities;
  const c=ledger.counts;
  const audit=ledger.panel==='audit';
  const content=[reviewFilters(ledger,tools),counts(data,tools)];
  const gap=ledger.frontier.gap||data.gaps.length;
  if (audit && gap) content.push(note('Coverage gaps in this range. Missed offers are unknown.'));
  if (audit && ledger.frontier.pending && !ledger.frontier.gap) {
    content.push(note('Updates were pending at this snapshot. Counts may change on refresh.'));
  }
  const bar=node('div',undefined,'workspace-links');
  const target={panel:ledger.panel,...ledger.filters,cut:ledger.cut};
  if (ledger.page>1) bar.append(link('Previous',url({...target,page:ledger.page-1}),'research-button'));
  if (ledger.has_next) bar.append(link('Next',url({...target,page:ledger.page+1}),'research-button'));

  if (bar.childElementCount) content.push(bar);
  if (!ledger.rows.length&&!audit) {
    const empty=node('div',undefined,'paper-empty');
    empty.append(node('strong','No eligible offers recorded in this selection'),
      note('Offers must meet the rules saved at observation, including the EV minimum and trading window.'),
      link('Audit all positives',url({panel:'audit',cut:ledger.cut}),'research-button'));
    content.push(empty);
  } else if (!ledger.rows.length) content.push(node('p',ledger.filters.gap?'No purchase-range gaps recorded for these filters.':gap||ledger.frontier.pending?
    'No positives recorded in this selection. Coverage is incomplete. The total is unknown.':
    'No positive offers recorded in this selection. Complete discovery requires an independent census.'));
  else content.push(reader(offers(ledger,{...tools,outcomes,stage:furthest}),tools,
    (audit?'All positives':'Eligible offers')+' · Page '+ledger.page));
  content.push(workflow());
  content.push(coverage(ledger,data.settings,tools));
  if (ledger.splits.length) {
    const split=node('details');
    split.append(node('summary','Verification by exchange and game'),
      table(['Exchange or game','Both sent / all','Both sent / purchase range'],ledger.splits.map(s=>[
        link(s.dimension==='game'?s.label:tools.title(s.label),url({...target,[s.dimension]:s.key})),count(s.covered)+' / '+count(s.opportunities),
        s.purchase_range?count(s.range_covered)+' / '+count(s.purchase_range):'Unavailable'])));
    content.push(split);
  }
  if (audit&&c.range_covered<c.purchase_range) {
    content.push(block('Missing requests in purchase range',
      table(['Last in-range reason','Opportunities'],Object.entries(ledger.range_uncovered_reasons).map(
        ([reason,n])=>[mainLabel(reason,tools.title),count(n)])),
      note('One entry per opportunity without both sends on a single in-range attempt. A later weaker quote cannot explain this gap.'),
      ledger.filters.gap?note('Open Timeline for the revision and request evidence.'):
        link('Inspect purchase-range gaps',url({...target,gap:'range'}),'research-button')));
  }
  if (audit&&c.covered<c.opportunities) content.push(block('Why offers lacked paired checks',
    table(['Latest reason','Opportunities'],Object.entries(ledger.uncovered_reasons).sort((a,b)=>b[1]-a[1]).map(
      ([k,n])=>[mainLabel(k,tools.title),count(n)])),
    note('Includes normal exclusions such as unopened windows. These are not failed trades. Open Timeline for each revision.')));
  if (c.filled) {
    const r=ledger.results;
    content.push(block('Paper results',
      note(count(c.settled)+' settled · '+count(c.pending_results)+' pending · '+count(c.unresolved)+' unresolved'),
      r.graded?table(['Same wins and losses','Actual','Expected','Difference'],[
        ['Profit',money(r.pnl_usd),money(r.expected_usd),money(r.difference_usd)],
        ['ROI',pct(r.actual_roi),pct(r.expected_roi),((r.actual_roi-r.expected_roi)*100).toFixed(2)+' pp']]):note('No comparable wins or losses yet.'),
      note((r.graded?count(r.graded)+' decisive purchases · '+money(r.staked_usd)+' all-in risk · ':'')+'Pushes and voids excluded.')));
  }
  if (c.attempts) content.push(block('Verification and execution',
    table(['Member outcome','Attempts'],Object.entries(ledger.attempt_outcomes).map(([k,n])=>[outcomes[k],count(n)])),
    note('Each comparison member counts once per attempt. A shared sportsbook request can serve several members.')));
  return content;
}
