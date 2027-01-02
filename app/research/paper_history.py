"""Date-scoped Paper Trading reads within one read-only repeatable-read snapshot.

Revision discovery, admission, and purchase/grade activity use different clocks.
The cutoff covers all three, independent of filters, paging or the current owner.
"""

from collections import defaultdict
import csv
from datetime import date, datetime, time, timedelta, timezone
from io import StringIO

from app.storage import paper_configuration
from app.storage.availability import VENUES
from app.storage.native_trading_dashboard import ALTERNATE_ODDS_LIMIT
from app.storage.store import hashed, stamp

from . import availability_report as observations, paper_review_evidence
from . import market_opportunities as offers, paper_review, verified_grades, verified_portfolio, verified_report
from .workspace import SelectionError

# Bound each input ahead of expansion. Refuse an oversized scope explicitly
# rather than returning a plausible-looking denominator over a prefix.
MAX_ROWS = 20_000
DAY = timedelta(days=1)


def dates(start, end, at):
    """Convert inclusive UTC calendar dates into a half-open time range."""
    def parse(value):
        day = date.fromisoformat(value)
        if day.isoformat() != value:
            raise ValueError
        return datetime.combine(day, time.min, tzinfo=timezone.utc)

    try:
        last = parse(end if end is not None else at.astimezone(timezone.utc).date().isoformat())
        first = parse(start) if start is not None else last - 6 * DAY
        if not 0 <= (last - first).days < 366:
            raise ValueError
        return first, last + DAY
    except (ValueError, TypeError, OverflowError):
        raise SelectionError("Choose up to 366 consecutive UTC dates in YYYY-MM-DD format.") from None


def _bounded(db, sql, params):
    rows = db.execute(sql + " LIMIT %s", (*params, MAX_ROWS + 1)).fetchall()
    if len(rows) > MAX_ROWS:
        raise SelectionError("Too much paper evidence for one report. Choose a shorter date range.")
    return rows


def coverage(db, start, stop):
    """Return reviewer periods and interruptions. Worker health comes from owner state."""
    runs = _bounded(db, """SELECT id::text, started_at, stopped_at
        FROM public.availability_run WHERE settings->>'version'='markets-2'
        AND started_at<%s AND coalesce(stopped_at,transaction_timestamp())>%s
        ORDER BY started_at,id""", (stop, start))
    for row in runs:
        row["started_at"] = row["started_at"].isoformat()
        if row["stopped_at"]:
            row["stopped_at"] = row["stopped_at"].isoformat()
    ids = [row["id"] for row in runs]
    gaps = _bounded(db, """SELECT g.run_id::text,g.venue,g.reason,g.started_at,
            g.ended_at,g.missed
        FROM public.availability_gap g JOIN public.availability_run r ON r.id=g.run_id
        WHERE g.run_id=ANY(%s::uuid[]) AND g.started_at<%s
          AND coalesce(g.ended_at,r.stopped_at,transaction_timestamp())>%s
        ORDER BY g.started_at,g.run_id,g.venue,g.reason""", (ids, stop, start))
    for gap in gaps:
        observations.gap_evidence(gap)
    delivery = _bounded(db, """SELECT run_id::text,observed_at,reason FROM public.market_delivery_gap
        WHERE run_id=ANY(%s::uuid[]) AND observed_at<%s ORDER BY observed_at,run_id""", (ids, stop))
    stopped = {row["id"]: row["stopped_at"] for row in runs}
    for row in delivery:
        gaps.append(dict(run_id=row["run_id"], venue="all", reason=row["reason"],
                         delivery=True, stopped_at=stopped[row["run_id"]],
                         started_at=row["observed_at"].isoformat(), ended_at=None, missed=None))
    return runs, gaps


def _membership(db, start, stop):
    revisions = _bounded(db, """SELECT m.id,m.run_id::text,m.xmin::text AS version
        FROM public.market_opportunity_revision m JOIN public.availability_run r ON r.id=m.run_id
        WHERE r.settings->>'version'='markets-2' AND m.observed_at>=%s AND m.observed_at<%s
        ORDER BY m.id""", (start, stop))
    # EXISTS keeps a fill in scope once even when there are many corrections.
    # Include every dependency of the published grade, even a superseding
    # score head that has not yet reached the grader.
    periods = sorted({row["run_id"] for row in revisions})
    # Starting from every comparison in the selected periods makes even a
    # one-day lookup grow with the lifetime of the open owner. Select on
    # each independent clock first, including corrections to older fills.
    members = _bounded(db, """WITH wanted AS MATERIALIZED (
        SELECT a.id FROM unnest(%s::text[]) AS selected(revision)
        CROSS JOIN LATERAL (SELECT o.id FROM public.availability_observation o
            WHERE o.original ? 'markets' AND o.original#>>'{markets,revision_id}'=selected.revision
            OFFSET 0) a
        UNION SELECT id FROM public.availability_observation WHERE committed_at>=%s AND committed_at<%s
        UNION SELECT observation_id FROM public.verified_paper_attempt
            WHERE status='filled' AND finished_at>=%s AND finished_at<%s
        UNION SELECT observation_id FROM public.market_grade_history WHERE recorded_at>=%s AND recorded_at<%s
    ) SELECT * FROM (
        SELECT o.id,o.run_id::text,o.xmin::text AS observed,p.xmin::text AS paper,
            m.opportunity_id::text, m.id AS revision, m.xmin::text AS revision_version, r.stopped_at::text,
            g.outcome_id,t.state,t.last_reason,proof.id AS outcome_proof,
            m.observed_at>=%s AND m.observed_at<%s AS offered,
            o.committed_at>=%s AND o.committed_at<%s AS admitted,
            p.status='filled' AND ((p.finished_at>=%s AND p.finished_at<%s) OR EXISTS (
                SELECT 1 FROM public.market_grade_history h WHERE h.observation_id=o.id
                    AND h.recorded_at>=%s AND h.recorded_at<%s)) AS traded
        FROM wanted w JOIN public.availability_observation o ON o.id=w.id
        JOIN public.availability_run r ON r.id=o.run_id AND r.settings->>'version'='markets-2'
        LEFT JOIN public.market_opportunity_revision m ON m.run_id=o.run_id
            AND m.id=CASE WHEN o.original#>>'{markets,revision_id}' ~ '^[1-9][0-9]{0,17}$'
                THEN (o.original#>>'{markets,revision_id}')::bigint END
        LEFT JOIN public.verified_paper_attempt p ON p.observation_id=o.id AND p.run_id=o.run_id
        LEFT JOIN public.ev_experiment_game g ON g.id=p.game_id
        LEFT JOIN public.ev_experiment_task t ON t.game_id=p.game_id AND t.checkpoint='outcome'
        LEFT JOIN public.ev_experiment_record proof ON proof.id=p.grade->>'outcome_id'
            AND proof.game_id=p.game_id AND proof.kind='outcome'
        ) scoped WHERE offered OR admitted OR traded ORDER BY id""",
        ([str(row["id"]) for row in revisions],) + (start, stop) * 7)
    if any(row["revision"] is None for row in members):
        raise SelectionError("Paper comparison evidence is incomplete. Inspect the saved record in Support.")
    grades = _bounded(db, """SELECT id::text,observation_id::text,recorded_at,grade
        FROM public.market_grade_history WHERE observation_id=ANY(%s::bigint[]) ORDER BY id::bigint""",
        ([row["id"] for row in members],))
    for row in grades:
        row["recorded_at"] = row["recorded_at"].isoformat()
    return periods, revisions, members, grades


def _offers(db, periods, revisions, members, grades, *, start, stop, page, filters, export, cut, panel, locate):
    ids = [row["id"] for row in members if row["offered"]]
    attempts = [offers.attempt(row) for row in observations._records(
        db, periods, None, paper=True, ids=ids, compact=True)]
    attempts.reverse()
    ledger = offers.summarize(
        offers.revisions(db, periods, ids=[row["id"] for row in revisions]),
        attempts, grades, page=page, size=observations.PAGE_SIZE, filters=filters,
        full=export, window=(start, stop), eligible_only=panel == "offers", locate=locate)
    ledger["cut"] = cut
    ledger["panel"] = panel
    if not export:
        # A losing line can point to a decision owned by a different
        # observation, even when that winner lies outside this offer filter.
        for row in attempts:
            if row["main_decision"] and row["episode"] in ledger["decisions"]:
                ledger["decisions"][row["episode"]]["anchor_id"] = row["id"]
        offers.expand_page(db, periods, ledger["rows"], compact=True)
        visible = [attempt for item in ledger["rows"] for revision in item["revisions"]
                   for attempt in revision["attempts"]]
        for attempt in visible:
            attempt["grade_history"] = attempt["grades"]
        paper_review_evidence.expand(db, visible, ledger["decisions"].values())
    return ledger


def _locate(report, rows, locate):
    if locate:
        for index, row in enumerate(rows):
            if row["id"] == locate:
                report.update(page=index // observations.PAGE_SIZE + 1, located=True)
                break


def _decisions(db, records, filters, scope, report, export, locate):
    decisions = {}
    matched = set()
    members = defaultdict(list)
    for row in records():
        members[row["episode"]].append(int(row["id"]))
        decision = verified_report.observe_decision(decisions, row)
        if "rule_id" not in decision or row["main_decision"]:
            decision.update(id=row["id"], run_id=row["run_id"], offer_id=row["offer_id"],
                            rule_id=row["rule_id"], rules=row["paper_rules"],
                            committed_at=row["committed_at"],
                            status=row["paper_status"] if row["main_decision"] else row["disposition"])
        if observations._matches(row, filters):
            matched.add(row["episode"])
    # Count and export one comparison even if several members matched.
    cards = [row for episode, row in decisions.items() if episode in matched]
    if export:
        columns = ("id", "run_id", "episode", "game", "name", "kickoff", "committed_at",
                   "offer_id", "rule_id", "rules", "cutoff", "contenders", "verified", "states",
                   "status", "reason", "comparison", "venue", "risk", "expected", "effective_odds",
                   "finished_at", "grade")
        output = StringIO()
        writer = csv.writer(output)
        writer.writerow((*columns, *scope))
        for card in cards:
            writer.writerow([*(observations._csv_value(card.get(k)) for k in columns),
                             *(observations._csv_value(v) for v in scope.values())])
        return output.getvalue().encode()
    _locate(report, cards, locate)
    offset = (report["page"] - 1) * observations.PAGE_SIZE
    visible = cards[offset:offset + observations.PAGE_SIZE]
    if visible:
        # Fetch large observation details only for visible comparisons. Keep
        # every contender even if the filter matched only the losing side.
        ids = [key for card in visible for key in members[card["episode"]]]
        rows = {row["id"]: row for row in records(ids)}
        paper_review_evidence.expand(db, rows.values())
        for card in visible:
            anchor = rows[card["id"]]
            card.update(observation=anchor, sport=anchor.get("sport"), league=anchor["league"],
                        members=[rows[str(key)] for key in members[card["episode"]]])
            if anchor.get("main_decision"):
                card["comparison"] = anchor["main_decision"]
    return dict(decisions=visible,
                decision_count=len(cards), has_next=len(cards) > offset + observations.PAGE_SIZE)


def read(db, *, start=None, end=None, page=1, filters=None, panel="decisions", cut=None, export=False, locate=None):
    if (page > 1 or export) and not cut:
        raise SelectionError("Refresh the first page before paging or exporting paper history.")
    if not paper_configuration.installed(db):
        raise SelectionError("Paper Trading needs migration 172. Earlier evidence is available in Support.")
    at = db.execute("SELECT transaction_timestamp() AS at").fetchone()["at"]
    first, stop = dates(start, end, at)
    # The default is up to a week of complete UTC dates. Never trim an
    # explicit start or silently return a partial day.
    if start is None:
        overflow = db.execute("""SELECT observed_at FROM public.market_opportunity_revision m
            JOIN public.availability_run r ON r.id=m.run_id WHERE r.settings->>'version'='markets-2'
            AND observed_at>=%s AND observed_at<%s ORDER BY observed_at DESC OFFSET %s LIMIT 1""",
            (first, stop, MAX_ROWS)).fetchone()
        if overflow:
            next_day = overflow["observed_at"].astimezone(timezone.utc).date() + DAY
            first = min(stop - DAY, datetime.combine(next_day, time.min, tzinfo=timezone.utc))
    interval = dict(start=first.date().isoformat(), end=(stop - DAY).date().isoformat(), time_zone="UTC")
    runs, gaps = coverage(db, first, stop)
    periods, revisions, members, grades = _membership(db, first, stop)
    token = hashed([interval, runs, gaps, revisions, members, grades])
    if cut and cut != token:
        raise SelectionError("Paper history changed. Refresh the first page before continuing.")
    report = dict(**interval, cut=token, as_of=at.isoformat(), page=page, located=False if locate else None,
                  provider_requests=0,
                  has_coverage=bool(runs), gaps=gaps, measurements=True,
                  settings=dict(version="markets-2", venues=list(VENUES),
                                alternate_odds_limit=ALTERNATE_ODDS_LIMIT))
    filters = filters or {}
    if panel in ("offers", "audit"):
        paper_review.validate(filters)
        ledger = _offers(db, periods, revisions, members, grades, start=first, stop=stop,
                         page=page, filters=filters, export=export, cut=token, panel=panel, locate=locate)
        if export:
            return offers.interval_csv(ledger, token, dict(filters, **interval, panel=panel)).encode()
        active = next((row for row in runs if row["stopped_at"] is None), None)
        ledger["frontier"] = (offers._frontier(db, active["id"], at) if active and first <= at < stop
                              else dict(gap=None, pending=False, lanes=[]))
        return dict(report, page=ledger["page"], located=ledger["located"],
                    offers_only=True, paper=True, market_opportunities=ledger)

    trades = panel in ("trades", "results")
    selected = [row for row in members if row["traded" if trades else "admitted"]]
    periods = sorted({row["run_id"] for row in selected})
    history = defaultdict(list)
    for grade in grades:
        history[grade["observation_id"]].append(grade)

    def records(ids=None):
        for row in observations._records(db, periods, None, paper=True, export=export and trades,
                                         ids=[row["id"] for row in selected] if ids is None else ids):
            # Preserve the original grade trail when a later correction is
            # the only reason this earlier purchase is in the date range.
            row["grade_history"] = history[row["id"]]
            row["paper_date"] = stamp(row["committed_at"]).astimezone(timezone.utc).date().isoformat()
            yield row

    scope = dict(cut=token, filters=dict(filters, **interval, trades=trades))
    if not trades:
        decisions = _decisions(db, records, filters, scope, report, export, locate)
        return decisions if export else dict(report, paper=decisions)
    if export:
        origins = {str(row["revision"]): row["opportunity_id"] for row in selected}
        fills = list(records())
        verified_portfolio.sort_fills(fills, filters.get("sort", "newest"))
        with observations._export(fills, filters, paper=True, origins=origins, scope=scope) as file:
            return file.read()
    fills = [row for row in records() if observations._matches(row, filters)]
    sort = filters.get("sort", "newest")
    if locate:
        target = next((row for row in fills if row["id"] == locate), None)
        if target:
            section = verified_portfolio.section(target)
            group = [row for row in fills if verified_portfolio.section(row) == section]
            verified_portfolio.sort_fills(group, sort)
            _locate(report, group, locate)
            report["located_section"] = section
    portfolio = verified_portfolio.summarize(
        fills, start=(report["page"] - 1) * observations.PAGE_SIZE, size=observations.PAGE_SIZE, sort=sort)
    visible = portfolio["active"]["rows"] + portfolio["settled"]["rows"]
    performance = portfolio["performance"]
    if panel == "results" and performance["count"] == 1:
        # The only comparable fill might follow many pushes on a later page.
        key = performance["series"][0]["id"]
        single = next((row for row in visible if row["id"] == key), None)
        if single is None:
            single = next(row for row in fills if row["id"] == key)
            visible.append(single)
        performance["single"] = single
    paper_review_evidence.expand(db, visible)
    results = verified_grades.summary(dict(
        status=row["paper_status"], venue=row["venue"],
        grade={key: row["grade_" + key] for key in verified_report.GRADE_FIELDS}
    ) for row in fills)
    return dict(report, paper=dict(portfolio=portfolio, results=results, run_filled=len(selected)))
