# Novig and SportsGameOdds quote flow audit

December 19, 2026, 9:55–9:59 a.m. Eastern. Hosted web, collector and archive
were healthy on `7043c475bc4c3bcbf7f8a389377ad99e6f9225fc`. Scope covers
Novig full-game pregame moneyline, spread and total and the configured
SportsGameOdds (SGO) books. This is a read-only audit. Existing Paper
automation was active.

## Conclusion

Predict already has a useful shared working store. Markets, Games and Win
$25 read the same native offer heads and immutable snapshots. Retain that
foundation. The problem is what happens around the shared row. The readers
apply different freshness and main-line rules, the dollar bases differ,
and the Paper worker crosses to a separate Novig book after the model
decision. Adding another current quote store would preserve those splits.

One environment, one exact quote and one eligibility result should govern
an actionable trade. The web board can still carry historical observations,
with their original clocks and a clear unavailable state for execution.

## Current data flow

| Step | Current authority | What to preserve or consolidate |
| --- | --- | --- |
| Novig price and depth | Collector public Production v3 catalog and exact book reads. A catalog observation can carry top-of-book depth. Exact books add sequence and order detail. The hosted census used the public v3 lane for all priced observations. | Preserve exact event, market and outcome IDs, receipt clock, price grid and native contract units. Put catalog and book observations through the same admission and expiry contract. |
| SGO capture | Accepted bookmaker rows in `sgo_quote_revision`, current event facts, line presence/withdrawals and confirmation clocks. A material SGO change can trigger native revaluation; an unchanged check advances its witness. | Preserve separate price-change and confirmed-at clocks. An SGO refresh updates fair odds and cannot renew Novig liquidity. A source withdrawal or schedule correction invalidates the affected exact revision. |
| Match and value | `native_trading_offer` points to `native_trading_snapshot`. The snapshot contains the exact source book, occurrence binding, SGO reference, and calculated display and depth values. | Keep one author of the current head and one immutable revision for the joint inputs. Make execution eligibility explicit in that revision. |
| Markets | A committed worktable is a cached projection of these rows, with focused exact reads and saved-value fallbacks. The ordinary ranking uses a $25 stake basis. | Keep the fast projection. Publish the quote revision and action status with the display. A worktable refresh has its own clock. |
| Games | Uses the native working rows for Novig quotes. List previews can fetch raw SGO prices for a comparison or fallback and choose one main number. Detail offers more exact lines. | Preserve raw sportsbook provenance and show one agreed line classification from the canonical market metadata. |
| Win $25 decision | The collector screens the same current heads in observed mode, sizes at the posted price for $25 net win, selects one game-level ticket and rechecks that SQL revision. It freezes the selected reference and book summary. | Share a fresh-quote eligibility operation and use the same economics for the displayed Win $25 basis and sizing. Preserve campaign rules and frozen tickets. |
| Novig Paper | A durable work row invokes the web worker. It resolves a matching Paper market, checks a fresh signed Paper book, sizes with conservative fees, submits full-size FOK when eligible, and reconciles signed venue results. | Keep the intent, dispatch idempotency, Stop, and signed reconciliation. Bind every intent to the source quote's approved economics. The order target and actionable quote must use the same environment for true quote-to-order parity. |

[Collector ownership](../../app/collection/experiment_depth.py#L972) ·
[Novig book admission](../../app/collection/novig_experiment_depth.py#L566) ·
[SGO dependency update](../../app/storage/native_trading_sgo_publication.py#L51) ·
[Working head publication](../../app/storage/native_trading.py#L486) ·
[Markets worktable](../../app/dashboard/dashboard_worktable.py#L1) ·
[Games reader](../../app/dashboard/data_upcoming.py#L193) ·
[Win $25 reader](../../app/storage/native_trading_paper.py#L100) ·
[Paper preflight](../../app/research/novig_paper_automation.py#L405)

## SGO scope and fair odds

The effective acquisition configuration covers NFL, NCAAF, NBA, NCAAB,
MLB and NHL and all three families. The hosted 24-hour Novig inventory
contained five leagues, with MLB absent at that clock. The older
`sports=[NFL]` setting is a legacy fallback. The explicit aggregate
and native scopes both contain six leagues.

Ten sportsbook books are configured for ordinary prices and comparison.
The current Novig **EV** policy is narrower. FanDuel, DraftKings, BetMGM
and Caesars are the eligible inputs, with at least two complete exact
same-book pairs per selection. BetRivers, Hard Rock Bet, BookMaker,
BetOnline, Bovada and William Hill are in the ordinary sportsbook scope.
All ten had accepted quote rows among the 99 SGO-linked Novig events in
the 24-hour census. No scope expansion is required to clean up this
dataflow.

The active rule removes vig proportionally within each same-book pair,
then takes the lowest estimated probability for the selected side.
Reciprocal opposing IDs, exact spread sign or total, pregame state,
event/start and availability matter. Selection is intentionally
conservative per side. It can pick two different books for the two
sides of one Novig market. Of 575 market partitions with references on
both sides, 556 did not sum to 100%. Median shortfall across those
partitions was 1.15 percentage points, with a maximum of 7.15 points.
That is an expected output of this policy. Display it as a conservative
reference per selection. If a future calibration decision calls for
one probability distribution per market, evaluate a coherent pair
policy against retained data and version the change.

Each decision needs the selected pair and the other pairs that made it
eligible. Today's frozen audit decision stores the selected book and
prices, probability and policy, while the working snapshot includes
the other qualifying inputs. Keep the complete bounded witness with
the acted-on decision so a rotating working snapshot cannot remove it.

[Configured book scope](../../app/comparison/reference_scope.py#L1) ·
[Current EV selector](../../app/comparison/current_pregame.py#L101) ·
[Frozen decision fields](../../app/research/paper_price_audit.py#L54) ·
[SGO API data model](https://sportsgameodds.com/docs/basics/cheat-sheet)

## Hosted evidence

| Scope | What was observed |
| --- | --- |
| Next 24 hours, active Novig full-game offers | 8,550 selections across 104 native events. 8,170 selections across 99 events had an exact SGO binding. Five events remained source-only. |
| Novig quote evidence | 8,434 priced observations. All were past their persisted finite receipt deadline at the census instant. Median Novig confirmation age was 23m 11s. This is a stored-slate census, with broad alternate inventory and no claim that no exact near-kickoff refresh can succeed. |
| Fair reference and ranking | 1,150 offers had a saved qualified reference and 977 had a saved $25-stake calculation. Of the 1,150 references, 1,032 had at least one required side last confirmed more than 15 minutes earlier. Median age of the oldest required side was 54m 38s. No required side in that set was missing, withdrawn or price-changed in the accepted SGO rows at the read clock. |
| Gaps by evidence | 5,922 rows had no exact pair, 1,098 had fewer than two trusted books, and 380 were unmatched or conflicted. Of 204 moneyline selections, 194 had a reference. Of 3,652 spreads, 488 had one. Of 4,694 totals, 468 had one. |
| Above-threshold observations | 56 saved $25-stake calculations exceeded +3%. Eleven also fell within the campaign's main-line and odds band. All eleven had a required SGO side last checked more than five minutes earlier, and eight more than 15. Those are screening counts at the stored basis, outside a final-ten-minute decision. |
| Exact product readers | Nine selected offers across eight upcoming games matched between the deployed board and Games readers by offer ID, revision and posted odds. Eight were marked executable in the observed exact reader and zero in the strict reader. The experiment's observed screen across these games surfaced four preliminary candidates past receipt expiry. The strict screen surfaced zero. |
| Existing Win $25 automation | 15 modeled decisions, 4 Paper nominations after activation, 3 comparable Paper quotes, 4 skips, 0 dispatched or filled. All three comparable Paper asks implied negative EV before fees. Model replays reused the original book revision 15 times and 14 original receipts had expired before the decision. |

The exact product read is from the deployed calculation and reader code
against hosted data. The currently open signed-in Experiments page
displayed 15 recorded model trades and 10 settled. Fresh hosted Markets
navigation returned Forbidden in the available browser session, so
rendered Markets and Games were not independently confirmed in that
session. This does not affect the deployed-reader comparisons. Fifteen
focused portable tests passed, including exact reference exclusions,
clock handling, and Paper size and role guards.

### Problems confirmed in the flow

1. **Current observation and execution authority share a permissive
   switch.** Both book and reference expiry checks are bypassed in the
   common reader's `observed` mode. The Win $25 reader uses that mode
   and the modeled sizing path replaces the original book deadline
   with the lifecycle deadline. Checking the same SQL record again
   proves revision consistency. It cannot establish current availability
   at Novig. Eastern Illinois–Northern Illinois Under 135.5 was marked
   executable by the observed reader at 9:58:56 a.m. Eastern, with the
   same revision shown in Games. Its strict receipt expired at 8:47 a.m.
   Eastern. The strict reader declined execution authority.
2. **One game-family can get two answers about its main line.** The
   native Novig catalog path explicitly marks moneyline main and leaves
   spread/total unknown. Games can recognize a main line from any
   complete SGO main pair. The experiment's fallback uses the first
   eligible trusted book's main/alternate flags. Both sides of Stephen F.
   Austin–Montana State 59.5 had different classifications across the
   two readers. Thirteen of
   194 spread/total game-family groups with SGO main evidence had two
   numbers identified as main by different books. Preserve the book
   evidence and publish one agreed classification. A second number can
   be explained by the books actually dealing it as a main.
3. **The environment change is measurable at the same clock.** In the
   earlier paired probe on the same deployed revision, Paper's ask was
   higher in 22 of 22 usable checks and Paper had the wider spread in all
   14 complete two-sided pairs. The misses also include cross-environment
   participant identity failures. A fresher Production quote cannot
   make a Paper order executable at that price. The normal Markets
   and Games display uses Production as its Novig price source today.
4. **Sizing and cash bounds have different jobs.** The ranker estimates
   EV at the chosen stake, the campaign targets $25 net at the posted
   price, and Paper constructs a conservative debit from fee bounds at
   its exact limit. Use one shared implementation with explicit sizing
   basis and outputs for modeled and conservative cash. Keep actual fees
   from signed fills. Hosted campaign minimum is +3% after fees, strictly
   exceeded. Its optional price movement limit is unset.

[Expiry switch](../../app/storage/native_trading_dashboard.py#L1138) ·
[Modeled deadline](../../app/research/paper_board.py#L319) ·
[Games line classification](../../app/storage/native_trading_dashboard.py#L728) ·
[Novig native line roles](../../app/collection/native_trading_novig.py#L172) ·
[Paper cash bound and EV gate](../../app/research/novig_paper_automation.py#L243) ·
[Paired venue probe](novig-quote-to-order-parity-20261219.md#broader-cohort-and-two-sided-spread-check) ·
[Novig fee terms](https://docs.novig.com/api/concepts/fees)

## Recommended cleanup

### 1. Establish a single quote authority using the existing working rows

Key the actionable quote by the chosen Novig environment, exact native
market and outcome, occurrence and rule revision. Associate the observed
Novig book revision with the SGO pair-set revisions, an explicit EV
policy, fees, main role and the full-size economics. Maintain an
immutable revision and one current pointer. The browser worktable is a
cache of that result. Games and Win $25 consume it with the same
eligibility decision. A newer Novig or SGO input produces a new revision
and preserves the old ticket.

Distinguish a stored price, an exact currently confirmed quote, and a
quote that is executable at full size. Use venue lifecycle, book proof
or verified stream continuity, verified SGO check age, and schedule
and Stop independently. A page refresh does not renew an input.
A five-minute age callout is a presentation choice. Execution proof
uses the actual book and reference clocks. Keep useful prices visible
when EV, pairing or execution evidence is missing.

### 2. Schedule confirmation for the trades the product can use

Maintain broad discovery and a lower-cost observed board. Prioritize
exact main lines entering the final-ten-minute window. Have the
existing acquisition owner request or confirm the exact SGO pairs and
Novig images under current budgets. Present clearly which book checks
are missing or overdue. Venue stream continuity can reduce repeat
requests after it is proven on this path. Until then, use bounded exact
book reads and keep the finite receipt deadline. Measure phase-specific
age and completion distributions before choosing an SGO confirmation
budget or changing the adverse-slip policy. Start with exact pairs
from the existing four probability books.

### 3. Publish one main classification and one execution calculation

Resolve identity using native IDs, validated team roles, exact numeric
line, period and settlement. Publish a market-level main role before
EV ranking. Test Novig's documented consensus endpoint for native
main-line proof. Where available, use exact SGO bookmaker main numbers
as attributed fallback evidence and report disagreement. Show a
canonical main number in the preview. Keep verified alternates in
detail and reserve unverified for missing evidence. Near-even prices
can flag a data anomaly. They cannot identify a main line alone.

Use one sizing and fee implementation over explicit stake and net-win
bases. The order limit pins the dashboard's approved worst-case
economics. At dispatch, verify the same book and recheck that the
full target still fits the price, size, campaign EV and cash limits.
A same-economics sequence update can confirm availability. Changed
inputs outside the approved bounds result in a reasoned skip or a
new quote that must qualify on its own. Keep signed actuals and
sizing estimates labeled as such.

### 4. Choose the environment based on what the experiment must prove

| Objective | Single authoritative Novig book | Result |
| --- | --- | --- |
| Validate economics on the ordinary real Novig dashboard | Production book on the dashboard and in the simulated trade | Run live-depth, full-size, read-only simulation using the actual Novig Production book. Record simulated outcomes. |
| Place an actual signed play-money order | Paper book for the actionable dashboard and order | Publish a clearly identified Paper quote in that workflow and use it from nomination through signed reconciliation. |

The ordinary dashboard intent is Production prices. I recommend proving
those economics first with the Production book. If a signed Paper order
is the primary goal for the experiment, the actionable quote should be
Paper throughout. Choose that product behavior before changing the
automation. A read-only diagnostic comparison of books can explain
disagreement without becoming another price or approval path.
[Novig environments](https://docs.novig.com/api/environments) ·
[Novig consensus, depth and stream guide](https://docs.novig.com/affiliates/odds-screens)

## Acceptance and remaining evidence

- Reopen one quote from raw Novig receipt and exact SGO sides through
  the shared revision, Markets row, Games detail, $25-net-win decision,
  required-size preflight, and result. For a Paper workflow the result
  links to signed fill or exact skip. Verify every stage preserves the
  same environment, identity and approved limit.
- Exercise the normal readers when an unchanged price is rechecked,
  an SGO side withdraws, a book expires, depth changes, a reference
  crosses +3%, a book reports an alternate, roles reverse, a schedule
  changes, and Stop is applied. Saved observations should stay readable.
  The actionable state and exact skip reason should agree across views.
- Verify the flow prospectively in real final-ten-minute windows.
  Report all nominated and screened games, evidence gaps, qualifying
  quotes, price deterioration, sends, skips and fills. The earlier
  paired venue sample cannot establish a slate-wide final-ten-minute
  rate. No equivalent all-candidate witness is retained today.

Supporting scripts, read-only census and exact reader traces are under
`.local/novig-sgo-flow-audit-20261219/`. Prior paired venue and historical
decision evidence is linked in the [quote-to-order parity audit](novig-quote-to-order-parity-20261219.md).
