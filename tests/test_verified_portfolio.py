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


def test_paper_csv_keeps_raw_inputs_and_appends_american_odds():
    row = dict(
        purchase(),
        original_fair_probability=None,
        checked_fair_probability="268/785",
        execution_fair_probability="572/1139",
        execution_modeled_average_price="0.31",
        execution_effective_odds="+208",
    )
    with TextIOWrapper(report._export([row], {}, paper=True)) as src:
        (saved,) = csv.DictReader(src)
    assert saved["original_fair_odds"] == ""
    assert saved["checked_fair_odds"] == "+193"
    assert saved["execution_fair_odds"] == "-101"
    assert saved["execution_fair_probability"] == "572/1139"
    assert saved["execution_average_odds"] == "+223"
    assert saved["execution_modeled_average_price"] == "0.31"
    assert saved["execution_effective_odds"] == "+208"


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


def diagnostic_row(i, status="abstained", **fields):
    from app.research import paper_diagnostics

    row = purchase(i, status=status)
    row.update(
        exchange_disposition="confirmed",
        exchange_timely=True,
        sportsbook_status="confirmed",
        sportsbook_timely=True,
        original_size_status="full_size",
        checked_receipt="checked",
        checked_size_status="full_size",
    )
    row.update(fields)
    paper_diagnostics.project(row)
    return row


def test_paper_diagnostics_overlap_filters_and_whole_population_across_pages():
    rows = []
    for venue, n in (("kalshi", 14), ("polymarket_us", 16)):
        for i in range(n):
            status = "filled" if i < (2 if venue == "kalshi" else 3) else "abstained"
            fields = dict(venue=venue)
            if venue == "kalshi" and 2 <= i < 10:
                fields.update(
                    disposition="edge_below_threshold",
                    edge_survives=False,
                    reason="edge_below_threshold",
                )
            if venue == "polymarket_us" and i >= 4:
                if i < 6:
                    fields.update(
                        disposition="price_moved",
                        exchange_disposition="price_moved",
                        price_available=False,
                        sufficient_depth=False,
                        checked_size_status="above_limit",
                        exchange_reason="price_moved",
                    )
                else:
                    fields.update(
                        disposition="inconclusive",
                        exchange_disposition="inconclusive",
                        price_available=None,
                        sufficient_depth=None,
                        exchange_reason="capacity_unavailable",
                    )
            if (venue == "kalshi" and i >= 10) or (
                venue == "polymarket_us" and i in (3, 14, 15)
            ):
                fields.update(
                    sportsbook_status="unverified",
                    disposition="inconclusive",
                    sportsbook_reason="sgo_ordinary_busy",
                    paper_reason="sgo_ordinary_busy",
                )
            rows.append(diagnostic_row(len(rows) + 1, status, **fields))
    for i in range(61):
        reason = "paper_partial" if i < 15 else "paper_duplicate"
        rows.append(
            diagnostic_row(
                len(rows) + 1,
                "skipped",
                paper_reason=reason,
                original_size_status="partial_size" if i < 15 else "full_size",
                disposition="inconclusive",
            )
        )
    for cutoff in (90, 91):
        data = report.summarize(rows[:cutoff], page=2, paper=True)
        paper = data["paper"]
        d = paper["diagnostics"]
        t = d["total"]
        assert (paper["run_filled"], paper["run_attempts"]) == (5, 30)
        assert (t["paper_partial"], t["paper_duplicate"]) == (15, cutoff - 45)
        assert (t["exchange"], t["sportsbook"], t["both"], t["verified"]) == (
            18,
            23,
            13,
            5,
        )
        assert (
            t["conclusive"],
            t["economic_rejection"],
            t["incomplete_verification"],
            t["both_unconfirmed"],
        ) == (15, 10, 15, 2)
        assert d["failures"]["sportsbook"] == {"sgo_ordinary_busy": 7}
        assert d["failures"]["exchange"] == {
            "capacity_unavailable": 10,
            "price_moved": 2,
        }
        assert d["groups"]["venue"]["kalshi"]["both"] == 10
        assert d["groups"]["venue"]["polymarket_us"]["both"] == 3
    filters = {"paper_outcome": "incomplete_verification", "venue": "polymarket_us"}
    filtered = report.summarize(rows, paper=True, filters=filters)
    assert filtered["paper"]["run_attempts"] == 30
    assert filtered["selected"] == 11
    with TextIOWrapper(report._export(rows, filters, paper=True)) as src:
        matched = list(csv.DictReader(src))
    assert [r["id"] for r in matched] == [r["id"] for r in filtered["rows"]]
    assert all(r["paper_outcome"] == "incomplete_verification" for r in matched)
    assert not report.summarize([], paper=True)["paper"]["diagnostics"]["total"]


def test_timing_depth_failure_after_a_pass_and_missing_records_stay_separate():
    declined = dict(
        disposition="inconclusive",
        sportsbook_status="unverified",
        sportsbook_reason="sgo_ordinary_busy",
        exchange_disposition="insufficient_depth",
        sufficient_depth=False,
        checked_size_status="partial_size",
    )
    rows = [
        diagnostic_row(1, **declined),
        diagnostic_row(2, **declined, exchange_timely=False),
        diagnostic_row(3, **dict(declined, checked_size_status="unknown")),
        diagnostic_row(4, **dict(declined, checked_receipt=None)),
        diagnostic_row(5, "unfilled", paper_reason="price_moved"),
        diagnostic_row(6, "checking"),
        diagnostic_row(7, "waiting", disposition="pending"),
        diagnostic_row(8, "missing"),
    ]
    data = report.summarize(rows, paper=True)["paper"]
    assert data["run_attempts"] == 7
    d = data["diagnostics"]
    t = d["total"]
    assert (t["missing"], t["verification_pending"], t["execution_pending"]) == (
        1,
        1,
        1,
    )
    assert (t["economic_rejection"], t["incomplete_verification"]) == (1, 3)
    assert (t["verified"], t["execution_failed"], t["conclusive"]) == (2, 1, 3)
    assert d["failures"]["execution"] == {"price_moved": 1}


def test_operating_date_preserves_attempt_cohort_and_actual_fill_day():
    row = diagnostic_row(
        1,
        "filled",
        committed_at="2026-12-22T04:59:59Z",
        paper_finished_at="2026-12-22T05:00:01Z",
    )
    gap = dict(started_at="2026-12-22T04:59:58Z", ended_at="2026-12-22T05:00:10Z")
    window = ("2026-12-22T04:00:00Z", "2026-12-23T06:00:00Z", None, [gap])
    days = report.summarize([row], paper=True, window=window)["paper"]["diagnostics"][
        "groups"
    ]["date"]
    assert days["2026-12-21"]["filled"] == days["2026-12-22"]["purchases"] == 1
    assert days["2026-12-21"]["gaps"] == days["2026-12-22"]["gaps"] == 1
    assert days["2026-12-21"]["partial"] and not days["2026-12-22"]["partial"]
    assert days["2026-12-23"]["partial"] and not days["2026-12-23"]["observed"]


def test_verification_cohorts_require_saved_evidence_and_use_terminal_result():
    missing = dict(
        verification="exchange_only",
        exchange_timely=None,
        sportsbook_timely=None,
        timely=None,
        edge_survives=None,
        execution_requested_at="2026-12-21T00:00:00Z",
    )
    moved = dict(
        disposition="price_moved",
        exchange_disposition="price_moved",
        exchange_reason="price_moved",
        price_available=False,
        checked_size_status="above_limit",
    )
    rows = [
        diagnostic_row(1, "filled", **missing),
        diagnostic_row(2, **missing),
        diagnostic_row(3, "filled"),
        diagnostic_row(4, "waiting", **moved),
        diagnostic_row(5, **moved, exchange_timely=False),
        diagnostic_row(6, edge_survives=None),
    ]
    data = report.summarize(rows, paper=True)["paper"]
    assert (data["run_filled"], data["run_attempts"]) == (2, 6)
    d = data["diagnostics"]
    t = d["total"]
    assert (t["both"], t["verified"], t["verified_fills"]) == (2, 1, 1)
    assert not t["execution_sent"] and not t["execution_failed"]
    assert (t["economic_rejection"], t["incomplete_verification"]) == (1, 3)
    assert d["failures"]["exchange"]["price_moved"] == 1
    assert d["failures"]["exchange"]["price_moved_late"] == 1


def test_entry_bands_use_exact_execution_terms_and_the_same_decisive_trades():
    from app.research import verified_portfolio as projected

    assert [
        projected.entry_ev_band(value)
        for value in ("2995/100000", "3/100", ".05", ".10", None)
    ] == ["<3%", "3–<5%", "5–<10%", "10%+", "Unknown"]
    rows = [purchase(3)]
    for i, expected in enumerate((".45", ".50"), 1):
        row = purchase(i, state="loss")
        row.update(
            canonical_game_id=str(i),
            execution_modeled_stake_usd="10",
            execution_modeled_expected_profit_usd=expected,
            execution_modeled_net_ev=str(F(expected) / 10),
            grade_staked_usd="10",
            grade_expected_usd=expected,
            grade_pnl_usd="-10",
            kickoff=None,
        )
        projected.project(row)
        rows.append(row)
    perf = portfolio(rows)["performance"]
    assert perf["count"] == perf["games"] == 2
    assert F(perf["staked_usd"]) == 20
    assert F(perf["expected_usd"]) == F("0.95")
    assert F(perf["pnl_usd"]) == -20
    assert F(perf["difference_usd"]) == F("-20.95")
    assert perf["series"][-1]["pnl_usd"] == perf["pnl_usd"]
    assert list(perf["breakdowns"]["lead"]) == ["Unknown"]
    for key, groups in perf["breakdowns"].items():
        assert sum(g["count"] for g in groups.values()) == 2
        for band, group in groups.items():
            filters = dict(cohort=key, band=band)
            ledger = portfolio(rows, filters=filters)
            assert ledger["performance"]["pnl_usd"] == group["pnl_usd"]
            assert ledger["settled"]["count"] == group["count"]
            assert not ledger["active"]["count"]
            with TextIOWrapper(report._export(rows, filters, paper=True)) as src:
                assert {r["id"] for r in csv.DictReader(src)} == {
                    r["id"] for r in ledger["settled"]["rows"]
                }
