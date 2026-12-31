"""Personal beta data, calculation, checkpoint and deployment checks."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from io import BytesIO
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from selection import (
    client_consumers,
    client_input,
    CLIENT_WRAPPERS,
    is_test_module,
    helper_consumers,
    mixed_nodes,
    portable_exclusions,
    portable_suites,
    sql_module,
    TEST_ROOTS,
)
from lane_targets import (
    system_replay_support_path,
    CURRENT_MARKET_SOURCES,
    CURRENT_MARKET_SQL,
    DASHBOARD_FOCUS_SQL,
    DASHBOARD_PAIR_BROWSER,
    DASHBOARD_PAGE_SOURCES,
    DASHBOARD_WORKSPACE_JOURNEYS,
    DATA_BROWSER,
    NATIVE_REPLACEMENT_SQL,
    PAPER_FIRST_DECISION_BROWSER,
    PAPER_FIRST_DECISION_SQL,
    RECEIPT_AUDIT_SQL,
    SGO_DASHBOARD_DELIVERY_SQL,
    SGO_EXPERIMENT_SQL,
    SGO_MONITOR_SQL,
    SYSTEM_REPLAY_BROWSER,
    SYSTEM_REPLAY_CASE,
    DATABASE_REHEARSALS,
    DA_SEPARATION_SQL,
    REGISTERED_SQL,
    backend_targets,
    native_dashboard_path,
    required_browser_targets,
    workspace_browser,
)
from reporting import behavior_table, safe
from clients import inventory, validate_results
from required_evidence import system_replay_evidence, verify_selected_report

ROOT = Path(__file__).resolve().parents[2]
CORE = {
    "tests/test_acquisition_membership.py",
    "tests/test_current_pregame_reference_policy.py",
    "tests/test_pregame_valuation.py",
    "tests/test_pregame_arbs.py",
    "tests/test_ev_movement.py",
    "tests/test_research_probability.py",
    "tests/test_current_storage_policy.py",
    "tests/test_market_snapshot_presentation.py",
}
SQL_CORE = {
    "tests/test_ev_experiment_sql.py::ExperimentSQL::test_both_checkpoints_share_dependencies_and_export_reproduces_offline",
    "tests/test_current_pregame_sql.py::CurrentPregameSQL::test_http_health_checks_supported_sql_without_calculation",
}
SQL_WORKSPACE = SQL_CORE | {
    RECEIPT_AUDIT_SQL,
    "tests/test_data_workspace_sql.py",
    "tests/test_ev_experiment_sql.py::ExperimentSQL::test_reference_scope_transition_preserves_old_policy_and_declared_checkpoint_requests",
    SGO_EXPERIMENT_SQL,
    "tests/test_fee_mode_sql.py",
    "tests/test_fee_pricing_sql.py",
    "tests/test_market_board_sql.py",
    "tests/test_market_snapshot_arbs_sql.py",
    "tests/test_research_catalog_sql.py",
}
SQL_SGO = {
    SGO_DASHBOARD_DELIVERY_SQL,
    "tests/test_sgo_last_seen_sql.py",
    SGO_MONITOR_SQL,
    "tests/test_sportsgameodds_ingress_sql.py",
    "tests/test_sportsgameodds_reference_sql.py",
}
SQL_DATABASE_ROLES = "tests/test_database_roles_sql.py"
PAPER_FIRST_DECISION_UNIT = "tests/test_paper_first_decisions.py"
OFFSITE_TESTS = {
    "tests/test_predict_offsite_database.py",
    "tests/test_predict_offsite_job.py",
    "tests/test_predict_offsite_odds.py",
    "tests/test_predict_r2_transport.py",
}
SQL_MONITOR = "tests/test_pregame_cohorts_sql.py"
OFFER_EXPORT = "tests/test_research_offer_export_api.py"
ASSET_ALLOWLIST = "tests/test_ev09_asset_delivery.py::Assets::test_workspace_asset_route_serves_only_registered_files"
DEPTH_SPOOL = "tests/test_experiment_depth_stage.py"
NOVIG_BINDING = {
    "tests/test_native_trading.py::test_novig_detail_publishes_before_later_reads_and_catalog_backlog",
    "tests/test_novig_experiment_depth.py",
    "tests/test_native_trading.py::test_novig_native_discovery_binds_both_roles_and_enumerates_unrepresented_lines",
    "tests/test_native_trading.py::test_five_minute_difference_needs_both_roles_and_exact_event_link_and_keeps_paper_clock",
}
HYBRID_REPLAY = "tests/test_paper_campaigns_sql.py::CampaignSQL::test_all_sports_replays_original_books_then_collects_at_the_future_cutoff"
DASHBOARD_PAIR_SQL = "tests/test_dashboard_pair_sql.py"
BASELINE_BROWSER = (
    {
        DASHBOARD_PAIR_BROWSER,
        SYSTEM_REPLAY_BROWSER,
        "browser_tests/test_experiment_workspace.py",
        "browser_tests/test_paper_campaign_integration.py",
    }
    | DATA_BROWSER
    | DASHBOARD_WORKSPACE_JOURNEYS
)
DOMAINS = {
    "collection": {
        "tests/test_sportsgameodds_adapter.py",
        "tests/test_sportsgameodds_ledger.py",
        "tests/test_activity_mode.py",
        "tests/test_discovery_checkpoint_policy.py",
        "tests/test_experiment_acquisition.py",
    },
    "research": {
        "tests/test_paper_experiments.py",
        "tests/test_ev_experiment_evidence.py",
        "tests/test_experiment_api.py",
    },
    "fees": {
        "tests/test_fee_pricing.py",
        "tests/test_fee_mode.py",
        "tests/test_fee_mode_experiments.py",
        "tests/test_fees.py",
        "tests/test_comparison_cashflows.py",
    },
    "dashboard": {
        "tests/test_paper_experiments.py",
        "tests/test_experiment_api.py",
        "tests/test_data_workspace_client.py",
        "tests/test_prepared_views.py",
        "tests/test_catalog_admission.py",
        "tests/test_workspace_fee_mode_api.py",
        "tests/test_workspace_capture_client.py",
        "tests/test_workspace_sessions.py",
        "tests/test_workspace_settings_accounting.py",
        "tests/test_market_workspace_client.py",
    },
    "deploy": {
        "tests/test_owner_remember_cookie.py",
        "tests/test_ci_image_cleanup.py",
        "tests/test_ci_fast_release.py",
        "tests/test_ci_image_advisories.py",
        "tests/test_ci_fast_checks.py",
        "tests/test_ci_deploy.py::test_failed_web_rolls_back_web_only",
        "tests/test_ci_deploy.py::test_forward_migration_backs_up_and_releases_together",
        "tests/test_ci_deploy.py::test_fast_release_refuses_pending_schema_before_touching_services",
        "tests/test_ci_deploy.py::test_fast_release_of_unchanged_schema_uses_no_backup",
        "tests/test_ci_deploy.py::test_wrong_image_label_fails_before_compose",
        "tests/test_ci_deploy.py::test_managed_bundle_refuses_a_different_owner_database_before_rollout",
        "tests/test_ci_deploy.py::test_managed_bundle_rejects_writable_web_owner_state",
        "tests/test_ci_deploy.py::test_success_installs_managed_configuration_after_all_service_health",
        "tests/test_ci_deploy.py::test_proxy_reload_failure_restores_files_and_rolls_back_changed_web",
        "tests/test_ci_deploy.py::test_archive_health_failure_is_a_failed_release_even_after_rollback",
        "tests/test_ci_deploy.py::test_reused_unhealthy_service_cannot_produce_success",
    },
}


def plan(root, paths, *, broad=False):
    pure, sql, scopes, notes = set(CORE), set(), set(), []
    browser = set()
    policy = json.loads((root / "scripts/ci/python-policy.json").read_text())
    contracted_portable = {
        test for tests in portable_suites(root).values() for test in tests
    } | set(policy["quality"])
    archived = policy["deferred"] | policy.get("sql", {})
    # A missing base runs each focused application selector. The historical Full
    # suite remains separately registered with its own execution contract.
    consumers, uncertainties = helper_consumers(root, paths)
    # Unknown deployment history or an unresolved fixture can hide extra
    # SQL cases. A known CI deletion expands application rules only.
    unknown_sql = (
        broad
        or bool(uncertainties)
        or any(p.startswith(TEST_ROOTS) and not (root / p).is_file() for p in paths)
    )
    inputs = set(paths) | consumers
    for path in paths:
        candidate = Path(path)
        if candidate.is_absolute() or ".." in candidate.parts or not path:
            raise ValueError("Changed paths must remain inside the checkout")
        if path.startswith("docs/") or (
            len(candidate.parts) == 1 and candidate.suffix == ".md"
        ):
            continue
        if not (root / path).is_file():
            uncertainties.append("Deleted or renamed input: " + path)
        elif client_input(path) or path in CLIENT_WRAPPERS:
            continue
        elif path.startswith(TEST_ROOTS):
            if not (path.endswith(".py") or system_replay_support_path(path)):
                uncertainties.append("Unmodeled fixture or client: " + path)
        elif (
            not path.startswith(
                (
                    "app/collection/",
                    "app/dashboard/",
                    "app/storage/",
                    "app/comparison/",
                    "app/research/",
                    "app/fees/",
                    ".github/",
                    "deploy/",
                    "scripts/ci/",
                    "offline/paper/",
                )
            )
            and path not in DATABASE_REHEARSALS
            and path
            not in {
                "Dockerfile",
                ".dockerignore",
                ".env.example",
                ".nvmrc",
                "requirements-browser.txt",
                "requirements-browser.in",
            }
        ):
            uncertainties.append("Unmodeled source or configuration: " + path)
    if uncertainties:
        broad = True
        notes.extend(uncertainties)
        notes.append("Uncertain impact: all focused application rules")
    if broad or any(
        p.startswith(("scripts/ci/", ".github/workflows/", "tests/ci_support"))
        for p in paths
    ):
        pure.update(policy["quality"])
        notes.append("CI policy and workflow regressions")
    if broad:
        browser.update(BASELINE_BROWSER)
        inputs.update(
            git_paths(
                root, "ls-files", "-z", "--", "app", "deploy", ".github", "scripts/ci"
            )
        )
        # Whole modules can contain cases outside the registered node lists.
        if unknown_sql:
            sql.update(set(DA_SEPARATION_SQL) - set(REGISTERED_SQL))
    # Static assets introduced by expansion also own subprocess wrappers.
    consumers.update(client_consumers(inputs))
    inputs.update(consumers)
    clients = any(client_input(path) for path in inputs)
    if consumers:
        notes.append("Transitive consumers: " + ", ".join(sorted(consumers)))
    all_pure, all_sql, all_browser = pure, sql, browser
    for path in sorted(inputs):
        candidate = Path(path)
        if candidate.is_absolute() or ".." in candidate.parts:
            raise ValueError("Changed paths must remain inside the checkout")
        if path.startswith("docs/") or (
            len(candidate.parts) == 1 and candidate.suffix == ".md"
        ):
            continue
        # Evaluate each path independently. A known sibling must not hide
        # a runtime module for which only a generic domain baseline applies.
        pure, sql, browser = set(), set(), workspace_browser(path)
        owning_unit, owning_sql = backend_targets(path)
        if owning_unit or owning_sql:
            pure.update(owning_unit)
            sql.update(owning_sql)
        if path == "app/collection/native_reconstruction.py":
            pure.add("tests/test_sc09_reconstruction.py")
        if is_test_module(path) and (root / path).is_file():
            if path.startswith("browser_tests/"):
                browser.add(path)
            elif sql_module(path) or (
                path.endswith("_sql.py") and path not in archived
            ):
                sql.add(path)
            elif path in contracted_portable or path not in archived:
                pure.add(path)
                sql.update(mixed_nodes([path]))
            else:
                notes.append(
                    "Changed test remains optional under the suite manifest: " + path
                )
        if (
            path in DATABASE_REHEARSALS
            or path.startswith(("deploy/", ".github/", "scripts/ci/"))
            or path
            in (
                "Dockerfile",
                ".dockerignore",
                ".env.example",
                "pyproject.toml",
                "requirements-ci.txt",
                "requirements-ci.in",
                "requirements-browser.txt",
                "requirements-browser.in",
                "uv.lock",
            )
        ):
            scopes.add("deploy")
        if path.startswith("deploy/offsite/") or path == "deploy/release.sh":
            pure.update(OFFSITE_TESTS)
        if path in (
            "deploy/release.sh",
            "deploy/compose.yml",
            "deploy/bootstrap-release.sh",
            "deploy/managed-config.py",
            "deploy/offsite/database.py",
        ):
            pure.add("tests/test_ci_deploy.py")
        if path.startswith("app/collection/"):
            scopes.add("collection")
            sql.add(SGO_EXPERIMENT_SQL)
        if path in (
            "app/collection/current_native.py",
            "app/collection/current_native_publication.py",
        ):
            pure.add("tests/test_current_native.py")
        if path in (
            "app/dashboard/workspace_routes.py",
            "app/dashboard/workspace_app.py",
            "app/dashboard/multi_game_server.py",
        ):
            pure.add(ASSET_ALLOWLIST)
        if path in (
            "app/collection/experiment_depth_stage.py",
            "app/collection/experiment_depth.py",
            "app/storage/migrations/129_experiment_depth_receipt_capacity.sql",
        ):
            pure.add(DEPTH_SPOOL)
        if path in (
            "app/collection/native_trading.py",
            "app/collection/novig_experiment_depth.py",
            "app/storage/native_trading.py",
        ):
            pure.update(NOVIG_BINDING)
        if path in (
            "app/collection/native_trading_identity.py",
            "app/comparison/sgo_native_binding.py",
            "app/storage/sgo_native_catalog.py",
        ):
            pure.add("tests/test_sgo_native_binding.py")
            sql.update(
                {
                    "tests/test_sgo_native_catalog_sql.py",
                    "tests/test_native_trading_sql.py",
                }
            )
        if path in (
            "app/comparison/dashboard_pair.py",
            "app/comparison/execution_contract.py",
            "app/comparison/experiment_depth_execution.py",
            "app/dashboard/opportunity_static/current/dashboard-pairs.js",
            *DASHBOARD_PAGE_SOURCES,
            "app/dashboard/research_api.py",
            "app/dashboard/workspace_app.py",
            "app/storage/dashboard_pair.py",
        ):
            browser.add(DASHBOARD_PAIR_BROWSER)
            sql.add(DASHBOARD_PAIR_SQL)
        if path in (
            "app/research/paper_campaigns.py",
            "app/research/paper_depth.py",
            "app/research/paper_native.py",
            "app/research/paper.py",
            "app/collection/experiment_depth.py",
            "app/collection/experiment_depth_stage.py",
            "app/storage/experiment_depth.py",
            "app/storage/migrations/129_experiment_depth_receipt_capacity.sql",
        ):
            sql.add(HYBRID_REPLAY)
        if path in (
            "app/collection/experiment_depth.py",
            "app/storage/experiment_depth.py",
            "app/storage/migrations/135_paper_first_decision.sql",
            "app/storage/migrations/138_live_paper_grades.sql",
            "app/storage/migrations/140_dashboard_paper_decisions.sql",
            "app/storage/migrations/143_paper_t10_trail.sql",
            "app/storage/paper_t10_trail.py",
            "app/dashboard/paper_t10_api.py",
            "app/research/paper_board.py",
            "app/research/paper_ledger.py",
            "app/research/paper_scoring.py",
            "app/research/evidence_publication.py",
            "app/research/paper_live_results.py",
            "app/research/paper_result_worker.py",
            "app/dashboard/research_workspace_api.py",
            "app/dashboard/paper_support.py",
            "app/dashboard/opportunity_static/current/support-result.js",
            "app/dashboard/opportunity_static/current/support.js",
        ) or path.startswith("app/dashboard/opportunity_static/current/experiment-"):
            pure.add("tests/test_experiment_result_status.py")
            pure.add(PAPER_FIRST_DECISION_UNIT)
            sql.add(PAPER_FIRST_DECISION_SQL)
            browser.update(
                {
                    PAPER_FIRST_DECISION_BROWSER,
                    "browser_tests/test_paper_campaign_integration.py",
                }
            )
        if path in (
            "app/research/experiment_analytics.py",
            "app/research/experiment_models.py",
            "app/dashboard/research_workspace_api.py",
            "app/dashboard/opportunity_static/current/paper-chart.js",
        ):
            pure.update(
                {
                    "tests/test_experiment_analytics.py",
                    "tests/test_paper_results_api.py",
                }
            )
            browser.add("browser_tests/test_paper_campaigns.py")
        if path in (
            "app/collection/original_receipts.py",
            "tests/test_original_receipts.py",
        ):
            pure.add("tests/test_original_receipts.py")
        if path in (
            "app/collection/original_receipts.py",
            "app/collection/sportsgameodds_collector.py",
        ):
            pure.add("tests/test_sportsgameodds_collector.py")
        if path == "app/collection/sportsgameodds_worker.py":
            pure.add("tests/test_sportsgameodds_worker.py")
        if path == "app/collection/quota_status.py":
            pure.update(
                {"tests/test_accounting_process.py", "tests/test_current_quota.py"}
            )
        if path in (
            "app/collection/current_service.py",
            "app/collection/data_runtime.py",
            "app/dashboard/current_state.py",
            "tests/test_data_runtime_unit.py",
        ):
            pure.add("tests/test_data_runtime_unit.py")
        if path in (
            "app/storage/database_roles.py",
            "app/storage/store.py",
            "deploy/compose.yml",
            "deploy/managed-config.py",
            "deploy/release.sh",
            SQL_DATABASE_ROLES,
        ):
            scopes.add("deploy")
            sql.add(SQL_DATABASE_ROLES)
        if path.startswith(("app/research/", "app/storage/")):
            scopes.add("research")
            sql.update(SQL_CORE)
        if native_dashboard_path(path):
            sql.add(DASHBOARD_FOCUS_SQL)
        if path in CURRENT_MARKET_SOURCES or path in CURRENT_MARKET_SQL:
            sql.update(CURRENT_MARKET_SQL)
        if path.startswith(
            (
                "app/collection/native_trading",
                "app/collection/native_reference_refresh",
                "app/storage/native_trading",
                "app/comparison/native_evidence",
                "app/comparison/native_observation",
                "tests/test_native_trading",
                "tests/test_native_observation",
            )
        ) or path.endswith("128_native_trading_offers.sql"):
            pure.update(
                {
                    "tests/test_native_trading.py",
                    "tests/test_native_trading_quote.py",
                    "tests/test_pregame_occurrence.py",
                    "tests/test_native_trading_prophetx.py",
                    "tests/test_native_observation.py",
                }
            )
            sql.add("tests/test_native_trading_sql.py")
        if path in (
            "app/collection/dashboard_pmus.py",
            "app/collection/native_trading.py",
            "app/collection/native_trading_pmus_stream.py",
        ):
            pure.add("tests/test_dashboard_pmus_stream.py")
            sql.add("tests/test_dashboard_pmus_stream_sql.py")
        if path.startswith(("app/", "tests/")) and any(
            topic in candidate.name
            for topic in (
                "experiment_depth",
                "paper_depth",
                "paper_native",
                "experiment_public_depth",
                "execution_contract",
                "liquidity_execution",
                "dashboard_depth",
                "dashboard_kalshi",
                "dashboard_pmus",
            )
        ):
            pure.update(
                {
                    "tests/test_experiment_depth_execution.py",
                    "tests/test_liquidity_execution.py",
                    "tests/test_paper_native.py",
                    "tests/test_dashboard_pmus.py",
                    "tests/test_native_experiment_depth.py",
                    "tests/test_novig_experiment_depth.py",
                }
            )
            sql.update(
                {
                    "tests/test_experiment_depth_sql.py",
                    NATIVE_REPLACEMENT_SQL,
                }
            )
        if path.startswith("app/research/paper") or path.startswith("offline/paper/"):
            sql.add("tests/test_paper_experiments_sql.py")
        if path.startswith(
            (
                "app/research/paper_result",
                "app/research/paper_campaign",
                "tests/test_paper_campaign",
                "app/storage/paper_report",
                "offline/paper/",
                "app/dashboard/paper_result",
                "tests/test_paper_result",
            )
        ) or path in (
            "app/dashboard/research_workspace_api.py",
            "app/storage/migrations/120_paper_results.sql",
            "app/storage/migrations/121_paper_campaigns.sql",
            "app/storage/migrations/164_paper_campaign_archive.sql",
            "app/storage/migrations/126_paper_campaign_retirement.sql",
        ):
            pure.update(
                {"tests/test_paper_results.py", "tests/test_paper_results_api.py"}
            )
            sql.add("tests/test_paper_result_queue_sql.py")
            pure.add("tests/test_paper_campaigns.py")
            sql.add("tests/test_paper_campaign_archive_sql.py")
            sql.add("tests/test_paper_campaigns_sql.py")
        if path in (
            "app/research/result_scope.py",
            "app/research/experiment.py",
            "app/research/paper_ledger.py",
            "app/collection/sgo_game_results.py",
            "app/collection/mens_d1_jobs.py",
            "app/storage/sportsgameodds_reference.py",
            "tests/test_result_scope.py",
            "tests/test_result_scope_sql.py",
        ):
            pure.add("tests/test_result_scope.py")
            sql.add("tests/test_result_scope_sql.py")
        if path in (
            "app/collection/sgo_game_results.py",
            "app/collection/sportsgameodds_worker.py",
            "app/research/experiment.py",
        ):
            pure.add("tests/test_sgo_game_results.py")
            sql.add(
                "tests/test_ev_experiment_sql.py::ExperimentSQL::test_ordinary_terminal_dispute_supersedes_a_final_until_corrected"
            )
        if path in (
            "app/collection/sgo_game_results.py",
            "app/collection/sgo_nhl_scoring.py",
            "app/collection/sportsgameodds_adapter.py",
            "app/research/experiment.py",
            "app/research/paper_scoring.py",
            "offline/paper/paper_results.py",
            "tests/test_sgo_nhl_scoring.py",
            "tests/test_paper_results.py",
        ):
            pure.add("tests/test_sgo_nhl_scoring.py")
            sql.add(
                "tests/test_ev_experiment_sql.py::ExperimentSQL::test_same_score_nhl_outcomes_retain_new_period_proof_without_losing_it_on_repeats"
            )
        if path in ("offline/paper/recovery.py", "tests/test_t10_recovery.py"):
            pure.add("tests/test_t10_recovery.py")
            sql.add("tests/test_t10_recovery.py::RecoverySQL")
        if path.startswith(("app/", "tests/")) and (
            "mens_d1" in candidate.name or "mens-d1" in candidate.name
        ):
            pure.update(
                {
                    "tests/test_mens_d1_source.py",
                    "tests/test_mens_d1_daily_jobs.py",
                    "tests/test_mens_d1_coverage_api.py::test_coverage_reads_and_downloads_do_not_dispatch",
                }
            )
            sql.update(
                {
                    "tests/test_mens_d1_coverage_sql.py",
                    "tests/test_mens_d1_coverage_api.py::MensD1CoverageSQL",
                    "tests/test_paper_experiments_sql.py",
                }
            )
        if path.startswith(("app/", "tests/")) and any(
            topic in candidate.name
            for topic in ("market_census", "issue_dispositions", "nov23_audit")
        ):
            pure.add(
                "tests/test_market_census.py::test_no_provider_odds_requires_affirmative_exact_return"
            )
            sql.update(
                {
                    "tests/test_market_census.py::MarketCensusSQL",
                    "tests/test_mens_d1_coverage_api.py::MensD1CoverageSQL",
                }
            )
        if path in (
            "app/dashboard/research_workspace_api.py",
            "app/research/workspace.py",
            "app/research/market_census.py",
            "app/storage/store.py",
            OFFER_EXPORT,
        ):
            pure.add(OFFER_EXPORT)
        if path in (
            "app/research/records.py",
            "app/research/workspace.py",
            "tests/test_paper_experiments_sql.py",
        ):
            sql.add("tests/test_paper_experiments_sql.py::ResearchWorkspaceSQL")
        if (
            path.startswith(
                ("app/collection/sportsgameodds_", "app/storage/sportsgameodds_")
            )
            or (
                path.startswith("app/storage/migrations/")
                and "_sportsgameodds_" in candidate.name
            )
            or path
            in (
                "app/collection/activity_collector.py",
                "app/collection/current_database.py",
                "app/comparison/reference_scope.py",
                *SQL_SGO,
            )
        ):
            sql.update(SQL_SGO)
        if path.startswith("app/storage/pregame_cohort") or path in (
            "app/collection/activity_collector.py",
            "app/collection/current_database.py",
            "app/collection/current_ingress.py",
            "app/collection/sportsgameodds_worker.py",
            "app/storage/migrations/124_pregame_projection_recovery.sql",
            SQL_MONITOR,
        ):
            sql.add(SQL_MONITOR)
        if path in (
            "app/collection/sportsgameodds_adapter.py",
            "app/collection/sportsgameodds_worker.py",
        ):
            pure.update(
                {
                    "tests/test_sportsgameodds_discovery.py::test_discovery_retains_unique_members_through_mixed_overlaps",
                    "tests/test_sportsgameodds_worker.py::test_exact_id_refresh_retains_omissions_and_excludes_unrequested_members",
                }
            )
        if path.startswith(("app/fees/", "app/comparison/", "app/settlement")):
            scopes.add("fees")
        if path == "app/fees/public_reasons.py":
            pure.update(
                {"tests/test_public_fee_schedule.py", "tests/test_paper_campaigns.py"}
            )
        if path.startswith("app/dashboard/"):
            scopes.add("dashboard")
        if path in (
            "tests/latest_board_fixture.py",
            "tests/pregame_fixture.py",
            "tests/test_sql_fixture_template.py",
        ):
            # Preserve the complete workspace SQL selection when its shared
            # database setup changes; template reuse never narrows checks.
            sql.update(SQL_WORKSPACE)
            sql.add("tests/test_sql_fixture_template.py")
        if path == "app/dashboard/multi_game_server.py":
            pure.add("tests/test_ev09_asset_delivery.py::Assets")
        if path in (
            "app/dashboard/data_browser.py",
            "app/dashboard/research_api.py",
            "app/storage/acquisition_snapshot.py",
            "app/storage/research_catalog.py",
        ):
            sql.update(
                {
                    "tests/test_data_workspace_sql.py",
                    "tests/test_research_catalog_sql.py",
                }
            )
        if path in (
            "app/storage/market_board.py",
            "app/storage/acquisition_snapshot.py",
            "app/dashboard/research_api.py",
            "tests/test_market_board_sql.py",
        ):
            sql.add("tests/test_market_board_sql.py")
        if path in (
            "app/storage/market_snapshot_arbs.py",
            "app/comparison/pregame_arbs.py",
            "app/storage/pregame_arbs.py",
            "tests/test_market_snapshot_arbs_sql.py",
        ):
            sql.add("tests/test_market_snapshot_arbs_sql.py")
        if path in (
            "app/comparison/fee_mode.py",
            "app/comparison/current_pregame.py",
            "app/storage/current_pregame.py",
            "app/storage/current_pregame_read.py",
        ):
            sql.update({"tests/test_fee_mode_sql.py", "tests/test_fee_pricing_sql.py"})
        if path in ("app/comparison/fee_mode.py", "app/research/experiment.py"):
            sql.add(
                "tests/test_ev_experiment_sql.py::ExperimentSQL::test_fee_mode_transition_appends_policy_without_rewriting_old_evidence"
            )
        if path in (
            "app/research/experiment.py",
            "app/collection/experiment_acquisition.py",
            "app/comparison/reference_scope.py",
        ):
            sql.add(
                "tests/test_ev_experiment_sql.py::ExperimentSQL::test_reference_scope_transition_preserves_old_policy_and_declared_checkpoint_requests"
            )
        if path in (
            "app/research/experiment.py",
            "app/collection/experiment_acquisition.py",
            "app/storage/acquisition_snapshot.py",
        ):
            sql.add(
                "tests/test_ev_experiment_sql.py::ExperimentSQL::test_late_pull_manifest_spends_its_own_reserved_bytes"
            )
        if path == "app/dashboard/workspace_routes.py" or path.startswith(
            "app/dashboard/opportunity_static/current/"
        ):
            pure.add("tests/test_ev09_asset_delivery.py::Assets")
        if path.startswith("app/") and not path.startswith(
            (
                "app/collection/",
                "app/research/",
                "app/storage/",
                "app/fees/",
                "app/comparison/",
                "app/dashboard/",
            )
        ):
            notes.append(
                "Core data/math checks cover this edit; broader historical checks are optional manual diagnostics: "
                + path
            )
        if (
            not broad
            and path.startswith("app/")
            and not path.startswith("app/storage/migrations/")
            and not client_input(path)
            and not pure
            and not sql - SQL_CORE - {SGO_EXPERIMENT_SQL}
            and not browser - {SYSTEM_REPLAY_BROWSER}
        ):
            result = plan(root, paths, broad=True)
            result["notes"].append(
                "No component owner, all focused application rules: " + path
            )
            return result
        all_pure.update(pure)
        all_sql.update(sql)
        all_browser.update(browser)
    pure, sql, browser = all_pure, all_sql, all_browser
    for scope in scopes:
        pure.update(DOMAINS[scope])
    if scopes:
        notes.append("Application and deployment domains: " + ", ".join(sorted(scopes)))
    notes.append("Always include the portable data, pricing and checkpoint baseline.")
    pure = {
        node for node in pure if "::" not in node or node.split("::", 1)[0] not in pure
    }
    sql = {
        node for node in sql if "::" not in node or node.split("::", 1)[0] not in sql
    }
    missing = [path for path in pure if not (root / path.split("::", 1)[0]).is_file()]
    if missing:
        raise ValueError(
            "Missing fast-check contract files: " + ", ".join(sorted(missing))
        )
    commands = [
        (
            "lint",
            [
                sys.executable,
                "-m",
                "ruff",
                "check",
                "app",
                "scripts/ci",
                *sorted({path.split("::", 1)[0] for path in pure}),
            ],
        ),
        ("workflow", [".local/ci-tools/actionlint", "-shellcheck="]),
        ("docs", [sys.executable, "scripts/ci/docs.py"]),
        ("secrets", [sys.executable, "scripts/ci/secret_scan.py"]),
        (
            "portable",
            [
                sys.executable,
                "-m",
                "pytest",
                # The job log interleaves multiple processes. Identify the
                # current case and fail with thread stacks if it stalls.
                "-v",
                "--maxfail=1",
                "-o",
                "faulthandler_timeout=60",
                "-o",
                "faulthandler_exit_on_timeout=true",
                *portable_exclusions(pure, policy),
                *sorted(pure),
            ],
        ),
    ]
    if broad or clients:
        notes.append("Check generated assets and all registered Node clients")
        commands.append(("clients", [sys.executable, "scripts/ci/clients.py"]))
    if sql:
        commands.append(
            (
                "postgres",
                [
                    sys.executable,
                    "scripts/ci/postgres.py",
                    "--report-dir",
                    "test-results/fast/postgres",
                    "--fail-fast",
                    "--tests",
                    *sorted(sql),
                ],
            )
        )
    return dict(
        paths=paths,
        fallback=broad,
        browser=sorted(browser),
        scopes=sorted(scopes),
        commands=commands,
        notes=notes,
        coverage="Personal beta data/math, ledger, checkpoint/export and deployment guards. Broader historical diagnostics are manual-only and are not deployment gates.",
    )


def git_paths(root, *args):
    raw = subprocess.check_output(["git", *args], cwd=root)
    return {os.fsdecode(path) for path in raw.split(b"\0") if path}


def changed_paths(root):
    return sorted(
        git_paths(
            root, "diff", "--name-only", "--no-renames", "-z", "--cached", "HEAD", "--"
        )
        | git_paths(root, "diff", "--name-only", "--no-renames", "-z", "--")
        | git_paths(root, "ls-files", "--others", "--exclude-standard", "-z")
    )


def github(path):
    return subprocess.check_output(
        ["gh", "api", path], stderr=subprocess.PIPE, timeout=10
    )


HANDOFF = "Personal beta checks and deploy"
COMBINED = "Validate combined main"
OLD_CANDIDATE = "Select release checks and run affected browser tests"
CANDIDATE = "Verify PR validation or run focused release checks"
PLANNER = "Verify PR validation or plan release checks"
FOCUSED = "Run focused release checks"
SPLIT_RELEASE = {
    HANDOFF,
    "Prepare checked personal release",
    "Exact release image advisories",
}


def known_release_shape(jobs):
    """Match complete caller versions. Never infer safety from a job count."""
    names = set(jobs)
    if names == {OLD_CANDIDATE, HANDOFF}:
        return jobs[OLD_CANDIDATE]["conclusion"] in {"failure", "cancelled"}
    if names in (SPLIT_RELEASE | {OLD_CANDIDATE}, SPLIT_RELEASE | {CANDIDATE}):
        return True
    parallel = PLANNER in names
    caller = SPLIT_RELEASE | ({PLANNER, FOCUSED} if parallel else {CANDIDATE})
    if names == caller | {COMBINED}:
        return (
            jobs[COMBINED]["conclusion"] == "skipped"
            and jobs[COMBINED].get("steps") == []
        )
    common = {
        "Source, security and package",
        "Ordinary browser journey",
        "Offline checks",
        "Combined application coverage",
    }
    # Combined main runs cannot execute the PR-only supplemental job.
    extra = f"{COMBINED} / Supplemental PR SQL"
    if parallel and extra in names:
        if jobs[extra]["conclusion"] != "skipped" or jobs[extra].get("steps") != []:
            return False
        common.add("Supplemental PR SQL")
    # The pre-diagnostics split placed these optional jobs in Full.
    old_options = {
        "Optional disposable deployment rehearsal",
        "Optional source-to-screen performance baseline",
    }
    matrix = {
        *(f"Offline part ({i})" for i in range(1, 13)),
        *(f"PostgreSQL storage / SQL migrations and boards ({i})" for i in range(1, 5)),
        "PostgreSQL storage / Storage result",
    }
    for options in [set()] if parallel else [old_options, set()]:
        expected = (
            common | options | {"CI readiness" if options else "Validation result"}
        )
        if names == caller | {f"{COMBINED} / {child}" for child in expected | matrix}:
            return True
        # When quality fails, GitHub can skip both matrix expansions.
        skipped = {"Offline part (${{ matrix.part }})", "PostgreSQL storage"}
        if names == caller | {f"{COMBINED} / {child}" for child in expected | skipped}:
            return all(
                jobs[f"{COMBINED} / {child}"]["conclusion"] == "skipped"
                for child in skipped
            )
    return False


def stopped_before_release(prefix, run):
    """Only the unique, never-started handoff of a complete first attempt is safe."""
    if (
        run.get("conclusion") not in {"success", "failure", "cancelled"}
        or type(run.get("id")) is not int
        or run["id"] <= 0
        or type(run.get("run_attempt")) is not int
        or run["run_attempt"] != 1
        or not re.fullmatch("[a-f0-9]{40}", run.get("head_sha", ""))
    ):
        return False
    value = json.loads(
        github(f"{prefix}/runs/{run['id']}/attempts/1/jobs?per_page=100")
    )
    rows = value.get("jobs")
    if not isinstance(rows, list) or value.get("total_count") != len(rows):
        return False
    jobs = {}
    ids = set()
    for job in rows:
        if (
            not isinstance(job, dict)
            or type(job.get("id")) is not int
            or job["id"] <= 0
            or job["id"] in ids
            or not isinstance(job.get("name"), str)
            or job["name"] in jobs
            or job.get("status") != "completed"
            or job.get("conclusion")
            not in {"success", "failure", "skipped", "cancelled", "timed_out"}
            or type(job.get("run_id")) is not int
            or job["run_id"] != run["id"]
            or type(job.get("run_attempt")) is not int
            or job["run_attempt"] != 1
            or job.get("head_sha") != run["head_sha"]
        ):
            return False
        jobs[job["name"]] = job
        ids.add(job["id"])
    handoff = jobs.get(HANDOFF, {})
    return (
        handoff.get("conclusion") == "skipped"
        and handoff.get("steps") == []
        and known_release_shape(jobs)
    )


def installed_release(repository, run_id, *, for_schema=False):
    # Environment success alone includes publish-only runs and skipped releases.
    # Only the host receipt in the matching CI attempt proves deployment.
    prefix = f"repos/{repository}/actions"
    # Several pushes can be held behind one maintenance window.
    limit = 30 if for_schema else 10
    history = json.loads(
        github(
            f"{prefix}/workflows/ci.yml/runs?branch=main&status=completed&per_page={limit}"
        )
    )
    for run in history["workflow_runs"]:
        if str(run["id"]) == run_id:
            continue
        name = f"personal-beta-{run['id']}-{run['run_attempt']}"
        listing = json.loads(github(f"{prefix}/runs/{run['id']}/artifacts?name={name}"))
        artifacts = listing["artifacts"]
        matches = [
            item for item in artifacts if item["name"] == name and not item["expired"]
        ]
        if len(matches) != 1 or listing.get("total_count") != 1 or len(artifacts) != 1:
            if (
                not artifacts
                and listing.get("total_count") == 0
                and stopped_before_release(prefix, run)
            ):
                # Exact job evidence proves the dependent release never started.
                continue
            # The newest evidence is ambiguous. An older completion might omit
            # files reverted after this release, so select the broad baseline.
            raise ValueError(f"CI run {run['id']} has no usable deployment receipt")
        origin = matches[0]["workflow_run"]
        if (origin["id"], origin["head_sha"], origin["head_branch"]) != (
            run["id"],
            run["head_sha"],
            "main",
        ):
            raise ValueError(
                "Deployment artifact belongs to a different run or revision"
            )
        data = github(f"{prefix}/artifacts/{matches[0]['id']}/zip")
        with ZipFile(BytesIO(data)) as archive:
            if archive.namelist().count("release/metrics.json") != 1:
                raise ValueError("Missing or ambiguous deployment receipt")
            receipt = json.loads(archive.read("release/metrics.json"))
        sha = run["head_sha"]
        if not re.fullmatch(r"[a-f0-9]{40}", sha) or receipt["sha"] != sha:
            raise ValueError("Deployment receipt revision does not match its CI run")
        # Older handoff artifacts predate embedded run identity. Bind those
        # by the exact Actions artifact owner, name, attempt and receipt SHA.
        if for_schema or {"run_id", "run_attempt", "mode", "receipt"} & receipt.keys():
            if (
                receipt.get("run_id") != str(run["id"])
                or receipt.get("run_attempt") != str(run["run_attempt"])
                or receipt.get("mode") not in ("deploy", "maintenance")
                or receipt.get("handoff_uncertain")
            ):
                raise ValueError("Unconfirmed or foreign handoff receipt")
            if receipt["deployed"] is True:
                images = receipt["images"]
                digests = [image["digest"] for image in images]
                if (
                    [image["role"] for image in images]
                    != ["web", "collector", "archive"]
                    or len(set(digests)) != 3
                    or not all(
                        re.fullmatch(
                            r"ghcr\.io/dock108dev/predict@sha256:[a-f0-9]{64}", digest
                        )
                        for digest in digests
                    )
                    or receipt.get("receipt")
                    != " ".join(["PREDICT_RELEASE_DEPLOYED", sha, *digests])
                ):
                    raise ValueError("Unbound deployment receipt")
        if (
            receipt["status"] == "PASS"
            and receipt["deployed"] is True
            and receipt["publish_only"] is False
        ):
            if for_schema and (
                receipt.get("handoff_uncertain") is not False
                or receipt.get("refusal")
                or receipt.get("maintenance_required")
            ):
                raise ValueError("Conflicting installation evidence")
            return sha, run["id"]
        # A definitive pre-rollout schema refusal (e.g. CI #819) cannot
        # advance the installed schema. Keep focused validation conservative.
        if (
            for_schema
            and receipt.get("mode") == "deploy"
            and receipt.get("schema_maintenance") is False
            and receipt["status"] == "FAIL"
            and receipt["deployed"] is False
            and receipt["publish_only"] is False
            and receipt.get("failed_stage") == "deploy"
            and receipt.get("handoff_uncertain") is False
            and receipt.get("maintenance_required") is True
            and receipt.get("refusal") == receipt.get("reason") == "schema_pending"
            and "receipt" not in receipt
        ):
            continue
        if receipt["deployed"] is not False or (
            "deploy" in receipt["phases"]
            and not (
                receipt["status"] == "SKIPPED" and receipt.get("host_unchanged") is True
            )
        ):
            raise ValueError(
                f"CI run {run['id']} attempted a deployment without a confirmed result"
            )
    raise ValueError("No recent CI run confirmed a hosted deployment")


def release_input(repository, head, run_id, *, force_broad=False):
    selection = dict(head=head, paths=[], base=None, base_run=None, broad=True)
    if force_broad:
        return selection | {
            "reason": "Manual dispatch requested the broad release plan"
        }
    try:
        base, base_run = installed_release(repository, run_id)
        paths = set()
        if base != head:
            comparison = json.loads(
                github(f"repos/{repository}/compare/{base}...{head}?page=1&per_page=1")
            )
            if (
                comparison["status"] != "ahead"
                or comparison["merge_base_commit"]["sha"] != base
            ):
                raise ValueError("Installed revision is outside the candidate history")
            if not comparison["files"]:
                raise ValueError("Candidate comparison has no file evidence")
            for item in comparison["files"]:
                paths.add(item["filename"])
                if item["status"] == "renamed":
                    paths.add(item["previous_filename"])
            selection["paths"] = sorted(paths)
            if len(comparison["files"]) >= 300:
                raise ValueError(
                    "Candidate comparison reached GitHub's 300-file response limit"
                )
        selection.update(base=base, base_run=base_run, broad=False)
    except (KeyError, TypeError, BadZipFile, OSError, subprocess.SubprocessError):
        selection["reason"] = (
            "Hosted deployment receipt or candidate comparison is unavailable"
        )
    except ValueError as error:
        selection["reason"] = str(error)
    return selection


def postgres_shards(command):
    """Keep the selected SQL targets and split the larger releases by cost."""
    if "--tests" not in command or "--report-dir" not in command:
        return [command]
    start = command.index("--tests") + 1
    targets = command[start:]
    # Maintenance followed by experiment acquisition in the same process
    # loses the sportsbook trail timestamp. Keep both test suites intact.
    maintenance = "tests/test_storage_maintenance_sql.py"
    acquisition = "tests/test_experiment_acquisition_sql.py"
    modules = {target.partition("::")[0] for target in targets}
    isolate = {maintenance, acquisition} <= modules
    if len(targets) < 8 and not isolate:
        return [command]
    # Rounded module seconds from Full validation 51382512738. The recovery
    # runner shares CPUs with other lanes. Aim for one third of the 900 s
    # process limit per batch, keeping the unit of selection intact.
    weights = {
        # Recovery 51391720909 exercises more cases in these modules than
        # the registered shards. Use elapsed spans from that job instead.
        "tests/test_latest_board_sql.py": 450,
        "tests/test_current_publication_repair.py": 180,
        "tests/test_da_separation_sql.py": 55,
        "tests/test_latest_board_capacity_sql.py": 45,
        "tests/test_consistent_slate_reads_sql.py": 181,
        "tests/test_ordinary_publication_sql.py": 148,
        "tests/test_multisport_pipeline_sql.py": 131,
        "tests/test_result_dependencies_sql.py": 125,
        "tests/test_source_local_observations_sql.py": 115,
        "tests/test_selected_input_latency_sql.py": 97,
        "tests/test_shared_current_comparisons_sql.py": 97,
        "tests/test_sc03_sql.py": 95,
        "tests/test_storage_maintenance_sql.py": 85,
        "tests/test_broad_coverage_sql.py": 68,
        "tests/test_sgo_monitor_admission_sql.py": 65,
        "tests/test_paper_first_decision_wave_sql.py": 55,
        "tests/test_d03_current_rows.py": 47,
        "tests/test_sgo_delivery_sql.py": 36,
        "integration_tests/test_capture_diagnostics.py": 33,
        "tests/test_financial_worker_sql.py": 32,
        "tests/test_selected_input_guards_sql.py": 32,
    }

    def cost(target):
        return weights.get(target, 10)

    count = max(2, math.ceil(sum(map(cost, targets)) / 300))
    shards = [[] for _ in range(count)]
    costs = [0] * count
    for target in sorted(targets, key=cost, reverse=True):
        index = min(range(count), key=costs.__getitem__)
        shards[index].append(target)
        costs[index] += cost(target)
    if isolate:
        for i, group in enumerate(shards):
            isolated = [t for t in group if t.partition("::")[0] == maintenance]
            if isolated and len(isolated) < len(group):
                shards[i] = [t for t in group if t.partition("::")[0] != maintenance]
                shards.append(isolated)
                break
    prefix = command[:start]
    report_index = prefix.index("--report-dir") + 1
    commands = []
    for index, shard in enumerate(shards, 1):
        shard_command = prefix.copy()
        shard_command[report_index] = str(Path(prefix[report_index]) / f"shard-{index}")
        commands.append([*shard_command, *shard])
    return commands


def validation_jobs(commands):
    jobs = []
    for name, command in commands:
        shards = postgres_shards(command) if name == "postgres" else [command]
        jobs.extend(
            (name if len(shards) == 1 else f"{name}-{index}", shard)
            for index, shard in enumerate(shards, 1)
        )
    return jobs


# Pytest's case timer does not cover collection or interpreter shutdown.
PORTABLE_PROCESS_SECONDS = 900


def run_checks(commands, *, root=ROOT):
    """Pass lint, workflow and documentation checks, then join independent validation.

    Each subprocess retains its own reports. A validation failure never abandons
    its sibling: both results and elapsed times are collected before returning.
    """
    checks = []
    validation_names = {"secrets", "portable", "postgres", "browser", "clients"}

    def measured(item):
        name, command = item
        before = time.monotonic()
        error = None
        try:
            if name == "portable":
                code = subprocess.run(
                    command, cwd=root, timeout=PORTABLE_PROCESS_SECONDS
                ).returncode
            else:
                code = subprocess.run(command, cwd=root).returncode
        except subprocess.TimeoutExpired as exc:
            code = 1
            error = (
                f"{name} exceeded {exc.timeout} seconds. Validation did not complete."
            )
            print(error, file=sys.stderr, flush=True)
        except (OSError, subprocess.SubprocessError) as exc:
            code = 1
            error = str(exc)
        result = dict(
            name=name,
            status="PASS" if code == 0 else "FAIL",
            seconds=round(time.monotonic() - before, 3),
            returncode=code,
        )
        if error is not None:
            result["error"] = error
        return result

    for item in commands:
        if item[0] in validation_names:
            continue
        result = measured(item)
        checks.append(result)
        if result["returncode"]:
            return checks, result["returncode"]

    independent = [item for item in commands if item[0] in validation_names]
    if independent:
        jobs = validation_jobs(independent)
        # Keep SQL concurrency at two even for a broad selection. Queue the
        # remaining batches without delaying browser or portable checks.
        with (
            ThreadPoolExecutor(max_workers=2) as sql_pool,
            ThreadPoolExecutor(max_workers=len(independent)) as other_pool,
        ):
            futures = [
                (sql_pool if name.startswith("postgres") else other_pool).submit(
                    measured, (name, command)
                )
                for name, command in jobs
            ]
            # Keep report order deterministic and await every submitted owner.
            checks.extend(future.result() for future in futures)
    return checks, next((row["returncode"] for row in checks if row["returncode"]), 0)


def preflight_evidence(commands, optional_skips, *, tested_sha=None):
    evidence = []
    for name, command in validation_jobs(commands):
        if name == "clients":
            report = Path(command[-1]) / "clients.json"
            result = dict(name=name, report=str(report), status="PASS")
            try:
                validate_results(report)
                result["tests"] = dict(tests=len(inventory()), skipped=0)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                result.update(status="FAIL", error=str(exc))
            evidence.append(result)
            continue
        if name == "portable":
            report = Path(command[-1])
            targets = [arg for arg in command[:-2] if arg.startswith("tests/")]
        else:
            directory = Path(command[command.index("--report-dir") + 1])
            report = directory / "junit.xml"
            targets = command[command.index("--tests") + 1 :]
        result = dict(name=name, report=str(report), status="PASS")
        try:
            if (
                name != "portable"
                and json.loads((report.parent / "targets.json").read_text()) != targets
            ):
                raise ValueError(
                    "Disposable runner targets differ from the selected plan"
                )
            required = (
                required_browser_targets(targets) if name == "browser" else targets
            )
            result["tests"] = verify_selected_report(report, required, optional_skips)
            if SYSTEM_REPLAY_CASE in required:
                result["system_replay"] = system_replay_evidence(
                    report.parent, tested_sha
                )
        except (OSError, ValueError, ParseError) as exc:
            result.update(status="FAIL", error=str(exc))
        evidence.append(result)
    return evidence


def preflight_checks(selected, output, *, include_sql, include_portable=False):
    commands = []
    if selected["browser"]:
        commands.append(
            (
                "browser",
                [
                    sys.executable,
                    "scripts/ci/postgres.py",
                    "--report-dir",
                    str(output / "browser"),
                    "--fail-fast",
                    "--tests",
                    *selected["browser"],
                ],
            )
        )
    if include_sql:
        for name, command in selected["commands"]:
            if name == "postgres":
                command = command.copy()
                command[command.index("--report-dir") + 1] = str(output / "postgres")
                commands.append((name, command))
    if include_portable:
        commands.extend(
            (name, [*command, "--output", str(output / "clients")])
            for name, command in selected["commands"]
            if name == "clients"
        )
        commands.extend(
            (
                name,
                [
                    *command,
                    "-p",
                    "scripts.ci.selected_nodes",
                    "--junitxml",
                    str(output / "portable.xml"),
                ],
            )
            for name, command in selected["commands"]
            if name == "portable"
        )
    if not commands:
        if include_portable:
            raise ValueError("Required preflight selected no commands")
        print("No browser targets selected. No tests executed.")
        return 0
    if include_portable and not any(
        name == "portable" and any(arg.startswith("tests/") for arg in cmd)
        for name, cmd in commands
    ):
        raise ValueError("Missing portable preflight targets")
    if output.exists() and any(output.iterdir()):
        raise ValueError("Use an empty preflight report directory")
    output.mkdir(parents=True, exist_ok=True)
    tested_sha = os.environ.get("GITHUB_SHA")
    if SYSTEM_REPLAY_BROWSER in selected["browser"]:
        actual_sha = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip()
        if tested_sha and tested_sha != actual_sha:
            raise ValueError("System replay checkout must match the candidate revision")
        tested_sha = actual_sha
    checks, code = run_checks(commands)
    started = time.monotonic()
    evidence = []
    if not code:
        policy = json.loads((ROOT / "scripts/ci/python-policy.json").read_text())
        evidence = preflight_evidence(
            commands, policy["preflight_optional_skips"], tested_sha=tested_sha
        )
        if any(result["status"] == "FAIL" for result in evidence):
            code = 1
    seconds = round(time.monotonic() - started, 3)
    (output / "metrics.json").write_text(
        json.dumps(
            dict(
                schema=1,
                tested_sha=tested_sha,
                overall="FAIL" if code else "PASS",
                checks=checks,
                evidence=evidence,
                selection=selected,
                evidence_seconds=seconds,
            ),
            indent=2,
        )
        + "\n"
    )
    for check in checks:
        print(f"{check['name']}: {check['status']} ({check['seconds']}s)")
    for result in evidence:
        if result["status"] == "FAIL":
            print(
                f"{result['name']} evidence: FAIL ({result['error']})", file=sys.stderr
            )
        if replay := result.get("system_replay"):
            record = f"System replay passed in {replay['seconds']}s at `{replay['revision']}`"
            print(record)
            if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
                with Path(summary).open("a") as stream:
                    stream.write(f"\n{record}\n")
    if evidence:
        print(f"Selected test evidence checked in {seconds}s")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        rows = []
        proof = {entry["name"]: entry for entry in evidence}
        for check in checks:
            entry = proof.get(check["name"], {})
            tests = entry.get("tests", {})
            status = entry.get(
                "status", "FAIL" if check["returncode"] else "UNVERIFIED"
            )
            rows.append(
                (
                    check["name"],
                    status,
                    "Selected release regressions",
                    f"{tests.get('tests', 'unknown')} cases, {tests.get('skipped', 'unknown')} skipped, {check['seconds']}s",
                )
            )
        with Path(summary).open("a") as stream:
            stream.write(
                behavior_table(
                    rows,
                    "Fixture evidence only. A failed sibling prevents qualification. Unselected lanes and installation remain unverified.",
                )
            )
            stream.write(
                "### Why these tests ran\n\nFresh candidate execution. See the preflight artifact for commands, paths and case identities.\n\n"
            )
            for note in selected.get("notes", []):
                stream.write("- " + safe(note) + "\n")
    return code


def checkout_sha():
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()


def validate_comparison(decision, head):
    if (
        not isinstance(decision, dict)
        or not re.fullmatch(r"[a-f0-9]{40}", head)
        or decision.get("head") != head
    ):
        raise ValueError("Release validation must match the planned candidate revision")
    paths = decision.get("paths")
    if (
        type(decision.get("broad")) is not bool
        or not isinstance(paths, list)
        or any(not isinstance(path, str) or not path or "\0" in path for path in paths)
        or sorted(set(paths)) != paths
    ):
        raise ValueError("Malformed release selection")
    if not {"base", "base_run"} <= decision.keys():
        raise ValueError("Missing release comparison")
    base, run = decision["base"], decision["base_run"]
    if decision["broad"]:
        if (
            base is not None
            or run is not None
            or not isinstance(decision.get("reason"), str)
            or not decision["reason"].strip()
        ):
            raise ValueError("Unexplained broad release selection")
    elif (
        not isinstance(base, str)
        or not re.fullmatch(r"[a-f0-9]{40}", base)
        or type(run) is not int
        or run <= 0
        or bool(paths) != (base != head)
    ):
        raise ValueError("Invalid installed comparison or empty change set")


def release_contract(decision, selected):
    # Regenerate on each checkout. Bind the complete comparison and commands,
    # excluding the absolute interpreter path which varies between jobs.
    commands = {name: command[1:] for name, command in selected["commands"]}
    if not CORE <= set(commands.get("portable", [])):
        raise ValueError("Missing required portable baseline")
    payload = [decision, commands, selected["browser"]]
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return dict(
        browser=bool(selected["browser"]),
        system_replay=SYSTEM_REPLAY_BROWSER in selected["browser"],
        postgres="postgres" in commands,
        portable=True,
        plan_id=digest,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--ci-input", action="store_true")
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--paths", nargs="*")
    args = parser.parse_args(argv)
    decision = None
    if args.ci_input:
        head = checkout_sha()
        if head != os.environ["GITHUB_SHA"]:
            raise ValueError("Release planning must use the exact candidate revision")
        decision = release_input(
            os.environ["GITHUB_REPOSITORY"],
            head,
            os.environ["GITHUB_RUN_ID"],
            force_broad=os.environ.get("RELEASE_BROADEN_VALIDATION") == "true",
        )
    elif raw := os.environ.get("RELEASE_SELECTION"):
        decision = json.loads(raw)
        if checkout_sha() != os.environ["GITHUB_SHA"]:
            raise ValueError("Release checkout differs from candidate revision")
    elif os.environ.get("GITHUB_EVENT_PATH") and args.paths is None:
        raise ValueError(
            "GitHub release validation requires its prepared candidate selection"
        )
    if args.ci_input or os.environ.get("RELEASE_SELECTION"):
        validate_comparison(decision, os.environ["GITHUB_SHA"])
    paths = (
        decision["paths"]
        if decision
        else changed_paths(ROOT)
        if args.paths is None
        else args.paths
    )
    selected = plan(ROOT, paths, broad=bool(decision and decision["broad"]))
    if decision:
        selected["base"] = decision["base"]
        selected["base_run"] = decision["base_run"]
        selected["broad"] = decision["broad"]
        if decision["broad"]:
            selected["notes"].append("Broadened focused checks: " + decision["reason"])
        else:
            selected["notes"].append(
                f"Installed release comparison: {decision['base']} (CI run {decision['base_run']}) through {decision['head']}"
            )
        comparison = {
            key: decision[key]
            for key in ("head", "base", "base_run", "paths", "broad", "reason")
            if key in decision
        }
        contract = release_contract(comparison, selected)
        if args.ci_input:
            # Only the focused path has a plan. Export its scalar flags for
            # Actions while keeping the complete contract for revalidation.
            if output_path := os.environ.get("GITHUB_OUTPUT"):
                with Path(output_path).open("a") as stream:
                    for lane in ("browser", "system_replay", "postgres", "portable"):
                        print(f"{lane}={json.dumps(contract[lane])}", file=stream)
            print(json.dumps(comparison | contract))
            return 0
        if any(
            type(decision.get(key)) is not type(value) or decision[key] != value
            for key, value in contract.items()
        ):
            raise ValueError("Release plan differs from required lane selection")
        selected["plan_id"] = contract["plan_id"]
    if args.plan:
        print(json.dumps(selected, indent=2))
        return 0
    if args.browser or args.preflight:
        output = ROOT / "test-results/fast-browser" / str(time.time_ns())
        return preflight_checks(
            selected,
            output,
            include_sql=args.preflight,
            include_portable=args.preflight,
        )
    for name, label, variable in (
        ("postgres", "PostgreSQL", "RELEASE_POSTGRES_VERIFIED_SHA"),
        ("portable", "portable", "RELEASE_PORTABLE_VERIFIED_SHA"),
    ):
        verified_sha = os.environ.get(variable)
        if not verified_sha:
            if decision and any(check == name for check, _ in selected["commands"]):
                raise ValueError(f"Required {label} candidate preflight is missing")
            continue
        if (
            not decision
            or not re.fullmatch(r"[a-f0-9]{40}", verified_sha)
            or verified_sha != decision["head"]
        ):
            raise ValueError(
                f"{label} preflight must match the planned candidate revision"
            )
        selected["commands"] = [
            item
            for item in selected["commands"]
            if item[0] != name and not (name == "portable" and item[0] == "clients")
        ]
        selected["notes"].append(
            f"Required candidate preflight passed {label} checks for {verified_sha}"
        )
    if (
        decision
        and selected["browser"]
        and os.environ.get("RELEASE_BROWSER_VERIFIED_SHA") != decision["head"]
    ):
        raise ValueError("Browser preflight must match the planned candidate revision")
    if decision and SYSTEM_REPLAY_BROWSER in selected["browser"]:
        verified_sha = os.environ.get("RELEASE_SYSTEM_REPLAY_VERIFIED_SHA")
        if not verified_sha:
            raise ValueError("Required system replay candidate preflight is missing")
        if verified_sha and (
            not re.fullmatch(r"[a-f0-9]{40}", verified_sha)
            or verified_sha != decision["head"]
        ):
            raise ValueError(
                "System replay preflight must match the planned candidate revision"
            )
        if verified_sha:
            selected["notes"].append(
                f"Required candidate preflight passed system replay for {verified_sha}"
            )
    output = ROOT / "test-results/fast"
    reports = output / (
        str(time.time_ns()) + "-" + str(os.environ.get("GITHUB_RUN_ATTEMPT", "local"))
    )
    reports.mkdir(parents=True)
    for name, command in selected["commands"]:
        if name == "portable":
            command.extend(
                (
                    "-p",
                    "scripts.ci.selected_nodes",
                    "--junitxml",
                    str(reports / "portable.xml"),
                )
            )
        elif name == "clients":
            command.extend(("--output", str(reports / "clients")))
        elif name == "secrets":
            command.extend(("--output", str(reports / "secrets")))
        elif name == "postgres":
            command[command.index("--report-dir") + 1] = str(reports / "postgres")
    started = time.monotonic()
    checks, code = run_checks(selected["commands"], root=ROOT)
    evidence = []
    local_jobs = [
        (name, command)
        for name, command in selected["commands"]
        if name in {"portable", "postgres", "clients"}
    ]
    if not code and local_jobs:
        policy = json.loads((ROOT / "scripts/ci/python-policy.json").read_text())
        evidence = preflight_evidence(local_jobs, policy["preflight_optional_skips"])
        for row in evidence:
            if row["status"] == "FAIL":
                print(f"{row['name']} evidence: FAIL ({row['error']})", file=sys.stderr)
                code = 1
    metrics = dict(
        evidence=evidence,
        schema=1,
        execution="serial_baseline_then_joined_parallel_portable_postgres",
        overall="PASS" if code == 0 else "FAIL",
        tested_sha=os.environ.get("GITHUB_SHA"),
        run_id=os.environ.get("GITHUB_RUN_ID"),
        checked_at=datetime.now(timezone.utc).isoformat(),
        seconds=round(time.monotonic() - started, 3),
        checks=checks,
        selection=selected,
        full_assurance="Optional manual historical validation; not asserted by this personal-beta result",
        report_directory=str(reports.relative_to(ROOT)),
    )
    (reports / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n")
    (output / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n")
    text = (
        "## Fast personal checks "
        + metrics["overall"]
        + "\n\n"
        + selected["coverage"]
        + "\n\n"
    )
    text += "\n".join(
        f"- {row['name']}: {row['status']} ({row['seconds']}s)" for row in checks
    )
    if selected["browser"] and not decision:
        text += "\n\nBrowser targets were planned but not run. Use --preflight to include them."
    text += "\n\nAfter lint, workflow and documentation checks, secrets, portable tests and PostgreSQL fixtures run concurrently. Every selected validation process is joined."
    text += f"\n\nFocused checks took {metrics['seconds']}s. Setup, build, deployment and runner queue are measured separately.\n"
    if selected["notes"]:
        text += "\n" + "\n".join(map(safe, selected["notes"])) + "\n"
    (output / "summary.md").write_text(text)
    (reports / "summary.md").write_text(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
            summary.write(text)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
