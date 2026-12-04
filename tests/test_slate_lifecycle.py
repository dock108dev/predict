"""The current desk and saved reads share exact occurrence and clock fixtures."""
from datetime import timedelta
import json
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from psycopg.types.json import Jsonb

from app.collection.sportsgameodds_current_rows import event_record
from app.comparison.event_eligibility import assess
from app.comparison.game_phase import price_phase
from app.dashboard import replay_api, snapshot_api
from app.normalization.college_registry import aggregate_registry
from app.storage import ordinary_publication as live
from app.storage.store import hashed, stamp
from tests.latest_board_fixture import LatestBoardFixture, SOCKET


def test_reschedule_needs_bound_schedule_history():
    start = '2026-11-15T18:30:00Z'
    old = '2026-11-15T17:00:00Z'
    seen = '2026-11-15T18:00:00Z'
    event = dict(event_id='authored-reschedule', league='NFL', starts_at=start,
                 previous_starts_at=[old], status=dict(live=False, started=False),
                 teams=dict(home=dict(name='Detroit Lions'), away=dict(name='New England Patriots')))
    linked = event_record(event, 'a'*64, seen, aggregate_registry())
    assert price_phase(linked, {}, seen) == dict(state='scheduled', reason=None, basis='linked_reschedule')
    assert assess(linked, seen)['eligible']
    for change in (dict(original_start=None, previous_starts_at=[]), dict(schedule_metadata=None), dict(competition='MLB')):
        ambiguous = dict(linked, **change)
        assert price_phase(ambiguous, {}, seen)['reason'] == 'event_reschedule_unlinked'
        assert not assess(ambiguous, seen)['eligible']
    delayed = dict(linked, status=dict(status='delayed'))
    assert price_phase(delayed, {}, seen)['reason'] == 'event_postponed'
    successive = event_record(dict(event, previous_starts_at=[old, '2026-11-15T17:45:00Z']),
                               'b'*64, seen, aggregate_registry())
    assert 'original_start' not in successive and assess(successive, seen)['eligible']


def test_live_state_clock_cannot_be_inferred_from_a_fresh_book():
    start, source, receipt = '2026-11-15T18:30:00Z', '2026-11-15T18:30:02Z', '2026-11-15T18:30:03Z'
    quote = dict(source=dict(provider='polymarket_us'), times=dict(source_at=source, received_at=receipt))
    event = dict(scheduled_start=start, status=dict(live=True, observed_at='2026-11-15T18:29:59Z'))
    assert price_phase(event, quote, receipt)['reason'] == 'post_start_game_state_unverified'
    event['status']['observed_at'] = '2026-11-15T18:30:04Z'
    assert price_phase(event, quote, receipt)['reason'] == 'event_state_future'
    event['status']['observed_at'] = start
    phase = price_phase(event, quote, receipt)
    assert phase['state'] == 'live' and phase['observed_at'] == start
    assert stamp(phase['current_until']) == stamp(source) + timedelta(seconds=15)


@skipUnless(SOCKET, 'Disposable PostgreSQL required')
class CurrentSlateLifecycle(LatestBoardFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.at = stamp(self.first['start_at']) - timedelta(hours=1)
        self.state.write(self.service)
        self.fresh_sources()
        for target in ('app.storage.comparison_snapshot.utc', 'app.storage.ordinary_publication.utc'):
            change = patch(target, side_effect=lambda: self.at.isoformat())
            change.start()
            self.addCleanup(change.stop)
        with self.connect() as db:
            db.execute('TRUNCATE comparison_policy_revision,comparison_snapshot_result,comparison_snapshot CASCADE')
            db.execute("INSERT INTO comparison_publication(kind,id,generation,facts) VALUES('live','',0,'{}')")

    def admit_aggregate(self, row, *, sports):
        from app.collection.current_database import DatabaseIngressSink

        self.service.config.update(aggregate_provider='sportsgameodds', sports=sports)
        self.state.write(self.service)
        sink = DatabaseIngressSink(SimpleNamespace(provider=self.service), self.service.config)
        with patch('app.collection.current_database.connect', self.connect), \
             patch('app.collection.current_database.utc', return_value=self.at.isoformat()):
            sink.prepare(row, self.service.states)

    def admit_sgo_page(self, raw, received_at):
        from app.collection.sportsgameodds_adapter import parse_page
        from app.collection.sportsgameodds_current_rows import current_rows
        from app.storage.sportsgameodds_reference import prepare_frames, prepare_page

        page = parse_page(json.dumps(raw).encode(), received_at)
        records, _ = current_rows(page, page.receipt_sha256)
        references = prepare_page(page)
        self.admit_aggregate(dict(type='current_aggregate_records', source='sportsgameodds',
            sport='NBA', records=records, sgo_reference_rows=references,
            sgo_event_frames=prepare_frames(page, references), receipt_sha256=page.receipt_sha256,
            event_scopes={event['event_id']: 'NBA' for event in page.events},
            complete_venues=[], received_at=received_at), sports=['NBA'])

    async def test_admitted_sgo_live_price_serves_before_ordinary_head(self):
        from tests.test_sportsgameodds_adapter import response

        self.service.config['live_enabled'] = True
        raw = response()
        event, = raw['data']
        event['status'].update(startsAt=(self.at - timedelta(seconds=6)).isoformat(), started=True, live=True)
        event['teams']['home']['names']['long'] = 'Detroit Pistons'
        event['teams']['away']['names']['long'] = 'Boston Celtics'
        source_at = (self.at - timedelta(seconds=3)).isoformat()
        odd, = event['odds'].values()
        first = dict(odd['byBookmaker']['book'], lastUpdatedAt=source_at)
        odd['byBookmaker'] = dict(novig=first, prophetx=dict(first, odds='+104'), kalshi=first)

        self.admit_sgo_page(raw, (self.at - timedelta(seconds=2)).isoformat())
        # A newer receipt may confirm an identical price. A different price
        # requires advancement of the source's own clock.
        odd['byBookmaker']['novig'] = dict(first, odds='+106')
        self.admit_sgo_page(raw, (self.at - timedelta(seconds=1)).isoformat())
        app = web.Application()
        snapshot_api.mount(app)
        query = dict(layout='desk', view='odds', browse_odds='1', phase='live', lines='all', summary='1')
        with patch.object(snapshot_api, 'connect', self.connect):
            async with TestClient(TestServer(app)) as client:
                response = await client.get('/api/comparison-current', params=query)
                self.assertEqual(response.status, 200, await response.text())
                board = await response.json()
                self.assertEqual(board['generation'], 0)
                self.assertEqual(board['publication']['current_prices'], 2)
                offers = {o['venue']: o for row in board['rows'] for o in row['offers']}
                self.assertEqual(set(offers), {'novig', 'prophetx'})
                self.assertEqual(offers['novig']['odds']['american'], '-110')

                source_at = (self.at - timedelta(seconds=1)).isoformat()
                odd['byBookmaker']['novig']['lastUpdatedAt'] = source_at
                self.admit_sgo_page(raw, self.at.isoformat())
                response = await client.get('/api/comparison-current', params=query)
                self.assertEqual(response.status, 200, await response.text())
                board = await response.json()
                self.assertEqual(board['generation'], 0)
                offers = {o['venue']: o for row in board['rows'] for o in row['offers']}
                novig = offers['novig']
                self.assertEqual(novig['odds']['american'], '+106')
                self.assertEqual((novig['source_clock_at'], novig['received_at']), (source_at, self.at.isoformat()))
                self.assertTrue(novig['live_aggregate_desk'] and novig['current'])
                self.assertIsNone(novig['value'])
                self.assertFalse(novig['trade_fee_available'])
                selection = dict(layout='desk', id=novig['id'], phase='live')
                response = await client.get('/api/comparison-current/selection', params=selection)
                detail = await response.json()
                self.assertEqual(detail['row']['price_revision'], novig['price_revision'])
                self.assertEqual(detail['evidence']['inspection']['original']['value'], '+106')
                direct = dict(query, game_key=board['rows'][0]['game_key'])
                response = await client.get('/api/comparison-current', params=direct)
                self.assertIn(novig['id'], [o['id'] for r in (await response.json())['rows'] for o in r['offers']])

                with self.connect() as db:
                    self.assertTrue(live.turn(db)['published'])
                response = await client.get('/api/comparison-current', params=query)
                published = await response.json()
                self.assertGreater(published['generation'], 0)
                self.assertIn(novig['id'], [o['id'] for r in published['rows'] for o in r['offers']])

                self.state.write(self.service, paused_sources=['novig'])
                response = await client.get('/api/comparison-current', params=query)
                self.assertEqual({o['venue'] for r in (await response.json())['rows'] for o in r['offers']}, {'prophetx'})
                self.at += timedelta(seconds=16)
                self.state.write(self.service)
                response = await client.get('/api/comparison-current', params=query)
                self.assertFalse((await response.json())['rows'])

    async def test_admitted_live_oddslink_price_uses_independent_current_sporting_state(self):
        from app.collection.oddslink_prophetx import SOURCE
        from app.storage.store import exact_time

        self.service.config['live_enabled'] = True
        start = self.at - timedelta(minutes=5)
        source_at = self.at - timedelta(seconds=4)
        home, away = 'Arizona Wildcats', 'Utah Utes'
        native_event = dict(id='independent-fixture', competition='NCAAF', scheduled_start=start.isoformat(),
                            home='NCAAF:NCAA29', away='NCAAF:NCAA732',
                            status=dict(live=True, observed_at=source_at.isoformat()))
        event_id = hashed(['polymarket_us', native_event['id']])
        with self.connect() as db:
            db.execute('INSERT INTO current_event VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
                       (event_id, 'polymarket_us', native_event['id'], 'NCAAF', start.isoformat(),
                        exact_time((start + timedelta(hours=24)).isoformat()), Jsonb(native_event), hashed(native_event)))
        capture = dict(sport_key='ncaaf', received_at=self.at.isoformat(), generated_at=self.at.isoformat(),
            sha256='a'*64, fixtures=[dict(id='public-ncaaf-fixture', sport_key='ncaaf', commence_time=start.isoformat(),
                in_play=True, home_team=home, away_team=away, bookmakers=[dict(key='prophetx', kind='exchange',
                    last_update=source_at.isoformat(), markets={'h2h':[dict(name=home, price=-110), dict(name=away, price=105)]})])])
        self.admit_aggregate(dict(type='oddslink_prophetx_records', source=SOURCE, sport='NCAAF', capture=capture),
                             sports=['NCAAF'])
        app = web.Application()
        snapshot_api.mount(app)
        query = dict(layout='desk', view='odds', browse_odds='1', phase='live', lines='all', summary='1')
        with patch.object(snapshot_api, 'connect', self.connect):
            async with TestClient(TestServer(app)) as client:
                response = await client.get('/api/comparison-current', params=query)
                self.assertEqual(response.status, 200, await response.text())
                board = await response.json()
                self.assertEqual(board['generation'], 0)
                quotes = [o for row in board['rows'] for o in row['offers']]
                self.assertEqual({o['odds']['american'] for o in quotes}, {'-110', '+105'})
                self.assertEqual({o['source_clock_at'] for o in quotes}, {source_at.isoformat()})
                self.assertTrue(all(o['current'] and o['value'] is None for o in quotes))
                native_event['status'] = dict(ended=True, observed_at=self.at.isoformat())
                with self.connect() as db:
                    db.execute('UPDATE current_event SET facts=%s,revision=%s WHERE id=%s',
                               (Jsonb(native_event), hashed(native_event), event_id))
                response = await client.get('/api/comparison-current', params=query)
                self.assertFalse((await response.json())['rows'])

    async def test_saved_routes_preserve_prices_after_kickoff_stop_and_cancellation(
        self,
    ):
        with self.connect() as db:
            turn = live.turn(db)
            self.assertTrue(turn["published"], turn)
            member = db.execute(
                "SELECT result_id FROM comparison_publication WHERE kind='component' ORDER BY id LIMIT 1"
            ).fetchone()
            sealed = snapshot_api.snapshots.unpack(
                db.execute(
                    "SELECT result FROM comparison_snapshot_result WHERE id=%s",
                    (member["result_id"],),
                ).fetchone()["result"],
                lazy=True,
                db=db,
            )
            original = sealed["rows"][0]
            game = original["game_key"]
            start = stamp(original["start_at"])
        app = web.Application()
        snapshot_api.mount(app)
        replay_api.mount(app)
        saved = dict(
            layout="desk",
            view="odds",
            browse_odds="1",
            lines="all",
            summary="1",
            dataset="retained",
            result_id=member["result_id"],
            game_key=game,
            limit="25",
        )

        async def get(client, query, path="/api/odds-replay"):
            response = await client.get(path, params=query)
            self.assertEqual(response.status, 200, await response.text())
            return await response.json()

        with (
            patch.object(snapshot_api, "connect", self.connect),
            patch.object(replay_api, "connect", self.connect),
        ):
            async with TestClient(TestServer(app)) as client:
                first = await get(client, saved)
                quote = next(
                    offer
                    for row in first["rows"]
                    for offer in row["offers"]
                    if offer["id"] == original["id"]
                )
                source = original["source"]
                event_id = hashed([source["provider"], source["native_event_id"]])
                with self.connect() as db:
                    row = db.execute(
                        "SELECT facts FROM current_event WHERE id=%s", (event_id,)
                    ).fetchone()
                    facts = dict(
                        row["facts"],
                        status=dict(
                            status="cancelled", observed_at=self.at.isoformat()
                        ),
                    )
                    db.execute(
                        "UPDATE current_event SET facts=%s,revision=%s WHERE id=%s",
                        (Jsonb(facts), hashed(facts), event_id),
                    )
                self.at = start
                self.state.write(self.service, global_stopped=True)
                after = await get(client, saved)
                self.assertEqual(after["rows"], first["rows"])
                self.assertEqual(after["replay"], first["replay"])
                detail = await get(
                    client, dict(saved, id=quote["id"]), "/api/odds-replay/details"
                )
                self.assertEqual(
                    detail["row"]["price_revision"], quote["price_revision"]
                )
                self.assertEqual(
                    detail["row"]["times"]["source_at"], quote["source_clock_at"]
                )

    async def test_live_route_requires_post_start_original_price(self):
        from tests.test_sportsgameodds_adapter import response

        self.service.config['live_enabled'] = True
        raw = response()
        event, = raw['data']
        event['eventID'] = 'post-kickoff-live-clock'
        kickoff = self.at - timedelta(seconds=2)
        event['status'].update(startsAt=kickoff.isoformat(), started=True, live=True)
        event['teams']['home']['names']['long'] = 'Detroit Pistons'
        event['teams']['away']['names']['long'] = 'Boston Celtics'
        odd, = event['odds'].values()
        original = dict(odd['byBookmaker']['book'],
                        lastUpdatedAt=(kickoff - timedelta(seconds=1)).isoformat())
        odd['byBookmaker'] = {'novig': original}
        self.admit_sgo_page(raw, self.at.isoformat())

        with self.connect() as db:
            stored = db.execute("""SELECT e.facts->'status' AS status,o.source_at
                FROM current_event e JOIN current_contract c ON e.id=c.event_id
                JOIN current_offer o ON c.id=o.contract_id
                WHERE e.native_event_id=%s AND c.venue='novig'""", (event['eventID'],)).fetchone()
            self.assertTrue(stored['status']['live'])
            self.assertLess(stamp(stored['source_at']), kickoff)
            self.assertTrue(live.turn(db)['published'])

        app = web.Application()
        snapshot_api.mount(app)
        query = dict(layout='desk', view='odds', browse_odds='1', phase='live', lines='all', summary='1', refresh='1')
        with patch.object(snapshot_api, 'connect', self.connect):
            async with TestClient(TestServer(app)) as client:
                shown = await client.get('/api/comparison-current', params=query)
                self.assertEqual(shown.status, 200, await shown.text())
                self.assertFalse((await shown.json())['rows'])

                self.at += timedelta(seconds=1)
                original['lastUpdatedAt'] = self.at.isoformat()
                self.admit_sgo_page(raw, self.at.isoformat())
                with self.connect() as db:
                    self.assertTrue(live.turn(db)['published'])
                shown = await client.get('/api/comparison-current', params=query)
                self.assertEqual(shown.status, 200, await shown.text())
                board = await shown.json()
                live_quotes = [offer for row in board['rows'] for offer in row['offers']]
                self.assertTrue(live_quotes, board)
                self.assertTrue(all(offer['current'] and offer['game_state'] == 'live'
                                    and stamp(offer['source_clock_at']) >= kickoff for offer in live_quotes))
                self.at += timedelta(seconds=16)
                self.state.write(self.service)
                shown = await client.get('/api/comparison-current', params=query)
                self.assertFalse((await shown.json())['rows'])
