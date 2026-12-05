import {ageNode, updateRelativeAges} from './board-elements.js';
import {betKey, compareReadTimes, mergeCommittedOffers, venueOfferKey} from './dashboard-committed.js';
import {adoptFollow, followPreview, followVenueZero, previewDeadline} from './dashboard-follow.js';
import {opposingLegs} from './dashboard-pairs.js';
import {calculationReason, lastKnownSportsbookEV} from './dashboard-price-evidence.js';
import {targetProfitSummary} from './dashboard-win-target.js';
import {clock} from './desk-preferences.js';
import {adjustViewport, captureQuotePosition, rememberQuotePosition, showPhoneResults, takeQuotePosition,
  visibleDashboardRow, visibleRowPosition} from './dashboard-position.js';
import {payoutExample, quoteFeeAssumption} from './pregame-evidence.js';
import {explanation} from './pregame-explanation.js';
import {bookName} from './pregame-labels.js';
import {coverageRows, dashboardAmountDetails, depthFeeAssumption, evidenceClock, liquidityDetails, modeledSizeSummary} from './pregame-liquidity.js';
import {nativeVenuePrice} from './pregame-prices.js';
import {amountResearch, lastAmountEvaluation} from './research-tools.js';
import {dateTime, number, percent, priceWithAmerican, readable, selection} from './workspace-format.js';
import {rememberDashboardScan} from './workspace-nav.js';

const byId = id => document.getElementById(id);
const rows = byId('dashboard-rows');
const status = byId('dashboard-status');
const loadingBoard = byId('dashboard-loading');
const reload = byId('dashboard-reload');
const recovery = byId('dashboard-recovery');
const retry = byId('dashboard-retry');
const narrow = byId('dashboard-narrow');
const previous = byId('dashboard-previous');
const next = byId('dashboard-next');
const filters = byId('dashboard-filters');
const applied = byId('dashboard-applied');
const rankedCount = byId('dashboard-ranked-count');
const liveFilterControls = byId('dashboard-live-filters');
const savedAsOf = byId('dashboard-saved-as-of');
const snapshotLabel = savedAsOf.querySelector('span');
const snapshotTime = savedAsOf.querySelector('time');
const openSnapshot = byId('dashboard-open-snapshot');
const gameHistory = byId('dashboard-game-history');
const clear = byId('dashboard-clear');
const inspector = byId('dashboard-inspector');
const inspectorFollow = byId('dashboard-inspector-follow');
const inspectorStatus = byId('dashboard-inspector-status');
const inspectorVenues = byId('dashboard-inspector-venues');
const inspectorVenueList = inspectorVenues.querySelector('ul');
const inspectorMeta = byId('dashboard-inspector-meta');
const inspectorOdds = byId('dashboard-odds-comparison');
const inspectorBack = byId('dashboard-back');
const content = byId('dashboard-inspector-content');
const inspectorDetails = byId('dashboard-inspector-details');
const inspectorEvidence = byId('dashboard-inspector-evidence');
const recent = byId('dashboard-recent-evidence');
const recentList = byId('dashboard-recent-quotes');
const coverage = byId('dashboard-liquidity-coverage');
const support = byId('dashboard-support');
const boardCoverage = byId('dashboard-board-coverage');
const referenceEstimate = byId('dashboard-reference-estimate');
const coverageStatus = byId('dashboard-liquidity-status');
const coverageContent = byId('dashboard-liquidity-content');
const coverageRefresh = byId('dashboard-liquidity-refresh');
const evHeading = byId('dashboard-ev-heading');
const ageHeading = byId('dashboard-age-heading');
const sortAge = byId('dashboard-sort-age');
const table = byId('dashboard-table');
const pages = byId('dashboard-pages');
const feeNote = byId('dashboard-fee-note');
const venueBooks = byId('dashboard-venue-books');
const venueList = byId('dashboard-venue-list');
const scheduleOnly = byId('dashboard-schedule-only');
const scheduleGames = byId('dashboard-schedule-games');
const arrivalsPanel = byId('dashboard-new-offers');
const arrivalsList = byId('dashboard-new-list');
const followPanel = byId('dashboard-followed');
const followOriginal = byId('dashboard-followed-original');
const followCurrent = byId('dashboard-followed-current');
const followExport = byId('dashboard-followed-export');
const unfollow = byId('dashboard-unfollow');
const renderedQuotes = new WeakMap();
const activationOffers = new WeakMap();
const recentQuotes = new Map();
const recentQuoteLimit = 12;
const filterNames = ['sport', 'family', 'venue', 'view'];
const liveDefaults = Object.freeze({min_depth_usd: '25', odds_min: '-300', odds_max: '300'});
const thresholdNames = Object.keys(liveDefaults);
const defaultPageSize = '50';
const initialUpdatesDelay = 2000;
const maxUpdatesDelay = 15000;
const snapshotWaitingDelay = 15000;
const estimateLabel = 'Estimate';
const updateBatchDelay = 200;
const focusedBatchDelay = 50;
const field = name => filters.elements.namedItem(name);
const pageSize = () => Number(field('rows').value);
const savedView = () => field('view').value === 'all';
const upcomingView = () => !field('view').value;
const rankedView = () => upcomingView() || field('view').value === 'ranked';
const dashboardWindowKey = 'predict-dashboard-window-v1';
let restoreWindow;
try { restoreWindow = JSON.parse(sessionStorage.getItem(dashboardWindowKey)); } catch {}
let offset = 0;
let gameSearch = '';
let ageSort = '';
let requestedThresholds = {...liveDefaults};
let snapshot;
let snapshotKey;
let snapshotWaiting = false;
let snapshotPins = new Set();
let visibleQuotes = new Map();
let displayedRows = [];
let boardReadFailed = false;
let activation;
let activationRelease;
let positiveOffers;
let arrivals = new Map();
let arrivalsPacket;
let followed;
let read;
let focusedRead;
let focusedReadAt;
let focusedReadSport;
let focusedAgain = false;
let focusedRetry;
let scopedRetry;
const pendingSports = new Set();
const failedSports = new Map();
const splitScopes = new Map();
let fullReconciliation;
let connectionEpoch = 0;
let refreshTimer;
let displayTimer;
let venuePresentation;
let confirmedVenueBooks;
let updates;
let updatesRetryTimer;
let updateBatchTimer;
let updatesDelay = initialUpdatesDelay;
let refreshAfterRead = false;
let closed = false;
let selectedQuote;
let returnQuotePosition;
let showFilteredResults = false;
let evidenceRead;
let coverageRead;
let lastCoverage;
let serverOffset;
let earliestServerOffset = -Infinity;
let latestRead = -Infinity;
let latestDisplayTime = -Infinity;
const dashboardClock = Object.assign(new EventTarget(), {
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
  if (upcomingView()) active.push('Next 24h');
  if (rankedView()) {
    const amount = number(effective.min_depth_usd) ?? Number(liveDefaults.min_depth_usd);
    const american = value => Number(value) > 0 ? '+' + value : String(value).replace('-', '−');
    const size = cash.format(amount).replace(/\.00$/, '');
    active.push(`${size}+ at ask to rank`,
      `${american(effective.odds_min ?? liveDefaults.odds_min)} to ${american(effective.odds_max ?? liveDefaults.odds_max)}`);
    if (ageSort) active.push(ageSort === 'oldest' ? 'Oldest quote first' : 'Newest quote first');
  } else if (savedView()) {
    active.push('Main and alternate lines', 'Saved prices and EV');
    if (ageSort) active.push(ageSort === 'oldest' ? 'Oldest quote first' : 'Newest quote first');
  }
  applied.textContent = active.join(' · ');
  applied.hidden = !active.length;
}

function updateHeading() {
  const labels = {ranked: 'Ranked EV', all: 'Latest saved snapshot', fresh: 'Fresh venue prices', unavailable: 'Offers with EV unavailable'};
  byId('dashboard-opportunities').textContent = labels[field('view').value] || 'Upcoming markets';
  const saved = savedView();
  byId('dashboard-venue-heading').textContent = saved || upcomingView() ? 'Venue' : 'Best venue';
  byId('dashboard-posted-heading').textContent = saved ? 'Saved odds' : 'Ask';
  byId('dashboard-fair-heading').textContent = saved ? 'Saved fair odds' : 'Fair odds';
  evHeading.textContent = saved ? 'Saved EV' : 'Net EV';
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
  if (row.native_source) return nativeVenuePrice(row);
  return priceWithAmerican(row.posted?.value, row.posted?.units || 'units unknown', row.display?.posted_odds);
}

function postedPriceNode(row) {
  const formatted = venuePrice(row);
  const parts = /^(.*) (\([+−-]\d+\))$/.exec(formatted);
  const price = node('span', parts?.[1] ?? formatted, 'dashboard-posted-price');
  if (parts) price.append(node('small', ' ' + parts[2], 'dashboard-american-equivalent'));
  return price;
}

function referencePrice(reference) {
  const price = reference?.prices?.find(item => item.side === reference.selected_outcome &&
    (!item.venue || item.venue === reference.book));
  return price?.price_american == null ? null :
    priceWithAmerican(price.price_american, 'american_odds');
}

function showOddsComparison(row, {reference, fair = row.display?.fair_odds, saved = false, fairSaved = saved} = {}) {
  const label = saved ? 'Saved ask' : 'Venue ask';
  const comparison = [
    [label, postedPriceNode(row)],
    [reference?.book ? bookName(reference.book) + (fairSaved ? ' saved odds' : ' odds') : 'Sportsbook odds',
      referencePrice(reference) || 'Unavailable'],
    [fairSaved ? 'Saved fair odds' : 'Fair odds', reference?.fair_odds || fair || 'Unavailable'],
  ];
  inspectorOdds.replaceChildren(...comparison.map(([label, value]) => {
    const item = node('div'), detail = node('dd');
    detail.append(value);
    item.append(node('dt', label), detail);
    return item;
  }));
}

function bet(row) {
  return selection(row);
}

const quoteKey = row => `${row.pull_id}:${row.id}`;
const focusKey = row => row.native_source ? JSON.stringify([betKey(row), row.venue, row.id]) : quoteKey(row);
const exactKey = row => JSON.stringify([row.market_id, row.pull_id, row.id, row.revision]);
const instrumentKey = row => JSON.stringify([row.market_id, row.venue, row.id]);
const marketDeadline = row => row.eligible_until_reason === 'market_lifecycle'
  ? Date.parse(row.eligible_until) : Date.parse(row.kickoff);
const current = row => marketDeadline(row) > dashboardClock.now() &&
  !['withdrawn', 'unobserved'].includes(row.book_status);
const ev = row => percent(row.calculation.net_ev_percent) || row.display.net_ev || 'EV unavailable';
const cash = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD'});

function retainedCalculation(row, prior) {
  const valuation = row.calculation;
  const net = number(valuation.net_ev_percent) ?? number(row.display.net_ev?.replace('%', ''));
  const own = ['positive', 'negative', 'zero'].includes(valuation.status) && net !== null ? {
    id: row.id, market_id: row.market_id, pull_id: row.pull_id, venue: row.venue, revision: row.revision,
    net_ev_percent: net, calculated_at: valuation.as_of || row.times?.calculated_at,
    posted_odds: row.display.posted_odds, basis_usd: valuation.basis_usd,
  } : null;
  let latest;
  let latestTime = -Infinity;
  for (const value of [own, row.last_calculation, prior?.last_calculation]) {
    if (!value || value.id !== row.id || value.market_id !== row.market_id || value.venue !== row.venue ||
        !value.pull_id || !value.revision || number(value.net_ev_percent) === null) continue;
    const calculated = Date.parse(value.calculated_at);
    if (!latest || calculated > latestTime) {
      latest = value;
      latestTime = Number.isFinite(calculated) ? calculated : -Infinity;
    }
  }
  return latest ? {...row, last_calculation: latest} : row;
}

function rankedQuote(row, now) {
  if (row.last_seen) return Date.parse(row.last_seen.expires_at) > now ? row : null;
  return marketDeadline(row) > now ? row : null;
}

function readableUpcoming(row, now, prior) {
  const fresh = row.book_status === 'fresh' && current(row);
  const interrupted = row.book_status === 'needs_recheck';
  const saved = row.saved_price || prior?.saved_price || (prior?.display.posted_odds ? {
    posted: prior.posted, odds: prior.display.posted_odds,
    as_of: prior.saved_price_at || prior.times?.source_at || prior.times?.received_at,
  } : null);
  const savedReference = row.saved_reference || prior?.saved_reference;
  const currentFair = (!row.fair_is_saved && row.display.fair_odds) ||
    (row.saved_reference?.valid_until && row.saved_reference.odds);
  const historicalFair = !currentFair && Boolean(savedReference?.odds);
  const referenceIssue = currentFair ? null : calculationReason(row.calculation?.reason || row.eligibility_reason) ||
    'No exact sportsbook reference';
  return {...row, upcoming_unranked: true, saved_price: saved, saved_reference: savedReference,
    price_is_saved: !fresh && Boolean(saved), saved_price_at: !fresh ? saved?.as_of : row.saved_price_at,
    fair_is_saved: historicalFair, referenceIssue,
    posted: fresh || interrupted ? row.posted : saved?.posted || {},
    display: {...row.display, posted_odds: fresh || interrupted ? row.display.posted_odds : saved?.odds,
      fair_odds: currentFair || savedReference?.odds, net_ev: null},
    calculation: {...row.calculation, status: 'unavailable', net_ev_ratio: null, net_ev_percent: null},
    dashboard_depth: undefined};
}

function visibleQuote(row, now) {
  if (savedView()) {
    const saved = row.saved_quote || row;
    return {...row, savedSnapshot: true,
      posted: saved.posted || {}, display: saved.display || {}, calculation: saved.calculation || {},
      times: saved.times, savedLiquidity: saved.liquidity};
  }
  row = retainedCalculation(row);
  if (upcomingView() && row.upcoming) {
    if (!(Date.parse(row.kickoff) > now)) return null;
    if (!row.upcoming_unranked && marketDeadline(row) > now) return row;
    return readableUpcoming(row, now, row);
  }
  if (rankedView()) return rankedQuote(row, now);
  return current(row) ? row : null;
}

function quoteStatus(row) {
  if (row.eligibility_reason) return eligibilityLabel(row.eligibility_reason);
  if (row.last_seen) return ({closed: 'Market closed', withdrawn: 'Quote withdrawn',
    replaced: 'Quote replaced', interrupted: 'Size needs recheck'})[row.last_seen.reason]
    || readable(row.last_seen.reason);
  if (row.book_status === 'withdrawn') return 'Quote withdrawn';
  if (marketDeadline(row) <= dashboardClock.now()) return 'Market closed';
  if (row.book_status === 'needs_recheck') return 'Size needs recheck';
  return null;
}

function delayedSnapshot(packet = snapshot, now = dashboardClock.now()) {
  const previousExecutionRules = packet?.snapshot_built_at && packet.schema === 'predict-dashboard-1';
  return previousExecutionRules || packet?.snapshot_state === 'delayed' || Date.parse(packet?.snapshot_valid_until) <= now;
}

function verificationRank(row, now) {
  if (row.last_seen || row.upcoming_unranked) return 2;
  return needsRecheck(row, now) ? 1 : 0;
}

function savedBoard() {
  return boardReadFailed || delayedSnapshot();
}

function scopeNeedsRecheck(row) {
  return !row.savedSnapshot && !row.last_seen && row.book_status !== 'withdrawn' && failedSports.has(row.league);
}

function savedLiveRow(row) {
  return !row.savedSnapshot && (savedBoard() || scopeNeedsRecheck(row));
}

function needsRecheck(row, now) {
  return scopeNeedsRecheck(row) || executionExpired(row, now);
}

function executionExpired(row, now = dashboardClock.now()) {
  return !row.savedSnapshot && (!row.book_status || row.book_status === 'fresh') &&
    Date.parse(row.execution_valid_until) <= now;
}

function eligibilityLabel(reason) {
  return ({native_game_started: 'Market closed', native_schedule_changed: 'Schedule changed',
    native_market_withdrawn: 'Quote withdrawn', native_market_halted: 'Market halted or closed',
    native_book_gap: 'Size needs recheck', native_book_confirmation_expired: 'Quote needs recheck',
    confirmed_empty: 'No displayed size',
    reference_withdrawn: 'Fair reference withdrawn',
    reference_revision_changed: 'Fair reference updated', below_minimum_size: 'Below minimum size',
    odds_outside_range: 'Outside odds range', book_unobserved: 'No current book',
    native_identity_changed: 'Instrument changed', fee_mode_changed: 'Fee settings changed',
    valuation_unavailable: 'EV unavailable', current_offer_unavailable: 'Current offer unavailable'})[reason] || calculationReason(reason);
}

function updateInspectorStatus() {
  if (!selectedQuote) return;
  const {row} = selectedQuote;
  const displayed = visibleQuotes.get(venueOfferKey(row));
  const currentRevision = displayed && exactKey(displayed) === exactKey(row) ? displayed : row;
  if (selectedQuote.follow) {
    const lastStatus = selectedQuote.lastStatus || quoteStatus(currentRevision);
    inspectorStatus.hidden = !lastStatus;
    const text = lastStatus ? `Originally opened quote · ${lastStatus}.` : '';
    if (inspectorStatus.textContent !== text) inspectorStatus.textContent = text;
    return;
  }
  if (currentRevision.last_seen) {
    selectedQuote.lastStatus ||= quoteStatus(currentRevision);
    selectedQuote.archived = true;
  }
  if (rankedView() && marketDeadline(row) <= dashboardClock.now()) selectedQuote.archived = true;
  const lastStatus = selectedQuote.lastStatus || recentQuotes.get(exactKey(row))?.lastStatus || quoteStatus(currentRevision);
  inspectorStatus.hidden = !lastStatus && !row.savedSnapshot;
  const text = lastStatus ? `${lastStatus}. Saved evidence for this exact quote.` : row.savedSnapshot ? 'Price and calculation from the saved snapshot.' : '';
  if (inspectorStatus.textContent !== text) inspectorStatus.textContent = text;
  if (inspector.open && selectedQuote.archived && selectedQuote.evidence && !selectedQuote.renderedArchived) {
    drawSelectedEvidence(selectedQuote);
  }
}

function compareSelectedVenues() {
  if (!selectedQuote) return;
  if (activation && inspectorVenueList.contains(activation.element)) return;
  const current = instrumentKey(selectedQuote.row);
  const group = displayedRows.find(row => betKey(row) === betKey(selectedQuote.row) ||
    [row, ...row.other_quotes].some(offer => instrumentKey(offer) === current));
  const offers = group ? [group, ...group.other_quotes] : selectedQuote.alternates;
  const inScope = new Set(group ? [group, ...group.other_quotes].map(venueOfferKey) : []);
  if (!offers.some(row => instrumentKey(row) === current)) offers.unshift(selectedQuote.row);
  selectedQuote.alternates = offers;
  const signature = JSON.stringify([current, [...inScope], ...offers.map(row => [exactKey(row), venuePrice(row),
    row.display?.fair_odds, row.fair_is_saved, ev(row), savedLiveRow(row), executionExpired(row)])]);
  if (inspectorVenues.dataset.signature === signature) return;
  inspectorVenues.dataset.signature = signature;
  inspectorVenues.hidden = offers.length < 2;
  const active = document.activeElement?.dataset.focusKey;
  inspectorVenueList.replaceChildren(...offers.map(row => {
    const item = node('li');
    const button = evidenceButton(row, bookName(row.venue));
    const chosen = instrumentKey(row) === current;
    button.setAttribute('aria-pressed', String(chosen));
    const live = inScope.has(venueOfferKey(row)) && !savedLiveRow(row) && !row.savedSnapshot && !row.price_is_saved && !row.last_seen;
    const fair = row.display?.fair_odds;
    const valuation = live ? executionExpired(row) ? `${ev(row)} · ${estimateLabel}` : ev(row) : 'Saved quote';
    button.append(node('span', [venuePrice(row), fair && `${!live || row.fair_is_saved ? 'Saved fair' : 'Fair'} ${fair}`,
      valuation].filter(Boolean).join(' · ')));
    button.onclick = () => { if (!chosen) inspect(row); };
    item.append(button);
    return item;
  }));
  if (active && inspectorVenues.open) {
    [...inspectorVenueList.querySelectorAll('button')].find(button => button.dataset.focusKey === active)?.focus({preventScroll: true});
  }
}

function saveDashboardWindow(selection = selectedQuote) {
  const offer = row => row && {...row, other_quotes: undefined};
  const saved = {
    search: location.search,
    selection: offer(selection?.row),
    position: selection?.position || visibleRowPosition(rows) || {y: window.scrollY},
    compared: inspectorVenues.open,
    follow: offer(followed?.row),
    thresholds: followed?.thresholds,
  };
  try { sessionStorage.setItem(dashboardWindowKey, JSON.stringify(saved)); } catch {}
}

function restoreDashboardWindow(cameFromHistory = false) {
  if (!restoreWindow) return;
  const saved = restoreWindow;
  restoreWindow = undefined;
  if (saved.search === location.search && saved.position && !saved.selection && !cameFromHistory) {
    adjustViewport(saved.position.top, dashboardRow(saved.position.bet), saved.position.y);
  }
  if (saved.follow) void followOffer(saved.follow, saved.thresholds);
  if (saved.selection) {
    const selected = saved.selection;
    void inspect(selected, undefined, rowButton(focusKey(selected)));
    selectedQuote.position = saved.position || selectedQuote.position;
    inspectorVenues.open = saved.compared;
  }
}

function rememberRemoved(quotes) {
  const shown = new Map(quotes.map(row => [venueOfferKey(row), row]));
  let changed = false;
  for (const [identity, row] of [...visibleQuotes].reverse()) {
    const key = exactKey(row);
    const next = shown.get(identity);
    const confirmedSameState = next && row.times?.state_changed_at &&
      next.times?.state_changed_at === row.times.state_changed_at;
    if (selectedQuote?.follow && identity === venueOfferKey(selectedQuote.row) && next) {
      const stopped = next.last_seen?.reason;
      const referenceChanged = next.eligibility_reason !== row.eligibility_reason &&
        ['reference_withdrawn', 'reference_revision_changed'].includes(next.eligibility_reason);
      const stoppedReason = referenceChanged ? next.eligibility_reason : exactKey(next) === key && stopped !== row.last_seen?.reason && {
        withdrawn: 'native_market_withdrawn', replaced: 'native_observation_superseded', closed: 'native_game_started',
      }[stopped];
      if (stoppedReason || exactKey(next) !== key && !confirmedSameState) {
        selectedQuote.follow.dispatchEvent(new CustomEvent('invalidate', {
          detail: {revision: row.revision, reason: stoppedReason, readAt: Date.parse(focusedReadAt || snapshot?.read_at)},
        }));
        if (exactKey(selectedQuote.row) === key) selectedQuote.lastStatus = stoppedReason ? quoteStatus(next) : 'Quote replaced';
      }
    }
    if ((next && exactKey(next) === key) || confirmedSameState || recentQuotes.has(key)) continue;
    if (rankedView()) {
      if (selectedQuote && !selectedQuote.follow && exactKey(selectedQuote.row) === key) {
        selectedQuote.lastStatus ||= quoteStatus(row) || (next ? 'Quote replaced' : 'Left the current list');
        if (next || row.last_seen) selectedQuote.archived = true;
      }
      continue;
    }
    if (next) continue;
    recentQuotes.set(key, {row, lastStatus: quoteStatus(row) || 'Left the current list'});
    changed = true;
  }
  visibleQuotes = shown;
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
      button.onclick = () => inspect(row, lastStatus, button);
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
  if (row.price_is_saved && row.saved_price_at) return ageNode(row.saved_price_at, 'Last seen ', dashboardClock.now());
  if (row.times?.confirmed_at) {
    const now = dashboardClock.now();
    const confirmation = ageNode(row.times.confirmed_at, 'Confirmed ', now);
    confirmation.title = `${readable(row.times.confirmation_basis)} · ${evidenceClock(row.times.confirmed_at)}`;
    const clocks = node('span', undefined, 'dashboard-price-clocks');
    clocks.append(ageNode(row.times.source_at || row.times.received_at, row.times.source_at ? 'Price ' : 'Received ', now), confirmation);
    return clocks;
  }
  if (row.native_source && !row.times?.source_at && row.times?.received_at) {
    return ageNode(row.times.received_at, 'Received ', dashboardClock.now());
  }
  return ageNode(row.times?.source_at, '', dashboardClock.now());
}

function unknownLiquidity(liquidity, reason) {
  return {status: 'unknown', reason: reason || 'book_unobserved', intended_stake_usd: liquidity?.intended_stake_usd,
    book_received_at: liquidity?.book_received_at, published_at: liquidity?.published_at};
}

function bookCue(row) {
  const liquidity = row.dashboard_depth || row.liquidity;
  const size = liquidity?.size_status || liquidity?.status;
  const supported = number(row.dashboard_depth ? liquidity?.available_purchase_usd : liquidity?.modeled_stake_usd);
  const observedSize = supported > 0 && liquidity.reason !== 'fee_mode_changed' && ['full_size', 'partial_size'].includes(size)
    ? `${cash.format(supported)} ${row.dashboard_depth ? 'at posted odds or better' : 'supported'}` : null;
  const expired = executionExpired(row);
  if (savedLiveRow(row) || expired) {
    const cue = node('span', undefined, 'dashboard-book-cue');
    cue.append(node('span', expired ? 'Recheck size' : 'Size needs recheck'));
    if (observedSize) cue.append(node('small', `Last shown ${observedSize}`));
    return cue;
  }
  if (row.book_status === 'needs_recheck' || row.upcoming_unranked && row.upcoming && row.book_status === 'unobserved') {
    const cue = node('span', 'Size needs recheck', 'dashboard-book-cue');
    cue.append(node('small', row.book_status === 'needs_recheck' ? 'Feed interrupted' : 'Availability unknown'));
    return cue;
  }
  if (row.eligibility_reason) {
    const state = eligibilityLabel(row.eligibility_reason);
    const cue = node('span', state, 'dashboard-book-cue');
    const size = number(row.liquidity?.available_purchase_usd);
    if (row.book_status === 'fresh' && size !== null &&
        ['below_minimum_size', 'odds_outside_range'].includes(row.eligibility_reason)) {
      cue.append(node('small', `${cash.format(size)} available`));
    }
    if (row.eligible_until_reason) cue.title = `Validity limited by ${readable(row.eligible_until_reason)}`;
    return cue;
  }
  if (row.last_seen) {
    const cue = node('span', `Last seen · ${quoteStatus(row)}`, 'dashboard-book-cue');
    cue.dataset.bookState = 'last_seen';
    return cue;
  }
  if (row.savedSnapshot) {
    const state = row.book_status === 'withdrawn' ? 'Withdrawn' : row.book_status === 'fresh' && current(row) ? 'Current book'
      : 'Availability unknown';
    const cue = node('span', state, 'dashboard-book-cue');
    if (row.book_status === 'fresh' && current(row)) cue.dataset.bookState = 'fresh';
    return cue;
  }
  if (row.upcoming_unranked) {
    const labels = {fresh: 'Current book', withdrawn: 'Withdrawn', unobserved: 'Availability unknown'};
    return node('span', labels[row.book_status] || 'Availability unknown', 'dashboard-book-cue');
  }
  const cue = node('span', '—', 'dashboard-book-cue');
  if (!liquidity) return cue;
  if (row.book_status === 'fresh') cue.dataset.bookState = 'fresh';
  if (['empty', 'confirmed_empty'].includes(size)) cue.textContent = 'No displayed size';
  else if (observedSize) cue.textContent = observedSize;
  else if (row.book_status === 'fresh') cue.textContent = 'Current book';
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
  activationOffers.set(button, row);
  button.onclick = event => inspect(activationOffer(event.currentTarget), undefined, event.currentTarget);
  return button;
}

function followButton(row) {
  const button = node('button', 'Follow', 'dashboard-follow');
  button.type = 'button';
  button.dataset.followKey = focusKey(row);
  button.setAttribute('aria-label', `Follow ${bet(row)} · ${bookName(row.venue)}`);
  activationOffers.set(button, row);
  button.onclick = event => followOffer(activationOffer(event.currentTarget));
  return button;
}

function activationOffer(element) {
  return activation?.element === element ? activation.offer : activationOffers.get(element);
}

function startActivation(event) {
  if (!(event.target instanceof Element) || (event.type === 'pointerdown' && (event.button !== 0 || event.isPrimary === false)) ||
      (event.type === 'keydown' && (!['Enter', ' '].includes(event.key) || event.repeat))) return;
  const element = event.target.closest('button,a,details') || event.target.closest('tr[data-bet]');
  const offer = activationOffers.get(element);
  if (!offer) return;
  clearTimeout(activationRelease);
  activation = {element, offer, pointer: event.pointerId, key: event.key};
}

function finishActivation(event) {
  if (!activation || (event.key && event.key !== activation.key) ||
      (event.pointerId !== undefined && event.pointerId !== activation.pointer)) return;
  clearTimeout(activationRelease);
  const previous = activation;
  activationRelease = setTimeout(() => {
    if (activation !== previous) return;
    activation = undefined;
    renderedQuotes.delete(previous.element.closest('tr[data-bet]'));
    arrivalsPacket = undefined;
    if (snapshot) render(snapshot);
  }, 0);
}

function otherVenues(row, expanded) {
  const quotes = row.other_quotes || [];
  if (!quotes.length) return '';
  const list = node('ul');
  for (const quote of quotes) {
    const item = node('li');
    if (quote.last_seen) item.dataset.lastSeen = focusKey(quote);
    const price = venuePrice(quote);
    const saved = savedLiveRow(quote);
    const label = quote.savedSnapshot ? `${price} saved · ${ev(quote)} saved EV`
      : quote.last_seen || saved ? `${price} saved`
      : quote.price_is_saved ? `${price} saved`
      : !quote.native_source ? `${price} · ${ev(quote)} quote EV` : price;
    item.append(evidenceButton(quote, bookName(quote.venue)), node('span', label),
      node('small', `${quote.savedSnapshot || quote.fair_is_saved || saved ? 'Saved fair' : 'Fair'} ${quote.display.fair_odds || 'odds unavailable'} · `));
    item.lastChild.append(quoteAge(quote));
    if (quote.price_is_saved) item.append(historicalClock('Saved price', quote.saved_price_at, quote, quote.saved_price));
    if (quote.fair_is_saved) item.append(historicalClock('Saved fair odds', quote.saved_reference?.as_of, quote, quote.saved_reference));
    if (quote.referenceIssue) item.append(node('small', quote.referenceIssue));
    if (!quote.savedSnapshot && (saved || quote.last_seen || quote.upcoming_unranked || quote.calculation.status === 'unavailable')) {
      const history = lastCalculatedEV(quote);
      if (history) item.append(history);
      else if (!quote.referenceIssue && quote.calculation.reason) item.append(node('small', calculationReason(quote.calculation.reason)));
    } else if (executionExpired(quote)) {
      item.append(node('small', `${ev(quote)} · ${estimateLabel}`));
    } else if (quote.reference_status === 'last_known') {
      item.append(node('small', lastKnownSportsbookEV));
    }
    if (quote.last_seen || quote.liquidity || quote.savedSnapshot) item.append(bookCue(quote));
    if (quote.native_source && !quote.savedSnapshot) item.append(followButton(quote));
    list.append(item);
  }
  const details = node('details', undefined, 'dashboard-other-venues');
  details.open = expanded;
  details.append(node('summary', `${quotes.length} other ${quotes.length === 1 ? 'quote' : 'quotes'}`), list);
  return details;
}

function lastCalculatedEV(row) {
  const calculation = row.last_calculation;
  if (!calculation) return null;
  const history = node('span', undefined, 'dashboard-last-calculated');
  history.append(node('strong', percent(calculation.net_ev_percent)), node('small', 'Last calculated EV'));
  if (calculation.posted_odds && calculation.posted_odds !== row.display.posted_odds) {
    history.append(node('small', `at ${calculation.posted_odds}`));
  }
  const at = evidenceClock(calculation.calculated_at);
  const timing = node('small', undefined, 'dashboard-calculation-time');
  const time = at ? node('time', clock(calculation.calculated_at, 'America/New_York')) : document.createTextNode('Time not recorded');
  if (at) {
    time.dateTime = calculation.calculated_at;
    time.title = at;
  }
  if (row.native_source && calculation.evidence_available !== false) {
    const equivalent = link('', nativeHistoryUrl(row, calculation));
    equivalent.setAttribute('aria-label', `Open evidence for last calculated EV · ${bet(row)} · ${bookName(calculation.venue)} · ${at || 'Time not recorded'}`);
    equivalent.append(time);
    timing.append(equivalent);
  } else timing.append(time);
  const basis = number(calculation.basis_usd);
  if (basis !== null) history.title = `${cash.format(basis)} calculation`;
  history.append(timing);
  return history;
}

function historicalClock(label, value, row, evidence) {
  const at = evidenceClock(value);
  const clock = node('small', at ? `${label} · ${at}` : `${label} · Time not recorded`);
  if (at) clock.dataset.asOf = value;
  if (row?.native_source && evidence?.evidence_available !== false && evidence?.revision && evidence?.pull_id &&
      evidence?.market_id && evidence.revision !== row.revision) {
    const exact = link(clock.textContent, nativeHistoryUrl(row, {...evidence, id: row.id}));
    exact.setAttribute('aria-label', `Open evidence for ${label.toLowerCase()} · ${bet(row)} · ${bookName(row.venue)}`);
    clock.replaceChildren(exact);
  }
  return clock;
}

function savedFairBadge(row) {
  const badge = node('small', 'Saved');
  const label = node('span', ' fair odds', 'sr-only');
  const witness = row.saved_reference;
  const observed = evidenceClock(witness?.as_of);
  if (observed) badge.title = `Saved fair odds · ${observed}`;
  if (row.native_source && observed && witness.evidence_available !== false) {
    const history = link('Saved', nativeHistoryUrl(row, witness));
    history.setAttribute('aria-label', badge.title);
    badge.replaceChildren(history);
  }
  badge.append(label);
  return badge;
}

function offerRow(row, expanded) {
  const tr = node('tr');
  tr.dataset.bet = betKey(row);
  tr.setAttribute('role', 'row');
  activationOffers.set(tr, row);
  tr.onclick = event => {
    if (!event.target.closest('button,a,details')) inspect(activationOffer(event.currentTarget), undefined,
      event.currentTarget.querySelector('button[data-focus-key]'));
  };
  cell(tr, 'Game', node('strong', row.game), node('small', `${row.league} · ${dateTime(row.kickoff)}`));
  const period = row.period && row.period !== 'full_game' ? ` · ${readable(row.period)}` : '';
  const line = row.line_role === 'alternate' ? ' · Alternate' : '';
  const market = node('small');
  market.append(node('span', `${bookName(row.venue)} · `, 'dashboard-inline-venue'), readable(row.family) + period + line);
  cell(tr, 'Bet', evidenceButton(row, bet(row)), market,
    ...(row.native_source && !row.savedSnapshot ? [followButton(row)] : []));
  cell(tr, row.savedSnapshot || row.upcoming ? 'Venue' : 'Best venue', node('strong', bookName(row.venue)), otherVenues(row, expanded));
  const saved = savedLiveRow(row);
  cell(tr, row.savedSnapshot ? 'Saved odds' : 'Posted odds', postedPriceNode(row),
    ...(saved && !row.price_is_saved ? [node('small', 'Saved quote', 'dashboard-read-saved')] : []),
    ...(row.price_is_saved ? [historicalClock('Saved price', row.saved_price_at, row, row.saved_price)] : []));
  const fairSaved = row.display.fair_odds && (row.fair_is_saved || saved || row.last_seen);
  const checked = !fairSaved && row.reference_checked_at && row.display.fair_odds
    ? historicalClock('Last checked', row.reference_checked_at) : null;
  const referencePriceClock = checked && row.reference_as_of ? historicalClock('Sportsbook price', row.reference_as_of) : null;
  const fair = node('span', row.display.fair_odds);
  if (!row.display.fair_odds) {
    const dash = node('span', '—', 'dashboard-odds-unavailable');
    dash.setAttribute('aria-hidden', 'true');
    fair.append(dash, node('span', 'Fair odds unavailable', 'sr-only'));
  }
  cell(tr, row.savedSnapshot ? 'Saved fair odds' : 'Fair odds', fair,
    ...[fairSaved ? savedFairBadge(row) : referencePriceClock, checked].filter(Boolean));
  const value = ev(row);
  const unavailable = !row.savedSnapshot && (saved || row.last_seen || row.upcoming_unranked || value === 'EV unavailable');
  const estimate = !unavailable && executionExpired(row);
  const history = unavailable ? lastCalculatedEV(row) : null;
  const quoted = node('span', unavailable ? 'EV unavailable' : value, 'dashboard-quoted-ev');
  quoted.dataset.sign = unavailable || value === 'EV unavailable' ? 'unavailable' : estimate ? 'estimate' : row.calculation.status;
  const fee = row.savedSnapshot && row.savedLiquidity?.fee_mode && value !== 'EV unavailable'
    ? [node('small', row.savedLiquidity.fee_mode.enabled ? 'Fees included' : 'Fees excluded')] : [];
  const state = !history && (row.last_seen ? 'Last seen' : row.upcoming_unranked ? 'Unranked' : null);
  const reason = unavailable && !saved && calculationReason(row.calculation?.reason || row.eligibility_reason);
  const referenceState = !unavailable && !estimate && !row.savedSnapshot && row.reference_status === 'last_known';
  cell(tr, row.savedSnapshot ? 'Saved EV' : 'EV', ...(history ? [node('small', 'Live EV unavailable'), history] : [quoted]),
    ...(estimate ? [node('small', estimateLabel, 'dashboard-estimate'), node('small', 'Live EV unavailable · Venue quote needs recheck')] : []),
    ...[row.referenceIssue || reason, referenceState && lastKnownSportsbookEV, state].filter(Boolean).map(text => node('small', text)), ...fee);
  cell(tr, row.savedSnapshot ? 'Book status' : 'Executable size', bookCue(row));
  cell(tr, 'Quote age', quoteAge(row));
  return tr;
}

function updateOfferRow(element, replacement) {
  element.onclick = replacement.onclick;
  activationOffers.set(element, activationOffers.get(replacement));
  for (let i = 0; i < replacement.cells.length; i++) {
    const cell = element.cells[i];
    const next = replacement.cells[i];
    if (i === 1) {
      const button = cell.firstElementChild;
      const updated = next.firstElementChild;
      button.textContent = updated.textContent;
      Object.assign(button.dataset, updated.dataset);
      button.setAttribute('aria-label', updated.getAttribute('aria-label'));
      button.onclick = updated.onclick;
      activationOffers.set(button, activationOffers.get(updated));
      cell.querySelector('small').replaceChildren(...next.querySelector('small').childNodes);
      const currentFollow = cell.querySelector('[data-follow-key]');
      const replacementFollow = next.querySelector('[data-follow-key]');
      if (currentFollow && replacementFollow) {
        currentFollow.dataset.followKey = replacementFollow.dataset.followKey;
        currentFollow.setAttribute('aria-label', replacementFollow.getAttribute('aria-label'));
        activationOffers.set(currentFollow, activationOffers.get(replacementFollow));
      } else if (replacementFollow) cell.append(replacementFollow);
      else currentFollow?.remove();
    } else if (cell.innerHTML !== next.innerHTML && !cell.contains(activation?.element)) cell.replaceChildren(...next.childNodes);
  }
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

function amountSummary(modeled) {
  const depth = modeled.liquidity || {};
  const estimated = number(depth.modeled_net_ev);
  const losses = [depth.modeled_loss_usd, ...Object.values(depth.modeled_cashflows || {}).map(state => state.net_profit_usd)]
    .map(number).filter(amount => amount !== null);
  const loss = losses.length ? Math.min(0, ...losses) : null;
  const fee = depthFeeAssumption(depth);
  const ev = fee !== 'Fees unverified' && estimated !== null ? percent(estimated * 100) : '—';
  const evLabel = fee === 'Fees excluded' ? 'EV before fees' : 'Net EV';
  const maxLoss = loss === null ? '—' : cash.format(Math.abs(loss));
  const summary = node('div', undefined, 'dashboard-amount-summary');
  const status = node('p', undefined, 'dashboard-amount-result-status');
  const partial = depth.size_status === 'partial_size';
  for (const [label, value] of [[evLabel, ev], [partial ? 'Max loss on fill' : 'Max loss', maxLoss]]) {
    const text = node('strong', value);
    if (label === evLabel && estimated !== null && ev !== '—') {
      text.dataset.sign = estimated < 0 ? 'negative' : estimated > 0 ? 'positive' : 'zero';
    }
    const metric = node('div');
    metric.append(node('small', label), text);
    summary.append(metric);
  }
  const average = number(depth.modeled_average_price);
  const ask = number(depth.best_price);
  const aboveAsk = average !== null && ask !== null && average > ask;
  const result = partial ? `Partial fill · ${modeledSizeSummary(depth)}` : depth.full_size_supported
    ? [estimated !== null && estimated <= 0 ? 'Pass' : null,
        aboveAsk ? 'Fills above the posted ask' : null, modeledSizeSummary(depth)].filter(Boolean).join(' · ')
    : depth.size_status === 'confirmed_empty' ? 'No displayed size' : 'Current size unavailable';
  const valuation = estimated === null ? 'EV unavailable' : fee === 'Fees unverified' ? fee : null;
  const quantity = number(depth.modeled_native_quantity);
  const modeledFee = number(depth.modeled_fee_usd);
  const filled = quantity === null ? null : depth.quantity_unit === 'usd_stake' ? `${cash.format(quantity)} in stakes` :
    `${quantity.toLocaleString('en-US', {maximumFractionDigits: 6})} native units`;
  const fees = fee === 'Fees included' ? `${depth.fee_is_upper_bound ? 'Up to ' : ''}${cash.format(modeledFee)} in fees on a win` :
    quantity !== null && estimated === null ? fee : null;
  status.textContent = [result, filled, fees, valuation].filter(Boolean).join(' · ');
  if (partial || (estimated !== null && estimated <= 0)) status.dataset.pass = '';
  return [summary, status];
}

function nativeDecision(section, native, row, modeled, archived, follow) {
  const depth = modeled.liquidity || {};
  const book = modeled.liquidity_evidence_is_saved ? null : modeled.liquidity_evidence;
  const now = dashboardClock.now();
  const until = previewDeadline(depth, modeled.preview_offer, row.kickoff);
  const original = native.row || row;
  const preview = modeled.preview_offer;
  const offered = venuePrice(preview || original) || 'Unavailable';
  const confirmationExpired = depth.reason === 'native_book_confirmation_expired';
  const usable = !archived && (!follow || Boolean(preview)) && !modeled.liquidity_book_inactive && !confirmationExpired &&
    Date.parse(until) > now && offered !== 'Unavailable';
  const interrupted = depth.reason === 'native_book_gap' || confirmationExpired;
  const reference = preview ? preview.reference : native.reference;
  const fairUsable = !archived && reference?.prices?.length > 1 &&
    (interrupted || depth.reference_valid_until) &&
    !['reference_withdrawn', 'reference_revision_changed'].includes(depth.reason);
  const comparisonQuote = preview?.posted?.native_price_probability != null ? preview : original;
  const comparisonReference = usable ? (fairUsable ? reference : null)
    : comparisonQuote === preview ? preview.reference : native.reference;
  showOddsComparison(comparisonQuote, {reference: comparisonReference,
    fair: usable && !fairUsable ? null : comparisonQuote.display?.fair_odds, saved: !usable});
  const fee = depthFeeAssumption(modeled.liquidity_book_inactive ? native.row?.liquidity || {fee_mode: native.fee_mode} : depth);
  const timeSource = usable ? depth.book_source_at || book?.source_at : native.book.source_at;
  const timeReceived = usable ? depth.book_received_at || book?.received_at : native.book.received_at;
  const summary = facts([
    ...(usable ? [['Current venue price', offered]] : interrupted && offered !== 'Unavailable'
      ? [['Last observed venue price', offered]] : offered !== 'Unavailable' && (!follow && !row.savedSnapshot || modeled.amount_read_failed)
        ? [['Saved venue price', offered]] : []),
    ...(usable && !follow && !row.savedSnapshot && preview?.revision && preview.revision !== row.revision
      ? [['Saved venue price', venuePrice(original)]] : []),
    ['Price status', modeled.amount_read_failed ? 'Latest read failed · saved quote' :
      confirmationExpired ? 'Quote needs recheck' : interrupted ? 'Size needs recheck' : usable ? 'Current' : 'Current price unavailable'],
    ...(usable || !follow ? [[usable ? 'Price source time' : 'Saved price source time', evidenceClock(timeSource)],
    [usable ? 'Price received' : 'Saved price received', evidenceClock(timeReceived)],
    ['Qualified confirmation', evidenceClock((usable ? preview : original)?.times?.confirmed_at)],
    ['Confirmation basis', (usable ? preview : original)?.times?.confirmation_basis &&
      readable((usable ? preview : original).times.confirmation_basis)],
    ['Validity limited by', (usable ? preview : original)?.eligible_until_reason &&
      readable((usable ? preview : original).eligible_until_reason)]] : []),
    ...(!follow ? [[usable ? 'Fee treatment' : 'Saved fee treatment', fee],
      ['Size at requested budget', usable ? modeledSizeSummary(depth) : 'Current size unknown']] : []),
  ]);
  const referenceOpen = Boolean(section.querySelector('details[open]'));
  const referenceFocused = section.contains(document.activeElement);
  const heading = node('h3', 'Exact quote');
  section.replaceChildren(heading, summary);
  if (!usable && !follow) section.append(node('p', 'Executable size requires a synchronized or confirmed matching book.', 'research-muted'));
  if (!fairUsable && !follow) {
    if (!reference?.prices?.length) section.append(node('p', 'Exact sportsbook reference unavailable.'));
    section.append(node('p', 'A current two-sided reference is required to evaluate EV for this exact line.', 'research-muted'));
  }
  if (usable && !follow && fee !== 'Fees included') {
    section.append(node('p', fee === 'Fees excluded' ? 'The modeled return is before fees.' :
      'An after-fee return requires verified fee terms.', 'research-muted'));
  }
  const capturedReference = reference?.prices?.length ? reference : native.reference;
  if (capturedReference?.prices?.length) {
    const details = node('details'), prices = node('ul');
    details.open = referenceOpen;
    for (const price of capturedReference.required_input_prices || capturedReference.prices) {
      const side = readable(price.side) + (price.side === capturedReference.selected_outcome ? ' (this bet)' : '');
      prices.append(node('li', [
        bookName(price.venue || capturedReference.book), side, priceWithAmerican(price.price_american, 'american_odds'),
        'Provider last update ' + (evidenceClock(price.source_at) || 'unrecorded'),
        'Last checked ' + (evidenceClock(price.checked_at || price.received_at) || 'unrecorded'),
      ].join(' · ')));
    }
    details.append(node('summary', fairUsable ? 'Reference prices' : 'Saved reference prices'),
      node('p', `${bookName(capturedReference.book)}${capturedReference.fair_odds ? ` · Fair odds ${capturedReference.fair_odds}` : ''}`), prices);
    section.append(details);
    if (referenceFocused) details.querySelector('summary').focus({preventScroll: true});
  } else if (referenceFocused) {
    heading.tabIndex = -1;
    heading.focus({preventScroll: true});
  }
}

function nativeHistoryUrl(row, exact = row) {
  return '/data?' + new URLSearchParams({market: exact.market_id, pull: exact.pull_id, offer: exact.id,
    revision: exact.revision, sport: row.league, family: row.family});
}

function quoteHistoryLink(text, href) {
  const anchor = link(text, href);
  anchor.onclick = event => {
    if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || !selectedQuote?.position) return;
    rememberQuotePosition(anchor, selectedQuote.position);
    saveDashboardWindow(null);
    closeInspector();
  };
  return anchor;
}

function advancedSizing(row, book, {signal, follow, initialAnchor, savedLiquidity, onModel}) {
  const details = node('details', undefined, 'dashboard-advanced-sizing');
  const tools = node('div');
  details.append(node('summary', 'Advanced sizing'), tools);
  let controller;
  const sync = () => {
    if (signal.aborted) return;
    if (!details.open || !inspectorDetails.open) {
      controller?.abort();
      controller = undefined;
      tools.replaceChildren();
      return;
    }
    if (controller) return;
    controller = new AbortController();
    tools.replaceChildren(amountResearch('dashboard', {...row, ...book}, (output, modeled) => {
      onModel?.(modeled);
      const liquidity = follow ? dashboardAmountDetails(modeled, dashboardClock.now()) : liquidityDetails(modeled);
      const fills = node('details');
      if (liquidity) fills.append(node('summary', 'Fill details'), liquidity);
      output.replaceChildren(...amountSummary(modeled), ...[liquidity && fills].filter(Boolean));
    }, {signal: AbortSignal.any([signal, controller.signal]), savedLiquidity, clock: dashboardClock, follow, initialAnchor, priceScopes: true}));
  };
  details.addEventListener('toggle', sync, {signal});
  inspectorDetails.addEventListener('toggle', sync, {signal});
  return details;
}

function renderEvidence(row, evidence, query, signal, archived, follow, exactExport, initialAnchor) {
  if (evidence.native_offer) {
    const native = evidence.native_offer;
    const book = follow ? {liquidity: {reason: 'native_book_unverified'}} :
      {liquidity: (archived && native.row?.liquidity) || evidence.liquidity || row.liquidity,
        liquidity_evidence: archived ? native.book : evidence.liquidity_evidence};
    const summary = node('section', undefined, 'native-quote-summary');
    const originalHistory = quoteHistoryLink('Open this exact offer in Market history', nativeHistoryUrl(row));
    const currentHistory = quoteHistoryLink('Open current quote in Market history', nativeHistoryUrl(row));
    currentHistory.hidden = true;
    if (archived || !follow) nativeDecision(summary, native, row, book, archived, follow);
    const size = archived ? savedLiquidity({...row, ...book}) : follow ? amountResearch('dashboard', {...row, ...book}, (output, modeled) => {
        const scroll = inspector.scrollTop;
        nativeDecision(summary, native, row, modeled, false, follow);
        const preview = modeled.preview_offer;
        output.replaceChildren(...targetProfitSummary(modeled));
        if (follow && preview?.revision && preview.revision !== row.revision) {
          currentHistory.href = nativeHistoryUrl(row, preview);
          currentHistory.hidden = false;
          currentHistory.textContent = 'Open current quote in Market history';
          originalHistory.textContent = 'Open originally opened quote in Market history';
        } else if (!currentHistory.hidden) {
          currentHistory.textContent = 'Open last checked revision in Market history';
        }
        if (follow) inspector.scrollTop = scroll;
      }, {signal, clock: dashboardClock, follow, initialAnchor, targetProfit: true}) : null;
    const advanced = archived ? null : advancedSizing(row, book, {
      signal, follow, initialAnchor, savedLiquidity: native.row?.liquidity,
      onModel: follow ? null : modeled => nativeDecision(summary, native, row, modeled, false),
    });
    const sources = facts([
      ['Venue event', native.book.event_id],
      ['Native market', native.book.market_id], ['Native outcome', native.book.outcome_id],
      ['Native side', native.book.native_side], ['Saved book source time', evidenceClock(native.book.source_at)],
      ['Saved book received', evidenceClock(native.book.received_at)],
      ['Saved confirmation', evidenceClock(native.book_evidence?.confirmed_at)],
      ['Saved receipt validity', evidenceClock(native.book.valid_until)],
      ['Saved validity limited by', native.book_evidence?.limiting_dependency && readable(native.book_evidence.limiting_dependency)],
      ['Calculation time', native.calculated_at], ['Shared game', native.game_link.canonical_game_id],
      ['Game match', native.game_link.method || native.game_link.reason],
      ['SportsGameOdds event', native.game_link.sgo_event_id],
    ]);
    const exact = node('details');
    exact.append(node('summary', 'Native book, fees, game match and SGO audit'), node('pre', JSON.stringify(native, null, 2)));
    const actions = node('div', undefined, 'dashboard-evidence-actions');
    const exportLink = link('Export saved evidence', '/api/research/market-export?' + query);
    if (exactExport != null) {
      const url = URL.createObjectURL(new Blob([exactExport], {type: 'application/json'}));
      exportLink.href = url;
      exportLink.download = 'predict-market-evidence.json';
      signal.addEventListener('abort', () => URL.revokeObjectURL(url), {once: true});
    }
    actions.append(originalHistory, currentHistory, exportLink);
    const saved = row.savedSnapshot || follow ? facts([
      ['Saved venue price', venuePrice(row)], ['Saved fair odds', row.display.fair_odds || 'Unavailable'],
      ['Saved EV', ev(row)], ['Saved price received', evidenceClock(row.times?.received_at)],
    ]) : null;
    const original = follow ? node('details') : null;
    if (original) original.append(node('summary', 'Originally opened quote'), saved);
    const evidenceGroup = node('details', undefined, 'dashboard-amount-evidence');
    evidenceGroup.append(...[node('summary', 'Price and evidence'), summary, original, sources, exact].filter(Boolean));
    content.replaceChildren(...[original ? null : saved, archived ? lastAmountEvaluation(row) : null, size].filter(Boolean));
    inspectorEvidence.replaceChildren(...[evidenceGroup, advanced, actions, opposingLegs(row, {signal, clock: dashboardClock})].filter(Boolean));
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
  showOddsComparison(row, {reference: stored.reference, saved});
  const quote = node('section');
  quote.append(node('h3', 'Exact quote'), facts([
    [saved ? 'Saved posted odds' : 'Posted odds', venuePrice(row)],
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
    prices.append(node('li', `${side} · ${priceWithAmerican(price.price_american, 'american_odds')} · ${dateTime(price.source_at)}`));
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

function drawSelectedEvidence(selected) {
  const opened = new Set([...inspector.querySelectorAll('details[open] > summary')].map(summary => summary.textContent));
  const focused = inspector.contains(document.activeElement);
  const targetFocused = document.activeElement?.id === 'dashboard-win-target';
  selected.presentation?.abort();
  selected.presentation = new AbortController();
  renderEvidence(selected.row, selected.evidence, selected.query, selected.presentation.signal, selected.archived,
    selected.follow, selected.exactExport, selected.followAnchor);
  selected.renderedArchived = selected.archived;
  for (const summary of inspector.querySelectorAll('details > summary')) {
    if (opened.has(summary.textContent) || opened.has(summary.textContent.replace(/^Saved /, ''))) {
      summary.parentElement.open = true;
    }
  }
  if (focused && !inspector.contains(document.activeElement)) {
    ((targetFocused && byId('dashboard-win-target')) || inspectorBack).focus({preventScroll: true});
  }
}

async function inspect(row, lastStatus, origin) {
  const savedUpcoming = row.upcoming_unranked && row.book_status !== 'fresh' && !row.pinned_display;
  lastStatus ||= (row.last_seen || savedUpcoming) && (quoteStatus(row) || 'Current price unavailable');
  selectedQuote?.presentation?.abort();
  const follow = row.native_source && !row.savedSnapshot && !savedUpcoming ? new EventTarget() : undefined;
  if (follow && executionExpired(row)) lastStatus ||= 'Quote needs recheck';
  const prior = selectedQuote;
  const sameGroup = prior && betKey(prior.row) === betKey(row);
  const position = !origin && sameGroup ? prior.position : captureQuotePosition({
    origin, focus: focusKey(row), exact: exactKey(row), bet: betKey(row), saved: row.savedSnapshot, table,
  });
  const selected = {row, lastStatus, follow, position,
    alternates: sameGroup ? prior.alternates : row.other_quotes ? [row, ...row.other_quotes] : [row],
    archived: !follow && Boolean(lastStatus)};
  selectedQuote = selected;
  if (!sameGroup) {
    inspectorDetails.open = false;
    inspectorVenues.open = false;
  }
  compareSelectedVenues();
  for (const item of rows.children) item.toggleAttribute('data-selected', item.dataset.bet === betKey(row));
  inspectorFollow.hidden = !row.native_source || Boolean(row.savedSnapshot);
  inspectorFollow.textContent = followed?.identity === instrumentKey(row) ? 'Following' : 'Follow exact offer';
  updateInspectorStatus();
  byId('dashboard-inspector-title').textContent = `${bet(row)} · ${bookName(row.venue)}`;
  inspectorMeta.textContent = `${row.game} · ${dateTime(row.kickoff)}`;
  showOddsComparison(row, {saved: Boolean(savedLiveRow(row) || row.savedSnapshot || row.price_is_saved || row.last_seen || executionExpired(row)),
    fairSaved: Boolean(savedLiveRow(row) || row.savedSnapshot || row.fair_is_saved || row.last_seen)});
  const progress = node('p', 'Reading this exact saved quote…');
  progress.setAttribute('role', 'status');
  content.replaceChildren(progress);
  inspectorEvidence.replaceChildren();
  if (!inspector.open) {
    inspector.show();
    inspectorBack.focus({preventScroll: true});
    if (!rows.getClientRects().length) inspector.scrollIntoView({block: 'start', behavior: 'instant'});
  }
  inspector.scrollTop = 0;
  evidenceRead?.abort();
  const controller = new AbortController();
  evidenceRead = controller;
  const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]);
  const query = new URLSearchParams({market_id: row.market_id, pull_id: row.pull_id, offer_id: row.id, revision: row.revision});
  selected.query = query;
  try {
    const params = new URLSearchParams(query);
    if (!lastStatus && !follow) params.set('liquidity', '1');
    const requestStarted = performance.now();
    let evidence;
    if (follow) {
      const response = await fetch('/api/research/market-export?' + params, {cache: 'no-store', signal});
      if (!response.ok) throw Error('Exact saved quote unavailable.');
      selected.followAnchor = response.headers.get('X-Predict-Quote-Follow');
      selected.exactExport = await response.text();
      evidence = JSON.parse(selected.exactExport);
    } else {
      evidence = await get(lastStatus ? '/api/research/market-export' : '/api/research/market', params, signal);
    }
    if (evidenceRead === controller && inspector.open) {
      dashboardClock.observe(evidence.read_at, requestStarted);
      selected.evidence = evidence;
      drawSelectedEvidence(selected);
    }
  } catch {
    if (evidenceRead !== controller || !inspector.open) return;
    selected.evidence = undefined;
    progress.textContent = 'The exact saved quote could not be loaded.';
    const retry = node('button', 'Retry evidence');
    retry.type = 'button';
    retry.onclick = () => inspect(row, selected.archived ? selected.lastStatus || 'Saved quote' : lastStatus);
    showOddsComparison(row, {saved: true});
    const fallback = facts([['Last accepted ask', venuePrice(row)],
      ['Received', evidenceClock(row.times?.received_at)], ['Qualified confirmation', evidenceClock(row.times?.confirmed_at)]]);
    content.replaceChildren(progress, fallback, ...[lastCalculatedEV(row)].filter(Boolean), retry);
    if (row.native_source) content.append(quoteHistoryLink('Open this exact offer in Market history', nativeHistoryUrl(row)));
    else content.append(link('Open original odds pull in Data', '/data?' + new URLSearchParams({evidence: 'pulls', pull: row.pull_id})));
  }
}

function rowButton(key, exact) {
  return [...rows.querySelectorAll('button[data-focus-key]')].find(button =>
    button.dataset.focusKey === key && (!exact || button.dataset.exactQuote === exact));
}

function dashboardRow(bet) {
  return [...rows.children].find(element => element.dataset.bet === bet);
}

function restoreQuotePosition(position) {
  if (!position) return;
  const saved = !recent.hidden && recentButton(position.exact);
  const matching = rowButton(position.focus, position.saved ? position.exact : null);
  const sameBet = dashboardRow(position.bet)?.querySelector('button[data-focus-key]');
  const target = (position.recent && saved) || matching || sameBet || saved;
  const details = target?.closest('details');
  if (details) details.open = true;
  (target || reload).focus({preventScroll: true});
  table.scrollLeft = position.left;
  adjustViewport(position.top, target?.closest('[data-bet]') || target, position.y);
}

function closeInspector() {
  if (!inspector.open) return;
  inspector.close();
  evidenceRead?.abort();
  evidenceRead = undefined;
  selectedQuote?.presentation?.abort();
  const active = document.activeElement;
  if (active === document.body || inspector.contains(active) || rows.contains(active) || recent.contains(active)) {
    restoreQuotePosition(selectedQuote?.position);
  }
  selectedQuote = undefined;
  for (const item of rows.children) item.removeAttribute('data-selected');
}

inspectorBack.onclick = closeInspector;
inspector.addEventListener('keydown', event => {
  if (event.key === 'Escape') { event.preventDefault(); closeInspector(); }
});

function dashboardState(packet, hasRows) {
  const state = packet.availability || {};
  if (savedView()) return hasRows ? '' : 'No saved offers match these filters.';
  if (packet.source_authority === 'official_venue_apis' && !rankedView()) {
    if (hasRows) return '';
    return field('view').value === 'unavailable' ? 'No fresh venue prices with EV unavailable match these filters.'
      : field('view').value === 'fresh' ? 'No fresh venue prices match these filters.'
      : 'No stored venue offers match these filters.';
  }
  const counts = packet.valuation_coverage;
  if (rankedView() && counts) {
    if (hasRows) return '';
    if (!counts.priced && upcomingView() && packet.total === 0 &&
        !gameSearch && !filterNames.some(name => field(name).value)) return 'No upcoming prices are stored yet.';
    if (!counts.priced) return 'No fresh priced books match these filters.';
    if (counts.execution_recheck === counts.priced) return 'Stored prices need a venue recheck before the size or EV can be used.';
    if (!counts.in_odds_range) return 'Fresh prices fall outside the applied odds range.';
    if (!counts.at_price_minimum) return 'Fresh books do not show the required executable amount at posted odds or better.';
    if (!counts.current_reference) return 'Offers at the required size lack a current sportsbook reference for the exact line.';
    return 'Current offers could not be evaluated with verified fees and settlement.';
  }
  if (hasRows) {
    if (state.pull_incomplete) return 'Some odds pulls are incomplete.';
    if (state.inputs_unavailable) return 'Some bets are missing prices or reference odds.';
    return '';
  }
  if (state.pull_incomplete) return 'No ranked live offers. Some odds pulls are incomplete.';
  if (state.inputs_unavailable) return 'Some calculations are unavailable. Stored prices or references did not pass the current evidence checks.';
  if (filterNames.some(name => field(name).value)) return 'No opportunities match these filters.';
  if (!state.price_available) return 'No current quotes are available in the collection window.';
  return 'No ranked live offers match these filters.';
}

function renderSchedule(games = [], slate = false) {
  const upcoming = games.filter(game => Date.parse(game.kickoff) > dashboardClock.now());
  byId('dashboard-schedule-title').textContent = slate ? 'Next 24 hours' : 'Scheduled games without venue offers';
  scheduleOnly.hidden = !upcoming.length;
  scheduleGames.replaceChildren(...upcoming.map(game =>
    node('li', `${game.title} · ${game.league} · ${dateTime(game.kickoff)}`)));
}

function evRank(row) {
  return -(number(row.calculation.net_ev_ratio) ?? (number(row.calculation.net_ev_percent)
    ?? number(row.display.net_ev?.replace('%', '')) ?? -Infinity) / 100);
}

function quoteRank(row) {
  if (ageSort) {
    const at = Date.parse(row.times?.state_changed_at || row.times?.confirmed_at || row.times?.source_at || row.times?.received_at);
    return Number.isFinite(at) ? at * (ageSort === 'newest' ? -1 : 1) : Infinity;
  }
  return evRank(row);
}

function resolvePinned(prior, matching, now, checked = snapshot.tracked_offers && snapshotPins.has(prior.id)) {
  if (upcomingView() && prior.upcoming) {
    if (!(Date.parse((matching || prior).kickoff) > now)) return null;
    const updated = matching && {...matching, upcoming: true};
    if (updated && !updated.eligibility_reason) return retainedCalculation(visibleQuote(updated, now), prior);
    // An exact pin that was requested and is missing cannot establish a live book.
    const source = updated || (checked ? {...prior, book_status: 'unobserved'} : prior);
    if (!updated && !checked) return visibleQuote(prior, now);
    return readableUpcoming(retainedCalculation(source, prior), now, prior);
  }
  let quote = matching && (matching.eligibility_reason ? matching : visibleQuote(matching, now));
  if (!quote && marketDeadline(prior) <= now) return null;
  if (!quote || quote.eligibility_reason) {
    const source = quote || prior;
    const showSaved = (!quote || !source.display.posted_odds) && prior.display.posted_odds;
    quote = {...source, upcoming_unranked: true, price_is_saved: Boolean(showSaved), pinned_display: true,
      saved_price_at: showSaved ? prior.saved_price_at || prior.times?.confirmed_at || prior.times?.source_at || prior.times?.received_at : null,
      ...(showSaved && {market_id: prior.market_id, pull_id: prior.pull_id, revision: prior.revision}),
      book_status: quote ? source.book_status : 'unobserved',
      eligibility_reason: source.eligibility_reason || 'current_offer_unavailable',
      posted: showSaved ? prior.posted : source.posted,
      display: {...source.display, posted_odds: showSaved || source.display.posted_odds,
        fair_odds: quote ? source.display.fair_odds : null, net_ev: null},
      calculation: {...source.calculation, status: 'unavailable', net_ev_ratio: null, net_ev_percent: null},
      liquidity: quote ? source.liquidity : unknownLiquidity(source.liquidity, 'current_offer_unavailable'),
      dashboard_depth: undefined,
    };
  }
  return retainedCalculation(quote, prior);
}

function retainedPosition(prior, candidate, tracked, now) {
  const venues = candidate ? [candidate, ...candidate.other_quotes] : [];
  const identity = venueOfferKey(prior);
  const available = new Map(venues.map(row => [venueOfferKey(row), row]));
  const quote = resolvePinned(prior, tracked.get(identity) || available.get(identity), now);
  if (!quote) return null;
  available.delete(identity);
  for (const earlier of prior.other_quotes || []) {
    const key = venueOfferKey(earlier);
    if (available.has(key)) {
      available.set(key, retainedCalculation(available.get(key), earlier));
    } else if (tracked.has(key)) {
      const refreshed = resolvePinned(earlier, tracked.get(key), now);
      if (refreshed) available.set(key, refreshed);
    }
  }
  return {...quote, other_quotes: [...available.values()]};
}

function stablePage(page, packet, now) {
  const protectedBets = new Set();
  if (!displayedRows.length) return {page, protectedBets};
  const ranked = rankedView();
  const active = document.activeElement;
  const activating = activation?.element.closest('tr[data-bet]');
  const priorSlots = [...rows.children];
  const priorByBet = new Map(displayedRows.map(row => [betKey(row), row]));
  const pageByBet = new Map(page.map(row => [betKey(row), row]));
  const tracked = new Map((packet.tracked_offers || []).map(row => [venueOfferKey(row), row]));
  const protectedSlots = new Map();
  for (const [index, element] of priorSlots.entries()) {
    const identity = element.dataset.bet;
    const prior = priorByBet.get(identity);
    if (prior && (element === activating || (ranked && (visibleDashboardRow(element) || element.contains(active) ||
        (inspector.open && selectedQuote && betKey(selectedQuote.row) === identity))))) {
      const candidate = pageByBet.get(identity);
      const retained = ranked ? retainedPosition(prior, candidate, tracked, now) : candidate || prior;
      if (!retained) continue;
      protectedSlots.set(index, retained);
      protectedBets.add(identity);
    }
  }
  if (!protectedSlots.size) return {page, protectedBets};
  const incoming = page.filter(row => !protectedBets.has(betKey(row)));
  const used = new Set([...protectedBets, ...incoming.map(betKey)]);
  const fillers = displayedRows.filter(row => !used.has(betKey(row)) &&
    !(upcomingView() && row.upcoming && Date.parse(row.kickoff) <= now));
  const length = Math.max(page.length, Math.max(...protectedSlots.keys()) + 1);
  return {protectedBets, page: Array.from({length}, (_, index) => {
    const candidate = protectedSlots.get(index) || incoming.shift();
    if (candidate) return candidate;
    const prior = fillers.shift();
    if (!prior) return null;
    return ranked ? retainedPosition(prior, null, tracked, now) : prior;
  }).filter(Boolean)};
}

function renderArrivals(packet, now) {
  if (!rankedView() || savedBoard()) {
    arrivalsPanel.hidden = true;
    return;
  }
  const fresh = new Map((packet.positive_offers || []).filter(row => marketDeadline(row) > now && !executionExpired(row, now))
    .map(row => [venueOfferKey(row), row]));
  if (arrivalsPacket !== packet && positiveOffers) {
    for (const key of arrivals.keys()) if (!fresh.has(key)) arrivals.delete(key);
    for (const [key, row] of fresh) if (!positiveOffers.has(key)) {
      arrivals.delete(key);
      arrivals.set(key, row);
    }
    while (arrivals.size > 4) arrivals.delete(arrivals.keys().next().value);
  }
  arrivalsPacket = packet;
  positiveOffers = fresh;

  const existing = new Map([...arrivalsList.querySelectorAll('button')].map(button => [button.dataset.arrival, button]));
  const activeArrival = activation?.element.dataset.arrival;
  const buttons = [];
  for (const [key] of [...arrivals].reverse()) {
    const candidate = fresh.get(key);
    const row = candidate && !scopeNeedsRecheck(candidate) ? candidate : null;
    if (!row && key !== activeArrival) continue;
    const button = existing.get(key) || evidenceButton(row, '');
    if (row) {
      activationOffers.set(button, row);
      button.dataset.exactQuote = exactKey(row);
    }
    button.dataset.arrival = key;
    const label = row ? `${bet(row)} · ${bookName(row.venue)} · ${ev(row)}` : 'Last seen';
    if (button.textContent !== label) button.textContent = label;
    buttons.push(button);
  }
  if (activeArrival && !buttons.includes(activation.element)) {
    activation.element.textContent = 'Last seen';
    buttons.push(activation.element);
  }
  arrivalsPanel.hidden = !buttons.length;
  if (buttons.length !== arrivalsList.children.length || buttons.some((button, i) => arrivalsList.children[i] !== button)) {
    for (const child of [...arrivalsList.children]) if (!buttons.includes(child)) child.remove();
    for (const [index, button] of buttons.entries()) {
      if (arrivalsList.children[index] !== button && button !== activation?.element) {
        arrivalsList.insertBefore(button, arrivalsList.children[index] || null);
      }
    }
  }
}

function followAgainstVenueZero() {
  if (!matchesVenueBookScope(confirmedVenueBooks)) return null;
  return followVenueZero(followed, confirmedVenueBooks);
}

function renderFollow() {
  const state = followed;
  if (!state) return;
  clearTimeout(state.timer);
  if (!state.result) {
    delete followCurrent.dataset.currentExact;
    followCurrent.textContent = state.error || 'Checking current offer…';
    return;
  }
  const now = dashboardClock.now();
  const {quote, depth, until, hasPrice, capacity, reason} = followPreview(state, now, followAgainstVenueZero());
  if (reason || state.error) delete followCurrent.dataset.currentExact;
  else {
    const exact = exactKey(quote);
    if (followCurrent.dataset.currentExact !== exact) followCurrent.dataset.currentExact = exact;
  }
  const numericEV = percent(quote?.calculation?.net_ev_percent);
  const value = state.error ? 'Live EV unavailable' : reason ? eligibilityLabel(reason) : `${numericEV} EV`;
  const priceClock = quote?.times?.source_at || quote?.times?.received_at;
  const confirmed = quote?.times?.confirmed_at;
  const limit = quote?.eligible_until_reason || depth.valid_until_reason;
  const interrupted = ['native_book_gap', 'native_book_confirmation_expired'].includes(reason);
  const lastEV = quote?.last_calculation?.net_ev_percent ?? state.lastEV;
  const lastCalculation = evidenceClock(quote?.last_calculation?.calculated_at || state.lastEVAt);
  const dated = number(lastEV) !== null && [`${percent(lastEV)} last calculated EV`, lastCalculation].filter(Boolean).join(' · ');
  const saved = state.error && state.priced;
  const compared = saved || (hasPrice && quote);
  const reference = compared?.reference;
  const sportsbook = referencePrice(reference);
  const fair = reference?.fair_odds;
  const referenceStatus = !reason && quote?.reference_status === 'last_known' ? lastKnownSportsbookEV : null;
  const prices = [sportsbook && `${bookName(reference.book)} ${sportsbook}`, fair ? `${saved ? 'Saved fair' : 'Fair'} ${fair}` : 'Fair odds unavailable'].filter(Boolean);
  const text = (saved ? [`Saved ${venuePrice(saved)}`, ...prices, value, dated] :
    hasPrice ? [`${interrupted ? 'Last observed' : 'Current'} ${venuePrice(quote)}`, value,
      referenceStatus, ...prices,
      (interrupted || ['reference_withdrawn', 'reference_revision_changed'].includes(reason)) && dated,
      !reason && `${cash.format(capacity)} at posted odds or better`,
      priceClock && `${quote.times.source_at ? 'Venue price' : 'Venue receipt'} ${evidenceClock(priceClock)}`,
      confirmed && `Venue confirmed ${evidenceClock(confirmed)}`,
      quote.reference_as_of && `Sportsbook price ${evidenceClock(quote.reference_as_of)}`,
      quote.reference_checked_at && `Sportsbook checked ${evidenceClock(quote.reference_checked_at)}`,
      limit && `limited by ${readable(limit)}`]
      : [`Current offer · ${value}`, limit && `limited by ${readable(limit)}`]).concat(state.error || []).filter(Boolean).join(' · ');
  if (followCurrent.textContent !== text) followCurrent.textContent = text;
  if (!closed && !document.hidden && until > now) state.timer = setTimeout(renderFollow, Math.ceil(until - now));
}

async function refreshFollow() {
  const state = followed;
  if (!state || closed || document.hidden) return;
  if (state.attempt) { state.pending = true; return; }
  const attempt = new AbortController();
  state.attempt = attempt;
  state.pending = false;
  const signal = AbortSignal.any([state.controller.signal, attempt.signal, AbortSignal.timeout(12000)]);
  let started = performance.now();
  const read = (query, anchor) => fetch('/api/research/dashboard-liquidity', {
    method: 'POST', headers: {'Content-Type': 'application/json'}, cache: 'no-store', signal,
    body: JSON.stringify({...query, amount: state.thresholds.min_depth_usd, follow: true, ...(anchor && {follow_anchor: anchor})}),
  });
  try {
    let response = await read(state.query, state.anchor);
    let packet = await response.json();
    if (followed !== state || attempt.signal.aborted || document.hidden) return;
    if (state.anchor && !response.ok && packet.reason === 'dashboard_follow_anchor_expired') {
      const latest = state.verified;
      state.query = latest ? quoteQuery(latest) : state.originalQuery;
      state.anchor = undefined;
      started = performance.now();
      response = await read(state.query);
      packet = await response.json();
    }
    if (followed !== state || attempt.signal.aborted || document.hidden) return;
    if (!response.ok) throw Error('Stored offer unavailable');
    if (!adoptFollow(state, packet)) return;
    dashboardClock.observe(packet.read_at, started, packet.pre_read_ms);
    if (followAgainstVenueZero()?.order > 0 && snapshot) {
      renderVenueBooks(snapshot.venue_books);
      if (supportsFocusedUpdates()) refreshFocused();
      else requestRefresh();
    }
    renderFollow();
  } catch {
    if (followed !== state || attempt.signal.aborted || document.hidden) return;
    state.error = 'Could not read the latest offer';
    renderFollow();
  } finally {
    if (state.attempt === attempt) {
      state.attempt = undefined;
      if (followed === state && state.pending) refreshFollow();
    }
  }
}

function cancelFollowRead() {
  if (!followed) return;
  followed.attempt?.abort();
  followed.attempt = undefined;
  followed.pending = false;
}

function quoteQuery(row) {
  return {market_id: row.market_id, pull_id: row.pull_id, offer_id: row.id, revision: row.revision};
}

function stopFollowing() {
  if (!followed) return;
  followed.controller.abort();
  clearTimeout(followed.timer);
  if (followed.exportUrl) URL.revokeObjectURL(followed.exportUrl);
  followExport.removeAttribute('href');
  delete followCurrent.dataset.currentExact;
  followed = undefined;
  followPanel.hidden = true;
  inspectorFollow.textContent = 'Follow exact offer';
}

async function followOffer(row, thresholds = requestedThresholds) {
  if (followed?.identity === instrumentKey(row)) return;
  stopFollowing();
  const originalQuery = quoteQuery(row);
  const state = {identity: instrumentKey(row), query: originalQuery, originalQuery, row,
    instrument: {league: row.league, family: row.family, kickoff: row.kickoff},
    thresholds: {...thresholds}, controller: new AbortController()};
  followed = state;
  if (selectedQuote && instrumentKey(selectedQuote.row) === state.identity) inspectorFollow.textContent = 'Following';
  const observed = row.times?.confirmed_at || row.times?.source_at || row.times?.received_at;
  followOriginal.replaceChildren(node('strong', `${bet(row)} · ${bookName(row.venue)} · ${row.game}`),
    node('p', `Original ${venuePrice(row)} · ${ev(row)} · ${evidenceClock(observed)}`));
  followPanel.hidden = false;
  followExport.href = '/api/research/market-export?' + new URLSearchParams(originalQuery);
  renderFollow();
  watchUpdates();
  try {
    const signal = AbortSignal.any([state.controller.signal, AbortSignal.timeout(12000)]);
    const response = await fetch(followExport.href, {signal, cache: 'no-store'});
    if (!response.ok) throw Error('Original export unavailable');
    const blob = await response.blob();
    if (followed !== state) return;
    state.exportUrl = URL.createObjectURL(blob);
    followExport.href = state.exportUrl;
    state.anchor ||= response.headers.get('X-Predict-Quote-Follow');
  } catch { /* The direct exact export link remains available when the read can be retried. */ }
  await refreshFollow();
}

unfollow.onclick = () => {
  stopFollowing();
  watchUpdates();
  reload.focus({preventScroll: true});
};
inspectorFollow.onclick = () => { if (selectedQuote) followOffer(selectedQuote.row); };

function reconcileRows(groups, rankedOrder, protectedBets) {
  const byBet = new Map(groups.map(row => [betKey(row), row]));
  const ordered = groups.length === rankedOrder.length && groups.every((row, index) =>
    venueOfferKey(row) === venueOfferKey(rankedOrder[index]));
  const hasLive = !rankedView() || (!savedBoard() && groups.some(row => !row.last_seen && !needsRecheck(row)));
  const evOrder = hasLive && ordered && !ageSort && rankedView() ? 'descending' : 'none';
  const ageOrder = hasLive && ordered && ageSort ? (ageSort === 'newest' ? 'ascending' : 'descending') : 'none';
  if (evHeading.getAttribute('aria-sort') !== evOrder) evHeading.setAttribute('aria-sort', evOrder);
  if (ageHeading.getAttribute('aria-sort') !== ageOrder) ageHeading.setAttribute('aria-sort', ageOrder);

  const existing = new Map([...rows.children].map(row => [row.dataset.bet, row]));
  for (const [key, element] of existing) if (!byBet.has(key)) element.remove();
  let nextRow = null;
  for (const row of [...groups].reverse()) {
    const key = betKey(row);
    const signature = JSON.stringify([row, ...[row, ...row.other_quotes].map(quote =>
      [savedLiveRow(quote), quoteStatus(quote), executionExpired(quote)])]);
    const previousRow = existing.get(key);
    let element = previousRow;
    if (!previousRow || renderedQuotes.get(previousRow) !== signature) {
      const priorAlternates = new Set([...previousRow?.querySelectorAll('[data-last-seen]') || []]
        .map(item => item.dataset.lastSeen));
      const expanded = previousRow?.querySelector('details[open]') ||
        row.other_quotes.some(quote => quote.last_seen && !priorAlternates.has(focusKey(quote)));
      const replacement = offerRow(row, Boolean(expanded));
      if (element && (rankedView() || protectedBets.has(key))) updateOfferRow(element, replacement);
      else {
        element = replacement;
        if (previousRow) {
          previousRow.replaceWith(element);
        }
      }
      renderedQuotes.set(element, signature);
    }
    if (!protectedBets.has(key) && (element.parentElement !== rows || element.nextElementSibling !== nextRow)) {
      rows.insertBefore(element, nextRow);
    }
    element.toggleAttribute('data-selected', Boolean(selectedQuote && betKey(selectedQuote.row) === key));
    nextRow = element;
  }
}

function venueBookScope() {
  return {sport: field('sport').value || null, family: field('family').value || null, horizon_seconds: 86400};
}

function matchesVenueBookScope(summary) {
  return Object.entries(venueBookScope()).every(([key, value]) => summary?.scope?.[key] === value);
}

function validVenueBookSummary(packet) {
  const summary = packet.confirmed_venue_books;
  return matchesVenueBookScope(summary) && Number.isFinite(Date.parse(summary.read_at)) &&
    compareReadTimes(summary.read_at, packet.read_at) === 0 && Array.isArray(summary.venues);
}

function adoptVenueBookSummary(packet) {
  if (!validVenueBookSummary(packet)) return;
  const summary = packet.confirmed_venue_books;
  if (!matchesVenueBookScope(confirmedVenueBooks) || compareReadTimes(summary.read_at, confirmedVenueBooks.read_at) >= 0) {
    confirmedVenueBooks = summary;
  }
}

function renderVenueBooks(venues = []) {
  const evidence = matchesVenueBookScope(confirmedVenueBooks) ? confirmedVenueBooks : undefined;
  const confirmed = new Map(evidence?.venues.map(entry => [entry.venue, entry]));
  const details = new Map(venues.map(entry => [entry.venue, entry]));
  const names = [...new Set([...details.keys(), ...confirmed.keys()])];
  venueBooks.hidden = names.length === 0;
  const followProof = followAgainstVenueZero();
  const summary = names.map(venue => {
    const {expiries = [], access = {}, known_markets: known,
      last_priced_book_received_at: depthReceived} = details.get(venue) || {};
    const current = confirmed.get(venue);
    let count, previousCount;
    if (current) {
      const newerExactProof = followProof?.venue === venue && followProof.order > 0;
      if (!newerExactProof) count = current.confirmed_priced_markets;
      else previousCount = `Stored price count was ${current.confirmed_priced_markets} at ${evidenceClock(evidence.read_at)}`;
    } else if (!evidence) {
      // Only a committed scoped count can assert a checked zero.
      count = expiries.reduce((total, bucket) => total + bucket.count, 0) || undefined;
    }
    const feed = access.activity;
    const streamGap = feed?.last_stream_gap_at && (!feed.last_stream_response_at ||
      Date.parse(feed.last_stream_gap_at) >= Date.parse(feed.last_stream_response_at));
    const health = access.collection === 'source_paused' ? 'Paused'
      : access.collection === 'collection_stopped' ? 'Collection stopped'
      : access.reason === 'prophetx_production_affiliate_key_and_tournament_ids_required' ||
        access.reason === 'prophetx_market_data_entitlement_denied' ? 'Access needed'
        : access.reason ? readable(access.reason) : streamGap ? 'Stream interrupted'
          : feed?.last_response_at ? null : 'Collection status unreported';
    return {venue, count, authoritative: Boolean(current), previousCount, known, health,
      feedResponse: feed?.last_response_at, depthReceived};
  });
  const presentation = JSON.stringify(summary);
  if (presentation !== venuePresentation) {
    venuePresentation = presentation;
    const focused = venueList.contains(document.activeElement) ? document.activeElement.closest('li')?.dataset.venue : null;
    venueList.replaceChildren(...summary.map(({venue, count, authoritative, previousCount, known, health, feedResponse, depthReceived}) => {
      const item = node('li');
      item.dataset.venue = venue;
      const state = node('span', count === undefined ? 'Checking stored price count'
        : `${count.toLocaleString()} ${count === 1 ? 'market' : 'markets'} with a stored price`, 'dashboard-venue-price-count');
      if (authoritative && count !== undefined) state.dataset.confirmedCount = count;
      if (previousCount) state.title = previousCount;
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
      if (known !== undefined) item.append(node('span', `${known.toLocaleString()} ${known === 1 ? 'market' : 'markets'} tracked`));
      if (health) item.append(node('span', health));
      if (feedResponse) item.append(historicalClock('Last feed response', feedResponse));
      if (depthReceived) item.append(historicalClock('Last saved priced book received', depthReceived));
      return item;
    }));
    if (focused) [...venueList.children].find(item => item.dataset.venue === focused)?.querySelector('button')?.focus({preventScroll: true});
  }
}

function renderSnapshotClock(packet) {
  const at = packet?.snapshot_built_at || packet?.read_at;
  savedAsOf.hidden = !Number.isFinite(Date.parse(at));
  if (savedAsOf.hidden) return;
  savedAsOf.dataset.state = savedBoard() ? 'saved' : 'checked';
  snapshotLabel.textContent = savedView() ? 'Snapshot read' : savedBoard() ? 'Last saved board'
    : packet?.snapshot_built_at ? 'Board snapshot built' : 'Board read';
  snapshotTime.dateTime = at;
  snapshotTime.title = evidenceClock(at);
  snapshotTime.textContent = dateTime(at);
}

function renderBoardCoverage(packet) {
  const priced = packet?.valuation_coverage?.priced;
  const recheck = packet?.valuation_coverage?.execution_recheck || 0;
  boardCoverage.hidden = !priced;
  if (boardCoverage.hidden) return;
  const review = recheck ? ` · ${recheck.toLocaleString()} ${recheck === 1 ? 'needs' : 'need'} a venue recheck` : '';
  boardCoverage.textContent = `At board check · ${priced.toLocaleString()} priced offers reviewed${review}`;
}

function showBoardStatus(message, state = 'checked') {
  status.dataset.state = state;
  loadingBoard.hidden = Boolean(snapshot) || !['loading', 'preparing'].includes(state);
  if (status.textContent !== message) status.textContent = message;
}

function render(packet) {
  const visible = visibleRowPosition(rows);
  renderVenueBooks(packet.venue_books);
  renderFollow();
  showAppliedFilters(packet.filters || requestedThresholds);
  renderSnapshotClock(packet);
  renderBoardCoverage(packet);
  const now = dashboardClock.now();
  const ranked = rankedView();
  const page = packet.rows.flatMap(group => {
    const quotes = [group, ...(group.other_quotes || [])].map(row => visibleQuote(row, now)).filter(Boolean);
    if (!quotes.length) return [];
    if (ranked) quotes.sort((a, b) => verificationRank(a, now) - verificationRank(b, now) ||
      Number(Boolean(a.last_seen)) - Number(Boolean(b.last_seen)) || (a.last_seen
      ? Date.parse(b.last_seen.stopped_at) - Date.parse(a.last_seen.stopped_at) : evRank(a) - evRank(b)));
    const [first, ...other_quotes] = quotes;
    return [{...first, other_quotes}];
  });
  if (ranked) page.sort((a, b) => verificationRank(a, now) - verificationRank(b, now) ||
    Number(Boolean(a.last_seen)) - Number(Boolean(b.last_seen)) ||
    (a.last_seen ? 0 : quoteRank(a) - quoteRank(b)));
  const {page: currentRows, protectedBets} = stablePage(page, packet, now);
  displayedRows = currentRows;
  const rankedHere = currentRows.filter(row => !row.last_seen && !row.upcoming_unranked &&
    ['positive', 'negative', 'zero'].includes(row.calculation.status));
  const rechecks = rankedHere.filter(row => needsRecheck(row, now)).length;
  rankedCount.hidden = !ranked || savedBoard() || !rankedHere.length;
  referenceEstimate.hidden = rankedCount.hidden || rankedHere.length === rechecks;
  if (!rankedCount.hidden) {
    const count = `${rankedHere.length - rechecks} ranked`;
    const recheck = rechecks ? ` · ${rechecks} ${rechecks === 1 ? 'needs' : 'need'} recheck` : '';
    rankedCount.textContent = count + recheck;
    rankedCount.title = `${count} on this page${recheck}`;
  }
  const needSlate = upcomingView() && !currentRows.length && packet.scheduled_games?.some(game => Date.parse(game.kickoff) > now);
  renderSchedule(needSlate ? packet.scheduled_games : packet.schedule_only, needSlate);
  renderArrivals(packet, now);
  const focused = document.activeElement;
  const focusedBet = focused?.closest('[data-bet]')?.dataset.bet;
  if (!savedView() && packet.offset === offset) {
    const quotes = currentRows.flatMap(row => [row, ...row.other_quotes]);
    rememberRemoved(ranked ? quotes : quotes.filter(row => current(row) && !quoteStatus(row)));
  }
  else updateInspectorStatus();
  reconcileRows(currentRows, page, protectedBets);
  compareSelectedVenues();
  openSnapshot.hidden = !ranked || Boolean(currentRows.length) || needSlate;
  table.hidden = !currentRows.length;
  feeNote.hidden = savedView() || savedBoard() || !currentRows.some(row => !row.last_seen && row.calculation.net_ev_percent != null && row.liquidity?.fee_mode?.enabled === false);
  if (focusedBet && document.activeElement !== focused) {
    const refreshed = dashboardRow(focusedBet);
    const control = focused.dataset.focusKey ? rowButton(focused.dataset.focusKey, savedView() ? focused.dataset.exactQuote : null) : refreshed?.querySelector('summary');
    const saved = recentButton(focused.dataset.exactQuote);
    (control || refreshed?.querySelector('button') || (saved && (recent.open ? saved : recent.querySelector('summary'))) || reload).focus({preventScroll: true});
  }
  const noLive = ranked && currentRows.length && currentRows.every(row => row.last_seen);
  const onlyUnranked = upcomingView() && currentRows.length && currentRows.every(row => row.upcoming_unranked);
  const allRecheck = rankedHere.length && rankedHere.length === rechecks;
  const message = noLive && page.length ? 'No ranked live offers. Showing last-seen quotes.'
    : allRecheck ? 'Stored prices need a venue recheck before the size or EV can be used.'
    : dashboardState(packet, page.length && !(onlyUnranked && packet.live_total === 0));
  if (!boardReadFailed) {
    if (delayedSnapshot(packet, now)) showBoardStatus('Odds refresh is delayed. Showing the last saved board.', 'saved');
    else if (failedSports.size) showBoardStatus(`Live updates delayed for ${[...failedSports.keys()].join(', ')}. Those quotes need a recheck.`, 'saved');
    else showBoardStatus(message);
  }
  pages.hidden = !currentRows.length && !offset;
  previous.hidden = next.hidden = !offset && !packet.landing_sampled && packet.total <= pageSize();
  const pageStatus = byId('dashboard-page');
  const range = page.length ? `${packet.offset + 1}–${packet.offset + page.length}` +
    (packet.landing_sampled ? ' upcoming bets' : ` of ${packet.total} bets`) : 'No ranked bets on this page';
  if (pageStatus.textContent !== range) pageStatus.textContent = range;
  previous.disabled = (!ranked && Boolean(read)) || offset === 0;
  next.disabled = (!ranked && Boolean(read)) || (!packet.landing_sampled && offset + pageSize() >= packet.total);
  const cameFromHistory = Boolean(returnQuotePosition);
  if (returnQuotePosition) {
    restoreQuotePosition(returnQuotePosition);
    returnQuotePosition = undefined;
  } else if (showFilteredResults) {
    showFilteredResults = false;
    showPhoneResults(currentRows.length ? table : status);
  } else if (visible) {
    adjustViewport(visible.top, dashboardRow(visible.bet), visible.y);
  }
  restoreDashboardWindow(cameFromHistory);
}

function schedule(delay = 30000) {
  clearTimeout(refreshTimer);
  if (closed || document.hidden) return;
  refreshTimer = setTimeout(refreshCommitted, delay);
}

function scheduleDisplay() {
  clearTimeout(displayTimer);
  if (closed || document.hidden || !snapshot) return;
  const now = dashboardClock.now();
  const quotes = [...snapshot.rows.flatMap(row => [row, ...(row.other_quotes || [])]),
    ...(snapshot.tracked_offers || []), ...(snapshot.positive_offers || [])];
  const lifecycle = [...quotes.map(marketDeadline),
    ...(snapshot.scheduled_games || []).map(game => Date.parse(game.kickoff)),
    ...(confirmedVenueBooks?.venues || []).map(venue => Date.parse(venue.next_expiry_at))];
  const displayOnly = [Date.parse(snapshot.snapshot_valid_until), ...quotes.flatMap(row =>
    [Date.parse(row.last_seen?.expires_at), Date.parse(row.execution_valid_until)])];
  const deadline = Math.min(...[...lifecycle, ...displayOnly].filter(at => at > now));
  if (!Number.isFinite(deadline)) return;
  displayTimer = setTimeout(() => {
    if (deadline <= dashboardClock.now()) {
      render(snapshot);
      if (!snapshot.snapshot_built_at && lifecycle.includes(deadline)) requestRefresh();
    }
    scheduleDisplay();
  }, Math.ceil(deadline - now));
}

function requestRefresh() {
  if (closed || document.hidden) return;
  if (read) refreshAfterRead = true;
  else refresh();
}

function refreshCommitted(focused = false) {
  cancelUpdateBatch();
  if (closed || document.hidden) return;
  selectedQuote?.follow?.dispatchEvent(new Event('refresh'));
  refreshFollow();
  if (focused && supportsFocusedUpdates()) refreshFocused();
  else requestRefresh();
}

function supportsFocusedUpdates() {
  return Boolean(snapshot?.focused_updates && rankedView());
}

function dashboardParams() {
  const params = {limit: pageSize(), offset};
  for (const name of filterNames) if (field(name).value) params[name] = field(name).value;
  if (upcomingView()) params.view = 'upcoming';
  if (gameSearch) params.search = gameSearch;
  if (ageSort) params.sort = ageSort;
  if (rankedView()) for (const name of thresholdNames) {
    if (requestedThresholds[name] !== liveDefaults[name]) params[name] = requestedThresholds[name];
  }
  return params;
}

function focusedPins(reconciliation) {
  const visible = new Set([...rows.children].filter(visibleDashboardRow).map(element => element.dataset.bet));
  const activeRow = document.activeElement?.closest('tr[data-bet]')?.dataset.bet;
  if (activeRow) visible.add(activeRow);
  const ordered = [
    ...displayedRows.filter(row => visible.has(betKey(row))),
    ...(reconciliation?.rows || []),
    ...displayedRows.filter(row => !visible.has(betKey(row))),
  ];
  const pins = new Set();
  for (const row of ordered) for (const offer of [row, ...(row.other_quotes || [])]) {
    if (/^[0-9a-f]{64}$/.test(offer.id)) pins.add(offer.id);
    if (pins.size === 100) return pins;
  }
  return pins;
}

function adoptFocused(packet, pins, started, reconciliation) {
  if (!packet.update_scope) boardReadFailed = false;
  adoptVenueBookSummary(packet);
  const merged = mergeCommittedOffers(snapshot, packet, {
    pins, snapshotPins, reconciliation, displayedRows, now: dashboardClock.now(), resolvePinned,
  });
  snapshot = merged.snapshot;
  snapshotPins = merged.snapshotPins;
  focusedReadAt = packet.read_at;
  focusedReadSport = packet.update_scope?.sport;
  if (!dashboardClock.observe(packet.served_at || packet.read_at, started,
    packet.served_at ? 0 : packet.pre_read_ms)) render(snapshot);
  scheduleDisplay();
}

function queueFocusedSports(sports) {
  const sport = field('sport').value;
  const allowed = sport ? [sport] : [...field('sport').options].map(option => option.value).filter(Boolean);
  for (const value of sports || allowed) if (allowed.includes(value)) pendingSports.add(value);
}

function splitFocusedScope(scope, filters) {
  for (const name of ['family', 'venue']) {
    if (scope[name] || filters[name]) continue;
    const options = [...field(name).options].map(option => option.value).filter(Boolean);
    return options.map(value => ({...scope, [name]: value}));
  }
  return [...'0123456789abcdef'].map(value => ({...scope, prefix: (scope.prefix || '') + value}));
}

async function readFocusedScope(updateScope, filters, pins, controller, adopt) {
  controller.signal.throwIfAborted();
  const id = JSON.stringify([filters.family, filters.venue, updateScope]);
  if (updateScope && splitScopes.has(id)) {
    let complete = true;
    for (const child of splitScopes.get(id)) {
      if (!await readFocusedScope(child, filters, pins, controller, adopt)) complete = false;
    }
    return complete;
  }
  const bounds = Object.fromEntries(Object.entries(updateScope || {}).map(([name, value]) => ['update_' + name, value]));
  const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(5000)]);
  const started = performance.now();
  let packet;
  try {
    packet = await get('/api/research/dashboard-live', {...filters, ...bounds, ...(pins.size && {pins: [...pins].join(',')})}, signal);
  } catch (error) {
    if (error.status !== 409 || !updateScope || updateScope.prefix?.length === 64) throw error;
    splitScopes.set(id, splitFocusedScope(updateScope, filters));
    return readFocusedScope(updateScope, filters, pins, controller, adopt);
  }
  if (updateScope && (!packet.update_scope || Object.entries(updateScope).some(([key, value]) => packet.update_scope[key] !== value))) {
    throw Error('Unexpected Dashboard update scope');
  }
  return adopt(packet, started);
}

function retryFocusedSport(sport, error) {
  const requested = Number(error?.retryAfter) * 1000;
  const previous = failedSports.get(sport);
  const backoff = Math.min(maxUpdatesDelay, (previous?.delay || 500) * 2) + Math.random() * focusedBatchDelay;
  const delay = Math.min(maxUpdatesDelay, Math.max(backoff, requested || 0));
  failedSports.set(sport, {at: performance.now() + delay, delay});
  pendingSports.add(sport);
  if (!previous) render(snapshot);
}

function scheduleScopedRetry() {
  if (!supportsFocusedUpdates() || document.hidden || closed) return;
  const at = Math.min(...[...pendingSports].map(sport => failedSports.get(sport)?.at ?? -Infinity));
  const delay = at - performance.now();
  if (delay === Infinity) return;
  if (delay <= 0) refreshFocused();
  else scopedRetry = setTimeout(refreshFocused, Math.ceil(delay));
}

async function refreshFocused(retry = false) {
  if (focusedRetry !== undefined) return;
  if (focusedRead) { focusedAgain = true; return; }
  clearTimeout(scopedRetry);
  scopedRetry = undefined;
  const controller = new AbortController();
  focusedRead = controller;
  const key = snapshotKey;
  const reconciliation = fullReconciliation;
  const pins = focusedPins(reconciliation);
  const {limit, offset, sort, ...scope} = dashboardParams();
  const scoped = snapshot.focused_scopes;
  const ownsRead = () => focusedRead === controller && !closed && !document.hidden && snapshotKey === key;
  try {
    const adopt = (packet, started) => {
      if (!ownsRead()) return false;
      if (!Number.isFinite(Date.parse(packet.read_at)) || !Array.isArray(packet.tracked_offers) || !Array.isArray(packet.positive_offers) ||
          (packet.confirmed_venue_books && !validVenueBookSummary(packet))) {
        throw Error('Stored live offers unavailable');
      }
      if (compareReadTimes(packet.read_at, snapshot.read_at) < 0 || compareReadTimes(packet.read_at, focusedReadAt) < 0) return false;
      const reconcile = reconciliation && reconciliation === fullReconciliation ? reconciliation : undefined;
      if (reconcile) fullReconciliation = undefined;
      adoptFocused(packet, pins, started, reconcile);
      return true;
    };
    if (scoped) {
      if (!pendingSports.size) queueFocusedSports(reconciliation?.snapshot_built_at && focusedReadSport
        ? [focusedReadSport] : undefined);
      // A notification received during this turn stays queued for the next
      // snapshot, including a second invalidation of the same sport.
      const turn = [...pendingSports];
      for (const sport of turn) {
        if (!ownsRead()) return;
        if (failedSports.get(sport)?.at > performance.now()) continue;
        pendingSports.delete(sport);
        try {
          const complete = await readFocusedScope({sport}, scope, pins, controller, adopt);
          if (!ownsRead()) return;
          // A split sport stays unverified until every child was accepted.
          if (complete && failedSports.delete(sport)) render(snapshot);
          else if (!complete && failedSports.has(sport)) retryFocusedSport(sport);
        } catch (error) {
          if (!ownsRead()) return;
          retryFocusedSport(sport, error);
        }
      }
    } else {
      await readFocusedScope(null, scope, pins, controller, adopt);
    }
  } catch (error) {
    if (!ownsRead()) return;
    if (snapshot && !boardReadFailed) {
      boardReadFailed = true;
      showBoardStatus('Live offers could not be checked. Showing the last successful read.', 'saved');
      render(snapshot);
    }
    if (error.status === 503 && !retry) {
      focusedAgain = false;
      focusedRetry = setTimeout(() => {
        focusedRetry = undefined;
        if (supportsFocusedUpdates()) refreshFocused(true);
      }, 1000);
    } else requestRefresh();
  } finally {
    if (focusedRead === controller) {
      focusedRead = undefined;
      const again = focusedAgain;
      focusedAgain = false;
      if (scoped && pendingSports.size) scheduleScopedRetry();
      else if (again && (!scoped || fullReconciliation) && focusedRetry === undefined && supportsFocusedUpdates() && !closed && !document.hidden) refreshFocused();
    }
  }
}

function stopFocusedRead() {
  clearTimeout(focusedRetry);
  focusedRetry = undefined;
  clearTimeout(scopedRetry);
  scopedRetry = undefined;
  focusedRead?.abort();
  focusedRead = undefined;
  focusedAgain = false;
  pendingSports.clear();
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
  stopFocusedRead();
  cancelFollowRead();
}

function watchUpdates() {
  stopUpdates();
  connectUpdates();
}

function connectUpdates(resume = false) {
  if (closed || document.hidden || typeof EventSource === 'undefined') return;
  const query = new URLSearchParams();
  if (!followed) for (const name of ['sport', 'family']) if (field(name).value) query.set(name, field(name).value);
  const stream = new EventSource('/api/research/dashboard-updates?' + query);
  updates = stream;
  let established = false;
  stream.onopen = () => { established = true; };
  stream.onmessage = event => {
    if (updates !== stream) return;
    updatesDelay = initialUpdatesDelay;
    let notice;
    try { notice = JSON.parse(event.data); } catch {}
    if (notice) established = true;
    const resumed = notice?.resumed || (resume && notice?.ready);
    if (notice?.ready) resume = false;
    const ready = notice?.ready && !notice.sport;
    if ((ready || resumed) && !snapshot) return;
    const recovery = ready && snapshot?.snapshot_built_at;
    if (recovery && !resumed && !failedSports.size) return;
    if (snapshotWaiting) return;
    if (snapshot?.focused_scopes) {
      if (resumed) queueFocusedSports();
      else queueFocusedSports(recovery ? failedSports.keys() : notice?.sports || (notice?.sport ? [notice.sport] : undefined));
    }
    // Start a fixed window so sustained notices cannot postpone the next read.
    if (updateBatchTimer === undefined) {
      updateBatchTimer = setTimeout(() => refreshCommitted(true), supportsFocusedUpdates() ? focusedBatchDelay : updateBatchDelay);
    }
  };
  stream.onerror = () => {
    if (updates !== stream) return;
    // HTTP errors can close EventSource permanently. Own one retry path also for network errors.
    stream.close();
    updates = undefined;
    connectionEpoch++;
    cancelUpdateBatch();
    stopFocusedRead();
    cancelFollowRead();
    if (closed || document.hidden) return;
    updatesRetryTimer = setTimeout(() => connectUpdates(resume || established), updatesDelay);
    updatesDelay = Math.min(updatesDelay * 2, maxUpdatesDelay);
  };
}

async function get(path, params, signal, knownVersion) {
  const headers = knownVersion ? {'If-None-Match': `"${knownVersion}"`} : {};
  const response = await fetch(path + '?' + new URLSearchParams(params), {cache: 'no-store', signal, headers});
  if (response.status === 304) return null;
  if (!response.ok) throw Object.assign(Error('Stored prices unavailable'), {
    status: response.status, retryAfter: response.headers.get('Retry-After'),
  });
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
    if (coverageRead !== controller || !coverageVisible()) return;
    renderCoverage(packet, scope);
    const asOf = Number.isFinite(Date.parse(packet.read_at)) ? `Last successful read ${dateTime(packet.read_at)}.`
      : 'Last successful read time unavailable.';
    lastCoverage = {scope, asOf, packet};
    coverageStatus.textContent = asOf;
  } catch (error) {
    if (coverageRead !== controller || !coverageVisible()) return;
    const failure = error.name === 'TimeoutError' ? 'Coverage request timed out.' : 'Coverage could not be read.';
    coverageStatus.textContent = `${failure} ${prior ? `Showing saved coverage. ${prior.asOf} ` : ''}Refresh coverage to retry.`;
  } finally {
    if (coverageRead === controller) {
      coverageRead = undefined;
      coverageRefresh.disabled = false;
    }
  }
}

async function refresh(resetOrder = false, manual = false) {
  read?.abort();
  const controller = new AbortController();
  read = controller;
  const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(12000)]);
  const epoch = connectionEpoch;
  const keepControls = rankedView() && snapshot;
  reload.disabled = retry.disabled = !keepControls || manual;
  if (!keepControls) previous.disabled = next.disabled = true;
  const broad = savedView();
  const params = dashboardParams();
  const matchingSnapshot = snapshot && snapshotKey === JSON.stringify(params);
  const hasPrebuiltPage = matchingSnapshot && Boolean(snapshot.snapshot_built_at);
  const pins = new Set();
  if (!hasPrebuiltPage && !resetOrder && rankedView()) {
    const controls = [...rows.querySelectorAll('details[open] [data-focus-key]')];
    const offers = [...controls.map(control => activationOffers.get(control)), ...displayedRows];
    for (const row of offers) {
      if (row && /^[0-9a-f]{64}$/.test(row.id)) pins.add(row.id);
      if (pins.size === 100) break;
    }
  }
  let retryDelay;
  const currentRequest = () => read === controller && !closed &&
    !(matchingSnapshot && snapshot.focused_updates && epoch !== connectionEpoch);
  if (!snapshot && (!boardReadFailed || resetOrder)) {
    showBoardStatus(broad ? 'Reading latest saved snapshot…' : 'Reading odds snapshot…', 'loading');
  }
  try {
    let requestStarted = performance.now();
    const live = rankedView() ? {live: '1', ...(pins.size && {pins: [...pins].join(',')})} : {};
    const knownVersion = !manual && hasPrebuiltPage && !savedBoard() ? snapshot.snapshot_version : undefined;
    let packet = await get('/api/research/dashboard', {...params, ...live}, signal, knownVersion);
    const observeClock = () => packet.snapshot_built_at
      ? dashboardClock.observe(packet.served_at, requestStarted)
      : dashboardClock.observe(packet.read_at, requestStarted, packet.pre_read_ms);
    if (!currentRequest() || !packet) return;
    if (packet.snapshot_state === 'preparing' || packet.snapshot_state === 'unavailable') {
      snapshotWaiting = true;
      retryDelay = snapshotWaitingDelay;
      boardReadFailed = Boolean(snapshot);
      if (snapshot) render(snapshot);
      const message = snapshot ? 'Odds refresh is delayed. Showing the last saved board.'
        : packet.snapshot_state === 'preparing' ? 'Preparing the first odds snapshot.'
        : 'Odds snapshot is temporarily unavailable.';
      showBoardStatus(message, snapshot ? 'saved' : packet.snapshot_state);
      return;
    }
    snapshotWaiting = false;
    if (matchingSnapshot && compareReadTimes(packet.read_at, snapshot.read_at) < 0) return;
    const prebuiltRefresh = hasPrebuiltPage && packet.snapshot_built_at;
    if (prebuiltRefresh) {
      const sameBoard = compareReadTimes(packet.read_at, snapshot.read_at) === 0;
      if (sameBoard || packet.snapshot_state === 'delayed') {
        if (packet.snapshot_state === 'ready') boardReadFailed = false;
        snapshot = {...snapshot, snapshot_state: packet.snapshot_state};
        if (!observeClock()) render(snapshot);
        scheduleDisplay();
      }
      if (sameBoard) {
        if (manual && supportsFocusedUpdates()) refreshFocused();
        return;
      }
    }
    if (matchingSnapshot && compareReadTimes(packet.read_at, focusedReadAt) < 0) {
      // Preserve exact pins across structure changes without rerunning the broad board query.
      fullReconciliation = packet;
      if (!document.hidden) refreshFocused();
      return;
    }
    if (offset && offset >= packet.total && !(rankedView() && matchingSnapshot)) {
      offset = 0;
      params.offset = offset;
      resetOrder = true;
      writeLocation(true);
      requestStarted = performance.now();
      pins.clear();
      packet = await get('/api/research/dashboard', {...params, ...(rankedView() && {live: '1'})}, signal);
    }
    if (!currentRequest()) return;
    if (resetOrder) {
      displayedRows = [];
    }
    boardReadFailed = false;
    recovery.hidden = true;
    adoptVenueBookSummary(packet);
    snapshot = packet;
    snapshotPins = pins;
    snapshotKey = JSON.stringify(params);
    focusedReadAt = undefined;
    focusedReadSport = undefined;
    fullReconciliation = undefined;
    if (!observeClock()) render(packet);
    scheduleDisplay();
  } catch (error) {
    if (!currentRequest()) return;
    boardReadFailed = true;
    refreshAfterRead = false;
    const preserve = matchingSnapshot && snapshotKey === JSON.stringify(params);
    if (!preserve) {
      snapshot = snapshotKey = undefined;
      snapshotPins.clear();
      displayedRows = [];
      rememberRemoved([]);
      rows.replaceChildren();
      renderVenueBooks();
      feeNote.hidden = savedAsOf.hidden = rankedCount.hidden = boardCoverage.hidden = referenceEstimate.hidden = true;
      table.hidden = true;
      pages.hidden = true;
    }
    openSnapshot.hidden = !rankedView() || Boolean(rows.children.length);
    const failure = broad ? (error.name === 'TimeoutError' ? 'Saved snapshot request timed out.' : 'Saved snapshot could not be read.')
      : 'Live offers could not be read.';
    if (preserve) render(snapshot);
    const nextStep = preserve ? ' Showing the last successful read.' : broad ? '' : ' Refresh to try again.';
    showBoardStatus(failure + nextStep, preserve ? 'saved' : 'unavailable');
    recovery.hidden = !broad;
    restoreDashboardWindow(Boolean(returnQuotePosition));
  } finally {
    if (read === controller && !closed) {
      read = undefined;
      reload.disabled = retry.disabled = false;
      previous.disabled = !snapshot || offset === 0;
      next.disabled = !snapshot || (!snapshot.landing_sampled && offset + pageSize() >= snapshot.total);
      if (refreshAfterRead && !document.hidden) {
        refreshAfterRead = false;
        refresh();
      } else schedule(retryDelay);
    }
  }
}

reload.onclick = () => refresh(!rankedView(), true);
retry.onclick = () => refresh(true, true);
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
previous.onclick = () => { offset = Math.max(0, offset - pageSize()); writeLocation(); refreshSelection(false); };
next.onclick = () => { offset += pageSize(); writeLocation(); refreshSelection(false); };
function refreshSelection(resubscribe = true) {
  boardReadFailed = false;
  failedSports.clear();
  recovery.hidden = true;
  snapshot = snapshotKey = undefined;
  focusedReadAt = undefined;
  focusedReadSport = undefined;
  fullReconciliation = undefined;
  stopFocusedRead();
  snapshotPins.clear();
  visibleQuotes.clear();
  recent.hidden = rankedView() || !recentQuotes.size;
  displayedRows = [];
  if (resubscribe) {
    positiveOffers = arrivalsPacket = undefined;
    arrivals.clear();
    renderArrivals({}, dashboardClock.now());
    positiveOffers = arrivalsPacket = undefined;
  }
  clearTimeout(displayTimer);
  rows.replaceChildren();
  if (resubscribe) renderSchedule();
  if (resubscribe && !matchesVenueBookScope(confirmedVenueBooks)) renderVenueBooks();
  feeNote.hidden = savedAsOf.hidden = rankedCount.hidden = boardCoverage.hidden = referenceEstimate.hidden = true;
  openSnapshot.hidden = true;
  table.hidden = true;
  pages.hidden = true;
  updateHeading();
  if (resubscribe) watchUpdates();
  refresh();
  if (resubscribe && coverageVisible()) refreshCoverage();
}
function changeSelection() {
  offset = 0;
  writeLocation();
  showFilteredResults = true;
  refreshSelection();
}
function coverageVisible() {
  return support.open && coverage.open;
}
function toggleCoverage() {
  if (coverageVisible()) refreshCoverage();
  else { coverageRead?.abort(); coverageRead = undefined; coverageRefresh.disabled = false; }
}
coverage.addEventListener('toggle', toggleCoverage);
support.addEventListener('toggle', toggleCoverage);
byId('dashboard-reference-issue').onclick = event => {
  event.preventDefault();
  support.open = true;
  support.querySelector('summary').focus();
};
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
  changeSelection();
};
clear.onclick = () => {
  for (const name of filterNames) field(name).value = '';
  gameSearch = ageSort = field('search').value = '';
  requestedThresholds = {...liveDefaults};
  writeThresholdInputs();
  changeSelection();
  field('search').focus({preventScroll: true});
};
window.addEventListener('popstate', () => {
  returnQuotePosition = takeQuotePosition();
  showFilteredResults = false;
  readLocation();
  refreshSelection();
});
for (const type of ['pointerdown', 'keydown']) window.addEventListener(type, startActivation, {capture: true, passive: true});
for (const type of ['pointerup', 'pointercancel', 'keyup', 'click']) window.addEventListener(type, finishActivation, {capture: true, passive: true});
const ageTimer = setInterval(() => {
  const now = dashboardClock.now();
  updateRelativeAges(rows, now);
  if (inspector.open) updateRelativeAges(content, now);
}, 1000);
dashboardClock.addEventListener('change', () => {
  if (snapshot) render(snapshot);
  else renderFollow();
  scheduleDisplay();
});
document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    connectionEpoch++;
    stopUpdates();
    clearTimeout(refreshTimer);
    clearTimeout(displayTimer);
    if (followed) clearTimeout(followed.timer);
  }
  else if (!closed) {
    if (snapshot) render(snapshot);
    scheduleDisplay();
    renderFollow();
    watchUpdates();
    refreshCommitted();
  }
});
window.addEventListener('pagehide', event => {
  saveDashboardWindow();
  connectionEpoch++;
  stopUpdates();
  if (event.persisted) return;
  closed = true;
  read?.abort();
  evidenceRead?.abort();
  selectedQuote?.presentation?.abort();
  coverageRead?.abort();
  stopFollowing();
  clearTimeout(refreshTimer);
  clearTimeout(displayTimer);
  clearTimeout(activationRelease);
  clearInterval(ageTimer);
});
window.addEventListener('pageshow', event => {
  if (event.persisted) {
    returnQuotePosition = takeQuotePosition();
    if (snapshot) render(snapshot);
    scheduleDisplay();
    renderFollow();
    watchUpdates();
    refreshCommitted();
  }
});
returnQuotePosition = takeQuotePosition();
if (returnQuotePosition && restoreWindow) restoreWindow.selection = null;
readLocation();
if (location.hash === '#diagnostics') {
  support.open = true;
  byId('diagnostics').open = true;
}
watchUpdates();
refresh();
