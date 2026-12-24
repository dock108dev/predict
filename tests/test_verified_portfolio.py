"""The paper portfolio is a view of executed purchases, not grouped quotes."""

import csv
from fractions import Fraction as F
from io import TextIOWrapper

from app.research import availability_report as report, verified_report
from tests.test_availability_report import ledger


def purchase(i=1, *, state="pending", venue="kalshi", status="filled", **changes):
    # Full precision Indiana example. The original quote would overstate the fill.
    row = dict(
        next(ledger()),
        id=str(i),
        venue=venue,
        verification="combined",
        game="Indiana at Phoenix",
        selection_label="Indiana",
        side="away",
        period="full_game",
        line="-23/2",
        original_modeled_net_ev="0.0456",
        checked_modeled_net_ev="58288/1847337",
    )
    terms = dict(
        size_status="full_size",
        modeled_average_price=".17",
        modeled_stake_usd="5.4852",
        modeled_net_ev="58288/1847337",
        modeled_expected_profit_usd="102004/589375",
        modeled_win_profit_usd="25.0048",
    )
    terms.update(changes)
    grade = None
    if state != "pending":
        grade = dict(
            state=state,
            outcome_id="result",
            result_head_id="result",
            home_score="100",
            away_score="112" if state == "win" else "110",
        )
        if state in ("win", "loss"):
            grade.update(
                staked_usd="5.4852",
                expected_usd="102004/589375",
                pnl_usd="25.0048" if state == "win" else "-5.4852",
            )
    row["paper"] = dict(
        status=status, finished_at=row["committed_at"], liquidity=terms, grade=grade
    )
    verified_report.fields(row, report.MEASURES, report._ms)
    report._display_ev(row)
    return row


def portfolio(rows, **kwargs):
    return report.summarize(rows, paper=True, **kwargs)["paper"]["portfolio"]


def test_repeats_and_confirmed_but_unfilled_are_not_purchases():
    skipped = purchase(3, status="skipped")
    unfilled = purchase(2, status="unfilled")
    assert not portfolio([skipped, unfilled])["active"]["count"]
    active = portfolio([skipped, unfilled, purchase()])["active"]
    (row,) = active["rows"]
    assert row["original_modeled_net_ev_pct"] == "4.56"
    assert (
        row["checked_modeled_net_ev_pct"]
        == row["execution_modeled_net_ev_pct"]
        == "3.16"
    )
    assert F(row["execution_modeled_average_price"]) == F(".17")
    assert active["pending"] == active["count"] == active["games"] == 1
    assert not portfolio([row])["performance"]["series"]


def test_full_population_across_pages_sorting_and_exact_weighting():
    rows = [dict(purchase(i), line="-23/2" if i == 2 else str(i)) for i in range(2, 28)]
    rows.append(
        purchase(
            1,
            venue="polymarket_us",
            modeled_stake_usd="50",
            modeled_expected_profit_usd="4",
            modeled_net_ev=".08",
        )
    )
    first = portfolio(rows, filters={"sort": "ev"})["active"]
    second = portfolio(rows, filters={"sort": "ev"}, page=2)["active"]
    assert first["has_next"] and not second["has_next"]
    assert first["rows"][0]["id"] == "1"
    assert len(first["rows"]) == 25 and len(second["rows"]) == 2
    assert (
        first["count"]
        == first["max_per_game"]
        == second["rows"][0]["game_trades"]
        == 27
    )
    assert first["games"] == 1
    expected = 26 * F("102004/589375") + 4
    cost = 26 * F("5.4852") + 50
    assert F(first["staked_usd"]) == cost
    assert abs(F(second["expected_usd"]) - expected) < F("1e-9")
    assert abs(F(first["expected_roi"]) - expected / cost) < F("1e-9")
    assert portfolio(rows, filters={"venue": "polymarket_us"})["active"]["count"] == 1


def test_comparison_keeps_only_decisive_grades_in_fill_order_and_reconciles_csv():
    rows = [
        purchase(6),
        purchase(5, state="push"),
        purchase(4, state="void"),
        purchase(3, state="unresolved"),
        purchase(2, state="loss", venue="polymarket_us"),
        purchase(1, state="win"),
    ]
    view = portfolio(rows)
    assert view["active"]["unresolved"] == view["active"]["pending"] == 1
    assert view["settled"]["pushes"] == view["settled"]["voids"] == 1
    performance = view["performance"]
    assert performance["count"] == 2 and performance["games"] == 1
    assert F(performance["win_rate"]) == F(1, 2)
    assert F(performance["staked_usd"]) == F("10.9704")
    assert [point["id"] for point in performance["series"]] == ["1", "2"]
    assert F(performance["series"][-1]["pnl_usd"]) == F("19.5196")
    assert performance["series"][-1]["expected_usd"] == performance["expected_usd"]
    assert performance["breakdowns"]["venue"]["polymarket_us"]["losses"] == 1
    assert performance["breakdowns"]["league"]["NBA"]["count"] == 2
    assert performance["breakdowns"]["family"]["spread"]["count"] == 2
    for key in ("active", "settled"):
        with TextIOWrapper(report._export(rows, {"portfolio": key}, paper=True)) as src:
            exported = list(csv.DictReader(src))
        assert {r["id"] for r in exported} == {r["id"] for r in view[key]["rows"]}


def test_missing_or_conflicting_evidence_is_visible_and_never_becomes_a_return():
    rows = [
        purchase(1, modeled_stake_usd=None),
        purchase(
            2,
            state="loss",
            modeled_stake_usd="6",
            modeled_expected_profit_usd=".3",
            modeled_net_ev=".05",
        ),
        purchase(3),
    ]
    view = portfolio(rows)
    assert view["active"]["count"] == 3
    assert view["active"]["missing_terms"] == 1
    assert view["active"]["unresolved"] == 2
    assert view["active"]["expected_roi"] is None
    assert not view["settled"]["rows"]
    assert view["performance"]["pnl_usd"] is None


def test_invalid_full_size_proof_or_malformed_ev_never_falls_back_to_detection():
    invalid = purchase(size_status="partial_size")
    missing = purchase(2, modeled_net_ev="unknown")
    view = portfolio([invalid, missing])
    assert view["active"]["missing_terms"] == 2
    assert view["active"]["unresolved"] == 2
    assert view["active"]["expected_usd"] is None
    assert missing["execution_modeled_net_ev_pct"] is None
    assert missing["original_modeled_net_ev_pct"] == "4.56"


def test_missing_start_and_rejected_grade_stay_inspectable():
    incomplete = dict(purchase(1, state="win", modeled_stake_usd=None), kickoff=None)
    view = portfolio([incomplete, purchase(2)], filters={"sort": "kickoff"})
    first, last = view["active"]["rows"]
    assert first["id"] == "2" and last["kickoff"] is None
    assert last["source_grade_state"] == "win"
    assert last["grade_state"] == "unresolved"
