"""Verify prospective Paper decisions, signed FOK dispatch and recovery."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction as F
from functools import partial
from tempfile import TemporaryDirectory
from threading import Event
from unittest import skipUnless
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from app.collection.native_trading_identity import native_event, record
from app.comparison.native_observation import revision
from app.comparison.sgo_native_binding import settlement_profile
from app.research import execution_framework as execution, experiment, novig_paper_automation as auto, paper_board
from app.research.novig_quote_check_paper import check_paper_quote
from app.storage import native_trading
from app.storage.store import stamp
from tests.latest_board_fixture import SOCKET
from tests.novig_paper_fixture import PaperVenue, fingerprint, production_receipt, seed, setup_campaign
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


def test_paper_adverse_price_and_fee_checks_retain_both_evs():
    decision = dict(version=auto.EXECUTION_AUDIT_VERSION, target_profit_usd='25', minimum_ev='.03',
                    approved_limit_price='.445', approved_adverse_price_movement=None,
                    modeled_net_ev='.08', effective_price=str(F('.4825') / F('1.08')),
                    reference={'fair_probability':'.4825'}, cash_commitment_usd='30')
    risk = execution._default_risk(decision)
    zero_fee = {'preGame': None}

    evidence = {}
    with pytest.raises(auto.Skip, match='paper_ev_at_or_below_minimum'):
        auto.full_size({F('.50'): 20000}, zero_fee, decision, risk, evidence=evidence)
    sizing = evidence['sizing']
    assert F(sizing['dashboard_ev']) == F('.08')
    assert F(sizing['paper_ev']) == F('-.035')
    assert sizing['limits_checked'][0]['depth'] == 20000

    with pytest.raises(auto.Skip, match='paper_price_movement_limit'):
        auto.full_size({F('.45'): 20000}, zero_fee, decision, risk, evidence=evidence)
    assert F('.03') < F(evidence['sizing']['paper_ev']) < F('.08')

    with pytest.raises(auto.Skip, match='paper_effective_price_worse'):
        auto.full_size({F('.445'): 20000}, PHASE_TERMS, decision, risk, evidence=evidence)
    assert F(evidence['sizing']['limits_checked'][-1]['fee_bound']) > 0
    better = auto.full_size({F('.445'): 20000}, zero_fee, decision, risk, evidence=evidence)
    assert F(better['ev']) > F('.08') and F(better['minimum_net_win']) >= 25


def test_current_paper_plan_reprices_and_rechecks_strict_floor_and_configured_caps():
    decision = dict(target_profit_usd='25', minimum_ev='.03', approved_limit_price='.20',
                    modeled_net_ev='.30', effective_price='.2', cash_commitment_usd='7')
    risk = execution._default_risk(decision)
    current = dict(fair_probability='.525', limit_price='.49')
    book = {F('.50'): 10000}
    evidence = {}
    plan = auto.full_size(book, PHASE_TERMS, decision, risk, current=current, evidence=evidence)
    assert F('.03') < F(plan['ev']) < F(decision['modeled_net_ev'])
    assert F(plan['minimum_net_win']) >= 25
    assert F(plan['maximum_cash']) > F(decision['cash_commitment_usd'])
    assert plan['limit'] == Decimal('.5')
    assert evidence['sizing']['adverse_price_movement'] is None
    with pytest.raises(auto.Skip, match='paper_price_movement_limit'):
        auto.full_size(book, PHASE_TERMS, decision, dict(risk, price_movement_limit='.005'), current=current)
    with pytest.raises(auto.Skip, match='paper_cost_ceiling'):
        auto.full_size(book, PHASE_TERMS, decision, dict(risk, per_order_budget='24'), current=current)
    fixed = dict(native_quantity=plan['quantity'], limit_price=plan['limit'])
    assert auto.full_size(book, PHASE_TERMS, decision, risk, current=current, order=fixed) == plan
    exact_floor = dict(current, fair_probability=str(F(plan['effective_price']) * F('1.03')))
    with pytest.raises(auto.Skip, match='paper_ev_at_or_below_minimum'):
        auto.full_size(book, PHASE_TERMS, decision, risk, current=exact_floor, order=fixed)
    with pytest.raises(auto.Skip, match='paper_insufficient_depth'):
        auto.full_size({F('.505'): 10000}, PHASE_TERMS, decision, risk, current=current, order=fixed)


@pytest.mark.parametrize(('open_limit', 'daily_limit'), [
    ('15', None), (None, '25'), ('15', '30'), ('20', '25'), (None, None),
])
def test_paper_budget_allows_equality_at_each_enabled_limit(open_limit, daily_limit):
    risk = dict(open_exposure_budget=open_limit, daily_loss_limit=daily_limit)
    exposure = dict(open_cash=Decimal('4.68656'), daily_cash=Decimal('14.68656'))
    assert not auto._exceeds_budget(risk, exposure, Decimal('10.31343'))
    assert not auto._exceeds_budget(risk, exposure, Decimal('10.31344'))
    enabled = open_limit is not None or daily_limit is not None
    assert auto._exceeds_budget(risk, exposure, Decimal('10.31345')) is enabled


@pytest.mark.parametrize(('first_reason', 'expected_attempts', 'terminal'), [
    ('paper_ev_at_or_below_minimum', [1, 2], None),
    ('paper_reconciliation_hold', [1], 'paper_reconciliation_hold'),
])
def test_candidate_search_advances_only_after_eligible_no_send(first_reason, expected_attempts, terminal):
    candidates = [dict(candidate_ticket_id=str(rank), candidate=dict(rank=rank, ticket_id=str(rank)))
                  for rank in (1, 2, 3)]
    stop = Event()
    with (patch.object(auto, '_candidates', return_value=(candidates, ())),
          patch.object(auto, '_execute', side_effect=[first_reason, None]) as execute,
          patch.object(auto, '_save_search') as save):
        auto._search_candidates(MagicMock(), MagicMock(), MagicMock(), {}, stop)
    assert [call.args[3]['candidate']['rank'] for call in execute.call_args_list] == expected_attempts
    persisted = save.call_args.args[2]
    assert [candidate['rank'] for candidate in persisted['candidates']] == [1, 2, 3]
    assert persisted['terminal_reason'] == terminal
    assert persisted.get('selected_ticket_id') == ('2' if terminal is None else None)


@pytest.mark.parametrize('status', ['filled', 'rejected_unfilled', 'awaiting_reconciliation'])
def test_selected_order_ends_the_search_even_before_selection_is_saved(status):
    first, other = [dict(rank=rank, ticket_id=str(rank), revision='saved', production_ev='0.1') for rank in (1, 2)]
    search = dict(candidates=[first, other], terminal_reason=None)
    source = dict(candidate_search=search, candidate=first,
                  preflights=[dict(candidate=first, reason=None, intent_id='order')])
    for recorded in (False, True):
        if recorded:
            search['selected_ticket_id'] = first['ticket_id']
        summary = auto._attempt_summary(source, status, None, 'order', True)
        selected, untried = summary['attempts']
        assert selected == summary['selected_candidate']
        assert selected['status'] == status and selected['intent_id'] == 'order'
        assert untried['status'] == 'not_reached' and untried['intent_id'] is None


def test_guarded_candidate_fallback_requires_known_no_send():
    db = MagicMock()
    order = dict(id='fixture-intent', venue_order_id=None, dispatched_at=True, state='rejected')
    event = db.execute.return_value.fetchone
    event.return_value = {'evidence': {'code': 'FOK_INSUFFICIENT_DEPTH', 'unsent': False}}
    assert auto._known_no_send(db, order) is None
    event.return_value = {'evidence': {'code': 'paper_evidence_expired_before_post', 'unsent': True}}
    assert auto._known_no_send(db, order) == 'paper_evidence_expired_before_post'
    assert auto._known_no_send(db, dict(order, state='needs_reconciliation')) is None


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


def paper_read_fixture(tmp_path):
    venue = PaperVenue(tmp_path)
    start = experiment.utc() + timedelta(hours=2)
    venue.start = start.replace(microsecond=start.microsecond // 1000 * 1000)
    venue.labels = dict(home='Boston Celtics', away='Los Angeles Lakers')
    event = native_event(
        'novig', 'production-event', 'NBA', venue.start,
        {side: f'novig:team:{subject}' for side, subject in venue.source_subjects.items()},
        venue.labels, proof={'subjects': venue.source_subjects}, shared={'sportradar_match_urn': venue.sr},
    )
    settlement = settlement_profile('NBA', 'spread', F('-1.5'), 'FMV')
    offer = record('novig', event, 'production-market', 'production-outcome', 'buy', 'spread', 'home', '-1.5',
                   settlement=settlement, main=True)
    book = dict(venue='novig', event_id=event['id'], market_id='production-market',
                outcome_id='production-outcome', opposite_outcome_id='production-opposite', payout_usd='1/100',
                contract=dict(family='spread', period='full_game', selected_side='home',
                              signed_line='-1.5', starts_at=event['scheduled_start']),
                receipts=[{'source': 'novig_public_v3'}])
    return venue, book, offer


@pytest.mark.parametrize('probability', ('.25', '.292', '.4'))
def test_read_only_check_retains_any_ev_sign_at_full_size(tmp_path, probability):
    venue, book, offer = paper_read_fixture(tmp_path)
    methods = []
    respond = venue._respond

    def observed(request):
        methods.append(request.method)
        return respond(request)

    venue._respond = observed
    comparison = dict(limit_price='.28', modeled_stake_usd='11', modeled_win_receipt_usd='36',
                      modeled_net_ev='.05')
    report = check_paper_quote(book, offer, {'probability': probability}, approved=comparison,
                               adapter_factory=venue.adapter)
    assert report['status'] == 'observed', report
    assert methods == ['GET'] * 5 and venue.posts == []
    assert report['market_id'] == venue.market
    assert report['sizing']['full_size_supported']
    result = report['sizing']['full_size']
    assert result['quantity'] == 3532
    assert F(result['ev']) == F(probability) / F('.292') - 1
    assert report['sizing']['best_ask_ev'] == result['ev']
    assert report['sizing']['approval']['reason'] == 'paper_price_movement_limit'


def test_read_only_check_preserves_thin_book_and_missing_reference(tmp_path):
    venue, book, offer = paper_read_fixture(tmp_path)
    venue.mode = 'thin'
    report = check_paper_quote(book, offer, None, adapter_factory=venue.adapter)
    assert report['status'] == 'observed', report
    assert report['levels'] == [{'price': str(F('.285')), 'quantity': 50}]
    assert report['reference_status'] == 'unavailable'
    assert report['sizing']['full_size_supported'] is False
    assert report['sizing']['full_size'] is None
    assert report['sizing']['best_ask_ev'] is None
    assert venue.posts == []


def test_paper_tick_reconciles_claimed_orders_and_skips_only_an_unreadable_frozen_audit():
    connection = MagicMock()
    connection.__enter__.return_value = connection
    connection.execute.return_value.fetchone.return_value = {'held': True}
    adapter = MagicMock()
    sent = dict(ticket_id='sent', dispatched_at=True, connection_id=adapter.connection_id, intent_id='order')
    unreadable = dict(ticket_id='unreadable', dispatched_at=None)
    healthy = dict(ticket_id='healthy', dispatched_at=None)
    connection.execute.return_value.fetchall.return_value = [sent, unreadable, healthy]
    connector = MagicMock(return_value=connection)
    with (patch.object(auto, 'hydrate', side_effect=[ValueError('decision_audit_evidence_manifest_invalid'), healthy]) as read,
          patch.object(auto, '_reconcile') as reconcile,
          patch.object(auto, '_save_skip') as skip,
          patch.object(auto, '_execute') as execute):
        auto.tick(connector, adapter_factory=lambda: adapter)
    assert [call.args[1] for call in read.call_args_list] == [unreadable, healthy]
    reconcile.assert_called_once_with(connector, 'order', adapter)
    skip.assert_called_once_with(connection, unreadable, 'paper_evidence_unverified',
                                 {'decision_audit_status': 'unavailable'})
    assert execute.call_count == 1 and execute.call_args.args[3] == healthy


@pytest.mark.parametrize(('occurrence', 'mode', 'reason', 'basis'), [
    ('sacramento', 'fill', None, 'same_ordered_paper_catalog_aliases'),
    ('sacramento', 'reversed_participants', 'paper_participant_roles_conflict', None),
    ('sacramento', 'missing_participant_name', 'paper_participant_roles_conflict', None),
    ('sacramento', 'wrong_side', 'paper_exact_market_unavailable', None),
    ('niagara', 'fill', None, 'same_ordered_catalog_team_ids'),
    ('niagara', 'missing_schedule', 'paper_participant_roles_conflict', None),
    ('niagara', 'reversed_schedule', 'paper_participant_roles_conflict', None),
])
def test_ncaab_paper_catalog_binds_observed_aliases_and_rejects_reversals(tmp_path, occurrence, mode, reason, basis):
    venue = PaperVenue(tmp_path)
    start = experiment.utc() + timedelta(hours=2)
    venue.start = start.replace(microsecond=start.microsecond // 1000 * 1000)
    venue.league, venue.buy_side = 'NCAAB', 'away'
    venue.mode = mode
    proof = {'subjects': venue.source_subjects}
    if occurrence == 'sacramento':
        venue.strike, venue.sr = '1.5', 'sr:match:74952158'
        venue.labels = dict(home='FRES', away='SAC')
        venue.participant_names = dict(home='Fresno State', away='Sacramento State')
        if mode == 'missing_participant_name':
            venue.participant_names['away'] = None
        source_labels = dict(home='FRES', away='Sacramento State')
    else:
        venue.strike, venue.sr = '-19.5', 'sr:match:74939712'
        venue.labels = dict(home='DUQ', away='NIA')
        venue.participant_names = dict(home='Duquesne', away='Niagara')
        source_labels = dict(home='DUQ', away='NIAG')
        if mode != 'missing_schedule':
            home, away = 'NCAAB:M:D1:NCAA194', 'NCAAB:M:D1:NCAA482'
            if mode == 'reversed_schedule':
                home, away = away, home
            proof['schedule_matchup'] = dict(home=home, away=away, title='Niagara at Duquesne')
    line = str(-F(venue.strike))
    event = native_event(
        'novig', 'production-event', venue.league, venue.start,
        {side: f'novig:team:{subject}' for side, subject in venue.source_subjects.items()},
        source_labels, proof=proof,
        shared={'sportradar_match_urn': venue.sr},
    )
    settlement = settlement_profile(venue.league, 'spread', F(line), 'FMV')
    offer = record('novig', event, 'production-market', 'production-outcome', 'buy', 'spread', 'away', line,
                   settlement=settlement, main=True)
    book = dict(venue='novig', event_id=event['id'], market_id='production-market',
                outcome_id='production-outcome', opposite_outcome_id='production-opposite', payout_usd='1/100',
                contract=dict(family='spread', period='full_game', selected_side='away',
                              signed_line=line, starts_at=event['scheduled_start']),
                receipts=[{'source': 'novig_public_v3'}])
    report = check_paper_quote(book, offer, {'probability': '.4'}, adapter_factory=venue.adapter)
    assert report['reason'] == reason, report
    assert 'participant_receipt' in report
    if reason is None:
        assert report['status'] == 'observed'
        assert report['participant_basis'] == basis
        assert report['outcome_id'] == venue.away and report['opposite_outcome_id'] == venue.home
        assert report['line'] == line
        assert F(report['sizing']['full_size']['minimum_net_win']) >= 25
        assert F(report['sizing']['full_size']['ev']) == F('.4') / F('.292') - 1
    else:
        assert report['status'] == 'coverage_gap'
        assert 'sizing' not in report
    assert venue.posts == []


@skipUnless(SOCKET, 'Disposable PostgreSQL required')
class AutomationSQL(WaveFixture):
    async def test_markets_check_retains_the_saved_quote_without_buying_more_evidence_after_stop_or_kickoff(self):
        from unittest.mock import AsyncMock

        from app.research import novig_quote_check

        with TemporaryDirectory() as root:
            venue = self.configure(root, active=False)
            with self.connect() as db:
                seed(self, db, venue, label='verify-control')
                head = db.execute('''SELECT id,snapshot_id,starts_at FROM native_trading_offer
                    WHERE venue='novig' AND native_market_id='production-market-verify-control' ''').fetchone()
                identity = head['id'], head['snapshot_id']
                db.execute('UPDATE data_runtime SET global_stopped=true WHERE singleton')

            with (patch.object(novig_quote_check, 'check_production', AsyncMock()) as production,
                  patch.object(novig_quote_check, 'check_paper_quote') as paper):
                stopped = await novig_quote_check.verify_quote(None, identity, stake=F(25), connector=self.connect)
                assert stopped['reason'] == 'novig_collection_stopped'
                assert stopped['revision'] == identity[1]
                assert stopped['dashboard']['posted_odds']

                with self.connect() as db:
                    db.execute('''UPDATE data_runtime SET global_stopped=false,
                        paused_sources='["the_odds_api"]'::jsonb WHERE singleton''')
                paused = await novig_quote_check.verify_quote(None, identity, stake=F(25), connector=self.connect)
                assert paused['reason'] == 'novig_collection_stopped'

                with self.connect() as db:
                    db.execute("UPDATE data_runtime SET paused_sources='[]'::jsonb WHERE singleton")
                with patch.object(novig_quote_check, 'datetime') as verify_clock:
                    verify_clock.now.return_value = head['starts_at']
                    closed = await novig_quote_check.verify_quote(None, identity, stake=F(25), connector=self.connect)
                assert closed['reason'] == 'not_pregame'
                assert closed['dashboard']['posted_odds'] == stopped['dashboard']['posted_odds']
                production.assert_not_awaited()
                paper.assert_not_called()
            assert venue.posts == []

    async def test_markets_check_reads_positive_zero_and_negative_quotes_without_writing(self):
        from unittest.mock import AsyncMock

        from app.research import novig_quote_check

        with TemporaryDirectory() as root:
            venue = self.configure(root, active=False)
            checks = [('.45', 'positive'), ('.50', 'zero'), ('.55', 'negative')]
            with self.connect() as db:
                for index, (price, _) in enumerate(checks):
                    venue.sr = f'sr:match:{399000 + index}'
                    seed(self, db, venue, label=f'check-markets-{index}', price=price)
                originals = fingerprint(db)
                heads = db.execute('''SELECT id,snapshot_id FROM native_trading_offer
                    WHERE venue='novig' AND native_market_id LIKE 'production-market-check-markets-%'
                    ORDER BY native_market_id''').fetchall()
            with (patch.object(novig_quote_check, 'check_production', AsyncMock(return_value={})) as production,
                  patch.object(novig_quote_check, 'check_paper_quote', return_value={}) as paper):
                for head, (_, sign) in zip(heads, checks, strict=True):
                    identity = head['id'], head['snapshot_id']
                    report = await novig_quote_check.verify_quote(None, identity, stake=F(25), connector=self.connect)
                    assert report['revision'] == head['snapshot_id']
                    assert report['dashboard']['stake_calculation']['status'] == sign, report
                assert production.await_count == paper.call_count == 3
            with self.connect() as db:
                assert fingerprint(db) == originals
                assert db.execute('SELECT count(*) n FROM novig_paper_work').fetchone()['n'] == 0
            assert venue.posts == []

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
            game = seed(self, db, venue, **kwargs)
            self.assertGreater(paper_board.publish(db), 0)
            rows = [row for row in committed_rows(db, auto.CAMPAIGN) if row['source_event_id'] == game['source_event_id']]
            assert rows, db.execute('SELECT window_evidence FROM paper_t10_trail WHERE campaign_id=%s',
                                    (auto.CAMPAIGN,)).fetchall()
            decision, = rows
            return decision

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

    def test_primary_grade_does_not_release_alternate_order_exposure(self):
        with TemporaryDirectory() as root:
            venue = self.configure(root)
            first = self.write(venue, label='exposure-primary')
            ticket, = first['payload']['tickets']
            self.run_tick(venue)
            with self.connect() as db:
                result = auto.read_result(db, auto.CAMPAIGN, ticket['id'])
                assert result['status'] == 'filled', result
                # Bind the existing signed fill to a different occurrence candidate
                # so the fixture grade can only settle the modeled primary.
                db.execute('''UPDATE public.execution_order_intent
                    SET evidence_reference=evidence_reference || jsonb_build_object('reference',%s::text)
                    WHERE id=%s''', ('alternate-candidate', result['intent_id']))
                # A later result belongs to another start. The grader retained
                # the original loss after examining that newer head.
                original, _ = experiment._write(db, 'outcome', dict(schedule_id=first['schedule_id']),
                                                game_id=first['game_id'], checkpoint='outcome')
                head, _ = experiment._write(db, 'outcome', dict(supersedes_id=original),
                                            game_id=first['game_id'], checkpoint='outcome')
                db.execute('UPDATE public.ev_experiment_game SET outcome_id=%s WHERE id=%s',
                           (head, first['game_id']))
                db.execute('''INSERT INTO public.paper_first_decision_grade
                    (campaign_id,game_id,schedule_id,target_at,outcome_id,payload)
                    VALUES (%s,%s,%s,%s,%s,jsonb_build_object('result_head_id',%s::text,'tickets',
                        jsonb_build_object(%s::text,jsonb_build_object('state','loss'))))''',
                    (auto.CAMPAIGN, first['game_id'], first['schedule_id'], first['target_at'],
                     original, head, ticket['id']))
                with patch.dict('os.environ', PREDICT_NOVIG_ONLY='1'):
                    account = execution.settings(db)
                    assert account['live_configurations'] == []
                    assert account['paper_automation'] is None
                    assert Decimal(account['simulated_reserve']['open_cash']) == Decimal(result['spent'])
                execution.save_preview(db, auto.CAMPAIGN, {'open_exposure_budget':'15'})

            venue.sr = 'sr:match:123457'
            blocked, = self.write(venue, label='exposure-blocked')['payload']['tickets']
            self.run_tick(venue)
            with self.connect() as db:
                result = auto.read_result(db, auto.CAMPAIGN, blocked['id'])
                self.assertEqual(result['reason'], 'paper_exposure_limit')
                self.assertIsNone(result['dispatched_at'])
                result = auto.read_result(db, auto.CAMPAIGN, ticket['id'])
                db.execute('''UPDATE public.execution_order_intent
                    SET evidence_reference=evidence_reference || jsonb_build_object('reference',%s::text)
                    WHERE id=%s''', (ticket['id'], result['intent_id']))
                sent = stamp(result['dispatched_at'])
                execution.save_preview(db, auto.CAMPAIGN, {'daily_loss_limit':'15', 'open_exposure_budget':None})
            venue.sr = 'sr:match:123459'
            daily, = self.write(venue, label='exposure-daily')['payload']['tickets']
            # Pin just the daily accounting date across a possible midnight.
            with patch.object(auto, '_exposure', partial(auto._exposure, at=sent)):
                self.run_tick(venue)
            with self.connect() as db:
                result = auto.read_result(db, auto.CAMPAIGN, daily['id'])
                self.assertEqual(result['reason'], 'paper_exposure_limit')
                self.assertIsNone(result['dispatched_at'])
                execution.save_preview(db, auto.CAMPAIGN, {'daily_loss_limit':None, 'open_exposure_budget':'15'})
            self.assertEqual(len(venue.posts), 1)

            venue.sr = 'sr:match:123458'
            venue.order, venue.fill = str(uuid4()), str(uuid4())
            allowed, = self.write(venue, label='exposure-allowed')['payload']['tickets']
            self.run_tick(venue)
            with self.connect() as db:
                result = auto.read_result(db, auto.CAMPAIGN, allowed['id'])
                self.assertEqual(result['status'], 'filled', result)
            self.assertEqual(len(venue.posts), 2)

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

    def test_worse_paper_quote_skips_without_a_send_and_retains_preflight(self):
        with TemporaryDirectory() as root:
            venue = self.configure(root)
            for index, (ask, reason) in enumerate((
                ('.31', 'paper_price_movement_limit'),
                ('.74', 'paper_ev_at_or_below_minimum'),
            )):
                venue.sr = f'sr:match:{738234 + index}'
                venue.ask = Decimal(ask)
                ticket, = self.write(venue, label=f'adverse-{index}')['payload']['tickets']
                self.run_tick(venue)
                with self.connect() as db:
                    result = auto.read_result(db, auto.CAMPAIGN, ticket['id'])
                assert result['status'] == 'skipped' and result['reason'] == reason, result
                assert result['dispatched_at'] is None
                evidence = result['paper_evidence']
                assert evidence['levels'] == [{'price': str(F(ask)), 'quantity': 5000}]
                assert evidence['sizing']['dashboard_ev'] == ticket['ev']
                assert F(evidence['sizing']['paper_ev']) < F(ticket['ev'])
                assert evidence['decision_to_preflight_seconds'] >= 0
                assert len(evidence['preflights']) == 1
            assert venue.posts == []

    def test_expired_production_quote_waits_for_an_exact_unchanged_confirmation(self):
        with TemporaryDirectory() as root:
            venue = self.configure(root)
            with self.connect() as db:
                seed(self, db, venue, label='stale-then-confirm', quote_age=timedelta(seconds=25))
                saved = db.execute('''SELECT o.snapshot_id,s.payload FROM native_trading_offer o
                    JOIN native_trading_snapshot s ON s.id=o.snapshot_id WHERE o.venue=%s''', ('novig',)).fetchone()
                paper_board.publish(db)
                assert committed_rows(db, auto.CAMPAIGN) == []
                trace = db.execute('SELECT window_evidence FROM paper_t10_trail WHERE campaign_id=%s',
                                   (auto.CAMPAIGN,)).fetchone()['window_evidence']
                assert trace['reasons']['native_book_confirmation_expired']['count'] == 1

                receipt = saved['payload']['book']
                checked = experiment.utc()
                original_until = stamp(receipt['valid_until'])
                confirmed = production_receipt(dict(
                    receipt, _record=saved['payload']['record'],
                    received_at=checked.isoformat(), valid_until=(checked+timedelta(seconds=18)).isoformat(),
                ))
                assert native_trading.publish(db, {receipt['market_id']: confirmed}, at=checked)['published'] == 1
                assert paper_board.publish(db) > 0, db.execute(
                    'SELECT window_evidence FROM paper_t10_trail WHERE campaign_id=%s',
                    (auto.CAMPAIGN,)).fetchone()
                row, = committed_rows(db, auto.CAMPAIGN)
                ticket, = row['payload']['tickets']
                assert ticket['frozen_quote_id'] != saved['snapshot_id']
                assert stamp(ticket['evidence']['book_valid_until']) > original_until
                assert F(ticket['evidence']['posted_probability']) == F('.30')
                assert ticket['evidence']['book_revision'] == revision(receipt)
                assert row['quote_expires_at'] == stamp(ticket['evidence']['book_valid_until'])
            self.run_tick(venue)
            assert len(venue.posts) == 1

    def test_production_reprice_after_paper_preflight_fences_send(self):
        with TemporaryDirectory() as root:
            venue = self.configure(root)
            ticket, = self.write(venue)['payload']['tickets']

            def reprice():
                with self.connect() as db:
                    payload = db.execute('SELECT payload FROM native_trading_snapshot WHERE id=%s',
                                         (ticket['frozen_quote_id'],)).fetchone()['payload']
                    book = payload['book']
                    observed = experiment.utc()
                    new = production_receipt(dict(
                        book, _record=payload['record'], sequence=book['sequence']+1,
                        source_at=observed.isoformat(), received_at=observed.isoformat(),
                        valid_until=(observed+timedelta(seconds=20)).isoformat(),
                        levels=[dict(price='.31', quantity='6000')],
                    ))
                    assert native_trading.publish(db, {book['market_id']: new}, at=observed)['published'] == 1

            venue.after_book = reprice
            self.run_tick(venue)
            assert venue.posts == []
            with self.connect() as db:
                result = auto.read_result(db, auto.CAMPAIGN, ticket['id'])
            assert result['status'] == 'skipped' and result['reason'] == 'paper_source_price_changed', result
            recheck = result['paper_evidence']['send_recheck']['production_confirmed']
            assert recheck['revision'] != ticket['frozen_quote_id']
            assert F(recheck['book']['ask_price']) == F('.31')

    def test_exact_sequence_regression_after_catalog_fences_send(self):
        for regressed in (True, False):
            with self.subTest(regressed=regressed), TemporaryDirectory() as root:
                venue = self.configure(root)
                venue.sr = f'sr:match:{234561 + regressed}'
                ticket, = self.write(venue, label=f'catalog-sequence-{regressed}',
                                     quote_age=timedelta(seconds=4))['payload']['tickets']

                def recheck():
                    with self.connect() as db:
                        payload = db.execute('SELECT payload FROM native_trading_snapshot WHERE id=%s',
                                             (ticket['frozen_quote_id'],)).fetchone()['payload']
                        book = payload['book']
                        now = experiment.utc()
                        checked = now - timedelta(seconds=2) if regressed else now
                        catalog = production_receipt(dict(
                            book, _record=payload['record'], sequence=None, catalog_only=True,
                            source_at=None, received_at=checked.isoformat(),
                            valid_until=(checked+timedelta(seconds=20)).isoformat(),
                        ))
                        catalog['receipts'][0]['path'] = catalog['receipts'][0]['path'].removesuffix('/book')
                        assert native_trading.publish(db, {book['market_id']: catalog}, at=checked)['published'] == 1
                        if regressed:
                            lower = production_receipt(dict(
                                book, _record=payload['record'], sequence=book['sequence']-1,
                                source_at=None, received_at=now.isoformat(),
                                valid_until=(now+timedelta(seconds=20)).isoformat(),
                            ))
                            assert native_trading.publish(db, {book['market_id']: lower}, at=now)['published'] == 1

                venue.after_book = recheck
                self.run_tick(venue)
                with self.connect() as db:
                    result = auto.read_result(db, auto.CAMPAIGN, ticket['id'])
                if regressed:
                    assert venue.posts == []
                    assert result['status'] == 'skipped' and result['reason'] == (
                        'paper_source_book_sequence_regressed'), result
                    checked = result['paper_evidence']['send_recheck']['production_confirmed']
                    assert checked['approved_book_sequence'] == 10
                    assert checked['book']['sequence'] == 9
                    assert F(checked['book']['ask_price']) == F('.30')
                else:
                    assert result['status'] == 'filled', result
                    assert len(venue.posts) == 1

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

    def _observe_score(self, db, event, score, at):
        from app.storage.store import hashed

        source = dict(event, source='sportsgameodds', event_id=event['source_event_id'],
                      receipt_sha256=hashed(at.isoformat()), received_at=at.isoformat(),
                      knowledge_at=at.isoformat(), final=score is not None, home_score=score, away_score=90)
        if score is None:
            source['reason'] = 'sporting_result_score_conflict'
        assert experiment.observe_outcomes(db, [source], at=at)['matched'] == 1

    def test_exposure_tracks_two_ticketed_occurrences_through_correction_and_dispute(self):
        from app.research import paper_campaigns, paper_ledger, paper_live_results, result_scope
        from tests.test_paper_first_decision_wave_sql import seed_dashboard_wave

        with TemporaryDirectory() as root:
            venue = self.configure(root)
            first = self.write(venue, label='rescheduled', target=experiment.utc()-timedelta(minutes=3))
            self.run_tick(venue)
            with self.connect() as db:
                fresh = paper_campaigns.restart_novig_week(db, auto.CAMPAIGN)
                venue.order, venue.fill = str(uuid4()), str(uuid4())

                # The provider reuses the event ID at a new start with a new market.
                def rescheduled(*args, **kwargs):
                    kwargs['variant'] = ('rescheduled', 'BOS', 'LAL')
                    return seed_dashboard_wave(*args, **kwargs)

                with patch('tests.novig_paper_fixture.seed_dashboard_wave', side_effect=rescheduled):
                    seed(self, db, venue, label='new-market', production_fee=True,
                         target=stamp(fresh['activation_at'])+timedelta(milliseconds=2))
                assert paper_board.publish(db) > 0
                second, = committed_rows(db, fresh['id'])
                assert first['game_id'] == second['game_id'] and first['schedule_id'] != second['schedule_id']
            self.run_tick(venue)
            assert len(venue.posts) == 2
            with self.connect() as db:
                candidate = dict(id=uuid4(), connection_id=venue.adapter().connection_id)
                targets = {r['schedule_id']: r['event'] for r in result_scope.events(db, game_id=first['game_id'])}
                frozen = fingerprint(db)['paper_first_decision']
                # Each signed fill costs 3532 × $0.00285 plus a $0.21592 fee.
                spent = Decimal('10.28212')
                cases = [(first, 80, ('loss', 'unresolved'), spent),
                         (second, 110, ('loss', 'win'), 0),
                         (first, 105, ('win', 'win'), 0),
                         (first, None, ('conflicting', 'win'), spent)]
                for minute, (decision, score, states, open_cash) in enumerate(cases):
                    event = targets[decision['schedule_id']]
                    at = venue.start + timedelta(days=1, minutes=minute)
                    self._observe_score(db, event, score, at)
                    # A new, unprocessed head invalidates both old grades.
                    assert auto._exposure(db, candidate, at=at)['open_cash'] == 2 * spent
                    assert paper_live_results.publish(db) > 0
                    assert paper_live_results.publish(db) == 0
                    for row, state in zip((first, second), states):
                        trade, = paper_ledger.read_paper_trades(db, row['campaign_id'])['rows']
                        ticket, = row['payload']['tickets']
                        assert trade['result']['tickets'][ticket['id']]['state'] == state
                    expected = dict(open_cash=open_cash, daily_cash=0)
                    assert auto._exposure(db, candidate, at=at) == expected
                    assert fingerprint(db)['paper_first_decision'] == frozen

    def test_exposure_reserves_sent_cash_until_eastern_midnight_and_respects_legacy_grades(self):
        from app.research import paper_live_results, result_scope

        with TemporaryDirectory() as root:
            venue = self.configure(root)
            first = self.write(venue)
            self.run_tick(venue)
            with self.connect() as db:
                midnight = stamp('2026-07-02T04:00:00Z')
                sent = midnight - timedelta(seconds=1)
                order, = db.execute('''UPDATE execution_order_intent SET dispatched_at=%s
                    RETURNING id,connection_id,actual_cost,actual_fee,maximum_cash''', (sent,)).fetchall()
                candidate = dict(order, id=uuid4())
                assert order['actual_cost'] == Decimal('10.06620') and order['actual_fee'] == Decimal('0.21592')
                spent, maximum = Decimal('10.28212'), Decimal('10.31344')
                assert order['maximum_cash'] == maximum
                assert auto._exposure(db, order, at=sent) == dict(open_cash=0, daily_cash=0)
                assert auto._exposure(db, candidate, at=sent) == dict(open_cash=spent, daily_cash=spent)
                assert auto._exposure(db, candidate, at=midnight) == dict(open_cash=spent, daily_cash=0)
                target, = result_scope.events(db, game_id=first['game_id'])
                self._observe_score(db, target['event'], 80, venue.start + timedelta(hours=3))
                assert paper_live_results.publish(db) > 0
                db.execute("UPDATE paper_first_decision_grade SET payload=payload-'result_head_id'")
                assert auto._exposure(db, candidate, at=sent) == dict(open_cash=0, daily_cash=spent)
                assert auto._exposure(db, candidate, at=midnight) == dict(open_cash=0, daily_cash=0)
                # Explicit stale head must override even an apparently matching outcome_id.
                db.execute("""UPDATE paper_first_decision_grade SET payload=payload || '{"result_head_id":"stale"}'""")
                assert auto._exposure(db, candidate, at=sent) == dict(open_cash=spent, daily_cash=spent)
                db.execute("UPDATE paper_first_decision_grade SET payload=payload-'result_head_id'")
                # Project alternative intent snapshots without replaying or altering signed events.
                for state in ('queued', 'needs_reconciliation', 'open', 'partially_filled'):
                    quantity = 100 if state == 'partially_filled' else 0
                    db.execute('''UPDATE execution_order_intent SET state=%s,filled_quantity=%s,
                        actual_cost=%s,actual_fee=%s WHERE id=%s''',
                        (state, quantity, Decimal('.285') if quantity else 0,
                         Decimal('.00612') if quantity else 0, order['id']))
                    assert auto._exposure(db, candidate, at=sent) == dict(open_cash=maximum, daily_cash=maximum)
                    assert auto._exposure(db, candidate, at=midnight) == dict(open_cash=maximum, daily_cash=0)
                db.execute("""UPDATE execution_order_intent SET state='queued',dispatched_at=NULL,
                    filled_quantity=0,actual_cost=0,actual_fee=0 WHERE id=%s""", (order['id'],))
                assert auto._exposure(db, candidate, at=sent) == dict(open_cash=0, daily_cash=0)
