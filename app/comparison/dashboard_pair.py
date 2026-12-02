"""Model two exact opposing native books without a sportsbook probability."""

from fractions import Fraction as F

from .cashflows import exact_wire as wire
from .execution_contract import (
    NO_EQUALITY,
    clock,
    completed_game_equality,
    equality_cashflow,
    expected,
)
from .experiment_depth_execution import evaluate_at_payout
from .sgo_reference import OPPOSITE

INPUT_ERRORS = (ArithmeticError, KeyError, TypeError, ValueError)
EXCEPTIONS = ("shortened_game", "forfeit", "void", "void_payout")


def _same_game(left, right):
    a, b = left["game_link"], right["game_link"]
    one, two = left["book"], right["book"]
    e1, e2 = left["record"]["event"], right["record"]["event"]
    if one["venue"] == two["venue"] and one["event_id"] == two["event_id"]:
        return all(
            e1.get(key) and e1[key] == e2.get(key) for key in ("home", "away")
        ) and clock(e1["scheduled_start"]) == clock(e2["scheduled_start"])
    return (
        a["status"] == b["status"] == "matched"
        and a["sgo_event_id"]
        and a["sgo_event_id"] == b["sgo_event_id"]
        and a["canonical_game_id"] == b["canonical_game_id"]
        and a.get("roles")
        and a["roles"] == b.get("roles")
        and clock(a["sgo_start"]) == clock(b["sgo_start"])
    )


def _opposing(left, right):
    a, b = [entry["book"]["contract"] for entry in (left, right)]
    if not _same_game(left, right):
        raise ValueError("same_game_occurrence_unverified")
    if any(a[key] != b[key] for key in ("league", "family", "period")):
        raise ValueError("market_family_or_period_differs")
    if OPPOSITE.get(a["selected_side"]) != b["selected_side"]:
        raise ValueError("selected_sides_are_not_opposite")
    if a["family"] != "moneyline":
        left_line, right_line = F(a["signed_line"]), F(b["signed_line"])
        if left_line != (-right_line if a["family"] == "spread" else right_line):
            raise ValueError("signed_lines_are_not_complementary")
    left_equal, right_equal = (completed_game_equality(contract) for contract in (a, b))
    if left_equal in NO_EQUALITY and right_equal in NO_EQUALITY:
        return {}, {}
    if left_equal in NO_EQUALITY or right_equal in NO_EQUALITY:
        raise ValueError("settlement_equality_conflict")
    left_state, left_basis = equality_cashflow(a, left_equal)
    right_state, right_basis = equality_cashflow(b, right_equal)
    if (
        left_state != right_state
        or left_basis != right_basis
        and not (
            a["family"] != "moneyline"
            and isinstance(left_basis, str)
            and isinstance(right_basis, str)
            and {left_basis, right_basis} == {"ordinary_win", "zero"}
        )
    ):
        raise ValueError("settlement_equality_cashflows_differ")
    return {left_state: left_basis}, {right_state: right_basis}


def _leg(member):
    value = dict(
        identity=member["identity"],
        reason=member["reason"],
        access=member.get("access"),
    )
    saved = member["saved"]
    if not saved:
        return value
    book, row = saved["book"], saved["row"]
    contract = book["contract"]
    settlement = contract.get("settlement", {})
    return dict(
        value,
        venue=book["venue"],
        game=row["game"],
        kickoff=contract["starts_at"],
        canonical_game_id=saved["game_link"].get("canonical_game_id"),
        family=contract["family"],
        period=contract["period"],
        side=contract["selected_side"],
        line=contract["signed_line"],
        selection_label=row.get("selection_label"),
        saved_price=row["posted"]["native_price_probability"],
        event_id=book["event_id"],
        market_id=book["market_id"],
        outcome_id=book["outcome_id"],
        native_side=book.get("native_side"),
        source_at=book.get("source_at"),
        received_at=book.get("received_at"),
        published_at=member["published_at"],
        valid_until=member["valid_until"],
        settlement={
            key: settlement[key]
            for key in (
                "available",
                "rule_id",
                "overtime",
                "extra_innings",
                "shootout",
                "shootout_count",
                "equality",
                "equality_cashflow",
                "void",
                "void_payout",
                "shortened_game",
                "forfeit",
            )
            if key in settlement
        },
        fee_schedule=book.get("fee", {}).get("model"),
    )


def evaluate(members, *, at, payout_target, fee_mode):
    legs = [_leg(member) for member in members]
    result = dict(
        version="predict-dashboard-pair-1",
        status="unavailable",
        at=at.isoformat(),
        requested_gross_payout_per_leg_usd=wire(payout_target),
        legs=legs,
        fee_mode=fee_mode,
        scope="completed_full_game",
        execution_qualified=False,
    )
    if not all(member["saved"] is not None for member in members):
        return dict(result, reason="exact_native_evidence_missing")
    left, right = (member["saved"] for member in members)
    try:
        left_rules, right_rules = _opposing(left, right)
    except INPUT_ERRORS as exc:
        return dict(
            result,
            reason=str(exc)
            if isinstance(exc, ValueError)
            else "pair_identity_or_settlement_unverified",
        )

    result["settlement_compatible_for_completed_game"] = True
    one, two = (leg["settlement"] for leg in legs)
    conflicting = [
        key
        for key in EXCEPTIONS
        if one.get(key) is not None
        and two.get(key) is not None
        and one[key] != two[key]
    ]
    result["exceptional_settlement"] = dict(
        status="conflicting" if conflicting else "unmodeled", fields=conflicting
    )
    if conflicting:
        return dict(result, reason="exceptional_settlement_conflict")
    try:
        starts = max(
            (leg[key] for leg in legs for key in ("received_at", "published_at")),
            key=clock,
        )
        ends = min(
            (leg[key] for leg in legs for key in ("valid_until", "kickoff")), key=clock
        )
        result["saved_overlap"] = (
            dict(start=starts, end=ends) if clock(starts) < clock(ends) else None
        )
        result["simultaneously_usable"] = clock(starts) <= clock(at) < clock(
            ends
        ) and not any(leg["reason"] for leg in legs)
    except INPUT_ERRORS:
        return dict(result, reason="book_validity_clock_unverified")

    for leg, saved, rules in zip(legs, (left, right), (left_rules, right_rules)):
        if leg["reason"]:
            continue
        if leg["saved_price"] is None:
            leg["reason"] = "saved_price_unavailable"
            continue
        fill = evaluate_at_payout(
            dict(saved["book"], valid_until=leg["valid_until"]),
            at=at,
            payout_target=payout_target,
            price_limit=F(leg["saved_price"]),
            expected=expected(saved["record"]),
            fees_enabled=fee_mode["enabled"],
            settlement_rules=rules,
        )
        leg["fill"] = fill
        leg["reason"] = fill["reason"]
    if any(leg["reason"] for leg in legs):
        return dict(result, reason="one_or_both_legs_unavailable")
    if not result["simultaneously_usable"]:
        return dict(result, reason="books_do_not_overlap_at_read")

    f1, f2 = (leg["fill"] for leg in legs)
    cost = sum(F(fill["modeled_stake_usd"]) for fill in (f1, f2))

    def receipt(first, second):
        return F(f1["cashflows"][first]["net_receipt_usd"]) + F(
            f2["cashflows"][second]["net_receipt_usd"]
        )

    payouts = dict(
        first_wins=receipt("win", "loss"), second_wins=receipt("loss", "win")
    )
    if left_rules:
        state = next(iter(left_rules))
        payouts[state] = receipt(state, state)
    minimum = min(payouts.values())
    return dict(
        result,
        status="modeled",
        reason=None,
        combined_funding_usd=wire(cost),
        settlement_payouts_usd={
            state: wire(amount) for state, amount in payouts.items()
        },
        minimum_modeled_payout_usd=wire(minimum),
        minimum_modeled_profit_usd=wire(minimum - cost),
    )
