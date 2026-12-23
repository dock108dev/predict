"""Coordinate the collector's retail Polymarket US GETs on one event loop."""
import asyncio
from collections import Counter, deque
from contextlib import asynccontextmanager, contextmanager, nullcontext
from datetime import timedelta
from email.utils import parsedate_to_datetime
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from app.diagnostics import failure
from app.storage.store import stamp

# The collector has 10,000 requests per source per hour. Smooth starts across
# the hour, allowing a catalog turn of three spaced family reads. Never
# accumulate unused turns for a burst after an outage or a quiet period.
# This is local pacing, not an estimate of the exchange's enforced threshold.
# https://docs.polymarket.us/api-reference/rate-limits
START_INTERVAL = .12
TURN_SECONDS = 1.01
SUSTAINED_INTERVAL = 3600 / 10_000
BOOK_INTERVAL = .5
# A successful request after Retry-After does not show that the old *rate*
# is sustainable. Ease back one step per quiet interval. Never probe or
# retry a study observation to find a rate limit.
RECOVERY_GAPS = (START_INTERVAL, .51, 1.01)
# Local recovery policy for book-only refusals. A six-book fallback turn
# can still trigger another refusal at one start per second.
BOOK_LIMITS = (0, 5, 4)
BOOK_WINDOW = 10.1
QUIET = timedelta(minutes=10)
BOOK_RAMP = timedelta(seconds=45)


class NotDispatched(Exception):
    """Admission expired while HTTPX prepared the request."""


async def _before_transport(request):
    # This is the final HTTPX request hook. Do not suspend between this
    # check and entry into the transport.
    if start := request.extensions.pop('pmus_start', None):
        start()


class Dispatch:
    def __init__(self, path=None):
        self.path = path
        self.ordinary = asyncio.Lock()
        self.start = asyncio.Lock()
        self.ready = asyncio.Event()
        self.ready.set()
        self.ordinary_book = asyncio.Lock()
        self.book = asyncio.Lock()
        self.books = deque(maxlen=max(BOOK_LIMITS))
        self.starts = deque(maxlen=3)
        self.last = self.next_average = float('-inf')
        self.cooldown = None
        self.counts = Counter()
        self.backoff = 0
        if path is not None:
            try:
                saved = json.loads(path.read_text())
                stamp(saved['until'])
                stamp(saved['received_at'])
                level = saved.get('level', 1)
                if not isinstance(level, int) or level not in range(1, len(RECOVERY_GAPS)):
                    raise ValueError('Invalid Polymarket recovery level')
                self.backoff = min(60, max(1, int(saved['backoff_seconds'])))
                self.cooldown = saved
            except FileNotFoundError:
                pass
            except (ValueError, TypeError, KeyError, AttributeError, OSError, OverflowError) as error:
                failure(__name__, 'pmus_load_cooldown', error)
                self.counts['recovery_failed'] += 1

    @asynccontextmanager
    async def turn(self, study, *, book=False):
        # Limit ordinary readers queued ahead of the serial study reader
        # to one at each gate. Hold neither gate during network I/O.
        ordinary, gate = (self.ordinary_book, self.book) if book else (self.ordinary, self.start)
        async with nullcontext() if study else ordinary:
            async with gate:
                if not book:
                    await self.ready.wait()
                yield

    @contextmanager
    def outbound(self, client, check, record):
        """Keep the next turn behind HTTP setup, never behind a slow response."""
        hooks = client.event_hooks['request']
        if _before_transport not in hooks:
            hooks.append(_before_transport)
        self.ready.clear()
        pending = None
        started = False

        def finish():
            nonlocal pending
            pending = None
            try:
                record()
            finally:
                self.ready.set()

        def start():
            nonlocal pending, started
            check()
            started = True
            # Include synchronous transport startup in the pacing clock.
            # The next loop turn runs even while response I/O is outstanding.
            pending = asyncio.get_running_loop().call_soon(finish)

        try:
            yield {'pmus_start': start}
        finally:
            if pending is not None:
                # A synchronous response (or failure) beat the callback.
                pending.cancel()
                finish()
            elif not started:
                self.ready.set()

    def _level(self, at):
        if not self.cooldown:
            return 0
        elapsed = at - stamp(self.cooldown['until'])
        return max(0, self.cooldown.get('level', 1) - max(0, elapsed // QUIET))

    def _shared(self):
        # Receipts saved before endpoint pacing only have the original endpoint.
        return bool(self.cooldown and (self.cooldown.get('shared') or self.cooldown.get('endpoint') != 'book'))

    def book_limit(self, at):
        level = self._level(at)
        if self._shared():
            # Use both limits only when books still failed at maximum shared pacing.
            return BOOK_LIMITS[1] if self.cooldown.get('mixed') and level == 2 else 0
        return BOOK_LIMITS[level]

    def next_book(self, at):
        limit = self.book_limit(at)
        if not limit or not self.books:
            return float('-inf')
        due = float('-inf') if self._shared() else self.books[-1] + TURN_SECONDS
        if not self._shared() and limit == BOOK_LIMITS[1] and self.cooldown.get('level') == 2:
            # On the four-to-five transition, spread starts across the old
            # window first. Ease toward the new spacing across the observed 45-second cluster.
            elapsed = at - stamp(self.cooldown['until']) - QUIET
            if len(self.books) >= limit - 1:
                progress = min(1., elapsed / BOOK_RAMP)
                # Four gaps between five starts. Permit uneven arrivals
                # inside that span instead of slowing every individual read.
                span = BOOK_WINDOW * (1 - progress / limit)
                due = max(due, self.books[1 - limit] + span)
        if len(self.books) >= limit:
            due = max(due, self.books[-limit] + BOOK_WINDOW)
        return due

    def next_start(self, at):
        # Allow one catalog turn of slack in the sustained budget. The
        # existing per-source request/byte reservation remains authoritative.
        gap = RECOVERY_GAPS[self._level(at)] if self._shared() else START_INTERVAL
        self.counts['book_window_limit'] = self.book_limit(at)
        self.counts['min_gap_ms'] = round(1000 * gap)
        due = max(self.last + gap, self.next_average - 2 * SUSTAINED_INTERVAL)
        if len(self.starts) == self.starts.maxlen:
            due = max(due, self.starts[0] + TURN_SECONDS)
        return due

    def sent(self, consumer, endpoint):
        self.last = asyncio.get_running_loop().time()
        self.next_average = max(self.next_average, self.last) + SUSTAINED_INTERVAL
        self.starts.append(self.last)
        if endpoint == 'book':
            self.books.append(self.last)
        self.counts[f'{consumer}_{endpoint}_sent'] += 1

    def accepted(self, sent):
        # An earlier, slow success cannot reset backoff for a later refusal.
        if not self.cooldown or sent >= stamp(self.cooldown['until']):
            self.backoff = 0

    def refused(self, retry, at, *, sent, consumer, endpoint, receipt_id):
        self.counts[f'{consumer}_{endpoint}_429'] += 1
        previous = stamp(self.cooldown['until']) if self.cooldown else None
        level = self._level(sent)
        # A single successful quiet interval relaxes the gap. Retain the
        # evidence that listings were affected for the full recovery horizon.
        shared = endpoint != 'book' or (self._shared() and sent - previous < 2 * QUIET)
        mixed = bool(shared and level == 2 and
                     (self.cooldown.get('mixed') or (endpoint == 'book' and sent >= previous)))
        if not previous or sent >= previous:
            self.backoff = min(60, max(1, self.backoff * 2))
            level = min(len(RECOVERY_GAPS) - 1, level + 1)
        floor = at + timedelta(seconds=max(1, self.backoff))
        try:
            until = at + timedelta(seconds=int(retry))
        except (ValueError, TypeError, OverflowError):
            try:
                until = parsedate_to_datetime(retry)
                if until.utcoffset() is None:
                    until = floor
            except (ValueError, TypeError, OverflowError):
                until = floor
        until = max(until, floor)
        if previous and previous >= until:
            # A shorter, overlapping listing refusal is still evidence of
            # shared pressure. Preserve the original pause and its receipt.
            if shared and not self._shared():
                self.cooldown = dict(self.cooldown, shared=True)
                self._save()
            return previous
        self.cooldown = dict(consumer=consumer, endpoint=endpoint, receipt_id=receipt_id,
            requested_at=sent.isoformat(), received_at=at.isoformat(), status=429,
            retry_after=retry[:128] if retry else None, until=until.isoformat(),
            backoff_seconds=self.backoff, level=level, shared=shared, mixed=mixed)
        self._save()
        return until

    def _save(self):
        if self.path is not None:
            # One small atomic replacement per extended pause. Never persist
            # response bodies, account identifiers, URLs or request headers.
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with NamedTemporaryFile(dir=self.path.parent, mode='w', delete=False) as out:
                    json.dump(self.cooldown, out)
                Path(out.name).replace(self.path)
            except OSError as error:
                failure(__name__, 'pmus_save_cooldown', error)
