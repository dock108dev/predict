"""Exercise the Admin read boundary with an isolated PostgreSQL database."""

import asyncio
from base64 import b64encode
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import ClientSession, UnixConnector, web
from aiohttp.test_utils import TestClient, TestServer
import pytest
from psycopg import errors

from app.dashboard import admin_database as browser
from app.dashboard.opportunity_board import create_app
from app.dashboard.owner_session import OwnerSessions
from app.dashboard.request_guard import dashboard_guard
from app.storage import store


@pytest.fixture
def database():
    socket = os.environ.get('DA_TEST_PGSOCKET', '')
    if not socket.startswith('/tmp/predict-pg-'):
        pytest.skip('Run through scripts/ci/postgres.py with a disposable database')
    assert (store.ROOT / '.local/pgsocket').resolve() == Path(socket).resolve()
    with store.connect() as db:
        store.Store(db).migrate()
        db.execute('CREATE SCHEMA "Admin Fixture"')
        db.execute('''CREATE TABLE "Admin Fixture"."Stored Values" (
            id bigint PRIMARY KEY, "odd column" text, price numeric(32, 10),
            marker text DEFAULT 'fixture', CONSTRAINT positive_id CHECK (id > 0)
        )''')
        db.execute('CREATE INDEX fixture_price ON "Admin Fixture"."Stored Values"(price)')
        db.execute('''INSERT INTO "Admin Fixture"."Stored Values"
            SELECT n, CASE n WHEN 1 THEN repeat('雪', 16001) WHEN 2 THEN '' WHEN 3 THEN 'NULL' END,
            1234567890123456789.1234567890, 'fixture'
            FROM generate_series(30, 1, -1) n''')
        db.execute('CREATE VIEW "Admin Fixture".latest AS SELECT id FROM "Admin Fixture"."Stored Values"')
        db.execute('CREATE TABLE "Admin Fixture".empty(id int)')
        db.execute('CREATE TABLE "Admin Fixture".p(id int PRIMARY KEY) PARTITION BY RANGE (id)')
        db.execute('CREATE TABLE "Admin Fixture".p_first PARTITION OF "Admin Fixture".p FOR VALUES FROM (1) TO (10)')
        db.execute('CREATE TABLE "Admin Fixture".child(id int REFERENCES "Admin Fixture".p(id))')
        db.execute("""INSERT INTO public.mens_d1_job
            (source,game_date,purpose,kind,due_at,expires_at,next_attempt_at,state,last_reason,input) VALUES
            ('admin_fixture_source','2099-01-01','earlier','results',now(),now()+interval '1 day',now(),'succeeded',NULL,'{}'),
            ('admin_fixture_source','2099-01-01','failed_exact','results',now(),now()+interval '1 day',now(),'failed',
             'fixture_failure',jsonb_build_object('failure',repeat('雪',16001)))""")
    yield store.connect
    with store.connect() as db:
        db.execute("DELETE FROM public.mens_d1_job WHERE source='admin_fixture_source'")
        db.execute('DROP SCHEMA "Admin Fixture" CASCADE')


def test_postgres_enforces_read_only(database):
    with pytest.raises(errors.ReadOnlySqlTransaction), browser.inspection(database) as db:
        assert db.execute('SHOW transaction_read_only').fetchone()['transaction_read_only'] == 'on'
        db.execute('DELETE FROM "Admin Fixture"."Stored Values"')


def test_catalog_structure_and_paged_rows(database):
    asyncio.run(check_http(database))


def test_owner_session_and_grants_protect_exact_job_reads(database, tmp_path):
    async def check():
        with database() as db:
            db.execute('CREATE ROLE predict_admin_fixture_reader NOLOGIN')
            db.execute('GRANT SET ON PARAMETER temp_file_limit TO predict_admin_fixture_reader')
        try:
            credentials = tmp_path / 'owner-auth'
            credentials.write_text('test-owner $2b$04$' + 'x' * 53 + '\n')
            owner = OwnerSessions(credentials, tmp_path / 'owner.sqlite3',
                                  check=lambda password, _: password == b'fixture-pass')

            def reader():
                db = database()
                try:
                    db.execute('SET ROLE predict_admin_fixture_reader')
                except Exception:
                    db.close()
                    raise
                return db

            with patch.object(browser, 'connect', reader):
                app = create_app(current_provider=SimpleNamespace(database_mode=True))
            app.middlewares.insert(0, owner.protect)
            runner = web.AppRunner(app)
            try:
                await runner.setup()
                with TemporaryDirectory(prefix='pdb-owner-', dir='/tmp') as directory:
                    socket = str(Path(directory) / 'app.sock')
                    await web.UnixSite(runner, socket).start()
                    await verify_access(socket)
            finally:
                await runner.cleanup()
        finally:
            with database() as db:
                db.execute('REVOKE SELECT ON public.mens_d1_job FROM predict_admin_fixture_reader')
                db.execute('REVOKE SET ON PARAMETER temp_file_limit FROM predict_admin_fixture_reader')
                db.execute('DROP ROLE predict_admin_fixture_reader')

    async def verify_access(socket):
        async with ClientSession(connector=UnixConnector(path=socket)) as client:
            base = 'http://127.0.0.1:8784'
            view = base + '/admin?section=database'
            path = base + '/api/admin/database/record'
            params = dict(schema='public', name='mens_d1_job', key=json.dumps(dict(
                source='admin_fixture_source', game_date='2099-01-01', purpose='failed_exact')))
            auth = {'Authorization': 'Basic ' + b64encode(b'test-owner:fixture-pass').decode('ascii')}
            assert (await client.get(view)).status == 401
            assert (await client.get(path, params=params)).status == 401
            assert (await client.get(path, params=params,
                                     headers={**auth, 'Sec-Fetch-Site': 'cross-site'})).status == 403
            assert (await client.head(path, params=params, headers=auth)).status == 405
            assert (await client.get(path, params=params, headers=auth)).status == 403
            with database() as db:
                db.execute('GRANT SELECT ON public.mens_d1_job TO predict_admin_fixture_reader')
            assert (await client.get(view, headers=auth)).status == 200
            async with client.get(path, params=params, headers=auth) as response:
                assert response.status == 200
                assert response.headers['Cache-Control'] == 'no-store'
                packet = await response.json()
                assert len(packet['rows']) == 1
                assert packet['rows'][0][packet['columns'].index('last_reason')]['text'] == 'fixture_failure'

    asyncio.run(check())


async def check_http(database):
    app = web.Application(middlewares=[dashboard_guard(None, logger=__name__)])
    browser.mount(app, database)
    root = '/api/admin/database/'
    selection = dict(schema='Admin Fixture', name='Stored Values')
    async with TestClient(TestServer(app)) as client:
        async def get(view, **params):
            async with client.get(root + view, params=params) as response:
                assert response.status == 200, await response.text()
                assert response.headers['Cache-Control'] == 'no-store'
                return await response.json()

        catalog = await get('catalog')
        assert 'Admin Fixture' in catalog['schemas']
        assert not any(name.startswith('pg_') or name == 'information_schema' for name in catalog['schemas'])
        assert any(o['name'] == 'p_first' and o['partition'] for o in catalog['relations'])
        structure = await get('structure', **selection)
        assert [(c['name'], c['type'], c['nullable']) for c in structure['columns'][:3]] == [
            ('id', 'bigint', False), ('odd column', 'text', True), ('price', 'numeric(32,10)', True)]
        assert "fixture" in structure['columns'][3]['expression']
        assert 'positive_id' in {c['name'] for c in structure['constraints']}
        assert 'fixture_price' in {i['name'] for i in structure['indexes']}
        view = await get('structure', schema=selection['schema'], name='latest')
        assert 'SELECT' in view['view_sql']
        part = await get('structure', schema=selection['schema'], name='p_first')
        assert part['parents'] == [dict(schema=selection['schema'], name='p')]
        assert 'PRIMARY KEY' in part['constraints'][0]['definition']
        child = await get('structure', schema=selection['schema'], name='child')
        assert [constraint['name'] for constraint in child['constraints']] == ['child_id_fkey']
        first = await get('rows', **selection)
        assert first['primary_key'] == ['id'] and first['next_offset'] == 25
        assert first['rows'][0][0] == dict(text='1', more=False)
        assert first['rows'][0][2] == dict(text='1234567890123456789.1234567890', more=False)
        assert first['rows'][1][1] == dict(text='', more=False)
        assert first['rows'][2][1] == dict(text='NULL', more=False)
        assert first['rows'][3][1] is None
        second = await get('rows', **selection, offset=25)
        assert [row[0]['text'] for row in second['rows']] == ['26', '27', '28', '29', '30']
        assert second['next_offset'] is None and second['previous_offset'] == 0
        assert (await get('rows', schema=selection['schema'], name='empty'))['rows'] == []
        cell = await get('cell', **selection, offset=0, column='odd column')
        assert first['rows'][0][1]['more'] and len(cell['text']) == browser.CELL_CHUNK
        tail = await get('cell', **selection, offset=0, column='odd column', start=cell['next_start'])
        assert tail['text'] == '雪' and tail['next_start'] is None
        assert tail['fingerprint'] == cell['fingerprint']

        exact_key = dict(source='admin_fixture_source', game_date='2099-01-01', purpose='failed_exact')
        job = dict(schema='public', name='mens_d1_job', key=json.dumps(exact_key))
        selected = await get('record', **job)
        assert selected['record_key'] == exact_key and len(selected['rows']) == 1
        record = dict(zip(selected['columns'], selected['rows'][0]))
        assert record['purpose']['text'] == 'failed_exact'
        assert record['state']['text'] == 'failed' and record['last_reason']['text'] == 'fixture_failure'
        assert selected['next_offset'] is None and selected['previous_offset'] is None
        assert record['input']['more']
        exact_cell = await get('record-cell', **job, column='input')
        assert len(exact_cell['text']) == browser.CELL_CHUNK
        tail = await get('record-cell', **job, column='input', start=exact_cell['next_start'])
        assert tail['next_start'] is None and tail['fingerprint'] == exact_cell['fingerprint']
        missing = dict(job, key=json.dumps(dict(exact_key, purpose='not_retained')))
        assert (await get('record', **missing))['rows'] == []

        for view, params, status in [
            ('record', dict(selection, key='{}'), 422),
            ('record', dict(job, key=json.dumps(dict(exact_key, extra='not allowed'))), 422),
            ('record', dict(job, offset='0'), 422),
            ('record-cell', dict(job, column='missing'), 404),
            ('rows', dict(schema='pg_catalog', name='pg_class'), 404),
            ('rows', dict(schema=selection['schema'], name='missing'), 404),
            ('rows', dict(selection, offset='-1'), 422),
            ('rows', dict(selection, sql='unsupported'), 422),
            ('cell', dict(selection, column='missing'), 404),
        ]:
            async with client.get(root + view, params=params) as response:
                assert response.status == status
        async with client.get(root + 'catalog', headers={'Sec-Fetch-Site': 'same-site'}) as response:
            assert response.status == 403
        async with client.get(root + 'catalog', headers={'Host': 'external.invalid'}) as response:
            assert response.status == 403
        async with client.post(root + 'rows', json={}, headers={'Origin': str(client.make_url('/')).rstrip('/')}) as response:
            assert response.status == 405


@pytest.mark.parametrize('schema,name,value', [
    ('public', 'mens_d1_job', '{}'),
    ('public', 'mens_d1_job', 'not-json'),
    ('public', 'mens_d1_job', '[]'),
    ('public', 'mens_d1_job', '{"source":"first","source":"second","game_date":"2026-12-19","purpose":"results"}'),
    ('public', 'mens_d1_job', json.dumps(dict(source='x', game_date='2026-02-30', purpose='results'))),
    ('public', 'mens_d1_job', json.dumps(dict(source='x', game_date='20261219', purpose='results'))),
    ('public', 'mens_d1_job', json.dumps(dict(source='x', game_date='2026-12-19', purpose='results', sql='x'))),
    ('public', 'paper_result_job', json.dumps(dict(run_id=3))),
    ('public', 'paper_result_job', json.dumps(dict(run_id='x'*257))),
    ('public', 'paper_result_job', json.dumps(dict(run_id='x\0y'))),
    ('public', 'data_runtime', json.dumps(dict(singleton='true'))),
    ('private', 'mens_d1_job', '{}'),
])
def test_exact_job_record_key_rejects_unbounded_or_unsupported_selection(schema, name, value):
    with pytest.raises(browser.PublicRequestError):
        browser.record_key(schema, name, value)


def test_exact_job_query_keeps_keys_parameterized_and_checks_permissions():
    from unittest.mock import Mock, patch

    key = browser.record_key('public', 'paper_result_job', json.dumps(dict(run_id="x'; DELETE FROM jobs;--")))
    relation = dict(schema='public', name='paper_result_job', oid=1, kind='r', readable=True)
    with patch.object(browser, 'primary_key', return_value=['run_id']):
        query = browser.record_query(Mock(), relation, browser.sql.SQL('*'), key).as_string()
        assert query == 'SELECT * FROM "public"."paper_result_job" WHERE "run_id" = %s LIMIT 1'
        assert key['run_id'] not in query
        with pytest.raises(browser.web.HTTPForbidden):
            browser.record_query(Mock(), dict(relation, readable=False), browser.sql.SQL('*'), key)
    with patch.object(browser, 'primary_key', return_value=['changed']):
        with pytest.raises(browser.PublicRequestError):
            browser.record_query(Mock(), relation, browser.sql.SQL('*'), key)
