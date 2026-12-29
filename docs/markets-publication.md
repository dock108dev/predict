# Markets publication and recovery measurements

Capturing inputs for a disconnected experiment increased median publication
time at all six sizes on this machine. At 50 games the increase was 97 ms
per burst (19%), with throughput falling from 94 to 79 offers per second.
At 30 games the increase was 132 ms (53%). Both rotations showed the same
direction at each size. The owner should review this cost before rollout.
These measurements establish neither an acceptable slowdown nor live capacity.

## Matched publication

A disposable variant of
[`MarketsDelivery.test_backlogged_publication_keeps_matched_inputs`](../integration_tests/test_availability_replay.py)
ran on the development checkout with Python 3.14.10 and a private, socket-only
PostgreSQL 16.16 cluster under `scripts/ci/postgres.py`. The variant passed in
100 seconds including setup and teardown. The checkout had uncommitted changes.
The following protocol describes the larger local run.

- Seed 50 synthetic NBA games at 10–59 minutes to start. Give each a 7.5
  total, paired −110 sportsbook prices and one Kalshi offer with depth 50.
  Reset run, offer and snapshot tables with cascading truncation before
  each arm. Keep the same references across arms.
- Publish the first N games in 12 bursts, alternating asks of 0.42 and
  0.66. Advance fixture timestamps by one second per burst with 30 seconds
  of validity. Submit back to back with no real-time pacing. Measure elapsed
  wall time across serial calls to `native_trading.publish` in groups of at
  most 24, through the last commit, excluding fixture generation.
- Run sizes in ascending order with no study first and an empty
  `markets-1` study second. Repeat in descending order with the study first.
  Hold the consumer until all 12 bursts have committed. Both arms use
  the same code, including inactive-path checks.

Times are milliseconds per burst. Pooled nearest-rank p50 / p95 / p99 use
24 bursts per size per arm, so p99 is the observed maximum. Each rotation
also gives a separate change in median. Deltas use unrounded values.
Throughput divides published offers by cumulative publication wall time.

| Games | Idle p50 / p95 / p99 | Capturing p50 / p95 / p99 | Δ p50 | Δ p50 by rotation | Offers/s idle / capturing |
|---:|---:|---:|---:|---:|---:|
| 1 | 22.2 / 46.7 / 51.8 | 36.3 / 112.4 / 164.8 | +14.1 | +8.6 / +19.2 | 40 / 22 |
| 4 | 48.8 / 71.6 / 72.3 | 59.0 / 75.8 / 177.9 | +10.2 | +8.5 / +17.2 | 77 / 61 |
| 10 | 85.6 / 103.1 / 117.2 | 103.4 / 118.8 / 121.6 | +17.7 | +17.7 / +18.6 | 114 / 96 |
| 20 | 154.0 / 176.1 / 324.9 | 202.5 / 273.1 / 301.5 | +48.6 | +40.0 / +71.1 | 127 / 98 |
| 30 | 248.7 / 384.1 / 390.7 | 380.6 / 517.2 / 586.5 | +131.8 | +114.7 / +124.6 | 115 / 76 |
| 50 | 520.4 / 657.0 / 694.9 | 617.8 / 766.0 / 769.0 | +97.4 | +87.0 / +78.0 | 94 / 79 |

## Recovery, reporting and storage

All 2,760 study-side offers published. Every matched pair ended with
identical offer and snapshot IDs. Drain completed without pending work or
a blocking gap. Six positives per game yielded 1,380 revisions across
the study arms. Each ZIP manifest reported the expected interval and
revision counts.

Drain gives the range in milliseconds across the two recoveries, including
the final pending, gap and count checks. Page and ZIP show median / maximum
milliseconds for six reads each per size. After each drain, read page one
with `availability_report.read` and build the matching cut with
`availability_report.snapshot` three times. Each call includes its own
read-only repeatable-read transaction. No writes intervene. The timings
exclude HTTP, browser rendering and manifest assertions.

| Games | Intervals per run | Drain ms | Page ms | ZIP ms | Witness KiB | Queued tables KiB | Drained tables KiB | ZIP KiB |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 6 | 109.5–126.1 | 15.4 / 34.1 | 27.9 / 34.1 | 37.5 | 128.0 | 288.0 | 12.3 |
| 4 | 24 | 204.5–243.0 | 28.9 / 36.8 | 54.2 / 61.8 | 79.6 | 176.0 | 512.0 | 39.1 |
| 10 | 60 | 553.5–626.2 | 38.0 / 43.6 | 105.9 / 154.9 | 167.7 | 304.0 | 1008.0 | 83.8 |
| 20 | 120 | 880.0–887.0 | 47.5 / 60.5 | 199.5 / 252.9 | 303.2 | 440.0 | 1720.0 | 158.2 |
| 30 | 180 | 1738.0–1811.8 | 69.8 / 157.9 | 357.2 / 522.2 | 466.3 | 616.0 | 2464.0 | 232.9 |
| 50 | 300 | 2995.2–3104.1 | 97.5 / 159.3 | 603.2 / 717.5 | 767.5 | 992.0 | 3976.0 | 382.1 |

Sizes show maxima across rotations. Witness bytes sum
`octet_length(market_delivery.witness)` before recovery. Table sizes give
growth since truncation, measured before and after drain by summing
`pg_total_relation_size` for the public `market_delivery*` tables,
`market_grade_history` and `market_opportunity_revision`. This includes
indexes, TOAST and allocated pages left by deleted rows. Idle growth in
these tables was zero. ZIP size covers the final archive in each rotation.
These figures exclude ordinary feed tables, other study evidence, WAL and
backups. A short run cannot predict steady-state disk use.

The shared host, especially the small-sample tails, limits precision.
The tape isolates synchronous publication and subsequent recovery. It
does not measure provider queues, multiple venues, deeper ladders, live
reference changes, concurrent verification, grading or long-run retention.
Before relying on these timings, repeat with representative concurrent
traffic and compare receipt-to-commit delay, queue age and disk growth
against an agreed budget. See also the [verification capacity scenarios](markets-capacity.md).
