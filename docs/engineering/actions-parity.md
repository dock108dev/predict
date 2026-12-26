# Full validation and focused checks

## What the retained executions show

[Main run 51865774148, attempt 1](https://github.com/dock108dev/predict/actions/runs/51865774148)
ran focused preflight and Full on the same revision, `9841af87`. The comparison
below uses that run's Python 3.14.10 Linux collection. A row counts a pytest
case, including each parameter ID once. Subtests do not add IDs.

| Focused preflight | Matched Full rows | Runtime and fixture |
| --- | --- | --- |
| 2,364 portable | 1,751 offline and 613 quality | Focused pytest groups tests. Full uses fresh offline processes and a separate quality suite. |
| 544 PostgreSQL | 544 across four standard shards | Both use isolated PostgreSQL 16. Five focused batches and four standard shards group cases differently. Both skipped the same optional recovery replay. |
| 165 browser | 123 ordinary and 42 database-backed | Focused uses a disposable cluster for all. Full separates ordinary Chromium groups from the disposable database and proxy journey. |
| 61 Node clients plus generated asset check | 61 clients plus discovery's generated asset check | Each client must complete in isolation. The Admin controller subprocesses also require the Python wrapper. |

To reproduce the comparison, download only this attempt's quality, offline,
browser, four storage and personal-browser artifacts. Use the exact tested SHA,
artifact name, run and attempt. The legacy focused metrics contain the SHA
only, so preserve the run's artifact listing. Map each default `quality/collected.txt`
node to its dotted module and class plus parameterized name. Join the JUnit
rows to that map and check the focused `*.nodes.json` inventories. Use the
combined ordinary browser JUnit once, plus `workspace-sql/junit.xml`. Exclude
only the offline coverage report named exactly `coverage.xml`. A suffix filter
also discards five test reports containing 39 cases. Use the same runner's
collection, since SIGUSR1 and SIGUSR2 parameter IDs differ on macOS.

The standard Full artifacts contain 7,397 distinct rows out of 8,195 collected,
including two accepted skips. That leaves 673 deferred, 29 archival and **96
additional SQL cases**. The broad focused execution missed both Admin wrapper
cases, which ran in Full. The revised selector resolves the clients again
after expanding the inputs. Keep focused preflight for recovery and changed
bases. A single overlap sample cannot establish that every possible changed
path has the same fixture, selection and skip behavior. Exact PR reuse still
requires a qualifying latest run and verified test merge.

## Supplemental SQL

[Run 51379775557](https://github.com/dock108dev/predict/actions/runs/51379775557)
retained the full four-module combination. It contains 27 publication repair,
16 separation, four capacity and 51 latest-board cases. Two latest-board IDs
also appear in the standard shards. Keep the full module fixtures intact.
Replaying that report through the new verifier gave 97 passes and the exact
opt-in separation browser skip, with 760.37 seconds of serialized case time.
The step took 769 seconds. These are historical timings.

[Run 50894783403](https://github.com/dock108dev/predict/actions/runs/50894783403/job/157100372206)
failed the publication repair test for an older estimate overwriting a
reselection. The stored summary and original renderer both said PASS. Replaying
artifact 17478473493 with the recorded step outcomes and two target names in
the new preview schema produces FAIL, the first failing case and the local
PostgreSQL reproduction command. The individual case passed locally in a new
PostgreSQL 16 cluster. The regression addresses reporting and proof.

[PR SQL](../../scripts/ci/pr_sql.py) derives committed changes from the verified
base and test merge. Uploaded commands are never executed. Quality, readiness
and requested coverage compare the preview and exact SQL targets against the
checkout. [Evidence verification](../../scripts/ci/required_evidence.py)
checks the fixture, in-process selection, default collection, JUnit and reported
result. An empty selection requires successful planning and no stray SQL
output. Non-PR runs omit both PR checks. A partial rerun can inherit a prior
report only for the matching, retained successful execution. A newer malformed
report disqualifies that fallback.

## Exception review

All 120 audit entries matched the paths and reasons in the
[Python policy](../../scripts/ci/python-policy.json) and
[client policy](../../scripts/ci/browser-suites.json). Retain the following
boundaries. Current tests exercise the underlying controls without claiming
reproduction of a retired capture.

| Entries | Evidence and disposition |
| --- | --- |
| 90 deferred Python modules | 84 accounted for all 673 deferred nodes. Of the six explicit collection exclusions, five failed isolated collection on missing historical inputs. The sixth collected 40 public-contract cases and references unavailable historical hashes and snapshots. Current source-session persistence, guarded availability budget, native catalog normalization and verified settlement cases ran in Full. Keep historical replay and opt-in load fixtures separate. |
| 21 archival selectors | All resolved to collected nodes. Every containing module also executed maintained tests. Preserve the 29 exclusions for historical journals, captures and frozen inventories. |
| Four deferred Node clients | Retired real-state, comparison, review and public-resolution clients depend on unavailable fixtures. Full executed saved-board navigation, filtered comparison, cost resolution vectors and settlement cases. Exact archive parity still needs portable fixture conversion. |
| Five optional skips | All five IDs were collected. Full requires Linux descriptor isolation and real Poppler extraction, both passed. WebKit phone navigation and the captured SC09 population skipped with their declared reasons. The DA desktop and narrow Chromium walkthrough is opt-in in the supplemental fixture. Keep each exception bound to its exact ID and reason. |

Run `.venv/bin/python scripts/ci/check_contracts.py` after changing ownership.
[Discovery](../../scripts/ci/validate_contract.py) checks collection,
exclusion collisions and dispositions. The [negative tests](../../tests/test_ci_required_evidence.py)
exercise missing, stale, foreign, duplicate and skipped evidence independently
of the runner's exit status.
