// Re-read the selected paper portfolio without changing the observation cutoff,
// spending a verification attempt, or navigating away from the user's place.
import {compareReadTimes} from './dashboard-committed.js';
import {readJSON} from './workspace-ui.js';

const interval = 60000;

function sameReport(a, b) {
  // Heartbeats advance even when every displayed figure and action is unchanged.
  const fields = data => [
    data.market_opportunities?.cut, data.health, data.through, data.closing, data.paper.portfolio, data.paper.run_filled, data.selected,
    data.verifier_overdue, data.gaps, data.run.pressure, data.current?.id,
    data.runs.map(run => [run.id, run.stopped_at]),
    data.paper.results.overall.attempts, data.paper.results.overall.filled,
  ];
  return JSON.stringify(fields(a)) === JSON.stringify(fields(b));
}

function restoreReadingPosition(root, next) {
  const active = document.activeElement;
  const top = window.scrollY;
  const left = window.scrollX;
  const tools = root.querySelector('.portfolio-tools details');
  const previous = root.querySelector('.portfolio-values');
  const breakdown = root.querySelector('[aria-label="Breakdown"]');
  const replacementGroup = next.querySelector('[aria-label="Breakdown"]');
  if (breakdown && replacementGroup) {
    replacementGroup.value = breakdown.value;
    replacementGroup.onchange();
  }
  const slider = root.querySelector('input[type=range]');
  const focusedTrade = active.closest('.portfolio-trade');
  const focusables = 'button,a,input,summary,select';
  let target;
  for (const trade of root.querySelectorAll('.portfolio-trade[open]')) {
    const replacement = next.querySelector('[data-trade="' + trade.dataset.trade + '"]');
    if (!replacement) continue;
    replacement.open = true;
    replacement.ontoggle();
  }
  if (focusedTrade) {
    const replacement = next.querySelector('[data-trade="' + focusedTrade.dataset.trade + '"]');
    target = replacement?.querySelector(active.matches('button') ? 'button' : 'summary');
  }
  if (previous?.open && next.querySelector('.portfolio-values')) {
    next.querySelector('.portfolio-values').open = true;
  }
  for (const opened of root.querySelectorAll('.closing-details[open]')) {
    const label = opened.querySelector('summary').textContent;
    const match = Array.from(next.querySelectorAll('.closing-details')).find(detail =>
      detail.querySelector('summary').textContent === label);
    if (match) match.open = true;
  }
  const point = next.querySelector('input[type=range]');
  if (slider && point && (slider === active || slider.value !== slider.max)) {
    point.value = slider.value;
    point.dispatchEvent(new Event('input'));
  }
  if (tools) {
    const replacement = next.querySelector('.portfolio-tools details');
    if (replacement) {
      // Keep unsubmitted text, sort order, keyboard selection and event handlers.
      replacement.replaceWith(tools);
      if (tools.contains(active)) target = active;
    }
  }
  if (!target && root.contains(active)) {
    if (!focusedTrade) {
      target = Array.from(next.querySelectorAll(focusables)).find(el =>
        el.tagName === active.tagName && el.textContent === active.textContent &&
        el.getAttribute('aria-label') === active.getAttribute('aria-label'));
    }
    target ||= next.querySelector('[aria-current=page]');
  }
  root.replaceChildren(next);
  target?.focus({preventScroll:true});
  window.scrollTo({top,left,behavior:'instant'});
}

export function watchPaper({root,initial,endpoint,signal,paint,setStatus,when}) {
  let shown = initial;
  let timer, read, paused = document.hidden;
  const options = {signal};
  const saved = () => 'Showing results read ' + when(shown.as_of) + '.';
  const schedule = () => {
    clearTimeout(timer);
    if (!paused && !signal.aborted) timer = setTimeout(refresh, interval);
  };
  function cancel() {
    clearTimeout(timer);
    read?.abort();
    read = undefined;
  }
  function pause() {
    paused = true;
    cancel();
  }
  function offline() {
    cancel();
    setStatus('Offline. ' + saved());
  }
  async function refresh() {
    if (signal.aborted || document.hidden || paused || read) return;
    clearTimeout(timer);
    if (!navigator.onLine) return offline();
    const controller = new AbortController();
    read = controller;
    setStatus('Checking paper results… ' + saved());
    try {
      const data = await readJSON(endpoint, {
        signal:AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]),
      });
      if (controller.signal.aborted || signal.aborted) return;
      if (data.run?.id !== shown.run.id || !data.paper || !Number.isFinite(Date.parse(data.as_of)) ||
          compareReadTimes(data.as_of, shown.as_of) < 0 || Number(data.through) < Number(shown.through)) {
        throw Error('Older or unrelated report');
      }
      if (!sameReport(data, shown)) {
        restoreReadingPosition(root, paint(data));
      } else {
        for (const time of root.querySelectorAll('[data-paper-read]')) time.textContent = when(data.as_of);
      }
      shown = data;
      setStatus();
    } catch {
      if (!controller.signal.aborted && !signal.aborted) setStatus('Paper results delayed. ' + saved());
    } finally {
      if (read === controller) {
        read = undefined;
        schedule();
      }
    }
  }
  function resume() {
    if (!document.hidden) {
      paused = false;
      void refresh();
    }
  }
  signal.addEventListener('abort', cancel, {once:true});
  document.addEventListener('visibilitychange', () => document.hidden ? pause() : resume(), options);
  window.addEventListener('offline', offline, options);
  window.addEventListener('online', resume, options);
  window.addEventListener('pagehide', pause, options);
  window.addEventListener('pageshow', event => { if (event.persisted) resume(); }, options);
  schedule();
}
