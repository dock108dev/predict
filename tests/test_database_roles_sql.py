"""Restricted SQL actors in a disposable migrated project database."""
from tests import legacy_campaign_fixture
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import sys
from unittest.mock import patch

import psycopg
from psycopg import sql
from psycopg.errors import InsufficientPrivilege
import pytest

from app.storage import paper_control
from app.collection.runtime_status import RuntimeState
from app.comparison import fee_mode
from app.dashboard.admin_database import catalog, inspection
from app.research import experiment, paper_board, paper_campaigns, paper_ledger, paper_live_results
from app.storage import __main__ as storage_cli
from app.storage import database_roles as roles, native_trading, odds_archive, odds_archive_export, storage_maintenance, store
from app.storage.payload_codec import payload_row
from tests.availability_fixture import legacy_control
from tests.test_odds_archive_sql import FEED, db, quote, staged, status, usage
from tests.pregame_fixture import PregameFixture, page
from tests.test_native_trading_sql import native_book
from tests.test_paper_first_decision_wave_sql import committed_rows, fixture_campaign, fixture_capture, seed_dashboard_wave


def connection(admin, user):
    return psycopg.connect(host=admin.info.host, port=admin.info.port, dbname=admin.info.dbname,
                           user=user, autocommit=True, row_factory=payload_row, connect_timeout=5)


def test_runtime_role_writes_and_denials(db, monkeypatch, tmp_path):
    db.execute('CREATE EXTENSION pgstattuple')
    roles.enable(db)
    with monkeypatch.context() as runtime:
        runtime.setenv('PREDICT_DB_SOCKET', db.info.host)
        runtime.setenv('PREDICT_DB_ROLE', roles.BOOTSTRAP)
        with store.connect(db.info.dbname) as installed:
            assert installed.execute("INSERT INTO public.paper_result_input(id) VALUES ('retired-notification')").rowcount == 0
    db.execute('GRANT predict_migrator TO predict_web')
    try:
        with pytest.raises(ValueError, match='database_role_attributes_unexpected'):
            roles.enable(db)
    finally:
        db.execute('REVOKE predict_migrator FROM predict_web')
    roles.enable(db)  # Repair/reconciliation can repeat with prior operations retained.
    with (connection(db, roles.WEB) as web, connection(db, roles.COLLECTOR) as collector,
          connection(db, roles.ARCHIVE) as archive, connection(db, roles.MIGRATOR) as migrator):
        for actor, role in zip((web, collector, archive, migrator), (*roles.RUNTIME, roles.MIGRATOR), strict=True):
            identity = actor.execute('''SELECT session_user AS login, current_user AS actor, rolsuper
                FROM pg_roles WHERE rolname=current_user''').fetchone()
            assert identity == {'login': role, 'actor': role, 'rolsuper': False}
        for runtime in (web, collector):
            store.Store(runtime).require_current_schema()
            assert runtime.execute("""SELECT
                to_regclass('public.native_trading_sgo_work') IS NULL AS queue_removed,
                to_regclass('public.native_trading_sgo_occurrence') IS NOT NULL AS occurrence_retained
            """).fetchone() == {'queue_removed': True, 'occurrence_retained': True}
        from app.storage import receipt_audit
        for role, actor in ((roles.COLLECTOR, collector), (roles.WEB, web), (roles.ARCHIVE, archive)):
            for table in (*receipt_audit.TABLES, 'receipt_audit_gap', 'native_trading_offer'):
                assert actor.execute("SELECT has_table_privilege(%s,'TRUNCATE') allowed",
                                     (table,)).fetchone()['allowed'] == (
                    role == roles.COLLECTOR and table in receipt_audit.TABLES)
        with monkeypatch.context() as unsafe_socket:
            unsafe_socket.setenv('PREDICT_DB_ROLE', roles.WEB)
            unsafe_socket.setenv('PREDICT_DB_PASSWORD', 'synthetic')
            with pytest.raises(ValueError, match='database_socket_accepted_another_role'):
                roles.verify_socket_login(web)
        with inspection(lambda: connection(db, roles.WEB)) as reader:
            assert any(r['schema'] == 'retained' for r in catalog(reader)['relations'])
        today = paper_campaigns.experiment.utc().astimezone(paper_campaigns.EASTERN).date().isoformat()
        campaign = legacy_campaign_fixture.create_live(web, dict(name='Prospective fixture', start_date=today, end_date=today))
        assert campaign['target_profit_usd'] == '25'
        assert web.execute('SELECT count(*) n FROM paper_campaign_day').fetchone()['n'] == 0
        for table in ('paper_campaign_day', 'paper_result_job', 'paper_result_report', 'research_workspace_run'):
            assert not web.execute("SELECT has_table_privilege(%s, 'INSERT') allowed", (table,)).fetchone()['allowed']
        assert web.execute('SELECT active_at FROM public.paper_first_decision_epoch').fetchone()['active_at']
        assert not web.execute("SELECT has_table_privilege('public.paper_first_decision', 'INSERT') allowed"
                               ).fetchone()['allowed']
        assert collector.execute("SELECT has_table_privilege('public.paper_first_decision', 'INSERT') allowed"
                                 ).fetchone()['allowed']
        for actor, may_update in ((web, True), (collector, False)):
            assert actor.execute("""SELECT
                has_column_privilege('public.execution_order_intent','state','UPDATE') AS state,
                has_column_privilege('public.execution_order_intent','limit_price','UPDATE') AS terms
                """).fetchone() == {'state': may_update, 'terms': False}
        for privilege in ('INSERT', 'UPDATE'):
            for actor, allowed in ((web, False), (collector, True)):
                assert actor.execute("SELECT has_table_privilege('public.paper_first_decision_grade', %s) allowed",
                                     (privilege,)).fetchone()['allowed'] is allowed
        for actor in (web, collector):
            assert actor.execute("INSERT INTO public.paper_result_input(id) VALUES ('retired-notification')").rowcount == 0
        assert fee_mode.set_enabled(web, True)['enabled']
        assert fee_mode.read(collector)['enabled']
        assert fee_mode.set_enabled(web, False)['enabled'] is False
        fixture = PregameFixture()
        assert fixture.ingest(collector, page())
        fixture.process(collector)
        assert web.execute(
            'SELECT count(*) n FROM pregame_monitor.current_pregame_price'
        ).fetchone()['n'] > 0
        assert web.execute('SELECT count(*) AS n FROM public.sgo_last_seen').fetchone()['n'] == 0
        for privilege in ('INSERT', 'UPDATE'):
            assert collector.execute("SELECT has_table_privilege('public.sgo_last_seen', %s) allowed",
                                     (privilege,)).fetchone()['allowed']
        assert migrator.execute(
            "SELECT table_len FROM public.pgstattuple('public.odds_archive_stage'::regclass)"
        ).fetchone()['table_len'] >= 0
        monkeypatch.setattr(storage_maintenance, 'PRESSURE_BYTES', 0)
        maintenance = storage_maintenance.maintain(collector)
        assert {'table': 'storage', 'reason': 'vacuum_requires_migration_role'} in maintenance['deferred']
        assert maintenance['rewrites'] == []
        source_event = quote()
        odds_archive.record(collector, FEED, [source_event])
        assert len(staged(collector)) == 1
        batch = odds_archive_export.claim(archive, feed=FEED, force=True)
        raw = odds_archive_export.load_batch(archive, batch)
        (tmp_path / odds_archive_export.MARKER).write_text('role-fixture')
        destination = odds_archive_export.DirectoryArchive(tmp_path, 'role-fixture')
        receipt = destination.write(batch, raw)
        assert odds_archive_export.acknowledge(archive, batch, receipt)
        assert usage(collector) == 0
        assert status(archive)['verified'] == 1

        for runtime, queries in (
            (web, ("DELETE FROM data_runtime", "UPDATE odds_archive_stage SET batch_id=NULL",
                   "UPDATE current_pregame_price SET game_key='invalid'", "DELETE FROM paper_campaign",
                   "INSERT INTO paper_first_decision DEFAULT VALUES", "DELETE FROM paper_first_decision",
                   "UPDATE paper_first_decision_epoch SET active_at=now()",
                   "DELETE FROM ev_experiment_accounting", "DELETE FROM ev_experiment_task",
                   "INSERT INTO ev_experiment_depth DEFAULT VALUES", "DELETE FROM ev_experiment_record",
                   "DELETE FROM sgo_event_evidence", "DELETE FROM native_trading_offer",
                   "DELETE FROM native_trading_snapshot",
                   "INSERT INTO sgo_last_seen DEFAULT VALUES")),
            (collector, ("UPDATE paper_campaign SET payload='{}'", "DELETE FROM odds_archive_batch",
                         "DELETE FROM paper_first_decision",
                         "DELETE FROM odds_archive_stage", "DELETE FROM ev_experiment_accounting",
                         "INSERT INTO odds_archive_stage(batch_id) VALUES (NULL)",
                         "UPDATE market_evidence_archive SET verified_at=now()",
                         "DELETE FROM market_pull_evidence",
                         "INSERT INTO public.schema_migration VALUES('fake','fake')", "DELETE FROM sgo_last_seen")),
            (archive, ("SELECT * FROM paper_campaign", "UPDATE odds_archive_stage SET body='{}'",
                       "UPDATE odds_archive_feed_status SET skipped=0", "INSERT INTO odds_archive_stage DEFAULT VALUES",
                       "SELECT * FROM sgo_last_seen")),
        ):
            for query in (*queries, "CREATE TABLE public.denied(id int)", "SET ROLE predict_migrator",
                          "ALTER TABLE public.odds_archive_stage ADD COLUMN denied int",
                          "SELECT * FROM public.pgstattuple('public.odds_archive_stage'::regclass)"):
                with pytest.raises(InsufficientPrivilege):
                    runtime.execute(query)
        web_runtime = RuntimeState(connector=lambda: connection(db, roles.WEB))
        collector_runtime = RuntimeState(connector=lambda: connection(db, roles.COLLECTOR))
        collector_runtime._write_authority(collector, dict(runtime_id='synthetic-owner',
            state='running', config={}, states={}, dispatch=True, status={}, fingerprint='fixture',
            paused_sources=[], global_stopped=False))
        assert web_runtime.read()['healthy']
        command = web_runtime.submit('synthetic-owner', 'stop', {})
        assert [row['id'] for row in collector_runtime.pending(collector)] == [command]
        with pytest.raises(InsufficientPrivilege):
            web_runtime.claim(web, command, 'synthetic-owner')
        collector_runtime.acknowledge(collector, command, {'stopped': True})
        assert web_runtime.result(command) == {'state': 'pending', 'acknowledgment': None}
        assert collector_runtime.claim(collector, command, 'synthetic-owner') == {'action': 'stop', 'body': {}}
        assert web_runtime.result(command) == {'state': 'running', 'acknowledgment': None}
        collector_runtime.acknowledge(collector, command, {'stopped': True})
        assert web_runtime.result(command) == {'state': 'acknowledged', 'acknowledgment': {'stopped': True}}
        odds_archive.record(collector, FEED, [quote('0.52', minute=1)])
        pending_archive = staged(collector)
        assert len(pending_archive) == 1

    manifest = db.execute("SELECT * FROM public.schema_migration ORDER BY version").fetchall()
    roles.rollback(db)
    assert not db.execute("""SELECT
        has_column_privilege('predict_web','public.execution_order_intent','state','UPDATE') AS allowed
        """).fetchone()['allowed']
    assert db.execute('SELECT id FROM public.paper_campaign').fetchone()['id'] == campaign['id']
    assert db.execute('SELECT * FROM public.schema_migration ORDER BY version').fetchall() == manifest
    assert '129_experiment_depth_receipt_capacity.sql' in {row['version'] for row in manifest}
    assert staged(db) == pending_archive
    assert db.execute("SELECT pg_get_userbyid(relowner) owner FROM pg_class WHERE oid='paper_campaign'::regclass"
                      ).fetchone()['owner'] == roles.BOOTSTRAP
    with connection(db, roles.WEB) as retired:
        with pytest.raises(InsufficientPrivilege):
            retired.execute('SELECT * FROM paper_campaign')


def test_pending_upgrade_and_failed_grants_are_atomic(db, tmp_path, monkeypatch, capsys):
    migrations = Path(store.__file__).with_name('migrations')
    release = '124_pregame_projection_recovery.sql'
    pending = 0
    prior = tmp_path / 'migrations'
    prior.mkdir()
    for path in migrations.glob('*.sql'):
        if path.name < release:
            (prior / path.name).symlink_to(path)
        else:
            pending += 1
    db.execute('DROP SCHEMA pregame_monitor, pregame_live, pregame_combined, retained, public CASCADE')
    db.execute('CREATE SCHEMA public AUTHORIZATION pg_database_owner')
    old_boundary = sorted(prior.glob('*.sql'))[-1].name
    with monkeypatch.context() as revision:
        revision.setattr(store, '__file__', str(tmp_path / 'store.py'))
        store.Store(db).migrate(through=old_boundary)
        roles.enable(db)
    with (connection(db, roles.WEB) as web, connection(db, roles.COLLECTOR) as collector,
          connection(db, roles.MIGRATOR) as migrator):
        assert store.Store(web).pending_migrations() == pending
        with pytest.raises(ValueError, match='database_schema_maintenance_required'):
            store.Store(collector).ensure_runtime_schema()
        with pytest.raises(ValueError, match='database_migration_requires_migrator'):
            store.Store(collector).migrate()
        def fail(_db):
            raise RuntimeError('synthetic grant failure')

        with monkeypatch.context() as failure:
            failure.setattr(roles, '_grant_policy', fail)
            with pytest.raises(RuntimeError, match='synthetic grant failure'):
                roles.migrate(migrator)
        assert store.Store(web).pending_migrations() == pending
        assert not web.execute("SELECT to_regclass('public.pregame_cohort_work') IS NOT NULL present").fetchone()['present']
        monkeypatch.setenv('PREDICT_DB_SOCKET', db.info.host)
        monkeypatch.setenv('PREDICT_DB_ROLE', roles.MIGRATOR)
        monkeypatch.setattr(sys, 'argv', ['app.storage', '--database', db.info.dbname, 'migrate'])
        storage_cli.main()
        assert json.loads(capsys.readouterr().out) == {'migration': 'applied'}
        assert store.Store(web).pending_migrations() == 0
        assert collector.execute('SELECT count(*) count FROM public.pregame_cohort_work').fetchone()['count'] == 0
        with pytest.raises(InsufficientPrivilege):
            web.execute('SELECT count(*) FROM public.pregame_cohort_work')
        assert store.Store(migrator).pending_migrations() == 0


def test_restricted_collector_freezes_and_grades_board_decision(db):
    now = experiment.utc()
    target = now - timedelta(seconds=1)
    campaign = fixture_campaign(db, target)
    db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
    roles.enable(db)
    with connection(db, roles.COLLECTOR) as collector, connection(db, roles.WEB) as web:
        game = seed_dashboard_wave(PregameFixture(), collector, now, target, discover=False)
        evidence = collector.execute('''SELECT facts FROM public.current_event
            WHERE provider='sportsgameodds' AND native_event_id=%s''', (game['source_event_id'],)).fetchone()['facts']
        game.update(home=evidence['home'], away=evidence['away'])
        with patch.object(experiment, 'MAX_ACTIVE_GAMES', 0):
            assert experiment.discover(collector, [game], at=now)['refused'] == 1
        assert collector.execute('SELECT count(*) n FROM public.ev_experiment_game').fetchone()['n'] == 0
        original = web.execute('''SELECT snapshot_id FROM public.native_trading_offer
            WHERE native_market_id='best-at-ask' ''').fetchone()['snapshot_id']
        assert paper_board.publish(collector) == 1
        saved, = committed_rows(web, campaign)
        ticket, = saved['payload']['tickets']
        assert (saved['state'], ticket['posted_odds'], ticket['win_profit_usd']) == ('trade', '+300', '25.01')
        assert (ticket['frozen_quote_id'], ticket['stake_usd']) == (original, '8.34')

        later = experiment.utc()
        _, book = native_book(collector, later)
        book.update(market_id='best-at-ask', sequence=11, levels=[dict(price='.35', quantity='5000')])
        book['_record']['quote']['source']['native_market_id'] = 'best-at-ask'
        assert native_trading.publish(collector, {'best-at-ask': book}, at=later)['published'] == 1
        repriced = web.execute('''SELECT snapshot_id FROM public.native_trading_offer
            WHERE native_market_id='best-at-ask' ''').fetchone()['snapshot_id']
        assert repriced != ticket['frozen_quote_id']
        assert paper_board.publish(collector) == 0
        assert committed_rows(web, campaign)[0]['payload']['tickets'] == [ticket]

        assert experiment.discover(collector, [game], at=later)['discovered'] == 1
        claim, = experiment.due(collector, at=later, limit=1)
        fixture_capture(collector, claim, later)
        final_at = target + timedelta(hours=3, minutes=10)
        final = dict(game, source='sportsgameodds', event_id=game['source_event_id'], final=True,
                     result='completed', home_score=110, away_score=80,
                     receipt_sha256=store.hashed('restricted collector final'), received_at=final_at.isoformat(),
                     knowledge_at=final_at.isoformat())
        assert experiment.observe_outcomes(collector, [final], at=final_at)['matched'] == 1
        assert paper_live_results.publish(collector) == 1
        assert paper_live_results.publish(collector) == 0
        grade = paper_ledger.read_paper_trades(web, campaign)['rows'][0]['result']['tickets'][ticket['id']]
        assert (grade['state'], grade['pnl_usd']) == ('win', '25.01')
        for query in ('INSERT INTO public.paper_first_decision_grade DEFAULT VALUES',
                      "UPDATE public.paper_first_decision_grade SET payload='{}'",
                      'DELETE FROM public.paper_first_decision_grade'):
            with pytest.raises(InsufficientPrivilege):
                web.execute(query)

    roles.rollback(db)
    assert paper_ledger.read_paper_trades(db, campaign)['rows'][0]['result']['tickets'][ticket['id']] == grade


@pytest.mark.parametrize('old_rollback_acl', [False, True], ids=('rollback', 'old-empty-owner-acl'))
def test_restricted_physical_compaction_reclaims_real_pages(db, monkeypatch, capsys, old_rollback_acl):
    from app.collection.current_storage_policy import sql_usage

    db.execute('CREATE EXTENSION pgstattuple')
    db.execute('ALTER TABLE public.odds_archive_stage SET (autovacuum_enabled=false,toast.autovacuum_enabled=false)')
    roles.enable(db)
    admitted = quote()
    with connection(db, roles.COLLECTOR) as collector:
        odds_archive.record(collector, FEED, [admitted])
        exact = staged(collector)
    ledger = db.execute('SELECT version,sha256 FROM public.schema_migration ORDER BY version').fetchall()
    roles.rollback(db)
    if old_rollback_acl:
        # Older rollback revoked the owner before transferring to bootstrap.
        # Re-create the empty owner ACLs already present on those volumes.
        for schema in roles.SCHEMAS:
            namespace = sql.Identifier(schema)
            for kind in ('TABLES', 'SEQUENCES'):
                db.execute(sql.SQL('REVOKE ALL ON ALL {} IN SCHEMA {} FROM prediction_arb')
                           .format(sql.SQL(kind), namespace))
            if schema != 'public':
                db.execute(sql.SQL('REVOKE ALL ON SCHEMA {} FROM prediction_arb').format(namespace))
        assert db.execute("SELECT relacl::text acl FROM pg_class WHERE oid='public.schema_migration'::regclass"
                          ).fetchone()['acl'] == '{}'
    roles.enable(db)
    monkeypatch.setenv('PREDICT_DB_SOCKET', db.info.host)
    monkeypatch.setenv('PREDICT_DB_ROLE', roles.MIGRATOR)
    monkeypatch.setattr(sys, 'argv', ['app.storage', '--database', db.info.dbname, 'migration-status'])
    storage_cli.main()
    assert capsys.readouterr().out == '0\n'
    with connection(db, roles.MIGRATOR) as migrator:
        assert migrator.execute('SELECT version,sha256 FROM public.schema_migration ORDER BY version').fetchall() == ledger
        assert migrator.execute("""SELECT has_schema_privilege('retained','CREATE')
                                  AND has_schema_privilege('pregame_monitor','USAGE') AS access"""
                                ).fetchone()['access']
        assert migrator.execute('SELECT last_value FROM public.acquisition_failure_id').fetchone()
        assert not migrator.execute("SELECT has_function_privilege('public.pgstattuple(text)','EXECUTE') AS allowed"
                                    ).fetchone()['allowed']
    # Same compactable relation and rewrite policy as the hosted command.
    # Disable only the threshold that otherwise requires a gigabyte fixture.
    db.execute('''INSERT INTO public.odds_archive_stage(id,feed,receipt_day,received_at,bytes,body)
        SELECT sha256(convert_to('churn-'||i,'UTF8')),'kalshi','2026-10-01',now(),1,
               jsonb_build_array((SELECT string_agg(md5(i::text||':'||j),'') FROM generate_series(1,96) j))
        FROM generate_series(1,2500) i''')
    db.execute('DELETE FROM public.odds_archive_stage WHERE id<>%s', (exact[0]['id'],))
    assert staged(db) == exact
    before = sql_usage(db)
    monkeypatch.setattr(storage_maintenance, 'PRESSURE_BYTES', 0)
    monkeypatch.setattr(sys, 'argv', ['app.storage', '--database', db.info.dbname, 'maintain'])
    monkeypatch.setenv('PREDICT_DB_ROLE', roles.COLLECTOR)
    with pytest.raises(ValueError, match='storage_maintenance_requires_migrator'):
        storage_cli.main()
    monkeypatch.setenv('PREDICT_DB_ROLE', roles.MIGRATOR)
    storage_cli.main()
    result = json.loads(capsys.readouterr().out)
    archive_rewrite, = [rewrite for rewrite in result['rewrites'] if rewrite['table'] == 'odds_archive_stage']
    reclaimed = archive_rewrite['before_bytes'] - archive_rewrite['after_bytes']
    assert reclaimed >= storage_maintenance.MIN_REUSABLE_BYTES
    assert before - sql_usage(db) >= storage_maintenance.MIN_REUSABLE_BYTES
    assert staged(db) == exact
    assert usage(db) == admitted['bytes']


def test_restricted_pressure_keeps_heartbeat_and_protected_writes(db, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.collection import current_storage_policy as capacity
    from app.collection.current_policy import DEFAULT
    from app.collection.data_runtime import DataRuntime

    roles.enable(db)
    with connection(db, roles.COLLECTOR) as collector:
        measured = capacity.sql_usage(collector)
        # Reproduce the production lead to the shared cap on a small database.
        monkeypatch.setattr(capacity, 'SQL_BYTE_CAP', measured + 100 * capacity.MIB)
        sgo = SimpleNamespace(request_storage_interval=Mock())
        service = SimpleNamespace(runtime_id='restricted-pressure-fixture', dispatch=True, config=DEFAULT,
                                  states={}, workers={'sportsgameodds': sgo}, status=lambda **_: {},
                                  status_accounting=lambda: {}, issue=Mock())
        runtime = DataRuntime(service=service, connector=lambda: connection(db, roles.COLLECTOR))
        runtime.lock_connection = collector
        runtime.paused_sources = {'polymarket_us'}
        runtime.state.write(service, paused_sources=runtime.paused_sources)

        async def observe(heartbeat):
            while True:
                assert not heartbeat.done() and not runtime.stopping.is_set()
                current = await asyncio.to_thread(runtime.state.read)
                pressure = current['status'].get('background_work', {}).get('storage_maintenance')
                if pressure:
                    return current
                await asyncio.sleep(.02)

        async def exercise():
            heartbeat = asyncio.create_task(runtime.heartbeat())
            try:
                before = await asyncio.wait_for(observe(heartbeat), timeout=5)
                assert before['healthy'] and before['dispatch']
                assert before['paused_sources'] == ['polymarket_us']
                assert before['status']['background_work']['storage_maintenance']['reason'] == 'vacuum_requires_migration_role'
                assert not heartbeat.done() and not runtime.stopping.is_set()
                assert not runtime.storage_interval_requested and not runtime.storage_interval

                now = experiment.utc()
                target = now - timedelta(seconds=1)
                campaign = fixture_campaign(db, target)
                db.execute('UPDATE public.paper_first_decision_epoch SET board_active_at=%s', (target,))
                seed_dashboard_wave(PregameFixture(), collector, now, target, discover=False)
                assert collector.execute('SELECT count(*) n FROM public.native_trading_offer').fetchone()['n'] > 0
                assert paper_board.publish(collector) == 1
                decision, = committed_rows(collector, campaign)
                assert decision['state'] == 'trade'
                sgo.request_storage_interval.assert_not_called()
                service.issue.assert_called_once_with('service', 'resource', 'vacuum_requires_migration_role')
            finally:
                runtime.stopping.set()
                await heartbeat
            assert not runtime.failed

        asyncio.run(exercise())


@pytest.mark.parametrize('already_granted', [False, True])
def test_receipt_recovery_upgrade_from_166(db, tmp_path, monkeypatch, already_granted):
    """The release runner only invokes migration when the ledger has a pending version."""
    from app.storage import receipt_audit

    boundary = '166_verified_paper.sql'
    prior = tmp_path / 'migrations'
    prior.mkdir()
    for path in Path(store.__file__).with_name('migrations').glob('*.sql'):
        if path.name <= boundary:
            (prior / path.name).symlink_to(path)
    db.execute('DROP SCHEMA pregame_monitor, pregame_live, pregame_combined, retained, public CASCADE')
    db.execute('CREATE SCHEMA public AUTHORIZATION pg_database_owner')
    with monkeypatch.context() as revision:
        revision.setattr(store, '__file__', str(tmp_path / 'store.py'))
        store.Store(db).migrate()
        roles.enable(db)
    with (connection(db, roles.WEB) as web, connection(db, roles.COLLECTOR) as collector,
          connection(db, roles.MIGRATOR) as migrator):
        if not already_granted:
            migrator.execute('''REVOKE TRUNCATE ON public.receipt_audit_native,
                public.receipt_audit_item, public.receipt_audit_use FROM predict_collector''')
        collector.execute("INSERT INTO public.receipt_audit_use VALUES ('kept', now(), ARRAY['real'])")
        receipt_tables = set(receipt_audit.TABLES)

        def granted():
            return {r['relname'] for r in web.execute("""SELECT relname FROM pg_class
                WHERE relnamespace='public'::regnamespace AND relkind='r'
                  AND has_table_privilege('predict_collector',oid,'TRUNCATE')""")}

        assert granted() == (receipt_tables if already_granted else set())
        assert store.Store(web).pending_migrations() > 0
        # Check the SQL itself before the general role policy could mask a missing grant.
        store.Store(migrator).migrate(through='167_receipt_recovery_grants.sql')
        assert granted() == receipt_tables
        collector.execute("""INSERT INTO receipt_audit_native
            (receipt_id,source,lane,received_at,facts)
            VALUES ('old-batch','kalshi','http_book_batch',now()-interval '1 hour','{}')""")
        roles.migrate(migrator)
        assert store.Store(web).pending_migrations() == 0
        assert granted() == receipt_tables
        assert collector.execute("SELECT revision FROM public.receipt_audit_use").fetchall() == [{'revision': 'kept'}]
        now = collector.execute('SELECT now() AS at').fetchone()['at']
        receipt_audit.record_native(collector, [dict(
            receipt_id='new-batch', source='kalshi', lane='http_book_batch', received_at=now.isoformat())])
        rows = web.execute("""SELECT receipt_id,book_expires_at FROM receipt_audit_native
            ORDER BY receipt_id""").fetchall()
        assert rows == [dict(receipt_id='new-batch', book_expires_at=now + timedelta(minutes=20)),
                        dict(receipt_id='old-batch', book_expires_at=None)]
        receipt_audit.prune(collector, now + timedelta(minutes=21))
        assert web.execute('SELECT receipt_id FROM receipt_audit_native').fetchall() == [{'receipt_id': 'old-batch'}]


def test_reviewer_upgrade_and_worker_fences(db, tmp_path, monkeypatch):
    """An active historical run survives 172. Old admissions cannot enter the reviewer."""
    from app.research import availability_report
    from app.research.workspace import SelectionError
    from app.storage import availability, market_delivery, market_opportunities, paper_configuration
    from app.comparison.paper_rules import DEFAULTS
    from tests.main_first_fixture import publish

    db.execute('DROP SCHEMA pregame_monitor, pregame_live, pregame_combined, retained, public CASCADE')
    db.execute('CREATE SCHEMA public AUTHORIZATION pg_database_owner')
    prior = tmp_path / 'migrations'
    prior.mkdir()
    for path in Path(store.__file__).with_name('migrations').glob('*.sql'):
        if path.name <= '171_market_delivery.sql':
            (prior / path.name).symlink_to(path)
    with monkeypatch.context() as revision:
        revision.setattr(store, '__file__', str(tmp_path / 'store.py'))
        store.Store(db).migrate()
        roles.enable(db)
    publish(db, alternate=False, minutes=120)
    with (connection(db, roles.WEB) as web, connection(db, roles.COLLECTOR) as worker,
          connection(db, roles.MIGRATOR) as migrator):
        with pytest.raises(SelectionError):
            paper_control.command(web, 'enable', None, '0')
        prior = legacy_control(web,'start_markets',None)['run_id']
        market_opportunities.maintain(worker)
        # Both sides of the upgrade can read the class-only evidence.
        market_delivery._gap(worker, prior, datetime.now(timezone.utc), AttributeError(),
                             dict(operation='capture', stage='publish'))
        with web.transaction():
            before = availability_report.read(web,run_id=prior)
            assert 'reviewer' not in before
            assert before['market_opportunities']['frontier']['gap']['context'] is None
        with pytest.raises(RuntimeError):
            with migrator.transaction():
                roles.migrate(migrator)
                raise RuntimeError("interrupt")
        assert not paper_configuration.installed(web)
        roles.migrate(migrator)
        assert str(availability.active_run(worker)['id']) == prior
        with web.transaction():
            after = availability_report.read(web,run_id=prior)
            assert after['market_opportunities']['frontier']['gap'] == before['market_opportunities']['frontier']['gap']
            assert after['settings'] == before['settings'] and after['run']==before['run']
        paper_control.command(web, 'stop', prior)
        edit = paper_configuration.change(web,'apply_rules',prior,'0',dict(DEFAULTS,main_minutes=130))
        rid = paper_control.command(web, 'enable', prior,edit['rule_id'])['run_id']
        market_opportunities.maintain(worker)
        assert worker.execute("SELECT count(*) n FROM availability_observation WHERE run_id=%s",(rid,)).fetchone()['n']==1
        with pytest.raises(psycopg.errors.CheckViolation,match="incompatible reviewer"):
            worker.execute("""INSERT INTO availability_observation
                (run_id,selection_id,episode,venue,revision,original,change_reason,detected_at,deadline)
                SELECT run_id,selection_id,gen_random_uuid(),venue,revision,original-'markets',change_reason,
                detected_at,deadline FROM availability_observation WHERE run_id=%s""",(rid,))
        market_delivery._gap(worker, rid, datetime.now(timezone.utc), AttributeError(),
                             dict(operation='capture', stage='publish'))
        assert web.execute('SELECT context FROM market_delivery_gap WHERE run_id=%s', (rid,)).fetchone()[
            'context']['operation'] == 'capture'
        for actor in (web,worker):
            with pytest.raises(InsufficientPrivilege):
                actor.execute('UPDATE market_delivery_gap SET context=NULL')
            with pytest.raises(InsufficientPrivilege):
                actor.execute("UPDATE paper_rule SET rules='{}'")
            with pytest.raises(InsufficientPrivilege):
                actor.execute("DELETE FROM paper_game_claim")
        paper_control.command(web, 'stop', rid)
        assert not availability.active_run(worker)
