"""Explain missing pairs using the same read-only snapshot as Markets."""

from collections import defaultdict
from decimal import Decimal

from app.comparison import net_win
from app.comparison.native_evidence import sportsbook_side
from app.comparison.pregame_reference import target
from app.comparison.sgo_reference import BEST_BOOKS, OPPOSITE
from .store import stamp


# Probe the partial sgo_current_strike index (migration 160). One absolute
# strike covers both exchanges, both sides and both possible spread signs.
# Signed-line matching is still mandatory after retrieval.
_GAPS = """
    WITH wanted AS (
        SELECT * FROM unnest(%s::text[],%s::text[],%s::numeric[])
            WITH ORDINALITY AS x(event_id,family,strike,n)
    ), frames AS MATERIALIZED (
        SELECT event_id,received_order,facts->>'starts_at' AS starts_at
        FROM public.current_sgo_event_frame
        WHERE event_id IN (SELECT event_id FROM wanted)
    )
    SELECT w.n,frame.received_order,frame.starts_at,price.facts
    FROM wanted w LEFT JOIN frames frame USING(event_id)
    LEFT JOIN LATERAL (
        SELECT q.facts FROM public.sgo_quote_revision q
        WHERE q.is_current AND q.event_id=w.event_id AND q.bookmaker_id=ANY(%s)
          AND left(q.facts->>'market',32)=w.family
          AND CASE WHEN q.facts->>'line' ~ '^[+-]?[0-9]{1,7}([.][0-9]{1,16})?$'
              THEN abs((q.facts->>'line')::numeric) ELSE -1 END=w.strike
          AND NOT EXISTS (SELECT 1 FROM public.sgo_line_presence p
              WHERE p.quote_id=q.id AND p.superseded_at IS NOT NULL)
        OFFSET 0
    ) price ON true
"""


def _detail(rows, *, start, line, side, at):
    first = rows[0]
    current = defaultdict(set)
    unavailable = False
    for row in rows:
        q = row["facts"]
        if not q:
            continue
        direction = q.get("canonical_side", q["side"])
        if (q["period"] != "game" or q["phase"] != "pregame" or q.get("partition") == "three_way"
                or direction not in (side, OPPOSITE[side]) or stamp(q["starts_at"]) != start
                or target(q["market"], direction, q["line"]) != line):
            continue
        window = sportsbook_side(q, at=at)
        if not window or not window["known"] or window["expired"] or q["available"] is not True:
            unavailable = True
        else:
            current[q["venue"]].add(direction)
    if any(len(sides) == 2 for sides in current.values()):
        # Presence alone proves neither reciprocal identity nor valid prices.
        return "exact_pair"
    if current:
        return "opposite"
    if unavailable:
        return "unavailable"
    if first["received_order"] is None:
        return "waiting"
    if not first["starts_at"] or stamp(first["starts_at"]) != start:
        return "unknown"
    return "line"


def explain_missing_pairs(db, rows, *, at, batch_size):
    """Add display-only evidence to owned views, never to cached authority."""
    wanted = defaultdict(list)
    for row in rows:
        link = row["game_link"]
        if (row["venue"] not in net_win.VENUES or not row["fresh"] or not row["posted_probability"]
                or row.get("reference_publication_reason") or row["reference_valid_until"]
                or link.get("status") != "matched" or not link.get("sgo_start")
                or row["valuation_gap"] not in (None, "reference_source_interrupted")):
            continue
        # A historical outage watermark cannot confirm a never-priced
        # reference. Keep its ranking veto, but show the actual pair gap.
        if row["valuation_reason"] == "reference_two_trusted_books_required":
            row["view"]["reference_gap"] = "trusted_books"
            continue
        if row["valuation_reason"] != "reference_exact_pair_unavailable":
            continue
        view = row["view"]
        try:
            line = target(view["family"], view["side"], view["line"])
            if line is not None and line.denominator not in (1, 2):
                continue
            strike = Decimal(-1) if line is None else Decimal(abs(line.numerator)) / line.denominator
            wanted[link["sgo_event_id"], view["family"], strike].append((view, stamp(link["sgo_start"]), line))
        except (ArithmeticError, KeyError, ValueError, TypeError):
            continue
    keys = list(wanted)
    for offset in range(0, len(keys), batch_size):
        batch = keys[offset:offset + batch_size]
        params = [list(column) for column in zip(*batch)]
        evidence = defaultdict(list)
        for found in db.execute(_GAPS, (*params, list(BEST_BOOKS))):
            evidence[batch[found["n"] - 1]].append(found)
        for key, prices in evidence.items():
            for view, start, line in wanted[key]:
                try:
                    view["reference_gap"] = _detail(prices, start=start, line=line, side=view["side"], at=at)
                except (ArithmeticError, KeyError, ValueError, TypeError, AttributeError):
                    view["reference_gap"] = "unknown"
