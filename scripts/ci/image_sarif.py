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
import image_review as review

REPO = "dock108dev/predict"
TOOL = "Predict Trivy"
CATEGORY = "predict-images/"
# GitHub needs numeric security bands. These encode Trivy labels, not CVSS.
BANDS = {"HIGH": "7.0", "CRITICAL": "9.5"}
ADVISORY = re.compile(r"[a-zA-Z0-9_.:-]{1,150}")
TARGETS = scan.TARGETS
ERRORS = (
    OSError,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    subprocess.SubprocessError,
)
RECOVERY = "Check Security and run Image security on current main without repeating deployment."


def location(group):
    path, pattern = {
        "postgres": ("deploy/compose.yml", r"\s+image: postgres:"),
        "uv": ("Dockerfile", r"FROM .* AS uv$"),
        "python": ("Dockerfile", r"FROM .* AS base$"),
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
    scan.validate_database(metrics)
    if (
        metrics["schema"] != 2
        or metrics["status"] not in ("clear", "findings")
        or metrics["sha"] != sha
        or not re.fullmatch("[a-f0-9]{40}", sha)
        or type(metrics["local"]) is not bool
        or (metrics["status"] == "findings")
        != any(t["status"] == "findings" for t in metrics["images"])
        or metrics["scanner"] != scan.SCANNER
        or metrics["platform"] != scan.PLATFORM
        or [t["target"] for t in metrics["images"]] != list(TARGETS)
    ):
        raise ValueError("Incomplete or mismatched advisory evidence")
    yield from verified_rows(directory, metrics["images"])


def verified_rows(directory, images):
    for original in images:
        target = original.copy()
        name = target["target"]
        raw = (directory / (name + ".json")).read_bytes()
        if hashlib.sha256(raw).hexdigest() != target["report_sha256"]:
            raise ValueError("Inventory changed after verification")
        data = json.loads(raw)
        counts = scan.validate_report(data, target, scan.PLATFORM)
        if (
            target != original
            or counts != target["severities"]
            or target["status"] != ("findings" if counts else "clear")
            or counts.keys() - scan.SEVERITIES
        ):
            raise ValueError("Advisory report did not match verified inventory")
        for result in data["Results"]:
            for v in result.get("Vulnerabilities", []):
                review.scope(name, v)
                yield name, v


def sarif(rows):
    # Group by the pin the maintainer can change. An OS advisory in all
    # three roles and their shared base should generate a single alert.
    grouped = defaultdict(list)
    for target, v in rows:
        if v["Severity"] not in BANDS:
            continue
        family = review.family(target)
        advisory = v["VulnerabilityID"]
        if not ADVISORY.fullmatch(advisory):
            raise ValueError("Invalid advisory identifier")
        grouped[family, advisory].append((target, v))

    rules, results = [], []
    for (family, advisory), items in sorted(grouped.items()):
        key = family + "/" + advisory
        level = max((v["Severity"] for _, v in items), key=BANDS.get)
        packages = defaultdict(set)
        for target, v in items:
            version = v["InstalledVersion"]
            if not version:
                raise ValueError("Missing affected package version")
            label = f"{v['Severity']} {v['PkgName']} {version}"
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
                "message": {
                    "text": f"Trivy {level}. Package groups: {len(lines)}\n"
                    + "\n".join(lines)
                },
                "locations": [location(family)],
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


def pin_summary(directory, metrics, rows):
    """Never ascribe existing supplier findings or unpaired role scans to the PR."""
    previous = metrics["baseline"]

    def pins(images):
        return [(t["target"], t["digest"]) for t in images]

    if not metrics["local"] or pins(previous) != pins(
        scan.changed_inputs(metrics["base_sha"], metrics["images"])
    ):
        raise ValueError("Mismatched baseline pins")

    changed = {t["target"] for t in previous}
    old = list(verified_rows(directory / "baseline", previous))
    current = [(name, v) for name, v in rows if name in changed]
    lines, warnings = [], []
    if changed:

        def levels(entries, name):
            found = {}
            for target, v in entries:
                key = v["VulnerabilityID"]
                if (
                    target == name
                    and v["Severity"] in BANDS
                    and found.get(key) != "CRITICAL"
                ):
                    found[key] = v["Severity"]
            return found

        for name in sorted(changed):
            before, after = levels(old, name), levels(current, name)
            shared = before.keys() & after.keys()
            escalated = sum(
                before[k] == "HIGH" and after[k] == "CRITICAL" for k in shared
            )
            critical = sum(level == "CRITICAL" for level in after.values())
            lines.append(
                f"{name}: {critical} critical, {len(after) - critical} high. "
                f"{len(after.keys() - before.keys())} new, "
                f"{len(before.keys() - after.keys())} no longer reported, "
                f"{len(shared)} retained ({escalated} raised to critical)."
            )
        changes, warnings = review.review(current, old)
        lines.extend(changes)
    if len(changed) < len(scan.SUPPLIERS):
        lines.append(
            ("No supplier pin changes. " if not changed else "")
            + "No comparison for unchanged pins."
        )
    runtime = sorted(
        {name for name, v in rows if name in scan.ROLES and v["Severity"] in BANDS}
    )
    if runtime:
        lines.append(
            "Security reviewer — check high or critical candidate matches in "
            + ", ".join(runtime)
            + ". No role baseline to establish when they appeared."
        )
    else:
        lines.append("No high or critical matches in web, collector or archive.")
    if (
        any(name == "postgres" and v["Severity"] in BANDS for name, v in rows)
        and "postgres" not in changed
    ):
        lines.append(
            "PostgreSQL runtime matches observed. Private decisions and changes unknown."
        )
    return lines, warnings


def api(path, body=None, *, as_sarif=False):
    args = ["gh", "api", f"repos/{REPO}/{path}"]
    if as_sarif:
        args.extend(["-H", "Accept: application/sarif+json"])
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


def previous_rows():
    """GitHub returns a subset of SARIF. Require complete per-package messages."""
    path = "code-scanning/analyses"
    try:
        analyses = api(
            path + "?ref=refs%2Fheads%2Fmain&tool_name=Predict%20Trivy&per_page=1"
        )
        (latest,) = analyses
        if (
            latest["error"]
            or latest["tool"]["name"] != TOOL
            or latest["category"] != CATEGORY
            or latest["ref"] != "refs/heads/main"
            or type(latest["id"]) is not int
        ):
            return None
        (run,) = api(f"{path}/{latest['id']}", as_sarif=True)["runs"]
        results = run["results"]
        if (
            run["tool"]["driver"]["name"] != TOOL
            or not isinstance(results, list)
            or len(results) != latest["results_count"]
        ):
            return None
        rows = []
        seen = set()
        for result in results:
            key = result["ruleId"]
            family, advisory = key.split("/")
            header, *lines = result["message"]["text"].splitlines()
            if key in seen or not lines or not ADVISORY.fullmatch(advisory):
                return None
            seen.add(key)
            highest = "HIGH"
            for line in lines:
                match = re.fullmatch(
                    r"(HIGH|CRITICAL) (\S+) (\S+)(?: \(scanner fix: (.+)\))? \[([a-z, -]+)\]",
                    line,
                )
                if not match:
                    return None
                severity, package, version, fix, targets = match.groups()
                if severity == "CRITICAL":
                    highest = severity
                for name in targets.split(", "):
                    if name not in TARGETS or review.family(name) != family:
                        return None
                    item = dict(
                        VulnerabilityID=advisory,
                        Severity=severity,
                        PkgName=package,
                        InstalledVersion=version,
                        FixedVersion=fix or "",
                    )
                    review.scope(name, item)
                    rows.append((name, item))
            if header != f"Trivy {highest}. Package groups: {len(lines)}":
                return None
        return rows
    except ERRORS:
        # Optional comparison cannot erase the current analysis or block its upload.
        return None


def require_main(sha):
    if (
        os.environ.get("GITHUB_REPOSITORY") != REPO
        or os.environ.get("GITHUB_REF") != "refs/heads/main"
        or not re.fullmatch("[a-f0-9]{40}", sha)
        or api("git/ref/heads/main")["object"]["sha"] != sha
    ):
        raise ValueError("Only the current main revision may publish image findings")


def publish(report, sha):
    require_main(sha)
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


def emit(summary, warnings=()):
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(path).open("a") as stream:
            stream.write(f"\n{summary}\n")
    print(summary)
    for warning in warnings:
        print("::warning::" + warning)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--directory", type=Path, default=Path("test-results/image-advisories")
    )
    parser.add_argument("--publish", action="store_true")
    parser.add_argument(
        "--inventory-only",
        action="store_true",
        help="Skip action reporting without changing Security results",
    )
    parser.add_argument("--review", type=Path, help="Local private decisions JSON")
    parser.add_argument(
        "--previous",
        type=Path,
        help="Private six-image scan with the same pinned database",
    )
    args = parser.parse_args(argv)
    failure = "Image evidence unavailable. No reliable assessment or upload."
    try:
        sha = os.environ["GITHUB_SHA"]
        metrics = json.loads((args.directory / "metrics.json").read_text())
        rows = list(findings(args.directory, metrics, sha))
        report = sarif(rows)
        historical = metrics["historical"]
        lines, warnings = [], []
        if args.review or args.previous:
            failure = "Private comparison unavailable. Verify the review file and matching scan inputs."
            if (
                args.publish
                or args.inventory_only
                or os.getenv("GITHUB_ACTIONS")
                or "base_sha" in metrics
            ):
                raise ValueError("Private review is offline only")
            context = json.loads(args.review.read_text()) if args.review else None
            if args.review and not isinstance(context, dict):
                raise ValueError("Invalid private decisions")
            previous = None
            if args.previous:
                before = json.loads((args.previous / "metrics.json").read_text())
                if any(
                    before[k] != metrics[k]
                    for k in (
                        "database",
                        "database_sha256",
                        "database_metadata",
                        "historical",
                    )
                ):
                    raise ValueError("Different advisory inputs")
                previous = list(findings(args.previous, before, before["sha"]))
            lines, warnings = review.review(rows, previous, context=context)
        elif args.publish:
            if metrics["local"] or historical or "base_sha" in metrics:
                raise ValueError(
                    "Only current published inputs can replace an analysis"
                )
            failure = "Current main could not be confirmed. No upload."
            require_main(sha)
            if not args.inventory_only:
                high = [
                    (name, item) for name, item in rows if item["Severity"] in BANDS
                ]
                lines, warnings = review.review(high, previous_rows())
            failure = "Security publication unconfirmed. Check the main revision and processing status."
            scan.validate_database(metrics)
            publish(report, sha)
            lines.append("GitHub confirmed Security processing.")
        elif "base_sha" in metrics and not args.inventory_only:
            lines, warnings = pin_summary(args.directory, metrics, rows)
        elif not args.inventory_only:
            lines, warnings = review.review(rows)
        if args.inventory_only:
            lines.append("Action reporting disabled.")
        counts = Counter(r["level"] for r in report["runs"][0]["results"])
        title = "Historical comparison only" if historical else "Image security"
        summary = f"### {title} — {counts['error']} critical, {counts['warning']} high (grouped)\n"
        emit(
            summary + "".join("\n- " + line for line in lines),
            [] if historical else warnings,
        )
        return 0
    except (*ERRORS, RuntimeError) as error:
        if isinstance(error, scan.DatabaseError):
            failure = f"{error} Current assessment unavailable. No upload."
        recovery = (
            RECOVERY if args.publish else "Retry with complete, verified evidence."
        )
        message = f"{failure} {recovery}"
        print("::error::" + message)
        emit(message)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
