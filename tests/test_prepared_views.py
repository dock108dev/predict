import asyncio
from datetime import datetime, timedelta, timezone
import json
from unittest.mock import patch

import pytest

from app.dashboard.prepared_views import MAX_INDEX_BYTES, VIEW_TTL, PreparedViews
from app.dashboard.dashboard_worktable import DashboardWorktable, ALTERNATE_ODDS_LIMIT
from app.dashboard.dashboard_snapshot import DEFAULT_VIEW, DashboardSnapshot


NOW = datetime(2026, 12, 5, 1, 30, tzinfo=timezone.utc)


async def wait_for_default(worktable, at):
    # Returning the build no longer implies the private landing page has
    # finished publishing. Wait for the exact public revision.
    async with asyncio.timeout(2):
        while not worktable.default.snapshot or worktable.default.snapshot.at != at:
            await asyncio.sleep(.001)


def test_restart_does_not_restore_a_withdrawn_novig_quote_from_the_saved_page(tmp_path):
    prepared = PreparedViews(tmp_path)
    selection = dict(sport=None, family=None, venue=None)

    def quote(identity, venue):
        return dict(id=identity, revision=identity, venue=venue, book_status='fresh',
                    calculation=dict(net_ev_ratio='1/10'), liquidity={}, display={},
                    quote_authority=dict(environment='production', eligible=True,
                                         book_valid_until=(NOW + timedelta(seconds=5)).isoformat()))

    # The last wide read preceded the withdrawals. Their narrow overlay
    # was only in memory. A healthy venue alone cannot confirm either side.
    primary, alternate, peer = quote('home', 'novig'), quote('away', 'novig'), quote('peer', 'kalshi')
    saved = dict(worktable=True, alternate_odds_limit=ALTERNATE_ODDS_LIMIT, snapshot_version='a' * 32, snapshot_built_at=NOW.isoformat(),
                 read_at=NOW.isoformat(), quote_recheck_at=primary['quote_authority']['book_valid_until'],
                 rows=[dict(primary, other_quotes=[peer]), alternate], total=2,
                 positive_offers=[primary, alternate, peer],
                 confirmed_venue_books=dict(venues=[dict(venue='novig', confirmed_priced_markets=2)]))
    with prepared.producer_lock('dashboard'):
        prepared.publish('dashboard', saved, at=NOW)
    board = DashboardWorktable(prepared, None)
    board.novig = {'health': {'state': 'running'}}
    with patch('app.dashboard.dashboard_worktable.utc', return_value=NOW + timedelta(seconds=1)):
        body = json.loads(board.response(None, None, None, selection, DEFAULT_VIEW).body)
    assert body['snapshot_state'] == 'refreshing'
    assert [row['id'] for row in body['rows']] == ['peer']
    assert not body['rows'][0]['other_quotes']
    assert [row['id'] for row in body['positive_offers']] == ['peer']
    assert body['live_total'] == body['total'] == 1
    assert not body['confirmed_venue_books'].get('venues')
    assert prepared.frame('dashboard', at=NOW)['rows'][0]['id'] == 'home'


def test_wide_save_cannot_block_narrow_delivery_or_expose_partial_board(tmp_path):
    from threading import Event

    async def check():
        block, release = Event(), Event()
        delivered = asyncio.Event()

        async def build(key=None):
            return DashboardSnapshot(dict(rows=[], read_at=NOW.isoformat()))

        prepared = PreparedViews(tmp_path)
        original = prepared.publish

        def save(*args, **kwargs):
            block.set()
            assert release.wait(3)
            return original(*args, **kwargs)

        prepared.publish = save
        board = DashboardWorktable(prepared, build, build_novig=build)
        wide = asyncio.create_task(board.run())
        narrow = asyncio.create_task(board.run_novig(lambda _: delivered.set()))
        try:
            assert await asyncio.to_thread(block.wait, 2)
            board.invalidate_novig()
            await asyncio.wait_for(delivered.wait(), 1)
            assert board.default.snapshot is None
            assert board.default.novig_snapshot.at == NOW
            release.set()
            await wait_for_default(board, NOW)
        finally:
            release.set()
            wide.cancel()
            narrow.cancel()
            await asyncio.gather(wide, narrow, return_exceptions=True)

    asyncio.run(check())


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
            return DashboardSnapshot(packet)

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
        publications = []

        def notify(snapshot, default):
            assert default and snapshot is worktable.default.snapshot
            publications.append(snapshot.packet["snapshot_version"])

        publisher = asyncio.create_task(worktable.run(notify))
        try:
            assert json.loads(response(worktable).body)['snapshot_state'] == 'preparing'
            await asyncio.wait_for(attempt.get(), 1)
            assert json.loads(response(worktable).body)['snapshot_state'] == 'preparing'
            frames.put_nowait(dict(rows=[quote('old', 'NCAAB'), quote('nhl', 'NHL')], read_at=NOW.isoformat()))
            worktable.invalidate_default()
            await asyncio.wait_for(attempt.get(), 1)
            old = response(worktable)
            old_body = json.loads(old.body)
            assert publications == [old_body["snapshot_version"]]
            assert [row['id'] for row in old_body['rows']] == ['nhl', 'old']
            assert response(worktable, old.headers['ETag']).status == 304
            restarted = response(DashboardWorktable(prepared, build))
            assert not json.loads(restarted.body)['rows']  # No current Novig read yet.
            assert prepared.frame('dashboard', at=observed_at)['rows'] == old_body['rows']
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

            elapsed += 30
            assert json.loads(response(worktable).body)['snapshot_state'] == 'delayed'
            frames.put_nowait(RuntimeError('build failed before publication'))
            await asyncio.wait_for(attempt.get(), 1)
            delayed = response(worktable, old.headers['ETag'])
            assert delayed.status == 200
            assert json.loads(delayed.body)['snapshot_state'] == 'delayed'
            assert publications == [old_body["snapshot_version"]]
            assert json.loads(delayed.body)['rows'] == old_body['rows']
            observed_at = NOW + timedelta(seconds=VIEW_TTL['dashboard'])
            expired = response(worktable, old.headers['ETag'])
            assert expired.status == 200
            assert json.loads(expired.body) == dict(worktable=True, snapshot_state='expired',
                                                    served_at=observed_at.isoformat())
            assert json.loads(response(DashboardWorktable(prepared, build)).body) == json.loads(expired.body)
            assert prepared.frame('dashboard', at=observed_at)['rows'] == old_body['rows']
            frames.put_nowait(dict(rows=[quote('new', 'NBA')], read_at=observed_at.isoformat()))
            await wait_for_default(worktable, observed_at)
            latest = response(worktable, old.headers['ETag'])
            assert latest.headers['ETag'] != old.headers['ETag']
            latest_body = json.loads(latest.body)
            assert publications == [old_body["snapshot_version"], latest_body["snapshot_version"]]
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


def test_quote_delivery_compresses_only_negotiated_pages_and_preserves_revalidation():
    from gzip import decompress
    from types import SimpleNamespace

    from aiohttp import web
    from app.dashboard.research_api import _quote_response

    packet = dict(rows=[dict(revision="a" * 64, observed_quantity="100") for _ in range(50)])
    headers = {"ETag": '"board"', "Server-Timing": "worktable;dur=5.5"}
    for accept in ("gzip, br", "gzip;q=0, *;q=1", ""):
        request = SimpleNamespace(headers={"Accept-Encoding": accept})
        response = _quote_response(request, web.json_response(packet, headers=headers))
        assert response.headers["Vary"] == "Accept-Encoding"
        assert all(response.headers[key] == value for key, value in headers.items())
        if accept == "gzip, br":
            assert response.headers["Content-Encoding"] == "gzip"
            assert json.loads(decompress(response.body)) == packet
        else:
            assert "Content-Encoding" not in response.headers
            assert json.loads(response.body) == packet
        unchanged = _quote_response(request, web.Response(status=304, headers=headers))
        assert unchanged.body is None and "Content-Encoding" not in unchanged.headers
        assert unchanged.headers["ETag"] == headers["ETag"]


def test_dashboard_schedule_uses_exact_group_members_for_coverage_and_search():
    kickoff = NOW + timedelta(hours=1)
    native_start = kickoff - timedelta(minutes=5)

    def member(event_id, start=kickoff):
        return dict(event_id=event_id, kickoff=start.isoformat())

    def game(event_id, title, members, **overrides):
        return dict(dict(event_id=event_id, title=title, league='NCAAB',
                         kickoff=kickoff.isoformat(), members=members), **overrides)

    quote = dict(id='spread', league='NCAAB', family='spread', venue='kalshi', game='LAM at Portland',
                 canonical_game_id='source:kalshi:moneyline', native_source=dict(native_event_id='spread'),
                 kickoff=kickoff.isoformat(), member_start=native_start.isoformat(),
                 posted=dict(native_price_probability='1/2'),
                 calculation=dict(net_ev_ratio='1/10'), book_status='fresh')
    games = [
        game('sgo-game', 'Lamar Cardinals at Portland',
             [member('sgo-game'), member('kalshi:moneyline', native_start),
              member('kalshi:spread', native_start), member('polymarket_us:game')],
             trail_event_id='sgo-game', aliases={'away':['lamar','lam'], 'home':['portland']}),
        game('other', 'Lamar at Portland', [member('other'), member('kalshi:spread')]),
        game('rematch', 'Lamar Cardinals at Portland',
             [member('rematch', kickoff + timedelta(hours=1))], kickoff=(kickoff + timedelta(hours=1)).isoformat()),
    ]
    board = DashboardSnapshot(dict(rows=[quote], read_at=NOW.isoformat(), scheduled_games=games))
    packet = board.select(None, None, None, **DEFAULT_VIEW)
    assert [row['event_id'] for row in packet['scheduled_games']] == ['sgo-game', 'other', 'rematch']
    assert packet['scheduled_games'][0]['trail_event_id'] == 'sgo-game'
    assert [row['event_id'] for row in packet['schedule_only']] == ['other', 'rematch']
    narrow = board.select('NCAAB', 'spread', 'kalshi', **(DEFAULT_VIEW | {'search':'Lamar @ Portland'}))
    assert [row['event_id'] for row in narrow['scheduled_games']] == ['sgo-game']
    assert not narrow['schedule_only']


def test_dashboard_cache_validator_tracks_executable_quote_deadlines(tmp_path):
    at = NOW

    def quote(identity, book_seconds, reference_seconds, *, reason=None):
        return dict(
            id=identity, league='NCAAB', family='spread', venue='novig', game='Away at Home',
            kickoff=(NOW + timedelta(minutes=8)).isoformat(), book_status='fresh',
            posted=dict(native_price_probability='1/2'), calculation=dict(net_ev_ratio='1/10'),
            display=dict(fair_odds='+105'), liquidity=dict(best_level_purchase_usd='1'),
            quote_authority=dict(
                environment='production', eligible=reason is None, reason=reason,
                book_valid_until=(NOW + timedelta(seconds=book_seconds)).isoformat(),
                reference_valid_until=(NOW + timedelta(seconds=reference_seconds)).isoformat(),
            ),
        )

    interrupted = dict(quote('interrupted', 3, 11, reason='native_book_gap'),
                       book_status='needs_recheck', eligibility_reason='native_book_gap',
                       display=dict(fair_odds=None),
                       calculation=dict(net_ev_ratio=None),
                       saved_reference=dict(odds='+105', valid_until=(NOW + timedelta(seconds=11)).isoformat()))
    worktable = DashboardWorktable(PreparedViews(tmp_path), None)
    worktable.default.snapshot = DashboardSnapshot(dict(
        rows=[quote('eligible', 6, 2), quote('alternate', 4, 4, reason='alternate_line'),
              quote('book-first', 8, 10), interrupted], read_at=NOW.isoformat(),
        snapshot_built_at=NOW.isoformat(), snapshot_version='one-snapshot',
    ))
    selection = dict(sport=None, family=None, venue=None)

    def response(etag=None):
        return worktable.response(None, None, etag, selection, DEFAULT_VIEW)

    def authority(packet, key, identity):
        return next(row['quote_authority'] for row in packet[key] if row['id'] == identity)

    with patch('app.dashboard.dashboard_worktable.utc', side_effect=lambda: at):
        initial = response()
        original = json.loads(initial.body)
        assert authority(original, 'rows', 'eligible')['eligible']
        assert original['live_total'] == 3
        assert [row['id'] for row in original['positive_offers']] == ['eligible', 'alternate', 'book-first']
        first_etag = initial.headers['ETag']

        at = NOW + timedelta(seconds=1)
        assert response(first_etag).status == 304
        at = NOW + timedelta(seconds=2)
        changed = response(first_etag)
        assert changed.status == 200
        assert changed.headers['ETag'] != first_etag
        body = json.loads(changed.body)
        assert body['snapshot_version'] == original['snapshot_version']
        state = authority(body, 'rows', 'eligible')
        assert state['reason'] == 'reference_stale' and state['eligible'] is False
        assert body['live_total'] == body['valuation_coverage']['modeled'] == 2
        assert body['valuation_coverage']['priced'] == 3
        assert {row['id'] for row in body['positive_offers']} == {'alternate', 'book-first'}
        ranked = worktable.response(None, None, None, selection, dict(DEFAULT_VIEW, view='ranked'))
        assert {row['id'] for row in json.loads(ranked.body)['rows']} == {'alternate', 'book-first'}

        at = NOW + timedelta(seconds=4)
        alternate_expired = response(changed.headers['ETag'])
        assert alternate_expired.status == 200
        assert json.loads(alternate_expired.body)['live_total'] == 1
        at = NOW + timedelta(seconds=6)
        book_expired = response(alternate_expired.headers['ETag'])
        body = json.loads(book_expired.body)
        assert authority(body, 'rows', 'eligible')['reason'] == 'native_book_confirmation_expired'
        assert body['valuation_coverage']['priced'] == 3
        assert body['valuation_coverage']['execution_recheck'] == 2

        at = NOW + timedelta(seconds=8)
        book_first = response(book_expired.headers['ETag'])
        assert authority(json.loads(book_first.body), 'rows', 'book-first')['reason'] == 'native_book_confirmation_expired'
        assert json.loads(book_first.body)['live_total'] == 1
        assert not authority(json.loads(book_first.body), 'positive_offers', 'book-first')['eligible']
        at = NOW + timedelta(seconds=10)
        after_fair = response(book_first.headers['ETag'])
        assert after_fair.status == 200
        rows = {row['id']: row for row in json.loads(after_fair.body)['rows']}
        saved = rows['book-first']
        assert saved['fair_is_saved'] and saved['book_status'] == 'fresh'
        assert saved['eligibility_reason'] == 'reference_stale' and saved['display']['net_ev'] is None
        assert rows['interrupted']['saved_reference']['valid_until']
        assert response(after_fair.headers['ETag']).status == 304
        at = NOW + timedelta(seconds=11)
        after_saved = response(after_fair.headers['ETag'])
        assert after_saved.status == 200
        gap = next(row for row in json.loads(after_saved.body)['rows'] if row['id'] == 'interrupted')
        assert gap['fair_is_saved'] and gap['book_status'] == 'needs_recheck'
        assert gap['eligibility_reason'] == 'native_book_gap' and gap['saved_reference']['valid_until'] is None
        assert response(after_saved.headers['ETag']).status == 304


@pytest.mark.parametrize('duration, pause', [(.1, 1), (.5, 2), (2, 5)])
def test_only_active_default_wakes_can_rebuild_early(tmp_path, duration, pause):
    elapsed = 0

    async def exercise():
        async def build():
            nonlocal elapsed
            elapsed = duration
            return DashboardSnapshot(dict(rows=[], read_at=NOW.isoformat()))

        worktable = DashboardWorktable(PreparedViews(tmp_path), build)
        task = asyncio.create_task(worktable.run())
        try:
            await wait_for_default(worktable, NOW)
            assert worktable._default_due(elapsed) == elapsed + 30  # Quiet reconciliation
            worktable.invalidate_default()
            assert worktable._default_due(elapsed) == elapsed + 5  # No browser yet
            selection = dict(sport=None, family=None, venue=None)
            worktable.response(None, build, None, selection, DEFAULT_VIEW)
            assert worktable._default_due(elapsed) == elapsed + pause
            assert worktable._default_due(elapsed + 60) == elapsed + 5
            worktable.response(2500, build, None, selection, DEFAULT_VIEW)
            assert worktable._default_due(elapsed) == elapsed + 5
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    with (patch('app.dashboard.dashboard_worktable.monotonic', side_effect=lambda: elapsed),
          patch('app.dashboard.dashboard_worktable.utc', return_value=NOW)):
        asyncio.run(exercise())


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
            await wait_for_default(worktable, NOW)
            elapsed = 61
            worktable.invalidate_default()
            newer = await asyncio.wait_for(published.get(), 1)
            await wait_for_default(worktable, newer)
            first = worktable.response(None, build, None, dict(sport=None, family=None, venue=None), DEFAULT_VIEW)
            assert json.loads(first.body)['publication_revision'] == newer.isoformat()
            assert newer - NOW > timedelta(seconds=60)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    with (patch('app.dashboard.dashboard_worktable.monotonic', side_effect=lambda: elapsed),
          patch('app.dashboard.dashboard_worktable.utc', side_effect=lambda: NOW + timedelta(seconds=elapsed))):
        asyncio.run(exercise())


@pytest.mark.parametrize('early, later, sport', [(50, 1, None), (129, 152, None), (129, 152, 'NBA')])
def test_kickoff_precedes_counts_and_pagination_without_rebuilding(early, later, sport):
    first = NOW + timedelta(seconds=10)
    last = NOW + timedelta(seconds=20)
    # Equal prices and EVs leave kickoff and then ID as the tie-breakers.
    # Reverse insertion order so a stable sort without the ID cannot pass.
    fixtures = [(f'offer-{i:03}', first if i < early else last, 'NBA' if i % 2 == 0 else 'NHL')
                for i in range(early + later)]
    rows = [dict(id=identity, league=league, kickoff=start.isoformat(), venue='kalshi',
                 family='spread', book_status='fresh', posted=dict(native_price_probability='1/2'),
                 calculation=dict(net_ev_ratio='1/10'), liquidity=dict(best_level_purchase_usd='50'))
            for identity, start, league in reversed(fixtures)]
    board = DashboardSnapshot(dict(rows=rows, read_at=NOW.isoformat()))
    tick = timedelta(microseconds=1)
    for at in (first - tick, first, first + tick, last):
        expected = [identity for identity, start, league in fixtures
                    if start > at and (sport is None or league == sport)]
        actual = []
        for offset in range(0, max(len(expected), 1), 50):
            page = board.select(sport, 'spread', 'kalshi', at=at, **dict(DEFAULT_VIEW, offset=offset, limit=50))
            assert page['total'] == page['live_total'] == page['stored_offers'] == len(expected)
            assert page['valuation_coverage']['priced'] == len(expected)
            assert sorted(row['id'] for row in page['positive_offers']) == expected
            ids = [row['id'] for row in page['rows']]
            assert ids == expected[offset:offset + 50]
            actual.extend(ids)
        assert actual == expected


def test_novig_fallback_prioritizes_a_current_ask_without_ev_before_paging():
    def quote(identity, minutes, seconds, price):
        return dict(id=identity, venue='novig', book_status='fresh',
                    kickoff=(NOW + timedelta(minutes=minutes)).isoformat(),
                    times=dict(received_at=(NOW + timedelta(seconds=seconds - 5)).isoformat()),
                    posted=dict(native_price_probability=price), display=dict(posted_odds='+100' if price else None),
                    calculation=dict(net_ev_ratio=None),
                    liquidity=dict(best_level_quantity='31000' if price else None),
                    quote_authority=dict(environment='production',
                                         book_valid_until=(NOW + timedelta(seconds=seconds)).isoformat()))

    board = DashboardSnapshot(dict(read_at=NOW.isoformat(), rows=[
        quote('expired', 10, 0, '1/2'), quote('empty', 15, 4, None), quote('ask', 30, 3, '1/2')]))

    def first(*, priority=True, **options):
        packet = board.select(None, None, None, current_book_first=priority, **dict(DEFAULT_VIEW, limit=1, **options))
        assert packet['live_total'] == 0 and packet['positive_offers'] == []
        return packet['rows'][0]

    assert first()['id'] == 'expired'
    assert first()['quote_authority']['eligible'] is False
    assert first()['liquidity']['best_level_quantity'] == '31000'
    assert first(at=NOW + timedelta(seconds=3))['id'] == 'expired'
    assert first(novig=dict(unknown=True))['id'] == 'expired'
    assert first(sort='oldest')['id'] == 'expired'
    assert first(sort='newest')['id'] == 'empty'
    assert first(priority=False)['id'] == 'expired'


def test_novig_overlay_reuses_only_unchanged_groups_inside_both_deadlines():
    from app.dashboard import dashboard_snapshot

    def clock(seconds):
        return (NOW + timedelta(seconds=seconds)).isoformat()

    def quote(index, *, group=None, sequence=0, quantity='15'):
        return dict(
            id=str(index), revision=f'{index}-{sequence}', ranked_bet_id=str(group or index),
            venue='novig', league='NBA', family='spread', game='Away at Home', kickoff=clock(3600),
            native_source=dict(native_event_id='game', native_market_id=str((index + 1) // 2)),
            times=dict(confirmed_at=clock(sequence)), book_status='fresh',
            display=dict(fair_odds='+100'), calculation=dict(net_ev_ratio='1/20'),
            posted=dict(native_price_probability='1/2'),
            liquidity=dict(best_level_purchase_usd='50', best_level_quantity=quantity),
            quote_authority=dict(environment='production', eligible=True,
                                 book_valid_until=clock(5 if index == 128 else 8),
                                 reference_valid_until=clock(4 if index == 128 else 9)))

    def wide():
        return DashboardSnapshot(dict(rows=[quote(i) for i in range(300)], snapshot_version='base',
                                      venue_books=[dict(venue='novig', access=dict(leagues={}))],
                                      read_at=clock(0)))

    def update(base, seconds, **changes):
        overlay = DashboardSnapshot(dict(
            rows=[quote(0, sequence=seconds, **changes)], novig_refresh_ids=['0', '299'],
            snapshot_version=f'live-{seconds}', read_at=clock(seconds)))
        return base.with_novig(overlay)

    def select(board, seconds, **overrides):
        options = dict(DEFAULT_VIEW, search='Away', sort='newest', limit=300)
        return board.select(None, None, 'novig', at=NOW + timedelta(seconds=seconds), **(options | overrides))

    base = wide()
    first = select(update(base, 1), 1)
    assert first['stored_offers'] == first['total'] == 299
    with patch.object(dashboard_snapshot, '_search', wraps=dashboard_snapshot._search) as search:
        second = select(update(base, 2, quantity='31'), 2)
        assert search.call_count < 299
    assert second['rows'][0]['liquidity']['best_level_quantity'] == '31'
    assert second['rows'][0]['revision'] == '0-2'
    assert second == select(update(wide(), 2, quantity='31'), 2)

    # Preserve both sides of a group that changes identity across blocks.
    moved = update(base, 3, group=129)
    third = select(moved, 3)
    assert third['total'] == 298 and third['stored_offers'] == 299
    assert third['rows'][0]['other_quotes'][0]['id'] == '129'
    assert third == select(update(wide(), 3, group=129), 3)
    assert select(moved, 3, offset=2, limit=1)['rows'] == third['rows'][2:3]

    def side(seconds):
        return next(row for row in select(moved, seconds)['rows'] if row['id'] == '128')

    assert side(4)['fair_is_saved'] and side(4)['liquidity']['best_level_quantity'] == '15'
    assert side(5)['book_status'] == 'fresh'
    assert side(5)['quote_authority']['eligible'] is False and side(5)['fair_is_saved']
    # The adjacent block still holds the second side of that market.
    assert select(moved, 5)['venue_books'] == third['venue_books']
    assert select(moved, 5, novig=dict(interrupted_through=clock(3)))['live_total'] == 0
    assert select(moved, 5)['live_total'] == 297
    assert select(moved, 5, horizon=timedelta(minutes=10))['total'] == 0
    assert select(moved, 5, search='Other')['total'] == 0
    assert select(moved, 5, odds_min=110, filter_odds=True)['total'] == 0
    assert select(moved, 8, view='fresh')['total'] == 298
    assert select(moved, 8)['live_total'] == 297
    assert select(moved, 9)['live_total'] == 0


def test_novig_publication_updates_a_stalled_wide_frame_before_expiry(tmp_path):
    now = NOW
    selection = dict(sport=None, family=None, venue=None)

    def quote(identity, venue, ev, *, group=None, book_seconds=5, revision=None):
        authority = dict(environment='production', eligible=True, reason=None,
                         book_valid_until=(NOW + timedelta(seconds=book_seconds)).isoformat(),
                         reference_valid_until=(NOW + timedelta(minutes=1)).isoformat()) if venue == 'novig' else None
        return dict(id=identity, revision=revision or identity, ranked_bet_id=group or identity, league='NBA', family='spread', venue=venue,
                    game='Away at Home', kickoff=(NOW + timedelta(hours=1)).isoformat(), book_status='fresh',
                    posted=dict(native_price_probability='1/2'), display=dict(posted_odds='+100'),
                    calculation=dict(net_ev_ratio=ev), quote_authority=authority,
                    liquidity=dict(best_level_purchase_usd='100'))

    def frame(*rows, read_at=NOW, version='wide', refresh_ids=None):
        return DashboardSnapshot(dict(rows=list(rows), read_at=read_at.isoformat(),
                                      novig_refresh_ids=refresh_ids,
                                      venue_books=[dict(venue=venue, access=dict(leagues={}))
                                                   for venue in ('novig', 'kalshi')],
                                      snapshot_built_at=read_at.isoformat(), snapshot_version=version))

    async def check():
        nonlocal now
        published = asyncio.Queue()
        calls = []

        async def build_novig(key):
            calls.append(key)
            return frame(quote('novig', 'novig', '-1/10', group='same', revision='replacement-novig'),
                         quote('priced-without-ev', 'novig', None), read_at=now,
                         refresh_ids=['novig', 'priced-without-ev', 'moved-outside-window'])

        board = DashboardWorktable(PreparedViews(tmp_path), None, build_novig=build_novig)
        board.default.snapshot = frame(quote('novig', 'novig', '1/5', group='same', book_seconds=1),
                                       quote('kalshi', 'kalshi', '1/10', group='same'),
                                       quote('moved-outside-window', 'novig', None))

        def response(version=None, **options):
            return board.response(None, None, version, selection, dict(DEFAULT_VIEW, **options))

        before = response()
        board.default.failed = True  # The broad publisher cannot read a new frame.
        traced = board.response(None, None, None, selection, DEFAULT_VIEW, trace_after='start')
        assert json.loads(traced.body)['delivery_turns'] == []
        now = NOW + timedelta(seconds=2)
        for _ in range(10):
            board.invalidate_novig()
        task = asyncio.create_task(board.run_novig(published.put_nowait))
        try:
            ready = await asyncio.wait_for(published.get(), 1)
            assert calls == [None]
            changed = response(before.headers['ETag'])
            packet = json.loads(changed.body)
            assert changed.status == 200 and changed.headers['ETag'] != before.headers['ETag']
            assert packet['snapshot_state'] == 'delayed' and packet['snapshot_built_at'] == NOW.isoformat()
            assert packet['publication_revision'] == now.isoformat()
            assert packet['novig_delivery'] == ready
            assert 'delivery_turns' not in packet
            def audit(after):
                return json.loads(board.response(None, None, None, selection, DEFAULT_VIEW, trace_after=after).body)

            turn, = audit('start')['delivery_turns']
            assert turn['included'] == ['replacement-novig', 'priced-without-ev']
            assert turn['excluded'] == ['moved-outside-window']
            assert turn['version'] == ready['version']
            assert not audit(ready['version'])['delivery_turns']
            assert audit('missing')['delivery_gap']
            assert ready['ready_at'] == now.isoformat()
            assert packet['snapshot_version'].endswith(ready['version'])
            kalshi, unmodeled = packet['rows']
            assert kalshi['id'] == 'kalshi'
            assert [row['revision'] for row in kalshi['other_quotes']] == ['replacement-novig']
            assert unmodeled['id'] == 'priced-without-ev' and unmodeled['book_status'] == 'fresh'
            assert packet['valuation_coverage']['priced'] == 3
            assert [row['id'] for row in packet['positive_offers']] == ['kalshi']
            assert set(row['id'] for row in json.loads(response(view='ranked').body)['rows']) == {'kalshi'}

            now = NOW + timedelta(seconds=5)
            expired = json.loads(response(changed.headers['ETag']).body)
            observed = expired['rows'][0]['other_quotes'][0]
            assert observed['book_status'] == 'fresh' and not observed['quote_authority']['eligible']
            assert observed['calculation']['net_ev_ratio'] == '-1/10'
            assert expired['valuation_coverage']['priced'] == 3

            retained = board.default.novig_snapshot
            overlay = frame(quote('new', 'novig', None, book_seconds=10), read_at=now, refresh_ids=['new'])
            overlay.retain_novig(retained, keep_removals_since=NOW)
            board.default.novig_snapshot = overlay
            board.default.projection = None
            board.default.snapshot = frame(quote('novig', 'novig', '1/10', book_seconds=10, revision='wide-is-newer'),
                                           read_at=NOW + timedelta(seconds=3), version='newer')
            merged = json.loads(response().body)
            assert {row['revision'] for row in merged['rows']} == {'new', 'wide-is-newer'}

            board.default.snapshot = None
            partial = json.loads(response().body)
            assert partial['novig_only'] and partial['valuation_coverage'] is None
            assert partial['confirmed_venue_books']['venues'] == []
            assert [entry['venue'] for entry in partial['venue_books']] == ['novig']
            assert [row['id'] for row in partial['rows']] == ['novig', 'new', 'priced-without-ev']
            assert not partial['rows'][0]['quote_authority']['eligible']
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    with patch('app.dashboard.dashboard_worktable.utc', side_effect=lambda: now):
        asyncio.run(check())


def test_old_prepared_dashboard_drops_unverifiable_coverage_while_rebuilding(tmp_path):
    built_at = NOW - timedelta(seconds=6)
    quote = dict(
        id='old-quote', league='NBA', family='spread', venue='novig', game='Away at Home',
        kickoff=(NOW + timedelta(minutes=20)).isoformat(), book_status='fresh',
        posted=dict(native_price_probability='1/2'), calculation=dict(net_ev_ratio='0'),
        quote_authority=dict(environment='production', eligible=True, reason=None,
                             book_valid_until=(NOW - timedelta(seconds=1)).isoformat(),
                             reference_valid_until=(NOW + timedelta(seconds=10)).isoformat()),
    )
    prepared = PreparedViews(tmp_path)
    worktable = DashboardWorktable(prepared, None)
    packet = dict(
        rows=[quote], positive_offers=[], read_at=built_at.isoformat(), snapshot_built_at=built_at.isoformat(),
        worktable=True, alternate_odds_limit=ALTERNATE_ODDS_LIMIT, snapshot_version='a' * 32, valuation_coverage=dict(priced=255),
        confirmed_venue_books=dict(venues=[dict(venue='novig', confirmed_priced_markets=255)]),
        venue_books=[dict(venue='novig', expiries=[dict(at=quote['kickoff'], count=255)])],
    )
    with prepared.producer_lock('dashboard'):
        prepared.publish('dashboard', packet, at=built_at)
    with patch('app.dashboard.dashboard_worktable.utc', return_value=NOW):
        response = worktable.response(None, None, None, dict(sport=None, family=None, venue=None), DEFAULT_VIEW)
    body = json.loads(response.body)
    assert body['snapshot_state'] == 'refreshing'
    assert body['valuation_coverage'] is None and body['confirmed_venue_books'] == {} and not body['venue_books']
    assert body['live_total'] == 0
    # A disk image cannot prove that the head survived shutdown.
    assert not body['rows']
    assert prepared.frame('dashboard', at=NOW)['rows'][0]['calculation']['net_ev_ratio'] == '0'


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


def test_novig_wake_survives_failed_read_and_preserves_ready_identity(tmp_path):
    from app.dashboard.dashboard_updates import DashboardUpdates

    async def check():
        queue = asyncio.Queue(maxsize=1)
        builds = []

        async def read(key):
            builds.append(key)
            if len(builds) == 1:
                raise TimeoutError('temporary read failure')
            return DashboardSnapshot(dict(rows=[], read_at=NOW.isoformat()))

        board = DashboardWorktable(PreparedViews(tmp_path), None, build_novig=read)
        updates = DashboardUpdates(None, on_novig=board.invalidate_novig)
        updates.clients[queue] = (None, dict(venue='novig'))
        notice = dict(sport='NBA', venue='novig', family='spread', revision='a' * 64,
                      commit_observed_at=NOW.isoformat())
        updates.publish([notice])
        queue.get_nowait()
        task = asyncio.create_task(board.run_novig(updates.novig_board_ready))
        try:
            await asyncio.wait_for(queue.get(), timeout=3)
            assert builds == [None, None]
            ready = board.default.novig_snapshot.packet['novig_delivery']
            assert ready['wake'] == notice
            assert not board.default.novig_failed
            updates.novig_board_ready(ready)
            updates.publish([dict(notice, revision='b' * 64)])
            message = json.loads(queue.get_nowait().removeprefix(b'data: '))
            assert message['revision'] == 'b' * 64
            assert message['novig_board_ready']
            assert message['novig_version'] == ready['version']
            assert message['novig_ready_at'] == ready['ready_at']
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(check())


def test_pending_novig_notice_uses_elapsed_build_time_for_cadence(tmp_path):
    async def check():
        publications = asyncio.Queue()
        elapsed = 0.0
        builds = []
        notice = dict(revision='b' * 64, commit_observed_at=NOW.isoformat())

        async def read(key):
            nonlocal elapsed
            builds.append(elapsed)
            if len(builds) == 1:
                board.invalidate_novig(notice)
                elapsed += 0.6
            return DashboardSnapshot(dict(rows=[], read_at=(NOW + timedelta(seconds=builds[-1])).isoformat()))

        sleep = asyncio.sleep

        async def advance(seconds):
            nonlocal elapsed
            elapsed += seconds
            await sleep(0)

        board = DashboardWorktable(PreparedViews(tmp_path), None, build_novig=read)
        board.invalidate_novig()
        with (patch('app.dashboard.dashboard_worktable.monotonic', side_effect=lambda: elapsed),
              patch('app.dashboard.dashboard_worktable.asyncio.sleep', side_effect=advance)):
            task = asyncio.create_task(board.run_novig(publications.put_nowait))
            try:
                await asyncio.wait_for(publications.get(), 1)
                ready = await asyncio.wait_for(publications.get(), 1)
                assert ready['wake'] == notice
                assert builds == [0, 0.6]
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    asyncio.run(check())


def test_commit_during_narrow_read_fences_only_the_replaced_offers(tmp_path):
    from app.dashboard.dashboard_updates import DashboardUpdates

    async def check():
        loop = asyncio.get_running_loop()
        builds, ready, release = asyncio.Queue(), asyncio.Queue(), asyncio.Queue()
        ids = ['1' * 64, '2' * 64, '3' * 64]
        old, new = 'a' * 64, 'b' * 64

        def frame(seconds, revision):
            rows = [dict(id=identity, revision=revision if i < 2 else old,
                         venue='novig', league='NBA', family='spread', game='Away at Home',
                         kickoff=(NOW + timedelta(hours=1)).isoformat(), book_status='fresh',
                         posted=dict(native_price_probability='1/2'), display=dict(posted_odds='+100'),
                         calculation=dict(net_ev_ratio='1/10'), liquidity=dict(best_level_purchase_usd='1'))
                    for i, identity in enumerate(ids)]
            return DashboardSnapshot(dict(rows=rows, read_at=(NOW + timedelta(seconds=seconds)).isoformat(),
                                          novig_refresh_ids=ids))

        async def build(key, *, changed_ids=()):
            builds.put_nowait(changed_ids)
            return await release.get()

        board = DashboardWorktable(PreparedViews(tmp_path), None, build_novig=build)
        updates = DashboardUpdates(None, on_novig=board.invalidate_novig)
        client = asyncio.Queue(maxsize=1)
        updates.clients[client] = None, dict(venue='novig')
        selection = dict(sport=None, family=None, venue=None)

        def response(etag=None):
            return board.response(None, None, etag, selection, DEFAULT_VIEW)

        board.default.snapshot = frame(0, old)
        board.finish(board.default.snapshot, 0)
        board.invalidate_novig()
        task = asyncio.create_task(board.run_novig(ready.put_nowait))
        try:
            assert not await builds.get()
            first = response()
            assert len(json.loads(first.body)['rows']) == 3
            for identity in ids[:2]:
                updates.enqueue(loop, json.dumps(dict(sport='NBA', family='spread', venue='novig',
                                                      revision=new, novig_heads={identity: new})))
            await asyncio.sleep(0)
            notice = json.loads(client.get_nowait().removeprefix(b'data: '))
            assert notice['novig_heads'] == dict.fromkeys(ids[:2], new)
            assert response(first.headers['ETag']).status == 200
            release.put_nowait(frame(1, old))
            await ready.get()
            # A late old frame cannot put either changed side back, but
            # unrelated quotes must keep their place in the ranked set.
            for key in ('rows', 'positive_offers'):
                assert [r['id'] for r in json.loads(response().body)[key]] == ids[2:]
            assert set(await builds.get()) == set(ids[:2])
            release.put_nowait(frame(2, new))
            await ready.get()
            board.default.snapshot = frame(1.5, old)
            board.finish(board.default.snapshot, 0)
            board.default.projection = None
            assert {r['id']: r['revision'] for r in json.loads(response().body)['rows']} == {
                ids[0]: new, ids[1]: new, ids[2]: old}
            assert not board.default.pending_heads
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    with patch('app.dashboard.dashboard_worktable.utc', return_value=NOW + timedelta(seconds=3)):
        asyncio.run(asyncio.wait_for(check(), 3))


def test_missing_committed_heads_are_removed_without_a_retry_loop(tmp_path):
    async def check():
        turns = []
        notified = asyncio.Queue()

        async def read(key, *, changed_ids):
            turns.append(changed_ids)
            if len(turns) == 1:
                board.invalidate_novig(dict(novig_heads={'hot': 'newer'}))
            # The entire priority batch has disappeared before the SQL read.
            return DashboardSnapshot(dict(rows=[], novig_refresh_ids=[],
                                          read_at=(NOW + timedelta(seconds=len(turns))).isoformat()))

        board = DashboardWorktable(PreparedViews(tmp_path), None, build_novig=read)
        board.invalidate_novig(dict(novig_heads={'hot': 'old', **{str(i): 'old' for i in range(255)}}))
        task = asyncio.create_task(board.run_novig(notified.put_nowait))
        try:
            for _ in range(3):
                await notified.get()
            assert [len(turn) for turn in turns] == [128, 128, 1]
            assert turns[0][0] == turns[2][0] == 'hot'
            assert len(board.default.novig_snapshot.novig_reads) == 256
            assert not board.default.pending_heads and not board.novig_wake.is_set()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(asyncio.wait_for(check(), 3))


def test_513th_pending_commit_cannot_revive_an_evicted_quote_before_the_next_sql_read(tmp_path):
    from app.dashboard.dashboard_updates import DashboardUpdates

    async def check():
        board = DashboardWorktable(PreparedViews(tmp_path), None)
        updates = DashboardUpdates(None, on_novig=board.invalidate_novig)
        client = asyncio.Queue(maxsize=1)
        updates.clients[client] = None, {}
        original = '0' * 64
        revision = 'f' * 64

        def frame(at, venues, *, narrow=False):
            rows = [dict(id=identity, revision=revision if narrow else 'a' * 64, venue=venue,
                         kickoff=(NOW + timedelta(hours=1)).isoformat(), book_status='fresh',
                         posted=dict(native_price_probability='1/2'), display=dict(posted_odds='+100'),
                         calculation=dict(net_ev_ratio='1/10'), liquidity={}) for identity, venue in venues]
            return DashboardSnapshot(dict(rows=rows, read_at=at.isoformat(),
                                          novig_refresh_ids=[original] if narrow else None))

        def current():
            response = board.response(None, None, None, dict(sport=None, family=None, venue=None), DEFAULT_VIEW)
            return {row['id']: row['revision'] for row in json.loads(response.body)['rows']}

        board.default.snapshot = frame(NOW - timedelta(seconds=1), [(original, 'novig'), ('peer', 'kalshi')])
        board.finish(board.default.snapshot, 0)
        assert original in current()
        for i in range(513):
            updates.enqueue(asyncio.get_running_loop(), json.dumps(dict(sport='NBA', family='spread', venue='novig',
                            revision=revision, novig_heads={f'{i:064x}': revision})))
        await asyncio.sleep(0)
        notice = json.loads(client.get_nowait().removeprefix(b'data: '))
        assert notice['novig_heads_overflow'] and len(notice['novig_heads']) == 512
        assert original not in board.default.pending_heads
        assert current() == {'peer': 'a' * 64}
        board.default.novig_snapshot = frame(NOW + timedelta(seconds=1), [(original, 'novig')], narrow=True)
        board.finish(board.default.novig_snapshot, 0)
        assert current() == {'peer': 'a' * 64, original: revision}

    with patch('app.dashboard.dashboard_worktable.utc', return_value=NOW):
        asyncio.run(check())


def test_markets_reschedule_replaces_both_sides_but_quote_expiry_only_removes_authority(tmp_path):
    table = DashboardWorktable(PreparedViews(tmp_path), None)

    def clock(seconds):
        return (NOW + timedelta(seconds=seconds)).isoformat()

    def side(name, kickoff, deadline, *, withdrawn=False):
        return dict(id=name, revision=f'{name}-{kickoff}-{deadline}', venue='novig', source_event_id='game',
                    kickoff=clock(kickoff), book_status='withdrawn' if withdrawn else 'fresh',
                    eligibility_reason='native_market_withdrawn' if withdrawn else None,
                    posted=dict(native_price_probability=None if withdrawn else '1/2'),
                    calculation=dict(net_ev_ratio=None if withdrawn else '1/10'),
                    liquidity=dict(best_level_purchase_usd=None if withdrawn else '1'),
                    quote_authority=dict(environment='production', eligible=not withdrawn,
                                         book_valid_until=clock(deadline)))

    def frame(read, rows, kickoff=None, *, refresh_ids=None):
        games = [] if kickoff is None else [dict(event_id='game', kickoff=clock(kickoff), league='NBA')]
        return DashboardSnapshot(dict(rows=rows, scheduled_games=games, read_at=clock(read),
                                      snapshot_built_at=clock(read), snapshot_version=str(read),
                                      novig_refresh_ids=refresh_ids))

    def check(seconds, kickoff, eligible):
        with patch('app.dashboard.dashboard_worktable.utc', return_value=NOW + timedelta(seconds=seconds)):
            packet = json.loads(table.response(None, None, None, dict(sport=None, family=None, venue=None),
                                               DEFAULT_VIEW).body)
        rows = {row['id']: row for row in packet['rows']}
        assert packet['total'] == packet['stored_offers'] == len(rows) == (2 if kickoff else 0)
        comparable = {name for name, row in rows.items() if row['book_status'] == 'fresh'}
        assert packet['live_total'] == packet['valuation_coverage']['priced'] == len(comparable)
        assert {name for name, row in rows.items() if row['quote_authority']['eligible']} == eligible
        assert {row['id'] for row in packet['positive_offers']} == comparable
        assert not packet['schedule_only']
        assert [game['kickoff'] for game in packet['scheduled_games']] == ([clock(kickoff)] if kickoff else [])
        assert all(row['kickoff'] == clock(kickoff) for row in rows.values())
        return rows

    table.default.snapshot = frame(0, [side('home', 6, 2), side('away', 6, 6)], 6)
    check(1, 6, {'home', 'away'})
    assert check(2, 6, {'away'})['home']['book_status'] == 'fresh'
    table.default.novig_snapshot = frame(3, [side('home', 6, 6, withdrawn=True)], refresh_ids=['home'])
    assert check(3, 6, {'away'})['home']['book_status'] == 'withdrawn'

    # A postponed game leaves the SQL publication. Its older narrow update
    # must neither survive that read nor overwrite the rescheduled quote.
    table.default.snapshot = frame(4, [])
    check(4, None, set())
    table.default.snapshot = frame(5, [side('home', 10, 10), side('away', 10, 10)], 10)
    assert check(6, 10, {'home', 'away'})['home']['revision'] == 'home-10-10'
    check(10, None, set())


@pytest.mark.parametrize('first', ['member_start', 'source_start'])
def test_markets_closes_at_first_linked_start_even_with_a_later_display_kickoff(first):
    early = NOW + timedelta(seconds=2)
    later = (NOW + timedelta(minutes=2)).isoformat()
    row = dict(id='quote', venue='kalshi', kickoff=later, member_start=later, source_start=later,
               book_status='fresh', posted=dict(native_price_probability='1/2'), calculation=dict(net_ev_ratio='1/10'))
    row[first] = early.isoformat()
    board = DashboardSnapshot(dict(rows=[row], read_at=NOW.isoformat()))
    before = board.select(None, None, None, at=NOW, **DEFAULT_VIEW)
    assert before['total'] == 1 and before['next_eligibility_at'] == early.isoformat()
    after = board.select(None, None, None, at=early, **DEFAULT_VIEW)
    assert after['total'] == 0 and not after['positive_offers']


@pytest.mark.parametrize('offers, schedule', [
    pytest.param([(f'early-{i:02}', 2) for i in range(50)] + [('remaining', 60)], [], id='offer-kickoff'),
    pytest.param([('remaining', 60), ('entering', 3602)], [], id='offer-enters-horizon'),
    pytest.param([('remaining', 60)], [('departing', 2)], id='schedule-only-kickoff'),
    pytest.param([('remaining', 60)], [('arriving', 3602)], id='schedule-only-enters-horizon'),
])
def test_markets_http_validator_expires_at_each_membership_boundary(tmp_path, offers, schedule):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from app.dashboard import research_api

    def clock(seconds):
        return NOW + timedelta(seconds=seconds)

    rows = [dict(id=name, venue='kalshi', kickoff=clock(start).isoformat(), book_status='fresh',
                 posted=dict(native_price_probability='1/2'), calculation=dict(net_ev_ratio='1/10'),
                 liquidity=dict(best_level_purchase_usd='1'))
            for name, start in offers]
    games = [dict(event_id=name, league='NBA', kickoff=clock(start).isoformat())
             for name, start in schedule]
    table = DashboardWorktable(PreparedViews(tmp_path), None)
    table.default.snapshot = DashboardSnapshot(dict(rows=rows, scheduled_games=games, read_at=NOW.isoformat(),
                                                    snapshot_built_at=NOW.isoformat(), snapshot_version='same'))

    async def exercise():
        app = web.Application()
        with patch.object(research_api, 'DashboardWorktable', return_value=table):
            research_api.mount(app, prepared=table.prepared)
        # The real HTTP handler reads a single fixed publication. Do not
        # start SQL listeners or publishers that can replace it mid-request.
        app.cleanup_ctx.clear()
        path = '/api/research/dashboard?view=upcoming&live=1&limit=50&offset=0&horizon_hours=1'
        async with TestClient(TestServer(app)) as client:
            async def read(at, validator=None, status=200):
                headers = {'If-None-Match': validator} if validator else {}
                with patch('app.dashboard.dashboard_worktable.utc', return_value=at):
                    async with client.get(path, headers=headers) as response:
                        assert response.status == status
                        etag = response.headers['ETag']
                        if status == 304:
                            assert etag == validator and await response.read() == b''
                            return etag
                        packet = await response.json()
                assert packet['snapshot_version'] == 'same' and packet['publication_revision'] == NOW.isoformat()
                if at < clock(2):
                    assert packet['next_eligibility_at'] == clock(2).isoformat()
                until = at + timedelta(hours=1)
                expected = [name for name, start in offers if at < clock(start) <= until]
                assert packet['total'] == packet['live_total'] == len(expected)
                assert [row['id'] for row in packet['rows']] == expected[:50]
                assert packet['scheduled_games'] == packet['schedule_only']
                assert [game['event_id'] for game in packet['schedule_only']] == [
                    name for name, start in schedule if at < clock(start) <= until]
                return etag

            tick = timedelta(microseconds=1)
            at = clock(2)
            old = await read(at - 2 * tick)
            await read(at - tick, old, 304)
            current = await read(at, old)
            assert current != old
            assert await read(at + tick, old) == current
            await read(at + tick, current, 304)

    asyncio.run(exercise())


def test_saved_markets_replay_original_pages_after_current_kickoff_and_reschedule(tmp_path):
    table = DashboardWorktable(PreparedViews(tmp_path), None)
    selection = dict(sport=None, family=None, venue=None)

    def quote(i, seconds, revision):
        return dict(id=f'offer-{i:02}', revision=revision, venue='novig', book_status='fresh',
                    kickoff=(NOW + timedelta(seconds=seconds)).isoformat(),
                    posted=dict(native_price_probability='1/2'), calculation=dict(net_ev_ratio='1/10'),
                    saved_quote=dict(display=dict(posted_odds='+100' if revision == 'original' else '+120')))

    def read(at, view, offset=0):
        with patch('app.dashboard.dashboard_worktable.utc', return_value=at):
            return json.loads(table.response(None, None, None, selection, dict(DEFAULT_VIEW, view=view, offset=offset)).body)

    def saved(at):
        first, final = read(at, 'all'), read(at, 'all', 50)
        assert first['total'] == final['total'] == first['stored_offers'] == final['stored_offers'] == 51
        assert first['live_total'] == final['live_total'] == 0
        assert not first['positive_offers'] and not final['positive_offers']
        assert first['read_at'] == final['read_at'] == NOW.isoformat()
        return first['rows'] + final['rows']

    original = DashboardSnapshot(dict(rows=[quote(i, 2 if i < 50 else 12, 'original') for i in range(51)],
                                      read_at=NOW.isoformat(), snapshot_built_at=NOW.isoformat(), snapshot_version='one'))
    table.default.snapshot = original
    captured = saved(NOW)
    assert [row['id'] for row in captured] == [f'offer-{i:02}' for i in range(51)]
    assert all(row['saved_quote']['display']['posted_odds'] == '+100' for row in captured)
    kickoff = NOW + timedelta(seconds=2)
    assert [row['id'] for row in read(kickoff, 'upcoming')['rows']] == ['offer-50']
    assert saved(kickoff) == captured

    revised = kickoff + timedelta(seconds=1)
    table.default.snapshot = DashboardSnapshot(dict(rows=[quote(0, 9, 'rescheduled'), quote(50, 12, 'original')],
                                                    read_at=revised.isoformat(), snapshot_built_at=revised.isoformat(),
                                                    snapshot_version='two'))
    current = read(revised, 'upcoming')
    assert [(row['id'], row['revision']) for row in current['rows']] == [
        ('offer-00', 'rescheduled'), ('offer-50', 'original')]
    # Replay the retained publication while the current reader knows a newer
    # head and a venue interruption. Neither changes its original evidence.
    table.default.snapshot = original
    table.default.pending_heads = {'offer-00': 'rescheduled'}
    table.novig = {'unknown': True}
    assert saved(revised) == captured


@pytest.mark.parametrize('count', [2, 51])
def test_cold_markets_landing_never_claims_a_cropped_page_is_empty_at_kickoff(tmp_path, count):
    prepared = PreparedViews(tmp_path)
    kickoff = NOW + timedelta(seconds=2)
    later = NOW + timedelta(seconds=10)
    rows = [dict(id=str(i), venue='kalshi', book_status='fresh',
                 kickoff=(later if i == count - 1 else kickoff).isoformat(),
                 posted=dict(native_price_probability='1/2'), calculation=dict(net_ev_ratio='1/10'),
                 liquidity=dict(best_level_purchase_usd='1'))
            for i in range(count)]
    games = [dict(event_id='schedule-only', league='NBA', kickoff=kickoff.isoformat())]
    published = DashboardSnapshot(dict(rows=rows, read_at=NOW.isoformat(), scheduled_games=games))
    with patch('app.dashboard.dashboard_worktable.utc', return_value=NOW):
        DashboardWorktable(prepared, None)._finish_wide(published, 0, True)
    saved = prepared.frame('dashboard', at=NOW)
    assert saved['total'] == count and len(saved['rows']) == min(count, 50)
    cold = DashboardWorktable(PreparedViews(tmp_path), None)
    with patch('app.dashboard.dashboard_worktable.utc', return_value=NOW):
        landing = json.loads(cold.response(None, None, None, dict(sport=None, family=None, venue=None), DEFAULT_VIEW).body)
    assert landing['snapshot_state'] == 'refreshing'
    assert landing['total'] == len(landing['rows']) == min(count, 50)
    assert {row['id'] for row in landing['rows']} == {row['id'] for row in landing['positive_offers']}
    assert landing['next_eligibility_at'] == kickoff.isoformat()
    with patch('app.dashboard.dashboard_worktable.utc', return_value=kickoff):
        response = cold.response(None, None, None, dict(sport=None, family=None, venue=None), DEFAULT_VIEW)
    packet = json.loads(response.body)
    if count == 51:
        assert packet['snapshot_state'] == 'preparing'
        assert 'rows' not in packet and 'total' not in packet
    else:
        assert packet['snapshot_state'] == 'refreshing'
        assert packet['total'] == packet['stored_offers'] == packet['live_total'] == 1
        assert [row['id'] for row in packet['rows']] == [row['id'] for row in packet['positive_offers']] == ['1']
        assert not packet['scheduled_games'] and not packet['schedule_only']
        assert packet['next_eligibility_at'] == later.isoformat()
    assert prepared.frame('dashboard', at=NOW) == saved


def test_global_order_survives_execution_expiry_and_an_off_page_reference_change():
    from copy import deepcopy
    from fractions import Fraction

    def clock(seconds):
        return (NOW + timedelta(seconds=seconds)).isoformat()

    def offer(i, venue='novig'):
        slot = i % 13
        # Repeated age/EV keys, a non-observation publication clock, and
        # alternatives that can beat the Novig member of their own group.
        return dict(id=f'{venue}-{i:03}', ranked_bet_id=str(i), league='NBA', family='spread',
                    venue=venue, game='Away at Home', kickoff=clock(1800), book_status='fresh',
                    times=dict(state_changed_at=clock(-i - 30), calculated_at=clock(-i),
                               received_at=clock(-slot), confirmed_at=clock(-i % 7 - 15)),
                    display=dict(posted_odds='+100', fair_odds='+110'),
                    posted=dict(native_price_probability='1/2'), liquidity=dict(best_level_purchase_usd='50'),
                    calculation=dict(net_ev_ratio=None if i == 119 else
                                     '1/5' if venue == 'kalshi' else '-2/5' if i == 118 else f'{slot - 5}/100'),
                    quote_authority=dict(environment='production', eligible=True, book_valid_until=clock(2),
                                         reference_valid_until=clock(600)) if venue == 'novig' else None)

    def board(groups):
        return DashboardSnapshot(dict(rows=deepcopy(groups), snapshot_version='wide', read_at=clock(0)))

    def scan(frame, venue, sort, seconds):
        actual = []
        for offset in (0, 50, 100):
            page = frame.select('NBA', 'spread', venue, at=NOW + timedelta(seconds=seconds),
                                **dict(DEFAULT_VIEW, search='Away', offset=offset, sort=sort, filter_odds=True))
            assert (page['total'], page['live_total']) == (120, 119)
            assert page['valuation_coverage']['execution_recheck'] == (120 if seconds >= 2 else 0)
            assert len(page['rows']) == min(50, 120 - offset)
            actual.extend((row['id'], [alt['id'] for alt in row['other_quotes']]) for row in page['rows'])
        return actual

    groups = [dict(offer(i), other_quotes=[offer(i, 'kalshi')] if i % 7 == 0 else [])
              for i in reversed(range(120))]
    groups.append(dict(offer(120), league='NFL'))
    wide = board(groups)
    for venue in ('novig', None):
        for sort in (None, 'newest', 'oldest'):
            def priority(row):
                ratio = row['calculation']['net_ev_ratio']
                value = -Fraction(ratio or '0') if not sort else (
                    datetime.fromisoformat(row['times']['received_at' if row['venue'] == 'novig'
                                                         else 'confirmed_at']).timestamp() *
                    (-1 if sort == 'newest' else 1))
                return ratio is None, value, row['id']

            expected = [sorted([row] if venue else [row, *row['other_quotes']], key=priority)
                        for row in groups if row['league'] == 'NBA']
            expected.sort(key=lambda group: priority(group[0]))
            ordered = [(head['id'], [alt['id'] for alt in others]) for head, *others in expected]
            assert scan(wide, venue, sort, 1) == scan(wide, venue, sort, 3) == ordered
            changed = dict(offer(118), calculation=dict(net_ev_ratio='1/4'), reference_as_of=clock(3))
            overlay = DashboardSnapshot(dict(rows=[deepcopy(changed)], snapshot_version='narrow',
                                             read_at=clock(3), novig_refresh_ids=[changed['id']]))
            updated = scan(wide.with_novig(overlay), venue, sort, 3)
            rebuilt = board([changed if row['id'] == changed['id'] else row for row in groups])
            assert updated == scan(rebuilt, venue, sort, 3)
            if sort:
                assert updated == ordered
            else:
                assert ordered[-2][0] == changed['id']
                assert updated == [ordered[-2], *ordered[:-2], ordered[-1]]


def test_wide_ready_preserves_commits_narrow_updates_and_stake_scopes():
    from app.dashboard.dashboard_updates import DashboardUpdates

    updates = DashboardUpdates(None)
    queue = asyncio.Queue(maxsize=1)
    updates.clients[queue] = None, {}
    notice = dict(sport='NBA', family='spread', venue='kalshi', revision='a'*64)

    def publish(amount, version):
        snapshot = DashboardSnapshot(dict(rows=[], read_at=NOW.isoformat(),
            snapshot_built_at=NOW.isoformat(), snapshot_version=version, filters=dict(min_depth_usd=amount)))
        updates.wide_board_ready(snapshot, amount == '25')

    updates.publish([notice])
    publish('25', 'previous')
    updates.novig_board_ready(dict(version='narrow', ready_at=NOW.isoformat()))
    publish('50.25', 'old-custom')
    publish('25', 'current')
    publish('12.34', 'active-custom')
    updates.publish([dict(notice, revision='b'*64)])
    message = json.loads(queue.get_nowait().removeprefix(b'data: '))
    assert message['revision'] == 'b'*64
    assert message['novig_version'] == 'narrow'
    assert message['wide_ready'] == {
        'default': dict(cents=2500, version='current', built_at=NOW.isoformat()),
        'custom': dict(cents=1234, version='active-custom', built_at=NOW.isoformat()),
    }
    updates.stopping.set()
    publish('25', 'stopped')
    assert queue.empty()


def test_published_board_distinguishes_one_rejected_game_from_a_shared_pause():
    rows = []
    for game in ('affected', 'healthy'):
        kickoff = (NOW + timedelta(hours=2)).isoformat()
        rows.append(dict(id=game, venue='kalshi', league='NBA', family='total', kickoff=kickoff,
                         source_event_id=game, reference_checked_at=NOW.isoformat(),
                         book_status='fresh', posted=dict(native_price_probability='.4'),
                         calculation=dict(net_ev_ratio='.04'), display=dict(fair_odds='+150'),
                         liquidity=dict(best_level_purchase_usd='100', price_model='net_win',
                                        target_profit_usd='25', reference_valid_until=kickoff)))
    board = DashboardSnapshot(dict(read_at=NOW.isoformat(), rows=rows))

    def select(**health):
        packet = board.select(None, None, None, **DEFAULT_VIEW, novig=health)
        return {row['id']: row.get('eligibility_reason') for row in packet['rows']}

    barrier = dict(affected=dict(received_at=NOW.isoformat()))
    assert select() == dict(affected=None, healthy=None)
    assert select(rejected_events=barrier) == dict(affected='reference_update_rejected', healthy=None)
    assert set(select(reference_interrupted_through=NOW.isoformat()).values()) == {'reference_source_interrupted'}


def test_restart_waits_for_default_depth_instead_of_serving_the_old_ranked_population(tmp_path):
    prepared = PreparedViews(tmp_path)
    worktable = DashboardWorktable(prepared, None)
    with prepared.producer_lock('dashboard'):
        prepared.publish('dashboard', dict(
            rows=[], read_at=NOW.isoformat(), snapshot_built_at=NOW.isoformat(),
            worktable=True, alternate_odds_limit=ALTERNATE_ODDS_LIMIT, snapshot_version='a'*32, filters=dict(min_depth_usd='25'),
        ), at=NOW)
    with patch('app.dashboard.dashboard_worktable.utc', return_value=NOW):
        response = worktable.response(None, None, None, dict(sport=None, family=None, venue=None), DEFAULT_VIEW)
    assert json.loads(response.body)['snapshot_state'] == 'preparing'


def test_sportsbook_commit_rechecks_interruption_even_if_the_board_finishes_first():
    from app.dashboard.dashboard_updates import DashboardUpdates

    async def scenario():
        # A status read during admission can have a later clock than the
        # provider receipt. Re-reading the exact revision alone cannot clear it.
        sampled = NOW + timedelta(milliseconds=30)
        committed = NOW + timedelta(milliseconds=86)
        deadline = (NOW + timedelta(hours=1)).isoformat()
        row = dict(id='offer', revision='same', venue='novig', league='NBA', family='spread',
                   kickoff=deadline, book_status='fresh', posted=dict(native_price_probability='.30'),
                   calculation=dict(status='positive', net_ev_ratio='5487/10000'),
                   display=dict(fair_odds='+120', net_ev='+54.87%'),
                   quote_authority=dict(environment='production', eligible=True,
                                        reference_checked_at=NOW.isoformat(),
                                        reference_valid_until=deadline, book_valid_until=deadline),
                   liquidity=dict(best_level_purchase_usd='600', modeled_net_ev='5487/10000'))
        interrupted = dict(reference_interrupted=True, reference_interrupted_through=sampled.isoformat())
        reads, results = asyncio.Queue(), asyncio.Queue()

        async def availability():
            reads.put_nowait(True)
            return await results.get()

        board = DashboardWorktable(None, None, availability, build_novig=availability)
        board.default.snapshot = DashboardSnapshot(dict(rows=[row], read_at=committed.isoformat(),
            snapshot_built_at=committed.isoformat(), snapshot_version='same', worktable=True))
        updates = DashboardUpdates(None, board.invalidate_default, board.invalidate_availability,
                                   board.invalidate_novig)

        def read(etag=None):
            response = board.response(None, None, etag, dict(sport=None, family=None, venue=None), DEFAULT_VIEW)
            assert response.status == 200
            quote, = json.loads(response.body)['rows']
            assert quote['revision'] == 'same'
            return quote, response.headers['ETag']

        task = asyncio.create_task(board.refresh_availability())
        try:
            await reads.get()
            updates.publish([dict(sport='NBA', family='spread', venue='kalshi', revision='b'*64)])
            assert not board.availability_signal.is_set()
            # The commit arrives during the first read. The wake must survive.
            updates.publish([dict(sport='NBA', family=None, venue=None, revision='a'*64)])
            assert board.availability_signal.is_set()
            results.put_nowait(interrupted)
            await reads.get()
            saved, etag = read()
            assert saved['eligibility_reason'] == 'reference_source_interrupted'
            assert saved['display']['net_ev'] is None
            # The narrow publisher already drained the original notice.
            board.novig_wake.clear()
            results.put_nowait({})
            await board.novig_wake.wait()
            current, etag = read(etag)
            assert current['display']['net_ev'] == '+54.87%' and not current['upcoming_unranked']
            updates.publish([dict(sport='NBA', family=None, venue=None, revision='c'*64)])
            await reads.get()
            board.novig_wake.clear()
            results.put_nowait(interrupted)
            await board.novig_wake.wait()
            assert read(etag)[0]['eligibility_reason'] == 'reference_source_interrupted'
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def run():
        with patch('app.dashboard.dashboard_worktable.utc', return_value=NOW + timedelta(seconds=1)):
            async with asyncio.timeout(2):
                await scenario()

    asyncio.run(run())


@pytest.mark.parametrize('saved_limit,current_limit', [(None, 500), (500, 400), (400, 500)])
def test_restart_rebuilds_incompatible_alternate_population(tmp_path, saved_limit, current_limit):
    prepared = PreparedViews(tmp_path)
    row = dict(id='away', venue='kalshi', league='NBA', family='spread', line_role='alternate',
               posted=dict(native_price_probability='17/100'), book_status='fresh',
               kickoff=(NOW + timedelta(minutes=20)).isoformat())
    packet = dict(rows=[row], total=1, worktable=True, snapshot_version='a'*32,
                  read_at=NOW.isoformat(), snapshot_built_at=NOW.isoformat())
    if saved_limit is not None:
        packet['alternate_odds_limit'] = saved_limit
    with prepared.producer_lock('dashboard'):
        prepared.publish('dashboard', packet, at=NOW)
    board = DashboardWorktable(prepared, None)
    with (patch('app.dashboard.dashboard_worktable.utc', return_value=NOW),
          patch('app.dashboard.dashboard_worktable.ALTERNATE_ODDS_LIMIT', current_limit)):
        response = board.response(None, None, None, dict(sport=None, family=None, venue=None), DEFAULT_VIEW)
    assert json.loads(response.body) == dict(worktable=True, snapshot_state='preparing')
