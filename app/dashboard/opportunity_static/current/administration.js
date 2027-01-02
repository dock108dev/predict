import {paperStatus, checkStatus, currentAlerts} from './paper-review.js';
import {clock} from './desk-preferences.js';
import {groupOperatingIssues, operatingIssueTitle} from './operating-issues.js';
import {byId, node, readJSON} from './workspace-ui.js';

const refresh = byId('admin-refresh');
const issuePanel = byId('admin-issues');
const controlsTimeout = 10_000;
const issueWindow = 24 * 60 * 60 * 1000;

function setStatus(area, label, note, tone = 'neutral') {
  const state = byId(`admin-${area}-state`);
  state.textContent = label;
  state.dataset.tone = tone;
  byId(`admin-${area}-note`).textContent = note;
}

function renderCollection(value) {
  const runtime = value.data_runtime;
  const stopped = runtime?.global_stopped || value.dispatch_enabled === false;
  const paused = runtime?.paused_sources?.length || 0;
  const pausedNote = paused === 1 ? '1 source paused.' : `${paused} sources paused.`;
  if (runtime?.healthy === false || value.service_state === 'unavailable') {
    setStatus('collection', 'Unavailable', 'Collector heartbeat unavailable.', 'warning');
  } else if (stopped && value.cleanup_errors?.length) {
    setStatus('collection', 'Stop unconfirmed', 'Open Collection controls to retry cleanup.', 'warning');
  } else if (runtime?.global_stopped) {
    setStatus('collection', 'Stopped', '');
  } else if (value.dispatch_enabled === true) {
    setStatus('collection', 'Running', paused ? pausedNote : '', paused ? 'warning' : 'positive');
  } else if (value.config?.enabled === false) {
    setStatus('collection', 'Disabled', 'Disabled in configuration.');
  } else if (runtime?.reason_code === 'data_runtime_not_dispatching') {
    setStatus('collection', 'Dispatch blocked', 'Heartbeat is current. Check source ownership and acquisition limits.', 'warning');
  } else if (value.dispatch_enabled === false) {
    setStatus('collection', 'Idle', '');
  } else {
    setStatus('collection', 'Unavailable', 'Collection state was not reported.', 'warning');
  }
}

function issueRow(title, detail, at) {
  const item = node('li');
  const description = node('div');
  description.append(node('strong', title));
  if (detail) description.append(node('span', detail, 'admin-issue-context'));
  const timestamp = at ? node('time', clock(at)) : node('span', 'Current');
  if (at) timestamp.dateTime = at;
  else timestamp.dataset.current = '';
  item.append(description, timestamp);
  return item;
}

function renderIssues(value) {
  const maintenance = value.background_work?.storage_maintenance?.reason === 'vacuum_requires_migration_role';
  const cutoff = Date.now() - issueWindow;
  const recent = groupOperatingIssues(value.issues, {ignoreProviders: ['the_odds_api'], requireTimestamp: true})
    .filter(issue => Date.parse(issue.last_at) >= cutoff && !(maintenance && issue.code === 'vacuum_requires_migration_role'));
  const rows = maintenance ? [issueRow('Database maintenance needed', 'Storage is nearing a write limit.')] : [];
  rows.push(...recent.slice(0, 3 - rows.length).map(issue =>
    issueRow(operatingIssueTitle(issue), issue.impact, issue.last_at)));
  if (!rows.length) {
    issuePanel.replaceChildren(node('p', Array.isArray(value.issues)
      ? 'No issues recorded in the past 24 hours.' : 'Issue records are unavailable.'));
    return;
  }
  const list = node('ul', undefined, 'admin-issues-list');
  list.append(...rows);
  issuePanel.replaceChildren(list);
}

function renderTrading(state) {
  const checks = checkStatus(state);
  const headline = state.enabled ? 'New checks · ' + checks : paperStatus(state);
  const tone = state.enabled && checks === 'Ready' ? 'positive'
    : state.enabled || state.legacy ? 'warning' : 'neutral';
  const note = state.enabled ? headline + ' · Worker ' + state.worker : 'Simulation only';
  const alerts = currentAlerts(state);
  setStatus('trading', paperStatus(state), note, tone);
  if (alerts.length) byId('admin-trading-note').append(node('span', alerts[0], 'admin-alert'));
  const delivery = byId('admin-delivery');
  delivery.hidden = !(state.pipeline || state.halted_at || state.delivery_delayed);
  if (!delivery.hidden) {
    const target = new URLSearchParams({section:'support'});
    if (state.halted_at || state.delivery_delayed) target.set('run', state.expected_run);
    else target.set('storage', '1');
    delivery.href = '/admin?' + target;
    delivery.textContent = state.halted_at ? 'Inspect halted period' : 'Inspect delivery and capacity';
  }
  if (state.as_of) byId('admin-trading-note').append(node('small', 'Checked ' + clock(state.as_of)));
}

function renderPaper(value) {
  const paper = value.paper_automation;
  // Keep active orders and failed reads visible.
  byId('novig-status').hidden = paper === null || ['expired','inactive','stopped'].includes(paper?.state);
  if (byId('novig-status').hidden) return;
  if (paper?.state !== 'active') {
    setStatus('paper', 'Unavailable', 'Check Novig execution in Operations.', 'warning');
    return;
  }
  const credentialsMissing = value.paper_connection?.state === 'credentials_missing';
  const cutoff = paper.cutoff_at && Number.isFinite(Date.parse(paper.cutoff_at)) ? clock(paper.cutoff_at) : null;
  const note = credentialsMissing ? 'Paper credentials are missing.'
    : cutoff ? `Campaign cutoff ${cutoff}.` : '';
  setStatus('paper', 'Active', note, credentialsMissing ? 'warning' : 'positive');
}

async function loadStatus() {
  if (refresh.disabled) return;
  refresh.disabled = true;
  refresh.textContent = 'Refreshing…';
  const options = {signal: AbortSignal.timeout(controlsTimeout)};
  await Promise.allSettled([
    readJSON('/api/admin/status', options).then(value => {
      renderCollection(value);
      renderIssues(value);
    }).catch(() => {
      setStatus('collection', 'Unavailable', 'Collection status could not be read.', 'warning');
      issuePanel.replaceChildren(node('p', 'Issue records could not be read.'));
    }),
    readJSON('/api/paper-trading/state', options).then(renderTrading).catch(() => {
      byId('admin-delivery').hidden = true;
      setStatus('trading', 'Unavailable', 'Unable to confirm simulation status. Refresh to retry.', 'warning');
    }),
    readJSON('/api/research/workspace/execution', options).then(renderPaper).catch(() => {
      byId('novig-status').hidden = false;
      setStatus('paper', 'Unavailable', 'Paper status could not be read.', 'warning');
    }),
  ]);
  refresh.disabled = false;
  refresh.textContent = 'Refresh status';
}

refresh.addEventListener('click', loadStatus);
window.addEventListener('pageshow', event => { if (event.persisted) void loadStatus(); });
void loadStatus();
