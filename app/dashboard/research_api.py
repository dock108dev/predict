"""Passive catalog snapshots and exact-revision export for personal research."""

import asyncio
import hmac
import json
import re
from collections import OrderedDict
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from gzip import compress
from secrets import token_bytes
from time import monotonic
from uuid import uuid4

from aiohttp import web

from app.collection.runtime_status import read_runtime
from app.comparison.reference_scope import PROVIDER, public_scope
from app.storage import research_catalog as catalog
from app.storage.native_trading_dashboard import DASHBOARD_PAGE_SIZE
from app.storage.store import connect, encoded
from . import data_upcoming, market_history
from .dashboard_updates import DashboardUpdates, MAX_STREAMS
from .dashboard_worktable import DashboardWorktable
from .dashboard_snapshot import DEFAULT_VIEW, DashboardSnapshot
from .desk_delivery import gzip_allowed, timing_header
from .local_security import HEADERS, PublicRequestError
from .raw_price_api import RawReads
from .visible_offers import RankedBooks, VisibleOffers

CATALOG_READ_CAPACITY = 4
# The existing browser deadline is 15s and a SQL statement can consume 10s.
# Wait within that allowance without admitting more concurrent read owners.
CATALOG_ADMISSION_WAIT_SECONDS = 4


def _quote_response(request, response):
    """Keep the same exact page and deadline witnesses over the owner proxy."""
    response.headers['Vary'] = 'Accept-Encoding'
    if (response.status == 200 and len(response.body) >= 2048
            and gzip_allowed(request.headers.get('Accept-Encoding', ''))):
        response.body = compress(response.body, compresslevel=1, mtime=0)
        response.headers['Content-Encoding'] = 'gzip'
    return response


@dataclass
class _FocusedTurn:
    key: tuple | None
    task: asyncio.Task
    waiters: int = 0
    waiting_split: bool = False


class _FocusedReads:
    """One database turn, shared by matching readers of the same committed scope."""

    def __init__(self):
        self.active = None
        self.closed = False

    async def read(self, key, fetch, *, split=False):
        turn = self.active
        # Two tabs can reach different children of a large scope. One child
        # may wait for the current query instead of restarting the entire sport.
        # Never adopt the other child's result or cancel its database task.
        if (split and not self.closed and key is not None and turn and turn.key is not None and key != turn.key
                and not turn.task.done() and not turn.waiting_split and turn.waiters < MAX_STREAMS):
            turn.waiting_split = True
            try:
                await asyncio.wait((turn.task,), timeout=0.5)
            finally:
                turn.waiting_split = False
            turn = self.active
        if self.closed:
            raise web.HTTPServiceUnavailable(reason='Live offer reads are closed.')
        if turn is None or turn.task.done():
            turn = self.active = _FocusedTurn(key, asyncio.create_task(fetch()))
            turn.task.add_done_callback(self._completed)
        elif key is None or key != turn.key or turn.waiters + turn.waiting_split >= MAX_STREAMS:
            raise web.HTTPServiceUnavailable(reason='Live offer reads are busy.', headers={'Retry-After': '1'})
        turn.waiters += 1
        try:
            return await asyncio.shield(turn.task)
        finally:
            turn.waiters -= 1

    def _completed(self, task):
        if not task.cancelled():
            task.exception()  # Consume it even if every HTTP client disconnected.
        if self.active and self.active.task is task:
            self.active = None

    async def close(self):
        self.closed = True
        if self.active:
            await asyncio.gather(self.active.task, return_exceptions=True)


def _dashboard_packet(connector, selection, options, *, timings, focused=False, coverage_path=False,
                      request_started=None, publication=False, novig_board=False):
    from app.storage.native_trading import HORIZON, coverage, dashboard, dashboard_books

    transaction_started = monotonic()
    with connector() as db, db.transaction():
        pre_read_ms = int((monotonic() - request_started) * 1000) if request_started is not None else None
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db.execute("SET LOCAL statement_timeout='2s'" if focused or novig_board else "SET LOCAL statement_timeout='10s'")
        db.execute("SET LOCAL jit='off'")
        at = db.execute("SELECT transaction_timestamp() at").fetchone()["at"]
        timings['transaction_setup'] = (monotonic() - transaction_started) * 1000
        if coverage_path:
            started = monotonic()
            packet = coverage(db, at=at, **selection)
            timings['coverage'] = (monotonic() - started) * 1000
            return packet
        horizon = options.get('horizon', HORIZON)
        packet = dashboard(db, at=at, until=at + horizon, focused=focused, timings=timings,
                           **selection, **options)
        schema = 'predict-dashboard-live-1' if focused else 'predict-dashboard-1'
        packet.update(schema=schema,
                      read_at=at.isoformat(), provider_requests=0, scheduled_calculations=0)
        if pre_read_ms is not None:
            packet['pre_read_ms'] = pre_read_ms
        if update_scope := options.get('update_scope'):
            packet['update_scope'] = update_scope
        started = monotonic()
        packet.update(dashboard_books(db, at=at, sport=selection['sport'], family=selection['family'],
                                      focused=focused, timings=timings, horizon=horizon,
                                      worktable=options.get('worktable', False)))
        if publication:
            timings['book_status'] = (monotonic() - started) * 1000
        if not focused and not publication and 'positive_offers' in packet:
            packet.update(focused_updates=True, focused_scopes=True)
        return packet


class CatalogReads(RawReads):
    def __init__(self, connector=connect):
        super().__init__(connector)
        self.reference_prices = OrderedDict()

    def _frame(self, query):
        self.cleanup()
        if query.get('release'):
            self.close(query['release'])
        filters = {key: query[key] for key in catalog.READ_FILTERS if query.get(key)}
        filters.setdefault('reference_scope', 'selected')
        if filters['reference_scope'] != 'all':
            filters.setdefault('provider', PROVIDER)
        token = query.get('token')
        if token:
            frame = self.frames.get(token)
            if not frame or frame['filters'] != filters:
                raise PublicRequestError('Catalog snapshot expired or filters changed; refresh data.')
        else:
            if len(self.frames) >= 8:
                raise PublicRequestError('Catalog read capacity reached; close another view.')
            db = self.connector()
            try:
                db.execute('BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY')
                db.execute("SET LOCAL idle_in_transaction_session_timeout='125s'")
                db.execute("SET LOCAL statement_timeout='10s'")
                db.execute("SET LOCAL jit='off'")
                frame = dict(db=db, filters=filters, expires=monotonic()+120,
                    at=db.execute('SELECT transaction_timestamp() at').fetchone()['at'].isoformat(),
                    owner=read_runtime(db), counts=None, game_counts=None)
                from app.comparison.fee_mode import read as read_fee_mode
                frame['fee_mode'] = read_fee_mode(db)
                token = uuid4().hex
                self.frames[token] = frame
            except BaseException:
                db.close()
                raise
        return token, frame

    def read(self, query):
        with self.lock:
            token, frame = self._frame(query)
            with self.snapshot_read(token):
                filters = dict(frame['filters'])
                filters.update({key: query[key] for key in catalog.SCOPED_SELECTIONS if query.get(key)})
                if query.get('game_id'):
                    filters.pop('calculation_status', None)
                offset, limit = int(query.get('offset', 0)), int(query.get('limit', 50))
                rows = [catalog.entry(frame['db'], row, frame['owner']) for row in
                    catalog.headers(frame['db'], filters, offset=offset, limit=limit)]
                if filters != frame['filters']:
                    counts = catalog.counts(frame['db'], filters)
                else:
                    if frame['counts'] is None:
                        frame['counts'] = catalog.counts(frame['db'], filters)
                    counts = frame['counts']
                total = counts['records']
                game = catalog.games(frame['db'], filters, limit=1) if query.get('game_id') else []
                return dict(schema='predict-research-catalog-1', token=token, captured_at=frame['at'],
                    read_at=datetime.now(timezone.utc).isoformat(), counts=counts,
                    rows=rows, total=total, offset=offset, game=game[0] if game else None,
                    next_offset=offset+len(rows) if offset+len(rows)<total else None,
                    provider_requests=0, scheduled_calculations=0,
                    reference_scope=public_scope(), fee_mode=frame['fee_mode'],
                    population='Latest stored source observations; frozen first-observation/T−10 captures are separate. '
                        'Received prices remain visible independently of fees, matching and EV.')

    def games(self, query):
        with self.lock:
            token, frame = self._frame(query)
            with self.snapshot_read(token):
                filters = dict(frame['filters'])
                filters.update({key: query[key] for key in catalog.SCOPED_SELECTIONS if query.get(key)})
                if filters != frame['filters']:
                    counts = catalog.game_counts(frame['db'], filters)
                else:
                    if frame['game_counts'] is None:
                        frame['game_counts'] = catalog.game_counts(frame['db'], filters)
                    counts = frame['game_counts']
                offset, limit = int(query.get('offset', 0)), int(query.get('limit', 50))
                rows = catalog.games(frame['db'], filters, offset=offset, limit=limit)
                total = counts['games']
                return dict(schema='predict-data-games-1', token=token, captured_at=frame['at'],
                    read_at=datetime.now(timezone.utc).isoformat(), counts=counts,
                    rows=rows, total=total, offset=offset,
                    next_offset=offset+len(rows) if offset+len(rows)<total else None,
                    provider_requests=0, scheduled_calculations=0,
                    reference_scope=public_scope(), fee_mode=frame['fee_mode'],
                    population='Canonical games and separately identified source-local events. '
                        'Retained checkpoint games remain inspectable after kickoff.')

    def markets(self, query):
        from app.storage import market_board

        with self.lock:
            token, frame = self._frame(query)
            with self.snapshot_read(token):
                offset, limit = int(query.get('offset', 0)), int(query.get('limit', 50))
                projection = market_board.markets(frame['db'], frame['filters'], offset=offset, limit=limit,
                    reference_prices=self.reference_prices)
                return dict(schema='predict-market-board-1', token=token,
                    captured_at=frame['at'], read_at=datetime.now(timezone.utc).isoformat(),
                    **projection, offset=offset,
                    next_offset=offset+len(projection['rows']) if offset+len(projection['rows'])<projection['total'] else None,
                    fee_mode=frame['fee_mode'], reference_scope=public_scope(),
                    provider_requests=0, scheduled_calculations=0,
                    population='One game/market/period per latest covering acquisition attempt; '
                        'numeric headlines use only eligible source-designated main trading offers.')

    def market(self, query, frozen=False, quote_identity=None):
        from app.storage import market_board

        if query.get('token') and not query['token'].startswith(market_history.TOKEN_PREFIX):
            with self.lock:
                self.cleanup()
                frame = self.frames.get(query.get('token'))
                if frame:
                    with self.snapshot_read(query['token']):
                        return market_board.detail(frame['db'], market_id=query['market_id'],
                            pull_id=query['pull_id'], offer_id=query.get('offer_id'), revision=query.get('revision'))
        # The read lease is not the acquisition identity. Reopen an exact,
        # bounded read using immutable pull/offer/revision selection.
        with self.connector() as db, db.transaction():
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            db.execute("SET LOCAL statement_timeout='10s'")
            if query['pull_id'].startswith('native:'):
                from app.storage.native_trading import detail

                at = db.execute('SELECT transaction_timestamp() at').fetchone()['at']
                value = detail(db, query, at=at, stake=query.get('amount', '100'), frozen=frozen,
                               quote_identity=quote_identity)
                return value if frozen else dict(value, read_at=at.isoformat())
            value = market_board.detail(db, market_id=query['market_id'], pull_id=query['pull_id'],
                offer_id=query.get('offer_id'), revision=query.get('revision'))
            if query.get('liquidity') == '1' and not value.get('snapshot_evidence'):
                at = db.execute('SELECT transaction_timestamp() at').fetchone()['at']
                value['liquidity'], value['liquidity_evidence'] = market_board.dashboard_liquidity(
                    db, value, at=at, stake=query.get('amount', '100'))
                value['read_at'] = at.isoformat()
            return value

    def detail(self, query):
        with self.lock:
            self.cleanup()
            frame = self.frames.get(query['token'])
            if not frame:
                raise PublicRequestError('Catalog snapshot expired; refresh data.')
            with self.snapshot_read(query['token']):
                filters = dict(frame['filters'])
                if query.get('game_id'):
                    filters.pop('calculation_status', None)
                    filters['game_id'] = query['game_id']
                rows = catalog.headers(frame['db'], filters, entry_id=query['id'], limit=1)
                if not rows:
                    raise PublicRequestError('Unknown captured catalog record.')
                value = catalog.entry(frame['db'], rows[0], frame['owner'], detail=True)
                if value['revision'] != query['revision']:
                    raise PublicRequestError('Catalog revision differs from captured input.')
                return dict(value, captured_at=frame['at'])


def mount(app, *, prepared=None):
    from .data_browser import mount as mount_data_browser
    from .research_workspace_api import mount as mount_workspace
    mount_data_browser(app)
    mount_workspace(app)
    reads = CatalogReads(connect)
    demand = VisibleOffers(reads.connector if prepared is not None else None)
    visible_ids = demand.visible_ids
    gate = asyncio.Semaphore(CATALOG_READ_CAPACITY)
    focused_reads = _FocusedReads()
    # Keep one drawer on its verified instrument without extending snapshot retention.
    quote_key = token_bytes(32)
    offer_keys = frozenset(('market_id', 'pull_id', 'offer_id', 'revision'))

    def quote_signature(identities, identity):
        return hmac.digest(quote_key, encoded([identities, identity]), 'sha256').hex()

    def quote_anchor(query, identity):
        keys = {key: query[key] for key in offer_keys}
        return f'{identity}.{quote_signature(keys, identity)}'

    def add_quote_anchor(value, query):
        identity = value.pop('_quote_identity', None)
        if identity is not None:
            value['quote_anchor'] = quote_anchor(query, identity)

    @asynccontextmanager
    async def admission():
        try:
            await asyncio.wait_for(gate.acquire(), timeout=CATALOG_ADMISSION_WAIT_SECONDS)
        except TimeoutError:
            raise web.HTTPServiceUnavailable(reason='Stored data reads are busy. Retry shortly.',
                headers={'Retry-After': '1'}) from None
        try:
            yield
        finally:
            gate.release()

    async def joined(fn, *args):
        from app.owned_work import joined_thread
        return await joined_thread(__name__, 'catalog_read_after_cancellation', fn, *args)

    # Only the serial wide publisher owns this cache. A narrow Novig read,
    # an action, or a direct HTTP request never consults it.
    snapshot_cache = {}

    async def publish_dashboard(stake, *, novig_board=False, previous_novig=None, changed_ids=(), continuation=None):
        view_ids = (*changed_ids, *visible_ids()) if novig_board else ()
        requested = monotonic()

        def build():
            timings = dict(worker_wait=(monotonic() - requested) * 1000)
            packet = _dashboard_packet(reads.connector, dict(sport=None, family=None, venue='novig' if novig_board else None),
                                       dict(view='upcoming', worktable=True, min_depth_usd=stake,
                                            snapshot_cache=None if novig_board else snapshot_cache,
                                            include_schedule=not novig_board, recent_novig=novig_board,
                                            previous_novig=previous_novig, view_ids=view_ids, novig_continuation=continuation),
                                       timings=timings, publication=True, novig_board=novig_board)
            started = monotonic()
            snapshot = DashboardSnapshot(packet)
            timings['snapshot'] = (monotonic() - started) * 1000
            packet['board_read_ms'] = {name: round(value, 3) for name, value in timings.items()}
            return snapshot

        return await joined(build)

    async def publish_default_dashboard():
        from app.storage.native_trading import DASHBOARD_MIN_DEPTH_USD

        return await publish_dashboard(DASHBOARD_MIN_DEPTH_USD)

    async def publish_novig_dashboard(stake, *, previous_novig=None, changed_ids=(), continuation=None):
        from app.storage.native_trading import DASHBOARD_MIN_DEPTH_USD

        return await publish_dashboard(stake if stake is not None else DASHBOARD_MIN_DEPTH_USD,
                                       novig_board=True, previous_novig=previous_novig,
                                       changed_ids=changed_ids, continuation=continuation)

    async def availability():
        from app.storage.native_trading_dashboard import novig_availability

        def read():
            with reads.connector() as db, db.transaction():
                db.execute('SET TRANSACTION READ ONLY')
                db.execute("SET LOCAL statement_timeout='500ms'")
                value = novig_availability(db)
                if value.get('interrupted_through'):
                    value['interrupted_through'] = value['interrupted_through'].isoformat()
                return value

        return await joined(read)

    worktable = (DashboardWorktable(prepared, publish_default_dashboard, availability, publish_novig_dashboard)
                 if prepared is not None else None)
    updates = (DashboardUpdates(reads.connector, worktable.invalidate_default, worktable.invalidate_availability,
                                worktable.invalidate_novig)
               if worktable is not None else DashboardUpdates(reads.connector))

    async def life(_):
        async def cleanup():
            while True:
                await asyncio.sleep(5)
                await joined(reads.cleanup)
        tasks = [asyncio.create_task(cleanup())]
        if worktable is not None:
            updates.start()
            ranked = RankedBooks(reads.connector)
            tasks.extend([asyncio.create_task(worktable.run(updates.wide_board_ready, ranked)),
                          asyncio.create_task(ranked.run()), asyncio.create_task(worktable.refresh_availability())])
            tasks.append(asyncio.create_task(worktable.run_novig(updates.novig_board_ready)))
        yield
        for task in tasks:
            task.cancel()
        try:
            await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            await focused_reads.close()
            await joined(reads.close)
    app.cleanup_ctx.append(life)
    app.on_shutdown.append(updates.close)

    def validate(query, *, detail=False, market=False):
        allowed = set((*catalog.READ_FILTERS, *catalog.SCOPED_SELECTIONS, 'token', 'release', 'offset', 'limit'))
        if market:
            allowed |= {'market_id', 'pull_id', 'offer_id', 'revision'}
        if detail:
            allowed |= {'id', 'revision'}
        if set(query)-allowed or any(len(value)>1024 for value in query.values()):
            raise PublicRequestError('Invalid catalog filters.')
        try:
            if not 0 <= int(query.get('offset', 0)) <= 2147483647 or not 1 <= int(query.get('limit', 50)) <= 100:
                raise ValueError()
            if query.get('max_age_minutes') and not 1 <= int(query['max_age_minutes']) <= 525600:
                raise ValueError()
        except ValueError:
            raise PublicRequestError('Invalid catalog page or source age.') from None
        if query.get('date'):
            from datetime import date
            try:
                if date.fromisoformat(query['date']).isoformat() != query['date']:
                    raise ValueError()
            except ValueError:
                raise PublicRequestError('Invalid game date; use YYYY-MM-DD.') from None
        if query.get('game_start'):
            try:
                if not query.get('event_id') or datetime.fromisoformat(query['game_start']).tzinfo is None:
                    raise ValueError()
            except ValueError:
                raise PublicRequestError('An exact event and game start are required.') from None
        if query.get('calculation_status') not in (None, '', 'positive', 'negative', 'zero', 'unavailable', 'reference_only'):
            raise PublicRequestError('Unknown calculation status.')
        if query.get('reference_scope') not in (None, '', 'selected', 'all'):
            raise PublicRequestError('Unknown reference scope.')
        if query.get('include_alternates') not in (None, '', '1'):
            raise PublicRequestError('Unknown alternate selection.')
        if query.get('sort') not in (None, '', 'capture_desc', 'ev_desc', 'ev_asc'):
            raise PublicRequestError('Unknown market order.')
        if query.get('provider') not in (None, '', PROVIDER) and query.get('reference_scope') != 'all':
            raise PublicRequestError('Other source records require explicit historical selection.')
        if detail and not all(query.get(key) for key in ('token', 'id', 'revision')):
            raise PublicRequestError('Captured catalog identity required.')

    async def page(request):
        validate(request.query)
        async with admission():
            value = await joined(reads.read, dict(request.query))
        return web.json_response(value, headers=HEADERS)

    async def games(request):
        validate(request.query)
        async with admission():
            value = await joined(reads.games, dict(request.query))
        return web.json_response(value, headers=HEADERS)

    async def markets(request):
        validate(request.query)
        if prepared is not None and market_history.uses_prepared(request.query):
            return market_history.page(prepared, request.query)
        async with admission():
            value = await joined(reads.markets, dict(request.query))
        return web.json_response(value, headers=HEADERS)

    async def last_seen(request):
        if prepared is None:
            raise web.HTTPServiceUnavailable(reason='Saved prices are unavailable.')
        return market_history.last_seen(prepared, request.query)

    async def upcoming_games(request):
        started = monotonic()
        async with admission():
            value = await joined(data_upcoming.read, reads.connector, dict(request.query))
        elapsed = (monotonic() - started) * 1000
        return _quote_response(request, web.json_response(
            dict(value, operation_id=uuid4().hex, served_at=datetime.now(timezone.utc).isoformat()),
            headers={**HEADERS, 'Server-Timing': f'games;dur={elapsed:.3f}'}))

    async def game_research(request):
        query = request.query
        if set(query) != {'event_id', 'kickoff'} or not 0 < len(query['event_id']) <= 256:
            raise PublicRequestError('An exact game event and kickoff are required.')
        try:
            kickoff = datetime.fromisoformat(query['kickoff'])
            if kickoff.tzinfo is None:
                raise ValueError()
        except ValueError:
            raise PublicRequestError('A timestamp with a timezone is required.') from None
        async with admission():
            value = await joined(data_upcoming.research_for_game, reads.connector, query['event_id'], kickoff)
        return web.json_response(value, headers=HEADERS)

    async def dashboard(request):
        request_started = monotonic()
        from app.collection.current_aggregate_policy import MARKET_FAMILIES
        from app.collection.current_policy import SPORTS
        from app.comparison.trade_preview import parse_amount
        from app.comparison.snapshot_fee_outcome import VENUES
        from app.storage.native_trading import (
            DASHBOARD_LIVE_MAX_BYTES,
            DASHBOARD_MIN_DEPTH_USD,
            DASHBOARD_ODDS_MAX,
            DASHBOARD_ODDS_MIN,
            DashboardLiveCapacity,
            dashboard_price,
        )

        query = request.query
        focused = request.path == "/api/research/dashboard-live"
        paging = {"offset", "limit"} if not focused else set()
        filters = {
            "sport": SPORTS,
            "family": MARKET_FAMILIES.values(),
            "venue": VENUES,
            "view": ("upcoming", "ranked", "all", "fresh", "unavailable"),
            "sort": ("newest", "oldest"),
            "horizon_hours": ("1", "3", "6", "12", "24"),
            "filter_odds": ("1",),
        }
        scope_names = ("sport", "family", "venue")
        scope_keys = {"update_" + name for name in (*scope_names, "prefix")} if focused else set()
        update_scope = {name: query["update_" + name] for name in scope_names if "update_" + name in query}
        if (
            set(query)
            - paging
            - filters.keys()
            - scope_keys
            - {"search", "min_depth_usd", "odds_min", "odds_max", "live", "pins"}
        ):
            raise PublicRequestError("Invalid Dashboard filters.")
        if any(
            query.get(name) not in (None, "", *values)
            for name, values in filters.items()
        ):
            raise PublicRequestError("Unknown Dashboard filter.")
        if focused and query.get("view") not in (None, "", "upcoming", "ranked"):
            raise PublicRequestError("Focused updates require a ranked Dashboard.")
        if (update_scope and "sport" not in update_scope) or any(
            value not in filters[name] or query.get(name) not in (None, "", value)
            for name, value in update_scope.items()
        ):
            raise PublicRequestError("Unknown Dashboard update scope.")
        if "update_prefix" in query:
            prefix = query["update_prefix"]
            if not update_scope or not re.fullmatch(r"[0-9a-f]{1,64}", prefix):
                raise PublicRequestError("Invalid Dashboard update scope prefix.")
            update_scope["prefix"] = prefix
        search = query.get("search", "").strip()
        if len(search) > 120:
            raise PublicRequestError("Dashboard game search is too long.")
        validate({key: query[key] for key in paging if key in query})
        live = focused or query.get("live") == "1"
        pins = query.get("pins", "").split(",") if query.get("pins") else []
        if (query.get("live") not in (None, "1") or (pins and not live)
                or len(pins) > 100 or any(not re.fullmatch(r"[0-9a-f]{64}", pin) for pin in pins)):
            raise PublicRequestError("Invalid Dashboard live offer identities.")
        try:
            stake = parse_amount(query.get("min_depth_usd", DASHBOARD_MIN_DEPTH_USD))
        except ValueError as error:
            raise PublicRequestError(str(error)) from None
        try:
            odds_min = int(query.get("odds_min", DASHBOARD_ODDS_MIN))
            odds_max = int(query.get("odds_max", DASHBOARD_ODDS_MAX))
            if not all(
                100 <= abs(odds) <= 100_000 for odds in (odds_min, odds_max)
            ) or dashboard_price(odds_min) < dashboard_price(odds_max):
                raise ValueError()
        except ValueError:
            raise PublicRequestError(
                "Enter valid American odds from shortest to longest."
            ) from None

        timings = {}
        selection = {name: query.get(name) or None for name in ('sport', 'family', 'venue')}
        options = dict(view=query.get('view'), offset=int(query.get('offset', 0)), limit=int(query.get('limit', 30)),
                       search=search or None, sort=query.get('sort'), min_depth_usd=stake,
                       odds_min=odds_min, odds_max=odds_max, live_projection=live, pins=pins, update_scope=update_scope)
        if hours := query.get('horizon_hours'):
            options['horizon'] = timedelta(hours=int(hours))
        if query.get('filter_odds'):
            options['filter_odds'] = True
        coverage_path = request.path == '/api/research/dashboard-coverage'
        if (not focused and not coverage_path and live and not pins
                and options['view'] == 'upcoming' and options['offset'] == 0 and options['limit'] == DASHBOARD_PAGE_SIZE
                and not (search or options['sort'] or any(selection.values()) or options.get('filter_odds'))
                and options.get('horizon', timedelta(hours=24)) == timedelta(hours=24)
                and stake == parse_amount(DASHBOARD_MIN_DEPTH_USD)
                and (odds_min, odds_max) == (DASHBOARD_ODDS_MIN, DASHBOARD_ODDS_MAX)):
            options['compact'] = True

        if worktable is not None and not focused and not coverage_path:
            default_stake = parse_amount(DASHBOARD_MIN_DEPTH_USD)
            basis = stake if options['view'] in (None, '', 'upcoming', 'ranked') else default_stake
            page = {name: options.get(name, default) for name, default in DEFAULT_VIEW.items()}

            async def publish_basis():
                return await publish_dashboard(basis)

            return _quote_response(request, worktable.response(
                None if basis == default_stake else basis, publish_basis,
                request.headers.get('If-None-Match'), selection, page,
                trace_after=request.headers.get('X-Predict-Delivery-After')))

        def work():
            return _dashboard_packet(reads.connector, selection, options, timings=timings, focused=focused,
                                     coverage_path=coverage_path, request_started=request_started)

        queued = monotonic()

        async def fetch():
            timings["admission"] = (monotonic() - queued) * 1000
            try:
                value = await joined(work)
            except DashboardLiveCapacity:
                if update_scope:
                    raise web.HTTPConflict(reason="Dashboard update scope capacity reached.") from None
                raise web.HTTPServiceUnavailable(reason="Live offer capacity reached. Reconcile the Dashboard.",
                    headers={"Retry-After": "1"}) from None
            started = monotonic()
            if focused:
                # A joining client may have started after the SQL snapshot.
                # Clock calibration is an independent timestamp, never the offer's read time.
                value.update(operation_id=uuid4().hex, served_at=datetime.now(timezone.utc).isoformat())
            response = web.json_response(value, headers=HEADERS)
            timings["serialization"] = (monotonic() - started) * 1000
            if focused and len(response.body) > DASHBOARD_LIVE_MAX_BYTES:
                if update_scope:
                    raise web.HTTPConflict(reason="Dashboard update scope capacity reached.")
                raise web.HTTPServiceUnavailable(reason="Live offer capacity reached. Reconcile the Dashboard.",
                    headers={"Retry-After": "1"})
            return response.body, timings

        if focused:
            revision = updates.revision() if update_scope else None
            key = None
            if revision is not None:
                filters = tuple((name, query[name]) for name in sorted(set(query) - {'pins'}))
                key = (revision, filters, tuple(sorted(set(pins))))
            body, measured = await focused_reads.read(key, fetch, split=len(update_scope) > 1)
        else:
            async with admission():
                body, measured = await fetch()
        response = web.Response(body=body, headers=HEADERS, content_type='application/json')
        response.headers['Server-Timing'] = timing_header({**measured, 'handler': (monotonic() - request_started) * 1000})
        return response

    async def market(request):
        query = dict(request.query)
        if query.get('liquidity') == '1' and request.path == '/api/research/market' and not query.get('token'):
            validate({key: value for key, value in query.items() if key != 'liquidity'}, market=True)
        else:
            validate(query, market=True)
        if not all(request.query.get(key) for key in ('market_id', 'pull_id')):
            raise PublicRequestError('A captured market and acquisition identity are required.')
        if bool(request.query.get('offer_id')) != bool(request.query.get('revision')):
            raise PublicRequestError('Exact offer identity and revision are required together.')
        frozen = request.path.endswith('market-export')
        async with admission():
            value = await joined(reads.market, query, frozen)
        if frozen:
            if value.get('snapshot_evidence'):
                raise web.HTTPConflict(reason='Exact market export unavailable because the quote snapshot cannot be verified.')
            headers = {**HEADERS, 'Content-Disposition': 'attachment; filename="predict-market-evidence.json"'}
            if value.get('native_offer'):
                from app.storage.native_trading import quote_instrument

                headers['X-Predict-Quote-Anchor'] = quote_anchor(query, quote_instrument(value['native_offer']))
            return web.Response(text=json.dumps(value, sort_keys=True, indent=2, allow_nan=False)+'\n',
                content_type='application/json', headers=headers)
        add_quote_anchor(value, query)
        return web.json_response(value, headers=HEADERS)

    async def native_market_history(request):
        from app.storage.native_market_history import read

        query = dict(request.query)
        if (set(query) != offer_keys or not query['market_id'] or len(query['market_id']) > 1024
                or not re.fullmatch(r'[0-9a-f]{64}', query['offer_id'])
                or not re.fullmatch(r'[0-9a-f]{64}', query['revision'])
                or query['pull_id'] != 'native:' + query['revision']):
            raise PublicRequestError('An exact native market, pull, offer and revision are required.')
        async with admission():
            value = await joined(read, reads.connector, query)
        if value is None:
            raise web.HTTPNotFound(reason='The selected native observation is no longer retained.')
        return web.json_response(value, headers=HEADERS)

    async def dashboard_liquidity(request):
        request_started = monotonic()
        from app.comparison.pregame_valuation import parse_amount
        from .local_security import read_json

        body = await read_json(request)
        if (request.query or not isinstance(body, dict)
                or not offer_keys <= body.keys() <= offer_keys | {
                    'amount', 'target_profit_usd', 'comparison_stake_usd', 'quote_anchor', 'price_scope',
                }
                or len({'amount', 'target_profit_usd'} & body.keys()) != 1
                or not all(isinstance(body[key], str) and body[key].strip() for key in offer_keys)):
            raise PublicRequestError('Provide an exact Dashboard offer and a cash budget or win target.')
        query = {key: body[key] for key in offer_keys}
        validate(query, market=True)
        fixed_profit = 'target_profit_usd' in body
        if 'comparison_stake_usd' in body and not fixed_profit:
            raise PublicRequestError('Choose a comparison stake only alongside a net win target.')
        displayed_depth = 'price_scope' in body
        if displayed_depth and (body['price_scope'] != 'displayed_depth'
                                or not query['pull_id'].startswith('native:')):
            raise PublicRequestError('Displayed price levels require an exact native Dashboard amount check.')
        if fixed_profit and (body['target_profit_usd'] not in ('25', '50', '100') or displayed_depth
                             or not query['pull_id'].startswith('native:')):
            raise PublicRequestError('Choose a $25, $50, or $100 win target at the posted ask of an exact native offer.')
        quote_identity = None
        if 'quote_anchor' in body:
            anchor = body['quote_anchor']
            if isinstance(anchor, str) and re.fullmatch(r'[0-9a-f]{64}\.[0-9a-f]{64}', anchor):
                identity, signature = anchor.split('.')
                if query['pull_id'].startswith('native:') and hmac.compare_digest(signature, quote_signature(query, identity)):
                    quote_identity = identity
            if quote_identity is None:
                return web.json_response(dict(error='Reopen quote details to refresh this quote.',
                                              reason='dashboard_quote_anchor_expired'), status=422, headers=HEADERS)
        selection = dict(query, liquidity='1')
        if fixed_profit:
            selection['target_profit_usd'] = body['target_profit_usd']
        # The observed comparison and the win target use separate budgets.
        # Only the target is constrained to a preset.
        amount_key = 'comparison_stake_usd' if fixed_profit else 'amount'
        if amount_key in body:
            try:
                selection[amount_key] = str(parse_amount(body[amount_key]))
            except (ValueError, TypeError, ArithmeticError) as error:
                raise PublicRequestError(str(error)) from None
        if displayed_depth:
            selection['price_scope'] = 'displayed_depth'
        queued = monotonic()
        async with admission():
            admitted = monotonic()
            value = await joined(reads.market, selection, False, quote_identity)
        read_finished = monotonic()
        add_quote_anchor(value, query)
        result = {key: value[key] for key in ('liquidity', 'liquidity_evidence')}
        if 'preview_offer' in value:
            result['preview_offer'] = value['preview_offer']
        packet = dict(result=result, read_at=value['read_at'], provider_requests=0, scheduled_calculations=0)
        packet.update(operation_id=uuid4().hex, served_at=datetime.now(timezone.utc).isoformat())
        if 'quote_anchor' in value:
            packet['quote_anchor'] = value['quote_anchor']
        started = monotonic()
        response = web.json_response(packet, headers=HEADERS)
        finished = monotonic()
        response.headers["Server-Timing"] = timing_header(dict(
            admission=(admitted - queued) * 1000,
            exact_read=(read_finished - admitted) * 1000,
            serialization=(finished - started) * 1000,
            handler=(finished - request_started) * 1000,
        ))
        return response

    async def dashboard_pair(request):
        from app.comparison.pregame_valuation import parse_amount
        from app.storage.dashboard_pair import read
        from .local_security import read_json

        body = await read_json(request)
        keys = {'market_id', 'pull_id', 'offer_id', 'revision'}
        if (request.query or not isinstance(body, dict) or set(body) != {'legs', 'payout_target'}
                or not isinstance(body['legs'], list) or len(body['legs']) != 2
                or any(not isinstance(leg, dict) or set(leg) != keys or not all(
                    isinstance(value, str) and value.strip() for value in leg.values()) for leg in body['legs'])
                or body['legs'][0] == body['legs'][1]):
            raise PublicRequestError('Provide two distinct exact saved quotes and a payout target.')
        for leg in body['legs']:
            validate(leg, market=True)
        try:
            payout = parse_amount(body['payout_target'])
        except (ValueError, TypeError, ArithmeticError) as error:
            raise PublicRequestError(str(error)) from None

        def work():
            with reads.connector() as db, db.transaction():
                db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                db.execute("SET LOCAL statement_timeout='10s'")
                at = db.execute('SELECT transaction_timestamp() at').fetchone()['at']
                return read(db, body['legs'], at=at, payout_target=payout)

        async with admission():
            result = await joined(work)
        return web.json_response(dict(result=result, provider_requests=0, orders_submitted=0), headers=HEADERS)

    async def game(request):
        if not request.query.get('game_id'):
            raise PublicRequestError('A captured game identity is required.')
        return await page(request)

    async def detail(request):
        validate(request.query, detail=True)
        async with admission():
            value = await joined(reads.detail, dict(request.query))
        return web.json_response(value, headers=HEADERS)

    async def export(request):
        validate(request.query, detail=True)
        async with admission():
            value = await joined(reads.detail, dict(request.query))
        return web.Response(text=json.dumps(value, sort_keys=True, indent=2, allow_nan=False)+'\n',
            content_type='application/json', headers={**HEADERS,
                'Content-Disposition': 'attachment; filename="predict-research-record.json"'})

    async def release(request):
        if set(request.query) != {'token'}:
            raise PublicRequestError('Catalog token required.')
        if not request.query['token'].startswith(market_history.TOKEN_PREFIX):
            async with admission():
                await joined(reads.close, request.query['token'])
        return web.json_response(dict(released=True, provider_requests=0))

    async def coverage(request):
        if request.query:
            raise PublicRequestError('Coverage takes no filters.')
        def work():
            from app.storage.research_coverage import report
            from app.collection.original_receipts import status
            with connect() as db, db.transaction():
                db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                db.execute("SET LOCAL statement_timeout='10s'")
                return dict(coverage=report(db), original_responses=status(), provider_requests=0)
        async with admission():
            value = await joined(work)
        from .pipeline import serial
        return web.json_response(serial(value), headers=HEADERS)

    async def cohorts(request):
        if set(request.query)-{'id', 'as_of', 'export'}:
            raise PublicRequestError('Invalid research cohort selection.')
        exporting = request.query.get('export') == '1'
        if request.query.get('export') not in (None, '1') or exporting and (
                not request.query.get('id') or request.query.get('as_of')):
            raise PublicRequestError('A frozen-evidence export requires one cohort ID.')
        def work():
            from app.research.records import list_cohorts, detail, evaluate, export_cohort, status as retention_status
            from app.storage.store import stamp
            with connect() as db, db.transaction():
                db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                db.execute("SET LOCAL statement_timeout='10s'")
                if exporting:
                    return encoded(export_cohort(db, request.query['id']))
                retention = retention_status(db)
                if request.query.get('id'):
                    if request.query.get('as_of'):
                        return dict(evaluation=evaluate(db, request.query['id'],
                            as_of=stamp(request.query['as_of'])), research_retention=retention, provider_requests=0)
                    return dict(detail(db, request.query['id']), research_retention=retention)
                return dict(cohorts=list_cohorts(db), research_retention=retention, provider_requests=0)
        async with admission():
            value = await joined(work)
        if exporting:
            return web.Response(body=value, content_type='application/json', headers={**HEADERS,
                'Content-Disposition': 'attachment; filename="predict-research-cohort.json"'})
        from .pipeline import serial
        return web.json_response(serial(value), headers=HEADERS)

    async def experiment(request):
        query = dict(request.query)
        filters = {key: query[key] for key in ('date', 'sport', 'search', 'event_id', 'tracked_game', 'provider') if query.get(key)}
        if set(query)-{'id', 'revision', 'export', 'include_context', 'outcomes_only', 'limit', 'offset'}-set(filters) or any(
                len(value) > 256 for value in query.values()):
            raise PublicRequestError('Invalid checkpoint experiment selection.')
        if any(query.get(key) not in (None, '1') for key in ('export', 'include_context', 'outcomes_only')):
            raise PublicRequestError('Invalid checkpoint experiment view.')
        identity, revision = query.get('id'), query.get('revision')
        exporting = query.get('export') == '1'
        if bool(identity) != bool(revision) or exporting and not identity:
            raise PublicRequestError('A captured game ID and revision are required.')
        if revision and (len(revision) != 64 or any(char not in '0123456789abcdef' for char in revision)):
            raise PublicRequestError('Invalid captured game revision.')
        try:
            limit, offset = int(query.get('limit', 50)), int(query.get('offset', 0))
            if not 1 <= limit <= 100 or not 0 <= offset <= 2147483647:
                raise ValueError()
        except ValueError:
            raise PublicRequestError('Invalid checkpoint experiment page.') from None
        if filters.get('date'):
            validate({'date': filters['date']})
        tracked = filters.get('tracked_game')
        if tracked and (len(tracked) != 64 or any(char not in '0123456789abcdef' for char in tracked)):
            raise PublicRequestError('Select a retained tracked game identity.')
        if identity and (filters or any(key in query for key in ('include_context', 'outcomes_only', 'limit', 'offset'))):
            raise PublicRequestError('Context filtering applies to the game list.')

        def work():
            from app.research import experiment as owner
            with connect() as db:
                db.execute("SET statement_timeout='10s'")
                # Detail/export own their repeatable-read boundary. Nesting
                # them would make PostgreSQL reject SET TRANSACTION in a savepoint.
                if exporting:
                    return encoded(owner.export_game(db, identity, revision=revision))
                if identity:
                    return owner.detail(db, identity, revision=revision)
                with db.transaction():
                    db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                    options = dict(include_context=query.get('include_context') == '1', limit=limit, offset=offset)
                    if query.get('outcomes_only') == '1':
                        options['outcomes_only'] = True
                    if filters:
                        options['filters'] = filters
                    return owner.catalog(db, **options)

        try:
            async with admission():
                value = await joined(work)
        except ValueError as exc:
            if str(exc) == 'experiment_revision_changed':
                return web.json_response(dict(error='Checkpoint evidence changed; refresh comparisons before opening this game.',
                    refresh_required=True, provider_requests=0), status=409, headers=HEADERS)
            if str(exc) in ('experiment_game_unknown', 'experiment_unknown_game'):
                raise PublicRequestError('Unknown tracked experiment game.') from None
            raise
        if exporting:
            return web.Response(body=value, content_type='application/json', headers={**HEADERS,
                'Content-Disposition': 'attachment; filename="predict-early-late-game.json"'})
        from .pipeline import serial
        return web.json_response(serial(value), headers=HEADERS)

    app.router.add_get('/api/research/markets', markets)
    app.router.add_get('/api/research/data-upcoming', upcoming_games)
    app.router.add_get('/api/research/market-history-last-seen', last_seen)
    app.router.add_get('/api/research/native-market-history', native_market_history)
    app.router.add_get('/api/research/game-research', game_research)
    app.router.add_get('/api/research/dashboard', dashboard)
    app.router.add_get('/api/research/dashboard-live', dashboard)
    app.router.add_get('/api/research/dashboard-updates', updates.stream)
    app.router.add_post('/api/research/dashboard-visible', demand.report)
    app.router.add_get('/api/research/dashboard-coverage', dashboard)
    app.router.add_post('/api/research/dashboard-liquidity', dashboard_liquidity)
    app.router.add_post('/api/research/dashboard-pair', dashboard_pair)
    app.router.add_get('/api/research/market', market)
    app.router.add_get('/api/research/market-export', market)
    app.router.add_get('/api/research/games', games)
    app.router.add_get('/api/research/game', game)
    app.router.add_get('/api/research/catalog', page)
    app.router.add_get('/api/research/input', detail)
    app.router.add_get('/api/research/export', export)
    app.router.add_delete('/api/research/read', release)
    app.router.add_get('/api/research/coverage', coverage)
    app.router.add_get('/api/research/cohorts', cohorts)
    app.router.add_get('/api/research/experiment', experiment)
