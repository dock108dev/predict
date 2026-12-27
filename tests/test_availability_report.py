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
            verification="exchange_only",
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


def test_percentages_follow_saved_rule_and_preserve_exact_evidence():
    row = dict(
        next(ledger()),
        original_modeled_net_ev="599/20000",
        checked_modeled_net_ev="0.029949",
        original_fair_ev="-599/20000",
    )
    report._display_ev(row)
    assert row["original_modeled_net_ev_pct"] is None
    row.update(verification="combined")
    report._display_ev(row)
    assert row["original_modeled_net_ev_pct"] == "3.00"
    assert row["checked_modeled_net_ev_pct"] == "2.99"
    assert row["original_fair_ev_pct"] == "-3.00"
    assert row["original_modeled_net_ev"] == "599/20000"
    assert row["checked_modeled_net_ev"] == "0.029949"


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


def test_mixed_checks_count_shared_requests_once_and_keep_unknowns():
    earlier = next(ledger())
    fresh = dict(
        earlier,
        verification="combined",
        exchange_disposition="confirmed",
        exchange_timely=True,
        sportsbook_status="confirmed",
        sportsbook_timely=True,
        sportsbook_price_change="unchanged",
        sportsbook_credits=1,
        sportsbook_request_id="shared",
    )
    rows = [
        earlier,
        fresh,
        dict(
            fresh,
            disposition="price_moved",
            venue="polymarket_us",
            exchange_disposition="price_moved",
        ),
        dict(
            fresh,
            disposition="late",
            sportsbook_status="late",
            sportsbook_timely=False,
            sportsbook_request_id="slow",
            sportsbook_credits=None,
        ),
        dict(
            fresh,
            disposition="interrupted",
            sportsbook_status="unverified",
            sportsbook_reason="source_paused",
            sportsbook_request_id=None,
            sportsbook_credits=0,
            sportsbook_timely=None,
        ),
    ]
    result = report.summarize(rows)
    assert result["rules"] == dict(
        combined=dict(total=4, confirmed=1), exchange_only=dict(total=1, confirmed=1)
    )
    assert result["selected_combined"] == dict(
        total=4,
        confirmed=1,
        exchange=3,
        sportsbook=2,
        requests=2,
        known_credits=1,
        unknown_charges=1,
    )
    assert result["selection_groups"][0]["rules"]["combined"] == dict(
        count=4, confirmed=1
    )
    matched = report.summarize(
        rows, filters={"verification": "combined", "search": "source paused"}
    )
    assert matched["selected"] == 1 and matched["rules"] == result["rules"]
    assert matched["selected_combined"]["requests"] == 0


def test_empty_and_page_boundaries():
    result = report.summarize([])
    assert result["total"] == 0 and result["timings"]["dispatch_ms"] == dict(
        n=0, p50=None, p95=None
    )
    with TextIOWrapper(report._export([], {})) as src:
        assert tuple(csv.DictReader(src).fieldnames) == report.COLUMNS
    result = report.summarize(list(ledger()) * 3, page=2)
    assert result["total"] == 33 and len(result["rows"]) == 8 and not result["has_next"]


def test_local_cooldown_search_and_export_keep_original_transport_unknown():
    original = list(ledger())[4]
    limited = dict(
        original,
        reason="local_cooldown",
        stage="book",
        cooldown_consumer="dashboard",
        cooldown_status=429,
        cooldown_retry_after="=EXAMPLE()",
    )
    records = [limited, dict(original, id="1", reason="rate_limited")]
    filters = {"search": "Local cooldown"}
    data = report.summarize(records, filters=filters)
    assert (data["total"], data["selected"]) == (2, 1)
    assert data["timings"]["upstream_ms"]["n"] == 0
    assert data["conditions"]["price_available"]["unknown"] == 1
    with TextIOWrapper(report._export(records, filters)) as src:
        (row,) = csv.DictReader(src)
    assert row["stage"] == "book" and row["cooldown_status"] == "429"
    assert row["sent_at"] == row["response_at"] == ""
    assert row["cooldown_retry_after"] == "'=EXAMPLE()"


def test_exact_selection_identity_across_contracts_venues_and_game_aliases():
    common = dict(
        next(ledger()),
        game="Team A at Team B",
        canonical_game_id="game-1",
        period="full_game",
        side="home",
        selection_label="Team B",
        line="-17/2",
        change_reason="initial",
        selection_id="home-yes",
    )
    rows = [
        common,
        dict(common, selection_id="away-no", line="-8.5", native_side="no"),
        dict(
            common,
            game="Team A at B",
            selection_id="long",
            venue="polymarket_us",
            disposition="price_moved",
            line="-8.50",
            original_modeled_net_ev="1/10",
        ),
        dict(common, line="8.5"),
        dict(common, side="away"),
        dict(common, canonical_game_id="game-2"),
        dict(common, period="first_half"),
        dict(common, family="total", side="over", line="281/2"),
        dict(common, family="total", side="over", line="140.5"),
        dict(common, family="total", side="under", line="140.5"),
        dict(common, family="total", side="over", line="141.5"),
        dict(common, family="moneyline", line=None),
        dict(common, family="moneyline", line="0", selection_id="opposing-no"),
    ]
    data = report.summarize(rows)
    assert (data["unique_selections"], data["selected"]) == (9, 13)
    spread, *others = data["selection_groups"]
    assert spread["venues"] == {
        "kalshi": {"count": 2, "confirmed": 2},
        "polymarket_us": {"count": 1, "confirmed": 0},
    }
    assert spread["high"] == "1/10" and spread["high_venue"] == "polymarket_us"
    assert [s["count"] for s in others] == [1, 1, 1, 1, 2, 1, 1, 2]
    assert (
        report.summarize(rows, filters={"venue": "polymarket_us"})[
            "confirmed_selections"
        ]
        == 0
    )


def test_group_before_pagination_and_history_does_not_invent_dip_times():
    template = dict(
        next(ledger()),
        game="A at B",
        family="moneyline",
        side="home",
        selection_label="B",
        change_reason="quantity",
        line=None,
        period="full_game",
    )
    rows = [
        dict(
            template,
            id=str(i),
            original_best_level_quantity=str(i),
            committed_at=f"2026-12-22T04:00:{i:02}+00:00",
        )
        for i in range(40, 0, -1)
    ]
    rows[0].update(selection_id="other", change_reason="initial")
    rows[1].update(change_reason="reentry:outside_rule")
    rows[-1].update(change_reason="initial")
    rows[14].update(original_modeled_net_ev="1/10")
    rows[15].update(original_modeled_net_ev="0.10")
    rows[33].update(
        change_reason="reentry:outside_rule",
        below_threshold_at="2026-12-22T04:00:06.5+00:00",
        detected_at=rows[33]["committed_at"],
    )
    # Separate the first and last events of the same selection with a page of other picks.
    extra = [
        dict(template, canonical_game_id=f"other-{i}", id=str(i + 100))
        for i in range(25)
    ]
    records = rows[:2] + extra + rows[2:]
    data = report.summarize(records)
    assert data["has_more_selections"] and data["unique_selections"] == 26
    assert len(data["selection_groups"]) == 25
    pick = data["selection_groups"][0]
    assert pick["count"] == 40 and pick["changes"] == dict(
        initial=2, quantity=36, reentry=2, measured_returns=1
    )
    assert pick["high_at"] == rows[15]["committed_at"]
    assert len(pick["returns"]) == 1 and pick["returns"][0]["id"] == "7"
    page2 = report.summarize(records, page=2)
    assert [s["count"] for s in page2["selection_groups"]] == [1]
    assert not page2["has_more_selections"]
    first = report.history(records, pick["key"], page=1, filters={})
    last = report.history(records, pick["key"], page=2, filters={})
    assert first["has_next"] and not last["has_next"]
    assert "previous" not in first["rows"][0]
    assert first["rows"][-1]["previous"]["best_level_quantity"] == "15"
    assert [s["id"] for s in first["rows"] + last["rows"]] == [
        str(i) for i in range(40, 0, -1)
    ]


def test_displayed_label_search_includes_signed_decimals_and_total_direction():
    row = dict(next(ledger()), selection_label="Team B", line="-17/2")
    for query in ("Team B −8.5", "-8.5", "-17/2"):
        assert report.summarize([row], filters={"search": query})["selected"] == 1
    assert report._matches(
        dict(row, family="moneyline", line=None), {"search": "Team B ML"}
    )
    total = dict(row, family="total", selection_label="Over", line="281/2")
    assert report._matches(total, {"search": "o140.5"})
    assert not report._matches(total, {"search": "u140.5"})


def test_refusal_wait_unknown_and_execution_reconcile_with_export():
    import json
    from app.research import exchange_checks

    rows = []
    sent = dict(
        status=429,
        requested_at="2026-12-23T00:00:00Z",
        url="https://example.invalid/markets/orderbooks?private=secret",
        retry_after="10",
    )
    for index, attempts in enumerate(
        ([sent], [sent], [], [dict(sent, status=200)], None)
    ):
        row = dict(next(ledger()), id=str(index), first_full_pick=index in (0, 2))
        exchange_checks.project(
            row, "verification", "rate_limited", attempts, None, None
        )
        rows.append(row)
    exchange_checks.project(
        rows[-1], "execution", "local_cooldown", [], None, dict(receipt_id="trigger")
    )
    traffic = report.summarize(rows)["exchange_traffic"]["kalshi"]
    assert traffic["unique_429"] == 1 and traffic["http_429"] == 2
    assert traffic["cooldown"] == 3 and traffic["unknown_origin"] == 2
    assert traffic["unknown_rate_limit"] == 1 and traffic["affected_first"] == 2
    with TextIOWrapper(report._export(rows, {})) as src:
        exported = list(csv.DictReader(src))
    assert "private" not in str(exported)
    assert json.loads(exported[0]["verification_requests"])[0]["endpoint"] == "book"
    assert exported[2]["verification_requests"] == "[]"
    assert exported[-1]["verification_requests"] == ""
    assert exported[-1]["execution_cooldown_receipt_id"] == "trigger"


def test_local_hour_limits_record_binding_constraints_without_charging():
    from app.collection.availability_worker import _ordinary_reserve
    from app.collection.dashboard_pmus import DOCUMENT_BYTES

    budget = dict(request_limit=100, byte_limit=10 * DOCUMENT_BYTES)
    for requests, used, reserved, limits in [
        (100, 10, 0, ["request_limit", "byte_limit"]),
        (99, 0, 0, ["protected_requests"]),
        (0, 9, 1, ["outstanding_reservations"]),
        (0, 9, 0, ["protected_bytes"]),
        (0, 8, 0, []),
    ]:
        window = dict(
            until=100,
            requests=requests,
            bytes=used * DOCUMENT_BYTES,
            reserved=reserved * DOCUMENT_BYTES,
        )
        before = window.copy()
        evidence = {}
        assert _ordinary_reserve(
            window, budget, 3, 99, DOCUMENT_BYTES, evidence=evidence
        ) == (not limits)
        assert evidence.get("limits", []) == limits
        assert window == before
        assert _ordinary_reserve(window, budget, 3, 100, DOCUMENT_BYTES)


def test_saved_deadline_after_success_preserves_direct_refusals_and_sportsbook_origin():
    from app.research.exchange_checks import project

    for phase, facts, expected in (
        ("verification", dict(reason="exchange_late"), "deadline"),
        ("verification", dict(exchange_timely=False), "deadline"),
        ("verification", dict(reason="sportsbook_late", exchange_timely=True), None),
        ("execution", dict(paper_reason="execution_expired"), "deadline"),
    ):
        row = dict(facts)
        project(row, phase, "confirmed", [{"status": 200}], None, None)
        assert row[phase + "_cause"] == expected
        project(row, phase, "exchange_rate_limited", [{"status": 429}], None, None)
        assert row[phase + "_cause"] == "http_429"
    row = {"paper_reason": "execution_expired"}
    project(row, "execution", None, [], None, None)
    assert row["execution_cause"] == "deadline" and not row["execution_requests"]


def test_main_sportsbook_delay_uses_the_original_cutoff_and_actual_request():
    at = datetime(2026, 12, 27, 23, tzinfo=timezone.utc)
    def after(seconds):
        return (at + timedelta(seconds=seconds)).isoformat()

    row = dict(main_classification={"role": "alternate"}, committed_at=at, quote_deadline=after(-2),
               sportsbook_timely=False, sportsbook_credits=0, sportsbook_request_id=None,
               sportsbook_requested_at=None, sportsbook_received_at=None, sportsbook_persisted_at=after(.1))
    delay = report._sportsbook_delay
    assert delay(row) == "expired_before_dispatch"
    assert delay(dict(row, sportsbook_credits=None)) is None
    row.update(quote_deadline=after(30), sportsbook_request_id="one", sportsbook_credits=1,
               sportsbook_requested_at=after(1.615), sportsbook_received_at=after(1.827),
               sportsbook_persisted_at=after(5.754))
    assert delay(row) == "sportsbook_saved_late"
    assert delay(dict(row, sportsbook_received_at=after(5))) == "sportsbook_saved_late"
    assert delay(dict(row, sportsbook_received_at=after(5.000001))) == "sportsbook_response_late"
    assert delay(dict(row, quote_deadline=after(1.827))) == "sportsbook_response_late"
    assert delay(dict(row, quote_deadline=after(1.615))) == "sportsbook_dispatch_late"
    assert delay(dict(row, sportsbook_received_at=None)) is None
    assert delay(dict(row, sportsbook_timely=True)) is None
    assert delay(dict(row, main_classification=None)) is None
