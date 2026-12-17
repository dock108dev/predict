"""Authored native publication load for the SportsGameOdds system replay."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import os
from threading import Event
from time import monotonic

from app.collection.native_trading_identity import expected, native_event, record
from app.storage import native_trading
from app.storage.current_rows import contract_id
from app.storage.store import stamp
from tests.test_liquidity_execution import admitted


# Preserve the representative 60-head/four-batch shape and 80 ms spacing
# from the selected-input latency fixture. These books are supporting load.
BATCHES = 4
BOOKS_PER_BATCH = 15
BATCH_INTERVAL = 0.08
# This join bounds the fixture rendezvous. The normal SQL lock/receipt guards
# remain responsible for application timeouts and receipt recovery.
FIXTURE_RENDEZVOUS_SECONDS = 3


def clock():
    return datetime.now(timezone.utc)


class ReplayWorkload:
    def __init__(self, connect, profile):
        if profile not in ("ordinary", "busy-slate"):
            raise ValueError(f"Unknown replay workload: {profile}")
        self.connect = connect
        self.profile = profile
        self.batches = []
        self.measurements = []

    def seed(self, source_event_id):
        if self.profile == "ordinary":
            return
        # The benchmark runs in the dedicated socket created by postgres.py.
        # A direct invocation must never insert supporting books in owner data.
        socket = os.environ.get("SC02_TEST_PGSOCKET")
        if not socket or not os.environ.get("PREDICT_CI_ISOLATED_ROOT"):
            raise ValueError("Busy replay requires the disposable PostgreSQL harness")
        at = clock()
        with self.connect() as db:
            if db.info.host != socket:
                raise ValueError(
                    "Busy replay connector is outside its disposable socket"
                )
            source = db.execute(
                "SELECT facts FROM current_event WHERE provider='sportsgameodds' AND native_event_id=%s",
                (source_event_id,),
            ).fetchone()["facts"]
            # Schedule the authored games away from the target occurrence.
            # Their native books exercise the storage writer and board without
            # becoming candidates for the measured reference quote.
            start = stamp(source["scheduled_start"]) + timedelta(hours=6)
            roles = {side: source[side] for side in ("home", "away")}
            labels = {
                side: next(
                    name
                    for name, cid in source["participants"].items()
                    if cid == roles[side]
                )
                for side in roles
            }
            for batch in range(BATCHES):
                books = {}
                for index in range(BOOKS_PER_BATCH):
                    tag = f"replay-load-{batch + 1}-{index + 1}"
                    event = native_event(
                        "novig",
                        tag,
                        source["competition"],
                        start + timedelta(minutes=batch * BOOKS_PER_BATCH + index),
                        roles,
                        labels,
                        proof={"fixture": "replay workload"},
                    )
                    offer = record(
                        "novig",
                        event,
                        tag + "-spread",
                        "away",
                        "buy",
                        "spread",
                        "away",
                        "-1.5",
                        settlement={},
                        main=True,
                    )
                    book = admitted(
                        (".53", 200000),
                        league=source["competition"],
                        side="away",
                        line="-1.5",
                    )
                    book.update(
                        event_id=tag,
                        market_id=tag + "-spread",
                        outcome_id="away",
                        native_side="buy",
                        opposite_outcome_id="home",
                        sequence=1,
                        _record=offer,
                        contract=book["contract"] | expected(offer),
                    )
                    books[contract_id(offer)] = book
                self.batches.append(books)
                self._publish(db, books, at, 1)

    @staticmethod
    def _publish(db, books, at, generation):
        price = ".54" if generation % 2 == 0 else ".53"
        current = {
            key: dict(
                book,
                levels=[dict(price=price, quantity="200000")],
                sequence=generation,
                source_at=at.isoformat(),
                received_at=at.isoformat(),
                valid_until=(at + timedelta(minutes=2)).isoformat(),
            )
            for key, book in books.items()
        }
        result = native_trading.publish(db, current, at=at)
        if result["published"] != len(books):
            raise AssertionError(
                f"Supporting native batch did not publish all books: {result.get('reason')}"
            )

    @staticmethod
    def _contender(db, holder, ended):
        finish = monotonic() + FIXTURE_RENDEZVOUS_SECONDS
        while not ended.is_set() and monotonic() < finish:
            if db.execute(
                """SELECT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory'
                    AND classid=0 AND objid=%s AND objsubid=1 AND NOT granted
                    AND %s = ANY(pg_blocking_pids(pid))) AS blocked""",
                (native_trading.PUBLICATION_LOCK, holder),
            ).fetchone()["blocked"]:
                return clock().isoformat()
            ended.wait(0.01)
        return None

    def _write(self, phase, generation, acquired, ended):
        batches = []
        with self.connect() as db:
            for number, books in enumerate(self.batches, 1):
                if number > 1 and ended.wait(BATCH_INTERVAL):
                    break
                with db.transaction():
                    db.execute(
                        "SELECT pg_advisory_xact_lock(%s)",
                        (native_trading.PUBLICATION_LOCK,),
                    )
                    locked = clock()
                    # A fixture handler has the target request and waits only
                    # for this lock. Its response and ordinary admission can
                    # now run concurrently with the first material publish.
                    acquired.set()
                    self._publish(db, books, locked, generation)
                    blocked_at = (
                        self._contender(db, db.info.backend_pid, ended)
                        if number == 1
                        else None
                    )
                batches.append(
                    dict(
                        number=number,
                        books=len(books),
                        lock_acquired_at=locked.isoformat(),
                        contender_seen_at=blocked_at,
                        committed_at=clock().isoformat(),
                    )
                )
        self.measurements.append(dict(transition=phase, native_batches=batches))
        if not ended.is_set() and (
            len(batches) != BATCHES or not batches[0]["contender_seen_at"]
        ):
            raise AssertionError(
                "Busy replay did not exercise a real waiting publication lock"
            )

    @contextmanager
    def transition(self, phase):
        """Provide the fixture server's callback before it sends the target body."""
        if self.profile == "ordinary":
            yield lambda: None
            return
        if len(self.batches) != BATCHES:
            raise AssertionError(
                "Seed the busy-slate workload before triggering events"
            )
        ended, acquired = Event(), Event()
        future = None
        with ThreadPoolExecutor(max_workers=1) as executor:

            def before_response():
                nonlocal future
                if future is not None:
                    raise AssertionError(
                        "The target replay transition received a second request"
                    )
                future = executor.submit(
                    self._write, phase, len(self.measurements) + 2, acquired, ended
                )
                if not acquired.wait(FIXTURE_RENDEZVOUS_SECONDS):
                    if future.done():
                        future.result()
                    raise AssertionError(
                        "Busy replay failed to acquire its fixture writer lock"
                    )

            try:
                yield before_response
                if future is None:
                    raise AssertionError(
                        "The provider did not send the busy-slate transition"
                    )
                future.result()
            finally:
                ended.set()

    def evidence(self):
        return dict(
            profile=self.profile,
            seeded_book_count=sum(map(len, self.batches)),
            batch_interval_ms=round(BATCH_INTERVAL * 1000) if self.batches else None,
            transitions=self.measurements,
        )
