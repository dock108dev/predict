"""Conservative local subsystem selection; no prediction or result cache.

Unknown inputs broaden to all registered behavior lanes. Required CI is unchanged.
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from required_evidence import verify_selected_report
from sql_schedule import registered_shards
from selection import (
    client_consumers,
    client_input,
    CLIENT_WRAPPERS,
    is_test_module,
    helper_consumers,
    mixed_nodes,
    portable_exclusions,
    portable_suites,
    sql_module,
    TEST_ROOTS,
)
from lane_targets import (
    DA_SEPARATION_SQL,
    REGISTERED_SQL,
    BROWSER_SETUP,
    CURRENT_MARKET_SOURCES,
    CURRENT_MARKET_SQL,
    DASHBOARD_FOCUS_SQL,
    DASHBOARD_WORKSPACE_JOURNEYS,
    DASHBOARD_WORKSPACE_SUPPORT,
    SGO_EXPERIMENT_SQL,
    SGO_MONITOR_SQL,
    SQL_BROWSER,
    SYSTEM_REPLAY_BROWSER,
    backend_targets,
    native_dashboard_path,
    system_replay_support_path,
    workspace_browser,
    required_browser_targets,
)

ROOT = Path(__file__).resolve().parents[2]
SQL = [
    "tests/test_current_pregame_sql.py",
    "tests/test_pregame_cohorts_sql.py",
    "tests/test_activity_mode_sql.py",
    "tests/test_pregame_board_views_sql.py",
    "tests/test_bet_journal_monitor_sql.py",
    "tests/test_fee_pricing_sql.py",
    "tests/test_sgo_line_presence_sql.py",
    "tests/test_sgo_current_rows_sql.py",
    "tests/test_sgo_native_catalog_sql.py",
    "tests/test_broad_native_matrix_sql.py",
]
SGO_SQL = [
    SGO_EXPERIMENT_SQL,
    SGO_MONITOR_SQL,
    "tests/test_sgo_delivery_sql.py",
    "tests/test_sgo_last_seen_sql.py",
    "tests/test_sportsgameodds_ingress_sql.py",
    "tests/test_sportsgameodds_reference_sql.py",
]
WORKSPACE_SQL = [
    "tests/test_data_workspace_sql.py",
    "tests/test_fee_mode_sql.py",
    "tests/test_mens_d1_coverage_sql.py",
    "tests/test_paper_campaign_archive_sql.py",
    "tests/test_paper_campaigns_sql.py",
    "tests/test_paper_experiments_sql.py",
    "tests/test_result_scope_sql.py",
    "tests/test_paper_price_audit_sql.py",
]
BOARD_BROWSER = [
    "browser_tests/test_pregame_current.py",
    "browser_tests/test_pregame_games_arbs.py",
    "browser_tests/test_bet_journal.py",
    "browser_tests/test_journal_opportunity_log.py",
    "browser_tests/test_pregame_price_formats.py",
    "browser_tests/test_prism.py",
]


def changes(root, base=None):
    """HEAD plus index/worktree/untracked; an optional merge base adds branch work."""

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root)

    comparison = git("merge-base", base, "HEAD").decode().strip() if base else "HEAD"
    # Read the index and checkout independently: one layer can undo the
    # other, hiding a staged edit from a straight base-to-worktree diff.
    diff = ("diff", "--name-only", "--no-renames", "-z")
    committed = git(*diff, comparison, "HEAD", "--") if base else b""
    staged = git(*diff, "--cached", "HEAD", "--")
    working = git(*diff, "--")
    untracked = git("ls-files", "--others", "--exclude-standard", "-z")
    return comparison, sorted(
        set(
            os.fsdecode(p)
            for p in (committed + staged + working + untracked).split(b"\0")
            if p
        )
    )


def plan(root, paths, *, full=False):
    by_name = portable_suites(root)
    portable = {path for tests in by_name.values() for path in tests}
    policy = json.loads((root / "scripts/ci/python-policy.json").read_text())
    unit, sql, browser, reasons = set(), set(), set(), []
    docs = False
    broad = full
    consumers, uncertainties = helper_consumers(root, paths)
    consumers.update(client_consumers(paths))
    clients = any(client_input(path) for path in set(paths) | consumers)
    if uncertainties:
        broad = True
        reasons.extend(uncertainties)
    if consumers:
        reasons.append("Include transitive consumers: " + ", ".join(sorted(consumers)))
    if full:
        reasons.append(
            "Explicit --full: all registered behavior lanes plus quality tests"
        )
    for path in sorted(set(paths) | consumers):
        p = Path(path)
        if p.name == "AGENTS.md":
            broad = True
            reasons.append(
                f"Execution requirements changed in {path}: all behavior lanes"
            )
        elif path.startswith("docs/") or (len(p.parts) == 1 and p.suffix == ".md"):
            docs = True
            continue
        matched_browser = workspace_browser(path)
        browser.update(matched_browser)
        owning_unit, owning_sql = backend_targets(path)
        if owning_unit or owning_sql:
            unit.update(owning_unit)
            sql.update(owning_sql)
            reasons.append(
                f"Focused backend behavior and its retained evidence: {path}"
            )
        if not (root / path).is_file():
            broad = True
            reasons.append(f"Deleted/renamed input {path}: dependency reach uncertain")
        elif path in portable:
            unit.add(path)
            sql.update(mixed_nodes([path]))
            reasons.append(f"Changed portable test {path}")
        elif path in policy["quality"] or (
            path.startswith("tests/test_ci_") and p.suffix == ".py"
        ):
            unit.add(path)
            reasons.append(f"Changed quality test {path}")
        elif path == "scripts/ci/affected.py":
            unit.update(policy["quality"])
            reasons.append(
                "Selector tooling: quality tests (including selector qualification)"
            )
        elif path.startswith("browser_tests/") and is_test_module(path):
            browser.add(path)
            reasons.append(f"Changed browser test {path}")
        elif path == DASHBOARD_WORKSPACE_SUPPORT:
            reasons.append(
                f"Shared routed and disposable Dashboard browser fixtures: {path}"
            )
        elif system_replay_support_path(path):
            reasons.append(f"Cross-process replay support: {path}")
        elif sql_module(path):
            sql.add(path)
            reasons.append(f"Changed SQL test {path}")
        elif native_dashboard_path(path) or path in CURRENT_MARKET_SOURCES:
            unit.update(
                portable
                & {
                    "tests/test_f13_pricing.py",
                    "tests/test_native_trading.py",
                    "tests/test_native_trading_prophetx.py",
                    "tests/test_native_observation.py",
                }
            )
            sql.update({DASHBOARD_FOCUS_SQL, "tests/test_native_trading_sql.py"})
            if path in CURRENT_MARKET_SOURCES:
                sql.update(CURRENT_MARKET_SQL)
            browser.update(DASHBOARD_WORKSPACE_JOURNEYS)
            reasons.append(f"Native trading and focused Dashboard reads: {path}")
        elif path in BROWSER_SETUP and path.startswith("requirements-browser."):
            reasons.append(f"Locked Chromium smoke for browser dependencies: {path}")
        elif is_test_module(path) and path not in policy["deferred"]:
            # New test: never omit it merely because the manifest is not updated yet.
            # Unknown storage/setup requirements force the registered lanes too.
            unit.add(path)
            broad = True
            reasons.append(f"Unclassified new test {path}: include it and broaden")
        elif path.startswith(
            (
                "app/dashboard/bet_journal",
                "app/comparison/journal_",
                "app/dashboard/appearance_api",
            )
        ):
            unit.update(by_name["personal-bet-journal"])
            sql.add("tests/test_bet_journal_monitor_sql.py")
            browser.update(BOARD_BROWSER)
            reasons.append(f"Journal subsystem and consumers: {path}")
        elif path.startswith(
            (
                "app/storage/current_pregame",
                "app/storage/pregame_",
                "app/comparison/current_pregame",
                "app/dashboard/opportunity_static/current/",
            )
        ):
            unit.update(by_name["ordinary-fee-coverage"])
            unit.update(by_name["personal-bet-journal"])
            sql.update(SQL)
            browser.update(BOARD_BROWSER)
            reasons.append(f"Pregame calculation/storage/UI consumers: {path}")
        elif path == "app/collection/activity_collector.py" or path.startswith(
            ("app/collection/sportsgameodds_", "app/storage/sportsgameodds_")
        ):
            unit.update(by_name["sportsgameodds"])
            unit.update(by_name["personal-bet-journal"])
            sql.update(SQL)
            sql.update(SGO_SQL)
            browser.update(BOARD_BROWSER)
            reasons.append(f"SGO admission and downstream consumers: {path}")
        elif path == "app/collection/original_receipts.py":
            unit.update(
                {
                    "tests/test_original_receipts.py",
                    "tests/test_sportsgameodds_collector.py",
                }
            )
            sql.add(SGO_EXPERIMENT_SQL)
            reasons.append(
                f"Original archive recovery and acquisition evidence: {path}"
            )
        elif (
            path.startswith(TEST_ROOTS)
            and p.suffix == ".py"
            and not p.name.startswith("test_")
            and consumers
        ):
            reasons.append(f"Shared fixture {path}")
        elif client_input(path) or path in CLIENT_WRAPPERS:
            reasons.append(f"Frontend or client test input: {path}")
        elif path == "app/owned_work.py" or not (owning_unit or owning_sql):
            broad = True
            reasons.append(
                f"Unmodeled source/helper/configuration {path}: all behavior lanes"
            )
    python = sys.executable
    commands = []
    if broad:
        sql_browser = sorted(path for path in SQL_BROWSER if (root / path).is_file())
        commands = [
            [python, "scripts/ci/run_checks.py"],
            # Keep Full's isolated fixtures and per-process timeout locally.
            *(
                [
                    python,
                    "scripts/ci/postgres.py",
                    "--shard-index",
                    str(index),
                    "--shard-count",
                    "4",
                ]
                for index in range(1, 5)
            ),
            [
                python,
                "-m",
                "pytest",
                "-q",
                "browser_tests",
                *("--ignore=" + path for path in sql_browser),
            ],
            [
                python,
                "-m",
                "pytest",
                "-q",
                *policy["quality"],
                *sorted(unit - portable - set(policy["quality"])),
            ],
        ]
        # Default shards include only selected cases from some DA modules.
        extra_sql = sorted(set(DA_SEPARATION_SQL) - set(REGISTERED_SQL))
        if extra_sql:
            commands.append([python, "scripts/ci/postgres.py", "--tests", *extra_sql])
        if sql_browser:
            commands.append([python, "scripts/ci/postgres.py", "--tests", *sql_browser])
        docs = True
    else:
        if unit:
            # Preserve the portable lane's explicit historical exclusions.
            exclusions = portable_exclusions(unit, policy)
            commands.append([python, "-m", "pytest", "-q", *exclusions, *sorted(unit)])
        if sql:
            commands.append([python, "scripts/ci/postgres.py", "--tests", *sorted(sql)])
        if browser & SQL_BROWSER:
            commands.append(
                [
                    python,
                    "scripts/ci/postgres.py",
                    "--tests",
                    *sorted(browser & SQL_BROWSER),
                ]
            )
        if browser - SQL_BROWSER:
            commands.append(
                [python, "-m", "pytest", "-q", *sorted(browser - SQL_BROWSER)]
            )
        if clients:
            commands.append([python, "scripts/ci/clients.py"])
            reasons.append("Check generated assets and all registered Node clients")
    # Any tracked input can be the destination of a required guide link.
    if paths or full:
        commands.append([python, "scripts/ci/docs.py"])
    return dict(
        mechanism="additive subsystem rules and transitive fixture imports; no result reuse",
        paths=paths,
        fallback=broad,
        reasons=reasons
        or ["Documentation only" if docs else "No working changes; no tests executed"],
        commands=commands,
    )


def execute(commands, root):
    for command in commands:
        result = subprocess.run(command, cwd=root)
        if result.returncode:
            return result.returncode  # Includes pytest's zero-collection exit 5.
        if command[1:3] == ["-m", "pytest"] and command[-1].startswith("--junitxml="):
            report = Path(command[-1].partition("=")[2])
            targets = [
                arg
                for arg in command
                if arg.startswith(TEST_ROOTS) or arg == "browser_tests"
            ]
        elif "scripts/ci/postgres.py" in command and "--report-dir" in command:
            directory = Path(command[command.index("--report-dir") + 1])
            report = directory / "junit.xml"
            targets = (
                command[command.index("--tests") + 1 : command.index("--report-dir")]
                if "--tests" in command
                else registered_shards()[
                    int(command[command.index("--shard-index") + 1]) - 1
                ]
            )
            if json.loads((directory / "targets.json").read_text()) != targets:
                raise ValueError("Disposable test selection differs from local plan")
        else:
            continue
        policy = json.loads((root / "scripts/ci/python-policy.json").read_text())
        verify_selected_report(
            report,
            required_browser_targets(targets),
            policy.get("preflight_optional_skips", {}),
        )
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", help="Include changes since merge-base(BASE, HEAD)")
    parser.add_argument(
        "--plan", action="store_true", help="Print the plan without executing"
    )
    parser.add_argument(
        "--full", action="store_true", help="All registered behavior lanes"
    )
    parser.add_argument("--paths", nargs="*", help="Check explicit changed paths")
    args = parser.parse_args(argv)
    if args.paths is not None:
        if args.base:
            parser.error("Use either --base or --paths")
        comparison, paths = "explicit paths", args.paths
    else:
        comparison, paths = changes(ROOT, args.base)
    selected = dict(comparison=comparison, **plan(ROOT, paths, full=args.full))
    # Diagnostic only, never trusted as selection input or proof of a pass.
    output = ROOT / ".local/test-affected"
    output.mkdir(parents=True, exist_ok=True)
    if not args.plan and selected["commands"]:
        report = Path(tempfile.mkdtemp(prefix="run-", dir=output))
        selected["report_dir"] = str(report)
        for index, command in enumerate(selected["commands"]):
            if "scripts/ci/postgres.py" in command:
                command.extend(["--report-dir", str(report / f"postgres-{index}")])
            elif command[1:3] == ["-m", "pytest"]:
                command.extend(["-p", "scripts.ci.selected_nodes"])
                command.append(f"--junitxml={report / f'pytest-{index}.xml'}")
            elif "scripts/ci/clients.py" in command:
                command.extend(["--output", str(report / "clients")])
            elif "scripts/ci/run_checks.py" in command:
                command.extend(["--output", str(report / "portable")])
    print(json.dumps(selected, indent=2), flush=True)
    (output / "last-plan.json").write_text(json.dumps(selected, indent=2) + "\n")
    return 0 if args.plan else execute(selected["commands"], ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
