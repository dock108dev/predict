"""Independent public-wire examples. No HTTP network or order client."""

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from fractions import Fraction as F
import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from app.collection.availability_poly import read_book

AT = datetime(2026, 12, 22, 3, 59, 10, 123456, tzinfo=timezone.utc)
START = "2026-12-23T00:00:00Z"
SLUG = "example-sports-contract"
TERMS = "Original settlement including overtime."


def level(value, qty):
    return dict(px=dict(value=value, currency="USD"), qty=qty)


def sample(*, long=True, family="moneyline"):
    oriented = "away" if long else "home"
    if family == "total":
        oriented = "over" if long else "under"
    signed = dict(moneyline=None, spread="+24.5" if long else "-24.5", total="191.5")
    receipt = dict(
        venue="polymarket_us",
        event_id="4",
        market_id="123",
        route=SLUG,
        outcome_id="a" if long else "b",
        opposite_outcome_id="b" if long else "a",
        native_side="Long" if long else "Short",
        currency="USD",
        payout_usd="1",
        price_bands=[["0.01", "0.99", "0.005"]],
        quantity_increment="0.01",
        quantity_minimum="0.01",
        fee=dict(
            model="polymarket_us_standard_taker_bound",
            coefficient="0.11",
            api_coefficient="0.0695",
        ),
        contract=dict(
            league="NBA",
            family=family,
            starts_at=START,
            selected_side=oriented,
            signed_line=signed[family],
            phase="pregame",
            period="full_game",
            settlement=dict(native_rules=TERMS),
        ),
        identity_receipts=[dict(native_team_ids=dict(away="34", home="36"))],
        source_at="2026-12-22T03:59:07.565256925Z",
        sequence=123,
        book_confirmation=dict(prior=True),
        levels=[dict(price=".4", quantity="765")],
        receipts=[dict(prior=True)],
    )
    book = dict(
        marketSlug=SLUG,
        state="MARKET_STATE_OPEN",
        transactTime=receipt["source_at"],
        offers=[level("0.5250", "12.2500"), level("0.5400", "7.5100")],
        bids=[level("0.5100", "461.4000"), level("0.4950", "19.0300")],
    )
    sides = [
        dict(id="a", marketId=123, long=True, description="Over"),
        dict(id="b", marketId=123, long=False, description="Under"),
    ]
    if family != "total":
        sides[0].update(teamId=34, team=dict(id=34, ordering="away"))
        sides[1].update(teamId=36, team=dict(id=36, ordering="home"))
    opened = dict(active=True, closed=False, archived=False)
    market = dict(
        id="123",
        slug=SLUG,
        gameStartTime=START,
        marketSides=sides,
        sportsMarketType="basketball_team_full_game_"
        + ("winner" if family == "moneyline" else family),
        status="MARKET_STATUS_OPEN",
        description=TERMS,
        line=signed[family] if family != "spread" else 24.5,
        minimumTradeQty=0.01,
        orderPriceMinTickSize=0.005,
        feeCoefficient=0.11,
        **opened,
    )
    event = dict(id="4", startTime=START, period="NS", markets=[market], **opened)
    return receipt, book, event


def run(
    receipt,
    book,
    event,
    *,
    calls=None,
    headers=None,
    status=200,
    delay=0,
    wrong_url=False,
):
    calls = [] if calls is None else calls

    async def get(url):
        path = urlsplit(url)
        assert path.scheme == "https" and path.netloc == "gateway.polymarket.us"
        query = parse_qs(path.query)
        assert query.pop("observation")[0]
        is_book = path.path.endswith("/book")
        if is_book:
            assert path.path == f"/v1/markets/{SLUG}/book" and not query
            payload = dict(marketData=book)
        else:
            assert (
                path.path == "/v1/events"
                and query["id"] == ["4"]
                and query["limit"] == ["1"]
            )
            assert query["sportsMarketTypes"][0].startswith(
                "basketball_team_full_game_"
            )
            payload = dict(events=[event])
        calls.append(url)
        sent = AT + timedelta(milliseconds=1 if is_book else 65, seconds=delay)
        arrived = sent + timedelta(milliseconds=40)
        http_headers = {
            "Date": format_datetime(arrived, usegmt=True),
            "CF-Cache-Status": "MISS",
        }
        http_headers.update(headers or {})
        return httpx.Response(
            status,
            json=payload,
            headers=http_headers,
            request=httpx.Request("GET", url + "extra" if wrong_url else url),
            extensions=dict(requested_at=sent, received_at=arrived),
        )

    return asyncio.run(read_book(receipt, get=get, trigger_at=AT))


@pytest.mark.parametrize("family", ["moneyline", "spread", "total"])
@pytest.mark.parametrize("long", [True, False])
def test_exact_public_identity_and_prices(family, long):
    receipt, book, event = sample(long=long, family=family)
    original = deepcopy(receipt)
    calls = []
    result = run(receipt, book, event, calls=calls)
    assert receipt == original
    assert len(calls) == 2 and "/book?" in calls[0] and "/events?" in calls[1]
    assert result["reason"] is None and not result["complete"] and result["truncated"]
    assert result["source_at"] == "2026-12-22T03:59:07.565256925Z"
    assert "sequence" not in result and "book_confirmation" not in result
    assert len(result["receipts"]) == 2
    assert all(
        r["status"] == 200 and len(r["sha256"]) == 64 for r in result["receipts"]
    )
    assert result["receipts"][1]["fee_coefficient"] == "0.11"
    assert result["receipts"][1]["market_sides"] == {"a": True, "b": False}
    assert result["native_book"]["bids"][0] == dict(px="0.5100", qty="461.4000")
    expected = (
        [(F("0.525"), F("12.25")), (F("0.54"), F("7.51"))]
        if long
        else [(F("0.49"), F("461.40")), (F("0.505"), F("19.03"))]
    )
    assert [(F(l["price"]), F(l["quantity"])) for l in result["levels"]] == expected
    json.dumps(result)


def test_no_reuse_or_depth_cap_and_unknown_shortage():
    receipt, book, event = sample()
    calls = []
    book["offers"] = [level(f"0.{i:02}", "1.01") for i in range(52, 99)]
    assert len(run(receipt, book, event, calls=calls)["levels"]) == 47
    book["offers"] = []
    result = run(receipt, book, event, calls=calls)
    assert result["levels"] == [] and not result["complete"]
    assert len(set(calls)) == 4


@pytest.mark.parametrize(
    "bad, reason",
    [
        (dict(marketSlug="other"), "mismatched_receipt"),
        (dict(state="MARKET_STATE_HALTED"), "market_unavailable"),
        (dict(state="MARKET_STATE_SUSPENDED"), "market_unavailable"),
        (dict(state="UNKNOWN"), "native_market_open_unverified"),
        (dict(transactTime="2026-12-22T03:59:07.565256924Z"), "stale"),
        (dict(transactTime="2026-12-22T03:59:11Z"), "stale"),
        (dict(offers=None), "native_book_invalid"),
        (dict(offers=[level("0.5200", "0.001")]), "native_book_invalid"),
        (dict(offers=[level("0.5210", "1")]), "native_book_invalid"),
        (dict(offers=[level("0.5100", "1")]), "native_book_invalid"),
        (dict(bids=[level("0.5000", "NaN")]), "native_book_invalid"),
        (dict(bids=[level("0.5000", True)]), "native_book_invalid"),
        (dict(bids=[level("0.5000", "0")]), "native_book_invalid"),
        (
            dict(bids=[dict(px=dict(value=".5", currency="EUR"), qty="11")]),
            "native_book_invalid",
        ),
        (dict(bids=[level("0.50", "11"), level("0.500", "11")]), "native_book_invalid"),
    ],
)
def test_invalid_book_never_falls_back_to_the_trigger(bad, reason):
    receipt, book, event = sample()
    book.update(bad)
    result = run(receipt, book, event)
    assert (
        result["reason"] == reason
        and "levels" not in result
        and len(result["receipts"]) == 1
    )


@pytest.mark.parametrize(
    "options, reason",
    [
        (dict(headers={"CF-Cache-Status": "HIT"}), "stale"),
        (dict(headers={"Age": "1"}), "stale"),
        (dict(headers={"Last-Modified": "Tue, 22 Dec 2026 03:59:09 GMT"}), "stale"),
        (dict(headers={"Date": "Tue, 22 Dec 2026 03:59:11 GMT"}), "stale"),
        (dict(delay=-0.01), "stale"),
        (dict(delay=31), "stale"),
        (dict(wrong_url=True), "mismatched_receipt"),
        (dict(status=404), "market_unavailable"),
        (dict(status=429, headers={"Retry-After": "4"}), "rate_limited"),
    ],
)
def test_no_retries_or_stale_http_proof(options, reason):
    calls = []
    result = run(*sample(), calls=calls, **options)
    assert result["reason"] == reason and len(calls) == 1
    if reason == "rate_limited":
        assert result["receipts"][0]["headers"]["retry-after"] == "4"


@pytest.mark.parametrize(
    "change, reason",
    [
        (lambda e: e.update(id="5"), "mismatched_receipt"),
        (lambda e: e.update(period="Q1"), "native_market_open_unverified"),
        (lambda e: e["markets"][0].update(slug="other"), "mismatched_receipt"),
        (
            lambda e: e["markets"][0]["marketSides"][0].update(id="c"),
            "mismatched_receipt",
        ),
        (
            lambda e: e["markets"][0]["marketSides"][0].update(teamId=36),
            "mismatched_receipt",
        ),
        (lambda e: e["markets"][0].update(line=-24.5), "market_terms_changed"),
        (
            lambda e: e["markets"][0].update(feeCoefficient=0.0695),
            "market_terms_changed",
        ),
        (lambda e: e["markets"][0].update(minimumTradeQty=1), "market_terms_changed"),
        (
            lambda e: e["markets"][0].update(orderPriceMinTickSize=0.01),
            "market_terms_changed",
        ),
        (
            lambda e: e["markets"][0].update(description="Regulation only."),
            "market_terms_changed",
        ),
        (
            lambda e: e["markets"][0].update(status="MARKET_STATUS_EXPIRED"),
            "market_unavailable",
        ),
    ],
)
def test_listing_must_confirm_the_same_contract(change, reason):
    receipt, book, event = sample(family="spread")
    change(event)
    result = run(receipt, book, event)
    assert (
        result["reason"] == reason
        and len(result["receipts"]) == 2
        and "levels" not in result
    )


def test_bad_route_or_wrong_venue_never_sends():
    receipt, book, event = sample()
    for changed in (
        dict(route="../orders"),
        dict(route="slug?query=1"),
        dict(native_side="yes"),
        dict(venue="kalshi"),
    ):
        calls = []
        assert (
            run(dict(receipt, **changed), book, event, calls=calls)["reason"]
            == "mismatched_receipt"
        )
        assert calls == []
