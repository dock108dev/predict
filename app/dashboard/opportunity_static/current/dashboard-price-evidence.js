import {american, rational} from './comparison-board.js';
import {fairOdds, number, readable} from './workspace-format.js';

export const lastKnownSportsbookEV = 'EV using last-known sportsbook odds';
// A rounded-down cent would understate the required capital or fee cap.
export const pricingCash = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD', maximumFractionDigits: 6});

const reasons = {
  native_book_unverified: 'This venue book has not been verified.',
  book_unobserved: 'No confirmed venue book',
  depth_contract_unverified: 'Venue contract could not be verified',
  depth_fee_rounding_unverified: 'Venue fee rounding could not be verified',
  depth_grading_partition_unverified: 'Venue grading rules could not be verified',
  depth_reference_unavailable: 'No exact sportsbook reference',
  depth_settlement_unverified: 'Venue settlement terms could not be verified',
  execution_book_unverified: 'No exact venue confirmation',
  fee_rounding_ambiguous: 'Venue fee rounding is ambiguous',
  fee_schedule_unverified: 'Venue fee schedule could not be verified',
  native_book_confirmation_expired: 'Recheck before execution',
  native_book_confirmation_unavailable: 'No exact venue confirmation',
  native_book_gap: 'Venue feed interrupted',
  native_market_withdrawn: 'Quote withdrawn',
  native_schedule_changed: 'Game start changed',
  native_reference_publication_busy: 'Sportsbook odds saved. EV update delayed by storage contention',
  native_reference_publication_pending: 'Updating EV with new sportsbook odds',
  reference_two_trusted_books_required: 'Only one trusted book has both sides',
  reference_scoring_scope_conflict: 'Scoring rules differ',
  reference_period_unverified: 'Game period unverified',
  depth_equality_probability_unverified: 'Tie outcome unverified',
  native_snapshot_capacity: 'EV update needs snapshot space',
  native_storage_admission_busy: 'EV update is waiting for a storage write',
  native_storage_capacity: 'EV update deferred by storage limit',
  occurrence_identity_conflict: 'Venue and sportsbook game identities conflict',
  occurrence_unmatched: 'No exact sportsbook game match',
  novig_production_book_unverified: 'Novig Production confirmation unavailable',
  reference_exact_pair_unavailable: 'No exact sportsbook reference',
  reference_revision_changed: 'Sportsbook reference updated',
  reference_stale: 'Sportsbook reference outside the eligible window',
  reference_unavailable: 'No exact sportsbook reference',
  reference_confirmation_unavailable: 'Sportsbook confirmation unavailable',
  reference_update_rejected: 'Sportsbook update rejected for this game',
  reference_source_interrupted: 'Sportsbook feed interrupted',
  reference_withdrawn: 'Sportsbook reference withdrawn',
  unverified_main_line: 'Main line unverified',
  alternate_line: 'Alternate line',
  displayed_size_unknown: 'Size at ask unknown',
  insufficient_model_depth: 'Thin at the modeled stake',
  truncated: 'Insufficient proven depth',
};

// Show contracts at the ask, independent of how much the EV model could fill.
const depthNumber = new Intl.NumberFormat('en-US', {maximumFractionDigits: 6});
export function novigDepth(quantity, probability) {
  const contracts = number(quantity), price = number(probability);
  if (contracts === null || price === null || price <= 0 || price >= 1) return null;
  return depthNumber.format(contracts) + (contracts === 1 ? ' contract' : ' contracts') +
    ' at ' + depthNumber.format(price * 100) + '¢';
}

export const exclusionLabels = {
  no_price: 'No current exchange price',
  price: 'Outside odds range',
  quantity: 'Below minimum size',
  model_depth: reasons.insufficient_model_depth,
  size_unknown: reasons.displayed_size_unknown,
  waiting: 'Awaiting first recorded sportsbook update',
  line: 'Missing exact sportsbook line',
  opposite: 'One side missing at the same book',
  exact_pair: 'No usable pair on the exact line',
  trusted_books: reasons.reference_two_trusted_books_required,
  game: 'Game match unverified',
  terms: 'Market terms differ or are unverified',
  expired: 'Sportsbook prices expired',
  unavailable: 'Sportsbook prices unavailable or withdrawn',
  interrupted: 'Sportsbook feed interrupted',
  rejected: 'Sportsbook update rejected for this game',
  processing: 'EV update pending',
  fees: 'Fee calculation unavailable',
  unknown: 'Reason unknown',
};

export function referenceGap(row) {
  return Object.hasOwn(exclusionLabels, row.reference_gap) ? exclusionLabels[row.reference_gap] : null;
}

export function calculationReason(reason) {
  return reason && (reasons[reason] || readable(reason));
}

export function quoteExecutionReason(authority, now) {
  if (!authority) return null;
  if (!authority.eligible) return calculationReason(authority.reason);
  return calculationReason(quoteDeadlineReason(authority, now));
}

export function referenceExpired(authority, now) {
  return Date.parse(authority?.reference_valid_until) <= now;
}

export function quoteDeadlineReason(authority, now) {
  if (Date.parse(authority?.book_valid_until) <= now) return 'native_book_confirmation_expired';
  if (referenceExpired(authority, now)) return 'reference_stale';
  return null;
}

// Effective odds represent the ordinary winning profit on the modeled cash
// commitment. They do not imply a probability or replace the settlement model.
export function afterFeeOdds(depth) {
  if (depth?.fee_mode?.enabled !== true || (depth.full_size_supported !== true && depth.price_model !== true) ||
      number(depth.modeled_fee_usd) === null) return null;
  try {
    const [stake, stakeScale] = rational(String(depth.modeled_stake_usd));
    const [profit, profitScale] = rational(String(depth.modeled_win_profit_usd));
    if (stake <= 0n || profit <= 0n) return null;
    const denominator = stake * profitScale;
    return american(`${denominator + profit * stakeScale}/${denominator}`).replace('−', '-');
  } catch {
    return null;
  }
}

// A carried price may predate the head and its last EV. Only the saved
// ask that actually supplies the displayed price can supply its fee.
export function savedNovigFeeBasis(row) {
  const ask = row.saved_price;
  if (row.venue !== 'novig' || ask?.venue !== row.venue || !ask.revision || ask.id !== row.id ||
      !ask.posted || ask.odds !== row.display.posted_odds || !(number(ask.fee_basis?.intended_stake_usd) > 0)) return null;
  // During a feed interruption the original ask may still be on screen.
  // Equal rounded American odds alone do not identify the price.
  if (ask.posted !== row.posted && (ask.revision !== row.revision ||
      !ask.posted.native_price_probability ||
      ask.posted.native_price_probability !== row.posted?.native_price_probability)) return null;
  return ask.fee_basis;
}

export function referenceComparisons(reference) {
  if (!reference?.book) return [];
  const prices = reference.required_input_prices || [];
  const candidates = reference.candidate_probabilities || {};
  const books = new Set([reference.book, ...Object.keys(candidates)]);
  return [...books].map(book => {
    const selected = book === reference.book;
    const pair = prices.filter(price => price.venue === book);
    const sides = pair.length === 2 ? pair : selected ? reference.prices || [] : [];
    const take = sides.find(price => price.side === reference.selected_outcome);
    const opposite = sides.find(price => price.side !== reference.selected_outcome);
    const probability = selected ? reference.probability : candidates[book];
    return {book, selected, probability,
      odds: selected ? reference.fair_odds || fairOdds(probability) : fairOdds(probability),
      take, opposite};
  });
}

// The saved event maps display labels to participant IDs. Never infer a
// participant from today's schedule or from the ordering of a "vs" title.
export function quoteIdentity(row, event = {}) {
  const name = side => {
    const labels = Object.entries(event?.participants || {}).filter(([, id]) => id && id === event[side]);
    if (labels.length === 1) return labels[0][0];
    const teams = row.game?.split(' at ');
    return row[side + '_team'] || (teams?.length === 2 && teams[side === 'away' ? 0 : 1]) || undefined;
  };
  return {family:row.family, line:row.line ?? row.selection?.signed_line, side:row.side,
    selection_label:row.selection_label, home:name('home'), away:name('away')};
}

export function lineRole(row) {
  return row.quote_authority || ['main','alternate'].includes(row.line_role) ? row.line_role :
    row.sportsbook_line_role || (row.main_line_verified || row.main === true ? 'main' : row.main_role);
}

export function quoteContext(row) {
  const sport = {NBA:'Basketball', NCAAB:'Basketball', NFL:'Football', NCAAF:'Football', NHL:'Ice hockey', MLB:'Baseball'};
  const role = lineRole(row);
  return [row.league, sport[row.league] || (row.sport && row.sport !== row.league && readable(row.sport)),
    row.period ? readable(row.period) : 'Period not recorded', row.family && readable(row.family),
    row.family !== 'moneyline' && ({main:'Main line', alternate:'Alternate'}[role] || 'Line role unverified')]
    .filter(Boolean).join(' · ');
}
