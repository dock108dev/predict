from pathlib import Path
import subprocess

import pytest

from tests.ci_support import load

ROOT = Path(__file__).resolve().parents[1]
DB = "sha256:" + "e" * 64
ROLES = ("web", "collector", "archive")


@pytest.mark.parametrize(
    "path",
    [
        "deploy/compose.yml",
        "deploy/bootstrap-release.sh",
        "deploy/managed-config.py",
        "deploy/rehearse-db-image.sh",
        "scripts/rehearse_db_image.py",
        "scripts/rehearse_restore.py",
        "scripts/restore_checkpoint.py",
    ],
)
def test_database_pin_changes_select_complete_release_recovery(path):
    plan = load("fast_checks").plan(ROOT, [path])
    portable = dict(plan["commands"])["portable"]
    if path.startswith("scripts/") or path.endswith("rehearse-db-image.sh"):
        assert "tests/test_rehearse_restore.py" in portable
    assert "tests/test_ci_deploy.py" in portable
    assert "tests/test_ci_image_updates.py" in portable


def test_disposable_replay_can_use_separate_role_images_without_shared_image():
    from tests.system_replay.compose import replay_images

    images = {f"PREDICT_{role.upper()}_IMAGE": role for role in ROLES}
    assert replay_images(images) == images
    assert replay_images(dict(images, PREDICT_IMAGE="fallback")) == images
    assert set(replay_images({"PREDICT_IMAGE": "shared"}).values()) == {"shared"}
    with pytest.raises(ValueError, match="COLLECTOR"):
        replay_images(dict(images, PREDICT_COLLECTOR_IMAGE=""))
    overlay = (ROOT / "deploy/system-replay.compose.yml").read_text()
    assert "PREDICT_IMAGE" not in overlay
    for role in ("WEB", "COLLECTOR"):
        assert f"image: ${{PREDICT_{role}_IMAGE:?" in overlay


def test_replay_releases_worker_state_after_stop_and_always_removes_volumes(tmp_path):
    from tests.system_replay.compose import ComposeReplay

    backend = object.__new__(ComposeReplay)
    backend.workdir = tmp_path
    calls = []

    def compose(*args, **kwargs):
        calls.append(args)
        if args[0] == "run":
            raise RuntimeError("unavailable fixture owner")

    backend.compose = compose
    backend.close()
    assert [args[0] for args in calls] == ["logs", "down"]
    calls.clear()
    (tmp_path / "collector-root").mkdir()
    with pytest.raises(RuntimeError, match="unavailable fixture owner"):
        backend.close()
    assert [args[0] for args in calls] == ["logs", "stop", "run", "down"]
    assert calls[2][:5] == ("run", "--rm", "--no-deps", "-T", "replay_provider")
    assert calls[-1] == ("down", "--volumes", "--remove-orphans")


@pytest.mark.parametrize("result", ["match", "changed", "malformed", "offline"])
def test_vendor_watch_checks_both_tags_without_changing_pins(result, capsys):
    watch = load("image_updates")
    pins = watch.external_images(
        (ROOT / "Dockerfile").read_text(), (ROOT / "deploy/compose.yml").read_text()
    )
    seen = []

    def inspect(*args):
        assert args[:4] == ("docker", "buildx", "imagetools", "inspect")
        # Buildx 0.31 expands the bare field into a multi-line report.
        if args[-1] == "{{.Manifest.Digest}}":
            return "Name: fixture\nDigest: " + DB
        tag = args[4]
        seen.append(tag)
        if len(seen) == 1:
            if result == "offline":
                raise subprocess.CalledProcessError(1, args)
            if result == "malformed":
                return "bad\n::notice::invalid"
            if result == "changed":
                return DB
        return next(
            pin.split("@")[1] for pin in pins.values() if pin.startswith(tag + "@")
        )

    summary, failed = watch.check(pins, inspect)
    output = capsys.readouterr().out
    assert seen == [pins[k].split("@")[0] for k in ("postgres", "base-dependencies")]
    assert pins == watch.external_images(
        (ROOT / "Dockerfile").read_text(), (ROOT / "deploy/compose.yml").read_text()
    )
    assert failed == (result in {"malformed", "offline"})
    assert ("::error::" in output) == failed
    assert ("::warning::" in output) == (result == "changed")
    assert (DB in summary) == (result == "changed")
    assert "::notice::" not in output + summary
    assert "#234" not in summary and "#235" not in summary
    assert "image qualification" in summary and "does not prove remediation" in summary
    if result == "changed":
        assert "Database engineering should qualify" in summary
