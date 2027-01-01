"""Full PR validation may qualify an identical main tree without rerunning pytest."""

from io import BytesIO
import json
import subprocess
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from tests.ci_support import load

ROOT = Path(__file__).resolve().parents[1]
REPO = "owner/predict"
SHA, BASE, HEAD, TESTED, TREE = (x * 40 for x in "abcde")


@pytest.fixture
def candidate(monkeypatch):
    tool = load("pr_validation")
    repo = dict(full_name=REPO)
    pr = dict(
        number=31,
        merged_at="today",
        merge_commit_sha=SHA,
        base=dict(ref="main", repo=repo, sha=BASE),
        head=dict(repo=repo, sha=HEAD),
    )
    run = dict(
        id=105,
        run_attempt=2,
        run_number=11,
        head_sha=HEAD,
        repository=repo,
        head_repository=repo,
        event="pull_request",
        path=tool.WORKFLOW,
        status="completed",
        conclusion="success",
    )
    gate = dict(
        name="CI readiness",
        status="completed",
        run_id=105,
        run_attempt=2,
        head_sha=HEAD,
        conclusion="success",
    )
    artifact = dict(
        id=22,
        name="ci-readiness-105-2",
        expired=False,
        workflow_run=dict(id=105, head_sha=HEAD),
        size_in_bytes=4096,
    )
    report = dict(
        schema=1,
        run_id="105",
        run_attempt="2",
        event="pull_request",
        overall="PASS",
        errors=[],
        tested_sha=TESTED,
        pr_head_sha=HEAD,
        pr=dict(number=31, base=BASE, head=HEAD, tree=TREE),
        check_status=dict.fromkeys(tool.LANES, "PASS"),
        evidence_status=dict.fromkeys(tool.LANES, "PASS"),
    )
    merge = dict(
        sha=TESTED, tree=dict(sha=TREE), parents=[dict(sha=BASE), dict(sha=HEAD)]
    )
    runs = [run, dict(run, id=104, run_number=10)]
    responses = {
        f"commits/{SHA}/pulls": [pr],
        f"actions/workflows/full-validation.yml/runs?event=pull_request&head_sha={HEAD}&per_page=100": dict(
            workflow_runs=runs, total_count=2
        ),
        "actions/runs/105/attempts/2/jobs?per_page=100": dict(
            jobs=[gate], total_count=1
        ),
        "actions/runs/105/artifacts?name=ci-readiness-105-2": dict(
            artifacts=[artifact], total_count=1
        ),
        f"git/commits/{TESTED}": merge,
    }

    def fetch(url):
        path = url.removeprefix(f"repos/{REPO}/")
        if path == "actions/artifacts/22/zip":
            stream = BytesIO()
            with ZipFile(stream, "w") as archive:
                archive.writestr("metrics.json", json.dumps(report))
            return stream.getvalue()
        return json.dumps(responses[path]).encode()

    monkeypatch.setattr(tool, "fetch", fetch)
    return SimpleNamespace(
        tool=tool,
        run=run,
        pr=pr,
        report=report,
        gate=gate,
        artifact=artifact,
        merge=merge,
        responses=responses,
    )


def test_pr_records_real_parents_and_tree(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=CI", "-c", "user.email=ci@example.org", *args],
            text=True,
        ).strip()

    git("init", "-q")
    tree = git("write-tree")
    old = git("commit-tree", tree, "-m", "event")
    base = git("commit-tree", tree, "-p", old, "-m", "main advanced")
    head = git("commit-tree", tree, "-p", old, "-m", "PR")
    merge = git("commit-tree", tree, "-p", base, "-p", head, "-m", "test merge")
    git("update-ref", "HEAD", merge)
    event = tmp_path / "event"
    monkeypatch.setenv("GITHUB_SHA", merge)
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    tool = load("pr_validation")

    def identify(announced, revision=head):
        pr = dict(base=dict(ref="main", sha=announced), head=dict(sha=revision))
        event.write_text(json.dumps(dict(number=31, pull_request=pr)))
        return tool.pr_identity()

    expected = dict(number=31, base=base, head=head, tree=tree)
    assert identify(base) == identify(old) == expected
    for invalid in (head, "0" * 40):
        with pytest.raises(ValueError, match="Cannot prove"):
            identify(invalid)
    with pytest.raises(ValueError, match="exact PR"):
        identify(old, base)
    monkeypatch.setenv("GITHUB_SHA", head)
    with pytest.raises(ValueError, match="exact PR"):
        identify(base)


@pytest.mark.parametrize(
    "field,value",
    [
        ("run.status", "in_progress"),
        ("run.conclusion", "failure"),
        ("run.conclusion", "cancelled"),
        ("run.event", "workflow_dispatch"),
        ("run.path", ".github/workflows/advisory.yml"),
        ("run.head_repository", dict(full_name="other/repo")),
        ("run.head_sha", BASE),
        ("gate.conclusion", "skipped"),
        ("gate.run_attempt", 1),
        ("gate.status", "in_progress"),
        ("artifact.expired", True),
        ("artifact.workflow_run", dict(id=105, head_sha=BASE)),
        ("artifact.workflow_run", dict(id=104, head_sha=HEAD)),
        ("run.run_number", 10),
        ("run.id", 104),
        ("artifact.name", "ci-readiness-105-1"),
        ("pr.merge_commit_sha", HEAD),
        ("report.run_id", "104"),
        ("report.run_attempt", "1"),
        ("report.pr_head_sha", TESTED),
        ("report.event", "workflow_dispatch"),
        ("report.overall", "FAIL"),
        ("report.errors", ["missing"]),
        ("report.evidence_status", {"quality": "PASS"}),
        ("report.check_status", {}),
        ("report.pr", dict(number=30, base=BASE, head=HEAD, tree=TREE)),
        ("merge.tree", dict(sha=HEAD)),
        ("merge.parents", [dict(sha=BASE), dict(sha=SHA)]),
    ],
)
def test_never_substitute_older_or_unrelated_success(candidate, field, value):
    owner, key = field.split(".")
    getattr(candidate, owner)[key] = value
    with pytest.raises(ValueError):
        candidate.tool.verify(REPO, SHA, BASE, TREE)


def test_early_merge_waits_and_direct_push_has_no_proof(candidate, monkeypatch):
    candidate.responses["git/ref/heads/main"] = dict(object=dict(sha=SHA))
    candidate.run.update(status="in_progress", conclusion=None)
    monkeypatch.setattr(
        candidate.tool.time,
        "sleep",
        lambda _: candidate.run.update(status="completed", conclusion="success"),
    )
    proof = candidate.tool.verify(REPO, SHA, BASE, TREE, wait=True)
    assert proof["run"] == 105
    candidate.responses[f"commits/{SHA}/pulls"] = []
    assert candidate.tool.verify(REPO, SHA, BASE, TREE) is None


def test_squash_reuses_validation_and_still_checks_proxy_and_images(
    candidate, tmp_path, monkeypatch
):
    proof = candidate.tool.verify(REPO, SHA, BASE, TREE)
    assert proof == dict(
        sha=SHA,
        base=BASE,
        head=HEAD,
        tree=TREE,
        number=31,
        tested=TESTED,
        run=105,
        attempt=2,
    )
    release = run_path(str(ROOT / "deploy/fast-release.py"))
    for key, val in dict(
        RELEASE_SHA=SHA,
        RELEASE_MODE="deploy",
        GITHUB_RUN_ID="40",
        GITHUB_RUN_ATTEMPT="1",
        RELEASE_PR_PROOF=json.dumps(proof),
        GITHUB_REF="refs/heads/main",
        GITHUB_EVENT_NAME="push",
        GITHUB_ACTOR="owner",
        GITHUB_REPOSITORY=REPO,
        GH_TOKEN="fixture",
    ).items():
        monkeypatch.setenv(key, val)
    r = release["Release"](tmp_path)
    calls = []

    def run(command, *, name, **kwargs):
        calls.append(name)
        return SimpleNamespace(
            stdout={
                "checkout": SHA,
                "release-tree": TREE,
                "main-tip": SHA,
                "registry-login": "",
            }[name]
        )

    monkeypatch.setattr(r, "run", run)
    monkeypatch.setattr(r, "inputs", lambda: dict.fromkeys(release["ROLES"], "inputs"))
    monkeypatch.setattr(r, "proxy", lambda: calls.append("proxy"))
    monkeypatch.setattr(r, "build", lambda role, _: dict(role=role, cache_hit=True))
    monkeypatch.setattr(
        r,
        "publish",
        lambda image, target: dict(image, digest="verified-" + image["role"]),
    )
    monkeypatch.setattr(r, "verify_remote", lambda image: calls.append(image["digest"]))
    r.execute()
    assert r.result["pr_validation"] == proof
    assert [image["role"] for image in r.result["images"]] == list(release["ROLES"])
    assert all("verified-" + role in calls for role in release["ROLES"])
    assert "proxy" in calls and "focused-checks" not in calls
    for defect in [dict(tree=BASE), dict(sha=TESTED), dict(attempt=0)]:
        with pytest.raises(ValueError):
            r.check_pr_proof(proof | defect)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    with pytest.raises(ValueError):
        r.check_pr_proof(proof)


def test_pr_preserves_focused_sql_outside_the_four_shards():
    extra = load("pr_sql")
    lanes = load("lane_targets")
    changes = sorted(set(lanes.DA_SEPARATION_SQL) - set(lanes.REGISTERED_SQL))
    assert extra.supplemental_sql(extra.plan(ROOT, changes)["commands"]) == changes
    assert (
        extra.supplemental_sql(extra.plan(ROOT, [], broad=True)["commands"]) == changes
    )
    assert extra.supplemental_sql(extra.plan(ROOT, ["docs/CI.md"])["commands"]) == []


@pytest.mark.parametrize("unindexed", [False, True])
def test_missing_proof_needs_fresh_combined_checks(
    candidate, monkeypatch, tmp_path, unindexed
):
    newer, combined = "1" * 40, "2" * 40
    event = tmp_path / "push"
    event.write_text(json.dumps(dict(after=SHA, before=newer)))
    for key, value in dict(
        GITHUB_EVENT_NAME="push",
        GITHUB_REF="refs/heads/main",
        GITHUB_SHA=SHA,
        GITHUB_REPOSITORY=REPO,
        GITHUB_EVENT_PATH=str(event),
        GITHUB_OUTPUT=str(tmp_path / "outputs"),
        GITHUB_STEP_SUMMARY=str(tmp_path / "summary"),
    ).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(
        candidate.tool, "git", {"HEAD": SHA, "HEAD^{tree}": combined}.__getitem__
    )
    candidate.responses["git/ref/heads/main"] = dict(object=dict(sha=SHA))
    comparison = dict(status="ahead", merge_base_commit=dict(sha=BASE))
    candidate.responses[f"compare/{BASE}...{newer}?per_page=1"] = comparison
    if unindexed:
        candidate.responses[f"commits/{SHA}/pulls"] = []
        monkeypatch.setattr(candidate.tool.time, "sleep", lambda _: None)
    candidate.tool.main()
    assert not (tmp_path / "outputs").exists()
    assert "fresh" in (tmp_path / "summary").read_text()
    if unindexed:
        return
    (tmp_path / "outputs").write_text("")
    comparison["status"] = "diverged"
    with pytest.raises(ValueError):
        candidate.tool.main()
    comparison["status"] = "ahead"
    candidate.report["errors"] = ["missing"]
    with pytest.raises(ValueError):
        candidate.tool.main()
    assert not (tmp_path / "outputs").read_text()
    candidate.responses["git/ref/heads/main"]["object"]["sha"] = newer
    candidate.tool.main()
    assert (tmp_path / "outputs").read_text().strip() == "superseded=true"


def test_same_base_different_resolution_never_qualifies(candidate):
    with pytest.raises(ValueError):
        candidate.tool.verify(REPO, SHA, BASE, "1" * 40)


@pytest.mark.parametrize(
    "event, branch, parent",
    [
        ("push", "main", "Validate combined main / "),
        ("workflow_dispatch", "main", "Validate combined main / "),
        ("push", "staging", "Validate staging / "),
    ],
)
def test_combined_partial_rerun_uses_only_matching_nested_jobs(
    monkeypatch, event, branch, parent
):
    retained = load("retained_jobs")
    monkeypatch.setenv("GITHUB_REF", f"refs/heads/{branch}")
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setenv("CI_COMBINED", "true")
    monkeypatch.setenv("GITHUB_SHA", SHA)
    entries = [
        dict(name=parent + name, run_attempt=1)
        for name in (
            "Offline part (1)",
            "PostgreSQL storage / SQL migrations and boards (1)",
        )
    ]
    entries.append(dict(name="Offline part (1)", run_attempt=2))
    other = "Validate staging" if branch == "main" else "Validate combined main"
    entries.append(dict(name=f"{other} / Offline part (1)", run_attempt=2))

    def fetch(*args, **kwargs):
        return dict(
            jobs=[
                dict(row, id=i, run_id=10, head_sha=SHA)
                for i, row in enumerate(entries, 1)
            ],
            total_count=len(entries),
        )

    result = retained.execution_jobs(REPO, "10", "2", fetch)
    for row in result["jobs"]:
        for field in ("id", "run_id", "head_sha"):
            row.pop(field)
    assert result == dict(
        total_count=2,
        jobs=[
            dict(name="Offline part (1)", run_attempt=1),
            dict(
                name="PostgreSQL storage / SQL migrations and boards (1)", run_attempt=1
            ),
        ],
    )
    entries.append(entries[0])
    with pytest.raises(ValueError, match="duplicate"):
        retained.execution_jobs(REPO, "10", "2", fetch)


def test_standalone_manual_full_does_not_project_combined_jobs(monkeypatch):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("CI_COMBINED", "false")
    monkeypatch.setenv("GITHUB_SHA", SHA)
    entries = [
        dict(name="Offline part (1)", run_id=10, id=1, head_sha=SHA, run_attempt=1)
    ]
    inventory = dict(jobs=entries, total_count=1)
    assert (
        load("retained_jobs").execution_jobs(
            REPO, "10", "2", lambda *args, **kwargs: inventory
        )
        == inventory
    )
