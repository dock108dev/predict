"""Read-only outcomes from saved first attempts, including unanswered checks."""

from collections import Counter, defaultdict
from datetime import timedelta
from zoneinfo import ZoneInfo

from app.storage.store import stamp

EASTERN = ZoneInfo("America/New_York")
OUTCOMES = (
    "filled",
    "economic_rejection",
    "incomplete_verification",
    "execution_failed",
    "verification_pending",
    "execution_pending",
    "skipped",
    "missing",
    "contender",
)


def _legs(row):
    return (
        row["exchange_disposition"] == "confirmed" and row["exchange_timely"] is True,
        row["sportsbook_status"] == "confirmed" and row["sportsbook_timely"] is True,
    )


def _verified(row):
    return (
        row["verification"] == "combined"
        and row["disposition"] == "confirmed"
        and row["timely"] is True
        and row["edge_survives"] is True
        and all(_legs(row))
    )


def _exchange_declined(row):
    # The exchange verifier validates identity and freshness independently.
    # A truncated ladder never proves a shortage. These size statuses require
    # an above-limit ask, an explicitly empty book or complete eligible depth.
    if row["exchange_timely"] is not True or not row["checked_receipt"]:
        return False
    if row["exchange_disposition"] == "price_moved":
        return row["price_available"] is False and row["checked_size_status"] in (
            "above_limit",
            "confirmed_empty",
        )
    return (
        row["exchange_disposition"] == "insufficient_depth"
        and row["sufficient_depth"] is False
        and row["checked_size_status"] == "partial_size"
    )


def outcome(row):
    """Explain the saved result without changing its primary status or reason."""
    status = row["paper_status"]
    if status in ("skipped", "missing", "filled", "contender"):
        return status
    if row.get("main_decision") and not row["main_decision"].get("winner"):
        return ("economic_rejection" if row["main_decision"]["reason"] == "no_verified_choice"
                else "incomplete_verification")
    # Paper maintenance may lag a terminal verification decision.
    waiting = status in ("waiting", "checking")
    if waiting and row["disposition"] in ("pending", "checking"):
        return "verification_pending"
    if _verified(row):
        return "execution_pending" if waiting else "execution_failed"
    if _exchange_declined(row) or (
        row["disposition"] == "edge_below_threshold"
        and row["timely"] is True
        and row["edge_survives"] is False
        and all(_legs(row))
    ):
        return "economic_rejection"
    return "incomplete_verification"


def _day(value):
    return stamp(value).astimezone(EASTERN).date()


def project(row):
    row["paper_outcome"] = outcome(row)
    row["paper_date"] = _day(row["committed_at"]).isoformat()


class Diagnostics:
    """Use the same filtered, unpaginated observations for every breakdown."""

    def __init__(self):
        self.total = Counter()
        self.groups = defaultdict(lambda: defaultdict(Counter))
        self.labels = {}
        self.failures = defaultdict(Counter)
        self.filled_games = set()
        self.last = None

    def observe(self, row, selected, bands):
        at = stamp(row["committed_at"])
        if self.last is None or self.last < at:
            self.last = at
        if not selected:
            return
        result = row["paper_outcome"]
        game = row.get("canonical_game_id") or "unknown"
        self.labels.setdefault(game, dict(game=row["game"], kickoff=row["kickoff"]))
        values = Counter(
            observed=1, full_size=int(row["original_size_status"] == "full_size")
        )
        values[result] += 1
        if result == "skipped":
            skip = row["paper_reason"]
            if (
                skip == "paper_partial"
                and row["original_size_status"] != "partial_size"
            ):
                skip = "unknown_size"
            values[skip or "unknown_skip"] += 1
        elif result not in ("missing", "contender"):
            self._attempt(row, values)
        if result == "filled":
            if row.get("canonical_game_id"):
                self.filled_games.add(game)
            day = _day(row["paper_finished_at"]).isoformat()
            self.groups["date"][day]["purchases"] += 1
        self.total.update(values)
        for dimension, label in dict(bands, date=row["paper_date"], game=game).items():
            self.groups[dimension][label or "unknown"].update(values)

    def _attempt(self, row, values):
        exchange, sports = _legs(row)
        passed = _verified(row) and (not row.get("main_decision") or bool(row["main_decision"]["winner"]))
        result = row["paper_outcome"]
        values.update(
            attempts=1,
            price=int(
                row["price_available"] is True and row["exchange_timely"] is True
            ),
            exchange=int(exchange),
            sportsbook=int(sports),
            both=int(exchange and sports),
            verified=int(passed),
            conclusive=int(passed or result == "economic_rejection"),
            execution_sent=int(passed and bool(row.get("execution_requested_at"))),
            verified_fills=int(passed and result == "filled"),
        )
        if result == "verification_pending":
            return
        if not exchange:
            self._failure(row, "exchange")
        if not sports:
            self._failure(row, "sportsbook")
        if not exchange and not sports:
            values["both_unconfirmed"] += 1
        if result == "execution_failed":
            self.failures["execution"][row["paper_reason"] or "unknown"] += 1
        if row.get("main_decision") and not row["main_decision"].get("winner"):
            self.failures["comparison"][row["main_decision"]["reason"]] += 1
        elif exchange and sports and not passed:
            reason = row["reason"]
            if row["disposition"] == "confirmed":
                reason = "verification_evidence_incomplete"
            self.failures["combined"][reason or "unknown"] += 1

    def _failure(self, row, name):
        reason = row[name + "_reason"]
        if row[name + "_timely"] is False:
            if reason in (None, "confirmed"):
                reason = name + "_late"
            elif not reason.endswith("_late") and reason != "late":
                reason += "_late"
        self.failures[name][
            reason if reason and reason != "confirmed" else "unknown"
        ] += 1

    def summary(self, window=None):
        if window:
            start, end, pinned, gaps = window
            # An observation ID pins membership, not a historical grade snapshot.
            if pinned:
                end = self.last or start
            day = _day(start)
            while day <= _day(end):
                bucket = self.groups["date"][day.isoformat()]
                bucket["partial"] = day in (_day(start), _day(end))
                day += timedelta(days=1)
            for gap in gaps:
                if stamp(gap["started_at"]) > stamp(end):
                    continue
                day = max(_day(start), _day(gap["started_at"]))
                last = min(_day(end), _day(gap["ended_at"] or end))
                while day <= last:
                    self.groups["date"][day.isoformat()]["gaps"] += 1
                    day += timedelta(days=1)
        return dict(
            total=self.total,
            groups=self.groups,
            games=self.labels,
            filled_games=len(self.filled_games),
            failures=self.failures,
        )
