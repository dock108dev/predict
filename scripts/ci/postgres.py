"""Storage qualification against an isolated, temporary PostgreSQL 16 cluster."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from lane_targets import DASHBOARD_FOCUS_SQL, RECEIPT_AUDIT_SQL


def postgres_tools(pg_config, allow_other=False):
    """Resolve one installation and reject accidental compatibility-only runs."""
    binary = Path(
        subprocess.check_output([pg_config, "--bindir"], text=True, timeout=15).strip()
    )
    version = subprocess.check_output(
        [str(binary / "postgres"), "--version"], text=True, timeout=15
    ).strip()
    match = re.search(r"PostgreSQL\) (\d+)", version)
    if not match:
        raise ValueError(f"Cannot determine PostgreSQL major from {version!r}")
    major = int(match[1])
    if major != 16 and not allow_other:
        raise ValueError(
            f"PostgreSQL 16 is required for primary SQL qualification; selected {version} "
            f"via {pg_config}. Set PG_CONFIG to PostgreSQL 16's pg_config. "
            "Use --allow-other-postgres only for an intentional compatibility run. "
            "No cluster was initialized."
        )
    return binary, version, major


def shard_targets(targets, index, count):
    """Partition registered targets without dropping or duplicating any target."""
    if not 1 <= count <= len(targets) or not 1 <= index <= count:
        raise ValueError("Invalid SQL shard index/count")
    return targets[index - 1 :: count]


def run_tests(command, environment, output, timeout=900):
    try:
        subprocess.run(command, env=environment, check=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        (output / "failure.json").write_text(
            json.dumps(
                {
                    "reason": f"SQL test process exceeded {timeout} seconds; "
                    "see the last test name and thread dump in the job log. "
                    "The suite did not complete."
                }
            )
            + "\n"
        )
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-config", default=os.environ.get("PG_CONFIG", "pg_config"))
    parser.add_argument(
        "--report-dir",
        default=os.environ.get(
            "PREDICT_CI_POSTGRES_REPORT_DIR", "test-results/postgres"
        ),
    )
    parser.add_argument("--allow-other-postgres", action="store_true")
    parser.add_argument(
        "--tests",
        nargs="+",
        help="Explicit focused tests in the same disposable SQL lane.",
    )
    parser.add_argument(
        "--fail-fast",
        action="store_true",
        help="Stop a focused SQL run at its first failed test.",
    )
    parser.add_argument(
        "--da-separation",
        action="store_true",
        help="Run focused data/app separation qualification in this disposable cluster.",
    )
    parser.add_argument(
        "--da-browser",
        action="store_true",
        help="Include the small desktop/390px DA browser walkthrough; requires --da-separation.",
    )
    parser.add_argument(
        "--sc03-ticket-timing",
        action="store_true",
        help="Run the SC03 30-sample SQL ticket timing check in this disposable cluster.",
    )
    parser.add_argument("--shard-index", type=int, default=1)
    parser.add_argument("--shard-count", type=int, default=1)
    args = parser.parse_args(argv)
    if not 1 <= args.shard_index <= args.shard_count:
        parser.error("Invalid SQL shard index/count")
    if args.da_separation and args.sc03_ticket_timing:
        parser.error("Select only one focused PostgreSQL qualification lane")
    if args.da_browser and not args.da_separation:
        parser.error("--da-browser requires --da-separation")
    if os.geteuid() == 0:
        raise ValueError(
            "Run as an ordinary user; never use a root-owned or owner cluster"
        )
    try:
        binary, version, major = postgres_tools(
            args.pg_config, args.allow_other_postgres
        )
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.error(str(error))
    output = Path(args.report_dir).expanduser().resolve()
    if output.exists() and any(output.iterdir()):
        parser.error(
            "Use an empty SQL report directory; existing evidence is preserved"
        )
    output.mkdir(parents=True, exist_ok=True)
    identity = {
        "python": sys.version.split()[0],
        "python_executable": sys.executable,
        "postgres": version,
        "postgres_major": major,
        "pg_config": args.pg_config,
        "postgres_bin": str(binary),
        "qualification": (
            "primary"
            if major == 16 and sys.version_info[:2] == (3, 14)
            else "compatibility"
        ),
        "report_dir": str(output),
        "shard_index": args.shard_index,
        "shard_count": args.shard_count,
        "suite": (
            "focused-sql"
            if args.tests
            else "da-separation-browser"
            if args.da_browser
            else "da-separation"
            if args.da_separation
            else "sc03-ticket-timing"
            if args.sc03_ticket_timing
            else "registered-sql"
        ),
    }
    (output / "toolchain.json").write_text(json.dumps(identity, indent=2) + "\n")
    print(json.dumps(identity, indent=2), flush=True)
    with tempfile.TemporaryDirectory(prefix="predict-pg-", dir="/tmp") as directory:
        root = Path(directory)
        socket = root / ".local/pgsocket"
        socket.mkdir(parents=True)
        # libpq can pick up service definitions, host addresses and connection
        # options even when a command supplies a host. Keep every child on
        # this cluster, including tests that use Store.connect() directly.
        environment = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("PG") and key != "PREDICT_DB_SOCKET"
        }
        subprocess.run(
            [
                str(binary / "initdb"),
                "-D",
                str(root / "db"),
                "-U",
                "prediction_arb",
                "--auth=trust",
                "--no-locale",
                "--encoding=UTF8",
            ],
            check=True,
            timeout=60,
            stdout=subprocess.DEVNULL,
            env=environment,
        )
        running = False
        failed = True
        try:
            subprocess.run(
                [
                    str(binary / "pg_ctl"),
                    "-D",
                    str(root / "db"),
                    "-l",
                    str(root / "postgres.log"),
                    "-o",
                    f'-k {socket} -p 55432 -h ""',
                    "-w",
                    "-t",
                    "30",
                    "start",
                ],
                check=True,
                timeout=40,
                env=environment,
            )
            running = True
            subprocess.run(
                [
                    str(binary / "createdb"),
                    "-h",
                    str(socket),
                    "-p",
                    "55432",
                    "-U",
                    "prediction_arb",
                    "prediction_arb",
                ],
                check=True,
                timeout=20,
                env=environment,
            )
            # The application connects only to its checkout-specific socket. Redirect
            # that root inside this test process, never alter application configuration.
            tests = (
                [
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
                if args.da_separation
                else [
                    "tests/test_sc03_sql.py::TicketSQL::test_authored_ready_http_timing_with_actual_disposable_sql_capture"
                ]
                if args.sc03_ticket_timing
                else [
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
                    "tests/test_market_census.py",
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
                    "tests/test_native_experiment_depth.py::NativeReplacementSQL",
                    "tests/test_native_trading_sql.py",
                    RECEIPT_AUDIT_SQL,
                    "tests/test_dashboard_pmus_stream_sql.py",
                    "tests/test_dashboard_pair_sql.py",
                    DASHBOARD_FOCUS_SQL,
                ]
            )
            if args.tests:
                tests = args.tests
            tests = shard_targets(tests, args.shard_index, args.shard_count)
            (output / "targets.json").write_text(json.dumps(tests, indent=2) + "\n")
            if args.fail_fast:
                tests = [*tests, "-x"]
            code = (
                "from pathlib import Path; import app.storage.store as s; "
                's.ROOT=Path(__import__("sys").argv[1]); import pytest; '
                'raise SystemExit(pytest.main(["-v","--durations=20","-o","faulthandler_timeout=120",*'
                + repr(tests)
                + ',"--basetemp="+str(Path(__import__("sys").argv[1])/"pytest"),'
                '"--junitxml="+__import__("sys").argv[2]]))'
            )
            environment["PREDICT_DB_SOCKET"] = str(socket)
            environment["PGHOST"] = str(socket)
            environment["PGPORT"] = "55432"
            environment["PGUSER"] = "prediction_arb"
            environment["PGDATABASE"] = "prediction_arb"
            environment["SC01_TEST_PGSOCKET"] = str(socket)
            environment["SC02_TEST_PGSOCKET"] = str(socket)
            environment["DA_TEST_PGSOCKET"] = str(socket)
            environment["DA_BROWSER"] = "1" if args.da_browser else "0"
            # Tests also spawn pg_dump/pg_restore; they must match this server.
            environment["PATH"] = str(binary) + os.pathsep + environment.get("PATH", "")
            environment["PREDICT_CI_ISOLATED_ROOT"] = str(
                Path(__file__).resolve().parents[2]
            )
            environment["PREDICT_CI_REPORT_ROOT"] = str(output)
            environment["PYTHONPATH"] = (
                str(Path(__file__).resolve().parent)
                + os.pathsep
                + environment.get("PYTHONPATH", "")
            )
            run_tests(
                [
                    sys.executable,
                    "-u",
                    "-c",
                    code,
                    str(root),
                    str(output / "junit.xml"),
                ],
                environment,
                output,
            )
            failed = False
        finally:
            if running or (root / "db/postmaster.pid").exists():
                try:
                    subprocess.run(
                        [
                            str(binary / "pg_ctl"),
                            "-D",
                            str(root / "db"),
                            "-w",
                            "-t",
                            "30",
                            "-m",
                            "immediate",
                            "stop",
                        ],
                        check=True,
                        timeout=40,
                        env=environment,
                    )
                except (OSError, subprocess.SubprocessError) as error:
                    print(
                        f"Could not stop disposable PostgreSQL ({type(error).__name__})",
                        file=sys.stderr,
                        flush=True,
                    )
                    if not failed:
                        raise


if __name__ == "__main__":
    main()
