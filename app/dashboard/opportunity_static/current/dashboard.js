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
const defaultPageSize = '50';
const initialUpdatesDelay = 2000;
const maxUpdatesDelay = 15000;
const updateBatchDelay = 200;
const field = name => filters.elements.namedItem(name);
const pageSize = () => Number(field('rows').value);
let offset = 0;
let gameSearch = '';
let ageSort = '';
let snapshot;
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
  updateHeading();
  rememberDashboardScan(query);
}

function updateHeading() {
  const labels = {all: 'All venue offers', fresh: 'Fresh venue prices', unavailable: 'Offers with EV unavailable'};
  byId('dashboard-opportunities').textContent = labels[field('view').value] || 'Current +EV opportunities';
  field('sort').value = ageSort;
  clear.hidden = !gameSearch && !ageSort && !filterNames.some(name => field(name).value);
  gameHistory.hidden = !gameSearch;
  if (gameSearch) {
    const historyFilters = new URLSearchParams({search: gameSearch});
    for (const name of ['sport', 'family']) if (field(name).value) historyFilters.set(name, field(name).value);
    gameHistory.href = '/data?' + historyFilters;
  }
}

function writeLocation(replace = false) {
  const url = new URL(location.href);
  for (const [name, value] of [...filterNames.map(name => [name, field(name).value]),
    ['rows', field('rows').value === defaultPageSize ? '' : field('rows').value], ['offset', offset],
    ['search', gameSearch], ['sort', ageSort]]) {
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
const current = row => Date.parse(row.eligible_until) > dashboardClock.now();
const ev = row => percent(row.calculation.net_ev_percent) || row.display.net_ev || 'EV unavailable';
const cash = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD'});

function visibleQuote(row) {
  if (!row.native_source) return current(row) ? row : null;
  const view = field('view').value;
  const fresh = current(row);
  if (!fresh && view !== 'all') return null;
  const refExpired = Date.parse(row.liquidity?.reference_valid_until) <= dashboardClock.now();
  if (fresh && !refExpired) return row;
  if (!view) return null;
  const liquidity = fresh ? {...row.liquidity, modeled_net_ev: null, reason: 'reference_stale'}
    : unknownLiquidity(row.liquidity, row.book_status === 'unobserved' ? row.liquidity?.reason : 'stale_book');
  const posted = fresh ? row.posted : {...row.posted, value: null, native_price_probability: null};
  const display = {posted_odds: fresh ? row.display.posted_odds : null, fair_odds: null, net_ev: null};
  return {...row, posted, display, liquidity,
    calculation: {...row.calculation, status: 'unavailable', net_ev_ratio: null, net_ev_percent: null}};
}

function expiryStatus(row) {
  const now = dashboardClock.now();
  if (Date.parse(row.eligible_until) <= now) return 'Quote expired';
  if (row.native_source && Date.parse(row.liquidity?.reference_valid_until) <= now) return 'Fair reference expired';
  return null;
}

function updateInspectorStatus() {
  if (!selectedQuote) return;
  const lastStatus = expiryStatus(selectedQuote.row) || selectedQuote.lastStatus || recentQuotes.get(exactKey(selectedQuote.row))?.lastStatus;
  inspectorStatus.hidden = !lastStatus;
  const text = lastStatus ? `${lastStatus}. Saved evidence for this exact quote.` : '';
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
  const liquidity = row.liquidity;
  if (liquidity?.valid_until && Date.parse(liquidity.valid_until) <= dashboardClock.now()) {
    return unknownLiquidity(liquidity, 'stale_book');
  }
  return liquidity;
}

function bookCue(row) {
  const liquidity = availableLiquidity(row);
  const cue = node('span', '—', 'dashboard-book-cue');
  if (!liquidity) return cue;
  if (row.book_status === 'stale' || (row.book_status !== 'unobserved' && liquidity.reason === 'stale_book')) {
    cue.textContent = 'Book expired';
    return cue;
  }
  const size = liquidity.size_status || liquidity.status;
  const supported = number(liquidity.modeled_stake_usd);
  if (row.book_status === 'fresh') cue.dataset.bookState = 'fresh';
  if (['empty', 'confirmed_empty'].includes(size)) cue.textContent = 'No displayed size';
  else if (supported > 0 && liquidity.reason !== 'fee_mode_changed' && ['full_size', 'partial_size'].includes(size)) {
    cue.textContent = `${cash.format(supported)} supported`;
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
    const label = quote.native_source ? price : `${price} · ${ev(quote)} quote EV`;
    item.append(evidenceButton(quote, bookName(quote.venue)), node('span', label),
      node('small', `Fair ${quote.display.fair_odds || 'odds unavailable'} · `));
    item.lastChild.append(quoteAge(quote));
    if (quote.liquidity) item.append(bookCue(quote));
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
  cell(tr, 'Best venue', node('strong', bookName(row.venue)), otherVenues(row, expanded));
  cell(tr, 'Posted odds', venuePrice(row));
  cell(tr, 'Fair odds', row.display.fair_odds || 'Unavailable');
  const value = ev(row);
  const quoted = node('span', value, 'dashboard-quoted-ev');
  quoted.dataset.sign = value === 'EV unavailable' ? 'unavailable' : row.calculation.status;
  cell(tr, 'EV', quoted);
  cell(tr, 'Liquidity', bookCue(row));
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
    [usable ? 'Current venue price' : 'Saved venue price', offered],
    ...(usable && preview?.revision && preview.revision !== row.revision ? [['Saved venue price', venuePrice(original)]] : []),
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
    content.replaceChildren(...[node('p', `${row.game} · ${dateTime(row.kickoff)}`), summary,
      archived ? lastAmountEvaluation(row) : null, size, opposingLegs(row, {signal, clock: dashboardClock}),
      actions, sources, exact].filter(Boolean));
    return;
  }
  const offer = evidence.selected_offer;
  const stored = offer?.calculation_payload;
  if (!stored || !['positive', 'negative', 'zero'].includes(offer.calculation?.status)) {
    throw Error('Exact calculation evidence unavailable.');
  }
  const quote = node('section');
  quote.append(node('h3', 'Exact quote'), facts([
    [archived ? 'Saved posted odds' : 'Posted odds', row.display.posted_odds],
    ['Original source value', exactPrice(row)],
    ['Fair odds', row.display.fair_odds],
    [archived ? 'Saved net EV' : 'Net EV', row.display.net_ev == null ? null : `${row.display.net_ev} · ${quoteFeeAssumption(stored)}`],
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

function rowButton(key) {
  return [...rows.querySelectorAll('button[data-focus-key]')].find(button => button.dataset.focusKey === key);
}

inspector.addEventListener('close', () => {
  evidenceRead?.abort();
  evidenceRead = undefined;
  const row = selectedQuote?.row;
  const saved = row && recentButton(exactKey(row));
  const live = row && !selectedQuote.lastStatus && rowButton(focusKey(row));
  (live || (saved && (recent.open ? saved : recent.querySelector('summary'))) || reload).focus({preventScroll: true});
  selectedQuote = undefined;
});

function dashboardState(packet, hasRows, expiring) {
  const state = packet.availability || {};
  if (packet.source_authority === 'official_venue_apis' && field('view').value) {
    if (hasRows) return '';
    return field('view').value === 'unavailable' ? 'No fresh venue prices with EV unavailable match these filters.'
      : field('view').value === 'fresh' ? 'No fresh venue prices match these filters.'
      : 'No stored venue offers match these filters.';
  }
  if (expiring) return hasRows ? 'Expired quotes are excluded.' : 'No current +EV opportunities. Earlier quotes have expired.';
  if (hasRows) {
    if (state.pull_incomplete) return 'Some odds pulls are incomplete.';
    if (state.expired_positive) return 'Stale or withdrawn quotes are excluded.';
    if (state.inputs_unavailable) return 'Some bets are missing prices or reference odds.';
    return '';
  }
  if (state.expired_positive) return 'No current +EV opportunities. Earlier estimates have stale or withdrawn inputs.';
  if (state.pull_incomplete) return 'No current +EV opportunities. Some odds pulls are incomplete.';
  if (state.inputs_unavailable) return 'Some calculations are unavailable. Stored prices or references did not pass the current evidence checks.';
  if (filterNames.some(name => field(name).value)) return 'No opportunities match these filters.';
  if (!state.price_available) return 'No current quotes are available in the collection window.';
  return 'No current +EV opportunities in the evaluated prices.';
}

function reconcileRows(groups) {
  const byBet = new Map(groups.map(row => [betKey(row), row]));
  const order = [...byBet.keys()];
  const prior = new Set(displayedOrder);
  displayedOrder = displayedOrder.filter(key => byBet.has(key));
  displayedOrder.push(...order.filter(key => !prior.has(key)));
  const ordered = displayedOrder.every((key, i) => key === order[i]);
  const evOrder = ordered && !ageSort ? 'descending' : 'none';
  const ageOrder = ordered && ageSort ? (ageSort === 'newest' ? 'ascending' : 'descending') : 'none';
  if (evHeading.getAttribute('aria-sort') !== evOrder) evHeading.setAttribute('aria-sort', evOrder);
  if (ageHeading.getAttribute('aria-sort') !== ageOrder) ageHeading.setAttribute('aria-sort', ageOrder);

  const existing = new Map([...rows.children].map(row => [row.dataset.bet, row]));
  for (const [key, element] of existing) if (!byBet.has(key)) element.remove();
  let nextRow = rows.firstElementChild;
  const now = dashboardClock.now();
  for (const key of displayedOrder) {
    const row = byBet.get(key);
    const expiredBooks = [row, ...row.other_quotes].map(quote => Date.parse(quote.liquidity?.valid_until) <= now);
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
  const currentRows = packet.rows.flatMap(group => {
    const quotes = [group, ...(group.other_quotes || [])].map(visibleQuote).filter(Boolean);
    if (!quotes.length) return [];
    const [first, ...other_quotes] = quotes.sort((a, b) => Number(current(b)) - Number(current(a)));
    return [{...first, other_quotes}];
  });
  const focused = document.activeElement;
  const focusedBet = focused?.closest('[data-bet]')?.dataset.bet;
  if (packet.offset === offset) rememberRemoved(packet.rows.flatMap(row => [row, ...(row.other_quotes || [])]));
  reconcileRows(currentRows);
  byId('dashboard-table').hidden = currentRows.length === 0;
  feeNote.hidden = !currentRows.some(row => row.calculation.net_ev_percent != null && row.liquidity?.fee_mode?.enabled === false);
  if (focusedBet && document.activeElement !== focused) {
    const refreshed = [...rows.children].find(row => row.dataset.bet === focusedBet);
    const control = focused.dataset.focusKey ? rowButton(focused.dataset.focusKey) : refreshed?.querySelector('summary');
    const saved = recentButton(focused.dataset.exactQuote);
    (control || refreshed?.querySelector('button') || (saved && (recent.open ? saved : recent.querySelector('summary'))) || reload).focus({preventScroll: true});
  }
  const expiring = currentRows.length !== packet.rows.length;
  const message = dashboardState(packet, currentRows.length, expiring);
  if (status.textContent !== message) status.textContent = message;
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
    .flatMap(row => [row.eligible_until, row.liquidity?.valid_until, row.liquidity?.reference_valid_until])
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
  const broad = field('view').value === 'all';
  if (!snapshot && (!boardReadFailed || resetOrder)) {
    status.textContent = broad ? 'Reading stored venue offers…' : 'Reading stored calculations…';
  }
  try {
    const params = {limit: pageSize(), offset};
    for (const name of filterNames) if (field(name).value) params[name] = field(name).value;
    if (gameSearch) params.search = gameSearch;
    if (ageSort) params.sort = ageSort;
    let requestStarted = performance.now();
    let packet = await get('/api/research/dashboard', params, signal);
    if (read !== controller || closed) return;
    if (offset && offset >= packet.total) {
      offset = 0;
      resetOrder = true;
      writeLocation(true);
      requestStarted = performance.now();
      packet = await get('/api/research/dashboard', {...params, offset}, signal);
    }
    if (read !== controller || closed) return;
    if (resetOrder) displayedOrder = [];
    boardReadFailed = false;
    recovery.hidden = true;
    snapshot = packet;
    if (!dashboardClock.observe(packet.read_at, requestStarted)) render(packet);
  } catch (error) {
    if (read !== controller || closed) return;
    boardReadFailed = true;
    refreshAfterRead = false;
    snapshot = undefined;
    rememberRemoved([]);
    rows.replaceChildren();
    renderVenueBooks();
    feeNote.hidden = true;
    byId('dashboard-table').hidden = true;
    byId('dashboard-pages').hidden = true;
    const failure = error.name === 'TimeoutError' ? 'Saved prices request timed out.' : broad
      ? 'Saved venue offers could not be read.' : 'Current opportunities are unavailable.';
    status.textContent = broad ? failure : `${failure} Reload saved prices to try again.`;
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
  snapshot = undefined;
  visibleLiveQuotes.clear();
  displayedOrder = [];
  rows.replaceChildren();
  renderVenueBooks();
  feeNote.hidden = true;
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
  gameSearch = field('search').value.trim();
  if (gameSearch && !field('view').value) field('view').value = 'all';
  changeSelection();
});
filters.addEventListener('change', event => {
  if (event.target === field('sort')) ageSort = field('sort').value;
  if (event.target !== field('search')) changeSelection();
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
