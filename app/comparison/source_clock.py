"""Source book currentness, independent of price changes and local activity."""
from datetime import timedelta
from app.storage.store import stamp


NATIVE_BOOK_MAX_AGE_SECONDS = 30
CURRENT_DESK_MAX_AGE_SECONDS = 15 * 60
ELIGIBILITY_VERSION = 'predict-evidence-eligibility-1'


def eligibility_window(at, *, known_at=None, deadlines=()):
    """Evaluate named, exclusive deadlines against one decision clock.

    Keep the limiting dependency even after expiry. The same deadline can be
    stored in a SQL index without treating that index as a fresh observation.
    """
    at = stamp(at)
    limits = [(stamp(value), name) for name, value in deadlines if value is not None]
    until, dependency = min(limits, default=(None, None), key=lambda limit: limit[0])
    return dict(
        version=ELIGIBILITY_VERSION,
        known=known_at is None or stamp(known_at) <= at,
        expired=until is not None and at >= until,
        current_until=None if until is None else until.isoformat(),
        limiting_dependency=dependency,
    )


def native_dashboard_refresh_lead(venue):
    # Novig's HTTP confirmation clock governs actions only. Its ordinary
    # poll rotation follows scheduled due times without a renewal slot.
    return None if venue == 'novig' else timedelta(seconds=8)


def exchange_expiry(binding, price_until):
    """A fresh exchange price cannot extend a separate terms or game clock."""
    for name in ('scheduled_start', 'terms_valid_until', 'lifecycle_valid_until',
                 'identity_valid_until', 'phase_valid_until', 'fee_valid_until', 'depth_valid_until'):
        if limit := binding.get(name):
            price_until = min(price_until, stamp(limit))
    return price_until


def evidence(quote):
    """An already content-bound ingress proof can date an unchanged book.

    Validate its seal and exact native instrument again on every projection.
    Invalid evidence refuses currentness; it never falls back to a price clock.
    """
    proof=quote.get('book_confirmation')
    if proof is None:return quote.get('times',{}).get('source_at'),'original_source',[]
    try:
        from app.collection.current_confirmation import validate
        source=quote['source']
        validate(proof,dict(venue=quote['venue'],event_id=source['native_event_id'],market_id=source['native_market_id']))
        original=quote.get('times',{}).get('source_at')
        if original is not None and stamp(original)>stamp(proof['confirmed_at']):
            return original,'original_source',[]
        return proof['confirmed_at'],proof['basis'],[]
    except (ValueError,KeyError,TypeError,AttributeError):
        return None,'invalid_confirmation',['book_confirmation_invalid']


def assess(quote, at, *, maximum_age=None, pregame_until=None):
    times=quote.get('times',{});source=times.get('source_at');receipt=times.get('received_at')
    clock,basis,reasons=evidence(quote);reasons=list(reasons)
    window=eligibility_window(at)
    try:
        if receipt is None:reasons.append('source_unknown')
        elif stamp(receipt)>at:reasons.append('source_future')
        if source is not None:
            if receipt is not None and stamp(source)>stamp(receipt):reasons.append('source_future_at_receipt')
            if stamp(source)>at:reasons.append('source_future')
        proof=quote.get('book_confirmation')
        if proof and stamp(proof['received_at'])>at:reasons.append('source_future')
        if clock is None:reasons.append('source_unknown')
        else:
            start=stamp(clock)
            age = quote.get('freshness_policy', {}).get('maximum_age_seconds', CURRENT_DESK_MAX_AGE_SECONDS)
            window = eligibility_window(at, known_at=receipt, deadlines=(
                ('price_age', start + timedelta(seconds=age if maximum_age is None else min(age, maximum_age))),
                ('kickoff', pregame_until),
            ))
            if start>at:reasons.append('source_future')
            elif window['expired']:reasons.append('source_expired')
    except (ValueError,TypeError,KeyError,AttributeError):
        reasons.append('source_unknown');window=eligibility_window(at)
    return dict(clock_at=clock,basis=basis,current_until=window['current_until'],
        limiting_dependency=window['limiting_dependency'],
        reasons=sorted(set(reasons)))
