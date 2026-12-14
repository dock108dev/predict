"""Frozen pull scope replacement, exact headline selection and passive exports."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import MagicMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from psycopg.types.json import Jsonb

from app.dashboard.local_security import PublicRequestError
from app.dashboard.research_api import CatalogReads, mount
from app.dashboard.request_guard import dashboard_guard
from app.storage import acquisition_snapshot as acquisition, market_board
from app.storage.store import stamp
from tests.latest_board_fixture import LatestBoardFixture, SOCKET
from tests.test_ev_movement import offer
from app.comparison.reference_scope import REQUEST_BOOKS
from app.collection.sportsgameodds_transport import ODD_IDS


AT = '2026-11-22T22:00:02Z'
SCOPE = dict(eventIDs='source-game',bookmakerID=','.join(REQUEST_BOOKS),
    oddID=','.join(ODD_IDS),includeAltLines=True)


def captured_offer(*, ev='1/10', line='-3', venue='kalshi', main='main', family='spread', side='home'):
    value = offer(line=line,book=venue,side=side)
    value['main'] = dict(status=main,source='source_reported')
    value['calculation_payload']['raw']['net_ev'] = ev
    value['record']['market_identity']['family'] = family
    if family == 'moneyline':
        value['record']['selection'].update(predicate='win',signed_line=None)
        value['record']['market_identity']['line'] = None
    elif family == 'total':
        value['record']['selection']['predicate'] = side
    return value


@skipUnless(SOCKET, 'Disposable PostgreSQL required')
class MarketBoardSQL(LatestBoardFixture):
    async def asyncSetUp(self):
        with self.connect() as db:
            db.execute('TRUNCATE public.market_pull CASCADE')

    def start(self, db, *, scope=None, game='Away at Home', league='NBA', starts_at='2026-11-23T01:00:00Z'):
        return acquisition.start(db,scope or SCOPE,at=stamp(AT),event=dict(title=game,
            league=league,starts_at=starts_at))

    def assert_exact_headline(self, expected, actual):
        # List rows carry a compact projection; exact detail restores the full
        # immutable calculation and every supporting reference candidate.
        for key in ('id','revision','pull_id','exact_bet_id','outcome','side','line',
                    'venue','price','price_units','main_role','calculation','times','fee_mode'):
            self.assertEqual(expected[key],actual[key],key)
        for key in ('book','probability','selection_policy'):
            self.assertEqual((expected.get('reference') or {}).get(key),
                             (actual.get('reference') or {}).get(key),key)

    def publish(self, db, pull_id, *offers, state='complete', transform=None, canonical_game_id=None,
                game='Away at Home', league='NBA', legacy_projection=False, event_id='source-game',
                starts_at='2026-11-23T01:00:00Z'):
        from app.comparison.acquisition import validate

        provenance = dict(pull_id=pull_id,attempt_id='accepted:'+pull_id,
            receipt_sha256='fixture-receipt:'+pull_id,received_at=AT)
        db.execute('''INSERT INTO public.market_pull_receipt
            (pull_id,attempt_id,receipt_sha256,received_at,membership) VALUES(%s,%s,%s,%s,%s)''',
            (pull_id,provenance['attempt_id'],provenance['receipt_sha256'],AT,
             Jsonb(dict(event_ids=[event_id],next_cursor_present=False))))
        for item in offers:
            item['record']['comparison_source_metadata']['acquisition'] = dict(provenance)
            item['calculation_payload']['reference']['required_input_prices'] = [
                dict(acquisition=dict(provenance),received_at=AT) for _ in range(4)]
            item['calculation_payload']['acquisition'] = validate([dict(provenance) for _ in range(5)])
            if transform:
                transform(item)
        snapshot = dict(event=dict(title=game,competition=league,
            scheduled_start=starts_at),offers=list(offers),references=[],raw_quotes=[],
            times=dict(received_at=AT,captured_at=AT),fee_mode=dict(enabled=False))
        if canonical_game_id:
            snapshot['canonical_game_id'] = canonical_game_id
        acquisition.store_evidence(db,pull_id,snapshot)
        projection = acquisition.compact_snapshot(snapshot,pull_id)
        if legacy_projection:
            for value in projection['offers']:
                value.pop('dashboard_outcome_key')
                value['display_offer'].pop('reference_price_american', None)
        for family in acquisition.FAMILIES:
            selected = dict(projection,offers=[value for value in projection['offers']
                if value['record']['market_identity']['family']==family])
            db.execute('''UPDATE public.market_pull_scope SET state=%s,snapshot=%s
                WHERE pull_id=%s AND family=%s''', (state,Jsonb(selected),pull_id,family))
        db.execute('UPDATE public.market_pull SET state=%s WHERE pull_id=%s',(state,pull_id))
        return snapshot

    async def test_verified_body_archive_preserves_saved_detail_audit_and_export(self):
        from app.dashboard.data_browser import selected_pull
        from app.research.records import retention_usage
        from app.storage import market_evidence_archive as archive

        entropy = Random(148)
        with TemporaryDirectory() as destination, patch.object(archive, 'ARCHIVE', Path(destination)):
            with self.connect() as db:
                pull = self.start(db)
                saved = self.publish(db, pull, captured_offer())
                selected, = market_board.markets(db, {'family':'spread'})['rows']
                detail = dict(market_id=selected['id'], pull_id=pull,
                              offer_id=selected['headline']['id'], revision=selected['headline']['revision'])
                reader = CatalogReads(self.connect)
                expected = reader.market(detail, frozen=True)
                audit_query = dict(pull=pull, offset=0, receipt_offset=0)
                audit = selected_pull(db, audit_query)
                for index in range(8):
                    sibling = self.start(db, scope=dict(SCOPE,eventIDs=f'padding-old-{index}'))
                    acquisition.store_evidence(db, sibling, dict(saved, padding=entropy.randbytes(256*1024).hex()))
                    acquisition.finish(db, sibling, 'complete')
                before = retention_usage(db)['total']
                allocated = lambda: db.execute(
                    "SELECT pg_total_relation_size('public.market_pull_evidence') bytes").fetchone()['bytes']
                physical = allocated()
                batch = archive.stage(db)
                self.assertEqual(batch['rows'], 9)
                self.assertEqual(archive.stage(db), batch)
                digest = batch['sha256']
                pack = Path(destination) / f'{digest}.zip'
                raw = pack.read_bytes()
                pack.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
                with self.assertRaisesRegex(ValueError, 'market_evidence_archive_batch_integrity'):
                    archive.verify(db, digest)
                self.assertEqual(reader.market(detail, frozen=True), expected)
                pack.write_bytes(raw)
                self.assertEqual(archive.verify(db, digest), batch)
                mark = """UPDATE market_evidence_archive SET verified_at=clock_timestamp()
                          WHERE batch_sha256=%s"""
                delete = """DELETE FROM market_pull_evidence e USING market_evidence_archive a
                            WHERE e.pull_id=a.pull_id AND a.batch_sha256=%s"""
                with self.assertRaisesRegex(Exception, 'verified archive receipt'):
                    db.execute(delete, (digest,))
                with self.assertRaisesRegex(RuntimeError, 'interrupted reclaim'):
                    with db.transaction():
                        db.execute(mark, (digest,))
                        db.execute(delete, (digest,))
                        raise RuntimeError('interrupted reclaim')
                self.assertEqual(acquisition.read_snapshot(db, pull), saved)
                self.assertEqual(archive.stage(db), batch)
            with self.connect() as restarted:
                restarted.execute(mark, (digest,))
                self.assertEqual(restarted.execute(delete, (digest,)).rowcount, 9)
                self.assertEqual(restarted.execute(delete, (digest,)).rowcount, 0)
                self.assertEqual(reader.market(detail, frozen=True), expected)
                self.assertEqual(selected_pull(restarted, audit_query), audit)
                self.assertGreater(before-retention_usage(restarted)['total'], 1024*1024)
                restarted.execute('VACUUM (TRUNCATE FALSE) market_pull_evidence')
                for index in range(8):
                    sibling = self.start(restarted, scope=dict(SCOPE,eventIDs=f'padding-new-{index}'))
                    acquisition.store_evidence(restarted, sibling, dict(saved, padding=entropy.randbytes(256*1024).hex()))
                    acquisition.finish(restarted, sibling, 'complete')
                renewed = restarted.execute(
                    "SELECT pg_total_relation_size('public.market_pull_evidence') bytes").fetchone()['bytes']
                self.assertLess(renewed, physical + physical // 4)

    async def test_exact_main_winner_and_independent_markets_rank_before_paging(self):
        def reference_prices(item):
            reference = item['calculation_payload']['reference']
            reference.update(book='fanduel', selected_outcome='home', fair_odds='-106', prices=[
                dict(venue='fanduel', side='away', price_american='+105'),
                dict(venue='fanduel', side='home', price_american='-115'),
            ])

        with self.connect() as db:
            pull = self.start(db)
            self.publish(db,pull,captured_offer(ev='1/10',line='-3'),
                captured_offer(ev='1/5',line='-3.5',venue='novig'),
                captured_offer(ev='1/2',line='-4',main='alternate'),
                captured_offer(ev='9/10',line='-5',main='unknown'),
                captured_offer(ev='3/10',family='moneyline'),transform=reference_prices)
            page = market_board.markets(db,{},limit=1)
            self.assertEqual(page['total'],3)
            moneyline, = page['rows']
            self.assertEqual(moneyline['family'],'moneyline')
            self.assertEqual(moneyline['headline']['calculation']['net_ev_percent'],'30')
            with patch.object(acquisition, 'snapshot_offers', side_effect=AssertionError('compact price available')):
                second, = market_board.markets(db,{},offset=1,limit=1)['rows']
            self.assertEqual(second['family'],'spread')
            self.assertEqual(second['headline']['venue'],'novig')
            self.assertEqual(second['headline']['line'],'-3.5')
            self.assertEqual(second['headline']['reference_price_american'],'-115')
            self.assertEqual(second['headline']['reference']['fair_odds'],'-106')
            exact = market_board.detail(db,market_id=second['id'],pull_id=pull,
                offer_id=second['headline']['id'],revision=second['headline']['revision'])
            self.assert_exact_headline(second['headline'],exact['selected_offer'])
            self.assertEqual(len(exact['offers']),4)
            widened = market_board.markets(db,dict(include_alternates='1'))['rows'][0]
            self.assertEqual(widened['headline']['main_role'],'alternate')
            self.assertEqual(widened['headline']['line'],'-4')
            self.assertEqual(market_board.markets(db,dict(calculation_status='positive'))['total'],2)
            self.assertEqual(market_board.markets(db,dict(calculation_status='unavailable'))['total'],1)

    async def test_legacy_market_rows_recover_and_cache_the_exact_selected_side_price(self):
        def reference_prices(item):
            family = item['record']['market_identity']['family']
            price = '+2200' if family == 'moneyline' else '-115'
            item['calculation_payload']['reference'].update(
                book='fanduel', selected_outcome='home', fair_odds='+100', prices=[
                    dict(venue='draftkings', side='home', price_american='+2100'),
                    dict(venue='fanduel', side='away', price_american='-10000'),
                    dict(venue='fanduel', side='home', price_american=price),
                ])

        with self.connect() as db:
            pull = self.start(db)
            self.publish(db, pull, captured_offer(ev='0', family='moneyline'),
                captured_offer(ev='-1/20'), transform=reference_prices, legacy_projection=True)

        reads = CatalogReads(self.connect)
        try:
            with patch.object(acquisition, 'snapshot_offers', wraps=acquisition.snapshot_offers) as archive:
                page = reads.markets({})
                repeated = reads.markets(dict(token=page['token']))
                self.assertEqual(repeated['rows'], page['rows'])
                self.assertEqual([call.args[1] for call in archive.call_args_list], [pull])
            headlines = {row['family']: row['headline'] for row in page['rows']}
            moneyline, spread = headlines['moneyline'], headlines['spread']
            self.assertIsNone(headlines['total'])
            self.assertEqual((moneyline['reference_price_american'], moneyline['calculation']['status']),
                             ('+2200', 'zero'))
            self.assertEqual((spread['reference_price_american'], spread['calculation']['status']),
                             ('-115', 'negative'))
            for headline in (moneyline, spread):
                self.assertEqual(headline['reference']['fair_odds'], '+100')
        finally:
            reads.close()

        bad_decoder = MagicMock()
        bad_decoder.decompress.side_effect = acquisition.zlib.error('invalid zlib stream')
        with self.connect() as db, patch.object(acquisition.zlib, 'decompressobj', return_value=bad_decoder):
            page = market_board.markets(db, {})
        headlines = {row['family']: row['headline'] for row in page['rows']}
        for family in ('moneyline', 'spread'):
            self.assertNotIn('reference_price_american', headlines[family])
            self.assertEqual(headlines[family]['reference']['fair_odds'], '+100')

    async def test_filtered_total_survives_empty_page(self):
        with self.connect() as db:
            pull = self.start(db)
            self.publish(db,pull,captured_offer(ev='-1/20'),
                captured_offer(ev='-1/10',family='moneyline'),captured_offer(ev='1/2',main='alternate'))
            filters = dict(date='2026-11-22',search='Away',sort='ev_asc',calculation_status='negative')
            page = market_board.markets(db,filters,limit=1)
            self.assertEqual(page['total'],2)
            self.assertEqual(page['rows'][0]['family'],'moneyline')
            next_page = market_board.markets(db,filters,offset=1,limit=1)
            self.assertEqual(next_page['total'],2)
            self.assertEqual(next_page['rows'][0]['headline']['calculation']['net_ev_ratio'],'-1/20')
            self.assertEqual(market_board.markets(db,filters,offset=2,limit=1),dict(total=2,rows=[]))
            self.assertEqual(market_board.markets(db,dict(filters,search='%')),dict(total=0,rows=[]))

    async def test_page_prefix_keeps_score_and_kickoff_ties_for_canonical_order(self):
        def second_event(item):
            item['record']['event']['id'] = 'second-game'
            item['record']['quote']['source']['native_event_id'] = 'second-game'

        with self.connect() as db:
            first = self.start(db)
            self.publish(db,first,captured_offer(),canonical_game_id='canonical:a')
            second = self.start(db,scope=dict(SCOPE,eventIDs='second-game'))
            self.publish(db,second,captured_offer(),canonical_game_id='canonical:z',
                transform=second_event,event_id='second-game')
            filters = dict(family='spread',calculation_status='positive')
            page = market_board.markets(db,filters,limit=1)
            self.assertEqual(page['total'],2)
            self.assertEqual(page['rows'][0]['pull_id'],first)
            self.assertEqual(market_board.markets(db,filters,offset=1,limit=1)['rows'][0]['pull_id'],second)

    async def test_new_full_attempt_suppresses_old_ev_but_narrow_attempt_does_not(self):
        with self.connect() as db:
            previous = self.start(db)
            self.publish(db,previous,captured_offer())
            narrow = self.start(db,scope=dict(SCOPE,bookmakerID='kalshi'))
            self.assertEqual(market_board.markets(db,{})['rows'][0]['pull_id'],previous)
            newest = self.start(db)
            rows = market_board.markets(db,{})['rows']
            self.assertEqual({value['pull_id'] for value in rows},{newest})
            spread = next(value for value in rows if value['family']=='spread')
            self.assertIsNone(spread['headline'])
            self.assertEqual(spread['state'],'in_progress')
            self.assertEqual(spread['previous_capture']['pull_id'],previous)
            acquisition.finish(db,newest,'failed',details=dict(reason='fixture_receipt_failed'))
            failed = next(value for value in market_board.markets(db,{})['rows'] if value['family']=='spread')
            self.assertEqual(failed['reason'],'fixture_receipt_failed')
            self.assertIsNone(failed['headline'])
            older = market_board.detail(db,market_id=spread['id'],pull_id=previous)
            self.assertEqual(older['offers'][0]['calculation']['status'],'positive')
            self.assertIn(narrow,{item['pull_id'] for item in older['history']})

    async def test_delayed_old_completion_cannot_overwrite_new_complete_missing_inputs(self):
        with self.connect() as db:
            older = self.start(db)
            newer = self.start(db)
            missing = captured_offer(ev=None)
            missing['reason'] = 'No matching reference pair in this pull'
            self.publish(db,newer,missing)
            self.publish(db,older,captured_offer(ev='1/2'))
            current = next(value for value in market_board.markets(db,{})['rows'] if value['family']=='spread')
            self.assertEqual(current['pull_id'],newer)
            self.assertIsNone(current['headline'])
            self.assertEqual(market_board.markets(db,dict(calculation_status='positive'))['total'],0)

    async def test_expired_sql_lease_reopens_exact_pull_revision_without_substitution(self):
        with self.connect() as db:
            pull = self.start(db)
            self.publish(db,pull,captured_offer(ev='0'))
        reads = CatalogReads(self.connect)
        try:
            listing = reads.markets(dict(calculation_status='zero'))
            current, = listing['rows']
            selected = current['headline']
            query = dict(token=listing['token'],market_id=current['id'],pull_id=pull,
                offer_id=selected['id'],revision=selected['revision'])
            before = reads.market(query)
            reads.close(listing['token'])
            with self.connect() as db:
                newer = self.start(db)
                self.publish(db,newer,captured_offer(ev='1/5'))
            after = reads.market(query)
            self.assertEqual(before['selected_offer'],after['selected_offer'])
            self.assertEqual(after['selected_offer']['calculation']['status'],'zero')
            self.assertEqual(after['provider_requests'],0)
            self.assertEqual(after['scheduled_calculations'],0)
            with self.assertRaisesRegex(PublicRequestError,'revision differs'):
                reads.market(dict(query,revision='changed'))
        finally:
            reads.close()

    async def test_http_headline_click_and_export_bind_same_offer_and_leave_acquisition_unchanged(self):
        with self.connect() as db:
            pull = self.start(db)
            headline = captured_offer(ev='1/10', line='-3')
            headline['calculation_payload']['id'] = 'fixture-board-contract'
            self.publish(db,pull,headline,
                captured_offer(ev='-1/20',line='-3.5',venue='novig'))
            before = db.execute('SELECT count(*) n FROM public.market_pull').fetchone()['n']
        reads = CatalogReads(self.connect)
        app = web.Application(middlewares=[dashboard_guard(MagicMock(database_mode=True),logger=MagicMock())])
        with patch('app.dashboard.research_api.CatalogReads',return_value=reads):
            mount(app)
        async with TestClient(TestServer(app)) as client:
            response = await client.get('/api/research/markets?calculation_status=positive')
            self.assertEqual(response.status,200)
            listing = await response.json()
            row, = listing['rows']
            exact_query = dict(token=listing['token'],market_id=row['id'],pull_id=row['pull_id'],
                offer_id=row['headline']['id'],revision=row['headline']['revision'])
            detail = await (await client.get('/api/research/market',params=exact_query)).json()
            export = await client.get('/api/research/market-export',params=exact_query)
            self.assertEqual(export.status,200)
            downloaded = await export.json()
            self.assertEqual(downloaded['selected_offer'],detail['selected_offer'])
            self.assert_exact_headline(row['headline'],downloaded['selected_offer'])
            self.assertEqual(downloaded['selected_offer']['line'],'-3')
            self.assertEqual(len(downloaded['offers']),2)
            self.assertEqual(downloaded['provider_requests'],0)
            self.assertNotIn('read_at', downloaded)

            dashboard_query = {key: value for key, value in exact_query.items() if key != 'token'}
            now = datetime.now(timezone.utc)
            inspected = await client.get('/api/research/market', params=dict(dashboard_query, liquidity='1'))
            self.assertEqual(inspected.status, 200, await inspected.text())
            self.assertGreaterEqual(stamp((await inspected.json())['read_at']), now)
            amount = await client.post('/api/research/dashboard-liquidity', json=dict(dashboard_query, amount='25'),
                                       headers={'Origin': str(client.make_url('/')).rstrip('/')})
            self.assertEqual(amount.status, 200, await amount.text())
            self.assertGreaterEqual(stamp((await amount.json())['read_at']), now)
            invalid = await client.get('/api/research/market-export',params=dict(exact_query,revision='changed'))
            self.assertEqual(invalid.status,422)
            self.assertEqual((await client.get('/api/research/markets?sort=arbitrary')).status,422)
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) n FROM public.market_pull').fetchone()['n'],before)

    async def test_reader_refuses_cached_ev_without_matching_accepted_membership(self):
        def wrong_pull(item):
            item['calculation_payload']['acquisition']['pull_id'] = 'another-pull'

        def missing_receipt(item):
            for required in item['calculation_payload']['acquisition']['required_inputs']:
                required['attempt_id'] = 'unaccepted-attempt'

        def missing_reference_witness(item):
            item['calculation_payload']['acquisition']['required_inputs'] = item['calculation_payload']['acquisition']['required_inputs'][:1]

        for transform in (wrong_pull,missing_receipt,missing_reference_witness):
            with self.subTest(transform=transform.__name__), self.connect() as db:
                pull = self.start(db)
                self.publish(db,pull,captured_offer(),transform=transform)
                current = next(value for value in market_board.markets(db,{})['rows'] if value['family']=='spread')
                self.assertIsNone(current['headline'])
                self.assertEqual(market_board.markets(db,dict(calculation_status='positive'))['total'],0)
                detail = market_board.detail(db,market_id=current['id'],pull_id=pull)
                self.assertIsNone(detail['offers'][0]['calculation']['net_ev_ratio'])

    async def test_real_checkpoint_builder_exact_offer_and_all_reference_inputs_reproduce(self):
        from tests.test_market_snapshot_arbs_sql import SnapshotArbsSQL
        from app.research.ev_movement import reproduce_checkpoint

        with self.connect() as db:
            pull,_ = SnapshotArbsSQL.capture(self,db)
            positive = market_board.markets(db,dict(calculation_status='positive'))
            self.assertGreater(positive['total'],0)
            selected = positive['rows'][0]
            headline = selected['headline']
            evidence = market_board.detail(db,market_id=selected['id'],pull_id=pull,
                offer_id=headline['id'],revision=headline['revision'])
            self.assert_exact_headline(headline,evidence['selected_offer'])
            self.assertGreater(len(evidence['reference_inputs']),0)
            self.assertTrue(all((item.get('facts') or item)['venue'] not in
                ('kalshi','polymarket_us','novig','prophetx','polymarket','prophetexchange')
                for item in evidence['reference_inputs']))
            witness = evidence['selected_offer']['calculation_payload']['acquisition']
            self.assertTrue(witness['eligible'])
            self.assertGreaterEqual(len(witness['required_inputs']),5)
            reproduced = reproduce_checkpoint(evidence['snapshot'])
            self.assertGreater(reproduced['numeric_screen_results'],0)

    async def test_optional_age_filter_uses_reference_clocks_before_headline_selection(self):
        with self.connect() as db:
            now = db.execute('SELECT transaction_timestamp() at').fetchone()['at']
            recent,stale = now.isoformat(),(now-timedelta(minutes=20)).isoformat()
            highest = captured_offer(ev='1/2')
            lower = captured_offer(ev='1/10',venue='novig')
            for value in (highest,lower):
                value['record']['quote']['times']['source_at'] = recent

            def source_clocks(item):
                clock = stale if item['record']['quote']['venue']=='kalshi' else recent
                for price in item['calculation_payload']['reference']['required_input_prices']:
                    price['source_at'] = clock

            pull = self.start(db)
            self.publish(db,pull,highest,lower,transform=source_clocks)
            unrestricted = next(value for value in market_board.markets(db,{})['rows'] if value['family']=='spread')
            self.assertEqual(unrestricted['headline']['venue'],'kalshi')
            limited = next(value for value in market_board.markets(db,dict(max_age_minutes='10'))['rows'] if value['family']=='spread')
            self.assertEqual(limited['headline']['venue'],'novig')
            self.assertEqual(limited['pull_id'],pull)

    async def test_moneyline_only_covering_scope_replaces_only_moneyline(self):
        with self.connect() as db:
            first = self.start(db)
            self.publish(db,first,captured_offer(family='moneyline'),captured_offer(),
                captured_offer(family='total',side='over',line='220.5'))
            previous = {value['family']:value for value in market_board.markets(db,{})['rows']}
            moneyline_odds = sorted(odd for odd in ODD_IDS if '-ml-' in odd)
            narrow = self.start(db,scope=dict(SCOPE,oddID=','.join(moneyline_odds)))
            scopes = list(db.execute('SELECT family FROM public.market_pull_scope WHERE pull_id=%s',(narrow,)))
            self.assertEqual([value['family'] for value in scopes],['moneyline'])
            pending = {value['family']:value for value in market_board.markets(db,{})['rows']}
            self.assertEqual(pending['moneyline']['pull_id'],narrow)
            self.assertIsNone(pending['moneyline']['headline'])
            for family in ('spread','total'):
                self.assertEqual(pending[family],previous[family])
            acquisition.finish(db,narrow,'failed',details=dict(reason='moneyline_receipt_failed'))
            failed = {value['family']:value for value in market_board.markets(db,{})['rows']}
            self.assertEqual(failed['moneyline']['state'],'failed')
            self.assertIsNone(failed['moneyline']['headline'])
            for family in ('spread','total'):
                self.assertEqual(failed[family],previous[family])
            completed = self.start(db,scope=dict(SCOPE,oddID=','.join(moneyline_odds)))
            self.publish(db,completed,captured_offer(family='moneyline',ev='-1/20'))
            replaced = {value['family']:value for value in market_board.markets(db,{})['rows']}
            self.assertEqual(replaced['moneyline']['pull_id'],completed)
            self.assertEqual(replaced['moneyline']['headline']['calculation']['status'],'negative')
            for family in ('spread','total'):
                self.assertEqual(replaced[family],previous[family])

    async def test_pending_and_failed_full_attempt_keep_established_game_identity(self):
        with self.connect() as db:
            older = self.start(db)
            self.publish(db,older,captured_offer(),canonical_game_id='canonical:established-game')
            previous = {value['family']:value for value in market_board.markets(db,{})['rows']}
            newer = self.start(db)
            for expected in ('in_progress','failed'):
                if expected=='failed':
                    acquisition.finish(db,newer,'failed',details=dict(reason='fixture_failed'))
                current = {value['family']:value for value in market_board.markets(db,{})['rows']}
                for family,value in current.items():
                    self.assertEqual(value['id'],previous[family]['id'])
                    self.assertEqual(value['game_id'],'canonical:established-game')
                    self.assertEqual(value['identity_status'],'canonical')
                    self.assertEqual(value['state'],expected)
                    self.assertIsNone(value['headline'])
                    self.assertEqual(value['previous_capture']['pull_id'],older)
                    evidence = market_board.detail(db,market_id=value['id'],pull_id=newer)
                    self.assertEqual(evidence['row']['id'],value['id'])
                    self.assertEqual(evidence['row']['sport'],'NBA')
                    self.assertEqual(stamp(evidence['row']['start_at']),stamp(value['start_at']))
                    self.assertEqual(evidence['offers'],[])
                    previous_evidence = market_board.detail(db,market_id=value['id'],pull_id=older)
                    self.assertEqual(previous_evidence['row']['id'],value['id'])

    async def test_history_returns_original_market_identity_before_canonical_link_existed(self):
        with self.connect() as db:
            earlier = self.start(db)
            self.publish(db,earlier,captured_offer(family='moneyline'))
            source_row = next(value for value in market_board.markets(db,{})['rows'] if value['family']=='moneyline')
            later = self.start(db)
            self.publish(db,later,captured_offer(family='moneyline'),canonical_game_id='canonical:established-game')
            canonical_row = next(value for value in market_board.markets(db,{})['rows'] if value['family']=='moneyline')
            self.assertNotEqual(source_row['id'],canonical_row['id'])
            evidence = market_board.detail(db,market_id=canonical_row['id'],pull_id=later)
            previous = next(value for value in evidence['history'] if value['pull_id']==earlier)
            self.assertEqual(previous['market_id'],source_row['id'])
            self.assertEqual(evidence['row']['previous_capture']['market_id'],source_row['id'])
            original = market_board.detail(db,market_id=previous['market_id'],pull_id=previous['pull_id'])
            self.assertEqual(original['row']['id'],source_row['id'])
            self.assertEqual(original['offers'][0]['id'],source_row['headline']['id'])
            self.assertEqual(original['offers'][0]['revision'],source_row['headline']['revision'])
            with self.assertRaisesRegex(PublicRequestError,'Unknown market'):
                market_board.detail(db,market_id=canonical_row['id'],pull_id=earlier)
