"""Same-run readiness qualification, report identity and rerun evidence."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.ci_support import load, readiness_evidence


class RequiredEvidenceTests(unittest.TestCase):
    def test_complete_candidate_passes_without_network(self):
        from unittest.mock import Mock

        for attempt in ("1", "2"):
            with self.subTest(attempt=attempt), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                readiness_evidence(root, attempt=attempt)
                fetch = Mock(side_effect=AssertionError("Unexpected API access"))
                errors, evidence = load("required_evidence").evaluate(
                    root, "a" * 40, "10", attempt, "owner/repo", fetch
                )
                self.assertEqual(errors, [])
                self.assertEqual(len(evidence), 7)
                fetch.assert_not_called()

    def test_rejects_bad_artifacts_and_incomplete_execution(self):
        from xml.etree import ElementTree as ET

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        paths = readiness_evidence(root)
        sql = paths[("storage", "4")]
        browser = paths[("ci-browser", None)] / "workspace-sql"
        offline = paths[("ci-offline", None)]
        evaluate = load("required_evidence").evaluate

        def reject(path, reason, replacement=None):
            # Corrupt exactly one file per case. Restore even on assertion failure.
            with self.subTest(file=path.relative_to(root), reason=reason):
                original = path.read_bytes()
                try:
                    if replacement is None:
                        path.unlink()
                    else:
                        path.write_text(replacement)
                    errors, _ = evaluate(root, "a" * 40, "10", "1", "owner/repo")
                    self.assertTrue(any(reason in error for error in errors), errors)
                finally:
                    path.write_bytes(original)

        inventory = "artifact/shard inventory"
        metrics = sql / "metrics.json"
        reject(metrics, inventory)
        reject(metrics, inventory, "{broken")
        report = json.loads(metrics.read_text())
        for key, value in (
            ("tested_sha", "b" * 40),
            ("run_id", "11"),
            ("run_attempt", "2"),
        ):
            reject(metrics, inventory, json.dumps(report | {key: value}))
        report["checks"][0].update(required=False, status="FAIL")
        reject(metrics, "Required check did not pass", json.dumps(report))
        toolchain = sql / "toolchain.json"
        reject(
            toolchain,
            "SQL shard identity",
            json.dumps(json.loads(toolchain.read_text()) | dict(shard_index=3)),
        )
        checks = offline / "metrics.json"
        data = json.loads(checks.read_text())
        data["checks"].pop()
        reject(checks, "offline check inventory", json.dumps(data))
        replay = browser / "system-replay.json"
        offline_case = next(offline.glob("*.xml"))
        for path in (offline_case, browser / "junit.xml", replay):
            reject(path, path.name)
        reject(
            replay,
            "must match the candidate",
            json.dumps(json.loads(replay.read_text()) | dict(revision="b" * 40)),
        )

        quality = paths[("ci-quality", None)] / "quality"
        reject(quality / "collected.txt", "collection unavailable")
        for name, reason in (
            ("targets.json", "SQL shard targets"),
            ("junit.nodes.json", "SQL selection differs"),
        ):
            reject(sql / name, reason, (paths[("storage", "2")] / name).read_text())

        junit = sql / "junit.xml"
        reject(junit, "zero test cases", "<testsuite/>")

        def changed_case(path, defect, reason):
            suite = ET.parse(path).getroot()
            if defect == "duplicate":
                suite.append(suite[0])
                suite.set("tests", str(len(suite)))
            elif defect == "wrong-case":
                suite[0].set("name", "test_other")
            else:
                ET.SubElement(suite[0], defect)
                suite.set("skipped" if defect == "skipped" else "failures", "1")
            reject(path, reason, ET.tostring(suite, encoding="unicode"))

        changed_case(junit, "failure", "failed or no executed")
        changed_case(junit, "duplicate", "Duplicate JUnit case")
        changed_case(offline_case, "wrong-case", "differs from pytest collection")
        for path in (quality, browser.parent, sql):
            changed_case(path / "junit.xml", "skipped", "Required case skipped")

        extra = root / "storage-10-1-5"
        extra.mkdir()
        (extra / "metrics.json").write_bytes(metrics.read_bytes())
        errors, _ = evaluate(root, "a" * 40, "10", "1", "owner/repo")
        self.assertIn(
            "Required artifact/shard inventory is missing or unexpected", errors
        )

    def test_older_report_requires_retained_success_and_current_report_wins(self):
        from unittest.mock import Mock

        module = load("required_evidence")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            paths = readiness_evidence(root)
            reuse = {key: 1 for key in module.EXPECTED}
            fetch = Mock(return_value=reuse)
            errors, evidence = module.evaluate(
                root, "a" * 40, "10", "2", "owner/repo", fetch
            )
            self.assertEqual(errors, [])
            self.assertTrue(all(row["attempt"] == 1 for row in evidence.values()))
            self.assertTrue(
                module.evaluate(
                    root, "a" * 40, "10", "2", "owner/repo", Mock(return_value={})
                )[0]
            )
            self.assertTrue(
                module.evaluate(
                    root,
                    "a" * 40,
                    "10",
                    "2",
                    "owner/repo",
                    Mock(side_effect=ValueError("unavailable")),
                )[0]
            )
            # A missing or malformed intermediate report cannot hide behind
            # an earlier success when the API inventory lags.
            newer = root / "ci-browser-10-2"
            newer.mkdir()
            self.assertTrue(
                module.evaluate(root, "a" * 40, "10", "3", "owner/repo", fetch)[0]
            )
            newer.rmdir()
            # A new failure wins even if the API still reports the old job.
            paths[("ci-browser", None)].rename(root / "ci-browser-10-2")
            path = root / "ci-browser-10-2/metrics.json"
            data = json.loads(path.read_text())
            data.update(run_attempt="2", overall="FAIL")
            path.write_text(json.dumps(data))
            self.assertTrue(
                module.evaluate(root, "a" * 40, "10", "2", "owner/repo", fetch)[0]
            )

    def test_parameterized_execution_requires_each_collected_id_once(self):
        module = load("required_evidence")
        target = "integration_tests/test_storage.py::Storage::test_write"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "junit.xml"
            # Pytest can include successful subtests in its declared total. They
            # cannot replace a collected parameter ID absent from the case rows.
            path.write_text(
                '<testsuite tests="2" errors="0" failures="0" skipped="0">'
                '<testcase classname="integration_tests.test_storage.Storage" '
                'name="test_write[one]"/></testsuite>'
            )
            one, two = target + "[one]", target + "[two]"
            result = module.validate_focused_junit(path, [target], {}, collected=[one])
            self.assertEqual(result["tests"], 1)
            for expected in ([one, two], [one, one], [], [None]):
                with self.subTest(expected=expected), self.assertRaises(ValueError):
                    module.validate_focused_junit(
                        path, [target], {}, collected=expected
                    )

    def test_required_browser_cases_are_checked_in_both_reports(self):
        from xml.etree import ElementTree

        module = load("required_evidence")
        fast = load("fast_checks")
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        sql = readiness_evidence(root)[("ci-browser", None)] / "workspace-sql"
        path = sql / "junit.xml"
        original = path.read_bytes()
        for name in (
            "test_win_target_on_phone",
            "test_owner_cannot_activate_or_convert_legacy_work",
            "test_week_report_reuses_one_capture_at_two_sizes_and_preserves_pending_grades",
            "test_trade_detail_reopens_frozen_price_audit",
        ):
            with self.subTest(case=name):
                report = ElementTree.fromstring(original)
                report.remove(report.find(f"testcase[@name='{name}']"))
                report.set("tests", str(len(report)))
                ElementTree.ElementTree(report).write(path)

                errors, evidence = module.evaluate(
                    root, "a" * 40, "10", "1", "owner/repo"
                )
                self.assertTrue(any(name in error for error in errors))
                self.assertEqual(evidence["ci-browser"]["status"], "FAIL")

                targets = json.loads((sql / "targets.json").read_text())
                commands = [
                    ("browser", ["--report-dir", str(sql), "--tests", *targets])
                ]
                (result,) = fast.preflight_evidence(commands, {})
                self.assertEqual(result["status"], "FAIL")
                self.assertIn(name, result["error"])

    @patch.dict(
        "os.environ",
        GITHUB_EVENT_NAME="pull_request",
        CI_COMBINED="false",
        PR_HEAD_SHA="a" * 40,
    )
    def test_reissued_job_ids_require_the_exact_prior_execution(self):
        from unittest.mock import Mock

        module = load("retained_jobs")
        original = dict(
            name="Source, security and package",
            run_id=10,
            id=1,
            run_attempt=1,
            status="completed",
            conclusion="success",
            head_sha="a" * 40,
            runner_id=7,
            created_at="2026-12-21T05:05:28Z",
            started_at="2026-12-21T05:05:29Z",
            completed_at="2026-12-21T05:07:20Z",
            steps=[dict(name="check", conclusion="success")],
        )
        copy = dict(original, id=2, run_attempt=2, created_at="2026-12-21T05:19:26Z")
        copy_again = dict(copy, id=3, run_attempt=3, created_at="2026-12-21T05:35:27Z")
        repeated = dict(original, id=4, name="Ordinary browser journey", run_attempt=3)
        part = dict(original, id=5, name="Offline part (1)")

        def inventory(*jobs):
            return dict(jobs=list(jobs), total_count=len(jobs))

        latest = inventory(
            copy_again, repeated, dict(copy_again, id=6, name=part["name"])
        )
        second = inventory(copy, dict(copy, id=7, name=part["name"]))
        fetch = Mock(side_effect=[latest, second, inventory(original, part)])
        result = module.execution_jobs("owner/repo", "10", "3", fetch)
        self.assertEqual(result, inventory(original, repeated, part))
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual(
            load("signals_context").inherited_artifact_attempts(result, 10, 3),
            {("ci-quality", None): 1},
        )
        for prior in (
            inventory(),
            inventory(original, original),
            dict(jobs=[original], total_count=2),
            *(
                inventory(dict(original, **change))
                for change in (
                    dict(conclusion="failure"),
                    dict(run_attempt=2),
                    dict(head_sha="b" * 40),
                    dict(runner_id=8),
                    dict(steps=[]),
                    dict(run_id=11),
                    dict(created_at=None),
                    dict(started_at="2026-12-21T05:05:30Z"),
                )
            ),
        ):
            with self.subTest(prior=prior), self.assertRaises(ValueError):
                module.execution_jobs(
                    "owner/repo", "10", "2", Mock(side_effect=[inventory(copy), prior])
                )

    @patch.dict(
        "os.environ",
        GITHUB_EVENT_NAME="pull_request",
        CI_COMBINED="false",
        PR_HEAD_SHA="a" * 40,
    )
    def test_rerun_inventory_truncation_or_duplicates_grants_no_reuse(self):
        from unittest.mock import patch

        module = load("required_evidence")
        job = dict(
            name="Ordinary browser journey",
            id=20,
            head_sha="a" * 40,
            run_id=10,
            run_attempt=1,
            status="completed",
            conclusion="success",
        )
        for data in (
            None,
            dict(jobs=[None], total_count=1),
            dict(jobs=[job], total_count=2),
            dict(jobs=[job, job], total_count=2),
            dict(jobs=[dict(job, head_sha="b" * 40)], total_count=1),
            dict(jobs=None, total_count=0),
        ):
            with (
                patch.object(module, "actions", return_value=data),
                self.assertRaises(ValueError),
            ):
                module.inherited("owner/repo", "10", "2")
        for conclusion in ("failure", "skipped", "cancelled"):
            with patch.object(
                module,
                "actions",
                return_value=dict(
                    jobs=[dict(job, conclusion=conclusion)], total_count=1
                ),
            ):
                self.assertEqual(module.inherited("owner/repo", "10", "2"), {})
        with patch.object(
            module,
            "actions",
            return_value=dict(jobs=[job, dict(job, id=21)], total_count=2),
        ):
            self.assertEqual(module.inherited("owner/repo", "10", "2"), {})

    def test_gate_rejects_successful_jobs_without_reports_and_preserves_diagnostics(
        self,
    ):
        import contextlib
        import os
        from unittest.mock import patch

        gate = load("gate")
        with (
            tempfile.TemporaryDirectory() as folder,
            contextlib.chdir(folder),
            patch.dict(
                os.environ,
                dict(
                    NEEDS_JSON=json.dumps(
                        {key: dict(result="success") for key in gate.REQUIRED}
                        | dict(
                            measurement=dict(result="skipped"),
                            supplemental=dict(result="skipped"),
                            quality=dict(
                                result="success", outputs={"measure": "false"}
                            ),
                        )
                    ),
                    GITHUB_SHA="a" * 40,
                    GITHUB_RUN_ID="10",
                    GITHUB_RUN_ATTEMPT="1",
                ),
                clear=True,
            ),
        ):
            self.assertEqual(gate.main(), 1)
            report = json.loads(Path("test-results/readiness/metrics.json").read_text())
            self.assertEqual(report["overall"], "FAIL")
            self.assertIn("artifact/shard", report["errors"][0])

            # A bad test merge used to raise again while writing the failure report.
            os.environ["GITHUB_EVENT_NAME"] = "pull_request"
            with patch.object(gate, "pr_identity", side_effect=ValueError("private")):
                self.assertEqual(gate.main(), 1)
            report = json.loads(Path("test-results/readiness/metrics.json").read_text())
            self.assertIsNone(report["pr"])
            self.assertEqual(report["overall"], "FAIL")
            self.assertIn(
                "Cannot establish the tested comparison", report["errors"][-1]
            )
            self.assertNotIn("private", report["errors"][-1])

    def test_workflow_downloads_before_gate_and_retains_four_shard_contract(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (
            (root / ".github/workflows/full-validation.yml")
            .read_text()
            .split("  readiness:\n", 1)[1]
        )
        self.assertLess(
            workflow.index("actions/download-artifact@"),
            workflow.index("scripts/ci/gate.py"),
        )
        # Step labels are presentation. The always-run condition belongs to
        # the step that actually invokes the gate, whatever its label.
        gate_step = next(
            block
            for block in workflow.split("      - ")
            if "run: python3 scripts/ci/gate.py" in block
        )
        self.assertIn(
            "if: always()",
            gate_step,
        )
        self.assertIn(
            "shard: [1, 2, 3, 4]", (root / ".github/workflows/storage.yml").read_text()
        )


def test_measurement_union_requires_distinct_accepted_lane_inputs(
    tmp_path, monkeypatch
):
    import coverage
    import pytest

    for name, value in dict(
        GITHUB_RUN_ID="5", GITHUB_RUN_ATTEMPT="2", GITHUB_SHA="c" * 40
    ).items():
        monkeypatch.setenv(name, value)
    measurement = load("validation_coverage")
    inputs = []
    source = "app/storage/odds_archive_export.py"
    # A common arc and one SQL-only arc. The set union must neither add
    # percentages nor lose integration-only execution from a retained part.
    for lane in measurement.LANES:
        directory = tmp_path / lane
        version = 1 if lane == "storage-2" else 2
        monkeypatch.setenv("GITHUB_RUN_ATTEMPT", str(version))
        if lane == "offline":
            path = directory / ".coverage"
        else:
            path = directory / ("." + lane) / ".coverage.process"
        path.parent.mkdir(parents=True)
        raw = coverage.CoverageData(basename=str(path))
        raw.set_context("" if lane == "offline" else "." + lane)
        raw.add_arcs({source: [(1, 2), (2, 3)] if lane == "storage-2" else [(1, 2)]})
        raw.write()
        raw.close()
        if lane == "browser":
            for group in ("group-1", "group-2"):
                # A surviving group must not define its own inventory when
                # another group's report and measurement are both absent.
                with pytest.raises(ValueError, match="browser group"):
                    measurement.pack(directory, lane)
                (directory / group).mkdir()
                (directory / group / "junit.xml").touch()
                if group == "group-2":
                    with pytest.raises(ValueError, match="Missing application"):
                        measurement.pack(directory, lane)
                child = coverage.CoverageData(
                    basename=str(path.parent / (".coverage." + group))
                )
                child.set_context(".browser:" + group)
                child.add_arcs({source: [(1, 2)]})
                child.write()
                child.close()
        if lane == "browser-sql":
            for role, module in (
                ("web-0", "app/dashboard/web_runtime.py"),
                ("web-1", "app/dashboard/web_runtime.py"),
                ("web-2", "app/dashboard/web_runtime.py"),
                ("collector", "app/collection/data_runtime.py"),
            ):
                # A valid parent cannot stand in for a missing child.
                if role in {"web-2", "collector"}:
                    with pytest.raises(ValueError, match="Missing application"):
                        measurement.pack(directory, lane)
                child = coverage.CoverageData(
                    basename=str(path.parent / (".coverage." + role))
                )
                child.set_context(".browser-sql:" + role)
                child.add_arcs({module: [(2, 3)]})
                child.write()
                child.close()
        measurement.pack(directory, lane)
        inputs.append((lane, directory, version))
    observed = []

    def inspect(combined, *, outfile):
        observed.extend(combined.get_data().arcs(source))

    monkeypatch.setattr(coverage.Coverage, "json_report", inspect)
    measurement.union(inputs, tmp_path / "combined.json")
    assert sorted(observed) == [(1, 2), (2, 3)]
    # The artifact consumer independently checks retained group reports.
    second = tmp_path / "browser/group-2/junit.xml"
    second.unlink()
    with pytest.raises(ValueError, match="browser group"):
        measurement.union(inputs, tmp_path / "combined.json")
    second.touch()
    for wrong in (
        inputs[:-1],
        [*inputs, inputs[0]],
        [*inputs[:-1], inputs[0]],
        [*inputs[:-1], ("storage-4", inputs[-1][1], 1)],
    ):
        with pytest.raises(ValueError):
            measurement.union(wrong, tmp_path / "combined.json")
    monkeypatch.setenv("GITHUB_SHA", "b" * 40)
    with pytest.raises(ValueError):
        measurement.union(inputs, tmp_path / "combined.json")
    monkeypatch.setenv("GITHUB_SHA", "c" * 40)
    (inputs[-1][1] / "coverage-data").write_bytes(
        (inputs[0][1] / "coverage-data").read_bytes()
    )
    with pytest.raises(ValueError):
        measurement.union(inputs, tmp_path / "combined.json")


def test_javascript_function_ranges_do_not_credit_generated_or_unmapped_code(
    tmp_path, monkeypatch
):
    import pytest

    js = load("js_measurement")
    for name, value in dict(
        GITHUB_RUN_ID="7", GITHUB_RUN_ATTEMPT="1", GITHUB_SHA="c" * 40
    ).items():
        monkeypatch.setenv(name, value)

    def script(name, hits):
        return dict(
            url=(js.STATIC / name).as_uri(),
            functions=[
                dict(
                    functionName="price",
                    ranges=[dict(startOffset=4, endOffset=25, count=hits)],
                )
            ],
        )

    profile = dict(
        result=[
            script("dashboard.js", 0),
            script("dashboard.js", 1),
            script("stored.js", 1),
            script("absent.js", 1),
        ]
    )
    js.capture([profile], "node-fixture", tmp_path)
    values = js.summarize(tmp_path, {"node-fixture": 1})
    assert (
        values["loaded_files"]
        == values["observed_functions"]
        == values["covered_functions"]
        == 1
    )
    for expected in ({"node-fixture": 2}, {"node-fixture": 1, "node-missing": 1}):
        with pytest.raises(ValueError):
            js.summarize(tmp_path, expected)


def test_manual_measurement_compares_only_the_tested_commit(monkeypatch):
    measurement = load("validation_coverage")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/validation/sample")
    monkeypatch.setattr(measurement, "first_parent", lambda root, sha: "b" * 40)
    assert (
        measurement.measurement_base(".", "a" * 40, "workflow_dispatch", {}) == "b" * 40
    )
    assert (
        load("signals_context").base_sha(".", "a" * 40, "workflow_dispatch", {}) is None
    )


def test_full_rejects_skipped_or_uncollected_pdf_and_compatibility_sql(tmp_path):
    from xml.etree import ElementTree as ET

    module = load("required_evidence")
    paths = readiness_evidence(tmp_path)
    sql = paths[("storage", "2")] / "toolchain.json"
    toolchain = json.loads(sql.read_text())
    sql.write_text(json.dumps(dict(toolchain, postgres_major=15)))
    renderer = next(
        name
        for name, path in module.offline_modules().items()
        if path == module.PDF_MODULE
    )
    junit = paths[("ci-offline", None)] / (renderer + ".xml")
    suite = ET.parse(junit)
    ET.SubElement(
        suite.getroot()[0],
        "skipped",
        message="Poppler is a renderer deployment dependency",
    )
    suite.getroot().set("skipped", "1")
    suite.write(junit)
    errors, evidence = module.evaluate(tmp_path, "a" * 40, "10", "1", "owner/repo")
    assert any("SQL runtime" in e for e in errors)
    assert evidence["storage-2"]["status"] == "FAIL"
    assert evidence["ci-offline"]["status"] == "FAIL"
    collected = paths[("ci-quality", None)] / "quality/collected.txt"
    collected.write_text(
        collected.read_text().replace(
            module.PDF_CASE, module.PDF_MODULE + "::test_unrelated"
        )
    )
    errors, _ = module.evaluate(tmp_path, "a" * 40, "10", "1", "owner/repo")
    assert any("real PDF extraction" in e for e in errors)


def test_pr_preview_uses_only_verified_commits(monkeypatch):
    import pytest

    tool = load("pr_sql")
    base = "b" * 40
    monkeypatch.setattr(tool, "pr_identity", lambda: {"base": base})
    paths = {"tests/test_latest_board_sql.py", "docs/CI.md"}

    def committed(root, *args):
        assert args == ("diff", "--name-only", "--no-renames", "-z", base, "HEAD", "--")
        return paths

    monkeypatch.setattr(tool, "git_paths", committed)
    preview = tool.pr_plan()
    assert preview["comparison"] == base
    assert preview["paths"] == sorted(paths)
    assert "tests/test_latest_board_sql.py" in preview["supplemental_sql"]
    monkeypatch.setattr(tool, "pr_identity", lambda: {})
    with pytest.raises(KeyError):
        tool.pr_plan()


def test_supplemental_sql_summary_and_readiness_recheck_the_same_obligations(
    tmp_path, monkeypatch
):
    import html

    # Run 50894783403 failed PostgreSQL after green source tests and reported PASS.
    reporter = load("quality_report")
    evidence = load("required_evidence")
    root = readiness_evidence(tmp_path)[("ci-quality", None)]
    quality = root / "quality"
    package = root / "package"
    package.mkdir()
    (package / "metrics.json").write_text('{"status":"PASS","wheel_bytes":42}')
    (quality / "secret-metrics.json").write_text('{"status":"PASS","findings":0}')
    for name in ("audit.json", "uv-audit.json"):
        (quality / name).write_text('{"dependencies":[{"name":"example","vulns":[]}]}')
    outcomes = {name: {"outcome": "success"} for name in evidence.QUALITY_CHECKS}
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_RUN_ID", "10")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    text, _, failed = reporter.render(outcomes, root, expanded=True)
    assert not failed and "do not apply" in text

    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    for name in ("affected", "supplemental_sql"):
        outcomes[name] = {"outcome": "success"}
    preview = dict(comparison="b" * 40, paths=["docs/CI.md"], supplemental_sql=[])
    monkeypatch.setattr(reporter, "pr_plan", lambda: preview)
    plan = quality / "affected.json"
    metrics = quality / "metrics.json"

    separate = tmp_path / "ci-sql-10-1"

    def render(expected, *, sql_run=False):
        text, checks, failed = reporter.render(
            outcomes, root, expanded=not sql_run, supplemental=sql_run
        )
        assert failed == expected, text
        report = json.loads(metrics.read_text())
        report.update(event="pull_request", checks=checks)
        if sql_run:
            separate.mkdir(exist_ok=True)
            (separate / "metrics.json").write_text(json.dumps(report))
        else:
            metrics.write_text(json.dumps(report))
        return html.unescape(text)

    def errors():
        return evidence.evaluate(
            tmp_path,
            "a" * 40,
            "10",
            "1",
            "owner/repo",
            event="pull_request",
            pr_selection=preview,
        )[0]

    assert "scope is unknown" in render(True)
    plan.write_text(json.dumps(preview))
    assert "No supplemental SQL targets" in render(False)
    assert not errors()
    target = "tests/test_current_publication_repair.py"
    preview.update(paths=[target], supplemental_sql=[target])
    assert errors()  # A passing empty plan copied from another comparison.
    plan.write_text(json.dumps(preview))
    assert "Supplemental PR SQL" in render(False)
    assert errors()  # A successful source job cannot satisfy missing SQL.
    assert "targets.json" in render(True, sql_run=True)
    sql = root / "supplemental/extra-sql"
    sql.mkdir(parents=True)
    (sql / "targets.json").write_text(json.dumps([target]))
    (sql / "toolchain.json").write_text(
        json.dumps(
            dict(
                suite="focused-sql",
                postgres_major=16,
                qualification="primary",
                python="3.14.5",
                shard_index=1,
                shard_count=1,
            )
        )
    )
    name = "test_temporal_source_reselection_cannot_be_overwritten_by_older_estimate"
    node = f"{target}::PublicationRepairSQL::{name}"
    (sql / "junit.nodes.json").write_text(json.dumps([node]))
    collected = quality / "collected.txt"
    nodes = evidence.collected_nodes(collected) + [node]
    collected.write_text(
        "\n".join([*nodes, "", f"{len(nodes)} tests collected in 0.1s"])
    )
    case = f'<testcase classname="tests.test_current_publication_repair.PublicationRepairSQL" name="{name}">'
    xml = sql / "junit.xml"
    report = (
        '<testsuite tests="1" failures="0" errors="0" skipped="0">'
        + case
        + "</testcase></testsuite>"
    )
    xml.write_text(
        report.replace('failures="0"', 'failures="1"').replace(
            "</testcase>", "<failure/></testcase>"
        )
    )
    outcomes["supplemental_sql"]["outcome"] = "failure"
    text = render(True, sql_run=True)
    assert "Supplemental SQL results · FAIL" in text and name in text
    assert "ci-sql-10-1" in text and f"--tests {target}" in text
    xml.write_text(report)
    for status in ("failure", "cancelled", "skipped", None):
        outcomes["supplemental_sql"]["outcome"] = status
        render(True, sql_run=True)
        assert errors()
    outcomes["supplemental_sql"]["outcome"] = "success"
    render(False, sql_run=True)
    sql.rename(separate / "extra-sql")
    xml = separate / "extra-sql/junit.xml"
    assert not errors()
    retained = load("signals_context").inherited_artifact_attempts
    job = dict(
        name="Supplemental PR SQL",
        status="completed",
        conclusion="success",
        run_id=10,
        run_attempt=1,
    )
    assert retained({"jobs": [job]}, "10", "2") == {("ci-sql", None): 1}
    assert not retained({"jobs": [job | dict(conclusion="failure")]}, "10", "2")

    def retry():
        return evidence.evaluate(
            tmp_path,
            "a" * 40,
            "10",
            "2",
            "owner/repo",
            lambda *_: dict.fromkeys([*evidence.EXPECTED, ("ci-sql", None)], 1),
            event="pull_request",
            pr_selection=preview,
        )[0]

    assert not retry()
    (tmp_path / "ci-sql-10-2").mkdir()
    assert retry()  # A partial current report must override an older success.
    collected.write_text(
        "\n".join([*nodes[:-1], "", f"{len(nodes) - 1} tests collected in 0.1s"])
    )
    assert errors()
    collected.write_text(
        "\n".join([*nodes, "", f"{len(nodes)} tests collected in 0.1s"])
    )
    assert not errors()
    xml.write_text(report.replace(name, "test_wrong_case"))
    assert errors()
    xml.unlink()
    assert errors()


def test_duplicate_attempt_alias_cannot_shadow_required_report(tmp_path):
    import shutil

    paths = readiness_evidence(tmp_path)
    alias = tmp_path / "ci-quality-10-01"
    shutil.copytree(paths[("ci-quality", None)], alias)
    metrics = alias / "quality/metrics.json"
    metrics.write_text(
        json.dumps(dict(json.loads(metrics.read_text()), run_attempt="01"))
    )
    errors, _ = load("required_evidence").evaluate(
        tmp_path, "a" * 40, "10", "1", "owner/repo"
    )
    assert errors


def test_pr_sql_download_uses_planning_attempt_only_when_targets_exist(
    tmp_path, monkeypatch
):
    tool = load("pr_sql")
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    monkeypatch.setattr(tool.sys, "argv", ["pr_sql.py", "--plan"])
    monkeypatch.setattr(tool, "local_plan", lambda *_: {})
    targets = []
    monkeypatch.setattr(
        tool, "pr_plan", lambda: dict(paths=[], supplemental_sql=targets)
    )
    (tmp_path / "test-results/quality").mkdir(parents=True)
    output = tmp_path / "outputs"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_RUN_ID", "101")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    tool.main()
    assert not output.exists()
    targets.append("tests/test_latest_board_sql.py")
    tool.main()
    assert output.read_text().splitlines() == ["sql_preview=ci-quality-101-2"]


class BrowserGroupTests(unittest.TestCase):
    def test_duration_plan_keeps_every_module_including_new_inputs(self):
        tool = load("browser_groups")
        paths = ["test_dashboard_workspace.py", "test_sc04.py", "test_new.py"]
        parts = tool.groups(paths)
        self.assertEqual(parts, tool.groups(reversed(paths)))
        self.assertCountEqual(sum(parts, []), paths)
        self.assertNotIn(paths[1], parts[0])

    def test_merge_requires_disjoint_reports_and_retains_test_failure(self):
        tool = load("browser_groups")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def write(index, name):
                path = root / f"group-{index}"
                path.mkdir(exist_ok=True)
                (path / "junit.xml").write_text(
                    f'<testsuite><testcase classname="x" name="{name}"><failure/></testcase></testsuite>'
                )

            write(1, "one")
            with self.assertRaises(FileNotFoundError):
                tool.combine(root)
            write(2, "one")
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                tool.combine(root)
            write(2, "two")
            (root / "group-1/desk-paint.json").write_text("sample")
            tool.combine(root)
            self.assertEqual((root / "desk-paint.json").read_text(), "sample")
            (root / "group-2/desk-paint.json").write_text("another")
            with self.assertRaisesRegex(ValueError, "Ambiguous"):
                tool.combine(root)
            self.assertEqual(
                len(tool.ET.parse(root / "junit.xml").findall(".//failure")), 2
            )


def test_requested_coverage_must_finish_and_unrequested_coverage_must_skip():
    gate = load("gate")
    for flag in ("true", "false", "", None):
        for result in ("success", "failure", "cancelled", "skipped", None):
            needs = {k: dict(result="success") for k in gate.REQUIRED}
            needs["quality"]["outputs"] = {"measure": flag}
            needs["supplemental"] = {"result": "skipped"}
            needs["measurement"] = dict(result=result)
            assert gate.evaluate(needs)[0] == (
                (flag, result) in {("true", "success"), ("false", "skipped")}
            )


def test_pr_measurement_rejects_missing_or_mismatched_base(monkeypatch):
    import pytest

    tool = load("validation_coverage")
    selection = {"comparison": "b" * 40}
    for parent in ("b" * 40, "c" * 40, None):
        monkeypatch.setattr(tool, "first_parent", lambda *_: parent)
        if parent == "b" * 40:
            assert (
                tool.measurement_base(".", "a" * 40, "pull_request", selection)
                == parent
            )
        else:
            with pytest.raises(ValueError):
                tool.measurement_base(".", "a" * 40, "pull_request", selection)
