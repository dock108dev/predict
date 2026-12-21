"""Measure the same source-to-screen case on two fresh runs per workload."""

import argparse
from hashlib import sha256
import json
from math import ceil, isfinite
import os
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
from time import monotonic
from xml.etree.ElementTree import ParseError

from required_evidence import validate_focused_junit


ROOT = Path(__file__).resolve().parents[2]
TARGET = "browser_tests/test_system_replay.py::test_sgo_source_to_screen"
PROFILES = ("ordinary", "busy-slate")
TRANSITIONS = ("reprice", "withdrawal")
SURFACES = ("dashboard", "inspector")
TYPICAL_MS = (3000, 5000)
REFERENCE_P95_MS = 10000
# Nearest-rank p95 is the sample maximum below 20 observations.
P95_MINIMUM = 20
RAW_NAME = "system-replay.json"
RUN_ORDER = (("ordinary", 1), ("busy-slate", 1), ("busy-slate", 2), ("ordinary", 2))
STAGES = {
    "scheduled_to_dispatch": ("due_ms", "dispatch_ms"),
    "transport": ("dispatch_ms", "received_ms"),
    "receipt_to_admission": ("received_ms", "admitted_ms"),
    "admission_to_commit": ("admitted_ms", "committed_ms"),
    "receipt_to_commit": ("received_ms", "committed_ms"),
    "commit_to_viewport": ("committed_ms", "visible_ms"),
    "receipt_to_viewport": ("received_ms", "visible_ms"),
}


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, timeout=30)


def source_identity(output):
    """Bind local dirty runs to their changes without retaining source content."""
    revision = git("rev-parse", "HEAD").decode().strip()
    changes = git("diff", "--no-ext-diff", "--binary", "HEAD", "--", ".")
    untracked = git("ls-files", "-z", "--others", "--exclude-standard").split(b"\0")
    digest = sha256(changes)
    dirty = bool(changes)
    for name in filter(None, untracked):
        path = ROOT / os.fsdecode(name)
        if path.is_relative_to(output):
            continue
        body = (
            os.fsencode(os.readlink(path)) if path.is_symlink() else path.read_bytes()
        )
        digest.update(name + b"\0" + sha256(body).digest())
        dirty = True
    return dict(
        revision=revision,
        dirty=dirty,
        worktree_digest=digest.hexdigest() if dirty else None,
    )


def measured(value):
    return type(value) in (int, float) and isfinite(value)


def timing(sample, start, end):
    clocks = sample["clocks"]
    before, after = clocks.get(start), clocks.get(end)
    if not (measured(before) and measured(after)):
        return None
    if after < before:
        raise ValueError(f"Clock order reversed: {start} → {end}")
    return after - before


def distribution(values):
    values = sorted(value for value in values if value is not None)
    count = len(values)
    return dict(
        count=count,
        median_ms=round(median(values), 3) if count else None,
        max_ms=round(values[-1], 3) if count else None,
        p95_ms=round(values[ceil(0.95 * count) - 1], 3)
        if count >= P95_MINIMUM
        else None,
    )


def summarize_samples(samples):
    durations = {
        name: [timing(sample, start, end) for sample in samples]
        for name, (start, end) in STAGES.items()
    }
    durations["writer_wait"] = [sample.get("writer_wait_ms") for sample in samples]
    return {
        "sample_count": len(samples),
        "dispositions": {
            status: sum(sample["disposition"] == status for sample in samples)
            for status in ("visible", "missing", "superseded")
        },
        "over_10s": sum(
            value is not None and value > REFERENCE_P95_MS
            for value in durations["receipt_to_viewport"]
        ),
        "stages": {name: distribution(values) for name, values in durations.items()},
    }


def samples_from(report, revision, profile):
    if (report.get("schema"), report.get("revision"), report.get("profile")) != (
        "system-replay-1",
        revision,
        profile,
    ):
        raise ValueError(
            "Replay evidence does not match the selected revision and workload"
        )
    samples = report.get("samples")
    if not isinstance(samples, list):
        raise ValueError("Replay evidence is missing its raw samples")
    required = {
        (transition, surface) for transition in TRANSITIONS for surface in SURFACES
    }
    by_transition = {}
    for row in samples:
        pair = (row["transition"], row["surface"])
        if pair not in required:
            raise ValueError(f"Unexpected or duplicate transition and surface: {pair}")
        required.remove(pair)
        keys = tuple(
            row.get(key) for key in ("receipt_id", "offer_id", "offer_revision")
        )
        if not all(isinstance(key, str) and key for key in keys):
            raise ValueError(
                "Replay sample is missing an exact receipt or offer identity"
            )
        if by_transition.setdefault(row["transition"], keys) != keys:
            raise ValueError(
                "Markets and quote details disagree about the replay receipt or revision"
            )
        clocks = row["clocks"]
        if any(
            not measured(clocks.get(key))
            for key in (
                "due_ms",
                "dispatch_ms",
                "received_ms",
                "admitted_ms",
                "committed_ms",
            )
        ):
            raise ValueError(
                "Replay sample is missing due, dispatch, response, admission or commit timing"
            )
        if row["disposition"] not in ("visible", "missing", "superseded"):
            raise ValueError("Replay sample has an unknown observation disposition")
        if (row["disposition"] == "visible") != measured(clocks.get("visible_ms")):
            raise ValueError(
                "Replay viewport timing does not match its observation disposition"
            )
        writer = row.get("writer_wait_ms")
        if not measured(writer) or writer < 0:
            raise ValueError("Replay sample is missing a valid publication lock wait")
        for start, end in STAGES.values():
            timing(row, start, end)
    if report.get("status") == "PASS" and required:
        raise ValueError("Completed replay is missing a target transition or surface")
    if len({identity[0] for identity in by_transition.values()}) != len(by_transition):
        raise ValueError(
            "Expected a distinct paid receipt for the reprice and withdrawal"
        )
    return samples


def workload_from(report, profile):
    workload = report["workload"]
    if workload["profile"] != profile:
        raise ValueError("Authored workload does not match the requested profile")
    seeded = workload["seeded_book_count"]
    transitions = workload["transitions"]
    if profile == "ordinary":
        if seeded or transitions:
            raise ValueError(
                "Ordinary replay unexpectedly ran authored concurrent writes"
            )
        return workload
    if seeded <= 0 or workload["batch_interval_ms"] <= 0:
        raise ValueError("Busy replay did not seed its supporting native slate")
    if [entry["transition"] for entry in transitions] != list(TRANSITIONS):
        raise ValueError("Busy replay did not exercise each transition under load")
    for entry in transitions:
        batches = entry["native_batches"]
        if not batches or sum(batch["books"] for batch in batches) != seeded:
            raise ValueError(
                "Busy replay did not publish its full slate during each transition"
            )
        if not batches[0]["contender_seen_at"]:
            raise ValueError("Busy replay did not observe a blocked publication writer")
    return workload


def run_case(output, profile, repetition, revision, pg_config):
    folder = output / f"{profile}-{repetition}"
    folder.mkdir()
    reports = folder / "postgres"
    argv = [
        sys.executable,
        "-u",
        "scripts/ci/postgres.py",
        "--report-dir",
        str(reports),
        "--tests",
        TARGET,
    ]
    if pg_config:
        argv.extend(("--pg-config", pg_config))
    env = dict(
        os.environ,
        PREDICT_SYSTEM_REPLAY_PROFILE=profile,
        PREDICT_SYSTEM_REPLAY_REPORT_DIR=str(folder),
        PREDICT_SYSTEM_REPLAY_REVISION=revision,
    )
    start = monotonic()
    with (folder / "run.log").open("w") as log:
        result = subprocess.run(
            argv, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT
        )
    run = dict(
        profile=profile,
        repetition=repetition,
        directory=folder.name,
        seconds=round(monotonic() - start, 3),
        returncode=result.returncode,
        samples=[],
    )
    errors = []
    try:
        validate_focused_junit(reports / "junit.xml", [TARGET], {})
    except (OSError, ValueError, ParseError) as error:
        errors.append(str(error))
    try:
        report = json.loads((folder / RAW_NAME).read_text())
        if report.get("status") != "PASS":
            errors.append(
                f"Replay stopped at {report.get('stage', 'an unknown stage')}"
            )
        run["samples"] = samples_from(report, revision, profile)
        run["workload"] = workload_from(report, profile)
        run["viewport"] = report["viewport"]
        run["toolchain"] = json.loads((reports / "toolchain.json").read_text())
    except (OSError, ValueError, KeyError, TypeError) as error:
        errors.append(str(error))
    if errors:
        run["evidence_errors"] = errors
    return run


def workload_profiles(runs):
    profiles = {}
    for profile in PROFILES:
        chosen = [run for run in runs if run["profile"] == profile]
        for_runs = [
            dict(
                repetition=run["repetition"],
                seconds=run["seconds"],
                surfaces={
                    surface: summarize_samples(
                        [
                            sample
                            for sample in run["samples"]
                            if sample["surface"] == surface
                        ]
                    )
                    for surface in SURFACES
                },
            )
            for run in chosen
        ]
        unique = {}
        for run in chosen:
            for row in run["samples"]:
                key = (row["receipt_id"], row["surface"])
                if key in unique:
                    raise ValueError(
                        "A provider receipt was repeated in the same workload and surface"
                    )
                unique[key] = row
        profiles[profile] = dict(
            surfaces={
                surface: summarize_samples(
                    [row for row in unique.values() if row["surface"] == surface]
                )
                for surface in SURFACES
            },
            repetitions=for_runs,
        )
    return profiles


def display(value):
    return "—" if value is None else f"{value:,.1f}"


def markdown(result):
    identity = result["source"]
    lines = [
        "# Predict source-to-screen benchmark",
        "",
        f"Revision `{identity['revision']}`.",
        "",
    ]
    if identity["dirty"]:
        lines.extend((f"Local changes digest `{identity['worktree_digest']}`.", ""))
    viewport = next(
        (run["viewport"] for run in result["runs"] if run.get("viewport")), None
    )
    if viewport:
        phone, desktop = viewport["phone"], viewport["desktop"]
        lines.extend(
            (
                f"Chromium {viewport['browser']} timed the {phone['width']} × {phone['height']} phone view. "
                f"The {desktop['width']} × {desktop['height']} desktop view was checked for correctness.",
                "",
            )
        )
    lines.extend(
        (
            "The 3–5 second typical and 10 second p95 references are advisory.",
            "Only exact in-viewport observations count toward the visibility distribution.",
            "Writer wait is a measured part of receipt to admission. Admission is recorded inside the transaction.",
            "p95 is shown with at least 20 observations for that stage.",
            "",
        )
    )
    if result["errors"]:
        lines.extend(
            (
                "## Incomplete runs",
                "",
                *[f"- {error}" for error in result["errors"]],
                "",
            )
        )
    for profile, values in result["profiles"].items():
        workload = next(
            (
                run["workload"]
                for run in result["runs"]
                if run["profile"] == profile and run.get("workload")
            ),
            {},
        )
        description = (
            "Baseline system journey with no authored concurrent native writes."
        )
        if count := workload.get("seeded_book_count"):
            first_transition = workload["transitions"][0]["native_batches"]
            sizes = ", ".join(str(batch["books"]) for batch in first_transition)
            description = (
                f"{count} authored supporting native books. Each receipt overlaps activity from "
                f"{len(first_transition)} native writer turns "
                f"with batch sizes of {sizes} books and {workload['batch_interval_ms']} ms spacing. "
                "The first writer holds the production publication lock until PostgreSQL observes a waiter."
            )
        lines.extend(
            (
                f"## {profile.title()}",
                "",
                description,
                "",
                "| Surface | Stage | Samples | Median ms | Max ms | p95 ms |",
                "| --- | --- | ---: | ---: | ---: | ---: |",
            )
        )
        for surface, sample in values["surfaces"].items():
            for name, stage in sample["stages"].items():
                fields = [
                    surface,
                    name.replace("_", " "),
                    str(stage["count"]),
                    *[display(stage[k]) for k in ("median_ms", "max_ms", "p95_ms")],
                ]
                lines.append("| " + " | ".join(fields) + " |")
        lines.append("")
        for surface, sample in values["surfaces"].items():
            dispositions = sample["dispositions"]
            lines.append(
                f"- {surface.title()} had {dispositions['visible']} visible, {dispositions['missing']} missing "
                f"and {dispositions['superseded']} superseded observations. {sample['over_10s']} visible samples exceeded 10 seconds."
            )
        lines.append("")
        for run in values["repetitions"]:
            timing_values = [
                run["surfaces"][surface]["stages"]["receipt_to_viewport"]["median_ms"]
                for surface in SURFACES
            ]
            lines.append(
                f"- Run {run['repetition']} took {run['seconds']:.1f} seconds including setup and teardown. "
                f"Median receipt to viewport was {display(timing_values[0])} ms on Dashboard "
                f"and {display(timing_values[1])} ms in quote details."
            )
        lines.append("")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-dir", required=True)
    parser.add_argument("--pg-config", default=os.environ.get("PG_CONFIG"))
    options = parser.parse_args(argv)
    output = Path(options.report_dir).resolve()
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        parser.error("Use an empty report directory to preserve existing evidence")
    identity = source_identity(output)
    if (ci_sha := os.environ.get("GITHUB_SHA")) and (
        identity["revision"] != ci_sha or identity["dirty"]
    ):
        parser.error(
            "Hosted benchmark requires the clean candidate checkout identified by GITHUB_SHA"
        )
    output.mkdir(parents=True, exist_ok=True)
    runs, errors = [], []
    for profile, repetition in RUN_ORDER:
        print(
            f"Running {profile} replay {repetition} in fresh PostgreSQL 16", flush=True
        )
        run = run_case(
            output, profile, repetition, identity["revision"], options.pg_config
        )
        runs.append(run)
        if run["returncode"] or run.get("evidence_errors"):
            details = ". ".join(run.get("evidence_errors", [])) or "See run.log"
            errors.append(f"{run['directory']}: exit {run['returncode']}. {details}")
        if source_identity(output) != identity:
            errors.append(
                "Checkout changed during the benchmark. Comparability is unproven."
            )
            break
    viewports = [run["viewport"] for run in runs if run.get("viewport")]
    if viewports and any(value != viewports[0] for value in viewports[1:]):
        errors.append("Viewport or browser changed between repetitions")
    try:
        profiles = workload_profiles(runs)
    except ValueError as error:
        errors.append(str(error))
        profiles = {}
    result = dict(
        schema="system-benchmark-1",
        source=identity,
        runner=dict(
            platform=platform.platform(),
            python=platform.python_version(),
            cpus=os.cpu_count(),
        ),
        reference_ms=dict(typical=TYPICAL_MS, p95=REFERENCE_P95_MS),
        p95_method="nearest rank with at least 20 observations",
        profiles=profiles,
        runs=runs,
        errors=errors,
        passed=not errors,
    )
    (output / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
    (output / "summary.md").write_text(markdown(result))
    print(f"Benchmark report: {output / 'summary.md'}")
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
