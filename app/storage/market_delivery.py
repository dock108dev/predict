"""Transactional, ordered delivery of accepted Markets inputs to paper runs.

Native writers serialize *within* a venue. SGO, Start, fee mode and catalogue
changes take the shared publication fence exclusively. Thus sequence numbers
provide a merge order only for the rows visible to one repeatable read. They
are never used as a high-water mark. Each lane has its own predecessor chain.
"""
from collections import defaultdict
from datetime import timedelta
from hashlib import sha256
import errno
import json
from time import monotonic
import zlib

import psycopg
from psycopg.types.json import Jsonb

from app.collection import current_storage_policy as storage
from app.collection.odds_http import BudgetStop
from app.comparison import fee_mode, main_first
from app.comparison.pregame_reference import target
from . import availability, native_trading as trading
from .native_trading_values import _reference_checked_at
from .store import stamp

BATCH = 24
TURN = 8
TURN_SECONDS = 2
PACKET_LIMIT = 4 * storage.MIB
# Bound the live backlog, independently of reusable pages and stopped
# witnesses. All physical bytes still count against SQL and Paper.
DELIVERY_LIMIT = min(512 * storage.MIB, storage.SQL_BYTE_CAP // 16)
LANES = (*availability.VENUES, 'shared', 'authority')
SOURCES = ('start', 'exchange', 'sportsbook', 'fee', 'rules', 'reference_rejected', 'paused', 'reference_status')
FAULTS = ('delivery_damaged', 'delivery_missing_predecessor', 'delivery_cursor_missing',
          'delivery_record_capacity', 'delivery_capacity', 'decision_capacity')


class DeliveryFault(Exception):
    pass


def _compress(value):
    # The checksum covers the actual bytes. Sorting every nested dictionary
    # is only needed for a semantic key, never for this opaque transport.
    body = json.dumps(value, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    data = zlib.compress(body.encode(), level=1)
    if len(data) > PACKET_LIMIT:
        raise DeliveryFault('delivery_record_capacity')
    return data


def _pack(value):
    data = _compress(value)
    return data, sha256(data).digest()


def _unpack(row):
    if sha256(row['witness']).digest() != row['digest']:
        raise DeliveryFault('delivery_damaged')
    return json.loads(zlib.decompress(row['witness']))


def queue_usage(db):
    # Lengths read the TOAST pointers without expanding the books. Include
    # offer keys and a per-row allowance for tuple, index and TOAST overhead.
    return db.execute("""WITH active AS (SELECT id FROM public.availability_run WHERE stopped_at IS NULL)
        SELECT count(*) FILTER(WHERE packet) AS packets,count(*) FILTER(WHERE NOT packet) AS timers,
               coalesce(sum(bytes),0)::bigint AS bytes,
               min(at) FILTER(WHERE packet) AS oldest,min(at) FILTER(WHERE NOT packet) AS due
        FROM (
            SELECT true AS packet,accepted_at AS at,1024+pg_column_size(offers)+octet_length(witness) AS bytes
            FROM public.market_delivery WHERE run_id=(SELECT id FROM active)
            UNION ALL SELECT false,due_at,1024+octet_length(offer_id)+octet_length(witness)
            FROM public.market_delivery_timer WHERE run_id=(SELECT id FROM active)
        ) q""").fetchone()


def _room(db):
    return DELIVERY_LIMIT - queue_usage(db)['bytes'] - PACKET_LIMIT


def recovery_room(db):
    # Leave room for a full packet above the publisher reserve. Avoid
    # cycling through new periods while the queue is still near its limit.
    return _room(db) > PACKET_LIMIT


def _capacity(db, size):
    room = _room(db)
    if size > room:
        raise DeliveryFault('delivery_capacity', size, room)


def _append(db, run_id, at, source, lane, members, references, mode):
    # One immutable packet includes the exact main anchors and reciprocal
    # inputs once, even if all 24 members depend on them. Copy only the
    # decision inputs. Board rotation is independent of consumer progress.
    offers = [h['view']['id'] for h in members] if members else ['*']
    data = storage.prepare_sql_append(db, lambda: _compress(
        dict(heads=members, references=references, mode=mode)), reserve=32 * storage.MIB)
    _capacity(db, len(data))
    # Chain the insert to the cursor move in one statement. No notification
    # can escape a rollback, including a missing cursor or a failed write.
    row = db.execute("""WITH appended AS (
            INSERT INTO public.market_delivery
                (run_id,lane,predecessor,accepted_at,source,offers,witness,digest)
            SELECT run_id,lane,position,%s,%s,%s,%s,%s FROM public.market_delivery_cursor
            WHERE run_id=%s AND lane=%s AND endpoint='published'
            RETURNING id,run_id,lane
        ) UPDATE public.market_delivery_cursor AS c SET position=a.id
        FROM appended a WHERE c.run_id=a.run_id AND c.lane=a.lane AND c.endpoint='published'
        RETURNING pg_notify('predict_availability','markets')""",
        (at, source, offers, data, sha256(data).digest(), run_id, lane)).fetchone()
    if not row:
        raise DeliveryFault('delivery_cursor_missing')


def _context(step):
    """Persist only controlled stages and position IDs. Never copy a witness or offer key."""
    detail = dict(operation=step['operation'], stage=step['stage'], rolled_back=True)
    if step.get('lane') in LANES:
        detail['lane'] = step['lane']
    if step.get('source') in SOURCES:
        detail['source'] = step['source']
    for key in ('packet', 'predecessor', 'ordinal', 'requested_bytes', 'room_bytes'):
        if key in step:
            detail[key] = step[key]
    origin = step.get('timer_origin')
    if origin and len(origin) <= 64 and origin.count(':') == 2:
        # A timer may predate this build. Never echo an arbitrary saved string.
        source, packet, ordinal = origin.split(':')
        if source in SOURCES and packet.isdecimal() and ordinal.isdecimal() and origin.isascii():
            detail.update(timer_origin=origin, source=source)
    return detail


def _transient(error):
    return isinstance(error, (psycopg.errors.LockNotAvailable, psycopg.errors.QueryCanceled,
                              psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected)) or (
        isinstance(error, OSError) and error.errno in (errno.EINTR, errno.EAGAIN, errno.ETIMEDOUT))


def _gap(db, run_id, at, error, step):
    reason = 'delivery_' + type(error).__name__
    if isinstance(error, DeliveryFault) and error.args and error.args[0] in FAULTS:
        reason = error.args[0]
        if reason == 'delivery_capacity' and len(error.args) == 3:
            # Measure at refusal, before the capture savepoint rolls back.
            step.update(requested_bytes=error.args[1], room_bytes=error.args[2])
    if isinstance(error, (BudgetStop, psycopg.errors.DiskFull)) or (
            isinstance(error, ValueError) and str(error) == 'research_sql_runway'):
        reason = 'decision_capacity'
        if step['operation'] != 'capture':
            step['operation'] = 'consumer'
    if _transient(error):
        reason = 'delivery_transient'
    if reason.endswith('_capacity'):
        step['stage'] = 'budget'
    try:
        # A failed diagnostic (including a pre-173 database) must leave the
        # original class-only insert possible in the publisher's transaction.
        with db.transaction():
            db.execute("""INSERT INTO public.market_delivery_gap(run_id,observed_at,reason,context)
                VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING""", (run_id, at, reason, Jsonb(_context(step))))
    except Exception:  # Optional diagnostics only. The mandatory insert below must succeed.
        db.execute("""INSERT INTO public.market_delivery_gap(run_id,observed_at,reason)
            VALUES(%s,%s,%s) ON CONFLICT DO NOTHING""", (run_id, at, reason))


def blocked(db, run_id):
    return bool(db.execute('SELECT 1 FROM public.market_delivery_gap WHERE run_id=%s',
                           (run_id,)).fetchone())


def _capture(db, run, at, operation, *, source, lane, **inputs):
    if not run or not run.get('markets'):
        return
    if blocked(db, run['id']):
        return
    # A study failure is isolated from paid admission and ordinary Markets.
    # Preserve the last contiguous prefix. An unknown interval fails closed.
    try:
        with db.transaction():
            operation(db, run['id'], max(stamp(at), run['started_at']), source=source, lane=lane, **inputs)
    except (DeliveryFault, ArithmeticError, AttributeError, IndexError, KeyError, TypeError,
            ValueError, OSError, BudgetStop, psycopg.Error) as error:
        _gap(db, run['id'], at, error, dict(operation='capture', stage='publish', source=source, lane=lane))


def controls(db, at, snapshot):
    """Emit only an invalidation under the runtime authority lock. Recovery
    requires subsequent admitted evidence. Never read the board on Stop.
    """
    held = set(snapshot['paused_sources'])
    if snapshot['global_stopped'] or 'sportsgameodds' in held or snapshot['state'] != 'running':
        held.update(availability.VENUES)
    venues = sorted(held.intersection(availability.VENUES))
    if venues:
        _capture(db, availability.active_run(db), at, _append, source='paused', lane='authority',
                 members=[], references=dict(venues=venues), mode=None)


def _reasons(db, members, at):
    paused, pauses, sgo = availability.health(db, at)
    interrupted = availability.interrupted_images(db, members, at)
    for i, head in enumerate(members):
        book = head['book']
        venue = book['venue']
        if not head['active']:
            head['reason'] = book.get('reason') or 'inactive'
        elif venue in paused or 'sportsgameodds' in paused:
            head['reason'] = 'source_paused'
        elif venue in pauses and stamp(book['received_at']) <= pauses[venue]:
            head['reason'] = 'pre_pause_receipt'
        elif i in interrupted or book.get('continuity_lost_at'):
            head['reason'] = 'stream_interrupted'
        elif sgo['interrupted']:
            head['reason'] = 'reference_interrupted'
        event = head['game_link'].get('sgo_event_id')
        rejection = (sgo.get('rejected_events') or {}).get(event)
        through = [stamp(v) for v in (sgo['through'], (rejection or {}).get('received_at')) if v]
        if through:
            head['reference_barrier'] = max(through).isoformat()


def _matching_rows(rows, heads):
    """All exact reciprocal sides plus competing main anchors for these lines."""
    keys = set()
    for head in heads:
        try:
            family, _, strike = trading.math.reference_key(head['record'])
        except (ArithmeticError, ValueError, TypeError, KeyError):
            continue
        keys.add((family, strike))
    selected = []
    for row in rows:
        q = row['facts']
        if q['venue'] not in trading.math.BEST_BOOKS:
            continue
        try:
            strike = target(q['market'], q.get('canonical_side', q['side']), q['line'])
        except (ArithmeticError, ValueError, TypeError, KeyError):
            continue
        if q.get('alternate') is False or (q['market'], strike) in keys:
            selected.append(row)
    return selected


def _batch(db, run_id, at, heads, rows, mode, source, lane):
    _reasons(db, heads, at)
    by_event = defaultdict(list)
    for index, head in enumerate(heads):
        # A definitive rejection can only close an interval. Keep the
        # original deadline inputs (expiry takes precedence), order and ID,
        # without transporting a book and reference slate we cannot value.
        if reason := head.get('reason') or head['book'].get('reason'):
            book = {k: v for k, v in head['book'].items() if k.endswith('_valid_until')}
            heads[index] = dict(view=head['view'], reason=reason, book=book,
                                game_link=dict(sgo_start=head['game_link'].get('sgo_start')))
        elif event := head['game_link'].get('sgo_event_id'):
            by_event[event].append(head)
    refs = {}
    for event, group in by_event.items():
        if event not in rows and source != 'exchange':
            rows[event] = trading.read_event(db, event, bookmakers=trading.math.BEST_BOOKS, dashboard=True)
        refs[event] = _matching_rows(rows[event], group)
    _append(db, run_id, at, source, lane, heads, refs, mode)


def exchange(db, run, at, payloads, cache, mode, lane):
    if not payloads or not run or not run.get('markets'):
        return
    heads = []
    for p in payloads:
        # Revaluation reconstructs the rest from the raw evidence.
        view = {k: p['row'][k] for k in ('id', 'revision', 'kickoff')}
        heads.append(dict(view=view, active=p['book'].get('reason') not in trading.WITHDRAWALS,
                          book=p['book'], record=p['record'], game_link=p['game_link']))
    rows = {event: values[1] for (event, _), values in cache.items() if event}
    _capture(db, run, at, _batch, source='exchange', lane=lane or 'shared',
             heads=heads, rows=rows, mode=mode)


def _snapshot(db, run_id, at, source, events, lane='shared'):
    # SGO has already accepted a complete page under the publication fence.
    # Include every market in the affected game. A new main line can change
    # classification at another strike, even if the latter price did not move.
    event_clause = "AND o.game_link->>'sgo_event_id'=ANY(%s)" if events else ''
    args = (list(availability.VENUES), at, *([list(events)] if events else []))
    mode = fee_mode.read(db)
    games = trading.anchors(db, at)
    cache, identities = {}, {}
    with db.cursor(name='market_delivery_seed') as cursor:
        cursor.execute(f"""SELECT o.book,o.record,o.active,o.game_link,
            jsonb_build_object('id',o.id,'revision',o.snapshot_id,'kickoff',o.record#>>'{{event,scheduled_start}}') AS view
            FROM public.native_trading_offer o
            WHERE o.venue=ANY(%s) AND o.starts_at>%s {event_clause}
            ORDER BY o.canonical_game_id,o.id""", args)
        while heads := cursor.fetchmany(BATCH):
            for head in heads:
                old = head['game_link']
                event = old.get('sgo_event_id')
                if not event:
                    continue
                native = head['record']['event']
                key = trading.hashed([native, old])
                if key not in identities:
                    identities[key] = trading.link(native, games, prior=old)
                current = identities[key]
                if any(old.get(k) != current.get(k) for k in (*trading._DASHBOARD_OCCURRENCE, 'status')):
                    head['reason'] = 'occurrence_changed'
            _batch(db, run_id, at, heads, cache, mode, source, lane)


def _source_change(db, run_id, at, source, lane):
    # A status message carries no new prices. Invalidate both venues in
    # order, without copying every book and reference at collector restart.
    # A return to service waits for an actual price publication.
    if availability.health(db, at)[2]['interrupted']:
        _append(db, run_id, at, source, lane, [], dict(venues=list(availability.VENUES)), None)


def reference_status(db, at):
    _capture(db, availability.active_run(db), at, _source_change, source='reference_status', lane='authority')


def revalue(db, at, source, events=None):
    _capture(db, availability.active_run(db), at, _snapshot, source=source, lane='shared', events=events)


def start(db, run_id, at, *, fresh_only=False):
    """Called inside Start under exclusive publication admission."""
    from app.collection.runtime_status import AUTHORITY_LOCK
    db.execute("SELECT pg_advisory_xact_lock_shared(%s)", (AUTHORITY_LOCK,))
    db.execute("""INSERT INTO public.market_delivery_cursor
        SELECT %s,lane,endpoint,0 FROM unnest(%s::text[]) lanes(lane)
        CROSS JOIN unnest(ARRAY['published','consumed']) endpoints(endpoint)""", (run_id, list(LANES)))
    try:
        if not fresh_only:
            _snapshot(db, run_id, stamp(at), 'start', None)
        _check_budget(db)
    except (DeliveryFault, BudgetStop, ValueError, OSError) as error:
        from app.research.workspace import SelectionError
        raise SelectionError('Cannot enable Paper Trading. Check evidence storage and Markets inputs.') from error


def frontier(db, run_id):
    return [(r['lane'], r['position']) for r in db.execute("""SELECT lane,position
        FROM public.market_delivery_cursor WHERE run_id=%s AND endpoint='published' ORDER BY lane""", (run_id,))]


def drained(db, run_id):
    """Require both endpoints of every lane and no remaining work in this period."""
    pairs = db.execute("""SELECT lane FROM public.market_delivery_cursor WHERE run_id=%s
        GROUP BY lane HAVING count(*)=2 AND min(position)=max(position)""", (run_id,))
    if {r['lane'] for r in pairs} != set(LANES):
        return False
    return not db.execute("""SELECT 1 FROM public.market_delivery WHERE run_id=%s
        UNION ALL SELECT 1 FROM public.market_delivery_timer WHERE run_id=%s LIMIT 1""",
        (run_id, run_id)).fetchone()


def pending(db, run_id, offer_id=None):
    if offer_id:
        offers = [offer_id] if isinstance(offer_id, str) else offer_id
        return bool(db.execute("""SELECT 1 FROM public.market_delivery
            WHERE run_id=%s AND (offers && %s::text[] OR lane='authority')
            UNION ALL SELECT 1 FROM public.market_delivery_timer
            WHERE run_id=%s AND offer_id=ANY(%s) AND due_at<=clock_timestamp() LIMIT 1""",
            (run_id, offers, run_id, offers)).fetchone())
    return bool(db.execute("""SELECT 1 FROM public.market_delivery WHERE run_id=%s
        UNION ALL SELECT 1 FROM public.market_delivery_timer t JOIN public.availability_run r ON r.id=t.run_id
        WHERE run_id=%s AND (due_at<=clock_timestamp() OR r.stopped_at IS NOT NULL) LIMIT 1""",
        (run_id, run_id)).fetchone())


def _expiry(head, reviewer=False):
    # Stale execution quotes do not expire an accepted Markets observation.
    # Identity, market phase, terms and fee validity still constrain it.
    book = head['book']
    start = stamp(head['view']['kickoff'])
    if linked := head['game_link'].get('sgo_start'):
        start = min(start, stamp(linked))
    limits = [(start, 'kickoff') if reviewer else (start - main_first.CLOSE, 'purchase_closed')]
    for key in ('lifecycle_valid_until', 'terms_valid_until', 'identity_valid_until',
                'phase_valid_until', 'fee_valid_until'):
        if book.get(key):
            limits.append((stamp(book[key]), key.removesuffix('_valid_until') + '_expired'))
    return start, min(limits)


def _observe(db, run, state, at, cause, step):
    from .market_opportunities import observe

    step['stage'] = 'valuation'
    head, mode, rows = state['head'], state['mode'], state['rows']
    rules = run.get('rules')
    start, (end, expired) = _expiry(head, bool(rules))
    link = head['game_link']
    event = link.get('sgo_event_id')
    reason = head.get('reason') or head['book'].get('reason')
    inputs = trading.reference_inputs(event, rows, at, kickoff=stamp(link['sgo_start'])
                                      if link.get('sgo_start') else None)
    if not mode['enabled'] and not rules:
        reason = 'fees_disabled'
    if not reason and (barrier := head.get('reference_barrier')):
        step['stage'] = 'reference_cutoff'
        ref, _, _ = trading.reference(head['record'], link, inputs, at=at)
        checked = _reference_checked_at(ref) if ref else None
        if not checked or stamp(checked) <= stamp(barrier):
            reason = 'reference_interrupted'
    if at >= end:
        reason = expired
    step['stage'] = 'record_observation'
    excluded = observe(db, run, head, inputs, at, mode, cause, reason=reason)
    if reason or at >= end:
        return None
    if rules:
        if not isinstance(excluded, dict):
            return None
        end = min(end, stamp(excluded['valid_until']))
        state['end'] = end.isoformat()
        # Persist only a compact expiry for a line outside the configured
        # scope. A rule edit publishes a new complete snapshot.
        reason = excluded['exclusion']
        if reason in ('main_not_open', 'alternate_not_open'):
            name = reason.removesuffix('_not_open') + '_minutes'
        elif not reason or excluded['uncertain']:
            name = 'stop_minutes'
        else:
            return end
        boundary = start - timedelta(minutes=rules[name])
        return min(boundary, end) if at < boundary else end
    if excluded in ('main_not_open', 'alternate_not_open'):
        opening = start - main_first.OPEN[excluded.removesuffix('_not_open')]
        return opening if opening < end else None
    return None if excluded else end


def _save_timer(db, run_id, offer, state, due, origin, prior=None):
    if due is None:
        if prior:
            db.execute('DELETE FROM public.market_delivery_timer WHERE run_id=%s AND offer_id=%s',
                       (run_id, offer))
        return
    # Once no further opening is due only an ID and a close reason
    # are needed. Do not retain negative book history through cutoff.
    _, (end, expired) = _expiry(state['head'], 'end' in state)
    if 'end' in state and stamp(state['end']) < end:
        end, expired = stamp(state['end']), 'valuation_expired'
    venue = state['head']['book']['venue']
    data, digest = _pack({'close': expired} if due == end else state)
    db.execute("""INSERT INTO public.market_delivery_timer
        (run_id,offer_id,venue,due_at,origin,witness,digest) VALUES(%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(run_id,offer_id) DO UPDATE SET venue=excluded.venue,due_at=excluded.due_at,
        origin=excluded.origin,witness=excluded.witness,digest=excluded.digest""",
        (run_id, offer, venue, due, origin, data, digest))


def _advance(db, run, timer, until, step, *, inclusive):
    due = timer['due_at']
    if due > until or (not inclusive and due == until):
        return
    previous = step.copy()
    step.clear()
    step.update(operation='timer', stage='decode', timer_origin=timer['origin'])
    state = _unpack(timer)
    while due and (due < until or (inclusive and due == until)):
        cause = f"{timer['origin']}:boundary:{due.isoformat()}"
        step['stage'] = 'boundary'
        if 'close' in state:
            from .market_opportunities import observe
            observe(db, run, dict(view=dict(id=timer['offer_id'])), None, due,
                    None, cause, reason=state['close'])
            due = None
        else:
            due = _observe(db, run, state, due, cause, step)
    if inclusive:
        step['stage'] = 'save_timer'
        _save_timer(db, run['id'], timer['offer_id'], state, due, timer['origin'], timer)
    step.clear()
    step.update(previous)


def _apply(db, run, packet, step):
    step['stage'] = 'decode'
    witness = _unpack(packet)
    members, rows = witness['heads'], witness['references']
    step['stage'] = 'apply'
    if packet['lane'] == 'authority':
        from .market_opportunities import observe
        venues = rows['venues']
        reason = 'reference_interrupted' if packet['source'] == 'reference_status' else 'source_paused'
        for t in db.execute("""SELECT * FROM public.market_delivery_timer
                WHERE run_id=%s AND venue=ANY(%s) ORDER BY offer_id""", (run['id'], venues)):
            _advance(db, run, t, packet['accepted_at'], step, inclusive=False)
            observe(db, run, dict(view=dict(id=t['offer_id'])), None, packet['accepted_at'],
                    None, f"{packet['source']}:{packet['id']}", reason=reason)
        db.execute("DELETE FROM public.market_delivery_timer WHERE run_id=%s AND venue=ANY(%s)",
                   (run['id'], venues))
        return
    timers = {t['offer_id']: t for t in db.execute("""SELECT * FROM public.market_delivery_timer
        WHERE run_id=%s AND offer_id=ANY(%s)""", (run['id'], packet['offers']))}
    # A committed batch may visit the same offer more than once. Apply all
    # accepted states in ingress order, saving only the final successor timer.
    latest = {}
    at = packet['accepted_at']
    for ordinal, head in enumerate(members):
        step.update(stage='member', ordinal=ordinal)
        offer = head['view']['id']
        if offer not in latest and offer in timers:
            _advance(db, run, timers[offer], at, step, inclusive=False)
        event = head['game_link'].get('sgo_event_id')
        state = dict(head=head, rows=_matching_rows(rows.get(event, []), [head]), mode=witness['mode'])
        origin = f"{packet['source']}:{packet['id']}:{ordinal}"
        due = _observe(db, run, state, at, origin, step)
        latest[offer] = state, due, origin, ordinal
    for offer, (state, due, origin, ordinal) in latest.items():
        step.update(stage='save_timer', ordinal=ordinal)
        _save_timer(db, run['id'], offer, state, due, origin, timers.get(offer))


def _read(db, run, at, step):
    run_id = run['id']
    # One run has a single game-comparison consumer. It must never overtake a
    # locked predecessor. Skip the whole cut if another worker owns it.
    cursors = db.execute("""SELECT lane,position FROM public.market_delivery_cursor
        WHERE run_id=%s AND endpoint='consumed' ORDER BY lane FOR UPDATE SKIP LOCKED""",
        (run_id,)).fetchall()
    if len(cursors) != len(LANES):
        if db.execute("""SELECT count(*) n FROM public.market_delivery_cursor
                WHERE run_id=%s AND endpoint='consumed'""", (run_id,)).fetchone()['n'] != len(LANES):
            raise DeliveryFault('delivery_cursor_missing')
        return False
    positions = {r['lane']: r['position'] for r in cursors}
    deadline = monotonic() + TURN_SECONDS
    packets = db.execute("""SELECT * FROM public.market_delivery
        WHERE run_id=%s ORDER BY id LIMIT %s""", (run_id, TURN)).fetchall()
    yielded = False
    for count, packet in enumerate(packets, 1):
        lane = packet['lane']
        step.clear()
        step.update(operation='packet', stage='predecessor', packet=packet['id'], lane=lane,
                    source=packet['source'], predecessor=packet['predecessor'])
        if positions.get(lane) != packet['predecessor']:
            raise DeliveryFault('delivery_missing_predecessor')
        step['stage'] = 'apply'
        _apply(db, run, packet, step)
        positions[lane] = packet['id']
        # Commit a contiguous prefix before yielding to worker maintenance.
        # A short read is evidence of a missing predecessor only if the
        # entire fetched prefix was applied.
        if count < len(packets) and monotonic() >= deadline:
            packets = packets[:count]
            yielded = True
            break
    step.clear()
    step.update(operation='consumer', stage='acknowledge')
    if packets:
        db.execute("DELETE FROM public.market_delivery WHERE id=ANY(%s)", ([p['id'] for p in packets],))
        from . import paper_health
        has_clock = paper_health.installed(db)
        for lane in {p['lane'] for p in packets}:
            if not has_clock:
                db.execute("""UPDATE public.market_delivery_cursor SET position=%s
                    WHERE run_id=%s AND lane=%s AND endpoint='consumed'""", (positions[lane], run_id, lane))
                continue
            db.execute("""UPDATE public.market_delivery_cursor SET position=%s,consumed_at=clock_timestamp()
                WHERE run_id=%s AND lane=%s AND endpoint='consumed'""", (positions[lane], run_id, lane))
    published = dict(frontier(db, run_id))
    if yielded or positions != published:
        if not yielded and len(packets) < TURN:
            step['stage'] = 'predecessor'
            missing = [lane for lane in LANES if positions.get(lane) != published.get(lane)]
            if len(missing) == 1:
                step['lane'] = missing[0]
            raise DeliveryFault('delivery_missing_predecessor')
        step['stage'] = 'budget'
        _check_budget(db, draining=True)
        return False
    if gap := db.execute("SELECT * FROM public.market_delivery_gap WHERE run_id=%s", (run_id,)).fetchone():
        availability.gap(db, run, 'all', gap['reason'], since=gap['observed_at'])
        at = min(at, gap['observed_at'])
    stopped = run.get('stopped_at')
    if stopped:
        at = min(at, stopped)
    step['stage'] = 'timers'
    timers = db.execute("""SELECT * FROM public.market_delivery_timer
        WHERE run_id=%s AND (due_at<%s OR (due_at=%s AND %s)) ORDER BY due_at,offer_id LIMIT %s""",
        (run_id, at, at, not (gap or stopped), TURN * BATCH)).fetchall()
    for index, timer in enumerate(timers):
        if index and monotonic() >= deadline:
            step['stage'] = 'budget'
            _check_budget(db, draining=True)
            return False
        _advance(db, run, timer, at, step, inclusive=not (gap or stopped))
        if gap or stopped:
            db.execute('DELETE FROM public.market_delivery_timer WHERE run_id=%s AND offer_id=%s',
                       (run_id, timer['offer_id']))
    if timers or packets:
        step['stage'] = 'budget'
        _check_budget(db, draining=True)
    if len(timers) == TURN * BATCH:
        return False
    if stopped or gap:
        step['stage'] = 'timers'
        db.execute("DELETE FROM public.market_delivery_timer WHERE run_id=%s", (run_id,))
    return not gap


def _check_budget(db, *, draining=False):
    from .market_opportunities import decision_space_full

    # A full ingress queue must still be consumable. Reserve 96 MiB for
    # drainage at capture and leave the final SQL/disk floors intact.
    if not draining:
        _capacity(db, 0)
    storage.require_sql_runway(db, (8 if draining else 32) * storage.MIB)
    if decision_space_full(db):
        raise DeliveryFault('decision_capacity')


def retryable(db, run_id):
    """Unknown, damaged or incomplete evidence stays blocked."""
    return bool(db.execute("""SELECT 1 FROM public.market_delivery_gap g
        WHERE g.run_id=%s AND ((g.reason IN ('decision_capacity','delivery_capacity')
                AND g.context->>'stage'='budget') OR g.reason='delivery_transient')
        AND g.context @> '{"rolled_back":true}'
        AND g.context->>'operation' IN ('consumer','capture')
        AND NOT EXISTS (SELECT FROM public.availability_gap a WHERE a.run_id=g.run_id
            AND a.reason='delivery_recovery_failed' AND a.ended_at IS NULL)""", (run_id,)).fetchone())


def drain(db, run, at):
    """Commit the durable effect and acknowledgement together, without HTTP."""
    halted = db.execute("""SELECT 1 FROM public.availability_gap WHERE run_id=%s
            AND reason='delivery_halted' AND ended_at IS NULL""", (run['id'],)).fetchone()
    if halted:
        if not retryable(db, run['id']) or drained(db, run['id']):
            return False
        try:
            _check_budget(db, draining=True)
        except (DeliveryFault, BudgetStop, ValueError, OSError):
            return False
    # Keep only the current operation outside the SQL savepoint. Successful
    # nested timers restore their caller. A rollback leaves the failing step.
    step = dict(operation='consumer', stage='read')
    try:
        with db.transaction():
            return _read(db, run, stamp(at), step)
    except (psycopg.errors.LockNotAvailable, psycopg.errors.QueryCanceled,
            psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected):
        # Durable inputs remain pending. Retry on the next worker transaction.
        return False
    except (DeliveryFault, ArithmeticError, AttributeError, IndexError, KeyError, TypeError,
            ValueError, OSError, BudgetStop, zlib.error, psycopg.DataError,
            psycopg.IntegrityError, psycopg.errors.DiskFull) as error:
        # Keep unacknowledged evidence for explicit recovery. A bad packet
        # must not repeatedly exhaust resources or let later checks through.
        if _transient(error):
            return False
        if blocked(db, run['id']) and not (
                isinstance(error, (BudgetStop, psycopg.errors.DiskFull))
                or isinstance(error, ValueError) and str(error) == 'research_sql_runway'
                or isinstance(error, DeliveryFault) and error.args[0] in ('delivery_capacity','decision_capacity')):
            availability.gap(db, run, 'all', 'delivery_recovery_failed')
        elif blocked(db, run['id']) and retryable(db, run['id']):
            # The first gap is insert-only. Distinguish a known second
            # budget refusal from an unexplained historical consumer halt.
            availability.gap(db, run, 'all', 'delivery_retry_budget')
        _gap(db, run['id'], at, error, step)
        availability.gap(db, run, 'all', 'delivery_halted')
        return False
