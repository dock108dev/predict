"""Shared fixture dependency traversal and test runtime ownership."""

import ast
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from lane_targets import (
    MIXED_SQL,
    SQL_MODULES,
    system_replay_support_path,
    SYSTEM_REPLAY_BROWSER,
)

TEST_ROOTS = ("tests/", "browser_tests/", "integration_tests/")


def sql_module(path):
    return path in SQL_MODULES or path.startswith("integration_tests/test_")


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


def helper_consumers(root, paths):
    """Return all reachable test modules and any uncertainty requiring fallback."""
    changed = {p for p in paths if p.startswith(TEST_ROOTS) and p.endswith(".py")}
    if not changed:
        return set(), []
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
    for path in changed:
        if (
            not edges[path]
            and not Path(path).name.startswith("test_")
            and not system_replay_support_path(path)
        ):
            errors.append(f"No known consumers of shared helpers in {path}")
    found = set()
    pending = list(changed)
    while pending:
        source = pending.pop()
        for path in edges[source] - found:
            found.add(path)
            pending.append(path)
            if system_replay_support_path(path):
                found.add(SYSTEM_REPLAY_BROWSER)
            elif not path.startswith(TEST_ROOTS):
                errors.append(f"Application imports shared helpers via {path}")
            elif not edges[path] and not Path(path).name.startswith("test_"):
                errors.append(f"Unresolved shared helpers in {path}")
    return {p for p in found if Path(p).name.startswith("test_")}, errors
