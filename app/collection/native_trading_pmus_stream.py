"""Read-only Retail market images for the Dashboard's selected Polymarket US books."""

import asyncio
import json
from contextlib import suppress
from datetime import timedelta
from hashlib import sha256
from uuid import uuid4

from app.adapters import polymarket_us as pmus
from app.adapters.polymarket_us_stream import AuthenticatedTransport, MARKETS_PER_SUBSCRIPTION, WS_URL, subscription
from app.comparison import main_first
from app.comparison.source_clock import NATIVE_BOOK_MAX_AGE_SECONDS, exchange_expiry
from app.comparison.native_observation import PMUS_STREAM, confirmed_after_lane_interruption, terms_revision
from app.storage.store import exact_time, stamp

from .native_receipt_audit import physical
from .native_experiment_depth import ERRORS, polymarket_ladders
from .venue_access import load_credentials

MAX_SLUGS = MARKETS_PER_SUBSCRIPTION
INITIAL_IMAGE_WAIT = .5
INITIAL_SUBSCRIPTION_IMAGE_SECONDS = 16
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


def subscriptions(bindings, *, at, references, reference_mains=(), subscribed=()):
    """Keep proven venue prices available independently of a fair reference."""
    markets = {}
    for cid, binding in bindings.items():
        if binding['reason']:
            continue
        start = stamp(binding['scheduled_start'])
        if start <= at:
            continue
        key = start, binding['event_id'], binding['route']
        markets.setdefault(key, {})[cid] = binding

    ranked, distant = [], []
    for key, sides in markets.items():
        main = any(cid in reference_mains or _main(binding) for cid, binding in sides.items())
        referenced = any(references.get(cid) and references[cid] > at for cid in sides)
        if key[0] <= at + PRIORITY_WINDOW:
            # Keep the subscription stable when a reference expires.
            # A new reference can then use a still-current native image.
            if referenced or main or main_first.CLOSE < key[0] - at <= main_first.OPEN["main"]:
                ranked.append((not referenced, not main, key))
        elif main:
            distant.append(key)
    if ranked:
        # Stable round-robin within each priority tier. Both sides of a
        # market stay together and a wide event cannot crowd out its peers.
        positions = {}
        ordered = []
        for cold, alternate, key in sorted(ranked):
            group = cold, alternate, key[:2]
            position = positions.get(group, 0)
            positions[group] = position + 1
            ordered.append((cold, alternate, position, key))
        # The exchange limit is per subscription, not per socket. Keep
        # the entire open slate and use spare space for upcoming games.
        active, upcoming = [], []
        for *_, key in sorted(ordered):
            if main_first.CLOSE < key[0] - at <= main_first.OPEN["main"]:
                active.append(key)
            else:
                upcoming.append(key)
        # A sportsbook reference can expire or move without changing the
        # exchange contract. Retain still-matched future subscriptions while
        # all open strikes are covered. New active markets always join.
        if active and subscribed:
            retained = [key for key in markets if key[2] in subscribed
                        and main_first.OPEN["main"] < key[0] - at <= PRIORITY_WINDOW]
            if len(active) + len(retained) == len(subscribed) and all(key[2] in subscribed for key in active):
                upcoming = sorted(retained)
        selected = active + upcoming[:max(0, MAX_SLUGS - len(active))]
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
    def __init__(self, *, now, allowed, credentials=None, transport=None,
                 receipt_observer=None, progress=None, initial_image_seconds=INITIAL_SUBSCRIPTION_IMAGE_SECONDS):
        self.now, self.allowed = now, allowed
        self.credentials = credentials or (lambda: load_credentials(['polymarket_us'])['polymarket_us'])
        self.transport = transport or (lambda credential: AuthenticatedTransport(
            credential.signer, allow_connection=True)())
        self.receipt_observer = receipt_observer
        self.progress = progress if progress is not None else {}
        self.initial_image_seconds = initial_image_seconds
        self.progress["threshold_seconds"] = initial_image_seconds
        self.wanted = frozenset()
        self.open_slugs = frozenset()
        self.wanted_markets = {}
        self.images = {}
        self.withdrawals = {}
        self.runtime_id = uuid4().hex
        self.full_gap_at = None
        self.gaps = {}
        self.pending_gaps = set()
        self.gap_signal = asyncio.Event()
        self.high_water = {}
        self.offered = {}
        self.incoming = asyncio.Event()
        self.task = None
        self.backoff_until = 0

    def _lose_images(self, group=None):
        at = self.now()
        # Losing the connection invalidates every prior subscription.
        # Replacing one request on the same socket invalidates only its IDs.
        if group is None:
            if self.images:
                self.full_gap_at = at
            group = tuple(self.images)
        for slug in group:
            image = self.images.pop(slug, None)
            if image and (subscription := image['receipt'].get('subscription_id')):
                self.gaps.setdefault(subscription, at)
                self.pending_gaps.add(subscription)
            for side in ('Long', 'Short'):
                self._retire(self.withdrawals.pop((slug, side), None), 'stream_subscription_ended')
            self._retire(image, 'stream_subscription_ended')
        if self.pending_gaps:
            self.gap_signal.set()

    async def close(self):
        self.wanted = frozenset()
        self.open_slugs = frozenset()
        self.wanted_markets = {}
        self._lose_images()
        task, self.task = self.task, None
        if task:
            task.cancel()
            # Collect the transport's cancellation without swallowing a
            # concurrent cancellation of the caller by its owning task group.
            result, = await asyncio.gather(task, return_exceptions=True)
            if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError):
                raise result

    def matches_scope(self, bindings):
        return self.wanted_markets.items() == {
            (binding['route'], _market_identity(binding)) for binding in bindings.values()
        }

    def covers(self, binding, *, through=None):
        image = self.images.get(binding['route'])
        identity = _market_identity(binding)
        return (image is not None and identity is not None
                and self.wanted_markets.get(binding['route']) == identity
                and image['market_identity'] in (None, identity)
                and (through is None or bool(image.get('reason')) or
                     binding.get('terms_valid_until') is not None
                     and exchange_expiry(binding, stamp(image['source_at']) + BOOK_AGE) > through))

    def accepts(self, book):
        proof = book['receipts'][0]
        image = self.images.get(proof['market_slug'])
        return bool(image and proof['runtime_id'] == self.runtime_id
                    and image['receipt']['subscription_id'] == proof['subscription_id']
                    and self.covers(book))

    def release_removal(self, book):
        # A new removal can arrive while SQL decides the previous one.
        proof = book['receipts'][0]
        key = proof['market_slug'], book['native_side']
        removal = self.withdrawals.get(key)
        if removal and removal['receipt'] == proof:
            del self.withdrawals[key]

    def acknowledge(self, observations):
        for cid, book in observations.items():
            proofs = book.get('receipts') or ()
            if proofs and proofs[0].get('source') == PMUS_STREAM:
                proof = proofs[0]
                self.offered[cid] = self._cursor(proof, book)
                self.release_removal(book)
                current = self.images.get(proof['market_slug'])
                if current and current['receipt'] == proof:
                    current['acknowledged'] = True

    @staticmethod
    def _cursor(proof, book):
        return (proof['subscription_id'], proof['sha256'], terms_revision(book),
                book.get('lifecycle_valid_until'))

    async def read(self, bindings, cutoff, *, new_only=False, acknowledge=True):
        if not self.allowed():
            await self.close()
            return {}
        bindings = {cid: binding for cid, binding in bindings.items()
                    if binding['venue'] == 'polymarket_us' and not binding['reason']}
        markets = {}
        for binding in bindings.values():
            if identity := _market_identity(binding):
                markets.setdefault(binding['route'], set()).add(identity)
        slugs = frozenset(slug for slug, identities in markets.items() if len(identities) == 1)
        if not slugs:
            await self.close()
            self.progress.update(state="quiet", reason="no_stream_subscriptions", next_due_at=None)
            return {}
        self.high_water = {slug: value for slug, value in self.high_water.items() if slug in slugs}
        self.offered = {cid: value for cid, value in self.offered.items() if cid in bindings}
        self.wanted = slugs
        at = self.now()
        self.open_slugs = frozenset(
            b['route'] for b in bindings.values()
            if main_first.CLOSE < stamp(b['scheduled_start']) - at <= main_first.OPEN['main']
        )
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
                    while not self.task.done() and any(
                            slug not in self.images
                            or self.images[slug]['market_identity'] not in (None, self.wanted_markets[slug])
                            for slug in slugs):
                        self.incoming.clear()
                        await self.incoming.wait()
        result = self.ready(bindings, cutoff, new_only=new_only)
        if new_only and acknowledge:
            self.acknowledge(result)
        return result

    def ready(self, bindings, cutoff, *, new_only):
        """Snapshot the current subscription without waiting or retargeting it."""
        if not self.allowed():
            return {}
        at = self.now()
        result = {}
        for cid, binding in bindings.items():
            if not self.covers(binding):
                continue
            image = self.images[binding['route']]
            if new_only:
                image = self.withdrawals.get((binding['route'], binding['native_side']), image)
            proof = image['receipt']
            if new_only and self.offered.get(cid) == self._cursor(proof, binding):
                continue
            # A continuous publisher can sample the socket at the current
            # instant. A bounded read must still respect its original cutoff.
            if (cutoff is not None and at > cutoff or stamp(image['received_at']) > at
                    or stamp(binding['scheduled_start']) <= at):
                continue
            result[cid] = self._book(binding, image, dashboard=True)
        return result

    @staticmethod
    def _book(binding, image, *, dashboard=False):
        expires = exchange_expiry(binding, stamp(image['source_at']) + BOOK_AGE)
        if not binding.get('terms_valid_until'):
            expires = min(expires, stamp(image['received_at']))
        levels = image['levels'][binding['native_side']]
        return dict(binding, complete=dashboard and not levels and not image['reason'], reason=image['reason'],
            levels=levels, native_book=image['native_book'],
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
                self.progress.update(state="backoff", reason="stream_credentials_unavailable",
                                     retry_at=(self.now() + timedelta(seconds=900)).isoformat())
                return
            while self.wanted and self.allowed():
                if self.backoff_until > now():
                    await asyncio.sleep(self.backoff_until - now())
                if not self.wanted or not self.allowed():
                    break
                socket = None
                try:
                    at = self.now().isoformat()
                    self.progress.update(last_attempt_at=at, next_due_at=None)
                    if not confirmed_after_lane_interruption(self.progress):
                        self.progress.update(state="recovering", recovery_started_at=at)
                    socket = await self.transport(credential)
                    await self._read_connection(socket, credential)
                except Exception:
                    # Never log connection, signature, or book message text.
                    if self.images:
                        failures = 0
                    failures += 1
                    delay = min(60, 2 ** min(failures, 6))
                    self.backoff_until = now() + delay
                    at = self.now()
                    if confirmed_after_lane_interruption(self.progress):
                        self.progress["interrupted_through"] = at.isoformat()
                    self.progress.update(state="failed" if failures >= 5 else "backoff",
                        reason="stream_continuity_lost", stage="continuity",
                        retry_at=(at + timedelta(seconds=delay)).isoformat(),
                        recovery_count=failures)
                finally:
                    self._lose_images()
                    if socket is not None:
                        with suppress(Exception):
                            await socket.close()
        finally:
            self.incoming.set()

    async def _read_connection(self, socket, credential):
        subscribed, requests = {}, {}
        connection_id = uuid4().hex
        def route(raw, data):
            request = data.get('requestId')
            if not isinstance(request, str) or request not in requests:
                return
            group, requested_at, _ = requests[request]
            self.progress["last_response_at"] = self.now().isoformat()
            if 'error' in data:
                raise ValueError('polymarket_us_dashboard_subscription_failed')
            if (data.get('subscriptionType') != 'SUBSCRIPTION_TYPE_MARKET_DATA'
                    or set(data) != {'requestId', 'subscriptionType', 'marketData'}):
                return
            book = data['marketData']
            if not isinstance(book, dict) or book.get('marketSlug') not in group:
                return
            slug = book['marketSlug']
            if subscribed[slug] == self.wanted_markets.get(slug):
                self._image(book, raw, requested_at, market_identity=subscribed[slug],
                            subscription_id=request, connection_id=connection_id)

        while self.wanted and self.allowed():
            if self.wanted_markets != subscribed:
                desired = self.wanted_markets
                for request, (group, _, _) in list(requests.items()):
                    if all(subscribed[slug] == desired.get(slug) for slug in group):
                        continue
                    self._lose_images(group)
                    del requests[request]
                    for slug in group:
                        del subscribed[slug]
                    async with asyncio.timeout(2):
                        await socket.send(json.dumps({'unsubscribe': {'requestId': request}}))
                        while True:
                            raw, data = await self._frame(socket, credential, connection_id=connection_id)
                            if data.get('requestId') == request and data.get('unsubscribed') is True:
                                break
                            # Unrelated requests stay live during the acknowledgement.
                            route(raw, data)
                # Never mix an open game with upcoming discovery in a new
                # request. An addition leaves existing groups untouched.
                missing = desired.keys() - subscribed.keys()
                for cohort in (missing & self.open_slugs, missing - self.open_slugs):
                    slugs = sorted(cohort)
                    for start in range(0, len(slugs), MAX_SLUGS):
                        if not self.allowed() or desired != self.wanted_markets:
                            break
                        group = slugs[start:start + MAX_SLUGS]
                        request = str(uuid4())
                        requested_at = self.now().isoformat()
                        command = subscription(group, request, debounced=True)
                        async with asyncio.timeout(2):
                            await socket.send(json.dumps(command))
                        subscribed.update((slug, desired[slug]) for slug in group)
                        due = self.now() + timedelta(seconds=self.initial_image_seconds)
                        requests[request] = (frozenset(group), requested_at, due)
                        self.progress.update(next_due_at=due.isoformat(), last_attempt_at=requested_at)
                        if self.progress.get("state") != "recovering":
                            self.progress.update(state="running", reason="awaiting_initial_stream_image")
                self.progress.update(subscriptions=len(requests), subscribed_markets=len(subscribed))
                if subscribed != self.wanted_markets:
                    continue
            # Each group keeps its own initial deadline through additions.
            # Partially imaged groups keep their normal HTTP fallback.
            if any(self.now() >= due and group.isdisjoint(self.images)
                   for group, _, due in requests.values()):
                raise TimeoutError("stream_initial_image_overdue")
            try:
                async with asyncio.timeout(.25):
                    raw, data = await self._frame(socket, credential, connection_id=connection_id)
            except TimeoutError:
                continue
            route(raw, data)

    async def _frame(self, socket, credential, *, connection_id=None, subscription_id=None, requested_at=None):
        raw = await socket.recv()
        raw = raw.encode() if isinstance(raw, str) else raw
        try:
            credential.check(raw)
            return raw, pmus.decode(raw)
        except ERRORS:
            self._note_image(self._proof(raw, requested_at, subscription_id, connection_id),
                             reason='invalid_response')
            raise

    def _proof(self, raw, requested_at, subscription_id, connection_id, *, slug=None, received=None):
        return dict(source_url=WS_URL, market_slug=slug, source=PMUS_STREAM,
                    sha256=sha256(raw).hexdigest(), subscription_id=subscription_id,
                    connection_id=connection_id, receipt_id=f'polymarket_us:{uuid4().hex}',
                    runtime_id=self.runtime_id, requested_at=requested_at,
                    received_at=received or self.now().isoformat())

    def _note_image(self, proof, *, reason=None):
        if self.receipt_observer is not None:
            self.receipt_observer(physical('polymarket_us', proof, reason=reason, market=proof.get('market_slug')))

    def _retire(self, image, reason):
        # A publication can still be in flight. Its committed outcome takes
        # precedence over this last local observation of the stream frame.
        if (not image or not self.receipt_observer or image.get('reason')
                or image.get('acknowledged') or image.get('retired')):
            return
        image['retired'] = True
        proof = image['receipt']
        row = physical('polymarket_us', proof, market=proof['market_slug'])
        row['pending_owner'] = None
        disposition = 'superseded' if reason == 'stream_image_superseded' else 'interrupted'
        for item in row['items']:
            item.update(disposition=disposition, reason=reason)
            if identity := image.get('market_identity'):
                event, market, long, short = identity
                item.update(game_id=event, destinations=[
                    dict(kind='offer', market_id=market, side=side, outcome_id=outcome,
                         disposition=disposition, reason=reason)
                    for side, outcome in (('Long', long), ('Short', short))
                ])
        self.receipt_observer(row)

    def _image(self, book, raw, requested_at, *, market_identity=None, subscription_id=None, connection_id=None):
        slug = book['marketSlug']
        received = self.now().isoformat()
        proof = self._proof(raw, requested_at, subscription_id, connection_id, slug=slug, received=received)
        try:
            source = book['transactTime']
            state = pmus.state(book['state']).value
            order = exact_time(source), state in ('suspended', 'closed')
            prior = self.high_water.get(slug)
            # Only a new subscription can reconfirm the same complete image.
            # A halt can advance past an open image with the same clock.
            reimage = (prior is not None and order == prior[0] and subscription_id
                       and subscription_id != prior[1] and slug not in self.images)
            if order[0] > exact_time(received):
                raise ValueError('native_stream_future_source_clock')
            if prior is not None and order <= prior[0] and not reimage:
                self._note_image(proof, reason='stream_image_already_seen')
                return
            if state == 'active':
                levels, original = polymarket_ladders(book)
                if reimage and (market_identity, levels) != prior[2:]:
                    # A different full book at the old source tick is not
                    # an ordered recovery, even on a new subscription.
                    self._note_image(proof, reason='stream_image_conflict')
                    return
                reason = None
            elif state in ('suspended', 'closed'):
                reason = 'native_market_halted'
                levels, original = dict(Long=[], Short=[]), dict(bids=[], offers=[])
            else:
                self._note_image(proof, reason='native_market_open_unverified')
                return
        except ERRORS:
            self._note_image(proof, reason='native_book_invalid')
            if subscription_id is not None:
                # An invalid image on the owned subscription breaks trust in
                # its book. The connection loop revokes and reimages it.
                raise
            return
        self.high_water[slug] = order, subscription_id, market_identity, levels
        previous = self.images.get(slug)
        if previous:
            self._retire(previous, 'stream_image_superseded')
        self.images[slug] = dict(source_order=order, source_at=source, received_at=received,
            market_identity=market_identity,
            reason=reason, levels=levels, native_book=dict(marketSlug=slug, state=book['state'],
                transactTime=source, **original), receipt=proof)
        # If an ask disappears and re-enters between writer turns, send
        # the withdrawal first. Keep at most one removal per subscribed
        # side. A more recent removal supersedes an older unseen one.
        for side in ('Long', 'Short'):
            # An independent REST quote can be current even on the first
            # image or between empty images. Keep the latest empty side
            # unless a halt still awaits publication with no intervening ask.
            key = slug, side
            pending = self.withdrawals.get(key)
            if reason or (not levels[side] and (not pending or not pending['reason']
                                                 or previous and previous['levels'][side])):
                self.withdrawals[key] = self.images[slug]
        self.progress.update(last_accepted_at=received, next_due_at=None)
        self._note_image(proof, reason=reason)
        self.incoming.set()
