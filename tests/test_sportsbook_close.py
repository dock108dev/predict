"""Closing EV uses frozen fills, independently retained pairs and no provider."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from fractions import Fraction as F
import json

import pytest

from app.comparison import current_pregame, net_win
from app.research import sportsbook_close as close, closing_receipts as receipts
from app.storage.store import stamp
from scripts import weekly_paper, weekly_paper_view
from tests.test_availability_sportsbook import AT, body, detection, fresh_page, recheck
from tests.test_weekly_paper import context, trade, END


def price_pair(venue, odds, time, line):
    return [
        dict(
            venue=venue,
            side=side,
            odd_id=side,
            opposing_odd_id=other,
            price_american=str(price),
            line=str(strike),
            alternate=True,
            settlement="unverified",
            available=True,
            source_at=time,
        )
        for side, other, strike, price in (
            ("away", "home", line, odds),
            ("home", "away", -line, -odds),
        )
    ]


def fixture(i=1, state="win"):
    row = trade(i, state=state)
    row.update(
        execution_fee_revision="revision",
        execution_version=net_win.VERSION,
        market_id="market",
        outcome_id="outcome",
        native_side="yes",
    )
    native = dict(
        provider=row["venue"],
        native_event_id="native",
        native_market_id="market",
        native_outcome_id="outcome",
        native_side="yes",
    )
    start = row["kickoff"]
    line = F(row["line"])
    at = (stamp(start) - timedelta(minutes=5)).isoformat()
    books = ["fanduel", "draftkings"]
    teams = {"home": "A", "away": "B"}
    entry = [q for b in books for q in price_pair(b, 300, row["detected_at"], line)]
    quotes = price_pair(books[0], 350, at, line) + price_pair(books[1], 400, at, line)
    frame = dict(
        received_at=at,
        parsed_at=at,
        receipt="receipt",
        event_id="event",
        teams=teams,
        league="NBA",
        starts_at=start,
        phase="pregame",
        status={},
        alternates=True,
        quotes=quotes,
    )
    proof = dict(
        id=row["id"],
        native=native,
        fee_revision="revision",
        execution_receipt=row["execution_receipt"],
        event_id="event",
        game_id=row["canonical_game_id"],
        venue=row["venue"],
        teams=teams,
        starts_at=start,
        cutoff=start,
        finished=row["paper_finished_at"],
        same_schedule=True,
        entry={b: "0.25" for b in books},
        entry_prices=entry,
        entry_received=row["detected_at"],
        frames=[frame],
        contract=dict(
            league="NBA",
            family="spread",
            period="full_game",
            selected_side="away",
            signed_line=str(line),
            starts_at=start,
        ),
        policy=current_pregame.REFERENCE_POLICY,
        calculation=net_win.VERSION,
        quantity="32",
        price=".2",
        fee=".6",
        cash=dict(win="25", loss="-7", expected="1", cost="7"),
    )
    proof["contract"]["contract_id"] = close.contract_id(
        dict(quote=dict(venue=row["venue"], source=native))
    )
    proof["entry"] = close._select(proof, entry, row["detected_at"])[
        "candidate_probabilities"
    ]
    return row, proof, frame


def test_wyoming_frozen_example_and_three_independent_flags():
    stake = F("6.6951")
    cash = dict(
        win=F("31.70") - stake,
        loss=-stake,
        cost=stake,
        expected=F(145, 661) * F("31.70") - stake,
    )
    result = close.reprice(cash, F(".23"))
    assert round(F(result["close_pct"]), 2) == F("8.90")
    assert round(F(result["change_pp"]), 2) == F("5.04")
    assert F(result["expected_exact"]) == F(".5959")
    assert round(cash["expected"] / stake * 100, 2) == F("3.86")
    example = dict(win=F(100), loss=-F(100), cost=F(100), expected=F(6))
    decline = close.reprice(example, F(".51"))
    assert F(decline["change_pp"]) == -4 and F(decline["close_pct"]) == 2
    assert decline["positive"] and not decline["improved"] and not decline["threshold"]
    assert close.reprice(example, F(".514975"))["threshold"]
    assert not close.reprice(example, F(".514974"))["threshold"]


def test_entry_reconstructed_from_execution_never_detection():
    frozen = detection()
    execution = recheck(fresh_page(), frozen=frozen)
    fill = dict(
        id=1,
        link=frozen["game_link"],
        record=frozen["record"],
        execution=execution,
        event=None,
        same_schedule=False,
        finished_at=AT,
    )
    proof = receipts.freeze(fill)
    assert proof["entry"] == execution["reference"]["candidate_probabilities"]
    assert not proof["same_schedule"]
    execution["reference"]["required_input_prices"][0]["price_american"] = "-900"
    with pytest.raises(ValueError, match="entry is not reproducible"):
        receipts.freeze(fill)


@pytest.mark.parametrize(
    "change,status",
    [
        (dict(phase="live"), "timing"),
        (dict(status=dict(postponed=True)), "timing"),
        (dict(status=dict(started=True)), "timing"),
        (dict(teams={"home": "B", "away": "A"}), "timing"),
        (dict(event_id="other"), "timing"),
        (dict(starts_at=END), "timing"),
        (dict(parsed_at=END), "timing"),
        (dict(previous_start=[END]), "timing"),
        (dict(quotes=[]), "missing_line"),
        (dict(error="rejected"), "rejected"),
    ],
)
def test_never_resurrect_older_frame(change, status):
    row, proof, frame = fixture()
    later = (stamp(row["kickoff"]) - timedelta(seconds=1)).isoformat()
    newer = dict(frame, received_at=later, parsed_at=later)
    newer.update(change)
    proof["frames"].append(newer)
    item = close.trade(row, proof, END)
    assert item["status"] == status and item["close_pct"] is None


def test_source_horizon_last_moment_and_no_cross_receipt_pairs():
    row, proof, frame = fixture()
    for q in frame["quotes"]:
        q["source_at"] = (stamp(row["kickoff"]) - timedelta(minutes=15)).isoformat()
    assert close.trade(row, proof, END)["age_seconds"] == 900
    frame["quotes"][0]["source_at"] = (
        stamp(row["kickoff"]) - timedelta(seconds=900, microseconds=1)
    ).isoformat()
    assert close.trade(row, proof, END)["status"] == "stale"
    frame["quotes"][0]["source_at"] = row["kickoff"]
    assert close.trade(row, proof, END)["status"] == "timing"
    frame["received_at"] = row["kickoff"]
    assert close.trade(row, proof, END)["close_pct"] is None
    row, proof, frame = fixture()
    at = (stamp(row["kickoff"]) - timedelta(seconds=1)).isoformat()
    later = dict(frame, received_at=at, parsed_at=at, quotes=frame["quotes"][2:])
    frame["quotes"] = frame["quotes"][:2]
    proof["frames"].append(later)
    assert close.trade(row, proof, END)["status"] == "insufficient_books"


def test_contributors_withdrawal_and_immutable_prices():
    row, proof, frame = fixture()
    at = frame["received_at"]
    first = close.trade(row, proof, END)
    assert first["status"] == "available" and first["probability_exact"] == "1/5"
    assert first["book"] == "draftkings" and first["age_seconds"] == 300
    assert not first["books_changed"] and F(first["common_book_change_pp"]) == -5
    frame["quotes"][0]["available"] = False
    assert close.trade(row, proof, END)["status"] == "insufficient_books"
    frame["quotes"] += price_pair("caesars", 500, at, F(row["line"]))
    item = close.trade(row, proof, END)
    assert item["book"] == "caesars" and item["books_changed"]
    assert item["common_book_change_pp"] is None
    frame["quotes"][2]["opposing_odd_id"] = "unrelated"
    assert close.trade(row, proof, END)["status"] == "insufficient_books"
    row["execution_modeled_fee_usd"] = "0"
    assert close.trade(row, proof, END)["status"] == "invalid_terms"


def test_discovery_does_not_invalidate_unrequested_alternate_but_rejection_does():
    row, proof, frame = fixture()
    later = (stamp(row["kickoff"]) - timedelta(seconds=10)).isoformat()
    proof["frames"].append(
        dict(frame, received_at=later, parsed_at=later, quotes=[], alternates=False)
    )
    assert close.trade(row, proof, END)["status"] == "available"
    trace = dict(
        response_at=stamp(later).timestamp(),
        reservation_id="failed",
        query=json.dumps(dict(eventIDs="event")),
    )
    proof["frames"] += list(receipts._frames(None, {}, [trace], proof))
    assert close.trade(row, proof, END)["status"] == "rejected"


def test_wrong_signed_strike_or_settlement_and_source_regression():
    row, proof, frame = fixture()
    frame["quotes"][0]["line"] = str(-F(row["line"]))
    assert close.trade(row, proof, END)["status"] == "invalid_terms"
    row, proof, frame = fixture()
    frame["quotes"][1]["settlement"] = "different"
    assert close.trade(row, proof, END)["status"] == "invalid_terms"
    row, proof, frame = fixture()
    later = (stamp(row["kickoff"]) - timedelta(seconds=1)).isoformat()
    newer = dict(deepcopy(frame), received_at=later, parsed_at=later)
    newer["quotes"][1]["price_american"] = "-700"
    proof["frames"].append(newer)
    assert close.trade(row, proof, END)["status"] == "timing"


def test_original_body_main_move_retains_alternate_and_checks_digest(
    monkeypatch, tmp_path
):
    raw = body()
    page = fresh_page()
    scope = dict(
        bookmakerID="fanduel,draftkings,betmgm,caesars",
        includeAltLines=True,
        includeOpposingOdds=True,
    )
    meta = dict(
        receipt_sha256=page.receipt_sha256,
        received_at=AT.isoformat(),
        request_scope=scope,
        id="original",
    )
    monkeypatch.setattr(
        receipts.original_receipts, "read", lambda identity, root: (meta, raw)
    )

    def read(line, digest=page.receipt_sha256):
        return receipts._read_page(
            tmp_path,
            "original",
            digest,
            AT.isoformat(),
            json.dumps(scope),
            "game",
            "total",
            "over",
            F(line),
        )

    assert all(q["alternate"] for q in read("7.5")["quotes"])
    assert len(read("7.5")["quotes"]) == 4
    assert not any(q["alternate"] for q in read("8.5")["quotes"])
    assert read("7")["quotes"] == []
    with pytest.raises(ValueError, match="receipt identity"):
        read("7.5", "wrong")
    member = dict(
        received_at=AT,
        membership={},
        state="complete",
        receipt_sha256=page.receipt_sha256,
    )
    trace = dict(
        status="resolved",
        parse_state="accepted",
        response_sha256=page.receipt_sha256,
        response_at=AT.timestamp(),
        retained_at=AT.timestamp(),
        parsed_at=AT.timestamp() + 1,
    )
    assert receipts._check(member, trace, scope, AT + timedelta(seconds=1)) == "timing"
    assert receipts._check(member, trace, scope, AT + timedelta(seconds=2)) is None
    trace["status"] = "interrupted"
    assert (
        receipts._check(member, trace, scope, AT + timedelta(seconds=2)) == "rejected"
    )


def test_coverage_exact_populations_retries_and_offline_weekly_replay():
    rows = []
    proofs = {}
    for i, state in enumerate(
        ("win", "loss", "pending", "void", "unresolved", "push"), 1
    ):
        row, proof, frame = fixture(i, state)
        if i == 2:
            proof["frames"] = []
        rows.append(row)
        proofs[str(i)] = proof
    snapshot = context(*rows)
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _: close.summarize(rows, proofs, END), range(4)))
    assert all(r == results[0] for r in results)
    result = results[0]
    assert (result["total"], result["elapsed"], result["matched"]) == (6, 6, 5)
    assert result["missing"] == {"unavailable": 1} and result["negative"] == 5
    assert F(result["entry_usd"]) == 5 and F(result["close_usd"]) == -3
    assert F(result["weighted_close_pct"]) == F(result["close_pct"])
    assert result["settled"]["n"] == 1 and F(result["settled"]["actual_usd"]) == 25
    assert result["correlated_games"] == {"A": 6}
    assert result["breakdowns"]["venue"]["kalshi"]["matched"] == 5
    assert close.summarize(rows, proofs, rows[0]["paper_finished_at"])["awaiting"] == 6
    with pytest.raises(ValueError, match="duplicate"):
        close.summarize(rows + rows[:1], proofs, END)
    # No live records or loaded body cache after the snapshot was taken.
    snapshot["closing"] = json.loads(json.dumps(result))
    receipts._read_page.cache_clear()
    report = weekly_paper.evaluate(rows, snapshot)
    html = weekly_paper_view.render(report)
    assert report["closing"] == result and "5 / 6 elapsed" in html
    assert "Average entry odds" in html and "<td>+400</td><td>+357</td>" in html
    assert "Fair odds at entry" in html and "<td>+300</td>" in html
    assert "Fair odds at close" in html and "<td>draftkings</td><td>+400</td>" in html
    snapshot["closing"]["trades"]["1"]["close_pct"] = "0"
    with pytest.raises(ValueError, match="sportsbook close"):
        weekly_paper.evaluate(rows, snapshot)


@pytest.mark.parametrize(
    "field",
    [
        "execution_fee_revision",
        "market_id",
        "outcome_id",
        "id",
        "execution_receipt",
        "native_side",
    ],
)
def test_replay_rejects_a_different_execution(field):
    row, proof, _ = fixture()
    row[field] = "changed"
    assert close.trade(row, proof, END)["status"] == "invalid_terms"


def test_replay_rejects_a_different_contract():
    row, proof, _ = fixture()
    proof["contract"]["contract_id"] = "other"
    assert close.trade(row, proof, END)["status"] == "invalid_terms"
