"""Exercise the first-decision wave against disposable PostgreSQL and real writer locks."""

from tests import legacy_campaign_fixture
import asyncio
import json
import os
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from offline.paper import campaign_replays, workspace_runs
from app.collection.experiment_depth import ExperimentDepth
from app.collection.native_trading_identity import record as native_record
from app.collection.runtime_work import paper_progress, read_paper_audit
from app.comparison import fee_mode
from app.comparison.execution_contract import expected
from app.comparison.experiment_depth_execution import NATIVE_FIXED_PROFIT_VERSION
from app.dashboard import data_upcoming, paper_t10_api, receipt_audit
from app.research import experiment, experiment_analytics, paper, paper_board, paper_campaigns, paper_depth, paper_ledger, paper_live_results, paper_result_worker, workspace
from app.storage import acquisition_snapshot, experiment_depth, native_trading, paper_report_archive, paper_t10_trail, pregame_clock
from app.storage import native_trading_dashboard, native_trading_paper
from app.storage.current_rows import LOCK as CURRENT_ROWS_LOCK
from app.storage.store import encoded, hashed, stamp
from tests.latest_board_fixture import SOCKET, LatestBoardFixture
from tests.pregame_fixture import PregameFixture, page
from tests.test_native_trading_sql import native_book
from tests.test_paper_campaigns import native_fixed_config
from tests.test_paper_native import decision


# December 3 7:50 PM envelope bytes and audited candidate counts, ordered by
# stage arrival. Reconstructed contents include independently bound books.
SHADOW_LOAD = ((1013, 0), (2235681, 102), (2253913, 102), (1186973, 98),
               (8272069, 392), (1167887, 70), (934485, 76), (1263804, 76),
               (722294, 70), (3500533, 220), (1184536, 74), (1577220, 96))


def fixture_game(label, target):
    return dict(provider='sportsgameodds', source_event_id=label,
                event_id=hashed(label), league='NCAAB', home='home', away='away',
                title=f'{label} at Home', starts_at=experiment.clock(target + timedelta(minutes=10)),
                status={})


def fixture_capture(db, claim, at):
    event = claim['event']
    at_text = experiment.clock(at)
    snapshot = dict(event=dict(home=event['home'], away=event['away'],
                    competition=event['league'], scheduled_start=event['starts_at']),
                    times=dict(received_at=at_text, known_at=at_text),
                    source_event=dict(event_id=event['source_event_id']),
                    offers=[], coverage=dict(incomplete=False))
    checkpoint = experiment.capture(db, claim['game_id'], claim['checkpoint'], snapshot,
                                    token=claim['token'], requested_at=at, received_at=at,
                                    known_at=at, defer_comparison=True)
    assert checkpoint['state'] == 'captured', checkpoint
    return checkpoint


def witness(db, claim, checkpoint, received):
    """Use the real post-commit witness matcher with reconstructed source receipts."""
    event_id = claim['event']['source_event_id']
    pull_id, attempt_id, digest = (hashed([event_id, label]) for label in ('pull', 'attempt', 'receipt'))
    details = dict(attempt_id=attempt_id, receipt_sha256=digest,
                   checkpoint_identity=dict(id=checkpoint['id'], schedule_id=claim['schedule_id']),
                   timings=dict(checkpoint_recorded_at=checkpoint['recorded_at']))
    with db.transaction():
        db.execute('''INSERT INTO public.market_pull(pull_id,requested_at,request_scope,state,details)
            VALUES(%s,%s,%s,'complete',%s)''', (pull_id, received, Jsonb(dict(eventIDs=event_id)), Jsonb(details)))
        db.execute('''INSERT INTO public.market_pull_receipt
            (pull_id,attempt_id,receipt_sha256,received_at,membership) VALUES (%s,%s,%s,%s,%s)''',
            (pull_id, attempt_id, digest, received, Jsonb(dict(event_ids=[event_id]))))
    assert acquisition_snapshot.observe_checkpoint_commit(
        db, pull_id, checkpoint_id=checkpoint['id'], game_id=claim['game_id'],
        schedule_id=claim['schedule_id'], target_at=claim['target_at'], deadline_at=claim['deadline_at'])


def fixture_campaign(db, target, *, name=None, retained_day=False, live_net=False, source_start=None,
                     through_target=None):
    game_day = (paper_campaigns._target_day(target) if source_start is None
                else stamp(source_start).astimezone(paper_campaigns.EASTERN).date())
    day = game_day.isoformat()
    end = paper_campaigns._target_day(through_target).isoformat() if through_target is not None else day
    body = native_fixed_config(start_date=day, end_date=end, prospective_start_at=experiment.clock(target))
    if name:
        body['name'] = name
    if live_net:
        body.update(depth_policy=paper_depth.LIVE_NET_POLICY, minimum_ev='3/100',
                    bucket_edges=['3/100'], portfolio_rule=paper.MAIN_FIRST_ONE_PER_GAME)
    config = dict(paper_campaigns.configuration(body), discoverable=True)
    campaign = hashed(config)
    db.execute('UPDATE public.paper_first_decision_epoch SET active_at=%s', (target,))
    db.execute('INSERT INTO public.paper_campaign VALUES (%s,%s,%s,%s)',
               (campaign, target, Jsonb(config), len(encoded(config))))
    if retained_day:
        db.execute('INSERT INTO public.paper_campaign_day(campaign_id,game_date) VALUES (%s,%s)', (campaign, day))
    return campaign


def fixture_collector(connector, path):
    worker = SimpleNamespace(controls=lambda: dict(stopped=False, source_paused=False),
                             now=experiment.utc, experiment_late_windows=[])
    service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set(),
                              workers={'sportsgameodds': worker})
    collector = ExperimentDepth(service, connector=connector, stage_path=path)
    collector.stage.initialize()
    collector.shadow_stage.initialize()
    return collector


def stage_pair(collector, claim, case, *, expected_bytes=None, candidate_count=1):
    target = stamp(claim['target_at'])
    start = experiment.clock(target + timedelta(minutes=10))
    known = target - timedelta(seconds=1)
    source_id = claim['event']['source_event_id']
    base = experiment_depth.normalize(claim, known_at=known, observations={},
                                     reason='official_campaign_shadow_only')
    origin = collector.stage.put(base, claim['deadline_at'], known)
    if case == 'evidence_failure':
        shadow = experiment_depth.normalize_shadow(claim, origin_id=origin, known_at=known,
            reason='official_feed_gap', packed=True)
    else:
        probability = '.40' if case in ('trade', 'expired') else '.26'
        book, *_ = decision(probability=probability)
        candidate, = book['official_shadow']['candidates'].values()
        record = candidate['record']
        record['event']['scheduled_start'] = start
        receipt = candidate['book']
        expiry = experiment.clock(target + timedelta(seconds=1 if case == 'expired' else 29))
        observed_at = experiment.clock(known)
        receipt['contract']['starts_at'] = start
        receipt.update(received_at=observed_at, source_at=observed_at, valid_until=expiry,
                       receipts=[dict(path='/fixture/book', requested_at=observed_at, received_at=observed_at)])
        candidate.update(catalog_committed_at=None, book_committed_at=None, reference_valid_until=expiry)
        candidate['game_link'].update(sgo_event_id=source_id, sgo_start=start)
        candidate['reference'].update(event_id=source_id,
            prices=[dict(source_at=observed_at, received_at=observed_at) for _ in range(2)])
        identity = expected(record)['contract_id']
        candidates = {identity: candidate}
        for index in range(candidate_count - 1):
            # Reconstructed extra books pass identity validation and staging.
            market = f'rejected-fixture-book-{index}'
            rejected_record = dict(record, quote=dict(record['quote'],
                source=dict(record['quote']['source'], native_market_id=market)))
            rejected = dict(candidate, record=rejected_record, reason='fixture_book_unavailable',
                            book=dict(receipt, market_id=market, expanded_fixture_data=''))
            candidates[expected(rejected_record)['contract_id']] = rejected
        evidence = dict(candidates=candidates, source_gaps={})
        shadow = experiment_depth.normalize_shadow(claim, origin_id=origin, known_at=known,
                                                    evidence=evidence, packed=True)
        if expected_bytes:
            rejected = [row['book'] for row in shadow['official_shadow']['candidates'].values()
                        if row.get('reason') == 'fixture_book_unavailable']
            padding, remainder = divmod(expected_bytes - len(encoded(shadow)), len(rejected))
            for index, extra_book in enumerate(rejected):
                extra_book['expanded_fixture_data'] = 'x' * (padding + int(index < remainder))
            assert len(encoded(shadow)) == expected_bytes
    collector.shadow_stage.put(shadow, claim['deadline_at'], known)
    return shadow


async def publish_turn(collector):
    await collector.tick(None)
    if collector.shadow_publisher:
        await collector.shadow_publisher


def committed_rows(db, campaign):
    return db.execute('''SELECT d.*,clock_timestamp() AS first_commit_observed_at,
            g.source_event_id FROM public.paper_first_decision d
        JOIN public.ev_experiment_game g ON g.id=d.game_id
        WHERE d.campaign_id=%s ORDER BY g.source_event_id''', (campaign,)).fetchall()


def observed_official_commits(db):
    return {row['game_id']: row['seen'] for row in db.execute('''SELECT game_id,
        statement_timestamp() AS seen FROM public.ev_experiment_depth_shadow''')}


def seed_dashboard_wave(fixture, db, now, target, *, with_total=False, discover=True,
                        variant=None, quotes=None, missing_reference=False, main_spread=None, selected_bid=None,
                        production=False, main_spreads=()):
    start = target + timedelta(minutes=10)
    page_fixture = page()
    event, = page_fixture['data']
    event['status']['startsAt'] = experiment.clock(start)
    if variant:
        identity, home, away = variant
        event['eventID'] = identity
        for side, team in (('home', home), ('away', away)):
            event['teams'][side] = dict(teamID=team, names={'long': team})
    for odd in event['odds'].values():
        for book in odd['byBookmaker'].values():
            book['lastUpdatedAt'] = experiment.clock(now)
            if missing_reference:
                book['spread'] = book['spread'].replace('1.5', '2.5')
    if with_total:
        for side, opposing in (('over', 'under'), ('under', 'over')):
            books = {venue: dict(available=True, odds='-110', overUnder='200.5', lastUpdatedAt=experiment.clock(now))
                     for venue in ('fanduel', 'draftkings')}
            identity = f'points-all-game-ou-{side}'
            event['odds'][identity] = dict(oddID=identity, opposingOddID=f'points-all-game-ou-{opposing}',
                sideID=side, statEntityID='all', statID='points', periodID='game', betTypeID='ou', byBookmaker=books)
    game = dict(fixture_game(event['eventID'], target), league='NBA')
    if discover:
        experiment.discover(db, [game], at=target-timedelta(minutes=1))
    fee_mode.set_enabled(db, True)
    with patch('tests.pregame_fixture.AT', experiment.clock(now)):
        PregameFixture.ingest(fixture, db, page_fixture)
    _, original = native_book(db, now, source_event_id=event['eventID'] if variant else None)
    if quotes is None:
        quotes = (('best-at-ask', '.25', '3400'), ('second-at-ask', '.30', '4000'),
                  ('not-enough-at-ask', '.25', '3333'), ('outside-range', '.24', '10000'),
                  ('below-ev-floor', '.55', '10000'))
    books = {}
    for market, price, size in quotes:
        book = deepcopy(original)
        book.update(market_id=market, levels=[dict(price=price, quantity=size)])
        book['_record']['quote']['source']['native_market_id'] = market
        if market == main_spread or market in main_spreads:
            book['_record']['comparison_source_metadata']['alternate'] = False
        if selected_bid:
            book['selected_best_bid_probability'] = selected_bid
        books[market] = book
    if with_total:
        total = deepcopy(original)
        record = native_record('novig', total['_record']['event'], 'total', 'over', 'buy',
                              'total', 'over', '200.5', settlement={}, main=True)
        total.update(market_id='total', outcome_id='over', opposite_outcome_id='under', _record=record,
                     contract=dict(total['contract'], **expected(record)))
        books['total'] = total
    if production:
        from tests.novig_paper_fixture import production_receipt, running_sources

        running_sources(db, experiment.utc())
        books = {market: production_receipt(book) for market, book in books.items()}
    assert native_trading.publish(db, books, at=now)['published'] == len(books)
    return game


def corrupt_spread_reference(db, event_id):
    db.execute('''UPDATE public.native_trading_snapshot s
        SET payload=jsonb_set(s.payload,'{reference,probability}',to_jsonb('invalid fixture probability'::text))
        FROM public.native_trading_offer o WHERE o.snapshot_id=s.id AND o.family='spread'
            AND o.game_link->>'sgo_event_id'=%s''', (event_id,))


def old_shortlist(offers, minimum_ev):
    """Apply the former full-reader gates only after materializing each offer."""
    eligible = []
    malformed = 0
    for offer in offers:
        reference = offer['reference']
        price = offer['quote']['posted'].get('native_price_probability')
        if not (legacy_executable(offer) and reference and reference.get('probability') and price):
            continue
        try:
            price = Fraction(price)
            probability = Fraction(reference['probability'])
        except (ArithmeticError, TypeError, ValueError):
            malformed += 1
            continue
        if Fraction(1, 4) <= price <= Fraction(3, 4) and probability / price - 1 >= minimum_ev:
            eligible.append(offer)
    return eligible, malformed


def legacy_executable(offer):
    state = offer['state']
    return bool(state['fresh'] and not state['execution_expired'] and state['posted_probability'])


def worker_tick(connector):
    stop = Event()
    result = {}

    def report(name, status):
        result[name] = status.copy()
        stop.set()

    paper_result_worker.run_dashboard_decisions(stop, connector=connector, report=report)
    return result['decisions']


def reprice_spread(db, source_event_id, at, *, sequence=11, main=False, production=False):
    _, book = native_book(db, at, source_event_id=source_event_id)
    market = 'best-at-ask'
    book.update(market_id=market, sequence=sequence, levels=[dict(price='.35', quantity='5000')])
    book['_record']['quote']['source']['native_market_id'] = market
    if main:
        book['_record']['comparison_source_metadata']['alternate'] = False
    if production:
        from tests.novig_paper_fixture import production_receipt

        production_receipt(book)
    assert native_trading.publish(db, {market: book}, at=at)['published'] == 1
    return db.execute('''SELECT snapshot_id FROM public.native_trading_offer
        WHERE native_market_id=%s AND game_link->>'sgo_event_id'=%s''', (market, source_event_id)).fetchone()['snapshot_id']


class WaveFixture(LatestBoardFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        with self.connect() as db:
            db.execute('''TRUNCATE public.ev_experiment_game,public.ev_experiment_record,public.paper_campaign,
                public.research_workspace_run,public.paper_result_input,public.market_pull,
                public.native_trading_sgo_game,public.native_trading_offer,public.native_trading_snapshot CASCADE''')
            db.execute('INSERT INTO public.ev_experiment_accounting(singleton) VALUES (true) ON CONFLICT DO NOTHING')
        folder = TemporaryDirectory(prefix='predict-first-decision-')
        self.addCleanup(folder.cleanup)
        self.stage_path = Path(folder.name) / 'stage.sqlite3'
        journal = patch.dict(os.environ, {'PREDICT_BET_JOURNAL_PATH': str(Path(folder.name) / 'bets.sqlite3')})
        journal.start()
        self.addCleanup(journal.stop)

    def prepare_wave(self, target, labels, *, overlapping=False, offsets=None):
        early = target - timedelta(minutes=2)
        offsets = offsets or {}
        events = [fixture_game(label, target + timedelta(seconds=offsets.get(label, 0))) for label in labels]
        if overlapping:
            events.append(fixture_game('protected-overlap', target + timedelta(seconds=2)))
        with self.connect() as db:
            campaign = fixture_campaign(db, target, retained_day=True)
            experiment.discover(db, events, at=early)
            while early_claims := experiment.due(db, at=early, limit=len(events)):
                for claim in early_claims:
                    fixture_capture(db, claim, early)
            claims = {}
            latest = target + timedelta(seconds=max((2, *offsets.values())))
            while late_claims := experiment.due(db, at=latest, late_only=True, limit=len(events)):
                claims.update({claim['event']['source_event_id']: claim for claim in late_claims})
        assert set(claims) == {event['source_event_id'] for event in events}
        return campaign, claims

    def restart_collector(self):
        return fixture_collector(self.connect, self.stage_path)


@skipUnless(SOCKET, 'Disposable PostgreSQL required')
class FirstDecisionWaveSQL(WaveFixture):
    async def test_stop_during_native_window_prevents_late_trade(self):
        with self.connect() as db:
            now = experiment.utc()
            target = now - timedelta(seconds=1)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            campaign = fixture_campaign(db, target)
            seed_dashboard_wave(self, db, now, target,
                quotes=[('best-at-ask', '.30', '4100')], main_spread='best-at-ask', production=True)
            # The target is already past, but its ten-second purchase window
            # is still open. Capture the stale selection before retiring it.
            due, = paper_board._due(db, experiment.utc())
            assert due['campaign_id'] == campaign
            paper_campaigns.retire(db, campaign, {'cutoff_at': None})
            assert paper_board.publish(db) == 0
            assert not paper_board._due(db, experiment.utc())
            assert not paper_board._save(db, due, 'trade', 'qualified_dashboard_trade', now,
                [dict(quote_expires_at=experiment.clock(now + timedelta(seconds=8)))])
            assert not committed_rows(db, campaign)

    async def test_dispatch_checks_match_before_selecting_active_head_and_falls_back(self):
        at = experiment.utc()
        with self.connect() as db:
            seed_dashboard_wave(self, db, at, at)
            offers = db.execute("SELECT id FROM native_trading_offer ORDER BY id").fetchall()
            self.assertEqual(len(offers), 5)
            # The most preferred summary can be unmatched or published after
            # the dispatch snapshot. Neither may hide a valid lower head.
            for index, item in enumerate(offers):
                db.execute("""UPDATE native_trading_offer SET active=%s, published_at=%s,
                    record=jsonb_set(record,'{event,fixture}',to_jsonb(%s::int)),
                    game_link=game_link||%s WHERE id=%s""",
                    (index != 2, at+timedelta(seconds=1) if index == 1 else at, index,
                     Jsonb({'status': 'unresolved' if index == 0 else 'matched'}), item['id']))

            def selected():
                row, = db.execute(paper_board.DISPATCH_PUBLISHED + " SELECT * FROM published",
                    dict(at=at, lead=timedelta(minutes=10), skew=pregame_clock.KICKOFF_TOLERANCE,
                         event=None)).fetchall()
                return row['native_event']['fixture']

            self.assertEqual(selected(), 3)
            db.execute('UPDATE native_trading_offer SET active=false')
            self.assertEqual(selected(), 2)

    async def test_reset_candidates_skip_busy_exact_market_and_freeze_one_work_with_alternate(self):
        from app.research import paper_audit_storage
        from app.storage.native_trading import EXACT_MARKET_LOCK

        with self.connect() as db:
            previous = legacy_campaign_fixture.activate_novig_week(db)
            now = experiment.utc()
            in_progress = seed_dashboard_wave(self, db, now, now-timedelta(minutes=2),
                quotes=[('already-open', '.30', '10000')], main_spread='already-open', production=True)
            reset = legacy_campaign_fixture.restart_novig_week(db, previous['id'])
            opened = stamp(reset['activation_at'])
            now = experiment.utc()
            paper_t10_trail.record_sportsbook(db, [(in_progress['source_event_id'], stamp(in_progress['starts_at']))],
                                               received_at=now, at=now)
            self.assertEqual(paper_board._due(db, now), [])
            self.assertIsNone(db.execute('SELECT 1 FROM public.paper_t10_trail WHERE campaign_id=%s',
                                         (reset['id'],)).fetchone())
            db.execute('INSERT INTO public.novig_paper_activation(campaign_id,activated_at) VALUES (%s,%s)',
                       (reset['id'], opened))
            slate = seed_dashboard_wave(self, db, now, opened+timedelta(microseconds=1),
                variant=('next-reset-occurrence', 'Denver Nuggets', 'Chicago Bulls'), production=True,
                quotes=[('first-busy', '.25', '10000'), ('second-current', '.30', '10000'),
                        ('third-current', '.35', '10000'), ('below-floor', '.65', '10000')],
                main_spreads=('first-busy','second-current','third-current','below-floor'))
            heads = {row['native_market_id']:row for row in db.execute('''SELECT
                id,native_market_id,snapshot_id,book FROM public.native_trading_offer
                WHERE game_link->>'sgo_event_id'=%s''', (slate['source_event_id'],))}
            busy = heads['first-busy']['book']
            with self.connect() as writer, writer.transaction():
                writer.execute('SELECT pg_advisory_xact_lock(%s,hashtext(%s))',
                               (EXACT_MARKET_LOCK, busy['event_id']+'|'+busy['market_id']))
                self.assertGreater(paper_board.publish(db), 0)

            frozen, = committed_rows(db, reset['id'])
            ticket, = frozen['payload']['tickets']
            self.assertEqual(ticket['frozen_quote_id'], heads['second-current']['snapshot_id'])
            self.assertLess(frozen['decided_at'], stamp(ticket['quote_expires_at']))
            work, = db.execute('SELECT ticket_id,intent_id FROM public.novig_paper_work WHERE campaign_id=%s',
                               (reset['id'],)).fetchall()
            self.assertEqual(work, dict(ticket_id=ticket['id'], intent_id=None))
            audit, = db.execute('SELECT * FROM public.paper_price_audit_decision WHERE campaign_id=%s',
                                (reset['id'],)).fetchall()
            self.assertIn('audit_storage', audit['payload'])
            decision = paper_audit_storage.hydrate(db, audit)['payload']
            self.assertEqual(decision['offer_revision'], ticket['frozen_quote_id'])
            plan = decision['candidate_set']
            self.assertEqual(plan['primary_ordinal'], 2)
            self.assertEqual([(item['offer_revision'], item['reason']) for item in plan['production_attempts']],
                            [(heads['first-busy']['snapshot_id'], 'publication_busy'),
                             (heads['second-current']['snapshot_id'], None),
                             (heads['third-current']['snapshot_id'], None)])
            self.assertEqual(plan['production_attempts'][0]['authority'], 'exact_market_writer')
            self.assertEqual(plan['production_attempts'][0]['offer_id'], heads['first-busy']['id'])
            self.assertTrue(plan['production_attempts'][0]['selection'])
            alternate, = plan['alternates']
            self.assertEqual(alternate['ordinal'], 3)
            self.assertNotEqual(alternate['ticket_id'], ticket['id'])
            self.assertEqual(alternate['decision']['offer_revision'], heads['third-current']['snapshot_id'])
            self.assertEqual(alternate['decision']['market_rules'], alternate['source_evidence']['market_rules'])
            self.assertNotIn(reset['id'], {row['campaign_id'] for row in paper_board._due(db, experiment.utc())})
            paper_board.publish(db)
            same, = committed_rows(db, reset['id'])
            same.pop('first_commit_observed_at')
            frozen.pop('first_commit_observed_at')
            self.assertEqual(same, frozen)
            self.assertEqual(db.execute('SELECT ticket_id,intent_id FROM public.novig_paper_work WHERE campaign_id=%s',
                                        (reset['id'],)).fetchall(), [work])

    async def test_concurrent_t10_attempt_does_not_rollback_repeatable_read_offer(self):
        from tests.novig_paper_fixture import production_receipt

        with self.connect() as db:
            week = legacy_campaign_fixture.activate_novig_week(db)
            win25 = next(variant['id'] for variant in week['variants'] if variant['key'] == 'win_25')
            now = experiment.utc()
            market = 'same-window-offer'
            game = seed_dashboard_wave(self, db, now, now-timedelta(seconds=1), production=True,
                quotes=[(market, '.65', '10000')], main_spread=market)
            event, start = game['source_event_id'], stamp(game['starts_at'])

            def head():
                return db.execute("""SELECT id,snapshot_id,book,record FROM public.native_trading_offer
                    WHERE native_market_id=%s""", (market,)).fetchone()

            initial = head()

            def publish(seconds, price):
                received = now + timedelta(seconds=seconds)
                book = production_receipt(dict(initial['book'], _record=initial['record'],
                    source_at=received.isoformat(), received_at=received.isoformat(),
                    sequence=initial['book']['sequence']+seconds,
                    valid_until=(received+timedelta(seconds=5)).isoformat(),
                    levels=[dict(price=price, quantity='10000')]))
                return native_trading.publish(db, {initial['id']:book}, at=received)

            with db.transaction():
                db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
                self.assertEqual(head()['snapshot_id'], initial['snapshot_id'])
                # This real independent request writer changes the trail
                # after the native writer takes its publication snapshot.
                with self.connect() as attempts:
                    paper_t10_trail.record_attempts(attempts, [dict(source_event_id=event, starts_at=start,
                        native_event_id=initial['book']['event_id'], market_id=market, selected_at=now,
                        started_at=now, response_at=now, http_status=200, valid_until=initial['book']['valid_until'])])
                self.assertEqual(publish(2, '.6')['published'], 1)

            committed = head()
            self.assertNotEqual(committed['snapshot_id'], initial['snapshot_id'])
            self.assertEqual(committed['book']['levels'][0]['price'], '.6')
            retained, = paper_t10_api.read(db, {'campaign_id':win25, 'event_id':event})['rows']
            self.assertEqual(retained['offer_revision'], initial['snapshot_id'])
            self.assertEqual(retained['book_attempts'][0][0], market)
            self.assertEqual(db.execute("""SELECT occurrences FROM public.receipt_audit_gap
                WHERE source='all' AND boundary='paper_t10_offer' AND reason='concurrent_write'""").fetchone(),
                {'occurrences':1})

            self.assertEqual(publish(3, '.55')['published'], 1)
            restored, = paper_t10_api.read(db, {'campaign_id':win25, 'event_id':event})['rows']
            self.assertEqual(restored['offer_revision'], head()['snapshot_id'])
            self.assertEqual(restored['book_attempts'], retained['book_attempts'])

    async def test_win25_trail_retains_late_book_and_current_unqualified_production(self):
        with self.connect() as db:
            week = legacy_campaign_fixture.activate_novig_week(db)
            win25 = next(variant['id'] for variant in week['variants'] if variant['key'] == 'win_25')
            now = experiment.utc()
            # The window was already open when the campaign activated, as
            # allowed by the live decision worker. The attempt is past T−10 +10s.
            target = now - timedelta(minutes=7)
            game = seed_dashboard_wave(self, db, now, target, production=True,
                quotes=[('below-floor', '.65', '10000')], main_spread='below-floor')
            event, start = game['source_event_id'], stamp(game['starts_at'])
            paper_t10_trail.record_sportsbook(db, [(event, start)], received_at=now, at=now)
            head = db.execute("""SELECT id,snapshot_id,book,published_at FROM public.native_trading_offer
                WHERE native_market_id='below-floor'""").fetchone()
            paper_t10_trail.record_attempts(db, [dict(source_event_id=event, starts_at=start,
                native_event_id=head['book']['event_id'], market_id='below-floor', selected_at=now,
                started_at=now, response_at=now, http_status=200, valid_until=head['book']['valid_until'])])
            self.assertEqual(paper_board.publish(db), 0)
            observed, = paper_t10_api.read(db, {'campaign_id':win25, 'event_id':event})['rows']
            self.assertEqual(observed['working_disposition'], 'working_admitted')
            self.assertEqual(observed['offer_revision'], head['snapshot_id'])
            self.assertEqual(observed['book_attempts'][0][0], 'below-floor')
            self.assertEqual(observed['production_disposition'], 'current_production_seen')
            first = observed['first_current_production']
            self.assertEqual((first['offer_id'], first['revision'], first['count']),
                             (head['id'], head['snapshot_id'], 1))
            self.assertLessEqual(head['published_at'], stamp(first['visible_at']))
            self.assertLess(stamp(first['visible_at']), min(start, stamp(first['book_until']),
                                                          stamp(first['reference_until'])))
            self.assertEqual(observed['latest_assessment']['assessment']['qualified'], 0)

            expired = stamp(first['book_until'])
            row = next(row for row in paper_board._due(db, expired) if row['campaign_id'] == win25)
            offers = native_trading_paper.paper_offers(db, game=(event, start), at=expired, observed=True,
                venue='novig', minimum_ev=Fraction('0.03'), require_execution_authority=True)
            paper_board._record_assessment(db, row, {'assessed_at':expired}, offers, 0,
                                           offers.rejections, offers.examples)
            retained, = paper_t10_api.read(db, {'campaign_id':win25, 'event_id':event})['rows']
            self.assertEqual(retained['first_current_production'], first)
            self.assertEqual(retained['latest_assessment']['assessment']['current_production_count'], 0)

    async def test_novig_week_activation_acknowledgement_through_the_normal_worker(self):
        with self.connect() as db:
            self.assertEqual(paper_campaigns.novig_week_status(db)['state'], 'unconfigured')
            seed = experiment.utc()
            opens = seed + timedelta(minutes=5)
            seed_dashboard_wave(self, db, seed, opens)
            first = legacy_campaign_fixture.activate_novig_week(db)
            self.assertIsNone(first['collector'])
            self.assertEqual(legacy_campaign_fixture.activate_novig_week(db), first)
            self.assertEqual(stamp(first['expires_at']) - stamp(first['activation_at']), timedelta(hours=168))
            self.assertEqual(stamp(first['activation_at_eastern']), stamp(first['activation_at']))
            self.assertEqual(first['venue_policy']['allow'], ['novig'])
            self.assertEqual(first['execution'], 'paper_only')
            self.assertEqual(len({row['id'] for row in first['variants']}), 3)
            self.assertEqual(len(paper_campaigns.discovery(db)['campaigns']), 1)
            self.assertEqual(worker_tick(self.connect)['state'], 'running')
            active = paper_campaigns.novig_week_status(db)
            self.assertEqual(active['collector']['due_games'], 0)
            self.assertEqual(stamp(active['collector']['next_window_at']), opens)
            child = first['variants'][1]['id']
            self.assertEqual(paper_ledger.read_paper_trades(db, child)['campaign']['id'], child)
            self.assertEqual(paper_campaigns.retire(db, child, {'cutoff_at': None})['id'], first['id'])
            self.assertEqual(legacy_campaign_fixture.activate_novig_week(db)['state'], 'stopped')
            self.assertEqual(db.execute('SELECT count(*) n FROM paper_campaign_retirement').fetchone()['n'], 3)

    async def test_novig_week_uses_prospective_window_and_independent_variant_slots(self):
        with self.connect() as db:
            now = experiment.utc()
            target = now - timedelta(seconds=1)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            existing = fixture_campaign(db, target)
            game = seed_dashboard_wave(self, db, now, target,
                quotes=[('best-at-ask', '.30', '4100')], main_spread='best-at-ask', selected_bid='.28',
                production=True)
            self.assertEqual(paper_board.publish(db), 1)
            self.assertEqual(committed_rows(db, existing)[0]['state'], 'trade')
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=clock_timestamp()')
            week = legacy_campaign_fixture.activate_novig_week(db)
            started = stamp(week['activation_at'])
            kickoff = stamp(game['starts_at'])
            self.assertLess(target, started)
            self.assertEqual(paper_board._due(db, started - timedelta(microseconds=1)), [])
            due = paper_board._due(db, started)
            self.assertCountEqual([row['config']['variant'] for row in due], ['win_25', 'win_5', 'post_only'])
            self.assertTrue(all(paper_board._within_read_window(row, started) for row in due))
            self.assertTrue(all(not paper_board._within_read_window(row, kickoff) for row in due))
            self.assertEqual(paper_board.publish(db), 3)
            self.assertEqual(paper_board.publish(db), 0)
            for variant in week['variants']:
                decision, = committed_rows(db, variant['id'])
                self.assertEqual(decision['payload']['decision_policy'], paper_depth.LIVE_NET_POLICY)
                self.assertGreaterEqual(decision['board_read_at'], started)
                self.assertLess(decision['decided_at'], kickoff)
                if variant['key'] == 'post_only':
                    intent = decision['payload']['post_only']
                    self.assertEqual(decision['payload']['tickets'], [])
                    self.assertEqual(intent['fill_state'], 'unknown')
                    self.assertLess(Fraction(intent['book_bid']), Fraction(intent['limit_price']))
                    self.assertLess(Fraction(intent['limit_price']), Fraction(intent['book_ask']))
                else:
                    ticket, = decision['payload']['tickets']
                    self.assertEqual(ticket['venue'], 'novig')
                    self.assertGreaterEqual(Fraction(ticket['win_profit_usd']), Fraction(variant['target_profit_usd']))
            frozen = db.execute("""SELECT campaign_id,payload FROM paper_price_audit_decision
                ORDER BY campaign_id""").fetchall()
            # A repaired exact link may name a different sportsbook event.
            # Each variant has already acted on this exact native occurrence.
            for witness in frozen:
                claimed = next(row for row in due if row['campaign_id'] == witness['campaign_id'])
                market = witness['payload']['market']
                winning_offer = {'book': {'event_id':market['event_id'],
                                         'contract':{'starts_at':market['native_start_at']}}}
                relinked = dict(claimed, source_event_id='late-verified-source-alias',
                                game_id='alias-game-id', schedule_id='alias-schedule-id')
                self.assertEqual(paper_board._save(db, relinked, 'pass', 'alias_recheck', now,
                                                   winning_offer=winning_offer), 0)
                self.assertFalse(paper_board._within_read_window(relinked, kickoff))
            self.assertEqual(db.execute("""SELECT campaign_id,payload FROM paper_price_audit_decision
                ORDER BY campaign_id""").fetchall(), frozen)
            expires = stamp(week['expires_at'])
            last_target = expires - timedelta(seconds=20)
            seed_dashboard_wave(self, db, last_target, last_target,
                variant=('late-paper-week', 'New York Knicks', 'Brooklyn Nets'), quotes=[])
            before_expiry = paper_board._due(db, expires - timedelta(microseconds=1))
            self.assertEqual(len(before_expiry), 3)
            self.assertTrue(all(row['source_event_id'] == 'late-paper-week' for row in before_expiry))
            self.assertTrue(all(row['decision_deadline'] > expires for row in before_expiry))
            self.assertEqual(paper_board._due(db, expires), [])
            from app.research import novig_week_report
            current = novig_week_report.read(db, export=True)
            self.assertEqual(current['state'], 'week_to_date')
            self.assertEqual(current['window']['scheduled_hours'], 168)
            self.assertEqual(current['variants']['win_25']['coverage_denominator'], 1)
            self.assertEqual(current['comparable_occurrences'], 1)
            self.assertEqual(current['variants']['post_only']['post_only']['fill_states'], {'unknown': 1})
            self.assertEqual(current['exact_taker_occurrences'], 1)
            self.assertEqual(current['exact_taker_graded_occurrences'], 0)
            pending = novig_week_report.read(db, at=expires)
            self.assertEqual(pending['state'], 'final')
            self.assertEqual(pending['window']['observed_through'], week['expires_at'])
            self.assertEqual(pending['window']['open_window_games'], 0)
            self.assertEqual(pending['variants']['win_25']['financial']['pending_trades'], 1)
            self.assertIsNone(pending['variants']['win_25']['financial']['actual_pnl_usd'])
            with patch.object(experiment, 'utc', return_value=expires):
                self.assertEqual(paper_campaigns.novig_week_status(db)['state'], 'expired')
                final = dict(game, source='sportsgameodds', event_id=game['source_event_id'], final=True,
                             result='completed', home_score=110, away_score=80,
                             receipt_sha256=hashed('novig-week-retained-final'),
                             received_at=expires.isoformat(), knowledge_at=expires.isoformat())
                self.assertEqual(experiment.observe_outcomes(db, [final], at=expires)['matched'], 1)
                self.assertEqual(paper_live_results.publish(db), 3)
                for variant in week['variants'][:2]:
                    saved, = paper_ledger.read_paper_trades(db, variant['id'])['rows']
                    ticket, = saved['tickets']
                    grade = saved['result']['tickets'][ticket['id']]
                    self.assertEqual(grade['state'], 'win')
                    self.assertGreaterEqual(Fraction(grade['pnl_usd']), Fraction(variant['target_profit_usd']))
                graded = novig_week_report.read(db, at=expires + timedelta(seconds=1), export=True)
                self.assertEqual(graded['window'], pending['window'])
                self.assertEqual(graded['exact_taker_graded_occurrences'], 1)
                for key in ('win_25', 'win_5'):
                    row = next(item for item in graded['evidence']['selected'] if item['variant'] == key)
                    expected = row['decision']['result']['tickets'][row['terms']['id']]
                    totals = graded['variants'][key]['exact_taker_comparison']
                    self.assertEqual(totals['comparable_trades'], 1)
                    self.assertEqual(totals['actual_pnl_usd'], expected['pnl_usd'])
                    self.assertEqual(totals['expected_pnl_usd'], expected['expected_usd'])

    async def test_novig_week_win_five_does_not_consume_win_twenty_five_or_reschedule_slots(self):
        with self.connect() as db:
            at = experiment.utc()
            target = at - timedelta(minutes=4)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            week = legacy_campaign_fixture.activate_novig_week(db)
            by_variant = {row['key']: row['id'] for row in week['variants']}
            event = ('novig-depth-comparison', 'Milwaukee Bucks', 'Orlando Magic')
            seed_dashboard_wave(self, db, at, target, variant=event,
                quotes=[('small', '.30', '1000')], main_spread='small', production=True)
            self.assertEqual(paper_board.publish(db), 1)
            comparison, = committed_rows(db, by_variant['win_5'])
            self.assertEqual(comparison['state'], 'trade')
            self.assertEqual(committed_rows(db, by_variant['win_25']), [])

            seed_dashboard_wave(self, db, experiment.utc(), target, variant=event,
                quotes=[('large', '.30', '5000')], main_spread='large', production=True)
            self.assertEqual(paper_board.publish(db), 1)
            baseline, = committed_rows(db, by_variant['win_25'])
            self.assertEqual(baseline['state'], 'trade')
            self.assertGreater(baseline['decided_at'], comparison['decided_at'])

            moved = target + timedelta(minutes=1)
            seed_dashboard_wave(self, db, experiment.utc(), moved, variant=event,
                quotes=[('moved', '.30', '5000')], main_spread='moved', production=True)
            self.assertEqual(paper_board.publish(db), 0)
            self.assertEqual(len(committed_rows(db, by_variant['win_25'])), 1)
            self.assertEqual(len(committed_rows(db, by_variant['win_5'])), 1)

    async def test_novig_report_miss_needs_current_authority_and_no_later_trade(self):
        from app.research import novig_week_report

        with self.connect() as db:
            week = legacy_campaign_fixture.activate_novig_week(db)
            at = experiment.utc()
            target = at - timedelta(minutes=2)
            seed_dashboard_wave(self, db, at, target,
                variant=('qualified-no-commit', 'Boston Celtics', 'Miami Heat'),
                quotes=[('main', '.30', '5000')], main_spread='main', production=True)
            with patch.object(paper_board, '_confirm_current_quote', return_value=('publication_busy', 'runtime')):
                self.assertEqual(paper_board.publish(db), 0)
            expiry = stamp(week['expires_at'])
            no_authority = novig_week_report.read(db, at=expiry)
            self.assertFalse(no_authority['variants']['win_25']['missed_games'])
            active = paper_board._save

            def refuse_baseline(db, row, *args, **kwargs):
                return 0 if row['campaign_id'] == week['id'] else active(db, row, *args, **kwargs)

            with patch.object(paper_board, '_save', side_effect=refuse_baseline):
                self.assertEqual(paper_board.publish(db), 1)
            still_open = novig_week_report.read(db)
            self.assertFalse(still_open['variants']['win_25']['missed_games'])
            closed = novig_week_report.read(db, at=expiry)
            witness, = closed['variants']['win_25']['missed_games']
            self.assertEqual(witness['authority'], 'current')
            self.assertTrue(witness['revision'])

            self.assertEqual(paper_board.publish(db), 1)
            completed = novig_week_report.read(db, at=expiry)
            self.assertFalse(completed['variants']['win_25']['missed_games'])
            self.assertEqual(completed['variants']['win_25']['coverage_denominator'], 1)

    async def test_novig_report_counts_one_window_across_rebound_schedule_witnesses(self):
        from app.research import novig_week_report

        with self.connect() as db:
            week = legacy_campaign_fixture.activate_novig_week(db)
            at = experiment.utc()
            target = at - timedelta(seconds=5)
            game = fixture_game('rebound-schedule-witness', target)
            experiment.discover(db, [game], at=target)
            tracked = db.execute('''SELECT id AS game_id,schedule_id AS tracked_schedule_id,state AS tracked_state
                FROM public.ev_experiment_game WHERE source_event_id=%s''', (game['source_event_id'],)).fetchone()
            assessed = dict(state='observed', matched=1, with_reference=1, main=1, qualified=0)
            unavailable = dict(state='observed', matched=0, with_reference=0, main=0, qualified=0)
            selected = dict(assessed, qualified=1, selected=dict(revision='qualified-revision', authority='current'))

            def witness(offset, variant, assessment, reasons):
                checked = at + timedelta(seconds=offset)
                game_id, schedule_id = experiment.record_board_schedule(db, game, tracked, at=checked)
                paper_t10_trail.record_window_evidence(db, dict(campaign_id=variant['id'], game_id=game_id,
                    schedule_id=schedule_id, target_at=target), assessment, reasons, clocks=dict(assessed_at=checked))
                return schedule_id

            win25, win5, maker = week['variants']
            qualified_id = witness(1, win25, selected, {})
            zero = {'ev_below_minimum': dict(count=1, revision='screened-revision')}
            missing = {'no_accepted_offer': dict(count=1, revision=None)}
            for offset in (2, 4, 3):
                for variant in (win25, win5, maker):
                    witness(offset, variant, assessed, zero)
            maker_missing_id = witness(5, maker, unavailable, missing)
            cutoff = stamp(week['expires_at'])
            # Later material outside the window cannot displace the latest
            # valid assessment, even when its schedule key sorts later.
            witness(601, win5, unavailable, missing)
            report = novig_week_report.read(db, at=cutoff, export=True)
            trails = {row['campaign_id']: row for row in report['evidence']['trails']}
            self.assertEqual(len(trails), 3)
            self.assertEqual(len(report['evidence']['trails']), 3)
            self.assertEqual(trails[win25['id']]['retained_trail_rows'], 4)
            self.assertEqual(stamp(trails[win5['id']]['window_evidence']['checked_at']), at+timedelta(seconds=4))
            self.assertEqual(trails[maker['id']]['window_evidence']['latest_assessment_schedule_id'], maker_missing_id)
            self.assertEqual(report['comparable_occurrences'], 0)
            self.assertEqual(report['variants']['win_25']['coverage'], {'qualified': 1})
            self.assertEqual(report['variants']['win_5']['coverage'], {'screened_zero': 1})
            self.assertEqual(report['variants']['post_only']['coverage'], {'source_incomplete': 1})
            self.assertEqual(report['variants']['win_5']['assessment']['matched_offers_at_latest_assessment'], 1)
            self.assertEqual(report['variants']['win_5']['assessment_reasons'], {'ev_below_minimum': 1})
            self.assertEqual(report['variants']['post_only']['assessment_reasons'], {'no_accepted_offer': 1})
            miss, = report['variants']['win_25']['missed_games']
            self.assertEqual(miss['schedule_id'], qualified_id)
            self.assertEqual(miss['revision'], 'qualified-revision')
            witness(600, win25, dict(state='invalidated'), dict(offer_invalidated=dict(count=1, revision=None)))
            invalidated = novig_week_report.read(db, at=cutoff, export=True)
            self.assertEqual(invalidated['variants']['win_25']['coverage'], {'excluded': 1})
            self.assertFalse(invalidated['variants']['win_25']['missed_games'])
            frozen = next(row for row in invalidated['evidence']['trails'] if row['campaign_id']==win25['id'])
            self.assertEqual(frozen['window_evidence']['first_qualified']['schedule_id'], qualified_id)

            new_start = stamp(game['starts_at'])+timedelta(minutes=30)
            experiment.discover(db, [dict(game, starts_at=experiment.clock(new_start))], at=at+timedelta(seconds=10))
            rescheduled = novig_week_report.read(db, at=cutoff, export=True)
            self.assertEqual(rescheduled['variants']['win_5']['coverage']['excluded'], 1)
            old_window = next(row for row in rescheduled['evidence']['trails'] if row['campaign_id']==win5['id'])
            self.assertEqual(old_window['schedule_disposition'], 'rescheduled')
            schedule, = rescheduled['evidence']['schedule']
            self.assertEqual(stamp(schedule['kickoff_at']), new_start)

    async def test_novig_week_filters_other_venues_and_rechecks_a_withdrawal(self):
        at = experiment.utc()
        target = at - timedelta(minutes=2)
        source = 'novig-venue-scope'
        with self.connect() as db:
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            week = legacy_campaign_fixture.activate_novig_week(db)
            game = seed_dashboard_wave(self, db, at, target, variant=(source, 'Boston Celtics', 'Miami Heat'),
                                main_spread='best-at-ask', quotes=[('best-at-ask', '.30', '5000')], production=True)
            _, outsider = native_book(db, at, source_event_id=source)
            event = dict(outsider['_record']['event'], provider='kalshi', id='kalshi-fixture-event')
            record = native_record('kalshi', event, 'kalshi-fixture-market', 'yes', 'yes',
                                   'spread', 'home', '-1.5', settlement={}, main=True)
            outsider.update(venue='kalshi', event_id=event['id'], market_id='kalshi-fixture-market',
                            outcome_id='yes', opposite_outcome_id='no', native_side='yes', _record=record,
                            levels=[dict(price='.25', quantity='5000')], payout_usd='1', quantity_increment='1',
                            contract=dict(outsider['contract'], **expected(record)))
            self.assertEqual(native_trading.publish(db, {'outsider': outsider}, at=at)['published'], 1)
            occurrence = (source, stamp(game['starts_at']))
            unfiltered = native_trading_paper.paper_offers(db, game=occurrence, at=experiment.utc(),
                                                         minimum_ev=Fraction(3, 100), observed=True)
            self.assertCountEqual([row['book']['venue'] for row in unfiltered.candidates], ['kalshi', 'novig'])

        original = paper_board._lock_current_quote
        changed = False

        def withdraw_after_selection(connection, row, offer, **kwargs):
            nonlocal changed
            self.assertEqual(offer['book']['venue'], 'novig')
            if not changed:
                changed = True
                received = experiment.utc()
                with self.connect() as writer:
                    _, book = native_book(writer, received, source_event_id=source)
                    book.update(market_id='best-at-ask', sequence=11, levels=[], reason='native_market_withdrawn')
                    book['_record']['quote']['source']['native_market_id'] = 'best-at-ask'
                    self.assertEqual(native_trading.publish(writer, {'withdrawn': book}, at=received)['published'], 1)
            return original(connection, row, offer, **kwargs)

        with patch.object(paper_board, '_lock_current_quote', side_effect=withdraw_after_selection):
            await asyncio.to_thread(worker_tick, self.connect)
        with self.connect() as db:
            self.assertTrue(changed)
            self.assertEqual(committed_rows(db, week['id']), [])
            replacement = reprice_spread(db, source, experiment.utc(), sequence=12, main=True, production=True)
            self.assertEqual(paper_board.publish(db), 2)
            row, = committed_rows(db, week['id'])
            ticket, = row['payload']['tickets']
            self.assertEqual((ticket['venue'], ticket['frozen_quote_id']), ('novig', replacement))

    async def test_earlier_native_cutoff_crosses_eastern_source_game_date(self):
        # Keep the campaign on the source game's date even if the native
        # start and its T−10 target both fall on the previous Eastern day.
        target = datetime(2026, 12, 20, 23, 42, tzinfo=paper_campaigns.EASTERN).astimezone(timezone.utc)
        game = fixture_game('midnight', target + timedelta(minutes=15))
        key = game['source_event_id'], stamp(game['starts_at'])
        with self.connect() as db, db.transaction(force_rollback=True):
            wrong_day = fixture_campaign(db, target, name='native date')
            campaign = fixture_campaign(db, target, source_start=key[1])
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            experiment.discover(db, [game], at=target - timedelta(minutes=2))
            pregame_clock.record(db, {key: (target + timedelta(minutes=10), 'novig', 'confirmed')})
            paper_t10_trail.record_sportsbook(db, [key], received_at=target, at=target)
            rows = db.execute('SELECT campaign_id, target_at FROM public.paper_t10_trail '
                              'WHERE campaign_id=ANY(%s)', ([campaign, wrong_day],)).fetchall()
            self.assertEqual(rows, [dict(campaign_id=campaign, target_at=target)])

    async def test_earlier_confirmed_start_drives_capture_trail_and_paper_cutoff(self):
        target = experiment.utc() - timedelta(seconds=1)
        kickoff = target + timedelta(minutes=10)
        source_target = target + timedelta(minutes=15)
        early = target - timedelta(minutes=2)
        with self.connect() as db:
            source_start = source_target + timedelta(minutes=10)
            campaign = fixture_campaign(db, target, live_net=True, source_start=source_start)
            traced_campaign = fixture_campaign(db, target, name='native capture trace', source_start=source_start)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (early,))
            game = seed_dashboard_wave(self, db, early, source_target, discover=False)
            experiment.discover(db, [game], at=early)
            early_claim, = experiment.due(db, at=early)
            fixture_capture(db, early_claim, early)
            _, book = native_book(db, early)
            record = book['_record']
            record['event']['scheduled_start'] = kickoff.isoformat()
            market = 'earlier-native-start'
            book['market_id'] = record['quote']['source']['native_market_id'] = market
            book['contract'].update(expected(record))
            self.assertEqual(native_trading.publish(db, {market: book}, at=early)['published'], 1)
            clock = db.execute('SELECT * FROM public.pregame_clock WHERE source_event_id=%s AND source_starts_at=%s',
                               (game['source_event_id'], stamp(game['starts_at']))).fetchone()
            self.assertEqual((clock['starts_at'], clock['source_starts_at']), (kickoff, stamp(game['starts_at'])))
            link = db.execute('SELECT game_link FROM public.native_trading_offer WHERE native_market_id=%s',
                              (market,)).fetchone()['game_link']
            self.assertEqual(link['status'], 'unresolved')

            experiment.advance_pending_late_windows(db, at=target)
            pressure = experiment.late_schedule_pressure(db, at=target, through=target)
            self.assertEqual(pressure['windows'], {(target, target + timedelta(minutes=1)): 1})
            late_claim, = experiment.due(db, at=target, late_only=True)
            self.assertEqual(stamp(late_claim['target_at']), target)
            self.assertEqual(late_claim['event']['starts_at'], game['starts_at'])
            self.assertTrue(experiment.task_authorized(db, late_claim['token'], at=target))
            self.assertFalse(experiment.task_authorized(db, late_claim['token'], at=source_target))
            fixture_capture(db, late_claim, target)

            paper_t10_trail.record_sportsbook(db, [(game['source_event_id'], game['starts_at'])],
                                             received_at=target, at=target)
            trail = db.execute('SELECT * FROM public.paper_t10_trail WHERE campaign_id=%s AND target_at=%s',
                               (traced_campaign, target)).fetchone()
            self.assertEqual(trail['sportsbook_received_at'], target)
            self.assertEqual(paper_board._due(db, target - timedelta(microseconds=1)), [])
            row = next(row for row in paper_board._due(db, target) if row['campaign_id'] == campaign)
            self.assertEqual((row['target_at'], row['decision_deadline'], row['starts_at']),
                             (target, kickoff, stamp(game['starts_at'])))
            self.assertTrue(paper_board._within_read_window(row, kickoff - timedelta(microseconds=1)))
            self.assertFalse(paper_board._within_read_window(row, kickoff))
            later = kickoff + timedelta(minutes=5)
            pregame_clock.record(db, {(game['source_event_id'], stamp(game['starts_at'])): (later, 'novig', 'later')})
            row = next(row for row in paper_board._due(db, later) if row['campaign_id'] == campaign)
            self.assertEqual(row['decision_deadline'], kickoff)

    async def test_worker_closes_paper_at_earlier_start_and_keeps_that_frozen_decision(self):
        kickoff = experiment.utc() - timedelta(seconds=1)
        target = kickoff - timedelta(minutes=10)
        source_target = target + timedelta(minutes=14)
        with self.connect() as db:
            # Campaign date scope uses the source kickoff. The earlier
            # prospective clock can be on the preceding Eastern date.
            campaign = fixture_campaign(db, target - timedelta(minutes=2), live_net=True,
                                        source_start=source_target + timedelta(minutes=10))
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s',
                       (target - timedelta(minutes=2),))
            game = seed_dashboard_wave(self, db, kickoff, source_target, main_spread='first-main',
                                       quotes=[('first-main', '.30', '5000')])
            key = game['source_event_id'], stamp(game['starts_at'])
            pregame_clock.record(db, {key: (kickoff, 'novig', 'confirmed')})
            self.assertEqual(paper_board.publish(db), 1)
            row, = committed_rows(db, campaign)
            self.assertEqual((row['state'], row['reason']), ('pass', 'pregame_window_closed_without_trade'))
            self.assertEqual((row['target_at'], row['deadline_at'], row['board_read_at']), (target, kickoff, None))
            pregame_clock.record(db, {key: (kickoff - timedelta(minutes=1), 'kalshi', 'earlier-confirmed')})
            self.assertEqual(paper_board.publish(db), 0)
            final, = committed_rows(db, campaign)
            self.assertEqual((final['target_at'], final['decided_at']), (target, row['decided_at']))

    async def test_legacy_after_fee_worker_retains_observation_beyond_http_receipt_deadline(self):
        now = experiment.utc()
        receipt = now - timedelta(seconds=35)
        target = now - timedelta(minutes=4)
        kickoff = target + timedelta(minutes=10)
        with self.connect() as db:
            campaign = fixture_campaign(db, target, live_net=True)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            game = seed_dashboard_wave(self, db, receipt, target, main_spread='first-main',
                                       variant=('same-quote-after-timer', 'Los Angeles Lakers', 'Brooklyn Nets'),
                                       quotes=[('first-main', '.30', '5000')], production=True)
            for age in (3, 25, 35):
                with self.subTest(age=age):
                    at = receipt + timedelta(seconds=age)
                    board, = native_trading_dashboard.current_offers(db, at=at, observed=True)
                    quote = board['quote']
                    # 5,000 penny contracts at 30 cents provide only $15.
                    # The legacy study can size independently below $25.
                    self.assertEqual(quote['eligibility_reason'], 'insufficient_model_depth')
                    self.assertIsNone(quote['calculation']['net_ev_percent'])
                    self.assertEqual(quote['liquidity']['best_level_purchase_usd'], '15')
                    self.assertEqual(board['executable'], age < 20)
                    if not board['executable']:
                        self.assertEqual(board['quote_authority']['reason'], 'native_book_confirmation_expired')
                    upcoming = data_upcoming.read(self.connect, {'event': game['source_event_id']}, at=at)
                    data_quote, = upcoming['rows'][0]['markets']['spread']['main']
                    self.assertEqual(data_quote['revision'], board['snapshot_id'])
                    self.assertEqual(data_quote['basis']['net_ev_ratio'], quote['calculation']['net_ev_ratio'])
                    selection = {key: quote[key] for key in ('market_id', 'pull_id', 'revision')}
                    detail = native_trading_dashboard.detail(db, dict(selection, offer_id=quote['id'], amount='25'),
                                                             at=at, stake='25')
                    self.assertEqual(detail['preview_offer']['revision'], board['snapshot_id'])
            with patch('app.dashboard.bet_journal.Journal.placed_selections', return_value=[]):
                self.assertEqual(worker_tick(self.connect)['state'], 'running')
            durable = committed_rows(db, campaign)
            self.assertEqual(len(durable), 1, 'Worker must record the still-current accepted offer')
            row, = durable
            ticket, = row['payload']['tickets']
            self.assertEqual(row['source_event_id'], game['source_event_id'])
            self.assertEqual(ticket['frozen_quote_id'], board['snapshot_id'])
            self.assertEqual(stamp(ticket['evidence']['book_received_at']), receipt)
            self.assertEqual(row['quote_expires_at'], kickoff)

    async def test_live_paper_rejects_withdrawal_between_sizing_read_and_commit(self):
        at = experiment.utc()
        target = at - timedelta(minutes=2)
        source = 'withdrawn-at-decision'
        with self.connect() as db:
            campaign = fixture_campaign(db, target, live_net=True)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            seed_dashboard_wave(self, db, at, target, variant=(source, 'Boston Celtics', 'Miami Heat'),
                                main_spread='best-at-ask', quotes=[('best-at-ask', '.30', '5000')])
        original = paper_board._lock_current_quote

        def withdraw_after_selection(connection, row, offer, **kwargs):
            received = experiment.utc()
            market = 'best-at-ask'
            with self.connect() as writer:
                _, book = native_book(writer, received, source_event_id=source)
                book.update(market_id=market, sequence=11, levels=[], reason='native_market_withdrawn')
                book['_record']['quote']['source']['native_market_id'] = market
                self.assertEqual(native_trading.publish(writer, {market: book}, at=received)['published'], 1)
            self.assertFalse(original(connection, row, offer, **kwargs))
            return False

        with patch.object(paper_board, '_lock_current_quote', side_effect=withdraw_after_selection) as raced:
            await asyncio.to_thread(worker_tick, self.connect)
            raced.assert_called_once()
        with self.connect() as db:
            self.assertEqual(committed_rows(db, campaign), [])
            event = db.execute('SELECT window_evidence FROM public.paper_t10_trail WHERE campaign_id=%s',
                               (campaign,)).fetchone()['window_evidence']
            self.assertEqual(event['reasons']['offer_invalidated']['count'], 1)
            replacement = reprice_spread(db, source, experiment.utc(), sequence=12, main=True)
        self.assertIn('last_committed_at', await asyncio.to_thread(worker_tick, self.connect))
        self.assertNotIn('last_committed_at', await asyncio.to_thread(worker_tick, self.connect))
        with self.connect() as db:
            row, = committed_rows(db, campaign)
            self.assertEqual(row['payload']['tickets'][0]['frozen_quote_id'], replacement)

    async def test_completed_window_retains_unverified_main_line_and_exact_revision(self):
        at = experiment.utc()
        target = at - timedelta(minutes=2)
        kickoff = target + timedelta(minutes=10)
        with self.connect() as db:
            campaign = fixture_campaign(db, target, live_net=True)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            game = seed_dashboard_wave(self, db, at, target,
                                       variant=('main-unverified', 'New York Knicks', 'Brooklyn Nets'),
                                       quotes=[('unverified', '.30', '5000')])
            row = db.execute('''UPDATE public.ev_experiment_task t SET state='missed',
                last_reason='sgo_account_usage_unreconciled' FROM public.ev_experiment_game g
                WHERE t.game_id=g.id AND t.checkpoint='late' AND g.source_event_id=%s
                RETURNING t.game_id,t.schedule_id''', (game['source_event_id'],)).fetchone()
            experiment._write(db, 'attempt', dict(
                reason='sgo_account_usage_unreconciled', schedule_id=row['schedule_id'], dispatched=False,
                details=dict(timings=dict(usage_requested_at=target.isoformat()),
                             account_admission=dict(reason_code='sgo_account_usage_unreconciled',
                                                    fact='provider_used_below_ledger_floor'),
                             padding='a' * 300)), game_id=row['game_id'], checkpoint='late')
            self.assertEqual(paper_board.publish(db), 0)
            prior = db.execute('SELECT xmin,window_evidence FROM public.paper_t10_trail WHERE campaign_id=%s',
                               (campaign,)).fetchone()
            self.assertEqual(paper_board.publish(db), 0)
            self.assertEqual(db.execute('SELECT xmin,window_evidence FROM public.paper_t10_trail WHERE campaign_id=%s',
                                        (campaign,)).fetchone(), prior)
            db.execute('CREATE SCHEMA fixture_clock')
            db.execute(sql.SQL('''CREATE FUNCTION fixture_clock.clock_timestamp() RETURNS timestamptz
                LANGUAGE sql VOLATILE RETURN {}''').format(sql.Literal(kickoff)))
            db.execute('SET search_path=fixture_clock,pg_catalog,public,retained')
            try:
                self.assertEqual(paper_board.publish(db), 1)
                self.assertEqual(paper_board.publish(db), 0)
            finally:
                db.execute('DROP SCHEMA fixture_clock CASCADE')
            row, = committed_rows(db, campaign)
            self.assertEqual(row['state'], 'pass')
            evidence = row['payload']['window_evidence']
            fact = evidence['reasons']['unverified_main_line']
            self.assertEqual(fact['count'], 1)
            self.assertEqual(fact['revision'], evidence['assessment']['example']['revision'])
            self.assertLess(stamp(evidence['checked_at']), kickoff)
            with db.transaction():
                db.execute('SET TRANSACTION READ ONLY')
                trail, = paper_t10_api.read(db, {'campaign_id': campaign})['rows']
            self.assertEqual(trail['assessment_state'], 'assessed_in_window_no_qualifying_offer')
            first, latest = trail['first_assessment'], trail['latest_assessment']
            self.assertEqual(first['checked_at'], latest['checked_at'])
            self.assertIsNone(trail['decision_read_at'])
            self.assertEqual(trail['decision_committed_at'], kickoff)
            clocks = [stamp(latest['clocks'][name]) for name in (
                'woke_at', 'due_selected_at', 'snapshot_at', 'input_read_started_at', 'input_read_finished_at')]
            self.assertEqual(sorted(clocks), clocks)
            self.assertLessEqual(clocks[-1], stamp(latest['checked_at']))
            self.assertEqual(trail['protected_capture']['reason'], 'sgo_account_usage_unreconciled')
            self.assertFalse(trail['protected_capture']['dispatched'])
            self.assertEqual(trail['protected_capture']['usage_requested_at'], target.isoformat())
            self.assertEqual(trail['protected_capture']['account_admission']['fact'],
                             'provider_used_below_ledger_floor')
        scope = receipt_audit.ReceiptScope(at-timedelta(minutes=10), at+timedelta(minutes=10),
                                           revision=fact['revision'])
        report = receipt_audit.report(scope, connector=self.connect)
        outcome, = report['sections']['paper']['rows']
        self.assertEqual((outcome['campaign_id'], outcome['schedule_id'], outcome['assessment_state']),
                         (campaign, row['schedule_id'], 'assessed_in_window_no_qualifying_offer'))
        self.assertEqual(report['provider_requests'], 0)

    async def test_closed_windows_distinguish_unrecorded_and_failed_reads(self):
        at = experiment.utc()
        target = at - timedelta(minutes=2)
        kickoff = target + timedelta(minutes=10)
        with self.connect() as db:
            campaign = fixture_campaign(db, target, live_net=True)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            failed = seed_dashboard_wave(self, db, at, target, quotes=[],
                                         variant=('failed-read', 'New York Knicks', 'Brooklyn Nets'))
            with patch.object(paper_board, '_read_occurrence', return_value=(None, None, 'dashboard_evidence_read_timeout')):
                self.assertEqual(paper_board.publish(db), 0)
            absent = seed_dashboard_wave(self, db, at, target, quotes=[],
                                         variant=('absent-read', 'Boston Celtics', 'Miami Heat'))
            db.execute('CREATE SCHEMA fixture_clock')
            db.execute(sql.SQL('''CREATE FUNCTION fixture_clock.clock_timestamp() RETURNS timestamptz
                LANGUAGE sql VOLATILE RETURN {}''').format(sql.Literal(kickoff)))
            db.execute('SET search_path=fixture_clock,pg_catalog,public,retained')
            try:
                self.assertEqual(paper_board.publish(db), 2)
            finally:
                db.execute('DROP SCHEMA fixture_clock CASCADE')
            trails = {row['source_event_id']: row for row in paper_t10_api.read(db, {'campaign_id': campaign})['rows']}
            self.assertEqual(trails[absent['source_event_id']]['assessment_state'],
                             'window_closed_with_no_recorded_assessment')
            capture = trails[absent['source_event_id']]['protected_capture']
            self.assertEqual((capture['state'], capture['disposition'], capture['reason']),
                             ('pending', 'deadline_elapsed', None))
            reported = trails[failed['source_event_id']]
            self.assertEqual(reported['assessment_state'], 'committed_input_read_failed')
            self.assertIsNone(reported['first_assessment'])
            self.assertIn('dashboard_evidence_read_timeout', reported['latest_read_failure']['reasons'])
            self.assertTrue(all(row['decision_read_at'] is None for row in trails.values()))

    async def test_rescheduled_occurrence_keeps_its_prior_assessment_separate(self):
        at = experiment.utc()
        target = at - timedelta(minutes=3)
        moved_target = target + timedelta(minutes=1)
        variant = ('moved-after-assessment', 'New York Knicks', 'Brooklyn Nets')
        with self.connect() as db:
            # The one-minute reschedule can move the game into tomorrow.
            campaign = fixture_campaign(db, target, live_net=True, through_target=moved_target)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            seed_dashboard_wave(self, db, at, target, variant=variant,
                                quotes=[('unverified', '.30', '5000')])
            self.assertEqual(paper_board.publish(db), 0)
            original, = paper_t10_api.read(db, {'campaign_id': campaign})['rows']
            seed_dashboard_wave(self, db, experiment.utc(), moved_target, variant=variant,
                                quotes=[('unverified-moved', '.30', '5000')])
        self.assertNotIn('last_committed_at', await asyncio.to_thread(worker_tick, self.connect))
        with self.connect() as db:
            first, old = paper_t10_api.read(db, {'campaign_id': campaign})['rows']
            self.assertEqual((first['target_at'], old['target_at']), (moved_target, target))
            self.assertNotEqual(first['schedule_id'], old['schedule_id'])
            self.assertEqual(old['first_assessment'], original['first_assessment'])
            self.assertEqual(old['latest_assessment'], original['latest_assessment'])
            self.assertEqual(old['assessment_state'], 'schedule_superseded')
            self.assertEqual(first['assessment_state'], 'assessed_in_window_no_qualifying_offer')
            self.assertEqual(first['protected_capture']['target_at'], moved_target)

    async def test_material_assessments_and_failure_witnesses_fit_existing_storage_bound(self):
        at = experiment.utc()
        target = at - timedelta(minutes=4)
        with self.connect() as db:
            campaign = fixture_campaign(db, target, live_net=True)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            game = seed_dashboard_wave(self, db, at, target, quotes=[])
            row = db.execute('''SELECT id AS game_id,schedule_id FROM public.ev_experiment_game
                WHERE source_event_id=%s''', (game['source_event_id'],)).fetchone()
            row.update(campaign_id=campaign, target_at=target)
            reasons = {code: dict(count=1234, revision=hashed(code)) for code in (
                'offer_invalidated', 'insufficient_size', 'no_accepted_offer', 'reference_unavailable',
                'unverified_main_line', 'odds_outside_range', 'ev_below_minimum', 'fees_or_terms_unverified',
                'dashboard_sizing_failed', 'publication_busy', 'dashboard_evidence_read_timeout',
                'journal_read_failed', 'game_occupied')}
            clocks = dict.fromkeys(('woke_at', 'due_selected_at', 'snapshot_at', 'input_read_started_at',
                                    'input_read_finished_at', 'assessed_at'), at)
            example = dict(revision=hashed('example'))
            selected = dict(offer_id=hashed('offer'), revision=hashed('selected'), book_revision=hashed('book'),
                            book_received_at=at.isoformat(), reference_book='pinnacle',
                            reference_as_of=at.isoformat(), authority='dashboard_evidence_read_timeout')
            assessment = dict(state='observed', matched=20000, with_reference=15000, main=10000,
                              qualified=500, example=example, selected=selected)
            paper_t10_trail.record_window_evidence(db, row, assessment, reasons, clocks=clocks)
            paper_t10_trail.record_window_evidence(db, row, dict(assessment, qualified=499), reasons, clocks=clocks)
            paper_t10_trail.record_window_evidence(db, row, dict(state='read_failed'),
                {'dashboard_evidence_read_timeout': dict(count=1, revision=None)}, clocks=clocks)
            paper_t10_trail.record_window_evidence(db, row, dict(state='invalidated'),
                {'offer_invalidated': dict(count=1, revision=None)}, clocks=clocks)
            size = db.execute('''SELECT octet_length(window_evidence::text) n FROM public.paper_t10_trail
                WHERE campaign_id=%s''', (campaign,)).fetchone()['n']
            self.assertLessEqual(size, 4096)
        scope = receipt_audit.ReceiptScope(at-timedelta(minutes=10), at+timedelta(minutes=10),
                                           game=row['game_id'], revision=example['revision'])
        report = receipt_audit.report(scope, connector=self.connect)
        self.assertEqual(report['sections']['reverse']['reason'], 'offer_revision_unavailable')
        self.assertEqual(report['sections']['paper']['rows'][0]['game_id'], row['game_id'])

    async def test_source_schedule_without_an_accepted_offer_is_audited(self):
        at = experiment.utc()
        target = at - timedelta(minutes=2)
        with self.connect() as db:
            campaign = fixture_campaign(db, target, live_net=True)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            game = seed_dashboard_wave(self, db, at, target, discover=False, quotes=[],
                                       variant=('schedule-without-offers', 'Milwaukee Bucks', 'Orlando Magic'))
            self.assertEqual(paper_board.publish(db), 0)
            summary = db.execute('''SELECT t.window_evidence FROM public.paper_t10_trail t
                JOIN public.ev_experiment_game g ON t.game_id=g.id
                WHERE t.campaign_id=%s AND g.source_event_id=%s''',
                (campaign, game['source_event_id'])).fetchone()['window_evidence']
            self.assertEqual(summary['assessment']['matched'], 0)
            self.assertEqual(summary['reasons']['no_accepted_offer']['count'], 1)

    async def test_after_fee_window_waits_for_main_trade_and_blocks_preexisting_bets(self):
        now = experiment.utc()
        target = now - timedelta(minutes=4)
        with self.connect() as db:
            campaign = fixture_campaign(db, target, live_net=True)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            game = seed_dashboard_wave(self, db, now, target)
            db.execute('''UPDATE public.ev_experiment_task SET state='missed',
                last_reason='sgo_account_usage_unreconciled' WHERE checkpoint='late' ''')
            with patch('app.dashboard.bet_journal.Journal.placed_selections', return_value=[]):
                self.assertEqual(paper_board.publish(db), 0)
                self.assertEqual(committed_rows(db, campaign), [])
                seed_dashboard_wave(self, db, experiment.utc(), target, with_total=True,
                                    quotes=[('new-main', '.30', '4000')],
                                    main_spread='new-main', discover=False)
                self.assertEqual(paper_board.publish(db), 1)
                self.assertEqual(paper_board.publish(db), 0)
            row, = committed_rows(db, campaign)
            self.assertEqual(row['state'], 'trade')
            self.assertGreater(row['board_read_at'], target + timedelta(seconds=10))
            self.assertLess(row['decided_at'], row['deadline_at'])
            ticket, = row['payload']['tickets']
            self.assertTrue(row['payload']['fees_included'])
            self.assertGreater(Fraction(ticket['ev']), Fraction('0.03'))
            self.assertGreaterEqual(Fraction(ticket['win_profit_usd']), 25)
            self.assertEqual(paper_ledger.read_paper_trades(db)['campaign']['id'], campaign)
            trail, = paper_t10_api.read(db, {'campaign_id': campaign})['rows']
            self.assertEqual(trail['assessment_state'], 'qualified_and_committed')
            self.assertEqual(trail['first_assessment']['assessment']['qualified'], 0)
            self.assertEqual(trail['latest_assessment']['assessment']['selected']['revision'], ticket['frozen_quote_id'])
            self.assertEqual(trail['protected_capture']['reason'], 'sgo_account_usage_unreconciled')

            overlapping = fixture_campaign(db, target, name='Overlapping net campaign', live_net=True)
            self.assertEqual(paper_board.publish(db), 1)
            blocked, = committed_rows(db, overlapping)
            self.assertEqual((blocked['state'], blocked['reason']), ('pass', 'game_already_has_recorded_bet'))
            self.assertEqual(blocked['source_event_id'], game['source_event_id'])

    async def test_after_fee_window_checks_placed_journal_bets_by_linked_event(self):
        now = experiment.utc()
        target = now - timedelta(minutes=4)
        with self.connect() as db:
            campaign = fixture_campaign(db, target, live_net=True)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            game = seed_dashboard_wave(self, db, now, target, main_spread='second-at-ask')
            # A different selection and slightly different kickoff on the same
            # linked native occurrence still blocks the entire game.
            placed = dict(league='NBA', family='total', venue='novig',
                          source=dict(provider='novig', native_event_id='native-fixture-event'))
            # A placement committed while the offer was being checked must
            # still block the game when the journal reservation is acquired.
            with patch('app.dashboard.bet_journal.Journal.placed_selections', side_effect=[[], [placed]]):
                self.assertEqual(paper_board.publish(db), 1)
            row, = committed_rows(db, campaign)
            self.assertEqual((row['state'], row['reason']), ('pass', 'game_already_has_recorded_bet'))
            self.assertEqual(row['payload']['tickets'], [])

    async def test_brief_authority_contention_retries_the_exact_offer_before_journal_reservation(self):
        now = experiment.utc()
        target = now-timedelta(minutes=4)
        with self.connect() as db, self.connect() as writer:
            campaign = fixture_campaign(db, target, live_net=True)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            game = seed_dashboard_wave(self, db, now, target, main_spread='second-at-ask')
            exact = paper_board._lock_current_quote
            calls, blocked = [], []
            from app.storage.native_trading_sgo_publication import REFERENCE_EVENT_LOCK

            lock = REFERENCE_EVENT_LOCK,game['source_event_id']
            writer.execute('SELECT pg_advisory_lock(%s,hashtext(%s))', lock)

            def recheck(connection, row, offer, **kwargs):
                calls.append(offer['snapshot_id'])
                try:
                    return exact(connection, row, offer, **kwargs)
                except paper_board.QuoteAuthorityBusy as error:
                    blocked.append(str(error))
                    writer.execute('SELECT pg_advisory_unlock(%s,hashtext(%s))', lock)
                    raise

            with patch.object(paper_board, '_lock_current_quote', side_effect=recheck):
                self.assertEqual(paper_board.publish(db), 1)
            row, = committed_rows(db, campaign)
            self.assertEqual(blocked, ['exact_reference_writer'])
            self.assertLess(row['first_commit_observed_at'], row['deadline_at'])
            self.assertEqual(calls, [row['payload']['tickets'][0]['frozen_quote_id']] * 2)

    async def test_paper_sizing_error_is_an_auditable_failure_instead_of_a_pass(self):
        now = experiment.utc()
        target = now - timedelta(seconds=1)
        with self.connect() as db:
            campaign = fixture_campaign(db, target)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            seed_dashboard_wave(self, db, now, target)
            with patch.object(paper_board, '_ticket', side_effect=ValueError('fixture sizing failed')):
                self.assertEqual(paper_board.publish(db), 1)
            row, = committed_rows(db, campaign)
            self.assertEqual((row['state'], row['reason']), ('evidence_failure', 'dashboard_sizing_failed'))
            self.assertGreater(row['payload']['board']['sizing_errors'], 0)
            self.assertTrue(row['payload']['board']['observed']['received_at'])
            audit = paper_board.dispatch_progress(db, experiment.utc())
            self.assertEqual((audit['evidence_failures'], audit['sizing_failed'], audit['passed']), (1, 1, 0))
            self.assertEqual(paper_board.publish(db), 0)

    async def test_malformed_reference_preserves_other_paper_tickets_in_the_batch(self):
        now = experiment.utc()
        target = now - timedelta(seconds=1)
        with self.connect() as db:
            campaign = fixture_campaign(db, target)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            game = seed_dashboard_wave(self, db, now, target, with_total=True)
            corrupt_spread_reference(db, game['source_event_id'])
            self.assertEqual(paper_board.publish(db), 1)
            row, = committed_rows(db, campaign)
            self.assertEqual(row['state'], 'trade')
            self.assertEqual([ticket['family'] for ticket in row['payload']['tickets']], ['total'])
            self.assertGreater(row['payload']['board']['sizing_errors'], 0)

    async def test_missing_probability_in_retained_reference_cannot_record_a_pass(self):
        now = experiment.utc()
        target = now - timedelta(seconds=1)
        with self.connect() as db:
            campaign = fixture_campaign(db, target)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            seed_dashboard_wave(self, db, now, target)
            db.execute('''UPDATE public.native_trading_snapshot s
                SET payload=s.payload #- '{reference,probability}'
                FROM public.native_trading_offer o WHERE o.snapshot_id=s.id''')
            self.assertEqual(paper_board.publish(db), 1)
            row, = committed_rows(db, campaign)
            self.assertEqual((row['state'], row['reason']), ('evidence_failure', 'dashboard_sizing_failed'))
            self.assertEqual(row['payload']['board']['sizing_errors'], 5)

    async def test_screened_reader_matches_full_reader_and_committed_ledger(self):
        now = experiment.utc()
        target = now - timedelta(seconds=1)
        observed = now - timedelta(milliseconds=100)
        start = target + timedelta(minutes=10)
        with self.connect() as db:
            campaigns = (fixture_campaign(db, target), fixture_campaign(db, target, name='Overlapping reader parity'))
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            traded = seed_dashboard_wave(self, db, observed, target, with_total=True,
                                         main_spread='second-at-ask')['source_event_id']
            seed_dashboard_wave(self, db, observed, target, variant=('no-size', 'Dallas Mavericks', 'Houston Rockets'),
                                quotes=[('small-fractional-depth', '.25', '3333')])
            seed_dashboard_wave(self, db, observed, target, variant=('no-ref', 'Boston Celtics', 'Miami Heat'),
                                missing_reference=True)
            seed_dashboard_wave(self, db, observed - timedelta(seconds=25), target,
                                variant=('expired', 'Denver Nuggets', 'Chicago Bulls'))
            seed_dashboard_wave(self, db, observed, target,
                                variant=('malformed', 'New York Knicks', 'Brooklyn Nets'))
            corrupt_spread_reference(db, 'malformed')
            experiment.discover(db, [fixture_game('empty', target)], at=observed)
            sources = (traded, 'no-ref', 'expired', 'no-size', 'malformed', 'empty')
            floors = {(source, start): Fraction('.04') for source in sources}

            with db.transaction():
                db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
                fixture_ids = [row['id'] for row in db.execute('SELECT id FROM native_trading_offer')]
                old = native_trading_dashboard.current_offers(
                    db, games=floors, at=now, paper=True, ids=fixture_ids, exact=True)
                due = {(row['campaign_id'], row['source_event_id']): row for row in paper_board._due(db, now)}
                market_names = {row['snapshot_id']: row['native_market_id'] for row in db.execute('''
                    SELECT snapshot_id,native_market_id FROM public.native_trading_offer
                    WHERE game_link->>'sgo_event_id'=%s''', (traded,))}
                expected = {}
                for key, floor in floors.items():
                    source, _ = key
                    offers = [offer for offer in old if offer['event_id'] == source and offer['starts_at'] == start]
                    usable = [offer for offer in offers if legacy_executable(offer) and offer['reference']]
                    shortlist, malformed = old_shortlist(offers, floor)
                    new = native_trading_paper.paper_offers(db, game=key, at=now, minimum_ev=floor)
                    self.assertEqual((new.offers, new.usable, new.malformed), (len(offers), len(usable), malformed))
                    example = next(iter(usable or offers), None)
                    self.assertEqual(new.example, dict(offer_id=example['quote']['id'], revision=example['snapshot_id'])
                                     if example else None)
                    self.assertEqual([offer['snapshot_id'] for offer in new.candidates],
                                     [offer['snapshot_id'] for offer in shortlist])
                    self.assertEqual(paper_board._latest_observation(new.witnesses, now),
                                     paper_board._latest_observation(usable or offers, now))
                    for campaign in campaigns:
                        row = due[campaign, source]
                        old_tickets = [paper_board._ticket(row, offer, now) for offer in shortlist]
                        self.assertEqual([paper_board._ticket(row, offer, now) for offer in new.candidates], old_tickets)
                        if source == traded and campaign == min(campaigns):
                            direct = {market_names[ticket['frozen_quote_id']]: ticket for ticket in old_tickets if ticket}
                            alternate, main, total = (direct[name] for name in ('best-at-ask', 'second-at-ask', 'total'))
                            self.assertGreater(Fraction(alternate['ev']), Fraction(main['ev']))
                            self.assertCountEqual(paper.best_tickets([alternate, main, total],
                                                  row['config']['portfolio_rule']), [main, total])
                        winners = paper.best_tickets([ticket for ticket in old_tickets if ticket], row['config']['portfolio_rule'])
                        expected[campaign, source] = [dict((name, value) for name, value in ticket.items()
                                                           if name != 'portfolio_selection') for ticket in winners]

            self.assertEqual(paper_board.publish(db, connector=self.connect), 12)
            for campaign in campaigns:
                rows = {row['source_event_id']: row for row in committed_rows(db, campaign)}
                self.assertEqual({key: (rows[key]['state'], rows[key]['reason']) for key in sources[1:]}, {
                    'no-ref': ('evidence_failure', 'dashboard_offers_unavailable'),
                    'expired': ('evidence_failure', 'dashboard_offers_unavailable'),
                    'no-size': ('pass', 'no_nonconflicting_dashboard_trade'),
                    'malformed': ('evidence_failure', 'dashboard_sizing_failed'),
                    'empty': ('evidence_failure', 'dashboard_offers_unavailable'),
                })
                self.assertEqual(rows['no-size']['payload']['board']['usable'], 1)
                self.assertEqual(rows['no-ref']['payload']['board']['usable'], 0)
                self.assertTrue(rows['no-ref']['payload']['board']['observed']['revision'])
                self.assertEqual(rows['expired']['payload']['board']['observed']['reason'], 'native_book_confirmation_expired')
                self.assertEqual(rows['malformed']['payload']['board']['sizing_errors'], 5)
                self.assertEqual(rows['empty']['payload']['board'], dict(offers=0, usable=0))
                trade = rows[traded]
                if campaign == min(campaigns):
                    self.assertEqual((trade['state'], trade['payload']['tickets']), ('trade', expected[campaign, traded]))
                    self.assertCountEqual([ticket['family'] for ticket in trade['payload']['tickets']], ['spread', 'total'])
                else:
                    self.assertEqual((trade['state'], trade['reason'], trade['payload']['tickets']),
                                     ('pass', 'no_nonconflicting_dashboard_trade', []))

    async def test_timeout_isolated_while_competing_worker_and_restart_preserve_slots_and_trail(self):
        target = experiment.utc() + timedelta(seconds=2)
        received = target - timedelta(seconds=1)
        with self.connect() as db:
            campaigns = (fixture_campaign(db, target), fixture_campaign(db, target, name='Competing campaign'))
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            seed_dashboard_wave(self, db, received, target, variant=('a-slow', 'Boston Celtics', 'Miami Heat'))
            seed_dashboard_wave(self, db, received, target, variant=('z-healthy', 'Denver Nuggets', 'Chicago Bulls'))
            slow_revisions = {row['snapshot_id'] for row in db.execute('''SELECT snapshot_id
                FROM public.native_trading_offer WHERE game_link->>'sgo_event_id'='a-slow' ''')}

        entered, release = Event(), Event()
        hydrate = native_trading_paper._paper_inputs

        def timeout_one(connection, candidate_ids, witness_id, **kwargs):
            if slow_revisions.intersection(candidate_ids) or witness_id in slow_revisions:
                entered.set()
                if not release.wait(8):
                    raise AssertionError('healthy decisions were not committed during the slow read')
                connection.execute("SET LOCAL statement_timeout='75ms'")
                connection.execute('SELECT pg_sleep(0.5)')
                raise AssertionError('PostgreSQL did not cancel the slow statement')
            return hydrate(connection, candidate_ids, witness_id, **kwargs)

        def durable_rows():
            with self.connect() as observer:
                return [row for campaign in campaigns for row in committed_rows(observer, campaign)]

        await asyncio.sleep(max(0, (target - experiment.utc()).total_seconds()))
        with patch.object(native_trading_paper, '_paper_inputs', side_effect=timeout_one):
            first = asyncio.create_task(asyncio.to_thread(worker_tick, self.connect))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                visible = []
                while experiment.utc() < target + timedelta(seconds=7):
                    visible = durable_rows()
                    if len(visible) == 2:
                        break
                    await asyncio.sleep(0.025)
                self.assertCountEqual([(row['source_event_id'], row['state']) for row in visible],
                                      [('z-healthy', 'pass'), ('z-healthy', 'trade')])
                self.assertTrue(all(row['first_commit_observed_at'] <= target + paper_board.READ_WINDOW
                                    for row in visible))
                competing = await asyncio.wait_for(asyncio.to_thread(worker_tick, self.connect), 3)
                self.assertNotIn('last_committed_at', competing)
            finally:
                release.set()
                completed = await asyncio.wait_for(first, 10)
        self.assertEqual(completed['state'], 'running')
        rows = durable_rows()
        self.assertCountEqual([(row['source_event_id'], row['state'], row['reason']) for row in rows], [
            ('z-healthy', 'trade', 'qualified_dashboard_trade'),
            ('z-healthy', 'pass', 'no_nonconflicting_dashboard_trade'),
            ('a-slow', 'evidence_failure', 'dashboard_evidence_read_timeout'),
            ('a-slow', 'evidence_failure', 'dashboard_evidence_read_timeout'),
        ])
        self.assertTrue(all(row['board_read_at'] for row in rows))
        trade, = [row for row in rows if row['state']=='trade']
        ticket, = trade['payload']['tickets']
        with self.connect() as db:
            trail = db.execute('''SELECT campaign_id,game_id,decision_read_at,decision_committed_at,offer_revision,
                    skip_reason,missing_stage FROM public.paper_t10_trail ORDER BY campaign_id,game_id''').fetchall()
            self.assertEqual(len(trail), len(rows))
            for row in rows:
                linked, = [entry for entry in trail if (entry['campaign_id'], entry['game_id']) ==
                           (row['campaign_id'], row['game_id'])]
                self.assertEqual((linked['decision_read_at'], linked['decision_committed_at'], linked['skip_reason']),
                                 (row['board_read_at'], row['decided_at'], row['reason']))
                if row['state'] == 'evidence_failure':
                    self.assertEqual(linked['missing_stage'], 'decision_read')
            self.assertNotEqual(reprice_spread(db, 'z-healthy', experiment.utc()), ticket['frozen_quote_id'])

        with patch.object(paper_board, 'paper_offers', side_effect=AssertionError('restart re-read a decision')):
            restarted = await asyncio.to_thread(worker_tick, self.connect)
        self.assertNotIn('last_committed_at', restarted)
        fields = ('campaign_id', 'game_id', 'board_read_at', 'decided_at', 'state', 'reason', 'payload')
        self.assertEqual([[row[key] for key in fields] for row in durable_rows()],
                         [[row[key] for key in fields] for row in rows])
        with self.connect() as db:
            after = db.execute('''SELECT campaign_id,game_id,decision_read_at,decision_committed_at,offer_revision,
                skip_reason,missing_stage FROM public.paper_t10_trail ORDER BY campaign_id,game_id''').fetchall()
        self.assertEqual(after, trail)

    async def test_concurrent_offer_commit_retries_with_a_fresh_snapshot(self):
        now = experiment.utc()
        target = now - timedelta(seconds=1)
        source = 'revision-race'
        with self.connect() as db:
            campaign = fixture_campaign(db, target)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            seed_dashboard_wave(self, db, now, target, variant=(source, 'Boston Celtics', 'Miami Heat'),
                                quotes=[('best-at-ask', '.25', '5000')])

        read = paper_board.paper_offers
        reads, published = [], []

        def publish_after_first_read(connection, **kwargs):
            sample = read(connection, **kwargs)
            candidate, = sample.candidates
            reads.append((kwargs['at'], candidate['snapshot_id']))
            if len(reads) == 1:
                with self.connect() as writer:
                    published.append(reprice_spread(writer, source, experiment.utc()))
            return sample

        with patch.object(paper_board, 'paper_offers', side_effect=publish_after_first_read):
            self.assertIn('last_committed_at', await asyncio.to_thread(worker_tick, self.connect))
        self.assertEqual(len(reads), 2)
        (first_at, old_revision), (retry_at, new_revision) = reads
        self.assertGreater(retry_at, first_at)
        self.assertNotEqual(new_revision, old_revision)
        self.assertEqual(published, [new_revision])

        with self.connect() as db:
            row, = committed_rows(db, campaign)
            ticket, = row['payload']['tickets']
            trail, = db.execute('''SELECT offer_revision,decision_read_at,decision_committed_at
                FROM public.paper_t10_trail WHERE campaign_id=%s''', (campaign,)).fetchall()
        self.assertEqual(row['board_read_at'], retry_at)
        self.assertEqual(ticket['frozen_quote_id'], new_revision)
        self.assertEqual(trail, dict(offer_revision=new_revision, decision_read_at=retry_at,
                                     decision_committed_at=row['decided_at']))


    async def test_expired_venue_confirmation_preserves_the_observed_quote_at_t_minus_ten(self):
        now = experiment.utc()
        target = now - timedelta(seconds=1)
        received = now - timedelta(seconds=25)
        with self.connect() as db:
            campaign = fixture_campaign(db, target)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            seed_dashboard_wave(self, db, received, target)

            self.assertEqual(paper_board.publish(db), 1)
            row, = committed_rows(db, campaign)
            self.assertEqual((row['state'], row['reason']), ('evidence_failure', 'dashboard_offers_unavailable'))
            self.assertEqual(row['payload']['tickets'], [])
            board = row['payload']['board']
            self.assertEqual((board['offers'], board['usable']), (5, 0))
            quote = board['observed']
            self.assertEqual((quote['venue'], quote['reason']), ('novig', 'native_book_confirmation_expired'))
            self.assertEqual(stamp(quote['received_at']), received)
            self.assertLess(stamp(quote['confirmation_until']), row['board_read_at'])
            self.assertTrue(quote['posted_odds'])
            trail = db.execute('SELECT * FROM public.paper_t10_trail WHERE campaign_id=%s', (campaign,)).fetchone()
            self.assertEqual(trail['posted_odds'], quote['posted_odds'])
            self.assertEqual(trail['valid_until'], stamp(quote['valid_until']))
            self.assertEqual(trail['missing_stage'], 'venue_confirmation')
            self.assertEqual(paper_ledger.read_paper_trades(db, campaign)['summary']['trades'], 0)
            self.assertEqual(paper_board.publish(db), 0)

    async def test_vanderbilt_window_keeps_plus_270_from_the_expired_head(self):
        # Reproduce the published price and :43:05 → :50:00.574 expiry gap
        # on the disposable database's clock.
        target = experiment.utc() - timedelta(seconds=1)
        received = target - timedelta(minutes=6, seconds=59, milliseconds=666)
        expires = target - timedelta(minutes=6, seconds=55)
        page_fixture = page()
        event, = page_fixture['data']
        event['status']['startsAt'] = experiment.clock(target + timedelta(minutes=10))
        for odd in event['odds'].values():
            for book in odd['byBookmaker'].values():
                book['lastUpdatedAt'] = experiment.clock(received)
        game = dict(fixture_game(event['eventID'], target), league='NBA')
        with self.connect() as db:
            campaign = fixture_campaign(db, target)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            experiment.discover(db, [game], at=received - timedelta(minutes=1))
            with patch('tests.pregame_fixture.AT', experiment.clock(received - timedelta(seconds=2))):
                PregameFixture.ingest(self, db, page_fixture)
            _, book = native_book(db, received)
            requested = received - timedelta(milliseconds=100)
            book.update(levels=[dict(price='10/37', quantity='10000')], valid_until=expires.isoformat(),
                        receipts=[dict(requested_at=requested.isoformat(), received_at=received.isoformat(),
                                       status=200)])
            result = native_trading.publish(db, {'vanderbilt': book}, at=received + timedelta(milliseconds=675))
            self.assertEqual(result['published'], 1)

            # The decision writer must preserve the committed head even if
            # the normal paper projection returns no observed rows.
            with patch.object(paper_board, 'paper_offers', return_value=native_trading_paper.PaperOffers()):
                self.assertEqual(paper_board.publish(db), 1)
            row, = committed_rows(db, campaign)
            self.assertEqual(row['reason'], 'dashboard_offers_unavailable')
            board = row['payload']['board']
            self.assertEqual((board['offers'], board['usable']), (1, 0))
            self.assertEqual(board['observed']['posted_odds'], '+270')
            self.assertEqual(board['observed']['observed_quantity'], '10000')
            self.assertEqual(board['observed']['observed_revision'], board['observed']['revision'])
            self.assertEqual(stamp(board['observed']['valid_until']), expires)
            trail = db.execute('SELECT * FROM public.paper_t10_trail WHERE campaign_id=%s', (campaign,)).fetchone()
            self.assertEqual((trail['posted_odds'], trail['valid_until'], trail['confirmation_state']),
                             ('+270', expires, 'expired'))
            self.assertEqual((trail['request_started_at'], trail['response_at'], trail['http_status']),
                             (requested, received, 200))
            self.assertEqual(trail['decision_read_at'], row['board_read_at'])

    async def test_book_start_response_and_cutoff_for_the_same_occurrence_are_retained(self):
        target = experiment.utc() - timedelta(seconds=1)
        selected = target - timedelta(seconds=4)
        game = dict(fixture_game('same-game', target))
        with self.connect() as db:
            campaign = fixture_campaign(db, target)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            experiment.discover(db, [game], at=selected)
            common = dict(source_event_id=game['source_event_id'], starts_at=game['starts_at'],
                          native_event_id='venue-game', selected_at=selected)
            paper_t10_trail.record_sportsbook(db, [(game['source_event_id'], game['starts_at'])],
                                             received_at=selected, at=selected)
            started = dict(common, market_id='market-started', started_at=selected)
            paper_t10_trail.record_attempts(db, [dict(started, response_at=selected, http_status=200,
                                                    valid_until=selected + timedelta(seconds=5)),
                dict(common, market_id='market-cutoff', reason='ended_before_dispatch')])
            # A slower started-only delivery for the same attempt must keep the response.
            paper_t10_trail.record_attempts(db, [started])
            self.assertEqual(paper_board.publish(db), 1)
            row = db.execute('SELECT * FROM public.paper_t10_trail WHERE campaign_id=%s', (campaign,)).fetchone()
            outcomes = {fact[0]: fact for fact in row['book_attempts']}
            self.assertEqual(outcomes['market-started'][4], 200)
            self.assertEqual(outcomes['market-cutoff'][6], 'ended_before_dispatch')
            self.assertEqual(row['working_disposition'], 'working_admitted')
            self.assertEqual(row['missing_stage'], 'exact_match')
            paper_t10_trail.record_attempts(db, [
                dict(common, market_id='late-cutoff-report', reason='turn_cutoff')])
            after = db.execute('SELECT * FROM public.paper_t10_trail WHERE campaign_id=%s', (campaign,)).fetchone()
            self.assertIn('late-cutoff-report', {fact[0] for fact in after['book_attempts']})
            self.assertEqual(after['decision_read_at'], row['decision_read_at'])
            self.assertEqual(after['missing_stage'], row['missing_stage'])

    async def test_dashboard_ticket_is_sized_to_win_25_without_first_seen_or_checkpoint(self):
        now = experiment.utc()
        target = now - timedelta(seconds=1)
        start = target + timedelta(minutes=10)
        with self.connect() as db:
            campaign = fixture_campaign(db, target)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            game = seed_dashboard_wave(self, db, now, target, with_total=True)
            overlapping = fixture_campaign(db, target, name='Overlapping fixture')
            self.assertEqual(db.execute("SELECT count(*) AS n FROM public.paper_campaign_day").fetchone()['n'], 0)
            self.assertEqual(paper_board.publish(db), 2)
            decisions = [committed_rows(db, identity)[0] for identity in (campaign, overlapping)]
            self.assertCountEqual([finding['state'] for finding in decisions], ['trade', 'pass'])
            row = next(finding for finding in decisions if finding['state'] == 'trade')
            campaign = row['campaign_id']
            self.assertEqual((row['state'], row['reason']), ('trade', 'qualified_dashboard_trade'))
            self.assertIsNone(row['checkpoint_id'])
            self.assertIsNone(row['shadow_id'])
            self.assertIsNotNone(row['board_read_at'])
            self.assertCountEqual([ticket['family'] for ticket in row['payload']['tickets']], ['spread', 'total'])
            ticket, = [item for item in row['payload']['tickets'] if item['family'] == 'spread']
            saved = db.execute('SELECT native_market_id FROM public.native_trading_offer WHERE snapshot_id=%s',
                               (ticket['frozen_quote_id'],)).fetchone()
            self.assertEqual(saved['native_market_id'], 'best-at-ask')
            self.assertEqual((ticket['stake_usd'], ticket['win_profit_usd'], ticket['returns']['loss']),
                             ('8.34', '25.01', '0'))
            self.assertEqual(len(ticket['reference_math']['prices']), 2)
            self.assertFalse(row['payload']['fees_included'])
            ledger = paper_ledger.read_paper_trades(db, campaign)
            self.assertEqual(ledger['summary']['trades'], 2)
            self.assertIsNotNone(ledger['rows'][0]['board_read_at'])
            filtered = paper_ledger.read_paper_trades(db, campaign, filters={'family': 'spread', 'trade': ticket['id']})
            self.assertEqual([saved['id'] for record in filtered['rows'] for saved in record['tickets']], [ticket['id']])
            self.assertEqual(paper_ledger.read_paper_trades(db, campaign, filters={'family': 'total', 'trade': ticket['id']})['rows'], [])
            self.assertEqual(paper_board.publish(db), 0)
            later = fixture_campaign(db, target, name='Later fixture')
            self.assertEqual(paper_board.publish(db), 1)
            self.assertEqual(committed_rows(db, later)[0]['state'], 'pass')
            final_at = start + timedelta(hours=3)
            final = dict(game, source='sportsgameodds', event_id=game['source_event_id'], final=True,
                         result='completed', home_score=110, away_score=80,
                         receipt_sha256=hashed('dashboard paper final'), received_at=final_at.isoformat(),
                         knowledge_at=final_at.isoformat())
            self.assertEqual(experiment.observe_outcomes(db, [final], at=final_at)['matched'], 1)
            available = read_paper_audit(self.connect)
            self.assertEqual(available['grading']['pending_finals'], 1)
            self.assertIsNotNone(available['grading']['last_final_available_at'])
            stopped, reports = Event(), {}

            def report(worker, status):
                reports[worker] = dict(status)
                stopped.set()

            with (patch.object(paper_result_worker.evidence_publication, 'late_capture_due', return_value=False),
                  patch.object(experiment, '_storage_runway', side_effect=ValueError('research_sql_runway'))):
                paper_result_worker.run(stopped, connector=self.connect, report=report)
            health = paper_progress(reports, available, experiment.utc())['grading']
            self.assertEqual((health['pending_finals'], health['state'], health['reason']),
                             (1, 'waiting', 'research_sql_runway'))
            self.assertNotIn('last_committed_at', health)
            self.assertEqual(paper_live_results.publish(db), 1)
            self.assertEqual(read_paper_audit(self.connect)['grading']['pending_finals'], 0)
            grade = paper_ledger.read_paper_trades(db, campaign)['rows'][0]['result']['tickets'][ticket['id']]
            self.assertEqual((grade['state'], grade['pnl_usd']), ('win', '25.01'))

    async def test_published_game_with_refused_data_registration_freezes_a_and_grades_after_b(self):
        now = experiment.utc()
        target = now - timedelta(seconds=1)
        with self.connect() as db:
            campaign = fixture_campaign(db, target)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            source = seed_dashboard_wave(self, db, now, target, discover=False)['source_event_id']
            event = db.execute("""SELECT facts FROM public.current_event
                WHERE provider='sportsgameodds' AND native_event_id=%s""", (source,)).fetchone()['facts']
            game = dict(fixture_game(source, target), league='NBA', home=event['home'], away=event['away'])
            with patch.object(experiment, 'MAX_ACTIVE_GAMES', 0):
                self.assertEqual(experiment.discover(db, [game], at=now)['refused'], 1)
            self.assertIsNone(db.execute('SELECT id FROM public.ev_experiment_game').fetchone())
            progress = paper_board.dispatch_progress(db, now)
            self.assertEqual((progress['due'], progress['waiting'], progress['committed']), (1, 1, 0))
            after_deadline = target + timedelta(minutes=2)
            progress = paper_board.dispatch_progress(db, after_deadline)
            self.assertEqual((progress['due'], progress['missing']), (1, 1))
            db.execute('UPDATE public.native_trading_offer SET discovered_at=%s', (after_deadline,))
            self.assertEqual(paper_board.dispatch_progress(db, after_deadline)['due'], 0)
            db.execute('UPDATE public.native_trading_offer SET discovered_at=%s', (now,))
            a = db.execute("""SELECT snapshot_id FROM public.native_trading_offer
                WHERE native_market_id='best-at-ask'""").fetchone()['snapshot_id']

            self.assertEqual(paper_board.publish(db), 1)
            decision, = committed_rows(db, campaign)
            ticket, = decision['payload']['tickets']
            self.assertEqual((decision['state'], ticket['frozen_quote_id'], ticket['posted_odds']),
                             ('trade', a, '+300'))
            progress = paper_board.dispatch_progress(db, experiment.utc())
            self.assertEqual((progress['due'], progress['committed'], progress['selected']), (1, 1, 1))
            self.assertEqual(db.execute('SELECT checkpoint FROM public.ev_experiment_task').fetchall(),
                             [dict(checkpoint='outcome')])
            self.assertEqual(experiment.catalog(db, include_context=True)['total_games'], 0)
            self.assertEqual(experiment.detail(db, decision['game_id'])['early']['status'], 'not_registered')

            later = experiment.utc()
            _, book = native_book(db, later)
            book.update(market_id='best-at-ask', sequence=11, levels=[dict(price='.35', quantity='5000')])
            book['_record']['quote']['source']['native_market_id'] = 'best-at-ask'
            self.assertEqual(native_trading.publish(db, {'best-at-ask': book}, at=later)['published'], 1)
            b = db.execute("""SELECT snapshot_id FROM public.native_trading_offer
                WHERE native_market_id='best-at-ask'""").fetchone()['snapshot_id']
            self.assertNotEqual(a, b)
            self.assertEqual(paper_board.publish(db), 0)
            self.assertEqual(committed_rows(db, campaign)[0]['payload']['tickets'], [ticket])

            self.assertEqual(experiment.discover(db, [game], at=later)['discovered'], 1)
            self.assertEqual(paper_board.publish(db), 0)
            start = target + timedelta(minutes=10)
            final_at = start + timedelta(hours=3)
            final = dict(game, source='sportsgameodds', event_id=source, final=True,
                         result='completed', home_score=110, away_score=80,
                         receipt_sha256=hashed('paper result after Data registration'),
                         received_at=final_at.isoformat(), knowledge_at=final_at.isoformat())
            self.assertEqual(experiment.observe_outcomes(db, [final], at=final_at)['matched'], 1)
            self.assertEqual(paper_live_results.publish(db), 1)
            grade = paper_ledger.read_paper_trades(db, campaign)['rows'][0]['result']['tickets'][ticket['id']]
            self.assertEqual((grade['state'], grade['pnl_usd']), ('win', '25.01'))

    async def test_past_dashboard_window_records_a_miss_without_selecting_today_quotes(self):
        target = experiment.utc() - timedelta(minutes=2)
        with self.connect() as db:
            campaign = fixture_campaign(db, target)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            experiment.discover(db, [fixture_game('late-fixture', target)], at=target-timedelta(minutes=1))
            audit = read_paper_audit(self.connect)['decisions']
            self.assertEqual((audit['due'], audit['missing'], audit['committed']), (1, 1, 0))
            with patch.object(paper_board, 'paper_offers') as read:
                self.assertEqual(paper_board.publish(db), 1)
                read.assert_not_called()
            row, = committed_rows(db, campaign)
            self.assertEqual((row['state'], row['reason']), ('deadline_miss', 'dashboard_read_window_missed'))
            self.assertIsNone(row['board_read_at'])
            self.assertEqual(row['payload']['tickets'], [])
            self.assertEqual(paper_board.publish(db), 0)
            audit = read_paper_audit(self.connect)['decisions']
            self.assertEqual((audit['due'], audit['missing'], audit['missed'], audit['committed']), (1, 0, 1, 1))

    async def test_worker_entry_point_recovers_dispatch_without_stopping_grading(self):
        target = experiment.utc() - timedelta(seconds=1)
        with self.connect() as db:
            campaign = fixture_campaign(db, target)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            experiment.discover(db, [fixture_game('worker-fixture', target)], at=target-timedelta(minutes=1))
            db.execute("UPDATE public.ev_experiment_task SET state='refused' WHERE checkpoint='late'")
            run_id = workspace_runs.replay(db, '2026-11-23', workspace.PILOT_VERSION, {})['run']['id']
            self.assertTrue(paper_report_archive.read(db, run_id, status_only=True)['pending'])

        stop, failed, allow_retry, retrying, graded = (Event() for _ in range(5))
        dispatch_board = paper_board.publish
        original_grade = paper_live_results.publish

        connection_losses = 0

        def fail_dispatch(db, **kwargs):
            nonlocal connection_losses
            if connection_losses < 7:
                connection_losses += 1
                failed.set()
                db.execute('SELECT pg_terminate_backend(pg_backend_pid())')
                raise AssertionError('disposable backend did not disconnect')
            if not allow_retry.wait(8):
                raise AssertionError('grading did not finish while dispatch was down')
            retrying.set()
            return dispatch_board(db, **kwargs)

        def grade(db):
            if not failed.wait(8):
                raise AssertionError('dispatcher did not reach the injected error')
            result = original_grade(db)
            self.assertTrue(paper_report_archive.read(db, run_id, status_only=True)['pending'])
            graded.set()
            return result

        dispatch = partial(paper_result_worker.run_dashboard_decisions, connector=self.connect)
        grader = partial(paper_result_worker.run, connector=self.connect)
        with (patch.object(paper_result_worker.os, 'nice'),
              patch.object(paper_result_worker.signal, 'signal'),
              patch.object(paper_result_worker, 'Event', return_value=stop),
              patch.object(paper_result_worker, 'run_dashboard_decisions', dispatch),
              patch.object(paper_result_worker, 'run', grader),
              patch.dict(paper_result_worker.DEFAULT, {'backoff_seconds': (.01, .02, .03, .04, .05)}),
              patch.object(paper_board, 'publish', side_effect=fail_dispatch),
              patch.object(paper_board, 'dispatch_progress', side_effect=psycopg.errors.QueryCanceled()),
              patch.object(paper_live_results, 'publish', side_effect=grade),
              self.assertLogs(paper_result_worker.__name__, level='WARNING') as logs):
            worker = Thread(target=paper_result_worker.main)
            worker.start()
            try:
                self.assertTrue(graded.wait(8), 'independent grade must finish despite dispatcher failure')
                audit = read_paper_audit(self.connect)
                self.assertEqual(audit['decisions']['audit_error'], 'paper_audit_timeout')
                self.assertIsNone(audit['grading']['audit_error'])
                with self.connect() as db:
                    self.assertEqual(committed_rows(db, campaign), [])
                    self.assertIsNone(paper_report_archive.read(db, run_id)['version'])
                allow_retry.set()
                self.assertTrue(retrying.wait(4), 'dispatcher did not retry after its fatal poll')
                for _ in range(80):
                    with self.connect() as db:
                        rows = committed_rows(db, campaign)
                    if rows:
                        break
                    stop.wait(0.05)
                self.assertEqual([row['reason'] for row in rows], ['dashboard_offers_unavailable'])
            finally:
                allow_retry.set()
                stop.set()
                worker.join(8)
            self.assertFalse(worker.is_alive())
        self.assertEqual(connection_losses, 7)
        self.assertEqual(sum('paper_first_dispatch' in entry for entry in logs.output), 7)
        self.assertTrue(any('AdminShutdown' in entry for entry in logs.output))
        with self.connect() as db:
            self.assertEqual([row['decided_at'] for row in committed_rows(db, campaign)],
                             [row['decided_at'] for row in rows])

    async def test_worker_recovers_both_database_lanes_and_preserves_pending_evidence(self):
        now = experiment.utc()
        target = now - timedelta(seconds=1)
        expired = now - timedelta(minutes=2)
        with self.connect() as db:
            campaign = fixture_campaign(db, expired)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (expired,))
            game = seed_dashboard_wave(self, db, now, target)
            db.execute("UPDATE public.ev_experiment_task SET state='refused' WHERE checkpoint='late'")
            self.assertEqual(paper_board.publish(db), 1)
            saved, = committed_rows(db, campaign)
            ticket, = saved['payload']['tickets']
            final_at = stamp(game['starts_at']) + timedelta(hours=3)
            final = dict(game, source='sportsgameodds', event_id=game['source_event_id'],
                         final=True, result='completed', home_score=110, away_score=80,
                         receipt_sha256=hashed('retained recovery final'),
                         received_at=final_at.isoformat(), knowledge_at=final_at.isoformat())
            self.assertEqual(experiment.observe_outcomes(db, [final], at=final_at)['matched'], 1)
            self.assertEqual(paper_live_results.grading_progress(db)['pending_finals'], 1)

        stop = Event()
        faults = {name: Event() for name in ('decisions', 'grading')}
        ceilings = {name: Event() for name in faults}
        healthy_dispatch = Event()
        protected = Event()
        caught_up = Event()
        last = {}

        def faultable(name, actual):
            def poll(db, *args, **kwargs):
                if faults[name].is_set():
                    db.execute('SELECT pg_terminate_backend(pg_backend_pid())')
                    raise AssertionError('disposable backend did not disconnect')
                return actual(db, *args, **kwargs)
            return poll

        def report(name, status):
            last[name] = status
            if status['state'] == 'retrying' and status['failures'] >= 7:
                ceilings[name].set()
            if name == 'decisions' and status['state'] == 'running' and ceilings['grading'].is_set():
                healthy_dispatch.set()
            if name == 'grading' and status['reason'] == 'protected_t10_capture':
                protected.set()
            if name == 'grading' and status.get('last_committed_at'):
                caught_up.set()

        faults['grading'].set()
        dispatch = partial(paper_result_worker.run_dashboard_decisions, connector=self.connect)
        grader = partial(paper_result_worker.run, connector=self.connect)
        with (patch.object(paper_result_worker.os, 'nice'),
              patch.object(paper_result_worker.signal, 'signal'),
              patch.object(paper_result_worker, 'Event', return_value=stop),
              patch.object(paper_result_worker, 'run_dashboard_decisions', dispatch),
              patch.object(paper_result_worker, 'run', grader),
              patch.dict(paper_result_worker.DEFAULT, {'backoff_seconds': (.01, .02, .03, .04, .05)}),
              patch.object(paper_result_worker, 'FIRST_POLL_SECONDS', .05),
              patch.object(paper_result_worker, 'POLL_SECONDS', .05),
              patch.object(paper_board, 'publish', side_effect=faultable('decisions', paper_board.publish)),
              patch.object(paper_live_results, 'publish', side_effect=faultable('grading', paper_live_results.publish)),
              self.assertLogs(paper_result_worker.__name__, level='ERROR')):
            worker = Thread(target=paper_result_worker.main, kwargs={'report': report})
            worker.start()
            try:
                self.assertTrue(ceilings['grading'].wait(5), 'grading never passed the old restart limit')
                self.assertTrue(healthy_dispatch.wait(5), 'grading failures interrupted healthy dispatch')
                faults['decisions'].set()
                self.assertTrue(ceilings['decisions'].wait(5), 'dispatch never passed the old restart limit')
                self.assertTrue(worker.is_alive())
                for name in faults:
                    self.assertEqual(last[name]['state'], 'retrying')
                    self.assertIsNotNone(last[name]['retry_at'])
                opened = experiment.utc() - timedelta(seconds=1)
                expired_game = fixture_game('elapsed-recovery-window', expired)
                open_game = fixture_game('open-recovery-window', opened)
                with self.connect() as db:
                    experiment.discover(db, [expired_game, open_game], at=expired-timedelta(minutes=1))
                    db.execute("""UPDATE public.ev_experiment_task SET state='refused' WHERE checkpoint='late'
                        AND game_id IN (SELECT id FROM public.ev_experiment_game WHERE source_event_id=%s)""",
                        (expired_game['source_event_id'],))
                for fault in faults.values():
                    fault.clear()
                self.assertTrue(protected.wait(5), 'a restored grading lane ignored the protected capture')
                with self.connect() as db:
                    self.assertEqual(paper_live_results.grading_progress(db)['pending_finals'], 1)
                    db.execute("UPDATE public.ev_experiment_task SET state='refused' WHERE checkpoint='late'")
                self.assertTrue(caught_up.wait(5), 'restored grading did not consume the retained final')
                for _ in range(100):
                    with self.connect() as db:
                        decisions = {row['source_event_id']: row for row in committed_rows(db, campaign)}
                    if len(decisions) == 3:
                        break
                    stop.wait(.03)
                self.assertEqual(len(decisions), 3)
                self.assertEqual(decisions['open-recovery-window']['reason'], 'dashboard_offers_unavailable')
                self.assertIsNotNone(decisions['open-recovery-window']['board_read_at'])
                elapsed = decisions['elapsed-recovery-window']
                self.assertEqual((elapsed['state'], elapsed['reason'], elapsed['board_read_at']),
                                 ('deadline_miss', 'dashboard_read_window_missed', None))
                self.assertEqual(decisions[saved['source_event_id']]['payload'], saved['payload'])
                with self.connect() as db:
                    grade, = db.execute("""SELECT grade.payload, grade.outcome_id=g.outcome_id AS matching
                        FROM paper_first_decision_grade grade JOIN ev_experiment_game g ON grade.game_id=g.id
                        WHERE grade.campaign_id=%s""", (campaign,)).fetchall()
                    self.assertTrue(grade['matching'])
                    self.assertEqual(grade['payload']['tickets'][ticket['id']]['state'], 'win')
                    self.assertEqual(paper_live_results.publish(db), 0)
                    self.assertEqual(paper_board.publish(db), 0)
                for name, fault in faults.items():
                    ceilings[name].clear()
                    fault.set()
                self.assertTrue(all(ceiling.wait(5) for ceiling in ceilings.values()))
            finally:
                stop.set()
                worker.join(3)
            self.assertFalse(worker.is_alive(), 'Stop did not interrupt worker backoff')

    async def test_worker_exposes_terminal_database_permission_and_schema_failures(self):
        tests = (
            (paper_result_worker.run_dashboard_decisions, 'decisions', paper_board,
             "DO $$ BEGIN RAISE insufficient_privilege USING MESSAGE='fixture-private-detail'; END $$",
             'database_permission_denied', '42501'),
            (paper_result_worker.run, 'grading', paper_live_results,
             'SELECT * FROM fixture_missing_grade_table', 'paper_database_schema_error', '42P01'),
        )
        for run, name, owner, statement, reason, sqlstate in tests:
            with self.subTest(name=name):
                reports = []

                def fail(db, **_):
                    return db.execute(statement)

                with (patch.object(owner, 'publish', side_effect=fail),
                      patch.object(paper_result_worker.evidence_publication, 'late_capture_due', return_value=False),
                      self.assertLogs(paper_result_worker.__name__, level='ERROR') as logs):
                    run(Event(), connector=self.connect, report=lambda lane, frame: reports.append((lane, frame)))
                (lane, frame), = reports
                self.assertEqual((lane, frame['state'], frame['reason'], frame['sqlstate'], frame['retry_at']),
                                 (name, 'failed', reason, sqlstate, None))
                self.assertNotIn('fixture-private-detail', '\n'.join(logs.output))

    async def test_retained_checkpoint_ticket_grade_updates_without_repricing(self):
        target = experiment.utc().replace(microsecond=0) - timedelta(seconds=3)
        campaign, claims = self.prepare_wave(target, ['trade'])
        claim = claims['trade']
        collector = self.restart_collector()
        with self.connect() as db:
            stage_pair(collector, claim, 'trade')
            received = experiment._dbclock(db)
            checkpoint = fixture_capture(db, claim, received)
            witness(db, claim, checkpoint, received)
        await publish_turn(collector)
        with self.connect() as db:
            proof = db.execute("""SELECT w.checkpoint_id,w.commit_observed_at,s.id AS shadow_id,
                s.original_id,s.recorded_at FROM public.ev_experiment_checkpoint_commit w
                JOIN public.ev_experiment_depth_shadow s ON s.checkpoint_id=w.checkpoint_id
                WHERE w.game_id=%s""", (claim['game_id'],)).fetchone()
            original = dict(title=claim['event']['title'], league='NCAAB', tickets=[
                dict(id='retained-ticket', family='spread', side='away', line='+1.5', ev='1/25',
                     execution_rule=NATIVE_FIXED_PROFIT_VERSION, cash_commitment_usd='10',
                     returns=dict(win='35', loss='0'))])
            db.execute("""INSERT INTO public.paper_first_decision
                (campaign_id,game_id,schedule_id,target_at,deadline_at,checkpoint_id,base_id,shadow_id,
                 source_commit_at,official_recorded_at,decided_at,state,reason,quote_expires_at,payload)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'trade','qualified_paper_trade',%s,%s)""",
                (campaign, claim['game_id'], claim['schedule_id'], claim['target_at'], claim['deadline_at'],
                 proof['checkpoint_id'], proof['original_id'], proof['shadow_id'], proof['commit_observed_at'],
                 proof['recorded_at'], proof['recorded_at'], claim['deadline_at'], Jsonb(original)))
            before = paper_ledger.read_paper_trades(db, campaign)
            self.assertEqual(before['rows'][0]['pull_id'], hashed([claim['event']['source_event_id'], 'pull']))
            self.assertIsNone(before['rows'][0]['result'])
            pending_analysis = experiment_analytics.read(db, campaign)
            self.assertEqual(pending_analysis['summary']['pending_trades'], 1)
            self.assertIsNone(pending_analysis['summary']['expected_pnl_usd'])
            stored, = original['tickets']
            at = stamp(claim['event']['starts_at']) + timedelta(hours=3)
            source = dict(claim['event'], source='sportsgameodds', event_id=claim['event']['source_event_id'],
                          final=True, result='completed', home_score=110, away_score=80,
                          receipt_sha256=hashed('original final'), received_at=at.isoformat(), knowledge_at=at.isoformat())
            with patch.object(paper_board, 'paper_offers', side_effect=AssertionError('graded by repricing')):
                self.assertEqual(experiment.observe_outcomes(db, [source], at=at)['matched'], 1)
                self.assertEqual(paper_live_results.publish(db), 1)
                live = paper_ledger.read_paper_trades(db, campaign)
                grade = live['rows'][0]['result']['tickets'][stored['id']]
                self.assertEqual(grade['state'], 'loss')
                self.assertEqual(grade['pnl_usd'], paper.money('-' + stored['cash_commitment_usd']))
                self.assertEqual(live['summary']['pnl_usd'], grade['pnl_usd'])
                self.assertEqual(live['summary']['expected_usd'], grade['expected_usd'])
                self.assertEqual(live['summary']['priced_grades'], 1)
                analysis = experiment_analytics.read(db, campaign)
                self.assertEqual(analysis['summary']['actual_pnl_usd'], live['summary']['pnl_usd'])
                self.assertEqual(analysis['summary']['expected_pnl_usd'], live['summary']['expected_usd'])
                self.assertEqual(analysis['summary']['actual_roi'], -1)
                self.assertEqual(analysis['analysis']['predictive']['state'], 'unavailable')
                self.assertNotEqual(analysis['population_id'], pending_analysis['population_id'])
                self.assertEqual(paper_live_results.publish(db), 0)
                at += timedelta(minutes=2)
                source.update(home_score=80, away_score=110, receipt_sha256=hashed('corrected final'),
                              received_at=at.isoformat(), knowledge_at=at.isoformat())
                self.assertEqual(experiment.observe_outcomes(db, [source], at=at)['matched'], 1)
                stale = paper_ledger.read_paper_trades(db, campaign)
                self.assertIsNone(stale['rows'][0]['result'])
                self.assertEqual(experiment_analytics.read(db, campaign)['summary']['comparable_trades'], 0)
                self.assertEqual(paper_live_results.publish(db), 1)
                updated = paper_ledger.read_paper_trades(db, campaign)
                self.assertEqual(updated['rows'][0]['result']['tickets'][stored['id']]['state'],
                                 'loss' if grade['state'] == 'win' else 'win')
                self.assertEqual(experiment_analytics.read(db, campaign)['summary']['actual_pnl_usd'], '25.00')
            self.assertEqual(committed_rows(db, campaign)[0]['payload'], original)

    async def test_checkpoint_witness_wave_survives_commit_before_acknowledgement(self):
        cases = dict([('evidence_failure', 'evidence_failure'), ('trade', 'trade'), ('expired', 'expired'),
                      ('slow', 'pass'), *((f'pass-{index}', 'pass') for index in range(8))])
        target = experiment.utc().replace(microsecond=0) - timedelta(seconds=4)
        campaign, claims = self.prepare_wave(target, list(cases), overlapping=True)
        collector = self.restart_collector()
        with self.connect() as db:
            for (label, case), (size, count) in zip(cases.items(), SHADOW_LOAD, strict=True):
                claim = claims[label]
                stage_pair(collector, claim, case, expected_bytes=size if count else None, candidate_count=count)
                if label != 'slow':
                    received = experiment._dbclock(db)
                    checkpoint = fixture_capture(db, claim, received)
                    witness(db, claim, checkpoint, received)
        assert sum(row['payload_bytes'] for row in collector.shadow_stage.entries()) >= 24_000_000

        # The neighboring protected claim is independent of the 12-game wave.
        await publish_turn(collector)
        self.assertEqual(collector.progress['shadow_reason'], 'protected_tminus10_capture_due')
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) n FROM public.ev_experiment_depth_shadow').fetchone()['n'], 0)
            overlap = claims['protected-overlap']
            received = experiment._dbclock(db)
            # A successful real checkpoint closes the guard. The fixture
            # scope starts at the earlier wave, so finish this extra before
            # inspecting only the cohort under test.
            fixture_capture(db, overlap, received)

        with self.connect() as writer, writer.transaction():
            experiment._lock(writer)
            await publish_turn(collector)
            self.assertEqual(collector.progress['shadow_reason'], 'experiment_depth_writer_busy')
        self.assertEqual(len(collector.shadow_stage.entries()), 12)

        # Stop one stage acknowledgement after PostgreSQL commits. The worker
        # has an independent SQL reader and can decide before collector recovery.
        original_finish = collector.shadow_stage.finish
        trade_game = claims['trade']['game_id']

        def lost_ack(entry, *args):
            if entry['game_id'] == trade_game:
                raise OSError('fixture_interrupted_after_commit')
            return original_finish(entry, *args)

        with patch.object(collector.shadow_stage, 'finish', side_effect=lost_ack):
            await publish_turn(collector)
        with self.connect() as db:
            official_seen = observed_official_commits(db)
            self.assertEqual(len(official_seen), 11)
            self.assertNotIn(claims['slow']['game_id'], official_seen)
            self.assertEqual(committed_rows(db, campaign), [])
        self.assertTrue(any(row['game_id'] == trade_game for row in collector.shadow_stage.entries()))

        resumed = self.restart_collector()
        await publish_turn(resumed)
        self.assertEqual([row['game_id'] for row in resumed.shadow_stage.entries()], [claims['slow']['game_id']])
        with self.connect() as db:
            received = experiment._dbclock(db)
            checkpoint = fixture_capture(db, claims['slow'], received)
            witness(db, claims['slow'], checkpoint, received)
        await publish_turn(resumed)
        slow_game = claims['slow']['game_id']
        with self.connect() as db:
            official_seen[slow_game] = observed_official_commits(db)[slow_game]
        self.assertEqual(resumed.shadow_stage.entries(), [])
        with self.connect() as db:
            proofs = db.execute("""SELECT w.game_id,w.commit_observed_at,w.deadline_at,s.recorded_at,
                    w.target_at=s.target_at AND w.schedule_id=s.schedule_id AND w.checkpoint_id=s.checkpoint_id AS same
                FROM public.ev_experiment_checkpoint_commit w
                JOIN public.ev_experiment_depth_shadow s ON s.checkpoint_id=w.checkpoint_id""").fetchall()
            self.assertEqual(len(proofs), 12)
            self.assertEqual({row['game_id'] for row in proofs}, set(official_seen))
            for row in proofs:
                self.assertTrue(row['same'])
                self.assertLessEqual(row['commit_observed_at'], row['deadline_at'])
                self.assertLessEqual(row['commit_observed_at'], row['recorded_at'])
            self.assertEqual(committed_rows(db, campaign), [])

    async def test_late_recovery_and_source_failure_keep_their_original_outcomes(self):
        target = experiment.utc().replace(microsecond=0) - timedelta(minutes=2)
        historical = target + timedelta(seconds=2)

        def restore_record_clock():
            with self.connect() as db:
                db.execute('ALTER TABLE public.ev_experiment_record ALTER COLUMN recorded_at SET DEFAULT clock_timestamp()')

        self.addCleanup(restore_record_clock)
        with self.connect() as db:
            db.execute(sql.SQL('ALTER TABLE public.ev_experiment_record ALTER COLUMN recorded_at SET DEFAULT {}')
                       .format(sql.Literal(historical)))
        with patch.object(experiment, '_dbclock', return_value=historical):
            campaign, claims = self.prepare_wave(target, ['late', 'failed-source'])
            with self.connect() as db:
                checkpoint = fixture_capture(db, claims['late'], historical)
                claim = claims['failed-source']
                failed = experiment.fail_checkpoint(db, claim['game_id'], 'late', 'source_http_503',
                                                    token=claim['token'], at=historical, dispatched=True)
                self.assertEqual(failed['state'], 'missed')
        # Reconstruct the historical post-commit clock for the timed-out
        # occurrence. This is the only deliberately backdated witness.
        claim = claims['late']
        with self.connect() as db:
            db.execute('''INSERT INTO public.ev_experiment_checkpoint_commit
                VALUES (%s,%s,%s,%s,%s,%s,'fixture-pull','fixture-attempt',%s,%s,%s)''',
                (checkpoint['id'], claim['game_id'], claim['schedule_id'], claim['target_at'], claim['deadline_at'],
                 checkpoint['recorded_at'], hashed('fixture-receipt'), historical, historical + timedelta(milliseconds=1)))
        with self.connect() as db:
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            self.assertEqual(paper_board.publish(db), 2)
            self.assertEqual(paper_board.publish(db), 0)
        collector = self.restart_collector()
        stage_pair(collector, claim, 'trade')
        await publish_turn(collector)
        with self.connect() as db:
            rows = {row['source_event_id']: row for row in committed_rows(db, campaign)}
            self.assertEqual((rows['failed-source']['state'], rows['failed-source']['reason']),
                             ('deadline_miss', 'dashboard_read_window_missed'))
            self.assertEqual((rows['late']['state'], rows['late']['reason']),
                             ('deadline_miss', 'dashboard_read_window_missed'))
            self.assertIsNone(rows['late']['shadow_id'])
            shadow, = db.execute('SELECT id FROM public.ev_experiment_depth_shadow').fetchall()
            with self.assertRaises(psycopg.DatabaseError), db.transaction():
                db.execute("UPDATE public.paper_first_decision SET state='trade' WHERE campaign_id=%s", (campaign,))
            with patch.object(campaign_replays.queue, 'utc', return_value=target + timedelta(minutes=10)):
                run = campaign_replays.tick(db)
            self.assertIsNotNone(run)
            replay = workspace.run_detail(db, run, export=True)
            recovered = next(game for game in replay['report']['games'] if game['game_id'] == claim['game_id'])
            self.assertEqual(recovered['native_depth_receipt_id'], shadow['id'])
            self.assertEqual(recovered['native_depth_status'], 'official_depth_replayed')
            self.assertEqual(len(replay['report']['portfolios']['best_venue']['tickets']), 1)
            decision_after_replay = next(row for row in committed_rows(db, campaign) if row['game_id'] == claim['game_id'])
            self.assertEqual(decision_after_replay['state'], 'deadline_miss')
            self.assertEqual(decision_after_replay['decided_at'], rows['late']['decided_at'])
