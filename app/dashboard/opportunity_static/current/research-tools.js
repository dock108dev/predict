import {bookName} from './pregame-labels.js';
import {bookValidity, evidenceClock, modeledCashflowRows} from './pregame-liquidity.js';
import {ratio} from './pregame-prices.js';
const node=(tag,text,cls)=>{const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e;};
const money=v=>Number.isFinite(ratio(v))?'$'+ratio(v).toFixed(2):'Unavailable';
const official={kalshi:'https://kalshi.com/',polymarket_us:'https://polymarket.us/',novig:'https://www.novig.us/',prophetx:'https://www.prophetx.co/',fanduel:'https://sportsbook.fanduel.com/',draftkings:'https://sportsbook.draftkings.com/',betmgm:'https://sports.betmgm.com/',caesars:'https://sportsbook.caesars.com/',betrivers:'https://www.betrivers.com/'};
export function sizeEvidence(row){
 const size=row.available_size,section=node('p',undefined,'size-evidence');
 section.append(node('strong',size?.status==='observed'?`Observed size: ${size.quantity} ${size.unit} at this price`:'Available size: Unknown'));
 section.append(node('small',size?.status==='observed'?`${size.reason} Source ${size.source_at||'unknown'}; received ${size.received_at}.`:'No price-specific quantity is supplied. Illustrative cash does not establish a fillable amount.'));
 return section;
}
export function verification(row,pick){
 const section=node('section',undefined,'venue-verification'),linkInfo=row.verification_link;
 const summary=[row.game,new Date(row.kickoff).toLocaleString('en-US',{timeZone:'America/New_York',dateStyle:'medium',timeStyle:'short'})+' ET',(row.period||'full_game').replaceAll('_',' '),row.family,pick,bookName(row.venue),'Source '+(row.posted?.units==='american_odds'?row.posted.value:row.display.posted_odds)+' American'].join(' · ');
 if(linkInfo?.url||official[row.venue]){const link=node('a',linkInfo?.scope==='market'?'Open retained market link ↗':'Open '+bookName(row.venue)+' home ↗ (generic)');link.href=linkInfo?.url||official[row.venue];link.target='_blank';link.rel='noopener noreferrer';section.append(link);}
 const copy=node('button','Copy venue check');copy.type='button';const status=node('span');status.setAttribute('role','status');
 copy.onclick=async()=>{try{await navigator.clipboard.writeText(summary);status.textContent='Copied';}catch{status.textContent='Select and copy the summary below.';detail.open=true;}};
 const detail=node('details'),text=node('p',summary);detail.append(node('summary','Exact opportunity to verify'),text);section.append(copy,status,detail);return section;
}
export function oldestLeg(pair){
 const ages=pair.legs.map(r=>Date.parse(r.times?.source_at));
 if(!ages.every(Number.isFinite))return 'Older leg: age unknown';
 const minutes=Math.max(0,Math.floor((Date.now()-Math.min(...ages))/60000));
 return 'Older leg: '+(minutes<60?minutes+'m':Math.floor(minutes/60)+'h '+minutes%60+'m')+' ago';
}
const inactiveBooks = new Set([
  'native_book_gap', 'native_book_confirmation_expired', 'native_observation_superseded', 'identity_revision_changed',
  'native_identity_changed', 'native_identity_expired', 'native_schedule_changed', 'native_game_started', 'fee_mode_changed',
  'native_market_withdrawn', 'native_market_halted',
]);
const amountHistoryKey = 'predict-dashboard-amount-checks-v1';
const amountDraftKey = 'predict-dashboard-amount-drafts-v1';
let amountHistory = new Map();
let amountDrafts = new Map();
try { amountHistory = new Map(JSON.parse(sessionStorage.getItem(amountHistoryKey) || '[]')); } catch {}
try { amountDrafts = new Map(JSON.parse(sessionStorage.getItem(amountDraftKey) || '[]')); } catch {}

function amountQuoteKey(quote) {
  const identity = [quote.market_id, quote.pull_id, quote.id, quote.revision];
  return identity.every(value => typeof value === 'string' && value) ? JSON.stringify(identity) : null;
}

function writeLastEvaluation(indicator, check) {
  if (!check) return;
  indicator.textContent = ['Last evaluation', money(check.amount), evidenceClock(check.at), check.disposition].filter(Boolean).join(' · ');
  indicator.hidden = false;
}

export function lastAmountEvaluation(quote) {
  const indicator = node('p', undefined, 'comparison-context amount-last-evaluation');
  indicator.hidden = true;
  writeLastEvaluation(indicator, amountHistory.get(amountQuoteKey(quote)));
  return indicator;
}

function dashboardResult(result, now) {
  const depth = result.liquidity;
  // The Dashboard amount API exposes lifecycle validity independently of the
  // original receipt and HTTP cache clocks in liquidity_evidence.
  const offerUntil = result.preview_offer?.eligible_until;
  const fixedProfit = depth?.sizing_mode === 'fixed_profit';
  const bookEndsFirst = fixedProfit && Number.isFinite(Date.parse(depth?.valid_until)) &&
    (!Number.isFinite(Date.parse(offerUntil)) || Date.parse(depth.valid_until) < Date.parse(offerUntil));
  const validUntil = bookEndsFirst ? depth.valid_until : offerUntil || depth?.valid_until;
  const deadline = Date.parse(validUntil);
  const closed = deadline <= now;
  // The fixed-profit estimate and the observed comparison in the same
  // response have different deadlines. Losing one never renews the other.
  const authority = result.preview_offer?.quote_authority;
  const bookValidUntil = authority && authority.environment !== 'production' ? undefined :
    depth?.book_valid_until || authority?.book_valid_until;
  const bookDeadline = Date.parse(bookValidUntil);
  const confirmationExpired = bookDeadline <= now || Date.parse(result.preview_offer?.execution_valid_until) <= now;
  const observationDeadline = Date.parse(result.preview_offer?.observed_until);
  const referenceDeadline = Date.parse(authority?.reference_valid_until);
  const observed = observationDeadline > now;
  const inactive = closed || inactiveBooks.has(depth?.reason) || (fixedProfit && confirmationExpired);
  if (inactive) {
    const nextDeadline = Math.min(observationDeadline,
      referenceDeadline > now ? referenceDeadline : Infinity, bookDeadline > now ? bookDeadline : Infinity);
    return {deadline: observed ? nextDeadline : Infinity, inactive, observed, model: {
      ...result,
      preview_offer: observed || depth?.reason === 'native_book_gap' || confirmationExpired ? result.preview_offer : null,
      liquidity_book_inactive: true,
      liquidity: {
        status: 'unknown', size_status: 'unknown',
        reason: depth?.reason || (confirmationExpired ? 'native_book_confirmation_expired'
          : referenceDeadline <= now ? 'reference_stale'
          : fixedProfit && (bookEndsFirst || result.preview_offer?.eligible_until_reason === 'market_lifecycle')
          ? 'native_market_halted' : 'native_game_started'),
        intended_stake_usd: depth?.intended_stake_usd,
        book_received_at: depth?.book_received_at || depth?.book_known_at,
        book_source_at: depth?.book_source_at,
        receipt_id: depth?.receipt_id,
        as_of: depth?.as_of,
        published_at: depth?.published_at,
        valid_until: validUntil,
        book_valid_until: bookValidUntil,
      },
    }};
  }
  // Cash sizing can outlive either confirmation. An expired reference
  // removes the probability-dependent values, leaving the fill and fee.
  if (!fixedProfit && authority?.environment === 'production') {
    if (referenceDeadline <= now) {
      return {deadline, inactive, model: {...result, liquidity: {
        ...depth, reason: 'reference_stale', modeled_net_ev: null, modeled_expected_profit_usd: null,
        eligible: false, supported_eligible: false,
      }}};
    }
    if (referenceDeadline < deadline) return {deadline: referenceDeadline, inactive, model: result};
  }
  return {deadline, inactive, model: result};
}

function dashboardFeedback(depth, requestedAmount) {
  const reason = depth?.reason;
  if (reason === 'native_book_gap') return 'Current size unavailable during a venue feed interruption.';
  if (reason === 'native_book_confirmation_expired') return 'Current size unavailable. The venue confirmation expired.';
  if (reason === 'native_observation_superseded') {
    return 'The saved book changed. Current liquidity is unknown.';
  }
  if (['identity_revision_changed', 'native_identity_changed', 'native_identity_expired', 'native_schedule_changed'].includes(reason)) {
    return 'The market changed. Reopen the current quote to evaluate its amount.';
  }
  if (reason === 'native_game_started') {
    return 'The game has started. The saved book is available as evidence.';
  }
  if (reason === 'fee_mode_changed') {
    return 'The fee setting changed. Evaluate the amount using the current setting.';
  }
  if (depth?.size_status === 'confirmed_empty' || depth?.status === 'confirmed_empty') {
    return 'The current book shows no available size.';
  }
  if (depth?.size_status === 'above_limit' || depth?.status === 'above_limit') {
    return 'The displayed prices exceed the limit.';
  }
  const sized = depth?.size_status || depth?.status;
  if (depth?.modeled_stake_usd != null && ['full_size', 'partial_size', 'below_ev_floor'].includes(sized)) {
    const amount = money(requestedAmount || depth.intended_stake_usd);
    const supported = 'The current book models '+money(depth.modeled_stake_usd)+' of '+amount+' requested.';
    return supported+(depth.modeled_net_ev == null ? ' EV is unavailable.' : '');
  }
  return 'Current size is unknown.';
}

function evaluationDisposition(depth) {
  const state = depth?.size_status || depth?.status;
  switch (depth?.reason) {
    case 'native_book_gap': return 'Current size unavailable during a venue feed interruption.';
    case 'native_observation_superseded': return 'The saved book was replaced. This check did not obtain a current book.';
    case 'identity_revision_changed':
    case 'native_identity_changed':
    case 'native_identity_expired':
    case 'native_schedule_changed': return 'The exact quote or its schedule changed.';
    case 'native_game_started': return 'The game was outside the pregame window.';
    case 'fee_mode_changed': return 'The saved calculation used a different fee setting.';
    case 'fee_schedule_unverified':
    case 'fee_cutover_time_unverified':
    case 'fee_rounding_ambiguous': return 'Applicable fees could not be verified.';
  }
  if (state === 'confirmed_empty') return 'The matching book showed no available size.';
  if (state === 'above_limit' || state === 'price_above_limit') return 'The matching book had no price within the limit.';
  if (depth?.modeled_stake_usd != null && ['full_size', 'partial_size', 'below_ev_floor'].includes(state)) {
    const ev = depth.modeled_net_ev == null ? ' EV was unavailable.' : '';
    return 'Modeled '+money(depth.modeled_stake_usd)+' using a matching book at the time of this check.'+ev;
  }
  return 'Available size could not be verified for this quote.';
}

function archivedCalculation(depth, originalMode, label, dashboard, book) {
  if (depth?.modeled_stake_usd == null) return null;
  const history = node('details', undefined, 'amount-saved-calculation');
  const facts = node('dl', undefined, 'dashboard-facts');
  facts.append(node('dt','Requested cash'),node('dd',money(depth.intended_stake_usd)));
  for (const [label, value] of [
    ...modeledCashflowRows({...depth,fee_mode:depth.fee_mode || originalMode},book),
    ['Earlier calculation time',evidenceClock(depth.as_of)],
    ...(!dashboard ? [['Earlier eligibility deadline',evidenceClock(bookValidity(depth))]] : []),
  ]) {
    if (value != null) facts.append(node('dt',label === 'Supported cash budget' ? 'Modeled cash' : label),node('dd',value));
  }
  history.append(node('summary',label),node('p','Saved evidence from an earlier calculation.','comparison-context'),facts);
  return history;
}

// This component has no journal dependency. Recording always uses the inspected quote.
export function amountResearch(kind,snapshot,renderResult,
  {dataType='all',signal,savedLiquidity,clock,quoteUpdates,initialAnchor,onResponse,priceScopes=false,targetProfit=false,comparisonBudget}={}){
  const frozen = structuredClone(snapshot);
  const dashboard = kind === 'dashboard';
  const quoteKey = dashboard ? amountQuoteKey(frozen) : null;
  const draftKey = targetProfit ? 'dashboard-win-target' : quoteKey && JSON.stringify([frozen.market_id, frozen.id]);
  const draft = amountDrafts.get(draftKey);
  const section = node('section', undefined, targetProfit ? 'amount-research dashboard-target' : 'amount-research');
  const heading = node('h3','Explore an amount');
  const intro = node('p',dashboard?'Read-only research using saved books. Results show the fee treatment used.':
    'Read-only research · total cash budget, including acquisition fees. No quote or bet is saved.','comparison-context');
  const budgetLabel = dashboard ? 'Cash budget' : 'Illustrative cash budget';
  const form = node('form');
  const label = node('label', targetProfit ? 'Net win target' : budgetLabel+' ($)');
  const input = node(targetProfit ? 'select' : 'input');
  if (targetProfit) {
    form.className = 'dashboard-target-picker';
    input.id = 'dashboard-win-target';
    label.htmlFor = input.id;
    const choices = ['25', '50', '100'];
    for (const value of choices) {
      const option = node('option', '$'+value);
      option.value = value;
      input.append(option);
    }
    input.value = choices.includes(draft?.amount) ? draft.amount : choices[0];
  } else {
    input.type = 'number';
    input.min = '0.01';
    input.max = '1000000';
    input.step = '0.01';
    input.value = draft?.amount ?? String(ratio(kind === 'arb' ? snapshot.basis_usd || '100' : amountHistory.get(quoteKey)?.amount ||
      snapshot.liquidity?.intended_stake_usd || snapshot.fee?.comparison_basis_usd || '100'));
    input.required = true;
    input.inputMode = 'decimal';
    input.setAttribute('aria-label',budgetLabel);
    label.append(input);
  }
  const scopeLabel = priceScopes ? node('label', 'Price levels') : null;
  const priceScope = priceScopes ? node('select') : null;
  if (priceScope) {
    priceScope.dataset.priceScope = '';
    for (const [value, text] of [['ask', 'At ask'], ['displayed_depth', 'Across levels']]) {
      const option = node('option', text);
      option.value = value;
      priceScope.append(option);
    }
    priceScope.value = draft?.priceScope === 'displayed_depth' ? draft.priceScope : 'ask';
    scopeLabel.append(priceScope);
  }
  const presets = node('div',undefined,'amount-presets');
  for (const value of [25,100,500]) {
    const button = node('button','$'+value);
    button.type = 'button';
    button.onclick = () => { input.value = String(value); form.requestSubmit(); };
    presets.append(button);
  }
  const apply = node('button',priceScope ? 'Evaluate' : 'Evaluate amount');
  if (priceScope) apply.setAttribute('aria-label','Evaluate amount');
  apply.type = 'submit';
  const status = node('p',undefined,'comparison-context');
  status.setAttribute('role','status');
  const latest = dashboard && !targetProfit ? lastAmountEvaluation(frozen) : null;
  const output = node('div',undefined,'amount-result');
  if (targetProfit) output.setAttribute('aria-live','polite');
  const overview = kind === 'arb' ? node('div',undefined,'amount-overview') : null;

  let revision = 0, controller, expiryTimer, typingTimer, displayed, quoteAnchor = initialAnchor, pending = false;
  let readFailure;
  let quoteIdentity = frozen;
  let lastVerifiedOffer;
  let latestResultAt = -Infinity;
  const unavailableRevisions = new Map();
  let result = frozen;
  let lastModeled = savedLiquidity || frozen.liquidity;

  function saveDraft() {
    if (!draftKey) return;
    amountDrafts.delete(draftKey);
    amountDrafts.set(draftKey, {amount: input.value, priceScope: priceScope?.value});
    if (amountDrafts.size > 30) amountDrafts.delete(amountDrafts.keys().next().value);
    try { sessionStorage.setItem(amountDraftKey, JSON.stringify([...amountDrafts])); } catch {}
  }

  function reportEvaluation(requestedAmount, disposition, at) {
    const check = {amount: requestedAmount, at: evidenceClock(at) ? at : new Date(clock?.now() ?? Date.now()).toISOString(), disposition};
    writeLastEvaluation(latest, check);
    if (!quoteKey) return;
    amountHistory.delete(quoteKey);
    amountHistory.set(quoteKey, check);
    if (amountHistory.size > 30) amountHistory.delete(amountHistory.keys().next().value);
    try { sessionStorage.setItem(amountHistoryKey, JSON.stringify([...amountHistory])); } catch {}
  }

  function draw(model, archived = null) {
    const open = dashboard ? new Set([...output.querySelectorAll('details[open]')]
      .map(detail => detail.querySelector('summary')?.textContent)) : null;
    const active = output.contains(document.activeElement) && document.activeElement.matches('summary')
      ? document.activeElement.textContent : null;
    if (archived && output.querySelector('.amount-saved-calculation[open]')) archived.open = true;
    renderResult(output,dashboard ? {...model,venue:frozen.venue} : model);
    if (archived) output.append(archived);
    let replacement;
    for (const detail of output.querySelectorAll('details')) {
      const summary = detail.querySelector('summary');
      if (open?.has(summary?.textContent)) detail.open = true;
      if (active && summary?.textContent === active) replacement = summary;
    }
    if (active) (replacement || input).focus({preventScroll: true});
    if (overview) {
      const summary = output.querySelector('.arb-summary');
      if (summary) overview.replaceChildren(summary);
    }
  }

  function refreshDashboard({force = false} = {}) {
    clearTimeout(expiryTimer);
    if (signal?.aborted) return;
    const now = clock?.now() ?? Date.now();
    const {deadline, inactive, observed, model} = dashboardResult(result, now);
    const archivedState = model.liquidity?.reason === 'native_observation_superseded' ? 'superseded' : '';
    const archivedLabel = 'Earlier size estimate'+(archivedState ? ` (${archivedState})` : '');
    const referenceStale = Date.parse(model.preview_offer?.quote_authority?.reference_valid_until) <= now;
    const state = inactive ? [observed, referenceStale, model.liquidity.reason, archivedState].join(':')
      : referenceStale ? 'reference_stale' : 'current';
    if (force || state !== displayed) {
      let presentation = model;
      if (readFailure) presentation = {
        ...model, liquidity_book_inactive: true, amount_read_failed: true,
        liquidity: {status: 'unknown', size_status: 'unknown', intended_stake_usd: input.value},
      };
      else if (targetProfit && section.dataset.evaluatedAmount !== input.value) {
        presentation = {...model, target_pending: true};
      }
      draw(presentation, !targetProfit && (inactive || readFailure) ? archivedCalculation(lastModeled, frozen.fee_mode, archivedLabel, dashboard, frozen.venue) : null);
      displayed = state;
      if (!controller) status.textContent = targetProfit ? '' : readFailure || (quoteUpdates ? '' : dashboardFeedback(model.liquidity, section.dataset.evaluatedAmount));
    }
    if (Number.isFinite(deadline) && !document.hidden) {
      expiryTimer = setTimeout(() => {
        refreshDashboard();
      }, Math.min(2147483647, Math.max(0, Math.ceil(deadline - now))));
    }
  }

  const checkVisibility = () => {
    if (document.hidden) clearTimeout(expiryTimer);
    else refreshDashboard();
  };
  if (dashboard && !signal?.aborted) {
    clock?.addEventListener('change', refreshDashboard, {signal});
    document.addEventListener('visibilitychange',checkVisibility,{signal});
    window.addEventListener('pageshow',checkVisibility,{signal});
    signal?.addEventListener('abort',() => {
      clearTimeout(expiryTimer);
      clearTimeout(typingTimer);
    },{once: true});
  }

  function checkCurrent() {
    if (signal?.aborted || document.hidden || !form.checkValidity()) return;
    if (controller) pending = true;
    else evaluate(false);
  }

  quoteUpdates?.addEventListener('refresh', checkCurrent, {signal});
  if (targetProfit) {
    input.addEventListener('change', () => {
      saveDraft();
      evaluate(false);
    }, {signal});
  } else if (dashboard) {
    input.addEventListener('input', () => {
      saveDraft();
      if (!quoteUpdates) return;
      clearTimeout(typingTimer);
      if (form.checkValidity() && section.dataset.evaluatedAmount !== input.value) {
        status.textContent = 'Updating amount…';
        output.setAttribute('aria-busy','true');
      }
      typingTimer = setTimeout(() => {
        if (form.checkValidity()) evaluate(false);
        else {
          status.textContent = 'Enter a cash budget to evaluate this size.';
          output.removeAttribute('aria-busy');
        }
      }, 250);
    }, {signal});
    priceScope?.addEventListener('change', () => {
      saveDraft();
      if (form.checkValidity()) evaluate(false);
    }, {signal});
  }
  quoteUpdates?.addEventListener('invalidate', event => {
    const {revision: previousRevision, readAt, reason} = event.detail;
    if (!Number.isFinite(readAt)) return;
    if (unavailableRevisions.get(previousRevision) === readAt) return;
    unavailableRevisions.set(previousRevision, readAt);
    if (unavailableRevisions.size > 32) unavailableRevisions.delete(unavailableRevisions.keys().next().value);
    if (reason && result.preview_offer?.revision === previousRevision) {
      if (['reference_withdrawn', 'reference_revision_changed'].includes(reason)) {
        const previous = result.preview_offer;
        result = {...result, preview_offer: {...previous, reference: null, reference_status: 'unavailable',
          calculation: {status: 'unavailable', reason}, display: {...previous.display, fair_odds: null, net_ev: null}},
          liquidity: {
          ...result.liquidity, reason, reference_reason: reason, reference_valid_until: null,
          modeled_net_ev: null, modeled_expected_profit_usd: null,
        }};
      } else {
        result = {liquidity: {reason, intended_stake_usd: input.value}};
      }
      refreshDashboard({force: true});
    }
  }, {signal});

  async function evaluate(explicit) {
    if (!explicit && (signal?.aborted || !form.checkValidity())) return;
    const token = ++revision;
    controller?.abort();
    controller = new AbortController();
    const requestController = controller, requestedAmount = input.value;
    const requestedScope = priceScope?.value;
    if (targetProfit && section.dataset.evaluatedAmount !== requestedAmount) {
      status.textContent = 'Checking liquidity…';
      output.setAttribute('aria-busy','true');
      refreshDashboard({force: true});
    } else if (explicit || priceScope && (section.dataset.evaluatedAmount !== requestedAmount ||
        section.dataset.evaluatedPriceScope !== requestedScope)) {
      status.textContent = dashboard ? 'Checking saved books for '+money(requestedAmount)+'…' :
        'Evaluating modeled cashflows… Previous calculation shown.';
      output.setAttribute('aria-busy','true');
    }
    const timer = setTimeout(() => requestController.abort(),12000);
    const endpoint = dashboard ? '/api/research/dashboard-liquidity' :
      '/api/pregame/research?'+new URLSearchParams({data_type:dataType||'all'});
    const body = dashboard ? {market_id:quoteIdentity.market_id,pull_id:quoteIdentity.pull_id,offer_id:quoteIdentity.id,
      revision:quoteIdentity.revision, ...(targetProfit ? {target_profit_usd: requestedAmount} : {amount:requestedAmount}),
      ...(targetProfit && comparisonBudget ? {comparison_stake_usd: comparisonBudget} : {}),
      ...(quoteAnchor ? {quote_anchor: quoteAnchor} : {}),
      ...(requestedScope === 'displayed_depth' ? {price_scope: requestedScope} : {})} :
      {kind,snapshot:frozen,amount:requestedAmount};
    const requestSignal = signal ? AbortSignal.any([signal,requestController.signal]) : requestController.signal;
    try {
      const requestStarted = performance.now();
      const response = await fetch(endpoint,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:requestSignal});
      const data = await response.json();
      const onRendered = onResponse?.(data, requestStarted, response);
      if (token !== revision || requestSignal.aborted ||
          (dashboard && (input.value !== requestedAmount || priceScope?.value !== requestedScope))) return;
      if (!response.ok) {
        if (quoteAnchor && data.reason === 'dashboard_quote_anchor_expired') {
          quoteAnchor = undefined;
          quoteIdentity = lastVerifiedOffer || frozen;
          pending = true;
          return;
        }
        throw Error(data.error||'Amount calculation unavailable.');
      }
      if (dashboard) {
        const current = data.result;
        const at = data.read_at || current.liquidity?.as_of;
        const readAt = Date.parse(at);
        if (quoteUpdates) {
          quoteAnchor = data.quote_anchor || quoteAnchor;
          if (readAt <= unavailableRevisions.get(current.preview_offer?.revision) || readAt < latestResultAt) return;
          if (Number.isFinite(readAt)) latestResultAt = readAt;
          if (amountQuoteKey(current.preview_offer || {})) lastVerifiedOffer = current.preview_offer;
        }
        const checked = dashboardResult(current, Date.parse(at)).model.liquidity;
        if (explicit) reportEvaluation(requestedAmount, evaluationDisposition(checked), at);
        const {as_of: ignoredPrevious, ...previousDepth} = result.liquidity || {};
        const {as_of: ignoredCurrent, ...currentDepth} = current.liquidity || {};
        const changed = !quoteUpdates || readFailure || (targetProfit && section.dataset.evaluatedAmount !== requestedAmount) ||
          JSON.stringify(current.preview_offer) !== JSON.stringify(result.preview_offer) ||
          JSON.stringify(currentDepth) !== JSON.stringify(previousDepth);
        readFailure = undefined;
        result = {...current, liquidity_evidence: current.liquidity_evidence || result.liquidity_evidence,
          liquidity_evidence_is_saved: !current.liquidity_evidence && Boolean(result.liquidity_evidence)};
        if (!targetProfit && checked?.modeled_stake_usd != null) lastModeled = current.liquidity;
        section.dataset.evaluatedAmount = requestedAmount;
        if (requestedScope) section.dataset.evaluatedPriceScope = requestedScope;
        clock?.observe(data.read_at, requestStarted);
        refreshDashboard({force: changed});
        onRendered?.();
      } else {
        draw(data.result);
        status.textContent = 'Modeled for up to '+money(requestedAmount)+' total cash. '+
          (data.result.liquidity?'See liquidity and fees at this size.':'Size remains unverified.')+' No records saved.';
      }
    } catch (error) {
      if (token === revision && !signal?.aborted && (!dashboard ||
          (input.value === requestedAmount && priceScope?.value === requestedScope))) {
        const message = error.name === 'AbortError' ? 'Amount request timed out. Choose Evaluate amount to retry.' : error.message;
        if (dashboard) {
          readFailure = 'Latest amount read failed. Showing saved evidence.';
          if (explicit) reportEvaluation(requestedAmount, error.name === 'AbortError' ?
            'The saved-book check timed out.' : 'The saved-book check failed.');
          refreshDashboard({force: true});
        } else status.textContent = message+' Previous calculation is preserved.';
      }
    } finally {
      clearTimeout(timer);
      if (token === revision) {
        controller = null;
        output.removeAttribute('aria-busy');
        if (dashboard) {
          const {model} = dashboardResult(result, clock?.now() ?? Date.now());
          status.textContent = targetProfit ? '' : readFailure || (quoteUpdates ? '' : dashboardFeedback(model.liquidity, section.dataset.evaluatedAmount));
        }
        if (pending) {
          pending = false;
          checkCurrent();
        }
      }
    }
  }

  form.onsubmit = event => {
    event.preventDefault();
    if (targetProfit || !form.reportValidity() || signal?.aborted) return;
    clearTimeout(typingTimer);
    pending = false;
    saveDraft();
    evaluate(true);
  };
  if (targetProfit) {
    form.append(label,input);
    section.append(form,status,output);
  } else if (priceScope) {
    form.append(label,scopeLabel,apply);
    section.append(form,status,output,presets);
  } else {
    form.append(label,presets,apply);
    if (quoteUpdates) section.append(heading,form,status,output);
    else if (overview) section.append(overview,heading,intro,form,status,output);
    else section.append(output,heading,intro,form,status);
  }
  if (latest) section.append(latest);
  if (dashboard) {
    refreshDashboard({force: true});
    if (quoteUpdates) checkCurrent();
  }
  else draw(frozen);
  return section;
}
