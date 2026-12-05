import {dateTime, number, odds, percent, selection, venue} from './workspace-format.js';
import {node} from './workspace-ui.js';

const families = {moneyline: 'Moneyline', spread: 'Spread', total: 'Total'};
const fields = ['search', 'sport', 'hours', 'date', 'family', 'odds_min', 'odds_max'];
const sideNames = {home: 'Home', away: 'Away', over: 'Over', under: 'Under'};
const form = document.getElementById('data-upcoming-filters');
const status = document.getElementById('data-upcoming-status');
const results = document.getElementById('data-upcoming-results');
let pending, returnToGame;

export function isUpcomingData(query) {
  return !['view','game','game_key','bet','market','pull','offer','id','bet_id','quote_key','line',
    'session','contract','result_id','game_capture','dataset','event_id','source_event','provider',
    'original_bookmaker_id','sort','calculation_status','include_alternates','max_age_minutes'].some(key => query.has(key))
    && query.get('reference_scope') !== 'all';
}

function gameLink(game, query, navigate) {
  const next = new URLSearchParams(query);
  next.set('upcoming_game', game.id);
  const link = node('a', game.title, 'data-game-link');
  link.href = '/data?' + next;
  link.addEventListener('click', event => {
    if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    returnToGame = game.id;
    navigate(next);
  });
  return link;
}

function offerLabel(offer, family) {
  return selection({...offer, family, outcome: offer.label || sideNames[offer.side] || offer.side});
}

function evidenceLink(offer, text) {
  const link = node('a', text);
  const exact = new URLSearchParams({view:'captures', market:offer.market_id, pull:offer.pull_id});
  if (offer.offer_id) {
    exact.set('offer', offer.offer_id);
    exact.set('revision', offer.revision);
  }
  link.href = '/data?' + exact;
  return link;
}

function lineSummary(offer, family) {
  const item = node('div', undefined, 'data-main-line');
  item.append(node('strong', offerLabel(offer, family)), node('span', odds(offer.american), 'data-main-odds'));
  const meta = node('small', venue(offer.book));
  const ev = number(offer.ev);
  if (ev !== null) meta.append(' · ', node('span', percent(ev * 100) + ' EV', ev > 0 ? 'data-positive-ev' : ''));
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
    const matchup = node('div');
    const heading = node('h3');
    heading.append(gameLink(game, query, navigate));
    matchup.append(heading, node('small', game.sport + ' · ' + dateTime(game.starts_at)));
    row.append(matchup);
    for (const [family, label] of Object.entries(families)) {
      const market = game.markets[family];
      const cell = node('section');
      cell.append(node('h4', label, 'data-game-family'));
      if (market?.main.length) {
        for (const offer of market.main) cell.append(lineSummary(offer, family));
      } else {
        cell.append(node('span', '—', 'research-muted'));
        cell.lastChild.setAttribute('aria-label', 'No saved ' + label.toLowerCase() + ' lines match');
      }
      row.append(cell);
    }
    root.append(row);
  }
  return root;
}

function offerList(offers, family) {
  const list = node('ul', undefined, 'data-game-offers');
  for (const offer of offers) {
    const line = node('li');
    line.append(lineSummary(offer, family));
    if (offer.reference && (offer.price_at || offer.checked_at)) {
      line.append(node('small', dateTime(offer.price_at || offer.checked_at)));
    }
    if (offer.offer_id) line.append(evidenceLink(offer, 'Exact capture'));
    list.append(line);
  }
  return list;
}

function disclosure(label, content) {
  const details = node('details');
  details.append(node('summary', label), content);
  return details;
}

function renderGame(game, query, navigate) {
  const header = node('header', undefined, 'data-game-detail-heading');
  const back = node('button', 'Back to games');
  back.type = 'button';
  back.onclick = () => {
    const next = new URLSearchParams(query);
    next.delete('upcoming_game');
    returnToGame = query.get('upcoming_game');
    navigate(next);
  };
  const heading = node('h2', game?.title || 'Game unavailable');
  heading.tabIndex = -1;
  header.append(heading, back);
  results.append(header);
  heading.focus({preventScroll:true});
  if (!game) {
    results.append(node('p', 'This game may have started or its schedule may have changed. Search Market history for saved captures.'));
    return;
  }
  results.append(node('p', game.sport + ' · ' + dateTime(game.starts_at), 'research-muted'));
  const history = node('a', 'Game history');
  history.href = '/data?' + new URLSearchParams({view:'captures', event_id:game.id});
  results.append(history);
  for (const [family, market] of Object.entries(game.markets)) {
    const section = node('section', undefined, 'data-game-market');
    section.append(node('h3', families[family]));
    if (market.main.length) section.append(offerList(market.main, family));
    else if (!market.references.length) section.append(node('p', 'No saved main lines.', 'research-muted'));
    if (market.references.length) {
      const sportsbook = disclosure('Sportsbook main lines', offerList(market.references, family));
      sportsbook.open = !market.main.length;
      section.append(sportsbook);
    }
    if (market.alternates.length) {
      const best = number(market.alternates[0].ev);
      const summary = 'Alternates (' + market.alternates.length + ')' +
        (best === null ? '' : ' · best saved EV ' + percent(best * 100));
      section.append(disclosure(summary, offerList(market.alternates, family)));
    }
    if (market.pull_id) section.append(evidenceLink(market, 'Full capture & history'));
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
  pending?.abort();
}

export async function showUpcoming(query, navigate) {
  cancelUpcoming();
  const controller = new AbortController();
  pending = controller;
  const event = query.get('upcoming_game');
  form.hidden = Boolean(event);
  for (const name of fields) form.elements.namedItem(name).value = query.get(name) || '';
  if (query.get('date') || query.get('family')) form.querySelector('details').open = true;
  form.onsubmit = action => {
    action.preventDefault();
    const next = new URLSearchParams();
    for (const [name, raw] of new FormData(form)) {
      const value = raw.trim().replace(/^−/, '-');
      if (value) next.set(name, value);
    }
    navigate(next);
  };
  document.getElementById('data-upcoming-clear').onclick = () => navigate(new URLSearchParams());
  const request = new URLSearchParams();
  if (event) request.set('event', event);
  else for (const name of [...fields, 'offset']) if (query.get(name)) request.set(name, query.get(name));
  status.textContent = event ? 'Reading saved prices for this game…' : 'Reading saved main lines…';
  results.setAttribute('aria-busy','true');
  showLoading(event);
  try {
    const response = await fetch('/api/research/data-upcoming?' + request, {
      cache: 'no-store', signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]),
    });
    const packet = await response.json().catch(() => null);
    if (controller.signal.aborted) return;
    if (!response.ok || !Array.isArray(packet?.rows)) throw Error(packet?.message || packet?.error || 'Saved lines could not load.');
    results.replaceChildren();
    status.textContent = '';
    if (event) renderGame(packet.rows[0], query, navigate);
    else if (packet.rows.length) {
      const filteredFamily = query.get('family');
      const view = grid(packet.rows, query, navigate);
      if (filteredFamily) view.dataset.family = filteredFamily;
      results.append(view);
      status.textContent = packet.total + (packet.total === 1 ? ' game' : ' games') + ' · Next start first';
      pageButtons(packet, query, navigate);
      if (returnToGame) {
        const row = [...view.querySelectorAll('[data-upcoming-id]')].find(item => item.dataset.upcomingId === returnToGame);
        row?.querySelector('a')?.focus();
        returnToGame = null;
      }
    } else {
      status.textContent = packet.total ? 'No games on this page.' :
        request.size ? 'No upcoming games match. Adjust the filters or clear them.' :
          'No saved main lines for games in the next 24 hours.';
      if (packet.offset) pageButtons(packet, query, navigate);
    }
  } catch (error) {
    if (controller.signal.aborted) return;
    results.replaceChildren();
    status.textContent = error.name === 'TimeoutError' ? 'Saved lines took too long to load.' : error.message;
    const retry = node('button', 'Try again');
    retry.type = 'button';
    retry.onclick = () => showUpcoming(query, navigate);
    results.append(retry);
  } finally {
    if (!controller.signal.aborted) results.setAttribute('aria-busy','false');
  }
}
