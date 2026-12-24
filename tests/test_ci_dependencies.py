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
    # Representative direct consumers include imports inside test functions.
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


@pytest.mark.parametrize("planner", ["affected", "fast_checks"])
@pytest.mark.parametrize(
    "source",
    [
        "dashboard/dashboard_worktable",
        "dashboard/market_history",
        "storage/sgo_last_seen",
    ],
)
def test_market_publication_reaches_both_readers_and_open_details(planner, source):
    _, sql, browser = targets(planner, f"app/{source}.py")
    assert {
        "tests/test_dashboard_focus_sql.py",
        "tests/test_sgo_last_seen_sql.py",
    } <= sql
    assert {
        "browser_tests/test_dashboard_workspace_sql.py",
        "browser_tests/test_sgo_dashboard_delivery.py",
    } <= browser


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


@pytest.mark.parametrize("planner", ["affected", "fast_checks"])
def test_clients_generated_sources_and_visible_offers_have_owners(planner):
    def commands(path):
        result = load(planner).plan(ROOT, [path])
        return (
            list(dict(result["commands"]).values())
            if planner == "fast_checks"
            else result["commands"]
        )

    for path in (
        "app/dashboard/visible_offers.py",
        "app/storage/native_trading_views.py",
    ):
        assert any("tests/test_visible_offers.py" in cmd for cmd in commands(path))
    views = commands("app/storage/native_trading_views.py")
    assert any("tests/test_sgo_reference_turns.py" in cmd for cmd in views)
    assert any("tests/test_sgo_delivery_sql.py" in cmd for cmd in views)
    for path in ("tests/ev07_dom.cjs", "tests/data_workspace_client.cjs"):
        assert any(
            "tests/test_data_workspace_client.py" in cmd for cmd in commands(path)
        )
    for path in (
        "app/storage/pregame_ranking.py",
        "app/dashboard/appearance_policy.py",
        "tests/availability_client_fixture.py",
        "tests/shared_current_client_fixture.py",
        "tests/fee_fixture.py",
        "tests/test_f07_desk_ui.cjs",
    ):
        assert any("scripts/ci/clients.py" in cmd for cmd in commands(path)), path


def test_nested_relative_helper_reaches_both_pytest_naming_conventions(tmp_path):
    folder = tmp_path / "tests/sub"
    folder.mkdir(parents=True)
    (folder / "tools.py").write_text("VALUE = 3")
    (folder / "chain.py").write_text("from . import tools")
    expected = {"tests/sub/test_read.py", "tests/sub/price_test.py"}
    for path in expected:
        (tmp_path / path).write_text("from .chain import tools")
    tool = load("selection")
    trace = tool.fixture_report(tmp_path, "tests/sub/tools.py")
    assert trace["direct_importers"] == ["tests/sub/chain.py"]
    assert trace["test_modules"] == sorted(expected)
    assert trace["uncertainties"] == []
    assert tool.fixture_report(tmp_path, "tests/sub/unknown.py")["uncertainties"]
    assert tool.helper_consumers(tmp_path, ["tests/sub/tools.py"]) == (
        expected,
        [],
    )


def test_empty_client_or_nonzero_exit_cannot_claim_success(tmp_path, monkeypatch):
    import json

    clients = load("clients")
    monkeypatch.setattr(clients, "inventory", lambda: ["authored"])
    report = tmp_path / "clients.json"
    log = tmp_path / "authored.log"
    for code, text in (
        (0, "0 passed, 0 executed"),
        (12, "PASS"),
        (0, "not a passing assertion"),
    ):
        log.write_text(text)
        report.write_text(
            json.dumps([dict(name="authored", status="PASS", exit_code=code)])
        )
        with pytest.raises(ValueError):
            clients.validate_results(report)


def test_a_resolved_consumer_cannot_hide_an_unowned_cycle(tmp_path):
    (tmp_path / "tests").mkdir()
    for module, source in {
        "first": "from tests import second",
        "second": "from tests import first",
        "prices": "ASK = 1",
        "test_price": "from tests.prices import ASK",
    }.items():
        (tmp_path / "tests" / (module + ".py")).write_text(source)
    consumers, errors = load("selection").helper_consumers(
        tmp_path, ["tests/first.py", "tests/prices.py"]
    )
    assert consumers == {"tests/test_price.py"}
    assert any("tests/first.py" in error for error in errors)


@pytest.mark.parametrize(
    "path", ["app/dashboard/workspace_routes.py", "docs/engineering/new.md"]
)
def test_guide_validation_follows_either_end_of_a_link(path):
    local = load("affected").plan(ROOT, [path])
    focused = load("fast_checks").plan(ROOT, [path])
    assert [c[1:] for c in local["commands"]].count(["scripts/ci/docs.py"]) == 1
    assert dict(focused["commands"])["docs"][1:] == ["scripts/ci/docs.py"]
