"""A Novig comparison and a Paper action use the same evidence but different clocks."""

from datetime import timedelta
from email.utils import format_datetime

from app.collection.novig_experiment_depth import BOOK_FRESH_SECONDS, _expiry, _fee
from app.dashboard.dashboard_snapshot import DEFAULT_VIEW, DashboardSnapshot, apply_saved_deadlines
from app.storage import native_trading, native_trading_paper
from app.storage.store import stamp
from tests.novig_paper_fixture import production_receipt
from tests.pregame_fixture import AT, PregameFixture, page
from tests.test_execution_framework import PHASE_TERMS
from tests.test_native_trading_sql import native_book


def paired_page():
    data = page()
    data['data'][0]['odds']['points-home-game-sp-home']['byBookmaker']['draftkings']['odds'] = '-110'
    return data


def cached_book(db, at):
    source, book = native_book(db, at)
    book['_record']['comparison_source_metadata'] = {'alternate': False}
    book.update(source_at=None, levels=[dict(price='0.48', quantity='10625')],
                fee=_fee(PHASE_TERMS, at, dashboard=True))
    receipt = production_receipt(book)['receipts'][0]
    receipt.update(date=format_datetime(at - timedelta(seconds=4), usegmt=True), age='4',
                   **{'cache-control': 'public, max-age=5, stale-while-revalidate=5'})
    book['valid_until'] = _expiry(receipt, BOOK_FRESH_SECONDS).isoformat()
    return source, book


def read(db, at, **options):
    return native_trading.dashboard(db, at=at, until=at + native_trading.HORIZON,
                                    view='upcoming', include_schedule=False, **options)


def snapshot(db, at):
    return DashboardSnapshot(dict(read(db, at, worktable=True), read_at=at.isoformat()))


class ComparisonClock(PregameFixture):
    async def test_execution_deadline_alone(self):
        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.assertEqual(db.execute('SELECT count(*) AS n FROM ev_experiment_record').fetchone()['n'], 0)
            self.ingest(db, paired_page())
            source, book = cached_book(db, at)
            self.assertEqual(native_trading.publish(db, {'one': book}, at=at)['published'], 1)
            deadline = at + timedelta(seconds=1)
            self.assertEqual(stamp(book['valid_until']), deadline)
            board = snapshot(db, at)
            saved = board.select(None, None, None, **DEFAULT_VIEW)
            initial, = saved['rows']
            game = (initial['source_event_id'], stamp(source['scheduled_start']))
            tick = timedelta(microseconds=1)
            for when in (at, deadline - tick, deadline, deadline + tick, at + timedelta(minutes=12)):
                paper = native_trading_paper.paper_offers(
                    db, game=game, at=when, minimum_ev=0, observed=True, venue='novig',
                    require_execution_authority=True)
                self.assertEqual(len(paper.candidates), int(when < deadline))
                if when >= deadline:
                    self.assertEqual(paper.rejections, {'native_book_confirmation_expired': 1})

                for focused in (True, False):
                    counts = native_trading.dashboard_books(db, at=when, sport=None, family=None,
                                                            focused=focused, timings={})
                    venue, = [v for v in counts['confirmed_venue_books']['venues'] if v['venue'] == 'novig']
                    self.assertEqual(venue['confirmed_priced_markets'], int(when < deadline))

                # Probe the unpinned SQL filter separately. A watched id bypasses that filter.
                for name, packet in (
                    ('direct', read(db, when, live_projection=True, pins=[initial['id']])),
                    ('focused', read(db, when, focused=True, live_projection=True)),
                    ('open', board.select(None, None, None, at=when, **DEFAULT_VIEW)),
                    ('prepared', apply_saved_deadlines(saved, when)),
                    ('rebuilt', snapshot(db, when).select(None, None, None, **DEFAULT_VIEW)),
                ):
                    with self.subTest(path=name, clock=when):
                        self.assertEqual(len(packet['positive_offers']), 1)
                        if 'rows' in packet:
                            self.assertEqual((packet['total'], packet['live_total']), (1, 1))
                        row, = packet['positive_offers']
                        self.assertEqual(row['revision'], initial['revision'])
                        self.assertEqual(row['display'], dict(net_ev='2.57%', fair_odds='+100', posted_odds='+108'))
                        self.assertEqual(row['calculation']['net_ev_ratio'], '32081/1249919')
                        if name != 'focused':
                            full, = packet['tracked_offers'] if name == 'direct' else packet['rows']
                            self.assertEqual(full['liquidity']['modeled_fee_usd'], '0.38398')
                            self.assertEqual(full['liquidity']['available_purchase_usd'], '51')
                        self.assertEqual(stamp(row['times']['received_at']), at)
                        authority = row['quote_authority']
                        self.assertEqual(stamp(authority['book_valid_until']), deadline)
                        self.assertEqual(authority['eligible'], when < deadline)

    async def test_ordinary_reads_do_not_consult_experiment_records(self):
        from unittest.mock import patch

        at = stamp(AT)
        when = at + timedelta(seconds=10)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, paired_page())
            _, book = cached_book(db, at)
            execute = db.execute

            def ordinary(sql, *args, **kwargs):
                self.assertNotIn('ev_experiment_', str(sql).lower())
                return execute(sql, *args, **kwargs)

            def compare():
                with patch.object(db, 'execute', ordinary):
                    wide = snapshot(db, when).select(None, None, None, at=when, **DEFAULT_VIEW)
                    row, = wide['rows']
                    self.assertEqual(row['display']['net_ev'], '2.57%')
                    self.assertFalse(row['quote_authority']['eligible'])
                    focused = read(db, when, focused=True, live_projection=True, pins=[row['id']])
                    return wide['rows'], wide['positive_offers'], wide['valuation_coverage'], focused

            # The optional Paper observer can have no access to the study.
            # Fail the actual SQL statement inside its savepoint and verify
            # the market commit and diagnostic survive independently.
            def no_study(sql, *args, **kwargs):
                if 'ev_experiment_' in str(sql).lower():
                    return execute('SELECT * FROM public.missing_study_table')
                return execute(sql, *args, **kwargs)

            with patch.object(db, 'execute', no_study):
                self.assertEqual(native_trading.publish(db, {'one': book}, at=at)['published'], 1)
            self.assertTrue(db.execute("""SELECT 1 FROM receipt_audit_gap
                WHERE boundary='paper_t10_offer' AND reason='write_unavailable'""").fetchone())
            baseline = compare()
            db.execute("""INSERT INTO ev_experiment_record(id,kind,refs,payload,payload_bytes)
                VALUES ('policy','policy','{}','{}',2),('schedule','schedule','{}','{}',2)""")
            self.assertEqual(compare(), baseline)  # Defined but not activated.
            db.execute("UPDATE ev_experiment_accounting SET policy_id='policy', activated_at=%s", (at,))
            db.execute("""INSERT INTO ev_experiment_game
                (id,policy_id,provider,source_event_id,event,discovered_at,first_observed_at,schedule_id)
                VALUES ('A','policy','sportsgameodds','unrelated','{}',%s,%s,'schedule')""", (at, at))
            self.assertEqual(compare(), baseline)
            for label, state, seconds in (
                ('scheduled', 'pending', 1200), ('rescheduled', 'pending', 300),
                ('approaching', 'pending', 30), ('due', 'pending', 0),
                ('overlap', 'pending', 0), ('stuck', 'claimed', -300),
                ('failed', 'failed', -300), ('completed', 'completed', -300),
            ):
                with self.subTest(study=label):
                    target = when + timedelta(seconds=seconds)
                    db.execute("""INSERT INTO ev_experiment_task
                        (game_id,checkpoint,schedule_id,state,target_at,deadline_at)
                        VALUES ('A',%s,'schedule',%s,%s,%s)
                        ON CONFLICT (game_id,checkpoint) DO UPDATE SET state=excluded.state,
                          target_at=excluded.target_at,deadline_at=excluded.deadline_at""",
                               ('early' if label == 'overlap' else 'late', state, target, target + timedelta(minutes=10)))
                    self.assertEqual(compare(), baseline)

    async def test_dead_collector_requires_new_venue_evidence_after_restart(self):
        from unittest.mock import patch

        from app.collection.runtime_status import HEARTBEAT_SECONDS, RuntimeState
        from app.storage.native_trading_dashboard import novig_availability

        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, paired_page())
            _, book = cached_book(db, at)
            native_trading.publish(db, {'one': book}, at=at)
            runtime = RuntimeState()
            runtime.started_at = at
            status = dict(worker_health=dict(feeds=[
                dict(provider='novig', owner='dashboard_collector', state='receiving', last_accepted_at=AT)]))
            owner = dict(runtime_id='first', state='running', dispatch=True, status=status, config={},
                         states={}, fingerprint='fixture', paused_sources=[], global_stopped=False)
            with patch('app.collection.runtime_status.clock', return_value=at):
                runtime._write_authority(db, owner)
            board = snapshot(db, at)
            quiet = at + timedelta(seconds=HEARTBEAT_SECONDS)
            self.assertEqual(read(db, quiet)['live_total'], 1)
            when = quiet + timedelta(seconds=1)
            for state in ('dead', 'restarted'):
                if state == 'restarted':
                    with patch('app.collection.runtime_status.clock', return_value=when):
                        runtime._write_authority(db, dict(owner, runtime_id='next'))
                availability = novig_availability(db, at=when)
                self.assertEqual(availability['unknown'], state == 'dead')
                for packet in (read(db, when), board.select(None, None, None, at=when,
                                                            novig=availability, **DEFAULT_VIEW)):
                    self.assertEqual(packet['live_total'], 0)
                    row, = packet['rows']
                    self.assertEqual(row['book_status'], 'needs_recheck')
                    self.assertFalse(row['quote_authority']['eligible'])
                    self.assertEqual(row['last_calculation']['net_ev_percent'], '3208100/1249919')
            received = when + timedelta(seconds=2)
            new = production_receipt(dict(book, received_at=received.isoformat(),
                                          valid_until=(received + timedelta(seconds=5)).isoformat()))
            native_trading.publish(db, {'one': new}, at=received)
            self.assertEqual(read(db, received)['live_total'], 1)
            for control in ("paused_sources='[\"novig\"]'", "paused_sources='[\"the_odds_api\"]'",
                            "paused_sources='[]', global_stopped=true"):
                db.execute('UPDATE data_runtime SET ' + control + ' WHERE singleton')
                self.assertEqual(read(db, received)['live_total'], 0)
                self.assertTrue(novig_availability(db, at=received)['unknown'])

    async def test_observed_fees_match_inventory_and_filtered_pins_at_selected_size(self):
        at = stamp(AT)
        when = at + timedelta(seconds=9)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, paired_page())
            _, book = cached_book(db, at)
            book["levels"][0]["quantity"] = "3125"  # $15 at the ask
            native_trading.publish(db, {"one": book}, at=at)
            row, = read(db, when, min_depth_usd="10")["rows"]
            for focused in (False, True):
                packet = read(db, when, min_depth_usd="10", odds_min=-105, odds_max=105,
                              live_projection=True, focused=focused, pins=[row["id"]])
                pin, = packet["tracked_offers"]
                self.assertEqual(pin["eligibility_reason"], "odds_outside_range")
                self.assertEqual(pin["liquidity"]["modeled_fee_usd"], "0.15358")
                self.assertIsNone(pin["display"]["net_ev"])
                self.assertFalse(packet["positive_offers"])

            for size, view in (("10", "fresh"), ("25", "fresh"), ("25", "unavailable")):
                with self.subTest(size=size, view=view):
                    direct = native_trading.dashboard(db, at=when, until=when + native_trading.HORIZON,
                                                      min_depth_usd=size, view=view)
                    board = DashboardSnapshot(dict(read(db, when, min_depth_usd=size, worktable=True),
                                                   read_at=when.isoformat()))
                    prepared = board.select(None, None, None, **dict(DEFAULT_VIEW, view=view))
                    for packet in (direct, prepared):
                        quote, = packet["rows"]
                        depth = quote["liquidity"]
                        self.assertEqual(depth["intended_stake_usd"], size)
                        self.assertEqual(depth["best_level_purchase_usd"], "15")
                        self.assertEqual(depth.get("modeled_fee_usd"), "0.15358" if size == "10" else None)
                        self.assertEqual(quote["display"]["net_ev"], "2.57%" if size == "10" else None)
