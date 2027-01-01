import {byId, label, link, money, node, pairs, pct, readJSON, recordedDetails} from './workspace-ui.js';
import {resultCollection} from './support-result.js';
import {paperExecution} from './novig-paper-result.js';
import {t10TrailHref} from './paper-t10-link.js';

const query = new URLSearchParams(location.search);
const back = query.get('back');
query.delete('back');
query.delete('section');
const api = '/api/paper-trading/support';
const research = '/api/research/workspace';
const output = byId('evidence');
const utc = at => at ? new Date(at).toISOString().replace('T', ' ').replace('Z', ' UTC') : 'Unavailable';
const facts = values => pairs(Object.fromEntries(Object.entries(values).map(([key, value]) =>
  [key, /^\d{4}-\d{2}-\d{2}T/.test(value) ? utc(value) : value ?? 'Unavailable'])), 'support-facts');
const lookup = (title, selection) => link(title, '/admin?' + new URLSearchParams({
  section:'support', ...selection, ...(returnTo ? {back:returnTo} : {}),
}));
// Only the filter query can vary. Keep the link's destination fixed.
const returnFilters = back?.startsWith('/paper-trading?')
  ? new URLSearchParams(back.slice('/paper-trading?'.length)) : null;
const returnTo = returnFilters ? '/paper-trading?' + returnFilters : back === '/paper-trading' ? back : null;
if (returnTo) {
  byId('return').href = returnTo;
  byId('return').textContent = 'Return to Paper Trading';
  const input = node('input');
  Object.assign(input, {type:'hidden', name:'back', value:returnTo});
  byId('lookup').querySelector('form').append(input);
}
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

async function status() {
  const current = byId('current');
  try {
    const s = await readJSON('/api/paper-trading/state');
    const owner = s.legacy ? 'Legacy ' + s.legacy + ' active' : s.enabled ? 'Enabled' :
      s.automatic ? 'Automatic start pending' : s.schedules.length ? 'Earlier schedule active' : 'Current Paper Trading off';
    current.textContent = [owner, 'Collection ' + s.collection, 'Worker ' + s.worker].join(' · ');
    if (s.enabled) current.append(' · New checks ' + (s.halted_at ? 'blocked' : s.can_proceed ? 'ready' : 'unconfirmed'));
    current.append(node('br'), 'Checked ' + utc(s.as_of));
    if (s.worker_at) current.append(node('br'), 'Worker update ' + utc(s.worker_at));
    for (const warning of s.blockers) current.append(node('br'), warning);
    if ((s.enabled || s.legacy) && s.expected_run) {
      current.append(node('br'), lookup('Inspect current delivery and incidents', {run:s.expected_run}));
    }
    for (const entry of s.schedules) current.append(node('br'), lookup('Inspect ' + entry.name, {campaign:entry.id}));
  } catch {
    current.textContent = 'Current status unavailable. Open Paper Trading to check before acting.';
  }
}
status();
document.querySelector('.support-summary nav').append(lookup('Paper capacity', {storage:'1'}));

function article(title, ...content) {
  const box = node('article');
  box.append(node('h3', title), ...content);
  output.append(box);
  return box;
}

function gapSummary(gap) {
  const loss = gap.missed == null ? 'Missed offers unknown' : gap.missed + ' missed';
  return node('p', [gap.venue, label(gap.reason), utc(gap.started_at),
    gap.ended_at ? utc(gap.ended_at) : 'No recovery recorded', loss].join(' · '));
}

function deliveryEvidence(block, delivery, stopped) {
  const gap = delivery.gap;
  if (gap) {
    block.append(node('h3', stopped ? 'Delivery halted in this stopped period' : 'Delivery halted · New checks blocked'),
      node('p', utc(gap.observed_at) + ' · ' + gap.reason + ' · Missed offers unknown'));
    const step = gap.context;
    if (step) {
      block.append(node('p', 'Rolled back · ' + label(step.operation) + ' · ' + label(step.stage)),
        facts({'Source':step.source, 'Lane':step.lane, 'Packet':step.packet, 'Predecessor':step.predecessor,
          'Member (from 0)':step.ordinal, 'Timer origin':step.timer_origin}));
    } else block.append(node('p', 'Failure step unavailable. Only the original reason was recorded.'));
    block.append(node('p', 'Retained packets · ' + gap.packets + ' · Timers · ' + gap.timers),
      node('p', 'Last committed positions · These IDs do not count missed offers.'));
    for (const lane of delivery.lanes) block.append(node('p', label(lane.lane) +
      ' · Published ' + lane.published + ' · Consumed ' + lane.consumed));
    block.append(node('p', stopped ? 'This period ended. Missed offers remain unknown.' :
      'Missed offers cannot be restored. Check current delivery in Paper Trading and manage it in Admin preferences.'),
      node('p', 'Reconcile outstanding checks, reservations and purchases. Check capacity and source holds. Never replay old requests.'));
  } else block.append(node('p', 'Delivery · ' + (delivery.pending ? 'Pending' : 'No recorded backlog')));
  block.append(recordedDetails('Delivery positions and gaps', delivery));
}

function showPeriod(data) {
  const {period:p, cut, delivery} = data;
  const block = article('Original policy · ' + p.settings.version,
    node('code', p.id), facts({'Observed from':p.started_at, 'Period end':p.stopped_at || 'No stop recorded'}),
    recordedDetails('Original settings', p.settings));
  if (!data.gaps) {
    block.append(lookup('Inspect period, incidents and full export', {run:p.id}));
    return;
  }
  if (data.rules) block.append(recordedDetails('Saved rules and effective dates', data.rules));
  if (delivery) deliveryEvidence(block, delivery, p.stopped_at);
  for (const gap of data.gaps) {
    if (delivery?.gap && gap.reason === 'delivery_halted' && gap.missed == null) continue;
    block.append(gapSummary(gap));
  }
  if (cut) block.append(node('p', 'Snapshot · ' + cut));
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

function showEvidence(data) {
  const {revision:r, observation:o} = data;
  const original = r?.evidence || o.original;
  const row = original.row, market = original.markets, paper = o?.paper;
  const detail = article(row.game || 'Saved line', node('p', [row.league, row.selection_label, row.family, row.line]
    .filter(Boolean).join(' · ')), facts({'Observed at':r?.observed_at || o.detected_at,
    'Offer ID':r?.offer_id || row.id, 'Rule version':market?.rule_id ?? 'Original policy',
    'Local check':market?.local || 'Not recorded', 'Decision':label(r?.status || o.disposition)}));
  if (market?.rules) detail.append(recordedDetails('Rules at observation', market.rules));
  detail.append(recordedDetails('Original prices and evidence', original));
  if (r) {
    if (r.admission_faults) detail.append(recordedDetails('Admission failures', r.admission_faults));
    if (r.corroboration) detail.append(recordedDetails('Later corroboration', r.corroboration));
    if (!data.attempts.length) detail.append(node('p', 'No independent check recorded for this revision.'));
    for (const attempt of data.attempts) detail.append(lookup('Observation ' + attempt.id + ' · ' +
      label(attempt.disposition) + ' · ' + utc(attempt.detected_at), {observation:attempt.id}));
    return;
  }
  detail.append(facts({'Observation ID':o.id, 'Independent checks':label(o.result?.reason || o.disposition),
    'Simulated execution':paper ? label(paper.status) : 'No attempt recorded',
    'Grade':paper?.grade ? label(paper.grade.state) : 'Unavailable', 'P&L':money(paper?.grade?.pnl_usd)}),
    recordedDetails('Checks, decision and fill evidence', o));
  if (market?.revision_id) detail.append(lookup('Trace original offer revision', {revision:market.revision_id}));
  if (o.grade_history?.length) {
    const grades = article('Grades and corrections');
    for (const g of o.grade_history) grades.append(recordedDetails([utc(g.recorded_at), label(g.grade.state),
      money(g.grade.pnl_usd)].join(' · '), g.grade));
  }
}

function showCampaign(data) {
  const c = data.campaign;
  article('Historical campaign · ' + c.payload.name, node('code', c.id),
    facts({'Original policy':c.payload.depth_policy || c.payload.experiment_policy, 'Created':c.created_at,
      'Retired':c.cutoff_at || 'No cutoff recorded'}), recordedDetails('Saved rules', c.payload));
  if (!c.archived_at && c.payload.experiment_policy === 'novig-final-ten-minutes-1' && c.payload.variant === 'win_25') {
    output.append(link('Export Novig week evidence', research + '/novig-week/report?campaign=' + c.id + '&export=1'));
  }
  if (!data.decisions.length) output.append(node('p', 'No saved decisions in this selection.'));
  for (const row of data.decisions) {
    const box = article(row.payload.title || row.game_id, node('p', label(row.state) + ' · ' + label(row.reason)),
      facts({'Decision time':row.decided_at, 'Posted odds':row.payload.board?.observed?.posted_odds ||
        row.payload.tickets?.map(t => t.posted_odds).filter(Boolean).join(' · ') || 'Unavailable',
        'Valid until':row.quote_expires_at, 'Game ID':row.game_id}));
    box.dataset.firstDecisionGame = row.game_id;
    if (row.result_collection) box.append(resultCollection(row.result_collection));
    for (const t of row.payload.tickets || []) {
      if (data.selection.ticket && data.selection.ticket !== t.id) continue;
      const grade = row.grade?.tickets?.[t.id];
      box.append(lookup('Ticket · ' + t.id, {campaign:c.id, ticket:t.id}),
        node('p', [t.label, t.venue, 'Stake ' + money(t.stake_usd), 'To win ' + money(t.win_profit_usd),
          (row.payload.fees_included ? 'EV after fees ' : 'EV before fees ') + pct(t.ev),
          grade ? label(grade.state) + ' · ' + money(grade.pnl_usd) : 'Awaiting result'].join(' · ')));
      if (data.executions[t.id]) box.append(c.archived_at ?
        recordedDetails('Archived Paper execution', data.executions[t.id]) : paperExecution(data.executions[t.id], c.id));
      if (!c.archived_at && c.payload.variant) box.append(link('Saved price audit', research + '/campaigns/' + c.id +
        '/price-audit/' + encodeURIComponent(t.id)));
    }
    box.append(recordedDetails('Decision details', row), link('Capture log', t10TrailHref(row)));
  }
}

function showReport(data) {
  const block = article('Historical report · ' + data.report.date, node('code', data.report.id),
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
        node('p', 'Delivery is part of the decision pool. Forecasts cannot authorize spending or activation.'),
        facts({'Decision room':mib(s.decision.remaining_bytes), 'Delivery room':mib(s.delivery.remaining_bytes),
          'Window room':mib(s.windows.remaining_bytes), 'Outstanding reservations':mib(s.reservations),
          'Oldest pending':s.oldest_pending || 'None recorded', 'Limiting pool':s.limiting_pool,
          'Estimated additional fills':s.forecast_fills?.join('–') || 'Unavailable until ten purchases and a day of attempts'}),
        recordedDetails('Admission limits and measurements', s));
    }
    if (data.periods) {
      output.append(node('h2', 'Coverage · ' + data.selection.start + ' through ' + data.selection.end + ' UTC'));
      if (!data.periods.length) output.append(node('p', 'No reviewer coverage recorded in this range.'));
      for (const g of data.gaps) {
        output.append(gapSummary(g));
        if (g.delivery) output.append(lookup(g.stopped_at ? 'Inspect stopped period' : 'Inspect delivery halt', {run:g.run_id}));
      }
      for (const p of data.periods) output.append(lookup('Inspect delivery, incidents and recovery · ' +
        utc(p.started_at) + ' – ' + (p.stopped_at ? utc(p.stopped_at) : 'No stop recorded'), {run:p.id}));
    }
    if (data.period) showPeriod(data);
    if (data.revision || data.observation) showEvidence(data);
    if (data.campaign) showCampaign(data);
    if (data.report) showReport(data);
    if (data.matches) {
      if (!data.matches.length) output.append(node('p', 'No saved evidence matches this selection.'));
      for (const row of data.matches) output.append(lookup([row.game, row.selection, row.policy, utc(row.observed_at),
        label(row.status)].filter(Boolean).join(' · '), {[row.kind]:row.id}));
    }
  } catch (error) {
    output.replaceChildren();
    message.textContent = 'Evidence unavailable. ' + error.message;
  }
}
if (query.size) lookupEvidence();
