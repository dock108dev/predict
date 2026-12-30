"""Recovery requires affirmative evidence for the stage that failed."""

from datetime import datetime, timedelta, timezone

import pytest

from app.research.paper_review import incidents


def clock(second):
    return (
        datetime(2026, 9, 1, tzinfo=timezone.utc) + timedelta(seconds=second)
    ).isoformat()


def observation(second, **overrides):
    sent, received, saved = clock(second - 0.5), clock(second - 0.1), clock(second)
    request = dict(requested_at=sent, received_at=received, status=200)
    attempt = dict(
        outcome="unselected",
        committed_at=sent,
        persisted_at=saved,
        verification_requests=[request],
        exchange_disposition="confirmed",
        exchange_reason="confirmed",
        exchange_timely=True,
        sportsbook_status="confirmed",
        sportsbook_reason="confirmed",
        sportsbook_timely=True,
        checked_reference_book="fanduel",
        sportsbook_requested_at=sent,
        sportsbook_received_at=received,
        sportsbook_http_status=200,
        disposition="confirmed",
        conclusive=True,
        qualified=True,
        selected=False,
        explanation="confirmed",
    )
    attempt.update(overrides)
    return dict(
        opportunity_id=str(second),
        venue="kalshi",
        game="game",
        status="checking",
        family="total",
        league="NBA",
        line="220",
        side="over",
        book="fanduel",
        attempts=[attempt],
    )


def timeout(second):
    return observation(
        second,
        verification_requests=[dict(requested_at=clock(second - 0.5), status=None)],
        exchange_disposition="inconclusive",
        exchange_reason="timeout",
        outcome="inconclusive",
        disposition="inconclusive",
        qualified=False,
        conclusive=False,
    )


@pytest.mark.parametrize("reason", ["price_moved", "insufficient_depth"])
def test_exchange_rejection_only_establishes_connectivity(reason):
    failed = timeout(1)
    rejected = observation(
        2,
        exchange_disposition=reason,
        exchange_reason=reason,
        disposition=reason,
        reason=reason,
        outcome="economic_skip",
        qualified=False,
    )
    assert incidents([rejected]) == []
    (partial,) = incidents([failed, rejected])
    assert partial["state"] == "new"
    assert partial["response_at"] == clock(1.9)
    assert partial["economic_at"] == clock(2)
    assert partial["economic_reason"] == reason
    assert partial["success_at"] is None
    (ongoing,) = incidents([failed, rejected, timeout(3)])
    assert ongoing["state"] == "ongoing"
    assert ongoing["response_at"] is ongoing["economic_at"] is None
    (resolved,) = incidents([observation(4), failed, rejected])
    assert resolved["state"] == "recovered"
    assert resolved["success_at"] == clock(4)
    (recurring,) = incidents([failed, rejected, observation(4), timeout(5)])
    assert recurring["state"] == "recurring"
    assert recurring["success_at"] == clock(4)
    assert recurring["response_at"] is recurring["economic_at"] is None


def test_combined_recovery_requires_qualification_even_after_both_legs_confirm():
    stale = observation(
        1,
        outcome="inconclusive",
        disposition="inconclusive",
        reason="stale",
        conclusive=False,
        qualified=False,
        verification_cause="stale",
    )
    edge = observation(
        2,
        outcome="economic_skip",
        disposition="edge_below_threshold",
        reason="edge_below_threshold",
        qualified=False,
    )
    by_stage = {row["stage"]: row for row in incidents([stale, edge])}
    assert by_stage["exchange"]["state"] == "recovered"
    combined = by_stage["combined"]
    assert combined["state"] == "new"
    assert combined["economic_reason"] == "edge_below_threshold"
    assert combined["response_at"] is combined["success_at"] is None
    assert {row["state"] for row in incidents([stale, edge, observation(3)])} == {
        "recovered"
    }


def test_sportsbook_http_success_without_a_usable_pair_is_partial():
    def missing(second, reason, status):
        return observation(
            second,
            outcome="inconclusive",
            disposition="inconclusive",
            qualified=False,
            conclusive=False,
            sportsbook_reason=reason,
            sportsbook_status="unverified",
            sportsbook_http_status=status,
            checked_reference_book=None,
        )

    failed = missing(1, "sgo_http_429", 429)
    response = missing(2, "reference_line_missing", 200)
    other = observation(3, checked_reference_book="draftkings")
    by_cause = {row["cause"]: row for row in incidents([failed, response])}
    transport = by_cause["sgo_http_429"]
    assert transport["response_at"] == clock(1.9)
    assert transport["success_at"] is transport["economic_at"] is None
    by_cause = {row["cause"]: row for row in incidents([failed, response, other])}
    assert by_cause["sgo_http_429"]["state"] == "recovered"
    assert by_cause["reference_line_missing"]["state"] == "new"
    assert by_cause["reference_line_missing"]["response_at"] is None
    assert {
        row["state"] for row in incidents([failed, response, other, observation(4)])
    } == {"recovered"}


def test_execution_response_and_unfilled_book_do_not_prove_a_fill():
    def execution(second, status, reason):
        return observation(
            second,
            selected=True,
            outcome="filled" if status == "filled" else "execution_failed",
            paper_finished_at=clock(second),
            paper_status=status,
            execution_reason=reason,
            execution_requests=[
                dict(
                    requested_at=clock(second - 0.5),
                    received_at=clock(second - 0.1),
                    status=200,
                )
            ],
        )

    failed = execution(1, "abstained", "execution_expired")
    rejected = execution(2, "unfilled", "price_moved")
    (partial,) = incidents([failed, rejected])
    assert partial["state"] == "new"
    assert partial["response_at"] == clock(1.9)
    assert partial["economic_reason"] == "price_moved"
    (recovered,) = incidents([failed, rejected, execution(3, "filled", "filled")])
    assert recovered["state"] == "recovered"


def test_late_response_wrong_venue_and_stop_cannot_resolve_exchange_timeout():
    failed = timeout(1)
    late = observation(
        2,
        verification_cause="deadline",
        exchange_timely=False,
        conclusive=False,
        qualified=False,
        disposition="late",
        outcome="inconclusive",
    )
    other = dict(observation(3), venue="polymarket_us")
    stopped = observation(4, outcome="stopped", reason="owner_stop")
    faults = {row["cause"]: row for row in incidents([failed, late, other, stopped])}
    assert faults["timeout"]["response_at"] == clock(1.9)
    assert faults["timeout"]["success_at"] is faults["deadline"]["success_at"] is None
    assert faults["timeout"]["economic_at"] is None
    assert {row["state"] for row in faults.values()} == {"new"}


@pytest.mark.parametrize(
    "receipt",
    [
        dict(status=200),
        dict(status=200, requested_at=clock(2), received_at=clock(1.9)),
        dict(status=200, requested_at=clock(1.9), received_at=clock(3)),
        dict(status=429, requested_at=clock(1.8), received_at=clock(1.9)),
    ],
)
def test_missing_or_inconsistent_clocks_cannot_prove_connectivity(receipt):
    failed_again = observation(
        2,
        verification_requests=[receipt],
        exchange_disposition="inconclusive",
        exchange_reason="invalid_receipt",
        conclusive=False,
        qualified=False,
        disposition="inconclusive",
        outcome="inconclusive",
    )
    rows = incidents([timeout(1), failed_again])
    assert all(row["response_at"] is None and row["success_at"] is None for row in rows)
