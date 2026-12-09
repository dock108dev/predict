import {readable} from './workspace-format.js';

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
