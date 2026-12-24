import asyncio
from contextlib import contextmanager
import threading
from unittest.mock import Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from app.dashboard.local_security import PublicRequestError
from app.dashboard.visible_offers import VisibleOffers
from app.storage.native_trading_views import VIEW_CAPACITY, VIEW_CHANNEL, VIEW_LIMIT, VIEW_TTL

A = "a" * 64
B = "b" * 64
PATH = "/api/research/dashboard-visible"


class NoticeDatabase:
    """Record SQL and transaction exits independently of HTTP responses."""

    def __init__(self, *, fail=None, block=False):
        self.fail = fail
        self.now = 0
        self.attempts = []
        self.commits = []
        self.entered = threading.Event()
        self.release = threading.Event()
        if not block:
            self.release.set()

    @contextmanager
    def connect(self):
        def execute(statement, parameters):
            nonlocal payload
            channel, body = parameters
            assert statement == "SELECT pg_notify(%s, %s)" and channel == VIEW_CHANNEL
            payload = tuple(body.split(","))
            self.attempts.append((self.now, payload))
            self.entered.set()
            assert self.release.wait(5)
            if self.fail == "sql":
                raise TimeoutError("fixture-private-sql")

        payload = None
        yield Mock(execute=execute)
        if self.fail == "commit":
            raise OSError("fixture-private-commit")
        self.commits.append((self.now, payload))

    def client(self, publisher):
        app = web.Application()
        app.router.add_post(PATH, publisher.report)
        return TestClient(TestServer(app))


@pytest.mark.parametrize("phase", ["sql", "commit"])
def test_retry_after_failed_notice_counts_real_attempts_commits_and_http(phase, monkeypatch, caplog):
    async def run():
        db = NoticeDatabase(fail=phase)
        monkeypatch.setattr("app.dashboard.visible_offers.monotonic", lambda: db.now)
        publisher = VisibleOffers(db.connect)
        async with db.client(publisher) as client:
            statuses = []
            for db.now in (0, 3, 4, 13):
                async with client.post(PATH, json=[A, A]) as response:
                    statuses.append(response.status)
                    assert "fixture-private" not in await response.text()
                db.fail = None
            assert db.attempts == [(0, (A,)), (3, (A,)), (13, (A,))]
            assert db.commits == [(3, (A,)), (13, (A,))]
            assert statuses == [503, 204, 204, 204]
            assert "fixture-private" not in caplog.text

    asyncio.run(run())


@pytest.mark.parametrize("failure", [None, "commit"])
def test_inflight_duplicates_and_new_ids_cannot_acknowledge_uncommitted_work(failure, monkeypatch):
    async def run():
        db = NoticeDatabase(fail=failure, block=True)
        monkeypatch.setattr("app.dashboard.visible_offers.monotonic", lambda: db.now)
        publisher = VisibleOffers(db.connect)
        async with db.client(publisher) as client:
            first = asyncio.create_task(client.post(PATH, json=[A]))
            try:
                assert await asyncio.to_thread(db.entered.wait, 2)
                for ids in ([A], [A, B], [B]):
                    async with client.post(PATH, json=ids) as response:
                        assert response.status == 503
                        assert response.headers["Retry-After"] == "1"
                assert db.attempts == [(0, (A,))] and not db.commits
                assert publisher.visible_ids() == (B, A)
            finally:
                db.release.set()
                result = await first
                result.release()
            assert result.status == (503 if failure else 204)
            if failure:
                assert not db.commits
                assert db.attempts == [(0, (A,))]
            else:
                assert db.commits == [(0, (A,)), (0, (B,))]
            db.now, db.fail = 3, None
            # A alone must recover B's previously accepted demand as well.
            async with client.post(PATH, json=[A]) as response:
                assert response.status == 204
            assert sorted(cid for _, batch in db.commits for cid in batch) == [A, B]
            assert len(db.attempts) == 2

    asyncio.run(run())


def test_a_different_report_recovers_the_failed_batch_without_reposting_it(monkeypatch):
    async def run():
        db = NoticeDatabase(fail="commit")
        monkeypatch.setattr("app.dashboard.visible_offers.monotonic", lambda: db.now)
        publisher = VisibleOffers(db.connect)
        async with db.client(publisher) as client:
            async with client.post(PATH, json=[A]) as failed:
                assert failed.status >= 500
            db.now, db.fail = 3, None
            async with client.post(PATH, json=[B]) as recovered:
                assert recovered.status == 204
            assert sorted(cid for _, batch in db.commits for cid in batch) == [A, B]

    asyncio.run(run())


@pytest.mark.parametrize("failure", [None, "commit"])
def test_cancellation_joins_the_sender_and_preserves_recovery(failure, monkeypatch):
    async def run():
        db = NoticeDatabase(fail=failure, block=True)
        monkeypatch.setattr("app.dashboard.visible_offers.monotonic", lambda: db.now)
        publisher = VisibleOffers(db.connect)
        owner = asyncio.create_task(publisher.note([A]))
        try:
            assert await asyncio.to_thread(db.entered.wait, 2)
            owner.cancel()
            await asyncio.sleep(0)
            assert not owner.done()
            await publisher.note([B])
            assert db.attempts == [(0, (A,))]
        finally:
            db.release.set()
            with pytest.raises(asyncio.CancelledError):
                await owner
        assert not publisher.sending
        assert not [task for task in asyncio.all_tasks() if task != asyncio.current_task()]
        assert db.commits == ([] if failure else [(0, (A,))])
        db.now, db.fail = 3, None
        await publisher.note([A, B])
        assert len(db.attempts) == 2
        assert sorted(cid for _, batch in db.commits for cid in batch) == [A, B]

    asyncio.run(run())


def test_outage_is_rate_limited_and_expired_queued_ids_do_not_reappear(monkeypatch):
    async def run():
        db = NoticeDatabase(fail="sql")
        monkeypatch.setattr("app.dashboard.visible_offers.monotonic", lambda: db.now)
        publisher = VisibleOffers(db.connect)
        async with db.client(publisher) as client:
            for db.now in range(2 * VIEW_TTL):
                for page in range(10):
                    ids = [f"{page * VIEW_LIMIT + index:064x}" for index in range(VIEW_LIMIT)]
                    async with client.post(PATH, json=ids) as response:
                        assert response.status == 503
                    assert len(publisher.pending) <= VIEW_CAPACITY
                    assert len(publisher.visible_ids()) <= VIEW_CAPACITY
            assert [at for at, _ in db.attempts] == list(range(2 * VIEW_TTL))
            assert not db.commits
            db.now, db.fail = db.now + VIEW_TTL, None
            assert not publisher.visible_ids()
            async with client.post(PATH, json=[A]) as response:
                assert response.status == 204
            assert db.commits == [(db.now, (A,))]

    asyncio.run(run())


def test_slow_sender_caps_each_turn_and_drains_retained_pages_in_fifo_order(monkeypatch):
    async def run():
        db = NoticeDatabase(block=True)
        monkeypatch.setattr("app.dashboard.visible_offers.monotonic", lambda: db.now)
        publisher = VisibleOffers(db.connect)
        pages = [[f"{page * VIEW_LIMIT + index:064x}" for index in range(VIEW_LIMIT)] for page in range(8)]
        owner = asyncio.create_task(publisher.note([A]))
        try:
            assert await asyncio.to_thread(db.entered.wait, 2)
            # Flood the same four retained pages from multiple tabs after
            # older pages have already fallen out of the visible set.
            for ids in pages + pages[-4:] * 50:
                assert not await publisher.note(ids)
                assert len(publisher.pending) <= VIEW_CAPACITY
            assert db.attempts == [(0, (A,))]
            assert len(publisher.pending) == len(publisher.visible_ids()) == VIEW_CAPACITY
        finally:
            db.release.set()
            await owner
        assert db.commits == [(0, (A,))] + [(0, tuple(page)) for page in pages[-4:-1]]
        assert tuple(publisher.pending) == tuple(pages[-1])
        assert await publisher.note(pages[-4])
        assert db.attempts == db.commits == [(0, (A,))] + [(0, tuple(page)) for page in pages[-4:]]
        assert not publisher.pending and not publisher.sending
        assert len(publisher.notified_until) == VIEW_CAPACITY

    asyncio.run(run())


def test_slow_send_skips_demand_that_expires_during_the_transaction(monkeypatch):
    async def run():
        db = NoticeDatabase(block=True)
        monkeypatch.setattr("app.dashboard.visible_offers.monotonic", lambda: db.now)
        publisher = VisibleOffers(db.connect)
        owner = asyncio.create_task(publisher.note([A]))
        try:
            assert await asyncio.to_thread(db.entered.wait, 2)
            assert not await publisher.note([B])
            db.now = VIEW_TTL
        finally:
            db.release.set()
            await owner
        assert not publisher.visible_ids()
        assert db.attempts == [(0, (A,))]
        assert await publisher.note([A])
        assert db.attempts == [(0, (A,)), (VIEW_TTL, (A,))]

    asyncio.run(run())


def test_hints_are_bounded_ephemeral_and_cannot_supply_authority():
    async def run():
        publisher = VisibleOffers(None)
        for payload in ([], [A] * (VIEW_LIMIT + 1), A, {"ids": [A]}, [A, 5], [A.upper()], [B + ","]):
            with patch("app.dashboard.visible_offers.read_json", return_value=payload):
                with pytest.raises(PublicRequestError):
                    await publisher.report(None)
        with patch("app.dashboard.visible_offers.read_json", return_value=[A]):
            assert (await publisher.report(None)).status == 204
        assert not publisher.visible_ids()

    asyncio.run(run())


def test_short_lived_foreground_priority_survives_304_and_expires_without_heartbeat():
    async def run():
        publisher = VisibleOffers(Mock())
        publisher._notify = Mock()
        with patch("app.dashboard.visible_offers.monotonic", return_value=0) as clock:
            await publisher.note([A, A, B])
            await publisher.note([A, B])
            publisher._notify.assert_called_once_with((A, B))
            clock.return_value = 10
            await publisher.note([B])
            assert publisher.visible_ids() == (B, A)
            clock.return_value = VIEW_TTL
            assert publisher.visible_ids() == (B,)
            clock.return_value += 10
            assert publisher.visible_ids() == ()
            for page in range(5):
                await publisher.note([f"{page * VIEW_LIMIT + index:064x}" for index in range(VIEW_LIMIT)])
            assert len(publisher.visible_ids()) == 4 * VIEW_LIMIT

    asyncio.run(run())


def test_overlapping_tabs_consolidate_notices_and_never_write_source_rows():
    async def run():
        from unittest.mock import MagicMock, call
        connector = MagicMock()
        execute = connector.return_value.__enter__.return_value.execute
        entered, release = threading.Event(), threading.Event()

        def block(*args):
            entered.set()
            assert release.wait(5)

        execute.side_effect = block
        publisher = VisibleOffers(connector)
        one = asyncio.create_task(publisher.note([A]))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            await publisher.note([B])
            await publisher.note([B])
            assert execute.call_count == 1
            assert publisher.visible_ids() == (B, A)
        finally:
            release.set()
            await one
        assert execute.call_args_list == [call("SELECT pg_notify(%s, %s)", (VIEW_CHANNEL, cid)) for cid in (A, B)]

    asyncio.run(run())


def test_ranked_page_notices_use_exchange_age_and_clear_without_a_new_price():
    from datetime import datetime, timedelta, timezone
    from app.dashboard.visible_offers import RankedBooks

    async def run():
        db = NoticeDatabase()
        publisher = RankedBooks(db.connect)
        now = datetime.now(timezone.utc)
        def quote(cid, age):
            return dict(id=cid, venue='polymarket_us', calculation=dict(net_ev_ratio='0.1'),
                        published_at=now.isoformat(), reference_checked_at=now.isoformat(),
                        times=dict(received_at=(now-timedelta(seconds=age)).isoformat()))
        stale = quote(A, 3600)
        fresh = quote(B, 3599)
        packet = dict(rows=[fresh, dict(stale, venue='kalshi'), dict(stale, upcoming_unranked=True), stale],
                      snapshot_built_at=now.isoformat())
        publisher._notify(dict(packet, rows=[fresh]))
        assert not db.attempts
        publisher.offer(dict(packet, rows=[]))
        publisher.offer(packet)
        task = asyncio.create_task(publisher.run())
        try:
            assert await asyncio.to_thread(db.entered.wait, 2)
            assert db.attempts == [(0, ('pmus-ranked:' + A,))]
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        publisher._notify(dict(packet, rows=[fresh]))
        publisher._notify(dict(packet, rows=[]))
        assert db.commits == [(0, ('pmus-ranked:' + A,)), (0, ('pmus-ranked:',))]
    asyncio.run(run())
