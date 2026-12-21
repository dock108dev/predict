import {ageNode, updateRelativeAges} from './board-elements.js';
import {betKey, compareReadTimes, mergeCommittedOffers, venueOfferKey, withLiveRanking, withPreparedCompatibility} from './dashboard-committed.js';
import {deliveryHeaders, inViewport, markDelivery, noteDeliveryResponse, quoteClock} from './dashboard-delivery.js';
import {opposingLegs} from './dashboard-pairs.js';
import {afterFeeOdds, calculationReason, lastKnownSportsbookEV, quoteDeadlineReason, quoteExecutionReason, referenceComparisons, novigDepth} from './dashboard-price-evidence.js';
import {verificationBookReason, verificationPaperCard, verificationProductionCard, verificationReason,
  verificationSavedCard} from './dashboard-verification.js';
import {targetProfitSummary} from './dashboard-win-target.js';
import {nativeHistoryPanel} from './data-market.js';
import {clock} from './desk-preferences.js';
import {isRowClick} from './workspace-ui.js';
import {adjustViewport, captureQuotePosition, rememberQuotePosition, showPhoneResults, takeQuotePosition,
  visibleDashboardRow, visibleRowPosition} from './dashboard-position.js';
import {quoteFeeAssumption} from './pregame-evidence.js';
import {bookName} from './pregame-labels.js';
import {coverageRows, dashboardAmountDetails, depthFeeAssumption, evidenceClock, liquidityDetails, modeledSizeSummary} from './pregame-liquidity.js';
import {nativeVenuePrice} from './pregame-prices.js';
import {amountResearch, lastAmountEvaluation} from './research-tools.js';
import {dateTime, number, percent, priceWithAmerican, readable, selection} from './workspace-format.js';
import {rememberDashboardScan} from './workspace-nav.js';
import {quoteFreshnessChanges, quoteLaneAlert, quoteLaneChanges, quoteLaneNames, quoteLaneReason, quoteLaneStage, quoteLaneState,
  quoteLanes, quoteWasInterrupted} from './workspace-quote-lanes.js';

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
const effectiveBasis = byId('dashboard-effective-basis');
const liveFilterControls = byId('dashboard-live-filters');
const savedAsOf = byId('dashboard-saved-as-of');
const snapshotLabel = savedAsOf.querySelector('span');
const snapshotTime = savedAsOf.querySelector('time');
const quoteFeeds = byId('dashboard-quote-feeds');
const openSnapshot = byId('dashboard-open-snapshot');
const clear = byId('dashboard-clear');
const inspector = byId('dashboard-inspector');
const inspectorStatus = byId('dashboard-inspector-status');
const inspectorVenues = byId('dashboard-inspector-venues');
const inspectorVenueList = inspectorVenues.querySelector('ul');
const inspectorMeta = byId('dashboard-inspector-meta');
const inspectorOdds = byId('dashboard-odds-comparison');
const inspectorActions = byId('dashboard-inspector-actions');
const inspectorVerify = node('button', 'Verify quote', 'research-button');
inspectorVerify.id = 'dashboard-inspector-verify';
inspectorVerify.type = 'button';
const verification = byId('dashboard-verification');
const verificationStatus = byId('dashboard-verification-status');
const verificationResults = byId('dashboard-verification-results');
const inspectorReferences = byId('dashboard-reference-comparison');
const inspectorPricing = byId('dashboard-pricing-evidence');
const inspectorHistory = byId('dashboard-inspector-history');
const inspectorBack = byId('dashboard-back');
const content = byId('dashboard-inspector-content');
const inspectorDetails = byId('dashboard-inspector-details');
const inspectorEvidence = byId('dashboard-inspector-evidence');
const recent = byId('dashboard-recent-evidence');
const recentList = byId('dashboard-recent-quotes');
const coverage = byId('dashboard-liquidity-coverage');
const support = byId('dashboard-support');
const boardCoverage = byId('dashboard-board-coverage');
const coverageStatus = byId('dashboard-liquidity-status');
const coverageContent = byId('dashboard-liquidity-content');
const coverageRefresh = byId('dashboard-liquidity-refresh');
const evHeading = byId('dashboard-ev-heading');
const table = byId('dashboard-table');
const pages = byId('dashboard-pages');
const feeNote = byId('dashboard-fee-note');
const venueBooks = byId('dashboard-venue-books');
const venueList = byId('dashboard-venue-list');
const scheduleOnly = byId('dashboard-schedule-only');
const scheduleGames = byId('dashboard-schedule-games');
const arrivalsPanel = byId('dashboard-new-offers');
const arrivalsList = byId('dashboard-new-list');
const renderedQuotes = new WeakMap();
const activationOffers = new WeakMap();
const recentQuotes = new Map();
const recentQuoteLimit = 12;
const filterNames = ['sport', 'horizon_hours', 'family', 'venue', 'view', 'sort'];
const liveDefaults = Object.freeze({min_depth_usd: '25', odds_min: '-300', odds_max: '300'});
const thresholdNames = Object.keys(liveDefaults);
const defaultPageSize = '50';
const initialUpdatesDelay = 2000;
const maxUpdatesDelay = 15000;
const snapshotWaitingDelay = 15000;
const worktableReadDelay = 5000;
const updateBatchDelay = 200;
const focusedBatchDelay = 50;
const field = name => filters.elements.namedItem(name);
const pageSize = () => Number(field('rows').value);
const savedView = () => field('view').value === 'all';
const upcomingView = () => !field('view').value;
const rankedView = () => upcomingView() || field('view').value === 'ranked';
const sortsByEV = () => rankedView() && !field('sort').value;
const searchText = () => field('search').value.trim();
const isMarketCoverage = location.pathname === '/admin' || location.hash === '#diagnostics';
const dashboardWindowKey = 'predict-dashboard-window-v1';
let restoreWindow;
try { restoreWindow = JSON.parse(sessionStorage.getItem(dashboardWindowKey)); } catch {}
let offset = 0;
let requestedThresholds = {...liveDefaults};
let filterOdds = false;
let snapshot;
let snapshotKey;
let snapshotWaiting = false;
let usingWorktable = false;
let snapshotPins = new Set();
let visibleQuotes = new Map();
let displayedRows = [];
let boardReadFailed = false;
const publicationRevisions = new Map();
let activation;
let activationRelease;
let refreshAfterActivation = false;
let positiveOffers;
let arrivals = new Map();
let arrivalsPacket;
let read;
const commitsDuringRead = new Map();
let pendingHeadRefresh;
let overflowDuringRead = false;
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
let verificationRead;
let verificationPaperRead;
let verificationExpiry;
let returnQuotePosition;
let showFilteredResults = false;
let evidenceRead;
let coverageRead;
let coverageRetryTimer;
let coverageRetryDelay = initialUpdatesDelay;
let lastCoverage;
const dashboardClock = quoteClock();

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
  field('search').value = (query.get('board_search') || '').slice(0, 120);
  for (const name of [...filterNames, 'rows']) {
    const control = field(name);
    const value = query.get('board_' + name);
    control.value = [...control.options].some(option => option.value === value)
      ? value : name === 'rows' ? defaultPageSize : '';
  }
  const savedOffset = Number(query.get('board_offset'));
  offset = Number.isInteger(savedOffset) && savedOffset > 0 && savedOffset <= 2147483647 ? savedOffset : 0;
  filterOdds = query.get('board_filter_odds') === '1' || query.has('board_odds_min') || query.has('board_odds_max');
  requestedThresholds = validatedThresholds(Object.fromEntries(thresholdNames.map(name =>
    [name, query.get('board_' + name) || liveDefaults[name]]))) || {...liveDefaults};
  writeThresholdInputs();
  updateHeading();
  rememberMarketNavigation(query);
}

function rememberMarketNavigation(query) {
  if (isMarketCoverage) return;
  const coverage = new URLSearchParams({section:'market-coverage'});
  for (const [name, value] of query) if (name.startsWith('board_')) coverage.set(name, value);
  coverage.delete('board_offset');
  byId('dashboard-reference-issue').href = '/admin?' + coverage;
  rememberDashboardScan(query);
}

function showAppliedFilters(effective = requestedThresholds) {
  const active = ['sport', 'family', 'venue'].map(name => {
    const control = field(name);
    return control.value ? control.selectedOptions[0].textContent : '';
  }).filter(Boolean);
  if (rankedView()) {
    const amount = number(effective.min_depth_usd) ?? Number(liveDefaults.min_depth_usd);
    active.push(`${cash.format(amount).replace(/\.00$/, '')} minimum size to rank`);
  } else if (savedView()) {
    active.push('Main and alternate lines');
  }
  applied.textContent = active.join(' · ');
  applied.hidden = !active.length;
}

function updateHeading() {
  const labels = {ranked: 'Ranked EV', all: 'Latest saved snapshot', fresh: 'Posted prices', unavailable: 'Offers with EV unavailable'};
  byId('dashboard-opportunities').textContent = isMarketCoverage ? 'Market coverage' : labels[field('view').value] || 'Upcoming markets';
  const saved = savedView();
  byId('dashboard-venue-heading').textContent = saved || upcomingView() ? 'Venue' : 'Best venue';
  byId('dashboard-posted-heading').textContent = saved ? 'Saved odds' : 'Posted';
  byId('dashboard-fair-heading').textContent = saved ? 'Saved fair odds' : 'Fair odds';
  evHeading.textContent = saved ? 'Saved EV' : upcomingView() ? 'Recorded EV' : 'Net EV';
  evHeading.setAttribute('aria-label', evHeading.textContent);
  byId('dashboard-book-heading').textContent = saved ? 'Book status' : upcomingView() ? 'Observed size' : 'Size at ask';
  liveFilterControls.hidden = !rankedView();
  for (const name of thresholdNames) field(name).disabled = !rankedView();
  byId('dashboard-depth-filter').hidden = !rankedView();
  clear.hidden = !searchText() && !filterOdds && !filterNames.some(name => field(name).value) &&
    thresholdNames.every(name => requestedThresholds[name] === liveDefaults[name]);
  showAppliedFilters();
}

function writeLocation(replace = false) {
  const url = new URL(location.href);
  for (const [name, value] of [...filterNames.map(name => [name, field(name).value]),
    ['search', searchText()],
    ['rows', field('rows').value === defaultPageSize ? '' : field('rows').value], ['offset', offset],
    ['filter_odds', filterOdds ? '1' : ''], ...thresholdNames.map(name =>
      [name, requestedThresholds[name] === liveDefaults[name] ? '' : requestedThresholds[name]])]) {
    if (value) url.searchParams.set('board_' + name, value);
    else url.searchParams.delete('board_' + name);
  }
  if (url.href !== location.href) history[replace ? 'replaceState' : 'pushState'](null, '', url);
  rememberMarketNavigation(url.searchParams);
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
  td.className = ['market-game', 'market-bet', 'market-venue', 'market-price market-posted',
    'market-price market-effective', 'market-price market-fair', 'market-price market-ev',
    'market-size', 'market-age'][tr.cells.length];
  td.append(...values);
  tr.append(td);
}

function venuePrice(row) {
  if (row.native_source) return nativeVenuePrice(row);
  return priceWithAmerican(row.posted?.value, row.posted?.units || 'units unknown', row.display?.posted_odds, row.venue);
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

function priceBasis(depth) {
  const budget = number(depth?.intended_stake_usd);
  const profit = number(depth?.target_profit_usd);
  return profit !== null ? `${cash.format(profit)} net win` : budget !== null ? `${cash.format(budget)} stake` : null;
}

function showReferences(reference) {
  const options = referenceComparisons(reference);
  const signature = JSON.stringify([options, reference?.selection_policy]);
  if (inspectorReferences.dataset.signature === signature) return;
  inspectorReferences.dataset.signature = signature;
  if (!options.length) {
    inspectorReferences.replaceChildren();
    return;
  }
  const details = node('details', undefined, 'dashboard-references');
  details.open = inspectorReferences.querySelector('details')?.open || false;
  details.append(node('summary', `Sportsbook references (${options.length})`));
  const grid = node('table', undefined, 'dashboard-reference-table');
  const header = node('thead'), headings = node('tr'), body = node('tbody');
  for (const label of ['Sportsbook', 'This side', 'Other side', 'Fair odds', 'Price time']) {
    const column = node('th', label);
    column.scope = 'col';
    headings.append(column);
  }
  header.append(headings);
  const chance = new Intl.NumberFormat('en-US', {style:'percent', maximumFractionDigits:4});
  for (const choice of options) {
    const entry = node('tr'), book = node('th', bookName(choice.book));
    book.scope = 'row';
    if (choice.selected) book.append(node('small', 'Selected'));
    const side = price => {
      const cell = node('td', price ? priceWithAmerican(price.price_american) : 'Unavailable');
      if (price?.side) cell.append(node('small', readable(price.side)));
      return cell;
    };
    const probability = number(choice.probability);
    const fair = node('td', choice.odds || 'Unavailable');
    if (probability !== null) fair.append(node('small', chance.format(probability)));
    const clocks = node('td');
    for (const price of [choice.take, choice.opposite].filter(Boolean)) {
      const clock = price.price_source_at || price.source_at;
      clocks.append(node('small', `${readable(price.side)} · ${dateTime(clock)}`));
    }
    if (!clocks.childElementCount) clocks.textContent = 'Unavailable';
    entry.append(book, side(choice.take), side(choice.opposite), fair, clocks);
    body.append(entry);
  }
  grid.append(header, body);
  details.append(grid, node('p', reference.selection_policy === 'lowest-no-vig-two-trusted-books-2'
    ? 'Each pair’s implied win probabilities are divided by their sum. Predict uses the lowest eligible fair win probability.'
    : 'Fair probability is calculated from the two recorded prices for the same line.', 'research-muted'));
  inspectorReferences.replaceChildren(details);
}

function showPricingMath(depth) {
  const amount = value => {
    const dollars = number(value);
    return dollars === null ? null : cash.format(dollars);
  };
  const win = depth?.modeled_cashflows?.win;
  const fee = amount(win?.total_fee_usd || depth?.modeled_fee_usd);
  const options = [
    ['Sizing basis', priceBasis(depth)],
    ['Cash committed', amount(depth?.modeled_stake_usd)],
    ['Gross payout on a win', amount(win?.gross_receipt_usd)],
    ['Fees on a win', fee && (depth.fee_is_upper_bound ? 'Up to ' : '') + fee],
    ['Entry fee', amount(depth?.modeled_entry_fee_usd)],
    ['Net payout on a win', amount(win?.net_receipt_usd || depth?.modeled_win_receipt_usd)],
    ['Net profit on a win', amount(win?.net_profit_usd || depth?.modeled_win_profit_usd)],
    ['Expected profit', amount(depth?.modeled_expected_profit_usd)],
  ].filter(([, value]) => value !== null);
  const signature = JSON.stringify(options);
  if (inspectorPricing.dataset.signature === signature) return;
  inspectorPricing.dataset.signature = signature;
  const details = node('details', undefined, 'dashboard-references');
  details.open = inspectorPricing.querySelector('details')?.open || false;
  if (options.length > 1) details.append(node('summary', 'Pricing calculation'), facts(options));
  inspectorPricing.replaceChildren(...(details.childElementCount ? [details] : []));
}

function showOddsComparison(row, {reference, fair = row.display?.fair_odds, saved = false, fairSaved = saved, recorded = false,
  depth = row.savedLiquidity || row.liquidity, value = ev(row)} = {}) {
  const label = saved ? 'Saved ask' : 'Venue ask';
  const selectedBook = reference?.book || (fair && (row.fair_is_saved ? row.saved_reference?.book : row.reference_book));
  const effective = afterFeeOdds(depth);
  const feeMode = depth?.fee_mode?.enabled;
  const feeBasis = feeMode === false ? 'Fees excluded' : effective ? priceBasis(depth) : null;
  const comparison = [
    [label, postedPriceNode(row)],
    [recorded && saved ? 'Saved after fees' : 'After fees', effective || 'Unavailable', feeBasis],
    [fairSaved ? 'Saved fair odds' : 'Fair odds', reference?.fair_odds || fair || 'Unavailable',
      selectedBook ? bookName(selectedBook) : fair ? 'Reference unavailable' : null],
    [recorded ? 'Recorded EV' : feeMode === false ? 'EV before fees' : feeMode === true ? 'Net EV' : 'Recorded EV', value || 'Unavailable'],
  ];
  inspectorOdds.replaceChildren(...comparison.map(([label, value, note]) => {
    const item = node('div'), detail = node('dd');
    detail.append(value);
    item.append(node('dt', label), detail);
    if (note) item.append(node('small', note));
    return item;
  }));
  showReferences(reference);
  showPricingMath(depth);
}

function bet(row) {
  return selection(row);
}

const quoteKey = row => `${row.pull_id}:${row.id}`;
const focusKey = row => row.native_source ? JSON.stringify([betKey(row), row.venue, row.id]) : quoteKey(row);
const exactKey = row => JSON.stringify([row.market_id, row.pull_id, row.id, row.revision]);
const instrumentKey = row => JSON.stringify([row.market_id, row.venue, row.id]);
const gameStart = row => Math.min(Date.parse(row.kickoff),
  Date.parse(row.member_start) || Infinity, Date.parse(row.source_start) || Infinity);
const marketDeadline = row => row.eligible_until_reason === 'market_lifecycle'
  ? Math.min(gameStart(row), Date.parse(row.eligible_until)) : gameStart(row);
const productionAuthority = row => row.quote_authority?.environment === 'production' ? row.quote_authority : undefined;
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
  return marketDeadline(row) > now && !quoteDeadlineReason(productionAuthority(row), now) ? row : null;
}

function readableUpcoming(row, now, prior) {
  const fresh = row.book_status === 'fresh' && current(row);
  const interrupted = row.book_status === 'needs_recheck' && !row.saved_price?.posted;
  const saved = row.saved_price || prior?.saved_price || (prior?.display.posted_odds ? {
    posted: prior.posted, odds: prior.display.posted_odds,
    as_of: prior.saved_price_at || prior.times?.source_at || prior.times?.received_at,
  } : null);
  const savedReference = row.saved_reference || prior?.saved_reference;
  const currentFair = (!row.fair_is_saved && row.display.fair_odds) ||
    (row.saved_reference?.valid_until && row.saved_reference.odds);
  const savedFair = savedReference?.odds || (row.fair_is_saved && row.display.fair_odds);
  const historicalFair = !currentFair && Boolean(savedFair);
  const referenceIssue = currentFair ? null : calculationReason(row.calculation?.reason || row.eligibility_reason) ||
    'No exact sportsbook reference';
  return {...row, upcoming_unranked: true, saved_price: saved, saved_reference: savedReference,
    price_is_saved: !fresh && Boolean(saved), saved_price_at: !fresh ? saved?.as_of : row.saved_price_at,
    fair_is_saved: historicalFair, referenceIssue,
    posted: fresh || interrupted ? row.posted : saved?.posted || {},
    display: {...row.display, posted_odds: fresh || interrupted ? row.display.posted_odds : saved?.odds,
      fair_odds: currentFair || savedFair || null}};
}

function expireQuote(row, now) {
  const authority = productionAuthority(row);
  if (Date.parse(authority?.reference_valid_until) <= now) {
    row = {...row, fair_is_saved: true, reference_status: 'last_known',
      saved_reference: row.saved_reference && {...row.saved_reference, valid_until: null}};
  }
  if (row.last_seen || ['withdrawn', 'needs_recheck'].includes(row.book_status)) return row;
  const reason = quoteDeadlineReason(authority, now);
  if (!reason) return row;
  const bookExpired = reason === 'native_book_confirmation_expired';
  const savedPrice = row.saved_price || (row.display.posted_odds && {
    posted: row.posted, odds: row.display.posted_odds, as_of: quoteAgeClock(row),
  });
  return {...row, book_status: bookExpired ? 'expired' : row.book_status, upcoming_unranked: true,
    eligibility_reason: reason, saved_price: savedPrice,
    ranked_until: undefined, dashboard_depth: undefined,
    liquidity: bookExpired ? unknownLiquidity(row.liquidity, reason) : row.liquidity,
    display: {...row.display, net_ev: null},
    calculation: {...row.calculation, status: 'unavailable', reason, net_ev_ratio: null, net_ev_percent: null}};
}

function visibleQuote(row, now) {
  if (savedView()) {
    const saved = row.saved_quote || row;
    return {...row, savedSnapshot: true,
      posted: saved.posted || {}, display: saved.display || {}, calculation: saved.calculation || {},
      times: saved.times, savedLiquidity: saved.liquidity};
  }
  row = expireQuote(retainedCalculation(row), now);
  if (upcomingView() && row.upcoming) {
    if (!(gameStart(row) > now)) return null;
    const quote = !row.upcoming_unranked && marketDeadline(row) > now ? row : readableUpcoming(row, now, row);
    return {...quote, observed_board: true};
  }
  if (rankedView()) return rankedQuote(row, now);
  return current(row) && row.book_status !== 'expired' ? row : null;
}

function quoteStatus(row) {
  const deadline = !row.savedSnapshot && quoteDeadlineReason(productionAuthority(row), dashboardClock.now());
  if (deadline) return eligibilityLabel(deadline);
  if (row.eligibility_reason) return eligibilityLabel(row.eligibility_reason);
  if (row.last_seen) return ({closed: 'Market closed', withdrawn: 'Quote withdrawn',
    replaced: 'Quote replaced', interrupted: 'Venue feed interrupted'})[row.last_seen.reason]
    || readable(row.last_seen.reason);
  if (row.book_status === 'withdrawn') return 'Quote withdrawn';
  if (marketDeadline(row) <= dashboardClock.now()) return 'Market closed';
  if (interruptedPrice(row)) return 'Last known price';
  if (row.book_status === 'needs_recheck') return 'Venue feed interrupted';
  return null;
}

function delayedSnapshot(packet = snapshot) {
  const previousExecutionRules = packet?.snapshot_built_at && !packet.worktable && packet.schema === 'predict-dashboard-1';
  return previousExecutionRules || packet?.snapshot_state === 'delayed';
}

function deliveryDue(packet = snapshot, now = dashboardClock.now()) {
  return Date.parse(packet?.delivery_due_at || packet?.snapshot_valid_until) <= now;
}

function expiredWorktable(packet = snapshot, now = dashboardClock.now()) {
  return packet?.worktable && (packet.snapshot_state === 'expired' || Date.parse(packet.snapshot_expires_at) <= now);
}

const freshnessNoticeMs = 5 * 60_000;

function pastFreshnessNotice(at, now = dashboardClock.now()) {
  return now - Date.parse(at) > freshnessNoticeMs;
}

function boardPublishedAt(packet) {
  return packet?.snapshot_built_at || packet?.read_at;
}

const expiredBoardMessage = 'Board refresh delayed. Waiting for an updated board.';

function verificationRank(row) {
  return liveEV(row) ? 0 : row.last_seen ? 2 : 1;
}

function savedBoard() {
  return boardReadFailed || snapshot?.snapshot_state === 'refreshing' ||
    delayedSnapshot() || deliveryDue() || expiredWorktable();
}

function savedLiveRow(row) {
  // Page delivery is separate from the prices and calculation in a published offer.
  return Boolean(!row.savedSnapshot && row.legacy_execution);
}

function liveEV(row) {
  return !row.savedSnapshot && !row.last_seen && !row.upcoming_unranked && !row.eligibility_reason &&
    !quoteDeadlineReason(productionAuthority(row), dashboardClock.now()) &&
    !interruptedPrice(row) && !interruptedReference(row) &&
    !savedLiveRow(row) && ['positive', 'negative', 'zero'].includes(row.calculation.status) &&
    (!row.book_status || row.book_status === 'fresh') && ev(row) !== 'EV unavailable';
}

function interruptedPrice(row) {
  return !row?.savedSnapshot && quoteWasInterrupted(row?.times?.quote_lane, row?.times?.confirmed_at);
}

function interruptedReference(row) {
  const checked = row?.reference_checked_at || row?.reference_as_of;
  return !row?.savedSnapshot && Boolean(checked) && quoteWasInterrupted('sportsgameodds', checked);
}

function interruptedEstimate(row) {
  if (interruptedPrice(row)) return node('p', 'Current size unavailable for the last known price.');
  if (interruptedReference(row)) return node('p', 'Current EV unavailable for the last known sportsbook reference.');
  return null;
}

function eligibilityLabel(reason) {
  return ({native_game_started: 'Market closed', native_schedule_changed: 'Schedule changed',
    native_market_withdrawn: 'Quote withdrawn', native_market_halted: 'Market halted or closed',
    native_book_gap: 'Venue feed interrupted', native_book_confirmation_expired: 'Saved venue confirmation window ended',
    confirmed_empty: 'No displayed size',
    reference_withdrawn: 'Fair reference withdrawn',
    reference_revision_changed: 'Fair reference updated', below_minimum_size: 'Below minimum size',
    odds_outside_range: 'Outside odds range', book_unobserved: 'No current book',
    native_identity_changed: 'Instrument changed', fee_mode_changed: 'Fee settings changed',
    valuation_unavailable: 'EV unavailable', current_offer_unavailable: 'Current offer unavailable'})[reason] || calculationReason(reason);
}

function showOpeningQuote(row, replaced = false) {
  const now = dashboardClock.now();
  const expiry = quoteDeadlineReason(productionAuthority(row), now);
  const saved = Boolean(replaced || savedLiveRow(row) || row.savedSnapshot || row.price_is_saved || row.last_seen ||
    expiry === 'native_book_confirmation_expired' || marketDeadline(row) <= now || interruptedPrice(row));
  const fairSaved = saved || Boolean(row.fair_is_saved || expiry || interruptedReference(row));
  showOddsComparison(row, {saved, fairSaved, recorded: fairSaved});
}

function updateInspectorStatus() {
  if (!selectedQuote) return;
  const {row} = selectedQuote;
  if (!currentChecksAllowed()) {
    for (const action of verificationResults.querySelectorAll('button')) action.disabled = true;
  }
  const displayed = visibleQuotes.get(venueOfferKey(row));
  const currentRevision = displayed && exactKey(displayed) === exactKey(row) ? displayed : row;
  if (selectedQuote.quoteUpdates) {
    // The board can replace a quote before either opening request finishes.
    // Two different revisions can have the same second-resolution source clock.
    if (selectedQuote.opening) {
      const instrument = instrumentKey(row);
      const replaces = quote => quote.revision && quote.revision !== row.revision &&
        !quote.last_seen && instrumentKey(quote) === instrument;
      if (!selectedQuote.replaced && displayedRows.some(group => replaces(group) || group.other_quotes?.some(replaces))) {
        selectedQuote.replaced = true;
        selectedQuote.lastStatus = 'Quote replaced';
        selectedQuote.quoteUpdates.dispatchEvent(new CustomEvent('invalidate', {
          detail: {revision: row.revision, readAt: Date.parse(focusedReadAt || snapshot?.read_at)},
        }));
        selectedQuote.quoteUpdates.dispatchEvent(new Event('refresh'));
      }
      showOpeningQuote(row, selectedQuote.replaced);
    }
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
    row.display?.fair_odds, row.fair_is_saved, ev(row), savedLiveRow(row), liveEV(row)])]);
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
    const valuation = live ? liveEV(row) ? ev(row) : 'EV unavailable' : 'Saved quote';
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
  if (isMarketCoverage) return;
  const offer = row => row && {...row, other_quotes: undefined};
  const saved = {
    search: location.search,
    selection: offer(selection?.row),
    position: selection?.position || visibleRowPosition(rows) || {y: window.scrollY},
    compared: inspectorVenues.open,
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
    if (selectedQuote?.quoteUpdates && identity === venueOfferKey(selectedQuote.row) && next) {
      const stopped = next.last_seen?.reason;
      const referenceChanged = next.eligibility_reason !== row.eligibility_reason &&
        ['reference_withdrawn', 'reference_revision_changed'].includes(next.eligibility_reason);
      const stoppedReason = referenceChanged ? next.eligibility_reason : exactKey(next) === key && stopped !== row.last_seen?.reason && {
        withdrawn: 'native_market_withdrawn', replaced: 'native_observation_superseded', closed: 'native_game_started',
      }[stopped];
      if (stoppedReason || exactKey(next) !== key && !confirmedSameState) {
        selectedQuote.quoteUpdates.dispatchEvent(new CustomEvent('invalidate', {
          detail: {revision: row.revision, reason: stoppedReason, readAt: Date.parse(focusedReadAt || snapshot?.read_at)},
        }));
        if (exactKey(selectedQuote.row) === key) selectedQuote.lastStatus = stoppedReason ? quoteStatus(next) : 'Quote replaced';
      }
    }
    if ((next && exactKey(next) === key) || confirmedSameState || recentQuotes.has(key)) continue;
    if (rankedView()) {
      if (selectedQuote && !selectedQuote.quoteUpdates && exactKey(selectedQuote.row) === key) {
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

function quoteAgeClock(row) {
  if (row.price_is_saved && row.saved_price_at) return row.saved_price_at;
  if (row.venue === 'novig') return row.times?.source_at || row.times?.received_at;
  return row.times?.confirmed_at || row.times?.source_at ||
    (row.native_source ? row.times?.received_at : undefined);
}

function showQuoteAge(row, now = dashboardClock.now()) {
  return row.savedSnapshot || pastFreshnessNotice(quoteAgeClock(row), now);
}

function quoteAge(row) {
  if (row.price_is_saved && row.saved_price_at) return ageNode(row.saved_price_at, 'Last seen ', dashboardClock.now());
  if (row.venue === 'novig') return ageNode(quoteAgeClock(row), 'Observed ', dashboardClock.now());
  if (row.times?.confirmed_at) {
    const now = dashboardClock.now();
    const confirmation = ageNode(row.times.confirmed_at, 'Confirmed ', now);
    confirmation.title = `${readable(row.times.confirmation_basis)} · ${evidenceClock(row.times.confirmed_at)}`;
    return confirmation;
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
  if (row.observed_board) {
    if (row.venue === 'novig' && row.book_status === 'fresh' && !row.price_is_saved &&
        row.eligibility_reason === 'confirmed_empty') {
      return node('span', 'No current ask', 'dashboard-book-cue');
    }
    const witness = row.saved_price;
    const price = witness?.revision && witness.revision !== row.revision && !row.price_is_saved ? null : witness;
    const purchase = number(price?.observed_purchase_usd ?? row.liquidity?.best_level_purchase_usd ??
      (row.venue === 'novig' ? null : row.dashboard_depth?.available_purchase_usd));
    const quantity = number(price?.observed_quantity ??
      (row.venue === 'novig' && !row.price_is_saved ? row.liquidity?.best_level_quantity : null));
    const size = purchase ?? (row.venue === 'prophetx' ? quantity : null);
    const modeled = number(row.liquidity?.modeled_stake_usd);
    const known = size !== null ? cash.format(size) : quantity !== null
      ? `${quantity.toLocaleString('en-US', {maximumFractionDigits: 6})} units`
      : modeled !== null ? `${cash.format(modeled)} supported` : 'Size not recorded';
    const depth = row.venue === 'novig' && novigDepth(quantity, row.posted?.native_price_probability);
    const cue = node('span', depth && size === null ? depth : known, 'dashboard-book-cue');
    if (depth && size !== null) cue.append(node('small', depth));
    if (depth) cue.dataset.depthRevision = price?.revision || row.revision;
    if (row.last_seen || row.book_status === 'withdrawn') cue.append(node('small', quoteStatus(row)));
    else if (row.book_status === 'expired' || row.price_is_saved || interruptedPrice(row))
      cue.append(node('small', 'Saved depth'));
    else if (row.book_status === 'fresh' && row.quote_authority?.environment === 'production') {
      cue.append(node('small', 'Current book'));
    }
    return cue;
  }
  if (interruptedPrice(row)) return node('span', 'Current size unavailable', 'dashboard-book-cue');
  const liquidity = row.dashboard_depth || row.liquidity;
  const size = liquidity?.size_status || liquidity?.status;
  const supported = number(row.dashboard_depth ? liquidity?.available_purchase_usd : liquidity?.modeled_stake_usd);
  const observedSize = supported > 0 && liquidity.reason !== 'fee_mode_changed' && ['full_size', 'partial_size'].includes(size)
    ? cash.format(supported) + (row.dashboard_depth ? '' : ' supported') : null;
  if (savedLiveRow(row)) return node('span', 'Size unavailable', 'dashboard-book-cue');
  if (row.book_status === 'needs_recheck' || row.upcoming_unranked && row.upcoming && row.book_status === 'unobserved') {
    return node('span', 'Size unavailable', 'dashboard-book-cue');
  }
  if (row.eligibility_reason) {
    const state = eligibilityLabel(row.eligibility_reason);
    const cue = node('span', state, 'dashboard-book-cue');
    const size = number(liquidity?.best_level_purchase_usd);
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
  else if (observedSize) {
    cue.textContent = observedSize;
    if (row.dashboard_depth) cue.classList.add('dashboard-executable-amount');
  }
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
  button.setAttribute('aria-label', `${bet(row)} · ${row.game} · ${bookName(row.venue)} · View details`);
  activationOffers.set(button, row);
  button.onclick = event => inspect(activationOffer(event.currentTarget), undefined, event.currentTarget);
  return button;
}

function verificationSelection(row) {
  if (isMarketCoverage || row.venue !== 'novig' || row.period !== 'full_game' ||
      !['moneyline', 'spread', 'total'].includes(row.family)) return null;
  const savedPrice = row.saved_price;
  // Use the saved-price witness only while its posted object supplies the display.
  const shown = !row.savedSnapshot && row.price_is_saved && savedPrice?.revision &&
    row.posted === savedPrice.posted ? savedPrice : row;
  const {id: offer, revision} = shown;
  if (![offer, revision].every(id => /^[0-9a-f]{64}$/.test(id))) return null;
  const recorded = row.last_calculation;
  const matchingCalculation = recorded?.id === offer && recorded?.revision === revision ? recorded : null;
  const stake = matchingCalculation?.basis_usd || (shown === row && ev(row) !== 'EV unavailable' && row.calculation.basis_usd) ||
    snapshot?.filters?.min_depth_usd || liveDefaults.min_depth_usd;
  return {offer, revision, stake:String(stake), older:Boolean(matchingCalculation && revision !== row.revision), displayedPrice:venuePrice(row)};
}

function verifyButton(row) {
  const button = node('button', 'Verify', 'dashboard-verify-row');
  button.type = 'button';
  button.dataset.verifyKey = focusKey(row);
  button.setAttribute('aria-haspopup', 'dialog');
  button.setAttribute('aria-label', `Verify ${bet(row)} · ${bookName(row.venue)}`);
  activationOffers.set(button, row);
  button.onclick = event => inspect(activationOffer(event.currentTarget), undefined, event.currentTarget, true);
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
    if (refreshAfterActivation) {
      refreshAfterActivation = false;
      requestRefresh();
    }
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
    if (showQuoteAge(quote)) item.lastChild.append(quoteAge(quote));
    if (quote.price_is_saved) item.append(historicalClock('Saved price', quote.saved_price_at, quote, quote.saved_price));
    if (quote.fair_is_saved) item.append(historicalClock('Saved fair odds', quote.saved_reference?.as_of, quote, quote.saved_reference));
    if (quote.referenceIssue) item.append(node('small', quote.referenceIssue));
    if (interruptedPrice(quote) && price) item.append(node('small', 'Last known price'));
    if (!quote.savedSnapshot && (saved || quote.last_seen || quote.upcoming_unranked || quote.calculation.status === 'unavailable' ||
        interruptedPrice(quote) || interruptedReference(quote))) {
      const history = lastCalculatedEV(quote);
      if (history) item.append(history);
      else if (!quote.referenceIssue && quote.calculation.reason) item.append(node('small', calculationReason(quote.calculation.reason)));
    } else if (quote.reference_status === 'last_known') {
      item.append(node('small', lastKnownSportsbookEV));
    }
    if (quote.last_seen || quote.liquidity || quote.savedSnapshot) item.append(bookCue(quote));
    if (verificationSelection(quote)) item.append(verifyButton(quote));
    list.append(item);
  }
  const details = node('details', undefined, 'dashboard-other-venues');
  details.open = expanded;
  details.append(node('summary', `${quotes.length} other ${quotes.length === 1 ? 'quote' : 'quotes'}`), list);
  return details;
}

function lastCalculatedEV(row, compact = false) {
  const calculation = row.last_calculation;
  if (!calculation) return null;
  const history = node('span', undefined, 'dashboard-last-calculated');
  history.append(node('strong', percent(calculation.net_ev_percent)));
  if (!compact) history.append(node('small', 'Last calculated EV'));
  if (!compact && calculation.posted_odds && calculation.posted_odds !== row.display.posted_odds) {
    const posted = row.venue === 'novig' ? priceWithAmerican(calculation.posted_odds,'american_odds',null,row.venue) : calculation.posted_odds;
    history.append(node('small', `at ${posted}`));
  }
  const at = evidenceClock(calculation.calculated_at);
  const timing = node('small', undefined, 'dashboard-calculation-time');
  const time = compact ? node('span', 'Saved EV') :
    at ? node('time', clock(calculation.calculated_at, 'America/New_York')) : document.createTextNode('Time not recorded');
  if (at) {
    if (!compact) time.dateTime = calculation.calculated_at;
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

function offerRow(row, expanded, sharedBasis) {
  const tr = node('tr', undefined, 'workspace-open-row');
  tr.dataset.bet = betKey(row);
  if (row.revision) tr.dataset.offerRevision = row.revision;
  tr.setAttribute('role', 'row');
  activationOffers.set(tr, row);
  tr.onclick = event => {
    if (isRowClick(event)) inspect(activationOffer(event.currentTarget), undefined,
      event.currentTarget.querySelector('button[data-focus-key]'));
  };
  cell(tr, 'Game', node('strong', row.game), node('small', `${row.league} · ${dateTime(row.kickoff)}`));
  const period = row.period && row.period !== 'full_game' ? ` · ${readable(row.period)}` : '';
  const role = row.quote_authority ? row.line_role : row.line_role === 'main' || row.line_role === 'alternate' ? row.line_role
    : row.sportsbook_line_role || (row.main_line_verified ? 'main' : null);
  const line = ['spread', 'total'].includes(row.family) && role
    ? ({main: ' · Main line', alternate: ' · Alternate', unknown: ' · Unverified'})[role] : '';
  const market = node('small');
  market.append(node('span', `${bookName(row.venue)} · `, 'dashboard-inline-venue'), readable(row.family) + period + line);
  cell(tr, 'Bet', evidenceButton(row, bet(row)), market,
    ...(verificationSelection(row) ? [verifyButton(row)] : []));
  cell(tr, row.savedSnapshot || row.upcoming ? 'Venue' : 'Best venue', node('strong', bookName(row.venue)), otherVenues(row, expanded));
  const saved = savedLiveRow(row);
  const interrupted = interruptedPrice(row);
  const historical = interrupted || interruptedReference(row);
  cell(tr, row.savedSnapshot ? 'Saved odds' : 'Posted odds', postedPriceNode(row),
    ...(interrupted && row.display.posted_odds ? [node('small', 'Last known price', 'dashboard-read-saved')] : []),
    ...(saved && !row.price_is_saved ? [node('small', 'Saved quote', 'dashboard-read-saved')] : []),
    ...(row.price_is_saved ? [row.savedSnapshot || pastFreshnessNotice(row.saved_price_at)
      ? historicalClock('Saved price', row.saved_price_at, row, row.saved_price) : node('small', 'Saved price')] : []));
  const depth = row.savedLiquidity || row.liquidity;
  const effective = row.price_is_saved || row.last_seen || interrupted ? null : afterFeeOdds(depth);
  const effectiveNote = effective ? priceBasis(depth) : depth?.fee_mode?.enabled === false ? 'Fees excluded' : 'Unavailable';
  cell(tr, 'After fees', node('span', effective || '—', 'dashboard-effective-value'),
    ...(effectiveNote && effectiveNote !== sharedBasis ? [node('small', effectiveNote)] : []));
  const fairSaved = row.display.fair_odds && (row.fair_is_saved || saved || row.last_seen || interruptedReference(row));
  const book = row.fair_is_saved ? row.saved_reference?.book : row.reference_book || row.reference?.book;
  const fair = node('span', row.display.fair_odds, 'dashboard-fair-value');
  if (fairSaved) fair.append(savedFairBadge(row));
  if (!row.display.fair_odds) {
    const dash = node('span', '—', 'dashboard-odds-unavailable');
    dash.setAttribute('aria-hidden', 'true');
    fair.append(dash, node('span', 'Fair odds unavailable', 'sr-only'));
  }
  cell(tr, row.savedSnapshot ? 'Saved fair odds' : 'Fair odds', fair,
    ...(row.display.fair_odds ? [node('small', book ? bookName(book) : 'Reference unavailable')] : []),
    ...(row.observed_board && (!row.display.fair_odds || row.fair_is_saved) && row.referenceIssue
      ? [node('small', row.referenceIssue)] : []));
  const value = ev(row);
  const unavailable = !row.savedSnapshot && !liveEV(row);
  const history = (row.observed_board || historical) && unavailable ? lastCalculatedEV(row, true) : null;
  const quoted = node('span', unavailable ? 'EV unavailable' : value, 'dashboard-quoted-ev');
  const executionIssue = !row.savedSnapshot && quoteExecutionReason(row.quote_authority, dashboardClock.now());
  quoted.dataset.sign = unavailable || value === 'EV unavailable' ? 'unavailable' : row.calculation.status;
  const fee = row.savedSnapshot && row.savedLiquidity?.fee_mode && value !== 'EV unavailable'
    ? [node('small', row.savedLiquidity.fee_mode.enabled ? 'Fees included' : 'Fees excluded')] : [];
  const valuationNote = !unavailable && !row.savedSnapshot &&
    (row.reference_status === 'last_known' ? lastKnownSportsbookEV : executionIssue);
  const reason = unavailable && !saved && (executionIssue ||
    calculationReason(row.calculation?.reason || row.eligibility_reason));
  if (row.referenceIssue || reason || executionIssue) quoted.title = row.referenceIssue || reason || executionIssue;
  cell(tr, row.savedSnapshot ? 'Saved EV' : row.observed_board ? 'Recorded EV' : 'EV', history || quoted,
    ...(valuationNote ? [node('small', valuationNote)] : []), ...fee);
  cell(tr, row.savedSnapshot ? 'Book status' : row.observed_board ? 'Observed size' : 'Executable size', bookCue(row));
  cell(tr, 'Quote age', ...(showQuoteAge(row) ? [quoteAge(row)] : []));
  return tr;
}

function updateOfferRow(element, replacement) {
  element.onclick = replacement.onclick;
  if (replacement.dataset.offerRevision) element.dataset.offerRevision = replacement.dataset.offerRevision;
  else delete element.dataset.offerRevision;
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
      const existing = cell.querySelector('[data-verify-key]');
      const latest = next.querySelector('[data-verify-key]');
      if (existing && latest) {
        Object.assign(existing.dataset, latest.dataset);
        existing.setAttribute('aria-label', latest.getAttribute('aria-label'));
        activationOffers.set(existing, activationOffers.get(latest));
      } else if (latest) cell.append(latest);
      else existing?.remove();
    } else if (cell.innerHTML !== next.innerHTML && !cell.contains(activation?.element)) {
      // Chromium can lose a pointer click when its starting text element is
      // removed before release. Keep the visible EV element for the pinned row.
      const quote = cell.classList.contains('market-ev') && activation?.element === element
        ? cell.querySelector('.dashboard-quoted-ev') : null;
      const nextQuote = quote && next.querySelector('.dashboard-quoted-ev');
      if (nextQuote) {
        quote.textContent = nextQuote.textContent;
        quote.dataset.sign = nextQuote.dataset.sign;
        quote.title = nextQuote.title;
        for (const note of [...cell.children]) if (note !== quote) note.remove();
        for (const note of [...next.childNodes]) if (note !== nextQuote) cell.append(note);
      } else cell.replaceChildren(...next.childNodes);
    }
  }
}

function facts(entries) {
  const dl = node('dl', undefined, 'dashboard-facts');
  for (const [key, value] of entries) dl.append(node('dt', key), node('dd', value ?? 'Not recorded'));
  return dl;
}

function link(text, href) {
  const a = node('a', text);
  a.href = href;
  return a;
}

function savedLiquidity(row) {
  const liquidity = liquidityDetails(row, {saved: true, audit: false});
  if (!liquidity) return null;
  const saved = node('details');
  saved.append(node('summary', 'Earlier size estimate'), liquidity);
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
  const result = partial ? `Partial fill · ${modeledSizeSummary(depth,modeled.venue)}` : depth.full_size_supported
    ? [estimated !== null && estimated <= 0 ? 'Pass' : null,
        aboveAsk ? 'Fills above the posted ask' : null, modeledSizeSummary(depth,modeled.venue)].filter(Boolean).join(' · ')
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

function nativeDecision(section, native, row, modeled, archived, quoteUpdates, displayed) {
  const depth = modeled.liquidity || {};
  const now = dashboardClock.now();
  const until = modeled.preview_offer?.eligible_until || depth.valid_until || row.kickoff;
  const original = native.row || row;
  const preview = modeled.preview_offer;
  const offered = venuePrice(preview || original) || 'Unavailable';
  const priceInterrupted = !archived && interruptedPrice(preview || row);
  const referenceInterrupted = !archived && interruptedReference(preview || row);
  const usable = !archived && !priceInterrupted && (!quoteUpdates || Boolean(preview)) && !modeled.liquidity_book_inactive &&
    Date.parse(until) > now && offered !== 'Unavailable';
  const observed = !usable && !archived && !priceInterrupted && !modeled.amount_read_failed && offered !== 'Unavailable' &&
    Date.parse(preview?.observed_until) > now;
  const saved = !usable && (!observed || Date.parse(depth.book_valid_until) <= now);
  // Expiry and a failed refresh remove executable size. The displayed price,
  // fees and reference still describe one previously rendered calculation.
  if (displayed && !usable) {
    showOddsComparison(displayed.quote, {...displayed.comparison, saved, fairSaved: true, recorded: true});
    return displayed;
  }
  const interrupted = depth.reason === 'native_book_gap';
  const reference = preview ? preview.reference : native.reference;
  const fairUsable = !archived && !referenceInterrupted && reference?.prices?.length > 1 &&
    (interrupted || depth.reference_valid_until) &&
    !['reference_withdrawn', 'reference_revision_changed'].includes(depth.reason);
  const comparisonQuote = preview?.posted?.native_price_probability != null ? preview : original;
  const comparisonReference = usable ? (fairUsable ? reference : null)
    : comparisonQuote === preview ? preview.reference : native.reference;
  const priceDepth = usable ? depth : comparisonQuote === preview ? preview.liquidity :
    row.savedLiquidity || native.dashboard_depth || native.row?.liquidity;
  const net = number(priceDepth?.modeled_net_ev);
  const recorded = observed || priceInterrupted || referenceInterrupted;
  const comparison = {reference: recorded ? reference : comparisonReference, depth: priceDepth,
    value: recorded ? ev(comparisonQuote) : usable && !fairUsable || net === null ? 'Unavailable' : percent(net * 100),
    fair: usable && !fairUsable && !recorded ? null : comparisonQuote.display?.fair_odds,
    saved, fairSaved: recorded || !usable, recorded};
  showOddsComparison(comparisonQuote, comparison);
  if (quoteUpdates) return usable ? {quote: comparisonQuote, comparison} : null;
  const fee = depthFeeAssumption(modeled.liquidity_book_inactive ? native.row?.liquidity || {fee_mode: native.fee_mode} : depth);
  section.replaceChildren(facts([
    ...(!usable ? [['Price status', modeled.amount_read_failed ? 'Could not refresh'
      : priceInterrupted ? 'Last known price' : interrupted ? 'Venue feed interrupted'
        : observed ? 'Observed price' : 'Current price unavailable']] : []),
    ['Fees', fee], ['Size at requested budget', usable ? modeledSizeSummary(depth,row.venue) : 'Current size unavailable'],
  ]));
}

function nativeHistoryUrl(row, exact = row) {
  return '/games?' + new URLSearchParams({market: exact.market_id, pull: exact.pull_id, offer: exact.id,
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

function advancedSizing(row, book, {signal, quoteUpdates, initialAnchor, savedLiquidity, onModel}) {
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
    const sizingSignal = AbortSignal.any([signal, controller.signal]);
    let currentSizing;
    const refreshSizing = (output, modeled) => {
      currentSizing = [output, modeled];
      onModel?.(modeled);
      const issue = interruptedEstimate(modeled.preview_offer || row);
      if (issue) { output.replaceChildren(issue); return; }
      const liquidity = quoteUpdates ? dashboardAmountDetails(modeled, dashboardClock.now()) : liquidityDetails(modeled, {audit: false});
      const fills = node('details');
      if (liquidity) fills.append(node('summary', 'Fill details'), liquidity);
      output.replaceChildren(...amountSummary(modeled), ...[liquidity && fills].filter(Boolean));
    };
    quoteFreshnessChanges.addEventListener('change', () => { if (currentSizing) refreshSizing(...currentSizing); }, {signal: sizingSignal});
    tools.replaceChildren(amountResearch('dashboard', {...row, ...book}, refreshSizing,
      {signal: sizingSignal, savedLiquidity, clock: dashboardClock, quoteUpdates, initialAnchor, priceScopes: true}));
  };
  details.addEventListener('toggle', sync, {signal});
  inspectorDetails.addEventListener('toggle', sync, {signal});
  return details;
}

function appendQuoteSources(output, quote) {
  const sportsbook = referencePrice(quote.reference);
  const summary = [
    quote.reference_status === 'last_known' && lastKnownSportsbookEV,
    sportsbook && `${bookName(quote.reference.book)} ${sportsbook}`,
  ].filter(Boolean);
  if (summary.length) output.append(node('small', summary.join(' · '), 'research-muted'));
  const times = quote.times;
  const clocks = node('small', undefined, 'dashboard-source-clocks');
  for (const [label, at] of [
    ['Sportsbook price', quote.reference_as_of],
    ['Sportsbook checked', quote.reference_checked_at],
    [times?.source_at ? 'Venue price' : 'Venue receipt', times?.source_at || times?.received_at],
    ['Venue confirmed', times?.confirmed_at],
  ]) {
    const value = evidenceClock(at);
    if (value) clocks.append(node('span', `${label} ${value}`));
  }
  if (clocks.childElementCount) output.append(clocks);
}

function renderEvidence(row, evidence, signal, archived, quoteUpdates, initialAnchor, originalQuote) {
  if (evidence.native_offer) {
    const native = evidence.native_offer;
    const book = quoteUpdates ? {liquidity: {reason: 'native_book_unverified'}} :
      {liquidity: (archived && native.row?.liquidity) || evidence.liquidity || row.liquidity,
        liquidity_evidence: archived ? native.book : evidence.liquidity_evidence};
    const summary = node('section', undefined, 'native-quote-summary');
    const originalHistory = quoteHistoryLink('View market history', nativeHistoryUrl(row));
    const currentHistory = quoteHistoryLink('Current quote evidence', nativeHistoryUrl(row));
    currentHistory.hidden = true;
    if (archived || !quoteUpdates) nativeDecision(summary, native, row, book, archived, quoteUpdates);
    let currentTarget, displayed;
    const refreshTarget = (output, modeled) => {
      if (signal.aborted || selectedQuote?.row !== row) return;
      if (selectedQuote.superseded?.has(modeled.preview_offer?.revision)) {
        delete content.dataset.currentExact;
        showOpeningQuote(row, true);
        output.textContent = 'Quote replaced. Waiting for current size.';
        return;
      }
      currentTarget = [output, modeled];
      const scroll = inspector.scrollTop;
      if (!modeled.target_pending || displayed) {
        selectedQuote.opening = false;
        displayed = nativeDecision(summary, native, row, modeled, false, quoteUpdates, displayed);
      }
      const preview = modeled.preview_offer;
      const issue = interruptedEstimate(preview || row);
      output.replaceChildren(...(issue ? [issue] : targetProfitSummary(modeled)));
      if (preview?.revision && !issue && !modeled.liquidity_book_inactive && !modeled.amount_read_failed && !modeled.target_pending) {
        content.dataset.currentExact = exactKey(preview);
        // Replace the next Verify target only when this exact quote is displayed.
        // A completed or pending check retains the selection captured at click.
        if (selectedQuote.verification && displayed?.quote === preview) {
          selectedQuote.verification = verificationSelection(preview) || selectedQuote.verification;
          inspectorVerify.disabled = Boolean(verificationRead);
          if (selectedQuote.lastStatus === 'Checking current quote') {
            selectedQuote.lastStatus = row.revision === preview.revision ? undefined : 'Quote replaced';
            updateInspectorStatus();
          }
        }
        appendQuoteSources(output, preview);
      } else delete content.dataset.currentExact;
      if (quoteUpdates && preview?.revision && preview.revision !== row.revision) {
        currentHistory.href = nativeHistoryUrl(row, preview);
        currentHistory.hidden = false;
        currentHistory.textContent = content.dataset.currentExact ? 'Current quote evidence' : 'Last checked quote evidence';
        originalHistory.textContent = 'Original quote evidence';
      } else if (!currentHistory.hidden) {
        currentHistory.textContent = 'Last checked quote evidence';
      }
      if (quoteUpdates) inspector.scrollTop = scroll;
    };
    quoteFreshnessChanges.addEventListener('change', () => {
      if (currentTarget) refreshTarget(...currentTarget);
      else if (!archived && !quoteUpdates) nativeDecision(summary, native, row, book, archived, quoteUpdates);
    }, {signal});
    const onResponse = (packet, started, response) => {
      noteDeliveryResponse(packet, started, response, 'inspector');
      const preview = packet.result?.preview_offer;
      return () => markDelivery('inspector', packet, 'visible', {
        current: () => !signal.aborted && inspector.open && inViewport(content),
        revisions: () => preview && content.dataset.currentExact === exactKey(preview) ? [preview.revision] : [],
      });
    };
    const size = archived ? savedLiquidity({...row, ...book}) : quoteUpdates ? amountResearch('dashboard', {...row, ...book},
      refreshTarget, {signal, clock: dashboardClock, quoteUpdates, initialAnchor, onResponse, targetProfit: true}) : null;
    const advanced = archived ? null : advancedSizing(row, book, {
      signal, quoteUpdates, initialAnchor, savedLiquidity: native.row?.liquidity,
      onModel: quoteUpdates ? null : modeled => nativeDecision(summary, native, row, modeled, false),
    });
    const actions = node('div', undefined, 'dashboard-evidence-actions');
    actions.append(originalHistory, currentHistory);
    if (originalQuote) {
      const url = URL.createObjectURL(originalQuote);
      signal.addEventListener('abort', () => URL.revokeObjectURL(url), {once: true});
      const download = link('Export original quote', url);
      download.download = 'predict-market-evidence.json';
      actions.append(download);
    }
    if (row.revision) actions.append(link('Trace this offer revision',
      '/admin?' + new URLSearchParams({section: 'data-flow', revision: row.revision})));
    const saved = row.savedSnapshot || quoteUpdates ? facts([
      ['Saved venue price', venuePrice(row)], ['Saved fair odds', row.display.fair_odds || 'Unavailable'],
      ['Saved EV', ev(row)],
    ]) : null;
    const original = saved ? node('details') : null;
    if (original) original.append(node('summary', 'Originally opened quote'), saved);
    const comparison = node('details');
    comparison.append(node('summary', 'Compare opposing legs'), opposingLegs(row, {signal, clock: dashboardClock}));
    content.replaceChildren(...[row.savedSnapshot && facts([['Saved EV', ev(row)]]),
      archived && lastAmountEvaluation(row), size].filter(Boolean));
    inspectorEvidence.replaceChildren(...[!quoteUpdates && summary, original,
      !row.savedSnapshot && !liveEV(row) ? lastCalculatedEV(row) : null, advanced, comparison, actions].filter(Boolean));
    return;
  }
  const offer = evidence.selected_offer;
  const stored = offer?.calculation_payload;
  const history = offer ? quoteHistoryLink('View market history', nativeHistoryUrl(row))
    : link('View original odds pull', '/data?' + new URLSearchParams({evidence: 'pulls', pull: row.pull_id}));
  inspectorEvidence.replaceChildren(history);
  if (!stored || !['positive', 'negative', 'zero'].includes(offer.calculation?.status)) {
    if (row.savedSnapshot && offer) {
      content.replaceChildren(facts([['Saved EV', 'Unavailable']]));
      return;
    }
    throw Error('Quote details unavailable.');
  }
  const saved = archived || row.savedSnapshot;
  showOddsComparison(row, {reference: stored.reference, saved});
  inspectorEvidence.prepend(facts([
    ['Period', readable(offer.period || row.period)],
    ['Fees', quoteFeeAssumption(stored)],
  ]));

  const book = {liquidity: evidence.liquidity || row.liquidity,
    liquidity_evidence: evidence.liquidity_evidence};
  const size = archived ? savedLiquidity({...row, ...book}) : book.liquidity ? amountResearch('dashboard', {...row, ...book}, (output, modeled) => {
    const currentBook = liquidityDetails(modeled, {audit: false});
    output.replaceChildren(...[currentBook].filter(Boolean));
  }, {signal, clock: dashboardClock}) : null;

  content.replaceChildren(...[facts([[saved ? 'Saved EV' : 'Net EV', ev(row)]]),
    archived ? lastAmountEvaluation(row) : null, size].filter(Boolean));
}

function drawSelectedEvidence(selected) {
  const opened = new Set([...inspector.querySelectorAll('details[open] > summary')].map(summary => summary.textContent));
  const focused = inspector.contains(document.activeElement);
  const targetFocused = document.activeElement?.id === 'dashboard-win-target';
  selected.presentation?.abort();
  selected.presentation = new AbortController();
  renderEvidence(selected.row, selected.evidence, selected.presentation.signal, selected.archived,
    selected.quoteUpdates, selected.quoteAnchor, selected.original);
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

function resetVerification() {
  verificationRead?.abort();
  verificationPaperRead?.abort();
  clearTimeout(verificationExpiry);
  verificationRead = undefined;
  verificationPaperRead = undefined;
  inspectorVerify.disabled = false;
  verification.hidden = true;
  verificationStatus.textContent = '';
  verificationResults.replaceChildren();
}

function currentChecksAllowed() {
  const row = selectedQuote?.row;
  return row && !row.savedSnapshot && marketDeadline(row) > dashboardClock.now();
}

function optionalPaperCheck(packet, stake) {
  const panel = node('section', undefined, 'dashboard-verification-card');
  const action = node('button', 'Check Signed Paper', 'research-button');
  action.type = 'button';
  const message = node('p', '', 'research-muted');
  message.setAttribute('aria-live', 'polite');
  panel.append(action, message);
  action.onclick = async () => {
    if (!currentChecksAllowed()) return;
    verificationPaperRead?.abort();
    const controller = new AbortController();
    verificationPaperRead = controller;
    action.disabled = true;
    message.textContent = 'Reading Signed Paper…';
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(20000)]);
    try {
      const query = new URLSearchParams({offer:packet.offer_id, revision:packet.revision, stake});
      const response = await fetch('/api/markets/novig-verify-paper?' + query, {cache:'no-store', signal});
      const saved = await response.json();
      if (verificationPaperRead !== controller) return;
      if (response.ok && saved.kind === packet.kind && saved.offer_id === packet.offer_id &&
          saved.revision === packet.revision && saved.paper) {
        panel.replaceWith(verificationPaperCard(saved.paper));
      } else {
        message.textContent = verificationReason(saved.reason) || 'Could not check Signed Paper.';
      }
    } catch {
      if (verificationPaperRead === controller) message.textContent = 'Could not check Signed Paper.';
    } finally {
      if (verificationPaperRead === controller) {
        verificationPaperRead = undefined;
        action.disabled = !currentChecksAllowed();
      }
    }
  };
  return panel;
}

async function verifySelectedQuote(selected = selectedQuote?.verification, latest = false, live = false) {
  if (!selected || verificationRead || !inspector.open) return;
  if ((latest || live) && !currentChecksAllowed()) return;
  const {offer, revision, stake} = selected;
  const controller = new AbortController();
  verificationRead = controller;
  verificationPaperRead?.abort();
  verificationPaperRead = undefined;
  clearTimeout(verificationExpiry);
  const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(20000)]);
  inspectorVerify.disabled = true;
  verification.hidden = false;
  verificationStatus.textContent = live ? 'Checking current Novig Production…' :
    latest ? 'Reading the latest committed quote…' : 'Reading the displayed revision…';
  if (live) {
    // Retain only the immutable evidence while a fresh check is pending.
    verificationResults.replaceChildren(verificationResults.firstElementChild);
  } else verificationResults.replaceChildren();
  const started = performance.now();
  try {
    const resolveLatest = latest && !live;
    const query = new URLSearchParams(resolveLatest ? {offer, stake} : {offer, revision, stake});
    const route = live ? '/api/markets/novig-verify' :
      resolveLatest ? '/api/markets/novig-recorded-latest' : '/api/markets/novig-recorded';
    const response = await fetch(route + '?' + query, {cache:'no-store', signal});
    const packet = await response.json();
    if (verificationRead !== controller) return;
    if (!response.ok) {
      verificationStatus.textContent = verificationReason(packet.reason) || 'Could not verify this quote. Try again.';
      if (currentChecksAllowed() && (packet.reason === 'novig_snapshot_unavailable' || resolveLatest && packet.reason === 'novig_verification_busy')) {
        const action = node('button', 'Verify latest quote', 'research-button');
        action.type = 'button';
        action.onclick = () => verifySelectedQuote(selected, true);
        verificationResults.replaceChildren(action);
      }
      return;
    }
    const matched = resolveLatest ? packet.observation_source === 'latest_database_quote' && /^[0-9a-f]{64}$/.test(packet.revision) :
      packet.revision === revision;
    if (packet.kind !== 'novig-read-only-comparison' || packet.offer_id !== offer || !matched || !packet.dashboard) {
      throw Error('Invalid verification response');
    }
    dashboardClock.observe(packet.as_of, started);
    const now = dashboardClock.now();
    const saved = verificationSavedCard(packet, selected, latest);
    const check = node('button', 'Check current Novig Production', 'research-button');
    check.type = 'button';
    // Pin a resolved latest revision too. A subsequent commit cannot move this comparison.
    check.onclick = () => verifySelectedQuote({...selected, revision:packet.revision}, latest, true);
    if (currentChecksAllowed()) saved.append(check);
    const production = live && verificationProductionCard(packet, now);
    verificationResults.replaceChildren(saved, ...(live ? [production] : []),
      ...(!packet.reason && currentChecksAllowed() ? [optionalPaperCheck(packet, stake)] : []));
    if (!live) {
      verificationStatus.textContent = latest ? 'Latest committed quote opened.' : 'Displayed revision opened.';
      return;
    }
    const bookReason = verificationBookReason(packet, now);
    verificationStatus.textContent = packet.reason ? verificationReason(packet.reason) :
      bookReason ? 'Check finished without a current Production ask.' : 'Current quote checked.';
    if (!bookReason || (bookReason === 'production_no_ask' && Date.parse(packet.production?.book?.valid_until) > now)) {
      const until = Date.parse(packet.production.book.valid_until);
      const expire = () => {
        if (!production.isConnected) return;
        const at = dashboardClock.now();
        if (at < until) {
          verificationExpiry = setTimeout(expire, until - at + 1);
          return;
        }
        production.replaceWith(verificationProductionCard(packet, at));
        verificationStatus.textContent = 'Production book confirmation expired.';
      };
      verificationExpiry = setTimeout(expire, until - now + 1);
    }
  } catch (error) {
    if (verificationRead !== controller) return;
    verificationStatus.textContent = error.name === 'TimeoutError' ? 'Verification timed out. Try again.' :
      'Could not verify this quote. Try again.';
  } finally {
    if (verificationRead === controller) {
      verificationRead = undefined;
      inspectorVerify.disabled = false;
    }
  }
}

inspectorVerify.onclick = () => verifySelectedQuote();

async function inspect(row, lastStatus, origin, startVerification = false) {
  const savedUpcoming = row.upcoming_unranked && row.book_status !== 'fresh' && !row.pinned_display;
  lastStatus ||= (row.last_seen || savedUpcoming) && (quoteStatus(row) || 'Current price unavailable');
  selectedQuote?.presentation?.abort();
  resetVerification();
  const quoteUpdates = row.native_source && !row.savedSnapshot && !savedUpcoming ? new EventTarget() : undefined;
  const prior = selectedQuote;
  const sameGroup = prior && betKey(prior.row) === betKey(row);
  const position = !origin && sameGroup ? prior.position : captureQuotePosition({
    origin, focus: focusKey(row), exact: exactKey(row),
    bet: betKey(row), saved: row.savedSnapshot, table,
  });
  if (origin?.dataset.verifyKey) position.verify = origin.dataset.verifyKey;
  const selected = {row, lastStatus, quoteUpdates, position, opening: Boolean(quoteUpdates),
    alternates: sameGroup ? prior.alternates : row.other_quotes ? [row, ...row.other_quotes] : [row],
    archived: !quoteUpdates && Boolean(lastStatus), verification: verificationSelection(row)};
  selectedQuote = selected;
  if (!sameGroup) {
    inspectorDetails.open = false;
    inspectorVenues.open = false;
  }
  compareSelectedVenues();
  for (const item of rows.children) item.toggleAttribute('data-selected', item.dataset.bet === betKey(row));
  updateInspectorStatus();
  byId('dashboard-inspector-title').textContent = `${bet(row)} · ${bookName(row.venue)}`;
  inspectorMeta.textContent = `${row.game} · ${dateTime(row.kickoff)}`;
  if (selected.opening) scheduleDisplay();
  else showOpeningQuote(row);
  const progress = node('p', 'Loading quote details…');
  progress.setAttribute('role', 'status');
  delete content.dataset.currentExact;
  content.replaceChildren(progress);
  inspectorEvidence.replaceChildren();
  inspectorHistory.replaceChildren();
  const nativeEvent = row.native_source?.native_event_id;
  const gameId = nativeEvent && row.member_start ? `${row.venue}:${nativeEvent}` : row.source_event_id;
  const game = gameId ? link('View game', '/games?' + new URLSearchParams({upcoming_game:gameId,
    upcoming_start:row.member_start || row.kickoff, sport:row.league})) : null;
  inspectorActions.replaceChildren(...[selected.verification && inspectorVerify, game].filter(Boolean));
  if (!inspector.open) {
    inspector.show();
    inspectorBack.focus({preventScroll: true});
    if (!rows.getClientRects().length) inspector.scrollIntoView({block: 'start', behavior: 'instant'});
  }
  inspector.scrollTop = 0;
  if (startVerification) void verifySelectedQuote();
  evidenceRead?.abort();
  const controller = new AbortController();
  evidenceRead = controller;
  const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]);
  const query = new URLSearchParams({market_id: row.market_id, pull_id: row.pull_id, offer_id: row.id, revision: row.revision});
  if (row.native_source) inspectorHistory.append(nativeHistoryPanel(query,row.venue));
  try {
    const params = new URLSearchParams(query);
    if (!lastStatus && !quoteUpdates) params.set('liquidity', '1');
    const requestStarted = performance.now();
    let evidence;
    if (quoteUpdates || (row.native_source && lastStatus)) {
      const response = await fetch('/api/research/market-export?' + params, {cache: 'no-store', signal});
      if (!response.ok) throw Error('Exact saved quote unavailable.');
      selected.quoteAnchor = response.headers.get('X-Predict-Quote-Anchor');
      selected.original = await response.blob();
      evidence = JSON.parse(await selected.original.text());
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
    selected.opening = false;
    progress.textContent = 'Quote details could not be loaded.';
    const retry = node('button', 'Retry');
    retry.type = 'button';
    retry.onclick = () => inspect(row, selected.archived ? selected.lastStatus || 'Saved quote' : lastStatus);
    showOddsComparison(row, {saved: true, recorded: true});
    content.replaceChildren(progress, ...[lastCalculatedEV(row)].filter(Boolean), retry);
    inspectorEvidence.replaceChildren(row.native_source
      ? quoteHistoryLink('View market history', nativeHistoryUrl(row))
      : link('View original odds pull', '/data?' + new URLSearchParams({evidence: 'pulls', pull: row.pull_id})));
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
  const saved = recent.hidden ? undefined : recentButton(position.exact);
  const matching = rowButton(position.focus, position.saved ? position.exact : null);
  const betRow = dashboardRow(position.bet);
  const sameBet = betRow?.querySelector('button[data-focus-key]');
  const verify = position.verify && betRow?.querySelector('button[data-verify-key]');
  const target = (verify && verify.dataset.verifyKey === position.verify && verify.getClientRects().length && verify) ||
    (position.recent && saved) || matching || sameBet || saved;
  const details = target?.closest('details');
  if (details) details.open = true;
  (target || reload).focus({preventScroll: true});
  table.scrollLeft = position.left;
  adjustViewport(position.top, target?.closest('[data-bet]') || target, position.y);
}

function closeInspector() {
  if (!inspector.open) return;
  inspector.close();
  delete content.dataset.currentExact;
  resetVerification();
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
    return field('view').value === 'unavailable' ? 'No posted prices with EV unavailable match these filters.'
      : field('view').value === 'fresh' ? 'No posted prices match these filters.'
      : 'No stored venue offers match these filters.';
  }
  const counts = packet.valuation_coverage;
  if (rankedView() && counts) {
    if (hasRows) return '';
    if (packet.total === 0 && (filterOdds || field('horizon_hours').value || field('sport').value)) {
      return 'No upcoming offers match these filters.';
    }
    if (!counts.priced && upcomingView() && packet.total === 0 &&
        !filterOdds && !filterNames.some(name => field(name).value)) return 'No upcoming prices are stored yet.';
    if (!counts.priced && counts.execution_recheck) return 'No offers have current venue confirmation.';
    if (!counts.priced) return 'No fresh priced books match these filters.';
    if (!counts.in_odds_range) return 'Posted prices fall outside the applied odds range.';
    if (!counts.at_price_minimum) return 'Fresh books do not show the required executable amount at posted odds or better.';
    if (!counts.current_reference) return 'Offers at the required size lack a current sportsbook reference for the exact line.';
    return 'No offers qualify for EV ranking. Open an offer to see its pricing and EV details.';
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

let showFullSchedule = false;
function renderSchedule(games = [], missing = [], showSlate = false) {
  const cutoff = dashboardClock.now();
  const scheduled = games.filter(game => Date.parse(game.kickoff) > cutoff);
  const all = showSlate || showFullSchedule;
  const visible = all ? scheduled : missing.filter(game => Date.parse(game.kickoff) > cutoff);
  byId('dashboard-schedule-title').textContent = showSlate ? field('horizon_hours').selectedOptions[0].textContent
    : all || !visible.length ? 'Scheduled games' : 'Scheduled games without venue offers';
  scheduleOnly.hidden = !scheduled.length;
  const toggle = byId('dashboard-schedule-toggle');
  toggle.hidden = showSlate || scheduled.length === missing.length;
  toggle.textContent = all ? 'Show games without venue offers' : 'Show full schedule';
  toggle.onclick = () => {
    showFullSchedule = !showFullSchedule;
    renderSchedule(games, missing, showSlate);
  };
  scheduleGames.replaceChildren(...visible.map(game => {
    const item = node('li');
    item.append(link(game.title, '/games?' + new URLSearchParams({
      upcoming_game:game.event_id, upcoming_start:game.kickoff, sport:game.league,
    })), ` · ${game.league} · ${dateTime(game.kickoff)}`);
    return item;
  }));
}

function evRank(row) {
  return -(number(row.calculation.net_ev_ratio) ?? (number(row.calculation.net_ev_percent)
    ?? number(row.display.net_ev?.replace('%', '')) ?? -Infinity) / 100);
}

function compareRankedOffers(a, b) {
  return verificationRank(a) - verificationRank(b) ||
    Number(Boolean(a.last_seen)) - Number(Boolean(b.last_seen)) ||
    (a.last_seen ? Date.parse(b.last_seen.stopped_at) - Date.parse(a.last_seen.stopped_at) : evRank(a) - evRank(b));
}

function resolvePinned(prior, matching, now, checked = snapshot.tracked_offers && snapshotPins.has(prior.id)) {
  if (matching?.outside_odds_filter) return null;
  if (upcomingView() && prior.upcoming) {
    if (!(gameStart(matching || prior) > now)) return null;
    const updated = matching && {...matching, upcoming: true};
    if (updated && !updated.eligibility_reason) return retainedCalculation(visibleQuote(updated, now), prior);
    // An exact pin that was requested and is missing cannot establish a live book.
    const source = updated || (checked ? {...prior, book_status: 'unobserved'} : prior);
    if (!updated && !checked) return visibleQuote(prior, now);
    return {...readableUpcoming(retainedCalculation(source, prior), now, prior), observed_board: true};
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
  const ranked = sortsByEV();
  const active = document.activeElement;
  const activating = activation?.element.closest('tr[data-bet]');
  const priorSlots = [...rows.children];
  const priorByBet = new Map(displayedRows.map(row => [betKey(row), row]));
  const pageByBet = new Map(page.map(row => [betKey(row), row]));
  const tracked = new Map((packet.tracked_offers || []).map(row => [venueOfferKey(row), row]));
  const retainedBets = new Map();
  let activationSlot, activationRow;
  for (const [index, element] of priorSlots.entries()) {
    const identity = element.dataset.bet;
    const prior = priorByBet.get(identity);
    const candidate = pageByBet.get(identity);
    if (prior && (element === activating || (ranked && (
        element.contains(active) || element.querySelector('.dashboard-other-venues[open]') ||
        (inspector.open && selectedQuote && betKey(selectedQuote.row) === identity))))) {
      const retained = ranked ? retainedPosition(prior, candidate, tracked, now) : candidate || prior;
      if (!retained) continue;
      if (element === activating) {
        // Keep the physical control under the pointer until the exact activation finishes.
        activationSlot = index;
        activationRow = retained;
        protectedBets.add(identity);
      } else {
        const [first, ...other_quotes] = [retained, ...retained.other_quotes].sort(compareRankedOffers);
        retainedBets.set(identity, {...first, other_quotes});
      }
    }
  }
  if (!activationRow && !retainedBets.size) return {page, protectedBets};
  const incoming = page.filter(row => !protectedBets.has(betKey(row)))
    .map(row => retainedBets.get(betKey(row)) || row);
  if (ranked) {
    incoming.push(...[...retainedBets].filter(([key]) => !pageByBet.has(key)).map(([, row]) => row));
    incoming.sort(compareRankedOffers);
  }
  if (!activationRow) return {page: incoming, protectedBets};
  const used = new Set([betKey(activationRow), ...incoming.map(betKey)]);
  // Fill any vacated slots before the active control while the action is in flight.
  const fillers = displayedRows.filter(row => !used.has(betKey(row)) &&
    !(upcomingView() && row.upcoming && gameStart(row) <= now));
  while (incoming.length < activationSlot && fillers.length) {
    const prior = fillers.shift();
    const retained = ranked ? retainedPosition(prior, null, tracked, now) : prior;
    if (retained) incoming.push(retained);
  }
  incoming.splice(activationSlot, 0, activationRow);
  return {page: incoming, protectedBets};
}

function renderArrivals(packet, now) {
  if (!rankedView()) {
    arrivalsPanel.hidden = true;
    return;
  }
  const fresh = new Map((packet.positive_offers || []).filter(row => marketDeadline(row) > now &&
    !quoteDeadlineReason(productionAuthority(row), now) &&
    !interruptedPrice(row) && !interruptedReference(row))
    .map(row => [venueOfferKey(row), row]));
  for (const key of arrivals.keys()) if (!fresh.has(key)) arrivals.delete(key);
  if (arrivalsPacket !== packet && positiveOffers) {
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
    const row = candidate && !savedLiveRow(candidate) ? candidate : null;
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

function reconcileRows(groups, protectedBets) {
  const bases = groups.filter(row => !row.price_is_saved && !row.last_seen &&
    !interruptedPrice(row) &&
    afterFeeOdds(row.savedLiquidity || row.liquidity))
    .map(row => priceBasis(row.savedLiquidity || row.liquidity));
  const sharedBasis = bases.length > 1 && bases[0] && bases.every(basis => basis === bases[0]) ? bases[0] : null;
  effectiveBasis.hidden = !sharedBasis;
  effectiveBasis.textContent = sharedBasis ? `After fees · ${sharedBasis}` : '';
  const byBet = new Map(groups.map(row => [betKey(row), row]));
  const ordered = groups.every((row, index) => !index || compareRankedOffers(groups[index - 1], row) <= 0);
  const hasLive = !rankedView() || groups.some(row => liveEV(row));
  const evOrder = hasLive && ordered && sortsByEV() ? 'descending' : 'none';
  if (evHeading.getAttribute('aria-sort') !== evOrder) evHeading.setAttribute('aria-sort', evOrder);

  const existing = new Map([...rows.children].map(row => [row.dataset.bet, row]));
  for (const [key, element] of existing) if (!byBet.has(key)) element.remove();
  let nextRow = null;
  for (const row of [...groups].reverse()) {
    const key = betKey(row);
    const signature = JSON.stringify([row, sharedBasis,
      ...[row, ...row.other_quotes].map(quote => [quoteStatus(quote), showQuoteAge(quote)])]);
    const previousRow = existing.get(key);
    let element = previousRow;
    if (!previousRow || renderedQuotes.get(previousRow) !== signature) {
      const priorAlternates = new Set([...previousRow?.querySelectorAll('[data-last-seen]') || []]
        .map(item => item.dataset.lastSeen));
      const expanded = previousRow?.querySelector('details[open]') ||
        row.other_quotes.some(quote => quote.last_seen && !priorAlternates.has(focusKey(quote)));
      const replacement = offerRow(row, Boolean(expanded), sharedBasis);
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
  return {sport: field('sport').value || null, family: field('family').value || null, horizon_seconds: Number(field('horizon_hours').value || 24) * 3600};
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
  const summary = names.map(venue => {
    const {expiries = [], access = {}, known_markets: known,
      last_priced_book_received_at: depthReceived} = details.get(venue) || {};
    const current = confirmed.get(venue);
    let count;
    if (current) {
      count = current.confirmed_priced_markets;
    } else if (!evidence) {
      // Only a committed scoped count can assert a checked zero.
      count = expiries.reduce((total, bucket) => total + bucket.count, 0) || undefined;
    }
    const feed = access.activity;
    const streamGap = feed?.last_stream_gap_at && (!feed.last_stream_response_at ||
      Date.parse(feed.last_stream_gap_at) >= Date.parse(feed.last_stream_response_at));
    const health = access.collection === 'source_paused' ? 'Paused'
      : access.collection === 'collection_stopped' ? 'Collection stopped'
      : priceUpdatesDelayed(access) ? 'Price updates delayed'
      : feed?.reason === 'venue_price_admission_overdue' ? 'Price processing delayed'
      : access.reason === 'prophetx_production_affiliate_key_and_tournament_ids_required' ||
        access.reason === 'prophetx_market_data_entitlement_denied' ? 'Access needed'
        : access.reason ? readable(access.reason) : streamGap ? 'Stream interrupted'
          : feed?.last_response_at ? null : 'Collection status unreported';
    return {venue, count, authoritative: Boolean(current), known, health,
      feedResponse: feed?.last_response_at, depthReceived};
  });
  const presentation = JSON.stringify(summary);
  if (presentation !== venuePresentation) {
    venuePresentation = presentation;
    const focused = venueList.contains(document.activeElement) ? document.activeElement.closest('li')?.dataset.venue : null;
    venueList.replaceChildren(...summary.map(({venue, count, authoritative, known, health, feedResponse, depthReceived}) => {
      const item = node('li');
      item.dataset.venue = venue;
      const state = node('span', count === undefined ? 'Checking stored price count'
        : `${count.toLocaleString()} ${count === 1 ? 'market' : 'markets'} with a stored price`, 'dashboard-venue-price-count');
      if (authoritative && count !== undefined) state.dataset.confirmedCount = count;
      const open = node('button', bookName(venue));
      open.type = 'button';
      open.setAttribute('aria-label', `Show posted ${bookName(venue)} prices`);
      open.onclick = () => {
        if (isMarketCoverage) {
          const query = new URLSearchParams({board_view:'fresh', board_venue:venue});
          for (const name of ['sport', 'family', 'horizon_hours', 'sort']) {
            if (field(name).value) query.set('board_' + name, field(name).value);
          }
          if (searchText()) query.set('board_search', searchText());
          location.assign('/?' + query);
          return;
        }
        field('venue').value = venue;
        field('view').value = 'fresh';
        field('venue').closest('details').open = true;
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

function priceUpdatesDelayed(access) {
  return !access.collection && ['failed', 'retrying', 'stalled'].includes(access.activity?.state);
}

function renderSnapshotClock(packet) {
  const at = boardPublishedAt(packet);
  savedAsOf.hidden = !Number.isFinite(Date.parse(at)) || !savedView() && !pastFreshnessNotice(at);
  if (savedAsOf.hidden) return;
  savedAsOf.dataset.state = savedBoard() ? 'saved' : 'checked';
  snapshotLabel.textContent = savedView() ? 'Snapshot read' : savedBoard() ? 'Last published board'
    : packet?.snapshot_built_at ? 'Board updated' : 'Board read';
  snapshotTime.dateTime = at;
  snapshotTime.title = evidenceClock(at);
  snapshotTime.replaceChildren(document.createTextNode(dateTime(at)));
  if (!savedView() && savedBoard()) snapshotTime.append(' · ', ageNode(at, '', dashboardClock.now()));
}

function renderQuoteFeeds() {
  const provider = field('venue').value;
  const feeds = savedView() ? [] : Object.entries(quoteLanes()).filter(([, feed]) => quoteLaneAlert(feed) &&
    (!provider || feed.provider === provider || feed.provider === 'sportsgameodds'));
  const messages = feeds.map(([id, feed]) => {
    const confirmation = evidenceClock(feed.last_committed_confirmation_at);
    return [quoteLaneNames[id], quoteLaneState(feed), quoteLaneReason(feed) || quoteLaneStage(feed),
      confirmation && `Last confirmed ${confirmation}`].filter(Boolean).join(' · ');
  });
  quoteFeeds.hidden = !messages.length;
  if (quoteFeeds.dataset.messages === JSON.stringify(messages)) return;
  quoteFeeds.dataset.messages = JSON.stringify(messages);
  quoteFeeds.replaceChildren(...messages.map(message => node('p', message)));
}

function renderBoardCoverage(packet) {
  const priced = packet?.valuation_coverage?.priced;
  const unconfirmed = packet?.valuation_coverage?.execution_recheck || 0;
  boardCoverage.hidden = !priced;
  if (boardCoverage.hidden) return;
  const review = unconfirmed ? ` · ${unconfirmed.toLocaleString()} without current venue confirmation` : '';
  boardCoverage.textContent = `At board check · ${priced.toLocaleString()} priced offers reviewed${review}`;
}

function showBoardStatus(message, state = 'checked') {
  status.dataset.state = state;
  loadingBoard.hidden = Boolean(snapshot) || !['loading', 'preparing'].includes(state);
  if (status.textContent !== message) status.textContent = message;
}

function showPublishedBoardStatus(message, feed = '', packet = snapshot) {
  const notice = pastFreshnessNotice(boardPublishedAt(packet)) ? message : '';
  showBoardStatus([feed, notice].filter(Boolean).join(' '), feed || notice ? 'saved' : 'checked');
}

function render(packet) {
  const scrollY = window.scrollY;
  const now = dashboardClock.now();
  const updating = eligibilityDeadline(packet) <= now;
  const expired = expiredWorktable(packet, now);
  if (expired) packet = {...packet, rows: [], scheduled_games: [], schedule_only: [], positive_offers: [],
    venue_books: [], valuation_coverage: undefined, total: 0, live_total: 0};
  renderVenueBooks(packet.venue_books);
  showAppliedFilters(packet.filters || requestedThresholds);
  renderQuoteFeeds();
  renderSnapshotClock(packet);
  renderBoardCoverage(packet);
  const ranked = rankedView();
  const rankLocally = !packet.worktable && sortsByEV();
  const currentRanking = rankLocally && !offset ? (packet.ranked_offers || [])
    .filter(liveEV)
    .map(row => upcomingView() ? {...row, upcoming: true} : row) : [];
  const publishedRows = packet.worktable ? packet.rows : withLiveRanking(packet.rows, currentRanking);
  const page = publishedRows.flatMap(group => {
    const quotes = [group, ...(group.other_quotes || [])].map(row => visibleQuote(row, now)).filter(Boolean);
    if (!quotes.length) return [];
    if (rankLocally || upcomingView() && !liveEV(quotes[0]) && quotes.slice(1).some(liveEV)) {
      quotes.sort(compareRankedOffers);
    }
    const [first, ...other_quotes] = quotes;
    return [{...first, other_quotes}];
  });
  if (rankLocally) page.sort(compareRankedOffers);
  else if (packet.worktable && upcomingView()) page.sort((a, b) => Number(liveEV(b)) - Number(liveEV(a)));
  if (currentRanking.length) page.splice(pageSize());
  const {page: currentRows, protectedBets} = packet.worktable ? {page, protectedBets: new Set()}
    : stablePage(page, packet, now);
  displayedRows = currentRows;
  table.dataset.showQuoteAge = String(currentRows.some(row => showQuoteAge(row, now)));
  const rankedHere = currentRows.filter(liveEV);
  rankedCount.hidden = !ranked || !rankedHere.length;
  if (!rankedCount.hidden) {
    const count = `${rankedHere.length} ranked`;
    rankedCount.textContent = count;
    rankedCount.title = `${count} on this page`;
  }
  const needSlate = upcomingView() && !currentRows.length && packet.scheduled_games?.some(game => Date.parse(game.kickoff) > now);
  renderSchedule(packet.scheduled_games, packet.schedule_only, needSlate);
  renderArrivals(packet, now);
  const focused = document.activeElement;
  const focusedBet = focused?.closest('[data-bet]')?.dataset.bet;
  if (!savedView() && packet.offset === offset) {
    const quotes = currentRows.flatMap(row => [row, ...row.other_quotes]);
    rememberRemoved(ranked ? quotes : quotes.filter(row => current(row) && !quoteStatus(row)));
  }
  else updateInspectorStatus();
  reconcileRows(currentRows, protectedBets);
  compareSelectedVenues();
  openSnapshot.hidden = updating || !ranked || Boolean(currentRows.length) || needSlate;
  table.hidden = !currentRows.length;
  feeNote.hidden = savedView() || !rankedHere.some(row => row.liquidity?.fee_mode?.enabled === false);
  if (focusedBet && document.activeElement !== focused) {
    const refreshed = dashboardRow(focusedBet);
    const control = focused.dataset.focusKey ? rowButton(focused.dataset.focusKey, savedView() ? focused.dataset.exactQuote : null)
      : refreshed?.querySelector('summary');
    const saved = recentButton(focused.dataset.exactQuote);
    (control || refreshed?.querySelector('button') || (saved && (recent.open ? saved : recent.querySelector('summary'))) || reload).focus({preventScroll: true});
  }
  const noLive = ranked && currentRows.length && currentRows.every(row => row.last_seen);
  const onlyUnranked = upcomingView() && currentRows.length && currentRows.every(row => row.upcoming_unranked);
  const message = noLive && page.length ? 'No ranked live offers. Showing last-seen quotes.'
    : dashboardState(packet, page.length && !(onlyUnranked && packet.live_total === 0));
  const venue = field('venue').value;
  const delayedVenues = savedView() ? [] : (packet.venue_books || []).filter(entry =>
    (!venue || entry.venue === venue) && entry.known_markets && entry.access &&
    priceUpdatesDelayed(entry.access) && entry.access.activity.state !== 'retrying' &&
    !entry.expiries?.some(bucket => bucket.count > 0 && Date.parse(bucket.at) > now));
  const feedMessage = delayedVenues.length
    ? `Predict collection delayed for ${delayedVenues.map(entry => bookName(entry.venue)).join(', ')}.` : '';
  if (expired) {
    showBoardStatus(expiredBoardMessage, 'unavailable');
  } else if (updating && !boardReadFailed) {
    showBoardStatus('Updating markets…', 'loading');
  } else if (packet.novig_only) {
    showBoardStatus(venue ? 'Showing recently read Novig quotes.'
      : 'Showing recently read Novig quotes while the full market list updates.', 'checked');
  } else if (packet.novig_sampled && (!venue || venue === 'novig')) {
    showBoardStatus('Showing part of the latest Novig update.', 'checked');
  } else if (!boardReadFailed) {
    const due = deliveryDue(packet, now);
    if (delayedSnapshot(packet) || (!packet.worktable && due)) {
      showPublishedBoardStatus('Board refresh delayed. Showing last published offers.', feedMessage, packet);
    } else if (packet.worktable && (packet.snapshot_state === 'refreshing' || due)) {
      showPublishedBoardStatus('Updating board. Showing last published offers.', feedMessage, packet);
    } else if (failedSports.size) showBoardStatus(`Live updates delayed for ${[...failedSports.keys()].join(', ')}.`, 'saved');
    else showBoardStatus([feedMessage, message].filter(Boolean).join(' '), feedMessage ? 'saved' : 'checked');
  }
  pages.hidden = expired || updating || (!currentRows.length && !offset);
  previous.hidden = next.hidden = !offset && !packet.landing_sampled && packet.total <= pageSize();
  const pageStatus = byId('dashboard-page');
  const range = page.length ? `${packet.offset + 1}–${packet.offset + page.length}` +
    (packet.landing_sampled ? ' upcoming bets'
      : ` of ${Math.max(packet.total, page.length)}${packet.novig_only ? ' recent Novig' : ''} bets`) : 'No ranked bets on this page';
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
  } else if (!activation && scrollY !== window.scrollY) {
    window.scrollTo({top: scrollY, behavior: 'instant'});
  }
  restoreDashboardWindow(cameFromHistory);
}

function schedule(delay = 30000) {
  clearTimeout(refreshTimer);
  if (closed || document.hidden) return;
  refreshTimer = setTimeout(refreshCommitted, delay);
}

function eligibilityDeadline(packet) {
  if (savedView() || !packet.worktable) return Infinity;
  if (packet.next_eligibility_at !== undefined) return Date.parse(packet.next_eligibility_at) || Infinity;
  // Older prepared pages only describe their own rows.
  return Math.min(...packet.rows.map(gameStart).filter(Number.isFinite));
}

function nextWorktableRead() {
  if (!snapshot || boardReadFailed || expiredWorktable()) return worktableReadDelay;
  // The display uses an upper bound on server time. A conditional read
  // fired at that bound may legitimately return the pre-kickoff page.
  // Retry after 250 ms, doubling the interval up to the ordinary poll.
  const overdue = dashboardClock.now() - eligibilityDeadline(snapshot);
  return overdue >= 0 ? Math.min(worktableReadDelay, 250 + overdue) : worktableReadDelay;
}

let lastEligibilityRefresh = -Infinity;
function scheduleDisplay() {
  clearTimeout(displayTimer);
  if (closed || document.hidden || !snapshot) return;
  const now = dashboardClock.now();
  const eligibility = eligibilityDeadline(snapshot);
  // A clock observation or a response arriving after kickoff can skip
  // the timer. Coalesce tied kickoffs and never spin on a stale reply.
  if (eligibility <= now && eligibility > lastEligibilityRefresh) {
    lastEligibilityRefresh = eligibility;
    requestRefresh();
  }
  const quotes = [...snapshot.rows.flatMap(row => [row, ...(row.other_quotes || [])]),
    ...(snapshot.tracked_offers || []), ...(snapshot.positive_offers || []), ...(snapshot.ranked_offers || [])];
  if (selectedQuote) quotes.push(selectedQuote.row);
  // Quote content changes on publication. A visible freshness or market
  // lifecycle boundary can also require a redraw without a new receipt.
  const notices = [boardPublishedAt(snapshot), ...quotes.map(quoteAgeClock)]
    .map(at => Date.parse(at) + freshnessNoticeMs + 1);
  const quoteDeadlines = quotes.map(productionAuthority).filter(Boolean)
    .flatMap(authority => [Date.parse(authority.book_valid_until), Date.parse(authority.reference_valid_until)]);
  const lifecycle = [eligibility, ...quotes.map(marketDeadline), ...notices, ...quoteDeadlines,
    ...(snapshot.scheduled_games || []).map(game => Date.parse(game.kickoff)),
    Date.parse(snapshot.snapshot_expires_at)];
  const deadline = Math.min(...lifecycle.filter(at => at > now));
  if (!Number.isFinite(deadline)) return;
  displayTimer = setTimeout(() => {
    if (deadline <= dashboardClock.now()) {
      render(snapshot);
      if (deadline !== eligibility && (!snapshot.snapshot_built_at || quoteDeadlines.includes(deadline))) requestRefresh();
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
  refreshCurrentDetail();
  if (focused && supportsFocusedUpdates()) refreshFocused();
  else requestRefresh();
}

function refreshCurrentDetail() {
  selectedQuote?.quoteUpdates?.dispatchEvent(new Event('refresh'));
}

function supportsFocusedUpdates() {
  return Boolean(!isMarketCoverage && !usingWorktable && snapshot?.focused_updates && sortsByEV() && !searchText());
}

function dashboardParams() {
  const params = {limit: pageSize(), offset};
  for (const name of filterNames) if (field(name).value) params[name] = field(name).value;
  if (searchText()) params.search = searchText();
  if (upcomingView()) params.view = 'upcoming';
  if (rankedView() && filterOdds) params.filter_odds = '1';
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
  if (!packet.update_scope) {
    boardReadFailed = false;
    recovery.hidden = true;
  }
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
  const viewKey = snapshotKey;
  markDelivery('dashboard', packet, 'visible', {
    current: () => snapshotKey === viewKey,
    revisions: () => visibleBoardRevisions(packet),
  });
  scheduleDisplay();
}

function queueFocusedSports(sports) {
  const sport = field('sport').value;
  const allowed = sport ? [sport] : [...field('sport').options].map(option => option.value).filter(Boolean);
  for (const value of sports || allowed) if (allowed.includes(value)) pendingSports.add(value);
}

function recoverBoardScopes() {
  if (!snapshot?.focused_scopes || !supportsFocusedUpdates()) return;
  queueFocusedSports();
  for (const sport of pendingSports) {
    if (!failedSports.has(sport)) failedSports.set(sport, {at: 0, delay: 0});
  }
  scheduleScopedRetry();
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
  const {limit, offset, ...scope} = dashboardParams();
  const scoped = snapshot.focused_scopes;
  const ownsRead = () => focusedRead === controller && !closed && !document.hidden && snapshotKey === key;
  try {
    const adopt = (packet, started) => {
      if (!ownsRead()) {
        markDelivery('dashboard', packet, 'superseded');
        return false;
      }
      if (!Number.isFinite(Date.parse(packet.read_at)) || packet.partial ||
          !Array.isArray(packet.tracked_offers) || !Array.isArray(packet.positive_offers) ||
          (packet.confirmed_venue_books && !validVenueBookSummary(packet))) {
        throw Error('Stored live offers unavailable');
      }
      if (compareReadTimes(packet.read_at, snapshot.read_at) < 0 || compareReadTimes(packet.read_at, focusedReadAt) < 0) {
        markDelivery('dashboard', packet, 'superseded');
        return false;
      }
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
          if (complete && failedSports.delete(sport)) {
            boardReadFailed = false;
            recovery.hidden = true;
            render(snapshot);
          } else if (!complete && failedSports.has(sport)) retryFocusedSport(sport);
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
      showBoardStatus('Live updates delayed. Showing last published offers.', 'saved');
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
  clearTimeout(pendingHeadRefresh);
  pendingHeadRefresh = undefined;
  clearTimeout(updatesRetryTimer);
  cancelUpdateBatch();
  updatesDelay = initialUpdatesDelay;
  updates?.close();
  updates = undefined;
  refreshAfterRead = false;
  stopFocusedRead();
}

function watchUpdates() {
  stopUpdates();
  connectUpdates();
}

function connectUpdates(resume = false) {
  if (closed || document.hidden || typeof EventSource === 'undefined') return;
  const query = new URLSearchParams();
  for (const name of ['sport', 'family']) if (field(name).value) query.set(name, field(name).value);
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
    const venue = field('venue').value;
    if (notice?.novig_heads || notice?.novig_heads_overflow) {
      const overflow = Boolean(notice.novig_heads_overflow);
      const heads = new Map(Object.entries(notice.novig_heads || {}));
      if (read) {
        overflowDuringRead ||= overflow;
        for (const [id, revision] of heads) commitsDuringRead.set(id, revision);
      }
      // Invalidate the displayed page now, even when the outstanding read
      // subsequently returns 304, an unchanged version or no usable rows.
      if (snapshot?.worktable && !savedView()) {
        invalidateInspector(heads, overflow);
        if (removeSupersededQuotes(snapshot, heads, overflow)) {
          render(snapshot);
          if (read) refreshAfterRead = true;
          else if (pendingHeadRefresh === undefined) {
            // A ready event normally follows the commit. Avoid fetching
            // the same incomplete page twice, but recover a lost event.
            pendingHeadRefresh = setTimeout(requestRefresh, 100);
          }
        }
      }
    }
    const novigBoardReady = notice?.novig_board_ready && (!venue || venue === 'novig');
    if (usingWorktable) {
      if (resumed || novigBoardReady) requestRefresh();
      if (updateBatchTimer === undefined) {
        updateBatchTimer = setTimeout(() => {
          cancelUpdateBatch();
          refreshCurrentDetail();
        }, updateBatchDelay);
      }
      return;
    }
    if (novigBoardReady) requestRefresh();
    if (notice?.novig_board_ready && !notice.sport) return;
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
    if (closed || document.hidden) return;
    updatesRetryTimer = setTimeout(() => connectUpdates(resume || established), updatesDelay);
    updatesDelay = Math.min(updatesDelay * 2, maxUpdatesDelay);
  };
}

async function get(path, params, signal, knownVersion) {
  const headers = knownVersion ? {'If-None-Match': `"${knownVersion}"`} : {};
  const surface = path === '/api/research/dashboard' ? 'dashboard' : undefined;
  if (surface) Object.assign(headers, deliveryHeaders());
  const started = performance.now();
  const response = await fetch(path + '?' + new URLSearchParams(params), {cache: 'no-store', signal, headers});
  if (response.status === 304 || !response.ok) noteDeliveryResponse(null, started, response, surface);
  if (response.status === 304) return null;
  if (!response.ok) throw Object.assign(Error('Stored prices unavailable'), {
    status: response.status, retryAfter: response.headers.get('Retry-After'),
  });
  const packet = await response.json();
  noteDeliveryResponse(packet, started, response, surface);
  return packet;
}

function visibleBoardRevisions(packet) {
  const published = new Set([
    ...(packet.rows || []).flatMap(row => [row, ...(row.other_quotes || [])]),
    ...(packet.tracked_offers || []),
    ...(packet.positive_offers || []),
    ...(packet.ranked_offers || []),
  ].map(row => row.revision));
  return [...rows.querySelectorAll('button[data-exact-quote]')]
    .filter(inViewport)
    .map(button => activationOffers.get(button)?.revision)
    .filter(revision => published.has(revision));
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
  clearTimeout(coverageRetryTimer);
  if (closed || document.hidden || !coverageVisible()) return;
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
    if (prior && compareReadTimes(packet.read_at, prior.packet.read_at) < 0) {
      coverageStatus.textContent = prior.asOf;
      return;
    }
    coverageRetryDelay = initialUpdatesDelay;
    renderCoverage(packet, scope);
    const asOf = Number.isFinite(Date.parse(packet.read_at)) ? `Last successful read ${dateTime(packet.read_at)}.`
      : 'Last successful read time unavailable.';
    lastCoverage = {scope, asOf, packet};
    coverageStatus.textContent = asOf;
  } catch (error) {
    if (coverageRead !== controller || !coverageVisible()) return;
    const failure = error.name === 'TimeoutError' ? 'Coverage request timed out.' : 'Coverage could not be read.';
    const canRetry = error.status === 503 || error.name === 'TimeoutError' || error instanceof TypeError;
    coverageStatus.textContent = `${failure} ${prior ? `Showing saved coverage. ${prior.asOf} ` : ''}${
      canRetry ? 'Retrying…' : 'Refresh coverage to retry.'}`;
    if (canRetry) {
      const serverDelay = Number(error.retryAfter) * 1000;
      coverageRetryTimer = setTimeout(refreshCoverage, Math.max(coverageRetryDelay, serverDelay || 0));
      coverageRetryDelay = Math.min(coverageRetryDelay * 2, maxUpdatesDelay);
    }
  } finally {
    if (coverageRead === controller) {
      coverageRead = undefined;
      coverageRefresh.disabled = false;
    }
  }
}

function invalidateInspector(heads, overflow) {
  if (!selectedQuote?.verification || selectedQuote.row.venue !== 'novig' || !inspector.open) return;
  const {offer, revision} = selectedQuote.verification;
  if (!overflow && (!heads.has(offer) || heads.get(offer) === revision)) return;
  const replaced = heads.has(offer) && heads.get(offer) !== revision;
  if (replaced) {
    selectedQuote.superseded ??= new Set();
    selectedQuote.superseded.add(revision);
    if (selectedQuote.superseded.size > 32) selectedQuote.superseded.delete(selectedQuote.superseded.values().next().value);
  }
  selectedQuote.replaced = true;
  selectedQuote.lastStatus = replaced ? 'Quote replaced' : 'Checking current quote';
  // Keep an already completed verification pinned to the original read.
  // Only a new, independently displayed preview can enable another check.
  verificationRead?.abort();
  verificationPaperRead?.abort();
  verificationRead = verificationPaperRead = undefined;
  inspectorVerify.disabled = true;
  for (const button of verificationResults.querySelectorAll('button')) button.disabled = true;
  if (!verification.hidden) verificationStatus.textContent = selectedQuote.lastStatus + '. Showing the previous check.';
  delete content.dataset.currentExact;
  selectedQuote.quoteUpdates?.dispatchEvent(new CustomEvent('invalidate', {
    // Overflow alone does not prove replacement. A fresh SQL observation
    // can still confirm the same revision after an interrupted update.
    detail: {revision, reason: 'native_observation_superseded', readAt: dashboardClock.now()},
  }));
  showOpeningQuote(selectedQuote.row, true);
  updateInspectorStatus();
}

function removeSupersededQuotes(packet, heads, overflow) {
  if (!packet.worktable || (!overflow && !heads.size) || !Array.isArray(packet.rows)) return false;
  const current = row => row.venue !== 'novig' || (!overflow && (!heads.has(row.id) || heads.get(row.id) === row.revision));
  let removed = false;
  packet.rows = packet.rows.flatMap(group => {
    const quotes = [group, ...(group.other_quotes || [])];
    const kept = quotes.filter(current);
    if (kept.length === quotes.length) return [group];
    removed = true;
    const [first, ...other_quotes] = kept;
    return first ? [{...first, other_quotes}] : [];
  });
  if (packet.positive_offers) {
    const retained = packet.positive_offers.filter(current);
    removed ||= retained.length !== packet.positive_offers.length;
    packet.positive_offers = retained;
  }
  if (removed) {
    // A partial projection is no longer a cacheable copy of the response.
    packet.snapshot_etag = undefined;
    packet.reconciling = true;
    packet.valuation_coverage = null;
  }
  return removed;
}

async function refresh(resetOrder = false, manual = false) {
  if (usingWorktable) clearTimeout(refreshTimer);
  clearTimeout(pendingHeadRefresh);
  pendingHeadRefresh = undefined;
  read?.abort();
  commitsDuringRead.clear();
  overflowDuringRead = false;
  const controller = new AbortController();
  read = controller;
  const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(12000)]);
  const epoch = connectionEpoch;
  const keepControls = rankedView() && snapshot;
  reload.disabled = retry.disabled = !keepControls || manual;
  if (!keepControls) previous.disabled = next.disabled = true;
  const broad = savedView();
  const params = dashboardParams();
  const selectionKey = JSON.stringify(params);
  const basis = params.min_depth_usd ?? 'default';
  const olderWorktable = packet => packet?.worktable && Array.isArray(packet.rows) &&
    compareReadTimes(packet.publication_revision || packet.read_at, publicationRevisions.get(basis)) < 0;
  const matchingSnapshot = snapshot && snapshotKey === selectionKey;
  const hasPrebuiltPage = matchingSnapshot && Boolean(snapshot.snapshot_built_at);
  const pins = new Set();
  if (!usingWorktable && !hasPrebuiltPage && !resetOrder && rankedView()) {
    const controls = [...rows.querySelectorAll('details[open] [data-focus-key]')];
    const offers = [...controls.map(control => activationOffers.get(control)), ...displayedRows];
    for (const row of offers) {
      if (row && /^[0-9a-f]{64}$/.test(row.id)) pins.add(row.id);
      if (pins.size === 100) break;
    }
  }
  let retryDelay;
  const currentRequest = () => read === controller && !closed &&
    !(matchingSnapshot && !usingWorktable && snapshot.focused_updates && epoch !== connectionEpoch);
  if (!snapshot && (!boardReadFailed || resetOrder)) {
    showBoardStatus(broad ? 'Loading saved markets…' : 'Loading markets…', 'loading');
  }
  try {
    const requestStarted = performance.now();
    const live = rankedView() ? {live: '1', ...(pins.size && {pins: [...pins].join(',')})} : {};
    const knownVersion = !manual && !boardReadFailed && hasPrebuiltPage && !snapshot.reconciling && !savedBoard()
      ? snapshot.snapshot_etag || snapshot.snapshot_version : undefined;
    let packet = await get('/api/research/dashboard', {...params, ...live}, signal, knownVersion);
    const observeClock = () => packet.snapshot_built_at
      ? dashboardClock.observe(packet.served_at, requestStarted)
      : dashboardClock.observe(packet.read_at, requestStarted, packet.pre_read_ms);
    if (currentRequest() && !packet && snapshot) render(snapshot);
    if (!currentRequest() || !packet || olderWorktable(packet)) {
      markDelivery('dashboard', packet, 'superseded');
      return;
    }
    if (packet.worktable) {
      usingWorktable = true;
      stopFocusedRead();
    }
    if (packet.snapshot_state === 'expired') {
      retryDelay = worktableReadDelay;
      snapshotWaiting = !snapshot;
      if (snapshot?.worktable) {
        snapshot = {...snapshot, snapshot_state: 'expired'};
        if (!observeClock()) render(snapshot);
      } else {
        showBoardStatus(expiredBoardMessage, 'unavailable');
      }
      return;
    }
    if (packet.snapshot_state === 'preparing' || packet.snapshot_state === 'unavailable') {
      snapshotWaiting = !snapshot;
      retryDelay = usingWorktable ? worktableReadDelay : snapshotWaitingDelay;
      boardReadFailed = Boolean(snapshot);
      if (snapshot) render(snapshot);
      const message = expiredWorktable() ? expiredBoardMessage
        : snapshot ? 'Board refresh delayed. Showing last published offers.'
        : packet.snapshot_state === 'preparing' ? 'Preparing the market list…'
        : 'Market list temporarily unavailable.';
      showBoardStatus(message, snapshot ? 'saved' : packet.snapshot_state);
      if (snapshot && !usingWorktable) recoverBoardScopes();
      return;
    }
    snapshotWaiting = false;
    if (!Array.isArray(packet.rows) || packet.partial) throw Error('Stored prices unavailable');
    if (matchingSnapshot && compareReadTimes(packet.read_at, snapshot.read_at) < 0) return;
    if (packet.worktable && activation) {
      refreshAfterActivation = true;
      return;
    }
    if (!packet.worktable) packet = withPreparedCompatibility(packet);
    const prebuiltRefresh = hasPrebuiltPage && packet.snapshot_built_at;
    if (prebuiltRefresh) {
      const sameBoard = packet.worktable
        ? !snapshot.reconciling && packet.snapshot_version === snapshot.snapshot_version && packet.availability_revision === snapshot.availability_revision &&
          packet.snapshot_etag === snapshot.snapshot_etag
        : compareReadTimes(packet.read_at, snapshot.read_at) === 0;
      if (sameBoard || packet.snapshot_state === 'delayed') {
        boardReadFailed = false;
        // The last paint still owns foreground notifications after a
        // metadata-only response. A new object would orphan its heartbeat.
        Object.assign(snapshot, {snapshot_state: packet.snapshot_state,
          delivery_due_at: packet.delivery_due_at, snapshot_valid_until: packet.snapshot_valid_until});
        if (!observeClock()) render(snapshot);
        scheduleDisplay();
      }
      if (sameBoard) {
        if (manual && supportsFocusedUpdates()) refreshFocused();
        return;
      }
    }
    if (!packet.worktable && matchingSnapshot && compareReadTimes(packet.read_at, focusedReadAt) < 0) {
      if (packet.snapshot_built_at) fullReconciliation = packet;
      if (!document.hidden) refreshFocused();
      return;
    }
    if (offset && offset >= packet.total && (packet.worktable || !(rankedView() && matchingSnapshot))) {
      // Use the regular read path for the last remaining page. It may
      // itself have disappeared, failed or been superseded in transit.
      offset = Math.max(0, Math.floor((packet.total - 1) / pageSize()) * pageSize());
      writeLocation(true);
      refreshAfterRead = false;
      return refresh(true);
    }
    if (!currentRequest() || olderWorktable(packet)) return;
    if (!savedView() && removeSupersededQuotes(packet, commitsDuringRead, overflowDuringRead)) refreshAfterRead = true;
    if (resetOrder) {
      displayedRows = [];
    }
    boardReadFailed = false;
    failedSports.clear();
    recovery.hidden = true;
    adoptVenueBookSummary(packet);
    if (packet.worktable) {
      if (basis !== 'default') for (const key of publicationRevisions.keys()) {
        if (key !== 'default' && key !== basis) publicationRevisions.delete(key);
      }
      publicationRevisions.set(basis, packet.publication_revision || packet.read_at);
    }
    snapshot = packet;
    snapshotPins = pins;
    snapshotKey = selectionKey;
    focusedReadAt = undefined;
    focusedReadSport = undefined;
    fullReconciliation = undefined;
    if (!observeClock()) render(packet);
    markDelivery('dashboard', packet, 'visible', {
      current: () => snapshot === packet,
      revisions: () => visibleBoardRevisions(packet),
    });
    scheduleDisplay();
  } catch (error) {
    if (!currentRequest()) return;
    boardReadFailed = true;
    refreshAfterRead = false;
    const preserve = snapshot?.worktable || matchingSnapshot && snapshotKey === selectionKey;
    if (!preserve) {
      snapshot = snapshotKey = undefined;
      snapshotPins.clear();
      displayedRows = [];
      rememberRemoved([]);
      rows.replaceChildren();
      renderVenueBooks();
      feeNote.hidden = savedAsOf.hidden = rankedCount.hidden = boardCoverage.hidden = true;
      table.hidden = true;
      pages.hidden = true;
    }
    openSnapshot.hidden = !rankedView() || Boolean(rows.children.length);
    const failure = snapshot?.worktable ? 'Couldn’t refresh the board.'
      : broad ? (error.name === 'TimeoutError' ? 'Saved snapshot request timed out.' : 'Saved snapshot could not be read.')
      : 'Live offers could not be read.';
    if (preserve) render(snapshot);
    const nextStep = preserve ? ' Showing the last successful read.' : broad ? '' : ' Refresh to try again.';
    const expired = expiredWorktable();
    showBoardStatus(expired ? expiredBoardMessage : failure + nextStep, preserve && !expired ? 'saved' : 'unavailable');
    recovery.hidden = !broad;
    restoreDashboardWindow(Boolean(returnQuotePosition));
    if (preserve && !usingWorktable) recoverBoardScopes();
  } finally {
    if (read === controller && !closed) {
      read = undefined;
      reload.disabled = retry.disabled = false;
      previous.disabled = !snapshot || offset === 0;
      next.disabled = !snapshot || (!snapshot.landing_sampled && offset + pageSize() >= snapshot.total);
      if (refreshAfterRead && !document.hidden) {
        refreshAfterRead = false;
        refresh();
      } else schedule(retryDelay ?? (usingWorktable ? nextWorktableRead() : undefined));
    }
  }
}

reload.onclick = () => { refreshCurrentDetail(); refresh(!rankedView(), true); };
retry.onclick = () => { refreshCurrentDetail(); refresh(true, true); };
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
  activation = undefined;
  refreshAfterActivation = false;
  boardReadFailed = false;
  failedSports.clear();
  recovery.hidden = true;
  if (snapshot?.worktable && (JSON.parse(snapshotKey).view === 'all') === savedView()) {
    showPublishedBoardStatus('Updating board. Showing last published offers.');
    updateHeading();
    refresh(true);
    if (resubscribe && coverageVisible()) refreshCoverage();
    return;
  }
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
  feeNote.hidden = savedAsOf.hidden = rankedCount.hidden = boardCoverage.hidden = true;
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
  else stopCoverageRead();
}
function stopCoverageRead() {
  clearTimeout(coverageRetryTimer);
  coverageRead?.abort();
  coverageRead = undefined;
  coverageRetryDelay = initialUpdatesDelay;
  coverageRefresh.disabled = false;
}
function resumeVisibleReads() {
  if (closed || document.hidden) return;
  refreshAfterRead = false;
  refreshCurrentDetail();
  refresh();
  if (coverageVisible()) refreshCoverage();
}
coverage.addEventListener('toggle', toggleCoverage);
support.addEventListener('toggle', toggleCoverage);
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
    filterOdds = true;
    writeThresholdInputs();
  }
  changeSelection();
});
filters.addEventListener('change', event => {
  if (event.target.name !== 'search' && !thresholdNames.includes(event.target.name)) changeSelection();
});
clear.onclick = () => {
  for (const name of [...filterNames, 'search']) field(name).value = '';
  filterOdds = false;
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
  updateRelativeAges(savedAsOf, now);
  if (inspector.open) updateRelativeAges(content, now);
}, 1000);
dashboardClock.addEventListener('change', () => {
  if (snapshot) render(snapshot);
  scheduleDisplay();
});
quoteLaneChanges.addEventListener('change', renderQuoteFeeds);
quoteFreshnessChanges.addEventListener('change', () => { if (snapshot) render(snapshot); });
document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    connectionEpoch++;
    stopUpdates();
    read?.abort();
    stopCoverageRead();
    clearTimeout(refreshTimer);
    clearTimeout(displayTimer);
  }
  else if (!closed) {
    if (snapshot) render(snapshot);
    scheduleDisplay();
    watchUpdates();
    resumeVisibleReads();
  }
});
window.addEventListener('online', resumeVisibleReads);
window.addEventListener('pagehide', event => {
  saveDashboardWindow();
  resetVerification();
  connectionEpoch++;
  stopUpdates();
  if (event.persisted) return;
  closed = true;
  read?.abort();
  evidenceRead?.abort();
  selectedQuote?.presentation?.abort();
  stopCoverageRead();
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
    watchUpdates();
    resumeVisibleReads();
  }
});
returnQuotePosition = takeQuotePosition();
if (returnQuotePosition && restoreWindow) restoreWindow.selection = null;
readLocation();
if (isMarketCoverage) {
  document.body.classList.add('market-coverage-page');
  document.title = 'Market coverage · Predict';
  restoreWindow = null;
  support.hidden = false;
  support.open = true;
  if (location.hash === '#diagnostics') byId('diagnostics').open = true;
}
watchUpdates();
refresh();
