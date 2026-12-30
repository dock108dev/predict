# Markets paper experiment

This guide describes the earlier `markets-1` policy. For new starts see
[Paper Trading](paper-trading.md).

In **Experiments**, choose **Review Markets experiment**. Starting this policy
can consume sportsbook credits. The feature is opt-in. Deploying the code
does not start an experiment, buy a contract or change an existing run.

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

1. Open **Decisions** for the run and expand the game. The counts
   describe frozen comparisons, contenders, selections and purchases. Use
   **Inspect opportunities and both requests** for that exact game, including
   positives that never reached a comparison.
2. In **Checks → Opportunities**, compare both coverage ratios. Select **Inspect
   purchase-range gaps** to see every uncovered interval in the current
   selection. Each contributes one reason from its last in-range revision
   and, if admitted, the last attempt on that revision. A later weak price
   can change the latest outcome. It cannot explain an earlier gap. A
   pending check can still finish. A stopped or superseded record describes
   how work ended and may leave the original wait unexplained.
3. Expand the interval. Compare the exchange and SportsGameOdds send
   clocks on the same check. A claim alone supplies neither. Missing clocks
   mean no recorded dispatch. Unknown causes stay unknown. A refusal,
   missing exact pair or expired book cannot establish negative economics.
   A timely, usable pair and book can still fail on price, depth, odds or EV.
4. In **Diagnostics**, read exchange failures separately for verification
   and execution. The exchange response may have passed before the book
   expired at the combined decision. The timeline keeps both findings.
   Selection still needs a separate execution book. Check its request
   and the final paper reason even when no execution was sent.

**Diagnostics → Discovery** counts optional readings. One
line can appear in many samples. Missing samples leave conditions unknown.
A quote aged 31 seconds can give two stale readings and one positive
interval with a successful independent check and purchase. The original
quote can establish discovery while its other inputs remain eligible.
It cannot authorize execution. Historical Main-first runs use their own
sampled qualification rules, including original exchange freshness.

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

1. Apply migrations 170 and 171 and refresh the normal web and collector
   grants before enabling new starts. Retain the version-aware workers,
   readers and grade history. The new settings version is `markets-1`.
2. Verify provider entitlement, ordinary collection cadence, storage
   runway and source health before a separately authorized start. Compare
   publication tails, oldest pending input, ordinary starts and purchase-range
   coverage per venue and game against the same ordinary-only workload.
   Keep the policy stopped until the owner accepts the measured residual
   publication delay and records a decision on [#215](https://github.com/dock108dev/predict/issues/215).
   A simulation cannot guarantee enough headroom for a particular slate.
3. The delivery consumer uses one predecessor chain per venue, shared
   source updates and authority changes. It commits progress with the
   revisions it creates. The check clock starts in the group's deferred
   commit phase. Target both outbound starts within one second. Both
   independent checks must finish within five seconds.
   Only the selected winner may obtain a separate execution book. Its own
   five seconds start at the saved verdict, subject to earlier exclusive
   expiries. One fill per run and game remains the constraint.
4. The delivery queue and timers have a 32 MiB sublimit inside the existing
   128 MiB study budget. A damaged packet, missing predecessor or exhausted
   capacity can halt the run. Preserve the gap and evidence. Stop the
   experiment and inspect the last contiguous input and storage runway.
   A restart can resume intact unacknowledged work. Never clear a gap to
   claim completeness or resend an uncertain paid request.
5. To back out, use **Stop**, keep new starts disabled operationally and
   verify no new sends or fills. Keep the compatible reader and grader
   running for pending outcomes, corrections and exports. Do not reverse
   the schema or delete acted-on history. Record rollout observations on
   the implementation PR. Account review remains separate.
