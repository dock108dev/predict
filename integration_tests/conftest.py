"""Keep integration database setup on the disposable PostgreSQL harness."""

import os
from pathlib import Path

import pytest

from app.storage import store


def pytest_collection_modifyitems(items):
    root = store.ROOT
    socket = str(root / '.local/pgsocket')
    if (root.parent == Path('/tmp') and root.name.startswith('predict-pg-')
            and os.environ.get('PREDICT_CI_ISOLATED_ROOT')
            and os.environ.get('PREDICT_DB_SOCKET') == os.environ.get('DA_TEST_PGSOCKET') == socket):
        return

    directory = Path(__file__).resolve().parent
    skip = pytest.mark.skip(reason='Run through scripts/ci/postgres.py with a disposable cluster')
    # Mark before pytest can enter a unittest setUpClass that opens a database.
    for item in items:
        if item.path.is_relative_to(directory):
            item.add_marker(skip)
