# Markets publication and recovery

The candidate reduced time spent capturing inputs at every tested size
on average. End-to-end results were mixed in the full replay. At 30 and 50 games the active
median fell 1.3% and 6.2% while the active p95 rose 14.2% and 9.3%.
At 30 games the median cost relative to idle rose from 20.6 to 30.0 ms.
At 50 it fell from 61.1 to 2.4 ms, with idle time itself rising 34.5 ms.
A separate [adjacent comparison](#adjacent-bursts-at-30-games) cut
median paired cost at 30 games, but active publication p95 rose 26%.
A faster delivery step alone does not establish a faster ordinary feed.

The earlier six-size run found 132 ms (53%) and 97 ms (19%)
median overhead at 30 and 50 games. Host speed varied between runs.
Use the paired measurements below
to assess this change. Neither experiment establishes live capacity or an
acceptable slowdown.

## Repeat the local replay

Run the [benchmark](../scripts/benchmark_market_publication.py) from the
project root with the PostgreSQL 16 CI prerequisites. It uses a private,
socket-only cluster and synthetic inputs. It makes no provider requests.

```sh
.venv/bin/python scripts/ci/postgres.py --report-dir "$(mktemp -d)" \
  --tests scripts/benchmark_market_publication.py
```

The report directory contains `markets-delivery.json` for the ascending
rotation and `markets-delivery-reverse.json` for the descending rotation.
Pool records with the same `games` and `active` values across both
files. `trials` and `capture_ms` give total and direct capture times
per burst. `receipt_ms` and `wait_ms` weight offers individually.
`lock_ms` gives advisory SQL times per publication group. Divide each
entry in `costs` by `bursts` for per-burst component means.
The [regular integration test](../integration_tests/test_availability_replay.py)
runs 4 and 27 games in ascending order with no page or ZIP reads.
It makes no speed assertion.

The comparison used Python 3.14.10 and PostgreSQL 16.16 on the same host.
A temporary driver loaded the changed application modules from commit
`1eac537e` in one process and from the working candidate in another.
Each used an independent disposable cluster. Both loaded code before
timing, seeded the same fixture clock per rotation and ran each size
serially, alternating which version went first. The return pass reversed
version order within each size. A subsequent change to the snapshot
kickoff field does not affect this workload, which starts empty.
For each version the ascending pass ran idle first and then with an
active `markets-1` study. The descending pass captured first and ran
idle second.

Each rotation seeded 50 synthetic NBA games 10–59 minutes to start.
Each had a 7.5 total, paired −110 sportsbook prices and a Kalshi offer
50 contracts deep. Each trial reset runs, native offers and snapshots
with cascading truncation. Twelve back-to-back bursts updated the first
N games, alternating asks of 0.42 and 0.66. Fixture timestamps advanced
one second per burst with 30 seconds of validity. A disconnected consumer
left every packet pending until the last burst committed.

## Publication and receipt delay

A burst begins when all its synthetic inputs are ready. The writer calls
`native_trading.publish` synchronously in groups of at most 24 and commits
each group. Burst latency ends at the last commit. Each offer's receipt
latency ends at its own group's commit. The two coincide through 20 games.
Neither clock includes provider transport or fixture creation.

Triplets show pooled nearest-rank p50 / p95 / p99 in milliseconds.
Each column per size has 24 bursts, so burst p99 is the maximum. Receipt
figures use 24 × N offers, with common commit times within a group.
Throughput divides all offers by total burst wall time. Differences use
unrounded values. B means baseline and C means candidate.

| Games | B idle burst | B active burst | C idle burst | C active burst | Active median change (ms) | Change |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 21.1 / 30.6 / 59.0 | 34.1 / 40.2 / 50.0 | 17.7 / 25.9 / 39.6 | 29.6 / 52.3 / 60.4 | -4.5 | -13.1% |
| 4 | 35.2 / 42.6 / 43.4 | 51.0 / 70.1 / 121.5 | 37.3 / 46.5 / 59.2 | 48.6 / 59.9 / 134.1 | -2.5 | -4.8% |
| 10 | 66.7 / 76.3 / 94.9 | 83.5 / 106.4 / 128.7 | 70.2 / 94.7 / 129.6 | 83.7 / 117.7 / 168.8 | +0.2 | +0.3% |
| 20 | 130.4 / 155.9 / 170.7 | 147.6 / 199.1 / 211.2 | 152.5 / 182.0 / 246.7 | 143.1 / 189.7 / 199.3 | -4.5 | -3.0% |
| 27 | 203.5 / 400.0 / 505.5 | 231.6 / 315.1 / 320.0 | 178.5 / 245.1 / 251.0 | 197.3 / 253.6 / 272.9 | -34.3 | -14.8% |
| 30 | 213.1 / 282.9 / 289.8 | 233.7 / 257.0 / 284.7 | 200.6 / 273.9 / 312.0 | 230.6 / 293.4 / 363.3 | -3.1 | -1.3% |
| 50 | 331.5 / 397.9 / 450.1 | 392.6 / 538.7 / 598.5 | 366.0 / 422.7 / 588.8 | 368.4 / 588.6 / 625.8 | -24.2 | -6.2% |

| Games | B idle receipt | B active receipt | C idle receipt | C active receipt | Offers/s in column order |
|---:|---:|---:|---:|---:|---:|
| 1 | 21.1 / 30.6 / 59.0 | 34.1 / 40.2 / 50.0 | 17.7 / 25.9 / 39.6 | 29.6 / 52.3 / 60.4 | 44 / 30 / 51 / 31 |
| 4 | 35.2 / 42.6 / 43.4 | 51.0 / 70.1 / 121.5 | 37.3 / 46.5 / 59.2 | 48.6 / 59.9 / 134.1 | 112 / 73 / 105 / 75 |
| 10 | 66.7 / 76.3 / 94.9 | 83.5 / 106.4 / 128.7 | 70.2 / 94.7 / 129.6 | 83.7 / 117.7 / 168.8 | 146 / 117 / 135 / 112 |
| 20 | 130.4 / 155.9 / 170.7 | 147.6 / 199.1 / 211.2 | 152.5 / 182.0 / 246.7 | 143.1 / 189.7 / 199.3 | 149 / 128 / 127 / 133 |
| 27 | 173.3 / 357.4 / 374.5 | 196.2 / 268.0 / 269.6 | 154.6 / 222.5 / 236.5 | 161.4 / 216.6 / 229.4 | 113 / 112 / 142 / 133 |
| 30 | 169.4 / 240.6 / 282.9 | 178.3 / 239.8 / 257.0 | 159.6 / 231.5 / 273.9 | 174.6 / 288.7 / 301.4 | 135 / 126 / 144 / 123 |
| 50 | 292.6 / 370.2 / 425.8 | 327.4 / 476.2 / 554.5 | 296.2 / 384.2 / 533.4 | 321.0 / 527.0 / 568.1 | 146 / 118 / 134 / 121 |

## Waiting and recovery

All times below are milliseconds. Pairs show baseline / candidate except for
the two per-rotation changes in active median (ascending / descending).
The added time is the active median minus the idle median. Queue time
counts the wait before submitting each offer's group. Lock time includes
the advisory acquisition SQL round trip per group. The serial test has
no competing writer. Oldest age starts at the first commit and ends at
drain start. Recovery includes pending, gap and interval checks. Age and
recovery show the slower of two trials.

| Games | Added time vs idle | Active median change by rotation | Queue p95 | Lock p95 | Oldest age | Recovery |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | +13.0 / +12.0 | +1.2 / -4.7 | 0.0 / 0.0 | 0.41 / 0.25 | 420 / 370 | 124 / 76 |
| 4 | +15.9 / +11.3 | +1.6 / -2.8 | 0.0 / 0.0 | 0.39 / 1.01 | 584 / 552 | 204 / 188 |
| 10 | +16.8 / +13.5 | +1.3 / +0.4 | 0.0 / 0.0 | 0.28 / 0.27 | 1001 / 1009 | 438 / 435 |
| 20 | +17.2 / -9.4 | -4.4 / -8.2 | 0.0 / 0.0 | 0.32 / 0.42 | 1723 / 1707 | 795 / 757 |
| 27 | +28.1 / +18.8 | -41.6 / -30.2 | 196.2 / 161.5 | 0.32 / 0.26 | 2877 / 2309 | 1182 / 1752 |
| 30 | +20.6 / +30.0 | -3.0 / -5.3 | 180.8 / 181.7 | 0.24 / 0.49 | 2705 / 2840 | 1231 / 1337 |
| 50 | +61.1 / +2.4 | +32.8 / -90.8 | 332.5 / 331.8 | 0.31 / 0.34 | 5404 / 5035 | 1896 / 2245 |

## Publication profile

These are mean milliseconds per active burst from instrumented Python wall
clocks, baseline / candidate. Delivery covers the exchange capture call.
Reference filtering selects rows to retain. Packing includes JSON and
compression. The space check and packing column counts their combined
elapsed time once, including overlap in the candidate pipeline. Writes
cover the delivery insert and cursor update. The candidate statement also
notifies the consumer. Reference reads and indexing happen before capture.
Several columns overlap and must not be added.

| Games | Delivery | Reference filtering | Packing | Compression | Space check and packing | Writes | Reference reads and indexing |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 12.82 / 11.75 | 0.08 / 0.08 | 0.45 / 0.45 | 0.18 / 0.21 | 9.50 / 8.70 | 1.13 / 0.81 | 1.45 / 1.39 |
| 4 | 12.96 / 11.50 | 0.17 / 0.19 | 1.01 / 0.68 | 0.28 / 0.25 | 10.02 / 8.86 | 1.19 / 1.01 | 6.64 / 3.71 |
| 10 | 15.45 / 11.91 | 0.63 / 0.30 | 1.88 / 1.47 | 0.50 / 0.49 | 11.76 / 9.12 | 1.25 / 0.85 | 8.37 / 9.84 |
| 20 | 17.40 / 13.80 | 1.99 / 0.62 | 3.63 / 3.72 | 0.93 / 1.11 | 12.37 / 10.19 | 1.25 / 0.94 | 21.83 / 21.60 |
| 27 | 32.77 / 21.95 | 3.18 / 0.80 | 5.34 / 4.46 | 1.46 / 1.57 | 22.47 / 16.40 | 2.25 / 1.63 | 28.61 / 23.89 |
| 30 | 30.88 / 23.63 | 3.11 / 0.83 | 5.53 / 4.72 | 1.51 / 1.43 | 22.62 / 17.79 | 2.01 / 1.72 | 27.87 / 29.97 |
| 50 | 57.99 / 41.18 | 5.74 / 1.36 | 12.53 / 7.61 | 4.86 / 2.55 | 40.12 / 31.83 | 3.32 / 2.94 | 46.55 / 47.26 |

At 30 and 50 games, mean delivery time fell 23% and 29%. Grouping offers
by event reduced reference filtering to under 1.4 ms even at 50 games.
The database headroom check and packing still accounted for three quarters
of capture time at these sizes. The pipeline measures the combined span.
Query dispatch alone cannot establish how much work ran in parallel.

Variation outside capture was appreciable. The 50-game active median rose
32.8 ms in one pass and fell 90.8 ms in the other. At 20 games the candidate
active median even came in below idle. With a shared host and short runs,
these differences make a deployment decision from a single median risky.

## Focused repeat at 30 and 50 games

A second matched run measured each burst's direct time in
`market_delivery.exchange` across all its groups. It reused the same
50-game setup and switched both code versions and study order. Each
trial again comprised 12 bursts with capture and 12 without. At 30 games
four trials per version covered every combination of version order and
study order. At 50 games two trials reversed both orders. Each trial
verified the final IDs, six distinct positive intervals per game and
successful recovery. This repeat omitted page reads and exports.

Triplets show p50 / p95 / p99 in milliseconds for 48 bursts per arm at
30 games and 24 bursts at 50 games. The final column gives changes in
median direct capture time by trial in milliseconds.

| Games | B capture | C capture | Median change | Change by trial |
|---:|---:|---:|---:|---:|
| 30 | 32.6 / 72.3 / 82.1 | 22.1 / 33.6 / 41.9 | -32.4% | -12.2 / -12.5 / -22.7 / -4.4 |
| 50 | 46.8 / 57.9 / 60.9 | 27.2 / 37.4 / 48.4 | -41.8% | -13.8 / -20.6 |

The same bursts gave these full publication timings. The last column
compares the active median minus the idle median, baseline / candidate.

| Games | B idle | B active | C idle | C active | Added time vs idle |
|---:|---:|---:|---:|---:|---:|
| 30 | 229.7 / 308.5 / 358.2 | 260.1 / 404.0 / 440.5 | 203.6 / 275.4 / 281.0 | 249.0 / 288.6 / 363.5 | +30.4 / +45.4 |
| 50 | 351.8 / 429.6 / 455.5 | 411.4 / 453.0 / 496.3 | 325.6 / 394.8 / 419.1 | 349.7 / 407.7 / 434.1 | +59.6 / +24.2 |

Median capture time fell in all six trials. At 30 games the active
publication median fell 4.3% overall. It fell by 33.2, 46.5 and 80.5 ms
in three passes and rose 28.4 ms in the fourth. The idle median fell
further, so the difference between active and idle grew by 15 ms.
At 50 games active publication improved in both passes, by 29.6 and
85.3 ms. The repeat's lower p95 at both sizes also contrasts with the
higher p95 in the full replay. Review ordinary receipt and queue delay
under representative load before deciding whether to activate the study.

## Adjacent bursts at 30 games

The focused repeat still showed a larger difference from idle at 30
games. A separate comparison shortened the time between the idle and
active observations. Each version used a second database cloned from
its own freshly seeded fixture. One database ran idle while the other
held a study. Both received an identical 30-offer burst before advancing
to the next tick. Study assignment swapped between databases at each
rotation. No timed calls overlapped.

A temporary driver exercised the benchmark's publication loop one tick
at a time. It alternated which study state went first and which version
ran first, covering all four order combinations per tick across four
rotations. Each version yielded 48 matched pairs. Each rotation retained
the backlog for 12 bursts before draining. Final snapshot IDs matched
across versions and states. Each active trial recovered 180 distinct
intervals with no pending work or blocking gap.

Triplets give p50 / p95 / p99 milliseconds. The paired difference
subtracts the adjacent idle burst from the active burst before taking
percentiles. The last column subtracts the two overall medians.

| Version | Idle | Active | Paired difference | Direct capture | Overall median difference |
|---|---:|---:|---:|---:|---:|
| Baseline | 210.7 / 344.7 / 416.0 | 244.5 / 298.9 / 319.7 | 34.1 / 80.7 / 91.3 | 26.0 / 40.1 / 51.9 | 33.8 |
| Candidate | 240.2 / 337.9 / 406.7 | 253.2 / 377.4 / 453.0 | 14.7 / 128.4 / 207.8 | 18.6 / 29.0 / 37.7 | 12.9 |

Median paired cost fell in both orders, from 33.2 to 10.0 ms with
idle first and from 34.1 to 14.7 ms with capture first. Individual
rotations varied substantially. Their median differences were 30.4,
−10.2, 42.3 and 35.5 ms on the baseline and −26.4, 32.1, 15.3 and
10.2 ms on the candidate. Even adjacent timings can differ because the
databases have distinct cache and storage histories.

Direct capture took less time on 42 of 48 matching ticks. Active
publication improved on only 24 of 48. Its overall median rose 3.6%,
p95 rose 26% and throughput fell from 119 to 112 offers per second.
The lower median paired difference came with a higher tail. These
measurements support a reduction in direct capture cost while leaving
ordinary publication performance under load an open question.

## Integrity, storage and reporting

In the full seven-size replay, 3,408 active offers per version produced
1,704 revisions, six distinct positive intervals per game in each trial. Every paired run ended with
identical offer and snapshot IDs across versions and study states. No
pending work or delivery gap remained. Every ZIP manifest reported the
expected interval and revision counts.

Sizes are maxima in KiB across the two active rotations, baseline / candidate.
Witness size sums `octet_length(market_delivery.witness)` before recovery.
Table growth since truncation sums `pg_total_relation_size` for public
`market_delivery*`, `market_grade_history` and `market_opportunity_revision`.
That includes indexes, TOAST and pages left allocated after deletion. The
sample excludes ordinary feed tables, other study evidence, WAL and backups.

After each recovery, three page-one reads with `availability_report.read`
each preceded a matching `availability_report.snapshot` ZIP export. Both
used separate read-only repeatable-read transactions with no intervening
writes. Timings show medians over six calls and exclude HTTP, browser
rendering and manifest checks. ZIP size measures the final export per run.

| Games | Witness | Queued tables | Drained tables | ZIP | Page ms | Export ms |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 37 / 34 | 128 / 120 | 288 / 280 | 12 / 12 | 17.8 / 13.3 | 25.3 / 23.7 |
| 4 | 80 / 73 | 176 / 176 | 512 / 512 | 39 / 39 | 23.5 / 24.9 | 44.7 / 46.6 |
| 10 | 164 / 150 | 296 / 272 | 1000 / 976 | 84 / 84 | 27.3 / 28.9 | 81.9 / 90.3 |
| 20 | 307 / 284 | 456 / 416 | 1728 / 1696 | 158 / 158 | 40.7 / 38.0 | 168.2 / 180.0 |
| 27 | 427 / 403 | 584 / 560 | 2264 / 2240 | 210 / 210 | 53.8 / 46.8 | 241.6 / 215.9 |
| 30 | 469 / 440 | 624 / 608 | 2472 / 2456 | 233 / 233 | 50.4 / 47.8 | 231.5 / 243.2 |
| 50 | 771 / 723 | 1000 / 912 | 3976 / 3888 | 382 / 382 | 67.0 / 72.7 | 370.0 / 429.9 |

Short synthetic runs cannot establish long-term storage growth, live
latency, or verification headroom. See the [mixed two-venue replay](markets-publication-load.md)
and [verification capacity scenarios](markets-capacity.md) for separate workloads.
