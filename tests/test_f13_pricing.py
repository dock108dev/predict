"""Independent cash and probability checks for a pregame Dashboard comparison."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction as F

import pytest

from app.collection.native_trading_identity import native_event, record
from app.collection.novig_experiment_depth import _fee
from app.comparison import execution_contract
from app.comparison.pregame_valuation import american
from app.storage.native_trading import reference
from app.storage.native_trading_values import projection
from tests.test_liquidity_execution import admitted


ORIGIN = datetime(2026, 12, 21, 16, tzinfo=timezone.utc)
RECEIVED = ORIGIN + timedelta(seconds=4, milliseconds=800)
DEADLINE = ORIGIN + timedelta(seconds=5)
LATER = ORIGIN + timedelta(minutes=15)
KICKOFF = (ORIGIN + timedelta(hours=2)).isoformat()


def offer(*levels):
    book = admitted(*levels)
    book.update(source_at=ORIGIN.isoformat(), received_at=RECEIVED.isoformat(), valid_until=DEADLINE.isoformat(),
                fee=_fee({"preGame": {"coefficient": "0.03"}, "live": {"coefficient": "0.06"}},
                         RECEIVED, dashboard=True))
    book["contract"]["starts_at"] = KICKOFF
    return book


def compare(book, *, at=LATER, stake="25", fees=True, pair=("-110", "-110"), line="10.5", posted=True,
            checked=RECEIVED):
    event = native_event("novig", book["event_id"], "NCAAB", KICKOFF, {"home": "A", "away": "B"},
                         {"home": "Team A", "away": "Team B"}, proof={"fixture": True})
    row = record("novig", event, book["market_id"], book["outcome_id"], "buy", "spread", "home", "-10.5",
                 settlement=book["contract"]["settlement"], main=True)
    link = dict(status="matched", canonical_game_id="game", sgo_event_id="sgo", sgo_start=KICKOFF)
    observations = []
    for venue, prices in (("fanduel", pair), ("draftkings", ("-120", "+100"))):
        for side, other, odds, signed in (("home", "away", prices[0], "-" + line),
                                         ("away", "home", prices[1], line)):
            facts = dict(venue=venue, market="spread", period="game", phase="pregame", line=signed, side=side,
                         odd_id=side, opposing_odd_id=other, price_american=odds, available=True, starts_at=KICKOFF,
                         source_at=checked.isoformat(), received_at=checked.isoformat())
            observations.append(dict(id=venue + side, revision=odds, facts=facts))
    ref, until, reason = reference(row, link, observations, at=at)
    return projection(row, book, link, ref, until, reason, at=at, stake=stake,
                      fee_mode=dict(enabled=fees), at_posted_price=posted)


def test_cash_budget_survives_execution_deadline_and_uses_the_exact_new_pair():
    book = offer((".48", 10625))
    original = deepcopy(book)
    # 10,625 penny-payout contracts cost $51 at the ask. The $25 budget
    # includes fees. One further contract would commit $25.00326.
    cost, payout = F("24.99838"), F("51.28")
    for at in (RECEIVED, DEADLINE - timedelta(microseconds=1), DEADLINE, LATER):
        valued = compare(book, at=at)
        row = valued["row"]
        depth = row["liquidity"]
        assert depth["full_size_supported"] and depth["modeled_native_quantity"] == "5128"
        assert F(depth["best_level_purchase_usd"]) == 51
        assert F(depth["modeled_purchase_usd"]) == F("24.6144")
        assert F(depth["modeled_fee_usd"]) == F("0.38398")
        assert F(depth["modeled_stake_usd"]) == cost
        assert F(depth["modeled_win_profit_usd"]) == payout - cost
        assert F(depth["modeled_loss_usd"]) == -cost
        assert F(valued["reference"]["probability"]) == F(1, 2)
        assert F(row["calculation"]["net_ev_ratio"]) == payout / (2 * cost) - 1
        assert row["display"] == dict(posted_odds="+108", fair_odds="+100", net_ev="2.57%")
        assert row["times"]["received_at"] == RECEIVED.isoformat()
        if at < DEADLINE:
            execution_contract.validate_receipt(valued["book"], at)
        else:
            with pytest.raises(ValueError, match="stale"):
                execution_contract.validate_receipt(valued["book"], at)

    frozen = deepcopy(valued)
    updated = compare(book, pair=("+110", "-120"), checked=LATER)
    # Lower of two exact no-vig pairs. FanDuel now implies 10/21 vs 6/11.
    assert F(updated["reference"]["probability"]) == F(55, 118)
    assert updated["row"]["reference_as_of"] == LATER.isoformat()
    assert updated["row"]["times"]["source_at"] == ORIGIN.isoformat()
    assert F(updated["row"]["calculation"]["net_ev_ratio"]) == F(55, 118) * payout / cost - 1
    assert updated["row"]["display"]["net_ev"] == "-4.39%"
    assert F(updated["row"]["liquidity"]["modeled_fee_usd"]) == F(".38398")
    assert valued == frozen and updated["book"] == original == book


@pytest.mark.parametrize("ask,stake,fees,n,odds,ev", [
    (".48", "10", True, 2051, "+105", "2.57%"),
    (".48", "25", True, 5128, "+105", "2.57%"),
    (".48", "50", True, 10256, "+105", "2.57%"),
    (".48", "25", False, 5208, "+108", "4.17%"),
    (".50", "25", False, 5000, "+100", "0.00%"),
    (".60", "25", True, 4117, "-155", "-17.65%"),
])
def test_retail_terms_and_display_at_the_selected_size(ask, stake, fees, n, odds, ev):
    # Independent fee oracle. Check maximality at the two adjacent native sizes.
    price = Decimal(ask)

    def charge(count):
        raw = Decimal(".03") * price * (1 - price) * count / 100
        return raw.quantize(Decimal(".00001"), rounding=ROUND_HALF_UP) if fees else 0

    cost = price * n / 100 + charge(n)
    assert cost <= Decimal(stake) < price * (n + 1) / 100 + charge(n + 1)
    row = compare(offer((ask, 10625)), stake=stake, fees=fees)["row"]
    depth = row["liquidity"]
    assert F(depth["modeled_native_quantity"]) == n
    assert F(depth["modeled_fee_usd"]) == F(charge(n))
    assert F(depth["modeled_stake_usd"]) == F(cost)
    effective = 1 + F(depth["modeled_win_profit_usd"]) / F(depth["modeled_stake_usd"])
    assert effective == F(n, 100) / F(cost)
    assert american(effective) == odds
    assert F(row["calculation"]["net_ev_ratio"]) == effective / 2 - 1
    assert row["display"]["net_ev"] == ev


def test_near_zero_display_preserves_the_signed_value_used_for_ranking():
    book = offer((".50", 10625))
    ratios = []
    for odds, status in (("-109.999", "negative"), ("-110", "zero"), ("-110.001", "positive")):
        row = compare(book, pair=(odds, "-110"), fees=False)["row"]
        assert row["display"]["net_ev"] == "0.00%"
        assert row["calculation"]["status"] == status
        ratios.append(F(row["calculation"]["net_ev_ratio"]))
    assert ratios[0] < ratios[1] == 0 < ratios[2]


def test_replacement_line_keeps_venue_fee_but_missing_terms_cannot_imply_free_pricing():
    book = offer((".48", 10625))
    row = compare(book, line="11.5")["row"]
    assert row["display"] == dict(posted_odds="+108", fair_odds=None, net_ev=None)
    assert row["calculation"]["reason"] == "reference_exact_pair_unavailable"
    assert row["liquidity"]["full_size_supported"]
    assert F(row["liquidity"]["modeled_fee_usd"]) == F(".38398")
    missing = compare(dict(book, fee=_fee(None, RECEIVED, dashboard=True)))["row"]
    assert missing["calculation"]["reason"] == "fee_schedule_unverified"
    assert missing["liquidity"].get("modeled_fee_usd") is None
    assert missing["calculation"]["net_ev_ratio"] is None


def test_ask_does_not_borrow_from_the_next_level_to_support_the_budget():
    book = offer((".48", 2500), (".50", 10000))
    ask = compare(book)["row"]["liquidity"]
    assert not ask["full_size_supported"] and ask["size_status"] == "partial_size"
    assert F(ask["available_purchase_usd"]) == 12
    ladder = compare(book, posted=False)["row"]["liquidity"]
    assert ladder["full_size_supported"]
    n = int(ladder["modeled_native_quantity"])
    cost = F(12) + F(n - 2500, 200)
    vwap = cost / F(n, 100)
    fee = F(int(F(".03") * cost * (1 - vwap) * 100000 + F(1, 2)), 100000)
    assert F(ladder["modeled_average_price"]) == vwap
    assert F(ladder["modeled_fee_usd"]) == fee
    assert cost + fee <= 25 < cost + fee + F(".005")
