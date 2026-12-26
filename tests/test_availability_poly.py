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


def _burst_inputs():
    """Seven distinct totals in one event. Neither prices nor depth represent a fill."""
    receipts, books, markets = [], {}, []
    for index in range(7):
        receipt, book, event = sample(family="total")
        market = event["markets"][0]
        mid = market["id"] = receipt["market_id"] = str(101 + index)
        slug = market["slug"] = receipt["route"] = book["marketSlug"] = f"line-{index}"
        market["line"] = receipt["contract"]["signed_line"] = f"{191 + index}.5"
        for side in market["marketSides"]:
            side["marketId"] = mid
            side["id"] += str(index)
        receipt.update(outcome_id=f"a{index}", opposite_outcome_id=f"b{index}")
        markets.append(market)
        receipts.append(receipt)
        books[slug] = book
    event["markets"] = markets
    return receipts, books, event


@pytest.mark.parametrize("boundary", [
    "serial", "paired", "partial", "refusal", "shared_refusal", "cancel",
    "stop", "stale", "recovery", "budget", "deadline", "unsent",
])
def test_seven_line_burst(monkeypatch, boundary):
    """Drive actual dispatch and receipt parsing at deterministic half-second turns."""
    from app.collection import availability_worker as worker
    from app.collection.native_experiment_depth import NativeExperimentDepth

    async def run():
        loop = asyncio.get_running_loop()
        venue = "polymarket_us"
        clock = .0011
        calls, results, interruptions = [], [], []
        receipts, books, event = _burst_inputs()
        if boundary == "partial":
            del event["markets"][1]
        if boundary == "stale":
            books["line-1"]["transactTime"] = (AT - timedelta(seconds=31)).isoformat()
        start = AT - timedelta(seconds=3) if boundary == "deadline" else AT
        jobs = [
            dict(venue=venue, id=i, original=dict(book=receipt, verification="combined"),
                 committed_at=start + timedelta(microseconds=160*i), deadline=AT+timedelta(hours=1),
                 paper_policy=worker.verified_paper.POLICY)
            for i, receipt in enumerate(receipts)
        ]
        if boundary not in ("paired", "serial"):
            del jobs[2:]

        def now():
            return AT + timedelta(seconds=clock)

        async def advance(seconds):
            nonlocal clock
            clock += seconds

        async def inline(fn, db, job, *args, **kwargs):
            if fn is worker.jobs.claim_peers:
                return [jobs.pop(0)] if jobs and boundary != "serial" else []
            if fn is worker.jobs.allowed:
                if boundary == "stop" and len(calls) >= 1:
                    return "stopped"
                return None
            if fn is worker.jobs.interrupt:
                interruptions.append((job["id"], *args))
                return
            if fn is worker.jobs.compare:
                book, = args
                return dict(reason=book["reason"], disposition="inconclusive", book=book)
            assert fn is worker.jobs.finish
            results.append((job["id"], *args, clock))

        def serve(request):
            path = request.url.path
            calls.append((clock, path))
            if boundary == "cancel" and len(calls) == 3:
                raise asyncio.CancelledError
            if ((boundary == "refusal" and len(calls) == 2)
                    or (boundary == "shared_refusal" and len(calls) == 3)):
                return httpx.Response(429, headers={"Retry-After": "10"})
            if path.endswith("/book"):
                data = dict(marketData=books[path.split("/")[-2]])
            else:
                data = dict(events=[event])
            return httpx.Response(200, json=data,
                headers={"Date": format_datetime(now(), usegmt=True), "CF-Cache-Status": "MISS"})

        monkeypatch.setattr(worker, "owned_thread", inline)
        if boundary == "unsent":
            get = worker.DirectReads.get

            async def delayed(self, url, **kwargs):
                if kwargs.get("protect_listing"):
                    raise TimeoutError
                return await get(self, url, **kwargs)

            monkeypatch.setattr(worker.DirectReads, "get", delayed)
        monkeypatch.setattr(loop, "time", lambda: clock)
        monkeypatch.setattr(asyncio, "sleep", advance)
        http = httpx.AsyncClient(transport=httpx.MockTransport(serve))
        async with NativeExperimentDepth(client=http, now=now) as native:
            native.ordinary_budget = dict(request_limit=6 if boundary == "budget" else 100,
                                          byte_limit=128*1024**2, usage={})
            if boundary == "recovery":
                at = AT - timedelta(seconds=12)
                native._note_throttle(venue, "10", at, sent=at, consumer="dashboard",
                                      endpoint="book", receipt_id="ordinary")
                native.pmus.books.extend([-7., -5., -3., -2.])
            try:
                while jobs:
                    await worker.verify(None, native, jobs.pop(0))
            except asyncio.CancelledError:
                assert boundary == "cancel"
            usage = native.ordinary_budget["usage"][venue]
            assert not usage["reserved"] and usage["requests"] == len(calls)
            assert all(b[0]-a[0] >= .5-1e-9 for a,b in zip(calls, calls[1:]))
            reasons = [result["reason"] for _, result, _, _ in results]
            if boundary in ("serial", "paired"):
                assert 13 * worker.PMUS_CHECKPOINT_REQUEST_INTERVAL == 6.5
                assert all(end < 5 for _, _, _, end in results)
                assert reasons.count(None) == (5 if boundary == "serial" else 6), (calls, reasons)
                assert len(calls) == 10
                assert sum(path == "/v1/events" for _, path in calls) == (5 if boundary == "serial" else 4)
            elif boundary in ("deadline", "recovery"):
                assert calls[1][1] == "/v1/events"
                assert reasons[0] is None
            elif boundary == "unsent":
                assert len(calls) == 4 and reasons == [None, None]
                assert [path.endswith("/book") for _, path in calls] == [True, False, True, False]
            elif boundary == "budget":
                assert len(calls) == 2 and reasons == [None, "provider_budget"]
            elif boundary == "stop":
                assert len(calls) == 1 and reasons == ["stopped", "stopped"]
            elif boundary == "cancel":
                assert not results and len(interruptions) == 2 and len(calls) == 3
                assert interruptions[0][1][1] == interruptions[1][1][1]
            elif boundary == "refusal":
                assert len(calls) == 2 and reasons == ["local_cooldown", "exchange_rate_limited"]
                assert results[0][1]["cooldown"]["receipt_id"] == results[1][2][0]["receipt_id"]
            elif boundary == "shared_refusal":
                assert len(calls) == 3 and reasons == ["exchange_rate_limited"] * 2
                assert results[0][2][1] == results[1][2][1]
            else:
                assert len(calls) == 3 and reasons == [None, "stale" if boundary == "stale" else "mismatched_receipt"]
    asyncio.run(run())


def test_ready_execution_gets_a_turn_during_a_verification_burst(monkeypatch):
    from app.collection import availability_worker as worker
    from unittest.mock import Mock

    async def run():
        db = Mock()
        order = []
        policy = worker.verified_paper.POLICY
        claims = iter([dict(id=1, paper_policy=policy), dict(id=3, paper_policy=policy)])
        executions = iter([dict(id=1, paper_execution=True)])

        async def inline(fn, *args, **kwargs):
            if fn is worker.jobs.claim:
                return next(claims)
            if fn is worker.verified_paper.claim:
                return next(executions)
            if fn is db.execute:
                return
            return db

        async def verify(db, native, job):
            order.append(("verify", job["id"]))
            if job["id"] == 3:
                raise asyncio.CancelledError

        async def execute(db, native, job):
            assert job["paper_execution"]
            order.append(("execute", job["id"]))

        monkeypatch.setattr(worker, "owned_thread", inline)
        monkeypatch.setattr(worker, "verify", verify)
        monkeypatch.setattr(worker, "_verify_one", execute)
        with pytest.raises(asyncio.CancelledError):
            await worker.AvailabilityWorker(None).run("polymarket_us")
        assert order == [("verify", 1), ("execute", 1), ("verify", 3)]

    asyncio.run(run())
