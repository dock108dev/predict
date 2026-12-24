"""Collector-owned availability reads. Dedicated requests, shared venue guards."""
import asyncio
from datetime import timedelta
from hashlib import sha256
from math import ceil
from time import monotonic
from uuid import uuid4

import anyio
import httpx

from app.comparison import availability_result, availability_sportsbook
from app.comparison.availability_result import unknown
from app.diagnostics import failure
from app.storage import availability_checks as checks, availability_jobs as jobs, verified_paper
from app.storage.availability import VENUES, WINDOW
from app.storage.store import connect, stamp

from . import availability_kalshi, availability_poly, availability_sgo
from .bulk_checkpoint import owned_thread
from .dashboard_pmus import DOCUMENT_BYTES
from .native_experiment_depth import PMUS_CHECKPOINT_REQUEST_INTERVAL, SOURCE_WINDOW_SECONDS, ReadWaiter, budget_fits, request_endpoint

READERS = {'kalshi': availability_kalshi.read_book, 'polymarket_us': availability_poly.read_book}


class Refused(Exception):
    pass


def _ordinary_reserve(window, budget, slots, now, limit, *, evidence=None):
    """Protect the remaining ordinary readers even under sustained study load."""
    # One serial verifier shares the pool. Hold the other slots' share for
    # the remaining fraction of the hour. Ordinary traffic has no such cap.
    if not window or window['until'] <= now:
        window = dict(until=now+SOURCE_WINDOW_SECONDS, requests=0, bytes=0, reserved=0)
    remaining = (window['until'] - now) / SOURCE_WINDOW_SECONDS
    fraction = remaining * (slots - 1) / slots
    requests = max(1, ceil(budget['request_limit'] * fraction))
    size = max(DOCUMENT_BYTES, ceil(budget['byte_limit'] * fraction))
    return budget_fits(window, budget, limit, now, requests=requests, size=size, evidence=evidence)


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
        self.consumer = 'paper_execution' if job.get('paper_execution') else 'availability'

    async def _allowed(self):
        if self.job.get('paper_execution'):
            return await owned_thread(verified_paper.allowed, self.db, self.job)
        return await owned_thread(jobs.allowed, self.db, self.job, dispatch=True)

    def _blocked(self):
        venue = self.job['venue']
        self.cooldown = self.native.cooldown_origins.get(venue)
        raise Refused('local_cooldown')

    async def get(self, url, *, needs_listing=False):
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
        waiter = ReadWaiter(asyncio.current_task(), until, False, False, budget)
        async with native._slot(venue, [waiter], endpoint=self.stage,
                                study_check=self._allowed if pmus else None) as (_, reason, _):
            if reason == 'throttled':
                self._blocked()
            if reason:
                raise Refused(reason)
            if not pmus and (reason := await self._allowed()):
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
                usage = budget['usage'].get(venue)
                if not _ordinary_reserve(usage, budget, native.concurrency, loop.time(), limit,
                                         evidence=self.budget_stop):
                    reset = sent + timedelta(seconds=self.budget_stop['reset_in_seconds'])
                    self.budget_stop.update(checked_at=sent.isoformat(), reset_at=reset.isoformat())
                    raise Refused('provider_budget')
                window, deferred = native._reserve_dashboard_read(venue, limit, budget)
                if deferred:
                    raise Refused('provider_budget')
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
        # The two paced GETs would otherwise serialize every revision of
        # the same selection. Never attach work that arrived during a GET.
        peers = await owned_thread(jobs.claim_peers, db, job)
        group = _PendingReads()
        for claimed in (job, *peers):
            await _verify_one(db, native, claimed, group)
    else:
        await _verify_one(db, native, job)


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
        if not book.get('reason'):
            reads.stage = None
        if paper:
            result = await owned_thread(availability_result.assess, job['original'], book,
                job['result']['reference'], at=native.now(), trigger_at=job['committed_at'], round_ev=True)
        else:
            result = await owned_thread(jobs.compare, db, job, book)
    except asyncio.CancelledError:
        if paper:
            await owned_thread(verified_paper.finish, db, job, unknown('execution_interrupted'), reads.requests)
        elif job['venue'] == 'polymarket_us' or checks.combined(job):
            await owned_thread(jobs.interrupt, db, job, reads.requests, reads.stage)
        raise
    except Refused as error:
        result = unknown(str(error))
    except (TimeoutError, httpx.TimeoutException):
        result = unknown('timeout')
    except httpx.HTTPError:
        result = unknown('transport_error')
    except Exception as error:
        failure(__name__, 'availability_check', error)
        result = unknown('verification_error')
    if reads.stage and result['disposition'] == 'inconclusive':
        result['stage'] = reads.stage
    if reads.budget_stop:
        result['budget_stop'] = reads.budget_stop
    if reads.cooldown:
        result['cooldown'] = reads.cooldown
    await owned_thread(verified_paper.finish if paper else jobs.finish, db, job, result, reads.requests)


async def verify_event(db, native, service, group, watch=None):
    """One attempt for this fixed cohort. A later commit needs its own GET."""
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

    latest = group[-1]
    event = latest['original']['game_link']
    deadline = max(min(j['deadline'], j['committed_at'] + WINDOW) for j in group)
    proof = dict(status='unverified', credits=0)
    try:
        if reason := await allowed():
            proof.update(reason=reason)
            page = None
        else:
            proof, page = await availability_sgo.fetch(
                service, event_id=event['sgo_event_id'], league=latest['original']['row']['league'],
                starts_at=event['sgo_start'], deadline=deadline, allowed=allowed, watch=watch)
        for job in group:
            result = await owned_thread(availability_sportsbook.verify, job['original'], page,
                                        trigger_at=job['committed_at'], at=native.now(), evidence=proof)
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
            await owned_thread(checks.save, db, job, 'sportsbook', interrupted)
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
                      for venue in (*VENUES, 'sportsgameodds', 'maintenance')]

    async def run(self, venue):
        while True:
            try:
                db = await owned_thread(self.connector)
                try:
                    last_grade = None
                    if venue != 'maintenance':
                        await owned_thread(db.execute, 'LISTEN predict_availability')
                    while True:
                        if venue == 'maintenance':
                            await owned_thread(jobs.maintain, db)
                            if last_grade is None or monotonic() - last_grade >= 10:
                                from app.research.verified_grades import grade_batch
                                last_grade = monotonic()
                                await owned_thread(grade_batch, db)
                            await asyncio.sleep(1)
                        elif venue == 'sportsgameodds':
                            if group := await owned_thread(checks.claim_event, db):
                                await verify_event(db, self.native, self.service, group, self.reader_watch)
                            else:
                                await owned_thread(_wait, db)
                        elif job := await owned_thread(jobs.claim, db, venue):
                            await verify(db, self.native, job)
                        elif job := await owned_thread(verified_paper.claim, db, venue):
                            await _verify_one(db, self.native, job)
                        else:
                            await owned_thread(_wait, db)
                finally:
                    db.close()
            except Exception as error:
                failure(__name__, 'availability_worker', error)
                await asyncio.sleep(1)

    async def close(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.reader_watch.close()
