# Predict quote-to-order parity

December 19, 2026. Review of the shared Markets, Games and Experiments
price path. Novig is the first complete verification case. The owner
confirmed that the existing play-money automation should keep running.
Hosted web, collector and archive were healthy on
`7043c475bc4c3bcbf7f8a389377ad99e6f9225fc`. The operating audit used
read-only database transactions and market-data requests.

## Product outcome

The Markets dashboard is the signal for the Novig Win $25 experiment.
Its after-fee EV must use the current Production offer, executable depth
for the displayed size, and the fresh sportsbook pair for the exact bet.
Markets, Games and the experiment read the same current working records.
When the dashboard EV uses a different size, calculate and show the Win
$25 economics from the same book and fair-probability revisions.

When the dashboard signal qualifies under the experiment's rules, pin
its identity and economics and attempt the same bet on Novig Paper,
sized to win $25 net. Paper preflight checks whether the signal can be
executed within the campaign rules and permitted adverse slippage. A
displayed +8% that pencils out to −3.5% on Paper is a skip and a failed
parity observation. Preserve the +8% dashboard signal and publish the
−3.5% Paper check with its cause. Preserve each environment's own market,
outcome, book observation and clocks. A fill requires signed order and
fill evidence from Paper.

## What the audit found

The full retained Win $25 cohort at 9:14 a.m. Eastern comprised 15
modeled tickets, including four after Paper activation. It is a census
of this cohort, with no denominator for every live price on Markets.

| Check | Result | What it establishes |
| --- | --- | --- |
| Modeled submission replay | 15 of 15 reused both the original quote revision and original book revision | The model reproduced its inputs. Coverage of independent same-time Production books is unverified. |
| Receipt validity at decision | 14 of 15 past the original book receipt's deadline. Book receipt age ranged from 7.8 seconds to 7.2 minutes. | The observed book lifetime and execution receipt lifetime were treated differently. |
| Direct reference quote | 2 of 15 exact pairs. One agreed and one changed modeled EV enough to cross the gate. Four other captures had line differences. | Direct cross-check coverage is limited. The four different lines supply no exact price comparison. |
| Paper order | 4 skips from 4 nominated tickets, 3 verified mappings, 0 dispatches, 0 fills | Three mapped books were already negative EV before fees on the frozen fair probabilities. The fourth was the historical Alabama State role-ID skip. |
| Retained venue inputs | 0 of 15 original native snapshots in the working snapshot store or original-revision receipt index at audit time | The frozen model fields survive. The checked stores cannot reconstruct an independent same-time book for those decisions. |

Three direct checks lacked a linked sportsbook event URL. Two BetMGM
checks lacked a configured capture profile. The installed public reader
covers Caesars, DraftKings and FanDuel. The paid capture allowance
reported zero. Additional gaps were a late capture, an unavailable page,
an unverified contract and a schedule discrepancy. Odds last-change time
and the time an unchanged price was checked are different clocks.
Where those checks survived, Iowa State's input was last checked 13m 09s
before decision and Stanford's 36m 46s before decision.

- San Jose State at Stanford Under 142.5 recorded a 46¢ Production-based
  ask at +4.65% modeled EV. The receipt deadline ended 17.5 seconds before
  the decision. Paper observed 52¢ 6.0 seconds after the decision and the
  worker calculated −7.35% with the original fair probability. The 12.00
  point gap includes environment and timing effects that this historical
  case cannot separate.
- Iowa State vs Missouri State Under 134.5 logged +3.63%. Ten seconds after
  the decision, the direct FanDuel pair was Under −105 and Over −115.
  Holding the original Novig cost fixed gives +1.39%. The other usable
  direct price pair, Islanders at Utah, reproduced the model.

### Current matched-book probe

A non-random, three-selection sample across moneyline, spread and total
used the deployed working records, an independent public Production book
read that passed the existing freshness check, and the signed Paper
resolver. Reads took place around 9:18 a.m. Eastern for noon games.
These are new observations, outside the historical Win $25 cohort.
Asks are stated per $1 of payout. Sizes are native contracts.

| Exact selection | Working Novig | Fresh Production | Paper |
| --- | --- | --- | --- |
| Providence moneyline at Syracuse | 64¢, 38,611 at the best level | 64¢, 27,018 | 63.5¢, 320,000 |
| Georgetown −2.5 vs Seton Hall | 50.5¢, 63,056 | 50.5¢, 64,692 | Participant mapping unresolved |
| Seton Hall–Georgetown Under 143.5 | 52¢, 189,876 | 52¢, 189,876 | Same participant mapping unresolved |

The fresh Providence Production and Paper receipt clocks were 0.15 seconds
apart. This is an observed cross-environment difference even while the
working price agreed with Production. Two Production size differences
are observed over different observation clocks. The Georgetown rows
share a single mapping issue. Production used “Seton Hall” for the away
role and Paper used “HALL” with a different native subject ID. The guard
required resolved role equivalence and stopped both selections. Keep the
same guard and repair typed, source-scoped mapping evidence.

A passive read through the deployed Markets and Games readers found the
same offer IDs, revisions and posted odds for all three exact selections.
This confirms internal agreement for the sampled paths. The independent
Production read establishes current source agreement on the three asks.
Its size differences establish why shared working-table consistency
alone cannot substitute for execution preflight.

The host returned a usable independent public Production book. The
dedicated signed Production read key was unavailable to both deployed
roles. Paper signed reads worked. Novig documents a Production read-only
key scope and separate Paper and Production environments.
[Novig environments](https://docs.novig.com/api/environments) ·
[Novig odds screens](https://docs.novig.com/affiliates/odds-screens) ·
[Novig order book](https://docs.novig.com/api-reference/catalog/get-the-order-book)

### Broader cohort and two-sided spread check

The 9:30 a.m. Eastern census still had four nominated trades after Paper
activation, three exact Paper quotes and zero sends. All three exact
quotes were totals. Using each candidate's original fair probability,
the best Paper ask was already negative EV before fees. The magnitude
of the decline against the recorded after-fee EV is thus a lower bound.

| Nomination | Recorded EV after fees | Best Paper EV before fees | Minimum decline |
| --- | ---: | ---: | ---: |
| Weber State–UC Santa Barbara Under 149.5 | +3.54% | −5.02% | 8.55 points |
| Iowa State–Missouri State Under 134.5 | +3.63% | −1.96% | 5.59 points |
| San Jose State–Stanford Under 142.5 | +4.65% | −5.93% | 10.57 points |

The original selected-side asks were 3.5¢ to 6¢ lower than the Paper
asks. Paper receipts arrived 3.6 to 6.0 seconds after decision. Each
original book was already 17.5 to 70.5 seconds beyond its receipt
deadline at decision. The historical snapshots cannot attribute these
gaps between stale Production data and different available Paper prices.

At 9:38 a.m. Eastern, a 10-hour lookahead searched 797 current Novig
full-game selections across 84 events. It ranked the highest stored EV
per game and family, hydrated up to 14 per family using the deployed
Markets reader, and sourced 24 exact observations across 21 games.
The probe included nine verified-main dashboard signals above +3%
across all odds, six above +3% with main status unverified and nine
controls at or below +3%. These are pregame comparisons, with no claim
that the experiment had reached T−10 or approved full-size orders.

- **Predict versus fresh Production.** The working best ask agreed on
  18 of 24. In three, Production was costlier by 1.5¢ to 2.5¢. In three,
  Production was cheaper by 0.5¢ to 1¢. Eight of the 18 same-price checks
  had different available size.
- **Production versus Paper.** All 22 pairs with a usable ask on both
  books had a higher Paper ask. Two Paper books had no ask on the
  selected side. Median receipt skew was 0.177 seconds. Holding fair
  probability constant, the price difference alone reduced top-of-book
  EV by at least 5 percentage points in 18 of 22. These comparisons
  exclude fees and sizing. The sample favors higher displayed EV and
  includes controls, so it supplies no slate-wide prevalence estimate.

A second pass at 9:39–9:40 a.m. restricted the stored ask to the campaign
price band of 25¢ to 75¢. Seventeen observations across 16 games produced
14 complete two-sided pairs across 13 games. Each Paper bid/ask spread was
wider. The median spread was 0.5¢ on Production and 5.0¢ on Paper. The
selected outcome was more expensive on Paper in all 14, including all
three confirmed two-sided pairs from the four above-threshold verified
main signals. Both outcomes were more expensive on Paper in eight pairs.
Median receipt skew was 0.170 seconds. A two-sided spread uses the sum
of the two asks minus the $1 payout. This demonstrates wider Paper
spreads in the sample even with a common reference probability. Midpoint
changes and stale Production inputs still matter for individual rows.
The two live passes can overlap and must report separate denominators.
[Novig bid-to-ask conversion](https://docs.novig.com/affiliates/odds-screens)

Eastern Illinois–Northern Illinois Under 135.5 illustrates both layers.
The dashboard showed +6.53% after fees using a stored 47¢ ask. Fresh
Production was 49.5¢ and Paper was 53.5¢, with receipts 0.260 seconds
apart. Holding the recorded fair probability fixed, EV before fees
was +2.76% at the fresh Production ask and −4.92% on Paper. The
Production move already put the candidate below the experiment hurdle.
The Paper spread then took it further below. The sportsbook quote
itself was not independently recaptured for this live case.

The current Paper fill rate, Production quote accuracy and Paper
representativeness are separate questions. The exact recent Paper
cohort shows a repeated discrepancy and the live two-sided read
identifies a structural contribution. A measured final-ten-minute
rate requires prospective capture at every nomination across slates.
For each signal, independently price both Production and Paper at the
full $25 net-win size, with the same fair probability first and with a
fresh exact sportsbook pair where available. Report missed witnesses,
reversals by cause, Paper outcomes and considered-but-filtered
selections alongside the denominator. The Production comparison is
read-only and provides an execution estimate. Paper continues to
record signed orders and fills only for trades that meet its guard.

## Why the validations passed

The existing decision evaluates with a book deadline derived from the
pregame lifecycle. It replaces the original book receipt deadline in
the calculation input. The post-decision audit asks for the same
working offer in observed mode. That mode lets the public projection
carry an observation beyond the execution receipt clock. The audit then
uses the market deadline in its replay and calls it a simulated fill.
The Paper worker independently asks the Paper book for the same bet.
These are real checks of model consistency, identity and Paper risk.
They leave a gap between the displayed quote and an exact execution
preflight on the destination book.

```python
depth = evaluate_at_posted_profit(dict(book, valid_until=until.isoformat(), reason=None), at=at,
```

[Modeled decision](../../app/research/paper_board.py#L319) ·
[Submission audit](../../app/research/paper_price_audit.py#L100) ·
[Current offer reader](../../app/storage/native_trading_dashboard.py#L1169) ·
[Paper preflight](../../app/research/novig_paper_automation.py#L173)

The Paper worker already rejects an after-fee EV at or below the
campaign minimum. It raises before saving the proposed EV calculation
on that branch, so the skip reason and book levels survive without the
computed EV alongside the dashboard EV. The configurable price-movement
check uses the absolute change in ask when enabled. Bound adverse
all-in cost and retain the computed comparison for skipped as well as
accepted trades.
[EV gate](../../app/research/novig_paper_automation.py#L243) ·
[Skip evidence](../../app/research/novig_paper_automation.py#L399)

## Permanent design

1. **One quote contract.** Carry the venue, environment, occurrence,
   exact market and outcome IDs, period, line, payout terms, book
   sequence or revision, full-size quote, source clocks and receipt
   proof from collection to the working tables and UI. Keep the original
   source quote and display derived American odds from that exact price.
   Maintain one shared identity mapping across views, with independent
   typed source anchors and verified ordered roles per environment.
   Unresolved identity keeps the original price visible and blocks an
   exact paired trade. Avoid copying venue symbols into order identity.

2. **Use the dashboard signal to nominate the order.** The experiment
   consumes the same exact Production quote and sportsbook basis that
   support the dashboard signal. At decision, freeze the source revision,
   after-fee EV, size basis and campaign rule versions. A dashboard
   update may produce a new signal while preserving the earlier
   observation. When the candidate meets the campaign rules,
   independently resolve the matching Paper selection and price the
   full net-win target. Show the original dashboard EV, Paper preflight
   EV and terminal result together. The $25 target, strictly-above-3%
   threshold, stake rules and pregame cutoff remain campaign parameters.

3. **Separate observed and executable clocks.** A recent screen refresh
   and an open game establish neither price freshness nor depth. Require
   an unexpired exact authoritative destination image. Use synchronized
   streaming with gap and phase handling or a fresh exact REST read by
   the existing collection owner. Measure disagreement between those
   two paths where both are available. Capture both sides of the
   selected exact sportsbook line within a measured common window. An
   unchanged odds price can be freshly witnessed. An old price, a
   different line or an unconfirmed source clock makes the EV unverified
   for a new eligibility decision. Preserve the same reference selection
   rules, all-in pricing and settlement semantics. Use the actual venue
   rules and distinguish an estimated fee from a conservative order
   bound and the fee in the eventual signed fill.
   [Novig stream](https://docs.novig.com/api/streaming/book) ·
   [Novig fees](https://docs.novig.com/api/concepts/fees)

4. **Bound adverse slippage from the dashboard economics.** Set the
   Paper limit from the tightest of the permitted adverse all-in price
   change, minimum after-fee EV, and existing cash, depth and risk
   constraints at the $25 net-win size. Measure deterioration on the
   same fair probability before attributing a difference to movement.
   Measure normal same-environment movement over the decision-to-send
   window before choosing a numeric adverse tolerance. Keep that
   choice distinct from the existing EV floor. Apply the earliest
   source, reference, schedule and Stop cutoff at commit and dispatch.
   Use a full-size fill-or-kill limit and calculate actual cost and fees
   from signed fills. If the price or size fails a guard, keep the
   dashboard signal and record the specific skip or unfilled result.
   Preserve old decisions and grades.

5. **Keep enough evidence to check the next failure.** Save the exact
   selected-side and opposite-side book inputs, price and size, timing
   and cache/stream witnesses, normalized reference pair, decision
   and rejection details, exact intent and signed order outcome. For each
   nominated signal, compare the displayed Production quote with a fresh
   independent Production witness and with Paper preflight as close in
   time as possible. Compare the venue economics on the same reference
   first, then measure the effect of a changed sportsbook pair. Track
   adverse moves and skips among all qualifying signals so repeated
   deterioration remains visible even when the order guard works. Protect
   this bounded evidence over the audit horizon under the existing
   storage and Stop controls. Reports show price and size differences,
   signed-line mismatches, quote and reference age, decision-to-preflight
   latency, skipped and unverified denominators by venue and family,
   and actual Paper fills separately. A matching fill on Paper
   establishes Paper behavior. Independently observed Production
   price and depth establish the Production check.

## Verification and rollout

- Replay all 15 retained tickets with their exact identities. The
  observed-clock version can reproduce the original calculation. The
  executable-evidence view must withhold qualification when a required
  receipt, time, line or identity cannot be proven. The Iowa reference
  pair must recompute +1.39%, and the Stanford Paper prices must reproduce
  a skip. Reopen the original historical tickets and grade linkage.
- Run fixture checks for a fresh unchanged quote, a stale same-price
  quote, cache or stream gaps, a 6¢ move, disappearing depth, a
  full-size fee boundary, a different alias or reversed role, nearby
  alternate lines, reschedules, phase change, timeout, duplicate poll,
  Stop and concurrent sends. Include a +8% dashboard signal that
  reprices near −3.5% on Paper and a Paper quote still above +3% that
  exceeds the adverse slippage bound. Both must finish without a
  submission and retain the numeric difference. Prove a small permitted
  price change can reach a full $25 net-win Paper fill. Exercise Markets,
  Games and Experiments through normal readers at desktop and phone
  widths. The detail and export must reconstruct the exact dashboard
  revision that nominated the trade, Paper preflight and approved limit.
- Shadow the live Novig flow read-only on real pregame decisions with
  both environments and a direct sportsbook capture when available.
  Compare the working value, independent same-environment book, accepted
  destination quote and observed reference. Publish sample sizes, time
  skew, missed coverage and quotes that moved across the eligibility
  threshold. Distinguish accessible public evidence from signed or
  stream-confirmed evidence. Include mid-slate and busy-window timing.
  A representative market count is a measurement goal. The engineering
  invariant is that every executable label has the full evidence chain.
- Prove the next naturally eligible Paper order through signed
  reconciliation under the existing authorization. The original
  display, limit, size, fills or unfilled result and close time must
  reopen. A fixture order proves code behavior. A naturally filled
  Paper order proves the installed Paper path for that case.
- Verify the same quote contract for other venue adapters in a read-only
  comparison before applying broader executable claims. Each adapter
  keeps its own phase, expiry, fees, currency, liquidity units and
  settlement rules. Keep the first rollout narrow enough to prove
  correctness and instrument shared app paths.

## Owner input and operational state

The current play-money run stays active as requested. The experiment
uses a $25 net-win target on Novig Paper and takes its signal from the
Production-backed dashboard. No owner action is needed to implement
shared quote provenance, measurement and the existing EV floor. Bring
back a numeric slippage policy only if it changes which orders the
experiment can place, with observed price movement and resulting
fill/skip counts. No Paper credential change is needed for the
demonstrated path. For signed Production
comparisons, provision the dedicated read-only Novig key through the
existing protected credential setup if available. Predict can begin
with the public Production witness verified here. If direct sportsbook
coverage requires an owner login or separate data entitlement, report
the actual book and market after testing the available public paths.

### Retained evidence

- `.local/novig-paper-automation-20261218/execution-validation-audit.py`
  and `execution-validation-audit.json` contain the read-only census and
  per-ticket clocks, comparisons and causes.
- `execution-audit-reference-timing.json` contains the surviving exact
  reference revision check times. `production-price-audit-20261219.json`
  retains the original direct sportsbook comparisons.
- `parity-candidates.json`, `parity-readonly-probe.py` and
  `parity-readonly-probe-second.json` contain the bounded fresh-book sample
  and mapping evidence. `parity-app-readers.json` records the matching
  Markets and Games revisions. These files carry no authentication material.
- `quote-parity-independent-check.json` records independent checks of the
  census, exact cross-view revisions, venue comparisons and the Iowa EV
  calculated directly from the sportsbook pair and frozen payout.
- `parity-cohort-20261219T1430.json` is the updated historical census.
  `parity-live-cohort-20261219.json` and
  `parity-two-sided-live-20261219.json` retain the two live samples and
  timestamps. Separate summaries retain the denominators, price moves
  and spread decomposition.
