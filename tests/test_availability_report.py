"""Independent denominators, timing samples, and spreadsheet-safe ledger export."""

from datetime import datetime, timedelta, timezone
import csv
from io import TextIOWrapper

from app.research import availability_report as report


def ledger():
    at = datetime(2026, 12, 22, 3, tzinfo=timezone.utc)
    cases = [
        ("confirmed", True, True, True, True),
        ("edge_below_threshold", True, True, False, True),
        ("price_moved", False, False, None, True),
        ("insufficient_depth", True, False, None, True),
        ("inconclusive", None, None, None, True),
        ("late", True, True, True, False),
        ("pending", None, None, None, None),
        ("checking", None, None, None, None),
        ("stopped", None, None, None, None),
        ("interrupted", None, None, None, False),
        ("market_unavailable", None, None, None, True),
    ]
    for i, (state, price, size, edge, timely) in enumerate(cases):
        row = dict.fromkeys(report.COLUMNS)
        row.update(
            id=str(20 - i),
            venue="kalshi" if i < 4 else "polymarket_us",
            game="=EXAMPLE()" if i == 0 else "Toronto at Washington",
            canonical_game_id=str(i % 2),
            selection_id=str(i % 4),
            episode=str(i % 7),
            sport="basketball",
            league="NBA",
            family="spread",
            line="-7/2",
            line_role="alternate",
            original_best_price="1/6" if i == 0 else "5/6",
            original_modeled_net_ev="3/100",
            checked_modeled_net_ev="13/500" if i == 1 else None,
            disposition=state,
            reason=state,
            flags=["sportsbook_moved"] if i == 1 else [],
            price_available=price,
            sufficient_depth=size,
            edge_survives=edge,
            timely=timely,
            committed_at=at.isoformat(),
            kickoff=(at + timedelta(hours=3)).isoformat(),
            dispatch_ms=(i + 1) * 100 if i < 6 else None,
            result_ms=5001 if i == 5 else 140 if i < 5 else None,
        )
        yield row


def test_reconcile_all_attempts_and_independent_conditions():
    report_data = report.summarize(ledger())
    assert (report_data["confirmed"], report_data["total"]) == (1, 11)
    assert report_data["states"] == {state: 1 for state in report.DISPOSITIONS}
    assert report_data["conditions"]["price_available"] == dict(yes=4, no=1, unknown=6)
    assert report_data["conditions"]["sufficient_depth"] == dict(yes=3, no=2, unknown=6)
    assert report_data["conditions"]["edge_survives"] == dict(yes=2, no=1, unknown=8)
    assert report_data["timings"]["dispatch_ms"] == dict(n=6, p50=300, p95=600)
    assert report_data["timings"]["result_ms"] == dict(n=6, p50=140, p95=5001)
    assert report_data["breakdowns"]["odds"]["+200 to +500"] == dict(
        total=1, confirmed=1
    )
    assert report_data["breakdowns"]["odds"]["−500 to −200"] == dict(
        total=10, confirmed=0
    )
    assert (
        report_data["games"],
        report_data["selections"],
        report_data["episodes"],
    ) == (2, 4, 7)


def test_search_does_not_replace_primary_denominator_or_drop_pending():
    subset = dict(venue="kalshi", search="tOrOnTo")
    result = report.summarize(ledger(), filters=subset)
    assert (
        result["total"],
        result["confirmed"],
        result["selected"],
        result["selected_confirmed"],
    ) == (11, 1, 3, 0)
    assert result["flags"] == {"sportsbook_moved": 1}
    with TextIOWrapper(report._export(ledger(), subset)) as src:
        rows = list(csv.DictReader(src))
    assert (
        [r["id"] for r in rows]
        == [r["id"] for r in result["rows"]]
        == ["19", "18", "17"]
    )
    assert (
        rows[0]["checked_modeled_net_ev"] == "13/500"
        and rows[0]["sufficient_depth"] == "True"
    )
    with TextIOWrapper(report._export(ledger(), {})) as src:
        rows = list(csv.DictReader(src))
    assert len(rows) == 11
    assert rows[0]["game"] == "'=EXAMPLE()" and rows[0]["line"] == "-7/2"
    assert rows[6]["disposition"] == "pending" and rows[6]["price_available"] == ""


def test_empty_and_page_boundaries():
    result = report.summarize([])
    assert result["total"] == 0 and result["timings"]["dispatch_ms"] == dict(
        n=0, p50=None, p95=None
    )
    with TextIOWrapper(report._export([], {})) as src:
        assert tuple(csv.DictReader(src).fieldnames) == report.COLUMNS
    result = report.summarize(list(ledger()) * 3, page=2)
    assert result["total"] == 33 and len(result["rows"]) == 8 and not result["has_next"]
