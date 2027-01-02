# Paper Trading admission under load

> Historical experiment under the original study limits. See the [current allocation and recovery rules](main-storage.md#allocation-and-rollover) for migration 174 onward.

Two replays stopped at **765 and 760 new purchases** after 81 historical purchases each. The decision pool refused the next two-member comparison while optional summaries and delivery still had capacity. Keep current limits in place pending an authorized host check. The replay supplies no evidence of actual server headroom.

## First refusal

| Disposable checkpoint | Study relations MiB | Indexes MiB | TOAST MiB | Decision charge MiB | Of which held MiB |
|---|---:|---:|---:|---:|---:|
| Stopped history, 81 fills | 13.84 | 1.42 | 10.94 | 13.32 | 0.38 |
| First new paired admission pending | 14.80 | 1.44 | 11.82 | 15.27 | 1.38 |
| Refusal, 846 total fills | 89.91 | 5.45 | 74.22 | 94.80 | 6.87 |
| After Stop and grade updates | 92.25 | 5.48 | 74.22 | 97.02 | 6.75 |
| After ordinary vacuum | 82.77 | 5.48 | 65.12 | 87.46 | 6.75 |

The relation sum includes allocated baseline pages, optional summaries, indexes and TOAST. The index column excludes TOAST indexes, which are included in the TOAST column. At refusal, 81,215,488 retained bytes plus 10,985,472 delivery bytes and 7,200,768 reserved bytes left 1,261,568 bytes free. Windows occupied 1,286,144 bytes. No delivery packet awaited processing. The cost of concurrent open timers was substantial because all games were compressed into minutes. The accelerated test also leaves less time for reuse of dead pages.

There were 4,254 retained revisions, 846 fills and 1,016 grade versions across both runs. Of 2,300 members admitted after restart, 1,530 were simulated confirmations, 616 price moves, 138 inconclusive checks with both legs present and 16 interruptions with a missing leg. Those 16 missing responses and 37 outstanding closes account for the entire reservation at refusal. After Stop, the outstanding close count fell to 32. Updates to existing history can push usage above 96 MiB even when new admissions fail closed. Vacuum reduced this charge but cannot promise another admission or reclaim live evidence.

## Repeat with explicit reservation checks

The final harness also checks the required bytes immediately upon refusal, wraps packet append in the normal delivery fault handler and verifies the counts of shared bodies, claims and outstanding obligations. A second private cluster refused after **760 new purchases** or 841 total. The incoming pair needed 1,271,477 bytes with 1,234,016 free. Neither member acquired an evidence link and no partial pending comparison remained. At refusal the decision charge was 94.82 MiB with 6.75 MiB held for 32 closes and 16 late receipts. After Stop it was 97.19 MiB, then 86.94 MiB after vacuum.

All 1,704 intervals retained 4,254 revisions, including 2,532 sharing a linked first admission and 1,722 standalone detections. The database held 3,364 occurrence claims and 1,010 grade versions. Variation of five purchases under the same modeled demand shows why the measured limit is a range. Snapshot lifetimes, background maintenance and page allocation can all change the next refusal.

## Recovery and query cost

The first run generated 141,504,640 WAL bytes through refusal and 144,708,536 through Stop and grading, relative to the empty migrated fixture. These are cluster log deltas, independent of peak WAL retention. The 17,612,830-byte logical dump restored to a 97,467,415-byte database. Budget 109.75 MiB just for that dump plus restored copy alongside the source. Matching fingerprints and 7,077,888 bytes of outstanding reservations survived restore. Study relations in the fresh copy occupied 72.01 MiB and charged 78.40 MiB. Repacked pages explain part of the difference. Restoring a backup is a recovery operation, never a way to bypass admission.

At the limit, reading the shared usage counters took 32 ms. After Stop and vacuum, the most recent run’s Offers query took 4.265 s, the matching full report 7.223 s and its ZIP 35.017 s (131,144,847 bytes compressed to 9,502,337). This is server-side work before the visible-page query optimization, on a shared development host at reduced CPU priority, excluding download and rendering. The [workspace API](../app/dashboard/research_workspace_api.py) allows ten seconds per SQL statement and 45 seconds including time queued behind another study read. The unqueued ZIP fits with limited margin. Keep those limits and the separate control lane. Avoid inferring production speed from a single replay.

The two largest relations after Stop were observations (46,194,688 bytes) and revisions (28,418,048 bytes). Already-linked revisions recover their full detection through the immutable first admission. Unchecked revisions must retain their own body. The [representation comparison](paper-capacity.md#duplication-backup-and-recovery) shows potential savings from compressing bodies or groups but omits some metadata, indexes and read costs. Keep the current shared links, bounded renewals and versioned correction history. Grouping comparisons into opaque blobs would require decompressing unrelated rows to restore exact filtering. The 9,691,136-byte timer relation also counts while allocated, even after a queue drains.

## Cost of 1,000 additional purchases

The first run grew by 85,434,368 charged bytes over 765 new purchases, or 111,679 bytes per fill including failures, timers and outstanding obligations. At five fills per synthetic day that adds about 0.53 MiB per day, with differences from delivery peaks and timing of page reuse. The [per-origin and adverse workload estimates](paper-capacity.md#full-copy-baseline-and-conservative-planning) remain useful for other ratios of unchecked revisions and failed attempts.

| Planning sensitivity | Decision MiB including prior history |
|---|---:|
| First trial's 13.32 MiB history plus average growth through refusal × 1,000 | 119.83 |
| Repeat's 13.36 MiB history plus average growth through refusal × 1,000 | 120.55 |
| Early growth through the first 160 new fills × 1,000 | 171.08 |
| Early case plus another 8 MiB of delivery, 10 pending members, 20 missing closes, 1.25 MiB for the next pair and 2.22 MiB for Stop and corrections | 188.02 |

These are extrapolations. They do not establish 1,000 successful admissions. The earlier 160 MiB decision proposal misses the early-growth sensitivity. If an authorized host review confirms space and the observed installation mix warrants it, consider **224 MiB for decisions and the unchanged 32 MiB for windows**. This costs another 128 MiB of potential study usage with about 36 MiB above the stress case. This is a planning option only. Delivery stays nested and keeps its 32 MiB limit. Even this cannot cover a prolonged low-fill slate with many rejected revisions. No application allowance, disk allocation or provider capacity changed here.

The owner or authorized operator must first measure the target installation's actual database and board usage, study charge across runs, free disk, WAL retention, backup rotation and staging requirements. At 1,081 total purchases, even linearly scaling this small dump and restore pair costs about 140 MiB in addition to the live source. Reserve separate room for temporary files, encryption, other retained data, the 1 GiB disk floor and [shared SQL runway](../app/collection/current_storage_policy.py). Recheck the existing safeguards against the combined demand, test restore with the target data shape and seek separate approval before any allocation change or activation. No host was inspected for this trial.

## What the replay tests

The [earlier bulk test](paper-capacity.md#physical-storage-and-admission) measured payload costs, including 104.42 MiB charged before final vacuum and 88.81 MiB afterwards. Copying rows directly could not demonstrate how many purchases the application would admit. This [replay](../scripts/benchmark_paper_admission.py) uses a private PostgreSQL 16 cluster, the unchanged application limits, no provider traffic and no additional allowance. All measurements are synthetic.

* One paired Kalshi comparison runs through the verifier and paper executor with authored HTTP responses. Eighty additional purchases build prior history. Stop, reconnect and Start leave all of it charged. The next run targets 1,000 **additional** purchases or first refusal.
* Each batch has ten distinct occurrences with two offers each. Prices of .49 generate unchecked positive revisions. On half the occurrences .47 generates an unsuccessful comparison. At .48 both offers compete again on changed economics. This sizes five revisions and three admitted members per purchase on average, including a failed two-member comparison every other game. Four of every five failed comparisons simulate a price move, the rest incomplete outcomes. Every hundredth game lacks both exchange receipts on its failed comparison.
* The harness builds delivery witnesses directly. Real append, drain, timers, local checks, evidence sharing, transactional enrollment, comparison resolution, occurrence claims and capacity checks run. It selects the synthetic groups directly, outside ordinary scheduling. The .47 to .48 sequence stresses additional work even when the scheduler might skip or defer a retry. The harness copies receipt and execution shapes from the seed and authors their outcomes. This tests storage capacity only. It cannot establish economic correctness, eligibility, verification rates, latency of ordinary collection or feasible daily throughput.
* Each completed batch writes an optional summary per game and representative pending grades. About one in five purchases receives a conflicting grade update. Both use the real grade history trigger. Compressed close payloads leave the latest 16 fills per run outstanding. These are sizing shapes, including an extra grade update after Stop. They do not test sporting-result adjudication or prove a valid closing line.
* Reconnect every batch. On refusal, stop new work, finish the retained grade updates, measure again, run plain VACUUM ANALYZE in the disposable database, dump and restore into a fresh database. Compare detection fingerprints, attempts, execution, grades, claims and close rows. Verify Offers matches the full report for the same cut and test ZIP integrity. Never use the harness against an installation.

## Reading the limits

[Admission](../app/storage/main_measurements.py) charges the larger of shared table growth and logical retained evidence plus row overhead. Dedicated history, claims, rule versions and transient delivery are additional charges. Relation sizes include indexes and TOAST. New cohorts serialize on the shared generation counter. Pending checks reserve 384 KiB each, unfinished execution obligations 128 KiB each and missing closes 24 KiB each. An interrupted check can still receive a late receipt. A complete negative check no longer needs that allowance.

The 128 MiB study allocation splits into 96 MiB for decisions and 32 MiB for optional windows with a 64 KiB margin. Delivery and timers sit **inside** decisions, limited to 32 MiB with 4 MiB packet headroom. More disk by itself would leave all of these rules intact. Pagination and SQL filtering reduce the work needed to read the ledger. They leave retained evidence and indexes on disk.

The incoming reservation per member is 568 KiB plus three times its encoded original. Free bytes can therefore remain at a genuine refusal. Both forecast scenarios now require room for the last temporary admission, at minimum a single member before the original. With 512 KiB free and 64 KiB retained per fill the old range was 3–8 additional fills. The revised range is 0–0. Larger cohorts or a competing reservation can still stop earlier. Fewer than ten fills or less than a day of observed attempts yields unavailable, including these accelerated runs.

[Overlapping transactions](../integration_tests/test_main_measurements.py) pin a stale snapshot before the winning two-member cohort commits. Only one fits under the reduced test cap. The stale writer receives a serialization failure, its retry sees decision capacity exhausted and no losing game or partial member survives. The same suite forces optional-window and shared SQL exhaustion and checks late reservations across reconnect. [Delivery tests](../integration_tests/test_availability_replay.py) force the nested limit, lose a tail and damage a witness. Markets publication survives pressure, gaps block unsafe continuation and recovery replays the intact prefix after rollback.

## Reproduce

Use the repository's disposable PostgreSQL 16 lane and a fresh report directory. Set `PREDICT_ADMISSION_COUNT=6` for a quick smoke test only. A pytest thread dump at two minutes is a diagnostic during the long sizing run. Require the final process result.

```sh
PYTEST_ADDOPTS=-s .venv/bin/python scripts/ci/postgres.py --report-dir "$(mktemp -d)" \
  --tests scripts/benchmark_paper_admission.py
.venv/bin/python scripts/ci/postgres.py --report-dir "$(mktemp -d)" \
  --tests integration_tests/test_main_measurements.py integration_tests/test_availability_replay.py::MarketsDelivery
```
