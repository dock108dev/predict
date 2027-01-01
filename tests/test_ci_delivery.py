"""Exercise the checked delivery protocol without a real server or registry."""

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

import pytest

from deploy import release_state as host
from tests.ci_host import (
    DIGEST_PREFIX,
    POSTGRES_PREFIX,
    RELEASE,
    ROOT,
    SHA,
    collector_permit,
    release_host,
)
from tests.ci_support import load

delivery = load("delivery")
PRIOR = [("172_paper_reviewer.sql", "a" * 64)]
NEXT = PRIOR + [("173_delivery_context.sql", "b" * 64)]
PIN = POSTGRES_PREFIX + "1" * 64


def bootstrap_release(live, checked, digest):
    env = dict(
        os.environ, PATH=str(live.parent / "bin") + os.pathsep + os.environ["PATH"]
    )
    return subprocess.run(
        [
            "bash",
            str(ROOT / "deploy/bootstrap-release.sh"),
            str(live.parent),
            str(checked),
            digest,
        ],
        env=env,
        text=True,
        capture_output=True,
        timeout=10,
    )


def test_bootstrap_retries_after_old_script_is_restored(release_host):
    previous, _, installed, image_env, run = release_host
    live = installed.with_name("release.sh")
    # The old parser accepts only v1. This parser is also rehearsed against
    # the exact retained script locally (see the host runbook).
    legacy = (
        "run_release() { read -r header; "
        "[[ $header == predict-images-fast-v1 || $header == predict-images-v1 ]]; }\n"
    )
    if exact_legacy := os.environ.get("PREDICT_PRE_V2_RELEASE"):
        legacy = Path(exact_legacy).read_text()
    live.write_text(legacy)
    result, commands = run(changed={"web"}, release_script=live)
    assert result.returncode != 0
    assert not any(" up " in line or " stop " in line for line in commands)
    assert installed.read_text() == image_env(previous)

    checked = RELEASE
    if built_web := os.environ.get("PREDICT_RELEASE_CANDIDATE_IMAGE"):
        checked = live.with_name("built-release.sh")
        container = subprocess.check_output(
            [
                "docker",
                "create",
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--entrypoint",
                "/bin/true",
                built_web,
            ],
            text=True,
            timeout=30,
        ).strip()
        try:
            subprocess.run(
                [
                    "docker",
                    "cp",
                    container + ":/predict/deploy/managed/release.sh",
                    str(checked),
                ],
                check=True,
                timeout=30,
            )
        finally:
            subprocess.run(["docker", "rm", container], check=True, timeout=30)
        assert checked.read_bytes() == RELEASE.read_bytes()
        shutil.copyfile(checked, live.parent / "bundle/release.sh")

    def bootstrap(digest):
        return bootstrap_release(live, checked, digest)

    assert bootstrap("f" * 64).returncode != 0
    assert live.read_text() == legacy
    digest = sha256(checked.read_bytes()).hexdigest()
    for name in ("staging-channel/active.json", "installed-release.json"):
        marker = live.parent / name
        marker.parent.mkdir(exist_ok=True)
        marker.write_text("preserve")
        assert bootstrap(digest).returncode != 0
        assert marker.read_text() == "preserve" and live.read_text() == legacy
        marker.unlink()
    assert bootstrap(digest).returncode == 0
    assert live.read_text() == RELEASE.read_text()
    assert installed.read_text() == image_env(previous)
    failed, _ = run(changed={"web"}, bad_web=True, release_script=live)
    assert failed.returncode != 0
    assert "Restored the previous images" in failed.stderr
    assert live.read_text() == RELEASE.read_text()

    live.write_text(legacy)
    assert "RELEASE_PROTOCOL_VERSION" not in live.read_text()
    assert bootstrap(digest).returncode == 0
    healthy, _ = run(changed={"web"}, release_script=live)
    assert healthy.returncode == 0, healthy.stderr
    assert "PREDICT_RELEASE_DEPLOYED" in healthy.stderr


def test_database_pin_requires_updated_host_handler_before_service_changes(
    release_host,
):
    _, _, installed, _, run = release_host
    old = installed.with_name("release.sh")
    # Reproduce the earlier protocol v2 invocation of the incoming validator.
    old.write_text(
        RELEASE.read_text().replace(
            'prepare "$CADDY_DIRECTORY/Caddyfile"', "validate-compose"
        )
    )
    result, commands = run(changed={"web"}, database_change=True, release_script=old)
    assert result.returncode != 0
    assert "bootstrap-release.sh" in result.stderr
    assert not any(" up " in c or " stop " in c or " pg_dump " in c for c in commands)

    # Require the database guard even if the old parser already accepts v2.
    old.write_text("RELEASE_PROTOCOL_VERSION=2\n")
    assert (
        bootstrap_release(old, old, sha256(old.read_bytes()).hexdigest()).returncode
        != 0
    )
    assert (
        bootstrap_release(
            old, RELEASE, sha256(RELEASE.read_bytes()).hexdigest()
        ).returncode
        == 0
    )
    result, _ = run(changed={"web"}, database_change=True, release_script=old)
    assert result.returncode == 0, result.stderr


def installation():
    return dict(
        revision="f" * 40,
        schema=host.ledger(PRIOR),
        count=1,
        database=PIN,
        services=list(host.ROLES),
        configuration="c" * 64,
        cluster="d" * 64,
        guard=host.digest(Path(host.__file__).read_bytes()),
        images={
            r: DIGEST_PREFIX + k * 64 for r, k in zip(host.ROLES, "abc", strict=True)
        },
        inputs={r: k * 64 for r, k in zip(host.ROLES, "123", strict=True)},
    )


def test_noop_revert_and_outstanding_application_or_schema():
    old = installation()
    inputs = old["inputs"]
    web = inputs | dict(web="4" * 64)

    def choose(rows=PRIOR, roles=inputs, db=PIN, grant=None, mode="deploy"):
        return delivery.plan(old, rows, db, roles, mode, grant)

    assert choose()["action"] == "unchanged"
    assert choose(roles=web)["changed"] == ["web"]
    assert choose(roles=web)["action"] == "deploy"
    # A reverted web edit on C still requires work if A actually installed.
    assert delivery.plan(old | dict(inputs=web), PRIOR, PIN, inputs, "deploy", None)[
        "changed"
    ] == ["web"]
    key = host.batch(old["schema"], host.ledger(NEXT))
    assert choose(NEXT, web)["action"] == "held"
    assert choose(NEXT, web, grant=key)["action"] == "upgrade"
    assert (
        choose(NEXT + [("174_extra.sql", "c" * 64)], web, grant=key)["action"] == "held"
    )
    assert choose(NEXT, web, POSTGRES_PREFIX + "2" * 64, key)["action"] == "held"
    assert choose(NEXT, web, mode="maintenance")["action"] == "maintenance"
    with pytest.raises(ValueError, match="history"):
        choose([(PRIOR[0][0], "e" * 64), NEXT[1]], web, grant=key)


def test_expired_actions_history_never_authorizes_or_blocks_a_fresh_observation(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    state = installation()
    monkeypatch.setattr(host, "inventory", lambda revision: state)
    with pytest.raises(FileNotFoundError):
        host.observe()
    host.record(state)
    os.utime(host.RECEIPT, (1, 1))
    assert host.observe() == state
    for fault in (
        dict(configuration="0" * 64),
        dict(schema="1" * 64),
        dict(images=state["images"] | dict(web=DIGEST_PREFIX + "7" * 64)),
    ):
        monkeypatch.setattr(host, "inventory", lambda revision: state | fault)
        with pytest.raises(ValueError, match="Reconcile"):
            host.observe()
    for response in (
        dict(observed=1, state=state),
        dict(observed=400, state=state | dict(private="secret")),
        dict(observed=400, state=state | dict(services=[])),
    ):
        with pytest.raises(ValueError):
            delivery.observation(json.dumps(response), 400)


def test_proof_reuse_cannot_drop_outstanding_supplemental_sql(monkeypatch):
    tool = load("fast_checks")
    proof = dict(base="c" * 40)
    monkeypatch.setattr(
        delivery,
        "release_plan",
        lambda base: tool.plan(
            ROOT,
            ["docs/CI.md"]
            if base == proof["base"]
            else ["tests/test_latest_board_sql.py"],
        ),
    )
    assert delivery.qualify("b" * 40, proof) is None
    assert delivery.qualify(proof["base"], proof) == proof


def test_actual_qualification_step_rejects_unexpected_skips_and_holds(tmp_path):
    flow = (ROOT / ".github/workflows/ci.yml").read_text()
    step = (
        flow.split("\n  qualified:", 1)[1]
        .split("        run: |\n", 1)[1]
        .split("      - uses:", 1)[0]
    )
    for proof, full, action, accepted in [
        ("", "skipped", "deploy", False),
        ("", "cancelled", "deploy", False),
        ("", "success", "upgrade", True),
        ("verified", "skipped", "unchanged", True),
        ("verified", "skipped", "held", False),
        ("", "success", "", False),
    ]:
        result = subprocess.run(
            ["bash", "-ec", step],
            env=dict(
                PROOF=proof,
                FULL=full,
                ACTION=action,
                GITHUB_STEP_SUMMARY=str(tmp_path / "summary"),
            ),
        )
        assert (result.returncode == 0) == accepted


@pytest.fixture
def checked_host(release_host, monkeypatch):
    previous, candidate, installed, _, run = release_host
    root = installed.parent
    monkeypatch.chdir(root)
    permit = collector_permit(installed, "resolved")
    permit.unlink()
    (root / "capable").touch()
    state = installation()
    host.record(state)
    # The actual shell lock, protocol, backups, receipts, probes and drain run.
    # Substitute only the Docker, Caddy and PostgreSQL observations.
    source = Path(host.__file__).read_text()
    shim = """
def inventory(revision):
    state = json.loads(RECEIPT.read_text())
    state["revision"] = revision
    refs = Path("current-images.env").read_text().splitlines()
    for role, line in zip(ROLES, refs, strict=True):
        ref = line.split("=")[1]
        if ref != state["images"][role]:
            state["inputs"][role] = "9"*64
        state["images"][role] = ref
    if Path("migration-committed").exists():
        rows = [line.split() for line in Path("packaged-ledger").read_text().splitlines()]
        state.update(schema=ledger(rows), count=len(rows))
    return state
"""
    Path("release_state.py").write_text(
        source.replace(
            'if __name__ == "__main__":', shim + '\nif __name__ == "__main__":'
        )
    )
    return run, state, candidate


def deliver(run, plan, rows, **opts):
    Path("packaged-ledger").write_text(
        "".join(f"{name} {checksum}\n" for name, checksum in rows)
    )
    header = "predict-checked-v1 {action} {expected} {target}".format(**plan)
    return run(
        changed=set(plan["changed"]),
        pending=len(plan["pending"]),
        protocol_override=header,
        tip_sequence=opts.pop("tips", [SHA] * 6),
        **opts,
    )


def readback(run, tip=SHA):
    reply, commands = run(
        changed=set(), protocol_override="predict-observe-v1", tip_sequence=[tip]
    )
    assert commands == ["lock -x 9"]
    assert reply.returncode == 0, reply.stderr
    return delivery.observation(reply.stdout, time.time())


def test_selective_deployment_lost_reply_and_duplicate_delivery(
    checked_host, monkeypatch
):
    run, state, images = checked_host
    inputs = state["inputs"] | dict(web="9" * 64)
    plan = delivery.plan(state, PRIOR, PIN, inputs, "deploy", None)
    result, commands = deliver(run, plan, PRIOR)
    assert result.returncode == 0, result.stderr
    assert not any(
        " stop " in c or (" up " in c and c.endswith("collector")) for c in commands
    )
    actual = readback(run)
    assert actual["state"]["images"] == state["images"] | dict(web=images[0])
    assert actual["state"]["revision"] == SHA
    monkeypatch.setattr(delivery, "read_host", lambda: actual)
    monkeypatch.setenv("HANDOFF", "failure")
    manifest = dict(
        sha=SHA,
        images=[dict(role=r, digest=d) for r, d in actual["state"]["images"].items()],
    )
    outcome = delivery.confirm(plan | dict(desired=SHA, state=state), manifest, SHA)
    assert outcome["action"] == "recovered"
    monkeypatch.setattr(
        delivery,
        "read_host",
        lambda: dict(state=actual["state"] | dict(guard="0" * 64)),
    )
    with pytest.raises(ValueError, match="Unverified installation"):
        delivery.confirm(plan | dict(desired=SHA, state=state), manifest, SHA)
    # A duplicate old request is rejected by the host before any role work.
    retry, commands = deliver(run, plan, PRIOR)
    assert retry.returncode and commands == ["lock -x 9"]
    assert (
        delivery.plan(actual["state"], PRIOR, PIN, inputs, "deploy", None)["action"]
        == "unchanged"
    )


@pytest.mark.parametrize(
    "fault",
    [
        "dump",
        "backup-paid",
        "committed-paid",
        "after-commit",
        "paper",
        "controls",
        "expired",
        "quiet",
        "stale",
        "advance",
        "drain-advance",
        "late",
    ],
)
def test_guarded_upgrade_and_recovery(checked_host, fault):
    run, state, images = checked_host
    inputs = dict.fromkeys(host.ROLES, "9" * 64)
    grant = host.batch(state["schema"], host.ledger(NEXT))
    plan = delivery.plan(state, NEXT, PIN, inputs, "deploy", grant)
    permit = Path("automatic-migration")
    expiry = int(time.time()) + (-1 if fault == "expired" else 3600)
    permit.write_text(f"{grant} {expiry}\n")
    permit.chmod(0o600)
    tips = [SHA, SHA, SHA, "d" * 40] if fault == "advance" else [SHA] * 6
    if fault == "drain-advance":
        tips = [SHA, SHA, "d" * 40]
    result, commands = deliver(
        run,
        plan,
        NEXT,
        tips=tips,
        database_fault=fault,
        migration_failure_after_commit=fault == "after-commit",
    )
    assert (result.returncode == 0) == (fault == "quiet"), result.stderr
    writes = [i for i, c in enumerate(commands) if c.endswith("app.storage migrate")]
    if fault == "quiet":
        assert len(writes) == 1
        assert (
            next(i for i, c in enumerate(commands) if " pg_restore " in c) < writes[0]
        )
        assert "Verified new collector owner" in result.stderr
        current = readback(run)["state"]
        assert current["schema"] == host.ledger(NEXT) and current["revision"] == SHA
        assert (
            delivery.plan(current, NEXT, PIN, inputs, "deploy", grant)["action"]
            == "unchanged"
        )
    else:
        assert "PREDICT_RELEASE_DEPLOYED" not in result.stderr
        assert len(writes) == int(fault in ("after-commit", "committed-paid", "stale"))
        if fault in ("after-commit", "committed-paid"):
            assert not any(" start " in c or " up -d --no-deps " in c for c in commands)
            assert (
                run(changed=set(), protocol_override="predict-observe-v1")[0].returncode
                != 0
            )
        if fault == "backup-paid":
            assert any(" pg_restore " in c for c in commands)
            assert not any(" start " in c for c in commands)
        if fault == "dump":
            assert not list(Path("backups").glob("*.dump"))
        if fault in ("expired", "paper", "drain-advance"):
            assert not any(" stop " in c or c.startswith("stop ") for c in commands)


def test_inventory_checks_actual_images_owner_and_disabled_services(
    release_host, monkeypatch, capsys
):
    previous, _, installed, _, _ = release_host
    monkeypatch.chdir(installed.parent)
    monkeypatch.setattr(host, "CADDY", Path("caddy"))
    image_id = "sha256:" + "e" * 64
    fault = ""

    def fake(*args):
        if "config" in args:
            return json.dumps(dict(services=dict(db=dict(image=PIN))))
        if "ps" in args:
            if "--status" in args:
                return "" if fault != "unmarked" else "c" * 64
            return "c" * 64
        if args[1] == "image":
            if args[-2] == "{{.Id}}":
                return image_id
            role = host.ROLES[previous.index(args[-1])]
            return ("wrong" if fault == "role" else role) + " " + "e" * 64
        if args[1] == "inspect":
            return (
                image_id
                + " running "
                + ("unhealthy" if fault == "unhealthy" else "healthy")
            )
        if args[0] == "runuser":
            return "200" if fault == "unsigned" else "401"
        if "psql" in args:
            if "pg_control_system" in args[-1]:
                return "99"
            if "pg_locks" in args[-1]:
                return (
                    "2"
                    if fault == "duplicate"
                    else str(int(Path("collection-enabled").exists()))
                )
            return "|".join(PRIOR[0])
        assert args[1] == "exec" and "python" in args
        return ""

    for key in host.ROLES:
        monkeypatch.setenv(f"PREDICT_{key.upper()}_IMAGE", "fixture")
    monkeypatch.setattr(host, "run", fake)
    host.main("inspect", SHA)
    preview = json.loads(capsys.readouterr().out)
    assert not host.RECEIPT.exists()
    expected = host.identity(preview["state"])
    assert preview["expected"] == expected
    Path("staging-channel").mkdir()
    active = Path("staging-channel/active.json")
    active.touch()
    with pytest.raises(ValueError, match="Staging"):
        host.main("adopt", SHA, expected)
    active.unlink()
    with pytest.raises(ValueError, match="changed since inspection"):
        host.main("adopt", "b" * 40, expected)
    proxy = Path("caddy/predict.Caddyfile")
    original = proxy.read_bytes()
    proxy.write_text("configuration drift")
    with pytest.raises(ValueError, match="changed since inspection"):
        host.main("adopt", SHA, expected)
    proxy.write_bytes(original)
    assert not host.RECEIPT.exists()
    # Simulate a receipt appearing after the initial absence check.
    with monkeypatch.context() as patch:

        def conflict(revision):
            host.RECEIPT.write_text("competing receipt")
            return preview["state"]

        patch.setattr(host, "inventory", conflict)
        with pytest.raises(FileExistsError):
            host.main("adopt", SHA, expected)
        assert host.RECEIPT.read_text() == "competing receipt"
        host.RECEIPT.unlink()
    host.main("adopt", SHA, expected)
    state = host.observe()
    assert state["services"] == list(host.ROLES)
    assert state["revision"] == SHA and state["schema"] == host.ledger(PRIOR)
    with pytest.raises(ValueError, match="already exists"):
        host.main("adopt", "b" * 40, expected)
    for fault in ("unhealthy", "role", "duplicate", "unsigned"):
        with pytest.raises(ValueError):
            host.observe()
    Path("collection-enabled").unlink()
    fault = ""
    assert host.inventory(SHA)["services"] == ["web", "archive"]
    fault = "unmarked"
    with pytest.raises(ValueError, match="Unexpected writer"):
        host.inventory(SHA)
    fault = ""
    Path("archive.env").write_text("secret-value")
    with pytest.raises(ValueError, match="Environment drift"):
        host.inventory(SHA)


def test_noop_rechecks_actual_installation_and_latest_main(monkeypatch):
    state = installation()
    report = delivery.plan(state, PRIOR, PIN, state["inputs"], "deploy", None) | dict(
        desired=SHA
    )
    monkeypatch.setattr(delivery, "read_host", lambda: dict(state=state))
    monkeypatch.setattr(delivery, "current", lambda sha: True)
    assert delivery.confirm(report, None, SHA)["action"] == "unchanged"
    assert (
        delivery.confirm(report | dict(action="upgrade"), {}, SHA)["action"] == "held"
    )
    monkeypatch.setattr(delivery, "current", lambda sha: False)
    assert delivery.confirm(report, None, SHA)["action"] == "superseded"
    state["revision"] = "1" * 40
    with pytest.raises(ValueError, match="Installation changed"):
        delivery.confirm(report, None, SHA)


def test_push_resumes_approved_batch_across_runner_host_and_readback(
    checked_host, monkeypatch
):
    """Use the real runner message and host lock, substituting the transport."""
    from runpy import run_path

    run, prior, images = checked_host
    runner = run_path(str(ROOT / "deploy/fast-release.py"))["Release"]
    inputs = dict.fromkeys(host.ROLES, "9" * 64)
    grant = host.batch(prior["schema"], host.ledger(NEXT))
    for key, value in dict(
        RELEASE_SHA=SHA,
        RELEASE_MODE="deploy",
        GITHUB_RUN_ID="22",
        GITHUB_RUN_ATTEMPT="1",
        GITHUB_REF="refs/heads/main",
        GITHUB_EVENT_NAME="push",
        GITHUB_ACTOR="fixture-user",
        GH_TOKEN="fixture-token",
        HETZNER_DEPLOY_ENABLED="true",
        SSH_HOST="fixture.invalid",
        SSH_KEY="fixture-key",
        SSH_KNOWN_HOSTS="fixture-known",
        HANDOFF="success",
        GITHUB_STEP_SUMMARY="summary",
    ).items():
        monkeypatch.setenv(key, value)
    assert delivery.plan(prior, NEXT, PIN, inputs, "deploy", None)["action"] == "held"
    permit = Path("automatic-migration")
    permit.write_text(f"{grant} {int(time.time()) + 3600}\n")
    permit.chmod(0o600)
    plan = delivery.plan(prior, NEXT, PIN, inputs, "deploy", grant) | dict(
        desired=SHA, state=prior, mode="deploy"
    )
    monkeypatch.setenv("DELIVERY_PLAN", json.dumps(plan))
    manifest = dict(
        sha=SHA,
        mode="deploy",
        event="push",
        run_id="22",
        run_attempt="1",
        full_sha=SHA,
        status="PASS",
        publication="verified",
        deployed=False,
        preparation_seconds=20,
        publish_only=False,
        schema_maintenance=False,
        images=[
            dict(role=r, digest=image, inputs=inputs[r])
            for r, image in zip(host.ROLES, images, strict=True)
        ],
    )

    class Sender(runner):
        def verify_checkout(self):
            pass

        def inputs(self):
            return inputs

        def current(self):
            return True

        def run(self, command, *, stdin, **kwargs):
            assert command[0] == "ssh"
            result, commands = deliver(run, plan, NEXT, wire_request=stdin)
            assert result.returncode == 0, result.stderr
            (write,) = [
                i for i, c in enumerate(commands) if c.endswith("app.storage migrate")
            ]
            assert (
                next(i for i, c in enumerate(commands) if " pg_restore " in c) < write
            )
            assert "Verified new collector owner" in result.stderr
            (self.directory / "server-release.log").write_text(result.stderr)
            return result

    sender = Sender(Path.cwd())
    sender.handoff(manifest)
    assert sender.result["deployed"]
    assert sender.result["host_lock_wait_seconds"] >= 0
    assert (
        sender.result["host_action_seconds"]
        >= sender.result["collector_interruption_seconds"]
    )
    monkeypatch.setattr(delivery, "read_host", lambda: readback(run))
    result = delivery.confirm(plan, manifest, SHA)
    delivery.publish(result, "handoff")
    report = json.loads(Path("test-results/handoff/delivery.json").read_text())
    assert report["action"] == "installed" and report["state"]["revision"] == SHA
    assert (
        delivery.plan(report["state"], NEXT, PIN, inputs, "deploy", grant)["action"]
        == "unchanged"
    )
    assert "fixture-token" not in json.dumps(report) + Path("summary").read_text()


def test_observation_failures_preserve_only_safe_next_steps(checked_host, monkeypatch):
    run, _, _ = checked_host
    monkeypatch.setenv("GITHUB_SHA", SHA)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", "summary")
    monkeypatch.setenv("GITHUB_OUTPUT", "outputs")
    monkeypatch.setattr(
        delivery.subprocess, "check_output", lambda *args, **kwargs: SHA
    )
    monkeypatch.setattr(host, "ssh", lambda directory: ["fixture-ssh"])

    def check(reply, reason):
        with monkeypatch.context() as patch:

            def ssh(command, **kwargs):
                assert command == ["fixture-ssh"]
                assert kwargs["input"] == "predict-observe-v1\n"
                reply.stderr += "\nprivate-marker"
                return reply

            patch.setattr(delivery.subprocess, "run", ssh)
            with pytest.raises(SystemExit) as failure:
                delivery.main("observe")
        decision = Path("test-results/observe/delivery.json").read_text()
        data = json.loads(decision)
        assert data["desired"] == SHA and data["action"] == "uncertain"
        assert data["state"] is None and not Path("outputs").exists()
        assert reason in data["reason"] and data["reason"] in str(failure.value)
        summary = Path("summary").read_text()
        assert data["reason"] in summary
        assert "private-marker" not in decision + summary + str(failure.value)

    def observe():
        reply, commands = run(changed=set(), protocol_override="predict-observe-v1")
        assert commands == ["lock -x 9"]
        return reply

    # A legacy write cannot bypass an adopted installation either.
    legacy, commands = run(changed=set(), fast=True)
    assert legacy.returncode and "checked delivery protocol" in legacy.stderr
    assert commands == ["lock -x 9"]

    Path("staging-channel").mkdir()
    active = Path("staging-channel/active.json")
    active.touch()
    check(observe(), "Staging owns")
    active.unlink()
    host.RECEIPT.unlink()
    check(observe(), "Missing installation receipt")
    Path("release_state.py").unlink()
    check(observe(), "Missing inventory guard")
    for code, message, expected in (
        (
            1,
            "Release requires the checked SHA and exact role digests (protocol v2).",
            "Legacy release handler",
        ),
        (255, "", "Restricted SSH"),
        (1, "private-marker", "Host read failed"),
        (0, "", "Invalid inventory reply"),
    ):
        check(
            subprocess.CompletedProcess([], code, "private-marker", message), expected
        )


def test_merge_after_commit_and_revert_before_receipt_upload(checked_host, monkeypatch):
    """A commits under lock, B queues an edit, C reverts B before publication of A's receipt."""
    import fcntl
    from concurrent.futures import ThreadPoolExecutor

    run, prior, images = checked_host
    inputs = dict.fromkeys(host.ROLES, "9" * 64)
    grant = host.batch(prior["schema"], host.ledger(NEXT))
    permit = Path("automatic-migration")
    permit.write_text(f"{grant} {int(time.time()) + 3600}\n")
    permit.chmod(0o600)
    plan = delivery.plan(prior, NEXT, PIN, inputs, "deploy", grant)
    b, c = "b" * 40, "c" * 40
    tips = Path("main-tips")
    with ThreadPoolExecutor(max_workers=1) as worker:
        active = worker.submit(deliver, run, plan, NEXT, database_fault="overlap")
        waiting = Path("observer-waiting")
        try:
            deadline = time.monotonic() + 8
            while not Path("migration-committed").exists():
                assert not active.done() and time.monotonic() < deadline
                time.sleep(0.02)
            tips.write_text(b + "\n")
            with Path("deploy.lock").open() as lock:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                waiting.touch()
                fcntl.flock(lock, fcntl.LOCK_EX)
                # B can only observe the fully committed A, never its old receipt.
                observation = subprocess.check_output(
                    ["python3", "-I", "release_state.py", "observe"],
                    text=True,
                    timeout=5,
                )
        finally:
            waiting.touch()
        result, calls = active.result()
    assert result.returncode == 0, result.stderr
    assert sum(call.endswith("app.storage migrate") for call in calls) == 1
    assert sum(call.startswith("stop --timeout") for call in calls) == 1
    observed = delivery.observation(observation, time.time())
    assert observed["state"]["revision"] == SHA
    assert observed["state"]["schema"] == host.ledger(NEXT)
    assert observed["state"]["images"] == dict(zip(host.ROLES, images))

    tips.write_text(c + "\n")
    for name, value in dict(
        MODE="deploy",
        ENABLED="true",
        OBSERVATION=observation,
        PROOF="",
        GITHUB_OUTPUT="outputs",
    ).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(
        delivery, "current", lambda sha: tips.read_text().strip() == sha
    )
    with monkeypatch.context() as patch:
        patch.setattr(delivery.subprocess, "run", lambda *args, **kwargs: None)
        patch.setattr(
            delivery, "candidate", lambda: (NEXT, PIN, inputs | dict(web="8" * 64))
        )
        assert delivery.prepare(b)["action"] == "superseded"
        patch.setattr(delivery, "candidate", lambda: (NEXT, PIN, inputs))
        latest = delivery.prepare(c)
        assert latest["action"] == "unchanged"
    monkeypatch.setattr(delivery, "read_host", lambda: readback(run, c))
    final = delivery.confirm(latest, None, c)
    assert final["action"] == "unchanged" and final["state"] == observed["state"]
