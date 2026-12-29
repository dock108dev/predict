"""Markets intervals, committed revisions and their independent verification attempts."""

from collections import Counter, defaultdict
import csv
from io import TextIOWrapper
import json

from app.storage.store import hashed
from . import verified_grades
from .workspace import SelectionError

CONCLUSIVE = {"confirmed", "price_moved", "insufficient_depth", "edge_below_threshold"}
ATTEMPT_COLUMNS = ("market_revision_id", "opportunity_id", "markets_ev", "purchase_range", "execution_reason")
REVISION_COLUMNS = ("id", "run_id", "opportunity_id", "game", "offer_id", "selection_key", "cause",
                    "observed_at", "purchase_range", "status", "closed_at", "close_reason", "original")
INTERVAL_COLUMNS = ("run_id", "opportunity_id", "game", "offer_id", "selection_key", "origin_revision_id",
                    "latest_revision_id", "observed_at", "venue", "outcome", "reason", "name", "family",
                    "side", "line", "revision_count", "attempt_count", "purchase_range", "verified",
                    "covered", "range_covered", "qualified", "selected", "filled",
                    "range_gap_revision_id", "range_gap_attempt_id", "range_gap_reason", "range_gap_missing")
GRADE_COLUMNS = ("id", "observation_id", "recorded_at", "grade")


def revisions(db, run_id, *, full=False):
    # The export carries the original witnesses. Do not deserialize full L2 books
    # or duplicate their bytes in the ordinary report.
    columns = """original#>>'{row,game}' AS name, original#>>'{row,venue}' AS venue,
        original#>>'{row,selection_label}' AS selection_label, original#>>'{row,kickoff}' AS kickoff,
        original#>>'{row,family}' AS family, original#>>'{row,line}' AS line,
        original#>>'{row,side}' AS side"""
    with db.cursor(name="markets_revisions") as cursor:
        cursor.execute("""SELECT id::text, run_id::text, opportunity_id::text, game, offer_id,
            selection_key, cause, observed_at, purchase_range, status, closed_at, close_reason, """
            + ("original" if full else columns) + """
            FROM public.market_opportunity_revision WHERE run_id=%s ORDER BY id::bigint""", (run_id,))
        for record in cursor:
            for clock in ("observed_at", "closed_at"):
                if record[clock]:
                    record[clock] = record[clock].isoformat()
            yield record


def _page_evidence(db, run_id, rows):
    # Fetch terms for the visible page only. Exports stream complete original
    # evidence separately, without decoding it again for the summary.
    wanted = {int(r["id"]): r for item in rows for r in item["revisions"]}
    if not wanted:
        return
    for record in db.execute("""SELECT id, original->'markets' AS markets,
        original#>'{row,liquidity}' AS terms, original#>>'{row,period}' AS period,
        original#>>'{row,revision}' AS revision, original#>>'{book,received_at}' AS received_at,
        original#>>'{book,source_at}' AS source_at, original#>>'{book,levels,0,quantity}' AS quantity,
        original#>>'{book,levels,0,price}' AS price, original->'reference' AS reference,
        original#>>'{classification,role}' AS role
        FROM public.market_opportunity_revision WHERE run_id=%s AND id=ANY(%s)""", (run_id, list(wanted))):
        wanted[record.pop("id")].update(record)


def _frontier(db, run_id, at):
    lanes = db.execute("""SELECT lane,
        coalesce(max(position) FILTER (WHERE endpoint='published'),0) AS published,
        coalesce(max(position) FILTER (WHERE endpoint='consumed'),0) AS consumed
        FROM public.market_delivery_cursor WHERE run_id=%s GROUP BY lane ORDER BY lane""", (run_id,)).fetchall()
    gap = db.execute("""SELECT observed_at,reason FROM public.market_delivery_gap
        WHERE run_id=%s""", (run_id,)).fetchone()
    if gap:
        gap["observed_at"] = gap["observed_at"].isoformat()
    due = db.execute("""SELECT EXISTS (SELECT 1 FROM public.market_delivery_timer
        WHERE run_id=%s AND due_at<=%s) AS due""", (run_id, at)).fetchone()["due"]
    return dict(lanes=lanes, gap=gap, pending=due or any(r["published"] != r["consumed"] for r in lanes))


def _grades(db, run_id):
    rows = db.execute("""SELECT h.id::text, h.observation_id::text,h.recorded_at,h.grade
        FROM public.market_grade_history h JOIN public.availability_observation o ON o.id=h.observation_id
        WHERE o.run_id=%s ORDER BY h.id""", (run_id,)).fetchall()
    for row in rows:
        row["recorded_at"] = row["recorded_at"].isoformat()
    return rows


def attempt(row):
    # Claims, budgets and HTTP successes do not establish dispatch. Interrupted
    # workers can retain an outbound clock without getting a response.
    sent = row["exchange_sent_at"] or row["sent_at"]
    both = bool(sent and row["sportsbook_requested_at"])
    disposition = row["disposition"]
    decision = row["main_decision"] or {}
    selected = bool(decision.get("winner") and decision["winner"] == row["offer_id"])
    conclusive = both and disposition in CONCLUSIVE
    paper = row["paper_status"]
    if disposition == "stopped":
        outcome = "stopped"
    elif disposition in ("checking", "pending"):
        outcome = "pending"
    elif not both:
        outcome = "blocked"
    elif not conclusive:
        outcome = "inconclusive"
    elif disposition != "confirmed":
        outcome = "economic_skip"
    elif not selected:
        outcome = "unselected"
    elif paper == "filled":
        outcome = "filled"
    else:
        outcome = "execution_pending" if paper in ("checking", "waiting") else "execution_failed"
    reason = row["paper_reason"] if selected else row["reason"] or disposition
    if outcome == "blocked":
        # A sent leg's result cannot explain a missing peer. Preserve an
        # explicit interruption or deadline, otherwise leave the cause unknown.
        reason = ((row.get("exchange_reason") if not sent else None)
                  or (row.get("sportsbook_reason") if not row["sportsbook_requested_at"] else None))
        if not reason and disposition in ("interrupted", "late"):
            reason = row.get("reason") or disposition
        if not reason or reason in CONCLUSIVE:
            reason = "unknown"
    return dict(row, outcome=outcome, explanation=reason, both=both, selected=selected,
                conclusive=conclusive, qualified=conclusive and disposition == "confirmed")


def _outcome(last, attempts):
    # One bought ticket stays visible even if later revisions were ineligible
    # for a second purchase. No other past decision hides a new revision.
    for member in attempts:
        if member["outcome"] == "filled":
            return "filled", member["grade_state"]
    if last["attempts"]:
        member = last["attempts"][-1]
        return member["outcome"], member["explanation"]
    status = last["status"]
    if status == "checking":
        return "inconclusive", "missing_verification_attempt"
    if status in ("queued", "comparison_pending"):
        return "pending", status
    if status in ("superseded", "stopped", "already_filled", "purchase_closed"):
        return status, last["close_reason"] or status
    return "blocked", status


def _range_gap(interval, changes):
    """Explain the last in-range revision once, even after a weaker update."""
    revision = member = reason = missing = None
    if interval["purchase_range"] and not interval["range_covered"]:
        revision = next(c for c in reversed(changes) if c["purchase_range"])
        if revision["attempts"]:
            member = revision["attempts"][-1]
            exchange = member.get("exchange_sent_at") or member.get("sent_at")
            sports = member.get("sportsbook_requested_at")
            missing = "sportsbook" if exchange else "exchange" if sports else "both"
            reason = member["explanation"] if member["outcome"] == "blocked" else member["outcome"]
        else:
            reason = revision["status"] or "unknown"
            if reason == "checking":
                reason = "missing_verification_attempt"
            missing = "both"
    interval.update(range_gap_revision_id=revision["id"] if revision else None,
                    range_gap_attempt_id=member["id"] if member else None,
                    range_gap_reason=reason, range_gap_missing=missing)


def _ratio(n, d):
    return dict(numerator=n, denominator=d)


def summarize(changes, attempts, grades, *, page=1, size=25, filters=None, full=False):
    """Count each level independently before joining one-to-many evidence."""
    filters = filters or {}
    members = defaultdict(list)
    groups = {}
    requests = {}
    revisions_by_id = {}
    intervals = defaultdict(list)
    for change in changes:
        change["attempts"] = []
        revisions_by_id[change["id"]] = change
        intervals[change["opportunity_id"]].append(change)
    history = defaultdict(list)
    for grade in grades:
        history[grade["observation_id"]].append(grade)
    for member in attempts:
        revision = revisions_by_id.get(member["market_revision_id"])
        if not revision:
            raise SelectionError("A verification attempt is missing its Markets revision.")
        revision["attempts"].append(member)
        members[revision["opportunity_id"]].append(member)
        member["grades"] = history[member["id"]]
        if member["main_decision"]:
            groups[member["episode"]] = member["main_decision"]
    for member in attempts:
        choice = groups.get(member["episode"])
        if member["outcome"] == "unselected":
            if choice:
                member["explanation"] = choice["reason"]
            else:
                member.update(outcome="comparison_pending", explanation="comparison_pending")
    summaries = []
    for key, changes in intervals.items():
        first, last = changes[0], changes[-1]
        checks = members[key]
        outcome, reason = _outcome(last, checks)
        interval = {k: first[k] for k in ("run_id", "opportunity_id", "game", "offer_id", "selection_key",
                    "observed_at", "venue", "name", "family", "side", "line", "selection_label")}
        interval.update(kickoff=first.get("kickoff"), origin_revision_id=first["id"], latest_revision_id=last["id"],
                        outcome=outcome, reason=reason, revision_count=len(changes), attempt_count=len(checks),
                        purchase_range=any(c["purchase_range"] for c in changes),
                        covered=any(m["both"] for m in checks),
                        range_covered=any(c["purchase_range"] and any(m["both"] for m in c["attempts"])
                                          for c in changes),
                        verified=any(m["conclusive"] for m in checks),
                        qualified=any(m["qualified"] for m in checks), selected=any(m["selected"] for m in checks),
                        filled=outcome == "filled", skipped=any(m["outcome"] == "economic_skip" for m in checks))
        _range_gap(interval, changes)
        if filters.get("gap") and not interval["range_gap_reason"]:
            continue
        if filters.get("game") and filters["game"] != interval["game"]:
            continue
        if filters.get("venue") and filters["venue"] != interval["venue"]:
            continue
        if filters.get("outcome") and filters["outcome"] != outcome:
            continue
        search = filters.get("search", "").casefold().strip()
        if search and not any(search in str(interval[k]).casefold() for k in
                              ("name", "selection_label", "family", "line", "side", "reason", "opportunity_id")):
            continue
        summaries.append(interval)
    summaries.sort(key=lambda s: int(s["latest_revision_id"]), reverse=True)
    checked = [a for s in summaries for a in members[s["opportunity_id"]]]
    for member in checked:
        if member["sportsbook_requested_at"] and member["sportsbook_request_id"]:
            request = member["sportsbook_request_id"]
            if requests.get(request) is None:
                requests[request] = member["sportsbook_credits"]
    counts = {key: sum(s[key] for s in summaries) for key in (
        "covered", "purchase_range", "range_covered", "verified", "qualified", "selected", "filled", "skipped"
    )}
    outcomes = Counter(s["outcome"] for s in summaries)
    counts.update(opportunities=len(summaries), revisions=sum(s["revision_count"] for s in summaries),
                  attempts=len(checked), groups=len({m["episode"] for m in checked}),
                  both=sum(m["both"] for m in checked), conclusive=sum(m["conclusive"] for m in checked),
                  blocked=outcomes["blocked"], inconclusive=outcomes["inconclusive"],
                  sportsbook_requests=len(requests), known_credits=sum(n or 0 for n in requests.values()),
                  unknown_charges=sum(n is None for n in requests.values()))
    totals = verified_grades.summary(dict(
        status=m["paper_status"], venue=m["venue"],
        grade={k.removeprefix("grade_"): v for k,v in m.items() if k.startswith("grade_")}
    ) for m in checked if m["selected"])["overall"]
    counts.update(settled=totals["graded"]+totals["pushes"]+totals["voids"], pending_results=totals["pending"],
                  unresolved=totals["unresolved"])
    metrics = dict(
        discovery_completeness=_ratio(None, None),
        verification_coverage=_ratio(counts["covered"], counts["opportunities"]),
        purchase_range_verification_coverage=_ratio(counts["range_covered"], counts["purchase_range"]),
        verification_conclusiveness=_ratio(counts["conclusive"], counts["both"]),
        execution_success=_ratio(sum(m["paper_status"] == "filled" for m in checked),
                                 sum(m["selected"] for m in checked)),
    )
    # Group by occurrence, not game label. A single venue-wide number
    # can hide a game with no timely purchase-range checks.
    splits = []
    for field in ("game", "venue"):
        grouped = {}
        for item in summaries:
            key = item[field]
            group = grouped.setdefault(key, dict(dimension=field, key=key, kickoff=item["kickoff"] if field=="game" else None,
                label=item["name"] if field=="game" else key, opportunities=0, covered=0,
                purchase_range=0, range_covered=0, range_uncovered_reasons=Counter()))
            if reason := item["range_gap_reason"]:
                group["range_uncovered_reasons"][reason] += 1
            group["opportunities"] += 1
            for measure in ("covered", "purchase_range", "range_covered"):
                group[measure] += item[measure]
        splits.extend(grouped.values())
    start = (page - 1) * size
    rows = summaries if full else summaries[start:start+size]
    decisions = {}
    for item in rows:
        item["revisions"] = intervals[item["opportunity_id"]]
        for m in members[item["opportunity_id"]]:
            if m["episode"] in groups:
                decisions[m["episode"]] = groups[m["episode"]]
    return dict(counts=counts, outcomes=outcomes, metrics=metrics, rows=rows, decisions=decisions, results=totals, splits=splits,
                range_uncovered_reasons=Counter(s["range_gap_reason"] for s in summaries if s["range_gap_reason"]),
                uncovered_reasons=Counter(s["reason"] for s in summaries if not s["covered"]),
                attempt_outcomes=Counter(m["outcome"] for m in checked), page=page,
                has_next=start+size < len(summaries), filters=filters)


def read(db, run, at, attempts, gaps, **options):
    grades = _grades(db, run["id"])
    frontier = _frontier(db, run["id"], at)
    changes = list(revisions(db, run["id"]))
    # A mutable correction or a late leg invalidates the read even if no new
    # observation has been admitted. Never splice two cuts together.
    cut = hashed([run["id"], run["settings"], run["stopped_at"], frontier, gaps, grades,
                  [[r["id"], r["status"], r["closed_at"], r["close_reason"]] for r in changes],
                  attempts])
    report = summarize(changes, attempts, grades, **options)
    if not options["full"]:
        _page_evidence(db, run["id"], report["rows"])
    report.update(frontier=frontier, cut=cut)
    return report


def archive_tables(archive, db, report, csv_value):
    """All evidence comes from the same read-only transaction as the report."""
    run = report["run"]
    ledger = report["market_opportunities"]
    file_counts = {"opportunities.csv": report["total"]}

    def write(name, columns, rows):
        n = 0
        with archive.open(name, "w") as output, TextIOWrapper(output, encoding="utf-8", newline="") as text:
            writer = csv.writer(text)
            writer.writerow(columns)
            for row in rows:
                writer.writerow(csv_value(row[key]) for key in columns)
                n += 1
        file_counts[name] = n

    rows = ledger["rows"]
    write("intervals.csv", INTERVAL_COLUMNS, rows)
    write("revisions.csv", REVISION_COLUMNS, revisions(db, run["id"], full=True))
    write("grades.csv", GRADE_COLUMNS, _grades(db, run["id"]))
    groups = defaultdict(list)
    requests = {}
    fills = []
    for item in rows:
        for revision in item["revisions"]:
            for member in revision["attempts"]:
                mid = member["id"]
                groups[member["episode"]].append(mid)
                if member["paper_status"] == "filled":
                    fills.append(member)
                calls = [(member["venue"], phase, req["receipt_id"], req["requested_at"], None)
                         for phase in ("verification", "execution")
                         for req in member[phase + "_requests"] or ()]
                calls.append(("sportsgameodds", "verification", member["sportsbook_request_id"],
                              member["sportsbook_requested_at"], member["sportsbook_credits"]))
                for provider, phase, rid, sent, credits in calls:
                    if not sent:
                        continue
                    request = requests.setdefault((provider, rid or (mid, phase, sent)),
                        dict(provider=provider, phase=phase, request_id=rid, requested_at=sent,
                             credits=credits, members=[]))
                    request["members"].append(mid)
                    if request["credits"] is None:
                        request["credits"] = credits
    write("groups.csv", ("episode", "members", "decision"),
          (dict(episode=key, members=ids, decision=ledger["decisions"].get(key)) for key, ids in groups.items()))
    write("requests.csv", ("provider", "phase", "request_id", "requested_at", "credits", "members"),
          requests.values())
    write("fills.csv", ("id", "market_revision_id", "offer_id", "paper_finished_at", "execution_receipt",
          "execution_modeled_stake_usd", "execution_modeled_expected_profit_usd", "grade_state",
          "grade_result_head_id", "grade_pnl_usd"), fills)
    manifest = dict(version="markets-1", cut=ledger["cut"], as_of=report["as_of"],
                    run_id=run["id"], settings=run["settings"], scope="full_run", filters={},
                    time_zone="America/New_York", frontier=ledger["frontier"], gaps=report["gaps"],
                    file_counts=file_counts, metrics=ledger["metrics"],
                    range_uncovered_reasons=ledger["range_uncovered_reasons"],
                    definitions=dict(intervals="One row per observed positive opportunity",
                                     revisions="Every material positive Markets revision",
                                     opportunities="One row per admitted comparison member",
                                     grades="Grade versions by fill in recorded order"))
    archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, allow_nan=False))
