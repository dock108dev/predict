import {paperStatus,checkStatus,watchPaperState,progressDetails,currentAlerts} from './paper-review.js';
import {byId, label, link, money, node, orderedEvents, pairs, pct, readJSON, recordedDetails} from './workspace-ui.js';
import {pairPanel} from './price-pair.js';
import {quoteIdentity,quoteContext} from './dashboard-price-evidence.js';
import {selection,venue} from './workspace-format.js';
import {resultCollection} from './support-result.js';
import {paperExecution} from './novig-paper-result.js';
import {t10TrailHref} from './paper-t10-link.js';

const query = new URLSearchParams(location.search);
const back = query.get('back');
query.delete('back');
query.delete('section');
if (query.get('scope') === 'mens-d1') {
  for (const key of ['scope','coverage_game','coverage_filter']) query.delete(key);
}
const api = '/api/paper-trading/support';
const research = '/api/research/workspace';
const output = byId('evidence');
const utc = at => at && Number.isFinite(Date.parse(at)) ? new Date(at).toISOString().replace('T', ' ').replace('Z', ' UTC') : 'Unavailable';
const facts = values => pairs(Object.fromEntries(Object.entries(values).filter(([, value]) => value != null).map(([key, value]) =>
  [key, /^\d{4}-\d{2}-\d{2}T/.test(value) ? utc(value) : value ?? 'Unavailable'])), 'support-facts');
const lookup = (title, selection) => link(title, '/admin?' + new URLSearchParams({
  section:'support', ...selection, ...(returnTo ? {back:returnTo} : {}),
}));
// Only the filter query can vary. Keep the link's destination fixed.
const returnFilters = back?.startsWith('/paper-trading?')
  ? new URLSearchParams(back.slice('/paper-trading?'.length)) : null;
const preferences = '/admin?section=preferences';
const returnTo = returnFilters ? '/paper-trading?' + returnFilters :
  ['/paper-trading', preferences, preferences+'#paper-control'].includes(back) ? back : null;
if (returnTo) {
  byId('return').href = returnTo;
  byId('return').textContent = returnTo.startsWith(preferences) ? 'Return to Preferences' : 'Return to Paper Trading';
  const input = node('input');
  Object.assign(input, {type:'hidden', name:'back', value:returnTo});
  byId('lookup').querySelector('form').append(input);
}
if (query.size && !['date','offer','trade','storage'].some(key => query.has(key))) byId('lookup').open=false;
const kind = byId('kind'), identity = byId('identity');
function choose() {
  const date = kind.value === 'date';
  byId('prompt').textContent = date ? 'Date' : 'Exact identifier';
  identity.type = date ? 'date' : 'text';
  identity.name = kind.value;
  identity.value = query.get(kind.value) || '';
}
kind.onchange = choose;
const selected = Array.from(kind.options).find(option => query.has(option.value));
if (selected) kind.value = selected.value;
choose();

const status = watchPaperState(s => {
  const current = byId('current');
  const focus = current.contains(document.activeElement) ? document.activeElement : null;
  const expanded = current.querySelector('details')?.open;
  if (s) {
    current.textContent = [paperStatus(s), 'Collection ' + s.collection, 'Worker ' + s.worker].join(' · ');
    if (s.enabled) current.append(' · New checks ' + checkStatus(s).toLowerCase());
    for (const warning of currentAlerts(s)) current.append(node('p',warning,'support-warning'));
    const details = progressDetails(s);
    details.open = Boolean(expanded);
    current.append(details);
    if ((s.enabled || s.legacy) && s.expected_run) {
      current.append(lookup('Inspect current delivery and incidents', {run:s.expected_run}));
    }
    for (const entry of s.schedules) current.append(lookup('Inspect ' + entry.name, {campaign:entry.id}));
    if (focus) ([...current.querySelectorAll('a')].find(a => a.href === focus.href) ||
      details.querySelector('summary')).focus({preventScroll:true});
  } else {
    current.textContent = 'Current status unavailable. Open Paper Trading to check before acting.';
  }
});
void status();
document.addEventListener('visibilitychange', () => {if (!document.hidden) void status();});
document.querySelector('.support-summary nav').append(lookup('Paper capacity', {storage:'1'}));

function article(title, ...content) {
  const box = node('article');
  box.append(node('h3', title), ...content);
  output.append(box);
  return box;
}

function showGaps(block, gaps, periods, halt) {
  const byId = new Map(periods.map(p => [p.id, p]));
  const failures = new Map(gaps.filter(g => g.delivery).map(g => [g.run_id, g.reason]));
  if (halt) failures.set(periods[0].id, halt.reason);
  const groups = new Map();
  for (const gap of gaps) {
    const period = byId.get(gap.run_id) || periods[0];
    const failure = failures.get(period.id);
    // A halt and its operational marker describe one interruption.
    // Preserve independent intervals, measured losses and the raw export.
    if (failure && !gap.delivery && !gap.ended_at && gap.venue === 'all' && gap.missed == null &&
        (gap.reason === 'delivery_halted' || gap.reason === failure)) continue;
    const state = gap.ended_at ? 'Recovered' : period.stopped_at ? 'Period stopped' : 'Open at cutoff';
    const key = [state, label(gap.venue), label(gap.reason)].join(' · ');
    if (!groups.has(key)) groups.set(key, {open:state === 'Open at cutoff', entries:[]});
    groups.get(key).entries.push({gap, end:gap.ended_at || period.stopped_at});
  }
  for (const [key, {open, entries}] of groups) {
    const details = node('details');
    details.open = open;
    details.append(node('summary', key + ' · ' + entries.length));
    for (const {gap, end} of entries) {
      const loss = gap.missed == null ? 'Missed offers unknown' : gap.missed + ' missed';
      const line = node('p', utc(gap.started_at) + (end ? ' – ' + utc(end) : '') + ' · ' + loss);
      if (gap.run_id) line.append(' · ', lookup('Inspect period', {run:gap.run_id}));
      details.append(line);
    }
    block.append(details);
  }
}

function deliveryEvidence(block, delivery, stopped) {
  const gap = delivery.gap;
  if (gap) {
    block.append(node('h3', stopped ? 'Delivery halted in this stopped period' : 'Delivery halted at evidence cutoff'),
      node('p', utc(gap.observed_at) + ' · ' + label(gap.reason) + ' · Missed offers unknown','support-warning'));
    const step = gap.context;
    if (step) {
      block.append(node('p', 'Rolled back · ' + label(step.operation) + ' · ' + label(step.stage)),
        facts({'Source':step.source && venue(step.source), 'Lane':step.lane && venue(step.lane), 'Packet':step.packet, 'Predecessor':step.predecessor,
          'Member (from 0)':step.ordinal, 'Timer origin':step.timer_origin}));
      if (step.room_bytes != null) block.append(facts({
        'Requested bytes':step.requested_bytes, 'Room after reserve at failure (bytes)':step.room_bytes,
      }));
    } else block.append(node('p', 'Failure step unavailable. Only the original reason was recorded.'));
    block.append(facts({'Retained packets':gap.packets, 'Timers':gap.timers}),
      node('p', 'Last committed positions · These IDs do not count missed offers.'));
    for (const lane of delivery.lanes) block.append(node('p', label(lane.lane) +
      ' · Published ' + lane.published + ' · Consumed ' + lane.consumed));
    block.append(node('p', stopped ? 'This period ended. A later period can resume checks without recovering these offers.' :
      'Check capacity, holds and outstanding reservations in Admin. Never replay old requests.'));
  } else block.append(node('p', 'Delivery · ' + (delivery.pending ? 'Pending' : 'No recorded backlog')));
  block.append(recordedDetails('Delivery positions and gaps', delivery));
}

function showPeriod(data) {
  const {period:p, cut, delivery} = data;
  const block = article('Original policy · ' + p.settings.version,
    recordedDetails('Period identifier', p.id), facts({'Observed from':p.started_at, 'Period end':p.stopped_at || 'No stop recorded'}),
    recordedDetails('Original settings', p.settings));
  if (!data.gaps) {
    block.append(lookup('Inspect period, incidents and full export', {run:p.id}));
    return;
  }
  if (data.rules) block.append(recordedDetails('Saved rules and effective dates', data.rules));
  if (delivery) deliveryEvidence(block, delivery, p.stopped_at);
  showGaps(block, data.gaps, [p], delivery?.gap);
  if (cut) block.append(recordedDetails('Snapshot identifier',cut));
  const download = new URLSearchParams(data.paper ? {run:p.id, snapshot:'1', ...(cut ? {cut} : {})} :
    {run:p.id, export:'1'});
  block.append(link('Export full period ' + (data.paper ? 'ZIP' : 'CSV'), research + '/availability?' + download));
  if (data.incidents.length) output.append(node('h2', 'Missed checks and recovery'));
  for (const i of data.incidents) {
    const detail = article(label(i.state) + ' · ' + label(i.cause),
      node('p', [i.source, label(i.stage), i.scope].join(' · ')),
      facts({'Affected intervals':i.intervals, 'First failure':i.first_at, 'Last failure':i.last_at,
        'Comparable success':i.success_at || 'No recorded recovery'}),
      node('p', i.action), recordedDetails('Incident evidence', i));
    if (!data.selection.incident) detail.append(lookup('Inspect affected offers', {run:p.id, incident:i.id, cut}));
  }
  for (const r of data.revisions || []) {
    output.append(lookup([r.name, utc(r.observed_at), 'Revision ' + r.id].join(' · '), {revision:r.id}));
  }
}

function traceLink(title, exact) {
  return link(title,'/admin?' + new URLSearchParams({section:'data-flow', ...exact,
    back:location.pathname + location.search}));
}

function attemptEvents(o) {
  const {exchange, sportsbook} = o.result || {};
  const events = [
    [o.detected_at,'Detected'],
    [o.committed_at,'Admitted'],
    [exchange?.sent_at || o.sent_at,'Venue request'],
    [exchange?.response_at || o.response_at,'Venue reply',exchange?.reason || exchange?.disposition],
    [sportsbook?.requested_at,'SportsGameOdds request'],
    [sportsbook?.received_at,'SportsGameOdds reply',sportsbook?.reason || sportsbook?.status],
    [o.persisted_at,'Decision recorded',o.result?.reason || o.disposition],
    [o.paper?.requested_at,'Execution request'],
    [o.paper?.received_at,'Execution reply'],
    [o.paper?.finished_at,'Simulation',o.paper?.reason || o.paper?.status],
    ...(o.grade_history || []).map((g,index)=>[g.recorded_at,index ? 'Grade updated' : 'Grade',g.grade.state]),
  ];
  return orderedEvents(events.map(([at,title,reason])=>[at,title,reason && label(reason)]));
}

function showEvidence(data) {
  const {revision:r, observation:o} = data;
  const original = r?.evidence || o?.original;
  if (!original?.row) {
    article('Incomplete record', node('p','The original offer was not retained.'),recordedDetails('Saved evidence',r || o));
    return;
  }
  const row = original.row, market = original.markets, paper = o?.paper;
  const result = o?.result;
  const checked = result?.reference || result?.sportsbook?.reference;
  const state = r?.status || o?.disposition;
  const outcome = [paper?.grade?.state && label(paper.grade.state),
    paper?.grade?.pnl_usd != null && money(paper.grade.pnl_usd),
    paper?.status && 'Simulation ' + label(paper.status),
    state && label(state), result?.reason && result.reason !== state && label(result.reason)];
  const verdict = outcome.filter(Boolean).join(' · ').replace(/^./, c=>c.toUpperCase());
  const detail = article(row.game || 'Saved line',
    node('p',[quoteContext(row),selection(row),row.venue && venue(row.venue)].filter(Boolean).join(' · '),'research-muted'),
    node('p',verdict || 'No saved outcome','support-outcome'));
  const identity = quoteIdentity(row,original.record?.event);
  const prices = node('div',undefined,'support-prices');
  if (original.reference?.book) prices.append(pairPanel(original.reference,identity,'Original'));
  if (checked?.book) prices.append(pairPanel(checked,identity,'Independent check'));
  if (prices.childElementCount) detail.append(prices);

  const applied = paper?.liquidity, observed = row.liquidity;
  const amounts = facts({
    'Markets EV': market?.ev != null ? pct(market.ev) : null,
    'Posted': observed?.posted_odds || row.display?.posted_odds,
    'After fees': observed?.effective_odds || market?.effective_odds,
    'Observed EV': observed?.modeled_net_ev != null ? pct(observed.modeled_net_ev) : null,
    'Checked price': result?.liquidity?.posted_odds,
    'Checked after fees': result?.liquidity?.effective_odds,
    'Checked EV': checked?.book && result?.liquidity?.modeled_net_ev != null ? pct(result.liquidity.modeled_net_ev) : null,
    'Simulated risk': paper?.status === 'filled' && applied?.modeled_stake_usd != null ? money(applied.modeled_stake_usd) : null,
    'Expected profit': paper?.status === 'filled' && applied?.modeled_expected_profit_usd != null ? money(applied.modeled_expected_profit_usd) : null,
  });
  if (amounts.childElementCount) detail.append(amounts);
  if (r) {
    detail.append(facts({'Observed at':r.observed_at, 'Local check':market?.local && label(market.local)}));
    if (!data.attempts.length) detail.append(node('p', 'No independent check recorded for this revision.'));
    for (const attempt of data.attempts) detail.append(lookup('Observation ' + attempt.id + ' · ' +
      label(attempt.disposition) + ' · ' + utc(attempt.detected_at), {observation:attempt.id}));
  } else {
    detail.append(node('h4','Observation ' + o.id + ' · Timeline'), attemptEvents(o));
    const sports = result?.sportsbook;
    if (sports) detail.append(facts({'SportsGameOdds':label(sports.reason || sports.status),
      'Response status':sports.http_status,'Credits':sports.credits}));
    if (sports?.request_id) detail.append(traceLink('Inspect sportsbook receipt',{receipt:'sgo:'+sports.request_id}));
    if (market?.revision_id) detail.append(lookup('Trace original offer revision', {revision:market.revision_id}));
  }
  if (row.revision) detail.append(traceLink('Trace venue quote',{revision:row.revision}));
  const ids = node('details');
  ids.append(node('summary','Record identifiers'),facts({'Offer ID':r?.offer_id || row.id,
    'Paper revision':r?.id || market?.revision_id, 'Rule version':market?.rule_id ?? 'Original policy',
    'Request ID':result?.sportsbook?.request_id, 'Receipt digest':result?.sportsbook?.receipt_sha256}));
  detail.append(ids);
  if (market?.rules) detail.append(recordedDetails('Rules at observation', market.rules));
  detail.append(recordedDetails('Original prices and evidence', original));
  if (r?.admission_faults) detail.append(recordedDetails('Admission failures', r.admission_faults));
  if (r?.corroboration) detail.append(recordedDetails('Later corroboration', r.corroboration));
  if (o) detail.append(recordedDetails('Checks, decision and fill evidence', o));
  if (o?.grade_history?.length) {
    const grades = article('Grades and corrections');
    for (const g of o.grade_history) grades.append(recordedDetails([utc(g.recorded_at), label(g.grade.state),
      g.grade.pnl_usd != null && money(g.grade.pnl_usd)].filter(Boolean).join(' · '), g.grade));
  }
}

function showCampaign(data) {
  const c = data.campaign;
  article('Historical campaign · ' + c.payload.name, recordedDetails('Campaign identifier', c.id),
    facts({'Original policy':c.payload.depth_policy || c.payload.experiment_policy, 'Created':c.created_at,
      'Retired':c.cutoff_at || 'No cutoff recorded', 'Archived':c.archived_at}), recordedDetails('Saved rules', c.payload));
  if (data.selection.ticket) output.append(lookup('Return to campaign', {campaign:c.id,
    ...(data.selection.date ? {date:data.selection.date} : {})}));
  if (!c.archived_at && c.payload.experiment_policy === 'novig-final-ten-minutes-1' && c.payload.variant === 'win_25') {
    output.append(link('Export Novig week evidence', research + '/novig-week/report?campaign=' + c.id + '&export=1'));
  }
  if (!data.decisions.length) output.append(node('p', 'No saved decisions in this selection.'));
  for (const row of data.decisions) {
    const box = article(row.payload.title || row.game_id, node('p', label(row.state) + ' · ' + label(row.reason)),
      facts({'Decision time':row.decided_at, 'Posted odds':row.payload.board?.observed?.posted_odds ||
        row.payload.tickets?.map(t => t.posted_odds).filter(Boolean).join(' · ') || null,
        'Valid until':row.quote_expires_at}));
    box.dataset.firstDecisionGame = row.game_id;
    if (row.result_collection) box.append(resultCollection(row.result_collection));
    for (const t of row.payload.tickets || []) {
      if (data.selection.ticket && data.selection.ticket !== t.id) continue;
      const grade = row.grade?.tickets?.[t.id];
      const name = ['Ticket', t.label, t.venue && venue(t.venue), t.id.slice(0, 10)].filter(Boolean).join(' · ');
      box.append(data.selection.ticket ? node('h4',name) : lookup(name,{campaign:c.id, ticket:t.id}),
        facts({'Stake':money(t.stake_usd), 'To win':money(t.win_profit_usd),
          [row.payload.fees_included ? 'EV after fees' : 'EV before fees']:pct(t.ev),
          'Result':grade ? label(grade.state) + ' · ' + money(grade.pnl_usd) : 'Awaiting result'}));
      if (data.executions[t.id]) box.append(c.archived_at ?
        recordedDetails('Archived Paper execution', data.executions[t.id]) : paperExecution(data.executions[t.id], c.id));
      if (!c.archived_at && c.payload.variant) box.append(link('Saved price audit', research + '/campaigns/' + c.id +
        '/price-audit/' + encodeURIComponent(t.id)));
    }
    box.append(recordedDetails('Decision details', row), link('Capture log', t10TrailHref(row) + '&back=' + encodeURIComponent(location.pathname + location.search)));
  }
}

function showReport(data) {
  const block = article('Historical report · ' + data.report.date, recordedDetails('Report identifier', data.report.id),
    facts({'Observed at':data.report.as_of}), recordedDetails('Original policy', data.policy));
  if (data.ticket) block.append(recordedDetails('Saved ticket and evidence', data.ticket));
  if (data.game) block.append(recordedDetails('Frozen game evidence', data.game));
  if (data.result) block.append(recordedDetails('Saved result version', data.result));
  if (data.graded_ticket) block.append(recordedDetails('Ticket grade', data.graded_ticket));
  block.append(link('Export original report', research + '/runs/' + data.report.id + '?export=1'));
  for (const [name, url] of Object.entries(data.exports || {})) block.append(link('Export graded ' + name, url));
}

async function lookupEvidence() {
  const message = byId('message');
  message.textContent = 'Reading saved evidence…';
  try {
    const data = await readJSON(api + '?' + query);
    message.textContent = 'Evidence cutoff · ' + utc(data.as_of);
    const actions = node('nav');
    actions.setAttribute('aria-label', 'Evidence actions');
    actions.append(link('Export this selection (JSON)', api + '?' + query + '&export=' + data.evidence_sha256));
    const page = Number(query.get('page') || 1);
    if (page > 1) actions.append(lookup('Previous', {...data.selection, page:page-1}));
    if (data.more) actions.append(lookup('Next', {...data.selection, page:page+1}));
    output.append(actions);
    if (data.storage) {
      const s = data.storage;
      const mib = bytes => (bytes / 1048576).toFixed(2) + ' MiB';
      article('Shared paper evidence storage',
        node('p', 'Live delivery counts pending work. Allocated storage also includes stopped periods and reusable pages.'),
        facts({'Decision usage':mib(s.decision.used_bytes), 'Decision room':mib(s.decision.remaining_bytes),
          'Live delivery':mib(s.delivery.used_bytes), 'Delivery room':mib(s.delivery.remaining_bytes),
          'Allocated delivery':mib(s.physical_delivery_bytes), 'Window usage':mib(s.windows.used_bytes),
          'Window room':mib(s.windows.remaining_bytes), 'Outstanding reservations':mib(s.reservations),
          'Oldest pending':s.oldest_pending || 'None recorded', 'Limiting pool':s.limiting_pool,
          'Estimated additional fills':s.forecast_fills?.join('–') || 'Unavailable until ten purchases and a day of attempts'}),
        recordedDetails('Admission limits and measurements', s));
    }
    if (data.periods) {
      output.append(node('h2', 'Coverage · ' + data.selection.start + ' through ' + data.selection.end + ' UTC'));
      if (!data.periods.length) output.append(node('p', 'No reviewer coverage recorded in this range.'));
      showGaps(output, data.gaps, data.periods);
      for (const p of data.periods) output.append(lookup('Inspect delivery, incidents and recovery · ' +
        utc(p.started_at) + ' – ' + (p.stopped_at ? utc(p.stopped_at) : 'No stop recorded'), {run:p.id}));
    }
    if (data.revision || data.observation) showEvidence(data);
    if (data.period) showPeriod(data);
    if (data.campaign) showCampaign(data);
    if (data.report) showReport(data);
    if (data.matches) {
      if (!data.matches.length) output.append(node('p', 'No saved evidence matches this selection.'));
      for (const row of data.matches) output.append(lookup([row.game, row.selection, row.policy, utc(row.observed_at),
        label(row.status)].filter(Boolean).join(' · '), {[row.kind]:row.id}));
    }
  } catch (error) {
    output.replaceChildren();
    byId('lookup').open = true;
    message.textContent = error.status === 403 || error.status === 401 ?
      'Access denied. Sign in as the owner to inspect saved evidence.' : 'Evidence unavailable. ' + error.message;
  }
}
if (query.size) lookupEvidence();
