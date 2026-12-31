"""Deployment fences against a disposable database, with no provider calls."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app.collection import release_drain as drain
from app.storage import availability, main_decisions
from integration_tests.test_availability_worker import insert
from tests.latest_board_fixture import LatestBoardFixture


class CollectorRelease(LatestBoardFixture):
    async def test_admission_barrier_waits_for_commit_decision_and_paid_slot(self):
        worker = SimpleNamespace(request_lock=asyncio.Lock())
        service = SimpleNamespace(workers={'sportsgameodds': worker}, runtime_id=str(uuid4()))
        runtime = SimpleNamespace(service=service, daily_coverage=None, stopping=asyncio.Event())
        with TemporaryDirectory() as directory, patch.dict('os.environ', PREDICT_COLLECTOR_SUPERVISED='1'), \
                patch.object(drain, 'REQUEST', Path(directory)/'request'), \
                patch.object(drain, 'READY', Path(directory)/'ready'), \
                patch('app.storage.store.connect', self.connect), self.connect() as db:
            run = uuid4()
            db.execute("""INSERT INTO availability_run(id,settings) VALUES
                (%s,'{"paper_policy":"main-first-v1"}')""", (run,))
            supervisor = asyncio.create_task(drain.supervise(runtime))
            try:
                async with asyncio.timeout(10), worker.request_lock:
                    with db.transaction():
                        assert drain.admitting(db)
                        identity = insert(db, run)
                        task = asyncio.create_task(asyncio.to_thread(drain.main, 'drain', service.runtime_id))
                        while not drain.request():
                            await asyncio.sleep(.01)
                        await asyncio.sleep(.3)
                        assert not drain.request().endswith(' paid')
                    assert main_decisions.enroll(db, {}, 'game', None, [{}]) == 'release_drain'
                    availability.capture(db, {'id':run}, [{}], None)
                    assert db.execute("SELECT reason FROM availability_gap").fetchone()['reason'] == 'capture_release_drain'
                    db.execute("""UPDATE availability_observation SET disposition='inconclusive',
                        persisted_at=clock_timestamp() WHERE id=%s""", (identity,))
                    await asyncio.sleep(.4)
                    assert not drain.request().endswith(' paid')
                    db.execute("""INSERT INTO verified_paper_attempt(observation_id,run_id,pick)
                        VALUES (%s,%s,'test')""", (identity,run))
                    await asyncio.sleep(.4)
                    assert not drain.request().endswith(' paid')
                    db.execute("""UPDATE verified_paper_attempt SET status='abstained',
                        finished_at=clock_timestamp() WHERE observation_id=%s""", (identity,))
                    while not drain.request().endswith(' paid'):
                        await asyncio.sleep(.01)
                    assert not task.done()
                await asyncio.wait_for(task, 3)
                assert worker.request_lock.locked()
                drain.main('confirm', service.runtime_id)
                with self.assertRaises(SystemExit):
                    drain.main('confirm', str(uuid4()))
            finally:
                drain.main('cancel')
                runtime.stopping.set()
                await supervisor
            assert not worker.request_lock.locked()
            assert drain.admitting(db)
            assert db.execute("SELECT count(*) n FROM availability_observation").fetchone()['n'] == 1

    async def test_guard_reads_actual_owner_controls_and_fresh_receipts(self):
        from datetime import datetime, timezone
        from time import monotonic

        from app.collection.data_runtime import DataRuntime
        from app.collection.local_ownership import LocalOwnership
        from tests.test_da_separation_sql import FixtureService

        script = (Path(__file__).parents[1]/'deploy/release.sh').read_text()
        query = script.split('WITH authority AS (', 1)[1].split('\n")', 1)[0]
        feed = dict(provider='kalshi', owner='dashboard_collector', state='receiving',
                    last_accepted_at='2020-01-01T00:00:00Z')

        def now():
            return datetime.now(timezone.utc)

        # Use real owner locks and heartbeats. Only the provider report is synthetic.
        with TemporaryDirectory() as directory, self.connect() as db, \
                patch('app.collection.runtime_status.clock', now), \
                patch('app.collection.runtime_work.prepare', return_value=dict(feeds=[feed])):
            def snapshot():
                row = db.execute('WITH authority AS (' + query).fetchone()
                return tuple(row.values()) if row else None

            def owner():
                return DataRuntime(FixtureService(), connector=self.connect,
                                   owner=LocalOwnership(Path(directory)/'owner'))

            async def verified(runtime):
                async with asyncio.timeout(10):
                    while True:
                        value = snapshot()
                        if value and value[0] == runtime.service.runtime_id and value[2] == 'running':
                            return value
                        await asyncio.sleep(.05)

            db.execute("""UPDATE data_runtime SET paused_sources='["novig"]'""")
            assert snapshot()[2] is None
            first = owner()
            await first.start()
            try:
                prior = await verified(first)
                assert not prior[3]
                feed['last_accepted_at'] = now().isoformat()
                await first.persist_control()
                assert snapshot()[3]
            finally:
                started = monotonic()
                await first.close()
            assert snapshot()[2] == 'stopped'

            second = owner()
            await second.start()
            try:
                successor = await verified(second)
                assert successor[0] != prior[0] and successor[1] == prior[1]
                assert second.paused_sources == {'novig'}
                assert not successor[3]  # Receipt from the prior owner is too old.
                feed['last_accepted_at'] = now().isoformat()
                await second.persist_control()
                assert snapshot()[3]
                print(f'Collector stop to verified fresh successor: {monotonic()-started:.3f}s')
            finally:
                await second.close()
            assert snapshot()[2] == 'stopped'
            db.execute('SELECT pg_advisory_lock(120013)')
            assert snapshot()[2] is None  # A terminal row cannot override a surviving owner.
            db.execute('SELECT pg_advisory_unlock(120013)')
            db.execute("""UPDATE data_runtime SET paused_sources='[]'""")
            assert snapshot()[1] != prior[1]
            db.execute('UPDATE data_runtime SET global_stopped=true')
            assert snapshot() is None
