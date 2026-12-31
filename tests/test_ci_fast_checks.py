"""Personal beta checks select working data and deployment behavior."""

from io import BytesIO
import json
from pathlib import Path
import subprocess
from xml.etree.ElementTree import Element, SubElement, tostring
from zipfile import ZipFile

import pytest

from tests.ci_support import load

ROOT = Path(__file__).resolve().parents[1]


def selected(path):
    return load("fast_checks").plan(ROOT, [path])


def command(selection, name):
    return next(args for title, args in selection["commands"] if title == name)


def test_personal_checks_cover_exact_probability_cashflow_and_movement():
    pure = command(selected("README.md"), "portable")
    assert "tests/test_current_pregame_reference_policy.py" in pure
    assert "tests/test_pregame_valuation.py" in pure
    assert "tests/test_ev_movement.py" in pure


def test_migration_checks_fresh_schema_checkpoint_export_and_sql_health():
    sql = command(
        selected("app/storage/migrations/115_ev_first_observation_correction.sql"),
        "postgres",
    )
    assert "scripts/ci/postgres.py" in sql
    assert any(
        "both_checkpoints_share_dependencies_and_export_reproduces_offline" in arg
        for arg in sql
    )
    assert any(
        "test_http_health_checks_supported_sql_without_calculation" in arg
        for arg in sql
    )


def test_shared_sql_fixture_change_preserves_workspace_checks_and_clone_isolation():
    result = command(selected("tests/latest_board_fixture.py"), "postgres")
    for target in (
        "tests/test_current_pregame_sql.py::CurrentPregameSQL::test_http_health_checks_supported_sql_without_calculation",
        "tests/test_data_workspace_sql.py",
        "tests/test_ev_experiment_sql.py::ExperimentSQL::test_both_checkpoints_share_dependencies_and_export_reproduces_offline",
        "tests/test_ev_experiment_sql.py::ExperimentSQL::test_reference_scope_transition_preserves_old_policy_and_declared_checkpoint_requests",
        "tests/test_experiment_acquisition_sql.py",
        "tests/test_fee_mode_sql.py",
        "tests/test_fee_pricing_sql.py",
        "tests/test_market_board_sql.py",
        "tests/test_market_snapshot_arbs_sql.py",
        "tests/test_research_catalog_sql.py",
        "tests/test_sql_fixture_template.py",
    ):
        assert target in result or target.partition("::")[0] in result


def test_collection_changes_check_financial_guards_and_automatic_acquisition():
    result = selected("app/collection/experiment_acquisition.py")
    pure = command(result, "portable")
    assert "tests/test_sportsgameodds_ledger.py" in pure
    assert "tests/test_experiment_acquisition.py" in pure
    assert "tests/test_experiment_acquisition_sql.py" in command(result, "postgres")


@pytest.mark.parametrize(
    "path", ("app/collection/original_receipts.py", "tests/test_original_receipts.py")
)
def test_original_receipt_changes_check_retention(path):
    assert "tests/test_original_receipts.py" in command(selected(path), "portable")


def test_research_changes_check_immutable_inputs_and_reproducible_export():
    pure = command(selected("app/research/experiment_evidence.py"), "portable")
    assert "tests/test_ev_experiment_evidence.py" in pure
    assert "tests/test_experiment_api.py" in pure


@pytest.mark.parametrize(
    "path", ["app/collection/sgo_nhl_scoring.py", "app/research/paper_scoring.py"]
)
def test_nhl_scoring_changes_check_exact_scores_and_later_period_proof(path):
    result = selected(path)
    assert "tests/test_sgo_nhl_scoring.py" in command(result, "portable")
    assert any(
        "test_same_score_nhl_outcomes_retain_new_period_proof" in target
        for target in command(result, "postgres")
    )


@pytest.mark.parametrize(
    "path",
    (
        "app/dashboard/research_workspace_api.py",
        "app/research/workspace.py",
        "app/research/market_census.py",
        "app/storage/store.py",
        "tests/test_research_offer_export_api.py",
    ),
)
def test_dated_offer_export_changes_check_streaming_and_digest(path):
    assert "tests/test_research_offer_export_api.py" in command(
        selected(path), "portable"
    )


@pytest.mark.parametrize(
    "path",
    (
        "app/collection/activity_collector.py",
        "app/collection/current_database.py",
        "app/collection/sportsgameodds_worker.py",
        "app/storage/sportsgameodds_reference.py",
        "app/comparison/reference_scope.py",
        "app/storage/migrations/071_sportsgameodds_reference.sql",
    ),
)
def test_sgo_admission_and_reference_changes_check_both_sql_contracts(path):
    sql = command(selected(path), "postgres")
    assert "tests/test_sportsgameodds_ingress_sql.py" in sql
    assert "tests/test_sportsgameodds_reference_sql.py" in sql
    assert "tests/test_sgo_monitor_admission_sql.py" in sql


def test_worker_changes_select_the_full_portable_worker_contract():
    result = selected("app/collection/sportsgameodds_worker.py")
    assert "tests/test_sportsgameodds_worker.py" in command(result, "portable")
    assert "tests/test_pregame_cohorts_sql.py" in command(result, "postgres")


def test_prose_filenames_do_not_select_runtime_sql():
    module = load("fast_checks")
    paths = [
        "docs/engineering/mens-d1-coverage.md",
        "docs/market_census.md",
        "docs/issue_dispositions.md",
        "docs/nov23_audit.md",
        "mens_d1-follow-up.md",
    ]
    plan = module.plan(ROOT, paths)
    assert plan["paths"] == paths
    assert plan["scopes"] == []
    assert [name for name, _ in plan["commands"]] == [
        "lint",
        "workflow",
        "docs",
        "secrets",
        "portable",
    ]


def test_projection_migration_keeps_monitor_recovery_in_the_sql_plan():
    result = selected("app/storage/migrations/124_pregame_projection_recovery.sql")
    assert "tests/test_pregame_cohorts_sql.py" in command(result, "postgres")


def test_guarded_dispatch_includes_failed_application_commit_and_test_followup(
    monkeypatch,
):
    module = load("fast_checks")
    base = "77a0db899c7fbe19e63f3c3dcfae1cd18fe485df"
    failed = "c92208480a48709e7be5cf495811d8630ad4b2e7"
    followup = "c8793a5a76384f60be8c92188c4f8f68e8dcbda3"
    original = {
        "app/collection/experiment_acquisition.py",
        "app/collection/experiment_depth_stage.py",
        "app/collection/native_trading.py",
        "app/dashboard/opportunity_static/current/dashboard.js",
        "app/storage/migrations/129_experiment_depth_receipt_capacity.sql",
        "browser_tests/test_dashboard_workspace.py",
        "tests/test_experiment_depth_sql.py",
    }
    followup_path = "tests/test_catalog_admission.py"
    # Run 46107061746 failed focused checks on c9220848. The last completed
    # installation was 46092622283. Guarded dispatch 46107349422 previously
    # validated only c8793a5a's catalog fixture before deploying both commits.
    runs = [
        {"id": 46107061746, "head_sha": failed, "run_attempt": 1},
        {"id": 46092622283, "head_sha": base, "run_attempt": 1},
    ]
    receipts = {
        15247819391: dict(
            sha=failed,
            status="FAIL",
            deployed=False,
            publish_only=False,
            phases={"checks": 1},
        ),
        15241348428: dict(
            sha=base,
            status="PASS",
            deployed=True,
            publish_only=False,
            phases={"deploy": 1},
        ),
    }

    def github(path):
        if "workflows/ci.yml/runs" in path:
            assert "branch=main&status=completed" in path
            return json.dumps({"workflow_runs": runs}).encode()
        if "/runs/46107061746/artifacts" in path:
            return json.dumps(
                {
                    "total_count": 1,
                    "artifacts": [
                        {
                            "workflow_run": dict(
                                id=46107061746, head_sha=failed, head_branch="main"
                            ),
                            "id": 15247819391,
                            "name": "personal-beta-46107061746-1",
                            "expired": False,
                        }
                    ],
                }
            ).encode()
        if "/runs/46092622283/artifacts" in path:
            return json.dumps(
                {
                    "total_count": 1,
                    "artifacts": [
                        {
                            "workflow_run": dict(
                                id=46092622283, head_sha=base, head_branch="main"
                            ),
                            "id": 15241348428,
                            "name": "personal-beta-46092622283-1",
                            "expired": False,
                        }
                    ],
                }
            ).encode()
        if path.endswith("/zip"):
            artifact = int(path.split("/")[-2])
            raw = BytesIO()
            with ZipFile(raw, "w") as archive:
                archive.writestr("release/metrics.json", json.dumps(receipts[artifact]))
            return raw.getvalue()
        head = path.split("...", 1)[1].split("?", 1)[0]
        assert f"/compare/{base}..." in path
        paths = original if head == failed else original | {followup_path}
        return json.dumps(
            {
                "status": "ahead",
                "merge_base_commit": {"sha": base},
                "files": [{"filename": p, "status": "modified"} for p in sorted(paths)],
            }
        ).encode()

    monkeypatch.setattr(module, "github", github)
    first = module.release_input("dock108dev/predict", failed, "46107061746")
    second = module.release_input("dock108dev/predict", followup, "46107349422")
    assert first["base"] == second["base"] == base
    assert second["base_run"] == 46092622283 and not second["broad"]
    assert set(first["paths"]) == original
    assert set(second["paths"]) == original | {followup_path}
    plan = module.plan(ROOT, second["paths"])
    assert set(plan["browser"]) == load("lane_targets").CURRENT_MARKET_BROWSER | {
        module.DASHBOARD_PAIR_BROWSER,
        module.SYSTEM_REPLAY_BROWSER,
        "browser_tests/test_dashboard_win_target.py",
    }
    assert followup_path in command(plan, "portable")
    assert "tests/test_experiment_depth_stage.py" in command(plan, "portable")
    assert "tests/test_experiment_acquisition_sql.py" in command(plan, "postgres")
    assert "tests/test_experiment_depth_sql.py" in command(plan, "postgres")
    assert module.DASHBOARD_PAIR_SQL in command(plan, "postgres")
    assert module.HYBRID_REPLAY in command(plan, "postgres")

    # The fast push of c8793a5a also tried SSH and returned a failure. Its
    # metrics alone cannot establish pre-mutation refusal. The guarded
    # dispatch still selects the application and migration contracts.
    runs.insert(0, {"id": 46107344514, "head_sha": followup, "run_attempt": 1})
    receipts[15247968836] = dict(
        sha=followup,
        status="FAIL",
        deployed=False,
        publish_only=False,
        phases={"deploy": 1},
    )

    def attempted_prior_deploy(path):
        if "/runs/46107344514/artifacts" in path:
            return json.dumps(
                {
                    "total_count": 1,
                    "artifacts": [
                        {
                            "workflow_run": dict(
                                id=46107344514, head_sha=followup, head_branch="main"
                            ),
                            "id": 15247968836,
                            "name": "personal-beta-46107344514-1",
                            "expired": False,
                        }
                    ],
                }
            ).encode()
        return github(path)

    monkeypatch.setattr(module, "github", attempted_prior_deploy)
    ambiguous = module.release_input("dock108dev/predict", followup, "46107349422")
    assert ambiguous["broad"] and "46107344514" in ambiguous["reason"]
    plan = module.plan(ROOT, ambiguous["paths"], broad=True)
    assert "tests/test_experiment_acquisition_sql.py" in command(plan, "postgres")
    assert "tests/test_experiment_depth_sql.py" in command(plan, "postgres")
    assert "tests/test_paper_campaigns_sql.py" in command(plan, "postgres")


def test_manual_recovery_can_select_broad_checks_without_using_a_stale_receipt(
    monkeypatch,
):
    module = load("fast_checks")
    monkeypatch.setattr(module, "github", lambda path: pytest.fail(path))
    result = module.release_input(
        "dock108dev/predict", "b" * 40, "42", force_broad=True
    )
    assert result["broad"] and "Manual dispatch" in result["reason"]


@pytest.mark.parametrize(
    ("conclusion", "job_history", "total_count", "expected_broad"),
    [
        pytest.param("cancelled", "candidate_only", 1, True, id="only-candidate"),
        pytest.param(
            "cancelled", "personal_empty", 2, True, id="cancelled-deploy-placeholder"
        ),
        pytest.param(
            "cancelled", "personal_started", 2, True, id="deployment-could-have-started"
        ),
        pytest.param(
            "cancelled", "personal_unknown", 2, True, id="missing-deploy-step-evidence"
        ),
        pytest.param("cancelled", "candidate_only", 2, True, id="incomplete-listing"),
        pytest.param("cancelled", "empty", 0, True, id="empty-listing"),
        pytest.param(
            "cancelled", "rerun", 1, True, id="previous-attempt-could-have-deployed"
        ),
        pytest.param(
            "failure", "personal_empty", 2, False, id="failed-preflight-skipped-deploy"
        ),
        pytest.param(
            "failure", "personal_started", 2, True, id="skipped-deploy-lists-a-step"
        ),
        pytest.param(
            "failure", "candidate_only", 1, True, id="missing-dependent-release-job"
        ),
        pytest.param("failure", "wrong_sha", 2, True, id="wrong-job-revision"),
        pytest.param("failure", "wrong_attempt", 2, True, id="wrong-job-attempt"),
        pytest.param("failure", "wrong_run", 2, True, id="wrong-job-run"),
        pytest.param(
            "failure",
            "artifact_list_unknown",
            2,
            True,
            id="incomplete-artifact-listing",
        ),
    ],
)
def test_unsuccessful_attempt_without_receipt_needs_complete_predeploy_evidence(
    monkeypatch, conclusion, job_history, total_count, expected_broad
):
    module = load("fast_checks")
    base, failed, head = "a" * 40, "b" * 40, "c" * 40
    changed = "app/dashboard/research_api.py"
    correction = "tests/test_experiment_api.py"
    attempt = 2 if job_history == "rerun" else 1
    jobs = []
    if job_history != "empty":
        jobs.append(
            dict(
                name="Select release checks and run affected browser tests",
                status="completed",
                conclusion=conclusion,
            )
        )
    if job_history.startswith(("personal_", "wrong_", "artifact_")):
        personal = dict(
            name="Personal beta checks and deploy",
            status="completed",
            conclusion="cancelled" if conclusion == "cancelled" else "skipped",
        )
        if job_history != "personal_unknown":
            personal["steps"] = (
                [{"name": "Run ./.github/actions/personal-release"}]
                if job_history == "personal_started"
                else []
            )
        jobs.append(personal)

    def github(path):
        if "/workflows/ci.yml/runs?" in path:
            return json.dumps(
                {
                    "workflow_runs": [
                        dict(
                            id=43,
                            head_sha=failed,
                            run_attempt=attempt,
                            conclusion=conclusion,
                        ),
                        dict(id=42, head_sha=base, run_attempt=1, conclusion="success"),
                    ]
                }
            ).encode()
        if "/runs/43/artifacts?" in path:
            return (
                b'{"artifacts":[]}'
                if job_history == "artifact_list_unknown"
                else b'{"total_count":0,"artifacts":[]}'
            )
        if "/runs/43/attempts/" in path:
            assert attempt == 1 and path.split("?")[0].endswith(
                "/runs/43/attempts/1/jobs"
            )
            return json.dumps(
                dict(
                    total_count=total_count,
                    jobs=[
                        dict(
                            job,
                            id=index,
                            run_id=44 if job_history == "wrong_run" else 43,
                            run_attempt=2 if job_history == "wrong_attempt" else 1,
                            head_sha=head if job_history == "wrong_sha" else failed,
                        )
                        for index, job in enumerate(jobs, 1)
                    ],
                )
            ).encode()
        assert not expected_broad, path
        if "/runs/42/artifacts?" in path:
            return json.dumps(
                dict(
                    total_count=1,
                    artifacts=[
                        dict(
                            id=99,
                            name="personal-beta-42-1",
                            expired=False,
                            workflow_run=dict(id=42, head_sha=base, head_branch="main"),
                        )
                    ],
                )
            ).encode()
        if path.endswith("/artifacts/99/zip"):
            raw = BytesIO()
            with ZipFile(raw, "w") as archive:
                archive.writestr(
                    "release/metrics.json",
                    json.dumps(
                        dict(
                            sha=base,
                            status="PASS",
                            deployed=True,
                            publish_only=False,
                            phases={"deploy": 1},
                        )
                    ),
                )
            return raw.getvalue()
        assert f"/compare/{base}...{head}?" in path
        return json.dumps(
            dict(
                status="ahead",
                merge_base_commit={"sha": base},
                files=[
                    {"filename": name, "status": "modified"}
                    for name in (changed, correction)
                ],
            )
        ).encode()

    monkeypatch.setattr(module, "github", github)
    result = module.release_input("dock108dev/predict", head, "44")
    assert result["broad"] is expected_broad
    if expected_broad:
        assert result["base"] is None
        assert "receipt" in result["reason"]
    else:
        assert result["base"] == base and result["base_run"] == 42
        assert result["paths"] == [changed, correction]


@pytest.mark.parametrize(
    "comparison,expected",
    [
        (None, "unavailable"),
        ({"status": "diverged", "merge_base_commit": {"sha": "0" * 40}}, "outside"),
        (
            {
                "status": "ahead",
                "merge_base_commit": {"sha": "b" * 40},
                "files": [
                    dict(filename=f"docs/{i}.md", status="modified") for i in range(300)
                ],
            },
            "limit",
        ),
    ],
)
def test_release_broadens_if_the_installed_diff_is_unavailable(
    monkeypatch, comparison, expected
):
    module = load("fast_checks")
    monkeypatch.setattr(module, "installed_release", lambda *_: ("b" * 40, 42))

    def github(path):
        assert "/compare/" in path
        if comparison is None:
            raise subprocess.TimeoutExpired("gh", 10)
        return json.dumps(comparison).encode()

    monkeypatch.setattr(module, "github", github)
    result = module.release_input("dock108dev/predict", "c" * 40, "43")
    assert result["broad"] and result["base"] is None and expected in result["reason"]
    if expected == "limit":
        assert len(result["paths"]) == 300
    plan = module.plan(ROOT, result["paths"], broad=True)
    assert "tests/test_experiment_depth_stage.py" in command(plan, "portable")
    assert "tests/test_experiment_depth_sql.py" in command(plan, "postgres")
    assert "browser_tests/test_dashboard_workspace.py" in plan["browser"]


def test_no_host_acknowledgment_uses_broad_focused_checks(monkeypatch):
    module = load("fast_checks")
    monkeypatch.setattr(
        module,
        "github",
        lambda path: (
            b'{"workflow_runs":[]}'
            if "workflows/ci.yml/runs" in path
            else pytest.fail(path)
        ),
    )
    result = module.release_input("dock108dev/predict", "b" * 40, "42")
    assert result["broad"] and result["paths"] == []
    assert "No recent CI run confirmed a hosted deployment" in result["reason"]


def test_exact_audit_path_mappings_run_in_the_owning_lane():
    module = load("fast_checks")
    assert module.ASSET_ALLOWLIST in command(
        selected("app/dashboard/workspace_app.py"), "portable"
    )
    assert "tests/test_experiment_depth_stage.py" in command(
        selected("app/collection/experiment_depth_stage.py"), "portable"
    )
    assert module.NOVIG_BINDING <= set(
        command(selected("app/collection/novig_experiment_depth.py"), "portable")
    )
    assert module.HYBRID_REPLAY in command(
        selected("app/research/paper_depth.py"), "postgres"
    )
    identity = selected("app/comparison/sgo_native_binding.py")
    assert "tests/test_sgo_native_binding.py" in command(identity, "portable")
    assert {
        "tests/test_sgo_native_catalog_sql.py",
        "tests/test_native_trading_sql.py",
    } <= set(command(identity, "postgres"))
    dashboard = selected("app/dashboard/opportunity_static/current/dashboard.js")
    assert dashboard["browser"] == [
        module.DASHBOARD_PAIR_BROWSER,
        "browser_tests/test_dashboard_win_target.py",
        "browser_tests/test_dashboard_workspace.py",
        "browser_tests/test_dashboard_workspace_sql.py",
        "browser_tests/test_sgo_dashboard_delivery.py",
        module.SYSTEM_REPLAY_BROWSER,
    ]
    assert module.DASHBOARD_PAIR_SQL in command(dashboard, "postgres")
    assert selected("browser_tests/dashboard_workspace_support.py")["browser"] == [
        "browser_tests/test_dashboard_workspace.py",
        "browser_tests/test_dashboard_workspace_sql.py",
    ]


def test_receipt_audit_backend_selects_the_api_storage_and_browser():
    for path in ("app/dashboard/receipt_audit_api.py", "app/storage/receipt_audit.py"):
        plan = selected(path)
        assert {
            "tests/test_receipt_audit_api.py",
            "tests/test_data_flow_audit.py",
        } <= set(command(plan, "portable"))
        assert "tests/test_receipt_audit_sql.py" in command(plan, "postgres")
        assert "browser_tests/test_receipt_audit.py" in plan["browser"]


def test_codec_changes_select_reconstruction_and_publication_contracts():
    native = selected("app/collection/native_reconstruction.py")
    assert "tests/test_sc09_reconstruction.py" in command(native, "portable")
    projection = selected("app/storage/comparison_snapshot.py")
    assert "tests/test_l02_native_finance.py" in command(projection, "portable")
    assert (
        "tests/test_ordinary_publication_sql.py::OrdinarySQL::test_reused_root_fragments_equal_full_member_composition"
        in command(projection, "postgres")
    )


def test_native_trading_selects_dashboard_focus_in_exact_and_broadened_plans():
    module = load("fast_checks")
    target = "tests/test_dashboard_focus_sql.py"
    for plan in (
        selected("app/storage/native_trading.py"),
        selected(target),
        module.plan(ROOT, [], broad=True),
    ):
        assert target in command(plan, "postgres")
        assert target not in command(plan, "portable")


@pytest.mark.parametrize("path", sorted(load("lane_targets").CURRENT_MARKET_SOURCES))
def test_current_market_changes_cover_the_shared_read_consumers(path):
    targets = load("lane_targets")
    selection = selected(path)
    assert targets.CURRENT_MARKET_SQL <= set(command(selection, "postgres"))
    assert targets.CURRENT_MARKET_BROWSER <= set(selection["browser"])


def test_data_javascript_uses_browser_journeys_and_cross_process_replay():
    assert selected("app/dashboard/opportunity_static/current/data-market.js")[
        "browser"
    ] == [
        "browser_tests/test_data_game_snapshot.py",
        "browser_tests/test_personal_data_workspace.py",
        "browser_tests/test_system_replay.py",
    ]


@pytest.mark.parametrize(
    "path",
    [
        "requirements-browser.txt",
        "requirements-browser.in",
        ".github/actions/setup/action.yml",
    ],
)
def test_browser_dependencies_and_setup_select_chromium_smoke(path):
    assert selected(path)["browser"] == [
        "browser_tests/test_dashboard_pair.py",
        "browser_tests/test_system_replay.py",
    ]


@pytest.mark.parametrize(
    "path",
    [
        "app/collection/sportsgameodds_usage.py",
        "app/collection/current_database.py",
        "app/collection/data_runtime.py",
        "app/collection/delivery_supervisor.py",
        "app/dashboard/web_runtime.py",
        "app/dashboard/opportunity_static/current/dashboard-delivery.js",
        "app/dashboard/opportunity_static/current/market-evidence.css",
        "app/dashboard/opportunity_static/current/pregame-liquidity.js",
        "app/dashboard/opportunity_static/current/price-math.js",
        "app/dashboard/opportunity_static/current/board-elements.js",
        "app/dashboard/request_guard.py",
        "app/storage/current_rows.py",
        "app/storage/native_trading_sgo_publication.py",
        "scripts/opportunity-board",
        "deploy/compose.yml",
        "deploy/predict.Caddyfile",
        "tests/system_replay/provider.py",
    ],
)
def test_covered_changes_select_the_system_replay_case(path):
    targets = load("lane_targets")
    plan = selected(path)
    assert targets.SYSTEM_REPLAY_BROWSER in plan["browser"]
    assert targets.SYSTEM_REPLAY_CASE in targets.required_browser_targets(
        plan["browser"]
    )


def test_unrelated_documentation_skips_system_replay():
    assert selected("docs/development.md")["browser"] == []


@pytest.mark.parametrize(
    ("steps", "safe"),
    [([], True), ([{"name": "Hand off exact checked digests"}], False)],
)
@pytest.mark.parametrize("held_merge", [False, True])
def test_skipped_handoff_keeps_verified_base(monkeypatch, steps, safe, held_merge):
    module = load("fast_checks")
    run = dict(id=99, run_attempt=1, head_sha="a" * 40, conclusion="success")
    jobs = [
        ("Select release checks and run affected browser tests", "success", []),
        ("Prepare checked personal release", "success", []),
        ("Personal beta checks and deploy", "skipped", steps),
        ("Exact release image advisories", "success", []),
    ]
    if held_merge:
        jobs[:1] = [
            ("Verify PR validation or plan release checks", "success", []),
            ("Run focused release checks", "skipped", []),
            ("Validate combined main", "skipped", []),
        ]
    monkeypatch.setattr(
        module,
        "github",
        lambda _: json.dumps(
            dict(
                total_count=len(jobs),
                jobs=[
                    dict(
                        name=name,
                        id=index,
                        conclusion=status,
                        steps=job_steps,
                        status="completed",
                        run_id=99,
                        run_attempt=1,
                        head_sha=run["head_sha"],
                    )
                    for index, (name, status, job_steps) in enumerate(jobs, 1)
                ],
            )
        ).encode(),
    )
    assert module.stopped_before_release("repos/test/actions", run) is safe


def test_request_guard_routes_to_security_tests():
    assert "tests/test_dashboard_security.py" in command(
        selected("app/dashboard/request_guard.py"), "portable"
    )


def test_changed_test_files_use_correct_lanes():
    module = load("fast_checks")
    portable = "tests/test_catalog_admission.py"
    postgres = "tests/test_native_trading_sql.py"
    browser = "browser_tests/test_paper_campaign_integration.py"
    mixed = "tests/test_native_experiment_depth.py"
    plan = module.plan(ROOT, [portable, postgres, browser, mixed])
    assert portable in command(plan, "portable")
    assert mixed in command(plan, "portable")
    assert "--deselect=" + mixed + "::NativeReplacementSQL" in command(plan, "portable")
    assert postgres in command(plan, "postgres")
    assert mixed + "::NativeReplacementSQL" in command(plan, "postgres")
    assert postgres not in command(plan, "portable")
    # The changed SQL module exports native_book to the Novig fixture.
    assert set(plan["browser"]) == {
        browser,
        "browser_tests/test_dashboard_win_target.py",
        "browser_tests/test_dashboard_workspace_sql.py",
        "browser_tests/test_data_game_snapshot.py",
        "browser_tests/test_novig_paper_week.py",
        "browser_tests/test_paper_first_decision_wave.py",
        "browser_tests/test_sgo_dashboard_delivery.py",
        "browser_tests/test_system_replay.py",
    }


@pytest.mark.parametrize(
    ("source", "sql"),
    [
        ("app/research/paper_board.py", "tests/test_paper_audit_capacity_sql.py"),
        (
            "app/research/paper_audit_storage.py",
            "tests/test_paper_audit_capacity_sql.py",
        ),
        (
            "app/collection/native_trading.py",
            "tests/test_novig_independent_publication_sql.py",
        ),
        (
            "app/storage/native_trading_sgo_publication.py",
            "tests/test_novig_independent_publication_sql.py",
        ),
    ],
)
def test_dispatcher_and_quote_repairs_require_executed_postgres_contracts(source, sql):
    selection = selected(source)
    assert sql in command(selection, "postgres")
    assert sql not in command(selection, "portable")


def test_local_focused_scope_includes_new_nonignored_files(tmp_path, monkeypatch):
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True)

    monkeypatch.delenv("GITHUB_EVENT_PATH", raising=False)
    git("init", "-q")
    (tmp_path / ".gitignore").write_text(".local/\n")
    (tmp_path / "README.md").write_text("Initial\n")
    git("add", ".")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-qm",
        "Initial",
    )
    (tmp_path / "README.md").write_text("Edited\n")
    (tmp_path / "new source.py").touch()
    (tmp_path / ".local").mkdir()
    (tmp_path / ".local" / "private.json").touch()
    assert load("fast_checks").changed_paths(tmp_path) == ["README.md", "new source.py"]


def test_database_role_changes_check_sql_permissions_and_release_guards():
    result = selected("app/storage/database_roles.py")
    assert "tests/test_database_roles_sql.py" in command(result, "postgres")
    assert "tests/test_ci_fast_release.py" in command(result, "portable")


@pytest.mark.parametrize(
    "path",
    [
        "app/research/paper_ledger.py",
        "app/research/paper_result_worker.py",
        "app/dashboard/opportunity_static/current/support-result.js",
    ],
)
def test_first_decision_changes_check_postgres_and_support_journey(path):
    result = selected(path)
    assert "tests/test_paper_first_decisions.py" in command(result, "portable")
    assert "tests/test_paper_first_decision_wave_sql.py" in command(result, "postgres")
    assert "browser_tests/test_paper_first_decision_wave.py" in result["browser"]


def test_novig_week_report_changes_run_the_owner_browser_in_the_sql_lane():
    module = load("lane_targets")
    target = module.NOVIG_PAPER_BROWSER
    assert target in selected("app/research/novig_week_report.py")["browser"]
    assert target in module.SQL_BROWSER


def test_paper_connection_source_checks_settings_and_disposable_state():
    result = selected("app/dashboard/paper_connection_settings.py")
    assert "tests/test_execution_framework.py" in command(result, "portable")
    assert "tests/test_execution_framework.py::ExecutionSQL" in command(
        result, "postgres"
    )
    assert set(result["browser"]) == {
        "browser_tests/test_activity_mode_ui.py",
        "browser_tests/test_novig_paper_week.py",
    }


def test_raw_retention_and_owner_session_sources_select_owning_tests():
    raw = selected("app/storage/raw_failures.py")
    assert "tests/test_security_hardening.py" in command(raw, "portable")
    assert {
        "tests/test_sc09_bulk_sql.py",
        "tests/test_storage_maintenance_sql.py",
    } <= set(command(raw, "postgres"))
    assert "tests/test_owner_remember_cookie.py" in command(
        selected("app/dashboard/owner_session.py"), "portable"
    )


@pytest.mark.parametrize(
    ("source", "domain", "unit", "base_sql", "sql"),
    [
        (
            "app/collection/novig_v3_stream.py",
            "collection",
            {"tests/test_novig_v3_stream.py", "tests/test_novig_live_fee.py"},
            {"tests/test_experiment_acquisition_sql.py"},
            {"tests/test_novig_current_admission.py"},
        ),
        (
            "app/storage/ordinary_publication.py",
            "research",
            {"tests/test_novig_live_fee.py"},
            load("fast_checks").SQL_CORE,
            {
                "tests/test_novig_current_admission.py",
                *(
                    "tests/test_ordinary_publication_sql.py::OrdinarySQL::" + name
                    for name in (
                        "test_current_native_quote_expires_and_rotation_preserves_only_the_stored_price",
                        "test_stop_pause_reconnect_expiry_and_policy_do_not_renew_prices",
                        "test_fee_expiry_does_not_withdraw_gross_or_renew_source_clock",
                        "test_failed_successor_rolls_back_staged_components",
                    )
                ),
            },
        ),
    ],
)
def test_source_only_authority_changes_select_exact_owning_contracts(
    source, domain, unit, base_sql, sql
):
    module = load("fast_checks")
    result = selected(source)
    assert not result["browser"]
    pure = {arg for arg in command(result, "portable") if arg.startswith("tests/")}
    postgres = set(command(result, "postgres")[6:])
    assert pure == module.CORE | module.DOMAINS[domain] | unit
    assert postgres == base_sql | sql
    broad = module.plan(ROOT, [], broad=True)
    assert unit <= set(command(broad, "portable"))
    broad_sql = set(command(broad, "postgres"))
    assert all(
        target in broad_sql or target.split("::")[0] in broad_sql for target in sql
    )

    local = load("affected").plan(ROOT, [source])
    assert not local["fallback"]
    local_unit, local_sql, docs = local["commands"]
    assert docs[1:] == ["scripts/ci/docs.py"]
    assert set(local_unit[4:]) == unit
    assert set(local_sql[3:]) == sql


@pytest.mark.parametrize(
    "path",
    [
        "app/dashboard/opportunity_static/current/research-tools.js",
        "app/dashboard/opportunity_static/current/dashboard-win-target.js",
        "app/dashboard/research_api.py",
        "app/storage/native_trading_dashboard.py",
        "app/comparison/fixed_profit.py",
    ],
)
def test_win_target_source_selects_the_disposable_browser_cases(path):
    module = load("lane_targets")
    target = module.DASHBOARD_WIN_TARGET_BROWSER
    assert target in selected(path)["browser"]
    assert target in module.SQL_BROWSER


@pytest.mark.parametrize(
    "path",
    ["deploy/offsite/database.py", "deploy/offsite/main.py", "deploy/release.sh"],
)
def test_backup_source_selects_the_retention_and_job_contracts(path):
    assert load("fast_checks").OFFSITE_TESTS <= set(command(selected(path), "portable"))


def test_api_changes_check_passive_data_and_export_behavior():
    assert "tests/test_experiment_api.py" in command(
        selected("app/dashboard/experiment_api.py"), "portable"
    )
    assert "tests/test_data_workspace_client.py" in command(
        selected("app/dashboard/opportunity_static/current/data.js"), "portable"
    )
    assert "tests/test_data_workspace_sql.py" in command(
        selected("app/dashboard/data_browser.py"), "postgres"
    )


def test_deploy_changes_check_rollback_healthy_services_and_private_configuration():
    result = selected("deploy/predict.Caddyfile")
    pure = command(result, "portable")
    assert "tests/test_ci_fast_release.py" in pure
    assert "tests/test_ci_image_cleanup.py" in pure
    assert (
        "tests/test_ci_deploy.py::test_managed_bundle_rejects_writable_web_owner_state"
        in pure
    )
    assert (
        "tests/test_ci_deploy.py::test_proxy_reload_failure_restores_files_and_rolls_back_changed_web"
        in pure
    )
    assert (
        "tests/test_ci_deploy.py::test_reused_unhealthy_service_cannot_produce_success"
        in pure
    )
    assert command(result, "secrets")[1] == "scripts/ci/secret_scan.py"


def test_personal_check_selection_rejects_paths_outside_checkout():
    with pytest.raises(ValueError):
        selected("../credentials")


def test_stalled_portable_case_exits_with_identity_and_thread_dump(tmp_path, capfd):
    module = load("fast_checks")
    args = command(module.plan(ROOT, ["README.md"]), "portable")
    flags = args[: next(i for i, arg in enumerate(args) if arg.startswith("tests/"))]
    # Accelerate only the real pytest watchdog. Keep an independent outer
    # deadline so losing the watchdog cannot hang this regression itself.
    flags[flags.index("faulthandler_timeout=60")] = "faulthandler_timeout=0.25"
    case = tmp_path / "test_stall.py"
    case.write_text("import time\ndef test_blocked(): time.sleep(20)\n")
    result = subprocess.run([*flags, case.name], cwd=tmp_path, timeout=10)
    out, err = capfd.readouterr()
    assert result.returncode != 0
    assert "test_stall.py::test_blocked" in out
    assert "Timeout" in err and "in test_blocked" in err


def test_portable_process_timeout_fails_and_preserves_sibling(tmp_path, monkeypatch):
    module = load("fast_checks")
    monkeypatch.setattr(module, "PORTABLE_PROCESS_SECONDS", 0.25)
    checks, code = module.run_checks(
        [
            ("portable", [module.sys.executable, "-c", "import time; time.sleep(20)"]),
            ("clients", [module.sys.executable, "-c", "pass"]),
        ],
        root=tmp_path,
    )
    assert code != 0
    assert [check["status"] for check in checks] == ["FAIL", "PASS"]
    assert "portable exceeded 0.25 seconds" in checks[0]["error"]


def test_secret_and_fixture_checks_run_concurrently_after_lint_and_workflow(
    monkeypatch,
):
    from threading import Barrier, Lock
    from types import SimpleNamespace

    module = load("fast_checks")
    parallel = {"secrets", "portable", "postgres"}
    barrier = Barrier(len(parallel))
    lock = Lock()
    events = []
    commands = [
        (name, [name])
        for name in ("lint", "workflow", "secrets", "portable", "postgres")
    ]

    def run(args, *, cwd, timeout=None):
        (name,) = args
        with lock:
            events.append(name)
            if name in parallel:
                assert events[:2] == ["lint", "workflow"]
        if name in parallel:
            # No independent command can finish until all have dispatched.
            barrier.wait(timeout=5)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(module.subprocess, "run", run)
    checks, code = module.run_checks(commands)
    assert code == 0
    assert [row["name"] for row in checks] == [name for name, _ in commands]
    assert all(row["status"] == "PASS" and row["seconds"] >= 0 for row in checks)


def test_failed_secret_scan_waits_for_sql_and_keeps_both_reports(monkeypatch):
    from threading import Event, Thread
    from types import SimpleNamespace

    module = load("fast_checks")
    scanner_finished = Event()
    postgres_started = Event()
    release_postgres = Event()
    postgres_finished = Event()
    returned = Event()
    result = []

    def run(args, *, cwd):
        (name,) = args
        if name == "secrets":
            scanner_finished.set()
            return SimpleNamespace(returncode=7)
        postgres_started.set()
        assert release_postgres.wait(timeout=5)
        postgres_finished.set()
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(module.subprocess, "run", run)

    def execute():
        result.append(
            module.run_checks([("secrets", ["secrets"]), ("postgres", ["postgres"])])
        )
        returned.set()

    thread = Thread(target=execute)
    thread.start()
    try:
        assert scanner_finished.wait(timeout=5)
        assert postgres_started.wait(timeout=5)
        assert not returned.is_set()
    finally:
        release_postgres.set()
        thread.join(timeout=5)
    assert not thread.is_alive()
    assert postgres_finished.is_set()
    checks, code = result[0]
    assert code == 7
    assert [(row["name"], row["status"], row["returncode"]) for row in checks] == [
        ("secrets", "FAIL", 7),
        ("postgres", "PASS", 0),
    ]


def test_sql_shards_keep_all_targets_and_join_after_failure(monkeypatch, tmp_path):
    from threading import Event, Thread
    from types import SimpleNamespace

    module = load("fast_checks")
    sql = command(module.plan(ROOT, ["tests/latest_board_fixture.py"]), "postgres")
    report_index = sql.index("--report-dir") + 1
    tests_index = sql.index("--tests") + 1
    sql[report_index] = str(tmp_path / "postgres")
    targets = sql[tests_index:].copy()
    shards = module.postgres_shards(sql)
    assert len(shards) > 2
    reports = {tmp_path / "postgres" / f"shard-{i + 1}" for i in range(len(shards))}
    started, failed, release, returned = (Event() for _ in range(4))
    observed = {}
    result = []

    def run(args, *, cwd):
        report = Path(args[report_index])
        observed[report] = args[tests_index:]
        assert "--fail-fast" in args
        if report.name == "shard-1":
            failed.set()
            return SimpleNamespace(returncode=7)
        started.set()
        assert release.wait(timeout=5)
        return SimpleNamespace(returncode=0)

    def execute():
        result.append(module.run_checks([("postgres", sql)]))
        returned.set()

    monkeypatch.setattr(module.subprocess, "run", run)
    thread = Thread(target=execute)
    thread.start()
    try:
        assert failed.wait(timeout=5)
        assert started.wait(timeout=5)
        assert not returned.is_set()
    finally:
        release.set()
        thread.join(timeout=5)
    assert not thread.is_alive()
    assert set(observed) == reports
    assert all(observed.values())
    assert sorted(target for shard in observed.values() for target in shard) == sorted(
        targets
    )
    assert sql[tests_index:] == targets
    checks, code = result[0]
    assert code == 7
    assert [(row["name"], row["status"]) for row in checks] == [
        ("postgres-1", "FAIL"),
        *((f"postgres-{i + 1}", "PASS") for i in range(1, len(shards))),
    ]


@pytest.mark.parametrize("extra", [1, 92])
def test_recovery_separates_maintenance_from_acquisition(extra):
    module = load("fast_checks")
    maintenance = "tests/test_storage_maintenance_sql.py"
    acquisition = "tests/test_experiment_acquisition_sql.py::ExperimentAcquisitionSQL"
    targets = [maintenance, acquisition, *(f"other_{i}.py" for i in range(extra))]
    cmd = ["python", "postgres.py", "--report-dir", "reports", "--tests"]
    batches = [job[len(cmd) :] for job in module.postgres_shards(cmd + targets)]
    assert [batch for batch in batches if maintenance in batch] == [[maintenance]]
    assert all(batches)
    assert sorted(t for batch in batches for t in batch) == sorted(targets)


def test_recovery_keeps_the_full_latest_board_module_in_its_own_batch():
    module = load("fast_checks")
    target = "tests/test_latest_board_sql.py"
    others = [f"tests/test_other_{i}.py" for i in range(93)]
    cmd = ["python", "postgres.py", "--report-dir", "reports", "--tests"]
    batches = module.postgres_shards([*cmd, *others, target])
    assert [batch[len(cmd) :] for batch in batches if target in batch] == [[target]]
    assert sorted(t for batch in batches for t in batch[len(cmd) :]) == sorted(
        [*others, target]
    )


def test_broad_sql_recovery_queues_batches_without_starving_other_lanes(
    monkeypatch, tmp_path
):
    from threading import Event, Lock
    from types import SimpleNamespace

    module = load("fast_checks")
    sql = command(module.plan(ROOT, ["tests/latest_board_fixture.py"]), "postgres")
    sql[sql.index("--report-dir") + 1] = str(tmp_path / "postgres")
    batches = module.postgres_shards(sql)
    assert len(batches) > 2
    assert module.postgres_shards(sql) == batches
    second, browser = Event(), Event()
    lock = Lock()
    peak = active = 0

    def run(args, *, cwd):
        nonlocal peak, active
        if args == ["browser"]:
            assert second.wait(timeout=5)
            browser.set()
        else:
            with lock:
                active += 1
                peak = max(active, peak)
                if active == 2:
                    second.set()
            assert browser.wait(timeout=5)
            with lock:
                active -= 1
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(module.subprocess, "run", run)
    checks, code = module.run_checks([("postgres", sql), ("browser", ["browser"])])
    assert code == 0
    assert len(checks) == len(batches) + 1
    assert peak == 2


def test_candidate_preflight_reuses_the_exact_selected_sql_targets(
    monkeypatch, tmp_path
):
    module = load("fast_checks")
    plan = module.plan(ROOT, ["app/dashboard/research_api.py"])
    original = command(plan, "postgres").copy()
    observed = []

    def run(commands):
        observed.extend(commands)
        return [], 7

    monkeypatch.setattr(module, "run_checks", run)
    assert module.preflight_checks(plan, tmp_path, include_sql=True) == 7
    assert [name for name, _ in observed] == ["browser", "postgres"]
    for name, arguments in observed:
        assert arguments[arguments.index("--report-dir") + 1] == str(tmp_path / name)
    assert observed[0][1][-len(plan["browser"]) :] == plan["browser"]
    assert (
        observed[1][1][original.index("--tests") :]
        == original[original.index("--tests") :]
    )
    assert command(plan, "postgres") == original


def hosted_selection(module, monkeypatch, sha, paths, planned):
    comparison = dict(head=sha, paths=paths, base="a" * 40, base_run=42, broad=False)
    monkeypatch.setattr(module, "checkout_sha", lambda: sha)
    monkeypatch.setenv("RELEASE_BROWSER_VERIFIED_SHA", sha)
    monkeypatch.setenv(
        "RELEASE_SELECTION",
        json.dumps(comparison | module.release_contract(comparison, planned)),
    )


@pytest.mark.parametrize(
    "fault",
    [
        "paths",
        "empty",
        "head",
        "base",
        "broad",
        "browser",
        "portable",
        "plan_id",
        "checkout",
        "missing-proof",
    ],
)
def test_invalid_release_input_stops_before_execution(monkeypatch, fault):
    module = load("fast_checks")
    sha = "b" * 40
    paths = ["app/dashboard/opportunity_static/current/dashboard.js"]
    planned = module.plan(ROOT, paths)
    hosted_selection(module, monkeypatch, sha, paths, planned)
    monkeypatch.setenv("GITHUB_SHA", sha)
    monkeypatch.setenv("RELEASE_POSTGRES_VERIFIED_SHA", sha)
    monkeypatch.setenv("RELEASE_PORTABLE_VERIFIED_SHA", sha)
    monkeypatch.setenv("RELEASE_SYSTEM_REPLAY_VERIFIED_SHA", sha)
    decision = json.loads(module.os.environ["RELEASE_SELECTION"])
    if fault == "checkout":
        monkeypatch.setattr(module, "checkout_sha", lambda: "a" * 40)
    elif fault == "missing-proof":
        monkeypatch.delenv("RELEASE_BROWSER_VERIFIED_SHA")
    elif fault == "empty":
        decision["paths"] = []
    else:
        decision[fault] = {
            "paths": {},
            "head": "c" * 40,
            "base": None,
            "broad": "false",
            "browser": False,
            "portable": False,
            "plan_id": "f" * 64,
        }[fault]
    monkeypatch.setenv("RELEASE_SELECTION", json.dumps(decision))
    monkeypatch.setattr(
        module, "run_checks", lambda *_args, **_kwargs: pytest.fail("invalid plan ran")
    )
    with pytest.raises(ValueError):
        module.main([])


def test_release_refuses_a_postgres_preflight_from_another_revision(monkeypatch):
    module = load("fast_checks")
    sha = "b" * 40
    monkeypatch.setenv("GITHUB_SHA", sha)
    paths = ["app/research/records.py"]
    planned = module.plan(ROOT, paths)
    hosted_selection(module, monkeypatch, sha, paths, planned)
    monkeypatch.setenv("RELEASE_POSTGRES_VERIFIED_SHA", "a" * 40)
    with pytest.raises(
        ValueError, match="preflight must match the planned candidate revision"
    ):
        module.main([])


@pytest.mark.parametrize("proof", [None, "a" * 40, "b" * 40])
def test_release_requires_system_replay_for_the_exact_revision(
    monkeypatch, tmp_path, proof
):
    module = load("fast_checks")
    sha = "b" * 40
    paths = ["app/collection/sportsgameodds_usage.py"]
    planned = module.plan(ROOT, paths)
    assert module.SYSTEM_REPLAY_BROWSER in planned["browser"]
    monkeypatch.setattr(module, "plan", lambda *_args, **_kwargs: planned)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_SHA", sha)
    hosted_selection(module, monkeypatch, sha, paths, planned)
    monkeypatch.setenv("RELEASE_POSTGRES_VERIFIED_SHA", sha)
    monkeypatch.setenv("RELEASE_PORTABLE_VERIFIED_SHA", sha)
    monkeypatch.delenv("RELEASE_SYSTEM_REPLAY_VERIFIED_SHA", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    observed = []

    def run(commands, *, root):
        observed.extend(name for name, _ in commands)
        return [], 0

    monkeypatch.setattr(module, "run_checks", run)
    if proof:
        monkeypatch.setenv("RELEASE_SYSTEM_REPLAY_VERIFIED_SHA", proof)
    if proof != sha:
        with pytest.raises(ValueError, match="(?i)system replay.*preflight"):
            module.main([])
        assert not observed
    else:
        assert module.main([]) == 0
        assert observed == ["lint", "workflow", "docs", "secrets"]


@pytest.mark.parametrize(
    "fault,diagnostic",
    [
        (None, None),
        ("missing-junit", "junit.xml"),
        ("missing-case", "No executed required cases"),
        ("skipped", "Required case skipped"),
        ("failed", "failed or no executed cases"),
        ("missing-report", "system-replay.json"),
        ("wrong-revision", "candidate revision"),
    ],
)
def test_system_replay_preflight_requires_exact_case_and_report(
    tmp_path, fault, diagnostic
):
    module = load("fast_checks")
    sha = "a" * 40
    target = module.SYSTEM_REPLAY_BROWSER
    (tmp_path / "targets.json").write_text(json.dumps([target]))
    suite = Element("testsuite", errors="0")
    classname = "browser_tests.test_system_replay"
    SubElement(suite, "testcase", classname=classname, name="test_another_case")
    if fault != "missing-case":
        case = SubElement(
            suite,
            "testcase",
            classname=classname,
            name="test_sgo_source_to_screen",
            time="1.25",
        )
        if fault == "skipped":
            SubElement(case, "skipped")
        elif fault == "failed":
            SubElement(case, "failure")
    suite.set("tests", str(len(suite)))
    suite.set("failures", str(int(fault == "failed")))
    suite.set("skipped", str(int(fault == "skipped")))
    (tmp_path / "junit.nodes.json").write_text(
        json.dumps([target + "::" + case.get("name") for case in suite])
    )
    if fault != "missing-junit":
        (tmp_path / "junit.xml").write_bytes(tostring(suite))
    if fault != "missing-report":
        (tmp_path / "system-replay.json").write_text(
            json.dumps(
                dict(
                    schema="system-replay-1",
                    status="PASS",
                    revision="b" * 40 if fault == "wrong-revision" else sha,
                )
            )
        )
    (result,) = module.preflight_evidence(
        [("browser", ["--report-dir", str(tmp_path), "--tests", target])],
        {},
        tested_sha=sha,
    )
    if diagnostic:
        assert result["status"] == "FAIL"
        assert diagnostic in result["error"]
    else:
        assert result["status"] == "PASS"
        assert result["system_replay"]["seconds"] == 1.25
        assert result["system_replay"]["revision"] == sha


def test_candidate_preflight_keeps_the_exact_portable_suite_without_browser_or_sql(
    monkeypatch, tmp_path
):
    module = load("fast_checks")
    portable = [
        module.sys.executable,
        "-m",
        "pytest",
        "--maxfail=1",
        "tests/test_owner_remember_cookie.py",
    ]
    selection = dict(browser=[], commands=[("portable", portable)])
    observed = []

    def run(commands):
        observed.extend(commands)
        return [], 5

    monkeypatch.setattr(module, "run_checks", run)
    assert (
        module.preflight_checks(
            selection, tmp_path, include_sql=True, include_portable=True
        )
        == 5
    )
    assert observed == [
        (
            "portable",
            [
                *portable,
                "-p",
                "scripts.ci.selected_nodes",
                "--junitxml",
                str(tmp_path / "portable.xml"),
            ],
        )
    ]


@pytest.mark.parametrize(
    "fault,message",
    [
        (None, None),
        ("missing", "portable.xml"),
        ("malformed", "JUnit"),
        ("empty", "zero test cases"),
        ("all-skipped", "no executed cases"),
        ("required-skip", "Required case skipped"),
        ("wrong-optional-reason", "Required case skipped"),
        ("missing-target", "No executed required cases"),
        ("missing-shard", "shard-2"),
        ("subprocess", None),
    ],
)
def test_candidate_preflight_requires_complete_executed_case_evidence(
    monkeypatch, tmp_path, fault, message
):
    from types import SimpleNamespace

    module = load("fast_checks")
    selected = dict(
        browser=["browser_tests/test_desk_navigation.py"],
        commands=[
            ("portable", ["python", "-m", "pytest", "tests/test_portable.py"]),
            (
                "postgres",
                [
                    "python",
                    "scripts/ci/postgres.py",
                    "--report-dir",
                    "ignored",
                    "--tests",
                    *(f"tests/test_postgres_{index}.py" for index in range(8)),
                ],
            ),
        ],
    )

    def run(args, *, cwd, timeout=None):
        if "--junitxml" in args:
            report = Path(args[-1])
            report.with_suffix(".nodes.json").write_text(
                json.dumps(["tests/test_portable.py::test_ok"])
            )
            if fault == "missing":
                return SimpleNamespace(returncode=0)
            if fault == "subprocess":
                return SimpleNamespace(returncode=7)
            targets = ["tests/test_portable.py"]
        else:
            directory = Path(args[args.index("--report-dir") + 1])
            if fault == "missing-shard" and directory.name == "shard-2":
                return SimpleNamespace(returncode=0)
            directory.mkdir(parents=True)
            targets = args[args.index("--tests") + 1 :]
            (directory / "targets.json").write_text(json.dumps(targets))
            report = directory / "junit.xml"
        suite = Element("testsuite", errors="0", failures="0")
        if fault == "malformed" and report.name == "portable.xml":
            report.write_text("<invalid/>")
            return SimpleNamespace(returncode=0)
        if fault == "empty" and report.name == "portable.xml":
            targets = []
        if fault == "missing-target" and report.parent.name == "shard-2":
            targets = targets[1:]
        for target in targets:
            classname = target.removesuffix(".py").replace("/", ".")
            case = SubElement(suite, "testcase", classname=classname, name="test_ok")
            if target == "tests/test_portable.py" and fault == "all-skipped":
                SubElement(case, "skipped", message="socket missing")
            if fault == "required-skip" and target == "tests/test_portable.py":
                case = SubElement(
                    suite, "testcase", classname=classname, name="test_required"
                )
                SubElement(case, "skipped", message="socket missing")
            if target == "browser_tests/test_desk_navigation.py":
                case = SubElement(
                    suite,
                    "testcase",
                    classname=classname,
                    name="test_phone_comparison_return[webkit]",
                )
                SubElement(
                    case,
                    "skipped",
                    message=(
                        "Unexpected crash suppression"
                        if fault == "wrong-optional-reason"
                        else "Install the optional WebKit browser to exercise Safari navigation locally"
                    ),
                )
        suite.set("tests", str(len(suite)))
        suite.set("skipped", str(len(suite.findall("testcase/skipped"))))
        report.with_suffix(".nodes.json").write_text(
            json.dumps(
                [
                    item.get("classname").replace(".", "/") + ".py::" + item.get("name")
                    for item in suite
                ]
                or ["tests/test_portable.py::test_ok"]
            )
        )
        report.write_bytes(tostring(suite))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(module.subprocess, "run", run)
    code = module.preflight_checks(
        selected, tmp_path, include_sql=True, include_portable=True
    )
    assert code == (0 if not fault else 7 if fault == "subprocess" else 1)
    metrics = json.loads((tmp_path / "metrics.json").read_text())
    assert metrics["overall"] == ("PASS" if not fault else "FAIL")
    if message:
        assert any(message in row.get("error", "") for row in metrics["evidence"])
    if not fault:
        assert {row["name"] for row in metrics["evidence"]} == {
            "portable",
            "browser",
            "postgres-1",
            "postgres-2",
        }
        assert metrics["evidence"][0]["tests"]["skipped"] == 1


@pytest.mark.parametrize(
    "missing_lane,variable",
    [
        ("Portable", "RELEASE_PORTABLE_VERIFIED_SHA"),
        ("PostgreSQL", "RELEASE_POSTGRES_VERIFIED_SHA"),
    ],
)
@pytest.mark.parametrize("proof", [None, "a" * 40, "b" * 40])
def test_hosted_release_requires_its_exact_preflight(
    monkeypatch, tmp_path, proof, missing_lane, variable
):
    module = load("fast_checks")
    sha = "b" * 40
    paths = ["app/research/records.py"]
    planned = module.plan(ROOT, paths)
    assert command(planned, "portable")
    monkeypatch.setattr(module, "plan", lambda *_args, **_options: planned)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_SHA", sha)
    hosted_selection(module, monkeypatch, sha, paths, planned)
    monkeypatch.setenv("RELEASE_POSTGRES_VERIFIED_SHA", sha)
    monkeypatch.setenv("RELEASE_PORTABLE_VERIFIED_SHA", sha)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    if proof is None:
        monkeypatch.delenv(variable)
    else:
        monkeypatch.setenv(variable, proof)
    observed = []

    def run(commands, *, root):
        observed.extend(name for name, _ in commands)
        return [], 0

    monkeypatch.setattr(module, "run_checks", run)
    if proof != sha:
        with pytest.raises(ValueError, match=f"(?i){missing_lane}.*preflight"):
            module.main([])
        assert not observed
    else:
        assert module.main([]) == 0
        assert observed == ["lint", "workflow", "docs", "secrets"]


def test_baseline_failure_refuses_validation_dispatch(monkeypatch):
    from types import SimpleNamespace

    module = load("fast_checks")
    ran = []

    def run(args, *, cwd):
        ran.append(args[0])
        return SimpleNamespace(returncode=3 if args[0] == "workflow" else 0)

    monkeypatch.setattr(module.subprocess, "run", run)
    checks, code = module.run_checks(
        [
            (name, [name])
            for name in ("lint", "workflow", "secrets", "portable", "postgres")
        ]
    )
    assert code == 3
    assert ran == ["lint", "workflow"]
    assert checks[-1]["status"] == "FAIL"


def test_subprocess_launch_failure_is_recorded_and_sibling_is_joined(monkeypatch):
    from types import SimpleNamespace

    module = load("fast_checks")
    ran = []

    def run(args, *, cwd, timeout=None):
        ran.append(args[0])
        if args[0] == "portable":
            raise OSError("fixture could not start validation")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(module.subprocess, "run", run)
    checks, code = module.run_checks(
        [("portable", ["portable"]), ("postgres", ["postgres"])]
    )
    assert code == 1
    assert set(ran) == {"portable", "postgres"}
    assert checks[0]["status"] == "FAIL"
    assert checks[0]["error"] == "fixture could not start validation"
    assert checks[1]["status"] == "PASS"


@pytest.mark.parametrize(
    "source, additions",
    [
        (
            "app/storage/native_trading_dashboard.py",
            ["native_trading_eligibility.py", "native_trading_projection.py"],
        ),
        (
            "app/dashboard/opportunity_static/current/dashboard.js",
            ["dashboard-eligibility.js", "dashboard-page.js"],
        ),
    ],
)
def test_dashboard_extractions_retain_read_and_delivery_checks(source, additions):
    affected = load("affected")
    original = selected(source)
    local = affected.plan(ROOT, [source])
    for name in additions:
        path = str(Path(source).with_name(name))
        release = selected(path)
        assert set(original["browser"]) <= set(release["browser"])
        for lane in ("portable", "postgres"):
            assert set(command(original, lane)) <= set(command(release, lane))
        plan = affected.plan(ROOT, [path])
        assert not plan["fallback"]
        assert {
            arg
            for args in local["commands"]
            for arg in args
            if arg.startswith(("tests/", "browser_tests/"))
        } <= {
            arg
            for args in plan["commands"]
            for arg in args
            if arg.startswith(("tests/", "browser_tests/"))
        }


def test_skipped_combined_main_before_handoff(monkeypatch):
    # Observed in 51864909848. The next candidate needs the preceding receipt.
    module = load("fast_checks")
    run = dict(id=51864909848, run_attempt=1, head_sha="a" * 40, conclusion="failure")
    jobs = [
        dict(
            id=i,
            run_id=run["id"],
            run_attempt=1,
            head_sha=run["head_sha"],
            name=name,
            status="completed",
            conclusion="failure" if i == 1 else "skipped",
            steps=[{"name": "Preflight"}] if i == 1 else [],
        )
        for i, name in enumerate(
            [
                "Verify PR validation or run focused release checks",
                "Validate combined main",
                "Prepare checked personal release",
                "Exact release image advisories",
                "Personal beta checks and deploy",
            ],
            1,
        )
    ]
    monkeypatch.setattr(
        module, "github", lambda _: json.dumps(dict(total_count=len(jobs), jobs=jobs))
    )
    assert module.stopped_before_release("repos/test/actions", run)
    jobs[-1]["steps"] = [{"name": "Hand off exact checked digests"}]
    assert not module.stopped_before_release("repos/test/actions", run)


def test_unknown_history_preserves_client_consumers_and_supplemental_sql():
    module = load("fast_checks")
    plan = module.plan(ROOT, [], broad=True)
    assert "tests/test_admin_workspace_client.py" in command(plan, "portable")
    lanes = load("lane_targets")
    assert set(lanes.DA_SEPARATION_SQL) - set(lanes.REGISTERED_SQL) <= set(
        command(plan, "postgres")
    )


@pytest.mark.parametrize(
    "historical,parallel", [(True, False), (False, False), (False, True)]
)
def test_expanded_combined_inventory_requires_complete_unique_identity(
    monkeypatch, historical, parallel
):
    tool = load("fast_checks")
    run = dict(id=100, run_attempt=1, head_sha="a" * 40, conclusion="success")
    children = [
        "Source, security and package",
        "Ordinary browser journey",
        "Offline checks",
        "CI readiness" if historical else "Validation result",
        "Combined application coverage",
        "PostgreSQL storage / Storage result",
        *(f"Offline part ({n})" for n in range(1, 13)),
        *(f"PostgreSQL storage / SQL migrations and boards ({n})" for n in range(1, 5)),
    ]
    if historical:
        children.extend(
            [
                "Optional disposable deployment rehearsal",
                "Optional source-to-screen performance baseline",
            ]
        )
    names = [
        "Verify PR validation or run focused release checks",
        "Prepare checked personal release",
        "Exact release image advisories",
        *(f"Validate combined main / {child}" for child in children),
        "Personal beta checks and deploy",
    ]
    if parallel:
        names[:1] = [
            "Verify PR validation or plan release checks",
            "Run focused release checks",
        ]
    jobs = [
        dict(
            id=i,
            run_id=100,
            run_attempt=1,
            status="completed",
            head_sha=run["head_sha"],
            name=name,
            conclusion="skipped" if i == len(names) else "success",
            steps=[],
        )
        for i, name in enumerate(names, 1)
    ]
    listing = dict(total_count=len(jobs), jobs=jobs)
    monkeypatch.setattr(tool, "github", lambda _: json.dumps(listing))
    assert tool.stopped_before_release("repos/test/actions", run)
    if parallel:
        extra = jobs[-1] | dict(
            id=len(jobs) + 1, name="Validate combined main / Supplemental PR SQL"
        )
        listing.update(jobs=[*jobs, extra], total_count=len(jobs) + 1)
        assert tool.stopped_before_release("repos/test/actions", run)
        extra["conclusion"] = "success"
        assert not tool.stopped_before_release("repos/test/actions", run)
        listing.update(jobs=jobs, total_count=len(jobs))
    for defect in [
        dict(id=1),
        dict(name=names[1]),
        dict(name="Unknown"),
        dict(status="queued"),
        dict(head_sha="b" * 40),
        dict(run_attempt=2),
        dict(run_id=101),
    ]:
        listing["jobs"] = [*jobs[:4], jobs[4] | defect, *jobs[5:]]
        assert not tool.stopped_before_release("repos/test/actions", run)
    for missing in [0, 1, 4, -1]:
        listing["jobs"] = jobs.copy()
        listing["jobs"].pop(missing)
        listing["total_count"] = len(jobs) - 1
        assert not tool.stopped_before_release("repos/test/actions", run)


def test_modern_installation_requires_bound_artifact_and_ordered_receipt(monkeypatch):
    tool = load("fast_checks")
    run = dict(id=43, head_sha="a" * 40, run_attempt=1)
    owner = dict(id=43, head_sha=run["head_sha"], head_branch="main")
    artifact = dict(id=10, name="personal-beta-43-1", expired=False, workflow_run=owner)
    images = [
        dict(role=name, digest="ghcr.io/dock108dev/predict@sha256:" + str(i) * 64)
        for i, name in enumerate(["web", "collector", "archive"])
    ]
    receipt = dict(
        sha=run["head_sha"],
        run_id="43",
        run_attempt="1",
        mode="deploy",
        status="PASS",
        deployed=True,
        publish_only=False,
        handoff_uncertain=False,
        images=images,
        receipt=" ".join(
            [
                "PREDICT_RELEASE_DEPLOYED",
                run["head_sha"],
                *(image["digest"] for image in images),
            ]
        ),
    )
    listing = dict(total_count=1, artifacts=[artifact])

    def github(path):
        if "/workflows/" in path:
            return json.dumps(dict(workflow_runs=[run]))
        if path.endswith("/zip"):
            data = BytesIO()
            with ZipFile(data, "w") as archive:
                archive.writestr("release/metrics.json", json.dumps(receipt))
            return data.getvalue()
        return json.dumps(listing)

    monkeypatch.setattr(tool, "github", github)
    assert tool.installed_release("dock108dev/predict", "44") == (run["head_sha"], 43)
    for obj, field, value in [
        (receipt, "run_id", "42"),
        (receipt, "run_attempt", "2"),
        (receipt, "handoff_uncertain", True),
        (receipt, "images", images[::-1]),
        (receipt, "receipt", "unbound"),
        (owner, "id", 42),
        (owner, "head_sha", "b" * 40),
        (listing, "total_count", 2),
    ]:
        with monkeypatch.context() as m:
            m.setitem(obj, field, value)
            with pytest.raises(ValueError):
                tool.installed_release("dock108dev/predict", "44")


def test_confirmed_schema_refusal_preserves_prior_schema_only(monkeypatch):
    tool = load("fast_checks")
    prior, refused = "a" * 40, "b" * 40
    runs = [
        dict(id=i, head_sha=sha, run_attempt=1)
        for i, sha in [(43, refused), (42, prior)]
    ]
    refusal = dict(
        sha=refused,
        run_id="43",
        run_attempt="1",
        mode="deploy",
        status="FAIL",
        schema_maintenance=False,
        publish_only=False,
        deployed=False,
        failed_stage="deploy",
        phases={"deploy": 13},
        handoff_uncertain=False,
        maintenance_required=True,
        refusal="schema_pending",
        reason="schema_pending",
    )
    images = [
        dict(role=name, digest="ghcr.io/dock108dev/predict@sha256:" + str(i) * 64)
        for i, name in enumerate(["web", "collector", "archive"])
    ]
    installed = dict(
        sha=prior,
        run_id="42",
        run_attempt="1",
        mode="maintenance",
        status="PASS",
        deployed=True,
        publish_only=False,
        handoff_uncertain=False,
        images=images,
        receipt=" ".join(
            ["PREDICT_RELEASE_DEPLOYED", prior, *(i["digest"] for i in images)]
        ),
    )
    expired = False

    def github(path):
        if "/workflows/" in path:
            return json.dumps(dict(workflow_runs=runs))
        if path.endswith("/zip"):
            data = BytesIO()
            with ZipFile(data, "w") as archive:
                metrics = refusal if path.endswith("/43/zip") else installed
                archive.writestr("release/metrics.json", json.dumps(metrics))
            return data.getvalue()
        run = next(row for row in runs if f"/runs/{row['id']}/" in path)
        artifact = dict(
            id=run["id"],
            name=f"personal-beta-{run['id']}-1",
            expired=expired and run["id"] == 42,
            workflow_run=dict(run, head_branch="main"),
        )
        return json.dumps(dict(total_count=1, artifacts=[artifact]))

    monkeypatch.setattr(tool, "github", github)
    args = ("dock108dev/predict", "44")
    assert tool.installed_release(*args, for_schema=True) == (prior, 42)
    with monkeypatch.context() as m:
        m.setitem(installed, "refusal", "schema_pending")
        with pytest.raises(ValueError, match="Conflicting"):
            tool.installed_release(*args, for_schema=True)
    with pytest.raises(ValueError, match="attempted a deployment"):
        tool.installed_release(*args)
    for field, value in [
        ("handoff_uncertain", True),
        ("refusal", "schema_unverified"),
        ("mode", "maintenance"),
        ("maintenance_required", False),
        ("receipt", "conflicting"),
        ("run_id", "42"),
    ]:
        with monkeypatch.context() as m:
            m.setitem(refusal, field, value)
            with pytest.raises(ValueError):
                tool.installed_release(*args, for_schema=True)

    expired = True
    with pytest.raises(ValueError, match="no usable deployment receipt"):
        tool.installed_release(*args, for_schema=True)


def test_schema_gate_tracks_installed_history_through_maintenance(
    tmp_path, monkeypatch
):
    tool = load("release_schema")
    base, merge, followup = "a" * 40, "b" * 40, "c" * 40
    first = dict(
        path="app/storage/migrations/172_previous.sql", mode="100644", sha="1" * 40
    )
    added = dict(
        path="app/storage/migrations/173_delivery_context.sql",
        mode="100644",
        sha="2" * 40,
    )
    tree = dict(tree=[first], truncated=False)
    candidate = [first, added]
    installed = base
    output = tmp_path / "output"
    summary = tmp_path / "summary"
    for name, value in dict(
        GITHUB_REPOSITORY="dock108dev/predict",
        GITHUB_RUN_ID="44",
        GITHUB_OUTPUT=str(output),
        GITHUB_STEP_SUMMARY=str(summary),
    ).items():
        monkeypatch.setenv(name, value)

    def github(path):
        assert path == f"repos/dock108dev/predict/git/trees/{installed}?recursive=1"
        return json.dumps(tree)

    def ls_tree(command, **kwargs):
        assert command == [
            "git",
            "ls-tree",
            "-rz",
            head,
            "--",
            "app/storage/migrations/",
        ]
        return "".join(f"{e['mode']} blob {e['sha']}\t{e['path']}\0" for e in candidate)

    monkeypatch.setattr(tool, "checkout_sha", lambda: head)
    monkeypatch.setattr(
        tool, "installed_release", lambda *a, for_schema: (installed, 42)
    )
    monkeypatch.setattr(tool, "github", github)
    monkeypatch.setattr(tool.subprocess, "check_output", ls_tree)
    # The next push has the same migrations as its parent, but not the install.
    for head in (merge, followup):
        monkeypatch.setenv("GITHUB_SHA", head)
        output.write_text("")
        tool.main()
        assert output.read_text() == "schema=pending\n"
        assert "173_delivery_context.sql" in summary.read_text()
        assert "mode=maintenance" in summary.read_text()

    installed = merge
    tree["tree"].append(added)
    output.write_text("")
    tool.main()
    assert output.read_text() == "schema=current\n"

    for defect in [
        dict(truncated=True),
        dict(tree=[]),
        dict(tree=[first, added, added]),
        dict(tree=[first, added | {"sha": "3" * 40}]),
        dict(tree=[first, added | {"path": "app/storage/migrations/173_renamed.sql"}]),
        dict(
            tree=[
                first,
                added,
                added | {"path": "app/storage/migrations/174_removed.sql"},
            ]
        ),
    ]:
        output.write_text("")
        with monkeypatch.context() as m:
            for key, value in defect.items():
                m.setitem(tree, key, value)
            with pytest.raises(SystemExit, match="Cannot verify"):
                tool.main()
            assert not output.read_text()
            assert "Schema unverified" in summary.read_text()
