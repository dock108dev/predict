import {ageNode, updateRelativeAges} from './board-elements.js';
import {opposingLegs} from './dashboard-pairs.js';
import {adjustViewport, captureQuotePosition, rememberQuotePosition, showPhoneResults, takeQuotePosition,
  visibleDashboardRow, visibleRowPosition} from './dashboard-position.js';
import {payoutExample, quoteFeeAssumption} from './pregame-evidence.js';
import {explanation} from './pregame-explanation.js';
import {bookName} from './pregame-labels.js';
import {bookValidity, coverageRows, dashboardAmountDetails, depthFeeAssumption, evidenceClock, liquidityDetails, modeledSizeSummary} from './pregame-liquidity.js';
import {nativeVenuePrice} from './pregame-prices.js';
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
const inspectorFollow = byId('dashboard-inspector-follow');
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
const updateBatchDelay = 200;
const focusedBatchDelay = 50;
const lastSeenWindow = 5 * 60_000;
const field = name => filters.elements.namedItem(name);
const pageSize = () => Number(field('rows').value);
const savedView = () => field('view').value === 'all';
const upcomingView = () => !field('view').value;
const rankedView = () => upcomingView() || field('view').value === 'ranked';
let offset = 0;
let gameSearch = '';
let ageSort = '';
let requestedThresholds = {...liveDefaults};
let snapshot;
let snapshotKey;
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
let focusedAgain = false;
let focusedRetry;
let fullReconciliation;
let connectionEpoch = 0;
let refreshTimer;
let displayTimer;
let venueExpiryTimer;
let venueExpiry;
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
    // A later clock sample must not revive an expired revision.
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

function compareReadTimes(left, right) {
  if (!right) return 1;
  // Date.parse discards the last three digits of PostgreSQL's microseconds.
  const micros = value => Number((/\.(\d+)/.exec(value)?.[1] || '').padEnd(6, '0').slice(3, 6));
  return Date.parse(left) - Date.parse(right) || micros(left) - micros(right);
}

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
  if (upcomingView()) active.push('Next 24 hours');
  if (rankedView()) {
    const amount = number(effective.min_depth_usd) ?? Number(liveDefaults.min_depth_usd);
    const american = value => Number(value) > 0 ? '+' + value : String(value).replace('-', '−');
    const sort = ageSort === 'oldest' ? 'Oldest quote first' : ageSort === 'newest' ? 'Newest quote first' : 'EV high to low';
    const size = `At least ${cash.format(amount).replace(/\.00$/, '')} executable at posted odds or better`;
    active.push(sort, upcomingView() ? `Ranked offers require ${size.toLowerCase()}` : size,
      `${american(effective.odds_min ?? liveDefaults.odds_min)} to ${american(effective.odds_max ?? liveDefaults.odds_max)} inclusive`);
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
  return nativeVenuePrice(row);
}

function bet(row) {
  return selection(row);
}

const quoteKey = row => `${row.pull_id}:${row.id}`;
const betKey = row => row.ranked_bet_id || row.bet_id || row.id;
const focusKey = row => row.native_source ? JSON.stringify([betKey(row), row.venue, row.id]) : quoteKey(row);
const exactKey = row => JSON.stringify([row.market_id, row.pull_id, row.id, row.revision]);
const venueOfferKey = row => JSON.stringify([betKey(row), row.venue, row.id]);
const current = row => Date.parse(row.eligible_until) > dashboardClock.now() &&
  !(Date.parse(row.dashboard_depth?.valid_until) <= dashboardClock.now());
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

function rankedDeadline(row) {
  const clocks = [row.ranked_until, row.eligible_until, row.dashboard_depth?.valid_until, row.liquidity?.reference_valid_until]
    .map(Date.parse).filter(Number.isFinite);
  return clocks.length ? Math.min(...clocks) : NaN;
}

function rankedQuote(row, now) {
  if (row.last_seen) return Date.parse(row.last_seen.expires_at) > now ? row : null;
  const deadline = rankedDeadline(row);
  if (deadline > now) return row;
  const expires = deadline + lastSeenWindow;
  if (!(expires > now)) return null;
  const reason = deadline === Date.parse(row.kickoff) ? 'closed'
    : deadline === Date.parse(row.liquidity?.reference_valid_until) ? 'reference_expired' : 'expired';
  return {...row, book_status: 'last_seen', last_seen: {
    stopped_at: new Date(deadline).toISOString(), expires_at: new Date(expires).toISOString(), reason,
  }};
}

function readableUpcoming(row, now, prior) {
  const fresh = row.book_status === 'fresh' && current(row);
  const saved = row.saved_price || prior?.saved_price || (prior?.display.posted_odds ? {
    posted: prior.posted, odds: prior.display.posted_odds,
    as_of: prior.saved_price_at || prior.times?.source_at || prior.times?.received_at,
  } : null);
  const savedReference = row.saved_reference || prior?.saved_reference;
  const referenceUntil = Date.parse(row.saved_reference?.valid_until ?? row.liquidity?.reference_valid_until);
  const currentFair = (referenceUntil > now && !row.fair_is_saved && row.display.fair_odds) ||
    (Date.parse(row.saved_reference?.valid_until) > now && row.saved_reference.odds);
  const historicalFair = !currentFair && Boolean(savedReference?.odds);
  const referenceIssue = currentFair ? null : row.eligibility_reason === 'reference_withdrawn' ? 'Sportsbook reference withdrawn'
    : Number.isFinite(referenceUntil) && referenceUntil <= now ? 'Sportsbook reference expired' : 'Current sportsbook reference unavailable';
  return {...row, upcoming_unranked: true, saved_price: saved, saved_reference: savedReference,
    price_is_saved: !fresh && Boolean(saved), saved_price_at: !fresh ? saved?.as_of : row.saved_price_at,
    fair_is_saved: historicalFair, referenceIssue,
    posted: fresh ? row.posted : saved?.posted || {},
    book_status: !fresh && row.book_status === 'fresh' ? 'stale' : row.book_status,
    display: {...row.display, posted_odds: fresh ? row.display.posted_odds : saved?.odds,
      fair_odds: currentFair || savedReference?.odds, net_ev: null},
    calculation: {...row.calculation, status: 'unavailable', net_ev_ratio: null, net_ev_percent: null},
    dashboard_depth: undefined};
}

function visibleQuote(row, now) {
  if (savedView()) {
    const saved = row.saved_quote || row;
    return {...row, savedSnapshot: true, savedUntil: saved.eligible_until,
      posted: saved.posted || {}, display: saved.display || {}, calculation: saved.calculation || {},
      times: saved.times, savedLiquidity: saved.liquidity};
  }
  row = retainedCalculation(row);
  if (upcomingView() && row.upcoming) {
    if (!(Date.parse(row.kickoff) > now)) return null;
    if (!row.upcoming_unranked && rankedDeadline(row) > now) return row;
    return readableUpcoming(row, now, row);
  }
  if (rankedView()) return rankedQuote(row, now);
  if (!row.native_source) return current(row) ? row : null;
  const fresh = current(row);
  if (!fresh) return null;
  const refExpired = Date.parse(row.liquidity?.reference_valid_until) <= dashboardClock.now();
  if (!refExpired) return row;
  const liquidity = {...row.liquidity, modeled_net_ev: null, reason: 'reference_stale'};
  const display = {...row.display, fair_odds: null, net_ev: null};
  return {...row, display, liquidity,
    calculation: {...row.calculation, status: 'unavailable', net_ev_ratio: null, net_ev_percent: null}};
}

function expiryStatus(row) {
  const now = dashboardClock.now();
  if (row.eligibility_reason) return eligibilityLabel(row.eligibility_reason);
  if (row.last_seen) return ({closed: 'Market closed', withdrawn: 'Quote withdrawn',
    replaced: 'Quote replaced', reference_expired: 'Fair reference expired', expired: 'Quote expired'})[row.last_seen.reason]
    || readable(row.last_seen.reason);
  if (row.book_status === 'withdrawn') return 'Quote withdrawn';
  if (row.book_status === 'stale' || Date.parse(row.savedUntil || row.eligible_until) <= now ||
      Date.parse(row.dashboard_depth?.valid_until) <= now) return 'Quote expired';
  if (row.native_source && Date.parse(row.liquidity?.reference_valid_until) <= now) return 'Fair reference expired';
  return null;
}

function eligibilityLabel(reason) {
  return ({native_game_started: 'Market closed', native_schedule_changed: 'Schedule changed',
    native_market_withdrawn: 'Quote withdrawn', stale_book: 'Book expired',
    reference_stale: 'Fair reference expired', reference_withdrawn: 'Fair reference withdrawn',
    reference_revision_changed: 'Fair reference updated', below_minimum_size: 'Below minimum size',
    odds_outside_range: 'Outside odds range', book_unobserved: 'No current book',
    native_identity_changed: 'Instrument changed', fee_mode_changed: 'Fee settings changed',
    valuation_unavailable: 'EV unavailable', current_offer_unavailable: 'Current offer unavailable'})[reason] || readable(reason);
}

function updateInspectorStatus() {
  if (!selectedQuote) return;
  const {row} = selectedQuote;
  const displayed = visibleQuotes.get(venueOfferKey(row));
  const currentRevision = displayed && exactKey(displayed) === exactKey(row) ? displayed : row;
  if (selectedQuote.follow) {
    const lastStatus = selectedQuote.lastStatus || expiryStatus(currentRevision);
    inspectorStatus.hidden = !lastStatus;
    const text = lastStatus ? `Originally opened quote · ${lastStatus}.` : '';
    if (inspectorStatus.textContent !== text) inspectorStatus.textContent = text;
    return;
  }
  if (currentRevision.last_seen) {
    selectedQuote.lastStatus ||= expiryStatus(currentRevision);
    selectedQuote.archived = true;
  }
  if (rankedView() && rankedDeadline(row) <= dashboardClock.now()) selectedQuote.archived = true;
  const lastStatus = selectedQuote.lastStatus || recentQuotes.get(exactKey(row))?.lastStatus || expiryStatus(currentRevision);
  inspectorStatus.hidden = !lastStatus && !row.savedSnapshot;
  const text = lastStatus ? `${lastStatus}. Saved evidence for this exact quote.` : row.savedSnapshot ? 'Price and calculation from the saved snapshot.' : '';
  if (inspectorStatus.textContent !== text) inspectorStatus.textContent = text;
  if (inspector.open && selectedQuote.archived && selectedQuote.evidence && !selectedQuote.renderedArchived) {
    drawSelectedEvidence(selectedQuote);
  }
}

function rememberRemoved(quotes) {
  const shown = new Map(quotes.map(row => [venueOfferKey(row), row]));
  let changed = false;
  for (const [identity, row] of [...visibleQuotes].reverse()) {
    const key = exactKey(row);
    const next = shown.get(identity);
    if (selectedQuote?.follow && identity === venueOfferKey(selectedQuote.row) && next) {
      const stopped = next.last_seen?.reason;
      const stoppedReason = exactKey(next) === key && stopped !== row.last_seen?.reason && {
        withdrawn: 'native_market_withdrawn', replaced: 'native_observation_superseded', closed: 'native_game_started',
      }[stopped];
      if (stoppedReason || exactKey(next) !== key) {
        selectedQuote.follow.dispatchEvent(new CustomEvent('invalidate', {
          detail: {revision: row.revision, reason: stoppedReason, readAt: Date.parse(snapshot?.read_at)},
        }));
        if (exactKey(selectedQuote.row) === key) selectedQuote.lastStatus = stoppedReason ? expiryStatus(next) : 'Quote replaced';
      }
    }
    if ((next && exactKey(next) === key) || recentQuotes.has(key)) continue;
    if (rankedView()) {
      if (selectedQuote && !selectedQuote.follow && exactKey(selectedQuote.row) === key) {
        selectedQuote.lastStatus ||= expiryStatus(row) || (next ? 'Quote replaced' : 'Left the current list');
        if (next || row.last_seen) selectedQuote.archived = true;
      }
      continue;
    }
    if (next) continue;
    recentQuotes.set(key, {row, lastStatus: expiryStatus(row) || 'Left the current list'});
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
    const age = ageNode(row.times.confirmed_at, 'Confirmed ', dashboardClock.now());
    age.title = `${readable(row.times.confirmation_basis)} · ${evidenceClock(row.times.confirmed_at)}`;
    return age;
  }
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
  if (row.upcoming_unranked && row.upcoming && ['stale', 'unobserved'].includes(row.book_status)) {
    const cue = node('span', 'Size needs recheck', 'dashboard-book-cue');
    cue.append(node('small', row.book_status === 'stale' ? 'Book expired' : 'Availability unknown'));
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
    const cue = node('span', `Last seen · ${expiryStatus(row)}`, 'dashboard-book-cue');
    cue.dataset.bookState = 'last_seen';
    return cue;
  }
  if (row.savedSnapshot) {
    const state = row.book_status === 'withdrawn' ? 'Withdrawn' : row.book_status === 'unobserved' ? 'Availability unknown'
      : expiryStatus(row) === 'Quote expired' ? 'Book expired' : row.book_status === 'fresh' && current(row) ? 'Fresh book'
      : 'Availability unknown';
    const cue = node('span', state, 'dashboard-book-cue');
    if (state === 'Fresh book') cue.dataset.bookState = 'fresh';
    return cue;
  }
  if (row.upcoming_unranked) {
    const labels = {fresh: 'Fresh book', stale: 'Book expired', withdrawn: 'Withdrawn', unobserved: 'Availability unknown'};
    return node('span', labels[row.book_status] || 'Availability unknown', 'dashboard-book-cue');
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
    const label = quote.savedSnapshot ? `${price} saved · ${ev(quote)} saved EV`
      : quote.last_seen ? `${price} saved`
      : quote.price_is_saved ? `${price} saved`
      : !quote.native_source ? `${price} · ${ev(quote)} quote EV` : price;
    item.append(evidenceButton(quote, bookName(quote.venue)), node('span', label),
      node('small', `${quote.savedSnapshot || quote.fair_is_saved ? 'Saved fair' : 'Fair'} ${quote.display.fair_odds || 'odds unavailable'} · `));
    item.lastChild.append(quoteAge(quote));
    if (quote.price_is_saved) item.append(historicalClock('Saved price', quote.saved_price_at, quote, quote.saved_price));
    if (quote.fair_is_saved) item.append(historicalClock('Saved fair odds', quote.saved_reference?.as_of, quote, quote.saved_reference));
    if (quote.referenceIssue) item.append(node('small', quote.referenceIssue));
    if (!quote.savedSnapshot && (quote.last_seen || quote.upcoming_unranked || quote.calculation.status === 'unavailable')) {
      const history = lastCalculatedEV(quote);
      if (history) item.append(history);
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
  const timing = node('small', at || 'Time not recorded', 'dashboard-calculation-time');
  if (row.native_source && calculation.evidence_available !== false) {
    const equivalent = link(timing.textContent, nativeHistoryUrl(row, calculation));
    equivalent.setAttribute('aria-label', `Open evidence for last calculated EV · ${bet(row)} · ${bookName(calculation.venue)} · ${timing.textContent}`);
    timing.replaceChildren(equivalent);
  }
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
  cell(tr, 'Bet', evidenceButton(row, bet(row)), node('small', readable(row.family) + period + line),
    ...(row.native_source && !row.savedSnapshot ? [followButton(row)] : []));
  cell(tr, row.savedSnapshot || row.upcoming ? 'Venue' : 'Best venue', node('strong', bookName(row.venue)), otherVenues(row, expanded));
  cell(tr, row.savedSnapshot ? 'Saved odds' : 'Posted odds', venuePrice(row),
    ...(row.price_is_saved ? [historicalClock('Saved price', row.saved_price_at, row, row.saved_price)] : []));
  cell(tr, row.savedSnapshot ? 'Saved fair odds' : 'Fair odds', row.display.fair_odds || 'Unavailable',
    ...(row.fair_is_saved ? [historicalClock('Saved fair odds', row.saved_reference?.as_of, row, row.saved_reference)] : []));
  const value = ev(row);
  const unavailable = !row.savedSnapshot && (row.last_seen || row.upcoming_unranked || value === 'EV unavailable');
  const history = unavailable ? lastCalculatedEV(row) : null;
  const quoted = node('span', unavailable ? 'EV unavailable' : value, 'dashboard-quoted-ev');
  quoted.dataset.sign = unavailable || value === 'EV unavailable' ? 'unavailable' : row.calculation.status;
  const fee = row.savedSnapshot && row.savedLiquidity?.fee_mode && value !== 'EV unavailable'
    ? [node('small', row.savedLiquidity.fee_mode.enabled ? 'Fees included' : 'Fees excluded')] : [];
  const state = !history && (row.last_seen ? 'Last seen' : row.upcoming_unranked ? 'Unranked' : null);
  cell(tr, row.savedSnapshot ? 'Saved EV' : 'EV', ...(history ? [history, node('small', 'Live EV unavailable')] : [quoted]),
    ...(row.upcoming && !unavailable ? [node('small', 'Live EV')] : []),
    ...(row.referenceIssue ? [node('small', row.referenceIssue)] : []), ...(state ? [node('small', state)] : []), ...fee);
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
      cell.querySelector('small').textContent = next.querySelector('small').textContent;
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

function nativeDecision(section, native, row, modeled, archived, follow) {
  const depth = modeled.liquidity || {};
  const book = modeled.liquidity_evidence_is_saved ? null : modeled.liquidity_evidence;
  const now = dashboardClock.now();
  const until = bookValidity(depth, book);
  const original = native.row || row;
  const preview = modeled.preview_offer;
  const offered = venuePrice(preview || original) || 'Unavailable';
  const usable = !archived && (!follow || Boolean(preview)) && !modeled.liquidity_book_inactive &&
    Date.parse(until) > now && offered !== 'Unavailable';
  const reference = preview ? preview.reference : native.reference;
  const fairUsable = usable && reference?.prices?.length > 1 && Date.parse(depth.reference_valid_until) > now &&
    !['reference_stale', 'reference_withdrawn', 'reference_revision_changed'].includes(depth.reason);
  const fee = depthFeeAssumption(modeled.liquidity_book_inactive ? native.row?.liquidity || {fee_mode: native.fee_mode} : depth);
  const timeSource = usable ? depth.book_source_at || book?.source_at : native.book.source_at;
  const timeReceived = usable ? depth.book_received_at || book?.received_at : native.book.received_at;
  const summary = facts([
    ...(usable ? [['Current venue price', offered]] : row.savedSnapshot || follow ? [] : [['Saved venue price', offered]]),
    ...(usable && !follow && !row.savedSnapshot && preview?.revision && preview.revision !== row.revision
      ? [['Saved venue price', venuePrice(original)]] : []),
    ['Price status', usable ? `Current through ${evidenceClock(until)}` : 'Current price unavailable'],
    ...(usable || !follow ? [[`${usable ? 'Price' : 'Saved price'} ${timeSource ? 'source time' : 'received'}`,
      evidenceClock(timeSource || timeReceived)],
    ['Qualified confirmation', evidenceClock((usable ? preview : original)?.times?.confirmed_at)],
    ['Confirmation basis', (usable ? preview : original)?.times?.confirmation_basis &&
      readable((usable ? preview : original).times.confirmation_basis)],
    ['Validity limited by', (usable ? preview : original)?.eligible_until_reason &&
      readable((usable ? preview : original).eligible_until_reason)]] : []),
    ['Fair reference', fairUsable ? `${bookName(reference.book)} · ${reference.fair_odds || 'Fair odds unrecorded'}` : 'Unavailable for current EV'],
    ...(!follow ? [[usable ? 'Fee treatment' : 'Saved fee treatment', fee],
      ['Size at requested budget', usable ? modeledSizeSummary(depth) : 'Current size unknown']] : []),
  ]);
  const referenceOpen = Boolean(section.querySelector('details[open]'));
  const referenceFocused = section.contains(document.activeElement);
  const heading = node('h3', 'Exact quote');
  section.replaceChildren(heading, summary);
  if (!usable && !follow) section.append(node('p', 'Current size and acquisition price require a fresh matching book.', 'research-muted'));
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
    for (const price of capturedReference.prices) {
      const side = readable(price.side) + (price.side === capturedReference.selected_outcome ? ' (this bet)' : '');
      prices.append(node('li', `${side} · ${price.price_american} · ${evidenceClock(price.source_at) || 'Source time not recorded'}`));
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
    inspector.close();
  };
  return anchor;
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
    if (archived) nativeDecision(summary, native, row, book, true);
    const size = archived ? savedLiquidity({...row, ...book}) :
      amountResearch('dashboard', {...row, ...book}, (output, modeled) => {
        const scroll = inspector.scrollTop;
        nativeDecision(summary, native, row, modeled, false, follow);
        const details = follow ? dashboardAmountDetails(modeled, dashboardClock.now()) : liquidityDetails(modeled);
        output.replaceChildren(...[details].filter(Boolean));
        const preview = modeled.preview_offer;
        if (follow && preview?.revision && preview.revision !== row.revision) {
          currentHistory.href = nativeHistoryUrl(row, preview);
          currentHistory.hidden = false;
          currentHistory.textContent = 'Open current quote in Market history';
          originalHistory.textContent = 'Open originally opened quote in Market history';
        } else if (!currentHistory.hidden) {
          currentHistory.textContent = 'Open last checked revision in Market history';
        }
        if (follow) inspector.scrollTop = scroll;
      }, {signal, savedLiquidity: native.row?.liquidity, clock: dashboardClock, follow, initialAnchor});
    const sources = facts([
      ['Venue event', native.book.event_id],
      ['Native market', native.book.market_id], ['Native outcome', native.book.outcome_id],
      ['Native side', native.book.native_side], ['Saved book source time', evidenceClock(native.book.source_at)],
      ['Saved book received', evidenceClock(native.book.received_at)],
      ['Saved confirmation', evidenceClock(native.book_evidence?.confirmed_at)],
      ['Saved book expires', evidenceClock(native.book_evidence?.current_until || native.book.valid_until)],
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
    content.replaceChildren(...[node('p', `${row.game} · ${dateTime(row.kickoff)}`), original ? null : saved, summary,
      archived ? lastAmountEvaluation(row) : null, size, actions, opposingLegs(row, {signal, clock: dashboardClock}),
      original, sources, exact].filter(Boolean));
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

function drawSelectedEvidence(selected) {
  const opened = new Set([...content.querySelectorAll('details[open] > summary')].map(summary => summary.textContent));
  const focused = content.contains(document.activeElement);
  selected.presentation?.abort();
  selected.presentation = new AbortController();
  renderEvidence(selected.row, selected.evidence, selected.query, selected.presentation.signal, selected.archived,
    selected.follow, selected.exactExport, selected.followAnchor);
  selected.renderedArchived = selected.archived;
  for (const summary of content.querySelectorAll('details > summary')) {
    if (opened.has(summary.textContent) || opened.has(summary.textContent.replace(/^Saved /, ''))) {
      summary.parentElement.open = true;
    }
  }
  if (focused && !inspector.contains(document.activeElement)) inspector.querySelector('button[autofocus]').focus({preventScroll: true});
}

async function inspect(row, lastStatus, origin) {
  const savedUpcoming = row.upcoming_unranked && row.book_status !== 'fresh' && !row.pinned_display;
  lastStatus ||= (row.last_seen || savedUpcoming) && (expiryStatus(row) || 'Current price unavailable');
  selectedQuote?.presentation?.abort();
  const follow = row.native_source && !row.savedSnapshot && !savedUpcoming ? new EventTarget() : undefined;
  const position = !origin && selectedQuote?.row === row ? selectedQuote.position : captureQuotePosition({
    origin, focus: focusKey(row), exact: exactKey(row), bet: betKey(row), saved: row.savedSnapshot, table,
  });
  const selected = {row, lastStatus, follow, position, archived: !follow && Boolean(lastStatus)};
  selectedQuote = selected;
  inspectorFollow.hidden = !row.native_source || Boolean(row.savedSnapshot);
  inspectorFollow.textContent = followed?.identity === venueOfferKey(row) ? 'Following' : 'Follow exact offer';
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
    retry.onclick = () => inspect(row, selected.archived ? selected.lastStatus || 'Quote expired' : lastStatus);
    content.replaceChildren(progress, retry);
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

inspector.addEventListener('close', () => {
  evidenceRead?.abort();
  evidenceRead = undefined;
  selectedQuote?.presentation?.abort();
  const active = document.activeElement;
  if (active === document.body || inspector.contains(active) || rows.contains(active) || recent.contains(active)) {
    restoreQuotePosition(selectedQuote?.position);
  }
  selectedQuote = undefined;
});

function dashboardState(packet, hasRows, expiring) {
  const state = packet.availability || {};
  if (savedView()) return hasRows ? '' : 'No saved offers match these filters.';
  if (packet.source_authority === 'official_venue_apis' && !rankedView()) {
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
    const at = Date.parse(row.times?.confirmed_at || row.times?.source_at || row.times?.received_at);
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
  if (quote?.eligibility_reason && quote.book_status === 'fresh') {
    if (Date.parse(quote.eligible_until) <= now) {
      quote = {...quote, posted: {}, display: {...quote.display, posted_odds: null, fair_odds: null},
        book_status: 'stale', eligibility_reason: 'stale_book'};
    } else if (Date.parse(quote.liquidity?.reference_valid_until) <= now) {
      quote = {...quote, display: {...quote.display, fair_odds: null}};
    }
  }
  if (!quote && rankedDeadline(prior) <= now && !checked) {
    quote = visibleQuote(prior, now);
  }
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
  arrivalsPanel.hidden = !rankedView();
  if (!rankedView()) return;
  const fresh = new Map((packet.positive_offers || []).filter(row => rankedDeadline(row) > now)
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
    const row = fresh.get(key);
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
  if (!buttons.length) {
    if (!arrivalsList.querySelector('p')) arrivalsList.replaceChildren(node('p', 'No new offers'));
  } else if (buttons.length !== arrivalsList.children.length || buttons.some((button, i) => arrivalsList.children[i] !== button)) {
    for (const child of [...arrivalsList.children]) if (!buttons.includes(child)) child.remove();
    for (const [index, button] of buttons.entries()) {
      if (arrivalsList.children[index] !== button && button !== activation?.element) {
        arrivalsList.insertBefore(button, arrivalsList.children[index] || null);
      }
    }
  }
}

function followAgainstVenueZero() {
  const summary = confirmedVenueBooks;
  const {preview_offer: quote, liquidity: depth, liquidity_evidence: book} = followed?.result || {};
  if (!quote || !depth || !matchesVenueBookScope(summary)) return null;
  const {sport, family, horizon_seconds: seconds} = summary.scope;
  const original = followed.instrument;
  const at = Date.parse(followed.readAt);
  const kickoff = Date.parse(quote.kickoff || original.kickoff);
  if ((sport && sport !== (quote.league || original.league)) || (family && family !== (quote.family || original.family)) ||
      !(kickoff > at && kickoff <= at + seconds * 1000) || !(Date.parse(bookValidity(depth, book)) > at) ||
      !(number(depth.available_purchase_usd) > 0) || number(quote.display.posted_odds) === null) return null;
  const empty = summary.venues.some(row => row.venue === quote.venue && row.confirmed_priced_markets === 0);
  return empty ? {venue: quote.venue, order: compareReadTimes(followed.readAt, summary.read_at)} : null;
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
  const {preview_offer: quote, liquidity: depth, liquidity_evidence: book} = state.result;
  const now = dashboardClock.now();
  const until = Date.parse(bookValidity(depth, book));
  const refUntil = Date.parse(depth.reference_valid_until);
  const venueZero = followAgainstVenueZero();
  const superseded = venueZero && venueZero.order <= 0;
  const hasPrice = quote && until > now && !superseded;
  const capacity = number(depth.available_purchase_usd);
  const odds = number(quote?.display.posted_odds);
  let reason;
  if (superseded) reason = 'current_offer_unavailable';
  else if (!hasPrice) reason = quote ? 'stale_book' : depth.reason;
  else if (odds === null || odds < Number(state.thresholds.odds_min) || odds > Number(state.thresholds.odds_max)) {
    reason = 'odds_outside_range';
  } else if (!depth.full_size_supported || capacity === null || capacity < Number(state.thresholds.min_depth_usd)) {
    reason = 'below_minimum_size';
  } else if (!(refUntil > now)) reason = depth.reference_reason || 'reference_stale';
  else if (number(depth.modeled_net_ev) === null) reason = depth.reason || 'valuation_unavailable';
  if (reason) delete followCurrent.dataset.currentExact;
  else {
    const exact = exactKey(quote);
    if (followCurrent.dataset.currentExact !== exact) followCurrent.dataset.currentExact = exact;
  }
  const value = reason ? eligibilityLabel(reason) : `${percent(number(depth.modeled_net_ev) * 100)} EV`;
  const confirmed = quote?.times?.confirmed_at || quote?.times?.source_at || quote?.times?.received_at;
  const clock = quote?.times?.confirmed_at ? 'confirmed' : quote?.times?.source_at ? 'source' : 'received';
  const limit = quote?.eligible_until_reason || depth.valid_until_reason;
  const text = hasPrice ? [`Current ${venuePrice(quote)}`, value,
    !reason && `${cash.format(capacity)} at posted odds or better`,
    confirmed && `${clock} ${evidenceClock(confirmed)}`, limit && `limited by ${readable(limit)}`].filter(Boolean).join(' · ')
    : [`Current offer · ${value}`, limit && `limited by ${readable(limit)}`].filter(Boolean).join(' · ');
  if (followCurrent.textContent !== text) followCurrent.textContent = text;
  const next = Math.min(...[until, refUntil].filter(at => at > now));
  if (!closed && !document.hidden && Number.isFinite(next)) state.timer = setTimeout(renderFollow, Math.ceil(next - now));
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
    if (!Number.isFinite(Date.parse(packet.read_at)) || compareReadTimes(packet.read_at, state.readAt) < 0) return;
    state.readAt = packet.read_at;
    state.result = packet.result;
    state.verified = packet.result.preview_offer || state.verified;
    state.anchor = packet.follow_anchor || state.anchor;
    dashboardClock.observe(packet.read_at, started, packet.pre_read_ms);
    if (followAgainstVenueZero()?.order > 0 && snapshot) {
      renderVenueBooks(snapshot.venue_books);
      if (supportsFocusedUpdates()) refreshFocused();
      else requestRefresh();
    }
    renderFollow();
  } catch {
    if (followed !== state || attempt.signal.aborted || document.hidden) return;
    state.result = undefined;
    state.error = 'Could not verify the current offer';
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

async function followOffer(row) {
  if (followed?.identity === venueOfferKey(row)) return;
  stopFollowing();
  const originalQuery = quoteQuery(row);
  const state = {identity: venueOfferKey(row), query: originalQuery, originalQuery,
    instrument: {league: row.league, family: row.family, kickoff: row.kickoff},
    thresholds: {...requestedThresholds}, controller: new AbortController()};
  followed = state;
  if (selectedQuote && venueOfferKey(selectedQuote.row) === state.identity) inspectorFollow.textContent = 'Following';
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
  const hasLive = !rankedView() || groups.some(row => !row.last_seen);
  const evOrder = hasLive && ordered && !ageSort && rankedView() ? 'descending' : 'none';
  const ageOrder = hasLive && ordered && ageSort ? (ageSort === 'newest' ? 'ascending' : 'descending') : 'none';
  if (evHeading.getAttribute('aria-sort') !== evOrder) evHeading.setAttribute('aria-sort', evOrder);
  if (ageHeading.getAttribute('aria-sort') !== ageOrder) ageHeading.setAttribute('aria-sort', ageOrder);

  const existing = new Map([...rows.children].map(row => [row.dataset.bet, row]));
  for (const [key, element] of existing) if (!byBet.has(key)) element.remove();
  let nextRow = null;
  const now = dashboardClock.now();
  for (const row of [...groups].reverse()) {
    const key = betKey(row);
    const expiredBooks = [row, ...row.other_quotes].map(quote => [expiryStatus(quote), Date.parse(quote.liquidity?.valid_until) <= now]);
    const signature = JSON.stringify([row, expiredBooks]);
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
  clearTimeout(venueExpiryTimer);
  const evidence = matchesVenueBookScope(confirmedVenueBooks) ? confirmedVenueBooks : undefined;
  const confirmed = new Map(evidence?.venues.map(entry => [entry.venue, entry]));
  const details = new Map(venues.map(entry => [entry.venue, entry]));
  const names = [...new Set([...details.keys(), ...confirmed.keys()])];
  venueBooks.hidden = names.length === 0;
  const now = dashboardClock.now();
  const followProof = followAgainstVenueZero();
  let nextExpiry = Infinity;
  const summary = names.map(venue => {
    const {expiries = [], access = {}, known_markets: known} = details.get(venue) || {};
    const current = confirmed.get(venue);
    let count, text, lastVerified;
    if (current) {
      const expiry = Date.parse(current.next_expiry_at);
      const newerExactProof = followProof?.venue === venue && followProof.order > 0;
      if (!(expiry <= now) && !newerExactProof) {
        count = current.confirmed_priced_markets;
        if (count > 0 && expiry > now) nextExpiry = Math.min(nextExpiry, expiry);
        text = `${count} confirmed priced ${count === 1 ? 'market' : 'markets'}`;
      } else {
        lastVerified = `Last verified ${current.confirmed_priced_markets} at ${evidenceClock(evidence.read_at)}`;
      }
    } else if (!evidence) {
      // A full response from an earlier API revision can still supply positive
      // evidence. Its elapsed expiry buckets cannot assert a checked zero.
      for (const bucket of expiries) {
        const at = Date.parse(bucket.at);
        if (at > now) {
          count = (count || 0) + bucket.count;
          nextExpiry = Math.min(nextExpiry, at);
        }
      }
      if (count > 0) text = `${count} fresh`;
    }
    const feed = access.activity;
    const streamGap = feed?.last_stream_gap_at && (!feed.last_stream_response_at ||
      Date.parse(feed.last_stream_gap_at) >= Date.parse(feed.last_stream_response_at));
    const health = access.collection === 'source_paused' ? 'Paused'
      : access.collection === 'collection_stopped' ? 'Collection stopped'
      : access.reason === 'prophetx_production_affiliate_key_and_tournament_ids_required' ||
        access.reason === 'prophetx_market_data_entitlement_denied' ? 'Access needed'
        : access.reason ? readable(access.reason) : streamGap ? 'Stream interrupted'
          : feed?.last_response_at ? `Response ${dateTime(feed.last_response_at)}` : 'Collection status unreported';
    return {venue, count, authoritative: Boolean(current), text: text || 'Checking prices', lastVerified, known, health};
  });
  const presentation = JSON.stringify(summary);
  if (presentation !== venuePresentation) {
    venuePresentation = presentation;
    const focused = venueList.contains(document.activeElement) ? document.activeElement.closest('li')?.dataset.venue : null;
    venueList.replaceChildren(...summary.map(({venue, count, authoritative, text, lastVerified, known, health}) => {
      const item = node('li');
      item.dataset.venue = venue;
      const state = node('span', text);
      state.dataset.fresh = count > 0;
      if (authoritative && count !== undefined) state.dataset.confirmedCount = count;
      if (lastVerified) state.title = lastVerified;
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
      if (known !== undefined) item.append(node('span', `${known} known`));
      item.append(node('span', health));
      return item;
    }));
    if (focused) [...venueList.children].find(item => item.dataset.venue === focused)?.querySelector('button')?.focus({preventScroll: true});
  }
  const recheckDue = evidence && venueExpiry?.summary === evidence && venueExpiry.at <= now;
  venueExpiry = Number.isFinite(nextExpiry) ? {summary: evidence, at: nextExpiry} : undefined;
  if (!document.hidden && Number.isFinite(nextExpiry)) {
    venueExpiryTimer = setTimeout(() => renderVenueBooks(venues), Math.ceil(nextExpiry - now));
  }
  if (recheckDue && !document.hidden) {
    if (supportsFocusedUpdates()) refreshFocused();
    else requestRefresh();
  }
}

function render(packet) {
  const visible = visibleRowPosition(rows);
  renderVenueBooks(packet.venue_books);
  renderFollow();
  showAppliedFilters(packet.filters || requestedThresholds);
  savedAsOf.hidden = !savedView();
  savedAsOf.textContent = savedView() && Number.isFinite(Date.parse(packet.read_at)) ? `Snapshot read ${dateTime(packet.read_at)}.` : '';
  const now = dashboardClock.now();
  const ranked = rankedView();
  const page = packet.rows.flatMap(group => {
    const quotes = [group, ...(group.other_quotes || [])].map(row => visibleQuote(row, now)).filter(Boolean);
    if (!quotes.length) return [];
    if (ranked) quotes.sort((a, b) => Number(Boolean(a.upcoming_unranked)) - Number(Boolean(b.upcoming_unranked)) ||
      Number(Boolean(a.last_seen)) - Number(Boolean(b.last_seen)) || (a.last_seen
      ? Date.parse(b.last_seen.stopped_at) - Date.parse(a.last_seen.stopped_at) : evRank(a) - evRank(b)));
    const [first, ...other_quotes] = quotes;
    return [{...first, other_quotes}];
  });
  if (ranked) page.sort((a, b) => Number(Boolean(a.upcoming_unranked)) - Number(Boolean(b.upcoming_unranked)) ||
    Number(Boolean(a.last_seen)) - Number(Boolean(b.last_seen)) ||
    (a.last_seen ? 0 : quoteRank(a) - quoteRank(b)));
  const {page: currentRows, protectedBets} = stablePage(page, packet, now);
  displayedRows = currentRows;
  const needSlate = upcomingView() && !currentRows.length && packet.scheduled_games?.some(game => Date.parse(game.kickoff) > now);
  renderSchedule(needSlate ? packet.scheduled_games : packet.schedule_only, needSlate);
  renderArrivals(packet, now);
  const focused = document.activeElement;
  const focusedBet = focused?.closest('[data-bet]')?.dataset.bet;
  if (!savedView() && packet.offset === offset) {
    const quotes = currentRows.flatMap(row => [row, ...row.other_quotes]);
    rememberRemoved(ranked ? quotes : quotes.filter(row => current(row) && !expiryStatus(row)));
  }
  else updateInspectorStatus();
  reconcileRows(currentRows, page, protectedBets);
  openSnapshot.hidden = !ranked || Boolean(currentRows.length) || needSlate;
  table.hidden = !ranked && !currentRows.length;
  feeNote.hidden = savedView() || !currentRows.some(row => !row.last_seen && row.calculation.net_ev_percent != null && row.liquidity?.fee_mode?.enabled === false);
  if (focusedBet && document.activeElement !== focused) {
    const refreshed = dashboardRow(focusedBet);
    const control = focused.dataset.focusKey ? rowButton(focused.dataset.focusKey, savedView() ? focused.dataset.exactQuote : null) : refreshed?.querySelector('summary');
    const saved = recentButton(focused.dataset.exactQuote);
    (control || refreshed?.querySelector('button') || (saved && (recent.open ? saved : recent.querySelector('summary'))) || reload).focus({preventScroll: true});
  }
  const expiring = currentRows.length !== packet.rows.length;
  const noLive = ranked && currentRows.length && currentRows.every(row => row.last_seen);
  const onlyUnranked = upcomingView() && currentRows.length && currentRows.every(row => row.upcoming_unranked);
  const message = onlyUnranked && packet.live_total === 0
    ? dashboardState(packet, false, false) + ' Showing upcoming markets.'
    : noLive && page.length ? 'No ranked live offers. Showing last-seen quotes.' : dashboardState(packet, page.length, expiring && !ranked);
  if (!boardReadFailed && status.textContent !== message) status.textContent = message;
  pages.hidden = ranked ? !packet.total && !offset : expiring || !currentRows.length;
  previous.hidden = next.hidden = !offset && packet.total <= pageSize();
  const pageStatus = byId('dashboard-page');
  const range = page.length ? `${packet.offset + 1}–${packet.offset + page.length} of ${packet.total} bets` : 'No ranked bets on this page';
  if (pageStatus.textContent !== range) pageStatus.textContent = range;
  previous.disabled = (!ranked && Boolean(read)) || offset === 0;
  next.disabled = (!ranked && Boolean(read)) || offset + pageSize() >= packet.total;
  if (returnQuotePosition) {
    restoreQuotePosition(returnQuotePosition);
    returnQuotePosition = undefined;
  } else if (showFilteredResults) {
    showFilteredResults = false;
    showPhoneResults(currentRows.length ? table : status);
  } else if (visible) {
    adjustViewport(visible.top, dashboardRow(visible.bet), visible.y);
  }
}

function schedule() {
  clearTimeout(refreshTimer);
  if (closed || document.hidden) return;
  refreshTimer = setTimeout(refreshCommitted, 30000);
}

function scheduleDisplay() {
  clearTimeout(displayTimer);
  if (closed || document.hidden || !snapshot) return;
  const now = dashboardClock.now();
  const quotes = [...snapshot.rows.flatMap(row => [row, ...(row.other_quotes || [])]),
    ...(snapshot.tracked_offers || []), ...(snapshot.positive_offers || [])];
  const deadline = Math.min(...quotes.flatMap(row => {
    if (rankedView()) {
      if (upcomingView() && row.upcoming) return [rankedDeadline(row), ...[
        row.eligible_until, row.liquidity?.reference_valid_until, row.saved_reference?.valid_until, row.kickoff,
      ].map(Date.parse)];
      const until = rankedDeadline(row);
      return row.last_seen ? [Date.parse(row.last_seen.expires_at)] : [until, until + lastSeenWindow];
    }
    return [row.eligible_until, row.liquidity?.valid_until, row.liquidity?.reference_valid_until,
      row.dashboard_depth?.valid_until, row.saved_quote?.eligible_until].map(Date.parse);
  }).concat((snapshot.schedule_only || []).map(game => Date.parse(game.kickoff))).filter(at => at > now));
  if (!Number.isFinite(deadline)) return;
  displayTimer = setTimeout(() => {
    if (deadline <= dashboardClock.now()) {
      const kickoff = upcomingView() && quotes.some(row => row.upcoming && Date.parse(row.kickoff) === deadline);
      render(snapshot);
      if (kickoff || !supportsFocusedUpdates()) requestRefresh();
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
  adoptVenueBookSummary(packet);
  const emptyVenues = new Set(packet.confirmed_venue_books?.venues.filter(row => row.confirmed_priced_markets === 0)
    .map(row => row.venue));
  const matching = new Map(packet.tracked_offers.map(row => [venueOfferKey(row), row]));
  const prior = new Map(displayedRows.flatMap(row => [row, ...row.other_quotes])
    .map(row => [venueOfferKey(row), row]));
  const now = dashboardClock.now();
  const resolve = row => {
    const venueEmpty = row.native_source && emptyVenues.has(row.venue);
    if (!pins.has(row.id) && !reconciliation && !venueEmpty) return row;
    const key = venueOfferKey(row);
    const candidate = matching.get(key);
    const refreshed = resolvePinned(prior.get(key) || row,
      venueEmpty && !candidate?.eligibility_reason ? undefined : candidate, now, true);
    return refreshed && {...refreshed, upcoming: row.upcoming};
  };
  const base = reconciliation || snapshot;
  const tracked = reconciliation ? [] : (snapshot.tracked_offers || []).filter(row =>
    !pins.has(row.id) && !emptyVenues.has(row.venue));
  snapshot = {...base,
    rows: base.rows.flatMap(({other_quotes = [], ...row}) => {
      const [first, ...rest] = [row, ...other_quotes].map(resolve).filter(Boolean);
      return first ? [{...first, other_quotes: rest}] : [];
    }),
    tracked_offers: [...tracked, ...packet.tracked_offers],
    positive_offers: packet.positive_offers,
  };
  snapshotPins = reconciliation ? pins : new Set([...snapshotPins, ...pins]);
  focusedReadAt = packet.read_at;
  if (!dashboardClock.observe(packet.read_at, started, packet.pre_read_ms)) render(snapshot);
  scheduleDisplay();
}

async function refreshFocused(retry = false) {
  if (focusedRetry !== undefined) return;
  if (focusedRead) { focusedAgain = true; return; }
  const controller = new AbortController();
  focusedRead = controller;
  const key = snapshotKey;
  const reconciliation = fullReconciliation;
  const pins = focusedPins(reconciliation);
  const {limit, offset, sort, ...scope} = dashboardParams();
  const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(5000)]);
  try {
    const started = performance.now();
    const packet = await get('/api/research/dashboard-live', {...scope, ...(pins.size && {pins: [...pins].join(',')})}, signal);
    if (focusedRead !== controller || closed || document.hidden || snapshotKey !== key) return;
    if (!Number.isFinite(Date.parse(packet.read_at)) || !Array.isArray(packet.tracked_offers) || !Array.isArray(packet.positive_offers) ||
        (packet.confirmed_venue_books && !validVenueBookSummary(packet))) {
      throw Error('Stored live offers unavailable');
    }
    if (compareReadTimes(packet.read_at, snapshot.read_at) < 0 || compareReadTimes(packet.read_at, focusedReadAt) < 0) return;
    const reconcile = reconciliation && reconciliation === fullReconciliation ? reconciliation : undefined;
    if (reconcile) fullReconciliation = undefined;
    adoptFocused(packet, pins, started, reconcile);
  } catch (error) {
    if (focusedRead !== controller || closed || document.hidden) return;
    if (error.status === 503 && !retry) {
      // One catch-up is enough for every notice observed during admission pressure.
      focusedAgain = false;
      focusedRetry = setTimeout(() => {
        focusedRetry = undefined;
        if (supportsFocusedUpdates()) refreshFocused(true);
      }, 1000);
    } else requestRefresh();
  } finally {
    if (focusedRead === controller) {
      focusedRead = undefined;
      if (focusedAgain && focusedRetry === undefined && supportsFocusedUpdates() && !closed && !document.hidden) {
        focusedAgain = false;
        refreshFocused();
      }
    }
  }
}

function stopFocusedRead() {
  clearTimeout(focusedRetry);
  focusedRetry = undefined;
  focusedRead?.abort();
  focusedRead = undefined;
  focusedAgain = false;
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

function connectUpdates() {
  if (closed || document.hidden || typeof EventSource === 'undefined') return;
  const query = new URLSearchParams();
  if (!followed) for (const name of ['sport', 'family']) if (field(name).value) query.set(name, field(name).value);
  const stream = new EventSource('/api/research/dashboard-updates?' + query);
  updates = stream;
  stream.onmessage = () => {
    if (updates !== stream) return;
    updatesDelay = initialUpdatesDelay;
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
    updatesRetryTimer = setTimeout(connectUpdates, updatesDelay);
    updatesDelay = Math.min(updatesDelay * 2, maxUpdatesDelay);
  };
}

async function get(path, params, signal) {
  const response = await fetch(path + '?' + new URLSearchParams(params), {cache: 'no-store', signal});
  if (!response.ok) throw Object.assign(Error('Stored prices unavailable'), {status: response.status});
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
  const pins = new Set();
  if (!resetOrder && rankedView()) {
    const controls = [...rows.querySelectorAll('details[open] [data-focus-key]')];
    const offers = [...controls.map(control => activationOffers.get(control)), ...displayedRows];
    for (const row of offers) {
      if (row && /^[0-9a-f]{64}$/.test(row.id)) pins.add(row.id);
      if (pins.size === 100) break;
    }
  }
  const matchingSnapshot = snapshot && snapshotKey === JSON.stringify(params);
  const currentRequest = () => read === controller && !closed &&
    !(matchingSnapshot && snapshot.focused_updates && epoch !== connectionEpoch);
  if (!snapshot && (!boardReadFailed || resetOrder)) {
    status.textContent = broad ? 'Reading latest saved snapshot…' : upcomingView() ? 'Reading upcoming markets…' : 'Reading ranked live offers…';
  }
  try {
    let requestStarted = performance.now();
    const live = rankedView() ? {live: '1', ...(pins.size && {pins: [...pins].join(',')})} : {};
    let packet = await get('/api/research/dashboard', {...params, ...live}, signal);
    if (!currentRequest()) return;
    if (matchingSnapshot && compareReadTimes(packet.read_at, snapshot.read_at) < 0) return;
    if (matchingSnapshot && compareReadTimes(packet.read_at, focusedReadAt) < 0) {
      // Keep structural reconciliation moving during steady traffic. Its rows
      // need a new exact read before adopting an older full frame.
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
    fullReconciliation = undefined;
    if (!dashboardClock.observe(packet.read_at, requestStarted, packet.pre_read_ms)) render(packet);
    scheduleDisplay();
  } catch (error) {
    if (!currentRequest()) return;
    boardReadFailed = true;
    refreshAfterRead = false;
    const preserve = (broad || rankedView()) && matchingSnapshot && snapshotKey === JSON.stringify(params);
    if (!preserve) {
      snapshot = snapshotKey = undefined;
      snapshotPins.clear();
      displayedRows = [];
      rememberRemoved([]);
      rows.replaceChildren();
      renderVenueBooks();
      feeNote.hidden = savedAsOf.hidden = true;
      table.hidden = !rankedView();
      pages.hidden = true;
    }
    openSnapshot.hidden = !rankedView() || Boolean(rows.children.length);
    const failure = broad ? (error.name === 'TimeoutError' ? 'Saved snapshot request timed out.' : 'Saved snapshot could not be read.')
      : 'Live offers could not be read.';
    status.textContent = failure + (preserve ? ' Showing the last successful read.' : broad ? '' : ' Reload Dashboard to try again.');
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
  recovery.hidden = true;
  snapshot = snapshotKey = undefined;
  focusedReadAt = undefined;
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
  feeNote.hidden = true;
  savedAsOf.hidden = true;
  openSnapshot.hidden = true;
  table.hidden = !rankedView();
  pages.hidden = true;
  updateHeading();
  if (resubscribe) watchUpdates();
  refresh();
  if (resubscribe && coverage.open) refreshCoverage();
}
function changeSelection() {
  offset = 0;
  writeLocation();
  showFilteredResults = true;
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
  changeSelection();
};
clear.onclick = () => {
  for (const name of filterNames) field(name).value = '';
  gameSearch = ageSort = field('search').value = '';
  requestedThresholds = {...liveDefaults};
  writeThresholdInputs();
  changeSelection();
  field('sport').focus({preventScroll: true});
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
    clearTimeout(venueExpiryTimer);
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
  clearTimeout(venueExpiryTimer);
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
readLocation();
table.hidden = !rankedView();
if (location.hash === '#diagnostics') byId('diagnostics').open = true;
watchUpdates();
refresh();
