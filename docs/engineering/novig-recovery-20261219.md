# Win $25 recovery and independent Novig publication

## Delivery status

Implementation is saved in the existing `main` checkout and remains uncommitted.
No recovery release or installed recovery has been verified. The reported installed
baseline is `0c9c2f73f0bcb4e91aeb56af801094fa5028747a`, schema 154.

Required delivery order remains dispatcher containment first, then durable
large audits and independent Novig REST publication. Streaming remains a
read-only shadow; REST remains the quote authority. SportsGameOdds retains its
existing schedule and account, quota, reservation and Stop guards.

## Access and verification blockers

- Hosted SSH to the configured `hetzner` target returns `Operation not
  permitted`. Installed SHA, schema, role health, dispatcher database connection,
  runtime counters, controls and financial fingerprints cannot be re-read by
  that path.
- `gh auth status` reports the existing default `dock108dev` token invalid.
  The guarded GitHub release cannot currently be dispatched or inspected by CLI.
- Disposable PostgreSQL 16.15 initialization fails before tests with
  `shmget ... Operation not permitted`. No PostgreSQL integration assertions,
  database-backed Chromium journeys, signed disposable Paper send/reconciliation,
  or source-to-screen timing replay have passed in this session.
- Fixture API tests also encounter `socket.bind: Operation not permitted`.
  These environment failures are retained separately from passing portable tests.

Evidence is retained under `.local/novig-recovery-20261219/`. Historical receipts
are context, not current verification.

## Signed-in hosted baseline, December 19, 10:18–10:19 p.m. ET

The existing owner Chrome session opened Markets, Games, exact read-only Verify,
and Admin. These observations concern the existing hosted application; no new
code has been installed.

- Markets' saved Ottawa–Chicago Over 5.5 quote opened exact revision prefix
  `04f4399f63d3`, recorded at 9:58:29 p.m. ET. It showed 53¢, fair −114,
  −0.93% modeled after-fee EV, and an expired confirmation label.
- Exact Verify reported that same recorded revision. Fresh Production at
  10:18:55 p.m. ET was 53¢ with 38,900 contracts. Signed Paper was 53.5¢ with
  20,000 contracts, −1.94% modeled net-win EV, $29.71 modeled cash, and a
  $0.44 fee bound. It confirmed selection identity and reported the higher
  Paper limit. This was read-only and did not send an order.
- View game opened Ottawa Senators at Chicago Blackhawks for December 20,
  8:00 a.m. EST, with moneyline, spread and total families. Over 5.5 showed
  the same 53¢ economics and saved-evidence labels. Its later head observation
  is not evidence of exact revision equality with the earlier Markets click.
- Admin at 10:19:18 p.m. ET explicitly showed **Worker stopped · Decision
  could not commit**, due/committed 9/0, missing/missed/duplicate 9/0/0, and
  last decision check/commit 6:26:32/6:26:27 p.m. ET. Grading separately showed
  scheduled idle, with a 10:19:18 p.m. check. Collection was running and Paper
  activation was active; those signals do not establish dispatcher recovery.
- The schedule panel showed a **30-minute discovery interval**. That is a
  discovery signal, not proof of the effective 15-minute sportsbook quote
  cadence. Effective quote cadence still needs installed runtime verification.

Phone layout, a new installed revision, a post-repair natural occurrence funnel,
and a receipt-to-browser-to-decision trace remain unverified. No comparison to
the historical 2/20 and 0/14 cohorts is claimed without a new eligible cohort.

At the signed-in 10:30:30 p.m. ET recheck, the dispatcher still showed stopped,
with the same 6:26:32/6:26:27 p.m. last check/commit. Recent due/committed and
missing/missed/duplicate were then 0/0 and 0/0/0; the earlier windows had closed.
Grading continued checking independently. A zero current due count does not
establish recovery or reopen missed windows.

## Saved implementation

| Area | Implementation | Qualification gap |
| --- | --- | --- |
| First dispatcher repair, migration 155 | Named `paper_price_audit_decision_payload_check` isolated by a savepoint around decision, required audit and eligible Paper handoff. Immutable bounded disposition records exact occurrence, revision, sequence and reason. Schema, permission and unrelated check failures propagate. | Native PostgreSQL rejection, sibling commit and next-wave assertions authored but not executed. No installed connection or advancing check. |
| Durable audits, migration 156 | Versioned bounded manifest plus ordered immutable 8 KiB evidence parts, at most 8 MiB total; exact canonical replay and digest validation. Full source book retains ordered native makers, references, fees, expiry and approved economics. Audit, parts and Paper handoff remain in the decision transaction. Live readers hydrate retained evidence. Storage runway charges complete evidence. | Native immutability, parent/parts rollback and replay after native pruning require PostgreSQL. |
| Independent Novig REST publication, migration 157 | Due exact main markets use a separate collection/publication lane, finite deadline and exact-market commit. Paid SGO admission queues native revaluation. Market/reference fences protect final decisions and signed send; web retains source read-only permissions. Pending references suppress current EV while preserving observed prices. | Paid/ordinary writer overlap, native timing, publication masks and source-to-screen behavior require PostgreSQL and Chromium. |
| Stream qualification | Documented snapshot/add/partial-fill parser repair and bounded signed read-only pregame shadow runner. Gaps, reconnects, lifecycle and tracked-depth uncertainty revoke book authority. Exact same-sequence comparison and latency populations are separate. | Dedicated local key unavailable; no live account limits, comparisons, latency or reconnect witness. REST remains authority. |

The Xavier constraint fixture is deterministic reconstructed evidence. It retains
sequence 17796 and labels the incident's +264 ask and +3.37% modeled after-fee EV;
it does not reconstruct the unavailable original payload or claim identical
historical economics. The native check is explicitly exercised even with the
new evidence writer installed.

## Executed checks

The final combined focused command produced **327 passed, 16 subtests passed,
14 deselected** in 11.62 s on the frozen implementation:

```sh
.venv/bin/python -m pytest -q \
  tests/test_native_trading.py \
  tests/test_novig_independent_publication.py tests/test_current_storage_policy.py \
  tests/test_paper_price_audit.py tests/test_paper_first_decisions.py \
  tests/test_paper_audit_storage.py tests/test_paper_exact_fence.py \
  tests/test_novig_v3_stream.py tests/test_novig_live_fee.py \
  tests/test_novig_stream_shadow.py tests/test_ci_fast_checks.py \
  tests/test_novig_paper_automation.py -k 'not AutomationSQL' \
  --junitxml=.local/novig-recovery-20261219/integrated-portable-final.xml
```

The 14 deselections are database-backed AutomationSQL cases. They are not
passing send/reconciliation evidence. The combined passing set covers portable
collector scheduling, economic controls, exact audit reconstruction/corruption,
exact fence construction, stream protocol/shadow fixtures and release selection.
It does not execute PostgreSQL locks or browser paint.

Ruff and AST parsing pass across all 27 changed Python files. Final lint found
and corrected an undefined `game` variable in the new exact-reference contention
SQL fixture; that fixture still needs actual execution. Four independent Node
presentation checks and three socket-free signed transport checks also passed.
The signed transport control uses 100 contracts, not the complete $25 net-win
dispatcher fixture. Per-owner counts overlap with the combined result and must
not be added together.

The later quote/selector selection passed 149 tests, and storage policy passed
9 tests plus 16 subtests. Those results overlap the broader set where relevant.
The quote owner's final run passed 100 tests with 39 PostgreSQL-dependent skips;
the stream owner's 43 passing cases also overlap the combined result.

Detailed implementation and focused replay commands are in
[independent quote publication](novig-independent-quotes-20261219.md) and
[signed stream shadow qualification](novig-stream-shadow-20261219.md).

## Retained timing and new scheduling witness

The retained Arkansas–Arizona market
`01a289bc-3bab-79a1-abee-e8cd5eb71c27`, sequence 1652, revision
`eed5025760e64cb08b553dc3f6f94e2fe1c0415041e9163d76b1b024b86227a5`,
was received at 23:21:14.936636 UTC and expired at 23:21:19 UTC. That leaves
4.063364 seconds at receipt. Commit returned at 23:22:51.369667 UTC, 92.369667
seconds after expiry. Sportsbook time remaining and same-revision browser paint
were not retained for that exact quote. These clocks are historical evidence.

| Stage | Retained native trace | New portable overlap fixture |
| --- | --- | --- |
| HTTP | 346 ms | No HTTP performed |
| Novig ordered queue | 1,123 ms | Not exercised |
| Local publication queue | 67,787 ms | 0.011 ms |
| Paid sportsbook admission wait | 26,860 ms | 0 ms |
| PostgreSQL advisory lock | 1.911 ms | No PostgreSQL performed |
| Native commit, browser paint and Win $25 read | Historical expired commit; later stages unavailable | Not exercised |

The new fixture uses a mock writer and a fixed five-second clock. It proves
that a due quote can leave the software queue while an ordinary writer and paid
admission remain blocked. It is **not** a before/after native latency result.
Its exact timing receipt is
`.local/novig-recovery-20261219/novig-independent-portable-timing.json`.
The required new native trace and original reference clocks remain an explicit
qualification gap.

## First release separation and resumption

`.local/novig-recovery-20261219/dispatcher-containment.patch` preserves the first
repair against the unchanged baseline HEAD, including its own migration 155,
original two PostgreSQL cases, runtime INSERT grant and required SQL lane
registration. It excludes large-audit, quote-path and stream changes. Git parsed
the patch successfully and `git apply --check --cached` passed against the
baseline index. The index remains empty; this check did not stage or execute
the isolated candidate. The original capture is also retained as
`dispatcher-containment-original.patch`.

Once this same checkout has ordinary Git access, stage that patch against the
baseline index without replacing the later working-tree edits:

```sh
git apply --cached .local/novig-recovery-20261219/dispatcher-containment.patch
git diff --cached --check
git diff --cached --stat
```

Inspect the exact index contents, commit the dispatcher repair, and use the
existing `main` CI workflow with guarded `schema_maintenance=true`. Its required
PostgreSQL and browser checks must actually execute. After installation, verify
the installed SHA/schema/role identities and the dispatcher's own connection and
advancing check. Only then stage and release the remaining saved changes. Do
not release all working-tree changes as the first repair.

Then finish the independently required PostgreSQL/Chromium checks, local role
integration and hosted signed-in desktop/phone acceptance. Retain a new exact
receipt-to-commit-to-browser-to-decision trace with original book/reference
clocks. Observe an eligible natural wave if available and record the full
per-game funnel and skips. A missing wave or credential does not justify
inventing a current-input count, an installed SHA, a signed disposition, or a
before/after latency improvement.

No intentional app/data restart, Stop/pause change, credential change, quota or
hold mutation, campaign edit, or live order was performed in this session.
The queue records the blocked release separately from the implementation.
