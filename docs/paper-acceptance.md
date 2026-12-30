# Paper Trading acceptance after #256

Review the engineering changes separately from activation. The existing
decision guard refused a comparison before 1,000 purchases. The publication
tail depends on cold registration and contention even with review off.
No live host, account, provider or profitability result follows from these
fixtures. Retain Stop, existing holds, allowances and approval gates.

| Question | Evidence |
|---|---|
| How many checks fit? | [Matched verification and failures](paper-verification.md), [zero-credit and supplementary comparisons](paper-capacity.md#coverage-versus-cost) |
| Can the ledger keep growing? | [Incremental admission, refusal and restore](paper-admission.md), [representation alternatives](paper-capacity.md#duplication-backup-and-recovery) |
| Can a reviewer tell what happened? | [Phone and desktop evidence](design/reviews.md#paper-trading-evidence-review-after-256), [product and authority boundaries](paper-trading.md) |

## Publication and recovery

Base `7bcf77ed` has the same tree as the reviewed `d95031f0`. The first
commit `5f19369e` adds instrumentation and a control to the
[mixed replay](../integration_tests/test_market_publication_load.py).
The candidate uses the generation join from `72b7884d` and the forecasts
in `8531dfc5`. The PR records the integrated head and checks. See the
[prior rotations](paper-capacity.md#integrated-replay) for Markets-1.

Use a disposable socket-only PostgreSQL 16 cluster via the project's SQL
lane. Run the command below with 0 then 1 for each revision. The fixture
seeds both venues and the same scheduled starts, anchors, changing economics
and receipt depth. The registered control preloads only the event identities
the same anchor query proposes. It is a diagnostic control, never an
installation instruction.

```sh
PREDICT_MARKETS_REGISTERED=0 PREDICT_MARKETS_REVIEWER=1 \
PREDICT_MARKETS_MIXED=focused PYTEST_ADDOPTS=-s \
  .venv/bin/python scripts/ci/postgres.py --report-dir "$(mktemp -d)" \
  --tests integration_tests/test_market_publication_load.py
```

Two rotations reverse arm and size order. Cells show nearest-rank
receipt-to-commit p50 / p95 / p99 ms pooled by offer from the printed
`commits` pairs. Each column represents 24 or 360 offers across 12 or 24
physical commits at two or thirty games respectively. Batched offers share
one latency. The p99 here is the slowest batch. These sequential runs
shared a four-CPU development environment with other work, including the
incremental database trial. Absolute timings are sensitive to contention.

| Publication | 2 ordinary | 2 reviewer | 30 ordinary | 30 reviewer |
|---|---:|---:|---:|---:|
| Baseline, cold | 111 / 293 / 293 | 150 / 306 / 306 | 754 / 1,071 / 1,477 | 575 / 1,026 / 1,259 |
| Baseline, registered | 165 / 336 / 336 | 169 / 397 / 397 | 503 / 840 / 1,061 | 642 / 933 / 1,012 |
| Candidate, cold | 163 / 297 / 297 | 266 / 975 / 975 | 808 / 1,771 / 2,113 | 847 / 1,171 / 1,451 |
| Candidate, registered | 140 / 470 / 470 | 145 / 646 / 646 | 755 / 1,351 / 2,015 | 826 / 1,163 / 1,268 |

Three effects are visible in the per-commit `traces`.

1. **New identities serialize.** Each cold 30-game arm across both
   rotations had eight exclusive retries. The registered control had zero.
   The slowest cold reviewer commit on the candidate was a trailing batch
   of six. It spent 559 ms behind its first 24, 402 ms on the rolled-back
   attempt (358 ms acquiring locks), 207 ms acquiring the exclusive fence,
   180 ms projecting, 49 ms on reviewer delivery and 3 ms committing. The
   baseline's corresponding queue, failed attempt and exclusive wait were
   408, 435 and 175 ms. Keep the rollback and fresh snapshot. Publishing a
   prefix or upgrading a shared lock could change identity and ordering.
2. **Queues amplify earlier work.** Even with no retry the slowest
   registered reviewer batch at 30 spent 1,057 of 1,268 ms waiting behind
   the preceding chunk. On the candidate, median reviewer delivery alone
   took 38 ms cold and 50 ms registered per 30-game batch. Matching, current
   references and snapshot writes are inside projection. Never sum nested
   durations. At two games the 975 ms outlier was on wave two with no
   retry. Both venues spent 517–529 ms in setup before anchor lookup,
   then 56–58 ms in delivery. The exact cause of that shared setup stall
   is unresolved. The board reader also slowed, reaching p99 598 ms in
   that arm. An earlier baseline with overlapping Chromium work reached
   2,419 ms ordinary and 1,755 ms enabled at 30 games.
3. **Avoidable SQL round trips.** The publisher now gets the current
   pending revision in the same locked prior-head read. It still checks
   changed and previously unseen identities and fetches current prices.
   In the three successful waves for two venues at 30 games, separate
   generation queries fell from 180 to 58, with zero on the second and
   third waves. The first game already has heads. The fixture asserts the
   counts and reconciles the intervening sportsbook change. The queued
   writer test checks the correct post-lock generation on the mutable head
   and immutable snapshot. This query reduction is repeatable. A general
   wall-clock improvement is unproven.

Each of the four runs reconciled 256/256 authored positive intervals,
including exit at 66¢ and re-entry. Both sends occurred on 8/256 (also
8/256 in purchase range), all eight were conclusive and four selections
filled. The remaining 248 intervals arose during deliberate consumer
interruption and Stop. They stay in the denominator. Each run used four
shared mock sportsbook event pages and 24 study GETs including the
separate execution reads. Mock ordinary probes met 64/64 deadlines per
run. Candidate minimum margins were 5.432 s cold and 5.367 s registered.
The worst candidate observation wait, paired dispatch, persisted verdict
and subsequent execution were 372, 601, 1,148 and 1,145 ms across the two
runs. Dispatch and verdict both start at admission. The oldest pending
packet reached 4.28 s. Stop, rolled-back drain, reconnect, pruning and
reconciliation against the full ZIP ran inside each reviewer arm.

## Reading evidence

The [Offers query](../app/research/market_opportunities.py) still needs
a compact index of the run for exact counts and filters. Only visible
intervals need full terms. Expanding each detection once with
`jsonb_to_record` avoids repeatedly rebuilding the same immutable body
when selecting ten paths. In an isolated SQL comparison using
[the sizing fixture](../scripts/benchmark_paper_storage.py), seed one real
two-member comparison, replicate 50 pairs with admissions and 50 without,
select the first 25 revision IDs per group and alternate old and new
`_page_evidence` calls for 12 rounds. After two warmups median elapsed time
fell from 135.91 to 20.76 ms with links and 19.20 to 9.33 ms without.
All returned dictionaries matched. This measures the detail step only.
The [window-edit test](../integration_tests/test_paper_reviewer.py)
compares both kinds in one interval against the full database evidence.

Independent QA reconciled synthetic browser screens and archives. At
48¢, fair probabilities 1/2 and 63/118 gave 4.17% on the main and 11.23%
on the alternate. Both independently qualified. The main took priority
and filled at $9.9984 for one shared event credit, four exchange GETs and
two more at execution. A separate phone journey used four successive
exports. A 49¢ main (2.04%) was first deferred, then checked and skipped.
At 48¢ (4.17%) the same admission fault [recurred](design/paper/recurring-390.png).
The earlier check stayed separate. New admission proved recovery at that
stage. Fresh verification selected the main, but the execution read found
only one contract. The [selection remained unfilled](design/paper/unfilled-390.png).
No result or debit was inferred from the unavailable depth.

## Release boundary

No new migration, grants, backfill or configuration change. Retain schema
172 and the [existing release and rollback gates](paper-trading.md).
For rollback, Stop and drain, reconcile sends, holds, claims and corrections
against a consistent ZIP, then use the prior compatible #256 build through
the normal owner-authorized procedure. Restart discards the local rate
hint. Preserve the shared meter, outstanding charges, all evidence and
source pauses. Confirm no resumed activity and recheck review and export.
Never reverse the evidence migration or start collection as a rollback step.

Before any activation the owner and authorized operator must independently
establish installation headroom, verify cadence on representative local
hardware and decide whether the tails are acceptable under
[#215](https://github.com/dock108dev/predict/issues/215). A paid pilot,
any storage increase, rollout and activation are separate decisions.
