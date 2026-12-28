"""Read-only checkpoint reporting against disposable account windows."""

from datetime import timedelta
from hashlib import sha256
import json

import pytest

from app.collection.sportsgameodds_ledger import ObjectLedger
from app.collection.sportsgameodds_transport import PageResponse
from scripts.sgo_budget_report import report
from tests.test_sportsgameodds_ledger import NOW, usage


def test_meter_reservation_and_settled_multi_game_call_never_double_count(tmp_path):
    path = tmp_path / "ledger"
    ledger = ObjectLedger(path)
    for i, lane in enumerate(
        ("event_refresh", "availability", "monitor", "event_refresh", "availability")
    ):
        at = NOW + timedelta(seconds=i)
        observed = usage(
            at,
            used=10 + min(i, 3) + int(i > 0),
            limit=100000,
            reset=NOW + timedelta(days=10),
        )
        window = ledger.select_account_window(observed, now=at, initialize=True)
        params = dict(oddID="points-home-game-ml-home", limit=2 if i == 0 else 1)
        if i == 2:
            params.update(leagueID="NBA")
        else:
            params.update(eventIDs="secretA,secretB" if not i else "secretA")
        ledger.reserve(
            window,
            str(i),
            objects=params["limit"],
            now=at,
            request=params,
            usage=observed,
            lane=lane,
            category="discovery" if i == 2 else "event_refresh",
            parent_attempt_id="0" if i == 3 else None,
            working_window="hourly" if not i else None,
            working_due_at=at - timedelta(seconds=2) if not i else None,
        )
        if i == 4:
            break
        if i == 3:
            ledger.resolve(
                str(i),
                charged=0,
                evidence="cancelled",
                now=at,
                trace=dict(transport_outcome="not_dispatched"),
            )
            continue
        ledger.record_response(
            str(i), PageResponse(200, b"{}", at.isoformat(), None), dispatched_at=at
        )
        league = {("NBA", "pregame"): 1}
        if not i:
            league["NHL", "pregame"] = 1
        ledger.resolve(
            str(i),
            charged=params["limit"],
            evidence="fixture",
            now=at,
            breakdown=league,
        )
    before = sha256(path.read_bytes()).digest()
    result = report(
        path,
        at=NOW + timedelta(minutes=1),
        since=NOW - timedelta(days=1),
        busy_games=75,
    )
    assert sha256(path.read_bytes()).digest() == before
    assert result["totals"]["requests"] == 3
    assert result["totals"]["unsent"] == 1
    assert result["totals"]["dispatch_unknown"] == 1
    assert result["by_lane"]["retry"]["unsent"] == 1
    assert result["by_lane"]["discovery"]["charged_objects"] == 1
    assert result["by_lane"]["independent"]["requests"] == 1
    assert result["by_lane"]["ordinary"]["charged_objects"] == 2
    assert result["distinct_requested_event_ids"] == 2
    assert result["worst_start_delay_seconds"] == 2
    assert result["due_to_dispatch_seconds"]["hourly"]["p95"] == 2
    assert result["dispatch_to_response_seconds"]["independent"]["count"] == 1
    assert result["by_league_charged_objects"] == {"NBA": 3, "NHL": 1}
    assert (
        result["account"]["held"] == 1
        and result["account"]["accounted_minus_meter"] == 0
    )
    assert result["limits"]["ordinary_upper_bound_before_checkpoint_protection"] == 0
    assert result["forecast"]["busy"]["objects_per_day"] == pytest.approx(
        3152, abs=0.01
    )
    assert "secretA" not in json.dumps(result) and window not in json.dumps(result)


def test_checkpoint_requires_timezone_and_existing_ledger(tmp_path):
    path = tmp_path / "missing"
    with pytest.raises(ValueError, match="timezone"):
        report(path, at=NOW, since=NOW.replace(tzinfo=None), busy_games=75)
    with pytest.raises(ValueError, match="interval"):
        report(path, at=NOW, since=NOW, busy_games=75)
    assert not path.exists()
