# Concurrent Markets publication and recovery

This companion to the [isolated publication replay](markets-publication.md)
adds a concurrent dashboard reader, two exchange writers, a real verification
and paper execution path using mock transports, changing sportsbook prices
and interrupted recovery. All inputs are synthetic. The run used a private,
socket-only PostgreSQL 16.16 cluster and Python 3.14.10.

Both rotations showed higher median receipt-to-commit latency at 27 and
30 games with the study enabled. At 50 games the median change varied
from −2.8 to +100.8 ms. The slowest enabled commit took 1.57 s. The
ordinary probes met their read deadlines, but this replay cannot establish
acceptable latency for a live slate. Keep activation subject to owner
review of the remaining publication cost.

## Reproduction

From the checkout with PostgreSQL 16 configured for the SQL lane, run

```sh
PREDICT_MARKETS_MIXED=1 PYTEST_ADDOPTS=-s .venv/bin/python scripts/ci/postgres.py \
  --tests integration_tests/test_market_publication_load.py --report-dir "$(mktemp -d)"
```

For the two- and thirty-game comparison, set `PREDICT_MARKETS_MIXED=focused`
in the same command. The output includes observation-to-commit wait,
each dispatch and response relative to admission, elapsed time from the
last response to the persisted verdict, and verdict-to-execution completion.
The last response interval includes validation and pricing. These spans
overlap with the enclosing verdict time.

The [fixture](../integration_tests/test_market_publication_load.py) normally
runs one two-game pair. The extended run passed in 130.36 s. It visits
increasing slate sizes with ordinary publication first, then decreasing
sizes with the study first. Each arm starts with fresh study and native
tables. Timing varies with host load. After measurement we added an
explicit wait for the unrelated writer before claiming execution and
repeated the per-venue reconciliation over the full run. The three
publication waves are unchanged.

- Seed paired −110 references and a positive main on both exchanges for
  the first game. Start the study only in the enabled arm. Publish an
  unrelated nonpositive alternate concurrently with ordinary book reads.
  For enabled arms, verify both mains against an independent sportsbook
  response and separate exchange responses, then recheck the winner for
  paper execution.
- Stop consuming updates. Submit three waves of 24-level books to the two
  concurrent collection writers. Each main ask moves from 42¢ to 66¢, then
  returns to 42¢. Change every reference to −150 / +150 after wave one.
  The reader reopens Markets in repeatable-read transactions 30 ms after
  each prior read. Ordinary book probes share dispatch and budget with the
  verifier, one per venue during the comparison and each wave. Mock HTTP
  responses test scheduling. The deep books come from the authored tape.
- Rotate superseded snapshots before drain. Record delivery packet ordinals,
  stop the run, roll back one consumer turn and close the connection.
  Recover on a new connection. Compare the exported revisions in both
  directions with input contract IDs, pre-drain packet order and exact
  authored profit ratios. Verify interval membership, both outbound clocks,
  selection and fills. An empty denominator means no observation.

## Publication and pressure

Times are milliseconds from the shared wave receipt to the observed commit
for each main offer. They include preparation, connection and lock waits,
serial retry for new games and prior batches of the same venue. Pool both
rotations with nearest-rank percentiles. There are six waves per size and
arm and many offers share a commit, so tail precision is limited. Changes
in p50 are enabled minus ordinary for each rotation. Offers/s divides the
number of main offers by the sum of wave times through the last commit,
excluding verification, reference writes and pauses between waves.

| Games | Ordinary p50 / p95 / p99 | Enabled p50 / p95 / p99 | Δ p50 up / down | Offers/s ordinary / enabled |
|---:|---:|---:|---:|---:|
| 1 | 55.4 / 122.0 / 122.0 | 90.4 / 118.2 / 118.2 | 11.8 / 49.0 | 29 / 21 |
| 4 | 90.1 / 182.1 / 182.1 | 133.5 / 292.0 / 292.0 | 53.5 / 42.5 | 65 / 44 |
| 10 | 172.2 / 392.3 / 392.3 | 192.0 / 396.1 / 396.1 | -36.4 / 31.1 | 87 / 78 |
| 20 | 345.6 / 418.6 / 418.6 | 334.2 / 535.7 / 535.7 | 5.3 / -21.0 | 108 / 100 |
| 27 | 343.5 / 461.5 / 620.6 | 452.2 / 601.4 / 774.5 | 105.1 / 112.9 | 107 / 84 |
| 30 | 423.4 / 591.2 / 700.9 | 520.7 / 731.3 / 864.1 | 143.2 / 75.9 | 104 / 84 |
| 50 | 717.8 / 1115.2 / 1166.7 | 725.8 / 1327.9 / 1343.8 | -2.8 / 100.8 | 99 / 83 |

Each timing pair below gives ordinary / enabled. Worst identifies a game
in the slowest batch, indexed from zero, with K for Kalshi and P for
Polymarket US. Publication lock p95 includes SQL round trips through the
shared and venue locks or exclusive retry, pooled across attempts.
Reader p95 is the larger of the two per-arm p95s. Queue age is the
oldest accepted packet immediately before the rollback exercise. Growth
covers the public `market_*` tables with indexes and TOAST relative to
pre-Start, including allocated space after deletes. Both queue age and
growth are maxima across enabled runs. These snapshots exclude other
study tables, feed history, WAL and backups.

| Games | Worst ms (game, venue) | Lock p95 ms | Reader p95 ms | Queue age s | Queued / drained KiB |
|---:|---:|---:|---:|---:|---:|
| 1 | 122.0 (0 P) / 118.2 (0 K) | 5.3 / 4.5 | 35.9 / 30.4 | 2.7 | 256 / 352 |
| 4 | 182.1 (3 K) / 292.0 (3 K) | 59.2 / 92.5 | 32.3 / 28.6 | 2.8 | 272 / 704 |
| 10 | 392.3 (9 K) / 396.1 (9 K) | 178.0 / 149.5 | 82.2 / 47.0 | 2.9 | 320 / 1464 |
| 20 | 418.6 (9 P) / 535.7 (9 P) | 176.7 / 239.3 | 156.0 / 88.5 | 3.2 | 432 / 2488 |
| 27 | 636.4 (26 P) / 820.8 (26 K) | 199.7 / 242.2 | 104.7 / 122.8 | 4.0 | 512 / 3040 |
| 30 | 700.9 (29 K) / 864.1 (29 P) | 206.5 / 268.0 | 132.2 / 106.8 | 4.3 | 528 / 3360 |
| 50 | 1334.1 (49 P) / 1565.9 (49 P) | 260.2 / 287.6 | 220.3 / 169.4 | 6.1 | 792 / 4776 |

## Verification and recovery

The 14 enabled arms recovered all 1,136 intervals and all 1,732 expected
positive revisions. Every enabled arm formed two intervals per game and
venue, with one comparison across venues in game 0 before the consumer
stall. Each 10-game arm had **40/40 discovery and 2/40 verification
coverage (5%)**. All positives were in purchase range. Coverage
requires both outbound clocks. Each row below applies
separately to every indicated game in each rotation. A dash denotes
an empty denominator.

| Game and venue | Discovery | Verified | Verified in range | Conclusive | Execution |
|---|---:|---:|---:|---:|---:|
| 0, Kalshi | 2/2 | 1/2 | 1/2 | 1/1 | — |
| 0, Polymarket US | 2/2 | 1/2 | 1/2 | 1/1 | 1/1 |
| Each other game, each venue | 2/2 | 0/2 | 0/2 | — | — |
| Pooled | 1,136/1,136 | 28/1,136 | 28/1,136 | 28/28 | 14/14 |

All 28 venue checks across 14 comparisons met the one-second dispatch target
and five-second verdict window. From the committed observation the latest
second send took 272.19 ms and the latest persisted verdict took 833.1 ms.
Every fill followed a confirmed selection and an additional execution
read. No unsupported or duplicate fills appeared. Each arm type dispatched
all 112 ordinary probes and missed zero six-second read cutoffs. The
smallest remaining margin was 5.24 s. The fixture completed 1,232
dashboard reads. The one-comparison limit is deliberate fault injection.
These proportions describe interrupted recovery and cannot estimate
steady-state coverage or live latency.
