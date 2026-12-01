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


def stream_witness(receipt):
    proofs = receipt.get("receipts") or ()
    if receipt.get("venue") == "polymarket_us" and proofs and proofs[0].get("source") == PMUS_STREAM:
        return proofs[0]
    return None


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


def revision(receipt):
    """Local retries and valuation times are not native market revisions."""
    return hashed({key: receipt[key] for key in MATERIAL if key in receipt})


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


def _new_http_confirmation(previous, incoming):
    if (
        incoming.get("reason")
        or incoming.get("source_at")
        or not any(proof.get("status") == 200 for proof in incoming.get("receipts", ()))
    ):
        return False
    before, after = dashboard_http_clock(previous), dashboard_http_clock(incoming)
    if previous.get("source_at"):
        before = max(value for value in (before, exact_time(previous["source_at"])) if value is not None)
    received = stamp(incoming["received_at"])
    deadlines = (incoming.get(name) for name in ("valid_until", "depth_valid_until", "identity_valid_until",
                 "phase_valid_until", "fee_valid_until", "terms_valid_until", "scheduled_start"))
    return (
        after is not None
        # HTTP Date and Age use whole seconds. Local receipt fractions must
        # never make the same cache origin look newer.
        and (before is None or int(after) > int(before))
        and received > stamp(previous["received_at"])
        and all(received < stamp(deadline) for deadline in deadlines if deadline)
    )


def adopt(previous, incoming, *, confirm_http=False, confirm_direct=False):
    """Return an admitted image or preserve the prior image with its original expiry.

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
        return previous
    if incoming.get("reason") == STREAM_GAP:
        witness = stream_witness(incoming)
        if (witness and witness == stream_witness(previous) and not previous.get("reason")
                and stamp(incoming["continuity_lost_at"]) >= stamp(previous["received_at"])):
            return incoming
        return previous
    if incoming.get("reason") and incoming["reason"] not in WITHDRAWALS:
        return previous
    if previous.get("reason") == STREAM_GAP:
        before, after = clock(previous), clock(incoming)
        valid_order = (before is not None and after is not None
                       and (after > before or after == before and incoming.get("reason") in WITHDRAWALS))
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
    if revision(previous) == revision(incoming):
        # A newer capable source can confirm unchanged depth. A repeated
        # cache object, identical stream proof or local rereceipt cannot.
        if (incoming_proof and not incoming.get("reason")
                and (before is None or exact_time(incoming_proof["confirmed_at"]) > before)
                and stamp(incoming["received_at"]) >= stamp(previous["received_at"])):
            return incoming
        if (confirm_http and (not previous_proof or after is not None and after > before)
                and _new_http_confirmation(previous, incoming)):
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
