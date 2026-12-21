"""Fast releases refuse stale, misidentified and over-budget server handoffs."""

from pathlib import Path
from hashlib import sha256
from runpy import run_path
from types import SimpleNamespace
import json
import os
import sys
import time

import pytest


module = run_path(str(Path(__file__).resolve().parents[1] / "deploy/fast-release.py"))
SHA = "a" * 40
REPOSITORY = module["REPOSITORY"]


@pytest.fixture
def release(tmp_path, monkeypatch):
    for key, value in dict(
        RELEASE_SHA=SHA,
        RELEASE_SELECTION=json.dumps({"head": SHA}),
        GITHUB_REPOSITORY="dock108dev/predict",
        GITHUB_ACTOR="fixture",
        GH_TOKEN="fixture-token",
        HETZNER_DEPLOY_ENABLED="true",
        SSH_HOST="fixture.invalid",
        SSH_KEY="fixture-key",
        SSH_KNOWN_HOSTS="fixture-known-host",
    ).items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("PREDICT_CICD_STARTED", raising=False)
    monkeypatch.delenv("RELEASE_PUBLISH_ONLY", raising=False)
    monkeypatch.delenv("RELEASE_SCHEMA_MAINTENANCE", raising=False)

    class Fixture(module["Release"]):
        def __init__(self):
            super().__init__(tmp_path)
            self.commands = []
            self.requests = []
            self.tips = [SHA, SHA]
            self.checkout = SHA

        def run(self, command, **kwargs):
            self.commands.append(command)
            if command[0] == "ssh":
                request = kwargs["stdin"].splitlines()
                self.requests.append(kwargs["stdin"])
                digests = " ".join(line.split()[0] for line in request[4:7])
                (self.directory / "server-release.log").write_text(
                    f"PREDICT_RELEASE_DEPLOYED {request[1]} {digests}\n"
                )
            if command[:2] == ["git", "rev-parse"]:
                value = self.checkout
            elif command[:2] == ["gh", "api"]:
                value = self.tips.pop(0)
            elif command == [sys.executable, "deploy/image-inputs.py"]:
                value = "\n".join(role + " " + "b" * 64 for role in module["ROLES"])
            elif command == ["python", "scripts/ci/fast_checks.py"]:
                value = "focused checks passed"
            else:
                assert (
                    command[:2] in (["docker", "login"], ["bash", "deploy/smoke.sh"])
                    or command[0] == "ssh"
                )
                value = ""
            return SimpleNamespace(returncode=0, stdout=value)

        def proxy(self):
            pass

        def build(self, role, fingerprint):
            return dict(role=role, tag=role, inputs=fingerprint)

        def publish(self, image):
            return dict(image, digest=REPOSITORY + "@sha256:" + "c" * 64)

    return Fixture()


def test_missing_validation_stops_before_registry_login(release, monkeypatch):
    monkeypatch.delenv("RELEASE_SELECTION")
    monkeypatch.delenv("RELEASE_PR_PROOF", raising=False)
    with pytest.raises(ValueError, match="PR proof or a focused selection"):
        release.execute()
    assert release.commands == [["git", "rev-parse", "HEAD"]]


def test_checked_revision_must_match_checkout_before_any_release(release):
    release.checkout = "b" * 40
    with pytest.raises(ValueError, match="Checkout"):
        release.execute()
    assert len(release.commands) == 1


@pytest.mark.parametrize("tips", [["b" * 40], [SHA, "b" * 40]])
@pytest.mark.parametrize("maintenance", [False, True])
def test_main_advancing_before_build_or_handoff_never_contacts_server(
    release, tips, maintenance
):
    release.schema_maintenance = maintenance
    release.result["schema_maintenance"] = maintenance
    release.tips = list(tips)
    release.execute()
    if release.result["status"] == "PASS":
        release.handoff(dict(release.result))
    assert release.result["status"] == "SKIPPED"
    assert not release.result["deployed"]
    assert not any(command[0] == "ssh" for command in release.commands)


def test_publish_only_has_no_server_or_main_requirement(release, monkeypatch):
    for name in module["SSH_VARIABLES"]:
        monkeypatch.delenv(name)
    release.publish_only = True
    release.execute()
    assert release.result["status"] == "PASS"
    assert not release.result["deployed"]
    assert not any(command[0] in ("ssh", "gh") for command in release.commands)
    assert ["python", "scripts/ci/fast_checks.py"] in release.commands


def test_current_checked_revision_hands_only_pinned_manifest_to_server(release):
    release.execute()
    assert not release.requests and not release.result["deployed"]
    release.handoff(dict(release.result))
    assert release.result["status"] == "PASS" and release.result["deployed"]
    assert sum(command[0] == "ssh" for command in release.commands) == 1
    assert len(release.result["images"]) == 3
    assert release.requests[0].startswith("predict-images-fast-v2\n" + SHA + "\n")


@pytest.mark.parametrize(
    ("host_message", "expected"),
    [
        (
            "Schema maintenance required; current services unchanged. "
            "Use the full maintenance release for backup and migration.",
            "schema_maintenance=true",
        ),
        (
            "Fast release could not verify the existing schema; current services unchanged.",
            "server-release failed with exit 1",
        ),
    ],
)
def test_fast_release_reports_confirmed_pending_schema(
    release, monkeypatch, host_message, expected
):
    def run(command, *, stderr, **_):
        assert command == ["ssh"]
        stderr.write((host_message + "\n").encode())
        return SimpleNamespace(returncode=1, stdout="")

    monkeypatch.setattr("subprocess.run", run)
    with pytest.raises(RuntimeError, match=expected):
        module["Release"].run(release, ["ssh"], name="server-release")


def test_schema_maintenance_sends_checked_full_protocol_past_fast_budget(release):
    release.schema_maintenance = True
    release.result["schema_maintenance"] = True
    release.started = int(time.time()) - 120
    release.execute()
    release.handoff(dict(release.result))
    assert release.result["status"] == "PASS" and release.result["deployed"]
    assert ["python", "scripts/ci/fast_checks.py"] in release.commands
    (request,) = release.requests
    assert request.splitlines() == [
        "predict-images-v2",
        SHA,
        "fixture",
        "fixture-token",
        *(
            image["digest"] + " " + image["inputs"]
            for image in release.result["images"]
        ),
        "predict-guard-v1 " + guard_binding(release),
    ]


def guard_binding(release):
    handler = Path(__file__).resolve().parents[1] / "deploy/release.sh"
    return " ".join(
        [
            SHA,
            sha256(handler.read_bytes()).hexdigest(),
            *(i["digest"] for i in release.result["images"]),
        ]
    )


@pytest.mark.parametrize(
    "outcome",
    [
        "success",
        "stale",
        "wrong-sha",
        "wrong-image",
        "missing-refusal",
        "mixed",
        "disconnect",
        "second-failure",
    ],
)
def test_handoff_restarts_only_after_bound_guard_receipt(release, outcome):
    release.execute()
    prepared = dict(release.result)
    release.result.update(status="FAIL", deployed=False)
    release.tips.append("e" * 40 if outcome == "stale" else SHA)
    original_run = release.run
    receipt = "PREDICT_DATABASE_GUARD_INSTALLED " + guard_binding(release)
    guard_log = release.directory / "server-guard.log"

    def run(command, **kwargs):
        result = original_run(command, **kwargs)
        if command[0] != "ssh":
            return result
        if len(release.requests) > 1:
            assert kwargs.get("check", True)
            if outcome == "second-failure":
                raise RuntimeError("failed after guard")
            return result
        assert not kwargs["check"]
        line = receipt
        if outcome == "wrong-sha":
            line = receipt.replace(SHA, "b" * 40)
        if outcome == "wrong-image":
            line = receipt[:-1] + "d"
        if outcome == "mixed":
            line = "PREDICT_RELEASE_DEPLOYED another-release\n" + line
        if outcome != "missing-refusal":
            line += "\nManaged host configuration validation failed; no services or installed configuration changed."
        (release.directory / "server-release.log").write_text(line + "\n")
        return SimpleNamespace(returncode=255 if outcome == "disconnect" else 1)

    release.run = run
    if outcome in ("success", "stale"):
        release.handoff(prepared)
        assert release.result["status"] == (
            "PASS" if outcome == "success" else "SKIPPED"
        )
        assert release.result["installed_database_guard"] in receipt
        assert receipt in guard_log.read_text()
    else:
        with pytest.raises(RuntimeError, match="failed"):
            release.handoff(prepared)
    assert release.result["deployed"] == (outcome == "success")
    if outcome in ("success", "second-failure"):
        assert len(release.requests) == 2
        assert (
            release.requests[0]
            == release.requests[1] + f"predict-guard-v1 {guard_binding(release)}\n"
        )
    else:
        assert len(release.requests) == 1


@pytest.mark.parametrize("change", ["sha", "inputs", "digest", "role"])
def test_handoff_rejects_manifest_that_does_not_match_checked_roles(release, change):
    release.execute()
    prepared = json.loads(json.dumps(release.result))
    if change == "sha":
        prepared["sha"] = "b" * 40
    else:
        prepared["images"][0][change] = "f" * 64
    with pytest.raises(ValueError, match="checked|Checked"):
        release.handoff(prepared)
    assert not release.requests


@pytest.mark.parametrize("outcome", ["superseded", "wrong-digest"])
def test_handoff_requires_authoritative_host_receipt(release, outcome):
    release.execute()
    original_run = release.run

    def run(command, **kwargs):
        result = original_run(command, **kwargs)
        if command[0] == "ssh":
            receipt = (
                f"PREDICT_RELEASE_SUPERSEDED {SHA}"
                if outcome == "superseded"
                else f"PREDICT_RELEASE_DEPLOYED {SHA} wrong-digests"
            )
            (release.directory / "server-release.log").write_text(receipt + "\n")
        return result

    release.run = run
    if outcome == "superseded":
        release.handoff(dict(release.result))
        assert release.result["status"] == "SKIPPED"
        assert release.result["host_unchanged"]
    else:
        with pytest.raises(RuntimeError, match="Host did not confirm"):
            release.handoff(dict(release.result))
    assert not release.result["deployed"]


def test_ssh_sentinel_cannot_enter_worker_environment_or_artifacts(
    release, monkeypatch, tmp_path
):
    monkeypatch.chdir(tmp_path)
    environments = []
    for name in module["SSH_VARIABLES"]:
        monkeypatch.setenv(name, "fixture-ssh-sentinel")

    def run(command, *, env, stderr, **kwargs):
        environments.append(env)
        # Model a subprocess that prints the environment inherited by the command.
        stderr.write(
            " ".join(env.get(name, "") for name in module["SSH_VARIABLES"]).encode()
        )
        return SimpleNamespace(returncode=0, stdout="synthetic execution")

    monkeypatch.setattr("subprocess.run", run)
    parent = module["Release"].run
    for command, name in (
        (["git"], "checkout"),
        (["python"], "focused-checks"),
        (["bash"], "private-proxy"),
        (["docker"], "web-build"),
        (["docker"], "web-publish"),
        (["ssh"], "server-release"),
    ):
        parent(release, command, name=name, env=os.environ)
    release.report()
    assert len(environments) == 6
    assert all(not (set(module["SSH_VARIABLES"]) & env.keys()) for env in environments)
    for artifact in tmp_path.rglob("*"):
        if artifact.is_file():
            assert b"fixture-ssh-sentinel" not in artifact.read_bytes()


def test_only_fast_preparation_uses_the_preparation_deadline(release, monkeypatch):
    deadlines = []

    def run(command, *, timeout, **_):
        deadlines.append(timeout)
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr("subprocess.run", run)
    module["Release"].run(release, ["docker"], name="web-build")
    module["Release"].run(release, ["ssh"], name="server-release")
    release.schema_maintenance = True
    module["Release"].run(release, ["ssh"], name="server-release")
    assert 0 < deadlines[0] <= module["PREPARATION_BUDGET_SECONDS"]
    assert deadlines[1:] == [None, None]


def test_publish_only_and_maintenance_are_rejected_before_runner_work(release):
    release.schema_maintenance = release.publish_only = True
    with pytest.raises(ValueError, match="cannot run together"):
        release.execute()
    assert not release.commands and not release.requests


@pytest.mark.parametrize("stage", ["proxy", "publish"])
def test_parallel_candidate_failure_never_contacts_server(release, stage):
    def fail(*args, **kwargs):
        raise RuntimeError("candidate failed")

    setattr(release, stage, fail)
    with pytest.raises(RuntimeError, match="candidate failed"):
        release.execute()
    assert not release.requests
    assert not release.result["deployed"]


def test_failed_focused_checks_never_send_a_server_request(release):
    original_run = release.run

    def run(command, **kwargs):
        if command == ["python", "scripts/ci/fast_checks.py"]:
            release.commands.append(command)
            raise RuntimeError("focused checks failed")
        return original_run(command, **kwargs)

    release.run = run
    with pytest.raises(RuntimeError, match="focused checks failed"):
        release.execute()
    assert not release.requests
    assert not release.result["deployed"]
    assert "checks" in release.phases


def test_budget_exhaustion_refuses_before_starting_image_work(release):
    release.started = int(time.time()) - 100
    with pytest.raises(RuntimeError, match="existing server was not changed"):
        release.execute()
    assert not any(command[0] in ("docker", "ssh") for command in release.commands)


def test_cached_role_input_mismatch_refuses_reuse(release):
    release.run = lambda command, **kwargs: SimpleNamespace(
        returncode=0, stdout="wrong-role wrong-inputs"
    )
    with pytest.raises(ValueError, match="identity mismatch"):
        module["Release"].build(release, "web", "b" * 64)


@pytest.mark.parametrize(
    "values",
    [
        [],
        ["other.invalid@sha256:" + "a" * 64],
        [REPOSITORY + "@sha256:" + c * 64 for c in "ab"],
    ],
)
def test_only_one_exact_repository_digest_can_authorize_a_role(values):
    with pytest.raises(ValueError, match="exactly one"):
        module["image_digest"](values)


def test_elapsed_budget_uses_runner_start_including_setup():
    assert module["remaining"](100, now=125) == 85
