"""Load repository CI tools without invoking their command-line entry points."""

import importlib.util
from pathlib import Path
import sys


def load(name):
    scripts = Path(__file__).resolve().parents[1] / "scripts/ci"
    spec = importlib.util.spec_from_file_location(name, scripts / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(scripts))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(scripts))
    return module


def readiness_evidence(root, sha="a" * 40, run="10", attempt="1"):
    """Author complete run artifacts without executing product or workflow code."""
    import json
    from xml.etree.ElementTree import Element, SubElement, tostring

    module = load("required_evidence")
    collected = []
    modules = module.offline_modules()
    policy = json.loads((module.ROOT / "scripts/ci/python-policy.json").read_text())
    ordinary = sorted(
        {
            src.relative_to(module.ROOT).as_posix()
            for pattern in ("test_*.py", "*_test.py")
            for src in (module.ROOT / "browser_tests").rglob(pattern)
        }
        - module.SQL_BROWSER
    )

    def write_cases(path, targets):
        cases = []
        for target in targets:
            if any(other.startswith(target + "::") for other in targets):
                continue
            if target == module.PDF_MODULE:
                target = module.PDF_CASE
            if target == "integration_tests":
                target = "integration_tests/test_storage.py"
            if "::" not in target or not target.rpartition("::")[2].startswith("test_"):
                target += "::test_authored"
            cases.append(target)
        report = Element(
            "testsuite", tests=str(len(cases)), failures="0", errors="0", skipped="0"
        )
        for case in cases:
            source, *parts = case.split("::")
            name = parts.pop()
            module_name = source.removesuffix(".py").replace("/", ".")
            SubElement(
                report, "testcase", classname=".".join([module_name, *parts]), name=name
            )
        if path.parent.name == "workspace-sql" or path.parent.name.startswith(
            "storage-"
        ):
            path.with_suffix(".nodes.json").write_text(json.dumps(cases))
        path.write_bytes(tostring(report))
        collected.extend(cases)

    paths = {}
    for lane, shard in module.EXPECTED:
        name = f"{lane}-{run}-{attempt}" + (f"-{shard}" if shard else "")
        path = root / name
        path.mkdir(parents=True)
        if lane == "ci-offline":
            names = sorted(module.offline_inventory()[0])
        else:
            names = (
                sorted(module.QUALITY_CHECKS)
                if lane == "ci-quality"
                else ["postgres" if shard else "browser"]
            )
        checks = [dict(name=name, status="PASS") for name in names]
        if lane == "ci-offline":
            clients = module.offline_clients()
            for check in checks:
                if check["name"] in clients:
                    check["exit_code"] = 0
                    (path / (check["name"] + ".log")).write_text("PASS authored case")
                if check["name"] in modules:
                    check["tests"] = dict(tests=1, failed=0, skipped=0)
                    write_cases(
                        path / (check["name"] + ".xml"), [modules[check["name"]]]
                    )
        elif lane == "ci-quality":
            (path / "quality").mkdir()
            write_cases(path / "quality/junit.xml", policy["quality"])
        elif lane == "ci-browser":
            write_cases(path / "junit.xml", ordinary)
            sql = path / "workspace-sql"
            sql.mkdir()
            targets = sorted(module.SQL_BROWSER)
            (sql / "targets.json").write_text(json.dumps(targets))
            write_cases(sql / "junit.xml", module.required_browser_targets(targets))
            (sql / "system-replay.json").write_text(
                json.dumps(dict(schema="system-replay-1", revision=sha, status="PASS"))
            )
        if shard:
            targets = module.registered_shards()[int(shard) - 1]
            (path / "targets.json").write_text(json.dumps(targets))
            write_cases(path / "junit.xml", targets)
            (path / "toolchain.json").write_text(
                json.dumps(
                    dict(
                        shard_index=int(shard),
                        shard_count=4,
                        suite="registered-sql",
                        postgres_major=16,
                        qualification="primary",
                        python="3.14.5",
                    )
                )
            )
        metrics = path / (
            "quality/metrics.json" if lane == "ci-quality" else "metrics.json"
        )
        metrics.write_text(
            json.dumps(
                dict(
                    schema=1,
                    overall="PASS",
                    tested_sha=sha,
                    run_id=run,
                    run_attempt=attempt,
                    checks=checks,
                )
            )
        )
        paths[(lane, shard)] = path
    (paths[("ci-quality", None)] / "quality/collected.txt").write_text(
        "\n".join([*collected, "", f"{len(collected)} tests collected in 0.12s", ""])
    )
    return paths
