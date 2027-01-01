"""Migration and logical restore on the disposable PostgreSQL runner."""

from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import subprocess
from threading import Barrier
import time
from uuid import uuid4

from psycopg import sql
import pytest

from app.storage import store


BEFORE_QUOTE_REPAIR = '094_desk_recent_inputs.sql'


@pytest.fixture
def disposable_socket():
    socket = store.ROOT / '.local/pgsocket'
    if not (os.environ.get('PREDICT_CI_ISOLATED_ROOT')
            and os.environ.get('PREDICT_DB_SOCKET') == str(socket)
            and os.environ.get('DA_TEST_PGSOCKET') == str(socket)
            and store.ROOT.name.startswith('predict-pg-')):
        pytest.skip('Run through scripts/ci/postgres.py with a disposable cluster')
    return socket


@contextmanager
def empty_database():
    name = 'prediction_arb_test_migration_' + uuid4().hex[:12]
    identifier = sql.Identifier(name)
    with store.connect() as db:
        db.execute(sql.SQL('CREATE DATABASE {}').format(identifier))
    try:
        yield name
    finally:
        with store.connect() as db:
            db.execute(sql.SQL('DROP DATABASE {}').format(identifier))


def ledger(db):
    return db.execute('SELECT * FROM public.schema_migration ORDER BY version').fetchall()


def packaged_ledger():
    migrations = Path(store.__file__).with_name('migrations')
    return [dict(version=path.name, sha256=sha256(path.read_bytes()).hexdigest())
            for path in sorted(migrations.glob('*.sql'))]


def test_concurrent_fresh_migrations_share_the_committed_history(disposable_socket):
    with empty_database() as name:
        start = Barrier(2, timeout=5)

        def migrate():
            with store.connect(name) as db:
                start.wait()
                store.Store(db).migrate()
                return ledger(db)

        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(migrate), pool.submit(migrate)]
            first, second = (call.result() for call in calls)
        assert first == second == packaged_ledger()


def test_migration_waits_for_advisory_lock_past_ordinary_lock_budget(disposable_socket):
    with empty_database() as name, ThreadPoolExecutor(max_workers=1) as pool, store.connect(name) as owner:
        started = Future()

        def migrate():
            with store.connect(name) as db:
                db.execute("SET lock_timeout = '250ms'")
                started.set_result(db.info.backend_pid)
                store.Store(db).migrate()
                return ledger(db), db.execute('SHOW lock_timeout').fetchone()['lock_timeout']

        with owner.transaction():
            owner.execute('SELECT pg_advisory_xact_lock(120012)')
            waiting = pool.submit(migrate)
            pid = started.result(timeout=5)
            deadline = time.monotonic() + 5
            while not owner.execute(
                "SELECT 1 FROM pg_locks WHERE pid=%s AND locktype='advisory' AND NOT granted", (pid,)
            ).fetchone():
                if waiting.done():
                    waiting.result()
                assert time.monotonic() < deadline, 'Migration did not wait on the advisory lock'
                time.sleep(0.01)
            owner.execute('SELECT pg_sleep(0.5)')

        applied, lock_timeout = waiting.result(timeout=30)
        assert applied == packaged_ledger()
        assert lock_timeout == '250ms'


def test_refuses_a_gapped_or_newer_ledger_before_pending_migrations(disposable_socket):
    with empty_database() as name, store.connect(name) as db:
        schema = store.Store(db)
        schema.migrate(through=BEFORE_QUOTE_REPAIR)
        original = ledger(db)
        with db.transaction(force_rollback=True):
            future = '999_fixture_future.sql'
            db.execute('INSERT INTO public.schema_migration VALUES (%s,%s)', (future, 'x'))
            with pytest.raises(ValueError, match=f'outside the packaged history: {future}'):
                schema.migrate()
            assert [row['version'] for row in ledger(db)] == [
                *(row['version'] for row in original), future,
            ]
        with db.transaction(force_rollback=True):
            db.execute("DELETE FROM public.schema_migration WHERE version='001_capture.sql'")
            with pytest.raises(ValueError, match='outside the packaged history: 002_unknown_structural.sql'):
                schema.migrate()
            assert ledger(db) == original[1:]
        with db.transaction(force_rollback=True):
            db.execute('UPDATE public.schema_migration SET sha256=%s WHERE version=%s',
                       ('x', BEFORE_QUOTE_REPAIR))
            with pytest.raises(ValueError, match='applied migration changed: 094_desk_recent_inputs.sql'):
                schema.migrate()
            assert ledger(db)[-1]['version'] == BEFORE_QUOTE_REPAIR
        schema.migrate()
        upgraded = ledger(db)
        assert upgraded[:len(original)] == original
        assert len(upgraded) > len(original)
        assert upgraded == packaged_ledger()


def test_restore_before_upgrade_preserves_retained_evidence_and_pauses(disposable_socket, tmp_path):
    with empty_database() as original, empty_database() as recovered:
        def authoritative_rows(db):
            return (
                db.execute('SELECT global_stopped,paused_sources FROM data_runtime').fetchone(),
                db.execute('SELECT * FROM retained.capture_session').fetchone(),
            )

        with store.connect(original) as db:
            schema = store.Store(db)
            schema.migrate(through=BEFORE_QUOTE_REPAIR)
            prior_ledger = ledger(db)
            db.execute('''INSERT INTO data_runtime
                (runtime_id,owner_pid,started_at,heartbeat_at,state,config,source_status,
                 dispatch,status,fingerprint,paused_sources,global_stopped)
                 VALUES ('fixture',1,now(),now(),'stopped','{}','{}',false,'{}',
                         'fixture','["kalshi"]',true)''')
            db.execute('''INSERT INTO retained.capture_session
                (id,environment,evidence_class,started_at,ended_at,state,config,provenance)
                VALUES ('fixture','synthetic','synthetic',now(),now(),'complete','{}','fixture')''')
            prior_rows = authoritative_rows(db)
            dump = tmp_path / 'before-upgrade.dump'
            target = ['-h', str(disposable_socket), '-p', '55432', '-U', 'prediction_arb']
            subprocess.run(['pg_dump', *target, '-Fc', '-f', str(dump), original],
                           check=True, timeout=30)
            schema.migrate()
            assert authoritative_rows(db) == prior_rows
            upgraded_ledger = ledger(db)

        subprocess.run(['pg_restore', *target, '--exit-on-error', '--single-transaction',
                        '-d', recovered, str(dump)], check=True, timeout=30)
        with store.connect(recovered) as db:
            assert authoritative_rows(db) == prior_rows
            assert ledger(db) == prior_ledger
            store.Store(db).migrate()
            assert ledger(db) == upgraded_ledger
            assert authoritative_rows(db) == prior_rows


def test_delivery_upgrade_preserves_controls_and_recovers_without_replaying_writes(
    disposable_socket, tmp_path, monkeypatch
):
    """Replay the actual 172 -> 173 transition, then a two-file candidate."""
    from psycopg.errors import LockNotAvailable
    import shutil

    with empty_database() as original, empty_database() as recovered, store.connect(original) as db:
        schema = store.Store(db)
        schema.migrate(through='172_paper_reviewer.sql')
        db.execute("""INSERT INTO data_runtime
            (runtime_id,owner_pid,started_at,heartbeat_at,state,config,source_status,
             dispatch,status,fingerprint,paused_sources,global_stopped)
             VALUES ('fixture',1,now(),now(),'stopped','{}','{}',false,'{}',
                     'fixture','["kalshi"]',true)""")
        db.execute("INSERT INTO paper_rule(rules) VALUES ('{\"limit\": 7}')")
        before = ledger(db)
        target = ['-h', str(disposable_socket), '-p', '55432', '-U', 'prediction_arb']
        # Exercise the release backup and its read-through before restoring it below.
        # Replace only Compose transport and the container's socket/database.
        (tmp_path / 'backups').mkdir()
        release = Path(__file__).resolve().parents[1] / 'deploy/release.sh'
        subprocess.run(['bash', '-c', r"""
            source "$1"
            socket=$2 database=$3
            compose() {
                [[ $1 == exec && $2 == -T && $3 == db && $4 == timeout ]] || return 1
                shift 5
                case "$1" in
                    pg_dump) "$@" -h "$socket" -d "$database" ;;
                    pg_restore) "$@" ;;
                    *) return 1 ;;
                esac
            }
            publish_migration_backup
        """, 'backup', release, disposable_socket, original], cwd=tmp_path, check=True, timeout=30)
        dump, = (tmp_path / 'backups').glob('before-migration.*.dump')
        with store.connect(original) as busy, busy.transaction():
            busy.execute('LOCK TABLE market_delivery_gap IN ACCESS SHARE MODE')
            db.execute("SET lock_timeout='100ms'")
            with pytest.raises(LockNotAvailable):
                schema.migrate(through='173_delivery_context.sql')
            assert ledger(db) == before
        with db.transaction(force_rollback=True):
            schema.migrate(through='173_delivery_context.sql')
            db.execute('SELECT context FROM market_delivery_gap')
        assert ledger(db) == before
        schema.migrate(through='173_delivery_context.sql')
        db.execute('SELECT context FROM market_delivery_gap')
        db.execute("INSERT INTO paper_rule(prior_id,rules) SELECT id,'{\"limit\": 8}' FROM paper_rule")
        # Reopen after a lost acknowledgement. The prior image must refuse
        # the newer ledger even though the new column is nullable.
        packaged = Path(store.__file__).with_name('migrations')
        fixture = tmp_path / 'migrations'
        shutil.copytree(packaged, fixture)
        with monkeypatch.context() as local:
            local.setattr(store, '__file__', str(tmp_path / 'store.py'))
            for path in fixture.glob('*.sql'):
                if path.name > '172_paper_reviewer.sql':
                    path.unlink()
            with pytest.raises(ValueError, match='outside the packaged history'):
                schema.require_current_schema()
            shutil.copy(packaged / '173_delivery_context.sql', fixture)
            (fixture / '174_extra.sql').write_text('CREATE TABLE upgrade_marker (id int PRIMARY KEY)')
            (fixture / '175_extra.sql').write_text('INSERT INTO upgrade_marker VALUES (1)')
            with store.connect(original) as reopened:
                next_release = store.Store(reopened)
                assert next_release.pending_migrations() == 2
                next_release.migrate()
                next_release.migrate()
                assert ledger(reopened) == packaged_ledger()
                assert reopened.execute('SELECT * FROM upgrade_marker').fetchall() == [{'id': 1}]
        subprocess.run(['pg_restore', *target, '--single-transaction', '--exit-on-error',
                        '-d', recovered, dump], check=True, timeout=30)
        with store.connect(recovered) as restored:
            assert ledger(restored) == before
            for connection, limits in ((restored, [7]), (db, [7, 8])):
                assert connection.execute('SELECT global_stopped, paused_sources FROM data_runtime').fetchone() == {
                    'global_stopped': True, 'paused_sources': ['kalshi']}
                assert [r['rules']['limit'] for r in connection.execute('SELECT rules FROM paper_rule ORDER BY id')] == limits
