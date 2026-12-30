# Weekly verified-paper evaluation

For the current reviewer, start with [Paper Trading](paper-trading.md).
The Markets study controls below apply to historical policies.

Use **Experiments → Results** for Main-first and Markets. Earlier verified
paper runs call this **Performance**. The weekly report
adds operating days, related positions, coverage, forecast errors and changes
since the prior export. The command only reads local files. It makes no
requests, schedules no work and has no database or trading connection.

## Markets paper runs

Open **Experiments → Availability study** and select the existing Markets
run. **Review Markets experiment** shows the policy before any explicit
Start. Starting a new run can consume sportsbook credits. It never places
a real order. Stop ends new purchases. Scores and corrections can still
change the results of earlier fills.

In **Checks → Opportunities**, choose a game, exchange or latest outcome and use
**Apply**. Expand a row for each revision, its source clocks, the original
Markets valuation, the independent checks, comparison and grade history.
Markets uses a $25 net-profit target and exact after-fee EV above zero.
The strategy models up to $10 risk including fees. Different sizing can
change the sign of a tiny EV. Only verified terms can qualify a purchase.
A positive interval counts once even across multiple revisions or attempts.
A return after an observed nonpositive price or withdrawal starts another
interval. Repeated confirmations do not create additional opportunities.

| Measure | Population |
|---|---|
| Discovery completeness | Requires independent source evidence. An export alone cannot establish how many positives were missed. |
| Verification coverage | Distinct opportunities with both independent requests sent on the same attempt, divided by recorded opportunities. |
| Purchase-range verification coverage | Distinct opportunities checked on a provisionally eligible revision, divided by opportunities ever in purchase range. |
| Verification conclusiveness | Member attempts with both sends and a definitive result, divided by all member attempts with both sends. A confirmed economic rejection is conclusive. |
| Execution success | Filled attempts divided by selected attempts. Repeated selections can belong to one interval. |

For example, 1/20 means one opportunity had both requests sent. Inspect
the remaining histories for missing sends and actual blockers. A +1%
revision checked before a +4% revision counts toward overall coverage.
It cannot credit the +4% revision with a purchase-range check. A shared
sportsbook request can cover two members for a single charge. A missing
denominator shows Unavailable. An empty list during a gap cannot establish
a measured zero. Use **Diagnostics → Coverage** for health and timing.
Milestones can overlap. Latest outcomes partition the displayed population.
Results compares wins and losses only, using the same all-in risk for
both rates. Pushes and voids are settled separately. An unresolved grade
or pending correction stays outside the comparison.

### Save a Markets snapshot

**Full ZIP** includes the entire run, even from a filtered list.
If the ledger or a grade changes between reads, refresh before continuing.
Keep each downloaded ZIP in a separate private folder. Prior snapshots
preserve the results that were visible at their cutoff.

- `manifest.json` identifies the run, policy, snapshot, delivery progress,
  gaps, file counts and metric denominators. `context.json` holds the
  corresponding portfolio and report totals.
- `intervals.csv` lists each positive opportunity, including those without
  attempts. Join `opportunity_id` to `revisions.csv` to inspect the exact
  original Markets evidence and closure reason.
- `opportunities.csv` retains the historical filename for verification
  attempts. Join `market_revision_id` to `revisions.csv` → `id`.
  `groups.csv` links members by comparison episode. `requests.csv` lists
  physical dispatches and their members. Count shared IDs only once.
- `fills.csv` lists purchases. Join its `id` to `grades.csv` →
  `observation_id` to inspect recorded versions. Use the current result
  binding in the attempt row for financial totals. Summing grade versions
  would double-count corrected purchases.

Extract `context.json` and `opportunities.csv` from the same ZIP for the
[offline command](#generate-a-snapshot). Use `opportunities.csv` in place of
`all.csv`. **Check history** exports single-table diagnostics for the chosen
filters. A filtered CSV cannot substitute for the complete snapshot.

## Save earlier verified-paper evidence

1. In the signed-in app, select the existing verified paper run. Open
   **Opportunities**, clear filters and use the full run. Save its JSON
   response from the browser network panel as `context.json`. This is the
   GET of `/api/research/workspace/availability?run=RUN_ID`. Record the
   observation cutoff (`through`) and snapshot time (`as_of`). Use a fresh
   directory in ignored local storage for each snapshot. Never commit
   private inputs, results, service addresses or session data.
2. Use **Export CSV** on the same unfiltered Opportunities screen. Save the
   download as `all.csv`. Check the export request for the same run and
   cutoff. Active or Settled exports omit other observations.
3. Check the visible Performance totals against the saved files. A cutoff
   limits observation IDs. Grades, gaps and pending requests can change
   between reads. The script checks run, cutoff, observation counts,
   first attempts and Performance totals and series. A grade observed
   after the JSON timestamp or a mismatch requires a fresh pair of files.
   A correction that leaves the same state and money can only be identified
   with the saved result IDs. Keep each pair and its acquisition times.
   Never reconstruct an older grade by exporting its cutoff again.

## Generate a snapshot

Run from the project root with the project environment. Substitute the two
private local folders. Omit the final option for the first report.

```sh
current=.local/weekly/current-snapshot
prior=.local/weekly/previous-snapshot
.venv/bin/python -m scripts.weekly_paper "$current/all.csv" "$current/context.json" \
  "$current/results" --prior "$prior/all.csv"
```

The destination must be new. Open `results/index.html` locally. Tables
scroll horizontally and have a keyboard focus target. `results/report.json`
retains exact fractional values, source file hashes, cumulative results and
changed grade references. Review any unexpected movement with the saved
execution and **Inspect** evidence. The prior export is for detecting
changes only. Each position contributes at most one current outcome.

## Reading the report

- **Cohort.** Include each frozen fill once. Use the application's
  [portfolio checks](../app/research/verified_portfolio.py) and the
  [export's current result binding](../app/research/availability_report.py).
  Both financial columns include only supported wins and losses. Keep
  pending, unresolved, push and void counts separate. Empty comparisons
  show a dash. The offline script trusts the app's retained-result join.
  An export alone cannot verify the original provider response.
- **Dollars.** The supported model pays one dollar per winning contract.
  Stake is purchase plus modeled fees. Expected profit is the verified
  win probability times the frozen win profit less the probability of loss
  times stake. Actual profit uses the matching simulated grade. Both returns
  divide sums by the same summed stake. Each line's own entry expectation
  remains visible, including for active positions. All arithmetic uses
  exact fractions until display. Chart coordinates use floating point.
- **Sequence.** The chart follows fill completion, breaking ties by
  observation ID. Drawdown is the maximum dollar decline from any
  preceding cumulative peak, including the starting balance of zero.
  The secondary version orders the same current results by reported grade
  observation time and groups identical timestamps. Corrections can revise
  both retrospective series.
- **Timing.** Use midnight boundaries in America/New_York. Count every date
  from activation through Stop or the report time, including zero-trade
  days. Report the last seven touched dates or the available shorter period.
  The first and last dates may be partial. Gap time is the union of all
  recorded interruptions clipped to the operating interval. A single lane
  can be down while another delivers usable prices.
- **First-full policy coverage.** Replay the recorded rounded EV and posted-price rule and
  [economic selection key](../app/storage/verified_paper.py). Separate
  partial quotes, repeated picks, missing first attempts and failures.
  Count recorded sends by first pick. One request may serve multiple
  picks. An attempt with no dispatch still uses its first opportunity.
  Neither missing checks nor gaps establish lost profits. To test capture
  beyond the ledger, independently retain prepared Dashboard frames.
  Match offer IDs and revisions to frozen observations, then check prior
  equivalent picks, original quote times, source controls, interruptions
  and the precise contract. Label unmatched or unsampled periods unknown
  unless eligibility can be proven.
- **Interpretation.** Breakdowns use the exact execution EV, observed
  average entry price, time to scheduled start and separate exchange
  and sportsbook line classifications. The policy rounds EV before
  thresholding, so a qualifying exact ratio may be just under 3%.
  Expected wins sum recorded probabilities. Compare mean probability
  with win rate by probability band. The Brier score averages squared
  errors on decisive outcomes. It measures forecast error and cannot
  establish calibration by itself. Leave out one game or operating day
  at a time in descending order of absolute realized contribution.
  The resulting range measures sensitivity, without assuming independent
  trades. Small groups, correlated bets, changing software and selection
  into execution restrict inference.

The research lead should review weekly with an independent reviewer.
At 25 settlements check operations and grades, at 50 inspect concentration,
at 100 revisit calibration, and from 250 evaluate broader evidence. These
are prompts for review. No count establishes statistical significance.
Use `.venv/bin/python -m pytest -q tests/test_weekly_paper.py` for the
offline synthetic checks.
