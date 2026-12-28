"""Disposable, provider-free checks of bounded main-first enrollment and storage."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app.storage import availability, main_measurements as measures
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
            availability.control(db, 'start_main', None)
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
            availability.control(db, 'stop', str(self.run['id']))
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
            availability.control(db,'stop',str(self.run['id']))
            assert not availability.active_run(db)
            assert db.execute("SELECT attempts FROM main_paper_game WHERE game='g'").fetchone()['attempts'] == 4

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
            availability.control(db,'stop',str(self.run['id']))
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
