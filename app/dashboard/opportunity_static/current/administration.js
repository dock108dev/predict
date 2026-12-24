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
    setStatus('collection', 'Unavailable', 'The collector heartbeat is unavailable.', 'warning');
  } else if (stopped && value.cleanup_errors?.length) {
    setStatus('collection', 'Stop unconfirmed', 'Open Collection controls to retry cleanup.', 'warning');
  } else if (runtime?.global_stopped) {
    setStatus('collection', 'Stopped', 'New price updates are stopped.');
  } else if (value.dispatch_enabled === true) {
    setStatus('collection', 'Running', paused ? pausedNote : 'Dispatch enabled. Check feeds for price freshness.', paused ? 'warning' : 'positive');
  } else if (value.config?.enabled === false) {
    setStatus('collection', 'Disabled', 'Collection is disabled in configuration.');
  } else if (runtime?.reason_code === 'data_runtime_not_dispatching') {
    setStatus('collection', 'Dispatch blocked', 'Heartbeat is current. Check source ownership and acquisition limits.', 'warning');
  } else if (value.dispatch_enabled === false) {
    setStatus('collection', 'Idle', 'No new price updates are running.');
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

function renderPaper(value) {
  const paper = value.paper_automation;
  const states = {active: 'Active', inactive: 'Inactive', stopped: 'Stopped', expired: 'Ended'};
  if (!Object.hasOwn(states, paper?.state)) {
    const unconfigured = Object.hasOwn(value, 'paper_automation') && paper === null;
    setStatus('paper', unconfigured ? 'Not configured' : 'Unavailable', 'Win $25 order automation.');
    return;
  }
  const credentialsMissing = value.paper_connection?.state === 'credentials_missing';
  const cutoff = paper.cutoff_at && Number.isFinite(Date.parse(paper.cutoff_at)) ? clock(paper.cutoff_at) : null;
  const note = credentialsMissing ? 'Paper credentials are missing.'
    : paper.state === 'active' && cutoff ? `Campaign cutoff ${cutoff}.` : 'Win $25 order automation.';
  const tone = credentialsMissing ? 'warning' : paper.state === 'active' ? 'positive' : 'neutral';
  setStatus('paper', states[paper.state], note, tone);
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
    readJSON('/api/research/workspace/execution', options).then(renderPaper).catch(() => {
      setStatus('paper', 'Unavailable', 'Paper status could not be read.', 'warning');
    }),
  ]);
  refresh.disabled = false;
  refresh.textContent = 'Refresh status';
}

refresh.addEventListener('click', loadStatus);
window.addEventListener('pageshow', event => { if (event.persisted) void loadStatus(); });
void loadStatus();
