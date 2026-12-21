"""Independent public-book lane for prospective Win $25 paper decisions."""
import asyncio
from collections import defaultdict
from datetime import timedelta
from fractions import Fraction
from pathlib import Path

from app.comparison.sgo_native_binding import (
    bind, bind_pregame_line, event_link_id, outcome_link_id, pregame_inventory_bindings,
)
from app.diagnostics import failure
from app.research import experiment
from app.storage import experiment_depth as storage, sgo_native_catalog
from app.storage.store import ROOT, connect, encoded, hashed, stamp

from .bulk_checkpoint import owned_thread
from .experiment_depth_stage import DepthStage, InvalidStagedReceipt, KEY, MAX_PENDING_BUNDLES
from .odds_http import BudgetStop

# Prepare catalog identity early, then leave a bounded budget for the cached
# markets request and selective second-tier reads before the decision itself.
PREPARE_AHEAD = timedelta(seconds=25)
READ_AHEAD = timedelta(seconds=6)
BOOK_AHEAD = timedelta(seconds=4)
ASSEMBLY_RESERVE = timedelta(milliseconds=350)
MANUAL_DELAY = timedelta(seconds=30)
# Allows a common kickoff cluster across leagues while network clients
# independently bound concurrent requests and snapshots per venue.
MAX_GAMES_IN_FLIGHT = 16
SHADOW_CAPACITY_REASONS = frozenset((
    'experiment_depth_shadow_capacity', 'research_retention_capacity',
    'research_sql_runway', 'current_observation_disk_free_floor',
))


def targets(db, at, *, exclude=()):
    from .current_policy import SPORTS

    games, schedules = zip(*exclude, strict=True) if exclude else ((), ())
    return list(db.execute('''SELECT t.game_id,t.schedule_id,t.target_at,t.deadline_at,
            g.source_event_id,g.event,g.early_id,
            EXISTS (SELECT 1 FROM public.ev_experiment_depth d
                WHERE (d.game_id,d.schedule_id,d.target_at,d.kind)=
                      (t.game_id,t.schedule_id,t.target_at,'decision')) AS observed,
            campaigns.all_sports,campaigns.legacy_capture,campaigns.native_capture
        FROM public.ev_experiment_task t JOIN public.ev_experiment_game g ON g.id=t.game_id
        JOIN LATERAL (SELECT bool_or(c.payload->>'depth_policy' IN (%s,%s)) AS all_sports,
                bool_or(c.payload->>'depth_policy'<>%s) AS legacy_capture,
                bool_or(c.payload->>'depth_policy'=%s) AS native_capture
             FROM public.paper_campaign c
             LEFT JOIN public.paper_campaign_retirement retired ON retired.campaign_id=c.id
             WHERE (c.payload->>'depth_policy'=%s AND g.event->>'league'='NCAAB'
                 OR c.payload->>'depth_policy' IN (%s,%s)
                     AND t.target_at>=(c.payload->>'prospective_start_at')::timestamptz)
             AND c.created_at<=%s
             AND (retired.cutoff_at IS NULL OR t.target_at<retired.cutoff_at)
             AND ((g.event->>'starts_at')::timestamptz AT TIME ZONE 'America/New_York')::date
                 BETWEEN (c.payload->>'start_date')::date AND (c.payload->>'end_date')::date
             AND NOT EXISTS (SELECT 1 FROM public.paper_campaign revision WHERE revision.payload->>'supersedes'=c.id)
        ) AS campaigns ON campaigns.all_sports IS NOT NULL
        WHERE t.checkpoint='late' AND t.state='pending' AND g.early_id IS NOT NULL
          AND t.target_at>%s AND t.target_at<=%s AND g.event->>'league'=ANY(%s)
          AND NOT EXISTS (SELECT 1 FROM unnest(%s::text[],%s::text[]) AS x(game_id,schedule_id)
              WHERE (x.game_id,x.schedule_id)=(t.game_id,t.schedule_id))
        ORDER BY t.target_at,t.game_id LIMIT %s''',
        (storage.ALL_SPORTS_POLICY, storage.NATIVE_CAMPAIGN_POLICY, storage.NATIVE_CAMPAIGN_POLICY,
         storage.NATIVE_CAMPAIGN_POLICY,
         storage.POLICY, storage.ALL_SPORTS_POLICY, storage.NATIVE_CAMPAIGN_POLICY, at,
         at, at + PREPARE_AHEAD, SPORTS, list(games), list(schedules), MAX_GAMES_IN_FLIGHT)))


def supports(record, *, moneyline=False):
    market = record['market_identity']
    return (record['quote']['venue'] == 'novig' and market['period'] == 'full_game'
            and (market['family'] in ('spread', 'total') or moneyline and market['family'] == 'moneyline')
            and record['quote']['state'] == 'available')


def _binding(record, witness, *, at, inventory=None):
    result = (bind(record, witness, at=at) if inventory is None
              else bind_pregame_line(record, witness, inventory, at=at))
    if not result['available'] or result.get('phase') != 'scheduled' or not result.get('phase_verified'):
        return dict(venue='novig', reason=result.get('reason') or 'unmatched_pregame_phase',
                    levels=[], complete=False)
    return dict(result, family=record['market_identity']['family'],
                league=record['event']['competition'],
                starts_at=record['event']['scheduled_start'])


def bindings(db, task, at):
    view = experiment._checkpoint_view(db, dict(id=task['game_id'], early_id=task['early_id']), 'early')
    snapshot = view.get('snapshot') or {}
    if (not snapshot.get('event')
            or stamp(snapshot['event']['scheduled_start']) != stamp(task['event']['starts_at'])):
        snapshot = {}
    source_id = task['source_event_id']
    witness = sgo_native_catalog.read(db, [source_id]).get(source_id)
    if witness and stamp(witness['observed_at']) > at:
        witness = None
    result, unresolved = plan_from_snapshot(snapshot, witness, at)
    event = _inventory_event(db, task, snapshot, witness, at)
    prices = _current_prices(db, source_id, event, at) if event else {}
    return result, witness, unresolved, event, prices, snapshot.get('offers', ())


def _inventory_event(db, task, snapshot, witness, at):
    if not witness:
        return None
    from app.storage.sportsgameodds_reference import read_event_frame

    source_id, declared = task['source_event_id'], task['event']
    expected = witness['event']['eventId']
    frame = (read_event_frame(db, source_id) or {}).get('facts')
    if frame and stamp(frame['received_at']) <= at and stamp(frame['starts_at']) == stamp(declared['starts_at']):
        context = frame['event_context']
        link = event_link_id((context.get('bookmaker_event_links') or {}).get('novig'))
        if not link or link != expected or context.get('phase') != 'pregame':
            return None
        from app.collection.experiment_acquisition import event_metadata

        normalized = event_metadata(dict(event_id=source_id, starts_at=frame['starts_at'],
            received_at=frame['received_at'], aliases=[], **context), frame['receipt_sha256'])
        if not all(normalized[k] == declared[k] for k in ('league', 'home', 'away')):
            return None
    elif ((snapshot.get('event') or {}).get('shared_provider_ids') or {}).get('novig_event') != expected:
        return None
    return dict(id=source_id, competition=declared['league'], home=declared['home'], away=declared['away'],
                scheduled_start=declared['starts_at'], shared_provider_ids={'novig_event': expected})


def _current_prices(db, source_id, event, at):
    rows = db.execute('''SELECT facts FROM public.current_sgo_reference
        WHERE event_id=%s AND bookmaker_id='novig'
        ORDER BY received_order DESC LIMIT 256''', (source_id,)).fetchall()
    prices = {}
    for row in rows:
        value = row['facts']
        if (value.get('line') is None or not value.get('available')
                or stamp(value['received_at']) > at or stamp(value['starts_at']) != stamp(event['scheduled_start'])):
            continue
        odds = Fraction(value['price_american'])
        price = 100 / (odds + 100) if odds > 0 else -odds / (100 - odds)
        prices.setdefault((value['market'], value['side'], Fraction(value['line'])), price)
    return prices


def plan_from_snapshot(snapshot, witness, at, *, moneyline=False):
    result, unresolved = {}, []
    for offer in snapshot.get('offers', ()):
        record = offer['record']
        if not supports(record, moneyline=moneyline):
            continue
        original = record['quote']['original']
        odds = Fraction(original['value'])
        price = 100 / (odds + 100) if odds > 0 else -odds / (100 - odds)
        key = storage.offer_key(record)
        result[key] = (_binding(record, witness, at=at), price)
        if result[key][0].get('reason') in ('sgo_native_outcome_link_unavailable',
                                            'sgo_native_outcome_absent_from_catalog'):
            unresolved.append((key, record, price))
    return result, unresolved


def _reconcile(plan, witness, unresolved, catalog, at, *, event=None, prices=None):
    # Without a direct outcome link, complete inventory is needed to prove
    # that the event, side and signed line identify a single contract.
    for key, record, price in unresolved:
        if catalog.reason:
            plan[key] = (dict(plan[key][0], reason=catalog.reason,
                              receipts=list(catalog.receipts)), price)
            continue
        plan[key] = (_binding(record, witness, at=at, inventory=catalog.markets), price)
    if event and not catalog.reason:
        entries = defaultdict(list)
        for record, binding in pregame_inventory_bindings(event, witness, catalog.markets, at=at):
            key = storage.offer_key(record)
            scope = (record['market_identity']['family'], binding['selected_side'], Fraction(binding['signed_line']))
            price = (prices or {}).get(scope, plan.get(key, (None, None))[1])
            entries[key].append((dict(binding, family=scope[0], league=event['competition'],
                                      starts_at=event['scheduled_start']), price))
        for key, matches in entries.items():
            if len(matches) > 1:
                existing, _ = plan.get(key, ({}, None))
                # A positively verified direct outcome link resolves a
                # duplicate game/side/line only for the same later quote.
                if outcome_link_id(existing.get('original_link')) and existing.get('available'):
                    existing['explicit_link_required'] = True
                else:
                    plan[key] = (dict(venue='novig', reason='unmatched_ambiguous_native_contract',
                                      complete=False, levels=[]), None)
            elif not plan.get(key, ({}, None))[0].get('available'):
                plan[key] = matches[0]
    return plan


def _reuse(before, after):
    """A repeated sequence is not evidence of either cache reuse or freshness."""
    original = {(r.get('path'), r.get('date'), r.get('sha256'))
                for r in before.get('receipts', ()) if r.get('date') and r.get('sha256')}
    return any((r.get('path'), r.get('date'), r.get('sha256')) in original
               for r in after.get('receipts', ()))


def _stage_deadline(entry):
    try:
        expected = stamp(entry['target_at']) + timedelta(seconds=experiment.LATE_TOLERANCE_SECONDS)
        return expected if stamp(entry['deadline_at']) == expected else None
    except (ValueError, OverflowError):
        return None


class ExperimentDepth:
    def __init__(self, service, *, connector=connect, client_factory=None, now=experiment.utc, stage_path=None):
        from .dashboard_kalshi import Catalog

        self.service = service
        self.connector = connector
        self.client_factory = client_factory
        self.now = now
        self.task = None
        self.running = {}
        directory = getattr(service, 'directory', ROOT / '.local/predict-current')
        self.stage = DepthStage(Path(stage_path or directory / 'experiment-depth-stage.sqlite3'))
        self.shadow_stage = DepthStage(self.stage.path.with_name(self.stage.path.stem + '-shadow.sqlite3'))
        self.shadow_jobs = set()
        self.shadow_publisher = None
        self.prepared_shadows = {}
        self.stage_ready = False
        self.kalshi_catalog = Catalog()
        self.dashboard = None
        self.progress = dict(state='starting', version=storage.VERSION)

    def enabled(self):
        service = self.service
        worker = service.workers.get('sportsgameodds')
        return (service.dispatch and not service.globally_stopped and worker is not None
                and 'sportsgameodds' not in service.paused_sources
                and not any(worker.controls().values()))

    def venue_enabled(self, venue):
        from .current_policy import source_paused

        return self.enabled() and not source_paused(venue, self.service.paused_sources)

    def _near_checkpoint(self):
        from .experiment_acquisition import late_protection_active

        worker = self.service.workers.get('sportsgameodds')
        return worker is not None and late_protection_active(worker)

    def _targets(self, at, exclude):
        with self.connector() as db:
            return [dict(task, native_capture=False) for task in targets(db, at, exclude=exclude)
                    if task['legacy_capture'] and not task['observed']]

    def _bindings(self, task, at):
        from .native_experiment_depth import VENUES, native_bindings
        from app.fees.product_schedules import read_all

        with self.connector() as db:
            plan, witness, unresolved, event, prices, source_offers = bindings(db, task, at)
            native = native_bindings(db, task, at, source_offers,
                                     venues=[venue for venue in VENUES if self.venue_enabled(venue)])
            products = read_all(db) if task.get('all_sports') else {}
        return plan, witness, unresolved, event, prices, native, source_offers, products

    def _shadow_bindings(self, task, at):
        from app.fees.product_schedules import read_all

        source_id = task['source_event_id']
        with self.connector() as db:
            witness = sgo_native_catalog.read(db, [source_id]).get(source_id)
            if witness and stamp(witness['observed_at']) > at:
                witness = None
            return witness, read_all(db)

    def _still_targeted(self, task):
        identity = (task['game_id'], task['schedule_id'], task['target_at'])
        at = self.now()
        with self.connector() as db:
            return any((row['game_id'], row['schedule_id'], row['target_at']) == identity and not row['observed']
                       for row in targets(db, at))

    async def _prospective_native(self, client, task, offers, cutoff, products, *, discovery_gaps=None):
        """Bind the frozen strategy's quote to an independently listed instrument."""
        from .dashboard_pmus import read as pmus

        league = task['event']['league']
        start = stamp(task['event']['starts_at'])
        window = (start, start) if discovery_gaps is not None else None
        records = {task['source_event_id']: [(storage.offer_key(r), None, r) for r in
            (offer.get('record', offer) for offer in offers)
            if r['market_identity']['family'] in ('spread', 'total')
            and r['market_identity']['period'] == 'full_game']}
        reads = []
        if self.venue_enabled('kalshi'):
            catalog = self.dashboard.catalog if self.dashboard is not None else self.kalshi_catalog
            options = {} if discovery_gaps is None else dict(
                valid_through=task['target_at'], discovery_gaps=discovery_gaps,
                participants=(task['event']['home'], task['event']['away']))
            reads.append(('kalshi', catalog.read(client, league, records, cutoff=cutoff,
                products=products, discover_window=window, **options)))
        if self.venue_enabled('polymarket_us'):
            options = {} if discovery_gaps is None else dict(discovery_gaps=discovery_gaps,
                participants=(task['event']['home'], task['event']['away']))
            reads.append(('polymarket_us', pmus(client, league, records, at=self.now(),
                cutoff=cutoff, products=products, discover_window=window, **options)))
        result = {}
        groups = await asyncio.gather(*(read for _, read in reads), return_exceptions=True)
        for (venue, _), group in zip(reads, groups, strict=True):
            if isinstance(group, Exception):
                failure(__name__, 'experiment_native_discovery', group)
                if discovery_gaps is not None:
                    discovery_gaps[venue] = 'official_catalog_unavailable'
            else:
                result.update(group)
        for key, _, record in records[task['source_event_id']]:
            binding = result.get(key)
            if not binding or record['quote']['venue'] != 'polymarket_us':
                continue
            if record['quote']['source']['provider'] == 'polymarket_us':
                continue
            link = (record.get('comparison_source_metadata') or {}).get('bookmaker_market_link') or {}
            if (link.get('host') not in ('polymarket.us', 'www.polymarket.us', 'gateway.polymarket.us')
                    or binding.get('route') not in link.get('path', '').split('/')):
                result.pop(key)
        return result

    async def _market_reads(self, client, plan, cutoff, *, slate=None):
        from .novig_experiment_depth import book_depth, catalog_depth
        from app.comparison.experiment_depth_execution import needs_book

        observations, events = {}, defaultdict(list)
        network_cutoff = cutoff - ASSEMBLY_RESERVE
        for key, (binding, quote_price) in plan.items():
            if binding.get('reason'):
                observations[key] = binding
            else:
                events[binding['event_id']].append((key, binding, quote_price))

        async def read_event(event_id, entries):
            if not self.venue_enabled('novig') or self.now() >= network_cutoff:
                return
            catalog = (await client.read_checkpoint_slate(*slate, network_cutoff) if slate is not None
                       else await client.read_event(event_id, network_cutoff))
            deeper = defaultdict(list)
            for key, binding, quote_price in entries:
                observation = catalog_depth(binding, catalog, cutoff)
                observation['identity_receipts'] = (binding['identity_receipts'] if 'identity_receipts' in binding
                    else [binding['event_receipt'], binding['market_receipt']])
                observation['binding_revision'] = binding['revision']
                observation['binding_method'] = binding.get('binding_method', 'aggregate_outcome_link')
                if binding.get('explicit_link_required'):
                    observation['explicit_link_required'] = True
                observations[key] = observation
                hint = quote_price if quote_price is not None else next(
                    (level['price'] for level in observation['levels']), None)
                if hint is not None and needs_book(observation, quote_price=hint):
                    deeper[binding['market_id']].append((key, binding))

            async def read_market(market_id, sides):
                if not self.venue_enabled('novig') or self.now() >= network_cutoff:
                    return
                book = await client.read_book(market_id, network_cutoff)
                for key, binding in sides:
                    existing = observations[key]
                    observation = book_depth(binding, book, cutoff, catalog=existing)
                    observations[key] = observation

            if deeper:
                await asyncio.sleep(max(0, (cutoff - BOOK_AHEAD - self.now()).total_seconds()))
            await asyncio.gather(*(read_market(market_id, sides) for market_id, sides in deeper.items()))

        await asyncio.gather(*(read_event(event_id, entries) for event_id, entries in events.items()))
        return observations

    async def _capture(self, client, task):
        slate = (task['event']['league'], task['event']['starts_at']) if task.get('all_sports') else None
        legacy = task.get('legacy_capture', True)
        if legacy:
            bindings = await asyncio.to_thread(self._bindings, task, self.now())
            _, witness, _, _, _, _, _, products = bindings
        else:
            if not self.enabled():
                return
            witness, products = await asyncio.to_thread(self._shadow_bindings, task, self.now())
        capture_shadow = slate and self.dashboard and len(self.shadow_jobs) < MAX_GAMES_IN_FLIGHT
        if not legacy and not capture_shadow:
            return
        origin = asyncio.get_running_loop().create_future()
        try:
            if capture_shadow:
                shadow = asyncio.create_task(self._capture_shadow(client, task, slate, witness, products, origin),
                                             name='predict-experiment-shadow-capture')
                self.shadow_jobs.add(shadow)
                shadow.add_done_callback(self._shadow_finished)
            if legacy:
                await self._capture_original(client, task, slate, bindings, origin)
            elif await asyncio.to_thread(self._still_targeted, task) and self.enabled():
                known = self.now()
                if known < task['target_at']:
                    # The shadow's append-only foreign key needs a decision row even
                    # when the campaign has no legacy quoted-depth inputs.
                    origin_id = await owned_thread(self._stage, task, known_at=known, observations={},
                                                  reason='official_campaign_shadow_only')
                    origin.set_result(origin_id)
        finally:
            if not origin.done():
                origin.set_result(None)

    async def _capture_original(self, client, task, slate, bindings, origin):
        cutoff = task['target_at']
        novig, native_client = client
        plan, witness, unresolved, event, prices, native, offers, products = bindings
        preparation_cutoff = cutoff-READ_AHEAD
        preparation, source_gaps = (), {}

        async def prepare_novig():
            if (not self.venue_enabled('novig') or self.now() >= preparation_cutoff
                    or not (witness and (event or unresolved))):
                return None
            if slate:
                return await novig.read_checkpoint_slate(*slate, preparation_cutoff)
            return await novig.read_event(witness['event']['eventId'], preparation_cutoff)

        if slate:
            inventory, extra = await asyncio.gather(
                prepare_novig(), self._prospective_native(native_client, task, offers, preparation_cutoff, products),
            )
            native.update(extra)
        else:
            inventory = await prepare_novig()
        if inventory is not None:
            preparation = inventory.receipts
            if inventory.reason:
                source_gaps['novig'] = inventory.reason
            if witness:
                plan = await asyncio.to_thread(_reconcile, plan, witness, unresolved, inventory, self.now(),
                                               event=event, prices=prices)
        elif not self.venue_enabled('novig'):
            source_gaps['novig'] = 'source_paused'
        elif not plan:
            source_gaps['novig'] = 'unmatched_pregame_event'
        await asyncio.sleep(max(0, (cutoff - READ_AHEAD - self.now()).total_seconds()))
        if (not self.enabled() or self.now() >= cutoff
                or task.get('all_sports') and not await asyncio.to_thread(self._still_targeted, task)):
            return
        observation_options = dict(slate=slate) if slate else {}
        decision, failures = await self._observe(novig, native_client, plan, native, cutoff, **observation_options)
        known = self.now()
        if known > cutoff:
            await owned_thread(self.stage.reject, task, 'decision', cutoff, known, 'experiment_depth_cutoff')
            return
        origin_id = await owned_thread(self._stage, task, known_at=known, observations=decision,
            reason=None if plan or native else 'unmatched_no_pregame_offer_witness',
            source_gaps=dict(source_gaps, **failures), preparation=preparation)
        origin.set_result(origin_id)
        # Stable prospective sampling keeps a follow-up independent of the
        # market result, and keeps its later evidence out of the decision.
        if not decision or int(hashed(task['game_id'])[:8], 16) % 5:
            return
        later = cutoff + MANUAL_DELAY
        await asyncio.sleep(max(0, (later - READ_AHEAD - self.now()).total_seconds()))
        if not self.enabled() or self.now() >= later:
            return
        followup, failures = await self._observe(novig, native_client, plan, native, later, **observation_options)
        known = self.now()
        if known > later:
            await owned_thread(self.stage.reject, task, 'followup', later, known, 'experiment_depth_cutoff')
        elif cutoff < known:
            for offer, observation in followup.items():
                if _reuse(decision.get(offer, {}), observation):
                    observation.update(reason='followup_cache_reuse', complete=False)
            await owned_thread(self._stage, task, kind='followup', origin_id=origin_id,
                known_at=known, observations=followup, cutoff_at=later, source_gaps=failures)

    def _shadow_finished(self, job):
        self.shadow_jobs.discard(job)
        if not job.cancelled() and (error := job.exception()):
            failure(__name__, 'experiment_shadow_collect', error)
            self.progress['shadow_reason'] = type(error).__name__

    async def _capture_shadow(self, client, task, slate, witness, products, origin):
        cutoff = task['target_at']
        evidence, reason = None, None
        try:
            async with asyncio.timeout(max(0, (cutoff-self.now()).total_seconds())):
                evidence = await self._observe_shadow(client, task, slate, witness, products)
        except TimeoutError:
            reason = 'experiment_depth_shadow_cutoff'
        except asyncio.CancelledError:
            if origin.done() and (original := origin.result()):
                await owned_thread(self._stage_shadow, task, original, self.now(), None,
                                   'experiment_depth_shadow_interrupted')
            raise
        except Exception as exc:
            failure(__name__, 'experiment_official_freeze', exc)
            reason = 'experiment_depth_shadow_evidence_invalid'
        known = self.now()
        if not reason and known > cutoff:
            reason = 'experiment_depth_shadow_cutoff'
        if (original := await asyncio.shield(origin)) is not None:
            await owned_thread(self._stage_shadow, task, original, known, evidence, reason)

    async def _observe_shadow(self, client, task, slate, witness, products):
        from . import official_experiment_depth as official

        cutoff = task['target_at']
        prep = cutoff-READ_AHEAD
        novig, native = client
        discovery_gaps = {}

        async def catalog_novig():
            if self.venue_enabled('novig') and self.now() < prep:
                return await novig.read_checkpoint_slate(*slate, prep)
            return None

        inventory, discovered, scope, (prophetx, reason), metadata = await asyncio.gather(
            catalog_novig(), self._prospective_native(native, task, (), prep, products,
                                                      discovery_gaps=discovery_gaps),
            self._prepare_official(task, prep, witness), self._discover_prophetx(task, prep),
            self._novig_metadata(novig, slate, prep))
        rows, anchors, quotes, gaps = scope
        gaps.update(discovery_gaps)
        discovered.update(prophetx)
        if reason:
            gaps['prophetx'] = reason

        def plan():
            from .native_trading_novig import bindings as novig_catalog_bindings

            if inventory and not inventory.reason:
                for meta, receipt in metadata.values():
                    try:
                        discovered.update(novig_catalog_bindings(meta, inventory.markets, receipt, at=self.now()))
                    except (ArithmeticError, KeyError, TypeError, ValueError):
                        continue
            candidates = official.match(rows, discovered, anchors, quotes, task, self.now())
            return candidates, official.prepare(candidates, cutoff=cutoff, enabled=self.venue_enabled,
                                                native_capture=task.get('native_capture', False))

        candidates, (novig_plan, exchanges, events) = await asyncio.to_thread(plan)
        await asyncio.sleep(max(0, (cutoff-READ_AHEAD-self.now()).total_seconds()))
        if not self.enabled():
            raise ValueError('experiment_depth_shadow_paused')
        (books, failures), prophetx_books = await asyncio.gather(
            self._observe(novig, native, novig_plan, exchanges, cutoff, slate=slate,
                          official_candidates=candidates if task.get('native_capture') else None),
            self._observe_prophetx(events, cutoff-BOOK_AHEAD, gaps) if events else asyncio.sleep(0, result={}))
        books.update(prophetx_books)
        gaps.update(failures)
        return await asyncio.to_thread(official.freeze, candidates, books, quotes, cutoff=cutoff, gaps=gaps,
                                       enabled=self.venue_enabled)

    def _official_plan(self, task, novig_event):
        from . import official_experiment_depth as official

        with self.connector() as db, db.transaction():
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            rows, anchors, quotes = official.plan(db, task, self.now(), novig_event=novig_event)
        return rows, anchors, quotes, dict(self.dashboard.progress.get('access_gaps') or {})

    async def _prepare_official(self, task, cutoff, witness):
        if self.dashboard is None:
            return None
        try:
            async with asyncio.timeout(max(0, (cutoff-self.now()).total_seconds())):
                return await asyncio.to_thread(self._official_plan, task, witness['event']['eventId'] if witness else None)
        except TimeoutError:
            return (), (), (), {'scope': 'official_catalog_read_deferred'}
        except Exception as exc:
            failure(__name__, 'experiment_official_catalog', exc)
            return (), (), (), {'scope': 'official_catalog_unavailable'}

    async def _novig_metadata(self, client, slate, cutoff):
        if self.dashboard is None or not self.venue_enabled('novig'):
            return {}
        league, start = slate
        start = stamp(start)
        try:
            async with asyncio.timeout(max(0, (cutoff-self.now()).total_seconds())):
                rows, _ = await client.read_slate_metadata(league, after=start,
                    before=start+timedelta(milliseconds=1), cutoff=cutoff)
                return rows
        except TimeoutError:
            return {}
        except Exception as exc:
            failure(__name__, 'experiment_novig_catalog', exc)
            return {}

    async def _discover_prophetx(self, task, cutoff):
        if self.dashboard is None or not self.venue_enabled('prophetx'):
            return {}, None
        client = self.dashboard.prophetx
        if client is None:
            return {}, self.dashboard.progress.get('access_gaps', {}).get('prophetx',
                'prophetx_production_affiliate_key_and_tournament_ids_required')
        event = task['event']
        start = stamp(event['starts_at'])
        try:
            async with asyncio.timeout(max(0, (cutoff-self.now()).total_seconds())):
                return await client.discover(event['league'], start, start+timedelta(microseconds=1), cutoff)
        except TimeoutError:
            return {}, 'cutoff_passed'
        except Exception as exc:
            failure(__name__, 'experiment_prophetx_catalog', exc)
            return {}, 'prophetx_unavailable'

    async def _observe_prophetx(self, events, cutoff, gaps):
        from .official_experiment_depth import PREFIX

        client = self.dashboard.prophetx
        if client is None:
            gaps.setdefault('prophetx', 'prophetx_production_affiliate_key_and_tournament_ids_required')
            return {}
        try:
            async with asyncio.timeout(max(0, (cutoff-self.now()).total_seconds())):
                books, reason = await client.refresh(events, cutoff)
        except TimeoutError:
            reason, books = 'cutoff_passed', {}
        except Exception as exc:
            failure(__name__, 'experiment_prophetx_book', exc)
            reason, books = 'prophetx_unavailable', {}
        if reason:
            gaps['prophetx'] = reason
        return {PREFIX+key: book for key, book in books.items()}

    async def _official_polymarket_books(self, client, exchanges, candidates, cutoff):
        from app.comparison.native_observation import adopt

        from .native_experiment_depth import PMUS_CHECKPOINT_MARKET_LIMIT
        from . import official_experiment_depth as official

        synchronized = {}
        if exchanges:
            try:
                async with asyncio.timeout(0.5):
                    synchronized = await asyncio.to_thread(self.dashboard.synchronized, exchanges, cutoff)
            except TimeoutError:
                pass  # The optional local lookup must leave time for the original REST cutoff.
            except Exception as exc:
                failure(__name__, 'experiment_synchronized_books', exc)
            if (stream := self.dashboard.stream) is not None:
                for key, image in stream.checkpoint_books(exchanges, cutoff).items():
                    synchronized[key] = adopt(synchronized.get(key), image)
        reused, pending = official.reuse_polymarket(exchanges, candidates, synchronized,
                                                    at=self.now(), cutoff=cutoff)
        books = await client.read_native(pending, cutoff - ASSEMBLY_RESERVE, batch=True,
            market_limits={'polymarket_us': PMUS_CHECKPOINT_MARKET_LIMIT}, pace_polymarket=True)
        return dict(reused, **books)

    async def _official_exchange_books(self, client, exchanges, candidates, cutoff):
        kalshi = {key: binding for key, binding in exchanges.items() if binding['venue'] == 'kalshi'}
        polymarket = {key: binding for key, binding in exchanges.items() if binding['venue'] == 'polymarket_us'}
        groups = await asyncio.gather(
            client.read_native(kalshi, cutoff - ASSEMBLY_RESERVE, batch=True),
            self._official_polymarket_books(client, polymarket, candidates, cutoff),
            return_exceptions=True)
        result = {}
        for bindings, books in zip((kalshi, polymarket), groups, strict=True):
            if isinstance(books, Exception):
                failure(__name__, 'experiment_exchange_books', books)
                result.update({key: dict(binding, reason='native_book_unavailable') for key, binding in bindings.items()})
            else:
                result.update(books)
        return result

    async def _observe(self, novig, native_client, plan, native, cutoff, *, slate=None,
                       official_candidates=None):
        from .native_experiment_depth import VENUES

        native_options = dict(batch=True) if any(binding.get('contract') for binding in native.values()) else {}
        novig_options = dict(slate=slate) if slate else {}
        exchange_books = (
            native_client.read_native(native, cutoff - ASSEMBLY_RESERVE, **native_options)
            if official_candidates is None else
            self._official_exchange_books(native_client, native, official_candidates, cutoff)
        )
        book_sides = await asyncio.gather(
            self._market_reads(novig, plan, cutoff, **novig_options),
            exchange_books,
            return_exceptions=True,
        )
        observations, gaps = {}, {}
        for venues, result in zip((('novig',), VENUES), book_sides, strict=True):
            if isinstance(result, Exception):
                failure(__name__, 'experiment_depth_read', result)
                gaps.update(dict.fromkeys(venues, 'unavailable'))
            else:
                observations.update(result)
        return observations, gaps

    def _stage(self, task, **evidence):
        try:
            payload = storage.normalize(task, **evidence)
        except ValueError as exc:
            kind = evidence.get('kind', 'decision')
            cutoff = evidence.get('cutoff_at', task['target_at'])
            self.stage.reject(task, kind, cutoff, self.now(), str(exc))
            raise
        return self.stage.put(payload, task['deadline_at'], self.now())

    def _stage_shadow(self, task, origin, known, evidence, reason):
        self.shadow_stage.initialize()
        packed = task.get('native_capture', False)
        try:
            payload = storage.normalize_shadow(task, origin_id=origin, known_at=known, evidence=evidence,
                                               reason=reason, packed=packed)
            if len(encoded(payload)) > storage.MAX_BYTES:
                reason = 'experiment_depth_shadow_capacity'
        except (ArithmeticError, KeyError, RecursionError, TypeError, ValueError) as exc:
            failure(__name__, 'experiment_official_shadow_stage', exc)
            reason = 'experiment_depth_shadow_evidence_invalid'
        if reason:
            payload = storage.normalize_shadow(task, origin_id=origin, known_at=known, reason=reason, packed=packed)
        return self.shadow_stage.put(payload, task['deadline_at'], self.now())

    def _persist(self, payload):
        with self.connector() as db:
            return storage.publish(db, payload, protect_checkpoint=True)

    def _publish_staged(self, entry):
        saved_id = None
        try:
            payload = self.stage.load(entry)
            saved = self._persist(payload)
        except InvalidStagedReceipt as exc:
            reason = str(exc)
        except ValueError as exc:
            if str(exc) != 'experiment_depth_followup_origin':
                raise
            reason = str(exc)
        else:
            if saved is None:
                reason = 'schedule_no_longer_current'
            else:
                saved_id = saved['id']
                reason = 'published' if saved_id == entry['receipt_id'] else 'existing_receipt'
        self.stage.finish(entry, reason, saved_id)
        return reason, saved_id

    def _publish_shadow_staged(self, entry, prepared=None):
        saved = None
        try:
            if prepared is None:
                prepared = self._prepare_shadow_staged(entry)
        except InvalidStagedReceipt as exc:
            reason = str(exc)
        else:
            with self.connector() as db:
                try:
                    saved = storage.publish_prepared_shadow(db, prepared, protect_checkpoint=True)
                except (ValueError, BudgetStop) as exc:
                    reason = str(exc)
                    if reason not in SHADOW_CAPACITY_REASONS:
                        raise
                    disposition = self._shadow_disposition(prepared.payload, reason)
                    saved = storage.publish_prepared_shadow(db, disposition, protect_checkpoint=True)
            if saved is None:
                reason = 'experiment_depth_shadow_original_unavailable'
            else:
                same_observation = entry['receipt_id'] in (saved['id'], saved.get('source_bundle_sha256'))
                reason = saved['reason'] or ('published' if same_observation else 'existing_receipt')
        saved_id = saved['id'] if saved is not None else None
        self.shadow_stage.finish(entry, reason, saved_id)
        return reason, saved_id

    def _prepare_shadow_staged(self, entry):
        payload = self.shadow_stage.load(entry)
        try:
            return storage.prepare_shadow(payload)
        except ValueError as exc:
            if str(exc) != 'experiment_depth_shadow_capacity':
                raise
            return self._shadow_disposition(payload, str(exc))

    def _shadow_disposition(self, payload, reason):
        disposition = storage.normalize_shadow(payload, origin_id=payload['origin_id'], known_at=self.now(),
            reason=reason, packed=payload.get('storage_policy') == storage.NATIVE_CAMPAIGN_POLICY)
        return storage.prepare_shadow(disposition)

    def _publish_first_staged(self, entry, original_entry, prepared, deadline):
        original = self.stage.load(original_entry) if original_entry is not None else None
        with self.connector() as db:
            try:
                saved = storage.publish_first(db, original, prepared, deadline)
            except (ValueError, BudgetStop) as exc:
                if str(exc) not in SHADOW_CAPACITY_REASONS:
                    raise
                disposition = self._shadow_disposition(prepared.payload, str(exc))
                saved = storage.publish_first(db, original, disposition, deadline)
        origin = prepared.payload['origin_id']
        if original_entry is not None:
            self.stage.finish(original_entry, 'published', origin)
        reason = saved['reason'] or ('published' if saved['id'] == prepared.identity else 'existing_receipt')
        self.shadow_stage.finish(entry, reason, saved['id'])
        return reason, saved['id']

    async def _publish_official_staged(self, entry, original, prepared, deadline):
        if prepared.payload.get('storage_policy') == storage.NATIVE_CAMPAIGN_POLICY:
            try:
                return await owned_thread(self._publish_first_staged, entry, original, prepared, deadline)
            except BlockingIOError as exc:
                if str(exc) not in ('experiment_depth_shadow_checkpoint_unverified',
                                    'experiment_depth_shadow_original_pending'):
                    raise
            except ValueError as exc:
                if str(exc) != 'experiment_depth_shadow_origin_mismatch':
                    raise
        # Keep replay evidence even when migration-era staging or an invalid
        # source witness cannot support a live decision for this game.
        if self.now() < deadline or self._near_checkpoint():
            return None
        if original is not None:
            reason, identity = await owned_thread(self._publish_staged, original)
            if identity is None:
                await owned_thread(self.shadow_stage.finish, entry, reason)
                return reason, None
        return await owned_thread(self._publish_shadow_staged, entry, prepared)

    async def _drain_shadow(self, entries, originals, at):
        async def prepare(entry, deadline):
            identity = entry['receipt_id']
            try:
                prepared = self.prepared_shadows.get(identity)
                if prepared is None:
                    prepared = await owned_thread(self._prepare_shadow_staged, entry)
                    self.prepared_shadows[identity] = prepared
                    if len(self.prepared_shadows) > MAX_GAMES_IN_FLIGHT:
                        del self.prepared_shadows[next(iter(self.prepared_shadows))]
            except InvalidStagedReceipt as exc:
                await owned_thread(self.shadow_stage.finish, entry, str(exc))
                return None
            except Exception as exc:
                failure(__name__, 'experiment_shadow_prepare', exc)
                self.progress['shadow_reason'] = type(exc).__name__
                return None
            return entry, deadline, prepared

        current_ids = {entry['receipt_id'] for entry in entries}
        self.prepared_shadows = {key: prepared for key, prepared in self.prepared_shadows.items() if key in current_ids}
        jobs = []
        for entry in entries:
            deadline = _stage_deadline(entry)
            if deadline is None:
                await owned_thread(self.shadow_stage.finish, entry, 'experiment_depth_stage_deadline')
            elif stamp(entry['target_at']) <= at:
                jobs.append(asyncio.create_task(prepare(entry, deadline)))
        try:
            for job in asyncio.as_completed(jobs):
                work = await job
                if not self.enabled():
                    return
                if work is None:
                    continue
                entry, deadline, prepared = work
                original = originals.get(tuple(entry[key] for key in KEY[:3]))
                try:
                    if original is not None and _stage_deadline(original) != deadline:
                        raise InvalidStagedReceipt('experiment_depth_stage_deadline')
                    saved = await self._publish_official_staged(entry, original, prepared, deadline)
                except BlockingIOError as exc:
                    self.progress['shadow_reason'] = str(exc)
                except InvalidStagedReceipt as exc:
                    await owned_thread(self.stage.finish, original, str(exc))
                    await owned_thread(self.shadow_stage.finish, entry, str(exc))
                    self.prepared_shadows.pop(entry['receipt_id'], None)
                except Exception as exc:
                    failure(__name__, 'experiment_shadow_persist', exc)
                    self.progress['shadow_reason'] = type(exc).__name__
                else:
                    if saved is not None:
                        reason, saved_id = saved
                        self.prepared_shadows.pop(entry['receipt_id'], None)
                        self.progress.update(shadow_disposition=reason, shadow_saved_id=saved_id, shadow_reason=None)
        finally:
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)

    async def _drain_staged(self, staged, at, paired=()):
        from app.research.records import _retention_failure

        decisions = {tuple(entry[key] for key in KEY[:3]) for entry in staged if entry['kind'] == 'decision'}
        ready = []
        for entry in staged:
            if tuple(entry[key] for key in KEY[:3]) in paired:
                continue
            if entry['kind'] == 'followup' and tuple(entry[key] for key in KEY[:3]) in decisions:
                continue
            deadline = _stage_deadline(entry)
            if deadline is None or deadline <= at:
                ready.append((entry, deadline is not None))
        if not ready:
            return

        primary = ready[0]
        # Keep oldest-first service ordinarily. After a sized refusal, try
        # only the smallest independent candidate, which needs the least room.
        smaller = min((item for item in ready[1:] if item[0]['payload_bytes'] < primary[0]['payload_bytes']),
                      key=lambda item: item[0]['payload_bytes'], default=None)
        attempts = [primary] if smaller is None else [primary, smaller]
        for entry, valid_deadline in attempts:
            if not self.enabled() or self._near_checkpoint():
                return
            try:
                if valid_deadline:
                    reason, saved_id = await owned_thread(self._publish_staged, entry)
                else:
                    reason, saved_id = 'experiment_depth_stage_deadline', None
                    await owned_thread(self.stage.finish, entry, reason)
            except BlockingIOError as exc:
                self.progress = dict(self.progress, state='deferred', reason=str(exc))
            except Exception as exc:
                reason = str(exc)
                deferred = _retention_failure(exc)
                if not deferred:
                    failure(__name__, 'experiment_depth_persist', exc)
                self.progress = dict(self.progress, state='deferred' if deferred else 'degraded',
                                     reason=reason if deferred and not isinstance(exc, OSError) else type(exc).__name__)
                if isinstance(exc, (ValueError, BudgetStop)) and reason in (
                        'research_retention_capacity', 'research_sql_runway', 'current_observation_disk_free_floor'):
                    continue
            else:
                self.progress = dict(self.progress, state='ready', reason=None,
                                     last_disposition=reason, last_saved_id=saved_id)
                staged.remove(entry)
            return  # At most one disposition per turn, or stop on shared contention.

    async def tick(self, client):
        for key in list(self.running):
            job = self.running[key]
            if not job.done():
                continue
            del self.running[key]
            if not job.cancelled() and (error := job.exception()):
                failure(__name__, 'experiment_depth_collect', error)
                self.progress = dict(self.progress, state='degraded', reason=type(error).__name__)
        at = self.now()
        if not self.stage_ready:
            await owned_thread(self.stage.initialize)
            self.stage_ready = True
        staged = await asyncio.to_thread(self.stage.entries)
        if not self.enabled():
            for job in (*self.running.values(), *self.shadow_jobs):
                job.cancel()
            self.progress = dict(self.progress, state='paused', active=len(self.running), pending=len(staged))
            return
        shadow_entries = []
        if self.shadow_stage.path.exists():
            await owned_thread(self.shadow_stage.initialize)
            shadow_entries = await asyncio.to_thread(self.shadow_stage.entries)
        paired = {tuple(entry[key] for key in KEY[:3]) for entry in shadow_entries}
        if shadow_entries and (self.shadow_publisher is None or self.shadow_publisher.done()):
            originals = {tuple(entry[key] for key in KEY[:3]): entry for entry in staged if entry['kind'] == 'decision'}
            self.shadow_publisher = asyncio.create_task(self._drain_shadow(shadow_entries, originals, at),
                                                       name='predict-experiment-shadow-publish')
            self.shadow_publisher.add_done_callback(self._shadow_finished)
        elif not shadow_entries and (self.shadow_publisher is None or self.shadow_publisher.done()):
            self.prepared_shadows.clear()
        await self._drain_staged(staged, at, paired)
        # Every in-flight game can stage one decision and one separate follow-up.
        capacity = min(MAX_GAMES_IN_FLIGHT, (MAX_PENDING_BUNDLES - len(staged)) // 2) - len(self.running)
        if capacity > 0:
            excluded = self.running.keys() | {(row['game_id'], row['schedule_id']) for row in staged}
            upcoming = await asyncio.to_thread(self._targets, at, excluded)
            for task in upcoming[:capacity]:
                key = (task['game_id'], task['schedule_id'])
                self.running[key] = asyncio.create_task(self._capture(client, task))
        self.progress = dict(self.progress, active=len(self.running), pending=len(staged))

    def _record_novig_attempts(self, attempts):
        from app.storage.paper_t10_trail import record_attempts

        with self.connector() as db, db.transaction():
            db.execute("SET LOCAL lock_timeout='150ms'")
            db.execute("SET LOCAL statement_timeout='1s'")
            record_attempts(db, attempts)

    async def _observe_attempts(self, attempts):
        from .novig_experiment_depth import BOOK_FRESH_SECONDS

        lead = experiment.LATE_LEAD + timedelta(seconds=BOOK_FRESH_SECONDS)
        while True:
            batch = await attempts.get()
            rows = [row for row in batch if (starts := row['starts_at']) is not None
                    and starts - lead <= row['selected_at'] < starts]
            if not rows:
                continue
            try:
                await owned_thread(self._record_novig_attempts, rows)
            except Exception as exc:
                failure(__name__, 'novig_t10_trail', exc)
                self.progress['novig_t10_trail_error'] = type(exc).__name__
            else:
                self.progress.pop('novig_t10_trail_error', None)

    async def run(self, clients=None):
        if clients is None:
            # Standalone study recovery needs no ordinary acquisition worker.
            from .native_experiment_depth import NativeExperimentDepth
            from .novig_experiment_depth import NovigExperimentDepth

            async with ((self.client_factory or NovigExperimentDepth)() as novig,
                        NativeExperimentDepth(now=self.now, allowed=self.venue_enabled) as native):
                await self._poll((novig, native))
        else:
            await self._poll(clients)

    async def _poll(self, clients):
        observer = None
        if self.dashboard is not None:
            # Two full turns of selection, dispatch and completion messages.
            from .native_trading import BOOKS_PER_TURN

            self.dashboard.novig_attempts = asyncio.Queue(maxsize=2 * (BOOKS_PER_TURN['novig'] + 2))
            observer = asyncio.create_task(self._observe_attempts(self.dashboard.novig_attempts),
                                           name='predict-novig-attempt-observer')
        try:
            while True:
                try:
                    await self.tick(clients)
                except Exception as exc:
                    failure(__name__, 'experiment_depth_poll', exc)
                    self.progress = dict(self.progress, state='degraded', reason=type(exc).__name__)
                await asyncio.sleep(2)
        finally:
            jobs = [*self.running.values(), *self.shadow_jobs]
            if observer is not None:
                self.dashboard.novig_attempts = None
                jobs.append(observer)
            if self.shadow_publisher is not None:
                jobs.append(self.shadow_publisher)
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)

    async def start(self, *, dashboard=None, clients=None):
        self.dashboard = dashboard
        self.task = asyncio.create_task(self.run(clients), name='predict-experiment-public-depth')

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
