"""Fast releases refuse stale, misidentified and over-budget server handoffs."""

from pathlib import Path
from hashlib import sha256
from runpy import run_path
from types import SimpleNamespace
import json
import os
import sys
import subprocess
import time

import pytest


module = run_path(str(Path(__file__).resolve().parents[1] / "deploy/fast-release.py"))
SHA = "a" * 40
REPOSITORY = module["REPOSITORY"]


@pytest.fixture
def release(tmp_path, monkeypatch):
    for key, value in dict(
        RELEASE_SHA=SHA,
        RELEASE_MODE="deploy",
        RELEASE_SELECTION=json.dumps(
            {"head": SHA, "broad": False, "plan_id": "e" * 64}
        ),
        GITHUB_RUN_ID="42",
        GITHUB_RUN_ATTEMPT="1",
        GITHUB_REF="refs/heads/main",
        GITHUB_EVENT_NAME="workflow_dispatch",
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
            self.tips = [SHA, SHA, SHA]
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
                    or command == ["sh", "deploy/alpine/packages.sh"]
                    or command[0] == "ssh"
                )
                value = ""
            return SimpleNamespace(returncode=0, stdout=value)

        def proxy(self):
            pass

        def verify_remote(self, image):
            pass

        def build(self, role, fingerprint):
            return dict(role=role, tag=role, inputs=fingerprint, cache_hit=True)

        def publish(self, image, target):
            key = "123"[module["ROLES"].index(image["role"])]
            return dict(image, digest=REPOSITORY + "@sha256:" + key * 64)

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


@pytest.mark.parametrize("tips", [["b" * 40], [SHA, "b" * 40], [SHA, SHA, "b" * 40]])
@pytest.mark.parametrize("maintenance", [False, True])
def test_main_advancing_before_build_or_handoff_never_contacts_server(
    release, tips, maintenance, monkeypatch
):
    if maintenance:
        monkeypatch.setenv("RELEASE_MODE", "maintenance")
        release = type(release)()
    release.tips = list(tips)
    release.execute()
    if release.result["status"] == "PASS":
        release.handoff(dict(release.result))
    assert release.result["status"] == "SKIPPED"
    assert not release.result["deployed"]
    assert not any(command[0] == "ssh" for command in release.commands)


def test_publish_only_requires_current_main_but_no_server(release, monkeypatch):
    for name in module["SSH_VARIABLES"]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("RELEASE_MODE", "publish-only")
    release = type(release)()
    release.execute()
    assert release.result["status"] == "PASS"
    assert not release.result["deployed"]
    assert not any(command[0] == "ssh" for command in release.commands)
    assert sum(command[0] == "gh" for command in release.commands) == 2
    assert release.result["publish_only"]
    assert "Published only" in release.result["reason"]
    assert ["python", "scripts/ci/fast_checks.py"] in release.commands


def test_current_checked_revision_hands_only_pinned_manifest_to_server(release):
    release.execute()
    assert not release.requests and not release.result["deployed"]
    release.handoff(dict(release.result))
    assert release.result["status"] == "PASS" and release.result["deployed"]
    assert sum(command[0] == "ssh" for command in release.commands) == 1
    assert len(release.result["images"]) == 3
    assert release.requests[0].startswith("predict-images-fast-v2\n" + SHA + "\n")


PENDING = "Schema maintenance required; current services unchanged. Use the full maintenance release for backup and migration."
UNVERIFIED = (
    "Fast release could not verify the existing schema; current services unchanged."
)
STAGING = "Staging evaluation in progress. Main handoff refused."


@pytest.mark.parametrize(
    "exit_code, response, refusal, headline",
    [
        (1, PENDING, "schema_pending", "Maintenance required"),
        (1, UNVERIFIED, "schema_unverified", "Schema unverified"),
        (1, STAGING, "staging_active", "Staging owns the host"),
        (255, STAGING, None, "Handoff uncertain"),
        (1, STAGING + "\n" + PENDING, None, "Handoff uncertain"),
        (1, "PREDICT_RELEASE_DEPLOYED stale\n" + STAGING, None, "Handoff uncertain"),
        (0, STAGING, None, "Handoff uncertain"),
        (
            1,
            "Collection continuity unavailable. Reconcile running collector with collection-enabled.",
            "collection_continuity",
            "Collection continuity unavailable",
        ),
        (
            1,
            "Collector lacks drain support. Install the first capable image in a one-time maintenance window.\n"
            "Collection continuity unavailable. No services changed. Keep the running owner and review the handoff or maintenance plan.",
            "collection_continuity",
            "one-time permit",
        ),
        (255, PENDING, None, "Handoff uncertain"),
        (1, PENDING + "\nconnection lost", None, "Handoff uncertain"),
        (1, UNVERIFIED + "\n" + PENDING, None, "Handoff uncertain"),
        (
            1,
            "PREDICT_RELEASE_DEPLOYED stale\n" + "x" * 13000 + "\n" + PENDING,
            None,
            "Handoff uncertain",
        ),
        (0, PENDING, None, "Handoff uncertain"),
        (
            1,
            "Schema changed during fast release. Refusing automatic maintenance.",
            None,
            "Handoff uncertain",
        ),
    ],
    ids=[
        "pending",
        "unverified",
        "staging",
        "staging-disconnect",
        "staging-conflict",
        "staging-after-receipt",
        "staging-wrong-exit",
        "continuity",
        "legacy-collector",
        "disconnect",
        "trailing",
        "conflict",
        "earlier-receipt",
        "missing-receipt",
        "late-change",
    ],
)
def test_refusal_stays_failed_and_only_a_clear_response_guides_recovery(
    release, monkeypatch, tmp_path, exit_code, response, refusal, headline
):
    monkeypatch.chdir(tmp_path)
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    release.execute()
    receiver = type(release)()
    original = receiver.run

    def run(command, **kwargs):
        result = original(command, **kwargs)
        if command[0] == "ssh":
            log = receiver.directory / "server-release.log"
            log.write_text("private-sentinel\n" + response + "\n")
            result.returncode = exit_code
        return result

    receiver.run = run
    with pytest.raises(RuntimeError):
        receiver.handoff(release.result)
    receiver.report(handoff=True)
    assert len(receiver.requests) == 1
    report = Path("test-results/handoff/release/metrics.json").read_text()
    metrics = json.loads(report)
    assert metrics["status"] == "FAIL" and not metrics["deployed"]
    assert "receipt" not in metrics
    assert metrics.get("refusal") == refusal
    assert metrics.get("maintenance_required", False) == (refusal == "schema_pending")
    assert metrics["handoff_uncertain"] == (refusal is None)
    assert headline in summary.read_text()
    assert "private-sentinel" not in summary.read_text() + report
    assert ("Maintenance required" in summary.read_text()) == (
        refusal == "schema_pending"
    )


def test_schema_maintenance_sends_checked_full_protocol_past_fast_budget(
    release, monkeypatch
):
    monkeypatch.setenv("RELEASE_MODE", "maintenance")
    release = type(release)()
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


@pytest.mark.parametrize(
    "override",
    [
        dict(RELEASE_MODE="validate-only"),
        dict(RELEASE_MODE=""),
        dict(RELEASE_MODE="automatic"),
        dict(RELEASE_MODE="publish-only", RELEASE_SCHEMA_MAINTENANCE="true"),
        dict(RELEASE_MODE="maintenance", RELEASE_PUBLISH_ONLY="true"),
        dict(RELEASE_MODE="maintenance", GITHUB_EVENT_NAME="push"),
        dict(GITHUB_EVENT_NAME="pull_request"),
        dict(GITHUB_REF="refs/heads/feature"),
        dict(GITHUB_REF="refs/tags/main"),
    ],
)
def test_invalid_intent_rejected_before_any_runner_work(release, monkeypatch, override):
    for key, value in override.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(ValueError, match="explicit"):
        type(release)()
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


@pytest.fixture
def registry(release):
    """Run the real publisher against isolated local tags and registry state."""
    base = module["Release"]
    release.build = base.build.__get__(release)
    release.publish = base.publish.__get__(release)
    original = release.run
    remote, local, faults, calls = {}, {}, {}, []

    def identity(role):
        key = "123"[module["ROLES"].index(role)]
        return {
            "id": "sha256:" + key * 64,
            "role": role,
            "inputs": "b" * 64,
            "digests": [REPOSITORY + "@sha256:" + key * 64],
        }

    def run(command, *, name, **kwargs):
        if command[0] != "docker" or command[1] == "login":
            return original(command, name=name, **kwargs)
        calls.append(name)
        role = name.split("-")[0]
        ref = command[-1]
        action = command[1]
        error = faults.get(name)
        if callable(error):
            error = error(ref)
        stdout = ""
        if not error:
            if action == "build":
                tag, cache = command[-4], command[-2]
                local[tag] = local[cache] = identity(role)
            elif action == "image":
                row = local[ref]
                stdout = " ".join(
                    [row["id"], row["role"], row["inputs"], json.dumps(row["digests"])]
                )
            elif action == "tag":
                local[ref] = next(
                    row for row in local.values() if row["id"] == command[2]
                )
            elif action == "push":
                remote[ref] = dict(local[ref])
            elif action == "pull":
                if ref in remote:
                    local[ref] = dict(remote[ref])
                else:
                    error = f'failed to resolve reference "{ref}": {ref}: not found'
            else:
                pytest.fail("unexpected Docker operation")
        if error:
            assert kwargs["check"] is False
            (release.directory / (name + ".log")).write_text("private-marker\n" + error)
        return SimpleNamespace(returncode=int(bool(error)), stdout=stdout)

    release.run = run
    return SimpleNamespace(
        remote=remote, local=local, calls=calls, faults=faults, identity=identity
    )


def test_partial_publication_recovers_only_missing_tags_before_one_handoff(
    release, registry, capsys
):
    registry.faults["web-tag-push"] = "error from registry: unknown blob"
    registry.faults["archive-tag-push"] = "unexpected EOF"
    release.execute()
    calls = registry.calls
    assert all(calls.count(role + "-build") == 1 for role in module["ROLES"])
    assert [name for name in calls if name.endswith("-retry")] == [
        "web-tag-retry",
        "archive-tag-retry",
    ]
    assert calls.index("collector-tag-readback") < calls.index("web-tag-retry")
    assert calls.index("web-tag-readback") < calls.index("archive-tag-retry")
    assert len(registry.remote) == 6
    assert not release.requests
    for image in release.result["images"]:
        assert [image["digest"]] == registry.remote[image["tag"]]["digests"]
    release.handoff(dict(release.result))
    assert len(release.requests) == 1 and release.result["deployed"]
    for image in release.result["images"]:
        assert set(image) == {"role", "digest", "inputs"}
    events = release.result["registry"]
    assert any(e.get("result") == "missing_blob" for e in events["web"])
    assert any(e.get("result") == "interrupted" for e in events["archive"])
    assert "private-marker" not in json.dumps(release.result) + capsys.readouterr().out


def test_interrupted_response_after_commit_and_existing_role_are_reused(
    release, registry
):
    ref = REPOSITORY + ":collector-inputs-" + "b" * 64
    registry.remote[ref] = registry.identity("collector")

    def lost_reply(ref):
        registry.remote[ref] = registry.local[ref]
        return "connection reset by peer"

    registry.faults["web-tag-push"] = lost_reply
    registry.faults["archive-cache-push"] = "unknown blob"
    release.execute()
    assert "web-tag-recheck" in registry.calls
    assert "web-tag-retry" not in registry.calls
    assert "collector-build" not in registry.calls
    assert "collector-tag-push" not in registry.calls
    assert "collector-cache-push" not in registry.calls
    assert "archive-cache-retry" in registry.calls
    assert registry.calls.count("archive-tag-push") == 1
    assert "archive-tag-retry" not in registry.calls
    assert release.result["images"][1]["cache_hit"]


@pytest.mark.parametrize(
    ("stage", "detail", "classification"),
    [
        ("lookup", "unauthorized: manifest unknown", "authentication"),
        ("lookup", "503 Service Unavailable", "unavailable"),
        ("lookup", "unknown blob", "missing_blob"),
        ("lookup", "other: not found", "unknown"),
        ("tag-push", "denied: unknown blob", "authentication"),
        ("tag-push", "429 Too Many Requests", "rate_limit"),
        ("tag-push", "connection refused", "unavailable"),
        ("tag-push", "opaque error", "unknown"),
        ("tag-readback", "manifest unknown", "absent"),
        ("tag-readback", "BLOB_UNKNOWN", "missing_blob"),
        ("cache-push", "forbidden", "authentication"),
    ],
)
def test_ambiguous_or_permanent_failures_block_recovery_and_handoff(
    release, registry, stage, detail, classification, capsys
):
    registry.faults["web-" + stage] = detail
    with pytest.raises(RuntimeError, match=classification):
        release.execute()
    assert not any(name.endswith("-retry") for name in registry.calls)
    assert not release.requests and release.result["status"] == "FAIL"
    assert "private-marker" not in json.dumps(release.result) + capsys.readouterr().out


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("id", "sha256:" + "f" * 64),
        ("role", "collector"),
        ("inputs", "d" * 64),
        ("digests", []),
        ("digests", [REPOSITORY + "@sha256:" + c * 64 for c in "ab"]),
    ],
)
def test_changed_identity_after_lost_reply_is_never_overwritten(
    release, registry, field, value
):
    def changed(ref):
        registry.remote[ref] = {**registry.local[ref], field: value}
        return "unexpected EOF"

    registry.faults["web-tag-push"] = changed
    with pytest.raises(ValueError, match="identity mismatch|exactly one"):
        release.execute()
    assert "web-tag-retry" not in registry.calls
    assert not release.requests and release.result["status"] == "FAIL"


def test_second_missing_blob_stops_without_server_handoff(release, registry):
    registry.faults["web-tag-push"] = registry.faults["web-tag-retry"] = "unknown blob"
    with pytest.raises(RuntimeError, match="missing_blob"):
        release.execute()
    assert registry.calls.count("web-tag-retry") == 1
    assert not release.requests and release.result["status"] == "FAIL"


def test_subsecond_preparation_budget_is_not_rounded_up(release, monkeypatch):
    def run(command, *, timeout, **_):
        assert timeout == 0.25
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr("subprocess.run", run)
    monkeypatch.setattr(time, "time", lambda: release.started + 109.75)
    module["Release"].run(release, ["docker"], name="web-tag-recheck")
    monkeypatch.setattr(time, "time", lambda: release.started + 110)
    with pytest.raises(RuntimeError, match="budget"):
        module["Release"].run(release, ["docker"], name="web-tag-retry")


@pytest.mark.parametrize("changed", [False, True])
def test_cache_retry_restores_only_the_known_previous_alias(release, registry, changed):
    cache = REPOSITORY + ":web-build-cache"
    registry.remote[cache] = {
        **registry.identity("web"),
        "id": "sha256:" + "f" * 64,
        "inputs": "a" * 64,
        "digests": [REPOSITORY + "@sha256:" + "f" * 64],
    }

    def interrupted(ref):
        if changed:
            registry.remote[ref]["digests"] = [REPOSITORY + "@sha256:" + "e" * 64]
        return "unknown blob"

    registry.faults["web-cache-push"] = interrupted
    if changed:
        with pytest.raises(ValueError, match="identity mismatch"):
            release.execute()
        assert "web-cache-retry" not in registry.calls
        assert not release.requests
    else:
        release.execute()
        assert registry.calls.count("web-restore-cache") == 1
        assert registry.calls.count("web-cache-retry") == 1
        assert registry.remote[cache] == registry.identity("web")
    assert registry.calls.count("web-tag-push") == 1


def test_failed_login_never_echoes_registry_output(release, monkeypatch, capsys):
    def run(command, *, stderr, **kwargs):
        stderr.write(b"unauthorized: private-marker")
        return SimpleNamespace(returncode=1, stdout="")

    monkeypatch.setattr("subprocess.run", run)
    with pytest.raises(RuntimeError, match="authentication") as failure:
        module["Release"].run(release, ["docker", "login"], name="registry-login")
    assert "private-marker" not in str(failure.value) + capsys.readouterr().out


@pytest.mark.parametrize("stage", ["prepare", "handoff"])
def test_duplicate_digest_cannot_authorize_two_roles(release, registry, stage):
    if stage == "prepare":

        def duplicate(ref):
            registry.local[ref]["digests"] = registry.identity("collector")["digests"]

        registry.faults["web-tag-push"] = duplicate
        with pytest.raises(ValueError, match="distinct"):
            release.execute()
        assert release.result["status"] == "FAIL"
    else:
        release.execute()
        images = release.result["images"]
        images[0]["digest"] = images[1]["digest"]
        with pytest.raises(ValueError, match="distinct"):
            release.handoff(release.result)
    assert not release.requests


@pytest.mark.parametrize("recover", [True, False])
def test_only_complete_recovery_emits_the_workflow_manifest(
    release, registry, monkeypatch, tmp_path, recover
):
    # Exercise the same output boundary that enables the separate SSH job.
    output = tmp_path / "output"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(sys, "argv", ["fast-release.py"])
    monkeypatch.setitem(module["main"].__globals__, "Release", lambda _: release)
    registry.faults["web-tag-push"] = "unknown blob"
    if not recover:
        registry.faults["web-tag-retry"] = "unknown blob"
    mask = os.umask(0o077)
    try:
        if recover:
            module["main"]()
            (line,) = output.read_text().splitlines()
            assert line.startswith("manifest=")
            manifest = json.loads(line.removeprefix("manifest="))
            assert not release.requests
            release.handoff(manifest)
            assert len(release.requests) == 1
        else:
            with pytest.raises(SystemExit, match="sanitized"):
                module["main"]()
            assert not output.exists() and not release.requests
    finally:
        os.umask(mask)
    report = Path("test-results/release/metrics.json").read_text()
    assert "private-marker" not in report
    assert json.loads(report)["status"] == ("PASS" if recover else "FAIL")
    if not recover:
        assert json.loads(report)["publication"] == "partial_or_unconfirmed"
        assert json.loads(report)["registry"]["web"][-1]["result"] == "missing_blob"


@pytest.mark.parametrize(
    ("fault", "outcome"),
    [
        ("none", "ok"),
        ("missing_layer", "missing_blob"),
        ("auth", "authentication"),
        ("outage", "unavailable"),
        ("changed_manifest", "invalid_identity"),
        ("wrong_size", "invalid_identity"),
        ("wrong_digest", "invalid_identity"),
        ("redirect", "unexpected_status"),
    ],
)
def test_remote_verification_cannot_be_satisfied_by_local_layers(
    release, registry, monkeypatch, fault, outcome
):
    import httpx

    # Docker can still pull a visible tag from its local layer cache after
    # an interrupted upload. Require independent evidence for all three roles.
    manifests, blobs = {}, {}
    for role in module["ROLES"]:
        row = registry.identity(role)
        config = dict(digest=row["id"], size=30)
        layer = dict(digest="sha256:" + sha256(role.encode()).hexdigest(), size=10)
        data = json.dumps(dict(schemaVersion=2, config=config, layers=[layer])).encode()
        pin = "sha256:" + sha256(data).hexdigest()
        manifests[pin] = data
        for item in (config, layer):
            blobs[item["digest"]] = item["size"]
        row["digests"] = [REPOSITORY + "@" + pin]
        if role == "web":
            web_pin, web_layer = pin, layer["digest"]

            def lost_response(ref, intended=row):
                registry.remote[ref] = registry.local[ref] = intended
                registry.local[REPOSITORY + ":web-build-cache"] = intended
                return "unknown blob"

            registry.faults["web-tag-push"] = lost_response
        else:
            registry.remote[REPOSITORY + ":" + role + "-inputs-" + row["inputs"]] = row

    def respond(request):
        assert request.url.host == "ghcr.io"
        if request.url.path == "/token":
            assert request.headers["Authorization"].startswith("Basic ")
            assert request.url.params["scope"] == "repository:dock108dev/predict:pull"
            if fault == "auth":
                return httpx.Response(401, text="private-marker")
            return httpx.Response(200, json={"token": "fixture-bearer"})
        assert request.headers["Authorization"] == "Bearer fixture-bearer"
        key = request.url.path.split("/")[-1]
        if request.method == "GET":
            data = manifests[key]
            if key == web_pin and fault == "changed_manifest":
                data += b" "
            return httpx.Response(200, content=data)
        assert request.method == "HEAD"
        headers = {"Docker-Content-Digest": key, "Content-Length": str(blobs[key])}
        if key == web_layer:
            if fault == "missing_layer":
                return httpx.Response(404)
            if fault == "outage":
                return httpx.Response(503)
            if fault == "redirect":
                return httpx.Response(
                    307, headers={"Location": "https://other.invalid/"}
                )
            if fault == "wrong_size":
                headers["Content-Length"] = "9"
            if fault == "wrong_digest":
                headers["Docker-Content-Digest"] = web_pin
        return httpx.Response(200, headers=headers)

    client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: client(transport=httpx.MockTransport(respond), **kw),
    )
    release.verify_remote = module["Release"].verify_remote.__get__(release)
    if fault == "none":
        release.execute()
        release.handoff(release.result)
        assert len(release.requests) == 1
        assert all(
            events[-1]["blobs"] == 2 for events in release.registry_events.values()
        )
    else:
        with pytest.raises((ValueError, RuntimeError)):
            release.execute()
        assert release.result["status"] == "FAIL" and not release.requests
    assert release.registry_events["web"][-1]["result"] == outcome
    assert "web-tag-retry" not in registry.calls
    assert "private-marker" not in json.dumps(release.result)
    assert "fixture-bearer" not in json.dumps(release.result)


def test_burst_installs_only_current_revision(release, monkeypatch):
    # First push starts preparing before the second arrives. The second is
    # already stale at build. The third passes the fresh candidate checks.
    installed = []
    for revision, tips in [
        ("a" * 40, ["a" * 40, "b" * 40]),
        ("b" * 40, ["c" * 40]),
        ("c" * 40, ["c" * 40] * 3),
    ]:
        monkeypatch.setenv("RELEASE_SHA", revision)
        monkeypatch.setenv(
            "RELEASE_SELECTION",
            json.dumps({"head": revision, "broad": False, "plan_id": "e" * 64}),
        )
        current = type(release)()
        current.checkout, current.tips = revision, tips
        current.execute()
        if current.result["status"] == "PASS":
            current.handoff(dict(current.result))
        if current.requests:
            assert current.result["deployed"]
            installed.append(current.result["sha"])
        else:
            assert current.result["status"] == "SKIPPED"
    assert installed == ["c" * 40]


@pytest.mark.parametrize(
    "mode,event,ref,tip,allowed",
    [
        ("validate-only", "workflow_dispatch", "heads/main", SHA, True),
        ("publish-only", "workflow_dispatch", "heads/main", SHA, True),
        ("deploy", "workflow_dispatch", "heads/main", SHA, True),
        ("maintenance", "workflow_dispatch", "heads/main", SHA, True),
        ("deploy", "push", "heads/main", SHA, True),
        ("maintenance", "push", "heads/main", SHA, False),
        ("validate-only", "workflow_dispatch", "heads/topic", SHA, False),
        ("deploy", "workflow_dispatch", "tags/main", SHA, False),
        ("deploy", "workflow_dispatch", "heads/main", "f" * 40, False),
        ("deploy\nmode=maintenance", "workflow_dispatch", "heads/main", SHA, False),
        ("publish", "workflow_dispatch", "heads/main", SHA, False),
    ],
)
def test_actual_intent_guard_before_checkout(tmp_path, mode, event, ref, tip, allowed):
    workflow = (
        Path(__file__).resolve().parents[1] / ".github/workflows/ci.yml"
    ).read_text()
    candidate, rest = workflow.split("\n  prepare:", 1)
    prepare, rest = rest.split("\n  personal:", 1)
    personal = rest.split("\n  advisory:", 1)[0]
    assert "default: validate-only" in candidate
    assert "packages: write" in prepare and "packages: write" not in candidate + rest
    assert "outputs.mode == 'validate-only'" not in prepare + personal
    for value in ("deploy", "maintenance", "publish-only"):
        assert f"needs.candidate.outputs.mode == '{value}'" in prepare
        assert (f"needs.prepare.outputs.mode == '{value}'" in personal) == (
            value != "publish-only"
        )
    assert "!cancelled()" in prepare and "!cancelled()" in personal
    assert (
        "environment: hetzner" in personal and "environment:" not in candidate + prepare
    )
    assert "vars.HETZNER_DEPLOY_ENABLED == 'true'" in personal
    guard = candidate.split("run: |\n", 1)[1].split(
        "      - uses: actions/checkout", 1
    )[0]
    output = tmp_path / "intent"
    result = subprocess.run(
        ["bash", "-ec", 'gh() { echo "$TIP"; }\n' + guard],
        env=dict(
            MODE=mode,
            GITHUB_EVENT_NAME=event,
            GITHUB_REF="refs/" + ref,
            GITHUB_SHA=SHA,
            GITHUB_OUTPUT=str(output),
            GITHUB_STEP_SUMMARY=str(tmp_path / "summary"),
            TIP=tip,
        ),
        timeout=10,
    )
    assert (result.returncode == 0) == allowed
    if allowed:
        assert output.read_text() == "mode=" + mode + "\n"
    elif tip != SHA:
        assert output.read_text() == "superseded=true\n"
        assert "Main advanced" in (tmp_path / "summary").read_text()
    else:
        assert not output.exists()


@pytest.mark.parametrize("event,broad", [("workflow_dispatch", True), ("push", False)])
@pytest.mark.parametrize("result", ["skipped", "", "failure", "cancelled", "success"])
def test_combined_validation_required_before_registry_access(
    release, monkeypatch, event, broad, result
):
    selection = json.loads(os.environ["RELEASE_SELECTION"])
    monkeypatch.setenv("RELEASE_SELECTION", json.dumps(selection | {"broad": broad}))
    monkeypatch.setenv("RELEASE_FULL_RESULT", result)
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    candidate = type(release)()
    if result == "success":
        candidate.execute()
        assert candidate.result["publication"] == "verified"
    else:
        with pytest.raises(ValueError, match="combined"):
            candidate.execute()
        assert candidate.commands == [["git", "rev-parse", "HEAD"]]


@pytest.mark.parametrize("stage", ["checks", "proxy"])
def test_failed_validation_retains_failure_without_tag_or_cache_write(
    release, registry, stage, monkeypatch, tmp_path, capsys
):
    monkeypatch.chdir(tmp_path)
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    marker = "private-validation-sentinel"

    def fail():
        raise RuntimeError(marker)

    setattr(release, stage, fail)
    monkeypatch.setattr(sys, "argv", ["fast-release.py"])
    monkeypatch.setitem(module["main"].__globals__, "Release", lambda _: release)
    mask = os.umask(0o077)
    try:
        with pytest.raises(SystemExit, match="sanitized"):
            module["main"]()
    finally:
        os.umask(mask)
    report = Path("test-results/release/metrics.json").read_text()
    assert marker not in report + summary.read_text() + capsys.readouterr().out
    assert json.loads(report)["status"] == "FAIL"
    assert json.loads(report)["failed_stage"] == stage
    assert "Validation failed" in summary.read_text()
    assert "No server handoff" in summary.read_text()
    assert all(role + "-build" in registry.calls for role in module["ROLES"])
    assert (
        not registry.remote and "publish" not in release.phases and not release.requests
    )


@pytest.mark.parametrize(
    "at_publish,after_publish", [(109, 109.99), (109, 111), (111, 112)]
)
def test_shared_preparation_budget_includes_final_validation_and_publication(
    release, registry, monkeypatch, at_publish, after_publish
):
    # Control wall time, while running the real parallel build and registry paths.
    origin = release.started
    now = [origin]
    monkeypatch.setattr(time, "time", lambda: now[0])
    publish = release.publish_all

    def proxy():
        now[0] = origin + at_publish

    def finish(*args):
        result = publish(*args)
        now[0] = origin + after_publish
        return result

    release.proxy = proxy
    release.publish_all = finish
    assert module["PREPARATION_BUDGET_SECONDS"] == 110
    if after_publish < 110:
        release.execute()
        assert release.result["preparation_seconds"] == after_publish
    else:
        with pytest.raises(RuntimeError, match="budget"):
            release.execute()
        assert release.result["status"] == "FAIL"
        assert bool(registry.remote) == (at_publish < 110)
    assert not release.requests


@pytest.mark.parametrize(
    "changes",
    [
        {"mode": "maintenance"},
        {"run_id": "41"},
        {"run_attempt": "2"},
        {"event": "push"},
        {"status": "CANCELLED"},
        {"publication": "partial_or_unconfirmed"},
        {"plan_id": ""},
        {"preparation_seconds": 110.5},
        {"deployed": True},
    ],
)
def test_foreign_stale_or_unqualified_manifest_cannot_reach_ssh(release, changes):
    release.execute()
    with pytest.raises(ValueError, match="checked"):
        release.handoff(release.result | changes)
    assert not release.requests


@pytest.mark.parametrize(
    "outcome", ["disconnect", "duplicate", "mixed", "refusal", "staging", "installed"]
)
def test_only_sanitized_verified_receipt_and_warnings_leave_runner(
    release, monkeypatch, capsys, tmp_path, outcome
):
    monkeypatch.chdir(tmp_path)
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    release.execute()
    prepared = dict(release.result)
    marker = "private-response-sentinel"
    prepared["images"][0]["arbitrary"] = marker
    receiver = type(release)()
    original = receiver.run

    def run(command, **kwargs):
        result = original(command, **kwargs)
        if command[0] == "ssh":
            log = receiver.directory / "server-release.log"
            if outcome == "staging":
                path = Path(__file__).resolve().parents[1] / "deploy/staging-host.py"
                guard = subprocess.run(
                    ["sh"], input=run_path(str(path))["BLOCK"], capture_output=True
                )
                log.write_bytes(guard.stderr)
                return guard
            installed = log.read_text()
            # release.sh logs its database check and may log authorized
            # collector replacement before the terminal release receipt.
            log.write_text(
                "PREDICT_DATABASE_VERIFIED postgres:16 sha256:abc\n"
                "PREDICT_COLLECTOR_DRAIN_STARTED\n"
                "PREDICT_COLLECTOR_MAINTENANCE_STARTED\n" + installed
            )
            with log.open("a") as stream:
                print(marker, file=stream)
                if outcome == "duplicate":
                    stream.write(installed)
                if outcome == "mixed":
                    print("PREDICT_RELEASE_SUPERSEDED " + SHA, file=stream)
                if outcome == "refusal":
                    print(PENDING, file=stream)
                for warning in module["MAINTENANCE_WARNINGS"]:
                    print(warning, file=stream)
                print("Maintenance warning: " + marker, file=stream)
            if outcome == "disconnect":
                return SimpleNamespace(returncode=255)
        return result

    receiver.run = run
    monkeypatch.setattr(sys, "argv", ["fast-release.py", "--handoff"])
    monkeypatch.setitem(module["main"].__globals__, "Release", lambda _: receiver)
    monkeypatch.setenv("RELEASE_MANIFEST", json.dumps(prepared))
    mask = os.umask(0o077)
    try:
        if outcome == "installed":
            module["main"]()
        else:
            with pytest.raises(SystemExit, match="sanitized"):
                module["main"]()
    finally:
        os.umask(mask)
    artifact = Path("test-results/handoff")
    metrics = artifact / "release/metrics.json"
    assert [p for p in artifact.rglob("*") if p.is_file()] == [metrics]
    assert (
        marker
        not in metrics.read_text() + summary.read_text() + capsys.readouterr().out
    )
    receipt = json.loads(metrics.read_text())
    assert len(receiver.requests) == 1
    assert receipt["deployed"] == (outcome == "installed")
    assert receipt["handoff_uncertain"] == (outcome not in ("installed", "staging"))
    if receipt["deployed"]:
        assert receipt["receipt"] == " ".join(
            [
                "PREDICT_RELEASE_DEPLOYED",
                SHA,
                *(image["digest"] for image in receipt["images"]),
            ]
        )
        assert receipt["maintenance_warnings"] == [
            "image_cleanup",
            "offsite_queue",
            "other",
        ]
        assert "offsite_queue" in summary.read_text()
        assert receipt["collector_drained_restart"]
        assert "Collector drained and restarted" in summary.read_text()
    elif outcome == "staging":
        assert receipt["status"] == "FAIL" and "receipt" not in receipt
        assert receipt["reason"] == receipt["refusal"] == "staging_active"
        assert "Staging owns the host" in summary.read_text()
    else:
        assert "receipt" not in receipt and "Handoff uncertain" in summary.read_text()


def test_disabled_deployment_is_reported_separately_from_publication(
    release, monkeypatch
):
    monkeypatch.setenv("HETZNER_DEPLOY_ENABLED", "false")
    release.execute()
    assert release.result["publication"] == "verified"
    assert "disabled" in release.result["reason"]
    with pytest.raises(ValueError, match="checked release"):
        release.handoff(release.result)
    assert not release.requests


@pytest.mark.parametrize(
    ("result", "expected"),
    [(0, "verified"), (2, "download_failed"), (3, "checksum_failed")],
)
def test_parallel_misses_share_one_package_result(release, registry, result, expected):
    calls = []
    run = release.run

    def prepare(command, **kwargs):
        if command == ["sh", "deploy/alpine/packages.sh"]:
            calls.append(kwargs["name"])
            return SimpleNamespace(returncode=result)
        return run(command, **kwargs)

    release.run = prepare
    if result:
        with pytest.raises(RuntimeError, match="Locked Alpine packages"):
            release.execute()
        assert not registry.remote and not release.requests
        assert not any(name.endswith("-build") for name in registry.calls)
    else:
        release.execute()
        assert len(registry.remote) == 6
    assert release.result["alpine_packages"] == expected
    assert calls == ["alpine-packages"]


def test_verified_role_hits_need_no_alpine_access(release, registry):
    for role in module["ROLES"]:
        registry.remote[f"{REPOSITORY}:{role}-inputs-{'b' * 64}"] = registry.identity(
            role
        )
    release.execute()
    assert release.result["status"] == "PASS"
    assert "alpine_packages" not in release.result
    assert ["sh", "deploy/alpine/packages.sh"] not in release.commands


def test_build_failure_reports_only_role_and_category(
    release, registry, monkeypatch, tmp_path, capsys
):
    monkeypatch.chdir(tmp_path)
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    run = release.run

    def docker(command, **kwargs):
        if kwargs["name"] == "web-build":
            assert "--progress=plain" in command
            return module["Release"].run(release, command, **kwargs)
        return run(command, **kwargs)

    def fail(command, *, stderr, **kwargs):
        stderr.write(b"secret-stderr\n")
        return SimpleNamespace(
            returncode=1,
            stdout="secret-stdout ERROR: failed to solve: process /bin/sh -c uv sync failed",
        )

    release.run = docker
    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(RuntimeError, match="python_dependencies"):
        release.execute()
    release.report()
    record = Path("test-results/release/metrics.json").read_text()
    assert json.loads(record)["registry"]["web"][-1] == dict(
        stage="build", operation="docker", result="python_dependencies"
    )
    assert "Failed `web` `build` (`python_dependencies`)" in summary.read_text()
    assert "secret-" not in record + summary.read_text() + capsys.readouterr().out
    assert not registry.remote and not release.requests


@pytest.mark.parametrize(
    ("details", "expected"),
    [
        (
            "ERROR: unable to select packages: breaks: world[sqlite-libs=3.54.1-r1]",
            "alpine_resolution",
        ),
        (
            "ERROR: failed to solve: process sh /alpine/packages.sh --install",
            "alpine_packages",
        ),
        (
            "RUN apk add\nERROR: failed to solve: failed to resolve source metadata",
            "base_image",
        ),
        ("RUN uv sync\nERROR: failed to solve: unknown", "unknown"),
        ("failed to compute cache key", "build_context"),
        ("no space left on device", "disk_full"),
    ],
)
def test_build_failure_classification(details, expected):
    assert module["build_failure"](details) == expected
