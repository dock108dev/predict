"""Focused reads retain exact pins and exclude heads that fail ranking bounds."""

from copy import deepcopy
from datetime import timedelta
from unittest import skipUnless
from unittest.mock import patch

from app.storage import native_trading, native_trading_dashboard
from app.storage.store import stamp
from tests.latest_board_fixture import SOCKET
from tests.pregame_fixture import AT, PregameFixture, page
from tests.test_native_trading_sql import native_book


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class DashboardFocusSQL(PregameFixture):
    async def test_only_alternate_spreads_and_totals_have_an_outer_price_limit(self):
        from app.storage.native_trading_dashboard import _dashboard_offer_scope

        with self.connect() as db:
            params = {}
            scope = _dashboard_offer_scope("jsonb_build_object('native_price_probability',o.ask)", "NULL::jsonb", params)
            rows = db.execute(f"""SELECT o.family,o.line_role,o.ask FROM
                (VALUES ('spread'),('total'),('moneyline')) f(family)
                CROSS JOIN (VALUES ('main'),('alternate'),('unknown')) r(line_role)
                CROSS JOIN (VALUES ('1/6'),('5/6'),('0.16666666666666666'),('0.83333333333333334'),
                                   ('0.5'),(NULL)) p(ask)
                CROSS JOIN LATERAL (SELECT f.family,r.line_role,p.ask) o
                WHERE {scope}""", params)
            kept = {(r['family'], r['line_role'], r['ask']) for r in rows}
            self.assertEqual(len(kept), 54 - 4)
            for family in ('spread','total'):
                for ask in ('0.16666666666666666','0.83333333333333334'):
                    self.assertNotIn((family, 'alternate', ask), kept)
                    self.assertIn(('moneyline', 'alternate', ask), kept)
                    self.assertIn((family, 'main', ask), kept)

    async def test_capacity_counts_qualifying_heads_and_keeps_out_of_range_pin(self):
        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            _, original = native_book(db, at)
            books = {}
            for name, price, quantity in (
                ("qualifying", ".25", "10000"),
                ("narrow", ".25", "9999"),
                ("odds", ".165", "20000"),
                ("other_narrow", ".25", "9999"),
                ("expired", ".25", "10000"),
                ("expired_pin", ".25", "10000"),
            ):
                book = deepcopy(original)
                book["market_id"] = name
                book["_record"]["quote"]["source"]["native_market_id"] = name
                book["levels"] = [dict(price=price, quantity=quantity)]
                if name not in ("expired", "expired_pin"):
                    book["valid_until"] = (at + timedelta(minutes=2)).isoformat()
                books[name] = book
            self.assertEqual(native_trading.publish(db, books, at=at)["published"], 6)
            offers = {row["native_market_id"]: row["id"] for row in db.execute(
                "SELECT native_market_id,id FROM public.native_trading_offer"
            )}
            pins = [offers["narrow"], offers["expired_pin"]]
            params = dict(at=at + timedelta(minutes=1), until=at + native_trading.HORIZON,
                          view="ranked", min_depth_usd="25", live_projection=True, pins=pins)
            earlier = native_trading.dashboard(db, **dict(params, at=at), focused=True)
            self.assertEqual({row["id"] for row in earlier["positive_offers"]},
                             {offers[name] for name in ("qualifying", "expired", "expired_pin")})
            full = native_trading.dashboard(db, **params)
            self.assertNotIn("execution_recheck", full["valuation_coverage"])
            with patch.object(native_trading_dashboard, "DASHBOARD_LIVE_MAX_HEADS", 3):
                focused = native_trading.dashboard(db, **params, focused=True)
            self.assertEqual({row["id"] for row in focused["positive_offers"]},
                             {offers[name] for name in ("qualifying", "expired", "expired_pin")})
            self.assertEqual(len(focused["ranked_offers"]), 1)
            self.assertEqual(focused["ranked_offers"][0]["calculation"]["status"], "positive")
            self.assertEqual(focused["positive_offers"], full["positive_offers"])
            tracked = {row["id"]: row for row in focused["tracked_offers"]}
            self.assertEqual(tracked, {row["id"]: row for row in full["tracked_offers"]})
            self.assertEqual(tracked[offers["narrow"]]["eligibility_reason"], "below_minimum_size")
            saved = tracked[offers["expired_pin"]]
            self.assertNotIn("eligibility_reason", saved)
            self.assertEqual(saved["display"]["posted_odds"], "+300")
            self.assertEqual(saved["calculation"]["status"], "positive")

    async def test_focused_novig_deadlines_keep_fresh_alternate_and_saved_pins(self):
        from tests.novig_paper_fixture import production_receipt, running_sources

        at = stamp(AT)
        deadline = at + timedelta(seconds=4)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            running_sources(db, at)
            _, original = native_book(db, at)
            books = {}
            for market, role in (("book-first", "main"), ("reference-first", "main"), ("alternate", "alternate")):
                book = deepcopy(original)
                book['market_id'] = market
                book['_record']['quote']['source']['native_market_id'] = market
                book['_record']['comparison_source_metadata']['alternate'] = role == 'alternate'
                if market == 'book-first':
                    book['valid_until'] = deadline.isoformat()
                books[market] = production_receipt(book)
            self.assertEqual(native_trading.publish(db, books, at=at)['published'], 3)
            db.execute("UPDATE native_trading_offer SET reference_valid_until=%s WHERE native_market_id='reference-first'",
                       (deadline,))
            offers = {row['native_market_id']: row['id'] for row in db.execute('SELECT native_market_id,id FROM native_trading_offer')}
            scope = dict(until=at + native_trading.HORIZON, view='ranked', live_projection=True, pins=list(offers.values()))
            before = native_trading.dashboard(db, at=at, focused=True, **scope)
            self.assertEqual({row['id'] for row in before['positive_offers']}, set(offers.values()))
            after = native_trading.dashboard(db, at=deadline, focused=True, **scope)
            eligible = {offers['alternate'], offers['book-first']}
            self.assertEqual({row['id'] for row in after['positive_offers']}, eligible)
            self.assertEqual([row['id'] for row in after['ranked_offers']], [min(eligible)])
            tracked = {row['id']: row for row in after['tracked_offers']}
            observed = tracked[offers['book-first']]
            self.assertEqual(observed['quote_authority']['reason'], 'native_book_confirmation_expired')
            self.assertFalse(observed['quote_authority']['eligible'])
            self.assertEqual(observed['book_status'], 'fresh')
            self.assertNotIn('eligibility_reason', observed)
            self.assertEqual(tracked[offers['reference-first']]['eligibility_reason'], 'reference_stale')
            self.assertEqual(tracked[offers['reference-first']]['book_status'], 'fresh')
            self.assertEqual(tracked[offers['alternate']]['quote_authority']['reason'], 'alternate_line')
            self.assertEqual(observed['calculation']['status'], 'positive')
            page_after = native_trading.dashboard(db, at=deadline, **scope)
            self.assertEqual(page_after['valuation_coverage']['modeled'], 2)
            self.assertEqual(page_after['valuation_coverage']['priced'], 3)
            self.assertEqual(page_after['valuation_coverage']['execution_recheck'], 1)
            self.assertEqual(page_after['valuation_coverage']['current_reference'], 2)
            self.assertEqual(page_after['positive_offers'], after['positive_offers'])

    async def test_publication_tracks_committed_books_during_unrelated_study(self):
        from contextlib import contextmanager
        from app.dashboard.market_history import build_market_history
        from app.dashboard.research_api import _dashboard_packet
        from tests.novig_paper_fixture import production_receipt, running_sources

        now = stamp(AT)

        @contextmanager
        def connect():
            with self.connect() as db:
                execute = db.execute

                def read(sql, *args, **kwargs):
                    self.assertNotIn('ev_experiment_', str(sql).lower())
                    if sql == 'SELECT transaction_timestamp() at':
                        return execute('SELECT %s::timestamptz at', (now,))
                    return execute(sql, *args, **kwargs)

                with patch.object(db, 'execute', read):
                    yield db

        def rows(narrow):
            packet = _dashboard_packet(
                connect, dict(sport=None, family=None, venue='novig' if narrow else None),
                dict(view='upcoming', worktable=True, min_depth_usd='25',
                     include_schedule=not narrow, recent_novig=narrow, previous_novig=None, view_ids=()),
                timings={}, publication=True, novig_board=narrow)
            self.assertIsNotNone(packet)
            return packet['rows']

        with self.connect() as db:
            self.ingest(db, page())
            _, book = native_book(db, now)
            identity = native_trading.contract_id(book['_record'])
            for sequence, price, quantity, depth in (
                    (11, '0.25', '12000', '30'), (12, '0.36', '10000', '36'), (13, '0.36', '30000', '108')):
                running_sources(db, now)
                receipt = production_receipt(dict(
                    book, source_at=None, sequence=sequence, received_at=now.isoformat(),
                    valid_until=(now + timedelta(seconds=5)).isoformat(),
                    levels=[dict(price=price, quantity=quantity)]))
                receipt['receipts'][0]['receipt_id'] = f'novig:{sequence}'
                self.assertEqual(native_trading.publish(db, {identity: receipt}, at=now)['published'], 1)
                if sequence == 12:
                    db.execute("""INSERT INTO ev_experiment_record(id,kind,refs,payload,payload_bytes)
                        VALUES ('pol','policy','{}','{}',2),('sch','schedule','{}','{}',2)""")
                    db.execute("""INSERT INTO ev_experiment_game
                        (id,policy_id,provider,source_event_id,event,discovered_at,first_observed_at,schedule_id)
                        VALUES ('A','pol','sportsgameodds','unrelated','{}',%s,%s,'sch')""", (now, now))
                    db.execute("""INSERT INTO ev_experiment_task(game_id,checkpoint,schedule_id,target_at,deadline_at)
                        VALUES ('A','late','sch',%s,%s)""", (now, now + timedelta(seconds=60)))
                elif sequence == 13:
                    db.execute("UPDATE ev_experiment_task SET state='claimed' WHERE game_id='A'")
                self.assertEqual(build_market_history(connect)['provider_requests'], 0)
                for narrow in (False, True):
                    with self.subTest(sequence=sequence, narrow=narrow):
                        row, = rows(narrow)
                        self.assertEqual((row['id'], row['book_sequence']), (identity, sequence))
                        self.assertEqual(row['posted']['native_price_probability'], price)
                        self.assertEqual(row['liquidity']['available_purchase_usd'], depth)
                now += timedelta(seconds=1)

    async def test_best_ask_dollars_gate_exact_revisions_before_grouping(self):
        from fractions import Fraction
        from app.dashboard.dashboard_snapshot import DashboardSnapshot, DEFAULT_VIEW
        from tests.test_native_trading_sql import exchange_book

        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            books = {}
            expected = {}
            for i, qty in enumerate(('3.96', '3.99', '4', '4.04', '18', '200')):
                # $0.99, $0.9975, $1, $1.01, $4.50 and $50 at the exact ask.
                venue = 'kalshi' if i % 2 == 0 else 'polymarket_us'
                book = exchange_book(db, at, venue, size=qty)
                market = f'ask-{i}'
                book['market_id'] = market
                book['_record']['quote']['source']['native_market_id'] = market
                book['levels'].append(dict(price='.26', quantity='500'))
                book['contract']['settlement'].update(
                    shortened_game='void', forfeit='void' if i < 4 else 'official', void='refund', void_payout='1',
                    overtime='included')
                books[market] = book
                expected[market] = Fraction(qty) / 4
            self.assertEqual(native_trading.publish(db, books, at=at)['published'], len(books))
            heads = list(db.execute('SELECT id,native_market_id,snapshot_id FROM native_trading_offer'))
            self.assertEqual(len(heads), len(books))
            pins = [head['id'] for head in heads]
            for minimum in ('1', '1.01', '25'):
                options = {} if minimum == '1' else dict(min_depth_usd=minimum)
                scope = dict(at=at, until=at + native_trading.HORIZON, **options)
                members = {r['id']: r['snapshot_id'] for r in heads
                           if expected[r['native_market_id']] >= Fraction(minimum)}
                wide = native_trading.dashboard(db, view='upcoming', worktable=True, **scope)
                board = DashboardSnapshot(dict(wide, read_at=at.isoformat()))
                for view in ('upcoming', 'ranked'):
                    direct = native_trading.dashboard(db, view=view, live_projection=True, pins=pins, **scope)
                    checked = native_trading.dashboard(db, view=view, live_projection=True, focused=True,
                                                       pins=pins, **scope)
                    pages = [board.select(None, None, None, **dict(DEFAULT_VIEW, view=view, limit=1, offset=i))
                             for i in range(direct['total'])]
                    self.assertGreater(len(pages), 0)
                    if minimum == '1':
                        self.assertEqual(len(pages), 2)
                    for packet in (direct, checked, *pages):
                        self.assertEqual(Fraction(packet['filters']['min_depth_usd']), Fraction(minimum))
                        self.assertEqual({r['id']: r['revision'] for r in packet['positive_offers']}, members)
                    for packet in (direct, pages[0]):
                        self.assertEqual(packet['valuation_coverage']['at_price_minimum'], len(members))
                        self.assertEqual(packet['valuation_coverage']['modeled'], len(members))
                    for packet in (checked, direct):
                        self.assertEqual(len(packet['tracked_offers']), len(heads))
                        for row in packet['tracked_offers']:
                            self.assertEqual(row.get('eligibility_reason'),
                                             None if row['id'] in members else 'below_minimum_size')
                    for groups in (direct['rows'], [p['rows'][0] for p in pages]):
                        quotes = [r for group in groups for r in (group, *group['other_quotes'])]
                        self.assertEqual(len(quotes), len(heads) if view == 'upcoming' else len(members))
                        self.assertEqual({q['id']: q['revision'] for q in quotes if not q.get('upcoming_unranked')},
                                         members)
                        for row in quotes:
                            cost = expected[row['native_source']['native_market_id']]
                            self.assertEqual(Fraction(row['liquidity']['best_level_purchase_usd']), cost)
                            self.assertEqual(row['calculation']['target_profit_usd'], '25')
                            self.assertEqual(row['liquidity']['full_size_supported'], cost == 50)
