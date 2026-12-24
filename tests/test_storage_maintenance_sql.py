"""Recovery transaction ownership, whole-database guard and measured rewrite."""
from unittest.mock import patch
from psycopg.errors import LockNotAvailable
from tests.latest_board_fixture import LatestBoardFixture
from app.storage.storage_maintenance import maintain
from app.storage.grid_packet_store import put
from app.collection.current_storage_policy import sql_usage,writer_subset_usage
from app.collection import native_recovery


class StoragePressureSQL(LatestBoardFixture):
    """Use a dedicated database because the pressure guard reads its entire size.

    Vacuuming another test's deleted rows after calibration can remove more
    than the 1 MiB margin and prevent the child from requesting shutdown.
    """

    async def test_stalled_collector_exits_with_ownership_and_supervisor_recovers_pressure(self):
        import asyncio
        from datetime import timedelta
        import json
        from pathlib import Path
        import sys
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace

        from app.collection.current_policy import DEFAULT
        from app.collection.local_ownership import LocalOwnership
        from app.collection.runtime_status import RUNTIME_LOCK, RuntimeState
        from app.collection.sportsgameodds_ledger import ObjectLedger
        from app.research import experiment
        from app.storage.storage_maintenance import MIN_REUSABLE_BYTES
        from app.storage.store import stamp
        from tests.latest_board_fixture import SOCKET

        with TemporaryDirectory(prefix='predict-maintenance-handoff-') as directory:
            root = Path(directory)
            ledger = ObjectLedger(root/'fixture-ledger.sqlite3')
            at = stamp('2026-12-05T16:23:00Z')
            ledger.create_window('fixture:window', limit=100_000, initial_used=2, reserve=10_000,
                                 reset_at=stamp('2026-12-12T05:00:00Z'))
            ledger.reserve('fixture:window', 'unresolved-paid-dispatch', objects=3, now=at)
            accounting = ledger.status('fixture:window')
            state = RuntimeState(self.connect)
            state.write(SimpleNamespace(runtime_id='prior-owner', config=DEFAULT, states={},
                        dispatch=True, status=lambda: {}), paused_sources={'novig'})
            with self.connect() as db:
                event = dict(provider='sportsgameodds', source_event_id='pressure-protected',
                             event_id='pressure-protected', league='NCAAB', home='home', away='away',
                             title='Away at Home', starts_at=(at+timedelta(minutes=11)).isoformat(), status={})
                self.assertEqual(experiment.discover(db, [event], at=at)['discovered'], 1)
                early, = experiment.due(db, at=at, limit=1)
                experiment.fail_checkpoint(db, early['game_id'], 'early', 'fixture_early_unavailable',
                                           token=early['token'], at=at)
                target = at + timedelta(minutes=1)
                late, = experiment.due(db, at=target, limit=1)
                self.assertEqual(late['checkpoint'], 'late')
                reservation_sql = 'SELECT late_reserved_bytes FROM public.ev_experiment_game WHERE id=%s'
                reserved = db.execute(reservation_sql, (late['game_id'],)).fetchone()['late_reserved_bytes']
                self.assertGreater(reserved, 0)
                commitments = experiment.late_storage_commitments(db, at=target)
                self.assertEqual(commitments['scheduled_bytes'], 0)
                self.assertGreater(commitments['protected_bytes'], 0)
                protected = db.execute('SELECT * FROM ev_experiment_record ORDER BY id').fetchall()
                db.execute('CREATE EXTENSION IF NOT EXISTS pgstattuple')
                # Keep the measured heap for the successor's rewrite even if
                # autovacuum visits this database during the forced shutdown.
                db.execute('''CREATE TABLE pressure_fixture(id integer PRIMARY KEY,payload text)
                    WITH (autovacuum_enabled=false,toast.autovacuum_enabled=false)''')
                db.execute("""INSERT INTO pressure_fixture
                    SELECT n,repeat('working storage pressure ',60) FROM generate_series(1,12000) n""")
                db.execute('DELETE FROM pressure_fixture WHERE id>5')
                db.execute('VACUUM (TRUNCATE FALSE) pressure_fixture')
                before = sql_usage(db)
                exact = db.execute('SELECT * FROM pressure_fixture ORDER BY id').fetchall()

            script = r'''
import asyncio
import json
from pathlib import Path
import sys
import psycopg
from app.collection import current_storage_policy as limits
from app.collection.current_policy import DEFAULT
from app.collection.current_service import CurrentService
from app.collection.data_runtime import DataRuntime, ShutdownDeadline
from app.collection.local_ownership import LocalOwnership
from app.storage import storage_maintenance as maintenance
from app.storage.payload_codec import payload_row
from app.storage.store import open_retained
from tests.test_current_service import FakeWorker

socket, database, directory, measured, mode = sys.argv[1:]
root = Path(directory)
limits.SQL_BYTE_CAP = int(measured) + 128*limits.MIB - 1024**2
maintenance.PRESSURE_BYTES = 0
maintenance.COMPACT_TABLES = () if mode == 'stalled' else ('pressure_fixture',)

def connect():
    return open_retained(psycopg.connect(host=socket, port=55432, user='prediction_arb',
                         dbname=database, autocommit=True, row_factory=payload_row))

class StalledBoard:
    def start(self):
        pass

    async def close(self):
        print('cleanup stalled', flush=True)
        await asyncio.Future()

async def collect(deadline):
    service = CurrentService(dict(DEFAULT, aggregate_enabled=False),
        directory=root/'source', ownership=LocalOwnership(root/'source.lock'), worker_factory=FakeWorker)
    runtime = DataRuntime(service=service, connector=connect, owner=LocalOwnership(root/'runtime.lock'),
        board_factory=(lambda _: StalledBoard()) if mode == 'stalled' else None,
        shutdown_deadline=deadline)
    phase = root/'pressure-phase'
    phase.write_text('starting runtime')
    await runtime.start()
    assert runtime.paused_sources == {'novig'}
    assert service.dispatch == (mode != 'stopped')
    if mode == 'stalled':
        phase.write_text(f'waiting for storage interval, sql_bytes={runtime.sql_bytes}')
        await runtime.stopping.wait()
        phase.write_text('closing runtime')
        assert runtime.storage_interval
    else:
        print(json.dumps(runtime.startup_maintenance), flush=True)
    await runtime.close()

deadline = ShutdownDeadline(seconds=2)
asyncio.run(collect(deadline))
deadline.cancel()
'''

            async def launch(mode):
                return await asyncio.create_subprocess_exec(
                    sys.executable, '-c', script, SOCKET, self.name, directory, str(before), mode,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)

            stalled = await launch('stalled')
            try:
                try:
                    marker = await asyncio.wait_for(stalled.stdout.readline(), 12)
                except TimeoutError as error:
                    phase = root/'pressure-phase'
                    detail = phase.read_text() if phase.exists() else 'before runtime startup'
                    error.add_note(f'{detail}, calibrated bytes={before}')
                    raise
                self.assertEqual(marker, b'cleanup stalled\n')
                with self.connect() as other:
                    self.assertFalse(other.execute('SELECT pg_try_advisory_lock(%s) held',
                                                   (RUNTIME_LOCK,)).fetchone()['held'])
                with self.assertRaisesRegex(ValueError, 'Another local process owns'):
                    LocalOwnership(root/'runtime.lock').acquire('competing-collector')
                output, errors = await asyncio.wait_for(stalled.communicate(), 5)
                self.assertEqual(stalled.returncode, 1, (output, errors))
                self.assertIn(b'data_runtime_shutdown_timeout phase=data_runtime_board_close', errors)
            finally:
                if stalled.returncode is None:
                    stalled.kill()
                    await stalled.wait()

            with self.connect() as db:
                pressure = db.execute('''SELECT free_space + dead_tuple_len AS reusable, table_len
                    FROM pgstattuple('pressure_fixture')''').fetchone()
                self.assertGreaterEqual(pressure['reusable'],
                                        max(MIN_REUSABLE_BYTES, pressure['table_len']//12), pressure)
            recovered = await launch('recovered')
            output, errors = await asyncio.wait_for(recovered.communicate(), 12)
            self.assertEqual(recovered.returncode, 0, (output, errors))
            report = json.loads(output)
            self.assertEqual([row['table'] for row in report['rewrites']], ['pressure_fixture'], (report, errors))
            self.assertLess(report['after_bytes'], before - 1024**2)
            self.assertEqual(state.retained_controls(), ({'novig'}, False))
            with self.connect() as db:
                self.assertEqual(db.execute('SELECT * FROM pressure_fixture ORDER BY id').fetchall(), exact)
                self.assertEqual(db.execute('SELECT * FROM ev_experiment_record ORDER BY id').fetchall(), protected)
                self.assertTrue(experiment.task_authorized(db, late['token'], at=target))
                self.assertEqual(db.execute(reservation_sql, (late['game_id'],)).fetchone()['late_reserved_bytes'], reserved)
                self.assertEqual(experiment.late_storage_commitments(db, at=target), commitments)
                db.execute('DROP TABLE pressure_fixture')
                db.execute('UPDATE data_runtime SET global_stopped=true WHERE singleton')
            stopped = await launch('stopped')
            output, errors = await asyncio.wait_for(stopped.communicate(), 12)
            self.assertEqual(stopped.returncode, 0, (output, errors))
            self.assertEqual(state.retained_controls(), ({'novig'}, True))
            self.assertEqual(ledger.status('fixture:window'), accounting)


class StorageMaintenanceSQL(LatestBoardFixture):
    async def test_late_terminal_snapshot_cannot_replace_successor(self):
        from app.collection.runtime_status import RuntimeState

        old = self.state.snapshot(self.service, state='failed')
        self.state.write_snapshot(old, terminal=True)
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT state FROM data_runtime').fetchone()['state'], 'failed')
        from datetime import timedelta
        for changed in ('runtime_id', 'started_at', 'owner_pid'):
            # The fixture freezes the clock and reuses one OS process.
            # Vary one generation field at a time.
            successor = RuntimeState(self.connect)
            self.service.runtime_id = 'replacement-runtime' if changed == 'runtime_id' else old['runtime_id']
            if changed == 'started_at':
                successor.started_at += timedelta(seconds=1)
            successor.write(self.service, paused_sources={'novig'})
            with self.connect() as db:
                if changed == 'owner_pid':
                    db.execute('UPDATE data_runtime SET owner_pid=owner_pid+1')
                before = db.execute('SELECT * FROM data_runtime').fetchone()
            self.assertFalse(self.state.write_snapshot(old, terminal=True))
            with self.connect() as db:
                self.assertEqual(db.execute('SELECT * FROM data_runtime').fetchone(), before)

    async def test_low_rewrite_disk_headroom_defers_copy_and_retries_without_losing_rows(self):
        from types import SimpleNamespace
        from app.storage import storage_maintenance as maintenance
        from app.collection.current_storage_policy import FREE_DISK_BYTE_FLOOR, require_disk_space
        from app.collection.odds_http import BudgetStop

        with self.connect() as db, self.connect() as retry:
            db.execute('CREATE EXTENSION IF NOT EXISTS pgstattuple')
            db.execute('CREATE TABLE maintenance_disk_fixture(id integer PRIMARY KEY,payload text)')
            db.execute("INSERT INTO maintenance_disk_fixture SELECT n,repeat('retained exact input ',14) FROM generate_series(1,6000)n")
            db.execute('DELETE FROM maintenance_disk_fixture WHERE id>1000')
            db.execute('VACUUM (TRUNCATE FALSE) maintenance_disk_fixture')
            before=db.execute('SELECT * FROM maintenance_disk_fixture ORDER BY id').fetchall()
            relation_bytes=db.execute("SELECT pg_total_relation_size('maintenance_disk_fixture') n").fetchone()['n']
            settings=[db.execute('SHOW '+key).fetchone() for key in ('lock_timeout','statement_timeout')]
            with patch.object(maintenance,'PRESSURE_BYTES',0), \
                    patch.object(maintenance,'MIN_REUSABLE_BYTES',128*1024), \
                    patch.object(maintenance,'COMPACT_TABLES',('maintenance_disk_fixture',)):
                # Admission has ample room above the unchanged host floor;
                # only the optional 3x rewrite reservation does not fit.
                free=FREE_DISK_BYTE_FLOOR+relation_bytes*3-1
                with patch('app.collection.current_storage_policy.shutil.disk_usage',return_value=SimpleNamespace(free=free)):
                    require_disk_space('.')
                    result=maintain(db)
                self.assertEqual(result['rewrites'],[])
                deferred=result['deferred'][0]
                self.assertEqual(deferred['table'],'maintenance_disk_fixture')
                self.assertEqual(deferred['reason'],'rewrite_disk_headroom')
                self.assertEqual(deferred['operation'],'vacuum_full')
                self.assertEqual(deferred['relation_bytes'],relation_bytes)
                self.assertEqual(deferred['required_bytes'],free+1)
                self.assertEqual(deferred['free_bytes'],free)
                self.assertEqual(before,db.execute('SELECT * FROM maintenance_disk_fixture ORDER BY id').fetchall())
                self.assertEqual(settings,[db.execute('SHOW '+key).fetchone() for key in ('lock_timeout','statement_timeout')])
                self.assertTrue(retry.execute('SELECT pg_try_advisory_lock(901153) held').fetchone()['held'])
                retry.execute('SELECT pg_advisory_unlock(901153)')
                # A different BudgetStop is not silently relabeled as disk
                # pressure; its existing failure path remains authoritative.
                with patch.object(maintenance,'require_disk_space',side_effect=BudgetStop('other_guard')):
                    with self.assertRaisesRegex(BudgetStop,'other_guard'):
                        maintain(db)
                recovered=maintain(retry)
                self.assertEqual([r['table'] for r in recovered['rewrites']],['maintenance_disk_fixture'])
                self.assertEqual(before,db.execute('SELECT * FROM maintenance_disk_fixture ORDER BY id').fetchall())
            db.execute('DROP TABLE maintenance_disk_fixture')

    async def test_source_admission_defers_housekeeping_without_changing_current_work(self):
        from app.storage import storage_maintenance as maintenance
        with self.connect() as db, self.connect() as source:
            before=list(db.execute('SELECT * FROM current_pregame_work'))
            settings=db.execute("SHOW statement_timeout").fetchone()
            result=maintain(db,collecting=True,yield_requested=lambda:True)
            self.assertEqual(result['reason'],'source_admission_active')
            self.assertEqual(result['state'],'busy')
            self.assertEqual(before,list(db.execute('SELECT * FROM current_pregame_work')))
            self.assertEqual(settings,db.execute("SHOW statement_timeout").fetchone())
            self.assertTrue(source.execute('SELECT pg_try_advisory_lock(%s) held',(maintenance.LOCK,)).fetchone()['held'])
            source.execute('SELECT pg_advisory_unlock(%s)',(maintenance.LOCK,))
            self.assertNotEqual(maintain(db,compact=False).get('state'),'busy')

    async def test_source_can_take_writer_lock_between_evidence_cleanups(self):
        from app.storage.current_rows import LOCK

        reference_pruned = False
        with self.connect() as db, self.connect() as source:
            def prune_references(*args, **kwargs):
                nonlocal reference_pruned
                with source.transaction():
                    self.assertFalse(source.execute('SELECT pg_try_advisory_xact_lock(%s) held', (LOCK,)).fetchone()['held'])
                reference_pruned = True
                return 17

            def source_waiting():
                if not reference_pruned:
                    return False
                with source.transaction():
                    self.assertTrue(source.execute('SELECT pg_try_advisory_xact_lock(%s) held', (LOCK,)).fetchone()['held'])
                return True

            with patch('app.storage.sportsgameodds_reference.prune', side_effect=prune_references) as refs, \
                 patch('app.storage.sportsgameodds_reference.prune_frames') as frames:
                result = maintain(db, collecting=True, yield_requested=source_waiting)
                refs.assert_called_once()
                frames.assert_not_called()
            self.assertEqual(result['sgo_reference_expired'], 17)
            self.assertEqual((result['state'], result['reason']), ('busy', 'source_admission_active'))

    async def test_retired_sgo_cleanup_yields_committed_batch_to_source(self):
        from app.storage.current_rows import LOCK
        from app.storage import storage_maintenance as maintenance

        with self.connect() as db, self.connect() as source:
            db.execute("""INSERT INTO sgo_quote_revision
                (id,event_id,bookmaker_id,received_order,expires_at,revision,facts,is_current)
                SELECT 'retired-'||i,'event','book',1,now(),'revision','{}',false
                FROM generate_series(1,5) i""")
            def waiting():
                if source.execute("SELECT count(*) n FROM sgo_quote_revision WHERE id LIKE 'retired-%'").fetchone()['n'] != 3:
                    return False
                with source.transaction():
                    self.assertTrue(source.execute('SELECT pg_try_advisory_xact_lock(%s) held', (LOCK,)).fetchone()['held'])
                return True
            with patch.object(maintenance, 'RETIRED_QUOTE_BATCH', 2):
                result = maintain(db, collecting=True, compact=False, yield_requested=waiting)
                self.assertEqual(result['sgo_retired_removed'], 2)
                self.assertEqual(result['reason'], 'source_admission_active')
                self.assertEqual(maintain(db, collecting=True, compact=False)['sgo_retired_removed'], 3)

    async def test_failed_initial_measurement_releases_maintenance_lock(self):
        from app.storage import storage_maintenance as maintenance

        with self.connect() as db, self.connect() as retry:
            with patch.object(maintenance, 'sql_usage', side_effect=RuntimeError('fixture probe failed')):
                with self.assertRaisesRegex(RuntimeError, 'fixture probe failed'):
                    maintain(db)
            self.assertNotEqual(maintain(retry, compact=False).get('state'), 'busy')

    async def test_partitioning_does_not_multiply_the_logical_reclaim_threshold(self):
        import os
        from psycopg.types.json import Jsonb
        from app.storage import storage_maintenance as maintenance
        with self.connect()as db:
            db.execute('CREATE EXTENSION IF NOT EXISTS pgstattuple')
            db.execute('TRUNCATE current_acquisition_image_parts')
            with db.cursor()as cursor:
                cursor.executemany('INSERT INTO current_acquisition_image_parts(source,event_id,market_id,received_at,disposition,image) VALUES(%s,%s,%s,now(),%s,%s)',
                    [('kalshi','bounded-copy',str(n),'pending',Jsonb(dict(raw=os.urandom(16384).hex())))for n in range(1024)])
            db.execute('DELETE FROM current_acquisition_image_parts WHERE market_id::integer%4<>0')
            db.execute('VACUUM (TRUNCATE FALSE) current_acquisition_image_parts')
            before=db.execute("SELECT market_id,image FROM current_acquisition_image_parts ORDER BY market_id").fetchall()
            parts=db.execute("SELECT relid,pg_total_relation_size(relid) bytes FROM pg_partition_tree('current_acquisition_image_parts') WHERE isleaf").fetchall()
            self.assertLess(max(r['bytes']for r in parts),maintenance.MIN_REUSABLE_BYTES)
            with patch.object(maintenance,'PRESSURE_BYTES',0),patch.object(maintenance,'COMPACT_TABLES',('current_acquisition_image_parts',)),patch.object(maintenance,'REWRITE_TURN_SECONDS',0):
                result=maintain(db,collecting=True)
            self.assertEqual(len(result['rewrites']),1)
            rewrite=result['rewrites'][0]
            self.assertEqual(rewrite['minimum_reclaim_bytes'],maintenance.MIN_REUSABLE_BYTES//16)
            self.assertGreater(rewrite['before_bytes']-rewrite['after_bytes'],rewrite['minimum_reclaim_bytes'])
            self.assertEqual(before,db.execute('SELECT market_id,image FROM current_acquisition_image_parts ORDER BY market_id').fetchall())

    async def test_old_reader_retained_tuples_do_not_become_an_irreducible_floor(self):
        from app.storage import storage_maintenance as maintenance
        with self.connect() as db,self.connect() as reader:
            db.execute('CREATE EXTENSION IF NOT EXISTS pgstattuple')
            db.execute('CREATE TABLE maintenance_reader_fixture(id integer PRIMARY KEY,payload text)')
            db.execute("INSERT INTO maintenance_reader_fixture SELECT n,repeat('complete retained value ',14) FROM generate_series(1,6000)n")
            maintenance._rewrite_floor.clear()
            with patch.object(maintenance,'PRESSURE_BYTES',0),patch.object(maintenance,'MIN_REUSABLE_BYTES',128*1024),patch.object(maintenance,'COMPACT_TABLES',('maintenance_reader_fixture',)):
                with reader.transaction():
                    reader.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                    reader.execute('SELECT * FROM current_row_epoch').fetchall()
                    db.execute('DELETE FROM maintenance_reader_fixture WHERE id>1000')
                    first=maintain(db,collecting=True)
                    self.assertEqual(len(first['rewrites']),1)
                db.execute('VACUUM (TRUNCATE FALSE) maintenance_reader_fixture')
                second=maintain(db,collecting=True)
                self.assertEqual(len(second['rewrites']),1)
                self.assertGreater(second['rewrites'][0]['before_bytes']-second['rewrites'][0]['after_bytes'],128*1024)
                self.assertEqual(db.execute('SELECT count(*) n FROM maintenance_reader_fixture').fetchone()['n'],1000)
            db.execute('DROP TABLE maintenance_reader_fixture')

    async def test_irreducible_page_slack_is_not_rewritten_until_new_reclaimable_growth(self):
        from app.storage import storage_maintenance as maintenance
        with self.connect() as db:
            db.execute('CREATE EXTENSION IF NOT EXISTS pgstattuple')
            db.execute('CREATE TABLE maintenance_rewrite_fixture(id integer PRIMARY KEY,payload text) WITH(fillfactor=50)')
            db.execute("INSERT INTO maintenance_rewrite_fixture SELECT n,repeat('complete retained value ',14) FROM generate_series(1,6000)n")
            before=db.execute('SELECT * FROM maintenance_rewrite_fixture ORDER BY id').fetchall()
            maintenance._rewrite_floor.clear()
            with patch.object(maintenance,'PRESSURE_BYTES',0),patch.object(maintenance,'MIN_REUSABLE_BYTES',128*1024),patch.object(maintenance,'COMPACT_TABLES',('maintenance_rewrite_fixture',)):
                first=maintain(db,collecting=True)
                self.assertEqual(len(first['rewrites']),1)
                second=maintain(db,collecting=True)
                self.assertEqual(second['rewrites'],[])
                self.assertIn('maintenance_rewrite_fixture',second['unchanged_rewrite_floor'])
                self.assertEqual(before,db.execute('SELECT * FROM maintenance_rewrite_fixture ORDER BY id').fetchall())
                # A real removal creates newly reclaimable pages and must regain
                # service even though the relation has the same identity.
                db.execute('DELETE FROM maintenance_rewrite_fixture WHERE id>1000')
                db.execute('VACUUM (TRUNCATE FALSE) maintenance_rewrite_fixture')
                third=maintain(db,collecting=True)
                self.assertEqual(len(third['rewrites']),1)
                self.assertGreater(third['rewrites'][0]['before_bytes']-third['rewrites'][0]['after_bytes'],128*1024)
                self.assertEqual(before[:1000],db.execute('SELECT * FROM maintenance_rewrite_fixture ORDER BY id').fetchall())
            db.execute('DROP TABLE maintenance_rewrite_fixture')

    async def test_acquisition_partition_upgrade_preserves_original_clocks_and_generated_values(self):
        from pathlib import Path
        from psycopg.types.json import Jsonb
        with self.connect() as db,db.transaction(force_rollback=True):
            db.execute('DROP VIEW current_acquisition_image')
            db.execute('ALTER TABLE current_acquisition_image_parts RENAME TO current_acquisition_image')
            db.execute('ALTER TABLE current_acquisition_image DROP COLUMN depth_payload,DROP COLUMN wire_payload')
            for table in ('current_acquisition_image','current_acquisition_market'):
                db.execute(f'CREATE TEMP TABLE shape_{table} (LIKE {table} INCLUDING ALL)')
                db.execute(f'DROP TABLE {table}')
                db.execute(f'CREATE TABLE {table} (LIKE shape_{table} INCLUDING ALL)')
            image=dict(original='完整 provider text',source_at='2026-11-04T11:59:00Z',
                outcomes=[dict(price='0.1234567890123456789',quantity='9007199254740993.00001')])
            for mid,clock in (('one','2026-11-04T12:00:05Z'),('two',None)):
                db.execute('INSERT INTO current_acquisition_image(source,event_id,market_id,received_at,disposition,image,runtime_id,connection_generation,census_generation,persisted_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                    ('kalshi','event',mid,'2026-11-04T12:00:00Z','rejected',Jsonb(image),'original-runtime',7,'exact-census',clock))
            db.execute('INSERT INTO current_acquisition_market(source,event_id,market_id,sport,family,generation,observed_at,withdrawn,disposition,metadata,absent_since,missing_passes) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                ('kalshi','event','one','NFL','spread','original-census','2026-11-04T12:00:00Z',False,'suspected_absent',Jsonb(dict(title='original',line='2.5')),'2026-11-04T11:00:00Z',3))
            before={table:db.execute(f'SELECT * FROM {table} ORDER BY source,event_id,market_id').fetchall() for table in ('current_acquisition_image','current_acquisition_market')}
            migration=(Path(__file__).resolve().parents[1]/'app/storage/migrations/062_acquisition_evidence_partitions.sql').read_text()
            with db.transaction():db.execute(migration)
            for table,rows in before.items():
                self.assertEqual(rows,db.execute(f'SELECT * FROM {table} ORDER BY source,event_id,market_id').fetchall())
                self.assertEqual(db.execute('SELECT count(*) n FROM pg_partition_tree(%s::regclass) WHERE isleaf',(table,)).fetchone()['n'],16)
            db.execute("UPDATE current_acquisition_image SET disposition='admitted' WHERE market_id='one'")
            old=before['current_acquisition_image'][0]['persisted_at']
            self.assertEqual(db.execute("SELECT persisted_at FROM current_acquisition_image WHERE market_id='one'").fetchone()['persisted_at'],old)
            db.execute("UPDATE current_acquisition_image SET received_at=now() WHERE market_id='one'")
            self.assertGreater(db.execute("SELECT persisted_at FROM current_acquisition_image WHERE market_id='one'").fetchone()['persisted_at'],old)

    async def test_raw_image_partition_reclaims_inside_bounded_copy_runway(self):
        from app.storage.storage_maintenance import REWRITE_RUNWAY_BYTES
        with self.connect() as db:
            db.execute('CREATE EXTENSION IF NOT EXISTS pgstattuple')
            db.execute("""INSERT INTO current_acquisition_image_parts(source,event_id,market_id,received_at,disposition,image)
                SELECT 'kalshi','partition-proof','image-'||i,now(),'pending',jsonb_build_object('payload',
                    (SELECT string_agg(md5(i::text||':'||j::text),'') FROM generate_series(1,4096) j))
                FROM generate_series(1,400) i""")
            db.execute("DELETE FROM current_acquisition_image_parts WHERE event_id='partition-proof' AND (substring(market_id from 7))::int%20<>0")
            db.execute('VACUUM (TRUNCATE FALSE) current_acquisition_image_parts')
            sizes=[r['bytes']for r in db.execute("SELECT pg_total_relation_size(relid) bytes FROM pg_partition_tree('current_acquisition_image_parts') WHERE isleaf")]
            before=sql_usage(db);cap=before+max(sizes)+REWRITE_RUNWAY_BYTES+1
            self.assertGreater(before+sum(sizes)+REWRITE_RUNWAY_BYTES,cap)
            # Isolate the FULL-copy runway: ordinary hot-table VACUUM can
            # already truncate empty partitions before this assertion on PG14.
            with patch('app.storage.storage_maintenance.HOT_TABLES',()),patch('app.storage.storage_maintenance.PRESSURE_BYTES',0),patch('app.storage.storage_maintenance.SQL_BYTE_CAP',cap),patch('app.storage.storage_maintenance.MIN_REUSABLE_BYTES',128*1024),patch('app.storage.storage_maintenance.COMPACT_TABLES',('current_acquisition_image_parts',)),patch('app.storage.storage_maintenance.REWRITE_TURN_SECONDS',0):
                result=maintain(db,collecting=True)
            self.assertEqual(len(result['rewrites']),1,result)
            rewrite=result['rewrites'][0]
            self.assertTrue(rewrite['table'].startswith('current_acquisition_image_p'))
            self.assertLess(rewrite['transient_peak_bound_bytes'],cap)
            self.assertGreater(rewrite['before_bytes']-rewrite['after_bytes'],128*1024)
            self.assertEqual(db.execute("SELECT count(*) n FROM current_acquisition_image_parts WHERE event_id='partition-proof'").fetchone()['n'],20)

    async def test_bounded_recovery_repack_preserves_exact_records_and_skips_locked(self):
        from psycopg.types.json import Jsonb
        from app.storage import recovery_codec as codec
        original=dict(title='exact',period='full_game',sides=[],payload='original evidence '*1000,
            raw=dict(received_at='2026-11-04T00:00:00Z',number=10**80))
        with self.connect() as db,self.connect() as writer:
            db.execute('DELETE FROM current_native_market_recovery')
            db.execute('DELETE FROM current_native_catalog_recovery')
            db.execute("INSERT INTO current_native_catalog_recovery(source,scope,header) VALUES('kalshi','scope','{}')")
            for key in ('a','b','c'):
                db.execute('INSERT INTO current_native_market_recovery(source,market_id,metadata,parsed) VALUES(%s,%s,%s,%s)',
                    ('kalshi',key,Jsonb(original),Jsonb(original)))
            header=db.execute('SELECT * FROM current_native_catalog_recovery').fetchall()
            codec._after.clear()
            with writer.transaction():
                writer.execute("SELECT 1 FROM current_native_market_recovery WHERE market_id='a' FOR UPDATE")
                with patch.object(codec,'REPACK_ROWS',2):first=codec.repack(db)
                self.assertEqual(first['updated'],1)
                self.assertEqual(codec.repack(db)['updated'],1)
            codec.repack(db)  # wrap after the bounded scan
            self.assertEqual(codec.repack(db)['updated'],1)
            before=db.execute('SELECT market_id,xmin::text FROM current_native_market_recovery ORDER BY market_id').fetchall()
            codec.repack(db);codec.repack(db)
            self.assertEqual(before,db.execute('SELECT market_id,xmin::text FROM current_native_market_recovery ORDER BY market_id').fetchall())
            self.assertEqual(header,db.execute('SELECT * FROM current_native_catalog_recovery').fetchall())
            for row in db.execute('SELECT metadata,parsed FROM current_native_market_recovery'):
                self.assertEqual(codec.thaw(row['metadata']),original)
                self.assertEqual(codec.thaw(row['parsed']),original)
            with patch('app.collection.current_storage_policy.sql_usage',return_value=2**31):
                self.assertEqual(codec.repack(db)['deferred'],'recovery_repack_headroom')

    async def test_repack_batch_bounds_exact_source_pairs_and_raw_bytes(self):
        from psycopg.types.json import Jsonb
        from app.storage import recovery_codec as codec
        original=dict(title='exact',payload='complete evidence '*4000)
        with self.connect() as db:
            db.execute('DELETE FROM current_native_market_recovery')
            db.execute('DELETE FROM current_native_catalog_recovery')
            for source in ('kalshi','polymarket_us'):
                db.execute('INSERT INTO current_native_catalog_recovery(source,scope,header) VALUES(%s,%s,%s)',(source,'scope',Jsonb({})))
            for source,mid in (('kalshi','z'),('polymarket_us','a'),('polymarket_us','z')):
                db.execute('INSERT INTO current_native_market_recovery(source,market_id,metadata) VALUES(%s,%s,%s)',(source,mid,Jsonb(original)))
            codec._after.clear()
            with patch.object(codec,'REPACK_ROWS',2),patch.object(codec,'REPACK_BYTES',100000):
                first=codec.repack(db)
                self.assertEqual(first['updated'],1)
                self.assertLessEqual(first['output_bytes'],100000)
                packed=db.execute("SELECT source,market_id FROM current_native_market_recovery WHERE metadata ? '_predict_storage'").fetchall()
                self.assertEqual(packed,[dict(source='kalshi',market_id='z')])
                self.assertEqual(codec.repack(db)['updated'],1)
                self.assertEqual(codec.repack(db)['updated'],1)
            for row in db.execute('SELECT metadata FROM current_native_market_recovery'):
                self.assertEqual(codec.thaw(row['metadata']),original)

    async def test_noop_bloat_scan_does_not_request_publication_lock(self):
        from app.storage import storage_maintenance as maintenance
        with self.connect() as db,self.connect() as publisher:
            db.execute('CREATE EXTENSION IF NOT EXISTS pgstattuple')
            db.execute('CREATE TABLE dense_scan_fixture(id integer)')
            db.execute('INSERT INTO dense_scan_fixture SELECT generate_series(1,10)')
            publisher.execute('SELECT pg_advisory_lock(901153)')
            try:
                with patch.object(maintenance,'PRESSURE_BYTES',0),patch.object(maintenance,'COMPACT_TABLES',('dense_scan_fixture',)),patch.object(maintenance,'CAPTURE_WAIT_SECONDS',.001):
                    result=maintain(db,collecting=True)
                self.assertFalse(result['capture_lock_acquired'])
                self.assertNotIn('capture_lock_wait_seconds',result)
                self.assertNotEqual(result.get('state'),'busy')
                self.assertEqual(result['rewrites'],[])
                self.assertEqual(db.execute('SELECT count(*) n FROM dense_scan_fixture').fetchone()['n'],10)
            finally:
                publisher.execute('SELECT pg_advisory_unlock_all()')
                db.execute('DROP TABLE dense_scan_fixture')

    async def test_live_reclamation_waits_for_publication_and_yields_after_one_rewrite(self):
        import threading
        with self.connect() as db,self.connect() as publisher:
            db.execute('CREATE EXTENSION IF NOT EXISTS pgstattuple')
            for name in ('staged_a','staged_b'):
                db.execute(f'CREATE TABLE {name}(id integer,payload text)')
                db.execute(f"INSERT INTO {name} SELECT i,(SELECT string_agg(md5(i::text||j::text),'') FROM generate_series(1,4096) j) FROM generate_series(1,70) i")
                db.execute(f'DELETE FROM {name} WHERE id>1')
                db.execute(f'VACUUM (TRUNCATE FALSE) {name}')
            publisher.execute('SELECT pg_advisory_lock(901153)')
            release=threading.Timer(.25,lambda:publisher.execute('SELECT pg_advisory_unlock(901153)'))
            release.start()
            try:
                with patch('app.storage.storage_maintenance.PRESSURE_BYTES',0),patch('app.storage.storage_maintenance.COMPACT_TABLES',('staged_a','staged_b')),patch('app.storage.storage_maintenance.REWRITE_TURN_SECONDS',0):
                    from app.storage import recovery_codec
                    original_repack=recovery_codec.repack
                    def independent_repack(connection):
                        # Post-rewrite work must release the publication owner.
                        self.assertTrue(publisher.execute('SELECT pg_try_advisory_lock(901153) held').fetchone()['held'])
                        publisher.execute('SELECT pg_advisory_unlock(901153)')
                        return original_repack(connection)
                    with patch.object(recovery_codec,'repack',side_effect=independent_repack):
                        first=maintain(db,collecting=True)
                    self.assertTrue(first['capture_lock_acquired'])
                    self.assertEqual(len(first['rewrites']),1)
                    self.assertTrue(first['continue_compaction'])
                    self.assertTrue(publisher.execute('SELECT pg_try_advisory_lock(901153) held').fetchone()['held'])
                    publisher.execute('SELECT pg_advisory_unlock(901153)')
                    second=maintain(db,collecting=True)
                    self.assertEqual(len(second['rewrites']),1)
                    self.assertNotEqual(first['rewrites'][0]['table'],second['rewrites'][0]['table'])
                    for name in ('staged_a','staged_b'):
                        self.assertEqual(db.execute(f'SELECT id FROM {name}').fetchall(),[dict(id=1)])
            finally:
                release.join();publisher.execute('SELECT pg_advisory_unlock_all()')

    async def test_small_packet_bloat_reclaimed_without_changing_selected_original_or_lease(self):
        from app.storage.grid_packet_store import PacketStore
        with self.connect() as db:
            db.execute('CREATE EXTENSION IF NOT EXISTS pgstattuple')
            # A statement-level TRUNCATE FALSE does not govern a concurrent
            # autovacuum. Retain this fixture's empty heap/TOAST pages until
            # maintenance gets its turn, even on a slow shared CI runner.
            db.execute('ALTER TABLE current_grid_blob SET (vacuum_truncate=false,toast.vacuum_truncate=false)')
            try:
                packet=b'live selected Original with exact source clock'
                pinned=put(db,packet)
                db.execute("INSERT INTO current_grid_read_lease VALUES ('small-bloat',now()+interval '1 hour',%s)",([pinned],))
                db.execute("""INSERT INTO current_grid_blob(id,packet)
                    SELECT encode(sha256(convert_to('churn-'||i,'UTF8')),'hex'),convert_to((SELECT string_agg(md5(i::text||':'||j::text),'')
                        FROM generate_series(1,4096) j),'UTF8') FROM generate_series(1,70) i""")
                db.execute("DELETE FROM current_grid_blob WHERE id IN (SELECT encode(sha256(convert_to('churn-'||i,'UTF8')),'hex') FROM generate_series(1,70) i)")
                # An ordinary vacuum uses the same relation options as the
                # background worker; reusable pages must remain for the rewrite.
                db.execute('VACUUM current_grid_blob')
                reusable=db.execute("""SELECT sum(s.free_space+s.dead_tuple_len) n
                    FROM pg_class c CROSS JOIN LATERAL pgstattuple(c.oid) s
                    WHERE c.oid='current_grid_blob'::regclass
                       OR c.oid=(SELECT reltoastrelid FROM pg_class WHERE oid='current_grid_blob'::regclass)""").fetchone()['n']
                self.assertGreater(reusable,4*1024*1024,'Fixture must retain measurable bloat before maintenance')
                lease=db.execute("SELECT * FROM current_grid_read_lease WHERE token='small-bloat'").fetchone()
                with patch('app.storage.storage_maintenance.PRESSURE_BYTES',0):result=maintain(db)
                rewrites={r['table']:r for r in result['rewrites']}
                self.assertIn('current_grid_blob',rewrites,result)
                rewrite=rewrites['current_grid_blob']
                self.assertLess(rewrite['measured_reusable_bytes'],32*1024*1024)
                self.assertGreater(rewrite['before_bytes']-rewrite['after_bytes'],4*1024*1024)
                self.assertEqual(lease,db.execute("SELECT * FROM current_grid_read_lease WHERE token='small-bloat'").fetchone())
                self.assertEqual(packet,PacketStore.from_connection(db).load(pinned))
            finally:
                db.execute('ALTER TABLE current_grid_blob RESET (vacuum_truncate,toast.vacuum_truncate)')

    async def test_cleanup_commits_despite_later_publication_failure_and_preserves_pinned(self):
        with self.connect() as db:
            expired=put(db,b'expired original')
            pinned=put(db,b'pinned original')
            db.execute("UPDATE current_grid_blob SET unreferenced_at=now()-interval '10 minutes' WHERE id=ANY(%s)",([expired,pinned],))
            db.execute("INSERT INTO current_grid_read_lease VALUES ('maintenance-test',now()+interval '1 hour',%s)",([pinned],))
            maintain(db,compact=False)
            with self.assertRaises(ValueError),db.transaction():
                db.execute('DELETE FROM current_grid_read_lease')
                raise ValueError('later_publication_capacity_rejection')
            self.assertIsNone(db.execute('SELECT id FROM current_grid_blob WHERE id=%s',(expired,)).fetchone())
            self.assertIsNotNone(db.execute('SELECT id FROM current_grid_blob WHERE id=%s',(pinned,)).fetchone())
            with db.transaction(),self.assertRaisesRegex(ValueError,'independent_transaction'):maintain(db)
            self.assertGreater(sql_usage(db),writer_subset_usage(db))

    async def test_catalog_replacement_reuses_unchanged_rows_and_removes_only_absent(self):
        catalog=dict(events=[],markets=[dict(id='one',event_id='event',title='kept'),dict(id='two',event_id='event')])
        with patch.object(native_recovery,'connect',self.connect):
            native_recovery.save('kalshi','scope',catalog,{})
            with self.connect() as db:before={r['market_id']:r['xmin'] for r in db.execute('SELECT market_id,xmin::text FROM current_native_market_recovery')}
            native_recovery.save('kalshi','scope',catalog,{})
            with self.connect() as db:self.assertEqual(before,{r['market_id']:r['xmin'] for r in db.execute('SELECT market_id,xmin::text FROM current_native_market_recovery')})
            catalog['markets']=catalog['markets'][:1]
            native_recovery.save('kalshi','scope',catalog,{})
            with self.connect() as db:self.assertEqual([r['market_id'] for r in db.execute('SELECT market_id FROM current_native_market_recovery')],['one'])

    async def test_lock_failure_releases_maintenance_owner_and_recovers(self):
        with self.connect() as blocker,self.connect() as db:
            with blocker.transaction():
                blocker.execute('LOCK TABLE current_grid_blob IN ACCESS EXCLUSIVE MODE')
                with self.assertRaises(LockNotAvailable):maintain(db,compact=False)
            result=maintain(db,compact=False)
            self.assertIn('after_bytes',result)
            self.assertEqual(db.execute('SHOW lock_timeout').fetchone()['lock_timeout'],'0')

    async def test_hot_table_vacuum_contention_defers_reuse_without_failing_maintenance(self):
        with self.connect() as blocker, self.connect() as db:
            db.execute('CREATE TABLE maintenance_hot_blocked (id integer)')
            db.execute('CREATE TABLE maintenance_hot_available (id integer)')
            with blocker.transaction():
                blocker.execute('LOCK TABLE maintenance_hot_blocked IN ACCESS EXCLUSIVE MODE')
                with patch('app.storage.storage_maintenance.PRESSURE_BYTES',0), patch(
                        'app.storage.storage_maintenance.HOT_TABLES',('maintenance_hot_blocked','maintenance_hot_available')):
                    result = maintain(db, compact=False, collecting=True)
            self.assertIn(dict(table='maintenance_hot_blocked',reason='reuse_lock_timeout'),result['deferred'])
            self.assertIn('after_bytes',result)
            self.assertEqual(db.execute('SHOW lock_timeout').fetchone()['lock_timeout'],'0')

    async def test_prospective_generation_trace_is_snapshot_bound_and_bounded(self):
        self.reconcile()
        with self.connect() as db:
            traces=db.execute("SELECT trace,admitted_at,completed_at,published_at FROM pipeline_generation WHERE trace<>'{}'::jsonb").fetchall()
        self.assertTrue(traces)
        for row in traces:
            self.assertLessEqual(len(row['trace']['witnesses']),8)
            self.assertTrue(row['trace']['captured_at'])
            self.assertTrue(row['admitted_at'])
            for value in row['trace']['witnesses']:self.assertNotIn('raw',value)

    async def test_receipt_audit_reclaims_pruned_pages_and_preserves_live_items(self):
        from app.storage import receipt_audit
        with self.connect() as db:
            db.execute('CREATE EXTENSION IF NOT EXISTS pgstattuple')
            # Keep the pruned pages for the tested rewrite even when a
            # background vacuum visits this disposable table first.
            db.execute('ALTER TABLE receipt_audit_item SET (vacuum_truncate=false)')
            try:
                db.execute("""INSERT INTO receipt_audit_item
                    (receipt_id,locator,disposition,last_stage,destinations,recorded_at)
                    SELECT 'sgo:pressure',i::text,'admitted','admission',
                        jsonb_build_object('payload',repeat('x',1000)),
                        now()-CASE WHEN i=1 THEN interval '0' ELSE interval '8h' END
                    FROM generate_series(1,2000) i""")
                receipt_audit.prune(db, db.execute('SELECT now() at').fetchone()['at'])
                db.execute('VACUUM receipt_audit_item')
                with (patch('app.storage.storage_maintenance.PRESSURE_BYTES',0),
                      patch('app.storage.storage_maintenance.MIN_REUSABLE_BYTES',128*1024)):
                    result = maintain(db)
                reclaimed = next(item for item in result['rewrites'] if item['table']=='receipt_audit_item')
                self.assertLess(reclaimed['after_bytes'],reclaimed['before_bytes'])
                self.assertEqual(db.execute("""SELECT locator FROM receipt_audit_item
                    WHERE receipt_id='sgo:pressure'""").fetchall(),[dict(locator='1')])
            finally:
                db.execute('ALTER TABLE receipt_audit_item RESET (vacuum_truncate)')

    async def test_measured_compaction_reduces_physical_guard_without_losing_live_rows(self):
        from app.storage.store import hashed
        with self.connect() as db:
            db.execute('CREATE EXTENSION IF NOT EXISTS pgstattuple')
            db.execute("INSERT INTO current_native_catalog_recovery(source,scope,header) VALUES ('kalshi','fixture','{}') ON CONFLICT(source) DO NOTHING")
            db.execute("""INSERT INTO current_native_market_recovery(source,market_id,metadata)
                SELECT 'kalshi','churn-'||i,jsonb_build_object('payload',
                    (SELECT string_agg(md5(i::text||':'||j::text),'') FROM generate_series(1,4096) j))
                FROM generate_series(1,400) i""")
            db.execute("DELETE FROM current_native_market_recovery WHERE market_id LIKE 'churn-%' AND (substring(market_id from 7))::int%20<>0")
            db.execute('VACUUM (TRUNCATE FALSE) current_native_market_recovery')
            from app.storage.recovery_codec import thaw
            def semantic_records():
                return [dict(row,metadata=thaw(row['metadata']),parsed=thaw(row['parsed'])) for row in db.execute(
                    'SELECT source,market_id,metadata,parsed FROM current_native_market_recovery ORDER BY source,market_id')]
            before=hashed(semantic_records())
            with patch('app.storage.storage_maintenance.PRESSURE_BYTES',0),patch('app.storage.storage_maintenance.MIN_REUSABLE_BYTES',128*1024),patch('app.storage.storage_maintenance.SQL_BYTE_CAP',sql_usage(db)):
                deferred=maintain(db,collecting=True)
            self.assertFalse(deferred['rewrites'])
            self.assertTrue(any(r['reason']=='rewrite_headroom' for r in deferred['deferred']))
            # Recovery may temporarily cross the operating cap, but preserves
            # the original until commit and reports its separate bounded peak.
            with patch('app.storage.storage_maintenance.PRESSURE_BYTES',0),patch('app.storage.storage_maintenance.MIN_REUSABLE_BYTES',128*1024),patch('app.storage.storage_maintenance.SQL_BYTE_CAP',sql_usage(db)):
                result=maintain(db)
            after=hashed(semantic_records())
            self.assertEqual(before,after)
            self.assertTrue(result['rewrites'])
            self.assertTrue(any(r['transient_peak_bound_bytes']>r['operating_cap_bytes'] for r in result['rewrites']))
            self.assertGreater(result['before_bytes']-result['after_bytes'],32*1024*1024)

    async def test_partition_reclamation_fits_runway_that_cannot_copy_whole_recovery(self):
        from app.storage.storage_maintenance import REWRITE_RUNWAY_BYTES
        with self.connect() as db:
            db.execute('CREATE EXTENSION IF NOT EXISTS pgstattuple')
            db.execute("INSERT INTO current_native_catalog_recovery(source,scope,header) VALUES('polymarket_us','partition-proof','{}') ON CONFLICT(source) DO NOTHING")
            db.execute("""INSERT INTO current_native_market_recovery(source,market_id,metadata)
                SELECT 'polymarket_us','partition-'||i,jsonb_build_object('payload',
                    (SELECT string_agg(md5(i::text||':'||j::text),'') FROM generate_series(1,4096) j))
                FROM generate_series(1,400) i""")
            db.execute("DELETE FROM current_native_market_recovery WHERE market_id LIKE 'partition-%' AND (substring(market_id from 11))::int%20<>0")
            db.execute('VACUUM (TRUNCATE FALSE) current_native_market_recovery')
            sizes=[r['bytes'] for r in db.execute("SELECT pg_total_relation_size(relid) bytes FROM pg_partition_tree('current_native_market_recovery') WHERE isleaf")]
            before=sql_usage(db);cap=before+max(sizes)+REWRITE_RUNWAY_BYTES+1
            self.assertGreater(before+sum(sizes)+REWRITE_RUNWAY_BYTES,cap)
            with patch('app.storage.storage_maintenance.PRESSURE_BYTES',0),patch('app.storage.storage_maintenance.SQL_BYTE_CAP',cap),patch('app.storage.storage_maintenance.MIN_REUSABLE_BYTES',128*1024),patch('app.storage.storage_maintenance.COMPACT_TABLES',('current_native_market_recovery',)),patch('app.storage.storage_maintenance.REWRITE_TURN_SECONDS',0):
                result=maintain(db,collecting=True)
            self.assertEqual(len(result['rewrites']),1)
            rewrite=result['rewrites'][0]
            self.assertTrue(rewrite['table'].startswith('current_native_market_recovery_p'))
            self.assertLess(rewrite['transient_peak_bound_bytes'],cap)
            self.assertGreater(rewrite['before_bytes']-rewrite['after_bytes'],128*1024)
            self.assertEqual(db.execute("SELECT count(*) n FROM current_native_market_recovery WHERE market_id LIKE 'partition-%'").fetchone()['n'],20)

    async def test_partition_upgrade_is_exact_atomic_and_refuses_unknown_dependents(self):
        from pathlib import Path
        from psycopg.types.json import Jsonb
        from psycopg.errors import DependentObjectsStillExist
        with self.connect() as db,db.transaction(force_rollback=True):
            db.execute('ALTER TABLE current_native_market_recovery DROP COLUMN receipt_fields')
            db.execute('ALTER TABLE current_native_market_recovery DROP COLUMN metadata_id')
            db.execute('DELETE FROM current_native_market_recovery')
            db.execute('CREATE TEMP TABLE legacy_recovery_shape (LIKE current_native_market_recovery INCLUDING ALL)')
            db.execute('DROP TABLE current_native_market_recovery')
            db.execute('CREATE TABLE current_native_market_recovery (LIKE legacy_recovery_shape INCLUDING ALL)')
            original=dict(title='original',period='full_game',sides=[dict(id='yes')],large='exact source text '*400,
                receipt='2026-11-04T00:00:00Z',number=10**70)
            db.execute('INSERT INTO current_native_market_recovery(source,market_id,metadata,parsed) VALUES(%s,%s,%s,%s)',('kalshi','upgrade-proof',Jsonb(original),Jsonb(original)))
            before=db.execute('SELECT * FROM current_native_market_recovery').fetchall()
            db.execute('CREATE TABLE unexpected_recovery_owner(source text,market_id text,FOREIGN KEY(source,market_id) REFERENCES current_native_market_recovery(source,market_id))')
            db.execute("INSERT INTO current_native_catalog_recovery(source,scope,header) VALUES('kalshi','upgrade','{}') ON CONFLICT(source) DO NOTHING")
            migration=(Path(__file__).resolve().parents[1]/'app/storage/migrations/061_native_recovery_partitions.sql').read_text()
            with self.assertRaises(DependentObjectsStillExist),db.transaction():db.execute(migration)
            self.assertEqual(before,db.execute('SELECT * FROM current_native_market_recovery').fetchall())
            db.execute('DROP TABLE unexpected_recovery_owner')
            db.execute("INSERT INTO current_native_catalog_recovery(source,scope,header) VALUES('kalshi','upgrade','{}') ON CONFLICT(source) DO NOTHING")
            with db.transaction():db.execute(migration)
            self.assertEqual(before,db.execute('SELECT * FROM current_native_market_recovery').fetchall())
            self.assertEqual(db.execute("SELECT count(*) n FROM pg_partition_tree('current_native_market_recovery') WHERE isleaf").fetchone()['n'],16)

    async def test_real_ingress_lock_timeout_advances_then_eventually_recovers(self):
        from app.storage import latest_board as latest
        from app.storage.current_rows import LOCK
        failed = []
        publish = latest.publish

        def blocked_publish(db, **kwargs):
            if failed:
                return publish(db, **kwargs)
            # Hold the real lock only across the first publication. A timer
            # started before planning can expire in independent calculations
            # and leave the write uncontested on a busy runner.
            with self.connect() as blocker, blocker.transaction():
                blocker.execute('SELECT pg_advisory_xact_lock(%s)', (LOCK,))
                try:
                    return publish(db, **kwargs)
                except LockNotAvailable:
                    failed.extend(kwargs['status']['capture_events'])
                    raise

        with self.connect() as db, patch.object(latest, 'publish', side_effect=blocked_publish):
            db.execute("SET lock_timeout='100ms'")
            admission = {'estimates_window_turn': 3}
            first = latest.reconcile(db, at=self.at.isoformat(), admission=admission)
            self.assertTrue(failed)
            self.assertTrue(first['published'])
            self.assertTrue(admission.get('estimates_rotation_after'))
            reasons = db.execute("SELECT reason FROM current_pipeline_attempt WHERE event_id=ANY(%s) AND branch='metrics'", (failed,)).fetchall()
            self.assertTrue(any(r['reason'] == 'attempt_LockNotAvailable' for r in reasons))
            latest.reconcile(db, at=self.at.isoformat(), admission=admission)
            self.assertTrue(db.execute('SELECT 1 FROM latest_board WHERE publication_events ?| %s', (failed,)).fetchone())

    async def test_admitted_capture_expansion_rotates_and_later_publishes(self):
        from app.storage import latest_board as latest
        original=latest._reconcile;deferred=[]
        def expanded(db,**kwargs):
            if not deferred:
                deferred.extend(kwargs['event_ids'])
                kwargs['reservation_bytes']=1
            return original(db,**kwargs)
        with self.connect() as db,patch.object(latest,'_reconcile',side_effect=expanded):
            admission={'estimates_window_turn':3}
            first=latest.reconcile(db,at=self.at.isoformat(),admission=admission)
            self.assertTrue(first['published'])
            self.assertTrue(admission.get('estimates_rotation_after'))
            self.assertTrue(any(e['reason']=='background_capture_changed' for e in first['errors']))
            latest.reconcile(db,at=self.at.isoformat(),admission=admission)
            self.assertTrue(db.execute('SELECT 1 FROM latest_board WHERE publication_events ?| %s',(deferred,)).fetchone())

    async def test_cleanup_cannot_delete_packet_while_reader_is_creating_lease(self):
        from app.storage.grid_packet_store import cleanup
        with self.connect() as db,self.connect() as reader:
            packet=put(db,b'concurrent-pinned-evidence')
            db.execute("UPDATE current_grid_blob SET unreferenced_at=now()-interval '10 minutes' WHERE id=%s",(packet,))
            with reader.transaction():
                reader.execute('SELECT id FROM current_grid_blob WHERE id=%s FOR KEY SHARE',(packet,))
                # Cleanup skips a packet owned by an in-progress pin transaction.
                cleanup(db)
                self.assertIsNotNone(db.execute('SELECT id FROM current_grid_blob WHERE id=%s',(packet,)).fetchone())
                reader.execute("INSERT INTO current_grid_read_lease VALUES ('concurrent-pin',now()+interval '1 minute',%s)",([packet],))
            cleanup(db)
            self.assertIsNotNone(db.execute('SELECT id FROM current_grid_blob WHERE id=%s',(packet,)).fetchone())
            db.execute("DELETE FROM current_grid_read_lease WHERE token='concurrent-pin'")
            cleanup(db)
            self.assertIsNone(db.execute('SELECT id FROM current_grid_blob WHERE id=%s',(packet,)).fetchone())

    async def test_locked_rewrite_does_not_starve_other_reclaimable_tables(self):
        with self.connect() as db,self.connect() as blocker:
            db.execute('CREATE EXTENSION IF NOT EXISTS pgstattuple')
            for name in ('maintenance_a','maintenance_b'):
                db.execute(f'CREATE TABLE {name}(id integer, payload text)')
                db.execute(f"INSERT INTO {name} SELECT i,(SELECT string_agg(md5(i::text||j::text),'') FROM generate_series(1,4096) j) FROM generate_series(1,300) i")
                db.execute(f'DELETE FROM {name} WHERE id>1')
                db.execute(f'VACUUM (TRUNCATE FALSE) {name}')
            with blocker.transaction():
                blocker.execute('LOCK TABLE maintenance_a IN ACCESS SHARE MODE')
                with patch('app.storage.storage_maintenance.COMPACT_TABLES',('maintenance_a','maintenance_b')),patch('app.storage.storage_maintenance.PRESSURE_BYTES',0):
                    result=maintain(db)
            self.assertIn(dict(table='maintenance_a',reason='lock_timeout'),result['deferred'])
            self.assertIn('maintenance_b',[r['table'] for r in result['rewrites']])
            self.assertEqual(db.execute('SELECT count(*) n FROM maintenance_a').fetchone()['n'],1)
            self.assertEqual(db.execute('SELECT count(*) n FROM maintenance_b').fetchone()['n'],1)

    async def test_expiry_lock_failure_still_runs_independent_retention(self):
        from types import SimpleNamespace
        from app.collection.current_database import DatabasePipeline
        from app.storage.current_rows import LOCK
        pipeline=DatabasePipeline(SimpleNamespace())
        with self.connect() as db,self.connect() as blocker:
            packet=put(db,b'expired despite expiry contention')
            db.execute("UPDATE current_grid_blob SET unreferenced_at=now()-interval '10 minutes' WHERE id=%s",(packet,))
            db.execute("INSERT INTO current_sgo_reference VALUES ('expired-reference','event','book',NULL,1,now()-interval '1 day','revision','{}')")
            db.execute("""INSERT INTO sgo_event_evidence (kind,event_id,received_order,expires_at,payload_bytes,facts)
                VALUES ('frame','event',1,now()-interval '1 day',2,'{}')""")
            with blocker.transaction():
                blocker.execute('SELECT pg_advisory_xact_lock(%s)',(LOCK,))
                def connection():
                    connection=self.connect()
                    connection.execute("SET lock_timeout='100ms'")
                    return connection
                with patch('app.collection.current_database.connect',side_effect=connection),self.assertRaises(LockNotAvailable):
                    pipeline.tick()
            self.assertIsNotNone(pipeline.maintenance)
            self.assertIn(dict(table='sportsgameodds_reference',reason='lock_busy'),pipeline.maintenance['deferred'])
            self.assertIsNone(db.execute('SELECT id FROM current_grid_blob WHERE id=%s',(packet,)).fetchone())
            self.assertIsNotNone(db.execute("SELECT id FROM current_sgo_reference WHERE id='expired-reference'").fetchone())
            self.assertIsNotNone(db.execute("SELECT event_id FROM current_sgo_event_frame WHERE event_id='event'").fetchone())
            result=maintain(db,compact=False)
            self.assertEqual(result['sgo_reference_expired'],1)
            self.assertEqual(result['sgo_frame_expired'],1)


class WorkingPartitionUpgradeSQL(LatestBoardFixture):
    def clear_source_state(self, db):
        db.execute('TRUNCATE current_source_status,current_refresh_scope')

    def admit(self,records):
        # Seed the historical ranked schema independently of today's writer.
        from contextlib import contextmanager
        from psycopg.types.json import Jsonb
        from app.storage.current_rows import CurrentRowStore, _OfferBatch, _ordered_writes

        @contextmanager
        def historical_writes(db):
            with _ordered_writes(db) as execute:
                def historical_execute(query, *args, **kwargs):
                    if query == "DELETE FROM current_row_state WHERE kind='scope' AND received_order<%s":
                        query = 'DELETE FROM current_refresh_scope WHERE received_order<%s'
                    elif query.startswith('SELECT contract_id,source_at,source_order,received_order'):
                        query = query.replace('native_book_id,','NULL AS native_book_id,')
                    elif query.startswith('UPDATE current_contract_storage SET independent_depth='):
                        _, contract, depth = args[0]
                        execute('DELETE FROM current_depth WHERE contract_id=%s', (contract,))
                        for level in depth.obj if depth else ():
                            execute('INSERT INTO current_depth VALUES(%s,%s,%s,%s,%s,%s)', (contract, *level))
                        return None
                    return execute(query, *args, **kwargs)
                yield historical_execute

        def flush_historical_offers(batch):
            if not batch.rows:
                return
            batch.execute('''INSERT INTO current_offer
                (contract_id,price_value,price_units,quantity_units,source_at,source_order,received_at,received_order,facts,revision)
                SELECT * FROM jsonb_to_recordset(%s) AS r(contract_id text,price_value text,price_units text,
                    quantity_units text,source_at text,source_order numeric,received_at text,received_order numeric,
                    facts jsonb,revision text)
                ON CONFLICT(contract_id) DO UPDATE SET
                    price_value=excluded.price_value,price_units=excluded.price_units,quantity_units=excluded.quantity_units,
                    source_at=excluded.source_at,source_order=excluded.source_order,received_at=excluded.received_at,
                    received_order=excluded.received_order,facts=excluded.facts,revision=excluded.revision''',
                (Jsonb(batch.rows),),synchronous=True)
            batch.rows.clear()
            batch.keys.clear()
            batch.size=0

        with (patch.object(CurrentRowStore,'replace_native_books'),
              patch.object(CurrentRowStore,'_link_native_offers'),
              patch.object(_OfferBatch,'flush',flush_historical_offers),
              patch('app.storage.current_rows._ordered_writes', historical_writes)):
            super().admit(records)
        with self.connect() as db:
            c=db.execute("SELECT * FROM current_contract WHERE venue='kalshi' LIMIT 1").fetchone()
            if c:
                db.execute("INSERT INTO current_native_book VALUES(%s,%s,%s,NULL,NULL,%s,1,'fixture-revision','contracts','open','synchronized',NULL,'[]',NULL,NULL)",
                    (c['venue'],c['event_id'],c['native_market_id'],self.at.isoformat()))
                db.execute("INSERT INTO current_native_depth VALUES(%s,%s,%s,%s,'asks',0,'0.37','usd_per_contract','9007199254740993.000001','contracts')",
                    (c['venue'],c['event_id'],c['native_market_id'],c['native_outcome_id']))

    @classmethod
    def setUpClass(cls):
        from pathlib import Path
        from uuid import uuid4
        from psycopg import sql
        from app.storage.store import Store

        # This case seeds pre-partition data on purpose. The shared template
        # validates the full installed manifest and cannot represent that schema.
        cls.name = 'prediction_arb_partition_upgrade_' + uuid4().hex[:10]
        with cls.connect('prediction_arb') as db:
            directory = Path(db.execute('SHOW data_directory').fetchone()['data_directory']).resolve()
            assert directory.parent.parent == Path('/tmp').resolve()
            assert directory.parent.name.startswith('predict-pg-')
            db.execute(sql.SQL('CREATE DATABASE {} TEMPLATE template0').format(sql.Identifier(cls.name)))
        try:
            with cls.connect() as db:
                Store(db).migrate(through='062_acquisition_evidence_partitions.sql')
        except BaseException:
            cls.tearDownClass()
            raise

    async def test_exact_populated_cutover_preserves_pins_triggers_foreign_keys_and_atomic_refusal(self):
        from psycopg.errors import DependentObjectsStillExist,RaiseException
        from app.storage.store import Store
        from app.storage import ordinary_publication as live,comparison_snapshot as snapshots
        order=dict(current_contract='id',current_offer='contract_id',
            current_native_depth='venue,event_id,native_market_id,native_outcome_id,side,level',
            comparison_snapshot='id',comparison_snapshot_result='id',comparison_live_read_fragment='member_id',
            comparison_live_head='singleton',comparison_live_component='id',comparison_live_member='result_id,member_id',
            comparison_live_lease='id')
        with self.connect() as db:
            # Write the historical SQL shape explicitly. Today's app is an
            # installed-schema client and does not emulate the pre-063 writer.
            from psycopg.types.json import Jsonb
            fields = dict(rows=[], pairs=[], games=[], references=[], issues=[], sources={})
            member = dict(fields, id='member', rows=[{'evidence_result_id':'member','id':'retained-quote'}],
                          captured_at=self.at.isoformat(), publication={'finance':'ready'})
            manifest = dict(fields, id='root', _read_fragments=['member'])
            for result in (member, manifest):
                key = result['id']
                db.execute('INSERT INTO comparison_snapshot (id,captured_at,inputs,automatic) VALUES(%s,%s,%s,true)',
                           (key, self.at, snapshots.pack({'id':key,'original':'exact'})))
                db.execute('''INSERT INTO comparison_snapshot_result (id,snapshot_id,assumptions,result,automatic)
                    VALUES(%s,%s,%s,%s,true)''', (key, key, Jsonb(snapshots.assumptions()[0]), snapshots.pack(result)))
            db.execute('INSERT INTO comparison_live_read_fragment VALUES(%s,%s,%s)',
                       ('member', Jsonb({'event_ids':['event'],'finance':'ready'}), snapshots.pack(member)))
            db.execute("UPDATE comparison_live_head SET result_id='root',generation=7")
            db.execute("INSERT INTO comparison_live_component VALUES('component','member','{}')")
            db.execute("INSERT INTO comparison_live_member VALUES('root','member')")
            db.execute("INSERT INTO comparison_live_lease VALUES('lease','member',now()+interval '2 hours')")
            db.execute("INSERT INTO comparison_snapshot_review VALUES('root')")
            db.execute("INSERT INTO comparison_snapshot_head VALUES(true,'root')")
            db.execute("INSERT INTO coverage_latest VALUES(true,%s,'coverage-revision','{}')", (self.at.isoformat(),))
            db.execute("INSERT INTO scanner_latest VALUES(true,'runtime',7,'deps',9,%s,'{}')", (self.at,))
            before={table:db.execute('SELECT * FROM '+table+' ORDER BY '+keys).fetchall()for table,keys in order.items()}
            db.execute('CREATE TABLE unknown_working_reference(id text REFERENCES comparison_snapshot_result(id))')
            with self.assertRaisesRegex(RaiseException,'unknown_foreign_dependency'):Store(db).migrate()
            db.execute('DROP TABLE unknown_working_reference')
            db.execute('CREATE VIEW unknown_working_dependent AS SELECT id FROM current_contract')
            with self.assertRaises(DependentObjectsStillExist):Store(db).migrate()
            self.assertEqual(db.execute("SELECT relkind FROM pg_class WHERE oid='current_contract'::regclass").fetchone()['relkind'],'r')
            for table,rows in before.items():self.assertEqual(rows,db.execute('SELECT * FROM '+table+' ORDER BY '+order[table]).fetchall())
            db.execute('DROP VIEW unknown_working_dependent')
            with self.assertRaisesRegex(ValueError,'unknown migration boundary'):Store(db).migrate(through='invented')
            Store(db).migrate(through='063_contract_offer_partitions.sql')
            self.assertEqual(db.execute("SELECT relkind FROM pg_class WHERE oid='current_contract'::regclass").fetchone()['relkind'],'p')
            self.assertEqual(db.execute("SELECT relkind FROM pg_class WHERE oid='current_native_depth'::regclass").fetchone()['relkind'],'r')
            Store(db).migrate(through='064_native_depth_partitions.sql')
            self.assertEqual(db.execute("SELECT relkind FROM pg_class WHERE oid='comparison_snapshot_result'::regclass").fetchone()['relkind'],'r')
            Store(db).migrate(through='065_immutable_publication_partitions.sql')
            for table,rows in before.items():self.assertEqual(rows,db.execute('SELECT * FROM '+table+' ORDER BY '+order[table]).fetchall())
            for table in tuple(order)[:6]:
                self.assertEqual(db.execute('SELECT count(*) n FROM pg_partition_tree(%s::regclass) WHERE isleaf',(table,)).fetchone()['n'],16)
            with db.transaction(force_rollback=True):
                contract=before['current_contract'][0]
                db.execute("UPDATE current_contract SET facts=facts||'{\"rule_note\":\"changed original rule\"}' WHERE id=%s",(contract['id'],))
                self.assertNotEqual(contract['contract_dependency'],db.execute('SELECT contract_dependency FROM current_contract WHERE id=%s',(contract['id'],)).fetchone()['contract_dependency'])
                offer=before['current_offer'][0]
                db.execute("UPDATE current_offer SET facts=jsonb_set(facts,'{original,value}','\"0.37\"') WHERE contract_id=%s",(offer['contract_id'],))
                self.assertNotEqual(offer['price_dependency'],db.execute('SELECT price_dependency FROM current_offer WHERE contract_id=%s',(offer['contract_id'],)).fetchone()['price_dependency'])
                db.execute('DELETE FROM current_event')
                for table in ('current_contract','current_offer','current_native_depth'):
                    self.assertEqual(db.execute('SELECT count(*) n FROM '+table).fetchone()['n'],0)
            Store(db).migrate(through='066_native_ladders.sql')
            self.assertEqual(db.execute("SELECT relkind FROM pg_class WHERE oid='current_native_depth'::regclass").fetchone()['relkind'],'v')
            self.assertEqual(db.execute("SELECT count(*) n FROM pg_partition_tree('current_native_ladder') WHERE isleaf").fetchone()['n'],16)
            self.assertEqual(before['current_native_depth'],db.execute('SELECT * FROM current_native_depth ORDER BY '+order['current_native_depth']).fetchall())
            self.assertEqual(before['comparison_live_lease'],db.execute('SELECT * FROM comparison_live_lease ORDER BY id').fetchall())
            Store(db).migrate(through='088_comparison_publication_owners.sql')
            self.assertEqual(live.status(db)['generation'],7)
            self.assertEqual(live.status(db)['result_id'],'root')
            self.assertEqual(db.execute('SELECT id,result FROM comparison_snapshot_result ORDER BY id').fetchall(),
                             [{k:r[k] for k in ('id','result')} for r in before['comparison_snapshot_result']])
            self.assertEqual(db.execute('SELECT id,inputs FROM comparison_snapshot ORDER BY id').fetchall(),
                             [{k:r[k] for k in ('id','inputs')} for r in before['comparison_snapshot']])
            root = snapshots.unpack(db.execute("SELECT result FROM comparison_snapshot_result WHERE id='root'").fetchone()['result'],db=db)
            self.assertEqual(root['rows'],member['rows'])
            self.assertEqual(db.execute("SELECT generation,scanner_runtime_revision FROM comparison_publication WHERE kind='scanner'").fetchone(),
                             {'generation':9,'scanner_runtime_revision':7})
            self.assertEqual(db.execute("SELECT revision FROM comparison_publication WHERE kind='coverage'").fetchone()['revision'],'coverage-revision')
            self.assertEqual(db.execute("SELECT result_id FROM comparison_result_reference WHERE kind='review'").fetchone()['result_id'],'root')
            db.execute("DELETE FROM comparison_result_reference WHERE kind='lease' AND holder='lease'")
            self.assertEqual(db.execute("SELECT count(*) n FROM comparison_result_reference WHERE kind='lease'").fetchone()['n'],0)
