"""Durable conservative SGO object reservations, separate from Odds API records.

One ledger represents one provider account with durable accounting epochs. The
caller supplies observed usage and any reported reset. Dispatch must occur only
after reserve() succeeds, and the provider request must be bounded to that
reservation. An interrupted request retains its full budget exposure without
blocking later scans.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import sqlite3
import json
from uuid import uuid4

from .sportsgameodds_adapter import LEAGUES

USAGE_ERROR = 'current account usage evidence unavailable or changed'
RECEIPT_TRACE_FIELDS = {
    'pull_id': 'TEXT',
    'parent_attempt_id': 'TEXT',
    'member_pull_ids': 'TEXT',
    'lane': 'TEXT',
    'dispatch_at': 'REAL',
    'working_due_at': 'REAL',
    'working_window': 'TEXT',
    'transport_outcome': 'TEXT',
    'transport_reason': 'TEXT',
    'parse_state': 'TEXT',
    'parse_reason': 'TEXT',
    'item_count': 'INTEGER',
    'item_locator': 'TEXT',
    'parsed_at': 'REAL',
    'retention_state': 'TEXT',
    'retention_reason': 'TEXT',
    'retained_at': 'REAL',
    'original_id': 'TEXT',
    'retention_lane': 'TEXT',
}


class UsageMismatch(RuntimeError):
    def __init__(self, fact, *, observed_at=None):
        super().__init__(USAGE_ERROR)
        self.fact = fact
        self.observed_at = observed_at


def _integer(value: int, name: str, *, positive: bool = False) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < (1 if positive else 0):
        raise ValueError(f'{name} must be a {"positive" if positive else "nonnegative"} integer')
    return value


def _time(value: datetime) -> float:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('time must be timezone-aware')
    return value.timestamp()


def _usage_observation(observed, current):
    try:
        seen = _time(observed['at'])
        limit = _integer(observed['limit'], 'provider object limit', positive=True)
        used = _integer(observed['used'], 'provider usage')
        rate = _integer(observed['requests_per_minute'], 'provider request limit', positive=True)
        reset = _time(observed['reset_at']) if observed.get('reset_at') is not None else None
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise UsageMismatch('usage_observation_invalid') from exc
    if not 0 <= current - seen <= 60:
        raise UsageMismatch('usage_observation_age_invalid', observed_at=observed['at'])
    if used > limit:
        raise UsageMismatch('provider_used_exceeds_reported_limit', observed_at=observed['at'])
    if reset is not None and reset <= current:
        raise UsageMismatch('provider_account_reset_expired', observed_at=observed['at'])
    return seen, limit, used, rate, reset


class ObjectLedger:
    def __init__(self, path: str):
        self.path = str(path)
        with self._connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS sgo_object_window (
                    id TEXT PRIMARY KEY, limit_objects INTEGER NOT NULL,
                    initial_used INTEGER NOT NULL, reserve_objects INTEGER NOT NULL,
                    reset_at REAL, requests_per_minute INTEGER NOT NULL, paused INTEGER NOT NULL DEFAULT 0,
                    retry_after REAL
                );
                CREATE TABLE IF NOT EXISTS sgo_object_reservation (
                    id TEXT PRIMARY KEY, window_id TEXT NOT NULL REFERENCES sgo_object_window(id),
                    reserved INTEGER NOT NULL, status TEXT NOT NULL,
                    charged INTEGER, evidence TEXT, created_at REAL NOT NULL,
                    resolved_at REAL
                );
                CREATE INDEX IF NOT EXISTS sgo_reservation_window ON sgo_object_reservation(window_id, status);
                CREATE INDEX IF NOT EXISTS sgo_reservation_exposure
                    ON sgo_object_reservation(status,window_id,reserved,charged);
                CREATE INDEX IF NOT EXISTS sgo_reservation_clock ON sgo_object_reservation(created_at);
                CREATE TABLE IF NOT EXISTS sgo_http_request (account TEXT NOT NULL, requested_at REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS sgo_http_rate ON sgo_http_request(account, requested_at);
                CREATE TABLE IF NOT EXISTS sgo_http_clock (account TEXT PRIMARY KEY, last_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS sgo_external_usage (
                    window_id TEXT NOT NULL, observed_at REAL NOT NULL,
                    previous_used INTEGER NOT NULL, observed_used INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sgo_ledger_identity (singleton INTEGER PRIMARY KEY CHECK(singleton=1), account TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS sgo_active_account_window (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    window_id TEXT NOT NULL REFERENCES sgo_object_window(id),
                    observed_at REAL NOT NULL, observed_used INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sgo_verified_zero_reset (
                    window_id TEXT PRIMARY KEY REFERENCES sgo_object_window(id),
                    previous_window_id TEXT NOT NULL REFERENCES sgo_object_window(id),
                    expected_boundary REAL NOT NULL, first_zero_at REAL NOT NULL, second_zero_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sgo_account_buffer_adjustment (
                    window_id TEXT NOT NULL REFERENCES sgo_object_window(id),
                    observed_at REAL NOT NULL, limit_objects INTEGER NOT NULL,
                    previous_buffer INTEGER NOT NULL, configured_buffer INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sgo_reservation_context (
                    reservation_id TEXT PRIMARY KEY REFERENCES sgo_object_reservation(id),
                    category TEXT NOT NULL, league TEXT
                );
                CREATE TABLE IF NOT EXISTS sgo_request_trace (
                    reservation_id TEXT PRIMARY KEY REFERENCES sgo_object_reservation(id),
                    query TEXT NOT NULL,
                    provider_used_before INTEGER NOT NULL,
                    usage_observed_at REAL NOT NULL,
                    http_status INTEGER,
                    response_at REAL,
                    provider_request_id TEXT,
                    response_sha256 TEXT
                );
                CREATE INDEX IF NOT EXISTS sgo_trace_last_http ON sgo_request_trace(response_at)
                    WHERE http_status IS NOT NULL AND response_at IS NOT NULL;
                CREATE TABLE IF NOT EXISTS sgo_working_publication (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    attempt_id TEXT NOT NULL REFERENCES sgo_object_reservation(id),
                    publication TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sgo_charge_breakdown (
                    reservation_id TEXT NOT NULL REFERENCES sgo_object_reservation(id),
                    league TEXT NOT NULL, phase TEXT NOT NULL, objects INTEGER NOT NULL,
                    PRIMARY KEY(reservation_id, league, phase)
                );
                CREATE TABLE IF NOT EXISTS sgo_discovery_schedule (
                    league TEXT PRIMARY KEY, completed_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sgo_discovery_progress (
                    league TEXT PRIMARY KEY, checkpoint TEXT NOT NULL, updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sgo_discovery_cost (
                    league TEXT PRIMARY KEY REFERENCES sgo_discovery_schedule(league),
                    objects INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sgo_monitor_discovery_cost (
                    league TEXT PRIMARY KEY, horizon_seconds INTEGER NOT NULL,
                    completed_at REAL NOT NULL, objects INTEGER NOT NULL
                );
            ''')
            db.execute('BEGIN IMMEDIATE')
            columns = {row[1] for row in db.execute('PRAGMA table_info(sgo_request_trace)')}
            for field, affinity in RECEIPT_TRACE_FIELDS.items():
                if field not in columns:
                    db.execute(f'ALTER TABLE sgo_request_trace ADD COLUMN {field} {affinity}')
            db.execute('''CREATE INDEX IF NOT EXISTS sgo_request_response_clock
                          ON sgo_request_trace(response_at DESC,reservation_id DESC)
                          WHERE response_at IS NOT NULL''')
            db.execute('COMMIT')

    def account_identity(self) -> str:
        """Use one opaque partition per ledger, preserving unambiguous old history.

        Credential rotation must never create a fresh budget or bypass a hold.
        Multiple legacy partitions require reconciliation before any request.
        """
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            account = self._account_identity(db)
            db.execute('COMMIT')
        return account

    @staticmethod
    def _account_identity(db):
        row = db.execute('SELECT account FROM sgo_ledger_identity WHERE singleton=1').fetchone()
        if row:
            return row[0]
        accounts = {row[0] for row in db.execute('SELECT DISTINCT account FROM sgo_http_request')}
        accounts.update(row[0] for row in db.execute('SELECT account FROM sgo_http_clock'))
        for (window,) in db.execute('SELECT id FROM sgo_object_window'):
            if ':' not in window:
                raise RuntimeError('legacy ledger identity ambiguous; reconciliation required')
            accounts.add(window.split(':', 1)[0])
        if len(accounts) > 1 or '' in accounts:
            raise RuntimeError('legacy ledger identity ambiguous; reconciliation required')
        account = next(iter(accounts)) if accounts else uuid4().hex
        db.execute('INSERT INTO sgo_ledger_identity VALUES(1,?)', (account,))
        return account

    @staticmethod
    def _active_window(db):
        return db.execute('''SELECT w.id,w.limit_objects,w.initial_used,w.reserve_objects,w.reset_at,
                w.requests_per_minute,w.paused,w.retry_after,a.observed_at,a.observed_used
            FROM sgo_active_account_window a JOIN sgo_object_window w ON w.id=a.window_id
            WHERE a.singleton=1''').fetchone()

    @staticmethod
    def _usage_floor(db, account):
        prefix = account + ':'
        return db.execute('''SELECT COALESCE(max(w.initial_used+COALESCE(r.charged,0)),0),
                COALESCE(max(w.paused),0),max(w.retry_after)
            FROM sgo_object_window w LEFT JOIN (
                SELECT window_id,sum(charged) charged FROM sgo_object_reservation
                WHERE status='resolved' GROUP BY window_id
            ) r ON r.window_id=w.id WHERE w.id=? OR substr(w.id,1,?)=?''',
            (account, len(prefix), prefix)).fetchone()

    @staticmethod
    def _usage_counts(db, window_id):
        return db.execute('''SELECT COALESCE(SUM(CASE WHEN status IN ('held','overrun')
                THEN MAX(reserved,COALESCE(charged,0)) ELSE 0 END),0),
                COALESCE(SUM(CASE WHEN status='resolved' THEN charged ELSE 0 END),0)
            FROM sgo_object_reservation WHERE window_id=? AND status IN ('held','overrun','resolved')''',
            (window_id,)).fetchone()

    def select_account_window(self, observed, *, initialize=False, now=None):
        """Reconcile a provider observation, with epoch creation restricted to the owner."""
        current = _time(now or datetime.now(timezone.utc))
        seen, limit, used, rate, reset = _usage_observation(observed, current)
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN IMMEDIATE')
            active = self._active_window(db)
            if active and active['reset_at'] == reset:
                window = active['id']
                held, charged = self._usage_counts(db, window)
                expected = active['initial_used'] + charged
                same_observation = (active['limit_objects'], active['observed_used'], active['requests_per_minute']) == (limit, used, rate)
                if held:
                    raise UsageMismatch('usage_reconciliation_has_unresolved_hold', observed_at=observed['at'])
                if used < expected:
                    raise UsageMismatch('provider_usage_below_ledger_floor', observed_at=observed['at'])
                if seen < active['observed_at']:
                    raise UsageMismatch('usage_observation_older_than_ledger', observed_at=observed['at'])
                if seen == active['observed_at'] and not same_observation:
                    raise UsageMismatch('usage_observation_conflicts_at_same_time', observed_at=observed['at'])
                reserve = active['reserve_objects'] if limit == active['limit_objects'] else max(1, limit // 10)
                db.execute('''UPDATE sgo_object_window SET limit_objects=?,initial_used=?,reserve_objects=?,
                    requests_per_minute=? WHERE id=?''', (limit, used - charged, reserve, rate, window))
                if used > expected:
                    db.execute('INSERT INTO sgo_external_usage VALUES(?,?,?,?)', (window, seen, expected, used))
            else:
                if not initialize:
                    raise UsageMismatch('usage_reset_does_not_match_active_window', observed_at=observed['at'])
                account = self._account_identity(db)
                if active:
                    prior_reset = active['reset_at']
                    if seen <= active['observed_at'] or (
                            prior_reset is not None and (reset is None or seen < prior_reset)):
                        raise UsageMismatch('new_account_window_reset_unverified', observed_at=observed['at'])
                    held, charged = self._usage_counts(db, active['id'])
                    if held:
                        raise RuntimeError('unresolved object reservation')
                    # Earlier legacy calendar boundaries carry no authority. A
                    # previous managed reset may release only its settled usage.
                    expected = active['initial_used'] + charged if prior_reset is None else 0
                    paused, retry = active['paused'], active['retry_after']
                else:
                    expected, paused, retry = self._usage_floor(db, account)
                if used < expected:
                    raise UsageMismatch('provider_usage_below_ledger_floor', observed_at=observed['at'])
                period = 'unreported' if reset is None else 'reported:' + datetime.fromtimestamp(reset, timezone.utc).isoformat()
                window = account + ':' + period
                db.execute('''INSERT INTO sgo_object_window
                    (id,limit_objects,initial_used,reserve_objects,reset_at,requests_per_minute,paused,retry_after)
                    VALUES(?,?,?,?,?,?,?,?)''', (window, limit, used, max(1, limit // 10), reset, rate, paused, retry))
            db.execute('''INSERT INTO sgo_active_account_window VALUES(1,?,?,?)
                ON CONFLICT(singleton) DO UPDATE SET window_id=excluded.window_id,
                    observed_at=excluded.observed_at, observed_used=excluded.observed_used''', (window, seen, used))
            db.execute('COMMIT')
        return window

    def apply_managed_account_buffer(self, window_id, *, expected_limit, buffer, observed, now):
        """Apply owner policy to one freshly reconciled account window."""
        seen, limit, used, rate, reset = _usage_observation(observed, _time(now))
        _integer(expected_limit, 'expected plan limit', positive=True)
        _integer(buffer, 'account buffer', positive=True)
        if buffer >= expected_limit:
            raise ValueError('account buffer must leave an allowance')
        if limit != expected_limit:
            return False
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN IMMEDIATE')
            active = self._active_window(db)
            if (not active or active['id'] != window_id or (active['observed_at'], active['limit_objects'],
                    active['observed_used'], active['requests_per_minute'], active['reset_at']) !=
                    (seen, limit, used, rate, reset)):
                raise UsageMismatch('buffer_observation_no_longer_active', observed_at=observed['at'])
            previous = active['reserve_objects']
            if previous == buffer:
                db.execute('COMMIT')
                return False
            db.execute('UPDATE sgo_object_window SET reserve_objects=? WHERE id=?', (buffer, window_id))
            db.execute('INSERT INTO sgo_account_buffer_adjustment VALUES(?,?,?,?,?)',
                       (window_id, seen, limit, previous, buffer))
            db.execute('COMMIT')
        return True

    def reconcile_expected_zero_reset(self, first, observed, *, expected_boundary, now):
        """New local epoch from two same-account zero meters, without a claimed reset timestamp."""
        current = _time(now)
        seen, limit, used, rate, reset = _usage_observation(observed, current)
        first_at = _time(first['at'])
        _, first_limit, first_used, first_rate, first_reset = _usage_observation(first, first_at)
        boundary = _time(expected_boundary)
        recovery_seconds = 3 * 86400
        for reading in (first, observed):
            monthly = reading.get('intervals', {}).get('per-month', {})
            if (monthly.get('used_objects') != 0 or monthly.get('max_objects') != limit
                    or monthly.get('used_requests') not in (None, 0)):
                raise RuntimeError(USAGE_ERROR)
        if (used or first_used or reset is not None or first_reset is not None
                or (first_limit, first_rate) != (limit, rate) or not 60 <= seen-first_at <= 180
                or not boundary <= first_at <= seen < boundary + recovery_seconds):
            raise RuntimeError(USAGE_ERROR)
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN IMMEDIATE')
            active = self._active_window(db)
            if (not active or active['reset_at'] is not None or active['observed_at'] >= first_at
                    or active['observed_used'] <= 0 or active['limit_objects'] != limit
                    or active['requests_per_minute'] != rate):
                raise RuntimeError(USAGE_ERROR)
            account = self._account_identity(db)
            prefix = account + ':'
            unverified = db.execute('''SELECT 1 FROM sgo_object_reservation
                WHERE (window_id=? OR substr(window_id,1,?)=?)
                  AND (status IN ('held','overrun') OR
                       (created_at>=? AND (status<>'resolved' OR charged<>0))) LIMIT 1''',
                (account, len(prefix), prefix, first_at)).fetchone()
            if unverified:
                raise RuntimeError('unresolved object reservation')
            # A corrected estimate can overlap the previous recovery window.
            if db.execute('''SELECT 1 FROM sgo_verified_zero_reset WHERE expected_boundary>? LIMIT 1''',
                          (boundary - recovery_seconds,)).fetchone():
                raise RuntimeError(USAGE_ERROR)
            window = f'{prefix}verified-zero:{expected_boundary.date().isoformat()}'
            if db.execute('SELECT 1 FROM sgo_object_window WHERE id=?', (window,)).fetchone():
                raise RuntimeError(USAGE_ERROR)
            db.execute('''INSERT INTO sgo_object_window
                (id,limit_objects,initial_used,reserve_objects,requests_per_minute,paused,retry_after)
                VALUES(?,?,0,?,?,?,?)''', (window, limit, active['reserve_objects'], rate,
                                            active['paused'], active['retry_after']))
            db.execute('INSERT INTO sgo_verified_zero_reset VALUES(?,?,?,?,?)',
                       (window, active['id'], boundary, first_at, seen))
            db.execute('''UPDATE sgo_active_account_window SET window_id=?,observed_at=?,observed_used=0
                WHERE singleton=1''', (window, seen))
            db.execute('COMMIT')
        return window

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        try:
            db.execute('PRAGMA foreign_keys=ON')
            with db:
                yield db
        finally:
            db.close()

    def create_window(self, window_id: str, *, limit: int, initial_used: int,
                      reserve: int, reset_at: datetime | None = None, requests_per_minute: int = 1) -> None:
        if not window_id:
            raise ValueError('window id required')
        _integer(limit, 'limit', positive=True)
        _integer(initial_used, 'initial_used')
        _integer(reserve, 'reserve')
        _integer(requests_per_minute, 'requests_per_minute', positive=True)
        if initial_used > limit or reserve > limit:
            raise ValueError('usage or reserve exceeds limit')
        reset = _time(reset_at) if reset_at is not None else None
        with self._connect() as db:
            db.execute('INSERT INTO sgo_object_window(id,limit_objects,initial_used,reserve_objects,reset_at,requests_per_minute) VALUES(?,?,?,?,?,?)',
                       (window_id, limit, initial_used, reserve, reset, requests_per_minute))

    def set_paused(self, window_id: str, paused: bool) -> None:
        if not isinstance(paused, bool):
            raise ValueError('pause must be boolean')
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not paused and db.execute("SELECT 1 FROM sgo_object_reservation WHERE window_id=? AND status='overrun' LIMIT 1", (window_id,)).fetchone():
                raise RuntimeError('resolve overrun before resuming')
            if db.execute('UPDATE sgo_object_window SET paused=? WHERE id=?', (int(paused), window_id)).rowcount != 1:
                raise KeyError(window_id)
            db.execute('COMMIT')

    def note_rate_limit(self, window_id: str, *, retry_after: datetime, now: datetime) -> None:
        deadline, current = _time(retry_after), _time(now)
        if deadline <= current:
            raise ValueError('retry time must be in the future')
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            # Never shorten an existing backoff.
            if db.execute('UPDATE sgo_object_window SET retry_after=MAX(COALESCE(retry_after, ?), ?) WHERE id=?',
                          (deadline, deadline, window_id)).rowcount != 1:
                raise KeyError(window_id)
            active = self._active_window(db)
            if active and active[0] != window_id and active[0].split(':',1)[0] == window_id.split(':',1)[0]:
                db.execute('UPDATE sgo_object_window SET retry_after=MAX(COALESCE(retry_after, ?), ?) WHERE id=?',
                           (deadline, deadline, active[0]))
            db.execute('COMMIT')

    @staticmethod
    def _rate_admit(db, account, request_limit, current, *, protected_requests=0):
        previous = db.execute('SELECT last_at FROM sgo_http_clock WHERE account=?', (account,)).fetchone()
        if previous and current < previous[0]:
            raise RuntimeError('request clock regressed')
        db.execute('INSERT INTO sgo_http_clock(account,last_at) VALUES(?,?) ON CONFLICT(account) DO UPDATE SET last_at=excluded.last_at', (account,current))
        db.execute('DELETE FROM sgo_http_request WHERE account=? AND requested_at<=?', (account,current-60))
        recent = db.execute('SELECT COUNT(*) FROM sgo_http_request WHERE account=?', (account,)).fetchone()[0]
        if recent >= request_limit:
            raise RuntimeError('request rate limit')
        if recent + 1 + protected_requests > request_limit:
            raise RuntimeError('experiment_checkpoint_rate_headroom')
        db.execute('INSERT INTO sgo_http_request(account,requested_at) VALUES(?,?)', (account,current))

    def reserve_request(self, account: str, *, requests_per_minute: int, now: datetime) -> None:
        """Persist a rate-limited non-object request; exempt usage reads skip it."""
        if not account:
            raise ValueError('account id required')
        _integer(requests_per_minute, 'requests_per_minute', positive=True)
        current = _time(now)
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._rate_admit(db, account, requests_per_minute, current)
            db.execute('COMMIT')

    def request_capacity(self, window_id: str, *, now: datetime) -> dict:
        """Read remaining rate slots without reserving or altering exposure."""
        account = window_id.split(':', 1)[0]
        current = _time(now)
        with self._connect() as db:
            db.execute('BEGIN')
            row = db.execute('SELECT requests_per_minute FROM sgo_object_window WHERE id=?',
                             (window_id,)).fetchone()
            if row is None:
                raise KeyError(window_id)
            count, oldest = db.execute('SELECT count(*),min(requested_at) FROM sgo_http_request '
                                      'WHERE account=? AND requested_at>?', (account, current-60)).fetchone()
            if count > row[0]:
                oldest, = db.execute('''SELECT requested_at FROM sgo_http_request WHERE account=? AND requested_at>?
                    ORDER BY requested_at LIMIT 1 OFFSET ?''', (account, current-60, count-row[0])).fetchone()
        return dict(limit=row[0], used=count, available=max(0, row[0]-count),
                    next_at=datetime.fromtimestamp(oldest+60, timezone.utc) if oldest is not None else now)

    def reserve(self, window_id: str, reservation_id: str, *, objects: int,
                now: datetime, stopped: bool = False, source_paused: bool = False,
                category: str | None = None, league: str | None = None,
                request=None, usage=None, protected_objects=0, protected_requests=0,
                pull_id=None, parent_attempt_id=None, member_pull_ids=(), lane=None, working_due_at=None, working_window=None) -> None:
        _integer(objects, 'objects', positive=True)
        _integer(protected_objects, 'protected objects')
        _integer(protected_requests, 'protected requests')
        current = _time(now)
        if not reservation_id:
            raise ValueError('reservation id required')
        if category not in (None, 'discovery', 'event_refresh'):
            raise ValueError('invalid request category')
        if league is not None and (category != 'discovery' or not isinstance(league, str) or league not in LEAGUES):
            raise ValueError('invalid request league')
        if request is not None:
            from .sportsgameodds_transport import validate_params
            request = validate_params(request)
            used = _integer(usage['used'], 'provider usage')
            observed_at = _time(usage['at'])
            if request['limit'] != objects or not 0 <= current - observed_at <= 60:
                raise ValueError('request trace conflicts with reservation')
        if stopped or source_paused:
            raise RuntimeError('collection stopped or source paused')
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT limit_objects, initial_used, reserve_objects, reset_at, paused, retry_after, requests_per_minute FROM sgo_object_window WHERE id=?', (window_id,)).fetchone()
            if row is None:
                raise KeyError(window_id)
            limit, initial, reserve, reset, paused, retry, request_limit = row
            if paused or (retry is not None and current < retry):
                raise RuntimeError('collection paused or rate limited')
            if reset is not None and current >= reset:
                raise RuntimeError('account window expired; obtain fresh account evidence')
            account = window_id.split(':',1)[0]
            active = self._active_window(db)
            if active and active['id'].split(':',1)[0] == account:
                if window_id != active['id']:
                    raise UsageMismatch('reservation_window_no_longer_active')
                if not 0 <= current - active['observed_at'] <= 60:
                    raise UsageMismatch('reservation_active_observation_age_invalid')
                if usage is not None and _usage_observation(usage, current) != (
                        active['observed_at'], limit, active['observed_used'], request_limit, reset):
                    raise UsageMismatch('reservation_observation_changed', observed_at=usage['at'])
            self._rate_admit(db, account, request_limit, current, protected_requests=protected_requests)
            held, charged = self._usage_counts(db, window_id)
            if active and window_id == active['id'] and initial + charged != active['observed_used']:
                raise UsageMismatch('reservation_accounted_usage_changed')
            prefix = account + ':'
            other = db.execute("SELECT COUNT(*) FROM sgo_object_reservation WHERE window_id<>? AND (window_id=? OR substr(window_id,1,?)=?) AND status IN ('held','overrun')", (window_id,account,len(prefix),prefix)).fetchone()[0]
            if held or other:
                raise RuntimeError('unresolved object reservation')
            interrupted = self._interrupted_objects(db, window_id)
            exposure = initial + held + charged + interrupted + objects + reserve
            if exposure > limit:
                raise RuntimeError('insufficient object allowance')
            if exposure + protected_objects > limit:
                raise RuntimeError('experiment_checkpoint_object_headroom')
            db.execute("INSERT INTO sgo_object_reservation(id,window_id,reserved,status,created_at) VALUES(?,?,?,'held',?)",
                       (reservation_id, window_id, objects, current))
            if category is not None:
                db.execute('INSERT INTO sgo_reservation_context VALUES(?,?,?)', (reservation_id, category, league))
            if request is not None:
                db.execute('''INSERT INTO sgo_request_trace
                    (reservation_id,query,provider_used_before,usage_observed_at,pull_id,
                     parent_attempt_id,member_pull_ids,lane,working_window,working_due_at) VALUES(?,?,?,?,?,?,?,?,?,?)''',
                           (reservation_id, json.dumps(request, sort_keys=True), used, observed_at, pull_id,
                            parent_attempt_id, json.dumps(member_pull_ids) if member_pull_ids else None, lane, working_window,
                            _time(working_due_at) if working_due_at is not None else None))
            db.execute('COMMIT')

    def record_response(self, reservation_id, response, *, dispatched_at):
        from hashlib import sha256

        with self._connect() as db:
            db.execute('''UPDATE sgo_request_trace SET http_status=?,response_at=?,
                          provider_request_id=?,response_sha256=?,dispatch_at=?,transport_outcome='received'
                          WHERE reservation_id=? AND http_status IS NULL''',
                       (response.status, _time(datetime.fromisoformat(response.received_at.replace('Z', '+00:00'))),
                        response.provider_request_id,
                        sha256(response.body).hexdigest() if response.body_complete and response.status == 200 else None,
                        _time(dispatched_at),
                        reservation_id))

    @staticmethod
    def _record_disposition(db, reservation_id, trace):
        if trace:
            fields = tuple(field for field in RECEIPT_TRACE_FIELDS if field in trace)
            db.execute(f"UPDATE sgo_request_trace SET {','.join(field+'=?' for field in fields)} "
                       'WHERE reservation_id=?',
                       (*[trace[field] for field in fields], reservation_id))

    @staticmethod
    def _interrupted_objects(db, window_id):
        account = window_id.split(':', 1)[0]
        prefix = account + ':'
        return db.execute("SELECT COALESCE(sum(reserved),0) FROM sgo_object_reservation "
                          "WHERE (window_id=? OR substr(window_id,1,?)=?) AND status='interrupted'",
                          (account,len(prefix),prefix)).fetchone()[0]

    def interrupt(self, reservation_id, *, evidence, trace=None):
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            changed = db.execute("UPDATE sgo_object_reservation SET status='interrupted',evidence=? "
                                 "WHERE id=? AND status='held'", (evidence, reservation_id)).rowcount
            if changed:
                self._record_disposition(db, reservation_id, trace)
            db.execute('COMMIT')
            return changed == 1

    def recover_interrupted(self, account, *, now, minimum_age):
        """Call under exclusive runtime ownership. Preserve trace and exposure."""
        prefix = account + ':'
        with self._connect() as db:
            return db.execute("UPDATE sgo_object_reservation SET status='interrupted', "
                "evidence='prior runtime ended without a charge receipt' WHERE status='held' "
                "AND created_at<=? AND (window_id=? OR substr(window_id,1,?)=?)",
                (_time(now)-minimum_age, account, len(prefix), prefix)).rowcount

    def working_publication(self):
        """Return the one settled ordinary page still awaiting SQL disposition."""
        with self._connect() as db:
            row = db.execute('SELECT publication FROM sgo_working_publication WHERE singleton=1').fetchone()
        return json.loads(row[0]) if row else None

    def stage_working_publication(self, entry):
        with self._connect() as db:
            return self._stage_working_publication(db, entry)

    @staticmethod
    def _stage_working_publication(db, entry):
        changed = db.execute('''INSERT INTO sgo_working_publication(singleton,attempt_id,publication)
                SELECT 1,r.id,? FROM sgo_object_reservation r
                JOIN sgo_request_trace t ON t.reservation_id=r.id
                WHERE r.status='resolved' AND r.id=? AND t.pull_id=? AND t.response_sha256=?
                  AND t.original_id=? AND t.parse_state IN ('accepted','valid_empty')
                ON CONFLICT(singleton) DO UPDATE SET publication=excluded.publication
                WHERE sgo_working_publication.attempt_id=excluded.attempt_id''',
                (json.dumps(entry), entry['attempt_id'], entry['pull_id'],
                 entry['receipt_sha256'], entry['original_id'])).rowcount
        return changed == 1

    def clear_working_publication(self, attempt_id):
        with self._connect() as db:
            db.execute('DELETE FROM sgo_working_publication WHERE attempt_id=?', (attempt_id,))

    def holds(self, window_id):
        return self._request_records(window_id, ('held', 'overrun'))

    def interruptions(self, window_id):
        return self._request_records(window_id, ('interrupted', 'interrupted'))

    def _request_records(self, window_id, statuses):
        account = window_id.split(':', 1)[0]
        prefix = account + ':'
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute('''SELECT r.id,r.status,r.reserved,r.charged,r.created_at,c.category,c.league,
                                        t.query,t.provider_used_before,t.usage_observed_at,t.http_status,
                                        t.response_at,t.provider_request_id,t.response_sha256
                                 FROM sgo_object_reservation r
                                 LEFT JOIN sgo_reservation_context c ON c.reservation_id=r.id
                                 LEFT JOIN sgo_request_trace t ON t.reservation_id=r.id
                                 WHERE (r.window_id=? OR r.window_id=? OR substr(r.window_id,1,?)=?)
                                 AND r.status IN (?,?) ORDER BY r.created_at DESC LIMIT 32''',
                              (window_id, account, len(prefix), prefix, *statuses)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            if item['query'] is not None:
                item['query'] = json.loads(item['query'])
                if 'cursor' in item['query']:
                    item['query']['cursor'] = '[present]'
            for key in ('created_at', 'usage_observed_at', 'response_at'):
                if item[key] is not None:
                    item[key] = datetime.fromtimestamp(item[key], timezone.utc).isoformat()
            result.append(item)
        return result

    def resolve(self, reservation_id: str, *, charged: int, evidence: str, now: datetime,
                breakdown: dict[tuple[str, str], int] | None = None, trace=None, working_publication=None) -> bool:
        """Resolve only with attributable evidence.

        Zero is allowed only when the caller has evidence that no response was
        charged. Nonempty evidence is an audit description, never a credential.
        """
        _integer(charged, 'charged')
        current = _time(now)
        if not evidence.strip():
            raise ValueError('evidence required')
        if breakdown is not None:
            for (league, phase), count in breakdown.items():
                if ((league != 'unknown' and league not in LEAGUES)
                        or phase not in ('pregame', 'live', 'started', 'unknown')):
                    raise ValueError('invalid charge breakdown')
                _integer(count, 'breakdown objects', positive=True)
            if sum(breakdown.values()) != charged:
                raise ValueError('charge breakdown must equal charged objects')
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT reserved,status,window_id,charged FROM sgo_object_reservation WHERE id=?', (reservation_id,)).fetchone()
            if row is None:
                raise KeyError(reservation_id)
            reserved, status, window_id, prior_charge = row
            if status not in ('held', 'overrun', 'interrupted'):
                raise RuntimeError('reservation already resolved')
            if status == 'overrun' and charged != prior_charge:
                raise ValueError('overrun resolution must retain the observed charge')
            self._record_disposition(db, reservation_id, trace)
            if charged > reserved and status != 'overrun':
                db.execute("UPDATE sgo_object_reservation SET status='overrun',charged=?,evidence=? WHERE id=?", (charged, evidence, reservation_id))
                db.execute('UPDATE sgo_object_window SET paused=1 WHERE id=?', (window_id,))
                db.execute('COMMIT')
                raise ValueError('charge exceeds reservation; collection paused and hold retained')
            db.execute("UPDATE sgo_object_reservation SET status='resolved',charged=?,evidence=?,resolved_at=? WHERE id=?",
                       (charged, evidence, current, reservation_id))
            if breakdown:
                db.executemany('INSERT INTO sgo_charge_breakdown VALUES(?,?,?,?)',
                               [(reservation_id, league, phase, count) for (league, phase), count in breakdown.items()])
            # A pre-existing pointer belongs to its original paid page. An
            # unexpected conflict must also preserve this page's verified charge.
            staged = bool(working_publication and self._stage_working_publication(db, working_publication))
            db.execute('COMMIT')
        return staged

    def rolling_objects(self, window_id: str, *, since: datetime, include_since=False, category=None,
                        lane=None) -> int:
        """Count recent exposure across this account's pacing boundaries."""
        start = _time(since)
        account = window_id.split(':', 1)[0]
        prefix = account + ':'
        with self._connect() as db:
            comparison = '>=' if include_since else '>'
            by_category = ('AND EXISTS (SELECT 1 FROM sgo_reservation_context c '
                           'WHERE c.reservation_id=r.id AND c.category=?)') if category is not None else ''
            by_lane = ('AND EXISTS (SELECT 1 FROM sgo_request_trace t '
                       'WHERE t.reservation_id=r.id AND t.lane=?)') if lane is not None else ''
            params = (account, len(prefix), prefix, start)
            filters = tuple(value for value in (category, lane) if value is not None)
            return db.execute(f'''SELECT COALESCE(SUM(CASE WHEN status='resolved' THEN charged
                ELSE MAX(reserved,COALESCE(charged,0)) END),0) FROM sgo_object_reservation r
                WHERE (window_id=? OR substr(window_id,1,?)=?) AND created_at{comparison}? {by_category} {by_lane}''',
                params + filters).fetchone()[0]

    def rolling_expirations(self, window_id: str, *, now: datetime) -> list[tuple[datetime, int]]:
        """Read charge ages for scheduling. Existing reservations stay untouched."""
        account = window_id.split(':', 1)[0]
        prefix = account + ':'
        with self._connect() as db:
            rows = db.execute('''SELECT created_at, SUM(CASE WHEN status='resolved' THEN charged
                    ELSE MAX(reserved,COALESCE(charged,0)) END)
                FROM sgo_object_reservation
                WHERE (window_id=? OR substr(window_id,1,?)=?) AND created_at>?
                GROUP BY created_at ORDER BY created_at''', (account, len(prefix), prefix, _time(now)-86400)).fetchall()
        return [(datetime.fromtimestamp(at, timezone.utc)+timedelta(days=1), amount) for at, amount in rows if amount]

    def charge_breakdown(self, window_id: str, *, since: datetime) -> list[dict]:
        """Summarize resolved charges; legacy and unclassified charges stay unknown.

        Outstanding reservations and external account use are separate exposure,
        not attributed charges. Time is the request reservation time.
        """
        with self._connect() as db:
            rows = db.execute('''SELECT COALESCE(c.category,'unknown'),
                    COALESCE(b.league,c.league,'unknown'), COALESCE(b.phase,'unknown'),
                    SUM(COALESCE(b.objects,r.charged))
                FROM sgo_object_reservation r
                LEFT JOIN sgo_reservation_context c ON c.reservation_id=r.id
                LEFT JOIN sgo_charge_breakdown b ON b.reservation_id=r.id
                WHERE r.window_id=? AND r.status='resolved' AND r.created_at>?
                GROUP BY 1,2,3 ORDER BY 1,2,3''', (window_id, _time(since))).fetchall()
        return [dict(category=category, league=league, phase=phase, objects=objects)
                for category, league, phase, objects in rows]

    def save_discovery_progress(self, league: str, checkpoint: dict, *, now: datetime) -> None:
        if not isinstance(league, str) or league not in LEAGUES:
            raise ValueError('invalid discovery league')
        data = json.dumps(checkpoint, sort_keys=True, separators=(',', ':'))
        if len(data.encode()) > 3_000_000:
            raise ValueError('discovery checkpoint too large')
        with self._connect() as db:
            db.execute("INSERT INTO sgo_discovery_progress VALUES(?,?,?) ON CONFLICT(league) DO UPDATE SET checkpoint=excluded.checkpoint,updated_at=excluded.updated_at",
                       (league, data, _time(now)))

    def load_discovery_progress(self, *, now: datetime) -> dict:
        current = _time(now)
        with self._connect() as db:
            rows = db.execute('SELECT league,checkpoint,updated_at FROM sgo_discovery_progress').fetchall()
        result = {}
        for league, data, updated in rows:
            # A long interruption or regressed clock invalidates the walk, not
            # its already admitted source observations.
            if 0 <= current - updated <= 86400:
                try:
                    result[league] = json.loads(data)
                except (ValueError, TypeError):
                    continue
        return result

    def clear_discovery_progress(self, league: str) -> None:
        with self._connect() as db:
            db.execute('DELETE FROM sgo_discovery_progress WHERE league=?', (league,))

    def record_discovery(self, league: str, *, completed_at: datetime, objects: int | None = None) -> None:
        """Persist scheduling only; traversal completion never implies absence."""
        if not isinstance(league, str) or league not in LEAGUES:
            raise ValueError('invalid discovery league')
        if objects is not None:
            _integer(objects, 'discovery objects', positive=True)
        when = _time(completed_at)
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM sgo_discovery_progress WHERE league=?', (league,))
            db.execute('''INSERT INTO sgo_discovery_schedule VALUES(?,?)
                ON CONFLICT(league) DO UPDATE SET completed_at=MAX(completed_at,excluded.completed_at)''',
                (league, when))
            if objects is not None:
                db.execute('''INSERT INTO sgo_discovery_cost
                    SELECT league,? FROM sgo_discovery_schedule WHERE league=? AND completed_at=?
                    ON CONFLICT(league) DO UPDATE SET objects=excluded.objects''', (objects, league, when))
            db.execute('COMMIT')

    def discovery_cost(self, *, now: datetime) -> dict[str, int]:
        with self._connect() as db:
            return dict(db.execute('''SELECT c.league,c.objects FROM sgo_discovery_cost c
                JOIN sgo_discovery_schedule s USING(league) WHERE s.completed_at<=?''', (_time(now),)))

    def record_monitor_discovery(self, league, *, horizon_seconds, completed_at, objects):
        """Only complete, exactly scoped monitor walks supply a cost estimate."""
        if league not in LEAGUES:
            raise ValueError('invalid discovery league')
        _integer(objects, 'discovery objects', positive=True)
        horizon = 0 if horizon_seconds is None else _integer(horizon_seconds, 'discovery horizon', positive=True)
        with self._connect() as db:
            db.execute('''INSERT INTO sgo_monitor_discovery_cost VALUES(?,?,?,?)
                ON CONFLICT(league) DO UPDATE SET horizon_seconds=excluded.horizon_seconds,
                completed_at=excluded.completed_at,objects=excluded.objects
                WHERE excluded.completed_at>=sgo_monitor_discovery_cost.completed_at''',
                (league, horizon, _time(completed_at), objects))

    def monitor_discovery_cost(self, *, horizon_seconds, now):
        horizon = 0 if horizon_seconds is None else _integer(horizon_seconds, 'discovery horizon', positive=True)
        with self._connect() as db:
            return dict(db.execute('''SELECT league,objects FROM sgo_monitor_discovery_cost
                WHERE horizon_seconds=? AND completed_at<=?''', (horizon, _time(now))))

    def discovery_schedule(self, *, now: datetime) -> dict[str, datetime]:
        current = _time(now)
        with self._connect() as db:
            rows = db.execute('SELECT league,completed_at FROM sgo_discovery_schedule').fetchall()
        # A regressed local clock must not postpone a fresh discovery.
        return {league: datetime.fromtimestamp(at, timezone.utc) for league, at in rows if at <= current}

    def reconcile_increase(self, window_id: str, *, used: int, now: datetime) -> None:
        """Record additional provider-reported use without releasing any exposure."""
        _integer(used, 'used')
        current = _time(now)
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT initial_used,limit_objects FROM sgo_object_window WHERE id=?', (window_id,)).fetchone()
            if row is None:
                raise KeyError(window_id)
            initial, limit = row
            charged, held = db.execute("SELECT COALESCE(SUM(CASE WHEN status='resolved' THEN charged ELSE 0 END),0), COUNT(*) FILTER (WHERE status IN ('held','overrun')) FROM sgo_object_reservation WHERE window_id=?", (window_id,)).fetchone()
            expected = initial + charged
            if held or used < expected or used > limit:
                raise RuntimeError('current account usage evidence unavailable or changed')
            if used > expected:
                db.execute('UPDATE sgo_object_window SET initial_used=initial_used+? WHERE id=?', (used-expected, window_id))
                db.execute('INSERT INTO sgo_external_usage VALUES(?,?,?,?)', (window_id,current,expected,used))
            db.execute('COMMIT')

    def status(self, window_id: str) -> dict:
        with self._connect() as db:
            db.execute('BEGIN')
            row = db.execute('SELECT limit_objects,initial_used,reserve_objects,reset_at,paused,retry_after,requests_per_minute FROM sgo_object_window WHERE id=?', (window_id,)).fetchone()
            if row is None:
                raise KeyError(window_id)
            held, charged = self._usage_counts(db, window_id)
            interrupted = self._interrupted_objects(db, window_id)
            active = self._active_window(db)
            managed = bool(active and active[0] == window_id)
            if managed:
                account = window_id.split(':',1)[0]
                prefix = account + ':'
                held += db.execute('''SELECT COALESCE(sum(max(reserved,COALESCE(charged,0))),0)
                    FROM sgo_object_reservation WHERE window_id<>? AND (window_id=? OR substr(window_id,1,?)=?)
                    AND status IN ('held','overrun')''', (window_id, account, len(prefix), prefix)).fetchone()[0]
        limit, initial, reserve, reset, paused, retry, request_limit = row
        result = {'limit': limit, 'initial_used': initial, 'held': held, 'charged': charged, 'interrupted': interrupted,
                'reserve': reserve, 'requests_per_minute': request_limit, 'available': max(0, limit - initial - held - charged - interrupted - reserve),
                'paused': bool(paused),
                'reset_at': datetime.fromtimestamp(reset, timezone.utc) if reset is not None else None,
                'retry_after': datetime.fromtimestamp(retry, timezone.utc) if retry is not None else None}
        if managed:
            result['managed'] = True
        return result
