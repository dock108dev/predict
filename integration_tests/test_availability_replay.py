"""Disposable committed replay. No browser, notification consumer or provider."""

from copy import deepcopy
from datetime import timedelta
from email.utils import format_datetime
from fractions import Fraction as F
import json
import os
from pathlib import Path
from time import perf_counter

from app.collection.native_trading_identity import expected
from app.collection.sportsgameodds_adapter import parse_page
from app.storage import availability, native_trading
from app.storage.native_trading_dashboard import current_offers
from app.storage.native_trading_sgo_publication import drain_references, line_changes, queue_page
from app.storage.sgo_line_presence import observe
from app.storage.sportsgameodds_reference import prepare_page, upsert_rows
from app.storage.store import stamp
from integration_tests.test_f13_comparison import paired_page, read
from tests.pregame_fixture import AT, PregameFixture
from tests.test_native_trading_sql import native_book

K, P = 'kalshi', 'polymarket_us'
START = stamp(AT)


def when(index):
    return START + timedelta(milliseconds=index * 10)


def start_run(db):
    run = availability.control(db, 'start', None)['run_id']
    # Only the disposable fixture's native and SGO records use this historic clock.
    db.execute('UPDATE availability_run SET started_at=%s WHERE id=%s', (START, run))
    return run


def image(seed, venue, tick, price='0.40', quantity=1, *, withdrawn=False, discounted=False):
    book = deepcopy(seed)
    record = book['_record']
    event = record['event']
    side, opposite = ('yes', 'no') if venue == K else ('Long', 'Short')
    event.update(provider=venue, id=venue + '-event')
    market = venue + '-spread'
    record['quote'].update(venue=venue)
    record['quote']['source'].update(provider=venue, native_event_id=event['id'], native_market_id=market,
                                    native_side=side, native_outcome_id=side)
    book['contract'].update(expected(record))
    at = when(tick)
    rate = ('0.035' if discounted else '0.07') if venue == K else '0.11'
    book.update(
        venue=venue, event_id=event['id'], market_id=market, outcome_id=side,
        native_side=side, opposite_outcome_id=opposite, sequence=tick,
        received_at=at.isoformat(), source_at=at.isoformat(),
        valid_until=(at + timedelta(seconds=20)).isoformat(),
        receipts=[dict(status=200, received_at=at.isoformat(), date=format_datetime(at, usegmt=True))],
        payout_usd='1', quantity_increment='1', quantity_minimum='1', price_bands=[['.01', '.99', '.01']],
        levels=[] if withdrawn else [dict(price=price, quantity=str(quantity))],
        reason='native_market_withdrawn' if withdrawn else None,
        fee=dict(model='kalshi_direct_taker_order' if venue == K else 'polymarket_us_standard_taker_bound',
                 coefficient=rate, schedule_revision='fixture-' + rate),
    )
    return book


def queue_reference(db, at, odds, *, paired=True):
    data = paired_page()
    for odd in data['data'][0]['odds'].values():
        home = odd['sideID'] == 'home'
        for name in ('fanduel', 'draftkings'):
            odd['byBookmaker'][name].update(odds=odds[0 if home else 1], available=paired or home,
                                            lastUpdatedAt=at.isoformat())
    parsed = parse_page(json.dumps(data).encode(), at.isoformat())
    rows = prepare_page(parsed)
    with db.transaction():
        changes, replacements = [], set()
        upsert_rows(db, rows, dashboard_changes=changes)
        observe(db, rows, dashboard_quote_ids=replacements)
        routes = [change for change, _ in changes] + line_changes(db, replacements)
        return queue_page(db, routes, received_at=at, receipt_sha256=parsed.receipt_sha256)


def ledger(db):
    assert not db.execute('SELECT reason,missed FROM availability_gap').fetchall()
    return db.execute('SELECT * FROM availability_observation ORDER BY id').fetchall()


def terms(row):
    original = row['original']
    level = original['book']['levels'][0]
    return (row['venue'], F(level['price']), F(level['quantity']), F(original['reference']['probability']))


def assert_values(db, at):
    # Direct order at 40 cents. Kalshi fee = .07 × 43 × .4 × .6 = .7224.
    # Poly retail upper fee = .11 × 44 × .4 × .6 = 1.1616 -> 1.16.
    expected = {K: (43, F('17.9224')), P: (44, F('18.76'))}
    board = read(db, at, live_projection=True)
    quotes = {q['venue']: q for row in board['rows'] for q in [row, *row['other_quotes']]}
    offers = {o['quote']['venue']: o['quote'] for o in current_offers(db, at=at, observed=True)}
    saved = db.execute('''SELECT o.venue,o.snapshot_id,s.payload FROM native_trading_offer o
        JOIN native_trading_snapshot s ON o.snapshot_id=s.id''').fetchall()
    assert set(quotes) == set(offers) == {r['venue'] for r in saved} == {K, P}
    for row in saved:
        venue = row['venue']
        contracts, cash = expected[venue]
        ev = F(contracts, 2) / cash - 1
        for quote in (row['payload']['row'], offers[venue], quotes[venue]):
            assert quote['revision'] == row['snapshot_id']
            assert F(quote['calculation']['net_ev_ratio']) == ev
            depth = quote['liquidity']
            assert F(depth['modeled_native_quantity']) == contracts
            assert F(depth['modeled_stake_usd']) == cash
            assert F(depth['modeled_win_profit_usd']) == contracts - cash
    return {venue: q['calculation']['net_ev_ratio'] for venue, q in quotes.items()}


class CommittedAvailability(PregameFixture):
    async def test_committed_material_changes_and_coalesced_sgo(self):
        with self.connect() as db:
            self.ingest(db, paired_page())
            _, seed = native_book(db, START)
            run = start_run(db)
            # All nine images share one publication turn. The same offer
            # revisits the original ask, then changes size and fee economics.
            books = [image(seed, K, 1), image(seed, P, 1, quantity=80),
                     image(seed, K, 2), image(seed, K, 3, '.39'), image(seed, K, 4),
                     image(seed, K, 5, quantity=2), image(seed, K, 6, quantity=2, discounted=True),
                     image(seed, K, 7, '.51'), image(seed, K, 8, quantity=2)]
            assert native_trading.publish(db, dict(enumerate(books)), at=when(8))['published'] == len(books)
            # Retry the original receipt and an out-of-order price.
            native_trading.publish(db, {'retry': books[-1], 'old': books[3]}, at=when(9))
            native_trading.publish(db, {'halt': image(seed, K, 10, withdrawn=True)}, at=when(10))
            native_trading.publish(db, {'back': image(seed, K, 11, quantity=2)}, at=when(11))

        # Nothing consumes NOTIFY. Reconnect, verify the exact pending rows,
        # then change only SGO, leaving its ordinary publication queue undrained.
        with self.connect() as db:
            base = ledger(db)
            assert [terms(row) for row in base] == [
                (venue, F(price), qty, F(1, 2)) for venue, price, qty in (
                    (K, '.4', 1), (P, '.4', 80), (K, '.39', 1), (K, '.4', 1),
                    (K, '.4', 2), (K, '.4', 2), (K, '.4', 2), (K, '.4', 2))]
            assert len({r['selection_id'] for r in base}) == 2
            assert len({r['episode'] for r in base}) == 4
            assert base[0]['episode'] == base[5]['episode']
            assert base[6]['episode'] != base[7]['episode']
            # A price drop and return in one batch survive reconnection.
            assert base[5]['detected_at'] <= stamp(base[6]['original']['below_threshold_at']) <= base[6]['detected_at']
            assert 'below_threshold_at' not in base[7]['original']  # Market withdrawal.
            assert all(r['original']['row']['line_role'] == 'alternate' for r in base)
            assert all(r['disposition'] == 'pending' and not r['sent_at'] for r in base)
            for row, cash, quantity in zip(base, ['17.9224', '18.76', '17.4861', '17.9224',
                                                '17.9224', '17.5612', '17.9224', '17.9224'],
                                           [43, 44, 43, 43, 43, 43, 43, 43], strict=True):
                depth = row['original']['row']['liquidity']
                assert F(depth['modeled_net_ev']) == F(quantity, 2) / F(cash) - 1
                assert depth['full_size_supported'] == (row['venue'] == P)
            even = ('-110', '-110')
            for second, (odds, paired) in enumerate([
                (('+110', '-110'), True), (even, True), (even, True),
                (('+150', '-150'), True), (even, True), (even, False), (even, True),
            ], 1):
                queue_reference(db, START + timedelta(seconds=second), odds, paired=paired)
            before = ledger(db)
            assert before[:len(base)] == base
            assert len(before) == 16
            assert all(r['original']['verification'] == 'combined' for r in before)
            for venue, quantity in ((K, 2), (P, 80)):
                events = [r for r in before[len(base):] if r['venue'] == venue]
                assert [terms(r) for r in events] == [(venue, F('.4'), quantity, probability)
                    for probability in [F(10, 21), F(1, 2), F(1, 2), F(1, 2)]]
                assert len({r['episode'] for r in events}) == 3
                assert len({r['original']['reference_delivery_revision'] for r in events}) == 4
                assert events[0]['episode'] == events[1]['episode']
                # Fair-only transitions are frozen before the ordinary queue coalesces them.
                assert events[1]['detected_at'] <= stamp(events[2]['original']['below_threshold_at']) <= events[2]['detected_at']
                assert 'below_threshold_at' not in events[3]['original']  # Missing opposing reference.
            assert len({r['episode'] for r in before}) == 8
            assert len({r['revision'] for r in before}) == 16
            with db.transaction():
                assert drain_references(db, at=when(800))['published'] == 2
            assert ledger(db) == before
            availability.control(db, 'stop', run)
            native_trading.publish(db, {'new': image(seed, P, 900, quantity=120)}, at=when(900))
            stopped = ledger(db)
            assert [r['id'] for r in stopped] == [r['id'] for r in before]
            assert {r['disposition'] for r in stopped} == {'stopped'}
            assert not db.execute('SELECT 1 FROM ev_experiment_record').fetchone()


class ThresholdTiming(PregameFixture):
    async def test_gap_reported_later_hides_window_in_reads_without_altering_original(self):
        from app.research import availability_report

        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, paired_page())
            _, seed = native_book(db, START)
            run = start_run(db)
            native_trading.publish(db, {1: image(seed, K, 1), 2: image(seed, K, 2, '.51'),
                                       3: image(seed, K, 3)}, at=when(3))
            initial, back = ledger(db)
            saved = back['original']['below_threshold_at']
            assert list(availability_report._records(db, run, None))[0]['below_threshold_at'] == saved
            db.execute("""INSERT INTO availability_gap (run_id,venue,reason,started_at,ended_at)
                VALUES (%s,%s,'rest_interrupted',%s,%s)""",
                (run, K, stamp(saved), back['detected_at']))
            assert not list(availability_report._records(db, run, None))[0]['below_threshold_at']
            assert db.execute('SELECT * FROM availability_observation ORDER BY id').fetchall() == [initial, back]

    async def test_return_before_capture_recovery_does_not_bridge_missing_evidence(self):
        from unittest.mock import patch

        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, paired_page())
            _, seed = native_book(db, START)
            start_run(db)
            native_trading.publish(db, {1: image(seed, K, 1), 2: image(seed, K, 2, '.51')}, at=when(2))
            with patch.object(availability, 'terms', side_effect=ValueError('synthetic')):
                native_trading.publish(db, {3: image(seed, K, 3)}, at=when(3))
            assert db.execute('SELECT reason FROM availability_gap').fetchone()['reason'] == 'capture_ValueError'
            native_trading.publish(db, {4: image(seed, K, 4, '.39')}, at=when(4))
            before, after = db.execute('SELECT * FROM availability_observation ORDER BY id').fetchall()
            assert before['episode'] != after['episode']
            assert 'below_threshold_at' not in after['original']
            assert after['disposition'] == 'pending'

    async def test_first_below_threshold_time_survives_until_exact_three_percent(self):
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, paired_page())
            _, seed = native_book(db, START)
            start_run(db)
            native_trading.publish(db, {1: image(seed, K, 1)}, at=when(1))
            native_trading.publish(db, {2: image(seed, K, 2, '.50')}, at=when(2))
            first = db.execute("SELECT terms->>'below_threshold_at' AS at FROM availability_head").fetchone()['at']
            assert stamp(first).utcoffset() == timedelta(0)
            native_trading.publish(db, {3: image(seed, K, 3, '.51')}, at=when(3))
            initial, = ledger(db)
            assert 'below_threshold_at' not in initial['original']
            # 43 contracts costing $17.9224 at 40 cents require .429304
            # probability for exactly 3% after the .7224 entry fee.
            src = initial['original']
            exact = native_trading.projection(
                src['record'], image(seed, K, 4), src['game_link'], dict(src['reference'], probability='.429304'),
                when(1000), None, at=when(4), fee_mode=src['fee_mode'])
            exact['row']['revision'] = 'exact-three'
            assert F(exact['row']['liquidity']['modeled_net_ev']) == F(3, 100)
            availability.capture(db, availability.active_run(db), [exact, exact], when(4))
            initial, returned = ledger(db)
            assert returned['episode'] != initial['episode']
            assert returned['original']['below_threshold_at'] == first
            assert initial['detected_at'] <= stamp(first) <= returned['detected_at']
            assert returned['disposition'] == 'pending'
            assert 'below_threshold_at' not in db.execute('SELECT terms FROM availability_head').fetchone()['terms']
            native_trading.publish(db, {5: image(seed, K, 5, '.39')}, at=when(5))
            initial, returned, change = ledger(db)
            assert change['episode'] == returned['episode']
            assert 'below_threshold_at' not in change['original']

    async def test_no_interval_across_other_exits_or_discontinuous_evidence(self):
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, paired_page())
            _, seed = native_book(db, START)
            start_run(db)
            native_trading.publish(db, {1: image(seed, P, 1)}, at=when(1))
            initial, = ledger(db)
            for case in ('odds', 'odds_after_drop', 'withdrawn', 'settlement', 'authority', 'expired', 'recovery', 'gap'):
                with self.subTest(case=case), db.transaction(force_rollback=True):
                    if case != 'odds':
                        native_trading.publish(db, {2: image(seed, P, 2, '.51')}, at=when(2))
                        assert 'below_threshold_at' in db.execute('SELECT terms FROM availability_head').fetchone()['terms']
                    if case in ('odds', 'odds_after_drop', 'withdrawn'):
                        # 10 cents is +900 with favorable EV, outside the study odds range.
                        native_trading.publish(db, {3: image(seed, P, 3, '.10', withdrawn=case == 'withdrawn')}, at=when(3))
                    back = deepcopy(initial['original'])
                    back['row']['revision'] = 'return-' + case
                    if case == 'gap':
                        availability.gap(db, availability.active_run(db), P, 'source_paused')
                        db.execute("UPDATE availability_gap SET ended_at=clock_timestamp()")
                    if case == 'settlement':
                        back['book']['contract']['settlement'] = 'different-contract'
                    if case == 'authority':
                        back['fee_mode']['revision'] = 'successor-mode'
                    if case == 'expired':
                        db.execute('UPDATE availability_head SET valid_until=%s', (when(4),))
                    availability.capture(db, availability.active_run(db), [back], when(4), recovering=case == 'recovery')
                    before, after = db.execute('SELECT * FROM availability_observation ORDER BY id').fetchall()
                    assert before['episode'] != after['episode']
                    assert 'below_threshold_at' not in after['original']
                    assert after['disposition'] == ('interrupted' if case == 'recovery' else 'pending')


class DashboardReplay(PregameFixture):
    async def test_same_dashboard_with_idle_and_backlogged_capture(self):
        samples, values = {}, []
        for state in ('disabled', 'active', 'backlogged'):
            with self.connect() as db, db.transaction(force_rollback=True):
                self.ingest(db, paired_page())
                _, seed = native_book(db, START)
                if state != 'disabled':
                    start_run(db)
                if state == 'backlogged':
                    native_trading.publish(db, {i: image(seed, K, i, quantity=i) for i in range(1, 12)},
                                           at=when(12))
                prior = len(ledger(db))
                images = {v: image(seed, v, 13, quantity=80) for v in (K, P)}
                started = perf_counter()
                assert native_trading.publish(db, images, at=when(13))['published'] == 2
                saved = perf_counter()
                values.append(assert_values(db, when(14)))
                finished = perf_counter()
                rows = ledger(db)
                assert len(rows) == prior + (0 if state == 'disabled' else 2)
                for row in rows[prior:]:
                    assert row['original']['row']['calculation']['net_ev_ratio'] == values[-1][row['venue']]
                samples[state] = dict(pending_before=prior, published=2, publish_ms=round((saved-started)*1000, 3),
                                      read_and_compare_ms=round((finished-saved)*1000, 3))
        assert values[0] == values[1] == values[2]
        if root := os.environ.get('PREDICT_CI_REPORT_ROOT'):
            (Path(root) / 'availability-replay.json').write_text(json.dumps(samples, indent=2))


class CoverageClock(PregameFixture):
    async def test_heartbeat_committed_during_coverage_poll_and_report(self):
        from unittest.mock import patch
        from psycopg.types.json import Jsonb
        from app.research import availability_report
        from app.storage import availability_jobs as jobs

        lanes = dict(kalshi_rest=dict(provider=K, state='receiving'),
                     polymarket_us_rest=dict(provider=P, state='receiving'),
                     polymarket_us_stream=dict(provider=P, state='receiving'))
        with self.connect() as db, self.connect() as writer:
            writer.execute("""INSERT INTO data_runtime
                (runtime_id,owner_pid,started_at,heartbeat_at,state,config,source_status,dispatch,status,fingerprint)
                VALUES ('feeds',1,clock_timestamp(),clock_timestamp(),'running','{}','{}',true,%s,'test')""",
                (Jsonb(dict(worker_health=dict(quote_lanes=lanes))),))
            availability.control(db, 'start', None)
            check_space = jobs.require_sql_runway

            def heartbeat():
                return writer.execute("""UPDATE data_runtime SET heartbeat_at=clock_timestamp()
                    RETURNING heartbeat_at""").fetchone()['heartbeat_at']

            def during_poll(*args):
                check_space(*args)
                heartbeat()

            # The worker has sampled its queue clock, but has not read feed health yet.
            with patch.object(jobs, 'require_sql_runway', side_effect=during_poll):
                jobs.maintain(db)
            assert not db.execute("SELECT reason FROM availability_gap").fetchall()

            # BEGIN precedes the first statement that acquires the report snapshot.
            with db.transaction():
                db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                observed = heartbeat()
                report = availability_report.read(db)
                assert stamp(report['as_of']) >= observed
                assert all(report['health'][name] == 'receiving' for name in lanes)

            for seconds in (-60, 60):
                writer.execute("UPDATE data_runtime SET heartbeat_at=clock_timestamp()+%s",
                               (timedelta(seconds=seconds),))
                jobs.maintain(db)
                assert db.execute("""SELECT count(*) n FROM availability_gap WHERE ended_at IS NULL
                    AND reason IN ('rest_interrupted','stream_interrupted')""").fetchone()['n'] == 3
                heartbeat()
                jobs.maintain(db)
                assert not db.execute("SELECT 1 FROM availability_gap WHERE ended_at IS NULL").fetchall()


class Recovery(PregameFixture):
    async def test_independent_book_feed_gaps_and_global_stop(self):
        from psycopg.types.json import Jsonb
        from app.storage.availability_jobs import maintain

        with self.connect() as db, db.transaction(force_rollback=True):
            run = availability.control(db, 'start', None)['run_id']
            for venue in (K, P):
                db.execute("""INSERT INTO availability_head
                    (run_id,offer_id,selection_id,venue,episode,valid_until,revision)
                    VALUES (%s,%s,%s,%s,gen_random_uuid(),clock_timestamp()+interval '1 hour','test')""",
                    (run, venue, venue, venue))
            db.execute("""INSERT INTO data_runtime
                (runtime_id,owner_pid,started_at,heartbeat_at,state,config,source_status,dispatch,status,fingerprint)
                VALUES ('feeds',1,clock_timestamp(),clock_timestamp(),'running','{}','{}',true,'{}','test')""")
            def clock():
                return db.execute("SELECT clock_timestamp() AS at").fetchone()['at'].isoformat()

            cutoff = clock()
            lanes = dict(kalshi_rest=dict(provider=K, state='failed', interrupted_through=cutoff),
                         polymarket_us_rest=dict(provider=P, state='receiving'),
                         polymarket_us_stream=dict(provider=P, state='backoff', interrupted_through=cutoff))

            def poll(stopped=False):
                db.execute("""UPDATE data_runtime SET heartbeat_at=clock_timestamp(),status=%s,global_stopped=%s""",
                           (Jsonb(dict(worker_health=dict(quote_lanes=lanes))), stopped))
                maintain(db)
                return {(r['venue'], r['reason']): r['ctid'] for r in db.execute(
                    "SELECT ctid,venue,reason FROM availability_gap WHERE ended_at IS NULL")}

            opened = poll()
            assert set(opened) == {(K, 'rest_interrupted'), (P, 'stream_interrupted')}
            assert poll() == opened  # No rewrites on an unchanged heartbeat.
            lanes['kalshi_rest'].update(state='receiving', last_committed_confirmation_at=clock())
            lanes['polymarket_us_stream'].update(state='receiving', last_committed_confirmation_at=cutoff)
            lanes['polymarket_us_rest'].update(state='failed', interrupted_through=clock())
            assert set(poll()) == {(P, 'stream_interrupted'), (P, 'rest_interrupted')}
            for lane in lanes.values():
                lane.update(state='receiving', last_committed_confirmation_at=clock())
            assert poll() == {}
            # Both the start and recovery can be reported on a single heartbeat.
            lanes['kalshi_rest'].update(interrupted_through=clock(), last_committed_confirmation_at=clock())
            assert poll() == poll() == {}
            gaps = db.execute("SELECT * FROM availability_gap").fetchall()
            assert len(gaps) == 4 and all(g['ended_at'] >= g['started_at'] and not g['missed'] for g in gaps)
            # A new worker retains the cutoff, but loses the later confirmation.
            lanes['polymarket_us_stream'].pop('last_committed_confirmation_at')
            assert set(poll()) == {(P, 'stream_interrupted')}
            lanes['polymarket_us_stream'].update(last_committed_confirmation_at=clock())
            assert poll() == {}
            first, second = db.execute("""SELECT * FROM availability_gap WHERE reason='stream_interrupted'
                ORDER BY started_at""").fetchall()
            assert first['ended_at'] <= second['started_at'] <= second['ended_at']
            assert db.execute("SELECT count(*) n FROM availability_head WHERE episode IS NOT NULL").fetchone()['n'] == 2
            assert set(poll(stopped=True)) == {(K, 'source_paused'), (P, 'source_paused')}
            assert not db.execute("SELECT 1 FROM availability_head WHERE episode IS NOT NULL").fetchone()
            assert poll() == {}

    async def test_stream_gap_with_only_sportsbook_change_and_new_exchange_receipt(self):
        from psycopg.types.json import Jsonb

        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, paired_page())
            _, seed = native_book(db, START)
            start_run(db)
            sample = image(seed, P, 1)
            sample['receipts'][0]['source'] = 'polymarket_us_market_stream'
            assert native_trading.publish(db, {'one': sample}, at=when(1))['published'] == 1
            assert len(ledger(db)) == 1
            gap = dict(feed_activity={P:dict(last_stream_gap_at=when(2).isoformat())})
            status = dict(background_work=dict(progress=dict(dashboard_depth=gap)))
            db.execute("""INSERT INTO data_runtime
                (runtime_id,owner_pid,started_at,heartbeat_at,state,config,source_status,dispatch,
                 status,fingerprint,paused_sources,global_stopped)
                VALUES ('stream',1,%s,%s,'running','{}','{}',true,%s,'fixture','[]',false)""",
                (START, when(3), Jsonb(status)))
            queue_reference(db, when(100), ('+110','-110'))
            assert len(ledger(db)) == 1
            assert db.execute('SELECT ended_reason FROM availability_head').fetchone()['ended_reason'] == 'stream_interrupted'
            native_trading.publish(db, {'two':image(seed,P,101)}, at=when(101))
            before, after = ledger(db)
            assert before['episode'] != after['episode']

    async def test_storage_limit_does_not_remove_dashboard_or_create_false_confirmations(self):
        from unittest.mock import patch

        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, paired_page())
            _, seed = native_book(db, START)
            start_run(db)
            with patch('app.collection.current_storage_policy.require_sql_runway', side_effect=ValueError('research_sql_runway')):
                native_trading.publish(db, {v:image(seed,v,1,quantity=80) for v in (K,P)}, at=when(1))
            rows = db.execute("SELECT * FROM availability_gap WHERE reason='storage_pressure'").fetchall()
            assert len(rows) == 2 and sum(r['missed'] for r in rows) == 2
            assert db.execute('SELECT count(*) n FROM availability_observation').fetchone()['n'] == 0
            assert_values(db, when(2))

    async def test_failed_capture_reconciles_surviving_heads_without_timely_credit(self):
        from unittest.mock import patch

        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, paired_page())
            _, seed = native_book(db, START)
            start_run(db)
            with patch.object(availability, 'terms', side_effect=ValueError('synthetic')):
                native_trading.publish(db, {v:image(seed,v,1,quantity=80) for v in (K,P)}, at=when(1))
            assert db.execute('SELECT missed FROM availability_gap').fetchone()['missed'] == 0
            availability.reconcile(db, at=when(2))
            recovered = db.execute('SELECT disposition FROM availability_observation').fetchall()
            assert len(recovered) == 2 and all(r['disposition'] == 'interrupted' for r in recovered)
            assert db.execute('SELECT ended_at FROM availability_gap').fetchone()['ended_at']


class MarketsDelivery(PregameFixture):
    """A disconnected consumer must see each accepted change after reconnect."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        with self.connect() as db:
            db.execute("TRUNCATE availability_run,native_trading_offer,native_trading_snapshot CASCADE")

    def _start(self, db):
        availability.control(db, 'start_markets', None)
        return availability.active_run(db)

    async def test_baseline_ordered_reentry_and_ack_rollback(self):
        from app.storage import market_delivery
        from tests.main_first_fixture import now, publish

        with self.connect() as db:
            publish(db, minutes=55, alternate=False, price='.42')
            run = self._start(db)
            head = db.execute("SELECT book,record FROM native_trading_offer").fetchone()
            at = now()
            books = {}
            for i, price in enumerate(('.42', '.66', '.42')):
                observed = (at + timedelta(seconds=i)).isoformat()
                books[i] = dict(head['book'], _record=head['record'], sequence=100+i, source_at=observed,
                                received_at=observed, levels=[dict(price=price, quantity='50')],
                                receipts=[dict(status=200, received_at=observed,
                                               date=format_datetime(stamp(observed), usegmt=True))])
            at += timedelta(seconds=3)
            with db.transaction(force_rollback=True):
                native_trading.publish(db, books, at=at)
            assert len(db.execute("SELECT id FROM market_delivery").fetchall()) == 1
            result = native_trading.publish(db, books, at=at)
            assert result['published'] == 3, result
            native_trading.prune_snapshots(db, at + timedelta(hours=1))
        with self.connect() as db:
            with db.transaction(force_rollback=True):
                assert market_delivery.drain(db, run, at)
            assert market_delivery.pending(db, run['id'])
            assert not db.execute("SELECT 1 FROM market_opportunity_revision").fetchone()
            assert market_delivery.drain(db, run, at)
            assert market_delivery.drain(db, run, at)
            rows = db.execute("SELECT * FROM market_opportunity_revision ORDER BY id").fetchall()
            assert len(rows) == len({r['opportunity_id'] for r in rows}) == 2
            assert rows[0]['close_reason'] == 'nonpositive'
            assert rows[1]['closed_at'] is None
            assert not market_delivery.pending(db, run['id'])

    async def test_no_ticks_open_and_close_with_expired_execution_quote(self):
        from app.storage import market_delivery
        from tests.main_first_fixture import publish

        with self.connect() as db:
            kickoff = publish(db, minutes=61, alternate=False, expire=25, price='.42')
            run = self._start(db)
            assert market_delivery.drain(db, run, kickoff)
            [row] = db.execute("SELECT * FROM market_opportunity_revision").fetchall()
            assert row['observed_at'] == kickoff - timedelta(minutes=60)
            assert row['closed_at'] == kickoff - timedelta(minutes=5)
            assert row['close_reason'] == 'purchase_closed'

    async def test_pressure_cannot_roll_back_markets_or_certify_delivery(self):
        from unittest.mock import patch
        from app.storage import market_delivery
        from tests.main_first_fixture import publish, now

        from app.research.workspace import SelectionError

        with self.connect() as db:
            with patch.object(market_delivery, 'DELIVERY_LIMIT', 1), self.assertRaises(SelectionError):
                self._start(db)
            assert not availability.active_run(db)
            run = self._start(db)
            with patch.object(market_delivery, 'DELIVERY_LIMIT', 1):
                publish(db, minutes=55, price='.41')
            assert db.execute("SELECT count(*) n FROM native_trading_offer").fetchone()['n'] == 2
            assert market_delivery.blocked(db, run['id'])
            assert not market_delivery.drain(db, run, now())
            assert db.execute("SELECT reason FROM availability_gap").fetchone()['reason'] == 'delivery_capacity'

    async def test_superseded_sportsbook_positive_and_fee_correction_without_a_book_tick(self):
        from app.comparison import fee_mode
        from app.storage import market_delivery
        from tests.main_first_fixture import now, publish
        from tests.test_availability_sportsbook import body

        with self.connect() as db:
            kickoff = publish(db, minutes=55, alternate=False, price='.51')
            run = self._start(db)
            for pair in [('-150', '+150'), ('-110', '-110'), ('-150', '+150')]:
                at = now()
                data = json.loads(body(at, kickoff=kickoff))
                for odd in data['data'][0]['odds'].values():
                    for book in odd['byBookmaker'].values():
                        book.update(odds=pair[odd['sideID'] == 'under'], overUnder='7.5',
                                    lastUpdatedAt=at.isoformat(), altLines=[])
                receipt = parse_page(json.dumps(data).encode(), at.isoformat())
                rows = prepare_page(receipt)
                with db.transaction():
                    changes = []
                    upsert_rows(db, rows, dashboard_changes=changes)
                    queue_page(db, [item for item, _ in changes], received_at=at,
                               receipt_sha256=receipt.receipt_sha256)
            # Only one mutable display generation survived. No worker, browser,
            # exchange refresh or dashboard projection ran during these pages.
            assert db.execute("SELECT count(*) n FROM native_trading_reference_pending").fetchone()['n'] == 1
            fee_mode.set_enabled(db, False)
            fee_mode.set_enabled(db, True)
            assert market_delivery.drain(db, run, now())
            records = db.execute("SELECT cause,original,close_reason FROM market_opportunity_revision ORDER BY id").fetchall()
            assert [r['close_reason'] for r in records] == ['nonpositive', 'fees_disabled', None]
            assert [r['cause'].split(':')[0] for r in records] == ['sportsbook', 'sportsbook', 'fee']
            assert all(F(r['original']['reference']['probability']) == F(3, 5) for r in records)
            with db.transaction():
                drain_references(db, at=now())
            assert market_delivery.drain(db, run, now())
            assert db.execute("SELECT count(*) n FROM market_opportunity_revision").fetchone()['n'] == 3

    async def test_lost_tail_and_damaged_evidence_fail_closed(self):
        from app.storage import market_delivery
        from tests.main_first_fixture import publish, now

        with self.connect() as db:
            publish(db, alternate=False)
            run = self._start(db)
            for fault, reason in [('DELETE FROM market_delivery', 'delivery_missing_predecessor'),
                                  ("UPDATE market_delivery SET witness='x'::bytea", 'delivery_damaged')]:
                with db.transaction(force_rollback=True):
                    db.execute(fault)
                    assert not market_delivery.drain(db, run, now())
                    assert db.execute("SELECT reason FROM market_delivery_gap").fetchone()['reason'] == reason
                    assert not market_delivery.drain(db, run, now())
                    assert not db.execute("SELECT 1 FROM market_opportunity_revision").fetchone()
            assert market_delivery.drain(db, run, now())

    async def test_pause_closes_existing_interval_even_without_exchange_updates(self):
        from app.storage import market_delivery
        from tests.main_first_fixture import publish, now

        with self.connect() as db:
            publish(db, alternate=False)
            run = self._start(db)
            market_delivery.controls(db, now(), dict(paused_sources=['kalshi'], state='running', global_stopped=False))
            assert market_delivery.drain(db, run, now())
            [row] = db.execute("SELECT close_reason FROM market_opportunity_revision").fetchall()
            assert row['close_reason'] == 'source_paused'
            assert not market_delivery.pending(db, run['id'])

    async def test_backlogged_publication_keeps_matched_inputs(self):
        """Single-venue bursts, one authored offer per game. No timing gate."""
        from math import ceil
        from app.collection.sportsgameodds_current_rows import current_rows
        from app.storage import market_delivery
        from app.storage.current_rows import CurrentRowStore
        from tests.main_first_fixture import detection, now
        from tests.test_availability_sportsbook import body

        samples = []
        with self.connect() as db:
            base = now()
            books = []
            for i in range(27):
                kickoff = base + timedelta(minutes=20+i)
                prices = {v: ('-110','-110') for v in ('fanduel', 'draftkings', 'prophetx')}
                data = json.loads(body(base, kickoff=kickoff, event_id=f'game-{i}', prices=prices))
                for odd in data['data'][0]['odds'].values():
                    for book in odd['byBookmaker'].values():
                        book.update(lastUpdatedAt=base.isoformat(), overUnder='7.5', altLines=[])
                page = parse_page(json.dumps(data).encode(), base.isoformat())
                upsert_rows(db, prepare_page(page))
                CurrentRowStore(db).upsert_records(current_rows(page, page.receipt_sha256)[0], now=base.isoformat())
                frozen = detection(base)
                book, record = frozen['book'], frozen['record']
                event, market = f'KXNBATOTAL-TEST-{i}', f'KXNBATOTAL-TEST-{i}-HOME'
                record['event'].update(id=event, occurrence_id=event, scheduled_start=kickoff.isoformat())
                record['quote']['source'].update(native_event_id=event, native_market_id=market)
                book['contract']['starts_at'] = kickoff.isoformat()
                books.append(dict(book, _record=record, event_id=event, market_id=market, route=market))
            for count in (4, 27):
                comparison = []
                for enabled in (False, True):
                    db.execute("TRUNCATE availability_run,native_trading_offer,native_trading_snapshot CASCADE")
                    run = self._start(db) if enabled else None
                    times = []
                    for tick in range(12):
                        at = base + timedelta(seconds=tick)
                        batch = [dict(b, sequence=100+tick, source_at=at.isoformat(), received_at=at.isoformat(),
                                      valid_until=(at+timedelta(seconds=30)).isoformat(),
                                      levels=[dict(price='.66' if tick % 2 else '.42', quantity='50')],
                                      receipts=[dict(status=200, received_at=at.isoformat(),
                                                     date=format_datetime(at, usegmt=True))])
                                 for b in books[:count]]
                        started = perf_counter()
                        for start in range(0, count, 24):
                            submitted = dict(enumerate(batch[start:start+24]))
                            result = native_trading.publish(db, submitted, at=at)
                            assert result['published'] == len(submitted)
                        times.append((perf_counter()-started)*1000)
                    comparison.append(db.execute("""SELECT id,snapshot_id FROM native_trading_offer
                        ORDER BY id""").fetchall())
                    queued = db.execute("SELECT sum(octet_length(witness)) n FROM market_delivery").fetchone()['n']
                    began = perf_counter()
                    if run:
                        for _ in range(8):
                            if market_delivery.drain(db, run, at):
                                break
                        assert not market_delivery.pending(db, run['id'])
                        assert not market_delivery.blocked(db, run['id'])
                        assert db.execute("SELECT count(*) n FROM market_opportunity_revision").fetchone()['n'] == 6*count
                    samples.append(dict(games=count, active=enabled, queued_bytes=queued or 0, bursts=len(times),
                                        drain_ms=round((perf_counter()-began)*1000, 2),
                                        burst_ms=[round(sorted(times)[ceil(p*len(times))-1], 2)
                                                  for p in (.5, .95, .99)]))
                assert comparison[0] == comparison[1]
        if root := os.environ.get('PREDICT_CI_REPORT_ROOT'):
            (Path(root) / 'markets-delivery.json').write_text(json.dumps(samples, indent=2))
