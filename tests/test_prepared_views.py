import asyncio
from datetime import datetime, timedelta, timezone
import json
from unittest.mock import patch

import pytest

from app.dashboard.prepared_views import MAX_INDEX_BYTES, PreparedViews
from app.dashboard.dashboard_worktable import DashboardWorktable


NOW = datetime(2026, 12, 5, 1, 30, tzinfo=timezone.utc)


def test_dashboard_reads_only_complete_publications_and_keeps_the_previous_page(tmp_path):
    async def check():
        attempt = asyncio.Queue()
        frames = asyncio.Queue()

        async def build():
            attempt.put_nowait(True)
            packet = await frames.get()
            if isinstance(packet, Exception):
                raise packet
            return packet

        prepared = PreparedViews(tmp_path)
        worktable = DashboardWorktable(prepared, build)
        publisher = asyncio.create_task(worktable.run())
        try:
            assert json.loads(worktable.response(None, build, None).body)['snapshot_state'] == 'preparing'
            await asyncio.wait_for(attempt.get(), 1)
            assert json.loads(worktable.response(None, build, None).body)['snapshot_state'] == 'preparing'
            frames.put_nowait(dict(rows=['old'], read_at=NOW.isoformat()))
            await asyncio.wait_for(attempt.get(), 1)
            old = worktable.response(None, build, None)
            assert json.loads(old.body)['rows'] == ['old']
            assert worktable.response(None, build, old.headers['ETag']).status == 304
            assert json.loads(DashboardWorktable(prepared, build).response(None, build, None).body)['rows'] == ['old']

            frames.put_nowait(RuntimeError('build failed before publication'))
            await asyncio.wait_for(attempt.get(), 1)
            delayed = worktable.response(None, build, old.headers['ETag'])
            assert delayed.status == 200
            assert json.loads(delayed.body)['snapshot_state'] == 'delayed'
            assert json.loads(delayed.body)['rows'] == ['old']
            frames.put_nowait(dict(rows=['new', 'second'], read_at=NOW.isoformat()))
            await asyncio.wait_for(attempt.get(), 1)
            latest = worktable.response(None, build, old.headers['ETag'])
            assert latest.headers['ETag'] != old.headers['ETag']
            assert json.loads(latest.body)['rows'] == ['new', 'second']
        finally:
            publisher.cancel()
            await asyncio.gather(publisher, return_exceptions=True)

    with (patch('app.dashboard.dashboard_worktable.utc', return_value=NOW),
          patch('app.dashboard.dashboard_worktable.REFRESH_SECONDS', 0)):
        asyncio.run(check())


def test_prepared_reader_keeps_last_good_through_failure_and_restart(tmp_path):
    views = PreparedViews(tmp_path)
    name = 'dashboard'
    with views.producer_lock():
        assert views.frame(name, at=NOW)['snapshot_state'] == 'preparing'
        views.publish(name, None, failed=True, at=NOW)
        assert views.frame(name, at=NOW)['snapshot_state'] == 'unavailable'
        views.publish(name, {'rows': [], 'read_at': NOW.isoformat()}, at=NOW)
        empty = views.frame(name, at=NOW)
        assert empty['rows'] == [] and empty['snapshot_state'] == 'ready'
        views.publish(name, None, failed=True, at=NOW + timedelta(seconds=4))
    restarted = PreparedViews(tmp_path)
    retained = restarted.frame(name, at=NOW + timedelta(seconds=5))
    assert retained['snapshot_state'] == 'delayed'
    assert retained['snapshot_version'] == empty['snapshot_version']
    assert retained['snapshot_built_at'] == empty['snapshot_built_at']
    assert retained['rows'] == []
    with restarted.producer_lock():
        restarted.publish(name, {'rows': ['recovered']}, at=NOW + timedelta(seconds=6))
        current = views.frame(name, at=NOW + timedelta(seconds=6))
    assert current['rows'] == ['recovered'] and current['snapshot_state'] == 'ready'
    assert current['snapshot_version'] != empty['snapshot_version']


def test_unchanged_check_and_paging_preserve_version_identity(tmp_path):
    views = PreparedViews(tmp_path)
    name = 'market-history'
    with views.producer_lock():
        views.publish(name, {'rows': [0]}, at=NOW)
        first = views.frame(name, at=NOW)
        assert views.frame(name, at=NOW + timedelta(minutes=4))['snapshot_state'] == 'delayed'
        views.publish(name, None, at=NOW + timedelta(minutes=4))
        checked = views.frame(name, at=NOW + timedelta(minutes=4))
        assert checked['snapshot_state'] == 'ready'
        assert checked['snapshot_built_at'] == first['snapshot_built_at']
        token = checked['snapshot_version']
        views.publish(name, {'rows': [1]}, at=NOW + timedelta(minutes=5))
        assert views.frame(name, token)['rows'] == [0]
        for capture in (2, 3):
            views.publish(name, {'rows': [capture]}, at=NOW + timedelta(minutes=6))
        assert views.frame(name, token)['snapshot_state'] == 'expired'
        assert len(list(tmp_path.glob('market-history-*.json'))) == 3


def test_only_one_producer_owns_a_store(tmp_path):
    first = PreparedViews(tmp_path)
    second = PreparedViews(tmp_path)
    with first.producer_lock():
        with pytest.raises(BlockingIOError):
            second.producer_lock()
    with second.producer_lock():
        second.publish('experiments', {'campaigns': []})
    packet = first.frame('experiments')
    assert first.response('experiments', packet['snapshot_version']).status == 304


def test_requested_frame_path_uses_version_from_index(tmp_path, monkeypatch):
    class RequestVersion(str):
        pass

    name = 'market-history'
    producer = PreparedViews(tmp_path)
    producer.publish(name, {'rows': ['first']}, at=NOW)
    token = RequestVersion(producer.frame(name, at=NOW)['snapshot_version'])
    producer.publish(name, {'rows': ['latest']}, at=NOW)
    reader = PreparedViews(tmp_path)
    frame_path = reader._frame_path

    def checked_frame_path(name, version):
        assert version == token and version is not token
        return frame_path(name, version)

    monkeypatch.setattr(reader, '_frame_path', checked_frame_path)
    assert reader.frame(name, token, at=NOW)['rows'] == ['first']


def test_prepared_reader_rejects_oversized_index_and_linked_frame(tmp_path):
    producer = PreparedViews(tmp_path)
    name = 'market-history'
    producer.publish(name, {'rows': ['fixture']}, at=NOW)
    version = producer.frame(name, at=NOW)['snapshot_version']
    frame = tmp_path / f'{name}-{version}.json'
    separate = frame.rename(tmp_path / 'separate.json')
    frame.symlink_to(separate)
    reader = PreparedViews(tmp_path)

    assert reader.frame(name, at=NOW)['snapshot_state'] == 'unavailable'
    assert reader.frame(name, version, at=NOW)['snapshot_state'] == 'expired'

    index = tmp_path / f'{name}.json'
    with index.open('ab') as stream:
        stream.write(b' ' * MAX_INDEX_BYTES)
    assert reader.frame(name, at=NOW)['snapshot_state'] == 'preparing'
