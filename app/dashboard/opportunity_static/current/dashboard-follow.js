import {compareReadTimes} from './dashboard-committed.js';
import {number} from './workspace-format.js';

export function followVenueZero(followed, summary) {
  const {preview_offer: quote, liquidity: depth} = followed?.result || {};
  if (!quote || !depth || !summary) return null;
  const {sport, family, horizon_seconds: seconds} = summary.scope;
  const original = followed.instrument;
  const at = Date.parse(followed.readAt);
  const kickoff = Date.parse(quote.kickoff || original.kickoff);
  if ((sport && sport !== (quote.league || original.league)) || (family && family !== (quote.family || original.family)) ||
      !(kickoff > at && kickoff <= at + seconds * 1000) || !(Date.parse(quote.eligible_until || depth.valid_until) > at) ||
      !(number(depth.available_purchase_usd) > 0) || number(quote.display.posted_odds) === null) return null;
  const empty = summary.venues.some(row => row.venue === quote.venue && row.confirmed_priced_markets === 0);
  return empty ? {venue: quote.venue, order: compareReadTimes(followed.readAt, summary.read_at)} : null;
}

export function previewDeadline(depth, quote, kickoff) {
  return quote?.eligible_until || depth.valid_until || kickoff;
}

function isPostedStake(quote, depth, stake) {
  const price = number(quote?.posted?.native_price_probability);
  return price !== null && depth.price_limit_policy === 'explicit_limit' &&
    number(depth.limit_price) === price && number(depth.intended_stake_usd) === Number(stake);
}

export function followPreview(state, now, venueZero) {
  const {preview_offer: quote, liquidity: depth} = state.result;
  const until = Date.parse(previewDeadline(depth, quote, state.instrument.kickoff));
  const superseded = venueZero && venueZero.order <= 0;
  const hasPrice = quote?.display.posted_odds && until > now && !superseded;
  const capacity = number(depth.available_purchase_usd);
  const odds = number(quote?.display.posted_odds);
  const ev = number(quote?.calculation?.net_ev_percent);
  let reason;
  if (superseded) reason = 'current_offer_unavailable';
  else if (until <= now) reason = 'native_game_started';
  else if (depth.reason === 'native_book_gap') reason = depth.reason;
  else if (!hasPrice) reason = depth.size_status === 'confirmed_empty' ? 'confirmed_empty' : depth.reason || 'book_unobserved';
  else if (odds === null || odds < Number(state.thresholds.odds_min) || odds > Number(state.thresholds.odds_max)) {
    reason = 'odds_outside_range';
  } else if (ev === null && (depth.reference_reason || quote?.calculation?.reason)) {
    reason = depth.reference_reason || quote.calculation.reason;
  } else if (!isPostedStake(quote, depth, state.thresholds.min_depth_usd)) {
    reason = 'valuation_unavailable';
  } else if (!depth.full_size_supported || capacity === null || capacity < Number(state.thresholds.min_depth_usd)) {
    reason = 'below_minimum_size';
  } else if (ev === null) reason = depth.reason || 'valuation_unavailable';
  return {quote, depth, until, hasPrice, capacity, reason};
}

export function adoptFollow(state, packet) {
  if (!Number.isFinite(Date.parse(packet.read_at)) || compareReadTimes(packet.read_at, state.readAt) < 0) return false;
  state.readAt = packet.read_at;
  state.result = packet.result;
  state.error = undefined;
  const {preview_offer: quote, liquidity: depth} = packet.result;
  const ev = number(quote?.calculation?.net_ev_percent);
  if (ev !== null && depth.full_size_supported && isPostedStake(quote, depth, state.thresholds.min_depth_usd)) {
    state.lastEV = ev;
    state.lastEVAt = quote.calculation.as_of || quote.times?.calculated_at;
  }
  if (packet.result.preview_offer?.display.posted_odds) state.priced = packet.result.preview_offer;
  state.verified = packet.result.preview_offer || state.verified;
  state.anchor = packet.follow_anchor || state.anchor;
  return true;
}
