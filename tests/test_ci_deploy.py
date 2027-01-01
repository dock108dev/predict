from pathlib import Path
from runpy import run_path
import subprocess
import os
import shutil
from hashlib import sha256

import pytest

from tests.ci_support import load


from tests.ci_host import (
    ROOT,
    RELEASE,
    ROLES,
    DIGEST_PREFIX,
    POSTGRES_PREFIX,
    SHA,
    collector_permit,
    release_host as release_host,
)


@pytest.mark.parametrize(
    ("path", "affected"),
    [
        ("app/dashboard/opportunity_static/current/desk.js", {"web"}),
        ("app/dashboard/paper_support.py", {"web"}),
        ("app/storage/odds_archive_export.py", set(ROLES)),
        ("app/collection/ordinary_worker.py", {"collector"}),
        ("deploy/compose.yml", {"web"}),
        ("deploy/predict.Caddyfile", {"web"}),
        ("deploy/release.sh", {"web"}),
        ("deploy/offsite/main.py", {"web"}),
        ("deploy/managed-config.py", {"web"}),
        ("deploy/image-cleanup.py", {"web"}),
        ("app/dashboard/snapshot_api.py", set(ROLES)),
        ("app/storage/migrations/093_shared.sql", set(ROLES)),
        ("uv.lock", set(ROLES)),
        ("deploy/alpine/SHA256SUMS", set(ROLES)),
        ("deploy/alpine/packages.sh", set(ROLES)),
        ("docs/hetzner.md", set()),
    ],
)
def test_role_fingerprints_route_shared_and_role_only_changes(path, affected):
    fingerprints = run_path(str(ROOT / "deploy/image-inputs.py"))["fingerprints"]
    before = fingerprints(b"100644 blob old\t" + path.encode() + b"\0")
    after = fingerprints(b"100644 blob new\t" + path.encode() + b"\0")
    assert {role for role in ROLES if before[role] != after[role]} == affected


def test_role_inputs_follow_literal_exclusions_and_later_reinclusion(monkeypatch):
    fingerprints = run_path(str(ROOT / "deploy/image-inputs.py"))["fingerprints"]
    path = b"app/dashboard/opportunity_static/current/scanner.js"
    base = b"100644 blob fixture\t.dockerignore\0"
    changed = base + b"100644 blob new\t" + path + b"\0"
    rules = b"!app/**\n" + path + b"\n"
    monkeypatch.setattr(subprocess, "check_output", lambda command: rules)
    assert fingerprints(base) == fingerprints(changed)
    rules += b"!app/**\n"
    assert fingerprints(base)["web"] != fingerprints(changed)["web"]


def test_advisory_targets_follow_checked_role_and_base_digests():
    module = load("image_advisories")
    manifest = dict(
        sha=SHA,
        status="PASS",
        images=[
            dict(role=role, digest=DIGEST_PREFIX + ch * 64)
            for role, ch in zip(ROLES, "abc", strict=True)
        ],
    )
    sources = (
        (ROOT / "Dockerfile").read_text(),
        (ROOT / "deploy/compose.yml").read_text(),
    )
    targets = module.targets(manifest, SHA, *sources)
    assert tuple(targets) == (*ROLES, "base-uv", "base-dependencies", "postgres")
    assert all(module.PIN.fullmatch(ref) for ref in targets.values())
    assert [targets[role] for role in ROLES] == [
        entry["digest"] for entry in manifest["images"]
    ]
    with pytest.raises(ValueError, match="checked revision"):
        module.targets(manifest, "b" * 40, *sources)
    mutable = sources[0].replace(targets["base-uv"], "ghcr.io/astral-sh/uv:latest")
    with pytest.raises(ValueError, match="all be pinned"):
        module.targets(manifest, SHA, mutable, sources[1])


@pytest.mark.parametrize(
    "fast,failure", [(True, "stale"), (False, "invalid"), (True, "unavailable")]
)
def test_host_freshness_before_rollout(release_host, fast, failure):
    previous, _, installed, image_env, run = release_host
    value = {"stale": "b" * 40, "invalid": "not-a-sha", "unavailable": "unavailable"}[
        failure
    ]
    result, commands = run(changed={"web"}, fast=fast, tip_sequence=[SHA, value])
    assert commands[:2] == ["lock -x 9", "lookup-main"]
    assert commands.count("lookup-main") == 2
    assert not any(" up " in line or " stop " in line for line in commands)
    assert installed.read_text() == image_env(previous)
    if failure == "stale":
        assert result.returncode == 0
        assert f"PREDICT_RELEASE_SUPERSEDED {SHA}" in result.stderr
    else:
        assert result.returncode != 0
        assert "freshness could not be verified" in result.stderr
    assert "PREDICT_RELEASE_DEPLOYED" not in result.stderr


def test_delayed_handoff_cannot_replace_newer_release(release_host):
    _, candidate, installed, image_env, run = release_host
    newer = "b" * 40
    healthy, _ = run(
        changed=set(ROLES), requested_sha=newer, tip_sequence=[newer, newer]
    )
    assert healthy.returncode == 0, healthy.stderr
    assert " ".join(["PREDICT_RELEASE_DEPLOYED", newer, *candidate]) in healthy.stderr
    delayed, commands = run(changed=set(), requested_sha=SHA, tip_sequence=[newer])
    assert delayed.returncode == 0
    assert f"PREDICT_RELEASE_SUPERSEDED {SHA}" in delayed.stderr
    assert commands == ["lock -x 9", "lookup-main"]
    assert installed.read_text() == image_env(candidate)


def test_v2_rejects_legacy_protocol_before_role_work(release_host):
    _, _, _, _, run = release_host
    result, commands = run(changed={"web"}, protocol_override="predict-images-fast-v1")
    assert result.returncode != 0
    assert "protocol v2" in result.stderr
    assert commands == ["lock -x 9"]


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


@pytest.mark.parametrize("role", ROLES)
def test_rolls_only_the_service_with_changed_inputs(release_host, role):
    previous, candidate, installed, image_env, run = release_host
    result, commands = run(changed={role})
    assert result.returncode == 0, result.stderr
    assert [
        line.rsplit(" ", 1)[-1]
        for line in commands
        if "compose " in line and " up " in line
    ] == ["db", role]
    assert not any(" stop " in line for line in commands)
    assert any(" up -d --wait --no-recreate db" in line for line in commands)
    assert [line.rsplit(" ", 1)[-1] for line in commands if " pull " in line] == [
        candidate[ROLES.index(role)]
    ]
    active = [
        candidate[i] if name == role else previous[i] for i, name in enumerate(ROLES)
    ]
    assert installed.read_text() == image_env(active)


def test_rebuilding_the_same_inputs_reuses_all_installed_images(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed=set())
    assert result.returncode == 0, result.stderr
    assert not any(" pull " in line or " up -d --no-deps " in line for line in commands)
    assert installed.read_text() == image_env(previous)


def test_archive_settings_change_does_not_recreate_web(release_host):
    previous, _, installed, image_env, run = release_host
    (installed.parent / "archive.env").write_text("PREDICT_ODDS_ARCHIVE_CAPTURE=1\n")
    (installed.parent / "applied-archive-env").write_text("prior checkout\n")
    result, commands = run(changed=set())
    assert result.returncode == 0, result.stderr
    assert [line.rsplit(" ", 1)[-1] for line in commands if " up " in line] == [
        "db",
        "collector",
        "archive",
    ]
    assert installed.read_text() == image_env(previous)


def test_split_database_profile_does_not_activate_an_unconfigured_archive(release_host):
    previous, _, installed, image_env, run = release_host
    (installed.parent / "archive.env").unlink()
    result, commands = run(changed=set(), split_roles=True)
    assert result.returncode == 0, result.stderr
    probes = [
        line for line in commands if line.endswith("python -m app.storage verify-role")
    ]
    assert [line.split()[-5] for line in probes] == ["web", "collector"]
    assert all("--env-file postgres-roles.env" in line for line in probes)
    assert not any(" up " in line and line.endswith(" archive") for line in commands)
    assert (installed.parent / "applied-postgres-roles-env").is_file()
    assert installed.read_text() == image_env(previous)


def test_failed_web_rolls_back_web_only(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed={"web"}, bad_web=True)
    assert result.returncode != 0
    assert "Restored the previous images" in result.stderr
    assert sum(" up " in line and line.endswith(" web") for line in commands) == 2
    assert not any(
        " up " in line and line.endswith((" collector", " archive"))
        for line in commands
    )
    assert installed.read_text() == image_env(previous)


def test_forward_migration_backs_up_and_releases_together(release_host):
    _, candidate, installed, image_env, run = release_host
    result, commands = run(changed=set(ROLES), pending=1)
    assert result.returncode == 0, result.stderr
    stops = [i for i, command in enumerate(commands) if " stop " in command]
    backup = next(i for i, command in enumerate(commands) if " pg_dump " in command)
    migrate = next(
        i
        for i, command in enumerate(commands)
        if command.endswith("app.storage migrate")
    )
    rollout = next(
        i for i, command in enumerate(commands) if command.endswith("180 web collector")
    )
    assert len(stops) == 2 and max(stops) < backup < migrate < rollout
    assert "-Fc -Z1" in commands[backup]
    assert not any("stop db" in line for line in commands)
    (dump,) = (installed.parent / "backups").glob("before-migration.*.dump")
    assert dump.read_text() == "dump\n"
    assert installed.read_text() == image_env(candidate)


def test_interrupted_release_does_not_publish_a_partial_migration_dump(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed=set(ROLES), pending=1, interrupted_dump=True)
    assert result.returncode == -9
    directory = installed.parent / "backups"
    assert not list(directory.glob("before-migration.*.dump"))
    (partial,) = directory.glob(".before-migration.partial.*")
    assert partial.read_text() == "dump\n"
    assert not any(command.endswith("app.storage migrate") for command in commands)
    assert installed.read_text() == image_env(previous)


def test_wrong_image_label_fails_before_compose(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed={"web"}, bad_label=True)
    assert result.returncode != 0
    assert not any(command.startswith("compose ") for command in commands)
    assert installed.read_text() == image_env(previous)


def test_first_split_release_accepts_existing_single_image_state(release_host):
    previous, candidate, installed, image_env, run = release_host
    result, _ = run(changed=set(ROLES), legacy=True)
    assert result.returncode == 0, result.stderr
    assert installed.read_text() == image_env(candidate)
    assert installed.with_name("previous-images.env").read_text() == image_env(
        [previous[0]] * 3
    )


def test_managed_bundle_refuses_a_different_owner_database_before_rollout(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed={"web"}, bad_managed=True)
    assert result.returncode != 0
    assert "Managed host configuration validation failed" in result.stderr
    assert not any(" up " in line or " stop " in line for line in commands)
    assert installed.read_text() == image_env(previous)
    assert (installed.parent / "compose.yml").read_text() == "original-compose\n"
    assert (
        installed.parent / "caddy/predict.Caddyfile"
    ).read_text() == "original-proxy\n"


@pytest.mark.parametrize("fault", ["writable", "bypass"])
def test_managed_bundle_rejects_writable_web_owner_state(release_host, fault):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed={"web"}, web_state_fault=fault)
    assert result.returncode != 0
    assert "Managed host configuration validation failed" in result.stderr
    assert not any(" up " in line or " stop " in line for line in commands)
    assert installed.read_text() == image_env(previous)


@pytest.mark.parametrize(
    "pending, message",
    [
        (
            1,
            "Schema maintenance required; current services unchanged. Use the full maintenance release for backup and migration.",
        ),
        (
            "unknown",
            "Fast release could not verify the existing schema; current services unchanged.",
        ),
    ],
    ids=["pending", "unverified"],
)
def test_fast_release_refuses_pending_schema_before_touching_services(
    release_host, pending, message
):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed={"web"}, pending=pending, fast=True)
    assert result.returncode == 1
    assert result.stderr.splitlines()[-1] == message
    assert not any(
        " up " in line or " stop " in line or " pg_dump " in line for line in commands
    )
    assert installed.read_text() == image_env(previous)
    assert (installed.parent / "compose.yml").read_text() == "original-compose\n"
    assert not any(line.startswith("systemctl") for line in commands)


def test_fast_release_refuses_new_pending_schema_after_recheck(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed={"web"}, database_fault="late", fast=True)
    assert result.returncode != 0
    assert "Schema changed during fast release" in result.stderr
    assert any(" up -d --wait --no-recreate db" in c for c in commands)
    assert not any(
        " stop " in c
        or " pg_dump " in c
        or "app.storage migrate" in c
        or " up -d --no-deps" in c
        for c in commands
    )
    assert installed.read_text() == image_env(previous)


def test_fast_release_of_unchanged_schema_uses_no_backup(release_host):
    _, _, _, _, run = release_host
    result, commands = run(changed={"web"}, fast=True)
    assert result.returncode == 0, result.stderr
    assert not any(
        " pg_dump " in line or "app.storage migrate" in line for line in commands
    )


def test_failed_migration_command_after_commit_cannot_restart_older_roles(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(
        changed=set(ROLES), pending=1, migration_failure_after_commit=True
    )
    assert result.returncode != 0
    assert "Previous roles were not restarted" in result.stderr
    assert any(" pg_dump " in line for line in commands)
    assert any(" app.storage migrate" in line for line in commands)
    assert not any(
        " start " in line or " up -d --no-deps " in line for line in commands
    )
    assert installed.read_text() == image_env(previous)


@pytest.mark.parametrize("cap", ["4.5", "4.75", "16"])
def test_guarded_release_accepts_shared_bounded_sql_increase(release_host, cap):
    _, _, installed, _, run = release_host
    result, commands = run(
        changed={"web", "collector"}, managed_changed=True, database_caps=(cap, cap)
    )
    assert result.returncode == 0, result.stderr
    assert (installed.parent / "compose.yml").read_text() == "candidate-compose\n"
    assert not any(
        " pg_dump " in line or "app.storage migrate" in line for line in commands
    )


@pytest.mark.parametrize("caps", [("4", "4.5"), ("5", "5"), ("17", "17")])
def test_guarded_release_rejects_mismatched_or_unbounded_sql_guard(release_host, caps):
    previous, _, installed, image_env, run = release_host
    result, _ = run(changed={"web", "collector"}, database_caps=caps)
    assert result.returncode != 0
    assert (
        "Web and collector must use the same supported SQL storage guard"
        in result.stderr
    )
    assert installed.read_text() == image_env(previous)


def test_success_installs_managed_configuration_after_all_service_health(release_host):
    _, _, installed, _, run = release_host
    result, commands = run(changed={"web"})
    assert result.returncode == 0, result.stderr
    inspected = [i for i, line in enumerate(commands) if "{{.State.Status}}" in line]
    assert any("{{.Image}} fixture-db" in line for line in commands)
    reload = next(
        i for i, line in enumerate(commands) if line == "systemctl reload caddy"
    )
    assert len(inspected) == 4 and max(inspected) < reload
    assert (
        installed.parent / "caddy/predict.Caddyfile"
    ).read_text() == "candidate-proxy\n"
    assert (installed.parent / "release.sh").read_text() == RELEASE.read_text()
    assert (installed.parent / "release.sh").stat().st_mode & 0o777 == 0o755
    assert commands[-1] == "cleanup-images"


def test_proxy_reload_failure_restores_files_and_rolls_back_changed_web(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed={"web"}, bad_proxy=True)
    assert result.returncode != 0
    assert "inspect configuration recovery" in result.stderr
    assert installed.read_text() == image_env(previous)
    assert (installed.parent / "compose.yml").read_text() == "original-compose\n"
    assert (installed.parent / "release.sh").read_text() == "original-release\n"
    assert (
        installed.parent / "caddy/predict.Caddyfile"
    ).read_text() == "original-proxy\n"
    assert sum(line == "systemctl reload caddy" for line in commands) == 2
    assert sum(" up " in line and line.endswith(" web") for line in commands) == 2
    assert "cleanup-images" not in commands


def test_archive_health_failure_is_a_failed_release_even_after_rollback(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed={"archive"}, bad_archive=True)
    assert result.returncode != 0
    assert "candidate archive failed its health check" in result.stderr
    assert "Restored the previous images" in result.stderr
    rollouts = [
        line for line in commands if " up " in line and line.endswith(" archive")
    ]
    assert len(rollouts) == 2
    assert all("--wait --wait-timeout 180" in line for line in rollouts)
    assert installed.read_text() == image_env(previous)
    assert not any(line.startswith("systemctl") for line in commands)


def test_host_release_keeps_its_log_and_finishes_after_disconnect(tmp_path):
    result = subprocess.run(
        [
            "bash",
            "-c",
            """
source "$1"
release() {
    kill -HUP 0
    echo 'Previous images restored after failed health check.'
    return 1
}
run_release
""",
            "fixture",
            str(RELEASE),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        start_new_session=True,
        timeout=10,
    )
    assert result.returncode != 0
    assert "Previous images restored" in (tmp_path / "last-release.log").read_text()


def test_reused_unhealthy_service_cannot_produce_success(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed=set(), unhealthy_reused="web")
    assert result.returncode != 0
    assert "Configured service is not healthy: web" in result.stderr
    assert installed.read_text() == image_env(previous)
    assert not any(line.startswith("systemctl") for line in commands)
    assert "cleanup-images" not in commands


@pytest.mark.parametrize("failure", ["", "restart", "unhealthy", "proxy"])
def test_web_compose_change_never_restarts_collector_on_failure_or_rollback(
    release_host, failure
):
    previous, _, installed, image_env, run = release_host
    result, commands = run(
        changed={"web"},
        fast=True,
        managed_changed=True,
        database_fault=failure,
        bad_proxy=failure == "proxy",
        unhealthy_reused="collector" if failure == "unhealthy" else "",
    )
    assert (result.returncode == 0) == (not failure), result.stderr
    assert any(" up -d --wait --no-recreate db" in c for c in commands)
    assert sum(" up " in c and c.endswith(" web") for c in commands) == (
        2 if failure else 1
    )
    assert not any(
        " stop " in c or (" up " in c and c.endswith((" collector", " archive")))
        for c in commands
    )
    if failure:
        assert installed.read_text() == image_env(previous)
        assert "PREDICT_RELEASE_DEPLOYED" not in result.stderr


@pytest.mark.parametrize(
    "change",
    [
        "collector",
        "db",
        "shared",
        "drift",
        "archive",
        "missing",
        "unapplied",
        "unmarked",
        "unverified",
    ],
)
def test_automatic_release_refuses_unsafe_collection_replacement(release_host, change):
    previous, _, installed, image_env, run = release_host
    if change == "unmarked":
        installed.with_name("collection-enabled").unlink()
    if change == "unverified":
        installed.with_name("applied-archive-env").unlink()
    if change == "unapplied":
        installed.with_name("compose.yml").write_text("edited\n")
    if change == "missing":
        installed.unlink()
    if change == "drift":
        installed.with_name("applied-compose.yml").write_text("other\n")
    if change == "archive":
        installed.with_name("applied-archive-env").write_text("prior\n")
    result, commands = run(
        changed={"web", "collector"} if change == "collector" else {"web"},
        fast=True,
        database_change=change == "db",
        database_fault=change,
        managed_changed=change == "shared",
        db_config_change=change == "shared",
    )
    assert result.returncode != 0
    assert "Collection continuity unavailable" in result.stderr
    assert not any(" stop " in c or " up " in c or " pg_dump " in c for c in commands)
    if change == "missing":
        assert not installed.exists()
    else:
        assert installed.read_text() == image_env(previous)
    assert "PREDICT_RELEASE_DEPLOYED" not in result.stderr


@pytest.mark.parametrize(
    "fault", ["", "startup", "proxy", "restart", "stale", "archive", "wrong-image"]
)
def test_collector_window_is_consumed_once_after_other_roles(release_host, fault):
    previous, candidate, installed, image_env, run = release_host
    permit = collector_permit(installed)
    if fault == "proxy":
        installed.with_name("caddy").joinpath("predict.Caddyfile").write_text("other")
    result, commands = run(
        changed=set(ROLES),
        fast=True,
        database_fault=fault,
        bad_proxy=fault == "proxy",
        bad_archive=fault == "archive",
        tip_sequence=[SHA, SHA, "b" * 40 if fault == "stale" else SHA],
    )
    assert (result.returncode == 0) == (not fault), result.stderr
    assert installed.read_text() == image_env(previous if fault else candidate)
    started = fault in ("", "startup", "wrong-image")
    assert permit.exists() != started
    assert ("PREDICT_COLLECTOR_MAINTENANCE_STARTED" in result.stderr) == started
    updates = [
        line.split("180 ")[-1] for line in commands if " up " in line and "180 " in line
    ]
    if started:
        assert updates[:3] == ["web", "archive", "collector"]
        assert updates[3:] == (["web collector archive"] if fault else [])
        if fault:
            retry, retried = run(changed=set(ROLES), fast=True)
            assert retry.returncode != 0 and not any(" up " in c for c in retried)
    else:
        assert all("collector" not in update for update in updates)
    assert not any(" migrate" in c or " stop " in c for c in commands)


@pytest.mark.parametrize(
    "fault",
    [
        "held",
        "overrun",
        "publication",
        "paper",
        "missing",
        "revision",
        "worker",
        "expired",
        "future",
        "unsafe",
        "link",
        "config",
        "database",
        "late",
        "unhealthy",
    ],
)
def test_collector_window_rejects_drift(release_host, fault):
    previous, _, installed, image_env, run = release_host
    permit = collector_permit(installed, fault)
    if fault == "revision":
        permit.write_text(permit.read_text().replace(SHA, "b" * 40))
    if fault == "worker":
        permit.write_text(permit.read_text().replace("first", "other"))
    if fault == "expired":
        os.utime(permit, (1, 1))
    if fault == "future":
        os.utime(permit, (4102444800, 4102444800))
    if fault == "unsafe":
        permit.chmod(0o644)
    if fault == "link":
        original = permit.rename(permit.with_name("other"))
        permit.symlink_to(original)
    if fault == "config":
        installed.with_name("applied-archive-env").write_text("changed")
    result, commands = run(
        fast=True,
        changed=set(ROLES),
        database_change=fault == "database",
        database_fault=fault,
        tip_sequence=[SHA] * 3,
        unhealthy_reused="collector" if fault == "unhealthy" else "",
    )
    assert result.returncode != 0
    if fault in ("paper", "held", "overrun", "publication", "missing"):
        assert not any(" up " in c and c.endswith(" collector") for c in commands)
        assert "Collector maintenance preconditions changed" in result.stderr
    else:
        assert not any(
            " stop " in c or (" up " in c and not c.endswith(" db")) for c in commands
        )
    assert permit.exists() and installed.read_text() == image_env(previous)


def test_compose_change_quiesces_writers_before_database_reconfiguration(release_host):
    _, _, installed, _, run = release_host
    result, commands = run(changed=set(), managed_changed=True, db_config_change=True)
    assert result.returncode == 0, result.stderr
    stops = [i for i, line in enumerate(commands) if " stop " in line]
    db = next(
        i for i, line in enumerate(commands) if " up " in line and line.endswith(" db")
    )
    assert len(stops) == 2 and max(stops) < db
    assert (installed.parent / "compose.yml").read_text() == "candidate-compose\n"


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


@pytest.mark.parametrize("pending", [0, 2])
def test_database_pin_validates_dump_before_switch_and_preserves_disabled_roles(
    release_host, pending
):
    _, _, installed, _, run = release_host
    installed.with_name("collection-enabled").unlink()
    installed.with_name("archive.env").unlink()
    result, commands = run(
        changed={"web"}, database_change=True, fast=not pending, pending=pending
    )
    assert result.returncode == 0, result.stderr
    stop = next(i for i, c in enumerate(commands) if " stop " in c and "web" in c)
    (dump,) = [i for i, c in enumerate(commands) if " pg_dump " in c]
    verify = next(i for i, c in enumerate(commands) if " pg_restore " in c)
    db = next(i for i, c in enumerate(commands) if " up " in c and c.endswith(" db"))
    assert stop < dump < verify < db
    assert not any(
        " up " in c and c.endswith((" collector", " archive")) for c in commands
    )
    assert "PREDICT_DATABASE_VERIFIED " + POSTGRES_PREFIX + "2" * 64 in result.stderr
    assert installed.with_name("running-db").read_text().strip() == f"sha256:{2:064d}"


@pytest.mark.parametrize("fault", ["drift", "pull", "dump"])
def test_database_pin_preparation_failure_preserves_original_database(
    release_host, fault
):
    previous, _, installed, image_env, run = release_host
    result, commands = run(changed={"web"}, database_change=True, database_fault=fault)
    assert result.returncode != 0
    assert not any(" up " in c and c.endswith(" db") for c in commands)
    if fault == "dump":
        assert not list((installed.parent / "backups").glob("*.dump"))
        assert any(" start " in c or " up " in c for c in commands)
    else:
        assert not any(" stop " in c for c in commands)
    assert installed.read_text() == image_env(previous)


@pytest.mark.parametrize(
    "fault",
    ["startup", "identity", "cluster", "schema", "auth", "web", "archive", "proxy"],
)
def test_database_pin_failure_restores_database_before_previous_roles(
    release_host, fault
):
    previous, _, installed, image_env, run = release_host
    result, commands = run(
        changed=set(ROLES),
        database_change=True,
        database_fault=fault,
        split_roles=fault == "auth",
        unhealthy_reused="web" if fault == "web" else "",
        bad_archive=fault == "archive",
        bad_proxy=fault == "proxy",
    )
    assert result.returncode != 0
    assert "PREDICT_RELEASE_DEPLOYED" not in result.stderr
    assert installed.read_text() == image_env(previous)
    assert installed.with_name("running-db").read_text().strip() == f"sha256:{1:064d}"
    switches = [i for i, c in enumerate(commands) if " up " in c and c.endswith(" db")]
    assert len(switches) == 2
    candidate, prior = switches
    assert any(" stop " in c and "web" in c for c in commands[candidate:prior])
    restore = next(i for i, c in enumerate(commands) if i > prior and " up " in c)
    assert commands[restore].endswith(" web collector archive")
    assert any("app.storage migration-status" in c for c in commands[prior:restore])
    assert "active " + " ".join(previous) in commands[restore:]
    if fault == "web":
        assert "Restored the previous images" not in result.stderr
    else:
        assert "Restored the previous images" in result.stderr


def test_database_pin_blocks_roles_when_database_restore_is_unverified(release_host):
    _, _, _, _, run = release_host
    result, commands = run(
        changed=set(ROLES),
        database_change=True,
        database_fault="rollback",
        bad_archive=True,
    )
    assert result.returncode != 0
    assert "Restored the previous images" not in result.stderr
    assert "PREDICT_RELEASE_DEPLOYED" not in result.stderr
    assert [c for c in commands if " up " in c][-1].endswith(" db")


def test_database_pin_with_failed_committed_migration_keeps_writers_off(release_host):
    previous, _, installed, image_env, run = release_host
    result, commands = run(
        changed=set(ROLES),
        database_change=True,
        pending=1,
        migration_failure_after_commit=True,
    )
    assert result.returncode != 0
    assert "Database recovery is unverified" in result.stderr
    assert "Restored the previous images" not in result.stderr
    assert not any(" start " in c or " up -d --no-deps " in c for c in commands)
    assert sum(" pg_dump " in c for c in commands) == 1
    assert installed.read_text() == image_env(previous)


def test_database_pin_rollback_leaves_disabled_roles_off(release_host):
    _, _, installed, _, run = release_host
    installed.with_name("collection-enabled").unlink()
    installed.with_name("archive.env").unlink()
    result, commands = run(changed={"web"}, database_change=True, bad_web=True)
    assert result.returncode != 0
    assert "Restored the previous images" in result.stderr
    assert [c.split()[-1] for c in commands if " up " in c] == [
        "db",
        "web",
        "db",
        "web",
    ]


def test_cleanup_failure_is_a_maintenance_warning_after_verified_install(release_host):
    _, _, installed, _, run = release_host
    result, commands = run(changed={"web"}, cleanup_failure=True)
    assert result.returncode == 0, result.stderr
    assert "Maintenance warning" in result.stderr
    assert (
        installed.parent / "caddy/predict.Caddyfile"
    ).read_text() == "candidate-proxy\n"
    assert commands[-1] == "cleanup-images"


def test_managed_caddy_staging_requires_one_known_import(tmp_path):
    stage = run_path(str(ROOT / "deploy/managed-config.py"))["stage_caddy"]
    main, site, destination = (
        tmp_path / name for name in ("Caddyfile", "site", "candidate")
    )
    site.touch()
    main.write_text(
        "{\n    email owner@example.invalid\n}\nimport /etc/caddy/predict.Caddyfile\n"
    )
    stage(main, site, destination)
    assert 'import "' + str(site) + '"' in destination.read_text()
    main.write_text("import /etc/caddy/unmanaged.Caddyfile\n")
    with pytest.raises(ValueError, match="exactly once"):
        stage(main, site, destination)


def test_managed_paper_mount_is_optional_and_private_to_web(tmp_path):
    validate = run_path(str(ROOT / "deploy/managed-config.py"))[
        "validate_paper_credentials"
    ]
    key_mount = dict(
        type="bind",
        source=str(tmp_path / "novig-paper"),
        target="/run/predict-novig-paper",
        read_only=True,
    )
    services = {
        "web": {"volumes": [key_mount]},
        "collector": {},
        "archive": {},
        "db": {},
    }
    validate(services, tmp_path)
    key_mount["read_only"] = False
    with pytest.raises(ValueError, match="read-only web mount"):
        validate(services, tmp_path)
    key_mount["read_only"] = True
    services["collector"]["environment"] = {
        "NOVIG_PAPER_TRADING_KEY_FILE": "/run/predict-novig-paper/trading.pem"
    }
    with pytest.raises(ValueError, match="private to Predict web"):
        validate(services, tmp_path)


def test_managed_owner_proxy_requires_permissioned_host_paths(tmp_path, monkeypatch):
    import pwd
    import stat
    from types import SimpleNamespace

    module = run_path(str(ROOT / "deploy/managed-config.py"))
    validate = module["owner_proxy_permissions"]
    monkeypatch.setattr(
        pwd, "getpwnam", lambda _: SimpleNamespace(pw_uid=999, pw_gid=983)
    )
    nodes = {
        Path("/run/predict-owner-proxy"): (stat.S_IFDIR | 0o2750, 10001, 983),
        Path("/run/predict-caddy-admin"): (stat.S_IFDIR | 0o700, 999, 983),
        Path("/run/predict-caddy-admin/admin.sock"): (stat.S_IFSOCK | 0o755, 999, 983),
        tmp_path / "owner-auth": (stat.S_IFDIR | 0o700, 10001, 10001),
        tmp_path / "owner-auth/predict-auth": (stat.S_IFREG | 0o400, 10001, 10001),
    }

    def metadata(path):
        mode, uid, gid = nodes[path]
        return SimpleNamespace(st_mode=mode, st_uid=uid, st_gid=gid)

    monkeypatch.setattr(Path, "lstat", metadata)
    validate(tmp_path)
    for path, (mode, uid, gid) in list(nodes.items()):
        nodes[path] = (mode, uid, gid + 1)
        with pytest.raises(ValueError, match="permissioned owner proxy"):
            validate(tmp_path)
        nodes[path] = (mode, uid, gid)


@pytest.mark.parametrize(
    "fault",
    [
        "",
        "no-owner",
        "drain",
        "confirm",
        "paper",
        "held",
        "overrun",
        "publication",
        "main",
        "controls",
        "killed",
        "startup",
        "startup-paid",
        "wrong-image",
        "late-health",
    ],
)
def test_automatic_drained_replacement(release_host, fault):
    previous, candidate, installed, image_env, run = release_host
    root = installed.parent
    permit = collector_permit(
        installed, fault if fault in ("held", "overrun", "publication") else "resolved"
    )
    permit.unlink()
    (root / "capable").touch()
    result, commands = run(
        changed=set(ROLES),
        fast=True,
        database_fault=fault,
        tip_sequence=[SHA, SHA, SHA, "b" * 40 if fault == "main" else SHA],
    )
    assert (result.returncode == 0) == (not fault), result.stderr
    assert installed.read_text() == image_env(previous if fault else candidate)
    assert ("PREDICT_RELEASE_DEPLOYED" in result.stderr) == (not fault)
    stop = [
        i for i, c in enumerate(commands) if c == "stop --timeout 120 fixture-collector"
    ]
    if fault == "no-owner":
        assert not any(" up " in c for c in commands)
    if fault in ("controls", "killed", "startup-paid"):
        # A failed stop or newly unsettled paid work invalidates restart authority.
        assert len(stop) == 1
        restarts = [
            c
            for c in commands[stop[0] + 1 :]
            if (" up " in c or " start " in c) and " collector" in c
        ]
        assert len(restarts) == int(fault == "startup-paid")
        assert "Verified new collector owner" not in result.stderr
        if fault != "startup-paid":
            assert "Collector shutdown unverified" in result.stderr
            assert any(c.endswith(" web archive") for c in commands[stop[0] :])
    elif fault in ("", "startup", "wrong-image", "late-health"):
        assert len(stop) == (2 if fault == "late-health" else 1), result.stderr
        if fault == "wrong-image":
            assert "Inspect the affected services" in result.stderr
            assert "Restored the previous images" not in result.stderr
            return
        if fault == "late-health":
            assert any(
                "release_drain confirm " in c for c in commands[stop[0] : stop[1]]
            )
        assert any(" up " in c and c.endswith(" archive") for c in commands[: stop[0]])
        assert any("release_drain confirm " in c for c in commands[: stop[0]])
        assert "Verified new collector owner" in result.stderr
        if fault:
            assert "Restored the previous images" in result.stderr
    else:
        assert not stop
        assert not any(" up " in c and " collector" in c for c in commands)
        if fault != "no-owner":
            assert "Restored the previous images" in result.stderr
            assert "Verified new collector owner" not in result.stderr
        if fault not in ("no-owner", "drain"):
            assert any("release_drain cancel" in c for c in commands)
    assert not permit.exists()


def test_locked_packages_survive_retirement_and_reject_corruption(tmp_path):
    script = tmp_path / "packages.sh"
    shutil.copyfile(ROOT / "deploy/alpine/packages.sh", script)
    (tmp_path / "SHA256SUMS").write_text(
        f"{sha256(b'approved').hexdigest()}  signed.apk\n"
    )
    packages = tmp_path / "packages"
    packages.mkdir()
    (packages / "extra.apk").write_bytes(b"other")
    for name, body in {
        "wget": 'echo fetch >> ../calls\ntest -f ../available || exit 1\nprintf approved > "$6"',
        "apk": 'echo "$@" >> ../calls',
    }.items():
        tool = tmp_path / name
        tool.write_text("#!/bin/sh\n" + body + "\n")
        tool.chmod(0o755)

    def run():
        return subprocess.run(
            ["sh", script, "--install"],
            env={"PATH": f"{tmp_path}:{os.environ['PATH']}"},
        ).returncode

    available = tmp_path / "available"
    available.touch()
    assert run() == 0
    available.unlink()
    assert run() == 0
    (packages / "signed.apk").write_bytes(b"changed")
    assert run() == 3
    (packages / "signed.apk").unlink()
    assert run() == 2
    install = "add --no-network --no-cache ./signed.apk"
    assert (tmp_path / "calls").read_text().splitlines() == [
        "fetch",
        install,
        install,
        "fetch",
    ]
