"""Offline verified-paper reporting from synthetic CSV-shaped records."""

import csv
import json
import sys
from fractions import Fraction as F

import pytest

from app.storage.verified_paper import selection_key
from scripts import weekly_paper as weekly
from scripts.weekly_paper_view import render


START = "2026-03-07T14:00:00Z"
END = "2026-03-09T15:00:00Z"


def context(*rows):
    return dict(
        run=dict(
            id="run",
            settings=dict(paper_policy="first-full-v1"),
            started_at=START,
            stopped_at=None,
        ),
        as_of=END,
        through=max((r["id"] for r in rows), default=None),
        total=len(rows),
        gaps=[],
    )


def trade(i=1, state="win", game="A"):
    decisive = state in ("win", "loss")
    settled = state in ("win", "loss", "push", "void")
    row = dict(
        id=str(i),
        run_id="run",
        venue="kalshi",
        game=game,
        canonical_game_id=game,
        league="NBA",
        sport="basketball",
        family="spread",
        period="full_game",
        selection_label="Away",
        side="away",
        line=str(-(2 * i + 1)) + "/2",
        line_role="unknown",
        sportsbook_line_role="alternate",
        original_size_status="full_size",
        original_best_price=".20",
        original_modeled_net_ev="1/12",
        checked_modeled_net_ev="1/12",
        detected_at=START,
        exchange_sent_at=START,
        sportsbook_requested_at=START,
        paper_status="filled",
        paper_reason="filled",
        paper_finished_at="2026-03-07T14:00:03Z",
        kickoff="2026-03-07T21:00:00Z",
        execution_receipt="receipt",
        execution_modeled_native_quantity="32",
        execution_modeled_average_price=".2",
        execution_modeled_purchase_usd="6.4",
        execution_modeled_stake_usd="7",
        execution_modeled_fee_usd=".6",
        execution_modeled_win_profit_usd="25",
        execution_modeled_expected_profit_usd="1",
        execution_modeled_net_ev="1/7",
        execution_size_status="full_size",
        execution_fair_probability="1/4",
        grade_state=state,
        grade_outcome_id="old" if settled else "",
        grade_reason="",
        grade_result_head_id="old" if settled else "",
        grade_home_score="90" if settled else "",
        grade_away_score="102" if settled else "",
        grade_observed_at="2026-03-08T03:00:00Z" if settled else "",
        grade_staked_usd="7" if decisive else "",
        grade_expected_usd="1" if decisive else "",
        grade_pnl_usd={"win": "25", "loss": "-7"}.get(state, ""),
    )
    row["paper_pick"] = selection_key(row)
    return row


@pytest.mark.parametrize("state", ["pending", "unresolved", "push", "void"])
def test_zero_comparable_grades(state):
    row = trade(state=state)
    report = weekly.evaluate([row], context(row))
    assert report["states"][state] == 1
    assert report["settled"]["count"] == int(state in ("push", "void"))
    assert (
        report["total"]["expected"]
        is report["total"]["actual"]
        is report["drawdown"]
        is None
    )
    assert "No matching wins or losses" in render(report)


def test_corrected_score_replaces_result_without_doubling_and_checks_snapshot():
    before = trade()
    after = dict(
        trade(state="loss"),
        grade_result_head_id="next",
        grade_outcome_id="next",
        grade_home_score="110",
    )
    report = weekly.evaluate([after], context(after), [before])
    assert report["total"]["actual"] == -7 and report["total"]["expected"] == 1
    assert report["changes"][0]["prior"]["grade_pnl_usd"] == "25"
    assert report["changes"][0]["current"]["grade_pnl_usd"] == "-7"
    assert report["total"]["matched"] == 1 and report["drawdown"] == 7
    assert before["grade_state"] == "win"
    with pytest.raises(ValueError, match="correction after"):
        weekly.evaluate(
            [dict(after, grade_observed_at="2026-03-10T00:00:00Z")], context(after)
        )
    with pytest.raises(ValueError, match="prior execution"):
        weekly.evaluate(
            [after], context(after), [dict(before, execution_receipt="other")]
        )


def test_same_game_cluster_and_two_drawdown_orders():
    rows = [
        trade(3, "loss"),
        trade(1, "win", "B"),
        trade(2, "loss"),
        trade(4, "pending", "C"),
    ]
    report = weekly.evaluate(rows, context(*rows))
    assert [r["id"] for r in report["trades"]] == ["1", "2", "3", "4"]
    assert report["total"]["stake"] == 21 and report["total"]["games"] == 2
    assert report["total"]["actual_roi"] == F(11, 21)
    assert report["total"]["expected_wins"] == F(3, 4)
    assert report["total"]["brier"] == F(11, 48)
    assert report["total"]["expected"] == 3
    assert report["drawdown"] == 14 and report["grade_drawdown"] == 0
    assert report["trades"][-1]["cumulative_actual"] is None
    assert report["trades"][-2]["cumulative_actual"] == 11
    assert not report["by_day"]
    assert report["by_game"][0]["omit"] == "B"
    assert report["by_game"][1]["remaining"]["actual"] == 25
    assert report["breakdowns"]["calibration"]["20–<30%"]["win_rate"] == F(1, 3)


def test_gap_union_across_short_day_and_no_fills():
    meta = context()
    meta["gaps"] = [
        dict(
            venue=venue,
            reason="offline",
            started_at="2026-03-08T05:00:00Z",
            ended_at="2026-03-09T04:00:00Z",
        )
        for venue in ("all", "kalshi")
    ]
    report = weekly.evaluate([], meta)
    assert [d["fills"] for d in report["days"]] == [0, 0, 0]
    assert [d["partial"] for d in report["days"]] == [True, False, True]
    assert [d["gap_seconds"] for d in report["days"]] == [0, 23 * 3600, 0]
    assert "Full day · Gaps" in render(report)
    assert len(weekly.evaluate([], dict(meta, as_of=START, gaps=[]))["days"]) == 1


def test_missing_is_distinct_from_repeat_failed_check_and_partial_size():
    base = trade()
    quote = dict(base, paper_pick="", paper_status="skipped")
    partial = dict(quote, id="2", original_size_status="partial_size")
    repeat = dict(quote, id="3", line="-1.5")
    missed = dict(quote, id="4", paper_status="missing", line="-4.5")
    no_send = dict(
        trade(5),
        paper_status="abstained",
        paper_reason="capacity_unavailable",
        exchange_sent_at="",
        sportsbook_requested_at="",
    )
    rows = [base, partial, repeat, missed, no_send]
    report = weekly.evaluate(rows, context(*rows))
    assert report["coverage"] == {
        "First attempt": 2,
        "Partial": 1,
        "Repeat": 1,
        "Missing first attempt": 1,
    }
    assert report["dispatch"] == {"Both": 1, "Neither": 1}
    assert report["neither"] == ["5"]
    assert report["total"]["matched"] == 1
    with pytest.raises(ValueError, match="first attempt"):
        weekly.evaluate([base, dict(base, id="2")], context(base, partial))


def test_rejects_wrong_window_or_financial_terms_and_abstains_on_bad_grades():
    row = trade()
    for field, value in (("run_id", "other"), ("execution_modeled_fee_usd", "0")):
        with pytest.raises(ValueError):
            weekly.evaluate([{**row, field: value}], context(row))
    with pytest.raises(ValueError, match="unfiltered"):
        weekly.evaluate([], context(row))
    with pytest.raises(ValueError, match="duplicate observation"):
        weekly.evaluate([row, row], context(row, row))
    for field, value in (
        ("grade_outcome_id", ""),
        ("grade_home_score", ""),
        ("grade_pnl_usd", "0"),
    ):
        report = weekly.evaluate([{**row, field: value}], context(row))
        assert report["states"] == {"unresolved": 1}
        assert report["total"]["matched"] == 0
    report = weekly.evaluate([row], context(row))
    with pytest.raises(ValueError, match="Performance"):
        weekly.evaluate(
            [row],
            dict(
                context(row),
                paper={"portfolio": {"active": dict(report["active"], count=1)}},
            ),
        )


def test_local_report_escapes_text_and_refuses_to_overwrite(tmp_path, monkeypatch):
    row = trade(game="<b>untrusted</b>")
    export = tmp_path / "all.csv"
    with export.open("w", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=row)
        writer.writeheader()
        writer.writerow(row)
    meta = tmp_path / "context.json"
    meta.write_text(json.dumps(context(row)))
    dst = tmp_path / "out"
    monkeypatch.setattr(sys, "argv", ["weekly", str(export), str(meta), str(dst)])
    weekly.main()
    page = (dst / "index.html").read_text()
    assert "&lt;b&gt;untrusted&lt;/b&gt;" in page and "<b>untrusted</b>" not in page
    assert "Cumulative values" in page and page.count("<polyline") == 2
    assert (
        json.loads((dst / "report.json").read_text())["total"]["expected_roi"] == "1/7"
    )
    with pytest.raises(FileExistsError):
        weekly.main()


def test_week_window_and_day_sensitivity_include_zero_dates():
    before = trade()
    after = dict(
        trade(2, "loss", "B"),
        detected_at="2026-03-16T15:00:00Z",
        paper_finished_at="2026-03-16T15:00:04Z",
        kickoff="2026-03-16T16:00:00Z",
        grade_observed_at="2026-03-16T20:00:00Z",
    )
    meta = dict(context(before, after), as_of="2026-03-16T21:00:00Z")
    report = weekly.evaluate([before, after], meta)
    assert len(report["days"]) == 10
    assert report["total"]["fills"] == 2 and report["last_week"]["fills"] == 1
    assert report["by_day"][0]["omit"] == "2026-03-07"
    assert report["by_day"][0]["remaining"]["actual"] == -7


def test_original_export_keeps_its_values_and_excludes_outside_games_and_incomplete_zero():
    from copy import deepcopy
    from scripts.weekly_paper_view import main_section

    def game(phase, peak, gaps):
        window = dict(max_qualifying=peak, eligible=True, gaps=gaps)
        return dict(windows={phase: window}, attempts=0, max_qualifying=peak)

    measurements = dict(observed=4, zero=2, one=1, unknown=1, multiple=0, games=[
        game("main", 0, 1), game("both", 0, 0), game("early", None, 1), game("both", 1, 1),
    ])
    frozen = deepcopy(measurements)
    html = main_section(dict(exposure=dict(active_usd=0, peak_usd=0, peak_at=None),
                             measurements=measurements, decisions=[]))
    assert "4 games observed · 3 sampled in a purchase window" in html
    assert ('<th scope="row">legacy</th><td>3</td><td>1</td><td>1</td><td>0</td>'
            '<td>1</td><td>1</td><td>1</td>') in html
    assert measurements == frozen
