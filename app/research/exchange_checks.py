"""Transport facts for Experiments. Never infer a send from a cooldown."""

from collections import Counter, defaultdict

from app.collection.native_experiment_depth import request_endpoint
from app.storage.verified_paper import selection_key

COOLDOWN = (
    "consumer",
    "endpoint",
    "receipt_id",
    "status",
    "requested_at",
    "received_at",
    "until",
    "retry_after",
    "backoff_seconds",
)
BUDGET = (
    "limits",
    "checked_at",
    "reset_at",
    "requests_left",
    "bytes_left",
    "reserved_bytes",
    "request_bytes",
    "protected_requests",
    "protected_bytes",
)
FIELDS = ("cause", "requests", *("budget_" + name for name in BUDGET))
COLUMNS = (
    "first_full_pick",
    *("verification_" + name for name in FIELDS),
    *("execution_" + name for name in FIELDS),
    "execution_stage",
    *("execution_cooldown_" + name for name in COOLDOWN),
)


def first_picks(db, run):
    """Reconstruct only earlier studies, before filters. Never relabel a repeat."""
    seen = set()
    with db.cursor(name="historical_first_picks") as cursor:
        cursor.execute(
            """
            SELECT o.id::text, o.venue, r.canonical_game_id,r.period,r.family,r.side,r.line
            FROM public.availability_observation o
            CROSS JOIN LATERAL jsonb_to_record(o.original->'row') r(
                canonical_game_id text,period text,family text,side text,line text,liquidity jsonb)
            WHERE o.run_id=%s AND r.liquidity->>'size_status'='full_size'
            ORDER BY o.id""",
            (run,),
        )
        for row in cursor:
            key = selection_key(row)
            if key and key not in seen:
                seen.add(key)
                yield row["id"]


def _request(item, caller):
    # Earlier ledgers stored full URLs. Return only the endpoint class,
    # opaque receipt and transport facts, even when exporting an old run.
    return dict(
        consumer=caller,
        endpoint=item.get("endpoint") or request_endpoint(item.get("url", "")),
        **{
            field: item.get(field)
            for field in (
                "receipt_id",
                "requested_at",
                "received_at",
                "status",
                "retry_after",
            )
        },
    )


def _cause(reason, requests):
    if any(r["status"] == 429 for r in requests or ()):
        return "http_429"
    if reason == "exchange_rate_limited":
        return "http_429"
    if reason == "local_cooldown":
        return "cooldown"
    if reason == "rate_limited":
        # Legacy DirectReads used one label for a refusal or inherited
        # pause. An explicit empty attempt list is evidence of no send.
        if requests is not None and all(r["status"] == 200 for r in requests):
            return "cooldown"
        return "unknown_rate_limit"
    if reason in (
        "cutoff_passed",
        "dispatch_late",
        "execution_expired",
        "exchange_late",
    ):
        return "deadline"
    if reason in ("provider_budget", "provider_budget_unavailable"):
        return "local_budget"
    if reason == "capacity_unavailable":
        return "capacity"
    if reason == "stale":
        return "stale"
    if reason in (
        "timeout",
        "transport_error",
        "exchange_unavailable",
        "response_capacity",
    ):
        return reason
    return None


def project(row, prefix, reason, attempts, budget, cooldown):
    caller = "paper_execution" if prefix == "execution" else "availability"
    requests = (
        [_request(item, caller) for item in attempts] if attempts is not None else None
    )
    row[prefix + "_requests"] = requests
    # A successful response can miss its persistence window. Keep a known
    # transport failure primary and never charge sportsbook delay to the venue.
    expired = (
        row.get("paper_reason") == "execution_expired"
        if prefix == "execution"
        else row.get("exchange_timely") is False
        or row.get("reason") in ("dispatch_late", "exchange_late")
    )
    cause = _cause(reason, requests)
    # Markets keeps the independent response intact even when its book
    # expires during combined pricing or the final SQL write.
    if (not cause and prefix == "verification" and row.get("market_revision_id")
            and row.get("reason") == "stale" and row.get("disposition") == "inconclusive"
            and row.get("exchange_disposition") in ("confirmed", "price_moved", "insufficient_depth")
            and row.get("sportsbook_status") == "confirmed"):
        cause = "stale"
    row[prefix + "_cause"] = cause or ("deadline" if expired else None)
    row.update({prefix + "_budget_" + k: (budget or {}).get(k) for k in BUDGET})
    origin = "execution_cooldown_" if prefix == "execution" else "cooldown_"
    row.update({origin + k: (cooldown or {}).get(k) for k in COOLDOWN})


class Traffic:
    """Count direct physical refusals once, separately from affected checks."""

    def __init__(self):
        self.stats = defaultdict(Counter)
        self.refusals = defaultdict(set)

    def observe(self, row):
        venue = row["venue"]
        stats = self.stats[venue]
        first = bool(row.get("first_full_pick"))
        stats.update(observations=1, first=int(first))
        affected = False
        for phase in ("verification", "execution"):
            cause = row.get(phase + "_cause")
            if cause:
                stats[cause] += 1
                if cause in ("stale", "deadline"):
                    stats[phase + "_" + cause] += 1
            if cause not in ("http_429", "cooldown"):
                continue
            affected = True
            if cause == "cooldown":
                link = "cooldown_" if phase == "verification" else "execution_cooldown_"
                if not row.get(link + "receipt_id"):
                    stats["unknown_origin"] += 1
                continue
            for item in row[phase + "_requests"] or ():
                if item["status"] == 429 and (
                    item["receipt_id"] or item["requested_at"]
                ):
                    key = item["receipt_id"] or (item["endpoint"], item["requested_at"])
                    self.refusals[venue].add(key)
        stats["unique_429"] = len(self.refusals[venue])
        stats["affected_first"] += int(first and affected)
