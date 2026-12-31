"""Disposable first-attempt ledger, real decision and execution workers, mocked GETs."""
import asyncio
from dataclasses import replace
from datetime import timedelta
from email.utils import format_datetime
from fractions import Fraction as F
from unittest.mock import patch

import httpx

from app.storage import paper_control
from app.collection import availability_worker as worker
from app.comparison import fee_mode
from app.research.workspace import SelectionError
from app.storage import availability, availability_checks, availability_jobs, verified_paper as paper
from app.storage.store import stamp
from integration_tests.test_availability_worker import lookup, now, response, transport
from tests.availability_fixture import legacy_control
from tests.latest_board_fixture import LatestBoardFixture
from tests.pregame_fixture import PregameFixture
from tests.test_availability_sportsbook import detection, fresh_page


def attempt(db):
    return db.execute('SELECT * FROM verified_paper_attempt').fetchone()


def payload(at, *, count=90, ticker='A', line='7.5'):
    frozen = detection(at)
    expiry = (at + timedelta(hours=2)).isoformat()
    frozen['fee_mode'] = fee_mode.state()
    frozen['book']['levels'][0]['quantity'] = str(count)
    frozen['row'].update(id=ticker, venue='kalshi', canonical_game_id='canonical',
        kickoff=expiry, calculation_until=expiry, family='total', side='over', line=line,
        revision=str(count), bet_id='selection', native_source='kalshi', period='full_game',
        game='New York at Boston', liquidity=dict(qualifies=True, size_status='full_size' if count >= 50
                                                else 'partial_size'))
    return frozen


def detect(db, *, count=90, ticker='A', line='7.5', recovery=False):
    at = now()
    frozen = payload(at, count=count, ticker=ticker, line=line)
    with db.transaction():
        availability.capture(db, availability.active_run(db), [frozen], at, recovering=recovery)


def book_response(request, bid='0.5000', quantity='90.00'):
    assert request.method == 'GET'
    if not request.url.path.endswith('/orderbooks'):
        return response(request)
    book = dict(no_dollars=[['0.1300', '2.00'], [bid, quantity]], yes_dollars=[['0.2800', '91.00']])
    payload = dict(orderbooks=[dict(ticker='KXNBATOTAL-TEST-HOME', orderbook_fp=book)])
    return httpx.Response(200, json=payload, headers={'Date': format_datetime(now(), usegmt=True)})


async def fresh(service, *, allowed, starts_at, **kwargs):
    assert not await allowed()
    sent = now()
    page = fresh_page(now(), kickoff=stamp(starts_at))
    return dict(request_id='one', credits=1), replace(page, request_started_at=sent.isoformat())


async def confirmed(db):
    detect(db)
    async with transport(book_response) as native:
        await worker.verify(db, native, availability_jobs.claim(db, 'kalshi'))
        assert not paper.claim(db, 'kalshi')
        with patch.object(worker.availability_sgo, 'fetch', fresh):
            await worker.verify_event(db, native, object(), availability_checks.claim_event(db))
    row = lookup(db, attempt(db)['observation_id'])
    assert row['disposition'] == 'confirmed', row['result'].get('reason')
    return row


class VerifiedPaper(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            db.execute('TRUNCATE availability_run CASCADE')
            self.run = legacy_control(db, 'start_paper', None)['run_id']

    async def test_exclusive_start_exact_first_and_recovery(self):
        with self.connect() as db:
            with self.assertRaises(SelectionError):
                legacy_control(db, 'start_paper', self.run)
            detect(db, count=1)
            detect(db, recovery=True)
            detect(db, count=120, ticker='replacement', line='15/2')
            rows = db.execute('SELECT * FROM availability_observation ORDER BY id').fetchall()
            assert [r['result']['reason'] for r in rows] == ['paper_partial','recovered_after_gap','paper_duplicate']
            paper.maintain(db)
            assert attempt(db)['status'] == 'abstained'
            assert attempt(db)['observation_id'] == rows[1]['id']
            assert not availability_checks.claim_event(db)
            assert not availability_jobs.claim(db, 'kalshi')
            assert not paper.claim(db, 'kalshi')
            paper_control.command(db, 'stop', self.run)
            legacy_control(db, 'start', self.run)
            detect(db)
            assert db.execute('SELECT count(*) AS n FROM verified_paper_attempt').fetchone()['n'] == 1
            assert availability_jobs.claim(db, 'kalshi')

    async def test_finishing_prior_attempt_cannot_discard_fresh_pick_in_same_publication(self):
        from app.storage.native_trading import PUBLICATION_LOCK

        with self.connect() as publisher, self.connect() as verifier:
            old = await confirmed(verifier)
            job = paper.claim(verifier, 'kalshi')
            publisher.execute('SELECT pg_advisory_lock(%s)', (PUBLICATION_LOCK,))
            with publisher.transaction():
                publisher.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
                assert attempt(publisher)['status'] == 'checking'
                async with transport(book_response) as native:
                    await worker._verify_one(verifier, native, job)
                finished = attempt(verifier)
                assert finished['status'] == 'filled' and finished['observation_id'] == old['id']
                assert attempt(publisher)['status'] == 'checking'
                at = now()
                # Same economic pick, new ticker, then an independent line.
                batch = [payload(at, ticker='replacement', line='15/2'), payload(at, ticker='fresh', line='9/2')]
                availability.guarded_capture(publisher, availability.capture, batch, at)
            assert not publisher.execute('SELECT reason FROM availability_gap').fetchall()
            prior, duplicate, fresh_pick = publisher.execute(
                'SELECT id,disposition,result FROM availability_observation ORDER BY id').fetchall()
            assert prior['id'] == old['id'] and duplicate['result']['reason'] == 'paper_duplicate'
            assert fresh_pick['disposition'] == 'pending'
            first, second = publisher.execute(
                'SELECT * FROM verified_paper_attempt ORDER BY observation_id').fetchall()
            assert first == finished
            assert second['observation_id'] == fresh_pick['id'] and second['status'] == 'waiting'
            assert availability_jobs.claim(publisher, 'kalshi')['id'] == fresh_pick['id']
            assert not availability_jobs.claim(publisher, 'kalshi')
            assert not paper.claim(publisher, 'kalshi')

    async def test_concurrent_first_admissions_still_have_one_winner(self):
        from integration_tests.test_availability_worker import insert

        # Bypass the normal publication fence to exercise the unique-key
        # backstop. Neither statement can see the other insert in its snapshot.
        with self.connect() as first, self.connect() as other:
            run = availability.active_run(first)
            original, competing = insert(first, self.run), insert(first, self.run)
            row = payload(now())['row']
            with first.transaction():
                assert paper.enroll(first, run, row, original) is None
                waiter = asyncio.create_task(asyncio.to_thread(paper.enroll, other, run, row, competing))
                async with asyncio.timeout(3):
                    while not first.execute('SELECT pg_blocking_pids(%s) AS blockers',
                                            (other.info.backend_pid,)).fetchone()['blockers']:
                        await asyncio.sleep(.01)
            assert await waiter == 'paper_duplicate'
            assert first.execute('SELECT observation_id FROM verified_paper_attempt').fetchall() == [
                dict(observation_id=original)]

    async def test_worker_rechecks_after_commit_once_and_freezes_the_actual_depth(self):
        calls = []

        def handler(request):
            calls.append(str(request.url))
            return book_response(request, '0.5200' if len(calls)>2 else '0.5000')

        with self.connect() as db, patch.object(worker.availability_sgo, 'fetch', fresh) as fetch:
            detect(db)
            detect(db, count=100)
            async with transport(handler) as native, asyncio.timeout(10):
                owner = worker.AvailabilityWorker(native, connector=self.connect, service=object())
                owner.start()
                try:
                    while not (trade := attempt(db))['finished_at']:
                        await asyncio.sleep(.02)
                finally:
                    await owner.close()
            assert trade['status'] == 'filled', trade['reason']
            assert len(set(calls)) == len(calls) == 4 and fetch
            row = lookup(db, trade['observation_id'])
            fill = trade['execution']
            assert row['persisted_at'] < trade['claimed_at'] <= stamp(fill['requests'][0]['requested_at'])
            assert stamp(fill['requests'][1]['received_at']) <= trade['finished_at'] < row['persisted_at']+availability.WINDOW
            assert F(row['result']['liquidity']['best_price']) == F('.50')
            assert F(fill['liquidity']['best_price']) == F('.48')
            assert F(fill['liquidity']['modeled_win_profit_usd']) >= 25
            assert fill['reference'] == row['result']['sportsbook']['reference']
            assert not paper.claim(db, 'kalshi') and not availability_checks.claim_event(db)
            paper_control.command(db, 'stop', self.run)
            assert attempt(db) == trade

    async def test_price_moved_is_unfilled_and_combined_pass_stays_immutable(self):
        with self.connect() as db:
            row = await confirmed(db)
            async with transport(lambda request: book_response(request, '0.4900')) as native:
                await worker._verify_one(db, native, paper.claim(db, 'kalshi'))
            assert attempt(db)['status'] == 'unfilled' and attempt(db)['reason'] == 'price_moved'
            assert lookup(db, row['id']) == row and not paper.claim(db, 'kalshi')

    async def test_stop_between_gets_keeps_one_receipt(self):
        with self.connect() as db:
            await confirmed(db)
            def handler(request):
                with self.connect() as other:
                    paper_control.command(other, 'stop', self.run)
                return book_response(request)
            async with transport(handler) as native:
                await worker._verify_one(db, native, paper.claim(db, 'kalshi'))
            assert attempt(db)['reason'] == 'owner_stop'
            assert len(attempt(db)['execution']['requests']) == 1

    async def test_lost_claim_is_never_replayed(self):
        with self.connect() as db:
            await confirmed(db)
            assert paper.claim(db, 'kalshi')
        with self.connect() as db:
            assert not paper.claim(db, 'kalshi')
            db.execute("UPDATE availability_observation SET deadline=clock_timestamp()")
            paper.maintain(db)
            assert attempt(db)['reason'] == 'execution_interrupted'
            assert not paper.claim(db, 'kalshi')

    async def test_rejected_game_between_confirmation_and_execution(self):
        with self.connect() as db:
            await confirmed(db)
            job = paper.claim(db, 'kalshi')
            event = job['original']['game_link']['sgo_event_id']
            health = dict(interrupted=False, through=None, rejected_events={})
            with patch.object(availability, 'health', return_value=(set(), {}, health)):
                barrier = dict(received_at=now().isoformat())
                health['rejected_events']['unrelated'] = barrier
                assert paper.allowed(db, job) is None
                health['rejected_events'][event] = barrier
                async with transport(lambda _: self.fail('unexpected call')) as native:
                    await worker._verify_one(db, native, job)
                assert attempt(db)['reason'] == 'reference_interrupted'
                assert not paper.claim(db, 'kalshi')

    async def test_pause_or_changed_fees_block_dispatch(self):
        with self.connect() as db:
            await confirmed(db)
            job = paper.claim(db, 'kalshi')
            with patch.object(availability, 'health', return_value=({'kalshi'}, {}, {})):
                assert paper.allowed(db, job) == 'source_paused'
            with patch.object(fee_mode, 'read', return_value=fee_mode.state(generation=2)):
                async with transport(lambda _: self.fail('unexpected call')) as native:
                    await worker._verify_one(db, native, job)
            assert attempt(db)['reason'] == 'fee_mode_changed'

    async def test_poly_post_decision_fill_and_regressing_source(self):
        from app.collection.native_trading_identity import native_event, record, link
        from app.collection.sportsgameodds_current_rows import event_record
        from app.normalization.college_registry import sgo_registry
        from tests.test_availability_poly import sample, level

        for regress in (False, True):
            with self.connect() as db:
                at = now()
                kickoff = at + timedelta(hours=2)
                receipt, wire, event = sample(family='total')
                venue = receipt['venue']
                market = event['markets'][0]
                receipt['contract']['starts_at'] = event['startTime'] = market['gameStartTime'] = kickoff.isoformat()
                receipt['contract']['signed_line'] = market['line'] = '7.5'
                receipt['contract']['settlement'].update(available=True, rule_id='fixture', overtime='included',
                                                         equality='not_possible')
                receipt['fee']['schedule_revision'] = 'fixture'
                receipt.update(received_at=at.isoformat(), source_at=at.isoformat(),
                               levels=[dict(price='.45', quantity='140')])
                game = native_event(venue, event['id'], 'NBA', kickoff, dict(home='NBA:BOS', away='NBA:NYK'),
                                    dict(home='Boston Celtics', away='New York Knicks'), proof={})
                rec = record(venue, game, receipt['market_id'], 'a', 'Long', 'total', 'over', '7.5',
                             settlement=receipt['contract']['settlement'])
                page = fresh_page(at, kickoff=kickoff)
                provider = event_record(page.events[0], page.receipt_sha256, page.received_at, sgo_registry())
                match = link(game, [dict(event=provider, canonical_game_id='canonical')])
                row = dict(id='A', bet_id='bet', league='NBA', native_source=venue, venue=venue, period='full_game',
                           canonical_game_id='canonical', kickoff=kickoff.isoformat(), calculation_until=kickoff.isoformat(),
                           family='total', side='over', line='7.5', revision='v1', posted=dict(native_price_probability='.45'),
                           liquidity=dict(qualifies=True, size_status='full_size'))
                frozen = dict(book=receipt, record=rec, row=row, game_link=match,
                              reference=dict(probability='.58'), fee_mode=fee_mode.state())
                with db.transaction():
                    availability.capture(db, availability.active_run(db), [frozen], at)
                calls = []
                def handler(request):
                    assert request.method == 'GET' and request.url.host == 'gateway.polymarket.us'
                    calls.append(str(request.url))
                    wire['bids'] = [level('0.4200', '30.0000')]
                    wire['offers'][0] = level('0.4500', '140.0000')
                    wire['transactTime'] = (at if regress and len(calls) > 2 else now()).isoformat()
                    payload = dict(marketData=wire) if request.url.path.endswith('/book') else dict(events=[event])
                    return httpx.Response(200, json=payload,
                        headers={'Date': format_datetime(now(), usegmt=True), 'CF-Cache-Status': 'MISS'})

                async with transport(handler) as native:
                    await worker.verify(db, native, availability_jobs.claim(db, venue))
                    with patch.object(worker.availability_sgo, 'fetch', fresh):
                        await worker.verify_event(db, native, object(), availability_checks.claim_event(db))
                    verdict = lookup(db, attempt(db)['observation_id'])
                    assert verdict['disposition'] == 'confirmed', verdict['result']['reason']
                    await worker._verify_one(db, native, paper.claim(db, venue))
                trade = attempt(db)
                if regress:
                    assert trade['status'] == 'abstained' and trade['reason'] == 'stale'
                else:
                    assert trade['status'] == 'filled', trade['reason']
                    assert F(trade['execution']['liquidity']['modeled_fee_usd']) > 0
                    assert F(trade['execution']['liquidity']['modeled_win_profit_usd']) >= 25
                    assert len(set(calls)) == 4
                db.execute('TRUNCATE availability_run CASCADE')
                legacy_control(db, 'start_paper', None)

    async def test_failed_decision_consumes_first_attempt(self):
        with self.connect() as db:
            detect(db)
            async with transport(lambda request: httpx.Response(429,headers={'Retry-After':'12'})) as native:
                await worker.verify(db, native, availability_jobs.claim(db, 'kalshi'))
                with patch.object(worker.availability_sgo, 'fetch', fresh):
                    await worker.verify_event(db, native, object(), availability_checks.claim_event(db))
            paper.maintain(db)
            assert attempt(db)['status'] == 'abstained' and attempt(db)['claimed_at'] is None
            detect(db, count=150)
            assert not paper.claim(db, 'kalshi') and not availability_jobs.claim(db, 'kalshi')
            assert not availability_checks.claim_event(db)

    async def test_expired_at_persistence_and_no_overwrite(self):
        with self.connect() as db:
            await confirmed(db)
            job = paper.claim(db, 'kalshi')
            def expired(request):
                if not request.url.path.endswith('/orderbooks'):
                    job['deadline'] = now()
                return book_response(request)
            async with transport(expired) as native:
                await worker._verify_one(db, native, job)
            first = attempt(db)
            assert first['status'] == 'abstained' and first['reason'] == 'execution_expired'
            paper.finish(db, job, {'reason':'replacement'}, [])
            assert attempt(db) == first

    async def test_live_privileges_and_visible_depth_shortage(self):
        from app.storage import database_roles

        with self.connect() as db:
            database_roles.enable(db)
            db.execute('SET ROLE predict_collector')
            await confirmed(db)
            async with transport(lambda request: book_response(request, quantity='2.00')) as native:
                await worker._verify_one(db, native, paper.claim(db, 'kalshi'))
            assert attempt(db)['reason'] == 'insufficient_depth'
            db.execute('SET ROLE predict_web')
            paper_control.command(db, 'stop', self.run)
            assert attempt(db)['status'] == 'unfilled'
            assert not db.execute("SELECT has_column_privilege('verified_paper_attempt', 'grade','UPDATE') ok").fetchone()['ok']


class PaperPublication(PregameFixture):
    async def test_shared_publication_reserves_both_venues_and_one_sportsbook_read(self):
        from app.storage import native_trading
        from integration_tests.test_availability_replay import START, K, P, image, ledger, when
        from integration_tests.test_f13_comparison import paired_page
        from tests.test_native_trading_sql import native_book

        with self.connect() as db:
            self.ingest(db, paired_page())
            _, seed = native_book(db, START)
            run = legacy_control(db, 'start_paper', None)['run_id']
            db.execute('UPDATE availability_run SET started_at=%s WHERE id=%s', (START, run))
            books = [image(seed, K, 1), image(seed, P, 1, quantity=80), image(seed, K, 2, quantity=100),
                     image(seed, P, 3, quantity=90), image(seed, K, 4, quantity=120)]
            assert native_trading.publish(db, dict(enumerate(books)), at=when(5))['published'] == 5
            rows = ledger(db)
            assert len(rows) == 5
            assert sorted((row['result'] or {}).get('reason','queued') for row in rows) == [
                'paper_duplicate', 'paper_duplicate', 'paper_partial', 'queued', 'queued']
            assert {r['venue'] for r in availability_checks.claim_event(db)} == {K,P}
            assert not availability_checks.claim_event(db)
            assert db.execute('SELECT count(*) n FROM verified_paper_attempt').fetchone()['n'] == 2
