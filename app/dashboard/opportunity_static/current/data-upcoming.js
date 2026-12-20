import {dateTime, number, odds, percent, selection, venue} from './workspace-format.js';
import {byId, link, makeRowClickable, node, readJSON} from './workspace-ui.js';
import {afterFeeOdds, calculationReason, quoteExecutionReason, novigDepth} from './dashboard-price-evidence.js';
import {nativeHistoryPanel} from './data-market.js';
import {nativePriceMath, priceMath} from './price-math.js';
import {compareReadTimes} from './dashboard-committed.js';
import {deliveryHeaders, inViewport, markDelivery, noteDeliveryResponse, quoteClock} from './dashboard-delivery.js';
import {adjustViewport, visibleDashboardRow} from './dashboard-position.js';
import {isTradingVenue} from './workspace-scope.js';
import {quoteFreshnessChanges, quoteWasInterrupted, watchQuoteLanes} from './workspace-quote-lanes.js';

const gamesClock = quoteClock();
const families = {moneyline: 'Moneyline', spread: 'Spread', total: 'Total'};
const fields = ['search', 'sport', 'hours', 'date', 'family', 'odds_min', 'odds_max'];
const sideNames = {home: 'Home', away: 'Away', over: 'Over', under: 'Under'};
const gamesPath = location.pathname === '/games' ? '/games' : '/data';
const form = document.getElementById('data-upcoming-filters');
const status = document.getElementById('data-upcoming-status');
const results = document.getElementById('data-upcoming-results');
const refresh = document.getElementById('data-upcoming-refresh');
const clear = document.getElementById('data-upcoming-clear');
const reloadLabel = refresh.textContent;
const priceDialog = byId('data-price-dialog');
const priceTitle = byId('data-price-title');
const priceContent = byId('data-price-content');
let priceRead, priceControl;
let upcoming, returnToGame;
byId('data-price-close').onclick = () => priceDialog.close();
priceDialog.addEventListener('close', () => {
  if (priceDialog.open) return;
  priceRead?.abort();
  [...results.querySelectorAll('[data-upcoming-control]')]
    .find(control => control.dataset.upcomingControl === priceControl)?.focus({preventScroll:true});
});

export function isUpcomingData(query) {
  return !['view','game','game_key','bet','market','pull','offer','id','bet_id','quote_key','line',
    'session','contract','result_id','game_capture','dataset','event_id','source_event','provider',
    'original_bookmaker_id','sort','calculation_status','include_alternates','max_age_minutes'].some(key => query.has(key))
    && query.get('reference_scope') !== 'all';
}

export function upcomingGameHref(query) {
  const filters = query.has('game_filters') ? new URLSearchParams(query.get('game_filters')) : query;
  const next = gameFilters(filters);
  next.set('upcoming_game', query.get('upcoming_game'));
  if (query.get('upcoming_start')) next.set('upcoming_start', query.get('upcoming_start'));
  return gamesPath + '?' + next;
}

function gameFilters(query) {
  return new URLSearchParams([...fields, 'offset'].filter(key => query.has(key)).map(key => [key, query.get(key)]));
}

function gameLink(game, query, navigate) {
  const next = new URLSearchParams(query);
  next.set('upcoming_game', game.id);
  next.set('upcoming_start', game.starts_at);
  const link = node('a', game.title, 'data-game-link');
  const action = node('span', 'View game ›', 'data-game-action');
  action.setAttribute('aria-hidden', 'true');
  link.append(action);
  link.dataset.upcomingControl = 'game:' + game.id + '@' + game.starts_at;
  link.href = gamesPath + '?' + next;
  link.addEventListener('click', event => {
    if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    returnToGame = {id:game.id, start:game.starts_at};
    navigate(next);
  });
  return link;
}

function offerLabel(offer, family) {
  return selection({...offer, family, outcome: offer.label || sideNames[offer.side] || offer.side});
}

async function openMath(offer, family) {
  priceRead?.abort();
  const controller = new AbortController();
  priceRead = controller;
  priceControl = 'offer:' + offer.offer_id;
  const exact = new URLSearchParams({market_id:offer.market_id,pull_id:offer.pull_id,
    offer_id:offer.offer_id,revision:offer.revision});
  const endpoint = '/api/research/market-export?' + exact;
  priceTitle.textContent = `${offerLabel(offer, family)} · ${venue(offer.book)}`;
  const loading = node('p', 'Loading saved calculation…');
  loading.setAttribute('role', 'status');
  priceContent.replaceChildren(loading);
  if (!priceDialog.open) priceDialog.showModal();
  try {
    const {native_offer:saved} = await readJSON(endpoint,
      {signal:AbortSignal.any([controller.signal,AbortSignal.timeout(8000)])});
    const row = saved?.row;
    if (row?.id !== offer.offer_id || row.revision !== offer.revision ||
        row.market_id !== offer.market_id || row.pull_id !== offer.pull_id) throw Error();
    if (controller.signal.aborted) return;
    const source = node('details', undefined, 'price-math-source');
    source.append(node('summary', 'Source records'),link('Export this exact observation', endpoint, 'research-button'));
    const depth = offer.book === 'novig' && novigDepth(offer.observed_quantity, offer.posted_probability);
    priceContent.replaceChildren(...(depth ? [node('p', 'Saved depth · ' + depth)] : []),
      nativePriceMath(saved,offer), nativeHistoryPanel(exact,offer.book), source);
  } catch {
    if (controller.signal.aborted) return;
    const unavailable = node('p', 'The exact saved calculation could not be read. These are the figures from the selected row.');
    unavailable.setAttribute('role', 'status');
    priceContent.replaceChildren(unavailable,priceMath({posted:offer.american,
      postedProbability:offer.posted_probability,book:offer.book,fair:offer.fair_odds,ev:offer.ev}));
  }
}

function mathButton(offer, family, compact = false) {
  const button = node('button', compact ? undefined : 'View math', compact ? 'data-math-tile' : 'research-button');
  button.type = 'button';
  button.setAttribute('aria-haspopup', 'dialog');
  button.setAttribute('aria-label', `View math for ${offerLabel(offer, family)} · ${venue(offer.book)}`);
  button.dataset.upcomingControl = 'offer:' + offer.offer_id;
  button.onclick = () => openMath(offer, family);
  if (compact) button.append(lineSummary(offer, family, true));
  return button;
}

function quoteState(offer) {
  const now = gamesClock.now();
  const authority = offer.quote_authority;
  const production = authority?.environment === 'production';
  const referenceChecked = offer.reference ? offer.checked_at : offer.reference_checked_at;
  const referenceLastKnown = offer.reference_status === 'last_known' ||
    production && Date.parse(authority.reference_valid_until) <= now ||
    referenceChecked && quoteWasInterrupted('sportsgameodds', referenceChecked);
  const priceLastKnown = offer.last_observed || quoteWasInterrupted(offer.quote_lane, offer.confirmed_at) ||
    production && !(Date.parse(authority.book_valid_until) > now) || offer.reference && referenceLastKnown;
  return {priceLastKnown, referenceLastKnown, executionIssue:quoteExecutionReason(authority, now)};
}

function lineSummary(offer, family, compact = false) {
  const item = node('span', undefined, 'data-main-line');
  if (offer.revision) item.dataset.offerRevision = offer.revision;
  const posted = offer.book === 'novig' && offer.posted_probability != null
    ? odds(offer.posted_probability, 'probability', offer.american, offer.book)
    : odds(offer.american, 'american_odds', null, offer.book);
  item.append(node('strong', offerLabel(offer, family)), node('span', posted, 'data-main-odds'));
  const source = offer.reference ? (isTradingVenue(offer.book) ? 'SportsGameOdds quote' : 'Sportsbook reference') : null;
  const {priceLastKnown, referenceLastKnown, executionIssue} = quoteState(offer);
  const ev = number(offer.ev);
  if (offer.book === 'novig' && !offer.reference) {
    const depth = novigDepth(offer.observed_quantity, offer.posted_probability);
    const purchase = number(offer.observed_purchase_usd);
    const amount = purchase === null ? null : (offer.last_observed ? 'Observed size ' : '') +
      purchase.toLocaleString('en-US', {style:'currency',currency:'USD'});
    item.append(node('small', depth || amount ?
      [priceLastKnown && 'Saved depth', depth, amount].filter(Boolean).join(' · ') : 'Depth unavailable', 'data-book-depth'));
    if (depth) item.lastChild.dataset.depthRevision = offer.revision;
  }
  if (compact) {
    const saved = priceLastKnown || referenceLastKnown;
    const meta = node('small', [venue(offer.book), source, priceLastKnown && 'Saved price'].filter(Boolean).join(' · '));
    if (ev !== null) meta.append(' · ', node('span', (saved || executionIssue ? 'Recorded EV ' : 'EV ') + percent(ev * 100),
      !saved && !executionIssue && ev > 0 ? 'data-positive-ev' : ''));
    else if (!offer.reference) meta.append(' · EV unavailable');
    item.append(meta);
    if (offer.fair_odds) item.append(node('small', [
      (referenceLastKnown ? 'Saved fair' : 'Fair') + ' ' + odds(offer.fair_odds),
      offer.reference_book && venue(offer.reference_book),
    ].filter(Boolean).join(' · ')));
    return item;
  }
  const meta = node('small', [venue(offer.book), source,
    priceLastKnown && (offer.book === 'novig' ? 'Saved price' : 'Last known price'),
    referenceLastKnown && 'Last known sportsbook reference',
    offer.fair_odds && (referenceLastKnown ? 'Saved fair ' : 'Fair ') + odds(offer.fair_odds),
    offer.reference_book && venue(offer.reference_book)].filter(Boolean).join(' · '));
  if (ev !== null) {
    if (priceLastKnown || referenceLastKnown || executionIssue) meta.append(' · Recorded EV ' + percent(ev * 100));
    else meta.append(' · ', node('span', percent(ev * 100) + ' EV', ev > 0 ? 'data-positive-ev' : ''));
  }
  else if (offer.last_observed) {
    const recorded = number(offer.recorded_ev);
    if (recorded !== null) meta.append(' · Recorded EV ' + percent(recorded));
  }
  else if (!offer.reference) meta.append(' · EV unavailable');
  item.append(meta);
  return item;
}

function grid(games, query, navigate) {
  const root = node('div', undefined, 'data-game-grid');
  const headings = node('div', undefined, 'data-game-row data-game-headings');
  headings.setAttribute('aria-hidden', 'true');
  for (const title of ['Game / start', ...Object.values(families)]) headings.append(node('span', title));
  root.append(headings);
  for (const game of games) {
    const row = node('article', undefined, 'data-game-row');
    row.dataset.upcomingId = game.id;
    row.dataset.upcomingStart = game.starts_at;
    row.dataset.upcomingAnchor = game.id;
    const matchup = node('div');
    const heading = node('h3');
    const open = gameLink(game, query, navigate);
    heading.append(open);
    makeRowClickable(row, open);
    matchup.append(heading, node('small', game.sport + ' · ' + dateTime(game.starts_at)));
    row.append(matchup);
    for (const [family, label] of Object.entries(families)) {
      const market = game.markets[family];
      const cell = node('section');
      cell.append(node('h4', label, 'data-game-family'));
      if (market?.main.length) {
        for (const offer of market.main) {
          cell.append(offer.offer_id && offer.pull_id ? mathButton(offer, family, true) : lineSummary(offer, family, true));
        }
      } else {
        cell.append(node('span', '—', 'research-muted'));
        cell.lastChild.setAttribute('aria-label', 'No current ' + label.toLowerCase() + ' lines match');
      }
      row.append(cell);
    }
    root.append(row);
  }
  return root;
}

function offerList(offers, family, {showMainEvidence = false} = {}) {
  const list = node('ul', undefined, 'data-game-offers');
  for (const offer of offers) {
    const line = node('li');
    line.append(lineSummary(offer, family));
    const effective = afterFeeOdds(offer.fee_quote);
    const {priceLastKnown, executionIssue} = quoteState(offer);
    if (effective && !priceLastKnown)
      line.append(node('small', `${effective} after fees · $${offer.fee_quote.intended_stake_usd} stake`));
    if (offer.price_at || offer.checked_at) {
      line.append(node('small', `Observed ${dateTime(offer.price_at || offer.checked_at)}`));
      if (offer.confirmed_at && Date.parse(offer.confirmed_at) !== Date.parse(offer.price_at))
        line.append(node('small', `Confirmed ${dateTime(offer.confirmed_at)}`));
    }
    if (showMainEvidence) {
      const books = offer.main_line?.main_books;
      const source = books?.length ? books.map(venue).join(', ') :
        offer.main_line?.source === 'sportsgameodds' ? 'SportsGameOdds' : venue(offer.book);
      line.append(node('small', 'Main line at ' + source));
    }
    const issue = executionIssue ||
      (!offer.reference && offer.ev == null && !offer.last_observed && calculationReason(offer.basis?.reason));
    if (issue) line.append(node('small', issue));
    if (offer.attempt_id) {
      line.append(link('Source receipt', '/admin?' + new URLSearchParams({
        section:'data-flow', receipt:'sgo:' + offer.attempt_id,
      }), 'research-button'));
    }
    if (offer.offer_id && offer.pull_id) {
      const open = mathButton(offer, family);
      line.append(open);
      makeRowClickable(line, open);
    }
    list.append(line);
  }
  return list;
}

function disclosure(key, label, content, disclosureState, defaultOpen = false) {
  const details = node('details');
  details.dataset.upcomingDisclosure = key;
  const summary = node('summary', label);
  summary.dataset.upcomingControl = 'disclosure:' + key;
  details.open = disclosureState.get(key) ?? defaultOpen;
  details.append(summary, content);
  return details;
}

export function gameResearch(eventId, kickoff) {
  const panel = node('details', undefined, 'data-game-research');
  const content = node('div');
  panel.append(node('summary', 'Experiment participation'), content);
  let requested = false;
  panel.addEventListener('toggle', async () => {
    if (!panel.open || requested) return;
    requested = true;
    content.textContent = 'Reading game decisions…';
    content.setAttribute('role', 'status');
    try {
      const value = await readJSON('/api/research/game-research?' + new URLSearchParams({event_id: eventId, kickoff}),
        {signal: AbortSignal.timeout(5000)});
      if (!Array.isArray(value.decisions)) throw Error();
      const states = {trade: 'Paper trade recorded', pass: 'Recorded pass', verified_pass: 'Verified pass',
        unevaluated: 'Evaluation incomplete', excluded: 'Excluded',
        source_failure: 'Source unavailable', evidence_failure: 'Evidence unavailable', deadline_miss: 'Decision window missed'};
      const list = node('ul');
      for (const decision of value.decisions) {
        const item = node('li');
        const experiment = '/experiments?' + new URLSearchParams({campaign: decision.campaign_id});
        const disposition = ['trade', 'pass'].includes(decision.state) ? decision.evaluation || decision.state : decision.state;
        item.append(link(decision.campaign || 'Experiment', experiment),
          node('span', ' · ' + (states[disposition] || 'Decision unavailable')));
        for (const ticket of decision.tickets || []) {
          if (!ticket.id) continue;
          item.append(link(`${offerLabel(ticket, ticket.family)} · ${venue(ticket.venue)} · ${odds(ticket.posted_odds)}`,
            experiment + '&' + new URLSearchParams({view: 'ledger', trade: ticket.id})));
        }
        list.append(item);
      }
      content.removeAttribute('role');
      if (list.childElementCount) content.replaceChildren(list, ...(value.bounded ? [node('p', 'Earlier decisions omitted.')] : []));
      else content.textContent = 'No experiment decision recorded for this occurrence.';
    } catch {
      requested = false;
      content.textContent = 'Could not read game decisions. Reopen to retry.';
    }
  });
  return panel;
}

function renderGame(game, query, navigate, disclosureState, focusHeading, research, ambiguous) {
  const header = node('header', undefined, 'data-game-detail-heading');
  const back = node('button', 'Back to games');
  back.type = 'button';
  back.dataset.upcomingControl = 'back';
  back.onclick = () => {
    const next = new URLSearchParams(query);
    next.delete('upcoming_game');
    next.delete('upcoming_start');
    returnToGame = {id:game?.id || query.get('upcoming_game'), start:game?.starts_at || query.get('upcoming_start')};
    navigate(next);
  };
  const heading = node('h2', game?.title || 'Game unavailable');
  heading.tabIndex = -1;
  heading.dataset.upcomingControl = 'heading';
  header.append(heading, back);
  results.append(header);
  if (focusHeading) heading.focus({preventScroll:true});
  if (!game) {
    results.append(node('p', ambiguous
      ? 'This link matches more than one start. Choose the game and start from the Games list.'
      : 'This game may have started or its schedule may have changed. Retained experiment tickets and saved quote links keep their original evidence.'));
    return;
  }
  results.append(node('p', game.sport + ' · ' + dateTime(game.starts_at), 'research-muted'));
  const history = node('a', 'Saved prices for this game', 'research-button');
  const primary = game.members?.find(member => member.id === game.id);
  const saved = new URLSearchParams({view:gamesPath === '/games' ? 'history' : 'captures',
    event_id:game.source_event_id || game.history_event_id || primary?.event_id || game.id,
    game_start:game.source_start || game.starts_at,
    upcoming_game:query.get('upcoming_game'), game_filters:gameFilters(query).toString()});
  if (primary && !game.source_event_id) saved.set('provider', primary.provider);
  if (query.get('upcoming_start')) saved.set('upcoming_start', query.get('upcoming_start'));
  history.href = gamesPath + '?' + saved;
  history.onclick = event => {
    if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigate(saved);
  };
  history.dataset.upcomingControl = 'history';
  const actions = node('div', undefined, 'data-browser-links');
  actions.append(history);
  results.append(actions);
  if (research) results.append(research);
  if (game.members?.length) {
    const list = node('ul');
    const reasons = {occurrence_identity_conflict:'Team or event evidence conflicts',
      occurrence_unmatched:'Cross-source match unverified', ambiguous_occurrence:'More than one possible game'};
    for (const member of game.members) {
      const reason = reasons[member.membership];
      list.append(node('li', `${member.provider === 'sportsgameodds' ? 'SportsGameOdds' : venue(member.provider)} · ${member.title || member.event_id} · ${dateTime(member.start)} · ${member.event_id}${reason ? ' · ' + reason : ''}`));
    }
    results.append(disclosure('sources', 'Game sources', list, disclosureState));
  }
  if (Object.values(game.markets).some(market => !Array.isArray(market.references) || !Array.isArray(market.alternates))) {
    results.append(node('p', 'Some market details are unavailable. Showing the prices received.', 'research-muted'));
  }
  for (const [family, market] of Object.entries(game.markets).filter(([family]) => families[family])) {
    const section = node('section', undefined, 'data-game-market');
    section.dataset.upcomingAnchor = family;
    section.append(node('h3', families[family]));
    const references = market.references || [];
    const alternates = (market.alternates || []).filter(offer => offer.role !== 'unknown');
    const unclassified = (market.alternates || []).filter(offer => offer.role === 'unknown');
    if (market.main.length) section.append(offerList(market.main, family));
    else if (!references.length) section.append(node('p', 'No current main lines.', 'research-muted'));
    if (market.other_main?.length) {
      section.append(disclosure(family + ':other-main', 'Other main lines',
        offerList(market.other_main, family, {showMainEvidence:true}), disclosureState));
    }
    if (references.length) {
      const label = references.some(offer => isTradingVenue(offer.book)) ? 'SportsGameOdds main lines' : 'Sportsbook main lines';
      section.append(disclosure(family + ':references', label,
        offerList(references, family), disclosureState, !market.main.length));
    }
    if (market.alternate_references?.length) {
      section.append(disclosure(family + ':alternate-references', 'SportsGameOdds alternate lines',
        offerList(market.alternate_references, family), disclosureState));
    }
    if (unclassified.length) {
      section.append(disclosure(family + ':unclassified', 'Unverified lines (' + unclassified.length + ')',
        offerList(unclassified, family), disclosureState, !market.main.length && !references.length));
    }
    if (alternates.length) {
      const state = quoteState(alternates[0]);
      const best = state.priceLastKnown || state.referenceLastKnown ? null : number(alternates[0].ev);
      const summary = 'Alternates (' + alternates.length + ')' +
        (best === null ? '' : ' · best EV ' + percent(best * 100));
      section.append(disclosure(family + ':alternates', summary,
        offerList(alternates, family), disclosureState));
    }
    if (market.last_observed?.length) {
      section.append(disclosure(family + ':last-observed', 'Last observed venue offers',
        offerList(market.last_observed, family), disclosureState, !market.main.length));
    }
    results.append(section);
  }
}

function showLoading(game) {
  const skeleton = node('div', undefined, 'data-game-grid landing-skeleton');
  skeleton.setAttribute('aria-hidden', 'true');
  for (let index = 0; index < 2; index++) {
    const row = node('div', undefined, 'data-game-row');
    for (let col = 0; col < (game ? 1 : 4); col++) row.append(node('span', undefined, 'landing-skeleton-line'));
    skeleton.append(row);
  }
  results.replaceChildren(skeleton);
}

function pageButtons(packet, query, navigate) {
  const nav = node('nav', undefined, 'catalog-pagination');
  nav.setAttribute('aria-label','Game pages');
  for (const [label, offset] of [['Previous games', Math.max(0, packet.offset - packet.page_size)], ['Next games', packet.next_offset]]) {
    const button = node('button', label);
    button.type = 'button';
    button.disabled = offset == null || (label === 'Previous games' && packet.offset === 0);
    button.onclick = () => {
      const next = new URLSearchParams(query);
      next.set('offset', offset);
      navigate(next);
    };
    nav.append(button);
  }
  if (!nav.firstChild.disabled || !nav.lastChild.disabled) results.append(nav);
}

export function cancelUpcoming() {
  if (!upcoming) return;
  suspendUpcoming();
  upcoming = undefined;
}

export function showUpcoming(query, navigate) {
  cancelUpcoming();
  if (query.get('hours') === '24') query.delete('hours');
  const event = query.get('upcoming_game');
  form.hidden = Boolean(event);
  for (const name of fields) form.elements.namedItem(name).value = query.get(name) || '';
  if (['date', 'family', 'odds_min', 'odds_max'].some(name => query.get(name))) {
    form.querySelector('details').open = true;
  }
  const applied = fields.some(name => query.get(name));
  form.oninput = () => {
    clear.hidden = !applied && !fields.some(name => form.elements.namedItem(name).value.trim());
  };
  form.oninput();
  form.onsubmit = action => {
    action.preventDefault();
    const next = new URLSearchParams();
    for (const [name, raw] of new FormData(form)) {
      const value = raw.trim().replace(/^−/, '-');
      if (value) next.set(name, value);
    }
    navigate(next);
  };
  clear.onclick = () => {
    navigate(new URLSearchParams());
    form.elements.namedItem('search').focus({preventScroll: true});
  };
  const request = new URLSearchParams();
  if (event) {
    request.set('event', event);
    if (query.get('upcoming_start')) request.set('start', query.get('upcoming_start'));
  }
  else for (const name of [...fields, 'offset']) if (query.get(name)) request.set(name, query.get(name));
  const state = {query, request, event, navigate};
  upcoming = state;
  watchQuoteLanes(() => Boolean(upcoming));
  refresh.textContent = reloadLabel;
  refresh.onclick = () => {
    if (!state.pending) void readUpcoming(state);
  };
  const reading = readUpcoming(state);
  connectUpdates(state);
  return reading;
}

function closeUpdates(state) {
  state.stream?.close();
  state.stream = undefined;
  clearTimeout(state.batch);
  clearTimeout(state.reconnect);
  clearTimeout(state.kickoff);
  clearTimeout(state.expiry);
  clearTimeout(state.reconcile);
  clearTimeout(state.retryTimer);
  state.batch = state.reconnect = state.retryTimer = undefined;
}

function connectUpdates(state) {
  if (upcoming !== state || document.hidden || state.stream || typeof EventSource === 'undefined') return;
  const scope = new URLSearchParams();
  const sport = state.event ? state.packet?.rows[0]?.sport : state.query.get('sport');
  if (sport) scope.set('sport', sport);
  if (!state.event && state.query.get('family')) scope.set('family', state.query.get('family'));
  const stream = new EventSource('/api/research/dashboard-updates?' + scope);
  state.stream = stream;
  stream.onmessage = () => {
    if (state.stream !== stream || state.batch !== undefined) return;
    state.batch = setTimeout(() => {
      state.batch = undefined;
      refreshOnSignal(state);
    }, 200);
  };
  stream.onerror = () => {
    if (state.stream !== stream || stream.readyState !== EventSource.CLOSED) return;
    stream.close();
    state.stream = undefined;
    state.reconnect = setTimeout(() => connectUpdates(state), 5000);
  };
}

function refreshOnSignal(state) {
  if (upcoming !== state || document.hidden) return;
  if (state.pending) state.queued = true;
  else if (!state.retryTimer) {
    const wait = (state.retryAt || 0) - Date.now();
    if (wait <= 0) void readUpcoming(state);
    else state.retryTimer = setTimeout(() => {
      state.retryTimer = undefined;
      refreshOnSignal(state);
    }, wait);
  }
}

function setStatus(message) {
  if (status.textContent !== message) status.textContent = message;
}

function delayedPriceLabel(packet) {
  const sources = packet.price_sources_delayed || [];
  if (!sources.length) return '';
  const name = sources.length > 1 ? 'Prices' : sources[0] === 'trading' ? 'Trading prices' : 'Sportsbook prices';
  return `${name} delayed.`;
}

function renderUpcoming(state, packet) {
  const {event, query, navigate} = state;
  const delayed = delayedPriceLabel(packet);
  const key = JSON.stringify([packet.rows, packet.total, packet.offset, packet.next_offset, packet.total_is_partial, delayed]);
  if (state.rendered === key) return state.message;
  const active = document.activeElement?.dataset.upcomingControl;
  const anchor = [...results.querySelectorAll('[data-upcoming-anchor]')].find(visibleDashboardRow);
  const top = anchor?.getBoundingClientRect().top;
  const y = window.scrollY;
  const disclosureState = new Map([...results.querySelectorAll('[data-upcoming-disclosure]')]
    .map(details => [details.dataset.upcomingDisclosure, details.open]));
  results.replaceChildren();
  let message = '';
  if (event) {
    const game = packet.rows[0];
    const researchId = game?.source_event_id ?? (game && !game.id.includes(':') ? game.id : null);
    const researchStart = game?.source_start || game?.starts_at;
    const researchKey = researchId && JSON.stringify([researchId, researchStart]);
    if (state.researchKey !== researchKey) {
      state.researchKey = researchKey;
      state.researchPanel = researchKey ? gameResearch(researchId, researchStart) : undefined;
    }
    if (state.researchPanel) {
      state.researchPanel.querySelector('summary').dataset.upcomingControl = 'research';
    }
    renderGame(game, query, navigate, disclosureState, !state.packet, state.researchPanel, packet.ambiguous_game);
  }
  else if (packet.rows.length) {
    const view = grid(packet.rows, query, navigate);
    const family = query.get('family');
    if (family) view.dataset.family = family;
    results.append(view);
    message = packet.total + (packet.total === 1 ? ' game' : ' games') +
      (packet.total_is_partial ? ' from available prices' : '');
    pageButtons(packet, query, navigate);
    if (returnToGame) {
      const row = [...view.querySelectorAll('[data-upcoming-id]')].find(item =>
        item.dataset.upcomingId === returnToGame.id && (!returnToGame.start ||
        Date.parse(item.dataset.upcomingStart) === Date.parse(returnToGame.start)));
      row?.querySelector('a')?.focus();
      returnToGame = null;
    }
  } else {
    message = delayed ? '' : packet.total ? 'No games on this page.' : fields.some(name => query.get(name))
      ? 'No upcoming games match these filters.'
      : 'No upcoming games in the next 24 hours.';
    if (packet.offset) pageButtons(packet, query, navigate);
  }
  if (state.packet) {
    const sameAnchor = anchor && [...results.querySelectorAll('[data-upcoming-anchor]')]
      .find(item => item.dataset.upcomingAnchor === anchor.dataset.upcomingAnchor);
    if (active) [...results.querySelectorAll('[data-upcoming-control]')]
      .find(item => item.dataset.upcomingControl === active)?.focus({preventScroll:true});
    adjustViewport(top, sameAnchor, y);
  }
  state.rendered = key;
  return [delayed, message].filter(Boolean).join(' ');
}

function updateDeadlines(state) {
  clearTimeout(state.expiry);
  if (!state.packet || document.hidden) return;
  const now = gamesClock.now();
  let next = Infinity;
  for (const game of state.packet.rows) for (const market of Object.values(game.markets)) {
    for (const lines of Object.values(market)) if (Array.isArray(lines)) for (const offer of lines) {
      const auth = offer.quote_authority;
      if (auth?.environment !== 'production') continue;
      for (const at of [Date.parse(auth.book_valid_until), Date.parse(auth.reference_valid_until)]) {
        if (at > now) next = Math.min(next, at);
      }
    }
  }
  if (!Number.isFinite(next)) return;
  state.expiry = setTimeout(() => {
    if (state !== upcoming || document.hidden) return;
    if (gamesClock.now() >= next) {
      state.rendered = undefined;
      renderUpcoming(state, state.packet);
    }
    updateDeadlines(state);
  }, Math.ceil(next - now));
}

async function readUpcoming(state) {
  clearTimeout(state.retryTimer);
  clearTimeout(state.reconcile);
  state.retryTimer = undefined;
  const controller = new AbortController();
  state.pending = controller;
  state.queued = false;
  results.setAttribute('aria-busy','true');
  if (!state.packet && !state.retryAt) {
    setStatus(state.event ? 'Loading prices for this game…' : 'Loading main lines…');
    showLoading(state.event);
  }
  try {
    const started = performance.now();
    const response = await fetch('/api/research/data-upcoming?' + state.request, {
      headers: deliveryHeaders(),
      cache: 'no-store', signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]),
    });
    if (response.status === 304 && state.packet) {
      noteDeliveryResponse(null, started, response, 'games');
      return;
    }
    const packet = await response.json().catch(() => null);
    noteDeliveryResponse(packet, started, response, 'games');
    if (controller.signal.aborted) return;
    if (!response.ok || !Array.isArray(packet?.rows) || !Number.isFinite(Date.parse(packet.read_at)) || packet.partial)
      throw Error(packet?.message || packet?.error || 'Current prices could not be read.');
    if (state.event && (packet.rows.length > 1 || packet.rows.some(game => {
      const start = state.request.get('start');
      if (!start && game.id === state.event) return false;
      return !game.members?.some(member => member.id === state.event &&
        (!start || Date.parse(member.start) === Date.parse(start)));
    }))) {
      throw Error('The stored response did not match this game.');
    }
    if (packet.rows.some(game => !game || typeof game.id !== 'string' || !game.markets ||
        !Number.isFinite(Date.parse(game.starts_at)) || Object.values(game.markets).some(market => !Array.isArray(market?.main)))) {
      throw Error(state.event ? 'Game details are incomplete.' : 'The game list is incomplete.');
    }
    if (compareReadTimes(packet.read_at, state.packet?.read_at) < 0) {
      markDelivery('games', packet, 'superseded');
      return;
    }
    state.retryAt = packet.price_sources_delayed?.length ? Date.now() + 5000 : 0;
    if (packet.total_is_partial && state.packet && !state.packet.total_is_partial) {
      setStatus(delayedPriceLabel(packet) + ' Showing the last complete set of matches.');
      refresh.textContent = 'Retry prices';
      return;
    }
    // The transaction clock, not response arrival, starts the age of a
    // held packet. A slow read may already have crossed either deadline.
    if (gamesClock.observe(packet.read_at, started)) state.rendered = undefined;
    state.message = renderUpcoming(state, packet);
    state.packet = packet;
    updateDeadlines(state);
    markDelivery('games', packet, 'visible', {
      current: () => state === upcoming && state.packet === packet,
      revisions: () => [...results.querySelectorAll('[data-offer-revision]')].filter(inViewport)
        .map(item => item.dataset.offerRevision),
    });
    clearTimeout(state.kickoff);
    const next = Math.min(...packet.rows.map(game => Date.parse(game.starts_at))
      .filter(kickoff => kickoff > Date.parse(packet.read_at)));
    if (Number.isFinite(next) && !document.hidden) {
      state.kickoff = setTimeout(() => refreshOnSignal(state), Math.max(0, next - gamesClock.now()));
    }
    setStatus(state.message);
    refresh.textContent = reloadLabel;
  } catch (error) {
    if (controller.signal.aborted) return;
    state.retryAt = Date.now() + 5000;
    if (!state.packet) results.replaceChildren();
    const message = error.name === 'TimeoutError' ? 'Current prices took too long to load.' : error.message;
    setStatus(message + (state.packet ? ' Showing the last successful read.' : ''));
    refresh.textContent = 'Try again';
  } finally {
    if (state.pending === controller) {
      state.pending = undefined;
      results.setAttribute('aria-busy','false');
      if (state.queued) refreshOnSignal(state);
      else if (state === upcoming && !document.hidden && state.packet) {
        // Reconcile missed notifications. Never overlap an in-flight read.
        state.reconcile = setTimeout(() => refreshOnSignal(state), 5000);
      }
    }
  }
}

function suspendUpcoming() {
  if (!upcoming) return;
  closeUpdates(upcoming);
  upcoming.pending?.abort();
  upcoming.pending = undefined;
  upcoming.queued = false;
}

function resumeUpcoming() {
  if (!upcoming || document.hidden) return;
  if (upcoming.packet) {
    upcoming.rendered = undefined;
    renderUpcoming(upcoming, upcoming.packet);
    updateDeadlines(upcoming);
  }
  connectUpdates(upcoming);
  refreshOnSignal(upcoming);
}

document.addEventListener('visibilitychange', () => document.hidden ? suspendUpcoming() : resumeUpcoming());
window.addEventListener('pagehide', suspendUpcoming);
window.addEventListener('pageshow', event => { if (event.persisted) resumeUpcoming(); });
quoteFreshnessChanges.addEventListener('change', () => {
  if (upcoming?.packet) {
    upcoming.rendered = undefined;
    renderUpcoming(upcoming, upcoming.packet);
  }
});
