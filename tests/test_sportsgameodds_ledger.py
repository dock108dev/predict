from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import sqlite3

import pytest

from app.collection.sportsgameodds_ledger import ObjectLedger


def test_charge_breakdown_is_atomic_and_must_sum_to_charge(tmp_path):
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 11, 11, tzinfo=timezone.utc)
    ledger = ObjectLedger(tmp_path / 'attribution.sqlite')
    ledger.create_window('w', limit=100, initial_used=0, reserve=0,
                         reset_at=now + timedelta(days=1), requests_per_minute=10)
    ledger.reserve('w', 'r', objects=2, now=now, category='event_refresh')
    with pytest.raises(ValueError, match='must equal'):
        ledger.resolve('r', charged=2, evidence='response', now=now,
                       breakdown={('NBA', 'live'): 1})
    assert ledger.status('w')['held'] == 2
    ledger.resolve('r', charged=2, evidence='response', now=now,
                   breakdown={('NBA', 'live'): 1, ('NHL', 'pregame'): 1})
    with sqlite3.connect(ledger.path) as db:
        assert db.execute('SELECT league, phase, objects FROM sgo_charge_breakdown ORDER BY league').fetchall() == [
            ('NBA', 'live', 1), ('NHL', 'pregame', 1)]
    assert ledger.charge_breakdown('w', since=now - timedelta(seconds=1)) == [
        {'category': 'event_refresh', 'league': 'NBA', 'phase': 'live', 'objects': 1},
        {'category': 'event_refresh', 'league': 'NHL', 'phase': 'pregame', 'objects': 1},
    ]
    ledger.reserve('w', 'old', objects=1, now=now, category='event_refresh')
    ledger.resolve('old', charged=1, evidence='legacy response', now=now)
    assert ledger.charge_breakdown('w', since=now - timedelta(seconds=1))[-1] == {
        'category': 'event_refresh', 'league': 'unknown', 'phase': 'unknown', 'objects': 1}

NOW = datetime(2026, 11, 10, 20, tzinfo=timezone.utc)


def ledger(tmp_path):
    result = ObjectLedger(tmp_path / 'disposable.sqlite')
    result.create_window('w', limit=100, initial_used=10, reserve=10, requests_per_minute=10)
    return result


def test_holds_survive_restart_and_only_evidence_resolves(tmp_path):
    book = ledger(tmp_path)
    book.reserve('w', 'a', objects=25, now=NOW)
    book = ObjectLedger(book.path)
    assert book.status('w')['held'] == 25
    with pytest.raises(ValueError):
        book.resolve('a', charged=1, evidence='', now=NOW)
    assert book.status('w')['held'] == 25
    book.resolve('a', charged=1, evidence='successful empty response', now=NOW)
    assert book.status('w')['available'] == 79
    with pytest.raises(RuntimeError):
        book.resolve('a', charged=1, evidence='duplicate', now=NOW)


def test_working_publication_conflict_keeps_original_pointer_and_both_charges(tmp_path):
    from hashlib import sha256
    from app.collection.sportsgameodds_transport import PageResponse

    book = ledger(tmp_path)
    body = b'{"data":[],"success":true}'
    response = PageResponse(200, body, NOW.isoformat(), None)
    for index, attempt in enumerate(('first', 'overlap')):
        pull_id = f'pull-{attempt}'
        book.reserve('w', attempt, objects=1, now=NOW, pull_id=pull_id,
                     request=dict(eventIDs='event', oddID='points-home-game-ml-home', limit=1),
                     usage=dict(used=10+index, at=NOW))
        book.record_response(attempt, response, dispatched_at=NOW)
        publication = dict(attempt_id=attempt, pull_id=pull_id, original_id=attempt,
                           receipt_sha256=sha256(body).hexdigest())
        staged = book.resolve(attempt, charged=1, evidence='settled response', now=NOW,
                              trace=dict(original_id=attempt, parse_state='valid_empty'),
                              working_publication=publication)
        assert staged is (index == 0)
    reopened = ObjectLedger(book.path)
    assert reopened.working_publication()['attempt_id'] == 'first'
    assert reopened.status('w')['charged'] == 2
    assert reopened.status('w')['held'] == 0


def test_opaque_identity_preserves_legacy_hold_and_request_history(tmp_path):
    book = ObjectLedger(tmp_path / 'legacy.sqlite')
    book.create_window('legacy:old', limit=100, initial_used=0, reserve=0, requests_per_minute=2)
    book.reserve('legacy:old', 'held', objects=2, now=NOW)
    assert book.account_identity() == 'legacy'
    book = ObjectLedger(book.path)
    assert book.account_identity() == 'legacy'
    book.reserve_request('legacy', requests_per_minute=2, now=NOW + timedelta(seconds=1))
    with pytest.raises(RuntimeError, match='request rate'):
        book.reserve_request('legacy', requests_per_minute=2, now=NOW + timedelta(seconds=2))
    book.create_window('legacy:new', limit=100, initial_used=0, reserve=0, requests_per_minute=2)
    with pytest.raises(RuntimeError, match='unresolved'):
        book.reserve('legacy:new', 'next', objects=1, now=NOW + timedelta(seconds=60))
    assert book.status('legacy:old')['held'] == 2


def test_restart_recovers_abandoned_request_without_freeing_budget(tmp_path):
    book = ledger(tmp_path)
    book.reserve('w', 'abandoned', objects=2, now=NOW)
    book = ObjectLedger(book.path)
    assert book.recover_interrupted('w', now=NOW + timedelta(seconds=29), minimum_age=30) == 0
    assert book.status('w')['held'] == 2
    assert book.recover_interrupted('w', now=NOW + timedelta(seconds=30), minimum_age=30) == 1
    with pytest.raises(RuntimeError, match='insufficient'):
        book.reserve('w', 'too-large', objects=79, now=NOW + timedelta(seconds=30))
    book.reserve('w', 'next', objects=1, now=NOW + timedelta(seconds=30))
    assert book.status('w')['interrupted'] == 2
    assert book.status('w')['available'] == 77
    assert book.interruptions('w')[0]['id'] == 'abandoned'


def test_identity_is_persistent_and_ambiguous_legacy_ledger_fails_closed(tmp_path):
    book = ObjectLedger(tmp_path / 'new.sqlite')
    with ThreadPoolExecutor(max_workers=4) as executor:
        identities = list(executor.map(lambda _: book.account_identity(), range(4)))
    assert len(set(identities)) == 1
    assert ObjectLedger(book.path).account_identity() == identities[0]

    legacy = ObjectLedger(tmp_path / 'ambiguous.sqlite')
    legacy.create_window('first:old', limit=100, initial_used=0, reserve=0)
    legacy.create_window('second:old', limit=100, initial_used=0, reserve=0)
    with pytest.raises(RuntimeError, match='reconciliation required'):
        legacy.account_identity()
    assert legacy.status('first:old')['limit'] == 100
    assert legacy.status('second:old')['limit'] == 100


def test_concurrent_reservations_are_atomic(tmp_path):
    book = ledger(tmp_path)
    def attempt(i):
        try:
            book.reserve('w', str(i), objects=30, now=NOW)
            return True
        except RuntimeError:
            return False
    with ThreadPoolExecutor(max_workers=5) as executor:
        assert sum(executor.map(attempt, range(5))) == 1
    assert book.status('w')['held'] == 30


def test_pause_stop_retry_and_window_expiry(tmp_path):
    book = ledger(tmp_path)
    book.set_paused('w', True)
    book = ObjectLedger(book.path)
    with pytest.raises(RuntimeError):
        book.reserve('w', 'a', objects=1, now=NOW)
    book.set_paused('w', False)
    for control in ({'stopped': True}, {'source_paused': True}):
        with pytest.raises(RuntimeError):
            book.reserve('w', 'a', objects=1, now=NOW, **control)
    book.note_rate_limit('w', retry_after=NOW + timedelta(minutes=3), now=NOW)
    book.note_rate_limit('w', retry_after=NOW + timedelta(minutes=1), now=NOW)
    with pytest.raises(RuntimeError):
        book.reserve('w', 'a', objects=1, now=NOW + timedelta(minutes=2))
    book.reserve('w', 'a', objects=1, now=NOW + timedelta(minutes=3))
    book.create_window('next', limit=100, initial_used=0, reserve=0, reset_at=NOW + timedelta(hours=1))
    with pytest.raises(RuntimeError):
        book.reserve('next', 'b', objects=1, now=NOW + timedelta(hours=1))


def test_overrun_latches_pause_and_retains_hold(tmp_path):
    book = ledger(tmp_path)
    book.reserve('w', 'a', objects=1, now=NOW)
    with pytest.raises(ValueError):
        book.resolve('a', charged=2, evidence='unexpected response', now=NOW)
    assert book.status('w')['paused']
    assert book.status('w')['held'] == 2
    with pytest.raises(RuntimeError):
        book.set_paused('w', False)
    book.resolve('a', charged=2, evidence='overrun verified', now=NOW)
    book.set_paused('w', False)
    assert book.status('w')['charged'] == 2


def test_existing_unrelated_records_preserved(tmp_path):
    path = tmp_path / 'existing.sqlite'
    with closing(sqlite3.connect(path)) as db:
        db.execute('CREATE TABLE protected_holds (id TEXT)')
        db.execute("INSERT INTO protected_holds VALUES ('keep')")
        db.commit()
    ObjectLedger(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('SELECT id FROM protected_holds').fetchall() == [('keep',)]


def test_request_rate_survives_restart(tmp_path):
    book = ObjectLedger(tmp_path / 'rate.sqlite')
    book.create_window('w', limit=100, initial_used=0, reserve=0, requests_per_minute=1)
    book.reserve('w', 'a', objects=1, now=NOW)
    book = ObjectLedger(book.path)
    with pytest.raises(RuntimeError, match='request rate'):
        book.reserve('w', 'b', objects=1, now=NOW + timedelta(seconds=59))
    book.resolve('a', charged=1, evidence='received one object', now=NOW + timedelta(seconds=59))
    book.reserve('w', 'b', objects=1, now=NOW + timedelta(seconds=60))


def test_usage_and_event_requests_share_persistent_rate_limit(tmp_path):
    book = ObjectLedger(tmp_path / 'shared.sqlite')
    book.create_window('account:window', limit=100, initial_used=0, reserve=0, requests_per_minute=2)
    book.reserve_request('account', requests_per_minute=2, now=NOW)
    book = ObjectLedger(book.path)
    book.reserve('account:window', 'first', objects=1, now=NOW)
    book.resolve('first', charged=1, evidence='response', now=NOW)
    with pytest.raises(RuntimeError, match='request rate'):
        book.reserve_request('account', requests_per_minute=2, now=NOW+timedelta(seconds=5))
    book.reserve_request('account', requests_per_minute=2, now=NOW+timedelta(seconds=60))


def test_unresolved_previous_window_blocks_new_window_after_restart(tmp_path):
    book = ObjectLedger(tmp_path / 'window.sqlite')
    book.create_window('account:old', limit=100, initial_used=0, reserve=0, requests_per_minute=10)
    book.reserve('account:old', 'old', objects=2, now=NOW)
    book.create_window('account:new', limit=100, initial_used=0, reserve=0, requests_per_minute=10)
    book = ObjectLedger(book.path)
    with pytest.raises(RuntimeError, match='unresolved'):
        book.reserve('account:new', 'new', objects=2, now=NOW+timedelta(minutes=1))
    book.resolve('old', charged=1, evidence='verified response', now=NOW+timedelta(minutes=1))
    book.reserve('account:new', 'new', objects=2, now=NOW+timedelta(minutes=1))


def test_rate_history_pruned_but_clock_regression_stays_blocked(tmp_path):
    book = ObjectLedger(tmp_path / 'bounded.sqlite')
    for i in range(120):
        book.reserve_request('account', requests_per_minute=5, now=NOW+timedelta(minutes=i))
    with closing(sqlite3.connect(book.path)) as db:
        assert db.execute('SELECT count(*) FROM sgo_http_request').fetchone()[0] == 1
    with pytest.raises(RuntimeError, match='clock regressed'):
        book.reserve_request('account', requests_per_minute=5, now=NOW)


def test_connections_close_on_success_and_failure(tmp_path):
    from unittest.mock import patch
    created = []
    real_connect = sqlite3.connect
    class TrackingConnection(sqlite3.Connection):
        def close(self):
            self.closed_by_ledger = True
            return super().close()
    def connect(*args, **kwargs):
        db = real_connect(*args, factory=TrackingConnection, **kwargs)
        db.closed_by_ledger = False
        created.append(db)
        return db
    with patch('app.collection.sportsgameodds_ledger.sqlite3.connect', side_effect=connect):
        book = ObjectLedger(tmp_path / 'closed.sqlite')
        book.create_window('w', limit=10, initial_used=0, reserve=0)
        book.reserve('w', 'a', objects=1, now=NOW)
        with pytest.raises(RuntimeError):
            book.reserve('w', 'b', objects=1, now=NOW)
        book.status('w')
    assert created and all(db.closed_by_ledger for db in created)


def test_daily_exposure_survives_pacing_boundary(tmp_path):
    book = ObjectLedger(tmp_path / 'boundary.sqlite')
    book.create_window('account:old', limit=100, initial_used=0, reserve=0, requests_per_minute=10)
    book.create_window('account:new', limit=100, initial_used=2, reserve=0, requests_per_minute=10)
    book.reserve('account:old', 'a', objects=2, now=NOW)
    book.resolve('a', charged=2, evidence='observed response', now=NOW)
    assert book.rolling_objects('account:new', since=NOW-timedelta(hours=1)) == 2


def usage(at, *, used=0, limit=100, rate=50, reset=None):
    return dict(at=at, used=used, limit=limit, requests_per_minute=rate, reset_at=reset)


def test_unreported_reset_uses_legacy_high_water_without_resetting_exposure(tmp_path):
    book = ObjectLedger(tmp_path / 'november.sqlite')
    midnight = datetime(2026, 12, 1, tzinfo=timezone.utc)
    old = 'account:' + midnight.isoformat()
    book.create_window(old, limit=100_000, initial_used=63_159, reserve=10_000,
                       reset_at=midnight, requests_per_minute=50)
    book.reserve(old, 'interrupted', objects=148, now=midnight - timedelta(hours=1))
    book.interrupt('interrupted', evidence='unresolved earlier charge')
    last = midnight - timedelta(seconds=11)
    book.reserve(old, 'paid', objects=2, now=last)
    book.resolve('paid', charged=2, evidence='two events returned', now=last)
    book.note_rate_limit(old, retry_after=midnight+timedelta(seconds=30), now=last)
    balance = usage(midnight, used=63_161, limit=100_000)
    with pytest.raises(RuntimeError, match='usage evidence'):
        book.select_account_window(balance, now=midnight)
    with pytest.raises(RuntimeError, match='usage evidence'):
        book.select_account_window(dict(balance, used=63_160), now=midnight, initialize=True)
    active = book.select_account_window(balance, now=midnight, initialize=True)
    assert active == 'account:unreported'
    assert book.status(active)['available'] == 26_691
    assert book.status(active)['reset_at'] is None
    assert book.status(active)['interrupted'] == 148
    assert book.request_capacity(active, now=midnight)['used'] == 1
    assert book.rolling_objects(active, since=last-timedelta(seconds=1)) == 2
    assert book.status(old)['charged'] == 2
    with pytest.raises(RuntimeError, match='paused or rate limited'):
        book.reserve(active, 'premature', objects=1, now=midnight+timedelta(seconds=29), usage=balance)
    book = ObjectLedger(book.path)
    later = midnight + timedelta(minutes=20)
    balance = dict(balance, at=later)
    assert book.select_account_window(balance, now=later, initialize=True) == active
    book.reserve(active, 'next', objects=1, now=later, usage=balance)


def test_management_checks_observation_order_and_updates_provider_limits(tmp_path):
    book = ObjectLedger(tmp_path / 'limits.sqlite')
    initial = usage(NOW, used=80, rate=50)
    window = book.select_account_window(initial, now=NOW, initialize=True)
    moment = NOW + timedelta(seconds=2)
    lowered = usage(moment, used=82, limit=95, rate=2)
    assert book.select_account_window(lowered, now=moment) == window
    assert book.status(window)['available'] == 4
    assert book.request_capacity(window, now=moment)['limit'] == 2
    for contradictory in (initial, dict(lowered, limit=96), dict(lowered, used=81), dict(lowered, requests_per_minute=3)):
        with pytest.raises(RuntimeError, match='usage evidence'):
            book.select_account_window(contradictory, now=moment)
    with pytest.raises(RuntimeError, match='usage evidence'):
        book.reserve(window, 'obsolete', objects=1, now=moment, usage=initial)
    assert book.request_capacity(window, now=moment)['used'] == 0
    with pytest.raises(RuntimeError, match='insufficient'):
        book.reserve(window, 'over-limit', objects=5, now=moment, usage=lowered)
    for invalid in (dict(lowered, at=moment+timedelta(seconds=1)),
                    dict(lowered, at=moment-timedelta(seconds=61)), dict(lowered, reset_at=moment)):
        with pytest.raises(RuntimeError, match='usage evidence'):
            book.select_account_window(invalid, now=moment, initialize=True)


def test_provider_rate_downgrade_preserves_request_history_and_waits_for_enough_slots(tmp_path):
    book = ObjectLedger(tmp_path / 'rate-downgrade.sqlite')
    window = book.select_account_window(usage(NOW, rate=3), now=NOW, initialize=True)
    for offset in range(3):
        at = NOW + timedelta(seconds=offset)
        observed = usage(at, used=offset, rate=3)
        book.select_account_window(observed, now=at)
        book.reserve(window, str(offset), objects=1, now=at, usage=observed)
        book.resolve(str(offset), charged=1, evidence='one object', now=at)
    at = NOW + timedelta(seconds=3)
    observed = usage(at, used=3, rate=1)
    book.select_account_window(observed, now=at)
    assert book.request_capacity(window, now=at) == dict(limit=1, used=3, available=0,
                                                         next_at=NOW+timedelta(seconds=62))
    with pytest.raises(RuntimeError, match='request rate limit'):
        book.reserve(window, 'request-four', objects=1, now=at, usage=observed)


def test_only_expired_reported_epoch_can_adopt_a_lower_balance(tmp_path):
    book = ObjectLedger(tmp_path / 'epochs.sqlite')
    first = book.select_account_window(usage(NOW, used=80), now=NOW, initialize=True)
    reset = NOW + timedelta(minutes=1)
    moment = NOW + timedelta(seconds=5)
    with pytest.raises(RuntimeError, match='usage evidence'):
        book.select_account_window(usage(moment, used=2, reset=reset), now=moment, initialize=True)
    reported = book.select_account_window(usage(moment, used=80, reset=reset), now=moment, initialize=True)
    assert reported != first
    with pytest.raises(RuntimeError, match='usage evidence'):
        book.reserve(first, 'inactive', objects=1, now=moment)
    moment += timedelta(seconds=1)
    with pytest.raises(RuntimeError, match='usage evidence'):
        book.select_account_window(usage(moment, used=80), now=moment, initialize=True)
    with pytest.raises(RuntimeError, match='usage evidence'):
        book.select_account_window(usage(moment, used=80, reset=reset+timedelta(days=1)), now=moment, initialize=True)
    book.reserve(reported, 'pending', objects=1, now=moment)
    later = reset + timedelta(seconds=1)
    new = usage(later, used=3, reset=reset + timedelta(days=30))
    with pytest.raises(RuntimeError, match='usage evidence'):
        book.select_account_window(new, now=later)
    with pytest.raises(RuntimeError, match='unresolved'):
        book.select_account_window(new, now=later, initialize=True)
    book.interrupt('pending', evidence='prior request needs reconciliation')
    book.note_rate_limit(reported, retry_after=later+timedelta(seconds=10), now=moment)
    next_window = book.select_account_window(new, now=later, initialize=True)
    assert next_window not in (first, reported)
    assert book.status(next_window)['initial_used'] == 3
    assert book.status(next_window)['interrupted'] == 1
    with pytest.raises(RuntimeError, match='paused or rate limited'):
        book.reserve(next_window, 'early', objects=1, now=later, usage=new)


def test_authenticated_zero_epoch_keeps_unresolved_exposure_and_rejects_unconfirmed_drop(tmp_path):
    book = ObjectLedger(tmp_path / 'verified-zero.sqlite')
    boundary = datetime(2026, 12, 12, 5, tzinfo=timezone.utc)
    before = boundary - timedelta(minutes=15)
    original = usage(before, used=82914, limit=100000, rate=50)
    window = book.select_account_window(original, now=before, initialize=True)
    book.reserve(window, 'abandoned', objects=155, now=before, usage=original)
    book.set_paused(window, True)

    def zero(at):
        return dict(usage(at, used=0, limit=100000, rate=50), intervals={
            'per-month': dict(used_objects=0, max_objects=100000, used_requests=0)})

    first, second = zero(boundary + timedelta(minutes=5)), zero(boundary + timedelta(minutes=6))
    at = second['at']
    with pytest.raises(RuntimeError, match='usage evidence'):
        book.select_account_window(first, now=first['at'], initialize=True)
    with pytest.raises(RuntimeError, match='usage evidence'):
        book.reconcile_expected_zero_reset(first, second, now=at, expected_boundary=boundary+timedelta(days=1))
    with pytest.raises(RuntimeError, match='unresolved'):
        book.reconcile_expected_zero_reset(first, second, now=at, expected_boundary=boundary)
    book.interrupt('abandoned', evidence='prior transport outcome remains unknown')
    verified = book.reconcile_expected_zero_reset(first, second, now=at, expected_boundary=boundary)
    reopened = ObjectLedger(book.path)
    assert reopened.select_account_window(second, now=at, initialize=True) == verified
    status = reopened.status(verified)
    assert status['available'] == 89845
    assert status['paused'] and status['reset_at'] is None
    assert reopened.rolling_objects(verified, since=before-timedelta(seconds=1)) == 155
    assert reopened.interruptions(verified)[0]['id'] == 'abandoned'
    assert reopened.status(window)['initial_used'] == 82914
    with sqlite3.connect(book.path) as db:
        assert db.execute('SELECT * FROM sgo_verified_zero_reset').fetchone() == (
            verified, window, boundary.timestamp(), first['at'].timestamp(), at.timestamp())


def test_adjusted_expected_reset_cannot_reopen_an_overlapping_recovery_window(tmp_path):
    book = ObjectLedger(tmp_path / 'overlapping-reset.sqlite')
    boundary = datetime(2026, 12, 11, 16, 53, tzinfo=timezone.utc)
    before = boundary - timedelta(days=1)
    book.select_account_window(usage(before, used=80), initialize=True, now=before)

    def observe_zero_pair(expected):
        readings = []
        for offset in (1, 2):
            at = expected + timedelta(minutes=offset)
            reading = usage(at, used=0)
            readings.append(dict(reading, intervals={'per-month': dict(
                used_objects=0, max_objects=reading['limit'], used_requests=None)}))
        return readings

    first, second = observe_zero_pair(boundary)
    window = book.reconcile_expected_zero_reset(first, second, expected_boundary=boundary, now=second['at'])
    after = second['at'] + timedelta(minutes=1)
    book.select_account_window(usage(after, used=1), now=after)

    configured_boundary = datetime(2026, 12, 12, 5, tzinfo=timezone.utc)
    first, second = observe_zero_pair(configured_boundary)
    with pytest.raises(RuntimeError, match='usage evidence'):
        book.reconcile_expected_zero_reset(first, second, expected_boundary=configured_boundary, now=second['at'])
    assert book.select_account_window(usage(second['at'], used=1), now=second['at']) == window


def test_managed_account_buffer_change_is_scoped_and_reversible(tmp_path):
    book = ObjectLedger(tmp_path / 'owner-buffer.sqlite')
    observed = usage(NOW, used=82914, limit=100000, rate=50)
    window = book.select_account_window(observed, now=NOW, initialize=True)
    book.reserve(window, 'abandoned', objects=155, now=NOW, usage=observed)
    book.interrupt('abandoned', evidence='prior process stopped')
    book.reserve(window, 'still-held', objects=17, now=NOW, usage=observed)
    book.set_paused(window, True)
    before = book.status(window)

    def apply(buffer, *, window_id=window, expected=100000, now=NOW):
        return book.apply_managed_account_buffer(window_id, expected_limit=expected, buffer=buffer,
                                                 observed=observed, now=now)

    assert not apply(5000, expected=50000)
    with pytest.raises(RuntimeError, match='usage evidence'):
        apply(5000, window_id='other-window')
    with pytest.raises(RuntimeError, match='usage evidence'):
        apply(5000, now=NOW+timedelta(seconds=61))
    assert book.status(window) == before
    assert apply(5000)
    assert not apply(5000)
    assert book.status(window) == dict(before, reserve=5000, available=11914)
    assert apply(10000)
    assert book.status(window) == before
    with sqlite3.connect(book.path) as db:
        assert db.execute('SELECT previous_buffer,configured_buffer FROM sgo_account_buffer_adjustment').fetchall() == [
            (10000, 5000), (5000, 10000)]


def test_protected_account_objects_and_rate_slots_are_reserved_atomically(tmp_path):
    book = ObjectLedger(tmp_path / 'headroom.sqlite')
    observed = usage(NOW, used=88, rate=2)
    active = book.select_account_window(observed, now=NOW, initialize=True)
    with pytest.raises(RuntimeError, match='experiment_checkpoint_object_headroom'):
        book.reserve(active, 'background', objects=1, now=NOW, usage=observed, protected_objects=2)
    assert book.request_capacity(active, now=NOW)['used'] == 0
    book.reserve(active, 'background', objects=1, now=NOW, usage=observed, protected_objects=1, protected_requests=1)
    book.resolve('background', charged=1, evidence='one actual object', now=NOW)
    then = NOW + timedelta(seconds=1)
    next_usage = usage(then, used=89, rate=2)
    book.select_account_window(next_usage, now=then)
    with pytest.raises(RuntimeError, match='experiment_checkpoint_rate_headroom'):
        book.reserve(active, 'extra-background', objects=1, now=then, usage=next_usage, protected_requests=1)
    assert book.request_capacity(active, now=then)['used'] == 1
    book.reserve(active, 'checkpoint', objects=1, now=then, usage=next_usage)


def test_discovery_schedule_survives_restart_without_clock_regression(tmp_path):
    path = tmp_path / 'ledger.sqlite'
    ledger = ObjectLedger(path)
    ledger.record_discovery('NBA', completed_at=NOW)
    ledger.record_discovery('NBA', completed_at=NOW - timedelta(hours=1))
    reopened = ObjectLedger(path)
    assert reopened.discovery_schedule(now=NOW + timedelta(minutes=1)) == {'NBA': NOW}
    assert reopened.discovery_schedule(now=NOW - timedelta(seconds=1)) == {}
    with pytest.raises(ValueError):
        reopened.record_discovery('unknown', completed_at=NOW)
