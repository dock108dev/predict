"""Collector-owned availability reads. Dedicated requests, shared venue guards."""
import asyncio
from concurrent.futures import ProcessPoolExecutor
from datetime import timedelta
from hashlib import sha256
from math import ceil
from multiprocessing import get_context
from statistics import median
from time import monotonic
from uuid import uuid4

import anyio
import httpx

from app.comparison import main_first, availability_result, availability_sportsbook
from app.comparison.availability_result import unknown
from app.diagnostics import failure
from app.storage import availability_checks as checks, availability_jobs as jobs, verified_paper
from app.storage.availability import VENUES, WINDOW
from app.storage.store import connect, stamp

from . import availability_kalshi, availability_poly, availability_sgo
from .bulk_checkpoint import owned_thread
from .dashboard_pmus import DOCUMENT_BYTES
from .market_capacity import listing_time_left, ordinary_forecast
from .native_experiment_depth import PMUS_CHECKPOINT_REQUEST_INTERVAL, SOURCE_WINDOW_SECONDS, ReadWaiter, budget_fits, request_endpoint
from .pmus_dispatch import TURN_SECONDS
from .shutdown import cancel_and_join

READERS = {'kalshi': availability_kalshi.read_book, 'polymarket_us': availability_poly.read_book}


class Refused(Exception):
    pass


def _ordinary_reserve(window, budget, slots, now, limit, *, evidence=None, protect_listing=False, markets=False):
    """Protect the remaining ordinary readers even under sustained study load."""
    # One serial verifier shares the pool. Hold the other slots' share for
    # the remaining fraction of the hour. Ordinary traffic has no such cap.
    if not window or window['until'] <= now:
        window = dict(until=now+SOURCE_WINDOW_SECONDS, requests=0, bytes=0, reserved=0)
    remaining = (window['until'] - now) / SOURCE_WINDOW_SECONDS
    fraction = remaining * (slots - 1) / slots
    requests = max(1, ceil(budget['request_limit'] * fraction))
    size = max(DOCUMENT_BYTES, ceil(budget['byte_limit'] * fraction))
    if markets:
        forecast, volume = ordinary_forecast(window, now, SOURCE_WINDOW_SECONDS)
        requests, size = max(requests, forecast), max(size, volume)
    if markets and evidence is not None:
        evidence.update(ordinary_requests=requests, ordinary_bytes=size)
    if protect_listing:
        requests += 1
        size += DOCUMENT_BYTES
    return budget_fits(window, budget, limit, now, requests=requests, size=size, evidence=evidence)


def _ordinary_waiting(native, venue):
    return any(item['venue'] == venue and 'requested_at' not in item
               and not task.done() and not task.cancelling()
               for task, item in native.attempts.items())


def capacity_snapshot(native):
    """Copy reader state on the owning loop. SQL may refuse but cannot spend it."""
    budget = getattr(native, 'ordinary_budget', None)
    if not budget:
        return {venue: dict(blocked='provider_budget_unavailable') for venue in VENUES}
    now, at = asyncio.get_running_loop().time(), native.now()
    snapshot = {}
    for venue in VENUES:
        window = budget['usage'].get(venue)
        if window and window['until'] <= now:
            window = None
        estimate = {}
        fits = _ordinary_reserve(window, budget, native.concurrency, now, 512 * 1024,
                                 protect_listing=True, markets=True, evidence=estimate)
        requests = budget['request_limit'] - (window or {}).get('requests', 0)
        delay = (native.blocked_until.get(venue, at) - at).total_seconds()
        # A refusal after enrollment consumes this economic comparison.
        # Leave it queued instead when dispatch is already known to yield.
        blocked = None
        if _ordinary_waiting(native, venue) or native.semaphores[venue].locked():
            blocked = 'ordinary_collection_due'
        elif delay > 0 and (venue != 'polymarket_us' or not native.pmus.cooldown
                           or delay + PMUS_CHECKPOINT_REQUEST_INTERVAL > WINDOW.total_seconds() / 2):
            blocked = 'local_cooldown'
        if venue == 'polymarket_us':
            delay = max(delay, native.pmus.next_book(at) - now, native.pmus.next_start(at) - now,
                        native.last_study_dispatch + PMUS_CHECKPOINT_REQUEST_INTERVAL - now)
        # Do not make an obsolete latency estimate a permanent refusal.
        service = [seconds for end, seconds in (window or {}).get('study_seconds', ())
                   if now - end < WINDOW.total_seconds()]
        snapshot[venue] = dict(requests=max(0, requests-estimate['ordinary_requests']) if fits else 0,
                               blocked=blocked, delay=max(0., delay), service=median(service) if service else 0.)
    return snapshot


class DirectReads:
    """Never join an in-flight read. Recheck controls at both outbound boundaries."""
    def __init__(self, native, db, job):
        self.native = native
        self.job = job
        self.db = db
        self.requests = []
        self.stage = None
        self.cooldown = None
        self.budget_stop = {}
        self.forecast = {}
        self.markets = bool(job.get('original', {}).get('markets'))
        self.consumer = 'paper_execution' if job.get('paper_execution') else 'availability'

    async def _allowed(self):
        if self.job.get('paper_execution'):
            return await owned_thread(verified_paper.allowed, self.db, self.job)
        return await owned_thread(jobs.allowed, self.db, self.job, dispatch=True)

    def _blocked(self):
        venue = self.job['venue']
        self.cooldown = self.native.cooldown_origins.get(venue)
        raise Refused('local_cooldown')

    async def get(self, url, *, needs_listing=False, protect_listing=False):
        native, venue = self.native, self.job['venue']
        pmus = venue == 'polymarket_us'
        self.stage = request_endpoint(url, venue)
        until = min(self.job['deadline'], self.job['committed_at'] + WINDOW)
        if pmus and needs_listing and self.stage == 'book':
            # A book alone cannot establish availability. The listing cannot
            # start sooner than this after the book, even with zero latency.
            # Only bound the first start. The result still has all five seconds.
            until -= timedelta(seconds=PMUS_CHECKPOINT_REQUEST_INTERVAL)
        budget = native.ordinary_budget
        if budget is None:
            raise Refused('provider_budget_unavailable')
        if pmus and self.stage == 'book' and native.pmus.cooldown:
            # A new observation can arrive just before an existing pause ends.
            # Leave at least half the window for the two reads and persistence.
            # Never wait to retry a refused GET or its already-committed peers.
            resume = native.blocked_until.get(venue)
            if (resume and resume <= until - WINDOW / 2
                    and stamp(native.pmus.cooldown['received_at']) <= self.job['committed_at']):
                delay = (resume - native.now()).total_seconds()
                if delay > 0:
                    native.pmus.counts['availability_pause_waits'] += 1
                    await asyncio.sleep(delay)
        loop = asyncio.get_running_loop()
        if self.markets and _ordinary_waiting(native, venue):
            raise Refused('ordinary_collection_due')
        waiter = ReadWaiter(asyncio.current_task(), until, False, False, budget)
        async with native._slot(venue, [waiter], endpoint=self.stage,
                                study_check=self._allowed if pmus or self.markets else None,
                                opportunistic=self.markets) as (_, reason, _):
            if reason == 'throttled':
                self._blocked()
            if reason:
                raise Refused(reason)
            if not pmus and not self.markets and (reason := await self._allowed()):
                raise Refused(reason)
            sent = window = None
            limit = DOCUMENT_BYTES if '/events?' in url else 512 * 1024
            client = native.client if native.client is not None else native.clients[venue]
            # Rotation must wait for just this request, not the lifetime
            # of the collector worker that issued it.
            completion = loop.create_future()
            native.active_reads[client].add(completion)
            evidence = dict(url=str(url), consumer=self.consumer,
                            receipt_id=f'{venue}:{uuid4().hex}', endpoint=self.stage)

            def begin():
                nonlocal sent, window
                sent = native.now()
                if native.closed or not native.allowed(venue) or not native.allowed('sportsgameodds'):
                    raise Refused('source_paused')
                if native.blocked_until.get(venue, sent) > sent:
                    self._blocked()
                if self.job.get('paper_execution') and sent <= self.job['committed_at']:
                    raise Refused('execution_pre_decision')
                if sent >= until:
                    raise Refused('cutoff_passed')
                if self.markets and _ordinary_waiting(native, venue):
                    raise Refused('ordinary_collection_due')
                usage = budget['usage'].get(venue)
                if not _ordinary_reserve(usage, budget, native.concurrency, loop.time(), limit,
                                         evidence=self.forecast, markets=self.markets,
                                         protect_listing=protect_listing or (self.markets and self.stage == 'book')):
                    self.budget_stop = self.forecast
                    reset = sent + timedelta(seconds=self.budget_stop['reset_in_seconds'])
                    self.budget_stop.update(checked_at=sent.isoformat(), reset_at=reset.isoformat())
                    raise Refused('provider_budget')
                window, deferred = native._reserve_dashboard_read(venue, limit, budget)
                if deferred:
                    raise Refused('provider_budget')
                if self.markets:
                    evidence['capacity'] = dict(self.forecast)
                window['study_requests'] = window.get('study_requests', 0) + 1
                evidence['requested_at'] = sent.isoformat()
                native.requests[venue] += 1
                self.requests.append(evidence)

            start, size = monotonic(), 0
            try:
                outbound = native._outbound(venue, client, begin, self.consumer, self.stage)
                with anyio.fail_after(native.timeout), outbound as extensions:
                    async with client.stream('GET', url, headers={'Cache-Control': 'no-cache'},
                                             timeout=native.timeout, extensions=extensions) as response:
                        evidence['status'] = response.status_code
                        if response.status_code == 429:
                            retry = response.headers.get('retry-after')
                            now = native.now()
                            native._note_throttle(venue, retry, now, sent=sent, consumer=self.consumer,
                                endpoint=self.stage, receipt_id=evidence['receipt_id'])
                            self.cooldown = native.cooldown_origins.get(venue)
                            evidence.update(retry_after=retry[:128] if retry else None, received_at=now.isoformat())
                            raise Refused('exchange_rate_limited')
                        if response.status_code not in (200, 404):
                            raise Refused('exchange_unavailable')
                        if pmus and response.status_code == 200:
                            native.pmus.accepted(sent)
                        chunks = []
                        async for chunk in response.aiter_bytes():
                            size += len(chunk)
                            if size > limit:
                                raise Refused('response_capacity')
                            chunks.append(chunk)
                        received = native.now()
                        evidence['received_at'] = received.isoformat()
                        body = b''.join(chunks)
                        evidence['sha256'] = sha256(body).hexdigest()
                        # aiter_bytes has already decompressed the body.
                        headers = response.headers.copy()
                        headers.pop('content-encoding', None)
                        headers.pop('content-length', None)
                        return httpx.Response(response.status_code, content=body,
                            headers=headers, request=response.request,
                            extensions=dict(requested_at=sent, received_at=received))
            finally:
                evidence.update(duration_ms=round((monotonic()-start)*1000, 3), bytes=size)
                if 'status' in evidence:
                    evidence.setdefault('received_at', native.now().isoformat())
                native.active_reads[client].discard(completion)
                if not completion.done():
                    completion.set_result(None)
                if window is not None:
                    window['reserved'] -= limit
                    window['bytes'] += size
                    window['study_bytes'] = window.get('study_bytes', 0) + size
                    if self.markets and evidence.get('status') == 200:
                        seconds = (native.now() - sent).total_seconds()
                        if seconds > 0:
                            samples = window.setdefault('study_seconds', [])
                            samples.append((loop.time(), seconds))
                            del samples[:-16]


class _PendingReads:
    """Share only the raw responses for this already-claimed selection.

    Every observation independently validates the exact URL, identity, time,
    terms and source clock. No state survives the group or a failed GET.
    """
    def __init__(self):
        self.request_id = uuid4().hex
        self.responses = {}

    async def get(self, reads, url):
        if url in self.responses:
            response, proof = self.responses[url]
            reads.stage = proof['endpoint']
            reads.requests.append(proof)
            return response
        try:
            response = await reads.get(url, needs_listing=True)
        except Exception:
            self.responses.clear()
            self.request_id = uuid4().hex
            raise
        self.responses[url] = response, reads.requests[-1]
        return response


async def verify(db, native, job):
    if job['venue'] == 'polymarket_us':
        # Freeze membership before the first GET. Paper selections need
        # distinct books, unlike repeated revisions in a non-paper study.
        peers = await owned_thread(jobs.claim_peers, db, job)
        if peers and job.get('paper_policy') in (verified_paper.POLICY, main_first.POLICY) and checks.combined(job):
            await _verify_pair(DirectReads(native, db, job), DirectReads(native, db, peers[0]))
            return
        group = _PendingReads()
        for claimed in (job, *peers):
            await _verify_one(db, native, claimed, group)
    else:
        await _verify_one(db, native, job)


def _peer_timeout(first, peer, pending):
    """At most one book turn plus a response interval. Keep the head's listing feasible."""
    native = first.native
    loop = asyncio.get_running_loop()
    now = native.now()
    # Don't enter a full recovery window or queue a second book ahead of
    # an ordinary reader already waiting for recovery.
    if (native.pmus.ordinary_book.locked() or native.pmus.ordinary.locked()
            or native.pmus.next_book(now) > loop.time() + TURN_SECONDS
            or native.pmus.next_start(now) > loop.time() + PMUS_CHECKPOINT_REQUEST_INTERVAL):
        return 0
    until = min(pending.expires, *(min(r.job['deadline'], r.job['committed_at'] + WINDOW)
                                  for r in (first, peer)))
    remaining = (until - now).total_seconds()
    if not listing_time_left(remaining):
        return 0
    budget = native.ordinary_budget
    if not budget or not _ordinary_reserve(budget['usage'].get(first.job['venue']), budget,
            native.concurrency, loop.time(), 512 * 1024, protect_listing=True, markets=first.markets):
        return 0
    return min(TURN_SECONDS + PMUS_CHECKPOINT_REQUEST_INTERVAL,
               remaining - 2 * PMUS_CHECKPOINT_REQUEST_INTERVAL)


async def _prepare(reads, request_id, *, timeout=None):
    try:
        async with asyncio.timeout(timeout):
            return await availability_poly.prepare_book(
                reads.job['original']['book'], trigger_at=reads.job['committed_at'],
                request_id=request_id, get=lambda url: reads.get(
                    url, needs_listing=True, protect_listing=timeout is not None))
    except TimeoutError as error:
        # The short speculative turn expired before transport. Let the
        # untouched peer take its ordinary place after the head's listing.
        return None if timeout is not None and not reads.requests else error
    except Exception as error:
        return error


async def _verify_pair(first, peer):
    """Two sequential books, then at most one listing for those that need it."""
    waiting = [first, peer]
    try:
        request_id = uuid4().hex
        head = await _prepare(first, request_id)
        other = None
        if isinstance(head, availability_poly.PendingListing):
            if timeout := _peer_timeout(first, peer, head):
                other = await _prepare(peer, request_id, timeout=timeout)
            shared = isinstance(other, availability_poly.PendingListing) and other.url == head.url
            # One physical receipt, with its real ID even on a failed send.
            # The peer never uses a listing requested before its own book.
            count = len(first.requests)
            try:
                listing = await first.get(head.url)
            except Exception as error:
                head = error
                if shared:
                    other = error
                    peer.cooldown, peer.budget_stop = first.cooldown, first.budget_stop
            else:
                head = availability_poly.corroborate(head, listing)
                if shared:
                    other = availability_poly.corroborate(other, listing)
            finally:
                if shared:
                    peer.stage = first.stage
                    peer.requests.extend(first.requests[count:])
        await _finish_checked(first, head)
        waiting.remove(first)
        if other is not None:
            if isinstance(other, availability_poly.PendingListing):
                other = Refused('mismatched_receipt')
            await _finish_checked(peer, other)
            return
    except asyncio.CancelledError:
        for reads in waiting:
            await _interrupt(reads)
        raise
    # Insufficient slack or rejected first book. No earlier response can
    # corroborate this new read, even if the listing URL would be identical.
    await _verify_one(peer.db, peer.native, peer.job, _PendingReads())


def _read_failure(error):
    if isinstance(error, Refused):
        return unknown(str(error))
    if isinstance(error, (TimeoutError, httpx.TimeoutException)):
        return unknown('timeout')
    if isinstance(error, httpx.HTTPError):
        return unknown('transport_error')
    failure(__name__, 'availability_check', error)
    return unknown('verification_error')


async def _verify_one(db, native, job, group=None):
    reads = DirectReads(native, db, job)
    paper = job.get('paper_execution')
    try:
        options = dict(get=reads.get)
        if group is not None:
            options.update(get=lambda url: group.get(reads, url), request_id=group.request_id)
        receipt = job['original']['book']
        if paper:
            # No shared or cached response. Enforce Polymarket's source
            # clock against the latest verified book, not the detection.
            receipt = verified_paper.decision_book(job)
            if not receipt:
                raise Refused('decision_invalid')
            if job['venue'] == 'polymarket_us':
                options.update(get=lambda url: reads.get(url, needs_listing=True))
        book = await READERS[job['venue']](receipt, trigger_at=job['committed_at'], **options)
    except asyncio.CancelledError:
        await _interrupt(reads)
        raise
    except Exception as error:
        book = error
    try:
        await _finish_checked(reads, book)
    except asyncio.CancelledError:
        await _interrupt(reads)
        raise


async def _interrupt(reads):
    job = reads.job
    if job.get('paper_execution'):
        await owned_thread(verified_paper.finish, reads.db, job, unknown('execution_interrupted'), reads.requests)
    elif job['venue'] == 'polymarket_us' or checks.combined(job):
        await owned_thread(jobs.interrupt, reads.db, job, reads.requests, reads.stage)


async def _finish_checked(reads, book):
    job, db = reads.job, reads.db
    paper = job.get('paper_execution')
    try:
        if isinstance(book, Exception):
            result = _read_failure(book)
        else:
            if not book.get('reason'):
                reads.stage = None
            if paper:
                result = await owned_thread(availability_result.assess, job['original'], book,
                    job['result']['reference'], at=reads.native.now(), trigger_at=job['committed_at'], round_ev=True)
            else:
                result = await owned_thread(jobs.compare, db, job, book)
    except Exception as error:
        result = _read_failure(error)
    if reads.stage and result['disposition'] == 'inconclusive':
        result['stage'] = reads.stage
    if reads.budget_stop:
        result['budget_stop'] = reads.budget_stop
    if reads.cooldown:
        result['cooldown'] = reads.cooldown
    await owned_thread(verified_paper.finish if paper else jobs.finish, db, job, result, reads.requests)


async def verify_event(db, native, service, group, watch=None):
    """Freeze the cohort at the last unsent boundary. Never join a GET."""
    group = list(group)
    excluded = {}

    async def permitted(job):
        if native.closed or not native.allowed('sportsgameodds') or not native.allowed(job['venue']):
            return 'source_paused'
        return await owned_thread(jobs.allowed, db, job, dispatch=True, sportsbook=True)

    # Start with the newest eligible member so one expired observation
    # cannot shorten another's window. Validate each receipt separately.
    async def allowed():
        for job in reversed(group):
            reason = await permitted(job)
            if not reason:
                return None
        return reason

    async def freeze():
        # A concurrent exchange claim can hold an earlier row during the
        # initial SKIP LOCKED. Revisit it once, after the account read.
        await owned_thread(checks.claim_event, db, extend=group)
        for job in group:
            if reason := await permitted(job):
                excluded[job['id']] = reason
        if len(excluded) == len(group):
            return excluded[group[-1]['id']]

    def member_proof(job, proof):
        # A member can expire while a later peer's authority is checked.
        # Only members present at dispatch may link to a paid request,
        # including when cancellation interrupts transport or pricing.
        reason = excluded.get(job.get('id'))
        sent = proof.get('requested_at')
        if not reason and sent and stamp(sent) >= min(job['deadline'], job['committed_at'] + WINDOW):
            reason = 'dispatch_late'
        if reason:
            return dict(status='unverified', credits=0, reason=reason)
        return proof

    latest = group[-1]
    event = latest['original']['game_link']
    deadline = max(min(j['deadline'], j['committed_at'] + WINDOW) for j in group)
    proof = dict(status='unverified', credits=0)
    try:
        if reason := await allowed():
            proof.update(reason=reason)
            page = None
        else:
            # The account ledger persists the anchor at reservation, even
            # if this worker dies before any leg can be saved in PostgreSQL.
            binding = {}
            if 'rule_id' in latest['original'].get('markets', {}):
                binding['pull_id'] = checks.reviewer_pull_id(latest['run_id'], latest['id'])
            proof, page = await availability_sgo.fetch(
                service, event_id=event['sgo_event_id'], league=latest['original']['row']['league'],
                starts_at=event['sgo_start'], deadline=deadline, allowed=allowed, watch=watch, freeze=freeze,
                markets=bool(latest['original'].get('markets')), **binding,
                weak_only=not any(job['original'].get('markets', {}).get('purchase_range') for job in group))
        for job in group:
            started = native.now()
            result = await owned_thread(availability_sportsbook.verify, job['original'], page,
                                        trigger_at=job['committed_at'], at=started,
                                        evidence=member_proof(job, proof))
            if result.get('received_at'):
                result.update(pricing_started_at=started.isoformat(), priced_at=native.now().isoformat())
            if gate := result.get('reader_gate'):
                cutoff = min(job['deadline'], job['committed_at'] + WINDOW)
                result['reader_gate'] = dict(gate, member_deadline=cutoff.isoformat(),
                    member_remaining_ms=round((cutoff-stamp(gate['checked_at'])).total_seconds()*1000, 3))
            await owned_thread(checks.save, db, job, 'sportsbook', result)
    except asyncio.CancelledError as exc:
        # Cancellation can arrive during the GET or while a paid receipt
        # is being priced. Save its ledger link without replacing a verdict.
        if isinstance(exc, availability_sgo.Interrupted):
            proof = exc.evidence
        interrupted = dict(proof, status='unverified', reason='collector_interrupted')
        for job in group:
            await owned_thread(checks.save, db, job, 'sportsbook', member_proof(job, interrupted))
        raise


def _wait(db):
    # The durable queue wins if a wake is lost or several notices coalesce.
    for _ in db.notifies(timeout=.5, stop_after=1):
        break


class AvailabilityWorker:
    def __init__(self, native, *, connector=connect, service=None):
        self.service = service
        self.native, self.connector = native, connector
        self.tasks = []
        self.reader_watch = availability_sgo.ReaderWatch()

    def start(self):
        self.tasks = [asyncio.create_task(self.run(venue), name=f'predict-availability-{venue}')
                      for venue in (*VENUES, 'sportsgameodds', 'maintenance', 'grading')]

    async def run(self, venue):
        while True:
            try:
                pool = None
                db = await owned_thread(self.connector)
                try:
                    from app.storage import main_sampler
                    sampled = {}
                    # Keep CPU-heavy game snapshots off the verifier's Python
                    # runtime. Custom connectors own their own session setup.
                    if venue == 'maintenance' and self.connector is connect:
                        pool = ProcessPoolExecutor(max_workers=2, mp_context=get_context('spawn'))
                    if venue not in ('maintenance', 'grading'):
                        await owned_thread(db.execute, 'LISTEN predict_availability')
                    while True:
                        if venue == 'grading':
                            # Result binding and closing receipts can block on
                            # historical reads. Never put them ahead of the
                            # heartbeat or ordered delivery on its connection.
                            from app.research.verified_grades import grade_batch
                            from app.storage.main_measurements import retain_close
                            started = monotonic()
                            await owned_thread(grade_batch, db)
                            await owned_thread(retain_close, db)
                            await asyncio.sleep(max(0, 10 - (monotonic() - started)))
                        elif venue == 'maintenance':
                            from app.storage import market_delivery, market_opportunities
                            started = monotonic()
                            await owned_thread(jobs.maintain, db)
                            capacity = capacity_snapshot(self.native)
                            if availability_sgo.defer_weak(self.service):
                                capacity['sportsgameodds'] = dict(defer_weak=True)
                            active = await owned_thread(market_opportunities.maintain, db, capacity)
                            # Do not stack a slow delivery turn and a game
                            # snapshot into a single heartbeat interval.
                            if monotonic() - started >= market_delivery.TURN_SECONDS:
                                await owned_thread(jobs.maintain, db)
                            await owned_thread(main_sampler.sample, db, sampled,
                                               connector=self.connector, maintain=jobs.maintain, pool=pool)
                            await asyncio.sleep(.2 if active else 1)
                        elif venue == 'sportsgameodds':
                            if group := await owned_thread(checks.claim_event, db):
                                await verify_event(db, self.native, self.service, group, self.reader_watch)
                            else:
                                await owned_thread(_wait, db)
                        elif job := await owned_thread(jobs.claim, db, venue):
                            await verify(db, self.native, job)
                            # A continuing burst must not consume every turn
                            # until already verified purchases expire. Alternate
                            # one ready execution with one verification group.
                            if ((venue == 'polymarket_us' or job.get('original', {}).get('markets'))
                                    and job.get('paper_policy') in (verified_paper.POLICY, main_first.POLICY)
                                    and (ready := await owned_thread(verified_paper.claim, db, venue))):
                                await _verify_one(db, self.native, ready)
                        elif job := await owned_thread(verified_paper.claim, db, venue):
                            await _verify_one(db, self.native, job)
                        else:
                            await owned_thread(_wait, db)
                finally:
                    db.close()
                    if pool is not None:
                        await owned_thread(pool.shutdown)
            except Exception as error:
                failure(__name__, 'availability_worker', error)
                await asyncio.sleep(1)

    async def close(self):
        await cancel_and_join(*self.tasks)
        await self.reader_watch.close()
