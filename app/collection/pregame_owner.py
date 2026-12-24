"""Recovery and schedule changes for the ingestion-owned current calculations."""

import asyncio

from app.diagnostics import failure
from app.storage.current_games import utc
from app.storage.store import connect
from .shutdown import Cleanup


class DepthClients:
    """Each transport remains owned until its own exit succeeds."""

    def __init__(self):
        self.clients = {}
        self.cleanup = Cleanup(__name__)

    async def enter(self, venue, client):
        # These owners support exit after partial initialization. A factory
        # can fail after acquiring a pool whose own unwind also fails.
        if venue in self.clients:
            raise RuntimeError('depth_client_already_owned')
        self.clients[venue] = client
        return await client.__aenter__()

    async def aclose(self):
        for venue, client in reversed(self.clients.items()):
            # Native depth already limits each pool. Timing the whole owner
            # out at the same deadline could preempt the next pool's turn.
            options = {'timeout': None} if getattr(client, 'bounds_transport_cleanup', False) is True else {}
            await self.cleanup.attempt('pregame_' + venue + '_close',
                                       lambda client=client: client.__aexit__(None, None, None), **options)
        self.cleanup.finish()


class PregameOwner:
    def __init__(self, service):
        self.service = service
        self.closed = False
        self.task = None
        self.error = None
        self.progress = {}
        self.wake = asyncio.Event()
        self.last_status = 0
        self.cohort_progress = {}
        self.dashboard = None
        self.availability = None
        self.depth_clients = DepthClients()
        self.cleanup = Cleanup(__name__)
        self._closing = asyncio.Lock()
        self.experiment = None
        self.experiment_depth = None
        self.verified_scores = None
        self.fee_account_identity = object()
        from app.storage.ordinary_owner import OrdinaryOwner

        self.research = OrdinaryOwner(service)

    @property
    def last_coverage(self):
        return self.research.last_coverage

    @property
    def coverage_error(self):
        return self.research.coverage_error

    async def start(self):
        from .bulk_checkpoint import owned_thread
        await owned_thread(self.seed)
        await self.research.start()
        from .native_experiment_depth import NativeExperimentDepth
        from .native_trading import NativeTrading
        from .novig_experiment_depth import NovigExperimentDepth

        # The ordinary collector owns its own worker. Both consumers share
        # one set of venue limits, in-flight receipts and Retry-After state.
        self.dashboard = NativeTrading(self)
        novig = await self.depth_clients.enter('novig', NovigExperimentDepth())
        native = await self.depth_clients.enter('native', NativeExperimentDepth(
            allowed=self.dashboard.enabled, cooldown_path=self.service.directory / 'pmus-cooldown.json'))
        await self.dashboard.start(novig, native)
        if self.service.config.get('requests_per_source'):
            from .availability_worker import AvailabilityWorker

            self.availability = AvailabilityWorker(native, service=self.service)
            self.availability.start()
        if self.service.config.get('experiment_capture_enabled', True):
            from app.research.experiment import VERSION
            from .experiment_acquisition import ExperimentAcquisition
            from .experiment_depth import ExperimentDepth

            self.cohort_progress = dict(state='superseded', replacement=VERSION,
                                        historical_records='preserved', new_daily_declarations=False)
            self.experiment = ExperimentAcquisition(self.service)
            self.experiment_depth = ExperimentDepth(self.service)
            await self.experiment.start()
            await self.experiment_depth.start(dashboard=self.dashboard, clients=(novig, native))
        elif self.availability:
            # Verified paper can start after boot. Its shared outcome queue
            # still needs a consumer when early/T-10 collection is disabled.
            from .experiment_acquisition import ExperimentAcquisition

            self.verified_scores = ExperimentAcquisition(self.service, verified_only=True)
            await self.verified_scores.start()
        self.task = asyncio.create_task(
            self.run(), name="predict-current-pregame-recovery"
        )
        self.service.sink.sgo_calculation_wake = self.wake.set

    def seed(self):
        from app.comparison.current_pregame import VERSION
        from app.storage.current_pregame import configured_routes

        with connect() as db, db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(901095)")
            from app.storage.sgo_line_presence import retire_superseded_mains

            retire_superseded_mains(db, [r['event_id'] for r in db.execute(
                "SELECT event_id FROM sgo_event_evidence WHERE kind='frame' AND expires_at>clock_timestamp()")])
            routes = configured_routes(db)
            db.execute(
                """INSERT INTO current_pregame_work(provider,native_event_id)
                SELECT DISTINCT e.provider,e.native_event_id FROM current_event e
                JOIN current_contract c ON c.event_id=e.id JOIN current_offer o ON o.contract_id=c.id
                LEFT JOIN current_pregame_calculation p ON p.contract_id=c.id
                WHERE e.expires_order>extract(epoch FROM clock_timestamp())
                  AND (c.venue||':'||e.provider)=ANY(%s)
                  AND (p.contract_id IS NULL OR p.version<>%s
                    OR c.venue='polymarket_us' AND e.provider='sportsgameodds'
                      AND (c.facts#>>'{market_identity,line}' IS NULL
                        OR mod((c.facts#>>'{market_identity,line}')::numeric*2,1)=0)
                      AND p.reason IS DISTINCT FROM 'provider_venue_fee_applicability_unestablished'
                    OR e.provider='sportsgameodds' AND o.price_units IN ('american_odds','decimal_odds')
                      AND c.facts#>>'{market_identity,family}' IN ('spread','total')
                      AND mod((c.facts#>>'{market_identity,line}')::numeric*2,1)<>0
                      AND p.reason IS DISTINCT FROM 'posted_line_settlement_unestablished')
                ON CONFLICT DO NOTHING""",
                (
                    [venue + ":" + provider for venue, provider in routes.items()],
                    VERSION,
                ),
            )

    def acquisition_due(self):
        # Finish the current game atomically, then leave the durable queue
        # for the post-commit wake. Do not start another calculation while
        # a funded page is preparing to acquire the same Current lock.
        idle = getattr(getattr(self.service, 'sink', None), 'sgo_monitor_admission_idle', None)
        from .background_work import refresh_priority

        return refresh_priority(self.service) or (idle is not None and not idle.is_set())

    def turn(self):
        from app.storage.current_pregame import process, operational
        from app.storage.pregame_cohorts import recover

        if self.acquisition_due():
            return
        with connect() as db:
            from app.storage.current_pregame import account_identity, configured_routes

            with db.transaction():
                db.execute("SELECT pg_advisory_xact_lock(901095)")
                identity = account_identity()
                if identity != self.fee_account_identity:
                    db.execute(
                        """INSERT INTO current_pregame_work(provider,native_event_id)
                        SELECT DISTINCT e.provider,e.native_event_id FROM current_event e
                        JOIN current_contract c ON c.event_id=e.id
                        WHERE c.venue='kalshi' AND e.provider=%s
                          AND e.expires_order>extract(epoch FROM clock_timestamp())
                        ON CONFLICT DO NOTHING""",
                        (configured_routes(db)["kalshi"],),
                    )
                    self.fee_account_identity = identity
                # Effective fee deadlines enqueue only the affected source events.
                from app.storage.current_pregame import enqueue_due

                enqueue_due(db)
            from .background_work import BACKGROUND

            result = process(
                db,
                limit=8,
                can_continue=lambda: not (self.acquisition_due()
                                          or BACKGROUND.critical_acquisition_pressure()),
            )
            if not (self.acquisition_due() or BACKGROUND.critical_acquisition_pressure()):
                recover(db, at=utc(), limit=1)
            from time import monotonic

            if result or monotonic() - self.last_status >= 5:
                state = operational(db)
                state = {
                    k: v.isoformat() if hasattr(v, "isoformat") else v
                    for k, v in state.items()
                }
                self.progress = dict(
                    current_rows=dict(**state, recent=result),
                    research=self.research.progress,
                    cohorts=self.cohort_progress,
                    experiment=self.experiment.progress if self.experiment else {},
                    verified_scores=self.verified_scores.progress if self.verified_scores else {},
                    experiment_depth=self.experiment_depth.progress if self.experiment_depth else {},
                    dashboard_depth=self.dashboard.progress if self.dashboard else {},
                )
                self.last_status = monotonic()

    async def run(self):
        while not self.closed:
            try:
                await asyncio.to_thread(self.turn)
                self.error = None
            except Exception as exc:
                failure(__name__, "current_pregame_recovery", exc)
                self.error = type(exc).__name__
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=0.25)
            except TimeoutError:
                pass
            self.wake.clear()

    async def close(self):
        self.closed = True
        sink = self.service.sink if self.service is not None else None
        if getattr(sink, 'sgo_calculation_wake', None) == self.wake.set:
            sink.sgo_calculation_wake = None
        self.wake.set()
        async with self._closing:
            cleanup = self.cleanup
            for name, owner in (('availability', self.availability), ('depth', self.experiment_depth),
                                ('dashboard', self.dashboard)):
                if owner:
                    await cleanup.attempt('pregame_' + name + '_close', owner.close)
            # Each actual transport has its own bounded wait inside aclose.
            closed = await cleanup.attempt('pregame_clients_close', self.depth_clients.aclose, timeout=None)
            if self.dashboard:
                # A transport may finish after the ordinary loop. Flush now even
                # on failure, and check for late receipts again on a retry.
                async def flush():
                    if await self.dashboard.flush_receipts('polymarket_us') is False:
                        raise OSError('final_receipt_flush_incomplete')
                await cleanup.attempt('pregame_receipts', flush, remember=closed and not cleanup.errors)
            for name, owner in (('experiment', self.experiment), ('scores', self.verified_scores),
                                ('research', self.research)):
                if owner:
                    await cleanup.attempt('pregame_' + name + '_close', owner.close)
            if self.task:
                await cleanup.attempt('pregame_recovery_close', lambda: self.task)
            cleanup.finish()
