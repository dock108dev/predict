# Predict staging qualification, December 2026

[Integration tracker](https://github.com/dock108dev/predict/issues/198) · [Deployment controls](hetzner.md#checked-staging-maintenance) · [Validation](CI.md#checked-staging) · [Alternate-line study](alternate-priority.md)

The engineering objective is to get an eligible price to its reader in time, with enough evidence to explain a purchase or refusal. Measurements below distinguish synthetic arrivals, frozen market data and the running application. The deployment ledger and exact checked revisions belong in the integration tracker so another commit is unnecessary after installation.

## How to interpret the timing results

The serial comparison uses staging 48032d6a with the original single writer. Five rotated pairs used identical scheduled arrivals per fixture on local PostgreSQL 16. Each pairs a completed publication with the same count and economic digest. A timestamp measured from scheduled arrival includes any time the replay could not issue the call. Concurrent reads can see different amounts of committed work. The separate frozen comparison keeps the exact revisions constant. Neither is a provider speed measurement.

| Workload | Sides | Median seconds, serial → two venues | Scheduled arrival to save ms, median / p95 / p99 | Slowest venue and game median ms |
|---|---:|---:|---:|---:|
| One-game burst | 262 | 0.681 → 0.498 | 401 / 681 / 681 → 332 / 498 / 498 | 430 → 332 |
| Four games | 1,008 | 2.762 → 1.801 | 824 / 1468 / 1473 → 359 / 514 / 519 | 898 → 379 |
| Four with Upcoming and study readers, initial | 1,008 | 3.178 → 2.445 | 1295 / 1882 / 1888 → 528 / 1158 / 1163 | 1359 → 734 |
| Four with readers, integrated sizing and publication | 1,008 | 3.267 → 2.267 | 1316 / 1955 / 1976 → 568 / 998 / 1019 | 1393 → 674 |
| 27 paced over 30 seconds | 6,804 | 29.939 → 29.930 | 86 / 163 / 213 → 79 / 124 / 172 | 88 → 80 |

The integrated mixed improvement is **30.6%**. The first estimate of 23.1% measures overlapping work. Integrated runs ranged from 3.187–3.545 and 2.228–2.434 seconds respectively. Peak queued batches fell from 28 to 19. Client CPU was 1.64 → 1.65 seconds, peak RSS about 185 MB in both and write-ahead log volume 16.21 → 16.22 MB. Completing the equal-count Upcoming read took 373 → 334 ms. Earlier in the initial comparison, a read at 1.15 seconds returned 360 → 528 sides in 410 → 666 ms. More data was ready, but the user also waited longer for that particular read.

At 27 games, the arrival schedule capped throughput at 226.8 sides per second. Local queue p95 fell from 79.2 to 1.8 ms. Client CPU was 10.53 → 10.24 seconds and log volume 99.87 → 99.77 MB. In the overload case 6,804 sides arrived over eight seconds. A 50 ms stall affected batches containing game 19 on Polymarket US. A synthetic expired record consumed almost all logical capacity at startup. All sides drained in 20.549 seconds, with a peak of 136 scheduled batches waiting. The overload rate of 850.5 sides per second was unsustainable.

Five additional paired runs instrumented the same 1,008-side case with a client cursor counter and a checkpoint on either side of each disposable database run. Elapsed time was 3.104 → 2.257 seconds. Median client SQL executions fell from 2,335 to 1,575 including the readers. PostgreSQL 16 relation writes across the private cluster rose from 15.93 to 16.27 MB while WAL was 16.44 → 16.43 MB. These counts include the final equal-population read and are distinct from physical device traffic. Median batch service rose 60 → 80 ms and its worst value fell 316 → 254 ms. The local publication lock took 0.17 → 0.24 ms median and commit took 0.21 → 0.26 ms. Overlap and reduced queueing improved delivery despite more expensive individual transactions.

### Reading identical revisions

Five rotations over 6,804 frozen selections gave 4.678 → 3.456 seconds for the complete study sampler, 2.391 → 2.239 seconds for Upcoming and 1.555 → 1.537 seconds for the worktable. One-game raw reads took 18.55 → 19.27 ms and Inspector 5.87 → 5.93 ms. The 1,008-side worktable took 234 → 256 ms with the same 131 ms median SQL time. These latter measurements show no general speedup for small reads. The changes target expensive full evaluations.

On a separate 168-side deep ladder, decoding the linked JSON row and reference together cut the equivalent full raw read from 29.27 to 18.06 ms median over 12 rotated comparisons. The former predicate could repeatedly decompress the same large snapshot. It still uses exact fractions and the same classification for every offer. An isolated 257-line reference benchmark took 24.13 → 8.73 ms after indexing main lines and then caching only the exact two-odds arithmetic. Every receipt, role, time, fee and assignment still gets checked. This CPU result cannot be added to the publication improvement.

### Trade-offs

* Publication uses one ordered path per venue. A shared-game conflict rolls back before reacquiring exclusive protection on a new snapshot. The retry honors source pauses, Stop, original deadlines and the currently committed revision. The serial fallback remains available.
* Each independent batch has at most 24 sides. With mixed readers, split single rows took 2.523 seconds, a pipeline 2.431 and multi-row VALUES 2.445. VALUES keeps the existing transaction boundary. The marginal pipeline difference did not justify another driver mode.
* A game/venue index reduced identifier lookup by about 0.06 ms and added 140 KB of log traffic for the first 1,008 heads. Reused sessions saved 4.4% on the mixed case but would need their own authority, cancellation, restart and advisory lock lifecycle. Both remain experiments.
* A single-level sizing estimate is accepted only after the ordinary fee-rounded order fits and the next tick exceeds the cap or the fee-free maximum. Multi-level or uncertain cases use the original search. The independent review matched 2,000 varied fee, grid and shortage examples. The permanent regression compares the full cent grid for both venues and both increments.

## Retention and recovery

The old 384 MiB logical ceiling was exhausted around 78 seconds into the 27-game workload. The hosted profile allows 16 GiB of shared data and 8 GiB of board data including indexes and large values. The 4 GiB logical snapshot allowance is inside the board allocation. Current links, short-lived inspection history, archive queues and frozen paper evidence have different owners. Only unreferenced, eligible revisions can rotate. The application retains the original account, quota, reservation and free-space guards.

| Changed-price control, 720 s | Four games | 27 games |
|---|---:|---:|
| Published / scheduled | 24,192 / 24,192 | 163,296 / 163,296 |
| Batch delay p50 / p95 / p99 / maximum ms | 75 / 109 / 149 / 289 | 94 / 241 / 1822 / 3358 |
| Retained snapshots | 13,110 | 88,404 |
| Linked current heads | 1,008 | 6,804 |
| Logical / physical board bytes at end | 313,077,408 / 175,267,840 | 2,006,527,270 / 1,191,018,496 |
| Custom dump bytes | 36,275,539 | 230,778,726 |
| Dump / isolated restore seconds | 4.40 / 7.13 | 23.15 / 42.24 |

Both standalone restores matched original counts, summed logical bytes, fingerprints over snapshot IDs and payloads, and links back to the correct offers. A separate read-only dump from the installation took 107 seconds for 1,467,660,081 bytes. It restored into a private socket-only PostgreSQL 16 cluster in 98 seconds including setup checks. Original input, verification result and execution fingerprints agreed over 3,766 observations, 341 decisions and 46 purchases. All 3,146 current links resolved among 6,286 snapshots. No invalid indexes appeared. The single unvalidated constraint matches migration 096 on the source. This was data recovery with ownership and grants excluded. It does not certify offsite retrieval or credential recovery. The private temporary cluster and copy were removed.

Five rotated trials over 306 retained payloads measured data, indexes, WAL, complete reads and reconstruction. PostgreSQL JSON occupied 5.27 MB, compressed complete records 3.15 MB, and compressed changes against independent immutable bases 1.74 MB. Median write times were 398, 240 and 522 ms. Median complete reads were 223, 162 and 179 ms. Dumps took 2.60, 3.21 and 1.70 MB. Each restored exactly and the prototype rejected a damaged base. The variants measure storage alone. Opaque compressed fields would require new indexed current projections, reader changes, retention dependencies and a different rollback procedure. Keep PostgreSQL JSON while ordinary rotation sustains the workload.

### Sustained mixed replay

In a second, 21-minute run, two venue writers replayed 42 turns of 30 seconds. The replay alternated changed prices, identical prices, quantity changes and removals. It refreshed reference timestamps every four minutes, sampled Administration and a disposable study every minute and read Upcoming every 45 seconds. It replaced the writer object after turn 21 without resetting PostgreSQL. This measures writer recovery within a process. Installed service restarts are recorded separately.

| Scheduled work | Four games | 27 games |
|---|---:|---:|
| Completed / due | 42,336 / 42,336 | 285,768 / 285,768 |
| Changed / unchanged / withdrawn | 30,111 / 11,967 / 258 | 203,268 / 80,796 / 1,704 |
| Arrival to save ms, p50 / p95 / p99 / maximum | 72 / 135 / 289 / 541 | 119 / 5,392 / 8,859 / 12,459 |
| Peak scheduled batches outstanding | 2 | 119 |
| Sides committed within five seconds | 100% | 94.36% |
| Upcoming seconds, median / p95 / maximum | 0.49 / 0.93 / 1.15 | 3.45 / 6.31 / 8.62 |
| Administration plus study, seconds, median / p95 / maximum | 0.82 / 1.05 / 1.05 | 6.21 / 8.08 / 8.36 |
| Client CPU seconds / peak bytes | 79.3 / 183,336,960 | 616.3 / 468,090,880 |
| PostgreSQL log bytes / physical board bytes | 1,008,406,448 / 178,176,000 | 6,718,185,936 / 1,322,582,016 |

The last scheduled batch finished 0.30 seconds before and 0.14 seconds after the end of the respective arrival schedules. Both retained every head at sequence 52. At 27 games, three-minute peaks in logical MiB after warmup were 2,071, 2,040, 2,072, 2,077 and 2,059. Physical peaks were 979, 1,115, 1,169, 1,170 and 1,261. Reuse is evident, but physical allocation can still grow in steps with vacuum and workload. A backup needs space for the full database including retained evidence. Neither log volume nor allocated size is a measurement of device writes.

**Exchange time available to readers.** For each priced input use its scheduled receipt through the earliest of 30 seconds, end of the simulated buying interval and end of the test. Start counting usable time only at save completion. Include a second calculation that counts every withdrawal as lost time. The fixtures use repeated modeled sides, with 22 of the 27 games reaching the five-minute cutoff at minute 20. They do not provide the universe of actual offers. The four-game calculation covers 40,320 side intervals including 215 withdrawals. The larger one covers 274,680 including 1,452 withdrawals. Available time was 99.72% and 96.31% excluding withdrawals, 99.18% and 95.80% including them. Worst venue-game excluding withdrawals was Polymarket US game index 2 at 99.71% and index 3 at 95.92%. These bound the time remaining at the exchange layer. Independent reference, interruption, liquidity and consumer checks can only reduce the opportunity set. No 95% pass rule follows from this.

### When cleanup holds a writer

Deleting an entire backlog of retired snapshots while holding the publication slot delayed both exchanges. Cleanup now retires up to 1,024 unreferenced revisions at a time, using a fixed horizon. It releases the database locks and the writer slot before the next chunk. Identity and reference work can run between chunks. A Stop, pause or failed transaction cannot advance the cutoff. The old report of "ready" without a retirement count also hid how much work remained.

In a 780-second diagnostic, two spawned sampler processes, an Upcoming reader, periodic reference changes, a concurrent dump, simulated independent checks and a writer restart competed with 27 games. Both variants completed 176,904 sides, including 47,060 unchanged and 1,136 withdrawals. The mock account allowed eight distinct requests and refused the next five at its cycle limit without charge. Dump time was 16.0 → 17.0 seconds. These are individual stress runs. Do not add their changes to the paired publication estimate.

The longest maintenance turn fell from 4.008 to 0.576 seconds, and the longest wait for the slot from 4.008 to 0.579 seconds. Arrival-to-save p95 improved from 527 to 331 ms, **but p99 rose from 2.46 to 5.36 seconds**. The worst batch was due at 630.000 seconds. The test did not start its save until 638.661, acquired the slot in 0.021 ms and finished at 638.832. The replay had made the Kalshi producer wait for *all* cleanup chunks and intervening identity turns. Polymarket US, running independently, had a maximum delay of 1.21 seconds in that run. This is why the integration tracker also reports a separate replay with the application's own maintenance task. Retain elapsed time from scheduled arrival in all comparisons.

## Delivery from discovery to the decision

A market in the catalog can still have no book. Treating the discovery timestamp as an existing price discarded 384 of 384 first Kalshi sides in the reproduction. All now reach the writer. The cross-league test adds eight NHL markets to 192 NBA markets. Quiet books enter renewal six seconds before expiry. Only an applicable confirmation can renew the clock. Disconnection, interruption and a new empty ask have distinct consequences. Empty Polymarket US sides must precede a subsequent re-entry, even when the currently stored ask came from an independent request. A split frame can have one accepted side and one excluded side. The receipt must retain both. A retry in serial mode also rechecks expiration.

Four Jacksonville–Dallas replays with 103 alternates used retained sportsbook pages, shifted clocks and authored exchange books. They produced 1,869, 1,871, 1,871 and 1,873 normalized quotes. All 168 authored sides reached each Dashboard read, 98–100 were priced and 66–70 lacked a complete pair or second trusted book. The remaining sides can have other outcomes. A separate complete ladder verified all 103 alternates and the main in both Dashboard and study reads. Byte limits, malformed input and incomplete evidence still cause refusals.

The ordinary worker had been imposing a blanket delay after a page. In an emulated final hour, 24 games got 225 of 480 scheduled starts with the former wait and 480 of 480 with the current scheduler. At 27 games it served 20 turns per game, 181 seconds apart including a simulated one-second page. This assumes available credits, working transport and one page per game. Account restrictions and competing requests apply independently. A due or in-flight request cannot be displaced. A future turn leaves time for a fresh independent check if the locked recheck still fits.

**Authenticated browser fixtures.** A saved board now needs a matching alternate odds range. The inclusive ±500 filter uses the exact ask for known alternate spreads and totals. In a two-offer test, SQL took 33–36 ms but the prepared board could add 3.47 seconds. With an active view the scheduler can now rebuild in one to five seconds according to recent build cost. An unchanged book with no reference could previously wait beyond 15 seconds without a rebuild. It now triggers a coalesced refresh. The confirmation time advances independently of the price-change time. Separate controlled comparisons measured changed-ask receipt to paint at 3,590–3,661 → 50–113 ms and unchanged confirmations at 4,734–4,802 → 743–789 ms. The respective Inspector results were 240–250 and 860–889 ms. Simulated phone return took 26–42 ms. These are individual local comparisons, with timing relative to the previous build. They cannot predict hosted tails.

## Purchase windows and after-fee parity

Count mains in (5,60] minutes and alternates in (5,30]. Preserve missing roles and missing evidence as uncertainty. Use the saved counter definition in reports. Never add earlier differently defined peaks, gaps or observations to a new definition. A positive observation in an incomplete comparison is a lower bound. A game with no sample is different from a complete zero. Reasons for not enrolling another group include an existing purchase, pending work, cooldown, identical failed terms and attempt capacity.

The December 27 evening study stopped at 02:00:00 UTC on December 28. The signed-in export and retained export agree on 49 observed games and six sampled during a buying window. Two were incomplete with positives, four unknown, none complete zero. The earlier study is a separate cohort. The legacy 625 game samples all had some missing information. They saw 128,921 repeated side readings. Of these 40,717 were evaluated, 40,677 rejected and 40 qualified. The weakest sampled game was Jacksonville–Dallas with 262 evaluated of 24,360 readings. Legacy counts include inapplicable sides. They cannot establish eligible market coverage, missing opportunities or a win rate.

| Historical loss or result | Count |
|---|---:|
| Stale / stream interruption | 52,789 / 2,989 |
| Interrupted reference / missing reciprocal pair / fewer than two books | 10,902 / 2,386 / 18,870 |
| Edge below threshold / effective odds out of range / insufficient displayed size | 22,564 / 13,354 / 4,696 |
| Contenders / comparison groups / distinct billed requests | 7 / 5 / 4 |
| Independently confirmed contenders / selections / fills | 2 / 1 / 1 |

Reasons are diagnostics from the original samples, not a partition of newly eligible sides. Repeated positives do not automatically create a comparison. Philadelphia had three changed classifications, one edge reversal and one busy refusal with no request. Memphis offered two confirmed mains. The winning under 220.5 had probability 588/1171 and risked 21.88 × $0.43 + $0.59 = $9.9984. The exact net expectation is about $0.9883, or 9.8847%, ahead of 7.1029% on the other main. A separate fresh execution took 2.042 seconds after a 3.988-second verification. Each had its own five-second limit, bounded earlier by expiring evidence. The Dashboard target of $25 net winnings used 46.04 contracts and $1.24 in fees for 9.8924%. The independent calculation agreed on the seven detections, seven outcomes and one execution. No change to the $10 all-in study maximum, ±300 effective odds, 3% cutoff, cooldown, pending group or one-fill policy.

A separate injected $0.43 offer could qualify even though the fee terms had already expired. A new price clock cannot renew independent identity, phase, fee, contract or depth evidence. Apply the earliest dependency before treating even an empty or above-limit book as decisive. Otherwise an expired rejection can wrongly eliminate a competitor. Repeat the check when saving the joined verdict and when admitting the fill. A disposable receipt crossing the fee boundary after pricing changed from filled to abstained with both requests retained. When a detection expires within five seconds, distinguish the observation expiry from a late provider check.

The saved purchase was unresolved at the evidence cutoff. No matching decisive stake exists for a realized comparison in those exports. Use the December 31 review in [#170](https://github.com/dock108dev/predict/issues/170) to compare the original decisions with their own grades. Never substitute current prices.

### Future comparisons

Under the original definition, surplus changing from 1,700 to 1,850 can reopen a failed 39.55-contract order. Under the proposed version, complete supply above 39.55 is equivalent only for retry. Keep actual depth for the decision. Preserve shortage, restoration and incomplete depth separately. A new peer alone cannot reopen failed terms. Both existing studies and the ordinary new-study path retain the original definition and four groups.

| Per-game cap, two-game pressure test | Original groups / modeled charges / budget refusals | Surplus rule groups / modeled charges / budget refusals |
|---|---:|---:|
| Four | 8 / 8 / 0 | 8 / 8 / 0 |
| Eight | 13 / 10 / 3 | 10 / 10 / 0 |
| No binding group cap | 17 / 10 / 7 | 10 / 10 / 0 |

These tests used disposable enrollment and a finite simulated account with 15 objects, two already used, two reserved, one protected and six requests per minute. Raising the limit displaced one of game B's four paid checks under the original rule. The future rule preserved all four. Replaying only saved evening inputs under the proposed rule changed seven contenders to four, five groups to three and four paid requests to three. One excluded group had no paid request. The Memphis choice stayed the same. The extra counterfactual outcomes are unknown. Keep four groups and test the surplus rule in a separately versioned future study. Keep the full alternate evaluation. Dropping the second pass in the [NBA comparison](alternate-priority.md) lost five of fourteen qualifying screens.

## Account costs and future checks

A read-only ledger query at December 28 03:50 UTC covered the first 22h50 of the December 27 Eastern operating day. The day includes more than the evening study. Costs were 1,994 ordinary requests for 2,062 objects, 420 discovery requests for 706 objects and ten independent requests for ten objects. There were two unsent reservations and 18 objects still unresolved. No separate parent-linked retry charge appeared in this sample. Three observed contention refusals across the day do not establish that any purchase was lost. Retained three-game pages in a separate export charged three objects per page. Sharing an HTTP request alone does not buy more coverage.

The last recorded meter at 03:23 UTC read 42,279 of 100,000. Initial usage plus settled charges gave 42,280. One additional accounted object, the observation lag, 5,000 reserved, 374 interrupted across the account and no active holds gave 52,346 objects of estimated account headroom. The ledger authorizes nothing by itself. Actual spending remains subject to the current meter, checkpoint protection, source controls, 50 requests per minute and 300 objects per 15 minutes, among other limits.

Based on this partial day and the owner-expected January 12 reset, continuing at 2,920 objects/day projects 43,938 objects, within headroom. With 75 full-day games, 22 hourly plus 20 final-hour updates each and unchanged other traffic, 3,903/day projects 58,728 objects, short by 6,382. There is no verified provider reset in this snapshot. The operating planner can restrict refreshes before the account is exhausted. Reconcile [the usage reports](sportsgameodds-operations.md) against the actual plan and interval on [January 5 and January 10](https://github.com/dock108dev/predict/issues/204). No budget increase or provider purchase follows from this scenario.

## How validation earns its cost

Eight earlier successful hosted Full runs spanned 734–886 seconds with median 843. The [#188 PR](https://github.com/dock108dev/predict/actions/runs/52196917555) took 842 seconds and 91.17 active runner minutes. Supplemental SQL ran 151–823 seconds, alongside the regular shards and browser. This was a different changed-path selection, with 98 supplemental cases, two overlapping a whole-module selection. A staging push also builds role images. Use same-trigger runs when comparing cost.

[Checked staging before reuse](https://github.com/dock108dev/predict/actions/runs/52216591724) took 845 seconds and 91.68 active runner minutes. These are sums of job intervals before runner rounding. The charge in dollars depends on the account and included minutes. [CodeQL](https://github.com/dock108dev/predict/actions/runs/52216590910) ran separately for 519 seconds in parallel.

| Seconds from push | What happened and what would break without it |
|---|---|
| 0–2 | Wait for the first runner. Individual jobs can queue longer. SQL shard 3 did not start until second 229. |
| 2–120 | Checkout and pinned tools, dependency audits, lint, secrets, workflow syntax, documentation, collection and reporting tests, build and install the package. Report tests and discovery overlap, and both must succeed. This catches unregistered tests and a broken install before expensive jobs. |
| 122–785 | Python and Node checks across twelve parts, four isolated PostgreSQL shards and a real browser. Setup includes dependencies, a disposable cluster and migration, fixtures, actual tests, report generation and uploads. SQL shard 2 spent 637 of 663 seconds in the database step. Browser installation took 24 seconds and the journey step took 412. |
| 788–807 | Storage result and readiness download and validate same-run artifacts. A missing test, changed manifest, unexplained skip or stale source-to-screen replay fails. |
| 3–821 | The previous focused runner independently repeated cases for 818 seconds, including a separate browser. Removing equivalent execution could save runner time even though only 14 seconds extended the observed critical path. |
| 824–844 | Build all three roles, retain inputs, tree, digests and the compressed image archive. A failed check prevents this job. Host transfer, service interruption and market recovery are separate clocks. |

The earlier push collected 8,521 unique tests. Full produced 7,723 distinct JUnit identities, with 2,394 additional subtest counts in the declared totals. The remainder comprised 673 deferred, 29 archival and 96 conditional SQL tests. Two allowed skips were optional WebKit and an unavailable captured recovery population. Focused validation repeated 2,656 portable, 675 SQL and 167 browser identities with 366 further subtest counts. The combined browser report also repeats its two groups as reporting only. The 61 client commands, generated assets, proxy and signed replay have additional evidence outside case counts.

On staging the two jobs independently select the union of changes since main, including reverted paths. Full must own and pass each overlapping obligation. The separate runner still checks proxy behavior and runs any residual SQL. Both reports must match the exact revision, tree, run, attempt and selection. The reducer, readiness and operator reject inherited staging parts. PR and main policies remain separate. Controls rejected a missing client completion, stale replay, missing SQL selection, missing collection, inconsistent attempt, altered digest and matched omissions from both summary lists. Real failures included a 21-second formatting signal, two unregistered modules and browser failures under neighboring tests. The latter were isolated without dropping the no-study or no-SQL assertions.

[First successful staging run with reuse](https://github.com/dock108dev/predict/actions/runs/52221558997) took 807 seconds and 85.37 active runner minutes. The first job started at 3 seconds. Quality finished at 147 seconds, focused checks at 551, Chromium at 589, the last SQL shard at 741, readiness at 785 and the image build at 807. [CodeQL](https://github.com/dock108dev/predict/actions/runs/52221558549) took 530 seconds and 10.52 active minutes in parallel, mostly Python analysis. Comparing two pushes shows 6.31 fewer active minutes before CodeQL, with different runner availability, additional tests and changed-path selection. The consistent saving is avoiding duplicate execution. No fixed wall-time saving follows.

Of 8,585 collected identities, Full reported 7,787 (710 quality, 5,647 offline, 1,125 SQL and 305 browser). The focused checks ran the 98 supplemental SQL tests, two overlapping Full within complete modules. The 7,883 unique results included three policy-listed skips for optional WebKit, a separately enabled Chromium walkthrough and a missing captured recovery population. Subtests added 2,401 Full and 31 supplemental counts. The other 702 identities were 673 deferred and 29 archival. The regular Chromium journey, client commands, proxy and signed replay remained required.

### What still costs time

* The critical 333-case SQL shard had no single case over 10.14 seconds. The two most expensive classes combined took about 257 seconds. More even class allocation would require representative timings over multiple runner cohorts and preservation of setup and isolation boundaries.
* A 100-second consistency test builds 60 games and exercises pagination during publication changes. A separate 77-second progress test includes a 0.704-second selected read and deliberately holds a competing reader for 4.031 seconds. Setup and other work dominate. A 48-second targeted capture tests the original 500-row occurrence guard before filtering. Replacing them with tiny fixtures would remove the contention or scale they protect.
* Chromium checks at 67 and 42 seconds include timed updates, absence intervals and real restart. The first retains 30 × 900 ms ticks and an 11-second recovery delay. The 39-second delivery check follows an accepted reference and withdrawal into the Inspector. Changing negative timing assertions into immediate positive checks could miss an intervening stale render.
* Fixtures, migrations and SQL are part of the timed job. The available reports cannot assign every second to a single query or browser action. Do not infer such a split from JUnit durations or add overlapping jobs to predict wall time.

### Failure and recovery boundaries

The crash fixture used to see both sockets connected before the final Kalshi update reached its journal. Delaying that update 250 ms reproduced five recovered books instead of six. The test now waits for the specific durable update within the original deadline and checks each venue's count. The separate archival live-watch attempt and interrupted-recovery catalog are absent locally. Their two historical checks cannot establish recovery of those exact sessions.

The staging operator checks the installed identity again under the host deployment lock. In tests, a second operator failed on an actual held file lock. A moved branch prevented the confirmation, and a clean SSH exit without a receipt after confirmation still failed. Neither path automatically sent another request. Inspect the host log, receipt, roles and collector authority before deciding whether any further handoff is necessary.
