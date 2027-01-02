"""Price and event details for visible paper rows, within the history read snapshot.

The saved comparison is the authority for the winner, ordering and amounts. Join
its exact observations for original and independent prices, never current odds.
"""
from collections import defaultdict


def identity(event):
    """Native events store role IDs and a label-to-ID map, not ordered names."""
    if not isinstance(event, dict):
        return {}
    labels = event.get("participants") or {}
    result = {"sport": event.get("sport")}
    if isinstance(labels, dict):
        for side in ("home", "away"):
            names = [name for name, key in labels.items() if key and key == event.get(side)]
            if len(names) == 1:
                result[side + "_team"] = names[0]
    return result


def _quotes(quotes):
    # Preserve the saved odds and signed line verbatim. Full source records,
    # including input identifiers and digests, remain in Support and the CSV.
    keys = ("venue", "side", "line", "price_american", "alternate", "available",
            "provider_available", "provider", "market", "period", "event_id",
            "received_at", "checked_at", "source_at")
    return [{k: q[k] for k in keys if k in q} for q in quotes or () if isinstance(q, dict)]


def _reference(ref):
    if not isinstance(ref, dict):
        return None
    fields = ("book", "probability", "fair_odds", "selected_outcome", "market", "event_id",
              "candidate_probabilities", "selection_policy", "required_trusted_books", "trusted_book_count")
    saved = {k: ref[k] for k in fields if k in ref}
    for key in ("prices", "required_input_prices"):
        if key in ref:
            saved[key] = _quotes(ref[key])
    return saved


def expand(db, attempts, decisions=()):
    """One bounded query per page, including peers outside the page or filter."""
    targets = defaultdict(list)
    decisions = list(decisions)
    for row in attempts:
        targets[row["id"]].append(row)
        if row.get("main_decision"):
            decisions.append(row["main_decision"])
    for decision in decisions:
        for peer in decision.get("candidates", ()):
            if peer.get("observation_id"):
                targets[peer["observation_id"]].append(peer)
    if not targets:
        return
    for record in db.execute("""
        SELECT o.id::text, a.record->'event' AS event, a.markets,
               a.reference AS original_reference, coalesce(NULLIF(c.reference,'null'::jsonb),
               c.sportsbook->'reference') AS checked_reference,
               c.sportsbook->'attempted_prices' AS sportsbook_attempted_prices,
               m.observed_at AS market_observed_at, m.corroboration, m.admission_faults
          FROM public.availability_observation o
          CROSS JOIN LATERAL jsonb_to_record(o.original) a(record jsonb, markets jsonb, reference jsonb)
          LEFT JOIN LATERAL jsonb_to_record(o.result) c(reference jsonb, sportsbook jsonb) ON true
          JOIN public.market_opportunity_revision m ON m.run_id=o.run_id AND m.id=(a.markets->>'revision_id')::bigint
         WHERE o.id=ANY(%s::bigint[])""", ([int(key) for key in targets],)):
        rows = targets[record.pop("id")]
        record.update(identity(record.pop("event")))
        record["market_observed_at"] = record["market_observed_at"].isoformat()
        for key in ("original_reference", "checked_reference"):
            record[key] = _reference(record[key])
        record["sportsbook_attempted_prices"] = _quotes(record["sportsbook_attempted_prices"])
        for row in rows:
            row.update(record)
