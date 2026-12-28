from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.collection.native_reference_refresh import NativeReferenceRefresh
from app.collection.native_trading_identity import record
from app.comparison.current_pregame import reference as probability_reference
from app.storage.native_trading_quote import assess_quote, classify_novig_line


AT = datetime(2026, 12, 19, 19, 20, tzinfo=timezone.utc)
KICKOFF = AT + timedelta(minutes=10)
FEE_MODE = dict(enabled=True)


def test_dashboard_alternate_limit_configuration(monkeypatch, tmp_path):
    monkeypatch.setattr("app.storage.store.ROOT", tmp_path)
    from app.storage.native_trading_dashboard import _alternate_odds_limit

    key = 'PREDICT_DASHBOARD_ALT_ODDS_LIMIT'
    monkeypatch.delenv(key, raising=False)
    assert _alternate_odds_limit() == 500
    (tmp_path / '.local').mkdir()
    (tmp_path / '.local' / 'dashboard-alt-odds-limit').write_text('600\n')
    assert _alternate_odds_limit() == 600
    monkeypatch.setenv(key, '400')
    assert _alternate_odds_limit() == 400
    for invalid in ('-500', '99', '100001', '500.5', 'all'):
        monkeypatch.setenv(key, invalid)
        with pytest.raises(ValueError, match=key):
            _alternate_odds_limit()


def offer(family, side, signed_line, *, main=None):
    event = dict(id="novig-event", home="home-team", away="away-team", scheduled_start=KICKOFF.isoformat())
    return record("novig", event, "market", side, "buy", family, side, signed_line, settlement={}, main=main)


def pair(book, family, line, *, alternate, odds="-110", period="game"):
    if family == "spread":
        opposite = line[1:] if line.startswith("-") else "-" + line
        sides = (("home", line), ("away", opposite))
    else:
        sides = (("over", line), ("under", line))
    ids = {side: f"{book}-{family}-{side}-{line}" for side, _ in sides}
    return [dict(id=ids[side], revision="quote-revision", facts=dict(
        odd_id=ids[side], opposing_odd_id=ids[other], venue=book, alternate=alternate,
        price_american=odds, line=signed_line, side=side, period=period, market=family,
        available=True, phase="pregame", source_at=AT.isoformat(), received_at=AT.isoformat(),
    )) for (side, signed_line), (other, _) in zip(sides, reversed(sides))]


def test_earlier_book_alternate_does_not_hide_exact_main_role_for_either_side():
    prices = pair("fanduel", "total", "59.5", alternate=True) + pair("betmgm", "total", "59.5", alternate=False)
    observations = {"sfa-mtst": prices}
    row = offer("total", "under", "59.5")
    before = probability_reference(row, observations, at=AT)
    assert before["main_line_evidence"] is False
    assert before["trusted_book_count"] == 2

    under = classify_novig_line(row, observations, at=AT)
    over = classify_novig_line(offer("total", "over", "59.5"), observations, at=AT)
    assert under == over
    assert under["role"] == "main"
    assert under["source"] == "sportsgameodds"
    assert under["main_books"] == ["betmgm"]
    assert under["alternate_books"] == ["fanduel"]


def test_signed_spreads_keep_two_genuine_main_numbers_and_distinguish_unknown():
    prices = (
        pair("fanduel", "spread", "-12.5", alternate=False)
        + pair("betmgm", "spread", "-12.5", alternate=False)
        + pair("draftkings", "spread", "-13.5", alternate=False)
        + pair("caesars", "spread", "-13.5", alternate=False)
        + pair("fanduel", "spread", "-14.5", alternate=True)
        + pair("fanduel", "spread", "-15.5", alternate=False, period="first_half")
    )
    observations = {"stonehill-umass": prices}
    first = classify_novig_line(offer("spread", "home", "-12.5"), observations, at=AT)
    second = classify_novig_line(offer("spread", "away", "13.5"), observations, at=AT)
    assert first["main_books"] == ["fanduel", "betmgm"]
    assert second["main_books"] == ["draftkings", "caesars"]
    assert classify_novig_line(offer("spread", "away", "-13.5"), observations, at=AT)["role"] == "unknown"
    assert classify_novig_line(offer("spread", "home", "-14.5"), observations, at=AT)["role"] == "alternate"
    assert classify_novig_line(offer("spread", "home", "-15.5"), observations, at=AT)["role"] == "unknown"
    assert classify_novig_line(offer("spread", "home", "-14.5", main=True), observations, at=AT) == {
        "role": "main", "source": "novig",
    }


def joined_head(**updates):
    return dict(dict(receipt_source="novig_public_v3", family="total", period="full_game", active=True,
                     line_role="main", book_eligible=True, posted_probability="0.47", ranked_until=KICKOFF,
                     execution_valid_until=AT + timedelta(seconds=4), reference_valid_until=KICKOFF,
                     reference_current=True, reference_checked_at=AT, committed_reference_checked_at=AT,
                     reference_pair_count=2, fee_mode=FEE_MODE), **updates)


@pytest.mark.parametrize(("updates", "reason"), [
    ({"execution_valid_until": AT}, "native_book_confirmation_expired"),
    ({"execution_valid_until": None}, "native_book_confirmation_unavailable"),
    ({"book_eligible": False, "book_reason": "native_book_gap"}, "native_book_gap"),
    ({"reference_current": False}, "reference_withdrawn"),
    ({"reference_changed": True}, "reference_revision_changed"),
    ({"reference_valid_until": None, "valuation_reason": "reference_two_trusted_books_required"},
     "reference_two_trusted_books_required"),
    ({"reference_pair_count": 1}, "reference_two_trusted_books_required"),
    ({"reference_checked_at": None}, "reference_confirmation_unavailable"),
    ({"reference_checked_at": AT + timedelta(seconds=1), "committed_reference_checked_at": AT + timedelta(seconds=1)},
     "reference_confirmation_unavailable"),
    ({"reference_checked_at": AT - timedelta(minutes=15)}, "reference_stale"),
    ({"schedule_changed": True}, "native_schedule_changed"),
    ({"period": "first_half"}, "reference_period_unverified"),
    ({"receipt_source": "novig_paper"}, "novig_production_book_unverified"),
])
def test_actionability_requires_exact_current_evidence(updates, reason):
    result = assess_quote(joined_head(**updates), at=AT, mode=FEE_MODE)
    assert result["eligible"] is False
    assert result["reason"] == reason


def test_unchanged_reference_check_must_be_committed_and_never_renews_book():
    original = AT - timedelta(minutes=16)
    confirmed = joined_head(committed_reference_checked_at=original)
    result = assess_quote(confirmed, at=AT, mode=FEE_MODE)
    assert result["reason"] == "reference_stale"
    assert result["reference_checked_at"] == original
    assert result["book_valid_until"] == confirmed["execution_valid_until"]

    confirmed["committed_reference_checked_at"] = AT
    assert assess_quote(confirmed, at=AT, mode=FEE_MODE)["eligible"]
    result = assess_quote(confirmed, at=confirmed["execution_valid_until"], mode=FEE_MODE)
    assert result["reason"] == "native_book_confirmation_expired"


def test_linked_novig_uses_oldest_due_rotation_and_existing_alternate_rules():
    older = AT - timedelta(hours=2)
    overdue = AT - timedelta(minutes=16)
    linked = dict(novig=dict(host="novig.com", path=(
        "/event-markets/12345678-0000-0000-0000-123456789abc/sportsgameodds"
    )))
    events = {
        "oldest": dict(starts_at=AT + timedelta(hours=3), received_at=older),
        "novig": dict(starts_at=KICKOFF + timedelta(minutes=1), received_at=overdue, bookmaker_event_links=linked),
        "novig-recent": dict(starts_at=KICKOFF, received_at=AT, bookmaker_event_links=linked),
    }
    worker = SimpleNamespace(
        service=SimpleNamespace(config=dict(sports=["NBA"])),
        events={eid: dict(event, league="NBA") for eid, event in events.items()}, event_in_scope=lambda *_: True,
    )
    lane = NativeReferenceRefresh(worker)
    assert lane.plan(AT, 24 * 3600) == (["oldest"], False)
    lane.attempted["oldest"] = AT
    assert lane.plan(AT, 24 * 3600) == (["novig"], True)
    lane.attempted["novig"] = AT
    assert lane.plan(AT, 24 * 3600) == ([], False)
