import {fairOdds, number, odds, percent, venue} from './workspace-format.js';
import {calculationReason} from './dashboard-price-evidence.js';
import {node} from './workspace-ui.js';

const decimal = (value, digits = 4) => value.toFixed(digits).replace(/\.?0+$/, '');
const probability = value => `${decimal(value * 100)}%`;
const cash = (value, digits = 2) => `${value < 0 ? '−' : ''}$${Math.abs(value).toFixed(digits)}`;
const exactCash = value => cash(value, Math.max(2, decimal(value, 6).split('.')[1]?.length || 0));
const sides = {home: 'Home', away: 'Away', over: 'Over', under: 'Under'};

function implied(american) {
  const value = number(american);
  if (value === null || Math.abs(value) < 100) return null;
  return value > 0 ? 100 / (value + 100) : -value / (100 - value);
}

function section(title, ...children) {
  const result = node('section', undefined, 'price-math-step');
  result.append(node('h3', title), ...children);
  return result;
}

function fairMath(reference, side, p, fair) {
  const step = section('How fair odds were calculated');
  if (!(p > 0 && p < 1)) {
    step.append(node('p', 'The fair win probability is unavailable for this quote.'));
    return step;
  }
  const prices = reference?.prices || [];
  const selected = prices.find(price => price.side === side);
  const opposite = prices.find(price => price.side === ({home:'away',away:'home',over:'under',under:'over'})[side]);
  const a = implied(selected?.price_american), b = implied(opposite?.price_american);
  if (reference?.book && a !== null && b !== null && Math.abs(a / (a + b) - p) < 1e-9) {
    step.append(node('p', `${venue(reference.book)} supplied both sides of the same line.`),
      node('p', `${sides[side]} ${odds(selected.price_american)} implies ${probability(a)}. ${sides[opposite.side]} ${odds(opposite.price_american)} implies ${probability(b)}.`),
      node('p', `No-vig win chance = ${probability(a)} ÷ (${probability(a)} + ${probability(b)}) = ${probability(p)}.`));
    if (reference.selection_policy === 'lowest-no-vig-two-trusted-books-2') {
      step.append(node('p', 'Predict used the lowest fair win probability among eligible sportsbooks.'));
    }
  } else {
    step.append(node('p', `Saved fair win probability ${probability(p)}. The original two sportsbook prices are unavailable for this calculation.`));
  }
  step.append(node('p', `1 ÷ ${decimal(p, 6)} = ${decimal(1 / p)}× fair decimal odds (${fair} American).`));
  return step;
}

export function priceMath({posted, postedProbability, book, fair, fairProbability, ev, fees, reference, side,
  committed, winReceipt, lossReceipt, fee, upperBound, reason}) {
  const p = number(fairProbability);
  const q = number(postedProbability) ?? implied(posted);
  const edge = number(ev);
  const outlay = number(committed), win = number(winReceipt), loss = number(lossReceipt);
  const feeAmount = number(fee);
  const netLabel = fees === true ? 'EV after fees' : fees === false ? 'EV before fees' : 'Expected value';
  fair = fair || (p > 0 && p < 1 ? fairOdds(fairProbability) : null);
  const postedLabel = book === 'novig' && postedProbability != null
    ? odds(postedProbability, 'probability', posted, book) : odds(posted, 'american_odds', null, book);
  const root = node('div', undefined, 'price-math');
  const metrics = node('dl', undefined, 'price-math-metrics');
  for (const [label, value, note] of [
    ['Posted odds', postedLabel, q > 0 && q < 1 && `${probability(q)} implied${book === 'novig' ? '' : ` · ${decimal(1 / q)}× payout`}`],
    ['Fair odds', fair || 'Unavailable', p > 0 && p < 1 && `${probability(p)} fair win chance`],
    [netLabel, edge !== null ? percent(edge * 100) : 'Unavailable', null],
  ]) {
    const metric = node('div'), result = node('dd', value);
    if (note) result.append(node('small', note));
    metric.append(node('dt', label), result);
    metrics.append(metric);
  }
  root.append(metrics, fairMath(reference, side, p, fair));
  const expected = section('How EV was calculated');
  if (edge === null) {
    expected.append(node('p', reason || 'A saved EV calculation is unavailable for this quote.'));
  } else if (p > 0 && p < 1 && outlay > 0 && win !== null && loss !== null &&
    Math.abs((p * win + (1 - p) * loss) / outlay - 1 - edge) < 1e-8) {
    const expectedProfit = p * win + (1 - p) * loss - outlay;
    expected.append(node('p', `${exactCash(outlay)} committed · ${exactCash(win)} received if it wins · ${exactCash(loss)} if it loses`));
    if (fees && feeAmount !== null) {
      expected.append(node('p', `Modeled fees ${upperBound ? 'up to ' : ''}${exactCash(feeAmount)} on a win. The cash amounts already include fees.`));
    }
    expected.append(node('p', `Expected profit = (${probability(p)} × ${exactCash(win)}) + (${probability(1 - p)} × ${exactCash(loss)}) − ${exactCash(outlay)} ≈ ${exactCash(expectedProfit)}.`),
      node('p', `EV = expected profit ÷ ${exactCash(outlay)} = ${percent(edge * 100)}.`, 'price-math-result'));
    if (win > outlay && loss === 0 && fees === true) {
      expected.append(node('p', `After-fee payout = ${exactCash(win)} ÷ ${exactCash(outlay)} = ${decimal(win / outlay)}× (${fairOdds(outlay / win)} American).`));
    }
  } else {
    expected.append(node('p', 'The saved EV is shown above. The matching cash flows needed to show its arithmetic are unavailable.'));
  }
  root.append(expected);
  return root;
}

export function nativePriceMath(saved, line) {
  const row = saved.row;
  const published = saved.dashboard_depth;
  const basis = number(line?.basis?.basis_usd);
  // Upcoming rows can carry the published board estimate at a different size
  // from the offer's original capture. Use the matching saved sizing evidence.
  const usePublished = line?.ev != null && published?.modeled_net_ev != null &&
    number(published.modeled_net_ev) === number(line.ev) &&
    (basis === null || number(published.intended_stake_usd) === basis);
  const depth = (usePublished ? published : row.liquidity) || {};
  const outlay = number(depth.modeled_stake_usd), profit = number(depth.modeled_win_profit_usd);
  const loss = number(depth.modeled_loss_usd);
  const percentage = number(row.calculation?.net_ev_percent);
  const reference = line && !line.fair_odds ? null : saved.reference;
  const summary = priceMath({
    posted: line ? line.american : row.display?.posted_odds,
    postedProbability: row.posted?.native_price_probability, book: row.venue,
    fair: line ? line.fair_odds : row.display?.fair_odds,
    fairProbability: reference?.probability, reference, side: row.side,
    ev: line ? line.ev : row.calculation?.net_ev_ratio ?? (percentage === null ? null : percentage / 100),
    fees: saved.fee_mode?.enabled, committed: outlay,
    winReceipt: outlay !== null && profit !== null ? outlay + profit : null,
    lossReceipt: outlay !== null && loss !== null ? outlay + loss : null,
    fee: depth.modeled_fee_usd, upperBound: depth.fee_is_upper_bound,
    reason: calculationReason(line ? line.basis?.reason : row.calculation?.reason),
  });
  if (depth.price_model && depth.modeled_native_quantity && number(depth.modeled_purchase_usd) !== null) {
    const sizing = section('Size at the posted ask',
      node('p', `${exactCash(number(depth.target_profit_usd))} net win target · ${depth.modeled_native_quantity} contracts required · ${exactCash(number(depth.modeled_purchase_usd))} purchase cost.`),
      node('p', `${depth.best_level_quantity} contracts displayed · ${depth.full_size_supported ? 'Target size displayed' : depth.size_status === 'partial_size' ? 'Thin at ask' : 'Depth unconfirmed'}.`));
    if (profit !== null) sizing.append(node('p', `Modeled profit on a win after fees = ${exactCash(profit)}.`));
    summary.lastChild.before(sizing);
  }
  return summary;
}
