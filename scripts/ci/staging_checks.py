"""Run only the focused obligations that Checked staging's Full gate does not own."""

import json
import os
from pathlib import Path
import subprocess

from fast_checks import (
    ROOT,
    checkout_sha,
    git_paths,
    plan,
    preflight_evidence,
    run_checks,
    validation_jobs,
)
from lane_targets import required_browser_targets
from offline_shards import PARTS
from pr_sql import supplemental_sql
from required_evidence import system_replay_evidence
from selection import offline_clients, offline_modules
from validate_contract import node_targets, validate_collection

OUTPUT = Path("test-results/staging")


def comparison():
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
    tree = subprocess.check_output(
        ["git", "rev-parse", "HEAD^{tree}"], text=True
    ).strip()
    return obligations(plan(ROOT, paths), base, tree)


def obligations(selected, base, tree):
    commands = dict(selected["commands"])
    extra = supplemental_sql(selected["commands"])
    sql = commands.get("postgres", [])
    targets = sql[sql.index("--tests") + 1 :] if sql else []
    jobs = [("proxy", ["bash", "deploy/smoke-proxy.sh"])]
    if extra:
        command = sql[: sql.index("--tests") + 1]
        command[command.index("--report-dir") + 1] = str(OUTPUT / "postgres")
        jobs.append(("postgres", [*command, *extra]))
    portable = commands["portable"]
    shared = dict(
        portable=[p for p in portable if p.startswith("tests/")],
        browser=required_browser_targets(selected["browser"]),
        postgres=[t for t in targets if t not in extra],
    )
    if not shared["portable"]:
        raise ValueError("Missing staging portable obligations")
    return dict(
        base=base,
        tree=tree,
        paths=selected["paths"],
        fallback=selected["fallback"],
        shared=shared,
        excluded=[
            p.removeprefix("--deselect=")
            for p in portable
            if p.startswith("--deselect=")
        ],
        clients=["generated", *offline_clients().values()]
        if "clients" in commands
        else [],
        supplemental_sql=extra,
        checks=[name for name, _ in validation_jobs(jobs)],
    ), jobs


def verify_coverage(selection, nodes, optional_skips):
    """Require every selected node to belong to the lane Full just verified."""
    pending = {role: set(targets) for role, targets in selection["shared"].items()}
    exclusions = tuple(selection["excluded"])
    extra = set(selection["supplemental_sql"])
    expected = []
    for node, owner in nodes.items():
        targets = node_targets(node)
        if targets & extra:
            expected.append(node)
        for role, required in selection["shared"].items():
            overlap = targets.intersection(required)
            if not overlap or role == "portable" and node.startswith(exclusions):
                continue
            if (
                owner
                not in {
                    "portable": {"portable", "quality"},
                    "postgres": {"postgres"},
                    "browser": {"browser", "browser-sql"},
                }[role]
            ):
                raise ValueError(f"Full does not own {role} selection: {node}")
            if node not in optional_skips:
                pending[role].difference_update(overlap)
    if any(pending.values()):
        raise ValueError(f"Missing required Full cases for selection: {pending}")
    return sorted(expected)


def verify_full_ownership(root, evidence, selection):
    """Match a main or staging delta to Full's accepted default collection."""
    policy = json.loads((ROOT / "scripts/ci/python-policy.json").read_text())
    quality = root / evidence["ci-quality"]["artifact"] / "quality"
    nodes = validate_collection(
        ROOT, quality / "collected.txt", set(offline_modules().values()), policy
    )
    return verify_coverage(selection, nodes, policy["preflight_optional_skips"])


def verified_selection(root, evidence, sha, attempt):
    # Only called after Full's independently checked default collection, JUnit,
    # SQL manifests, client logs, asset generation and replay have all passed.
    if any(row["attempt"] != int(attempt) for row in evidence.values()):
        raise ValueError("Staging requires every lane in the current attempt")
    offline = root / evidence["ci-offline"]["artifact"]
    parts = json.loads((offline / "part-attempts.json").read_text())
    if parts != [int(attempt)] * PARTS or not all(
        type(version) is int for version in parts
    ):
        raise ValueError("Staging requires every offline part in the current attempt")
    selection, _ = comparison()
    selection["supplemental_nodes"] = verify_full_ownership(root, evidence, selection)
    sql = root / evidence["ci-browser"]["artifact"] / "workspace-sql"
    return dict(selection=selection, system_replay=system_replay_evidence(sql, sha))


def main():
    selection, jobs = comparison()
    OUTPUT.mkdir(parents=True, exist_ok=False)
    head = os.environ["GITHUB_SHA"]
    checks, code = run_checks(jobs)
    evidence = []
    if not code:
        policy = json.loads((ROOT / "scripts/ci/python-policy.json").read_text())
        evidence = [
            checks[0],
            *preflight_evidence(
                jobs[1:], policy["preflight_optional_skips"], tested_sha=head
            ),
        ]
        if (
            any(row["status"] != "PASS" for row in evidence)
            or [row["name"] for row in evidence] != selection["checks"]
        ):
            code = 1
        else:
            # Compare the realized SQL selection to Full's independent default
            # collection when the launcher joins the two reports.
            selection["supplemental_nodes"] = sorted(
                node
                for row in evidence[1:]
                for node in json.loads(
                    Path(row["report"]).with_suffix(".nodes.json").read_text()
                )
            )
    report = dict(
        schema=2,
        tested_sha=head,
        run_id=os.environ["GITHUB_RUN_ID"],
        run_attempt=os.environ["GITHUB_RUN_ATTEMPT"],
        overall="FAIL" if code else "PASS",
        checks=checks,
        evidence=evidence,
        selection=selection,
    )
    (OUTPUT / "metrics.json").write_text(json.dumps(report, indent=2) + "\n")
    print("Required from Full:", {k: len(v) for k, v in selection["shared"].items()})
    print("Additional staging checks:", checks, evidence)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
