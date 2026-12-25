"""The off-site job preserves capture priority and runs independent upload lanes."""

import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def job(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / 'deploy' / 'offsite'))
    return importlib.import_module('main')


def test_pending_protected_capture_defers_without_loading_credentials(tmp_path, job, monkeypatch):
    state = tmp_path / 'r2'
    state.mkdir()
    monkeypatch.setattr(job, 'protected_capture_pending', lambda: True)
    monkeypatch.setattr(job, 'R2Storage', lambda *_: pytest.fail('attempted to read credentials'))

    result = job.upload(tmp_path, 'all', 3)

    assert result['state'] == 'deferred'
    assert result['reason'] == 'protected_capture_due'
    assert json.loads((state / 'last-run.json').read_text()) == result


def test_database_failure_still_uploads_odds_and_reports_failure(tmp_path, job, monkeypatch):
    state = tmp_path / 'r2'
    state.mkdir()
    storage = object()
    monkeypatch.setattr(job, 'protected_capture_pending', lambda: False)
    monkeypatch.setattr(job, 'R2Storage', lambda credentials: storage)

    def fail(*args, **kwargs):
        raise OSError('fixture database backup failed')

    calls = []

    def odds(root, client, ledger, *, now, max_files):
        calls.append((root, client, ledger, max_files))
        return {'uploaded': 2, 'errors': []}

    monkeypatch.setattr(job, 'upload_database', fail)
    monkeypatch.setattr(job, 'upload_odds', odds)

    result = job.upload(tmp_path, 'all', 3)

    assert calls == [(tmp_path / 'odds-archive', storage, state / 'uploads.sqlite3', 3)]
    assert result['state'] == 'failed'
    assert result['errors'][0]['job'] == 'database'
    assert result['odds']['uploaded'] == 2


def test_retention_blocked_remains_visible_even_when_odds_succeed(tmp_path, job, monkeypatch):
    state = tmp_path / 'r2'
    state.mkdir()
    monkeypatch.setattr(job, 'protected_capture_pending', lambda: False)
    monkeypatch.setattr(job, 'R2Storage', lambda _: object())
    monkeypatch.setattr(job, 'upload_database', lambda *args, **kwargs: {
        'retention_blocked': 'daily encrypted dump SHA-256 mismatch',
        'last_verified_backup_at': '2026-12-03T02:00:00+00:00',
    })
    monkeypatch.setattr(job, 'upload_odds', lambda *args, **kwargs: {'uploaded': 2, 'errors': []})

    result = job.upload(tmp_path, 'all', 3)

    assert result['state'] == 'blocked'
    assert result['reason'] == 'database_retention_blocked'
    assert result['database']['retention_blocked'] == 'daily encrypted dump SHA-256 mismatch'
    assert result['database']['last_verified_backup_at'] == '2026-12-03T02:00:00+00:00'
    assert result['odds']['uploaded'] == 2
    assert json.loads((state / 'last-run.json').read_text()) == result


def test_market_reclaim_waits_for_the_exact_r2_receipt(tmp_path, job, monkeypatch):
    market = importlib.import_module('market_evidence')
    digest = 'a' * 64
    pack = dict(sha256=digest, bytes=200, rows=2)
    monkeypatch.setattr(market, '_collector', lambda *_: pack)
    monkeypatch.setattr(market, 'database_bytes', lambda: 100)
    monkeypatch.setattr(market.shutil, 'disk_usage', lambda _: SimpleNamespace(free=20_000_000_000))
    monkeypatch.setattr(market, 'protected_capture_pending', lambda: False)
    written = []

    def sql(query):
        if query.lstrip().startswith('UPDATE'):
            written.append(query)
        return ''

    monkeypatch.setattr(market, '_sql', sql)
    monkeypatch.setattr(market, '_reclaim', lambda _: written.append('reclaimed') or {'rows': 2})
    monkeypatch.setattr(market, '_vacuum', lambda _: {'state': 'completed'})
    storage = SimpleNamespace(put_verified=lambda *_: dict(sha256='b' * 64, bytes=200))

    with pytest.raises(ValueError, match='market_evidence_archive_verification'):
        market.upload_market_evidence(tmp_path, storage, reclaim=True)
    assert written == []

    storage.put_verified = lambda *_: dict(sha256=digest, bytes=200)
    report = market.upload_market_evidence(tmp_path, storage, reclaim=True)
    assert report['object_key'] == f'market-evidence/v1/{digest}.zip'
    assert 'SET verified_at' in written[0]
    assert written[1] == 'reclaimed'


@pytest.mark.parametrize('vacuum_state', ['pending', 'completed'])
def test_pending_market_vacuum_allows_new_offsite_verification(tmp_path, job, monkeypatch, vacuum_state):
    market = importlib.import_module('market_evidence')
    prior, following = 'a' * 64, 'b' * 64
    verified = []
    reclaimed = []
    monkeypatch.setattr(market, 'database_bytes', lambda: 100)
    monkeypatch.setattr(market.shutil, 'disk_usage', lambda _: SimpleNamespace(free=20_000_000_000))
    monkeypatch.setattr(market, 'protected_capture_pending', lambda: False)
    monkeypatch.setattr(market, '_sql', lambda q: prior if 'vacuumed_at IS NULL' in q else '')
    monkeypatch.setattr(market, '_collector', lambda command, digest=following:
                        dict(sha256=digest, bytes=200, rows=2))
    monkeypatch.setattr(market, '_vacuum', lambda _: {'state': vacuum_state})
    monkeypatch.setattr(market, '_reclaim', lambda digest: reclaimed.append(digest) or {'rows': 2})

    def put_verified(path, _key):
        verified.append(path.stem)
        return dict(sha256=path.stem, bytes=200)

    result = market.upload_market_evidence(tmp_path, SimpleNamespace(put_verified=put_verified), reclaim=True)
    assert verified == [prior, following]
    assert reclaimed == ([following] if vacuum_state == 'completed' else [])
    assert result['previous_reclaim']['vacuum']['state'] == vacuum_state
    assert result['state'] == ('pending_maintenance' if vacuum_state == 'pending' else 'verified')


def test_market_vacuum_stays_pending_while_a_reader_keeps_dead_rows(job, monkeypatch):
    market = importlib.import_module('market_evidence')
    samples = iter([
        dict(heap_vacuumed_at=None, toast_vacuumed_at=None, dead_tuples=118),
        dict(heap_vacuumed_at='first', toast_vacuumed_at='first', dead_tuples=118),
        dict(heap_vacuumed_at='first', toast_vacuumed_at='first', dead_tuples=118),
        dict(heap_vacuumed_at='second', toast_vacuumed_at='second', dead_tuples=0),
    ])
    monkeypatch.setattr(market, '_market_space', lambda: next(samples))
    monkeypatch.setattr(market, 'database_command', lambda *args: args)
    monkeypatch.setattr(market.subprocess, 'run', lambda *args, **kwargs: SimpleNamespace(stderr=''))
    written = []
    monkeypatch.setattr(market, '_sql', written.append)

    assert market._vacuum('a' * 64)['state'] == 'pending'
    assert written == []
    assert market._vacuum('a' * 64)['state'] == 'completed'
    assert len(written) == 1
    assert 'SET vacuumed_at' in written[0]


def test_insufficient_dump_space_does_not_report_a_completed_backup(tmp_path, job, monkeypatch):
    state = tmp_path / 'r2'
    state.mkdir()
    monkeypatch.setattr(job, 'protected_capture_pending', lambda: False)
    monkeypatch.setattr(job, 'R2Storage', lambda _: object())
    monkeypatch.setattr(job, 'upload_database', lambda *args, **kwargs: {
        'deferred': ['daily: insufficient disk headroom'],
    })
    monkeypatch.setattr(job, 'upload_odds', lambda *args, **kwargs: {'uploaded': 2})

    result = job.upload(tmp_path, 'all', 3)

    assert (result['state'], result['reason']) == ('partial', 'database_backup_deferred')
    assert result['lanes']['database']['state'] == 'deferred'
    assert result['odds']['uploaded'] == 2
    assert json.loads((state / 'last-run.json').read_text()) == result


@pytest.fixture
def archive_turn(tmp_path, job, monkeypatch):
    (tmp_path / "r2").mkdir()
    (tmp_path / "state/predict-odds/original-responses").mkdir(parents=True)
    market = importlib.import_module("market_evidence")
    protected = SimpleNamespace(due=False)
    disk = SimpleNamespace(free=0)
    storage = SimpleNamespace(
        put_verified=lambda path, _: dict(sha256=path.stem, bytes=200)
    )
    monkeypatch.setattr(job, "protected_capture_pending", lambda: protected.due)
    monkeypatch.setattr(market, "protected_capture_pending", lambda: protected.due)
    monkeypatch.setattr(job, "R2Storage", lambda _: storage)
    monkeypatch.setattr(market, "database_bytes", lambda: 100)
    monkeypatch.setattr(market.shutil, "disk_usage", lambda _: disk)
    return market, protected, disk, storage


@pytest.mark.parametrize(
    "name, reason",
    [
        ("market", "market_archive_backup_disk_runway"),
        ("originals", "original_archive_backup_disk_runway"),
    ],
)
def test_archive_only_defers_low_runway_and_catches_up_next_turn(
    tmp_path, job, monkeypatch, archive_turn, name, reason
):
    market, _, disk, _ = archive_turn
    digest = "a" * 64
    packs = iter([dict(sha256=digest, bytes=200, rows=2), None])
    monkeypatch.setattr(
        market,
        "_collector",
        lambda command, *_: (
            dict(sha256=digest, bytes=200, rows=2)
            if command == "--verify"
            else next(packs)
        ),
    )
    monkeypatch.setattr(
        market, "_originals", lambda lane: next(packs) if lane == "ordinary" else None
    )
    monkeypatch.setattr(market, "_sql", lambda _: "")
    result = job.upload(tmp_path, name, 3)
    assert result["state"] == "deferred"
    assert result["reason"] == reason
    disk.free = 20_000_000_000
    assert job.upload(tmp_path, name, 3)["state"] == "completed"
    assert job.upload(tmp_path, name, 3)["state"] == "completed"


def test_market_pending_vacuum_is_visible_until_eligible_turn(
    tmp_path, job, monkeypatch, archive_turn
):
    market, protected, disk, storage = archive_turn
    disk.free = 20_000_000_000
    digest = "a" * 64
    marker = SimpleNamespace(pending=True)
    monkeypatch.setattr(
        market,
        "_sql",
        lambda q: digest if marker.pending and "ORDER BY reclaimed_at" in q else "",
    )
    monkeypatch.setattr(
        market,
        "_collector",
        lambda command, *_: (
            dict(sha256=digest, bytes=200, rows=2) if command == "--verify" else None
        ),
    )

    def vacuum(_):
        if marker.pending:
            marker.pending = False
            return {"state": "pending"}
        return {"state": "completed"}

    def put_verified(path, _):
        assert path.stem == digest
        return dict(sha256=digest, bytes=200)

    monkeypatch.setattr(market, "_vacuum", vacuum)
    storage.put_verified = put_verified
    result = job.upload(tmp_path, "market", 3, reclaim_market_evidence=True)
    assert result["state"] == "pending_maintenance"
    assert result["market"]["vacuum"]["state"] == "pending"
    protected.due = True
    assert (
        job.upload(tmp_path, "market", 3, reclaim_market_evidence=True)["state"]
        == "deferred"
    )
    # Model the same durable pending marker until PostgreSQL confirms cleanup.
    monkeypatch.setattr(
        market, "_sql", lambda q: digest if "ORDER BY reclaimed_at" in q else ""
    )
    protected.due = False
    result = job.upload(tmp_path, "market", 3, reclaim_market_evidence=True)
    assert result["state"] == "completed"
    assert result["market"]["vacuum"]["state"] == "completed"


def test_originals_keeps_verified_batch_when_capture_becomes_due(
    tmp_path, job, monkeypatch, archive_turn
):
    market, protected, disk, storage = archive_turn
    disk.free = 20_000_000_000
    digest = "a" * 64
    pack = dict(sha256=digest, bytes=200)
    calls = []

    def original(lane, *command):
        calls.append((lane, *command))
        return dict(pack, reclaimed=200) if command else pack

    def interrupt(path, _):
        protected.due = True
        return dict(sha256=path.stem, bytes=200)

    monkeypatch.setattr(market, "_originals", original)
    storage.put_verified = interrupt
    result = job.upload(tmp_path, "originals", 3, reclaim_original_evidence=True)
    assert result["state"] == "partial"
    assert result["originals"]["lanes"]["ordinary"]["sha256"] == digest
    assert result["originals"]["lanes"]["protected-tminus10"]["state"] == "deferred"
    assert calls == [("ordinary",)]

    protected.due = False
    storage.put_verified = lambda path, _: dict(sha256=path.stem, bytes=200)
    result = job.upload(tmp_path, "originals", 3, reclaim_original_evidence=True)
    assert result["state"] == "completed"
    assert calls[1:] == [
        ("ordinary",),
        ("ordinary", "--reclaim", digest),
        ("protected-tminus10",),
        ("protected-tminus10", "--reclaim", digest),
    ]


def test_fallback_daily_does_not_claim_checkpoint_success(job):
    result = {"checkpoint_error": "CapacityError", "uploaded": [{"key": "ordinary"}]}
    assert job.lane_outcome("database", result) == ("failed", "coordinated_backup_failed")
