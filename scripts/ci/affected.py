"""Conservative local subsystem selection; no prediction or result cache.

Unknown inputs broaden to all registered behavior lanes. Required CI is unchanged.
"""

import argparse
import ast
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from lane_targets import (
    BROWSER_SETUP,
    DATA_FLOW_AUDIT_TEST,
    CURRENT_MARKET_SOURCES,
    CURRENT_MARKET_SQL,
    DASHBOARD_FOCUS_SQL,
    DASHBOARD_WORKSPACE_JOURNEYS,
    DASHBOARD_WORKSPACE_SUPPORT,
    RECEIPT_AUDIT_API,
    RECEIPT_AUDIT_SQL,
    SGO_EXPERIMENT_SQL,
    SGO_MONITOR_SQL,
    SQL_BROWSER,
    SYSTEM_REPLAY_BROWSER,
    FOCUSED_BACKEND_TESTS,
    native_dashboard_path,
    receipt_audit_backend_path,
    system_replay_support_path,
    workspace_browser,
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
    "tests/test_paper_campaigns_sql.py",
    "tests/test_paper_experiments_sql.py",
    "tests/test_result_scope_sql.py",
    "tests/test_paper_price_audit_sql.py",
]
SELECTABLE_SQL = (
    set(SQL + SGO_SQL + WORKSPACE_SQL)
    | CURRENT_MARKET_SQL
    | {
        DASHBOARD_FOCUS_SQL,
        RECEIPT_AUDIT_SQL,
        "tests/test_database_roles_sql.py",
        "tests/test_storage_maintenance_sql.py",
    }
)
BOARD_BROWSER = [
    "browser_tests/test_pregame_current.py",
    "browser_tests/test_pregame_games_arbs.py",
    "browser_tests/test_bet_journal.py",
    "browser_tests/test_journal_opportunity_log.py",
    "browser_tests/test_pregame_price_formats.py",
    "browser_tests/test_prism.py",
]


def imported_test_helpers(root, paths):
    """Test modules can also supply fixtures; do not treat those as isolated leaves."""
    changed = {
        p[:-3].replace("/", ".")
        for p in paths
        if p.endswith(".py") and p.startswith(("tests/", "browser_tests/"))
    }
    dependents = set()
    if not changed:
        return dependents
    for folder in ("app", "tests", "browser_tests"):
        for file in (root / folder).rglob("*.py"):
            # A parse error is uncertain impact, handled by a broad fallback.
            try:
                tree = ast.parse(file.read_text())
            except (SyntaxError, UnicodeError):
                return {"unparseable Python dependency"}
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    if node.level:
                        # Relative test-helper resolution is outside this bounded router.
                        if folder in ("tests", "browser_tests"):
                            return {"relative test dependency"}
                    names = [
                        node.module or "",
                        *[(node.module or "") + "." + a.name for a in node.names],
                    ]
                if any(name in changed for name in names):
                    dependents.add(str(file.relative_to(root)))
    return dependents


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
    groups = json.loads((root / "scripts/ci/suites.json").read_text())
    by_name = {g["name"]: g["tests"] for g in groups}
    portable = {p for g in groups for p in g["tests"]}
    policy = json.loads((root / "scripts/ci/python-policy.json").read_text())
    unit, sql, browser, reasons = set(), set(), set(), []
    docs = False
    broad = full
    consumers = imported_test_helpers(root, paths)
    if consumers:
        # Known shared fixture consumers; unfamiliar dependencies broaden safely.
        known_browser = (
            set(BOARD_BROWSER) | DASHBOARD_WORKSPACE_JOURNEYS | {SYSTEM_REPLAY_BROWSER}
        )
        replay_support = {
            path for path in consumers if system_replay_support_path(path)
        }
        known = (
            SELECTABLE_SQL
            | known_browser
            | set(by_name["personal-bet-journal"])
            | replay_support
        )
        if consumers - known:
            broad = True
            reasons.append(
                "Changed test module supplies shared helpers: "
                + ", ".join(sorted(consumers))
            )
        else:
            unit.update(consumers & portable)
            sql.update(consumers & SELECTABLE_SQL)
            browser.update(consumers & known_browser)
            if replay_support:
                browser.add(SYSTEM_REPLAY_BROWSER)
            reasons.append(
                "Include inspected test-helper consumers: "
                + ", ".join(sorted(consumers))
            )
    if full:
        reasons.append(
            "Explicit --full: all registered behavior lanes plus quality tests"
        )
    for path in paths:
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
        if path in FOCUSED_BACKEND_TESTS:
            owning_unit, owning_sql = FOCUSED_BACKEND_TESTS[path]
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
            if path == "tests/test_mens_d1_coverage_api.py":
                sql.add(path + "::MensD1CoverageSQL")
            for mixed, case in (
                ("tests/test_execution_framework.py", "ExecutionSQL"),
                ("tests/test_novig_paper_automation.py", "AutomationSQL"),
            ):
                if path == mixed:
                    sql.add(path + "::" + case)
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
        elif path.startswith("browser_tests/test_") and p.suffix == ".py":
            browser.add(path)
            reasons.append(f"Changed browser test {path}")
        elif path == DASHBOARD_WORKSPACE_SUPPORT:
            reasons.append(
                f"Shared routed and disposable Dashboard browser fixtures: {path}"
            )
        elif system_replay_support_path(path):
            reasons.append(f"Cross-process replay support: {path}")
        elif path in SELECTABLE_SQL:
            sql.add(path)
            reasons.append(f"Changed SQL test {path}")
        elif receipt_audit_backend_path(path):
            unit.update({RECEIPT_AUDIT_API, DATA_FLOW_AUDIT_TEST})
            sql.add(RECEIPT_AUDIT_SQL)
            reasons.append(f"Receipt audit API, storage and evidence: {path}")
        elif native_dashboard_path(path) or path in CURRENT_MARKET_SOURCES:
            unit.update(
                portable
                & {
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
        elif (
            path.startswith("tests/test_")
            and p.suffix == ".py"
            and path not in policy["deferred"]
        ):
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
        elif path not in FOCUSED_BACKEND_TESTS:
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
            [python, "scripts/ci/postgres.py"],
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
        if sql_browser:
            commands.append([python, "scripts/ci/postgres.py", "--tests", *sql_browser])
        docs = True
    else:
        if unit:
            # Preserve the portable lane's explicit historical exclusions.
            exclusions = [
                "--deselect=" + n
                for n in policy["archival_nodes"]
                if n.split("::")[0] in unit
            ]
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
    if docs:
        commands.append([python, "scripts/ci/docs.py"])
    return dict(
        mechanism="conservative subsystem routing; no dependency graph or result reuse",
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
                command.append(f"--junitxml={report / f'pytest-{index}.xml'}")
            elif "scripts/ci/run_checks.py" in command:
                command.extend(["--output", str(report / "portable")])
    print(json.dumps(selected, indent=2), flush=True)
    (output / "last-plan.json").write_text(json.dumps(selected, indent=2) + "\n")
    return 0 if args.plan else execute(selected["commands"], ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
