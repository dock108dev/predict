"""Real publication, isolated transports and an independent source census."""
from datetime import timedelta
from fractions import Fraction as F
from io import BytesIO

from app.comparison.paper_rules import DEFAULTS
from app.research import availability_report
from app.research.workspace import SelectionError
from app.storage import availability, market_opportunities, paper_configuration
from scripts.reconcile_market_opportunities import evaluate
from tests.latest_board_fixture import LatestBoardFixture
from tests.main_first_fixture import now, publish


class PaperReviewer(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            db.execute("""TRUNCATE availability_run, paper_rule, ev_experiment_game, native_trading_offer,
                native_trading_snapshot, current_event, sgo_quote_revision CASCADE""")

    async def test_window_edit_reprices_at_one_cut(self):
        with self.connect() as db:
            publish(db, minutes=120, alternate=False)
            rid = availability.control(db, 'start_reviewer', None, '0')['run_id']
            packet = db.execute("SELECT id,accepted_at FROM market_delivery").fetchone()
            assert market_opportunities.maintain(db)
            first, = db.execute("SELECT * FROM market_opportunity_revision").fetchall()
            assert first['status'] == 'main_not_open', first['original']['markets']
            assert not first['purchase_range'] and first['original']['markets']['local'] == 'consistent'
            assert not db.execute("SELECT 1 FROM availability_observation").fetchall()
            draft = dict(DEFAULTS, main_minutes=130)
            with db.transaction():
                preview = paper_configuration.change(db, 'preview_rules', rid, '0', draft)
                assert (preview['before'], preview['after']) == (0, 1)
            assert paper_configuration.latest(db)[0] == '0'
            applied = paper_configuration.change(db, 'apply_rules', rid, '0', draft)
            self.assertRaises(SelectionError, paper_configuration.change, db, 'apply_rules', rid, '0', draft)
            update = db.execute("SELECT id,accepted_at FROM market_delivery").fetchone()
        with self.connect() as db:
            assert market_opportunities.maintain(db)
            rows = db.execute("SELECT * FROM market_opportunity_revision ORDER BY id").fetchall()
            assert len(rows) == 2
            prior, latest = rows
            assert prior['opportunity_id'] == latest['opportunity_id']
            assert latest['purchase_range'] and latest['status']=='checking', latest['status']
            assert latest['original']['markets']['rule_id'] == applied['rule_id']
            self.assertRaises(SelectionError, paper_configuration.change, db, 'apply_rules', rid, applied['rule_id'], DEFAULTS)
            availability.control(db,'stop',rid)
            market_opportunities.maintain(db)
            with db.transaction():
                report = availability_report.read(db,run_id=rid)
                cut = report['market_opportunities']['cut']
                blob = availability_report.snapshot(db,rid,cut=cut)
            transitions = [dict(game=first['game'],venue='kalshi',offer_id=first['offer_id'],
                cause=f"{kind}:{item['id']}:0",observed_at=item['accepted_at'].isoformat(),
                terms=kind, eligible=True, expected_profit='2', debit='48',purchase_range=kind=='rules')
                for kind, item in [('start',packet), ('rules',update)]]
            audit = evaluate(BytesIO(blob),dict(run_id=rid,cut=cut,transitions=transitions))
            assert not audit['missing'] and not audit['unsupported']

    async def test_repeat_corroboration_reentry_window_and_filters(self):
        from email.utils import format_datetime
        from app.storage import native_trading, market_delivery
        from app.research.market_opportunities import scoped_csv
        from app.storage.paper_validation import local_check

        with self.connect() as db:
            kickoff = publish(db, minutes=120, alternate=False, price='.49', qty='1')
            rid = availability.control(db,'start_reviewer',None)['run_id']
            market_opportunities.maintain(db)
            head = db.execute('SELECT book,record FROM native_trading_offer').fetchone()

            def update(seq,price,quantity):
                at = now()
                book = dict(head['book'],_record=head['record'],sequence=seq+200,received_at=at.isoformat(),
                            source_at=at.isoformat(),levels=[dict(price=price,quantity=quantity)],
                            receipts=[dict(status=200,received_at=at.isoformat(),date=format_datetime(at,usegmt=True))])
                assert native_trading.publish(db,{0:book},at=at)['published']==1
                market_opportunities.maintain(db)

            update(1,'.49','1')
            first, = db.execute('SELECT * FROM market_opportunity_revision').fetchall()
            assert first['corroboration'] and not first['purchase_range']
            assert first['original']['markets']['local']=='consistent'
            bad = first['original']
            bad['markets']['fee']='100'
            assert local_check(bad,first['observed_at'])=='contradiction'
            update(2,'.50','1')
            update(3,'.48','50')
            assert not db.execute('SELECT 1 FROM availability_observation').fetchone()
            with db.transaction():
                report = availability_report.read(db,run_id=rid,opportunity_filters={
                    'search':'Over 7.5','min_quantity':'50','min_ev':'4','sport':'basketball','role':'main',
                    'min_odds':'100','max_odds':'120','league':'NBA','sort':'ev','checked':'missing'})
                ledger = report['market_opportunities']
                current, = ledger['rows']
                assert current['opportunity_id']!=str(first['opportunity_id'])
                assert len(scoped_csv(db,rid,ledger['cut'],ledger['filters']).splitlines())==2
            run = dict(availability.active_run(db),rules=DEFAULTS,rule_id='0')
            with db.transaction():
                assert market_delivery.drain(db,run,kickoff-timedelta(minutes=60))
            revised = db.execute('SELECT * FROM market_opportunity_revision WHERE closed_at IS NULL').fetchone()
            assert str(revised['opportunity_id'])==current['opportunity_id'] and revised['purchase_range']
            assert revised['observed_at']==kickoff-timedelta(minutes=60)
            with db.transaction():
                assert market_delivery.drain(db,run,kickoff-timedelta(minutes=5))
                closed, = db.execute('SELECT * FROM market_opportunity_revision WHERE closed_at IS NULL').fetchall()
                assert closed['status']=='purchase_closed' and not closed['purchase_range']
                assert closed['opportunity_id']==revised['opportunity_id']
                assert market_delivery.drain(db,run,kickoff)
                assert not db.execute('SELECT 1 FROM market_opportunity_revision WHERE closed_at IS NULL').fetchall()
