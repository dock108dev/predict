"""Fail on unclassified, duplicate, missing or accidentally excluded test inputs."""

import argparse
import ast
from collections import Counter
import json
import subprocess
import sys
from pathlib import Path

import lane_targets as lanes
from required_evidence import collected_nodes

ROOT = Path(__file__).resolve().parents[2]


def test_modules(root, directory):
    return {
        path.relative_to(root).as_posix()
        for pattern in ("test_*.py", "*_test.py")
        for path in (root / directory).rglob(pattern)
    }


def historical_replays(root):
    # Read the explicit collection exceptions without importing pytest hooks.
    conftest = root / "tests/conftest.py"
    if conftest.exists():
        for node in ast.parse(conftest.read_text()).body:
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "HISTORICAL_REPLAYS"
                for t in node.targets
            ):
                return {"tests/" + name for name in ast.literal_eval(node.value)}
    return set()


def socket_classes(root, modules):
    """Independent check for mixed modules using our disposable database guard."""
    for module in modules:
        source = (root / module).read_text()
        if "skipUnless" not in source or "SOCKET" not in source:
            continue
        for node in ast.parse(source).body:
            if not isinstance(node, ast.ClassDef):
                continue
            for decorator in node.decorator_list:
                if (
                    isinstance(decorator, ast.Call)
                    and ast.unparse(decorator.func).split(".")[-1] == "skipUnless"
                    and decorator.args
                    and ast.unparse(decorator.args[0]).split(".")[-1] == "SOCKET"
                ):
                    yield f"{module}::{node.name}"


def node_targets(node):
    """Match pytest selectors at node boundaries, including exact parameter IDs."""
    parts = node.split("[", 1)[0].split("::")
    return {node, *("::".join(parts[:i]) for i in range(1, len(parts) + 1))}


def validate_collection(root, collected, portable, policy):
    nodes = collected_nodes(collected)
    browser = test_modules(root, "browser_tests")
    integration = test_modules(root, "integration_tests")
    deferred, quality = set(policy["deferred"]), set(policy["quality"])
    ignored = historical_replays(root)
    if not ignored <= deferred:
        raise ValueError(
            "Unexplained default exclusions: " + str(sorted(ignored - deferred))
        )
    expected = (
        portable | quality | deferred | lanes.SQL_MODULES | browser | integration
    ) - ignored
    actual = {node.split("::", 1)[0] for node in nodes}
    if expected != actual:
        raise ValueError(
            f"Default collection drift: missing={sorted(expected - actual)}, "
            f"unexpected={sorted(actual - expected)}"
        )

    sql = set(lanes.REGISTERED_SQL)
    separation = set(lanes.DA_SEPARATION_SQL)
    if len(sql) != len(lanes.REGISTERED_SQL) or len(separation) != len(
        lanes.DA_SEPARATION_SQL
    ):
        raise ValueError("Duplicate SQL target within one lane")
    if integration and "integration_tests" not in sql:
        raise ValueError("Missing integration_tests SQL owner")
    if not lanes.MIXED_SQL.keys() <= portable:
        raise ValueError("SQL module disposition conflicts with portable suites")
    if not lanes.SQL_BROWSER <= browser:
        raise ValueError("Uncollected SQL browser module")
    for guard in socket_classes(
        root, actual - integration - lanes.SQL_MODULES - lanes.SQL_BROWSER
    ):
        if guard not in sql:
            raise ValueError("Missing disposable SQL owner: " + guard)

    required = (
        (sql - {"integration_tests"})
        | separation
        | set(lanes.required_browser_targets(lanes.SQL_BROWSER))
    )
    archive = set(policy["archival_nodes"])
    skips = policy.get("preflight_optional_skips", {})
    if any(not reason.strip() for reason in skips.values()) or not skips.keys() <= set(
        nodes
    ):
        raise ValueError("Uncollected or unexplained optional skip")

    # pytest --deselect uses prefix matching. A sibling with a longer name
    # must not be dropped by a mixed SQL or archival exclusion.
    exclusions = tuple(
        archive | {target for target in sql if target.partition("::")[0] in portable}
    )
    pending = required | archive
    counts = Counter()
    portable_seen = set()
    for node in nodes:
        path = node.split("::", 1)[0]
        targets = node_targets(node)
        pending.difference_update(targets)
        if path in browser:
            owner = "browser-sql" if path in lanes.SQL_BROWSER else "browser"
        elif path in integration or targets & sql:
            owner = "postgres"
        elif path in separation:
            owner = "da-separation"
        elif path in quality:
            owner = "quality"
        elif path in deferred:
            owner = "deferred"
        elif targets & archive:
            owner = "archival"
        elif node.startswith(exclusions):
            raise ValueError("Exclusion prefix would omit required node: " + node)
        else:
            owner = "portable"
            portable_seen.add(path)
        counts[owner] += 1
    if pending:
        raise ValueError(
            "Uncollected lane targets or exclusions: " + str(sorted(pending))
        )
    if portable - portable_seen:
        raise ValueError(
            "No eligible portable tests: " + str(sorted(portable - portable_seen))
        )
    print(
        f"Default collection: {len(nodes)} nodes in {len(actual)} modules, "
        f"{len(ignored)} explicit replay exclusions. Node ownership: {dict(sorted(counts.items()))}"
    )


def validate(root, collected=None):
    groups = json.loads((root / "scripts/ci/suites.json").read_text())
    policy = json.loads((root / "scripts/ci/python-policy.json").read_text())
    names = [g["name"] for g in groups]
    selected = [name for g in groups for name in g["tests"]]
    if not groups or any(not g["tests"] for g in groups):
        raise ValueError("Empty required Python suite")
    if len(set(names)) != len(names) or len(set(selected)) != len(selected):
        raise ValueError("Duplicate required suite or Python input")
    sql = policy.get("sql", {})
    if collected is not None or "sql" in policy:
        difference = lanes.SQL_MODULES ^ sql.keys()
        if difference:
            raise ValueError("SQL registration drift: " + str(sorted(difference)))
    categories = [
        set(selected),
        set(policy["deferred"]),
        set(policy["quality"]),
        set(sql),
    ]
    if any(a & b for i, a in enumerate(categories) for b in categories[i + 1 :]):
        raise ValueError("Test module has multiple dispositions")
    actual = test_modules(root, "tests")
    known = set().union(*categories)
    if actual != known:
        raise ValueError(
            f"Python test classification drift: new={sorted(actual - known)}, missing={sorted(known - actual)}"
        )
    quality = {str(p.relative_to(root)) for p in (root / "tests").glob("test_ci_*.py")}
    if quality != categories[2] or len(quality) != len(policy["quality"]):
        raise ValueError(
            f"Quality job collection drift: unclassified={sorted(quality - categories[2])}, "
            f"uncollected={sorted(categories[2] - quality)}"
        )
    for node, reason in policy["archival_nodes"].items():
        file, *parts = node.split("::")
        if not parts or file not in categories[0] or not reason.strip():
            raise ValueError(
                "Archival node must be explained inside a required suite: " + node
            )
        children = ast.parse((root / file).read_text()).body
        for part in parts:
            match = next(
                (n for n in children if getattr(n, "name", None) == part), None
            )
            if match is None:
                raise ValueError("Stale archival node: " + node)
            children = getattr(match, "body", [])
    if any(
        not reason.strip()
        for group in (policy["deferred"], sql)
        for reason in group.values()
    ):
        raise ValueError("Unexplained Python omission")
    browser = json.loads((root / "scripts/ci/browser-suites.json").read_text())
    active, deferred = set(browser["required"]), set(browser["deferred"])
    if len(active) != len(browser["required"]) or any(
        not reason.strip() for reason in browser["deferred"].values()
    ):
        raise ValueError("Duplicate client input or unexplained client omission")
    actual_browser = {
        p.relative_to(root / "tests").as_posix()
        for suffix in ("cjs", "mjs", "js")
        for p in (root / "tests").rglob(f"test_*.{suffix}")
    }
    if len({Path(name).stem for name in active}) != len(active):
        raise ValueError("Client report name collision")
    if active & deferred or active | deferred != actual_browser or not active:
        raise ValueError("Browser test classification drift")
    if collected is not None:
        validate_collection(root, collected, categories[0], policy)
    print(
        f"PASS: {len(selected)} portable Python modules, {len(active)} client suites, "
        f"{len(deferred)} explained client exclusions"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--collected", type=Path, help="pytest --collect-only -q output"
    )
    validate(ROOT, parser.parse_args().collected)
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/build_stored_frontend.py"), "--check"],
        check=True,
        timeout=10,
    )
