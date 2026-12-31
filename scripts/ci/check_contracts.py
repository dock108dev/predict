"""Run the same discovery, selector and report safeguards locally and in CI."""

import argparse
from pathlib import Path
import subprocess
import sys
import tempfile

from required_evidence import collected_nodes, validate_focused_junit

CONTRACT_TESTS = (
    "tests/test_ci_affected.py",
    "tests/test_ci_discovery.py",
    "tests/test_ci_delivery.py",
    "tests/test_ci_fast_checks.py",
    "tests/test_ci_required_evidence.py",
    "tests/test_ci_pr_validation.py",
    "tests/test_ci_dependencies.py",
)


def check_contracts(output):
    python = sys.executable
    subprocess.run(
        [
            python,
            "-m",
            "ruff",
            "format",
            "--check",
            "scripts/ci",
            "browser_tests",
            *sorted(Path("tests").glob("test_ci_*.py")),
            "tests/ci_support.py",
            "tests/ci_host.py",
        ],
        check=True,
    )
    collected = output / "collected.txt"
    with collected.open("x") as stream:
        result = subprocess.run(
            [python, "-m", "pytest", "--collect-only", "-q"], stdout=stream
        )
    lines = collected.read_text().splitlines()
    print("\n".join(lines[-80 if result.returncode else -2 :]), flush=True)
    result.check_returncode()
    subprocess.run(
        [python, "scripts/ci/validate_contract.py", "--collected", collected],
        check=True,
    )
    report = output / "junit.xml"
    subprocess.run(
        [python, "-m", "pytest", "-q", *CONTRACT_TESTS, "--junitxml", report],
        check=True,
    )
    nodes = [
        node
        for node in collected_nodes(collected)
        if node.partition("::")[0] in CONTRACT_TESTS
    ]
    counts = validate_focused_junit(report, CONTRACT_TESTS, {}, collected=nodes)
    print(
        f"Verified {counts['tests']} selector, catalog and evidence cases against default collection."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-dir", type=Path)
    args = parser.parse_args()
    if args.report_dir:
        args.report_dir.mkdir(parents=True)
        check_contracts(args.report_dir)
    else:
        with tempfile.TemporaryDirectory() as directory:
            check_contracts(Path(directory))
