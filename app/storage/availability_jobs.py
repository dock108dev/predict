"""Durable claims, bounded verification, interruption and coverage accounting."""
from datetime import timedelta

import logging

import psycopg
from psycopg.types.json import Jsonb

from app.collection.current_storage_policy import require_sql_runway
from app.collection.odds_http import BudgetStop
from app.collection.runtime_status import HEARTBEAT_SECONDS
from app.comparison import main_first, availability_result, availability_sportsbook, fee_mode
from . import availability as ledger, availability_checks as checks, verified_paper
from .native_trading_values import _reference_checked_at
from .store import stamp


def claim(db, venue):
    """Each pending id is its own durable cursor. Never resend a claimed read."""
    with db.transaction():
        return db.execute("""WITH next AS (
            SELECT o.id,r.settings->>'paper_policy' AS paper_policy
            FROM public.availability_observation o
            JOIN public.availability_run r ON r.id=o.run_id
            WHERE o.venue=%s AND o.disposition='pending' AND r.stopped_at IS NULL
            ORDER BY coalesce(o.original#>>'{markets,purchase_range}','false') DESC,o.id LIMIT 1 FOR UPDATE OF o SKIP LOCKED
        ) UPDATE public.availability_observation o SET disposition='checking',
            claimed_at=clock_timestamp() FROM next WHERE o.id=next.id RETURNING o.*,next.paper_policy""", (venue,)).fetchone()


def _claim_listing_peer(db, job):
    """Only the next queued first attempt can join. Never jump a different game."""
    with db.transaction():
        return db.execute("""WITH head AS MATERIALIZED (
            SELECT o.id FROM public.availability_observation o
            JOIN public.availability_run r ON r.id=o.run_id
            WHERE o.run_id=%s AND o.venue=%s AND o.disposition='pending'
              AND r.stopped_at IS NULL ORDER BY coalesce(o.original#>>'{markets,purchase_range}','false') DESC,o.id LIMIT 1
        ), peer AS (
            SELECT o.id FROM public.availability_observation o JOIN head h ON h.id=o.id
            JOIN public.availability_observation a ON a.id=%s AND a.run_id=o.run_id
            WHERE o.disposition='pending' AND o.original->>'verification'='combined'
              AND a.disposition='checking'
              AND o.original#>>'{book,event_id}'=a.original#>>'{book,event_id}'
              AND o.original#>>'{book,contract,league}'=a.original#>>'{book,contract,league}'
              AND o.original#>>'{book,contract,family}'=a.original#>>'{book,contract,family}'
              AND o.original#>>'{book,contract,starts_at}'=a.original#>>'{book,contract,starts_at}'
              AND o.original#>>'{book,route}'<>a.original#>>'{book,route}'
              AND o.deadline>statement_timestamp() AND o.committed_at+%s>statement_timestamp()
            FOR UPDATE OF o SKIP LOCKED
        ) UPDATE public.availability_observation o SET disposition='checking',
          claimed_at=clock_timestamp() FROM peer WHERE o.id=peer.id RETURNING o.*""",
            (job['run_id'], job['venue'], job['id'], ledger.WINDOW)).fetchall()


def claim_peers(db, job):
    """Freeze a bounded set of committed changes before any network request."""
    if job.get('paper_policy') in (verified_paper.POLICY, main_first.POLICY) and checks.combined(job):
        return _claim_listing_peer(db, job)

    from .native_trading import PUBLICATION_BATCH

    with db.transaction():
        peers = db.execute("""WITH peers AS (
            SELECT o.id FROM public.availability_observation o
            JOIN public.availability_run r ON r.id=o.run_id
            WHERE o.run_id=%s AND o.venue=%s AND o.selection_id=%s
              AND o.disposition='pending' AND r.stopped_at IS NULL
              AND o.deadline>statement_timestamp() AND o.committed_at+%s>statement_timestamp()
            ORDER BY o.id LIMIT %s FOR UPDATE OF o SKIP LOCKED
        ) UPDATE public.availability_observation o SET disposition='checking',
          claimed_at=clock_timestamp() FROM peers WHERE o.id=peers.id RETURNING o.*""",
            (job['run_id'], job['venue'], job['selection_id'], ledger.WINDOW, PUBLICATION_BATCH-1)).fetchall()
    return sorted(peers, key=lambda row: row['id'])


def allowed(db, job, *, dispatch=False, sportsbook=False):
    """Check both persisted owner controls and the exact claimed run."""
    status = db.execute("""SELECT clock_timestamp() AS at,r.pressure
        FROM public.availability_run r JOIN public.availability_observation o ON o.run_id=r.id
        WHERE o.id=%s AND (o.disposition='checking' OR (%s AND o.disposition='pending'))
          AND r.stopped_at IS NULL""", (job['id'], sportsbook)).fetchone()
    if not status:
        return 'stopped'
    at = status['at']
    if at >= job['deadline']:
        return 'market_unavailable'
    if status['pressure']:
        return 'storage_pressure'
    if dispatch and at > job['committed_at'] + ledger.WINDOW:
        return 'dispatch_late'
    paused, pauses, sgo = ledger.health(db, at)
    if (job['venue'] in paused or 'sportsgameodds' in paused
            or pauses.get(job['venue'], job['detected_at']) > job['detected_at']):
        return 'source_paused'
    if job.get('original', {}).get('markets'):
        from .market_opportunities import current
        if reason := current(db, job, at):
            return reason
    if not fee_mode.read(db)['enabled']:
        return 'fees_disabled'
    if (sportsbook or not checks.combined(job)) and ledger.rejected(sgo, job.get('original') or {}):
        return 'reference_interrupted'
    if checks.combined(job):
        # A provider outage can invalidate fresh odds. The exchange can
        # still independently verify its price and size while feeds are enabled.
        if sportsbook and (sgo['interrupted'] or sgo['through'] and sgo['through'] > job['detected_at']):
            return 'reference_interrupted'
    elif dispatch and sgo['interrupted']:
        return 'reference_interrupted'
    return None


def compare(db, job, book):
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        at = db.execute("SELECT statement_timestamp() AS at").fetchone()['at']
        if reason := allowed(db, job):
            return availability_result.unknown(reason)
        original = job['original']
        if checks.combined(job):
            return availability_sportsbook.exchange_result(
                original, book, trigger_at=job['committed_at'], at=at)
        if book.get('reason'):
            return dict(availability_result.unknown(book['reason']), book=book)
        ref, until, reason = ledger.current_reference(db, original, at)
        sgo = ledger.health(db, at)[2]
        checked = _reference_checked_at(ref)
        if (sgo['interrupted'] or sgo['through'] and (not checked or stamp(checked) <= sgo['through'])
                or ref and (not until or until <= at)):
            ref, reason = None, 'reference_interrupted'
        return dict(availability_result.assess(original, book, ref, at=at,
                    trigger_at=job['committed_at'], reference_reason=reason),
                    reference_sampled_at=at.isoformat())


def _attach_requests(db, job, requests):
    """Stop or maintenance can finish the observation while a GET is in flight."""
    if requests:
        db.execute("""UPDATE public.availability_observation
            SET sent_at=%s,response_at=%s,result=result || %s::jsonb
            WHERE id=%s AND disposition IN ('stopped','interrupted') AND NOT result ? 'requests'""",
            (requests[0]['requested_at'], requests[-1].get('received_at'),
             Jsonb(dict(requests=requests)), job['id']))


def interrupt(db, job, requests, stage):
    """Retain partial transport evidence on orderly collector shutdown."""
    with db.transaction():
        db.execute("""UPDATE public.availability_observation SET disposition='interrupted',
            persisted_at=clock_timestamp(),result=COALESCE(result,'{}') || %s WHERE id=%s AND disposition='checking'""",
            (Jsonb(dict(reason='worker_interrupted', stage=stage)), job['id']))
        _attach_requests(db, job, requests)


def finish(db, job, result, requests):
    if checks.combined(job):
        return checks.save(db, job, 'exchange', dict(result, requests=requests,
            sent_at=requests[0]['requested_at'] if requests else None,
            response_at=requests[-1].get('received_at') if requests else None))
    with db.transaction():
        reason = allowed(db, job)
        if reason == 'stopped':
            _attach_requests(db, job, requests)
            return
        if reason:
            result = dict(availability_result.unknown(reason), prior_result=result)
        received = requests[-1].get('received_at') if requests else None
        sent = requests[0]['requested_at'] if requests else None
        # Sample in the write statement, including queue, transport, calculation
        # and any time waiting to persist. Late proof keeps each separate verdict.
        saved = db.execute("""WITH sample AS MATERIALIZED (SELECT clock_timestamp() AS at)
            UPDATE public.availability_observation o SET persisted_at=s.at,
                sent_at=COALESCE(%s,sent_at),response_at=%s,
                disposition=CASE WHEN s.at>committed_at+%s THEN 'late' ELSE %s END,
                result=%s::jsonb || jsonb_build_object('timely',s.at<=committed_at+%s)
            FROM sample s WHERE o.id=%s AND o.disposition='checking'""",
            (sent, received, ledger.WINDOW, result['disposition'], Jsonb(dict(result, requests=requests)),
             ledger.WINDOW, job['id']))
        if not saved.rowcount:
            _attach_requests(db, job, requests)


def maintain(db):
    """Expire without new inputs. Preserve gaps instead of deleting evidence."""
    from app.collection.runtime_status import read_quote_lanes
    from app.comparison.native_observation import REST_LANES, PMUS_STREAM_LANE, confirmed_after_lane_interruption

    from . import paper_health

    ledger.reconcile(db)
    with db.transaction():
        run = db.execute("""SELECT id,started_at,worker_at,clock_timestamp() AS at FROM public.availability_run
            WHERE stopped_at IS NULL FOR NO KEY UPDATE""").fetchone()
        if not run:
            return
        at, rid = run['at'], run['id']
        since = run['worker_at'] or run['started_at']
        try:
            with db.transaction():
                paper_health.sample(db, at)
        except (OSError, psycopg.Error) as error:
            logging.getLogger(__name__).warning('Paper storage sample failed (%s)', type(error).__name__)
        if at - since > timedelta(seconds=HEARTBEAT_SECONDS):
            ledger.gap(db, run, 'all', 'worker_offline', since=since)
        db.execute("""UPDATE public.availability_observation SET disposition='interrupted',
            persisted_at=%s,result=COALESCE(result,'{}') || '{"reason":"worker_interrupted","timely":false}'::jsonb
            WHERE run_id=%s AND disposition='checking' AND claimed_at < %s""",
            (at, rid, at - ledger.WINDOW - timedelta(seconds=HEARTBEAT_SECONDS)))
        db.execute("""UPDATE public.availability_observation SET disposition='late',
            persisted_at=%s,result=COALESCE(result,'{}') || '{"reason":"dispatch_late","timely":false}'::jsonb
            WHERE run_id=%s AND disposition='pending' AND committed_at < %s""", (at, rid, at-ledger.WINDOW))
        db.execute("""UPDATE public.availability_head SET episode=NULL,ended_reason='expired'
            WHERE run_id=%s AND episode IS NOT NULL AND valid_until<=%s""", (rid, at))
        verified_paper.maintain(db)
        pressure = False
        try:
            from .native_trading import MAX_SNAPSHOT_BYTES

            require_sql_runway(db, MAX_SNAPSHOT_BYTES)
        except (BudgetStop, ValueError):
            pressure = True
        paused, _, sgo = ledger.health(db, at)
        enabled = fee_mode.read(db)['enabled']
        # A collector heartbeat can commit after the queue clock above.
        # Measure its age after reading the lanes, keeping the queue cutoff fixed.
        lanes = read_quote_lanes(db)
        managed = ['worker_offline', 'storage_pressure', 'source_paused', 'reference_interrupted',
                   'fees_disabled', 'rest_interrupted', 'stream_interrupted']
        opened = {(r['venue'], r['reason']) for r in db.execute("""SELECT venue,reason
            FROM public.availability_gap WHERE run_id=%s AND ended_at IS NULL AND reason=ANY(%s)""",
            (rid, managed))}
        active = {}
        for venue in ledger.VENUES:
            reason = ('storage_pressure' if pressure else 'source_paused' if venue in paused
                      else 'reference_interrupted' if sgo['interrupted'] else 'fees_disabled' if not enabled else None)
            if reason:
                active[venue, reason] = at
                db.execute("""UPDATE public.availability_head SET episode=NULL,ended_reason=%s
                    WHERE run_id=%s AND venue=%s AND episode IS NOT NULL""", (reason, rid, venue))
        # A failed feed is a coverage limitation. Another feed can still
        # publish valid books for the same venue, so do not end its episodes.
        sources = {lane: (venue, 'rest_interrupted') for venue, lane in REST_LANES.items()}
        sources[PMUS_STREAM_LANE] = ('polymarket_us', 'stream_interrupted')
        for name, key in sources.items():
            lane = lanes.get(name) or {}
            cutoff = stamp(lane['interrupted_through']) if lane.get('interrupted_through') else None
            if not confirmed_after_lane_interruption(lane):
                # Restarts can retain an old interruption and lose the later
                # confirmation. Never reopen an interval before our last poll.
                active[key] = max(since, min(at, cutoff))
            elif (not lane and key in opened or lane.get('state') in
                    ('stalled', 'failed', 'backoff', 'retrying', 'recovering', 'unavailable')):
                active[key] = at
            elif cutoff and since < cutoff <= at and key not in opened:
                # The interruption and recovery both happened between polls.
                db.execute("""INSERT INTO public.availability_gap(run_id,venue,reason,started_at,ended_at)
                    VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                    (rid, *key, cutoff, min(at, stamp(lane['last_committed_confirmation_at']))))
        for key in active.keys() - opened:
            ledger.gap(db, run, *key, since=active[key])
        for key in opened - active.keys():
            db.execute("""UPDATE public.availability_gap SET ended_at=%s
                WHERE run_id=%s AND venue=%s AND reason=%s AND ended_at IS NULL""", (at, rid, *key))
        db.execute("UPDATE public.availability_run SET worker_at=%s,pressure=%s WHERE id=%s", (at, pressure, rid))
