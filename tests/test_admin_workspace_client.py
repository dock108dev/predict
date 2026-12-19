"""Installed Admin controller links and targets work without changing controls."""

from pathlib import Path
import subprocess


def test_admin_controller_preserves_inspection_and_legacy_targets():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "tests/workspace_admin_client.cjs"],
        cwd=root,
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_database_controller_keeps_exact_job_key_for_rows_and_cells():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "tests/admin_database_client.cjs"],
        cwd=root,
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stdout + result.stderr
