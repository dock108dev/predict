"""One post-trigger Polymarket US retail book and its independent listing witness.

The public book names only a slug. The matching event listing supplies the actual
market, side IDs, line, state and grid. Both reads go through the worker's shared
provider and Stop controls. No pooled pre-trigger task or order endpoint is used.
https://docs.polymarket.us/api-reference/markets/get-market-book
https://docs.polymarket.us/api-reference/events/get-events
https://docs.polymarket.us/fees
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from fractions import Fraction as F
from hashlib import sha256
import re
from urllib.parse import urlencode
from uuid import uuid4

from app.adapters import polymarket_us as pmus
from app.comparison.source_clock import NATIVE_BOOK_MAX_AGE_SECONDS
from app.storage.store import exact_time, stamp

from .dashboard_pmus import _open
from .native_experiment_depth import HEADER_FIELDS
from .native_selectors import LEAGUES

_INVALID = (
    ArithmeticError,
    AttributeError,
    IndexError,
    KeyError,
    TypeError,
    ValueError,
)
_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}")
_DECIMAL = re.compile(r"[0-9]+(?:\.[0-9]+)?")


def _proof(response, url, trigger, proofs):
    """Date is whole seconds. A unique URL plus cache evidence disambiguate that second."""
    sent = stamp(response.extensions["requested_at"])
    arrived = stamp(response.extensions["received_at"])
    h = response.headers
    proof = dict(
        requested_at=sent.isoformat(),
        received_at=arrived.isoformat(),
        status=response.status_code,
        path=response.url.path,
        url=url,
        headers={key: h[key] for key in HEADER_FIELDS if key in h},
        sha256=sha256(response.content).hexdigest(),
    )
    proofs.append(proof)
    if response.request.method != "GET" or str(response.url) != url:
        raise ValueError("mismatched_receipt")
    if response.status_code != 200:
        raise ValueError(
            {404: "market_unavailable", 429: "rate_limited"}.get(
                response.status_code, "native_book_unavailable"
            )
        )
    if (
        not trigger <= sent <= arrived
        or h.get("age", "0") != "0"
        or h.get("cf-cache-status", "").upper() not in ("MISS", "DYNAMIC", "BYPASS")
        or re.search("hit|stale|revalidated", h.get("x-cache", ""), re.I)
    ):
        raise ValueError("stale")
    for key in ("date", "last-modified"):
        if key == "last-modified" and key not in h:
            continue
        try:
            origin = stamp(parsedate_to_datetime(h[key]))
        except _INVALID:
            raise ValueError("stale") from None
        if not sent.replace(microsecond=0) <= origin <= arrived:
            raise ValueError("stale")
    return proof


def _decimal(value):
    if not _DECIMAL.fullmatch(str(value)):
        raise ValueError("native_book_invalid")
    return F(str(value))


def _levels(book, receipt):
    # /v1/markets/{slug}/book uses USD prices and decimal *contracts*.
    # Preserve every returned L2 level; ordinary dashboard reads cap the ladder.
    ((_, _, tick),) = receipt["price_bands"]
    tick, increment = F(tick), F(receipt["quantity_increment"])
    if tick <= 0 or 1 % tick or increment not in (F(1, 100), 1):
        raise ValueError("market_terms_changed")
    native = {}
    for key in ("offers", "bids"):
        if not isinstance(book[key], list):
            raise ValueError("native_book_invalid")
        prices = {}
        for row in book[key]:
            px = row["px"]
            price, qty = _decimal(px["value"]), _decimal(row["qty"])
            if (
                px["currency"] != "USD"
                or not 0 < price < 1
                or price % tick
                or price in prices
                or qty <= 0
                or qty % increment
            ):
                raise ValueError("native_book_invalid")
            prices[price] = qty
        native[key] = prices
    if (
        native["offers"]
        and native["bids"]
        and min(native["offers"]) <= max(native["bids"])
    ):
        raise ValueError("native_book_invalid")
    is_long = receipt["native_side"] == "Long"
    side = native["offers" if is_long else "bids"]
    return [
        dict(price=str(p if is_long else 1 - p), quantity=str(side[p]))
        for p in sorted(side, reverse=not is_long)
    ]


def _confirm_listing(events, receipt, kind):
    (event,) = events
    contract = receipt["contract"]
    mid, slug = receipt["market_id"], receipt["route"]
    if pmus.identifier(event["id"]) != receipt["event_id"] or stamp(
        event["startTime"]
    ) != stamp(contract["starts_at"]):
        raise ValueError("mismatched_receipt")
    if event.get("period") != "NS" or not _open(event):
        raise ValueError("native_market_open_unverified")
    matches = [
        market
        for market in event["markets"]
        if pmus.identifier(market["id"]) == mid or market["slug"] == slug
    ]
    if len(matches) != 1:
        raise ValueError("mismatched_receipt")
    (market,) = matches
    long = receipt["native_side"] == "Long"
    sides = pmus.side_ids(market)
    if (
        market["slug"] != slug
        or pmus.identifier(market["id"]) != mid
        or stamp(market["gameStartTime"]) != stamp(contract["starts_at"])
        or market["sportsMarketType"] != kind
        or market.get("isCombo") is True
        or sides
        != {long: receipt["outcome_id"], not long: receipt["opposite_outcome_id"]}
        or any(pmus.identifier(s["marketId"]) != mid for s in market["marketSides"])
    ):
        raise ValueError("mismatched_receipt")
    state = pmus.state(market["status"]).value
    if state in ("closed", "suspended", "preopen"):
        raise ValueError("market_unavailable")
    if not _open(market) or state != "active":
        raise ValueError("native_market_open_unverified")
    selected = contract["selected_side"]
    if contract["family"] == "total":
        if selected != ("over" if long else "under") or any(
            s["description"] != ("Over" if s["long"] else "Under")
            for s in market["marketSides"]
        ):
            raise ValueError("mismatched_receipt")
    else:
        # These ordered team IDs were bound by the full-game winner listing.
        teams = receipt["identity_receipts"][0]["native_team_ids"]
        for side in market["marketSides"]:
            role = (
                selected
                if side["long"] == long
                else ("home" if selected == "away" else "away")
            )
            if (
                str(side["teamId"]) != teams[role]
                or str(side["team"]["id"]) != teams[role]
                or side["team"].get("ordering") not in (None, role)
            ):
                raise ValueError("mismatched_receipt")
    if contract["family"] != "moneyline":
        line = F(market["line"])
        if contract["family"] == "spread" and not long:
            line = -line
        if line != F(contract["signed_line"]):
            raise ValueError("market_terms_changed")
    if (
        not market["description"]
        or market["description"] != contract["settlement"]["native_rules"]
        or market.get("importantUpdate")
        or F(receipt["payout_usd"]) != 1
        or receipt["currency"] != "USD"
        or _decimal(market["orderPriceMinTickSize"]) != F(receipt["price_bands"][0][2])
        or not _decimal(market["minimumTradeQty"])
        == F(receipt["quantity_minimum"])
        == F(receipt["quantity_increment"])
        or _decimal(market["feeCoefficient"]) != F(receipt["fee"]["coefficient"])
    ):
        raise ValueError("market_terms_changed")
    return market


def _failure(exc, proofs):
    reason = str(exc)
    if reason in (
        "market_unavailable",
        "mismatched_receipt",
        "market_terms_changed",
        "native_market_open_unverified",
        "stale",
        "rate_limited",
        "native_book_unavailable",
    ):
        return dict(reason=reason, receipts=proofs)
    return dict(reason="native_book_invalid", receipts=proofs)


@dataclass(frozen=True)
class PendingListing:
    """A checked book is unusable until its own subsequent listing validates."""

    url: str
    receipt: dict
    kind: str
    proof: dict
    expires: datetime
    book: dict
    levels: list


async def read_book(receipt, *, get, trigger_at, request_id=None):
    pending = await prepare_book(receipt, get=get, trigger_at=trigger_at, request_id=request_id)
    if isinstance(pending, PendingListing):
        return corroborate(pending, await get(pending.url))
    return pending


async def prepare_book(receipt, *, get, trigger_at, request_id):
    """Verify the exact frozen side. The worker supplies a fresh, bounded GET per call."""
    try:
        slug = receipt["route"]
        contract = receipt["contract"]
        if (
            receipt["venue"] != "polymarket_us"
            or receipt["native_side"] not in ("Long", "Short")
            or not _SLUG.fullmatch(slug)
            or contract["period"] != "full_game"
            or not receipt["event_id"]
            or contract["phase"] != "pregame"
        ):
            return dict(reason="mismatched_receipt")
        start = stamp(contract["starts_at"])
        if start <= trigger_at:
            return dict(reason="market_unavailable")
        (kind,) = pmus.full_game_types(
            LEAGUES[contract["league"]], (contract["family"],)
        )
    except _INVALID:
        return dict(reason="mismatched_receipt")

    # Plain requests with Cache-Control: no-cache can still return CDN HITs.
    # Supply no user data in the unique query. Verify response provenance too.
    request_id = request_id or uuid4().hex
    url = f"{pmus.GATEWAY}/v1/markets/{slug}/book?observation={request_id}"
    proofs = []
    response = await get(url)
    try:
        proof = _proof(response, url, trigger_at, proofs)
        book = pmus.decode(response.content)["marketData"]
        if book["marketSlug"] != slug:
            raise ValueError("mismatched_receipt")
        source = book["transactTime"]
        proof.update(source_at=source, market_slug=slug, market_status=book["state"])
        received = stamp(proof["received_at"])
        expires = min(
            start, stamp(source) + timedelta(seconds=NATIVE_BOOK_MAX_AGE_SECONDS)
        )
        if receipt.get("lifecycle_valid_until"):
            expires = min(expires, stamp(receipt["lifecycle_valid_until"]))
        if (
            received >= expires
            or exact_time(source) > exact_time(proof["received_at"])
            or receipt.get("source_at")
            and exact_time(source) < exact_time(receipt["source_at"])
        ):
            raise ValueError("stale")
        state = pmus.state(book["state"]).value
        if state in ("closed", "suspended", "preopen"):
            raise ValueError("market_unavailable")
        if state != "active":
            raise ValueError("native_market_open_unverified")
        levels = _levels(book, receipt)
    except _INVALID as exc:
        return _failure(exc, proofs)

    query = urlencode(
        dict(
            id=receipt["event_id"],
            sportsMarketTypes=kind,
            limit=1,
            observation=request_id,
        )
    )
    listing_url = f"{pmus.GATEWAY}/v1/events?{query}"
    return PendingListing(listing_url, receipt, kind, proof, expires, book, levels)


def corroborate(pending, listing):
    """Validate the raw listing anew for this exact book, even on a shared GET."""
    proof, expires, book = pending.proof, pending.expires, pending.book
    receipt, kind = pending.receipt, pending.kind
    proofs = [proof]
    try:
        identity = _proof(listing, pending.url, stamp(proof["received_at"]), proofs)
        if stamp(identity["received_at"]) >= expires:
            raise ValueError("stale")
        market = _confirm_listing(pmus.decode(listing.content)["events"], receipt, kind)
        identity.update(
            market_id=market["id"],
            market_slug=market["slug"],
            market_status=market["status"],
            market_sides={
                str(side["id"]): side["long"] for side in market["marketSides"]
            },
            minimum_trade_qty=str(market["minimumTradeQty"]),
            fee_coefficient=str(market["feeCoefficient"]),
            tick=str(market["orderPriceMinTickSize"]),
        )
    except _INVALID as exc:
        return _failure(exc, proofs)

    # No full-depth guarantee. The calculator can still prove sufficiency or
    # shortage when the last observed ask meets or crosses the price limit.
    native = {key: book[key] for key in ("marketSlug", "state", "transactTime")}
    for key in ("offers", "bids"):
        native[key] = [
            dict(px=str(row["px"]["value"]), qty=str(row["qty"])) for row in book[key]
        ]
    result = dict(
        receipt,
        source_at=book["transactTime"],
        received_at=proof["received_at"],
        valid_until=expires.isoformat(),
        terms_valid_until=expires.isoformat(),
        receipts=proofs,
        market_status=book["state"],
        native_book=native,
        levels=pending.levels,
        complete=False,
        truncated=True,
        reason=None,
    )
    for field in (
        "book_confirmation",
        "sequence",
        "selected_best_bid_probability",
        "continuity_lost_at",
    ):
        result.pop(field, None)
    return result
