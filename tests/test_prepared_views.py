import asyncio
from datetime import datetime, timedelta, timezone
import json
from unittest.mock import patch

import pytest

from app.dashboard.prepared_views import MAX_INDEX_BYTES, VIEW_TTL, PreparedViews
from app.dashboard.dashboard_worktable import DashboardWorktable
from app.dashboard.dashboard_snapshot import DEFAULT_VIEW, DashboardSnapshot


NOW = datetime(2026, 12, 5, 1, 30, tzinfo=timezone.utc)


def test_dashboard_reads_only_complete_publications_and_keeps_the_previous_page(tmp_path):
    observed_at = NOW
    elapsed = 0

    async def check():
        nonlocal observed_at, elapsed
        attempt = asyncio.Queue()
        frames = asyncio.Queue()

        async def build():
            attempt.put_nowait(True)
            packet = await frames.get()
            if isinstance(packet, Exception):
                raise packet
            return DashboardSnapshot(packet) if packet is not None else None

        selection = dict(sport=None, family=None, venue=None)

        def response(worktable, etag=None):
            return worktable.response(None, build, etag, selection, DEFAULT_VIEW)

        def quote(identity, sport):
            return dict(id=identity, league=sport, family='spread', venue='novig', game='Away at Home',
                        kickoff=(NOW + timedelta(hours=1)).isoformat(),
                        posted=dict(native_price_probability='1/2'), calculation=dict(net_ev_ratio='1/10'),
                        book_status='fresh')

        prepared = PreparedViews(tmp_path)
        worktable = DashboardWorktable(prepared, build)
        publisher = asyncio.create_task(worktable.run())
        try:
            assert json.loads(response(worktable).body)['snapshot_state'] == 'preparing'
            await asyncio.wait_for(attempt.get(), 1)
            assert json.loads(response(worktable).body)['snapshot_state'] == 'preparing'
            frames.put_nowait(dict(rows=[quote('old', 'NCAAB'), quote('nhl', 'NHL')], read_at=NOW.isoformat()))
            worktable.invalidate_default()
            await asyncio.wait_for(attempt.get(), 1)
            old = response(worktable)
            old_body = json.loads(old.body)
            assert [row['id'] for row in old_body['rows']] == ['nhl', 'old']
            assert response(worktable, old.headers['ETag']).status == 304
            restarted = response(DashboardWorktable(prepared, build))
            assert json.loads(restarted.body)['rows'] == old_body['rows']
            assert json.loads(restarted.body)['snapshot_state'] == 'refreshing'
            filtered = worktable.response(None, build, old.headers['ETag'],
                                          dict(selection, sport='NCAAB'), DEFAULT_VIEW)
            filtered_body = json.loads(filtered.body)
            assert [row['id'] for row in filtered_body['rows']] == ['old']
            assert filtered_body['snapshot_version'] == old_body['snapshot_version']
            assert filtered_body['publication_revision'] == old_body['publication_revision']
            second_page = worktable.response(None, build, None, selection, dict(DEFAULT_VIEW, offset=1, limit=1))
            assert json.loads(second_page.body)['rows'] == filtered_body['rows']
            assert worktable.scopes == {}

            observed_at += timedelta(seconds=31)
            retained = response(worktable, old.headers['ETag'])
            refreshing = json.loads(retained.body)
            assert retained.status == 200
            assert refreshing['snapshot_state'] == 'refreshing'
            assert refreshing['snapshot_version'] == old_body['snapshot_version']
            assert refreshing['snapshot_valid_until'] == old_body['snapshot_valid_until']
            assert refreshing['delivery_due_at'] == old_body['delivery_due_at']
            assert refreshing['rows'] == old_body['rows']

            frames.put_nowait(None)
            await asyncio.wait_for(attempt.get(), 1)
            deferred = json.loads(response(worktable).body)
            assert deferred['snapshot_state'] == 'deferred'
            assert deferred['rows'] == old_body['rows']

            elapsed += 30
            assert json.loads(response(worktable).body)['snapshot_state'] == 'delayed'
            frames.put_nowait(RuntimeError('build failed before publication'))
            await asyncio.wait_for(attempt.get(), 1)
            delayed = response(worktable, old.headers['ETag'])
            assert delayed.status == 200
            assert json.loads(delayed.body)['snapshot_state'] == 'delayed'
            assert json.loads(delayed.body)['rows'] == old_body['rows']
            observed_at = NOW + timedelta(seconds=VIEW_TTL['dashboard'])
            expired = response(worktable, old.headers['ETag'])
            assert expired.status == 200
            assert json.loads(expired.body) == dict(worktable=True, snapshot_state='expired',
                                                    served_at=observed_at.isoformat())
            assert json.loads(response(DashboardWorktable(prepared, build)).body) == json.loads(expired.body)
            assert prepared.frame('dashboard', at=observed_at)['rows'] == old_body['rows']
            frames.put_nowait(dict(rows=[quote('new', 'NBA')], read_at=observed_at.isoformat()))
            await asyncio.sleep(0)
            latest = response(worktable, old.headers['ETag'])
            assert latest.headers['ETag'] != old.headers['ETag']
            latest_body = json.loads(latest.body)
            assert latest_body['snapshot_state'] == 'ready'
            assert latest_body['publication_revision'] > old_body['publication_revision']
            assert [row['id'] for row in latest_body['rows']] == ['new']
        finally:
            publisher.cancel()
            await asyncio.gather(publisher, return_exceptions=True)

    with (patch('app.dashboard.dashboard_worktable.utc', side_effect=lambda: observed_at),
          patch('app.dashboard.dashboard_worktable.monotonic', side_effect=lambda: elapsed),
          patch('app.dashboard.dashboard_worktable.REFRESH_SECONDS', 0)):
        asyncio.run(check())


def test_dashboard_schedule_groups_participants_and_kickoff_before_selecting_missing_games():
    kickoff = NOW + timedelta(hours=1)

    def game(event_id, title, **overrides):
        return dict(dict(event_id=event_id, title=title, league='NCAAB', kickoff=kickoff.isoformat(),
                         home='portland', away='lamar'), **overrides)

    quote = dict(id='spread', league='NCAAB', family='spread', venue='kalshi', game='LAM at Portland',
                 canonical_game_id='source:kalshi:moneyline', native_source=dict(native_event_id='spread'),
                 kickoff=kickoff.isoformat(), posted=dict(native_price_probability='1/2'),
                 calculation=dict(net_ev_ratio='1/10'), book_status='fresh')
    novig_id = '01a251f9-b036-7311-969e-db918c1fb7dd'
    games = [game('kalshi:moneyline', 'LAM at Portland'), game('kalshi:spread', 'Lamar at Portland'),
             game('polymarket_us:game', 'Lamar at Portland'),
             game(f'novig:{novig_id}', 'LAM at Portland', away='novig:team:lam'),
             game('sgo-game', 'Lamar Cardinals at Portland', trail_event_id='sgo-game',
                  novig_link=dict(host='novig.com', path=f'/event-markets/{novig_id}/sportsgameodds')),
             game('rematch', 'Lamar Cardinals at Portland', kickoff=(kickoff + timedelta(hours=1)).isoformat()),
             game('numbered', 'Lamar Cardinals at Portland', game_number='2'),
             game('other', 'Lamar at Portland', away='different-lamar')]
    board = DashboardSnapshot(dict(rows=[quote], read_at=NOW.isoformat(), scheduled_games=games))
    packet = board.select(None, None, None, **DEFAULT_VIEW)
    assert [row['event_id'] for row in packet['scheduled_games']] == ['sgo-game', 'numbered', 'other', 'rematch']
    assert packet['scheduled_games'][0]['trail_event_id'] == 'sgo-game'
    assert [row['event_id'] for row in packet['schedule_only']] == ['numbered', 'other', 'rematch']
    narrow = board.select('NCAAB', 'spread', 'kalshi', **DEFAULT_VIEW)
    assert [row['event_id'] for row in narrow['scheduled_games']] == ['sgo-game']
    assert not narrow['schedule_only']


def test_dashboard_schedule_accepts_fifteen_minutes_without_chaining_occurrences():
    kickoff = NOW + timedelta(hours=1)

    def game(event_id, minutes, **fields):
        return dict(dict(event_id=event_id, title='San Antonio Spurs at Boston Celtics', league='NBA',
                         home='NBA:BOS', away='NBA:SAS',
                         kickoff=(kickoff + timedelta(minutes=minutes)).isoformat(), has_offers=False), **fields)

    quote = dict(id='offer', league='NBA', family='moneyline', venue='novig', native_source=dict(native_event_id='game'),
                 kickoff=game('novig:game', 5)['kickoff'], book_status='fresh')
    board = DashboardSnapshot(dict(rows=[quote], read_at=NOW.isoformat(), scheduled_games=[
        game('rematch', 16),
        game('sportsbook', 15, trail_event_id='sportsbook'),
        game('kalshi:game', 0),
        game('novig:game', 5),
        game('game-two', 5, game_number='2'),
        game('reverse-roles', 5, home='NBA:SAS', away='NBA:BOS'),
        game('unknown-teams', 5, home=None),
    ]))
    packet = board.select(None, None, None, **DEFAULT_VIEW)
    assert [g['event_id'] for g in packet['scheduled_games']] == [
        'game-two', 'reverse-roles', 'unknown-teams', 'sportsbook', 'rematch',
    ]
    assert packet['scheduled_games'][-2]['kickoff'] == game('sportsbook', 15)['kickoff']
    assert packet['scheduled_games'][-2]['trail_event_id'] == 'sportsbook'
    assert [g['event_id'] for g in packet['schedule_only']] == ['game-two', 'reverse-roles', 'unknown-teams', 'rematch']


def test_default_publisher_accepts_commit_after_browsers_have_been_absent(tmp_path):
    elapsed = 0

    async def exercise():
        nonlocal elapsed
        published = asyncio.Queue()

        async def build():
            at = NOW + timedelta(seconds=elapsed)
            published.put_nowait(at)
            return DashboardSnapshot(dict(rows=[], read_at=at.isoformat()))

        worktable = DashboardWorktable(PreparedViews(tmp_path), build)
        task = asyncio.create_task(worktable.run())
        try:
            assert await asyncio.wait_for(published.get(), 1) == NOW
            elapsed = 61
            worktable.invalidate_default()
            newer = await asyncio.wait_for(published.get(), 1)
            first = worktable.response(None, build, None, dict(sport=None, family=None, venue=None), DEFAULT_VIEW)
            assert json.loads(first.body)['publication_revision'] == newer.isoformat()
            assert newer - NOW > timedelta(seconds=60)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    with (patch('app.dashboard.dashboard_worktable.monotonic', side_effect=lambda: elapsed),
          patch('app.dashboard.dashboard_worktable.utc', side_effect=lambda: NOW + timedelta(seconds=elapsed))):
        asyncio.run(exercise())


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
