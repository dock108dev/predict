"""Frozen purchase cohorts and simultaneous exposure use exact cashflows."""

import json

import pytest
from datetime import datetime, timedelta, timezone
from fractions import Fraction as F

from app.research import main_report

NOW = datetime(2026, 11, 20, 3, tzinfo=timezone.utc)


def fill(start=0, end=None, stake="10", result="pending"):
    return dict(
        paper_finished_at=(NOW + timedelta(minutes=start)).isoformat(),
        kickoff=(NOW + timedelta(minutes=45)).isoformat(),
        grade_observed_at=(NOW + timedelta(minutes=end)).isoformat()
        if end is not None
        else None,
        grade_state=result,
        execution_modeled_stake_usd=stake,
        execution_modeled_win_profit_usd="5",
        grade_staked_usd=stake,
        grade_expected_usd="1/2",
        grade_pnl_usd="5",
        missing_terms=False,
        venue="kalshi",
        sportsbook_line_role="main",
    )


def test_open_unresolved_peak_overlap_and_simultaneous_release():
    rows = [
        fill(5, stake="8", result="unresolved"),
        fill(1, 5, stake="9.99", result="push"),
        fill(2, 6, result="win"),
        fill(6, stake="7"),
    ]
    amounts = main_report.exposure(rows)
    assert F(amounts["active_usd"]) == 15
    assert F(amounts["peak_usd"]) == F("19.99")
    assert amounts["peak_at"] == rows[2]["paper_finished_at"]


def test_unknown_release_or_terms_does_not_imply_zero_risk():
    missing = main_report.exposure([fill(result="void"), fill(stake="8")])
    assert missing == dict(active_usd="8", peak_usd=None, peak_at=None)
    bad_terms = main_report.exposure([dict(fill(), missing_terms=True)])
    assert bad_terms == dict(active_usd=None, peak_usd=None, peak_at=None)


def test_groups_include_active_but_compare_only_wins_and_losses():
    rows = [fill(), fill(2, 10, result="win"), fill(3, 11, result="push")]
    groups = main_report.grouped(rows)
    matched = dict(fills=3, compared=1, stake="10", expected="1/2", actual="5")
    assert groups["day"] == {"2026-11-19": matched}
    assert groups["role"] == {"main": matched}
    assert groups["odds"] == {"−200 to below even": matched}
    assert groups["timing"] == {"30–60 min": matched}
    assert (
        main_report.timing(
            dict(fill(), sportsbook_start=(NOW + timedelta(minutes=15)).isoformat())
        )
        == "5–15 min"
    )
    assert main_report.timing(fill(40)) == "Outside window"


def test_weekly_nearest_before_even_distance_and_ev_independent_of_order():
    from scripts.weekly_paper import _replay_choice

    near = dict(
        id="first",
        role="alternate",
        family="total",
        anchor="7",
        distance="1",
        ev="0.04",
        probability="0.52",
    )
    far = dict(near, id="second", distance="2", ev="0.09", probability="0.50")
    spread = dict(near, id="third", family="spread", probability="0.49", ev="0.035")
    assert _replay_choice([far, near]) == (near, "nearest_then_even")
    assert _replay_choice([near, spread, far]) == (spread, "nearest_then_even")
    assert _replay_choice([far, spread, near]) == (spread, "nearest_then_even")
    tied = dict(spread, id="fourth", probability="0.51", ev="0.05")
    assert _replay_choice([spread, tied, near]) == (tied, "nearest_then_even")


@pytest.mark.parametrize(
    ("field", "wrong"),
    [
        ("line", "200"),
        ("effective_odds", "+400"),
        ("expected", "48"),
        ("risk", "1"),
        ("id", "x"),
    ],
)
def test_weekly_rejects_mutated_losing_candidate(field, wrong):
    from scripts.weekly_paper import _decision
    from tests.test_main_risk import contender

    first, a = contender(1, "main", ".52")
    second, b = contender(2, "alternate", ".5325")
    decision = dict(
        winner=a["id"],
        candidates=[a, b],
        cutoff=first["detected_at"],
        reason="highest_main_ev",
    )
    first.update(main_decision=json.dumps(decision))
    assert _decision(first, [first, second]) == decision
    b[field] = wrong
    first.update(main_decision=json.dumps(decision))
    with pytest.raises(ValueError, match="inconsistent main-first"):
        _decision(first, [first, second])


def test_all_positive_coverage_includes_blocked_and_requires_both_sends_on_the_stronger_revision():
    from app.research import market_opportunities as report

    def revision(i, **overrides):
        value = dict(
            id=str(i),
            opportunity_id=str(i),
            run_id="run",
            game="game",
            name="Home at Away",
            offer_id=str(i),
            selection_key=str(i),
            observed_at=NOW.isoformat(),
            close_reason=None,
            venue="kalshi",
            family="total",
            side="under",
            line=str(i),
            selection_label="Under",
            status="verification_capacity",
            purchase_range=False,
        )
        return dict(value, **overrides)

    def check(revision, **overrides):
        row = dict(
            id=revision,
            market_revision_id=revision,
            exchange_sent_at=NOW.isoformat(),
            sportsbook_requested_at=NOW.isoformat(),
            disposition="inconclusive",
            sportsbook_credits=1,
            sportsbook_request_id="shared",
            episode="group",
            reason="timeout",
            main_decision=None,
            paper_status="contender",
        )
        return report.attempt(dict(row, **overrides))

    # The only two-leg check was on revision 1. The subsequent stronger
    # revision didn't get past the sportsbook guard. No attempt or receipt
    # on either revision can cover the other.
    rows = [revision(i) for i in range(1, 21)]
    rows.append(revision(21, opportunity_id="1", offer_id="1", purchase_range=True))
    attempts = [
        check("1"),
        check(
            "21",
            sportsbook_requested_at=None,
            sportsbook_request_id=None,
            sportsbook_reason="sgo_ordinary_busy",
        ),
    ]
    result = report.summarize(rows, attempts, [])
    assert result["counts"]["revisions"] == 21
    assert result["metrics"] == {
        "discovery_completeness": dict(numerator=None, denominator=None),
        "verification_coverage": dict(numerator=1, denominator=20),
        "purchase_range_verification_coverage": dict(numerator=0, denominator=1),
        "verification_conclusiveness": dict(numerator=0, denominator=1),
        "execution_success": dict(numerator=0, denominator=0),
    }
    assert result["rows"][0]["reason"] == "sgo_ordinary_busy"
    assert result["counts"]["blocked"] == 20
    assert result["attempt_outcomes"] == {"inconclusive": 1, "blocked": 1}

    checks = [
        check("1", disposition="edge_below_threshold"),
        check("2", disposition="insufficient_depth"),
    ]
    result = report.summarize(
        [revision(1), revision(2, venue="polymarket_us")], checks, []
    )
    assert result["counts"]["verified"] == result["counts"]["skipped"] == 2
    assert (
        result["counts"]["known_credits"]
        == result["counts"]["sportsbook_requests"]
        == 1
    )
    assert result["counts"]["groups"] == 1
