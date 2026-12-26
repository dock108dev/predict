"""Exact native valuation shared by publication and committed Dashboard reads."""

from datetime import timedelta
from fractions import Fraction as F

from app.collection.native_trading_identity import expected
from app.comparison import net_win
from app.comparison.cashflows import exact_wire as wire
from app.comparison.experiment_depth_execution import evaluate_at_posted_profit, evaluate_at_stake
from app.comparison.native_evidence import native_book
from app.comparison.native_observation import stream_witness
from app.comparison.pregame_valuation import american, decimal_display
from app.comparison.source_clock import NATIVE_BOOK_MAX_AGE_SECONDS, eligibility_window
from .current_pregame_depth import _present
from .current_rows import contract_id
from .native_trading_eligibility import in_odds_range, supports_stake
from .store import hashed, stamp


VERSION = "native-trading-offers-1"


HORIZON = timedelta(hours=24)
# Discovery counts exact dollars at the best price. Published stake-based
# comparisons and legacy paper observations keep their original budget.
DASHBOARD_MIN_DEPTH_USD = "1"
DASHBOARD_STAKE_USD = "25"
DASHBOARD_ODDS_MIN = -500
DASHBOARD_ODDS_MAX = 500


DASHBOARD_LAST_SEEN = timedelta(minutes=5)
# Retain recent historical revisions separately from current offer heads.
DASHBOARD_EVIDENCE_AGE = DASHBOARD_LAST_SEEN + timedelta(seconds=NATIVE_BOOK_MAX_AGE_SECONDS)


PRIORITY_WINDOW = timedelta(hours=2)


def _reference_as_of(reference):
    if not reference:
        return None
    prices = reference.get("required_input_prices") or reference.get("prices") or ()
    if prices and all(price.get("source_at") for price in prices):
        return min(stamp(price.get("price_source_at") or price["source_at"]) for price in prices).isoformat()
    return None


def _reference_checked_at(reference):
    prices = (reference or {}).get("required_input_prices") or (reference or {}).get("prices") or ()
    clocks = [price.get("checked_at") or price.get("received_at") for price in prices]
    return min(map(stamp, clocks)).isoformat() if clocks and all(clocks) else None


def _saved_dashboard_values(row, reference_as_of=None, *, book_reason=None, observed_quantity=None,
                            dashboard_depth=None):
    """Display values from one exact admitted image, never live authority."""
    if not row:
        return {}
    key = {field: row[field] for field in ("id", "market_id", "pull_id", "revision", "venue")}
    times, display = row["times"], row["display"]
    values = {}
    price_at = times.get("confirmed_at", times.get("source_at") or times.get("received_at"))
    known_at = times.get("admitted_at") or times.get("received_at")
    book_until = row.get("eligible_until")
    if (not book_reason and display.get("posted_odds") and price_at and known_at
            and stamp(price_at) <= stamp(known_at)):
        values["saved_price"] = dict(key, posted=dict(row["posted"]), odds=display["posted_odds"],
                                     as_of=price_at, valid_until=book_until)
        # Keep the posted-price calculation on its own ask, even when a
        # withdrawal later replaces the live book or the reference changes.
        # Never carry execution authority or the separate multi-level fill.
        if row["venue"] == "novig" and dashboard_depth and dashboard_depth.get("full_size_supported"):
            fields = ("intended_stake_usd", "modeled_stake_usd", "modeled_win_profit_usd", "modeled_fee_usd")
            enabled = (dashboard_depth.get("fee_mode") or {}).get("enabled")
            if isinstance(enabled, bool) and all(dashboard_depth.get(name) is not None for name in fields):
                values["saved_price"]["fee_basis"] = dict(
                    {name: dashboard_depth[name] for name in fields},
                    fee_mode=dict(enabled=enabled), full_size_supported=True,
                )
        if observed_quantity is not None:
            values["saved_price"]["observed_quantity"] = observed_quantity
        if purchase := row.get("liquidity", {}).get("best_level_purchase_usd"):
            values["saved_price"]["observed_purchase_usd"] = purchase
    if display.get("fair_odds"):
        values["saved_reference"] = dict(key, odds=display["fair_odds"],
                                         as_of=row.get("reference_as_of") or reference_as_of)
    return values


def settlement_key(book):
    """Group only verified equivalent score and exceptional payoff rules."""
    contract = book["contract"]
    rules = contract["settlement"]
    if not rules.get("available"):
        return book["venue"], rules.get("rule_id") or book["market_id"]
    family = contract["family"]
    league = contract["league"]
    equality = rules.get("equality")
    if family != "moneyline" and F(contract["signed_line"]).denominator == 2:
        if equality in ("not_feasible", "not_possible", "predicate"):
            equality = "unreachable"
    elif (
        family == "moneyline"
        and league != "NFL"
        and equality
        in ("not_feasible", "not_possible", "half_face", "void_without_official_winner")
    ):
        equality = "unreachable"
    # Unreviewed exceptional terms retain venue ownership. Evidence URLs and
    # IDs can change without changing a fully qualified settlement.
    exceptions = tuple(
        rules.get(key) for key in ("shortened_game", "forfeit", "void", "void_payout")
    )
    if not all(exceptions[:3]):
        exceptions = (book["venue"], rules.get("rule_id"))
    return dict(
        equality=equality,
        equality_cashflow=None
        if equality == "unreachable"
        else rules.get("equality_cashflow"),
        overtime=rules.get("overtime"),
        extra_innings=rules.get("extra_innings") if league == "MLB" else None,
        shootout=rules.get("shootout") if league == "NHL" else None,
        shootout_count=rules.get("shootout_count")
        if league == "NHL" and family != "moneyline"
        else None,
        normal_win=wire(F(rules.get("normal_win", "1"))),
        normal_loss=wire(F(rules.get("normal_loss", "0"))),
        exceptions=exceptions,
    )


def projection(
    record,
    book,
    game_link,
    ref,
    reference_until,
    reference_reason,
    *,
    at,
    stake=None,
    target_profit=None,
    fee_mode=None,
    at_posted_price=False,
    book_evidence=None,
):
    """Reuse the exact native sizing/fee model even without a fair reference."""
    levels = book.get("levels") or []
    price = F(levels[0]["price"]) if levels else None
    evidence = book_evidence or native_book(book, at=at, known_at=at)
    deadline = evidence["current_until"]
    reference_deadline = stamp(reference_until).isoformat() if reference_until is not None else None
    valuation = eligibility_window(at, deadlines=(
        (evidence["limiting_dependency"], deadline), ("sportsbook_reference", reference_deadline),
    ))
    # Calculate the current observation through the sporting lifecycle. The
    # original book and its source clock stay intact for execution experiments.
    calculation_book = dict(book, valid_until=deadline, reason=evidence["reason"])
    inputs = dict(at=at, probability=(ref or {}).get("probability"), expected=expected(record),
                  fees_enabled=fee_mode is None or fee_mode["enabled"])
    if book["venue"] in net_win.VENUES and (stake is None or target_profit is not None):
        if reference_reason or reference_deadline is None or at >= stamp(reference_deadline):
            inputs["probability"] = None
            reference_reason = reference_reason or "reference_stale"
        result = net_win.evaluate(calculation_book, target=net_win.TARGET if target_profit is None else target_profit,
                                  **inputs)
        # Keep the original execution deadline. Publication prices the observed
        # quote through its independent market lifecycle.
        result["book_valid_until"] = book.get("valid_until")
    elif target_profit is not None:
        result = evaluate_at_posted_profit(calculation_book, target=target_profit, **inputs)
    else:
        result = evaluate_at_stake(calculation_book, stake="100" if stake is None else stake, minimum="0",
                                   price_limit=price if at_posted_price else None, **inputs)
    if fee_mode is not None:
        result["fee_mode"] = fee_mode
    result.update(
        _present(result),
        valid_until=deadline,
        published_at=at.isoformat(),
        reference_valid_until=reference_deadline,
    )
    if ref is None:
        result["modeled_net_ev"] = None
        result["reference_reason"] = reference_reason
    ev = result.get("modeled_net_ev") if result.get("status") != "unknown" else None
    contract = expected(record)
    event = record["event"]
    native = record["quote"]["source"]
    identity = dict(
        game=game_link["canonical_game_id"],
        family=contract["family"],
        period=contract["period"],
        side=contract["selected_side"],
        line=contract["signed_line"],
        settlement=settlement_key(book),
    )
    # Venue-specific rule IDs remain separate until equivalent semantics are
    # established. Never merge two unknown settlements on labels alone.
    bet_id = hashed(identity)
    selection = record["selection"]
    label = next(
        (
            name
            for name, cid in event["participants"].items()
            if cid == selection.get("participant")
        ),
        contract["selected_side"].title(),
    )
    row = dict(
        id=contract_id(record),
        venue=book["venue"],
        game=event["title"],
        league=event["competition"],
        kickoff=event["scheduled_start"],
        family=contract["family"],
        period=contract["period"],
        bet_id=bet_id,
        selection_label=label,
        line=contract["signed_line"],
        side=contract["selected_side"],
        line_role="unknown"
        if record["comparison_source_metadata"].get("alternate") is None
        else "alternate"
        if record["comparison_source_metadata"]["alternate"]
        else "main",
        posted=dict(
            value=wire(price * F(book.get("payout_usd", "1")))
            if price is not None
            else None,
            units="usd_per_contract",
            payout_usd=book.get("payout_usd"),
            native_price_probability=None if price is None else wire(price),
        ),
        times=dict(
            source_at=book.get("source_at"),
            received_at=book.get("received_at"),
            confirmed_at=evidence["confirmed_at"],
            confirmation_basis=evidence["confirmation_basis"],
            admitted_at=evidence["admitted_at"],
            calculated_at=at.isoformat(),
        ),
        display=dict(
            posted_odds=None if price is None else american(1 / price),
            fair_odds=(ref or {}).get("fair_odds"),
            net_ev=None if ev is None else decimal_display(F(ev) * 100) + "%",
        ),
        calculation=dict(
            status="unavailable"
            if ev is None
            else "positive"
            if F(ev) > 0
            else "negative"
            if F(ev) < 0
            else "zero",
            net_ev_ratio=ev,
            net_ev_percent=None if ev is None else wire(F(ev) * 100),
            reason=(reference_reason or result.get("reason") or "valuation_unavailable") if ev is None else None,
        ),
        eligible_until=deadline,
        eligible_until_reason=evidence["limiting_dependency"],
        calculation_until=valuation["current_until"] if ev is not None else None,
        calculation_until_reason=valuation["limiting_dependency"] if ev is not None else None,
        reference_as_of=_reference_as_of(ref),
        reference_checked_at=_reference_checked_at(ref),
        liquidity=result,
        native_source=native,
        canonical_game_id=game_link["canonical_game_id"],
        other_quotes=[],
    )
    if result.get("price_model"):
        row["display"]["effective_odds"] = result.get("effective_odds")
        row["calculation"].update(version=net_win.VERSION, sizing_mode="fixed_profit",
                                  target_profit_usd=result["target_profit_usd"], as_of=result["as_of"])
    return dict(
        version=VERSION,
        row=row,
        record=record,
        book=book,
        reference=ref,
        reference_reason=reference_reason,
        game_link=game_link,
        calculated_at=at.isoformat(),
        fee_mode=fee_mode,
        book_evidence={key: value for key, value in evidence.items()
                       if key not in ("eligible", "known", "expired", "reason")},
    )


def verified_main_line(role, reference):
    return role == 'main' or (role == 'unknown' and (reference or {}).get('main_line_evidence') is True)


def dashboard_price(odds):
    return F(100, odds + 100) if odds > 0 else F(-odds, 100 - odds)


def dashboard_execution_until(book):
    """Use finite book evidence unless an admitted stream supplies continuity."""
    expires = book.get("valid_until")
    return stamp(expires) if expires and not stream_witness(book) else None


def comparison_depth(result):
    """Compact the same immutable sizing evidence for ranked and live views."""
    if result.get("version") != net_win.VERSION or result.get("modeled_net_ev") is None:
        return None
    return {key: value for key, value in result.items()
            if key not in ("modeled_cashflows", "modeled_fills", "at_price_liquidity", "receipt_ids",
                           "receipt_refs", "source_health", "modeled_score")}


def _dashboard_depth(row, evidence, *, at, stake, mode):
    book, record, ref = evidence["book"], evidence["record"], evidence["reference"]
    if book["venue"] in net_win.VENUES:
        # The minimum displayed size is a filter, never a purchase budget.
        return comparison_depth(evidence.get("dashboard_depth") or {})
    effective_until = row.get("ranked_until")
    if effective_until is None:
        effective_until = stamp(evidence["book_valid_until"] or book["valid_until"])
        if row.get("book_valid_until"):
            effective_until = min(effective_until, row["book_valid_until"])
    effective_until = effective_until.isoformat()
    result = evaluate_at_stake(
        dict(book, valid_until=effective_until),
        at=at,
        stake=stake,
        probability=(ref or {}).get("probability"),
        minimum="0",
        price_limit=row["posted_probability"],
        expected=expected(record),
        fees_enabled=mode["enabled"],
    )
    # The sizing path produces cost and payout before requiring a
    # settlement probability. A missing pair cannot turn that fee into EV.
    venue_only = book["venue"] == "novig" and not ref and result.get("modeled_fee_usd") is not None
    if (
        not result.get("full_size_supported")
        or (not venue_only and (result.get("status") == "unknown" or result.get("modeled_net_ev") is None))
        or F(result.get("available_purchase_usd") or 0) < stake
    ):
        return None
    return dict(
        _present(result),
        full_size_supported=True,
        fee_mode=mode,
        valid_until=effective_until,
        reference_valid_until=None if venue_only else (row.get("ranked_until") or row["reference_valid_until"]).isoformat(),
        best_level_purchase_usd=result["best_level_purchase_usd"],
        modeled_entry_fee_usd=result.get("modeled_entry_fee_usd"),
    )


def dashboard_calculation(depth):
    if not depth or depth.get("modeled_net_ev") is None:
        return None
    ev = F(depth["modeled_net_ev"])
    return dict(
        status="positive" if ev > 0 else "negative" if ev < 0 else "zero",
        net_ev_ratio=wire(ev), net_ev_percent=wire(ev * 100),
        as_of=depth["as_of"], reason=None,
        **(dict(version=depth["version"], sizing_mode="fixed_profit", target_profit_usd=depth["target_profit_usd"])
           if depth.get("price_model") else dict(basis_usd=depth["intended_stake_usd"])),
    )


def _default_dashboard_inputs(row, *, check_odds=True):
    captured = row["times"].get("calculated_at")
    book_until, reference_until = row.get("eligible_until"), row["liquidity"].get("reference_valid_until")
    price = row["posted"].get("native_price_probability")
    size = row["liquidity"].get("best_level_purchase_usd")
    if not (captured and book_until and price and size):
        return None
    if not reference_until and (check_odds or row['venue'] != 'novig'):
        return None
    at, book_until = stamp(captured), stamp(book_until)
    reference_until = stamp(reference_until) if reference_until else None
    if (at >= min(book_until, reference_until or book_until)
            or row["venue"] not in net_win.VENUES and not supports_stake(size, F(DASHBOARD_STAKE_USD))
            or check_odds and not in_odds_range(
                F(price), dashboard_price(DASHBOARD_ODDS_MAX), dashboard_price(DASHBOARD_ODDS_MIN))):
        return None
    return dict(at=at, book_valid_until=book_until, reference_valid_until=reference_until, posted_probability=price)


def _default_dashboard_calculation(row, evidence):
    """Recover only an estimate attributable to its saved revision and sizing basis."""
    inputs = _default_dashboard_inputs(row)
    if not inputs or not evidence["fee_mode"] or not evidence["reference"]:
        return None
    at = inputs.pop("at")
    stake = F(DASHBOARD_STAKE_USD)
    depth = _dashboard_depth(inputs, evidence, at=at, stake=stake, mode=evidence["fee_mode"])
    if not depth:
        return None
    key = {field: row[field] for field in ("id", "market_id", "pull_id", "revision", "venue")}
    return dict(key, net_ev_percent=wire(F(depth["modeled_net_ev"]) * 100), calculated_at=at.isoformat(),
                posted_odds=row["display"]["posted_odds"],
                **(dict(target_profit_usd=depth["target_profit_usd"]) if depth.get("price_model")
                   else dict(basis_usd=wire(stake))))
