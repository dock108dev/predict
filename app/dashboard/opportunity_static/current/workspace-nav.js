import {applyTheme, clock} from './desk-preferences.js';
import {quoteLaneChanges, quoteLaneNames, quoteLaneReason, quoteLaneStage, quoteLaneState, quoteLanes,
  watchQuoteLanes} from './workspace-quote-lanes.js';

export const workspaceNavigation = Object.freeze([
  {href:'/', label:'Markets'},
  {href:'/games', label:'Games'},
  {href:'/paper-trading', label:'Paper Trading'},
  {href:'/admin', label:'Admin'},
]);

const dashboardScanKey = 'predict-dashboard-scan';

export function rememberDashboardScan(query) {
  const board = new URLSearchParams();
  for (const [key, value] of query) if (key.startsWith('board_')) board.set(key, value);
  try { sessionStorage.setItem(dashboardScanKey, board.toString()); } catch { /* Storage is optional. */ }
}

export function dashboardHref() {
  try {
    const query = new URLSearchParams(sessionStorage.getItem(dashboardScanKey) || '');
    if (query.size && [...query.keys()].every(key => key.startsWith('board_'))) return '/?' + query;
  } catch { /* Storage is optional. */ }
  return '/';
}

function renderNavigation(nav) {
  nav.replaceChildren(...workspaceNavigation.map(({href, label}) => {
    const link = document.createElement('a');
    link.href = href === '/' && location.pathname !== '/' ? dashboardHref() : href;
    link.textContent = label;
    const active = location.pathname === href ||
      (href === '/games' && location.pathname === '/data' && !new URLSearchParams(location.search).has('evidence')) ||
      (href === '/admin' && (location.pathname === '/settings' ||
        location.pathname === '/data' && new URLSearchParams(location.search).has('evidence')));
    if (active) {
      link.setAttribute('aria-current', 'page');
    }
    return link;
  }));
}

function formattedTime(value) {
  return value && Number.isFinite(Date.parse(value)) ? clock(value) : 'Unavailable';
}

const referenceReasons = {
  sgo_provider_interval_usage_unreported:'Provider interval usage was not reported.',
  sgo_provider_interval_usage_stale:'Provider interval usage is stale.',
  sgo_protected_checkpoint_headroom:'Insufficient remaining capacity for this request.',
  sgo_provider_rate_limited:'The provider rate-limited the reference feed.',
  sgo_account_usage_unreconciled:'Provider usage and the local ledger could not be reconciled.',
  sgo_account_object_allowance:'The remaining account balance cannot cover this request and the local reserve.',
  sgo_account_request_limit:'The account request limit blocks collection.',
  sgo_account_reservation_pending:'A provider request is awaiting charge reconciliation.',
  sgo_pregame_reference_quotes_stale:'No recent, usable pregame sportsbook quote is saved.',
  research_retention_capacity:'The latest scheduled pull could not reserve space for sportsbook receipts.',
  research_sql_runway:'The latest scheduled pull found too little database space for sportsbook receipts.',
  sgo_usage_unreconciled:'Provider usage and the local ledger could not be reconciled.',
  sgo_charge_unresolved:'A provider charge is awaiting reconciliation.',
  sgo_daily_pacing:'Local rolling daily object budget reached.',
  sgo_ordinary_daily_planning_limit:'The daily working refresh budget has been allocated.',
  sgo_ordinary_account_planning_limit:'The working refresh budget for this account period has been allocated.',
  operational_object_budget:'The rolling collection budget has been allocated.',
  sgo_request_rate:'Local request pacing limit reached.',
  sgo_account_or_collection_unavailable:'The reference worker reported an account or collection failure.',
  collection_stopped:'Collection was stopped.',
  source_paused:'The reference source is paused.',
  collector_unavailable:'Collector heartbeat unavailable.',
  collection_dispatch_disabled:'Collection dispatch is disabled.',
  source_unavailable:'The reference worker is unavailable.',
};

const referenceIssueLabels = {
  blocked: 'Sportsbook updates blocked',
  stale: 'No recent sportsbook reference in Predict',
  paused: 'Sportsbook updates paused',
  retired: 'Sportsbook source retired',
  stopped: 'Sportsbook updates stopped',
  unavailable: 'Sportsbook updates unavailable',
};

const admissionFacts = {
  provider_usage_below_ledger_floor:'Reported monthly usage is below the amount already recorded in the active account window.',
  usage_reset_does_not_match_active_window:'The reported reset does not match the active account window.',
  usage_observation_age_invalid:'The provider usage observation is outside the allowed time window.',
  provider_month_object_usage_unreported:'The provider did not report monthly object usage.',
  usage_reconciliation_has_unresolved_hold:'An unresolved reservation prevents reconciling provider usage.',
};

function referenceSummary(reference, note, includeReceipt) {
  if (reference.state === 'retired') return 'The Odds API is retired. Retained prices and accounting remain available.';
  const state = {blocked:'blocked', ready:'ready', stale:'stale', paused:'paused',
    stopped:'stopped', unavailable:'unavailable', checking:'checking'}[reference.state];
  if (!state) return '';
  const summary = [`Sportsbook references ${state} (SportsGameOdds)`];
  const {reason_code:code, interval, metric, interval_used:used, interval_limit:limit} = reference;
  const constraint = [interval, {objects:'object', requests:'request'}[metric]].filter(Boolean).join(' ');
  if (code === 'sgo_provider_interval_limit') {
    const capacity = Number.isFinite(used) && Number.isFinite(limit) ?
      ` (${used.toLocaleString()} of ${limit.toLocaleString()} used)` : '';
    summary.push(`Provider ${constraint || 'interval'} limit blocks collection${capacity}.`);
  } else if (constraint && code === 'sgo_provider_interval_usage_unreported') {
    summary.push(`Provider ${constraint} usage was not reported.`);
  } else if (constraint && code === 'sgo_provider_interval_usage_stale') {
    summary.push(`Provider ${constraint} usage is stale.`);
  } else if (code === 'sgo_ordinary_daily_planning_limit' && Number.isFinite(reference.daily_plan_allowance)
      && Number.isFinite(reference.operating_day_plan_spend)) {
    summary.push(`${reference.operating_day_plan_spend.toLocaleString()} objects since midnight Eastern against a ${reference.daily_plan_allowance.toLocaleString()}-object daily plan.`);
  } else if (Object.hasOwn(admissionFacts, reference.admission_fact)) {
    summary.push(admissionFacts[reference.admission_fact]);
  } else if (code && referenceReasons[code]) {
    summary.push(referenceReasons[code]);
  } else if (code) {
    summary.push(code.replace(/^sgo_/, '').replaceAll('_', ' '));
  }
  if (includeReceipt) {
    const last = formattedTime(reference.last_valid_receipt_at);
    const committed = formattedTime(reference.last_committed_quote_at);
    summary.push(`Committed sportsbook quote check ${committed}`);
    summary.push(reference.last_provider_response_at
      ? `Last provider response ${formattedTime(reference.last_provider_response_at)}`
      : `Last valid provider response ${last}`);
  }
  if (state === 'blocked') {
    if (code === 'sgo_ordinary_account_planning_limit' && reference.expected_reset_at) {
      const date = new Intl.DateTimeFormat(undefined, {month:'short', day:'numeric', timeZone:'America/New_York'});
      summary.push(`Expected billing reset ${date.format(new Date(reference.expected_reset_at))}, awaiting provider confirmation`);
    } else {
      const retry = formattedTime(reference.retry_at);
      summary.push(retry === 'Unavailable' ? 'Retry time unknown' : `Next eligible retry ${retry}`);
    }
  }
  if (note) summary.push(note);
  return summary.join(' · ');
}

function mountCollectionStatus(nav) {
  const panel = document.createElement('details');
  panel.className = 'workspace-collection';
  const summary = document.createElement('summary');
  // Paper Trading owns its status line. Keep feed diagnostics accessible
  // without publishing a second collection headline from a different read.
  const detailsOnly = nav.dataset.collectionStatus === 'details';
  summary.textContent = detailsOnly ? 'Feed details' : 'Collection';
  const tooltip = document.createElement('div');
  const state = document.createElement('strong');
  state.setAttribute('role', 'status');
  state.textContent = 'Reading collection status…';
  const times = document.createElement('dl');
  const last = document.createElement('dd');
  const next = document.createElement('dd');
  for (const [label, value] of [['Last pull', last], ['Next pull', next]]) {
    const name = document.createElement('dt');
    name.textContent = label;
    value.textContent = 'Loading…';
    times.append(name, value);
  }
  const problem = document.createElement('p');
  problem.hidden = true;
  const banner = document.querySelector('[data-reference-collection]');
  const referenceIssue = document.getElementById('dashboard-reference-issue');
  const marketCoverage = new URLSearchParams(location.search).get('section') === 'market-coverage';
  const referenceDetail = document.createElement('p');
  referenceDetail.hidden = true;
  const laneDetails = document.createElement('dl');
  laneDetails.className = 'workspace-quote-feeds';
  laneDetails.hidden = true;
  const controls = document.createElement('a');
  controls.href = '/admin?section=operations#collection';
  controls.textContent = 'Collection controls';
  tooltip.append(state, times, problem, laneDetails, referenceDetail, controls);
  panel.append(summary, tooltip);
  nav.after(panel);

  let reading = false, latestReference;
  quoteLaneChanges.addEventListener('change', () => {
    const entries = Object.entries(quoteLanes());
    laneDetails.hidden = !entries.length;
    laneDetails.replaceChildren(...entries.flatMap(([id, feed]) => {
      const name = document.createElement('dt');
      const detail = document.createElement('dd');
      const committed = feed.last_committed_confirmation_at || feed.last_publication_at;
      const check = feed.retry_at || feed.next_due_at;
      const sgo = id === 'sportsgameodds';
      const now = Date.now();
      let checkLabel = feed.retry_at ? 'Retry' : 'Next check';
      if (sgo) {
        if (Date.parse(check) < now) checkLabel = feed.retry_at ? 'Retry due since' : 'Check due since';
        else if (!feed.retry_at) checkLabel = 'Next scheduled check';
      }
      const scheduled = !sgo || !['paused', 'stopped', 'unavailable'].includes(feed.state);
      name.textContent = quoteLaneNames[id];
      detail.textContent = [quoteLaneState(feed), quoteLaneReason(feed) || quoteLaneStage(feed),
        committed && `Last ${feed.last_committed_confirmation_at ? 'confirmed' : 'published'} ${formattedTime(committed)}`,
        scheduled && check && `${checkLabel} ${formattedTime(check)}`,
        scheduled && sgo && Date.parse(feed.next_working_due_at) < now &&
          `Oldest game refresh due since ${formattedTime(feed.next_working_due_at)}`].filter(Boolean).join(' · ');
      return [name, detail];
    }));
  });
  function updateReference(note) {
    if (!latestReference) return;
    const issueLabel = Object.hasOwn(referenceIssueLabels, latestReference.state)
      ? referenceIssueLabels[latestReference.state] : '';
    const message = referenceSummary(latestReference, note, true);
    if (banner) {
      banner.hidden = !issueLabel && !marketCoverage;
      banner.dataset.state = latestReference.state;
      if (banner.textContent !== message) banner.textContent = message;
    }
    if (referenceIssue) {
      referenceIssue.hidden = !issueLabel;
      if (referenceIssue.textContent !== issueLabel) referenceIssue.textContent = issueLabel;
    }
    referenceDetail.hidden = Boolean(banner && issueLabel) || !message;
    referenceDetail.textContent = referenceDetail.hidden ? '' : referenceSummary(latestReference, note, !banner);
  }
  async function update() {
    if (reading || document.hidden) return;
    reading = true;
    try {
      const response = await fetch('/api/workspace/collection', {
        cache:'no-store', signal:AbortSignal.timeout(8000),
      });
      if (!response.ok) throw new Error();
      const value = await response.json();
      if (!detailsOnly) summary.textContent = value.problem ? 'Collection issue' : value.state;
      state.hidden = !value.problem;
      state.textContent = value.state;
      last.textContent = formattedTime(value.last_pull_at);
      next.textContent = formattedTime(value.next_pull_at);
      problem.hidden = !value.problem;
      problem.textContent = value.problem || '';
      const reference = value.sportsbook_reference;
      const awaitingRecovery = latestReference?.state === 'blocked' && (reference?.state === 'checking' ||
        reference?.state === 'ready' && latestReference.observed_at &&
        !(Date.parse(reference.observed_at) >= Date.parse(latestReference.observed_at)));
      if (reference && !awaitingRecovery) latestReference = reference;
      updateReference(!reference ? 'Status refresh unavailable' : awaitingRecovery ? 'Awaiting refreshed reference status' : '');
    } catch {
      state.hidden = !detailsOnly;
      state.textContent = 'Collection status unavailable';
      if (!detailsOnly) summary.textContent = 'Collection status unavailable';
      last.textContent = next.textContent = 'Unavailable';
      problem.hidden = true;
      updateReference('Status refresh unavailable');
    } finally {
      reading = false;
    }
  }
  panel.addEventListener('toggle', () => { if (panel.open) void update(); });
  document.addEventListener('visibilitychange', update);
  window.setInterval(update, 60000);
  if (location.pathname === '/' || marketCoverage) watchQuoteLanes();
  void update();
}

export function renderWorkspaceNavigation() {
  for (const nav of document.querySelectorAll('[data-workspace-nav]')) {
    renderNavigation(nav);
    if (nav.dataset.collectionStatus !== 'off' && !nav.nextElementSibling?.classList.contains('workspace-collection')) {
      mountCollectionStatus(nav);
    }
  }
}

renderWorkspaceNavigation();
applyTheme();
