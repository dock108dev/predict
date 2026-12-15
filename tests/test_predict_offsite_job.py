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
    monkeypatch.setattr(market, '_vacuum', lambda _: {})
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

    assert (result['state'], result['reason']) == ('deferred', 'database_backup_deferred')
    assert result['odds']['uploaded'] == 2
    assert json.loads((state / 'last-run.json').read_text()) == result
