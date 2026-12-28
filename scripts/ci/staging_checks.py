"""Exercise all focused obligations touched since protected main, including reverts."""

import json
import os
from pathlib import Path
import subprocess

from fast_checks import ROOT, checkout_sha, git_paths, plan, preflight_checks


def main():
    head = checkout_sha()
    if (
        os.environ["GITHUB_REF"] != "refs/heads/staging"
        or os.environ["GITHUB_SHA"] != head
    ):
        raise ValueError("Staging checkout mismatch")
    base = subprocess.check_output(
        ["git", "rev-parse", "origin/main"], text=True
    ).strip()
    subprocess.run(["git", "merge-base", "--is-ancestor", base, head], check=True)
    paths = sorted(
        git_paths(
            ROOT,
            "log",
            "--format=",
            "--name-only",
            "--no-renames",
            "-m",
            "-z",
            f"{base}..{head}",
            "--",
        )
    )
    if not paths:
        raise ValueError("Expected staging changes after main")
    selected = plan(ROOT, paths)
    selected["base"] = base
    selected["tree"] = subprocess.check_output(
        ["git", "rev-parse", "HEAD^{tree}"], text=True
    ).strip()
    output = Path("test-results/staging")
    code = preflight_checks(selected, output, include_sql=True, include_portable=True)
    if not code:
        report = json.loads((output / "metrics.json").read_text())
        if report["overall"] != "PASS" or report["tested_sha"] != head:
            raise ValueError("Missing focused validation")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
