"""Exercise scanner and reporter CLIs together with disposable Docker and Security responses."""

import base64
from datetime import UTC, datetime
import gzip
import json
from pathlib import Path
import subprocess

import pytest

from tests.test_ci_image_advisories import DB, IMAGE, SHA, hit, manifest, report, sarif

scan = sarif.scan
MATCH = dict(hit(version="1"), PkgName="libc6", FixedVersion="")


class Workflow:
    def __init__(self, root):
        self.summary = root / "summary"
        self.directory = root / "scan"
        self.updated = datetime.now(UTC).isoformat()
        self.match = MATCH
        self.previous = sarif.sarif([("postgres", MATCH)])
        self.posts = []
        self.tip = SHA
        self.status = "complete"
        self.targets = []
        self.fault = None

    def run(self, *args, **kwargs):
        roles = manifest()["images"]
        if args[0] == "git":
            return SHA
        if args[-1] == "deploy/image-inputs.py":
            return "\n".join(t["role"] + " " + t["inputs"] for t in roles)
        assert args[0] == "docker"
        if "--download-db-only" in args:
            mount = args[args.index("--mount") + 1]
            db = Path(mount.split("source=")[1].split(",")[0]) / "cache/db"
            db.mkdir(parents=True)
            (db / "metadata.json").write_text(
                json.dumps(dict(Version=2, UpdatedAt=self.updated))
            )
            (db / "trivy.db").write_bytes(b"test database")
        elif "inspect" in args:
            for t in roles:
                if t["role"] in args[4] or args[-1] == t["role"]:
                    return "sha256:" + t["inputs"]
            return IMAGE
        elif "--offline-scan" in args:
            baseline = len(self.targets) == 6 and self.fault == "compare"
            name = "postgres" if baseline else scan.TARGETS[len(self.targets) % 6]
            self.targets.append(name)
            data = report()
            if name in scan.ROLES:
                if self.fault == "scanner":
                    raise subprocess.CalledProcessError(1, "private evidence")
                if self.fault == "partial":
                    data["Results"].pop()
                labels = data["Metadata"]["ImageConfig"]["config"]["Labels"]
                labels["dev.dock108.predict.role"] = name
                labels["dev.dock108.predict.inputs"] = roles[scan.ROLES.index(name)][
                    "inputs"
                ]
            elif name == "base-uv":
                data["Results"] = [
                    dict(
                        Type="rustbinary",
                        Target=t,
                        Packages=[dict(Name=t, Version="1")],
                    )
                    for t in ("uv", "uvx")
                ]
            elif name == "postgres":
                data["Results"] = [
                    dict(
                        Type="debian",
                        Packages=[
                            dict(Name=t, Version="1")
                            for t in ("libc6", "postgresql-16")
                        ],
                        Vulnerabilities=[MATCH]
                        if baseline
                        else [self.match]
                        if self.match
                        else [],
                    ),
                    dict(
                        Type="gobinary",
                        Packages=[dict(Name="github.com/tianon/gosu", Version="1")],
                    ),
                ]
            return json.dumps(data)
        return ""

    def api(self, path, body=None, *, as_sarif=False):
        if path.startswith("git/"):
            return {"object": {"sha": self.tip}}
        if path.startswith("code-scanning/analyses?"):
            if self.previous is None:
                raise subprocess.CalledProcessError(1, "private evidence")
            return [
                dict(
                    tool={"name": sarif.TOOL},
                    error="",
                    ref="refs/heads/main",
                    category=sarif.CATEGORY,
                    id=7,
                    results_count=len(self.previous["runs"][0]["results"]),
                )
            ]
        if as_sarif:
            assert path == "code-scanning/analyses/7"
            return self.previous
        if body:
            assert path == "code-scanning/sarifs"
            self.posts.append(
                json.loads(gzip.decompress(base64.b64decode(body["sarif"])))
            )
            return {"id": "fixture"}
        assert path == "code-scanning/sarifs/fixture"
        if self.status == "complete":
            self.previous = self.posts[-1]
        return {"processing_status": self.status}

    def render(self, *args):
        self.summary.write_text("")
        return sarif.main(["--directory", str(self.directory), *map(str, args)])


@pytest.fixture
def job(monkeypatch, tmp_path, capsys):
    workflow = Workflow(tmp_path)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("TRIVY_DB_DIGEST", DB)
    monkeypatch.setenv("GITHUB_SHA", SHA)
    monkeypatch.setenv("GITHUB_REPOSITORY", sarif.REPO)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(workflow.summary))
    for role in scan.ROLES:
        monkeypatch.setenv(f"PREDICT_{role.upper()}_IMAGE", role)
    monkeypatch.setattr(scan, "run", workflow.run)
    monkeypatch.setattr(scan, "exported_config_id", lambda _: IMAGE)
    monkeypatch.setattr(scan, "verify_installed", lambda *_: None)
    monkeypatch.setattr(scan, "changed_inputs", lambda *_: [])
    monkeypatch.setattr(sarif, "api", workflow.api)
    yield workflow
    public = (
        workflow.summary.read_text()
        + (workflow.directory / "metrics.json").read_text()
        + "".join(capsys.readouterr())
    )
    for value in (
        "private evidence",
        MATCH["PkgName"],
        MATCH["VulnerabilityID"],
        "private-fix",
    ):
        assert value not in public


@pytest.mark.parametrize("mode", ["preview", "refresh", "release"])
@pytest.mark.parametrize("fault", [None, "stale", "future", "scanner", "partial"])
def test_job_evidence_before_publication(job, mode, fault, monkeypatch, capsys):
    job.fault = fault
    job.match = None
    if fault == "stale":
        job.updated = "2001-01-01T00:00:00Z"
    if fault == "future":
        job.updated = "2099-01-01T00:00:00Z"
    if mode == "release":
        monkeypatch.setenv("RELEASE_MANIFEST", json.dumps(manifest()))
    local = mode == "preview"
    if local:
        monkeypatch.setenv("GITHUB_REF", "refs/pull/1/merge")
    code = scan.main(
        output=job.directory,
        local=local,
        compare_base=SHA if local else None,
        published_inputs=mode == "refresh",
    )
    summary = job.summary.read_text()
    if fault:
        assert code == 1 and "unavailable" in summary and "clear" not in summary
        assert "::error::" in capsys.readouterr().out
        assert job.render("--publish") == 1
        assert not job.posts
    else:
        assert code == 0 and "clear" in summary
        assert job.targets == list(scan.TARGETS)
        assert job.render(*([] if local else ["--publish"])) == 0
        assert "0 critical, 0 high" in job.summary.read_text()
        assert len(job.posts) == int(not local)
        if local:
            assert "No comparison for unchanged pins" in job.summary.read_text()
        else:
            assert not job.previous["runs"][0]["results"]


def test_fix_only_change_reaches_reviewer_once_then_stays_in_security(job, capsys):
    job.match = dict(MATCH, FixedVersion="private-fix")
    assert scan.main(output=job.directory, published_inputs=True) == 0
    for expected in (1, 0):
        assert job.render("--publish") == 0
        output = capsys.readouterr().out
        assert output.count("::warning::") == expected
        assert "private-fix" not in output
        summary = job.summary.read_text()
        if expected:
            assert "new fix candidate" in summary and "Database" in summary
        else:
            assert "No new action" in summary
        assert "private-fix" in json.dumps(job.previous)
    assert job.posts[0] == job.posts[1]


@pytest.mark.parametrize("fault", ["stale", "tampered", "superseded", "rejected"])
def test_failed_publication_and_refresh_recovery(job, fault, tmp_path):
    job.match = dict(MATCH, FixedVersion="private-fix")
    previous = job.previous
    assert scan.main(output=job.directory, published_inputs=True) == 0
    if fault == "stale":
        path = job.directory / "metrics.json"
        data = json.loads(path.read_text())
        data["database_metadata"]["UpdatedAt"] = "2001-01-01T00:00:00Z"
        path.write_text(json.dumps(data))
    elif fault == "tampered":
        path = job.directory / "postgres.json"
        path.write_text(path.read_text().replace("private-fix", ""))
    elif fault == "superseded":
        job.tip = "b" * 40
    else:
        job.status = "failed"
    assert job.render("--publish") == 1
    assert "without repeating deployment" in job.summary.read_text()
    assert len(job.posts) == int(fault == "rejected")
    assert job.previous is previous
    job.tip, job.status = SHA, "complete"
    job.directory = tmp_path / "refresh"
    assert scan.main(output=job.directory, published_inputs=True) == 0
    assert job.render("--publish") == 0
    assert "private-fix" in json.dumps(job.previous)


def test_offline_review_and_expiry_never_affect_publication(
    job, tmp_path, monkeypatch, capsys
):
    assert scan.main(output=job.directory, published_inputs=True) == 0
    path = tmp_path / "review.json"
    decision = dict(
        target="postgres",
        id=MATCH["VulnerabilityID"],
        package="libc6",
        version="1",
        severity="HIGH",
        fix="",
        owner="private evidence",
        status="monitor",
        rationale="private evidence",
        triggers="private evidence",
    )
    for expiry, expected in (("2099", 0), ("2001", 1)):
        path.write_text(
            json.dumps(
                {"decisions": [dict(decision, expires=expiry + "-01-01T00:00:00Z")]}
            )
        )
        assert job.render("--review", path) == 0
        assert ("expired" in job.summary.read_text()) == bool(expected)
        output = capsys.readouterr().out
        assert (
            output.count("::warning::") == expected and "private evidence" not in output
        )
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert job.render("--review", path) == 1
    assert job.render("--review", path, "--publish") == 1
    assert not job.posts
    job.previous = None
    assert job.render("--publish") == 0
    assert (
        "unknown" in job.summary.read_text()
        and "No new action" not in job.summary.read_text()
    )
    assert job.render("--publish", "--inventory-only") == 0
    assert job.posts[0] == job.posts[1]


def test_historical_evidence_only_compares_same_pin_and_never_publishes(job, tmp_path):
    job.updated = "2001-01-01T00:00:00Z"
    before = tmp_path / "previous"
    assert scan.main(output=before, published_inputs=True, historical=True) == 0
    job.match = dict(MATCH, FixedVersion="private-fix")
    assert scan.main(output=job.directory, published_inputs=True, historical=True) == 0
    assert job.render("--publish") == 1 and not job.posts
    assert job.render("--previous", before) == 0
    assert "Historical comparison only" in job.summary.read_text()
    assert "new fix candidate" in job.summary.read_text()
    path = before / "metrics.json"
    data = json.loads(path.read_text())
    data["database_sha256"] = "c" * 64
    path.write_text(json.dumps(data))
    assert job.render("--previous", before) == 1


def test_read_only_preview_compares_fix_without_copying_the_backlog(
    job, monkeypatch, capsys
):
    job.match = dict(MATCH, FixedVersion="private-fix")
    job.fault = "compare"
    monkeypatch.setattr(
        scan,
        "changed_inputs",
        lambda *_: [dict(target="postgres", digest=DB, status="unavailable")],
    )
    monkeypatch.setenv("GITHUB_REF", "refs/pull/1/merge")
    monkeypatch.setattr(sarif, "api", lambda *_: pytest.fail("Unexpected API access"))
    assert scan.main(output=job.directory, local=True, compare_base=SHA) == 0
    assert job.targets == [*scan.TARGETS, "postgres"]
    assert job.render() == 0
    assert (
        "1 retained" in job.summary.read_text()
        and "new fix candidate" in job.summary.read_text()
    )
    assert capsys.readouterr().out.count("::warning::") == 1
    assert job.render("--publish") == 1


@pytest.mark.parametrize(
    "message",
    [
        "Trivy HIGH. legacy",
        "Trivy HIGH. Package groups: 2\nHIGH example 1 [postgres]",
        "Trivy HIGH. Package groups: 1\nCRITICAL example 1 [postgres]",
    ],
)
def test_lossy_previous_analysis_means_unknown_without_losing_upload(job, message):
    job.previous["runs"][0]["results"][0]["message"]["text"] = message
    assert scan.main(output=job.directory, published_inputs=True) == 0
    assert job.render("--publish") == 0
    assert len(job.posts) == 1
    assert "comparison unavailable" in job.summary.read_text()
