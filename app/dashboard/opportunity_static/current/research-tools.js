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
  'stale', 'stale_book', 'native_observation_superseded', 'identity_revision_changed',
  'native_identity_changed', 'native_identity_expired', 'native_schedule_changed', 'native_game_started', 'fee_mode_changed',
  'native_market_withdrawn', 'native_market_halted',
]);
const amountHistoryKey = 'predict-dashboard-amount-checks-v1';
let amountHistory = new Map();
try { amountHistory = new Map(JSON.parse(sessionStorage.getItem(amountHistoryKey) || '[]')); } catch {}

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
  const observation = result.liquidity_evidence_is_saved ? null : result.liquidity_evidence;
  const validUntil = bookValidity(depth, observation);
  const bookUntil = Date.parse(validUntil);
  const referenceUntil = Date.parse(depth?.reference_valid_until);
  const staleBook = bookUntil <= now;
  const staleReference = referenceUntil <= now;
  const missingClock = depth && !validUntil && [depth.modeled_stake_usd, depth.modeled_native_quantity,
    depth.best_level_purchase_usd, depth.available_purchase_usd, depth.best_level_quantity].some(value => value != null);
  const inactive = staleBook || missingClock || inactiveBooks.has(depth?.reason);
  const deadline = Math.min(...[bookUntil, referenceUntil].filter(time => time > now));
  if (inactive) {
    return {deadline: Infinity, inactive, model: {
      ...result,
      preview_offer: null,
      liquidity_book_inactive: true,
      liquidity: {
        status: 'unknown', size_status: 'unknown',
        reason: inactiveBooks.has(depth?.reason) ? depth.reason : staleBook ? 'stale_book' : 'book_time_unverified',
        intended_stake_usd: depth?.intended_stake_usd,
        book_received_at: depth?.book_received_at || depth?.book_known_at,
        book_source_at: depth?.book_source_at,
        receipt_id: depth?.receipt_id,
        as_of: depth?.as_of,
        published_at: depth?.published_at,
        valid_until: validUntil,
      },
    }};
  }
  const model = staleReference ? {
    ...result,
    liquidity: {...depth, modeled_net_ev: null, reason: 'reference_stale', eligible: false, supported_eligible: false,
      status: depth.status === 'below_ev_floor' ? depth.size_status || 'unknown' : depth.status},
  } : result;
  return {deadline, inactive, model};
}

function dashboardFeedback(depth, requestedAmount) {
  const reason = depth?.reason;
  if (reason === 'stale' || reason === 'stale_book') {
    return requestedAmount ? 'The last matching book has expired.' :
      'The book has expired. Evaluate amount to check for a fresh book.';
  }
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
    if (reason === 'reference_stale') {
      return supported+' The fair reference expired.';
    }
    return supported+(depth.modeled_net_ev == null ? ' EV is unavailable.' : '');
  }
  return 'Current size is unknown.';
}

function evaluationDisposition(depth) {
  const state = depth?.size_status || depth?.status;
  switch (depth?.reason) {
    case 'stale':
    case 'stale_book': return 'No fresh saved book matched this quote.';
    case 'book_time_unverified': return 'The saved book’s expiry could not be verified.';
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

function archivedCalculation(depth, originalMode, label) {
  if (depth?.modeled_stake_usd == null) return null;
  const history = node('details', undefined, 'amount-saved-calculation');
  const facts = node('dl', undefined, 'dashboard-facts');
  facts.append(node('dt','Requested cash'),node('dd',money(depth.intended_stake_usd)));
  for (const [label, value] of [
    ...modeledCashflowRows({...depth,fee_mode:depth.fee_mode || originalMode}),
    ['Earlier calculation time',evidenceClock(depth.as_of)],
    ['Earlier book expiry',evidenceClock(bookValidity(depth))],
  ]) {
    if (value != null) facts.append(node('dt',label === 'Supported cash budget' ? 'Modeled cash' : label),node('dd',value));
  }
  history.append(node('summary',label),node('p','Saved evidence from an earlier calculation.','comparison-context'),facts);
  return history;
}

// This component has no journal dependency. Recording always uses the inspected quote.
export function amountResearch(kind,snapshot,renderResult,{dataType='all',signal,savedLiquidity,clock,follow,initialAnchor}={}){
  const frozen = structuredClone(snapshot);
  const dashboard = kind === 'dashboard';
  const quoteKey = dashboard ? amountQuoteKey(frozen) : null;
  const section = node('section', undefined, 'amount-research');
  const heading = node('h3','Explore an amount');
  const intro = node('p',dashboard?'Read-only research using saved books. Results show the fee treatment used.':
    'Read-only research · total cash budget, including acquisition fees. No quote or bet is saved.','comparison-context');
  const budgetLabel = dashboard ? 'Cash budget' : 'Illustrative cash budget';
  const form = node('form'), label = node('label',budgetLabel+' ($)'), input = node('input');
  input.type = 'number';
  input.min = '0.01';
  input.max = '1000000';
  input.step = '0.01';
  input.value = String(ratio(kind === 'arb' ? snapshot.basis_usd || '100' : amountHistory.get(quoteKey)?.amount ||
    snapshot.liquidity?.intended_stake_usd || snapshot.fee?.comparison_basis_usd || '100'));
  input.required = true;
  input.setAttribute('aria-label',budgetLabel);
  label.append(input);
  const presets = node('div',undefined,'amount-presets');
  for (const value of [25,100,500]) {
    const button = node('button','$'+value);
    button.type = 'button';
    button.onclick = () => { input.value = String(value); form.requestSubmit(); };
    presets.append(button);
  }
  const apply = node('button','Evaluate amount');
  apply.type = 'submit';
  const status = node('p',undefined,'comparison-context');
  status.setAttribute('role','status');
  const latest = dashboard ? lastAmountEvaluation(frozen) : null;
  const output = node('div',undefined,'amount-result');
  const overview = kind === 'arb' ? node('div',undefined,'amount-overview') : null;

  let revision = 0, controller, expiryTimer, typingTimer, displayed, followAnchor = initialAnchor, pending = false;
  let followIdentity = frozen;
  let lastVerifiedOffer;
  let latestResultAt = -Infinity;
  const unavailableRevisions = new Map();
  let result = frozen;
  let lastModeled = savedLiquidity || frozen.liquidity;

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
    renderResult(output,model);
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
    const {deadline, inactive, model} = dashboardResult(result, now);
    const archivedUntil = Date.parse(bookValidity(lastModeled));
    const archivedState = archivedUntil <= now ? 'expired' :
      model.liquidity?.reason === 'native_observation_superseded' ? 'superseded' : '';
    const archivedLabel = 'Earlier size estimate'+(archivedState ? ` (${archivedState})` : '');
    const state = inactive ? 'inactive:'+archivedState : model === result ? 'unchanged' : 'reference-expired';
    if (force || state !== displayed) {
      draw(model, inactive ? archivedCalculation(lastModeled, frozen.fee_mode, archivedLabel) : null);
      displayed = state;
      if (!controller) status.textContent = follow ? '' : dashboardFeedback(model.liquidity, section.dataset.evaluatedAmount);
    }
    const next = inactive && archivedUntil > now ? Math.min(deadline, archivedUntil) : deadline;
    if (Number.isFinite(next) && !document.hidden) {
      expiryTimer = setTimeout(() => {
        refreshDashboard();
        if (follow && Date.parse(bookValidity(result.liquidity, result.liquidity_evidence)) <= (clock?.now() ?? Date.now())) {
          checkCurrent();
        }
      }, Math.min(2147483647, Math.max(0, Math.ceil(next - now))));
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

  follow?.addEventListener('refresh', checkCurrent, {signal});
  if (follow) input.addEventListener('input', () => {
    clearTimeout(typingTimer);
    typingTimer = setTimeout(checkCurrent, 250);
  }, {signal});
  follow?.addEventListener('invalidate', event => {
    const {revision: previousRevision, readAt, reason} = event.detail;
    if (!Number.isFinite(readAt)) return;
    if (unavailableRevisions.get(previousRevision) === readAt) return;
    unavailableRevisions.set(previousRevision, readAt);
    if (unavailableRevisions.size > 32) unavailableRevisions.delete(unavailableRevisions.keys().next().value);
    if (reason && result.preview_offer?.revision === previousRevision) {
      result = {liquidity: {reason, intended_stake_usd: input.value}};
      refreshDashboard({force: true});
    }
  }, {signal});

  async function evaluate(explicit) {
    if (!explicit && (signal?.aborted || !form.checkValidity())) return;
    const token = ++revision;
    controller?.abort();
    controller = new AbortController();
    const requestController = controller, requestedAmount = input.value;
    if (explicit) {
      status.textContent = dashboard ? 'Checking saved books for '+money(requestedAmount)+'…' :
        'Evaluating modeled cashflows… Previous calculation shown.';
      output.setAttribute('aria-busy','true');
    }
    const timer = setTimeout(() => requestController.abort(),12000);
    const endpoint = dashboard ? '/api/research/dashboard-liquidity' :
      '/api/pregame/research?'+new URLSearchParams({data_type:dataType||'all'});
    const body = dashboard ? {market_id:followIdentity.market_id,pull_id:followIdentity.pull_id,offer_id:followIdentity.id,
      revision:followIdentity.revision,amount:requestedAmount, ...(followAnchor ? {follow_anchor: followAnchor} : {})} :
      {kind,snapshot:frozen,amount:requestedAmount};
    const requestSignal = signal ? AbortSignal.any([signal,requestController.signal]) : requestController.signal;
    try {
      const requestStarted = performance.now();
      const response = await fetch(endpoint,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:requestSignal});
      const data = await response.json();
      if (token !== revision || requestSignal.aborted || (follow && input.value !== requestedAmount)) return;
      if (!response.ok) {
        if (followAnchor && data.reason === 'dashboard_follow_anchor_expired') {
          followAnchor = undefined;
          followIdentity = lastVerifiedOffer || frozen;
          pending = true;
          return;
        }
        throw Error(data.error||'Amount calculation unavailable.');
      }
      if (dashboard) {
        const current = data.result;
        const at = data.read_at || current.liquidity?.as_of;
        const readAt = Date.parse(at);
        if (follow) {
          followAnchor = data.follow_anchor || followAnchor;
          if (readAt <= unavailableRevisions.get(current.preview_offer?.revision) || readAt < latestResultAt) return;
          if (Number.isFinite(readAt)) latestResultAt = readAt;
          if (amountQuoteKey(current.preview_offer || {})) lastVerifiedOffer = current.preview_offer;
        }
        const checked = dashboardResult(current, Date.parse(at)).model.liquidity;
        if (explicit) reportEvaluation(requestedAmount, evaluationDisposition(checked), at);
        const {as_of: ignoredPrevious, ...previousDepth} = result.liquidity || {};
        const {as_of: ignoredCurrent, ...currentDepth} = current.liquidity || {};
        const changed = !follow || current.preview_offer?.revision !== result.preview_offer?.revision ||
          JSON.stringify(currentDepth) !== JSON.stringify(previousDepth);
        result = {...current, liquidity_evidence: current.liquidity_evidence || result.liquidity_evidence,
          liquidity_evidence_is_saved: !current.liquidity_evidence && Boolean(result.liquidity_evidence)};
        if (checked?.modeled_stake_usd != null) lastModeled = current.liquidity;
        section.dataset.evaluatedAmount = requestedAmount;
        clock?.observe(data.read_at, requestStarted);
        refreshDashboard({force: changed});
      } else {
        draw(data.result);
        status.textContent = 'Modeled for up to '+money(requestedAmount)+' total cash. '+
          (data.result.liquidity?'See liquidity and fees at this size.':'Size remains unverified.')+' No records saved.';
      }
    } catch (error) {
      if (token === revision && !signal?.aborted) {
        const message = error.name === 'AbortError' ? 'Amount request timed out. Choose Evaluate amount to retry.' : error.message;
        if (dashboard) {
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
          status.textContent = follow ? '' : dashboardFeedback(model.liquidity, section.dataset.evaluatedAmount);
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
    if (!form.reportValidity() || signal?.aborted) return;
    clearTimeout(typingTimer);
    pending = false;
    evaluate(true);
  };
  form.append(label,presets,apply);
  if (follow) section.append(heading,form,status,output);
  else if (overview) section.append(overview,heading,intro,form,status,output);
  else section.append(output,heading,intro,form,status);
  if (dashboard) section.append(latest);
  if (dashboard) {
    refreshDashboard({force: true});
    if (follow) checkCurrent();
  }
  else draw(frozen);
  return section;
}
