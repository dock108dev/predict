"""Prospective reset through ordered checks and a signed disposable Paper fill."""

from copy import deepcopy
from datetime import timedelta
from fractions import Fraction
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch

from app.collection.native_trading_identity import expected, record
from app.comparison.sgo_native_binding import settlement_profile
from app.research import novig_paper_automation as automation
from app.research import paper_board, paper_campaigns
from app.research.experiment import utc
from app.storage import native_trading
from app.storage.store import stamp
from tests.latest_board_fixture import SOCKET
from tests.novig_paper_fixture import PaperVenue, production_receipt, seed, setup_campaign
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
    def test_restart_checks_next_selection_and_accepts_a_qualified_reprice_once(self):
        with TemporaryDirectory() as root:
            venue = PaperVenue(root)
            with self.connect() as db:
                setup_campaign(db, utc())
                with patch.dict('os.environ', venue.env):
                    self.assertEqual(automation.change_control(db, 'activate')['state'], 'active')
                old = automation.control(db)
                seed(self, db, venue, label='original-run')
                self.assertGreater(paper_board.publish(db), 0)
                original_rows = committed_rows(db, old['campaign_id'])
                self.assertEqual(len(original_rows), 1)

                fresh = paper_campaigns.restart_novig_week(db, old['campaign_id'])
                campaign = fresh['id']
                self.assertNotEqual(campaign, old['campaign_id'])
                self.assertEqual(fresh['expires_at'], old['cutoff_at'])
                self.assertEqual(paper_campaigns.restart_novig_week(db, old['campaign_id'])['id'], campaign)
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
