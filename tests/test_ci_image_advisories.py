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
    qualified = dockerfile.replace("FROM ", "FROM --platform=$BUILDPLATFORM ", 1)
    assert targets(manifest(), qualified) == targets(manifest())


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
                "Packages": [{"Name": "libc6", "Version": "2.36"}],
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
    target = dict(target="web", digest=IMAGE, inputs="a" * 64, status="unavailable")
    record = dict(images=[target], platform="linux/amd64")
    advisories.scan(tmp_path, record)
    expected = case if case in {"clear", "findings"} else "unavailable"
    assert target["status"] == expected
    assert (tmp_path / "web.json").exists() == (expected != "unavailable")
