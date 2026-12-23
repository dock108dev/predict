"""Offline paired decision study. Fixture clocks, no ledger, clients, or orders."""

from collections import Counter
from copy import deepcopy
from datetime import timedelta
from fractions import Fraction
import json
from statistics import median

from app.comparison import availability_result, availability_sportsbook, net_win
from app.comparison.source_clock import NATIVE_BOOK_MAX_AGE_SECONDS
from app.collection.native_experiment_depth import PMUS_CHECKPOINT_REQUEST_INTERVAL
from app.storage.availability import WINDOW
from app.storage.store import stamp
from app.storage.verified_paper import decision_book, selection_key
from tests.test_availability_sportsbook import AT, detection, fresh_page


def at(ms):
    return AT + timedelta(milliseconds=ms)


def opportunity(venue):
    frozen = detection()
    frozen["verification"] = "combined"
    frozen["row"].update(
        venue=venue,
        canonical_game_id="canonical",
        period="full_game",
        family="total",
        line="15/2",
        side="over",
        liquidity=dict(size_status="full_size"),
        posted=dict(native_price_probability=".45"),
    )
    book = frozen["book"]
    book.update(levels=[dict(price=".45", quantity="100")])
    book["fee"]["coefficient"] = ".07"
    if venue == "polymarket_us":
        book.update(
            venue=venue,
            route="fixture",
            event_id="event",
            market_id="market",
            native_side="Long",
            outcome_id="a",
            opposite_outcome_id="b",
            source_at=AT.isoformat(),
            fee=dict(
                model="polymarket_us_standard_taker_bound",
                coefficient=".11",
                schedule_revision="fixture",
            ),
        )
        record = frozen["record"]
        record["event"].update(provider=venue, id="event", occurrence_id="event")
        record["quote"].update(venue=venue)
        record["quote"]["source"].update(
            provider=venue,
            native_event_id="event",
            native_market_id="market",
            native_side="Long",
            native_outcome_id="a",
        )
    return frozen


def image(frozen, sent, received, *, price=".45", size=100):
    # Synthetic, already source-admitted direct HTTP book and corroborating listing.
    # An unauthenticated or discontinuous stream alone never satisfies this study.
    proof = dict(
        requested_at=at(sent).isoformat(),
        received_at=at(received).isoformat(),
        status=200,
    )
    book = dict(
        frozen["book"],
        receipts=[proof],
        received_at=proof["received_at"],
        valid_until=at(received + NATIVE_BOOK_MAX_AGE_SECONDS * 1000).isoformat(),
        complete=True,
        market_status="active",
        levels=[dict(price=price, quantity=str(size))],
    )
    if book["venue"] == "polymarket_us":
        book.update(complete=False, truncated=True, source_at=proof["received_at"])
    return book


def receipt_problem(book, previous, start, end):
    if not book:
        return "missing_evidence"
    if book.get("reason"):
        return book["reason"]
    if book.get("market_status") != "active":
        return "market_unavailable"
    proof = (book.get("receipts") or [{}])[0]
    if not proof.get("requested_at") or stamp(proof["requested_at"]) <= start:
        return "pre_decision_or_trigger"
    if book.get("continuity_lost_at"):
        return "interrupted"
    if book["venue"] == "polymarket_us":
        source = book.get("source_at")
        if (
            not source
            or stamp(source) < stamp(previous["source_at"])
            or stamp(source) > stamp(book["received_at"])
            or stamp(source) + timedelta(seconds=NATIVE_BOOK_MAX_AGE_SECONDS) <= end
        ):
            return "stale"
    return None


DEFAULT = {
    "fanduel": ("-120", "+110"),
    "draftkings": ("-130", "+110"),
    "betmgm": ("-140", "+120"),
    "caesars": ("-135", "+115"),
}
CASES = (
    "normal",
    "leading_book",
    "below_threshold",
    "incomplete_pairs",
    "improved",
    "worse",
    "missing_size",
    "unproven_depth",
    "execution_stale",
    "suspended",
    "wrong_contract",
    "pre_decision",
    "no_execution",
    "late_execution",
    "early_expiry",
    "late_sports",
    "feed_gap",
    "restart",
    "feed_missing",
    "feed_stale",
    "pre_capacity",
    "pre_late",
    "pre_stale",
    "execution_capacity",
    "open_unverified",
)


def replay(venue, scenario, *, simplified, seen=None):
    """Each case starts a separate hypothetical run unless a selection set is supplied."""
    frozen = opportunity(venue)
    key = selection_key(frozen["row"])
    assert key
    result = dict(
        venue=venue,
        scenario=scenario,
        exchange_gets=0,
        sports_gets=0,
        decision_ms=None,
        fill=False,
    )
    if seen is not None:
        if key in seen:
            return dict(result, reason="duplicate")
        seen.add(key)
    fair = dict(DEFAULT)
    if scenario == "leading_book":
        fair["caesars"] = ("-105", "-105")
    if scenario == "below_threshold":
        fair["draftkings"] = ("+145", "-155")
    if scenario == "incomplete_pairs":
        fair = {k: (v[0], None) if k != "fanduel" else v for k, v in fair.items()}
    sports_ms = 5100 if scenario == "late_sports" else 450
    page = fresh_page(at(sports_ms), kickoff=AT + timedelta(hours=2), prices=fair)
    result["sports_gets"] = 1
    sports = availability_sportsbook.verify(
        frozen, page, trigger_at=AT, at=at(sports_ms)
    )
    # Model independent workers. The ordinary feed exists in both arms, outside
    # the incremental verification count. Never issue a fallback probe.
    pre_ms = 5300 if scenario == "pre_late" else 850
    pmus = venue == "polymarket_us"
    gap = int(PMUS_CHECKPOINT_REQUEST_INTERVAL * 1000) if pmus else 0
    starts = result["starts_ms"] = []

    def send(ms):
        assert not starts or ms >= starts[-1] + gap
        starts.append(ms)
        result["exchange_gets"] += 1

    if not simplified and scenario != "pre_capacity":
        send(20)
        if scenario not in ("pre_stale", "pre_late"):
            send(600)
    if sports["status"] != "confirmed":
        return dict(result, reason=sports["reason"])
    if simplified:
        if scenario in ("feed_gap", "restart", "feed_missing"):
            return dict(result, reason=scenario)
        # Read the current image after the refreshed sportsbook receipt.
        book = image(frozen, 200, 350)
        if scenario == "feed_stale":
            book["valid_until"] = at(400).isoformat()
        saved_ms = sports_ms + 20
    else:
        if scenario in ("pre_capacity", "pre_stale"):
            return dict(result, reason=scenario)
        book = image(frozen, 20, pre_ms - 300)
        saved_ms = max(sports_ms, pre_ms) + 20
    saved = at(saved_ms)
    deadline = at(950) if scenario == "early_expiry" else at(60000)
    if saved > AT + WINDOW or saved >= deadline:
        return dict(result, reason="decision_expired")
    if reason := receipt_problem(book, frozen["book"], AT, saved):
        return dict(result, reason=reason)
    exchange = availability_sportsbook.exchange_result(
        frozen, book, trigger_at=AT, at=saved
    )
    exchange.update(
        timely=True,
        sent_at=book["receipts"][0]["requested_at"],
        response_at=at(pre_ms if not simplified else 400).isoformat(),
    )
    decision = availability_sportsbook.combine(
        frozen, exchange, dict(sports, timely=True), trigger_at=AT, at=saved
    )
    if decision["disposition"] != "confirmed":
        return dict(result, reason=decision["reason"])
    if not simplified:
        job = dict(
            original=frozen,
            result=dict(decision, timely=True),
            observed_at=AT,
            committed_at=saved,
        )
        assert decision_book(job) == book
    ref = deepcopy(decision["reference"])
    result.update(
        decision_ms=saved_ms,
        book=ref["book"],
        key=key,
        ceiling=frozen["row"]["posted"]["native_price_probability"],
        probability=ref["probability"],
        target=str(net_win.TARGET),
        quantity=decision["liquidity"]["modeled_native_quantity"],
    )
    if scenario in ("execution_capacity", "no_execution"):
        return dict(result, reason=scenario)
    # The execution stream is independent of the earlier choice. Both arms
    # receive the same price path, with the same modeled delay from freeze.
    sent = max(saved_ms + 50, starts[-1] + gap if starts else 0)
    cutoff = min(saved + WINDOW, deadline)
    if scenario == "pre_decision":
        sent = saved_ms - 1
    elif at(sent + gap) >= cutoff:
        return dict(result, reason="execution_expired")
    else:
        send(sent)
    received = sent + (5100 if scenario == "late_execution" else 180)
    if at(received) >= cutoff:
        return dict(result, reason="execution_expired")
    listing = max(sent + gap, received + 10)
    if scenario != "pre_decision":
        if (
            scenario == "execution_stale"
            or pmus
            and scenario in ("suspended", "open_unverified")
        ):
            return dict(
                result,
                reason={
                    "suspended": "market_unavailable",
                    "open_unverified": "native_market_open_unverified",
                }.get(scenario, "stale"),
            )
        if at(listing) >= cutoff:
            return dict(result, reason="execution_expired")
        send(listing)
    finish = at(listing + 180)
    post = image(
        frozen,
        sent,
        received,
        price={"improved": ".42", "worse": ".46"}.get(scenario, ".45"),
        size=2 if scenario in ("missing_size", "unproven_depth") else 100,
    )
    if scenario == "missing_size":
        post["levels"].append(dict(price=".46", quantity="100"))
    if scenario == "unproven_depth":
        post.update(complete=False, truncated=True)
    if scenario == "wrong_contract":
        post["market_id"] = "other"
    if scenario == "suspended":
        post["market_status"] = "suspended"
    if scenario == "open_unverified":
        post["reason"] = "native_market_open_unverified"
    if finish >= min(saved + WINDOW, deadline):
        return dict(result, reason="execution_expired")
    if reason := receipt_problem(post, book, saved, finish):
        return dict(result, reason=reason)
    verdict = availability_result.assess(
        frozen, post, ref, at=finish, trigger_at=saved, round_ev=True
    )
    if verdict["disposition"] != "confirmed":
        return dict(result, reason=verdict["reason"])
    depth = verdict["liquidity"]
    assert Fraction(depth["modeled_win_profit_usd"]) >= net_win.TARGET
    return dict(
        result,
        fill=True,
        reason="filled",
        execution_quantity=depth["modeled_native_quantity"],
        fee=depth["modeled_entry_fee_usd"],
    )


def results():
    for venue in ("kalshi", "polymarket_us"):
        for simple in (False, True):
            rows = [replay(venue, c, simplified=simple) for c in CASES]
            times = [r["decision_ms"] for r in rows if r["decision_ms"] is not None]
            yield dict(
                venue=venue,
                simplified=simple,
                scenarios=len(rows),
                dedicated_exchange_gets=sum(r["exchange_gets"] for r in rows),
                event_gets=sum(r["sports_gets"] for r in rows),
                decisions=len(times),
                median_decision_ms=median(times) if times else None,
                reasons=Counter(r["reason"] for r in rows),
                fills=[r["scenario"] for r in rows if r["fill"]],
            )


if __name__ == "__main__":
    for row in results():
        print(json.dumps(row))
