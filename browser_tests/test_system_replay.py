"""Routine process-level entry point for the signed-in system replay."""

import asyncio
import os
from pathlib import Path
import subprocess

import pytest

from tests.system_replay.fixture import write_json
from tests.system_replay.process import process_backend
from tests.system_replay.pregame_occurrence import replay_incident_games
from tests.system_replay.scenario import run_scenario


def test_sgo_source_to_screen(tmp_path):
    if not os.environ.get("PREDICT_CI_REPORT_ROOT"):
        pytest.skip(
            "Run this system case through scripts/ci/postgres.py (disposable PG16)"
        )
    profile = os.environ.get("PREDICT_SYSTEM_REPLAY_PROFILE", "ordinary")
    revision = (
        os.environ.get("PREDICT_SYSTEM_REPLAY_REVISION")
        or os.environ.get("GITHUB_SHA")
        or subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    )
    report_dir = Path(
        os.environ.get("PREDICT_SYSTEM_REPLAY_REPORT_DIR")
        or os.environ.get("PREDICT_CI_REPORT_ROOT")
        or tmp_path
    )
    report_dir.mkdir(parents=True, exist_ok=True)
    report_file = report_dir / "system-replay.json"

    async def run():
        write_json(
            report_file,
            dict(
                schema="system-replay-1",
                revision=revision,
                profile=profile,
                status="FAIL",
                stage="process_startup",
                samples=[],
            ),
        )
        async with process_backend(report_dir) as backend:
            await run_scenario(
                backend=backend,
                report_dir=report_dir,
                profile=profile,
                revision=revision,
            )
            await replay_incident_games(backend, report_dir)

    asyncio.run(run())
