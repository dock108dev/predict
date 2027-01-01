"""Run focused SQL obligations outside Full validation's four standard shards."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from affected import plan as local_plan
from fast_checks import git_paths, plan
from lane_targets import REGISTERED_SQL
from pr_validation import pr_identity
from required_evidence import verify_preview, verify_supplemental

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


def release_plan(base):
    if base == "broad":
        return plan(ROOT, [], broad=True)
    if not re.fullmatch("[a-f0-9]{40}", base):
        raise ValueError("Missing installed release comparison")
    subprocess.run(
        ["git", "merge-base", "--is-ancestor", base, "HEAD"], cwd=ROOT, check=True
    )
    paths = git_paths(
        ROOT, "diff", "--name-only", "--no-renames", "-z", base, "HEAD", "--"
    )
    return plan(ROOT, sorted(paths))


def preview(base, selected):
    return dict(
        comparison=base,
        paths=selected["paths"],
        supplemental_sql=supplemental_sql(selected["commands"]),
    )


def pr_plan(identity=None):
    """Derive obligations from the checkout, never from an uploaded command."""
    if base := os.environ.get("RELEASE_BASE"):
        return preview(base, release_plan(base))
    base = (pr_identity() if identity is None else identity)["base"]
    paths = sorted(
        git_paths(ROOT, "diff", "--name-only", "--no-renames", "-z", base, "HEAD", "--")
    )
    return preview(base, plan(ROOT, paths))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--plan", action="store_true", help="Write the PR preview without running SQL"
    )
    args = parser.parse_args()
    quality = ROOT / "test-results/quality"
    expected = pr_plan()
    if args.plan:
        preview = local_plan(ROOT, expected["paths"]) | expected
        (quality / "affected.json").write_text(json.dumps(preview, indent=2) + "\n")
        if expected["supplemental_sql"] and "GITHUB_OUTPUT" in os.environ:
            # A partial rerun can retain an earlier successful quality attempt.
            with Path(os.environ["GITHUB_OUTPUT"]).open("a") as out:
                print(
                    f"sql_preview=ci-quality-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}",
                    file=out,
                )
        return
    targets = verify_preview(quality, expected)
    output = ROOT / "test-results/supplemental/extra-sql"
    print("Extra PR SQL targets:", targets, flush=True)
    if targets:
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
    verify_supplemental(output, targets, quality / "collected.txt")


if __name__ == "__main__":
    main()
