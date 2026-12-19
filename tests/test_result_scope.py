"""Result request/admission fences, without network or owner data."""
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

from app.collection import mens_d1_jobs
from app.research import experiment, result_scope
from app.storage.store import stamp


def event():
    return dict(provider='sportsgameodds', source_event_id='ticket-game',
                starts_at='2026-12-19T20:00:00+00:00', league='NBA', home='home', away='away')


class ResultScope(TestCase):
    def test_reschedule_never_authorizes_replacement_occurrence(self):
        frozen = event()
        current = dict(frozen, starts_at='2026-12-20T20:00:00+00:00')
        with patch.object(result_scope, 'events', return_value=[dict(event=frozen)]):
            self.assertIsNone(result_scope.reason(Mock(), dict(id='game', event=frozen)))
            self.assertEqual(result_scope.reason(Mock(), dict(id='game', event=current)), result_scope.CHANGED)
        with patch.object(result_scope, 'events', return_value=[]):
            self.assertEqual(result_scope.reason(Mock(), dict(id='game', event=frozen)), result_scope.EXCLUDED)

    def test_admission_requires_frozen_provider_start_league_and_roles(self):
        frozen = event()
        target = dict(event=frozen, schedule_id='frozen')
        db = Mock()
        db.execute.return_value.fetchone.return_value = dict(id='game', event=frozen)
        source = dict(event_id=frozen['source_event_id'], **{key: frozen[key] for key in
                      ('starts_at', 'league', 'home', 'away')})
        with patch.object(result_scope, 'events', return_value=[target]):
            self.assertTrue(result_scope.admits(db, source))
            for changed in (dict(event_id='unbet-same-start-roles'), dict(starts_at='2026-12-20T20:00:00Z'), dict(league='NHL'),
                            dict(home='away', away='home')):
                self.assertFalse(result_scope.admits(db, dict(source, **changed)))
            dispute = dict(source, home='away', away='home', reason='sporting_result_canonical_role_mapping_changed')
            self.assertTrue(result_scope.admits(db, dispute))

    def test_unbet_final_never_writes_normalized_result(self):
        source = dict(event_id='unbet', starts_at=event()['starts_at'], final=True)
        with patch.object(result_scope, 'receipt_targets', return_value=[]), \
                patch.object(experiment, '_write', side_effect=AssertionError('unbet normalized write')):
            observed = experiment.observe_outcomes(Mock(), [source])
        self.assertEqual((observed['matched'], observed['unmatched']), (0, 1))

    def test_claimed_old_unbet_job_fails_adjacent_dispatch_guard(self):
        at = stamp('2026-12-19T23:00:01Z')
        row = dict(game_id='old-unbet', checkpoint='outcome', event=event(), schedule_id='same',
                   current_schedule='same', target_at=at-timedelta(seconds=1), deadline_at=at+timedelta(minutes=10))
        db = Mock()
        db.execute.return_value.fetchone.return_value = row
        with patch.object(result_scope, 'reason', return_value=result_scope.EXCLUDED):
            self.assertFalse(experiment.task_authorized(db, 'old-claim', at=at))

    def test_old_inflight_unbet_receipt_does_not_write_a_result(self):
        db = MagicMock()
        with patch.object(experiment, '_lock'), \
                patch.object(experiment, '_task', return_value=({}, dict(id='unbet', event=event()))), \
                patch.object(result_scope, 'reason', return_value=result_scope.EXCLUDED), \
                patch.object(experiment, '_write', side_effect=AssertionError('unbet result written')):
            result = experiment.capture_outcome(db, 'unbet', {}, token='prior-claim')
        self.assertEqual(result, dict(state='excluded', reason=result_scope.EXCLUDED, game_id='unbet'))

    def test_web_dispatch_leaves_durable_handoff_for_collector_without_task_write(self):
        db = Mock()
        db.execute.return_value.fetchone.return_value = dict(allowed=False)
        self.assertFalse(result_scope.schedule_execution(db, 'signed-intent'))
        self.assertEqual(db.execute.call_count, 1)
        self.assertIn('has_table_privilege', db.execute.call_args.args[0])

    def test_final_keeps_bounded_later_correction_slot(self):
        db = Mock()
        start = stamp(event()['starts_at'])
        task = dict(game_id='bet', slot_index=0, skipped_windows=0)
        experiment._advance_outcome(db, task, event(), start+timedelta(hours=3),
                                    reason='sporting_result_correction_window')
        sql, params = db.execute.call_args.args
        self.assertIn("state='pending'", sql)
        self.assertEqual(params[2:4], (start+timedelta(hours=4), start+timedelta(hours=4, minutes=15)))
        self.assertEqual(params[-2], 'sporting_result_correction_window')

    def test_mixed_frame_scores_admit_exact_ticket_only_and_leave_original_input_whole(self):
        from app.collection.sportsgameodds_adapter import parse_page
        from app.collection.experiment_acquisition import event_metadata
        from app.storage.sportsgameodds_reference import prepare_page_and_frames
        from app.storage.store import encoded
        from tests.test_experiment_acquisition_sql import source_data

        data = source_data(stamp(event()['starts_at']), final=True)
        other = deepcopy(data['data'][0])
        other['eventID'] = 'unbet-identical-participants-start'
        data['data'].append(other)
        page = parse_page(encoded(data), '2026-12-20T01:00:00Z')
        target = dict(event=event_metadata(page.events[0], page.receipt_sha256))
        _, frames = prepare_page_and_frames(page)
        original = deepcopy(frames)
        with patch.object(result_scope, 'receipt_targets', return_value=[target]) as targets:
            normalized = result_scope.frame_scores(Mock(), frames)
        targets.assert_called_once()
        self.assertTrue(normalized[0]['facts']['event_context']['scores'])
        self.assertEqual(normalized[1]['facts']['event_context']['scores'], {})
        self.assertEqual(normalized[1]['facts']['event_context']['status'], original[1]['facts']['event_context']['status'])
        self.assertEqual(frames, original)

    def test_idle_unbet_roster_uses_one_durable_population_lookup(self):
        rows = [dict(id=f'unbet-{number}', event=dict(event(), source_event_id=f'unbet-{number}'))
                for number in range(100)]
        db = Mock()
        db.execute.side_effect = [Mock(fetchall=lambda: []), Mock(fetchall=lambda: rows)]
        with patch.object(result_scope, 'events', return_value=[]) as lookup:
            self.assertEqual(result_scope._reconcile_locked(db, at=stamp(event()['starts_at'])), 0)
        lookup.assert_called_once()
        self.assertEqual(len(lookup.call_args.kwargs['game_ids']), 100)
        self.assertEqual(db.execute.call_count, 2)

    def test_matching_result_chain_preserves_ticket_math_through_dispute_correction_and_reschedule(self):
        from app.research import paper_board, paper_live_results
        from app.storage.store import encoded

        frozen = event()
        at = '2026-12-21T01:00:00+00:00'
        index = {'schedule': dict(id='schedule', kind='schedule', game_id='game',
                                  payload=dict(value=dict(event=frozen)))}
        def observation(identity, previous=None, *, start=None, reason=None, home='100'):
            source = dict(source='sportsgameodds', event_id=frozen['source_event_id'], league='NBA',
                          starts_at=start or frozen['starts_at'], home='home', away='away',
                          received_at=at, receipt_sha256='a'*64, reason=reason)
            data = dict(source='sportsgameodds', final=reason is None, result='completed' if reason is None else 'unresolved',
                        home_score=home, away_score='90', source_result=source, observed_at=at)
            index[identity] = dict(id=identity, kind='outcome', game_id='game', recorded_at=stamp(at),
                                   payload=dict(value=dict(data=data, schedule_id='schedule', supersedes_id=previous)))
        observation('h1')
        observation('h2', 'h1', reason='sporting_result_score_conflict')
        observation('h3', 'h2', home='80')
        observation('h4', 'h3', start='2026-12-20T20:00:00Z')
        observation('h5', 'h4', reason='sporting_result_cancelled')
        ticket = dict(id='ticket', execution_rule=paper_board.EXECUTION_RULE, family='moneyline', side='home',
                      line=None, cash_commitment_usd='10', ev='1/10', returns=dict(win='20', loss='0'))
        original = encoded(ticket)
        row = dict(game_id='game', schedule_id='schedule', board_read_at=at, tickets=[ticket])
        with patch.object(experiment, '_closure', return_value=index):
            states = []
            for head in ('h1', 'h2', 'h3', 'h4', 'h5'):
                selected = result_scope.retained_outcome(Mock(), frozen, head)
                grade = paper_live_results._result(dict(row, outcome_id=selected), index)['tickets']['ticket']
                states.append((selected, grade))
        self.assertEqual([grade['state'] for _, grade in states], ['win','conflicting','loss','loss','cancelled'])
        self.assertEqual(states[3][0], 'h3')
        self.assertEqual(states[0][1]['pnl_usd'], '10.00')
        self.assertEqual(states[2][1]['pnl_usd'], '-10.00')
        for _, grade in (states[1], states[4]):
            self.assertNotIn('pnl_usd', grade)
            self.assertNotIn('expected_usd', grade)
        self.assertEqual(encoded(ticket), original)


class MensD1TicketScope(TestCase):
    def test_slate_mapping_requires_exact_start_and_roles(self):
        target = dict(event(), league='NCAAB')
        row = dict(source_game_id='bet', scheduled_start=target['starts_at'], teams=[
            dict(display_role='home', canonical_id='home'), dict(display_role='away', canonical_id='away')])
        wrong_start = dict(row, source_game_id='reschedule', scheduled_start='2026-12-20T20:00:00Z')
        unbet = dict(row, source_game_id='unbet', teams=[
            dict(display_role='home', canonical_id='other-home'), dict(display_role='away', canonical_id='other-away')])
        with patch.object(result_scope, 'events', return_value=[dict(event=target)]), \
                patch.object(mens_d1_jobs.coverage, 'schedule_revisions', return_value=[dict(facts=[row, wrong_start, unbet])]), \
                patch.object(mens_d1_jobs.coverage, '_team', side_effect=lambda team, source: team):
            self.assertEqual(mens_d1_jobs._ticket_rows(Mock(), '2026-12-19', 'source', at=stamp(target['starts_at'])), {'bet'})

    def test_ambiguous_slate_occurrences_do_not_dispatch(self):
        target = dict(event(), league='NCAAB')
        row = dict(source_game_id='a', scheduled_start=target['starts_at'], teams=[
            dict(display_role='home', canonical_id='home'), dict(display_role='away', canonical_id='away')])
        with patch.object(result_scope, 'events', return_value=[dict(event=target)]), \
                patch.object(mens_d1_jobs.coverage, 'schedule_revisions', return_value=[dict(facts=[row, dict(row, source_game_id='b')])]), \
                patch.object(mens_d1_jobs.coverage, '_team', side_effect=lambda team, source: team):
            self.assertEqual(mens_d1_jobs._ticket_rows(Mock(), '2026-12-19', 'source', at=stamp(target['starts_at'])), set())

    def test_unbet_slate_is_settled_without_fetch_or_credit_spend(self):
        at = stamp('2026-12-19T23:00:00Z')
        job = dict(source=mens_d1_jobs.CBBD, kind='results', game_date=at.date())
        runner = mens_d1_jobs.DailyCoverageJobs(SimpleNamespace(), now=lambda: at, connector=MagicMock())
        runner.stopped = Mock(return_value=False)
        runner.pressure = Mock(return_value=False)
        runner.cbbd_fetch = Mock(side_effect=AssertionError('unbet paid request'))
        with patch.object(mens_d1_jobs, '_result_authorized', return_value=False), \
                patch.object(mens_d1_jobs, 'finish') as finish:
            runner._collect(job, dict(id='reserved'), SimpleNamespace(ends_at=at+timedelta(hours=1)))
        runner.cbbd_fetch.assert_not_called()
        self.assertEqual(finish.call_args.kwargs, dict(error=result_scope.EXCLUDED, no_dispatch=True))

    def test_schedule_pages_strip_unbet_scores_and_result_rows_recheck_occurrence(self):
        target = dict(event(), league='NCAAB')
        def row(identity='bet', **changes):
            return dict(dict(source_game_id=identity, scheduled_start=target['starts_at'], teams=[
                dict(source_team_id='provider-home', display_role='home', canonical_id='home', score=100, period_scores=[50,50]),
                dict(source_team_id='provider-away', display_role='away', canonical_id='away', score=90, period_scores=[45,45])]), **changes)
        bet = row()
        unbet = row('unbet')
        proof = dict(event=target, schedule=bet)
        job = dict(source='source', game_date='2026-12-19', kind='schedule')
        at = stamp(target['starts_at'])
        with patch.object(mens_d1_jobs, '_ticket_occurrences', return_value={'bet': proof}), \
                patch.object(mens_d1_jobs.coverage, '_team', side_effect=lambda team, source: team):
            normalized = mens_d1_jobs._admitted_rows(Mock(), job, [bet, unbet], at)
            self.assertEqual(normalized[0]['teams'][0]['score'], 100)
            self.assertIsNone(normalized[1]['teams'][0]['score'])
            self.assertIsNone(normalized[1]['teams'][0]['period_scores'])
            job['kind'] = 'results'
            self.assertEqual(mens_d1_jobs._admitted_rows(Mock(), job, [row(scheduled_start='2026-12-20T20:00:00Z')], at), [])
            self.assertEqual(mens_d1_jobs._admitted_rows(Mock(), job, [row(teams=list(reversed([
                dict(bet['teams'][0], display_role='away'), dict(bet['teams'][1], display_role='home')
            ])))], at), [])
            self.assertEqual(mens_d1_jobs._admitted_rows(Mock(), job, [row(scheduled_start=None)], at), [row(scheduled_start=None)])
