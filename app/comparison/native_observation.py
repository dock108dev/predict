"""Native book identity and ordering, independent of calculation and receipt clocks."""

from email.utils import parsedate_to_datetime

from app.storage.store import exact_time, hashed, stamp


IDENTITY = (
    "venue",
    "event_id",
    "market_id",
    "outcome_id",
    "opposite_outcome_id",
    "native_side",
)
MATERIAL = (
    *IDENTITY,
    "contract",
    "levels",
    "selected_best_bid_probability",
    "complete",
    "sequence",
    "source_at",
    "reason",
    "market_revision",
    "payout_usd",
    "currency",
    "quantity_increment",
    "quantity_minimum",
    "price_bands",
    "legal_prices",
    "fee",
)
WITHDRAWALS = frozenset(
    ("native_market_withdrawn", "native_market_halted", "native_identity_changed")
)
STREAM_GAP = "native_book_gap"
PMUS_STREAM = "polymarket_us_market_stream"
SYNCHRONIZED_STREAM = "synchronized_native_book"
REST_LANES = {"kalshi": "kalshi_rest", "polymarket_us": "polymarket_us_rest"}
PMUS_STREAM_LANE = "polymarket_us_stream"
STREAM_BOOK_SOURCES = frozenset((
    ("polymarket_us", PMUS_STREAM), ("polymarket_us", SYNCHRONIZED_STREAM),
    ("kalshi", SYNCHRONIZED_STREAM),
))


def stream_witness(receipt):
    proofs = receipt.get("receipts") or ()
    if proofs and (receipt.get("venue"), proofs[0].get("source")) in STREAM_BOOK_SOURCES:
        return proofs[0]
    return None


def quote_lane(book):
    """Identify the feed from the exact receipt, independent of its confirmation clock."""
    venue = book["venue"]
    proofs = book.get("receipts") or ()
    if proofs and proofs[0].get("source") == PMUS_STREAM:
        return PMUS_STREAM_LANE
    if venue in REST_LANES and any(proof.get("status") == 200 for proof in proofs):
        return REST_LANES[venue]
    return None


def confirmed_after_lane_interruption(lane):
    interrupted = lane.get("interrupted_through")
    confirmed = lane.get("last_committed_confirmation_at")
    return not interrupted or bool(confirmed and stamp(confirmed) > stamp(interrupted))


def identity(receipt):
    own = tuple(receipt.get(key) for key in IDENTITY)
    if receipt.get("venue") == "prophetx":
        # A strike ID must continue to identify the same provider outcome,
        # side and line across reads and restarts.
        contract = receipt.get("contract") or {}
        return (
            *own,
            str(receipt.get("native_outcome_id")),
            contract.get("selected_side"),
            contract.get("signed_line"),
        )
    return own


def discovery_only(book):
    """An exchange binding can schedule a read but has no book to order yet."""
    return (book.get("venue") in REST_LANES and bool(book.get("market_id")) and not book.get("reason")
            and not book.get("receipts") and not book.get("received_at")
            and not book.get("source_at") and not book.get("valid_until")
            and not book.get("levels") and not book.get("complete"))


def revision(receipt):
    """Local retries and valuation times are not native market revisions."""
    return hashed({key: receipt[key] for key in MATERIAL if key in receipt})


def material_revision(receipt):
    """Price, size, terms and lifecycle changes drive Dashboard ordering."""
    value = {key: receipt[key] for key in MATERIAL if key in receipt
             and key not in ('source_at', 'sequence', 'market_revision', 'fee', 'levels', 'reason')}
    value['levels'] = [{key: level[key] for key in ('price', 'quantity', 'orders') if key in level}
                       for level in (receipt.get('levels') or ())]
    value['reason'] = None if receipt.get('reason') == STREAM_GAP else receipt.get('reason')
    value['fee'] = terms_revision(receipt)
    value['lifecycle_valid_until'] = receipt.get('lifecycle_valid_until')
    return hashed(value)


def terms_revision(receipt):
    fee = receipt.get('fee') or {}
    return fee.get('book_terms_revision') or {
        key: value for key, value in fee.items() if key != 'observed_at'
    }


def clock(receipt):
    """Use the source clock, otherwise the oldest HTTP cache-origin witness."""
    if receipt.get("source_at"):
        return exact_time(receipt["source_at"])
    clocks = []
    for proof in receipt.get("receipts", ()):
        headers = proof.get("headers") or proof
        date = headers.get("date")
        received = proof.get("received_at")
        if date and received:
            age = int(headers.get("age", "0"))
            if age < 0:
                raise ValueError("native_book_cache_age_invalid")
            origin = exact_time(parsedate_to_datetime(date).isoformat())
            arrival = exact_time(received)
            if origin > arrival:
                raise ValueError("native_book_source_clock_invalid")
            clocks.append(min(origin, arrival - age))
    return min(clocks) if clocks else None


def dashboard_http_clock(receipt):
    """Use the exact Novig depth member's witness apart from its catalog cap."""
    proofs = [proof for proof in receipt.get("receipts", ()) if proof.get("status") == 200]
    if receipt.get("venue") == "novig" and receipt.get("sequence") is not None:
        from app.collection.novig_experiment_depth import MARKETS_PATH

        path = f"{MARKETS_PATH}/{receipt['market_id']}/book"
        proofs = [proof for proof in proofs if proof.get("path") == path
                  and proof.get("sequence") == receipt["sequence"]]
    return clock(dict(receipt, source_at=None, receipts=proofs))


def direct_confirmation(receipt):
    """Validate the proof carried by an immutable, exact synchronized book."""
    proof = receipt.get("book_confirmation")
    if proof is None:
        return None
    from app.collection.current_confirmation import validate

    try:
        native = {field: receipt[field] for field in ("venue", "event_id", "market_id")}
        validate(proof, native)
        if exact_time(proof["received_at"]) > exact_time(receipt["received_at"]):
            raise ValueError("Confirmation arrived after its stored book")
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError("native_book_confirmation_invalid") from exc
    return proof


def _new_http_confirmation(previous, incoming, *, dashboard=False):
    if (
        incoming.get("reason")
        or incoming.get("source_at") and not dashboard
        or not any(proof.get("status") == 200 for proof in incoming.get("receipts", ()))
    ):
        return False
    before, after = dashboard_http_clock(previous), dashboard_http_clock(incoming)
    if previous.get("source_at"):
        before = max(value for value in (before, exact_time(previous["source_at"])) if value is not None)
    received = stamp(incoming["received_at"])
    fields = ("scheduled_start", "lifecycle_valid_until") if dashboard else (
        "valid_until", "depth_valid_until", "identity_valid_until", "phase_valid_until",
        "fee_valid_until", "terms_valid_until", "scheduled_start",
    )
    deadlines = (incoming.get(name) for name in fields)
    return (
        after is not None
        # HTTP Date and Age use whole seconds. Local receipt fractions must
        # never make the same cache origin look newer.
        and (before is None or int(after) > int(before))
        and received > stamp(previous["received_at"])
        and all(received < stamp(deadline) for deadline in deadlines if deadline)
    )


def adopt(previous, incoming, *, confirm_http=False, confirm_direct=False, dashboard=False):
    """Return an admitted image or keep the preceding observation.

    The publisher calls this under its transaction lock. Consequently the same
    rule applies to overlapping readers and to a new process after a restart.
    Failed reads never become book observations. Authoritative lifecycle changes
    must carry an exact identity and an ordered native witness.
    """
    incoming_proof = previous_proof = None
    if confirm_direct:
        try:
            incoming_proof = direct_confirmation(incoming)
            previous_proof = direct_confirmation(previous) if previous else None
        except ValueError:
            return previous
    if not previous:
        return incoming if incoming.get("reason") != STREAM_GAP else previous
    if identity(previous) != identity(incoming):
        if (dashboard and (not incoming.get('reason') or incoming['reason'] in WITHDRAWALS)
                and all(previous.get(key) == incoming.get(key) for key in IDENTITY
                        if key != 'opposite_outcome_id')):
            before, after = clock(previous), clock(incoming)
            if after is not None and (before is None or after > before):
                return dict(previous, reason='native_identity_changed', levels=[], complete=False,
                    sequence=incoming.get('sequence'), source_at=incoming.get('source_at'),
                    received_at=incoming['received_at'], valid_until=incoming['valid_until'],
                    receipts=incoming.get('receipts', []), identity_receipts=incoming.get('identity_receipts', []))
        return previous
    if incoming.get("reason") == STREAM_GAP:
        witness = stream_witness(incoming)
        if (witness and witness == stream_witness(previous) and not previous.get("reason")
                and stamp(incoming["continuity_lost_at"]) >= stamp(previous["received_at"])):
            return incoming
        return previous
    if incoming.get("reason") and incoming["reason"] not in WITHDRAWALS:
        return previous
    if dashboard and discovery_only(incoming):
        return previous
    if dashboard and discovery_only(previous):
        # Also handle a raw binding already waiting when the first book
        # arrives. It has no receipt clock or expiry to compare against.
        return incoming
    if (dashboard and incoming.get("catalog_only") and not previous.get("catalog_only", False)
            and not previous.get("reason")):
        # A newer exact catalog image replaces the old ask and size together.
        current, replacement = previous.get('levels'), incoming.get('levels')
        if (incoming.get('venue') != 'novig' or not current or not replacement
                or not _new_http_confirmation(previous, incoming, dashboard=True)):
            return previous
    if previous.get("reason") == STREAM_GAP:
        before, after = clock(previous), clock(incoming)
        valid_order = (before is not None and after is not None
                       and (after > before or after == before and incoming.get("reason") in WITHDRAWALS))
        if dashboard:
            if previous_proof:
                before = max(value for value in (before, exact_time(previous_proof['confirmed_at'])) if value is not None)
            if incoming_proof:
                after = max(value for value in (after, exact_time(incoming_proof['confirmed_at'])) if value is not None)
            return incoming if _restores_continuity(previous, incoming, before, after) else previous
        return (incoming if valid_order
                and stamp(incoming["received_at"]) >= stamp(previous["continuity_lost_at"])
                else previous)
    if previous.get("reason") and previous["reason"] not in WITHDRAWALS:
        return incoming
    def order(item):
        return (dashboard_http_clock(item) if confirm_direct and not item.get("source_at")
                and not item.get("reason") else clock(item))

    before, after = order(previous), order(incoming)
    if previous_proof:
        before = max(before if before is not None else 0, exact_time(previous_proof["confirmed_at"]))
    if incoming_proof:
        after = max(after if after is not None else 0, exact_time(incoming_proof["confirmed_at"]))
    if (dashboard and not previous.get('reason') and not incoming.get('reason')
            and before == after and previous.get('levels') == incoming.get('levels')
            and previous.get('contract') == incoming.get('contract')
            and terms_revision(previous) != terms_revision(incoming)
            and _identity_checked_at(incoming) > _identity_checked_at(previous)):
        # An independent terms check can update the unchanged exact book. It
        # leaves the original book clocks and all execution levels in place.
        return dict(previous, fee=incoming['fee'], identity_receipts=incoming['identity_receipts'],
                    lifecycle_valid_until=incoming.get('lifecycle_valid_until'))
    if dashboard and before is not None and before == after and not previous.get('reason'):
        old_stream, new_stream = stream_witness(previous), stream_witness(incoming)
        if (old_stream and new_stream and old_stream['source'] == new_stream['source'] == SYNCHRONIZED_STREAM
                and old_stream.get('book_id') != new_stream.get('book_id')
                and stamp(incoming['received_at']) > stamp(previous['received_at'])):
            # PostgreSQL already admitted this exact ordered stream image. A
            # delta may advance the SID sequence within the same source tick.
            return incoming
    if revision(previous) == revision(incoming):
        # A newer capable source can confirm unchanged depth. A repeated
        # cache object, identical stream proof or local rereceipt cannot.
        if (incoming_proof and not incoming.get("reason")
                and (before is None or exact_time(incoming_proof["confirmed_at"]) > before)
                and stamp(incoming["received_at"]) >= stamp(previous["received_at"])):
            return incoming
        if (confirm_http and (dashboard or not previous_proof or after is not None and after > before)
                and _new_http_confirmation(previous, incoming, dashboard=dashboard)):
            return incoming
        if dashboard and (witness := stream_witness(incoming)) and witness['source'] == PMUS_STREAM:
            old_witness = stream_witness(previous)
            if (old_witness and old_witness.get('subscription_id') != witness.get('subscription_id')
                    and witness.get('requested_at') is not None
                    and stamp(witness['requested_at']) >= stamp(previous['received_at'])
                    and stamp(incoming['received_at']) > stamp(previous['received_at'])):
                return incoming
        return previous
    old_sequence, new_sequence = previous.get("sequence"), incoming.get("sequence")
    if (
        old_sequence is not None
        and new_sequence is not None
        and new_sequence < old_sequence
    ):
        return previous
    if incoming.get("reason") in WITHDRAWALS:
        # Exact lifecycle witnesses can revoke the same publication clock; a
        # dated older lifecycle response can never revoke a newer book.
        return (
            incoming
            if after is not None and (before is None or after >= before)
            else previous
        )
    if before is not None and (after is None or after < before):
        return previous
    if old_sequence is not None and old_sequence == new_sequence:
        return previous
    if before is not None and after == before:
        if old_sequence is None or new_sequence is None or old_sequence == new_sequence:
            return previous
    if stamp(incoming.get("received_at", incoming["valid_until"])) < stamp(
        previous.get("received_at", previous["valid_until"])
    ):
        return previous
    return incoming


def _restores_continuity(previous, incoming, before, after):
    lost = stamp(previous['continuity_lost_at'])
    if stamp(incoming['received_at']) <= lost or before is None or after is None or after < before:
        return False
    witness = stream_witness(incoming)
    if witness:
        if witness == stream_witness(previous):
            return False
        if incoming['venue'] == 'polymarket_us' and witness['source'] == PMUS_STREAM:
            return (witness.get('requested_at') is not None
                    and stamp(witness['requested_at']) >= lost
                    and (after > before or incoming.get('levels') == previous.get('levels')
                         or incoming.get('reason') in WITHDRAWALS))
        # The upstream synchronized book writer already fences deltas from an
        # invalidated market. Its exact image receipt must follow the loss.
        return after > before or incoming.get('levels') == previous.get('levels')
    origin = dashboard_http_clock(incoming)
    if origin is None and incoming.get('reason') in WITHDRAWALS:
        origin = after
    return origin is not None and origin > exact_time(lost.isoformat()) and after >= before


def _identity_checked_at(book):
    return max((exact_time(at) for receipt in book.get('identity_receipts', ())
                if (at := receipt.get('received_at') or receipt.get('observed_at'))), default=0)
