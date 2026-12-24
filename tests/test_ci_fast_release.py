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
    release.handoff(dict(release.result))
    assert len(release.requests) == 1 and release.result["deployed"]
    for image in release.result["images"]:
        assert [image["digest"]] == registry.remote[image["tag"]]["digests"]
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
            with pytest.raises(RuntimeError, match="missing_blob"):
                module["main"]()
            assert not output.exists() and not release.requests
    finally:
        os.umask(mask)
    report = Path("test-results/release/metrics.json").read_text()
    assert "private-marker" not in report
    assert json.loads(report)["status"] == ("PASS" if recover else "FAIL")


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
        ("c" * 40, ["c" * 40, "c" * 40]),
    ]:
        monkeypatch.setenv("RELEASE_SHA", revision)
        monkeypatch.setenv("RELEASE_SELECTION", json.dumps({"head": revision}))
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
