# Paper Trading capacity and storage

> Historical experiment under the original study limits. See the [current allocation and recovery rules](main-storage.md#allocation-and-rollover) for migration 174 onward.

Keep supplemental early checks off. In one synthetic burst, 12 additional early lines cost either one additional sportsbook object or 12, depending on which games they belong to. In both cases they needed 24 more Kalshi reads. The bulk sizing experiment fell below 96 MiB only after vacuum. With the [real admission guard](paper-admission.md) and 81 historical purchases, two mixed replays refused the next comparison at 841 and 846 total purchases. Keep activation, additional spending and any allocation change with the owner. No production observation or external provider call contributed to these measurements.

## What the collector does

- The reviewer retains committed positives before purchase screening. Local reconciliation costs zero provider reads. A compatible later ordinary update can corroborate terms. Neither that update nor an in-flight request proves a fresh check. Never count a missing quote as a rejected price.
- Only in-scope comparisons reach [admission](../app/storage/market_opportunities.py). The scheduler ranks purchase-range groups first across both exchanges, rotates by game and preserves whole comparisons. Weak in-window groups retain the [adaptive Markets policy](markets-capacity.md). Out-of-window and otherwise excluded lines do not create paid requests. A new purchase-range revision can enter even if an earlier weaker revision lacked capacity.
- A weak-only rate refusal or an actual Markets send can leave a five-second maximum local hint on the sportsbook worker. A weak reviewer comparison can wait before admission while the rate sample rules out capacity. The hint costs no extra reads and cannot authorize dispatch. Purchase-range comparisons bypass it. See [matched comparisons](paper-verification.md) for expiry, limits and measured savings.
- The [sportsbook reader](../app/collection/availability_sgo.py) checks ordinary work and checkpoint obligations, protected pages and rate slots, accrued working demand, discovery, rolling ceilings, live usage evidence, holds and request ownership. The legacy eight-object gate does not describe Markets capacity. Committed members can share a newly dispatched page only for the same league, event and start. Each line needs its own exact terms and member deadline. Group requests by paid ID, retain unknown charges, and charge a returned empty page at least one object. A batch of 12 returned events still costs 12 objects.
- The [exchange readers](../app/collection/availability_worker.py) retain ordinary priority, cooldowns, listing, request and decoded-byte guards, execution priority and live authority checks. A new arrival can invalidate a forecast. A separate execution read still determines fills.

## Coverage versus cost

The [slate replay](../scripts/replay_paper_capacity.py) uses the local object ledger, Markets rate admission, whole-group timing forecast and synthetic clocks. Four actionable games and 12 early lines arrive together. Each line stays present for 60 seconds. Assume an idle Kalshi reader, 125 ms for each of two 16 KiB responses, one fresh meter check and one paid exact-event page per admitted game, 50 requests per minute, one protected slot, sufficient day and cycle capacity, and no other due work. Successful checks end in a conclusive economic pass without execution. The three surplus scenarios below are hypothetical. They have no trading authority. The paced scenario waits in 250 ms increments before enrolling under a weak-rate refusal.

| Scenario | Captured / 16 authored | Both sends / 16 authored | Purchase range | Paid pages / objects | Exchange GETs / KiB | p95 wait / dispatch ms |
|---|---:|---:|---:|---:|---:|---:|
| Ordinary only | 0 | 0 | 0/4 | 0 / 0 | 0 / 0 | Unavailable |
| Markets-1 | 4 | 4 (25%) | 4/4 | 4 / 4 | 8 / 128 | 750 / 125 |
| Reviewer, zero additional credits | 16 | 4 (25%) | 4/4 | 4 / 4 | 8 / 128 | 750 / 125 |
| Surplus, 12 lines in one early game | 16 | 16 (100%) | 4/4 | 5 / 5 | 32 / 512 | 1,000 / 2,750 |
| Surplus, 12 early games, immediate | 16 | 6 (37.5%) | 4/4 | 6 / 6 | 12 / 192 | 1,250 / 125 |
| Surplus, 12 early games, paced | 16 | 16 (100%) | 4/4 | 16 / 16 | 32 / 512 | 13,500 / 125 |

These denominators deliberately include all authored positives in every arm. The legacy view alone would show 4/4 paired. The model assumes timely results and a successful usage check per paid page. In the empty-response arm six paid pages produced six paired checks and zero conclusive verdicts. A lost reservation followed by reopening the ledger left one held object, zero settled objects and 15 subsequent refusals. Do not assume that the interrupted request reached the provider. Missing meter and exchange cooldown fixtures admit zero groups. The script returns the terminal reason and wait by game. The 60-second age on unserved lines is the end of the authored trace.

At four purchase-range and 50 early games, the immediate and paced upper bounds are 6/54 (11.1%) and 49/54 (90.7%). Both protect 4/4 actionable checks. The paced case consumes 49 objects, 98 GETs and 1,568 KiB. Its 51.5-second p95 wait assumes no changes to terms. Five games lack request headroom. A dynamic slate, shorter validity, account usage elsewhere, live meter latency, and pressure from future executions all reduce transferable coverage.

The separate [five-wave model](../scripts/replay_market_capacity.py) reproduced the earlier 50-game stress result. With 250 changing in-window revisions, adaptive scheduling covered 37/50 overall, 6/50 at purchase range and 47/49 conclusive paired checks at 49 objects and 320 exchange starts. Of the 250, 90 were superseded or closed before service, 86 hit purchase reserves, 25 hit request reserves and two paired checks finished too late. Admission and dispatch p95 were 11.8 s and 400 ms. Removing internal purchase protection yielded 49/50 overall and 0/50 at purchase range. This earlier simulation omits both local rate hints. Its separate Kalshi hour preserved 9,800/9,800 ordinary starts with 9,998 total requests and 162,185,216 bytes. The unrestricted arm displaced 889 ordinary starts.

## Integrated replay

See the [follow-up trace](paper-acceptance.md#publication-and-recovery) for the contribution of cold registration, queueing, generation reads and reviewer delivery to these timings.

A disposable PostgreSQL 16.16 and Python 3.14.10 run used both rotations of the [concurrent publication fixture](markets-publication-load.md). The comparison used the existing Markets policy from base 8af00202 and the new policy during integration. Each arm ran its own ordinary-only control. These were separate process runs on a shared development host. Nearest-rank receipt-to-publication times in ms include concurrent writers and a repeated board reader. There are six waves per size and arm. Offers in the same batch share a commit.

| Games | Earlier ordinary p50 / p95 / p99 | Markets-1 | Later ordinary | Reviewer |
|---:|---:|---:|---:|---:|
| 2 | 68 / 143 / 143 | 88 / 211 / 211 | 83 / 188 / 188 | 95 / 286 / 286 |
| 30 | 382 / 561 / 665 | 419 / 637 / 772 | 410 / 648 / 864 | 441 / 754 / 1,140 |

Each policy reconciled 256/256 positive intervals through the full archive, 8/256 paired and 8/256 paired in purchase range, 8/8 conclusive and 4/4 selections filled. Both used four shared simulated event pages and 24 study GETs including execution. The deliberate consumer stall and Stop explain the unserved intervals. All 64 ordinary probes per policy and controls met the read deadline, with minimum margins of 5.252 and 5.299 seconds. Peak observation-to-admission times were 122 and 131 ms. From admission, peak paired dispatch was 162 and 255 ms, verdict 695 and 793 ms. Peak verdict-to-execution was 1,028 and 1,061 ms. The oldest pending packet at 30 games reached 3.85 and 2.86 seconds.

The first reviewer replay abstained on pending delivery. A newly arriving same-game alternate can change the winner. The replay now services that packet before claiming execution to establish that the alternate is nonpositive. It then deliberately stalls, prunes, stops, rolls back a drain, reconnects and reconciles all remaining waves. This extra drain also moves the start of backlog accumulation. The observed tail increase requires owner review under #215. These sample sizes cannot demonstrate live equivalence.

A subsequent two-rotation run with the shared evidence link and explicit source-clock checks gave the same 256 intervals, eight paired checks, four fills and zero ordinary deadline misses. At 2 games the ordinary p50 / p95 / p99 was 56 / 131 / 131 ms versus 68 / 138 / 138 ms with review. At 30 games the figures were 288 / 464 / 652 ms versus 321 / 527 / 623 ms. The worst observation wait, paired dispatch, verdict and subsequent execution were 128, 203, 764 and 1,024 ms respectively. The oldest pending packet reached 1.71 seconds. The smallest deadline margin was 5.236 seconds. The two runs show why one favorable p99 cannot establish non-interference.

## Physical storage and admission

The [incremental admission replay](paper-admission.md) adds prior history, repeated failed comparisons, real gate decisions, overlapping transactions and restoration. Use its first refusal and cost model for planning. The historical bulk results below isolate representation costs and intentionally bypass admission.

### Shared evidence and query costs

PostgreSQL stores all protected history on disk. The decision budget is an application admission check inherited from a [smaller installation](main-storage.md#allocation-and-rollover). It is independent of how many rows fit on screen. A 16 GiB shared SQL profile would allocate only 0.78% to the whole 128 MiB study. Check actual shared usage, physical disk, retention, backups and staging space before changing it.

The first admission of a `markets-2` revision already freezes the full body. Within that transaction [migration 172](../app/storage/migrations/172_paper_reviewer.sql) requires the same run, revision and exact JSONB equality after removing the admission-only fields and restoring the detection clock. A foreign key protects the admission. The revision retains the clock and query fields. Readers use `paper_revision_evidence.evidence` to recover the full detection. A different link, unlink or mismatch fails. An unadmitted revision stays self-contained. This does not touch old rows or depend on temporary working quotes.

| Study milestone | Original charge MiB | Shared evidence charge MiB |
|---|---:|---:|
| 1,000 fills, corrections and closes | 61.84 | 48.95 |
| Plus 2,000 revisions without checks | 78.59 | 64.91 |
| Plus 1,000 two-member inconclusive comparisons, before final vacuum | 115.03 | 104.42 |
| Same workload after final vacuum | — | 88.81 |

The fixture runs ordinary VACUUM on the revision relation after each bulk admission wave to measure the effect of reclaiming superseded large values. It performs no production maintenance. It bypasses admission to measure demand. In the last stage, 92,413,952 physical bytes included 4,800,512 index bytes and 72,630,272 TOAST bytes including their indexes. WAL generation was 127,175,000 bytes. A 19,732,534-byte dump restored into 109,607,959 bytes. All 4,000 reconstructed revision fingerprints, 1,000 fills and 2,000 grade versions survived. A second run measured 88.87 MiB charged. A real mixed ledger can retain dead pages longer. Use the transient and full-copy scenarios for planning.

On the second run the Offers query took 1.782 s server-side. It requests a smaller SQL projection over the run for matching, incident counts and denominators. Only visible attempt IDs fetch full check fields, and visible revisions fetch original terms. The application still scans projected rows and sorts intervals for exact cross-revision matches. The same page, including its membership cutoff and totals, matched the full report (5.214 s). The full ZIP took 18.342 s and contained 176,743,453 bytes compressed to 9,905,169. The 10 s per-statement guard remained in effect. These times are one local sample, excluding download and rendering.

### Full-copy baseline and conservative planning

The [sizing fixture](../scripts/benchmark_paper_storage.py) starts one real synthetic Kalshi main and alternate comparison, shared sportsbook read, execution and Stop. It bulk-copies the saved shapes in a private database to measure sizes beyond the allowed gate. Only the first execution tests actual selection. Cloned payloads intentionally repeat receipt IDs, use simplified game identities, retain full results even for inconclusives, and exercise the real indexes and correction trigger. This is a physical sensitivity test, unsuitable for financial inference.

| Cumulative stage | Physical MiB | Main indexes MiB | TOAST incl. its indexes MiB | Decision charge MiB | Of which reserved MiB |
|---|---:|---:|---:|---:|---:|
| One comparison and fill | 1.47 | 0.91 | 0.47 | 0.72 | 0.02 |
| 2,000 origins | 18.57 | 1.51 | 16.25 | 17.82 | 0.02 |
| 1,000 comparisons, all but one awaiting selection | 52.17 | 2.19 | 47.81 | 302.69 | 249.77 |
| 1,000 purchases, four aliases each, 2,000 grade versions | 61.01 | 3.20 | 53.11 | 83.67 | 23.44 |
| All 1,536-byte closes saved | 62.62 | 3.24 | 53.11 | 61.84 | 0 |
| 2,000 more revisions without further checks | 79.36 | 3.48 | 68.91 | 78.59 | 0 |
| 1,000 more two-member inconclusive comparisons | 114.38 | 4.09 | 100.51 | 115.03 | 0 |

Physical starts with allocated relation pages, including prior empty structures. The [cross-run charge](../app/storage/main_measurements.py) uses dedicated tables plus the greater of shared growth above the migration baseline or retained sizes with row allowance. It adds 384 KiB per unfinished or possibly late check, 128 KiB per outstanding execution obligation and 24 KiB per pending close. This is why a single bulk wave awaiting selection is impossible. Real admission serializes on the budget and additionally reserves for each incoming member. Physical growth per origin was 8,975 bytes, per further revision 8,778, per two-member comparison 35,269, per purchase with grade changes and claims 9,274, and per close 1,688. The extra inconclusive comparison added 36,717 physical and 38,219 charged bytes.

The whole budget is 128 MiB. The 32 MiB optional window pool is separate from 96 MiB for decisions. Delivery and timers count **inside** those 96 MiB and have their own 32 MiB sublimit with a 4 MiB packet margin. Windows need 64 KiB of remaining headroom. Diagnostics show the least spare fraction, current reservations, oldest packet, and a decision-only range after at least ten purchases spanning a day of attempt history. Its high case repeats retained bytes per fill. Its low case doubles those bytes and includes a pending close on every new purchase. Both require at least the empty single-member reservation for the final admission, counting its subsequent retained cost only once. Independent SQL and disk guards, concurrent reservations, corrections, future delivery and window pressure can stop admission earlier.

| Illustrative day | Fills | Extra revisions | Extra unsuccessful comparisons | Daily decision MiB | MiB at 1,000 | Additional fills with 12 MiB already used |
|---|---:|---:|---:|---:|---:|---:|
| Typical | 5 | 10 | 0 | 0.39 | 78.59 | 1,068 |
| Burst | 15 | 60 | 15 | 1.98 | 131.78 | 637 |
| Low fill | 2 | 120 | 18 | 1.78 | 892.16 | 94 |

Each day prices 64,848 charged bytes per purchase including its initial two-member comparison, then adds the extra rows above. With the [earlier window estimate](main-storage.md) of 19,115 bytes per observed game, 24 games/day add another 0.44 MiB/day in optional summaries. That pool can run out in about 73 days. Omission must remain visible. A reviewer with unknown prior exposure has unknown actual runway.

At the final bulk stage, adding hypothetical 12 MiB history, 8 MiB live delivery, 20 new pending closes and ten unfinished members brings decisions to 140.50 MiB. A 160 MiB decision pool plus 32 MiB for windows would leave about 19.5 MiB before the next reservation, a **64 MiB increase** requiring separate owner authorization. It cannot cover the low-fill case. This scenario predates the [incremental trial](paper-admission.md) and assumes more favorable page reuse. No allocation was changed. Prefer measuring actual mix before considering it.

### Duplication, backup and recovery

The original body was 19,362 serialized bytes, 7,256 bytes in PostgreSQL and 4,340 bytes with zlib. On the stress dataset, temporary ID-keyed compressed original bodies consumed 22,536,192 bytes versus 35,651,584 for full indexed revisions. Compressed groups of immutable attempt bodies and results consumed 25,133,056 versus 70,361,088 for full observations. A link-only index and two IDs used 311,296 bytes. These are lower bounds. Each still needs metadata, admission deltas, indexes, correction access, recovery and uncompressed working space. The final implementation shares the first immutable admission as described above. It does not group unrelated decisions into opaque compressed blobs. Already, identical renewals retain one material revision and bounded corroboration, while delivery shares event witnesses across up to 24 members.

The measured workload generated 117,411,840 WAL bytes from seed through the last comparison. WAL volume differs from peak retention. An isolated full logical dump consumed 23,803,837 bytes, a fresh restore database 138,509,335 bytes. Reopening verified 1,000 fills and 2,000 grade versions. Budget separate staging space for the 162,313,172 bytes of dump plus restored database **in addition to** source data, temporary files, WAL, encryption, older backups and the installation’s disk floor. An earlier legacy-shaped run took 7.610 s to read and 23.655 s to export. The reviewer stress read took 9.389 s and ZIP generation 24.010 s with the ten-second per-statement guard, producing 9,773,006 compressed bytes from 175,966,210 archive bytes. Repeated cloned data compresses favorably. This single server-side timing leaves limited margin for a slow host. The shared charge scan took 105 ms at this beyond-cap load. No simultaneous export, live allocation or host backup headroom is established.

## Reproduce offline

Use the project's isolated SQL lane with PostgreSQL 16 and an unused report directory per run. Set `PREDICT_MARKETS_REVIEWER=0` for the preceding policy. Use `PREDICT_STORAGE_ACTION=start_markets` for legacy-shaped bodies. Never load the sizing fixture into an installation.

```sh
.venv/bin/python -m scripts.replay_paper_capacity
.venv/bin/python -m scripts.replay_market_capacity
PYTEST_ADDOPTS=-s PREDICT_MARKETS_REVIEWER=1 PREDICT_MARKETS_MIXED=focused \
  .venv/bin/python scripts/ci/postgres.py --report-dir "$(mktemp -d)" \
  --tests integration_tests/test_market_publication_load.py
PYTEST_ADDOPTS=-s .venv/bin/python scripts/ci/postgres.py --report-dir "$(mktemp -d)" \
  --tests scripts/benchmark_paper_storage.py
```
