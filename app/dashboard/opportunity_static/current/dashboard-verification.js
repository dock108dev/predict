import {calculationReason} from './dashboard-price-evidence.js';
import {nativeVenuePrice} from './pregame-prices.js';
import {evidenceClock} from './pregame-liquidity.js';
import {number, percent} from './workspace-format.js';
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

export function verificationCards(packet, selected, latest = false) {
  const {dashboard, production, paper} = packet;
  const paperAt = paper?.book_receipt?.received_at;
  const productionAt = production?.book?.received_at || production?.book_receipt?.received_at;
  const savedAt = dashboard.book?.source_at || dashboard.book?.received_at;
  const basisLabel = cashBasis(dashboard.stake_usd);
  const stakeEVLabel = basisLabel + (dashboard.fee_mode?.enabled === false ? ' EV before fees' :
    dashboard.fee_mode?.enabled === true ? ' after-fee EV' : ' EV');
  const full = paper?.sizing?.full_size;
  const approval = paper?.sizing?.approval;
  const approvalNote = approval?.matches ? 'Matches the recorded Production economics.' :
    verificationReason(approval?.reason);
  const revisionNote = packet.current_revision && packet.current_revision !== packet.revision ?
    'Markets now has a newer quote revision.' : null;
  const revision = node('code', packet.revision.slice(0, 12));
  revision.title = packet.revision;
  const referenceChecks = (dashboard.reference?.required_input_prices || dashboard.reference?.prices || [])
    .map(side => Date.parse(side.checked_at || side.received_at)).filter(Number.isFinite);
  const referenceChecked = referenceChecks.length ? evidenceClock(new Date(Math.min(...referenceChecks)).toISOString()) : null;
  const skew = number(packet.receipt_skew_seconds);
  const caption = node('p', [
    'Fresh-book EVs use the saved sportsbook fair odds.',
    referenceChecked && 'Saved reference checked ' + referenceChecked + '.',
    skew !== null && `Book receipts ${skew.toFixed(3)} seconds apart.`,
  ].filter(Boolean).join(' '), 'dashboard-verification-caption research-muted');
  const saved = card(latest ? 'Latest committed Markets quote' : 'Recorded Markets quote', [
    ['Revision checked', revision], ['Ask', quotePrice(dashboard.book, dashboard.posted_odds)],
    [stakeEVLabel, dashboard.stake_ev_as_displayed || unavailable],
    ['Fair odds', dashboard.fair_odds || unavailable],
    ...modeledFields('$25 net win', dashboard.recorded_net_win),
  ], [
    !latest && selected.older ? 'The Saved EV uses this earlier revision. The ask shown when you selected the row was ' + selected.displayedPrice + '.' : null,
    savedAt && 'Observed ' + evidenceClock(savedAt), revisionNote,
    verificationReason(dashboard.stake_calculation?.reason),
  ]);
  const fresh = card('Fresh Novig Production', [
    ['Ask', quotePrice(production?.book)],
    ['Contracts at ask', quantity(production?.book?.available_best_ask_quantity)],
    [stakeEVLabel, ev(production?.stake_model?.modeled_net_ev)],
    ...modeledFields('$25 net win', production?.net_win),
  ], [
    productionAt && 'Observed ' + evidenceClock(productionAt),
    verificationReason(production?.reason || production?.net_win?.reason),
  ]);
  const checkedPaper = card('Signed Novig Paper', [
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
  return [caption, saved, fresh, checkedPaper];
}
