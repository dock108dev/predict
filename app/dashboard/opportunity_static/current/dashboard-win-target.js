import {depthFeeAssumption} from './pregame-liquidity.js';
import {calculationReason, pricingCash, quoteExecutionReason} from './dashboard-price-evidence.js';
import {number, percent} from './workspace-format.js';
import {node, usd} from './workspace-ui.js';

export function targetProfitSummary(modeled) {
  const depth = modeled.liquidity || {};
  const supported = !modeled.target_pending && !modeled.liquidity_book_inactive && depth.target_status === 'supported';
  const priced = supported || (depth.price_model && !modeled.target_pending && !modeled.liquidity_book_inactive);
  const stake = priced ? number(depth.modeled_stake_usd) : null;
  const amount = depth.price_model ? pricingCash.format : usd;
  const entryFee = priced ? number(depth.modeled_entry_fee_usd) : null;
  const fee = depthFeeAssumption(depth);
  const expected = priced && fee !== 'Fees unverified' ? number(depth.modeled_net_ev) : null;
  const summary = node('div', undefined, 'dashboard-amount-summary');
  const evLabel = depth.fee_is_upper_bound ? 'Estimated net EV' : fee === 'Fees excluded' ? 'EV before fees' : 'Net EV';
  for (const [label, value] of [[evLabel, expected === null ? '—' : percent(expected * 100)],
    [depth.price_model ? 'Required capital' : 'Required stake', stake === null ? '—' : amount(stake)]]) {
    const metric = node('div'), text = node('strong', value);
    if (label === evLabel && expected !== null) text.dataset.sign = expected < 0 ? 'negative' : expected > 0 ? 'positive' : 'zero';
    metric.append(node('small', label), text);
    if (label !== evLabel && depth.fee_model === 'kalshi_direct_taker_order' && entryFee !== null) {
      metric.append(node('small', `${depth.fee_is_upper_bound ? 'Up to ' : ''}${amount(entryFee)} Kalshi direct entry fee included`));
    }
    if (label === evLabel && depth.custom_preview) metric.append(node('small', 'Custom preview'));
    if (label !== evLabel && priced && depth.price_model && depth.modeled_native_quantity)
      metric.append(node('small', depth.modeled_native_quantity + ' contracts required'));
    summary.append(metric);
  }
  const depthAtAsk = modeled.liquidity_book_inactive ? null : depth.at_price_liquidity;
  const available = number(depthAtAsk?.total_purchase_usd);
  const remaining = supported ? number(depthAtAsk?.remaining_purchase_usd) : null;
  const bound = depthAtAsk?.status === 'lower_bound' ? 'At least ' : '';
  const liquidity = node('div', undefined, 'dashboard-target-liquidity');
  liquidity.append(node('small', 'At this price'));
  if (remaining !== null) liquidity.append(node('strong', `${bound}${usd(remaining)} left`));
  if (available !== null) liquidity.append(node(remaining === null ? 'strong' : 'small', `${bound}${usd(available)} total displayed`));

  if (depth.price_model && depth.best_level_quantity != null)
    liquidity.append(node('small', depth.best_level_quantity + ' contracts displayed'));
  const maximum = number(depthAtAsk?.total_net_win_profit_usd);
  const status = node('p', undefined, 'dashboard-amount-result-status');
  if (!modeled.target_pending) {
    if (depth.price_model && depth.modeled_native_quantity && !supported) {
      status.textContent = depth.target_status === 'shortage' ? 'Thin at ask. The modeled size exceeds displayed liquidity.'
        : 'Only partial depth is known. The modeled size is unconfirmed.';
    } else if (depth.target_status === 'shortage') {
      if (maximum !== null && depthAtAsk?.profit_status === 'observed') {
        status.textContent = maximum === 0 ? 'No liquidity at this price.' : `Up to ${usd(maximum)} to win at this price.`;
      } else if (maximum > 0 && depthAtAsk?.profit_status === 'lower_bound') {
        status.textContent = `At least ${usd(maximum)} to win confirmed.`;
      } else {
        status.textContent = 'Not enough liquidity at this price.';
      }
    } else if (modeled.amount_read_failed) {
      status.textContent = 'Liquidity check failed.';
    } else if (!supported) {
      status.textContent = depth.reason === 'native_game_started' ? 'Game started.' :
        depth.reason === 'confirmed_empty' ? 'No liquidity at this price.' :
        calculationReason(depth.reason) || 'Target size unavailable.';
    } else if (expected === null) {
      status.textContent = 'EV unavailable.';
    } else if (modeled.preview_offer?.quote_authority && !modeled.preview_offer.quote_authority.eligible) {
      status.textContent = quoteExecutionReason(modeled.preview_offer.quote_authority);
    }
  }
  return [summary, available !== null || remaining !== null ? liquidity : null, status.textContent ? status : null].filter(Boolean);
}
