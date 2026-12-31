"""Main-first path through working tables, verification, fill and independent export."""
import csv
import io
from fractions import Fraction as F

from app.storage import paper_control
from app.storage import availability, main_sampler
from app.research import availability_report, verified_grades
from scripts import weekly_paper
from tests.availability_fixture import legacy_control
from tests.latest_board_fixture import LatestBoardFixture
from tests.main_first_fixture import purchase


class MainFirst(LatestBoardFixture):
    def fresh_run(self, db):
        db.execute("TRUNCATE availability_run, ev_experiment_game, native_trading_offer, native_trading_snapshot, current_event, sgo_quote_revision CASCADE")
        self.run = legacy_control(db,'start_main',None)['run_id']

    async def asyncSetUp(self):
        with self.connect() as db:
            self.fresh_run(db)

    async def test_dashboard_omits_extreme_alternate_before_sampling_and_restores_it(self):
        from datetime import timedelta
        from unittest.mock import patch
        from app.storage import main_measurements, native_trading, native_trading_dashboard as board
        from tests.main_first_fixture import now, publish

        with self.connect() as db:
            kickoff = publish(db, price='.16', qty='1000')
            at = now()
            heads = db.execute("SELECT id,canonical_game_id game, native_market_id market,book,record "
                               "FROM native_trading_offer").fetchall()
            main, alt = sorted(heads, key=lambda r: r['market'].endswith('-ALT'))
            ids = [main['id'], alt['id']]
            def visible():
                return {o['quote']['id'] for o in board.current_offers(db, at=now(), ids=ids, exact=True)}
            self.assertEqual(visible(), {main['id']})
            for extra in ({'focused': True}, {'worktable': True}, {}):
                packet = board.dashboard(db, at=at, until=kickoff+timedelta(minutes=1), view='upcoming',
                                         live_projection=True, pins=ids, **extra)
                if extra.get('worktable'):
                    self.assertEqual([o['id'] for o in packet['rows']], [main['id']])
                else:
                    kept, removed = packet['tracked_offers']
                    self.assertEqual(kept['id'], main['id'])
                    self.assertEqual(removed['id'], alt['id'])
                    self.assertTrue(removed['outside_odds_filter'])
                    self.assertNotIn('posted', removed)
                    self.assertNotIn('calculation', removed)
            with patch.object(board, 'ALTERNATE_ODDS_LIMIT', 600):
                self.assertEqual(visible(), set(ids))
            run = availability.active_run(db)
            main_sampler.sample_game(db, run, main['game'], kickoff)
            game, = main_measurements.report(db, run, game='*')['games']
            self.assertEqual(game['windows']['both']['screening']['seen'], 1)
            # A later price on the same market returns without a catalog change.
            book = alt['book']
            tick = now()
            book.update(_record=alt['record'], sequence=(book.get('sequence') or 0)+1,
                        levels=[dict(price='.48', quantity='1000')],
                        received_at=tick.isoformat(), source_at=tick.isoformat())
            self.assertEqual(native_trading.publish(db, {alt['market']:book}, at=now())['published'], 1)
            self.assertEqual(visible(), set(ids))
            main_sampler.sample_game(db, run, main['game'], kickoff)
            game, = main_measurements.report(db, run, game='*')['games']
            self.assertEqual(game['windows']['both']['screening']['seen'], 3)

    async def test_all_103_alternates_reach_the_board_and_independent_screen(self):
        from datetime import timedelta
        from unittest.mock import patch

        from app.storage import native_trading_dashboard as board
        from tests.main_first_fixture import now, publish

        with self.connect() as db:
            kickoff = publish(db, price='.65', qty='1000', alternates=103)
            game = db.execute("SELECT canonical_game_id FROM native_trading_offer LIMIT 1").fetchone()['canonical_game_id']
            offers = board.raw_game_offers(db, game, availability.VENUES)
            packet = board.dashboard(db, at=now(), until=kickoff+timedelta(minutes=1),
                                     view='upcoming', live_projection=True, worktable=True)
            expected = {head['view']['id']: head['view']['revision'] for head in offers}
            assert len(expected) == 104
            assert {row['id']: row['revision'] for row in packet['rows']} == expected
            priced = []
            price = main_sampler.price

            def capture(*args):
                sample, original = price(*args)
                priced.append(sample)
                return sample, original

            with patch.object(main_sampler, 'price', capture):
                main_sampler.sample_game(db, availability.active_run(db), game, kickoff)
            assert {row['id']: row['revision'] for row in priced} == expected
            assert sum(row['role'] == 'alternate' for row in priced) == 103
            assert all(row['covered'] and row['ev'] is not None for row in priced)

    async def test_bad_dependency_clock_leaves_the_other_line_assessable(self):
        from unittest.mock import patch
        from app.storage import main_measurements, native_trading_dashboard as board
        from tests.main_first_fixture import publish

        with self.connect() as db:
            kickoff = publish(db, price='.65', qty='1000')
            run = availability.active_run(db)
            game = db.execute("SELECT canonical_game_id FROM native_trading_offer LIMIT 1").fetchone()['canonical_game_id']
            heads = board.raw_game_offers(db, game, availability.VENUES)
            assert len(heads) == 2
            heads[0]['book']['fee_valid_until'] = 'invalid'
            with patch.object(board, 'raw_game_offers', return_value=heads):
                main_sampler.sample_game(db, run, game, kickoff)
            result, = main_measurements.report(db, run, game='*')['games']
            assert result['reasons']['depth_source_clock_invalid'] == 1
            assert result['reasons']['edge_below_threshold'] == 1
            assert not db.execute("SELECT 1 FROM availability_observation").fetchone()

    async def test_retry_version_is_frozen_and_only_new_terms_reopen_failed_orders(self):
        from datetime import timedelta
        from app.storage import main_decisions, native_trading
        from tests.main_first_fixture import now, publish

        with self.connect() as db:
            assert availability.active_run(db)['retry_policy'] == main_sampler.ORIGINAL_RETRY
            for policy in (None, main_sampler.ORIGINAL_RETRY, main_sampler.SURPLUS_RETRY):
                with self.subTest(policy=policy):
                    self.fresh_run(db)
                    # Disposable study definition, before the first sample.
                    if policy is None:
                        db.execute("UPDATE availability_run SET settings=settings-'retry_policy'")
                    else:
                        db.execute("UPDATE availability_run SET settings=jsonb_set(settings,"
                                   "'{retry_policy}', to_jsonb(%s::text))", (policy,))
                    run = availability.active_run(db)
                    assert run['retry_policy'] == policy
                    kickoff = publish(db, alternate=False, qty='1700')
                    head = db.execute("SELECT canonical_game_id game,book,record FROM native_trading_offer").fetchone()
                    game = head['game']
                    main_sampler.sample_game(db, run, game, kickoff)
                    saved = db.execute("SELECT original FROM availability_observation").fetchone()['original']
                    assert F(saved['book']['levels'][0]['quantity']) == 1700
                    assert saved['economic_key'] == main_sampler.retry_key(saved, policy or main_sampler.ORIGINAL_RETRY)
                    db.execute("UPDATE availability_observation SET disposition='inconclusive',"
                               "persisted_at=clock_timestamp(),result='{}'")
                    main_decisions.resolve(db)
                    db.execute("UPDATE verified_paper_attempt SET finished_at=clock_timestamp()-interval '12 seconds'")

                    def update(price, quantity):
                        book, tick = head['book'], now()
                        book.update(_record=head['record'], sequence=(book.get('sequence') or 0)+1,
                                    levels=[dict(price=price, quantity=quantity)],
                                    received_at=tick.isoformat(), source_at=tick.isoformat(),
                                    valid_until=(tick+timedelta(seconds=25)).isoformat())
                        assert native_trading.publish(db, {book['market_id']: book}, at=tick)['published'] == 1
                        main_sampler.sample_game(db, availability.active_run(db), game, kickoff)
                        return db.execute("SELECT count(*) n FROM availability_observation").fetchone()['n']

                    assert update('.48', '1') == 1
                    if policy == main_sampler.SURPLUS_RETRY:
                        assert update('.48', '1850') == 1
                        assert update('.47', '1850') == 2
                    else:
                        assert update('.48', '1850') == 2

    async def test_surplus_retry_keeps_executable_lower_bound_and_complete_peer(self):
        from app.storage import main_measurements
        from tests.main_first_fixture import publish

        with self.connect() as db:
            db.execute("UPDATE availability_run SET settings=jsonb_set(settings,"
                       "'{retry_policy}', to_jsonb(%s::text))", (main_sampler.SURPLUS_RETRY,))
            run = availability.active_run(db)
            kickoff = publish(db, qty='1700')
            game = db.execute("""UPDATE native_trading_offer SET book=jsonb_set(book,'{complete}','false')
                WHERE native_market_id LIKE '%-ALT' RETURNING canonical_game_id""").fetchone()['canonical_game_id']
            main_sampler.sample_game(db, run, game, kickoff)
            rows = db.execute("SELECT episode,original FROM availability_observation").fetchall()
            assert len(rows) == 2 and len({r['episode'] for r in rows}) == 1
            assert {r['original']['row']['liquidity']['availability_is_lower_bound'] for r in rows} == {True, False}
            main_sampler.sample_game(db, run, game, kickoff)
            report, = main_measurements.report(db, run)['games']
            assert report['attempts'] == 1 and report['reasons']['comparison_pending'] == 1

    async def test_spawned_sampler_uses_the_same_database_and_preserves_both_roles(self):
        from concurrent.futures import ProcessPoolExecutor
        from multiprocessing import get_context
        from tests.main_first_fixture import publish

        with self.connect() as db, ProcessPoolExecutor(max_workers=2, mp_context=get_context("spawn")) as pool:
            publish(db)
            cache = {}
            main_sampler.sample(db, cache, pool=pool)
            assert len(cache) == 1
            with db.transaction():
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                with availability_report.read(db, run_id=self.run, export=True) as raw:
                    rows = list(csv.DictReader(io.TextIOWrapper(raw)))
            assert {r["sportsbook_line_role"] for r in rows} == {"main", "alternate"}
            assert len(rows) == 2 and len({r["episode"] for r in rows}) == 1
            for row in rows:
                assert float(row["receipt_age_ms"]) >= 0
                assert float(row["evaluation_ms"]) >= 0
                assert abs(float(row["evaluation_ms"]) + float(row["admission_ms"])
                           - float(row["detection_to_commit_ms"])) < .001
            paper_control.command(db, 'stop', self.run)
            main_sampler.sample(db, cache, pool=pool)
            assert not cache

    async def test_round_trip(self):
        with self.connect() as db:
            trade = await purchase(db)
            assert F(trade['execution']['liquidity']['modeled_stake_usd']) == F('9.9984')
            main_sampler.sample(db,{})
            assert verified_grades.grade_batch(db) == 1
            paper_control.command(db, 'stop', self.run)
            with db.transaction():
                db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                report = availability_report.read(db,run_id=self.run)
                with availability_report.read(db,run_id=self.run,export=True) as raw:
                    rows = list(csv.DictReader(io.TextIOWrapper(raw)))
            assert len(rows) == 2
            result = weekly_paper.evaluate(rows,report)
            assert result['decisions'][0]['reason'] == 'highest_main_ev'
            assert report['measurements']['multiple'] == 1
            game, = report['measurements']['games']
            assert game['attempts'] == game['reasons']['already_filled'] == 1

    async def test_after_stop_correction_preserves_fill_and_replay(self):
        from datetime import timedelta
        from app.research import experiment
        from app.storage.store import stamp
        from app.collection import sgo_game_results
        from app.collection.sportsgameodds_adapter import parse_page
        from tests.test_availability_sportsbook import body
        import json

        with self.connect() as db:
            trade = await purchase(db)
            assert verified_grades.grade_batch(db) == 1
            paper_control.command(db, 'stop', self.run)
            start = stamp(trade['execution']['book']['contract']['starts_at'])
            for minutes, points, state, pnl in ((95,'5','win','10.8316'), (96,'2','loss','-9.9984')):
                at = start+timedelta(minutes=minutes)
                data = json.loads(body(start,kickoff=start))
                event = data['data'][0]
                event['status'].update(completed=True,started=True,finalized=True,ended=True)
                event['teams']['home']['score'] = points
                event['teams']['away']['score'] = '4'
                page = parse_page(json.dumps(data).encode(),at.isoformat())
                observations = sgo_game_results.observations(page,known_at=at.isoformat())
                assert experiment.observe_outcomes(db,observations,at=at)['matched'] == 1
                assert verified_grades.grade_batch(db) == 1
                saved = db.execute('SELECT grade,execution FROM verified_paper_attempt').fetchone()
                assert saved['execution'] == trade['execution']
                assert saved['grade']['state'] == state, saved['grade']
                assert F(saved['grade']['pnl_usd']) == F(pnl)
                assert F(saved['grade']['expected_usd']) == F('.4166')

    async def test_unchanged_clock_opens_main_without_refresh(self):
        from datetime import timedelta
        from tests.main_first_fixture import publish, now
        with self.connect() as db:
            kickoff = publish(db, minutes=61, expire=85)
            run = availability.active_run(db)
            game = db.execute('SELECT canonical_game_id FROM native_trading_offer LIMIT 1').fetchone()['canonical_game_id']
            main_sampler.sample_game(db,run,game,kickoff,at=now())
            assert not db.execute('SELECT 1 FROM availability_observation').fetchone()
            at = kickoff-timedelta(minutes=60)
            main_sampler.sample_game(db,run,game,kickoff,at=at)
            [row] = db.execute('SELECT original,deadline FROM availability_observation').fetchall()
            assert row['original']['classification']['role'] == 'main'
            assert row['deadline'] == at+timedelta(seconds=25)
            main_sampler.sample_game(db,run,game,kickoff,at=kickoff-timedelta(minutes=30))
            assert db.execute('SELECT count(*) n FROM availability_observation').fetchone()['n'] == 1
            from app.storage.main_measurements import report
            assert report(db,run)['games'][0]['windows']['both']['reasons']['stale'] == 2

    async def test_live_or_rescheduled_blocks_execution(self):
        from app.storage import verified_paper
        from tests.main_first_fixture import publish, verify, transport, response
        with self.connect() as db:
            publish(db)
            main_sampler.sample(db,{})
            async with transport(response) as native:
                await verify(db,native)
            job = verified_paper.claim(db,'kalshi')
            assert job and not verified_paper.allowed(db,job)
            for update in ("""jsonb_set(facts,'{status,live}','true')""",
                           """jsonb_set(facts,'{scheduled_start}',to_jsonb((clock_timestamp()+interval '2 hours')::text))"""):
                with db.transaction(force_rollback=True):
                    db.execute("UPDATE current_event SET facts="+update)
                    assert verified_paper.allowed(db,job,saving=True) == 'occurrence_changed'
            with db.transaction(force_rollback=True):
                db.execute("UPDATE availability_observation SET deadline=clock_timestamp()")
                from tests.main_first_fixture import now
                job['deadline'] = now()
                assert verified_paper.allowed(db,job,saving=True) == 'execution_expired'

    async def test_worker_and_owner_transition(self):
        import asyncio
        from unittest.mock import patch
        from app.collection import availability_worker as worker
        from app.storage import database_roles
        from tests.main_first_fixture import publish, transport, response, fresh
        with self.connect() as db:
            paper_control.command(db, 'stop', self.run)
            prior = legacy_control(db,'start_paper',self.run)['run_id']
            publish(db,minutes=55)
            old = db.execute('SELECT count(*) n FROM availability_observation').fetchone()['n']
            assert old
            paper_control.command(db, 'stop', prior)
            run = legacy_control(db,'start_main',prior)['run_id']
            database_roles.enable(db)

            def connect():
                db = self.connect()
                db.execute('SET ROLE predict_collector')
                return db

            async with transport(response) as native, asyncio.timeout(12):
                with patch.object(worker.availability_sgo,'fetch',fresh):
                    owner = worker.AvailabilityWorker(native,connector=connect,service=object())
                    owner.start()
                    try:
                        while not (result := db.execute("""SELECT status,reason FROM verified_paper_attempt
                                WHERE run_id=%s AND finished_at IS NOT NULL""",(run,)).fetchone()):
                            await asyncio.sleep(.03)
                    finally:
                        await owner.close()
            assert result['status'] == 'filled', result
            db.execute('SET ROLE predict_web')
            paper_control.command(db, 'stop', run)
            assert db.execute('SELECT count(*) n FROM availability_observation WHERE run_id=%s',(prior,)).fetchone()['n'] == old
            with db.transaction():
                assert availability_report.read(db,run_id=run)['total'] == 1
                assert availability_report.read(db,run_id=prior)['total'] == old

    async def test_stopped_close_replays_after_source_rotation(self):
        from datetime import timedelta
        from unittest.mock import patch
        from app.research import closing_receipts, sportsbook_close
        from app.storage import main_measurements
        from app.storage.store import stamp

        with self.connect() as db:
            trade = await purchase(db)
            assert verified_grades.grade_batch(db) == 1
            paper_control.command(db, 'stop', self.run)
            oid = trade['observation_id']
            kickoff = stamp(trade['execution']['book']['contract']['starts_at'])
            close = (kickoff-timedelta(minutes=3)).isoformat()
            proof = closing_receipts.collect(db,self.run,[oid],kickoff-timedelta(seconds=1))[str(oid)]
            assert proof['same_schedule']
            prices = [dict(q,source_at=close,price_american='-110') for q in proof['entry_prices']]
            frame = dict(received_at=close,parsed_at=close,receipt='authored', event_id='game',
                         teams=proof['teams'],league='NBA',starts_at=kickoff.isoformat(),phase='pregame',
                         status={},alternates=True,quotes=prices)
            pending = [{str(oid):dict(error='unavailable')},
                       {str(oid):dict(proof,frames=[dict(error='unavailable')])},
                       {str(oid):dict(proof,frames=[frame])}]
            with patch.object(closing_receipts,'collect',side_effect=pending) as collect:
                for seconds in [0,10,60,65,360]:
                    main_measurements.retain_close(db,at=kickoff+timedelta(seconds=seconds))
                assert collect.call_count == 3
            db.execute("DELETE FROM main_paper_window")
            with patch.object(closing_receipts.sqlite3,'connect',side_effect=AssertionError):
                main_measurements.retain_close(db,at=kickoff)
                restored = closing_receipts.collect(db,self.run,[oid],kickoff)
                with db.transaction():
                    report = availability_report.read(db,run_id=self.run)
            assert restored[str(oid)]['frames'] == [frame]
            assert report['measurements']['multiple'] == 1
            row = report['paper']['portfolio']['active']['rows'][0]
            result = sportsbook_close.summarize([row],restored,kickoff)
            assert result['matched'] == result['positive'] == 1, result['missing']
            assert F(result['trades'][str(oid)]['expected_exact']) == F('.4166')

    async def test_capacity_gap_needs_a_real_write_and_coalesces(self):
        with self.connect() as db:
            run = availability.active_run(db)
            for _ in range(3):
                main_sampler._coverage(db, run, {'measurement_capacity'}, {'different_game'})
                main_sampler._coverage(db, run, set(), set())
                [gap] = db.execute("SELECT * FROM availability_gap").fetchall()
                assert gap['ended_at'] is None and gap['reason'] == 'measurement_capacity'
                main_sampler._coverage(db, run, set(), {'resumed'})
                [gap] = db.execute("SELECT * FROM availability_gap").fetchall()
                assert gap['ended_at'] is not None

    async def test_earlier_sportsbook_cutoff_matches_window(self):
        from app.storage.main_measurements import report
        with self.connect() as db:
            await purchase(db)
            db.execute("""UPDATE availability_observation SET original=jsonb_set(original,
                '{row,kickoff}',to_jsonb((detected_at+interval '30 minutes 15 seconds')::text))""")
            [game] = report(db,self.run)['games']
            assert list(game['windows']) == ['both']
            assert 'measurement_missing' not in game['reasons']

    async def test_coverage_reads_current_eligible_sides_without_enrolling(self):
        from scripts import main_coverage
        from tests.main_first_fixture import publish

        with self.connect() as db:
            publish(db, minutes=45)
            summary = main_coverage.summarize([main_coverage.snapshot(db) for _ in range(2)])
            [row] = summary["by_game_venue_role"]
            assert row["role"] == "main" and row["unique"] == row["repeated"] == 1
            assert row["fresh"] == row["assessable"] == 2
            assert not db.execute("SELECT 1 FROM availability_observation").fetchone()
            assert not db.execute("SELECT 1 FROM main_paper_window").fetchone()

    async def test_markets_below_threshold_and_unsent_revisions_in_zip(self):
        import json
        from zipfile import ZipFile
        from app.storage import market_opportunities
        from tests.main_first_fixture import publish

        with self.connect() as db:
            paper_control.command(db, 'stop', self.run)
            # One positive main at .49 and fair .50, already present on Start.
            # Thin provisional sizing cannot exclude it from discovery.
            publish(db, price=".49", qty="3", alternate=False)
            run = legacy_control(db, "start_markets", self.run)["run_id"]
            market_opportunities.maintain(db)
            with db.transaction():
                report = availability_report.read(db, run_id=run)
                ledger = report["market_opportunities"]
                self.assertEqual(ledger["counts"]["opportunities"], 1)
                self.assertEqual(ledger["counts"]["purchase_range"], 0)
                self.assertEqual(ledger["metrics"]["verification_coverage"],
                                 dict(numerator=0, denominator=1))
                data = availability_report.snapshot(db, run, cut=ledger["cut"])
            with ZipFile(io.BytesIO(data)) as archive:
                first, = csv.DictReader(io.StringIO(archive.read("intervals.csv").decode()))
                revision, = csv.DictReader(io.StringIO(archive.read("revisions.csv").decode()))
                self.assertEqual(first["origin_revision_id"], revision["id"])
                self.assertEqual(first["opportunity_id"], revision["opportunity_id"])
                members = list(csv.DictReader(io.StringIO(archive.read("opportunities.csv").decode())))
                self.assertEqual(len(members), 1)
                self.assertEqual(members[0]["market_revision_id"], revision["id"])
                self.assertEqual(members[0]["opportunity_id"], revision["opportunity_id"])
                weekly_paper.evaluate(members, json.loads(archive.read("context.json")))
