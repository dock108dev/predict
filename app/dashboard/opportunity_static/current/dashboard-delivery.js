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

export function noteDeliveryResponse(packet, started, response) {
  if (packet?.operation_id) packet.deliveryResponse = {
    clock: new Date().toISOString(), monotonic: performance.now(),
    requestAt: Number.isFinite(performance.timeOrigin + started) ? new Date(performance.timeOrigin + started).toISOString() : undefined,
    serverTiming: response?.headers?.get('Server-Timing'),
  };
}

function deliveredQuotes(surface, packet) {
  if (surface === 'games') return packet.rows.flatMap(game => Object.values(game.markets)
    .flatMap(market => Object.values(market).filter(Array.isArray).flat()));
  if (surface === 'follow') return [packet.result?.preview_offer].filter(Boolean);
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
let sending = false;
let changedWhileSending = false;
let lastReport;
let nextReport = 0;

function scheduleView(delay) {
  clearTimeout(wake);
  if (!document.hidden && foreground) wake = setTimeout(reportView, delay);
}

async function reportView() {
  if (!foreground || document.hidden) return;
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
    try {
      const result = await fetch('/api/research/dashboard-visible', {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body,
        signal: AbortSignal.timeout(3000),
      });
      if (result.ok) {
        lastReport = body;
        nextReport = performance.now() + 10000;
      }
    } catch {
      // A lost hint leaves ordinary fair rotation and quote delivery intact.
    } finally {
      sending = false;
    }
    if (changedWhileSending) return scheduleView(0);
    if (body !== lastReport) return scheduleView(3000);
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
    const shownDepth = new Set(outcome === 'visible' && surface !== 'follow' ?
      [...document.querySelectorAll('[data-depth-revision]')].filter(inViewport).map(node => node.dataset.depthRevision) : []);
    performance.mark(name, {detail: {operation_id: packet.operation_id, publication_id: packet.snapshot_version,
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
  };
  if (outcome === 'visible') {
    requestAnimationFrame(() => requestAnimationFrame(() => {
      if (!document.hidden && current()) mark();
    }));
  } else {
    mark();
  }
}
