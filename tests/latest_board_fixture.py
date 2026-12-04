"""Shared disposable SQL setup and authored board assertions; no test collection."""
from copy import deepcopy
from datetime import timedelta
from functools import lru_cache
from hashlib import sha256
import os
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql

from app.collection.current_policy import DEFAULT, aggregate_provider
from app.collection.runtime_client import RuntimeClient
from app.collection.runtime_status import RuntimeState
from app.storage.store import Store, open_retained, stamp
from app.storage.payload_codec import payload_row
from app.storage.current_rows import CurrentRowStore
from app.storage import latest_board as latest
from app.comparison.estimated_policy import DEFAULT_POLICY
from tests.test_ev09_n01 import AT, SELECTED, envelopes
from tests.test_d03_current_rows import fixture_records
from tests.test_current_board_reads import context, frame

SOCKET=os.environ.get('DA_TEST_PGSOCKET')


def _migrated_template(db, connector):
    """Migrate template0 once per exact schema, never reuse a test's database.

    Only the temporary cluster can own this template. The session lock covers
    CREATE DATABASE (which cannot run in a transaction), and disabling template
    connections prevents test setup or application writes from changing it.
    """
    import app.storage.store as storage

    migrations = sorted((Path(storage.__file__).parent/'migrations').glob('*.sql'))
    manifest = [(path.name,sha256(path.read_bytes()).hexdigest()) for path in migrations]
    if not manifest:
        raise ValueError('No packaged migrations for disposable template')
    digest = sha256(repr(manifest).encode()).hexdigest()
    name = 'prediction_arb_schema_'+digest[:32]
    db.execute('SELECT pg_advisory_lock(120013)')
    try:
        existing = db.execute('SELECT datistemplate,datallowconn FROM pg_database WHERE datname=%s',(name,)).fetchone()
        if existing is None:
            db.execute(sql.SQL('CREATE DATABASE {} TEMPLATE template0').format(sql.Identifier(name)))
            try:
                with connector(name) as fresh:
                    Store(fresh).migrate()
                    applied = [(row['version'],row['sha256']) for row in fresh.execute(
                        'SELECT version,sha256 FROM public.schema_migration ORDER BY version')]
                    if applied != manifest:
                        raise ValueError('Disposable template migration manifest differs')
                db.execute(sql.SQL('ALTER DATABASE {} WITH IS_TEMPLATE true ALLOW_CONNECTIONS false').format(sql.Identifier(name)))
            except BaseException:
                db.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(name)))
                raise
        elif not existing['datistemplate'] or existing['datallowconn']:
            raise ValueError('Disposable schema template is not sealed')
        return name
    finally:
        db.execute('SELECT pg_advisory_unlock(120013)')


class RetainedBoardClient(RuntimeClient):
    """Exercise the archived board transport in disposable fixtures."""
    remote_runtime = False


def retained_aggregate_provider(config):
    # The sealed board corpus includes The Odds API's original price and fee
    # witnesses. Replay that historical setting only in the retained board
    # reader. Installed policy still excludes the retired source everywhere.
    if (config or {}).get('aggregate_provider') == 'the_odds_api':
        return 'the_odds_api'
    return aggregate_provider(config)


@lru_cache(maxsize=1)
def two_games():
    all_records=fixture_records();catalog=context(frame(all_records),at=AT).catalog()['games']
    first=next(g for g in catalog if list(SELECTED) in g['members'])
    def rows(game):
        members={tuple(m) for m in game['members']}
        return [r for r in all_records if (r['quote']['source']['provider'],r['quote']['source']['native_event_id']) in members]
    second=next(g for g in catalog if g!=first and len(rows(g))>=6)
    return deepcopy((first,second,rows(first)+rows(second)))


def native_key(q):
    return tuple([q['venue'],*[q['source'][k] for k in ('native_event_id','native_market_id','native_outcome_id','native_side')]])


def inline_fixture_offers(db, ids=None):
    """Materialize fixture offers before deliberately perturbing them without source evidence."""
    db.execute('''UPDATE current_offer_storage AS stored
        SET price_value=offer.price_value,facts=offer.facts,native_book_id=NULL,native_bid_outcome_id=NULL
        FROM current_offer AS offer WHERE offer.contract_id=stored.contract_id
        AND stored.native_book_id IS NOT NULL AND (%s::text[] IS NULL OR stored.contract_id=ANY(%s))''',
        (ids,ids))


def replace_book_revision(db, original_id, substitute_id, *, revision=None, received_at=None):
    """Inject a distinct current-book observation in disposable guard fixtures."""
    with db.transaction():
        db.execute('UPDATE native_book_revision SET is_current=false WHERE id=%s',(original_id,))
        db.execute('''INSERT INTO native_book_revision
            (id,venue,event_id,native_market_id,source_at,source_order,received_at,received_order,
             revision,quantity_units,state,sync,sequence,outcomes,confirmation,depth_revision,ladder_refs)
            SELECT %s,venue,event_id,native_market_id,source_at,source_order,COALESCE(%s,received_at),
              received_order+CASE WHEN %s::text IS NULL THEN 0 ELSE 1 END,COALESCE(%s,revision),
              quantity_units,state,sync,sequence,outcomes,confirmation,depth_revision,ladder_refs
            FROM native_book_revision WHERE id=%s''',(substitute_id,received_at,received_at,revision,original_id))


def restore_book_revision(db, original_id, substitute_id):
    with db.transaction():
        db.execute('DELETE FROM native_book_revision WHERE id=%s',(substitute_id,))
        db.execute('UPDATE native_book_revision SET is_current=true WHERE id=%s',(original_id,))


class LatestBoardFixture(IsolatedAsyncioTestCase):
    @classmethod
    def connect(cls,name=None):
        assert str(SOCKET).startswith('/tmp/predict-pg-'),'Disposable cluster only'
        return open_retained(psycopg.connect(host=SOCKET,port=55432,user='prediction_arb',dbname=name or cls.name,
            autocommit=True,row_factory=payload_row,connect_timeout=5))

    @classmethod
    def setUpClass(cls):
        cls.name='prediction_arb_latest_board_'+uuid4().hex[:10]
        with cls.connect('prediction_arb') as db:
            directory = str(db.execute('show data_directory').fetchone()['data_directory'])
            assert os.path.realpath(directory).startswith(os.path.realpath('/tmp/predict-pg-'))
            cls.schema_template = _migrated_template(db,cls.connect)
            db.execute(sql.SQL('CREATE DATABASE {} TEMPLATE {}').format(
                sql.Identifier(cls.name),sql.Identifier(cls.schema_template)))
        with cls.connect() as db:
            # The owner verifies every packaged digest even when all migrations
            # were already applied in the empty template. Each cloned storage
            # owner also needs its own epoch, just as a fresh migration creates.
            Store(db).migrate()
            db.execute('UPDATE current_row_epoch SET epoch=%s WHERE singleton=true',(uuid4().hex,))

    @classmethod
    def tearDownClass(cls):
        with cls.connect('prediction_arb') as db:
            db.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(cls.name)))

    async def asyncSetUp(self):
        # Deterministic admission in this multi-test fixture process. Installed
        # RSS/reservations are measured separately; test-runner retained arenas
        # are not the data owner's resident baseline.
        from app.collection.background_work import BackgroundWork
        admission=patch('app.collection.background_work.BACKGROUND',BackgroundWork(sampler=lambda:64*1024*1024))
        admission.start();self.addCleanup(admission.stop)
        self.at=stamp(AT)
        retained_config = dict(deepcopy(DEFAULT), aggregate_provider='the_odds_api')
        source = patch('app.storage.latest_board.aggregate_provider', side_effect=retained_aggregate_provider)
        source.start();self.addCleanup(source.stop)
        for target, policy in (
            ('app.collection.current_policy.load', retained_config),
            ('app.collection.runtime_client.load', retained_config),
            ('app.storage.latest_board.load', DEFAULT_POLICY),
            ('app.dashboard.comparison_board_api.load', DEFAULT_POLICY),
        ):
            change=patch(target,return_value=deepcopy(policy))
            change.start();self.addCleanup(change.stop)
        for target,callback in (
            ('app.collection.runtime_status.clock',lambda:self.at),
            ('app.storage.current_rows.utc',lambda:self.at.isoformat()),
            ('app.storage.latest_board.utc',lambda:self.at.isoformat()),
            ('app.storage.current_games.utc',lambda:self.at.isoformat()),
            ('app.storage.result_publication.utc',lambda:self.at.isoformat()),
            ('app.storage.comparison_board.utc',lambda:self.at.isoformat()),
            ('app.dashboard.comparison_board_api.utc',lambda:self.at.isoformat()),
        ):
            change=patch(target,side_effect=callback);change.start();self.addCleanup(change.stop)
        self.first,self.second,self.records=deepcopy(two_games())
        self.service=SimpleNamespace(runtime_id='fixture-'+uuid4().hex,config=deepcopy(retained_config),
            states={v:dict(state='available') for v in ('kalshi','polymarket_us','novig','prophetx','pinnacle')},
            dispatch=True,background_calculations=dict(board='running'),
            status=lambda:dict(issues=[],exclusions=[],database=dict(state='available')))
        self.state=RuntimeState(self.connect)
        with self.connect() as db:
            db.execute('TRUNCATE current_event CASCADE')
            self.clear_source_state(db)
            db.execute('TRUNCATE data_runtime,data_runtime_command,latest_board,latest_board_status,current_result_unit,current_result_inventory CASCADE')
        self.state.write(self.service)
        self.admit(self.records)

    def clear_source_state(self, db):
        db.execute("DELETE FROM current_row_state WHERE kind<>'epoch'")

    def admit(self,records):
        with self.connect() as db:
            CurrentRowStore(db).upsert_records(records,now=self.at.isoformat())
            members={(r['quote']['source']['provider'],r['quote']['source']['native_event_id']) for r in records}
            books=[o['book'] for e in envelopes() if e['record']['kind']=='admitted_books'
                for o in e['record']['value']['observations']
                if (e['record']['source'],o['book']['raw']['ref']['event_id']) in members]
            if books:CurrentRowStore(db).replace_native_books(books)

    def reconcile(self):
        with self.connect() as db:
            result=latest.reconcile(db,at=self.at.isoformat())
            # Surface the actual source-frame exception rather than allowing
            # an opaque observation_invalid to hide a normalization regression.
            for error in result.get('errors',[]):
                if error['reason']=='observation_invalid':
                    latest.read_context(db,at=self.at.isoformat()).observation_bundles(game=error['game_key'])
            return result

    def clear_publications(self):
        """Reset every derived publication and discovery cache between scenarios."""
        from app.storage.discovery_index import clear
        clear()
        with self.connect() as db:
            db.execute('TRUNCATE latest_board,latest_board_status,current_result_unit,current_result_inventory CASCADE')

    def rows(self):
        from app.dashboard.comparison_board import expand_price_fields
        with self.connect() as db:rows=db.execute('SELECT game_key,dependency_revision,economic_revision,calculated_at,facts FROM latest_board').fetchall()
        for row in rows:
            for board in row['facts']['boards'].values():expand_price_fields(board)
        return {r['game_key']:r for r in rows}

    def snapshot(self):
        with self.connect() as db:return latest.snapshot(db,at=self.at.isoformat())

    def changed_first(self):
        self.at+=timedelta(seconds=1);self.state.write(self.service)
        r=deepcopy(next(r for r in self.records if r['quote']['venue']=='novig' and
            (r['quote']['source']['provider'],r['quote']['source']['native_event_id'])==SELECTED))
        r['quote']['original']['value']='2.91'
        if 'native_value' in r['quote']['original']:r['quote']['original']['native_value']='2.91'
        r['quote']['times'].update(source_at=self.at.isoformat(),received_at=self.at.isoformat())
        if 'provider_clocks' in r['quote']:r['quote']['provider_clocks'].update(book=self.at.isoformat(),market=self.at.isoformat())
        self.admit([r]);return r

    def fresh_sources(self,records=None):
        """Author source observations at the fixture instant, not read clocks."""
        records=deepcopy(self.records if records is None else records)
        for record in records:
            record['quote']['times'].update(source_at=self.at.isoformat(),received_at=self.at.isoformat())
            # This helper explicitly authors a known provider quote clock; the
            # general source path also retains genuine unknown-clock rows.
            if record['quote']['times']['source_time_kind']=='unknown':
                record['quote']['times']['source_time_kind']='provider_quote'
            record['quote'].get('provider_clocks',{}).update(book=self.at.isoformat(),market=self.at.isoformat())
        self.admit(records)

    def assert_source_frame(self, board, *, current=True):
        """Compare compact observations with admitted SQL facts, not finance."""
        from app.dashboard.comparison_board import expand_price_fields
        expand_price_fields(board)
        with self.connect() as db:
            records=CurrentRowStore(db).capture()['records']
        members={tuple(m) for g in self.snapshot()['status']['games'] if g['game_key']==board['game_key'] for m in g['members']}
        expected={native_key(r['quote']):r['quote'] for r in records
            if r['quote']['venue']!='pinnacle' and (r['quote']['source']['provider'],r['quote']['source']['native_event_id']) in members}
        self.assertTrue(expected)
        self.assertEqual({native_key(q) for q in board['prices']},set(expected))
        for q in board['prices']:
            original=expected[native_key(q)]
            self.assertEqual(q['source'],original['source'])
            self.assertEqual(q['original'],original['original'])
            self.assertEqual(q['times'],original['times'])
            self.assertTrue(q['quote_id']);self.assertTrue(q['quote_revision'])
            self.assertTrue(q['inputs_identity']['context_id'])
            self.assertIn('common_odds',q)
            self.assertTrue(q['observation_revision'])
            if board['view']=='odds':
                observed=q['observed_depth'];depth=original.get('depth')
                self.assertEqual(observed['available'],bool(depth))
                self.assertEqual(observed['levels'],(depth or [])[:8])
                self.assertEqual(observed['total_levels'],None if depth is None else len(depth))
                self.assertEqual(observed['quantity_units'],original['original']['quantity_units'])
                self.assertEqual(observed['price_units'],original['original']['units'])
                self.assertEqual(q.get('provider_clocks'),original.get('provider_clocks'))
                # The bounded board carries confirmation identity and clocks;
                # the full audit remains in the exact Original inputs response.
                if original.get('book_confirmation'):
                    self.assertTrue(q.get('book_confirmation'))
                    self.assertEqual(q['book_confirmation'],{k:original['book_confirmation'][k] for k in q['book_confirmation']})
                else:self.assertIsNone(q.get('book_confirmation'))
            else:
                # Financial boards retain exact scalar inputs and reference
                # them from rows; Odds-only book audit copies are omitted.
                self.assertNotIn('observed_depth',q)
            if current:self.assertEqual(q['freshness']['status'],'current',q['freshness'])
        return expected
