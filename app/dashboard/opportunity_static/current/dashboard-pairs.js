import {bookName} from './pregame-labels.js';
import {evidenceClock} from './pregame-liquidity.js';
import {fairOdds, number, readable, selection} from './workspace-format.js';

const legs = [];
let payoutTarget = '10';
let lastCheck;
let lastModeled;
const dollars = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD', maximumFractionDigits: 5});
const reasons = {
  exact_native_evidence_missing: 'The exact saved native evidence could not be opened.',
  single_quote_capture_has_no_pinned_native_book: 'This captured quote has no pinned native order book.',
  same_game_occurrence_unverified: 'The two quotes could not be matched to the same verified game.',
  market_family_or_period_differs: 'The quotes cover different market types or scoring periods.',
  selected_sides_are_not_opposite: 'The selected quotes do not cover opposite outcomes.',
  signed_lines_are_not_complementary: 'The signed lines are not complementary.',
  depth_settlement_scoring_mismatch: 'The settlement rules do not establish the same full-game score.',
  depth_settlement_unverified: 'A venue settlement rule could not be verified.',
  depth_settlement_equality_mismatch: 'The settlement rules do not establish what happens at an equal score or line.',
  depth_equality_cashflow_unverified: 'A tie or push payout could not be verified.',
  settlement_equality_conflict: 'The venues disagree on whether equality is a modeled outcome.',
  settlement_equality_cashflows_differ: 'The tie or push cashflows differ across the two quotes.',
  exceptional_settlement_conflict: 'The saved venue rules give different treatment for a cancellation or exceptional settlement.',
  books_do_not_overlap_at_read: 'The saved books were not usable together at the time of this check.',
  book_validity_clock_unverified: 'One or both saved books have no verified validity window.',
  native_book_gap: 'Current size unavailable during a venue feed interruption.',
  book_not_yet_published: 'The saved book was published after this check.',
  native_observation_superseded: 'A different book replaced this exact saved quote.',
  native_offer_withdrawn: 'The venue quote was withdrawn.',
  native_market_withdrawn: 'The venue quote was withdrawn.',
  native_market_halted: 'The venue halted this quote.',
  native_terms_changed: 'The saved market terms need review.',
  native_game_started: 'The game is outside the pregame window.',
  native_schedule_changed: 'The game schedule changed.',
  insufficient_displayed_size: 'The displayed book is too small for this payout target at the saved price.',
  no_displayed_size_at_saved_price: 'No size is displayed at this saved price.',
  fee_schedule_unverified: 'The applicable fee schedule is unverified.',
  truncated: 'The available book does not show enough levels to verify the requested payout.',
};

function element(tag, text) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  return node;
}

const reason = value => reasons[value] || readable(value);
const money = value => number(value) == null ? 'Unavailable' : dollars.format(number(value));
const time = value => evidenceClock(value) || 'Not recorded';
const quoteId = row => ({market_id: row.market_id, pull_id: row.pull_id, offer_id: row.id, revision: row.revision});
const sameQuote = (a, b) => JSON.stringify(a) === JSON.stringify(b);

function facts(values) {
  const list = element('dl');
  list.className = 'dashboard-facts';
  for (const [label, value] of values) list.append(element('dt', label), element('dd', value));
  return list;
}

function legResult(pin, leg, now) {
  const section = element('section');
  const fill = leg.fill;
  const terms = leg.settlement || {};
  const savedPrice = number(leg.saved_price);
  const american = fairOdds(leg.saved_price);
  section.append(element('h4', pin.label));
  const unavailable = leg.reason || (Date.parse(leg.kickoff) <= now ? 'native_game_started' :
    Date.parse(leg.valid_until) <= now ? 'native_terms_changed' : null);
  if (unavailable) section.append(element('p', reason(unavailable)));
  if (leg.venue) {
    const access = leg.access;
    section.append(facts([
      ['Saved price', savedPrice == null ? 'Unavailable' :
        `${Number((savedPrice * 100).toFixed(6))}¢ per $1 payout${american ? ` (${american})` : ''}`],
      ['Event / market / outcome', [leg.event_id, leg.market_id, leg.outcome_id].join(' / ')],
      ['Scheduled start', time(leg.kickoff)],
      ['Source time', time(leg.source_at)], ['Received', time(leg.received_at)],
      ['Settlement', terms.available ? [terms.rule_id, readable(terms.overtime), readable(terms.equality)].filter(Boolean).join(' · ') : 'Unverified'],
      ['Cancellation and void treatment', terms.void ? readable(terms.void) : 'Unverified'],
      ['Venue access', [access?.gap && reason(access.gap), access?.collection && reason(access.collection), 'Account access unverified'].filter(Boolean).join(' · ')],
      ...(fill?.supported_payout_usd != null ? [
        ['Displayed winner payout at saved price', `${fill.availability_is_lower_bound ? 'At least ' : ''}${money(fill.supported_payout_usd)}`],
        ['Displayed quantity', `${fill.available_native_quantity} ${readable(fill.quantity_unit)}`],
      ] : []),
      ...(fill?.status === 'supported' ? [
        ['Quantity modeled', `${fill.modeled_native_quantity} ${readable(fill.quantity_unit)}`],
        ['Acquisition funding', money(fill.modeled_stake_usd)],
        ['Fee if this leg wins / loses', `${fill.fee_is_upper_bound ? 'Up to ' : ''}${money(fill.cashflows.win.total_fee_usd)} / ${money(fill.cashflows.loss.total_fee_usd)}`],
      ] : []),
    ]));
  }
  return section;
}

function renderCheck(output, result, pins, now, earlier = false) {
  const windowEnded = Date.parse(result.saved_overlap?.end) <= now;
  const expired = result.status === 'modeled' && windowEnded;
  const label = expired ? 'Earlier pair check (expired)' : earlier ? 'Earlier pair check' : 'Pair checked';
  output.replaceChildren(element('h4', `${label} · ${time(result.at)}`),
    element('p', `Target winning payout ${money(result.requested_gross_payout_per_leg_usd)} per leg.`));
  if (result.reason && result.reason !== 'one_or_both_legs_unavailable') output.append(element('p', reason(result.reason)));
  if (result.saved_overlap) {
    output.append(element('p', `Saved overlap ${time(result.saved_overlap.start)} to ${time(result.saved_overlap.end)}.`));
    if (windowEnded) output.append(element('p', 'The saved books no longer overlap.'));
  }
  if (result.status === 'modeled') {
    const feeLabel = result.fee_mode.enabled ? 'Fees modeled using retained venue terms.' : 'Fees excluded. Modeled fees are $0.';
    const profit = number(result.minimum_modeled_profit_usd);
    output.append(element('p', `${feeLabel} This model covers a completed game. Cancellations and exceptional settlements are outside it.`), facts([
      ['Total cash committed', money(result.combined_funding_usd)],
      ['Lowest modeled net receipt', money(result.minimum_modeled_payout_usd)],
      [profit < 0 ? 'Highest modeled loss' : 'Lowest modeled profit', money(profit < 0 ? -profit : profit)],
    ]));
  }
  for (const [index, leg] of result.legs.entries()) output.append(legResult(pins[index], leg, now));
  output.append(element('p', 'Venue account access and simultaneous fills are unverified.'));
}

export function opposingLegs(row, {signal, clock} = {}) {
  const section = element('section');
  section.className = 'amount-research';
  section.append(element('h3', 'Compare opposing legs'), element('p', 'Keep this exact quote, then open and keep its opposing quote.'));
  const identity = quoteId(row);
  const pin = {identity, label: `${selection(row)} · ${row.game} · ${bookName(row.venue)}`};
  const controls = element('div');
  const form = element('form');
  const label = element('label', 'Target winning payout per leg ($)');
  const amount = element('input');
  Object.assign(amount, {type: 'number', min: '0.01', max: '1000000', step: '0.01', required: true, value: payoutTarget});
  label.append(amount);
  const compare = element('button', 'Check both legs');
  compare.type = 'submit';
  form.append(label, compare);
  const status = element('p');
  status.setAttribute('role', 'status');
  const output = element('div');
  section.append(controls, form, status, output);
  let request;
  let expiry;
  const now = () => clock?.now() ?? Date.now();

  function showCheck() {
    clearTimeout(expiry);
    if (!lastCheck) return output.replaceChildren();
    const {result, pins} = lastCheck;
    const historyOpen = Boolean(output.querySelector('details[open]'));
    renderCheck(output, result, pins, now());
    if (lastModeled && lastModeled !== lastCheck) {
      const history = element('details');
      const saved = element('div');
      history.open = historyOpen;
      renderCheck(saved, lastModeled.result, lastModeled.pins, now(), true);
      history.append(element('summary', 'Earlier completed-game comparison'), saved);
      output.append(history);
    }
    const clockNow = now();
    const next = Math.min(...[result, lastModeled?.result]
      .map(check => Date.parse(check?.saved_overlap?.end)).filter(at => at > clockNow));
    if (Number.isFinite(next)) expiry = setTimeout(showCheck, Math.ceil(next - clockNow));
  }

  function refresh() {
    const kept = legs.some(leg => sameQuote(leg.identity, identity));
    const keep = element('button', kept ? 'This quote is kept' : 'Keep this quote');
    keep.type = 'button';
    keep.disabled = kept || legs.length === 2;
    keep.onclick = () => {
      if (keep.disabled) return;
      legs.push(pin);
      lastCheck = undefined;
      lastModeled = undefined;
      status.textContent = legs.length === 2 ? 'Two exact quotes kept.' : 'First quote kept. Open the opposing quote.';
      refresh();
    };
    const list = element('ul');
    for (const [index, leg] of legs.entries()) {
      const item = element('li', leg.label + ' ');
      const remove = element('button', 'Remove');
      remove.type = 'button';
      remove.setAttribute('aria-label', `Remove ${leg.label}`);
      remove.onclick = () => {
        request?.abort();
        request = undefined;
        legs.splice(index, 1);
        lastCheck = undefined;
        lastModeled = undefined;
        status.textContent = 'Kept quote removed.';
        refresh();
      };
      item.append(remove);
      list.append(item);
    }
    controls.replaceChildren(keep, list);
    form.hidden = legs.length < 2;
    compare.disabled = legs.length !== 2 || Boolean(request);
    showCheck();
  }

  form.onsubmit = async event => {
    event.preventDefault();
    if (legs.length !== 2 || request) return;
    const pins = [...legs];
    payoutTarget = amount.value;
    const controller = new AbortController();
    request = controller;
    compare.disabled = true;
    status.textContent = 'Checking both exact saved quotes…';
    try {
      const response = await fetch('/api/research/dashboard-pair', {method: 'POST', cache: 'no-store',
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(12000)]),
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({legs: pins.map(leg => leg.identity), payout_target: payoutTarget})});
      if (!response.ok) throw new Error();
      const packet = await response.json();
      if (request !== controller || signal?.aborted) return;
      lastCheck = {result: packet.result, pins};
      if (packet.result.status === 'modeled') lastModeled = lastCheck;
      status.textContent = '';
      showCheck();
    } catch {
      if (request === controller) status.textContent = 'Could not check both quotes. Check both legs to retry.';
    } finally {
      if (request === controller) {
        request = undefined;
        compare.disabled = false;
      }
    }
  };
  signal?.addEventListener('abort', () => {
    clearTimeout(expiry);
    request?.abort();
    request = undefined;
  }, {once: true});
  refresh();
  return section;
}
