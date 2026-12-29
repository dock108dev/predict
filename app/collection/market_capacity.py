"""Admission forecasts for Markets-driven experiments, never spending authority."""

from collections import Counter, defaultdict
from math import ceil

from .pmus_dispatch import BOOK_INTERVAL


def group_blocker(originals, seconds, capacity=None):
    """Check ideal pairing and the current venue estimates before enrolling.

    A PMUS listing can cover two distinct slugs in the same typed event.
    A shared listing always follows both books. Other delays and dynamic
    provider limits are checked again by the readers at dispatch.
    """
    if seconds <= 0:
        return 'deadline_expired'
    listings = defaultdict(Counter)
    starts = Counter()
    for original in originals:
        book = original['book']
        if book['venue'] == 'polymarket_us':
            terms = book['contract']
            key = book['event_id'], terms['league'], terms['family'], terms['starts_at']
            listings[key][book['route']] += 1
        else:
            starts[book['venue']] += 2
    for slugs in listings.values():
        books = sum(slugs.values())
        # A repeated slug cannot pair with itself.
        starts['polymarket_us'] += books + max((books + 1) // 2, max(slugs.values()))
    for venue, count in starts.items():
        forecast = (capacity or {}).get(venue, {})
        if forecast.get('blocked'):
            return forecast['blocked']
        if forecast.get('requests', count) < count:
            return 'provider_budget'
        delay = forecast.get('delay', 0)
        if delay >= seconds:
            return 'local_cooldown'
        service = forecast.get('service', 0)
        interval = max(service, BOOK_INTERVAL if venue == 'polymarket_us' else 0)
        if delay + (count - 1) * interval + service >= seconds:
            return 'verification_capacity'
    return None


def ordinary_forecast(window, now, horizon):
    """Reserve the observed ordinary pace through the current hour-end.

    Include the opening request in the observed rate. Exclude study
    traffic from the projection so checks never look like an
    increase in Markets demand. Outstanding bytes remain charged separately.
    The existing slot reserve is still a floor, including on a cold start.
    """
    remaining = window['until'] - now
    elapsed = horizon - remaining
    ordinary = window['requests'] - window.get('study_requests', 0)
    if elapsed <= 0 or ordinary < 2:
        return 0, 0
    requests = ceil(ordinary * remaining / elapsed)
    size = window['bytes'] - window.get('study_bytes', 0)
    return requests, ceil(requests * size / ordinary)


def weak_turn_available(rate, protected, at, window_seconds):
    """Pace weak-only checks until the oldest charged request rolls off.

    Allow an initial result-window burst. A stronger group may consume the
    remaining unprotected rate slots immediately. A ledger read cannot
    authorize dispatch. The real reservation always rechecks actual limits.
    """
    seconds = 60
    elapsed = max(0, min(seconds, seconds - (rate['next_at'] - at).total_seconds()))
    free = max(0, rate['limit'] - protected)
    allowance = min(free, ceil(free * (elapsed + window_seconds) / seconds))
    return rate['used'] < allowance
