"""Keep a reproducible advisory record for the checked release images."""

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tarfile
from datetime import UTC, datetime, timedelta


SCANNER = "ghcr.io/aquasecurity/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36"
DATABASE = "mirror.gcr.io/aquasec/trivy-db"
UPSTREAM_DATABASE = "ghcr.io/aquasecurity/trivy-db"
PLATFORM = "linux/amd64"
PIN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9./:_-]+@sha256:[a-f0-9]{64}")
RELEASE_REPOSITORY = "ghcr.io/dock108dev/predict@"
ROLES = ("web", "collector", "archive")
SUPPLIERS = ("base-uv", "base-dependencies", "postgres")
TARGETS = (*ROLES, *SUPPLIERS)
SEVERITIES = {"UNKNOWN", "LOW", "MEDIUM", "HIGH", "CRITICAL"}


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

    if len(set(roles.values())) != len(ROLES):
        raise ValueError("Each role needs a distinct image")
    return roles | external_images(dockerfile, compose)


def external_images(dockerfile, compose):
    # Keep the coverage contract explicit. New stages need a package profile.
    stages = {}
    for line in dockerfile.splitlines():
        if not re.match(r"^\s*FROM\b", line, re.IGNORECASE):
            continue
        match = re.fullmatch(
            r"\s*FROM\s+(?:--platform=linux/amd64\s+)?(\S+)\s+AS\s+([\w-]+)\s*",
            line,
            re.IGNORECASE,
        )
        if not match or match[2] in stages:
            raise ValueError("Unsupported or duplicate Dockerfile stage")
        stages[match[2]] = match[1]
    if (
        set(stages) != {"uv", "base", "dependencies", "runtime", *ROLES}
        or stages["runtime"] != "base"
        or stages["dependencies"] != "base"
        or any(stages[role] != "runtime" for role in ROLES)
    ):
        raise ValueError("Review changed build stages and scan profiles")
    (db,) = re.findall(r"^\s+image:\s+(postgres:\S+)$", compose, re.MULTILINE)
    bases = {
        "base-uv": stages["uv"],
        "base-dependencies": stages["base"],
        "postgres": db,
    }
    if not all(PIN.fullmatch(ref) for ref in bases.values()):
        raise ValueError("Dockerfile external stages and PostgreSQL must all be pinned")
    return bases


def exported_config_id(path):
    # Docker Engine may expose an index or platform manifest as .Id. Trivy
    # identifies the image by its config bytes in the single-platform export.
    with tarfile.open(path) as archive:
        (entry,) = json.load(archive.extractfile("manifest.json"))
        with archive.extractfile(entry["Config"]) as config:
            return "sha256:" + hashlib.file_digest(config, "sha256").hexdigest()


def validate_report(report, target, platform):
    metadata = report["Metadata"]
    config = metadata["ImageConfig"]
    if metadata["ImageID"] != target["image_id"] or (
        config["os"] + "/" + config["architecture"] != platform
    ):
        raise ValueError("Scanner image or platform mismatch")
    label = target["target"]
    if label in ROLES:
        runtime = config["config"]
        labels = runtime["Labels"]
        if (
            runtime["User"] != "10001:10001"
            or labels["dev.dock108.predict.role"] != label
            or labels["dev.dock108.predict.inputs"] != target["inputs"]
        ):
            raise ValueError("Role image labels or user mismatch")

    results = report["Results"]
    if not isinstance(results, list) or not results:
        raise ValueError("Missing inventory")
    coverage = {}
    counts = Counter()
    for result in results:
        packages = result["Packages"]
        kind = result["Type"]
        if not isinstance(packages, list) or not packages:
            raise ValueError("Missing package list")
        names = set()
        for package in packages:
            if not package["Name"] or not package["Version"]:
                raise ValueError("Incomplete package")
            names.add(package["Name"])
        coverage.setdefault(kind, set()).update(names)
        findings = result.get("Vulnerabilities", [])
        if not isinstance(findings, list):
            raise ValueError("Invalid findings")
        for finding in findings:
            if (
                not all(
                    isinstance(finding[key], str) and finding[key].strip()
                    for key in ("VulnerabilityID", "PkgName", "InstalledVersion")
                )
                or not isinstance(finding.get("FixedVersion", ""), str)
                or finding["PkgName"] not in names
                or finding["Severity"] not in SEVERITIES
            ):
                raise ValueError("Unattributed finding")
            counts[finding["Severity"]] += 1
    if label == "base-uv":
        if not {"uv", "uvx"} <= {
            r["Target"] for r in results if r["Type"] == "rustbinary"
        }:
            raise ValueError("Missing builder binaries")
    else:
        if label == "postgres":
            helper = coverage.get("gobinary", set())
            if (
                not {"libc6", "postgresql-16"} <= coverage.get("debian", set())
                or "github.com/tianon/gosu" not in helper
            ):
                raise ValueError("Missing PostgreSQL or entrypoint inventory")
        elif not {"musl", "busybox", "sqlite-libs"} <= coverage.get("alpine", set()):
            raise ValueError("Missing Alpine inventory")
        elif not coverage.get("python-pkg"):
            raise ValueError("Missing Python inventory")
        if label in ROLES and not any(
            p["Name"] == "psycopg"
            and p.get("FilePath", "").startswith("predict/.venv/")
            for r in results
            if r["Type"] == "python-pkg"
            for p in r["Packages"]
        ):
            raise ValueError("Missing locked application environment")
    target["packages"] = {kind: len(names) for kind, names in coverage.items()}
    return counts


def verify_installed(results, target, platform, env):
    """Check Trivy coverage independently on the exact read-only image, without mounts."""
    if target["target"] == "base-uv":
        return  # Scratch image with only the two Rust binaries.
    sandbox = (
        "docker",
        "run",
        "--rm",
        "--pull",
        "never",
        "--platform",
        platform,
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--user",
        "10001:10001",
        "--entrypoint",
    )
    if target["target"] == "postgres":
        kind = "debian"
        installed = set(
            run(
                *sandbox,
                "/usr/bin/dpkg-query",
                target["digest"],
                "-W",
                "-f",
                "${Package}@${Version}\\n",
                env=env,
            ).splitlines()
        )
    else:
        kind = "alpine"
        packages = json.loads(
            run(
                *sandbox,
                "/sbin/apk",
                target["digest"],
                "query",
                "--from",
                "installed",
                "--format",
                "json",
                "--fields",
                "name,version",
                "*",
                env=env,
            )
        )
        installed = {p["name"] + "@" + p["version"] for p in packages}
    os_packages = {p["ID"] for r in results if r["Type"] == kind for p in r["Packages"]}
    if not installed or installed != os_packages:
        raise ValueError(f"Incomplete {kind} inventory")
    if target["target"] in ROLES:
        distributions = run(
            *sandbox,
            "/predict/.venv/bin/python",
            target["digest"],
            "-I",
            "-c",
            "from importlib.metadata import distributions\n"
            "for d in distributions(): print(d.name+'@'+d.version)",
            env=env,
        )
        locked = {
            p["Name"] + "@" + p["Version"]
            for r in results
            if r["Type"] == "python-pkg"
            for p in r["Packages"]
            if p.get("FilePath", "").startswith("predict/.venv/")
        }
        if set(distributions.splitlines()) != locked:
            raise ValueError("Incomplete application inventory")


def run(*args, env=None, stdin=None):
    # Scanner and image commands can also disclose package details on stderr.
    return subprocess.run(
        args, input=stdin, capture_output=True, env=env, check=True, text=True
    ).stdout.strip()


# Buildx 0.31 prints the entire manifest for the bare .Manifest.Digest template.
DIGEST_FORMAT = '{{printf "%s" .Manifest.Digest}}'


def resolve_published(images, env):
    """Resolve main's input tags once. Scan only immutable references."""
    for image in images:
        role = image["target"]
        if role not in ROLES:
            continue
        tag = RELEASE_REPOSITORY[:-1] + ":" + role + "-inputs-" + image["inputs"]
        digest = run(
            "docker",
            "buildx",
            "imagetools",
            "inspect",
            tag,
            "--format",
            DIGEST_FORMAT,
            env=env,
        )
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
            raise ValueError("Unresolved image input tag")
        image["digest"] = RELEASE_REPOSITORY + digest
    if len({i["digest"] for i in images if i["target"] in ROLES}) != len(ROLES):
        raise ValueError("Expected a distinct published digest per role")


def database_ref(repo, env, digest=None):
    db_digest = digest or run(
        "docker",
        "buildx",
        "imagetools",
        "inspect",
        repo + ":2",
        "--format",
        DIGEST_FORMAT,
        env=env,
    )
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", db_digest):
        raise ValueError("Could not verify the advisory database digest")
    return repo + "@" + db_digest


def database_layer(ref, env):
    manifest = json.loads(
        run("docker", "buildx", "imagetools", "inspect", ref, "--raw", env=env)
    )
    (layer,) = manifest["layers"]
    if (
        manifest["schemaVersion"] != 2
        or layer["mediaType"] != "application/vnd.aquasec.trivy.db.layer.v1.tar+gzip"
        or not re.fullmatch(r"sha256:[a-f0-9]{64}", layer["digest"])
        or type(layer["size"]) is not int
        or layer["size"] <= 0
    ):
        raise ValueError("Invalid Trivy database layer")
    return layer["digest"], layer["size"]


def download_database(trivy, record, env, public_env):
    def fetch(ref, cache):
        run(
            *trivy,
            SCANNER,
            "--cache-dir",
            "/scan/" + cache,
            "image",
            "--db-repository",
            ref,
            "--download-db-only",
            "--skip-version-check",
            env=env,
        )
        return cache

    try:
        return fetch(record["database"], "cache")
    except subprocess.CalledProcessError:
        # The mirror can publish a manifest before serving its blob. Registry
        # timestamps can change the manifest digest even for identical data.
        expected = database_layer(record["database"], public_env)
        upstream = database_ref(UPSTREAM_DATABASE, public_env)
        if database_layer(upstream, public_env) != expected:
            raise ValueError("Upstream does not match the pinned database layer")
        record["database_fallback"] = upstream
        record["database_layer"] = expected[0]
        print("Retrying the identical database layer from Aqua Security.")
        return fetch(upstream, "upstream-cache")


class DatabaseError(ValueError):
    """Only fixed, public-safe explanations belong in the job summary."""


def validate_database(record, *, now=None):
    """Use Trivy's publication time, never its download or cache time."""
    try:
        metadata = record["database_metadata"]
        timestamp = metadata["UpdatedAt"]
        if (
            type(record["historical"]) is not bool
            or type(metadata["Version"]) is not int
            or metadata["Version"] != 2
            or not re.fullmatch(
                re.escape(DATABASE) + r"@sha256:[a-f0-9]{64}", record["database"]
            )
            or not re.fullmatch("[a-f0-9]{64}", record["database_sha256"])
            or not re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                r"(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}:[0-5][0-9])",
                timestamp,
            )
        ):
            raise ValueError
        updated = datetime.fromisoformat(timestamp)
        age = (now or datetime.now(UTC)) - updated
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise DatabaseError("Invalid advisory database evidence.") from error
    if age < -timedelta(minutes=5):
        raise DatabaseError("Advisory database is over 5 minutes in the future.")
    if age > timedelta(hours=24) and not record["historical"]:
        raise DatabaseError("Stale advisory database (over 24 hours old).")


def read_database(db, record, *, now=None):
    try:
        metadata = json.loads((db / "metadata.json").read_text())
        if not (db / "trivy.db").stat().st_size:
            raise ValueError
        with (db / "trivy.db").open("rb") as file:
            record["database_sha256"] = hashlib.file_digest(file, "sha256").hexdigest()
    except (OSError, ValueError) as error:
        raise DatabaseError(
            "Missing or invalid advisory database or metadata."
        ) from error
    # Do not copy arbitrary metadata into public metrics, even on failure.
    validate_database(dict(record, database_metadata=metadata), now=now)
    record["database_metadata"] = {
        key: metadata[key] for key in ("Version", "UpdatedAt")
    }


def scan(output, record, *, now=None):
    public_env = {key: value for key, value in os.environ.items() if key != "GH_TOKEN"}
    digest = os.environ.get("TRIVY_DB_DIGEST")
    if record["historical"] and not digest:
        raise DatabaseError("Historical comparisons require TRIVY_DB_DIGEST.")
    try:
        record["database"] = database_ref(DATABASE, public_env, digest)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise DatabaseError("Could not resolve the advisory database pin.") from error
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
        if record.get("published_inputs"):
            resolve_published(record["images"], env)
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
        try:
            cache = download_database(trivy, record, env, public_env)
        except (
            OSError,
            KeyError,
            TypeError,
            ValueError,
            subprocess.SubprocessError,
        ) as error:
            raise DatabaseError(
                "Could not retrieve the verified advisory database layer."
            ) from error
        read_database(scan_files / cache / "db", record, now=now)
        tar = scan_files / "image.tar"
        baseline = record.get("baseline", [])
        if baseline:
            (output / "baseline").mkdir(mode=0o700)
        pending = [(output, target) for target in record["images"]]
        pending.extend((output / "baseline", target) for target in baseline)
        for destination, target in pending:
            label, ref = target["target"], target["digest"]
            try:
                if PIN.fullmatch(ref):
                    run("docker", "pull", "--platform", platform, ref, env=env)
                elif not re.fullmatch(r"sha256:[a-f0-9]{64}", ref):
                    raise ValueError(
                        "Scan requires a registry digest or local config digest"
                    )
                target["docker_id"] = run(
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
                target["image_id"] = exported_config_id(tar)
                data = run(
                    *trivy,
                    "--network",
                    "none",
                    SCANNER,
                    "--cache-dir",
                    "/scan/" + cache,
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
                counts = validate_report(report, target, platform)
                verify_installed(report["Results"], target, platform, env)
                raw = (data + "\n").encode()
                (destination / (label + ".json")).write_bytes(raw)
                target.update(
                    status="findings" if counts else "clear",
                    severities=dict(counts),
                    report_sha256=hashlib.sha256(raw).hexdigest(),
                )
            except (
                OSError,
                tarfile.TarError,
                AttributeError,
                ValueError,
                KeyError,
                TypeError,
                subprocess.SubprocessError,
            ) as error:
                target.update(status="unavailable", error=type(error).__name__)
            finally:
                tar.unlink(missing_ok=True)
        validate_database(record, now=now)


def checked_images(revision, local, published_inputs=False):
    dockerfile = Path("Dockerfile").read_text()
    compose = Path("deploy/compose.yml").read_text()
    inputs = dict(
        line.split()
        for line in run(sys.executable, "deploy/image-inputs.py").splitlines()
    )
    if published_inputs:
        if local or "RELEASE_MANIFEST" in os.environ:
            raise ValueError("Cannot mix scheduled, local and release scans")
        selected = dict.fromkeys(ROLES) | external_images(dockerfile, compose)
    elif local:
        # Resolve mutable local names once. Never accept local references in CI's
        # published-manifest path.
        roles = {
            role: run(
                "docker",
                "image",
                "inspect",
                "--format",
                "{{.Id}}",
                os.environ[f"PREDICT_{role.upper()}_IMAGE"],
            )
            for role in ROLES
        }
        if len(set(roles.values())) != len(ROLES) or not all(
            re.fullmatch(r"sha256:[a-f0-9]{64}", ref) for ref in roles.values()
        ):
            raise ValueError("Expected distinct local image identities")
        selected = roles | external_images(dockerfile, compose)
    else:
        manifest = json.loads(os.environ["RELEASE_MANIFEST"])
        selected = targets(manifest, revision, dockerfile, compose)
        for entry in manifest["images"]:
            if entry["inputs"] != inputs[entry["role"]]:
                raise ValueError("Unverified role fingerprint")
    images = []
    for label, ref in selected.items():
        target = dict(target=label, digest=ref, status="unavailable")
        if label in ROLES:
            if not re.fullmatch("[0-9a-f]{64}", inputs[label]):
                raise ValueError("Invalid role fingerprint")
            target["inputs"] = inputs[label]
        images.append(target)
    return images


def changed_inputs(base, images):
    """Compare immutable external pins, never execute the base checkout."""
    if not re.fullmatch("[a-f0-9]{40}", base):
        raise ValueError("Expected a full base commit ID")
    previous = external_images(
        run("git", "show", base + ":Dockerfile"),
        run("git", "show", base + ":deploy/compose.yml"),
    )
    current = {image["target"]: image["digest"] for image in images}
    return [
        dict(target=name, digest=ref, status="unavailable")
        for name, ref in previous.items()
        if ref != current[name]
    ]


def scan_summary(record, reason):
    if record["historical"]:
        scope = "Historical comparison only"
        recovery = "Retry the comparison with a verified pinned database."
    elif record["local"]:
        scope = "Candidate"
        recovery = "Retry this preview with fresh data."
    else:
        scope = (
            "Published inputs" if record.get("published_inputs") else "Exact release"
        )
        recovery = "Run Image security on current main without redeploying."
    failed = record["status"] == "unavailable"
    message = f"{scope} image advisories — {record['status']}"
    if failed:
        message += f". {reason} Risk changes unknown. No upload. {recovery}"
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(path).open("a") as stream:
            stream.write(f"\n{message}\n")
    print(("::error::" if failed else "") + message)


def main(
    *,
    local=False,
    published_inputs=False,
    compare_base=None,
    historical=False,
    output=Path("test-results/image-advisories"),
):
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    record = dict(
        schema=2,
        local=local,
        historical=historical,
        scanner=SCANNER,
        platform=PLATFORM,
        status="unavailable",
        images=[],
    )
    if published_inputs:
        record["published_inputs"] = True
    if any(output.iterdir()):
        scan_summary(record, "Use a fresh directory for image advisory evidence.")
        return 1
    reason = "Could not verify the image inputs."
    try:
        record["sha"] = run("git", "rev-parse", "HEAD")
        record["images"] = checked_images(record["sha"], local, published_inputs)
        if compare_base is not None:
            if not local:
                raise ValueError("Only local previews can compare image pins")
            record["base_sha"] = compare_base
            record["baseline"] = changed_inputs(compare_base, record["images"])
        reason = "Could not verify all six image inventories."
        if tuple(t["target"] for t in record["images"]) != TARGETS:
            raise ValueError("Incomplete target list")
        scan(output, record)
        statuses = {t["status"] for t in record["images"]}
        if not statuses <= {"clear", "findings"}:
            raise ValueError("Unavailable inventory")
        if any(
            t["status"] not in ("clear", "findings") for t in record.get("baseline", [])
        ):
            reason = "Could not verify the previous supplier inventories."
            raise ValueError("Unavailable baseline inventory")
        record["status"] = "findings" if "findings" in statuses else "clear"
    except (
        OSError,
        AttributeError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as error:
        record["error"] = type(error).__name__
        if isinstance(error, DatabaseError):
            reason = str(error)
    (output / "metrics.json").write_text(json.dumps(record, indent=2) + "\n")
    scan_summary(record, reason)
    return int(record["status"] == "unavailable")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--published-inputs", action="store_true")
    source.add_argument(
        "--local", action="store_true", help="Use the three local PREDICT_*_IMAGE tags"
    )
    parser.add_argument("--compare-base", help="Base commit for a local pin comparison")
    parser.add_argument(
        "--historical",
        action="store_true",
        help="Compare with a pinned TRIVY_DB_DIGEST regardless of age. Never publish.",
    )
    parser.add_argument(
        "--output", type=Path, default=Path("test-results/image-advisories")
    )
    raise SystemExit(main(**vars(parser.parse_args())))
