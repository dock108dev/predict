"""Deterministic capacity comparison. No collection, database, ledger or orders.

Run with python -m scripts.replay_market_capacity. The paired experiments
isolate admission of priced revisions from hourly exchange-budget pressure.
See docs/markets-capacity.md for the populations and assumptions.
"""

from collections import Counter
from datetime import datetime, timedelta, timezone
import json
from math import ceil

from app.collection.availability_sgo import STUDY_CYCLE_OBJECTS
from app.collection.market_capacity import weak_turn_available
from app.collection.pmus_dispatch import BOOK_INTERVAL
from app.comparison.main_first import COOLDOWN
from app.storage.availability import WINDOW
from app.storage.main_measurements import ATTEMPT_LIMIT
from scripts.replay_kalshi_hour import simulate

GAMES = (1, 4, 10, 20, 27, 30, 50)
POLICIES = ('fixed', 'uncapped', 'adaptive')
WAVES = ((0, .5), (12, 1), (24, 1.5), (36, 2), (48, 6))
START = datetime(2026, 12, 22, 18, tzinfo=timezone.utc)
TICK = 200  # ms between scheduler turns


def _timings(samples):
    if not samples:
        return None
    ordered = sorted(samples)
    return {f'p{p}': ordered[ceil(p * len(ordered) / 100) - 1] for p in (50, 95, 99)} | {
        'worst': max(ordered)
    }


def waves(games, policy, *, service_ms=200):
    """One interval/game, one identical sequence per game across policies.

    This deliberately adverse trace runs entirely within one rate minute.
    Complete checks are simulated economic failures. Only the final wave is
    in purchase range. Never infer success from a single dispatched leg.
    """
    if policy not in POLICIES:
        raise ValueError('unknown policy')
    covered, strong = set(), set()
    groups = Counter()
    reasons = Counter()
    results = Counter()
    waits, dispatch = [], []
    prior = {}
    free = [0, 0]
    last_turn = [-1] * games
    paid = 0
    first = None
    sgo_free = 0
    for second, ev in WAVES:
        arrival = second * 1000
        # Select one open group per exchange. SGO is a shared serial reader.
        pending = set(range(games))
        while pending:
            def order(game):
                return max(arrival, free[game % 2]), last_turn[game], game
            game = min(pending, key=order)
            pending.remove(game)
            lane = game % 2
            ready = max(arrival, free[lane])
            if ready >= arrival + 12_000:
                reasons['superseded_or_closed'] += 1
                continue
            if policy == 'fixed':
                if groups[game] >= ATTEMPT_LIMIT:
                    reasons['attempt_capacity'] += 1
                    continue
                if game in prior and ready - prior[game] < COOLDOWN.total_seconds() * 1000:
                    reasons['comparison_cooldown'] += 1
                    continue
            groups[game] += 1
            last_turn[game] = ready
            waits.append(ready - arrival)
            # PMUS has a minimum half-second gap between all study starts.
            spacing = max(service_ms, round(BOOK_INTERVAL * 1000) if lane else 0)
            book = max(ready, prior.get(('listing', lane), -spacing) + spacing)
            listing = book + spacing
            prior['listing', lane] = listing
            finish = listing + service_ms
            results['exchange_starts'] += 2
            # Model one usage check and one paid event page with spare daily,
            # cycle and checkpoint headroom except for the stated constraints.
            meter = max(sgo_free, ready)
            at = START + timedelta(milliseconds=meter)
            rate = dict(limit=50, used=paid, next_at=first + timedelta(minutes=1) if first else at)
            if paid >= rate['limit'] - 1:
                reasons['sgo_request_headroom'] += 1
            elif policy == 'fixed' and paid >= STUDY_CYCLE_OBJECTS:
                reasons['sgo_verification_cycle_budget'] += 1
            elif policy == 'adaptive' and ev < 3 and not weak_turn_available(rate, 1, at, WINDOW.total_seconds()):
                reasons['sgo_purchase_headroom'] += 1
            else:
                sent = meter + service_ms
                if first is None:
                    first = START + timedelta(milliseconds=sent)
                paid += 1
                sgo_free = sent + service_ms
                finish = max(finish, sgo_free)
                dispatch.append(max(book, sent) - ready)
                covered.add(game)
                if ev >= 3:
                    strong.add(game)
                results['both'] += 1
                if finish <= ready + 1000 * WINDOW.total_seconds() and finish < arrival + 12_000:
                    results['conclusive'] += 1
                else:
                    reasons['late_or_superseded'] += 1
            prior[game] = finish
            free[lane] = (finish // TICK + 1) * TICK
    decisions = games * len(WAVES)
    assert results['conclusive'] + sum(reasons.values()) == decisions
    assert paid == results['both'] <= 49
    return dict(games=games, policy=policy, revisions=decisions, groups=sum(groups.values()),
                verification_coverage=[len(covered), games],
                purchase_range_verification_coverage=[len(strong), games],
                verification_conclusiveness=[results['conclusive'], results['both']],
                discovery_completeness=None, execution_success=None, reasons=reasons,
                exchange_starts=results['exchange_starts'], event_objects=paid,
                queue_ms=_timings(waits), both_dispatch_ms=_timings(dispatch),
                beyond_one_second=sum(d > 1000 for d in dispatch))


def hourly(games, policy):
    """Uniform Markets demand. One distinct check per game each minute.

    A fresh group every minute is a stress input, independent of the five
    revision trace above. No SGO or fills in this isolated exchange replay.
    """
    if policy not in (*POLICIES, 'ordinary'):
        raise ValueError('unknown policy')
    minutes = {'fixed': ATTEMPT_LIMIT, 'ordinary': 0}.get(policy, 60)
    demand = [(i * 60, 'first') for i in range(minutes) for _ in range(games)]
    result = simulate(demand, paper=True, ordinary=9800, size=16384,
                      confirmations=False, markets=policy == 'adaptive')
    return dict(games=games, policy=policy, demand=60 * games,
                refused_before_reader=games * (60-minutes) if minutes else 0,
                displaced=9800-result['ordinary_sent'], **result)


if __name__ == '__main__':
    print(json.dumps(dict(
        synthetic=True,
        waves=[waves(g, p) for g in GAMES for p in POLICIES],
        exchange_hour=[hourly(0, 'ordinary')] + [hourly(g, p) for g in GAMES for p in POLICIES],
    ), indent=2))
