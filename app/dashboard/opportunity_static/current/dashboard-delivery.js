export function noteDeliveryResponse(packet) {
  if (packet?.operation_id) packet.deliveryResponse = {clock: new Date().toISOString(), monotonic: performance.now()};
}

export function inViewport(element) {
  if (element.closest('details:not([open])') || getComputedStyle(element).visibility !== 'visible') return false;
  const bounds = element.getBoundingClientRect();
  return bounds.width > 0 && bounds.height > 0 && bounds.bottom > 0 && bounds.right > 0
    && bounds.top < innerHeight && bounds.left < innerWidth;
}

export function markDelivery(surface, packet, outcome, {current, revisions} = {}) {
  if (!/^[0-9a-f]{32}$/.test(packet?.operation_id || '')) return;
  const name = `predict-${surface}-${outcome}`;
  const mark = () => {
    // Keep a bounded browser-local register, available to a foreground audit.
    const earlier = performance.getEntriesByName(name, 'mark');
    if (earlier.length >= 16) performance.clearMarks(name);
    performance.mark(name, {detail: {operation_id: packet.operation_id, publication_id: packet.snapshot_version,
      read_at: packet.read_at, served_at: packet.served_at, observed_at: new Date().toISOString(),
      response_at: packet.deliveryResponse?.clock, response_to_visible_ms: outcome === 'visible' && packet.deliveryResponse
        ? performance.now() - packet.deliveryResponse.monotonic : undefined,
      revisions: outcome === 'visible' ? [...new Set(revisions().filter(Boolean))].slice(0, 64) : []}});
  };
  if (outcome === 'visible') {
    requestAnimationFrame(() => requestAnimationFrame(() => {
      if (!document.hidden && current()) mark();
    }));
  } else {
    mark();
  }
}
