# Verify a focused selection

A green multi-file change can hide a missing test. Check a single input first,
then check the union. These commands print the plan without opening a database,
running the app or contacting a provider.

```sh
.venv/bin/python scripts/ci/fast_checks.py --plan --paths deploy/check-health.py
.venv/bin/python scripts/ci/fast_checks.py --plan --paths app/dashboard/comparison_coverage.py
.venv/bin/python scripts/ci/affected.py --plan --base origin/main
.venv/bin/python -m pytest -q tests/test_ci_dependencies.py tests/test_ci_fast_checks.py tests/test_ci_affected.py
```

[The regression table](../tests/test_ci_dependencies.py) defines minimum
consumers independently of [the routing rules](../scripts/ci/lane_targets.py).
Each row runs against both selectors. The local plan includes working changes,
so unrelated files can broaden it. Check the commands in the printed plan.

| Changed input | Required example | Boundary |
| --- | --- | --- |
| Collector health probe | `test_data_runtime_unit.py::RuntimeReadGuards::test_live_heartbeat_does_not_pass_health_when_enabled_dispatch_is_blocked` | The test loads the probe with runpy. A recent heartbeat can mask stopped dispatch. |
| Dashboard reason or projected offer | `test_dashboard_comparison_coverage.py::test_coverage_precedes_grouping_and_paging_and_counts_each_exclusion_once` | An indirect reader checks that each side gets exactly one reason before paging. |
| Same Dashboard change | `test_dashboard_workspace.py::test_comparison_coverage_follows_the_same_filtered_board` | Chromium checks the visible explanation at both widths. Disposable SQL checks the underlying stored evidence. |
| Archive staging or export | `test_odds_archive_sql.py::test_restart_after_remote_write_reuses_batch_and_keeps_late_rows` | The writer and reader share durable state. |
| Closing receipts | `test_sportsbook_close.py` and `test_availability_study.py` | Frozen prices and browser interpretation travel together. |
| Changed JavaScript, probe, board and latest-board test | Node client inventory, both regression modules and supplemental SQL | Add all matching obligations. The standard SQL shards cover only some latest-board cases. |
| Deleted or renamed file, unresolved helper or unknown app module | Inspect the fallback reason and broad commands | Check both sides of a rename. A recognized directory alone cannot establish runtime ownership. |

Use `--preflight` in place of `--plan` on fast_checks to run the selected
behavior checks with [the documented prerequisites](CI.md#local-reproduction).
The runner saves commands, JUnit and selected node IDs in the fresh preflight
directory. Check [the evidence contract](../scripts/ci/required_evidence.py)
for required passes and exact optional skip reasons. A planned browser target
has no result until its runner and evidence validation finish.

When uncertainty remains, local checks expand to the registered behavior
lanes. Full validation retains the complete standard inventory and
[adds SQL obligations](../scripts/ci/pr_sql.py) outside the registered shards
on PRs and combined main. Manual validation and publication without host
access use the broad supplemental selection. These scopes differ. When adding a component,
trace direct imports, child processes, fixtures, database consumers and
browser routes. Add a failing one-file case, confirm the affected behavior
fails for a plausible defect, then extend shared routing and check combinations.
