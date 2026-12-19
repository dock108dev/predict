"""The Novig Production quote contract shared by publishing and current readers."""

from datetime import timedelta

from app.comparison.current_pregame import MIN_TRUSTED_BOOKS, reference_candidates, reference_key
from app.comparison.experiment_depth_execution import NOVIG_PRICE_BANDS
from app.comparison.native_observation import revision
from app.comparison.sgo_reference import BEST_BOOKS
from app.comparison.source_clock import CURRENT_DESK_MAX_AGE_SECONDS

from .store import stamp


VERSION = "novig-production-quote-1"
NOVIG_PRODUCTION_SOURCE = "novig_public_v3"
REFERENCE_CONFIRMATION_AGE = timedelta(seconds=CURRENT_DESK_MAX_AGE_SECONDS)
FAMILIES = frozenset(("moneyline", "spread", "total"))


def novig_quote_terms(book):
    """Record the Production adapter and the grid used to validate the source ask."""
    source = next(iter(book.get("receipts") or ()), {}).get("source")
    return dict(version=VERSION, environment="production" if source == NOVIG_PRODUCTION_SOURCE else None,
                book_revision=revision(book), price_bands=NOVIG_PRICE_BANDS)


def classify_novig_line(record, observations, *, at):
    """Classify the market from venue metadata or an exact paired SGO strike."""
    if record["market_identity"].get("period") != "full_game":
        return dict(role="unknown", source=None)
    alternate = record.get("comparison_source_metadata", {}).get("alternate")
    if alternate is not None:
        return dict(role="alternate" if alternate else "main", source="novig")

    try:
        family, side, line = reference_key(record)
        start = record["event"]["scheduled_start"]
        pairs = reference_candidates(observations, family=family, side=side, line=line, start=start, at=at)
    except ValueError:
        return dict(role="unknown", source=None)

    main_books, alternate_books, evidence = [], [], []
    for pair in pairs:
        prices = pair["prices"]
        flags = [q.get("alternate") for q in prices]
        if all(flag is False for flag in flags):
            main_books.append(pair["book"])
        elif all(flag is True for flag in flags):
            alternate_books.append(pair["book"])
        else:
            continue
        evidence.append(dict(book=pair["book"], alternate=flags[0],
                             inputs=sorted((q["input_id"], q["input_revision"]) for q in prices)))
    role = "main" if main_books else "alternate" if alternate_books else "unknown"
    return dict(role=role, source="sportsgameodds" if evidence else None,
                main_books=main_books, alternate_books=alternate_books, evidence=evidence)


def _legacy_pair_roles_sql(reference):
    books = ",".join(f"'{book}'" for book in BEST_BOOKS)
    return f"""SELECT input->>'venue' book,
                    CASE WHEN bool_and(COALESCE(input->'alternate'='false'::jsonb,false)) THEN 'main'
                         WHEN bool_and(COALESCE(input->'alternate'='true'::jsonb,false)) THEN 'alternate' END AS role
                FROM jsonb_array_elements(
                    COALESCE(NULLIF({reference}->'required_input_prices','null'::jsonb),
                             NULLIF({reference}->'prices','null'::jsonb),'[]'::jsonb)) input
                WHERE input->>'venue' IN ({books}) AND input->>'available'='true'
                  AND input->>'period'='game' AND input->>'phase'='pregame'
                GROUP BY input->>'venue',input->>'event_id'
                HAVING count(*)=2 AND count(DISTINCT input->>'side')=2
                   AND count(DISTINCT input->>'odd_id')=2
                   AND array_agg(input->>'odd_id' ORDER BY input->>'odd_id')
                       = array_agg(input->>'opposing_odd_id' ORDER BY input->>'opposing_odd_id')"""


def line_role_sql(head_role, reference):
    """Resolve older snapshot roles from their exact pair witnesses."""
    return f"""COALESCE(NULLIF({head_role},'unknown'), (
        SELECT CASE WHEN bool_or(pair.role='main') THEN 'main'
                    WHEN bool_or(pair.role='alternate') THEN 'alternate' END
        FROM ({_legacy_pair_roles_sql(reference)}) pair), 'unknown')"""


def legacy_main_books_sql(reference):
    return f"""ARRAY(SELECT DISTINCT book FROM ({_legacy_pair_roles_sql(reference)}) pair
                      WHERE role='main' ORDER BY book)"""


def expiry_reason(*, at, book_valid_until, reference_valid_until):
    if book_valid_until and stamp(book_valid_until) <= stamp(at):
        return "native_book_confirmation_expired"
    if reference_valid_until and stamp(reference_valid_until) <= stamp(at):
        return "reference_stale"
    return None


def assess_quote(found, *, at, mode, reference_interrupted=False):
    """Apply exclusive execution deadlines to one committed, joined Novig head."""
    at = stamp(at)
    receipt_deadline = found.get("execution_valid_until")
    lifecycle = found.get("ranked_until")
    reference_cap = found.get("reference_valid_until")
    checked = found.get("reference_checked_at")
    committed = found.get("committed_reference_checked_at")
    # Current exact heads can revoke a saved witness. A later check only
    # extends the lifetime after it commits with the underlying quote.
    checked = (min(stamp(checked), stamp(committed))
               if checked and committed and max(stamp(checked), stamp(committed)) <= at else None)
    book_until = (min(stamp(receipt_deadline), stamp(lifecycle))
                  if receipt_deadline and lifecycle else None)
    reference_until = (min(stamp(reference_cap), stamp(checked) + REFERENCE_CONFIRMATION_AGE)
                       if reference_cap and checked else None)
    production = found.get("receipt_source") == NOVIG_PRODUCTION_SOURCE

    reason = _execution_reason(found, at=at, mode=mode, production=production,
                               book_until=book_until, reference_until=reference_until,
                               reference_interrupted=reference_interrupted)
    return dict(version=VERSION, environment="production" if production else None,
                eligible=reason is None, reason=reason, book_valid_until=book_until,
                reference_valid_until=reference_until, reference_checked_at=stamp(checked) if checked else None)


def _execution_reason(found, *, at, mode, production, book_until, reference_until, reference_interrupted):
    if not production:
        return "novig_production_book_unverified"
    if found.get("period") != "full_game" or found.get("family") not in FAMILIES:
        return "reference_period_unverified"
    if found.get("schedule_changed"):
        return "native_schedule_changed"
    if found.get("game_closed") or found.get("outside_window"):
        return "native_market_halted"
    if not found.get("active") or not found.get("book_eligible"):
        return found.get("book_reason") or "native_book_unavailable"
    if not found.get("posted_probability"):
        return "native_book_no_executable_ask"
    if book_until is None:
        return "native_book_confirmation_unavailable"
    if reason := expiry_reason(at=at, book_valid_until=book_until, reference_valid_until=None):
        return reason
    if found.get("line_role") != "main":
        return "unverified_main_line" if found.get("line_role") != "alternate" else "alternate_line"
    if not found.get("reference_current"):
        return "reference_withdrawn"
    if found.get("reference_changed"):
        return "reference_revision_changed"
    if found.get("reference_publication_reason"):
        return found["reference_publication_reason"]
    if found.get("fee_mode") != mode:
        return "fee_mode_changed"
    if not found.get("reference_valid_until"):
        return found.get("valuation_reason") or "reference_unavailable"
    if found.get("reference_pair_count", 0) < MIN_TRUSTED_BOOKS:
        return "reference_two_trusted_books_required"
    if reference_interrupted:
        return "reference_source_interrupted"
    if reference_until is None:
        return "reference_confirmation_unavailable"
    return expiry_reason(at=at, book_valid_until=None, reference_valid_until=reference_until)
