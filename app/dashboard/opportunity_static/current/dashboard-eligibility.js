// Apply published quote evidence at an explicit display time. A readable price,
// a ranked offer and an executable quote have different authority.
import {calculationReason, quoteDeadlineReason, referenceExpired, referenceGap} from './dashboard-price-evidence.js';
import {number, percent} from './workspace-format.js';
import {quoteWasInterrupted} from './workspace-quote-lanes.js';

export const isRankedView = view => !view || view === 'ranked';

export const gameStart = row => Math.min(Date.parse(row.kickoff),
  Date.parse(row.member_start) || Infinity, Date.parse(row.source_start) || Infinity);
export const marketDeadline = row => row.eligible_until_reason === 'market_lifecycle'
  ? Math.min(gameStart(row), Date.parse(row.eligible_until)) : gameStart(row);
export const productionAuthority = row => row.quote_authority?.environment === 'production' ? row.quote_authority : undefined;
export const current = (row, now) => marketDeadline(row) > now &&
  !['withdrawn', 'unobserved'].includes(row.book_status);
export const ev = row => percent(row.calculation.net_ev_percent) || row.display.net_ev || 'EV unavailable';

function withinComparisonWindow(row, now) {
  return marketDeadline(row) > now && !referenceExpired(productionAuthority(row), now);
}

export function currentArrival(row, now, lanes) {
  return !row.last_seen && !row.eligibility_reason && (!row.book_status || row.book_status === 'fresh') &&
    withinComparisonWindow(row, now) && !interruptedPrice(row, lanes) && !interruptedReference(row, lanes);
}

export function quoteAgeClock(row) {
  if (row.price_is_saved && row.saved_price_at) return row.saved_price_at;
  if (row.venue === 'novig') return row.times?.source_at || row.times?.received_at;
  return row.times?.confirmed_at || row.times?.source_at ||
    (row.native_source ? row.times?.received_at : undefined);
}

function unknownLiquidity(liquidity, reason) {
  return {status: 'unknown', reason: reason || 'book_unobserved', intended_stake_usd: liquidity?.intended_stake_usd,
    book_received_at: liquidity?.book_received_at, published_at: liquidity?.published_at};
}

export function retainedCalculation(row, prior) {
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
  return withinComparisonWindow(row, now) ? row : null;
}

function readableUpcoming(row, now, prior) {
  const fresh = row.book_status === 'fresh' && current(row, now);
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
  const referenceIssue = currentFair ? null : referenceGap(row) || calculationReason(row.calculation?.reason || row.eligibility_reason) ||
    'No exact sportsbook reference';
  return {...row, upcoming_unranked: true, saved_price: saved, saved_reference: savedReference,
    price_is_saved: !fresh && Boolean(saved), saved_price_at: !fresh ? saved?.as_of : row.saved_price_at,
    fair_is_saved: historicalFair, referenceIssue,
    posted: fresh || interrupted ? row.posted : saved?.posted || {},
    display: {...row.display, posted_odds: fresh || interrupted ? row.display.posted_odds : saved?.odds,
      fair_odds: currentFair || savedFair || null}};
}

function applyDeadlines(row, now) {
  const authority = productionAuthority(row);
  const actionReason = quoteDeadlineReason(authority, now);
  if (!actionReason) return row;
  // A delayed response or a 304 can outlive the original execution check.
  // Revoke that permission locally without changing the observed price.
  row = {...row, quote_authority: {...authority, eligible: false, reason: actionReason}};
  if (!referenceExpired(authority, now)) return row;
  row.fair_is_saved = true;
  row.reference_status = 'last_known';
  if (row.saved_reference) row.saved_reference = {...row.saved_reference, valid_until: null};
  if (row.last_seen || ['withdrawn', 'needs_recheck'].includes(row.book_status)) return row;
  const reason = 'reference_stale';
  return {...row, upcoming_unranked: true, eligibility_reason: row.eligibility_reason || reason,
    ranked_until: undefined, dashboard_depth: undefined,
    liquidity: {...row.liquidity, modeled_net_ev: null, eligible: false, supported_eligible: false},
    display: {...row.display, net_ev: null},
    calculation: {...row.calculation, status: 'unavailable', reason, net_ev_ratio: null, net_ev_percent: null}};
}

export function visibleQuote(row, now, view) {
  if (view === 'all') {
    const saved = row.saved_quote || row;
    return {...row, savedSnapshot: true,
      posted: saved.posted || {}, display: saved.display || {}, calculation: saved.calculation || {},
      times: saved.times, savedLiquidity: saved.liquidity};
  }
  row = applyDeadlines(retainedCalculation(row), now);
  if (!view && row.upcoming) {
    if (!(gameStart(row) > now)) return null;
    const quote = !row.upcoming_unranked && marketDeadline(row) > now ? row : readableUpcoming(row, now, row);
    return {...quote, observed_board: true};
  }
  if (isRankedView(view)) return rankedQuote(row, now);
  return current(row, now) && row.book_status !== 'expired' ? row : null;
}

export function savedLiveRow(row) {
  // Page delivery is separate from the prices and calculation in a published offer.
  return Boolean(!row.savedSnapshot && row.legacy_execution);
}

export function hasLiveEV(row, now, lanes) {
  return !row.savedSnapshot && !row.last_seen && !row.upcoming_unranked && !row.eligibility_reason &&
    withinComparisonWindow(row, now) &&
    !interruptedPrice(row, lanes) && !interruptedReference(row, lanes) &&
    !savedLiveRow(row) && ['positive', 'negative', 'zero'].includes(row.calculation.status) &&
    (!row.book_status || row.book_status === 'fresh') && ev(row) !== 'EV unavailable';
}

export function interruptedPrice(row, lanes) {
  return !row?.savedSnapshot && quoteWasInterrupted(row?.times?.quote_lane, row?.times?.confirmed_at, lanes);
}

export function interruptedReference(row, lanes) {
  const checked = row?.reference_checked_at || row?.reference_as_of;
  return !row?.savedSnapshot && Boolean(checked) && quoteWasInterrupted('sportsgameodds', checked, lanes, row?.source_event_id);
}

export function resolvePinned(prior, matching, now, checked, view) {
  if (matching?.outside_odds_filter) return null;
  if (!view && prior.upcoming) {
    if (!(gameStart(matching || prior) > now)) return null;
    const updated = matching && applyDeadlines({...matching, upcoming: true}, now);
    if (updated && !updated.eligibility_reason) return retainedCalculation(visibleQuote(updated, now, view), prior);
    // An exact pin that was requested and is missing cannot establish a live book.
    const source = updated || (checked ? {...prior, book_status: 'unobserved'} : prior);
    if (!updated && !checked) return visibleQuote(prior, now, view);
    return {...readableUpcoming(retainedCalculation(source, prior), now, prior), observed_board: true};
  }
  let quote = matching && (matching.eligibility_reason ? matching : visibleQuote(matching, now, view));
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
