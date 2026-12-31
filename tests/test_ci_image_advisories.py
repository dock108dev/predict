"""Qualification must prove the expected image and inventory before reporting clean."""

from datetime import UTC, datetime, timedelta, timezone
import hashlib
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
NOW = datetime(2026, 12, 21, 0, 0, 0, tzinfo=UTC)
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


def test_builder_and_runtime_must_inherit_the_same_patched_stage():
    dockerfile = (ROOT / "Dockerfile").read_text()
    for stage in ("runtime", "dependencies"):
        with pytest.raises(ValueError, match="changed build stages"):
            targets(
                manifest(),
                dockerfile.replace("FROM base AS " + stage, "FROM uv AS " + stage),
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
                "Type": "alpine",
                "Class": "os-pkgs",
                "Target": "Alpine",
                "Packages": [
                    {"Name": n, "Version": "1", "ID": n + "@1"}
                    for n in ("busybox", "musl", "sqlite-libs")
                ],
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
        "missing-version",
        "invalid-fix",
        "unknown-severity",
        "stale",
        "future",
        "historical",
    ],
)
def test_scan_reports_actual_coverage(tmp_path, monkeypatch, case):
    data = report()
    if case in {"findings", "missing-version", "invalid-fix", "unknown-severity"}:
        finding = dict(
            Severity="HIGH",
            PkgName="musl",
            InstalledVersion="1",
            VulnerabilityID="fixture",
        )
        if case == "missing-version":
            del finding["InstalledVersion"]
        elif case == "invalid-fix":
            finding["FixedVersion"] = []
        elif case == "unknown-severity":
            finding["Severity"] = "private"
        data["Results"][0]["Vulnerabilities"] = [finding]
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
            updated = {
                "historical": "2001-01-01T00:00:00Z",
                "stale": "2001-01-01T00:00:00Z",
                "future": "2099-01-01T00:00:00Z",
            }.get(case, "2026-12-20T19:07:01Z")
            (db / "metadata.json").write_text(
                json.dumps(
                    {
                        "Version": 2,
                        "UpdatedAt": updated,
                        "DownloadedAt": NOW.isoformat(),
                        "unexpected": "private",
                    }
                )
            )
            (db / "trivy.db").write_bytes(b"database")
        elif "/sbin/apk" in args:
            assert "--network" in args and "none" in args and "--read-only" in args
            assert args[args.index("--from") + 1] == "installed"
            names = ["busybox", "musl", "sqlite-libs"]
            if case == "missing-os-package":
                names.append("extra")
            return json.dumps([dict(name=n, version="1") for n in names])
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
    record = dict(
        images=[target], platform="linux/amd64", historical=case == "historical"
    )
    if case in {"stale", "future"}:
        with pytest.raises(advisories.DatabaseError, match="Stale|future"):
            advisories.scan(tmp_path, record, now=NOW)
        assert not (tmp_path / "web.json").exists()
        return
    advisories.scan(tmp_path, record, now=NOW)
    assert set(record["database_metadata"]) == {"Version", "UpdatedAt"}
    expected = {"clear": "clear", "historical": "clear", "findings": "findings"}.get(
        case, "unavailable"
    )
    assert target["status"] == expected
    path = tmp_path / "web.json"
    assert path.exists() == (expected != "unavailable")
    if path.exists():
        assert target["report_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize(
    "seconds,valid",
    [
        (86401, False),
        (86400, True),
        (86399, True),
        (-299, True),
        (-300, True),
        (-301, False),
    ],
)
def test_freshness_uses_publication_time_in_utc(seconds, valid):
    published = (NOW - timedelta(seconds=seconds)).astimezone(
        timezone(timedelta(hours=2))
    )
    record = dict(
        historical=False,
        database=advisories.DATABASE + "@" + DB,
        database_sha256="f" * 64,
        database_metadata={"Version": 2, "UpdatedAt": published.isoformat()},
    )
    if valid:
        advisories.validate_database(record, now=NOW)
    else:
        with pytest.raises(advisories.DatabaseError):
            advisories.validate_database(record, now=NOW)


@pytest.mark.parametrize(
    "timestamp",
    [
        None,
        "private",
        "2026-12-21T00:00:00",
        "2026-12-21X00:00:00Z",
        "2026-12-21T00:00:00+00:99",
        "2099-01-01T00:00:00Z",
    ],
)
def test_historical_mode_still_requires_valid_metadata(timestamp):
    record = dict(
        historical=True,
        database=advisories.DATABASE + "@" + DB,
        database_sha256="f" * 64,
        database_metadata={"Version": 2, "UpdatedAt": timestamp},
    )
    with pytest.raises(advisories.DatabaseError):
        advisories.validate_database(record, now=NOW)


def test_historical_comparison_requires_explicit_pin(tmp_path, monkeypatch):
    monkeypatch.delenv("TRIVY_DB_DIGEST", raising=False)
    with pytest.raises(advisories.DatabaseError, match="TRIVY_DB_DIGEST"):
        advisories.scan(tmp_path, dict(historical=True), now=NOW)


@pytest.mark.parametrize(
    "fault",
    [
        "missing-db",
        "empty-db",
        "missing-metadata",
        "bad-json",
        "missing-date",
        "wrong-version",
    ],
)
def test_invalid_database_cannot_supply_scan_evidence(tmp_path, fault):
    record = dict(historical=False, database=advisories.DATABASE + "@" + DB)
    if fault != "missing-db":
        (tmp_path / "trivy.db").write_bytes(b"" if fault == "empty-db" else b"db")
    metadata = dict(Version=2, UpdatedAt=NOW.isoformat(), private="private")
    if fault == "missing-date":
        del metadata["UpdatedAt"]
    elif fault == "wrong-version":
        metadata["Version"] = 1
    if fault != "missing-metadata":
        (tmp_path / "metadata.json").write_text(
            "private" if fault == "bad-json" else json.dumps(metadata)
        )
    with pytest.raises(advisories.DatabaseError) as error:
        advisories.read_database(tmp_path, record, now=NOW)
    assert "private" not in str(error.value) + json.dumps(record)
    assert "database_metadata" not in record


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


def test_existing_reports_are_preserved_even_if_new_scan_cannot_start(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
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


sarif = load("image_sarif")


def hit(severity="HIGH", version="1.0"):
    return dict(
        VulnerabilityID="CVE-2026-12345",
        Severity=severity,
        PkgName="example",
        InstalledVersion=version,
        FixedVersion="1.3",
        Description="private evidence",
    )


def test_alerts_group_versions_and_roles_but_preserve_separate_database_work():
    rows = [(r, hit()) for r in (*ROLES, "base-dependencies", "postgres")]
    rows.append(("web", hit("CRITICAL", "1.1")))
    first = sarif.sarif(rows)
    assert first == sarif.sarif(reversed(rows))
    assert "private evidence" not in json.dumps(first)
    (run,) = first["runs"]
    assert run["automationDetails"]["id"] == sarif.CATEGORY
    assert len(run["tool"]["driver"]["rules"]) == 2
    db, app = run["results"]
    assert (
        db["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        == "deploy/compose.yml"
    )
    assert (
        app["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        == "Dockerfile"
    )
    assert db["level"] == "warning" and app["level"] == "error"
    assert "archive, base-dependencies, collector, web" in app["message"]["text"]
    assert "1.3" in app["message"]["text"]
    updated = sarif.sarif([("collector", hit(version="1.2"))])["runs"][0]["results"][0]
    assert updated["partialFingerprints"] == app["partialFingerprints"]
    assert db["partialFingerprints"] != app["partialFingerprints"]
    assert sarif.sarif([])["runs"][0]["results"] == []


@pytest.mark.parametrize(
    "fault", ["partial", "unavailable", "count", "sha", "platform", "inventory", "none"]
)
def test_only_complete_evidence_can_replace_security_results(
    tmp_path, monkeypatch, fault
):
    metrics = dict(
        schema=2,
        sha=SHA,
        local=False,
        historical=False,
        database=advisories.DATABASE + "@" + DB,
        database_sha256="f" * 64,
        database_metadata={"UpdatedAt": datetime.now(UTC).isoformat(), "Version": 2},
        platform=advisories.PLATFORM,
        scanner=advisories.SCANNER,
        status="clear",
        images=[],
    )

    def validate(data, target, platform):
        from collections import Counter

        target["packages"] = {"debian": 1}
        return Counter()

    monkeypatch.setattr(sarif.scan, "validate_report", validate)
    for name in sarif.TARGETS:
        metrics["images"].append(
            dict(
                target=name,
                status="clear",
                packages={"debian": 1},
                severities={},
                report_sha256=hashlib.sha256(b'{"Results": []}').hexdigest(),
            )
        )
        (tmp_path / (name + ".json")).write_text('{"Results": []}')
    last = metrics["images"][-1]
    if fault == "none":
        assert list(sarif.findings(tmp_path, metrics, SHA)) == []
        return
    if fault == "partial":
        metrics["images"].pop()
    elif fault == "unavailable":
        last["status"] = "unavailable"
    elif fault == "count":
        last["severities"] = {"HIGH": 1}
    elif fault == "inventory":
        last["packages"] = {"debian": 2}
    else:
        metrics[fault] = "different"
    with pytest.raises(ValueError):
        list(sarif.findings(tmp_path, metrics, SHA))


@pytest.mark.parametrize("status", ["complete", "failed", "pending", "stale"])
def test_publisher_requires_current_main_and_server_confirmation(monkeypatch, status):
    import base64
    import gzip

    report_data = sarif.sarif([("web", hit())])
    posts = []

    def api(path, body=None):
        if path.startswith("git/"):
            return {"object": {"sha": SHA if status != "stale" else "b" * 40}}
        if body:
            posts.append(body)
            return {"id": "123"}
        assert path == "code-scanning/sarifs/123"
        return {"processing_status": status}

    monkeypatch.setattr(sarif, "api", api)
    monkeypatch.setattr(sarif.time, "sleep", lambda _: None)
    monkeypatch.setenv("GITHUB_REPOSITORY", sarif.REPO)
    monkeypatch.setenv("GITHUB_REF", "refs/pull/1/merge")
    with pytest.raises(ValueError):
        sarif.publish(report_data, SHA)
    assert not posts
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    if status == "complete":
        sarif.publish(report_data, SHA)
        (body,) = posts
        assert body["commit_sha"] == SHA and body["ref"] == "refs/heads/main"
        assert (
            json.loads(gzip.decompress(base64.b64decode(body["sarif"]))) == report_data
        )
    else:
        with pytest.raises(
            {"stale": ValueError, "failed": RuntimeError, "pending": TimeoutError}[
                status
            ]
        ):
            sarif.publish(report_data, SHA)
        assert len(posts) == (0 if status == "stale" else 1)


@pytest.mark.parametrize("case", ["valid", "invalid", "duplicate"])
def test_refresh_uses_input_tags_once_then_only_digests(monkeypatch, case):
    images = [dict(target=r, inputs="a" * 64) for r in ROLES]
    refs = []

    def run(*args, env):
        refs.append(args[4])
        if case == "invalid":
            return "latest"
        return "sha256:" + ("a" if case == "duplicate" else str(len(refs))) * 64

    monkeypatch.setattr(advisories, "run", run)
    if case == "valid":
        advisories.resolve_published(images, {})
        for role, ref, image in zip(ROLES, refs, images, strict=True):
            assert ref.endswith(role + "-inputs-" + "a" * 64)
            assert advisories.PIN.fullmatch(image["digest"])
    else:
        with pytest.raises(ValueError):
            advisories.resolve_published(images, {})


def test_only_trusted_main_jobs_publish_and_public_artifacts_keep_counts_only():
    release = (
        (ROOT / ".github/workflows/ci.yml").read_text().split("\n  advisory:", 1)[1]
    )
    preview, refresh = (
        (ROOT / ".github/workflows/image-security.yml")
        .read_text()
        .split("\n  refresh:", 1)
    )
    assert "      - deploy/fast-release.py" in preview
    assert "      - deploy/alpine/**" in preview
    assert "--network=none --target base" in preview
    assert "pull_request_target" not in preview
    assert "security-events" not in preview and "--publish" not in preview
    assert (
        '--local --compare-base "$BASE_SHA"' in preview
        and "github.token" not in preview
    )
    assert "github.event.pull_request.base.sha" in preview and "HEAD^1" in preview
    assert "--published-inputs" in refresh and "secrets." not in refresh
    for job in (release, refresh):
        assert "github.ref == 'refs/heads/main'" in job
        assert "security-events: write" in job and "continue-on-error" not in job
        assert "image_sarif.py --publish" in job
        assert [
            s.strip() for s in job.splitlines() if s.strip().startswith("path:")
        ] == ["path: test-results/image-advisories/metrics.json"]


@pytest.mark.parametrize(
    "case", ["match", "digest", "size", "media", "multiple", "both-failed"]
)
def test_mirror_outage_cannot_change_pinned_database(case, monkeypatch):
    mirror = advisories.DATABASE + "@" + DB
    fallback = advisories.UPSTREAM_DATABASE + "@" + IMAGE
    layer = dict(
        digest="sha256:" + "b" * 64,
        size=1234,
        mediaType="application/vnd.aquasec.trivy.db.layer.v1.tar+gzip",
    )
    attempts = []

    def run(*args, env):
        if "--download-db-only" in args:
            ref = args[args.index("--db-repository") + 1]
            attempts.append((ref, args[args.index("--cache-dir") + 1]))
            if ref == mirror or case == "both-failed":
                raise subprocess.CalledProcessError(1, "download")
            return ""
        assert env == {"PUBLIC": "1"}
        if "--format" in args:
            assert args[4] == advisories.UPSTREAM_DATABASE + ":2"
            return IMAGE
        assert args[4] in (mirror, fallback)
        layers = [layer.copy()]
        if args[4] == fallback:
            if case == "multiple":
                layers.append(layer)
            elif case == "digest":
                layers[0]["digest"] = DB
            elif case == "size":
                layers[0]["size"] += 1
            elif case == "media":
                layers[0]["mediaType"] = "other"
        return json.dumps(dict(schemaVersion=2, layers=layers))

    monkeypatch.setattr(advisories, "run", run)
    record = {"database": mirror}

    def fetch():
        return advisories.download_database(("docker",), record, {}, {"PUBLIC": "1"})

    if case == "match":
        assert fetch() == "upstream-cache"
        assert record == dict(
            database=mirror, database_fallback=fallback, database_layer=layer["digest"]
        )
    elif case == "both-failed":
        with pytest.raises(subprocess.CalledProcessError):
            fetch()
    else:
        with pytest.raises(ValueError):
            fetch()
        assert attempts == [(mirror, "/scan/cache")]
        return
    assert attempts == [(mirror, "/scan/cache"), (fallback, "/scan/upstream-cache")]


@pytest.mark.parametrize("result", ["match", "changed", "malformed", "offline"])
def test_vendor_watch_checks_both_tags_without_changing_pins(result, capsys):
    watch = load("image_updates")
    pins = targets(manifest())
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
    assert pins == targets(manifest())
    assert failed == (result in {"malformed", "offline"})
    assert ("::error::" in output) == failed
    assert ("::warning::" in output) == (result == "changed")
    assert (DB in summary) == (result == "changed")
    assert "::notice::" not in output + summary
    assert "#234" not in summary and "#235" not in summary
    assert "image qualification" in summary and "does not prove remediation" in summary
    if result == "changed":
        assert "Database engineering should qualify" in summary


def test_comparison_only_rescans_changed_immutable_inputs(monkeypatch):
    current = targets(manifest())
    base = current["postgres"]
    files = {
        SHA + ":Dockerfile": (ROOT / "Dockerfile").read_text(),
        SHA + ":deploy/compose.yml": (ROOT / "deploy/compose.yml").read_text(),
    }

    def show(*args):
        assert args[:2] == ("git", "show")
        return files[args[2]]

    monkeypatch.setattr(advisories, "run", show)
    images = [dict(target=k, digest=v) for k, v in current.items()]
    assert advisories.changed_inputs(SHA, images) == []
    images[-1]["digest"] = base.split("@")[0] + "@" + DB
    assert advisories.changed_inputs(SHA, images) == [
        dict(target="postgres", digest=base, status="unavailable")
    ]
    with pytest.raises(ValueError):
        advisories.changed_inputs("main", images)
    files[SHA + ":deploy/compose.yml"] = files[SHA + ":deploy/compose.yml"].replace(
        base, "postgres:latest"
    )
    with pytest.raises(ValueError):
        advisories.changed_inputs(SHA, images)


def test_preview_compares_advisory_ids_privately_even_at_equal_totals(
    monkeypatch, tmp_path
):
    previous = dict(target="postgres", digest=DB)
    monkeypatch.setattr(sarif.scan, "changed_inputs", lambda *_: [previous.copy()])
    metrics = dict(local=True, base_sha=SHA, images=[], baseline=[previous.copy()])

    def row(identifier, level="HIGH"):
        return "postgres", dict(hit(level), VulnerabilityID=identifier)

    def baseline(directory, images):
        assert directory == tmp_path / "baseline"
        return [row("old"), row("retained-id")]

    monkeypatch.setattr(sarif, "verified_rows", baseline)
    rows = [
        row("new-id"),
        row("retained-id", "CRITICAL"),
        row("retained-id"),
        ("web", hit()),
    ]
    lines, warnings = sarif.pin_summary(tmp_path, metrics, rows)
    text = " ".join(lines)
    assert len(warnings) == 1 and "new advisory" in warnings[0]
    assert "postgres: 1 critical, 1 high" in text
    assert "1 new, 1 no longer reported, 1 retained (1 raised to critical)" in text
    assert "No comparison for unchanged pins" in text
    assert all(
        word not in text
        for word in ("retained-id", "new-id", "example", "private evidence")
    )
    for bad in ([], [dict(previous, digest=IMAGE)]):
        with pytest.raises(ValueError, match="baseline"):
            sarif.pin_summary(tmp_path, dict(metrics, baseline=bad), rows)


def test_incomplete_baseline_fails_preview_without_changing_candidate(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(advisories, "run", lambda *_: SHA)
    candidate = [
        dict(target=name, digest=ref, status="clear")
        for name, ref in targets(manifest()).items()
    ]
    prior = dict(target="postgres", digest=DB, status="unavailable")
    monkeypatch.setattr(advisories, "checked_images", lambda *_: candidate)
    monkeypatch.setattr(advisories, "changed_inputs", lambda *_: [prior])
    monkeypatch.setattr(advisories, "scan", lambda *_: None)
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert advisories.main(local=True, compare_base=SHA, output=tmp_path / "scan") == 1
    assert "previous supplier inventories" in summary.read_text()
    result = json.loads((tmp_path / "scan/metrics.json").read_text())
    assert result["status"] == "unavailable"
    assert result["images"] == candidate
    assert result["baseline"] == [prior]
