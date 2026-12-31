from tests import legacy_campaign_fixture
from datetime import timedelta
from threading import Event
from unittest import skipUnless
from unittest.mock import patch

from app.comparison.experiment_depth_execution import NOVIG_RETAIL_FEE_VERSION
from app.research import experiment, paper_board, paper_campaigns, paper_price_audit, paper_price_audit_worker
from app.research import paper_sportsbook_capture
from app.storage import native_trading
from app.storage.store import stamp
from tests.latest_board_fixture import SOCKET
from tests.novig_paper_fixture import production_receipt, running_sources
from tests.pregame_fixture import page
from tests.test_native_trading_sql import native_book
from tests.test_paper_first_decision_wave_sql import WaveFixture, seed_dashboard_wave
from tests.test_paper_price_audit import PNG, mock_profile, page_values


@skipUnless(SOCKET, 'Disposable PostgreSQL required')
class PaperPriceAuditSQL(WaveFixture):
    async def test_commit_rechecks_new_exact_revision_and_reads_after_price_removal(self):
        def priced_book(db, at, **options):
            source, book = native_book(db, at, **options)
            book['fee'].update(coefficient='.03', version=NOVIG_RETAIL_FEE_VERSION)
            return source, book

        def two_even_sides():
            data = page()
            for odd in data['data'][0]['odds'].values():
                for name in ('draftkings', 'fanduel'):
                    odd['byBookmaker'][name]['odds'] = '-110'
                    odd['byBookmaker'][name]['deeplink'] = f'https://sportsbook.{name}.com/event/fixture'
            return data

        market_id = 'audit-exact-ask'
        with self.connect() as db:
            week = legacy_campaign_fixture.activate_novig_week(db)
            campaign = week['id']
            comparison = next(item['id'] for item in week['variants'] if item['key'] == 'win_5')
            now = experiment.utc()
            running_sources(db, now)
            target = now - timedelta(seconds=20)
            db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (now,))
            with (patch('tests.test_paper_first_decision_wave_sql.page', two_even_sides),
                  patch('tests.test_paper_first_decision_wave_sql.native_book', priced_book)):
                game = seed_dashboard_wave(self, db, now, target,
                    quotes=[(market_id, '.47', '9144')], main_spread=market_id, production=True)
            committed = paper_board.publish(db)
            assert committed >= 2, db.execute('SELECT campaign_id,window_evidence FROM public.paper_t10_trail').fetchall()
            ledger = db.execute('SELECT payload FROM public.paper_first_decision WHERE campaign_id=%s',
                                (campaign,)).fetchone()['payload']
            ticket, = ledger['tickets']
            ticket_id = ticket['id']
            frozen = paper_price_audit.read_audit(db, campaign, ticket_id)
            original = frozen['decision_quote']
            assert original['book']['ask_price'] == '.47'
            assert original['book']['available_best_ask_quantity'] == '9144'
            assert original['modeled_net_ev'] == ticket['ev']
            assert all(price['input_revision'] and price['source_at'] and price['received_at']
                       for price in original['reference']['prices'])

            sampled = experiment.utc()
            _, book = priced_book(db, sampled)
            book.update(market_id=market_id, sequence=11, levels=[dict(price='.48', quantity='8000')])
            book['_record']['quote']['source']['native_market_id'] = market_id
            book['_record']['comparison_source_metadata']['alternate'] = False
            assert native_trading.publish(db, {market_id: production_receipt(book)}, at=sampled)['published'] == 1
            paper_price_audit_worker.tick(db, 'dispatch', Event())
            after = paper_price_audit.read_audit(db, campaign, ticket_id)
            assert after['simulated_submission']['status'] == 'pass'
            assert after['simulated_submission']['book']['ask_price'] == '.48'
            assert after['decision_quote'] == original

            shot_at = experiment.utc()
            profile = dict(mock_profile(), sides=['home', 'away'])
            values = page_values(home=original['home'], away=original['away'], kickoff_at=original['source_start_at'],
                                 first_line='-1', second_line='+1')
            capture = paper_sportsbook_capture.qualified_capture(
                original, profile, values, PNG, url=original['reference']['url'], captured_at=shot_at)
            config = dict(firecrawl_public=True)
            with (patch.object(paper_price_audit_worker, '_settings', return_value=(config, 30, 0)),
                  patch.object(paper_price_audit_worker, '_paused', return_value=False),
                  patch.object(paper_price_audit_worker, '_optional_secret') as secret,
                  patch.object(paper_sportsbook_capture, 'capture', return_value=(capture, PNG)) as fetch):
                paper_price_audit_worker.tick(db, 'sportsbook', Event())
                paper_price_audit_worker.tick(db, 'sportsbook', Event())
                assert fetch.call_count == 1
                assert fetch.call_args.args[1] == {'method': 'firecrawl', 'public_event': True}
                secret.assert_not_called()
            assert db.execute('SELECT count(*) AS total FROM public.paper_price_audit_capture_claim').fetchone()['total'] == 1
            # Model a previously saved mismatch without changing the evidence
            # or removing the current worker's independent line-mismatch test.
            legacy = dict(capture, status='coverage_gap', reason='sportsbook_schedule_mismatch',
                          tolerance_seconds=30,
                          kickoff_at=(stamp(original['source_start_at']) + timedelta(minutes=5)).isoformat(),
                          prices=[{key: p[key] for key in ('side', 'line', 'price_american')}
                                  for p in original['reference']['prices']])
            comparison_ticket = db.execute('''SELECT ticket_id FROM public.paper_price_audit_decision
                WHERE campaign_id=%s''', (comparison,)).fetchone()['ticket_id']
            paper_price_audit.save_stage(db, 'sportsbook',
                dict(campaign_id=comparison, ticket_id=comparison_ticket), shot_at, legacy, PNG)
            db.execute("TRUNCATE public.native_trading_offer,public.native_trading_snapshot CASCADE")
            assert game['source_event_id'] == original['source_event_id']
        with self.connect() as refreshed:
            reopened = paper_price_audit.read_audit(refreshed, campaign, ticket_id)
            assert reopened['decision_quote'] == original
            assert reopened['simulated_submission'] == after['simulated_submission']
            assert reopened['direct_sportsbook']['status'] == 'line_mismatch'
            assert reopened['direct_sportsbook']['screenshot_available']
            assert paper_price_audit.read_screenshot(refreshed, campaign, ticket_id) == ('image/png', PNG)
            historical = paper_price_audit.read_audit(refreshed, comparison, comparison_ticket)
            assert historical['direct_sportsbook']['status'] == 'paired'
            assert historical['direct_sportsbook']['schedule_offset_seconds'] == 300
            assert historical['original_direct_sportsbook'] == legacy
            saved = refreshed.execute('''SELECT payload FROM public.paper_price_audit_sportsbook
                WHERE campaign_id=%s AND ticket_id=%s''', (comparison, comparison_ticket)).fetchone()
            assert saved['payload'] == legacy
