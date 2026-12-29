"""Short, container-local deployment lease. Never change durable source controls."""
import asyncio
from contextlib import nullcontext
import os
from pathlib import Path
import sys
import time
from uuid import uuid4

# Docker mounts a private tmpfs here. The request cannot follow a replacement.
REQUEST = Path('/tmp/predict-release-request')
READY = Path('/tmp/predict-release-ready')
ADMISSION_LOCK = 120016
LEASE_SECONDS = 60
WAIT_SECONDS = 30


def read(path):
    try:
        return path.read_text()
    except FileNotFoundError:
        return ''


def request():
    value = read(REQUEST)
    if value and time.monotonic() < float(value.split()[0]):
        return value
    return ''


def admitting(db):
    """Join the barrier before reading the lease, until the admission commits."""
    if os.environ.get('PREDICT_COLLECTOR_SUPERVISED') != '1':
        return True
    db.execute('SELECT pg_advisory_xact_lock_shared(%s)', (ADMISSION_LOCK,))
    return not request()


def wait_for_paper(connector, token, deadline):
    with connector() as db:
        # All admissions that could have read the old lease have now committed
        # or rolled back. Use a new read-committed snapshot after the barrier.
        db.execute("SET statement_timeout='3s'")
        db.execute('SELECT pg_advisory_xact_lock(%s)', (ADMISSION_LOCK,))
        while time.monotonic() < deadline and request() == token:
            idle = db.execute("""SELECT NOT EXISTS (
                SELECT FROM public.availability_observation o
                JOIN public.availability_run r ON r.id=o.run_id
                WHERE r.stopped_at IS NULL AND o.disposition IN ('pending','checking'))
                AND NOT EXISTS (SELECT o.episode FROM public.availability_observation o
                    JOIN public.availability_run r ON r.id=o.run_id
                    LEFT JOIN public.verified_paper_attempt p ON p.observation_id=o.id
                    WHERE r.stopped_at IS NULL AND r.settings->>'paper_policy'='main-first-v1'
                    GROUP BY o.episode HAVING count(p.observation_id)=0)
                AND NOT EXISTS (SELECT FROM public.verified_paper_attempt p
                    JOIN public.availability_run r ON r.id=p.run_id
                    WHERE r.stopped_at IS NULL AND p.status IN ('waiting','checking')) AS idle""").fetchone()
            if idle['idle']:
                return True
            time.sleep(.25)
    return False


async def hold(runtime, token):
    # The CLI has drained paper checks, which may themselves need the paid slot.
    worker = runtime.service.workers.get('sportsgameodds')
    async with worker.request_lock if worker else nullcontext():
        while request() == token and not runtime.stopping.is_set():
            daily = runtime.daily_coverage
            if (not daily or daily.idle.is_set()) and runtime.service.workers.get('sportsgameodds') is worker:
                READY.write_text(token + ' ' + runtime.service.runtime_id)
                while (request() == token and not runtime.stopping.is_set()
                       and runtime.service.workers.get('sportsgameodds') is worker):
                    await asyncio.sleep(.1)
                return
            await asyncio.sleep(.1)


async def supervise(runtime):
    while not runtime.stopping.is_set():
        token = request()
        if token and token.endswith(' paid'):
            try:
                async with asyncio.timeout(LEASE_SECONDS):
                    await hold(runtime, token)
            except TimeoutError:
                pass
            finally:
                READY.unlink(missing_ok=True)
        await asyncio.sleep(.2)


def publish(token):
    temp = REQUEST.with_suffix('.tmp')
    temp.write_text(token)
    temp.replace(REQUEST)


def main(action, runtime_id=''):
    if action == 'probe':
        print('predict-drain-v1')
        return
    if action == 'cancel':
        REQUEST.unlink(missing_ok=True)
        return
    if action == 'confirm':
        token = request()
        if (token and float(token.split()[0]) - time.monotonic() >= 10
                and read(READY) == token + ' ' + runtime_id):
            print('ready')
            return
        raise SystemExit('Collector drain expired or owner changed')
    if action != 'drain' or request():
        raise SystemExit('Invalid or overlapping collector drain')
    from app.storage.store import connect
    start = time.monotonic()
    token = f'{start + LEASE_SECONDS} {uuid4()}'
    publish(token)
    try:
        if wait_for_paper(connect, token, start + WAIT_SECONDS):
            token += ' paid'
            publish(token)
            while time.monotonic() - start < WAIT_SECONDS and request() == token:
                if read(READY) == token + ' ' + runtime_id:
                    print('ready')
                    return
                time.sleep(.1)
        raise SystemExit('Protected work did not drain in time')
    except BaseException:
        REQUEST.unlink(missing_ok=True)
        raise


if __name__ == '__main__':
    main(*sys.argv[1:])
