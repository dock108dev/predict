"""Controlled wide-board replay for the disposable PostgreSQL 16 harness.

Use scripts/ci/postgres.py --report-dir <empty> --tests scripts/dashboard_refresh_benchmark.py.
The two witnessed exchange offers and burst go through normal native publication.
The background repeats actual spread projections with distinct identities and
paired group keys to measure volume and ties. It does not simulate a provider.
"""

from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import timedelta
import json
import os
from pathlib import Path
import resource
from time import perf_counter, process_time
from sys import getsizeof
from unittest import skipUnless

from app.collection.native_trading_identity import expected
from app.dashboard.dashboard_snapshot import DEFAULT_VIEW, DashboardSnapshot
from app.storage import native_trading
from app.storage.current_rows import contract_id
from app.storage.store import stamp
from app.storage.native_trading_dashboard import HORIZON
from tests.latest_board_fixture import SOCKET
from tests.pregame_fixture import AT, PregameFixture, page
from tests.test_native_trading_sql import exchange_book


def _background(db, at, venue, market, price, size="1000", *, matched=True):
    book = exchange_book(db, at, venue, price=price, size=size)
    book["market_id"] = market
    record = book["_record"]
    record["quote"]["source"]["native_market_id"] = market
    if not matched:
        record["selection"]["signed_line"] = record["quote"]["source"][
            "native_line"
        ] = "-5/2"
        record["comparison_source_metadata"]["alternate"] = True
    book["contract"].update(expected(record))
    return book


def expand_board(db, at, *, modeled=245):
    """Seed after ingesting a fresh pregame_fixture.page. Return the two leaders."""
    assert db.info.dbname.startswith("prediction_arb_latest_board_")
    venues = ("kalshi", "polymarket_us")
    leaders = {
        v: exchange_book(db, at, v, price=p)
        for v, p in zip(venues, (".25", ".42"), strict=True)
    }
    assert native_trading.publish(db, leaders, at=at)["published"] == 2
    # Keep one collector batch for subsequent concurrent writes. Higher prices
    # on this batch remain behind the two original leaders.
    burst = burst_books(db, at, 0)
    assert native_trading.publish(db, burst, at=at)["published"] == len(burst)
    for venue, eligible in zip(venues, (129, 116), strict=True):
        extra = (modeled - 245) // 2
        assert 245 <= modeled < 2700 and (modeled - 245) % 2 == 0
        offset = 1 + len(burst) // 2
        for market, size, matched, end in (
            ("covered", "1000", True, eligible + extra),
            ("missing", "1000", False, 1365),
            ("small", "10", False, 2650),
        ):
            seed = _background(db, at, venue, market, ".54", size, matched=matched)
            assert native_trading.publish(db, {venue: seed}, at=at)["published"] == 1
            db.execute(
                """
                WITH copies AS MATERIALIZED (
                    SELECT o.*,s.payload,s.payload_bytes,slot,
                        o.venue||'-synthetic-'||slot cid
                    FROM native_trading_offer o JOIN native_trading_snapshot s ON s.id=o.snapshot_id
                    CROSS JOIN generate_series(%s::int,%s::int) slot WHERE o.id=%s
                ), snapshots AS (
                    INSERT INTO native_trading_snapshot(id,offer_id,created_at,payload_bytes,payload)
                    SELECT cid||'-s',cid,published_at,payload_bytes,
                        jsonb_set(payload,'{row}',payload->'row'||jsonb_build_object(
                           'id',cid,'revision',cid||'-s','pull_id','native:'||cid||'-s',
                           'bet_id','group-'||slot))
                    FROM copies RETURNING offer_id
                )
                INSERT INTO native_trading_offer
                    (id,venue,native_event_id,native_market_id,native_outcome_id,canonical_game_id,
                     league,family,line_role,starts_at,discovered_at,published_at,snapshot_id,book,
                     record,game_link,book_valid_until,reference_valid_until,net_ev,active)
                SELECT cid,venue,native_event_id,cid,native_outcome_id,canonical_game_id,league,
                    family,line_role,starts_at,discovered_at,published_at,cid||'-s',book,
                    record,game_link,book_valid_until,reference_valid_until,net_ev,active
                FROM copies JOIN snapshots ON offer_id=cid
            """,
                (offset + 2, end, contract_id(seed["_record"])),
            )
            offset = end
    db.execute("ANALYZE native_trading_offer")
    db.execute("ANALYZE native_trading_snapshot")
    db.execute("ANALYZE native_trading_book_summary")
    return leaders


def burst_books(db, at, turn):
    return {
        i: dict(
            _background(
                db,
                at,
                "kalshi" if i % 2 else "polymarket_us",
                f"busy-{i}",
                ".51" if turn % 2 else ".52",
            ),
            sequence=10 + turn,
        )
        for i in range(24)
    }


class _Reader:
    def __init__(self, db, *, measure=False, concurrent=None):
        self.db = db
        self.measure = measure
        self.concurrent = concurrent
        self.plan = []

    def execute(self, statement, params=None):
        if "WITH scoped_heads AS" in statement:
            if self.concurrent:
                self.concurrent()
                self.concurrent = None
            if self.measure:
                plan = self.db.execute(
                    "EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) " + statement, params
                ).fetchone()["QUERY PLAN"][0]
                self.plan.append(
                    dict(
                        ms=plan["Execution Time"],
                        hits=plan["Plan"]["Shared Hit Blocks"],
                        reads=plan["Plan"]["Shared Read Blocks"],
                        rows=plan["Plan"]["Actual Rows"],
                    )
                )
        return self.db.execute(statement, params)


def build(db, at, cache, *, serialize=True, **kwargs):
    reader = _Reader(db, **kwargs)
    started, cpu = perf_counter(), process_time()
    timings = {}
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db.execute("SET LOCAL jit=off")
        packet = native_trading.dashboard(
            reader,
            at=at,
            until=at + HORIZON,
            worktable=True,
            view="upcoming",
            timings=timings,
            snapshot_cache=cache,
        )
        packet.update(
            read_at=at.isoformat(),
            **native_trading.dashboard_books(
                reader,
                at=at,
                sport=None,
                family=None,
                focused=False,
                timings=timings,
                worktable=True,
            ),
        )
    snapshot = DashboardSnapshot(packet)
    timings.update(
        build=(perf_counter() - started) * 1000,
        cpu=(process_time() - cpu) * 1000,
        rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    )
    if not serialize:
        return snapshot, timings
    # Account separately for selecting and serializing the saved first page.
    start = perf_counter()
    landing = snapshot.select(None, None, None, **DEFAULT_VIEW)
    timings["bytes"] = len(json.dumps(landing, separators=(",", ":")).encode())
    timings["serialize"] = (perf_counter() - start) * 1000
    if reader.plan:
        timings["plan"] = reader.plan
    return snapshot, timings


def publish(db, at, turn):
    start = perf_counter()
    books = burst_books(db, at, turn)
    submitted = perf_counter()
    with db.transaction():
        assert native_trading.publish(db, books, at=at)["published"] == len(books)
    committed = perf_counter()
    return dict(
        receipt_commit=(committed - start) * 1000,
        submit_commit=(committed - submitted) * 1000,
    )


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class WideBoard(PregameFixture):
    modeled = 245

    async def test_burst(self):
        target = (
            Path(os.environ["PREDICT_CI_REPORT_ROOT"]) / f"refresh-{self.modeled}.jsonl"
        )
        with self.connect() as db, target.open("w") as log:
            self.ingest(db, page())
            at = stamp(AT)
            expand_board(db, at, modeled=self.modeled)
            cache = {}
            # Two arms see identical inputs. Alternate their order to share
            # first-reader effects, and exclude EXPLAIN and cold-start costs.
            for turn in range(1 + int(os.environ.get("RANKED_PAIRS", "20"))):
                now = at + timedelta(seconds=turn)
                write = publish(db, now, turn) if turn else {}
                pair = {}
                for name in ("before", "after") if turn % 2 else ("after", "before"):
                    pair[name] = build(
                        db, now, cache if name == "after" else None, measure=not turn
                    )
                old, before = pair["before"]
                new, after = pair["after"]
                cache_bytes = sum(getsizeof(v["view"]) for v in cache.values())
                print(
                    json.dumps(
                        dict(
                            turn=turn,
                            before=before,
                            after=after,
                            entries=len(cache),
                            view_bytes=cache_bytes,
                            **write,
                        )
                    ),
                    file=log,
                    flush=True,
                )
                assert new.packet == old.packet
                assert new.groups == old.groups
                assert new.schedule == old.schedule
                assert old.packet["stored_offers"] == 5300
                assert old.packet["valuation_coverage"]["modeled"] == self.modeled
                assert len(cache) == 5300 - self.modeled
                assert old.packet["valuation_coverage"]["at_price_minimum"] == 2730
                for view, venue in (
                    ("ranked", None),
                    ("all", "kalshi"),
                    ("upcoming", "polymarket_us"),
                ):
                    options = dict(DEFAULT_VIEW, view=view, limit=5300)
                    assert new.select(None, None, venue, **options) == old.select(
                        None, None, venue, **options
                    )
                del pair, old, new
            _, measured = build(db, now, cache, measure=True)
            print(json.dumps(dict(warm_plan=measured["plan"])), file=log, flush=True)
            # A writer launched after the SQL snapshot is frozen must not
            # block the read or disappear on the following turn.
            with ThreadPoolExecutor(max_workers=1) as pool, self.connect() as writer:
                for step in range(1, 9):
                    futures = []
                    now = now + timedelta(seconds=1)

                    def concurrent():
                        futures.append(pool.submit(publish, writer, now, turn + step))

                    name = "before" if step % 4 in (1, 0) else "after"
                    previous, _ = build(
                        db,
                        now,
                        cache if name == "after" else None,
                        concurrent=concurrent,
                    )
                    print(
                        json.dumps(dict(concurrent=name, **futures[0].result())),
                        file=log,
                        flush=True,
                    )
                    current, _ = build(db, now, cache if name == "after" else None)
                    before_ids = {r["revision"] for r, *_ in previous._quotes()}
                    after_ids = {r["revision"] for r, *_ in current._quotes()}
                    assert len(after_ids - before_ids) == 24
                    del previous, current


class ExpandedBoard(WideBoard):
    modeled = 1045


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class PublicationCadence(PregameFixture):
    """Observe the real scheduler and atomic first page save after price changes."""

    modeled = 245

    async def test_publication(self):
        import asyncio
        from unittest.mock import patch
        from app.dashboard.dashboard_worktable import DashboardWorktable
        from app.dashboard.prepared_views import PreparedViews

        root = Path(os.environ["PREDICT_CI_REPORT_ROOT"]) / f"cadence-{self.modeled}"
        root.mkdir()
        with self.connect() as db, (root / "cadence.jsonl").open("w") as log:
            self.ingest(db, page())
            now = stamp(AT)
            expand_board(db, now, modeled=self.modeled)
            # Align only the game clock with the fixture. The real publisher
            # still waits on its normal monotonic schedule.
            with patch(
                "app.dashboard.dashboard_worktable.utc", side_effect=lambda: now
            ):
                for name, cache in (("before", None), ("after", {})):

                    async def refresh():
                        result, _ = await asyncio.to_thread(
                            build, db, now, cache, serialize=False
                        )
                        return result

                    prepared = PreparedViews(root / name)
                    board = DashboardWorktable(prepared, refresh)
                    task = asyncio.create_task(board.run())
                    try:
                        previous = None
                        for _ in range(3):
                            async with asyncio.timeout(30):
                                while (
                                    not board.default.snapshot
                                    or board.default.snapshot.at != now
                                ):
                                    assert not board.default.failed
                                    await asyncio.sleep(0.01)
                            ready = perf_counter()
                            frame = prepared.frame("dashboard", at=now)
                            assert (
                                frame["snapshot_version"]
                                == board.default.snapshot.packet["snapshot_version"]
                            )
                            if previous:
                                print(
                                    json.dumps(dict(arm=name, gap=ready - previous)),
                                    file=log,
                                    flush=True,
                                )
                            previous = ready
                            now += timedelta(seconds=1)
                            publish(db, now, int((now - stamp(AT)).total_seconds()))
                            board.invalidate_default()
                    finally:
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)


class ExpandedCadence(PublicationCadence):
    modeled = 1045


def _collector(name, at, turn):
    with PregameFixture.connect(name) as db:
        return publish(db, at, turn)


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class Processes(PregameFixture):
    modeled = 245

    async def test_service(self):
        target = (
            Path(os.environ["PREDICT_CI_REPORT_ROOT"]) / f"writer-{self.modeled}.jsonl"
        )
        with (
            self.connect() as db,
            target.open("w") as log,
            ProcessPoolExecutor(max_workers=1) as writer,
        ):
            self.ingest(db, page())
            at = stamp(AT)
            expand_board(db, at, modeled=self.modeled)
            cache = {}
            writer.submit(_collector, self.name, at + timedelta(seconds=1), 1).result()
            previous, _ = build(db, at + timedelta(seconds=1), cache)
            revisions = {r["revision"] for r, *_ in previous._quotes()}
            del previous
            for turn in range(2, 18):
                futures = []
                now = at + timedelta(seconds=turn)

                def concurrent():
                    futures.append(writer.submit(_collector, self.name, now, turn))

                name = "before" if turn % 4 in (1, 0) else "after"
                previous, _ = build(
                    db, now, cache if name == "after" else None, concurrent=concurrent
                )
                print(
                    json.dumps(dict(concurrent=name, **futures[0].result())),
                    file=log,
                    flush=True,
                )
                committed = {r["revision"] for r, *_ in previous._quotes()}
                assert len(committed - revisions) == (0 if turn == 2 else 24)
                revisions = committed
                del previous
            current, _ = build(db, now, cache)
            assert len({r["revision"] for r, *_ in current._quotes()} - revisions) == 24


class ExpandedProcesses(Processes):
    modeled = 1045
