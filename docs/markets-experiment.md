# Earlier Markets policy and replay evidence

This guide describes the retained `markets-1` policy. New activation of that
policy is retired. Use [Paper Trading](paper-trading.md) to identify any work
that remains active. Opening history leaves it unchanged. **Admin → Support**
provides the original policy, offer revisions, checks and exports.

## Read a run

[Opportunities and the weekly ZIP](weekly-paper.md) start with positive
intervals. The earlier sample windows remain diagnostic. The discovery
model targets $25 net profit at the posted price, independent of displayed
capacity or viewer filters. It uses the shared exact Markets calculation and
the configured alternate price boundary at Start. An expired execution
quote can still have an eligible observation. Mains open at T−60 minutes,
alternates at T−30, and both close at T−5.

One continuous positive interval can have multiple material revisions.
A return after withdrawal or a known nonpositive price opens a new interval.
A clock renewal alone changes neither the interval nor the retry decision.
A complete book gaining surplus size keeps its actual size in the ledger.
Identical failed terms cannot alone reopen verification. A changed comparison
needs fresh evidence for every relevant competitor. A missing or uncertain
input cannot prove a negative or authorize a new trade.

| Measure | Numerator | Denominator |
|---|---|---|
| Discovery completeness | Matched independent positive origins | Positive origins expected from a separate census |
| Verification coverage | Intervals with both independent sends | All positive intervals |
| Purchase-range verification coverage | Intervals with both sends on a provisionally qualifying revision | Intervals reaching the provisional purchase screen |
| Verification conclusiveness | Decisive combined results, including economic skips | Member checks with both sends |
| Execution success | Fills | Selected paper attempts, including unsent executions |

The provisional screen requires full modeled depth at up to $10 including
fees, effective odds in [−300,+300] and after-fee EV rounding half up to
at least 3.00%. A check on a prior weak revision cannot cover the stronger
one. A shared sportsbook page can support several members while consuming
one request. A late response counts as sent and cannot earn a timely
verdict. Empty denominators are unavailable. Discovery needs independent
evidence and remains unavailable in the ordinary report.

## Trace a missed purchase

1. In **Admin → Support**, find the original offer ID or observation date.
   Match the game, line, observation time and policy before opening a revision.
   Check original prices, admission failures and any later corroboration.
2. Follow each observation to the saved checks. Compare the exchange and
   SportsGameOdds send clocks on the same attempt. A claim or reservation
   alone cannot establish dispatch. A refusal, missing exact pair or expired
   book cannot establish negative economics.
3. Read the combined decision and any separate execution evidence. A timely
   exchange response can still expire before the combined decision. A
   purchase requires its own fresh execution book. Inspect the execution
   reason even if no order book request was sent.
4. Inspect the period's delivery positions, gaps and recovery observations.
   Optional samples can repeatedly observe the same positive interval. They
   cannot prove complete discovery or authorize a purchase.

The full ZIP ignores display filters and fixes one report cutoff. Filter
`intervals.csv` on `range_gap_reason` and follow `range_gap_revision_id`
to `revisions.csv` and `range_gap_attempt_id` to `opportunities.csv`.
`range_gap_missing` identifies which send clocks are absent on that attempt.
Compare `exchange_reason`, `sportsbook_reason`, the combined `reason`,
`execution_reason` and `paper_reason` with the request evidence.
The manifest gives full-run reason totals. Earlier ZIPs can lack these
additional fields. Refresh after a changed cutoff before downloading again.

## Reconcile a controlled replay

Use [the independent reader](../scripts/reconcile_market_opportunities.py)
with a full, caught-up ZIP and the input fixture for its run and cutoff.
Keep the expected values separate from the consumer and export. The reader
uses exact fractions, groups renewals, compares origins and revisions both
ways, checks attempt links and compares the four downstream ratios with
the manifest. The output reports all five ratios overall and for each game
and venue in `by_game_venue`. Add `game` (canonical ID) and `venue` to
the input transitions to attribute even a completely missing offer. Without
those fields a missing offer with no ledger entry appears in the unknown
group. A supplied scope must agree with the ledger. A matching percentage
alone does not establish parity.
Use the weekly reader separately for financial decisions and grading.

```sh
.venv/bin/python -m scripts.reconcile_market_opportunities snapshot.zip inputs.json
```

The JSON contains the run ID and cut from the manifest and an ordered
array of independently labeled input transitions. Bind each authored
transition to the accepted packet and member ordinal before consumption.
Supply the actual `offer_id` at each transition, a material terms key,
independent expected profit and debit in the same units, and the independently
established purchase screen. If a selection changes native IDs, supply the
same independent `selection_key` on every positive transition for that
selection. The replacement records a revision even at unchanged terms.
Without `selection_key` the reader uses `offer_id`. Supply `game` and
`venue` consistently when used. Changing either or the selection on the
same offer ends its previous interval. Mark a withdrawal ineligible using
its actual offer ID. Withdrawing a retired alias leaves its replacement open.
The example represents a fair 50-cent binary contract at 48 cents with
zero fees. The reader relies on the scope and completeness of this external
fixture. It cannot recover unseen production history from the ZIP.

```json
{
  "run_id": "fixture-run",
  "cut": "fixture-cut",
  "transitions": [
    {"offer_id":"offer-a","game":"game-a","venue":"kalshi","cause":"start:1:0","eligible":true,
     "terms":"price48-size50","expected_profit":"2","debit":"48",
     "purchase_range":true}
  ]
}
```

[The disposable SQL test](../integration_tests/test_market_opportunities.py)
publishes 20 independently priced, purchase-range selections. It sends one
exchange check and a shared sportsbook check, then stops the run. The report
and ZIP give 1/20 purchase-range coverage while the independent census
matches 20/20 origins. The same suite exercises two venues, a fifth
comparison, a 17-member comparison, no-send refusals and post-verification
depth loss. The [capacity study](markets-capacity.md) describes the
scheduling tradeoff and the assumptions behind each simulation. See also
[publication and recovery measurements](markets-publication.md).

## Rollout and recovery

1. Preserve migrations 170 and 171, the original role grants, delivery
   cursors, protected decisions, grade history and compatible workers.
   Follow the [current transition procedure](paper-trading.md) before
   changing any active work.
2. Verify provider entitlement, ordinary collection cadence, storage
   runway and source health before any separately authorized transition.
   Compare publication delays, oldest pending input, ordinary starts and
   purchase-range coverage per venue and game against the same ordinary-only
   workload.
   A simulation cannot guarantee enough headroom for a particular slate.
3. The delivery consumer uses one predecessor chain per venue, shared
   source updates and authority changes. It commits progress with the
   revisions it creates. After two seconds it can yield between packets
   or timers, preserving the next predecessor. One operation can still
   take longer. Grading and closing evidence use a separate collector
   connection so they can finish while delivery continues.
   The check clock starts in the group's deferred
   commit phase. Target both outbound starts within one second. Both
   independent checks must finish within five seconds.
   Only the selected winner may obtain a separate execution book. Its own
   five seconds start at the saved verdict, subject to earlier exclusive
   expiries. One fill per run and game remains the constraint.
4. Active packets and timers have a [separate live limit](main-storage.md#allocation-and-rollover).
   Retained pages count toward physical usage across all periods. A publication already invalidated by the source
   carries its closure reason, identity and expiry inputs without the
   unused book and reference prices. Positive and potentially eligible
   inputs keep their full valuation evidence. A damaged packet, missing predecessor or exhausted
   capacity can halt delivery. Preserve the gap and evidence. Inspect the
   last contiguous input and storage runway. A restart can resume intact
   unacknowledged work. Never clear a gap to claim completeness or resend an
   uncertain paid request.
5. To back out with owner approval, use the targeted **Stop** and
   verify no new sends or fills. Keep the compatible reader and grader
   running for pending outcomes, corrections and exports. Do not reverse
   the schema or delete acted-on history. Record rollout observations on
   the implementation PR. Account review remains separate.

### A period with a recorded delivery halt

**Automatic continuation.** The web service can continue an enabled
markets-2 period in two cases.

- The earlier reference lookup failure has a recorded `delivery_AttributeError`
  and an open `delivery_halted` gap. This one-time recovery accepts older
  records without diagnostic context and excludes successor periods.
- A rolled-back `delivery_capacity` or `decision_capacity` refusal has
  matching budget context, or a failed publication has a known transient
  error. A capture requires a matching interval. A consumer budget rollback
  requires a recorded halt. The worker rechecks space and applies the saved
  prefix in order without sending checks. A second budget refusal during
  capture recovery gets a separate record. Damage or an unexplained halt
  blocks continuation. All four lane pairs must match and the period must
  have no packets or timers left. This also applies to successors. More than
  4 MiB of delivery room must remain after the normal packet reserve.
  A temporary consumer lock conflict alone loses no inputs and can retry
  the same transaction in the same period.

**Routine rollover.** To keep full-period exports practical, the service
also looks for a quiet boundary after 24 hours in a period with revisions.
All four lane pairs must match. Any packets, timers, open offers, unresolved
comparisons, executions or open incidents defer rotation. There is no fixed
deadline. A quiet continuation records the same parent link as recovery.
Before admitting another paid check, the reviewer follows these links back
to the last explicit Enable and compares prior economics for the same game.
An unchanged failure stays suppressed. A first qualifying liquidity change
still follows the existing rule. Manual Stop remains durable.

All paths wait for outstanding checks and executions to finish, active
collection, fee-inclusive calculations and storage headroom. The service
rechecks ownership under the publication lock and commits both changes
together. Failure leaves the previous period intact. The successor records
`continued_from` and waits for new publications. Gaps remain visible. Source
holds, paid-request records, game claims and execution authority stay intact.

**Read-only preflight.** Compare the owner and observation time from
`/api/paper-trading/state` with **Offers → Inspect halted period in Support**.
Confirm the exact period, UTC onset, first reason, per-lane positions, pending
packets and timers. Check ordinary Markets publication, source holds, credit
reservations and independent execution controls separately. A fresh heartbeat
only confirms a worker reported. An intact backlog can drain in order after a
restart. A recorded delivery gap blocks new comparisons even if a retained
prefix can finish processing. An unexplained consumer halt freezes acknowledgement.

**Preserve evidence before intervention.** Keep the exact Support JSON and
full period ZIP private. Take a coordinated, consistent backup of SQL and the
account, control and receipt ledgers. Verify an isolated restore with dispatch
disabled, no outbound access and private socket-only PostgreSQL. Compare grants,
migration digests, settings, controls, claims, unsettled charges, fills, grades
and corrections against the same cut. Stop the procedure on mismatch, missing
backup, uncertain ownership, unresolved exposure or inadequate runway.

**Inspect offline.** In a repeatable-read, read-only transaction on the restore,
select the original run in `market_delivery_gap`, `availability_gap` and
`market_delivery_cursor`. For each lane, start at its consumed position.
Read `market_delivery` in ID order and match every predecessor to the previous
position. Check SHA-256 of each stored witness against its digest before
inspection. Compare the last contiguous ID to published. Check timer origins,
digests and due times in `market_delivery_timer` separately. Preserve original
acceptance, receipt, check and expiry clocks. Stop at the first discrepancy.
The first retained packet can precede the failure in a rolled-back turn.
Never change cursors, clear gaps, skip predecessors or dispatch a saved input.
Even a complete retained chain cannot reveal uncaptured offers.

**Other halts.** Follow [upgrade and rollback](paper-trading.md#upgrade-and-rollback).
With explicit approval, target Stop at the affected period and confirm its end
and absence of further sends or fills. On a lost response or changed owner,
read current authority again. Reconcile pending checks and signed Paper orders,
retain late evidence and match reservations to the account ledger. Keep unknown
charges held. Never retry a paid request to resolve uncertainty. Verify shared
capacity including old packets and timers, late-result reserves and backup
space. A refusal leaves the reviewer off. Keep holds and limits intact.

Use Admin → Preferences to enable after a manual Stop.

**Verification.** Verify the new identity and policy, then follow a fresh accepted input
through its lane to committed consumption and a corresponding new revision.
For a qualifying offer confirm independent request and response clocks, verdict
and any eligible simulated execution. Check ordinary publication, no duplicate
charge or purchase, and the old gap and history again. If progress stalls,
evidence changes unexpectedly or guards fail, halt the rollout and use the
owner-controlled rollback. New activity cannot repair the missing interval.
