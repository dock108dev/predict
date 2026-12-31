"""Disposable, provider-free checks of bounded main-first enrollment and storage."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app.storage import paper_control
from app.storage import availability, main_measurements as measures
from tests.availability_fixture import legacy_control
from tests.latest_board_fixture import LatestBoardFixture

KICKOFF = datetime(2027,1,1,tzinfo=timezone.utc)


def sample(i=0, **changes):
    return dict(dict(id=f'offer-{i}', name='New York at Boston', venue='kalshi',
        family='total',period='full_game',side='under',line=str(i+10),
        price='1/2',probability='11/20',ev='4/100',liquidity='15',
        age='5',anchor='10',reason=None,role='main' if not i else 'alternate',
        revision=f'quote-{i}'), **changes)


class MainMeasurements(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            db.execute('TRUNCATE public.availability_run CASCADE')
            legacy_control(db, 'start_main', None)
            self.run = availability.active_run(db)

    async def test_phase_boundaries_and_restart_preserve_uncertainty(self):
        at = KICKOFF-timedelta(minutes=30)
        with self.connect() as db:
            def capture(seconds, rows, game='game'):
                assert not measures.observe(db,self.run,game,KICKOFF,KICKOFF-timedelta(seconds=seconds),rows)
            capture(86401,[sample()])
            assert not measures.report(db,self.run,game='game')['games']
            capture(86400,[sample(reason='main_not_open')])
            capture(3600,[sample(reason='main_not_open',covered=False)])
            capture(1800,[sample()])
            capture(1799,[sample(),sample(1)])
            capture(1769,[sample(),sample(1,price='51/100',revision='next',anchor='11')])
            capture(1739,[])
            capture(1709,[sample()])
            capture(1679,[sample(reason='price_moved')])
            capture(300,[sample(reason='purchase_closed')])
            capture(0,[sample()])
            capture(1600,[sample(covered=False,reason='no_reference')],'missing')
            capture(1600,[sample(reason='price_moved')],'zero')
            capture(1600,[sample()],'one')
            capture(7200,[sample(reason='main_not_open')],'future')
            with self.assertRaises(RuntimeError), db.transaction():
                capture(299,[sample()],'rolled-back')
                raise RuntimeError('shutdown')
        with self.connect() as db:
            report = measures.report(db, self.run['id'],game='game')
            assert [report[k] for k in ('observed','eligible','unknown','zero','one','multiple','outside')] == [5,3,1,1,1,1,1]
            game = next(g for g in report['games'] if g['game']=='game')
            assert list(game['windows']) == ['early','main','both','closing']
            window = game['windows']['both']
            assert window['first_at'] == at.isoformat()
            assert window['max_qualifying'] == 2 and window['gaps'] == 1
            first, second = window['lines']
            assert first['episodes'] == 2 and first['observed_seconds'] == 31
            assert second['price_changes'] == second['anchor_changes'] == 1
            assert second['ranges']['price'] == ['1/2','51/100']
            assert first['reasons'] == {'price_moved': 1}
            paper_control.command(db, 'stop', str(self.run['id']))
            assert game in measures.report(db,self.run,game='game')['games']
            assert not db.execute('SELECT 1 FROM availability_observation').fetchone()

    async def test_quote_frequency_does_not_scale_durable_records(self):
        at = KICKOFF - timedelta(minutes=28)
        with self.connect() as db:
            for second in (0,30,60):
                assert not measures.observe(db,self.run,'game',KICKOFF,at+timedelta(seconds=second),
                    [sample(i+second) for i in range(120)])
            before = measures._windows(db)
            for tick in range(1000):
                assert not measures.observe(db,self.run,'game',KICKOFF,
                    at+timedelta(seconds=60,milliseconds=tick),
                    [sample(tick,price='49/100' if tick%2 else '1/2')])
            assert measures._windows(db) == before
            window = measures.report(db,self.run,game='game')['games'][0]['windows']['both']
            assert window['samples'] == 3 and len(window['lines']) <= measures.LINE_LIMIT
            assert window['omitted'] + sum(line['observations'] for line in window['lines']) == 360
            assert window['omitted'] >= 3*(120 - measures.LINE_LIMIT)
            assert not db.execute('SELECT 1 FROM availability_head').fetchone()
            assert not db.execute('SELECT 1 FROM availability_observation').fetchone()

    async def test_shed_optional_windows_first_then_abstain_atomically(self):
        at = KICKOFF-timedelta(minutes=10)
        with self.connect() as db, db.transaction():
            original = {'row': {'canonical_game_id':'g'}}
            with patch.object(measures,'WINDOW_POOL',1):
                assert measures.observe(db,self.run,'g',KICKOFF,at,[sample()]) == 'measurement_capacity'
                assert not measures.reserve(db,self.run,'g',[original])
            with patch.object(measures,'BUDGET',1):
                assert measures.reserve(db,self.run,'h',[original]) == 'decision_capacity'
            with patch.object(measures.storage,'sql_usage',return_value=measures.storage.SQL_BYTE_CAP):
                assert measures.reserve(db,self.run,'h',[original]) == 'storage_pressure'
            assert measures.reserve(db,self.run,'h',[original]*17) == 'comparison_capacity'
            assert measures.reserve(db,self.run,'h',[{'big':'x'*measures.ORIGINAL_LIMIT}]) == 'evidence_too_large'
            assert not db.execute("SELECT 1 FROM main_paper_game WHERE game='h'").fetchone()
            for _ in range(3):
                assert not measures.reserve(db,self.run,'g',[original])
            assert measures.reserve(db,self.run,'g',[original]) == 'attempt_capacity'
            paper_control.command(db, 'stop', str(self.run['id']))
            assert not availability.active_run(db)
            assert db.execute("SELECT attempts FROM main_paper_game WHERE game='g'").fetchone()['attempts'] == 4

    async def test_stale_admission_snapshot_cannot_overbook_the_last_cohort(self):
        from psycopg.errors import SerializationFailure
        from app.storage.main_decisions import enroll

        at = KICKOFF - timedelta(minutes=30)

        def admit(db, game):
            pair = [dict(paper_policy='main-first-v1', opportunity=game, row=dict(
                canonical_game_id=game, venue='kalshi', bet_id=game+side, revision='r1',
                calculation_until=KICKOFF.isoformat(), kickoff=KICKOFF.isoformat(),
                game='New York at Boston')) for side in ('over', 'under')]
            return enroll(db, self.run, game, at, pair)

        with self.connect() as first, self.connect() as stale:
            # Two uncompleted members fit once. Interleave real transactions
            # deterministically, with the second snapshot pinned before COMMIT.
            cap = measures.WINDOW_POOL + measures._charge(first) + 1536 * measures.KIB
            with patch.object(measures, 'BUDGET', cap):
                with self.assertRaises(SerializationFailure), stale.transaction():
                    stale.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                    stale.execute("SELECT generation FROM main_paper_budget").fetchone()
                    with first.transaction():
                        assert admit(first, 'winner') is None
                    admit(stale, 'loser')
                with stale.transaction():
                    assert admit(stale, 'loser') == 'decision_capacity'
                assert stale.execute("SELECT count(*) n FROM availability_observation").fetchone()['n'] == 2
                assert not stale.execute("SELECT 1 FROM main_paper_game WHERE game='loser'").fetchone()
                assert measures.reviewer_storage(stale)['reservations'] == 2 * (
                    3 * measures.RESULT_LIMIT + 2 * measures.EXECUTION_LIMIT)

    async def test_cohort_survives_absent_samples_and_late_checks_keep_their_allowance(self):
        from app.storage.main_decisions import enroll

        at = KICKOFF-timedelta(minutes=30)
        original = dict(paper_policy='main-first-v1',opportunity='frozen',row=dict(
            canonical_game_id='game',venue='kalshi',bet_id='under',revision='r1',
            calculation_until=KICKOFF.isoformat(),kickoff=KICKOFF.isoformat(),game='New York at Boston'))
        with self.connect() as db:
            with db.transaction():
                assert not enroll(db,self.run,'game',at,[original])
                assert measures._charge(db) >= 3*measures.RESULT_LIMIT + 2*measures.EXECUTION_LIMIT
            paper_control.command(db, 'stop', str(self.run['id']))
        with self.connect() as db:
            row = measures.report(db,self.run)['games'][0]
            assert row['max_qualifying'] == row['attempts'] == 1
            assert row['samples'] == 0 and row['gaps'] == 1 and row['reasons']['measurement_missing'] == 1
            assert measures._charge(db) >= 3*measures.RESULT_LIMIT
            db.execute("""UPDATE public.availability_observation
                SET result=result || '{"sportsbook":{},"exchange":{}}'::jsonb""")
            assert measures._charge(db) < 3*measures.RESULT_LIMIT

    async def test_exclusion_is_sampled_once_without_invalidating_unrelated_games(self):
        at = KICKOFF-timedelta(minutes=10)
        with self.connect() as db:
            for sec in range(4):
                assert not measures.observe(db,self.run,'game',KICKOFF,at+timedelta(seconds=sec),
                                            [sample()],exclusion='attempt_capacity' if sec else None)
            window = measures.report(db,self.run)['games'][0]['windows']['both']
            assert window['samples'] == 2 and window['reasons'] == {'attempt_capacity':1}
            assert 'lines' not in window
            assert measures.report(db,self.run,game='*')['games'][0]['windows']['both']['lines']
            assert not db.execute('SELECT * FROM public.availability_gap').fetchone()

    async def test_two_exchange_keys_become_one_observation_without_rewriting_history(self):
        import io
        import json
        from zipfile import ZipFile
        from app.research import availability_report

        at = KICKOFF - timedelta(hours=2)
        keys = ['source:kalshi:match', 'source:polymarket_us:123']
        matched = 'source:sportsgameodds:canonical'
        with self.connect() as db:
            for key in keys:
                measures.observe(db, self.run, key, KICKOFF, at, [
                    sample(venue=key.split(':')[1], id=key, reason='occurrence_changed', covered=False, role='unknown')])
            assert measures.report(db, self.run)['observed'] == 2
            measures.observe(db, self.run, matched, KICKOFF, at+timedelta(minutes=5), [
                sample(i, venue=key.split(':')[1], source_game=key, reason='main_not_open')
                for i,key in enumerate(keys)])
            saved = db.execute('SELECT game,summary FROM main_paper_window ORDER BY game').fetchall()
        with self.connect() as db:
            summary = measures.report(db, self.run)
            assert summary['observed'] == summary['outside'] == 1
            [game] = summary['games']
            assert game['game'] == matched and game['samples'] == 1
            assert game['first_at'] == at.isoformat()
            assert set(game['source_history']) == set(keys)
            assert all('lines' not in h['early'] for h in game['source_history'].values())
            for key in keys:
                detail = availability_report.measured_game(db, self.run['id'], key)
                assert detail['game'] == matched
                assert detail['source_history'][key]['early']['lines'][0]['id'] == key
            paper_control.command(db, 'stop', str(self.run['id']))
            with db.transaction():
                db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                exported = availability_report.snapshot(db, str(self.run['id']))
            with ZipFile(io.BytesIO(exported)) as archive:
                stats = json.loads(archive.read('context.json'))['measurements']
                assert stats['games'] == [detail]
            assert db.execute('SELECT game,summary FROM main_paper_window ORDER BY game').fetchall() == saved

    async def test_legacy_exchange_links_require_matching_contract_and_an_in_run_publication(self):
        from app.collection.native_trading_identity import source_game
        from tests.main_first_fixture import publish, now

        with self.connect() as db:
            kickoff = publish(db, minutes=90, alternate=False)
            row = db.execute("SELECT id,canonical_game_id,record FROM native_trading_offer WHERE venue='kalshi' LIMIT 1").fetchone()
            source = source_game(row['record']['event'])
            at = now()
            measures.observe(db, self.run, source, kickoff, at,
                             [sample(id=row['id'], role='unknown', covered=False, reason='occurrence_changed')])
            measures.observe(db, self.run, row['canonical_game_id'], kickoff, at+timedelta(seconds=1),
                             [sample(id='another-line', reason='main_not_open')])
            [matched] = measures.report(db, self.run)['games']
            assert source in matched['source_history']
            paper_control.command(db, 'stop', str(self.run['id']))
            db.execute("UPDATE native_trading_offer SET published_at=clock_timestamp() WHERE id=%s", (row['id'],))
            assert measures.report(db, self.run)['observed'] == 2

    async def test_distinct_occurrences_never_fold_on_labels_conflicting_proof_or_moved_start(self):
        at = KICKOFF - timedelta(hours=2)
        with self.connect() as db:
            for name in ('unlinked','conflict','moved'):
                measures.observe(db, self.run, 'source:kalshi:'+name, KICKOFF, at,
                    [sample(id=name, reason='occurrence_changed', covered=False, role='unknown')])
            for key, source, shift in (('a','conflict',0), ('b','conflict',0), ('c','moved',1)):
                measures.observe(db, self.run, 'source:sportsgameodds:'+key,
                    KICKOFF+timedelta(minutes=shift), at,
                    [sample(id=key, source_game='source:kalshi:'+source, reason='main_not_open')])
            summary = measures.report(db, self.run)
            assert summary['observed'] == summary['outside'] == 6
            assert not any('source_history' in item for item in summary['games'])

    async def test_incomplete_pre_match_window_is_not_a_second_peak_or_a_complete_zero(self):
        at = KICKOFF - timedelta(minutes=40)
        source = 'source:kalshi:game'
        with self.connect() as db:
            measures.observe(db, self.run, source, KICKOFF, at,
                [sample(reason='occurrence_changed', covered=False, role='unknown')])
            measures.observe(db, self.run, 'source:sportsgameodds:game', KICKOFF, at,
                [sample(source_game=source, reason='edge_below_threshold')])
            result = measures.report(db, self.run)
            [game] = result['games']
            assert result['observed'] == result['sampled'] == result['unknown'] == 1
            assert result['zero'] == result['multiple'] == 0
            assert game['windows']['main']['screening']['seen'] == 1
            assert game['source_history'][source]['main']['screening']['occurrence_changed'] == 1

    async def test_legacy_saved_contract_survives_offer_expiry_only_after_verification(self):
        at = KICKOFF - timedelta(hours=2)
        source = 'source:kalshi:earlier'
        target = 'source:sportsgameodds:later'
        with self.connect() as db:
            for key in (source, target):
                measures.observe(db, self.run, key, KICKOFF, at,
                    [sample(reason='occurrence_changed', covered=False, role='unknown')])
            assert measures.report(db, self.run)['observed'] == 2
            measures.observe(db, self.run, target, KICKOFF, at+timedelta(minutes=10),
                             [sample(reason='main_not_open')])
            paper_control.command(db, 'stop', str(self.run['id']))
        with self.connect() as db:
            [matched] = measures.report(db, self.run)['games']
            assert source in matched['source_history']

    async def test_forecast_respects_last_admission_even_when_retained_history_is_small(self):
        with self.connect() as db:
            cost = measures._decision_cost(db)
            cost.update(fills=10, first=KICKOFF-timedelta(days=1), last=KICKOFF,
                        retained=10*64*measures.KIB)

            def forecast(free):
                cap = measures.BUDGET - measures.WINDOW_POOL
                with patch.object(measures, '_decision_cost', return_value=dict(cost, charged=cap-free)):
                    return measures.reviewer_storage(db)['forecast_fills']

            minimum = (3*measures.RESULT_LIMIT + 2*measures.EXECUTION_LIMIT
                       + 3*measures.CLOSE_LIMIT + 32*measures.KIB)
            assert forecast(minimum-1) == [0, 0]
            assert forecast(minimum+64*measures.KIB) == [1, 2]
            # With a high historical cost it remains the limiting factor.
            cost.update(retained=10*minimum*2)
            assert forecast(minimum*2) == [0, 1]

    async def test_storage_report_charges_the_same_pending_work_after_reconnect(self):
        from app.storage import main_decisions, market_delivery
        at = KICKOFF-timedelta(minutes=30)
        original = dict(paper_policy='main-first-v1',opportunity='frozen',row=dict(
            canonical_game_id='game',venue='kalshi',bet_id='under',revision='r1',
            calculation_until=KICKOFF.isoformat(),kickoff=KICKOFF.isoformat(),game='New York at Boston'))
        with self.connect() as db, db.transaction():
            assert not main_decisions.enroll(db,self.run,'game',at,[original])
        with self.connect() as db:
            pools = measures.reviewer_storage(db)
            assert pools['forecast_fills'] is None and pools['fills'] == 0
            assert pools['reservations'] == 3*measures.RESULT_LIMIT + 2*measures.EXECUTION_LIMIT
            assert pools['decision']['used_bytes'] == measures._charge(db)
            assert pools['decision']['limit_bytes'] + pools['windows']['limit_bytes'] == measures.BUDGET
            assert pools['decision']['used_bytes'] == (
                pools['retained_bytes'] + pools['reservations'] + pools['delivery']['used_bytes'])
            assert pools['delivery']['limit_bytes'] == market_delivery.DELIVERY_LIMIT
            with patch.object(market_delivery, 'DELIVERY_LIMIT', pools['delivery']['used_bytes']):
                pressure = measures.reviewer_storage(db)
                assert pressure['limiting_pool'] == 'delivery'
                assert pressure['delivery']['remaining_bytes'] == 0
                self.assertRaises(market_delivery.DeliveryFault, market_delivery._capacity,db,0)
            with patch.object(measures, 'BUDGET', measures.WINDOW_POOL):
                pressure = measures.reviewer_storage(db)
                assert pressure['limiting_pool'] == 'decision'
                assert pressure['decision']['remaining_bytes'] == 0

    async def test_reviewer_rate_deferral_keeps_weak_opportunity_without_blocking_purchase_range(self):
        from app.storage import market_opportunities
        from tests.main_first_fixture import publish
        capacity = {'sportsgameodds': {'defer_weak': True}}
        with self.connect() as db:
            for price, count in (('.49',0),('.48',1)):
                db.execute("""TRUNCATE availability_run, ev_experiment_game, native_trading_offer,
                    native_trading_snapshot, current_event, sgo_quote_revision CASCADE""")
                publish(db,price=price,alternate=False)
                paper_control.command(db, 'enable', None, '0')
                market_opportunities.maintain(db,capacity)
                assert db.execute('SELECT count(*) n FROM availability_observation').fetchone()['n'] == count
                if count == 0:
                    assert db.execute('SELECT status FROM market_opportunity_revision').fetchone()['status'] == (
                        'sgo_purchase_headroom')
                    market_opportunities.maintain(db)
                    assert db.execute('SELECT count(*) n FROM availability_observation').fetchone()['n'] == 1
