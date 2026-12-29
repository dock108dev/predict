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
            self.start(db)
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

    async def test_known_zero_and_negative_have_no_experiment_records(self):
        with self.connect() as db:
            publish(db, price='.50', alternate=False)
            self.start(db)
            main_sampler.sample(db,{})
            assert not db.execute('SELECT 1 FROM market_opportunity_revision').fetchone()
            assert not db.execute('SELECT 1 FROM availability_observation').fetchone()

    async def test_verified_skip_does_not_end_the_positive_interval(self):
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
