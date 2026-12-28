from fractions import Fraction as F

import pytest

from scripts import alternate_priority as shadow
from tests.alternate_priority_fixture import AT, ladder


def decision(**kw):
    return dict(
        at=AT,
        game="test",
        split="development",
        sides=ladder("test", "spread", "kalshi", **kw),
    )


def test_hidden_positive_outside_probes_is_lost_only_with_hard_exclusion():
    frame = decision(peak=14)
    result = shadow.compare(frame, shadow.Policy())
    assert (
        result["eligible"]
        == result["missed_positive"]
        == result["missed_eligible"]
        == 1
    )
    assert result["selection_changed"] == 1 and result["deferred"] == 20
    assert result["first_priority_ns"] is not None
    assert shadow.compare(frame, shadow.Policy(spread=15))["deferred"] == 0


@pytest.mark.parametrize(
    "change",
    [
        "outer",
        "inner",
        "raised",
        "stale",
        "withdrawn",
        "missing",
        "sparse",
        "conflict",
        "other",
    ],
)
def test_evidence_gaps_and_improving_prices_require_complete_selection(change):
    frame = decision(
        peak=dict(outer=22, inner=-8).get(change),
        main="-.08" if change == "raised" else "-.11",
    )
    sides = frame["sides"]
    if change == "stale":
        sides[0]["reference_until"] = AT
    elif change == "withdrawn":
        sides[1]["active"] = False
    elif change == "missing":
        sides[3]["probability"] = None
    elif change == "sparse":
        del sides[11]
    elif change == "conflict":
        sides[19]["anchor"] = "-1.5"
    elif change == "other":
        for side in sides:
            side["league"] = "NHL"
    report = shadow.compare(frame, shadow.Policy())
    assert report["deferred"] == 0


def test_same_selection_both_directions_and_philadelphia_reversal():
    frame = decision(width=12)
    seen = []

    def score(side):
        strike = F(side["line"])
        seen.append(strike)
        return {
            F("-11.5"): F("-.0725"),
            F("-16.5"): F("-.0751"),
            F("-18.5"): F("-.0095"),
        }.get(strike, F("-.08")), False

    assert not shadow.first_pass(
        frame["sides"], score, shadow.Policy(trigger=F("-.05"), spread=6)
    )
    assert F("-16.5") in seen and F("-18.5") in seen
    seen.clear()
    skipped = shadow.first_pass(
        frame["sides"], score, shadow.Policy(trigger=F("-.05"), spread=5)
    )
    assert skipped and {F("-23.5"), F(".5"), F("-17.5"), F("-5.5")} <= set(seen)


def test_exact_boundary_mains_and_split_isolation():
    frame = decision(width=1)
    side = frame["sides"][0]
    for price, expected in (
        ("1/6", True),
        ("5/6", True),
        ("0.166666", False),
        ("0.833334", False),
    ):
        side["book"]["levels"][0]["price"] = price
        assert shadow.in_scope(side) == expected
        assert shadow.in_scope(dict(side, role="main"))
        assert shadow.in_scope(dict(side, family="moneyline"))
    with pytest.raises(ValueError, match="game split"):
        shadow.replay([frame, dict(frame, split="held_out")], [shadow.Policy()])


def test_every_price_matches_independent_cost_and_reentry_is_a_new_decision():
    from tests.alternate_priority_fixture import cashflows, frozen

    eligible = []
    for frame in frozen():
        priced = 0
        for side in frame["sides"]:
            ev, qualifies = shadow.value(side, shadow.stamp(frame["at"]))
            if ev is None:
                continue
            priced += 1
            ask = F(side["book"]["levels"][0]["price"])
            quantity, cost = cashflows(side["venue"], int(100 * ask))
            assert ev == F(side["probability"]) * quantity / cost - 1
            assert qualifies == (
                ev >= F(".02995")
                and 3 * cost >= quantity - cost
                and 3 * (quantity - cost) >= cost
            )
        if frame["game"] == "fixture-5":
            eligible.append((priced, frame["sides"][0]["anchor"]))
    assert eligible == [(88, "-23/2"), (90, "-21/2")]
