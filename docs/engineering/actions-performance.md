# Full validation scheduling

The [Full workflow](../../.github/workflows/full-validation.yml) runs four PostgreSQL jobs and twelve offline parts. Change placement by reviewing timings in a PR. Neither lane reads historical results at execution time.

## What a passing run means

* The [SQL registry](../../scripts/ci/lane_targets.py) owns membership. The [scheduler](../../scripts/ci/sql_schedule.py) uses [rounded target seconds](../../scripts/ci/sql-seconds.json) to place the longest whole targets first on the least loaded eligible shard. Ties follow registry order then shard number. A new target gets the recovery planner’s ten-second default. Execution follows registry order within each shard. Keep storage maintenance and experiment acquisition on different clusters because maintenance can remove the trail checked by acquisition. Keep the integration directory intact. Focused and supplemental SQL retain their own selection and fixture rules.
* Each [storage job](../../.github/workflows/storage.yml) starts its own disposable socket-only PostgreSQL 16 cluster. The existing 900-second process limit remains. [Readiness](../../scripts/ci/required_evidence.py) reconstructs the expected assignment independently of the executor’s output. It checks runtime, shard identity, ordered targets, selected pytest nodes and actual JUnit cases against the quality job’s default collection. Missing reports, duplicate cases, unexpected skips or unverified execution attempts fail qualification.
* Run `sh scripts/check-ci --poppler-owner` with the CI interpreter on PATH. This read-only query builds and partitions the actual command list. Only the matching part provisions and verifies `pdftotext`. Neither a missing owner nor an ambiguous one can produce a valid plan. Readiness requires the named real PDF extraction test in the default collection and a passing result. The local preflight exception for machines without Poppler does not apply in Full.

To reproduce a shard, use PostgreSQL 16’s `pg_config` and a fresh destination. Repeat for indices 2, 3 and 4 when changing placements.

```sh
report=$(mktemp -d)
python scripts/ci/postgres.py --shard-index 1 --shard-count 4 --report-dir "$report"
python -m pytest -q tests/test_ci_environment.py tests/test_ci_required_evidence.py
```

## December 27 placement refresh

The 60-game consistency module took a median 142 seconds against its old 100-second weight. Integration took 147 against 133. Both landed on shard 4, which finished last on the five calibration runs. The new weights use the same whole-target median method below and the same 87 targets. The four estimated loads are 493, 493, 492 and 492 seconds. No fixture, assertion or process deadline changed.

Compare the last SQL shard finish in seconds after quality, before the storage reducer. The replay holds each slot's start and non-case time fixed, verifies the original targets, selected nodes and JUnit against that run's quality collection, and moves the same case seconds to the new slots. Total modeled SQL runner time is unchanged. The first four rows are PRs, the fifth is the successful Full stage of a failed main release. The final PR supplied no weights.

| First attempt | Hosted | Replay with new weights |
|---|---:|---:|
| [51873571869](https://github.com/dock108dev/predict/actions/runs/51873571869) | 648 | 547 |
| [51880763112](https://github.com/dock108dev/predict/actions/runs/51880763112) | 617 | 518 |
| [51885140390](https://github.com/dock108dev/predict/actions/runs/51885140390) | 609 | 570 |
| [51885969595](https://github.com/dock108dev/predict/actions/runs/51885969595) | 573 | 540 |
| [51889047128](https://github.com/dock108dev/predict/actions/runs/51889047128) | 630 | 528 |
| [52011988858, held out](https://github.com/dock108dev/predict/actions/runs/52011988858) | 667 | 615 |

Retain four SQL jobs. Three take 740 seconds in the held-out replay. Two exceed the 900-second process limit on case time alone in all six runs. Eight offline parts save 68–121 runner-seconds over twelve in these fixed-slot replays. The held-out offline finish including reduction moves from 270 to 323 seconds, ahead of SQL in either case. These runs do not resolve the [congested queue risk](https://github.com/dock108dev/predict/issues/151#issuecomment-8081585939). Retain twelve parts for now. Recheck actual queue delays and shard times after placement changes because process order and runner contention can change case costs.

## Observed baseline

The December 19–25, 2026 UTC window contained 664 Actions runs across workflows, totaling 13,544 runner-minutes. The comparable population is Full on PRs. Among 191 validations, 59 passed, 22 failed and 110 were cancelled. Cancelled validations consumed 3,716.83 runner-minutes. Keep supersession on PRs and batch meaningful updates. Do not apply this cancellation policy to a handoff.

Each number below is a separate cohort median unless marked p95. The latest seven successful first attempts used grouped browser checks. SQL finished last among the parallel dependencies on all seven. The other 48 had different workloads. Avoid interpreting these cohorts as a controlled experiment.

| Hosted PR cohort | Wall s | Initial delay s | Runner min | Longest SQL s | Setup s | Poppler s | Last parallel start after quality s |
|---|---:|---:|---:|---:|---:|---:|---:|
| 55 first-attempt passes | 966 | 33 | 85.72 | 692 | 351 | 207 | 7 |
| Same 55, nearest-rank p95 | 1551 | 397 | 93.42 | 829 | 368 | 403 | 768 |
| Latest 7 first-attempt passes | 1003 | 41 | 82.40 | 738 | 343 | 177 | 259 |

Use run creation to final update for wall time and creation to earliest assigned job start for initial delay. For the fan-out delay, subtract quality completion from the last start among SQL, browser and offline parts. Sum assigned job durations, excluding skipped jobs and copied executions, for runner-minutes. Sum setup action durations separately from the PDF provisioning step. These measure elapsed resource use. They do not establish charges or an account concurrency limit.

## Timing replay

The first five rows supplied weights. The last two were held out. For each run, check all four `storage-<run>-1-<index>` reports for one test merge, attempt 1, successful execution, complete targets, matching JUnit and selected-node identities, and allowed skips. Sum case seconds by registered selector within each run. Use the median of each selector’s five totals rounded to whole seconds with a one-second floor. All 87 registered targets had samples. The resulting four estimated loads are 496, 496, 496 and 495 seconds. Recompute only when comparable reports justify changing placement.

The simulation preserves observed job start offsets, setup and other non-case time. Replace the sum of old case times on each job with the same run’s case times under the new placement. The last finish is measured from quality completion. This does not model contention, altered fixture interactions or setup differences on a new runner.

| PR run | Observed longest SQL s | Modeled longest s | Observed last finish s | Modeled last finish s |
|---|---:|---:|---:|---:|
| [51683441860](https://github.com/dock108dev/predict/actions/runs/51683441860) | 511 | 466 | 683 | 633 |
| [51685664215](https://github.com/dock108dev/predict/actions/runs/51685664215) | 754 | 551 | 895 | 692 |
| [51689180934](https://github.com/dock108dev/predict/actions/runs/51689180934) | 667 | 620 | 795 | 814 |
| [51702289536](https://github.com/dock108dev/predict/actions/runs/51702289536) | 761 | 552 | 870 | 659 |
| [51712986069](https://github.com/dock108dev/predict/actions/runs/51712986069) | 761 | 519 | 763 | 521 |
| [51716645067](https://github.com/dock108dev/predict/actions/runs/51716645067) | 738 | 562 | 802 | 793 |
| [51724151464](https://github.com/dock108dev/predict/actions/runs/51724151464) | 685 | 517 | 732 | 584 |

Paired median last-finish improvement was 148 seconds. One replay finished 19 seconds later despite a shorter longest shard. Start delays matter. This redistribution conserves modeled SQL runner time.

For offline concurrency, repartition each retained combined offline report’s required commands with the same cost hints. Keep the observed delay, setup and other overhead of each retained slot. Replace only command durations and remove provisioning from every non-owner. Compare keeping slots 1–8 with an optimistic case where the four latest starts disappear and the remaining slots retain their relative numeric order. Each row shows medians across the seven runs. Timings end before the offline reducer and exclude the new planner’s startup.

| Scenario | Last start s | Setup s | Total part runner s | Last part finish s |
|---|---:|---:|---:|---:|
| Observed 12 with Poppler on all | 259 | 211 | 2281 | 423 |
| Modeled 12 with one owner | 259 | 211 | 2108 | 411 |
| Modeled 8 with one owner | 211 | 140 | 1987 | 470 |
| Optimistic 8 with one owner | 133 | 138 | 2002 | 383 |

Keep twelve. The eight-part estimate saves some setup, but the direction of the wait-time change depends on the queue assumption. The PDF owner itself moved between parts 7 and 1 across the inventories.

## Tool choice

Keep Ruff for lint and formatting, uv for locked dependency management and actionlint for workflow syntax. A local offline zizmor 1.33.1 scan supplied useful security review prompts about environment writes and dependency cooldowns. None of these tools schedules the Python fixtures.

A local read-only Rust 1.92.0 experiment consumed bounded JSON via standard input and emitted assignments only. Python retained discovery and evidence verification. On macOS arm64, an offline locked optimized build with cached dependency sources took 8.00 seconds from a clean target directory and 0.03 seconds unchanged. Formatting and Clippy passed. Assignments and order matched the Python baseline and actual planner for 14 offline replays (seven runs at each width) and the SQL inventory. Sixty seeded tie and permutation comparisons matched. All 24 malformed, duplicate, inconsistent, oversized or unsatisfiable samples failed.

Median elapsed milliseconds across eleven local calls per workload include JSON parsing and output. The spawned measurements include process startup.

| Workload | Rust CLI | Python CLI | In-process Python |
|---|---:|---:|---:|
| 87 targets, 4 SQL jobs | 2.88 | 27.45 | 0.09 |
| 636 commands, 8 parts | 3.54 | 29.06 | 0.76 |
| 636 commands, 12 parts | 3.58 | 28.43 | 0.90 |

Keep the experiment local. Python already runs to build and verify the inventory. Spawning another process costs more than the arithmetic and would add a compiler, dependencies and distribution work. No Linux binary, hosted performance gain or release authority is claimed.
