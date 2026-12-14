import {american, rational} from './comparison-board.js';
import {fairOdds, number, readable} from './workspace-format.js';

export const lastKnownSportsbookEV = 'EV using last-known sportsbook odds';

const reasons = {
  book_unobserved: 'No confirmed venue book',
  depth_contract_unverified: 'Venue contract could not be verified',
  depth_fee_rounding_unverified: 'Venue fee rounding could not be verified',
  depth_grading_partition_unverified: 'Venue grading rules could not be verified',
  depth_reference_unavailable: 'No exact sportsbook reference',
  depth_settlement_unverified: 'Venue settlement terms could not be verified',
  fee_rounding_ambiguous: 'Venue fee rounding is ambiguous',
  fee_schedule_unverified: 'Venue fee schedule could not be verified',
  native_book_confirmation_expired: 'Saved venue confirmation window ended',
  native_book_gap: 'Venue feed interrupted',
  native_reference_publication_busy: 'Sportsbook odds saved. EV update delayed by storage contention',
  native_snapshot_capacity: 'EV update needs snapshot space',
  native_storage_admission_busy: 'EV update is waiting for a storage write',
  native_storage_capacity: 'EV update deferred by storage limit',
  occurrence_identity_conflict: 'Venue and sportsbook game identities conflict',
  occurrence_unmatched: 'No exact sportsbook game match',
  reference_exact_pair_unavailable: 'No exact sportsbook reference',
  reference_revision_changed: 'Sportsbook reference updated',
  reference_stale: 'Sportsbook reference outside the eligible window',
  reference_unavailable: 'No exact sportsbook reference',
  reference_withdrawn: 'Sportsbook reference withdrawn',
  truncated: 'Insufficient proven depth',
};

export function calculationReason(reason) {
  return reason && (reasons[reason] || readable(reason));
}

// Effective odds represent the ordinary winning profit on the modeled cash
// commitment. They do not imply a probability or replace the settlement model.
export function afterFeeOdds(depth) {
  if (depth?.fee_mode?.enabled !== true || depth.full_size_supported !== true ||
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
