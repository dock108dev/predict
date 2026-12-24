"""Bind measured Full lanes to accepted execution evidence before taking the union."""

import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from js_measurement import summarize
from required_evidence import evaluate, offline_clients
from signals_context import base_sha
from signals_evidence import changed_coverage, patch_lines, ratio, totals

ROOT = Path(__file__).resolve().parents[2]
LANES = ("offline", "browser", "browser-sql", *(f"storage-{i}" for i in range(1, 5)))
FAILURE_PATHS = {
    "app/collection/data_runtime.py",
    "app/collection/pregame_owner.py",
    "app/collection/shutdown.py",
    "app/storage/odds_archive_export.py",
    "app/collection/runtime_status.py",
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def identity(lane, attempt):
    import coverage

    return dict(
        lane=lane,
        sha=os.environ["GITHUB_SHA"],
        run=os.environ["GITHUB_RUN_ID"],
        attempt=str(attempt),
        tool=coverage.__version__,
        python=list(sys.version_info[:2]),
        config=digest(ROOT / ".coveragerc"),
    )


def load(path, context):
    from coverage import CoverageData

    raw = CoverageData(basename=str(path))
    raw.read()
    if not raw.has_arcs() or not raw.measured_files():
        raise ValueError(f"Empty or line-only coverage for {context}")
    if raw.measured_contexts() - {context}:
        raise ValueError(f"Unexpected measurement context for {context}")
    for name in raw.measured_files():
        if (
            not name.startswith("app/")
            or ".." in Path(name).parts
            or not (ROOT / name).is_file()
        ):
            raise ValueError("Coverage source is outside the tested application")
    return raw


def pack(directory, lane):
    """Normalize process data locally. Only the bound SQLite file travels."""
    from coverage import CoverageData

    if lane not in LANES:
        raise ValueError("Unknown lane")
    result = directory / "coverage-data"
    manifest = directory / "measurement.json"
    if result.exists() or manifest.exists():
        raise ValueError("Use a fresh measurement directory")
    if lane == "offline":
        sources = [directory / ".coverage"]
        context = ""
    else:
        context = "." + lane
        sources = sorted((directory / context).glob(".coverage.*"))
    combined = CoverageData(basename=str(result))
    for source in sources:
        raw = load(source, context)
        combined.update(raw)
        raw.close()
    if combined.measured_contexts() != {context}:
        raise ValueError("Missing application execution for " + lane)
    combined.write()
    combined.close()
    receipt = dict(
        identity=identity(lane, os.environ["GITHUB_RUN_ATTEMPT"]),
        digest=digest(result),
        processes=len(sources),
        bytes=result.stat().st_size,
    )
    manifest.write_text(json.dumps(receipt, indent=2))


def union(inputs, output):
    from coverage import Coverage

    if sorted(lane for lane, _, _ in inputs) != sorted(LANES):
        raise ValueError("Missing, unexpected or duplicate coverage lane")
    seen = set()
    receipts = {}
    with TemporaryDirectory() as folder:
        combined = Coverage(
            data_file=str(Path(folder) / "union"), config_file=str(ROOT / ".coveragerc")
        )
        combined.load()
        for lane, directory, attempt in inputs:
            path = directory / "coverage-data"
            receipt = json.loads((directory / "measurement.json").read_text())
            checksum = digest(path)
            if (
                receipt["identity"] != identity(lane, attempt)
                or checksum != receipt["digest"]
                or checksum in seen
                or receipt["bytes"] != path.stat().st_size
                or type(receipt["processes"]) is not int
                or receipt["processes"] < 1
            ):
                raise ValueError("Wrong or duplicate coverage evidence for " + lane)
            raw = load(path, "" if lane == "offline" else "." + lane)
            if not raw.measured_contexts():
                raise ValueError("Missing coverage context for " + lane)
            seen.add(checksum)
            receipts[lane] = receipt
            combined.get_data().update(raw)
            raw.close()
        combined.save()
        combined.json_report(outfile=str(output))
    return receipts


def component_counts(files):
    counts = defaultdict(lambda: defaultdict(int))
    for name, record in files.items():
        for key in (
            "num_statements",
            "covered_lines",
            "num_branches",
            "covered_branches",
        ):
            counts[Path(name).parent.as_posix()][key] += record["summary"][key]
    return {name: totals(value) for name, value in sorted(counts.items())}


def node_attempts(directory, attempt):
    versions = json.loads((directory / "node-attempts.json").read_text())
    if set(versions) != {"node-" + name for name in offline_clients()} or any(
        type(v) is not int or not 1 <= v <= attempt for v in versions.values()
    ):
        raise ValueError("Invalid client inventory or part attempts")
    return versions


def report(inputs, output):
    sha, run, attempt = (
        os.environ[name]
        for name in ("GITHUB_SHA", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT")
    )
    errors, accepted = evaluate(
        inputs, sha, run, attempt, os.environ["GITHUB_REPOSITORY"]
    )
    if errors:
        raise ValueError("Missing or failed execution evidence: " + "; ".join(errors))
    sources = []
    for lane in LANES:
        key = (
            "ci-browser"
            if lane.startswith("browser")
            else "ci-offline"
            if lane == "offline"
            else lane
        )
        artifact = accepted[key]
        directory = inputs / artifact["artifact"]
        if lane == "browser-sql":
            directory = directory / "workspace-sql"
        sources.append((lane, directory, artifact["attempt"]))
    output.mkdir(parents=True, exist_ok=False)
    receipts = union(sources, output / "combined.json")
    data = json.loads((output / "combined.json").read_text())
    _, offline, version = sources[0]
    _, browser, browser_version = sources[1]
    baseline = json.loads((offline / "coverage.json").read_text())
    if set(data["files"]) != set(baseline["files"]) or any(
        data["files"][name]["summary"][field] != record["summary"][field]
        for name, record in baseline["files"].items()
        for field in ("num_statements", "num_branches")
    ):
        raise ValueError("Different executable application inventories")
    base = base_sha(
        ROOT,
        sha,
        os.environ["GITHUB_EVENT_NAME"],
        json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text()),
    )
    changes = patch_lines(ROOT, base, sha)
    result = dict(
        tested_sha=sha,
        base=base,
        run=run,
        attempt=attempt,
        receipts=receipts,
        offline=totals(baseline["totals"]),
        combined=totals(data["totals"]),
        components=component_counts(data["files"]),
        changed=changed_coverage(data["files"], changes),
        recovery={
            name: {
                key: record[key]
                for key in ("summary", "missing_lines", "missing_branches")
            }
            for name, record in data["files"].items()
            if name in FAILURE_PATHS
        },
        node=summarize(offline, node_attempts(offline, version)),
        chromium=summarize(
            browser, {f"chromium-{width}": browser_version for width in (390, 1360)}
        ),
    )
    (output / "measurement.json").write_text(json.dumps(result, indent=2))
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as stream:
        stream.write(
            "## Measured Full validation\n\nThe same revision passed the execution checks. Coverage records executed code and cannot establish assertion quality.\n\n"
        )
        stream.write(
            "| Python scope | Statements | Branch exits |\n| --- | --- | --- |\n"
        )
        for key in ("offline", "combined", "changed"):
            values = result[key] or {}

            def display(kind):
                value = values.get(kind)
                if not value or not value["total"]:
                    return "Unavailable"
                return f"{value['covered']}/{value['total']} ({value['percent']}%)"

            stream.write(f"| {key} | {display('lines')} | {display('branches')} |\n")
        for key in ("node", "chromium"):
            js = result[key]
            pct = ratio(js["covered_functions"], js["observed_functions"])
            stream.write(
                f"\n{key} invoked {pct['covered']}/{pct['total']} observed functions across {js['loaded_files']} mapped files. {len(js['unmeasured_files'])} files unmeasured.\n"
            )
        stream.write(
            "\nChromium measures two Dashboard fixture journeys only. Generated bundles and anonymous scripts are excluded. See the artifact for components, missing recovery branches, unmeasured files and accepted attempts.\n"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", choices=LANES)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    if args.pack:
        pack(args.directory, args.pack)
    else:
        report(args.directory, Path("test-results/measured"))
