const phone = () => matchMedia('(max-width: 760px)').matches;
const returnKey = 'predict-dashboard-quote-return';
const exactKeys = ['market', 'pull', 'offer', 'revision'];
const observation = query => JSON.stringify(exactKeys.map(key => query.get(key)));

function storedReturn() {
  try { return JSON.parse(sessionStorage.getItem(returnKey)); }
  catch { return null; }
}

export function dashboardReturnHref(query, fallback) {
  const stored = storedReturn();
  if (stored?.observation === observation(query)) {
    const params = new URLSearchParams(stored.search);
    if ([...params.keys()].every(key => key.startsWith('board_'))) {
      params.set('board_return', '1');
      return '/?' + params;
    }
  }
  return fallback;
}

export function adjustViewport(top, element, fallback) {
  if (element?.getClientRects().length && Number.isFinite(top)) {
    const delta = element.getBoundingClientRect().top - top;
    if (Math.abs(delta) > 1) window.scrollBy({top: delta, behavior: 'instant'});
  } else if (Number.isFinite(fallback)) {
    window.scrollTo({top: fallback, behavior: 'instant'});
  }
}

export function visibleRowPosition(rows) {
  if (!phone() || rows.getBoundingClientRect().top > 0) return null;
  for (const [index, row] of Array.from(rows.children).entries()) {
    const {top, bottom} = row.getBoundingClientRect();
    if (bottom > 0 && top < window.innerHeight) return {bet: row.dataset.bet, index, top, y: window.scrollY};
  }
  return null;
}

export function showPhoneResults(element) {
  if (phone()) element.scrollIntoView({block: 'start', behavior: 'instant'});
}

export function captureQuotePosition({origin, focus, exact, bet, saved, table}) {
  const anchor = origin?.closest('[data-bet]') || origin;
  return {focus, exact, bet, saved, recent: Boolean(origin?.dataset.recentQuote),
    top: anchor?.getBoundingClientRect().top, y: window.scrollY, left: table.scrollLeft};
}

export function rememberQuotePosition(link, position) {
  history.replaceState({...history.state, dashboardPosition: position}, '', location.href);
  const search = new URLSearchParams(location.search);
  search.delete('board_return');
  try {
    sessionStorage.setItem(returnKey, JSON.stringify({position, search: search.toString(),
      observation: observation(new URL(link.href).searchParams)}));
  } catch { /* The browser Back entry still carries the position. */ }
}

export function takeQuotePosition() {
  const {dashboardPosition, ...state} = history.state || {};
  const url = new URL(location.href);
  const returning = url.searchParams.has('board_return');
  if (!dashboardPosition && !returning) return null;
  url.searchParams.delete('board_return');
  history.replaceState(state, '', url);
  if (returning) {
    const stored = storedReturn();
    if (stored?.search === url.searchParams.toString()) return stored.position;
  }
  return dashboardPosition;
}
