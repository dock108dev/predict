"""Race independent connections against two real venue adapters on disposable SQL."""
import asyncio
from datetime import timedelta
from email.utils import format_datetime
from unittest.mock import patch

import httpx
from psycopg.errors import UniqueViolation

from app.storage import paper_control
from app.collection import availability_worker as worker
from app.collection.native_trading_identity import record
from app.comparison import availability_result
from app.storage import availability_checks as checks, availability_jobs as jobs
from app.storage import main_decisions, main_sampler, native_trading, verified_paper as paper
from integration_tests.test_availability_worker import now, transport
from tests.availability_fixture import legacy_control
from tests.latest_board_fixture import LatestBoardFixture
from tests.main_first_fixture import fresh, publish, response, verify
from tests.test_availability_poly import level, sample

K, P = 'kalshi', 'polymarket_us'


def add_poly(db, kickoff, price='0.4400', sequence=123, *, age=0):
    """Another venue, same canonical basketball total. Retain the public book and listing separately."""
    initial, book, event = sample(family='total')
    at = now()-timedelta(seconds=age)
    market = event['markets'][0]
    initial['contract']['starts_at'] = event['startTime'] = market['gameStartTime'] = kickoff.isoformat()
    initial['contract']['signed_line'] = market['line'] = '7.5'
    rules = initial['contract']['settlement']
    rules.update(available=True, rule_id='fixture', overtime='included', equality='not_possible')
    initial['fee']['schedule_revision'] = 'fixture'
    source = db.execute("SELECT record->'event' e FROM native_trading_offer WHERE venue='kalshi'").fetchone()['e']
    source.update(provider=P,id=event['id'],occurrence_id=event['id'])
    selected = record(P,source,initial['market_id'],'a','Long','total','over','7.5',settlement=rules)
    initial.pop('book_confirmation')
    initial.update(_record=selected, sequence=sequence, levels=[dict(price=price, quantity='50')], complete=True,
                   received_at=at.isoformat(),source_at=at.isoformat(),
                   valid_until=(at+timedelta(seconds=30)).isoformat(),
                   receipts=[dict(status=200,received_at=at.isoformat(),date=format_datetime(at,usegmt=True))])
    assert native_trading.publish(db, {'pm':initial}, at=now() if age else at)['published'] == 1
    book.update(offers=[level(price,'50.00')],bids=[level('0.4000','50.00')])

    def handler(request):
        if request.url.host == 'external-api.kalshi.com':
            return response(request)
        assert request.method == 'GET' and request.url.host == 'gateway.polymarket.us'
        book['transactTime'] = now().isoformat()
        payload = dict(marketData=book) if request.url.path.endswith('/book') else dict(events=[event])
        return httpx.Response(200, json=payload,
                              headers={'Date':format_datetime(now(),usegmt=True),'CF-Cache-Status':'MISS'})

    return handler


def count(db):
    return db.execute('SELECT count(*) n FROM availability_observation').fetchone()['n']


async def sports(db, native):
    group = checks.claim_event(db)
    assert len(group) == 2
    with patch.object(worker.availability_sgo, 'fetch', fresh):
        await worker.verify_event(db, native, object(), group)


class MainContention(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            db.execute('''TRUNCATE availability_run,native_trading_offer,native_trading_snapshot,
                          current_event,sgo_quote_revision CASCADE''')
            self.run = legacy_control(db, 'start_main', None)['run_id']
            self.kickoff = publish(db, alternate=False)
            self.game = db.execute('SELECT canonical_game_id g FROM native_trading_offer').fetchone()['g']

    async def race(self, operation, *venues):
        def call(venue):
            with self.connect() as db:
                return operation(db,venue)
        return await asyncio.gather(*(asyncio.to_thread(call,v) for v in venues))

    async def test_two_venues_faster_lower_ev_cannot_win(self):
        with self.connect() as db:
            handler = add_poly(db,self.kickoff)
            await self.race(lambda conn,_: main_sampler.sample(conn,{}),K,P)
            assert count(db) == 2
            assert db.execute('SELECT count(DISTINCT episode) n FROM availability_observation').fetchone()['n'] == 1
            async with transport(handler) as native:
                await sports(db,native)
                await worker.verify(db,native,jobs.claim(db,K))
                assert not paper.claim(db,K)
                await worker.verify(db,native,jobs.claim(db,P))
                jobs_claimed = [j for j in await self.race(paper.claim,K,P,K,P) if j]
                assert [j['venue'] for j in jobs_claimed] == [P], db.execute(
                    "SELECT venue,disposition,result->>'reason' reason FROM availability_observation").fetchall()
                winner, = jobs_claimed
                decision = winner['result']['decision']
                assert len(decision['candidates']) == 2
                await worker._verify_one(db,native,winner)
            saved = db.execute('SELECT * FROM verified_paper_attempt').fetchall()
            assert [r['status'] for r in saved] == ['filled'], saved[0]['reason']
            # A duplicate execution, worker restart and changed offer cannot reopen the game.
            paper.finish(db,winner,availability_result.unknown('timeout'),[])
            add_poly(db,self.kickoff,price='0.4300',sequence=124)
            main_sampler.sample(db,{})
            main_decisions.resolve(db)
            assert count(db) == 2
            assert db.execute('SELECT * FROM verified_paper_attempt').fetchall() == saved
            # Even a bypass of the admission code fails at the durable uniqueness constraint.
            with self.assertRaises(UniqueViolation):
                db.execute("""INSERT INTO verified_paper_attempt(observation_id,run_id,pick,main_game)
                    SELECT id,run_id,'other',%s FROM availability_observation WHERE venue='kalshi'""",(self.game,))

    async def test_market_admission_shares_one_schedule_and_execution_rechecks_peer_timer(self):
        from app.comparison import fee_mode
        from app.storage import market_opportunities

        with self.connect() as db:
            handler = add_poly(db, self.kickoff)
            paper_control.command(db, 'stop', self.run)
            legacy_control(db, 'start_markets', self.run)
            with patch.object(native_trading, 'anchors', wraps=native_trading.anchors) as schedules:
                market_opportunities.maintain(db)
                assert count(db) == 2
                assert schedules.call_count == 1
            async with transport(handler) as native:
                await sports(db, native)
                for venue in (K, P):
                    await worker.verify(db, native, jobs.claim(db, venue))
            winner = paper.claim(db, P)
            assert winner
            with patch.object(native_trading, 'anchors', wraps=native_trading.anchors) as schedules, \
                    patch.object(fee_mode, 'read', wraps=fee_mode.read) as fees:
                assert paper.allowed(db, winner) is None
                assert schedules.call_count == fees.call_count == 1
            # A newly due boundary on just the losing venue invalidates the
            # frozen comparison even while the selected offer stays open.
            db.execute("UPDATE market_delivery_timer SET due_at=clock_timestamp() WHERE venue=%s", (K,))
            with db.transaction():
                assert paper.allowed(db, winner, saving=True) == 'comparison_changed'

    async def test_incomplete_main_blocks_any_response_order(self):
        with self.connect() as db:
            handler = add_poly(db,self.kickoff)
            main_sampler.sample(db,{})
            async with transport(handler) as native:
                await sports(db,native)
                await worker.verify(db,native,jobs.claim(db,P))
                assert not paper.claim(db,P)
                late = jobs.claim(db,K)
                jobs.interrupt(db,late,[],None)
                main_decisions.resolve(db)
                assert not paper.claim(db,P)
                rows = db.execute('SELECT * FROM availability_observation ORDER BY id').fetchall()
                for order in [rows,rows[::-1]]:
                    decision = main_decisions.comparison(order)
                    assert not decision['winner'] and decision['reason'] == 'comparison_incomplete'
                # A delayed successful response preserves evidence but cannot change the verdict.
                checks.save(db,late,'exchange',dict(requests=[],disposition='confirmed'))
                main_decisions.resolve(db)
                assert db.execute('SELECT status,reason FROM verified_paper_attempt').fetchall() == [
                    dict(status='abstained',reason='comparison_incomplete')]

    async def test_markets_oversized_checks_preserve_dispatch_and_stop(self):
        from app.storage import main_measurements, market_opportunities

        with self.connect() as db:
            prior = self.run
            for first, oversized, stop in [('exchange', 'sportsbook', False),
                                            ('sportsbook', 'exchange', False),
                                            ('exchange', 'sportsbook', True),
                                            ('sportsbook', 'sportsbook', False)]:
                paper_control.command(db, 'stop', prior)
                prior = legacy_control(db, 'start_markets', prior)['run_id']
                market_opportunities.maintain(db)
                job = jobs.claim(db, K)
                sports_job, = checks.claim_event(db)
                sent = now().isoformat()
                values = dict(
                    exchange=dict(availability_result.unknown('timeout'), sent_at=sent,
                                  requests=[dict(receipt_id='native', requested_at=sent, endpoint='book')]),
                    sportsbook=dict(status='unverified', reason='timeout', request_id='paid',
                                    requested_at=sent, credits=1))
                values[oversized]['payload'] = 'x' * main_measurements.RESULT_LIMIT
                second = 'sportsbook' if first == 'exchange' else 'exchange'
                claims = dict(exchange=job, sportsbook=sports_job)
                checks.save(db, claims[first], first, values[first])
                if stop:
                    paper_control.command(db, 'stop', prior)
                checks.save(db, claims[second], second, values[second])
                row = db.execute('SELECT disposition,result FROM availability_observation WHERE id=%s',
                                 (job['id'],)).fetchone()
                result = row['result']
                assert row['disposition'] == ('stopped' if stop else 'inconclusive')
                assert result['reason'] == ('owner_stop' if stop else 'verification_capacity')
                assert result['exchange']['sent_at'] == result['sportsbook']['requested_at'] == sent
                assert result['requests'][0]['receipt_id'] == 'native'
                assert result['sportsbook']['request_id'] == 'paid' and result['sportsbook']['credits'] == 1
                assert 'payload' not in result[oversized]
                assert not paper.claim(db, K)
                if stop:
                    prior = legacy_control(db, 'start_main', prior)['run_id']

    async def test_lost_claim_reconciles_before_cooldown_and_changed_retry(self):
        with self.connect() as db:
            main_sampler.sample(db,{})
            async with transport(response) as native:
                await verify(db,native)
            lost = paper.claim(db,K)
            assert lost
        with self.connect() as db:
            assert not paper.claim(db,K)
            main_sampler.sample(db,{})
            assert count(db) == 1
            db.execute('UPDATE availability_observation SET deadline=clock_timestamp()')
            paper.maintain(db)
            assert db.execute('SELECT reason FROM verified_paper_attempt').fetchone()['reason'] == 'execution_interrupted'
            # Old response cannot settle even if the job claims an unexpired clock.
            paper.finish(db,lost,dict(disposition='confirmed',reason='confirmed'),[])
            assert db.execute('SELECT status FROM verified_paper_attempt').fetchone()['status'] == 'abstained'
            db.execute("UPDATE verified_paper_attempt SET finished_at=clock_timestamp()-interval '11 seconds'")
            main_sampler.sample(db,{})
            assert count(db) == 1
            db.execute("UPDATE verified_paper_attempt SET finished_at=clock_timestamp()")
            add_poly(db,self.kickoff)
            main_sampler.sample(db,{})
            assert count(db) == 1
            db.execute("UPDATE verified_paper_attempt SET finished_at=clock_timestamp()-interval '11 seconds'")
            main_sampler.sample(db,{})
            assert jobs.claim(db,P)
            assert not jobs.claim(db,K)
            from app.storage.main_measurements import report
            game, = report(db, self.run)['games']
            assert game['attempts'] == count(db) == 2
            for reason in ('comparison_pending', 'comparison_unchanged', 'comparison_cooldown'):
                assert game['reasons'][reason] == 1

    async def test_earlier_exchange_expiry_at_save_cannot_exclude_a_competitor(self):
        with self.connect() as db:
            main_sampler.sample(db,{})
            verdict = checks._verdict

            def expired(job, evidence, at, reason):
                result = verdict(job, evidence, at, reason)
                assert result['disposition'] == 'confirmed'
                evidence['exchange']['book']['terms_valid_until'] = now().isoformat()
                return dict(result, disposition='price_moved')

            with patch.object(checks, '_verdict', expired):
                async with transport(response) as native:
                    await verify(db,native)
            row = db.execute('SELECT disposition,result FROM availability_observation').fetchone()
            assert row['disposition'] == 'inconclusive' and row['result']['reason'] == 'stale'
            assert all(row['result'][leg]['timely'] for leg in ('exchange', 'sportsbook'))
            assert not paper.claim(db,K)

    async def test_terms_expiring_between_execution_price_and_save_block_fill(self):
        with self.connect() as db:
            main_sampler.sample(db,{})
            async with transport(response) as native:
                await verify(db,native)
                job = paper.claim(db,K)
                finish = paper.finish

                def expired(conn, claim, result, requests):
                    assert result['disposition'] == 'confirmed'
                    # A shorter independent fee clock has crossed while waiting to persist.
                    result['book']['fee_valid_until'] = now().isoformat()
                    finish(conn, claim, result, requests)

                with patch.object(paper, 'finish', expired):
                    await worker._verify_one(db,native,job)
            attempt = db.execute('SELECT status,reason,execution FROM verified_paper_attempt').fetchone()
            assert (attempt['status'], attempt['reason']) == ('abstained', 'execution_expired')
            assert len(attempt['execution']['requests']) == 2
            assert not paper.claim(db,K)

    async def test_stop_during_execution_and_no_revival_after_restart(self):
        with self.connect() as db:
            main_sampler.sample(db,{})
            async with transport(response) as native:
                await verify(db,native)
            job = paper.claim(db,K)
            def stop(request):
                with self.connect() as other:
                    paper_control.command(other, 'stop', self.run)
                    legacy_control(other,'start_main',self.run)
                return response(request)
            async with transport(stop) as native:
                await worker._verify_one(db,native,job)
            result = db.execute('SELECT * FROM verified_paper_attempt').fetchone()
            assert result['reason'] == 'owner_stop' and result['status'] == 'abstained'
            assert len(result['execution']['requests']) == 1
            assert not paper.claim(db,K)

    async def test_recover_if_last_verifier_dies_before_resolution(self):
        with self.connect() as db:
            main_sampler.sample(db,{})
            async with transport(response) as native:
                with patch.object(main_decisions,'resolve',side_effect=RuntimeError('exit after check commit')):
                    with self.assertRaisesRegex(RuntimeError,'exit after check commit'):
                        await verify(db,native)
            assert not paper.claim(db,K)
            assert not jobs.claim(db,K) and not checks.claim_event(db)
        await self.race(lambda conn,_: main_decisions.resolve(conn),K,P)
        with self.connect() as db:
            job = paper.claim(db,K)
            assert job and not paper.claim(db,K)
            async with transport(response) as native:
                await worker._verify_one(db,native,job)
            assert db.execute('SELECT status FROM verified_paper_attempt').fetchall() == [dict(status='filled')]

    async def test_durable_close_precedes_claimed_worker_clock(self):
        with self.connect() as db:
            main_sampler.sample(db,{})
            async with transport(response) as native:
                with patch.object(worker.availability_sgo,'fetch',fresh):
                    await worker.verify_event(db,native,object(),checks.claim_event(db))
                job = jobs.claim(db,K)
                # Simulate a worker still holding its original claim when the
                # persisted deadline is already behind the database clock.
                db.execute('UPDATE availability_observation SET deadline=clock_timestamp()')
                await worker.verify(db,native,job)
            row = db.execute('SELECT disposition,result FROM availability_observation').fetchone()
            assert row['disposition'] == 'late'
            assert not row['result']['timely']
            assert row['result']['reason'] == 'observation_expired'
            assert row['result']['exchange']['timely'] and row['result']['sportsbook']['timely']
            assert row['result']['decision']['reason'] == 'comparison_incomplete'
            assert not paper.claim(db,K)

    async def test_changed_retry_includes_previously_verified_runner_up(self):
        with self.connect() as db:
            handler = add_poly(db,self.kickoff)
            main_sampler.sample(db,{})
            async with transport(handler) as native:
                await sports(db,native)
                for venue in [K,P]:
                    await worker.verify(db,native,jobs.claim(db,venue))
                job = paper.claim(db,P)
                paper.finish(db,job,dict(disposition='price_moved',reason='price_moved'),[])
            db.execute("UPDATE verified_paper_attempt SET finished_at=clock_timestamp()-interval '11 seconds'")
            # Losing the ranking is not a failed verification. Both venues
            # remain eligible for a fresh comparison when the winner changes.
            add_poly(db,self.kickoff,price='0.4300',sequence=124)
            main_sampler.sample(db,{})
            assert count(db) == 4
            assert jobs.claim(db,K) and jobs.claim(db,P)
