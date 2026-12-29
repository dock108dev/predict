"""Bounded committed runtime status and acknowledged cross-process controls.

A heartbeat proves only owner liveness. It never changes any source clock or
quote authority. Readers fail closed after HEARTBEAT_SECONDS without a write.
"""
from base64 import b64decode, b64encode
from copy import deepcopy
from datetime import datetime, timezone, timedelta
from hashlib import sha256
import json
import os
from uuid import uuid4
import zlib
from psycopg.types.json import Jsonb
from app.storage.store import connect
from .current_policy import DEFAULT, RETIRED_ODDS_SOURCE

HEARTBEAT_SECONDS = 8
COMMAND_SECONDS = 12
CONTROL_EXPIRED = dict(error='data_runtime_control_expired',
                       reason='Control expired before it started.')
CONTROL_REPLACED = dict(error='runtime_conflict',
                        reason='The owning runtime changed before this control started.')
CONTROL_UNKNOWN = dict(error='data_runtime_control_unknown',
                       reason='The owning runtime changed after the claim; inspect status before retrying.')
LATEST_RECEIPT_SQL = 'SELECT received_at FROM public.market_pull_receipt ORDER BY received_at DESC LIMIT 1'
# Ninety family cells retain latest/last-success inventory and account evidence.
STATUS_BYTES = 1024 * 1024
# Bound expanded bytes per section independently from the committed heartbeat size.
STATUS_SECTION_BYTES = 2 * STATUS_BYTES
STATUS_SECTIONS = ('coverage', 'quota', 'sources')
RUNTIME_LOCK = 120013
AUTHORITY_LOCK = 120015
NOVIG_INTERRUPTED_THROUGH = 'novig_dashboard_interrupted_through'
QUOTE_INTERRUPTION_TIMES = 'quote_lane_interruptions'

# Acknowledged source pauses invalidate earlier HTTP books even across a
# collector restart. Older commands predate the separate claim timestamp.
HTTP_PAUSE_SOURCES = ('kalshi', 'polymarket_us')
LATEST_HTTP_PAUSES_SQL = f"""SELECT DISTINCT ON (body->>'source') id,body->>'source' AS source,
    COALESCE(started_at,created_at) AS paused_at
    FROM public.data_runtime_command WHERE state='acknowledged' AND action='pause'
      AND body->>'source' IN {HTTP_PAUSE_SOURCES}
    ORDER BY body->>'source',COALESCE(started_at,created_at) DESC,id DESC"""

NOVIG_WATERMARK_SQL = f"""COALESCE((data_runtime.status->>'{NOVIG_INTERRUPTED_THROUGH}')::timestamptz,
    (SELECT COALESCE(feed->>'last_accepted_at',feed->>'first_attempt_at',feed->>'last_attempt_at')::timestamptz
     FROM jsonb_array_elements(data_runtime.status#>'{{worker_health,feeds}}') feed
     WHERE feed->>'provider'='novig' AND feed->>'owner'='dashboard_collector'
       AND feed->>'state' IN ('stalled','failed','retrying','unavailable') LIMIT 1))"""


def novig_runtime_gap(at):
    # A healthy collector can rotate through quiet markets for many minutes.
    # Its *own* expired heartbeat or an explicit control is a distinct event.
    # An unrelated runtime (e.g. a sportsbook-only collector) provides
    # no Novig heartbeat. Explicit controls always apply.
    return f"""(data_runtime.global_stopped OR data_runtime.paused_sources ?| ARRAY['novig','{RETIRED_ODDS_SOURCE}']
        OR ((NOT data_runtime.dispatch OR data_runtime.state NOT IN ('running','starting')
             OR data_runtime.heartbeat_at<({at})::timestamptz-interval '{HEARTBEAT_SECONDS} seconds')
            AND (data_runtime.config->>'direct_novig_enabled'='true'
                 OR data_runtime.status#>'{{worker_health,feeds}}' @>
                    '[{{"provider":"novig","owner":"dashboard_collector"}}]'::jsonb))) IS TRUE"""


# Preserve the last confirmed interruption across receiving heartbeats and
# process restarts. Only offer-specific evidence can clear the quote's gate.
_NOVIG_WATERMARK = f"""jsonb_strip_nulls(jsonb_build_object('{NOVIG_INTERRUPTED_THROUGH}',
    GREATEST({NOVIG_WATERMARK_SQL}, %s::timestamptz,
             CASE WHEN {novig_runtime_gap('%s')} THEN %s::timestamptz END)))"""


def _quote_watermarks(incoming):
    # Keep the newest interruption for each lane across restarts and delayed
    # heartbeats. Only the four lane clocks survive a worker generation.
    return f"""jsonb_build_object('{QUOTE_INTERRUPTION_TIMES}', COALESCE((
        SELECT jsonb_object_agg(lane, interrupted_at) FROM (
            SELECT lane, max(interrupted_at::timestamptz) AS interrupted_at FROM (
                SELECT key AS lane, value AS interrupted_at FROM
                    jsonb_each_text(COALESCE(data_runtime.status->'{QUOTE_INTERRUPTION_TIMES}', '{{}}'::jsonb))
                UNION ALL
                SELECT key, value FROM jsonb_each_text({incoming})
            ) observed GROUP BY lane
        ) newest
    ), '{{}}'::jsonb))"""


def clock():
    return datetime.now(timezone.utc)


def _stamp(value):
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def _runtime_healthy(row, at):
    return (row is not None and row['state'] in ('running', 'starting')
            and 0 <= (at - _stamp(row['heartbeat_at'])).total_seconds() <= HEARTBEAT_SECONDS)


def _restore_quote_interruptions(lanes, interruptions):
    from .runtime_work import QUOTE_LANE_PROVIDERS

    # A starting runtime can publish controls before its worker is attached.
    # Keep the interruption visible during that handoff.
    for name in interruptions.keys() & QUOTE_LANE_PROVIDERS.keys():
        lanes.setdefault(name, dict(provider=QUOTE_LANE_PROVIDERS[name], state='starting'))
    for name, row in lanes.items():
        times = (row.get('interrupted_through'), interruptions.get(name))
        latest = max((_stamp(value) for value in times if value), default=None)
        if latest:
            row['interrupted_through'] = latest.astimezone(timezone.utc).isoformat()


def read_quote_lanes(db, at=None):
    """Read the owner-facing lane clocks without opening the large status sections."""
    from .runtime_work import apply_lane_controls

    row = db.execute(f"""SELECT state, heartbeat_at, dispatch, paused_sources, global_stopped,
        status#>'{{worker_health,quote_lanes}}' AS quote_lanes,
        (SELECT state->'rejected_events' FROM public.current_source_status
         WHERE venue='sportsgameodds') AS reference_barriers,
        status->'{QUOTE_INTERRUPTION_TIMES}' AS interruptions FROM data_runtime WHERE singleton""").fetchone()
    if row is None:
        return {}
    lanes = row['quote_lanes'] or {}
    if row.get('reference_barriers') and 'sportsgameodds' in lanes:
        lanes['sportsgameodds']['reference_barriers'] = row['reference_barriers']
    age = ((clock() if at is None else _stamp(at)) - _stamp(row['heartbeat_at'])).total_seconds()
    healthy = 0 <= age <= HEARTBEAT_SECONDS and row['state'] in ('running', 'starting')
    _restore_quote_interruptions(lanes, row['interruptions'] or {})
    apply_lane_controls(lanes, dict(healthy=healthy, active=healthy and row['dispatch'],
                        paused_sources=row['paused_sources'], global_stopped=row['global_stopped']))
    return lanes


def read_sgo_refresh(db, at=None):
    row = db.execute("""SELECT runtime_id,state,heartbeat_at,dispatch,paused_sources,global_stopped,
        config->>'aggregate_provider' AS provider,
        status#>'{worker_health,diagnostics,manual_reference_refresh}' AS refresh
        FROM data_runtime WHERE singleton""").fetchone()
    healthy = _runtime_healthy(row, clock() if at is None else _stamp(at))
    enabled = (healthy and row['dispatch'] and not row['global_stopped']
               and row['provider'] == 'sportsgameodds' and 'sportsgameodds' not in row['paused_sources'])
    return dict(enabled=bool(enabled), runtime_id=row['runtime_id'] if row else None,
                refresh=row['refresh'] if healthy else None)


def _pack_status_sections(status):
    sections = {}
    for key in STATUS_SECTIONS:
        if key == 'sources' and len(json.dumps(status, separators=(',', ':')).encode()) <= STATUS_BYTES:
            continue
        if status.get(key) is None:
            continue
        raw = json.dumps(status[key], separators=(',', ':')).encode()
        if len(raw) > STATUS_SECTION_BYTES:
            continue
        encoded = b64encode(zlib.compress(raw, level=1)).decode('ascii')
        if len(encoded) < len(raw):
            sections[key] = encoded
            del status[key]
            status['compressed_sections'] = sections
    if sections:
        status['compressed_sections'] = sections
        status['status_retention']['lossless_sections'] = sorted(sections)


def _unpack_status_sections(status):
    for key, encoded in status.pop('compressed_sections', {}).items():
        if key not in STATUS_SECTIONS or key in status or len(encoded) > STATUS_BYTES:
            raise ValueError('data_runtime_status_section_invalid')
        decoder = zlib.decompressobj()
        raw = decoder.decompress(b64decode(encoded, validate=True), STATUS_SECTION_BYTES + 1)
        if len(raw) > STATUS_SECTION_BYTES or not decoder.eof or decoder.unused_data:
            raise ValueError('data_runtime_status_section_invalid')
        status[key] = json.loads(raw)


def read_runtime(db, at=None, *, ordinary_authority=False):
    """Read committed facts, with bounded death detection independent of app life."""
    if ordinary_authority:
        row = db.execute("""SELECT runtime_id, owner_pid, heartbeat_at, state, config, source_status,
            dispatch, revision, paused_sources, global_stopped,
            CASE WHEN config->>'aggregate_provider'='sportsgameodds'
                 THEN jsonb_build_object('background_calculations', status->'background_calculations')
                 ELSE status END AS status
            FROM data_runtime WHERE singleton=true""").fetchone()
    else:
        row = db.execute('SELECT * FROM data_runtime WHERE singleton=true').fetchone()
    if row is None:
        return dict(healthy=False, active=False, dispatch=False, runtime_id=None,
                    config={}, states={}, revision=0, service_state='unavailable',
                    heartbeat_at=None, reason_code='data_runtime_absent')
    now = _stamp(at) if at is not None else clock()
    healthy = _runtime_healthy(row, now)
    states = deepcopy(row['source_status'])
    status = deepcopy(row['status'])
    _unpack_status_sections(status)
    # A collector restart clears its diagnostic cache, but not accepted receipt
    # history. Availability follows the heartbeat; the last valid receipt remains
    # a separately owned durable fact, including while collection is waiting.
    sgo_panels = [panel for panel in status.get('sources', [])
                  if panel.get('provider') == 'sportsgameodds']
    if sgo_panels and db.execute("SELECT to_regclass('public.market_pull_receipt') r").fetchone()['r']:
        latest = db.execute(LATEST_RECEIPT_SQL).fetchone()
        receipt = latest['received_at'] if latest else None
        for panel in sgo_panels:
            previous = panel.get('last_valid_receipt_at')
            if receipt is not None and (not previous or receipt > _stamp(previous)):
                panel.update(last_valid_receipt_at=receipt.isoformat(),
                             last_valid_receipt_basis='accepted_acquisition_receipt')
        for feed in status.get('worker_health', {}).get('feeds', ()):
            previous = feed.get('last_accepted_at')
            if (feed['provider'] == 'sportsgameodds' and receipt is not None
                    and (not previous or receipt > _stamp(previous))):
                feed['last_accepted_at'] = receipt.isoformat()
    for panel in status.get('sources',[]):
        revoked=not healthy or not row['dispatch'] or row['global_stopped'] or panel.get('provider') in row['paused_sources']
        sync=panel.get('metrics',{}).get('synchronization')
        if revoked and sync:
            sync.update(state='disconnected',current=False,continuity_intact=False,reason='runtime_authority_unavailable')
    if not healthy:
        for state in states.values():
            state.update(state='unavailable', reason_code='data_runtime_unhealthy',
                         reason='Background data runtime is stopped or its heartbeat expired.')
    if status.get('worker_health') or status.get(QUOTE_INTERRUPTION_TIMES):
        from .runtime_work import apply_controls
        work = status.setdefault('worker_health', {})
        _restore_quote_interruptions(work.setdefault('quote_lanes', {}), status.get(QUOTE_INTERRUPTION_TIMES, {}))
        apply_controls(work, dict(healthy=healthy, active=healthy and row['dispatch'],
                                  paused_sources=row['paused_sources'], global_stopped=row['global_stopped']))
    reason = None
    if not healthy:
        reason = 'data_runtime_unhealthy'
    elif row['state'] == 'running' and not row['dispatch'] and not row['global_stopped'] and row['config'].get('enabled'):
        reason = 'data_runtime_not_dispatching'
    return dict(healthy=healthy, active=healthy and row['dispatch'],
                dispatch=healthy and row['dispatch'], runtime_id=row['runtime_id'],
                config=deepcopy(row['config']), states=states, revision=row['revision'],
                heartbeat_at=_stamp(row['heartbeat_at']).astimezone(timezone.utc).isoformat(),
                service_state=row['state'] if healthy else 'unavailable',
                calculations=deepcopy(row['status'].get('background_calculations') or {}),
                reason_code=reason,
                status=status, paused_sources=row['paused_sources'],
                global_stopped=row['global_stopped'], owner_pid=row['owner_pid'])


def runtime_identity(value):
    """Capture control identity without renewing authority on a routine heartbeat."""
    return dict(**{k: value.get(k) for k in (
        'runtime_id', 'active', 'healthy', 'config', 'paused_sources', 'global_stopped', 'service_state')},
        observation_state=value.get('calculations', {}).get('observations', 'running'),
        calculation_state=value.get('calculations', {}).get('board', 'running'))


def source_states(committed, owner):
    """Committed ingress beats a delayed heartbeat; explicit controls still win."""
    states = dict(owner.get('states', {}))
    states.update(committed)
    for venue, state in list(states.items()):
        if not owner.get('healthy'):
            states[venue] = dict(state, state='unavailable', reason_code='data_runtime_unhealthy')
        elif owner.get('global_stopped') or venue in owner.get('paused_sources', []):
            states[venue] = dict(state, state='stopped', reason_code='updates_stopped')
        elif owner.get('reason_code') == 'data_runtime_not_dispatching':
            states[venue] = dict(state, state='unavailable', reason_code=owner['reason_code'])
        elif not owner.get('active'):
            states[venue] = dict(state, state='stopped', reason_code='updates_stopped')
    return states


class RuntimeState:
    def __init__(self, connector=connect):
        self.connector = connector
        self.started_at = clock()
        self.novig_notice = None

    def retained_controls(self):
        with self.connector() as db:
            row = db.execute('SELECT paused_sources,global_stopped FROM data_runtime WHERE singleton=true').fetchone()
        return (set(row['paused_sources']), row['global_stopped']) if row else (set(), False)

    def write(self, service, *, state='running', paused_sources=(), global_stopped=False):
        self.write_snapshot(self.snapshot(service, state=state, paused_sources=paused_sources,
                                          global_stopped=global_stopped))

    def snapshot(self, service, *, state='running', paused_sources=(), global_stopped=False, accounting=None):
        """Copy loop-owned state before any asynchronous database work."""
        # CurrentService projects only local bounded vocabulary and validated
        # configuration; exception text is never added to this persisted view.
        status = service.status() if accounting is None else service.status(accounting=accounting)
        status['issues'] = status.get('issues', [])[-32:]
        status['exclusions'] = status.get('exclusions', [])[-100:]
        status['status_retention'] = dict(issue_limit=32, exclusion_limit=100,
                                         note='Compact latest status; bounded local diagnostic records retain additional issues.')
        # Source panels already retain these exact structured diagnostics.
        # Repeating discovery/identity/coverage lists in the legacy root metrics
        # can exceed the heartbeat bound after a valid broad acquisition and
        # terminate every source. Keep counters here and full details once.
        panels={p.get('provider'):p.get('metrics',{}) for p in status.get('sources',[])}
        if isinstance(status.get('metrics'),dict):
            status['metrics']={provider:{key:value for key,value in metrics.items()
                if not (isinstance(value,(dict,list)) and key in panels.get(provider,{})
                        and panels[provider][key]==value)}
                for provider,metrics in status['metrics'].items()}
            status['status_retention']['structured_metrics_location']='sources[].metrics; exact repeated root details omitted'
        # Retain the most recent delivery examples in the cross-process report.
        # The worker keeps the full timing ring. Source coverage, quota records
        # and publication inputs have independent owners and retain every row.
        delivery_samples = {}
        for panel in status.get('sources', []):
            metrics = panel.get('metrics', {})
            samples = metrics.get('delivery_trace', [])
            if len(samples) > 16:
                delivery_samples[panel['provider']] = dict(available=len(samples), retained=16)
                panel['metrics'] = dict(metrics, delivery_trace=samples[-16:])
        if delivery_samples:
            status['status_retention']['delivery_samples'] = delivery_samples
        status['background_calculations'] = deepcopy(getattr(service, 'background_calculations', {}))
        status['background_work'] = deepcopy(getattr(service, 'background_work', {}))
        if work := getattr(service, 'worker_health', None):
            status['worker_health'] = deepcopy(work)
            interruptions = {name: row['interrupted_through'] for name, row in work.get('quote_lanes', {}).items()
                             if row.get('interrupted_through')}
            if interruptions:
                status[QUOTE_INTERRUPTION_TIMES] = interruptions
        if status.get('database'):
            status['database']['error'] = 'database_unavailable' if status['database'].get('error') else None
        config = deepcopy(service.config)
        states = deepcopy(service.states)
        # Quote/source receipt clocks remain diagnostics. Only source health and
        # explicit runtime authority change the cross-process control revision.
        from app.storage.observation_publication import health
        material = dict(runtime_id=service.runtime_id, config=config,
                        source_status={key:health(value) for key,value in states.items()},
                        dispatch=bool(service.dispatch), state=state,
                        paused_sources=sorted(paused_sources),global_stopped=bool(global_stopped))
        fingerprint = sha256(json.dumps(material, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        status['data_runtime'] = dict(state=state, heartbeat_timeout_seconds=HEARTBEAT_SECONDS,
                                      paused_sources=sorted(paused_sources), global_stopped=global_stopped)
        if len(json.dumps(status, separators=(',', ':')).encode()) > STATUS_BYTES:
            # Diagnostic examples must not take down otherwise valid acquisition.
            # Accounting, coverage, current source state and control proofs stay
            # exact; their owning records are never pruned by this projection.
            status['issues']=status['issues'][-16:]
            status['exclusions']=status['exclusions'][-20:]
            status['status_retention'].update(issue_limit=16,exclusion_limit=20,
                capacity_compaction='Diagnostic history samples reduced; accounting and coverage unchanged.')
            for panel in status.get('sources',[]):
                metrics=panel.get('metrics',{})
                samples=metrics.get('delivery_trace',[])
                if len(samples)>4:
                    available=delivery_samples.get(panel['provider'],{}).get('available',len(samples))
                    delivery_samples[panel['provider']]=dict(available=available,retained=4)
                    panel['metrics']=dict(metrics,delivery_trace=samples[-4:])
            if delivery_samples:status['status_retention']['delivery_samples']=delivery_samples
        if len(json.dumps(status, separators=(',', ':')).encode()) > STATUS_BYTES:
            # Repeated coverage observations and protected accounting audits
            # can exceed the wire budget together. Keep their exact contents
            # and the existing heartbeat ceiling without suppressing dispatch.
            _pack_status_sections(status)
        if len(json.dumps(status, separators=(',', ':')).encode()) > STATUS_BYTES:
            raise ValueError('data_runtime_status_capacity')
        return dict(runtime_id=service.runtime_id, state=state, status=status, config=config,
                    states=states, dispatch=bool(service.dispatch), fingerprint=fingerprint,
                    paused_sources=sorted(paused_sources), global_stopped=global_stopped)

    def renew_heartbeat(self, runtime_id):
        """Refresh owner liveness independently of the diagnostic status payload."""
        from psycopg.errors import LockNotAvailable
        with self.connector() as db:
            db.execute("SET lock_timeout='100ms'")
            try:
                now = clock()
                return bool(db.execute(f"""UPDATE data_runtime SET heartbeat_at=%s,
                    status=CASE WHEN heartbeat_at<%s THEN status || {_NOVIG_WATERMARK} ELSE status END
                    WHERE singleton AND runtime_id=%s AND state='running'""",
                    (now, now - timedelta(seconds=HEARTBEAT_SECONDS), None, now, now, runtime_id)).rowcount)
            except LockNotAvailable:
                return False

    def write_snapshot(self, value, *, heartbeat=False, terminal=False):
        from psycopg.errors import LockNotAvailable
        from .runtime_work import novig_interruption
        with self.connector() as db:
            if heartbeat:
                # Publication/control serialization uses AUTHORITY_LOCK, so a
                # long publication cannot suppress liveness. Keep the bounded
                # row wait for actual control writes; expiry stays eight seconds.
                db.execute("SET lock_timeout='100ms'")
                now = clock()
                interruption = novig_interruption(value['status'].get('worker_health', {}), observed_at=now)
                quote_interruptions = value['status'].get(QUOTE_INTERRUPTION_TIMES, {})
                try:
                    changed=db.execute(f'''UPDATE data_runtime SET heartbeat_at=%s,
                        source_status=%s,status=%s || {_NOVIG_WATERMARK} || {_quote_watermarks('%s')},dispatch=%s,
                        revision=revision+CASE WHEN fingerprint<>%s THEN 1 ELSE 0 END,
                        fingerprint=%s
                        WHERE singleton AND runtime_id=%s AND state='running'
                        AND paused_sources=%s AND global_stopped=%s''',
                        (now,Jsonb(value['states']),Jsonb(value['status']),
                         interruption,now,now,Jsonb(quote_interruptions),value['dispatch'],
                         value['fingerprint'],value['fingerprint'],value['runtime_id'],
                         Jsonb(value['paused_sources']),value['global_stopped'])).rowcount
                    if changed and interruption and interruption != self.novig_notice:
                        from app.storage.native_trading import DASHBOARD_UPDATES_CHANNEL

                        db.execute("SELECT pg_notify(%s, 'novig_availability')", (DASHBOARD_UPDATES_CHANNEL,))
                        db.commit()
                        self.novig_notice = interruption
                except LockNotAvailable:
                    return False
                return bool(changed)
            with db.transaction():
                if terminal:
                    db.execute("SELECT set_config('statement_timeout', %s, true)",
                               (str(int(DEFAULT['cleanup_seconds'] * 1000)),))
                db.execute('SELECT pg_advisory_xact_lock(%s)', (AUTHORITY_LOCK,))
                # A delayed final report may run after replacement. Compare
                # this generation under the same lock used by startup.
                if terminal and not db.execute("""SELECT 1 FROM data_runtime WHERE singleton
                        AND runtime_id=%s AND started_at=%s AND owner_pid=%s FOR UPDATE""",
                        (value['runtime_id'], self.started_at, os.getpid())).fetchone():
                    return False
                self._write_authority(db, value)

    def _write_authority(self, db, value):
        from .runtime_work import novig_interruption

        status = value['status']
        now = clock()
        interruption = novig_interruption(status.get('worker_health', {}), observed_at=now)
        if interruption:
            status = dict(status, **{NOVIG_INTERRUPTED_THROUGH: interruption})
        db.execute(f'''INSERT INTO data_runtime
            (singleton,runtime_id,owner_pid,started_at,heartbeat_at,state,config,source_status,
             dispatch,status,revision,fingerprint,paused_sources,global_stopped)
            VALUES (true,%s,%s,%s,%s,%s,%s,%s,%s,%s,1,%s,%s,%s)
            ON CONFLICT(singleton) DO UPDATE SET
             runtime_id=excluded.runtime_id,owner_pid=excluded.owner_pid,started_at=excluded.started_at,
             heartbeat_at=excluded.heartbeat_at,state=excluded.state,config=excluded.config,
             source_status=excluded.source_status,dispatch=excluded.dispatch,
             status=excluded.status || {_NOVIG_WATERMARK} ||
                    {_quote_watermarks(f"COALESCE(excluded.status->'{QUOTE_INTERRUPTION_TIMES}', '{{}}'::jsonb)")},
             revision=data_runtime.revision+CASE WHEN data_runtime.fingerprint<>excluded.fingerprint THEN 1 ELSE 0 END,
             fingerprint=excluded.fingerprint,paused_sources=excluded.paused_sources,
             global_stopped=excluded.global_stopped''',
            (value['runtime_id'], os.getpid(), self.started_at, now, value['state'], Jsonb(value['config']),
             Jsonb(value['states']), value['dispatch'], Jsonb(status), value['fingerprint'],
             Jsonb(value['paused_sources']), value['global_stopped'], interruption, now, now))
        from app.storage.market_delivery import controls
        controls(db, now, value)
        from app.storage import odds_archive
        if odds_archive.enabled():
            with odds_archive.capture(db) as archive:
                at = clock().isoformat()
                for feed in sorted(odds_archive.FEEDS):
                    archive.append((feed, odds_archive.runtime_status, (feed,value,at), {}))

    def read(self):
        with self.connector() as db:
            return read_runtime(db)

    def submit(self, runtime_id, action, body):
        if len(json.dumps(body, separators=(',', ':')).encode()) > 8192:
            raise ValueError('data_runtime_control_capacity')
        identity = str(uuid4())
        with self.connector() as db:
            with db.transaction():
                db.execute('SELECT pg_advisory_xact_lock(%s)', (RUNTIME_LOCK + 1,))
                # Submission needs only control authority. Keep workspace diagnostics
                # and their receipt-history lookup out of this serialized section.
                current = db.execute('SELECT runtime_id,state,heartbeat_at FROM data_runtime WHERE singleton').fetchone()
                if not _runtime_healthy(current, clock()) or current['runtime_id'] != runtime_id:
                    raise ValueError('data_runtime_unavailable')
                count = db.execute("SELECT count(*) n FROM data_runtime_command WHERE state='pending'").fetchone()['n']
                if count >= 32:
                    raise ValueError('data_runtime_control_capacity')
                db.execute('''INSERT INTO data_runtime_command(id,runtime_id,action,body,expires_at)
                              VALUES (%s,%s,%s,%s,clock_timestamp()+%s)''',
                           (identity, runtime_id, action, Jsonb(body), timedelta(seconds=COMMAND_SECONDS)))
        return identity

    def result(self, identity):
        with self.connector() as db:
            row = db.execute("""SELECT state,acknowledgment,started_at,expires_at<=clock_timestamp() AS expired
                                FROM data_runtime_command WHERE id=%s""", (identity,)).fetchone()
        if row is None:
            return None
        state, acknowledgment = row['state'], row['acknowledgment']
        if state == 'pending':
            if row['started_at'] is not None:
                state = 'running'
            elif row['expired']:
                state, acknowledgment = 'failed', CONTROL_EXPIRED
        return dict(state=state, acknowledgment=acknowledgment)

    def pending(self, db):
        # A replacement may report a claimed command as uncertain. It must
        # never replay it, since the previous process could have made changes.
        db.execute("""UPDATE data_runtime_command SET state='failed',
            acknowledgment=CASE WHEN started_at IS NOT NULL THEN %s
                WHEN expires_at<=clock_timestamp() THEN %s ELSE %s END
            WHERE state='pending' AND (
                (started_at IS NULL AND expires_at<=clock_timestamp())
                OR runtime_id<>(SELECT runtime_id FROM data_runtime WHERE singleton))""",
            (Jsonb(CONTROL_UNKNOWN), Jsonb(CONTROL_EXPIRED), Jsonb(CONTROL_REPLACED)))
        # The two latest source boundaries count toward the same 64 ACK cap.
        db.execute(f"""WITH pauses AS ({LATEST_HTTP_PAUSES_SQL})
            DELETE FROM data_runtime_command WHERE state<>'pending' AND id NOT IN (
                SELECT c.id FROM data_runtime_command c LEFT JOIN pauses p ON p.id=c.id
                WHERE c.state<>'pending'
                ORDER BY (p.id IS NOT NULL) DESC,c.created_at DESC,c.id DESC LIMIT 64)""")
        return db.execute("""SELECT id FROM data_runtime_command
            WHERE state='pending' AND started_at IS NULL ORDER BY created_at LIMIT 8""").fetchall()

    def claim(self, db, identity, runtime_id):
        with db.transaction():
            # Lock ownership and the candidate row first. The expiry predicate
            # must see the actual clock even when one of these locks had to wait.
            owner = db.execute("""SELECT runtime_id,state,heartbeat_at FROM data_runtime
                WHERE singleton AND runtime_id=%s FOR SHARE SKIP LOCKED""", (runtime_id,)).fetchone()
            if not owner:
                return None
            candidate = db.execute("""SELECT id FROM data_runtime_command
                WHERE id=%s AND runtime_id=%s AND state='pending' AND started_at IS NULL FOR UPDATE SKIP LOCKED""",
                (identity, runtime_id)).fetchone()
            if not candidate or not _runtime_healthy(owner, clock()):
                return None
            return db.execute("""UPDATE data_runtime_command SET started_at=claim.at
                FROM (SELECT clock_timestamp() AS at) claim WHERE id=%s AND expires_at>claim.at
                RETURNING action,body""", (identity,)).fetchone()

    def acknowledge(self, db, identity, result, *, failed=False):
        db.execute("""UPDATE data_runtime_command SET state=%s,acknowledgment=%s
            WHERE id=%s AND state='pending' AND started_at IS NOT NULL""",
            ('failed' if failed else 'acknowledged', Jsonb(result), identity))
