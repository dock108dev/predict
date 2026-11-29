import {ageNode, updateRelativeAges} from './board-elements.js';
import {opposingLegs} from './dashboard-pairs.js';
import {payoutExample, quoteFeeAssumption} from './pregame-evidence.js';
import {explanation} from './pregame-explanation.js';
import {bookName} from './pregame-labels.js';
import {bookValidity, coverageRows, depthFeeAssumption, evidenceClock, liquidityDetails, modeledSizeSummary} from './pregame-liquidity.js';
import {priceDisplay} from './pregame-prices.js';
import {amountResearch, lastAmountEvaluation} from './research-tools.js';
import {dateTime, number, percent, readable, selection} from './workspace-format.js';
import {rememberDashboardScan} from './workspace-nav.js';

const byId = id => document.getElementById(id);
const rows = byId('dashboard-rows');
const status = byId('dashboard-status');
const reload = byId('dashboard-reload');
const recovery = byId('dashboard-recovery');
const retry = byId('dashboard-retry');
const narrow = byId('dashboard-narrow');
const previous = byId('dashboard-previous');
const next = byId('dashboard-next');
const filters = byId('dashboard-filters');
const applied = byId('dashboard-applied');
const liveFilterControls = byId('dashboard-live-filters');
const savedAsOf = byId('dashboard-saved-as-of');
const openSnapshot = byId('dashboard-open-snapshot');
const gameHistory = byId('dashboard-game-history');
const clear = byId('dashboard-clear');
const inspector = byId('dashboard-inspector');
const inspectorStatus = byId('dashboard-inspector-status');
const content = byId('dashboard-inspector-content');
const recent = byId('dashboard-recent-evidence');
const recentList = byId('dashboard-recent-quotes');
const coverage = byId('dashboard-liquidity-coverage');
const coverageStatus = byId('dashboard-liquidity-status');
const coverageContent = byId('dashboard-liquidity-content');
const coverageRefresh = byId('dashboard-liquidity-refresh');
const evHeading = byId('dashboard-ev-heading');
const ageHeading = byId('dashboard-age-heading');
const sortAge = byId('dashboard-sort-age');
const feeNote = byId('dashboard-fee-note');
const venueBooks = byId('dashboard-venue-books');
const venueList = byId('dashboard-venue-list');
const renderedQuotes = new WeakMap();
const recentQuotes = new Map();
const recentQuoteLimit = 12;
const filterNames = ['sport', 'family', 'venue', 'view'];
const liveDefaults = Object.freeze({min_depth_usd: '25', odds_min: '-300', odds_max: '300'});
const thresholdNames = Object.keys(liveDefaults);
const defaultPageSize = '50';
const initialUpdatesDelay = 2000;
const maxUpdatesDelay = 15000;
const updateBatchDelay = 200;
const field = name => filters.elements.namedItem(name);
const pageSize = () => Number(field('rows').value);
const savedView = () => field('view').value === 'all';
const rankedView = () => !field('view').value;
let offset = 0;
let gameSearch = '';
let ageSort = '';
let requestedThresholds = {...liveDefaults};
let snapshot;
let snapshotKey;
let visibleLiveQuotes = new Map();
let boardReadFailed = false;
let displayedOrder = [];
let read;
let refreshTimer;
let venueExpiryTimer;
let venuePresentation;
let updates;
let updatesRetryTimer;
let updateBatchTimer;
let updatesDelay = initialUpdatesDelay;
let refreshAfterRead = false;
let closed = false;
let selectedQuote;
let evidenceRead;
let coverageRead;
let lastCoverage;
let serverOffset;
let earliestServerOffset = -Infinity;
let latestRead = -Infinity;
const dashboardClock = Object.assign(new EventTarget(), {
  now() {
    return serverOffset === undefined ? Date.now() : serverOffset + performance.now();
  },
  observe(readAt, requestStarted) {
    const observed = Date.parse(readAt);
    if (!Number.isFinite(observed) || !Number.isFinite(requestStarted) || observed <= latestRead) return false;
    latestRead = observed;
    // The SQL read happened between sending the request and receiving its body.
    // Use the earliest possible read instant to account for time spent in transit.
    const upper = observed - requestStarted;
    const lower = observed - performance.now();
    if (upper < earliestServerOffset) return false;
    earliestServerOffset = Math.max(earliestServerOffset, lower);
    const offset = serverOffset === undefined || lower > serverOffset ? upper : Math.min(upper, serverOffset);
    if (offset === serverOffset) return false;
    serverOffset = offset;
    this.dispatchEvent(new Event('change'));
    return true;
  },
});

function validatedThresholds(values) {
  const amount = Number(values.min_depth_usd);
  const shortest = Number(values.odds_min), longest = Number(values.odds_max);
  const american = value => Number.isInteger(value) && Math.abs(value) >= 100 && Math.abs(value) <= 100000;
  if (!/^(?:\d+(?:\.\d{1,2})?|\.\d{1,2})$/.test(values.min_depth_usd) || amount < .01 || amount > 1000000 ||
      !american(shortest) || !american(longest) || shortest > longest) return null;
  return {min_depth_usd: String(amount), odds_min: String(shortest), odds_max: String(longest)};
}

function writeThresholdInputs() {
  for (const name of thresholdNames) field(name).value = requestedThresholds[name];
}

function readLocation() {
  const query = new URLSearchParams(location.search);
  for (const name of [...filterNames, 'rows']) {
    const control = field(name);
    const value = query.get('board_' + name);
    control.value = [...control.options].some(option => option.value === value)
      ? value : name === 'rows' ? defaultPageSize : '';
  }
  const savedOffset = Number(query.get('board_offset'));
  offset = Number.isInteger(savedOffset) && savedOffset > 0 && savedOffset <= 2147483647 ? savedOffset : 0;
  gameSearch = (query.get('board_search') || '').trim().slice(0, 120);
  field('search').value = gameSearch;
  const sort = query.get('board_sort');
  ageSort = sort === 'newest' || sort === 'oldest' ? sort : '';
  requestedThresholds = validatedThresholds(Object.fromEntries(thresholdNames.map(name =>
    [name, query.get('board_' + name) || liveDefaults[name]]))) || {...liveDefaults};
  writeThresholdInputs();
  updateHeading();
  rememberDashboardScan(query);
}

function showAppliedFilters(effective = requestedThresholds) {
  const active = ['sport', 'family', 'venue'].map(name => {
    const control = field(name);
    return control.value ? control.selectedOptions[0].textContent : '';
  }).filter(Boolean);
  if (gameSearch) active.push(gameSearch);
  if (rankedView()) {
    const amount = number(effective.min_depth_usd) ?? Number(liveDefaults.min_depth_usd);
    const american = value => Number(value) > 0 ? '+' + value : String(value).replace('-', '−');
    const sort = ageSort === 'oldest' ? 'Oldest quote first' : ageSort === 'newest' ? 'Newest quote first' : 'EV high to low';
    active.push(sort, `At least ${cash.format(amount).replace(/\.00$/, '')} executable at posted odds or better`,
      `${american(effective.odds_min ?? liveDefaults.odds_min)} to ${american(effective.odds_max ?? liveDefaults.odds_max)} inclusive`);
  } else if (savedView()) {
    active.push('Main and alternate lines', 'Saved prices and EV');
    if (ageSort) active.push(ageSort === 'oldest' ? 'Oldest quote first' : 'Newest quote first');
  }
  applied.textContent = active.join(' · ');
  applied.hidden = !active.length;
}

function updateHeading() {
  const labels = {all: 'Latest saved snapshot', fresh: 'Fresh venue prices', unavailable: 'Offers with EV unavailable'};
  byId('dashboard-opportunities').textContent = labels[field('view').value] || 'Ranked EV';
  const saved = savedView();
  byId('dashboard-venue-heading').textContent = saved ? 'Venue' : 'Best venue';
  byId('dashboard-posted-heading').textContent = saved ? 'Saved odds' : 'Posted odds';
  byId('dashboard-fair-heading').textContent = saved ? 'Saved fair odds' : 'Fair odds';
  evHeading.textContent = saved ? 'Saved EV' : 'EV';
  byId('dashboard-book-heading').textContent = saved ? 'Book status' : 'Executable size';
  liveFilterControls.hidden = !rankedView();
  for (const name of thresholdNames) field(name).disabled = !rankedView();
  field('sort').options[0].textContent = saved ? 'Snapshot order' : 'EV (high to low)';
  field('sort').value = ageSort;
  clear.hidden = !gameSearch && !ageSort && !filterNames.some(name => field(name).value) &&
    thresholdNames.every(name => requestedThresholds[name] === liveDefaults[name]);
  gameHistory.hidden = !gameSearch;
  if (gameSearch) {
    const historyFilters = new URLSearchParams({search: gameSearch});
    for (const name of ['sport', 'family']) if (field(name).value) historyFilters.set(name, field(name).value);
    gameHistory.href = '/data?' + historyFilters;
  }
  showAppliedFilters();
}

function writeLocation(replace = false) {
  const url = new URL(location.href);
  for (const [name, value] of [...filterNames.map(name => [name, field(name).value]),
    ['rows', field('rows').value === defaultPageSize ? '' : field('rows').value], ['offset', offset],
    ['search', gameSearch], ['sort', ageSort], ...thresholdNames.map(name =>
      [name, requestedThresholds[name] === liveDefaults[name] ? '' : requestedThresholds[name]])]) {
    if (value) url.searchParams.set('board_' + name, value);
    else url.searchParams.delete('board_' + name);
  }
  if (url.href !== location.href) history[replace ? 'replaceState' : 'pushState'](null, '', url);
  rememberDashboardScan(url.searchParams);
}

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function cell(tr, heading, ...values) {
  const td = node('td');
  td.dataset.label = heading;
  td.setAttribute('role', 'cell');
  td.append(...values);
  tr.append(td);
}

function exactPrice(row) {
  const posted = row.posted || {};
  return posted.value == null ? 'Not recorded' : `${posted.value} ${readable(posted.units)}`;
}

function venuePrice(row) {
  if (!row.native_source) return row.display.posted_odds || exactPrice(row);
  const price = row.posted?.native_price_probability;
  if (price == null) return 'Unavailable';
  if (row.venue === 'prophetx') return row.display.posted_odds;
  const shown = priceDisplay({...row, posted: {value: price, units: 'probability'}});
  return [shown.primary, shown.secondary].filter(Boolean).join(' ');
}

function bet(row) {
  return selection(row);
}

const quoteKey = row => `${row.pull_id}:${row.id}`;
const focusKey = row => row.native_source ? `${row.venue}:${row.id}` : quoteKey(row);
const betKey = row => row.bet_id || row.id;
const exactKey = row => JSON.stringify([row.market_id, row.pull_id, row.id, row.revision]);
const venueOfferKey = row => JSON.stringify([row.venue, row.id]);
const current = row => Date.parse(row.eligible_until) > dashboardClock.now() &&
  !(Date.parse(row.dashboard_depth?.valid_until) <= dashboardClock.now());
const ev = row => percent(row.calculation.net_ev_percent) || row.display.net_ev || 'EV unavailable';
const cash = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD'});

function visibleQuote(row) {
  if (savedView()) {
    const saved = row.saved_quote || row;
    return {...row, savedSnapshot: true, savedUntil: saved.eligible_until,
      posted: saved.posted || {}, display: saved.display || {}, calculation: saved.calculation || {},
      times: saved.times, savedLiquidity: saved.liquidity};
  }
  if (!row.native_source) return current(row) ? row : null;
  const view = field('view').value;
  const fresh = current(row);
  if (!fresh) return null;
  const refExpired = Date.parse(row.liquidity?.reference_valid_until) <= dashboardClock.now();
  if (!refExpired) return row;
  if (!view) return null;
  const liquidity = {...row.liquidity, modeled_net_ev: null, reason: 'reference_stale'};
  const display = {...row.display, fair_odds: null, net_ev: null};
  return {...row, display, liquidity,
    calculation: {...row.calculation, status: 'unavailable', net_ev_ratio: null, net_ev_percent: null}};
}

function expiryStatus(row) {
  const now = dashboardClock.now();
  if (row.book_status === 'withdrawn') return 'Quote withdrawn';
  if (row.book_status === 'stale' || Date.parse(row.savedUntil || row.eligible_until) <= now ||
      Date.parse(row.dashboard_depth?.valid_until) <= now) return 'Quote expired';
  if (row.native_source && Date.parse(row.liquidity?.reference_valid_until) <= now) return 'Fair reference expired';
  return null;
}

function updateInspectorStatus() {
  if (!selectedQuote) return;
  const {row} = selectedQuote;
  const lastStatus = expiryStatus(row) || selectedQuote.lastStatus || recentQuotes.get(exactKey(row))?.lastStatus;
  inspectorStatus.hidden = !lastStatus && !row.savedSnapshot;
  const text = lastStatus ? `${lastStatus}. Saved evidence for this exact quote.` : row.savedSnapshot ? 'Price and calculation from the saved snapshot.' : '';
  if (inspectorStatus.textContent !== text) inspectorStatus.textContent = text;
}

function rememberRemoved(quotes) {
  const live = new Map(quotes.filter(row => current(row) && !expiryStatus(row))
    .map(row => [venueOfferKey(row), row]));
  let changed = false;
  for (const [identity, row] of [...visibleLiveQuotes].reverse()) {
    const key = exactKey(row);
    if (live.has(identity) || recentQuotes.has(key)) continue;
    recentQuotes.set(key, {row, lastStatus: expiryStatus(row) || 'Left the current list'});
    changed = true;
  }
  visibleLiveQuotes = live;
  if (changed) {
    const focusedKey = document.activeElement?.dataset.recentQuote;
    const preferredKey = focusedKey || document.activeElement?.dataset.exactQuote || (selectedQuote && exactKey(selectedQuote.row));
    const preferred = recentQuotes.get(preferredKey);
    if (preferred) {
      recentQuotes.delete(preferredKey);
      recentQuotes.set(preferredKey, preferred);
    }
    for (const key of [...recentQuotes.keys()].slice(0, -recentQuoteLimit)) recentQuotes.delete(key);
    recent.hidden = false;
    recentList.replaceChildren(...[...recentQuotes].reverse().map(([key, {row, lastStatus}]) => {
      const item = node('li');
      const button = node('button', `${bet(row)} · ${row.game} · ${bookName(row.venue)}`, 'dashboard-bet');
      button.type = 'button';
      button.dataset.recentQuote = key;
      button.setAttribute('aria-haspopup', 'dialog');
      button.onclick = () => inspect(row, lastStatus);
      item.append(button, node('span', lastStatus));
      return item;
    }));
    if (focusedKey) (recentButton(focusedKey) || recent.querySelector('summary')).focus({preventScroll: true});
  }
  updateInspectorStatus();
}

function recentButton(key) {
  return [...recentList.querySelectorAll('button')].find(button => button.dataset.recentQuote === key);
}

function quoteAge(row) {
  if (row.native_source && !row.times?.source_at && row.times?.received_at) {
    return ageNode(row.times.received_at, 'Received ', dashboardClock.now());
  }
  return ageNode(row.times?.source_at, '', dashboardClock.now());
}

function unknownLiquidity(liquidity, reason) {
  return {status: 'unknown', reason: reason || 'stale_book', intended_stake_usd: liquidity?.intended_stake_usd,
    book_received_at: liquidity?.book_received_at, published_at: liquidity?.published_at};
}

function availableLiquidity(row) {
  const liquidity = row.dashboard_depth || row.liquidity;
  if (liquidity?.valid_until && Date.parse(liquidity.valid_until) <= dashboardClock.now()) {
    return unknownLiquidity(liquidity, 'stale_book');
  }
  return liquidity;
}

function bookCue(row) {
  if (row.savedSnapshot) {
    const state = row.book_status === 'withdrawn' ? 'Withdrawn' : row.book_status === 'unobserved' ? 'Availability unknown'
      : expiryStatus(row) === 'Quote expired' ? 'Book expired' : row.book_status === 'fresh' && current(row) ? 'Fresh book'
      : 'Availability unknown';
    const cue = node('span', state, 'dashboard-book-cue');
    if (state === 'Fresh book') cue.dataset.bookState = 'fresh';
    return cue;
  }
  const liquidity = availableLiquidity(row);
  const cue = node('span', '—', 'dashboard-book-cue');
  if (!liquidity) return cue;
  if (row.book_status === 'stale' || (row.book_status !== 'unobserved' && liquidity.reason === 'stale_book')) {
    cue.textContent = 'Book expired';
    return cue;
  }
  const size = liquidity.size_status || liquidity.status;
  const supported = number(row.dashboard_depth ? liquidity.available_purchase_usd : liquidity.modeled_stake_usd);
  if (row.book_status === 'fresh') cue.dataset.bookState = 'fresh';
  if (['empty', 'confirmed_empty'].includes(size)) cue.textContent = 'No displayed size';
  else if (supported > 0 && liquidity.reason !== 'fee_mode_changed' && ['full_size', 'partial_size'].includes(size)) {
    cue.textContent = `${cash.format(supported)} ${row.dashboard_depth ? 'at posted odds or better' : 'supported'}`;
  } else if (row.book_status === 'fresh') cue.textContent = 'Fresh book';
  return cue;
}

function evidenceButton(row, label) {
  const button = node('button', label, 'dashboard-bet');
  button.type = 'button';
  button.dataset.quote = quoteKey(row);
  button.dataset.focusKey = focusKey(row);
  button.dataset.exactQuote = exactKey(row);
  button.setAttribute('aria-haspopup', 'dialog');
  button.setAttribute('aria-label', `${bet(row)} · ${row.game} · ${bookName(row.venue)} · View evidence`);
  button.onclick = () => inspect(row);
  return button;
}

function otherVenues(row, expanded) {
  const quotes = row.other_quotes || [];
  if (!quotes.length) return '';
  const list = node('ul');
  for (const quote of quotes) {
    const item = node('li');
    const price = venuePrice(quote);
    const label = quote.savedSnapshot ? `${price} saved · ${ev(quote)} saved EV` : quote.native_source ? price : `${price} · ${ev(quote)} quote EV`;
    item.append(evidenceButton(quote, bookName(quote.venue)), node('span', label),
      node('small', `${quote.savedSnapshot ? 'Saved fair' : 'Fair'} ${quote.display.fair_odds || 'odds unavailable'} · `));
    item.lastChild.append(quoteAge(quote));
    if (quote.liquidity || quote.savedSnapshot) item.append(bookCue(quote));
    list.append(item);
  }
  const details = node('details', undefined, 'dashboard-other-venues');
  details.open = expanded;
  details.append(node('summary', `${quotes.length} other ${quotes.length === 1 ? 'quote' : 'quotes'}`), list);
  return details;
}

function offerRow(row, expanded) {
  const tr = node('tr');
  tr.dataset.bet = betKey(row);
  tr.setAttribute('role', 'row');
  tr.onclick = event => {
    if (!event.target.closest('button,a,details')) inspect(row);
  };
  cell(tr, 'Game', node('strong', row.game), node('small', `${row.league} · ${dateTime(row.kickoff)}`));
  const period = row.period && row.period !== 'full_game' ? ` · ${readable(row.period)}` : '';
  const line = row.line_role === 'alternate' ? ' · Alternate' : '';
  cell(tr, 'Bet', evidenceButton(row, bet(row)), node('small', readable(row.family) + period + line));
  cell(tr, row.savedSnapshot ? 'Venue' : 'Best venue', node('strong', bookName(row.venue)), otherVenues(row, expanded));
  cell(tr, row.savedSnapshot ? 'Saved odds' : 'Posted odds', venuePrice(row));
  cell(tr, row.savedSnapshot ? 'Saved fair odds' : 'Fair odds', row.display.fair_odds || 'Unavailable');
  const value = ev(row);
  const quoted = node('span', value, 'dashboard-quoted-ev');
  quoted.dataset.sign = value === 'EV unavailable' ? 'unavailable' : row.calculation.status;
  const fee = row.savedSnapshot && row.savedLiquidity?.fee_mode && value !== 'EV unavailable'
    ? [node('small', row.savedLiquidity.fee_mode.enabled ? 'Fees included' : 'Fees excluded')] : [];
  cell(tr, row.savedSnapshot ? 'Saved EV' : 'EV', quoted, ...fee);
  cell(tr, row.savedSnapshot ? 'Book status' : 'Executable size', bookCue(row));
  cell(tr, 'Quote age', quoteAge(row));
  return tr;
}

function facts(entries) {
  const dl = node('dl', undefined, 'dashboard-facts');
  for (const [key, value] of entries) dl.append(node('dt', key), node('dd', value ?? 'Not recorded'));
  return dl;
}

function mathSection(row, kind) {
  const [heading, ...lines] = explanation(row, kind);
  const detail = node('details');
  detail.append(node('summary', heading), ...lines.map(line => node('p', line)));
  return detail;
}

function link(text, href) {
  const a = node('a', text);
  a.href = href;
  return a;
}

function savedLiquidity(row) {
  const liquidity = liquidityDetails(row, {saved: true});
  if (!liquidity) return null;
  const saved = node('details');
  saved.append(node('summary', 'Saved liquidity estimate and book'), liquidity);
  return saved;
}

function nativeDecision(section, native, row, modeled, archived) {
  const depth = modeled.liquidity || {};
  const book = modeled.liquidity_evidence_is_saved ? null : modeled.liquidity_evidence;
  const now = dashboardClock.now();
  const until = bookValidity(depth, book);
  const original = native.row || row;
  const preview = modeled.preview_offer;
  const offered = venuePrice(preview || original) || 'Unavailable';
  const usable = !archived && !modeled.liquidity_book_inactive && Date.parse(until) > now && offered !== 'Unavailable';
  const reference = preview ? preview.reference : native.reference;
  const fairUsable = usable && reference?.prices?.length > 1 && Date.parse(depth.reference_valid_until) > now &&
    !['reference_stale', 'reference_withdrawn', 'reference_revision_changed'].includes(depth.reason);
  const fee = depthFeeAssumption(modeled.liquidity_book_inactive ? native.row?.liquidity || {fee_mode: native.fee_mode} : depth);
  const summary = facts([
    ...(usable ? [['Current venue price', offered]] : row.savedSnapshot ? [] : [['Saved venue price', offered]]),
    ...(usable && !row.savedSnapshot && preview?.revision && preview.revision !== row.revision ? [['Saved venue price', venuePrice(original)]] : []),
    ['Price status', usable ? `Current through ${evidenceClock(until)}` : 'Current price unavailable'],
    [usable ? 'Price source time' : 'Saved price source time', evidenceClock(usable ? depth.book_source_at || book?.source_at : native.book.source_at)],
    ['Fair reference', fairUsable ? `${bookName(reference.book)} · ${reference.fair_odds || 'Fair odds unrecorded'}` : 'Unavailable for current EV'],
    [usable ? 'Fee treatment' : 'Saved fee treatment', fee],
    ['Size at requested budget', usable ? modeledSizeSummary(depth) : 'Current size unknown'],
  ]);
  const referenceOpen = Boolean(section.querySelector('details[open]'));
  section.replaceChildren(node('h3', 'Exact quote'), summary);
  if (!usable) section.append(node('p', 'Current size and acquisition price require a fresh matching book.', 'research-muted'));
  if (!fairUsable) {
    if (!reference?.prices?.length) section.append(node('p', 'Exact sportsbook reference unavailable.'));
    section.append(node('p', 'A current two-sided reference is required to evaluate EV for this exact line.', 'research-muted'));
  }
  if (usable && fee !== 'Fees included') {
    section.append(node('p', fee === 'Fees excluded' ? 'The modeled return is before fees.' :
      'An after-fee return requires verified fee terms.', 'research-muted'));
  }
  const capturedReference = reference?.prices?.length ? reference : native.reference;
  if (capturedReference?.prices?.length) {
    const details = node('details'), prices = node('ul');
    details.open = referenceOpen;
    for (const price of capturedReference.prices) {
      const side = readable(price.side) + (price.side === capturedReference.selected_outcome ? ' (this bet)' : '');
      prices.append(node('li', `${side} · ${price.price_american} · ${evidenceClock(price.source_at) || 'Source time not recorded'}`));
    }
    details.append(node('summary', fairUsable ? 'Reference prices' : 'Saved reference prices'),
      node('p', `${bookName(capturedReference.book)}${capturedReference.fair_odds ? ` · Fair odds ${capturedReference.fair_odds}` : ''}`), prices);
    section.append(details);
  }
}

function renderEvidence(row, evidence, query, signal, archived) {
  if (evidence.native_offer) {
    const native = evidence.native_offer;
    const book = {liquidity: evidence.liquidity || row.liquidity, liquidity_evidence: evidence.liquidity_evidence};
    const summary = node('section', undefined, 'native-quote-summary');
    if (archived) nativeDecision(summary, native, row, book, true);
    const size = archived ? savedLiquidity({...row, ...book}) :
      amountResearch('dashboard', {...row, ...book}, (output, modeled) => {
        nativeDecision(summary, native, row, modeled, false);
        const details = liquidityDetails(modeled);
        output.replaceChildren(...[details].filter(Boolean));
      }, {signal, savedLiquidity: native.row?.liquidity, clock: dashboardClock});
    const sources = facts([
      ['Venue event', native.book.event_id],
      ['Native market', native.book.market_id], ['Native outcome', native.book.outcome_id],
      ['Native side', native.book.native_side], ['Saved book source time', evidenceClock(native.book.source_at)],
      ['Saved book received', evidenceClock(native.book.received_at)], ['Saved book expires', evidenceClock(native.book.valid_until)],
      ['Calculation time', native.calculated_at], ['Shared game', native.game_link.canonical_game_id],
      ['Game match', native.game_link.method || native.game_link.reason],
      ['SportsGameOdds event', native.game_link.sgo_event_id],
    ]);
    const exact = node('details');
    exact.append(node('summary', 'Native book, fees, game match and SGO audit'), node('pre', JSON.stringify(native, null, 2)));
    const actions = node('div', undefined, 'dashboard-evidence-actions');
    if (native.game_link.status === 'matched' && native.game_link.sgo_event_id) {
      actions.append(link('Open this game in Market history', '/data?' + new URLSearchParams({
        event_id: native.game_link.sgo_event_id, sport: row.league, family: row.family,
      })));
    }
    actions.append(link('Export saved evidence', '/api/research/market-export?' + query));
    const saved = row.savedSnapshot ? facts([
      ['Saved venue price', venuePrice(row)], ['Saved fair odds', row.display.fair_odds || 'Unavailable'],
      ['Saved EV', ev(row)], ['Saved price received', evidenceClock(row.times?.received_at)],
    ]) : null;
    content.replaceChildren(...[node('p', `${row.game} · ${dateTime(row.kickoff)}`), saved, summary,
      archived ? lastAmountEvaluation(row) : null, size, opposingLegs(row, {signal, clock: dashboardClock}),
      actions, sources, exact].filter(Boolean));
    return;
  }
  const offer = evidence.selected_offer;
  const stored = offer?.calculation_payload;
  if (!stored || !['positive', 'negative', 'zero'].includes(offer.calculation?.status)) {
    if (row.savedSnapshot && offer) {
      const exact = node('details');
      exact.append(node('summary', 'Exact captured offer'), node('pre', JSON.stringify(offer, null, 2)));
      content.replaceChildren(node('p', `${row.game} · ${dateTime(row.kickoff)}`), facts([
        ['Saved posted odds', venuePrice(row)], ['Saved EV', 'Unavailable'], ['Received', row.times?.received_at],
      ]), link('Open this exact offer in Market history', '/data?' + new URLSearchParams({
        market: row.market_id, pull: row.pull_id, offer: row.id, revision: row.revision,
      })), link('Export saved evidence', '/api/research/market-export?' + query), exact);
      return;
    }
    throw Error('Exact calculation evidence unavailable.');
  }
  const saved = archived || row.savedSnapshot;
  const quote = node('section');
  quote.append(node('h3', 'Exact quote'), facts([
    [saved ? 'Saved posted odds' : 'Posted odds', row.display.posted_odds],
    ['Original source value', exactPrice(row)],
    [saved ? 'Saved fair odds' : 'Fair odds', row.display.fair_odds],
    [saved ? 'Saved net EV' : 'Net EV', row.display.net_ev == null ? null : `${row.display.net_ev} · ${quoteFeeAssumption(stored)}`],
    ['Source', stored.source?.provider === 'sportsgameodds' ? 'SportsGameOdds' : bookName(stored.source?.provider)],
    ['Source timestamp', row.times?.source_at],
    ['Received', row.times?.received_at],
    ['Calculated', stored.calculated_at],
    ['Period', readable(offer.period || row.period)],
    ['Settlement rules', offer.normalized_record?.market_identity?.rules],
    ['Fee assumption', stored.fee_mode?.enabled === false ? '$0 modeled fees · fees disabled when calculated' : readable(stored.fee?.classification)],
  ]));

  const reference = node('section');
  const used = stored.reference;
  reference.append(node('h3', 'Reference prices'), node('p', `${bookName(used.book)} sets the fair odds for the exact line.`));
  const prices = node('ul');
  for (const price of used.prices || []) {
    const side = readable(price.side) + (price.side === used.selected_outcome ? ' (this bet)' : '');
    prices.append(node('li', `${side} · ${price.price_american} · ${dateTime(price.source_at)}`));
  }
  reference.append(prices, mathSection(stored, 'fair'));

  const calculation = node('section');
  calculation.append(node('h3', 'Calculation evidence'), node('p', 'EV is expected net profit divided by committed cash. This estimate uses the stored no-vig probability and models win and loss cashflows.'), mathSection(stored, 'ev'), mathSection(stored, 'after'));
  const exact = node('details');
  exact.append(node('summary', 'Exact inputs, cashflows and calculation record'), node('pre', JSON.stringify(evidence.selected_offer, null, 2)));
  const actions = node('div', undefined, 'dashboard-evidence-actions');
  actions.append(link('Open original odds pull in Data', '/data?' + new URLSearchParams({evidence: 'pulls', pull: row.pull_id, sport: row.league, family: row.family})),
    link('Open this exact offer in Market history', '/data?' + new URLSearchParams({
      market: row.market_id, pull: row.pull_id, offer: row.id, revision: row.revision, sport: row.league, family: row.family,
    })),
    link('Export this calculation', '/api/research/market-export?' + query));

  const book = {liquidity: evidence.liquidity || row.liquidity,
    liquidity_evidence: evidence.liquidity_evidence};
  const size = archived ? savedLiquidity({...row, ...book}) : book.liquidity ? amountResearch('dashboard', {...row, ...book}, (output, modeled) => {
    const currentBook = liquidityDetails(modeled);
    output.replaceChildren(...[currentBook].filter(Boolean));
  }, {signal, clock: dashboardClock}) : null;

  content.replaceChildren(...[node('p', `${row.game} · ${dateTime(row.kickoff)}`),
    node('p', 'Snapshot from the Dashboard read. The original source time is shown below.', 'research-muted'),
    quote, reference, archived ? lastAmountEvaluation(row) : null, size,
    payoutExample(stored), calculation, actions, exact].filter(Boolean));
}

async function inspect(row, lastStatus) {
  selectedQuote = {row, lastStatus};
  updateInspectorStatus();
  byId('dashboard-inspector-title').textContent = `${bet(row)} · ${bookName(row.venue)}`;
  const progress = node('p', 'Reading this exact saved quote…');
  progress.setAttribute('role', 'status');
  content.replaceChildren(progress);
  if (!inspector.open) inspector.showModal();
  inspector.scrollTop = 0;
  evidenceRead?.abort();
  const controller = new AbortController();
  evidenceRead = controller;
  const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]);
  const query = new URLSearchParams({market_id: row.market_id, pull_id: row.pull_id, offer_id: row.id, revision: row.revision});
  try {
    const params = new URLSearchParams(query);
    if (!lastStatus) params.set('liquidity', '1');
    const requestStarted = performance.now();
    const evidence = await get(lastStatus ? '/api/research/market-export' : '/api/research/market', params, signal);
    if (evidenceRead === controller && inspector.open) {
      dashboardClock.observe(evidence.read_at, requestStarted);
      renderEvidence(row, evidence, query, controller.signal, Boolean(lastStatus));
    }
  } catch {
    if (evidenceRead !== controller || !inspector.open) return;
    progress.textContent = 'The exact saved quote could not be loaded.';
    const retry = node('button', 'Retry evidence');
    retry.type = 'button';
    retry.onclick = () => inspect(row, lastStatus);
    content.replaceChildren(progress, retry);
    if (!row.native_source) content.append(link('Open original odds pull in Data', '/data?' + new URLSearchParams({evidence: 'pulls', pull: row.pull_id})));
  }
}

function rowButton(key, exact) {
  return [...rows.querySelectorAll('button[data-focus-key]')].find(button =>
    button.dataset.focusKey === key && (!exact || button.dataset.exactQuote === exact));
}

inspector.addEventListener('close', () => {
  evidenceRead?.abort();
  evidenceRead = undefined;
  const row = selectedQuote?.row;
  const saved = row && recentButton(exactKey(row));
  const live = row && !selectedQuote.lastStatus && rowButton(focusKey(row), row.savedSnapshot ? exactKey(row) : null);
  (live || (saved && (recent.open ? saved : recent.querySelector('summary'))) || reload).focus({preventScroll: true});
  selectedQuote = undefined;
});

function dashboardState(packet, hasRows, expiring) {
  const state = packet.availability || {};
  if (savedView()) return hasRows ? '' : 'No saved offers match these filters.';
  if (packet.source_authority === 'official_venue_apis' && field('view').value) {
    if (hasRows) return '';
    return field('view').value === 'unavailable' ? 'No fresh venue prices with EV unavailable match these filters.'
      : field('view').value === 'fresh' ? 'No fresh venue prices match these filters.'
      : 'No stored venue offers match these filters.';
  }
  if (expiring) return hasRows ? 'Expired quotes are excluded.' : 'No ranked live offers. Earlier quotes have expired.';
  const counts = packet.valuation_coverage;
  if (rankedView() && counts) {
    if (hasRows) return '';
    if (!counts.priced) return 'No fresh priced books match these filters.';
    if (!counts.in_odds_range) return 'Fresh prices fall outside the applied odds range.';
    if (!counts.at_price_minimum) return 'Fresh books do not show the required executable amount at posted odds or better.';
    if (!counts.current_reference) return 'Offers at the required size lack a current sportsbook reference for the exact line.';
    return 'Current offers could not be evaluated with verified fees and settlement.';
  }
  if (hasRows) {
    if (state.pull_incomplete) return 'Some odds pulls are incomplete.';
    if (state.expired_positive) return 'Stale or withdrawn quotes are excluded.';
    if (state.inputs_unavailable) return 'Some bets are missing prices or reference odds.';
    return '';
  }
  if (state.expired_positive) return 'No ranked live offers. Earlier estimates have stale or withdrawn inputs.';
  if (state.pull_incomplete) return 'No ranked live offers. Some odds pulls are incomplete.';
  if (state.inputs_unavailable) return 'Some calculations are unavailable. Stored prices or references did not pass the current evidence checks.';
  if (filterNames.some(name => field(name).value)) return 'No opportunities match these filters.';
  if (!state.price_available) return 'No current quotes are available in the collection window.';
  return 'No ranked live offers match these filters.';
}

function reconcileRows(groups) {
  const byBet = new Map(groups.map(row => [betKey(row), row]));
  const order = [...byBet.keys()];
  if (rankedView()) displayedOrder = order;
  else {
    const prior = new Set(displayedOrder);
    displayedOrder = displayedOrder.filter(key => byBet.has(key));
    displayedOrder.push(...order.filter(key => !prior.has(key)));
  }
  const ordered = displayedOrder.every((key, i) => key === order[i]);
  const evOrder = ordered && !ageSort && rankedView() ? 'descending' : 'none';
  const ageOrder = ordered && ageSort ? (ageSort === 'newest' ? 'ascending' : 'descending') : 'none';
  if (evHeading.getAttribute('aria-sort') !== evOrder) evHeading.setAttribute('aria-sort', evOrder);
  if (ageHeading.getAttribute('aria-sort') !== ageOrder) ageHeading.setAttribute('aria-sort', ageOrder);

  const existing = new Map([...rows.children].map(row => [row.dataset.bet, row]));
  for (const [key, element] of existing) if (!byBet.has(key)) element.remove();
  let nextRow = rows.firstElementChild;
  const now = dashboardClock.now();
  for (const key of displayedOrder) {
    const row = byBet.get(key);
    const expiredBooks = [row, ...row.other_quotes].map(quote => [expiryStatus(quote), Date.parse(quote.liquidity?.valid_until) <= now]);
    const signature = JSON.stringify([row, expiredBooks]);
    const previousRow = existing.get(key);
    let element = previousRow;
    if (!previousRow || renderedQuotes.get(previousRow) !== signature) {
      element = offerRow(row, Boolean(previousRow?.querySelector('details[open]')));
      renderedQuotes.set(element, signature);
      if (previousRow) {
        previousRow.replaceWith(element);
        if (previousRow === nextRow) nextRow = element;
      }
    }
    if (element !== nextRow) rows.insertBefore(element, nextRow);
    nextRow = element.nextElementSibling;
  }
}

function renderVenueBooks(venues = []) {
  clearTimeout(venueExpiryTimer);
  venueBooks.hidden = venues.length === 0;
  const now = dashboardClock.now();
  let nextExpiry = Infinity;
  const summary = venues.map(({venue, expiries, access}) => {
    let count = 0;
    for (const bucket of expiries) {
      const at = Date.parse(bucket.at);
      if (at > now) {
        count += bucket.count;
        nextExpiry = Math.min(nextExpiry, at);
      }
    }
    const unavailable = access.collection === 'source_paused' ? 'Paused'
      : access.collection === 'collection_stopped' ? 'Collection stopped'
      : access.reason === 'prophetx_production_affiliate_key_and_tournament_ids_required' ||
        access.reason === 'prophetx_market_data_entitlement_denied' ? 'Access needed' : 'No fresh books';
    return {venue, fresh: count > 0, text: count ? `${count} fresh` : unavailable};
  });
  const presentation = JSON.stringify(summary);
  if (presentation !== venuePresentation) {
    venuePresentation = presentation;
    const focused = venueList.contains(document.activeElement) ? document.activeElement.closest('li')?.dataset.venue : null;
    venueList.replaceChildren(...summary.map(({venue, fresh, text}) => {
      const item = node('li');
      item.dataset.venue = venue;
      const state = node('span', text);
      state.dataset.fresh = fresh;
      const open = node('button', bookName(venue));
      open.type = 'button';
      open.setAttribute('aria-label', `Show fresh ${bookName(venue)} prices`);
      open.onclick = () => {
        field('venue').value = venue;
        field('view').value = 'fresh';
        field('search').value = gameSearch = '';
        changeSelection();
        field('venue').focus({preventScroll: true});
      };
      item.append(open, state);
      return item;
    }));
    if (focused) [...venueList.children].find(item => item.dataset.venue === focused)?.querySelector('button')?.focus({preventScroll: true});
  }
  if (!document.hidden && Number.isFinite(nextExpiry)) {
    venueExpiryTimer = setTimeout(() => renderVenueBooks(venues), Math.ceil(nextExpiry - now));
  }
}

function render(packet) {
  renderVenueBooks(packet.venue_books);
  showAppliedFilters(packet.filters || requestedThresholds);
  savedAsOf.hidden = !savedView();
  savedAsOf.textContent = savedView() && Number.isFinite(Date.parse(packet.read_at)) ? `Snapshot read ${dateTime(packet.read_at)}.` : '';
  const currentRows = packet.rows.flatMap(group => {
    const quotes = [group, ...(group.other_quotes || [])].map(visibleQuote).filter(Boolean);
    if (!quotes.length) return [];
    const [first, ...other_quotes] = quotes;
    return [{...first, other_quotes}];
  });
  const focused = document.activeElement;
  const focusedBet = focused?.closest('[data-bet]')?.dataset.bet;
  if (!savedView() && packet.offset === offset) rememberRemoved(packet.rows.flatMap(row => [row, ...(row.other_quotes || [])]));
  else updateInspectorStatus();
  reconcileRows(currentRows);
  openSnapshot.hidden = !rankedView() || Boolean(currentRows.length);
  byId('dashboard-table').hidden = currentRows.length === 0;
  feeNote.hidden = savedView() || !currentRows.some(row => row.calculation.net_ev_percent != null && row.liquidity?.fee_mode?.enabled === false);
  if (focusedBet && document.activeElement !== focused) {
    const refreshed = [...rows.children].find(row => row.dataset.bet === focusedBet);
    const control = focused.dataset.focusKey ? rowButton(focused.dataset.focusKey, savedView() ? focused.dataset.exactQuote : null) : refreshed?.querySelector('summary');
    const saved = recentButton(focused.dataset.exactQuote);
    (control || refreshed?.querySelector('button') || (saved && (recent.open ? saved : recent.querySelector('summary'))) || reload).focus({preventScroll: true});
  }
  const expiring = currentRows.length !== packet.rows.length;
  const message = dashboardState(packet, currentRows.length, expiring);
  if (!(boardReadFailed && savedView()) && status.textContent !== message) status.textContent = message;
  byId('dashboard-pages').hidden = expiring || !currentRows.length;
  previous.hidden = next.hidden = packet.total <= pageSize();
  const pageStatus = byId('dashboard-page');
  const range = `${packet.offset + 1}–${packet.offset + packet.rows.length} of ${packet.total} bets`;
  if (pageStatus.textContent !== range) pageStatus.textContent = range;
  previous.disabled = Boolean(read) || offset === 0;
  next.disabled = Boolean(read) || offset + pageSize() >= packet.total;
}

function schedule() {
  clearTimeout(refreshTimer);
  if (closed || document.hidden) return;
  const now = dashboardClock.now();
  const deadline = Math.min(...(snapshot?.rows || []).flatMap(row => [row, ...(row.other_quotes || [])])
    .flatMap(row => [row.eligible_until, row.liquidity?.valid_until, row.liquidity?.reference_valid_until, row.dashboard_depth?.valid_until,
      row.saved_quote?.eligible_until])
    .map(Date.parse).filter(at => at > now));
  const delay = Math.min(30000, Math.ceil(deadline - now));
  refreshTimer = setTimeout(() => {
    if (deadline <= dashboardClock.now() && snapshot) render(snapshot);
    requestRefresh();
  }, delay);
}

function requestRefresh() {
  if (closed || document.hidden) return;
  if (read) refreshAfterRead = true;
  else refresh();
}

function cancelUpdateBatch() {
  clearTimeout(updateBatchTimer);
  updateBatchTimer = undefined;
}

function stopUpdates() {
  clearTimeout(updatesRetryTimer);
  cancelUpdateBatch();
  updatesDelay = initialUpdatesDelay;
  updates?.close();
  updates = undefined;
  refreshAfterRead = false;
}

function watchUpdates() {
  stopUpdates();
  connectUpdates();
}

function connectUpdates() {
  if (closed || document.hidden || typeof EventSource === 'undefined') return;
  const query = new URLSearchParams();
  for (const name of ['sport', 'family', 'venue']) if (field(name).value) query.set(name, field(name).value);
  const stream = new EventSource('/api/research/dashboard-updates?' + query);
  updates = stream;
  stream.onmessage = () => {
    if (updates !== stream) return;
    updatesDelay = initialUpdatesDelay;
    // Start a fixed window so sustained notices cannot postpone the next read.
    if (updateBatchTimer === undefined) updateBatchTimer = setTimeout(requestRefresh, updateBatchDelay);
  };
  stream.onerror = () => {
    if (updates !== stream) return;
    // HTTP errors can close EventSource permanently. Own one retry path also for network errors.
    stream.close();
    updates = undefined;
    if (closed || document.hidden) return;
    updatesRetryTimer = setTimeout(connectUpdates, updatesDelay);
    updatesDelay = Math.min(updatesDelay * 2, maxUpdatesDelay);
  };
}

async function get(path, params, signal) {
  const response = await fetch(path + '?' + new URLSearchParams(params), {cache: 'no-store', signal});
  if (!response.ok) throw Error('Stored prices unavailable');
  return response.json();
}

function renderCoverage(packet, scope) {
  const gaps = Object.entries(packet.access || {}).flatMap(([venue, state]) => {
    const name = bookName(venue);
    return [state.collection, state.reason].filter(Boolean).map(reason => `${name} · ${readable(reason)}`)
      .concat(Object.entries(state.leagues || {}).map(([league, reason]) => `${name} · ${league} · ${readable(reason)}`));
  });
  coverageContent.replaceChildren(...gaps.map(gap => node('p', gap)), packet.coverage?.length
    ? coverageRows(packet.coverage, bookName, packet.liquidity_stake_usd)
    : node('p', 'No stored pregame offers for these filters.'));
  coverageContent.dataset.scope = scope;
}

async function refreshCoverage() {
  coverageRead?.abort();
  const controller = new AbortController();
  coverageRead = controller;
  const query = {};
  for (const name of ['sport', 'family', 'venue']) if (field(name).value) query[name] = field(name).value;
  const scope = JSON.stringify(query);
  const prior = lastCoverage?.scope === scope ? lastCoverage : null;
  if (!prior) {
    coverageContent.replaceChildren();
    delete coverageContent.dataset.scope;
  } else if (coverageContent.dataset.scope !== scope) renderCoverage(prior.packet, scope);
  coverageStatus.textContent = prior ? `Refreshing coverage… ${prior.asOf}` : 'Reading stored coverage…';
  coverageRefresh.disabled = true;
  try {
    const packet = await get('/api/research/dashboard-coverage', query, AbortSignal.any([controller.signal, AbortSignal.timeout(12000)]));
    if (coverageRead !== controller || !coverage.open) return;
    renderCoverage(packet, scope);
    const asOf = Number.isFinite(Date.parse(packet.read_at)) ? `Last successful read ${dateTime(packet.read_at)}.`
      : 'Last successful read time unavailable.';
    lastCoverage = {scope, asOf, packet};
    coverageStatus.textContent = asOf;
  } catch (error) {
    if (coverageRead !== controller || !coverage.open) return;
    const failure = error.name === 'TimeoutError' ? 'Coverage request timed out.' : 'Coverage could not be read.';
    coverageStatus.textContent = `${failure} ${prior ? `Showing saved coverage. ${prior.asOf} ` : ''}Refresh coverage to retry.`;
  } finally {
    if (coverageRead === controller) {
      coverageRead = undefined;
      coverageRefresh.disabled = false;
    }
  }
}

async function refresh(resetOrder = false) {
  cancelUpdateBatch();
  read?.abort();
  const controller = new AbortController();
  read = controller;
  const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(12000)]);
  reload.disabled = retry.disabled = true;
  previous.disabled = next.disabled = true;
  const broad = savedView();
  const params = {limit: pageSize(), offset};
  for (const name of filterNames) if (field(name).value) params[name] = field(name).value;
  if (gameSearch) params.search = gameSearch;
  if (ageSort) params.sort = ageSort;
  if (rankedView()) for (const name of thresholdNames) {
    if (requestedThresholds[name] !== liveDefaults[name]) params[name] = requestedThresholds[name];
  }
  const matchingSnapshot = snapshot && snapshotKey === JSON.stringify(params);
  if (!snapshot && (!boardReadFailed || resetOrder)) {
    status.textContent = broad ? 'Reading latest saved snapshot…' : 'Reading ranked live offers…';
  }
  try {
    let requestStarted = performance.now();
    let packet = await get('/api/research/dashboard', params, signal);
    if (read !== controller || closed) return;
    if (offset && offset >= packet.total) {
      offset = 0;
      params.offset = offset;
      resetOrder = true;
      writeLocation(true);
      requestStarted = performance.now();
      packet = await get('/api/research/dashboard', params, signal);
    }
    if (read !== controller || closed) return;
    if (resetOrder) displayedOrder = [];
    boardReadFailed = false;
    recovery.hidden = true;
    snapshot = packet;
    snapshotKey = JSON.stringify(params);
    if (!dashboardClock.observe(packet.read_at, requestStarted)) render(packet);
  } catch (error) {
    if (read !== controller || closed) return;
    boardReadFailed = true;
    refreshAfterRead = false;
    const preserve = broad && matchingSnapshot && snapshotKey === JSON.stringify(params);
    if (!preserve) {
      snapshot = snapshotKey = undefined;
      rememberRemoved([]);
      rows.replaceChildren();
      renderVenueBooks();
      feeNote.hidden = savedAsOf.hidden = true;
      byId('dashboard-table').hidden = true;
      byId('dashboard-pages').hidden = true;
    }
    openSnapshot.hidden = !rankedView();
    const failure = broad ? (error.name === 'TimeoutError' ? 'Saved snapshot request timed out.' : 'Saved snapshot could not be read.')
      : 'Live offers could not be read. Reload Dashboard to try again.';
    status.textContent = failure + (preserve ? ' Showing the last successful read.' : '');
    recovery.hidden = !broad;
  } finally {
    if (read === controller && !closed) {
      read = undefined;
      reload.disabled = retry.disabled = false;
      previous.disabled = !snapshot || offset === 0;
      next.disabled = !snapshot || offset + pageSize() >= snapshot.total;
      if (refreshAfterRead && !document.hidden) {
        refreshAfterRead = false;
        refresh();
      } else schedule();
    }
  }
}

reload.onclick = () => refresh(true);
retry.onclick = () => refresh(true);
openSnapshot.onclick = () => {
  field('view').value = 'all';
  changeSelection();
  field('view').focus({preventScroll: true});
};
narrow.onclick = () => {
  field('view').value = 'fresh';
  changeSelection();
  field('view').focus({preventScroll: true});
};
previous.onclick = () => { visibleLiveQuotes.clear(); offset = Math.max(0, offset - pageSize()); writeLocation(); refresh(true); };
next.onclick = () => { visibleLiveQuotes.clear(); offset += pageSize(); writeLocation(); refresh(true); };
function refreshSelection() {
  boardReadFailed = false;
  recovery.hidden = true;
  snapshot = snapshotKey = undefined;
  visibleLiveQuotes.clear();
  displayedOrder = [];
  rows.replaceChildren();
  renderVenueBooks();
  feeNote.hidden = true;
  savedAsOf.hidden = true;
  openSnapshot.hidden = true;
  byId('dashboard-table').hidden = byId('dashboard-pages').hidden = true;
  updateHeading();
  watchUpdates();
  refresh();
  if (coverage.open) refreshCoverage();
}
function changeSelection() {
  offset = 0;
  writeLocation();
  refreshSelection();
}
coverage.addEventListener('toggle', () => {
  if (coverage.open) refreshCoverage();
  else { coverageRead?.abort(); coverageRead = undefined; coverageRefresh.disabled = false; }
});
coverageRefresh.onclick = refreshCoverage;
filters.addEventListener('submit', event => {
  event.preventDefault();
  if (event.submitter === byId('dashboard-apply-thresholds')) {
    const next = validatedThresholds(Object.fromEntries(thresholdNames.map(name => [name, field(name).value])));
    if (!next) {
      const longest = field('odds_max');
      longest.setCustomValidity('Enter American odds between −100,000 and +100,000 with magnitude at least 100. Longest odds must be at least the shortest.');
      longest.reportValidity();
      longest.setCustomValidity('');
      return;
    }
    requestedThresholds = next;
    writeThresholdInputs();
  } else gameSearch = field('search').value.trim();
  changeSelection();
});
filters.addEventListener('change', event => {
  if (event.target === field('sort')) ageSort = field('sort').value;
  if (event.target !== field('search') && !thresholdNames.includes(event.target.name)) changeSelection();
});
sortAge.onclick = () => {
  ageSort = ageSort === 'newest' ? 'oldest' : 'newest';
  visibleLiveQuotes.clear();
  offset = 0;
  writeLocation();
  updateHeading();
  refresh(true);
};
clear.onclick = () => {
  for (const name of filterNames) field(name).value = '';
  gameSearch = ageSort = field('search').value = '';
  requestedThresholds = {...liveDefaults};
  writeThresholdInputs();
  changeSelection();
  field('sport').focus({preventScroll: true});
};
window.addEventListener('popstate', () => { readLocation(); refreshSelection(); });
const ageTimer = setInterval(() => updateRelativeAges(rows, dashboardClock.now()), 1000);
dashboardClock.addEventListener('change', () => {
  if (snapshot) render(snapshot);
  schedule();
});
document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    stopUpdates();
    clearTimeout(refreshTimer);
    clearTimeout(venueExpiryTimer);
  }
  else if (!closed) {
    if (snapshot) render(snapshot);
    watchUpdates();
    refresh();
  }
});
window.addEventListener('pagehide', event => {
  stopUpdates();
  if (event.persisted) return;
  closed = true;
  read?.abort();
  evidenceRead?.abort();
  coverageRead?.abort();
  clearTimeout(refreshTimer);
  clearTimeout(venueExpiryTimer);
  clearInterval(ageTimer);
});
window.addEventListener('pageshow', event => {
  if (event.persisted) {
    if (snapshot) render(snapshot);
    watchUpdates();
    refresh();
  }
});
readLocation();
if (location.hash === '#diagnostics') byId('diagnostics').open = true;
watchUpdates();
refresh();
