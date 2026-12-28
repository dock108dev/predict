// Reconcile one committed packet with the exact offers already on screen.

export const betKey = row => row.ranked_bet_id || row.bet_id || row.id;
export const venueOfferKey = row => JSON.stringify([betKey(row), row.venue, row.id]);

// Include the same committed quotes for expiry, paint and delivery evidence.
export function dashboardQuotes(packet) {
  return [...(packet.rows || []).flatMap(row => [row, ...(row.other_quotes || [])]),
    ...(packet.tracked_offers || []).filter(row => !row.outside_odds_filter), ...(packet.positive_offers || []), ...(packet.ranked_offers || [])];
}

export function withPreparedCompatibility(packet) {
  if (!packet.snapshot_built_at || packet.schema !== 'predict-dashboard-1') return packet;
  const mark = row => ({...row, legacy_execution: true});
  return {...packet, rows: packet.rows.map(row => ({...mark(row), other_quotes: (row.other_quotes || []).map(mark)}))};
}

export function compareReadTimes(left, right) {
  if (!right) return 1;
  // Date.parse discards the last three digits of PostgreSQL's microseconds.
  const micros = value => Number((/\.(\d+)/.exec(value)?.[1] || '').padEnd(6, '0').slice(3, 6));
  return Date.parse(left) - Date.parse(right) || micros(left) - micros(right);
}

export function withLiveRanking(rows, offers) {
  if (!offers.length) return rows;
  const groups = new Map(rows.map(({other_quotes = [], ...row}) => [betKey(row),
    new Map([row, ...other_quotes].map(quote => [venueOfferKey(quote), quote]))]));
  for (const row of offers) {
    const key = betKey(row);
    if (!groups.has(key)) groups.set(key, new Map());
    groups.get(key).set(venueOfferKey(row), row);
  }
  return [...groups.values()].map(group => {
    const [row, ...other_quotes] = group.values();
    return {...row, other_quotes};
  });
}

export function mergeCommittedOffers(snapshot, packet, {pins, snapshotPins, reconciliation, displayedRows, now, resolvePinned}) {
  // Novig counts confirmations. Only an actual removal or invalidated
  // observation can withdraw its comparison, even when every check elapsed.
  const emptyVenues = new Set(packet.confirmed_venue_books?.venues.filter(row =>
    row.venue !== 'novig' && row.confirmed_priced_markets === 0)
    .map(row => row.venue));
  const matching = new Map(packet.tracked_offers.map(row => [venueOfferKey(row), row]));
  const prior = new Map(displayedRows.flatMap(row => [row, ...row.other_quotes])
    .map(row => [venueOfferKey(row), row]));
  const resolve = row => {
    const venueEmpty = row.native_source && emptyVenues.has(row.venue);
    if (!pins.has(row.id) && !reconciliation && !venueEmpty) return row;
    const key = venueOfferKey(row);
    const candidate = matching.get(key);
    if (candidate?.outside_odds_filter) return null;
    const previous = prior.get(key) || row;
    // A partial read can omit the exact offer. Keep its published result
    // until the source supplies a replacement or confirms the venue is empty.
    if (!candidate && !venueEmpty) return previous;
    const refreshed = resolvePinned(previous,
      venueEmpty && !candidate?.eligibility_reason ? undefined : candidate, now, true);
    return refreshed && {...refreshed, upcoming: row.upcoming};
  };
  const base = reconciliation || snapshot;
  const scope = packet.update_scope;
  const inScope = row => row.league === scope.sport && (!scope.family || row.family === scope.family) &&
    (!scope.venue || row.venue === scope.venue) && (!scope.prefix || row.id.startsWith(scope.prefix));
  const priorPositive = scope ? (snapshot.positive_offers || []).filter(row =>
    !inScope(row) && !matching.get(venueOfferKey(row))?.outside_odds_filter) : [];
  const priorRanked = scope ? (snapshot.ranked_offers || []).filter(row => !inScope(row))
    .map(row => matching.get(venueOfferKey(row)) || row)
    .filter(row => !row.eligibility_reason && !emptyVenues.has(row.venue)) : [];
  const tracked = reconciliation ? [] : (snapshot.tracked_offers || []).filter(row =>
    !pins.has(row.id) && !emptyVenues.has(row.venue));
  const merged = {...base,
    rows: base.rows.flatMap(({other_quotes = [], ...row}) => {
      const [first, ...rest] = [row, ...other_quotes].map(resolve).filter(Boolean);
      return first ? [{...first, other_quotes: rest}] : [];
    }),
    tracked_offers: [...tracked, ...packet.tracked_offers],
    positive_offers: [...priorPositive, ...packet.positive_offers],
    ranked_offers: [...priorRanked, ...(packet.ranked_offers || [])],
  };
  return {snapshot: merged, snapshotPins: reconciliation ? pins : new Set([...snapshotPins, ...pins])};
}
