// Build a page from one committed packet, filter selection and clock sample.
// The controller owns DOM focus, subscriptions, timers and request generations.
import {compareReadTimes, dashboardQuotes, withLiveRanking} from './dashboard-committed.js';
import {gameStart, hasLiveEV, isRankedView, marketDeadline, productionAuthority,
  quoteAgeClock, visibleQuote} from './dashboard-eligibility.js';
import {number} from './workspace-format.js';
import {rational} from './comparison-board.js';

// A Novig overlay has its own read clock and appends its version to
// the wide version. Only the wide publication clock orders these hints.
export function newerWidePage(hints, packet, amount, defaultAmount) {
  const hint = hints?.[amount === defaultAmount ? 'default' : 'custom'];
  if (!hint?.version || hint.cents !== Math.round(Number(amount) * 100)) return false;
  if (!packet || packet.novig_only) return true;
  return packet.snapshot_version?.split('-')[0] !== hint.version &&
    compareReadTimes(hint.built_at, packet.snapshot_built_at) > 0;
}

function verificationRank(row, now, lanes) {
  return hasLiveEV(row, now, lanes) ? 0 : row.last_seen ? 2 : 1;
}

function evRank(row) {
  return -(number(row.calculation.net_ev_ratio) ?? (number(row.calculation.net_ev_percent)
    ?? number(row.display.net_ev?.replace('%', '')) ?? -Infinity) / 100);
}

function compareEV(a, b) {
  // Compare committed fractions before rounding either operand to Number.
  // Preserve the published order for legacy rows with rounded percentages.
  if (a.calculation.net_ev_ratio == null || b.calculation.net_ev_ratio == null) return evRank(a) - evRank(b);
  let difference;
  try {
    const [left, scaleLeft] = rational(String(a.calculation.net_ev_ratio));
    const [right, scaleRight] = rational(String(b.calculation.net_ev_ratio));
    difference = right * scaleLeft - left * scaleRight;
  } catch {
    return evRank(a) - evRank(b);
  }
  if (difference) return difference > 0n ? 1 : -1;
  return Date.parse(a.kickoff) - Date.parse(b.kickoff) || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0);
}

export function compareOffers(a, b, now, lanes) {
  return verificationRank(a, now, lanes) - verificationRank(b, now, lanes) ||
    Number(Boolean(a.last_seen)) - Number(Boolean(b.last_seen)) ||
    (a.last_seen ? Date.parse(b.last_seen.stopped_at) - Date.parse(a.last_seen.stopped_at) : compareEV(a, b));
}

export function selectPage(packet, {view, sort, offset, limit, now, lanes}) {
  const liveEV = row => hasLiveEV(row, now, lanes);
  const compareRankedOffers = (a, b) => compareOffers(a, b, now, lanes);
  const rankLocally = !packet.worktable && isRankedView(view) && !sort;
  const currentRanking = rankLocally && !offset ? (packet.ranked_offers || [])
    .filter(liveEV)
    .map(row => !view ? {...row, upcoming: true} : row) : [];
  const publishedRows = packet.worktable ? packet.rows : withLiveRanking(packet.rows, currentRanking);
  // The worktable already orders offers. Keep that order within each
  // eligibility group instead of rechecking eligibility in a sort comparator.
  const page = [], unranked = [];
  for (const group of publishedRows) {
    const quotes = [group, ...(group.other_quotes || [])].map(row => visibleQuote(row, now, view)).filter(Boolean);
    if (!quotes.length) continue;
    if (quotes.length > 1 && (rankLocally || !view && !liveEV(quotes[0]) && quotes.slice(1).some(liveEV))) {
      quotes.sort(compareRankedOffers);
    }
    const [first, ...other_quotes] = quotes;
    const target = packet.worktable && !view && !liveEV(first) ? unranked : page;
    target.push({...first, other_quotes});
  }
  if (rankLocally) page.sort(compareRankedOffers);
  if (currentRanking.length) page.splice(limit);
  return unranked.length ? page.concat(unranked) : page;
}

const freshnessNoticeMs = 5 * 60_000;

export function pastFreshnessNotice(at, now) {
  return now - Date.parse(at) > freshnessNoticeMs;
}

export function boardPublishedAt(packet) {
  return packet?.snapshot_built_at || packet?.read_at;
}

export function eligibilityDeadline(packet, view) {
  if (view === 'all' || !packet.worktable) return Infinity;
  if (packet.next_eligibility_at !== undefined) return Date.parse(packet.next_eligibility_at) || Infinity;
  // Older prepared pages only describe their own rows.
  return Math.min(...packet.rows.map(gameStart).filter(Number.isFinite));
}

export function nextDisplayChange(packet, selected, eligibility, now) {
  const quotes = dashboardQuotes(packet);
  if (selected) quotes.push(selected);
  // Quote content changes on publication. A visible freshness or market
  // lifecycle boundary can also require a redraw without a new receipt.
  const notices = [boardPublishedAt(packet), ...quotes.map(quoteAgeClock)]
    .map(at => Date.parse(at) + freshnessNoticeMs + 1);
  const quoteDeadlines = quotes.map(productionAuthority).filter(Boolean)
    .flatMap(authority => [Date.parse(authority.book_valid_until), Date.parse(authority.reference_valid_until)]);
  const lifecycle = [eligibility, ...quotes.map(marketDeadline), ...notices, ...quoteDeadlines,
    ...(packet.scheduled_games || []).map(game => Date.parse(game.kickoff)),
    Date.parse(packet.snapshot_expires_at)];
  const deadline = Math.min(...lifecycle.filter(at => at > now));
  return {deadline, quoteExpires: quoteDeadlines.includes(deadline)};
}
