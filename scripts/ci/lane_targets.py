"""Shared ownership for focused Dashboard, Data and browser setup checks."""

DASHBOARD_FOCUS_SQL = "tests/test_dashboard_focus_sql.py"
DASHBOARD_PAIR_BROWSER = "browser_tests/test_dashboard_pair.py"
DASHBOARD_WIN_TARGET_BROWSER = "browser_tests/test_dashboard_win_target.py"
DASHBOARD_WIN_TARGET_CASES = tuple(
    f"{DASHBOARD_WIN_TARGET_BROWSER}::DashboardWinTarget::{name}"
    for name in ("test_win_target_on_phone", "test_win_target_in_split_view")
) + (
    f"{DASHBOARD_WIN_TARGET_BROWSER}::NovigProductionQuoteJourney::"
    "test_markets_games_and_win_25_share_the_committed_revision",
)
DASHBOARD_WORKSPACE_BROWSER = "browser_tests/test_dashboard_workspace.py"
DASHBOARD_WORKSPACE_SQL_BROWSER = "browser_tests/test_dashboard_workspace_sql.py"
DASHBOARD_WORKSPACE_JOURNEYS = {
    DASHBOARD_WORKSPACE_BROWSER,
    DASHBOARD_WORKSPACE_SQL_BROWSER,
}
DASHBOARD_WORKSPACE_SUPPORT = "browser_tests/dashboard_workspace_support.py"
DATA_BROWSER = {
    "browser_tests/test_data_game_snapshot.py",
    "browser_tests/test_personal_data_workspace.py",
}
SETTINGS_BROWSER = "browser_tests/test_activity_mode_ui.py"
NATIVE_REPLACEMENT_SQL = "tests/test_native_experiment_depth.py::NativeReplacementSQL"
SGO_MONITOR_SQL = "tests/test_sgo_monitor_admission_sql.py"
SGO_EXPERIMENT_SQL = "tests/test_experiment_acquisition_sql.py"
PAPER_FIRST_DECISION_BROWSER = "browser_tests/test_paper_first_decision_wave.py"
PAPER_FIRST_DECISION_SQL = "tests/test_paper_first_decision_wave_sql.py"
NOVIG_PAPER_BROWSER = "browser_tests/test_novig_paper_week.py"
NOVIG_PAPER_CASES = (
    f"{NOVIG_PAPER_BROWSER}::NovigPaperWeekBrowser::test_owner_cannot_activate_or_convert_legacy_work",
    f"{NOVIG_PAPER_BROWSER}::NovigWeekReportBrowser::test_week_report_reuses_one_capture_at_two_sizes_and_preserves_pending_grades",
    f"{NOVIG_PAPER_BROWSER}::NovigPaperWeekBrowser::test_trade_detail_reopens_frozen_price_audit",
    f"{NOVIG_PAPER_BROWSER}::NovigPaperAutomationBrowser::test_full_size_paper_order_preserves_original_and_exports_signed_fills",
    f"{NOVIG_PAPER_BROWSER}::NovigMarketsVerifyBrowser::test_owner_verifies_saved_quotes_at_every_ev_sign",
)
SGO_DASHBOARD_DELIVERY_BROWSER = "browser_tests/test_sgo_dashboard_delivery.py"
SGO_DASHBOARD_DELIVERY_SQL = "tests/test_sgo_delivery_sql.py"
SYSTEM_REPLAY_BROWSER = "browser_tests/test_system_replay.py"
SYSTEM_REPLAY_CASE = f"{SYSTEM_REPLAY_BROWSER}::test_sgo_source_to_screen"
SGO_RECEIPT_RETRY_CASE = (
    "tests.test_sportsgameodds_ingress_sql.SportsGameOddsAtomicIngress",
    "test_sql_timeout_after_receipt_index_retries_without_another_request",
)
RECEIPT_AUDIT_BROWSER = "browser_tests/test_receipt_audit.py"
RECEIPT_AUDIT_API = "tests/test_receipt_audit_api.py"
RECEIPT_AUDIT_SQL = "tests/test_receipt_audit_sql.py"
DATA_FLOW_AUDIT_TEST = "tests/test_data_flow_audit.py"
CURRENT_MARKET_SQL = {
    DASHBOARD_FOCUS_SQL,
    "tests/test_sgo_last_seen_sql.py",
    PAPER_FIRST_DECISION_SQL,
    SGO_DASHBOARD_DELIVERY_SQL,
    "tests/test_pregame_occurrence_sql.py",
}
CURRENT_MARKET_BROWSER = (
    DATA_BROWSER
    | DASHBOARD_WORKSPACE_JOURNEYS
    | {
        PAPER_FIRST_DECISION_BROWSER,
        SGO_DASHBOARD_DELIVERY_BROWSER,
        RECEIPT_AUDIT_BROWSER,
    }
)
SQL_BROWSER = {
    "browser_tests/test_availability_study.py",
    DASHBOARD_WIN_TARGET_BROWSER,
    DASHBOARD_WORKSPACE_SQL_BROWSER,
    "browser_tests/test_data_game_snapshot.py",
    "browser_tests/test_paper_campaign_integration.py",
    PAPER_FIRST_DECISION_BROWSER,
    NOVIG_PAPER_BROWSER,
    SGO_DASHBOARD_DELIVERY_BROWSER,
    SYSTEM_REPLAY_BROWSER,
    RECEIPT_AUDIT_BROWSER,
}
REQUIRED_BROWSER_CASES = {
    DASHBOARD_WIN_TARGET_BROWSER: DASHBOARD_WIN_TARGET_CASES,
    NOVIG_PAPER_BROWSER: NOVIG_PAPER_CASES,
    SYSTEM_REPLAY_BROWSER: (SYSTEM_REPLAY_CASE,),
}


def required_browser_targets(targets):
    return [
        *targets,
        *(
            case
            for target in targets
            for case in REQUIRED_BROWSER_CASES.get(target, ())
        ),
    ]


NOVIG_STREAM_SOURCE = "app/collection/novig_v3_stream.py"
DASHBOARD_READ_SOURCES = {
    "app/storage/native_trading_dashboard.py",
    "app/storage/native_trading_eligibility.py",
    "app/storage/native_trading_projection.py",
    "app/storage/native_trading_values.py",
    "app/dashboard/dashboard_snapshot.py",
}
ORDINARY_PUBLICATION_SOURCE = "app/storage/ordinary_publication.py"
NOVIG_STREAM_TESTS = {"tests/test_novig_v3_stream.py", "tests/test_novig_live_fee.py"}
NOVIG_SIGNED_INGRESS_SQL = "tests/test_novig_current_admission.py"
ORDINARY_AUTHORITY_SQL = {
    f"tests/test_ordinary_publication_sql.py::OrdinarySQL::{name}"
    for name in (
        "test_current_native_quote_expires_and_rotation_preserves_only_the_stored_price",
        "test_stop_pause_reconnect_expiry_and_policy_do_not_renew_prices",
        "test_fee_expiry_does_not_withdraw_gross_or_renew_source_clock",
        "test_failed_successor_rolls_back_staged_components",
    )
}
PAPER_CONNECTION_SOURCES = {
    "app/dashboard/novig_verify.py",
    "app/dashboard/paper_connection_settings.py",
    "app/research/execution_framework.py",
    "app/research/novig_paper_execution.py",
    "app/research/novig_paper_automation.py",
    "app/research/novig_quote_check.py",
    "app/research/novig_quote_check_paper.py",
}
RAW_FAILURE_SOURCES = {
    "app/dashboard/raw_price_api.py",
    "app/storage/raw_failures.py",
    "app/storage/storage_maintenance.py",
}
# These owners cross a process, database or API boundary. A test importing
# DashboardSnapshot, for example, never imports comparison_coverage directly.
COMPARISON_REASONS = {
    "app/dashboard/comparison_coverage.py",
    *DASHBOARD_READ_SOURCES,
    "app/storage/native_comparison_coverage.py",
}
ARCHIVE_STATUS = {
    "app/storage/odds_archive.py",
    "app/storage/odds_archive_export.py",
    "app/research/storage_status.py",
}
COLLECTOR_SHUTDOWN = {
    f"app/collection/{module}.py"
    for module in (
        "data_runtime",
        "loop_progress",
        "native_experiment_depth",
        "native_trading",
        "pregame_owner",
        "shutdown",
    )
}
CLOSING_EVIDENCE = {
    "app/research/closing_receipts.py",
    "app/research/sportsbook_close.py",
}
RUNTIME_STATUS = "app/collection/runtime_status.py"
ACTIVITY_MODE = "app/collection/activity_mode.py"
REFERENCE_REFRESH = "app/collection/native_reference_refresh.py"
ROW_STATE = "app/storage/current_row_state.py"
HEALTH_PROBE = "deploy/check-health.py"
RECEIPT_AUDIT_SOURCES = {
    "app/dashboard/data_flow_audit.py",
    "app/dashboard/receipt_audit.py",
    "app/dashboard/receipt_audit_api.py",
    "app/storage/receipt_audit.py",
}
FOCUSED_BACKEND_TESTS = {
    **dict.fromkeys(
        RECEIPT_AUDIT_SOURCES,
        ({RECEIPT_AUDIT_API, DATA_FLOW_AUDIT_TEST}, {RECEIPT_AUDIT_SQL}),
    ),
    HEALTH_PROBE: (
        {"tests/test_data_runtime_unit.py"},
        {"tests/test_activity_mode_sql.py"},
    ),
    **dict.fromkeys(
        ARCHIVE_STATUS,
        (
            {
                "tests/test_activity_mode.py",
                "tests/test_odds_archive_compaction.py",
                "tests/test_odds_archive_census.py",
            },
            {
                "tests/test_odds_archive_sql.py",
                "tests/test_activity_mode_sql.py",
                "tests/test_database_roles_sql.py",
            },
        ),
    ),
    ACTIVITY_MODE: (
        {
            "tests/test_activity_mode.py",
            "tests/test_discovery_checkpoint_policy.py",
            "tests/test_availability_sgo.py",
        },
        {
            "tests/test_activity_mode_sql.py",
            "tests/test_pregame_cohorts_sql.py",
            "tests/test_odds_archive_sql.py",
        },
    ),
    RUNTIME_STATUS: (
        {
            "tests/test_data_runtime_unit.py",
            "tests/test_runtime_status_capacity.py",
            "tests/test_native_identity_trace.py",
        },
        {
            "tests/test_financial_worker_sql.py",
            "tests/test_database_roles_sql.py",
            "tests/test_native_trading_sql.py",
            "tests/test_activity_mode_sql.py",
            "tests/test_ordinary_publication_sql.py",
            SGO_EXPERIMENT_SQL,
            "integration_tests/test_f13_continuity.py",
            "integration_tests/test_f13_comparison.py",
        },
    ),
    REFERENCE_REFRESH: (
        {
            "tests/test_native_trading_quote.py",
            "tests/test_activity_mode.py",
            "tests/test_availability_sgo.py",
            "tests/test_sgo_reference_turns.py",
        },
        {
            SGO_DASHBOARD_DELIVERY_SQL,
            "tests/test_sgo_current_rows_sql.py",
            "tests/test_native_trading_sql.py",
        },
    ),
    ROW_STATE: (
        {"tests/test_prepared_views.py"},
        {
            "tests/test_ordinary_publication_sql.py",
            SGO_DASHBOARD_DELIVERY_SQL,
            "tests/test_sgo_current_rows_sql.py",
            DASHBOARD_FOCUS_SQL,
        },
    ),
    "app/storage/comparison_snapshot.py": (
        {
            "tests/test_l02_native_finance.py",
            "tests/test_comparison_snapshot.py",
            "tests/test_member_packet.py",
            "tests/test_novig_live_fee.py",
        },
        {
            "tests/test_comparison_snapshot_sql.py",
            "tests/test_capture_price_sql.py",
            "tests/test_ordinary_publication_sql.py::OrdinarySQL::test_reused_root_fragments_equal_full_member_composition",
        },
    ),
    **dict.fromkeys(CLOSING_EVIDENCE, ({"tests/test_sportsbook_close.py"}, set())),
    "app/dashboard/visible_offers.py": ({"tests/test_visible_offers.py"}, set()),
    "app/storage/native_trading_views.py": (
        {"tests/test_visible_offers.py", "tests/test_sgo_reference_turns.py"},
        {SGO_DASHBOARD_DELIVERY_SQL},
    ),
    "app/research/novig_stream_shadow.py": (
        {"tests/test_novig_stream_shadow.py", "tests/test_novig_v3_stream.py"},
        set(),
    ),
    **dict.fromkeys(
        {
            "app/research/paper_board.py",
            "app/research/paper_price_audit.py",
            "app/research/paper_audit_storage.py",
        },
        (
            {"tests/test_paper_audit_storage.py", "tests/test_paper_exact_fence.py"},
            {"tests/test_paper_audit_capacity_sql.py"},
        ),
    ),
    **dict.fromkeys(
        {
            "app/collection/native_trading.py",
            "app/collection/current_database.py",
            "app/storage/native_trading.py",
            *DASHBOARD_READ_SOURCES,
            "app/storage/native_trading_sgo_publication.py",
        },
        (
            {"tests/test_novig_independent_publication.py"},
            {"tests/test_novig_independent_publication_sql.py"},
        ),
    ),
    NOVIG_STREAM_SOURCE: (NOVIG_STREAM_TESTS, {NOVIG_SIGNED_INGRESS_SQL}),
    ORDINARY_PUBLICATION_SOURCE: (
        {"tests/test_novig_live_fee.py"},
        ORDINARY_AUTHORITY_SQL | {NOVIG_SIGNED_INGRESS_SQL},
    ),
    **dict.fromkeys(
        PAPER_CONNECTION_SOURCES,
        (
            {
                "tests/test_execution_framework.py",
                "tests/test_novig_paper_automation.py",
                "tests/test_novig_verify_api.py",
                "tests/test_paper_exact_fence.py",
            },
            {
                "tests/test_execution_framework.py::ExecutionSQL",
                "tests/test_novig_paper_automation.py::AutomationSQL",
            },
        ),
    ),
    **dict.fromkeys(
        RAW_FAILURE_SOURCES,
        (
            {"tests/test_security_hardening.py"},
            {"tests/test_sc09_bulk_sql.py", "tests/test_storage_maintenance_sql.py"},
        ),
    ),
    "app/dashboard/owner_session.py": ({"tests/test_owner_remember_cookie.py"}, set()),
    **dict.fromkeys(
        ("app/dashboard/request_guard.py", "app/dashboard/opportunity_board.py"),
        ({"tests/test_dashboard_security.py"}, set()),
    ),
}


DATABASE_REHEARSALS = {
    "deploy/rehearse-db-image.sh",
    "scripts/rehearse_db_image.py",
    "scripts/rehearse_restore.py",
    "scripts/restore_checkpoint.py",
}


def backend_targets(path):
    """Combine obligations even when an existing owner covers the same source."""
    unit, sql = FOCUSED_BACKEND_TESTS.get(path, (set(), set()))
    if path in DATABASE_REHEARSALS:
        unit = unit | {"tests/test_ci_deploy.py", "tests/test_rehearse_restore.py"}
    if path in COLLECTOR_SHUTDOWN | {RUNTIME_STATUS}:
        sql = sql | {"tests/test_storage_maintenance_sql.py"}
    if path == "app/owned_work.py":
        # Cross-cutting helper with database, owner and background callers.
        # Both planners retain their broad fallback for this module.
        unit = unit | {
            "tests/test_data_runtime_unit.py",
            "tests/test_coverage_worker.py",
            "tests/test_sc09_bulk_native.py",
            "tests/test_experiment_api.py",
            "tests/test_catalog_admission.py",
            "tests/test_security_hardening.py",
        }
    if path in COLLECTOR_SHUTDOWN:
        unit = unit | {"tests/test_data_runtime_unit.py"}
    if path == "app/collection/native_experiment_depth.py":
        unit = unit | {"tests/test_native_experiment_depth.py"}
        sql = sql | {NATIVE_REPLACEMENT_SQL}
    if path in COMPARISON_REASONS:
        unit = unit | {
            "tests/test_dashboard_comparison_coverage.py",
            "tests/test_prepared_views.py",
        }
        sql = sql | {DASHBOARD_FOCUS_SQL, "tests/test_native_trading_sql.py"}
    return unit, sql


CURRENT = "app/dashboard/opportunity_static/current/"
DASHBOARD_PAGE_SOURCES = {
    CURRENT + "dashboard.js",
    CURRENT + "dashboard-eligibility.js",
    CURRENT + "dashboard-page.js",
}
BROWSER_SETUP = {
    "requirements-browser.in",
    "requirements-browser.txt",
    ".github/actions/setup/action.yml",
    ".github/actions/replay-proxy/action.yml",
    ".github/workflows/ci.yml",
    ".github/workflows/full-validation.yml",
    ".nvmrc",
}
WIN_TARGET_SOURCES = {
    *DASHBOARD_PAGE_SOURCES,
    CURRENT + "dashboard-win-target.js",
    CURRENT + "research-tools.js",
    "app/dashboard/research_api.py",
    "app/comparison/experiment_depth_execution.py",
    "app/comparison/fixed_profit.py",
    *DASHBOARD_READ_SOURCES,
}
CURRENT_MARKET_SOURCES = {
    "app/dashboard/dashboard_worktable.py",
    "app/dashboard/market_history.py",
    "app/storage/sgo_last_seen.py",
    "app/collection/native_trading.py",
    "app/dashboard/data_upcoming.py",
    "app/dashboard/prepared_worker.py",
    "app/dashboard/research_api.py",
    "app/research/paper_board.py",
    "app/storage/native_trading.py",
    *DASHBOARD_READ_SOURCES,
    "app/storage/native_trading_sgo_publication.py",
    "app/storage/native_trading_paper.py",
    "app/storage/native_trading_quote.py",
    "app/storage/native_trading_schedule.py",
}

SYSTEM_REPLAY_SOURCES = {
    SYSTEM_REPLAY_BROWSER,
    SGO_DASHBOARD_DELIVERY_BROWSER,
    ".dockerignore",
    "Dockerfile",
    "deploy/compose.yml",
    "deploy/predict.Caddyfile",
    "deploy/check-health.py",
    "deploy/smoke.sh",
    "deploy/smoke-proxy.sh",
    "scripts/opportunity-board",
    "app/collection/activity_collector.py",
    "app/collection/activity_mode.py",
    "app/collection/current_database.py",
    "app/collection/current_ingress.py",
    "app/collection/current_policy.py",
    "app/collection/current_service.py",
    "app/collection/data_runtime.py",
    "app/collection/delivery_supervisor.py",
    "app/collection/native_reference_refresh.py",
    "app/collection/original_receipts.py",
    "app/collection/service_secrets.py",
    "app/dashboard/data_browser.py",
    "app/dashboard/local_security.py",
    "app/dashboard/opportunity_board.py",
    "app/dashboard/owner_session.py",
    "app/dashboard/prepared_views.py",
    "app/dashboard/request_guard.py",
    "app/dashboard/web_runtime.py",
    "app/dashboard/workspace_app.py",
    "app/dashboard/workspace_routes.py",
    "app/storage/acquisition_snapshot.py",
    "app/storage/delivery_clocks.py",
    "app/storage/market_board.py",
    "app/storage/pipeline_delivery.py",
    "app/storage/store.py",
    "scripts/ci/affected.py",
    "scripts/ci/fast_checks.py",
    "scripts/ci/lane_targets.py",
    "scripts/ci/postgres.py",
    "scripts/ci/required_evidence.py",
    CURRENT + "board-elements.js",
    CURRENT + "pregame-liquidity.js",
    CURRENT + "price-math.js",
    "config/current.example.json",
    "pyproject.toml",
    "requirements-ci.in",
    "requirements-ci.txt",
    "uv.lock",
}


def system_replay_support_path(path):
    return path == "tests/system_replay_workload.py" or path.startswith(
        ("tests/system_replay/", "browser_tests/system_replay/")
    )


def system_replay_path(path):
    return (
        path in (SYSTEM_REPLAY_SOURCES | CURRENT_MARKET_SOURCES | BROWSER_SETUP)
        or path in RECEIPT_AUDIT_SOURCES
        or system_replay_support_path(path)
        or path.startswith(
            (
                "app/collection/runtime_",
                "app/collection/sportsgameodds_",
                "app/storage/current_",
                "app/storage/migrations/",
                "app/storage/native_trading",
                "app/storage/sgo_",
                "app/storage/sportsgameodds_",
                CURRENT + "dashboard",
                CURRENT + "data",
                CURRENT + "receipt-audit.",
                CURRENT + "workspace-",
                "deploy/system-replay",
            )
        )
        or path
        in {
            CURRENT + "decision-workspace.css",
            CURRENT + "market-evidence.css",
            CURRENT + "pregame.css",
            CURRENT + "research.css",
            CURRENT + "research-workspace.css",
            CURRENT + "workbench-shell.css",
        }
    )


def native_dashboard_path(path):
    return path.startswith("app/storage/native_trading")


def workspace_browser(path):
    targets = set()
    if path in COMPARISON_REASONS:
        targets.update(DASHBOARD_WORKSPACE_JOURNEYS)
    if path in {
        "app/dashboard/paper_support.py",
        "app/dashboard/workspace_routes.py",
        "app/dashboard/research_workspace_api.py",
    } or path.startswith(CURRENT + "support."):
        targets.update(
            {
                "browser_tests/test_paper_campaign_integration.py",
                PAPER_FIRST_DECISION_BROWSER,
                NOVIG_PAPER_BROWSER,
            }
        )
    if path in {
        "app/research/paper_history.py",
        "app/storage/paper_control.py",
        "app/dashboard/research_workspace_api.py",
    } or path.startswith(
        tuple(
            CURRENT + name
            for name in ("paper-", "market-opportunities.", "main-first.")
        )
    ):
        targets.add("browser_tests/test_availability_study.py")
    if path.startswith(
        (CURRENT + "settings.", CURRENT + "paper-trading.", CURRENT + "paper-review.")
    ):
        targets.update(
            {
                "browser_tests/test_paper_campaigns.py",
                "browser_tests/test_availability_study.py",
            }
        )
    if path in CLOSING_EVIDENCE:
        targets.add("browser_tests/test_availability_study.py")
    if path in ARCHIVE_STATUS | {RUNTIME_STATUS, ACTIVITY_MODE} or path in {
        CURRENT + name + suffix
        for name in ("settings", "administration")
        for suffix in (".js", ".css", ".html")
    }:
        targets.update(
            {
                SETTINGS_BROWSER,
                "browser_tests/test_admin_workspace.py",
                RECEIPT_AUDIT_BROWSER,
            }
        )
    if path == RUNTIME_STATUS:
        targets.add("browser_tests/test_data_game_snapshot.py")
    if path in {REFERENCE_REFRESH, ROW_STATE}:
        targets.add(SGO_DASHBOARD_DELIVERY_BROWSER)
    if system_replay_path(path):
        targets.add(SYSTEM_REPLAY_BROWSER)
    if path in PAPER_CONNECTION_SOURCES | {
        "app/dashboard/research_workspace_api.py",
        "app/research/novig_week_report.py",
        "app/research/paper_price_audit.py",
        CURRENT + "dashboard-verification.js",
        CURRENT + "execution-settings.js",
        CURRENT + "novig-paper-result.js",
    }:
        targets.add(NOVIG_PAPER_BROWSER)
    if (
        path in RECEIPT_AUDIT_SOURCES
        or path.startswith(CURRENT + "receipt-audit.")
        or path
        in {"app/dashboard/workspace_app.py", "app/dashboard/workspace_routes.py"}
    ):
        targets.add(RECEIPT_AUDIT_BROWSER)
    if path in CURRENT_MARKET_SOURCES:
        targets.update(CURRENT_MARKET_BROWSER)
    if path in {
        *DASHBOARD_PAGE_SOURCES,
        CURRENT + "dashboard-delivery.js",
        CURRENT + "data-upcoming.js",
    }:
        targets.add(SGO_DASHBOARD_DELIVERY_BROWSER)
    if path in WIN_TARGET_SOURCES:
        targets.add(DASHBOARD_WIN_TARGET_BROWSER)
    if path in BROWSER_SETUP:
        # This journey launches Chromium through the installed Playwright lock.
        targets.add(DASHBOARD_PAIR_BROWSER)
    if path.startswith(CURRENT + "data-") or path in {
        CURRENT + "data.html",
        CURRENT + "data.js",
        "app/dashboard/data_browser.py",
        "app/dashboard/research_api.py",
        "app/storage/market_board.py",
        "app/storage/research_catalog.py",
    }:
        targets.update(DATA_BROWSER)
    if path in PAPER_CONNECTION_SOURCES or path == CURRENT + "execution-settings.js":
        targets.add(SETTINGS_BROWSER)
    if path.startswith(CURRENT + "dashboard-") or path in {
        *DASHBOARD_PAGE_SOURCES,
        CURRENT + "research-tools.js",
        DASHBOARD_WORKSPACE_SUPPORT,
    }:
        targets.update(DASHBOARD_WORKSPACE_JOURNEYS)
    return targets


# Preserve shard order. Full-module targets belong to the disposable lane,
# including modules used only in the data/app separation run. Class targets
# in otherwise portable modules must execute here instead of skipping offline.
DA_SEPARATION_SQL = [
    "tests/test_da_separation_sql.py",
    "tests/test_latest_board_sql.py",
    "tests/test_latest_board_capacity_sql.py",
    "tests/test_current_publication_repair.py",
    "tests/test_multisport_pipeline_sql.py",
    "tests/test_source_local_observations_sql.py",
    "tests/test_consistent_slate_reads_sql.py",
    "tests/test_selected_input_latency_sql.py",
    "tests/test_selected_input_guards_sql.py",
    "tests/test_alternate_admission_sql.py",
    "tests/test_financial_worker_sql.py",
    "tests/test_storage_maintenance_sql.py",
    "tests/test_result_dependencies_sql.py",
    "tests/test_pipeline_storage_report_sql.py",
    "tests/test_grid_packet_store_sql.py",
    "tests/test_schedule_reconciliation_sql.py",
    "tests/test_broad_native_matrix_sql.py",
    "tests/test_broad_coverage_sql.py",
    "tests/test_shared_current_comparisons_sql.py",
]
REGISTERED_SQL = [
    "integration_tests",
    "tests/test_sql_fixture_template.py",
    "tests/test_database_roles_sql.py",
    "tests/test_market_board_sql.py",
    "tests/test_market_snapshot_arbs_sql.py",
    "tests/test_research_catalog_sql.py",
    "tests/test_research_coverage_sql.py",
    "tests/test_research_records_sql.py",
    "tests/test_data_workspace_sql.py",
    "tests/test_fee_mode_sql.py",
    "tests/test_mens_d1_coverage_sql.py",
    "tests/test_mens_d1_coverage_api.py::MensD1CoverageSQL",
    "tests/test_paper_campaign_archive_sql.py",
    "tests/test_paper_campaigns_sql.py",
    "tests/test_paper_experiments_sql.py",
    "tests/test_paper_first_decision_wave_sql.py",
    "tests/test_paper_price_audit_sql.py",
    "tests/test_paper_audit_capacity_sql.py",
    "tests/test_novig_independent_publication_sql.py",
    "tests/test_novig_paper_reset_flow_sql.py",
    "tests/test_execution_framework.py::ExecutionSQL",
    "tests/test_novig_paper_automation.py::AutomationSQL",
    "tests/test_paper_result_queue_sql.py",
    "tests/test_result_scope_sql.py",
    "tests/test_market_census.py::MarketCensusSQL",
    "tests/test_sc09_bulk_sql.py",
    "tests/test_raw_prices_sql.py",
    "tests/test_admin_database_sql.py",
    "tests/test_sc09_ingress_sql.py",
    "tests/test_d03_current_rows.py",
    "tests/test_native_admission_sql.py",
    "tests/test_current_row_financial_roundtrip.py",
    "tests/test_current_row_occurrence_roundtrip.py",
    "tests/test_multisport_pipeline_sql.py",
    "tests/test_source_local_observations_sql.py",
    "tests/test_consistent_slate_reads_sql.py",
    "tests/test_selected_input_latency_sql.py",
    "tests/test_selected_input_guards_sql.py",
    "tests/test_alternate_admission_sql.py",
    "tests/test_financial_worker_sql.py",
    "tests/test_storage_maintenance_sql.py",
    "tests/test_result_dependencies_sql.py",
    "tests/test_pipeline_storage_report_sql.py",
    "tests/test_grid_packet_store_sql.py",
    "tests/test_schedule_reconciliation_sql.py",
    "tests/test_broad_native_matrix_sql.py",
    "tests/test_broad_coverage_sql.py",
    "tests/test_shared_current_comparisons_sql.py",
    "tests/test_sc01_readiness_sql.py",
    "tests/test_sc02_sql.py",
    "tests/test_sc03_sql.py",
    "tests/test_sc06_performance_sql.py",
    # Positive current-publication/API and restart reuse coverage
    # complements legacy archive and unpublished-read regressions.
    "tests/test_latest_board_sql.py::LatestBoardSQL::test_sql_only_publication_affected_reuse_restart_and_authoritative_economics",
    "tests/test_latest_board_sql.py::LatestBoardSQL::test_actual_http_page_filter_poll_and_selected_amount_use_database_only",
    "tests/test_dashboard_results_sql.py",
    "tests/test_comparison_snapshot_sql.py",
    "tests/test_ordinary_publication_sql.py",
    "tests/test_current_pregame_sql.py",
    "tests/test_pregame_cohorts_sql.py",
    "tests/test_activity_mode_sql.py",
    "tests/test_sgo_line_presence_sql.py",
    "tests/test_pregame_board_views_sql.py",
    "tests/test_bet_journal_monitor_sql.py",
    "tests/test_fee_pricing_sql.py",
    "tests/test_slate_lifecycle.py",
    "tests/test_odds_archive_sql.py",
    "tests/test_capture_price_sql.py",
    "tests/test_novig_current_admission.py",
    "tests/test_sgo_current_rows_sql.py",
    "tests/test_sgo_delivery_sql.py",
    "tests/test_sgo_last_seen_sql.py",
    "tests/test_sgo_monitor_admission_sql.py",
    "tests/test_sgo_native_catalog_sql.py",
    "tests/test_pregame_occurrence_sql.py",
    "tests/test_sportsgameodds_ingress_sql.py",
    "tests/test_sportsgameodds_reference_sql.py",
    "tests/test_ev_experiment_sql.py",
    "tests/test_experiment_acquisition_sql.py",
    "tests/test_experiment_depth_sql.py",
    NATIVE_REPLACEMENT_SQL,
    "tests/test_native_trading_sql.py",
    RECEIPT_AUDIT_SQL,
    "tests/test_dashboard_pmus_stream_sql.py",
    "tests/test_dashboard_pair_sql.py",
    DASHBOARD_FOCUS_SQL,
    "tests/test_t10_recovery.py::DatedD1RecoverySQL",
    "tests/test_t10_recovery.py::RecoverySQL",
]
SQL_MODULES = {
    target for target in REGISTERED_SQL + DA_SEPARATION_SQL if target.endswith(".py")
}
MIXED_SQL = {}
for _target in REGISTERED_SQL:
    _module, _sep, _node = _target.partition("::")
    if _sep and _module not in SQL_MODULES:
        MIXED_SQL[_module] = (*MIXED_SQL.get(_module, ()), _node)
