"""Exercise the opt-in policy with real publication and isolated transports."""
from datetime import timedelta
from fractions import Fraction as F

from app.collection import availability_worker
from app.storage import availability, availability_jobs, main_sampler, market_opportunities, verified_paper
from tests.latest_board_fixture import LatestBoardFixture
from tests.main_first_fixture import now, publish, response, transport, verify


class MarketOpportunities(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            db.execute("""TRUNCATE availability_run, ev_experiment_game, native_trading_offer,
                native_trading_snapshot, current_event, sgo_quote_revision CASCADE""")

    def start(self, db):
        self.run = availability.control(db, 'start_markets', None)['run_id']
        assert market_opportunities.maintain(db)

    async def test_expired_at_start_can_receive_fresh_evidence_and_fill(self):
        with self.connect() as db:
            publish(db, alternate=False, at=now()-timedelta(seconds=31), expire=30)
            from io import BytesIO
            from app.research import availability_report
            from scripts.reconcile_market_opportunities import evaluate

            offer = db.execute('SELECT id FROM native_trading_offer').fetchone()['id']
            self.run = availability.control(db, 'start_markets', None)['run_id']
            packet = db.execute('SELECT id FROM market_delivery').fetchone()['id']
            expected = dict(offer_id=offer, cause=f'start:{packet}:0', terms='48', eligible=True,
                            expected_profit='2', debit='48', purchase_range=True)
            market_opportunities.maintain(db)
            revision, = db.execute('SELECT * FROM market_opportunity_revision').fetchall()
            assert revision['purchase_range'] and revision['status'] == 'checking'
            assert F(revision['original']['markets']['ev']) > 0
            for _ in range(2):
                main_sampler.sample(db, {})
                market_opportunities.maintain(db)
            assert db.execute('SELECT count(*) AS n FROM availability_observation').fetchone()['n'] == 1
            async with transport(response) as native:
                await verify(db, native)
                job = verified_paper.claim(db, 'kalshi')
                assert job, db.execute("SELECT disposition,result->>'reason' reason FROM availability_observation").fetchall()
                await availability_worker._verify_one(db, native, job)
            trade, = db.execute('SELECT * FROM verified_paper_attempt').fetchall()
            assert trade['status'] == 'filled', trade['reason']
            assert not verified_paper.claim(db,'kalshi')
            with db.transaction():
                cut = availability_report.read(db, run_id=self.run)['market_opportunities']['cut']
                snapshot = availability_report.snapshot(db, self.run, cut=cut)
            audit = evaluate(BytesIO(snapshot), dict(run_id=self.run, cut=cut, transitions=[expected]))
            assert not audit['missing'] and not audit['unsupported']
            assert all(m == dict(numerator=1, denominator=1) for m in audit['metrics'].values())

    async def test_earlier_full_view_packet_and_compact_packet_recover_together(self):
        from hashlib import sha256
        import zlib
        from app.storage import market_delivery
        from app.storage.store import encoded

        with self.connect() as db:
            publish(db, alternate=False)
            rid = availability.control(db, 'start_markets', None)['run_id']
            packet, = db.execute('SELECT * FROM market_delivery').fetchall()
            witness = market_delivery._unpack(packet)
            head, = witness['heads']
            row = db.execute('''SELECT payload->'row' AS original FROM native_trading_snapshot
                              WHERE id=%s''', (head['view']['revision'],)).fetchone()['original']
            assert head['view'] == {k: row[k] for k in ('id', 'revision', 'kickoff')}
            head['view'] = {k: v for k, v in row.items()
                            if k not in ('other_quotes', 'liquidity', 'display', 'calculation')}
            previous = zlib.compress(encoded(witness), level=1)
            db.execute('UPDATE market_delivery SET witness=%s,digest=%s WHERE id=%s',
                       (previous, sha256(previous).digest(), packet['id']))
            market_delivery.controls(db, now(), dict(paused_sources=['kalshi'], state='running',
                                                     global_stopped=False))
        with self.connect() as db:
            market_opportunities.maintain(db)
            assert not market_delivery.pending(db, rid) and not market_delivery.blocked(db, rid)
            revision, = db.execute('SELECT original,close_reason FROM market_opportunity_revision').fetchall()
            assert revision['original']['row']['revision'] == row['revision']
            assert revision['close_reason'] == 'source_paused'

    async def test_capture_checks_current_sql_and_disk_without_losing_board_or_prior_packet(self):
        from unittest.mock import patch
        from email.utils import format_datetime
        from app.collection import current_storage_policy as storage
        from app.collection.odds_http import BudgetStop
        from app.storage import market_delivery, native_trading

        def disk_guard(path, append_bytes=0):
            if append_bytes > 3 * 32 * storage.MIB:
                raise BudgetStop('current_observation_disk_free_floor')

        with self.connect() as db:
            publish(db, alternate=False)
            rid = availability.control(db, 'start_markets', None)['run_id']
            prior = db.execute('SELECT * FROM market_delivery').fetchall()
            assert len(prior) == 1
            head = db.execute('SELECT book,record,snapshot_id FROM native_trading_offer').fetchone()
            for guard, reason in [(patch.object(storage, 'SQL_BYTE_CAP', 1), 'delivery_ValueError'),
                                  (patch.object(storage, 'require_disk_space', disk_guard), 'delivery_BudgetStop'),
                                  (patch.object(market_delivery, 'PACKET_LIMIT', 1), 'delivery_record_capacity')]:
                with db.transaction(force_rollback=True), guard:
                    at = now()
                    changed = dict(head['book'], _record=head['record'], sequence=100,
                                   received_at=at.isoformat(), source_at=at.isoformat(),
                                   levels=[dict(price='.42', quantity='50')],
                                   receipts=[dict(status=200, received_at=at.isoformat(),
                                                  date=format_datetime(at, usegmt=True))])
                    assert native_trading.publish(db, {0: changed}, at=at)['published'] == 1
                    updated = db.execute('SELECT snapshot_id FROM native_trading_offer').fetchone()
                    assert updated['snapshot_id'] != head['snapshot_id']
                    assert db.execute('SELECT * FROM market_delivery').fetchall() == prior
                    assert db.execute('SELECT reason FROM market_delivery_gap WHERE run_id=%s',
                                      (rid,)).fetchone()['reason'] == reason
                    assert not availability_jobs.claim(db, 'kalshi')

    async def test_known_zero_and_negative_have_no_experiment_records(self):
        with self.connect() as db:
            publish(db, price='.50', alternate=False)
            self.start(db)
            main_sampler.sample(db,{})
            assert not db.execute('SELECT 1 FROM market_opportunity_revision').fetchone()
            assert not db.execute('SELECT 1 FROM availability_observation').fetchone()

    async def test_weak_positive_is_admitted_and_stop_interrupts_it(self):
        with self.connect() as db:
            publish(db, price='.49', alternate=False)
            self.start(db)
            row, = db.execute('SELECT * FROM market_opportunity_revision').fetchall()
            assert not row['purchase_range']
            assert row['status']=='checking'
            availability.control(db, 'stop', self.run)
            assert not availability_jobs.claim(db, 'kalshi')
            market_opportunities.maintain(db)
            assert db.execute('SELECT close_reason FROM market_opportunity_revision').fetchone()['close_reason']=='stopped'

    async def test_cross_venue_comparison_and_changed_depth_at_execution(self):
        from integration_tests.test_main_contention import add_poly, sports
        from tests.test_availability_poly import level
        import httpx

        with self.connect() as db:
            kickoff = publish(db, alternate=False)
            handler = add_poly(db, kickoff)
            executing = False

            def route(request):
                result = handler(request)
                if executing and request.url.path.endswith('/book'):
                    payload = result.json()
                    payload['marketData']['offers'] = [level('0.4400', '1.00'), level('0.5000', '100.00')]
                    return httpx.Response(200, json=payload, headers=result.headers)
                return result

            self.start(db)
            async with transport(route) as native:
                await sports(db, native)
                for venue in ('polymarket_us', 'kalshi'):
                    assert not verified_paper.claim(db, 'polymarket_us')
                    await availability_worker.verify(db, native, availability_jobs.claim(db, venue))
                winner = verified_paper.claim(db, 'polymarket_us')
                assert winner
                executing = True
                await availability_worker._verify_one(db, native, winner)
            trade, = db.execute('SELECT status,reason FROM verified_paper_attempt').fetchall()
            assert trade == dict(status='unfilled', reason='insufficient_depth')
            assert not verified_paper.claim(db, 'kalshi')

    async def test_recovered_headroom_uses_complete_comparison_without_a_fixed_member_cap(self):
        with self.connect() as db:
            publish(db, alternates=16)
            availability.control(db, 'start_markets', None)
            market_opportunities.maintain(db, {'kalshi': {'requests': 3}})
            assert not db.execute('SELECT 1 FROM availability_observation').fetchone()
            revisions = db.execute('SELECT status FROM market_opportunity_revision').fetchall()
            assert len(revisions) == 17 and all(r['status']=='provider_budget' for r in revisions)
            market_opportunities.maintain(db, {'kalshi': {'requests': 40, 'service': .05}})
            groups, = db.execute('SELECT count(*) n FROM availability_observation GROUP BY episode').fetchall()
            assert groups['n'] == 17
            assert db.execute('SELECT count(DISTINCT committed_at) n FROM availability_observation').fetchone()['n'] == 1

    async def test_consecutive_improvements_can_reach_a_fifth_comparison(self):
        from integration_tests.test_main_contention import add_poly
        from app.storage import main_decisions

        with self.connect() as db:
            kickoff = publish(db, alternate=False, price='.55')
            self.start(db)
            for i, price in enumerate(('.4600','.4500','.4400','.4300','.4200'), 1):
                add_poly(db, kickoff, price=price, sequence=123+i)
                market_opportunities.maintain(db)
                assert db.execute("SELECT count(*) AS n FROM availability_observation").fetchone()['n'] == i
                db.execute("""UPDATE availability_observation SET disposition='inconclusive',
                    persisted_at=clock_timestamp(),result='{"reason":"provider_unavailable"}'
                    WHERE disposition='pending'""")
                main_decisions.resolve(db)
                market_opportunities.maintain(db)
            game, = db.execute('SELECT attempts FROM main_paper_game').fetchall()
            assert game['attempts'] == 5
            assert db.execute('SELECT count(DISTINCT opportunity_id) n FROM market_opportunity_revision').fetchone()['n'] == 1

    async def test_below_threshold_is_an_economic_outcome(self):
        import httpx

        def weaker(request):
            result = response(request)
            if request.url.path.endswith('/orderbooks'):
                data = result.json()
                data['orderbooks'][0]['orderbook_fp']['no_dollars'][0][0] = '0.5100'
                return httpx.Response(200, json=data, headers=result.headers)
            return result

        with self.connect() as db:
            publish(db, price='.49', alternate=False)
            self.start(db)
            async with transport(weaker) as native:
                await verify(db, native)
            saved, = db.execute('SELECT disposition FROM availability_observation').fetchall()
            assert saved['disposition'] == 'edge_below_threshold'
            assert not verified_paper.claim(db, 'kalshi')
            assert db.execute('SELECT 1 FROM market_opportunity_revision WHERE closed_at IS NULL').fetchone()

    async def test_complete_discovery_but_only_five_percent_actionable_coverage(self):
        from io import BytesIO
        from app.research import availability_report
        from tests.main_first_fixture import fresh
        from app.storage import availability_checks
        from unittest.mock import patch
        from scripts.reconcile_market_opportunities import evaluate

        with self.connect() as db:
            publish(db, price='.48', alternates=19)
            # Compute expectations from the authored exchange slate and both
            # sides of the synthetic source prices before the consumer runs.
            offers = db.execute("""SELECT id,record#>>'{selection,signed_line}' line
                FROM native_trading_offer ORDER BY canonical_game_id,id""").fetchall()
            assert len(offers) == 20
            run = availability.control(db, 'start_markets', None)['run_id']
            packet, = db.execute('SELECT id FROM market_delivery').fetchall()
            expected = []
            for i, offer in enumerate(offers):
                p = F(1,2) if F(offer['line']) == F('7.5') else F(6,11) / (F(6,11) + F(10,21))
                expected.append(dict(offer_id=offer['id'], cause=f"start:{packet['id']}:{i}",
                                     eligible=True, terms='48', expected_profit=str(p-F('.48')),
                                     debit='.48', purchase_range=True))
            market_opportunities.maintain(db)
            async with transport(response) as native:
                group = availability_checks.claim_event(db)
                with patch.object(availability_worker.availability_sgo, 'fetch', fresh):
                    await availability_worker.verify_event(db, native, object(), group)
                await availability_worker.verify(db, native, availability_jobs.claim(db, 'kalshi'))
            availability.control(db, 'stop', run)
            market_opportunities.maintain(db)
            with db.transaction():
                report = availability_report.read(db, run_id=run)['market_opportunities']
                assert report['metrics']['purchase_range_verification_coverage'] == dict(numerator=1, denominator=20)
                snapshot = availability_report.snapshot(db, run, cut=report['cut'])
            audit = evaluate(BytesIO(snapshot), dict(run_id=run, cut=report['cut'], transitions=expected))
            assert not audit['missing'] and not audit['unsupported']
            assert audit['metrics']['discovery_completeness'] == dict(numerator=20, denominator=20)
            group, = audit['by_game_venue']
            assert group['game'] and group['venue'] == 'kalshi'
            assert group['metrics'] == audit['metrics']
