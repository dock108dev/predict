import {byId, count, evidenceReturn, link, node, pairs} from './workspace-ui.js';
import {readable, venue} from './workspace-format.js';
import {assessmentEvidence, assessmentOutcome, protectedCaptureEvidence} from './paper-t10-evidence.js';
import {t10TrailLink} from './paper-t10-link.js';

const CONTRACT = 'predict-receipt-audit-1';
const FORM_FIELDS = ['start', 'end', 'source', 'disposition', 'game', 'identity'];
const SCOPE_FIELDS = [...FORM_FIELDS, 'receipt', 'revision', 'page', 'limit'];
const form = byId('audit-filters');
const filters = byId('audit-filter-panel');
const results = byId('audit-results');
const status = byId('audit-status');
const scopeLine = byId('audit-scope');
const incoming = byId('audit-incoming');
const pagination = byId('audit-pages');
const exportButton = byId('audit-export');
const narrowButton = byId('audit-narrow');
const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
const formatTime = new Intl.DateTimeFormat('en-US', {
  year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
  second: '2-digit', fractionalSecondDigits: 3, timeZoneName: 'short',
});
const formatRange = new Intl.DateTimeFormat('en-US', {
  year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short',
});

const labels = {
  empty: 'Valid empty',
  valid_empty: 'Valid empty',
  rejected: 'Rejected',
  accepted: 'Accepted',
  mixed: 'Mixed',
  pending: 'Pending',
  unchanged: 'Unchanged confirmation',
  withdrawn: 'Withdrawn',
  unmatched: 'Unmatched',
  excluded: 'Excluded',
  not_parsed: 'No parse',
  http_book: 'HTTP book',
  http_book_batch: 'HTTP book batch',
  http_fallback: 'HTTP fallback',
  unknown: 'Missing evidence',
  missing: 'Missing evidence',
  unavailable: 'Unavailable',
  json: 'Invalid JSON',
  response_byte_limit: 'The report exceeds the response size limit.',
  query_time_bound: 'The audit read reached its time limit. Try again or narrow the interval.',
};

let active;
let displayed;
let narrowSelection;
const originalTimes = new Map();

function source(name) {
  if (name === 'sportsgameodds') return 'SportsGameOdds';
  if (name === 'polymarket_us') return 'Polymarket US';
  return name ? venue(name) : 'Not recorded';
}

function description(value) {
  return labels[value] ?? readable(value).replace(/^./, char => char.toUpperCase());
}

function clock(value) {
  const timestamp = Date.parse(value);
  return Number.isFinite(timestamp) ? formatTime.format(timestamp) : 'Not recorded';
}

function localInputValue(value) {
  const date = new Date(value);
  if (!value || !Number.isFinite(date.getTime())) return '';
  return new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 19);
}

function queryFromScope(scope) {
  const query = new URLSearchParams();
  for (const key of SCOPE_FIELDS) {
    if (scope[key] != null && scope[key] !== '' && !(key === 'page' && scope[key] === 1)) {
      query.set(key, scope[key]);
    }
  }
  return query;
}

// Keep the return target local. This is navigation context, never an
// audit selector, a permission or part of the evidence export.
const requestedReturn = new URLSearchParams(location.search).get('back');
const supportReturn = evidenceReturn(requestedReturn, 'support');
const back = supportReturn || evidenceReturn(requestedReturn, 't-10');
const originName = supportReturn ? 'Support' : back ? 'T−10 trail' : null;
if (originName) byId('audit-incoming').after(link('Return to ' + originName, back));

function url(query) {
  const params = new URLSearchParams(query);
  params.set('section', 'data-flow');
  if (originName) params.set('back',back);
  return '/admin?' + params;
}

function readSelection() {
  const query = new URLSearchParams(location.search);
  query.delete('section');
  query.delete('back');
  return query;
}

function linked(title, query) {
  const element = link(title, url(query));
  element.dataset.auditLink = '';
  return element;
}

function drilldown(scope, key, value) {
  const query = queryFromScope(scope);
  for (const field of ['receipt', 'revision', 'page']) query.delete(field);
  query.set(key, value);
  return query;
}

function setFilters(query) {
  for (const field of FORM_FIELDS) {
    const value = query.get(field) || '';
    const input = form.elements[field];
    if (field === 'start' || field === 'end') {
      input.value = localInputValue(value);
      originalTimes.set(field, {raw: value, input: input.value});
    } else {
      input.value = value;
    }
  }
}

function formSelection() {
  const query = new URLSearchParams();
  for (const name of FORM_FIELDS) {
    const input = form.elements[name].value.trim();
    if (!input) continue;
    if (name === 'start' || name === 'end') {
      const original = originalTimes.get(name);
      query.set(name, original?.input === input && original.raw
        ? original.raw : new Date(input).toISOString());
    } else {
      query.set(name, input);
    }
  }
  return query;
}

function reportScope(report) {
  const {scope} = report;
  const filters = [
    scope.source && source(scope.source), scope.disposition && description(scope.disposition),
    scope.game && `Game ${scope.game}`, scope.identity && `Identity ${scope.identity}`,
  ].filter(Boolean);
  const selected = scope.receipt || scope.revision;
  const interval = [Date.parse(scope.start), Date.parse(scope.end)];
  const period = selected || !interval.every(Number.isFinite) ? null :
    node('strong', formatRange.formatRange(...interval));
  const read = node('div', `Read ${clock(report.generated_at)} · Page ${scope.page}`, 'audit-meta');
  const activeFilters = filters.length ? node('div', filters.join(' · '), 'audit-meta') : null;
  return [period, read, activeFilters].filter(Boolean);
}

function scopeSummary(value) {
  if (typeof value === 'string') return value;
  return Object.entries(value || {}).map(([key, part]) =>
    `${description(key)} ${Array.isArray(part) ? part.join(', ') : part}`).join(' · ');
}

function section(report, key) {
  return report.sections[key] || {state: 'unavailable', rows: []};
}

function emptySection(part, otherwise) {
  const message = part.state === 'unavailable' ? 'Evidence unavailable.' : otherwise;
  return node('p', part.reason ? `${message} ${description(part.reason)}.` : message);
}

function sectionLimit(part) {
  if (part.state !== 'partial' && part.state !== 'unavailable') return null;
  const message = part.next_page ? 'More evidence is available on the next page.' :
    part.state === 'partial' ? 'This section has partial evidence.' : 'This section could not be read.';
  return node('p', part.reason && !part.next_page ? `${message} ${description(part.reason)}.` : message,
    'research-muted');
}

function receiptState(row) {
  return row.outcome || (row.parse_disposition === 'not_parsed'
    ? row.transport_disposition : row.parse_disposition) || row.transport_disposition;
}

function outcomeBadge(state) {
  const badge = node('span', description(state), 'audit-badge');
  badge.dataset.state = state || 'unknown';
  return badge;
}

function metrics(values) {
  const metrics = pairs(values, 'workspace-stats');
  metrics.classList.add('audit-metrics');
  return metrics;
}

function receiptFlow(row, uses) {
  const stages = [
    ['Response', row.transport_disposition, row.received_at, row.http_status && `HTTP ${row.http_status}`],
    ['Parse', row.parse_disposition, row.parsed_at, row.parse_reason && description(row.parse_reason)],
    ['Working admission', row.admission_disposition, null, row.pending_owner && description(row.pending_owner)],
    ['Publication', null, uses.rows[0]?.published_at, uses.rows.length
      ? `${count(uses.rows.length)} linked on this page` : 'No linked offer on this page'],
  ];
  const flow = node('ol', undefined, 'audit-flow');
  flow.setAttribute('aria-label', 'Receipt stages');
  for (const [label, state, at, note] of stages) {
    const stage = node('li');
    stage.append(node('strong', label));
    if (state) stage.append(outcomeBadge(state));
    if (note) stage.append(node('span', note));
    if (at) stage.append(node('small', clock(at)));
    if (!state && !note && !at) stage.append(node('small', 'No retained evidence'));
    flow.append(stage);
  }
  return flow;
}

function incomingList(report, part) {
  const heading = node('h2', 'Incoming data');
  if (!part.rows.length) return [heading, emptySection(part, 'No receipts in this selection.')];
  const list = node('ul', undefined, 'audit-receipts');
  for (const row of part.rows) {
    const entry = node('li');
    entry.dataset.receiptId = row.receipt_id;
    const name = node('div', undefined, 'audit-receipt-source');
    name.append(node('strong', source(row.source)));
    if (row.lane) name.append(node('small', description(row.lane)));
    const scope = scopeSummary(row.scope);
    const outcome = node('div', undefined, 'audit-receipt-result');
    outcome.append(outcomeBadge(receiptState(row)));
    if (row.parse_reason) outcome.append(node('small', description(row.parse_reason)));
    const items = node('div', row.item_count == null ? 'Item count unknown' :
      `${count(row.item_count)} ${row.item_count === 1 ? 'item' : 'items'}`, 'audit-receipt-items');
    if (row.unaccounted_count) items.append(node('small', `${count(row.unaccounted_count)} without item evidence`));
    const open = linked('Open receipt', drilldown(report.scope, 'receipt', row.receipt_id));
    open.setAttribute('aria-label', `Open receipt ${row.receipt_id}`);
    entry.append(name, node('time', clock(row.received_at), 'audit-receipt-clock'),
      node('div', scope, 'audit-receipt-scope'), outcome, items, open);
    list.append(entry);
  }
  const sourceCount = new Set(part.rows.map(row => row.source).filter(Boolean)).size;
  const missing = part.rows.reduce((total, row) => total + (row.unaccounted_count || 0), 0);
  return [heading, metrics({
    'Receipts on this page': count(part.rows.length),
    'Sources on this page': count(sourceCount),
    'Reported items without evidence': count(missing),
  }), list, sectionLimit(part)].filter(Boolean);
}

function facts(values) {
  return pairs(Object.fromEntries(Object.entries(values).filter(([, value]) => value != null && value !== '')));
}

function compactValue(key, value) {
  if (key.endsWith('_at')) return clock(value);
  if (['disposition', 'state', 'reason', 'status', 'kind'].includes(key) && typeof value === 'string') {
    return description(value);
  }
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  if (Array.isArray(value)) return value.map(part => typeof part === 'object' ? scopeSummary(part) : part).join(', ');
  if (value && typeof value === 'object') return scopeSummary(value);
  return value;
}

function evidenceFacts(values) {
  return facts(Object.fromEntries(Object.entries(values).map(([key, value]) =>
    [description(key), compactValue(key, value)])));
}

function receiptDetails(report, detail, items, uses) {
  const heading = node('h2', 'Receipt detail');
  const row = detail.rows[0];
  if (!row) return [heading, emptySection(detail, 'No retained receipt matches this identity.')];
  const summary = node('section', undefined, 'workspace-card');
  const sourceLine = [source(row.source), row.lane && description(row.lane), clock(row.received_at)]
    .filter(Boolean).join(' · ');
  const parsed = ['accepted', 'valid_empty', 'empty', 'mixed', 'rejected'].includes(row.parse_disposition);
  const headingLine = node('div', undefined, 'audit-card-heading');
  headingLine.append(node('h3', sourceLine), outcomeBadge(receiptState(row)));
  summary.append(headingLine, metrics({
    'Returned items': row.item_count == null ? 'Unknown' : count(row.item_count),
    'Items accounted for': row.accounted_count == null ? 'Unknown' : count(row.accounted_count),
    'Items without evidence': row.unaccounted_count == null ? 'Unknown' : count(row.unaccounted_count),
  }), receiptFlow(row, uses));
  const metadata = node('details', undefined, 'audit-metadata');
  metadata.append(node('summary', 'Receipt IDs and evidence'), facts({
    'Scope': scopeSummary(row.scope),
    'Pending items': row.pending_count == null ? null : count(row.pending_count),
    'Dispatch': row.dispatched_at && clock(row.dispatched_at),
    'Receipt history expires': row.book_expires_at && clock(row.book_expires_at),
    'Transport reason': row.transport_reason && description(row.transport_reason),
    'Safe field or item': row.item_locator || row.parse_locator,
    'Downstream writes': row.downstream_write_count == null ? null : count(row.downstream_write_count),
    'Last proven stage': row.last_stage ? description(row.last_stage) :
      parsed && (row.unaccounted_count || row.parse_disposition === 'rejected') ? 'Parse' : null,
    'Receipt': row.receipt_id,
    'Logical pull': row.pull_id,
    'Physical attempt': row.attempt_id,
    'Preceding attempt': row.parent_attempt_id,
    'Digest': row.digest || row.receipt_sha256,
  }));
  summary.append(metadata);
  const breakdown = node('section', undefined, 'audit-items');
  if (row.omitted_event_ids?.length) {
    breakdown.append(node('h3', 'Requested games missing from this response'),
      node('p', row.omitted_event_ids.join(', ')));
  }
  breakdown.append(node('h3', 'Items'));
  if (!items.rows.length) {
    const empty = row.item_count === 0 ? 'This receipt returned zero items.' :
      row.parse_disposition === 'rejected' ? 'Parsing stopped before item outcomes could be recorded.' :
        'No item outcomes are available for this page.';
    breakdown.append(emptySection(items, empty));
  }
  for (const item of items.rows) breakdown.append(itemDetails(item, report.scope));
  const limit = sectionLimit(items);
  if (limit) breakdown.append(limit);
  const other = node('div', undefined, 'audit-support');
  for (const [title, data] of Object.entries({
    Accounting: row.accounting, 'Original retention': row.retention, 'Research capture': row.research,
    'Board publication': row.board, 'Source continuity': row.continuity,
    'Collector health': row.unaccounted_count || row.pending_count ? report.health : null,
  })) {
    if (data == null || Array.isArray(data) && data.length === 0) continue;
    const details = node('details', undefined, 'workspace-card');
    const entries = Array.isArray(data) ? data : [data];
    const firstOutcome = entries[0].state || entries[0].disposition || entries[0].status;
    const outcome = entries.length > 1 ? `${entries.length} pulls` :
      firstOutcome && description(firstOutcome);
    details.append(node('summary', [title, outcome].filter(Boolean).join(' · ')));
    for (const entry of entries) {
      details.append(typeof entry === 'object' ? evidenceFacts(entry) : node('p', description(entry)));
    }
    other.append(details);
  }
  const blocks = [heading, summary, breakdown];
  if (report.sections.uses && uses.state !== 'outside_scope') {
    const publications = node('section');
    publications.append(node('h3', 'Published offers'));
    if (!uses.rows.length) publications.append(emptySection(uses, 'No published offers in retained evidence.'));
    for (const use of uses.rows) {
      const publication = node('details', undefined, 'workspace-card');
      publication.append(node('summary', [clock(use.published_at), use.market_id, use.side].filter(Boolean).join(' · ')),
        evidenceFacts(use),
        linked('Trace published offer revision', drilldown(report.scope, 'revision', use.revision)));
      publications.append(publication);
    }
    const limit = sectionLimit(uses);
    if (limit) publications.append(limit);
    blocks.push(publications);
  }
  blocks.push(other);
  return blocks;
}

function itemDetails(item, scope) {
  const outcome = [item.locator, description(item.disposition)].filter(Boolean).join(' · ');
  const wrapper = node('details', undefined, 'workspace-card audit-item');
  wrapper.dataset.itemLocator = item.locator;
  wrapper.append(node('summary', outcome), facts({
    'Reason': item.reason && description(item.reason),
    'Last proven stage': item.last_stage && description(item.last_stage),
    'Pending owner': (item.pending_owner || item.owner) && description(item.pending_owner || item.owner),
    'Game': item.game_id,
    'Market': item.market_id,
    'Line': item.line,
    'Side': item.side,
  }));
  const destinations = Array.isArray(item.destinations) ? item.destinations : item.destinations?.links || [];
  if (item.confirmed_main_families) {
    wrapper.append(facts({
      'Available main references': item.confirmed_main_families.join(', ') || 'None confirmed',
      'Main families without a confirmed price': item.unconfirmed_main_families.join(', ') || 'None',
      'Dashboard revaluation': description(item.reference_delivery),
      'Evidence': item.compact_evidence ? 'Committed page summary. Individual links unavailable.' : 'Item and page summary',
    }));
  }
  if (item.destinations?.reference_counts) wrapper.append(facts({
    'Reference outcomes': scopeSummary(item.destinations.reference_counts),
    'Destinations without evidence': item.compact_evidence ? null : count(item.destinations.unaccounted_destination_count),
  }));
  if (destinations.length) wrapper.append(node('h4', 'Exact destinations'));
  for (const destination of destinations) {
    const value = typeof destination === 'string' ? {id: destination} : destination;
    wrapper.append(evidenceFacts(value));
    const revision = value.offer_revision || (['offer', 'offer_revision'].includes(value.kind) || value.published_at
      ? value.revision : null);
    if (revision) wrapper.append(linked('Trace offer revision', drilldown(scope, 'revision', revision)));
  }
  return wrapper;
}

function reverseTrace(report, part, paper) {
  const blocks = [node('h2', 'Offer revision')];
  const summary = node('section', undefined, 'workspace-card');
  if (report.offer) summary.append(metrics({
    'Venue': source(report.offer.venue),
    'Published': clock(report.offer.created_at),
    'Match': report.offer.matching && description(report.offer.matching),
  }));
  const metadata = node('details', undefined, 'audit-metadata');
  metadata.append(node('summary', 'Exact offer details'), facts({
    'Revision': report.scope.revision,
    'Market family': report.offer?.family && description(report.offer.family),
    'Side': report.offer?.side,
    'Ask': report.offer?.ask,
  }));
  summary.append(metadata);
  blocks.push(summary);
  if (report.board) {
    const board = node('details', undefined, 'workspace-card');
    board.append(node('summary', 'Prepared Dashboard publication'), facts({
      'Result': report.board.state === 'observed' ? 'Revision present in the latest prepared Dashboard' :
        description(report.board.state),
      'Published': report.board.published_at && clock(report.board.published_at),
      'Publication ID': report.board.publication_id,
    }));
    if (report.board.state !== 'observed') board.open = true;
    blocks.push(board);
  }
  blocks.push(node('h3', 'Inputs'));
  if (!part.rows.length) blocks.push(emptySection(part, 'No input evidence is available for this revision.'));
  for (const row of part.rows) {
    const item = node('article', undefined, 'workspace-card');
    item.append(node('h3', description(row.kind)), facts({
      'Source': source(row.source),
      'Original receipt time': clock(row.received_at),
      'Source time': row.source_at && clock(row.source_at),
      'Evidence gap': row.reason && description(row.reason),
    }));
    if (row.input_id || row.input_revision) {
      const identifiers = node('details',undefined,'audit-metadata');
      identifiers.append(node('summary','Input identifiers'),facts({'Input':row.input_id,'Input revision':row.input_revision}));
      item.append(identifiers);
    }
    if (row.receipt_id) {
      const open = linked('Open receipt', drilldown(report.scope, 'receipt', row.receipt_id));
      open.setAttribute('aria-label', `Open receipt ${row.receipt_id}`);
      item.append(open);
    }
    blocks.push(item);
  }
  const limit = sectionLimit(part);
  if (limit) blocks.push(limit);
  if (paper.rows.length) {
    blocks.push(node('h3', 'Paper outcomes'));
    for (const row of paper.rows) {
      const item = node('article', undefined, 'workspace-card');
      item.append(node('h4', assessmentOutcome(row.assessment_state)), facts({
        'Target': clock(row.target_at),
        'Terminal decision read': row.decision_read_at && clock(row.decision_read_at),
        'Decision committed': row.decision_committed_at && clock(row.decision_committed_at),
        'Terminal reason': row.reason && description(row.reason),
      }), ...assessmentEvidence(row, clock, description));
      const capture = protectedCaptureEvidence(row.protected_capture, clock, description);
      if (capture) item.append(capture);
      item.append(t10TrailLink(row));
      blocks.push(item);
    }
  }
  return blocks;
}

function render(report) {
  const {scope} = report;
  const detail = Boolean(scope.receipt);
  const reverse = Boolean(scope.revision);
  const parts = detail ? ['receipt', 'items', 'uses'] : reverse ? ['reverse', 'paper'] : ['incoming'];
  const reportSections = parts.map(key => section(report, key));
  const back = queryFromScope(scope);
  back.delete('receipt');
  back.delete('revision');
  back.delete('page');
  incoming.href = url(back);
  incoming.hidden = !(reverse || detail);
  filters.hidden = reverse || detail;
  byId('audit-zone').textContent = reverse || detail ? '' : `Filter times · ${timeZone}`;
  const children = detail ? receiptDetails(report, ...reportSections) :
    reverse ? reverseTrace(report, ...reportSections) : incomingList(report, ...reportSections);
  if (report.evidence_gaps?.length) {
    const evidence = node('details', undefined, 'workspace-card');
    const gaps = node('ul');
    for (const gap of report.evidence_gaps) {
      gaps.append(node('li', typeof gap === 'string' ? description(gap) : scopeSummary(gap)));
    }
    evidence.append(node('summary', 'Evidence gaps'), gaps);
    if (report.capacity_gaps?.length) {
      evidence.append(node('h3', 'Capacity gaps'));
      for (const gap of report.capacity_gaps) evidence.append(evidenceFacts(gap));
    }
    if (report.coverage?.length) {
      evidence.append(node('h3', 'Earliest retained receipts'));
      for (const lane of report.coverage) {
        const minutes = report.book_evidence_minutes?.[`${lane.source}.${lane.lane}`];
        evidence.append(facts({
          'Source': source(lane.source), 'Lane': description(lane.lane), 'Receipt': clock(lane.first_retained_at),
          'New receipt history': minutes ? `Up to ${minutes} minutes` : null,
        }));
      }
    }
    children.push(evidence);
  }
  results.replaceChildren(...children);
  const next = reportSections.find(part => part.next_page)?.next_page;
  const page = scope.page || 1;
  const links = [];
  for (const [label, target] of [['Previous page', page > 1 && page - 1], ['Next page', next]]) {
    if (!target) continue;
    const query = queryFromScope(scope);
    query.set('page', target);
    links.push(linked(label, query));
  }
  pagination.replaceChildren(...links);
  pagination.hidden = links.length === 0;
  scopeLine.replaceChildren(...reportScope(report));
}

function explain(error) {
  if (error.name === 'TimeoutError') return labels.query_time_bound;
  return error.message || 'Audit evidence could not be read.';
}

async function load(query, navigation = 'replace') {
  active?.abort();
  const controller = new AbortController();
  active = controller;
  narrowButton.hidden = true;
  narrowSelection = undefined;
  status.textContent = 'Reading audit evidence…';
  const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]);
  try {
    const response = await fetch('/api/admin/data-flow?' + query, {signal, cache: 'no-store'});
    const raw = await response.text();
    let report;
    try {
      report = JSON.parse(raw);
    } catch {
      throw Error('Audit evidence could not be read.');
    }
    if (!response.ok || !report.sections || report.contract !== CONTRACT) {
      const reason = report.error || report.reason;
      const error = Error(labels[reason] || report.error || 'Audit evidence could not be read.');
      error.auditReason = reason;
      throw error;
    }
    if (active !== controller) return;
    const primary = report.scope.receipt ? 'receipt' : report.scope.revision ? 'reverse' : 'incoming';
    const part = section(report, primary);
    if (displayed && part.state === 'unavailable' && part.rows.length === 0) {
      throw Error(labels[part.reason] || 'The selected audit evidence is unavailable.');
    }
    render(report);
    displayed = {report, raw};
    const adopted = queryFromScope(report.scope);
    setFilters(adopted);
    if (navigation === 'push') {
      history.pushState(null, '', url(adopted));
      const heading = results.querySelector('h2');
      heading.tabIndex = -1;
      heading.focus({preventScroll:true});
      window.scrollTo({top:0});
    } else {
      history.replaceState(null, '', url(adopted));
    }
    status.textContent = '';
    exportButton.disabled = false;
  } catch (error) {
    if (active !== controller) return;
    status.textContent = displayed ? `${explain(error)} Showing the last successful report below.` : explain(error);
    const limit = Number(query.get('limit') || 25);
    if (error.auditReason === 'response_byte_limit' && limit > 1) {
      narrowSelection = new URLSearchParams(query);
      narrowSelection.set('limit', Math.ceil(limit / 2));
      narrowSelection.delete('page');
      narrowButton.hidden = false;
    }
  }
}

form.addEventListener('submit', event => {
  event.preventDefault();
  let query;
  try {
    query = formSelection();
  } catch {
    status.textContent = 'Choose valid interval times.';
    return;
  }
  void load(query, 'push');
});
byId('audit-refresh').addEventListener('click', () => void load(readSelection()));
narrowButton.addEventListener('click', () => {
  if (narrowSelection) void load(narrowSelection, 'push');
});
incoming.dataset.auditLink = '';
document.addEventListener('click', event => {
  const anchor = event.target.closest('a[data-audit-link]');
  if (!anchor || event.defaultPrevented || event.button !== 0 || event.metaKey ||
      event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  const query = new URL(anchor.href).searchParams;
  query.delete('section');
  query.delete('back');
  void load(query, 'push');
});
addEventListener('popstate', () => void load(readSelection()));
exportButton.addEventListener('click', () => {
  if (!displayed) return;
  const {report, raw} = displayed;
  const objectURL = URL.createObjectURL(new Blob([raw], {type: 'application/json'}));
  const download = link('', objectURL);
  download.download = `predict-data-flow-audit-page-${report.scope.page}.json`;
  download.click();
  setTimeout(() => URL.revokeObjectURL(objectURL), 1000);
});

const selection = readSelection();
setFilters(selection);
filters.open = matchMedia('(min-width: 761px)').matches;
if (selection.has('receipt') || selection.has('revision')) {
  filters.hidden = true;
  results.replaceChildren(node('h2', selection.has('receipt') ? 'Receipt detail' : 'Offer revision'));
} else {
  byId('audit-zone').textContent = `Filter times · ${timeZone}`;
}
void load(selection);
