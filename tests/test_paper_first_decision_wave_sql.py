"""Exercise the first-decision wave against disposable PostgreSQL and real writer locks."""

import asyncio
import json
import os
from copy import deepcopy
from datetime import timedelta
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

from app.collection.experiment_depth import ExperimentDepth
from app.collection.native_trading_identity import record as native_record
from app.comparison import fee_mode
from app.comparison.execution_contract import expected
from app.research import experiment, paper, paper_board, paper_campaigns, paper_first_decisions, paper_live_results, paper_result_worker, workspace
from app.storage import acquisition_snapshot, experiment_depth, native_trading, paper_result_queue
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


def fixture_campaign(db, target, *, name=None):
    day = paper_campaigns._target_day(target).isoformat()
    body = native_fixed_config(start_date=day, end_date=day, prospective_start_at=experiment.clock(target))
    if name:
        body['name'] = name
    config = dict(paper_campaigns.configuration(body), discoverable=True)
    campaign = hashed(config)
    db.execute('UPDATE public.paper_first_decision_epoch SET active_at=%s', (target,))
    db.execute('INSERT INTO public.paper_campaign VALUES (%s,%s,%s,%s)',
               (campaign, target, Jsonb(config), len(encoded(config))))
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


def decisions_turn(connector):
    with connector() as db:
        return [paper_first_decisions.record_first_decision(db, row)
                for row in paper_first_decisions.pending_first_decisions(db)]


def committed_rows(db, campaign):
    return db.execute('''SELECT d.*,clock_timestamp() AS first_commit_observed_at,
            g.source_event_id FROM public.paper_first_decision d
        JOIN public.ev_experiment_game g ON g.id=d.game_id
        WHERE d.campaign_id=%s ORDER BY g.source_event_id''', (campaign,)).fetchall()


def observed_official_commits(db):
    return {row['game_id']: row['seen'] for row in db.execute('''SELECT game_id,
        statement_timestamp() AS seen FROM public.ev_experiment_depth_shadow''')}


def seed_dashboard_wave(fixture, db, now, target, *, with_total=False):
    start = target + timedelta(minutes=10)
    page_fixture = page()
    event, = page_fixture['data']
    event['status']['startsAt'] = experiment.clock(start)
    for odd in event['odds'].values():
        for book in odd['byBookmaker'].values():
            book['lastUpdatedAt'] = experiment.clock(now)
    if with_total:
        for side, opposing in (('over', 'under'), ('under', 'over')):
            books = {venue: dict(available=True, odds='-110', overUnder='200.5', lastUpdatedAt=experiment.clock(now))
                     for venue in ('fanduel', 'draftkings')}
            identity = f'points-all-game-ou-{side}'
            event['odds'][identity] = dict(oddID=identity, opposingOddID=f'points-all-game-ou-{opposing}',
                sideID=side, statEntityID='all', statID='points', periodID='game', betTypeID='ou', byBookmaker=books)
    game = dict(fixture_game(event['eventID'], target), league='NBA')
    experiment.discover(db, [game], at=target-timedelta(minutes=1))
    fee_mode.set_enabled(db, True)
    with patch('tests.pregame_fixture.AT', experiment.clock(now)):
        PregameFixture.ingest(fixture, db, page_fixture)
    _, original = native_book(db, now)
    books = {}
    for market, price, size in (
            ('best-at-ask', '.25', '3400'), ('second-at-ask', '.30', '4000'),
            ('not-enough-at-ask', '.25', '3333'), ('outside-range', '.24', '10000'),
            ('below-ev-floor', '.55', '10000')):
        book = deepcopy(original)
        book.update(market_id=market, levels=[dict(price=price, quantity=size)])
        book['_record']['quote']['source']['native_market_id'] = market
        books[market] = book
    if with_total:
        total = deepcopy(original)
        record = native_record('novig', total['_record']['event'], 'total', 'over', 'buy',
                              'total', 'over', '200.5', settlement={}, main=True)
        total.update(market_id='total', outcome_id='over', opposite_outcome_id='under', _record=record,
                     contract=dict(total['contract'], **expected(record)))
        books['total'] = total
    assert native_trading.publish(db, books, at=now)['published'] == len(books)
    return game


class WaveFixture(LatestBoardFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        with self.connect() as db:
            db.execute('''TRUNCATE public.ev_experiment_game,public.ev_experiment_record,public.paper_campaign,
                public.research_workspace_run,public.paper_result_input,public.market_pull CASCADE''')
            db.execute('INSERT INTO public.ev_experiment_accounting(singleton) VALUES (true) ON CONFLICT DO NOTHING')
        folder = TemporaryDirectory(prefix='predict-first-decision-')
        self.addCleanup(folder.cleanup)
        self.stage_path = Path(folder.name) / 'stage.sqlite3'

    def prepare_wave(self, target, labels, *, overlapping=False, offsets=None):
        early = target - timedelta(minutes=2)
        offsets = offsets or {}
        events = [fixture_game(label, target + timedelta(seconds=offsets.get(label, 0))) for label in labels]
        if overlapping:
            events.append(fixture_game('protected-overlap', target + timedelta(seconds=2)))
        with self.connect() as db:
            campaign = fixture_campaign(db, target)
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
    async def test_dashboard_ticket_is_sized_to_win_25_without_first_seen_or_checkpoint(self):
        now = experiment.utc()
        target = now - timedelta(seconds=1)
        start = target + timedelta(minutes=10)
        with self.connect() as db:
            campaign = fixture_campaign(db, target)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            game = seed_dashboard_wave(self, db, now, target, with_total=True)
            overlapping = fixture_campaign(db, target, name='Overlapping fixture')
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
            self.assertFalse(row['payload']['fees_included'])
            ledger = paper_first_decisions.read_paper_trades(db, campaign)
            self.assertEqual(ledger['summary']['trades'], 2)
            self.assertIsNotNone(ledger['rows'][0]['board_read_at'])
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
            self.assertEqual(paper_live_results.publish(db), 1)
            grade = paper_first_decisions.read_paper_trades(db, campaign)['rows'][0]['result']['tickets'][ticket['id']]
            self.assertEqual((grade['state'], grade['pnl_usd']), ('win', '25.01'))

    async def test_past_dashboard_window_records_a_miss_without_selecting_today_quotes(self):
        target = experiment.utc() - timedelta(minutes=2)
        with self.connect() as db:
            campaign = fixture_campaign(db, target)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            experiment.discover(db, [fixture_game('late-fixture', target)], at=target-timedelta(minutes=1))
            with patch.object(paper_board, 'paper_offers', wraps=paper_board.paper_offers) as read:
                self.assertEqual(paper_board.publish(db), 1)
                self.assertEqual(read.call_args.kwargs['games'], {})
            row, = committed_rows(db, campaign)
            self.assertEqual((row['state'], row['reason']), ('deadline_miss', 'dashboard_read_window_missed'))
            self.assertIsNone(row['board_read_at'])
            self.assertEqual(row['payload']['tickets'], [])
            self.assertEqual(paper_board.publish(db), 0)

    async def test_worker_entry_point_recovers_dispatch_without_stopping_grading(self):
        target = experiment.utc() - timedelta(seconds=1)
        with self.connect() as db:
            campaign = fixture_campaign(db, target)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
            experiment.discover(db, [fixture_game('worker-fixture', target)], at=target-timedelta(minutes=1))
            db.execute("UPDATE public.ev_experiment_task SET state='refused' WHERE checkpoint='late'")
            run_id = workspace.replay(db, '2026-11-23', workspace.PILOT_VERSION, {})['run']['id']
            self.assertTrue(paper_result_queue.read(db, run_id, status_only=True)['pending'])

        stop, failed, allow_retry, retrying, graded = (Event() for _ in range(5))
        dispatch_board = paper_board.publish
        original_grade = paper_live_results.publish

        def fail_once(db):
            if not failed.is_set():
                failed.set()
                raise RuntimeError('fixture-private-error-detail')
            if not allow_retry.wait(8):
                raise AssertionError('grading did not finish while dispatch was down')
            retrying.set()
            return dispatch_board(db)

        def grade(db):
            if not failed.wait(8):
                raise AssertionError('dispatcher did not reach the injected error')
            result = original_grade(db)
            self.assertTrue(paper_result_queue.read(db, run_id, status_only=True)['pending'])
            graded.set()
            return result

        dispatch = partial(paper_result_worker.run_dashboard_decisions, connector=self.connect)
        grader = partial(paper_result_worker.run, connector=self.connect)
        with (patch.object(paper_result_worker.os, 'nice'),
              patch.object(paper_result_worker.signal, 'signal'),
              patch.object(paper_result_worker, 'Event', return_value=stop),
              patch.object(paper_result_worker, 'run_dashboard_decisions', dispatch),
              patch.object(paper_result_worker, 'run', grader),
              patch.object(paper_board, 'publish', side_effect=fail_once),
              patch.object(paper_live_results, 'publish', side_effect=grade),
              self.assertLogs(paper_result_worker.__name__, level='WARNING') as logs):
            worker = Thread(target=paper_result_worker.main)
            worker.start()
            try:
                self.assertTrue(graded.wait(8), 'independent grade must finish despite dispatcher failure')
                with self.connect() as db:
                    self.assertEqual(committed_rows(db, campaign), [])
                    self.assertIsNone(paper_result_queue.read(db, run_id)['version'])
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
        self.assertTrue(any('paper_first_dispatch' in entry and 'RuntimeError' in entry for entry in logs.output))
        self.assertNotIn('fixture-private-error-detail', '\n'.join(logs.output))
        with self.connect() as db:
            self.assertEqual(paper_first_decisions.pending_first_decisions(db), [])
            self.assertEqual([row['decided_at'] for row in committed_rows(db, campaign)],
                             [row['decided_at'] for row in rows])

    async def test_live_ticket_is_graded_from_retained_final_without_repricing(self):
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
            pending, = paper_first_decisions.pending_first_decisions(db)
            decision = paper_first_decisions.record_first_decision(db, pending)
            self.assertEqual(decision['state'], 'trade')
            original = decision['payload']
            before = paper_first_decisions.read_paper_trades(db, campaign)
            self.assertIsNone(before['rows'][0]['result'])
            stored, = original['tickets']
            at = stamp(claim['event']['starts_at']) + timedelta(hours=3)
            source = dict(claim['event'], source='sportsgameodds', event_id=claim['event']['source_event_id'],
                          final=True, result='completed', home_score=110, away_score=80,
                          receipt_sha256=hashed('original final'), received_at=at.isoformat(), knowledge_at=at.isoformat())
            with patch.object(paper_first_decisions, '_price', side_effect=AssertionError('graded by repricing')):
                self.assertEqual(experiment.observe_outcomes(db, [source], at=at)['matched'], 1)
                self.assertEqual(paper_live_results.publish(db), 1)
                live = paper_first_decisions.read_paper_trades(db, campaign)
                grade = live['rows'][0]['result']['tickets'][stored['id']]
                self.assertEqual(grade['state'], 'loss')
                self.assertEqual(grade['pnl_usd'], paper.money('-' + stored['cash_commitment_usd']))
                self.assertEqual(live['summary']['pnl_usd'], grade['pnl_usd'])
                self.assertEqual(live['summary']['expected_usd'], grade['expected_usd'])
                self.assertEqual(live['summary']['priced_grades'], 1)
                self.assertEqual(paper_live_results.publish(db), 0)
                at += timedelta(minutes=2)
                source.update(home_score=80, away_score=110, receipt_sha256=hashed('corrected final'),
                              received_at=at.isoformat(), knowledge_at=at.isoformat())
                self.assertEqual(experiment.observe_outcomes(db, [source], at=at)['matched'], 1)
                stale = paper_first_decisions.read_paper_trades(db, campaign)
                self.assertIsNone(stale['rows'][0]['result'])
                self.assertEqual(paper_live_results.publish(db), 1)
                updated = paper_first_decisions.read_paper_trades(db, campaign)
                self.assertEqual(updated['rows'][0]['result']['tickets'][stored['id']]['state'],
                                 'loss' if grade['state'] == 'win' else 'win')
            self.assertEqual(committed_rows(db, campaign)[0]['payload'], original)

    async def test_concurrent_wave_uses_exact_witness_and_survives_commit_before_acknowledgement(self):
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
            pending = {row['game_id']: row for row in paper_first_decisions.pending_first_decisions(db)}
            self.assertEqual(len(pending), 11)
            self.assertNotIn(claims['slow']['game_id'], pending)
        with self.connect() as writer, writer.transaction():
            experiment._lock(writer)
            self.assertEqual(await asyncio.to_thread(decisions_turn, self.connect), [None] * 11)
            with self.connect() as reader:
                self.assertEqual(committed_rows(reader, campaign), [])
        with self.assertRaisesRegex(RuntimeError, 'interrupted before commit'):
            with self.connect() as writer, writer.transaction():
                evaluated = paper_first_decisions.record_first_decision(writer, pending[trade_game])
                self.assertEqual(evaluated['state'], 'trade')
                with self.connect() as reader:
                    self.assertEqual(committed_rows(reader, campaign), [])
                raise RuntimeError('interrupted before commit')
        with self.connect() as reader:
            self.assertEqual(committed_rows(reader, campaign), [])
            self.assertEqual(len(paper_first_decisions.pending_first_decisions(reader)), 11)
        self.assertEqual(len([row for row in await asyncio.to_thread(decisions_turn, self.connect) if row]), 11)
        with self.connect() as db:
            self.assertIsNone(paper_first_decisions.record_first_decision(db, pending[trade_game]))
            decisions_seen = {row['game_id']: row['first_commit_observed_at'] for row in committed_rows(db, campaign)}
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
        self.assertEqual(len([row for row in await asyncio.to_thread(decisions_turn, self.connect) if row]), 1)
        self.assertEqual(resumed.shadow_stage.entries(), [])
        with self.connect() as db:
            rows = {row['source_event_id']: row for row in committed_rows(db, campaign)}
            self.assertEqual(len(rows), 12)
            self.assertEqual((rows['trade']['state'], rows['trade']['reason']), ('trade', 'qualified_paper_trade'))
            self.assertEqual((rows['expired']['state'], rows['expired']['reason']), ('pass', 'quote_expired'))
            self.assertEqual((rows['evidence_failure']['state'], rows['evidence_failure']['reason']),
                             ('evidence_failure', 'official_feed_gap'))
            self.assertLess(rows['trade']['decided_at'], rows['trade']['quote_expires_at'])
            self.assertGreaterEqual(rows['expired']['decided_at'], rows['expired']['quote_expires_at'])
            for label, row in rows.items():
                if cases[label] == 'pass':
                    self.assertEqual((row['state'], row['reason']), ('pass', 'ev_below_floor'))
                self.assertLessEqual(row['source_commit_at'], row['deadline_at'])
                self.assertLessEqual(row['source_commit_at'], row['official_recorded_at'])
                self.assertLessEqual(row['official_recorded_at'], row['decided_at'])
                self.assertLessEqual(row['decided_at'], row['deadline_at'] + timedelta(seconds=30))
                row['official_commit_observed_at'] = official_seen[row['game_id']]
                if row['game_id'] in decisions_seen:
                    row['first_commit_observed_at'] = decisions_seen[row['game_id']]
            self.assertLess(max(row['decided_at'] for label, row in rows.items() if label != 'slow'),
                            rows['slow']['source_commit_at'])
        if os.environ.get('PREDICT_FIRST_WAVE_REPORT'):
            payload = json.dumps(dict(fixture='reconstructed_stage_load', outcomes=rows), default=str)
            print('FIRST_WAVE_TIMING ' + payload, flush=True)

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
        self.assertEqual(len([row for row in decisions_turn(self.connect) if row]), 2)
        collector = self.restart_collector()
        stage_pair(collector, claim, 'trade')
        await publish_turn(collector)
        with self.connect() as db:
            rows = {row['source_event_id']: row for row in committed_rows(db, campaign)}
            self.assertEqual((rows['failed-source']['state'], rows['failed-source']['reason']),
                             ('source_failure', 'source_http_503'))
            self.assertEqual((rows['late']['state'], rows['late']['reason']),
                             ('deadline_miss', 'official_evidence_not_available_by_deadline'))
            self.assertIsNone(rows['late']['shadow_id'])
            shadow, = db.execute('SELECT id FROM public.ev_experiment_depth_shadow').fetchall()
            self.assertEqual(paper_first_decisions.pending_first_decisions(db), [])
            with self.assertRaises(psycopg.DatabaseError), db.transaction():
                db.execute("UPDATE public.paper_first_decision SET state='trade' WHERE campaign_id=%s", (campaign,))
            with patch.object(paper_campaigns.queue, 'utc', return_value=target + timedelta(minutes=10)):
                run = paper_campaigns.tick(db)
            self.assertIsNotNone(run)
            replay = workspace.run_detail(db, run, export=True)
            recovered = next(game for game in replay['report']['games'] if game['game_id'] == claim['game_id'])
            self.assertEqual(recovered['native_depth_receipt_id'], shadow['id'])
            self.assertEqual(recovered['native_depth_status'], 'official_depth_replayed')
            self.assertEqual(len(replay['report']['portfolios']['best_venue']['tickets']), 1)
            decision_after_replay = next(row for row in committed_rows(db, campaign) if row['game_id'] == claim['game_id'])
            self.assertEqual(decision_after_replay['state'], 'deadline_miss')
            self.assertEqual(decision_after_replay['decided_at'], rows['late']['decided_at'])
