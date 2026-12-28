"""Project hydrated native offers for the Dashboard without reads or new valuations.

The caller supplies one generation of heads and display evidence. dashboard_row
updates an owned view. Focused packets copy views before projecting several
versions of the same offer for pins, arrivals and rankings.
"""

from copy import deepcopy
from datetime import timezone
from fractions import Fraction as F

from app.comparison.cashflows import exact_wire as wire
from app.comparison.native_observation import quote_lane
from app.comparison.pregame_valuation import decimal_display
from .current_pregame_depth import unknown
from .native_trading_eligibility import BOOK_CONFIRMATION_EXPIRED, BOOK_GAP, current_reference_reason
from .native_trading_values import (
    DASHBOARD_STAKE_USD, _reference_as_of, _saved_dashboard_values, dashboard_calculation,
)
from .store import hashed


def dashboard_bet_key(row):
    return row["bet_id"], row["occurrence_start"].astimezone(timezone.utc).isoformat()


def reference_status(row, *, interrupted, checked=None, invalid=False):
    row["reference_status"] = ("unavailable" if invalid or not row.get("reference_as_of")
                               else "last_known" if interrupted else "current")
    if checked and not invalid:
        row["reference_checked_at"] = checked.astimezone(timezone.utc).isoformat()
    return row


def annotate_quote_lane(row, receipt_source, has_http_book):
    if lane := quote_lane(dict(venue=row['venue'], receipts=[dict(
        source=receipt_source, status=200 if has_http_book else None,
    )])):
        row['times']['quote_lane'] = lane


def _wire_quote_authority(authority):
    return {
        key: value.isoformat() if value is not None and key in (
            "book_valid_until", "reference_valid_until", "reference_checked_at"
        ) else value
        for key, value in authority.items()
    }


def projection_view(saved):
    """Isolate each dictionary dashboard_row edits for a pin, rank or page.

    A single response can project the same snapshot several ways. Nested
    fill traces and evidence remain read-only across those projections.
    """
    view = saved.copy()
    for field in ("times", "posted", "display", "calculation", "liquidity"):
        if isinstance(view.get(field), dict):
            view[field] = view[field].copy()
    return view


def dashboard_row(row, found):
    if authority := found.get("quote_authority"):
        row["quote_authority"] = _wire_quote_authority(authority)
        role = found["line_role"]
        row.update(line_role=role, main_line_verified=role == "main")
        if "main_line" not in row:
            row["main_line"] = dict(
                role=role,
                source="sportsgameodds" if role != found["head_line_role"] else "novig" if role != "unknown" else None,
                main_books=found.get("legacy_main_books") or [],
            )
    if 'quote_lane' not in row['times']:
        annotate_quote_lane(row, found.get('receipt_source'), found.get('has_http_book'))
    if found.get("member_start"):
        row["member_start"] = found["member_start"].isoformat()
    if event_id := found.get('source_event_id'):
        row['source_event_id'] = event_id
        if (source_start := (found.get('game_link') or {}).get('sgo_start')):
            row['source_start'] = source_start
    if book := found.get('reference_book'):
        row['reference_book'] = book
    if (until := found.get('execution_valid_until')) and not found.get('observed'):
        row['execution_valid_until'] = until.astimezone(timezone.utc).isoformat()
    if found.get("show_upcoming") or found.get("show_witnesses"):
        values = {
            **{key: state.copy() for key, state in (found["dashboard_last_known"] or {}).items()},
            **_saved_dashboard_values(row, _reference_as_of(found["legacy_reference"]),
                                      book_reason=found["snapshot_book_reason"],
                                      dashboard_depth=found.get("dashboard_depth") or found.get("venue_depth", found.get("committed_depth")),
                                      observed_quantity=found.get("observed_quantity")),
        }
        for state in values.values():
            state["evidence_available"] = (state["revision"] == row["revision"]
                                           or state["revision"] in found["available_dashboard_witnesses"])
        if saved_reference := values.get("saved_reference"):
            if saved_reference['revision'] == row['revision'] and found.get('reference_book'):
                saved_reference['book'] = found['reference_book']
            saved_reference["valid_until"] = (
                found["ranked_until"].isoformat()
                if saved_reference["revision"] == row["revision"] and not current_reference_reason(found) else None
            )
        if found.get("dashboard_depth"):
            values.pop("last_calculation", None)
        elif row['venue'] == 'novig' and (found['book_reason'] == BOOK_GAP or found.get('dashboard_evidence_expired')):
            if recorded := stored_calculation(row, found.get('committed_depth'), found.get('committed_calculation')):
                values['last_calculation'] = recorded
        row.update(values)
        if "reference_keys" in found:
            row.update(book_sequence=found.get("observed_sequence"), reference_keys=found["reference_keys"])
    if found.get("show_saved"):
        row["saved_quote"] = {
            # Wide views are privately owned. Current eligibility changes
            # only these dictionaries' direct keys, never nested evidence.
            key: (dict(row[key]) if isinstance(row[key], dict) else row[key])
            if found.get("wide_projection") else deepcopy(row[key])
            for key in (
                "posted",
                "display",
                "calculation",
                "times",
                "eligible_until",
                "liquidity",
            )
        }
    if found.get("show_upcoming"):
        row["upcoming"] = True
        row["upcoming_unranked"] = found.get("upcoming_unranked", False)
    if depth := found.get("dashboard_depth"):
        ev = found["net_ev"]
        row["display"]["net_ev"] = decimal_display(ev * 100) + "%"
        row["calculation"].update(found.get("published_calculation") or dashboard_calculation(depth))
        row["dashboard_depth"] = depth
        row["liquidity"] = dict(depth)
    elif 'venue_depth' in found:
        # Only this exact price and stake can supply the fee. Discard the
        # discovery calculation even if its multi-level fill was profitable.
        venue_depth = found['venue_depth']
        if venue_depth:
            row["liquidity"] = dict(venue_depth, modeled_net_ev=None, eligible=False, supported_eligible=False)
        else:
            # The discovery fill can span several prices. Carry only
            # observed facts at the displayed level into a failed preview.
            original = row["liquidity"]
            reason = found.get("eligibility_reason") or found.get("valuation_gap") or original.get("reason")
            depth = unknown(reason or "valuation_unavailable", stake=found["comparison_stake"])
            for key in ("best_level_purchase_usd", "best_level_quantity", "fee_mode", "book_received_at"):
                if key in original:
                    depth[key] = original[key]
            if reason in ("below_minimum_size", "insufficient_model_depth"):
                depth["size_status"] = "partial_size"
            row["liquidity"] = dict(depth, full_size_supported=False)
    if last_seen := found.get("last_seen"):
        row.update(
            book_status="last_seen",
            last_seen=last_seen,
            ranked_until=last_seen["stopped_at"],
            liquidity=unknown("last_seen", stake=depth.get("intended_stake_usd") or DASHBOARD_STAKE_USD),
        )
        row.pop("dashboard_depth")
        return row
    fresh = found["fresh"]
    gap = found["active"] and found["book_reason"] == BOOK_GAP
    lifecycle_until = found["ranked_until"].isoformat()
    row["eligible_until"] = lifecycle_until
    row["eligible_until_reason"] = (
        "market_lifecycle" if found["lifecycle_until"] == found["ranked_until"] else "kickoff"
    )
    if not found["active"]:
        row["book_status"] = "withdrawn"
    elif fresh:
        row["book_status"] = "fresh"
    elif gap:
        row["book_status"] = "needs_recheck"
    elif found.get('dashboard_evidence_expired') == BOOK_CONFIRMATION_EXPIRED:
        row["book_status"] = "expired"
    else:
        row["book_status"] = "unobserved"
    if not fresh and not gap:
        row["posted"].update(value=None, native_price_probability=None)
        row["display"]["posted_odds"] = None
    if not fresh:
        row["liquidity"] = unknown(found["book_reason"] or "book_unobserved")
    else:
        execution = None if found.get("observed") else found.get("execution_valid_until")
        book_until = min(found["ranked_until"], execution).isoformat() if execution else lifecycle_until
        row["liquidity"].update(valid_until=book_until, book_valid_until=book_until,
                                reference_valid_until=lifecycle_until if not current_reference_reason(found) and
                                found["reference_valid_until"] else None)
        if found.get("execution_expired"):
            row["liquidity"] = unknown(BOOK_CONFIRMATION_EXPIRED)
    if not (fresh or gap) or current_reference_reason(found):
        row["display"]["fair_odds"] = None
    if (found.get("reference_interrupted") and row["liquidity"].get("price_model")
            and row["liquidity"].get("modeled_net_ev") is not None):
        row["last_calculation"] = stored_calculation(row, row["liquidity"], row["calculation"])
        row["fair_is_saved"] = True
        if row.get("saved_reference"):
            row["saved_reference"] = dict(row["saved_reference"], valid_until=None)
        row.pop("dashboard_depth", None)
        row["liquidity"]["reference_valid_until"] = None
        found = dict(found, valuation_gap=found["valuation_gap"] or "reference_source_interrupted")
    if (not fresh or found["valuation_gap"] or found.get("execution_expired")
            or found.get("upcoming_unranked") and not row["liquidity"].get("price_model")
            and (not found.get("observed") or 'venue_depth' in found)):
        reason = (found.get("eligibility_reason") or found["valuation_gap"]
                  or row["liquidity"].get("reason") or row["calculation"].get("reason"))
        row["display"]["net_ev"] = None
        row["calculation"].update(
            status="unavailable", net_ev_ratio=None, net_ev_percent=None, reason=reason,
        )
        row["liquidity"].update(
            modeled_net_ev=None,
            **(dict(qualifies=False, modeled_expected_profit_usd=None) if row["liquidity"].get("price_model") else {}),
            eligible=False,
            supported_eligible=False,
            reason=(found["valuation_gap"] if fresh else None) or row["liquidity"].get("reason"),
        )
    return reference_status(row, interrupted=found.get("reference_interrupted"),
                             checked=found.get("reference_checked_at"), invalid=current_reference_reason(found))


def stored_calculation(row, depth, calculation):
    if not depth or not calculation or depth.get('modeled_net_ev') is None:
        return None
    return dict({key: row[key] for key in ('id', 'market_id', 'pull_id', 'revision', 'venue')},
                net_ev_percent=wire(F(depth['modeled_net_ev']) * 100),
                calculated_at=calculation.get('as_of') or depth.get('published_at') or row['times']['calculated_at'],
                evidence_available=True,
                posted_odds=row['display']['posted_odds'],
                **(dict(target_profit_usd=depth["target_profit_usd"]) if depth.get("price_model")
                   else dict(basis_usd=wire(F(depth.get("intended_stake_usd") or DASHBOARD_STAKE_USD)))))


def dashboard_live_packet(tracked, positive, displayed, last_calculations, reference_interrupted, *, ranked=()):
    def current_offer(row, *, show_witnesses):
        saved = displayed[row["snapshot_id"]]
        offer = dashboard_row(
            projection_view(saved["view"]),
            {**row, **saved, "upcoming_unranked": "eligibility_reason" in row, "show_witnesses": show_witnesses,
             "reference_interrupted": reference_interrupted or row.get("reference_interrupted")},
        )
        bet_key = dashboard_bet_key(row)
        offer["ranked_bet_id"] = hashed(bet_key)
        if row.get('outside_odds_filter'):
            offer['outside_odds_filter'] = True
        if row.get("dashboard_depth"):
            offer["ranked_until"] = row["ranked_until"].isoformat()
        else:
            offer["eligibility_reason"] = row["eligibility_reason"]
            if previous := last_calculations.get((row["id"], bet_key)):
                offer["last_calculation"] = previous
        return offer
    keys = ("id", "market_id", "pull_id", "revision", "venue", "game", "league", "kickoff",
            "family", "period", "selection_label", "line", "side", "native_source", "posted", "times")
    arrivals = []
    for row in positive:
        saved = displayed[row["snapshot_id"]]
        offer = reference_status(dict(saved["view"]), interrupted=reference_interrupted,
                                  checked=saved["reference_checked_at"])
        ev = row["net_ev"]
        arrivals.append(dict(
            {key: offer[key] for key in keys},
            **({'source_event_id': saved['source_event_id']} if saved.get('source_event_id') else {}),
            ranked_bet_id=hashed(dashboard_bet_key(row)),
            ranked_until=row["ranked_until"].isoformat(),
            eligible_until=row["ranked_until"].isoformat(),
            eligible_until_reason=("market_lifecycle" if row["lifecycle_until"]
                                   and row["ranked_until"] == row["lifecycle_until"] else "kickoff"),
            reference_as_of=offer.get("reference_as_of"),
            reference_checked_at=offer.get("reference_checked_at"),
            reference_status=offer["reference_status"],
            reference_book=saved['reference_book'],
            display=dict(offer["display"], net_ev=decimal_display(ev * 100) + "%"),
            calculation=row.get("published_calculation") or dashboard_calculation(row["dashboard_depth"]),
            **(dict(quote_authority=_wire_quote_authority(row["quote_authority"]))
               if row.get("quote_authority") else {}),
        ))
    return dict(tracked_offers=[current_offer(row, show_witnesses=True) for row in tracked.values()],
                positive_offers=arrivals,
                ranked_offers=[current_offer(row, show_witnesses=False) for row in ranked])
