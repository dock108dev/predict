"""One-pass paper attempt and grade projection for the availability ledger."""

from collections import Counter
from fractions import Fraction

from app.comparison.net_win import rounded_ev
from app.comparison.pregame_valuation import american, decimal_display
from . import paper_diagnostics, verified_portfolio

STATUSES = (
    "waiting",
    "checking",
    "filled",
    "unfilled",
    "abstained",
    "skipped",
    "missing",
    "contender",
)
SKIPS = ("paper_partial", "paper_duplicate", "paper_identity_unverified")
GRADE_FIELDS = (
    "state",
    "reason",
    "outcome_id",
    "observed_at",
    "home_score",
    "away_score",
    "result_head_id",
    "staked_usd",
    "expected_usd",
    "pnl_usd",
)
COLUMNS = (
    "paper_outcome",
    "paper_date",
    "paper_status",
    "paper_reason",
    "paper_pick",
    "paper_claimed_at",
    "paper_finished_at",
    "execution_requested_at",
    "execution_received_at",
    "execution_receipt",
    "execution_dispatch_ms",
    "execution_result_ms",
    "execution_modeled_net_ev_pct",
    "execution_fair_probability",
    "execution_reference_book",
    *("grade_" + key for key in GRADE_FIELDS),
)


def american_price(value):
    """Display a probability or dollar price per $1 payout without rounding the input."""
    try:
        price = Fraction(value)
    except (ArithmeticError, TypeError, ValueError):
        return None
    return american(1 / price) if 0 < price < 1 else None


def fields(row, measures, ms, *, diagnostics=True):
    attempt = row.pop("paper") or {}
    grade = attempt.get("grade") or {}
    status = attempt.get("status")
    # Distinguish a deliberate skip from a missing ledger entry. Neither can
    # substitute for an attempt or a simulated fill.
    if not status and row.get("main_classification"):
        status = "contender"
    elif not status:
        status = "skipped" if row["reason"] in SKIPS else "missing"
    terms = attempt.get("liquidity") or {}
    try:
        ev = rounded_ev(Fraction(terms["modeled_net_ev"]))
    except (KeyError, ArithmeticError, TypeError, ValueError):
        ev = None
    requested = attempt.get("requested_at")
    finished = attempt.get("finished_at")
    row.update(
        paper_status=status,
        paper_reason=attempt.get("reason") if attempt else row["reason"],
        paper_pick=attempt.get("pick"),
        paper_claimed_at=attempt.get("claimed_at"),
        paper_finished_at=finished,
        execution_requested_at=requested,
        execution_received_at=attempt.get("received_at"),
        execution_receipt=attempt.get("receipt"),
        execution_dispatch_ms=ms(row["persisted_at"], requested),
        execution_result_ms=ms(row["persisted_at"], finished) if requested else None,
        execution_modeled_net_ev_pct=(
            decimal_display(100 * ev) if ev is not None else None
        ),
        execution_fair_probability=attempt.get("probability"),
        execution_reference_book=attempt.get("book"),
    )
    row.update({"execution_" + key: terms.get(key) for key in measures})
    row.update({"grade_" + key: grade.get(key) for key in GRADE_FIELDS})
    if status == "filled" and not grade:
        row["grade_state"] = "pending"
        if attempt.get("updating"):
            row["grade_reason"] = "result_update_pending"
    verified_portfolio.project(row)
    if diagnostics:
        paper_diagnostics.project(row)


def previous_final(db, original, grade):
    """Read superseded finals only on inspection, and only for the frozen start."""
    from . import result_scope, verified_grades

    if not grade or not grade.get("outcome_id") or not original.get("game_link"):
        return None
    try:
        event = verified_grades._occurrence(original)
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    current = grade["outcome_id"]
    prior = result_scope._field(db, current, "supersedes_id")
    while prior:
        identity, value = result_scope.retained_outcome_value(db, event, prior)
        if not identity:
            break
        score = value["data"]
        if score.get("final"):
            return dict(
                outcome_id=identity,
                observed_at=score.get("observed_at"),
                home_score=score.get("home_score"),
                away_score=score.get("away_score"),
            )
        prior = value.get("supersedes_id")
    return None


class PaperReport:
    """Keep the headline on all first attempts and compare grades in the filtered slice."""

    def __init__(self):
        from .verified_grades import Totals

        self.diagnostics = paper_diagnostics.Diagnostics()
        self.totals = Totals()
        self.fills = []
        self.population = Counter()
        self.statuses = Counter()
        self.reasons = Counter()
        self.games = Counter()
        self.confirmations = Counter()
        self.decisions = {}

    def observe(self, row, selected, bands):
        self.diagnostics.observe(row, selected, bands)
        status = row["paper_status"]
        self.population[status] += 1
        if row.get("main_classification"):
            # The game overview is always run-wide. A venue filter must
            # never turn a cross-venue comparison into a single contender.
            decision = self.decisions.setdefault(row["episode"], dict(
                episode=row["episode"], game=row["canonical_game_id"], name=row["game"],
                kickoff=row["kickoff"], cutoff=row["detected_at"], contenders=0,
                states=Counter(), verified=0))
            if row.get("sportsbook_delay"):
                decision.setdefault("sportsbook_delays", {})[row["id"]] = row["sportsbook_delay"]
            decision["contenders"] += 1
            decision["verified"] += int(row["disposition"] == "confirmed")
            decision["states"][row["disposition"]] += 1
            if row.get("main_decision"):
                decision.update(comparison=row["main_decision"], id=row["id"], status=status,
                                reason=row["paper_reason"], grade=row["grade_state"],
                                risk=row["execution_modeled_stake_usd"], venue=row["venue"],
                                expected=row["execution_modeled_expected_profit_usd"],
                                effective_odds=row["execution_effective_odds"],
                                finished_at=row["paper_finished_at"])
        if not selected:
            return
        self.statuses[status] += 1
        if status == "filled":
            self.fills.append(row)
        if status not in ("filled", "contender") and row["paper_reason"]:
            self.reasons[row["paper_reason"]] += 1
        if status not in ("skipped", "missing", "contender"):
            if row["disposition"] == "confirmed":
                self.confirmations[row["venue"]] += 1
            if row.get("canonical_game_id"):
                self.games[row["canonical_game_id"]] += 1
            grade = {key: row["grade_" + key] for key in GRADE_FIELDS}
            self.totals.add(
                dict(
                    observation_id=row["id"],
                    venue=row["venue"],
                    status=status,
                    grade=grade if grade["state"] else None,
                )
            )

    def summary(self, *, start, size, sort, window):
        return dict(
            diagnostics=self.diagnostics.summary(window),
            decisions=list(self.decisions.values()),
            run_attempts=sum(
                n for k, n in self.population.items() if k not in ("skipped", "missing", "contender")
            ),
            run_filled=self.population["filled"],
            statuses=self.statuses,
            reasons=self.reasons,
            games=len(self.games),
            most_attempts_one_game=max(self.games.values(), default=0),
            confirmations=self.confirmations,
            results=self.totals.summary(),
            portfolio=verified_portfolio.summarize(
                self.fills, start=start, size=size, sort=sort
            ),
        )
