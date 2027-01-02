import {calculationReason} from './dashboard-price-evidence.js';
import {nativeVenuePrice} from './pregame-prices.js';
import {evidenceClock} from './pregame-liquidity.js';
import {number, percent, venue} from './workspace-format.js';
import {node, usd} from './workspace-ui.js';

const reasons = {
  invalid_novig_verification_request: 'This quote identity could not be verified.',
  novig_snapshot_unavailable: 'Exact quote evidence is unavailable. The displayed revision is outside retention.',
  novig_latest_quote_unavailable: 'No latest Markets quote is available for this selection.',
  novig_quote_outside_scope: 'Verification requires a Novig Production full-game moneyline, spread, or total.',
  novig_verification_busy: 'Verification is busy. Try again shortly.',
  novig_verification_timeout: 'Verification timed out. Try again.',
  novig_collection_stopped: 'Novig collection is stopped.',
  not_pregame: 'The fixture is no longer pregame.',
  paper_connection_unavailable: 'Signed Paper access is unavailable.',
  paper_participant_roles_conflict: 'Paper team roles could not be matched to the recorded selection.',
  paper_participant_roles_unverified: 'Paper did not confirm the home and away teams.',
  paper_exact_market_unavailable: 'No exact Paper market was found.',
  paper_insufficient_depth: 'Paper could not support the full size.',
  paper_price_movement_limit: 'Paper’s limit exceeds the recorded price.',
  paper_effective_price_worse: 'Paper’s fee-inclusive price is worse.',
  paper_cost_ceiling: 'Paper exceeds the recorded cash amount.',
  production_book_expired: 'The Production book confirmation has expired.',
  production_no_ask: 'The exact Production book has no ask for this selection.',
  production_sequence_regressed: 'The Production book sequence moved backward.',
  recorded_value_unavailable: 'No recorded EV is available for this basis.',
};

export function verificationReason(reason) {
  return reasons[reason] || calculationReason(reason);
}

const unavailable = 'Unavailable';
const quantityFormat = new Intl.NumberFormat('en-US', {maximumFractionDigits: 2});
const cents = value => number(value) === null ? unavailable : quantityFormat.format(number(value) * 100) + '¢';
const cash = value => number(value) === null ? unavailable : usd(number(value));
const cashBasis = value => number(value) === null ? 'Stake' : usd(number(value)) + ' stake';
const ev = value => number(value) === null ? unavailable : percent(number(value) * 100);
const quantity = value => number(value) === null ? unavailable : quantityFormat.format(number(value));

function quotePrice(book, american) {
  const ask = book?.ask_price;
  const odds = nativeVenuePrice({venue:'novig', posted:{native_price_probability:ask}, display:{posted_odds:american}});
  return ask == null ? american || unavailable : odds + ' · ' + cents(ask);
}

function card(heading, entries, notes = []) {
  const group = node('section', undefined, 'dashboard-verification-card');
  const fields = node('dl');
  for (const [label, value] of entries) {
    if (value === unavailable) continue;
    const item = node('div');
    const detail = node('dd');
    detail.append(value);
    item.append(node('dt', label), detail);
    fields.append(item);
  }
  group.append(node('h4', heading), fields,
    ...notes.filter(Boolean).map(note => node('p', note, 'research-muted')));
  return group;
}

function modeledFields(label, result) {
  const shown = [[label + ' EV', ev(result?.modeled_net_ev)]];
  if (result?.full_size_supported) {
    shown.push(['Net win if selection wins', cash(result.modeled_win_profit_usd)],
      ['Modeled cash needed', cash(result.modeled_stake_usd)],
      ['Modeled fees', cash(result.modeled_fee_usd)]);
  }
  return shown;
}

export function verificationSavedCard(packet, selected, latest = false) {
  const {dashboard} = packet;
  const savedAt = dashboard.book?.source_at || dashboard.book?.received_at;
  const basisLabel = cashBasis(dashboard.stake_usd);
  const stakeEVLabel = basisLabel + (dashboard.fee_mode?.enabled === false ? ' EV before fees' :
    dashboard.fee_mode?.enabled === true ? ' after-fee EV' : ' EV');
  const revisionNote = packet.current_revision && packet.current_revision !== packet.revision ?
    'Markets now has a newer quote revision.' : null;
  const revision = node('code', packet.revision.slice(0, 12));
  revision.title = packet.revision;
  const saved = card(latest ? 'Latest committed Markets quote' : 'Recorded Markets quote', [
    ['Revision checked', revision], ['Ask', quotePrice(dashboard.book, dashboard.posted_odds)],
    ['Saved contracts at ask', quantity(dashboard.book?.available_best_ask_quantity)],
    ['Saved book sequence', String(dashboard.book?.sequence ?? unavailable)],
    [stakeEVLabel, dashboard.stake_ev_as_displayed || unavailable],
    ['Recorded fair odds', [dashboard.fair_odds || unavailable,
      dashboard.reference?.book && venue(dashboard.reference.book)].filter(Boolean).join(' · ')],
    ...modeledFields('$25 net win', dashboard.recorded_net_win),
  ], [
    !latest && selected.older ? 'The Saved EV uses this earlier revision. The ask shown when you selected the row was ' + selected.displayedPrice + '.' : null,
    savedAt && 'Observed ' + evidenceClock(savedAt), revisionNote,
    verificationReason(dashboard.stake_calculation?.reason),
  ]);
  return saved;
}

const signed = (value, format) => number(value) === null ? unavailable :
  (number(value) > 0 ? '+' : '') + format(value);

export function verificationBookReason(packet, at) {
  const production = packet.production;
  const until = Date.parse(production?.book?.valid_until);
  return packet.reason || production?.reason || (!production || !Number.isFinite(until) ?
    'production_book_unavailable' : until <= at ? 'production_book_expired' : null);
}

export function verificationProductionCard(packet, at) {
  const {dashboard, production} = packet;
  const reason = verificationBookReason(packet, at);
  const book = reason ? undefined : production.book;
  const observedAt = production?.book_receipt?.received_at;
  const seq = production?.book?.sequence;
  const empty = reason === 'production_no_ask' && production.displayed_price_contracts === '0'
    && Date.parse(production.book?.valid_until) > at;
  return card(reason ? 'Novig Production' : 'Current Novig Production', [
    ['Ask', quotePrice(book)],
    ['Contracts at ask', quantity(book?.available_best_ask_quantity)],
    ...(empty ? [
      ['Contracts at displayed price or better', '0'],
      ['Depth change at displayed limit', signed(production.displayed_price_contracts_change, quantity)],
    ] : []),
    ...(!reason ? [
      ['Available at ask before fees', cash(production.available_purchase_usd)],
      [cashBasis(dashboard.stake_usd) + ' at current ask', production.stake_supported ? 'Covered before fees' : 'Insufficient depth'],
      ...(production.displayed_price_purchase_usd == null ? [] : [
        ['Contracts at displayed price or better', quantity(production.displayed_price_contracts)],
        ['Depth change at displayed limit', signed(production.displayed_price_contracts_change, quantity)],
        ['Available at displayed price or better', cash(production.displayed_price_purchase_usd)],
        [cashBasis(dashboard.stake_usd) + ' at displayed price or better',
          production.displayed_price_stake_supported ? 'Covered before fees' : 'Insufficient depth'],
      ]),
      ['Ask change', signed(production.ask_change, cents)],
      ['Change in best ask size', signed(production.contracts_change, quantity)],
    ] : []),
    ...(seq == null ? [] : [[reason ? 'Received book sequence' : 'Book sequence', String(seq)]]),
  ], [
    observedAt && 'Received ' + evidenceClock(observedAt),
    !reason && 'Valid until ' + evidenceClock(book.valid_until),
    reason && (verificationReason(reason) || 'No current Production ask is available.'),
  ]);
}

export function verificationPaperCard(paper) {
  const paperAt = paper?.book_receipt?.received_at;
  const full = paper?.sizing?.full_size;
  const approval = paper?.sizing?.approval;
  const approvalNote = approval?.matches ? 'Matches the recorded Production economics.' :
    verificationReason(approval?.reason);
  return card('Signed Novig Paper', [
    ['Ask', quotePrice({ask_price:paper?.levels?.[0]?.price})],
    ['Contracts at ask', quantity(paper?.levels?.[0]?.quantity)],
    ['$25 net win EV', ev(full?.ev)],
    ...(full ? [['Full-size limit', cents(full.limit)], ['Modeled cash needed', cash(full.maximum_cash)],
      ['Fee bound', cash(full.fee_bound)], ['Net win if selection wins', cash(full.minimum_net_win)]] :
      number(paper?.sizing?.best_ask_ev) !== null ? [['Best ask EV', ev(paper.sizing.best_ask_ev)]] : []),
  ], [
    paperAt && 'Observed ' + evidenceClock(paperAt),
    paper?.status === 'observed' && paper?.participant_basis && 'Paper confirmed the recorded selection.',
    verificationReason(paper?.reason || paper?.sizing?.reason),
    paper?.reference_status === 'unavailable' && 'No recorded sportsbook reference is available to calculate EV.',
    approvalNote,
  ]);
}
