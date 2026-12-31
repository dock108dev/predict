"""Exercise the opt-in policy with real publication and isolated transports."""
from datetime import timedelta
from fractions import Fraction as F

from app.storage import paper_control
from app.collection import availability_worker
from app.storage import availability, availability_jobs, main_sampler, market_opportunities, verified_paper
from tests.availability_fixture import legacy_control
from tests.latest_board_fixture import LatestBoardFixture
from tests.main_first_fixture import now, publish, response, transport, verify


class MarketOpportunities(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            db.execute("""TRUNCATE availability_run, paper_rule, ev_experiment_game, native_trading_offer,
                native_trading_snapshot, current_event, sgo_quote_revision CASCADE""")

    def start(self, db):
        self.run = legacy_control(db, 'start_markets', None)['run_id']
        assert market_opportunities.maintain(db)

    async def test_expired_at_start_can_receive_fresh_evidence_and_fill(self):
        with self.connect() as db:
            publish(db, alternate=False, at=now()-timedelta(seconds=31), expire=30)
            from io import BytesIO
            from app.research import availability_report
            from scripts.reconcile_market_opportunities import evaluate

            offer = db.execute('SELECT id FROM native_trading_offer').fetchone()['id']
            self.run = legacy_control(db, 'start_markets', None)['run_id']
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
            rid = legacy_control(db, 'start_markets', None)['run_id']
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
            rid = legacy_control(db, 'start_markets', None)['run_id']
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
            paper_control.command(db, 'stop', self.run)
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
            legacy_control(db, 'start_markets', None)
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
            run = legacy_control(db, 'start_markets', None)['run_id']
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
            paper_control.command(db, 'stop', run)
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

    async def test_improvement_waits_for_ordinary_then_checks_once(self):
        import asyncio
        from dataclasses import replace
        from email.utils import format_datetime
        from unittest.mock import patch
        import httpx
        from app.collection.current_policy import DEFAULT
        from app.research import availability_report
        from app.storage import native_trading
        from app.storage.store import stamp
        from tests.main_first_fixture import fresh

        calls = []
        def route(request):
            if request.url.host == 'example.invalid':
                calls.append('ordinary')
                return httpx.Response(200, json={})
            calls.append('study')
            reply = response(request)
            if len(calls) == 1:
                data = reply.json()
                data['orderbooks'][0]['orderbook_fp']['no_dollars'][0][0] = '0.5100'
                return httpx.Response(200, json=data, headers=reply.headers)
            return reply

        async def reference(*args, **kwargs):
            proof, page = await fresh(*args, **kwargs)
            return dict(proof, request_id=page.request_started_at), replace(page, attempt_id=page.request_started_at)

        with self.connect() as db:
            publish(db, price='.49', alternate=False)
            self.start(db)
            head = db.execute('SELECT book,record FROM native_trading_offer').fetchone()

            def change(seq):
                at = now()
                book = dict(head['book'], _record=head['record'], sequence=seq, received_at=at.isoformat(),
                            source_at=at.isoformat(), levels=[dict(price='.48', quantity='50')],
                            receipts=[dict(status=200, received_at=at.isoformat(), date=format_datetime(at,usegmt=True))])
                assert native_trading.publish(db, {0:book}, at=at)['published'] == 1
                return at

            def ledger():
                with db.transaction():
                    return availability_report.read(db, run_id=self.run)['market_opportunities']

            async def service():
                from app.storage import availability_checks
                group = availability_checks.claim_event(db)
                if group:
                    with patch.object(availability_worker.availability_sgo, 'fetch', reference):
                        await availability_worker.verify_event(db, native, object(), group)
                    await availability_worker.verify(db, native, availability_jobs.claim(db, 'kalshi'))

            async def exercise():
                await service()
                assert ledger()['counts']['skipped'] == 1
                at = change(200)
                published = now()
                market_opportunities.maintain(db, {'kalshi': {'service': 3}})
                blocked = ledger()
                # A real ordinary request queues behind occupied transport slots.
                gate = native.semaphores['kalshi']
                for _ in range(native.concurrency):
                    await gate.acquire()
                deadline = now()+timedelta(seconds=6)
                probe = asyncio.create_task(native._read('kalshi','https://example.invalid/orderbooks',deadline))
                try:
                    await asyncio.sleep(0)
                    assert native.attempts
                    market_opportunities.maintain(db, availability_worker.capacity_snapshot(native))
                    await service()
                    queued = ledger()
                finally:
                    for _ in range(native.concurrency):
                        gate.release()
                    _, evidence, reason = await probe
                    assert not reason and stamp(evidence['received_at']) < deadline
                market_opportunities.maintain(db, availability_worker.capacity_snapshot(native))
                await service()
                job = verified_paper.claim(db,'kalshi')
                if job:
                    await availability_worker._verify_one(db, native, job)
                checked = ledger()
                change(201)
                market_opportunities.maintain(db, availability_worker.capacity_snapshot(native))
                result = ledger()
                last = checked['rows'][0]['revisions'][-1]['attempts'][-1]
                print('improvement', checked['metrics'], calls, queued['rows'][0]['reason'],
                      'ordinary margin', (deadline-stamp(evidence['received_at'])).total_seconds(),
                      'publication', (published-at).total_seconds(),
                      'wait', (stamp(last['committed_at'])-published).total_seconds(),
                      {k:last[k] for k in ('committed_at','exchange_sent_at','sportsbook_requested_at',
                       'exchange_response_at','sportsbook_received_at','persisted_at','paper_finished_at')})
                assert queued['counts']['attempts'] == 1
                assert blocked['range_uncovered_reasons'] == {'verification_capacity': 1}
                assert queued['range_uncovered_reasons'] == {'ordinary_collection_due': 1}
                assert result['range_uncovered_reasons'] == {}
                assert result['counts']['range_covered'] == result['counts']['filled'] == 1
                assert result['counts']['attempts'] == result['counts']['revisions'] == 2
                assert result['counts']['sportsbook_requests'] == 2
                assert calls == ['study']*2 + ['ordinary'] + ['study']*4

            async with transport(route) as native:
                await native.dashboard_call(exercise(), DEFAULT)

    async def test_expiry_and_exact_pair_failures_survive_reporting_and_export(self):
        import csv
        from dataclasses import replace
        from io import BytesIO, StringIO
        from unittest.mock import patch
        from zipfile import ZipFile
        from app.research import availability_report
        from app.storage import availability_checks as checks
        from integration_tests.test_main_contention import K, P, add_poly
        from tests.main_first_fixture import fresh

        with self.connect() as db:
            kickoff = publish(db, alternate=False, at=now()-timedelta(seconds=31), expire=30)
            handler = add_poly(db, kickoff, age=31)
            prior = None
            for fault, venue in [('receipt', K), ('save', P), ('pair', K), ('execution', P), ('capacity', P), ('fresh', P)]:
                with self.subTest(fault=fault, venue=venue):
                    run = legacy_control(db,'start_markets',prior)['run_id']
                    market_opportunities.maintain(db)
                    executing = False

                    def route(request):
                        reply = handler(request)
                        if (request.url.host=='external-api.kalshi.com') == (venue==K) and (
                                fault=='receipt' or executing):
                            reply.headers['Age'] = '31'
                        return reply

                    async def reference(*args, **kwargs):
                        proof, page = await fresh(*args, **kwargs)
                        if fault == 'pair':
                            page = replace(page, quotes=tuple(q for q in page.quotes if q['side']!='under'))
                        return proof, page

                    verdict = checks._verdict
                    def expire(job, evidence, at, reason):
                        result = verdict(job,evidence,at,reason)
                        if fault=='save' and job['venue']==venue:
                            assert result['disposition']=='confirmed'
                            evidence['exchange']['book']['terms_valid_until'] = now().isoformat()
                        return result

                    async with transport(route) as native:
                        with patch.object(availability_worker.availability_sgo,'fetch',reference), patch.object(
                                checks,'_verdict',expire):
                            await availability_worker.verify_event(db,native,object(),checks.claim_event(db))
                            for source in (K,P):
                                await availability_worker.verify(db,native,availability_jobs.claim(db,source))
                        if fault in ('execution', 'capacity', 'fresh'):
                            # The higher EV PMUS offer wins when both checks pass.
                            job = verified_paper.claim(db,P)
                            assert job
                            executing = fault=='execution'
                            finish = verified_paper.finish
                            def persist(conn, claim, result, requests):
                                if fault=='capacity':
                                    assert result['disposition']=='confirmed'
                                    result['payload'] = 'x' * 65536
                                finish(conn, claim, result, requests)
                            with patch.object(verified_paper, 'finish', persist):
                                await availability_worker._verify_one(db,native,job)
                    with db.transaction():
                        report = availability_report.read(db,run_id=run)
                        ledger = report['market_opportunities']
                        snapshot = availability_report.snapshot(db,run,cut=ledger['cut'])
                    stats = report['exchange_traffic'][venue]
                    with ZipFile(BytesIO(snapshot)) as archive:
                        rows = list(csv.DictReader(StringIO(archive.read('opportunities.csv').decode())))
                    row, = [r for r in rows if r['venue']==venue]
                    assert ledger['counts']['both']==2 and ledger['counts']['sportsbook_requests']==1
                    assert row['sportsbook_requested_at'] and row['exchange_sent_at']
                    if fault=='fresh':
                        assert row['paper_status']=='filled' and not stats['stale']
                    elif fault=='pair':
                        assert all(r['sportsbook_reason']=='reference_exact_pair_unavailable' for r in rows)
                        assert stats['stale']==0
                    elif fault=='capacity':
                        assert row['execution_reason']=='execution_capacity' and row['execution_requested_at']
                        assert row['paper_status']=='abstained'
                    elif fault=='execution':
                        assert row['execution_reason']==row['execution_cause']=='stale'
                        assert row['execution_requested_at'] and row['paper_status']=='abstained'
                        assert stats['stale']==stats['execution_stale']==1 and not stats['verification_stale']
                    else:
                        assert row['reason']==row['verification_cause']=='stale'
                        assert row['exchange_reason']==('confirmed' if fault=='save' else 'stale')
                        assert row['disposition']=='inconclusive'
                        assert stats['stale']==stats['verification_stale']==1 and not stats['execution_stale']
                    assert ledger['counts']['selected']==int(fault in ('execution','capacity','fresh'))
                    assert ledger['counts']['filled']==int(fault=='fresh')
                    assert not any(verified_paper.claim(db,v) for v in (K,P))
                    paper_control.command(db, 'stop', run)
                    prior=run

    async def test_busy_venue_defers_whole_game_without_blocking_another(self):
        from app.storage import native_trading
        from integration_tests.test_market_publication_load import references, slate
        from integration_tests.test_main_contention import K, P, add_poly
        from email.utils import format_datetime

        with self.connect() as db:
            kickoff = publish(db, alternate=False)
            add_poly(db, kickoff)
            games = {'game-1': kickoff+timedelta(minutes=3)}
            references(db,games,changed=False)
            _, other = slate(db, {'game':kickoff, **games})[-1]
            assert other['venue']==P
            at = now()
            other.update(sequence=201, source_at=at.isoformat(), received_at=at.isoformat(),
                         receipts=[dict(status=200, received_at=at.isoformat(),date=format_datetime(at,usegmt=True))])
            assert native_trading.publish(db, {0:other}, at=at)['published']==1
            run = legacy_control(db, 'start_markets', None)['run_id']
            market_opportunities.maintain(db, {K:dict(blocked='ordinary_collection_due')})
            rows = db.execute("""SELECT original#>>'{game_link,sgo_event_id}' event,status
                                 FROM market_opportunity_revision ORDER BY status""").fetchall()
            assert rows == [dict(event='game-1',status='checking')] + [
                dict(event='game',status='ordinary_collection_due')]*2
            assert not availability_jobs.claim(db,K)
            assert availability_jobs.claim(db,P)['original']['game_link']['sgo_event_id']=='game-1'
            paper_control.command(db, 'stop', run)
            market_opportunities.maintain(db)
            assert not availability_jobs.claim(db,K)

    async def test_reviewer_policy_to_fresh_fill_restart_and_replay(self):
        import csv
        from io import BytesIO, StringIO
        import json
        from zipfile import ZipFile

        import httpx

        from app.comparison import paper_rules
        from app.research import availability_report, verified_grades
        from app.research.workspace import SelectionError
        from app.storage import paper_configuration, paper_game
        from scripts import weekly_paper

        def same_price(request):
            reply = response(request)
            if not request.url.path.endswith('/orderbooks'):
                return reply
            data = reply.json()
            data['orderbooks'][0]['orderbook_fp']['no_dollars'] = [['0.5100', '50.00']]
            return httpx.Response(200, json=data, headers={'Date': reply.headers['Date']})

        with self.connect() as db:
            publish(db, price='.49', alternate=False)
            draft = dict(paper_rules.DEFAULTS, risk_cents=735, minimum_ev_bps=200, main_minutes=20,
                         alternate_minutes=15, minimum_quantity=25)
            initial = paper_configuration.change(db, 'apply_rules', None, '0', draft)['rule_id']
            assert availability.active_run(db) is None
            run = paper_control.command(db, 'enable', None, initial)['run_id']
            market_opportunities.maintain(db)
            origin, = db.execute('SELECT * FROM market_opportunity_revision').fetchall()
            assert origin['status'] == 'main_not_open' and not origin['purchase_range']
            edit = dict(draft, main_minutes=30)
            preview = paper_configuration.change(db, 'preview_rules', run, initial, edit)
            assert (preview['before'], preview['after'], preview['evaluated']) == (0, 1, 1)
            assert not db.execute('SELECT 1 FROM availability_observation').fetchone()
            version = paper_configuration.change(db, 'apply_rules', run, initial, edit)['rule_id']
            with self.assertRaises(SelectionError):
                paper_configuration.change(db, 'apply_rules', run, initial, draft)
            market_opportunities.maintain(db)
            revision, = db.execute('SELECT * FROM market_opportunity_revision WHERE closed_at IS NULL').fetchall()
            assert revision['opportunity_id'] == origin['opportunity_id'] and revision['purchase_range']
            assert revision['original']['markets']['rule_id'] == version
            async with transport(same_price) as native:
                await verify(db, native)
                job = verified_paper.claim(db, 'kalshi')
                assert job, db.execute("SELECT disposition,result->>'reason' reason FROM availability_observation").fetchall()
                with self.assertRaises(SelectionError):
                    paper_configuration.change(db, 'apply_rules', run, version, draft)
                await availability_worker._verify_one(db, native, job)
            trade, = db.execute('SELECT * FROM verified_paper_attempt').fetchall()
            assert trade['status'] == 'filled', trade['reason']
            cash = verified_grades._cashflows(trade['execution'])
            assert cash['cost'] == F('7.35') and cash['expected'] == F('.15')
            assert paper_game.purchased(db, [job['original']])
            paper_control.command(db, 'stop', run)
            market_opportunities.maintain(db)
        with self.connect() as db:
            current = paper_configuration.change(db, 'apply_rules', run, version, paper_rules.DEFAULTS)['rule_id']
            second = paper_control.command(db, 'enable', run, current)['run_id']
            market_opportunities.maintain(db)
            assert db.execute('SELECT status FROM market_opportunity_revision WHERE run_id=%s',
                              (second,)).fetchone()['status'] == 'already_filled'
            assert not availability_jobs.claim(db, 'kalshi')
            with db.transaction():
                report = availability_report.read(db, run_id=run)
                archive = availability_report.snapshot(db, run, cut=report['market_opportunities']['cut'])
                page = availability_report.read(db, run_id=run, offers_only=True)
                assert page['market_opportunities'] == report['market_opportunities']
            with ZipFile(BytesIO(archive)) as data:
                rows = list(csv.DictReader(StringIO(data.read('opportunities.csv').decode())))
                row, = rows
                assert row['rule_id'] == version and json.loads(row['paper_rules']) == edit
                assert row['execution_modeled_net_ev'] == '1/49' and not report['paper']['portfolio']['active']['rows'][0]['missing_terms']
                replay = weekly_paper.evaluate(rows, json.loads(data.read('context.json')))
                assert replay['coverage']['Decision attempts'] == 1

    async def test_reviewer_concurrent_occurrence_claims_and_rollback(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        from app.storage import paper_game

        with self.connect() as db:
            publish(db, alternate=False)
            run = paper_control.command(db, 'enable', None, '0')['run_id']
            ids = []
            for _ in range(2):
                market_opportunities.maintain(db)
                async with transport(response) as native:
                    await verify(db, native)
                job = verified_paper.claim(db, 'kalshi')
                assert job
                ids.append(job['id'])
                paper_control.command(db, 'stop', run)
                market_opportunities.maintain(db)
                run = paper_control.command(db, 'enable', run, '0')['run_id']
            original = job['original']
            with db.transaction():
                paper_game.try_fill(db, job, lambda state, cause: dict(status='abstained'))
            assert not paper_game.purchased(db, [original])
        barrier = Barrier(2)

        def save(ident):
            with self.connect() as db, db.transaction():
                candidate = dict(original, record=dict(original['record'], event=dict(
                    original['record']['event'], id=f'native-{ident}')), game_link=dict(
                        original['game_link'], canonical_game_id=f'canonical-{ident}', sgo_event_id=f'sgo-{ident}'))
                attempts = []
                def persist(state, cause):
                    attempts.append(cause)
                    return dict(status=state)
                barrier.wait(timeout=5)
                paper_game.try_fill(db, dict(id=ident, original=candidate), persist)
                return attempts

        # Exercise the SQL fence separately from Stop/claim authority. Both
        # identities refer to the same teams and schedule despite replacement IDs.
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(save, ids)) == [['already_filled'], ['filled']]
        with self.connect() as db:
            assert db.execute('SELECT count(DISTINCT observation_id) AS n FROM paper_game_claim').fetchone()['n'] == 1
