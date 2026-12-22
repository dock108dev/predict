"""Reset authority is exact: files and unknown SQL dependencies remain protected."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from app.storage.current_reset import sports_files, protected_files, apply


class ResetBoundaryTests(TestCase):
    def test_only_exact_sports_files_are_disposable(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            expected = [
                '.local/predict-observations/observations.jsonl',
                '.local/predict-observations/observations-000001.jsonl',
                '.local/predict-observations/observations.domains.sqlite3',
                '.local/predict-odds/diagnostics/NFL.json',
            ]
            protected = [
                '.env', '.local/predict-current-config.json',
                '.local/predict-odds/quota.json',
                '.local/predict-odds/independent-balances/proof.json',
                '.local/predict-current/attempt-keep.json',
            ]
            unrelated = ['.local/predict-observations/owner.json',
                         '.local/predict-odds/diagnostics/owner.json']
            for name in expected + protected + unrelated:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('retained')
            self.assertEqual({str(p.relative_to(root)) for p in sports_files(root)}, set(expected))
            self.assertEqual(set(protected_files(root)), set(protected))
            (root / expected[0]).unlink()
            (root / expected[0]).symlink_to(root / '.env')
            from app.storage.current_reset import fingerprint
            with self.assertRaisesRegex(ValueError, 'regular_file'):
                fingerprint(root / expected[0])

    def test_changed_plan_stops_before_any_mutation(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / '.local').mkdir()
            with patch('app.storage.current_reset.require_stopped'), \
                 patch('app.storage.current_reset.plan', return_value={'changed': True}):
                with self.assertRaisesRegex(ValueError, 'reset_plan_changed'):
                    apply(None, {}, root)


def test_novig_operating_marker_is_explicit_and_does_not_grant_dispatch(tmp_path, monkeypatch):
    import pytest
    from app.collection import current_policy as policy
    from app.dashboard.web_runtime import commands_for
    from app.research import novig_paper_automation as automation

    monkeypatch.setattr(policy, 'ROOT', tmp_path)
    monkeypatch.setenv('PREDICT_NOVIG_ONLY', '0')
    policy.load_operating_mode()
    assert len(commands_for([])) == 2
    marker = tmp_path / '.local/novig-ev-only'
    marker.parent.mkdir()
    marker.write_bytes(b'')
    with pytest.raises(ValueError):
        policy.load_operating_mode()
    marker.write_bytes(b'novig-ev-only-v1\n')
    policy.load_operating_mode()
    marker.unlink()
    assert policy.novig_only()
    assert not policy.live_enabled({'live_enabled': True})
    assert [cmd[2] for cmd in commands_for([])] == ['app.dashboard.opportunity_board']
    assert automation.tick(connector=None, adapter_factory=None) is False
    with pytest.raises(ValueError, match='stopped'):
        automation.change_control(None, 'activate')


def test_only_operating_tasks_can_restart_in_read_only_mode(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, Mock
    from app.collection import data_runtime, public_fee_refresh

    async def exercise():
        runtime = Mock(failed=False, storage_interval=False)
        runtime.paper_health = {'decisions': {}, 'grading': {}}
        runtime.stopping = asyncio.Event()
        runtime.stopping.set()
        runtime.start = AsyncMock()
        runtime.close = AsyncMock()
        monkeypatch.setenv('PREDICT_NOVIG_ONLY', '1')
        monkeypatch.setattr(data_runtime, 'DataRuntime', Mock(return_value=runtime))
        monkeypatch.setattr(asyncio.get_running_loop(), 'add_signal_handler', Mock())
        for name in ('supervise_paper_results', 'observe_paper'):
            monkeypatch.setattr(data_runtime, name, Mock(side_effect=AssertionError(name)))
        monkeypatch.setattr(public_fee_refresh, 'run', AsyncMock())
        assert await data_runtime.run() == (0, False)
        assert all(s['state'] == 'stopped' for s in runtime.paper_health.values())
        runtime.close.assert_awaited_once()

    asyncio.run(exercise())


def test_direct_entry_points_respect_shared_marker(tmp_path, monkeypatch):
    import sys
    import pytest
    from app.collection import current_policy
    from app.research import novig_paper_automation, paper_result_worker
    from app.dashboard import opportunity_board

    monkeypatch.setattr(current_policy, 'ROOT', tmp_path)
    marker = tmp_path / '.local/novig-ev-only'
    marker.parent.mkdir()
    marker.write_bytes(b'novig-ev-only-v1\n')
    monkeypatch.setattr(sys, 'argv', ['opportunity_board', '--help'])
    for worker in (novig_paper_automation, paper_result_worker, opportunity_board):
        monkeypatch.setenv('PREDICT_NOVIG_ONLY', '0')
        if worker is opportunity_board:
            with pytest.raises(SystemExit):
                worker.main()
        else:
            monkeypatch.setattr(worker, 'Event', lambda: pytest.fail('worker started'))
            worker.main()
        assert current_policy.novig_only()
