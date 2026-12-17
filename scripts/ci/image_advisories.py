"""Keep a reproducible advisory record for the checked release images."""

from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


SCANNER = "ghcr.io/aquasecurity/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36"
DATABASE = "mirror.gcr.io/aquasec/trivy-db"
PLATFORM = "linux/amd64"
PIN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9./:_-]+@sha256:[a-f0-9]{64}")
RELEASE_REPOSITORY = "ghcr.io/dock108dev/predict@"
ROLES = ("web", "collector", "archive")


def targets(manifest, revision, dockerfile, compose):
    images = manifest["images"]
    if (
        manifest["status"] != "PASS"
        or manifest["sha"] != revision
        or not re.fullmatch(r"[a-f0-9]{40}", revision)
        or [entry["role"] for entry in images] != list(ROLES)
    ):
        raise ValueError("The prepared manifest does not match the checked revision")
    roles = {entry["role"]: entry["digest"] for entry in images}
    if not all(
        ref.startswith(RELEASE_REPOSITORY) and PIN.fullmatch(ref)
        for ref in roles.values()
    ):
        raise ValueError("Each published role must use a pinned Predict digest")

    stages = set()
    bases = {}
    for source, stage in re.findall(
        r"^FROM\s+(\S+)\s+AS\s+(\S+)\s*$", dockerfile, re.IGNORECASE | re.MULTILINE
    ):
        if source not in stages and source not in bases.values():
            bases["base-" + stage] = source
        stages.add(stage)
    (db,) = re.findall(r"^\s+image:\s+(postgres:\S+)$", compose, re.MULTILINE)
    bases["postgres"] = db
    if not stages.issuperset(ROLES) or not all(
        PIN.fullmatch(ref) for ref in bases.values()
    ):
        raise ValueError("Dockerfile external stages and PostgreSQL must all be pinned")
    return roles | bases


def run(*args, env=None, stdin=None):
    return subprocess.run(
        args, input=stdin, stdout=subprocess.PIPE, env=env, check=True, text=True
    ).stdout.strip()


def scan(output, record):
    db_digest = os.environ.get("TRIVY_DB_DIGEST") or run(
        "docker",
        "buildx",
        "imagetools",
        "inspect",
        DATABASE + ":2",
        "--format",
        "{{.Manifest.Digest}}",
        env={key: value for key, value in os.environ.items() if key != "GH_TOKEN"},
    )
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", db_digest):
        raise ValueError("Could not verify the advisory database digest")
    record["database"] = DATABASE + "@" + db_digest
    with tempfile.TemporaryDirectory(prefix="predict-image-advisories-") as directory:
        work = Path(directory)
        config = work / "config"
        config.mkdir(mode=0o700)
        scan_files = work / "scan"
        scan_files.mkdir()
        env = dict(os.environ, DOCKER_CONFIG=str(config))
        token = env.pop("GH_TOKEN", "")
        if token:
            run(
                "docker",
                "login",
                "ghcr.io",
                "-u",
                env["GITHUB_ACTOR"],
                "--password-stdin",
                stdin=token,
                env=env,
            )
        platform = record["platform"]
        trivy = (
            "docker",
            "run",
            "--rm",
            "--platform",
            platform,
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "--mount",
            f"type=bind,source={scan_files},target=/scan",
        )
        run(
            *trivy,
            SCANNER,
            "--cache-dir",
            "/scan/cache",
            "image",
            "--db-repository",
            record["database"],
            "--download-db-only",
            "--skip-version-check",
            env=env,
        )
        db = scan_files / "cache/db"
        record["database_metadata"] = json.loads((db / "metadata.json").read_text())
        with (db / "trivy.db").open("rb") as file:
            record["database_sha256"] = hashlib.file_digest(file, "sha256").hexdigest()
        tar = scan_files / "image.tar"
        for target in record["images"]:
            label, ref = target["target"], target["digest"]
            try:
                if PIN.fullmatch(ref):
                    run("docker", "pull", "--platform", platform, ref, env=env)
                elif not re.fullmatch(r"sha256:[a-f0-9]{64}", ref):
                    raise ValueError(
                        "Scan requires a registry digest or local config digest"
                    )
                target["image_id"] = run(
                    "docker", "image", "inspect", "--format", "{{.Id}}", ref, env=env
                )
                run(
                    "docker",
                    "image",
                    "save",
                    "--platform",
                    platform,
                    "-o",
                    str(tar),
                    ref,
                    env=env,
                )
                data = run(
                    *trivy,
                    "--network",
                    "none",
                    SCANNER,
                    "--cache-dir",
                    "/scan/cache",
                    "image",
                    "--input",
                    "/scan/image.tar",
                    "--scanners",
                    "vuln",
                    "--offline-scan",
                    "--skip-db-update",
                    "--skip-java-db-update",
                    "--skip-version-check",
                    "--list-all-pkgs",
                    "--format",
                    "json",
                    "--exit-code",
                    "0",
                    env=env,
                )
                report = json.loads(data)
                results = report["Results"]
                if not results:
                    raise ValueError("Scanner returned no usable results")
                counts = Counter(
                    v["Severity"] for r in results for v in r.get("Vulnerabilities", [])
                )
                (output / (label + ".json")).write_text(data + "\n")
                target.update(
                    status="findings" if counts else "clear", severities=dict(counts)
                )
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                subprocess.SubprocessError,
            ) as error:
                target.update(status="unavailable", error=type(error).__name__)
            finally:
                tar.unlink(missing_ok=True)


def main():
    output = Path("test-results/image-advisories")
    output.mkdir(parents=True, exist_ok=True)
    record = dict(
        schema=1, scanner=SCANNER, platform=PLATFORM, status="unavailable", images=[]
    )
    try:
        record["sha"] = run("git", "rev-parse", "HEAD")
        selected = targets(
            json.loads(os.environ["RELEASE_MANIFEST"]),
            record["sha"],
            Path("Dockerfile").read_text(),
            Path("deploy/compose.yml").read_text(),
        )
        record["images"] = [
            dict(target=label, digest=ref, status="unavailable")
            for label, ref in selected.items()
        ]
        scan(output, record)
        statuses = {image["status"] for image in record["images"]}
        record["status"] = next(
            status
            for status in ("unavailable", "findings", "clear")
            if status in statuses
        )
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as error:
        record["error"] = type(error).__name__
    finally:
        (output / "metrics.json").write_text(json.dumps(record, indent=2) + "\n")
        summary = "\n".join(
            f"- {image['target']}: {image['status']} {image.get('severities', {})}"
            for image in record["images"]
        )
        message = f"Exact release image advisories: {record['status']}\n{summary}"
        if path := os.environ.get("GITHUB_STEP_SUMMARY"):
            with Path(path).open("a") as stream:
                stream.write(f"\n## {message}\n")
        print(message)
        if record["status"] == "findings":
            print(
                "::warning::Advisory findings need review. See the exact image report."
            )
    return int(record["status"] == "unavailable")


if __name__ == "__main__":
    raise SystemExit(main())
