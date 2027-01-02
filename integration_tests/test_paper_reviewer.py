"""Real publication, isolated transports and an independent source census."""
from datetime import timedelta
from email.utils import format_datetime
from fractions import Fraction as F
from io import BytesIO

from app.storage import paper_control
from app.comparison.paper_rules import DEFAULTS
from app.research import availability_report
from app.research.workspace import SelectionError
from app.storage import availability, availability_checks, market_opportunities, native_trading, paper_configuration
from scripts.reconcile_market_opportunities import evaluate
from tests.latest_board_fixture import LatestBoardFixture
from tests.main_first_fixture import now, publish, response, transport, verify


def update_offer(db, seq, price, quantity):
    head = db.execute('SELECT book,record FROM native_trading_offer').fetchone()
    at = now()
    book = dict(head['book'], _record=head['record'], sequence=seq+200, received_at=at.isoformat(),
                source_at=at.isoformat(), levels=[dict(price=price, quantity=quantity)],
                receipts=[dict(status=200, received_at=at.isoformat(), date=format_datetime(at, usegmt=True))])
    assert native_trading.publish(db, {0:book}, at=at)['published'] == 1
    market_opportunities.maintain(db)


async def fail_comparison(db):
    # The independently fetched ask is .48, above the posted .47 limit.
    async with transport(response) as native:
        await verify(db, native)
    last = db.execute("""SELECT o.disposition, o.result#>>'{sportsbook,credits}' AS credits, p.status
        FROM availability_observation o JOIN verified_paper_attempt p ON p.observation_id=o.id
        ORDER BY o.id DESC LIMIT 1""").fetchone()
    assert last == dict(disposition='price_moved', credits='1', status='abstained'), last


class PaperReviewer(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            db.execute("""TRUNCATE availability_run, paper_rule, ev_experiment_game, native_trading_offer,
                native_trading_snapshot, current_event, sgo_quote_revision CASCADE""")

    async def test_window_edit_reprices_at_one_cut(self):
        with self.connect() as db:
            publish(db, minutes=120, alternate=False)
            native, = db.execute('SELECT id,canonical_game_id FROM native_trading_offer').fetchall()
            rid = paper_control.command(db, 'enable', None, '0')['run_id']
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
            assert latest['evidence_id'] and not prior['evidence_id']
            import psycopg
            for query in ('UPDATE market_opportunity_revision SET evidence_id=NULL WHERE evidence_id IS NOT NULL',
                          'UPDATE market_opportunity_revision SET evidence_id=(SELECT id FROM availability_observation) WHERE evidence_id IS NULL'):
                with self.assertRaises(psycopg.errors.CheckViolation), db.transaction():
                    db.execute(query)
            self.assertRaises(SelectionError, paper_configuration.change, db, 'apply_rules', rid, applied['rule_id'], DEFAULTS)
            paper_control.command(db, 'stop', rid)
            market_opportunities.maintain(db)
            with db.transaction():
                report = availability_report.read(db,run_id=rid)
                assert report['market_opportunities']==availability_report.read(db,run_id=rid,offers_only=True)['market_opportunities']
                # The visible interval spans a standalone detection and one
                # sharing its first admission. Both need the full inputs.
                interval, = report['market_opportunities']['rows']
                originals = db.execute("""SELECT id,evidence FROM paper_revision_evidence
                    WHERE run_id=%s ORDER BY id""", (rid,)).fetchall()
                for change, saved in zip(interval['revisions'], originals, strict=True):
                    body = saved['evidence']
                    assert change['id'] == str(saved['id'])
                    assert change['markets'] == body['markets']
                    assert change['terms'] == body['row']['liquidity']
                    assert change['reference'] == body['reference']
                    assert change['revision'] == body['row']['revision']
                    assert change['quantity'] == body['book']['levels'][0]['quantity']
                cut = report['market_opportunities']['cut']
                blob = availability_report.snapshot(db,rid,cut=cut)
            transitions = [dict(game=native['canonical_game_id'],venue='kalshi',offer_id=native['id'],
                cause=f"{kind}:{item['id']}:0",observed_at=item['accepted_at'].isoformat(),
                terms=kind, eligible=True, expected_profit='2', debit='48',purchase_range=kind=='rules')
                for kind, item in [('start',packet), ('rules',update)]]
            audit = evaluate(BytesIO(blob),dict(run_id=rid,cut=cut,transitions=transitions))
            assert not audit['missing'] and not audit['unsupported']
            from datetime import timezone
            transitions[0]['observed_at'] = packet['accepted_at'].astimezone(timezone.utc).isoformat()
            assert audit==evaluate(BytesIO(blob),dict(run_id=rid,cut=cut,transitions=transitions))
            source = dict(run_id=rid,cut=cut,transitions=transitions[:1])
            assert evaluate(BytesIO(blob),source)['unsupported']
            for patch in (dict(observed_at='wrong'),dict(venue='wrong')):
                source['transitions'] = [dict(transitions[0],**patch),transitions[1]]
                self.assertRaises(ValueError,evaluate,BytesIO(blob),source)

    async def test_repeat_corroboration_reentry_window_and_filters(self):
        from app.storage import market_delivery
        from app.research.market_opportunities import scoped_csv
        from app.storage.paper_validation import local_check

        with self.connect() as db:
            kickoff = publish(db, minutes=120, alternate=False, price='.49', qty='1')
            rid = paper_control.command(db, 'enable', None, '0')['run_id']
            market_opportunities.maintain(db)
            update_offer(db,1,'.49','1')
            first, = db.execute('SELECT * FROM market_opportunity_revision').fetchall()
            assert first['corroboration'] and not first['purchase_range']
            assert first['original']['markets']['local']=='consistent'
            assert first['reference_digest'] is not None
            bad = db.execute('SELECT evidence FROM paper_revision_evidence').fetchone()['evidence']
            assert local_check(bad, first['observed_at']) == 'consistent'
            with self.assertRaisesRegex(Exception, 'damaged paper reference'):
                db.execute("""SELECT public.restore_paper_reference(original,reference_digest,'{}')
                    FROM market_opportunity_revision""").fetchone()
            bad['markets']['fee']='100'
            assert local_check(bad,first['observed_at'])=='contradiction'
            update_offer(db,2,'.50','1')
            update_offer(db,3,'.48','50')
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

    async def test_rule_revisions_cannot_reopen_unchanged_comparison(self):
        with self.connect() as db:
            publish(db, alternate=False, price='.47')
            rid = paper_control.command(db, 'enable', None, '0')['run_id']
            market_opportunities.maintain(db)
            await fail_comparison(db)

        with self.connect() as db:
            versions = ['0']
            for draft in (dict(DEFAULTS, leagues=['NBA']), DEFAULTS, dict(DEFAULTS, minimum_quantity=30),
                          dict(DEFAULTS, minimum_quantity=60), DEFAULTS):
                versions.append(paper_configuration.change(db, 'apply_rules', rid, versions[-1], draft)['rule_id'])
                market_opportunities.maintain(db)
                assert not availability_checks.claim_event(db)
            rows = db.execute("""SELECT selection_key, economic_key, status, evidence->>'economic_key' AS retry,
                evidence#>>'{markets,rule_id}' AS version FROM paper_revision_evidence ORDER BY id""").fetchall()
            assert [r['version'] for r in rows] == versions
            assert len({r['economic_key'] for r in rows}) == len(versions)
            assert len({r['selection_key'] for r in rows}) == len({r['retry'] for r in rows}) == 1
            assert all(r['status'] == 'comparison_unchanged' for r in rows[1:])
            assert db.execute('SELECT count(*) AS n FROM availability_observation').fetchone()['n'] == 1
            # A genuinely better price can reopen the comparison. A scope
            # edit on an unchanged partial book must respect the same gate.
            update_offer(db, 1, '.46', '50')
            await fail_comparison(db)
            update_offer(db, 2, '.46', '1')
            await fail_comparison(db)
            paper_configuration.change(db, 'apply_rules', rid, versions[-1], dict(DEFAULTS, leagues=['NBA']))
            market_opportunities.maintain(db)
            assert not availability_checks.claim_event(db)
            assert db.execute('SELECT count(*) AS n FROM availability_observation').fetchone()['n'] == 3

    async def test_first_eligible_liquidity_retries_once(self):
        with self.connect() as db:
            publish(db, alternate=False, price='.47', qty='50')
            draft = dict(DEFAULTS, minimum_quantity=55)
            version = paper_configuration.change(db, 'apply_rules', None, '0', draft)['rule_id']
            rid = paper_control.command(db, 'enable', None, version)['run_id']
            market_opportunities.maintain(db)
            await fail_comparison(db)
            update_offer(db, 1, '.47', '55')
            await fail_comparison(db)
            update_offer(db, 2, '.47', '50')
            update_offer(db, 3, '.47', '60')
            assert not availability_checks.claim_event(db)
            attempts = db.execute("""SELECT original#>'{markets,purchase_range}' AS eligible
                FROM availability_observation ORDER BY id""").fetchall()
            assert [a['eligible'] for a in attempts] == [False, True]

    async def test_exact_tiny_positive_and_uncertain_peer(self):
        from unittest.mock import patch
        from app.comparison import main_first
        from app.storage import native_trading
        from app.storage.market_opportunities import _signals

        with self.connect() as db:
            publish(db, alternate=True)
            rid = paper_control.command(db, 'enable', None,'0')['run_id']
            classify = main_first.classify

            def missing(record, ref, inputs, at):
                result = classify(record,ref,inputs,at)
                if result['role']=='alternate':
                    raise ValueError('main_anchor_missing')
                return result

            with patch.object(main_first,'classify',missing):
                market_opportunities.maintain(db)
            rows = db.execute("SELECT status,original FROM market_opportunity_revision").fetchall()
            assert {r['status'] for r in rows}=={'main_anchor_missing','comparison_incomplete'}
            assert not db.execute('SELECT 1 FROM availability_observation').fetchone()
            main = next(r['original'] for r in rows if r['status']=='comparison_incomplete')
            head = dict(view=main['row'],book=main['book'],game_link=main['game_link'],record=main['record'])
            at = now()
            # Author the exact fair pair at the calculator boundary. One
            # American odds point produces less than 0.005% on a 50-cent ask.
            head['book']['levels'][0]['price']='0.50'
            ref = main['reference']
            for q,price in zip(ref['prices'],(-1001,-1000)):
                q['price_american']=price
            probability = F(1001,1101) / (F(1001,1101) + F(1000,1100))
            ref['probability']=str(probability)
            run = dict(id=rid,alternate_odds_limit=500,rules=DEFAULTS,rule_id='0')
            with patch.object(native_trading,'reference',return_value=(ref,at+timedelta(minutes=10),None)), \
                    patch.object(main_first,'classify',return_value=main['classification']):
                original, reason = _signals(run,head,None,at,main['fee_mode'],'tiny')
                assert not reason
                assert 0 < F(original['markets']['ev']) == 2*probability-1 < F('0.00005')
                assert not original['markets']['purchase_range']


class PaperControls(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            db.execute("""TRUNCATE availability_run, paper_rule, data_runtime, paper_campaign,
                ev_experiment_game, native_trading_offer, native_trading_snapshot,
                current_event, sgo_quote_revision CASCADE""")

    async def test_health_does_not_own_enablement_or_clear_a_source_hold(self):
        from psycopg.types.json import Jsonb
        from app.storage import database_roles

        with self.connect() as db:
            with db.transaction():
                db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                state = paper_control.read(db)
            assert state['can_enable'] and state['rules'] == DEFAULTS
            assert not state['enabled'] and not state['can_proceed'] and not state['expected_run']
            for retired in ('start', 'start_paper', 'start_main', 'start_markets', 'start_reviewer'):
                self.assertRaises(SelectionError, paper_control.command, db, retired, None, '0')
            self.assertRaises(SelectionError, paper_control.command, db, 'enable', None, '1')
            assert not availability.active_run(db)
            with db.transaction(force_rollback=True):
                paper_control.command(db, 'enable', None, '0')
            assert not availability.active_run(db)
            rid = paper_control.command(db, 'enable', None, '0')['run_id']
            state = paper_control.read(db)
            assert state['enabled'] and not state['can_enable'] and not state['can_proceed']
            assert (state['worker'], state['collection']) == ('unavailable', 'unavailable')
            lanes = {key: dict(state='receiving') for key in
                     ('kalshi_rest', 'polymarket_us_rest', 'polymarket_us_stream', 'sportsgameodds')}
            status = dict(worker_health=dict(quote_lanes=lanes))
            db.execute("""INSERT INTO data_runtime
                (runtime_id,owner_pid,started_at,heartbeat_at,state,config,source_status,dispatch,status,fingerprint)
                VALUES ('paper',1,now(),now(),'running','{}','{}',true,%s,'fixture')""", (Jsonb(status),))
            db.execute("UPDATE availability_run SET worker_at=now()-interval '10 minutes'")
            stale = paper_control.read(db)
            assert (stale['worker'], stale['collection']) == ('stale', 'active')
            assert stale['enabled'] and not stale['can_proceed']
            db.execute('UPDATE availability_run SET worker_at=now(),pressure=true')
            assert paper_control.read(db)['pressure']
            db.execute('UPDATE availability_run SET pressure=false')
            assert paper_control.read(db)['can_proceed']
            with db.transaction(force_rollback=True):
                db.execute("""UPDATE data_runtime SET paused_sources='["kalshi"]'""")
                assert paper_control.read(db)['can_proceed']
                db.execute("""UPDATE data_runtime SET paused_sources='["kalshi","polymarket_us"]'""")
                assert not paper_control.read(db)['can_proceed']
                db.execute("""UPDATE data_runtime SET paused_sources='[]'""")
                db.execute("""INSERT INTO current_row_state(kind,identity,state,received_at)
                    VALUES ('source','sportsgameodds','{"state":"accounting_hold"}',now()::text)""")
                interrupted = paper_control.read(db)
                assert interrupted['collection'] == 'active' and not interrupted['can_proceed']
                assert any('reference interrupted' in msg for msg in interrupted['blockers'])
            status['sources'] = [dict(provider='sportsgameodds', metrics=dict(objects=dict(paused=True, held=3)))]
            hold = db.execute("""UPDATE data_runtime SET paused_sources='["kalshi"]',status=%s
                RETURNING paused_sources,status""", (Jsonb(status),)).fetchone()
            database_roles.enable(db)
            db.execute('SET ROLE predict_web')
            blocked = paper_control.read(db)
            assert blocked['health']['kalshi_rest'] == 'paused' and blocked['held_objects'] == 3
            assert not blocked['can_proceed'] and any('credit hold' in msg for msg in blocked['blockers'])
            paper_control.command(db, 'stop', rid)
            state = paper_control.read(db)
            assert state['can_enable'] and not state['enabled']
        with self.connect() as db:
            second = paper_control.command(db, 'enable', rid, '0')['run_id']
            self.assertRaises(SelectionError, paper_control.command, db, 'stop', rid)
            self.assertRaises(SelectionError, paper_control.command, db, 'enable', rid, '0')
            self.assertRaises(SelectionError, paper_configuration.change, db,
                              'apply_rules', rid, '0', dict(DEFAULTS, main_minutes=90))
            assert paper_control.read(db)['expected_run'] == second
            assert db.execute('SELECT paused_sources,status FROM data_runtime').fetchone() == hold
            assert not db.execute('SELECT 1 FROM execution_control').fetchone()

    async def test_active_schedule_and_legacy_checks_require_separate_stops(self):
        from app.research import paper_campaigns
        from tests.availability_fixture import legacy_control

        with self.connect() as db:
            prior = legacy_control(db, 'start_markets', None)['run_id']
            db.execute("""INSERT INTO paper_campaign(id, payload, payload_bytes) VALUES
                ('scheduled', '{"name":"Prices","start_date":"2001-01-01","end_date":"2099-01-01"}', 70)""")
            old = paper_control.read(db)
            assert old['legacy'] == 'Markets' and old['worker'] == 'unavailable'
            assert not old['enabled'] and not old['can_enable']
            self.assertRaises(SelectionError, paper_control.command, db, 'enable', prior, '0')
            assert paper_control.read(db)['expected_run'] == prior
            paper_control.command(db, 'stop', prior)
            stopped = paper_control.read(db)
            assert not stopped['legacy'] and not stopped['can_enable']
            assert [row['name'] for row in stopped['schedules']] == ['Prices']
            self.assertRaises(SelectionError, paper_control.command, db, 'enable', prior, '0')
            paper_campaigns.retire(db, 'scheduled', dict(cutoff_at=None))
            assert paper_control.read(db)['can_enable']

    async def test_legacy_purchase_blocks_reviewer_before_any_new_dispatch(self):
        from app.collection import availability_worker
        from app.storage import availability_jobs, verified_paper, paper_game
        from tests.availability_fixture import legacy_control

        with self.connect() as db:
            publish(db, alternate=False)
            prior = legacy_control(db, 'start_markets', None)['run_id']
            market_opportunities.maintain(db)
            async with transport(response) as native:
                await verify(db, native)
                job = verified_paper.claim(db, 'kalshi')
                assert job
                await availability_worker._verify_one(db, native, job)
            first = db.execute('SELECT * FROM verified_paper_attempt').fetchone()
            assert first['status'] == 'filled' and not first['grade']
            paper_control.command(db, 'stop', prior)
            market_opportunities.maintain(db)
        with self.connect() as db:
            original = job['original']
            replacement = dict(original, record=dict(original['record'], event=dict(
                original['record']['event'], id='replacement')), game_link=dict(
                original['game_link'], canonical_game_id='new', sgo_event_id='other'))
            assert paper_game.purchased(db, [replacement])
            later = (now() + timedelta(days=2)).isoformat()
            rematch = dict(replacement, game_link=dict(replacement['game_link'], native_start=later,
                           sgo_start=later, sgo_prior_start=None, sgo_original_start=None))
            assert not paper_game.purchased(db, [rematch])
            current = paper_control.command(db, 'enable', prior, '0')['run_id']
            assert market_opportunities.maintain(db)
            assert db.execute('SELECT status FROM market_opportunity_revision WHERE run_id=%s',
                              (current,)).fetchone()['status'] == 'already_filled'
            assert not availability_checks.claim_event(db) and not availability_jobs.claim(db, 'kalshi')
            assert not verified_paper.claim(db, 'kalshi')
            assert db.execute('SELECT * FROM verified_paper_attempt').fetchall() == [first]
            assert not db.execute('SELECT 1 FROM paper_game_claim').fetchall()


class DeliveryRecovery(LatestBoardFixture):
    async def asyncSetUp(self):
        from app.storage import database_roles
        with self.connect() as db:
            database_roles.enable(db)
            db.execute("""TRUNCATE availability_run, paper_rule, ev_experiment_game, native_trading_offer,
                native_trading_snapshot, current_event, sgo_quote_revision, data_runtime, current_row_state CASCADE""")

    def queue(self, db, size, *, alternate=False):
        from psycopg.types.json import Jsonb
        from app.storage import market_delivery

        checked = now()
        publish(db, alternate=alternate, at=checked)
        lane = dict(state='unavailable')
        status = dict(worker_health=dict(quote_lanes=dict(sportsgameodds=lane, kalshi_rest=dict(state='receiving'))))
        db.execute("""INSERT INTO data_runtime
            (runtime_id,owner_pid,started_at,heartbeat_at,state,config,source_status,dispatch,status,fingerprint)
            VALUES ('paper',1,now(),now(),'running','{}','{}',true,%s,'fixture')""", (Jsonb(status),))
        rid = paper_control.command(db, 'enable', None, '0')['run_id']
        for _ in range(15):
            market_delivery.revalue(db, now(), 'sportsbook')
        lane.update(state='receiving', interrupted_through=(checked-timedelta(seconds=1)).isoformat())
        db.execute('UPDATE data_runtime SET status=%s', (Jsonb(status),))
        for index in range(size-16):
            if index % 16 == 0:
                db.execute('UPDATE data_runtime SET heartbeat_at=clock_timestamp()')
            market_delivery.revalue(db, now(), 'sportsbook')
        packets = db.execute('SELECT id,predecessor FROM market_delivery ORDER BY id').fetchall()
        assert len(packets) == size
        for end in (8, 16):
            assert market_opportunities.maintain(db)
            assert self.positions(db, rid) == (packets[end-1]['id'], packets[-1]['id'])
            assert not db.execute('SELECT 1 FROM availability_observation').fetchone()
        return rid, packets

    def positions(self, db, rid):
        return tuple(r['position'] for r in db.execute("""SELECT position FROM market_delivery_cursor
            WHERE run_id=%s AND lane='shared' ORDER BY endpoint""", (rid,)))

    async def fill(self, db, rid):
        from app.collection import availability_worker
        from app.storage import verified_paper

        async with transport(response) as native:
            await verify(db, native)
            job = verified_paper.claim(db, 'kalshi')
            assert job
            await availability_worker._verify_one(db, native, job)
        assert market_opportunities.maintain(db)
        assert not availability_checks.claim_event(db)
        assert not verified_paper.claim(db, 'kalshi')
        observation, = db.execute("""SELECT run_id::text,result#>>'{sportsbook,credits}' AS credits
            FROM availability_observation""").fetchall()
        assert observation == dict(run_id=rid, credits='1')
        trade, = db.execute('SELECT status,reason FROM verified_paper_attempt').fetchall()
        assert trade['status'] == 'filled', trade

    async def test_interruption_restart_drains_in_order_and_fills_once(self):
        with self.connect() as db:
            rid, packets = self.queue(db, 259)
        with self.connect() as db:
            for end in range(24, len(packets)+8, 8):
                db.execute('UPDATE data_runtime SET heartbeat_at=clock_timestamp()')
                assert market_opportunities.maintain(db)
                assert not db.execute('SELECT * FROM market_delivery_gap').fetchall(), self.positions(db, rid)
                assert self.positions(db, rid) == (packets[min(end, len(packets))-1]['id'], packets[-1]['id'])
                if end < len(packets):
                    assert not db.execute('SELECT 1 FROM availability_observation').fetchone()
            await self.fill(db, rid)

    async def test_rejected_event_at_exact_check_excludes_both_venues(self):
        from app.storage import current_row_state
        from integration_tests.test_main_contention import add_poly

        with self.connect() as db:
            checked = now()
            kickoff = publish(db, at=checked, alternate=False)
            add_poly(db, kickoff)
            current_row_state.source_status(db.execute, 'sportsgameodds', dict(state='available'), checked)
            rid = paper_control.command(db, 'enable', None, '0')['run_id']
            event = dict(event_id='game', league='NBA', received_at=checked.isoformat(), starts_at=kickoff.isoformat())
            with db.transaction():
                assert current_row_state.reject_reference(db, event, 'fixture')
            assert market_opportunities.maintain(db)
            assert not db.execute('SELECT * FROM market_delivery_gap').fetchall()
            consumed, published = self.positions(db, rid)
            assert consumed == published
            assert not db.execute('SELECT 1 FROM availability_observation').fetchone()
            assert not availability_checks.claim_event(db)
            closed = db.execute('SELECT count(*) n FROM market_opportunity_revision WHERE closed_at IS NOT NULL')
            assert closed.fetchone()['n'] == 2

    async def test_later_event_barrier_supersedes_global_before_admission(self):
        from app.storage import current_row_state, market_delivery

        with self.connect() as db:
            rid, _ = self.queue(db, 17)
            at = now()
            current_row_state.source_status(db.execute, 'sportsgameodds', dict(state='available'), at)
            event = dict(event_id='game', league='NBA', received_at=at.isoformat(),
                         starts_at=(at+timedelta(minutes=25)).isoformat())
            with db.transaction():
                assert current_row_state.reject_reference(db, event, 'fixture')
            packet = db.execute("SELECT * FROM market_delivery WHERE source='reference_rejected'").fetchone()
            head, = market_delivery._unpack(packet)['heads']
            assert head['reference_barrier'] == at.isoformat()
            market_delivery.revalue(db, now(), 'sportsbook')
            assert market_opportunities.maintain(db)
            assert not market_delivery.blocked(db, rid) and not market_delivery.pending(db, rid)
            assert not availability_checks.claim_event(db)
            assert not db.execute('SELECT 1 FROM market_opportunity_revision WHERE closed_at IS NULL').fetchone()

    async def test_legacy_cutoff_uses_earliest_required_side_and_receipt_fallback(self):
        from unittest.mock import DEFAULT, patch
        from app.storage import current_row_state, market_delivery
        from tests.availability_fixture import legacy_control

        with self.connect() as db:
            at = now()
            start = publish(db, at=at, alternate=False)
            current_row_state.source_status(db.execute, 'sportsgameodds', dict(state='available'), at)
            event = dict(event_id='other', league='NBA', starts_at=start.isoformat(), received_at=at.isoformat())
            with db.transaction():
                assert current_row_state.reject_reference(db, event, 'fixture')
            rid = legacy_control(db, 'start_markets', None)['run_id']
            packet = db.execute('SELECT * FROM market_delivery').fetchone()
            state = market_delivery._unpack(packet)
            head, = state['heads']
            assert 'reference_barrier' not in head
            later = (at+timedelta(microseconds=1)).isoformat()
            earlier = (at-timedelta(microseconds=1)).isoformat()
            for clock, allowed in ((earlier, False), (at.isoformat(), False), (None, False), (later, True)):
                with db.transaction(force_rollback=True):
                    head['reference_barrier'] = at.isoformat()
                    data, digest = market_delivery._pack(state)
                    db.execute('UPDATE market_delivery SET witness=%s,digest=%s', (data, digest))
                    # Only vary the cutoff lookup. The valuation still sees the real reciprocal pair.
                    evidence = dict(required_input_prices=[dict(checked_at=later), dict(received_at=clock)],
                                    prices=[dict(checked_at=later)])
                    with patch.object(native_trading, 'reference', wraps=native_trading.reference,
                                      side_effect=[(evidence, None, None), DEFAULT]):
                        assert market_delivery.drain(db, availability.active_run(db), now())
                    assert not market_delivery.blocked(db, rid)
                    assert bool(db.execute('SELECT 1 FROM market_opportunity_revision').fetchone()) == allowed

    async def test_installed_default_respects_collection_and_durable_stop(self):
        import asyncio
        from unittest.mock import patch
        from aiohttp import web
        from app.dashboard import research_workspace_api

        def web_connection():
            conn = self.connect()
            conn.execute('SET ROLE predict_web')
            return conn

        with self.connect() as db:
            assert paper_control.ensure_running(db) is None
            db.execute("""INSERT INTO data_runtime
                (runtime_id,owner_pid,started_at,heartbeat_at,state,config,source_status,dispatch,status,
                 fingerprint,global_stopped)
                VALUES ('paper',1,now(),now(),'running','{}','{}',true,'{}','fixture',true)""")
            assert paper_control.ensure_running(db) is None
            with db.transaction(force_rollback=True):
                db.execute('SET LOCAL ROLE predict_web')
                assert paper_control.read(db)['automatic']
                paper_control.command(db, 'stop', None)
                assert not paper_control.read(db)['automatic']
                assert not availability.active_run(db)
                assert not db.execute('SELECT 1 FROM market_delivery').fetchone()
            db.execute('UPDATE data_runtime SET global_stopped=false')
            with self.connect() as writer, writer.transaction():
                writer.execute('SELECT pg_advisory_xact_lock_shared(%s)', (native_trading.PUBLICATION_LOCK,))
                assert paper_control.ensure_running(db) is None
            # Start and shut down the actual installed task without opening a browser.
            app = web.Application()
            app.cleanup_ctx.append(research_workspace_api.continuous_paper)
            app.freeze()
            with patch.object(research_workspace_api, 'connect', web_connection):
                await app.startup()
                try:
                    async with asyncio.timeout(5):
                        while not (run := availability.active_run(db)):
                            await asyncio.sleep(0.02)
                finally:
                    await app.cleanup()
            with db.transaction():
                db.execute('SET LOCAL ROLE predict_web')
                rid = str(run['id'])
                assert paper_control.ensure_running(db) is None
                self.assertRaises(SelectionError, paper_control.command, db, 'stop', None)
                paper_control.command(db, 'stop', rid)
        with self.connect() as db:
            assert paper_control.ensure_running(db) is None
            assert not availability.active_run(db)

    async def test_pre_fix_halt_continues_once_from_fresh_offers(self):
        from unittest.mock import patch
        from app.storage import main_measurements, market_delivery, verified_paper
        from app.dashboard import paper_support

        def retained(db):
            return [db.execute(f'SELECT * FROM {table} WHERE run_id=%s ORDER BY 1,2,3', (rid,)).fetchall()
                    for table in ('market_delivery', 'market_delivery_timer', 'market_delivery_cursor',
                                  'market_delivery_gap', 'availability_gap')]

        with self.connect() as db:
            rid, _ = self.queue(db, 19)
            # Reproduce the old lookup with only the pre-173 fields recorded.
            with patch.object(market_delivery, '_context', side_effect=ValueError()), patch.object(
                    market_delivery, '_reference_checked_at',
                    lambda ref: getattr(native_trading, '_reference_checked_at')(ref)):
                assert market_opportunities.maintain(db)
            original = retained(db)
            assert len(original[0]) == 3
            assert original[3][0]['reason'] == 'delivery_AttributeError'
            assert original[4][0]['reason'] == 'delivery_halted'
        with self.connect() as db:
            for _ in range(3):
                assert market_opportunities.maintain(db)
                market_delivery.revalue(db, now(), 'sportsbook')
            assert retained(db) == original
            assert not availability_checks.claim_event(db) and not verified_paper.claim(db, 'kalshi')
            assert not db.execute('SELECT 1 FROM availability_observation').fetchone()
            db.execute('UPDATE availability_run SET worker_at=now()')
            state = paper_control.read(db)
            assert state['enabled'] and state['worker'] == 'fresh' and state['halted_at'] and not state['can_proceed']
            assert main_measurements.reviewer_storage(db)['reservations'] == 0
            for guard in (patch.object(market_delivery, 'DELIVERY_LIMIT', 1),
                          patch.object(main_measurements, 'BUDGET', main_measurements.WINDOW_POOL)):
                with guard, self.assertRaises(SelectionError):
                    paper_control.ensure_running(db)
                assert str(availability.active_run(db)['id']) == rid
                assert retained(db) == original
            db.execute("""UPDATE data_runtime SET paused_sources='["kalshi"]',heartbeat_at=now()""")
            with db.transaction():
                db.execute('SET LOCAL ROLE predict_web')
                new = paper_control.ensure_running(db)
                assert new and new != rid
                assert paper_control.ensure_running(db) is None
                assert not db.execute('SELECT 1 FROM market_delivery WHERE run_id=%s', (new,)).fetchone()
            self.assertRaises(SelectionError, paper_control.command, db, 'stop', rid)
            assert market_opportunities.maintain(db)
            assert not availability_checks.claim_event(db)
            assert paper_control.read(db)['health']['kalshi_rest'] == 'paused'
            db.execute("UPDATE data_runtime SET paused_sources='[]',heartbeat_at=now()")
            update_offer(db, 1, '.48', '51')
            assert db.execute('SELECT 1 FROM availability_observation').fetchone(), db.execute(
                'SELECT status FROM market_opportunity_revision').fetchall()
            await self.fill(db, new)
        with self.connect() as db:
            before = main_measurements.reviewer_storage(db)
            for _ in range(6):
                assert market_opportunities.maintain(db)
            after = main_measurements.reviewer_storage(db)
            assert after['delivery'] == before['delivery'] and after['decision'] == before['decision']
            assert after['delivery']['used_bytes'] == market_delivery.queue_usage(db)['bytes']
            assert after['delivery']['used_bytes'] < after['physical_delivery_bytes'] <= after['decision']['used_bytes']
            assert after['delivery']['remaining_bytes'] and after['decision']['remaining_bytes']
            assert retained(db) == original
            with db.transaction():
                db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                saved = paper_support.read(db, dict(run=rid))
                assert saved['period']['stopped_at']
                assert saved['delivery']['pending'] and saved['delivery']['gap']['context'] is None
                assert saved['gaps'][0]['missed'] is None and saved['gaps'][0]['recorded_missed'] == 0
                assert not paper_support.read(db, dict(run=new))['delivery']['gap']
            assert not availability_checks.claim_event(db) and not verified_paper.claim(db, 'kalshi')
            market_delivery._gap(db, new, now(), AttributeError(), dict(operation='consumer', stage='read'))
            availability.gap(db, availability.active_run(db), 'all', 'delivery_halted')
            db.execute('UPDATE data_runtime SET heartbeat_at=clock_timestamp()')
            assert paper_control.ensure_running(db) is None
            assert str(availability.active_run(db)['id']) == new

    async def test_automatic_period_keeps_prior_paid_check_and_allows_price_change(self):
        from app.storage import market_delivery

        with self.connect() as db:
            rid, _ = self.queue(db, 16)
            update_offer(db, 1, '.47', '50')
            await fail_comparison(db)
            market_delivery._gap(db, rid, now(), market_delivery.DeliveryFault('decision_capacity'),
                                 dict(operation='consumer', stage='budget'))
            availability.gap(db, availability.active_run(db), 'all', 'delivery_halted')
            market_opportunities.maintain(db)
            new = paper_control.ensure_running(db)
            assert new and new != rid
            market_delivery.revalue(db, now(), 'sportsbook')
            market_opportunities.maintain(db)
            assert db.execute("SELECT status FROM market_opportunity_revision WHERE run_id=%s",
                              (new,)).fetchone()['status'] == 'comparison_unchanged'
            assert not availability_checks.claim_event(db)
            update_offer(db, 3, '.46', '50')
            await fail_comparison(db)
            assert db.execute('SELECT count(*) n FROM availability_observation').fetchone()['n'] == 2

    async def test_daily_boundary_waits_for_idle_and_retains_unchanged_gate(self):
        from app.storage import market_delivery

        with self.connect() as db:
            rid, _ = self.queue(db, 16)
            update_offer(db, 1, '.47', '50')
            await fail_comparison(db)
            assert not paper_control.ensure_running(db)
            db.execute("UPDATE availability_run SET started_at=started_at-interval '25 hours' WHERE id=%s", (rid,))
            assert not paper_control.ensure_running(db)  # open offer or timer
            # Advance to a quiet slate with no pending timers or open offers.
            with db.transaction():
                run = dict(availability.active_run(db), rules=DEFAULTS, rule_id='0')
                assert market_delivery.drain(db, run, now()+timedelta(days=1))
            assert market_delivery.drained(db, rid)
            with db.transaction(force_rollback=True):
                availability.gap(db, run, 'all', 'source_paused')
                assert not paper_control.ensure_running(db)
            with db.transaction():
                db.execute('SET LOCAL ROLE predict_web')
                new = paper_control.ensure_running(db)
                assert new and new != rid
                assert not paper_control.ensure_running(db)
            market_delivery.revalue(db, now(), 'sportsbook')
            market_opportunities.maintain(db)
            assert not availability_checks.claim_event(db)
            assert db.execute('SELECT count(*) n FROM availability_observation').fetchone()['n'] == 1
            paper_control.command(db, 'stop', new)
            assert not paper_control.ensure_running(db)

    async def test_transient_consumer_retries_same_prefix_and_capture_preserves_gap(self):
        import errno
        from unittest.mock import patch
        import psycopg
        from app.storage import market_delivery, availability_jobs, paper_health

        with self.connect() as db:
            rid, packets = self.queue(db, 18)
            with patch.object(market_delivery, '_apply', side_effect=psycopg.errors.LockNotAvailable()):
                assert market_opportunities.maintain(db)
            assert self.positions(db, rid) == (packets[15]['id'], packets[-1]['id'])
            assert not market_delivery.blocked(db, rid)
            with patch.object(paper_health, 'sample', side_effect=OSError()):
                availability_jobs.maintain(db)
            with patch.object(market_delivery, '_snapshot', side_effect=OSError(errno.EAGAIN, 'retry')):
                market_delivery.revalue(db, now(), 'sportsbook')
            assert not paper_control.ensure_running(db)
            assert market_opportunities.maintain(db)
            assert market_delivery.drained(db, rid)
            assert db.execute('SELECT reason FROM market_delivery_gap').fetchone()['reason'] == 'delivery_transient'
            new = paper_control.ensure_running(db)
            assert new and new != rid
            assert not availability_checks.claim_event(db)

    async def test_capture_then_disk_refusal_must_seal_before_successor(self):
        from unittest.mock import patch
        from app.storage import market_delivery
        from app.collection import current_storage_policy as policy
        from app.collection.odds_http import BudgetStop

        with self.connect() as db:
            rid, packets = self.queue(db, 19)
            with patch.object(market_delivery, 'DELIVERY_LIMIT', 1):
                market_delivery.revalue(db, now(), 'sportsbook')
            with patch.object(policy, 'require_disk_space', side_effect=BudgetStop('current_observation_disk_free_floor')):
                assert market_opportunities.maintain(db)
                assert self.positions(db, rid) == (packets[15]['id'], packets[-1]['id'])
                assert not paper_control.ensure_running(db)
            assert market_opportunities.maintain(db)
            assert market_delivery.drained(db, rid)
            new = paper_control.ensure_running(db)
            assert new and new != rid and not paper_control.ensure_running(db)
            assert not availability_checks.claim_event(db)

    async def test_budget_rollback_retries_prefix_before_reopening(self):
        from unittest.mock import patch
        from app.storage import market_delivery, main_measurements

        with self.connect() as db:
            rid, packets = self.queue(db, 19)
            with patch.object(main_measurements, 'BUDGET', 1):
                for _ in range(2):
                    assert market_opportunities.maintain(db)
                    assert self.positions(db, rid) == (packets[15]['id'], packets[-1]['id'])
                    assert not paper_control.ensure_running(db)
                gap = db.execute('SELECT * FROM market_delivery_gap').fetchone()
                assert gap['reason'] == 'decision_capacity'
                assert gap['context'] == dict(operation='consumer', stage='budget', rolled_back=True)
        with self.connect() as db:
            with db.transaction(force_rollback=True):
                db.execute("UPDATE market_delivery SET digest=sha256('bad'::bytea) WHERE id=%s", (packets[-1]['id'],))
                assert not market_delivery.drain(db, dict(availability.active_run(db), rules=DEFAULTS, rule_id="0"), now())
                assert self.positions(db, rid)[0] == packets[15]['id']
                assert not paper_control.ensure_running(db)
                assert not market_delivery.retryable(db, rid)
            with db.transaction(force_rollback=True):
                availability_run = dict(availability.active_run(db), rules=DEFAULTS, rule_id="0")
                paper_control.command(db, 'stop', rid)
                market_delivery.drain(db, dict(availability_run, stopped_at=now()), now())
                assert not paper_control.ensure_running(db)
            with patch.object(market_delivery, 'DELIVERY_LIMIT', 1):
                assert market_opportunities.maintain(db)
                assert market_delivery.drained(db, rid)
                assert not paper_control.ensure_running(db)
            assert not db.execute('SELECT FROM availability_observation').fetchall()
            assert db.execute('SELECT * FROM market_delivery_gap').fetchone() == gap
            db.execute('UPDATE data_runtime SET heartbeat_at=clock_timestamp()')
            new = paper_control.ensure_running(db)
            assert new and new != rid
            assert not paper_control.ensure_running(db)
            assert not availability_checks.claim_event(db)
            update_offer(db, 1, '.48', '51')
            await self.fill(db, new)

    async def test_capacity_gap_recovers_only_after_this_period_drains(self):
        from unittest.mock import patch
        from app.storage import market_delivery
        from app.dashboard import paper_support

        with self.connect() as db:
            rid, packets = self.queue(db, 17)
            # Model the first recovery. Its predecessor still owns unacknowledged
            # evidence, which continues to count against the shared budget.
            with patch.object(market_delivery, '_apply', side_effect=AttributeError()):
                assert market_opportunities.maintain(db)
            current = paper_control.ensure_running(db)
            assert current and current != rid
            market_delivery.revalue(db, now(), 'sportsbook')
            with patch.object(market_delivery, 'DELIVERY_LIMIT', 1):
                market_delivery.revalue(db, now(), 'sportsbook')
            assert market_delivery.blocked(db, current)
            assert not paper_control.ensure_running(db)
            assert market_opportunities.maintain(db)
            assert market_delivery.drained(db, current)

            def delivery():
                with db.transaction():
                    db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                    return paper_support.read(db, dict(run=current))['delivery']

            original = delivery()
            assert original['gap']['reason'] == 'delivery_capacity'
            context = original['gap']['context']
            assert context['stage'] == 'budget' and context['source'] == 'sportsbook'
            assert context['requested_bytes'] > 0 > context['room_bytes']
            assert original['gap']['packets'] == original['gap']['timers'] == 0
            assert not availability_checks.claim_event(db)
            with db.transaction(force_rollback=True):
                db.execute("""UPDATE market_delivery_cursor SET position=position+1
                    WHERE run_id=%s AND lane='shared' AND endpoint='published'""", (current,))
                assert not paper_control.ensure_running(db)
            with db.transaction(force_rollback=True):
                db.execute('UPDATE data_runtime SET global_stopped=true')
                assert not paper_control.ensure_running(db)
            with db.transaction(force_rollback=True):
                paper_control.command(db, 'stop', current)
                assert not paper_control.ensure_running(db)
            with patch.object(market_delivery, 'DELIVERY_LIMIT', 2 * market_delivery.PACKET_LIMIT):
                assert not paper_control.ensure_running(db)
                assert any('Delivery needs more room' in m for m in paper_control.read(db)['blockers'])
            with db.transaction(force_rollback=True):
                availability.gap(db, availability.active_run(db), 'all', 'delivery_halted')
                assert not paper_control.ensure_running(db)
            assert str(availability.active_run(db)['id']) == current
            db.execute('UPDATE data_runtime SET heartbeat_at=now()')
            with db.transaction():
                db.execute('SET LOCAL ROLE predict_web')
                new = paper_control.ensure_running(db)
                assert new and new != current and not paper_control.ensure_running(db)
                assert market_delivery.drained(db, new)
            assert not availability_checks.claim_event(db)
            assert delivery() == original
            assert db.execute('SELECT id FROM market_delivery WHERE run_id=%s', (rid,)).fetchone()['id'] == packets[-1]['id']
            update_offer(db, 1, '.48', '51')
            await self.fill(db, new)

    async def test_growth_without_fills_and_active_wait_survive_reconnect(self):
        from app.storage import paper_health

        with self.connect() as db:
            rid, _ = self.queue(db, 17)
            db.execute('TRUNCATE paper_storage_sample')
            db.execute("UPDATE market_delivery SET accepted_at=now()-interval '35 seconds'")
            db.execute("UPDATE availability_run SET worker_at=now()")
            with db.transaction():
                db.execute('SET LOCAL ROLE predict_collector')
                paper_health.sample(db, now()-timedelta(days=1))
            db.execute('UPDATE paper_storage_sample SET paper_bytes=paper_bytes-1048576')
        with self.connect() as db, db.transaction():
            db.execute('SET LOCAL ROLE predict_web')
            state = paper_control.read(db)
            pipeline = state['pipeline']
            assert state['expected_run'] == rid and state['worker'] == 'fresh'
            assert state['delivery_delayed'] and not state['can_proceed']
            assert pipeline['packets'] == 1 and pipeline['age_seconds'] >= 35
            assert pipeline['growth']['daily_bytes']['paper_bytes'] >= 1048500
            assert pipeline['growth']['days_left'] is not None

    async def test_slow_turn_preserves_order_and_compact_interruption(self):
        from unittest.mock import patch
        from app.storage import market_delivery
        from app.storage.current_row_state import source_status

        with self.connect() as db:
            publish(db, alternate=True, minutes=90)
            rid = paper_control.command(db, 'enable', None, '0')['run_id']
            source_status(db.execute, 'sportsgameodds', dict(state='unavailable',
                          reason_code='sgo_scan_interrupted'), now().isoformat())
            market_delivery.revalue(db, now(), 'sportsbook')
            first, second = db.execute('SELECT id,octet_length(witness) AS bytes FROM market_delivery ORDER BY id')
            assert second['bytes'] < first['bytes'] // 2, (first, second)
            assert not paper_control.read(db)['delivery_delayed']
            with db.transaction(force_rollback=True):
                db.execute("UPDATE market_delivery SET accepted_at=now()-interval '31 seconds'")
                assert paper_control.read(db)['delivery_delayed']
            with patch.object(market_delivery, 'TURN_SECONDS', 0):
                assert market_opportunities.maintain(db)
            assert not market_delivery.blocked(db, rid)
            assert db.execute('SELECT id FROM market_delivery').fetchall() == [dict(id=second['id'])]
            assert db.execute('SELECT 1 FROM market_opportunity_revision WHERE closed_at IS NULL').fetchone()
            assert not availability_checks.claim_event(db)
            assert market_opportunities.maintain(db)
            assert market_delivery.drained(db, rid)
            status = paper_control.read(db)
            assert not status['delivery_delayed']
            assert status['pipeline']['consumed_at'] and not status['pipeline']['packets']
            assert {r['close_reason'] for r in db.execute('SELECT close_reason FROM market_opportunity_revision')} == {
                'reference_interrupted'}

    async def test_source_outage_invalidates_in_order_without_copying_the_board(self):
        from app.storage import market_delivery
        from app.storage.current_row_state import source_status

        with self.connect() as db:
            publish(db, alternate=True, minutes=90)
            rid = paper_control.command(db, 'enable', None, '0')['run_id']
            assert market_opportunities.maintain(db)
            assert db.execute('SELECT 1 FROM market_delivery_timer').fetchone()
            at = now()
            source_status(db.execute, 'sportsgameodds',
                          dict(state='unavailable', reason_code='sgo_scan_interrupted'), at.isoformat())
            market_delivery.reference_status(db, at)
            packet, = db.execute('SELECT * FROM market_delivery').fetchall()
            assert packet['lane'] == 'authority' and packet['source'] == 'reference_status'
            assert len(packet['witness']) < 256
            assert market_delivery.pending(db, rid, 'any-offer')
            assert market_opportunities.maintain(db)
            assert market_delivery.drained(db, rid)
            assert {r['close_reason'] for r in db.execute('SELECT close_reason FROM market_opportunity_revision')} == {
                'reference_interrupted'}
            source_status(db.execute, 'sportsgameodds', dict(state='available'), now().isoformat())
            market_delivery.reference_status(db, now())
            assert market_delivery.drained(db, rid)
            assert not availability_checks.claim_event(db)
            update_offer(db, 1, '.48', '51')
            assert db.execute('SELECT 1 FROM market_opportunity_revision WHERE closed_at IS NULL').fetchone()

    async def test_rolled_back_member_survives_in_period_and_export(self):
        import json
        from unittest.mock import patch
        from zipfile import ZipFile
        from app.storage import market_delivery
        from app.dashboard import paper_support

        with self.connect() as db:
            rid, _ = self.queue(db, 17, alternate=True)
            market_delivery.revalue(db, now(), 'sportsbook')
            packets = db.execute('SELECT * FROM market_delivery ORDER BY id').fetchall()
            failed = packets[-1]
            assert len(failed['offers']) == 2
            calls = sum(len(p['offers']) for p in packets)
            with patch.object(market_delivery, '_reference_checked_at',
                              side_effect=[now().isoformat()]*(calls-1)+[AttributeError('private input')]):
                assert market_opportunities.maintain(db)
            assert db.execute('SELECT * FROM market_delivery ORDER BY id').fetchall() == packets
            assert not db.execute('SELECT 1 FROM market_opportunity_revision').fetchone()
            assert self.positions(db, rid)[0] == packets[0]['predecessor']
            market_delivery._gap(db, rid, now(), ValueError(), dict(operation='capture', stage='publish'))
        with self.connect() as db, db.transaction():
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            support = paper_support.read(db, dict(run=rid))
            gap = support['delivery']['gap']
            assert gap['context'] == dict(operation='packet', stage='reference_cutoff', rolled_back=True,
                source='sportsbook', lane='shared', packet=failed['id'], predecessor=failed['predecessor'], ordinal=1)
            assert gap['reason'] == 'delivery_AttributeError' and len(json.dumps(gap['context'])) <= 512
            assert 'private input' not in json.dumps(support)
            with ZipFile(BytesIO(availability_report.snapshot(db, rid, cut=support['cut']))) as archive:
                manifest = json.loads(archive.read('manifest.json'))
                assert manifest['frontier'] == support['delivery']
                assert manifest['gaps'] == support['gaps']

    async def test_timer_failure_retains_origin_and_charge(self):
        from app.storage import main_measurements, market_delivery

        with self.connect() as db:
            kickoff = publish(db, alternate=False, minutes=120)
            rid = paper_control.command(db, 'enable', None, '0')['run_id']
            assert market_opportunities.maintain(db)
            timer = db.execute("UPDATE market_delivery_timer SET witness='x' RETURNING *").fetchone()
            assert timer
            with db.transaction():
                assert not market_delivery.drain(db, availability.active_run(db), kickoff)
            gap = db.execute('SELECT * FROM market_delivery_gap').fetchone()
            assert gap['reason'] == 'delivery_damaged'
            assert paper_control.ensure_running(db) is None
            assert gap['context'] == dict(operation='timer', stage='decode', source='start',
                                          timer_origin=timer['origin'], rolled_back=True)
            paper_control.command(db, 'stop', rid)
        with self.connect() as db:
            before = main_measurements.reviewer_storage(db)
            for _ in range(4):
                assert not market_opportunities.maintain(db)
            assert db.execute('SELECT * FROM market_delivery_timer').fetchone() == timer
            assert before['delivery'] == main_measurements.reviewer_storage(db)['delivery']

    async def test_capture_failure_blocks_pending_claim_without_rolling_back_markets(self):
        from unittest.mock import patch
        from app.storage import availability_jobs, main_measurements, market_delivery, verified_paper

        with self.connect() as db:
            publish(db, alternate=False)
            rid = paper_control.command(db, 'enable', None, '0')['run_id']
            assert market_opportunities.maintain(db)
            claim, = availability_checks.claim_event(db)
            assert main_measurements.reviewer_storage(db)['reservations'] > 0
            old = db.execute('SELECT snapshot_id FROM native_trading_offer').fetchone()
            # Exercise a failed optional write inside the actual publication transaction.
            with db.transaction(force_rollback=True), patch.object(market_delivery, '_append',
                    side_effect=AttributeError('private')), patch.object(market_delivery, '_context',
                    return_value={'bad': 'x'*600}):
                at = now()
                head = db.execute('SELECT book,record FROM native_trading_offer').fetchone()
                book = dict(head['book'], _record=head['record'], sequence=201, received_at=at.isoformat(),
                            source_at=at.isoformat(), levels=[dict(price='.45', quantity='50')],
                            receipts=[dict(status=200, received_at=at.isoformat(), date=format_datetime(at, usegmt=True))])
                assert native_trading.publish(db, {0:book}, at=at)['published'] == 1
                assert db.execute('SELECT snapshot_id FROM native_trading_offer').fetchone() != old
                assert db.execute('SELECT reason,context FROM market_delivery_gap').fetchone() == dict(
                    reason='delivery_AttributeError', context=None)
            with patch.object(market_delivery, '_append', side_effect=AttributeError('private')):
                update_offer(db, 1, '.45', '50')
            assert db.execute('SELECT snapshot_id FROM native_trading_offer').fetchone() != old
            gap = db.execute('SELECT * FROM market_delivery_gap').fetchone()
            assert gap['context']['operation'] == 'capture' and gap['context']['source'] == 'exchange'
            assert gap['context']['rolled_back'] and 'packet' not in gap['context']
            assert availability_jobs.allowed(db, claim, sportsbook=True) == 'delivery_gap'
            paper_control.command(db, 'stop', rid)
        with self.connect() as db:
            verified_paper.maintain(db)
            assert not availability_checks.claim_event(db) and not availability_jobs.claim(db, 'kalshi')
            assert not verified_paper.claim(db, 'kalshi')
            assert availability_jobs.allowed(db, claim, sportsbook=True) == 'stopped'
            # Stop leaves room for a late result. Reconcile each unsent leg
            # without dispatch. Repeated completion cannot reopen the decision.
            assert main_measurements.reviewer_storage(db)['reservations'] == 3 * main_measurements.RESULT_LIMIT
            for _ in range(2):
                availability_checks.save(db, claim, 'sportsbook', dict(status='unverified', reason='stopped'))
                availability_checks.save(db, claim, 'exchange', dict(disposition='stopped', requests=[]))
            assert main_measurements.reviewer_storage(db)['reservations'] == 0
            assert db.execute('SELECT disposition,sent_at FROM availability_observation').fetchone() == dict(
                disposition='stopped', sent_at=None)
            assert db.execute('SELECT * FROM market_delivery_gap').fetchone() == gap
