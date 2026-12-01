"""Dashboard eligibility over admitted native and exact sportsbook evidence."""

from datetime import datetime, timedelta, timezone

from app.storage.store import hashed, stamp
from .native_observation import IDENTITY, MATERIAL, dashboard_http_clock
from .source_clock import (
    CURRENT_DESK_MAX_AGE_SECONDS,
    NATIVE_BOOK_MAX_AGE_SECONDS,
    eligibility_window,
)

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _http_origin(book):
    origin = dashboard_http_clock(book)
    return None if origin is None else EPOCH + timedelta(microseconds=int(origin * 1_000_000))


def _clock(book):
    original = book.get('source_at')
    if book.get('book_confirmation') is not None:
        from .native_observation import direct_confirmation

        proof = direct_confirmation(book)
        if proof and (not original or stamp(proof['confirmed_at']) >= stamp(original)):
            return proof['confirmed_at'], proof['basis'], None
    origin = _http_origin(book)
    if original:
        return original, 'original_source', origin
    if origin:
        return origin.isoformat(), 'http_origin', origin
    return None, None, None


def native_book(book, *, at, known_at):
    """Describe one exact admitted image and project its book deadline."""
    contract = book.get('contract') or {}
    raw_source = book.get('source_at')
    received = book.get('received_at')
    known_at = stamp(known_at)
    at = stamp(at)
    reason = book.get('reason')
    confirmed_at, basis = None, None
    deadlines = [('kickoff', contract.get('starts_at') or book.get('scheduled_start')),
                 ('market_identity', book.get('identity_valid_until')),
                 ('fee_terms', book.get('fee_valid_until')),
                 ('market_phase', book.get('phase_valid_until')),
                 ('identity_or_terms', book.get('terms_valid_until')),
                 ('stream_continuity', book.get('continuity_lost_at')),
                 ('book_age', book.get('depth_valid_until'))]
    try:
        confirmed_at, basis, origin = _clock(book)
        if received is None or confirmed_at is None:
            reason = reason or 'book_confirmation_unavailable'
        elif not (stamp(confirmed_at) <= stamp(received) <= known_at) or (
                raw_source and stamp(raw_source) > stamp(received)):
            reason = reason or 'book_confirmation_clock_invalid'
        else:
            life = timedelta(seconds=NATIVE_BOOK_MAX_AGE_SECONDS)
            deadlines.append(('book_age', stamp(confirmed_at) + life))
            if origin is not None and raw_source:
                deadlines.append(('http_cache_age', origin + life))
        deadlines.append(('native_receipt_scope', book.get('valid_until')))
        window = eligibility_window(at, known_at=known_at, deadlines=deadlines)
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
        reason = reason or 'book_confirmation_invalid'
        window = eligibility_window(at, known_at=known_at)
        confirmed_at, basis = None, None
    if not window['known']:
        reason = 'evidence_not_yet_known'
    elif window['expired']:
        reason = reason or 'stale_book'
    return dict(
        **window, reason=reason, eligible=reason is None,
        provider_source_at=raw_source, received_at=received,
        confirmed_at=confirmed_at, confirmation_basis=basis, admitted_at=known_at.isoformat(),
        scope=dict(
            **{key: book.get(key) for key in IDENTITY},
            family=contract.get('family'), period=contract.get('period'), phase=contract.get('phase'),
            selection=contract.get('selected_side'), line=contract.get('signed_line'),
        ),
        state_revision=hashed({key: book[key] for key in MATERIAL
                               if key in book and key not in ('source_at', 'sequence')}),
        witness_sha256=hashed([book.get('receipts'), book.get('identity_receipts'),
                               book.get('book_confirmation')]),
    )


def sportsbook_side(price, *, at, kickoff=None):
    """An exact sportsbook side uses its own provider clock, never the pull receipt."""
    source, received = price.get('source_at'), price.get('received_at')
    source = stamp(source) if source else None
    received = stamp(received) if received else None
    at = stamp(at)
    if source is None or received is None or not source <= received <= at:
        return None
    age = timedelta(seconds=CURRENT_DESK_MAX_AGE_SECONDS)
    return eligibility_window(at, known_at=price.get('admitted_at') or received, deadlines=(
        ('reference_age', source + age), ('kickoff', kickoff),
    ))


def sportsbook_reference(prices, *, at, kickoff):
    """Every required contributor must have an exact, current witness."""
    if not prices:
        return None
    windows = [sportsbook_side(price, at=at, kickoff=kickoff) for price in prices]
    if any(not window or not window['known'] for window in windows):
        return None
    return eligibility_window(at, deadlines=(
        (window['limiting_dependency'], window['current_until']) for window in windows
    ))
