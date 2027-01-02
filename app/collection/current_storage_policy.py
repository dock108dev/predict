"""Disk allowances for ordinary Predict collection.

These are disk allowances, separate from the unchanged runtime memory guard.
The free-space floor protects the host filesystem without reserving the entire
journal allowance up front. No helper deletes observations or modifies SQL.
"""
from decimal import Decimal
import os
from pathlib import Path
import shutil

from .odds_http import BudgetStop


VERSION = 'predict-local-storage-1'
MIB = 1024 * 1024
GIB = 1024 * MIB
JOURNAL_SEGMENT_BYTE_CAP = 256 * MIB
JOURNAL_BYTE_CAP = 8 * GIB
JOURNAL_RECORD_BYTE_CAP = 8 * MIB
LOCAL_SQL_BYTE_CAP = 2 * GIB


def database_byte_cap(gib):
    if gib == '4.75':
        return 4 * GIB + 3 * GIB // 4
    if gib == '4.5':
        return 4 * GIB + GIB // 2
    if gib not in ('2', '3', '4', '16', '80'):
        raise ValueError('PREDICT_DATABASE_CAP_GIB must be 2, 3, 4, 4.5, 4.75, 16, or 80')
    return int(gib) * GIB


SQL_BYTE_CAP = database_byte_cap(os.environ.get('PREDICT_DATABASE_CAP_GIB', '2'))
# The hosted profile sizes all three guards together. Snapshot bytes are
# logical JSON bytes inside the physical board pool, never a third pool.
BOARD_SQL_BYTE_CAP = 8 * GIB if SQL_BYTE_CAP >= 16 * GIB else 512 * MIB
BOARD_SNAPSHOT_BYTE_CAP = 4 * GIB if SQL_BYTE_CAP >= 16 * GIB else 384 * MIB
# These relations are the collector-owned serving state and its short-lived
# exact revisions. Protected captures and saved research use the shared cap.
BOARD_TABLES = (
    'native_trading_offer', 'native_trading_snapshot', 'native_trading_book_summary',
    'native_trading_sgo_game', 'native_trading_reference_pending',
)
FREE_DISK_BYTE_FLOOR = GIB
WRITER_TABLES = ('data_runtime', 'data_runtime_command', 'comparison_publication',
                 'acquisition_receipt', 'native_book_revision', 'native_ladder_revision',
                 'sgo_event_evidence', 'sgo_quote_revision', 'delivery_clock')
WRITER_SEQUENCES = ('acquisition_failure_id',)


def writer_subset_usage(db):
    """Read current heap/index/TOAST/history and owned sequence backing pages."""
    row = db.execute(
        "SELECT sum(bytes) AS n FROM ("
        "SELECT pg_total_relation_size(format('%%I.%%I',schemaname,tablename)) AS bytes "
        "FROM pg_tables WHERE schemaname='public' AND (left(tablename,8)='current_' OR tablename=ANY(%s)) "
        "UNION ALL SELECT pg_relation_size(c.oid) AS bytes FROM pg_class c "
        "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' "
        "AND c.relkind='S' AND (left(c.relname,8)='current_' OR c.relname=ANY(%s))) owned",
        (list(WRITER_TABLES), list(WRITER_SEQUENCES)),
    ).fetchone()
    value = row['n']
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        raise ValueError('current_database_storage_usage')
    if isinstance(value, Decimal) and not value.is_finite():
        raise ValueError('current_database_storage_usage')
    if value < 0 or int(value) != value:
        raise ValueError('current_database_storage_usage')
    return int(value)


def disk_capacity(path, append_bytes=0):
    """Measure the same filesystem and reserve used by the write guard.

    New observation directories use the nearest existing ancestor. A check is
    advisory against external disk writers; the actual write can still fail and
    its owner must preserve/retain that failure through the existing path.
    """
    if isinstance(append_bytes, bool) or not isinstance(append_bytes, int) or append_bytes < 0:
        raise ValueError('current_observation_write_size')
    directory = Path(path)
    while not directory.exists():
        directory = directory.parent
    free = shutil.disk_usage(directory).free
    required = FREE_DISK_BYTE_FLOOR + append_bytes
    return dict(free_bytes=free, floor_bytes=FREE_DISK_BYTE_FLOOR,
                append_bytes=append_bytes, required_bytes=required,
                available=free >= required)


def require_disk_space(path, append_bytes=0):
    """Refuse a write that would consume the final GiB on its filesystem."""
    if not disk_capacity(path, append_bytes)['available']:
        raise BudgetStop('current_observation_disk_free_floor')


def _validate_usage(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError('current_database_storage_usage')
    return value


_BOARD_SIZE = """(SELECT COALESCE(sum(pg_total_relation_size(c.oid)),0)::bigint
    FROM pg_class c JOIN pg_namespace ns ON ns.oid=c.relnamespace
    WHERE ns.nspname='public' AND c.relname=ANY(%s) AND c.relkind='r')"""


def board_sql_usage(db):
    """Measure board heap, indexes and TOAST against its own allocation."""
    return _validate_usage(db.execute(f'SELECT {_BOARD_SIZE} n', (list(BOARD_TABLES),)).fetchone()['n'])


def _read_usage(db):
    return db.execute(
        f'SELECT greatest(0,pg_database_size(current_database()) - {_BOARD_SIZE}) n',
        (list(BOARD_TABLES),),
    )


def sql_usage(db):
    """Physical bytes charged to collection and retained evidence outside the board pool."""
    return _validate_usage(_read_usage(db).fetchone()['n'])


def sql_runway_bytes(size):
    return size * 3 + 8 * MIB


def require_sql_runway(db, size):
    """Check physical growth, including indexes and transient allocation."""
    _require_space(sql_usage(db), size)


def prepare_sql_append(db, encode, *, reserve):
    """Overlap a fresh physical measurement with CPU-only payload encoding.

    No writes or other SQL may intervene. Measure the actual encoded bytes
    and check both limits before returning anything to the writer.
    """
    with db.pipeline():
        usage = _read_usage(db)
        payload = encode()
    _require_space(_validate_usage(usage.fetchone()['n']), len(payload) + reserve)
    return payload


def _require_space(used, size):
    from app.storage.store import ROOT

    if used + sql_runway_bytes(size) > SQL_BYTE_CAP:
        raise ValueError("research_sql_runway")
    require_disk_space(ROOT / ".local/postgres", append_bytes=size * 3)


def database_sql_usage(db):
    """Total PostgreSQL footprint for the combined process safety guard."""
    return _validate_usage(db.execute('SELECT pg_database_size(current_database()) n').fetchone()['n'])


def sql_allocation_usage(db):
    """Measure both allocations from the same sample used for the process guard."""
    row = db.execute(
        f'SELECT pg_database_size(current_database()) database_bytes, {_BOARD_SIZE} board_bytes',
        (list(BOARD_TABLES),),
    ).fetchone()
    database_bytes = _validate_usage(row['database_bytes'])
    board_bytes = _validate_usage(row['board_bytes'])
    return database_bytes, max(0, database_bytes - board_bytes), board_bytes
