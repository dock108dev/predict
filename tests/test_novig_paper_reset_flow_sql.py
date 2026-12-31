"""Prospective reset through ordered checks and a signed disposable Paper fill."""

from tests import legacy_campaign_fixture
from copy import deepcopy
from datetime import timedelta
from fractions import Fraction
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch

from app.collection.native_trading_identity import expected, record
from app.comparison.sgo_native_binding import settlement_profile
from app.research import execution_framework, novig_paper_automation as automation
from app.research import novig_week_report, paper_board, paper_campaigns, paper_ledger
from app.research.experiment import utc
from app.storage import native_trading
from app.storage.store import stamp
from tests.latest_board_fixture import SOCKET
from tests.novig_paper_fixture import PaperVenue, fingerprint, production_receipt, seed, setup_campaign
from tests.pregame_fixture import page
from tests.test_paper_first_decision_wave_sql import WaveFixture, committed_rows


def even_reference():
    image = page()
    for odd in image['data'][0]['odds'].values():
        for price in odd['byBookmaker'].values():
            price['odds'] = '-110'
    return image


@skipUnless(SOCKET, 'Disposable PostgreSQL required')
class NovigPaperResetFlowSQL(WaveFixture):
    def _handoff(self, *, replacement=False):
        venue = PaperVenue(self.enterContext(TemporaryDirectory()))
        with self.connect() as db:
            setup_campaign(db, utc())
            with patch.dict('os.environ', venue.env):
                control = legacy_campaign_fixture.activate_orders(db)
            campaign = control['campaign_id']
            if replacement:
                fresh = legacy_campaign_fixture.restart_novig_week(db, campaign)
                campaign = fresh['id']
                seed(self, db, venue, label='candidate-search', production_fee=True,
                     target=stamp(fresh['activation_at']) + timedelta(milliseconds=2))
            else:
                seed(self, db, venue, label='before-reset')
            self.assertGreater(paper_board.publish(db), 0)
            decision, = committed_rows(db, campaign)
            ticket, = decision['payload']['tickets']
        return venue, campaign, ticket['id']

    def _check_unsent_reset(self, venue, campaign, ticket, *, queued):
        with self.connect() as db:
            saved = fingerprint(db)
            before = novig_week_report.read(db, campaign_id=campaign, export=True)
            self.assertEqual(before['signed_paper']['waiting'], 1)
            intent = automation.read_result(db, campaign, ticket)
            self.assertEqual(intent['status'], 'pending')
            self.assertEqual(bool(intent['intent_id']), queued)
            replacement = legacy_campaign_fixture.restart_novig_week(db, campaign)['id']
            self.assertEqual(legacy_campaign_fixture.restart_novig_week(db, campaign)['id'], replacement)
        for _ in range(2):
            with self.connect() as db:
                old = novig_week_report.read(db, campaign_id=campaign, export=True)
                self.assertEqual(old['state'], 'stopped')
                self.assertEqual(old['signed_paper'], dict(handoffs=1, waiting=0, skipped=1,
                    sent=0, filled=0, reconciliation_pending=0))
                self.assertEqual(old['evidence']['selected'], before['evidence']['selected'])
                active = novig_week_report.read(db)
                self.assertEqual(active['campaign_id'], replacement)
                self.assertEqual(active['signed_paper']['handoffs'], 0)
                row, = paper_ledger.read_paper_trades(db, campaign)['rows']
                detail = automation.read_result(db, campaign, ticket)
                self.assertEqual(detail['paper_evidence'], intent['paper_evidence'])
                self.assertEqual(detail['events'], intent['events'])
                for view in (detail, row['paper_executions'][ticket]):
                    self.assertEqual((view['status'], view['reason']), ('skipped', 'paper_campaign_retired'))
                    self.assertEqual(view['intent_id'], intent['intent_id'])
                    self.assertIsNone(view['dispatched_at'])
                    self.assertIsNone(view['venue_status'])
                self.assertEqual(fingerprint(db), saved)
            automation.tick(self.connect, adapter_factory=venue.adapter)
        self.assertEqual(venue.posts, [])

    def test_reset_before_first_poll_retires_only_the_old_handoff(self):
        self._check_unsent_reset(*self._handoff(), queued=False)

    def test_reset_before_dispatch_preserves_the_queued_intent_as_unsent(self):
        venue, campaign, ticket = self._handoff()
        with patch.object(execution_framework, 'dispatch', side_effect=SystemExit), self.assertRaises(SystemExit):
            automation.tick(self.connect, adapter_factory=venue.adapter)
        self._check_unsent_reset(venue, campaign, ticket, queued=True)

    def test_retiring_a_replacement_ends_its_interrupted_candidate_search(self):
        venue, campaign, ticket = self._handoff(replacement=True)
        with patch.object(execution_framework, 'dispatch', side_effect=SystemExit), self.assertRaises(SystemExit):
            automation.tick(self.connect, adapter_factory=venue.adapter)
        with self.connect() as db:
            pending = automation.read_result(db, campaign, ticket)
            candidate, = pending['attempts']
            self.assertEqual(candidate['status'], 'qualified')
            self.assertEqual(candidate['intent_id'], pending['intent_id'])
        self._check_unsent_reset(venue, campaign, ticket, queued=True)
        with self.connect() as db:
            ended = automation.read_result(db, campaign, ticket)
            self.assertIsNone(ended['selected_candidate'])
            self.assertEqual(ended['candidate_terminal_reason'], 'paper_campaign_retired')
            self.assertEqual(ended['attempts'], [dict(candidate, status='skipped', reason='paper_campaign_retired')])

    def _check_cutoff(self, db, campaign, ticket, cutoff, reason):
        before = cutoff - timedelta(microseconds=1)
        for at, status, expected_reason, waiting, skipped in (
            (before, 'pending', None, 1, 0),
            (cutoff, 'skipped', reason, 0, 1),
        ):
            with patch.object(automation, '_clock', return_value=at):
                detail = automation.read_result(db, campaign, ticket)
            self.assertEqual((detail['status'], detail['reason']), (status, expected_reason))
            report = novig_week_report.read(db, campaign_id=campaign, at=at)
            self.assertEqual(report['signed_paper'], dict(handoffs=1, waiting=waiting, skipped=skipped,
                sent=0, filled=0, reconciliation_pending=0))

    def test_future_retirement_takes_effect_only_at_the_cutoff(self):
        _, campaign, ticket = self._handoff()
        with self.connect() as db:
            cutoff = utc() + timedelta(minutes=2)
            paper_campaigns.retire(db, campaign, dict(cutoff_at=cutoff.isoformat()))
            self._check_cutoff(db, campaign, ticket, cutoff, 'paper_campaign_retired')

    def test_stop_schedule_fences_decisions_and_signed_dispatch_before_enable(self):
        from app.storage import paper_control

        venue, campaign, ticket = self._handoff()
        with self.connect() as owner, self.connect() as worker:
            with owner.transaction():
                paper_campaigns.retire(owner, campaign, dict(cutoff_at=None))
                assert not worker.execute('SELECT pg_try_advisory_xact_lock(%s) held',
                                          (paper_board.DISPATCH_LOCK,)).fetchone()['held']
                assert not worker.execute('SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) held',
                                          ('execution-paper-stop:' + campaign,)).fetchone()['held']
                assert not paper_control.read(worker)['can_enable']
            assert paper_control.read(worker)['can_enable']
            automation.tick(self.connect, adapter_factory=venue.adapter)
            assert automation.read_result(worker, campaign, ticket)['status'] == 'skipped'
            assert not venue.posts

    def test_unpolled_handoff_expires_with_its_campaign(self):
        _, campaign, ticket = self._handoff()
        with self.connect() as db:
            expiry = stamp(automation.control(db)['cutoff_at'])
            self._check_cutoff(db, campaign, ticket, expiry, 'paper_campaign_expired')

    def test_lost_response_reconciles_on_the_retired_run_without_resubmitting(self):
        venue, campaign, ticket = self._handoff()
        venue.mode, venue.readable = 'lost', False
        automation.tick(self.connect, adapter_factory=venue.adapter)
        with self.connect() as db:
            first = automation.read_result(db, campaign, ticket)
            self.assertIsNotNone(first['dispatched_at'])
            saved = fingerprint(db)
            replacement = legacy_campaign_fixture.restart_novig_week(db, campaign)['id']
        automation.tick(self.connect, adapter_factory=venue.adapter)
        with self.connect() as db:
            self.assertEqual(automation.read_result(db, campaign, ticket)['status'], 'awaiting_reconciliation')
            self.assertEqual(novig_week_report.read(db, campaign_id=campaign)['signed_paper'],
                             dict(handoffs=1, waiting=0, skipped=0, sent=0, filled=0, reconciliation_pending=1))
        venue.readable = True
        for _ in range(2):
            automation.tick(self.connect, adapter_factory=venue.adapter)
            with self.connect() as db:
                result = automation.read_result(db, campaign, ticket)
                self.assertEqual(result['intent_id'], first['intent_id'])
                self.assertEqual(result['status'], 'filled')
                self.assertEqual(sum(e['kind'] == 'fill' for e in result['events']), 1)
                self.assertEqual(novig_week_report.read(db, campaign_id=campaign)['signed_paper'],
                                 dict(handoffs=1, waiting=0, skipped=0, sent=1, filled=1, reconciliation_pending=0))
                self.assertEqual(novig_week_report.read(db, campaign_id=replacement)['signed_paper']['handoffs'], 0)
                self.assertEqual(fingerprint(db), saved)
        self.assertEqual(len(venue.posts), 1)

    def test_restart_checks_next_selection_and_accepts_a_qualified_reprice_once(self):
        with TemporaryDirectory() as root:
            venue = PaperVenue(root)
            with self.connect() as db:
                setup_campaign(db, utc())
                with patch.dict('os.environ', venue.env):
                    self.assertEqual(legacy_campaign_fixture.activate_orders(db)['state'], 'active')
                old = automation.control(db)
                seed(self, db, venue, label='original-run')
                self.assertGreater(paper_board.publish(db), 0)
                original_rows = committed_rows(db, old['campaign_id'])
                self.assertEqual(len(original_rows), 1)

                fresh = legacy_campaign_fixture.restart_novig_week(db, old['campaign_id'])
                campaign = fresh['id']
                self.assertNotEqual(campaign, old['campaign_id'])
                self.assertEqual(fresh['expires_at'], old['cutoff_at'])
                self.assertEqual(legacy_campaign_fixture.restart_novig_week(db, old['campaign_id'])['id'], campaign)
                self.assertEqual(committed_rows(db, campaign), [])
                self.assertEqual(automation.control(db)['campaign_id'], campaign)
                self.assertEqual(automation.control(db)['state'], 'active')

                venue.sr = 'sr:match:123457'
                target = stamp(fresh['activation_at']) + timedelta(milliseconds=2)
                with patch('tests.test_paper_first_decision_wave_sql.page', even_reference):
                    game = seed(self, db, venue, label='fresh-fallback', price='.26',
                                production_fee=True, target=target)
                head = db.execute('''SELECT s.payload FROM native_trading_offer o
                    JOIN native_trading_snapshot s ON s.id=o.snapshot_id
                    WHERE o.game_link->>'sgo_event_id'=%s AND o.venue='novig' ''',
                    (game['source_event_id'],)).fetchone()['payload']
                home = dict(head['book'], _record=head['record'])
                away_record = record('novig', home['_record']['event'], home['market_id'],
                                     home['opposite_outcome_id'], 'buy', 'spread', 'away', '1.5',
                                     settlement=settlement_profile('NBA', 'spread', Fraction('1.5'), 'FMV'),
                                     main=True)
                away = dict(deepcopy(home), outcome_id=home['opposite_outcome_id'],
                            opposite_outcome_id=home['outcome_id'], _record=away_record,
                            contract=dict(home['contract'], **expected(away_record)),
                            levels=[dict(price='.25', quantity='200000')])
                self.assertEqual(native_trading.publish(db, {'away': away}, at=utc())['published'], 1)
                self.assertGreater(paper_board.publish(db), 0)
                nominated, = committed_rows(db, campaign)
                ticket, = nominated['payload']['tickets']
                self.assertEqual(ticket['side'], 'away')
                self.assertEqual(db.execute('SELECT count(*) n FROM novig_paper_work WHERE campaign_id=%s',
                                            (campaign,)).fetchone()['n'], 1)

                # Reprice the fallback after the decision. Paper's valid ask
                # will also be higher, and both books still clear the floor.
                received = utc()
                repriced = production_receipt(dict(home, sequence=home['sequence'] + 1,
                    levels=[dict(price='.28', quantity='200000')], received_at=received.isoformat(),
                    valid_until=(received + timedelta(seconds=5)).isoformat()))
                repriced['receipts'][0]['sha256'] = '4' * 64
                self.assertEqual(native_trading.publish(db, {'new_home': repriced}, at=received)['published'], 1)

            # The signed fixture only offers bids backing the home buy.
            # Away has no executable depth; home can fill at 28.5¢.
            automation.tick(self.connect, adapter_factory=venue.adapter)
            automation.tick(self.connect, adapter_factory=venue.adapter)
            self.assertEqual(len(venue.posts), 1)
            self.assertEqual(venue.posts[0]['outcomeId'], venue.home)
            self.assertEqual(Fraction(venue.posts[0]['price']), Fraction('.285'))
            with self.connect() as db:
                result = automation.read_result(db, campaign, ticket['id'])
                self.assertEqual(result['status'], 'filled', result)
                self.assertGreaterEqual(Fraction(result['net_win_usd']), 25)
                self.assertEqual(len(result['attempts']), 2, result)
                rejected, accepted = result['attempts']
                self.assertEqual(rejected['reason'], 'paper_insufficient_depth')
                self.assertGreater(Fraction(accepted['production_ev']), Fraction('.03'))
                self.assertGreater(Fraction(accepted['paper_ev']), Fraction('.03'))
                self.assertNotEqual(accepted['revision'], accepted['decision_revision'])
                self.assertEqual(result['selected_candidate']['offer_id'], accepted['offer_id'])
                self.assertNotEqual(accepted['offer_id'], rejected['offer_id'])
                self.assertEqual(db.execute('SELECT count(*) n FROM execution_order_intent').fetchone()['n'], 1)
                old_after = committed_rows(db, old['campaign_id'])
                self.assertEqual([{k: v for k, v in row.items() if k != 'first_commit_observed_at'}
                                  for row in original_rows],
                                 [{k: v for k, v in row.items() if k != 'first_commit_observed_at'}
                                  for row in old_after])
