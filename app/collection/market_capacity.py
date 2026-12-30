"""Admission forecasts for Markets-driven experiments, never spending authority."""

from collections import defaultdict
from math import ceil

from app.storage.availability import WINDOW

from .pmus_dispatch import BOOK_INTERVAL


def listing_time_left(remaining):
    return remaining >= WINDOW.total_seconds() / 2


def _listing_key(book):
    terms = book['contract']
    return book['event_id'], terms['league'], terms['family'], terms['starts_at']


def _pmus_starts(books, seconds, delay, interval, service):
    """Mirror _claim_listing_peer and _verify_pair in venue claim order."""
    starts = cursor = 0
    while cursor < len(books):
        head = books[cursor]
        cursor += 1
        remaining = seconds - (delay + starts * interval + service)
        starts += 2
        if cursor < len(books):
            peer = books[cursor]
            if head['route'] != peer['route'] and _listing_key(head) == _listing_key(peer):
                # Even when the second book cannot start ahead of the listing,
                # the reader has claimed this peer and serves it separately.
                starts += 1 if listing_time_left(remaining) else 2
                cursor += 1
    return starts


def group_blocker(originals, seconds, capacity=None):
    """Forecast a comparison already ordered by purchase range then revision id.

    The scheduler excludes venues with outstanding claims or execution.
    Other delays and dynamic limits are checked again at dispatch.
    """
    if seconds <= 0:
        return 'deadline_expired'
    queues = defaultdict(list)
    for original in originals:
        book = original['book']
        queues[book['venue']].append(book)
    for venue, books in queues.items():
        forecast = (capacity or {}).get(venue, {})
        if forecast.get('blocked'):
            return forecast['blocked']
        delay = forecast.get('delay', 0)
        service = forecast.get('service', 0)
        interval = max(service, BOOK_INTERVAL if venue == 'polymarket_us' else 0)
        count = (_pmus_starts(books, seconds, delay, interval, service)
                 if venue == 'polymarket_us' else 2 * len(books))
        if forecast.get('requests', count) < count:
            return 'provider_budget'
        if delay >= seconds:
            return 'local_cooldown'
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
