import {compareReadTimes} from './dashboard-committed.js';

export const quoteLaneNames = {
  kalshi_rest: 'Kalshi REST',
  polymarket_us_rest: 'Polymarket US REST',
  polymarket_us_stream: 'Polymarket US stream',
  sportsgameodds: 'SportsGameOdds',
};

const states = {
  quiet: 'Scheduled', waiting: 'Waiting', deferred: 'Delayed', stalled: 'Delayed',
  recovering: 'Recovering', retrying: 'Recovering', backoff: 'Waiting to retry',
  failed: 'Needs attention', paused: 'Paused', stopped: 'Stopped',
  unavailable: 'Unavailable', receiving: 'Receiving', running: 'Checking', starting: 'Starting',
};
const stageLabels = {
  schedule: 'Schedule', dispatch: 'Request dispatch', transport: 'Provider response',
  response: 'Provider response', continuity: 'Stream continuity',
  awaiting_response: 'Provider response', validating_response: 'Quote confirmation',
  acceptance: 'Quote confirmation', confirmation: 'Quote confirmation',
  publication: 'Quote publication', commit: 'Quote publication',
};
const reasons = {
  provider_retry_after: 'Waiting for the provider’s retry window',
  sgo_provider_rate_limited: 'Waiting for the provider’s retry window',
  native_dashboard_source_budget: 'Collection budget reached',
  research_retention_capacity: 'Waiting for receipt storage',
  research_sql_runway: 'Waiting for database capacity',
  ordinary_storage_busy: 'Waiting for database capacity',
};
const quietStates = new Set(['quiet', 'receiving', 'running', 'starting']);
const pollingMs = 5000;
export const quoteLaneChanges = new EventTarget();
export const quoteFreshnessChanges = new EventTarget();
let latest = {};
let activeRead;
let mounted = false;
let activeView = () => true;

export const quoteLanes = () => latest;
export const quoteLaneState = row => row.state === 'quiet' && !row.next_due_at
  ? 'Quiet' : states[row.state] || 'Checking';
export const quoteLaneStage = row => stageLabels[row.stage || row.phase];
export function quoteLaneReason(row) {
  const rejected = Object.keys(row.rejected_events || {}).length;
  if (rejected && quietStates.has(row.state)) {
    const games = rejected === 1 ? '1 game' : `${rejected} games`;
    return `Alternate lines rejected for ${games}. Waiting for a valid update. Other games keep their own expiry.`;
  }
  return reasons[row.reason];
}
const suspended = row => ['stopped', 'paused', 'unavailable'].includes(row?.state);
const authority = lanes => JSON.stringify(Object.keys(quoteLaneNames).map(lane => [lane,
  suspended(lanes[lane]), lanes[lane]?.interrupted_through, lanes[lane]?.reference_barriers]));

function interruptionPending(row, confirmed) {
  const through = row.interrupted_through;
  return Number.isFinite(Date.parse(through)) && (!Number.isFinite(Date.parse(confirmed)) ||
    compareReadTimes(confirmed, through) <= 0);
}

export function quoteLaneAlert(row) {
  if (row.state === 'waiting' && row.reason === 'provider_retry_after') {
    return interruptionPending(row, row.last_committed_confirmation_at);
  }
  return !quietStates.has(row.state) || Object.keys(row.rejected_events || {}).length > 0;
}

// A source recovery never advances a different instrument's evidence. Even
// after the lane resumes, every price must clear its own interruption clock.
export function quoteWasInterrupted(lane, confirmed, lanes = latest, eventId) {
  const status = lanes[lane];
  const rejected = status?.reference_barriers?.[eventId]?.received_at;
  if (rejected && interruptionPending({interrupted_through:rejected}, confirmed)) return true;
  return Boolean(status && (suspended(status) || interruptionPending(status, confirmed)));
}

async function refresh() {
  if (document.hidden || !activeView()) {
    activeRead?.abort();
    activeRead = undefined;
    return;
  }
  if (activeRead) return;
  const controller = new AbortController();
  activeRead = controller;
  try {
    const response = await fetch('/api/workspace/quote-lanes', {
      cache: 'no-store', signal: AbortSignal.any([controller.signal, AbortSignal.timeout(4000)]),
    });
    if (!response.ok) return;
    const value = (await response.json()).quote_lanes;
    if (controller.signal.aborted || !activeView() || !value || typeof value !== 'object' || Array.isArray(value)) return;
    const next = Object.fromEntries(Object.keys(quoteLaneNames)
      .filter(id => typeof value[id]?.state === 'string').map(id => [id, value[id]]));
    if (JSON.stringify(latest) === JSON.stringify(next)) return;
    const freshnessChanged = authority(latest) !== authority(next);
    latest = next;
    quoteLaneChanges.dispatchEvent(new Event('change'));
    if (freshnessChanged) quoteFreshnessChanges.dispatchEvent(new Event('change'));
  } catch {
    // A failed status read cannot clear a known interruption or a Pause.
  } finally {
    if (activeRead === controller) activeRead = undefined;
  }
}

export function watchQuoteLanes(isActive = () => true) {
  activeView = isActive;
  if (mounted) {
    void refresh();
    return;
  }
  mounted = true;
  document.addEventListener('visibilitychange', refresh);
  addEventListener('pageshow', event => { if (event.persisted) void refresh(); });
  setInterval(refresh, pollingMs);
  void refresh();
}
