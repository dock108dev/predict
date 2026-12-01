"""Read-only Retail market images for the Dashboard's selected Polymarket US books."""

import asyncio
import json
from contextlib import suppress
from datetime import timedelta
from hashlib import sha256
from uuid import uuid4

from app.adapters import polymarket_us as pmus
from app.adapters.polymarket_us_stream import AuthenticatedTransport, WS_URL, subscription
from app.comparison.source_clock import NATIVE_BOOK_MAX_AGE_SECONDS
from app.comparison.native_observation import PMUS_STREAM
from app.storage.store import exact_time, stamp

from .native_experiment_depth import ERRORS, polymarket_ladders
from .venue_access import load_credentials

MAX_SLUGS = 32
INITIAL_IMAGE_WAIT = .5
BOOK_AGE = timedelta(seconds=NATIVE_BOOK_MAX_AGE_SECONDS)
PRIORITY_WINDOW = timedelta(hours=2)
DISTANT_RETRY = timedelta(seconds=30)


def _main(binding):
    return (binding['_record'].get('comparison_source_metadata') or {}).get('alternate') is False


def _market_identity(binding):
    selected, opposite = binding.get('outcome_id'), binding.get('opposite_outcome_id')
    event, market, side = binding.get('event_id'), binding.get('market_id'), binding.get('native_side')
    if side not in ('Long', 'Short') or not event or not market:
        return None
    if not selected or not opposite or selected == opposite:
        return None
    long, short = (selected, opposite) if side == 'Long' else (opposite, selected)
    return event, market, long, short


def subscriptions(bindings, *, at, references):
    """Keep proven venue prices available independently of a fair reference."""
    markets = {}
    for cid, binding in bindings.items():
        if binding['reason'] or not binding.get('terms_valid_until') or stamp(binding['terms_valid_until']) <= at:
            continue
        start = stamp(binding['scheduled_start'])
        if start <= at:
            continue
        key = start, binding['event_id'], binding['route']
        markets.setdefault(key, {})[cid] = binding

    ranked, distant = [], []
    for key, sides in markets.items():
        main = any(_main(binding) for binding in sides.values())
        referenced = any(references.get(cid) and references[cid] > at for cid in sides)
        if key[0] <= at + PRIORITY_WINDOW:
            if referenced or main:
                ranked.append((not referenced, not main, key))
        elif main:
            distant.append(key)
    if ranked:
        selected = [key for _, _, key in sorted(ranked)[:MAX_SLUGS]]
    elif distant:
        first = min(distant)[:2]
        selected = [key for key in sorted(distant) if key[:2] == first][:MAX_SLUGS]
    else:
        selected = []
    return {cid: binding for key in selected for cid, binding in markets[key].items()}


def distant_identity_scope(bindings, *, at, subscribed, attempted, lead):
    """Renew one known distant main-event scope while the priority slate is quiet."""
    candidates = {}
    for binding in bindings:
        if binding['venue'] != 'polymarket_us' or binding['reason'] or not binding.get('terms_valid_until'):
            continue
        start = stamp(binding['scheduled_start'])
        if start <= at:
            continue
        active = binding['route'] in subscribed
        if start <= at + PRIORITY_WINDOW:
            if active or not subscribed and _main(binding):
                return None
            continue
        if not _main(binding):
            continue
        event = binding['_record']['event']
        key = not active, start, binding['event_id'], event['competition']
        deadline = stamp(binding['terms_valid_until'])
        candidates[key] = min(candidates.get(key, deadline), deadline)
    if not candidates:
        return None
    preferred = min(candidates)
    _, start, _, league = preferred
    scope = league, start
    if candidates[preferred] <= at + lead and (scope not in attempted or at - attempted[scope] >= DISTANT_RETRY):
        return scope
    return None


class DashboardMarketStream:
    def __init__(self, *, now, allowed, may_subscribe=lambda: True, credentials=None, transport=None):
        self.now, self.allowed = now, allowed
        self.may_subscribe = may_subscribe
        self.credentials = credentials or (lambda: load_credentials(['polymarket_us'])['polymarket_us'])
        self.transport = transport or (lambda credential: AuthenticatedTransport(
            credential.signer, allow_connection=True)())
        self.wanted = frozenset()
        self.wanted_markets = {}
        self.images = {}
        self.runtime_id = uuid4().hex
        self.gaps = {}
        self.pending_gaps = set()
        self.gap_signal = asyncio.Event()
        self.high_water = {}
        self.offered = {}
        self.incoming = asyncio.Event()
        self.task = None
        self.backoff_until = 0

    def _lose_images(self):
        at = self.now()
        for image in self.images.values():
            if subscription := image['receipt'].get('subscription_id'):
                self.gaps.setdefault(subscription, at)
                self.pending_gaps.add(subscription)
        self.images.clear()
        if self.pending_gaps:
            self.gap_signal.set()

    async def close(self):
        self.wanted = frozenset()
        self.wanted_markets = {}
        self._lose_images()
        task, self.task = self.task, None
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def read(self, bindings, cutoff, *, new_only=False):
        if not self.allowed():
            await self.close()
            return {}
        if not self.may_subscribe():
            return {}
        bindings = {cid: binding for cid, binding in bindings.items()
                    if binding['venue'] == 'polymarket_us' and not binding['reason']}
        markets = {}
        for binding in bindings.values():
            if identity := _market_identity(binding):
                markets.setdefault(binding['route'], set()).add(identity)
        slugs = frozenset(sorted(slug for slug, identities in markets.items() if len(identities) == 1)[:MAX_SLUGS])
        if not slugs:
            await self.close()
            return {}
        floor = exact_time((self.now() - BOOK_AGE).isoformat())
        gap_floor = self.now() - BOOK_AGE
        self.gaps = {subscription: at for subscription, at in self.gaps.items() if at > gap_floor}
        self.pending_gaps.intersection_update(self.gaps)
        self.high_water = {slug: order for slug, order in self.high_water.items() if order[0] > floor}
        self.offered = {cid: order for cid, order in self.offered.items() if cid in bindings and order[0] > floor}
        self.wanted = slugs
        self.wanted_markets = {slug: next(iter(markets[slug])) for slug in slugs}
        now = asyncio.get_running_loop().time
        if self.task is None or self.task.done():
            if now() < self.backoff_until:
                return {}
            self.task = asyncio.create_task(self._run())
        remaining = min(INITIAL_IMAGE_WAIT, (cutoff - self.now()).total_seconds())
        if remaining > 0:
            with suppress(TimeoutError):
                async with asyncio.timeout(remaining):
                    while not slugs <= self.images.keys() and not self.task.done():
                        self.incoming.clear()
                        await self.incoming.wait()
        if not self.allowed():
            return {}
        at = self.now()
        result = {}
        for cid, binding in bindings.items():
            image = self.images.get(binding['route'])
            if image is None or binding['route'] not in slugs:
                continue
            if image['market_identity'] is not None and image['market_identity'] != _market_identity(binding):
                continue
            if new_only and self.offered.get(cid) == image['source_order']:
                # An unchanged image may still be valid, but it must not
                # mask an update through the REST fallback on this turn.
                continue
            book = self._book(binding, image)
            if not stamp(image['received_at']) <= at <= cutoff or stamp(book['valid_until']) <= at:
                continue
            result[cid] = book
            if new_only:
                self.offered[cid] = image['source_order']
        return result

    @staticmethod
    def _book(binding, image):
        expires = min(stamp(image['source_at']) + BOOK_AGE, stamp(binding['scheduled_start']),
                      stamp(binding['terms_valid_until']))
        return dict(binding, complete=False, reason=image['reason'],
            levels=image['levels'][binding['native_side']], native_book=image['native_book'],
            source_at=image['source_at'], received_at=image['received_at'],
            valid_until=expires.isoformat(), receipts=[image['receipt']])

    def checkpoint_books(self, bindings, cutoff):
        """Read already received images without changing subscriptions or Dashboard cursors."""
        if not self.allowed() or self.task is None or self.task.done():
            return {}
        at = self.now()
        results = {}
        for cid, binding in bindings.items():
            if binding['venue'] != 'polymarket_us' or binding['reason']:
                continue
            slug = binding['route']
            image = self.images.get(slug)
            identity = _market_identity(binding)
            if (not image or not identity or image['market_identity'] != identity
                    or self.wanted_markets.get(slug) != identity):
                continue
            book = self._book(binding, image)
            if stamp(image['received_at']) <= at <= cutoff < stamp(book['valid_until']):
                results[cid] = book
        return results

    async def _run(self):
        now = asyncio.get_running_loop().time
        failures = 0
        try:
            try:
                credential = self.credentials()
            except RuntimeError:
                self.backoff_until = now() + 900
                return
            while self.wanted and self.allowed() and self.may_subscribe():
                if self.backoff_until > now():
                    await asyncio.sleep(self.backoff_until - now())
                if not self.wanted or not self.allowed() or not self.may_subscribe():
                    break
                socket = None
                try:
                    socket = await self.transport(credential)
                    await self._read_connection(socket, credential)
                except Exception:
                    # Never log connection, signature, or book message text.
                    failures += 1
                    self.backoff_until = now() + min(60, 2 ** min(failures, 6))
                finally:
                    self._lose_images()
                    if socket is not None:
                        with suppress(Exception):
                            await socket.close()
        finally:
            self.incoming.set()

    async def _read_connection(self, socket, credential):
        subscribed, request = {}, None
        while self.wanted and self.allowed():
            if self.wanted_markets != subscribed and self.may_subscribe():
                self._lose_images()
                if request:
                    async with asyncio.timeout(2):
                        await socket.send(json.dumps({'unsubscribe': {'requestId': request}}))
                        while True:
                            _, data = await self._frame(socket, credential)
                            if data.get('requestId') == request and data.get('unsubscribed') is True:
                                break
                subscribed = self.wanted_markets
                if not subscribed or not self.allowed() or not self.may_subscribe():
                    break
                request = str(uuid4())
                requested_at = self.now().isoformat()
                command = subscription(sorted(subscribed), request, debounced=True)
                async with asyncio.timeout(2):
                    await socket.send(json.dumps(command))
            if request is None:
                break
            try:
                async with asyncio.timeout(.25):
                    raw, data = await self._frame(socket, credential)
            except TimeoutError:
                continue
            if data.get('requestId') != request:
                continue
            if 'error' in data:
                raise ValueError('polymarket_us_dashboard_subscription_failed')
            if (data.get('subscriptionType') != 'SUBSCRIPTION_TYPE_MARKET_DATA'
                    or set(data) != {'requestId', 'subscriptionType', 'marketData'}):
                continue
            book = data['marketData']
            if not isinstance(book, dict) or book.get('marketSlug') not in subscribed:
                continue
            slug = book['marketSlug']
            if subscribed[slug] == self.wanted_markets.get(slug):
                self._image(book, raw, requested_at, market_identity=subscribed[slug],
                            subscription_id=request)

    @staticmethod
    async def _frame(socket, credential):
        raw = await socket.recv()
        raw = raw.encode() if isinstance(raw, str) else raw
        credential.check(raw)
        return raw, pmus.decode(raw)

    def _image(self, book, raw, requested_at, *, market_identity=None, subscription_id=None):
        slug = book['marketSlug']
        received = self.now().isoformat()
        try:
            source = book['transactTime']
            state = pmus.state(book['state']).value
            order = exact_time(source), state in ('suspended', 'closed')
            prior = self.high_water.get(slug)
            # A lifecycle update may share the last open image's clock. Only
            # the closed state can advance the watermark at that timestamp.
            if order[0] > exact_time(received) or (prior is not None and order <= prior):
                return
            if state == 'active':
                levels, original = polymarket_ladders(book)
                reason = None
            elif state in ('suspended', 'closed'):
                reason = 'native_market_halted'
                levels, original = dict(Long=[], Short=[]), dict(bids=[], offers=[])
            else:
                return
        except ERRORS:
            return
        self.high_water[slug] = order
        self.images[slug] = dict(source_order=order, source_at=source, received_at=received,
            market_identity=market_identity,
            reason=reason, levels=levels, native_book=dict(marketSlug=slug, state=book['state'],
                transactTime=source, **original), receipt=dict(source_url=WS_URL, market_slug=slug,
                source=PMUS_STREAM, sha256=sha256(raw).hexdigest(), subscription_id=subscription_id,
                runtime_id=self.runtime_id, requested_at=requested_at, received_at=received))
        self.incoming.set()
