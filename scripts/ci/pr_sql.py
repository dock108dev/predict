"""Run focused SQL obligations outside Full validation's four standard shards."""

import json
from pathlib import Path
import subprocess
import sys

from fast_checks import plan
from lane_targets import REGISTERED_SQL
from required_evidence import collected_nodes, validate_focused_junit

ROOT = Path(__file__).resolve().parents[2]


def supplemental_sql(commands):
    selected = dict(commands).get("postgres")
    if not selected:
        return []
    return [
        target
        for target in selected[selected.index("--tests") + 1 :]
        if not any(
            target == owner
            or target.startswith(owner + "::")
            or (owner == "integration_tests" and target.startswith(owner + "/"))
            for owner in REGISTERED_SQL
        )
    ]


def main():
    quality = ROOT / "test-results/quality"
    paths = json.loads((quality / "affected.json").read_text())["paths"]
    targets = supplemental_sql(plan(ROOT, paths)["commands"])
    print("Extra PR SQL targets:", targets, flush=True)
    if not targets:
        return
    output = quality / "extra-sql"
    subprocess.run(
        [
            sys.executable,
            "scripts/ci/postgres.py",
            "--report-dir",
            str(output),
            "--tests",
            *targets,
        ],
        check=True,
    )
    nodes = [
        node
        for node in collected_nodes(quality / "collected.txt")
        if any(node == t or node.startswith((t + "::", t + "[")) for t in targets)
    ]
    policy = json.loads((ROOT / "scripts/ci/python-policy.json").read_text())
    validate_focused_junit(
        output / "junit.xml",
        targets,
        policy["preflight_optional_skips"],
        collected=nodes,
    )


if __name__ == "__main__":
    main()
