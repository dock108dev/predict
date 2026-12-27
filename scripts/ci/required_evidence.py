"""Fail-closed readiness evidence, bound to the run, candidate and job attempt."""

from collections import defaultdict
import json
from pathlib import Path
import re
import subprocess
from xml.etree.ElementTree import ParseError

from reporting import case_status, junit, require_client_report
from lane_targets import (
    SQL_BROWSER,
    SYSTEM_REPLAY_CASE,
    required_browser_targets,
)
from sql_schedule import registered_shards
from offline_shards import PDF_MODULE, PDF_CASE
from selection import (
    mixed_nodes,
    test_modules,
    offline_modules,
    offline_clients,
    offline_omissions,
    syntax_checks,
)
from retained_jobs import actions, execution_jobs
from signals_context import inherited_artifact_attempts
from signals_evidence import artifacts

# These are the established CI lanes, independently of any local test selector.
EXPECTED = {
    ("ci-quality", None): "quality",
    ("ci-offline", None): "offline",
    ("ci-browser", None): "browser",
    **{("storage", str(index)): "postgres" for index in range(1, 5)},
}
QUALITY_CHECKS = {
    "source",
    "audit",
    "uv_audit",
    "package",
    "lint",
    "workflow",
    "docs",
    "secrets",
}
ROOT = Path(__file__).resolve().parents[2]


def offline_inventory():
    policy = json.loads((ROOT / "scripts/ci/python-policy.json").read_text())
    required = {"suite-contract", "compile", "coverage-json", "coverage-xml"}
    required.update(offline_modules(ROOT))
    required.update(syntax_checks(ROOT))
    required.update(offline_clients(ROOT))
    return required, set(offline_omissions(ROOT, policy))


def inherited(repo, run, attempt):
    """Query only on partial reruns; unavailable/truncated history grants no reuse."""
    if attempt == "1":
        return {}
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("Repository identity unavailable for rerun evidence")
    data = execution_jobs(repo, run, attempt, actions)
    return inherited_artifact_attempts(data, run, attempt)


def collected_nodes(path):
    """Read a complete, unfiltered pytest --collect-only -q report."""
    lines = path.read_text().splitlines()
    total = re.fullmatch(
        r"(\d+) tests? collected(?:, \d+ warnings?)? in .+", lines[-1] if lines else ""
    )
    nodes = [line for line in lines if re.match(r"^[^\s:]+\.py::.+", line)]
    if (
        not total
        or not nodes
        or int(total[1]) != len(nodes)
        or len(set(nodes)) != len(nodes)
    ):
        raise ValueError("Incomplete, duplicate or empty pytest collection")
    return nodes


def validate_focused_junit(path, targets, optional_skips, *, collected=None):
    """Only executed required cases evidence a selected module or node."""
    cases, counts, declared = junit(path)
    if set(declared) != {"tests", "failures", "errors", "skipped"}:
        raise ValueError("JUnit report is missing suite totals")
    if counts["failed"] or counts["skipped"] == counts["tests"]:
        raise ValueError("JUnit has failed or no executed cases")
    if declared["tests"] < counts["tests"]:
        raise ValueError("JUnit declares fewer tests than test cases")
    targets = set(targets)
    if collected is not None:
        if not isinstance(collected, (list, tuple)) or not all(
            isinstance(node, str) for node in collected
        ):
            raise ValueError("Malformed pytest collection")
        expected = set(collected)
        modules = {
            node.partition("::")[0].removesuffix(".py").replace("/", ".")
            for node in expected
        }
    required_passes = set()
    observed = set()
    for case in cases:
        classname, name = case.get("classname"), case.get("name")
        if not classname or not name:
            raise ValueError("JUnit has an unidentified test case")
        package, separator, leaf = classname.partition(".")
        if not separator or package not in {
            "tests",
            "browser_tests",
            "integration_tests",
        }:
            raise ValueError(f"JUnit has an invalid test class: {classname}")
        if any(
            child.tag not in {"properties", "skipped", "system-out", "system-err"}
            for child in case
        ):
            raise ValueError("JUnit has an invalid test case element")
        module, *classes = leaf.split(".")
        while (
            collected is not None and classes and f"{package}.{module}" not in modules
        ):
            module += "." + classes.pop(0)
        parts = [
            f"{package}/{module.replace('.', '/')}.py",
            *classes,
            name.split("[", 1)[0],
        ]
        exact = "::".join((*parts[:-1], name))
        if exact in observed:
            raise ValueError(f"Duplicate JUnit case: {exact}")
        observed.add(exact)
        covered = targets & {
            package,
            exact,
            *("::".join(parts[:index]) for index in range(1, len(parts) + 1)),
        }
        if not covered:
            raise ValueError(f"JUnit has an unselected case: {classname}::{name}")
        if case_status(case) == "SKIPPED":
            reason = case.find("skipped").get("message")
            if exact not in optional_skips or reason != optional_skips[exact]:
                raise ValueError(f"Required case skipped: {exact}")
        elif exact not in optional_skips:
            required_passes.update(covered)
    missing = targets - required_passes
    if missing:
        raise ValueError(
            "No executed required cases for: " + ", ".join(sorted(missing))
        )
    if collected is not None:
        if len(expected) != len(collected) or expected != observed:
            raise ValueError(
                f"JUnit differs from pytest collection: missing={sorted(expected - observed)[:5]}, "
                f"unexpected={sorted(observed - expected)[:5]}, duplicates={len(collected) - len(expected)}"
            )
    return counts


def verify_selected_report(report, targets, optional_skips):
    collected = json.loads(report.with_suffix(".nodes.json").read_text())
    if not isinstance(collected, list) or not collected:
        raise ValueError("Missing or malformed selected node inventory")
    return validate_focused_junit(report, targets, optional_skips, collected=collected)


def system_replay_evidence(directory, candidate):
    report = directory / "system-replay.json"
    payload = json.loads(report.read_text())
    if (
        not isinstance(payload, dict)
        or payload.get("schema") != "system-replay-1"
        or payload.get("status") != "PASS"
    ):
        raise ValueError("System replay report is malformed or did not pass")
    if (
        not re.fullmatch(r"[0-9a-f]{40}", candidate or "")
        or payload.get("revision") != candidate
    ):
        raise ValueError("System replay report must match the candidate revision")
    module, name = SYSTEM_REPLAY_CASE.split("::")
    classname = module.removesuffix(".py").replace("/", ".")
    cases, _, _ = junit(directory / "junit.xml")
    case = next(
        (
            case
            for case in cases
            if case.attrib.get("classname") == classname
            and case.attrib.get("name") == name
        ),
        None,
    )
    if case is None or case_status(case) != "PASS":
        raise ValueError(f"Passing system replay case not found: {SYSTEM_REPLAY_CASE}")
    return dict(
        case=SYSTEM_REPLAY_CASE,
        revision=candidate,
        report=str(report),
        seconds=float(case.get("time")) if case.get("time") is not None else None,
    )


def verify_preview(quality, expected):
    preview = json.loads((quality / "affected.json").read_text())
    if not isinstance(preview, dict) or any(
        preview.get(k) != v for k, v in expected.items()
    ):
        raise ValueError("PR preview differs from the tested merge")
    return expected["supplemental_sql"]


def verify_primary_sql(toolchain):
    if (
        toolchain.get("postgres_major") != 16
        or toolchain.get("qualification") != "primary"
        or not re.fullmatch(r"3\.14\.\d+", str(toolchain.get("python")))
    ):
        raise ValueError("SQL runtime is not primary PostgreSQL 16 and Python 3.14")


def verify_sql_selection(output, nodes):
    selected = json.loads((output / "junit.nodes.json").read_text())
    if not isinstance(selected, list) or sorted(nodes) != sorted(selected):
        raise ValueError("SQL selection differs from the default collection")


def verify_supplemental(output, targets, collected):
    if not targets:
        if output.exists():
            raise ValueError("Unexpected supplemental SQL evidence")
        return dict(disposition="NO TARGETS", targets=[])
    if (output / "failure.json").exists():
        raise ValueError("Supplemental SQL did not finish")
    if json.loads((output / "targets.json").read_text()) != targets:
        raise ValueError("Supplemental SQL targets differ from the PR plan")
    tooling = json.loads((output / "toolchain.json").read_text())
    if not isinstance(tooling, dict) or (
        tooling.get("suite"),
        tooling.get("shard_index"),
        tooling.get("shard_count"),
    ) != ("focused-sql", 1, 1):
        raise ValueError("Supplemental SQL requires the focused disposable fixture")
    verify_primary_sql(tooling)
    nodes = [
        node
        for node in collected_nodes(collected)
        if any(node == t or node.startswith((t + "::", t + "[")) for t in targets)
    ]
    policy = json.loads((ROOT / "scripts/ci/python-policy.json").read_text())
    verify_sql_selection(output, nodes)
    counts = validate_focused_junit(
        output / "junit.xml",
        targets,
        policy["preflight_optional_skips"],
        collected=nodes,
    )
    return dict(disposition="EXECUTED", targets=targets, **counts)


def validate(
    artifact, lane, shard, collection, *, event=None, pr_selection=None, collected=None
):
    policy = json.loads((ROOT / "scripts/ci/python-policy.json").read_text())
    optional_skips = policy["preflight_optional_skips"]

    def verify(path, targets, *, skips=None, exclude=()):
        nodes = [
            node
            for target in targets
            for node in collection[target]
            if node not in exclude
        ]
        return validate_focused_junit(path, targets, skips or {}, collected=nodes)

    report, path = artifact["report"], artifact["path"]
    if (
        type(report.get("schema")) is not int
        or report["schema"] != 1
        or report.get("overall") != "PASS"
    ):
        raise ValueError("Required report is malformed or did not pass")
    checks = report.get("checks")
    if not isinstance(checks, list) or not checks:
        raise ValueError("Required report has no checks")
    if any(not isinstance(check, dict) for check in checks):
        raise ValueError("Required check record is malformed")
    names = [check.get("name") for check in checks]
    if any(not isinstance(name, str) or not name for name in names) or len(
        set(names)
    ) != len(names):
        raise ValueError("Required check names missing or duplicated")
    required = set(names)
    if lane == "ci-offline":
        required, optional = offline_inventory()
        if not required <= set(names) or set(names) - required - optional:
            raise ValueError(
                "Registered offline check inventory is incomplete or unexpected"
            )
    for check in checks:
        if check["name"] in required and (
            check.get("required", True) is not True or check.get("status") != "PASS"
        ):
            raise ValueError("Required check did not pass: " + check["name"])
    if lane == "ci-quality":
        pr = event == "pull_request"
        if report.get("event", event) != event or (pr and "event" not in report):
            raise ValueError("Quality report event differs from the workflow")
        inventory = QUALITY_CHECKS | ({"affected"} if pr else set())
        if set(names) != inventory:
            raise ValueError("Quality check inventory changed or incomplete")
        if pr:
            if pr_selection is None:
                raise ValueError("Missing verified PR comparison")
            targets = verify_preview(path / "quality", pr_selection)
            preview = next(c for c in checks if c["name"] == "affected")
            if preview.get("measurements") != dict(supplemental_sql=targets):
                raise ValueError("Quality summary differs from the PR preview")
            if (path / "quality/extra-sql").exists():
                raise ValueError("Unexpected inline SQL evidence")
        verify(path / "quality/junit.xml", policy["quality"])
    elif lane == "ci-sql":
        if (
            event != "pull_request"
            or report.get("event") != event
            or not pr_selection
            or not pr_selection["supplemental_sql"]
            or names != ["supplemental_sql"]
        ):
            raise ValueError("Unexpected supplemental SQL report")
        # Always use the independently accepted quality collection, including
        # when the two jobs were retained from different successful attempts.
        result = verify_supplemental(
            path / "extra-sql", pr_selection["supplemental_sql"], collected
        )
        if checks[0].get("measurements") != result:
            raise ValueError("Reported supplemental SQL result differs from execution")
    elif lane in {"ci-browser", "storage"}:
        if names != ["browser" if lane == "ci-browser" else "postgres"]:
            raise ValueError("Behavior report check inventory is incomplete")
        if lane == "ci-browser":
            ordinary = test_modules(ROOT, "browser_tests") - SQL_BROWSER
            verify(path / "junit.xml", ordinary, skips=optional_skips)
            sql = path / "workspace-sql"
            targets = json.loads((sql / "targets.json").read_text())
            if targets != sorted(SQL_BROWSER):
                raise ValueError(
                    "Disposable browser targets differ from the registered lane"
                )
            validate_focused_junit(
                sql / "junit.xml",
                required_browser_targets(targets),
                optional_skips,
                collected=[node for target in targets for node in collection[target]],
            )
            system_replay_evidence(sql, report.get("tested_sha"))
        else:
            toolchain = json.loads((path / "toolchain.json").read_text())
            if not isinstance(toolchain, dict) or (
                toolchain.get("shard_index"),
                toolchain.get("shard_count"),
                toolchain.get("suite"),
            ) != (int(shard), 4, "registered-sql"):
                raise ValueError("SQL shard identity or registered suite differs")
            verify_primary_sql(toolchain)
            targets = registered_shards()[int(shard) - 1]
            if json.loads((path / "targets.json").read_text()) != targets:
                raise ValueError("SQL shard targets differ from the registered lane")
            verify_sql_selection(
                path, [node for target in targets for node in collection[target]]
            )
            verify(path / "junit.xml", targets, skips=optional_skips)
    else:
        modules = offline_modules()
        clients = offline_clients()
        # Full validation installs Poppler and runs the Linux descriptor tests.
        # The corresponding local preflight exceptions do not apply here.
        exclusions = policy["archival_nodes"].keys() | mixed_nodes(modules.values())
        excluded = {node for target in exclusions for node in collection[target]}
        if (
            PDF_MODULE not in modules.values()
            or PDF_CASE not in collection[PDF_MODULE]
            or PDF_CASE in excluded
        ):
            raise ValueError("Full validation requires the real PDF extraction case")
        measured = 0
        for check in checks:
            if check.get("required", True) is False:
                continue
            name = check["name"]
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
                raise ValueError("Unsafe offline check name")
            if name in clients:
                if type(check.get("exit_code")) is not int or check["exit_code"] != 0:
                    raise ValueError("Missing successful client exit status: " + name)
                require_client_report(path / (name + ".log"))
            if name in modules:
                counts = verify(
                    path / (name + ".xml"), [modules[name]], exclude=excluded
                )
                reported = check.get("tests")
                if not isinstance(reported, dict) or any(
                    type(reported.get(key)) is not int or reported[key] != counts[key]
                    for key in ("tests", "failed", "skipped")
                ):
                    raise ValueError("Offline counts differ from JUnit")
                measured += counts["tests"]
        if measured <= 0:
            raise ValueError("Offline report contains no executed suites")


def evaluate(
    root,
    sha,
    run,
    attempt,
    repo,
    fetch_inherited=inherited,
    *,
    event=None,
    pr_selection=None,
):
    errors, selected = [], {}
    if not re.fullmatch(r"[0-9a-f]{40}", sha or "") or not all(
        re.fullmatch(r"[1-9][0-9]*", str(value or "")) for value in (run, attempt)
    ):
        return ["Required evidence candidate/run identity is unavailable"], {}
    expected = EXPECTED.copy()
    if event == "pull_request" and pr_selection and pr_selection["supplemental_sql"]:
        expected[("ci-sql", None)] = "postgres"
    current = artifacts(root, sha, run, attempt, {})
    reuse = {}
    # Complete current-attempt evidence needs no API access, even on a full rerun.
    if set(current) != set(expected) and str(attempt) != "1":
        try:
            reuse = fetch_inherited(repo, run, str(attempt))
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            errors.append(
                "Retained successful jobs could not be verified; no older evidence reused"
            )
    # A current report, even malformed, must never be hidden by older success
    # (including when the API inventory lags artifact publication).
    reuse = dict(reuse)
    for (lane, shard), version in list(reuse.items()):
        suffix = f"-{shard}" if shard else ""
        if any(
            (root / f"{lane}-{run}-{newer}{suffix}").exists()
            for newer in range(version + 1, int(attempt) + 1)
        ):
            reuse.pop((lane, shard), None)
    selected = artifacts(root, sha, run, attempt, reuse)
    if set(selected) != set(expected):
        errors.append("Required artifact/shard inventory is missing or unexpected")
    collection = defaultdict(list)
    try:
        quality = selected[("ci-quality", None)]["path"]
        collected = quality / "quality/collected.txt"
        for node in collected_nodes(collected):
            module, *parts = node.partition("[")[0].split("::")
            collection[module.partition("/")[0]].append(node)
            collection[module].append(node)
            for part in parts:
                module += "::" + part
                collection[module].append(node)
            if node != module:
                collection[node].append(node)
    except (OSError, ValueError, KeyError) as error:
        return [*errors, f"Required default collection unavailable: {error}"], {}
    validity = {}
    for key, artifact in selected.items():
        validity[key] = "PASS"
        try:
            validate(
                artifact,
                *key,
                collection,
                event=event,
                pr_selection=pr_selection,
                collected=collected,
            )
        except (OSError, ValueError, KeyError, TypeError, ParseError) as error:
            validity[key] = "FAIL"
            errors.append(f"{artifact['path'].name}: {error}")
    return errors, {
        key[0] + ("-" + key[1] if key[1] else ""): dict(
            artifact=value["path"].name,
            attempt=value["attempt"],
            lane=expected.get(key),
            status=validity[key],
        )
        for key, value in selected.items()
    }
