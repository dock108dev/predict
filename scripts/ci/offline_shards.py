"""Distribute the full offline inventory and reassemble one run's evidence."""

import json
import os
import shutil


PARTS = 12
PDF_MODULE = "tests/test_kalshi_fee_renderer.py"
PDF_CASE = PDF_MODULE + "::test_renderer_extracts_real_pdf_and_hashes_original_bytes"

# Approximate seconds from full validation 50705259705. These are scheduling
# hints only. Every command, including new or renamed modules, runs once.
COST = {
    "b02-availability__test_b02_availability": 30,
    "broad-shared-coverage__test_background_work": 11,
    "current-ingress-and-publication__test_publication_encoding": 12,
    "current-reference-and-incremental__test_current_incremental": 12,
    "current_revision__test_current_revision": 17,
    "d03-current-contracts__test_capture_structure": 11,
    "d03-current-contracts__test_current_board_reads": 38,
    "d03-current-contracts__test_observation_presenter": 8,
    "ev08-retained-admission__test_ev08_admission": 9,
    "opportunities__test_opportunities": 17,
    "ordinary-delivery-boundaries__test_comparison_read_context": 12,
    "ordinary-delivery-boundaries__test_comparison_slate": 19,
    "ordinary-delivery-boundaries__test_slate_read_frames": 20,
    "ordinary-fee-coverage__test_native_trading": 11,
    "pipeline-recovery-evidence__test_financial_render_shared": 13,
    "pipeline-recovery-evidence__test_profile_validation_scope": 17,
    "public_contract_integration__test_public_contract_integration": 11,
    "python-01__test_current_contract": 15,
    "python-01__test_current_state": 22,
    "python-01__test_ev03_templates": 34,
    "python-01__test_ev07_integration": 13,
    "python-01__test_ev08_jobs": 14,
    "python-01__test_ev08_temporal": 14,
    "python-01__test_ev09_b01": 35,
    "python-01__test_sc09_reconstruction": 8,
    "python-03__test_current_aggregate": 17,
    "python-10__test_college_expansion": 12,
    "python-10__test_nba_resolution": 9,
    "python-10__test_ncaab": 27,
    "python-10__test_ncaab_first_half": 38,
    "python-10__test_ncaab_resolution": 34,
    "python-10__test_ncaaf": 20,
    "python-10__test_ncaaf_first_half": 19,
    "python-10__test_ncaaf_lines": 10,
    "python-10__test_ncaaf_resolution": 30,
    "python-17__test_full_scope_engineering": 9,
    "python-21__test_source_session": 18,
    "scanner-bounded-summaries__test_sc06_contract": 15,
    "scanner-bounded-summaries__test_sc06_normalization_registry": 22,
    "scanner-bounded-summaries__test_sc06_readiness_cache": 30,
    "scanner-classification-projection__test_sc01_readiness": 36,
    "scanner-classification-projection__test_sc02_finance": 10,
    "scanner-classification-projection__test_sc02_projection": 37,
    "scanner-classification-projection__test_sc07_reader_state": 11,
    "scanner-selected-tickets__test_sc03_tickets": 23,
    "test_delivery_capture__test_delivery_capture": 10,
    "test_delivery_launcher__test_delivery_launcher": 59,
    "test_segmented__test_segmented": 9,
}


def node_client(command):
    return command[0] == "node" and command[1].endswith((".cjs", ".mjs"))


def partition(commands):
    def weight(command):
        name, _, junit = command
        return COST.get(name, 3 if junit else 0.4)

    loads = [0.0] * PARTS
    owners = {}
    for command in sorted(commands, key=weight, reverse=True):
        index = loads.index(min(loads))
        owners[command[0]] = index
        loads[index] += weight(command)
    if len(owners) != len(commands):
        raise ValueError("Duplicate offline check")
    # Preserve normal suite order inside each process group.
    bins = [[] for _ in loads]
    for command in commands:
        bins[owners[command[0]]].append(command)
    return bins


def poppler_owner(commands):
    """Resolve from the same commands and partition as execution and reduction."""
    owners = [
        part
        for part, group in enumerate(partition(commands), 1)
        for _, argv, junit in group
        if junit and PDF_MODULE in argv
    ]
    if len(owners) != 1:
        raise ValueError("Expected exactly one PDF renderer owner")
    return owners[0]


def attempts(jobs):
    current = int(os.environ["GITHUB_RUN_ATTEMPT"])
    if current == 1:
        return [1] * PARTS
    # Checked staging accepts only one complete attempt. The combined job
    # must not turn retained results into an apparently fresh aggregate.
    staging = (
        os.environ.get("CI_COMBINED") == "true"
        and os.environ.get("GITHUB_REF") == "refs/heads/staging"
    )
    # Other partial reruns can inherit only the successful jobs GitHub kept.
    response = json.loads(jobs.read_text())
    latest = response["jobs"]
    if response["total_count"] != len(latest):
        raise ValueError("Incomplete offline job inventory")
    versions = []
    for part in range(1, PARTS + 1):
        (job,) = [item for item in latest if item["name"] == f"Offline part ({part})"]
        attempt = job["run_attempt"]
        if (
            str(job["run_id"]) != os.environ["GITHUB_RUN_ID"]
            or job["status"] != "completed"
            or type(attempt) is not int
            or not 1 <= attempt <= current
            or (attempt != current and (staging or job["conclusion"] != "success"))
        ):
            raise ValueError("Offline job does not qualify for this rerun")
        if any(
            (jobs.parent / f"offline-part-{job['run_id']}-{newer}-{part}").exists()
            for newer in range(attempt + 1, current + 1)
        ):
            raise ValueError("Newer offline report conflicts with retained job")
        versions.append(attempt)
    return versions


def combine(inputs, output, commands):
    from coverage import CoverageData

    run = os.environ["GITHUB_RUN_ID"]
    versions = attempts(inputs / "jobs.json")
    records = {}
    node_versions = {}
    coverage = CoverageData(basename=str(output / ".coverage"))
    longest = 0
    for part, expected in enumerate(partition(commands), 1):
        version = versions[part - 1]
        path = inputs / f"offline-part-{run}-{version}-{part}"
        report = json.loads((path / "metrics.json").read_text())
        checks = report["checks"]
        if (
            report["tested_sha"] != os.environ["GITHUB_SHA"]
            or report["run_id"] != run
            or report["run_attempt"] != str(version)
            or report["pr_head"] != os.environ.get("PR_HEAD_SHA")
            or [item["name"] for item in checks] != [item[0] for item in expected]
            or any(item.get("required", True) is not True for item in checks)
            or report["overall"] not in ("PASS", "FAIL")
            or (
                version != int(os.environ["GITHUB_RUN_ATTEMPT"])
                and report["overall"] != "PASS"
            )
            or any(item.get("status") not in ("PASS", "FAIL") for item in checks)
            or (report["overall"] == "PASS")
            != all(item["status"] == "PASS" for item in checks)
        ):
            raise ValueError(f"Wrong or incomplete offline part {part}")
        for check, (name, command, junit) in zip(checks, expected, strict=True):
            records[name] = check
            if (
                os.environ.get("PREDICT_CI_JS_COVERAGE") == "true"
                and not junit
                and node_client(command)
            ):
                node_versions["node-" + name] = version
                profile = f"v8-node-{name}.json"
                shutil.copyfile(path / profile, output / profile)
            for suffix in (".log", ".xml") if junit else (".log",):
                shutil.copyfile(path / (name + suffix), output / (name + suffix))
        data = CoverageData(basename=str(path / "coverage-data"))
        data.read()
        if not data.has_arcs() or not data.measured_files():
            raise ValueError(f"No branch coverage for offline part {part}")
        coverage.update(data)
        data.close()
        longest = max(longest, report["seconds"])
    if node_versions:
        (output / "node-attempts.json").write_text(json.dumps(node_versions))
    coverage.write()
    coverage.close()
    (output / "part-attempts.json").write_text(json.dumps(versions))
    return [records[name] for name, _, _ in commands], longest
