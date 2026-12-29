"""Bounded public book reads for native markets matched to frozen paper offers."""

import asyncio
from collections import Counter, defaultdict, deque
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from fractions import Fraction as F
from hashlib import sha256
from statistics import median
from urllib.parse import quote, unquote
from uuid import uuid4

import anyio
import httpx

from app.adapters import kalshi, polymarket_us
from app.comparison import current_pregame, scanner_kalshi, scanner_polymarket
from app.comparison.game_phase import original_price_phase
from app.comparison.native_observation import direct_confirmation
from app.comparison.snapshot_polymarket_fee import NOVEMBER_25_CUTOVER, NOVEMBER_25_TIERS
from app.comparison.sgo_reference import OPPOSITE
from app.comparison.snapshot_fee_outcome import reviews
from app.comparison.source_clock import NATIVE_BOOK_MAX_AGE_SECONDS, exchange_expiry
from app.dashboard.current_contract import price
from app.dashboard.session_projection import stable
from app.fees.product_schedules import PMUS_STRAIGHT_TERMS_SHA256, for_offer, read_all
from app.storage import current_native_desk, experiment_depth, native_market_metadata
from app.storage.current_rows import event_id as current_event_id
from app.storage.store import exact_time, stamp
from .public_fee_refresh import REVIEW_WINDOW
from . import pmus_dispatch
from .shutdown import Cleanup


VENUES = ('kalshi', 'polymarket_us')
DEPTH = 32
KALSHI_MARKETS = kalshi.REST_URL + '/markets/'
KALSHI_BATCH_BOOK = KALSHI_MARKETS + 'orderbooks'
MAX_MARKETS_PER_DECISION = 64
KALSHI_BATCH_MARKETS = 100
# Match the dashboard's six-market turn and current PMUS acquisition cadence.
PMUS_CHECKPOINT_MARKET_LIMIT = 6
PMUS_DASHBOARD_BOOKS = 6
PMUS_CHECKPOINT_REQUEST_INTERVAL = pmus_dispatch.BOOK_INTERVAL
SOURCE_WINDOW_SECONDS = 3600
HEADER_FIELDS = ('date', 'age', 'cache-control', 'etag', 'last-modified',
                 'cf-cache-status', 'x-cache', 'expires', 'retry-after')
ERRORS = (ArithmeticError, AttributeError, KeyError, StopIteration, TypeError, ValueError, OSError)
PMUS_TERMS = 'https://docs.polymarket.us/fees'
PMUS_CURRENT_FROM = stamp(NOVEMBER_25_CUTOVER)
PMUS_CURRENT_HASH = '51b9aa73110fe4a29d428e3ad7a6f6c26c167083b5173797adbaaa5e5c8834e9'
PMUS_PRIOR_CURRENT_HASH = 'feb258b62257967f21f390de474bd1e7d7486a1da02f62ab54cf07a745237f87'
DASHBOARD_BUDGET = ContextVar('native_dashboard_http_budget', default=None)
ORDINARY_BOOK_TURN = ContextVar('native_ordinary_book_turn', default=None)


@contextmanager
def ordinary_book_turn(attempts, *, completed_polls=None, discarded_poll=None):
    token = ORDINARY_BOOK_TURN.set((attempts, completed_polls, discarded_poll))
    try:
        yield
    finally:
        ORDINARY_BOOK_TURN.reset(token)


@dataclass(eq=False, frozen=True)
class ReadWaiter:
    owner: asyncio.Task
    cutoff: datetime
    ordinary: bool
    paced: bool
    budget: dict | None
    selection: str | None = None


def request_endpoint(url, venue=None):
    path = str(url).partition('?')[0]
    if venue == 'polymarket_us':
        return 'events' if path.endswith('/events') else 'book'
    if path.endswith(('/orderbooks', '/orderbook', '/book')):
        return 'book'
    if path.endswith('/milestones'):
        return 'milestones'
    if path.endswith('/fee_changes'):
        return 'fees'
    if '/series/' in path:
        return 'series'
    if '/events/' in path or path.endswith('/events'):
        return 'events'
    if '/markets/' in path or path.endswith('/markets'):
        return 'markets'
    return 'other'


def budget_fits(window, budget, limit, now, *, requests=0, size=0, evidence=None):
    """Only verification reserves ordinary headroom. Charge neither on refusal."""
    count_left = budget['request_limit'] - window['requests']
    bytes_left = budget['byte_limit'] - window['bytes']
    limits = []
    if count_left < 1:
        limits.append('request_limit')
    elif count_left < 1 + requests:
        limits.append('protected_requests')
    if bytes_left < limit:
        limits.append('byte_limit')
    elif bytes_left - window['reserved'] < limit:
        limits.append('outstanding_reservations')
    elif bytes_left - window['reserved'] < limit + size:
        limits.append('protected_bytes')
    if evidence is not None and limits:
        evidence.update(limits=limits, requests_left=count_left, bytes_left=bytes_left,
                        reserved_bytes=window['reserved'], request_bytes=limit,
                        protected_requests=requests, protected_bytes=size,
                        reset_in_seconds=window['until']-now)
    return not limits


def polymarket_ladders(data):
    """Validate one advertised two-sided image before selecting either side."""
    native = {}
    for side in ('bids', 'offers'):
        rows = data[side]
        if not isinstance(rows, list):
            raise ValueError('polymarket_us_book_ladder_invalid')
        levels = {}
        for raw in rows:
            price = F(polymarket_us.price(raw['px']).value)
            quantity = F(raw['qty'])
            if price in levels or quantity < 0:
                raise ValueError('polymarket_us_book_level_conflict')
            levels[price] = (quantity, dict(px=str(raw['px']['value']), qty=str(raw['qty'])))
        native[side] = sorted(((p, q, raw) for p, (q, raw) in levels.items() if q > 0),
                              reverse=side == 'bids')[:DEPTH]
    offers = {
        'Long': [dict(price=str(p), quantity=str(q)) for p, q, _ in native['offers']],
        'Short': [dict(price=str(1 - p), quantity=str(q)) for p, q, _ in native['bids']],
    }
    original = {side: [raw for _, _, raw in rows] for side, rows in native.items()}
    return offers, original


def _pmus_fee(products, at, *, dashboard=False):
    # The historic approved rate is unsafe after the new upper tier .11.
    # Admit the new schedule only from a receipt independently fetched by the
    # existing ordinary fee-document owner. This affects only the depth model.
    if at >= PMUS_CURRENT_FROM:
        state = products.get(scanner_polymarket.PRODUCT) or {}
        attempt = state.get('last_attempt') or {}
        evidence = attempt.get('retrieval') or {}
        review = state.get('review_required') or {}
        if dashboard and review.get('detected_at') and stamp(review['detected_at']) <= at:
            raise ValueError('polymarket_us_current_terms_unreviewed')
        if dashboard and not evidence.get('normalized_sha256'):
            evidence = (state.get('last_verified') or {}).get('retrieval') or evidence
        doc = evidence.get('document') or {}
        digest = evidence.get('normalized_sha256')
        reviewed_terms = evidence.get('straight_terms_sha256') == PMUS_STRAIGHT_TERMS_SHA256
        if ((not reviewed_terms and digest not in (PMUS_CURRENT_HASH, PMUS_PRIOR_CURRENT_HASH))
                or doc.get('url') != PMUS_TERMS or doc.get('http_status') != 200):
            raise ValueError('polymarket_us_current_terms_unreviewed')
        retrieved = stamp(doc['retrieved_at'])
        if not PMUS_CURRENT_FROM <= retrieved <= at or (not dashboard and at > retrieved + REVIEW_WINDOW):
            raise ValueError('polymarket_us_current_terms_unreviewed')
        return dict(model='polymarket_us_standard_taker_bound', coefficient=NOVEMBER_25_TIERS[0],
                    api_coefficient='0.0695', rebates='0', schedule_revision=digest,
                    observed_at=doc['retrieved_at'], source_url=PMUS_TERMS,
                    effective_from=PMUS_CURRENT_FROM.isoformat())
    review = scanner_polymarket._fee_review(for_offer(products, dict(venue='polymarket_us'), at), at)
    return dict(model='polymarket_us_standard_taker_bound', coefficient=review['fee_rate'],
                schedule_revision=review['verification_revision'])


def _selected(record, *, at):
    quote_row = record['quote']
    venue = quote_row['venue']
    if quote_row['source']['provider'] != venue or not record.get('verified'):
        raise ValueError('native_identity_unmatched')
    family, side, line = current_pregame.reference_key(record)
    # Integer scores cannot land on the half-line. Integer lines require a
    # separate equality payout comparison to the SGO quote, so remain unknown.
    if line is None or line.denominator != 2:
        raise ValueError('native_settlement_equivalence_unverified')
    phase = original_price_phase(record, at.isoformat())
    metadata = record.get('comparison_source_metadata') or {}
    if phase['state'] != 'scheduled' or phase['reason'] is not None or (
            record.get('comparison_scope') or {}).get('overtime') != 'included':
        raise ValueError('native_pregame_scope_unverified')
    source = quote_row['source']
    if metadata.get('native_key') != [venue, source['native_event_id'], source['native_market_id'],
                                       source['native_outcome_id'], source['native_side']]:
        raise ValueError('native_identity_unmatched')
    return venue, family, side, line


def _native_binding(db, record, opposite, *, at, source_reviews, products):
    q = record['quote']
    venue, source = q['venue'], q['source']
    metadata = record['comparison_source_metadata']
    event = record['event']
    family = record['market_identity']['family']
    event_id, market_id, outcome_id = (source['native_' + field] for field in ('event_id', 'market_id', 'outcome_id'))
    native_material = native_market_metadata.census_body(db, venue, event_id, market_id)
    if not native_material or stable(native_material) != metadata['material_sha256']:
        raise ValueError('native_market_terms_unavailable')
    # Preserve the established scanner's exact selected-market quantity and
    # fee contracts. The depth experiment uses its public direct taker model.
    if venue == 'kalshi':
        selected = metadata['selected_market_observation']
        if stamp(selected['source']['received_at']) > at:
            raise ValueError('native_market_terms_unavailable')
        review = for_offer(products, dict(venue=venue), at, fallback=source_reviews[venue])
        evidence = dict(metadata, market=native_material, material_sha256=selected['material_sha256'],
            event=dict(league=event['competition']), group=dict(market=family, period='full_game'),
            fee_review=review)
        grid, _ = scanner_kalshi._market_grid(q, evidence)
        model, reviewed, _ = scanner_kalshi._schedule(q, evidence, at)
        fee = dict(model='kalshi_direct_taker_bound', terms=model, schedule_revision=reviewed['metadata_revision'])
        route, bands = market_id, grid['price_ranges']
    else:
        listing = metadata['public_retail_observation']
        if (str(native_material.get('id')) != market_id or listing['material_sha256'] != metadata['material_sha256']
                or listing['long'] != (source['native_side'] == 'Long')
                or polymarket_us.side_ids(native_material).get(listing['long']) != outcome_id):
            raise ValueError('native_identity_unmatched')
        route = polymarket_us.identifier(native_material.get('slug'))
        grid = scanner_polymarket._grid(q, listing)
        tick = F(grid['tick'])
        # The public standard taker bound supports these prices only.
        bands = [[grid['minimum_price'], grid['maximum_price'], str(tick)]]
        fee = _pmus_fee(products, at)
    return dict(venue=venue, event_id=event_id, market_id=market_id, outcome_id=outcome_id,
        opposite_outcome_id=opposite['quote']['source']['native_outcome_id'], native_side=source['native_side'],
        source_price=str(price(q)), route=route, price_bands=bands, payout_usd='1',
        quantity_increment=grid['increment'], quantity_minimum=grid['minimum'], fee=fee,
        market_revision=metadata['material_sha256'], scheduled_start=event['scheduled_start'],
        levels=[], receipts=[], complete=False, reason=None)


def native_bindings(db, task, at, pregame_offers, *, venues=VENUES):
    """Attach existing exact native identity to the same pregame SGO quote key."""
    at = stamp(at)
    event = task['event']
    start = stamp(event['starts_at'])
    if not venues or at >= start:
        return {}
    requests = defaultdict(list)
    results = {}
    for offer in pregame_offers:
        record = offer.get('record', offer)
        q = record['quote']
        if q['venue'] not in venues or q['state'] != 'available':
            continue
        key = experiment_depth.offer_key(record)
        selection = dict(venue=q['venue'], complete=False, levels=[], receipts=[], reason='native_identity_unmatched')
        results[key] = selection
        try:
            family, side, line = current_pregame.reference_key(record)
            if family not in ('spread', 'total') or record['market_identity']['period'] != 'full_game':
                continue
            if q['venue'] == 'polymarket_us' and q['source']['provider'] == 'sportsgameodds':
                link = (record.get('comparison_source_metadata') or {}).get('bookmaker_market_link') or {}
                # Existing price routing treats this label as US for display.
                # Require a venue-domain instrument link for execution.
                if link.get('host') not in ('polymarket.us', 'www.polymarket.us', 'gateway.polymarket.us'):
                    selection['reason'] = 'provider_venue_fee_applicability_unestablished'
                    continue
            requests[q['venue'], family, side, line].append((key, record))
        except ERRORS:
            continue
    if not requests:
        return results
    rows = db.execute('''SELECT id,provider FROM public.current_event
        WHERE provider=ANY(%s) AND scheduled_start::timestamptz=%s
          AND facts->>'competition'=%s AND facts->>'home'=%s AND facts->>'away'=%s
        ORDER BY id LIMIT 9''', (list(venues), start, event['league'], event['home'], event['away'])).fetchall()
    if not rows or len(rows) > 8:
        return results
    records, _, _ = current_native_desk.active_records(db, at=at, venues=list(venues),
        event_ids=[row['id'] for row in rows], posted=True)
    expected = (event['league'], start, event['home'], event['away'])
    mappings, instruments, own_keys = defaultdict(list), defaultdict(list), set()
    for record in records:
        try:
            if current_native_desk.supported_occurrence(record) != expected:
                continue
            identity = _selected(record, at=at)
            q = record['quote']
            source = q['source']
            if stamp(q['times']['received_at']) > at:
                continue
            # Separate native contracts with identical team names stay separate.
            source_key = (q['venue'], source['native_event_id'], source['native_market_id'])
            side_key = source_key + (source['native_outcome_id'],)
            if side_key in own_keys:
                mappings[identity].append(None)
            else:
                own_keys.add(side_key)
                mappings[identity].append(record)
                instruments[source_key].append(record)
        except ERRORS:
            continue
    source_reviews = reviews(at)
    products = read_all(db)
    for identity, candidates in requests.items():
        matches = mappings[identity]
        if len(matches) != 1 or matches[0] is None:
            continue
        record, = matches
        source = record['quote']['source']
        others = [r for r in instruments[identity[0], source['native_event_id'], source['native_market_id']]
                  if r['quote']['source']['native_outcome_id'] != source['native_outcome_id']]
        if len(others) != 1 or _selected(others[0], at=at) != (identity[0], identity[1], OPPOSITE[identity[2]], identity[3]):
            continue
        try:
            binding = _native_binding(db, record, others[0], at=at, source_reviews=source_reviews, products=products)
        except ERRORS as exc:
            reason = str(exc) if isinstance(exc, ValueError) else 'native_market_terms_unavailable'
            for key, _ in candidates:
                results[key]['reason'] = reason
            continue
        for key, original in candidates:
            link = (original.get('comparison_source_metadata') or {}).get('bookmaker_market_link') or {}
            if identity[0] == 'polymarket_us' and original['quote']['source']['provider'] == 'sportsgameodds':
                if binding['route'] not in link.get('path', '').split('/'):
                    continue
            results[key] = binding
    return results


def synchronized_kalshi(db, bindings, *, at, cutoff):
    return synchronized_native(db, bindings, at=at, cutoff=cutoff, venues=('kalshi',))


def synchronized_native(db, bindings, *, at, cutoff, venues=('kalshi', 'polymarket_us'),
                        dashboard_confirmation=False):
    """Reuse an exact synchronized image under the caller's evidence policy."""
    selected = {key: binding for key, binding in bindings.items()
                if binding['venue'] in venues and binding.get('contract') and not binding['reason']}
    if not selected:
        return {}
    keys = {(b['venue'], current_event_id(b['venue'], b['event_id']), b['market_id'], b['outcome_id'])
            for b in selected.values()}
    venues, events, markets, sides = [list(values) for values in zip(*keys, strict=True)]
    floor = cutoff-timedelta(seconds=NATIVE_BOOK_MAX_AGE_SECONDS)
    rows = db.execute('''SELECT b.id,b.venue,b.event_id,b.native_market_id,b.source_at,b.received_at,b.revision,
               b.sequence,b.state,b.outcomes,b.confirmation,wanted.side,e.scheduled_start,d.levels,
               h.state->>'state' AS feed_state,h.state->>'book_continuity_lost_at' AS continuity_lost_at
        FROM unnest(%s::text[],%s::text[],%s::text[],%s::text[]) wanted(venue,event_id,market_id,side)
        JOIN native_book_revision b ON (b.venue,b.event_id,b.native_market_id)=
            (wanted.venue,wanted.event_id,wanted.market_id)
        JOIN current_event e ON e.id=b.event_id AND e.provider=b.venue
        LEFT JOIN native_ladder_revision d ON d.id=b.ladder_refs#>>ARRAY[wanted.side,'asks']
        LEFT JOIN current_source_status h ON h.venue=b.venue
        WHERE b.is_current AND b.state IN ('active','suspended') AND b.sync='synchronized'
          AND (b.state='suspended' OR d.id IS NOT NULL OR b.outcomes @>
               jsonb_build_array(jsonb_build_object('outcome_id',wanted.side,'asks',true)))
          AND b.quantity_units='contracts'
          AND (%s OR b.source_order>=extract(epoch FROM %s::timestamptz))
          AND b.received_order<=extract(epoch FROM %s::timestamptz)''',
        (venues,events,markets,sides,dashboard_confirmation,floor,at))
    exact = {(row['venue'],row['event_id'],row['native_market_id'],row['side']):row for row in rows}
    results = {}
    for key,b in selected.items():
        venue = b['venue']
        row = exact.get((venue, current_event_id(venue, b['event_id']), b['market_id'], b['outcome_id']))
        if not row or stamp(row['scheduled_start']) != stamp(b['scheduled_start']):
            continue
        if venue == 'polymarket_us' and {item['outcome_id'] for item in row['outcomes']} != {
            b['outcome_id'], b['opposite_outcome_id'],
        }:
            continue
        source = stamp(row['source_at']) if row['source_at'] is not None else None
        received = stamp(row['received_at'])
        proof = None
        if dashboard_confirmation and venue == 'kalshi':
            if row.get('feed_state') not in (None, 'available', 'budget_delayed'):
                continue
            lost = row.get('continuity_lost_at')
            if lost and received <= stamp(lost):
                continue
            if row.get('confirmation') is not None:
                try:
                    proof = direct_confirmation(dict(b, book_confirmation=row['confirmation'],
                                                     received_at=row['received_at']))
                except ValueError:
                    continue
                if lost and stamp(proof['received_at']) <= stamp(lost):
                    continue
        clocks = [value for value in (source, stamp(proof['confirmed_at']) if proof else None) if value is not None]
        if not clocks:
            continue
        confirmed = max(clocks)
        if not b.get('terms_valid_until'):
            continue
        expires = exchange_expiry(b, confirmed+timedelta(seconds=NATIVE_BOOK_MAX_AGE_SECONDS))
        if not confirmed <= received <= at <= cutoff:
            continue
        # An expired active Polymarket image must not consume a scheduled
        # refresh. Keep explicit halts and the Kalshi confirmation policy.
        needs_current = not dashboard_confirmation or (venue == 'polymarket_us' and row['state'] == 'active')
        if needs_current and not floor <= confirmed <= cutoff < expires:
            continue
        ladder = row['levels'] or []
        if not all(price_unit == 'usd_per_contract' and size_unit == 'contracts'
                   for _,price_unit,_,size_unit in ladder):
            continue
        sequence = None if row['sequence'] == 'None' else row['sequence']
        evidence = dict(received_at=row['received_at'], source_at=row['source_at'],
                        source='synchronized_native_book', book_id=row['id'], revision=row['revision'],
                        sequence=sequence)
        halted = row['state'] == 'suspended'
        results[key] = dict(b, levels=[] if halted else [dict(price=p,quantity=q) for p,_,q,_ in ladder[:DEPTH]],
            complete=(dashboard_confirmation or venue == 'polymarket_us' or proof is not None)
            and not halted and not ladder,
            source_at=row['source_at'], received_at=row['received_at'],
            reason='native_market_halted' if halted else None,
            valid_until=expires.isoformat(), receipts=[evidence], identity_receipts=[*b['identity_receipts'],evidence])
        if proof is not None:
            results[key]['book_confirmation'] = proof
        if venue == 'polymarket_us':
            results[key]['sequence'] = sequence
    return results


async def _join_control(task):
    # Never reuse a study connection until its last SQL operation has ended.
    if not task.done():
        await asyncio.gather(task, return_exceptions=True)


class NativeExperimentDepth:
    bounds_transport_cleanup = True

    def __init__(self, *, client=None, client_factory=None, now=None, concurrency=3, timeout=2.0, allowed=None,
                 cooldown_path=None):
        self.client = client
        self.client_factory = client_factory or (
            lambda _venue: httpx.AsyncClient(follow_redirects=False, trust_env=False))
        self.clients = {}
        self.retired = {}
        self.retiring_clients = {}
        self.cleanup = Cleanup(__name__)
        self._closing = asyncio.Lock()
        self.active_reads = defaultdict(set)
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.concurrency = concurrency
        self.semaphores = defaultdict(lambda: asyncio.Semaphore(concurrency))
        self.timeout = timeout
        self.blocked_until = {}
        self.last_read_failures = {}
        self.cooldown_origins = {}
        self.pmus = pmus_dispatch.Dispatch(cooldown_path)
        if self.pmus.cooldown:
            self.blocked_until['polymarket_us'] = stamp(self.pmus.cooldown['until'])
            self.cooldown_origins['polymarket_us'] = self.pmus.cooldown
        self.kalshi_counts = Counter()
        self.requests = Counter()
        self.allowed = allowed or (lambda _venue: True)
        self.inflight = {}
        self.attempts = {}
        self.ordinary_budget = None
        self.last_pmus_dispatch = float('-inf')
        # Learn from a turn's worth of completed Dashboard book bodies.
        # No forecast until we have an actual response from this process.
        self.pmus_book_times = deque(maxlen=PMUS_DASHBOARD_BOOKS)
        self.last_study_dispatch = float('-inf')
        self.closed = False

    async def dashboard_call(self, work, config):
        """Track optional HTTP allowance separately from checkpoint traffic."""
        self.ordinary_budget = dict(request_limit=config['requests_per_source'],
                                    byte_limit=config['source_bytes'], usage={})
        token = DASHBOARD_BUDGET.set(self.ordinary_budget)
        try:
            return await work
        finally:
            DASHBOARD_BUDGET.reset(token)

    def _reserve_dashboard_read(self, venue, body_limit, budget, *, evidence=None):
        if budget is None:
            return None, False
        at = asyncio.get_running_loop().time()
        usage = budget['usage']
        if venue not in usage or usage[venue]['until'] <= at:
            usage[venue] = dict(until=at+SOURCE_WINDOW_SECONDS, requests=0, bytes=0, reserved=0)
        window = usage[venue]
        if not budget_fits(window, budget, body_limit, at, evidence=evidence):
            return None, True
        window['requests'] += 1
        window['reserved'] += body_limit
        return window, False

    async def __aenter__(self):
        if self.client is None:
            try:
                for venue in VENUES:
                    self.clients[venue] = self.client_factory(venue)
            except BaseException:
                # __aexit__ is not called when __aenter__ fails.
                try:
                    await self.__aexit__(None, None, None)
                except (Exception, asyncio.CancelledError) as error:
                    from app.diagnostics import failure
                    failure(__name__, 'native_depth_start_cleanup', error)
                raise
        return self

    async def __aexit__(self, *_):
        self.closed = True
        async with self._closing:
            clients = {'shared': self.client} if self.client is not None else self.clients
            for venue, client in clients.items():
                await self.cleanup.attempt('native_depth_' + venue + '_close',
                    lambda venue=venue, client=client: self._close_transport(venue, client))
            for venue in tuple(self.retiring_clients):
                await self.cleanup.attempt('native_depth_' + venue + '_retired_close',
                    lambda venue=venue: self._finish_retirement(venue))
            self.cleanup.finish()

    async def _close_transport(self, venue, client):
        # Include detached reads still releasing their connection. An unrelated
        # venue can close even when one of these reads outlives its allowance.
        reads = [task for task, attempt in self.attempts.items()
                 if self.client is not None or attempt['venue'] == venue]
        await asyncio.gather(*reads, return_exceptions=True)
        await client.aclose()

    async def _finish_retirement(self, venue):
        # Observe the original retirement once. If it failed, a later close
        # must retry that pool, not the replacement and not a failed task.
        task = self.retired.pop(venue, None)
        if task is not None:
            await task
        else:
            await self._retire_transport(self.retiring_clients[venue])
        self.retiring_clients.pop(venue)

    def replace_transport(self, venue):
        """Switch new reads to this venue's new pool. Keep exact owned reads joinable."""
        now = self.now()
        if (self.closed or not self.allowed(venue) or venue not in self.clients
                or self.blocked_until.get(venue, now) > now):
            return False
        if (retired := self.retired.get(venue)) is not None:
            if not retired.done():
                return False
            retired.result()
        old = self.clients[venue]
        self.clients[venue] = self.client_factory(venue)
        # A quarantined connection must not hold the new pool's read slots.
        # Work that was only queued rechecks the current semaphore at dispatch.
        self.semaphores[venue] = asyncio.Semaphore(self.concurrency)
        self.retiring_clients[venue] = old
        self.retired[venue] = asyncio.create_task(self._retire_transport(old))
        return True

    async def _retire_transport(self, client):
        await asyncio.gather(*self.active_reads[client], return_exceptions=True)
        self.active_reads.pop(client, None)
        await client.aclose()

    def _admission(self, venue, waiters):
        at = self.now()
        if self.closed or not self.allowed(venue):
            return at, 'source_paused', None
        live = next((w for w in waiters if w.cutoff > at
                     and not w.owner.done() and not w.owner.cancelling()), None)
        if not live:
            return at, 'cutoff_passed', None
        if venue == 'polymarket_us' and self.pmus.counts['recovery_failed']:
            return at, 'cooldown_unavailable', None
        if self.blocked_until.get(venue, at) > at:
            return at, 'throttled', None
        return at, None, live

    async def _admit_start(self, venue, waiters, permits, study_check, endpoint, opportunistic):
        pmus = venue == 'polymarket_us'
        study = study_check is not None
        loop = asyncio.get_running_loop()
        while True:
            async with AsyncExitStack() as turns:
                if pmus:
                    # Don't choose the recovery queue from an unfinished start.
                    await self.pmus.ready.wait()
                if pmus and endpoint == 'book' and self.pmus.next_book(self.now()) > loop.time():
                    # A recovering book may have to wait several seconds.
                    # Keep listings, transport slots and budget free meanwhile.
                    await turns.enter_async_context(self.pmus.turn(study, book=True))
                    at, reason, _ = self._admission(venue, waiters)
                    if reason:
                        return at, reason, None
                    delay = self.pmus.next_book(at) - loop.time()
                    if delay >= (max(w.cutoff for w in waiters) - at).total_seconds():
                        self.pmus.counts['book_window_deferred'] += 1
                        return at, 'capacity_unavailable', None
                    if delay > 0:
                        if opportunistic:
                            # A future experiment start never owns an ordinary turn.
                            await turns.aclose()
                            await asyncio.sleep(delay)
                            continue
                        await asyncio.sleep(delay)
                if pmus:
                    await turns.enter_async_context(self.pmus.turn(study))
                sent, reason, waiter = self._admission(venue, waiters)
                if reason:
                    return sent, reason, None
                recovery = self.pmus.cooldown
                if pmus:
                    # Recovery may have changed since this reader queued.
                    if endpoint == 'book' and self.pmus.next_book(sent) > loop.time():
                        continue
                    due = self.pmus.next_start(sent)
                    if study or waiter.paced:
                        previous = self.last_study_dispatch if study else self.last_pmus_dispatch
                        due = max(due, previous + PMUS_CHECKPOINT_REQUEST_INTERVAL)
                    delay = due - loop.time()
                    if delay >= (max(w.cutoff for w in waiters) - sent).total_seconds():
                        return sent, 'cutoff_passed', None
                    if delay > 0:
                        if opportunistic:
                            # A future experiment start never owns an ordinary turn.
                            await turns.aclose()
                            await asyncio.sleep(delay)
                            continue
                        await asyncio.sleep(delay)
                semaphore = self.semaphores[venue]
                if opportunistic:
                    # Recheck authority outside transport and dispatch locks.
                    # Any intervening ordinary start invalidates the forecast.
                    prior = self.pmus.last
                    await turns.aclose()
                    if reason := await study_check():
                        return self.now(), reason, None
                    if pmus and (recovery is not self.pmus.cooldown or prior != self.pmus.last
                                 or not self.pmus.ready.is_set() or self.pmus.start.locked()):
                        continue
                    if semaphore.locked() or semaphore is not self.semaphores[venue]:
                        return self.now(), 'ordinary_collection_due', None
                    await permits.enter_async_context(semaphore)
                    return self._admission(venue, waiters)
                await permits.enter_async_context(semaphore)
                sent, reason, waiter = self._admission(venue, waiters)
                # A refusal can arrive and its pause can expire while a
                # permit or control query is pending. Recompute both clocks
                # even when the last physical start has not changed.
                if pmus and not reason and recovery is not self.pmus.cooldown:
                    await permits.aclose()
                    continue
                if reason or not study:
                    if reason or semaphore is self.semaphores[venue]:
                        return sent, reason, waiter
                else:
                    # Protect the dispatch turn for one start interval. Slow
                    # control reads must not hold up other market data. Only
                    # repeat the control check if another start took our turn.
                    prior = self.pmus.last
                    check = asyncio.create_task(study_check())
                    permits.push_async_callback(_join_control, check)
                    done, _ = await asyncio.wait({check}, timeout=pmus_dispatch.START_INTERVAL)
                    if done:
                        if reason := check.result():
                            return self.now(), reason, None
                        if semaphore is self.semaphores[venue] and recovery is self.pmus.cooldown:
                            return self._admission(venue, waiters)
            if study:
                if reason := await asyncio.shield(check):
                    return self.now(), reason, None
                if (recovery is self.pmus.cooldown and prior == self.pmus.last
                        and self.pmus.ready.is_set() and not self.pmus.start.locked()
                        and semaphore is self.semaphores[venue]):
                    return self._admission(venue, waiters)
            await permits.aclose()

    @asynccontextmanager
    async def _slot(self, venue, waiters, *, endpoint, study_check=None, opportunistic=False):
        """Pace actual starts. Retain only the transport permit during I/O."""
        async with AsyncExitStack() as permits:
            sent, reason, waiter = self._admission(venue, waiters)
            if not reason:
                # Ordinary readers have individually timed, shielded waiters.
                # A study request has a single hard dispatch deadline.
                timeout = (waiter.cutoff - sent).total_seconds() if study_check else None
                try:
                    async with asyncio.timeout(timeout):
                        sent, reason, waiter = await self._admit_start(
                            venue, waiters, permits, study_check, endpoint, opportunistic)
                except TimeoutError:
                    reason = 'capacity_unavailable'
            # No suspension before the caller's synchronous reservation.
            yield sent, reason, waiter if not reason else None

    def _failed_read(self, url, started, reason, receipt_id):
        finished = self.now()
        evidence = dict(requested_at=started.isoformat(), received_at=finished.isoformat(),
                        url=str(url), status=None, failure=reason, receipt_id=receipt_id)
        return None, evidence, reason

    async def _read(self, venue, url, cutoff, *, params=None, body_limit=512 * 1024, paced=False, selection=None, poll=()):
        """Share one in-flight HTTP receipt across exact, overlapping consumers.

        Every waiter still enforces its own cutoff. Cancellation of one paper
        decision leaves any other consumer and the transport cleanup intact.
        """
        if self.closed:
            return None, None, 'source_paused'
        if cutoff <= self.now():
            return None, None, 'cutoff_passed'
        reservation = self._reserve_read(venue, url, cutoff, params=params, body_limit=body_limit,
                                         paced=paced, selection=selection)
        turn = ORDINARY_BOOK_TURN.get()
        record = turn[2] if poll and turn else None
        try:
            result = await self._read_result(reservation, venue, url, cutoff, params=params,
                                             body_limit=body_limit, paced=paced)
        except asyncio.CancelledError:
            if record:
                record(reservation[0], poll, 'poll_reader_cancelled')
            raise
        if record and result[2] == 'cutoff_passed':
            record(reservation[0], poll, 'poll_reader_cutoff')
        return result

    @staticmethod
    def _read_key(venue, url, params, body_limit):
        pairs = params.items() if isinstance(params, dict) else params or ()
        return venue, url, tuple(sorted(pairs)), body_limit

    async def _read_result(self, reservation, venue, url, cutoff, *, params=None, body_limit=512 * 1024, paced=False):
        task, waiters, waiter = reservation
        retry = None
        try:
            seconds = (cutoff - self.now()).total_seconds()
            if seconds <= 0:
                return None, None, 'cutoff_passed'
            async with asyncio.timeout(seconds):
                body, evidence, reason = await asyncio.shield(task)
                if reason in ('native_dashboard_source_budget', 'poll_response_window') and not waiter.ordinary:
                    key = self._read_key(venue, url, params, body_limit)
                    current = self.inflight.get(key)
                    if current and current[0] is task:
                        self.inflight.pop(key)
                    retry = self._reserve_read(venue, url, cutoff, params=params, body_limit=body_limit, paced=paced)
                    body, evidence, reason = await asyncio.shield(retry[0])
        except TimeoutError:
            return None, None, 'cutoff_passed'
        finally:
            waiters.pop(waiter, None)
            if retry is not None:
                retry[1].pop(retry[2], None)
        if evidence and stamp(evidence['received_at']) > cutoff:
            return None, None, 'cutoff_passed'
        return body, evidence, reason

    def _reserve_read(self, venue, url, cutoff, *, params=None, body_limit=512 * 1024, paced=False, selection=None):
        key = self._read_key(venue, url, params, body_limit)
        current = self.inflight.get(key)
        if current is None or current[0].cancelling():
            waiters = {}
            attempt = dict(venue=venue)
            task = asyncio.create_task(self._read_owned(venue, url, waiters, attempt, params=params,
                                                        body_limit=body_limit))
            self.attempts[task] = attempt
            current = self.inflight[key] = task, waiters
            def finished(done):
                if self.inflight.get(key) is current:
                    self.inflight.pop(key,None)
                self.attempts.pop(done, None)
            task.add_done_callback(finished)
        task, waiters = current
        turn = ORDINARY_BOOK_TURN.get()
        if turn is not None and task in self.attempts:
            turn[0][task] = self.attempts[task]
        budget = DASHBOARD_BUDGET.get()
        waiter = ReadWaiter(asyncio.current_task(), cutoff, budget is not None or turn is not None,
                            paced, budget, selection)
        waiters[waiter] = None
        return task, waiters, waiter

    @contextmanager
    def _outbound(self, venue, client, begin, consumer, endpoint):
        def record():
            self.pmus.sent(consumer, endpoint)
            if consumer in ('availability', 'paper_execution'):
                self.last_study_dispatch = self.pmus.last
            elif endpoint == 'book':
                self.last_pmus_dispatch = self.pmus.last

        if venue == 'polymarket_us':
            with self.pmus.outbound(client, begin, record) as extensions:
                yield extensions
        else:
            begin()
            self.kalshi_counts[f'{consumer}_{endpoint}_sent'] += 1
            yield None

    async def _read_owned(self, venue, url, waiters, attempt, *, params=None, body_limit=512 * 1024):
        # Count one physical task, not each reader waiting on it. Keep only
        # the latest failure per venue, caller and endpoint in the heartbeat.
        endpoint = request_endpoint(url, venue)
        result = await self._dispatch(venue, url, waiters, attempt, endpoint, params, body_limit)
        if result[1] is not None and 'book_cost' in attempt:
            result[1]['_audit_book_cost'] = attempt['book_cost']
        if reason := result[2]:
            caller = attempt.get('consumer', 'unknown')
            if reason == 'throttled':
                reason = 'http_429' if attempt.get('status') == 429 else 'cooldown'
            counts = self.pmus.counts if venue == 'polymarket_us' else self.kalshi_counts
            counts[f'{caller}_{endpoint}_failed_{reason}'] += 1
            failure = dict(venue=venue, consumer=caller, endpoint=endpoint, reason=reason,
                           at=self.now().isoformat())
            for key in ('receipt_id', 'requested_at', 'response_at', 'status', 'budget_stop', 'response_window'):
                if key in attempt:
                    failure[key] = attempt[key]
            if attempt.get('status') == 429:
                failure.update(retry_after=attempt.get('retry_after'), cooldown=attempt.get('cooldown'))
            elif reason == 'cooldown':
                failure['cooldown'] = self.cooldown_origins.get(venue)
            self.last_read_failures[f'{venue}_{caller}_{endpoint}'] = failure
        return result

    def _book_cost(self, consumer, selection, response, size):
        # The budget charges decoded bytes. HTTPX measures encoded body
        # bytes separately, excluding HTTP framing and TLS.
        transferred = getattr(response, 'num_bytes_downloaded', None)
        cost = dict(dispatch_consumer=consumer, response_bytes=size)
        if type(transferred) is int and (transferred > 0 or transferred == size == 0):
            cost['transfer_bytes'] = transferred

        # Attribute even a late or cancelled turn. Its body stays ineligible
        # for the Dashboard, and a shared GET only charges its actual caller.
        counters = self.pmus.counts
        prefixes = [f'{consumer}_book']
        if consumer == 'dashboard' and selection in ('ordinary', 'ranked', 'renewal', 'repayment'):
            prefix = f'dashboard_book_{selection}'
            prefixes.append(prefix)
            counters[f'{prefix}_sent'] += 1
            if response is not None and response.status_code == 429:
                counters[f'{prefix}_429'] += 1
        for prefix in prefixes:
            counters[f'{prefix}_response_bytes'] += size
            if 'transfer_bytes' in cost:
                counters[f'{prefix}_transfer_bytes'] += transferred
            else:
                counters[f'{prefix}_transfer_unknown'] += 1
        return cost

    def _poll_too_late(self, waiters, sent, attempt):
        if not self.pmus_book_times:
            return False
        # A slow transport must never reserve more than one book interval.
        # Preserve a shared GET if any live checkpoint or later reader needs it.
        estimate = min(pmus_dispatch.BOOK_INTERVAL, median(self.pmus_book_times))
        remaining = 0
        for waiter in waiters:
            if waiter.cutoff <= sent or waiter.owner.done() or waiter.owner.cancelling():
                continue
            remaining = max(remaining, (waiter.cutoff - sent).total_seconds())
            if not waiter.ordinary or remaining > estimate:
                return False
        attempt['response_window'] = dict(remaining_ms=round(remaining*1000, 3),
                                          estimate_ms=round(estimate*1000, 3))
        return True

    async def _dispatch(self, venue, url, waiters, attempt, endpoint, params, body_limit):
        if waiters:
            attempt['consumer'] = 'dashboard' if next(iter(waiters)).ordinary else 'checkpoint'
        async with self._slot(venue, waiters, endpoint=endpoint) as (sent, reason, waiter):
            if reason:
                attempt['reason'] = reason
                return None, None, reason
            window = None
            consumer = attempt['consumer'] = 'dashboard' if waiter.ordinary else 'checkpoint'
            client = self.client if self.client is not None else self.clients[venue]
            size = 0
            response = None
            receipt_id = f'{venue}:{uuid4().hex}'

            def begin():
                nonlocal sent, window
                if venue == 'polymarket_us':
                    sent, blocked, _ = self._admission(venue, waiters)
                    if blocked:
                        raise pmus_dispatch.NotDispatched(blocked)
                    if endpoint == 'book' and self._poll_too_late(waiters, sent, attempt):
                        raise pmus_dispatch.NotDispatched('poll_response_window')
                budget_stop = {}
                window, deferred = self._reserve_dashboard_read(venue, body_limit, waiter.budget,
                                                               evidence=budget_stop)
                if deferred:
                    reset = sent + timedelta(seconds=budget_stop['reset_in_seconds'])
                    attempt['budget_stop'] = dict(budget_stop, checked_at=sent.isoformat(), reset_at=reset.isoformat())
                    raise pmus_dispatch.NotDispatched('native_dashboard_source_budget')
                self.requests[venue] += 1
                attempt.update(requested_at=sent.isoformat(), sequence=self.requests[venue], receipt_id=receipt_id,
                               ordinary_dispatch=waiter.ordinary,
                               response_deadline=asyncio.get_running_loop().time() + self.timeout)

            task = asyncio.current_task()
            self.active_reads[client].add(task)
            try:
                # httpcore shields pool cleanup with AnyIO. A task-level
                # cancellation here can leave a dead connection in the pool.
                outbound = self._outbound(venue, client, begin, consumer, endpoint)
                with anyio.fail_after(self.timeout), outbound as extensions:
                    async with client.stream('GET', url, params=params, timeout=self.timeout,
                                             extensions=extensions) as response:
                        response_at = self.now()
                        attempt.update(status=response.status_code, response_at=response_at.isoformat())
                        if response.status_code == 429:
                            retry = response.headers.get('retry-after')
                            self._note_throttle(venue, retry, response_at, sent=sent, consumer=consumer,
                                                endpoint=endpoint, receipt_id=receipt_id)
                            attempt.update(retry_after=retry[:128] if retry else None,
                                           cooldown=self.cooldown_origins.get(venue))
                        elif venue == 'polymarket_us' and response.status_code == 200:
                            self.pmus.accepted(sent)
                        chunks = []
                        async for chunk in response.aiter_bytes():
                            size += len(chunk)
                            if size > body_limit:
                                return self._failed_read(response.url, sent, 'native_book_capacity', receipt_id)
                            chunks.append(chunk)
                        body = b''.join(chunks)
                        received = self.now()
                        status = response.status_code
                        if (venue == 'polymarket_us' and endpoint == 'book' and waiter.ordinary
                                and status == 200 and received > sent):
                            self.pmus_book_times.append((received - sent).total_seconds())
                        headers = {name: response.headers[name] for name in HEADER_FIELDS if name in response.headers}
                        evidence = dict(requested_at=sent.isoformat(), received_at=received.isoformat(),
                            path=response.url.path, url=str(response.url), status=status, headers=headers,
                            date=headers.get('date'), sha256=sha256(body).hexdigest(), receipt_id=receipt_id)
            except pmus_dispatch.NotDispatched as error:
                attempt['reason'] = str(error)
                return None, None, str(error)
            except (httpx.HTTPError, TimeoutError):
                attempt['reason'] = 'native_book_unavailable'
                if 'requested_at' not in attempt:
                    return None, None, attempt['reason']
                return self._failed_read(url, sent, 'native_book_unavailable', receipt_id)
            finally:
                self.active_reads[client].discard(task)
                if venue == 'polymarket_us' and endpoint == 'book' and 'requested_at' in attempt:
                    attempt['book_cost'] = self._book_cost(consumer, waiter.selection, response, size)
                if window is not None:
                    window['reserved'] -= body_limit
                    window['bytes'] += size
            if status == 429:
                return None, evidence, 'throttled'
            if status != 200:
                return None, evidence, 'native_book_unavailable'
            try:
                return (kalshi.decode if venue == 'kalshi' else polymarket_us.decode)(body), evidence, None
            except ERRORS:
                return None, evidence, 'native_book_invalid'

    def _note_throttle(self, venue, retry_after, at, **origin):
        if venue == 'polymarket_us':
            self.blocked_until[venue] = self.pmus.refused(retry_after, at, **origin)
            self.cooldown_origins[venue] = self.pmus.cooldown
            return
        self.kalshi_counts[f"{origin['consumer']}_{origin['endpoint']}_429"] += 1
        try:
            until = at + timedelta(seconds=int(retry_after))
        except (TypeError, ValueError, OverflowError):
            try:
                until = parsedate_to_datetime(retry_after)
                if until.utcoffset() is None:
                    raise ValueError('Retry-After date needs timezone')
            except (TypeError, ValueError):
                until = at + timedelta(seconds=1)
        # Keep the original one-second minimum for a dedicated verification
        # read. A shorter concurrent wait must not steal the longer one's ID.
        dedicated = origin['consumer'] in ('availability', 'paper_execution')
        if dedicated:
            until = max(until, at + timedelta(seconds=1))
        if until > self.blocked_until.get(venue, at):
            self.cooldown_origins[venue] = dict(
                consumer=origin['consumer'], endpoint=origin['endpoint'], receipt_id=origin['receipt_id'],
                requested_at=origin['sent'].isoformat(), received_at=at.isoformat(), status=429,
                until=until.isoformat(), retry_after=retry_after[:128] if retry_after else None,
                backoff_seconds=1 if dedicated else None)
        self.blocked_until[venue] = max(until, self.blocked_until.get(venue, at))

    @staticmethod
    def _fresh(evidence, cutoff, source_at=None, *, dashboard=False):
        headers = evidence['headers']
        received = exact_time(evidence['received_at'])
        date = exact_time(parsedate_to_datetime(headers['date']).isoformat())
        cutoff_at = exact_time(cutoff.isoformat())
        age = int(headers.get('age', '0'))
        if age < 0 or not date <= received <= cutoff_at:
            return False
        ages = [cutoff_at - date, cutoff_at - received + age]
        if source_at:
            source = exact_time(source_at)
            if source > received:
                return False
            ages.append(cutoff_at - source)
        return dashboard or max(ages) <= NATIVE_BOOK_MAX_AGE_SECONDS

    async def _kalshi(self, bindings, cutoff, *, dashboard=False):
        ticker = bindings[0]['market_id']
        default = KALSHI_MARKETS + quote(ticker, safe='') + '/orderbook', (('depth', DEPTH),)
        request = self._pending_kalshi_books().get(ticker, default)
        task = self._reserve_read('kalshi', request[0], cutoff, params=request[1])
        books, evidence, reason = await self._kalshi_books(request, task, (ticker,), cutoff)
        data = books.get(ticker)
        return await self._kalshi_levels(bindings, cutoff, data, evidence,
            reason or (None if data else 'native_book_unobserved'), dashboard=dashboard)

    async def _kalshi_levels(self, bindings, cutoff, book, evidence, reason, *, dashboard=False):
        ticker = bindings[0]['market_id']
        base = kalshi.REST_URL + '/markets/' + quote(ticker, safe='')
        receipts = [evidence] if evidence else []
        if reason:
            return [dict(binding, reason=reason, receipts=receipts) for binding in bindings]
        try:
            if not self._fresh(evidence, cutoff, dashboard=dashboard):
                reason = 'stale'
                return [dict(binding, reason=reason, receipts=receipts) for binding in bindings]
            data = book['orderbook_fp']
            native = {side: kalshi.levels(data[side + '_dollars']) for side in ('yes', 'no')}
            if any(not native[binding['opposite_outcome_id']] for binding in bindings):
                # This endpoint can return an empty book for an unknown ticker.
                # Confirm exact market existence and active status first.
                listing, witness, reason = await self._read('kalshi', base, cutoff)
                if witness:
                    receipts.append(witness)
                market = (listing or {}).get('market') or {}
                exact = market.get('ticker') == ticker and market.get('event_ticker') == bindings[0]['event_id']
                if (not reason and exact and market.get('status') in ('closed','settled','determined','finalized','inactive')
                        and self._fresh(witness,cutoff,dashboard=dashboard)):
                    return [dict(binding, reason='native_market_halted', levels=[],
                                 receipts=[witness] if dashboard else receipts,
                                 **({"_audit_empty_book": evidence} if dashboard else {}),
                                 **self._book_window(binding,witness)) for binding in bindings]
                if (reason or not exact or market.get('status') != 'active'
                        or not self._fresh(witness, cutoff, dashboard=dashboard)):
                    return [dict(binding, reason=reason or 'native_market_open_unverified', receipts=receipts)
                            for binding in bindings]
            rows = []
            for binding in bindings:
                levels = sorted(native[binding['opposite_outcome_id']].items(), reverse=True)
                normalized = [dict(price=str(1 - F(bid)), quantity=str(size)) for bid, size in levels]
                rows.append(dict(binding, levels=normalized[:DEPTH], complete=len(levels) < DEPTH,
                    native_book={side+'_dollars':[[str(price),str(quantity)] for price,quantity in native[side].items()]
                                 for side in ('yes','no')},
                    receipts=receipts, **self._book_window(binding, evidence)))
            return rows
        except ERRORS:
            return [dict(binding, reason='native_book_invalid', receipts=receipts) for binding in bindings]

    async def _polymarket(self, bindings, cutoff, *, paced=False, dashboard=False, poll=()):
        slug = bindings[0]['route']
        url = polymarket_us.GATEWAY + '/v1/markets/' + quote(slug, safe='') + '/book'
        selection = bindings[0].get('_audit_poll_plan', {}).get('selection_reason')
        body, evidence, reason = await self._read('polymarket_us', url, cutoff, paced=paced, selection=selection, poll=poll)
        if not dashboard and evidence and '_audit_book_cost' in evidence:
            # A paper checkpoint can share this GET. Preserve its frozen proof.
            evidence = {key: value for key, value in evidence.items() if key != '_audit_book_cost'}
        receipts = [evidence] if evidence else []
        source_at = None
        if not reason:
            try:
                data = body['marketData']
                source_at = data.get('transactTime')
                state = polymarket_us.state(data.get('state')).value
                if data['marketSlug'] != slug:
                    reason = 'native_market_open_unverified'
                elif state in ('suspended','closed') and self._fresh(evidence,cutoff,source_at,dashboard=dashboard):
                    return [dict(binding,reason='native_market_halted',levels=[],receipts=receipts,
                                 source_at=source_at,**self._book_window(binding,evidence,source_at))
                            for binding in bindings]
                elif state != 'active':
                    reason = 'native_market_open_unverified'
                elif source_at is None or not self._fresh(evidence, cutoff, source_at, dashboard=dashboard):
                    reason = 'stale'
                else:
                    levels, original = polymarket_ladders(data)
                    results = []
                    for binding in bindings:
                        # REST documents no complete-depth guarantee for PMUS.
                        selected = levels[binding['native_side']]
                        results.append(dict(binding, levels=selected, complete=dashboard and not selected,
                            native_book=dict(marketSlug=data['marketSlug'],state=data['state'],
                                transactTime=source_at, **original),
                            source_at=source_at, receipts=receipts, **self._book_window(binding, evidence, source_at)))
                    return results
            except ERRORS:
                reason = 'native_book_invalid'
        return [dict(binding, reason=reason, source_at=source_at, receipts=receipts) for binding in bindings]

    @staticmethod
    def _book_window(binding, evidence, source_at=None):
        lifetime = timedelta(seconds=NATIVE_BOOK_MAX_AGE_SECONDS)
        received = stamp(evidence['received_at'])
        headers = evidence['headers']
        earliest = min(received-timedelta(seconds=int(headers.get('age', '0'))),
            parsedate_to_datetime(headers['date']), stamp(source_at) if source_at else received)
        expiry = exchange_expiry(binding, earliest+lifetime)
        return dict(received_at=evidence['received_at'], valid_until=expiry.isoformat())

    def _pending_kalshi_books(self):
        requests = {}
        for (venue, url, params, _), (task, _) in self.inflight.items():
            if venue != 'kalshi' or task.done() or task.cancelling():
                continue
            if url == KALSHI_BATCH_BOOK:
                tickers = (value for name, value in params if name == 'tickers')
            elif url.startswith(KALSHI_MARKETS) and url.endswith('/orderbook'):
                tickers = (unquote(url.removeprefix(KALSHI_MARKETS).removesuffix('/orderbook')),)
            else:
                continue
            for ticker in tickers:
                requests[ticker] = url, params
        return requests

    async def _kalshi_books(self, request, task, tickers, cutoff):
        url, params = request
        payload, evidence, reason = await self._read_result(task, 'kalshi', url, cutoff, params=params)
        if url != KALSHI_BATCH_BOOK:
            return dict.fromkeys(tickers, payload), evidence, reason
        rows = defaultdict(list)
        entries = (payload or {}).get('orderbooks', [])
        for row in entries:
            rows[row.get('ticker')].append(row)
        if evidence is not None and payload is not None:
            # Keep physical membership through a partial batch. A missing
            # requested ticker is supporting scope, not a returned item.
            evidence = dict(evidence, _audit_member_count=len(entries),
                _audit_members=[row.get('ticker') for row in entries[:256]])
        return {ticker: rows[ticker][0] for ticker in tickers if len(rows[ticker]) == 1}, evidence, reason

    async def _kalshi_batch(self, markets, cutoff, *, dashboard=False):
        pending = self._pending_kalshi_books()
        groups, missing = defaultdict(dict), {}
        for ticker, pairs in markets:
            if ticker in pending:
                groups[pending[ticker]][ticker] = pairs
            else:
                missing[ticker] = pairs
        if missing:
            params = tuple(('tickers', ticker) for ticker in missing)
            groups[KALSHI_BATCH_BOOK, params] = missing

        async def resolve(request, task, group):
            books, evidence, reason = await self._kalshi_books(request, task, group, cutoff)
            # Empty depth can trigger a second request for market status.
            # A completed physical batch already belongs to this turn even
            # if that lookup or another concurrent request is interrupted.
            turn = ORDINARY_BOOK_TURN.get()
            waiting = turn[1] if turn and dashboard else None
            if waiting is not None and evidence:
                waiting.update({cid: dict(binding, receipts=[evidence]) for pairs in group.values()
                                for cid, binding in pairs})
            result = {}
            for ticker, pairs in group.items():
                keys, bindings = zip(*pairs, strict=True)
                data = books.get(ticker)
                items = await self._kalshi_levels(bindings, cutoff, data, evidence,
                    reason or (None if data else 'native_book_unobserved'), dashboard=dashboard)
                completed = dict(zip(keys, items, strict=True))
                result.update(completed)
                if waiting is not None:
                    waiting.update(completed)
            return result

        # Reserve all groups before yielding so a concurrent subset sees the
        # existing task, even if the transport responds immediately.
        reads = [resolve(request, self._reserve_read('kalshi', request[0], cutoff, params=request[1]), group)
                 for request, group in groups.items()]
        results = await asyncio.gather(*reads)
        return {key: item for result in results for key, item in result.items()}

    async def read_native(self, bindings, cutoff, *, batch=False, market_limits=None,
                          pace_polymarket=False, dashboard=False):
        """Read each matched market once, in caller priority order, at this cutoff."""
        cutoff = stamp(cutoff)
        limits = market_limits or {}
        queries = defaultdict(list)
        results, markets_by_venue = {}, Counter()
        for key, binding in bindings.items():
            if binding['reason']:
                results[key] = binding
            else:
                market = binding['venue'], binding['market_id']
                # A bulk collector turn is distinct from a paper decision.
                maximum = (KALSHI_BATCH_MARKETS if dashboard and batch and binding['venue'] == 'kalshi'
                           else MAX_MARKETS_PER_DECISION)
                limit = min(limits.get(binding['venue'], maximum), maximum)
                if market not in queries and markets_by_venue[binding['venue']] >= limit:
                    results[key] = dict(binding, reason='native_book_capacity')
                else:
                    if market not in queries:
                        markets_by_venue[binding['venue']] += 1
                    queries[market].append((key, binding))

        async def observation(venue, pairs):
            keys, items = zip(*pairs, strict=True)
            books = (await self._kalshi(items, cutoff, dashboard=dashboard) if venue == 'kalshi'
                     else await self._polymarket(items, cutoff, paced=pace_polymarket, dashboard=dashboard,
                                                 poll=pairs if dashboard else ()))
            completed = dict(zip(keys, books, strict=True))
            results.update(completed)
            turn = ORDINARY_BOOK_TURN.get()
            if turn is not None and turn[1] is not None:
                turn[1].update(completed)

        kalshi_markets = [(ticker, pairs) for (venue, ticker), pairs in queries.items() if venue == 'kalshi']

        async def batch_observation(markets):
            results.update(await self._kalshi_batch(markets, cutoff, dashboard=dashboard))

        # Preserve the small independent checks and the response byte guard.
        reads = [observation(venue, pairs) for (venue, _), pairs in queries.items() if venue != 'kalshi' or not batch]
        if batch:
            size = KALSHI_BATCH_MARKETS if dashboard else 16
            reads += [batch_observation(kalshi_markets[i:i+size]) for i in range(0, len(kalshi_markets), size)]
        await asyncio.gather(*reads)
        return results
