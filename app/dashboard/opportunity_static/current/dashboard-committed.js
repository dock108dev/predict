// Reconcile one committed packet with the exact offers already on screen.

export const betKey = row => row.ranked_bet_id || row.bet_id || row.id;
export const venueOfferKey = row => JSON.stringify([betKey(row), row.venue, row.id]);

export function compareReadTimes(left, right) {
  if (!right) return 1;
  // Date.parse discards the last three digits of PostgreSQL's microseconds.
  const micros = value => Number((/\.(\d+)/.exec(value)?.[1] || '').padEnd(6, '0').slice(3, 6));
  return Date.parse(left) - Date.parse(right) || micros(left) - micros(right);
}

export function mergeCommittedOffers(snapshot, packet, {pins, snapshotPins, reconciliation, displayedRows, now, resolvePinned}) {
  const emptyVenues = new Set(packet.confirmed_venue_books?.venues.filter(row => row.confirmed_priced_markets === 0)
    .map(row => row.venue));
  const matching = new Map(packet.tracked_offers.map(row => [venueOfferKey(row), row]));
  const prior = new Map(displayedRows.flatMap(row => [row, ...row.other_quotes])
    .map(row => [venueOfferKey(row), row]));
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
  const scope = packet.update_scope;
  const inScope = row => row.league === scope.sport && (!scope.family || row.family === scope.family) &&
    (!scope.venue || row.venue === scope.venue) && (!scope.prefix || row.id.startsWith(scope.prefix));
  const priorPositive = scope ? (snapshot.positive_offers || []).filter(row => !inScope(row)) : [];
  const tracked = reconciliation ? [] : (snapshot.tracked_offers || []).filter(row =>
    !pins.has(row.id) && !emptyVenues.has(row.venue));
  const merged = {...base,
    rows: base.rows.flatMap(({other_quotes = [], ...row}) => {
      const [first, ...rest] = [row, ...other_quotes].map(resolve).filter(Boolean);
      return first ? [{...first, other_quotes: rest}] : [];
    }),
    tracked_offers: [...tracked, ...packet.tracked_offers],
    positive_offers: [...priorPositive, ...packet.positive_offers],
  };
  return {snapshot: merged, snapshotPins: reconciliation ? pins : new Set([...snapshotPins, ...pins])};
}
