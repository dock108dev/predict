// No document, timers or mutable controller state are required to select a page.
import assert from 'node:assert/strict';
import {dashboardQuotes, mergeCommittedOffers} from '../app/dashboard/opportunity_static/current/dashboard-committed.js';
import {afterFeeOdds, savedNovigFeeBasis} from '../app/dashboard/opportunity_static/current/dashboard-price-evidence.js';
import {
  currentArrival, hasLiveEV, resolvePinned, visibleQuote,
} from '../app/dashboard/opportunity_static/current/dashboard-eligibility.js';
import {
  eligibilityDeadline, newerWidePage, nextDisplayChange, pastFreshnessNotice, selectPage,
} from '../app/dashboard/opportunity_static/current/dashboard-page.js';

const now = Date.parse('2026-12-21T12:00:00Z');
const at = ms => new Date(now + ms).toISOString();
const row = {
  id: 'home', bet_id: 'game-home', venue: 'novig', market_id: 'winner', pull_id: 'pull', revision: 'rev1',
  kickoff: at(60000), member_start: at(40000), source_start: at(30000), upcoming: true,
  times: {source_at: at(-100), confirmed_at: at(0), quote_lane: 'novig'},
  book_status: 'fresh', posted: {value: '0.25'}, display: {posted_odds: '+300', fair_odds: '+200', net_ev: '+5%'},
  calculation: {status: 'positive', net_ev_percent: '5', net_ev_ratio: '1/20', as_of: at(0)},
  liquidity: {best_level_purchase_usd: '30'}, reference_checked_at: at(0),
  quote_authority: {environment: 'production', book_valid_until: at(2000), reference_valid_until: at(1000)},
};
const original = structuredClone(row);
const packet = {worktable: true, read_at: at(0), rows: [row]};
// Readiness is a wake only. A newer Novig overlay does not mean the
// wide page has already applied the new exchange revision.
const hints = {
  default: {cents: 2500, version: 'next', built_at: at(100)},
  custom: {cents: 5025, version: 'nextCustom', built_at: at(100)},
};
const wide = {...packet, snapshot_version: 'prev-overlay', snapshot_built_at: at(50), read_at: at(200)};
assert.equal(newerWidePage(hints, wide, '25', '25'), true);
assert.equal(newerWidePage(hints, {...wide, snapshot_version: 'next-overlay'}, '25', '25'), false);
assert.equal(newerWidePage(hints, {...wide, snapshot_built_at: at(101)}, '25', '25'), false);
assert.equal(newerWidePage(hints, wide, '50.25', '25'), true);
assert.equal(newerWidePage(hints, wide, '50.24', '25'), false);
assert.equal(newerWidePage(undefined, wide, '25', '25'), false);
assert.equal(newerWidePage(hints, undefined, '25', '25'), true);
assert.equal(newerWidePage(hints, {...wide, novig_only: true, snapshot_built_at: at(200)}, '25', '25'), true);
const options = {now, view: '', offset: 0, limit: 1, sort: '', lanes: {}};
const deadline = eligibilityDeadline(packet, '');
assert.equal(deadline, now + 30000);
assert.equal(eligibilityDeadline(packet, 'all'), Infinity);
assert.equal(eligibilityDeadline({...packet, next_eligibility_at: at(900)}, ''), now + 900);
assert.deepEqual(nextDisplayChange(packet, null, deadline, now), {deadline: now + 1000, quoteExpires: true});
assert.equal(pastFreshnessNotice(at(-300000), now), false);
assert.equal(pastFreshnessNotice(at(-300001), now), true);
assert.equal(hasLiveEV(row, now + 999, {}), true);
assert.equal(currentArrival(row, now + 1000, {}), false);
assert.equal(hasLiveEV(row, now, {sportsgameodds: {state: 'paused'}}), false);
assert.equal(currentArrival(row, now, {novig: {interrupted_through: at(0)}}), false);

// A cached receipt can have just 200 ms left when first displayed.
// Its observed comparison survives, while the separate action clock stops.
const observed = {...row, quote_authority: {...row.quote_authority, eligible: true,
  book_valid_until: at(200), reference_valid_until: at(25000)}};
for (const elapsed of [0, 199, 200, 201, 6000, 24000]) {
  const quote = visibleQuote(observed, now + elapsed, '');
  assert.equal(hasLiveEV(quote, now + elapsed, {}), true, `comparison at +${elapsed}ms`);
  assert.equal(quote.calculation.net_ev_ratio, '1/20');
  assert.equal(quote.liquidity.best_level_purchase_usd, '30');
  assert.equal(quote.quote_authority.eligible, elapsed < 200);
  assert.equal(quote.quote_authority.book_valid_until, at(200));
  assert.equal(visibleQuote(observed, now + elapsed, 'ranked').id, row.id);
}
assert.equal(visibleQuote(observed, now + 25000, 'ranked'), null);
assert.equal(observed.quote_authority.eligible, true);

const referenceLost = visibleQuote(row, now + 1000, '');
assert.equal(referenceLost.eligibility_reason, 'reference_stale');
assert.equal(referenceLost.display.net_ev, null);
assert.equal(referenceLost.book_status, 'fresh');
assert.equal(referenceLost.last_calculation.revision, 'rev1');
const expired = visibleQuote(row, now + 2000, '');
assert.equal(expired.book_status, 'fresh');
assert.equal(expired.eligibility_reason, 'reference_stale');
assert.equal(expired.quote_authority.eligible, false);
assert.equal(expired.price_is_saved, false);
assert.equal(expired.liquidity.best_level_purchase_usd, '30');
const basis = {fee_mode: {enabled: true}, full_size_supported: true, intended_stake_usd: '25',
  modeled_fee_usd: '0.36945', modeled_stake_usd: '24.99945', modeled_win_profit_usd: '24.26055'};
const ask = {id: row.id, venue: 'novig', revision: 'older', odds: '+100',
  posted: {native_price_probability: '0.5'}, fee_basis: basis};
const carried = visibleQuote({...row, book_status: 'withdrawn', upcoming_unranked: true, saved_price: ask}, now + 2000, '');
assert.equal(afterFeeOdds(savedNovigFeeBasis(carried)), '-103');
assert.equal(hasLiveEV(carried, now + 2000, {}), false);
const interrupted = {...carried, posted: {...ask.posted}};
assert.equal(savedNovigFeeBasis(interrupted), null);
assert.equal(savedNovigFeeBasis({...interrupted, revision: ask.revision}), basis);
assert.equal(savedNovigFeeBasis({...interrupted, revision: ask.revision,
  posted: {native_price_probability: '0.4999'}}), null);
assert.equal(savedNovigFeeBasis({...carried, id: 'another'}), null);
assert.equal(savedNovigFeeBasis({...carried, saved_price: {...ask, fee_basis: undefined}}), null);
assert.equal(afterFeeOdds({...basis, fee_mode: {enabled: false}}), null);
assert.equal(afterFeeOdds({...basis, full_size_supported: false}), null);
assert.equal(afterFeeOdds({...basis, modeled_fee_usd: null}), null);
assert.equal(visibleQuote(row, now + 2000, 'ranked'), null);
assert.equal(visibleQuote(row, now + 30000, ''), null);
assert.equal(hasLiveEV(visibleQuote(row, now + 30000, 'all'), now, {}), false);
assert.equal(resolvePinned(row, null, now, true, '').book_status, 'unobserved');
assert.equal(resolvePinned(row, null, now, false, '').book_status, 'fresh');
assert.equal(resolvePinned(row, {...row, outside_odds_filter: true}, now, true, ''), null);

// A live alternative outranks the expired head, but a worktable page never
// absorbs a focused ranking from another page or mutates the original packet.
const peer = {...row, id: 'peer', venue: 'kalshi', quote_authority: undefined};
const extra = {...peer, id: 'extra', bet_id: 'another'};
const grouped = {...packet, rows: [{...row, other_quotes: [peer]}], ranked_offers: [extra]};
const [best, ...rest] = selectPage(grouped, {...options, now: now + 1000});
assert.equal(best.id, 'peer');
assert.equal(best.other_quotes[0].eligibility_reason, 'reference_stale');
assert.equal(rest.length, 0);
const focused = {...packet, worktable: false, rows: [], ranked_offers: [peer, extra]};
assert.deepEqual(selectPage(focused, options).map(r => r.id), ['extra']);
assert.deepEqual(selectPage(focused, {...options, offset: 1}), []);
const quiet = {...observed, other_quotes: [], native_source: {provider: 'novig'}};
// Explicit removal is different from a missing result in a partial update.
const removal = {id: quiet.id, venue: quiet.venue, bet_id: quiet.bet_id,
  outside_odds_filter: true, eligibility_reason: 'outside_odds_filter'};
const retired = mergeCommittedOffers({...packet, rows: [quiet], positive_offers: [quiet], ranked_offers: [quiet]}, {
  update_scope: {sport: 'other'}, tracked_offers: [removal], positive_offers: [], ranked_offers: [],
}, {pins: new Set([quiet.id]), snapshotPins: new Set(), displayedRows: [quiet], now, resolvePinned});
assert.deepEqual(dashboardQuotes(retired.snapshot), []);
assert.equal(retired.snapshot.rows.length, 0);
const refreshed = mergeCommittedOffers({...packet, rows: [quiet]}, {
  confirmed_venue_books: {venues: [{venue: 'novig', confirmed_priced_markets: 0}]},
  tracked_offers: [quiet], positive_offers: [quiet],
}, {pins: new Set([quiet.id]), snapshotPins: new Set(), displayedRows: [quiet],
  now: now + 201, resolvePinned: (prior, matching, time, checked) => resolvePinned(prior, matching, time, checked, '')});
assert.equal(hasLiveEV(refreshed.snapshot.rows[0], now + 201, {}), true);
assert.equal(currentArrival({...observed, book_status: 'withdrawn'}, now + 201, {}), false);
assert.equal(currentArrival(observed, now + 24000, {}), true);
assert.equal(currentArrival(observed, now + 25000, {}), false);
const larger = {...peer, id: 'z', bet_id: 'large', calculation: {...peer.calculation, net_ev_ratio: '50000000000000001/1000000000000000000'}};
const tied = {...peer, id: 'a', bet_id: 'tie'};
const exactPage = selectPage({...packet, worktable: false, rows: [peer, tied, larger]}, {...options, limit: 3});
assert.deepEqual(exactPage.map(item => item.id), ['z', 'a', 'peer']);
assert.deepEqual(row, original);
console.log('PASS Dashboard eligibility, quote expiry, pins and page selection');
