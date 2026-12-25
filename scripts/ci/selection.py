"""Shared fixture dependency traversal and test runtime ownership."""

import ast
import json
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from lane_targets import (
    MIXED_SQL,
    SQL_MODULES,
    system_replay_support_path,
    SYSTEM_REPLAY_BROWSER,
)

TEST_PATTERNS = ("test_*.py", "*_test.py")
TEST_ROOTS = ("tests/", "browser_tests/", "integration_tests/")
ROOT = Path(__file__).resolve().parents[2]


def portable_suites(root):
    groups = json.loads((root / "scripts/ci/suites.json").read_text())
    suites = {group["name"]: group["tests"] for group in groups}
    if not groups or any(not group["tests"] for group in groups):
        raise ValueError("Empty required Python suite")
    if len(suites) != len(groups):
        raise ValueError("Duplicate required suite or Python input")
    return suites


def offline_modules(root=ROOT):
    """Bind each portable report to its test file before starting any part."""
    modules = {}
    for suite, tests in portable_suites(root).items():
        for source in tests:
            name = suite + "__" + Path(source).stem
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
                raise ValueError("Invalid Python report name: " + name)
            if name in modules:
                raise ValueError("Duplicate required suite or Python input: " + name)
            modules[name] = source
    return modules


def offline_clients(root=ROOT):
    required = json.loads((root / "scripts/ci/browser-suites.json").read_text())[
        "required"
    ]
    clients = {Path(name).stem: name for name in required}
    if len(clients) != len(required):
        raise ValueError("Duplicate client input or client report name collision")
    return clients


def syntax_checks(root):
    checks = {}
    for path in sorted((root / "app/dashboard").rglob("*.js")):
        name = "syntax-" + path.relative_to(root).as_posix().replace("/", "-")
        if name in checks:
            raise ValueError("Duplicate syntax report: " + name)
        checks[name] = path
    return checks


def offline_omissions(root, policy):
    clients = json.loads((root / "scripts/ci/browser-suites.json").read_text())
    return (
        clients["deferred"]
        | policy["deferred"]
        | policy.get("sql", {})
        | policy["archival_nodes"]
    )


def test_modules(root, directory):
    return {
        path.relative_to(root).as_posix()
        for pattern in TEST_PATTERNS
        for path in (root / directory).rglob(pattern)
    }


def is_test_module(path):
    return path.startswith(TEST_ROOTS) and any(
        Path(path).match(p) for p in TEST_PATTERNS
    )


# Non-import dependencies: Node entry points launched by subprocess, generated
# frontend contracts, and Python fixtures launched from JS.
CLIENT_WRAPPERS = {
    "tests/data_workspace_client.cjs": "tests/test_data_workspace_client.py",
    "tests/admin_database_client.cjs": "tests/test_admin_workspace_client.py",
    "tests/workspace_admin_client.cjs": "tests/test_admin_workspace_client.py",
    "tests/market_workspace_client.cjs": "tests/test_market_workspace_client.py",
    "tests/workspace_fee_settings_client.cjs": "tests/test_workspace_fee_mode_api.py",
    "browser_tests/sc04_browser.cjs": "browser_tests/test_sc04.py",
    "browser_tests/sc05_browser.cjs": "browser_tests/test_sc05.py",
    "browser_tests/da_separation.cjs": "tests/test_da_separation_sql.py",
}
CLIENT_INPUTS = {
    "tests/availability_client_fixture.py",
    "tests/shared_current_client_fixture.py",
    "browser_tests/test_fee_desk.py",
    "app/storage/pregame_ranking.py",
    "app/dashboard/appearance_policy.py",
    "scripts/build_stored_frontend.py",
    "scripts/ci/browser-suites.json",
    "scripts/ci/node-isolation.cjs",
    "scripts/ci/clients.py",
}


def client_input(path):
    return (
        path in CLIENT_INPUTS
        or path.startswith("app/dashboard/opportunity_static/")
        or (path.startswith("tests/") and path.endswith((".cjs", ".mjs", ".js")))
    )


def client_consumers(paths):
    wrappers = {CLIENT_WRAPPERS[p] for p in paths if p in CLIENT_WRAPPERS}
    if any(
        p == "tests/ev07_dom.cjs" or p.startswith("app/dashboard/opportunity_static/")
        for p in paths
    ):
        wrappers.update(
            target
            for target in CLIENT_WRAPPERS.values()
            if target.endswith(("_client.py", "_api.py"))
        )
    return wrappers


def sql_module(path):
    return path in SQL_MODULES or (
        path.startswith("integration_tests/") and is_test_module(path)
    )


def mixed_nodes(paths):
    return {f"{path}::{node}" for path in paths for node in MIXED_SQL.get(path, ())}


def portable_exclusions(paths, policy):
    modules = {path.partition("::")[0] for path in paths}
    excluded = mixed_nodes(modules) | {
        node for node in policy["archival_nodes"] if node.partition("::")[0] in modules
    }
    return ["--deselect=" + node for node in sorted(excluded)]


@lru_cache(maxsize=4096)
def _imports(file, package, mtime_ns, size):
    # Cache parsed edges only in this invocation. Never reuse a previous plan.
    source = file.read_text()
    if package.startswith("app") and "tests" not in source:
        return set()
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                prefix = package.split(".")[: len(package.split(".")) - node.level + 1]
                base = ".".join([*prefix, base]).rstrip(".")
            names.add(base)
            names.update(f"{base}.{alias.name}" for alias in node.names)
    return names


def fixture_imports(root):
    """Index direct importers once for both routing and inspection."""
    edges = defaultdict(set)
    errors = []
    for folder in (*TEST_ROOTS, "app"):
        for file in (root / folder).rglob("*.py"):
            path = file.relative_to(root).as_posix()
            package = path.rpartition("/")[0].replace("/", ".")
            try:
                stat = file.stat()
                names = _imports(file, package, stat.st_mtime_ns, stat.st_size)
            except (SyntaxError, OSError, UnicodeError):
                errors.append(f"Unparseable dependency {path}")
                continue
            for name in names:
                if name.startswith(("tests.", "browser_tests.", "integration_tests.")):
                    edges[name.replace(".", "/") + ".py"].add(path)
                elif "." not in name and folder != "app":
                    edges[f"{path.rpartition('/')[0]}/{name}.py"].add(path)
    return edges, errors


def helper_consumers(root, paths):
    """Return all reachable test modules and any uncertainty requiring fallback."""
    changed = {p for p in paths if p.startswith(TEST_ROOTS) and p.endswith(".py")}
    if not changed:
        return set(), []
    edges, errors = fixture_imports(root)
    return reachable_tests(changed, edges, errors)


def reachable_tests(changed, edges, errors):
    errors = list(errors)
    # Resolve each changed root independently. A disconnected helper cycle
    # must still broaden even when another input has well-known consumers.
    consumers = set()
    for origin in sorted(changed):
        found = set()
        pending = [origin]
        while pending:
            source = pending.pop()
            for path in edges[source] - found:
                found.add(path)
                pending.append(path)
                if system_replay_support_path(path):
                    found.add(SYSTEM_REPLAY_BROWSER)
                elif not path.startswith(TEST_ROOTS):
                    errors.append(f"Application imports shared helpers via {path}")
                elif (
                    not edges[path]
                    and not is_test_module(path)
                    and not client_input(path)
                ):
                    errors.append(f"Unresolved shared helpers in {path}")
        targets = {p for p in found if is_test_module(p) or client_input(p)}
        if (
            not targets
            and not is_test_module(origin)
            and not client_input(origin)
            and not system_replay_support_path(origin)
        ):
            errors.append(f"No known consumers of shared helpers in {origin}")
        consumers.update(targets)
    return consumers, sorted(set(errors))


def fixture_report(root, path):
    edges, errors = fixture_imports(root)
    tests, errors = reachable_tests({path}, edges, errors)
    direct = sorted(edges[path])
    return dict(
        fixture=path,
        direct_importers=direct,
        direct_count=len(direct),
        test_modules=sorted(t for t in tests if is_test_module(t)),
        uncertainties=errors,
    )


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(
        description="Trace importers and selected test modules"
    )
    parser.add_argument("fixture", help="Repository-relative Python test helper")
    arg = parser.parse_args().fixture
    if (
        not arg.startswith(TEST_ROOTS)
        or not arg.endswith(".py")
        or ".." in Path(arg).parts
    ):
        parser.error("Supply a Python helper under a test root")
    report = fixture_report(Path(__file__).resolve().parents[2], arg)
    print(json.dumps({**report, "module_count": len(report["test_modules"])}, indent=2))
    if report["uncertainties"]:
        raise SystemExit(1)
