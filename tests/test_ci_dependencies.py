"""Cross-check both planners against authored consumer sets and lane requirements."""

from pathlib import Path

import pytest

from tests.ci_support import load

ROOT = Path(__file__).resolve().parents[1]


def targets(planner, path):
    """Inspect what will run, excluding lint inputs and candidate explanations."""
    result = load(planner).plan(ROOT, [path])
    assert not result["fallback"]
    if planner == "fast_checks":
        commands = dict(result["commands"])
        return (
            set(commands["portable"]),
            set(commands["postgres"]),
            set(result["browser"]),
        )
    portable, postgres, browser = set(), set(), set()
    for command in result["commands"]:
        if "scripts/ci/postgres.py" in command:
            for arg in command:
                if arg.startswith("browser_tests/"):
                    browser.add(arg)
                elif arg.startswith("tests/"):
                    postgres.add(arg)
        elif "pytest" in command:
            portable.update(command)
    return portable, postgres, browser


@pytest.mark.parametrize("planner", ["affected", "fast_checks"])
def test_novig_fixture_reaches_direct_and_transitive_consumers(planner):
    portable, sql, browser = targets(planner, "tests/novig_paper_fixture.py")
    # Six SQL modules, one mixed module and two browser journeys import
    # the fixture directly, including imports inside test functions.
    direct_sql = {
        "tests/test_dashboard_focus_sql.py",
        "tests/test_native_trading_sql.py",
        "tests/test_novig_independent_publication_sql.py",
        "tests/test_novig_paper_reset_flow_sql.py",
        "tests/test_paper_first_decision_wave_sql.py",
        "tests/test_paper_price_audit_sql.py",
    }
    mixed = "tests/test_novig_paper_automation.py"
    assert direct_sql <= sql
    assert not direct_sql & portable
    assert mixed in portable
    assert f"--deselect={mixed}::AutomationSQL" in portable
    assert f"{mixed}::AutomationSQL" in sql
    assert {
        "browser_tests/test_novig_paper_week.py",
        "browser_tests/test_sgo_dashboard_delivery.py",
    } <= browser

    # native_book and seed_dashboard_wave are imported back into the
    # fixture. Traverse both cycles to consumers of the exported helpers.
    assert {
        "tests/test_quote_delivery_evidence.py",
        "tests/test_result_scope.py",
    } <= portable
    assert {
        "tests/test_database_roles_sql.py",
        "tests/test_experiment_acquisition_sql.py",
        "tests/test_paper_audit_capacity_sql.py",
        "tests/test_receipt_audit_sql.py",
        "tests/test_result_scope_sql.py",
    } <= sql
    assert {
        "browser_tests/test_dashboard_win_target.py",
        "browser_tests/test_dashboard_workspace_sql.py",
        "browser_tests/test_data_game_snapshot.py",
        "browser_tests/test_paper_campaign_integration.py",
        "browser_tests/test_paper_first_decision_wave.py",
        "browser_tests/test_system_replay.py",
    } <= browser


@pytest.mark.parametrize("planner", ["affected", "fast_checks"])
@pytest.mark.parametrize("module", ["native_trading", "native_trading_dashboard"])
def test_focused_publication_and_market_owners_accumulate(planner, module):
    portable, sql, browser = targets(planner, f"app/storage/{module}.py")
    assert "tests/test_novig_independent_publication.py" in portable
    assert {
        "tests/test_novig_independent_publication_sql.py",
        "tests/test_dashboard_focus_sql.py",
        "tests/test_native_trading_sql.py",
        "tests/test_sgo_delivery_sql.py",
        "tests/test_paper_first_decision_wave_sql.py",
    } <= sql
    assert "browser_tests/test_sgo_dashboard_delivery.py" in browser


def test_docs_only_preserve_the_distinct_local_and_release_baselines():
    paths = ["docs/CI.md"]
    local = load("affected").plan(ROOT, paths)
    assert [command[1:] for command in local["commands"]] == [["scripts/ci/docs.py"]]
    release = load("fast_checks").plan(ROOT, paths)
    commands = dict(release["commands"])
    assert "tests/test_pregame_valuation.py" in commands["portable"]
    assert "postgres" not in commands
    assert not release["browser"]


@pytest.mark.parametrize(
    "path", ["tests/test_deleted.py", "config/ci-retained-resources.json"]
)
def test_unresolved_inputs_broaden_even_alongside_known_changes(path):
    paths = ["app/storage/native_trading.py", path]
    local = load("affected").plan(ROOT, paths)
    assert local["fallback"]
    assert any(path in reason for reason in local["reasons"])
    assert any("scripts/ci/run_checks.py" in cmd for cmd in local["commands"])
    release = load("fast_checks").plan(ROOT, paths)
    assert release["fallback"]
    assert any(path in reason for reason in release["notes"])
    commands = dict(release["commands"])
    assert "tests/test_ci_fast_release.py" in commands["portable"]
    assert "tests/test_database_roles_sql.py" in commands["postgres"]
    assert "browser_tests/test_system_replay.py" in release["browser"]
