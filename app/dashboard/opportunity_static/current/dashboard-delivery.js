export function quoteClock() {
  let serverOffset;
  let earliestServerOffset = -Infinity;
  let latestRead = -Infinity;
  let latestDisplayTime = -Infinity;
  return Object.assign(new EventTarget(), {
    now() {
      if (serverOffset === undefined) return Date.now();
      // A later clock sample must not move a game back before kickoff.
      latestDisplayTime = Math.max(latestDisplayTime, serverOffset + performance.now());
      return latestDisplayTime;
    },
    observe(readAt, requestStarted, preReadMs = 0) {
      const observed = Date.parse(readAt);
      if (!Number.isFinite(observed) || !Number.isFinite(requestStarted) || observed <= latestRead) return false;
      latestRead = observed;
      // Server-measured work before BEGIN is a lower bound on how long the
      // transaction could have taken to start after the browser sent the request.
      const received = performance.now();
      const knownDelay = Number.isFinite(preReadMs) && preReadMs >= 0 && preReadMs <= received - requestStarted ? preReadMs : 0;
      const upper = observed - requestStarted - knownDelay;
      const lower = observed - received;
      if (upper < earliestServerOffset) return false;
      earliestServerOffset = Math.max(earliestServerOffset, lower);
      const offset = serverOffset === undefined || lower > serverOffset ? upper : Math.min(upper, serverOffset);
      if (offset === serverOffset) return false;
      serverOffset = offset;
      this.dispatchEvent(new Event('change'));
      return true;
    },
  });
}

// Opt-in, in-memory audit for this document only. Never retain URLs, HTTP
// credentials, order details or raw response bodies. Record responses before
// deciding whether to merge them, so losing a race cannot erase the evidence.
const tracing = typeof location !== 'undefined' && ['/', '/games'].includes(location.pathname)
  && new URLSearchParams(location.search).get('delivery_trace') === '1';
const history = [];
const traceOperations = new WeakMap();
let serial = 0;
let afterTurn = 'start';

export function deliveryHeaders() {
  return tracing ? {'X-Predict-Delivery-After': afterTurn} : {};
}

function record(detail) {
  const item = {index: ++serial, at: new Date().toISOString(), visibility: document.visibilityState, ...detail};
  if (history.length >= 512) history.shift();
  history.push(item);
  return item;
}

if (tracing) {
  const visibility = () => record({outcome: 'visibility'});
  visibility();
  document.addEventListener('visibilitychange', visibility);
  const download = document.createElement('button');
  download.type = 'button';
  download.className = 'control-quiet';
  download.textContent = 'Download quote trace';
  const output = document.createElement('textarea');
  output.setAttribute('aria-label', 'Quote trace JSON');
  output.readOnly = true;
  output.hidden = true;
  download.addEventListener('click', () => {
    const json = JSON.stringify({exported_at: new Date().toISOString(), dropped: serial - history.length, events: history});
    // Rendering a multi-megabyte single line can stall the next live
    // response. Only mirror small exports. The file always has every event.
    output.hidden = json.length > 65536;
    output.value = output.hidden ? '' : json;
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([json], {type: 'application/json'}));
    link.download = 'predict-quote-trace-' + Date.now() + '.json';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
  });
  document.body.append(download, output);
}

export function noteDeliveryResponse(packet, started, response, surface) {
  if (packet?.operation_id) packet.deliveryResponse = {
    clock: new Date().toISOString(), monotonic: performance.now(),
    requestAt: Number.isFinite(performance.timeOrigin + started) ? new Date(performance.timeOrigin + started).toISOString() : undefined,
    serverTiming: response?.headers?.get('Server-Timing'),
  };
  if (!tracing || !surface) return;
  const turns = packet?.delivery_turns;
  if (turns?.length) afterTurn = turns.at(-1).version;
  const revisions = Array.isArray(packet?.rows) || (surface === 'inspector' && packet?.result)
    ? deliveredQuotes(surface, packet).filter(row => (row.venue || row.book) === 'novig'
      && row.reference !== true && row.revision).map(row => row.revision) : [];
  const event = record({surface, outcome: response.status === 304 ? 'unchanged' : 'not_merged',
    operation_id: packet?.operation_id, http_status: response.status,
    request_at: packet?.deliveryResponse?.requestAt ?? (Number.isFinite(started) ?
      new Date(performance.timeOrigin + started).toISOString() : undefined),
    response_at: packet?.deliveryResponse?.clock ?? new Date().toISOString(), turns, delivery_gap: packet?.delivery_gap,
    handler_start: response?.headers?.get('X-Predict-Handler-Start'),
    handler_end: response?.headers?.get('X-Predict-Handler-End'),
    received_revisions: [...new Set(revisions)]});
  if (packet) traceOperations.set(packet, event);
}

function deliveredQuotes(surface, packet) {
  if (surface === 'games') return packet.rows.flatMap(game => Object.values(game.markets)
    .flatMap(market => Object.values(market).filter(Array.isArray).flat()));
  if (surface === 'inspector') return [packet.result?.preview_offer].filter(Boolean);
  return [...(packet.rows || []).flatMap(row => [row, ...(row.other_quotes || [])]),
    ...(packet.tracked_offers || []), ...(packet.positive_offers || []), ...(packet.ranked_offers || [])];
}

export function inViewport(element) {
  if (element.closest('details:not([open])') || getComputedStyle(element).visibility !== 'visible') return false;
  const bounds = element.getBoundingClientRect();
  return bounds.width > 0 && bounds.height > 0 && bounds.bottom > 0 && bounds.right > 0
    && bounds.top < innerHeight && bounds.left < innerWidth;
}

// Give foreground selections an early writer turn. The browser supplies only
// stable offer IDs. The writer still resolves the generation from committed SQL.
let foreground;
let wake;
let wakeAt = Infinity;
let sending = false;
let changedWhileSending = false;
let lastReport;
let nextReport = 0;
let retryAt = 0;

function scheduleView(delay) {
  const active = foreground && !document.hidden;
  const now = performance.now();
  const due = Math.max(now + delay, retryAt);
  // Repaints and scrolling must neither bypass backoff nor postpone a retry.
  if (active && wakeAt <= due) return;
  clearTimeout(wake);
  wakeAt = active ? due : Infinity;
  if (active) wake = setTimeout(reportView, Math.ceil(due - now));
}

async function reportView() {
  wakeAt = Infinity;
  if (!foreground || document.hidden) return;
  if (performance.now() < retryAt) return scheduleView(0);
  if (sending) {
    changedWhileSending = true;
    return;
  }
  if (!foreground.current()) {
    foreground = undefined;
    return;
  }
  const ids = new Set();
  const visible = foreground.visible || foreground.revisions();
  foreground.visible = null;
  for (const revision of visible) {
    const row = foreground.received.get(revision);
    const id = row?.offer_id || row?.id;
    if (row && row.reference !== true && /^[a-f0-9]{64}$/.test(id)) ids.add(id);
    if (ids.size >= 60) break;
  }
  const body = JSON.stringify([...ids]);
  if (ids.size && (body !== lastReport || performance.now() >= nextReport)) {
    sending = true;
    changedWhileSending = false;
    let acknowledged = false;
    try {
      const result = await fetch('/api/research/dashboard-visible', {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body,
        signal: AbortSignal.timeout(3000),
      });
      acknowledged = result.status === 204;
      if (acknowledged) {
        lastReport = body;
        nextReport = performance.now() + 10000;
      }
    } catch {
      // A lost hint leaves ordinary fair rotation and quote delivery intact.
    } finally {
      sending = false;
    }
    if (!acknowledged) {
      retryAt = performance.now() + 3000;
      // Re-read the viewport on recovery, even after a failed heartbeat.
      if (foreground) foreground.visible = null;
      return scheduleView(0);
    }
    if (changedWhileSending) return scheduleView(0);
  }
  scheduleView(Math.max(1000, nextReport - performance.now()));
}

if (typeof window !== 'undefined') {
  window.addEventListener('scroll', () => scheduleView(120), {capture: true, passive: true});
  window.addEventListener('resize', () => scheduleView(120));
  document.addEventListener('visibilitychange', () => scheduleView(0));
}

const lastPaint = new Map();

export function markDelivery(surface, packet, outcome, {current, revisions} = {}) {
  if (!/^[0-9a-f]{32}$/.test(packet?.operation_id || '')) return;
  const name = `predict-${surface}-${outcome}`;
  const merged = performance.now();
  const trace = traceOperations.get(packet);
  if (trace) {
    trace.outcome = outcome === 'visible' ? 'awaiting_paint' : outcome;
    if (outcome === 'visible') trace.merged_at = new Date().toISOString();
  }
  const mark = () => {
    // Keep a bounded browser-local register, available to a foreground audit.
    const earlier = performance.getEntriesByName(name, 'mark');
    if (earlier.length >= 16) performance.clearMarks(name);
    const visible = new Set(outcome === 'visible' ? revisions().filter(Boolean) : []);
    const previous = lastPaint.get(surface);
    if (outcome === 'visible') lastPaint.set(surface, visible);
    const received = new Map(deliveredQuotes(surface, packet).filter(row => row.revision).map(row => [row.revision, row]));
    if (outcome === 'visible' && (surface === 'dashboard' || surface === 'games')) {
      foreground = {current, revisions, received, visible};
      scheduleView(0);
    }
    const exact = [...visible].slice(0, 64).map(revision => received.get(revision)).filter(Boolean);
    const shownDepth = new Set(outcome === 'visible' && surface !== 'inspector' ?
      [...document.querySelectorAll('[data-depth-revision]')].filter(inViewport).map(node => node.dataset.depthRevision) : []);
    const entry = performance.mark(name, {detail: {operation_id: packet.operation_id, publication_id: packet.snapshot_version,
      request_at: packet.deliveryResponse?.requestAt, server_timing: packet.deliveryResponse?.serverTiming,
      received_count: received.size, visible_count: visible.size,
      unchanged_repaints: [...visible].filter(key => previous?.has(key)).length,
      outside_viewport: [...received.keys()].filter(key => !visible.has(key)).length,
      novig: exact.filter(row => (row.venue || row.book) === 'novig' && row.reference !== true).map(row => ({
        offer_id: row.offer_id || row.id, revision: row.revision, book_sequence: row.book_sequence,
        event_id: row.native_source?.native_event_id || row.source_event_id, kickoff: row.member_start || row.source_start || row.kickoff,
        family: row.family, side: row.side, line: row.line, pull_id: row.pull_id,
        ready_at: row.ready_at ?? (surface === 'games' ? packet.snapshot_built_at : undefined),
        ready_version: row.ready_version ?? (surface === 'games' ? packet.operation_id : undefined),
        unchanged_repaint: Boolean(previous?.has(row.revision)),
        reference_keys: row.reference_keys, reference_checked_at: row.reference_checked_at,
        market_id: row.market_id, native_market_id: row.native_market_id || row.native_source?.native_market_id,
        received_at: row.received_at || row.times?.received_at, book_valid_until: row.quote_authority?.book_valid_until,
        reference_valid_until: row.quote_authority?.reference_valid_until,
        price: row.posted_probability || row.posted?.native_price_probability,
        depth: row.observed_quantity || (row.saved_price?.revision === row.revision ?
          row.saved_price.observed_quantity : row.liquidity?.best_level_quantity),
        depth_visible: shownDepth.has(row.revision),
      })),
      read_at: packet.read_at, served_at: packet.served_at, observed_at: new Date().toISOString(),
      novig_delivery: packet.novig_delivery, board_read_ms: packet.board_read_ms,
      board_build_ms: packet.board_build_ms, snapshot_built_at: packet.snapshot_built_at,
      snapshot_state: packet.snapshot_state, snapshot_etag: packet.snapshot_etag,
      novig_sampled: packet.novig_sampled, novig_only: packet.novig_only,
      response_to_merge_ms: outcome === 'visible' && packet.deliveryResponse
        ? merged - packet.deliveryResponse.monotonic : undefined,
      merge_to_visible_ms: outcome === 'visible' ? performance.now() - merged : undefined,
      response_at: packet.deliveryResponse?.clock, response_to_visible_ms: outcome === 'visible' && packet.deliveryResponse
        ? performance.now() - packet.deliveryResponse.monotonic : undefined,
      revisions: [...visible].slice(0, 64)}});
    if (trace) Object.assign(trace, entry.detail, {outcome,
      offscreen: outcome === 'visible' ? trace.received_revisions.filter(key => !visible.has(key)) : []});
  };
  if (outcome === 'visible') {
    requestAnimationFrame(() => requestAnimationFrame(() => {
      if (!document.hidden && current()) mark();
      else if (trace) trace.outcome = document.hidden ? 'hidden' : 'superseded';
    }));
  } else {
    mark();
  }
}
