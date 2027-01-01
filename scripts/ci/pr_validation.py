"""Bind Full validation of a PR test merge to a main checkout, including squashes."""

from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import time
from zipfile import ZipFile

WORKFLOW = ".github/workflows/full-validation.yml"
LANES = {"quality", "offline", "browser", "postgres"}


def git(ref):
    return subprocess.check_output(["git", "rev-parse", ref], text=True).strip()


def pr_identity():
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    pr = event["pull_request"]
    announced = pr["base"]["sha"]
    tested, tree, base, head = subprocess.check_output(
        ["git", "show", "-s", "--format=%H %T %P", "HEAD"], text=True
    ).split()
    if (
        pr["base"]["ref"] != "main"
        or tested != os.environ["GITHUB_SHA"]
        or not re.fullmatch("[a-f0-9]{40}", announced)
        or head != pr["head"]["sha"]
    ):
        raise ValueError("Full validation must run on the exact PR test merge")
    # Main can advance between the webhook and GitHub generating the merge.
    # Never use the older webhook base for selection or proof reuse.
    if (
        base != announced
        and subprocess.run(
            ["git", "merge-base", "--is-ancestor", announced, base],
            timeout=15,
        ).returncode
    ):
        raise ValueError(
            "Cannot prove the PR merge base advanced from the event. "
            "Refresh the PR and check the available history."
        )
    return dict(
        number=event["number"],
        base=base,
        head=head,
        tree=tree,
    )


def fetch(path):
    return subprocess.check_output(["gh", "api", path], timeout=30)


def api(path):
    return json.loads(fetch(path))


def latest_run(repo, head):
    result = api(
        f"repos/{repo}/actions/workflows/full-validation.yml/runs"
        f"?event=pull_request&head_sha={head}&per_page=100"
    )
    runs = result["workflow_runs"]
    if (
        not runs
        or len(runs) != result["total_count"]
        or len({run["run_number"] for run in runs}) != len(runs)
        or len({run["id"] for run in runs}) != len(runs)
    ):
        raise ValueError("Missing or incomplete PR run history")
    # Never search backwards for a passing run after a failure or cancellation.
    run = max(runs, key=lambda item: item["run_number"])
    if (
        any(
            type(run[key]) is not int or run[key] <= 0
            for key in ("id", "run_number", "run_attempt")
        )
        or run["event"] != "pull_request"
        or run["path"] != WORKFLOW
        or run["repository"]["full_name"] != repo
        or run["head_repository"]["full_name"] != repo
        or run["head_sha"] != head
    ):
        raise ValueError("Unexpected Full validation source")
    return run


def readiness(repo, run):
    number, attempt = run["id"], run["run_attempt"]
    prefix = f"repos/{repo}/actions"
    jobs = api(f"{prefix}/runs/{number}/attempts/{attempt}/jobs?per_page=100")
    (gate,) = [j for j in jobs["jobs"] if j["name"] == "CI readiness"]
    if (
        jobs["total_count"] != len(jobs["jobs"])
        or gate["run_id"] != number
        or gate["run_attempt"] != attempt
        or gate["head_sha"] != run["head_sha"]
        or gate.get("status") != "completed"
        or gate["conclusion"] != "success"
    ):
        raise ValueError("CI readiness did not pass on the latest attempt")
    name = f"ci-readiness-{number}-{attempt}"
    listing = api(f"{prefix}/runs/{number}/artifacts?name={name}")
    (artifact,) = listing["artifacts"]
    if (
        listing["total_count"] != 1
        or artifact["name"] != name
        or artifact["expired"]
        or artifact["workflow_run"]["id"] != number
        or artifact["workflow_run"].get("head_sha") != run["head_sha"]
        or not 0 < artifact["size_in_bytes"] <= 1024 * 1024
    ):
        raise ValueError("Missing or invalid readiness artifact")
    # Treat PR artifacts strictly as data. Never extract files or run PR commands.
    data = fetch(f"{prefix}/artifacts/{artifact['id']}/zip")
    with ZipFile(BytesIO(data)) as archive:
        if (
            archive.namelist().count("metrics.json") != 1
            or archive.getinfo("metrics.json").file_size > 65536
        ):
            raise ValueError("Invalid readiness report")
        return json.loads(archive.read("metrics.json"))


class Superseded(ValueError):
    """A newer revision owns delivery."""


class ChangedBase(ValueError):
    """A valid run for the same PR tested an older ancestor of main."""


def verify(repo, sha, before, tree, *, wait=False):
    pulls = api(f"repos/{repo}/commits/{sha}/pulls")
    if not pulls and wait:
        # The push event can arrive before the merged PR is indexed.
        time.sleep(10)
        pulls = api(f"repos/{repo}/commits/{sha}/pulls")
    if pulls == []:
        return None  # Indexing lag and a direct push are indistinguishable.
    (pr,) = [
        p
        for p in pulls
        if p["merged_at"]
        and p["merge_commit_sha"] == sha
        and p["base"]["ref"] == "main"
    ]
    head = pr["head"]["sha"]
    if (
        pr["head"]["repo"]["full_name"] != repo
        or pr["base"]["repo"]["full_name"] != repo
    ):
        raise ValueError("Cross-repository validation cannot qualify deployment")
    run = latest_run(repo, head)
    started = time.monotonic()
    while wait and run["status"] != "completed":
        if time.monotonic() - started >= 1200:
            raise ValueError(
                "PR proof still pending. Check readiness, then dispatch deploy on current main."
            )
        print(f"Waiting for Full validation run {run['id']}", flush=True)
        time.sleep(30)
        if api(f"repos/{repo}/git/ref/heads/main")["object"]["sha"] != sha:
            raise Superseded
        run = latest_run(repo, head)
    if run["status"] != "completed" or run["conclusion"] != "success":
        raise ValueError(f"Full validation run {run['id']} has not passed")
    report = readiness(repo, run)
    tested = report["tested_sha"]
    tested_base, tested_tree = report["pr"]["base"], report["pr"]["tree"]
    expected = dict(number=pr["number"], base=tested_base, head=head, tree=tested_tree)
    if (
        report["schema"] != 1
        or report["event"] != "pull_request"
        or report["overall"] != "PASS"
        or report["errors"] != []
        or report["run_id"] != str(run["id"])
        or report["run_attempt"] != str(run["run_attempt"])
        or report["pr_head_sha"] != head
        or report["pr"] != expected
        or report["check_status"] != dict.fromkeys(LANES, "PASS")
        or report["evidence_status"] != dict.fromkeys(LANES, "PASS")
        or not all(
            re.fullmatch("[a-f0-9]{40}", value)
            for value in (tested, tested_base, tested_tree, before, tree)
        )
    ):
        raise ValueError("PR readiness does not cover this merge and run attempt")
    merge = api(f"repos/{repo}/git/commits/{tested}")
    if (
        merge["sha"] != tested
        or merge["tree"]["sha"] != tested_tree
        or [p["sha"] for p in merge["parents"]] != [tested_base, head]
    ):
        raise ValueError("Test merge parents or tree differ from the main push")
    if tested_base != before:
        comparison = api(f"repos/{repo}/compare/{tested_base}...{before}?per_page=1")
        if (
            comparison["status"] != "ahead"
            or comparison["merge_base_commit"]["sha"] != tested_base
        ):
            raise ValueError("Tested base is not an ancestor of the push base")
        raise ChangedBase
    if tested_tree != tree:
        raise ValueError("Unexpected merge resolution on the tested base")
    return dict(
        **expected, sha=sha, tested=tested, run=run["id"], attempt=run["run_attempt"]
    )


def main():
    sha = os.environ["GITHUB_SHA"]
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    if (
        os.environ["GITHUB_EVENT_NAME"] != "push"
        or os.environ["GITHUB_REF"] != "refs/heads/main"
        or git("HEAD") != sha
        or event["after"] != sha
    ):
        raise ValueError("Expected the pushed main checkout")
    repo = os.environ["GITHUB_REPOSITORY"]
    tip = api(f"repos/{repo}/git/ref/heads/main")["object"]["sha"]
    if not re.fullmatch("[a-f0-9]{40}", tip):
        raise ValueError("Missing main revision")
    if tip != sha:
        output, message = (
            "superseded=true",
            "Superseded before validation. Follow the newest main run.",
        )
    else:
        try:
            started = time.monotonic()
            proof = verify(repo, sha, event["before"], git("HEAD^{tree}"), wait=True)
        except Superseded:
            output, message = (
                "superseded=true",
                "Main advanced during validation. Follow the latest run.",
            )
        except ChangedBase:
            output = ""
            message = "Main advanced since PR testing. Running fresh Full validation with supplemental SQL on combined main."
        else:
            if proof:
                output = "proof=" + json.dumps(proof, separators=(",", ":"))
                message = f"Reusing Full validation run {proof['run']} attempt {proof['attempt']} for PR #{proof['number']}. Tested {proof['tested']}, merged {sha}, identical tree {proof['tree']}."
            else:
                output = ""
                message = "No associated pull request found. Running fresh Full validation with supplemental SQL on main."
        message += (
            f" Proof lookup including wait took {time.monotonic() - started:.1f}s."
        )
    if output:
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as stream:
            print(output, file=stream)
    print(message)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as stream:
        print(message, file=stream)


if __name__ == "__main__":
    main()
