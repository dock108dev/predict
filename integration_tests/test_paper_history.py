"""Synthetic Markets prices, independent cash arithmetic and a late correction."""

import csv
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from io import StringIO
import json
from unittest.mock import patch

from app.collection import availability_worker, sgo_game_results
from app.collection.sportsgameodds_adapter import parse_page
from app.comparison.paper_rules import DEFAULTS
from app.research import availability_report, experiment, paper_history, verified_grades
from app.research.workspace import SelectionError
from app.storage import market_delivery, market_opportunities, paper_configuration, verified_paper
from app.storage.paper_control import command
from app.storage.store import encoded, stamp
from tests.availability_fixture import legacy_control
from tests.latest_board_fixture import LatestBoardFixture
from tests.main_first_fixture import publish, response, transport, verify
from tests.test_availability_sportsbook import body


def read(db, **scope):
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        result = paper_history.read(db, **scope)
        if isinstance(result, bytes):
            return list(csv.DictReader(StringIO(result.decode())))
        # Exercise the exact transport encoding, including PG dates and IDs.
        return json.loads(encoded(result))


def score(db, start, minutes, points):
    at = start + timedelta(minutes=minutes)
    data = json.loads(body(start, kickoff=start))
    event = data["data"][0]
    event["status"].update(completed=True, started=True, finalized=True, ended=True)
    event["teams"]["home"]["score"] = points
    event["teams"]["away"]["score"] = "4"
    page = parse_page(json.dumps(data).encode(), at.isoformat())
    games = sgo_game_results.observations(page, known_at=at.isoformat())
    assert experiment.observe_outcomes(db, games, at=at)["matched"] == 1
    assert verified_grades.grade_batch(db) == 1


class PaperHistory(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            db.execute("""TRUNCATE availability_run, paper_rule, ev_experiment_game, native_trading_offer,
                native_trading_snapshot, current_event, sgo_quote_revision CASCADE""")

    async def test_disabled_and_empty_with_busy_range_paging(self):
        with self.connect() as db:
            empty = read(db, panel="audit")
            assert stamp(empty["as_of"]).astimezone(timezone.utc).date().isoformat() == empty["end"]
            assert (datetime.fromisoformat(empty["end"]) - datetime.fromisoformat(empty["start"])).days == 6
            assert not empty["has_coverage"]
            ledger = empty["market_opportunities"]
            assert ledger["counts"]["opportunities"] == 0
            assert ledger["metrics"]["discovery_completeness"]["denominator"] is None
            assert read(db, panel="trades")["paper"]["portfolio"]["performance"]["pnl_usd"] is None
            for dates in ({"start": "2026-02-29"}, {"end": "20260601"},
                          {"start": "2026-01-01", "end": "2027-01-02"},
                          {"start": "2026-01-02", "end": "2026-01-01"}):
                self.assertRaises(SelectionError, read, db, **dates)

            publish(db, minutes=120, alternate=False)
            run = command(db, "enable", None, "0")["run_id"]
            market_opportunities.maintain(db)
            command(db, "stop", run)
            market_opportunities.maintain(db)
            db.execute("""INSERT INTO market_opportunity_revision
                (run_id,opportunity_id,game,offer_id,selection_key,cause,observed_at,economic_key,
                purchase_range,original,status,closed_at,close_reason)
                SELECT run_id,gen_random_uuid(),game,offer_id,selection_key,'extra-'||n,observed_at,
                    economic_key,purchase_range,original,status,closed_at,close_reason
                FROM market_opportunity_revision CROSS JOIN generate_series(1,50) n""")
            db.execute("""INSERT INTO availability_gap(run_id,venue,reason,started_at)
                SELECT id,'kalshi','source_paused',started_at FROM availability_run""")
            with patch.object(paper_history, "MAX_ROWS", 50):
                self.assertRaisesRegex(SelectionError, "shorter date range", read, db, panel="audit")
                with db.transaction(force_rollback=True):
                    db.execute("""UPDATE market_opportunity_revision SET observed_at=observed_at-interval '2 days'
                        WHERE cause LIKE 'extra-%'""")
                    recent = paper_history.read(db, panel="audit")
                    assert recent["market_opportunities"]["outcomes"] == {"screened_out": 1}
                    assert (datetime.fromisoformat(recent["end"]) - datetime.fromisoformat(recent["start"])).days == 1
                    self.assertRaisesRegex(SelectionError, "shorter date range", paper_history.read, db, panel="audit",
                                           start=empty["start"], end=empty["end"])
            first = read(db, panel="audit")
            assert first["market_opportunities"]["outcomes"] == {"screened_out": 51}
            assert first["market_opportunities"]["counts"]["blocked"] == 0
            assert first["has_coverage"] and first["gaps"][0]["reason"] == "source_paused"
            cut = first["cut"]
            # Every positive here is two hours before kickoff. No paper window has opened.
            eligible = read(db, panel="offers", cut=cut)["market_opportunities"]
            assert eligible["counts"]["opportunities"] == 0 and not eligible["has_next"]
            assert not read(db, panel="offers", cut=cut, export=True)
            self.assertRaises(SelectionError, read, db, panel="audit", page=2)
            pages = [first] + [read(db, panel="audit", cut=cut, page=i) for i in (2, 3)]
            ledgers = [p["market_opportunities"] for p in pages]
            assert [len(v["rows"]) for v in ledgers] == [25, 25, 1]
            assert [v["has_next"] for v in ledgers] == [True, True, False]
            assert all(v["counts"]["opportunities"] == 51 for v in ledgers)
            ids = [r["opportunity_id"] for view in ledgers for r in view["rows"]]
            assert len(set(ids)) == 51
            assert [item["opportunity_id"] for item in read(db, panel="audit", export=True, cut=cut)] == ids
            db.execute("UPDATE market_opportunity_revision SET status='superseded' WHERE cause='extra-1'")
            self.assertRaises(SelectionError, read, db, panel="audit", cut=cut, page=2)
            self.assertRaises(SelectionError, read, db, panel="audit", cut=cut, export=True)

    async def test_alternate_search_retains_whole_comparison_and_one_csv_row(self):
        with self.connect() as db:
            publish(db)
            command(db, "enable", None, "0")
            market_opportunities.maintain(db)
            async with transport(response) as native:
                await verify(db, native)
                job = verified_paper.claim(db, "kalshi")
                await availability_worker._verify_one(db, native, job)
            filters = {"search": "Over 8.5"}
            report = read(db, filters=filters)
            assert report["paper"]["decision_count"] == 1
            card, = report["paper"]["decisions"]
            assert card["contenders"] == 2 and card["status"] == "filled"
            exported, = read(db, filters=filters, cut=report["cut"], export=True)
            assert exported["id"] == str(job["id"])
            assert json.loads(exported["comparison"])["winner"] == job["original"]["row"]["id"]
            assert json.loads(exported["rules"]) == DEFAULTS

    async def test_one_over_7_5_across_policies_rules_restart_and_late_correction(self):
        with self.connect() as db:
            kickoff = publish(db, alternate=False)
            offer = db.execute("SELECT id FROM native_trading_offer").fetchone()["id"]
            legacy = legacy_control(db, "start_markets", None)["run_id"]
            market_opportunities.maintain(db)
            command(db, "stop", legacy)
            market_opportunities.maintain(db)
            assert db.execute("SELECT count(*) n FROM market_opportunity_revision").fetchone()["n"] == 1
            assert not read(db, panel="audit")["market_opportunities"]["rows"]
            first = command(db, "enable", legacy, "0")["run_id"]
            market_opportunities.maintain(db)
            async with transport(response) as native:
                await verify(db, native)
                job = verified_paper.claim(db, "kalshi")
                await availability_worker._verify_one(db, native, job)
            assert verified_grades.grade_batch(db) == 1
            # A halt after purchase must preserve the claim, grade and later correction.
            market_delivery.revalue(db, datetime.now(timezone.utc), "sportsbook")
            with patch.object(market_delivery, "_apply", side_effect=AttributeError()):
                assert market_opportunities.maintain(db)
            assert market_delivery.blocked(db, first)
            command(db, "stop", first)
            market_opportunities.maintain(db)
            change = dict(DEFAULTS, minimum_ev_bps=325)
            version = paper_configuration.change(db, "apply_rules", first, "0", change)["rule_id"]
        with self.connect() as db:
            second = command(db, "enable", first, version)["run_id"]
            market_opportunities.maintain(db)
            command(db, "stop", second)
            market_opportunities.maintain(db)
            with db.transaction():
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                preview = paper_configuration.change(db, "preview_rules", second, version, DEFAULTS)
            assert preview["evaluated"] == 2  # both reviewer periods, no legacy offer
            score(db, kickoff, 95, "5")
            prior = read(db, panel="trades")
            assert prior["paper"]["results"]["overall"]["pnl_usd"] == "10.8316"
            score(db, kickoff, 96, "2")
            self.assertRaises(SelectionError, read, db, panel="trades", cut=prior["cut"], export=True)
            # Give the correction its own UTC day with the first score just
            # before midnight. The real grader already published both proofs.
            midnight = datetime.combine(kickoff.date() + timedelta(days=2), datetime.min.time(), timezone.utc)
            db.execute("""UPDATE market_grade_history SET recorded_at=CASE WHEN grade->>'state'='loss'
                THEN %s ELSE %s END""", (midnight, midnight - timedelta(microseconds=1)))
            current = read(db, panel="offers", filters={"offer": offer})
            ledger = current["market_opportunities"]
            assert {r["run_id"] for r in ledger["rows"]} == {first, second}
            assert {r["revisions"][0]["rule_id"] for r in ledger["rows"]} == {"0", version}
            assert ledger["counts"]["filled"] == ledger["counts"]["known_credits"] == 1
            assert ledger["counts"]["attempts"] == ledger["counts"]["sportsbook_requests"] == 1
            cut = current["cut"]
            before, = read(db, panel="offers", filters={"rule_id": "0"}, export=True, cut=cut)
            assert before["run_id"] == first and before["offer_id"] == offer
            decision, = read(db, cut=cut)["paper"]["decisions"]
            assert decision["rule_id"] == "0" and decision["offer_id"] == offer
            assert read(db, filters={"game": "other"}, cut=cut)["paper"]["decision_count"] == 0
            ticket, = read(db, filters={"game": decision["game"]}, cut=cut, export=True)
            assert decision["id"] == ticket["id"]
            with db.transaction():
                evidence = availability_report.read(db, run_id=first)
                original, = evidence["market_opportunities"]["rows"]
                assert original["opportunity_id"] == before["opportunity_id"]
            for day in (midnight - timedelta(days=1), midnight):
                date = day.date().isoformat()
                view = read(db, panel="trades", start=date, end=date, filters={"search": decision["episode"]})
                settled, = view["paper"]["portfolio"]["settled"]["rows"]
                assert [g["grade"]["state"] for g in settled["grade_history"]] == ["win", "loss"]
                stats = view["paper"]["results"]["overall"]
                assert stats["filled"] == stats["graded"] == stats["losses"] == 1
                assert stats["staked_usd"] == "9.9984" and stats["expected_usd"] == "0.4166"
                assert stats["pnl_usd"] == "-9.9984"
                trade, = read(db, panel="trades", start=date, end=date, cut=view["cut"], export=True,
                              filters={"portfolio": "settled"})
                assert trade["id"] == ticket["id"] and Fraction(trade["grade_pnl_usd"]) == Fraction("-9.9984")
                assert json.loads(trade["grade_history"]) == settled["grade_history"]
                assert not read(db, start=date, end=date, cut=view["cut"])["paper"]["decisions"]
            across = read(db, panel="trades", start=current["start"], end=midnight.date().isoformat())
            totals = across["paper"]["portfolio"]["performance"]
            assert totals["count"] == totals["losses"] == 1
            assert Fraction(totals["pnl_usd"]) == Fraction("-9.9984")
            assert Fraction(totals["difference_usd"]) == Fraction("-10.415")
            assert db.execute("SELECT count(*) n FROM verified_paper_attempt WHERE status='filled'").fetchone()["n"] == 1
            assert db.execute("SELECT count(*) n FROM market_grade_history").fetchone()["n"] == 2

    async def test_delivery_loss_is_unknown_across_midnight_until_stop(self):
        from app.dashboard import paper_support
        from app.storage import availability

        with self.connect() as db:
            start = datetime(2025, 1, 1, tzinfo=timezone.utc)
            midnight = start + timedelta(days=1)
            rid = command(db, "enable", None, "0")["run_id"]
            db.execute("UPDATE availability_run SET started_at=%s,stopped_at=%s",
                       (start, midnight + timedelta(days=1)))
            db.execute("""INSERT INTO market_delivery_gap(run_id,observed_at,reason)
                VALUES (%s,%s,'delivery_AttributeError')""", (rid, midnight))
            for reason, count in (("delivery_halted", 0), ("counted", 0), ("storage_pressure", 2)):
                availability.gap(db, dict(id=rid), "all", reason, count=count, since=midnight)
            for day in ("2025-01-01", "2025-01-03"):
                assert not read(db, start=day, end=day, panel="audit")["gaps"]
            report = read(db, start="2025-01-02", end="2025-01-02", panel="audit")
            assert not report["market_opportunities"]["frontier"]["gap"]
            assert {g["reason"]:g["missed"] for g in report["gaps"]} == {
                "delivery_halted":None, "delivery_AttributeError":None, "counted":0, "storage_pressure":2}
            assert all(g["ended_at"] is None for g in report["gaps"])
            with db.transaction():
                data = paper_support.read(db, dict(start=report["start"], end=report["end"]))
                assert data["gaps"] == report["gaps"]
