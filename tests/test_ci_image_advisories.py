"""Qualification must prove the expected image and inventory before reporting clean."""

import json
from pathlib import Path
import subprocess

import pytest

from tests.ci_support import load


advisories = load("image_advisories")
ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40
IMAGE = "sha256:" + "d" * 64
DB = "sha256:" + "e" * 64
ROLES = ("web", "collector", "archive")


def manifest():
    return dict(
        sha=SHA,
        status="PASS",
        images=[
            dict(
                role=role,
                digest="ghcr.io/dock108dev/predict@sha256:" + ch * 64,
                inputs=ch * 64,
            )
            for role, ch in zip(ROLES, "abc", strict=True)
        ],
    )


def targets(release, dockerfile=None):
    return advisories.targets(
        release,
        SHA,
        dockerfile or (ROOT / "Dockerfile").read_text(),
        (ROOT / "deploy/compose.yml").read_text(),
    )


def test_target_roles_cannot_share_one_digest():
    release = manifest()
    release["images"][1]["digest"] = release["images"][0]["digest"]
    with pytest.raises(ValueError):
        targets(release)


def test_platform_qualified_stage_is_still_scanned():
    dockerfile = (ROOT / "Dockerfile").read_text()
    qualified = dockerfile.replace("FROM ", "FROM --platform=linux/amd64 ", 1)
    assert targets(manifest(), qualified) == targets(manifest())
    for platform in ("linux/arm64", "$BUILDPLATFORM"):
        with pytest.raises(ValueError):
            targets(manifest(), qualified.replace("linux/amd64", platform))


def report():
    return {
        "Metadata": {
            "ImageID": IMAGE,
            "ImageConfig": {
                "architecture": "amd64",
                "os": "linux",
                "config": {
                    "User": "10001:10001",
                    "Labels": {
                        "dev.dock108.predict.role": "web",
                        "dev.dock108.predict.inputs": "a" * 64,
                    },
                },
            },
        },
        "Results": [
            {
                "Type": "debian",
                "Class": "os-pkgs",
                "Target": "Debian",
                "Packages": [{"Name": "libc6", "Version": "2.36", "ID": "libc6@2.36"}],
            },
            {
                "Type": "python-pkg",
                "Class": "lang-pkgs",
                "Target": "Python",
                "Packages": [
                    {
                        "Name": "psycopg",
                        "Version": "3.3.6",
                        "FilePath": "predict/.venv/lib/python3.14/site-packages/psycopg.dist-info/METADATA",
                    }
                ],
            },
        ],
    }


@pytest.mark.parametrize(
    "case",
    [
        "clear",
        "findings",
        "nothing",
        "missing",
        "empty",
        "null",
        "wrong-image",
        "wrong-platform",
        "wrong-role",
        "wrong-input",
        "partial",
        "missing-os-package",
        "missing-venv-package",
        "tool-failure",
    ],
)
def test_scan_reports_actual_coverage(tmp_path, monkeypatch, case):
    data = report()
    if case == "findings":
        data["Results"][0]["Vulnerabilities"] = [
            dict(Severity="HIGH", PkgName="libc6", VulnerabilityID="fixture")
        ]
    elif case == "missing":
        data["Results"] = [{}]
    elif case == "empty":
        data["Results"][0]["Packages"] = []
    elif case == "null":
        data["Results"] = [None]
    elif case == "wrong-image":
        data["Metadata"]["ImageID"] = DB
    elif case == "wrong-platform":
        data["Metadata"]["ImageConfig"]["architecture"] = "arm64"
    elif case in ("wrong-role", "wrong-input"):
        key = "role" if case == "wrong-role" else "inputs"
        data["Metadata"]["ImageConfig"]["config"]["Labels"][
            "dev.dock108.predict." + key
        ] = "collector"
    elif case == "partial":
        data["Results"].pop()

    def fake_run(*args, **kwargs):
        if "--download-db-only" in args:
            mount = args[args.index("--mount") + 1]
            db = Path(mount.split("source=")[1].split(",")[0]) / "cache/db"
            db.mkdir(parents=True)
            (db / "metadata.json").write_text(
                json.dumps({"Version": 2, "UpdatedAt": "2026-12-20T19:07:01Z"})
            )
            (db / "trivy.db").write_bytes(b"database")
        elif "/usr/bin/dpkg-query" in args:
            return "libc6@2.36" + ("\napt@2.6" if case == "missing-os-package" else "")
        elif "/predict/.venv/bin/python" in args:
            return "psycopg@3.3.6" + (
                "\nhttpx@0.28" if case == "missing-venv-package" else ""
            )
        elif "inspect" in args:
            return IMAGE
        elif "--offline-scan" in args:
            if case == "tool-failure":
                raise subprocess.CalledProcessError(1, "fixture")
            return "" if case == "nothing" else json.dumps(data)
        return ""

    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setenv("TRIVY_DB_DIGEST", DB)
    monkeypatch.setattr(advisories, "run", fake_run)
    monkeypatch.setattr(advisories, "exported_config_id", lambda _: IMAGE)
    target = dict(target="web", digest=IMAGE, inputs="a" * 64, status="unavailable")
    record = dict(images=[target], platform="linux/amd64")
    advisories.scan(tmp_path, record)
    expected = case if case in {"clear", "findings"} else "unavailable"
    assert target["status"] == expected
    assert (tmp_path / "web.json").exists() == (expected != "unavailable")


@pytest.mark.parametrize(
    "status,code", [("clear", 0), ("findings", 0), ("unavailable", 1)]
)
def test_release_reports_all_targets_and_retains_partial_results(
    monkeypatch, tmp_path, status, code
):
    release = manifest()
    monkeypatch.setenv("RELEASE_MANIFEST", json.dumps(release))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    def run(*args):
        if args[0] == "git":
            return SHA
        assert args[-1] == "deploy/image-inputs.py"
        return "\n".join(
            entry["role"] + " " + entry["inputs"] for entry in release["images"]
        )

    def scan(output, record):
        assert len(record["images"]) == 6
        for image in record["images"]:
            image["status"] = "clear"
        if status != "clear":
            record["images"][0]["status"] = "findings"
        record["images"][-1]["status"] = status

    monkeypatch.setattr(advisories, "run", run)
    monkeypatch.setattr(advisories, "scan", scan)
    assert advisories.main(output=tmp_path) == code
    data = json.loads((tmp_path / "metrics.json").read_text())
    assert data["status"] == status
    assert data["images"][-1]["target"] == "postgres"
    assert not (tmp_path / "postgres.json").exists()
    assert data["images"][0]["status"] == ("clear" if status == "clear" else "findings")
    assert data["images"][1]["status"] == "clear"


def test_release_rejects_mismatched_fingerprint_before_scan(monkeypatch):
    monkeypatch.setenv("RELEASE_MANIFEST", json.dumps(manifest()))
    monkeypatch.setattr(advisories, "run", lambda *args: "web " + "0" * 64)
    with pytest.raises(ValueError, match="fingerprint"):
        advisories.checked_images(SHA, False)


def test_exported_identity_hashes_config_and_rejects_multiple_images(tmp_path):
    import hashlib
    import io
    import tarfile

    path = tmp_path / "image.tar"
    config = b'{"os":"linux","architecture":"amd64"}'
    for count in (1, 2):
        with tarfile.open(path, "w") as tar:
            manifest = json.dumps([{"Config": "config.json"}] * count).encode()
            for name, body in (("config.json", config), ("manifest.json", manifest)):
                info = tarfile.TarInfo(name)
                info.size = len(body)
                tar.addfile(info, io.BytesIO(body))
        if count == 1:
            assert (
                advisories.exported_config_id(path)
                == "sha256:" + hashlib.sha256(config).hexdigest()
            )
        else:
            with pytest.raises(ValueError):
                advisories.exported_config_id(path)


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
    assert "tests/test_ci_image_advisories.py" in portable


def test_existing_reports_are_preserved_even_if_new_scan_cannot_start(tmp_path):
    prior = tmp_path / "web.json"
    prior.write_text("retained")
    assert advisories.main(output=tmp_path) == 1
    assert prior.read_text() == "retained"
    assert not (tmp_path / "metrics.json").exists()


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
