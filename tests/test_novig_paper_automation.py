"""Verify prospective Paper decisions, signed FOK dispatch and recovery."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from fractions import Fraction as F
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch

import pytest

from app.research import execution_framework as execution, experiment, novig_paper_automation as auto, paper_board
from tests.latest_board_fixture import SOCKET
from tests.novig_paper_fixture import PaperVenue, fingerprint, seed, setup_campaign
from tests.test_execution_framework import PHASE_TERMS
from tests.test_paper_first_decision_wave_sql import WaveFixture, committed_rows


def test_full_size_checks_fragmented_fee_rounding_and_strict_ev():
    strategy = dict(target_profit_usd='25', minimum_ev='3/100')
    risk = execution._default_risk(strategy)
    decision = dict(strategy, reference={'fair_probability':'9/10'},
                    book={'ask_price':'3/5'}, cash_commitment_usd='80')
    plan = auto.full_size({F('.60'):10000}, PHASE_TERMS, decision, risk)
    # Even at a .60 buy limit, .50 is the highest possible per-fill fee.
    assert plan['quantity'] == 6378
    gain = F(1,100) - F(6,1000) - F(8,100000)
    assert (plan['quantity'] - 1) * gain < 25 <= plan['quantity'] * gain
    assert F(plan['maximum_cash']) == F('.00608') * plan['quantity']
    assert F(plan['minimum_net_win']) == gain * plan['quantity']
    with pytest.raises(auto.Skip, match='insufficient_depth'):
        auto.full_size({F('.60'):plan['quantity']-1}, PHASE_TERMS, decision, risk)
    with pytest.raises(auto.Skip, match='cost_ceiling'):
        auto.full_size({F('.60'):10000}, PHASE_TERMS, dict(decision,cash_commitment_usd='1'), risk)
    for p in ('103/200', '1/2'):
        with pytest.raises(auto.Skip, match='ev_at_or_below'):
            auto.full_size({F('.50'):10000}, {'preGame':None},
                           dict(decision,reference={'fair_probability':p}), risk)


def test_catalog_roles_use_exact_ordered_labels_for_environment_local_subjects():
    source = dict(roles={'away':'novig:team:alst-prod','home':'novig:team:afa-prod'},
                  subjects={'away':'alst-prod','home':'afa-prod'}, labels={'away':'ALST','home':'AFA'})
    paper = {'away':'novig:team:alst-paper','home':'novig:team:afa-paper'}
    subjects = {'away':'alst-paper','home':'afa-paper'}
    assert auto._participant_basis(source,paper,{'away':'ALST','home':'AFA'},subjects) == (
        'same_ordered_team_labels')
    assert auto._participant_basis(source,paper,{'away':'AFA','home':'ALST'},subjects) is None
    assert auto._participant_basis(source,paper,{'away':'ALSU','home':'AFA'},subjects) is None
    assert auto._participant_basis(source,paper,{'away':'ALST','home':'ALST'},subjects) is None
    conflicting = dict(source, roles={'away':'NCAA-A','home':'NCAA-B'})
    assert auto._participant_basis(conflicting,{'away':'NCAA-B','home':'NCAA-A'},
                                   {'away':'ALST','home':'AFA'},subjects) is None


@skipUnless(SOCKET, 'Disposable PostgreSQL required')
class AutomationSQL(WaveFixture):
    def configure(self, root, *, active=True):
        venue = PaperVenue(root)
        with self.connect() as db:
            setup_campaign(db, experiment.utc())
            if active:
                with patch.dict('os.environ', venue.env):
                    auto.change_control(db, 'activate')
        return venue

    def write(self, venue, **kwargs):
        with self.connect() as db:
            seed(self, db, venue, **kwargs)
            self.assertGreater(paper_board.publish(db), 0)
            return committed_rows(db, auto.CAMPAIGN)[-1]

    def run_tick(self, venue):
        auto.tick(self.connect, adapter_factory=venue.adapter)

    def test_real_writer_no_backfill_concurrent_sends_and_exact_retained_fill(self):
        with TemporaryDirectory() as root:
            venue = self.configure(root, active=False)
            historic = self.write(venue, label='a-historic')
            with self.connect() as db, patch.dict('os.environ', venue.env):
                self.assertEqual(historic['state'], 'trade')
                self.assertEqual(auto.change_control(db,'activate')['state'], 'active')
                execution.save_preview(db, auto.CAMPAIGN, {'open_exposure_budget':'15','daily_loss_limit':'15'})
            venue.sr = 'sr:match:123457'
            fresh = self.write(venue, label='b-fresh')
            self.assertEqual(fresh['state'],'trade')
            ticket, = fresh['payload']['tickets']
            with self.connect() as db:
                before = fingerprint(db)
                self.assertEqual(db.execute('SELECT count(*) n FROM novig_paper_work').fetchone()['n'], 1)
            # No worker was running during either decision commit.
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(self.run_tick, (venue,venue)))
            self.run_tick(venue)
            with self.connect() as db:
                self.assertEqual(before,fingerprint(db))
                result = auto.read_result(db, auto.CAMPAIGN, ticket['id'])
                assert len(venue.posts) == 1, result
                assert result['status'] == 'filled', result
                assert result['outcome_id'] == venue.home
                assert ticket['market_id'] != result['market_id']
                assert len([e for e in result['events'] if e['kind']=='fill']) == 1
                assert F(result['net_win_usd']) >= 25
                assert Decimal(result['spent']) <= Decimal('25') / 2
                assert auto.results(db, auto.CAMPAIGN, [historic['payload']['tickets'][0]['id']]) == {}

    def test_recovers_saved_intent_before_dispatch_and_lost_acceptance_after_dispatch(self):
        with TemporaryDirectory() as root:
            venue = self.configure(root)
            ticket, = self.write(venue)['payload']['tickets']
            # Simulate process abort after committing the order intent.
            with patch.object(execution, 'dispatch', side_effect=SystemExit):
                with pytest.raises(SystemExit):
                    self.run_tick(venue)
            self.assertEqual(venue.posts, [])
            venue.mode, venue.readable = 'lost', False
            self.run_tick(venue)
            with self.connect() as db:
                result = auto.read_result(db, auto.CAMPAIGN, ticket['id'])
                assert result['status'] == 'awaiting_reconciliation', result
                auto.change_control(db, 'stop')
            venue.readable = True
            self.run_tick(venue)
            self.run_tick(venue)
            self.assertEqual(len(venue.posts), 1)
            with self.connect() as db:
                result = auto.read_result(db, auto.CAMPAIGN, ticket['id'])
                assert result['status'] == 'filled', result
                assert len([e for e in result['events'] if e['kind']=='dispatch_started']) == 1

    def test_depth_race_is_rejected_unfilled(self):
        with TemporaryDirectory() as root:
            venue = self.configure(root)
            ticket, = self.write(venue)['payload']['tickets']
            venue.mode = 'race'
            self.run_tick(venue)
            with self.connect() as db:
                result = auto.read_result(db, auto.CAMPAIGN, ticket['id'])
            assert len(venue.posts) == 1
            assert result['status'] == 'rejected_unfilled', result
            assert result['reason'] == 'FOK_INSUFFICIENT_DEPTH'
            assert result['filled_quantity'] == 0

    def test_partial_fok_is_held_with_signed_actuals(self):
        with TemporaryDirectory() as root:
            venue = self.configure(root)
            ticket, = self.write(venue)['payload']['tickets']
            venue.mode = 'partial'
            self.run_tick(venue)
            with self.connect() as db:
                result = auto.read_result(db, auto.CAMPAIGN, ticket['id'])
                assert result['status'] == 'awaiting_reconciliation', result
                assert F(result['spent']) > 0
                assert result['filled_quantity'] == result['native_quantity'] - 1
                assert result['reason'] == 'paper_fok_inconsistent'

    def test_skips_exact_mapping_stale_book_and_thin_depth(self):
        cases = dict(unavailable='paper_event_unavailable', ambiguous='paper_event_ambiguous',
                     wrong_side='paper_exact_market_unavailable', wrong_line='paper_exact_market_unavailable',
                     wrong_period='paper_exact_market_unavailable', stale='paper_publication_stale',
                     thin='paper_insufficient_depth')
        with TemporaryDirectory() as root:
            venue = self.configure(root)
            for index,(mode, expected) in enumerate(cases.items()):
                with self.subTest(mode=mode):
                    venue.sr = f'sr:match:{20000+index}'
                    ticket, = self.write(venue, label=f'game-{index}')['payload']['tickets']
                    venue.mode = mode
                    self.run_tick(venue)
                    with self.connect() as db:
                        result = auto.read_result(db, auto.CAMPAIGN, ticket['id'])
                    assert result['status'] == 'skipped' and result['reason'] == expected, result
            assert venue.posts == []

    def test_stop_committed_after_book_read_fences_dispatch(self):
        with TemporaryDirectory() as root:
            venue = self.configure(root)
            ticket, = self.write(venue)['payload']['tickets']

            def stop():
                with self.connect() as db:
                    auto.change_control(db, 'stop')
                    execution.save_preview(db, auto.CAMPAIGN, {'per_order_budget':'5'})

            venue.after_book = stop
            self.run_tick(venue)
            with self.connect() as db:
                result = auto.read_result(db, auto.CAMPAIGN, ticket['id'])
            assert venue.posts == []
            assert result['status'] == 'skipped' and result['reason'] == 'paper_stopped', result

    def test_cutoff_and_schedule_change_after_book_read_fence_send(self):
        from datetime import timedelta

        with TemporaryDirectory() as root:
            venue = self.configure(root)
            row = self.write(venue, label='a-schedule')
            ticket, = row['payload']['tickets']

            def reschedule():
                with self.connect() as db:
                    db.execute('INSERT INTO pregame_clock VALUES (%s,%s,%s,%s,%s)',
                               (row['source_event_id'],venue.start,venue.start-timedelta(seconds=30),
                                'novig','corrected-event'))

            venue.after_book = reschedule
            self.run_tick(venue)
            with self.connect() as db:
                assert auto.read_result(db, auto.CAMPAIGN, ticket['id'])['reason'] == 'paper_occurrence_rescheduled'

            venue.sr = 'sr:match:897123'
            other, = self.write(venue, label='b-cutoff')['payload']['tickets']

            def cutoff():
                with self.connect() as db:
                    execution.save_preview(db, auto.CAMPAIGN, {'pregame_cutoff_seconds':600})

            venue.after_book = cutoff
            self.run_tick(venue)
            with self.connect() as db:
                assert auto.read_result(db, auto.CAMPAIGN, other['id'])['reason'] == 'paper_cutoff_elapsed'
                execution.save_preview(db, auto.CAMPAIGN, {'pregame_cutoff_seconds':0})

            venue.after_book = None
            venue.sr = 'sr:match:897124'
            last, = self.write(venue, label='c-expiry')['payload']['tickets']
            with self.connect() as db:
                expiry = auto._cutoff(auto._campaign(db))
            with patch.object(auto, '_clock', return_value=expiry):
                self.run_tick(venue)
            with self.connect() as db:
                assert auto.read_result(db, auto.CAMPAIGN, last['id'])['reason'] == 'paper_campaign_expired'
            assert venue.posts == []

    def test_shutdown_after_durable_claim_records_known_no_send(self):
        from threading import Event

        with TemporaryDirectory() as root:
            venue = self.configure(root)
            ticket, = self.write(venue)['payload']['tickets']
            stopping = Event()
            record = execution._record

            def stop_after_claim(db, intent_id, key, kind, evidence, **kwargs):
                record(db, intent_id, key, kind, evidence, **kwargs)
                if kind == 'dispatch_started':
                    stopping.set()

            with patch.object(execution, '_record', side_effect=stop_after_claim):
                auto.tick(self.connect,adapter_factory=venue.adapter,stop=stopping)
            with self.connect() as db:
                result = auto.read_result(db, auto.CAMPAIGN, ticket['id'])
                assert result['status'] == 'skipped' and result['reason'] == 'paper_worker_stopping', result
                assert result['dispatched_at']
            assert venue.posts == []
