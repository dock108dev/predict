# Measure Full validation

## Choose the comparison

For the **whole PR**, put `[measure-coverage]` in the PR description before
opening it, pushing an update (`synchronize`) or reopening it. Full validation
reads the description from that event. It measures the GitHub test merge
against the PR base, verifying both parents. Editing the description alone
does not start a run. To add measurement later, set the marker before the
next qualifying event. Remove it before a future event to return to ordinary
checks.

For **one commit**, choose **Actions → Full validation → Run workflow** on
the intended ref and enable `measure_coverage`. The manual comparison uses
the dispatched commit’s first parent, even on a PR branch. A manual result
cannot qualify a PR for release. Avoid starting a second workflow for the
same head when the PR comparison is what you need.

Both paths run the standard test inventory using disposable fixtures.
When requested, the measurement must succeed for readiness to pass.
Missing inputs, cancellation or a failed measurement block qualification
for that run. No coverage percentage sets a release threshold. Measurement
changes timings, especially for Python processes serving browser requests.
Compare elapsed times only for similar inputs, runner images and settings.

## Read the result

Open **Combined application coverage** and download the matching
`combined-coverage` artifact. The readiness job still verifies the actual
execution records. A missing, failed or cancelled measurement gives no
combined result. The existing readiness chart continues to compare the
**offline** scope only.

| Evidence | Interpretation |
| --- | --- |
| `measurement.json` | Exact tested revision, run, attempts, lane inputs, data sizes, component totals, changed lines and missing recovery branches. |
| `combined.json` | Coverage.py application lines and branch exits with executable denominators. Inspect a missing exit alongside the corresponding assertion. |
| Quality collection, SQL target files and JUnit | Which tests were discovered, selected, executed, skipped or failed. Count pytest subtests separately from runnable node IDs. |
| Node and Chromium sections | Distinct V8 function ranges invoked among functions reported for mapped files. Each engine has its own denominator and list of unmeasured files. |

The [collector](../scripts/ci/validation_coverage.py) matches each input to
the [execution gate](../scripts/ci/required_evidence.py), including any
retained successful job on a partial rerun. It verifies the revision, run,
attempt, configuration, Python minor, coverage.py version, context and file
digest. A missing or repeated lane, duplicate content, invalid context or
different executable inventory stops the combined report. A rerun cannot
substitute a different revision. Confirm `event`, `comparison`, `base` and
`tested_sha` in `measurement.json` before interpreting the changed lines.
A missing comparison fails measurement. An empty executable denominator
displays as unavailable.

### Why the base matters

[PR #149](https://github.com/dock108dev/predict/pull/149) changed 20 files.
Its [manual measurement](https://github.com/dock108dev/predict/actions/runs/51724145038)
compared `6efa73cf` with `30f52366`. Only a browser test changed.
[PR validation](https://github.com/dock108dev/predict/actions/runs/51724151464)
tested merge `88c0aa48` against base `afdffef7`. The PR head, test merge
and installed merge shared tree `a72d4d03`, allowing a local replay of the
changed-line calculation with the retained manual data. The full PR diff
included four added lines in `sportsgameodds_worker.py`, two in a docstring
and two inside a SQL string. Neither comparison added an executable
Python statement or branch exit. Both denominators stayed zero for
different reasons. This replay demonstrates the comparison logic. It
does not supply a new hosted PR measurement.

## Measurement boundaries

The existing twelve offline parts produce one branch database. Four
PostgreSQL shards, ordinary Chromium tests and PostgreSQL-backed Chromium
tests add six more inputs. A Python process inherits the
[CI startup hook](../scripts/ci/sitecustomize.py) and writes a unique data
file. Each ordinary browser group must provide both its execution report and
its own coverage. The replay checks the original web process, both replacements and the
collector separately. Abrupt termination can lose a process file. Unrelated
subprocesses with isolated environments may remain unmeasured. The
[coverage.py process guide](https://coverage.readthedocs.io/en/latest/subprocess.html)
explains the lifecycle limitation. Combining raw branch data with the
[coverage.py API](https://coverage.readthedocs.io/en/latest/api_coveragedata.html)
counts a common exit once, even across multiple workers. This avoids
averaging percentages or summing overlapping hits.

The [JavaScript collector](../scripts/ci/js_measurement.py) uses
[Node V8 profiles](https://nodejs.org/api/cli.html#node_v8_coveragedir)
for registered standalone clients and a
[Playwright CDP session](https://playwright.dev/python/docs/api/class-cdpsession)
for the two Dashboard comparison-reason journeys. The browser sample checks
the transition from missing comparison evidence to a priced offer at phone
and desktop widths. Only mapped application JavaScript files contribute.
Anonymous VM snippets, data URLs, generated bundles and scripts outside
this sample cannot establish authored coverage. A suite with no mapped
functions remains visible. Inspect the separate [generated output check](../scripts/build_stored_frontend.py)
for bundled code. JavaScript function coverage and Python branch coverage
answer different questions.

## Reference population

On [main at 633fcc79](https://github.com/dock108dev/predict/commit/633fcc79fb61c732b2006a1b0d638b3835cfc1bc),
[Full validation 51681626833](https://github.com/dock108dev/predict/actions/runs/51681626833)
collected 8,047 Python IDs. The standard JUnit reports contained 5,316
portable, 532 quality, 1,069 PostgreSQL, 260 browser and 41 SQL-backed
browser cases. Of 7,218 records, 7,216 passed and two were optional skips.
The WebKit phone return requires the optional browser. The captured
database recovery replay requires its bounded population. All 61 registered
Node clients passed. The offline-only result was 77,760 of 118,263 Python
statements and 27,487 of 50,718 branch exits. This baseline predates
combined measurement.

The [policy](../scripts/ci/python-policy.json) retains 673 discovered deferred cases
for optional legacy acquisition, review, replay and compatibility contracts,
plus 29 archived cases requiring historical inputs. Another 96 cases belong
to the separate data/app lane. Six retained-input modules are outside
[ordinary discovery](../tests/conftest.py). Keep those distinct from
runner skips. The portable lane now includes 31 authored checks of acquisition,
supervision, journal decoding, market binding and scope discovery. Exact replay
and catalog hash assertions still require the original captures. The [Node catalog](../scripts/ci/browser-suites.json) explains
four separate deferred client scripts. No removal is justified by absence
from the standard lane. Check the input dependency, historical reader and
surviving regression protection before changing any classification.
