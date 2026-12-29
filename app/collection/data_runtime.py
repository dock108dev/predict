"""Independent collection and shared calculation owner for the ordinary database."""
import argparse
import asyncio
from contextlib import suppress
from datetime import timedelta
import inspect
import json
import logging
import os
import signal
import sys
from threading import Timer
from app.diagnostics import failure
from app.storage.store import connect, Store
from app.dashboard.current_state import CurrentStore, SelectionError
from .current_policy import DEFAULT, PAUSABLE_SOURCES, RETIRED_ODDS_REASON, RETIRED_ODDS_SOURCE, ROOT, load, candidate
from .current_service import CurrentService
from .local_ownership import LocalOwnership
from .shutdown import Cleanup, cancel_and_join
from .runtime_status import RuntimeState, RUNTIME_LOCK


class ShutdownDeadline:
    """Bound process exit even if an async cleanup or executor never joins."""

    def __init__(self, seconds=105):
        self.seconds = seconds
        self.timer = None
        self.phase = 'shutdown_requested'

    def arm(self):
        if self.timer is None:
            self.timer = Timer(self.seconds, self.expire)
            self.timer.daemon = True
            self.timer.start()

    def expire(self):
        # Exit terminates the source before OS and PostgreSQL ownership can
        # pass to another collector. Durable reservations remain untouched.
        try:
            os.set_blocking(2, False)
            os.write(2, f'data_runtime_shutdown_timeout phase={self.phase}\n'.encode())
        finally:
            os._exit(1)

    def cancel(self):
        if self.timer is not None:
            self.timer.cancel()


class DataRuntime:
    """One OS + database owner, with fixture-injectable source/calculation owners."""
    def __init__(self, service=None, *, connector=connect, owner=None,
                 board_factory=None, config_path=None, shutdown_deadline=None):
        self.connector = connector
        self.state = RuntimeState(connector)
        self.owner = owner or LocalOwnership(ROOT / '.local/predict-data-runtime-owner.lock')
        self.service = service
        self.config_path = config_path
        self.shutdown_deadline = shutdown_deadline
        self.board_factory = board_factory
        self.board = self.store = self.lock_connection = None
        self.paused_sources = set()
        self.global_stopped = False
        self.stopping = asyncio.Event()
        self.heartbeat_task = self.command_task = None
        self.failed = False
        self.selected_fees = None
        self.loop_progress = None
        self.memory_task = None
        self.account_projection = None
        self.retained_memory = None
        self.storage_interval_requested = False
        self.storage_interval = False
        self.sql_bytes = None
        self.board_sql_bytes = None
        self.storage_maintenance = None
        self.startup_maintenance = None
        self.daily_coverage = None
        self.paper_health = {name: dict(state='starting') for name in ('decisions', 'grading')}
        self.paper_audit = {}
        self.cleanup = Cleanup(__name__)
        self._closing = asyncio.Lock()
        self.supervised = {}
        self._released = False

    def prepare_status(self):
        from .background_work import BACKGROUND
        from .runtime_work import prepare
        self.service.worker_health = prepare(
            self.service, getattr(self.board, 'dashboard', None), self.paper_health, self.paper_audit)
        self.service.background_work = dict(BACKGROUND.snapshot(),retained_memory=self.retained_memory,loop_progress=self.loop_progress.snapshot() if self.loop_progress else None,progress=getattr(self.board,'progress',{}),
            component_admission=dict(getattr(self.board,'admission_status',{})),coverage_progress=getattr(self.board,'last_coverage',None),
            catalog_transfer=getattr(getattr(getattr(self.service,'ingress',None),'catalog_preparer',None),'metrics',None),
            startup_storage_maintenance=self.startup_maintenance, storage_maintenance=self.storage_maintenance)
        self.service.background_calculations = dict(
            board='pending' if self.board is None else 'unavailable' if getattr(self.board, 'error', None) else 'running',
            board_error=None if self.board is None or not getattr(self.board, 'error', None) else 'background_board_unavailable',
            coverage='retired' if self.board is None or not getattr(self.board, 'coverage_task', None) else 'unavailable'
                if getattr(self.board,'coverage_error',None) else 'pending'
                if not getattr(self.board,'last_coverage',None) or getattr(self.board,'last_coverage',{}).get('deferred') else 'running',
            coverage_error=None if self.board is None else getattr(self.board,'coverage_error',None),
            observations='pending' if self.board is None else 'unavailable'
                if getattr(self.board,'observation_error',None) or getattr(self.board,'task',None) and self.board.task.done()
                else 'stopped' if getattr(self.board,'closed',False) else 'running')

    def record_paper_health(self, name, status):
        row = self.paper_health[name]
        previous = row.get('reason')
        if 'retry_at' not in status:
            row.pop('retry_at', None)
        row.update(status)
        if status['state'] in ('failed', 'retrying') and row.get('reason') != previous:
            self.service.issue('paper', 'local_defect', row['reason'])

    def persist(self, phase='running'):
        self.prepare_status()
        self.state.write(self.service, state=phase, paused_sources=self.paused_sources,
                         global_stopped=self.global_stopped)

    async def persist_control(self, phase='running'):
        self.prepare_status()
        value=self.state.snapshot(self.service,state=phase,paused_sources=self.paused_sources,
                                  global_stopped=self.global_stopped)
        from .bulk_checkpoint import owned_thread
        await owned_thread(self.state.write_snapshot, value, terminal=phase in ('stopped', 'failed'))

    async def persist_heartbeat(self):
        from .bulk_checkpoint import owned_thread
        if isinstance(self.service,CurrentService) and self.service.database_mode:
            if self.account_projection is None:
                from .quota_status import AccountProjection
                self.account_projection=AccountProjection()
            accounting=await self.service.status_accounting_async(self.account_projection)
        else:accounting=await owned_thread(self.service.status_accounting)
        self.prepare_status()
        try:
            value=self.state.snapshot(self.service, paused_sources=self.paused_sources,
                                      global_stopped=self.global_stopped,accounting=accounting)
        except RuntimeError as exc:
            if str(exc) not in ('dictionary changed size during iteration',
                                'dictionary keys changed during iteration',
                                'Set changed size during iteration'):
                raise
            # Ingress workers update diagnostic containers on their threads.
            # Keep the last complete status and try again on the next tick.
            failure(__name__, 'data_runtime_status_snapshot_busy', exc)
            return False
        return await owned_thread(self.state.write_snapshot, value, heartbeat=True)

    async def start(self):
        # Acquire before migration, epoch access, source construction or dispatch.
        self.owner.acquire('data-runtime-starting')
        try:
            from .loop_progress import LoopProgress
            self.loop_progress = LoopProgress()
            self.loop_progress.start()
            self.lock_connection = self.connector()
            locked = self.lock_connection.execute('SELECT pg_try_advisory_lock(%s) AS held', (RUNTIME_LOCK,)).fetchone()['held']
            if not locked:
                raise ValueError('Another data runtime owns this database')
            from app.storage.storage_maintenance import maintain
            from .bulk_checkpoint import owned_thread
            self.startup_maintenance = await owned_thread(maintain, self.lock_connection)
            self.resource_guard()
            Store(self.lock_connection).ensure_runtime_schema()
            self.paused_sources, self.global_stopped = self.state.retained_controls()
            if self.service is None:
                self.service = CurrentService(config=load(self.config_path), config_loader=lambda: load(self.config_path),
                    retained_directory=ROOT / '.local/predict-odds/diagnostics', database_mode=True,
                    paused_sources=self.paused_sources, globally_stopped=self.global_stopped)
            else:
                self.service.paused_sources = set(self.paused_sources)
                self.service.globally_stopped = self.global_stopped
            # Even an explicitly stopped owner needs its exact source identity
            # for guarded recovery; this does not consume acquisition authority.
            if self.global_stopped and self.service.digest is None:
                self.service.digest = candidate()[0]
            from .background_work import BACKGROUND
            BACKGROUND.limit=self.service.config['rss_bytes']
            # The owner's bulk configuration retains large native catalogs and
            # images. Keep a quarter of that existing limit for a concurrent
            # source pass; this never raises the fatal process ceiling.
            BACKGROUND.runway=max(160*1024*1024,BACKGROUND.limit//4)
            self.store = CurrentStore(self.service)
            await self.persist_control('starting')
            if self.stopping.is_set():
                return
            await self.service.start(self.store)
            BACKGROUND.acquisition_pressure=self.acquisition_pressure
            BACKGROUND.critical_acquisition_pressure=lambda:self.acquisition_pressure(critical=True)
            await self.persist_control()
            if self.board_factory:
                self.board = self.board_factory(self.service)
                result = self.board.start()
                if inspect.isawaitable(result):
                    await result
            if isinstance(self.service, CurrentService) and self.service.database_mode:
                from .mens_d1_jobs import DailyCoverageJobs
                self.daily_coverage = DailyCoverageJobs(self, connector=self.connector)
                self.daily_coverage.start()
            from .retained_memory import watch
            self.memory_task=asyncio.create_task(watch(self),name='predict-retained-memory')
            self.heartbeat_task = asyncio.create_task(self.heartbeat(), name='predict-data-heartbeat')
            self.command_task = asyncio.create_task(self.commands(), name='predict-data-controls')
        except BaseException:
            self.failed = True
            try:
                await self.close()
            except (Exception, asyncio.CancelledError) as exc:
                failure(__name__, 'data_runtime_start_cleanup', exc)
            raise

    def acquisition_pressure(self, *, critical=False):
        """Yield to owned source admission and measured transport pressure.

        Initial images may never exist for inactive subscribed markets. Raw and
        normalized images are replaceable maps bounded by market cardinality;
        their age measures service latency, not impending transport overflow.
        Ordered deltas alone cannot be replaced and retain capacity priority.
        """
        if self.service is None or not self.service.dispatch:return False
        if getattr(getattr(self.service, 'ingress', None), 'tasks', None):
            return True
        for venue in ('kalshi','polymarket_us'):
            worker=self.service.workers.get(venue)
            if worker is None or worker.closed or worker.failed or venue in self.service.paused_sources:continue
            metrics=worker.metrics
            restoration = metrics.get('restoration') or {}
            if not critical and restoration.get('stage') in (
                    'loading_saved_catalog', 'validating_saved_markets', 'admitting_saved_catalog'):
                # Coverage work can retry while the
                # native source rebuilds its catalog. Ordinary odds delivery
                # continues and the source keeps its existing guards.
                task = getattr(self.service, 'tasks', {}).get(venue)
                if task is not None and not task.done():
                    return True
            limit=metrics.get('receive_buffer_limit_bytes',32*1024*1024)
            if metrics.get('receive_buffer_bytes',0)>=limit*(.75 if critical else .5):return True
        return False

    def resource_guard(self):
        from .continuous import rss
        from .current_storage_policy import BOARD_SQL_BYTE_CAP, SQL_BYTE_CAP, require_disk_space, sql_allocation_usage
        require_disk_space(ROOT / '.local/postgres')
        total, self.sql_bytes, self.board_sql_bytes = sql_allocation_usage(self.lock_connection)
        if total >= SQL_BYTE_CAP + BOARD_SQL_BYTE_CAP:
            raise ValueError('data_runtime_sql_storage_guard')
        sampled = rss()
        if self.service is not None:
            self.service.sampled_rss = sampled
            self.service.peak_rss = max(getattr(self.service, 'peak_rss', 0), sampled)
        config=self.service.config if self.service is not None and hasattr(self.service,'config') else load(self.config_path)
        if sampled >= config['rss_bytes']:
            raise ValueError('data_runtime_memory_guard')

    async def heartbeat(self):
        observed_tasks = set()
        status_task = None
        try:
            while not self.stopping.is_set():
                # Also prove that our session-level database ownership survived.
                # A dropped lock connection must stop dispatch before reconnect.
                await asyncio.to_thread(self.lock_connection.execute, 'SELECT 1')
                if self.command_task and self.command_task.done():
                    self.command_task.result()
                    raise RuntimeError('data_runtime_controls_stopped')
                if (not self.global_stopped and getattr(self.service, 'stop_reason', None)
                        and getattr(self.service, 'closed', False)):
                    # The source watchdog can finish its own cleanup before the
                    # runtime heartbeat observes the resource spike. Exiting
                    # hands recovery back to the process supervisor.
                    raise RuntimeError('data_runtime_resource_shutdown')
                for worker, attribute, error_field in (
                    (self.board, 'task', 'observation_error'),
                    (self.board, 'estimate_task', 'estimate_error'),
                    (self.board, 'coverage_task', 'coverage_error'),
                ):
                    task = getattr(worker, attribute, None)
                    if task and task.done():
                        if task not in observed_tasks:
                            observed_tasks.add(task)
                            error = None if task.cancelled() else task.exception()
                            failure(__name__, 'data_runtime_worker_stopped',
                                    error or RuntimeError('background_worker_stopped'))
                        setattr(worker, error_field, 'background_calculation_worker_stopped')
                        if error_field != 'coverage_error':
                            worker.error = 'background_calculation_worker_stopped'
                await asyncio.to_thread(self.resource_guard)
                # Measured pressure/deferred rewrites initiate an orderly interval.
                # Close every dispatch owner before startup uses its separate allowance.
                maintenance=getattr(getattr(self.service,'database',None),'maintenance',None)
                if self.storage_interval_due(maintenance):
                    logging.getLogger(__name__).warning(
                        'Starting storage maintenance interval at %d database bytes', self.sql_bytes)
                    self.storage_interval = True
                    self.begin_shutdown()
                    break
                # A slow account projection can span multiple heartbeat
                # intervals. Keep one status writer and renew liveness only
                # after checking ownership and resource guards on this tick.
                if status_task is None or status_task.done():
                    if status_task is not None:
                        status_task.result()
                    status_task = asyncio.create_task(self.persist_heartbeat(), name='predict-runtime-status')
                await asyncio.to_thread(self.state.renew_heartbeat, self.service.runtime_id)
                try:
                    await asyncio.wait_for(self.stopping.wait(), 1)
                except TimeoutError:
                    pass
        except Exception as exc:
            failure(__name__, 'data_runtime_heartbeat', exc)
            self.failed = True
            self.begin_shutdown()
        finally:
            if status_task is not None:
                await cancel_and_join(status_task)

    def storage_interval_due(self, maintenance):
        from app.storage.storage_maintenance import MIGRATOR_REQUIRED, physical_maintenance_allowed
        from .current_storage_policy import BOARD_SQL_BYTE_CAP, MIB

        interval = self.storage_interval_requested or needs_storage_interval(maintenance, sql_bytes=self.sql_bytes)
        board_pressure = self.board_sql_bytes is not None and self.board_sql_bytes >= BOARD_SQL_BYTE_CAP - 128 * MIB
        if (interval or board_pressure) and not physical_maintenance_allowed(self.lock_connection):
            if self.storage_maintenance is None:
                logging.getLogger(__name__).warning(
                    'Physical maintenance requires the migrator at %s shared bytes and %s board bytes',
                    self.sql_bytes, self.board_sql_bytes)
                self.service.issue('service', 'resource', MIGRATOR_REQUIRED)
            self.storage_maintenance = dict(state='deferred', reason=MIGRATOR_REQUIRED,
                                            shared_bytes=self.sql_bytes, board_bytes=self.board_sql_bytes)
            return False
        self.storage_maintenance = None
        if not interval:
            return False
        self.storage_interval_requested = True
        return self.storage_interval_ready()

    def storage_interval_ready(self):
        daily_idle = not self.daily_coverage or self.daily_coverage.idle.is_set()
        worker = self.service.workers.get('sportsgameodds')
        if worker is not None:
            return worker.request_storage_interval() and daily_idle
        return daily_idle

    async def commands(self):
        # Keep one session for the command poll instead of opening ten database
        # connections per second alongside ingestion and publication.
        from .bulk_checkpoint import owned_thread
        db = await owned_thread(self.connector)
        try:
            await self.poll_commands(db)
        finally:
            await owned_thread(db.close)

    async def poll_commands(self, db):
        from .bulk_checkpoint import owned_thread
        while not self.stopping.is_set():
            for pending in await owned_thread(self.state.pending, db):
                if self.stopping.is_set():
                    break
                identity = pending['id']
                command = await owned_thread(self.state.claim, db, identity, self.service.runtime_id)
                if command is None:
                    # Refresh the queue on the next tick without overtaking a
                    # command whose owner or row was briefly locked.
                    break
                # Shutdown can start while the claim transaction is on a worker thread.
                if self.stopping.is_set():
                    await owned_thread(self.state.acknowledge, db, identity, dict(
                        error='data_runtime_control_stopping',
                        reason='The owning runtime started shutting down before this control ran.'), failed=True)
                    break
                failed = False
                try:
                    details = await self.control(command['action'], command['body'])
                    await self.persist_control()
                    result = dict(acknowledged=True, runtime_id=self.service.runtime_id,
                                  action=command['action'])
                    if isinstance(details, dict):
                        result.update(details)
                except SelectionError as exc:
                    await self.persist_control()
                    failed, result = True, exc.body
                except Exception as exc:
                    failure(__name__, 'data_runtime_control', exc)
                    await self.persist_control()
                    failed, result = True, dict(error='data_runtime_control_failed',
                        reason='The owning data runtime could not safely finish this control.')
                await owned_thread(self.state.acknowledge, db, identity, result, failed=failed)
            await asyncio.sleep(.1)

    async def control(self, action, body):
        if action == 'stop' and body == {}:
            persistence_error = 'stop_persistence_unconfirmed'
            if persistence_error in self.service.cleanup_errors:self.service.cleanup_errors.remove(persistence_error)
            self.global_stopped = self.service.globally_stopped = True
            self.service.dispatch=False
            self.service.ingress.revoke()
            persisted = False
            try:
                await self.persist_control('stopping')
                persisted = True
            except Exception as exc:
                failure(__name__, 'data_runtime_stop_persistence', exc)
            clean = await self.withdraw(self.service.close(), wait_daily=True) and self.service.cleanup_complete
            if not persisted:self.service.cleanup_errors.append(persistence_error)
            if not clean:
                raise SelectionError(409, 'cleanup_safety_unresolved', 'Acquisition is withdrawn. Retry Stop to confirm cleanup.')
            if not persisted:
                raise SelectionError(409, persistence_error, 'Acquisition is withdrawn. Retry Stop to confirm it is saved.')
        elif (action in ('refresh', 'recover_accounting')
                or action == 'pause' and body == {'source': RETIRED_ODDS_SOURCE}):
            raise SelectionError(409, 'provider_retired', RETIRED_ODDS_REASON)
        elif action == 'refresh_sgo' and body == {}:
            worker = self.service.workers.get('sportsgameodds')
            if (worker is None or not getattr(self.service, 'activity_mode_enabled', False)
                    or not self.service.dispatch or self.global_stopped or 'sportsgameodds' in self.paused_sources):
                raise SelectionError(409, 'sgo_refresh_unavailable', 'SportsGameOdds collection must be running to refresh.')
            return {'refresh': worker.queue_manual_reference_refresh()}
        elif action == 'pause' and set(body) == {'source'} and body['source'] in PAUSABLE_SOURCES:
            venue = body['source']
            worker = self.service.workers.get(venue)
            dashboard_depth = getattr(self.board, 'dashboard', None)
            dashboard_owner = venue == 'novig' or dashboard_depth is not None and venue in ('kalshi', 'polymarket_us')
            if worker is None and not (dashboard_owner and self.service.dispatch):
                raise SelectionError(409, 'source_not_running', 'This source is not running.')
            if worker is not None:
                worker.closed = True
                if hasattr(worker, 'lifecycle'):
                    worker.lifecycle.revoke()
            self.service.ingress.revoke(venue)
            self.paused_sources.add(venue)
            self.service.paused_sources = set(self.paused_sources)
            await self.persist_control()
            finite_clean = await self.withdraw(self.service.pause(venue), finite=venue=='kalshi')
            if not finite_clean:
                raise SelectionError(409,'cleanup_safety_unresolved','The finite operation has not confirmed transport cleanup.')
        elif action == 'collect_selected_fees':
            from .selected_fee_operation import SelectedFeeOperation
            if self.selected_fees is None:self.selected_fees=SelectedFeeOperation(self)
            try:return await self.selected_fees.start(body)
            except (ValueError,OSError) as exc:
                failure(__name__, 'selected_fee_control_refused', exc)
                raise SelectionError(409,'selected_fee_control_refused',
                    'The selected fee operation was refused; inspect the data runtime log and Admin status.') from None
        elif action == 'recover' and set(body) == {'runtime_id', 'candidate_digest'}:
            # Do not clear a persisted Stop unless recovery actually succeeds.
            old_stop = self.global_stopped
            self.service.globally_stopped = False
            try:
                await self.service.recover(body['runtime_id'], body['candidate_digest'])
            except BaseException:
                self.service.globally_stopped = old_stop
                raise
            self.global_stopped = False
        else:
            raise SelectionError(400, 'data_runtime_control_invalid', 'Exact supported data runtime control required.')
        if action in ('stop', 'pause') and self.service.cleanup_errors:
            raise SelectionError(409, 'cleanup_safety_unresolved', 'The owning runtime withdrew acquisition, but safe cleanup remains unresolved.')

    async def withdraw(self, ordinary, *, finite=True, wait_daily=False):
        # Schedule ordinary revocation first; neither cleanup may delay or skip
        # the other. A supplemental failure cannot leave source dispatch alive.
        operations=[ordinary]
        if finite and self.selected_fees:operations.append(self.selected_fees.stop())
        if wait_daily and self.daily_coverage:operations.append(self.daily_coverage.wait_idle())
        if wait_daily:
            # A full Stop retries both shutdown owners and can supersede
            # their previous command-level error. Each operation is checked below.
            self.service.cleanup_errors = [code for code in self.service.cleanup_errors
                if code not in ('source_cleanup_unresolved', 'selected_fee_cleanup_unresolved')]
        results=await asyncio.gather(*operations,return_exceptions=True)
        failures = {
            'source_cleanup_unresolved': isinstance(results[0], BaseException),
            'selected_fee_cleanup_unresolved': any(value is not True for value in results[1:]),
        }
        for code, failed in failures.items():
            if failed and code not in self.service.cleanup_errors:self.service.cleanup_errors.append(code)
        return not any(failures.values())

    def begin_shutdown(self):
        if self.shutdown_deadline is not None:
            self.shutdown_deadline.arm()
        self.stopping.set()
        if self.service is not None:
            self.service.dispatch = False

    def shutdown_phase(self, phase):
        if self.shutdown_deadline is not None:
            self.shutdown_deadline.phase = phase

    async def close(self):
        self.begin_shutdown()
        async with self._closing:
            if not self._released:
                await self._close()
                self._released = True

    async def _close(self):
        cleanup = self.cleanup

        async def attempt(operation, action, **options):
            self.shutdown_phase(operation)
            success = await cleanup.attempt(operation, action, **options)
            if cleanup.errors:
                self.failed = True
            return success

        async def stop_fees():
            if not await self.selected_fees.stop('selected_fee_runtime_closing'):
                raise OSError('selected_fee_cleanup_unresolved')

        for task in self.supervised.values():
            if not task.cancelling():
                task.cancel()
        if self.loop_progress:
            budget = getattr(self.service, 'config', {}).get('cleanup_seconds', DEFAULT['cleanup_seconds'])
            await attempt('data_runtime_loop_progress_close', self.loop_progress.close, timeout=budget)
        if self.selected_fees:
            if not await attempt('data_runtime_finite_close', stop_fees):
                if 'selected_fee_cleanup_unresolved' not in self.service.cleanup_errors:
                    self.service.cleanup_errors.append('selected_fee_cleanup_unresolved')
        if self.daily_coverage:
            await attempt('data_runtime_daily_coverage_close', self.daily_coverage.close)
        for name, task in (('heartbeat', self.heartbeat_task), ('controls', self.command_task),
                           ('memory', self.memory_task), *self.supervised.items()):
            if task and task is not asyncio.current_task():
                async def join(task=task):
                    if not task.cancelling():
                        task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
                await attempt(f'data_runtime_{name}_close', join)
        if self.service is not None and 'data_runtime_owner_release' not in cleanup.completed:
            if self.store and 'data_runtime_terminal_status' not in cleanup.completed | cleanup.pending.keys():
                await attempt('data_runtime_stopping_status', lambda: self.persist_control('stopping'))
            # Both owners have their own bounded drains (including the longer
            # maintenance allowance) inside the process shutdown deadline.
            await attempt('data_runtime_source_close', lambda: self.service.close(storage_interval=True)
                          if self.storage_interval else self.service.close(), timeout=None, remember=False)
            if getattr(self.service, 'cleanup_errors', None):
                self.failed = True
            if self.board:
                await attempt('data_runtime_board_close', self.board.close, timeout=None)
            if self.store:
                await attempt('data_runtime_store_close', self.store.close)
        if self.account_projection is not None:
            if await attempt('data_runtime_account_projection_close', self.account_projection.close):
                self.account_projection = None
        unresolved = isinstance(self.service, CurrentService) and not self.service.cleanup_complete
        if unresolved:
            self.failed = True
        clean = 'data_runtime_stopped_status'
        failed = 'data_runtime_terminal_status'
        database = 'data_runtime_database_close'
        owner = 'data_runtime_owner_release'
        drains = cleanup.pending.keys() - {clean, failed, database, owner}
        blocked = drains or (isinstance(self.service, CurrentService) and (cleanup.errors or unresolved))
        if not blocked:
            if self.lock_connection is not None:
                if await attempt(database, self.lock_connection.close):
                    self.lock_connection = None
            if self.lock_connection is None or not isinstance(self.service, CurrentService):
                await attempt(owner, self.owner.release)

        # No clean terminal status before both releases. An older pending write
        # must finish before a failure report can supersede it on retry.
        if self.store and 'data_runtime_stopping_status' not in cleanup.pending:
            async def report_clean():
                try:
                    await self.persist_control('stopped')
                finally:
                    # The bounded wait expired. Correct a late write even
                    # when asyncio.run cancels this task during teardown.
                    if self.failed:
                        try:
                            await self.persist_control('failed')
                        except (Exception, asyncio.CancelledError) as exc:
                            failure(__name__, failed, exc)
                        else:
                            cleanup.completed.add(failed)

            if not self.failed or clean in cleanup.pending:
                await attempt(clean, report_clean)
            if self.failed and clean not in cleanup.pending:
                await attempt(failed, lambda: self.persist_control('failed'))
        cleanup.finish()
        if unresolved:
            raise RuntimeError('data_runtime_source_cleanup_unresolved')


def needs_storage_interval(report, *, sql_bytes=None):
    from .current_storage_policy import BOARD_SQL_BYTE_CAP, SQL_BYTE_CAP, MIB
    # A busy publication lock can prevent the minute maintenance scan from
    # measuring deferred rewrites. The independent measured database size still
    # needs an orderly interval before ingress hits the fatal cap. Do not wait
    # for a stale/empty deferred list to describe that already observed pressure.
    if sql_bytes is not None and sql_bytes >= SQL_BYTE_CAP-128*MIB:
        return True
    if not isinstance(report, dict):
        return False
    shared_pressure = report.get('after_bytes', 0) >= SQL_BYTE_CAP - 192 * MIB
    board_pressure = report.get('board_after_bytes', 0) >= BOARD_SQL_BYTE_CAP - 128 * MIB
    return any(r['reason'] == 'rewrite_headroom' and r.get('reusable_bytes', 0) >= 32 * MIB
               and (board_pressure if r.get('board') else shared_pressure)
               for r in report.get('deferred', ()))


async def supervise_paper_results(runtime):
    from .runtime_status import clock

    stopping = runtime.stopping
    failures = 0
    backoff = DEFAULT['backoff_seconds']
    try:
        while not stopping.is_set():
            started = clock()
            try:
                worker = await asyncio.create_subprocess_exec(
                    sys.executable, '-m', 'app.research.paper_result_worker', stdout=asyncio.subprocess.PIPE)
            except OSError as error:
                failure(__name__, 'paper_result_worker_start', error)
                reason = 'paper_worker_start_failed'
            else:
                reason = 'paper_worker_exited'
                for status in runtime.paper_health.values():
                    status.update(state='starting', reason=None, failures=0, started_at=started.isoformat())
                    for key in ('last_attempt_at', 'retry_at', 'sqlstate'):
                        status.pop(key, None)
                try:
                    while line := await worker.stdout.readline():
                        try:
                            frame = json.loads(line)
                            runtime.record_paper_health(frame['worker'], frame['status'])
                        except (KeyError, TypeError, ValueError) as error:
                            failure(__name__, 'paper_worker_status', error)
                    await worker.wait()
                finally:
                    if worker.returncode is None:
                        with suppress(ProcessLookupError):
                            worker.terminate()
                        try:
                            await asyncio.wait_for(worker.wait(), timeout=5)
                        except TimeoutError:
                            with suppress(ProcessLookupError):
                                worker.kill()
                            await worker.wait()
                if not stopping.is_set():
                    logging.warning('Paper result worker exited (%s); restarting', worker.returncode)
            if clock() - started >= timedelta(seconds=60):
                failures = 0
            failures += 1
            if stopping.is_set():
                break
            delay = backoff[min(failures, len(backoff)) - 1]
            status = dict(state='retrying', reason=reason, failures=failures, sqlstate=None,
                          retry_at=(clock() + timedelta(seconds=delay)).isoformat())
            for name in runtime.paper_health:
                runtime.record_paper_health(name, status)
            with suppress(TimeoutError):
                await asyncio.wait_for(stopping.wait(), timeout=delay)
    finally:
        if stopping.is_set():
            for name in runtime.paper_health:
                runtime.record_paper_health(name, dict(state='stopped', reason=None, sqlstate=None))


async def observe_paper(runtime):
    from .bulk_checkpoint import owned_thread
    from .runtime_work import paper_progress, read_paper_audit
    from .runtime_status import clock

    incident = None
    while not runtime.stopping.is_set():
        audit = await owned_thread(read_paper_audit, runtime.connector)
        for name, row in audit.items():
            runtime.paper_audit.setdefault(name, {}).update(row)
        decisions = paper_progress(runtime.paper_health, runtime.paper_audit, clock())['decisions']
        current = decisions['reason'] if decisions['state'] == 'degraded' else None
        if current and current != incident:
            runtime.service.issue('paper', 'local_defect', current)
        incident = current
        await asyncio.sleep(5)


async def run(config_path=None, shutdown_deadline=None):
    from app.collection.pregame_owner import PregameOwner
    runtime = DataRuntime(config_path=config_path, board_factory=PregameOwner,
                          shutdown_deadline=shutdown_deadline)
    loop = asyncio.get_running_loop()
    signalled=False
    def stop():
        nonlocal signalled
        signalled=True
        runtime.begin_shutdown()
    for name in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(name, stop)
    await runtime.start()
    try:
        if os.environ.get('PREDICT_COLLECTOR_SUPERVISED') == '1':
            from .release_drain import supervise
            runtime.supervised['release-drain'] = asyncio.create_task(supervise(runtime))
        from .public_fee_refresh import run as refresh_public_fees
        for name, start in (('public-fee-schedule', refresh_public_fees), ('paper-results', supervise_paper_results),
                            ('paper-audit', observe_paper)):
            runtime.supervised[name] = asyncio.create_task(start(runtime), name='predict-' + name)
        await runtime.stopping.wait()
    except BaseException:
        runtime.failed = True
        try:
            await runtime.close()
        except (Exception, asyncio.CancelledError) as exc:
            failure(__name__, 'data_runtime_supervisor_cleanup', exc)
        raise
    await runtime.close()
    runtime.shutdown_phase('data_runtime_event_loop_close')
    return int(runtime.failed), runtime.storage_interval and not runtime.failed and not signalled


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--current-config', help='Existing bounded source configuration')
    args = parser.parse_args()
    deadline = ShutdownDeadline()
    try:
        from .runtime_scheduling import collection_scheduling
        with collection_scheduling():
            result, planned_restart = asyncio.run(run(args.current_config, deadline))
    except (Exception, asyncio.CancelledError) as exc:
        # The process boundary must not print credential-bearing exception text.
        failure(__name__, 'data_runtime_process', exc)
        raise SystemExit(1) from None
    # Docker supervises hosted handoffs. Standalone local launches retain
    # a fresh-interpreter handoff after a successful drain.
    if planned_restart and os.environ.get('PREDICT_COLLECTOR_SUPERVISED') != '1':
        os.execv(sys.executable, [sys.executable, '-m', 'app.collection.data_runtime',
                 *(['--current-config', args.current_config] if args.current_config else [])])
    deadline.cancel()
    raise SystemExit(result)


if __name__ == '__main__':
    main()
