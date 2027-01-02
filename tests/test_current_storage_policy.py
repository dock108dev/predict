"""Local policy controls; no installed journal, database or provider access."""
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

from app.collection.current_storage_policy import (
    FREE_DISK_BYTE_FLOOR, GIB, JOURNAL_BYTE_CAP, JOURNAL_RECORD_BYTE_CAP,
    JOURNAL_SEGMENT_BYTE_CAP, LOCAL_SQL_BYTE_CAP, MIB, SQL_BYTE_CAP,
    BOARD_TABLES, board_sql_usage, database_byte_cap, database_sql_usage, require_disk_space,
    sql_usage, writer_subset_usage,
)
from app.collection.odds_http import BudgetStop


class Policy(unittest.TestCase):
    def test_approved_disk_allowances_are_separate(self):
        self.assertEqual(JOURNAL_SEGMENT_BYTE_CAP, 256 * MIB)
        self.assertEqual(JOURNAL_RECORD_BYTE_CAP, 8 * MIB)
        self.assertEqual(JOURNAL_BYTE_CAP, 8 * GIB)
        self.assertEqual(LOCAL_SQL_BYTE_CAP, 2 * GIB)

    def test_database_ceiling_requires_a_supported_gib_value(self):
        for gib in (2, 3, 4, 16, 80):
            self.assertEqual(database_byte_cap(str(gib)), gib * GIB)
        self.assertEqual(database_byte_cap('4.5'), 4 * GIB + GIB // 2)
        self.assertEqual(database_byte_cap('4.75'), 4 * GIB + 3 * GIB // 4)
        for invalid in ('', '1', '4.1', '5', 'unlimited'):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'PREDICT_DATABASE_CAP_GIB'):
                database_byte_cap(invalid)

    def database(self, value):
        database = Mock()
        database.execute.return_value.fetchone.return_value = {'n': value}
        return database

    def test_sql_usage_reads_current_and_latest_public_table_storage(self):
        database = self.database(Decimal('2147483648'))
        self.assertEqual(writer_subset_usage(database), 2 * GIB)
        query = database.execute.call_args.args[0]
        self.assertIn("schemaname='public'", query)
        self.assertIn("left(tablename,8)='current_'", query)
        self.assertIn('pg_total_relation_size', query)
        self.assertIn("format('%%I.%%I'", query)
        self.assertEqual(database.execute.call_args.args[1],
                         (['data_runtime', 'data_runtime_command', 'comparison_publication',
                           'acquisition_receipt', 'native_book_revision', 'native_ladder_revision',
                           'sgo_event_evidence', 'sgo_quote_revision', 'delivery_clock'], ['acquisition_failure_id']))
        database.execute.assert_called_once()

    def test_writer_guard_accounts_for_board_relations_separately(self):
        database = self.database(SQL_BYTE_CAP)
        self.assertEqual(sql_usage(database), SQL_BYTE_CAP)
        self.assertIn('pg_database_size(current_database())', database.execute.call_args.args[0])
        self.assertIn(' - (SELECT COALESCE(sum(pg_total_relation_size(c.oid))', database.execute.call_args.args[0])
        self.assertEqual(database.execute.call_args.args[1], (list(BOARD_TABLES),))
        self.assertEqual(board_sql_usage(database), SQL_BYTE_CAP)
        self.assertNotIn('pg_database_size', database.execute.call_args.args[0])
        self.assertEqual(database_sql_usage(database), SQL_BYTE_CAP)

    def test_empty_sql_sum_is_zero(self):
        self.assertEqual(writer_subset_usage(self.database(None)), 0)

    def test_sql_usage_refuses_invalid_accounting(self):
        for value in (True, -1, Decimal('.5'), Decimal('NaN'), Decimal('Infinity'), '123', 12.0):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'current_database_storage_usage'):
                sql_usage(self.database(value))

    def test_disk_floor_includes_only_prospective_write(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch('app.collection.current_storage_policy.shutil.disk_usage', return_value=SimpleNamespace(free=FREE_DISK_BYTE_FLOOR + 123)):
                require_disk_space(folder, 123)
                with self.assertRaisesRegex(BudgetStop, 'current_observation_disk_free_floor'):
                    require_disk_space(folder, 124)

    def test_missing_directory_uses_existing_ancestor_without_creating_it(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder) / 'future' / 'observations'
            with patch('app.collection.current_storage_policy.shutil.disk_usage', return_value=SimpleNamespace(free=2 * GIB)) as disk:
                require_disk_space(directory, JOURNAL_RECORD_BYTE_CAP)
                disk.assert_called_once_with(Path(folder))
            self.assertFalse(directory.exists())

    def test_invalid_write_size_never_reads_disk(self):
        with patch('app.collection.current_storage_policy.shutil.disk_usage') as disk:
            for value in (True, -1, 0.5, '1'):
                with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'current_observation_write_size'):
                    require_disk_space('.', value)
            disk.assert_not_called()


if __name__ == '__main__':
    unittest.main()
