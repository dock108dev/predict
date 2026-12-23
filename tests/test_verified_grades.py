"""Pure grade and matched-population tests using exact frozen fee-inclusive cashflows."""
from datetime import datetime, timezone
from unittest import TestCase

from app.research import verified_grades as grades


def execution():
    return dict(reference=dict(probability='3/10'), liquidity=dict(
        cashflow_scope='completed_full_game', modeled_stake_usd='10',
        modeled_cashflows=dict(win=dict(net_profit_usd='25'), loss=dict(net_profit_usd='-10')),
        modeled_expected_profit_usd='1/2', modeled_net_ev='1/20'))


class VerifiedGrades(TestCase):
    def score(self, *, family='spread', side='away', line='+11/2', league='NBA', **changes):
        event = dict(league=league, source_event_id='match', home='H', away='A', starts_at='2026-12-22T19:00:00Z')
        source = dict(source='sportsgameodds', event_id='match', league=league, home='H', away='A',
                      receipt_sha256='retained', starts_at=event['starts_at'])
        source.update(changes)
        data = dict(source_result=source, observed_at='2026-12-22T22:00:00Z', final=True, result='completed',
                    home_score='100', away_score='95')
        outcome = dict(id='final', game_id='game', kind='outcome', recorded_at=datetime.now(timezone.utc))
        row = dict(original=dict(row=dict(family=family, side=side, period='full_game', line=line)),
                   game_id='game', execution=execution())
        return grades._score(row, event, outcome, data)

    def test_exact_signed_lines_and_independent_cashflows(self):
        win = self.score()
        self.assertEqual((win['state'], win['expected_usd'], win['pnl_usd']), ('win', '1/2', '25'))
        loss = self.score(line='9/2')
        self.assertEqual((loss['state'], loss['pnl_usd']), ('loss', '-10'))
        self.assertEqual(self.score(family='total', line='391/2', side='under')['state'], 'win')
        self.assertEqual(self.score(family='moneyline', line=None, side='away')['state'], 'loss')
        altered = execution()
        altered['reference']['probability'] = '1/2'
        with self.assertRaises(ValueError):
            grades._cashflows(altered)

    def test_missing_and_non_decisive_results_have_no_cashflow(self):
        for args, state in ((dict(line='5'), 'push'), (dict(reason='sporting_result_cancelled'), 'void'),
                            (dict(home='different'), 'unresolved'), (dict(event_id='replacement'), 'unresolved'),
                            (dict(starts_at='2026-12-23T19:00:00Z'), 'unresolved'),
                            (dict(reason='sporting_result_score_conflict'), 'unresolved'),
                            (dict(side='bad'), 'unresolved'), (dict(receipt_sha256=None), 'unresolved')):
            with self.subTest(args=args):
                grade = self.score(**args)
                self.assertEqual(grade['state'], state)
                self.assertNotIn('expected_usd', grade)
                self.assertNotIn('pnl_usd', grade)

    def test_one_pass_coverage_cash_and_returns_share_the_decisive_denominator(self):
        def fill(grade, venue='kalshi'):
            return dict(venue=venue, status='filled', grade=grade)
        rows = [fill(self.score(line='5')), fill(self.score(reason='sporting_result_cancelled')), fill(None),
                fill(dict(state='win', pnl_usd='100')), dict(venue='kalshi', status='abstained')]
        limited = grades.summary(iter(rows))['overall']
        self.assertEqual((limited['attempts'], limited['filled'], limited['graded']), (5, 4, 0))
        self.assertEqual([limited[k] for k in ('pushes', 'voids', 'pending', 'unresolved')], [1, 1, 1, 1])
        self.assertIsNone(limited['pnl_usd'])
        self.assertIsNone(limited['expected_usd'])
        rows.extend([fill(self.score()), fill(self.score(line='9/2'), 'polymarket_us')])
        by_venue = grades.summary(iter(rows))
        total = by_venue['overall']
        self.assertEqual((total['graded'], total['staked_usd'], total['expected_usd'], total['pnl_usd']),
                         (2, '20.0000', '1.0000', '15.0000'))
        self.assertEqual((total['actual_roi'], total['expected_roi']), ('0.750000', '0.050000'))
        self.assertEqual(total['difference_usd'], '14.0000')
        self.assertEqual(by_venue['polymarket_us']['actual_roi'], '-1.000000')
        self.assertEqual(by_venue['polymarket_us']['difference_usd'], '-10.5000')
