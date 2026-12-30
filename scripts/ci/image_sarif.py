"""Publish one complete, deduplicated Trivy analysis for checked main."""

import argparse
import base64
from collections import Counter, defaultdict
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

import image_advisories as scan

REPO = "dock108dev/predict"
TOOL = "Predict Trivy"
CATEGORY = "predict-images/"
# GitHub needs numeric security bands. These encode Trivy labels, not CVSS.
BANDS = {"HIGH": "7.0", "CRITICAL": "9.5"}
TARGETS = (*scan.ROLES, "base-uv", "base-dependencies", "postgres")


def location(group):
    path, pattern = {
        "postgres": ("deploy/compose.yml", r"\s+image: postgres:"),
        "uv": ("Dockerfile", r"FROM .* AS uv$"),
        "dependencies": ("Dockerfile", r"FROM .* AS dependencies$"),
        "runtime": ("Dockerfile", r"FROM .* AS runtime$"),
    }[group]
    (line,) = (
        i
        for i, text in enumerate(Path(path).read_text().splitlines(), 1)
        if re.match(pattern, text, re.I)
    )
    return {
        "physicalLocation": {
            "artifactLocation": {"uri": path},
            "region": {"startLine": line},
        }
    }


def findings(directory, metrics, sha):
    if (
        metrics["status"] not in ("clear", "findings")
        or metrics["sha"] != sha
        or metrics["scanner"] != scan.SCANNER
        or metrics["platform"] != scan.PLATFORM
        or [t["target"] for t in metrics["images"]] != list(TARGETS)
    ):
        raise ValueError("Incomplete or mismatched advisory evidence")
    for original in metrics["images"]:
        target = original.copy()
        name = target["target"]
        data = json.loads((directory / (name + ".json")).read_text())
        counts = scan.validate_report(data, target, scan.PLATFORM)
        if (
            target != original
            or counts != target["severities"]
            or target["status"] != ("findings" if counts else "clear")
            or counts.keys() - {"UNKNOWN", "LOW", "MEDIUM", *BANDS}
        ):
            raise ValueError("Advisory report did not match verified inventory")
        for result in data["Results"]:
            for v in result.get("Vulnerabilities", []):
                if v["Severity"] in BANDS:
                    yield name, v


def sarif(rows):
    # Group by the pin the maintainer can change. An OS advisory in all
    # three roles and their shared base should generate a single alert.
    grouped = defaultdict(list)
    for target, v in rows:
        family = {"postgres": "postgres", "base-uv": "uv"}.get(target, "python")
        advisory = v["VulnerabilityID"]
        if not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,150}", advisory):
            raise ValueError("Invalid advisory identifier")
        grouped[family, advisory].append((target, v))

    rules, results = [], []
    for (family, advisory), items in sorted(grouped.items()):
        key = family + "/" + advisory
        level = max((v["Severity"] for _, v in items), key=BANDS.get)
        targets = sorted({name for name, _ in items})
        group = family
        if family == "python":
            group = (
                "runtime" if set(targets).intersection(scan.ROLES) else "dependencies"
            )
        packages = defaultdict(set)
        for target, v in items:
            version = v["InstalledVersion"]
            if not version:
                raise ValueError("Missing affected package version")
            label = f"{v['PkgName']} {version}"
            if v.get("FixedVersion"):
                label += f" (scanner fix: {v['FixedVersion']})"
            packages[label].add(target)
        lines = [
            f"{pkg} [{', '.join(sorted(names))}]"
            for pkg, names in sorted(packages.items())
        ]
        rule = {
            "id": key,
            "shortDescription": {"text": f"{advisory} in {family} image dependencies"},
            "properties": {
                "tags": ["security", "container"],
                "security-severity": BANDS[level],
            },
            "help": {
                "text": "Check applicability and vendor backports. Update the affected pin or lock, rebuild, and verify with a complete scan. A package match alone does not prove exposure."
            },
        }
        if re.fullmatch(r"CVE-\d{4}-\d+", advisory):
            rule["helpUri"] = "https://www.cve.org/CVERecord?id=" + advisory
        rules.append(rule)
        results.append(
            {
                "ruleId": key,
                "level": "error" if level == "CRITICAL" else "warning",
                "message": {"text": f"Trivy {level}. " + "; ".join(lines)},
                "locations": [location(group)],
                "partialFingerprints": {
                    "primaryLocationLineHash": hashlib.sha256(key.encode()).hexdigest()[
                        :16
                    ]
                    + ":1"
                },
            }
        )
    return {
        "version": "2.1.0",
        "runs": [
            {
                "automationDetails": {"id": CATEGORY},
                "tool": {
                    "driver": {
                        "name": TOOL,
                        "informationUri": "https://trivy.dev/",
                        "rules": rules,
                    }
                },
                "results": results,
            }
        ],
    }


def api(path, body=None):
    args = ["gh", "api", f"repos/{REPO}/{path}"]
    if body is not None:
        args += ["--input", "-"]
    return json.loads(
        subprocess.run(
            args,
            input=json.dumps(body) if body is not None else None,
            text=True,
            capture_output=True,
            check=True,
            timeout=45,
        ).stdout
    )


def publish(report, sha):
    if (
        os.environ.get("GITHUB_REPOSITORY") != REPO
        or os.environ.get("GITHUB_REF") != "refs/heads/main"
        or not re.fullmatch("[a-f0-9]{40}", sha)
        or api("git/ref/heads/main")["object"]["sha"] != sha
    ):
        raise ValueError("Only the current main revision may publish image findings")
    data = base64.b64encode(gzip.compress(json.dumps(report).encode())).decode()
    path = "code-scanning/sarifs"
    receipt = api(path, {"commit_sha": sha, "ref": "refs/heads/main", "sarif": data})
    for _ in range(30):
        status = api(path + "/" + receipt["id"])["processing_status"]
        if status == "complete":
            return
        if status != "pending":
            raise RuntimeError("GitHub rejected the image analysis")
        time.sleep(4)
    raise TimeoutError("GitHub did not confirm SARIF processing")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--directory", type=Path, default=Path("test-results/image-advisories")
    )
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    sha = os.environ["GITHUB_SHA"]
    metrics = json.loads((args.directory / "metrics.json").read_text())
    report = sarif(findings(args.directory, metrics, sha))
    counts = Counter(r["level"] for r in report["runs"][0]["results"])
    print(
        f"Grouped image findings: {counts['error']} critical, {counts['warning']} high."
    )
    if args.publish:
        if metrics["local"]:
            raise ValueError("Local builds cannot replace a published analysis")
        publish(report, sha)
        print("GitHub confirmed image analysis processing.")


if __name__ == "__main__":
    main()
