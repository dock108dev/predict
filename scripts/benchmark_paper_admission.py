"""Exercise the storage gates incrementally on a disposable PostgreSQL 16 fixture.

Each new game gets a delivery packet, timer, revisions and real transactional
admission. Provider outcomes after the seed are authored shapes, never orders,
evidence of throughput, provider capacity or financial outcomes.
"""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import json
import os
import zlib
from time import perf_counter

from psycopg.types.json import Jsonb

from app.storage import paper_control
from app.collection import availability_worker
from app.comparison import paper_rules
from app.storage import (
    availability,
    main_decisions,
    main_measurements as measures,
    market_delivery as delivery,
    market_opportunities,
    paper_game,
    verified_paper,
)
from app.storage.current_rows import contract_id
from app.storage.sportsgameodds_reference import prepare_page
from app.storage.store import encoded, hashed, stamp
from scripts.benchmark_paper_storage import backup, export, sample
from tests.latest_board_fixture import LatestBoardFixture
from tests.main_first_fixture import now, page, publish, response, transport, verify


def log(step, **values):
    print("admission", step, json.dumps(values), flush=True)


def inputs(template, index, at):
    """Give every two-member game distinct occurrence aliases and source keys."""
    event = f"match-{index}"
    start = at + timedelta(minutes=25, microseconds=index)
    fresh = page(at, start)
    prices = prepare_page(
        replace(
            fresh,
            events=[dict(e, event_id=event) for e in fresh.events],
            quotes=[dict(q, event_id=event) for q in fresh.quotes],
        )
    )
    heads = deepcopy(template["heads"])
    for h in heads:
        row, book, link, rec = h["view"], h["book"], h["game_link"], h["record"]
        ticker = book["market_id"] + "-" + str(index)
        rec["event"].update(
            id=event, occurrence_id=event, scheduled_start=start.isoformat()
        )
        rec["quote"]["source"].update(native_event_id=event, native_market_id=ticker)
        book["contract"].update(
            starts_at=start.isoformat(), contract_id=contract_id(rec)
        )
        book.update(
            event_id=event,
            market_id=ticker,
            route=ticker,
            source_at=at.isoformat(),
            received_at=at.isoformat(),
            valid_until=(at + timedelta(seconds=30)).isoformat(),
        )
        link.update(
            canonical_game_id=hashed(event),
            sgo_event_id=event,
            sgo_start=start.isoformat(),
            native_start=start.isoformat(),
            sgo_original_start=start.isoformat(),
            sgo_prior_start=None,
        )
        row.update(id=contract_id(rec), kickoff=start.isoformat())
    return heads, prices


def publish_wave(db, run, mode, slate, price):
    at = now()
    heads = []
    references = {}
    for offers, rows in slate:
        for head in offers:
            head["book"]["levels"][0]["price"] = price
            head["view"]["revision"] = hashed([head["view"]["id"], price])
        heads.extend(offers)
        references[offers[0]["game_link"]["sgo_event_id"]] = rows
    with db.transaction():
        delivery._capture(
            db, run, at, delivery._append, source="exchange", lane="kalshi",
            members=heads, references=references, mode=mode,
        )
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        drained = delivery.drain(db, run, now())
        if not drained:
            gap = db.execute(
                "SELECT reason FROM market_delivery_gap WHERE run_id=%s", (run["id"],)
            ).fetchone()
            assert gap
            return gap["reason"]


def enroll(db, run, game):
    """No raw observation insert. The real guard locks, measures and admits the whole group."""
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        assert db.execute(
            "SELECT id FROM availability_run WHERE id=%s AND stopped_at IS NULL FOR NO KEY UPDATE",
            (run["id"],),
        ).fetchone()
        rows = db.execute(
            """SELECT id, evidence FROM paper_revision_evidence
            WHERE run_id=%s AND game=%s AND closed_at IS NULL ORDER BY id""",
            (run["id"], game),
        ).fetchall()
        assert len(rows) == 2, rows
        originals = [r["evidence"] for r in rows]
        at = now()
        group = hashed(sorted(o["economic_key"] for o in originals))
        for row, o in zip(rows, originals, strict=True):
            assert (
                o["markets"]["local"] == "consistent" and not o["markets"]["exclusion"]
            )
            o["markets"]["revision_id"] = row["id"]
            o.update(
                evaluated_at=at.isoformat(), cutoff=at.isoformat(), opportunity=group
            )
        reason = main_decisions.enroll(db, run, game, at, originals)
        if reason:
            if reason == "decision_capacity":
                needed = sum(measures._member_bytes(len(encoded(o))) for o in originals)
                free = measures.reviewer_storage(db)["decision"]["remaining_bytes"]
                log("refusal", required=needed, remaining=free)
                assert needed > free
            marked = db.execute(
                """UPDATE market_opportunity_revision SET status=%s
                WHERE id=ANY(%s) AND evidence_id IS NULL""",
                (reason, [row["id"] for row in rows]),
            )
            assert marked.rowcount == len(rows)
        return reason


def complete(db, seed, index, outcome):
    """Inject terminal response shapes only after admission commits."""
    observations = db.execute("""SELECT id, original FROM availability_observation
        WHERE disposition='pending' ORDER BY id""").fetchall()
    assert len(observations) == 2
    with db.transaction():
        for item in observations:
            o = item["original"]
            result = deepcopy(seed[o["classification"]["role"]])
            result.pop("decision", None)
            result["sportsbook"]["request_id"] = hashed([index, outcome])
            # Synthesize a fresh terminal response, including its component
            # clocks. Leaving the seed's depth deadline would expire all
            # simulated receipts together 30 seconds into the replay.
            book = result["exchange"]["book"]
            for key in book:
                if key.endswith("valid_until"):
                    book[key] = (now() + timedelta(seconds=25)).isoformat()
            if outcome == "interrupted":
                result = dict(
                    reason="worker_interrupted", sportsbook=result["sportsbook"]
                )
            elif outcome != "confirmed":
                result.update(reason=outcome, disposition=outcome)
                result["exchange"].update(reason=outcome, disposition=outcome)
            db.execute(
                """UPDATE availability_observation SET claimed_at=clock_timestamp(),
                sent_at=clock_timestamp(),response_at=clock_timestamp(),persisted_at=clock_timestamp(),
                disposition=%s,result=%s WHERE id=%s""",
                (outcome, Jsonb(result), item["id"]),
            )
        main_decisions.resolve(db)
        if outcome == "confirmed":
            (job,) = [
                o
                for o in observations
                if o["original"]["classification"]["role"] == "main"
            ]

            def persist(status, reason):
                return db.execute(
                    """UPDATE verified_paper_attempt SET claimed_at=clock_timestamp(),
                    finished_at=clock_timestamp(), status=%s, reason=%s, execution=%s
                    WHERE observation_id=%s AND status='waiting' RETURNING status""",
                    (status, reason, Jsonb(seed["execution"]), job["id"]),
                ).fetchone()

            selection = db.execute(
                "SELECT status,reason FROM verified_paper_attempt WHERE observation_id=%s",
                (job["id"],),
            ).fetchone()
            assert selection and selection["status"] == "waiting", selection
            paper_game.try_fill(db, job, persist)


def grade(db, run_id, through):
    db.execute(
        """UPDATE verified_paper_attempt SET grade=jsonb_build_object('state','pending',
        'reason','sporting_result_not_final','at',finished_at,'outcome_id',md5(pick))
        WHERE run_id=%s AND status='filled' AND grade IS NULL""",
        (run_id,),
    )
    db.execute(
        """UPDATE verified_paper_attempt SET grade=grade||jsonb_build_object(
        'state','unresolved','reason','sporting_result_score_conflict','previous_final',grade,
        'home_score',102,'away_score',93,'outcome_id',md5(pick||'corrected'))
        WHERE run_id=%s AND grade->>'state'='pending' AND observation_id %% 5=0""",
        (run_id,),
    )
    # A nonempty close with unique receipt IDs. Leave the newest games outstanding.
    frames = [dict(evidence=hashed([through, i])) for i in range(38)]
    closing = zlib.compress(encoded(dict(entry=hashed(through), frames=frames)))
    db.execute(
        """UPDATE main_paper_game SET closing_frames=%s WHERE run_id=%s AND closing_frames IS NULL
        AND game IN (SELECT main_game FROM verified_paper_attempt WHERE run_id=%s AND status='filled'
                     ORDER BY observation_id DESC OFFSET 16)""",
        (closing, run_id, run_id),
    )


def failed_outcome(index):
    if index % 100 == 0:
        return "interrupted"
    return "inconclusive" if index % 10 == 0 else "price_moved"


def simulate(owner, run, template, seed, first, count):
    started = perf_counter()
    for offset in range(first, first + count, 10):
        with owner.connect() as db:
            slate = {
                i: inputs(template, i, now())
                for i in range(offset, min(first + count, offset + 10))
            }
            failed = {i: v for i, v in slate.items() if i % 2 == 0}
            for price, group in ((".49", slate), (".47", failed), (".48", slate)):
                if not group:
                    continue
                if reason := publish_wave(
                    db, run, template["mode"], list(group.values()), price
                ):
                    return reason
                if price == ".49":
                    continue
                for i, (heads, _) in group.items():
                    game = heads[0]["game_link"]["canonical_game_id"]
                    if reason := enroll(db, run, game):
                        return reason
                    if i == first and price == ".48":
                        log("pending", **sample(db))
                    outcome = "confirmed" if price == ".48" else failed_outcome(i)
                    complete(db, seed, i, outcome)
            grade(db, run["id"], offset)
            for i, (offers, _) in slate.items():
                kickoff = stamp(offers[0]["view"]["kickoff"])
                game = offers[0]["game_link"]["canonical_game_id"]
                samples = [
                    dict(
                        id=h["view"]["id"],
                        venue="kalshi",
                        family="total",
                        period="full_game",
                        side="over",
                        line=h["book"]["contract"]["signed_line"],
                        role=role,
                        price="12/25",
                        ev="1/24",
                        revision=h["view"]["revision"],
                    )
                    for h, role in zip(offers, ("main", "alternate"), strict=True)
                ]
                assert measures.observe(db, run, game, kickoff, now(), samples) is None
            if (offset - first) % 50 == 0:
                log(
                    "progress",
                    offset=offset,
                    elapsed_s=round(perf_counter() - started, 2),
                    **sample(db),
                )


class Admission(LatestBoardFixture):
    async def asyncSetUp(self):
        pass

    async def test_capacity(self):
        count = int(os.getenv("PREDICT_ADMISSION_COUNT", "1000"))
        assert 5 <= count <= 1000
        prior = min(80, count)
        with self.connect() as db:
            baseline = sample(db)
            publish(db)
            rid = paper_control.command(db, 'enable', None, '0')["run_id"]
            template = delivery._unpack(
                db.execute("SELECT * FROM market_delivery").fetchone()
            )
            market_opportunities.maintain(db)
            async with transport(response) as native:
                await verify(db, native)
                job = verified_paper.claim(db, "kalshi")
                await availability_worker._verify_one(db, native, job)
            seed = {
                row["role"]: row["result"]
                for row in db.execute(
                    "SELECT original#>>'{classification,role}' role,result FROM availability_observation"
                )
            }
            seed["execution"] = db.execute(
                "SELECT execution FROM verified_paper_attempt WHERE status='filled'"
            ).fetchone()["execution"]
            run = dict(
                availability.active_run(db), rules=paper_rules.DEFAULTS, rule_id="0"
            )
            log("baseline", **baseline)
        assert simulate(self, run, template, seed, 1, prior) is None
        with self.connect() as db:
            paper_control.command(db, 'stop', rid)
            market_opportunities.maintain(db)
            log("history", **sample(db))
            rid = paper_control.command(db, 'enable', rid, '0')["run_id"]
            market_opportunities.maintain(db)
            run = dict(
                availability.active_run(db), rules=paper_rules.DEFAULTS, rule_id="0"
            )
        reason = simulate(self, run, template, seed, prior + 1, count)
        with self.connect() as db:
            current = sample(db)
            log(
                "endpoint",
                reason=reason,
                usage=measures.reviewer_storage(db),
                **current,
            )
            added = current["fills"] - prior - 1
            assert 0 < added < count if reason else added == count
            totals = db.execute(
                """SELECT disposition,count(*) n FROM availability_observation
                WHERE run_id=%s GROUP BY disposition""",
                (rid,),
            ).fetchall()
            outcomes = {row["disposition"]: row["n"] for row in totals}
            log("outcomes", counts=outcomes)
            assert outcomes["confirmed"] == added * 2
            assert all(n % 2 == 0 for n in outcomes.values())
            obligations = db.execute("""SELECT
                count(*) FILTER (WHERE p.status='filled' AND g.closing_frames IS NULL) AS closes,
                (SELECT count(*) FROM availability_observation WHERE disposition='interrupted') AS late
                FROM verified_paper_attempt p JOIN main_paper_game g
                ON p.run_id=g.run_id AND p.main_game=g.game""").fetchone()
            log("obligations", **obligations)
            assert current["holds"] == 3 * (
                obligations["closes"] * measures.CLOSE_LIMIT
                + obligations["late"] * measures.RESULT_LIMIT
            )
            assert not db.execute(
                "SELECT 1 FROM availability_observation WHERE disposition='pending'"
            ).fetchone()
            assert reason in (
                "decision_capacity",
                "delivery_capacity",
                "storage_pressure",
                None,
            )
            paper_control.command(db, 'stop', rid)
            market_opportunities.maintain(db)
            grade(db, rid, count)
            corrected = db.execute(
                """UPDATE verified_paper_attempt SET grade=grade||
                jsonb_build_object('state','unresolved','reason','sporting_result_score_conflict',
                'previous_final',grade,'outcome_id',md5(pick||'late')) WHERE observation_id=(
                    SELECT max(observation_id) FROM verified_paper_attempt WHERE run_id=%s
                    AND status='filled' AND grade->>'state'='pending')""",
                (rid,),
            )
            assert corrected.rowcount == 1
            log("stopped", **sample(db))
            log(
                "allocation",
                **{
                    row["relname"]: row["n"]
                    for row in db.execute("""
                SELECT relname,pg_total_relation_size(oid) AS n FROM pg_class WHERE
                    relnamespace='public'::regnamespace AND relkind='r'
                    AND pg_total_relation_size(oid) > 262144 ORDER BY n DESC""")
                },
            )
            db.execute("VACUUM (ANALYZE)")
            log("vacuum", **sample(db))
            totals = db.execute("""SELECT (SELECT count(*) FROM market_opportunity_revision) revisions,
                (SELECT count(*) FROM market_grade_history) grades,
                (SELECT count(*) FROM verified_paper_attempt WHERE status='filled') fills""").fetchone()
            links = db.execute("""SELECT count(DISTINCT opportunity_id) AS intervals,
                count(evidence_id) AS shared, count(*) FILTER (WHERE evidence_id IS NULL) AS standalone,
                (SELECT count(*) FROM paper_game_claim) AS aliases,
                (SELECT count(*) FROM availability_observation) AS members
                FROM market_opportunity_revision""").fetchone()
            assert (
                links["shared"]
                == links["members"]
                == 2 + 2 * (prior + prior // 2) + sum(outcomes.values())
            )
            assert links["aliases"] >= 4 * totals["fills"]
            log("retained", **totals, **links)
            copied = backup(self, db, **totals)
            assert copied["restored"]["holds"] == sample(db)["holds"]
            log("backup", **copied)
            log("export", **export(db, rid))
