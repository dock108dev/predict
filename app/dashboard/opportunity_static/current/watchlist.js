import {dateTime} from './workspace-format.js';
import {link, node} from './workspace-ui.js';

const key = 'predict-watchlist-v1';
const changed = 'predict:watchlist-change';
const identity = entry => JSON.stringify([entry.kind, entry.identity]);
const params = values => new URLSearchParams(Object.entries(values).filter(([, value]) => value));

function entries() {
  try {
    const saved = JSON.parse(localStorage.getItem(key));
    return Array.isArray(saved) ? saved.filter(entry => entry && ['game', 'market'].includes(entry.kind)) : [];
  } catch {
    return [];
  }
}

function update(entry, remove) {
  const saved = entries().filter(item => identity(item) !== identity(entry));
  if (!remove) saved.unshift(entry);
  try {
    localStorage.setItem(key, JSON.stringify(saved));
    window.dispatchEvent(new Event(changed));
    return true;
  } catch {
    return false;
  }
}

export function watchButton(entry) {
  const label = entry.kind === 'market' ? 'market' : 'game';
  const button = node('button');
  const state = node('span');
  state.setAttribute('role', 'status');
  button.type = 'button';
  button.className = 'watchlist-toggle';
  function sync() {
    const saved = entries().some(item => identity(item) === identity(entry));
    button.dataset.saved = String(saved);
    button.textContent = saved ? `Remove ${label} from Watchlist` : `Save ${label}`;
  }
  sync();
  button.onclick = () => {
    const remove = button.dataset.saved === 'true';
    if (update(entry, remove)) {
      sync();
      state.textContent = remove ? 'Removed from Watchlist' : 'Saved to Watchlist';
    } else state.textContent = 'Watchlist storage is unavailable in this browser.';
  };
  const control = node('span', undefined, 'watchlist-control');
  state.className = 'watchlist-change';
  control.append(button, state);
  return control;
}

function savedMarket(entry) {
  const {market, pull, offer, revision, sport, family} = entry.observation || {};
  return '/games?' + params({market, pull, offer, revision, sport, family});
}

function savedGame(entry) {
  const {gameId, historyId, sport, startsAt, source} = entry;
  if (source) return '/games?' + params({evidence: 'populations', event_id: historyId, provider: source, sport});
  return Date.parse(startsAt) > Date.now() && gameId
    ? '/games?' + params({upcoming_game: gameId, upcoming_start: startsAt, sport})
    : '/games?' + params({view: 'history', event_id: historyId || gameId, sport});
}

const view = document.getElementById('watchlist-items');
if (view) {
  const message = document.getElementById('watchlist-status');
  function render() {
    const saved = entries();
    const content = [];
    for (const [kind, heading, destination] of [['market', 'Markets', '/'], ['game', 'Games', '/games']]) {
      const section = node('section', undefined, 'watchlist-section');
      const label = node('h2', heading);
      label.id = 'saved-' + kind;
      label.tabIndex = -1;
      section.setAttribute('aria-labelledby', label.id);
      section.append(label);
      const list = node('ul', undefined, 'watchlist-list');
      for (const entry of saved.filter(item => item.kind === kind)) {
        const item = node('li');
        const market = kind === 'market';
        const details = node('div');
        details.append(link(entry.title || heading, market ? savedMarket(entry) : savedGame(entry)),
          node('small', [entry.subtitle, entry.sport, dateTime(market ? entry.observedAt : entry.startsAt)].filter(Boolean).join(' · ')));
        const remove = node('button', 'Remove');
        remove.type = 'button';
        remove.setAttribute('aria-label', 'Remove ' + entry.title);
        remove.onclick = () => {
          if (update(entry, true)) {
            message.textContent = 'Removed ' + entry.title;
            document.getElementById(label.id)?.focus();
          } else message.textContent = 'Watchlist storage is unavailable in this browser.';
        };
        item.append(details, remove);
        list.append(item);
      }
      if (list.childElementCount) section.append(list);
      else section.append(link('Browse ' + heading.toLowerCase(), destination));
      content.push(section);
    }
    view.replaceChildren(...content);
  }
  render();
  window.addEventListener(changed, render);
  window.addEventListener('storage', event => { if (event.key === key) render(); });
}
